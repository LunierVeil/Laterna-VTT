"""Дымовой тест бэкенда. Запускать при живом сервере на :8000.

    python server/smoke_test.py

Проверяет то, что сломать проще всего: вход и сессии, порядок seq,
подтверждение команды по cmd_id, блокировку движения стеной, серверный
бросок и то, что скрытая сцена не утекает игроку.

ГМ входит по ключу (LANTERNA_GM_KEY или server/gm_key.txt). Аккаунт
мастера тест не создаёт - иначе на свежем сервере пароль мастера стал бы
паролем из теста. Игрока тест заводит по приглашению и в конце удаляет.
"""

from __future__ import annotations

import asyncio
from contextlib import closing, asynccontextmanager
import hashlib
import json
import os
import secrets
import sqlite3
import sys
from urllib.parse import urlencode
from pathlib import Path

import httpx
import websockets


BASE = "http://127.0.0.1:8000"
WS = "ws://127.0.0.1:8000"


SESSION = "lanterna_session"


class ContextHTTP(httpx.AsyncClient):
    """Normal PB-10 client protocol; no server-side testing exemption."""
    async def request(self, method, url, **kwargs):
        headers = dict(kwargs.pop("headers", {}) or {})
        if "/api/" in str(url) and not str(url).endswith(("/api/bootstrap", "/api/health")):
            boot = await super().request("GET", f"{BASE}/api/bootstrap", headers=headers)
            assert boot.status_code == 200, boot.text
            ctx = boot.json()
            defaults = {"Origin": BASE, "X-Laterna-Request": "1",
                        "X-Laterna-Campaign-Id": ctx["campaign_id"],
                        "X-Laterna-Campaign-Generation": str(ctx["generation"])}
            if ctx.get("csrf"):
                defaults["X-Laterna-CSRF"] = ctx["csrf"]
            headers = {**defaults, **headers}
        return await super().request(method, url, headers=headers, **kwargs)


@asynccontextmanager
async def connect(url, **kwargs):
    async with httpx.AsyncClient() as client:
        boot = await client.get(f"{BASE}/api/bootstrap", headers=kwargs.get("additional_headers"))
        assert boot.status_code == 200, boot.text
        ctx = boot.json()
    query = urlencode({"campaign_id": ctx["campaign_id"], "generation": ctx["generation"]})
    async with websockets.connect(f"{url}?{query}", **kwargs) as socket:
        yield socket


def gm_key() -> str:
    return os.getenv("LANTERNA_GM_KEY") or (Path(__file__).parent / "gm_key.txt").read_text().strip()


def session_header(response: httpx.Response) -> dict:
    return {"Cookie": f"{SESSION}={response.cookies[SESSION]}"}


def sqlite_path() -> Path | None:
    """База сервера, если это SQLite (как у сервера: DATABASE_URL или ./lanterna.db)."""
    url = os.getenv("DATABASE_URL", "sqlite+aiosqlite:///./lanterna.db")
    if not url.startswith("sqlite"):
        return None
    path = Path(url.split("///", 1)[1])
    return path if path.is_absolute() else Path(__file__).parent / path


async def cmd(ws, cmd_id: str, name: str, payload: dict) -> None:
    await ws.send(json.dumps({"type": "cmd", "id": cmd_id, "name": name, "payload": payload}))


async def recv_until(ws, predicate, timeout=5.0):
    async def _loop():
        while True:
            msg = json.loads(await ws.recv())
            if predicate(msg):
                return msg

    return await asyncio.wait_for(_loop(), timeout)


