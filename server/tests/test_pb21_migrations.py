"""PB-21B1 (B1-G03) migration qualification: 0003_token_instance_state lifecycle."""

from __future__ import annotations

from contextlib import closing
import json
import sqlite3
import sys

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from app import alpha_upgrade, offline_cutover as cutover, pre_upgrade
from app.data_home import resolve_storage
from app.instance_backup import create_backup, verify_backup
from app.instance_restore import restore_backup
from app.schema_catalog import (
    ALPHA_CATALOG_SHA256,
    CAMPAIGN_CONTEXT_CATALOG_SHA256,
    CAMPAIGN_CONTEXT_REVISION,
    CURRENT_CATALOG_SHA256,
    CURRENT_REVISION,
    INITIAL_REVISION,
    SchemaState,
    inspect_schema,
    schema_revision,
    supported_columns,
)
from app.schema_migrations import initialize_empty_database, upgrade_beta_staging
from app.storage_lock import own_storage
from app.storage_preflight import StorageError, check_storage
from .test_alpha_upgrade import alpha  # noqa: F401
from .test_offline_cutover import installation  # noqa: F401


@pytest.fixture
def env_0002(tmp_path, monkeypatch):
    """Standalone historical 0002_campaign_context DataHome with active campaign, generation and tokens."""
    monkeypatch.delenv("LANTERNA_GM_KEY", raising=False)
    for module in (pre_upgrade, cutover, alpha_upgrade):
        monkeypatch.setattr(module, "_mount_id", lambda path: 1)
    server = tmp_path / "package" / "server"
    server.mkdir(parents=True)
    source = tmp_path / "Beta 0002"
    source.mkdir()
    (source / "uploads").mkdir()
    (source / "gm_key.txt").write_text("synthetic-0002-key\n")
    engine = create_engine(f"sqlite:///{source / 'lanterna.db'}", poolclass=NullPool)

    def seed(conn):
        conn.exec_driver_sql("INSERT INTO campaigns VALUES ('c-a','World A','2026-01-01','s-a')")
        conn.exec_driver_sql("INSERT INTO campaigns VALUES ('c-b','World B','2026-01-01','s-b')")
        conn.exec_driver_sql(
            "INSERT INTO scenes (id,campaign_id,name,created_at,width,height,grid_size,grid_type,seq,fog_json) "
            "VALUES ('s-a','c-a','Scene A','2026-01-01',400,400,50,'square',11,'[]')"
        )
        conn.exec_driver_sql(
            "INSERT INTO scenes (id,campaign_id,name,created_at,width,height,grid_size,grid_type,seq,fog_json) "
            "VALUES ('s-b','c-b','Scene B','2026-01-01',400,400,50,'square',19,'[]')"
        )
        conn.exec_driver_sql("INSERT INTO instance_state (id,active_campaign_id,generation) VALUES (1,'c-b',7)")
        conn.exec_driver_sql("INSERT INTO users VALUES ('gm-b','c-b','GM','synthetic-hash',1,'2026-01-01')")
        conn.exec_driver_sql("INSERT INTO sessions (token_hash,user_id,created_at,generation) VALUES (?,?,?,?)",
                             ("b" * 64, "gm-b", "2026-01-01", 7))
        conn.exec_driver_sql("INSERT INTO owner_sessions VALUES (?,?,?,?)",
                             ("o" * 64, "2026-01-01", "2035-01-01", "csrf-token"))
        conn.exec_driver_sql(
            "INSERT INTO characters (id,campaign_id,owner_id,name,system,data_json,created_at,updated_at) "
            "VALUES ('mob-1','c-b','gm-b','Goblin','mob',?,'2026-01-01','2026-01-01')",
            (json.dumps({"hp": {"max": 7}}),),
        )
        conn.exec_driver_sql(
            "INSERT INTO tokens (id,scene_id,name,x,y,size,color,layer,owner_id,character_id,hp,vision_range,emits_light) "
            "VALUES ('tok-1','s-b','Goblin 1',70,70,1,'#c75c5c','tokens','gm-b','mob-1',5,0,0)"
        )

    with engine.connect() as conn:
        initialize_empty_database(conn, revision=CAMPAIGN_CONTEXT_REVISION, seed=seed)
    engine.dispose()
    return server, source, tmp_path / "PB21"


