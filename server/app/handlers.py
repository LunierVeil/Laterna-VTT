"""Применение команд. Единственное место, где меняется состояние.

Контракт каждого хендлера: получить сессию, сцену и payload, провести
валидацию, изменить БД, вернуть (event_name, event_payload). Инкремент
seq и рассылка - снаружи, в main.py, под локом сцены.

Команды кампании (CAMPAIGN_HANDLERS) получают вместо сцены кампанию:
чат и список сцен общие, seq сцены они не трогают. Рассылает их main.py.

Если хендлер кидает CommandError, клиенту уходит error и его
оптимистичное изменение откатывается.
"""

from __future__ import annotations

from collections import OrderedDict
import hashlib
import json
import math
import re
import secrets
import time
from uuid import uuid4

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from datetime import datetime, timezone

from . import auth, dice, fog, sheet_data
from .access_policy import (
    assert_character_deletion_integrity,
    assert_user_deletion_integrity,
    character_audience_map,
    check_character_path_access,
    cleanup_character_access,
    cleanup_user_access,
    create_object_temp_grant,
    revoke_object_temp_grant,
    set_character_acl,
    strip_gm_private,
    set_permission, companion_retry, companion_basis, consume_companion, create_gameplay_grant,
)
from .importers import lss
from .config import MAX_SCENE_SIDE, UPLOAD_DIR
from .geometry import path_blocked
from .models import (
    AuthSession,
    Campaign,
    Character,
    Invite,
    Message,
    Scene,
    SceneFolder,
    Token,
    User,
    Wall,
)
from .roles import Actor
from .bestiary.campaign_npc import mob_from_srd
from .token_state import MAX_RESOURCE_VALUE, MAX_SLOT_VALUE, MAX_TOKEN_RESOURCES, VALID_RESOURCE_RESTS

# Compatibility imports and the command registries remain at this entry point.
from .command_support import (
    CommandError,
    _as_num,
    _num,
    _int,
    _clamp,
    _UPLOAD_URL,
    _upload_url,
    HIDDEN,
    _scene_fog,
    _mark_token,
    _mark_wall,
    _wall_fogged,
    _require_gm,
    _require_owner,
    _campaign_user,
    _linked_character,
    MOB,
    SYSTEMS,
    HP_LIMIT,
    _mob_data,
    _mob_max_hp,
    _mob_portrait,
    _mob_instance_name,
    _hp_value,
    _campaign_scene,
)
from .scene_objects import (
    token_add,
    token_move,
    token_update,
    token_state,
    token_remove,
    WALL_KINDS,
    DOOR_STATES,
    _wall_kind,
    _door_state,
    _wall_flag,
    wall_door,
    wall_add,
    wall_update,
    wall_remove,
    scene_update,
)
from .scene_catalog import (
    _scene_folder,
    _folder_name,
    folder_create,
    folder_rename,
    folder_delete,
    scene_move,
    scene_create,
    scene_rename,
    scene_activate,
    scene_delete,
)
from .scene_combat import (
    _combat,
    _refresh_entries,
    _save_combat,
    _entry,
    _entry_token_owner,
    _require_entry_rights,
    combat_add,
    combat_set,
    combat_roll,
    combat_remove,
    combat_next,
    combat_end,
)
from .scene_fog import (
    _fog_history,
    _fog_rect,
    _fog_set,
    fog_cover,
    fog_reveal,
    fog_cover_all,
    fog_clear,
    fog_undo,
)


_GM_ROLL = re.compile(r"^/gr\s+(?P<formula>.+)$", re.IGNORECASE)


def _roll_message(
    campaign: Campaign, actor: Actor, formula: str, label: str | None = None, hidden: bool = False
) -> Message:
    """Бросок - только здесь, через dice (secrets). Клиент шлёт формулу.

    hidden - скрытый бросок мастера: результат видит только ГМ (и сам
    бросивший), игроку main.py отдаёт заглушку без цифр.
    """
    if hidden and not actor.is_gm:
        raise CommandError("скрытый бросок - только для ГМ")
    try:
        result = dice.roll(formula)
    except dice.DiceError as exc:
        raise CommandError(str(exc))
    roll = result.to_dict()
    if label:
        # Подпись - внутри результата: схема сообщений не меняется.
        roll["label"] = label
    if hidden:
        roll["hidden"] = True
    return Message(
        campaign_id=campaign.id,
        author=actor.name,
        author_id=actor.id,
        text=formula,
        kind="roll",
        roll_json=json.dumps(roll, ensure_ascii=False),
    )


async def chat_say(db: AsyncSession, campaign: Campaign, actor: Actor, payload: dict):
    text = str(payload.get("text") or "").strip()
    if not text:
        raise CommandError("пустое сообщение")
    if len(text) > 2000:
        raise CommandError("слишком длинное сообщение")

    gm_roll = _GM_ROLL.match(text)
    formula = dice.parse_chat(text)
    if gm_roll:
        message = _roll_message(campaign, actor, gm_roll.group("formula"), hidden=True)
    elif formula:
        message = _roll_message(campaign, actor, formula)
    else:
        message = Message(
            campaign_id=campaign.id, author=actor.name, author_id=actor.id, text=text, kind="text"
        )

    db.add(message)
    await db.flush()
    return "chat.said", {"message": message.to_dict()}


