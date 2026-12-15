from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit
from contextlib import asynccontextmanager

import uuid
import anyio

from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket, WebSocketDisconnect
from pydantic import BaseModel
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from starlette.websockets import WebSocketDisconnected, WebSocketState
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.engine import Connection
from sqlalchemy.orm import Session, selectinload

from . import auth, config, fog, protocol, roles, uvtt, uvtt_import, visual_lighting
from .access_policy import (
    character_audience_map,
    character_matches_query,
    clear_expired_grant_tracking,
    filter_readable_characters,
    permissions_view,
    permissions_stamp,
    permission_view_stamp,
    project_character_for,
    resolve_character_access,
)
from .recipient_projection import command_target_visible, projection_session, read_snapshot, recipient, token_visible, visible_state
from .media_access import RecipientUploads, attachment_allowed, remember_upload
from .gameplay_visibility import Witnessed, capture_scene, calculate_bounded
from .config import (
    FRONTEND_URLS,
    LOGIN_MAX_FAILURES,
    LOGIN_MAX_FAILURES_PER_IP,
    LOGIN_MAX_FAILURES_PER_NAME,
    LOGIN_NAME_WINDOW,
    LOGIN_WINDOW,
    MAX_PLAYER_UPLOAD_BYTES,
    MAX_UPLOAD_BYTES,
    PUBLIC_URL,
    TRUST_PROXY,
    UPLOAD_DIR,
    WEB_DIST,
)
from .command_dispatch import create_command_dispatcher
from .campaign_lookup import get_campaign
from .campaign_context import CampaignContext, active_pair, current as context_current, scene_links_valid, same_principal
from .campaign_lifecycle import operation, nested, scene_lock
from .campaign_http import create_campaign_router
from .campaign_transport import CampaignTransport
from .auth_http import (
    client_ip,
    create_auth_router,
    invite_request_limiter,
    ip_limiter,
    login_limiter,
    name_limiter,
    registration_ip_limiter,
    registration_link_limiter,
    require_actor,
    session_actor,
)
from .previews import preview_file
from .db import Base, SessionLocal, engine, get_session, init_db, initialize_file_db
from .handlers import CAMPAIGN_HANDLERS, EPHEMERAL, HANDLERS, HIDDEN, CommandError, _mob_portrait
from .hub import hub
from .drag_preview import DragPreviews

previews = DragPreviews(hub)
from .models import Campaign, Character, InstanceState, Invite, Message, Scene, SceneFolder, Token, User
from .roles import Actor, gm_key_notice, initialize_gm_key, is_gm_key
from .instance_backup import BackupError, OnlineBackup
from .backup_control import control_directory, serve_backups
from .automatic_backup import BackupPolicy, serve_automatic_backups
from .upload_files import publish_upload
from .storage_lock import own_storage
from .offline_cutover import check_admission, runtime_lease
from .storage_preflight import StorageError, check_storage, prepare_storage


log = logging.getLogger("laterna")


@asynccontextmanager
async def lifespan(app: FastAPI):
    with runtime_lease(config.SERVER_DIR), own_storage(config.STORAGE_PATHS):
        try:
            # A stopped worker's asyncio locks belong to its old event loop.
            # Storage ownership excludes a second live runtime on this store.
            if hub.transports() or hub._deliveries or any(lock.locked() for lock in hub._locks.values()):
                raise StorageError("Прежний игровой runtime ещё не завершён.")
            hub._locks.clear()
            activated = check_admission(config.STORAGE_PATHS, config.SERVER_DIR)
            schema = {table.name: set(table.columns.keys()) for table in Base.metadata.sorted_tables}
            state = check_storage(config.STORAGE_PATHS, server_dir=config.SERVER_DIR,
                                  cwd=config.STARTUP_CWD, env=os.environ, schema=schema,
                                  require_supported_catalog=True, require_current_revision=True)
            if (activated or os.getenv("LANTERNA_REQUIRE_EXISTING") == "1") and state != "existing":
                raise StorageError("Указанный восстановленный DataHome не содержит готовый стол.")
            prepare_storage(config.STORAGE_PATHS, state)
            if state == "first_run" and engine.dialect.name == "sqlite":
                # The empty reserved database is not a usable DataHome.
                # Prepare the key before committing version and seed together.
                initialize_gm_key(allow_create=True)
                database = Path(config.STORAGE_PATHS.database_url.database)
                await anyio.to_thread.run_sync(initialize_file_db, database, _seed_file_db)
            else:
                if state != "existing":
                    await init_db()
                    await ensure_demo_scene()
                initialize_gm_key(allow_create=state != "existing")
            async with SessionLocal() as db:
                await uvtt_import.recover_uvtt_staging(db, UPLOAD_DIR, startup=True)
            print(f"\n  {gm_key_notice()}\n", flush=True)
            async def expire_previews():
                while True:
                    await asyncio.sleep(0.25)
                    try:
                        async with nested():
                            await previews.expire()
                    except HTTPException:
                        pass

            async def expire_temp_grants():
                while True:
                    await asyncio.sleep(2.0)
                    try:
                        await notify_expired_temp_grants()
                    except HTTPException:
                        pass
                    except Exception:
                        log.exception("ошибка проверки истёкших временных грантов")
            backup = OnlineBackup(config.STORAGE_PATHS, schema, external_key=roles.GM_KEY_SOURCE == "env")
            app.state.instance_backup = backup
            control = None
            if os.getenv("LANTERNA_BACKUP_CONTROL") == "1":
                try:
                    root = control_directory(config.STORAGE_PATHS)
                except (BackupError, StorageError, OSError) as exc:
                    log.warning("Локальное резервное копирование недоступно: %s", exc)
                else:
                    control = asyncio.create_task(serve_backups(root, backup))
            automatic_stop = asyncio.Event()
            automatic = None
            if os.getenv("LANTERNA_AUTO_BACKUP", "1") != "0" and config.STORAGE_PATHS.mode != "overrides":
                try:
                    control_directory(config.STORAGE_PATHS)
                    policy = BackupPolicy.from_env(os.environ)
                except (BackupError, StorageError, OSError) as exc:
                    log.warning("Автоматическое копирование недоступно: %s", exc)
                else:
                    automatic = asyncio.create_task(serve_automatic_backups(backup, policy, automatic_stop))
            expiry = asyncio.create_task(expire_previews())
            grant_expiry = asyncio.create_task(expire_temp_grants())
            try:
                yield
            finally:
                with anyio.CancelScope(shield=True):
                    automatic_stop.set()
                    if control is not None:
                        control.cancel()
                        result, = await asyncio.gather(control, return_exceptions=True)
                        if result and not isinstance(result, asyncio.CancelledError):
                            log.error("Локальное резервное копирование недоступно: %s", result)
                    if automatic is not None:
                        result, = await asyncio.gather(automatic, return_exceptions=True)
                        if result and not isinstance(result, asyncio.CancelledError):
                            log.error("Автоматическое копирование остановлено: %s", type(result).__name__)
                    await backup.close()
                expiry.cancel()
                grant_expiry.cancel()
                from contextlib import suppress
                with suppress(asyncio.CancelledError):
                    await expiry
                with suppress(asyncio.CancelledError):
                    await grant_expiry
                with anyio.CancelScope(shield=True):
                    await hub.shutdown()
                    await previews.clear_scene()
                    visual_lighting.clear()
        finally:
            with anyio.CancelScope(shield=True):
                await engine.dispose()


app = FastAPI(title="Laterna VTT", lifespan=lifespan)

# Сжатие: через туннель скорость бывает 15-30 КБ/с, а скрипт приложения -
# полмегабайта. Сжатый он втрое меньше. На websocket не действует.
app.add_middleware(GZipMiddleware, minimum_size=1024)

app.add_middleware(
    CORSMiddleware,
    allow_origins=list(FRONTEND_URLS),
    allow_methods=["*"],
    allow_headers=["*"],
)
app.add_middleware(CampaignTransport)


