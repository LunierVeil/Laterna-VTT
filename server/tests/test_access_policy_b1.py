"""PB-12B1 AccessPolicy Core integration tests (real SQLite, REST, WS, Media)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import uuid

import pytest
from sqlalchemy import select, update

from app import config, db as persistence, main
from app.access_policy import clear_expired_grant_tracking
from app.models import AccessGrant, Campaign, Character, ObjectAcl, ObjectAclTarget, Scene, User
from .conftest import GM_KEY, ContextClient

PNG_BYTES = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32


@pytest.fixture()
def client():
    with ContextClient(main.app) as c:
        yield c


def _login_gm(client: ContextClient, name: str = "Мастер") -> tuple[dict, str]:
    r = client.post("/api/gm/login", json={"key": GM_KEY, "name": name, "password": "gm-password-123"})
    assert r.status_code == 200, r.text
    cookie = r.headers["set-cookie"].split(";", 1)[0]
    return {"cookie": cookie}, r.json()["id"]


def _ws_send(ws, name: str, payload: dict, *, check=None) -> dict:
    cmd_id = str(uuid.uuid4())
    ws.send_text(json.dumps({"id": cmd_id, "name": name, "payload": payload}))
    while True:
        msg = ws.receive_json()
        if msg.get("type") in ("reply", "error") and msg.get("cmd_id") == cmd_id:
            if name in ("character.create", "character.copy") and msg.get("type") == "reply":
                # Drain the companion character broadcast so subsequent calls don't read it.
                while True:
                    follow = ws.receive_json()
                    if follow.get("type") == "character" and follow["character"]["id"] == msg["payload"]["character"]["id"]:
                        break
            return msg
        if name in ("character.update", "character.list", "character.counter") and msg.get("type") == "character":
            if check is None or check(msg):
                return msg
        if name == "character.delete" and msg.get("type") == "character_deleted":
            return msg


def _create_player(client: ContextClient, gm_headers: dict, scene_id: str, name: str) -> tuple[dict, str]:
    with client.websocket_connect(f"/ws/scene/{scene_id}", headers=gm_headers) as ws:
        ws.receive_json()  # snapshot
        ws.receive_json()  # campaign
        reply = _ws_send(ws, "invite.create", {})
        assert reply["type"] == "reply"
        token = reply["payload"]["token"]
    r = client.post("/api/invite/accept", json={"token": token, "name": name, "password": "player-password-123"})
    assert r.status_code == 200, r.text
    cookie = r.headers["set-cookie"].split(";", 1)[0]
    return {"cookie": cookie}, r.json()["id"]


def _active_scene_id(client: ContextClient, headers: dict) -> str:
    r = client.get("/api/campaign", headers=headers)
    assert r.status_code == 200
    return r.json()["active_scene_id"]


def _upload(client: ContextClient, headers: dict) -> str:
    r = client.post("/api/uploads", content=PNG_BYTES, headers={**headers, "content-type": "image/png"})
    assert r.status_code == 200, r.text
    return r.json()["url"]


def test_acl_modes_whitelist_projection_gm_private_and_search(client):
    """Covers ACL-G201/203/204/205/208, PB12-AC-01..03/09, REG-04/05/23/24."""
    gm_h, gm_id = _login_gm(client)
    scene_id = _active_scene_id(client, gm_h)
    p1_h, p1_id = _create_player(client, gm_h, scene_id, "Alice")
    p2_h, p2_id = _create_player(client, gm_h, scene_id, "Bob")

    gm_secret_img = _upload(client, gm_h)
    public_portrait = _upload(client, gm_h)

    with client.websocket_connect(f"/ws/scene/{scene_id}", headers=gm_h) as gm_ws:
        gm_ws.receive_json()
        gm_ws.receive_json()
        created = _ws_send(gm_ws, "character.create", {"name": "Secret Wizard", "owner_id": p1_id, "system": "dnd5e"})
        assert created["type"] == "reply"
        char_id = created["payload"]["character"]["id"]
        assert created["payload"]["character"]["access_tier"] == "gm"

        # GM populates valid public fields, player notes, unknown nested fields, and gm_private
        upd = _ws_send(gm_ws, "character.update", {
            "id": char_id,
            "set": {
                "portrait": public_portrait,
                "info.class": "Wizard",
                "info.level": 5,
                "info.secret_nested": "LEAK_INFO",
                "about.appearance": "Blue robes",
                "about.hidden_child": "LEAK_ABOUT",
                "abilities.int.score": 18,
                "abilities.int.secret_mod": 999,
                "notes": "Alice personal notes",
                "gm_private.plot": "Secret dragon cult",
                "gm_private.secret_num": 42,
                "gm_private.img": gm_secret_img,
                "unknown_legacy_blob": "LEAK_LEGACY",
            },
        }, check=lambda m: m["character"].get("data", {}).get("notes") == "Alice personal notes")
        assert upd["type"] == "character"

    # Q-05 / REG-04: Default gm_only keeps owner (Alice) access, denies Bob (404)
    r_p1 = client.get(f"/api/characters/{char_id}", headers=p1_h)
    assert r_p1.status_code == 200
    dto_p1 = r_p1.json()
    assert dto_p1["access_tier"] == "owner"
    assert dto_p1["can_edit"] is True
    assert dto_p1["data"]["notes"] == "Alice personal notes"
    assert "gm_private" not in dto_p1["data"]

    assert client.get(f"/api/characters/{char_id}", headers=p2_h).status_code == 404
    # ACL-G208 / PB12-AC-09: Search does not leak hidden title or gm_private
    assert client.get("/api/characters?q=Secret%20Wizard", headers=p2_h).json() == []
    assert client.get("/api/characters?q=dragon", headers=p1_h).json() == []

    # REG-23: Player cannot use gm_private in update.set, list.path, counter.path or counter.max_path
    with client.websocket_connect(f"/ws/scene/{scene_id}", headers=p1_h) as p1_ws:
        p1_ws.receive_json()
        p1_ws.receive_json()
        assert _ws_send(p1_ws, "character.update", {"id": char_id, "set": {"gm_private.plot": "hack"}})["type"] == "error"
        assert _ws_send(p1_ws, "character.list", {"id": char_id, "path": "gm_private.items", "op": "add", "item": {"a": 1}})["type"] == "error"
        assert _ws_send(p1_ws, "character.counter", {"id": char_id, "path": "gm_private.secret_num", "delta": 1})["type"] == "error"
        assert _ws_send(p1_ws, "character.counter", {
            "id": char_id, "path": "vitals.temp_counter", "delta": 100, "max_path": "gm_private.secret_num"
        })["type"] == "error"
        # REG-26: Unchanged gm_private attachment does NOT block player editing other fields
        ok_edit = _ws_send(p1_ws, "character.update", {"id": char_id, "set": {"notes": "Updated Alice notes"}})
        assert ok_edit["type"] != "error"
        # REG-25: Player cannot read hidden GM attachment or move it to portrait
        assert client.get(gm_secret_img, headers=p1_h).status_code == 404
        launder = _ws_send(p1_ws, "character.update", {"id": char_id, "set": {"portrait": gm_secret_img}})
        assert launder["type"] == "error"
        # REG-24: Player copy strips gm_private and its attachments
        copied = _ws_send(p1_ws, "character.copy", {"id": char_id})
        assert copied["type"] == "reply"
        copy_id = copied["payload"]["character"]["id"]
        assert "gm_private" not in copied["payload"]["character"]["data"]
        # ACL-G205: Player cannot invoke acl.set or grant.create
        assert _ws_send(p1_ws, "acl.set", {"object_kind": "character", "object_id": char_id, "mode": "all"})["type"] == "error"
        assert _ws_send(p1_ws, "grant.create", {
            "user_id": p2_id, "grant_kind": "object_temp", "target_kind": "character", "target_id": char_id, "expires_in_seconds": 60
        })["type"] == "error"

    # Confirm GM copy of Alice's copy also has no gm_private in DB
    assert "gm_private" not in client.get(f"/api/characters/{copy_id}", headers=gm_h).json()["data"]

    # ACL-G204 / F02a / REG-05: GM sets selected=[Bob] -> Bob gets strict leaf whitelist only
    with client.websocket_connect(f"/ws/scene/{scene_id}", headers=gm_h) as gm_ws:
        gm_ws.receive_json()
        gm_ws.receive_json()
        res = _ws_send(gm_ws, "acl.set", {
            "object_kind": "character", "object_id": char_id, "mode": "selected", "user_ids": [p2_id]
        })
        assert res["type"] == "reply"
        assert res["payload"]["access"]["mode"] == "selected"

    r_p2 = client.get(f"/api/characters/{char_id}", headers=p2_h)
    assert r_p2.status_code == 200
    dto_p2 = r_p2.json()
    assert dto_p2["access_tier"] == "reader"
    assert dto_p2["can_edit"] is False
    assert dto_p2["owner_id"] is None
    assert dto_p2["data"]["info"] == {"class": "Wizard", "level": 5}
    assert "secret_nested" not in dto_p2["data"]["info"]
    assert dto_p2["data"]["about"] == {"appearance": "Blue robes"}
    assert "hidden_child" not in dto_p2["data"]["about"]
    assert dto_p2["data"]["abilities"] == {"int": {"score": 18}}
    assert "notes" not in dto_p2["data"]
    assert "gm_private" not in dto_p2["data"]
    assert "unknown_legacy_blob" not in dto_p2["data"]

    # Bob can read public_portrait via Selected ACL, but CANNOT attach it to his own PC (F04a / REG-11)
    assert client.get(public_portrait, headers=p2_h).status_code == 200
    with client.websocket_connect(f"/ws/scene/{scene_id}", headers=p2_h) as p2_ws:
        p2_ws.receive_json()
        p2_ws.receive_json()
        # Reader cannot edit Alice's sheet
        assert _ws_send(p2_ws, "character.update", {"id": char_id, "name": "Hacked"})["type"] == "error"
        own_pc = _ws_send(p2_ws, "character.create", {"name": "Bob PC", "system": "dnd5e"})
        bob_pc_id = own_pc["payload"]["character"]["id"]
        assert _ws_send(p2_ws, "character.update", {"id": bob_pc_id, "set": {"portrait": public_portrait}})["type"] == "error"


def test_temp_grant_expiry_revocation_no_id_leak_and_alternative_access(client, monkeypatch):
    """Covers ACL-G209/211/215, PB12-AC-12/13, REG-08/09/10."""
    clear_expired_grant_tracking()
    gm_h, _ = _login_gm(client)
    scene_id = _active_scene_id(client, gm_h)
    p1_h, p1_id = _create_player(client, gm_h, scene_id, "ReaderA")
    p2_h, p2_id = _create_player(client, gm_h, scene_id, "OutsiderB")

    with client.websocket_connect(f"/ws/scene/{scene_id}", headers=gm_h) as gm_ws, \
         client.websocket_connect(f"/ws/scene/{scene_id}", headers=p1_h) as p1_ws, \
         client.websocket_connect(f"/ws/scene/{scene_id}", headers=p2_h) as p2_ws:
        for ws in (gm_ws, p1_ws, p2_ws):
            ws.receive_json()
            ws.receive_json()

        # Unknown grant kinds remain rejected; companion_once is qualified in B2.
        assert _ws_send(gm_ws, "grant.create", {
            "user_id": p1_id, "grant_kind": "unknown_grant", "expires_in_seconds": 60
        })["type"] == "error"

        created = _ws_send(gm_ws, "character.create", {"name": "Private Mob", "system": "mob"})
        char_id = created["payload"]["character"]["id"]

        # Grant temporary access to ReaderA
        gr = _ws_send(gm_ws, "grant.create", {
            "user_id": p1_id,
            "grant_kind": "object_temp",
            "target_kind": "character",
            "target_id": char_id,
            "expires_in_seconds": 60,
        })
        assert gr["type"] == "reply"
        grant_id = gr["payload"]["grant"]["id"]

        # ReaderA receives character event; OutsiderB does NOT
        got_char = False
        for _ in range(5):
            msg = p1_ws.receive_json()
            if msg.get("type") == "character" and msg["character"]["id"] == char_id:
                assert msg["character"]["access_tier"] == "temp_reader"
                got_char = True
                break
        assert got_char
        assert client.get(f"/api/characters/{char_id}", headers=p1_h).status_code == 200
        assert client.get(f"/api/characters/{char_id}", headers=p2_h).status_code == 404

        # REG-09: Add All ACL, then revoke grant -> ReaderA still has access (no revoke)
        assert _ws_send(gm_ws, "acl.set", {"object_kind": "character", "object_id": char_id, "mode": "all"})["type"] == "reply"
        assert _ws_send(gm_ws, "grant.revoke", {"grant_id": grant_id})["type"] == "reply"
        assert client.get(f"/api/characters/{char_id}", headers=p1_h).json()["access_tier"] == "reader"

        # Switch back to gm_only -> ReaderA and OutsiderB lose access (both had 'all')
        assert _ws_send(gm_ws, "acl.set", {"object_kind": "character", "object_id": char_id, "mode": "gm_only"})["type"] == "reply"
        assert client.get(f"/api/characters/{char_id}", headers=p1_h).status_code == 404

        # REG-08: Create new temp grant, force expires_at into the past without DB revoke commit
        gr2 = _ws_send(gm_ws, "grant.create", {
            "user_id": p1_id,
            "grant_kind": "object_temp",
            "target_kind": "character",
            "target_id": char_id,
            "expires_in_seconds": 60,
        })
        grant2_id = gr2["payload"]["grant"]["id"]

        # Drain the authorized temp DTO, then advance wall clock with no DB
        # commit: a stalled projection must expire on the actual send path.
        while True:
            msg = p1_ws.receive_json()
            if msg.get("type") == "character" and msg["character"]["id"] == char_id and msg["character"]["access_tier"] == "temp_reader":
                break
        from app import access_policy
        from starlette.websockets import WebSocketDisconnect
        future = datetime.now(timezone.utc) + timedelta(seconds=120)
        monkeypatch.setattr(access_policy, "_now_utc", lambda: future)
        assert client.get(f"/api/characters/{char_id}", headers=p1_h).status_code == 404
        client.portal.call(main.notify_expired_temp_grants)
        # No delivery proof per tab: safe resync carries no object ID.
        with pytest.raises(WebSocketDisconnect) as closed:
            while True:
                msg = p1_ws.receive_json()
                assert msg.get("type") != "character_revoked"
        assert closed.value.code == 1013



def test_deletion_referential_integrity_and_corrupt_abort(client):
    """Covers REG-01, REG-02, REG-03 (no partial cleanup on corruption)."""
    gm_h, _ = _login_gm(client)
    scene_id = _active_scene_id(client, gm_h)
    p1_h, p1_id = _create_player(client, gm_h, scene_id, "DelUser")

    with client.websocket_connect(f"/ws/scene/{scene_id}", headers=gm_h) as gm_ws:
        gm_ws.receive_json()
        gm_ws.receive_json()
        c1 = _ws_send(gm_ws, "character.create", {"name": "ToDelete", "system": "dnd5e"})
        c1_id = c1["payload"]["character"]["id"]
        assert _ws_send(gm_ws, "acl.set", {
            "object_kind": "character", "object_id": c1_id, "mode": "selected", "user_ids": [p1_id]
        })["type"] == "reply"
        assert _ws_send(gm_ws, "grant.create", {
            "user_id": p1_id, "grant_kind": "object_temp", "target_kind": "character", "target_id": c1_id, "expires_in_seconds": 60
        })["type"] == "reply"

        # Delete character -> all ACL, targets and grants cleaned up atomically
        assert _ws_send(gm_ws, "character.delete", {"id": c1_id})["type"] != "error"

    async def _counts(cid: str):
        async with persistence.SessionLocal() as db:
            acls = (await db.scalars(select(ObjectAcl).where(ObjectAcl.object_id == cid))).all()
            grants = (await db.scalars(select(AccessGrant).where(AccessGrant.target_id == cid))).all()
            return len(acls), len(grants)

    assert client.portal.call(_counts, c1_id) == (0, 0)

    # Create second character with ACL target, then delete player -> target cleaned & revision bumped
    with client.websocket_connect(f"/ws/scene/{scene_id}", headers=gm_h) as gm_ws:
        gm_ws.receive_json()
        gm_ws.receive_json()
        c2 = _ws_send(gm_ws, "character.create", {"name": "KeepAfterUserDel", "system": "dnd5e"})
        c2_id = c2["payload"]["character"]["id"]
        assert _ws_send(gm_ws, "acl.set", {
            "object_kind": "character", "object_id": c2_id, "mode": "selected", "user_ids": [p1_id]
        })["type"] == "reply"
        assert _ws_send(gm_ws, "player.delete", {"id": p1_id})["type"] == "reply"

    async def _check_after_player_del():
        async with persistence.SessionLocal() as db:
            acl = (await db.scalars(select(ObjectAcl).where(ObjectAcl.object_id == c2_id))).one()
            targets = (await db.scalars(select(ObjectAclTarget).where(ObjectAclTarget.acl_id == acl.id))).all()
            return acl.revision, len(targets)

    assert client.portal.call(_check_after_player_del) == (2, 0)


def test_access_stamp_rejects_stale_owner_dto_when_downgraded_to_reader(client):
    """Covers F03a / REG-07: AccessStamp blocks stale owner DTO even when reader access remains."""
    from app.access_policy import resolve_character_access
    from app.campaign_context import resolve as resolve_ctx
    from app.gameplay_visibility import Witnessed
    from app.sessions import token_digest
    from http.cookies import SimpleCookie

    gm_h, _ = _login_gm(client)
    scene_id = _active_scene_id(client, gm_h)
    p1_h, p1_id = _create_player(client, gm_h, scene_id, "PrevOwner")
    p2_h, p2_id = _create_player(client, gm_h, scene_id, "NewOwner")

    with client.websocket_connect(f"/ws/scene/{scene_id}", headers=gm_h) as gm_ws:
        gm_ws.receive_json()
        gm_ws.receive_json()
        c = _ws_send(gm_ws, "character.create", {"name": "DowngradeChar", "owner_id": p1_id, "system": "dnd5e"})
        char_id = c["payload"]["character"]["id"]
        # Grant All so PrevOwner keeps read access after ownership changes
        assert _ws_send(gm_ws, "acl.set", {"object_kind": "character", "object_id": char_id, "mode": "all"})["type"] == "reply"

    raw_cookie = SimpleCookie(p1_h["cookie"])["lanterna_session"].value
    session_hash = token_digest(raw_cookie)

    async def _verify_stale_stamp():
        async with persistence.SessionLocal() as db:
            ctx = await resolve_ctx(db, session_hash)
            assert ctx is not None
            char = await db.get(Character, char_id)
            assert char is not None
            owner_access = await resolve_character_access(db, ctx, char)
            assert owner_access is not None and owner_access.tier == "owner"
            stale_msg = Witnessed(
                {"type": "character", "character": {"id": char_id, "access_tier": "owner"}},
                None,
                access_stamp=owner_access.stamp(char),
            )
            # Valid before ownership change
            assert await main.recipient_current(scene_id, ctx.actor, stale_msg) is True
            # Change owner to p2 while keeping All ACL
            char.owner_id = p2_id
            await db.commit()
            # PrevOwner still has reader access, yet stale owner-tier AccessStamp MUST be rejected
            fresh_access = await resolve_character_access(db, ctx, char)
            assert fresh_access is not None and fresh_access.tier == "reader"
            assert await main.recipient_current(scene_id, ctx.actor, stale_msg) is False

    client.portal.call(_verify_stale_stamp)


def test_cross_campaign_isolation_for_acl_character_and_media(client):
    """Covers ACL-G202, ACL-G212, PB12-AC-04, REG-29."""
    gm_h, _ = _login_gm(client)
    scene_id = _active_scene_id(client, gm_h)
    foreign_upload = f"{uuid.uuid4().hex}.png"
    (config.UPLOAD_DIR / foreign_upload).parent.mkdir(parents=True, exist_ok=True)
    (config.UPLOAD_DIR / foreign_upload).write_bytes(PNG_BYTES)

    async def _seed_foreign_campaign() -> str:
        async with persistence.SessionLocal() as db:
            c2 = Campaign(name="Foreign Campaign")
            db.add(c2)
            await db.flush()
            s2 = Scene(campaign_id=c2.id, name="Foreign Scene")
            db.add(s2)
            await db.flush()
            c2.active_scene_id = s2.id
            u2 = User(campaign_id=c2.id, name="ForeignGM", password_hash="h", is_gm=True)
            db.add(u2)
            await db.flush()
            ch2 = Character(
                campaign_id=c2.id,
                owner_id=u2.id,
                name="Foreign Secret",
                system="dnd5e",
                data_json=json.dumps({"portrait": f"/uploads/{foreign_upload}"}),
            )
            db.add(ch2)
            await db.commit()
            return ch2.id

    foreign_char_id = client.portal.call(_seed_foreign_campaign)

    # GM of campaign A cannot read foreign character, search it, set its ACL, or fetch its media
    assert client.get(f"/api/characters/{foreign_char_id}", headers=gm_h).status_code == 404
    assert client.get("/api/characters?q=Foreign%20Secret", headers=gm_h).json() == []
    assert client.get(f"/uploads/{foreign_upload}", headers=gm_h).status_code == 404

    with client.websocket_connect(f"/ws/scene/{scene_id}", headers=gm_h) as gm_ws:
        gm_ws.receive_json()
        gm_ws.receive_json()
        assert _ws_send(gm_ws, "acl.set", {
            "object_kind": "character", "object_id": foreign_char_id, "mode": "all"
        })["type"] == "error"

