"""PB-12B1 migration, DDL CHECK, logical integrity and backup/restore tests."""

from __future__ import annotations

from contextlib import closing
import sqlite3

import pytest
from sqlalchemy import create_engine
from sqlalchemy.pool import NullPool

from app.data_home import resolve_storage
from app.db import Base
from app.instance_backup import create_backup, verify_backup
from app.instance_restore import restore_backup
from app.schema_catalog import (
    ALPHA_CATALOG_SHA256,
    CAMPAIGN_CONTEXT_CATALOG_SHA256,
    CAMPAIGN_CONTEXT_REVISION,
    ACCESS_POLICY_CATALOG_SHA256,
    ACCESS_POLICY_REVISION,
    CURRENT_CATALOG_SHA256,
    CURRENT_REVISION,
    INITIAL_REVISION,
    TOKEN_INSTANCE_STATE_CATALOG_SHA256,
    TOKEN_INSTANCE_STATE_REVISION,
    SchemaState,
    access_policy_integrity_valid,
    inspect_schema,
    schema_revision,
)
from app.schema_migrations import initialize_empty_database, upgrade_beta_staging
from app.storage_preflight import check_storage


def _seed_campaign(conn, campaign_id="c1", scene_id="s1", user_id="u1", gm_id="g1", char_id="ch1"):
    conn.exec_driver_sql(
        "INSERT INTO campaigns VALUES (?, 'Campaign', '2026-01-01 00:00:00', ?)",
        (campaign_id, scene_id),
    )
    conn.exec_driver_sql(
        "INSERT INTO scenes (id, campaign_id, name, created_at, width, height, grid_size, grid_type, seq) "
        "VALUES (?, ?, 'Scene', '2026-01-01 00:00:00', 1000, 1000, 70, 'square', 1)",
        (scene_id, campaign_id),
    )
    conn.exec_driver_sql(
        "INSERT INTO users (id, campaign_id, name, password_hash, is_gm, created_at) "
        "VALUES (?, ?, 'GM', 'hash', 1, '2026-01-01 00:00:00')",
        (gm_id, campaign_id),
    )
    conn.exec_driver_sql(
        "INSERT INTO users (id, campaign_id, name, password_hash, is_gm, created_at) "
        "VALUES (?, ?, 'Player', 'hash', 0, '2026-01-01 00:00:00')",
        (user_id, campaign_id),
    )
    conn.exec_driver_sql(
        "INSERT INTO characters (id, campaign_id, owner_id, name, system, data_json, created_at, updated_at) "
        "VALUES (?, ?, ?, 'Hero', 'dnd5e', '{}', '2026-01-01 00:00:00', '2026-01-01 00:00:00')",
        (char_id, campaign_id, user_id),
    )


def test_0004_catalog_fingerprint_and_historical_revisions_frozen():
    assert ACCESS_POLICY_REVISION == "0004_access_policy"
    assert CURRENT_REVISION == "0005_persisted_lighting"
    assert TOKEN_INSTANCE_STATE_REVISION == "0003_token_instance_state"
    assert CAMPAIGN_CONTEXT_REVISION == "0002_campaign_context"
    assert INITIAL_REVISION == "0001_alpha_baseline"
    assert len({
        ALPHA_CATALOG_SHA256,
        CAMPAIGN_CONTEXT_CATALOG_SHA256,
        TOKEN_INSTANCE_STATE_CATALOG_SHA256,
        ACCESS_POLICY_CATALOG_SHA256,
        CURRENT_CATALOG_SHA256,
    }) == 5


