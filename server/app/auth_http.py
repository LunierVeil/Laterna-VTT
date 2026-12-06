"""HTTP auth/session adapter. Publication callbacks are supplied by the app."""

from __future__ import annotations

import ipaddress

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from . import auth, config
from .campaign_lookup import get_campaign
from .config import (
    LOGIN_MAX_FAILURES,
    LOGIN_MAX_FAILURES_PER_IP,
    LOGIN_MAX_FAILURES_PER_NAME,
    LOGIN_NAME_WINDOW,
    LOGIN_WINDOW,
    TRUST_PROXY,
)
from .db import get_session
from .hub import Hub
from .campaign_lifecycle import nested, commit, publishing
from .models import User
from .ratelimit import LoginLimiter
from .recipient_projection import recipient
from .roles import Actor, is_gm_key


async def session_actor(db: AsyncSession, cookies) -> Actor | None:
    """Кто это - только по сессии. Ничему, что клиент пишет о себе, не верим."""
    token = cookies.get(auth.SESSION_COOKIE)
    subject = await recipient(db, auth.session_id(token)) if token else None
    if token and subject is None:
        # Preserve the established expiry cleanup; stale generation still
        # remains stored and never authorizes this request.
        await auth.session_user(db, token)
    return subject[0] if subject else None


async def require_actor(request: Request, db: AsyncSession) -> Actor:
    actor = await session_actor(db, request.cookies)
    if actor is None:
        raise HTTPException(401, "нужно войти")
    return actor


def _set_session(response: Response, token: str) -> None:
    # httpOnly - скрипт страницы не прочтёт токен, даже если в чат когда-то
    # пролезет XSS. SameSite=Lax - чужой сайт не отправит от имени игрока
    # ни POST, ни websocket. Secure не ставим: локально всё по http.
    response.set_cookie(
        auth.SESSION_COOKIE, token, httponly=True, samesite="lax",
        max_age=auth.SESSION_MAX_AGE, path="/",
    )


class LoginBody(BaseModel):
    name: str = ""
    password: str = ""


class InviteBody(BaseModel):
    token: str
    mode: str = "auto"
    name: str | None = None
    password: str = ""


class GmLoginBody(BaseModel):
    key: str
    name: str | None = None
    password: str | None = None




# Неудачные входы: по паре адрес+имя (подбор пароля к одному игроку), по
# имени с любого адреса и по адресу (перебор разных имён) - кроме loopback.
# Ключ ГМ - как имя "ключ ГМ".
login_limiter = LoginLimiter(LOGIN_MAX_FAILURES, LOGIN_WINDOW)
ip_limiter = LoginLimiter(LOGIN_MAX_FAILURES_PER_IP, LOGIN_WINDOW)
name_limiter = LoginLimiter(LOGIN_MAX_FAILURES_PER_NAME, LOGIN_NAME_WINDOW)
invite_request_limiter = LoginLimiter(120, 60)
registration_ip_limiter = LoginLimiter(20, 600)
registration_link_limiter = LoginLimiter(40, 600)


def _invite_request_limit(request: Request) -> None:
    key = client_ip(request)
    wait = invite_request_limiter.retry_after(key)
    if wait:
        raise HTTPException(429, "слишком много запросов приглашения", headers={"Retry-After": str(wait)})
    invite_request_limiter.fail(key)


def _is_loopback(ip: str) -> bool:
    """127.0.0.1 и ::1 - не один человек, а все, кто пришёл через Porthole
    или туннель без X-Forwarded-For. Счётчик по такому адресу заблокировал
    бы весь стол из-за одного игрока, ошибшегося паролем."""
    try:
        return ipaddress.ip_address(ip).is_loopback
    except ValueError:
        return False


