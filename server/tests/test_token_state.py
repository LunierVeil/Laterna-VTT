"""Unit tests for per-token mob/NPC combat state rules (D&D 5e 2014)."""

from __future__ import annotations

import json

import pytest

from app.command_support import CommandError, HP_LIMIT
from app.token_state import (
    MAX_RESOURCE_VALUE,
    MAX_SLOT_VALUE,
    MAX_TOKEN_RESOURCES,
    STATE_VERSION,
    apply_damage,
    apply_heal,
    apply_resource,
    apply_rest,
    apply_slot,
    apply_temp_hp,
    dump_token_state,
    initial_token_state,
    load_token_state,
    parse_stored_state,
    prune_token_state,
)


def _mob_template(**overrides) -> dict:
    base = {
        "hp": {"max": 20},
        "resources": [
            {"id": "res-turn", "name": "Legendary", "max": 3, "rest": "turn"},
            {"id": "res-short", "name": "Action Surge", "max": 1, "rest": "short"},
            {"id": "res-long", "name": "Innate", "max": 2, "rest": "long"},
            {"id": "res-recharge", "name": "Breath", "max": 1, "rest": "recharge"},
            {"id": "res-manual", "name": "Manual", "max": 4, "rest": ""},
        ],
        "slots": {"1": {"total": 4}, "3": {"total": 2}},
    }
    base.update(overrides)
    return base


def test_initial_snapshot_and_codec_round_trip():
    data = _mob_template()
    state = initial_token_state(data)
    assert state == {
        "v": STATE_VERSION,
        "temp_hp": 0,
        "resources": {
            "res-turn": 3,
            "res-short": 1,
            "res-long": 2,
            "res-recharge": 1,
            "res-manual": 4,
        },
        "slots": {"1": 4, "3": 2},
    }
    encoded = dump_token_state(state)
    assert parse_stored_state(encoded) == state
    assert parse_stored_state(None) is None
    assert load_token_state(None, data) == state


def test_legacy_idless_and_nonlist_resources_are_safely_skipped():
    data = {
        "hp": {"max": 10},
        "resources": [
            {"name": "Old Counter Without ID", "max": 3},
            {"id": "valid-1", "name": "Valid", "max": 2, "rest": "short"},
            "not-a-dict",
            {"id": "bad id!", "name": "Bad", "max": 1},
            {"id": "bool-max", "name": "Bool", "max": True},
        ],
    }
    state = initial_token_state(data)
    assert state["resources"] == {"valid-1": 2}
    assert initial_token_state({"resources": {"legacy_dict": 3}})["resources"] == {}


@pytest.mark.parametrize("bad_raw", [
    "{not json",
    "[]",
    json.dumps({"v": 2, "temp_hp": 0, "resources": {}, "slots": {}}),
    json.dumps({"v": 1, "temp_hp": -1, "resources": {}, "slots": {}}),
    json.dumps({"v": 1, "temp_hp": True, "resources": {}, "slots": {}}),
    json.dumps({"v": 1, "temp_hp": 0, "resources": {}, "slots": {}, "extra": 1}),
    json.dumps({"v": 1, "temp_hp": 0, "resources": {"bad id": 1}, "slots": {}}),
    json.dumps({"v": 1, "temp_hp": 0, "resources": {"ok": -1}, "slots": {}}),
    json.dumps({"v": 1, "temp_hp": 0, "resources": {}, "slots": {"0": 1}}),
    json.dumps({"v": 1, "temp_hp": 0, "resources": {}, "slots": {"10": 1}}),
    json.dumps({"v": 1, "temp_hp": 0, "resources": {f"r-{i}": 1 for i in range(MAX_TOKEN_RESOURCES + 1)}, "slots": {}}),
])
def test_malformed_stored_state_rejected(bad_raw):
    assert parse_stored_state(bad_raw) is None
    with pytest.raises(CommandError):
        load_token_state(bad_raw, _mob_template())


def test_dump_enforces_size_limit():
    # 100 entries with 64-char IDs stay within 16KB; verify limit enforcement via monkeypatch.
    huge = {"v": 1, "temp_hp": 0, "resources": {f"{'a' * 60}{i:04d}": 9999 for i in range(100)}, "slots": {}}
    assert len(dump_token_state(huge).encode()) <= 16_384
    too_many = {"v": 1, "temp_hp": 0, "resources": {f"r{i}": 1 for i in range(101)}, "slots": {}}
    with pytest.raises(CommandError):
        dump_token_state(too_many)