async def dice_roll(db: AsyncSession, campaign: Campaign, actor: Actor, payload: dict):
    """Бросок с подписью - из листа: "Цеп - атака". Тот же бросок, что /r.

    Клиент присылает только формулу и подпись; число выпадает здесь.
    """
    formula = str(payload.get("formula") or "").strip()
    if not formula:
        raise CommandError("пустая формула")
    label = str(payload.get("label") or "").strip()[:120] or None
    message = _roll_message(campaign, actor, formula, label, hidden=bool(payload.get("hidden")))
    db.add(message)
    await db.flush()
    return "chat.said", {"message": message.to_dict()}


async def _campaign_player(db: AsyncSession, campaign: Campaign, payload: dict, gm_message: str) -> User:
    user = await db.get(User, payload.get("id")) if payload.get("id") else None
    if user is None or user.campaign_id != campaign.id:
        raise CommandError("нет такого игрока")
    if user.is_gm:
        raise CommandError(gm_message)
    return user


async def invite_create(db: AsyncSession, campaign: Campaign, actor: Actor, payload: dict):
    """Ссылка-приглашение. Без user_id - новый игрок, с ним - сброс пароля.

    Регистрации нет: аккаунт появляется только по ссылке от мастера. Но
    имя и пароль игрок придумывает сам - мастеру их знать незачем.
    Код из ссылки уходит только мастеру в reply, в базе - его хеш.
    """
    _require_gm(actor)
    user_id = None
    if payload.get("user_id"):
        user = await _campaign_player(
            db, campaign, {"id": payload["user_id"]}, "пароль мастера сбрасывается ключом ГМ"
        )
        user_id = user.id
    token = await auth.create_invite(db, campaign, user_id)
    return "invite.created", {"token": token, "user_id": user_id}


async def invite_shared(db: AsyncSession, campaign: Campaign, actor: Actor, payload: dict):
    _require_gm(actor)
    existing = list((await db.execute(select(Invite).where(Invite.campaign_id == campaign.id, Invite.reusable.is_(True)))).scalars())
    if existing and not payload.get("rotate"):
        return "invite.shared", {"id": existing[0].token_hash}
    for invite in existing:
        await db.delete(invite)
    token = secrets.token_urlsafe(32)
    from datetime import timedelta
    invite = Invite(token_hash=auth._digest(token), campaign_id=campaign.id, user_id=None,
                    reusable=True, paused=False, token_value=token,
                    expires_at=datetime.now(timezone.utc) + timedelta(days=3650))
    db.add(invite)
    await db.flush()
    return "invite.shared", {"id": invite.token_hash}


async def invite_pause(db: AsyncSession, campaign: Campaign, actor: Actor, payload: dict):
    _require_gm(actor)
    invite = await db.get(Invite, str(payload.get("id") or ""))
    if invite is None or invite.campaign_id != campaign.id or not invite.reusable:
        raise CommandError("нет общей ссылки")
    if not isinstance(payload.get("enabled"), bool):
        raise CommandError("enabled - логическое значение")
    invite.paused = not payload["enabled"]
    await db.flush()
    return "invite.paused", {"id": invite.token_hash}


async def invite_revoke(db: AsyncSession, campaign: Campaign, actor: Actor, payload: dict):
    _require_gm(actor)
    invite = await db.get(Invite, str(payload.get("id") or ""))
    if invite is None or invite.campaign_id != campaign.id:
        raise CommandError("нет такого приглашения")
    await db.delete(invite)
    await db.flush()
    return "invite.revoked", {"id": payload["id"]}


async def player_delete(db: AsyncSession, campaign: Campaign, actor: Actor, payload: dict):
    _require_gm(actor)
    user = await _campaign_player(db, campaign, payload, "аккаунт мастера удалить нельзя")
    for model in (Token, Wall):
        foreign = select(model.id).outerjoin(Scene, Scene.id == model.scene_id).where(
            model.owner_id == user.id, Scene.id.is_(None) | (Scene.campaign_id != campaign.id)).limit(1)
        if (await db.execute(foreign)).first():
            raise CommandError("повреждена принадлежность объектов кампании")
    if (await db.execute(select(Character.id).where(Character.owner_id == user.id,
                                                   Character.campaign_id != campaign.id).limit(1))).first():
        raise CommandError("повреждена принадлежность листа")
    if (await db.execute(select(Invite.token_hash).where(Invite.user_id == user.id,
                                                       Invite.campaign_id != campaign.id).limit(1))).first():
        raise CommandError("повреждена принадлежность приглашения")
    await assert_user_deletion_integrity(db, campaign, user)
    await cleanup_user_access(db, campaign, user)
    # Токены и стены ушедшего игрока переходят мастеру, а не становятся
    # общими: общий токен может двигать и удалять кто угодно.
    for model in (Token, Wall, Character):
        scope = model.campaign_id == campaign.id if model is Character else model.scene_id.in_(select(Scene.id).where(Scene.campaign_id == campaign.id))
        await db.execute(update(model).where(model.owner_id == user.id, scope).values(owner_id=actor.id))
    await db.execute(AuthSession.__table__.delete().where(AuthSession.user_id == user.id))
    await db.execute(Invite.__table__.delete().where(Invite.user_id == user.id, Invite.campaign_id == campaign.id))
    await db.delete(user)
    await db.flush()
    return "player.deleted", {"id": user.id}


async def _own_character(db: AsyncSession, campaign: Campaign, actor: Actor, char_id: object) -> Character:
    character = await db.get(Character, str(char_id)) if char_id else None
    # Чужой лист для игрока - "нет такого", а не "нельзя": иначе по ответу
    # было бы видно, что он существует.
    if (
        character is None
        or character.campaign_id != campaign.id
        or not (actor.is_gm or character.owner_id == actor.id)
    ):
        raise CommandError("нет такого персонажа")
    if character.owner_id:
        owner = await db.get(User, character.owner_id)
        if owner is None or owner.campaign_id != campaign.id:
            raise CommandError("нет такого персонажа")
    return character


