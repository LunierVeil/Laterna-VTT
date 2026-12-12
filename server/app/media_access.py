"""AccessPolicy-backed media authorization (PB-12B1 / F04a).

Separates media read, attach and share:
- An upload URL is never a permission.
- Only committed references in authorized fields or session/generation-bound
  pending upload grants authorize reads.
- Read-only/temporary access (All, Selected, object_temp, visible foreign
  tokens, scene background, gm_private) never authorizes attaching that file
  to another field or object (prevents grant laundering).
"""
from __future__ import annotations

import asyncio
import anyio
from collections import OrderedDict
import json
from time import monotonic

from fastapi import Request
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException
from starlette.staticfiles import StaticFiles

from . import auth
from .access_policy import (
    is_gm_private_path,
    project_character_data,
    resolve_character_access,
    strip_gm_private,
)
from .campaign_context import CampaignContext, resolve as resolve_context
from .command_support import projected_token_portrait
from .models import Character, Scene, Token
from .recipient_projection import projection_session, read_snapshot, scene_token_visible
from .upload_files import (
    UPLOAD_NAME,
    UPLOAD_TEMP,
    upload_field_references as _upload_field_references,
    upload_references as _upload_references,
)

# Conservative limits; NOT production performance/SLA or asset limits.
MAX_MATCHES = 256
MAX_JSON_BYTES = 1_000_000
ACL_SECONDS = 1.0
PENDING_TTL = 600.0
PENDING_LIMIT = 256
_pending: OrderedDict[str, tuple[str, str, str, int, float]] = OrderedDict()
PRIVATE_HEADERS = {'Cache-Control': 'private, no-store', 'Vary': 'Cookie'}


def remember_upload(name: str, actor, campaign_id: str, generation: int | None = None) -> None:
    gen = actor.generation if generation is None else generation
    _pending[name] = (actor.id, actor.session, campaign_id, gen, monotonic() + PENDING_TTL)
    _pending.move_to_end(name)
    while len(_pending) > PENDING_LIMIT:
        _pending.popitem(last=False)


def pending_allowed(name: str, actor, campaign_id: str, generation: int | None = None) -> bool:
    grant = _pending.get(name)
    if grant is None:
        return False
    if grant[4] <= monotonic():
        _pending.pop(name, None)
        return False
    gen = actor.generation if generation is None else generation
    return grant[:4] == (actor.id, actor.session, campaign_id, gen)


def _character_references(raw: str, url: str) -> tuple[bool, bool]:
    """Compatibility helper returning (referenced_anywhere, is_projected_portrait)."""
    found, _, portrait = _character_references_for_tier(raw, url, "dnd5e", None)
    return found, portrait


def _character_references_for_tier(raw: str, url: str, system: str, tier: str | None) -> tuple[bool, bool, bool]:
    """Bounded JSON scan off the event loop.

    Returns (referenced_anywhere, allowed_in_projected_fields, is_projected_portrait).
    """
    if len(raw.encode('utf-8')) > MAX_JSON_BYTES:
        raise ValueError('media JSON budget exceeded')
    data = json.loads(raw)
    if not isinstance(data, dict):
        return False, False, False

    def _contains(node: object) -> bool:
        stack = [node]
        while stack:
            value = stack.pop()
            if isinstance(value, str):
                if value == url:
                    return True
            elif isinstance(value, dict):
                stack.extend(value.values())
            elif isinstance(value, list):
                stack.extend(value)
        return False

    referenced = _contains(data)
    if not referenced:
        return False, False, False
    projected_portrait = projected_token_portrait(data) == url
    if tier is None:
        return True, False, projected_portrait
    visible_data = project_character_data(system, data, tier)
    return True, _contains(visible_data), projected_portrait


def _character_owned_readable_contains(raw: str, url: str) -> bool:
    """Check whether url exists in a player-readable (non-gm_private) field."""
    if len(raw.encode('utf-8')) > MAX_JSON_BYTES:
        raise ValueError('media JSON budget exceeded')
    data = json.loads(raw)
    if not isinstance(data, dict):
        return False
    readable = strip_gm_private(data)
    stack = [readable]
    while stack:
        value = stack.pop()
        if isinstance(value, str):
            if value == url:
                return True
        elif isinstance(value, dict):
            stack.extend(value.values())
        elif isinstance(value, list):
            stack.extend(value)
    return False