def test_damage_absorbs_temp_hp_first_and_respects_edge_cases():
    data = _mob_template(hp={"max": 20})
    state = {"v": 1, "temp_hp": 10, "resources": {}, "slots": {}}

    # Absorbed completely by temp_hp
    hp, state = apply_damage(20, state, data, 4)
    assert hp == 20 and state["temp_hp"] == 6

    # Spills over temp_hp into main hp
    hp, state = apply_damage(hp, state, data, 11)
    assert hp == 15 and state["temp_hp"] == 0

    # Clamps at 0 for non-negative HP
    hp, state = apply_damage(hp, state, data, 50)
    assert hp == 0 and state["temp_hp"] == 0

    # When current hp > reduced template max, damage does NOT artificially snap to max
    lowered = _mob_template(hp={"max": 10})
    hp, _ = apply_damage(18, state, lowered, 1)
    assert hp == 17

    # Legacy negative HP never jumps upward to 0
    hp, _ = apply_damage(-5, state, data, 3)
    assert hp == -8

    # hp=None with positive template max initializes from max
    hp, _ = apply_damage(None, state, data, 7)
    assert hp == 13

    # hp=None without positive max: temp_hp absorbs if sufficient, otherwise CommandError
    no_max = _mob_template(hp={})
    hp, st = apply_damage(None, {"v": 1, "temp_hp": 5, "resources": {}, "slots": {}}, no_max, 5)
    assert hp is None and st["temp_hp"] == 0
    with pytest.raises(CommandError):
        apply_damage(None, st, no_max, 1)

    for bad in (0, -5, True, 1.5, "5", HP_LIMIT + 1, None):
        with pytest.raises(CommandError):
            apply_damage(10, state, data, bad)


def test_heal_rules_cap_at_max_never_restore_temp_hp_and_noop_above_max():
    data = _mob_template(hp={"max": 20})
    state = {"v": 1, "temp_hp": 4, "resources": {}, "slots": {}}

    # Normal heal capped at max, temp_hp untouched
    hp, st = apply_heal(15, state, data, 10)
    assert hp == 20 and st["temp_hp"] == 4

    # When current hp > lowered max, healing is a strict no-op (never reduces hp!)
    lowered = _mob_template(hp={"max": 10})
    hp, st = apply_heal(18, state, lowered, 5)
    assert hp == 18 and st["temp_hp"] == 4

    # Healing from legacy negative HP starts at 0 per D&D 5e 2014
    hp, _ = apply_heal(-5, state, data, 4)
    assert hp == 4

    # hp=None with positive max heals to max; without positive max errors
    hp, _ = apply_heal(None, state, data, 3)
    assert hp == 20
    with pytest.raises(CommandError):
        apply_heal(None, state, _mob_template(hp={"max": 0}), 3)

    # Without positive max, existing hp heals without capping at 0
    hp, _ = apply_heal(5, state, _mob_template(hp={}), 4)
    assert hp == 9


def test_temp_hp_grant_vs_set_modes():
    data = _mob_template()
    state = {"v": 1, "temp_hp": 0, "resources": {}, "slots": {}}

    # Grant defaults to non-stacking max(current, amount)
    _, state = apply_temp_hp(20, state, data, 8, mode="grant")
    assert state["temp_hp"] == 8
    _, state = apply_temp_hp(20, state, data, 5, mode="grant")
    assert state["temp_hp"] == 8
    _, state = apply_temp_hp(20, state, data, 12, mode="grant")
    assert state["temp_hp"] == 12

    # Set allows explicit replacement with smaller value or clearing to 0
    _, state = apply_temp_hp(20, state, data, 6, mode="set")
    assert state["temp_hp"] == 6
    _, state = apply_temp_hp(20, state, data, 0, mode="set")
    assert state["temp_hp"] == 0

    with pytest.raises(CommandError):
        apply_temp_hp(20, state, data, 5, mode="stack")
    with pytest.raises(CommandError):
        apply_temp_hp(20, state, data, -1, mode="set")


