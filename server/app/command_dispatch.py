"""Command orchestration: authorization, locks, transaction, then publication."""

from __future__ import annotations

import logging

import anyio
from fastapi import WebSocket, WebSocketDisconnect
from pydantic import ValidationError

from . import config, protocol, visual_lighting
from .campaign_lookup import get_campaign
from .campaign_context import current, scene_links_valid, CampaignContext
from .access_policy import gameplay_permissions
from .command_support import _require_gm
from .campaign_lifecycle import nested, operation, commit, scene_lock, publishing
from .db import SessionLocal
from .ci01_diagnostic import trace
import re
from .handlers import CAMPAIGN_HANDLERS, EPHEMERAL, HANDLERS, HIDDEN, CommandError
from .hub import Hub
from .media_access import attachment_allowed, attachment_leases
from .models import Scene
from .recipient_projection import command_target_visible, projection_session
from .roles import Actor

log = logging.getLogger("laterna")


def create_command_dispatcher(
    *, hub: Hub, previews, can_see, recipient_current, scene_snapshot, prepare_token_views,
    publish_scene_event, publish_campaign, publish_character, publish_access_change, publish_permissions, before_access_removal, message_for,
):
    """Bind application projections and transport effects at composition time."""
    async def _handle_raw(websocket: WebSocket, scene_id: str, actor: Actor, raw: str) -> None:
        if not await recipient_current(scene_id, actor, {}):
            await hub.close(websocket, code=4401)
            raise WebSocketDisconnect(code=4401)
        try:
            command = protocol.Command.model_validate_json(raw)
        except ValidationError:
            await hub.send(websocket, protocol.error("битая команда"))
            return

        trace("command_receipt", command=command.name if command.name in set(HANDLERS)|set(CAMPAIGN_HANDLERS)|set(EPHEMERAL) else "other",
              cmd_id=command.id if isinstance(command.id,str) and re.fullmatch(r"[a-fA-F0-9-]{36}",command.id) else "withheld")
        if command.name == "scene.visuals":
            if not config.EXPERIMENTAL_VISIBILITY or not actor.is_gm:
                await hub.send(websocket, protocol.error("свет доступен только ГМ в экспериментальном режиме", command.id))
                return
            async with scene_lock(scene_id):
                if not await recipient_current(scene_id, actor, {}):
                    await hub.close(websocket, code=4401)
                    raise WebSocketDisconnect(code=4401)
                async with projection_session() as db:
                    scene = await db.get(Scene, scene_id)
                    if scene is None:
                        return
                    try:
                        if 'settings' not in command.payload:
                            raise CommandError('укажи настройки света или явный null')
                        await hub.delivery_barrier()
                        visual_lighting.configure(scene, command.payload.get('settings'))
                    except CommandError as exc:
                        await hub.send(websocket, protocol.error(str(exc), command.id))
                        return
                await hub.send(websocket, protocol.reply('scene.visuals', {}, command.id))
                for sid, peer, viewer in hub.transports():
                    if sid != scene_id:
                        continue
                    async with projection_session() as db:
                        snap = await scene_snapshot(db, scene_id, viewer)
                    if snap is not None:
                        await hub.send(peer, protocol.snapshot(snap['seq'], snap, {
                            'id': viewer.id, 'name': viewer.name, 'is_gm': viewer.is_gm}))
            return

        if command.name in ("token.preview", "token.preview.end"):
            if not any(sid == scene_id and ws is websocket for sid, ws, _ in hub.connections()):
                return
            if command.name == "token.preview" and not previews.allowed(websocket):
                return
            async with scene_lock(scene_id):
                if not await recipient_current(scene_id, actor, {}):
                    await hub.close(websocket, code=4401)
                    raise WebSocketDisconnect(code=4401)
                async with SessionLocal() as db:
                    scene = await db.get(Scene, scene_id)
                    campaign = await get_campaign(db)
                    if scene is None or not can_see(actor, campaign, scene_id):
                        return
                    try:
                        await previews.handle(db, scene, actor, websocket, command.payload, command.name.endswith(".end"))
                    except CommandError as exc:
                        await hub.send(websocket, protocol.error(str(exc), command.id))
            return

        if command.name in CAMPAIGN_HANDLERS:
            await handle_campaign(websocket, actor, command)
            return

        if command.name in EPHEMERAL:
            # Пинг и подобное: проверить и разослать, состояние сцены не трогаем.
            async with SessionLocal() as db:
                scene = await db.get(Scene, scene_id)
                if scene is None:
                    return
                try:
                    effective, _, _ = await gameplay_permissions(db, CampaignContext(actor, actor.campaign_id, actor.generation, scene_id))
                    if not effective["map.ping"]:
                        raise CommandError("пинг запрещён ГМ")
                except CommandError as exc:
                    await hub.send(websocket, protocol.error(str(exc), command.id))
                    return
            try:
                message = EPHEMERAL[command.name](scene, actor, command.payload)
            except CommandError as exc:
                await hub.send(websocket, protocol.error(str(exc), command.id))
                return
            if message is not None:
                await hub.broadcast(scene_id, message)
            return

        handler = HANDLERS.get(command.name)
        if handler is None:
            await hub.send(websocket, protocol.error(f"неизвестная команда {command.name}", command.id))
            return

        # Все команды одной сцены применяются строго по очереди.
        async with scene_lock(scene_id):
            # The LOS workload can delay admission: the pre-lock check is no lease.
            if not await recipient_current(scene_id, actor, {}):
                await hub.close(websocket, code=4401)
                raise WebSocketDisconnect(code=4401)
            async with SessionLocal() as db:
                scene = await db.get(Scene, scene_id)
                if scene is None:
                    await hub.send(websocket, protocol.error("сцена не найдена", command.id))
                    return
                try:
                    if command.name.startswith("combat."):
                        _require_gm(actor, "инициативой управляет только ГМ")
                    if config.EXPERIMENTAL_VISIBILITY and not await command_target_visible(db, scene, actor, command.name, command.payload):
                        raise CommandError("объект недоступен")
                    if scene.campaign_id != actor.campaign_id or not await scene_links_valid(db, scene):
                        raise CommandError("сцена недоступна")
                    name, payload = await handler(db, scene, actor, command.payload)
                    if not await attachment_allowed(actor, name, payload):
                        raise CommandError("изображение недоступно")
                    if not await current(db, actor, scene_id=scene_id):
                        raise CommandError("сессия больше не действует")
                    scene.seq += 1
                    seq = scene.seq
                    if not await current(db, actor):
                        raise CommandError("сессия больше не действует")
                    publishing()
                    await commit(db, media_leases=attachment_leases(actor, name, payload))
                except CommandError as exc:
                    await db.rollback()
                    if command.name == "token.move":
                        await previews.clear_token(scene_id, command.payload.get("id"), websocket)
                    await hub.send(websocket, protocol.error(str(exc), command.id))
                    return
                except Exception:
                    # Ошибка в одной команде не должна рвать сокет: raise вывел бы
                    # из цикла приёма, и игрок потерял бы соединение. В лог - и дальше.
                    await db.rollback()
                    log.exception("команда %s упала", command.name)
                    await hub.send(websocket, protocol.error("внутренняя ошибка", command.id))
                    return

            async with SessionLocal() as db:
                if config.EXPERIMENTAL_VISIBILITY:
                    with anyio.CancelScope(shield=True):
                        await prepare_token_views(db, payload, scene_id)
                else:
                    await prepare_token_views(db, payload, scene_id)
            hidden = payload.pop(HIDDEN, None)
            if name in ("token.moved", "token.updated", "token.removed"):
                await previews.clear_token(scene_id, payload.get("id") or payload.get("token", {}).get("id"))
            elif name in ("fog.updated", "scene.updated") or (config.EXPERIMENTAL_VISIBILITY and name.startswith('wall.')):
                await previews.clear_scene(scene_id)
            trace("publication_enter", operation="publish_scene_event")
            await publish_scene_event(scene_id, name, seq, payload, hidden, command.id)
            trace("publication_exit", operation="publish_scene_event")
            if name == "scene.updated" and ("name" in command.payload or "background_url" in command.payload):
                async with SessionLocal() as db:
                    trace("publication_enter", operation="publish_campaign")
                    await publish_campaign(db, await get_campaign(db))
                    trace("publication_exit", operation="publish_campaign")

    async def handle_campaign(websocket: WebSocket, actor: Actor, command: protocol.Command) -> None:
        """Чат и список сцен: общие на кампанию, мимо seq сцены."""
        handler = CAMPAIGN_HANDLERS[command.name]
        async with nested():
            async with SessionLocal() as db:
                campaign = await get_campaign(db)
                try:
                    if not await current(db, actor):
                        raise CommandError("сессия больше не действует")
                    name, payload = await handler(db, campaign, actor, command.payload, **({"request_key": command.id} if command.name == "character.create" else {}))
                    if not await attachment_allowed(actor, name, payload):
                        raise CommandError("изображение недоступно")
                    if not await current(db, actor):
                        raise CommandError("сессия больше не действует")
                    # Handler validation has succeeded, but removed grants are
                    # still visible in a separate committed read. Drain expiry
                    # before evidence disappears; commit's existing delivery
                    # barrier then fences any in-flight protected payload.
                    if name == "character.deleted" or (name == "grant.revoked" and "__character_id" in payload):
                        char_id = payload["__character_id"] if name == "grant.revoked" else payload["id"]
                        await before_access_removal(char_id)
                    publishing()
                    await commit(db, media_leases=attachment_leases(actor, name, payload))
                except CommandError as exc:
                    await db.rollback()
                    await hub.send(websocket, protocol.error(str(exc), command.id))
                    return
                except Exception:
                    # Как и в командах сцены: в лог, сокет живёт дальше.
                    await db.rollback()
                    log.exception("команда %s упала", command.name)
                    await hub.send(websocket, protocol.error("внутренняя ошибка", command.id))
                    return

                if name == "chat.said":
                    message = payload["message"]
                    await hub.broadcast_all_each(lambda a: protocol.chat(message_for(message, a)))
                    return
                if name in ("acl.updated", "grant.created", "grant.revoked", "character.ownership_transferred", "permissions.updated"):
                    char_id = payload.pop("__character_id", None)
                    before_audience = payload.pop("__before", {})
                    after_audience = payload.pop("__after", {})
                    await hub.send(websocket, protocol.reply(name, payload, command.id))
                    if char_id:
                        trace("publication_enter", operation="publish_access_change")
                        await publish_access_change(char_id, before_audience, after_audience, **({"security_downgrade": True} if name == "character.ownership_transferred" else {}))
                        trace("publication_exit", operation="publish_access_change")
                    if name == "character.ownership_transferred":
                        trace("publication_enter", operation="publish_character")
                        await publish_character("character.saved", {"character": {"id": char_id}})
                        trace("publication_exit", operation="publish_character")
                    if name == "permissions.updated" or name.startswith("grant."):
                        trace("publication_enter", operation="publish_permissions")
                        await publish_permissions()
                        trace("publication_exit", operation="publish_permissions")
                    return
                if name.startswith("character."):
                    if name == "character.created":
                        from .access_policy import project_character_for, resolve_character_access
                        from .campaign_context import resolve as resolve_ctx
                        from .gameplay_visibility import Witnessed
                        from .models import Character
                        ctx = await resolve_ctx(db, actor.session)
                        char_row = await db.get(Character, payload["character"]["id"])
                        access = await resolve_character_access(db, ctx, char_row) if ctx and char_row else None
                        if char_row is not None and access is not None:
                            reply_payload = {**payload, "character": project_character_for(char_row, access)}
                            msg = Witnessed(protocol.reply(name, reply_payload, command.id), None, access_stamp=access.stamp(char_row))
                            await hub.send(websocket, msg)
                    set_fields = command.payload.get("set") if isinstance(command.payload.get("set"), dict) else {}
                    refresh_tokens = (
                        command.name != "character.update"
                        or "portrait" in set_fields
                        or "token_image" in set_fields
                    )
                    trace("publication_enter", operation="publish_character")
                    await publish_character(name, payload, refresh_tokens)
                    trace("publication_exit", operation="publish_character")
                    if command.name == "character.create" and command.payload.get("system") == "mob":
                        trace("publication_enter", operation="publish_permissions")
                        await publish_permissions()
                        trace("publication_exit", operation="publish_permissions")
                    return
                if name == "scene.deleted":
                    visual_lighting.forget(command.payload.get("id"))
                if name in ("scene.activated", "scene.deleted"):
                    await previews.clear_scene()
                await hub.send(websocket, protocol.reply(name, payload, command.id))
                trace("publication_enter", operation="publish_campaign")
                await publish_campaign(db, campaign)
                trace("publication_exit", operation="publish_campaign")

    async def handle_raw(websocket, scene_id, actor, raw):
        async with operation():
            async with SessionLocal() as db:
                allowed = hub.registered(scene_id, websocket, actor) and await current(db, actor, scene_id=scene_id)
            if not allowed:
                await hub.send(websocket, {"type": "auth_required"})
                await hub.close(websocket, code=4401)
                raise WebSocketDisconnect(code=4401)
            await _handle_raw(websocket, scene_id, actor, raw)

    return handle_raw, handle_campaign