def _seed_demo_scene(db: Session) -> None:
    """Prepare the initial campaign and its active scene in the caller's transaction."""
    if db.execute(select(Scene).limit(1)).scalar_one_or_none():
        return
    campaign = Campaign(name="Песочница")
    db.add(campaign)
    db.flush()
    scene = Scene(campaign_id=campaign.id, name="Первая сцена")
    db.add(scene)
    db.flush()
    campaign.active_scene_id = scene.id
    db.add(InstanceState(id=1, active_campaign_id=campaign.id, generation=0))
    db.flush()


def _seed_file_db(connection: Connection) -> None:
    with Session(bind=connection, join_transaction_mode="rollback_only") as db:
        _seed_demo_scene(db)


async def ensure_demo_scene() -> None:
    async with SessionLocal() as db:
        await db.run_sync(_seed_demo_scene)
        await db.commit()


def can_see(actor: Actor, campaign: Campaign, scene_id: str) -> bool:
    """Игрок видит только активную сцену, ГМ - любую."""
    return actor.is_gm or scene_id == campaign.active_scene_id



async def recipient_current(scene_id: str, actor: Actor, message: dict, *, require_scene: bool = False) -> bool:
    # Campaign controls must reach players leaving an inactive/deleted scene.
    controls = not require_scene and message.get("type") in ("campaign", "presence", "auth_required")
    async with projection_session() as db:
        witness = getattr(message, 'los_stamp', None) or getattr(message.get('scene'), 'los_stamp', None)
        with anyio.CancelScope(shield=True):
            if witness:
                await read_snapshot(db)
            subject = await recipient(db, actor.session, scene_id=None if controls else scene_id)
            access_stamp = getattr(message, 'access_stamp', None)
            if subject is not None and access_stamp is not None:
                ctx = CampaignContext(subject[0], subject[1], subject[0].generation, subject[2])
                if isinstance(access_stamp, tuple) and len(access_stamp) >= 2 and access_stamp[0] == 'character':
                    row = await db.get(Character, access_stamp[1])
                    access = await resolve_character_access(db, ctx, row) if row is not None else None
                    if row is None or access is None or access.stamp(row) != access_stamp:
                        return False
                if isinstance(access_stamp, tuple) and access_stamp[0] == 'permissions':
                    try:
                        if await permissions_stamp(db, ctx) != access_stamp:
                            return False
                    except CommandError:
                        return False
            character = message.get('character')
            if message.get('type') == 'reply':
                character = message.get('payload', {}).get('character')
            if subject is not None and isinstance(character, dict) and access_stamp is None:
                ctx = CampaignContext(subject[0], subject[1], subject[0].generation, subject[2])
                row = await db.get(Character, character.get('id'))
                if row is None or await resolve_character_access(db, ctx, row) is None:
                    return False
            if subject is not None and witness:
                frame = await capture_scene(db, scene_id, actor.id)
                if frame is None or frame.stamp != witness:
                    return False
            visual_stamp = getattr(message, 'visual_stamp', None) or getattr(message.get('scene'), 'visual_stamp', None)
            if visual_stamp is not None and visual_stamp != visual_lighting.stamp(scene_id):
                return False
    return subject is not None and same_principal(subject[0], actor)


hub.recipient_guard = recipient_current


async def prepare_delivery(scene_id, actor, message):
    """Freeze scene-sensitive legacy and experimental payload provenance.

    Actual delivery still rechecks authorization. This witness also protects
    legacy previews/events queued before fog/ownership/geometry changes.
    """
    preview_source = getattr(message, 'preview_source', None)
    preview_epoch = getattr(message, 'preview_epoch', None)
    preview_stream = getattr(message, 'preview_stream', None)
    visual_stamp = getattr(message, 'visual_stamp', None) or getattr(message.get('scene'), 'visual_stamp', None)
    if not actor.is_gm and message.get('type') in {'snapshot', 'event', 'token_preview', 'ping'}:
        witness = getattr(message, 'los_stamp', None) or getattr(message.get('scene'), 'los_stamp', None)
        if witness is None:
            async with projection_session() as db:
                await read_snapshot(db)
                frame = await capture_scene(db, scene_id, actor.id)
            if frame is None:
                return None
            witness = frame.stamp
        message = Witnessed(message, witness)
    if message.get('type') in {'snapshot', 'token_preview'}:
        if not isinstance(message, Witnessed):
            message = Witnessed(message, None)
        message.visual_stamp = visual_stamp if visual_stamp is not None else visual_lighting.stamp(scene_id)
    if message.get('type') == 'token_preview' and not message.get('end'):
        if preview_source is None or preview_epoch is None or preview_stream is None:
            return None
        message.preview_source = preview_source
        message.preview_epoch = preview_epoch
        message.preview_stream = preview_stream
    return message


hub.prepare_delivery = prepare_delivery


def preview_current(scene_id, message):
    if message.get('type') == 'token_preview' and not message.get('end'):
        stream = next((s for s in previews.streams.values() if s.scene_id == scene_id
                       and s.drag_id == message.get('drag_id') and id(s.ws) == getattr(message, 'preview_source', None)
                       and s.incarnation == getattr(message, 'preview_stream', None)), None)
        return stream is not None and previews.epoch[scene_id] == getattr(message, 'preview_epoch', None) and hub.registered(stream.scene_id, stream.ws, stream.actor)
    return True


async def initial_access(scene_id, actor):
    """Separate scope/principal/scene loss from a stale projection witness."""
    async with projection_session() as db:
        with anyio.CancelScope(shield=True):
            if await active_pair(db) != (actor.campaign_id, actor.generation):
                return 'context'
            subject = await recipient(db, actor.session)
            if subject is None or not same_principal(subject[0], actor):
                return 'auth'
            subject = await recipient(db, actor.session, scene_id=scene_id)
            return 'current' if subject is not None and same_principal(subject[0], actor) else 'scene'


async def capture_initial(db, scene_id, actor):
    """One coherent read, including provenance, chat and the current projection."""
    if config.EXPERIMENTAL_VISIBILITY:
        snap = await scene_snapshot(db, scene_id, actor)  # Own shielded reads; bounded CPU stays cancellable.
    else:
        with anyio.CancelScope(shield=True):
            snap = await scene_snapshot(db, scene_id, actor)
    if snap is None:
        return None
    if not getattr(snap, 'los_stamp', None):
        with anyio.CancelScope(shield=True):
            frame = await capture_scene(db, scene_id, actor.id)
        if frame is None:
            return None
        snap = Witnessed(snap, frame.stamp)
    snap.visual_stamp = visual_lighting.stamp(scene_id)
    you = {'id': actor.id, 'name': actor.name, 'is_gm': actor.is_gm}
    if actor.is_gm:
        you['public_url'] = PUBLIC_URL
    return protocol.snapshot(snap['seq'], snap, you)


async def refresh_initial(delivery, packet=None):
    from .ws_delivery import BOOTSTRAP_RECAPTURES
    if (delivery is None or delivery.retired or not delivery.initializing
            or delivery.bootstrap_recaptures >= BOOTSTRAP_RECAPTURES):
        return None
    delivery.bootstrap_recaptures += 1
    async with scene_lock(delivery.scene_id):
        async with projection_session() as db:
            with anyio.CancelScope(shield=True):
                await read_snapshot(db)
                subject = await recipient(db, delivery.actor.session, scene_id=delivery.scene_id)
            if subject is None or not same_principal(subject[0], delivery.actor):
                return None
            message = await capture_initial(db, delivery.scene_id, delivery.actor)
        if message is None:
            return None
        message = hub.bound_message(message, delivery.actor)
        return message if delivery.rebase_bootstrap(message, packet) else None