def test_resources_slots_lazy_init_and_orphan_pruning():
    data = _mob_template()
    state = {"v": 1, "temp_hp": 0, "resources": {"orphan-res": 2}, "slots": {"9": 1}}

    # Lazy init for template resource + automatic pruning of orphan-res and slot 9
    _, state = apply_resource(20, state, data, "res-turn", delta=-1)
    assert state["resources"] == {"res-turn": 2}
    assert state["slots"] == {}

    # Boundary absolute sets within 0..template_max
    _, state = apply_resource(20, state, data, "res-turn", value=3)
    assert state["resources"]["res-turn"] == 3
    _, state = apply_resource(20, state, data, "res-turn", delta=1)
    assert state["resources"]["res-turn"] == 3
    _, state = apply_resource(20, state, data, "res-turn", delta=-1)
    assert state["resources"]["res-turn"] == 2
    _, state = apply_resource(20, state, data, "res-turn", delta=-10)
    assert state["resources"]["res-turn"] == 0
    _, state = apply_resource(20, state, data, "res-turn", value=0)
    assert state["resources"]["res-turn"] == 0

    # Slots lazy init + bounds within 0..template_max
    _, state = apply_slot(20, state, data, 1, delta=-1)
    assert state["slots"]["1"] == 3
    _, state = apply_slot(20, state, data, 1, value=4)
    assert state["slots"]["1"] == 4
    _, state = apply_slot(20, state, data, 1, value=0)
    assert state["slots"]["1"] == 0

    # Validation errors (including PB21-B1-F02: value > template_max rejected)
    with pytest.raises(CommandError):
        apply_resource(20, state, data, "missing", delta=-1)
    with pytest.raises(CommandError):
        apply_resource(20, state, data, "res-turn", delta=-1, value=1)
    with pytest.raises(CommandError):
        apply_resource(20, state, data, "res-turn")
    with pytest.raises(CommandError):
        apply_resource(20, state, data, "res-turn", value=4)
    with pytest.raises(CommandError):
        apply_resource(20, state, data, "res-turn", value=-1)
    with pytest.raises(CommandError):
        apply_resource(20, state, data, "res-turn", value=MAX_RESOURCE_VALUE + 1)
    with pytest.raises(CommandError):
        apply_slot(20, state, data, 1, value=5)
    with pytest.raises(CommandError):
        apply_slot(20, state, data, 1, value=MAX_SLOT_VALUE)
    with pytest.raises(CommandError):
        apply_slot(20, state, data, 1, value=-1)
    with pytest.raises(CommandError):
        apply_slot(20, state, data, 2, delta=-1)  # not defined in template
    with pytest.raises(CommandError):
        apply_slot(20, state, data, 0, delta=-1)
    with pytest.raises(CommandError):
        apply_slot(20, state, data, True, delta=-1)


def test_pb21_b1_f02_absolute_counter_bounds_and_existing_over_max():
    # Template maxes lowered from 5 -> 3 (resource) and 6 -> 4 (slot 1), plus zero-max boundary
    data = _mob_template(
        resources=[
            {"id": "res-turn", "name": "Legendary", "max": 3, "rest": "turn"},
            {"id": "res-zero", "name": "Disabled", "max": 0, "rest": "long"},
        ],
        slots={"1": {"total": 4}, "2": {"total": 0}},
    )
    # Pre-existing instance state holds over-max counts saved before template max was reduced
    state = {"v": 1, "temp_hp": 4, "resources": {"res-turn": 5}, "slots": {"1": 6}}

    # Zero-max boundary: value=0 allowed, value=1 rejected, delta=+1 is no-op
    _, state = apply_resource(20, state, data, "res-zero", value=0)
    assert state["resources"]["res-zero"] == 0
    _, state = apply_resource(20, state, data, "res-zero", delta=1)
    assert state["resources"]["res-zero"] == 0
    with pytest.raises(CommandError):
        apply_resource(20, state, data, "res-zero", value=1)
    _, state = apply_slot(20, state, data, 2, value=0)
    assert state["slots"]["2"] == 0
    with pytest.raises(CommandError):
        apply_slot(20, state, data, 2, value=1)

    # Damage/heal/rest/replenish/spend preserve existing over-max without unexpected reset
    hp, state = apply_damage(20, state, data, 2)
    assert (hp, state["temp_hp"], state["resources"]["res-turn"], state["slots"]["1"]) == (20, 2, 5, 6)
    _, state = apply_resource(20, state, data, "res-turn", delta=1)
    assert state["resources"]["res-turn"] == 5
    _, state = apply_slot(20, state, data, 1, delta=1)
    assert state["slots"]["1"] == 6
    _, state = apply_rest(20, state, data, ["long"], clear_temp_hp=False)
    assert state["resources"]["res-turn"] == 5
    assert state["slots"]["1"] == 6

    # Spend reduces normally by 1 without snapping down to template max
    _, state = apply_resource(20, state, data, "res-turn", delta=-1)
    assert state["resources"]["res-turn"] == 4
    _, state = apply_slot(20, state, data, 1, delta=-1)
    assert state["slots"]["1"] == 5

    # Absolute value still cannot set any value above current template max
    with pytest.raises(CommandError):
        apply_resource(20, state, data, "res-turn", value=4)
    with pytest.raises(CommandError):
        apply_slot(20, state, data, 1, value=5)

    # Absolute value within 0..template_max succeeds
    _, state = apply_resource(20, state, data, "res-turn", value=3)
    assert state["resources"]["res-turn"] == 3
    _, state = apply_slot(20, state, data, 1, value=4)
    assert state["slots"]["1"] == 4