def test_historical_revisions_are_never_classified_as_current_runtime(tmp_path):
    """B1-G03: 0001 and 0002 can be created and qualified, never treated as CURRENT startup runtime."""
    for rev in (INITIAL_REVISION, CAMPAIGN_CONTEXT_REVISION):
        home = tmp_path / f"hist-{rev}"
        home.mkdir()
        (home / "uploads").mkdir()
        (home / "gm_key.txt").write_text("synthetic-key\n")
        db_path = home / "lanterna.db"
        engine = create_engine(f"sqlite:///{db_path}", poolclass=NullPool)

        def seed(conn, r=rev):
            conn.exec_driver_sql("INSERT INTO campaigns VALUES ('c1','World','2026-01-01','s1')")
            conn.exec_driver_sql(
                "INSERT INTO scenes (id,campaign_id,name,created_at,width,height,grid_size,grid_type,seq) "
                "VALUES ('s1','c1','Scene','2026-01-01',100,100,50,'square',1)"
            )
            if r == CAMPAIGN_CONTEXT_REVISION:
                conn.exec_driver_sql("INSERT INTO instance_state VALUES (1,'c1',0)")

        with engine.connect() as conn:
            initialize_empty_database(conn, revision=rev, seed=seed)
        engine.dispose()

        before = db_path.read_bytes()
        with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True)) as raw:
            assert inspect_schema(raw) is SchemaState.LEGACY_REVISION
            assert schema_revision(raw) == rev
        paths = resolve_storage({"LANTERNA_DATA_HOME": str(home)}, server_dir=tmp_path, cwd=tmp_path)
        with own_storage(paths), pytest.raises(StorageError, match="legacy_revision"):
            check_storage(paths, server_dir=tmp_path, cwd=tmp_path, env={}, schema={},
                          require_supported_catalog=True, require_current_revision=True)
        assert db_path.read_bytes() == before


def test_0002_to_0003_preserves_instance_state_and_supports_activate_recover_rebind(env_0002):
    """B1-G03: standalone 0002 -> 0003 upgrade, receipt fingerprint, cancel/retry, recover and rebind."""
    server, source, target = env_0002
    before = (source / "lanterna.db").read_bytes()

    # Passing --campaign on 0002 is rejected without mutating source OR creating cutover state (fail-before-write F2)
    with pytest.raises(pre_upgrade.UpgradeBlocked, match="0002"):
        cutover.prepare_beta(server, source, target, active_campaign_id="c-a")
    assert (source / "lanterna.db").read_bytes() == before
    assert not target.exists() and not (source / pre_upgrade.FENCE).exists()
    assert not cutover.state_path(server).exists()
    assert cutover.status(server) == "UNREGISTERED"
    src_paths = cutover.paths_for(source, server)
    with own_storage(src_paths):
        assert cutover.check_admission(src_paths, server) is False

    # Prepare 0002 -> 0003
    attempt = cutover.prepare_beta(server, source, target)
    assert attempt.source_revision == CAMPAIGN_CONTEXT_REVISION
    assert attempt.target_revision == CURRENT_REVISION
    assert cutover.status(server) == "PENDING"
    receipt = json.loads(attempt.receipt.read_text())
    assert receipt["source_schema_sha256"] == CAMPAIGN_CONTEXT_CATALOG_SHA256
    assert (source / "lanterna.db").read_bytes() == before

    # Cancel and retry with a fresh target
    cutover.cancel(server)
    assert cutover.status(server) == "CANCELLED"
    retry_target = target.with_name("PB21-retry")
    attempt2 = cutover.prepare_beta(server, source, retry_target)
    assert attempt2.source_revision == CAMPAIGN_CONTEXT_REVISION
    cutover.activate(server)
    assert cutover.status(server) == "ACTIVATED"
    assert cutover.selected_home(server) == retry_target

    with closing(sqlite3.connect(retry_target / "lanterna.db")) as db:
        assert inspect_schema(db) is SchemaState.CURRENT
        assert schema_revision(db) == CURRENT_REVISION
        assert db.execute("SELECT id,active_campaign_id,generation FROM instance_state").fetchall() == [(1, "c-b", 7)]
        assert db.execute("SELECT token_hash,generation FROM sessions").fetchall() == [("b" * 64, 7)]
        assert db.execute("SELECT token_hash FROM owner_sessions").fetchall() == [("o" * 64,)]
        assert db.execute("SELECT id,hp,state_json FROM tokens").fetchall() == [("tok-1", 5, None)]

    # Already-current 0003 cannot be upgraded again via prepare_beta
    with pytest.raises(pre_upgrade.UpgradeBlocked):
        cutover.prepare_beta(server, retry_target, target.with_name("PB21-noop"))
    assert cutover.status(server) == "ACTIVATED"

    # Recover and rebind on activated 0003 target
    cutover.recover(server)
    lost = retry_target.with_name("lost-0003")
    retry_target.rename(lost)
    rebound = retry_target.with_name("rebound-0003")
    cutover.rebind(server, rebound)
    assert cutover.selected_home(server) == rebound
    with closing(sqlite3.connect(rebound / "lanterna.db")) as db:
        assert inspect_schema(db) is SchemaState.CURRENT
        assert db.execute("SELECT id,hp,state_json FROM tokens").fetchall() == [("tok-1", 5, None)]
    assert (source / "lanterna.db").read_bytes() == before