MAX_CHARACTER_NAME = 200


def _character_name(value: object) -> str:
    return str(value or "").strip()[:MAX_CHARACTER_NAME] or "Персонаж"


def _copy_character_name(source_name: str, existing_names: set[str]) -> str:
    # Резервируем место под числовой суффикс до обрезки до 200 символов, чтобы
    # подбор имени гарантированно завершался при длинных именах и смене разрядности.
    base = re.sub(r"\s+\d+$", "", source_name).strip() or _character_name(source_name)
    n = 2
    while True:
        suffix = f" {n}"
        prefix = base[: MAX_CHARACTER_NAME - len(suffix)].rstrip()
        candidate = _character_name(f"{prefix}{suffix}" if prefix else str(n))
        if candidate not in existing_names:
            return candidate
        n += 1


_ABILITY_KEYS = frozenset({"str", "dex", "con", "int", "wis", "cha"})
_RESOURCE_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


def _is_plain_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _editable_character_path(path: object) -> None:
    if str(path).split('.')[0] == 'srd_import':
        raise CommandError('исходник SRD неизменяем; редактируйте поля листа')


_SLOT_LEVELS = frozenset(str(level) for level in range(1, 10))


def _check_mob_path(character: Character, path: object, *, allow_root_list: bool = False) -> None:
    _editable_character_path(path)
    if character.system != MOB:
        return
    parts = str(path).split(".")
    if parts[0] == "resources":
        if len(parts) > 1 or not allow_root_list:
            raise CommandError("ресурсы шаблона хранятся списком; используйте character.list или массив resources")
    if parts[0] == "abilities" and len(parts) >= 3 and parts[1] in _ABILITY_KEYS and parts[2] == "modifier":
        raise CommandError("модификатор характеристики вычисляется из score")
    if parts[0] == "slots" and len(parts) >= 3 and parts[2] == "left":
        raise CommandError("остаток ячеек экземпляра хранится в token.state, а не в slots.<level>.left шаблона")


def _validate_mob_slot_total(value: object) -> None:
    if value is None:
        return
    if not _is_plain_int(value) or not 0 <= value <= MAX_SLOT_VALUE:
        raise CommandError(f"максимум ячеек круга должен быть целым от 0 до {MAX_SLOT_VALUE}")


def _validate_mob_slot_entry(entry: object) -> None:
    if entry is None:
        return
    if not isinstance(entry, dict):
        raise CommandError("описание ячеек круга должно быть объектом с полем total")
    if "left" in entry:
        raise CommandError("остаток ячеек экземпляра хранится в token.state, а не в slots.<level>.left шаблона")
    if "total" in entry:
        _validate_mob_slot_total(entry["total"])


def _strip_mob_legacy_slot_left(data: dict) -> None:
    slots = data.get("slots")
    if not isinstance(slots, dict):
        return
    for lvl in _SLOT_LEVELS:
        entry = slots.get(lvl)
        if isinstance(entry, dict) and "left" in entry:
            entry.pop("left", None)


def _validate_mob_ability_score(value: object) -> None:
    if value is None:
        return
    if not _is_plain_int(value) or not 0 <= value <= 99:
        raise CommandError("значение характеристики score должно быть целым от 0 до 99")


def _validate_mob_ability_entry(entry: object) -> None:
    if not isinstance(entry, dict):
        raise CommandError("характеристика должна быть объектом с полем score")
    if "modifier" in entry:
        raise CommandError("модификатор характеристики вычисляется из score")
    if "score" in entry:
        _validate_mob_ability_score(entry["score"])


def _strip_mob_derived_modifiers(data: dict) -> None:
    abilities = data.get("abilities")
    if not isinstance(abilities, dict):
        return
    for key in _ABILITY_KEYS:
        entry = abilities.get(key)
        if isinstance(entry, dict) and "modifier" in entry:
            entry.pop("modifier", None)


def _validate_mob_resource_fields(item: dict, *, require_max: bool) -> None:
    if "max" in item:
        max_val = item["max"]
        if not _is_plain_int(max_val) or not 0 <= max_val <= MAX_RESOURCE_VALUE:
            raise CommandError(f"max ресурса должен быть целым от 0 до {MAX_RESOURCE_VALUE}")
    elif require_max:
        raise CommandError("ресурсу требуется целое поле max")
    if "rest" in item and item["rest"] is not None:
        if not isinstance(item["rest"], str) or item["rest"] not in VALID_RESOURCE_RESTS:
            raise CommandError("недопустимый режим восстановления ресурса")