def test_rest_semantics_and_never_auto_restores_recharge():
    data = _mob_template(hp={"max": 20})
    spent = {
        "v": 1,
        "temp_hp": 7,
        "resources": {
            "res-turn": 0,
            "res-short": 0,
            "res-long": 0,
            "res-recharge": 0,
            "res-manual": 1,
            "deleted-orphan": 2,
        },
        "slots": {"1": 1, "3": 0, "5": 1},
    }

    # Turn rest: only "turn" resources restored, orphan pruned, temp_hp & hp untouched
    hp, after_turn = apply_rest(11, spent, data, ["turn"])
    assert hp == 11
    assert after_turn["temp_hp"] == 7
    assert after_turn["resources"] == {
        "res-turn": 3, "res-short": 0, "res-long": 0, "res-recharge": 0, "res-manual": 1,
    }
    assert after_turn["slots"] == {"1": 1, "3": 0}

    # Short rest: only "short" restored, never "recharge", never temp_hp
    hp, after_short = apply_rest(11, spent, data, ["short"])
    assert hp == 11 and after_short["temp_hp"] == 7
    assert after_short["resources"]["res-short"] == 1
    assert after_short["resources"]["res-turn"] == 0
    assert after_short["resources"]["res-long"] == 0
    assert after_short["resources"]["res-recharge"] == 0

    # Long rest default: restores turn/short/long resources, slots, hp -> max, clears temp_hp; NEVER recharge!
    hp, after_long = apply_rest(11, spent, data, ["long"])
    assert hp == 20 and after_long["temp_hp"] == 0
    assert after_long["resources"] == {
        "res-turn": 3, "res-short": 1, "res-long": 2, "res-recharge": 0, "res-manual": 1,
    }
    assert after_long["slots"] == {"1": 4, "3": 2}

    # Long rest with explicit clear_temp_hp=False retains temp_hp; hp > max is NOT reduced
    hp_over, after_exc = apply_rest(25, spent, data, ["long"], clear_temp_hp=False)
    assert hp_over == 25 and after_exc["temp_hp"] == 7

    # "recharge" is explicitly rejected as a rest kind
    for bad in ([], ["recharge"], ["long", "recharge"], "long", [1]):
        with pytest.raises(CommandError):
            apply_rest(11, spent, data, bad)
    with pytest.raises(CommandError):
        apply_rest(11, spent, data, ["long"], clear_temp_hp="no")

    assert prune_token_state(spent, data)["resources"].get("deleted-orphan") is None


def test_defensive_bounds_for_huge_max_hp_rest_kinds_and_nested_json():
    # Pathological huge hp.max is clamped to HP_LIMIT instead of overflowing SQLite
    huge_data = _mob_template(hp={"max": 10**20})
    state = {"v": 1, "temp_hp": 0, "resources": {}, "slots": {}}
    hp, _ = apply_heal(10, state, huge_data, 50)
    assert hp == 60
    hp_init, _ = apply_damage(None, state, huge_data, 1)
    assert hp_init == HP_LIMIT - 1
    hp_rest, _ = apply_rest(10, state, huge_data, ["long"])
    assert hp_rest == HP_LIMIT

    # Oversized rest_kinds list rejected upfront
    with pytest.raises(CommandError):
        apply_rest(10, state, _mob_template(), ["turn"] * 10)

    # Deeply nested / oversized corrupt JSON degrades safely to None without RecursionError
    assert parse_stored_state("[" * 5000 + "]" * 5000) is None
    assert parse_stored_state(" " * 40_000) is None