def test_unregistered_current_0003_prepare_beta_fails_before_write(tmp_path, monkeypatch):
    """F2: rejecting prepare_beta on an already-current 0003 install never creates .laterna-cutover."""
    monkeypatch.delenv("LANTERNA_GM_KEY", raising=False)
    for module in (pre_upgrade, cutover, alpha_upgrade):
        monkeypatch.setattr(module, "_mount_id", lambda path: 1)
    server = tmp_path / "pkg" / "server"
    server.mkdir(parents=True)
    home = tmp_path / "Current 0003"
    home.mkdir()
    (home / "uploads").mkdir()
    (home / "gm_key.txt").write_text("synthetic-key\n")
    engine = create_engine(f"sqlite:///{home / 'lanterna.db'}", poolclass=NullPool)
    with engine.connect() as conn:
        def seed(c):
            c.exec_driver_sql("INSERT INTO campaigns VALUES ('c1','W','2026-01-01','s1')")
            c.exec_driver_sql("INSERT INTO scenes (id,campaign_id,name,created_at,width,height,grid_size,grid_type,seq) "
                              "VALUES ('s1','c1','S1','2026-01-01',100,100,50,'square',1)")
            c.exec_driver_sql("INSERT INTO instance_state VALUES (1,'c1',0)")
        initialize_empty_database(conn, revision=CURRENT_REVISION, seed=seed)
    engine.dispose()

    with pytest.raises(pre_upgrade.UpgradeBlocked):
        cutover.prepare_beta(server, home, tmp_path / "Target")
    assert not cutover.state_path(server).exists()
    assert cutover.status(server) == "UNREGISTERED"
    paths = cutover.paths_for(home, server)
    with own_storage(paths):
        assert cutover.check_admission(paths, server) is False


