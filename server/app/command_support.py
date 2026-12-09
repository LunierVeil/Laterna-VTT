"""Shared command validation, visibility marks and NPC token helpers."""

from __future__ import annotations

import json
import math
import re

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from . import fog
from .config import UPLOAD_DIR
from .models import Campaign, Character, Scene, Token, User, Wall
from .recipient_projection import scene_token_visible
from .roles import Actor


class CommandError(Exception):
    pass


def _as_num(value: object, key: str) -> float:
    """Число из команды. NaN и бесконечность - ошибка команды, а не
    исключение: json.loads принимает Infinity и NaN, а 1e400 даёт inf.
    Такое число в координатах ломает снапшот сцены для всех."""
    if isinstance(value, bool):
        raise CommandError(f"поле {key} должно быть числом")
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        raise CommandError(f"поле {key} должно быть числом")
    if not math.isfinite(number):
        raise CommandError(f"поле {key} должно быть конечным числом")
    return number


def _num(payload: dict, key: str, default=None) -> float:
    value = payload.get(key, default)
    if value is None:
        raise CommandError(f"не хватает поля {key}")
    return _as_num(value, key)


def _int(payload: dict, key: str, lo: float, hi: float, default=None) -> int:
    """Целое в пределах: дробное отбрасывается, лишнее зажимается."""
    return int(_clamp(_num(payload, key, default), lo, hi))


def _clamp(value: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, value))

_UPLOAD_URL = re.compile(r"/uploads/(?P<name>[0-9a-f]{32}\.(?:png|jpg|webp))")


def _upload_url(value, what: str) -> str | None:
    """Картинка - только то, что загружено через /api/uploads, или ничего.

    Произвольный URL заставил бы браузеры всех игроков ходить на чужой
    сервер: трекинг, подмена картинки, а для не-картинок и хуже.
    """
    if value is None:
        return None
    m = _UPLOAD_URL.fullmatch(str(value))
    if not m or not (UPLOAD_DIR / m.group("name")).is_file():
        raise CommandError(f"{what} - только загруженная картинка")
    return m.group(0)

HIDDEN = "hidden"  # ключ видимости в payload, см. _with_hidden


def _scene_fog(scene: Scene) -> list[dict]:
    return json.loads(scene.fog_json) if scene.fog_json else []


def _mark_token(payload: dict, token: Token, layer: tuple, fog_state: tuple) -> dict:
    """Пометка для токена: слой ГМ и туман до и после. Под туманом токен
    не видят игроки, кроме владельца; полный токен - чтобы показать его,
    если он вышел из тумана."""
    payload[HIDDEN] = {"kind": "token", "layer": layer, "fog": fog_state, "owner": token.owner_id, "full": token.to_dict()}
    return payload


def _mark_wall(payload: dict, wall: Wall, fog_state: tuple) -> dict:
    payload[HIDDEN] = {"kind": "wall", "fog": fog_state, "full": wall.to_dict()}
    return payload


def _wall_fogged(fog_rects: list[dict], wall: Wall) -> bool:
    return fog.covers_segment(fog_rects, wall.x1, wall.y1, wall.x2, wall.y2)


def _require_gm(actor: Actor, message: str = "это может только ГМ") -> None:
    if not actor.is_gm:
        raise CommandError(message)


def _require_owner(obj: Token | Wall, actor: Actor, message: str) -> None:
    # Своё может менять владелец, чужое - только ГМ: он ведёт партию и
    # убирает за всеми. Объект без владельца - общий.
    if actor.is_gm:
        return
    if obj.owner_id is not None and obj.owner_id != actor.id:
        raise CommandError(message)


async def _require_token_state_access(
    db: AsyncSession, scene: Scene, actor: Actor, token: Token, linked: Character | None,
) -> Character:
    """Строгий ACL боевого состояния моба/NPC (B1-G01 / B1-G02).

    В отличие от _require_owner, общие токены (owner_id=None) и токены с
    несовпадающим владельцем листа не открывают боевое состояние игрокам.
    Видимость проверяется ДО инспекции linked/owner_id, чтобы исключить
    оракул существования и типа скрытого токена при EXPERIMENTAL_VISIBILITY=False.
    """
    if not actor.is_gm and not await scene_token_visible(db, actor, token, _scene_fog(scene)):
        raise CommandError("объект недоступен")
    if linked is None or linked.campaign_id != scene.campaign_id or linked.system != MOB:
        raise CommandError("хиты этого токена - в листе персонажа")
    if actor.is_gm:
        return linked
    if token.owner_id is None or token.owner_id != actor.id:
        raise CommandError("нельзя менять боевое состояние чужого или общего токена")
    if linked.owner_id is None or linked.owner_id != actor.id:
        raise CommandError("нельзя менять боевое состояние этого токена")
    return linked