def test_0004_ddl_negative_checks_block_null_bypasses(tmp_path):
    db_path = tmp_path / "ddl.db"
    engine = create_engine(f"sqlite:///{db_path}", poolclass=NullPool)
    try:
        with engine.connect() as conn:
            def seed(c):
                _seed_campaign(c)
                c.exec_driver_sql("INSERT INTO instance_state VALUES (1, 'c1', 0)")
            initialize_empty_database(conn, seed=seed)
    finally:
        engine.dispose()

    with closing(sqlite3.connect(db_path)) as db:
        # object_temp without expires_at -> must fail
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO access_grants (id, campaign_id, user_id, grant_kind, target_kind, target_id, "
                "source_type, can_transfer, created_at, expires_at) "
                "VALUES ('g1', 'c1', 'u1', 'object_temp', 'character', 'ch1', 'gm_assigned', 0, '2026-01-01 10:00:00', NULL)"
            )
        # object_temp with expires_at <= created_at -> must fail
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO access_grants (id, campaign_id, user_id, grant_kind, target_kind, target_id, "
                "source_type, can_transfer, created_at, expires_at) "
                "VALUES ('g2', 'c1', 'u1', 'object_temp', 'character', 'ch1', 'gm_assigned', 0, '2026-01-01 10:00:00', '2026-01-01 10:00:00')"
            )
        # object_temp with can_transfer=1 -> must fail
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO access_grants (id, campaign_id, user_id, grant_kind, target_kind, target_id, "
                "source_type, can_transfer, created_at, expires_at) "
                "VALUES ('g3', 'c1', 'u1', 'object_temp', 'character', 'ch1', 'gm_assigned', 1, '2026-01-01 10:00:00', '2026-01-01 11:00:00')"
            )
        # object_temp with NULL target_kind -> must fail (no SQLite NULL CHECK bypass)
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO access_grants (id, campaign_id, user_id, grant_kind, target_kind, target_id, "
                "source_type, can_transfer, created_at, expires_at) "
                "VALUES ('g4', 'c1', 'u1', 'object_temp', NULL, 'ch1', 'gm_assigned', 0, '2026-01-01 10:00:00', '2026-01-01 11:00:00')"
            )
        # companion_once partial consumption (missing consumed_request_key) -> must fail
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO access_grants (id, campaign_id, user_id, grant_kind, source_type, can_transfer, "
                "created_at, consumed_at, consumed_by_object_id, consumed_request_key) "
                "VALUES ('g5', 'c1', 'u1', 'companion_once', 'gm_assigned', 0, '2026-01-01 10:00:00', '2026-01-01 10:01:00', 'ch1', NULL)"
            )
        # companion_once partial consumption (missing consumed_by_object_id) -> must fail
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO access_grants (id, campaign_id, user_id, grant_kind, source_type, can_transfer, "
                "created_at, consumed_at, consumed_by_object_id, consumed_request_key) "
                "VALUES ('g6', 'c1', 'u1', 'companion_once', 'gm_assigned', 0, '2026-01-01 10:00:00', '2026-01-01 10:01:00', NULL, 'cmd-1')"
            )
        # class_entitlement without source_ref -> must fail
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO access_grants (id, campaign_id, user_id, grant_kind, source_type, source_ref, can_transfer, created_at) "
                "VALUES ('g7', 'c1', 'u1', 'class_entitlement', 'server_ruleset', NULL, 0, '2026-01-01 10:00:00')"
            )
        # class_entitlement with consumed fields -> must fail
        with pytest.raises(sqlite3.IntegrityError):
            db.execute(
                "INSERT INTO access_grants (id, campaign_id, user_id, grant_kind, source_type, source_ref, can_transfer, "
                "created_at, consumed_at, consumed_by_object_id, consumed_request_key) "
                "VALUES ('g8', 'c1', 'u1', 'class_entitlement', 'server_ruleset', 'find_familiar', 0, "
                "'2026-01-01 10:00:00', '2026-01-01 10:01:00', 'ch1', 'cmd-2')"
            )
        # Valid full consumption of companion_once -> succeeds
        db.execute(
            "INSERT INTO access_grants (id, campaign_id, user_id, grant_kind, source_type, can_transfer, "
            "created_at, consumed_at, consumed_by_object_id, consumed_request_key) "
            "VALUES ('g9', 'c1', 'u1', 'companion_once', 'gm_assigned', 0, "
            "'2026-01-01 10:00:00', '2026-01-01 10:01:00', 'ch1', 'cmd-9')"
        )
        # Valid object_temp -> succeeds
        db.execute(
            "INSERT INTO access_grants (id, campaign_id, user_id, grant_kind, target_kind, target_id, "
            "source_type, can_transfer, created_at, expires_at) "
            "VALUES ('g10', 'c1', 'u1', 'object_temp', 'character', 'ch1', 'gm_assigned', 0, "
            "'2026-01-01 10:00:00', '2026-01-01 11:00:00')"
        )
        db.commit()
        assert inspect_schema(db) is SchemaState.CURRENT


