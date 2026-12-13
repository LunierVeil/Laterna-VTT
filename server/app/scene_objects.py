"""Application operations for scene tokens, walls and scene settings."""

from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from . import fog
from .config import MAX_SCENE_SIDE
from .geometry import path_blocked
from .models import Character, Scene, Token, Wall
from .recipient_projection import scene_token_visible
from .roles import Actor
from .token_state import (
    apply_damage,
    apply_heal,
    apply_resource,
    apply_rest,
    apply_slot,
    apply_temp_hp,
    dump_token_state,
    initial_token_state,
    load_token_state,
)
from .command_support import (
    CommandError,
    MOB,
    _as_num,
    _campaign_user,
    _clamp,
    _hp_value,
    _int,
    _linked_character,
    _mark_token,
    _mark_wall,
    _mob_data,
    _mob_instance_name,
    _mob_max_hp,
    _num,
    _require_gm,
    _require_owner,
    _require_token_state_access,
    _scene_fog,
    _upload_url,
    _wall_fogged,
)


async def token_add(db: AsyncSession, scene: Scene, actor: Actor, payload: dict):
    # Владельцем другого может поставить только ГМ: иначе игрок создавал
    # бы токены от чужого имени. Остальным - всегда они сами.
    owner_id = actor.id
    explicit_owner = actor.is_gm and "owner_id" in payload
    if explicit_owner:
        owner_id = await _campaign_user(db, scene.campaign_id, payload["owner_id"])
    character = await _linked_character(db, scene.campaign_id, actor, payload.get("character_id"))
    name = str(payload.get("name") or "Токен")[:200]
    image_url = _upload_url(payload.get("image_url"), "картинка токена")
    hp = None
    state_json = None
    if character is not None and character.system == MOB:
        # Экземпляр моба: свой номер, полные хиты, начальное состояние, портрет из листа.
        # Для player-owned mob наследуем владельца, если ГМ не указал owner_id явно.
        if not explicit_owner and character.owner_id is not None:
            owner_id = character.owner_id
        name = await _mob_instance_name(db, scene.id, character)
        hp = _mob_max_hp(character)
        state_json = dump_token_state(initial_token_state(_mob_data(character)))
    elif character is not None:
        owner_id = character.owner_id
        name = str(payload.get("name") or character.name)[:200]
    token = Token(
        scene_id=scene.id,
        name=name,
        x=_clamp(_num(payload, "x", 0), 0, scene.width),
        y=_clamp(_num(payload, "y", 0), 0, scene.height),
        size=_clamp(_as_num(payload.get("size") or 1, "size"), 0.25, 10),
        color=str(payload.get("color") or "#c75c5c")[:20],
        image_url=image_url,
        character_id=character.id if character else None,
        hp=hp,
        state_json=state_json,
        # Скрытый от игроков токен ставит только ГМ: иначе игрок прятал бы
        # свои токены от остальных.
        layer="gm" if payload.get("layer") == "gm" and actor.is_gm else "tokens",
        owner_id=owner_id,
    )
    db.add(token)
    await db.flush()
    hidden = token.layer == "gm"
    fogged = fog.contains_point(_scene_fog(scene), token.x, token.y)
    return "token.added", _mark_token({"token": token.to_dict()}, token, (hidden, hidden), (fogged, fogged))


async def token_move(db: AsyncSession, scene: Scene, actor: Actor, payload: dict):
    token_id = payload.get("id")
    token = await db.get(Token, token_id) if token_id else None
    if token is None or token.scene_id != scene.id:
        raise CommandError("токен не найден")
    # Своего персонажа двигает игрок, чужого - только ГМ.
    _require_owner(token, actor, "нельзя двигать чужой токен")

    nx = _clamp(_num(payload, "x"), 0, scene.width)
    ny = _clamp(_num(payload, "y"), 0, scene.height)

    walls = (await db.execute(select(Wall).where(Wall.scene_id == scene.id))).scalars().all()
    if path_blocked(token.x, token.y, nx, ny, walls):
        raise CommandError("стена на пути")

    fog_rects = _scene_fog(scene)
    fog_before = fog.contains_point(fog_rects, token.x, token.y)
    token.x, token.y = nx, ny
    await db.flush()
    hidden = token.layer == "gm"
    fog_after = fog.contains_point(fog_rects, token.x, token.y)
    return "token.moved", _mark_token(
        {"id": token.id, "x": token.x, "y": token.y}, token, (hidden, hidden), (fog_before, fog_after)
    )


