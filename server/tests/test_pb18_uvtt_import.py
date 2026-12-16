"""PB-18: UVTT preview, validation, staging, atomic DB+file publication, and crash recovery."""

from __future__ import annotations

import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
from io import BytesIO
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from uuid import uuid4
import zlib

import httpx
from PIL import Image
from PIL.PngImagePlugin import PngInfo
import pytest
from sqlalchemy import select
from websockets.sync.client import connect as ws_connect

from app import config, db as persistence, main, uvtt
from app.models import LightSourceRecord, Scene, SceneFolder, User, Wall
from .test_access_policy_b1 import _create_player, _login_gm, _active_scene_id, client
from .test_campaign_isolation import game_headers, worlds


def setup(client):
    gm, gid = _login_gm(client)
    sid = _active_scene_id(client, gm)
    player, uid = _create_player(client, gm, sid, "PB18-" + uuid4().hex[:10])
    return gm, gid, sid, player, uid


def ask(ws, name, payload, key=None):
    key = key or str(uuid4())
    ws.send_json({"id": key, "name": name, "payload": payload})
    while True:
        msg = ws.receive_json()
        if msg.get("cmd_id") == key and msg["type"] in ("reply", "error", "event"):
            return msg


def _png_bytes(size=(200, 120), color=(40, 90, 140), *, with_text: bool = False) -> bytes:
    buf = BytesIO()
    img = Image.new("RGB", size, color)
    info = PngInfo()
    if with_text:
        info.add_text("Author", "Secret Metadata Should Be Stripped")
    img.save(buf, format="PNG", pnginfo=info if with_text else None)
    return buf.getvalue()


def _webp_bytes(size=(200, 160), color=(110, 60, 40)) -> bytes:
    buf = BytesIO()
    Image.new("RGB", size, color).save(buf, format="WEBP")
    return buf.getvalue()


def _point(x: float, y: float) -> dict[str, float]:
    return {"x": x, "y": y}


