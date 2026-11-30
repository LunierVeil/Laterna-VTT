"""Application operations and existing in-memory undo state for scene fog."""

from __future__ import annotations

import json

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from . import fog
from .models import Scene, Token, Wall
from .roles import Actor
from .command_support import (
    CommandError,
    HIDDEN,
    _clamp,
    _num,
    _require_gm,
    _scene_fog,
    _wall_fogged,
)


# --- ручной туман ---------------------------------------------------------
#
# Прямоугольники в пикселях сцены (fog.py). Меняет только ГМ. Под туманом
# игрокам не уходят токены (кроме своих) и стены - так же, как токены слоя
# ГМ. Событие одно - fog.updated с новым туманом; main для каждого игрока
# дописывает, что у него появилось и что исчезло.
#
# Отмена (fog.undo) - только своего последнего действия: история в памяти
# процесса, до 50 шагов на сцену. Если последним менял туман другой мастер -
# отказ, иначе отмена стёрла бы и его правку.

_fog_history: dict[str, list[tuple[str, list[dict]]]] = {}


def _fog_rect(scene: Scene, payload: dict) -> dict:
    x = _clamp(_num(payload, "x"), 0, scene.width)
    y = _clamp(_num(payload, "y"), 0, scene.height)
    x2 = _clamp(x + _num(payload, "w"), 0, scene.width)
    y2 = _clamp(y + _num(payload, "h"), 0, scene.height)
    if x2 - x <= 0 or y2 - y <= 0:
        raise CommandError("прямоугольник тумана пустой")
    return fog.make(x, y, x2 - x, y2 - y)


async def _fog_set(db: AsyncSession, scene: Scene, actor: Actor, after: list[dict], undo: bool = False):
    """Записать новый туман и собрать, что из-за него поменялось для игроков."""
    if len(after) > fog.MAX_RECTS:
        raise CommandError(f"тумана слишком много кусков (больше {fog.MAX_RECTS}) - закрой область целиком")
    before = _scene_fog(scene)
    if not undo:
        history = _fog_history.setdefault(scene.id, [])
        history.append((actor.id, before))
        del history[:-50]
    scene.fog_json = json.dumps(after) if after else None
    changes = []
    tokens = (await db.execute(select(Token).where(Token.scene_id == scene.id))).scalars().all()
    for t in tokens:
        b, a = fog.contains_point(before, t.x, t.y), fog.contains_point(after, t.x, t.y)
        if b != a:
            changes.append({"kind": "token", "id": t.id, "layer": (t.layer == "gm", t.layer == "gm"), "fog": (b, a), "owner": t.owner_id, "full": t.to_dict()})
    walls = (await db.execute(select(Wall).where(Wall.scene_id == scene.id))).scalars().all()
    for w in walls:
        b, a = _wall_fogged(before, w), _wall_fogged(after, w)
        if b != a:
            changes.append({"kind": "wall", "id": w.id, "fog": (b, a), "full": w.to_dict()})
    await db.flush()
    return "fog.updated", {"fog": after, HIDDEN: {"kind": "fog", "changes": changes}}


async def fog_cover(db: AsyncSession, scene: Scene, actor: Actor, payload: dict):
    _require_gm(actor, "туман меняет только ГМ")
    return await _fog_set(db, scene, actor, [*_scene_fog(scene), _fog_rect(scene, payload)])


async def fog_reveal(db: AsyncSession, scene: Scene, actor: Actor, payload: dict):
    _require_gm(actor, "туман меняет только ГМ")
    return await _fog_set(db, scene, actor, fog.reveal(_scene_fog(scene), _fog_rect(scene, payload)))


async def fog_cover_all(db: AsyncSession, scene: Scene, actor: Actor, payload: dict):
    _require_gm(actor, "туман меняет только ГМ")
    return await _fog_set(db, scene, actor, [fog.make(0, 0, scene.width, scene.height)])


async def fog_clear(db: AsyncSession, scene: Scene, actor: Actor, payload: dict):
    _require_gm(actor, "туман меняет только ГМ")
    return await _fog_set(db, scene, actor, [])


async def fog_undo(db: AsyncSession, scene: Scene, actor: Actor, payload: dict):
    _require_gm(actor, "туман меняет только ГМ")
    history = _fog_history.get(scene.id) or []
    if not history:
        raise CommandError("отменять в тумане нечего")
    owner, before = history[-1]
    if owner != actor.id:
        raise CommandError("последним туман менял другой мастер - отменить своё нельзя")
    history.pop()
    return await _fog_set(db, scene, actor, before, undo=True)