async def token_update(db: AsyncSession, scene: Scene, actor: Actor, payload: dict):
    token = await db.get(Token, payload.get("id"))
    if token is None or token.scene_id != scene.id:
        raise CommandError("токен не найден")
    # Без этой проверки чужой игрок переписал бы владельца на себя и удалил токен.
    _require_owner(token, actor, "нельзя менять чужой токен")
    fog_rects = _scene_fog(scene)
    fog_before = fog.contains_point(fog_rects, token.x, token.y)
    # GM-only поля проверяем до любых мутаций в комбинированном payload (B1-G01).
    if "owner_id" in payload:
        # Отдать токен другому - решение мастера. Иначе игрок "подарил" бы
        # свой токен кому-то или сделал его общим (owner_id = null), и его
        # смог бы двигать и удалять любой.
        _require_gm(actor, "менять владельца может только ГМ")
    if "layer" in payload:
        # Показать токен игрокам или спрятать - решение мастера.
        _require_gm(actor, "скрывать и показывать токены может только ГМ")

    existing_linked = await db.get(Character, token.character_id) if token.character_id else None
    if "name" in payload:
        name = str(payload["name"] or "").strip()
        if not name:
            raise CommandError("пустое имя")
        token.name = name[:200]
    if "color" in payload:
        color = str(payload["color"])
        if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
            raise CommandError("цвет должен быть вида #rrggbb")
        token.color = color.lower()
    if "image_url" in payload:
        token.image_url = _upload_url(payload["image_url"], "картинка токена")
    if "owner_id" in payload:
        token.owner_id = await _campaign_user(db, scene.campaign_id, payload["owner_id"])
    if "character_id" in payload:
        character = await _linked_character(db, scene.campaign_id, actor, payload["character_id"])
        target_id = character.id if character else None
        changing_link = target_id != token.character_id
        if changing_link and not actor.is_gm:
            # B1-G01: отвязка/перепривязка моба не позволяет сбросить приватное
            # боевое состояние общего или чужого токена.
            if existing_linked is not None and existing_linked.system == MOB:
                await _require_token_state_access(db, scene, actor, token, existing_linked)
            elif token.hp is not None or token.state_json is not None:
                if (token.owner_id is None or token.owner_id != actor.id
                        or not await scene_token_visible(db, actor, token, fog_rects)):
                    raise CommandError("нельзя менять привязку токена с боевым состоянием")
            if character is not None and character.system == MOB:
                if (token.owner_id is None or token.owner_id != actor.id
                        or character.owner_id != actor.id
                        or not await scene_token_visible(db, actor, token, fog_rects)):
                    raise CommandError("нельзя привязать шаблон моба к этому токену")
        if changing_link:
            if character is None or character.system != MOB:
                token.hp = None  # хиты персонажа - в его листе
                token.state_json = None
            else:
                token.hp = _mob_max_hp(character)
                token.state_json = dump_token_state(initial_token_state(_mob_data(character)))
            token.character_id = target_id
    if "hp" in payload:
        linked = await db.get(Character, token.character_id) if token.character_id else None
        await _require_token_state_access(db, scene, actor, token, linked)
        token.hp = _hp_value(payload["hp"])
    if "size" in payload:
        size = _clamp(_num(payload, "size"), 0.25, 10)
        # Держим на месте левый верхний угол, а не центр: иначе токен 2x2
        # встанет центром в клетку и съедет с сетки на полклетки.
        shift = (size - token.size) * scene.grid_size / 2
        token.x = _clamp(token.x + shift, 0, scene.width)
        token.y = _clamp(token.y + shift, 0, scene.height)
        token.size = size
    was_hidden = token.layer == "gm"
    if "layer" in payload:
        token.layer = "gm" if payload["layer"] == "gm" else "tokens"
    await db.flush()
    fog_after = fog.contains_point(fog_rects, token.x, token.y)
    return "token.updated", _mark_token(
        {"token": token.to_dict()}, token, (was_hidden, token.layer == "gm"), (fog_before, fog_after)
    )