async def can_read_media(db, ctx: CampaignContext, name: str) -> bool:
    """Check whether ctx.actor may read upload `name` based on committed refs or own pending grant."""
    actor = ctx.actor
    campaign_id = ctx.campaign_id
    active_id = ctx.active_scene_id
    url = '/uploads/' + name
    referenced, allowed = False, False
    visibility = {}

    scenes = (
        await db.scalars(
            select(Scene).where(Scene.campaign_id == campaign_id, Scene.background_url == url).limit(MAX_MATCHES + 1)
        )
    ).all()
    if len(scenes) > MAX_MATCHES:
        return False
    for scene in scenes:
        referenced = True
        allowed |= scene.campaign_id == campaign_id and (actor.is_gm or scene.id == active_id)

    tokens = (
        await db.execute(
            select(Token, Scene)
            .join(Scene, Scene.id == Token.scene_id)
            .where(Scene.campaign_id == campaign_id, Token.image_url == url)
            .limit(MAX_MATCHES + 1)
        )
    ).all()
    if len(tokens) > MAX_MATCHES:
        return False
    for token, scene in tokens:
        referenced = True
        if scene.campaign_id == campaign_id and (actor.is_gm or scene.id == active_id):
            allowed |= await scene_token_visible(db, actor, token, json.loads(scene.fog_json or '[]'), cache=visibility)

    characters = (
        await db.scalars(
            select(Character)
            .where(Character.campaign_id == campaign_id, Character.data_json.contains(name))
            .limit(MAX_MATCHES + 1)
        )
    ).all()
    if len(characters) > MAX_MATCHES:
        return False
    for character in characters:
        access = await resolve_character_access(db, ctx, character)
        tier = access.tier if access is not None else None
        found, allowed_in_fields, portrait = await run_in_threadpool(
            _character_references_for_tier, character.data_json or '{}', url, character.system, tier
        )
        if not found:
            continue
        referenced = True
        if allowed_in_fields:
            allowed = True
        elif portrait and not actor.is_gm:
            linked = (
                await db.execute(
                    select(Token, Scene)
                    .join(Scene, Scene.id == Token.scene_id)
                    .where(
                        Token.character_id == character.id,
                        Scene.campaign_id == campaign_id,
                        Scene.id == active_id,
                    )
                    .limit(MAX_MATCHES + 1)
                )
            ).all()
            if len(linked) > MAX_MATCHES:
                return False
            for token, scene in linked:
                allowed |= await scene_token_visible(db, actor, token, json.loads(scene.fog_json or '[]'), cache=visibility)

    if referenced:
        return bool(allowed)
    return pending_allowed(name, actor, campaign_id, ctx.generation)


async def can_attach_media(db, ctx: CampaignContext, name: str) -> bool:
    """Check whether ctx.actor may add a NEW reference to upload `name` (F04a).

    Read-only/temporary access (All, Selected, object_temp, visible foreign
    tokens, scene background, gm_private) does NOT authorize attaching the file
    to another field or object.
    """
    actor = ctx.actor
    campaign_id = ctx.campaign_id
    if actor.is_gm:
        return await can_read_media(db, ctx, name)
    if pending_allowed(name, actor, campaign_id, ctx.generation):
        return True
    url = '/uploads/' + name
    # Ownership does not authorize reading a hidden or inactive source field.
    own_tokens = (
        await db.execute(
            select(Token, Scene).join(Scene, Scene.id == Token.scene_id).where(
                Scene.campaign_id == campaign_id,
                Scene.id == ctx.active_scene_id,
                Token.owner_id == actor.id,
                Token.image_url == url,
            ).limit(MAX_MATCHES + 1)
        )
    ).all()
    if len(own_tokens) > MAX_MATCHES:
        return False
    visibility = {}
    for token, scene in own_tokens:
        if await scene_token_visible(db, actor, token, json.loads(scene.fog_json or '[]'), cache=visibility):
            return True
    # Player may reuse a file already present in a player-readable (non-gm_private)
    # field of a committed Character they own in this campaign.
    own_chars = (
        await db.scalars(
            select(Character)
            .where(
                Character.campaign_id == campaign_id,
                Character.owner_id == actor.id,
                Character.data_json.contains(name),
            )
            .limit(MAX_MATCHES + 1)
        )
    ).all()
    if len(own_chars) > MAX_MATCHES:
        return False
    for character in own_chars:
        access = await resolve_character_access(db, ctx, character)
        if access is not None and access.tier == 'owner' and await run_in_threadpool(_character_owned_readable_contains, character.data_json or '{}', url):
            return True
    return False


async def can_share_media(db, ctx: CampaignContext, character: Character) -> bool:
    """GM-only validation that all media refs inside a shared Character belong to this campaign."""
    if not ctx.actor.is_gm or character.campaign_id != ctx.campaign_id:
        return False
    try:
        parsed = json.loads(character.data_json or '{}')
    except (ValueError, TypeError):
        return False
    names = _upload_references(parsed)
    if len(names) > MAX_MATCHES:
        return False
    for name in sorted(names):
        if not await can_read_media(db, ctx, name):
            return False
    return True


async def attachment_allowed(actor, event_name: str, payload: dict) -> bool:
    """A new reference cannot manufacture a read grant to somebody else's file.

    Inspect canonical handler output in a separate committed read transaction,
    comparing field-level references so unchanged GM-only attachments do not
    block legitimate edits of other fields while moving a GM-only reference to
    a player-readable field is rejected.
    """
    with anyio.CancelScope(shield=True):
        return await _attachment_allowed(actor, event_name, payload)