def _validate_mob_resources_list(new_resources: object, old_resources: object) -> None:
    if not isinstance(new_resources, list):
        raise CommandError("resources моба должен быть списком")
    if len(new_resources) > MAX_TOKEN_RESOURCES:
        raise CommandError(f"слишком много ресурсов (максимум {MAX_TOKEN_RESOURCES})")
    old_list = old_resources if isinstance(old_resources, list) else []
    old_by_id: dict[str, dict] = {}
    remaining_legacy: list[dict] = []
    for item in old_list:
        if not isinstance(item, dict):
            continue
        rid = item.get("id")
        if isinstance(rid, str) and _RESOURCE_ID_RE.fullmatch(rid) and rid not in old_by_id:
            old_by_id[rid] = item
        else:
            remaining_legacy.append(item)
    old_ids = set(old_by_id)
    seen_ids: set[str] = set()
    for item in new_resources:
        if not isinstance(item, dict):
            raise CommandError("элемент resources должен быть объектом")
        if "id" not in item:
            # B1-G05: сохраняем нетронутые legacy-строки без id, но не даём создавать новые без id.
            match_idx = next((i for i, legacy in enumerate(remaining_legacy) if legacy == item), None)
            if match_idx is None:
                raise CommandError("новые ресурсы создаются через character.list с серверным id")
            remaining_legacy.pop(match_idx)
            continue
        rid = item["id"]
        if not isinstance(rid, str) or not _RESOURCE_ID_RE.fullmatch(rid):
            match_idx = next((i for i, legacy in enumerate(remaining_legacy) if legacy == item), None)
            if match_idx is not None:
                remaining_legacy.pop(match_idx)
                continue
            raise CommandError("некорректный id ресурса")
        if rid not in old_ids:
            # PB21-B1-F01: новые id выдаёт только сервер через character.list(op="add");
            # произвольные или ранее удалённые id через character.update запрещены.
            raise CommandError("новые ресурсы создаются через character.list с серверным id")
        if rid in seen_ids:
            raise CommandError("повторяющийся id ресурса")
        seen_ids.add(rid)
        if item == old_by_id[rid] and "max" not in item:
            continue
        _validate_mob_resource_fields(item, require_max=True)
    if old_ids - seen_ids:
        raise CommandError("нельзя изменять или удалять стабильный id ресурса через character.update")


def _validate_mob_set_changes(old_data: dict, changes: dict) -> tuple[bool, bool]:
    """Validate mob-specific canonical constraints before applying character.update.set.

    Returns (touched_abilities, touched_slots) so stale legacy modifiers or
    legacy sheet-level slots.N.left fields are stripped when those sections are edited.
    """
    touched_abilities = False
    touched_slots = False
    for path, value in changes.items():
        parts = str(path).split(".")
        if parts[0] == "resources":
            if len(parts) > 1:
                raise CommandError("resources моба должен быть списком")
            _validate_mob_resources_list(value, old_data.get("resources"))
        elif parts[0] == "abilities":
            touched_abilities = True
            if len(parts) == 1:
                if not isinstance(value, dict):
                    raise CommandError("abilities должен быть объектом")
                for key, entry in value.items():
                    if key in _ABILITY_KEYS:
                        _validate_mob_ability_entry(entry)
            elif len(parts) == 2 and parts[1] in _ABILITY_KEYS:
                _validate_mob_ability_entry(value)
            elif len(parts) >= 3 and parts[1] in _ABILITY_KEYS:
                if parts[2] == "modifier":
                    raise CommandError("модификатор характеристики вычисляется из score")
                if parts[2] == "score":
                    if len(parts) > 3:
                        raise CommandError("значение характеристики score должно быть целым от 0 до 99")
                    _validate_mob_ability_score(value)
        elif parts[0] == "slots":
            touched_slots = True
            if len(parts) == 1:
                if value is not None:
                    if not isinstance(value, dict):
                        raise CommandError("slots должен быть объектом с кругами 1..9")
                    for lvl, entry in value.items():
                        if lvl not in _SLOT_LEVELS:
                            raise CommandError("круг ячеек должен быть от 1 до 9")
                        _validate_mob_slot_entry(entry)
            elif len(parts) == 2:
                if parts[1] not in _SLOT_LEVELS:
                    raise CommandError("круг ячеек должен быть от 1 до 9")
                _validate_mob_slot_entry(value)
            elif len(parts) >= 3:
                if parts[1] not in _SLOT_LEVELS:
                    raise CommandError("круг ячеек должен быть от 1 до 9")
                if parts[2] == "left":
                    raise CommandError("остаток ячеек экземпляра хранится в token.state, а не в slots.<level>.left шаблона")
                if parts[2] == "total":
                    if len(parts) > 3:
                        raise CommandError(f"максимум ячеек круга должен быть целым от 0 до {MAX_SLOT_VALUE}")
                    _validate_mob_slot_total(value)
        elif parts[0] == "role":
            if len(parts) != 1 or (value is not None and (not isinstance(value, str) or value not in _MOB_ROLES)):
                raise CommandError("недопустимая роль существа")
    return touched_abilities, touched_slots


async def character_from_srd(db: AsyncSession, campaign: Campaign, actor: Actor, payload: dict):
    _require_gm(actor, 'мобов из каталога заводит ГМ')
    template_id = payload.get('template_id')
    if not isinstance(template_id, str) or not template_id or len(template_id) > 100:
        raise CommandError('неверный ID шаблона SRD')
    sheet_id = str(uuid4())
    try:
        name, data = mob_from_srd(template_id, sheet_id)
        sheet_data.check_value(data)
        encoded = sheet_data.dump(data)
    except KeyError:
        raise CommandError('нет такого шаблона SRD')
    except (ValueError, sheet_data.SheetError) as exc:
        raise CommandError(f'импорт SRD: {exc}')
    character = Character(id=sheet_id, campaign_id=campaign.id, owner_id=actor.id,
                          name=_character_name(name), system=MOB, data_json=encoded)
    db.add(character)
    await db.flush()
    return 'character.created', {'character': character.to_dict()}


_MOB_ROLES = {"", "monster", "npc", "companion"}


