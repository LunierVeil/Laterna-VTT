"""Central server-side AccessPolicy core (PB-12B1).

Single source of truth for Object ACL, recipient-aware Character projection,
temporary object_temp grants, field-level gm_private guards, AccessStamp
witnesses, and explicit transactional referential integrity cleanup.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import logging
from typing import Literal

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from .campaign_context import CampaignContext
from .command_support import CommandError, _UPLOAD_URL
from .models import (
    AccessGrant,
    Campaign,
    Character,
    ObjectAcl,
    ObjectAclTarget,
    Scene,
    Token,
    User,
    UserPermissionOverride,
)
from .richtext import clean_docs
from .roles import Actor
from .sessions import assume_utc

log = logging.getLogger("laterna")

ResourceKind = Literal["character", "scene", "token"]
AccessTier = Literal["gm", "owner", "reader", "temp_reader"]

ACTIVE_ACL_KINDS = frozenset({"character"})
ACL_MODES = frozenset({"gm_only", "all", "selected"})
GM_PRIVATE_KEY = "gm_private"

MIN_TEMP_GRANT_SECONDS = 1
MAX_TEMP_GRANT_SECONDS = 30 * 24 * 3600
MAX_EXPIRED_TRACKING = 4096

_MOB_ROLES = frozenset({"", "monster", "npc", "companion"})
_ABILITY_KEYS = ("str", "dex", "con", "int", "wis", "cha")

# Bounded in-memory tracker for already-notified expired object_temp grants.
# Never an authorization source: every read/delivery checks expires_at in DB.
_notified_expired_grants: OrderedDict[str, str] = OrderedDict()


def clear_expired_grant_tracking(campaign_id: str | None = None) -> None:
    if campaign_id is None:
        _notified_expired_grants.clear()
        return
    for grant_id, cid in list(_notified_expired_grants.items()):
        if cid == campaign_id:
            _notified_expired_grants.pop(grant_id, None)


def _mark_expired_notified(grant_id: str, campaign_id: str) -> None:
    _notified_expired_grants[grant_id] = campaign_id
    _notified_expired_grants.move_to_end(grant_id)
    while len(_notified_expired_grants) > MAX_EXPIRED_TRACKING:
        _notified_expired_grants.popitem(last=False)


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _is_plain_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_valid_upload_url(value: object) -> bool:
    return isinstance(value, str) and bool(_UPLOAD_URL.fullmatch(value))


@dataclass(frozen=True)
class ResourceRef:
    """Typed resource identity constructed strictly from verified DB rows."""

    kind: ResourceKind
    id: str
    campaign_id: str

    @classmethod
    def from_character(cls, character: Character) -> ResourceRef:
        return cls("character", character.id, character.campaign_id)

    @classmethod
    def from_scene(cls, scene: Scene) -> ResourceRef:
        return cls("scene", scene.id, scene.campaign_id)

    @classmethod
    def from_token(cls, token: Token, scene: Scene) -> ResourceRef:
        if token.scene_id != scene.id:
            raise ValueError("Token does not belong to the supplied scene")
        return cls("token", token.id, scene.campaign_id)


@dataclass(frozen=True)
class CharacterAccess:
    tier: AccessTier
    acl_mode: str = "gm_only"
    acl_revision: int = 0
    selected_user_ids: tuple[str, ...] = ()
    grant_id: str | None = None
    grant_expires_at: datetime | None = None

    def stamp(self, character: Character) -> tuple:
        expires = int(assume_utc(self.grant_expires_at).timestamp() * 1000) if self.grant_expires_at else None
        return (
            "character",
            character.id,
            self.tier,
            character.owner_id,
            self.acl_revision,
            self.grant_id,
            expires,
        )


def is_gm_private_path(path: object) -> bool:
    if not isinstance(path, str):
        return False
    return path.split(".", 1)[0] == GM_PRIVATE_KEY


def check_character_path_access(actor: Actor, path: object) -> None:
    """Forbid non-GM access to gm_private in set, list, counter path and max_path."""
    if not actor.is_gm and is_gm_private_path(path):
        raise CommandError("нет доступа к приватным полям ГМ")


def strip_gm_private(data: dict) -> dict:
    if GM_PRIVATE_KEY not in data:
        return dict(data)
    return {k: v for k, v in data.items() if k != GM_PRIVATE_KEY}


def _clean_text_or_doc(value: object) -> object | None:
    if isinstance(value, str):
        return value
    if isinstance(value, dict) and value.get("type") == "doc":
        try:
            return clean_docs(value)
        except Exception:
            return None
    return None


def _project_dnd5e_readonly(raw: dict) -> dict:
    out: dict = {}
    if _is_valid_upload_url(raw.get("portrait")):
        out["portrait"] = raw["portrait"]
    info = raw.get("info")
    if isinstance(info, dict):
        proj_info: dict = {}
        for key in ("class", "race", "background", "alignment"):
            if isinstance(info.get(key), str):
                proj_info[key] = info[key]
        if _is_plain_int(info.get("level")):
            proj_info["level"] = info["level"]
        if proj_info:
            out["info"] = proj_info
    about = raw.get("about")
    if isinstance(about, dict):
        proj_about: dict = {}
        for key in ("appearance", "backstory"):
            cleaned = _clean_text_or_doc(about.get(key))
            if cleaned is not None:
                proj_about[key] = cleaned
        if proj_about:
            out["about"] = proj_about
    vitals = raw.get("vitals")
    if isinstance(vitals, dict):
        proj_vitals: dict = {}
        if _is_plain_int(vitals.get("ac")):
            proj_vitals["ac"] = vitals["ac"]
        speed = vitals.get("speed")
        if _is_plain_int(speed) or isinstance(speed, str):
            proj_vitals["speed"] = speed
        if proj_vitals:
            out["vitals"] = proj_vitals
    if _is_plain_int(raw.get("proficiency")):
        out["proficiency"] = raw["proficiency"]
    abilities = raw.get("abilities")
    if isinstance(abilities, dict):
        proj_abilities: dict = {}
        for key in _ABILITY_KEYS:
            entry = abilities.get(key)
            if isinstance(entry, dict) and _is_plain_int(entry.get("score")):
                proj_abilities[key] = {"score": entry["score"]}
        if proj_abilities:
            out["abilities"] = proj_abilities
    return out


def _project_mob_readonly(raw: dict) -> dict:
    out: dict = {}
    role = raw.get("role")
    if isinstance(role, str) and role in _MOB_ROLES:
        out["role"] = role
    if _is_valid_upload_url(raw.get("portrait")):
        out["portrait"] = raw["portrait"]
    for key in (
        "size",
        "type",
        "alignment",
        "appearance",
        "personality",
        "ideals",
        "bonds",
        "flaws",
        "background",
        "faction",
        "location",
        "languages",
        "senses",
    ):
        if isinstance(raw.get(key), str):
            out[key] = raw[key]
    speed = raw.get("speed")
    if isinstance(speed, str) or _is_plain_int(speed):
        out["speed"] = speed
    return out


def project_character_data(system: str, raw_data: object, tier: AccessTier) -> dict:
    """Return recipient-safe Character data dictionary according to access tier."""
    if not isinstance(raw_data, dict):
        return {}
    if tier == "gm":
        return dict(raw_data)
    if tier == "owner":
        return strip_gm_private(raw_data)
    if system == "mob":
        return _project_mob_readonly(raw_data)
    return _project_dnd5e_readonly(raw_data)


def project_character_for(character: Character, access: CharacterAccess) -> dict:
    """Build recipient-aware Character DTO; never leaks gm_private or unknown fields."""
    try:
        parsed = json.loads(character.data_json or "{}")
    except (ValueError, TypeError):
        parsed = {}
    data = project_character_data(character.system, parsed, access.tier)
    if access.tier == "gm":
        return {
            "id": character.id,
            "owner_id": character.owner_id,
            "name": character.name,
            "system": character.system,
            "data": data,
            "source_format": character.source_format,
            "access_tier": "gm",
            "can_edit": True,
            "can_manage_acl": True,
            "access": {
                "mode": access.acl_mode,
                "user_ids": list(access.selected_user_ids),
                "revision": access.acl_revision,
            },
        }
    if access.tier == "owner":
        return {
            "id": character.id,
            "owner_id": character.owner_id,
            "name": character.name,
            "system": character.system,
            "data": data,
            "source_format": character.source_format,
            "access_tier": "owner",
            "can_edit": True,
            "can_manage_acl": False,
        }
    return {
        "id": character.id,
        "owner_id": None,
        "name": character.name,
        "system": character.system,
        "data": data,
        "source_format": None,
        "access_tier": access.tier,
        "can_edit": False,
        "can_manage_acl": False,
    }


def _collect_strings(value: object) -> Iterable[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _collect_strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _collect_strings(item)


def character_matches_query(projected_dto: dict, query: str) -> bool:
    needle = query.strip().casefold()
    if not needle:
        return True
    if needle in str(projected_dto.get("name") or "").casefold():
        return True
    for text in _collect_strings(projected_dto.get("data")):
        if needle in text.casefold():
            return True
    return False


async def _load_character_acl_bundle(
    db: AsyncSession, campaign_id: str, character_ids: Sequence[str]
) -> tuple[dict[str, ObjectAcl], dict[str, list[str]], bool]:
    """Load ACL rows and verified same-campaign selected targets.

    Returns (acl_by_char_id, selected_by_acl_id, corrupt_detected).
    """
    if not character_ids:
        return {}, {}, False
    acls = (
        await db.scalars(
            select(ObjectAcl).where(
                ObjectAcl.object_kind == "character",
                ObjectAcl.object_id.in_(character_ids),
            )
        )
    ).all()
    acl_by_char: dict[str, ObjectAcl] = {}
    corrupt = False
    for acl in acls:
        if acl.campaign_id != campaign_id:
            log.warning("Cross-campaign ObjectAcl detected for character %s", acl.object_id)
            corrupt = True
            continue
        acl_by_char[acl.object_id] = acl
    if not acl_by_char:
        return acl_by_char, {}, corrupt
    acl_ids = [a.id for a in acl_by_char.values()]
    rows = (
        await db.execute(
            select(ObjectAclTarget, User.campaign_id)
            .outerjoin(User, User.id == ObjectAclTarget.user_id)
            .where(ObjectAclTarget.acl_id.in_(acl_ids))
        )
    ).all()
    selected: dict[str, list[str]] = {aid: [] for aid in acl_ids}
    for target, user_campaign_id in rows:
        if target.campaign_id != campaign_id or user_campaign_id != campaign_id:
            log.warning("Corrupt ObjectAclTarget detected for acl %s", target.acl_id)
            corrupt = True
            continue
        selected[target.acl_id].append(target.user_id)
    for uids in selected.values():
        uids.sort()
    return acl_by_char, selected, corrupt


async def _load_active_temp_grants(
    db: AsyncSession,
    campaign_id: str,
    character_ids: Sequence[str],
    *,
    user_id: str | None = None,
    now: datetime | None = None,
) -> tuple[dict[tuple[str, str], AccessGrant], bool]:
    """Load active, non-revoked, unexpired object_temp grants for characters."""
    if not character_ids:
        return {}, False
    moment = now or _now_utc()
    stmt = (
        select(AccessGrant, User.campaign_id)
        .outerjoin(User, User.id == AccessGrant.user_id)
        .where(
            AccessGrant.grant_kind == "object_temp",
            AccessGrant.target_kind == "character",
            AccessGrant.target_id.in_(character_ids),
            AccessGrant.revoked_at.is_(None),
        )
        .order_by(AccessGrant.expires_at.desc(), AccessGrant.id.asc())
    )
    if user_id is not None:
        stmt = stmt.where(AccessGrant.user_id == user_id)
    rows = (await db.execute(stmt)).all()
    creator_ids = {g.created_by for g, _ in rows if g.created_by}
    creator_campaigns: dict[str, str] = {}
    if creator_ids:
        for cid_id, c_camp in (
            await db.execute(select(User.id, User.campaign_id).where(User.id.in_(creator_ids)))
        ).all():
            creator_campaigns[cid_id] = c_camp
    active: dict[tuple[str, str], AccessGrant] = {}
    corrupt = False
    for grant, user_campaign_id in rows:
        if grant.campaign_id != campaign_id or user_campaign_id != campaign_id:
            log.warning("Corrupt cross-campaign AccessGrant %s", grant.id)
            corrupt = True
            continue
        if grant.created_by and creator_campaigns.get(grant.created_by) != campaign_id:
            log.warning("Corrupt created_by on AccessGrant %s", grant.id)
            corrupt = True
            continue
        if grant.expires_at is None or assume_utc(grant.expires_at) <= moment:
            continue
        key = (grant.target_id or "", grant.user_id)
        if key not in active:
            active[key] = grant
    return active, corrupt


async def resolve_character_access(
    db: AsyncSession,
    ctx: CampaignContext,
    character: Character,
    *,
    now: datetime | None = None,
) -> CharacterAccess | None:
    """Resolve effective access tier for ctx.actor on a verified Character row."""
    result = await resolve_characters_access(db, ctx, [character], now=now)
    return result.get(character.id)


async def resolve_characters_access(
    db: AsyncSession,
    ctx: CampaignContext,
    characters: Sequence[Character],
    *,
    now: datetime | None = None,
) -> dict[str, CharacterAccess]:
    """Batch-resolve access tiers for a sequence of Character rows."""
    scoped = [c for c in characters if c.campaign_id == ctx.campaign_id]
    if not scoped:
        return {}
    owner_ids = {c.owner_id for c in scoped if c.owner_id}
    valid_owners: set[str] = set()
    if owner_ids:
        valid_owners = set(
            (await db.scalars(select(User.id).where(User.id.in_(owner_ids), User.campaign_id == ctx.campaign_id))).all()
        )
    valid_chars = [c for c in scoped if c.owner_id is None or c.owner_id in valid_owners]
    if not valid_chars:
        return {}
    char_ids = [c.id for c in valid_chars]
    acl_by_char, selected_by_acl, acl_corrupt = await _load_character_acl_bundle(db, ctx.campaign_id, char_ids)
    if acl_corrupt:
        return {}
    temp_by_pair: dict[tuple[str, str], AccessGrant] = {}
    if not ctx.actor.is_gm:
        temp_by_pair, grant_corrupt = await _load_active_temp_grants(
            db, ctx.campaign_id, char_ids, user_id=ctx.actor.id, now=now
        )
        if grant_corrupt:
            return {}

    resolved: dict[str, CharacterAccess] = {}
    for c in valid_chars:
        acl = acl_by_char.get(c.id)
        mode = acl.mode if acl else "gm_only"
        rev = acl.revision if acl else 0
        sel = tuple(selected_by_acl.get(acl.id, ())) if acl else ()
        if ctx.actor.is_gm:
            resolved[c.id] = CharacterAccess("gm", mode, rev, sel)
            continue
        if c.owner_id == ctx.actor.id:
            resolved[c.id] = CharacterAccess("owner", mode, rev, sel)
            continue
        if mode == "all" or (mode == "selected" and ctx.actor.id in sel):
            resolved[c.id] = CharacterAccess("reader", mode, rev, sel)
            continue
        grant = temp_by_pair.get((c.id, ctx.actor.id))
        if grant is not None:
            resolved[c.id] = CharacterAccess("temp_reader", mode, rev, sel, grant.id, grant.expires_at)
    return resolved


async def filter_readable_characters(
    db: AsyncSession,
    ctx: CampaignContext,
    characters: Sequence[Character],
    *,
    now: datetime | None = None,
) -> list[tuple[Character, CharacterAccess]]:
    access_map = await resolve_characters_access(db, ctx, characters, now=now)
    return [(c, access_map[c.id]) for c in characters if c.id in access_map]


async def filter_readable_refs(
    db: AsyncSession,
    ctx: CampaignContext,
    refs: Sequence[ResourceRef],
    *,
    now: datetime | None = None,
) -> set[tuple[ResourceKind, str]]:
    """Typed heterogeneous filter returning (kind, id) pairs; unknown kinds fail closed."""
    allowed: set[tuple[ResourceKind, str]] = set()
    char_ids = [r.id for r in refs if r.kind == "character" and r.campaign_id == ctx.campaign_id]
    if char_ids:
        chars = (
            await db.scalars(
                select(Character).where(Character.campaign_id == ctx.campaign_id, Character.id.in_(char_ids))
            )
        ).all()
        for c, _ in await filter_readable_characters(db, ctx, chars, now=now):
            allowed.add(("character", c.id))
    return allowed


async def character_audience_map(
    db: AsyncSession,
    campaign_id: str,
    character: Character,
    *,
    now: datetime | None = None,
) -> dict[str, CharacterAccess]:
    """Compute effective access for every user in the campaign (used for targeted publish/revoke)."""
    if character.campaign_id != campaign_id:
        return {}
    users = (await db.scalars(select(User).where(User.campaign_id == campaign_id))).all()
    if character.owner_id and not any(u.id == character.owner_id for u in users):
        return {}
    acl_by_char, selected_by_acl, acl_corrupt = await _load_character_acl_bundle(db, campaign_id, [character.id])
    temp_by_pair, grant_corrupt = await _load_active_temp_grants(db, campaign_id, [character.id], now=now)
    if acl_corrupt or grant_corrupt:
        return {}
    acl = acl_by_char.get(character.id)
    mode = acl.mode if acl else "gm_only"
    rev = acl.revision if acl else 0
    sel = tuple(selected_by_acl.get(acl.id, ())) if acl else ()

    audience: dict[str, CharacterAccess] = {}
    for user in users:
        if user.is_gm:
            audience[user.id] = CharacterAccess("gm", mode, rev, sel)
        elif character.owner_id == user.id:
            audience[user.id] = CharacterAccess("owner", mode, rev, sel)
        elif mode == "all" or (mode == "selected" and user.id in sel):
            audience[user.id] = CharacterAccess("reader", mode, rev, sel)
        elif (character.id, user.id) in temp_by_pair:
            grant = temp_by_pair[(character.id, user.id)]
            audience[user.id] = CharacterAccess("temp_reader", mode, rev, sel, grant.id, grant.expires_at)
    return audience


async def set_character_acl(
    db: AsyncSession,
    campaign: Campaign,
    actor: Actor,
    *,
    object_kind: object,
    object_id: object,
    mode: object,
    user_ids: object = None,
) -> tuple[Character, dict[str, CharacterAccess], dict[str, CharacterAccess]]:
    if not actor.is_gm:
        raise CommandError("управлять доступом может только ГМ")
    if object_kind not in ACTIVE_ACL_KINDS:
        raise CommandError("неподдерживаемый тип объекта ACL")
    if not isinstance(mode, str) or mode not in ACL_MODES:
        raise CommandError("режим доступа должен быть gm_only, all или selected")
    if not isinstance(object_id, str) or not object_id:
        raise CommandError("нет такого персонажа")
    character = await db.get(Character, object_id)
    if character is None or character.campaign_id != campaign.id:
        raise CommandError("нет такого персонажа")
    if character.owner_id:
        owner = await db.get(User, character.owner_id)
        if owner is None or owner.campaign_id != campaign.id:
            raise CommandError("повреждена принадлежность листа")

    validated_targets: list[str] = []
    if mode == "selected":
        if not isinstance(user_ids, list):
            raise CommandError("для режима selected нужен список user_ids")
        seen: set[str] = set()
        for raw_uid in user_ids:
            if not isinstance(raw_uid, str) or not raw_uid:
                raise CommandError("некорректный user_id в списке получателей")
            if raw_uid in seen:
                continue
            target_user = await db.get(User, raw_uid)
            if target_user is None or target_user.campaign_id != campaign.id:
                raise CommandError("нет такого игрока")
            if not target_user.is_gm:
                validated_targets.append(target_user.id)
                seen.add(target_user.id)
        validated_targets.sort()

    before = await character_audience_map(db, campaign.id, character)
    acl = (
        await db.scalars(
            select(ObjectAcl).where(
                ObjectAcl.campaign_id == campaign.id,
                ObjectAcl.object_kind == "character",
                ObjectAcl.object_id == character.id,
            )
        )
    ).one_or_none()
    now = _now_utc()
    if acl is None:
        acl = ObjectAcl(
            campaign_id=campaign.id,
            object_kind="character",
            object_id=character.id,
            mode=mode,
            revision=1,
            updated_at=now,
        )
        db.add(acl)
        await db.flush()
    else:
        acl.mode = mode
        acl.revision += 1
        acl.updated_at = now
        await db.execute(delete(ObjectAclTarget).where(ObjectAclTarget.acl_id == acl.id))
    for uid in validated_targets:
        db.add(ObjectAclTarget(acl_id=acl.id, campaign_id=campaign.id, user_id=uid))
    await db.flush()
    after = await character_audience_map(db, campaign.id, character)
    return character, before, after


async def create_object_temp_grant(
    db: AsyncSession,
    campaign: Campaign,
    actor: Actor,
    *,
    user_id: object,
    grant_kind: object,
    target_kind: object,
    target_id: object,
    expires_in_seconds: object,
) -> tuple[AccessGrant, Character, dict[str, CharacterAccess], dict[str, CharacterAccess]]:
    if not actor.is_gm:
        raise CommandError("выдавать временный доступ может только ГМ")
    if grant_kind != "object_temp":
        raise CommandError("в текущем этапе поддерживается только временный доступ object_temp")
    if target_kind not in ACTIVE_ACL_KINDS:
        raise CommandError("неподдерживаемый тип объекта гранта")
    if not isinstance(user_id, str) or not user_id:
        raise CommandError("нет такого игрока")
    target_user = await db.get(User, user_id)
    if target_user is None or target_user.campaign_id != campaign.id or target_user.is_gm:
        raise CommandError("нет такого игрока")
    creator = await db.get(User, actor.id)
    if creator is None or creator.campaign_id != campaign.id:
        raise CommandError("нет доступа")
    if not isinstance(target_id, str) or not target_id:
        raise CommandError("нет такого персонажа")
    character = await db.get(Character, target_id)
    if character is None or character.campaign_id != campaign.id:
        raise CommandError("нет такого персонажа")
    if not _is_plain_int(expires_in_seconds) or not (
        MIN_TEMP_GRANT_SECONDS <= expires_in_seconds <= MAX_TEMP_GRANT_SECONDS
    ):
        raise CommandError(
            f"срок временного доступа должен быть целым от {MIN_TEMP_GRANT_SECONDS} до {MAX_TEMP_GRANT_SECONDS} секунд"
        )

    before = await character_audience_map(db, campaign.id, character)
    now = _now_utc()
    grant = AccessGrant(
        campaign_id=campaign.id,
        user_id=target_user.id,
        grant_kind="object_temp",
        target_kind="character",
        target_id=character.id,
        source_type="gm_assigned",
        source_ref=None,
        can_transfer=False,
        created_by=creator.id,
        created_at=now,
        expires_at=now + timedelta(seconds=expires_in_seconds),
    )
    db.add(grant)
    await db.flush()
    after = await character_audience_map(db, campaign.id, character, now=now)
    return grant, character, before, after


async def revoke_object_temp_grant(
    db: AsyncSession,
    campaign: Campaign,
    actor: Actor,
    *,
    grant_id: object,
) -> tuple[AccessGrant, Character, dict[str, CharacterAccess], dict[str, CharacterAccess]]:
    if not actor.is_gm:
        raise CommandError("отзывать временный доступ может только ГМ")
    if not isinstance(grant_id, str) or not grant_id:
        raise CommandError("нет такого гранта")
    grant = await db.get(AccessGrant, grant_id)
    if grant is None or grant.campaign_id != campaign.id or grant.grant_kind != "object_temp":
        raise CommandError("нет такого гранта")
    if grant.target_kind != "character" or not grant.target_id:
        raise CommandError("неподдерживаемый тип объекта гранта")
    character = await db.get(Character, grant.target_id)
    if character is None or character.campaign_id != campaign.id:
        raise CommandError("нет такого персонажа")
    before = await character_audience_map(db, campaign.id, character)
    if grant.revoked_at is None:
        grant.revoked_at = _now_utc()
        await db.flush()
    after = await character_audience_map(db, campaign.id, character)
    return grant, character, before, after


async def assert_character_deletion_integrity(db: AsyncSession, campaign: Campaign, character: Character) -> list[str]:
    """Pre-check all ACL/grant references before any delete so corruption aborts atomically."""
    acls = (
        await db.scalars(
            select(ObjectAcl).where(ObjectAcl.object_kind == "character", ObjectAcl.object_id == character.id)
        )
    ).all()
    if any(a.campaign_id != campaign.id for a in acls):
        raise CommandError("повреждена принадлежность ACL листа")
    acl_ids = [a.id for a in acls]
    if acl_ids:
        bad_target = (
            await db.execute(
                select(ObjectAclTarget.acl_id)
                .outerjoin(User, User.id == ObjectAclTarget.user_id)
                .where(
                    ObjectAclTarget.acl_id.in_(acl_ids),
                    (ObjectAclTarget.campaign_id != campaign.id) | (User.campaign_id != campaign.id),
                )
                .limit(1)
            )
        ).first()
        if bad_target is not None:
            raise CommandError("повреждена принадлежность получателей ACL")
    bad_grant = (
        await db.execute(
            select(AccessGrant.id)
            .where(
                AccessGrant.target_kind == "character",
                AccessGrant.target_id == character.id,
                AccessGrant.campaign_id != campaign.id,
            )
            .limit(1)
        )
    ).first()
    if bad_grant is not None:
        raise CommandError("повреждена принадлежность гранта листа")
    return acl_ids


async def cleanup_character_access(db: AsyncSession, campaign: Campaign, character: Character, acl_ids: list[str]) -> None:
    if acl_ids:
        await db.execute(delete(ObjectAclTarget).where(ObjectAclTarget.acl_id.in_(acl_ids)))
        await db.execute(delete(ObjectAcl).where(ObjectAcl.id.in_(acl_ids)))
    await db.execute(
        delete(AccessGrant).where(
            AccessGrant.campaign_id == campaign.id,
            AccessGrant.target_kind == "character",
            AccessGrant.target_id == character.id,
        )
    )


async def assert_user_deletion_integrity(db: AsyncSession, campaign: Campaign, user: User) -> None:
    """Pre-check all user-linked ACL/override/grant rows before any delete."""
    checks = (
        select(ObjectAclTarget.acl_id).where(
            ObjectAclTarget.user_id == user.id, ObjectAclTarget.campaign_id != campaign.id
        ),
        select(UserPermissionOverride.permission_key).where(
            UserPermissionOverride.user_id == user.id, UserPermissionOverride.campaign_id != campaign.id
        ),
        select(AccessGrant.id).where(
            (AccessGrant.user_id == user.id) | (AccessGrant.created_by == user.id),
            AccessGrant.campaign_id != campaign.id,
        ),
    )
    for stmt in checks:
        if (await db.execute(stmt.limit(1))).first() is not None:
            raise CommandError("повреждена принадлежность разрешений игрока")


async def cleanup_user_access(db: AsyncSession, campaign: Campaign, user: User) -> None:
    affected_acl_ids = (
        await db.scalars(
            select(ObjectAclTarget.acl_id).where(
                ObjectAclTarget.campaign_id == campaign.id,
                ObjectAclTarget.user_id == user.id,
            )
        )
    ).all()
    if affected_acl_ids:
        await db.execute(
            delete(ObjectAclTarget).where(
                ObjectAclTarget.campaign_id == campaign.id,
                ObjectAclTarget.user_id == user.id,
            )
        )
        await db.execute(
            update(ObjectAcl)
            .where(ObjectAcl.campaign_id == campaign.id, ObjectAcl.id.in_(affected_acl_ids))
            .values(revision=ObjectAcl.revision + 1, updated_at=_now_utc())
        )
    await db.execute(
        delete(UserPermissionOverride).where(
            UserPermissionOverride.campaign_id == campaign.id,
            UserPermissionOverride.user_id == user.id,
        )
    )
    await db.execute(
        delete(AccessGrant).where(
            AccessGrant.campaign_id == campaign.id,
            AccessGrant.user_id == user.id,
        )
    )
    await db.execute(
        update(AccessGrant)
        .where(AccessGrant.campaign_id == campaign.id, AccessGrant.created_by == user.id)
        .values(created_by=None)
    )


async def collect_expired_temp_revocations(
    db: AsyncSession,
    campaign_id: str,
    connected_user_ids: set[str],
    *,
    now: datetime | None = None,
) -> list[tuple[str, str]]:
    """Find all unnotified expired object_temp grants for connected users (no sliding window).

    Returns (user_id, character_id) pairs that lost all remaining access.
    """
    if not connected_user_ids:
        return []
    moment = now or _now_utc()
    expired = (
        await db.scalars(
            select(AccessGrant).where(
                AccessGrant.campaign_id == campaign_id,
                AccessGrant.grant_kind == "object_temp",
                AccessGrant.target_kind == "character",
                AccessGrant.revoked_at.is_(None),
                AccessGrant.user_id.in_(connected_user_ids),
                AccessGrant.expires_at.is_not(None),
                AccessGrant.expires_at <= moment,
            )
        )
    ).all()
    pending = [g for g in expired if g.id not in _notified_expired_grants]
    if not pending:
        return []
    char_ids = sorted({g.target_id for g in pending if g.target_id})
    chars = {
        c.id: c
        for c in (
            await db.scalars(
                select(Character).where(Character.campaign_id == campaign_id, Character.id.in_(char_ids))
            )
        ).all()
    }
    revocations: list[tuple[str, str]] = []
    seen_pairs: set[tuple[str, str]] = set()
    for grant in pending:
        _mark_expired_notified(grant.id, campaign_id)
        if not grant.target_id or grant.target_id not in chars:
            continue
        pair = (grant.user_id, grant.target_id)
        if pair in seen_pairs:
            continue
        seen_pairs.add(pair)
        audience = await character_audience_map(db, campaign_id, chars[grant.target_id], now=moment)
        if grant.user_id not in audience:
            revocations.append(pair)
    return revocations
