"""Integration tests for PB-21B1: lifecycle ACL (B1-G01), visibility/projections (B1-G02),
canonical resources/modifiers (B1-G04), legacy compatibility (B1-G05), concurrency and isolation."""

from __future__ import annotations

import asyncio
import json
import threading

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app import config, handlers
from app.command_support import CommandError
from app.db import Base
from app.models import Campaign, Character, Scene, Token, User
from app.roles import Actor
from app.token_state import MAX_TOKEN_RESOURCES
from .test_handlers import client, gm, recv_until, run, session_headers


@pytest.fixture(scope="module")
def scene_id(client, gm):
    return client.get("/api/campaign", headers=gm).json()["active_scene_id"]


@pytest.fixture(scope="module")
def two_players(client, gm, scene_id):
    users = []
    for idx, name in enumerate(("PB21 Alice", "PB21 Bob")):
        with client.websocket_connect(f"/ws/scene/{scene_id}", headers=gm) as ws:
            ws.receive_json()
            token = run(ws, f"pb21-inv-{idx}", "invite.create", {})["payload"]["token"]
            recv_until(ws, lambda m: m.get("type") == "campaign")
        resp = client.post("/api/invite/accept", json={"token": token, "name": name, "password": "playerpass1"})
        assert resp.status_code == 200
        users.append({"id": resp.json()["id"], "headers": session_headers(client, resp)})
    return users[0], users[1]


def _assert_no_transient_keys(obj: object) -> None:
    if isinstance(obj, dict):
        assert "__char_owner_id" not in obj, f"Transient metadata leaked into wire DTO: {obj}"
        assert "__visibility" not in obj, f"Transient visibility metadata leaked: {obj}"
        for value in obj.values():
            _assert_no_transient_keys(value)
    elif isinstance(obj, list):
        for item in obj:
            _assert_no_transient_keys(item)


def _sync_seq(ws, target_seq: int) -> list[dict]:
    """Drain frames from a TestClient WS until target_seq is observed, checking every frame for leaks."""
    frames: list[dict] = []
    for _ in range(100):
        msg = ws.receive_json()
        _assert_no_transient_keys(msg)
        frames.append(msg)
        if msg.get("type") == "event" and msg.get("seq", 0) >= target_seq:
            return frames
        if msg.get("type") == "snapshot" and msg.get("seq", 0) >= target_seq:
            return frames
    raise AssertionError(f"не дождались seq={target_seq}; получено {len(frames)} кадров")


def test_multi_instance_independence_and_template_edit_preserves_tokens(client, gm, scene_id):
    """Multiple tokens from one mob template keep independent HP, temp_hp, resources and slots."""
    with client.websocket_connect(f"/ws/scene/{scene_id}", headers=gm) as g:
        g.receive_json()
        _run_multi_instance_check(client, gm, g, scene_id)


def _run_multi_instance_check(client, gm, g, scene_id):
    created = run(g, "mi-create", "character.create", {"name": "Дракончик", "system": "mob"})
    mob = created["payload"]["character"]
    recv_until(g, lambda m: m.get("type") == "character" and m["character"]["id"] == mob["id"])
    tokens = []
    try:
        # Setup template HP, resources and slots
        g.send_json({"name": "character.update", "payload": {
            "id": mob["id"],
            "set": {"hp.max": 30, "slots": {"1": {"total": 3}, "2": {"total": 2}}},
        }})
        recv_until(g, lambda m: m.get("type") == "character" and m["character"]["id"] == mob["id"])
        g.send_json({"name": "character.list", "payload": {
            "id": mob["id"], "path": "resources", "op": "add",
            "item": {"name": "Легендарное", "max": 3, "rest": "turn"},
        }})
        ch = recv_until(g, lambda m: m.get("type") == "character" and m["character"]["id"] == mob["id"])["character"]
        res_turn = ch["data"]["resources"][0]["id"]
        g.send_json({"name": "character.list", "payload": {
            "id": mob["id"], "path": "resources", "op": "add",
            "item": {"name": "Дыхание", "max": 1, "rest": "recharge"},
        }})
        ch = recv_until(g, lambda m: m.get("type") == "character" and m["character"]["id"] == mob["id"])["character"]
        res_recharge = ch["data"]["resources"][1]["id"]

        # Place two instances
        t1 = run(g, "mi-t1", "token.add", {"character_id": mob["id"], "x": 100, "y": 100})["payload"]["token"]
        t2 = run(g, "mi-t2", "token.add", {"character_id": mob["id"], "x": 200, "y": 100})["payload"]["token"]
        tokens = [t1["id"], t2["id"]]
        _assert_no_transient_keys(t1)
        assert t1["hp"] == 30 and t2["hp"] == 30
        assert t1["instance_state"] == {
            "v": 1, "temp_hp": 0, "resources": {res_turn: 3, res_recharge: 1}, "slots": {"1": 3, "2": 2},
        }

        # Mutate t1 only: grant temp_hp, damage, spend resource & slot
        assert run(g, "mi-thp", "token.state", {"id": t1["id"], "op": "temp_hp", "amount": 8})["payload"]["token"]["instance_state"]["temp_hp"] == 8
        ev = run(g, "mi-dmg", "token.state", {"id": t1["id"], "op": "damage", "amount": 13})
        assert ev["payload"]["token"]["hp"] == 25 and ev["payload"]["token"]["instance_state"]["temp_hp"] == 0
        assert run(g, "mi-res", "token.state", {"id": t1["id"], "op": "resource", "resource_id": res_turn, "delta": -2})["payload"]["token"]["instance_state"]["resources"][res_turn] == 1
        assert run(g, "mi-rch", "token.state", {"id": t1["id"], "op": "resource", "resource_id": res_recharge, "delta": -1})["payload"]["token"]["instance_state"]["resources"][res_recharge] == 0
        assert run(g, "mi-slot", "token.state", {"id": t1["id"], "op": "slot", "level": 1, "delta": -1})["payload"]["token"]["instance_state"]["slots"]["1"] == 2

        # Lower template hp.max to 15 and edit name -> t1 & t2 must NOT reset!
        g.send_json({"name": "character.update", "payload": {"id": mob["id"], "set": {"hp.max": 15}}})
        recv_until(g, lambda m: m.get("type") == "character" and m["character"]["id"] == mob["id"])

        snap = client.get(f"/api/scenes/{scene_id}", headers=gm).json()
        _assert_no_transient_keys(snap)
        by_id = {t["id"]: t for t in snap["tokens"]}
        assert by_id[t1["id"]]["hp"] == 25
        assert by_id[t2["id"]]["hp"] == 30
        assert by_id[t2["id"]]["instance_state"]["resources"][res_turn] == 3
        assert by_id[t2["id"]]["instance_state"]["slots"]["1"] == 3

        # Healing t1 (25 > reduced max 15) is a no-op; damage 1 drops 25 -> 24 (NOT 15)
        assert run(g, "mi-heal-noop", "token.state", {"id": t1["id"], "op": "heal", "amount": 5})["payload"]["token"]["hp"] == 25
        assert run(g, "mi-dmg-over", "token.state", {"id": t1["id"], "op": "damage", "amount": 1})["payload"]["token"]["hp"] == 24

        # Long rest restores turn resource & slots, preserves recharge=0 and preserves hp=24 (> max 15)
        rested = run(g, "mi-rest", "token.state", {"id": t1["id"], "op": "rest", "rest_kinds": ["long"]})["payload"]["token"]
        assert rested["hp"] == 24
        assert rested["instance_state"]["resources"][res_turn] == 3
        assert rested["instance_state"]["resources"][res_recharge] == 0
        assert rested["instance_state"]["slots"]["1"] == 3
    finally:
        for i, tid in enumerate(tokens):
            run(g, f"mi-rm-{i}", "token.remove", {"id": tid})
        g.send_json({"name": "character.delete", "payload": {"id": mob["id"]}})
        recv_until(g, lambda m: m.get("type") == "character_deleted" and m["id"] == mob["id"])


