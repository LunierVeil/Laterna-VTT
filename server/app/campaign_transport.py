"""HTTP admission spans the response body; WS messages use the same fence."""

import hashlib
import secrets
from urllib.parse import urlsplit

from fastapi import HTTPException, Request
from starlette.responses import JSONResponse
from starlette.datastructures import MutableHeaders
from sqlalchemy import select

from . import config, db as persistence
from .campaign_context import active_pair, resolve, same_principal
from .campaign_http import OWNER_COOKIE, owner
from .campaign_lifecycle import operation
from .models import AuthSession, User
from .sessions import SESSION_COOKIE, session_expired, token_digest
from .recipient_projection import projection_session

PREAUTH = frozenset(("/api/login", "/api/gm/login", "/api/invite/info", "/api/invite/accept", "/api/instance/login"))
BOOTSTRAP = frozenset(("/api/bootstrap", "/api/me", "/api/instance/session"))


def csrf(token: str) -> str:
    # Domain-separated, unguessable from the stored SHA-256 bearer hash.
    return hashlib.sha256(b"laterna-gameplay-csrf\0" + token.encode()).hexdigest()


async def session_nonce(db, token):
    if not token:
        return None
    created = (await db.execute(select(AuthSession.created_at).join(User, User.id == AuthSession.user_id)
                                .where(AuthSession.token_hash == token_digest(token)))).scalar_one_or_none()
    return csrf(token) if created is not None and not session_expired(created) else None


def origin_allowed(request: Request) -> bool:
    origin = request.headers.get("origin", "")
    parsed = urlsplit(origin)
    if parsed.scheme not in {"http", "https"} or parsed.path or parsed.query or parsed.fragment:
        return False
    return origin in config.FRONTEND_URLS or origin == str(request.base_url).rstrip("/")


def expected(request: Request) -> tuple[str, int]:
    cid = request.headers.get("x-laterna-campaign-id") or request.query_params.get("campaign_id")
    generation = request.headers.get("x-laterna-campaign-generation") or request.query_params.get("generation")
    if not cid or generation is None:
        raise HTTPException(428, "campaign precondition required")
    try:
        number = int(generation)
        if number < 0 or str(number) != generation:
            raise ValueError
    except ValueError:
        raise HTTPException(409, "stale_context") from None
    return cid, number


async def authorize(request: Request):
    path = request.url.path
    management = path.startswith("/api/instance/") or path == "/api/campaigns" or path.startswith("/api/campaigns/")
    token = request.cookies.get(SESSION_COOKIE)
    changing = request.method not in {"GET", "HEAD", "OPTIONS"}
    async with projection_session(factory=persistence.SessionLocal) as db:
        if changing:
            if not origin_allowed(request):
                raise HTTPException(403, "origin rejected")
            if path in PREAUTH:
                if request.headers.get("x-laterna-request") != "1" or not request.headers.get("content-type", "").startswith("application/json"):
                    raise HTTPException(403, "same-origin JSON request required")
            else:
                if management:
                    principal = await owner(db, request.cookies.get(OWNER_COOKIE))
                    nonce = principal.csrf_nonce if principal else None
                else:
                    nonce = await session_nonce(db, token)
                if nonce is None:
                    raise HTTPException(401, "нужно войти")
                if not secrets.compare_digest(request.headers.get("x-laterna-csrf", ""), nonce):
                    raise HTTPException(403, "CSRF rejected")
        if path in BOOTSTRAP or path.startswith("/api/instance/"):
            return None
        if management:
            principal = await owner(db, request.cookies.get(OWNER_COOKIE))
            if principal is None:
                raise HTTPException(401, "нужно подтвердить полномочие владельца")
            if path.endswith("/select") and expected(request) != await active_pair(db):
                raise HTTPException(409, "stale_context")
            return principal
        if path in PREAUTH:
            if expected(request) != await active_pair(db):
                raise HTTPException(409, "stale_context")
            return None
        if path == "/api/logout":
            return None
        ctx = await resolve(db, token_digest(token)) if token else None
        if ctx is None:
            raise HTTPException(404 if path.startswith("/uploads/") else 401, "нужно войти")
        if expected(request) != (ctx.campaign_id, ctx.generation):
            raise HTTPException(409, "stale_context")
        return ctx


