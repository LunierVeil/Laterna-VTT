"""Общее для pytest: сервер на временной базе, без живого процесса.

Окружение - до любого импорта app: config читает его при импорте, и иначе
тесты писали бы в настоящую server/lanterna.db мастера.
"""

from __future__ import annotations

import os
import secrets
import sys
import tempfile
from pathlib import Path

# Keep ownership until interpreter shutdown, then remove only this fixture's
# database/uploads/key. mkdtemp alone left these synthetic files behind.
_TEMPORARY = tempfile.TemporaryDirectory(prefix="laterna-tests-")
_TMP = Path(_TEMPORARY.name) / "laterna-tests-state"
_TMP.mkdir()
os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{_TMP / 'test.db'}"
os.environ["UPLOAD_DIR"] = str(_TMP / "uploads")
os.environ["GM_KEY_FILE"] = str(_TMP / "gm_key.txt")
os.environ["LANTERNA_GM_KEY"] = GM_KEY = secrets.token_urlsafe(18)
os.environ.pop("LANTERNA_DATA_HOME", None)
os.environ.pop("LANTERNA_PORTABLE", None)
os.environ.pop("LANTERNA_TRUST_PROXY", None)
os.environ.pop("PUBLIC_URL", None)

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


# Existing gameplay regressions speak the PB-10 transport contract. Security
# tests use the unwrapped TestClient to exercise missing/stale preconditions.
from .http_client import ContextClient


def grant_uploaded(client, headers, name):
    """Fixture for a file already uploaded by this authenticated user.

    Do not use in authorization tests. It establishes the pending provenance
    of synthetic existing image files used by gameplay-only regressions.
    """
    async def grant():
        from app import db as persistence
        from app.campaign_context import resolve
        from app.media_access import remember_upload
        from app.sessions import token_digest
        from http.cookies import SimpleCookie
        raw = SimpleCookie(headers["cookie"])["lanterna_session"].value
        async with persistence.SessionLocal() as db:
            ctx = await resolve(db, token_digest(raw))
            assert ctx is not None
            remember_upload(name, ctx.actor, ctx.campaign_id)
    client.portal.call(grant)


def create_alpha_schema(bind):
    """Historical fixtures use frozen 0001 DDL, never today's mutable ORM."""
    import importlib
    from sqlalchemy.engine import Engine
    ddl = importlib.import_module("app.migrations.versions.0001_alpha_baseline").DDL
    if isinstance(bind, Engine):
        with bind.begin() as conn:
            for statement in ddl:
                conn.exec_driver_sql(statement)
    else:
        for statement in ddl:
            bind.exec_driver_sql(statement)


from contextlib import contextmanager
import pytest


@contextmanager
def finite_gameplay_grant_scope(client):
    """Explicit ownership of finite gameplay grants; never a database-wide reset."""
    from sqlalchemy import select
    from app import db as persistence
    from app.models import AccessGrant
    from app.campaign_lifecycle import operation,commit
    from .test_pb12b2_correction01 import drain
    async def existing():
        async with persistence.SessionLocal() as db:
            return set(await db.scalars(select(AccessGrant.id)))
    baseline=client.portal.call(existing)
    owned=set()
    def track(grant_id):
        assert grant_id not in baseline, 'cannot claim a prior fixture grant'
        owned.add(grant_id)
        return grant_id
    try:
        yield track
    finally:
        # The producer clock is still installed here. Propagate drain/cleanup
        # failures; no broad delete: these IDs were explicitly registered above.
        drain(client)
        async def cleanup():
            async with operation():
                async with persistence.SessionLocal() as db:
                    rows=[await db.get(AccessGrant,id) for id in owned]
                    for row in rows:
                        if row is not None:
                            assert row.grant_kind in {'companion_once','class_entitlement'}
                            assert row.expires_at is not None
                    for row in rows:
                        if row is not None:
                            await db.delete(row)
                    await commit(db)
        client.portal.call(cleanup)


@pytest.fixture
def finite_gameplay_grants(client,monkeypatch):
    # Dependency order keeps the producer's policy clock installed until after
    # cleanup, and keeps its production runtime alive for admission/receipts.
    with finite_gameplay_grant_scope(client) as track:
        yield track


def historical_scene(**values):
    """Seed frozen pre-PB14 scenes without referring to a future column.

    Keep historical DDL and all existing mapped defaults; exclude only the new
    property from this fixture-only INSERT mapper. Runtime models stay unchanged.
    """
    from sqlalchemy.orm import registry
    from app.models import Scene
    mapping = registry()
    class HistoricalScene:
        pass
    mapping.map_imperatively(HistoricalScene, Scene.__table__, exclude_properties=['lighting_json'])
    return HistoricalScene(**values)