def client_ip(request: Request) -> str:
    """Адрес клиента. За туннелем все приходят с 127.0.0.1, настоящий адрес -
    в X-Forwarded-For; верим ему, только если это включено (TRUST_PROXY) и
    запрос пришёл с этой же машины. Берём последний адрес: его дописал наш
    прокси, всё левее мог прислать сам клиент."""
    host = request.client.host if request.client else "?"
    if TRUST_PROXY and host in ("127.0.0.1", "::1"):
        forwarded = request.headers.get("x-forwarded-for", "").split(",")[-1].strip()
        if forwarded:
            return forwarded
    return host


def _check_login_limit(ip: str, who: str) -> None:
    waits = [login_limiter.retry_after(f"{ip}|{who}"), name_limiter.retry_after(who)]
    if not _is_loopback(ip):
        waits.append(ip_limiter.retry_after(ip))
    wait = max(w or 0 for w in waits)
    if wait:
        minutes = max(1, round(wait / 60))
        raise HTTPException(
            429, f"слишком много неудачных попыток - подожди {minutes} мин", headers={"Retry-After": str(wait)}
        )


def _login_failed(ip: str, who: str) -> None:
    login_limiter.fail(f"{ip}|{who}")
    name_limiter.fail(who)
    if not _is_loopback(ip):
        ip_limiter.fail(ip)












