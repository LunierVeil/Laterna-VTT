"""Bounded admission, cancellation and select failure evidence (T14/T17/T30–T34)."""

import asyncio
from collections import defaultdict
import sqlite3

from fastapi import HTTPException
import pytest
from sqlalchemy import event, select as sql_select
from sqlalchemy.ext.asyncio import AsyncSession

from app import campaign_lifecycle as lifecycle, main
from app.hub import hub
from app.models import InstanceState
from .test_campaign_isolation import worlds, game_headers, owner_headers, select  # noqa: F401


def scope_for(path, headers, *, method="GET"):
    return {"type": "http", "asgi": {"version": "3.0", "spec_version": "2.4"},
            "http_version": "1.1", "method": method, "scheme": "http", "path": path,
            "raw_path": path.encode(), "root_path": "", "query_string": b"",
            "server": ("testserver", 80), "client": ("127.0.0.1", 12345),
            "headers": [(b"host", b"testserver"), *((key.lower().encode(), str(value).encode()) for key, value in headers.items())]}


def test_reentrant_lifecycle_and_lock_order_are_rejected(monkeypatch):
    monkeypatch.setattr(hub, "_locks", defaultdict(asyncio.Lock))
    monkeypatch.setattr(lifecycle, "_hold", False)

    async def check():
        with pytest.raises(RuntimeError, match="requires lifecycle"):
            async with lifecycle.scene_lock("scene"):
                pass
        async with lifecycle.operation():
            with pytest.raises(RuntimeError, match="Reentrant"):
                async with lifecycle.operation():
                    pass
            with pytest.raises(RuntimeError, match="Reentrant"):
                async with lifecycle.scene_lock("campaign"):
                    pass
            async with lifecycle.nested():
                assert lifecycle.held() is not None
        async with lifecycle.operation():
            assert not lifecycle._hold

    asyncio.run(check())


@pytest.mark.parametrize("kind", ["upload", "media"])
def test_stalled_http_is_drained_before_next_admission(worlds, monkeypatch, kind):
    """Real main upload/FileResponse, no late file publication or body send."""
    client, tokens, database = worlds
    monkeypatch.setattr(lifecycle, "_hold", False)
    monkeypatch.setattr(lifecycle, "OPERATION_SECONDS", .2)
    monkeypatch.setattr(lifecycle, "SELECT_WAIT_SECONDS", .03)
    headers = game_headers(client, tokens["a"])
    path = "/api/uploads" if kind == "upload" else f"/uploads/{'a' * 32}.png"
    before = {path.name: path.read_bytes() for path in main.UPLOAD_DIR.iterdir()}

    async def check():
        entered = asyncio.Event()
        never = asyncio.Event()
        delivered = []
        reads = 0

        async def receive():
            nonlocal reads
            reads += 1
            if kind == "upload" and reads == 1:
                return {"type": "http.request", "body": b"\x89PNG\r\n\x1a\n", "more_body": True}
            if kind == "upload":
                entered.set()
                await never.wait()
            return {"type": "http.request", "body": b"", "more_body": False}

        async def send(message):
            if kind == "media" and message["type"] == "http.response.body" and message.get("body"):
                entered.set()
                await never.wait()
            delivered.append(message)

        task = asyncio.create_task(main.app(scope_for(path, headers, method="POST" if kind == "upload" else "GET"), receive, send))
        await asyncio.wait_for(entered.wait(), 1)
        with pytest.raises(HTTPException) as busy:
            async with lifecycle.operation(selecting=True):
                raise AssertionError("select crossed an unfinished body")
        assert busy.value.status_code == 409
        if kind == "media":
            with pytest.raises(HTTPException):
                await task
            assert not any(message.get("body") for message in delivered)
        else:
            await task
            assert next(message["status"] for message in delivered if message["type"] == "http.response.start") == 409
        assert task.done() and not lifecycle._hold
        never.set()
        await asyncio.sleep(0)
        async with lifecycle.operation(selecting=True):
            pass

    client.portal.call(check)
    assert {path.name: path.read_bytes() for path in main.UPLOAD_DIR.iterdir()} == before
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT active_campaign_id,generation FROM instance_state").fetchone() == ("a", 7)
        assert db.execute("SELECT DISTINCT seq FROM scenes").fetchall() == [(17,)]


def test_lost_successful_select_response_is_recovered_from_metadata(worlds):
    """A real send failure after commit cannot undo or repeat the selection."""
    client, _, database = worlds
    owner = owner_headers(client)
    headers = {**owner, "cookie": f"lanterna_owner={client.cookies['lanterna_owner']}",
               "content-type": "application/json", "x-laterna-campaign-id": "a",
               "x-laterna-campaign-generation": "7"}

    async def check():
        async def receive():
            return {"type": "http.request", "body": b"{}", "more_body": False}

        async def lost(_):
            raise ConnectionError("synthetic lost HTTP response")

        with pytest.raises(ConnectionError, match="synthetic"):
            await main.app(scope_for("/api/campaigns/b/select", headers, method="POST"), receive, lost)

    client.portal.call(check)
    actual = client.get("/api/campaigns").json()
    assert actual["active_campaign_id"] == "b" and actual["generation"] == 8
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT active_campaign_id,generation FROM instance_state").fetchone() == ("b", 8)
        assert db.execute("SELECT DISTINCT seq FROM scenes").fetchall() == [(17,)]


def test_select_known_rollback_after_disconnect_retains_old_state(worlds):
    client, tokens, database = worlds
    owner = owner_headers(client)
    binding = game_headers(client, tokens["a"])

    def fail_before_update(conn, cursor, statement, *args):
        if statement.lstrip().upper().startswith("UPDATE INSTANCE_STATE"):
            raise OSError("synthetic select failure before SQLite write")

    event.listen(main.SessionLocal.kw["bind"].sync_engine, "before_cursor_execute", fail_before_update)
    try:
        with client.websocket_connect("/ws/scene/sa?campaign_id=a&generation=7", headers=binding) as ws:
            for _ in range(3):
                ws.receive_json()
            with pytest.raises(OSError, match="synthetic"):
                select(client, owner, "b", "a", 7)
            assert ws.receive_json() == {"type": "auth_required"}
    finally:
        event.remove(main.SessionLocal.kw["bind"].sync_engine, "before_cursor_execute", fail_before_update)
    assert client.get("/api/scenes/sa", headers=binding).status_code == 200
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT active_campaign_id,generation FROM instance_state").fetchone() == ("a", 7)


def test_unknown_commit_confirmation_closes_admission_without_reverting_data(worlds, monkeypatch):
    client, _, database = worlds
    owner = owner_headers(client)
    monkeypatch.setattr(lifecycle, "_hold", False)
    original = AsyncSession.commit

    async def uncertain(db):
        target = (await db.execute(sql_select(InstanceState.active_campaign_id))).scalar_one()
        await original(db)
        if target == "b":
            raise OSError("synthetic lost SQLite confirmation")

    monkeypatch.setattr(AsyncSession, "commit", uncertain)
    result = select(client, owner, "b", "a", 7)
    assert result.status_code == 503 and "HOLD" in result.text
    assert client.get("/api/campaigns").status_code == 503
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT active_campaign_id,generation FROM instance_state").fetchone() == ("b", 8)
        assert db.execute("SELECT DISTINCT seq FROM scenes").fetchall() == [(17,)]
