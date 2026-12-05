"""PB-10 version transition through existing receipts, fences and activation."""

from contextlib import closing
import json
from pathlib import Path
import sqlite3

import pytest
from sqlalchemy import create_engine

from app import alpha_upgrade, offline_cutover as cutover, pre_upgrade
from app.schema_catalog import CURRENT_REVISION, INITIAL_REVISION, SchemaState, inspect_schema
from app.schema_migrations import initialize_empty_database
from app.instance_backup import BackupError
from .test_alpha_upgrade import alpha  # noqa: F401
from .test_offline_cutover import installation  # noqa: F401


@pytest.fixture
def standalone(tmp_path, monkeypatch):
    monkeypatch.delenv("LANTERNA_GM_KEY", raising=False)
    for module in (pre_upgrade, cutover, alpha_upgrade):
        monkeypatch.setattr(module, "_mount_id", lambda path: 1)
    server = tmp_path / "package" / "server"
    server.mkdir(parents=True)
    source = tmp_path / "Beta 0001"
    source.mkdir()
    (source / "uploads").mkdir()
    (source / "gm_key.txt").write_text("synthetic-key-preserved\n")
    engine = create_engine(f"sqlite:///{source / 'lanterna.db'}")

    def seed(conn):
        conn.exec_driver_sql("INSERT INTO campaigns VALUES ('a','Original','2026-01-01','scene-a')")
        conn.exec_driver_sql("INSERT INTO scenes (id,campaign_id,name,created_at,width,height,grid_size,grid_type,seq,fog_json) "
                            "VALUES ('scene-a','a','Confirmed Scene','2026-01-01',200,200,50,'square',17,'[]')")
        conn.exec_driver_sql("INSERT INTO users VALUES ('gm-a','a','GM','synthetic-hash',1,'2026-01-01')")
        conn.exec_driver_sql("INSERT INTO sessions VALUES (?, 'gm-a','2026-01-01')", ("a" * 64,))

    with engine.connect() as conn:
        initialize_empty_database(conn, revision=INITIAL_REVISION, seed=seed)
    engine.dispose()
    return server, source, tmp_path / "PB10"


def test_standalone_beta_copy_requires_explicit_activation(standalone):
    """T20/T22/T33: exact source, verified child, only one grant."""
    server, source, target = standalone
    before = (source / "lanterna.db").read_bytes()
    attempt = cutover.prepare_beta(server, source, target)
    assert attempt.source_revision == INITIAL_REVISION and attempt.target_revision == CURRENT_REVISION
    assert (source / "lanterna.db").read_bytes() == before
    assert (source / pre_upgrade.FENCE).is_file()
    with pytest.raises(pre_upgrade.UpgradeBlocked):
        cutover.selected_home(server)
    with closing(sqlite3.connect(target / "lanterna.db")) as db:
        assert inspect_schema(db) == SchemaState.CURRENT
        assert db.execute("SELECT * FROM instance_state").fetchall() == [(1, "a", 0)]
        assert db.execute("SELECT token_hash,generation FROM sessions").fetchall() == [("a" * 64, 0)]
        assert db.execute("SELECT name,seq FROM scenes").fetchall() == [("Confirmed Scene", 17)]
    cutover.activate(server)
    cutover.activate(server)
    assert cutover.selected_home(server) == target
    root = cutover.state_path(server)
    grant = json.loads((root / "activation.json").read_text())
    assert grant["target"] == str(target)
    assert (target / "gm_key.txt").read_bytes() == (source / "gm_key.txt").read_bytes()
    (root / "activation.json").unlink()
    with pytest.raises(pre_upgrade.UpgradeBlocked):
        cutover.activate(server)
    assert not (root / "activation.json").exists()
    assert (source / "lanterna.db").read_bytes() == before