def create_auth_router(*, hub: Hub, publish_campaign, kick_user, kick) -> APIRouter:
    """Bind socket effects without importing application wiring."""
    router = APIRouter()

    @router.get("/api/me")
    async def me(request: Request, db: AsyncSession = Depends(get_session)) -> dict | None:
        # Без сессии - 200 и null, а не 401: это обычный ответ "не вошёл",
        # и каждый заход на экран входа не должен краснеть ошибкой в консоли.
        actor = await session_actor(db, request.cookies)
        return {"id": actor.id, "name": actor.name, "is_gm": actor.is_gm,
                "campaign_id": actor.campaign_id, "generation": actor.generation} if actor else None


    @router.post("/api/login")
    async def login(
        body: LoginBody, request: Request, response: Response, db: AsyncSession = Depends(get_session)
    ) -> dict:
        ip, who = client_ip(request), body.name.strip().casefold()
        # До проверки пароля: argon2 дорогой, перебор не должен его гонять.
        _check_login_limit(ip, who)
        campaign = await get_campaign(db)
        user = await auth.find_user(db, campaign, body.name.strip())
        # Один ответ на "нет такого" и "неверный пароль": иначе вход
        # подсказывал бы, какие имена существуют.
        if not await auth.verify_password(user.password_hash if user else None, body.password):
            _login_failed(ip, who)
            raise HTTPException(401, "неверное имя или пароль")
        login_limiter.reset(f"{ip}|{who}")
        _set_session(response, await auth.create_session(db, user))
        await commit(db)
        return user.to_dict()


    @router.post("/api/gm/login")
    async def gm_login(
        body: GmLoginBody, request: Request, response: Response, db: AsyncSession = Depends(get_session)
    ) -> dict:
        """Вход мастера по ключу. Первый раз - заодно создать его аккаунт.

        Потом ключ - запасной вход, если пароль забыт: кто знает ключ, тот и
        так владеет сервером.
        """
        ip = client_ip(request)
        _check_login_limit(ip, "ключ ГМ")
        if not is_gm_key(body.key):
            _login_failed(ip, "ключ ГМ")
            raise HTTPException(403, "ключ ГМ не подошёл")
        login_limiter.reset(f"{ip}|ключ ГМ")
        async with nested():
            campaign = await get_campaign(db)
            gm = (
                await db.execute(select(User).where(User.campaign_id == campaign.id, User.is_gm).limit(1))
            ).scalar_one_or_none()
            if gm is None:
                if body.name is None or body.password is None:
                    return {"needs_setup": True}
                try:
                    gm = await auth.create_user(db, campaign, body.name, body.password, is_gm=True)
                except auth.AuthError as exc:
                    raise HTTPException(400, str(exc))
            _set_session(response, await auth.create_session(db, gm))
            await commit(db)
        return gm.to_dict()


    @router.post("/api/invite/info")
    async def invite_info(body: InviteBody, request: Request, db: AsyncSession = Depends(get_session)) -> dict:
        """Что за приглашение: новый игрок или сброс пароля (и чей)."""
        _invite_request_limit(request)
        campaign = await get_campaign(db)
        invite = await auth.find_invite(db, body.token, campaign_id=campaign.id)
        await commit(db)  # only this campaign's expired invites can be cleaned up
        if invite is None:
            raise HTTPException(404, "приглашение не найдено или истекло")
        if invite.reusable:
            user = await auth.session_user(db, request.cookies.get(auth.SESSION_COOKIE))
            return {"kind": "shared", "paused": bool(invite.paused), "signed_in": user.to_dict() if user and not user.is_gm and user.campaign_id == invite.campaign_id else None}
        if invite.user_id:
            user = await db.get(User, invite.user_id)
            return {"kind": "reset", "name": user.name if user else None}
        return {"kind": "join"}


    @router.post("/api/invite/accept")
    async def invite_accept(
        body: InviteBody, response: Response, request: Request, db: AsyncSession = Depends(get_session)
    ) -> dict:
        _invite_request_limit(request)
        async with nested():
            campaign = await get_campaign(db)
            invite = await auth.find_invite(db, body.token, campaign_id=campaign.id)
            if invite is None or invite.campaign_id != campaign.id:
                await commit(db)
                raise HTTPException(404, "приглашение не найдено или истекло")
            try:
                if invite.reusable:
                    if body.mode == "continue":
                        user = await auth.session_user(db, request.cookies.get(auth.SESSION_COOKIE))
                        if user is None or user.is_gm or user.campaign_id != campaign.id:
                            raise HTTPException(401, "нужно войти как игрок")
                    else:
                        who = auth.clean_name(body.name)
                        ip, limit_name = client_ip(request), who.casefold()
                        _check_login_limit(ip, limit_name)
                        user = await auth.find_user(db, campaign, who)
                        if user is not None or body.mode == "login":
                            valid = await auth.verify_password(user.password_hash if user else None, body.password)
                            if not valid or user is None or user.is_gm:
                                _login_failed(ip, limit_name)
                                raise HTTPException(401, "неверное имя или пароль игрока")
                            login_limiter.reset(f"{ip}|{limit_name}")
                        else:
                            if invite.paused:
                                raise HTTPException(403, "приём новых игроков временно отключён")
                            wait = registration_ip_limiter.retry_after(ip) or registration_link_limiter.retry_after(invite.token_hash)
                            if wait:
                                raise HTTPException(429, "слишком много новых регистраций", headers={"Retry-After": str(wait)})
                            registration_ip_limiter.fail(ip)
                            registration_link_limiter.fail(invite.token_hash)
                            user = await auth.create_user(db, campaign, who, body.password, is_gm=False)
                else:
                    user = await auth.accept_invite(db, campaign, invite, body.name, body.password)
            except auth.AuthError as exc:
                raise HTTPException(400, str(exc))
            _set_session(response, await auth.create_session(db, user))
            publishing()
            await commit(db)
            # Сброс пароля: открытые сокеты со старыми сессиями - выгнать.
            # Новый игрок: мастеру - обновлённый список.
            if invite.user_id:
                await kick_user(user.id)
            await publish_campaign(db, campaign)
        return user.to_dict()


    @router.post("/api/logout")
    async def logout(request: Request, response: Response, db: AsyncSession = Depends(get_session)) -> dict:
        token = request.cookies.get(auth.SESSION_COOKIE)
        await auth.drop_session(db, token)
        await commit(db)
        response.delete_cookie(auth.SESSION_COOKIE, path="/")
        # Вкладки с этой же сессией (тот же браузер) - на экран входа. Другие
        # входы игрока (телефон, второй компьютер) не трогаем.
        if token:
            await kick(lambda actor: actor.session == auth.session_id(token))
        return {"ok": True}

    return router
