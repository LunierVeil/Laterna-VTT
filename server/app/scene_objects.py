"""Application operations for scene tokens, walls and scene settings."""

from __future__ import annotations

import re

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from . import fog
from .config import MAX_SCENE_SIDE
from .geometry import path_blocked
from .models import Character, Scene, Token, Wall
from .roles import Actor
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
    _mob_instance_name,
    _mob_max_hp,
    _num,
    _require_gm,
    _require_owner,
    _scene_fog,
    _upload_url,
    _wall_fogged,
)


async def token_add(db: AsyncSession, scene: Scene, actor: Actor, payload: dict):
    # Владельцем другого может поставить только ГМ: иначе игрок создавал
    # бы токены от чужого имени. Остальным - всегда они сами.
    owner_id = actor.id
    if actor.is_gm and "owner_id" in payload:
        owner_id = await _campaign_user(db, scene.campaign_id, payload["owner_id"])
    character = await _linked_character(db, scene.campaign_id, actor, payload.get("character_id"))
    name = str(payload.get("name") or "Токен")[:200]
    image_url = _upload_url(payload.get("image_url"), "картинка токена")
    hp = None
    if character is not None and character.system == MOB:
        # Экземпляр моба: свой номер, полные хиты, портрет из листа.
        name = await _mob_instance_name(db, scene.id, character)
        hp = _mob_max_hp(character)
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
        # Отдать токен другому - решение мастера. Иначе игрок "подарил" бы
        # свой токен кому-то или сделал его общим (owner_id = null), и его
        # смог бы двигать и удалять любой.
        _require_gm(actor, "менять владельца может только ГМ")
        token.owner_id = await _campaign_user(db, scene.campaign_id, payload["owner_id"])
    if "character_id" in payload:
        character = await _linked_character(db, scene.campaign_id, actor, payload["character_id"])
        if character is None or character.system != MOB:
            token.hp = None  # хиты персонажа - в его листе
        elif token.character_id != character.id:
            token.hp = _mob_max_hp(character)
        token.character_id = character.id if character else None
    if "hp" in payload:
        linked = await db.get(Character, token.character_id) if token.character_id else None
        if linked is None or linked.system != MOB:
            raise CommandError("хиты этого токена - в листе персонажа")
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
        # Показать токен игрокам или спрятать - решение мастера.
        _require_gm(actor, "скрывать и показывать токены может только ГМ")
        token.layer = "gm" if payload["layer"] == "gm" else "tokens"
    await db.flush()
    fog_after = fog.contains_point(fog_rects, token.x, token.y)
    return "token.updated", _mark_token(
        {"token": token.to_dict()}, token, (was_hidden, token.layer == "gm"), (fog_before, fog_after)
    )


async def token_remove(db: AsyncSession, scene: Scene, actor: Actor, payload: dict):
    token = await db.get(Token, payload.get("id"))
    if token is None or token.scene_id != scene.id:
        raise CommandError("токен не найден")
    _require_owner(token, actor, "нельзя удалить чужой токен")
    hidden = token.layer == "gm"
    fogged = fog.contains_point(_scene_fog(scene), token.x, token.y)
    marked = _mark_token({"id": payload["id"]}, token, (hidden, hidden), (fogged, fogged))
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
    await db.flush()
    return "scene.updated", {
        "grid_size": scene.grid_size,
        "name": scene.name,
        "background_url": scene.background_url,
        "width": scene.width,
        "height": scene.height,
    }