@pytest.mark.parametrize("experimental_visibility", [False, True])
def test_b1_g01_lifecycle_acl_and_b1_g02_visibility_and_projections(
    client, gm, two_players, scene_id, monkeypatch, experimental_visibility,
):
    """B1-G01 & B1-G02: strict combat ACL (including shared/mismatched/unlink/rebind/combined/remove),
    visibility enforcement under both EXPERIMENTAL_VISIBILITY=False and True, own token in fog,
    hp=None + instance_state redaction, and zero __char_owner_id leak across all wire paths."""
    monkeypatch.setattr(config, "EXPERIMENTAL_VISIBILITY", experimental_visibility)
    alice, bob = two_players

    with (
        client.websocket_connect(f"/ws/scene/{scene_id}", headers=gm) as g,
        client.websocket_connect(f"/ws/scene/{scene_id}", headers=alice["headers"]) as a,
        client.websocket_connect(f"/ws/scene/{scene_id}", headers=bob["headers"]) as b,
    ):
        for ws in (g, a, b):
            _assert_no_transient_keys(ws.receive_json())

        created_chars = []
        created_tokens = []
        fog_cleared = False
        try:
            # 1. GM-owned mob, Alice-owned companion mob, Alice-owned PC
            gm_mob = run(g, "acl-gm-mob", "character.create", {"name": "Орк ГМ", "system": "mob"})["payload"]["character"]
            recv_until(g, lambda m: m.get("type") == "character" and m["character"]["id"] == gm_mob["id"])
            created_chars.append(gm_mob["id"])
            g.send_json({"name": "character.update", "payload": {"id": gm_mob["id"], "set": {"hp.max": 15}}})
            recv_until(g, lambda m: m.get("type") == "character" and m["character"]["id"] == gm_mob["id"])

            alice_pet = run(g, "acl-pet", "character.create", {
                "name": "Волк Алисы", "system": "mob", "owner_id": alice["id"],
            })["payload"]["character"]
            recv_until(g, lambda m: m.get("type") == "character" and m["character"]["id"] == alice_pet["id"])
            recv_until(a, lambda m: m.get("type") == "character" and m["character"]["id"] == alice_pet["id"])
            created_chars.append(alice_pet["id"])
            g.send_json({"name": "character.update", "payload": {"id": alice_pet["id"], "set": {"hp.max": 11}}})
            recv_until(g, lambda m: m.get("type") == "character" and m["character"]["id"] == alice_pet["id"])
            recv_until(a, lambda m: m.get("type") == "character" and m["character"]["id"] == alice_pet["id"])

            alice_pc = run(a, "acl-pc", "character.create", {"name": "Алиса Герой", "system": "dnd5e"})["payload"]["character"]
            recv_until(g, lambda m: m.get("type") == "character" and m["character"]["id"] == alice_pc["id"])
            recv_until(a, lambda m: m.get("type") == "character" and m["character"]["id"] == alice_pc["id"])
            created_chars.append(alice_pc["id"])

            # Give Bob an active PC observer token so exact LOS can see open tokens when EXPERIMENTAL_VISIBILITY=True
            bob_pc = run(b, "acl-bob-pc", "character.create", {"name": "Боб Герой", "system": "dnd5e"})["payload"]["character"]
            recv_until(g, lambda m: m.get("type") == "character" and m["character"]["id"] == bob_pc["id"])
            recv_until(b, lambda m: m.get("type") == "character" and m["character"]["id"] == bob_pc["id"])
            created_chars.append(bob_pc["id"])
            ev_obs = run(g, "acl-bob-obs", "token.add", {
                "character_id": bob_pc["id"], "x": 280, "y": 210,
            })
            bob_obs = ev_obs["payload"]["token"]
            created_tokens.append(bob_obs["id"])
            _sync_seq(a, ev_obs["seq"])
            _sync_seq(b, ev_obs["seq"])

            # 2. Shared mob token (owner_id=None, GM mob) -> Alice MUST NOT mutate hp, state, unlink, rebind, or delete
            ev_shared = run(g, "acl-shared-mob", "token.add", {
                "character_id": gm_mob["id"], "owner_id": None, "x": 140, "y": 140,
            })
            shared_mob_tok = ev_shared["payload"]["token"]
            created_tokens.append(shared_mob_tok["id"])
            _sync_seq(a, ev_shared["seq"])
            _sync_seq(b, ev_shared["seq"])
            assert shared_mob_tok["owner_id"] is None and shared_mob_tok["hp"] == 15

            for idx, (cmd, payload) in enumerate([
                ("token.state", {"id": shared_mob_tok["id"], "op": "damage", "amount": 5}),
                ("token.update", {"id": shared_mob_tok["id"], "hp": 1}),
                ("token.update", {"id": shared_mob_tok["id"], "character_id": None}),
                ("token.update", {"id": shared_mob_tok["id"], "character_id": alice_pc["id"]}),
                ("token.update", {"id": shared_mob_tok["id"], "name": "Hijack", "character_id": None}),
                ("token.update", {"id": shared_mob_tok["id"], "owner_id": alice["id"], "hp": 1}),
                ("token.remove", {"id": shared_mob_tok["id"]}),
            ]):
                assert run(a, f"acl-sh-deny-{idx}", cmd, payload)["type"] == "error", f"Shared mob attack must fail: {cmd} {payload}"

            # 3. Owner-mismatched mob token (token.owner_id=Alice, mob.owner_id=GM) -> Alice MUST NOT read or mutate state/link
            ev_mm = run(g, "acl-mismatch", "token.add", {
                "character_id": gm_mob["id"], "owner_id": alice["id"], "x": 210, "y": 140,
            })
            mismatch_tok = ev_mm["payload"]["token"]
            created_tokens.append(mismatch_tok["id"])
            _sync_seq(a, ev_mm["seq"])
            _sync_seq(b, ev_mm["seq"])
            # Set hp=None + temp_hp=9 to specifically verify hp=None does NOT short-circuit redaction!
            ev_mm1 = run(g, "acl-mm-thp", "token.state", {"id": mismatch_tok["id"], "op": "temp_hp", "amount": 9})
            _sync_seq(a, ev_mm1["seq"])
            _sync_seq(b, ev_mm1["seq"])
            ev_mm2 = run(g, "acl-mm-nohp", "token.update", {"id": mismatch_tok["id"], "hp": None})
            _sync_seq(a, ev_mm2["seq"])
            _sync_seq(b, ev_mm2["seq"])

            alice_rest = client.get(f"/api/scenes/{scene_id}", headers=alice["headers"]).json()
            _assert_no_transient_keys(alice_rest)
            mm_view = next(t for t in alice_rest["tokens"] if t["id"] == mismatch_tok["id"])
            assert mm_view["hp"] is None and mm_view["instance_state"] is None

            for idx, (cmd, payload) in enumerate([
                ("token.state", {"id": mismatch_tok["id"], "op": "damage", "amount": 2}),
                ("token.update", {"id": mismatch_tok["id"], "hp": 5}),
                ("token.update", {"id": mismatch_tok["id"], "character_id": None}),
                ("token.remove", {"id": mismatch_tok["id"]}),
            ]):
                assert run(a, f"acl-mm-deny-{idx}", cmd, payload)["type"] == "error"

            # 4. Companion token placed by GM WITHOUT explicit owner_id inherits Alice as owner!
            ev_pet = run(g, "acl-pet-tok", "token.add", {
                "character_id": alice_pet["id"], "x": 280, "y": 140,
            })
            pet_tok = ev_pet["payload"]["token"]
            created_tokens.append(pet_tok["id"])
            _sync_seq(a, ev_pet["seq"])
            _sync_seq(b, ev_pet["seq"])
            assert pet_tok["owner_id"] == alice["id"] and pet_tok["hp"] == 11

            # Alice CAN mutate her visible companion; Bob CANNOT and sees redacted hp & instance_state
            ev = run(a, "acl-pet-dmg", "token.state", {"id": pet_tok["id"], "op": "damage", "amount": 3})
            assert ev["type"] == "event" and ev["payload"]["token"]["hp"] == 8
            _assert_no_transient_keys(ev)
            _sync_seq(g, ev["seq"])
            _sync_seq(b, ev["seq"])
            assert run(b, "acl-bob-deny", "token.state", {"id": pet_tok["id"], "op": "damage", "amount": 2})["type"] == "error"
            bob_rest = client.get(f"/api/scenes/{scene_id}", headers=bob["headers"]).json()
            _assert_no_transient_keys(bob_rest)
            bob_pet = next(t for t in bob_rest["tokens"] if t["id"] == pet_tok["id"])
            assert bob_pet["hp"] is None and bob_pet["instance_state"] is None

            # 5. B1-G02: GM moves Alice's companion to GM layer -> Alice DENIED even when EXPERIMENTAL_VISIBILITY=False!
            ev_hide = run(g, "acl-hide-pet", "token.update", {"id": pet_tok["id"], "layer": "gm"})
            _sync_seq(a, ev_hide["seq"])
            _sync_seq(b, ev_hide["seq"])
            hidden_own_err = run(a, "acl-gm-layer-state", "token.state", {"id": pet_tok["id"], "op": "heal", "amount": 2})
            assert hidden_own_err["type"] == "error"
            assert run(a, "acl-gm-layer-hp", "token.update", {"id": pet_tok["id"], "hp": 11})["type"] == "error"
            assert run(a, "acl-gm-layer-unlink", "token.update", {"id": pet_tok["id"], "character_id": None})["type"] == "error"

            # F4: Zero existence/type oracle for hidden/missing tokens in token.state
            missing_err = run(b, "acl-oracle-missing", "token.state", {"id": "00000000-0000-4000-8000-000000000000", "op": "damage", "amount": 1})
            hidden_mob_err = run(b, "acl-oracle-mob", "token.state", {"id": pet_tok["id"], "op": "damage", "amount": 1})
            assert missing_err["type"] == "error" and hidden_mob_err["type"] == "error"
            assert missing_err["message"] == hidden_mob_err["message"] == hidden_own_err["message"] == "объект недоступен"

            # Reveal back to tokens layer -> Alice sees hp/instance_state again, Bob STILL gets None, zero __char_owner_id!
            ev_show = run(g, "acl-show-pet", "token.update", {"id": pet_tok["id"], "layer": "tokens"})
            _sync_seq(a, ev_show["seq"])
            frames_b = _sync_seq(b, ev_show["seq"])
            revealed_b = next(m for m in frames_b if m.get("name") == "token.added" and m["payload"]["token"]["id"] == pet_tok["id"])
            assert revealed_b["payload"]["token"]["hp"] is None
            assert revealed_b["payload"]["token"]["instance_state"] is None

            # 6. B1-G02: Cover Alice's companion with manual FoW -> own token stays visible under fog!
            ev_fog = run(g, "acl-fog", "fog.cover", {"x": 240, "y": 100, "w": 100, "h": 100})
            fog_cleared = True
            _sync_seq(a, ev_fog["seq"])
            _sync_seq(b, ev_fog["seq"])
            # Fogged enemy token produces the same uniform error as missing/GM-layer tokens
            fogged_mob_err = run(b, "acl-oracle-fog", "token.state", {"id": pet_tok["id"], "op": "damage", "amount": 1})
            assert fogged_mob_err["type"] == "error" and fogged_mob_err["message"] == "объект недоступен"
            healed = run(a, "acl-fog-heal", "token.state", {"id": pet_tok["id"], "op": "heal", "amount": 2})
            assert healed["type"] == "event" and healed["payload"]["token"]["hp"] == 10
            _assert_no_transient_keys(healed)
            _sync_seq(g, healed["seq"])
            _sync_seq(b, healed["seq"])

            # Reveal fog -> fog.updated add_tokens explicitly contains pet_tok with redacted combat state
            ev_unfog = run(g, "acl-unfog", "fog.clear", {})
            fog_cleared = False
            _sync_seq(a, ev_unfog["seq"])
            unfog_frames = _sync_seq(b, ev_unfog["seq"])
            unfog_b = next(m for m in unfog_frames if m.get("name") == "fog.updated")
            added_tokens = unfog_b["payload"].get("add_tokens", [])
            revealed_fog_pet = next((t for t in added_tokens if t["id"] == pet_tok["id"]), None)
            assert revealed_fog_pet is not None, f"pet_tok must appear in fog.updated add_tokens: {unfog_b}"
            assert revealed_fog_pet["hp"] is None and revealed_fog_pet["instance_state"] is None

            # 7. Shared unlinked token: Alice cannot bind her mob onto a shared (owner_id=None) token,
            #    and token.state on PC/unlinked token is rejected.
            ev_plain = run(g, "acl-plain", "token.add", {"owner_id": None, "x": 350, "y": 140})
            shared_plain = ev_plain["payload"]["token"]
            created_tokens.append(shared_plain["id"])
            _sync_seq(a, ev_plain["seq"])
            _sync_seq(b, ev_plain["seq"])
            assert run(a, "acl-bind-mob-shared", "token.update", {"id": shared_plain["id"], "character_id": alice_pet["id"]})["type"] == "error"
            assert run(g, "acl-state-unlinked", "token.state", {"id": shared_plain["id"], "op": "damage", "amount": 1})["type"] == "error"

            # 8. Reconnect snapshot preserves exact privacy and never leaks transient keys
            with client.websocket_connect(f"/ws/scene/{scene_id}", headers=bob["headers"]) as b2:
                snap = b2.receive_json()
                _assert_no_transient_keys(snap)
                for tok in snap["scene"]["tokens"]:
                    if tok["id"] in (shared_mob_tok["id"], mismatch_tok["id"], pet_tok["id"]):
                        assert tok["hp"] is None and tok["instance_state"] is None
        finally:
            if fog_cleared:
                run(g, "acl-clean-fog", "fog.clear", {})
            for i, tid in enumerate(created_tokens):
                run(g, f"acl-clean-tok-{i}", "token.remove", {"id": tid})
            for cid in created_chars:
                g.send_json({"name": "character.delete", "payload": {"id": cid}})
                recv_until(g, lambda m: m.get("type") == "character_deleted" and m["id"] == cid)