async def token_state(db: AsyncSession, scene: Scene, actor: Actor, payload: dict):
    """Атомарное изменение боевого состояния экземпляра моба/NPC.

    Операции: damage, heal, temp_hp, resource, slot, rest.
    """
    token_id = payload.get("id")
    token = await db.get(Token, token_id) if isinstance(token_id, str) and token_id else None
    if token is None or token.scene_id != scene.id:
        raise CommandError("токен не найден" if actor.is_gm else "объект недоступен")
    linked = await db.get(Character, token.character_id) if token.character_id else None
    linked = await _require_token_state_access(db, scene, actor, token, linked)
    op = payload.get("op")
    data = _mob_data(linked)
    state = load_token_state(token.state_json, data)
    if op == "damage":
        new_hp, new_state = apply_damage(token.hp, state, data, payload.get("amount"))
    elif op == "heal":
        new_hp, new_state = apply_heal(token.hp, state, data, payload.get("amount"))
    elif op == "temp_hp":
        new_hp, new_state = apply_temp_hp(
            token.hp, state, data, payload.get("amount"), mode=payload.get("mode", "grant"),
        )
    elif op == "resource":
        new_hp, new_state = apply_resource(
            token.hp, state, data, payload.get("resource_id"),
            delta=payload.get("delta"), value=payload.get("value"),
        )
    elif op == "slot":
        new_hp, new_state = apply_slot(
            token.hp, state, data, payload.get("level"),
            delta=payload.get("delta"), value=payload.get("value"),
        )
    elif op == "rest":
        new_hp, new_state = apply_rest(
            token.hp, state, data, payload.get("rest_kinds"),
            clear_temp_hp=payload.get("clear_temp_hp"),
        )
    else:
        raise CommandError("неизвестная операция состояния токена")
    token.hp = new_hp
    token.state_json = dump_token_state(new_state)
    await db.flush()
    hidden = token.layer == "gm"
    fogged = fog.contains_point(_scene_fog(scene), token.x, token.y)
    return "token.updated", _mark_token(
        {"token": token.to_dict()}, token, (hidden, hidden), (fogged, fogged)
    )


async def token_remove(db: AsyncSession, scene: Scene, actor: Actor, payload: dict):
    token = await db.get(Token, payload.get("id"))
    if token is None or token.scene_id != scene.id:
        raise CommandError("токен не найден")
    _require_owner(token, actor, "нельзя удалить чужой токен")
    if not actor.is_gm:
        existing_linked = await db.get(Character, token.character_id) if token.character_id else None
        if existing_linked is not None and existing_linked.system == MOB:
            await _require_token_state_access(db, scene, actor, token, existing_linked)
        elif token.hp is not None or token.state_json is not None:
            if (token.owner_id is None or token.owner_id != actor.id
                    or not await scene_token_visible(db, actor, token, _scene_fog(scene))):
                raise CommandError("нельзя удалить токен с боевым состоянием")
    hidden = token.layer == "gm"
    fogged = fog.contains_point(_scene_fog(scene), token.x, token.y)
    marked = _mark_token({"id": payload["id"]}, token, (hidden, hidden), (fogged, fogged))
    # Match the declared FK cascade even on legacy SQLite connections with
    # foreign_keys disabled; retirement is in the same mutation transaction.
    from sqlalchemy import delete
    from .models import LightSourceRecord
    await db.execute(delete(LightSourceRecord).where(LightSourceRecord.token_id == token.id))
    await db.delete(token)
    await db.flush()
    return "token.removed", marked

# W3 использует существующие независимые флаги. Secret/invisible остаются
# неподдерживаемыми: их раскрытие требует отдельного projection-контракта.

WALL_KINDS = {"wall", "door", "window"}

DOOR_STATES = {"closed", "open", "locked"}


def _wall_kind(value: object) -> str:
    kind = str(value or "wall")
    if kind not in WALL_KINDS:
        raise CommandError(f"такой стены пока нет: {kind[:20]}")
    return kind


def _door_state(value: object) -> str:
    state = str(value or "closed")
    if state not in DOOR_STATES:
        raise CommandError("дверь бывает closed, open или locked")
    return state


def _wall_flag(payload: dict, key: str, default: bool) -> bool:
    value = payload.get(key, default)
    if not isinstance(value, bool):
        raise CommandError(f"{key} должен быть boolean")
    return value


async def wall_door(db: AsyncSession, scene: Scene, actor: Actor, payload: dict):
    """Открыть, закрыть, запереть дверь.

    Открыть и закрыть может любой - в игре персонажи открывают двери сами.
    И с любого расстояния: пока нет видимости и освещения, серверу не по чему
    проверить, что персонаж рядом. Появится видимость - тогда и дистанция.
    Запереть и отпереть - только мастер: иначе игрок отпирал бы двери,
    которые мастер запер, просто кликом.
    """
    wall = await db.get(Wall, payload.get("id")) if payload.get("id") else None
    if wall is None or wall.scene_id != scene.id or wall.kind != "door":
        raise CommandError("двери не найдено")
    state = _door_state(payload.get("state"))
    if not actor.is_gm and (wall.door_state == "locked" or state == "locked"):
        raise CommandError("дверь заперта")
    wall.door_state = state
    await db.flush()
    fogged = _wall_fogged(_scene_fog(scene), wall)
    return "wall.updated", _mark_wall({"wall": wall.to_dict()}, wall, (fogged, fogged))


