"""Explicit restore revokes credentials, exact recovery copies do not."""

import asyncio
from contextlib import closing
from datetime import datetime, timedelta, timezone
import sqlite3

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from app import offline_cutover as cutover
from app.campaign_context import resolve
from app.campaign_http import owner
from app.instance_backup import create_backup
from app.instance_restore import restore_backup
from app.schema_catalog import supported_columns
from app.sessions import token_digest, session_expired
from app.storage_lock import own_storage
from .test_campaign_upgrade import standalone  # noqa: F401


@pytest.mark.parametrize("version", ["alpha", "0001", "pb10"])
def test_explicit_restore_preserves_hashes_and_game_data_but_revokes_sessions(standalone, tmp_path, version):
    """T24/T27/T33: no restored owner/gameplay cookie can revive authority."""
    server, source, upgraded = standalone
    if version == "pb10":
        cutover.prepare_beta(server, source, upgraded)
        cutover.activate(server)
        source = upgraded
    now = datetime.now(timezone.utc)
    game_hash = token_digest("synthetic-restored-game")
    owner_hash = token_digest("synthetic-restored-owner")
    with closing(sqlite3.connect(source / "lanterna.db")) as db, db:
        if version == "alpha":
            db.execute("DROP TABLE alembic_version")
        db.execute("UPDATE sessions SET token_hash=?,created_at=?", (game_hash, now.isoformat()))
        if version == "pb10":
            db.execute("INSERT INTO owner_sessions VALUES (?,?,?,?)", (
                owner_hash, now.isoformat(), (now + timedelta(minutes=15)).isoformat(), "synthetic-csrf"))
        schema = supported_columns(db)
        games = {table: db.execute(f'SELECT * FROM "{table}"').fetchall()
                 for table in ("campaigns", "scenes", "users")}
    source_bytes = (source / "lanterna.db").read_bytes()
    backup = tmp_path / "backup"
    paths = cutover.paths_for(source, server)
    with own_storage(paths):
        manifest = create_backup(paths, backup, schema, external_key=False)
    backup_bytes = (backup / "lanterna.db").read_bytes()
    destination = tmp_path / "restored"
    assert restore_backup(backup, destination, schema) == manifest
    assert (source / "lanterna.db").read_bytes() == source_bytes
    assert (backup / "lanterna.db").read_bytes() == backup_bytes
    assert (destination / "gm_key.txt").read_bytes() == (source / "gm_key.txt").read_bytes()
    with closing(sqlite3.connect(destination / "lanterna.db")) as db:
        for table, rows in games.items():
            assert db.execute(f'SELECT * FROM "{table}"').fetchall() == rows
        assert db.execute("SELECT token_hash FROM sessions").fetchall() == [(game_hash,)]
        if version == "pb10":
            assert db.execute("SELECT generation FROM sessions").fetchall() == [(None,)]
            assert db.execute("SELECT active_campaign_id,generation FROM instance_state").fetchall() == [("a", 0)]
            assert db.execute("SELECT token_hash FROM owner_sessions").fetchall() == [(owner_hash,)]
        else:
            created = db.execute("SELECT created_at FROM sessions").fetchone()[0]
            assert session_expired(datetime.fromisoformat(created))

    async def check_authority():
        engine = create_async_engine(f"sqlite+aiosqlite:///{destination / 'lanterna.db'}")
        try:
            async with AsyncSession(engine) as db:
                assert await resolve(db, game_hash) is None
                assert await owner(db, "synthetic-restored-owner") is None
        finally:
            await engine.dispose()

    if version == "pb10":
        asyncio.run(check_authority())
