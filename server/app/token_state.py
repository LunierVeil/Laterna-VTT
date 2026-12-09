"""Pure domain rules and persistence codec for per-token mob/NPC combat state.

Each placed mob/NPC token owns independent combat state (temp_hp, remaining
resources, remaining spell slots) stored in Token.state_json while sharing
template definitions and maximums from Character.data_json.

Rules follow D&D 5e (2014):
- Damage is absorbed by temp_hp first, then reduces hp (never below 0 for
  non-negative HP, never artificially snapping hp > max down to max).
- Normal healing never restores temp_hp, caps at effective max HP, and is a
  no-op when current hp is already at or above max.
- Temp HP never stacks; "grant" keeps max(current, amount) as convenient
  default, while "set" allows explicit replacement or clearing to 0.
- Rest restores matching template resources/slots up to their template max
  without lowering values already above max; "recharge" is never auto-restored.
"""

from __future__ import annotations

import json
import re

from .command_support import CommandError, HP_LIMIT

STATE_VERSION = 1
MAX_TOKEN_STATE_BYTES = 16_384
MAX_TOKEN_RESOURCES = 100
MAX_RESOURCE_VALUE = 9_999
MAX_SLOT_VALUE = 99

REST_KINDS = frozenset({"turn", "short", "long"})
VALID_RESOURCE_RESTS = frozenset({"", "turn", "recharge", "short", "long"})

_STATE_KEYS = frozenset({"v", "temp_hp", "resources", "slots"})
_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")
_SLOT_LEVELS = frozenset(str(level) for level in range(1, 10))


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _require_int(value: object, name: str, lo: int, hi: int) -> int:
    if not _is_int(value):
        raise CommandError(f"поле {name} должно быть целым числом")
    assert isinstance(value, int)
    if value < lo or value > hi:
        raise CommandError(f"поле {name} вне допустимого диапазона ({lo}..{hi})")
    return value


def _validate_state_dict(obj: object) -> dict | None:
    if not isinstance(obj, dict) or obj.keys() != _STATE_KEYS:
        return None
    if not _is_int(obj["v"]) or obj["v"] != STATE_VERSION:
        return None
    temp_hp = obj["temp_hp"]
    if not _is_int(temp_hp) or not 0 <= temp_hp <= HP_LIMIT:
        return None
    raw_resources = obj["resources"]
    if not isinstance(raw_resources, dict) or len(raw_resources) > MAX_TOKEN_RESOURCES:
        return None
    resources: dict[str, int] = {}
    for key, val in raw_resources.items():
        if not isinstance(key, str) or not _ID_RE.fullmatch(key):
            return None
        if not _is_int(val) or not 0 <= val <= MAX_RESOURCE_VALUE:
            return None
        resources[key] = val
    raw_slots = obj["slots"]
    if not isinstance(raw_slots, dict) or len(raw_slots) > 9:
        return None
    slots: dict[str, int] = {}
    for key, val in raw_slots.items():
        if not isinstance(key, str) or key not in _SLOT_LEVELS:
            return None
        if not _is_int(val) or not 0 <= val <= MAX_SLOT_VALUE:
            return None
        slots[key] = val
    return {"v": STATE_VERSION, "temp_hp": temp_hp, "resources": resources, "slots": slots}


def parse_stored_state(raw: str | None) -> dict | None:
    """Safely decode Token.state_json for read/wire serialization."""
    if raw is None or not isinstance(raw, str) or len(raw) > MAX_TOKEN_STATE_BYTES * 2:
        return None
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError, RecursionError):
        return None
    return _validate_state_dict(parsed)


def dump_token_state(state: dict) -> str:
    """Validate and serialize canonical v1 token combat state."""
    clean = _validate_state_dict(state)
    if clean is None:
        raise CommandError("некорректное состояние токена")
    encoded = json.dumps(clean, ensure_ascii=False, separators=(",", ":"))
    if len(encoded.encode("utf-8")) > MAX_TOKEN_STATE_BYTES:
        raise CommandError("состояние токена превышает допустимый размер")
    return encoded


def template_max_hp(data: dict) -> int | None:
    hp = data.get("hp")
    value = hp.get("max") if isinstance(hp, dict) else None
    if not _is_int(value):
        return None
    assert isinstance(value, int)
    return max(-HP_LIMIT, min(HP_LIMIT, value))


def effective_max_hp(data: dict) -> int | None:
    value = template_max_hp(data)
    return value if value is not None and value > 0 else None


