"""Application operations for scene ordering, folders and activation."""

from __future__ import annotations


from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from .models import Campaign, Scene, SceneFolder
from .roles import Actor
from .command_support import (CommandError, _campaign_scene, _require_gm)


async def _scene_folder(db: AsyncSession, campaign: Campaign, folder_id: str) -> SceneFolder:
    folder = await db.get(SceneFolder, folder_id) if isinstance(folder_id, str) else None
    if folder is None or folder.campaign_id != campaign.id:
        raise CommandError("папка не найдена")
    return folder


def _folder_name(payload: dict) -> str:
    name = str(payload.get("name") or "").strip()[:200]
    if not name:
        raise CommandError("нужно название папки")
    return name


async def folder_create(db: AsyncSession, campaign: Campaign, actor: Actor, payload: dict):
    _require_gm(actor)
    folder = SceneFolder(campaign_id=campaign.id, name=_folder_name(payload))
    db.add(folder)
    await db.flush()
    return "folder.created", {"id": folder.id}


async def folder_rename(db: AsyncSession, campaign: Campaign, actor: Actor, payload: dict):
    _require_gm(actor)
    folder = await _scene_folder(db, campaign, payload.get("id"))
    folder.name = _folder_name(payload)
    await db.flush()
    return "folder.renamed", {"id": folder.id}


async def folder_delete(db: AsyncSession, campaign: Campaign, actor: Actor, payload: dict):
    _require_gm(actor)
    folder = await _scene_folder(db, campaign, payload.get("id"))
    # Explicitly unassign even on SQLite connections without foreign_keys enabled.
    await db.execute(update(Scene).where(Scene.campaign_id == campaign.id, Scene.folder_id == folder.id).values(folder_id=None))
    await db.delete(folder)
    await db.flush()
    return "folder.deleted", {"id": folder.id}


async def scene_move(db: AsyncSession, campaign: Campaign, actor: Actor, payload: dict):
    _require_gm(actor)
    scene = await _campaign_scene(db, campaign, payload)
    folder_id = payload.get("folder_id")
    if folder_id is not None:
        await _scene_folder(db, campaign, folder_id)
    siblings = list((await db.execute(select(Scene).where(
        Scene.campaign_id == campaign.id, Scene.folder_id == folder_id, Scene.id != scene.id
    ).order_by(Scene.sort_order.asc().nulls_last(), Scene.created_at, Scene.id))).scalars())
    before_id = payload.get("before_id")
    position = len(siblings)
    if before_id is not None:
        position = next((i for i, s in enumerate(siblings) if s.id == before_id), -1)
        if position < 0:
            raise CommandError("сцена назначения не найдена в папке")
    siblings.insert(position, scene)
    scene.folder_id = folder_id
    for i, item in enumerate(siblings):
        item.sort_order = i
    await db.flush()
    return "scene.moved", {"id": scene.id}


async def scene_create(db: AsyncSession, campaign: Campaign, actor: Actor, payload: dict):
    _require_gm(actor)
    name = str(payload.get("name") or "").strip()[:200] or "Новая сцена"
    folder_id = payload.get("folder_id")
    if folder_id is not None:
        await _scene_folder(db, campaign, folder_id)
    scene = Scene(campaign_id=campaign.id, name=name, folder_id=folder_id)
    db.add(scene)
    await db.flush()
    # Новая сцена скрыта: игрокам её покажет только scene.activate.
    return "scene.created", {"id": scene.id}


async def scene_rename(db: AsyncSession, campaign: Campaign, actor: Actor, payload: dict):
    _require_gm(actor)
    scene = await _campaign_scene(db, campaign, payload)
    name = str(payload.get("name") or "").strip()[:200]
    if not name:
        raise CommandError("нужно название сцены")
    scene.name = name
    await db.flush()
    return "scene.renamed", {"id": scene.id}


async def scene_activate(db: AsyncSession, campaign: Campaign, actor: Actor, payload: dict):
    _require_gm(actor)
    scene = await _campaign_scene(db, campaign, payload)
    campaign.active_scene_id = scene.id
    await db.flush()
    return "scene.activated", {"id": scene.id}


async def scene_delete(db: AsyncSession, campaign: Campaign, actor: Actor, payload: dict):
    _require_gm(actor)
    scene = await _campaign_scene(db, campaign, payload)
    if scene.id == campaign.active_scene_id:
        # Иначе игрокам некуда деваться. Сначала покажи им другую сцену.
        raise CommandError("эту сцену сейчас видят игроки - сначала покажи другую")
    # Match the declared FK cascade even on legacy SQLite connections with
    # foreign_keys disabled; retirement is in the same mutation transaction.
    from sqlalchemy import delete
    from .models import LightSourceRecord
    await db.execute(delete(LightSourceRecord).where(LightSourceRecord.scene_id == scene.id))
    await db.delete(scene)
    await db.flush()
    return "scene.deleted", {"id": scene.id}