def test_concurrent_token_state_mutations_serialize_without_lost_updates(client, gm, scene_id):
    """Two concurrent WS clients applying token.state on the same mob serialize cleanly."""
    with (
        client.websocket_connect(f"/ws/scene/{scene_id}", headers=gm) as g1,
        client.websocket_connect(f"/ws/scene/{scene_id}", headers=gm) as g2,
    ):
        g1.receive_json()
        g2.receive_json()
        mob = run(g1, "cc-mob", "character.create", {"name": "Тролль", "system": "mob"})["payload"]["character"]
        recv_until(g1, lambda m: m.get("type") == "character" and m["character"]["id"] == mob["id"])
        tok = None
        try:
            g1.send_json({"name": "character.update", "payload": {"id": mob["id"], "set": {"hp.max": 50}}})
            recv_until(g1, lambda m: m.get("type") == "character" and m["character"]["id"] == mob["id"])
            g1.send_json({"name": "character.list", "payload": {
                "id": mob["id"], "path": "resources", "op": "add",
                "item": {"name": "Заряды", "max": 10, "rest": "long"},
            }})
            ch = recv_until(g1, lambda m: m.get("type") == "character" and m["character"]["id"] == mob["id"])["character"]
            rid = ch["data"]["resources"][0]["id"]
            tok = run(g1, "cc-tok", "token.add", {"character_id": mob["id"], "x": 140, "y": 210})["payload"]["token"]

            errors = []

            def worker(ws, prefix, op_payload):
                try:
                    for i in range(5):
                        res = run(ws, f"{prefix}-{i}", "token.state", {"id": tok["id"], **op_payload})
                        assert res["type"] == "event", res
                except Exception as exc:
                    errors.append(exc)

            t_a = threading.Thread(target=worker, args=(g1, "cc-dmg", {"op": "damage", "amount": 2}))
            t_b = threading.Thread(target=worker, args=(g2, "cc-res", {"op": "resource", "resource_id": rid, "delta": -1}))
            t_a.start()
            t_b.start()
            t_a.join(timeout=15)
            t_b.join(timeout=15)
            assert not errors, errors

            snap = client.get(f"/api/scenes/{scene_id}", headers=gm).json()
            final = next(t for t in snap["tokens"] if t["id"] == tok["id"])
            assert final["hp"] == 40
            assert final["instance_state"]["resources"][rid] == 5
        finally:
            if tok:
                run(g1, "cc-rm", "token.remove", {"id": tok["id"]})
            g1.send_json({"name": "character.delete", "payload": {"id": mob["id"]}})
            recv_until(g1, lambda m: m.get("type") == "character_deleted" and m["id"] == mob["id"])


