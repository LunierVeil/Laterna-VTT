"""Instance management is independent of campaign-local gameplay authority."""

from datetime import datetime, timedelta, timezone
import secrets

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, select

from . import auth, roles
from .auth_http import _check_login_limit, _login_failed, client_ip, login_limiter
from .campaign_context import active_pair
from .campaign_lifecycle import commit
from .db import get_session
from .models import Campaign, InstanceState, OwnerSession, Scene
from .sessions import assume_utc, token_digest

OWNER_COOKIE = "lanterna_owner"
OWNER_SECONDS = 1800


async def owner(db, token: str | None):
    if not token:
        return None
    row = (await db.execute(select(OwnerSession.token_hash, OwnerSession.expires_at, OwnerSession.csrf_nonce)
                            .where(OwnerSession.token_hash == token_digest(token)))).first()
    return row if row and assume_utc(row.expires_at) > datetime.now(timezone.utc) else None


async def require_owner(db, request):
    subject = await owner(db, request.cookies.get(OWNER_COOKIE))
    if subject is None:
        raise HTTPException(401, "нужно подтвердить полномочие владельца")
    return subject


class OwnerLogin(BaseModel):
    key: str


class NewCampaign(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    gm_name: str = Field(min_length=1, max_length=100)
    gm_password: str = Field(min_length=1, max_length=1000)


def create_campaign_router(*, clear_transient, disconnect) -> APIRouter:
    router = APIRouter()

    @router.get("/api/bootstrap")
    async def bootstrap(request: Request, response: Response, db=Depends(get_session)):
        from .campaign_transport import session_nonce
        from .sessions import SESSION_COOKIE
        cid, generation = await active_pair(db)
        response.headers["Cache-Control"] = "private, no-store"
        return {"campaign_id": cid, "generation": generation,
                "csrf": await session_nonce(db, request.cookies.get(SESSION_COOKIE))}

    @router.get("/api/instance/session")
    async def session(request: Request, response: Response, db=Depends(get_session)):
        response.headers["Cache-Control"] = "private, no-store"
        subject = await owner(db, request.cookies.get(OWNER_COOKIE))
        return {"authenticated": bool(subject), **({"csrf": subject.csrf_nonce} if subject else {})}

    @router.post("/api/instance/login")
    async def login(body: OwnerLogin, request: Request, response: Response, db=Depends(get_session)):
        ip, who = client_ip(request), "ключ ГМ"
        _check_login_limit(ip, who)
        if not roles.is_gm_key(body.key):
            _login_failed(ip, who)
            raise HTTPException(403, "полномочие не подтверждено")
        now = datetime.now(timezone.utc)
        raw, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        previous = request.cookies.get(OWNER_COOKIE)
        if previous:
            await db.execute(delete(OwnerSession).where(OwnerSession.token_hash == token_digest(previous)))
        db.add(OwnerSession(token_hash=token_digest(raw), created_at=now,
                            expires_at=now + timedelta(seconds=OWNER_SECONDS), csrf_nonce=csrf))
        await commit(db)
        login_limiter.reset(f"{ip}|{who}")
        # request.url.scheme comes from ASGI's configured trusted proxy handling.
        response.set_cookie(OWNER_COOKIE, raw, max_age=OWNER_SECONDS, httponly=True,
                            samesite="strict", secure=request.url.scheme == "https", path="/")
        response.headers["Cache-Control"] = "private, no-store"
        return {"authenticated": True, "csrf": csrf}

    @router.post("/api/instance/logout")
    async def logout(request: Request, response: Response, db=Depends(get_session)):
        subject = await require_owner(db, request)
        await db.execute(delete(OwnerSession).where(OwnerSession.token_hash == subject.token_hash))
        await commit(db)
        response.delete_cookie(OWNER_COOKIE, path="/")
        return {"ok": True}

    @router.post("/api/instance/revoke")
    async def revoke(request: Request, response: Response, db=Depends(get_session)):
        await require_owner(db, request)
        await db.execute(delete(OwnerSession))
        await commit(db)
        response.delete_cookie(OWNER_COOKIE, path="/")
        return {"ok": True}

    @router.get("/api/campaigns")
    async def campaigns(request: Request, response: Response, db=Depends(get_session)):
        await require_owner(db, request)
        response.headers["Cache-Control"] = "private, no-store"
        cid, generation = await active_pair(db)
        rows = (await db.execute(select(Campaign.id, Campaign.name).order_by(Campaign.created_at, Campaign.id))).all()
        return {"active_campaign_id": cid, "generation": generation,
                "campaigns": [{"id": row.id, "name": row.name} for row in rows]}

    @router.post("/api/campaigns")
    async def create(body: NewCampaign, request: Request, db=Depends(get_session)):
        await require_owner(db, request)
        name = body.name.strip()
        if not name:
            raise HTTPException(400, "нужно имя кампании")
        campaign = Campaign(name=name)
        db.add(campaign)
        await db.flush()
        scene = Scene(campaign_id=campaign.id, name="Первая сцена")
        db.add(scene)
        await db.flush()
        campaign.active_scene_id = scene.id
        try:
            await auth.create_user(db, campaign, body.gm_name, body.gm_password, is_gm=True)
        except auth.AuthError as exc:
            raise HTTPException(400, str(exc)) from None
        await require_owner(db, request)
        await commit(db)
        return {"id": campaign.id, "name": campaign.name}

    @router.post("/api/campaigns/{campaign_id}/select")
    async def select_campaign(campaign_id: str, request: Request, db=Depends(get_session)):
        await require_owner(db, request)
        target = await db.get(Campaign, campaign_id)
        if target is None:
            raise HTTPException(404, "кампания не найдена")
        target_scene = await db.get(Scene, target.active_scene_id) if target.active_scene_id else None
        if target_scene is None or target_scene.campaign_id != target.id:
            raise HTTPException(409, "кампания недоступна: неверная активная сцена")
        cid, generation = await active_pair(db)
        if cid != target.id:
            # Finish the only cleanup DB read before retiring any transport.
            scene_ids = set(await db.scalars(select(Scene.id).where(Scene.campaign_id == cid)))
            await disconnect(lambda: clear_transient(cid, scene_ids))
            await require_owner(db, request)
            state = await db.get(InstanceState, 1, populate_existing=True)
            state.active_campaign_id, state.generation = campaign_id, generation + 1
            await commit(db)
            generation += 1
        return {"active_campaign_id": campaign_id, "generation": generation}

    return router