async def character_create(db: AsyncSession, campaign: Campaign, actor: Actor, payload: dict, *, request_key=None):
    if not actor.is_gm and "owner_id" in payload:
        raise CommandError("владельца назначает только ГМ")
    replay = await companion_retry(db, campaign, actor, request_key)
    if replay is not None:
        return "character.created", {"character": replay.to_dict()}
    grant = None
    # Свой лист заводит любой. Чужим (NPC для игрока) владельца ставит ГМ.
    owner_id = actor.id
    if actor.is_gm and "owner_id" in payload:
        owner_id = await _campaign_user(db, campaign.id, payload["owner_id"])
    system = str(payload.get("system") or "dnd5e")
    if system not in SYSTEMS:
        raise CommandError("нет такой системы листа")
    initial_data: dict[str, object] = {}
    if system == MOB:
        if not actor.is_gm and payload.get("role") != "companion":
            raise CommandError("мобов заводит ГМ; игроку доступен только спутник")
        if not actor.is_gm:
            grant = await companion_basis(db, campaign, actor, request_key)
        if "role" in payload and payload["role"] is not None:
            raw_role = payload["role"]
            if not isinstance(raw_role, str) or raw_role not in _MOB_ROLES:
                raise CommandError("недопустимая роль существа")
            if raw_role in ("npc", "companion"):
                initial_data["role"] = raw_role
    character = Character(
        campaign_id=campaign.id,
        owner_id=owner_id,
        name=_character_name(payload.get("name")),
        system=system,
        data_json=sheet_data.dump(initial_data) if initial_data else "{}",
    )
    db.add(character)
    await db.flush()
    if grant is not None:
        await consume_companion(db, campaign, actor, grant, character, request_key)
    return "character.created", {"character": character.to_dict()}


async def character_update(db: AsyncSession, campaign: Campaign, actor: Actor, payload: dict):
    """Правка по полям: {id, name?, set?: {"путь.к.полю": значение}}.

    По полям, а не листом целиком: ГМ и игрок, правящие разные поля
    одновременно, не затирают друг друга. Правил сервер не проверяет -
    только форму данных (sheet_data).
    """
    character = await _own_character(db, campaign, actor, payload.get("id"))
    changes = payload.get("set")
    if isinstance(changes, dict):
        for path in changes:
            if character.system == MOB and isinstance(path, str) and path.split(".")[0] == "role" and not actor.is_gm:
                raise CommandError("роль существа меняет только ГМ")
            check_character_path_access(actor, path)
            _check_mob_path(character, path, allow_root_list=True)
    if "name" in payload:
        character.name = _character_name(payload["name"])
    if "set" in payload:
        old_data = json.loads(character.data_json or "{}")
        touched_abilities = False
        touched_slots = False
        if character.system == MOB and isinstance(changes, dict):
            touched_abilities, touched_slots = _validate_mob_set_changes(old_data, changes)
        try:
            data = sheet_data.apply_set(old_data, payload["set"])
            if character.system == MOB and touched_abilities:
                _strip_mob_derived_modifiers(data)
            if character.system == MOB and touched_slots:
                _strip_mob_legacy_slot_left(data)
            character.data_json = sheet_data.dump(data)
        except sheet_data.SheetError as exc:
            raise CommandError(str(exc))
    character.updated_at = datetime.now(timezone.utc)
    await db.flush()
    return "character.saved", {"character": character.to_dict()}


async def character_list(db: AsyncSession, campaign: Campaign, actor: Actor, payload: dict):
    """Элемент списка листа: {id, path, op: add|update|remove, item?, item_id?, changes?}.

    Заклинания, карточки - по одному элементу, а не списком целиком: два
    одновременных добавления не затирают друг друга. Что за элементы, сервер
    не знает - проверяет только форму (sheet_data)."""
    character = await _own_character(db, campaign, actor, payload.get("id"))
    path = payload.get("path")
    if character.system == MOB and isinstance(path, str) and path.split(".")[0] == "role" and not actor.is_gm:
        raise CommandError("роль существа меняет только ГМ")
    check_character_path_access(actor, path)
    _check_mob_path(character, path, allow_root_list=True)
    if character.system == MOB and str(path).split(".")[0] == "abilities":
        raise CommandError("abilities моба является объектом, а не списком")
    if character.system == MOB and str(path).split(".")[0] == "slots":
        raise CommandError("slots моба является объектом, а не списком")
    if character.system == MOB and str(path) == "resources":
        op = payload.get("op")
        if op == "add":
            item = payload.get("item")
            if not isinstance(item, dict):
                raise CommandError("элемент - объект")
            _validate_mob_resource_fields(item, require_max=True)
        elif op == "update":
            changes = payload.get("changes")
            if isinstance(changes, dict):
                _validate_mob_resource_fields(changes, require_max=False)
    try:
        data = sheet_data.apply_list(
            json.loads(character.data_json or "{}"),
            path,
            payload.get("op"),
            item=payload.get("item"),
            item_id=payload.get("item_id"),
            changes=payload.get("changes"),
        )
        if character.system == MOB and str(path) == "resources":
            if len(data.get("resources") or []) > MAX_TOKEN_RESOURCES:
                raise CommandError(f"слишком много ресурсов (максимум {MAX_TOKEN_RESOURCES})")
        character.data_json = sheet_data.dump(data)
    except sheet_data.SheetError as exc:
        raise CommandError(str(exc))
    character.updated_at = datetime.now(timezone.utc)
    await db.flush()
    return "character.saved", {"character": character.to_dict()}