async def delivery_current(delivery, packet):
    message = packet.message
    if not preview_current(delivery.scene_id, message):
        return None  # Explicitly disposable ephemeral state; never skip a seq event.
    allowed = await recipient_current(delivery.scene_id, delivery.actor, message,
                                      require_scene=delivery.initializing and packet.scene_bound)
    if not allowed:
        if delivery.initializing and packet.scene_bound:
            access = await initial_access(delivery.scene_id, delivery.actor)
            if access == 'current' and packet.bootstrap and message.get('type') == 'snapshot':
                # No send has started; recapture and cut the covered provisional
                # prefix atomically under this writer's existing admission.
                return await refresh_initial(delivery, packet) is not None
            delivery.refusal_notice = access in {'auth', 'context'}
            delivery.refusal_code = {'auth': 4401, 'context': 4409}.get(access, 1013)
            return False
        # Stale projection needs resync, not a fictitious password/session error.
        delivery.refusal_notice = not await recipient_current(delivery.scene_id, delivery.actor, {'type': 'presence'})
        delivery.refusal_code = 4401 if delivery.refusal_notice else 1013
    if not preview_current(delivery.scene_id, message):
        return None
    return allowed


async def delivery_retired(ws):
    try:
        async with operation():
            await previews.drop_socket(ws)
            await hub.broadcast_all(protocol.presence(hub.users()))
    except HTTPException:
        pass  # The socket finally/shutdown also owns transient cleanup.


hub.delivery_guard = delivery_current
hub.on_retire = delivery_retired


async def send_initial(websocket: WebSocket, scene_id: str, actor: Actor, message: dict, *, scene_bound: bool = True, transport=None) -> bool:
    """Unjoined sockets need the same fresh check as registered hub recipients.

    Initial campaign follows its scene snapshot, so it cannot use the normal
    campaign-control exception for inactive scenes. All DB sessions close before
    network sends. Initializing FIFO reserves snapshot → campaign before active
    delivery; neither lifecycle nor scene lock is held while awaiting transport.
    """
    redirect = None
    receipt = None
    async with operation():
        delivery = transport if transport is not None else hub._deliveries.get(websocket)
        if delivery is not None and (delivery.retired or hub._deliveries.get(websocket) is not delivery):
            return False
        valid = await recipient_current(scene_id, actor, message, require_scene=scene_bound)
        access = 'current' if valid else await initial_access(scene_id, actor)
        if not valid and access == 'current' and message.get('type') == 'snapshot':
            message = await refresh_initial(delivery)
            valid = message is not None
        if valid:
            if message.get('type') == 'campaign':
                # The captured view may predate the snapshot's physical send.
                async with projection_session() as db:
                    with anyio.CancelScope(shield=True):
                        message = await campaign_view(db, await get_campaign(db), actor)
                if delivery is not None and scene_bound:
                    delivery.rebase_campaign()
            if delivery is not None and (delivery.retired or hub._deliveries.get(websocket) is not delivery):
                return False
            accepted = await hub.send(websocket, message, actor=actor, scene_bound=scene_bound)
            delivery = hub._deliveries.get(websocket)
            receipt = delivery.last_receipt if delivery is not None and accepted else None
        elif scene_bound and access == 'scene':
            async with projection_session() as db:
                with anyio.CancelScope(shield=True):
                    subject = await recipient(db, actor.session)
                    if subject and same_principal(subject[0], actor):
                        redirect = await campaign_view(db, await get_campaign(db), actor)
        if not valid and redirect is None:
            if access in {'auth', 'context'}:
                await hub.send(websocket, {"type": "auth_required"})
            await hub.close(websocket, code={'auth': 4401, 'context': 4409}.get(access, 1013))
    if not valid:
        if redirect is not None and await send_initial(websocket, scene_id, actor, redirect, scene_bound=False, transport=delivery):
            await hub.close(websocket, code=4000)
        return False
    # Waiting for a writer must never retain lifecycle or scene admission.
    return bool(await receipt) if receipt is not None else accepted


async def campaign_users(db: AsyncSession, campaign: Campaign) -> list[dict]:
    users = await db.execute(
        select(User).where(User.campaign_id == campaign.id).order_by(User.created_at)
    )
    return [u.to_dict() for u in users.scalars()]


async def campaign_view(db: AsyncSession, campaign: Campaign, actor: Actor) -> dict:
    data = await _campaign_view(db, campaign, actor)
    if not actor.id:  # internal scene catalog composition only
        return data
    ctx = CampaignContext(actor, campaign.id, actor.generation, campaign.active_scene_id)
    view = await permissions_view(db, ctx)
    data.update(view)
    return Witnessed(data, None, access_stamp=permission_view_stamp(ctx, view))


async def _campaign_view(db: AsyncSession, campaign: Campaign, actor: Actor) -> dict:
    # Список игроков видят все: имена и так видны в чате и присутствии, а
    # клиенту он нужен, чтобы показать, чей это токен.
    active = await db.get(Scene, campaign.active_scene_id) if campaign.active_scene_id else None
    if active is None or active.campaign_id != campaign.id:
        raise HTTPException(503, "campaign context HOLD")
    users = await campaign_users(db, campaign)
    if not actor.is_gm:
        message = protocol.campaign(campaign.active_scene_id, None, users)
        message["active_scene_name"] = active.name if active else ""
        return message
    scenes = (
        await db.execute(
            select(Scene).where(
                Scene.campaign_id == campaign.id,
                Scene.folder_id.is_(None) | Scene.folder_id.in_(
                    select(SceneFolder.id).where(SceneFolder.campaign_id == campaign.id)),
            ).order_by(Scene.sort_order.asc().nulls_last(), Scene.created_at, Scene.id)
        )
    ).scalars()
    invites = await db.execute(
        select(Invite).where(
            Invite.campaign_id == campaign.id,
            Invite.user_id.is_(None) | Invite.user_id.in_(
                select(User.id).where(User.campaign_id == campaign.id)),
        ).order_by(Invite.created_at)
    )
    msg = protocol.campaign(
        campaign.active_scene_id, [{"id": s.id, "name": s.name, "folder_id": s.folder_id,
            "preview_url": f"/api/scenes/{s.id}/preview?v={s.background_url.rsplit('/', 1)[-1]}" if s.background_url else None} for s in scenes], users
    )
    msg["active_scene_name"] = active.name if active else ""
    folders = (await db.execute(select(SceneFolder).where(SceneFolder.campaign_id == campaign.id).order_by(SceneFolder.created_at, SceneFolder.id))).scalars()
    msg["folders"] = [f.to_dict() for f in folders]
    # Ожидающие приглашения - только мастеру, и без самих кодов.
    msg["invites"] = [i.to_dict() for i in invites.scalars()]
    return msg


async def publish_campaign(db: AsyncSession, campaign: Campaign) -> None:
    """Разослать новый список сцен и выгнать тех, кому в своей сцене больше нельзя.

    Игрок, чья сцена перестала быть активной, сначала получает, куда
    переходить, а потом сервер сам закрывает его сокет: полагаться на то,
    что клиент уйдёт сам, нельзя - иначе модифицированный клиент остался
    бы смотреть, как ГМ готовит следующую сцену.
    """
    from .campaign_lifecycle import publishing
    publishing()
    gm_view = await campaign_view(db, campaign, Actor(id="", name="", is_gm=True))
    player_view = protocol.campaign(campaign.active_scene_id, None, gm_view["users"])
    player_view["active_scene_name"] = gm_view["active_scene_name"]
    existing = {s["id"] for s in gm_view["scenes"]}
    alive = {u["id"] for u in gm_view["users"]}
    for scene_id, ws, actor in hub.transports():
        # Удалённого игрока выгоняем сразу, а не когда он сам отключится.
        view = await campaign_view(db, campaign, actor) if actor.id in alive else (gm_view if actor.is_gm else player_view)
        gone = actor.id not in alive
        if gone or scene_id not in existing or not can_see(actor, campaign, scene_id):
            hub.leave(scene_id, ws)
            try:
                await hub.send(ws, view, actor=actor)
                await hub.close(ws, code=4000)
            except Exception:
                pass
        else:
            await hub.send(ws, view)


def message_for(message: dict, actor: Actor) -> dict:
    """Сообщение чата глазами получателя.

    Скрытый бросок мастера игроку - заглушка: кто бросил, и всё. Ни
    формулы, ни кубов, ни итога: прятать на клиенте бесполезно, всё
    пришедшее видно в DevTools.
    """
    roll = message.get("roll") or {}
    if not roll.get("hidden") or actor.is_gm or actor.id == message.get("author_id"):
        return message
    return {
        "id": message["id"],
        "author": message["author"],
        "author_id": message["author_id"],
        "text": "",
        "kind": "hidden_roll",
        "roll": None,
        "created_at": message["created_at"],
    }