def test_activated_pb10_0002_can_recover_rebind_and_upgrade_to_0003(env_0002, tmp_path):
    """F1 & F6: an existing PB-10 activated installation (0001 -> 0002) recovers, rebinds,
    reports PENDING/CANCELLED status during chained upgrade, and cleanly migrates 0002 -> 0003."""
    server, db_0002, _ = env_0002
    root = cutover.state_path(server)
    root.mkdir(mode=0o700)
    # Build synthetic PB-10 activated registration pointing at db_0002 (source_revision=0001, target_revision=0002)
    op_id = "a" * 32
    marker = {
        "format": "laterna-prepared-upgrade-target-v1",
        "attempt_id": "b" * 32,
        "source_revision": INITIAL_REVISION,
        "target_revision": CAMPAIGN_CONTEXT_REVISION,
        "manifest_sha256": "c" * 64,
    }
    cutover._write(db_0002 / pre_upgrade.FENCE, marker)
    legacy_stub = tmp_path / "old-0001"
    legacy_stub.mkdir()
    operation = {
        "id": op_id,
        "legacy": str(legacy_stub),
        "source": str(legacy_stub),
        "target": str(db_0002),
        "cancelled": False,
        "sealed": True,
        "source_revision": INITIAL_REVISION,
        "parent": None,
        "active_campaign_id": "c-b",
    }
    activation = {
        "id": op_id,
        "target": str(db_0002),
        "directory": cutover._identity(db_0002),
        "database": cutover._identity(db_0002 / "lanterna.db"),
        "marker": marker,
    }
    cutover._write(root / "operation.json", operation)
    cutover._write(root / "activation.json", activation)
    cutover._write(cutover._enrollment(server), {"state": root.name})
    cutover._lease_path(root).write_bytes(b"1")

    # Simulate dirty WAL on the activated 0002 DB before PB-21B1 upgrade
    with closing(sqlite3.connect(db_0002 / "lanterna.db")) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        db.execute("UPDATE campaigns SET name='Recovered PB10' WHERE id='c-b'")
        db.commit()

    # F1: recover() succeeds on activated 0002 (no deadlock!)
    assert cutover.status(server) == "ACTIVATED"
    cutover.recover(server)

    # F1: rebind() succeeds on activated 0002 backup
    lost_0002 = tmp_path / "lost-0002"
    db_0002.rename(lost_0002)
    rebound_0002 = tmp_path / "rebound-0002"
    cutover.rebind(server, rebound_0002)
    assert cutover.selected_home(server) == rebound_0002

    # F6: chained prepare_beta (0002 -> 0003) reports PENDING, then CANCELLED, then ACTIVATED
    target_a = tmp_path / "pb21-chained-a"
    cutover.prepare_beta(server, rebound_0002, target_a)
    assert cutover.status(server) == "PENDING"
    cutover.cancel(server)
    assert cutover.status(server) == "CANCELLED"
    target_b = tmp_path / "pb21-chained-b"
    cutover.prepare_beta(server, rebound_0002, target_b)
    assert cutover.status(server) == "PENDING"
    cutover.activate(server)
    assert cutover.status(server) == "ACTIVATED"
    assert cutover.selected_home(server) == target_b
    with closing(sqlite3.connect(target_b / "lanterna.db")) as db:
        assert inspect_schema(db) is SchemaState.CURRENT
        assert db.execute("SELECT name FROM campaigns WHERE id='c-b'").fetchone() == ("Recovered PB10",)
        assert db.execute("SELECT id,active_campaign_id,generation FROM instance_state").fetchall() == [(1, "c-b", 7)]