async def character_counter(db: AsyncSession, campaign: Campaign, actor: Actor, payload: dict):
    """Счётчик листа на дельту: {id, path, delta, max_path?}. Потратить ячейку
    заклинаний - delta -1 по "slots.N.left" с max_path "slots.N.total":
    сколько осталось, считает сервер, а не клиент."""
    character = await _own_character(db, campaign, actor, payload.get("id"))
    path = payload.get("path")
    if character.system == MOB and isinstance(path, str) and path.split(".")[0] == "role" and not actor.is_gm:
        raise CommandError("роль существа меняет только ГМ")
    check_character_path_access(actor, path)
    if payload.get("max_path") is not None:
        check_character_path_access(actor, payload.get("max_path"))
    _check_mob_path(character, path, allow_root_list=False)
    if character.system == MOB and payload.get("max_path") is not None:
        _check_mob_path(character, payload.get("max_path"), allow_root_list=False)
    if character.system == MOB and str(path).split(".")[0] == "slots":
        raise CommandError("расход ячеек моба выполняется через token.state")
    if character.system == MOB and str(path).split(".")[0] == "abilities":
        parts = str(path).split(".")
        if len(parts) != 3 or parts[1] not in _ABILITY_KEYS or parts[2] != "score":
            raise CommandError("счётчик abilities моба допускается только для abilities.<key>.score")
    try:
        data = sheet_data.apply_counter(
            json.loads(character.data_json or "{}"),
            path,
            payload.get("delta"),
            payload.get("max_path"),
        )
        if character.system == MOB and str(path).split(".")[0] == "abilities":
            parts = str(path).split(".")
            if len(parts) == 3 and parts[1] in _ABILITY_KEYS and parts[2] == "score":
                _validate_mob_ability_score(data["abilities"][parts[1]]["score"])
            _strip_mob_derived_modifiers(data)
        character.data_json = sheet_data.dump(data)
    except sheet_data.SheetError as exc:
        raise CommandError(str(exc))
    character.updated_at = datetime.now(timezone.utc)
    await db.flush()
    return "character.saved", {"character": character.to_dict()}


async def character_copy(db: AsyncSession, campaign: Campaign, actor: Actor, payload: dict):
    """Копия листа - «гоблин, но с луком». Владелец тот же; исходник LSS
    не копируем, а архив srd_import сохраняем с новым UUID снимка."""
    source = await _own_character(db, campaign, actor, payload.get("id"))
    if source.system == MOB:
        _require_gm(actor, "копировать шаблоны существ может только ГМ")
    # Имя - первый свободный номер: копия "Гоблина" - "Гоблин 2", копия
    # "Гоблина 2" - "Гоблин 3", а не "Гоблин 2 2".
    names = set(
        (await db.execute(select(Character.name).where(Character.campaign_id == campaign.id))).scalars().all()
    )
    copy_name = _copy_character_name(source.name, names)
    data = json.loads(source.data_json or "{}")
    if not isinstance(data, dict):
        raise CommandError("повреждённые данные листа")
    if not actor.is_gm:
        # F02a/F04a: player copy never copies GM-only fields or hidden GM attachments.
        data = strip_gm_private(data)
    if source.system == MOB:
        _strip_mob_derived_modifiers(data)
        _strip_mob_legacy_slot_left(data)
    srd_import = data.get("srd_import")
    if srd_import is not None:
        if not isinstance(srd_import, dict) or not isinstance(srd_import.get("snapshot"), dict):
            raise CommandError("повреждён исходник SRD")
        srd_import["snapshot"]["id"] = str(uuid4())
    try:
        encoded = sheet_data.dump(data)
    except sheet_data.SheetError as exc:
        raise CommandError(str(exc))
    character = Character(
        campaign_id=campaign.id,
        owner_id=source.owner_id,
        name=copy_name,
        system=source.system,
        data_json=encoded,
    )
    db.add(character)
    await db.flush()
    return "character.created", {"character": character.to_dict()}


def _parse_lss(raw: object) -> tuple[str, dict, dict]:
    try:
        name, data, report = lss.parse_report(raw)
        sheet_data.check_value(data)
    except (lss.LssError, sheet_data.SheetError) as exc:
        raise CommandError(f"импорт LSS: {exc}")
    return name, data, report


async def character_import(db: AsyncSession, campaign: Campaign, actor: Actor, payload: dict):
    """Новый лист из файла Long Story Short. Файл хранится целиком."""
    if not actor.is_gm and "owner_id" in payload:
        raise CommandError("владельца назначает только ГМ")
    raw = payload.get("source")
    name, data, report = _parse_lss(raw)
    owner_id = actor.id
    if actor.is_gm and "owner_id" in payload:
        owner_id = await _campaign_user(db, campaign.id, payload["owner_id"])
    character = Character(
        campaign_id=campaign.id,
        owner_id=owner_id,
        name=_character_name(name),
        system="dnd5e",
        data_json=sheet_data.dump(data),
        source_format=lss.FORMAT,
        source_json=raw,
    )
    db.add(character)
    await db.flush()
    # Отчёт - в ответе тому, кто импортировал (reply), а не в рассылке листа.
    return "character.created", {"character": character.to_dict(), "report": report}


