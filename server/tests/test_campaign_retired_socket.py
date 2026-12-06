"""F03: real authenticated sockets cannot mutate after lifecycle retirement."""

import asyncio
import json
import sqlite3
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.websockets import WebSocketDisconnect

from app import campaign_context, campaign_lifecycle as lifecycle, main, media_access, scene_fog, visual_lighting
from app.hub import hub
from .test_campaign_isolation import worlds, game_headers, owner_headers  # noqa: F401
from .test_campaign_lifecycle import scope_for


def dump(database):
    with sqlite3.connect(database) as db:
        return list(db.iterdump())


async def finish_publication():
    # A scene event precedes the final campaign publication. Wait for the whole
    # admitted operation before tearing down this unrelated test connection.
    async with lifecycle.operation():
        pass
    # PB-11 producers release admission after accepting the publication. Wait
    # for this precondition's actual delivery before observing retirement.
    receipts = [d.last_receipt for d in hub._deliveries.values() if d.last_receipt is not None]
    if receipts:
        assert all(await asyncio.gather(*receipts))


@pytest.mark.parametrize("cancel", [False, True], ids=["deadline", "cancelled"])
@pytest.mark.parametrize("command,payload", [
    ("scene.update", {"name": "RETIRED MUTATION"}),
    ("character.create", {"name": "RETIRED PRIVATE CHARACTER"}),
])
def test_retired_real_socket_cannot_mutate_after_failed_select(worlds, monkeypatch, cancel, command, payload):
    client, tokens, database = worlds
    owner = owner_headers(client)
    binding = game_headers(client, tokens["a"])
    headers = {**owner, "cookie": f"lanterna_owner={client.cookies['lanterna_owner']}",
               "content-type": "application/json", "x-laterna-campaign-id": "a",
               "x-laterna-campaign-generation": "7"}
    monkeypatch.setattr(lifecycle, "SELECT_SECONDS", .15)
    monkeypatch.setattr(scene_fog, "_fog_history", {})
    monkeypatch.setattr(visual_lighting, "_settings", {})
    # Isolate transient preview maps while retaining the exact object captured
    # by the production dispatcher at composition time.
    for name in ("streams", "last"):
        monkeypatch.setattr(main.previews, name, {})
    from collections import OrderedDict, defaultdict
    for name in ("closed", "latest"):
        monkeypatch.setattr(main.previews, name, OrderedDict())
    monkeypatch.setattr(main.previews, "epoch", defaultdict(int))

    with client.websocket_connect("/ws/scene/sa?campaign_id=a&generation=7", headers=binding) as first_client:
        for _ in range(3):
            first_client.receive_json()
        with client.websocket_connect("/ws/scene/sa?campaign_id=a&generation=7", headers=binding) as second_client:
            for _ in range(3):
                second_client.receive_json()

            async def check():
                peers = hub.connections()
                assert len(peers) == 2
                _, first, first_actor = peers[0]
                _, second, actor = peers[1]
                async with main.projection_session() as db:
                    assert await campaign_context.current(db, actor, scene_id="sa")
                    assert actor.session and first_actor.session == actor.session
                await main.handle_raw(first, "sa", first_actor, json.dumps({
                    "id": "preview-before-select", "name": "token.preview", "payload": {
                        "id": "token-a", "drag_id": str(uuid4()), "step": 1,
                        "base_seq": 17, "x": 80, "y": 80}}))
                await finish_publication()
                assert main.previews.streams and main.previews.latest and main.previews.last
                scene_fog._fog_history["sa"] = ["synthetic undo"]
                visual_lighting._settings["sa"] = {"ambient": "full", "sources": []}
                media_access._pending["synthetic.png"] = (actor.id, actor.session, "a", float("inf"))
                before = dump(database)
                entered, finished = asyncio.Event(), asyncio.Event()
                second_messages = []
                original_send = second.send_json
                original_close = second.close
                second_closed = False

                async def hung_close(**kwargs):
                    entered.set()
                    try:
                        await asyncio.Event().wait()
                    finally:
                        finished.set()

                async def tracked_send(message, **kwargs):
                    second_messages.append(message)
                    await original_send(message, **kwargs)

                async def tracked_close(**kwargs):
                    nonlocal second_closed
                    second_closed = True
                    await original_close(**kwargs)

                monkeypatch.setattr(first, "close", hung_close)
                monkeypatch.setattr(second, "send_json", tracked_send)
                monkeypatch.setattr(second, "close", tracked_close)
                responses = []
                body_sent = False

                async def receive():
                    nonlocal body_sent
                    if not body_sent:
                        body_sent = True
                        return {"type": "http.request", "body": b"{}", "more_body": False}
                    await asyncio.Event().wait()

                async def send(message):
                    responses.append(message)

                task = asyncio.create_task(main.app(
                    scope_for("/api/campaigns/b/select", headers, method="POST"), receive, send))
                await asyncio.wait_for(entered.wait(), 2)
                assert not hub.connections()
                assert not second_closed, "second transport is physically open after retirement"
                if cancel:
                    task.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await task
                else:
                    await task
                    assert next(m["status"] for m in responses if m["type"] == "http.response.start") == 409
                assert finished.is_set() and task.done() and not lifecycle._hold
                assert not second_closed
                assert dump(database) == before, "failed select preserves all confirmed writes"
                async with main.projection_session() as db:
                    assert await campaign_context.active_pair(db) == ("a", 7)
                    assert await campaign_context.current(db, actor, scene_id="sa"), "session remains valid"
                denied = False
                try:
                    # The exact production inbound entry point, real server WS,
                    # and valid captured principal; only the connection retired.
                    await main.handle_raw(second, "sa", actor, json.dumps({
                        "id": "retired-command", "name": command, "payload": payload}))
                except WebSocketDisconnect:
                    denied = True
                assert dump(database) == before, "retired transport must not mutate DB or seq"
                assert denied
                await hub.broadcast_all({"type": "character", "character": {"name": "PRIVATE AFTER RETIREMENT"}})
                assert all(m["type"] == "auth_required" for m in second_messages)
                assert not main.previews.streams and not main.previews.latest and not main.previews.last
                assert not main.previews.closed
                assert "sa" not in scene_fog._fog_history and "sa" not in visual_lighting._settings
                assert "synthetic.png" not in media_access._pending
                assert not hub.connections()

            client.portal.call(check)
            # The valid cookie has not been revoked: a new registered transport
            # still works in unchanged campaign A after the failed select.
            with client.websocket_connect("/ws/scene/sa?campaign_id=a&generation=7", headers=binding) as fresh:
                for _ in range(3):
                    fresh.receive_json()
                fresh.send_text(json.dumps({"id": "fresh-command", "name": "scene.update",
                                            "payload": {"name": "FRESH AUTHORIZED"}}))
                reply = fresh.receive_json()
                assert reply["name"] == "scene.updated" and reply["seq"] == 18
                client.portal.call(finish_publication)
            with sqlite3.connect(database) as db:
                assert db.execute("SELECT name,seq FROM scenes WHERE id='sa'").fetchone() == ("FRESH AUTHORIZED", 18)


