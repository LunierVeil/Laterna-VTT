"""PB-10 owner authority and management contract with real HTTP and SQLite."""

from collections import defaultdict
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import db as persistence, roles
from app.campaign_http import OWNER_COOKIE, create_campaign_router
from app.campaign_transport import CampaignTransport
from app.db import Base
from app.hub import hub
from app.models import Campaign, InstanceState, Scene


@pytest.fixture
def management(tmp_path, monkeypatch):
    import asyncio
    monkeypatch.setattr(hub, "_locks", defaultdict(asyncio.Lock))
    monkeypatch.setattr(roles, "GM_KEY", "synthetic-owner-key")
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'test.db'}")
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(persistence, "SessionLocal", sessions)
    calls = []

    async def clear(cid, scene_ids):
        assert scene_ids
        calls.append(("clear", cid))

    async def disconnect(before_close):
        calls.append(("disconnect",))
        await before_close()

    @asynccontextmanager
    async def lifespan(_):
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
        async with sessions() as db:
            db.add(Campaign(id="a", name="Original"))
            await db.flush()
            db.add(Scene(id="sa", campaign_id="a", name="Original Scene", fog_json='[{"id":"kept"}]', seq=17))
            await db.flush()
            original = await db.get(Campaign, "a")
            original.active_scene_id = "sa"
            db.add(InstanceState(id=1, active_campaign_id="a", generation=7))
            await db.commit()
        try:
            yield
        finally:
            await engine.dispose()

    app = FastAPI(lifespan=lifespan)
    app.include_router(create_campaign_router(clear_transient=clear, disconnect=disconnect))
    app.add_middleware(CampaignTransport)
    with TestClient(app) as client:
        yield client, calls, sessions


def login(client):
    result = client.post("/api/instance/login", json={"key": "synthetic-owner-key"},
                         headers={"origin": "http://testserver", "x-laterna-request": "1"})
    assert result.status_code == 200, result.text
    return result.json()["csrf"]


def owner_headers(nonce):
    return {"origin": "http://testserver", "x-laterna-csrf": nonce}


def test_owner_requires_explicit_authority_and_csrf(management):
    """T02/T05/T28: neither is_gm nor request fields confer authority."""
    client, calls, _ = management
    assert client.get("/api/campaigns").status_code == 401
    denied = client.post("/api/instance/login", json={"key": "synthetic-owner-key"})
    assert denied.status_code == 403
    wrong = client.post("/api/instance/login", json={"key": "not-the-key"},
                        headers={"origin": "http://testserver", "x-laterna-request": "1"})
    assert wrong.status_code == 403
    nonce = login(client)
    cookie = client.cookies.get(OWNER_COOKIE)
    assert cookie and cookie not in client.get("/api/instance/session").text
    assert client.get("/api/campaigns").json()["campaigns"] == [{"id": "a", "name": "Original"}]
    assert client.post("/api/campaigns", json={"name": "Forbidden", "gm_name": "GM", "gm_password": "synthetic-password"}).status_code == 403
    assert client.get("/api/campaigns").json()["campaigns"] == [{"id": "a", "name": "Original"}]
    assert not calls
    assert nonce


def test_create_select_three_campaigns_and_aba(management):
    """T01/T03/T04/T15/T19: owner select changes only pointer/gen."""
    client, calls, _ = management
    nonce = login(client)
    ids = ["a"]
    for name in ["Б", "C"]:
        result = client.post("/api/campaigns", json={"name": name, "gm_name": "GM", "gm_password": "synthetic-password"}, headers=owner_headers(nonce))
        assert result.status_code == 200, result.text
        ids.append(result.json()["id"])
    assert len(set(ids)) == 3
    assert client.get("/api/campaigns").json()["active_campaign_id"] == "a"
    generation = 7
    active = "a"
    for target in [ids[1], ids[2], "a"]:
        headers = {**owner_headers(nonce), "x-laterna-campaign-id": active,
                   "x-laterna-campaign-generation": str(generation)}
        result = client.post(f"/api/campaigns/{target}/select", headers=headers)
        assert result.status_code == 200, result.text
        generation += 1
        assert result.json() == {"active_campaign_id": target, "generation": generation}
        active = target
    stale = client.post(f"/api/campaigns/{ids[1]}/select", headers={**owner_headers(nonce),
                        "x-laterna-campaign-id": "a", "x-laterna-campaign-generation": "7"})
    assert stale.status_code == 409
    assert client.get("/api/campaigns").json()["generation"] == 10
    assert len(calls) == 6
    repeat = client.post("/api/campaigns/a/select", headers={**owner_headers(nonce),
                         "x-laterna-campaign-id": "a", "x-laterna-campaign-generation": "10"})
    assert repeat.status_code == 200 and repeat.json()["generation"] == 10
    assert len(calls) == 6