async def character_reimport(db: AsyncSession, campaign: Campaign, actor: Actor, payload: dict):
    """Заново прогнать сохранённый исходник через текущий адаптер.

    Нужно, когда адаптер поменялся. Значения из файла заменяются, вписанное
    игроком сверх файла остаётся (lss.merge_reimport). Имя не трогаем: его
    могли сменить уже после импорта.
    """
    character = await _own_character(db, campaign, actor, payload.get("id"))
    if character.source_format != lss.FORMAT or not character.source_json:
        raise CommandError("этот лист не импортирован из LSS")
    _, data, _ = _parse_lss(character.source_json)
    # Слияние - в адаптере: что считать своим, знает формат, а не ядро.
    character.data_json = sheet_data.dump(lss.merge_reimport(json.loads(character.data_json or "{}"), data))
    character.updated_at = datetime.now(timezone.utc)
    await db.flush()
    return "character.saved", {"character": character.to_dict()}


async def character_delete(db: AsyncSession, campaign: Campaign, actor: Actor, payload: dict):
    character = await _own_character(db, campaign, actor, payload.get("id"))
    if (await db.execute(select(Token.id).outerjoin(Scene, Scene.id == Token.scene_id).where(
            Token.character_id == character.id, Scene.id.is_(None) | (Scene.campaign_id != campaign.id)).limit(1))).first():
        raise CommandError("повреждена принадлежность токена")
    acl_ids = await assert_character_deletion_integrity(db, campaign, character)
    before_audience = await character_audience_map(db, campaign.id, character)
    owner_id = character.owner_id
    await cleanup_character_access(db, campaign, character, acl_ids)
    # Токены остаются, просто без листа. FK в SQLite не включены - явно.
    await db.execute(update(Token).where(Token.character_id == character.id, Token.scene_id.in_(select(Scene.id).where(Scene.campaign_id == campaign.id))).values(character_id=None, hp=None, state_json=None))
    await db.delete(character)
    await db.flush()
    return "character.deleted", {"id": character.id, "owner_id": owner_id, "__audience": sorted(before_audience.keys())}


async def acl_set(db: AsyncSession, campaign: Campaign, actor: Actor, payload: dict):
    from .campaign_context import CampaignContext
    from .media_access import can_share_media

    character, before, after = await set_character_acl(
        db,
        campaign,
        actor,
        object_kind=payload.get("object_kind"),
        object_id=payload.get("object_id"),
        mode=payload.get("mode"),
        user_ids=payload.get("user_ids"),
    )
    if payload.get("mode") != "gm_only":
        ctx = CampaignContext(actor, campaign.id, actor.generation, campaign.active_scene_id)
        if not await can_share_media(db, ctx, character):
            raise CommandError("вложения листа недоступны для предоставления доступа")
    gm_access = after.get(actor.id)
    access_dto = {
        "mode": gm_access.acl_mode if gm_access else "gm_only",
        "user_ids": list(gm_access.selected_user_ids) if gm_access else [],
        "revision": gm_access.acl_revision if gm_access else 1,
    }
    return "acl.updated", {
        "object_kind": "character",
        "object_id": character.id,
        "access": access_dto,
        "__character_id": character.id,
        "__before": before,
        "__after": after,
    }


async def grant_create(db: AsyncSession, campaign: Campaign, actor: Actor, payload: dict):
    from .campaign_context import CampaignContext
    from .media_access import can_share_media

    if payload.get("grant_kind") != "object_temp":
        return await create_gameplay_grant(db, campaign, actor, payload)
    grant, character, before, after = await create_object_temp_grant(
        db,
        campaign,
        actor,
        user_id=payload.get("user_id"),
        grant_kind=payload.get("grant_kind"),
        target_kind=payload.get("target_kind"),
        target_id=payload.get("target_id"),
        expires_in_seconds=payload.get("expires_in_seconds"),
    )
    ctx = CampaignContext(actor, campaign.id, actor.generation, campaign.active_scene_id)
    if not await can_share_media(db, ctx, character):
        raise CommandError("вложения листа недоступны для временного доступа")
    return "grant.created", {
        "grant": {
            "id": grant.id,
            "user_id": grant.user_id,
            "grant_kind": grant.grant_kind,
            "target_kind": grant.target_kind,
            "target_id": grant.target_id,
            "expires_at": grant.expires_at.isoformat() if grant.expires_at else None,
        },
        "__character_id": character.id,
        "__before": before,
        "__after": after,
    }


async def grant_revoke(db: AsyncSession, campaign: Campaign, actor: Actor, payload: dict):
    from .access_policy import _assert_grants_integrity, _now_utc
    from .models import AccessGrant
    _require_gm(actor, "гранты отзывает только ГМ")
    row = await db.get(AccessGrant, payload.get("grant_id")) if isinstance(payload.get("grant_id"), str) else None
    if row is not None and row.campaign_id == campaign.id and row.grant_kind in {"companion_once", "class_entitlement"}:
        await _assert_grants_integrity(db, campaign, AccessGrant.id == row.id)
        if row.revoked_at is None:
            row.revoked_at = _now_utc()
        await db.flush()
        return "grant.revoked", {"id": row.id}
    grant, character, before, after = await revoke_object_temp_grant(
        db,
        campaign,
        actor,
        grant_id=payload.get("grant_id"),
    )
    return "grant.revoked", {
        "id": grant.id,
        "__character_id": character.id,
        "__before": before,
        "__after": after,
    }


# --- пинг: не состояние сцены ---------------------------------------------
#
# Кольцо на карте, чтобы показать место. Ничего не меняет: без seq, без
# базы, при переподключении не повторяется. Поэтому не в HANDLERS (те
# увеличивают seq), а отдельно - main рассылает результат всем в сцене.

