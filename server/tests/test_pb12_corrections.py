"""Correction 01: deterministic real REST/WS + isolated SQLite evidence."""
import asyncio
import json
from uuid import uuid4
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, update, text
from starlette.websockets import WebSocketDisconnect

from app import access_policy as policy, db as persistence, main
from app.campaign_context import resolve
from app.campaign_lifecycle import operation
from app.gameplay_visibility import Witnessed
from app.hub import hub
from app.models import AccessGrant, Campaign, Character, ObjectAcl, ObjectAclTarget, Scene, Token, User
from .test_access_policy_b1 import client, _login_gm, _create_player, _active_scene_id, _ws_send, _upload


def setup(client):
    gm, _ = _login_gm(client)
    scene = _active_scene_id(client, gm)
    player, uid = _create_player(client, gm, scene, "Correction-" + uuid4().hex[:12])
    return gm, scene, player, uid


@pytest.mark.parametrize("source", ["hidden", "inactive", "visible"])
def test_f01_committed_token_source_read_authorization_and_rollback(client, source):
    """REG-11/25: real HTTP media denial and WS attachment rollback."""
    gm, sid, player, uid = setup(client)
    url = _upload(client, gm)
    async def seed():
        async with persistence.SessionLocal() as db:
            scene = await db.get(Scene, sid)
            target = sid
            if source == "inactive":
                other = Scene(campaign_id=scene.campaign_id, name="Inactive")
                db.add(other)
                await db.flush()
                target = other.id
            db.add(Token(scene_id=target, owner_id=uid, image_url=url, layer="gm" if source == "hidden" else "tokens"))
            await db.commit()
    client.portal.call(seed)
    assert client.get(url, headers=player).status_code == (200 if source == "visible" else 404)
    with client.websocket_connect(f"/ws/scene/{sid}", headers=player) as ws:
        ws.receive_json(); ws.receive_json()
        created = _ws_send(ws, "character.create", {"name": "Attachment target"})
        cid = created["payload"]["character"]["id"]
        before = client.get(f"/api/characters/{cid}", headers=player).json()
        result = _ws_send(ws, "character.update", {"id": cid, "set": {"portrait": url, "notes": "atomic"}})
        if source == "visible":
            assert result["type"] == "character"
            assert result["character"]["data"]["portrait"] == url
        else:
            assert result["type"] == "error"
            assert client.get(f"/api/characters/{cid}", headers=player).json() == before
        own = _upload(client, player)
        assert _ws_send(ws, "character.update", {"id": cid, "set": {"portrait": own}})["type"] == "character"
        assert _ws_send(ws, "character.update", {"id": cid, "set": {"notes": "same field preserved"}})["type"] == "character"


@pytest.mark.parametrize("route", ["list", "search", "item"])
@pytest.mark.parametrize("alternative", [False, True])
def test_f02_expiry_after_dto_before_http_headers(client, monkeypatch, route, alternative):
    gm, sid, player, uid = setup(client)
    with client.websocket_connect(f"/ws/scene/{sid}", headers=gm) as ws:
        ws.receive_json(); ws.receive_json()
        cid = _ws_send(ws, "character.create", {"name": "Delayed secret"})["payload"]["character"]["id"]
        _ws_send(ws, "grant.create", {"user_id": uid, "grant_kind": "object_temp", "target_kind": "character", "target_id": cid, "expires_in_seconds": 60})
        if alternative:
            _ws_send(ws, "acl.set", {"object_kind": "character", "object_id": cid, "mode": "all"})
    original = main.project_character_for
    future = datetime.now(timezone.utc) + timedelta(seconds=120)
    projected = []
    def delayed(character, access):
        dto = original(character, access)
        projected.append(dto)
        # Wall clock passes AFTER protected DTO formation, with no DB mutation.
        if character.id == cid:
            monkeypatch.setattr(policy, "_now_utc", lambda: future)
        return dto
    monkeypatch.setattr(main, "project_character_for", delayed)
    url = f"/api/characters/{cid}" if route == "item" else "/api/characters?q=Delayed" if route == "search" else "/api/characters"
    response = client.get(url, headers=player)
    assert any(dto["id"] == cid and dto["name"] == "Delayed secret" for dto in projected)
    if alternative:
        assert response.status_code == 200
        assert "Delayed secret" in response.text
    else:
        assert response.status_code == (404 if route == "item" else 409)
        assert "Delayed secret" not in response.text
        assert cid not in response.text