def test_b1_g04_canonical_resources_derived_modifier_and_b1_g05_legacy_compatibility(tmp_path):
    """B1-G04 & B1-G05 + cross-campaign isolation on isolated SQLite."""
    db_file = tmp_path / "b1_g04_g05.sqlite"

    async def check():
        engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            async with async_sessionmaker(engine, expire_on_commit=False)() as db:
                c1, c2 = Campaign(id="c1", name="C1"), Campaign(id="c2", name="C2")
                s1, s2 = Scene(id="s1", campaign_id="c1"), Scene(id="s2", campaign_id="c2")
                gm1 = User(id="gm1", campaign_id="c1", name="GM1", is_gm=True, password_hash="x")
                gm2 = User(id="gm2", campaign_id="c2", name="GM2", is_gm=True, password_hash="x")
                db.add_all([c1, c2, s1, s2, gm1, gm2])
                await db.flush()
                actor1 = Actor("gm1", "GM1", True, campaign_id="c1")
                actor2 = Actor("gm2", "GM2", True, campaign_id="c2")

                # 1. Fresh mob: server-side canonical resource validation (B1-G04)
                _, created = await handlers.character_create(db, c1, actor1, {"name": "Моб", "system": "mob"})
                mob_id = created["character"]["id"]

                # Dict substitution on empty mob or nested path -> REJECTED
                for bad_set in (
                    {"resources": {"ki": 3}},
                    {"resources.ki.max": 3},
                    {"resources": "bad"},
                    {"resources": [{"name": "NoID", "max": 2}]},
                    {"resources": [{"id": "bad id!", "name": "Bad", "max": 2}]},
                    {"resources": [{"id": "r1", "name": "A", "max": 2}, {"id": "r1", "name": "B", "max": 3}]},
                    {"resources": [{"id": "r1", "name": "Neg", "max": -1}]},
                    {"resources": [{"id": "r1", "name": "Bool", "max": True}]},
                    {"resources": [{"id": "r1", "name": "Big", "max": 10_000}]},
                    {"resources": [{"id": "r1", "name": "BadRest", "max": 1, "rest": "forever"}]},
                    {"resources": [{"id": f"r-{i}", "name": "X", "max": 1} for i in range(MAX_TOKEN_RESOURCES + 1)]},
                ):
                    with pytest.raises(CommandError):
                        await handlers.character_update(db, c1, actor1, {"id": mob_id, "set": bad_set})

                # character.counter on mob resources -> REJECTED
                with pytest.raises(CommandError):
                    await handlers.character_counter(db, c1, actor1, {"id": mob_id, "path": "resources.ki.current", "delta": -1})

                # character.list add assigns stable server ID; invalid max/rest rejected
                with pytest.raises(CommandError):
                    await handlers.character_list(db, c1, actor1, {"id": mob_id, "path": "resources", "op": "add", "item": {"name": "NoMax"}})
                with pytest.raises(CommandError):
                    await handlers.character_list(db, c1, actor1, {"id": mob_id, "path": "resources", "op": "add", "item": {"name": "Bad", "max": -2}})
                _, added = await handlers.character_list(db, c1, actor1, {
                    "id": mob_id, "path": "resources", "op": "add", "item": {"name": "Заряд", "max": 3, "rest": "short"},
                })
                rid = added["character"]["data"]["resources"][0]["id"]
                assert rid.startswith("i-")

                # Mutating stable ID via character.list or character.update -> REJECTED
                with pytest.raises(CommandError):
                    await handlers.character_list(db, c1, actor1, {
                        "id": mob_id, "path": "resources", "op": "update", "item_id": rid, "changes": {"id": "hijack"},
                    })
                with pytest.raises(CommandError):
                    await handlers.character_update(db, c1, actor1, {
                        "id": mob_id, "set": {"resources": [{"id": "renamed-id", "name": "Заряд", "max": 3}]},
                    })
                # Updating max with same stable ID -> ALLOWED
                _, updated = await handlers.character_update(db, c1, actor1, {
                    "id": mob_id, "set": {"resources": [{"id": rid, "name": "Заряд", "max": 5, "rest": "short"}]},
                })
                assert updated["character"]["data"]["resources"][0]["max"] == 5

                # Derived modifier & canonical abilities enforcement (F04 / F3 / B1-G04)
                for bad_ab in (
                    {"abilities.str.modifier": 9},
                    {"abilities.dex": {"score": 14, "modifier": 2}},
                    {"abilities": {"str": {"score": 18, "modifier": 4}}},
                    {"abilities.str.score": True},
                    {"abilities.str.score": -1},
                    {"abilities.str.score.nested": 10},
                ):
                    with pytest.raises(CommandError):
                        await handlers.character_update(db, c1, actor1, {"id": mob_id, "set": bad_ab})
                for bad_counter in ("abilities", "abilities.str", "abilities.str.modifier", "abilities.str.score.nested"):
                    with pytest.raises(CommandError):
                        await handlers.character_counter(db, c1, actor1, {"id": mob_id, "path": bad_counter, "delta": 1})
                with pytest.raises(CommandError):
                    await handlers.character_list(db, c1, actor1, {"id": mob_id, "path": "abilities", "op": "add", "item": {"score": 10}})

                # 2. Legacy compatibility (B1-G05): ID-less resource, stale stored modifier, unknown keys, RichText resource link
                richtext_doc = {"type": "doc", "content": [{"type": "paragraph", "content": [
                    {"type": "text", "text": "Тратит "},
                    {"type": "resource", "attrs": {"id": "res-known"}},
                ]}]}
                legacy_data = {
                    "hp": {"max": 12},
                    "abilities": {"str": {"score": 16, "modifier": 99, "legacy_flag": True}},
                    "resources": [
                        {"name": "Старый ресурс без id", "max": 2, "custom": "keep"},
                        {"id": "res-known", "name": "Известный", "max": 3, "rest": "short"},
                    ],
                    "traits": [{"id": "tr-1", "title": "Удар", "doc": richtext_doc}],
                    "unknown_legacy": {"nested": [1, 2, 3]},
                }
                legacy_mob = Character(
                    id="legacy-mob", campaign_id="c1", owner_id="gm1", name="Старый моб",
                    system="mob", data_json=json.dumps(legacy_data),
                )
                db.add(legacy_mob)
                await db.flush()

                # Unrelated edit keeps legacy ID-less row, unknown keys and RichText resource link intact
                _, saved_legacy = await handlers.character_update(db, c1, actor1, {
                    "id": "legacy-mob", "set": {"abilities.str.score": 18},
                })
                ldata = saved_legacy["character"]["data"]
                assert ldata["abilities"]["str"] == {"score": 18, "legacy_flag": True}  # stale modifier stripped, legacy key kept
                assert ldata["resources"][0] == {"name": "Старый ресурс без id", "max": 2, "custom": "keep"}
                assert ldata["traits"][0]["doc"] == richtext_doc
                assert ldata["unknown_legacy"] == {"nested": [1, 2, 3]}

                # Placing a token for legacy mob skips ID-less row safely and tracks valid ID resource
                _, placed = await handlers.token_add(db, s1, actor1, {"character_id": "legacy-mob", "x": 50, "y": 50})
                ltok = placed["token"]
                assert ltok["instance_state"]["resources"] == {"res-known": 3}

                # Cross-campaign isolation: actor in Campaign 2 cannot call token.state on Campaign 1's scene/token
                with pytest.raises(CommandError):
                    await handlers.token_state(db, s2, actor2, {"id": ltok["id"], "op": "damage", "amount": 2})

                # character.copy strips stale modifier while preserving legacy ID-less resources and RichText
                _, copied = await handlers.character_copy(db, c1, actor1, {"id": "legacy-mob"})
                assert "modifier" not in copied["character"]["data"]["abilities"]["str"]
                assert copied["character"]["data"]["resources"][0] == {"name": "Старый ресурс без id", "max": 2, "custom": "keep"}
                assert copied["character"]["data"]["traits"][0]["doc"] == richtext_doc

                # 3. PC (dnd5e) legacy resources are NOT destructively migrated or restricted
                pc = Character(
                    id="pc-legacy", campaign_id="c1", owner_id="gm1", name="Герой",
                    system="dnd5e", data_json=json.dumps({"resources": {"ki": 4}}),
                )
                db.add(pc)
                await db.flush()
                _, saved_pc = await handlers.character_update(db, c1, actor1, {
                    "id": "pc-legacy", "set": {"resources.ki": 3, "abilities.str.modifier": 5},
                })
                assert saved_pc["character"]["data"]["resources"] == {"ki": 3}
                assert saved_pc["character"]["data"]["abilities"]["str"]["modifier"] == 5

                # 4. character.delete clears token.state_json as well as character_id and hp
                await handlers.character_delete(db, c1, actor1, {"id": "legacy-mob"})
                await db.commit()
                refreshed = await db.get(Token, ltok["id"])
                assert refreshed is not None
                assert refreshed.character_id is None
                assert refreshed.hp is None
                assert refreshed.state_json is None
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_pb21_b1_f01_resource_identity_reuse_and_legacy_normalization(tmp_path):
    """PB21-B1-F01: character.update cannot mint arbitrary or previously deleted resource IDs,
    while preserving safe editing of existing IDs, legacy ID-less rows, unknown fields and RichText."""
    db_file = tmp_path / "f01_resource_reuse.sqlite"

    async def check():
        engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            async with async_sessionmaker(engine, expire_on_commit=False)() as db:
                c1 = Campaign(id="c1", name="C1", active_scene_id="s1")
                s1 = Scene(id="s1", campaign_id="c1", name="S1")
                gm1 = User(id="gm1", campaign_id="c1", name="GM1", password_hash="x", is_gm=True)
                db.add_all([c1, s1, gm1])
                await db.flush()
                actor = Actor("gm1", "GM1", True, campaign_id="c1")

                _, created = await handlers.character_create(db, c1, actor, {"name": "Дракон", "system": "mob"})
                mob_id = created["character"]["id"]
                await handlers.character_update(db, c1, actor, {"id": mob_id, "set": {"hp.max": 60}})

                # Client cannot mint a new resource ID via character.update
                with pytest.raises(CommandError):
                    await handlers.character_update(db, c1, actor, {
                        "id": mob_id,
                        "set": {"resources": [{"id": "client-custom-id", "name": "Дыхание", "max": 3}]},
                    })

                # Server issues the resource ID via character.list(op="add"), ignoring any client id
                _, added = await handlers.character_list(db, c1, actor, {
                    "id": mob_id,
                    "path": "resources",
                    "op": "add",
                    "item": {"id": "ignored-client-id", "name": "Дыхание", "max": 3, "rest": "short", "meta": "keep"},
                })
                rid = added["character"]["data"]["resources"][0]["id"]
                assert rid.startswith("i-") and rid != "ignored-client-id"
                assert added["character"]["data"]["resources"][0]["meta"] == "keep"

                # Place token and spend resource 3 -> 1
                _, placed = await handlers.token_add(db, s1, actor, {"character_id": mob_id, "x": 100, "y": 100})
                tid = placed["token"]["id"]
                _, spent = await handlers.token_state(db, s1, actor, {
                    "id": tid, "op": "resource", "resource_id": rid, "delta": -2,
                })
                assert spent["token"]["instance_state"]["resources"][rid] == 1

                # Remove resource via character.list(op="remove") BEFORE any further token mutation
                await handlers.character_list(db, c1, actor, {
                    "id": mob_id, "path": "resources", "op": "remove", "item_id": rid,
                })

                # Attempting to recreate/reuse deleted rid via character.update MUST be rejected
                with pytest.raises(CommandError):
                    await handlers.character_update(db, c1, actor, {
                        "id": mob_id,
                        "set": {"resources": [{"id": rid, "name": "Подмена", "max": 5}]},
                    })

                # Adding a replacement via character.list(op="add") even with deleted rid mints a brand-new server ID
                _, readded = await handlers.character_list(db, c1, actor, {
                    "id": mob_id,
                    "path": "resources",
                    "op": "add",
                    "item": {"id": rid, "name": "Новое дыхание", "max": 5, "rest": "long"},
                })
                new_rid = readded["character"]["data"]["resources"][0]["id"]
                assert new_rid.startswith("i-") and new_rid != rid

                # Next token.state starts fresh from new_rid max (5 -> 4), NOT stale count 1, and prunes rid
                _, after = await handlers.token_state(db, s1, actor, {
                    "id": tid, "op": "resource", "resource_id": new_rid, "delta": -1,
                })
                assert after["token"]["instance_state"]["resources"] == {new_rid: 4}
                assert rid not in after["token"]["instance_state"]["resources"]

                # Safe editing of existing server-issued resource + legacy ID-less normalization + RichText preservation
                richtext_doc = {"type": "doc", "content": [{"type": "paragraph", "content": [
                    {"type": "resource", "attrs": {"id": new_rid}},
                ]}]}
                legacy_row = {"name": "Старый заряд", "max": 2, "unknown_flag": "keep", "note": richtext_doc}
                raw_mob = await db.get(Character, mob_id)
                assert raw_mob is not None
                raw_data = json.loads(raw_mob.data_json)
                raw_data["resources"].insert(0, legacy_row)
                raw_data["traits"] = [{"id": "tr-1", "title": "Способность", "doc": richtext_doc}]
                raw_mob.data_json = json.dumps(raw_data)
                await db.flush()

                # Round-trip edit of existing ID-bearing resource preserves legacy ID-less row, unknown fields and RichText
                _, edited = await handlers.character_update(db, c1, actor, {
                    "id": mob_id,
                    "set": {
                        "resources": [
                            legacy_row,
                            {"id": new_rid, "name": "Обновлённое дыхание", "max": 6, "rest": "long", "extra": 7},
                        ]
                    },
                })
                assert edited["character"]["data"]["resources"][0] == legacy_row
                assert edited["character"]["data"]["resources"][1]["id"] == new_rid
                assert edited["character"]["data"]["resources"][1]["extra"] == 7
                assert edited["character"]["data"]["traits"][0]["doc"] == richtext_doc

                # Safe normalization of legacy ID-less row: add tracked server-ID entry via character.list, then drop ID-less row
                _, normalized_add = await handlers.character_list(db, c1, actor, {
                    "id": mob_id,
                    "path": "resources",
                    "op": "add",
                    "item": {"name": legacy_row["name"], "max": legacy_row["max"], "unknown_flag": "keep", "note": richtext_doc},
                })
                tracked_rows = [r for r in normalized_add["character"]["data"]["resources"] if "id" in r]
                assert len(tracked_rows) == 2
                _, cleaned = await handlers.character_update(db, c1, actor, {
                    "id": mob_id, "set": {"resources": tracked_rows},
                })
                assert len(cleaned["character"]["data"]["resources"]) == 2
                assert all(r["id"].startswith("i-") for r in cleaned["character"]["data"]["resources"])
                assert cleaned["character"]["data"]["resources"][1]["unknown_flag"] == "keep"
                assert cleaned["character"]["data"]["resources"][1]["note"] == richtext_doc
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_pb21_b2_mob_spellbook_slots_contract_and_token_image(tmp_path, monkeypatch):
    """PB-21B2 Section 7 & 4: mob templates store only slots.<1..9>.total (never slots.N.left),
    character.counter is rejected on mob slots, legacy slots.N.left is handled non-destructively,
    PC SpellBook stays untouched, and token_image overrides portrait for placed tokens."""
    from app import command_support

    uploads = tmp_path / "uploads"
    uploads.mkdir()
    (uploads / ("a" * 32 + ".png")).write_bytes(b"png-a")
    (uploads / ("b" * 32 + ".png")).write_bytes(b"png-b")
    monkeypatch.setattr(command_support, "UPLOAD_DIR", uploads)
    db_file = tmp_path / "b2_slots_contract.sqlite"

    async def check():
        engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            async with async_sessionmaker(engine, expire_on_commit=False)() as db:
                c1 = Campaign(id="c1", name="C1", active_scene_id="s1")
                s1 = Scene(id="s1", campaign_id="c1", name="S1")
                gm1 = User(id="gm1", campaign_id="c1", name="GM1", password_hash="x", is_gm=True)
                db.add_all([c1, s1, gm1])
                await db.flush()
                actor = Actor("gm1", "GM1", True, campaign_id="c1")

                _, created = await handlers.character_create(db, c1, actor, {"name": "Лич", "system": "mob"})
                mob_id = created["character"]["id"]

                # Direct writes to slots.N.left and invalid slot bounds are REJECTED on mob
                for bad_slots in (
                    {"slots.1.left": 2},
                    {"slots.1": {"total": 4, "left": 2}},
                    {"slots": {"1": {"total": 4, "left": 2}}},
                    {"slots.0.total": 2},
                    {"slots.10.total": 2},
                    {"slots.1.total": -1},
                    {"slots.1.total": 100},
                    {"slots.1.total": True},
                    {"slots": "bad"},
                ):
                    with pytest.raises(CommandError):
                        await handlers.character_update(db, c1, actor, {"id": mob_id, "set": bad_slots})

                # character.counter and character.list on mob slots are REJECTED
                with pytest.raises(CommandError):
                    await handlers.character_counter(db, c1, actor, {
                        "id": mob_id, "path": "slots.1.left", "delta": -1, "max_path": "slots.1.total",
                    })
                with pytest.raises(CommandError):
                    await handlers.character_counter(db, c1, actor, {
                        "id": mob_id, "path": "slots.1.total", "delta": 1,
                    })
                with pytest.raises(CommandError):
                    await handlers.character_list(db, c1, actor, {
                        "id": mob_id, "path": "slots", "op": "add", "item": {"total": 3},
                    })

                # Valid slots.<1..9>.total writes succeed and do not reset placed tokens
                _, saved = await handlers.character_update(db, c1, actor, {
                    "id": mob_id, "set": {"hp.max": 50, "slots.1.total": 4, "slots.2.total": 2},
                })
                assert saved["character"]["data"]["slots"] == {"1": {"total": 4}, "2": {"total": 2}}
                _, t1_ev = await handlers.token_add(db, s1, actor, {"character_id": mob_id, "x": 70, "y": 70})
                t1_id = t1_ev["token"]["id"]
                assert t1_ev["token"]["instance_state"]["slots"] == {"1": 4, "2": 2}
                _, spent = await handlers.token_state(db, s1, actor, {"id": t1_id, "op": "slot", "level": 1, "delta": -2})
                assert spent["token"]["instance_state"]["slots"]["1"] == 2
                # Updating template max does NOT reset existing token's remaining count
                await handlers.character_update(db, c1, actor, {"id": mob_id, "set": {"slots.1.total": 5}})
                t1_row = await db.get(Token, t1_id)
                assert json.loads(t1_row.state_json)["slots"]["1"] == 2

                # Legacy DB row containing pre-B2 slots.1.left: non-destructive on unrelated edits, stripped on slots edit/copy
                legacy_caster = Character(
                    id="legacy-caster", campaign_id="c1", owner_id="gm1", name="Старый маг",
                    system="mob",
                    data_json=json.dumps({
                        "hp": {"max": 30},
                        "slots": {"1": {"total": 4, "left": 1, "note": "keep"}},
                        "portrait": "/uploads/" + "a" * 32 + ".png",
                    }),
                )
                db.add(legacy_caster)
                await db.flush()
                # Unrelated edit preserves legacy DB without crash; new token initializes from total=4 (not left=1)
                await handlers.character_update(db, c1, actor, {"id": "legacy-caster", "set": {"hp.max": 35}})
                _, lt_ev = await handlers.token_add(db, s1, actor, {"character_id": "legacy-caster", "x": 140, "y": 70})
                assert lt_ev["token"]["instance_state"]["slots"] == {"1": 4}
                # Copy strips stale left while keeping total and note
                _, copied = await handlers.character_copy(db, c1, actor, {"id": "legacy-caster"})
                assert copied["character"]["data"]["slots"]["1"] == {"total": 4, "note": "keep"}
                # Editing slots strips stale left cleanly
                _, edited_slots = await handlers.character_update(db, c1, actor, {
                    "id": "legacy-caster", "set": {"slots.1.total": 3},
                })
                assert edited_slots["character"]["data"]["slots"]["1"] == {"total": 3, "note": "keep"}

                # token_image vs portrait fallback for _mob_portrait
                portrait_url = "/uploads/" + "a" * 32 + ".png"
                token_img_url = "/uploads/" + "b" * 32 + ".png"
                assert handlers._mob_portrait(legacy_caster) == portrait_url
                await handlers.character_update(db, c1, actor, {
                    "id": "legacy-caster", "set": {"token_image": token_img_url},
                })
                assert handlers._mob_portrait(legacy_caster) == token_img_url
                await handlers.character_update(db, c1, actor, {
                    "id": "legacy-caster", "set": {"token_image": None},
                })
                assert handlers._mob_portrait(legacy_caster) == portrait_url

                # PC (dnd5e) SpellBook semantics remain 100% untouched
                pc = Character(
                    id="pc-wizard", campaign_id="c1", owner_id="gm1", name="Волшебник",
                    system="dnd5e", data_json=json.dumps({"slots": {"1": {"total": 4}}}),
                )
                db.add(pc)
                await db.flush()
                _, pc_spent = await handlers.character_counter(db, c1, actor, {
                    "id": "pc-wizard", "path": "slots.1.left", "delta": -1, "max_path": "slots.1.total",
                })
                assert pc_spent["character"]["data"]["slots"]["1"] == {"total": 4, "left": 3}
                _, pc_set = await handlers.character_update(db, c1, actor, {
                    "id": "pc-wizard", "set": {"slots.1.left": 2},
                })
                assert pc_set["character"]["data"]["slots"]["1"]["left"] == 2
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_pb21_b2_token_image_refreshes_tokens(client, gm, two_players, scene_id):
    """PB-21B2: updating token_image broadcasts tokens_refresh and overrides portrait_url."""
    from uuid import uuid4
    from app.config import UPLOAD_DIR
    from .conftest import grant_uploaded

    alice, _ = two_players
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    portrait_name = uuid4().hex + ".png"
    token_img_name = uuid4().hex + ".png"
    (UPLOAD_DIR / portrait_name).write_bytes(b"portrait")
    (UPLOAD_DIR / token_img_name).write_bytes(b"tokenimg")
    grant_uploaded(client, gm, portrait_name)
    grant_uploaded(client, gm, token_img_name)
    portrait_url = f"/uploads/{portrait_name}"
    token_img_url = f"/uploads/{token_img_name}"

    with client.websocket_connect(f"/ws/scene/{scene_id}", headers=gm) as g, \
         client.websocket_connect(f"/ws/scene/{scene_id}", headers=alice["headers"]) as p:
        g.receive_json()
        p.receive_json()
        g.send_text(json.dumps({
            "id": "b2-img-create",
            "name": "character.create",
            "payload": {"name": "Токен-образ", "system": "mob"},
        }))
        char = recv_until(g, lambda m: m.get("cmd_id") == "b2-img-create")["payload"]["character"]
        tok = run(g, "b2-img-tok", "token.add", {"x": 210, "y": 210, "character_id": char["id"]})["payload"]["token"]
        recv_until(p, lambda m: m.get("cmd_id") == "b2-img-tok")
        try:
            # Setting portrait, then overriding with token_image, MUST broadcast tokens_refresh
            g.send_text(json.dumps({
                "name": "character.update",
                "payload": {"id": char["id"], "set": {"portrait": portrait_url}},
            }))
            recv_until(g, lambda m: m.get("type") == "character" and m["character"]["data"].get("portrait") == portrait_url)
            recv_until(p, lambda m: m.get("type") == "tokens_refresh")

            g.send_text(json.dumps({
                "name": "character.update",
                "payload": {"id": char["id"], "set": {"token_image": token_img_url}},
            }))
            recv_until(g, lambda m: m.get("type") == "character" and m["character"]["data"].get("token_image") == token_img_url)
            recv_until(p, lambda m: m.get("type") == "tokens_refresh")
            snap = client.get(f"/api/scenes/{scene_id}", headers=gm).json()
            linked = next(t for t in snap["tokens"] if t["id"] == tok["id"])
            assert linked["portrait_url"] == token_img_url
        finally:
            run(g, "b2-img-rm", "token.remove", {"id": tok["id"]})
            g.send_text(json.dumps({"name": "character.delete", "payload": {"id": char["id"]}}))
            recv_until(g, lambda m: m.get("type") == "character_deleted" and m["id"] == char["id"])
            recv_until(p, lambda m: m.get("type") == "tokens_refresh")


