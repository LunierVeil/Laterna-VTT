"""Fresh server-bound context. Request selectors are preconditions, never roles."""

from dataclasses import dataclass
import json

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .models import AuthSession, Campaign, Character, InstanceState, Scene, SceneFolder, Token, User, Wall
from .roles import Actor
from .sessions import session_expired


@dataclass(frozen=True)
class CampaignContext:
    actor: Actor
    campaign_id: str
    generation: int
    active_scene_id: str | None


# Frozen 0001 has no FK for active_scene_id. Correlate only Campaign: an
# optional requested Scene join must never substitute for its active parent.
_VALID_ACTIVE_SCENE = select(Scene.id).where(
    Scene.id == Campaign.active_scene_id, Scene.campaign_id == Campaign.id,
).correlate(Campaign).exists()


async def resolve(db: AsyncSession, session_hash: str, *, scene_id: str | None = None) -> CampaignContext | None:
    if not session_hash:
        return None
    query = (select(AuthSession.created_at, User.id, User.name, User.is_gm,
                    Campaign.id, InstanceState.generation, Campaign.active_scene_id)
             .select_from(AuthSession).join(User, User.id == AuthSession.user_id)
             .join(Campaign, Campaign.id == User.campaign_id)
             .join(InstanceState, InstanceState.active_campaign_id == Campaign.id)
             .where(AuthSession.token_hash == session_hash, InstanceState.id == 1,
                    AuthSession.generation == InstanceState.generation, _VALID_ACTIVE_SCENE))
    if scene_id is not None:
        query = query.join(Scene, Scene.campaign_id == Campaign.id).where(
            Scene.id == scene_id, User.is_gm | (Scene.id == Campaign.active_scene_id))
    row = (await db.execute(query)).first()
    if row is None or session_expired(row[0]):
        return None
    _, uid, name, gm, cid, generation, active = row
    actor = Actor(uid, name, bool(gm), session_hash, cid, generation)
    return CampaignContext(actor, cid, generation, active)


async def current(db: AsyncSession, actor: Actor, *, scene_id: str | None = None) -> bool:
    ctx = await resolve(db, actor.session, scene_id=scene_id)
    return ctx is not None and same_principal(ctx.actor, actor)


def same_principal(left: Actor, right: Actor) -> bool:
    # Display-name edits preserve a connection; role, membership and generation
    # changes do not. A name is never an authorization input.
    return (left.id, left.is_gm, left.session, left.campaign_id, left.generation) == (
        right.id, right.is_gm, right.session, right.campaign_id, right.generation)


async def active_pair(db: AsyncSession) -> tuple[str, int]:
    row = (await db.execute(select(InstanceState.active_campaign_id, InstanceState.generation)
                            .join(Campaign, Campaign.id == InstanceState.active_campaign_id)
                            .where(InstanceState.id == 1, _VALID_ACTIVE_SCENE))).one_or_none()
    if row is None:
        raise HTTPException(503, "campaign context HOLD")
    return row[0], row[1]


async def scene_links_valid(db, scene: Scene) -> bool:
    """Corrupt references never import another campaign's names, HP or owners."""
    if scene.folder_id:
        folder = await db.get(SceneFolder, scene.folder_id)
        if folder is None or folder.campaign_id != scene.campaign_id:
            return False
    tokens = (await db.scalars(select(Token).where(Token.scene_id == scene.id))).all()
    walls = (await db.scalars(select(Wall).where(Wall.scene_id == scene.id))).all()
    users = {item.owner_id for item in [*tokens, *walls] if item.owner_id}
    if users:
        allowed = set(await db.scalars(select(User.id).where(User.id.in_(users), User.campaign_id == scene.campaign_id)))
        if users != allowed:
            return False
    chars = {item.character_id for item in tokens if item.character_id}
    if chars:
        owners = select(User.id).where(User.campaign_id == scene.campaign_id)
        allowed = set(await db.scalars(select(Character.id).where(
            Character.id.in_(chars), Character.campaign_id == scene.campaign_id,
            Character.owner_id.is_(None) | Character.owner_id.in_(owners))))
        if chars != allowed:
            return False
    if scene.combat_json:
        try:
            entries = json.loads(scene.combat_json).get("entries", [])
            ids = {entry["token_id"] for entry in entries if entry.get("token_id")}
        except (ValueError, TypeError, KeyError, AttributeError):
            return False
        if not ids.issubset({token.id for token in tokens}):
            return False
    return True