@pytest.mark.parametrize("command,corruption", [
    ("character.delete", "missing_target_user"),
    ("character.delete", "missing_grantee"),
    ("character.delete", "missing_creator"),
    ("player.delete", "missing_parent_acl"),
    ("player.delete", "missing_object"),
    ("player.delete", "foreign_creator"),
    ("player.delete", "invalid_override"),
])
def test_f04_corrupt_chain_ws_delete_rolls_back_every_row(client, command, corruption):
    """REG-03: inject corruption in SQLite; assert full database equality after WS error."""
    gm, sid, player, uid = setup(client)
    with client.websocket_connect(f"/ws/scene/{sid}", headers=gm) as ws:
        ws.receive_json(); ws.receive_json()
        cid = _ws_send(ws, "character.create", {"name": "Protected cleanup", "owner_id": uid})["payload"]["character"]["id"]
        _ws_send(ws, "acl.set", {"object_kind": "character", "object_id": cid, "mode": "selected", "user_ids": [uid]})
        gid = _ws_send(ws, "grant.create", {"user_id": uid, "grant_kind": "object_temp", "target_kind": "character", "target_id": cid, "expires_in_seconds": 60})["payload"]["grant"]["id"]
        async def drain_fixture_delivery():
            # grant.create replies before Character/permissions fanout finishes.
            # Capture complete publication tails under admission; wait outside
            # it so actual-send guards finish before raw SQLite corruption.
            async with operation():
                receipts = [d.last_receipt for d in hub._deliveries.values() if d.last_receipt is not None]
            async with asyncio.timeout(5):
                assert all(await asyncio.gather(*receipts))
        client.portal.call(drain_fixture_delivery)
        original = {}
        async def inject():
            async with persistence.SessionLocal() as db:
                acl = (await db.scalars(select(ObjectAcl).where(ObjectAcl.object_id == cid))).one()
                original["acl_id"] = acl.id
                original["creator"] = (await db.get(AccessGrant, gid)).created_by
                if corruption == "missing_target_user":
                    await db.execute(update(ObjectAclTarget).where(ObjectAclTarget.acl_id == acl.id).values(user_id="absent"))
                elif corruption == "missing_grantee":
                    await db.execute(update(AccessGrant).where(AccessGrant.id == gid).values(user_id="absent"))
                elif corruption in {"missing_creator", "foreign_creator"}:
                    creator = "absent"
                    if corruption == "foreign_creator":
                        foreign = Campaign(name="Foreign")
                        db.add(foreign); await db.flush()
                        foreign_user = User(campaign_id=foreign.id, name="Foreign creator", password_hash="synthetic", is_gm=True)
                        db.add(foreign_user); await db.flush()
                        creator = foreign_user.id
                    await db.execute(update(AccessGrant).where(AccessGrant.id == gid).values(created_by=creator))
                elif corruption == "missing_parent_acl":
                    await db.execute(update(ObjectAclTarget).where(ObjectAclTarget.acl_id == acl.id).values(acl_id="absent"))
                elif corruption == "missing_object":
                    acl.object_id = "absent"
                else:
                    await db.execute(text("PRAGMA ignore_check_constraints=ON"))
                    await db.execute(text("INSERT INTO user_permission_overrides VALUES (:campaign, :user, 'map.draw', 'corrupt', 'bad')"), {"campaign": acl.campaign_id, "user": uid})
                await db.commit()
                await db.execute(text("PRAGMA ignore_check_constraints=OFF"))
        async def snapshot():
            async with persistence.SessionLocal() as db:
                tables = [r[0] for r in (await db.execute(text("SELECT name FROM sqlite_schema WHERE type='table' AND name NOT GLOB 'sqlite_*'"))).all()]
                return {t: (await db.execute(text('SELECT * FROM "' + t + '" ORDER BY rowid'))).all() for t in tables}
        async def restore_injected_rows():
            # This shared temporary DB must pass the next lifespan's preflight.
            # Repair only injected fixture corruption, after rollback equality
            # was asserted; never reset the DB or bypass production checks.
            async with persistence.SessionLocal() as db:
                aid = original["acl_id"]
                if corruption == "missing_target_user":
                    await db.execute(update(ObjectAclTarget).where(ObjectAclTarget.acl_id == aid, ObjectAclTarget.user_id == "absent").values(user_id=uid))
                elif corruption == "missing_grantee":
                    await db.execute(update(AccessGrant).where(AccessGrant.id == gid).values(user_id=uid))
                elif corruption in {"missing_creator", "foreign_creator"}:
                    await db.execute(update(AccessGrant).where(AccessGrant.id == gid).values(created_by=original["creator"]))
                elif corruption == "missing_parent_acl":
                    await db.execute(update(ObjectAclTarget).where(ObjectAclTarget.acl_id == "absent", ObjectAclTarget.user_id == uid).values(acl_id=aid))
                elif corruption == "missing_object":
                    await db.execute(update(ObjectAcl).where(ObjectAcl.id == aid).values(object_id=cid))
                else:
                    await db.execute(text("DELETE FROM user_permission_overrides WHERE user_id=:user AND permission_key='map.draw'"), {"user": uid})
                await db.commit()
        try:
            client.portal.call(inject)
            before = client.portal.call(snapshot)
            result = _ws_send(ws, command, {"id": cid if command == "character.delete" else uid})
            assert result["type"] == "error"
            assert client.portal.call(snapshot) == before
        finally:
            client.portal.call(restore_injected_rows)