def test_pb21_b2_f01_companion_copy_and_mob_creation_gm_only(client, gm, two_players, scene_id):
    """PB21-B2-F01: copying any mob template (including player-owned companion) is GM-only,
    while PC copy and companion instance placement remain intact."""
    alice, bob = two_players
    with client.websocket_connect(f"/ws/scene/{scene_id}", headers=gm) as g, \
         client.websocket_connect(f"/ws/scene/{scene_id}", headers=alice["headers"]) as a, \
         client.websocket_connect(f"/ws/scene/{scene_id}", headers=bob["headers"]) as b:
        g.receive_json(); a.receive_json(); b.receive_json()

        created_chars = []
        created_tokens = []
        try:
            # GM creates a player-owned companion for Alice and a GM-owned monster
            g.send_text(json.dumps({
                "id": "f01-comp",
                "name": "character.create",
                "payload": {"name": "Волк Алисы", "system": "mob", "role": "companion", "owner_id": alice["id"]},
            }))
            comp = recv_until(g, lambda m: m.get("cmd_id") == "f01-comp")["payload"]["character"]
            created_chars.append(comp["id"])
            recv_until(a, lambda m: m.get("type") == "character" and m["character"]["id"] == comp["id"])

            g.send_text(json.dumps({
                "id": "f01-gm-mob",
                "name": "character.create",
                "payload": {"name": "Гоблин", "system": "mob"},
            }))
            gm_mob = recv_until(g, lambda m: m.get("cmd_id") == "f01-gm-mob")["payload"]["character"]
            created_chars.append(gm_mob["id"])

            # Alice creates her own PC
            a.send_text(json.dumps({
                "id": "f01-pc",
                "name": "character.create",
                "payload": {"name": "Герой Алисы"},
            }))
            pc = recv_until(a, lambda m: m.get("cmd_id") == "f01-pc")["payload"]["character"]
            created_chars.append(pc["id"])

            before_count = len(client.get("/api/characters", headers=gm).json())

            # NEGATIVE: owner of assigned companion CANNOT copy mob template via WS
            a.send_text(json.dumps({"id": "f01-alice-copy-comp", "name": "character.copy", "payload": {"id": comp["id"]}}))
            err_alice = recv_until(a, lambda m: m.get("cmd_id") == "f01-alice-copy-comp")
            assert err_alice["type"] == "error"

            # NEGATIVE: unrelated player Bob CANNOT copy companion or GM mob
            b.send_text(json.dumps({"id": "f01-bob-copy-comp", "name": "character.copy", "payload": {"id": comp["id"]}}))
            assert recv_until(b, lambda m: m.get("cmd_id") == "f01-bob-copy-comp")["type"] == "error"
            b.send_text(json.dumps({"id": "f01-bob-copy-mob", "name": "character.copy", "payload": {"id": gm_mob["id"]}}))
            assert recv_until(b, lambda m: m.get("cmd_id") == "f01-bob-copy-mob")["type"] == "error"

            # NEGATIVE: non-GM cannot mint mob via character.create or character.from_srd
            a.send_text(json.dumps({"id": "f01-alice-create-mob", "name": "character.create", "payload": {"name": "Хак", "system": "mob"}}))
            assert recv_until(a, lambda m: m.get("cmd_id") == "f01-alice-create-mob")["type"] == "error"
            a.send_text(json.dumps({"id": "f01-alice-srd", "name": "character.from_srd", "payload": {"template_id": "srd-5.1-goblin"}}))
            assert recv_until(a, lambda m: m.get("cmd_id") == "f01-alice-srd")["type"] == "error"

            assert len(client.get("/api/characters", headers=gm).json()) == before_count

            # POSITIVE: Alice CAN still copy her own PC (dnd5e)
            a.send_text(json.dumps({"id": "f01-alice-copy-pc", "name": "character.copy", "payload": {"id": pc["id"]}}))
            pc_copy = recv_until(a, lambda m: m.get("cmd_id") == "f01-alice-copy-pc")
            assert pc_copy["type"] == "reply" and pc_copy["name"] == "character.created"
            created_chars.append(pc_copy["payload"]["character"]["id"])

            # POSITIVE: Alice CAN still place an instance of her assigned companion (instance != template)
            tok_ev = run(a, "f01-alice-place", "token.add", {"x": 245, "y": 245, "character_id": comp["id"]})
            assert tok_ev["type"] == "event" and tok_ev["payload"]["token"]["character_id"] == comp["id"]
            created_tokens.append(tok_ev["payload"]["token"]["id"])

            # POSITIVE: GM CAN copy both GM mob and player-owned companion
            g.send_text(json.dumps({"id": "f01-gm-copy-comp", "name": "character.copy", "payload": {"id": comp["id"]}}))
            comp_copy = recv_until(g, lambda m: m.get("cmd_id") == "f01-gm-copy-comp")
            assert comp_copy["type"] == "reply" and comp_copy["name"] == "character.created"
            assert comp_copy["payload"]["character"]["owner_id"] == alice["id"]
            assert comp_copy["payload"]["character"]["data"].get("role") == "companion"
            created_chars.append(comp_copy["payload"]["character"]["id"])

            g.send_text(json.dumps({"id": "f01-gm-copy-mob", "name": "character.copy", "payload": {"id": gm_mob["id"]}}))
            mob_copy = recv_until(g, lambda m: m.get("cmd_id") == "f01-gm-copy-mob")
            assert mob_copy["type"] == "reply" and mob_copy["name"] == "character.created"
            created_chars.append(mob_copy["payload"]["character"]["id"])
        finally:
            for tid in created_tokens:
                run(g, f"f01-rm-tok-{tid[:8]}", "token.remove", {"id": tid})
            for cid in created_chars:
                g.send_text(json.dumps({"name": "character.delete", "payload": {"id": cid}}))
                recv_until(g, lambda m: m.get("type") == "character_deleted" and m["id"] == cid)