def test_select_cancelled_during_prefetch_preserves_registered_transport(worlds, monkeypatch):
    client, tokens, database = worlds
    owner = owner_headers(client)
    binding = game_headers(client, tokens["a"])
    headers = {**owner, "cookie": f"lanterna_owner={client.cookies['lanterna_owner']}",
               "content-type": "application/json", "x-laterna-campaign-id": "a",
               "x-laterna-campaign-generation": "7"}
    with client.websocket_connect("/ws/scene/sa?campaign_id=a&generation=7", headers=binding) as ws:
        for _ in range(3):
            ws.receive_json()

        async def check():
            peers = hub.connections()
            assert len(peers) == 1
            entered, finished = asyncio.Event(), asyncio.Event()
            original = AsyncSession.scalars
            original_close = AsyncSession.close
            reading = []
            session_closed = asyncio.Event()
            before = dump(database)
            saved_pending = dict(media_access._pending)

            async def held(db, statement, *args, **kwargs):
                if str(statement).startswith("SELECT scenes.id") and len(statement.selected_columns) == 1:
                    reading.append(db)
                    entered.set()
                    try:
                        await asyncio.Event().wait()
                    finally:
                        finished.set()
                return await original(db, statement, *args, **kwargs)

            async def tracked_close(db):
                await original_close(db)
                if reading and db is reading[0]:
                    session_closed.set()

            monkeypatch.setattr(AsyncSession, "scalars", held)
            monkeypatch.setattr(AsyncSession, "close", tracked_close)
            body_sent = False

            async def receive():
                nonlocal body_sent
                if not body_sent:
                    body_sent = True
                    return {"type": "http.request", "body": b"{}", "more_body": False}
                await asyncio.Event().wait()

            async def send(message):
                raise AssertionError("cancelled prefetch must not publish a success response")

            task = asyncio.create_task(main.app(
                scope_for("/api/campaigns/b/select", headers, method="POST"), receive, send))
            await asyncio.wait_for(entered.wait(), 2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert finished.is_set() and task.done()
            assert session_closed.is_set(), "production dependency must finish closing its read session"
            assert hub.connections() == peers, "prefetch cancellation precedes any retirement"
            assert dict(media_access._pending) == saved_pending
            assert dump(database) == before and not lifecycle._hold
            monkeypatch.setattr(AsyncSession, "scalars", original)
            monkeypatch.setattr(AsyncSession, "close", original_close)

        client.portal.call(check)
        ws.send_text(json.dumps({"id": "still-connected", "name": "scene.update",
                                 "payload": {"name": "UNCHANGED AUTHORITY"}}))
        reply = ws.receive_json()
        assert reply.get("name") == "scene.updated" and reply["seq"] == 18, reply
        client.portal.call(finish_publication)