def test_reg07_actual_queued_access_stamp_blocks_owner_downgrade(client):
    """PB12-AC-12/REG-07: accepted FIFO -> ownership mutation -> actual 1013."""
    gm, sid, player, uid = setup(client)
    with client.websocket_connect(f"/ws/scene/{sid}", headers=gm) as ws:
        ws.receive_json(); ws.receive_json()
        cid = _ws_send(ws, "character.create", {"name": "Queued private notes", "owner_id": uid})["payload"]["character"]["id"]
        _ws_send(ws, "acl.set", {"object_kind": "character", "object_id": cid, "mode": "all"})
    with client.websocket_connect(f"/ws/scene/{sid}", headers=player) as ws:
        ws.receive_json(); ws.receive_json()
        async def enqueue_then_revoke():
            async with operation():
                _, peer, actor = next(p for p in hub.transports() if p[2].id == uid)
                async with persistence.SessionLocal() as db:
                    ctx = await resolve(db, actor.session)
                    char = await db.get(Character, cid)
                    access = await policy.resolve_character_access(db, ctx, char)
                    stale = Witnessed({"type": "character", "character": policy.project_character_for(char, access)}, None, access_stamp=access.stamp(char))
                    assert await hub.send(peer, stale)
                    char.owner_id = None
                    await db.commit()
        client.portal.call(enqueue_then_revoke)
        with pytest.raises(WebSocketDisconnect) as closed:
            while True:
                msg = ws.receive_json()
                assert msg.get("type") != "character"
        assert closed.value.code == 1013
    assert client.get(f"/api/characters/{cid}", headers=player).json()["access_tier"] == "reader"


def test_f03_expiry_unknown_id_two_tabs_resync_reconnect_restart(client, monkeypatch):
    """REG-08/09/10: expiry is ID-free, per tab; fresh reconnect never loops."""
    gm, sid, player, uid = setup(client)
    base = datetime.now(timezone.utc)
    with client.websocket_connect(f"/ws/scene/{sid}", headers=gm) as ws:
        ws.receive_json(); ws.receive_json()
        cid = _ws_send(ws, "character.create", {"name": "Never delivered"})["payload"]["character"]["id"]
    with client.websocket_connect(f"/ws/scene/{sid}", headers=player) as a, client.websocket_connect(f"/ws/scene/{sid}", headers=player) as b:
        for ws in (a,b): ws.receive_json(); ws.receive_json()
        async def seed():
            async with persistence.SessionLocal() as db:
                char = await db.get(Character, cid)
                db.add(AccessGrant(campaign_id=char.campaign_id, user_id=uid, grant_kind="object_temp", target_kind="character", target_id=cid, created_at=base, expires_at=base+timedelta(seconds=30)))
                await db.commit()
        client.portal.call(seed)
        monkeypatch.setattr(policy, "_now_utc", lambda: base + timedelta(seconds=60))
        policy.clear_expired_grant_tracking()  # restart cannot prove prior delivery
        client.portal.call(main.notify_expired_temp_grants)
        for ws in (a,b):
            with pytest.raises(WebSocketDisconnect) as closed:
                while True:
                    message=ws.receive_json()
                    assert cid not in json.dumps(message)
            assert closed.value.code == 1013
    with client.websocket_connect(f"/ws/scene/{sid}", headers=player) as ws:
        ws.receive_json(); ws.receive_json()
        client.portal.call(main.notify_expired_temp_grants)
        assert _ws_send(ws, "character.create", {"name": "Fresh connection"})["type"] == "reply"