PING_INTERVAL = 0.7  # не чаще раза в 700 мс на пользователя, лишнее - молча мимо
PING_COLORS = ["#f0b14a", "#6fa8dc", "#7fb37a", "#c75c5c", "#b38fd6", "#4fa3a5", "#d98e48", "#c46fb0"]
_last_ping: OrderedDict[tuple[str, int, str], float] = OrderedDict()
MAX_PING_ENTRIES = 1024


def clear_ping_state(campaign_id: str):
    for key in list(_last_ping):
        if key[0] == campaign_id:
            del _last_ping[key]



def ping(scene: Scene, actor: Actor, payload: dict, now: float | None = None) -> dict | None:
    """{x, y} -> сообщение для всех в сцене или None (слишком часто)."""
    x = _clamp(_num(payload, "x"), 0, scene.width)
    y = _clamp(_num(payload, "y"), 0, scene.height)
    now = time.monotonic() if now is None else now
    key = (actor.campaign_id, actor.generation, actor.id)
    for expired in [k for k, t in _last_ping.items() if now - t >= PING_INTERVAL]:
        del _last_ping[expired]
    if key in _last_ping:
        return None
    if len(_last_ping) >= MAX_PING_ENTRIES:
        return None
    _last_ping[key] = now
    # Цвет - от id пользователя: у каждого свой и не меняется между пингами.
    color = PING_COLORS[int(hashlib.sha1(actor.id.encode()).hexdigest(), 16) % len(PING_COLORS)]
    return {"type": "ping", "x": x, "y": y, "author": actor.name, "color": color}


EPHEMERAL = {"ping": ping}


async def character_transfer_ownership(db: AsyncSession, campaign: Campaign, actor: Actor, payload: dict):
    _require_gm(actor, "владельца меняет только ГМ")
    scope = payload.get("token_scope", "owned_by_previous")
    if scope not in ("owned_by_previous", "none") or "owner_id" not in payload:
        raise CommandError("неверный token_scope или owner_id")
    character = await _own_character(db, campaign, actor, payload.get("id"))
    await assert_character_deletion_integrity(db, campaign, character)
    if payload["owner_id"] is not None and not isinstance(payload["owner_id"], str):
        raise CommandError("неверный owner_id")
    owner = await _campaign_user(db, campaign.id, payload["owner_id"])
    from .campaign_context import scene_links_valid
    # Validate every linked row before writing, including other scenes/owners.
    links = (await db.execute(select(Token, Scene).outerjoin(Scene, Scene.id == Token.scene_id).where(Token.character_id == character.id))).all()
    checked_scenes = set()
    for token, scene in links:
        if scene is None or scene.campaign_id != campaign.id:
            raise CommandError("повреждена принадлежность токена")
        await _campaign_user(db, campaign.id, token.owner_id)
        if scene.id not in checked_scenes:
            if not await scene_links_valid(db, scene):
                raise CommandError("повреждены связи сцены")
            checked_scenes.add(scene.id)
    before = await character_audience_map(db, campaign.id, character)
    previous = character.owner_id
    character.owner_id = owner
    if scope == "owned_by_previous":
        for token, _ in links:
            if token.owner_id == previous:
                token.owner_id = owner if owner is not None else actor.id
    # Refresh only metadata, without sorting, rolling, advancing or recreating.
    for scene in {scene.id: scene for _, scene in links}.values():
        if scene.combat_json:
            combat = _combat(scene)
            await _refresh_entries(db, combat)
            scene.combat_json = json.dumps(combat, ensure_ascii=False)
    await db.flush()
    after = await character_audience_map(db, campaign.id, character)
    return "character.ownership_transferred", {"__character_id": character.id, "__before": before, "__after": after}


async def scene_lighting(db, scene, actor, payload):
    from .persisted_lighting import mutate
    return await mutate(db,scene,actor,payload)


HANDLERS = {
    "scene.lighting": scene_lighting,
    "token.add": token_add,
    "token.move": token_move,
    "token.update": token_update,
    "token.state": token_state,
    "token.remove": token_remove,
    "wall.add": wall_add,
    "wall.update": wall_update,
    "wall.remove": wall_remove,
    "wall.door": wall_door,
    "fog.cover": fog_cover,
    "fog.reveal": fog_reveal,
    "fog.cover_all": fog_cover_all,
    "fog.clear": fog_clear,
    "fog.undo": fog_undo,
    "scene.update": scene_update,
    "combat.add": combat_add,
    "combat.set": combat_set,
    "combat.roll": combat_roll,
    "combat.remove": combat_remove,
    "combat.next": combat_next,
    "combat.end": combat_end,
}

CAMPAIGN_HANDLERS = {
    "chat.say": chat_say,
    "dice.roll": dice_roll,
    "folder.create": folder_create,
    "folder.rename": folder_rename,
    "folder.delete": folder_delete,
    "scene.move": scene_move,
    "scene.create": scene_create,
    "scene.activate": scene_activate,
    "scene.rename": scene_rename,
    "scene.delete": scene_delete,
    "invite.create": invite_create,
    "invite.shared": invite_shared,
    "invite.pause": invite_pause,
    "invite.revoke": invite_revoke,
    "player.delete": player_delete,
    "character.create": character_create,
    "character.from_srd": character_from_srd,
    "character.update": character_update,
    "character.list": character_list,
    "character.counter": character_counter,
    "character.copy": character_copy,
    "character.delete": character_delete,
    "character.import": character_import,
    "character.reimport": character_reimport,
    "acl.set": acl_set,
    "permission.set": set_permission,
    "character.transfer_ownership": character_transfer_ownership,
    "grant.create": grant_create,
    "grant.revoke": grant_revoke,
}