async def main() -> int:
    async with ContextHTTP() as client:
        # 0. Без входа - ни REST, ни сокет
        assert (await client.get(f"{BASE}/api/campaign")).status_code == 401
        r = await client.post(f"{BASE}/api/gm/login", json={"key": gm_key()})
        if r.status_code == 403:
            print("ключ ГМ не подошёл")
            return 1
        if r.json().get("needs_setup"):
            print("на сервере ещё нет аккаунта мастера - создай его по ссылке из ./dev.sh gm")
            return 1
        gm_auth = session_header(r)
        scene_id = (await client.get(f"{BASE}/api/campaign", headers=gm_auth)).json()["active_scene_id"]
    print(f"сцена {scene_id}, ГМ вошёл по ключу")

    async with connect(f"{WS}/ws/scene/{scene_id}") as anon:
        assert json.loads(await anon.recv())["type"] == "auth_required"
    print("без входа сокет не пускает")

    # Временный игрок по приглашению: ГМ даёт ссылку, игрок сам задаёт
    # имя и пароль.
    player_name = f"smoke-{secrets.token_hex(3)}"
    password = secrets.token_urlsafe(12)

    async def invite(payload: dict) -> str:
        async with connect(f"{WS}/ws/scene/{scene_id}", additional_headers=gm_auth) as gm:
            await cmd(gm, "inv", "invite.create", payload)
            return (await recv_until(gm, lambda m: m.get("type") == "reply"))["payload"]["token"]

    token = await invite({})
    async with ContextHTTP() as client:
        info = (await client.post(f"{BASE}/api/invite/info", json={"token": token})).json()
        assert info == {"kind": "join"}, info
        r = await client.post(
            f"{BASE}/api/invite/accept", json={"token": token, "name": player_name, "password": password}
        )
        assert r.status_code == 200, r.text
        player_id = r.json()["id"]
        old_auth = session_header(r)
        again = await client.post(
            f"{BASE}/api/invite/accept", json={"token": token, "name": "x", "password": password}
        )
        assert again.status_code == 404, "приглашение сработало дважды"
        bad = await client.post(f"{BASE}/api/login", json={"name": player_name, "password": "wrong-pass"})
        assert bad.status_code == 401, bad.status_code
        r = await client.post(f"{BASE}/api/login", json={"name": player_name, "password": password})
        assert r.status_code == 200, r.text
    print(f"игрок {player_name} создан по приглашению, ссылка одноразовая, вход ok")

    # Сброс пароля по ссылке: старая сессия перестаёт действовать.
    token = await invite({"user_id": player_id})
    password = secrets.token_urlsafe(12)
    async with ContextHTTP() as client:
        info = (await client.post(f"{BASE}/api/invite/info", json={"token": token})).json()
        assert info == {"kind": "reset", "name": player_name}, info
        r = await client.post(f"{BASE}/api/invite/accept", json={"token": token, "password": password})
        assert r.status_code == 200, r.text
        assert (await client.get(f"{BASE}/api/me", headers=old_auth)).json() is None, "старая сессия жива"
        player_auth = session_header(r)
    print("сброс пароля по ссылке: старая сессия закрыта, новый пароль подходит")

    # Просроченная сессия. Месяц ждать тест не может, поэтому старит свою
    # же свежую сессию прямо в базе. Не SQLite (Postgres в docker) - пропуск.
    db_path = sqlite_path()
    async with ContextHTTP() as client:
        r = await client.post(f"{BASE}/api/login", json={"name": player_name, "password": password})
        token = r.cookies[SESSION]
        if db_path and db_path.is_file():
            digest = hashlib.sha256(token.encode()).hexdigest()
            with closing(sqlite3.connect(db_path)) as db, db:
                if os.name == "nt":
                    assert db.execute("PRAGMA journal_mode=PERSIST").fetchone() == ("persist",)
                    db.execute("PRAGMA synchronous=EXTRA")
                db.execute(
                    "UPDATE sessions SET created_at = '2000-01-01 00:00:00.000000' WHERE token_hash = ?",
                    (digest,),
                )
            assert (await client.get(f"{BASE}/api/me", headers=session_header(r))).json() is None
            with closing(sqlite3.connect(db_path)) as db:
                left = db.execute("SELECT count(*) FROM sessions WHERE token_hash = ?", (digest,)).fetchone()[0]
            assert left == 0, "просроченная сессия не удалена"
            print("просроченная сессия не пускает и удаляется")
        else:
            print("просроченная сессия: пропущено (база не SQLite или не найдена)")

    # Websocket с чужого сайта - отказ; со своего адреса - пускает.
    try:
        async with connect(
            f"{WS}/ws/scene/{scene_id}", additional_headers=player_auth, origin="http://evil.example"
        ):
            raise AssertionError("сокет с чужим Origin пустили")
    except websockets.exceptions.InvalidStatus as exc:
        assert exc.response.status_code == 403, exc.response.status_code
    async with connect(
        f"{WS}/ws/scene/{scene_id}", additional_headers=player_auth, origin=BASE
    ) as ws:
        assert json.loads(await ws.recv())["type"] == "snapshot"
    print("чужой Origin - отказ, свой - пускает")

    # Выход закрывает сокеты этой сессии, но не другие входы игрока.
    async with ContextHTTP() as client:
        a = session_header(await client.post(f"{BASE}/api/login", json={"name": player_name, "password": password}))
        b = session_header(await client.post(f"{BASE}/api/login", json={"name": player_name, "password": password}))
    async with connect(f"{WS}/ws/scene/{scene_id}", additional_headers=a) as wa, \
            connect(f"{WS}/ws/scene/{scene_id}", additional_headers=b) as wb:
        await wa.recv()
        await wb.recv()
        async with ContextHTTP() as client:
            await client.post(f"{BASE}/api/logout", headers=a)
        await recv_until(wa, lambda m: m.get("type") == "auth_required")
        async with ContextHTTP() as client:
            assert (await client.get(f"{BASE}/api/me", headers=b)).json() is not None, "задело другой вход"
    print("выход закрыл сокет своей сессии, другой вход жив")

    # Лист персонажа: игрок видит и правит только свой, ГМ - любой.
    async with connect(f"{WS}/ws/scene/{scene_id}", additional_headers=gm_auth) as gm, \
            connect(f"{WS}/ws/scene/{scene_id}", additional_headers=player_auth) as pl:
        await cmd(gm, "ch1", "character.create", {"name": "smoke: лист ГМ"})
        char_id = (await recv_until(gm, lambda m: m.get("type") == "reply"))["payload"]["character"]["id"]
        try:
            await cmd(pl, "ch2", "character.update", {"id": char_id, "set": {"vitals.hp.current": 1}})
            err = await recv_until(pl, lambda m: m.get("type") == "error")
            assert "нет такого" in err["message"], err
            async with ContextHTTP(headers=player_auth) as client:
                ids = [c["id"] for c in (await client.get(f"{BASE}/api/characters")).json()]
            assert char_id not in ids, "игрок видит чужой лист"
            # Привязать свой токен к чужому листу игрок не может.
            await cmd(pl, "ch2b", "token.add", {"x": 35, "y": 35})
            tok_id = (await recv_until(pl, lambda m: m.get("name") == "token.added"))["payload"]["token"]["id"]
            await cmd(pl, "ch2c", "token.update", {"id": tok_id, "character_id": char_id})
            err = await recv_until(pl, lambda m: m.get("type") == "error" and m.get("cmd_id") == "ch2c")
            assert "нет такого" in err["message"], err
            await cmd(gm, "ch2d", "token.update", {"id": tok_id, "character_id": char_id})
            linked = await recv_until(gm, lambda m: m.get("name") == "token.updated")
            assert linked["payload"]["token"]["character_id"] == char_id, linked
            await cmd(gm, "ch2e", "token.remove", {"id": tok_id})
            await cmd(gm, "ch3", "character.update", {"id": char_id, "set": {"vitals.hp.current": 7}})
            # Первым мог прийти лист сразу после создания - ждём именно правку.
            saved = await recv_until(
                gm, lambda m: m.get("type") == "character" and "vitals" in m["character"]["data"]
            )
            assert saved["character"]["data"]["vitals"]["hp"]["current"] == 7, saved
        finally:
            await cmd(gm, "ch4", "character.delete", {"id": char_id})
            await recv_until(gm, lambda m: m.get("type") == "character_deleted")
    print("чужой лист игрок не видит, не правит и не привязывает к токену; ГМ - может")

    # Бой: игрок заканчивает только свой ход и правит только свою строку.
    async with connect(f"{WS}/ws/scene/{scene_id}", additional_headers=gm_auth) as gm, \
            connect(f"{WS}/ws/scene/{scene_id}", additional_headers=player_auth) as pl:
        async def combat(ws, cmd_id, name, payload):
            await cmd(ws, cmd_id, name, payload)
            return await recv_until(ws, lambda m: m.get("cmd_id") == cmd_id)

        tokens = []
        for ws, cid in ((gm, "b1"), (pl, "b2")):
            ev = await combat(ws, cid, "token.add", {"x": 35, "y": 105})
            tokens.append(ev["payload"]["token"]["id"])
        try:
            await combat(gm, "b3", "combat.add", {"token_id": tokens[0]})
            err = await combat(pl, "b4", "combat.add", {"token_id": tokens[0]})
            assert err["type"] == "error", err  # чужой токен в бой не добавить
            assert (await combat(pl, "b5-denied", "combat.add", {"token_id": tokens[1]}))["type"] == "error"
            ev = await combat(gm, "b5", "combat.add", {"token_id": tokens[1]})
            entries = {e["token_id"]: e["id"] for e in ev["payload"]["combat"]["entries"]}
            await combat(gm, "b6", "combat.set", {"entry_id": entries[tokens[0]], "init": 20})
            assert (await combat(pl, "b7-denied", "combat.roll", {"entry_id": entries[tokens[1]], "bonus": -15}))["type"] == "error"
            await combat(gm, "b7", "combat.roll", {"entry_id": entries[tokens[1]], "bonus": -15})
            err = await combat(pl, "b8", "combat.set", {"entry_id": entries[tokens[0]], "init": 1})
            assert err["type"] == "error", err  # чужую инициативу не поправить
            ev = await combat(gm, "b9", "combat.next", {})
            assert ev["payload"]["combat"]["current"] == entries[tokens[0]], ev  # первым - инициатива 20
            err = await combat(pl, "b10", "combat.next", {})
            assert err["type"] == "error", err  # чужой ход не закончить
            ev = await combat(gm, "b11", "combat.next", {})
            assert ev["payload"]["combat"]["current"] == entries[tokens[1]], ev
            assert (await combat(pl, "b12-denied", "combat.next", {}))["type"] == "error"
            ev = await combat(gm, "b12", "combat.next", {})
            assert ev["type"] == "event" and ev["payload"]["combat"]["round"] == 2, ev
        finally:
            await combat(gm, "b13", "combat.end", {})
            for i, t in enumerate(tokens):
                await combat(gm, f"b14{i}", "token.remove", {"id": t})
    print("бой: инициативой управляет только ГМ, включая токен игрока и завершение его хода")

    # Слой ГМ: скрытый токен игроку не уходит - ни в событиях, ни в снапшоте.
    async with connect(f"{WS}/ws/scene/{scene_id}", additional_headers=gm_auth) as gm, \
            connect(f"{WS}/ws/scene/{scene_id}", additional_headers=player_auth) as pl:
        await gm.recv(), await pl.recv()  # снапшоты

        def seen(m):
            return m.get("type") == "event"

        await cmd(gm, "h1", "token.add", {"x": 35, "y": 175, "name": "smoke: засада", "layer": "gm"})
        ev_gm = await recv_until(gm, lambda m: m.get("cmd_id") == "h1")
        hid = ev_gm["payload"]["token"]["id"]
        ev_pl = await recv_until(pl, seen)
        assert ev_pl["name"] == "noop" and ev_pl["seq"] == ev_gm["seq"] and not ev_pl["payload"], ev_pl
        try:
            async with ContextHTTP(headers=player_auth) as client:
                snap = (await client.get(f"{BASE}/api/scenes/{scene_id}")).json()
            assert hid not in [t["id"] for t in snap["tokens"]], "скрытый токен в снапшоте игрока"
            assert "засада" not in json.dumps(snap, ensure_ascii=False), "имя скрытого токена утекло"

            await cmd(gm, "h2", "token.move", {"id": hid, "x": 105, "y": 175})
            ev_pl = await recv_until(pl, seen)
            assert ev_pl["name"] == "noop", ev_pl

            await cmd(gm, "h3", "combat.add", {"token_id": hid})
            ev_pl = await recv_until(pl, seen)
            assert ev_pl["name"] == "combat.updated" and ev_pl["payload"]["combat"]["entries"] == [], ev_pl
            await cmd(gm, "h4", "combat.end", {})
            await recv_until(pl, seen)

            await cmd(gm, "h5", "token.update", {"id": hid, "layer": "tokens"})
            ev_pl = await recv_until(pl, seen)
            assert ev_pl["name"] == "token.added" and ev_pl["payload"]["token"]["id"] == hid, ev_pl

            await cmd(gm, "h6", "token.update", {"id": hid, "layer": "gm"})
            ev_pl = await recv_until(pl, seen)
            assert ev_pl["name"] == "token.removed" and ev_pl["payload"] == {"id": hid}, ev_pl

            await cmd(pl, "h7", "token.add", {"x": 175, "y": 175, "layer": "gm"})
            own = await recv_until(pl, lambda m: m.get("cmd_id") == "h7")
            assert own["payload"]["token"]["layer"] == "tokens", "игрок поставил скрытый токен"
            await cmd(pl, "h8", "token.update", {"id": own["payload"]["token"]["id"], "layer": "gm"})
            err = await recv_until(pl, lambda m: m.get("cmd_id") == "h8")
            assert err["type"] == "error", err
            await cmd(pl, "h9", "token.remove", {"id": own["payload"]["token"]["id"]})
            await recv_until(pl, lambda m: m.get("cmd_id") == "h9")
        finally:
            await cmd(gm, "h10", "token.remove", {"id": hid})
            ev_pl = await recv_until(pl, seen)
            assert ev_pl["name"] == "noop", ev_pl  # удаление скрытого - тоже не видно
    print("слой ГМ: скрытый токен игроку - пустое событие и нет в снапшоте; показ/скрытие - added/removed; засада не в трекере")

    # Двери: закрытая и запертая блокируют, открывает любой, запирает ГМ.
    async with connect(f"{WS}/ws/scene/{scene_id}", additional_headers=gm_auth) as gm, \
            connect(f"{WS}/ws/scene/{scene_id}", additional_headers=player_auth) as pl:
        async def run(ws, cid, name, payload):
            await cmd(ws, cid, name, payload)
            return await recv_until(ws, lambda m: m.get("cmd_id") == cid)

        door = (await run(gm, "d1", "wall.add", {"x1": 280, "y1": 560, "x2": 280, "y2": 630, "kind": "door"}))["payload"]["wall"]
        tok = (await run(pl, "d2", "token.add", {"x": 245, "y": 595}))["payload"]["token"]
        try:
            assert (await run(pl, "d3", "token.move", {"id": tok["id"], "x": 315, "y": 595}))["type"] == "error"
            assert (await run(pl, "d4", "wall.door", {"id": door["id"], "state": "open"}))["type"] == "event"
            assert (await run(pl, "d5", "token.move", {"id": tok["id"], "x": 315, "y": 595}))["type"] == "event"
            assert (await run(pl, "d6", "token.move", {"id": tok["id"], "x": 245, "y": 595}))["type"] == "event"
            assert (await run(gm, "d7", "wall.door", {"id": door["id"], "state": "locked"}))["type"] == "event"
            err = await run(pl, "d8", "wall.door", {"id": door["id"], "state": "open"})
            assert err["type"] == "error" and "заперта" in err["message"], err
            assert (await run(pl, "d9", "token.move", {"id": tok["id"], "x": 315, "y": 595}))["type"] == "error"
        finally:
            await run(pl, "d10", "token.remove", {"id": tok["id"]})
            await run(gm, "d11", "wall.remove", {"id": door["id"]})
    print("двери: закрытая и запертая не пускают, открытая пускает; запереть и отпереть может только ГМ")

    # Скрытый бросок мастера: игроку - заглушка без цифр, и вживую, и в истории.
    async with connect(f"{WS}/ws/scene/{scene_id}", additional_headers=gm_auth) as gm, \
            connect(f"{WS}/ws/scene/{scene_id}", additional_headers=player_auth) as pl:
        await gm.recv(), await pl.recv()  # снапшоты
        await cmd(gm, "r1", "chat.say", {"text": "/gr 1d20+7"})
        got_gm = await recv_until(gm, lambda m: m.get("type") == "chat")
        got_pl = await recv_until(pl, lambda m: m.get("type") == "chat")
        assert got_gm["message"]["roll"]["hidden"] and got_gm["message"]["roll"]["formula"] == "1d20+7", got_gm
        assert got_pl["message"]["kind"] == "hidden_roll" and got_pl["message"]["roll"] is None, got_pl
        assert "1d20" not in json.dumps(got_pl) and got_pl["message"]["text"] == "", got_pl
        await cmd(gm, "r2", "dice.roll", {"formula": "2d6", "label": "Гоблин - урон", "hidden": True})
        got_pl = await recv_until(pl, lambda m: m.get("type") == "chat")
        assert got_pl["message"]["kind"] == "hidden_roll" and "Гоблин" not in json.dumps(got_pl, ensure_ascii=False), got_pl
        await cmd(pl, "r3", "chat.say", {"text": "/gr 1d20"})
        err = await recv_until(pl, lambda m: m.get("cmd_id") == "r3")
        assert err["type"] == "error", err
        await cmd(pl, "r4", "dice.roll", {"formula": "1d20", "hidden": True})
        err = await recv_until(pl, lambda m: m.get("cmd_id") == "r4")
        assert err["type"] == "error", err
    async with connect(f"{WS}/ws/scene/{scene_id}", additional_headers=player_auth) as pl:
        history = json.loads(await pl.recv())["scene"]["messages"]
        assert not any((m.get("roll") or {}).get("hidden") for m in history), "скрытый бросок в истории игрока"
        assert "Гоблин - урон" not in json.dumps(history, ensure_ascii=False)
    print("скрытый бросок мастера: игроку заглушка без цифр, вживую и в истории; игроку /gr нельзя")

    # Мобы: лист-шаблон, хиты экземпляра на токене, игроку хиты не уходят.
    async with connect(f"{WS}/ws/scene/{scene_id}", additional_headers=gm_auth) as gm, \
            connect(f"{WS}/ws/scene/{scene_id}", additional_headers=player_auth) as pl:
        await gm.recv(), await pl.recv()  # снапшоты

        async def run(ws, cid, name, payload):
            await cmd(ws, cid, name, payload)
            return await recv_until(ws, lambda m: m.get("cmd_id") == cid)

        err = await run(pl, "m0", "character.create", {"name": "smoke: моб игрока", "system": "mob"})
        assert err["type"] == "error", err
        mob = (await run(gm, "m1", "character.create", {"name": "smoke-гоблин", "system": "mob"}))["payload"]["character"]
        tokens = []
        try:
            assert mob["system"] == "mob", mob
            # Правка и удаление листа подтверждаются рассылкой листа, не ответом.
            await cmd(gm, "m2", "character.update", {"id": mob["id"], "set": {"hp.max": 7, "ac": 15}})
            await recv_until(gm, lambda m: m.get("type") == "character")
            for cid in ("m3", "m4"):
                ev = await run(gm, cid, "token.add", {"x": 455, "y": 175, "character_id": mob["id"]})
                tokens.append(ev["payload"]["token"])
            assert [t["name"] for t in tokens] == ["smoke-гоблин 1", "smoke-гоблин 2"], tokens
            assert all(t["hp"] == 7 for t in tokens), tokens
            ev_pl = await recv_until(pl, lambda m: m.get("name") == "token.added")
            assert ev_pl["payload"]["token"]["hp"] is None, "хиты моба ушли игроку"

            await run(gm, "m5", "token.update", {"id": tokens[0]["id"], "hp": 3})
            ev_pl = await recv_until(pl, lambda m: m.get("name") == "token.updated")
            assert ev_pl["payload"]["token"]["hp"] is None, "хиты моба ушли игроку"
            async with ContextHTTP(headers=player_auth) as client:
                snap = (await client.get(f"{BASE}/api/scenes/{scene_id}")).json()
            assert all(t["hp"] is None for t in snap["tokens"]), "хиты моба в снапшоте игрока"
            async with ContextHTTP(headers=gm_auth) as client:
                snap = (await client.get(f"{BASE}/api/scenes/{scene_id}")).json()
            hps = {t["id"]: t["hp"] for t in snap["tokens"]}
            assert hps[tokens[0]["id"]] == 3 and hps[tokens[1]["id"]] == 7, "хиты экземпляров не раздельны"

            # hp в token.add не принимается - берётся из листа.
            ev = await run(gm, "m6", "token.add", {"x": 35, "y": 35, "character_id": mob["id"], "hp": "x"})
            tokens.append(ev["payload"]["token"])
            assert ev["payload"]["token"]["hp"] == 7, ev
            err = await run(gm, "m7", "token.update", {"id": tokens[0]["id"], "hp": 2.5})
            assert err["type"] == "error", err
            copy = (await run(gm, "m8", "character.copy", {"id": mob["id"]}))["payload"]["character"]
            assert copy["system"] == "mob" and copy["data"].get("ac") == 15 and copy["id"] != mob["id"], copy
            assert copy["name"] == "smoke-гоблин 2", copy["name"]
            await cmd(gm, "m9", "character.delete", {"id": copy["id"]})
            await recv_until(gm, lambda m: m.get("type") == "character_deleted")
        finally:
            for i, t in enumerate(tokens):
                await run(gm, f"m10{i}", "token.remove", {"id": t["id"]})
            await cmd(gm, "m11", "character.delete", {"id": mob["id"]})
            await recv_until(gm, lambda m: m.get("type") == "character_deleted")
    print("мобы: лист-шаблон, у экземпляров свои хиты и номера, игроку хиты не уходят; моба заводит только ГМ")

    try:
        return await scene_checks(scene_id, gm_auth, player_auth)
    finally:
        async with connect(f"{WS}/ws/scene/{scene_id}", additional_headers=gm_auth) as gm:
            await cmd(gm, "p2", "player.delete", {"id": player_id})
            await recv_until(gm, lambda m: m.get("type") == "reply")