async def _attachment_allowed(actor, event_name: str, payload: dict) -> bool:
    if event_name in ('character.created', 'character.saved'):
        raw_data = payload['character']['data']
        field_refs = _upload_field_references(raw_data)
        if not field_refs:
            return True
        if len(field_refs) > MAX_MATCHES:
            return False
        try:
            async with asyncio.timeout(ACL_SECONDS):
                async with projection_session() as db:
                    await read_snapshot(db)
                    ctx = await resolve_context(db, actor.session)
                    if ctx is None or (ctx.actor.id, ctx.actor.is_gm) != (actor.id, actor.is_gm):
                        return False
                    target = await db.get(Character, payload['character']['id'])
                    if target is not None and target.campaign_id == ctx.campaign_id:
                        previous_refs = _upload_field_references(json.loads(target.data_json or '{}'))
                    else:
                        previous_refs = set()
                    new_refs = field_refs - previous_refs
                    if not new_refs:
                        return True
                    checked_names: set[str] = set()
                    for field_path, name in sorted(new_refs):
                        if not ctx.actor.is_gm and is_gm_private_path(field_path):
                            return False
                        if name in checked_names:
                            continue
                        if not await can_attach_media(db, ctx, name):
                            return False
                        checked_names.add(name)
            return True
        except (TimeoutError, ValueError, TypeError, RecursionError, SQLAlchemyError):
            return False

    if event_name in ('token.added', 'token.updated'):
        value = payload['token'].get('image_url')
    elif event_name == 'scene.updated':
        value = payload.get('background_url')
    else:
        return True
    names = _upload_references(value)
    if not names:
        return True
    if len(names) > MAX_MATCHES:
        return False
    try:
        async with asyncio.timeout(ACL_SECONDS):
            async with projection_session() as db:
                await read_snapshot(db)
                ctx = await resolve_context(db, actor.session)
                if ctx is None or (ctx.actor.id, ctx.actor.is_gm) != (actor.id, actor.is_gm):
                    return False
                if event_name.startswith('token.'):
                    target = await db.get(Token, payload['token']['id'])
                    scene = await db.get(Scene, target.scene_id) if target else None
                    previous = _upload_references(target.image_url) if target and scene and scene.campaign_id == ctx.campaign_id else set()
                else:
                    previous = set()
                for name in sorted(names):
                    if name not in previous and not await can_attach_media(db, ctx, name):
                        return False
        return True
    except (TimeoutError, ValueError, TypeError, RecursionError, SQLAlchemyError):
        return False


async def allowed_upload(db, name: str, session_hash: str) -> bool:
    with anyio.CancelScope(shield=True):
        return await _allowed_upload(db, name, session_hash)


async def _allowed_upload(db, name: str, session_hash: str) -> bool:
    await read_snapshot(db)
    ctx = await resolve_context(db, session_hash)
    if ctx is None:
        return False
    return await can_read_media(db, ctx, name)


class RecipientUploads(StaticFiles):
    async def get_response(self, path, scope):
        if path.replace("\\", "/").rsplit("/", 1)[-1].startswith(UPLOAD_TEMP):
            raise HTTPException(404, headers=PRIVATE_HEADERS)
        if not UPLOAD_NAME.fullmatch(path):
            raise HTTPException(404, headers=PRIVATE_HEADERS)
        request = Request(scope)
        token = request.cookies.get(auth.SESSION_COOKIE)
        if not token:
            raise HTTPException(404, headers=PRIVATE_HEADERS)
        try:
            async with asyncio.timeout(ACL_SECONDS):
                async with projection_session() as db:
                    allowed = await allowed_upload(db, path, auth.session_id(token))
            if not allowed:
                raise HTTPException(404, headers=PRIVATE_HEADERS)
        except (TimeoutError, ValueError, TypeError, RecursionError, SQLAlchemyError):
            raise HTTPException(404, headers=PRIVATE_HEADERS) from None
        response = await super().get_response(path, scope)
        response.headers['Cache-Control'] = 'private, no-store'
        response.headers['Vary'] = 'Cookie'
        return response


def attachment_leases(actor, event_name: str, payload: dict) -> tuple:
    """Capture only the caller's pending leases referenced by canonical output."""
    if event_name in {'character.created', 'character.saved'}:
        value = payload['character']['data']
    elif event_name in {'token.added', 'token.updated'}:
        value = payload['token'].get('image_url')
    elif event_name == 'scene.updated':
        value = payload.get('background_url')
    else:
        return ()
    return tuple((name, _pending[name]) for name in sorted(_upload_references(value))
                 if pending_allowed(name, actor, actor.campaign_id, actor.generation))


def consume_upload_leases(leases) -> None:
    # Synchronous retirement immediately after successful DB commit, before any
    # publication/await. Failed/uncertain commits retain the existing HOLD fence.
    for name, lease in leases:
        if _pending.get(name) == lease:
            _pending.pop(name)


async def response_media_current(db, ctx, witness) -> bool:
    """The same source policy for cached/uncached derivatives and scene previews."""
    from . import previews
    name, scene_id, source_url = witness
    if scene_id is not None:
        scene = await db.get(Scene, scene_id)
        if not ctx.actor.is_gm or scene is None or scene.campaign_id != ctx.campaign_id or scene.background_url != source_url:
            return False
    source = previews.UPLOAD_DIR / name
    return (not source.is_symlink() and source.is_file()
            and await can_read_media(db, ctx, name))