def test_upgrade_from_0003_to_0004_preserves_data(tmp_path):
    root = tmp_path / ".laterna-upgrade-staging-pb12" / "copy"
    root.mkdir(parents=True)
    (root / ".laterna-upgrade-in-progress").write_text("fence")
    db_path = root / "lanterna.db"
    engine = create_engine(f"sqlite:///{db_path}", poolclass=NullPool)
    try:
        with engine.connect() as conn:
            def seed(c):
                _seed_campaign(c)
                c.exec_driver_sql("INSERT INTO instance_state VALUES (1, 'c1', 3)")
            initialize_empty_database(conn, revision=TOKEN_INSTANCE_STATE_REVISION, seed=seed)
            assert schema_revision(conn.connection.driver_connection) == TOKEN_INSTANCE_STATE_REVISION
            upgrade_beta_staging(conn)
            assert inspect_schema(conn.connection.driver_connection) is SchemaState.CURRENT
            assert schema_revision(conn.connection.driver_connection) == CURRENT_REVISION
            assert conn.exec_driver_sql("SELECT active_campaign_id, generation FROM instance_state").all() == [("c1", 3)]
            assert conn.exec_driver_sql("SELECT id, name FROM characters").all() == [("ch1", "Hero")]
    finally:
        engine.dispose()


def test_logical_cross_campaign_integrity_rejects_corrupt_acl(tmp_path):
    db_path = tmp_path / "corrupt.db"
    engine = create_engine(f"sqlite:///{db_path}", poolclass=NullPool)
    try:
        with engine.connect() as conn:
            def seed(c):
                _seed_campaign(c, "c1", "s1", "u1", "g1", "ch1")
                _seed_campaign(c, "c2", "s2", "u2", "g2", "ch2")
                c.exec_driver_sql("INSERT INTO instance_state VALUES (1, 'c1', 0)")
            initialize_empty_database(conn, seed=seed)
    finally:
        engine.dispose()

    with closing(sqlite3.connect(db_path)) as db:
        assert access_policy_integrity_valid(db) is True
        # Insert cross-campaign object_acl pointing to ch2 under c1
        db.execute(
            "INSERT INTO object_acls (id, campaign_id, object_kind, object_id, mode, revision, updated_at) "
            "VALUES ('acl1', 'c1', 'character', 'ch2', 'selected', 1, '2026-01-01 00:00:00')"
        )
        db.commit()
        assert access_policy_integrity_valid(db) is False
        assert inspect_schema(db) is SchemaState.INVALID