async def wall_add(db: AsyncSession, scene: Scene, actor: Actor, payload: dict):
    # Стены - разметка карты, её делает мастер. Игрок со стенами мог бы
    # запереть других или отгородиться от монстров.
    _require_gm(actor, "стены ставит только ГМ")
    kind = _wall_kind(payload.get("kind"))
    # В границы сцены, как токены: стена за краем карты никому не нужна,
    # а огромные координаты ломают геометрию движения.
    wall = Wall(
        scene_id=scene.id,
        x1=_clamp(_num(payload, "x1"), 0, scene.width),
        y1=_clamp(_num(payload, "y1"), 0, scene.height),
        x2=_clamp(_num(payload, "x2"), 0, scene.width),
        y2=_clamp(_num(payload, "y2"), 0, scene.height),
        kind=kind,
        door_state=_door_state(payload.get("door_state")),
        blocks_movement=_wall_flag(payload, "blocks_movement", True),
        blocks_sight=_wall_flag(payload, "blocks_sight", kind != "window"),
        blocks_sound=bool(payload.get("blocks_sound", False)),
        owner_id=actor.id,
    )
    if (wall.x1, wall.y1) == (wall.x2, wall.y2):
        raise CommandError("стена нулевой длины")
    db.add(wall)
    await db.flush()
    fogged = _wall_fogged(_scene_fog(scene), wall)
    return "wall.added", _mark_wall({"wall": wall.to_dict()}, wall, (fogged, fogged))


async def wall_update(db: AsyncSession, scene: Scene, actor: Actor, payload: dict):
    """ГМ меняет свойства/концы существующего препятствия без нового объекта."""
    _require_gm(actor, "стены меняет только ГМ")
    wall = await db.get(Wall, payload.get("id")) if isinstance(payload.get("id"), str) else None
    if wall is None or wall.scene_id != scene.id:
        raise CommandError("стена не найдена")
    kind = _wall_kind(payload.get("kind", wall.kind))
    state = _door_state(payload.get("door_state", wall.door_state))
    movement = _wall_flag(payload, "blocks_movement", wall.blocks_movement)
    sight = _wall_flag(payload, "blocks_sight", wall.blocks_sight)
    coords = {key: _clamp(_num(payload, key), 0, limit) if key in payload else getattr(wall, key)
              for key, limit in (("x1", scene.width), ("y1", scene.height),
                                 ("x2", scene.width), ("y2", scene.height))}
    if (coords["x1"], coords["y1"]) == (coords["x2"], coords["y2"]):
        raise CommandError("стена нулевой длины")
    regions = _scene_fog(scene)
    before = _wall_fogged(regions, wall)
    wall.kind, wall.door_state = kind, state
    wall.blocks_movement, wall.blocks_sight = movement, sight
    for key, value in coords.items():
        setattr(wall, key, value)
    await db.flush()
    return "wall.updated", _mark_wall({"wall": wall.to_dict()}, wall,
                                       (before, _wall_fogged(regions, wall)))


async def wall_remove(db: AsyncSession, scene: Scene, actor: Actor, payload: dict):
    wall = await db.get(Wall, payload.get("id"))
    if wall is None or wall.scene_id != scene.id:
        raise CommandError("стена не найдена")
    _require_owner(wall, actor, "нельзя удалить чужую стену")
    fogged = _wall_fogged(_scene_fog(scene), wall)
    marked = _mark_wall({"id": payload["id"]}, wall, (fogged, fogged))
    await db.delete(wall)
    await db.flush()
    return "wall.removed", marked


async def scene_update(db: AsyncSession, scene: Scene, actor: Actor, payload: dict):
    if not actor.is_gm:
        raise CommandError("сцену меняет только ГМ")
    if "grid_size" in payload:
        scene.grid_size = _int(payload, "grid_size", 10, 400)
    if "name" in payload:
        scene.name = str(payload["name"])[:200]
    if "background_url" in payload:
        scene.background_url = _upload_url(payload["background_url"], "фон")
    if "width" in payload:
        scene.width = _int(payload, "width", 100, MAX_SCENE_SIDE)
    if "height" in payload:
        scene.height = _int(payload, "height", 100, MAX_SCENE_SIDE)
    if 'width' in payload or 'height' in payload:
        from math import hypot
        from .models import LightSourceRecord
        sources=(await db.scalars(select(LightSourceRecord).where(LightSourceRecord.scene_id==scene.id).limit(16))).all()
        if len(sources)>15:raise CommandError('недоступная конфигурация света')
        for source in sources:
            if source.dim_radius>hypot(scene.width,scene.height):raise CommandError('новый размер меньше радиуса источника')
            anchor=await db.get(Token,source.token_id) if source.anchor_kind=='token' else source
            if anchor is None or not (0<=anchor.x<=scene.width and 0<=anchor.y<=scene.height):raise CommandError('источник вне нового размера сцены')
    await db.flush()
    return "scene.updated", {
        "grid_size": scene.grid_size,
        "name": scene.name,
        "background_url": scene.background_url,
        "width": scene.width,
        "height": scene.height,
    }