def test_registered_beta_retains_alpha_proof_and_updates_same_grant(installation):
    """T20/T33: Alpha→0001→PB10 retains both originals and retirement."""
    server, legacy, baseline = installation
    cutover.prepare(server, legacy, baseline)
    cutover.activate(server)
    root = cutover.state_path(server)
    previous = json.loads((root / "activation.json").read_text())
    original_alpha = (legacy / "lanterna.db").read_bytes()
    original_beta = (baseline / "lanterna.db").read_bytes()
    target = baseline.with_name("current PB10")
    cutover.prepare_beta(server, baseline, target)
    with pytest.raises(pre_upgrade.UpgradeBlocked):
        cutover.selected_home(server)
    cutover.activate(server)
    assert cutover.selected_home(server) == target
    request = json.loads((root / "operation.json").read_text())
    assert request["parent"]["activation"] == previous
    assert (root / "alpha-app" / "config.py").is_file()
    assert (legacy / "lanterna.db").read_bytes() == original_alpha
    assert (baseline / "lanterna.db").read_bytes() == original_beta
    with closing(sqlite3.connect(target / "lanterna.db")) as db:
        assert db.execute("SELECT version_num FROM alembic_version").fetchone() == (CURRENT_REVISION,)
        assert db.execute("SELECT count(*) FROM sessions").fetchone() == (2,)
        assert db.execute("SELECT count(*) FROM owner_sessions").fetchone() == (0,)


def test_failed_beta_copy_stays_fenced_and_explicit_retry_uses_new_target(standalone, monkeypatch):
    """T22/T33: failure never seeds or starts a partial target."""
    server, source, target = standalone
    before = (source / "lanterna.db").read_bytes()
    original = alpha_upgrade.upgrade_beta_staging

    def fail(*args, **kwargs):
        raise OSError("synthetic migration failure")

    monkeypatch.setattr(alpha_upgrade, "upgrade_beta_staging", fail)
    with pytest.raises(BackupError, match="synthetic"):
        cutover.prepare_beta(server, source, target)
    assert not target.exists()
    assert (source / "lanterna.db").read_bytes() == before
    with pytest.raises(pre_upgrade.UpgradeBlocked):
        cutover.selected_home(server)
    cutover.cancel(server)
    monkeypatch.setattr(alpha_upgrade, "upgrade_beta_staging", original)
    fresh = target.with_name("Retry PB10")
    cutover.prepare_beta(server, source, fresh)
    cutover.activate(server)
    assert cutover.selected_home(server) == fresh
    assert (source / "lanterna.db").read_bytes() == before


def test_ambiguous_offline_beta_lists_metadata_without_choosing_or_mutating(standalone):
    """T21/T36: only local operator sees UUID/name; no automatic LIMIT 1."""
    server, source, target = standalone
    with closing(sqlite3.connect(source / 'lanterna.db')) as db, db:
        db.execute("INSERT INTO campaigns VALUES ('b','Private B','2026-01-01','sb')")
        db.execute("INSERT INTO scenes (id,campaign_id,name,created_at,width,height,grid_size,grid_type,seq) VALUES ('sb','b','B','2026-01-01',100,100,50,'square',19)")
    before = (source / 'lanterna.db').read_bytes()
    with pytest.raises(pre_upgrade.UpgradeBlocked, match='offline') as blocked:
        cutover.prepare_beta(server, source, target)
    assert 'Private B' in str(blocked.value) and '"b"' in str(blocked.value)
    assert (source / 'lanterna.db').read_bytes() == before
    assert not (source / pre_upgrade.FENCE).exists() and not target.exists()
    cutover.prepare_beta(server, source, target, active_campaign_id='b')
    cutover.activate(server)
    with closing(sqlite3.connect(target / 'lanterna.db')) as db:
        assert db.execute('SELECT active_campaign_id,generation FROM instance_state').fetchone() == ('b',0)
        assert db.execute('SELECT token_hash,generation FROM sessions').fetchall() == [('a'*64,None)]
    assert (source / 'lanterna.db').read_bytes() == before