def test_backup_and_restore_preserves_0004_acl_and_grants(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "uploads").mkdir()
    (source / "gm_key.txt").write_text("test-secret-gm-key-123456\n", encoding="utf-8")
    asset = "a" * 32 + ".png"
    secret = "b" * 32 + ".png"
    (source / "uploads" / asset).write_bytes(b"public fixture image")
    (source / "uploads" / secret).write_bytes(b"private fixture image")
    db_path = source / "lanterna.db"
    engine = create_engine(f"sqlite:///{db_path}", poolclass=NullPool)
    try:
        with engine.connect() as conn:
            def seed(c):
                _seed_campaign(c)
                import json
                c.exec_driver_sql("UPDATE characters SET owner_id='g1', data_json=? WHERE id='ch1'", (json.dumps({"portrait": "/uploads/" + asset, "gm_private": {"image": "/uploads/" + secret}}),))
                for uid in ("u2", "u3"):
                    c.exec_driver_sql("INSERT INTO users (id,campaign_id,name,password_hash,is_gm,created_at) VALUES (?, 'c1', ?, 'hash', 0, '2026-01-01 00:00:00')", (uid, uid))
                c.exec_driver_sql("INSERT INTO instance_state VALUES (1, 'c1', 1)")
                c.exec_driver_sql(
                    "INSERT INTO object_acls (id, campaign_id, object_kind, object_id, mode, revision, updated_at) "
                    "VALUES ('acl1', 'c1', 'character', 'ch1', 'selected', 2, '2026-01-01 00:00:00')"
                )
                c.exec_driver_sql(
                    "INSERT INTO object_acl_targets (acl_id, campaign_id, user_id) VALUES ('acl1', 'c1', 'u1')"
                )
                c.exec_driver_sql(
                    "INSERT INTO access_grants (id, campaign_id, user_id, grant_kind, target_kind, target_id, "
                    "source_type, can_transfer, created_by, created_at, expires_at) "
                    "VALUES ('gr1', 'c1', 'u2', 'object_temp', 'character', 'ch1', 'gm_assigned', 0, 'g1', "
                    "'2026-01-01 00:00:00', '2099-01-02 00:00:00')"
                )
            initialize_empty_database(conn, seed=seed)
    finally:
        engine.dispose()

    schema = {t.name: set(t.columns.keys()) for t in Base.metadata.sorted_tables}
    backup_dir = tmp_path / "backup"
    restored = tmp_path / "restored"
    source_paths = resolve_storage({"LANTERNA_DATA_HOME": str(source)}, server_dir=tmp_path, cwd=tmp_path)
    create_backup(source_paths, backup_dir, schema, external_key=False)
    verify_backup(backup_dir, schema)
    restore_backup(backup_dir, restored, schema)

    with closing(sqlite3.connect(restored / "lanterna.db")) as db:
        assert inspect_schema(db) is SchemaState.CURRENT
        assert db.execute("SELECT id, mode, revision FROM object_acls").fetchall() == [("acl1", "selected", 2)]
        assert db.execute("SELECT acl_id, user_id FROM object_acl_targets").fetchall() == [("acl1", "u1")]
        assert db.execute("SELECT id, grant_kind, target_id FROM access_grants").fetchall() == [("gr1", "object_temp", "ch1")]

    assert (restored / "uploads" / asset).read_bytes() == b"public fixture image"
    assert (restored / "uploads" / secret).read_bytes() == b"private fixture image"
    async def effective_after_restore():
        from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
        from app.campaign_context import CampaignContext
        from app.roles import Actor
        from app.models import Character
        from app.access_policy import resolve_character_access, project_character_for
        from app.media_access import can_read_media, can_attach_media
        engine = create_async_engine(f"sqlite+aiosqlite:///{restored / 'lanterna.db'}")
        try:
            async with async_sessionmaker(engine)() as db:
                char = await db.get(Character, "ch1")
                for uid, tier in (("u1", "reader"), ("u2", "temp_reader"), ("u3", None)):
                    ctx = CampaignContext(Actor(uid, uid, campaign_id="c1", generation=1), "c1", 1, "s1")
                    access = await resolve_character_access(db, ctx, char)
                    assert (access.tier if access else None) == tier
                    if access:
                        dto = project_character_for(char, access)
                        assert dto["data"]["portrait"] == "/uploads/" + asset
                        assert "gm_private" not in dto["data"]
                    assert await can_read_media(db, ctx, asset) is (tier is not None)
                    assert not await can_read_media(db, ctx, secret)
                    assert not await can_attach_media(db, ctx, asset)
        finally:
            await engine.dispose()
    import asyncio
    asyncio.run(effective_after_restore())


@pytest.mark.parametrize("table,columns,values", [
    ("object_acls", "id,campaign_id,object_kind,object_id,mode,revision,updated_at", "'a','c','character','ch','all','bad','2026-01-01 00:00:00'"),
    ("object_acls", "id,campaign_id,object_kind,object_id,mode,revision,updated_at", "'a','c','character','ch','all',1,'not-a-date'"),
    ("object_acls", "id,campaign_id,object_kind,object_id,mode,revision,updated_at", "'a','c','character','ch','all',1,'2026-02-31 00:00:00'"),
    ("campaign_permissions", "campaign_id,permission_key,enabled,updated_at", "'c','map.draw','bad','2026-01-01 00:00:00'"),
    ("access_grants", "id,campaign_id,user_id,grant_kind,source_type,can_transfer,created_at", "'g','c','u','companion_once','forged',0,'2026-01-01 00:00:00'"),
    ("access_grants", "id,campaign_id,user_id,grant_kind,source_type,can_transfer,created_at,expires_at", "'g','c','u','companion_once','gm_assigned',0,'2026-01-01 00:00:00','bad'"),
])
@pytest.mark.parametrize("orm", [False, True])
def test_f06_strict_storage_types_dates_and_provenance(table, columns, values, orm):
    """Real SQLite negatives for both independent DDL and ORM constraints."""
    import importlib
    from sqlalchemy.exc import IntegrityError
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            if orm:
                Base.metadata.create_all(conn)
            else:
                for sql in importlib.import_module("app.migrations.versions.0004_access_policy").DDL:
                    conn.exec_driver_sql(sql)
            with pytest.raises(IntegrityError):
                conn.exec_driver_sql(f"INSERT INTO {table} ({columns}) VALUES ({values})")
    finally:
        engine.dispose()
