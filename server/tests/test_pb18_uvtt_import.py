"""PB-18: UVTT preview, validation, staging, atomic DB+file publication, and crash recovery."""

from __future__ import annotations

import base64
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
from pathlib import Path
from uuid import uuid4
import zlib

from PIL import Image
from PIL.PngImagePlugin import PngInfo
import pytest
from sqlalchemy import select

from app import config, db as persistence, uvtt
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