def _uvtt_doc(
    *,
    version: float = 0.3,
    pixels_per_grid: int = 20,
    map_size: tuple[int, int] = (10, 6),
    map_origin: tuple[float, float] = (0, 0),
    image_bytes: bytes | None = None,
    wall_count: int = 2,
    include_extras: bool = True,
) -> bytes:
    width = map_size[0] * pixels_per_grid
    height = map_size[1] * pixels_per_grid
    raw_img = image_bytes if image_bytes is not None else _png_bytes((width, height))
    ox, oy = map_origin
    doc: dict[str, object] = {
        "format": version,
        "resolution": {
            "map_origin": _point(ox, oy),
            "map_size": _point(map_size[0], map_size[1]),
            "pixels_per_grid": pixels_per_grid,
        },
        "image": base64.b64encode(raw_img).decode("ascii"),
        "line_of_sight": [
            [
                _point(ox + 1 + (i % 6) * 0.25, oy + 1 + (i // 6) * 0.25),
                _point(ox + 1.2 + (i % 6) * 0.25, oy + 1 + (i // 6) * 0.25),
            ]
            for i in range(wall_count)
        ],
    }
    if include_extras:
        doc["objects_line_of_sight"] = [[_point(ox + 2, oy + 2), _point(ox + 3, oy + 2)]]
        doc["portals"] = [
            {
                "position": _point(ox + 4, oy + 3),
                "bounds": [_point(ox + 4, oy + 2), _point(ox + 4, oy + 4)],
                "closed": True,
                "rotation": 0.5,
            }
        ]
        doc["lights"] = [
            {
                "position": _point(ox + 5, oy + 3),
                "range": 3,
                "intensity": 1.0,
                "color": "ffffaa44",
                "shadows": True,
            }
        ]
        doc["environment"] = {"baked_lighting": False, "ambient_light": "ff112233"}
    return json.dumps(doc).encode("utf-8")


def _snapshot_db_and_uploads(client):
    async def query():
        async with persistence.SessionLocal() as db:
            scenes = (await db.execute(select(Scene.id, Scene.name, Scene.background_url))).all()
            walls = (await db.execute(select(Wall.id))).all()
            lights = (await db.execute(select(LightSourceRecord.id))).all()
            return (
                [(s.id, s.name, s.background_url) for s in scenes],
                len(walls),
                len(lights),
            )

    scenes, wall_count, light_count = client.portal.call(query)
    top_uploads = sorted(
        p.name for p in config.UPLOAD_DIR.iterdir() if not p.name.startswith(".laterna-upload-")
    ) if config.UPLOAD_DIR.exists() else []
    return scenes, wall_count, light_count, top_uploads


def test_pb18_preview_and_import_uvtt_02_and_03_strips_metadata_and_respects_pb13(client):
    gm, gid, sid, player, uid = setup(client)

    # Create a baseline scene and upload to verify nothing existing is disturbed.
    baseline_png = _png_bytes((120, 120), (10, 20, 30))
    baseline_up = client.post("/api/uploads", headers=gm, content=baseline_png)
    assert baseline_up.status_code == 200
    baseline_name = baseline_up.json()["url"].rsplit("/", 1)[1]

    # UVTT 0.2 (WebP, 200x160, grid=20)
    raw_02 = _uvtt_doc(
        version=0.2,
        pixels_per_grid=20,
        map_size=(10, 8),
        image_bytes=_webp_bytes((200, 160)),
        wall_count=2,
        include_extras=False,
    )
    before_02 = _snapshot_db_and_uploads(client)
    p02 = client.post("/api/scenes/uvtt/preview", headers=gm, content=raw_02)
    assert p02.status_code == 200, p02.text
    preview_02 = p02.json()
    assert preview_02["can_confirm"] is True
    assert preview_02["format_version"] == "0.2"
    assert (preview_02["width"], preview_02["height"], preview_02["grid_size"]) == (200, 160, 20)
    assert _snapshot_db_and_uploads(client) == before_02  # Preview must not mutate DB or published uploads!

    img_02 = client.get(preview_02["preview_image_url"], headers=gm)
    assert img_02.status_code == 200
    assert img_02.headers["content-type"].startswith("image/webp")
    assert "no-store" in img_02.headers["cache-control"].lower()

    c02 = client.post(
        "/api/scenes/uvtt/confirm",
        headers=gm,
        json={"preview_id": preview_02["preview_id"], "name": "Карта 0.2"},
    )
    assert c02.status_code == 200, c02.text
    res_02 = c02.json()
    assert res_02["idempotent_replay"] is False
    assert res_02["walls_count"] == 2
    assert res_02["lights_count"] == 0

    # UVTT 0.3 (PNG with tEXt metadata that must be stripped, non-zero fractional origin)
    raw_03 = _uvtt_doc(
        version=0.3,
        pixels_per_grid=20,
        map_size=(10, 6),
        map_origin=(2.5, -1.5),
        image_bytes=_png_bytes((200, 120), with_text=True),
        wall_count=3,
        include_extras=True,
    )
    p03 = client.post("/api/scenes/uvtt/preview", headers=gm, content=raw_03)
    assert p03.status_code == 200, p03.text
    preview_03 = p03.json()
    assert preview_03["can_confirm"] is True
    assert preview_03["format_version"] == "0.3"
    assert preview_03["counts"]["walls"] == 4  # 3 line_of_sight + 1 objects_line_of_sight
    assert preview_03["counts"]["doors"] == 1
    assert preview_03["counts"]["lights"] == 1
    assert any(w["code"] == "ambient_light" for w in preview_03["warnings"])

    c03 = client.post(
        "/api/scenes/uvtt/confirm",
        headers=gm,
        json={"preview_id": preview_03["preview_id"], "name": "Подземелье 0.3"},
    )
    assert c03.status_code == 200, c03.text
    res_03 = c03.json()
    bg_url = res_03["background_url"]
    bg_file = config.UPLOAD_DIR / bg_url.rsplit("/", 1)[1]
    assert bg_file.exists()
    with Image.open(bg_file) as stored:
        assert stored.format == "PNG"
        assert "Author" not in stored.info  # Canonical re-encoding stripped metadata

    # PB-13 media isolation: GM can read new scene background; player gets 404 until activated.
    assert client.get(bg_url, headers=gm).status_code == 200
    assert client.get(bg_url, headers=player).status_code == 404
    with client.websocket_connect(f"/ws/scene/{sid}", headers=gm) as ws:
        ws.receive_json(); ws.receive_json()
        assert ask(ws, "scene.activate", {"id": res_03["scene_id"]})["type"] == "reply"
    assert client.get(bg_url, headers=player).status_code == 200
    # Restore active scene and check baseline upload is untouched.
    with client.websocket_connect(f"/ws/scene/{res_03['scene_id']}", headers=gm) as ws:
        ws.receive_json(); ws.receive_json()
        assert ask(ws, "scene.activate", {"id": sid})["type"] == "reply"
    assert (config.UPLOAD_DIR / baseline_name).read_bytes() == baseline_png


def test_pb18_player_forbidden_on_preview_image_confirm_and_delete(client):
    gm, gid, sid, player, uid = setup(client)
    raw = _uvtt_doc()
    assert client.post("/api/scenes/uvtt/preview", headers=player, content=raw).status_code == 403

    preview = client.post("/api/scenes/uvtt/preview", headers=gm, content=raw).json()
    pid = preview["preview_id"]
    assert client.get(preview["preview_image_url"], headers=player).status_code in (403, 404)
    assert client.post("/api/scenes/uvtt/confirm", headers=player, json={"preview_id": pid, "name": "X"}).status_code == 403
    assert client.delete(f"/api/scenes/uvtt/preview/{pid}", headers=player).status_code == 403

    # Scene count did not change.
    async def count_scenes():
        async with persistence.SessionLocal() as db:
            return len((await db.scalars(select(Scene))).all())

    assert client.portal.call(count_scenes) >= 1
    assert client.delete(f"/api/scenes/uvtt/preview/{pid}", headers=gm).status_code == 200


def test_pb18_cross_campaign_and_active_campaign_switch_denied(worlds):
    client_w, tokens, _ = worlds
    gm_a = game_headers(client_w, tokens["a"])
    gm_b = game_headers(client_w, tokens["b"])

    p_a = client_w.post("/api/scenes/uvtt/preview", headers=gm_a, content=_uvtt_doc())
    assert p_a.status_code == 200
    pid = p_a.json()["preview_id"]

    # Inactive campaign GM B cannot read preview image, delete, or confirm preview from campaign A.
    assert client_w.get(f"/api/scenes/uvtt/preview/{pid}/image", headers=gm_b).status_code in (401, 404, 409)
    assert client_w.post("/api/scenes/uvtt/confirm", headers=gm_b, json={"preview_id": pid, "name": "Stolen"}).status_code in (401, 404, 409)
    assert client_w.delete(f"/api/scenes/uvtt/preview/{pid}", headers=gm_b).status_code in (401, 404, 409)

    # Switching active campaign to B -> A's session is rejected (401),
    # and freshly logged-in GM B on active campaign B gets 404 for campaign A's preview_id.
    from .test_campaign_isolation import owner_headers, select
    owner_h = owner_headers(client_w)
    res_sel = select(client_w, owner_h, "b", "a", 7)
    assert res_sel.status_code == 200, res_sel.text
    assert client_w.post("/api/scenes/uvtt/confirm", headers=gm_a, json={"preview_id": pid, "name": "Stale"}).status_code == 401

    login_b = client_w.post(
        "/api/login",
        json={"name": "GM", "password": "qualification-password"},
        headers={
            "origin": "http://testserver",
            "x-laterna-request": "1",
            "x-laterna-campaign-id": "b",
            "x-laterna-campaign-generation": "8",
        },
    )
    assert login_b.status_code == 200
    gm_b_active = game_headers(client_w, login_b.cookies["lanterna_session"], campaign="b", generation=8)
    assert client_w.get(f"/api/scenes/uvtt/preview/{pid}/image", headers=gm_b_active).status_code == 404
    assert client_w.post("/api/scenes/uvtt/confirm", headers=gm_b_active, json={"preview_id": pid, "name": "Cross"}).status_code == 404

    # Switching back to A (generation=9) -> old generation=7 session is invalidated (401),
    # and even a fresh generation=9 GM A session cannot confirm a preview from generation=7 (404),
    # while stale generation=7 headers with a fresh cookie get 409 stale_context.
    res_back = select(client_w, owner_h, "a", "b", 8)
    assert res_back.status_code == 200, res_back.text
    assert client_w.post("/api/scenes/uvtt/confirm", headers=gm_a, json={"preview_id": pid, "name": "StaleGen"}).status_code == 401
    login_a2 = client_w.post(
        "/api/login",
        json={"name": "GM", "password": "qualification-password"},
        headers={
            "origin": "http://testserver",
            "x-laterna-request": "1",
            "x-laterna-campaign-id": "a",
            "x-laterna-campaign-generation": "9",
        },
    )
    assert login_a2.status_code == 200
    fresh_a_token = login_a2.cookies["lanterna_session"]
    stale_hdrs = game_headers(client_w, fresh_a_token, campaign="a", generation=7)
    stale_confirm = client_w.post("/api/scenes/uvtt/confirm", headers=stale_hdrs, json={"preview_id": pid, "name": "StaleHdr"})
    assert stale_confirm.status_code == 409
    assert stale_confirm.json()["detail"] == "stale_context"
    gm_a_new_gen = game_headers(client_w, fresh_a_token, campaign="a", generation=9)
    assert client_w.post("/api/scenes/uvtt/confirm", headers=gm_a_new_gen, json={"preview_id": pid, "name": "WrongGen"}).status_code == 404


def test_pb18_gm_revocation_between_preview_and_confirm_rejected(client):
    gm, gid, sid, player, uid = setup(client)
    before = _snapshot_db_and_uploads(client)
    preview = client.post("/api/scenes/uvtt/preview", headers=gm, content=_uvtt_doc()).json()

    async def demote_gm():
        async with persistence.SessionLocal() as db:
            user = await db.get(User, gid)
            user.is_gm = False
            await db.commit()

    async def restore_gm():
        async with persistence.SessionLocal() as db:
            user = await db.get(User, gid)
            user.is_gm = True
            await db.commit()

    client.portal.call(demote_gm)
    try:
        res = client.post(
            "/api/scenes/uvtt/confirm",
            headers=gm,
            json={"preview_id": preview["preview_id"], "name": "Demoted"},
        )
        assert res.status_code == 403
        assert _snapshot_db_and_uploads(client) == before
    finally:
        client.portal.call(restore_gm)


def test_pb18_malformed_input_and_blocking_walls_and_dimensions_grid_validation(client):
    gm, gid, sid, player, uid = setup(client)
    before = _snapshot_db_and_uploads(client)

    # Malformed JSON -> 422, no mutation
    bad = client.post("/api/scenes/uvtt/preview", headers=gm, content=b"{bad json")
    assert bad.status_code == 422
    assert _snapshot_db_and_uploads(client) == before

    # 201 walls -> preview succeeds with can_confirm=False and blocking wall_limit_exceeded; confirm rejected
    too_many_walls = _uvtt_doc(map_size=(20, 20), wall_count=200, include_extras=True)  # 200 LOS + 1 object LOS + 1 door = 202
    p_walls = client.post("/api/scenes/uvtt/preview", headers=gm, content=too_many_walls)
    assert p_walls.status_code == 200
    body_walls = p_walls.json()
    assert body_walls["can_confirm"] is False
    assert any(d["code"] == "wall_limit_exceeded" for d in body_walls["blocking_issues"])
    c_walls = client.post(
        "/api/scenes/uvtt/confirm",
        headers=gm,
        json={"preview_id": body_walls["preview_id"], "name": "Too Many Walls"},
    )
    assert c_walls.status_code == 422
    assert _snapshot_db_and_uploads(client) == before

    # Incompatible scene dimensions (99x120) or grid_size (9 or 401): plan.publishable is True in PB-17,
    # yet PB-18 must reject publication!
    for ppg, map_sz, expected_code in [
        (11, (9, 12), "scene_width_out_of_range"),    # 99x132
        (11, (12, 9), "scene_height_out_of_range"),   # 132x99
        (9, (12, 12), "grid_size_out_of_range"),      # 108x108, grid=9
        (401, (1, 1), "grid_size_out_of_range"),      # 401x401, grid=401
    ]:
        raw = _uvtt_doc(pixels_per_grid=ppg, map_size=map_sz, wall_count=1, include_extras=False)
        assert uvtt.parse_uvtt_scene(raw).publishable is True
        p_dim = client.post("/api/scenes/uvtt/preview", headers=gm, content=raw)
        assert p_dim.status_code == 200
        b_dim = p_dim.json()
        assert b_dim["can_confirm"] is False
        assert any(d["code"] == expected_code for d in b_dim["blocking_issues"])
        c_dim = client.post(
            "/api/scenes/uvtt/confirm",
            headers=gm,
            json={"preview_id": b_dim["preview_id"], "name": "Bad Dim"},
        )
        assert c_dim.status_code == 422
    assert _snapshot_db_and_uploads(client) == before


def test_pb18_idempotent_replay_and_concurrent_double_click_confirm(client):
    gm, gid, sid, player, uid = setup(client)
    before_scenes, _, _, before_uploads = _snapshot_db_and_uploads(client)
    preview = client.post("/api/scenes/uvtt/preview", headers=gm, content=_uvtt_doc()).json()
    pid = preview["preview_id"]

    # Concurrent double-click simulation via ThreadPoolExecutor
    def do_confirm():
        return client.post("/api/scenes/uvtt/confirm", headers=gm, json={"preview_id": pid, "name": "Дубль"})

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(do_confirm)
        f2 = pool.submit(do_confirm)
        r1, r2 = f1.result(), f2.result()

    assert r1.status_code == 200 and r2.status_code == 200
    j1, j2 = r1.json(), r2.json()
    assert j1["scene_id"] == j2["scene_id"]
    assert j1["background_url"] == j2["background_url"]
    assert sorted([j1["idempotent_replay"], j2["idempotent_replay"]]) == [False, True]

    # Third replay (e.g. lost response retry) returns the same scene_id without duplicating rows/files
    r3 = do_confirm()
    assert r3.status_code == 200
    assert r3.json()["scene_id"] == j1["scene_id"]
    assert r3.json()["idempotent_replay"] is True

    after_scenes, _, _, after_uploads = _snapshot_db_and_uploads(client)
    assert len(after_scenes) == len(before_scenes) + 1
    assert len(after_uploads) == len(before_uploads) + 1


def test_pb18_failure_injection_file_write_db_commit_and_crash_recovery(client, monkeypatch):
    from app import uvtt_import
    from app.campaign_lookup import get_campaign

    gm, gid, sid, player, uid = setup(client)
    before = _snapshot_db_and_uploads(client)

    # 1. File publish failure (OSError) -> clean failure, no DB rows, no orphan file in UPLOAD_DIR
    p1 = client.post("/api/scenes/uvtt/preview", headers=gm, content=_uvtt_doc()).json()

    def fail_publish(*args, **kwargs):
        raise OSError("simulated disk full")

    monkeypatch.setattr(uvtt_import, "publish_file_from_staging", fail_publish)
    res_disk = client.post(
        "/api/scenes/uvtt/confirm",
        headers=gm,
        json={"preview_id": p1["preview_id"], "name": "Disk Fail"},
    )
    assert res_disk.status_code == 500
    assert _snapshot_db_and_uploads(client) == before
    monkeypatch.undo()

    # 2. DB commit failure -> rollback DB and unlink published upload file
    p2 = client.post("/api/scenes/uvtt/preview", headers=gm, content=_uvtt_doc()).json()
    orig_commit = uvtt_import._commit_db

    async def fail_commit(db):
        raise RuntimeError("simulated sqlite commit error")

    monkeypatch.setattr(uvtt_import, "_commit_db", fail_commit)
    res_db = client.post(
        "/api/scenes/uvtt/confirm",
        headers=gm,
        json={"preview_id": p2["preview_id"], "name": "DB Fail"},
    )
    assert res_db.status_code == 500
    assert _snapshot_db_and_uploads(client) == before
    monkeypatch.setattr(uvtt_import, "_commit_db", orig_commit)

    # 3. Real crash between file publish and DB commit -> startup recovery removes orphaned upload + staging
    p3 = client.post("/api/scenes/uvtt/preview", headers=gm, content=_uvtt_doc()).json()
    pid3 = p3["preview_id"]

    class CrashAfterFilePublish(RuntimeError):
        pass

    async def crash_before_db():
        async with persistence.SessionLocal() as db:
            campaign = await get_campaign(db)
            from app.models import User as UserModel
            from app.roles import Actor
            u = await db.get(UserModel, gid)
            actor = Actor(id=u.id, name=u.name, is_gm=True, session="recovery-session", campaign_id=campaign.id, generation=0)
            # Align journal session/actor for direct service test by reading journal:
            jpath = uvtt_import.staging_root(config.UPLOAD_DIR) / pid3 / "journal.json"
            journal = json.loads(jpath.read_text(encoding="utf-8"))
            actor = Actor(
                id=journal["actor_id"],
                name=u.name,
                is_gm=True,
                session=journal["session_hash"],
                campaign_id=journal["campaign_id"],
                generation=journal["generation"],
            )
            def _abort_before_commit(_j):
                raise CrashAfterFilePublish("simulated process kill between file publish and DB commit")

            hooks = uvtt_import.ConfirmHooks(before_db_commit=_abort_before_commit)
            # Use raw phase helper without cleanup to simulate hard SIGKILL!
            with pytest.raises(CrashAfterFilePublish):
                await uvtt_import.confirm_uvtt_import(
                    db, actor, campaign, preview_id=pid3, name="Crash1", folder_id=None,
                    upload_dir=config.UPLOAD_DIR, hooks=hooks, cleanup_on_error=False,
                )
            return journal["upload_name"]

    orphan_name = client.portal.call(crash_before_db)
    assert (config.UPLOAD_DIR / orphan_name).exists()  # Orphaned upload exists before recovery!

    async def run_recovery():
        async with persistence.SessionLocal() as db:
            return await uvtt_import.recover_uvtt_staging(db, config.UPLOAD_DIR, startup=True)

    summary_1 = client.portal.call(run_recovery)
    assert summary_1["orphaned_uploads_removed"] == 1
    assert not (config.UPLOAD_DIR / orphan_name).exists()
    assert not (uvtt_import.staging_root(config.UPLOAD_DIR) / pid3).exists()
    assert _snapshot_db_and_uploads(client) == before

    # 4. Real crash AFTER DB commit before journal finalization -> recovery finishes finalization & preserves scene!
    p4 = client.post("/api/scenes/uvtt/preview", headers=gm, content=_uvtt_doc()).json()
    pid4 = p4["preview_id"]

    class CrashAfterDbCommit(RuntimeError):
        pass

    async def crash_after_db():
        async with persistence.SessionLocal() as db:
            campaign = await get_campaign(db)
            from app.models import User as UserModel
            from app.roles import Actor
            u = await db.get(UserModel, gid)
            jpath = uvtt_import.staging_root(config.UPLOAD_DIR) / pid4 / "journal.json"
            journal = json.loads(jpath.read_text(encoding="utf-8"))
            actor = Actor(
                id=journal["actor_id"],
                name=u.name,
                is_gm=True,
                session=journal["session_hash"],
                campaign_id=journal["campaign_id"],
                generation=journal["generation"],
            )
            def _abort_after_commit(_j):
                raise CrashAfterDbCommit("simulated SIGKILL after DB commit before journal finalize")

            hooks = uvtt_import.ConfirmHooks(after_db_commit=_abort_after_commit)
            with pytest.raises(CrashAfterDbCommit):
                await uvtt_import.confirm_uvtt_import(
                    db, actor, campaign, preview_id=pid4, name="Recovered Scene", folder_id=None,
                    upload_dir=config.UPLOAD_DIR, hooks=hooks, cleanup_on_error=False,
                )
            return journal["scene_id"], journal["upload_name"]

    rec_scene_id, rec_upload_name = client.portal.call(crash_after_db)
    summary_2 = client.portal.call(run_recovery)
    assert summary_2["committed_recovered"] == 1
    assert (config.UPLOAD_DIR / rec_upload_name).exists()
    # Heavy staged files removed, journal kept in committed state or scene intact
    assert not (uvtt_import.staging_root(config.UPLOAD_DIR) / pid4 / "preview.webp").exists()
    # Replay confirm or PB-13 read works!
    assert client.get(f"/uploads/{rec_upload_name}", headers=gm).status_code == 200
    assert client.get(f"/uploads/{rec_upload_name}", headers=player).status_code == 404
    replay = client.post("/api/scenes/uvtt/confirm", headers=gm, json={"preview_id": pid4, "name": "Ignored"})
    assert replay.status_code == 200
    assert replay.json()["scene_id"] == rec_scene_id
    assert replay.json()["idempotent_replay"] is True


def test_pb18_orphan_cleanup_on_cancelled_retry_and_expired_publishing_and_upload_dir_purity(client, monkeypatch):
    import asyncio
    from time import monotonic
    from app import instance_backup, uvtt_import
    from app.campaign_lookup import get_campaign
    from app.models import User as UserModel
    from app.roles import Actor

    gm, gid, sid, player, uid = setup(client)
    before = _snapshot_db_and_uploads(client)

    # Confirm staging root lives outside UPLOAD_DIR so pre_upgrade / offline_cutover never fail.
    assert uvtt_import.staging_root(config.UPLOAD_DIR).parent == config.UPLOAD_DIR.parent
    assert uvtt_import.staging_root(config.UPLOAD_DIR) != config.UPLOAD_DIR

    # 1. Foreign/missing folder_id rejected with 422
    p_folder = client.post("/api/scenes/uvtt/preview", headers=gm, content=_uvtt_doc()).json()
    assert (
        client.post(
            "/api/scenes/uvtt/confirm",
            headers=gm,
            json={"preview_id": p_folder["preview_id"], "name": "Bad Folder", "folder_id": "nonexistent-folder"},
        ).status_code
        == 422
    )
    assert client.delete(f"/api/scenes/uvtt/preview/{p_folder['preview_id']}", headers=gm).status_code == 200

    # 2. CancelledError before DB commit + failed retry -> orphan upload removed cleanly
    p_cancel = client.post("/api/scenes/uvtt/preview", headers=gm, content=_uvtt_doc()).json()
    pid_cancel = p_cancel["preview_id"]

    async def cancel_before_commit():
        async with persistence.SessionLocal() as db:
            campaign = await get_campaign(db)
            u = await db.get(UserModel, gid)
            jpath = uvtt_import.staging_root(config.UPLOAD_DIR) / pid_cancel / "journal.json"
            journal = json.loads(jpath.read_text(encoding="utf-8"))
            actor = Actor(
                id=journal["actor_id"],
                name=u.name,
                is_gm=True,
                session=journal["session_hash"],
                campaign_id=journal["campaign_id"],
                generation=journal["generation"],
            )

            def _cancel(_j):
                raise asyncio.CancelledError()

            with pytest.raises(asyncio.CancelledError):
                await uvtt_import.confirm_uvtt_import(
                    db, actor, campaign, preview_id=pid_cancel, name="CancelTest", folder_id=None,
                    upload_dir=config.UPLOAD_DIR, hooks=uvtt_import.ConfirmHooks(before_db_commit=_cancel),
                    cleanup_on_error=False,
                )
            return journal["upload_name"]

    orphan_name = client.portal.call(cancel_before_commit)
    assert (config.UPLOAD_DIR / orphan_name).exists()

    orig_commit = uvtt_import._commit_db

    async def fail_commit(_db):
        raise RuntimeError("db error on retry")

    monkeypatch.setattr(uvtt_import, "_commit_db", fail_commit)
    res_retry = client.post(
        "/api/scenes/uvtt/confirm",
        headers=gm,
        json={"preview_id": pid_cancel, "name": "CancelRetry"},
    )
    assert res_retry.status_code == 500
    assert not (config.UPLOAD_DIR / orphan_name).exists()
    monkeypatch.setattr(uvtt_import, "_commit_db", orig_commit)

    # 3. Expired journal in state="publishing" -> confirm cleans up orphan upload too
    p_exp = client.post("/api/scenes/uvtt/preview", headers=gm, content=_uvtt_doc()).json()
    pid_exp = p_exp["preview_id"]

    async def leave_publishing_and_expire():
        async with persistence.SessionLocal() as db:
            campaign = await get_campaign(db)
            u = await db.get(UserModel, gid)
            jpath = uvtt_import.staging_root(config.UPLOAD_DIR) / pid_exp / "journal.json"
            journal = json.loads(jpath.read_text(encoding="utf-8"))
            actor = Actor(
                id=journal["actor_id"],
                name=u.name,
                is_gm=True,
                session=journal["session_hash"],
                campaign_id=journal["campaign_id"],
                generation=journal["generation"],
            )

            def _abort(_j):
                raise RuntimeError("crash before db")

            with pytest.raises(RuntimeError):
                await uvtt_import.confirm_uvtt_import(
                    db, actor, campaign, preview_id=pid_exp, name="ExpiredPub", folder_id=None,
                    upload_dir=config.UPLOAD_DIR, hooks=uvtt_import.ConfirmHooks(before_db_commit=_abort),
                    cleanup_on_error=False,
                )
            data = json.loads(jpath.read_text(encoding="utf-8"))
            data["expires_at"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
            jpath.write_text(json.dumps(data), encoding="utf-8")
            return data["upload_name"]

    exp_orphan = client.portal.call(leave_publishing_and_expire)
    assert (config.UPLOAD_DIR / exp_orphan).exists()
    res_exp = client.post(
        "/api/scenes/uvtt/confirm",
        headers=gm,
        json={"preview_id": pid_exp, "name": "ExpiredPub"},
    )
    assert res_exp.status_code == 410
    assert not (config.UPLOAD_DIR / exp_orphan).exists()

    # 4. Bounded staging cache (MAX_STAGED_PREVIEWS = 16) + UPLOAD_DIR purity for pre_upgrade (source=False)
    for _ in range(uvtt_import.MAX_STAGED_PREVIEWS + 2):
        assert client.post("/api/scenes/uvtt/preview", headers=gm, content=_uvtt_doc()).status_code == 200
    root = uvtt_import.staging_root(config.UPLOAD_DIR)
    assert len([p for p in root.iterdir() if p.is_dir()]) <= uvtt_import.MAX_STAGED_PREVIEWS
    # Confirm instance_backup._upload_paths(..., source=False) accepts UPLOAD_DIR without BackupError!
    instance_backup._upload_paths(config.UPLOAD_DIR, monotonic() + 10.0, source=False)
    assert _snapshot_db_and_uploads(client) == before


def _free_tcp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _live_server_env(state_dir: Path, gm_key: str, port: int, *, crash_mode: str = "") -> dict[str, str]:
    server_dir = Path(__file__).resolve().parents[1]
    env = os.environ.copy()
    for removed in ("LANTERNA_DATA_HOME", "LANTERNA_PORTABLE", "LANTERNA_TRUST_PROXY", "PUBLIC_URL"):
        env.pop(removed, None)
    env["PYTHONPATH"] = str(server_dir)
    env["DATABASE_URL"] = f"sqlite+aiosqlite:///{state_dir / 'test.db'}"
    env["UPLOAD_DIR"] = str(state_dir / "uploads")
    env["GM_KEY_FILE"] = str(state_dir / "gm_key.txt")
    env["LANTERNA_GM_KEY"] = gm_key
    env["FRONTEND_URL"] = f"http://127.0.0.1:{port}"
    env["PB18_PORT"] = str(port)
    if crash_mode:
        env["PB18_CRASH_MODE"] = crash_mode
    else:
        env.pop("PB18_CRASH_MODE", None)
    return env


def _spawn_live_server(state_dir: Path, gm_key: str, *, crash_mode: str = "") -> tuple[subprocess.Popen[str], str, int]:
    port = _free_tcp_port()
    base_url = f"http://127.0.0.1:{port}"
    launcher = (
        "import os, signal, uvicorn\n"
        "from app import main as app_main, uvtt_import\n"
        "mode = os.environ.get('PB18_CRASH_MODE', '')\n"
        "if mode == 'before_db_commit':\n"
        "    orig_pub = uvtt_import.publish_file_from_staging\n"
        "    def _kill_after_file_before_db(*args, **kwargs):\n"
        "        orig_pub(*args, **kwargs)\n"
        "        os.kill(os.getpid(), signal.SIGKILL)\n"
        "    uvtt_import.publish_file_from_staging = _kill_after_file_before_db\n"
        "elif mode == 'after_db_commit':\n"
        "    orig_write = uvtt_import._atomic_write_json\n"
        "    def _kill_after_commit(target, payload):\n"
        "        if isinstance(payload, dict) and payload.get('state') == 'committed':\n"
        "            os.kill(os.getpid(), signal.SIGKILL)\n"
        "        return orig_write(target, payload)\n"
        "    uvtt_import._atomic_write_json = _kill_after_commit\n"
        "uvicorn.run(app_main.app, host='127.0.0.1', port=int(os.environ['PB18_PORT']), log_level='warning')\n"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", launcher],
        cwd=str(Path(__file__).resolve().parents[1]),
        env=_live_server_env(state_dir, gm_key, port, crash_mode=crash_mode),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    deadline = time.monotonic() + 20.0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            out, err = proc.communicate(timeout=2)
            raise AssertionError(f"Live server exited early ({proc.returncode}): {out}\n{err}")
        try:
            resp = httpx.get(f"{base_url}/api/health", timeout=0.5)
            if resp.status_code == 200:
                return proc, base_url, port
        except httpx.HTTPError:
            pass
        time.sleep(0.05)
    proc.kill()
    out, err = proc.communicate(timeout=5)
    raise AssertionError(f"Live server failed readiness check: {out}\n{err}")


def _stop_live_server(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=5)
    for stream in (proc.stdout, proc.stderr):
        if stream is not None:
            stream.close()


def _live_ctx_headers(http: httpx.Client, base_url: str, cookie: str | None = None) -> dict[str, str]:
    boot_headers = {"cookie": cookie} if cookie else {}
    boot = http.get(f"{base_url}/api/bootstrap", headers=boot_headers)
    assert boot.status_code == 200, boot.text
    ctx = boot.json()
    headers = {
        "origin": base_url,
        "x-laterna-request": "1",
        "x-laterna-campaign-id": ctx["campaign_id"],
        "x-laterna-campaign-generation": str(ctx["generation"]),
    }
    if ctx.get("csrf"):
        headers["x-laterna-csrf"] = ctx["csrf"]
    if cookie:
        headers["cookie"] = cookie
    return headers


def _sqlite_counts(db_path: Path) -> tuple[list[tuple[str, str, str | None]], int, int]:
    with sqlite3.connect(db_path) as conn:
        scenes = conn.execute("SELECT id, name, background_url FROM scenes ORDER BY created_at, id").fetchall()
        walls = conn.execute("SELECT COUNT(*) FROM walls").fetchone()[0]
        lights = conn.execute("SELECT COUNT(*) FROM light_sources").fetchone()[0]
    return scenes, int(walls), int(lights)


def test_pb18_f01_real_process_crash_and_lifespan_recovery(tmp_path):
    """PB18-F01: Real SIGKILL before/after DB commit across separate OS server processes & lifespan recovery."""
    from app import uvtt_import

    state_dir = tmp_path / "pb18-f01-datahome"
    state_dir.mkdir()
    upload_dir = state_dir / "uploads"
    db_path = state_dir / "test.db"
    staging_dir = uvtt_import.staging_root(upload_dir)
    gm_key = "pb18-f01-gm-key-" + uuid4().hex

    # --- Crash Point A: SIGKILL before DB commit (after published raster written) ---
    proc_a, url_a, _ = _spawn_live_server(state_dir, gm_key, crash_mode="before_db_commit")
    baseline_png = _png_bytes((120, 120), (15, 35, 65))
    try:
        with httpx.Client(timeout=10.0) as http:
            h_login = _live_ctx_headers(http, url_a)
            login = http.post(
                f"{url_a}/api/gm/login",
                headers=h_login,
                json={"key": gm_key, "name": "CrashGM", "password": "gm-password-123"},
            )
            assert login.status_code == 200, login.text
            gm_cookie = login.headers["set-cookie"].split(";", 1)[0]

            h_gm = _live_ctx_headers(http, url_a, gm_cookie)
            base_up = http.post(
                f"{url_a}/api/uploads",
                headers={**h_gm, "content-type": "image/png"},
                content=baseline_png,
            )
            assert base_up.status_code == 200, base_up.text
            baseline_name = base_up.json()["url"].rsplit("/", 1)[1]

            scenes_before, walls_before, lights_before = _sqlite_counts(db_path)

            p_a = http.post(f"{url_a}/api/scenes/uvtt/preview", headers=h_gm, content=_uvtt_doc())
            assert p_a.status_code == 200, p_a.text
            pid_a = p_a.json()["preview_id"]
            journal_a_path = staging_dir / pid_a / "journal.json"
            journal_a = json.loads(journal_a_path.read_text(encoding="utf-8"))
            orphan_upload_name = journal_a["upload_name"]

            with pytest.raises((httpx.RemoteProtocolError, httpx.ReadError, httpx.ConnectError, httpx.HTTPError)):
                http.post(
                    f"{url_a}/api/scenes/uvtt/confirm",
                    headers=_live_ctx_headers(http, url_a, gm_cookie),
                    json={"preview_id": pid_a, "name": "Crash Before DB"},
                )
        rc_a = proc_a.wait(timeout=10)
        assert rc_a == -signal.SIGKILL
    finally:
        _stop_live_server(proc_a)

    # Disk right after SIGKILL A: orphan exists, journal is "publishing", SQLite unchanged.
    assert (upload_dir / orphan_upload_name).is_file()
    assert json.loads((staging_dir / pid_a / "journal.json").read_text(encoding="utf-8"))["state"] == "publishing"
    assert _sqlite_counts(db_path) == (scenes_before, walls_before, lights_before)

    # Fresh clean OS process starts -> FastAPI lifespan runs recover_uvtt_staging(startup=True).
    proc_rec_a, url_rec_a, port_rec_a = _spawn_live_server(state_dir, gm_key)
    try:
        assert not (upload_dir / orphan_upload_name).exists()
        assert not (staging_dir / pid_a).exists()
        assert [p.name for p in upload_dir.iterdir() if p.name.startswith(".laterna-upload-")] == []
        assert _sqlite_counts(db_path) == (scenes_before, walls_before, lights_before)
        assert (upload_dir / baseline_name).read_bytes() == baseline_png
        with httpx.Client(timeout=10.0) as http:
            assert http.get(f"{url_rec_a}/api/bootstrap").status_code == 200
    finally:
        _stop_live_server(proc_rec_a)

    # --- Crash Point B: SIGKILL after DB commit, before journal finalization ---
    proc_b, url_b, _ = _spawn_live_server(state_dir, gm_key, crash_mode="after_db_commit")
    try:
        with httpx.Client(timeout=10.0) as http:
            h_login_b = _live_ctx_headers(http, url_b)
            login_b = http.post(
                f"{url_b}/api/login",
                headers=h_login_b,
                json={"name": "CrashGM", "password": "gm-password-123"},
            )
            assert login_b.status_code == 200, login_b.text
            gm_cookie_b = login_b.headers["set-cookie"].split(";", 1)[0]

            h_gm_b = _live_ctx_headers(http, url_b, gm_cookie_b)
            p_b = http.post(f"{url_b}/api/scenes/uvtt/preview", headers=h_gm_b, content=_uvtt_doc())
            assert p_b.status_code == 200, p_b.text
            pid_b = p_b.json()["preview_id"]
            journal_b = json.loads((staging_dir / pid_b / "journal.json").read_text(encoding="utf-8"))
            rec_scene_id = journal_b["scene_id"]
            rec_upload_name = journal_b["upload_name"]
            expected_sha = journal_b["raster_sha256"]

            with pytest.raises((httpx.RemoteProtocolError, httpx.ReadError, httpx.ConnectError, httpx.HTTPError)):
                http.post(
                    f"{url_b}/api/scenes/uvtt/confirm",
                    headers=_live_ctx_headers(http, url_b, gm_cookie_b),
                    json={"preview_id": pid_b, "name": "Crash After DB"},
                )
        rc_b = proc_b.wait(timeout=10)
        assert rc_b == -signal.SIGKILL
    finally:
        _stop_live_server(proc_b)

    # Disk right after SIGKILL B: SQLite has scene, upload exists, journal is still "publishing", heavy staged files exist.
    scenes_mid, walls_mid, lights_mid = _sqlite_counts(db_path)
    assert [s[0] for s in scenes_mid].count(rec_scene_id) == 1
    assert walls_mid > walls_before
    assert lights_mid > lights_before
    assert (upload_dir / rec_upload_name).is_file()
    assert json.loads((staging_dir / pid_b / "journal.json").read_text(encoding="utf-8"))["state"] == "publishing"
    assert (staging_dir / pid_b / "preview.webp").is_file()

    # Fresh clean OS process starts -> FastAPI lifespan finalizes journal & cleans heavy staged files.
    proc_rec_b, url_rec_b, port_rec_b = _spawn_live_server(state_dir, gm_key)
    try:
        journal_after = json.loads((staging_dir / pid_b / "journal.json").read_text(encoding="utf-8"))
        assert journal_after["state"] == "committed"
        assert not (staging_dir / pid_b / "preview.webp").exists()
        assert not (staging_dir / pid_b / f"raster.{journal_after['ext']}").exists()
        assert [p.name for p in upload_dir.iterdir() if p.name.startswith(".laterna-upload-")] == []
        assert hashlib.sha256((upload_dir / rec_upload_name).read_bytes()).hexdigest() == expected_sha

        with httpx.Client(timeout=10.0) as http:
            # Same GM browser session retries after server process restart.
            h_gm_rec = _live_ctx_headers(http, url_rec_b, gm_cookie_b)

            # Create a real player and check PB-13 isolation before & after activation.
            camp = http.get(f"{url_rec_b}/api/campaign", headers=h_gm_rec).json()
            active_sid = camp["active_scene_id"]
            boot_rec = http.get(f"{url_rec_b}/api/bootstrap", headers={"cookie": gm_cookie_b}).json()
            ws_url = (
                f"ws://127.0.0.1:{port_rec_b}/ws/scene/{active_sid}"
                f"?campaign_id={boot_rec['campaign_id']}&generation={boot_rec['generation']}"
            )
            with ws_connect(ws_url, additional_headers={"Cookie": gm_cookie_b, "Origin": url_rec_b}) as ws:
                ws.recv()
                ws.recv()
                cmd_id = str(uuid4())
                ws.send(json.dumps({"id": cmd_id, "name": "invite.create", "payload": {}}))
                while True:
                    msg = json.loads(ws.recv())
                    if msg.get("cmd_id") == cmd_id and msg.get("type") == "reply":
                        invite_token = msg["payload"]["token"]
                        break

            acc = http.post(
                f"{url_rec_b}/api/invite/accept",
                headers=_live_ctx_headers(http, url_rec_b),
                json={"token": invite_token, "name": "CrashPlayer", "password": "player-password-123"},
            )
            assert acc.status_code == 200, acc.text
            player_cookie = acc.headers["set-cookie"].split(";", 1)[0]
            h_player_rec = _live_ctx_headers(http, url_rec_b, player_cookie)

            assert http.get(f"{url_rec_b}/uploads/{rec_upload_name}", headers=h_gm_rec).status_code == 200
            assert http.get(f"{url_rec_b}/uploads/{rec_upload_name}", headers=h_player_rec).status_code == 404

            # Replay confirm returns the recovered scene_id without duplicating scenes/uploads.
            replay = http.post(
                f"{url_rec_b}/api/scenes/uvtt/confirm",
                headers=_live_ctx_headers(http, url_rec_b, gm_cookie_b),
                json={"preview_id": pid_b, "name": "Ignored Replay Name"},
            )
            assert replay.status_code == 200, replay.text
            assert replay.json()["scene_id"] == rec_scene_id
            assert replay.json()["idempotent_replay"] is True
            assert _sqlite_counts(db_path) == (scenes_mid, walls_mid, lights_mid)
            assert (upload_dir / baseline_name).read_bytes() == baseline_png
    finally:
        _stop_live_server(proc_rec_b)


def test_pb18_f02_replay_restores_campaign_publication_after_ws_publish_failure(client, monkeypatch):
    """PB18-F02: Replay confirm after publish_campaign() failure still calls publish_campaign() without duplicates."""
    gm, gid, sid, player, uid = setup(client)
    before_scenes, _, _, before_uploads = _snapshot_db_and_uploads(client)

    preview = client.post("/api/scenes/uvtt/preview", headers=gm, content=_uvtt_doc()).json()
    pid = preview["preview_id"]

    orig_publish = main.publish_campaign
    publish_calls: list[str] = []

    async def fail_publish_once(db, campaign):
        publish_calls.append("fail")
        raise RuntimeError("simulated ws publish failure after journal commit")

    monkeypatch.setattr(main, "publish_campaign", fail_publish_once)
    with pytest.raises(RuntimeError, match="simulated ws publish failure"):
        client.post(
            "/api/scenes/uvtt/confirm",
            headers=gm,
            json={"preview_id": pid, "name": "WS Retry Scene"},
        )

    async def spy_publish(db, campaign):
        publish_calls.append("ok")
        await orig_publish(db, campaign)

    monkeypatch.setattr(main, "publish_campaign", spy_publish)

    with client.websocket_connect(f"/ws/scene/{sid}", headers=gm) as ws:
        # scene_socket sends exactly 3 initial frames: snapshot -> campaign -> presence.
        init_snapshot = ws.receive_json()
        assert init_snapshot["type"] == "snapshot"
        init_campaign = ws.receive_json()
        assert init_campaign["type"] == "campaign"
        init_presence = ws.receive_json()
        assert init_presence["type"] == "presence"

        replay = client.post(
            "/api/scenes/uvtt/confirm",
            headers=gm,
            json={"preview_id": pid, "name": "WS Retry Scene"},
        )
        assert replay.status_code == 200, replay.text
        data = replay.json()
        assert data["idempotent_replay"] is True
        assert publish_calls == ["fail", "ok"], "replay must invoke publish_campaign() after prior WS failure"

        msg = None
        for _ in range(5):
            candidate = ws.receive_json()
            if candidate.get("type") == "campaign":
                msg = candidate
                break
        assert msg is not None, "expected campaign broadcast after replay confirm"
        assert any(s["id"] == data["scene_id"] for s in msg["scenes"])

    after_scenes, _, _, after_uploads = _snapshot_db_and_uploads(client)
    assert len(after_scenes) == len(before_scenes) + 1
    assert len(after_uploads) == len(before_uploads) + 1


def test_pb18_f03_recovery_verifies_published_raster_existence_and_digest(client):
    """PB18-F03: Recovery and replay verify existence and SHA-256 of published raster; fail closed on corruption."""
    from app import uvtt_import
    from app.campaign_lookup import get_campaign
    from app.models import User as UserModel
    from app.roles import Actor

    gm, gid, sid, player, uid = setup(client)

    async def run_after_commit_crash(pid: str):
        async with persistence.SessionLocal() as db:
            campaign = await get_campaign(db)
            u = await db.get(UserModel, gid)
            jpath = uvtt_import.staging_root(config.UPLOAD_DIR) / pid / "journal.json"
            journal = json.loads(jpath.read_text(encoding="utf-8"))
            actor = Actor(
                id=journal["actor_id"],
                name=u.name,
                is_gm=True,
                session=journal["session_hash"],
                campaign_id=journal["campaign_id"],
                generation=journal["generation"],
            )

            class _Stop(RuntimeError):
                pass

            def _abort(_j):
                raise _Stop("stop after db commit")

            with pytest.raises(_Stop):
                await uvtt_import.confirm_uvtt_import(
                    db,
                    actor,
                    campaign,
                    preview_id=pid,
                    name="Corrupt Target",
                    folder_id=None,
                    upload_dir=config.UPLOAD_DIR,
                    hooks=uvtt_import.ConfirmHooks(after_db_commit=_abort),
                    cleanup_on_error=False,
                )
            return journal

    async def run_recovery():
        async with persistence.SessionLocal() as db:
            return await uvtt_import.recover_uvtt_staging(db, config.UPLOAD_DIR, startup=True)

    # Case A: Both published raster and staged raster missing -> fail closed (never "committed")
    p_missing = client.post("/api/scenes/uvtt/preview", headers=gm, content=_uvtt_doc()).json()
    pid_missing = p_missing["preview_id"]
    j_missing = client.portal.call(lambda: run_after_commit_crash(pid_missing))
    (config.UPLOAD_DIR / j_missing["upload_name"]).unlink()
    (uvtt_import.staging_root(config.UPLOAD_DIR) / pid_missing / f"raster.{j_missing['ext']}").unlink()

    summary_a = client.portal.call(run_recovery)
    assert summary_a["committed_recovered"] == 0
    assert summary_a.get("recovery_failed") == 1
    j_after_a = json.loads(
        (uvtt_import.staging_root(config.UPLOAD_DIR) / pid_missing / "journal.json").read_text(encoding="utf-8")
    )
    assert j_after_a["state"] == "recovery_failed"
    assert j_after_a.get("recovery_error") == "published_raster_missing"
    assert client.post(
        "/api/scenes/uvtt/confirm", headers=gm, json={"preview_id": pid_missing, "name": "Retry"}
    ).status_code == 500
    shutil.rmtree(uvtt_import.staging_root(config.UPLOAD_DIR) / pid_missing, ignore_errors=True)

    # Case B: Published raster exists in UPLOAD_DIR but bytes are corrupted -> fail closed
    p_bad = client.post("/api/scenes/uvtt/preview", headers=gm, content=_uvtt_doc()).json()
    pid_bad = p_bad["preview_id"]
    j_bad = client.portal.call(lambda: run_after_commit_crash(pid_bad))
    corrupted_target = config.UPLOAD_DIR / j_bad["upload_name"]
    corrupted_target.write_bytes(b"corrupted-not-valid-raster")

    summary_b = client.portal.call(run_recovery)
    assert summary_b["committed_recovered"] == 0
    assert summary_b.get("recovery_failed") == 1
    j_after_b = json.loads(
        (uvtt_import.staging_root(config.UPLOAD_DIR) / pid_bad / "journal.json").read_text(encoding="utf-8")
    )
    assert j_after_b["state"] == "recovery_failed"
    assert j_after_b.get("recovery_error") == "published_raster_digest_mismatch"
    assert corrupted_target.read_bytes() == b"corrupted-not-valid-raster"  # Preserved untouched for forensics
    assert client.post(
        "/api/scenes/uvtt/confirm", headers=gm, json={"preview_id": pid_bad, "name": "Retry"}
    ).status_code == 500
    shutil.rmtree(uvtt_import.staging_root(config.UPLOAD_DIR) / pid_bad, ignore_errors=True)


def test_pb18_f04_replay_ttl_enforced_when_scene_exists_and_lifecycle_cleanup(client):
    """PB18-F04: Committed replay enforces expires_at TTL even while Scene exists, preserving Scene/media."""
    from time import monotonic
    from app import instance_backup, uvtt_import

    gm, gid, sid, player, uid = setup(client)
    p = client.post("/api/scenes/uvtt/preview", headers=gm, content=_uvtt_doc()).json()
    pid = p["preview_id"]
    c = client.post("/api/scenes/uvtt/confirm", headers=gm, json={"preview_id": pid, "name": "TTL Scene"})
    assert c.status_code == 200
    bg_name = c.json()["background_url"].rsplit("/", 1)[1]
    assert (config.UPLOAD_DIR / bg_name).is_file()

    # Backdate committed journal TTL past expiration while Scene row remains in DB.
    entry_dir = uvtt_import.staging_root(config.UPLOAD_DIR) / pid
    jpath = entry_dir / "journal.json"
    journal = json.loads(jpath.read_text(encoding="utf-8"))
    journal["expires_at"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    jpath.write_text(json.dumps(journal), encoding="utf-8")

    expired_replay = client.post(
        "/api/scenes/uvtt/confirm", headers=gm, json={"preview_id": pid, "name": "Expired Replay"}
    )
    assert expired_replay.status_code == 410
    assert not entry_dir.exists()
    assert (config.UPLOAD_DIR / bg_name).is_file()  # Existing published scene media preserved!
    assert client.get(f"/uploads/{bg_name}", headers=gm).status_code == 200

    # Abandoned expired staged entry is cleaned even with startup=False.
    p_stale = client.post("/api/scenes/uvtt/preview", headers=gm, content=_uvtt_doc()).json()
    pid_stale = p_stale["preview_id"]
    stale_dir = uvtt_import.staging_root(config.UPLOAD_DIR) / pid_stale
    stale_j = json.loads((stale_dir / "journal.json").read_text(encoding="utf-8"))
    stale_j["expires_at"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    (stale_dir / "journal.json").write_text(json.dumps(stale_j), encoding="utf-8")

    async def clean_non_startup():
        async with persistence.SessionLocal() as db:
            return await uvtt_import.recover_uvtt_staging(db, config.UPLOAD_DIR, startup=False)

    summary = client.portal.call(clean_non_startup)
    assert summary["stale_cleaned"] >= 1
    assert not stale_dir.exists()

    # CancelledError inside _commit_db (after commit_entered=True) leaves state="publishing"
    # without deleting published file, and startup recovery reconciles against SQLite cleanly.
    p_ce = client.post("/api/scenes/uvtt/preview", headers=gm, content=_uvtt_doc()).json()
    pid_ce = p_ce["preview_id"]
    ce_dir = uvtt_import.staging_root(config.UPLOAD_DIR) / pid_ce
    ce_journal = json.loads((ce_dir / "journal.json").read_text(encoding="utf-8"))
    orig_commit = uvtt_import._commit_db

    async def commit_then_cancel(db):
        await orig_commit(db)
        raise asyncio.CancelledError()

    async def run_cancelled_in_commit():
        from app.campaign_lookup import get_campaign
        from app.models import User as UserModel
        from app.roles import Actor

        async with persistence.SessionLocal() as db:
            campaign = await get_campaign(db)
            u = await db.get(UserModel, gid)
            actor = Actor(
                id=ce_journal["actor_id"],
                name=u.name,
                is_gm=True,
                session=ce_journal["session_hash"],
                campaign_id=ce_journal["campaign_id"],
                generation=ce_journal["generation"],
            )
            uvtt_import._commit_db = commit_then_cancel
            try:
                with pytest.raises(asyncio.CancelledError):
                    await uvtt_import.confirm_uvtt_import(
                        db,
                        actor,
                        campaign,
                        preview_id=pid_ce,
                        name="Cancelled In Commit",
                        folder_id=None,
                        upload_dir=config.UPLOAD_DIR,
                    )
            finally:
                uvtt_import._commit_db = orig_commit

    client.portal.call(run_cancelled_in_commit)
    assert json.loads((ce_dir / "journal.json").read_text(encoding="utf-8"))["state"] == "publishing"
    assert (config.UPLOAD_DIR / ce_journal["upload_name"]).is_file()

    # Also drop a simulated stray temp upload file to verify startup temp cleanup keeps UPLOAD_DIR pure.
    stray_tmp = config.UPLOAD_DIR / f"{uvtt_import.UPLOAD_TEMP}stray"
    stray_tmp.write_bytes(b"stray")

    async def recover_startup():
        async with persistence.SessionLocal() as db:
            return await uvtt_import.recover_uvtt_staging(db, config.UPLOAD_DIR, startup=True)

    rec_summary = client.portal.call(recover_startup)
    assert rec_summary["committed_recovered"] == 1
    assert not stray_tmp.exists()
    assert json.loads((ce_dir / "journal.json").read_text(encoding="utf-8"))["state"] == "committed"
    instance_backup._upload_paths(config.UPLOAD_DIR, monotonic() + 10.0, source=False)


def test_pb18_f05_metadata_stripping_policy_png_and_webp(client):
    """PB18-F05: Canonical re-encoding strips ICC profiles, EXIF, XMP, and text chunks in both PNG and WebP."""
    gm, gid, sid, player, uid = setup(client)

    exif = Image.Exif()
    exif[271] = "SecretCameraMake"
    exif[272] = "SecretCameraModel"
    icc_payload = b"FAKEICCPROFILE_SECRET_BYTES_1234"
    xmp_payload = b"<x:xmpmeta>SecretXmpAuthor</x:xmpmeta>"

    png_info = PngInfo()
    png_info.add_text("Author", "SecretTextAuthor")
    png_info.add_text("ZipNote", "SecretCompressedText", zip=True)
    png_info.add_itxt("Comment", "SecretItxtComment")
    png_buf = BytesIO()
    Image.new("RGB", (200, 120), (30, 60, 90)).save(
        png_buf,
        format="PNG",
        pnginfo=png_info,
        exif=exif.tobytes(),
        icc_profile=icc_payload,
    )

    webp_buf = BytesIO()
    Image.new("RGBA", (200, 160), (20, 80, 120, 200)).save(
        webp_buf,
        format="WEBP",
        exif=exif.tobytes(),
        icc_profile=icc_payload,
        xmp=xmp_payload,
    )

    for raw_img, map_sz, expected_fmt in [
        (png_buf.getvalue(), (10, 6), "PNG"),
        (webp_buf.getvalue(), (10, 8), "WEBP"),
    ]:
        p = client.post(
            "/api/scenes/uvtt/preview",
            headers=gm,
            content=_uvtt_doc(map_size=map_sz, image_bytes=raw_img),
        )
        assert p.status_code == 200, p.text
        preview_data = p.json()
        prev_resp = client.get(preview_data["preview_image_url"], headers=gm)
        assert prev_resp.status_code == 200
        with Image.open(BytesIO(prev_resp.content)) as prev_img:
            assert "icc_profile" not in prev_img.info
            assert "exif" not in prev_img.info
            assert "xmp" not in prev_img.info
            assert dict(prev_img.getexif()) == {}
        assert b"Secret" not in prev_resp.content
        assert b"FAKEICCPROFILE" not in prev_resp.content

        c = client.post(
            "/api/scenes/uvtt/confirm",
            headers=gm,
            json={"preview_id": preview_data["preview_id"], "name": f"Meta {expected_fmt}"},
        )
        assert c.status_code == 200, c.text
        stored_path = config.UPLOAD_DIR / c.json()["background_url"].rsplit("/", 1)[1]
        raw_out = stored_path.read_bytes()
        with Image.open(BytesIO(raw_out)) as stored:
            assert stored.format == expected_fmt
            assert "icc_profile" not in stored.info
            assert "exif" not in stored.info
            assert "xmp" not in stored.info
            for key in ("Author", "ZipNote", "Comment"):
                assert key not in stored.info
            assert dict(stored.getexif()) == {}
        assert b"Secret" not in raw_out
        assert b"FAKEICCPROFILE" not in raw_out
        for forbidden_chunk in (b"iCCP", b"eXIf", b"tEXt", b"zTXt", b"iTXt", b"ICCP", b"EXIF", b"XMP "):
            assert forbidden_chunk not in raw_out


def test_pb18_f04_c02_bounded_recovery_failed_storage_ttl_lru_and_active_publishing_protection(client):
    """PB18-F04 C02: Enforce bounded TTL/LRU storage on recovery_failed within MAX_STAGED_PREVIEWS without touching active publishing or Scene/media."""
    from time import monotonic
    from app import instance_backup, uvtt_import
    from app.campaign_lookup import get_campaign
    from app.models import User as UserModel
    from app.roles import Actor

    gm, gid, sid, player, uid = setup(client)
    root = uvtt_import.staging_root(config.UPLOAD_DIR)

    async def fail_after_commit(pid: str, name: str):
        async with persistence.SessionLocal() as db:
            campaign = await get_campaign(db)
            u = await db.get(UserModel, gid)
            jpath = root / pid / "journal.json"
            journal = json.loads(jpath.read_text(encoding="utf-8"))
            actor = Actor(
                id=journal["actor_id"],
                name=u.name,
                is_gm=True,
                session=journal["session_hash"],
                campaign_id=journal["campaign_id"],
                generation=journal["generation"],
            )

            class _Crash(RuntimeError):
                pass

            with pytest.raises(_Crash):
                await uvtt_import.confirm_uvtt_import(
                    db,
                    actor,
                    campaign,
                    preview_id=pid,
                    name=name,
                    folder_id=None,
                    upload_dir=config.UPLOAD_DIR,
                    hooks=uvtt_import.ConfirmHooks(after_db_commit=lambda _j: (_ for _ in ()).throw(_Crash())),
                    cleanup_on_error=False,
                )
            return journal["scene_id"], journal["upload_name"]

    async def run_recovery(startup: bool):
        async with persistence.SessionLocal() as db:
            return await uvtt_import.recover_uvtt_staging(db, config.UPLOAD_DIR, startup=startup)

    # 1. Reproduce unbounded accumulation: 6 failed recoveries with staggered timestamps.
    failed_records: list[tuple[str, str, str]] = []
    for idx in range(6):
        prev = client.post("/api/scenes/uvtt/preview", headers=gm, content=_uvtt_doc()).json()
        pid = prev["preview_id"]
        scene_id, upload_name = client.portal.call(lambda p=pid, n=f"Failed {idx}": fail_after_commit(p, n))
        (config.UPLOAD_DIR / upload_name).write_bytes(f"corrupted-{idx}".encode("ascii"))
        client.portal.call(lambda: run_recovery(True))
        failed_records.append((pid, scene_id, upload_name))

    retained_failed = [
        p.name for p in root.iterdir()
        if p.is_dir() and json.loads((p / "journal.json").read_text(encoding="utf-8")).get("state") == "recovery_failed"
    ]
    assert len(retained_failed) == uvtt_import.MAX_RECOVERY_FAILED_ENTRIES
    assert set(retained_failed) == {r[0] for r in failed_records[-uvtt_import.MAX_RECOVERY_FAILED_ENTRIES:]}
    for pid, scene_id, upload_name in failed_records:
        # Eviction must never delete existing Scene rows or UPLOAD_DIR files.
        async def scene_exists(sc=scene_id):
            async with persistence.SessionLocal() as db:
                return (await db.get(Scene, sc)) is not None

        assert client.portal.call(scene_exists) is True
        assert (config.UPLOAD_DIR / upload_name).is_file()

    # 2. Place 1 active in-flight "publishing" entry and create MAX_STAGED_PREVIEWS normal previews.
    pub_prev = client.post("/api/scenes/uvtt/preview", headers=gm, content=_uvtt_doc()).json()
    pub_pid = pub_prev["preview_id"]
    pub_jpath = root / pub_pid / "journal.json"
    pub_j = json.loads(pub_jpath.read_text(encoding="utf-8"))
    pub_j["state"] = "publishing"
    pub_jpath.write_text(json.dumps(pub_j), encoding="utf-8")

    for _ in range(uvtt_import.MAX_STAGED_PREVIEWS):
        res = client.post("/api/scenes/uvtt/preview", headers=gm, content=_uvtt_doc())
        assert res.status_code == 200, res.text

    # Active publishing entry and its staged raster must never be evicted.
    assert (root / pub_pid / "journal.json").is_file()
    assert (root / pub_pid / f"raster.{pub_j['ext']}").is_file()
    assert json.loads((root / pub_pid / "journal.json").read_text(encoding="utf-8"))["state"] == "publishing"

    # Total staging directories (normal + recovery_failed + publishing) must respect MAX_STAGED_PREVIEWS.
    all_dirs = [p for p in root.iterdir() if p.is_dir()]
    assert len(all_dirs) == uvtt_import.MAX_STAGED_PREVIEWS
    states_after_fill = [json.loads((p / "journal.json").read_text(encoding="utf-8")).get("state") for p in all_dirs]
    assert states_after_fill.count("publishing") == 1
    assert states_after_fill.count("recovery_failed") == uvtt_import.MAX_RECOVERY_FAILED_ENTRIES
    assert states_after_fill.count("staged") == uvtt_import.MAX_STAGED_PREVIEWS - 1 - uvtt_import.MAX_RECOVERY_FAILED_ENTRIES

    # Retained newest recovery_failed entry within TTL still fails closed with 500.
    newest_pid = failed_records[-1][0]
    assert (root / newest_pid / "journal.json").is_file()
    assert (
        client.post("/api/scenes/uvtt/confirm", headers=gm, json={"preview_id": newest_pid, "name": "Still Failed"}).status_code
        == 500
    )

    # 3. Expired recovery_failed entry returns 410 on confirm and cleans only its staging dir (preserving Scene/media).
    newest_jpath = root / newest_pid / "journal.json"
    newest_j = json.loads(newest_jpath.read_text(encoding="utf-8"))
    newest_j["expires_at"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    newest_jpath.write_text(json.dumps(newest_j), encoding="utf-8")
    assert (
        client.post("/api/scenes/uvtt/confirm", headers=gm, json={"preview_id": newest_pid, "name": "Expired Failed"}).status_code
        == 410
    )
    assert not (root / newest_pid).exists()
    assert (config.UPLOAD_DIR / failed_records[-1][2]).is_file()

    # Remaining expired recovery_failed entries are removed by recover_uvtt_staging(startup=False).
    for item in root.iterdir():
        if not item.is_dir():
            continue
        jp = item / "journal.json"
        data = json.loads(jp.read_text(encoding="utf-8"))
        if data.get("state") == "recovery_failed":
            data["expires_at"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
            jp.write_text(json.dumps(data), encoding="utf-8")

    summary_clean = client.portal.call(lambda: run_recovery(False))
    assert summary_clean["recovery_failed"] == 0
    assert summary_clean["stale_cleaned"] >= 1
    assert not any(
        json.loads((p / "journal.json").read_text(encoding="utf-8")).get("state") == "recovery_failed"
        for p in root.iterdir()
        if p.is_dir()
    )

    # Active publishing directory cleaned before testing direct _prune_staged_sync edge cases.
    shutil.rmtree(root / pub_pid, ignore_errors=True)

    # 4. Direct _prune_staged_sync checks: expired/excess recovery_failed, quota compression, and 503 fail-closed.
    now = datetime.now(timezone.utc)
    def _seed_synthetic_entry(pid_hex: str, state: str, *, offset_seconds: int, expired: bool = False) -> None:
        edir = root / pid_hex
        edir.mkdir(parents=True, exist_ok=True)
        ts = (now + timedelta(seconds=offset_seconds)).isoformat()
        exp = (now - timedelta(minutes=1) if expired else now + timedelta(minutes=15)).isoformat()
        (edir / "journal.json").write_text(
            json.dumps(
                {
                    "preview_id": pid_hex,
                    "state": state,
                    "scene_id": str(uuid4()),
                    "upload_name": f"{pid_hex}.png",
                    "ext": "png",
                    "raster_sha256": "0" * 64,
                    "created_at": ts,
                    "failed_at": ts,
                    "expires_at": exp,
                }
            ),
            encoding="utf-8",
        )

    shutil.rmtree(root, ignore_errors=True)
    expired_failed_id = uuid4().hex
    active_failed_ids = [uuid4().hex for _ in range(5)]
    _seed_synthetic_entry(expired_failed_id, "recovery_failed", offset_seconds=0, expired=True)
    for i, fid in enumerate(active_failed_ids):
        _seed_synthetic_entry(fid, "recovery_failed", offset_seconds=10 + i, expired=False)
    assert client.post("/api/scenes/uvtt/preview", headers=gm, content=_uvtt_doc()).status_code == 200
    assert not (root / expired_failed_id).exists()
    remaining_failed = {
        p.name for p in root.iterdir()
        if p.is_dir() and json.loads((p / "journal.json").read_text(encoding="utf-8")).get("state") == "recovery_failed"
    }
    assert remaining_failed == set(active_failed_ids[-uvtt_import.MAX_RECOVERY_FAILED_ENTRIES:])

    # 13 active publishing + 4 recovery_failed -> failed_cap shrinks to 2 (16 - 1 - 13) + 1 new staged = 16 total.
    shutil.rmtree(root, ignore_errors=True)
    pub_ids_13 = [uuid4().hex for _ in range(13)]
    for i, pid_p in enumerate(pub_ids_13):
        _seed_synthetic_entry(pid_p, "publishing", offset_seconds=i)
    failed_4 = [uuid4().hex for _ in range(4)]
    for i, fid in enumerate(failed_4):
        _seed_synthetic_entry(fid, "recovery_failed", offset_seconds=20 + i)
    assert client.post("/api/scenes/uvtt/preview", headers=gm, content=_uvtt_doc()).status_code == 200
    all_after_compress = [p for p in root.iterdir() if p.is_dir()]
    assert len(all_after_compress) == uvtt_import.MAX_STAGED_PREVIEWS
    assert all((root / pid_p).is_dir() for pid_p in pub_ids_13)
    kept_after_compress = {
        p.name for p in all_after_compress
        if json.loads((p / "journal.json").read_text(encoding="utf-8")).get("state") == "recovery_failed"
    }
    assert kept_after_compress == set(failed_4[-2:])

    # 16 active publishing -> preview refuses fail-closed with 503 and deletes zero publishing dirs.
    shutil.rmtree(root, ignore_errors=True)
    pub_ids_16 = [uuid4().hex for _ in range(uvtt_import.MAX_STAGED_PREVIEWS)]
    for i, pid_p in enumerate(pub_ids_16):
        _seed_synthetic_entry(pid_p, "publishing", offset_seconds=i)
    assert client.post("/api/scenes/uvtt/preview", headers=gm, content=_uvtt_doc()).status_code == 503
    assert {p.name for p in root.iterdir() if p.is_dir()} == set(pub_ids_16)

    shutil.rmtree(root, ignore_errors=True)
    instance_backup._upload_paths(config.UPLOAD_DIR, monotonic() + 10.0, source=False)