def test_alpha_to_0001_to_0003_and_backup_restore_preserve_token_state_json(installation, tmp_path):
    """B1-G03: Alpha -> 0001 -> 0003 keeps retirement proof and backup/restore retains tokens.state_json."""
    server, legacy, stage_0001 = installation
    alpha_bytes = (legacy / "lanterna.db").read_bytes()

    cutover.prepare(server, legacy, stage_0001)
    cutover.activate(server)
    stage_0003 = stage_0001.with_name("stage-0003")
    attempt = cutover.prepare_beta(server, stage_0001, stage_0003)
    assert attempt.source_revision == INITIAL_REVISION
    assert attempt.target_revision == CURRENT_REVISION
    assert json.loads(attempt.receipt.read_text())["source_schema_sha256"] == ALPHA_CATALOG_SHA256
    cutover.activate(server)
    assert cutover.selected_home(server) == stage_0003
    assert (legacy / "lanterna.db").read_bytes() == alpha_bytes

    # Populate valid state_json on a token and verify PB-06 backup + verify + restore round-trip
    state_payload = json.dumps({"v": 1, "temp_hp": 9, "resources": {"r1": 2}, "slots": {"1": 3}}, separators=(",", ":"))
    with closing(sqlite3.connect(stage_0003 / "lanterna.db")) as db, db:
        assert inspect_schema(db) is SchemaState.CURRENT
        assert db.execute("SELECT COUNT(*) FROM tokens WHERE state_json IS NOT NULL").fetchone() == (0,)
        db.execute("UPDATE tokens SET state_json=? WHERE name='Secret'", (state_payload,))
        schema = supported_columns(db)

    backup_dir = tmp_path / "backup-0003"
    paths = cutover.paths_for(stage_0003, server)
    with own_storage(paths):
        manifest = create_backup(paths, backup_dir, schema, external_key=False)
    assert verify_backup(backup_dir, schema) == manifest
    restored = tmp_path / "restored-0003"
    restore_backup(backup_dir, restored, schema)
    with closing(sqlite3.connect(restored / "lanterna.db")) as db:
        assert inspect_schema(db) is SchemaState.CURRENT
        assert db.execute("SELECT state_json FROM tokens WHERE name='Secret'").fetchone() == (state_payload,)
        assert db.execute("SELECT generation FROM sessions").fetchall() == [(None,), (None,)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []


def test_windows_gate_still_blocks_0002_to_0003_cutover(env_0002, monkeypatch):
    """B1-G03: Windows upgrade gate stays closed when durability contract is unconfirmed."""
    server, source, target = env_0002
    before = (source / "lanterna.db").read_bytes()
    monkeypatch.setattr(cutover.sys, "platform", "win32")
    monkeypatch.setattr(cutover, "windows_upgrade_allowed", lambda: False)
    with pytest.raises(pre_upgrade.UpgradeBlocked, match="Windows"):
        cutover.prepare_beta(server, source, target)
    assert not target.exists()
    assert (source / "lanterna.db").read_bytes() == before


def test_catalog_fingerprints_are_distinct_and_frozen():
    from app.schema_catalog import TOKEN_INSTANCE_STATE_CATALOG_SHA256, TOKEN_INSTANCE_STATE_REVISION
    assert len({
        ALPHA_CATALOG_SHA256,
        CAMPAIGN_CONTEXT_CATALOG_SHA256,
        TOKEN_INSTANCE_STATE_CATALOG_SHA256,
        CURRENT_CATALOG_SHA256,
    }) == 4
    assert CURRENT_REVISION == "0005_persisted_lighting"
    assert TOKEN_INSTANCE_STATE_REVISION == "0003_token_instance_state"
    assert CAMPAIGN_CONTEXT_REVISION == "0002_campaign_context"
    assert INITIAL_REVISION == "0001_alpha_baseline"


def test_upgrade_beta_staging_rejects_campaign_override_for_0002(tmp_path):
    root = tmp_path / ".laterna-upgrade-staging-test" / "copy"
    root.mkdir(parents=True)
    (root / ".laterna-upgrade-in-progress").write_text("synthetic fence")
    engine = create_engine(f"sqlite:///{root / 'lanterna.db'}", poolclass=NullPool)
    try:
        with engine.connect() as conn:
            def seed(c):
                c.exec_driver_sql("INSERT INTO campaigns VALUES ('c1','C1','2026-01-01','s1')")
                c.exec_driver_sql("INSERT INTO scenes (id,campaign_id,name,created_at,width,height,grid_size,grid_type,seq) "
                                  "VALUES ('s1','c1','S1','2026-01-01',100,100,50,'square',1)")
                c.exec_driver_sql("INSERT INTO instance_state VALUES (1,'c1',4)")
            initialize_empty_database(conn, revision=CAMPAIGN_CONTEXT_REVISION, seed=seed)
            with pytest.raises(ValueError, match="0002"):
                upgrade_beta_staging(conn, active_campaign_id="c1")
            assert schema_revision(conn.connection.driver_connection) == CAMPAIGN_CONTEXT_REVISION
            upgrade_beta_staging(conn)
            assert inspect_schema(conn.connection.driver_connection) is SchemaState.CURRENT
            assert conn.exec_driver_sql("SELECT active_campaign_id,generation FROM instance_state").all() == [("c1", 4)]
    finally:
        engine.dispose()
