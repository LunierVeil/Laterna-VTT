"""PB-10 trusted context and migration foundation (isolated databases only)."""

import asyncio
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import config
from app.campaign_lookup import get_campaign
from app.db import Base
from app.models import Campaign


@pytest.mark.parametrize("experimental", [False, True])
def test_active_pointer_is_authoritative(monkeypatch, experimental):
    """T03/T05: neither legacy ordering nor a client-selected ID chooses the world."""
    monkeypatch.setattr(config, "EXPERIMENTAL_VISIBILITY", experimental)

    async def check():
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
                await conn.execute(text(
                    "CREATE TABLE IF NOT EXISTS instance_state (id INTEGER PRIMARY KEY, "
                    "active_campaign_id VARCHAR(36) NOT NULL, generation INTEGER NOT NULL)"
                ))
            async with async_sessionmaker(engine, expire_on_commit=False)() as db:
                db.add_all([Campaign(id="a", name="Private A"), Campaign(id="b", name="Selected B")])
                await db.flush()
                await db.execute(text("INSERT INTO instance_state VALUES (1, 'b', 7)"))
                await db.commit()
                assert (await get_campaign(db)).id == "b"
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_pb10_is_a_child_revision():
    """T20/T33: the immutable Alpha revision remains the ancestor of PB-10 and PB-21."""
    settings = Config()
    settings.set_main_option("script_location", str(Path(__file__).parents[1] / "app/migrations"))
    scripts = ScriptDirectory.from_config(settings)
    pb10 = scripts.get_revision("0002_campaign_context")
    assert pb10.down_revision == "0001_alpha_baseline"
    pb21 = scripts.get_revision("0003_token_instance_state")
    assert pb21.down_revision == "0002_campaign_context"
    head = scripts.get_revision(scripts.get_current_head())
    assert head.revision == "0005_persisted_lighting"
    assert scripts.get_revision("0004_access_policy").down_revision == "0003_token_instance_state"
    assert head.down_revision == "0004_access_policy"


@contextmanager
def baseline_copy(tmp_path, campaigns=1):
    from app.schema_catalog import INITIAL_REVISION
    from app.schema_migrations import initialize_empty_database
    root = tmp_path / ".laterna-upgrade-staging-test" / "copy"
    root.mkdir(parents=True)
    (root / ".laterna-upgrade-in-progress").write_text("synthetic fence")
    engine = create_engine(f"sqlite:///{root / 'lanterna.db'}")
    try:
        with engine.connect() as conn:
            initialize_empty_database(conn, revision=INITIAL_REVISION)
            with conn.begin():
                for i in range(campaigns):
                    conn.exec_driver_sql("INSERT INTO campaigns VALUES (?,?,'2026-01-01',?)", (str(i), f"C{i}", f"s{i}"))
                    conn.exec_driver_sql("INSERT INTO scenes (id,campaign_id,name,created_at,width,height,grid_size,grid_type,seq) "
                                         "VALUES (?,?,'Scene','2026-01-01',100,100,50,'square',17)", (f"s{i}", str(i)))
            yield conn
    finally:
        engine.dispose()


def test_beta_upgrade_preserves_existing_rows_and_revision_parent(tmp_path):
    from app.schema_catalog import CURRENT_REVISION, SchemaState, inspect_schema
    from app.schema_migrations import upgrade_beta_staging
    with baseline_copy(tmp_path) as conn:
        before = conn.exec_driver_sql("SELECT id,campaign_id,name,folder_id,sort_order,created_at,width,height,grid_size,grid_type,background_url,combat_json,fog_json,seq FROM scenes").all()
        conn.rollback()
        upgrade_beta_staging(conn)
        assert inspect_schema(conn.connection.driver_connection) == SchemaState.CURRENT
        assert conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one() == CURRENT_REVISION
        assert conn.exec_driver_sql("SELECT id,campaign_id,name,folder_id,sort_order,created_at,width,height,grid_size,grid_type,background_url,combat_json,fog_json,seq FROM scenes").all() == before
        assert conn.exec_driver_sql("SELECT * FROM instance_state").all() == [(1, "0", 0)]


def test_ambiguous_selection_rolls_back_ddl_and_revision(tmp_path):
    from app.schema_catalog import INITIAL_REVISION
    from app.schema_migrations import upgrade_beta_staging
    with baseline_copy(tmp_path, 3) as conn:
        with pytest.raises(ValueError, match="explicit offline"):
            upgrade_beta_staging(conn)
        assert conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one() == INITIAL_REVISION
        assert conn.exec_driver_sql("SELECT count(*) FROM sqlite_schema WHERE name='instance_state'").scalar_one() == 0
        assert conn.exec_driver_sql("SELECT count(*) FROM campaigns").scalar_one() == 3
        conn.rollback()
        upgrade_beta_staging(conn, active_campaign_id="2")
        assert conn.exec_driver_sql("SELECT active_campaign_id FROM instance_state").scalar_one() == "2"


def test_unfenced_beta_upgrade_is_rejected_before_write(tmp_path):
    from app.schema_catalog import INITIAL_REVISION
    from app.schema_migrations import upgrade_beta_staging
    with baseline_copy(tmp_path) as conn:
        Path(conn.connection.driver_connection.execute("PRAGMA database_list").fetchone()[2]).with_name(
            ".laterna-upgrade-in-progress").unlink()
        with pytest.raises(ValueError, match="fenced"):
            upgrade_beta_staging(conn)
        assert conn.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one() == INITIAL_REVISION


def test_context_rechecks_membership_role_and_generation():
    from app.campaign_context import current, resolve
    from app.models import InstanceState, Scene, User
    from app.sessions import create_session

    async def check():
        engine = create_async_engine("sqlite+aiosqlite:///:memory:")
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            async with async_sessionmaker(engine, expire_on_commit=False)() as db:
                db.add_all([Campaign(id="a"), Campaign(id="b")])
                await db.flush()
                db.add_all([Scene(id="sa", campaign_id="a"), Scene(id="sb", campaign_id="b")])
                await db.flush()
                await db.execute(text("UPDATE campaigns SET active_scene_id='s' || id"))
                db.add(InstanceState(id=1, active_campaign_id="a", generation=7))
                user = User(campaign_id="a", name="GM", password_hash="synthetic", is_gm=True)
                db.add(user)
                await db.flush()
                raw = await create_session(db, user)
                await db.commit()
                import hashlib
                digest = hashlib.sha256(raw.encode()).hexdigest()
                ctx = await resolve(db, digest)
                assert ctx and ctx.campaign_id == "a" and ctx.generation == 7
                assert await current(db, ctx.actor)
                await db.execute(text("UPDATE instance_state SET active_campaign_id='b',generation=8"))
                await db.commit()
                assert await resolve(db, digest) is None
                await db.execute(text("UPDATE instance_state SET active_campaign_id='a',generation=9"))
                await db.commit()
                assert not await current(db, ctx.actor)
                # Owner-approved session binding: learning the new precondition
                # does not revive the old cookie after A→B→A.
                assert await resolve(db, digest) is None
                from app.models import AuthSession
                assert await db.get(AuthSession, digest) is not None
                fresh_raw = await create_session(db, user)
                await db.commit()
                fresh = await resolve(db, hashlib.sha256(fresh_raw.encode()).hexdigest())
                assert fresh and fresh.generation == 9
                await db.execute(text("DELETE FROM sessions"))
                await db.commit()
                assert not await current(db, fresh.actor)
        finally:
            await engine.dispose()

    asyncio.run(check())