async def _campaign_user(db: AsyncSession, campaign_id: str, user_id: object) -> str | None:
    """id существующего пользователя этой кампании или None (общий)."""
    if user_id is None:
        return None
    user = await db.get(User, str(user_id))
    if user is None or user.campaign_id != campaign_id:
        raise CommandError("нет такого игрока")
    return user.id


async def _linked_character(db: AsyncSession, campaign_id: str, actor: Actor, char_id: object) -> Character | None:
    """Привязать токен можно к своему персонажу, ГМ - к любому. None - отвязать."""
    if char_id is None:
        return None
    character = await db.get(Character, str(char_id))
    # Чужой лист - "нет такого", как и в командах листа: не выдаём, что он есть.
    if character is None or character.campaign_id != campaign_id or not (
        actor.is_gm or character.owner_id == actor.id
    ):
        raise CommandError("нет такого персонажа")
    return character

# --- мобы -------------------------------------------------------------------
#
# Моб - лист с system="mob": шаблон. Хиты экземпляра живут на токене
# (Token.hp), поэтому пять гоблинов с одного листа ранены по-разному. Другой
# гоблин (с луком) - копия листа (character.copy), а не правка шаблона.

MOB = "mob"

SYSTEMS = {"dnd5e", MOB}

HP_LIMIT = 99_999


def _mob_data(character: Character) -> dict:
    data = json.loads(character.data_json or "{}")
    return data if isinstance(data, dict) else {}


def _mob_max_hp(character: Character) -> int | None:
    hp = _mob_data(character).get("hp")
    value = hp.get("max") if isinstance(hp, dict) else None
    if isinstance(value, int) and not isinstance(value, bool):
        return int(_clamp(value, -HP_LIMIT, HP_LIMIT))
    return None


def projected_token_portrait(data: object) -> str | None:
    """Единый источник истины для изображения, проецируемого на связанный токен.

    Если задано валидное загруженное token_image, на токен идёт именно оно (а не
    книжная иллюстрация portrait); иначе fallback на portrait. Используется и в
    token_view, и в media_access ACL, чтобы права доступа точно совпадали с проекцией.
    """
    if not isinstance(data, dict):
        return None
    for key in ("token_image", "portrait"):
        try:
            url = _upload_url(data.get(key), "портрет")
        except CommandError:
            url = None
        if url:
            return url
    return None


def _mob_portrait(character: Character) -> str | None:
    # В листе - просто строка. На токен попадает только загруженная картинка:
    # если задано отдельное token_image, используем его, иначе fallback на portrait.
    return projected_token_portrait(_mob_data(character))


async def _mob_instance_name(db: AsyncSession, scene_id: str, character: Character) -> str:
    """Гоблин 1, Гоблин 2... - первый свободный номер на этой сцене."""
    names = set(
        (await db.execute(select(Token.name).where(Token.scene_id == scene_id, Token.character_id == character.id)))
        .scalars()
        .all()
    )
    base = (character.name or "Токен").strip() or "Токен"
    n = 1
    while True:
        suffix = f" {n}"
        prefix = base[: 200 - len(suffix)].rstrip()
        candidate = f"{prefix}{suffix}" if prefix else str(n)
        if candidate not in names:
            return candidate
        n += 1


def _hp_value(value: object) -> int | None:
    if value is None:
        return None
    # Конечность - до int(): int(inf) и int(nan) бросают исключение, а не
    # ошибку команды.
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CommandError("хиты - целое число")
    if isinstance(value, float) and not (math.isfinite(value) and value.is_integer()):
        raise CommandError("хиты - целое число")
    return int(_clamp(int(value), -HP_LIMIT, HP_LIMIT))


async def _campaign_scene(db: AsyncSession, campaign: Campaign, payload: dict) -> Scene:
    scene = await db.get(Scene, payload.get("id")) if payload.get("id") else None
    if scene is None or scene.campaign_id != campaign.id:
        raise CommandError("сцена не найдена")
    return scene