def test_pb21_b2_f02_atomic_role_initialization(tmp_path):
    """PB21-B2-F02: role is initialized atomically on character.create, validated server-side,
    and preserves backward compatibility when omitted."""
    db_file = tmp_path / "f02_role.sqlite"

    async def check():
        engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            Session = async_sessionmaker(engine, expire_on_commit=False)
            async with Session() as db:
                c1 = Campaign(id="c1", name="RoleTest")
                gm_user = User(id="gm1", campaign_id="c1", name="GM", password_hash="x", is_gm=True)
                p1 = User(id="p1", campaign_id="c1", name="Alice", password_hash="x", is_gm=False)
                db.add_all([c1, gm_user, p1])
                await db.flush()
                gm_actor = Actor(id="gm1", name="GM", is_gm=True, session="s1")
                p_actor = Actor(id="p1", name="Alice", is_gm=False, session="s2")

                _, npc = await handlers.character_create(db, c1, gm_actor, {"name": "Трактирщик", "system": "mob", "role": "npc"})
                assert npc["character"]["data"] == {"role": "npc"}

                _, comp = await handlers.character_create(db, c1, gm_actor, {
                    "name": "Ворон", "system": "mob", "role": "companion", "owner_id": "p1",
                })
                assert comp["character"]["data"] == {"role": "companion"}
                assert comp["character"]["owner_id"] == "p1"

                # Default / monster / legacy client omitting role
                for payload in (
                    {"name": "Огр", "system": "mob"},
                    {"name": "Гоблин", "system": "mob", "role": ""},
                    {"name": "Тролль", "system": "mob", "role": "monster"},
                    {"name": "Скелет", "system": "mob", "role": None},
                ):
                    _, res = await handlers.character_create(db, c1, gm_actor, payload)
                    assert res["character"]["data"] == {}

                # Invalid roles rejected on create AND update
                for bad in ("boss", "pc", 123, ["npc"], {}):
                    with pytest.raises(CommandError):
                        await handlers.character_create(db, c1, gm_actor, {"name": "X", "system": "mob", "role": bad})
                    with pytest.raises(CommandError):
                        await handlers.character_update(db, c1, gm_actor, {"id": npc["character"]["id"], "set": {"role": bad}})

                # Non-GM still cannot create mob with role
                with pytest.raises(CommandError):
                    await handlers.character_create(db, c1, p_actor, {"name": "NPC", "system": "mob", "role": "npc"})
        finally:
            await engine.dispose()

    asyncio.run(check())