def template_resources(data: dict) -> dict[str, dict]:
    """Extract trackable ID-bearing resource definitions from mob template data.

    Legacy ID-less resource entries are safely skipped so old sheets never
    crash token initialization or combat state operations.
    """
    raw = data.get("resources")
    if not isinstance(raw, list):
        return {}
    result: dict[str, dict] = {}
    for item in raw:
        if not isinstance(item, dict):
            continue
        rid = item.get("id")
        if not isinstance(rid, str) or not _ID_RE.fullmatch(rid) or rid in result:
            continue
        max_val = item.get("max")
        if not _is_int(max_val) or not 0 <= max_val <= MAX_RESOURCE_VALUE:
            continue
        rest = item.get("rest")
        rest_str = rest if isinstance(rest, str) and rest in VALID_RESOURCE_RESTS else ""
        result[rid] = {"id": rid, "max": max_val, "rest": rest_str}
        if len(result) >= MAX_TOKEN_RESOURCES:
            break
    return result


def template_slots(data: dict) -> dict[str, int]:
    """Extract defined spell slot totals (levels 1..9) from mob template data."""
    raw = data.get("slots")
    if not isinstance(raw, dict):
        return {}
    result: dict[str, int] = {}
    for level in sorted(_SLOT_LEVELS, key=int):
        entry = raw.get(level)
        if not isinstance(entry, dict):
            continue
        total = entry.get("total")
        if _is_int(total) and 0 <= total <= MAX_SLOT_VALUE:
            result[level] = total
    return result


def initial_token_state(data: dict) -> dict:
    """Create a fresh per-token combat state snapshot from a mob template."""
    resources = {rid: meta["max"] for rid, meta in template_resources(data).items()}
    slots = template_slots(data)
    return {"v": STATE_VERSION, "temp_hp": 0, "resources": resources, "slots": slots}


def load_token_state(raw: str | None, data: dict) -> dict:
    """Load persisted state, or initialize lazily for migrated tokens with NULL state_json."""
    if raw is None:
        return initial_token_state(data)
    parsed = parse_stored_state(raw)
    if parsed is None:
        raise CommandError("повреждённое состояние токена")
    return parsed


def prune_token_state(state: dict, data: dict) -> dict:
    """Drop orphan resource IDs and slot levels removed from the mob template."""
    valid_res = template_resources(data)
    valid_slots = template_slots(data)
    resources = {k: v for k, v in state["resources"].items() if k in valid_res}
    slots = {k: v for k, v in state["slots"].items() if k in valid_slots}
    return {"v": STATE_VERSION, "temp_hp": state["temp_hp"], "resources": resources, "slots": slots}


def apply_damage(hp: int | None, state: dict, data: dict, amount: object) -> tuple[int | None, dict]:
    dmg = _require_int(amount, "amount", 1, HP_LIMIT)
    clean = prune_token_state(state, data)
    temp_hp = clean["temp_hp"]
    absorbed = min(temp_hp, dmg)
    new_temp = temp_hp - absorbed
    remaining = dmg - absorbed
    if remaining == 0:
        return hp, {**clean, "temp_hp": new_temp}

    cap = effective_max_hp(data)
    if hp is None:
        if cap is None:
            raise CommandError("у токена не заданы хиты")
        base = cap
    else:
        base = hp
    if base >= 0:
        new_hp = max(0, base - remaining)
    else:
        # Preserve legacy negative HP semantics without jumping upward to 0.
        new_hp = max(-HP_LIMIT, base - remaining)
    return new_hp, {**clean, "temp_hp": new_temp}


def apply_heal(hp: int | None, state: dict, data: dict, amount: object) -> tuple[int | None, dict]:
    heal = _require_int(amount, "amount", 1, HP_LIMIT)
    clean = prune_token_state(state, data)
    cap = effective_max_hp(data)
    if hp is None:
        if cap is None:
            raise CommandError("у токена не заданы хиты")
        return cap, clean
    if cap is not None:
        if hp >= cap:
            return hp, clean
        return min(cap, max(0, hp) + heal), clean
    return min(HP_LIMIT, max(0, hp) + heal), clean


def apply_temp_hp(hp: int | None, state: dict, data: dict, amount: object, *, mode: object = "grant") -> tuple[int | None, dict]:
    val = _require_int(amount, "amount", 0, HP_LIMIT)
    if mode not in ("grant", "set"):
        raise CommandError("режим temp_hp должен быть grant или set")
    clean = prune_token_state(state, data)
    new_temp = max(clean["temp_hp"], val) if mode == "grant" else val
    return hp, {**clean, "temp_hp": new_temp}