class CampaignTransport:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        guarded = path.startswith("/api/") or path.startswith("/uploads/")
        if scope["type"] != "http" or not guarded or path == "/api/health" or scope["method"] == "OPTIONS":
            return await self.app(scope, receive, send)
        # FileResponse must emit bounded, checked chunks rather than hand an
        # unchecked whole file to a zero-copy server extension.
        extensions = dict(scope.get("extensions", {}))
        extensions.pop("http.response.pathsend", None)
        scope = dict(scope, extensions=extensions)
        request = Request(scope)
        started = False
        blocked = False
        context = None

        async def checked_send(message):
            nonlocal started, blocked
            if blocked:
                return
            if context is not None and message["type"] in {"http.response.start", "http.response.body"}:
                # Recheck before every emitted chunk, including expiry while stalled.
                async with projection_session(factory=persistence.SessionLocal) as db:
                    if hasattr(context, "actor"):
                        fresh = await resolve(db, context.actor.session)
                        valid = fresh is not None and same_principal(fresh.actor, context.actor)
                        if valid and path.startswith("/uploads/"):
                            from .media_access import allowed_upload
                            try:
                                valid = await allowed_upload(db, path.removeprefix("/uploads/"), context.actor.session)
                            except Exception:
                                valid = False
                        elif valid and getattr(request.state, "media_source", None) is not None:
                            from .media_access import response_media_current
                            try:
                                valid = await response_media_current(db, fresh, request.state.media_source)
                            except Exception:
                                valid = False
                        elif valid and path == "/api/campaign":
                            from .access_policy import permissions_stamp
                            try:
                                stamp = getattr(request.state, "permissions_stamp", None)
                                valid = stamp is not None and stamp == await permissions_stamp(db, fresh)
                            except Exception:
                                valid = False
                        elif valid and path.startswith("/api/characters"):
                            from .access_policy import resolve_character_access, project_character_for
                            from .models import Character
                            # Compare the complete issued projection, including effective
                            # tier and fields. Expiry needs no DB commit; alternate grants
                            # may still authorize exactly the same DTO.
                            try:
                                for dto in getattr(request.state, "character_projections", ()):
                                    char = await db.get(Character, dto["id"])
                                    access = await resolve_character_access(db, fresh, char) if char is not None else None
                                    if access is None or project_character_for(char, access) != dto:
                                        valid = False
                                        break
                            except Exception:
                                valid = False
                    else:
                        fresh = await owner(db, request.cookies.get(OWNER_COOKIE))
                        valid = fresh is not None and fresh.token_hash == context.token_hash
                if not valid:
                    if started:
                        raise ConnectionError("Authorization revoked during response")
                    # Do not raise another handled HTTPException through an
                    # exception response whose inner start flag is already set.
                    # Emit only the canonical refusal and discard the old body.
                    blocked = True
                    started = True
                    scene = path.startswith("/api/scenes/")
                    character_item = path.startswith("/api/characters/") and len(path) > len("/api/characters/")
                    hidden = scene or character_item or path.startswith("/uploads/") or path.startswith("/api/media/")
                    character_list = path == "/api/characters"
                    detail = "scene not found" if scene else "персонаж не найден" if character_item else "Not Found" if hidden else "нужно войти"
                    await JSONResponse({"detail": detail}, status_code=404 if hidden else 409 if character_list else 401,
                                       headers={"Cache-Control": "private, no-store", "Vary": "Cookie"})(scope, receive, send)
                    return
            if message["type"] == "http.response.start":
                headers = MutableHeaders(raw=message.setdefault("headers", []))
                if "no-store" not in headers.get("Cache-Control", "").lower():
                    headers["Cache-Control"] = "private, no-store"
                vary = {value.strip() for value in headers.get("Vary", "").split(",") if value.strip()}
                vary.add("Cookie")
                headers["Vary"] = ", ".join(sorted(vary))
                started = True
            await send(message)

        try:
            from .ci01_diagnostic import trace
            trace("http_request", operation="bootstrap" if path == "/api/bootstrap" else "other", method=scope["method"])
            async with operation(selecting=path.endswith("/select")):
                context = await authorize(request)
                await self.app(scope, receive, checked_send)
        except HTTPException as exc:
            if started:
                # A started response must terminate, never append private/error DTOs.
                raise
            await JSONResponse({"detail": exc.detail}, status_code=exc.status_code,
                               headers={"Cache-Control": "private, no-store", "Vary": "Cookie"})(scope, receive, send)