@pytest.mark.parametrize("exp_vis", [False, True])
def test_pb21_b2_f03_media_acl_token_image_and_visibility(client, gm, two_players, scene_id, monkeypatch, exp_vis):
    """PB21-B2-F03: Media ACL grants visible linked-token access to the exact projected portrait
    (token_image with fallback to portrait), never exposes overridden portrait or arbitrary Character.data
    attachments, respects GM layer, fog, LOS, own tokens, image swaps and cross-campaign isolation."""
    from uuid import uuid4
    from app import config, media_access
    from app.config import UPLOAD_DIR
    from .conftest import grant_uploaded

    monkeypatch.setattr(config, "EXPERIMENTAL_VISIBILITY", exp_vis)
    alice, bob = two_players
    UPLOAD_DIR.mkdir(parents=True, exist_ok=True)

    def make_upload(tag: bytes) -> tuple[str, str]:
        fname = uuid4().hex + ".png"
        (UPLOAD_DIR / fname).write_bytes(tag)
        grant_uploaded(client, gm, fname)
        return fname, f"/uploads/{fname}"

    portrait_name, portrait_url = make_upload(b"book-portrait")
    tok1_name, tok1_url = make_upload(b"token-img-1")
    tok2_name, tok2_url = make_upload(b"token-img-2")
    priv_name, priv_url = make_upload(b"private-note-img")

    with client.websocket_connect(f"/ws/scene/{scene_id}", headers=gm) as g, \
         client.websocket_connect(f"/ws/scene/{scene_id}", headers=alice["headers"]) as a, \
         client.websocket_connect(f"/ws/scene/{scene_id}", headers=bob["headers"]) as b:
        g.receive_json(); a.receive_json(); b.receive_json()
        run(g, "f03-clear-fog", "fog.clear", {})
        recv_until(a, lambda m: m.get("cmd_id") == "f03-clear-fog")
        recv_until(b, lambda m: m.get("cmd_id") == "f03-clear-fog")

        # Create Bob's dnd5e PC observer token (for LOS in exp_vis=True) and GM mob with portrait + token_image + private attachment
        b.send_text(json.dumps({"id": "f03-bob-pc", "name": "character.create", "payload": {"name": "Следопыт Боба"}}))
        bob_pc = recv_until(b, lambda m: m.get("cmd_id") == "f03-bob-pc")["payload"]["character"]
        bob_obs_ev = run(g, "f03-bob-obs", "token.add", {"x": 105, "y": 175, "character_id": bob_pc["id"], "owner_id": bob["id"]})
        bob_obs_id = bob_obs_ev["payload"]["token"]["id"]

        g.send_text(json.dumps({"id": "f03-char", "name": "character.create", "payload": {"name": "Дракон", "system": "mob"}}))
        mob = recv_until(g, lambda m: m.get("cmd_id") == "f03-char")["payload"]["character"]
        g.send_text(json.dumps({
            "name": "character.update",
            "payload": {"id": mob["id"], "set": {"portrait": portrait_url, "token_image": tok1_url, "notes": priv_url}},
        }))
        recv_until(g, lambda m: m.get("type") == "character" and m["character"]["id"] == mob["id"] and m["character"]["data"].get("token_image") == tok1_url)
        recv_until(b, lambda m: m.get("type") == "tokens_refresh")

        # Also create Alice-owned companion with its own token_image to verify own token under fog
        own_img_name, own_img_url = make_upload(b"own-companion-img")
        g.send_text(json.dumps({
            "id": "f03-pet", "name": "character.create",
            "payload": {"name": "Сова Алисы", "system": "mob", "role": "companion", "owner_id": alice["id"]},
        }))
        pet = recv_until(g, lambda m: m.get("cmd_id") == "f03-pet")["payload"]["character"]
        g.send_text(json.dumps({"name": "character.update", "payload": {"id": pet["id"], "set": {"token_image": own_img_url}}}))
        recv_until(g, lambda m: m.get("type") == "character" and m["character"]["id"] == pet["id"] and m["character"]["data"].get("token_image") == own_img_url)

        mob_tok_id = None
        pet_tok_id = None
        wall_id = None
        try:
            mob_tok_id = run(g, "f03-mob-tok", "token.add", {"x": 455, "y": 105, "character_id": mob["id"]})["payload"]["token"]["id"]
            pet_tok_id = run(g, "f03-pet-tok", "token.add", {"x": 455, "y": 245, "character_id": pet["id"]})["payload"]["token"]["id"]
            # Clear pending upload grants so ONLY referenced ACL counts
            media_access._pending.clear()

            # 1. Separate token_image: visible foreign token grants token_image (200), NOT overridden portrait (404) or private note (404)
            assert client.get(tok1_url, headers=bob["headers"]).status_code == 200
            assert client.get(portrait_url, headers=bob["headers"]).status_code == 404
            assert client.get(priv_url, headers=bob["headers"]).status_code == 404
            # GM always sees all campaign images
            assert client.get(tok1_url, headers=gm).status_code == 200
            assert client.get(portrait_url, headers=gm).status_code == 200
            assert client.get(priv_url, headers=gm).status_code == 200

            # 2. Swap token_image -> new image allowed (200), old image denied (404)
            grant_uploaded(client, gm, tok2_name)
            g.send_text(json.dumps({"name": "character.update", "payload": {"id": mob["id"], "set": {"token_image": tok2_url}}}))
            recv_until(g, lambda m: m.get("type") == "character" and m["character"]["data"].get("token_image") == tok2_url)
            media_access._pending.clear()
            assert client.get(tok2_url, headers=bob["headers"]).status_code == 200
            assert client.get(tok1_url, headers=bob["headers"]).status_code == 404
            assert client.get(portrait_url, headers=bob["headers"]).status_code == 404

            # 3. Fallback to portrait when token_image cleared -> portrait becomes 200, old token_image 404, private still 404
            g.send_text(json.dumps({"name": "character.update", "payload": {"id": mob["id"], "set": {"token_image": None}}}))
            recv_until(g, lambda m: m.get("type") == "character" and m["character"]["data"].get("token_image") is None)
            media_access._pending.clear()
            assert client.get(portrait_url, headers=bob["headers"]).status_code == 200
            assert client.get(tok2_url, headers=bob["headers"]).status_code == 404
            assert client.get(priv_url, headers=bob["headers"]).status_code == 404

            # Restore token_image for visibility tests
            grant_uploaded(client, gm, tok1_name)
            g.send_text(json.dumps({"name": "character.update", "payload": {"id": mob["id"], "set": {"token_image": tok1_url}}}))
            recv_until(g, lambda m: m.get("type") == "character" and m["character"]["data"].get("token_image") == tok1_url)
            media_access._pending.clear()
            assert client.get(tok1_url, headers=bob["headers"]).status_code == 200

            # 4. GM layer hides token_image (404), returning to tokens reveals it (200)
            run(g, "f03-gm-hide", "token.update", {"id": mob_tok_id, "layer": "gm"})
            assert client.get(tok1_url, headers=bob["headers"]).status_code == 404
            run(g, "f03-gm-show", "token.update", {"id": mob_tok_id, "layer": "tokens"})
            assert client.get(tok1_url, headers=bob["headers"]).status_code == 200

            # 5. Fog of War hides foreign token_image (404), while Alice still sees her own companion's token_image (200)
            run(g, "f03-fog-on", "fog.cover", {"x": 380, "y": 40, "w": 200, "h": 300})
            assert client.get(tok1_url, headers=bob["headers"]).status_code == 404
            assert client.get(own_img_url, headers=bob["headers"]).status_code == 404
            assert client.get(own_img_url, headers=alice["headers"]).status_code == 200
            run(g, "f03-fog-off", "fog.clear", {})
            assert client.get(tok1_url, headers=bob["headers"]).status_code == 200

            # 6. LOS obstruction when EXPERIMENTAL_VISIBILITY=True
            if exp_vis:
                wall_ev = run(g, "f03-wall", "wall.add", {"x1": 280, "y1": 0, "x2": 280, "y2": 600, "kind": "wall"})
                wall_id = wall_ev["payload"]["wall"]["id"]
                assert client.get(tok1_url, headers=bob["headers"]).status_code == 404
                run(g, "f03-wall-rm", "wall.remove", {"id": wall_id})
                wall_id = None
                assert client.get(tok1_url, headers=bob["headers"]).status_code == 200

            # 7. Cross-campaign isolation: GM session in a different campaign cannot read campaign A's token_image
            from sqlalchemy import delete
            from app import auth
            from app.db import SessionLocal
            from app.models import AuthSession

            async def make_foreign_gm():
                async with SessionLocal() as db:
                    other_c = Campaign(id="other-camp-f03", name="Other")
                    db.add(other_c)
                    await db.flush()
                    other_u = await auth.create_user(db, other_c, "OtherGM", "synthetic-pw", is_gm=True)
                    raw_tok = await auth.create_session(db, other_u)
                    await db.commit()
                    return other_c.id, other_u.id, raw_tok

            fcid, fuid, fraw = client.portal.call(make_foreign_gm)
            try:
                foreign_headers = {"cookie": f"{auth.SESSION_COOKIE}={fraw}"}
                assert client.get(tok1_url, headers=foreign_headers).status_code == 404
            finally:
                async def clean_foreign():
                    async with SessionLocal() as db:
                        await db.execute(delete(AuthSession).where(AuthSession.user_id == fuid))
                        await db.execute(delete(User).where(User.id == fuid))
                        await db.execute(delete(Campaign).where(Campaign.id == fcid))
                        await db.commit()
                client.portal.call(clean_foreign)
        finally:
            if wall_id:
                run(g, "f03-clean-wall", "wall.remove", {"id": wall_id})
            run(g, "f03-clean-fog", "fog.clear", {})
            for tid in (mob_tok_id, pet_tok_id, bob_obs_id):
                if tid:
                    run(g, f"f03-rm-{tid[:8]}", "token.remove", {"id": tid})
            for cid in (mob["id"], pet["id"], bob_pc["id"]):
                g.send_text(json.dumps({"name": "character.delete", "payload": {"id": cid}}))
                recv_until(g, lambda m: m.get("type") == "character_deleted" and m["id"] == cid)