def apply_resource(hp: int | None, state: dict, data: dict, resource_id: object, *,
                   delta: object = None, value: object = None) -> tuple[int | None, dict]:
    if (delta is None) == (value is None):
        raise CommandError("укажите ровно одно из полей: delta или value")
    if not isinstance(resource_id, str) or not _ID_RE.fullmatch(resource_id):
        raise CommandError("некорректный id ресурса")
    defs = template_resources(data)
    if resource_id not in defs:
        raise CommandError("ресурс не найден в шаблоне")
    clean = prune_token_state(state, data)
    res_max = defs[resource_id]["max"]
    current = clean["resources"].get(resource_id, res_max)
    if delta is not None:
        step = _require_int(delta, "delta", -100, 100)
        if step < 0:
            nxt = max(0, current + step)
        elif step > 0:
            nxt = current if current >= res_max else min(res_max, current + step)
        else:
            nxt = current
    else:
        nxt = _require_int(value, "value", 0, MAX_RESOURCE_VALUE)
        if nxt > res_max:
            raise CommandError(f"значение ресурса не может превышать максимум шаблона ({res_max})")
    return hp, {**clean, "resources": {**clean["resources"], resource_id: nxt}}


def apply_slot(hp: int | None, state: dict, data: dict, level: object, *,
               delta: object = None, value: object = None) -> tuple[int | None, dict]:
    if (delta is None) == (value is None):
        raise CommandError("укажите ровно одно из полей: delta или value")
    lvl = _require_int(level, "level", 1, 9)
    key = str(lvl)
    defs = template_slots(data)
    if key not in defs:
        raise CommandError("ячейки этого круга не заданы в шаблоне")
    clean = prune_token_state(state, data)
    slot_max = defs[key]
    current = clean["slots"].get(key, slot_max)
    if delta is not None:
        step = _require_int(delta, "delta", -20, 20)
        if step < 0:
            nxt = max(0, current + step)
        elif step > 0:
            nxt = current if current >= slot_max else min(slot_max, current + step)
        else:
            nxt = current
    else:
        nxt = _require_int(value, "value", 0, MAX_SLOT_VALUE)
        if nxt > slot_max:
            raise CommandError(f"значение ячеек не может превышать максимум шаблона ({slot_max})")
    return hp, {**clean, "slots": {**clean["slots"], key: nxt}}


def apply_rest(hp: int | None, state: dict, data: dict, rest_kinds: object, *,
               clear_temp_hp: object = None) -> tuple[int | None, dict]:
    if not isinstance(rest_kinds, list) or not rest_kinds or len(rest_kinds) > len(REST_KINDS):
        raise CommandError("укажите непустой список rest_kinds (до 3 значений)")
    kinds: set[str] = set()
    for kind in rest_kinds:
        if not isinstance(kind, str) or kind not in REST_KINDS:
            raise CommandError("допустимые виды отдыха: turn, short, long")
        kinds.add(kind)
    if clear_temp_hp is not None and not isinstance(clear_temp_hp, bool):
        raise CommandError("clear_temp_hp должен быть boolean")

    clean = prune_token_state(state, data)
    restore_kinds = set(kinds)
    if "long" in kinds:
        restore_kinds.update({"turn", "short", "long"})

    defs = template_resources(data)
    new_resources = dict(clean["resources"])
    for rid, meta in defs.items():
        if meta["rest"] in restore_kinds:
            current = new_resources.get(rid, meta["max"])
            new_resources[rid] = meta["max"] if current < meta["max"] else current

    new_slots = dict(clean["slots"])
    if "long" in kinds:
        for lvl, total in template_slots(data).items():
            current = new_slots.get(lvl, total)
            new_slots[lvl] = total if current < total else current

    new_hp = hp
    if "long" in kinds:
        cap = effective_max_hp(data)
        if new_hp is not None and cap is not None and new_hp < cap:
            new_hp = cap

    should_clear_temp = (True if "long" in kinds else False) if clear_temp_hp is None else clear_temp_hp
    new_temp = 0 if should_clear_temp else clean["temp_hp"]

    return new_hp, {"v": STATE_VERSION, "temp_hp": new_temp, "resources": new_resources, "slots": new_slots}
