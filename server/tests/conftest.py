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
