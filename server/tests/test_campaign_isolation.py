"""PB-10 integration against the production router, dispatcher, hub and media ACL."""

from collections import OrderedDict, defaultdict
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import asyncio
import hashlib
import json
import sqlite3

from fastapi.testclient import TestClient
import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.websockets import WebSocketDisconnect

from app import auth, command_dispatch, config, db as persistence, main, media_access, recipient_projection, roles
from app.db import Base
from app.hub import hub
from app.models import Campaign, Character, InstanceState, Invite, Scene, Token
from app.sessions import token_digest


@pytest.fixture(params=[False, True], ids=["legacy", "experimental"])
def worlds(tmp_path, monkeypatch, request):
    monkeypatch.setattr(config, "EXPERIMENTAL_VISIBILITY", request.param)
    monkeypatch.setattr(roles, "GM_KEY", "owner-fixture-key")
    monkeypatch.setattr(hub, "_locks", defaultdict(asyncio.Lock))
    monkeypatch.setattr(hub, "_rooms", defaultdict(dict))
    monkeypatch.setattr(hub, "published_tokens", {})
    monkeypatch.setattr(hub, "published_visuals", {})
    monkeypatch.setattr(media_access, "_pending", OrderedDict())
    database = tmp_path / "worlds.db"
    uploads = tmp_path / "uploads"
    uploads.mkdir()
    from PIL import Image
    for key in ("a", "b", "c"):
        Image.new("RGB", (2, 2), (15, 30, 60)).save(uploads / (key * 32 + ".png"))
    for route in main.app.routes:
        if getattr(route, "path", "") == "/uploads":
            monkeypatch.setattr(route.app, "directory", str(uploads))
            monkeypatch.setattr(route.app, "all_directories", [str(uploads)])
    monkeypatch.setattr(main, "UPLOAD_DIR", uploads)
    engine = create_async_engine(f"sqlite+aiosqlite:///{database}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    for module in (persistence, main, recipient_projection, command_dispatch):
        monkeypatch.setattr(module, "SessionLocal", sessions)
    tokens = {}

    @asynccontextmanager
    async def lifespan(_):
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            for key in ("a", "b", "c"):
                campaign = Campaign(id=key, name=f"Private campaign {key}")
                db.add(campaign)
                await db.flush()
                scene = Scene(id=f"s{key}", campaign_id=key, name=f"PRIVATE-{key.upper()}", seq=17,
                              fog_json=json.dumps([{"id":f"fog-{key}","x":160,"y":160,"w":20,"h":20}]), background_url=f"/uploads/{key * 32}.png")
                db.add(scene)
                await db.flush()
                campaign.active_scene_id = scene.id
                user = await auth.create_user(db, campaign, "GM", "qualification-password", is_gm=True)
                char = Character(id=f"char-{key}", campaign_id=key, owner_id=user.id, name=f"PRIVATE-SHEET-{key}",
                                 system="mob", data_json=json.dumps({"hp": {"current": 8, "max": 13}}))
                db.add(char)
                await db.flush()
                db.add(Token(id=f"token-{key}", scene_id=scene.id, character_id=char.id, hp=5, x=25, y=25))
            db.add(InstanceState(id=1, active_campaign_id="a", generation=7))
            await db.flush()
            for key in ("a", "b", "c"):
                user = await auth.find_user(db, await db.get(Campaign, key), "GM")
                tokens[key] = await auth.create_session(db, user)
            db.add(Invite(token_hash=token_digest("foreign-invite"), campaign_id="b",
                          expires_at=datetime.now(timezone.utc) + timedelta(days=1)))
            await db.commit()
        try:
            yield
        finally:
            await engine.dispose()

    monkeypatch.setattr(main.app.router, "lifespan_context", lifespan)
    with TestClient(main.app) as client:
        yield client, tokens, database


def game_headers(client, token, campaign="a", generation=7):
    cookie = {"cookie": f"lanterna_session={token}"}
    boot = client.get("/api/bootstrap", headers=cookie).json()
    return {**cookie, "origin": "http://testserver", "x-laterna-campaign-id": campaign,
            "x-laterna-campaign-generation": str(generation), "x-laterna-csrf": boot["csrf"] or ""}


def owner_headers(client):
    response = client.post("/api/instance/login", json={"key": "owner-fixture-key"},
                           headers={"origin": "http://testserver", "x-laterna-request": "1"})
    assert response.status_code == 200, response.text
    return {"origin": "http://testserver", "x-laterna-csrf": response.json()["csrf"]}


def select(client, owner, target, active, generation):
    return client.post(f"/api/campaigns/{target}/select", headers={**owner,
        "x-laterna-campaign-id": active, "x-laterna-campaign-generation": str(generation)})


def test_foreign_rest_preview_media_and_membership_are_denied(worlds):
    """T05–T08/T12/T18: actual DTO/media denial and unchanged DB/seq."""
    client, tokens, database = worlds
    headers = game_headers(client, tokens["a"])
    with sqlite3.connect(database) as db:
        before = list(db.iterdump())
    for path in ["/api/scenes/sb", "/api/scenes/sb/preview", f"/uploads/{'b' * 32}.png"]:
        result = client.get(path, headers=headers)
        assert result.status_code == 404, result.text
        assert b"PRIVATE-B" not in result.content
        assert result.headers["cache-control"] == "private, no-store"
    own = client.get(f"/uploads/{'a' * 32}.png", headers=headers)
    assert own.status_code == 200 and own.content.startswith(b"\x89PNG")
    assert client.get("/api/campaign", headers=game_headers(client, tokens["b"])).status_code == 401
    assert client.get("/api/campaign", headers={"cookie": f"lanterna_session={tokens['a']}"}).status_code == 428
    sheets = client.get("/api/characters", headers=headers)
    assert sheets.status_code == 200 and [sheet["id"] for sheet in sheets.json()] == ["char-a"]
    with client.websocket_connect("/ws/scene/sb?campaign_id=a&generation=7", headers=headers) as ws:
        messages = []
        with pytest.raises(WebSocketDisconnect):
            while True:
                messages.append(ws.receive_json())
        assert not any(message.get("type") == "snapshot" for message in messages)
        assert "PRIVATE-B" not in json.dumps(messages)
    with sqlite3.connect(database) as db:
        assert list(db.iterdump()) == before


def test_inactive_invite_and_gm_to_owner_escalation_are_denied(worlds):
    """T02/T11/T28: local GM cannot enumerate/manage inactive campaigns."""
    client, tokens, database = worlds
    headers = game_headers(client, tokens["a"])
    assert client.get("/api/campaigns", headers=headers).status_code == 401
    result = client.post("/api/invite/info", json={"token": "foreign-invite"},
                         headers={**headers, "x-laterna-request": "1"})
    assert result.status_code == 404 and "Private campaign b" not in result.text
    forged = client.post("/api/campaigns", json={"name": "forged", "gm_name": "GM", "gm_password": "synthetic-password", "is_gm": True}, headers=headers)
    assert forged.status_code == 401
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT count(*) FROM campaigns").fetchone() == (3,)
        assert db.execute("SELECT count(*) FROM owner_sessions").fetchone() == (0,)


def test_switch_closes_actual_ws_preserves_data_and_rejects_aba_cookie(worlds):
    """T03/T13/T15/T19/T23: fresh credentials required after a real switch."""
    client, tokens, database = worlds
    a = game_headers(client, tokens["a"])
    owner = owner_headers(client)
    with sqlite3.connect(database) as db:
        scenes = db.execute("SELECT * FROM scenes ORDER BY id").fetchall()
        chars = db.execute("SELECT * FROM characters ORDER BY id").fetchall()
        hp = db.execute("SELECT id,hp FROM tokens ORDER BY id").fetchall()
    with client.websocket_connect("/ws/scene/sa?campaign_id=a&generation=7", headers=a) as ws:
        assert ws.receive_json()["type"] == "snapshot"
        assert ws.receive_json()["type"] == "campaign"
        assert ws.receive_json()["type"] == "presence"
        assert select(client, owner, "b", "a", 7).status_code == 200
        assert ws.receive_json() == {"type": "auth_required"}
        with pytest.raises(WebSocketDisconnect):
            ws.receive_json()
    assert select(client, owner, "a", "b", 8).status_code == 200
    learned = game_headers(client, tokens["a"], "a", 9)
    assert client.get("/api/campaign", headers=learned).status_code == 401
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT * FROM scenes ORDER BY id").fetchall() == scenes
        assert db.execute("SELECT * FROM characters ORDER BY id").fetchall() == chars
        assert db.execute("SELECT id,hp FROM tokens ORDER BY id").fetchall() == hp
        assert db.execute("SELECT generation FROM sessions WHERE token_hash=?", (token_digest(tokens["a"]),)).fetchone() == (7,)
        assert db.execute("SELECT active_campaign_id,generation FROM instance_state").fetchone() == ("a", 9)
    login = client.post("/api/login", json={"name": "GM", "password": "qualification-password"},
                        headers={"origin": "http://testserver", "x-laterna-request": "1",
                                 "x-laterna-campaign-id": "a", "x-laterna-campaign-generation": "9"})
    assert login.status_code == 200
    fresh = login.cookies["lanterna_session"]
    assert fresh != tokens["a"]
    with client.websocket_connect("/ws/scene/sa?campaign_id=a&generation=7", headers=game_headers(client, fresh, "a", 9)) as ws:
        assert ws.receive_json() == {"type": "auth_required"}
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_json()
        assert closed.value.code == 4409


def test_cross_campaign_combat_and_bulk_character_references_fail_closed(worlds):
    """T09/T10: corrupted references must not expose or mutate campaign B."""
    client, tokens, database = worlds
    headers = game_headers(client, tokens["a"])
    with sqlite3.connect(database) as db:
        db.execute("UPDATE tokens SET character_id='char-a' WHERE id='token-b'")
        db.commit()
        before = list(db.iterdump())
    with client.websocket_connect("/ws/scene/sa?campaign_id=a&generation=7", headers=headers) as ws:
        for _ in range(3):
            ws.receive_json()
        ws.send_json({"id": "delete", "name": "character.delete", "payload": {"id": "char-a"}})
        result = ws.receive_json()
        assert result["type"] == "error" and result["cmd_id"] == "delete"
        assert "PRIVATE-SHEET-b" not in json.dumps(result)
    with sqlite3.connect(database) as db:
        assert list(db.iterdump()) == before
        db.execute("UPDATE scenes SET combat_json=? WHERE id='sa'", (json.dumps({"entries": [{"id": "foreign", "token_id": "token-b"}]}),))
        db.commit()
        seq = db.execute("SELECT seq FROM scenes WHERE id='sa'").fetchone()
    result = client.get("/api/scenes/sa", headers=headers)
    assert result.status_code == 404 and "PRIVATE-SHEET-b" not in result.text
    with sqlite3.connect(database) as db:
        assert db.execute("SELECT seq FROM scenes WHERE id='sa'").fetchone() == seq


def test_corrupt_character_owner_is_not_projected_or_mutated(worlds):
    """T08: a character cannot expose or reuse another campaign's owner UUID."""
    client, tokens, database = worlds
    headers = game_headers(client, tokens['a'])
    with sqlite3.connect(database) as db:
        foreign = db.execute("SELECT id FROM users WHERE campaign_id='b'").fetchone()[0]
        db.execute("UPDATE characters SET owner_id=? WHERE id='char-a'", (foreign,))
        db.commit()
        before = list(db.iterdump())
    result = client.get('/api/characters', headers=headers)
    assert result.status_code == 200 and result.json() == []
    assert foreign not in result.text
    assert client.get('/api/scenes/sa', headers=headers).status_code == 404
    with sqlite3.connect(database) as db:
        assert list(db.iterdump()) == before


@pytest.mark.parametrize('kind',['expired-foreign','cross-reset'])
def test_inactive_expired_invite_and_corrupt_reset_never_mutate_other_campaign(worlds,kind):
    """T08/T11: scoped lookup must happen before expiry cleanup/reset writes."""
    client,tokens,database = worlds
    headers={**game_headers(client,tokens['a']),'x-laterna-request':'1'}
    raw='foreign-invite'
    with sqlite3.connect(database) as db:
        if kind == 'expired-foreign':
            db.execute("UPDATE invites SET expires_at='1970-01-01' WHERE token_hash=?",(token_digest(raw),))
        else:
            user=db.execute("SELECT id FROM users WHERE campaign_id='b'").fetchone()[0]
            db.execute("UPDATE invites SET campaign_id='a',user_id=? WHERE token_hash=?",(user,token_digest(raw)))
        db.commit();before=list(db.iterdump())
    for path in ('/api/invite/info','/api/invite/accept'):
        result=client.post(path,headers=headers,json={'token':raw,'name':'Unexpected','password':'replacement-password'})
        assert result.status_code == 404
        assert 'Private campaign b' not in result.text
    with sqlite3.connect(database) as db:
        assert list(db.iterdump()) == before


@pytest.mark.parametrize('damage',['selected','inactive-target'])
def test_cross_campaign_active_scene_reference_is_denied_before_dto_or_select(worlds,damage):
    """T08/T21: frozen active_scene_id has no FK; runtime must validate parent."""
    client,tokens,database=worlds
    headers=game_headers(client,tokens['a'])
    owner=owner_headers(client)
    with sqlite3.connect(database) as db:
        if damage=='selected':
            db.execute("UPDATE campaigns SET active_scene_id='sb' WHERE id='a'")
        else:
            db.execute("UPDATE campaigns SET active_scene_id='sa' WHERE id='b'")
        db.commit();before=list(db.iterdump())
    if damage=='selected':
        result=client.get('/api/campaign',headers=headers)
        assert result.status_code in (401,503)
        assert 'PRIVATE-B' not in result.text and 'sb' not in result.text
        result=client.post('/api/login',headers={**headers,'x-laterna-request':'1'},json={
            'name':'GM','password':'qualification-password'})
        assert result.status_code==503
        assert client.get('/api/bootstrap').status_code==503
    else:
        result=select(client,owner,'b','a',7)
        assert result.status_code in (404,409)
        assert client.get('/api/campaigns').json()['active_campaign_id']=='a'
        assert 'PRIVATE-A' not in result.text
    with sqlite3.connect(database) as db:
        assert list(db.iterdump())==before


@pytest.mark.parametrize("parent", ["folder", "reset-user"])
def test_campaign_catalog_does_not_project_foreign_parent_ids(worlds, parent):
    """T08: campaign-scoped catalog rows must also validate projected parents."""
    client, tokens, database = worlds
    headers = game_headers(client, tokens["a"])
    with sqlite3.connect(database) as db:
        if parent == "folder":
            foreign = "foreign-folder-b"
            db.execute("INSERT INTO scene_folders(id,campaign_id,name,created_at) VALUES (?,?,?,?)",
                       (foreign, "b", "Private folder B", "2026-01-01"))
            db.execute("UPDATE scenes SET folder_id=? WHERE id='sa'", (foreign,))
        else:
            foreign = db.execute("SELECT id FROM users WHERE campaign_id='b'").fetchone()[0]
            db.execute("UPDATE invites SET campaign_id='a',user_id=? WHERE token_hash=?",
                       (foreign, token_digest("foreign-invite")))
        db.commit()
        before = list(db.iterdump())
    result = client.get("/api/campaign", headers=headers)
    assert result.status_code == 200, result.text
    assert foreign not in result.text
    if parent == "folder":
        assert result.json()["scenes"] == []
        assert result.json()["folders"] == []
    else:
        assert result.json()["invites"] == []
    with sqlite3.connect(database) as db:
        assert list(db.iterdump()) == before