def combat_for(combat: dict | None, actor: Actor) -> dict | None:
    """Бой глазами получателя: игроку - без скрытых участников (засада)."""
    if combat is None:
        return combat
    marks = combat.get("__visibility")
    if marks is not None:
        clean = {key: value for key, value in combat.items() if key != "__visibility"}
        if actor.is_gm:
            return clean
        entries = [entry for entry in combat["entries"]
                   if entry.get("token_id") in marks and visible_state(actor, **marks[entry["token_id"]])]
        return {**clean, "entries": entries,
                "current": clean.get("current") if any(e["id"] == clean.get("current") for e in entries) else None}
    if actor.is_gm:
        return combat
    return {**combat, "entries": [e for e in combat["entries"] if not e.get("hidden")]}


def token_visibility_mark(token: Token, regions: list[dict]) -> dict:
    return {"gm_layer": token.layer == "gm", "owner_id": token.owner_id,
            "obscured": fog.contains_point(regions, token.x, token.y)}


_CHAR_OWNER = "__char_owner_id"


def token_for(token: dict, actor: Actor) -> dict:
    """Токен глазами получателя: боевое состояние (hp, instance_state) видит
    ГМ и владелец одновременно токена и связанного листа. Транзиентный ключ
    владельца связанного листа всегда удаляется из wire DTO."""
    char_owner_id = token.get(_CHAR_OWNER)
    clean = {k: v for k, v in token.items() if k != _CHAR_OWNER}
    if actor.is_gm:
        return clean
    owner_id = clean.get("owner_id")
    char_id = clean.get("character_id")
    allowed = (
        owner_id is not None
        and owner_id == actor.id
        and (char_id is None or (char_owner_id is not None and char_owner_id == actor.id))
    )
    if allowed:
        return clean
    return {**clean, "hp": None, "instance_state": None}


def event_for(actor: Actor, name: str, seq: int, payload: dict, hidden, cmd_id: str | None) -> dict:
    """Событие сцены глазами получателя.

    Токены слоя ГМ и то, что под туманом, игроку не уходят. Но seq сцены у всех один, и если
    просто не отправить событие, клиент увидит разрыв нумерации и
    перезапросит весь снапшот. Поэтому - пустое событие с тем же seq:
    порядок сохранён, содержимого нет.
    """
    if name == "combat.updated":
        payload = {"combat": combat_for(payload["combat"], actor)}
    if isinstance(payload.get("token"), dict):
        payload = {**payload, "token": token_for(payload["token"], actor)}
    if hidden is None:
        return protocol.event(name, seq, payload, cmd_id)
    if hidden["kind"] == "fog":
        # Туман: мастеру - только сам туман; игроку - ещё что у него
        # появилось (вышло из тумана) и что исчезло (ушло под туман).
        if actor.is_gm:
            return protocol.event(name, seq, payload, cmd_id)
        extra: dict = {"add_tokens": [], "remove_tokens": [], "add_walls": [], "remove_walls": []}
        for c in hidden["changes"]:
            b, a = _visible(c, actor, 0), _visible(c, actor, 1)
            if b == a:
                continue
            if c["kind"] == "token":
                extra["add_tokens" if a else "remove_tokens"].append(token_for(c["full"], actor) if a else c["id"])
            else:
                extra["add_walls" if a else "remove_walls"].append(c["full"] if a else c["id"])
        return protocol.event(name, seq, {**payload, **extra}, cmd_id)
    if actor.is_gm:
        return protocol.event(name, seq, payload, cmd_id)
    kind = hidden["kind"]
    before, after = _visible(hidden, actor, 0), _visible(hidden, actor, 1)
    if not before and not after:
        return protocol.event("noop", seq, {}, None)
    obj_id = payload.get("id") or payload.get(kind, {}).get("id")
    if before and not after:  # был виден - спрятали (слой ГМ или туман)
        return protocol.event(f"{kind}.removed", seq, {"id": obj_id}, cmd_id)
    if after and not before:  # был скрыт - показали
        full = hidden["full"]
        return protocol.event(f"{kind}.added", seq, {kind: token_for(full, actor) if kind == "token" else full}, cmd_id)
    return protocol.event(name, seq, payload, cmd_id)


def _visible(mark: dict, actor: Actor, index: int) -> bool:
    """Видит ли игрок объект до (0) или после (1) команды. Слой ГМ прячет от
    всех игроков; туман - от всех, кроме владельца токена (свой персонаж в
    закрытой комнате не пропадает)."""
    return visible_state(actor, gm_layer=(mark.get("layer") or (False, False))[index],
                         owner_id=mark.get("owner"), obscured=(mark.get("fog") or (False, False))[index])


async def token_view(db: AsyncSession, token: Token | dict) -> dict:
    # Visibility transitions contain captured dicts, snapshots contain ORM rows.
    # Always use the same public representation, including the sheet portrait.
    # Transient __char_owner_id is added here and ALWAYS stripped by token_for.
    data = dict(token) if isinstance(token, dict) else token.to_dict()
    data["portrait_url"] = None
    char_owner_id = None
    if data.get("character_id"):
        character = await db.get(Character, data["character_id"])
        if character:
            data["portrait_url"] = _mob_portrait(character)
            char_owner_id = character.owner_id
    data[_CHAR_OWNER] = char_owner_id
    return data


async def prepare_token_views(db: AsyncSession, payload: dict, scene_id: str | None = None) -> None:
    """Enrich internal token captures before recipient visibility filtering.

    No hidden data is sent here: event_for still decides which objects, IDs
    or noops each actor receives. Walls and visibility marks are unchanged.
    """
    if config.EXPERIMENTAL_VISIBILITY and isinstance(payload.get("combat"), dict):
        ids = [entry.get("token_id") for entry in payload["combat"]["entries"]]
        scene = await db.get(Scene, scene_id) if scene_id else None
        tokens = (await db.scalars(select(Token).where(Token.scene_id == scene_id, Token.id.in_(ids)))).all() if scene else []
        regions = json.loads(scene.fog_json or '[]') if scene else []
        # Transient projection metadata, added after commit, removed by combat_for.
        # Never persisted and never included in a wire DTO, even for the GM.
        payload["combat"] = {**payload["combat"], "__visibility": {t.id: token_visibility_mark(t, regions) for t in tokens}}
    if isinstance(payload.get("token"), dict):
        payload["token"] = await token_view(db, payload["token"])
    hidden = payload.get(HIDDEN)
    if not hidden:
        return
    marks = hidden["changes"] if hidden["kind"] == "fog" else [hidden]
    for mark in marks:
        if mark["kind"] == "token":
            mark["full"] = await token_view(db, mark["full"])


