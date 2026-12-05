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


def test_instance_backup_restore_keeps_three_worlds_and_selected_generation(standalone,tmp_path):
    """T24: whole-instance copy retains A/B/C, FoW/HP/sheets and active pair."""
    server,source,target=standalone
    with closing(sqlite3.connect(source/'lanterna.db')) as db,db:
        for key in ('b','c'):
            db.execute("INSERT INTO campaigns VALUES (?,?, '2026-01-01',?)",(key,key.upper(),'scene-'+key))
            db.execute("INSERT INTO scenes (id,campaign_id,name,created_at,width,height,grid_size,grid_type,seq,fog_json) VALUES (?,?,?,'2026-01-01',200,200,50,'square',19,?)",('scene-'+key,key,'Scene '+key,'[{"id":"kept","x":100,"y":100,"w":10,"h":10}]'))
        for key in ('a','b','c'):
            db.execute("INSERT INTO characters (id,campaign_id,name,system,data_json,created_at,updated_at) VALUES (?,?,?,'mob',?,'2026-01-01','2026-01-01')",('sheet-'+key,key,'Sheet '+key,'{"hp":13}'))
            db.execute("INSERT INTO tokens (id,scene_id,character_id,name,x,y,size,color,layer,hp,vision_range,emits_light) VALUES (?,?,?,'Token',25,25,1,'#fff','tokens',5,0,0)",('token-'+key,'scene-'+key,'sheet-'+key))
    cutover.prepare_beta(server,source,target,active_campaign_id='b')
    cutover.activate(server)
    with closing(sqlite3.connect(target/'lanterna.db')) as db,db:
        db.execute('UPDATE instance_state SET generation=7')
        schema=supported_columns(db)
        expected={table:db.execute(f'SELECT * FROM "{table}" ORDER BY id').fetchall() for table in ('campaigns','scenes','characters','tokens','instance_state')}
    before=(target/'lanterna.db').read_bytes()
    paths=cutover.paths_for(target,server)
    backup=tmp_path/'ABC backup'
    with own_storage(paths):
        create_backup(paths,backup,schema,external_key=False)
    restored=tmp_path/'ABC restored'
    restore_backup(backup,restored,schema)
    assert (target/'lanterna.db').read_bytes()==before
    with closing(sqlite3.connect(restored/'lanterna.db')) as db:
        for table,rows in expected.items():
            assert db.execute(f'SELECT * FROM "{table}" ORDER BY id').fetchall()==rows
        assert db.execute('SELECT active_campaign_id,generation FROM instance_state').fetchall()==[('b',7)]
        assert db.execute('SELECT generation FROM sessions').fetchall()==[(None,)]
        assert db.execute('PRAGMA foreign_key_check').fetchall()==[]