@pytest.mark.parametrize("exp_vis", [False, True])
def test_pb21_b2_f08_legacy_null_state_json_lazy_init_and_acl(client, gm, two_players, scene_id, monkeypatch, exp_vis):
    """PB21-B2-F08: authorized player owning both mob template and legacy token (state_json=NULL)
    keeps combat access, lazily initializes state without resetting HP, preserves initialized siblings,
    rejects corrupted state_json, and blocks unauthorized/shared/mismatched tokens under both visibility modes."""
    from sqlalchemy import update as sa_update
    from app import config
    from app.db import SessionLocal

    monkeypatch.setattr(config, "EXPERIMENTAL_VISIBILITY", exp_vis)
    alice, bob = two_players

    with client.websocket_connect(f"/ws/scene/{scene_id}", headers=gm) as g, \
         client.websocket_connect(f"/ws/scene/{scene_id}", headers=alice["headers"]) as a, \
         client.websocket_connect(f"/ws/scene/{scene_id}", headers=bob["headers"]) as b:
        g.receive_json(); a.receive_json(); b.receive_json()
        run(g, "f08-clear-fog", "fog.clear", {})
        recv_until(a, lambda m: m.get("cmd_id") == "f08-clear-fog")
        recv_until(b, lambda m: m.get("cmd_id") == "f08-clear-fog")

        created_tokens = []
        created_chars = []
        try:
            # Create dnd5e PC observers for Alice & Bob so LOS works under EXPERIMENTAL_VISIBILITY=True
            a.send_text(json.dumps({"id": "f08-a-pc", "name": "character.create", "payload": {"name": "Алиса"}}))
            a_pc = recv_until(a, lambda m: m.get("cmd_id") == "f08-a-pc")["payload"]["character"]
            created_chars.append(a_pc["id"])
            b.send_text(json.dumps({"id": "f08-b-pc", "name": "character.create", "payload": {"name": "Боб"}}))
            b_pc = recv_until(b, lambda m: m.get("cmd_id") == "f08-b-pc")["payload"]["character"]
            created_chars.append(b_pc["id"])

            a_obs = run(g, "f08-a-obs", "token.add", {"x": 105, "y": 105, "character_id": a_pc["id"], "owner_id": alice["id"]})["payload"]["token"]
            b_obs = run(g, "f08-b-obs", "token.add", {"x": 105, "y": 175, "character_id": b_pc["id"], "owner_id": bob["id"]})["payload"]["token"]
            created_tokens.extend([a_obs["id"], b_obs["id"]])

            # GM creates Alice-owned companion template with max HP 24, 1 resource (max 2), 1st-level slots (total 3)
            g.send_text(json.dumps({
                "id": "f08-comp",
                "name": "character.create",
                "payload": {"name": "Волк Legacy", "system": "mob", "role": "companion", "owner_id": alice["id"]},
            }))
            comp = recv_until(g, lambda m: m.get("cmd_id") == "f08-comp")["payload"]["character"]
            created_chars.append(comp["id"])
            g.send_text(json.dumps({
                "name": "character.update",
                "payload": {"id": comp["id"], "set": {"hp.max": 24, "slots.1.total": 3}},
            }))
            recv_until(g, lambda m: m.get("type") == "character" and m["character"]["id"] == comp["id"] and m["character"]["data"].get("hp", {}).get("max") == 24)
            g.send_text(json.dumps({
                "name": "character.list",
                "payload": {"id": comp["id"], "path": "resources", "op": "add", "item": {"name": "Рывок", "max": 2, "rest": "short"}},
            }))
            comp_res = recv_until(g, lambda m: m.get("type") == "character" and m["character"]["id"] == comp["id"] and len(m["character"]["data"].get("resources", [])) == 1)["character"]
            res_id = comp_res["data"]["resources"][0]["id"]

            # Place 5 tokens linked to Alice's companion:
            # 1) legacy_tok: Alice-owned, hp=18, migrated state_json=NULL
            # 2) init_tok: Alice-owned, already initialized (hp=20, temp_hp=5, resource=1)
            # 3) shared_tok: owner_id=None, state_json=NULL
            # 4) mismatch_tok: owner_id=bob, state_json=NULL
            # 5) corrupt_tok: Alice-owned, corrupted state_json
            legacy_tok = run(g, "f08-t-legacy", "token.add", {"x": 245, "y": 105, "character_id": comp["id"], "owner_id": alice["id"]})["payload"]["token"]
            init_tok = run(g, "f08-t-init", "token.add", {"x": 315, "y": 105, "character_id": comp["id"], "owner_id": alice["id"]})["payload"]["token"]
            shared_tok = run(g, "f08-t-shared", "token.add", {"x": 385, "y": 105, "character_id": comp["id"], "owner_id": None})["payload"]["token"]
            mismatch_tok = run(g, "f08-t-mismatch", "token.add", {"x": 455, "y": 105, "character_id": comp["id"], "owner_id": bob["id"]})["payload"]["token"]
            corrupt_tok = run(g, "f08-t-corrupt", "token.add", {"x": 525, "y": 105, "character_id": comp["id"], "owner_id": alice["id"]})["payload"]["token"]
            created_tokens.extend([legacy_tok["id"], init_tok["id"], shared_tok["id"], mismatch_tok["id"], corrupt_tok["id"]])

            # Initialize init_tok with real mutations (hp=20, temp_hp=5, resource=1)
            run(a, "f08-init-dmg", "token.state", {"id": init_tok["id"], "op": "damage", "amount": 4})
            run(a, "f08-init-tmp", "token.state", {"id": init_tok["id"], "op": "temp_hp", "amount": 5, "mode": "grant"})
            run(a, "f08-init-res", "token.state", {"id": init_tok["id"], "op": "resource", "resource_id": res_id, "delta": -1})

            # Simulate migrated legacy NULL state_json (preserving existing hp=18) and corrupted state_json
            async def seed_legacy_rows():
                async with SessionLocal() as db:
                    await db.execute(sa_update(Token).where(Token.id == legacy_tok["id"]).values(hp=18, state_json=None))
                    await db.execute(sa_update(Token).where(Token.id == shared_tok["id"]).values(hp=19, state_json=None))
                    await db.execute(sa_update(Token).where(Token.id == mismatch_tok["id"]).values(hp=17, state_json=None))
                    await db.execute(sa_update(Token).where(Token.id == corrupt_tok["id"]).values(hp=21, state_json="{corrupted"))
                    await db.commit()

            # Drain every recipient's accepted FIFO before bypassing the normal
            # mutation/publication lifecycle with raw legacy-fixture SQL. A stale
            # queued token frame correctly fails its LOS witness with 1013.
            async def drain_fixture_delivery():
                import asyncio
                from app.hub import hub
                from app.campaign_lifecycle import operation
                # Capture after the preceding command has finished its complete
                # fanout, then release admission so queued writers can drain.
                async with operation():
                    receipts = [d.last_receipt for d in hub._deliveries.values() if d.last_receipt is not None]
                async with asyncio.timeout(5):
                    assert all(await asyncio.gather(*receipts))
            client.portal.call(drain_fixture_delivery)
            client.portal.call(seed_legacy_rows)

            # Verify REST projection (token_for) BEFORE first mutation
            alice_tokens = {t["id"]: t for t in client.get(f"/api/scenes/{scene_id}", headers=alice["headers"]).json()["tokens"]}
            bob_tokens = {t["id"]: t for t in client.get(f"/api/scenes/{scene_id}", headers=bob["headers"]).json()["tokens"]}

            assert alice_tokens[legacy_tok["id"]]["hp"] == 18
            assert alice_tokens[legacy_tok["id"]]["instance_state"] is None
            assert alice_tokens[init_tok["id"]]["hp"] == 20
            assert alice_tokens[init_tok["id"]]["instance_state"]["temp_hp"] == 5
            assert alice_tokens[init_tok["id"]]["instance_state"]["resources"][res_id] == 1
            assert alice_tokens[shared_tok["id"]]["hp"] is None and alice_tokens[shared_tok["id"]]["instance_state"] is None
            assert alice_tokens[mismatch_tok["id"]]["hp"] is None and alice_tokens[mismatch_tok["id"]]["instance_state"] is None

            for tid in (legacy_tok["id"], init_tok["id"], shared_tok["id"], mismatch_tok["id"], corrupt_tok["id"]):
                assert bob_tokens[tid]["hp"] is None and bob_tokens[tid]["instance_state"] is None

            # 1 & 2. Authorized player executes first combat mutation on legacy token (NULL state_json -> lazy init, hp 18 -> 13)
            ev = run(a, "f08-legacy-dmg", "token.state", {"id": legacy_tok["id"], "op": "damage", "amount": 5})
            assert ev["type"] == "event"
            updated = ev["payload"]["token"]
            assert updated["hp"] == 13
            assert updated["instance_state"] == {"v": 1, "temp_hp": 0, "resources": {res_id: 2}, "slots": {"1": 3}}

            # 3. Persisted state in SQLite matches & already-initialized sibling is untouched
            async def read_persisted():
                async with SessionLocal() as db:
                    lt = await db.get(Token, legacy_tok["id"])
                    it = await db.get(Token, init_tok["id"])
                    return lt.hp, json.loads(lt.state_json), it.hp, json.loads(it.state_json)

            l_hp, l_state, i_hp, i_state = client.portal.call(read_persisted)
            assert l_hp == 13 and l_state == {"v": 1, "temp_hp": 0, "resources": {res_id: 2}, "slots": {"1": 3}}
            assert i_hp == 20 and i_state["temp_hp"] == 5 and i_state["resources"][res_id] == 1

            # 4, 5, 6. Negative ACL: unauthorized player (Bob), shared token (Alice), mismatched owners (Alice & Bob)
            for ws, cid, tid in [
                (b, "f08-bob-legacy", legacy_tok["id"]),
                (b, "f08-bob-init", init_tok["id"]),
                (b, "f08-bob-shared", shared_tok["id"]),
                (b, "f08-bob-mismatch", mismatch_tok["id"]),
                (a, "f08-alice-shared", shared_tok["id"]),
                (a, "f08-alice-mismatch", mismatch_tok["id"]),
            ]:
                err = run(ws, cid, "token.state", {"id": tid, "op": "damage", "amount": 1})
                assert err["type"] == "error", f"{cid} must be rejected"

            # Corrupted state_json is NEVER treated as valid empty state
            corrupt_err = run(a, "f08-alice-corrupt", "token.state", {"id": corrupt_tok["id"], "op": "damage", "amount": 1})
            assert corrupt_err["type"] == "error" and "повреждённое состояние" in corrupt_err["message"]
        finally:
            for tid in created_tokens:
                run(g, f"f08-rm-{tid[:8]}", "token.remove", {"id": tid})
            for cid in created_chars:
                g.send_text(json.dumps({"name": "character.delete", "payload": {"id": cid}}))
                recv_until(g, lambda m: m.get("type") == "character_deleted" and m["id"] == cid)