async def scene_snapshot(db: AsyncSession, scene_id: str, actor: Actor) -> dict | None:
    from .persisted_lighting import required
    if await required(db,scene_id):
        # Separate owned transaction: don't inherit caller ORM cache/transaction.
        for _ in range(2):
            async with projection_session() as snapshot_db:
                with anyio.CancelScope(shield=True):
                    await read_snapshot(snapshot_db)
                    subject = await recipient(snapshot_db, actor.session, scene_id=scene_id)
                    if subject is None or (subject[0].id, subject[0].is_gm) != (actor.id, actor.is_gm):
                        return None
                    frame = await capture_scene(snapshot_db, scene_id, actor.id)
                data = await _scene_snapshot(snapshot_db, scene_id, actor)
            if frame is None or data is None:
                return None
            if actor.is_gm:
                if frame.lighting_json is not None:
                    visibility=await calculate_bounded(frame,actor)
                    data['visuals']=visibility.visuals or {'settings':{'ambient':'none','sources':[]},'observer_id':None,'observers':[]}
                    data['lighting']={'names':{t['id']:t['name'] for t in data['tokens']},'settings':json.loads(frame.lighting_json),'sources':list(frame.sources),'visions':{t.id:json.loads(t.vision_json) if t.vision_json else None for t in frame.tokens}}
                else:
                    data['lighting']={'settings':None,'sources':[],'visions':{}}
                    data['visuals'] = visual_lighting.projection(frame, actor)
                return Witnessed(data, frame.stamp)
            # No read transaction held over CPU; a late result is not a grant.
            visibility = await calculate_bounded(frame, actor)
            async with projection_session() as fresh:
                with anyio.CancelScope(shield=True):
                    await read_snapshot(fresh)
                    subject = await recipient(fresh, actor.session, scene_id=scene_id)
                    current = await capture_scene(fresh, scene_id, actor.id)
            if subject is None or (subject[0].id, subject[0].is_gm) != (actor.id, actor.is_gm):
                return None
            if current is None or current.stamp != frame.stamp:
                continue
            data['tokens'] = [token for token in data['tokens'] if token['id'] in visibility.ids]
            data['walls'] = [wall for wall in data['walls'] if wall['kind'] in ('wall', 'door', 'window')]
            # Missing protected geometry is not permission to draw through it.
            data['visuals'] = visual_lighting.projection(frame, actor, observer_available=(
                visibility.status == 'complete' and len(data['walls']) == len(frame.walls)))
            if frame.lighting_json is not None:
                safe_geometry=len(data['walls'])==len(frame.walls)
                data['visuals']=visibility.visuals if safe_geometry and visibility.visuals else {'settings':{'ambient':'none','sources':[]},'observer_id':None,'observers':[]}
            if data['combat'] is not None:
                combat = data['combat']
                entries = [e for e in combat['entries'] if e.get('token_id') in visibility.ids]
                data['combat'] = {**combat, 'entries': entries, 'current': combat.get('current')
                    if any(e['id'] == combat.get('current') for e in entries) else None}
            return Witnessed(data, frame.stamp)
        return None
    data=await _scene_snapshot(db, scene_id, actor)
    if data is not None and actor.is_gm:
        data['lighting']={'settings':None,'sources':[],'visions':{}}
    return data


async def _scene_snapshot(db: AsyncSession, scene_id: str, actor: Actor) -> dict | None:
    if config.EXPERIMENTAL_VISIBILITY:
        with anyio.CancelScope(shield=True):
            return await _materialize_snapshot(db, scene_id, actor)
    return await _materialize_snapshot(db, scene_id, actor)


async def _materialize_snapshot(db: AsyncSession, scene_id: str, actor: Actor) -> dict | None:
    scene = (
        await db.execute(
            select(Scene)
            .where(Scene.id == scene_id)
            .options(selectinload(Scene.tokens), selectinload(Scene.walls))
        )
    ).scalar_one_or_none()
    if scene is None or scene.campaign_id != actor.campaign_id or not await scene_links_valid(db, scene):
        return None

    messages = (
        (
            await db.execute(
                select(Message)
                .where(Message.campaign_id == scene.campaign_id)
                .order_by(Message.created_at.desc())
                .limit(100)
            )
        )
        .scalars()
        .all()
    )

    fog_rects = json.loads(scene.fog_json) if scene.fog_json else []
    combat = json.loads(scene.combat_json) if scene.combat_json else None
    if config.EXPERIMENTAL_VISIBILITY and combat is not None:
        combat = {**combat, "__visibility": {t.id: token_visibility_mark(t, fog_rects) for t in scene.tokens}}
    return {
        "id": scene.id,
        "seq": scene.seq,
        "name": scene.name,
        "width": scene.width,
        "height": scene.height,
        "grid_size": scene.grid_size,
        "grid_type": scene.grid_type,
        "background_url": scene.background_url,
        "combat": combat_for(combat, actor),
        # Токены слоя ГМ и то, что под туманом, игроку не отдаём вовсе:
        # прятать на клиенте бесполезно, всё пришедшее видно в DevTools.
        "tokens": [
            token_for(await token_view(db, t), actor)
            for t in scene.tokens
            if token_visible(actor, t, fog_rects)
        ],
        "walls": [
            w.to_dict()
            for w in scene.walls
            if actor.is_gm or not fog.covers_segment(fog_rects, w.x1, w.y1, w.x2, w.y2)
        ],
        "fog": fog_rects,
        "messages": [message_for(m.to_dict(), actor) for m in reversed(messages)],
    }