def test_owner_rotation_and_logout_revoke_old_token(management):
    """T27: rotation changes bearer and nonce, replay is rejected."""
    client, _, _ = management
    old_nonce = login(client)
    old = client.cookies.get(OWNER_COOKIE)
    nonce = login(client)
    current = client.cookies.get(OWNER_COOKIE)
    assert old != current and old_nonce != nonce
    assert client.get("/api/campaigns", headers={"cookie": f"{OWNER_COOKIE}={old}"}).status_code == 401
    logout = client.post("/api/instance/logout", headers=owner_headers(nonce))
    assert logout.status_code == 200
    assert client.get("/api/campaigns", headers={"cookie": f"{OWNER_COOKIE}={current}"}).status_code == 401


def test_owner_expiry_is_server_checked(management):
    """T27: replay with a browser cookie does not extend server expiry."""
    client, _, _ = management
    nonce = login(client)
    expired = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    # The file belongs exclusively to this fixture, never to a user DataHome.
    import sqlite3
    engine_url = management[2].kw["bind"].url
    with sqlite3.connect(engine_url.database) as db:
        db.execute("UPDATE owner_sessions SET expires_at=?", (expired,))
    assert client.get("/api/campaigns").status_code == 401
    assert client.post("/api/campaigns", headers=owner_headers(nonce), json={
        "name": "Forbidden", "gm_name": "GM", "gm_password": "synthetic-password"}).status_code == 401


def test_invalid_create_does_not_publish_partial_campaign(management):
    """T01: validation and account failure preserve original state."""
    client, _, _ = management
    nonce = login(client)
    for name in ["", " ", "x" * 201]:
        result = client.post("/api/campaigns", json={"name": name, "gm_name": "GM", "gm_password": "synthetic-password"}, headers=owner_headers(nonce))
        assert result.status_code in {400, 422}
    assert client.get("/api/campaigns").json()["campaigns"] == [{"id": "a", "name": "Original"}]


def test_concurrent_select_uses_one_generation_and_rejects_the_other(management):
    """T04: two owner HTTP operations race using the same expected pair."""
    from concurrent.futures import ThreadPoolExecutor
    client, calls, sessions = management
    nonce = login(client)
    ids = []
    for name in ('B', 'C'):
        response = client.post('/api/campaigns', headers=owner_headers(nonce), json={
            'name':name,'gm_name':'GM','gm_password':'synthetic-password'})
        assert response.status_code == 200
        ids.append(response.json()['id'])
    headers = {**owner_headers(nonce),'x-laterna-campaign-id':'a','x-laterna-campaign-generation':'7'}
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda cid:client.post(f'/api/campaigns/{cid}/select',headers=headers),ids))
    assert sorted(response.status_code for response in results) == [200,409]
    selected = client.get('/api/campaigns').json()
    winner = next(response.json()['active_campaign_id'] for response in results if response.status_code == 200)
    assert selected['active_campaign_id'] == winner and selected['generation'] == 8
    assert calls == [('disconnect',),('clear','a')]


def test_create_failure_rolls_back_campaign_scene_and_gm(management, monkeypatch):
    """T01: a failure after initial rows flush publishes no partial campaign."""
    from app import campaign_http
    client, calls, sessions = management
    nonce = login(client)
    async def rejected(*args, **kwargs):
        raise campaign_http.auth.AuthError('synthetic account failure')
    monkeypatch.setattr(campaign_http.auth,'create_user',rejected)
    response = client.post('/api/campaigns', headers=owner_headers(nonce), json={
        'name':'Failed','gm_name':'GM','gm_password':'synthetic-password'})
    assert response.status_code == 400
    assert client.get('/api/campaigns').json()['campaigns'] == [{'id':'a','name':'Original'}]
    import sqlite3
    with sqlite3.connect(sessions.kw['bind'].url.database) as db:
        assert db.execute('SELECT id FROM scenes').fetchall() == [('sa',)]
        assert db.execute('SELECT count(*) FROM users').fetchone() == (0,)
    assert calls == []
