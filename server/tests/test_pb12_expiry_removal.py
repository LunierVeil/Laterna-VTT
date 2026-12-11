"""Correction 02: real WS expiry -> destructive command, under controlled time."""
import asyncio
import json
from datetime import datetime, timedelta, timezone

import pytest
from starlette.websockets import WebSocketDisconnect

from app import access_policy as policy, db as persistence, main
from app.campaign_lifecycle import operation
from app.hub import hub
from app.models import AccessGrant, Character, User
from .test_access_policy_b1 import client, _ws_send, _create_player
from .test_pb12_corrections import setup


@pytest.mark.parametrize("command", ["grant.revoke", "character.delete"])
@pytest.mark.parametrize("alternative", [False, True])
def test_expiry_before_removal_two_tabs_no_id_leak_and_authorized_reconnect(client, monkeypatch, command, alternative):
    """REG-08/09/10/28: both delivered tabs purge, outsiders learn no ID."""
    clock = [datetime.now(timezone.utc)]
    monkeypatch.setattr(policy, "_now_utc", lambda: clock[0])
    notify = main.notify_expired_temp_grants
    async def controlled_tick(*, character_id=None):
        # The scheduled tick cannot win the race. A command's targeted drain
        # still executes through the production notifier and lifecycle.
        if character_id is not None:
            before = {ws: delivery.expiry_cursor for ws, delivery in hub._deliveries.items()}
            await notify(character_id=character_id)
            for ws, delivery in hub._deliveries.items():
                if ws in before and not delivery.retired:
                    assert delivery.expiry_cursor == before[ws], "targeted drain must not skip unrelated expiries"
    monkeypatch.setattr(main, "notify_expired_temp_grants", controlled_tick)
    gm, sid, player, uid = setup(client)
    outsider, outsider_id = _create_player(client, gm, sid, "Outsider-" + uid[:8])
    with client.websocket_connect(f"/ws/scene/{sid}", headers=gm) as master, \
         client.websocket_connect(f"/ws/scene/{sid}", headers=player) as first, \
         client.websocket_connect(f"/ws/scene/{sid}", headers=player) as second, \
         client.websocket_connect(f"/ws/scene/{sid}", headers=outsider) as stranger:
        for ws in (master, first, second, stranger):
            ws.receive_json(); ws.receive_json()
        cid = _ws_send(master, "character.create", {"name": "Expired private DTO"})["payload"]["character"]["id"]
        independent = _ws_send(first, "character.create", {"name": "Independent own sheet"})["payload"]["character"]["id"]
        if alternative:
            _ws_send(master, "acl.set", {"object_kind": "character", "object_id": cid, "mode": "selected", "user_ids": [uid]})
        grant = _ws_send(master, "grant.create", {"user_id": uid, "grant_kind": "object_temp", "target_kind": "character", "target_id": cid, "expires_in_seconds": 60})["payload"]["grant"]["id"]
        # Prove the private DTO reached BOTH tabs before expiry. This also
        # drains accepted protected frames before the clock changes.
        for ws in (first, second):
            while True:
                message = ws.receive_json()
                if message.get("type") == "character" and message["character"]["id"] == cid:
                    assert message["character"]["access_tier"] == ("reader" if alternative else "temp_reader")
                    break
        async def drain():
            async with operation():
                receipts = [d.last_receipt for d in hub._deliveries.values() if d.last_receipt is not None]
            async with asyncio.timeout(5):
                assert all(await asyncio.gather(*receipts))
        client.portal.call(drain)
        clock[0] += timedelta(seconds=120)
        payload = {"grant_id": grant} if command == "grant.revoke" else {"id": cid}
        result = _ws_send(master, command, payload)
        assert result["type"] != "error"
        # A manual delayed tick comes AFTER the committed revoke/delete.
        client.portal.call(notify)
        client.portal.call(notify)
        if not alternative:
            async def no_stale_transports():
                async with operation():
                    return not any(actor.id == uid for _, _, actor in hub.transports())
            assert client.portal.call(no_stale_transports), "expired DTO transports must retire before grant evidence disappears"
            for ws in (first, second):
                with pytest.raises(WebSocketDisconnect) as closed:
                    while True:
                        message = ws.receive_json()
                        assert cid not in json.dumps(message)
                assert closed.value.code == 1013
        else:
            for index, ws in enumerate((first, second)):
                marker = f"alternative-marker-{index}"
                ws.send_text(json.dumps({"id": marker, "name": "grant.create", "payload": {}}))
                deleted = []
                while True:
                    message = ws.receive_json()
                    assert message.get("type") != "character_revoked"
                    if message.get("type") == "character_deleted":
                        deleted.append(message["id"])
                    if message.get("cmd_id") == marker:
                        assert message["type"] == "error"  # live authorized transport
                        break
                assert deleted == ([cid] if command == "character.delete" else [])
            assert client.get(f"/api/characters/{cid}", headers=player).status_code == (200 if command == "grant.revoke" else 404)
        # The outsider's marker proves all prior messages can be inspected
        # without sleeping or waiting for the heartbeat.
        stranger.send_text(json.dumps({"id": "outsider-marker", "name": "grant.create", "payload": {}}))
        while True:
            message = stranger.receive_json()
            assert cid not in json.dumps(message)
            if message.get("cmd_id") == "outsider-marker":
                assert message["type"] == "error"
                break
        assert client.get(f"/api/characters/{independent}", headers=player).status_code == 200
    # Fresh admission begins after expiry. Its catalog excludes revoked data,
    # still includes independent projections, and repeated ticks never loop.
    with client.websocket_connect(f"/ws/scene/{sid}", headers=player) as reconnected:
        reconnected.receive_json(); reconnected.receive_json()
        client.portal.call(notify)
        client.portal.call(notify)
        assert _ws_send(reconnected, "grant.create", {})["type"] == "error"
        catalog = client.get("/api/characters", headers=player).json()
        ids = {dto["id"] for dto in catalog}
        assert independent in ids
        assert (cid in ids) is (alternative and command == "grant.revoke")