def _image_ext(data: bytes) -> str | None:
    """Тип по сигнатуре, а не по имени файла или Content-Type - их шлёт клиент."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if data.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


@app.post("/api/uploads")
async def upload(request: Request, db: AsyncSession = Depends(get_session)) -> dict:
    # Загружать может любой вошедший: игрок - картинку своего токена, ГМ -
    # ещё и карты. Поставить файл картой может только ГМ (scene.update), а
    # картинкой токена - тот, кто может править токен (token.update).
    actor = await require_actor(request, db)
    limit = MAX_UPLOAD_BYTES if actor.is_gm else MAX_PLAYER_UPLOAD_BYTES
    # Тело запроса - сама картинка, без multipart: не нужна лишняя зависимость.
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > limit:
            raise HTTPException(413, f"файл больше {limit // (1024 * 1024)} МБ")

    # SVG не принимаем намеренно: внутри может быть скрипт.
    ext = _image_ext(bytes(data[:16]))
    if ext is None:
        raise HTTPException(415, "нужна картинка PNG, JPEG или WebP")

    # Имя - случайное: исходное имя файла никуда не попадает, обход
    # каталогов через него невозможен.
    name = f"{uuid.uuid4().hex}.{ext}"
    subject = await recipient(db, actor.session)
    if subject is None:
        raise HTTPException(401, "нужно войти")
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    publish_upload(UPLOAD_DIR, name, data)
    if subject:
        remember_upload(name, actor, subject[1])
    return {"url": f"/uploads/{name}"}


@app.get("/api/media/{name}/{variant}")
async def media_derivative(name: str, variant: str, request: Request, db: AsyncSession = Depends(get_session)):
    from starlette.concurrency import run_in_threadpool
    from sqlalchemy.exc import SQLAlchemyError
    from .media_access import allowed_upload, ACL_SECONDS
    from .upload_files import UPLOAD_NAME
    from .previews import VARIANTS
    actor = await require_actor(request, db)
    if not UPLOAD_NAME.fullmatch(name) or variant not in VARIANTS:
        raise HTTPException(404, "Not Found")
    try:
        async with asyncio.timeout(ACL_SECONDS):
            allowed = await allowed_upload(db, name, actor.session)
    except (TimeoutError, ValueError, TypeError, RecursionError, SQLAlchemyError):
        allowed = False
    if not allowed:
        raise HTTPException(404, "Not Found")
    path = await run_in_threadpool(preview_file, '/uploads/' + name, variant)
    if path is None:
        raise HTTPException(404, "Not Found")
    request.state.media_source = (name, None, '/uploads/' + name)
    return FileResponse(path, media_type="image/webp", headers={"Cache-Control": "private, no-store"})


@app.get("/api/scenes/{scene_id}/preview")
async def scene_preview(scene_id: str, request: Request, db: AsyncSession = Depends(get_session)):
    actor = await require_actor(request, db)
    if not actor.is_gm:
        raise HTTPException(403, "превью сцен доступны только ГМ")
    campaign = await get_campaign(db)
    scene = await db.get(Scene, scene_id)
    if scene is None or scene.campaign_id != campaign.id or not scene.background_url:
        raise HTTPException(404, "превью отсутствует")
    from starlette.concurrency import run_in_threadpool
    path = await run_in_threadpool(preview_file, scene.background_url)
    if path is None:
        raise HTTPException(404, "не удалось создать превью")
    request.state.media_source = (scene.background_url.rsplit('/', 1)[-1], scene.id, scene.background_url)
    return FileResponse(path, media_type="image/webp", headers={"Cache-Control": "private, no-store"})


@app.get("/api/health")
async def health() -> dict:
    return {"ok": True}


app.include_router(create_auth_router(
    hub=hub,
    publish_campaign=lambda db, campaign: publish_campaign(db, campaign),
    kick_user=lambda user_id: kick_user(user_id),
    kick=lambda match: kick(match),
))


async def clear_campaign_transient(campaign_id, scene_ids):
    from .scene_fog import _fog_history
    from .media_access import _pending
    # Select prefetched IDs before retirement. All preview readers have already
    # left the hub, so preview-end cannot suspend on network I/O here.
    await previews.clear_scene()
    previews.latest.clear()
    previews.last.clear()
    previews.closed.clear()
    for scene_id in scene_ids:
        _fog_history.pop(scene_id, None)
        visual_lighting.forget(scene_id)
    for name, grant in list(_pending.items()):
        if grant[2] == campaign_id:
            _pending.pop(name, None)
    clear_expired_grant_tracking(campaign_id)
    from .handlers import clear_ping_state
    clear_ping_state(campaign_id)


app.include_router(create_campaign_router(
    clear_transient=clear_campaign_transient,
    disconnect=lambda before_close: kick(lambda actor: True, before_close=before_close),
))


@app.get("/api/campaign")
async def get_campaign_view(request: Request, response: Response, db: AsyncSession = Depends(get_session)) -> dict:
    response.headers["Cache-Control"] = "no-store"
    actor = await require_actor(request, db)
    data = await campaign_view(db, await get_campaign(db), actor)
    request.state.permissions_stamp = getattr(data, "access_stamp", None)
    return dict(data, campaign_id=actor.campaign_id, generation=actor.generation)


@app.get('/api/bestiary')
async def get_bestiary(request: Request, response: Response, db: AsyncSession = Depends(get_session)) -> dict:
    from .bestiary.catalog import load_catalog
    actor = await require_actor(request, db)
    if not actor.is_gm:
        raise HTTPException(status_code=403, detail='каталог доступен ГМ')
    response.headers['Cache-Control'] = 'private, no-store'
    return load_catalog().model_dump(mode='json')


@app.get("/api/characters")
async def list_characters(
    request: Request,
    response: Response,
    q: str | None = None,
    db: AsyncSession = Depends(get_session),
) -> list[dict]:
    # Фильтрация через AccessPolicy до формирования DTO и поиска.
    actor = await require_actor(request, db)
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Vary"] = "Cookie"
    campaign = await get_campaign(db)
    ctx = CampaignContext(actor, campaign.id, actor.generation, campaign.active_scene_id)
    rows = (
        await db.execute(
            select(Character).where(Character.campaign_id == campaign.id).order_by(Character.created_at)
        )
    ).scalars().all()
    readable = await filter_readable_characters(db, ctx, rows)
    result = [project_character_for(c, access) for c, access in readable]
    if q is not None and q.strip():
        result = [dto for dto in result if character_matches_query(dto, q)]
    request.state.character_projections = result
    return result


@app.get("/api/characters/{character_id}")
async def get_character(
    character_id: str,
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_session),
) -> dict:
    actor = await require_actor(request, db)
    headers = {"Cache-Control": "private, no-store", "Vary": "Cookie"}
    response.headers.update(headers)
    campaign = await get_campaign(db)
    ctx = CampaignContext(actor, campaign.id, actor.generation, campaign.active_scene_id)
    character = await db.get(Character, character_id)
    if character is None or character.campaign_id != campaign.id:
        raise HTTPException(404, "персонаж не найден", headers=headers)
    access = await resolve_character_access(db, ctx, character)
    if access is None:
        raise HTTPException(404, "персонаж не найден", headers=headers)
    dto = project_character_for(character, access)
    request.state.character_projections = [dto]
    return dto


@app.get("/api/scenes")
async def list_scenes(request: Request, db: AsyncSession = Depends(get_session)) -> list[dict]:
    # Игроку - только активная сцена: названия заготовок ГМ ему знать незачем.
    campaign = await get_campaign(db)
    actor = await require_actor(request, db)
    scenes = (
        await db.execute(
            select(Scene).where(Scene.campaign_id == campaign.id).order_by(Scene.created_at)
        )
    ).scalars()
    return [{"id": s.id, "name": s.name} for s in scenes if can_see(actor, campaign, s.id)]


class UvttConfirmRequest(BaseModel):
    preview_id: str
    name: str | None = None
    folder_id: str | None = None


@app.post("/api/scenes/uvtt/preview")
async def uvtt_preview(request: Request, db: AsyncSession = Depends(get_session)) -> dict:
    actor = await require_actor(request, db)
    if not actor.is_gm:
        raise HTTPException(403, "импорт UVTT доступен только ГМ")
    data = bytearray()
    async for chunk in request.stream():
        data += chunk
        if len(data) > uvtt.MAX_FILE_BYTES:
            raise HTTPException(413, f"UVTT-файл больше {uvtt.MAX_FILE_BYTES // (1024 * 1024)} МБ")
    return await uvtt_import.create_uvtt_preview(
        raw_bytes=bytes(data),
        actor=actor,
        campaign_id=actor.campaign_id,
        upload_dir=UPLOAD_DIR,
    )


@app.get("/api/scenes/uvtt/preview/{preview_id}/image")
async def uvtt_preview_image(preview_id: str, request: Request, db: AsyncSession = Depends(get_session)):
    actor = await require_actor(request, db)
    path = await uvtt_import.get_preview_image_path(
        upload_dir=UPLOAD_DIR,
        preview_id=preview_id,
        actor=actor,
        campaign_id=actor.campaign_id,
    )
    return FileResponse(path, media_type="image/webp", headers={"Cache-Control": "private, no-store", "Vary": "Cookie"})


@app.post("/api/scenes/uvtt/confirm")
async def uvtt_confirm(body: UvttConfirmRequest, request: Request, db: AsyncSession = Depends(get_session)) -> dict:
    actor = await require_actor(request, db)
    if not actor.is_gm:
        raise HTTPException(403, "импорт UVTT доступен только ГМ")
    campaign = await get_campaign(db)
    result = await uvtt_import.confirm_uvtt_import(
        db,
        actor,
        campaign,
        preview_id=body.preview_id,
        name=body.name,
        folder_id=body.folder_id,
        upload_dir=UPLOAD_DIR,
    )
    needs_publish = result.pop("needs_campaign_publish", True)
    if needs_publish:
        await publish_campaign(db, campaign)
        await uvtt_import.mark_campaign_published(upload_dir=UPLOAD_DIR, preview_id=body.preview_id)
    return result


@app.delete("/api/scenes/uvtt/preview/{preview_id}")
async def uvtt_preview_delete(preview_id: str, request: Request, db: AsyncSession = Depends(get_session)) -> dict:
    actor = await require_actor(request, db)
    await uvtt_import.delete_uvtt_preview(
        upload_dir=UPLOAD_DIR,
        preview_id=preview_id,
        actor=actor,
        campaign_id=actor.campaign_id,
    )
    return {"ok": True}


@app.get("/api/scenes/{scene_id}")
async def get_scene(scene_id: str, request: Request, response: Response, db: AsyncSession = Depends(get_session)):
    # Через этот адрес клиент перезапрашивает снапшот. Без проверки игрок
    # вытащил бы им скрытую сцену целиком.
    if config.EXPERIMENTAL_VISIBILITY:
        response.headers["Cache-Control"] = "private, no-store"
        response.headers["Vary"] = "Cookie"
    actor = await require_actor(request, db)
    missing = HTTPException(404, "scene not found", headers={"Cache-Control": "private, no-store", "Vary": "Cookie"})
    if not await context_current(db, actor, scene_id=scene_id):
        raise missing
    if config.EXPERIMENTAL_VISIBILITY:
        async with scene_lock(scene_id):
            data = await scene_snapshot(db, scene_id, actor)
    else:
        data = await scene_snapshot(db, scene_id, actor)
    if data is None:
        raise missing
    return data


def origin_allowed(websocket: WebSocket) -> bool:
    """Websocket открыт со своей страницы, а не с чужого сайта.

    Браузер шлёт cookie сессии на websocket с любой страницы, поэтому без
    этой проверки чужой сайт мог бы открыть сокет от имени игрока
    (SameSite=Lax от этого тоже защищает, это второй слой).

    Пускаем адреса из FRONTEND_URL и страницу с того же адреса, куда идёт
    сокет (Origin совпадает с Host): иначе отвалились бы 127.0.0.1 и
    адрес в локальной сети, по которому заходят игроки. Без Origin - не
    браузер (smoke_test, скрипты); подделать запрос от имени игрока может
    только браузер на чужом сайте, а он Origin шлёт всегда.
    """
    origin = websocket.headers.get("origin")
    if origin is None:
        return True
    origin = origin.rstrip("/")
    host = websocket.headers.get("host", "")
    if origin in FRONTEND_URLS or origin in (f"http://{host}", f"https://{host}"):
        return True
    # Porthole: игрок открывает http://127.0.0.1:<свой порт>, мастер слушает
    # 127.0.0.1:8000. Порты могут не совпасть, если что-то по дороге перепишет
    # Host, - loopback-страница к loopback-серверу пускается с любым портом.
    # Прав это не даёт: кто подключился, решает только сессия.
    return _loopback_host(urlsplit(origin).hostname) and _loopback_host(host.rsplit(":", 1)[0].strip("[]"))


def _loopback_host(name: str | None) -> bool:
    if not name:
        return False
    if name == "localhost":
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


@app.websocket("/ws/scene/{scene_id}")
async def scene_socket(websocket: WebSocket, scene_id: str):
    if not origin_allowed(websocket):
        await hub.close(websocket, code=4403)
        return
    await websocket.accept()
    actor = None
    joined = False
    try:
        # Capture under admission, deliver outside it. Initializing transports
        # queue provisional events behind snapshot/campaign, without presence
        # or inbound membership. Thus chat (outside scene.seq) cannot be lost.
        async with asyncio.timeout(30):
            while True:
                async with operation():
                    async with projection_session() as db:
                        with anyio.CancelScope(shield=True):
                            actor = await session_actor(db, websocket.cookies)
                            pair = await active_pair(db)
                        expected = (websocket.query_params.get("campaign_id"), websocket.query_params.get("generation"))
                        if actor is None:
                            await hub.send(websocket, {"type": "auth_required"})
                            await hub.close(websocket, code=4401)
                            return
                        if expected != (pair[0], str(pair[1])):
                            await hub.send(websocket, {"type": "auth_required"})
                            await hub.close(websocket, code=4409)
                            return
                    async with scene_lock(scene_id):
                        async with projection_session() as db:
                            with anyio.CancelScope(shield=True):
                                await read_snapshot(db)
                                campaign = await get_campaign(db)
                                view = await campaign_view(db, campaign, actor)
                            snapshot = await capture_initial(db, scene_id, actor) if can_see(actor, campaign, scene_id) else None
                        delivery = hub._deliveries.get(websocket)
                        if delivery is None:
                            delivery = hub.prepare(scene_id, websocket, actor)
                if snapshot is None:
                    if await send_initial(websocket, scene_id, actor, view, scene_bound=False, transport=delivery):
                        await hub.close(websocket, code=4000)
                    return
                if not await send_initial(websocket, scene_id, actor, snapshot, transport=delivery):
                    return
                if not await send_initial(websocket, scene_id, actor, view, transport=delivery):
                    return
                async with operation():
                    async with scene_lock(scene_id):
                        if delivery.retired:
                            return
                        if not await recipient_current(scene_id, actor, {}, require_scene=True):
                            await hub.send(websocket, {"type": "auth_required"})
                            await hub.close(websocket, code=4401)
                            return
                        await hub.join(scene_id, websocket, actor)
                        joined = True
                    await hub.broadcast_all(protocol.presence(hub.users()))
                break
        while True:
            try:
                async with asyncio.timeout(15):
                    raw = await websocket.receive_text()
            except asyncio.TimeoutError:
                if not await hub.send(websocket, {"type": "heartbeat"}):
                    return
                continue
            await handle_raw(websocket, scene_id, actor, raw)
    except (HTTPException, TimeoutError):
        await hub.close(websocket, code=4413)
    except (WebSocketDisconnect, WebSocketDisconnected):
        pass
    except CommandError:
        # Permission projection recapture may race session retirement outside
        # admission (e.g. expiry). Use the existing auth/resync refusal path.
        access = await initial_access(scene_id, actor) if actor is not None else 'auth'
        if access in {'auth', 'context'}:
            await hub.send(websocket, {"type": "auth_required"})
        await hub.close(websocket, code={'auth': 4401, 'context': 4409}.get(access, 1013))
    except Exception:
        log.exception('не удалось обслужить игровой WebSocket')
        await hub.close(websocket, code=1011)
    finally:
        delivery = hub._deliveries.get(websocket)
        notice = delivery is not None and delivery.notice
        close_code = delivery.close_code if delivery is not None and delivery.close_code is not None else 1000
        hub.leave(scene_id, websocket)
        with anyio.CancelScope(shield=True):
            await hub.finish(websocket)
            # Reaping an initializing writer can supersede its terminal send/
            # close. The owning handler must finish that bounded protocol too.
            if websocket.client_state != WebSocketState.DISCONNECTED:
                if notice:
                    await hub._raw_send(websocket, {'type': 'auth_required'})
                await hub._raw_close(websocket, code=close_code)
        if joined:
            try:
                with anyio.CancelScope(shield=True):
                    async with nested():
                        await previews.drop_socket(websocket)
                        await hub.broadcast_all(protocol.presence(hub.users()))
            except HTTPException:
                pass


async def publish_scene_event(scene_id, name, seq, payload, hidden, cmd_id):
    from .campaign_lifecycle import publishing
    publishing()
    from .persisted_lighting import required
    async with projection_session() as check_db:
        protected = await required(check_db,scene_id) or bool(payload.get('lighting_changed'))
    if not protected:
        await hub.broadcast_each(scene_id, lambda actor: event_for(actor, name, seq, payload, hidden, cmd_id))
        return
    for sid, ws, actor in hub.transports():
        if sid != scene_id:
            continue
        if actor.is_gm:
            await hub.send(ws, event_for(actor, name, seq, payload, hidden, cmd_id))
            async with projection_session() as gm_db:
                current_scene=await gm_db.get(Scene,scene_id)
                if current_scene is not None and (current_scene.lighting_json is not None or payload.get('lighting_changed')):
                    snap=await scene_snapshot(gm_db,scene_id,actor)
                    if snap is not None:await hub.send(ws,protocol.snapshot(seq,snap,{'id':actor.id,'name':actor.name,'is_gm':True}))
            continue
        try:
            async with projection_session() as db:
                await read_snapshot(db)
                snap = await scene_snapshot(db, scene_id, actor)
                if snap is not None and not getattr(snap,'los_stamp',None):
                    frame=await capture_scene(db,scene_id,actor.id)
                    snap=Witnessed(snap,frame.stamp) if frame else None
        except Exception:
            log.exception('не удалось подготовить LOS-проекцию')
            snap = None
        if snap is None:
            # No trusted projection: close, never leave a stale positive view.
            await hub.send(ws, {'type': 'auth_required'})
            hub.leave(scene_id, ws)
            await hub.close(ws, code=4401)
            continue
        visible = frozenset(t['id'] for t in snap['tokens'])
        previous = hub.projected_tokens(ws)
        message = event_for(actor, name, seq, payload, hidden, cmd_id)
        if payload.get('lighting_changed'):
            message=protocol.event('noop',seq,{},None)
        target = payload.get('id') or payload.get('token', {}).get('id')
        if name.startswith('token.'):
            if target not in visible:
                message = protocol.event('token.removed', seq, {'id': target}, cmd_id) if target in previous else protocol.event('noop', seq, {}, None)
            elif target not in previous:
                token = next(t for t in snap['tokens'] if t['id'] == target)
                message = protocol.event('token.added', seq, {'token': token}, cmd_id)
            elif name in ('token.added', 'token.updated'):
                token = next(t for t in snap['tokens'] if t['id'] == target)
                message = protocol.event(name, seq, {'token': token}, cmd_id)
        elif name == 'combat.updated':
            message = protocol.event(name, seq, {'combat': snap['combat']}, cmd_id)
        elif name == 'fog.updated':
            data = dict(message['payload'])
            data['add_tokens'] = [t for t in data.get('add_tokens', []) if t['id'] in visible]
            data['remove_tokens'] = [tid for tid in data.get('remove_tokens', []) if tid in previous]
            message = protocol.event(name, seq, data, cmd_id)
        if not await hub.send(ws, Witnessed(message, snap.los_stamp)):
            continue
        if visible != previous or snap.get('visuals') != hub.projected_visuals(ws):
            # Existing authoritative resync envelope, same committed seq. The
            # ack event precedes it; no fabricated event/seq or fog semantics.
            you = {'id': actor.id, 'name': actor.name, 'is_gm': False}
            await hub.send(ws, protocol.snapshot(seq, snap, you))


async def publish_character(name: str, payload: dict, refresh_tokens: bool = True) -> None:
    """Лист - только авторизованным получателям в их проекции. Остальным - 0 байт."""
    from .campaign_lifecycle import publishing
    publishing()
    if name == "character.deleted":
        owner_id = payload.get("owner_id")
        audience_ids = set(payload.pop("__audience", []))
        if owner_id:
            audience_ids.add(owner_id)
        msg = {"type": "character_deleted", "id": payload["id"]}
        for _, ws, actor in hub.transports():
            if actor.is_gm or actor.id in audience_ids:
                await hub.send(ws, msg)
    else:
        char_id = payload["character"]["id"]
        async with projection_session() as db:
            char = await db.get(Character, char_id)
            audience = await character_audience_map(db, char.campaign_id, char) if char is not None else {}
        if char is not None and audience:
            for _, ws, actor in hub.transports():
                access = audience.get(actor.id)
                if access is None:
                    continue
                dto = project_character_for(char, access)
                msg = Witnessed({"type": "character", "character": dto}, None, access_stamp=access.stamp(char))
                await hub.send(ws, msg)

    if refresh_tokens and name != "character.created":
        await hub.broadcast_all({"type": "tokens_refresh"})


async def publish_access_change(char_id: str, before_audience: dict, after_audience: dict, *, security_downgrade: bool = False) -> None:
    """Targeted publication after ACL/grant change without leaking IDs to unauthorized peers."""
    from .campaign_lifecycle import publishing
    publishing()
    async with projection_session() as db:
        char = await db.get(Character, char_id)
    if char is None:
        return
    for _, ws, actor in hub.transports():
        before_access = before_audience.get(actor.id)
        after_access = after_audience.get(actor.id)
        if security_downgrade and before_access is not None and before_access.tier == "owner" and (after_access is None or after_access.tier != "owner"):
            # Even a fully drained queue can leave private instance/stage data
            # in this tab. The accepted 1013 path purges before reconnect.
            delivery = hub._deliveries.get(ws)
            if delivery is not None:
                delivery.fail(1013)
            continue
        if after_access is not None:
            if before_access is None or before_access.stamp(char) != after_access.stamp(char):
                dto = project_character_for(char, after_access)
                msg = Witnessed({"type": "character", "character": dto}, None, access_stamp=after_access.stamp(char))
                await hub.send(ws, msg)
        elif before_access is not None:
            await hub.send(ws, {"type": "character_revoked", "id": char_id})


async def publish_permissions() -> None:
    from .campaign_lifecycle import publishing
    publishing()
    for _, ws, actor in hub.transports():
        async with projection_session() as db:
            from .campaign_context import resolve
            ctx = await resolve(db, actor.session)
            if ctx is None:
                continue
            view = await permissions_view(db, ctx)
            data = {"type": "permissions.updated", **view}
            msg = Witnessed(data, None, access_stamp=permission_view_stamp(ctx, view))
        await hub.send(ws, msg)


async def notify_expired_temp_grants(*, character_id: str | None = None) -> None:
    """Proactively notify connected clients of expired object_temp grants without sliding-window misses."""
    from .access_policy import expired_temp_batch
    try:
        async with nested():
            for _, ws, actor in hub.transports():
                delivery = hub._deliveries.get(ws)
                if delivery is None or delivery.retired:
                    continue
                async with projection_session() as db:
                    lost, cursor = await expired_temp_batch(db, actor.campaign_id, actor.id, delivery.expiry_cursor, character_id=character_id)
                # No per-connection proof that a DTO reached this tab. Never send its ID.
                # The existing fail-closed writer discards queued protected data and
                # requests authorized reload. New transports start at the current time.
                if lost:
                    delivery.fail()
                else:
                    delivery.expiry_cursor = cursor
                    if character_id is None and delivery.permissions_stamp is not None:
                        from .campaign_context import resolve
                        async with projection_session() as db:
                            ctx = await resolve(db, actor.session)
                            if ctx is None:
                                continue
                            view = await permissions_view(db, ctx)
                            stamp = permission_view_stamp(ctx, view)
                        if stamp != delivery.permissions_stamp:
                            # Compare current effective state, not a time window.
                            # enqueue records one witness; repeated ticks coalesce.
                            await hub.send(ws, Witnessed({"type": "permissions.updated", **view}, None, access_stamp=stamp))
    except BaseException:
        hub.abort_publication()
        raise


async def kick_user(user_id: str) -> None:
    """Закрыть все сокеты пользователя: его сессии больше не действуют."""
    await kick(lambda actor: actor.id == user_id)


async def kick(match, *, before_close=None) -> None:
    """Закрыть сокеты, чья сессия больше не действует, и отправить на вход."""
    peers = [(scene_id, ws) for scene_id, ws, actor in hub.transports() if match(actor)]
    # Remove every old recipient before any network wait can exhaust the budget.
    for scene_id, ws in peers:
        hub.leave(scene_id, ws)
    await hub.delivery_barrier()
    if before_close is not None:
        await before_close()
    for _, ws in peers:
        await hub.send(ws, {"type": "auth_required"})
        await hub.close(ws, code=4401)


# Application wiring supplies projections without a command → main import.
handle_raw, handle_campaign = create_command_dispatcher(
    hub=hub,
    previews=previews,
    can_see=can_see,
    recipient_current=lambda scene_id, actor, message: recipient_current(scene_id, actor, message),
    scene_snapshot=lambda db, scene_id, actor: scene_snapshot(db, scene_id, actor),
    prepare_token_views=prepare_token_views,
    publish_scene_event=publish_scene_event,
    publish_campaign=publish_campaign,
    publish_character=publish_character,
    publish_access_change=publish_access_change,
    publish_permissions=publish_permissions,
    before_access_removal=lambda char_id: notify_expired_temp_grants(character_id=char_id),
    message_for=message_for,
)


# Монтируется последним, чтобы не перекрыть маршруты выше.
app.mount("/uploads", RecipientUploads(directory=UPLOAD_DIR, check_dir=False), name="uploads")


# Собранный фронт - на том же порту, что и API. Тоже в самом конце: путь
# "/{path}" ловит всё, что не поймали маршруты выше.
if (WEB_DIST / "index.html").is_file():
    _dist = WEB_DIST.resolve()
    # Имена в assets с хешем содержимого - их можно кешировать.
    app.mount("/assets", StaticFiles(directory=_dist / "assets"), name="assets")

    @app.get("/{path:path}", include_in_schema=False)
    async def web_app(path: str):
        # Неизвестный /api/... - честный 404, а не страница приложения.
        if path.startswith(("api/", "ws/", "uploads/")):
            raise HTTPException(404)
        file = (_dist / path).resolve()
        # resolve + is_relative_to: "../" не выводит за пределы dist.
        if path and file.is_file() and file.is_relative_to(_dist):
            return FileResponse(file)
        # Всё остальное - само приложение (?gm=, ?invite= и т.п. разбирает
        # оно). no-cache: после пересборки браузер возьмёт новый index.html.
        return FileResponse(_dist / "index.html", headers={"Cache-Control": "no-cache"})