async def scene_checks(scene_id: str, gm_auth: dict, player_auth: dict) -> int:
    async with connect(f"{WS}/ws/scene/{scene_id}", additional_headers=gm_auth) as gm, \
            connect(f"{WS}/ws/scene/{scene_id}", additional_headers=player_auth) as player:

        snap = json.loads(await gm.recv())
        assert snap["type"] == "snapshot", snap
        start_seq = snap["seq"]
        print(f"snapshot ok, seq={start_seq}")

        await player.recv()  # snapshot игрока

        # 1. Добавить токен
        await gm.send(json.dumps({
            "type": "cmd", "id": "c1", "name": "token.add",
            "payload": {"name": "Гоблин", "x": 100, "y": 100},
        }))
        ev = await recv_until(gm, lambda m: m.get("name") == "token.added")
        token_id = ev["payload"]["token"]["id"]
        assert ev["cmd_id"] == "c1", "cmd_id не вернулся"
        assert ev["seq"] == start_seq + 1, ev
        print(f"token.added ok, seq={ev['seq']}")

        # Игрок тоже должен увидеть это событие
        ev2 = await recv_until(player, lambda m: m.get("name") == "token.added")
        assert ev2["payload"]["token"]["id"] == token_id
        print("рассылка второму клиенту ok")

        # 2. Поставить стену между (200,0) и (200,400)
        await gm.send(json.dumps({
            "type": "cmd", "id": "c2", "name": "wall.add",
            "payload": {"x1": 200, "y1": 0, "x2": 200, "y2": 400},
        }))
        await recv_until(gm, lambda m: m.get("name") == "wall.added")
        await recv_until(player, lambda m: m.get("name") == "wall.added")
        print("wall.added ok")

        # 2б. Игрок стену не ставит
        await player.send(json.dumps({
            "type": "cmd", "id": "c2b", "name": "wall.add",
            "payload": {"x1": 0, "y1": 500, "x2": 100, "y2": 500},
        }))
        err = await recv_until(player, lambda m: m.get("type") == "error")
        assert err["cmd_id"] == "c2b", err
        print(f"игрок стену не ставит: {err['message']}")

        # 3. Движение сквозь стену должно быть отклонено (двигает владелец)
        await gm.send(json.dumps({
            "type": "cmd", "id": "c3", "name": "token.move",
            "payload": {"id": token_id, "x": 300, "y": 100},
        }))
        err = await recv_until(gm, lambda m: m.get("type") == "error")
        assert err["cmd_id"] == "c3", err
        assert "стена" in err["message"], err
        print(f"движение сквозь стену отклонено: {err['message']}")

        # 4. Движение вдоль стены должно пройти, и его видит второй клиент
        await gm.send(json.dumps({
            "type": "cmd", "id": "c4", "name": "token.move",
            "payload": {"id": token_id, "x": 150, "y": 250},
        }))
        ev = await recv_until(player, lambda m: m.get("name") == "token.moved")
        assert ev["payload"]["x"] == 150
        print("легальное движение ok")

        # 4б. Чужой токен игрок не двигает
        await player.send(json.dumps({
            "type": "cmd", "id": "c4b", "name": "token.move",
            "payload": {"id": token_id, "x": 150, "y": 320},
        }))
        err = await recv_until(player, lambda m: m.get("type") == "error")
        assert err["cmd_id"] == "c4b", err
        print(f"чужой токен не двигается: {err['message']}")

        # 5. Бросок кубов на сервере
        await gm.send(json.dumps({
            "type": "cmd", "id": "c5", "name": "chat.say",
            "payload": {"text": "/r 4d6kh3+2"},
        }))
        ev = await recv_until(gm, lambda m: m.get("type") == "chat")
        roll = ev["message"]["roll"]
        assert roll is not None, "бросок не распознан"
        dice_term = roll["terms"][0]
        assert len(dice_term["rolls"]) == 4 and len(dice_term["kept"]) == 3
        assert roll["total"] == sum(dice_term["kept"]) + 2
        print(f"бросок ok: {roll['formula']} -> {roll['total']} "
              f"(кубы {dice_term['rolls']}, оставлено {dice_term['kept']})")

        # 5б. Бросок из листа: формула и подпись, число - на сервере
        await gm.send(json.dumps({
            "type": "cmd", "id": "c5b", "name": "dice.roll",
            "payload": {"formula": "1d20+10", "label": "Цеп - атака"},
        }))
        ev = await recv_until(gm, lambda m: m.get("type") == "chat")
        roll = ev["message"]["roll"]
        assert roll["label"] == "Цеп - атака" and roll["formula"] == "1d20+10", roll
        assert roll["total"] == roll["terms"][0]["value"] + 10, roll
        await gm.send(json.dumps({
            "type": "cmd", "id": "c5c", "name": "dice.roll", "payload": {"formula": "1d20; DROP", "label": "x"},
        }))
        err = await recv_until(gm, lambda m: m.get("type") == "error")
        assert err["cmd_id"] == "c5c", err
        print(f"бросок из листа ok: {roll['label']} = {roll['total']}, мусорная формула отклонена")

        # 6. Мусорная команда не роняет соединение
        await gm.send(json.dumps({"type": "cmd", "id": "c6", "name": "nope.nope", "payload": {}}))
        err = await recv_until(gm, lambda m: m.get("type") == "error")
        print(f"неизвестная команда отклонена: {err['message']}")

    # 7. Скрытая сцена: ГМ создаёт, игрок не может до неё добраться.
    # Активацию не проверяем: тест гоняют на живом сервере, она бы
    # перекинула настоящих игроков.
    async with connect(f"{WS}/ws/scene/{scene_id}", additional_headers=gm_auth) as gm:
        snap = json.loads(await gm.recv())
        assert snap["you"]["is_gm"], "сессия ГМ не принята"
        await gm.send(json.dumps({
            "type": "cmd", "id": "c7", "name": "scene.create", "payload": {"name": "smoke: скрытая"},
        }))
        hidden_id = (await recv_until(gm, lambda m: m.get("type") == "reply"))["payload"]["id"]
        try:
            async with connect(f"{WS}/ws/scene/{hidden_id}", additional_headers=player_auth) as player:
                first = json.loads(await player.recv())
                assert first["type"] == "campaign" and "scenes" not in first, first
                assert first["active_scene_id"] != hidden_id
            async with ContextHTTP(headers=player_auth) as client:
                r = await client.get(f"{BASE}/api/scenes/{hidden_id}")
                assert r.status_code == 404, r.status_code
                names = [s["id"] for s in (await client.get(f"{BASE}/api/scenes")).json()]
                assert hidden_id not in names, "скрытая сцена в списке игрока"
            print("скрытая сцена игроку недоступна")
        finally:
            await gm.send(json.dumps({
                "type": "cmd", "id": "c8", "name": "scene.delete", "payload": {"id": hidden_id},
            }))
            await recv_until(gm, lambda m: m.get("type") == "reply")

    print("\nвсе проверки прошли")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