def test_f03_more_than_4096_expiries_progress_without_duplicates(client):
    """REG-08/09/10: bounded keyset scan keeps alternative access, scans tail."""
    gm, sid, player, uid = setup(client)
    async def verify():
        base=datetime.now(timezone.utc)-timedelta(seconds=120)
        async with persistence.SessionLocal() as db:
            user=await db.get(User,uid)
            char=Character(campaign_id=user.campaign_id,owner_id=uid,name="Independent owner")
            db.add(char);await db.flush()
            db.add_all([AccessGrant(id=f"expired-{i:05}",campaign_id=user.campaign_id,user_id=uid,grant_kind="object_temp",target_kind="character",target_id=char.id,created_at=base,expires_at=base+timedelta(seconds=60)) for i in range(4100)])
            await db.commit()
            now=base+timedelta(seconds=90)
            cursor=(base,"")
            lost,cursor=await policy.expired_temp_batch(db,user.campaign_id,uid,cursor,now=now)
            assert not lost and cursor[1]=="expired-04095"
            lost,cursor=await policy.expired_temp_batch(db,user.campaign_id,uid,cursor,now=now)
            assert not lost and cursor==(now,"")
            assert await policy.expired_temp_batch(db,user.campaign_id,uid,cursor,now=now)==(False,cursor)
    client.portal.call(verify)


def test_f03_publication_failure_uses_existing_fail_closed(client, monkeypatch):
    gm, sid, player, uid = setup(client)
    with client.websocket_connect(f"/ws/scene/{sid}", headers=player) as ws:
        ws.receive_json(); ws.receive_json()
        async def broken(*args, **kwargs):
            raise RuntimeError("synthetic expiry publication failure")
        monkeypatch.setattr(policy, "expired_temp_batch", broken)
        with pytest.raises(RuntimeError, match="synthetic expiry"):
            client.portal.call(main.notify_expired_temp_grants)
        with pytest.raises(WebSocketDisconnect) as closed:
            while True:
                ws.receive_json()
        assert closed.value.code == 1013


@pytest.mark.parametrize("column,value", [("revision", "bad"), ("updated_at", "bad")])
def test_f06_corrupt_acl_cannot_authorize_or_partially_mutate(client, column, value):
    gm, sid, player, uid = setup(client)
    with client.websocket_connect(f"/ws/scene/{sid}", headers=gm) as ws:
        ws.receive_json(); ws.receive_json()
        cid = _ws_send(ws, "character.create", {"name": "Corrupt persisted ACL"})["payload"]["character"]["id"]
        _ws_send(ws, "acl.set", {"object_kind": "character", "object_id": cid, "mode": "all"})
        async def read_original():
            async with persistence.SessionLocal() as db:
                return (await db.execute(text(f"SELECT {column} FROM object_acls WHERE object_id=:id"), {"id": cid})).scalar_one()
        original = client.portal.call(read_original)
        async def drain_fixture_delivery():
            # acl.set replies before its Character fanout finishes. Capture
            # receipts after full publication under the existing admission,
            # then release it so actual-send guards can drain before raw SQL.
            async with operation():
                receipts = [d.last_receipt for d in hub._deliveries.values() if d.last_receipt is not None]
            async with asyncio.timeout(5):
                assert all(await asyncio.gather(*receipts))
        client.portal.call(drain_fixture_delivery)
        async def restore_injected_value():
            async with persistence.SessionLocal() as db:
                await db.execute(text(f"UPDATE object_acls SET {column}=:value WHERE object_id=:id"), {"value": original, "id": cid})
                await db.commit()
        async def inject():
            async with persistence.SessionLocal() as db:
                await db.execute(text("PRAGMA ignore_check_constraints=ON"))
                await db.execute(text(f"UPDATE object_acls SET {column}=:value WHERE object_id=:id"), {"value": value, "id": cid})
                await db.commit()
                await db.execute(text("PRAGMA ignore_check_constraints=OFF"))
        try:
            client.portal.call(inject)
            assert client.get(f"/api/characters/{cid}", headers=player).status_code == 404
            assert _ws_send(ws, "acl.set", {"object_kind": "character", "object_id": cid, "mode": "selected", "user_ids": [uid]})["type"] == "error"
            async def unchanged():
                async with persistence.SessionLocal() as db:
                    return (await db.execute(text(f"SELECT mode,{column} FROM object_acls WHERE object_id=:id"), {"id": cid})).one()
            assert tuple(client.portal.call(unchanged)) == ("all", value)
        finally:
            client.portal.call(restore_injected_value)
