"""PB-18: Read-only UVTT preview, staging, canonical re-encoding, and atomic publication."""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import hashlib
from io import BytesIO
import json
import logging
import math
import os
from pathlib import Path
import re
import shutil
from tempfile import NamedTemporaryFile
from typing import Any, Callable
import uuid

import anyio
from fastapi import HTTPException
from PIL import Image
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from . import config, uvtt
from .campaign_lifecycle import commit as lifecycle_commit
from .models import Campaign, LightSourceRecord, Scene, SceneFolder, Wall
from .roles import Actor
from .upload_files import UPLOAD_TEMP

log = logging.getLogger("laterna.uvtt_import")

MIN_SCENE_SIDE = 100
MAX_SCENE_SIDE = config.MAX_SCENE_SIDE
MIN_GRID_SIZE = 10
MAX_GRID_SIZE = 400

PREVIEW_MAX_SIDE = (960, 600)
PREVIEW_TTL_SECONDS = 900
COMMITTED_REPLAY_TTL_SECONDS = 900
RECOVERY_FAILED_TTL_SECONDS = 900
MAX_STAGED_PREVIEWS = 16
MAX_RECOVERY_FAILED_ENTRIES = 4
_PREVIEW_ID_RE = re.compile(r"^[0-9a-f]{32}$")


def staging_root(upload_dir: Path) -> Path:
    """Return the internal staging directory outside UPLOAD_DIR (mirrors previews.PREVIEW_DIR)."""
    return upload_dir.parent / (upload_dir.name + "-uvtt-staging")


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _fsync_dir(directory: Path) -> None:
    try:
        fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def _atomic_write_bytes(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=target.parent, prefix=UPLOAD_TEMP, delete=False) as tmp:
        tmp_path = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            tmp_path.replace(target)
            _fsync_dir(target.parent)
        finally:
            tmp.close()
            tmp_path.unlink(missing_ok=True)


def _atomic_write_json(target: Path, payload: dict[str, Any]) -> None:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    _atomic_write_bytes(target, raw)


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _remove_dir_and_prune_root(entry_dir: Path, root: Path) -> None:
    shutil.rmtree(entry_dir, ignore_errors=True)
    try:
        if root.exists() and not any(root.iterdir()):
            root.rmdir()
    except OSError:
        pass


def validate_scene_plan(plan: uvtt.UvttScenePlan) -> list[uvtt.Diagnostic]:
    """Enforce canonical Laterna scene limits beyond PB-17's plan.publishable flag."""
    issues: list[uvtt.Diagnostic] = []
    if not (MIN_SCENE_SIDE <= plan.width <= MAX_SCENE_SIDE):
        issues.append(
            uvtt.Diagnostic(
                "blocking",
                "/resolution/map_size",
                "scene_width_out_of_range",
                f"Ширина сцены {plan.width}px должна быть от {MIN_SCENE_SIDE} до {MAX_SCENE_SIDE}px",
            )
        )
    if not (MIN_SCENE_SIDE <= plan.height <= MAX_SCENE_SIDE):
        issues.append(
            uvtt.Diagnostic(
                "blocking",
                "/resolution/map_size",
                "scene_height_out_of_range",
                f"Высота сцены {plan.height}px должна быть от {MIN_SCENE_SIDE} до {MAX_SCENE_SIDE}px",
            )
        )
    if not (MIN_GRID_SIZE <= plan.grid_size <= MAX_GRID_SIZE):
        issues.append(
            uvtt.Diagnostic(
                "blocking",
                "/resolution/pixels_per_grid",
                "grid_size_out_of_range",
                f"Размер клетки {plan.grid_size}px должен быть от {MIN_GRID_SIZE} до {MAX_GRID_SIZE}px",
            )
        )
    has_wall_blocking = any(d.code == "wall_limit_exceeded" for d in plan.blocking_issues)
    if len(plan.walls) > uvtt.MAX_SCENE_WALLS and not has_wall_blocking:
        issues.append(
            uvtt.Diagnostic(
                "blocking",
                "",
                "wall_limit_exceeded",
                f"Число стен и дверей ({len(plan.walls)}) превышает лимит {uvtt.MAX_SCENE_WALLS}",
            )
        )
    if len(plan.lights) > uvtt.MAX_SCENE_LIGHTS:
        issues.append(
            uvtt.Diagnostic(
                "blocking",
                "/lights",
                "light_limit_exceeded",
                f"Число источников света ({len(plan.lights)}) превышает лимит {uvtt.MAX_SCENE_LIGHTS}",
            )
        )
    for wall in plan.walls:
        if (
            not (0.0 <= wall.x1 <= plan.width and 0.0 <= wall.x2 <= plan.width)
            or not (0.0 <= wall.y1 <= plan.height and 0.0 <= wall.y2 <= plan.height)
            or (wall.x1, wall.y1) == (wall.x2, wall.y2)
        ):
            issues.append(
                uvtt.Diagnostic(
                    "blocking",
                    "/line_of_sight",
                    "invalid_scene_wall",
                    "Нормализованный сегмент стены выходит за пределы сцены или вырожден",
                )
            )
            break
    max_diag = math.hypot(plan.width, plan.height)
    for light in plan.lights:
        if (
            not (0.0 <= light.x <= plan.width and 0.0 <= light.y <= plan.height)
            or not (0.0 <= light.bright_radius <= light.dim_radius)
            or not (0.0 < light.dim_radius <= max_diag)
        ):
            issues.append(
                uvtt.Diagnostic(
                    "blocking",
                    "/lights",
                    "invalid_scene_light",
                    "Источник света выходит за допустимые пределы сцены",
                )
            )
            break
    return issues


def _diagnostic_dict(diag: uvtt.Diagnostic) -> dict[str, str]:
    return {
        "disposition": diag.disposition,
        "path": diag.path,
        "code": diag.code,
        "reason": diag.reason,
    }


def _decode_and_transcode_sync(
    raw_bytes: bytes,
) -> tuple[uvtt.UvttScenePlan, list[uvtt.Diagnostic], bytes, str, str, bytes]:
    """CPU/memory-heavy UVTT parse, canonical pixel-only re-encode, and preview WebP generation.

    Metadata policy: strip all non-pixel ancillary metadata (EXIF, XMP, ICC profiles,
    PNG text chunks tEXt/zTXt/iTXt, WebP metadata chunks) from both published raster
    and preview thumbnail by rebuilding images strictly from raw RGB/RGBA pixel buffers.
    """
    plan = uvtt.parse_uvtt_scene(raw_bytes)
    scene_errors = validate_scene_plan(plan)

    with Image.open(BytesIO(plan.source.image.data), formats=[plan.source.image.format]) as src_img:
        src_img.load()
        has_alpha = "A" in src_img.getbands() or (
            src_img.mode == "P" and "transparency" in src_img.info
        )
        canonical_mode = "RGBA" if has_alpha else "RGB"
        converted = src_img.convert(canonical_mode)
        # Reconstruct from raw pixel bytes rather than relying on convert() alone,
        # because Pillow preserves icc_profile / info entries across convert().
        canonical_img = Image.frombytes(canonical_mode, converted.size, converted.tobytes())
        ext = "webp" if plan.source.image.format == "WEBP" else "png"
        canonical_buf = BytesIO()
        if ext == "webp":
            canonical_img.save(canonical_buf, format="WEBP", quality=92, method=4)
        else:
            canonical_img.save(canonical_buf, format="PNG", optimize=False, pnginfo=None, icc_profile=None)
        canonical_bytes = canonical_buf.getvalue()
        raster_sha256 = hashlib.sha256(canonical_bytes).hexdigest()

        preview_src = canonical_img.convert("RGB")
        preview_img = Image.frombytes("RGB", preview_src.size, preview_src.tobytes())
        preview_img.thumbnail(PREVIEW_MAX_SIDE, Image.Resampling.LANCZOS)
        preview_buf = BytesIO()
        preview_img.save(preview_buf, format="WEBP", quality=75)
        preview_bytes = preview_buf.getvalue()

    return plan, scene_errors, canonical_bytes, ext, raster_sha256, preview_bytes


def _journal_timestamp(journal: dict[str, Any], *keys: str) -> datetime:
    for key in keys:
        val = journal.get(key)
        if isinstance(val, str):
            try:
                dt = datetime.fromisoformat(val)
                return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
            except ValueError:
                pass
    return datetime.min.replace(tzinfo=timezone.utc)


def _prune_staged_sync(root: Path, now: datetime) -> None:
    if not root.exists():
        return
    publishing_count = 0
    failed_entries: list[tuple[datetime, Path, dict[str, Any]]] = []
    normal_entries: list[tuple[datetime, Path, dict[str, Any]]] = []
    for item in root.iterdir():
        if not item.is_dir() or item.is_symlink():
            continue
        jpath = item / "journal.json"
        try:
            journal = _read_json(jpath)
            state = journal.get("state")
            expires_at = datetime.fromisoformat(journal["expires_at"])
            created_at = datetime.fromisoformat(journal["created_at"])
        except Exception:
            shutil.rmtree(item, ignore_errors=True)
            continue
        if state == "publishing":
            publishing_count += 1
            continue  # Never delete an in-flight publishing entry outside recovery.
        if expires_at <= now:
            shutil.rmtree(item, ignore_errors=True)
            continue
        if state == "recovery_failed":
            failed_entries.append((_journal_timestamp(journal, "failed_at", "created_at"), item, journal))
            continue
        normal_entries.append((created_at, item, journal))

    if publishing_count >= MAX_STAGED_PREVIEWS:
        raise HTTPException(503, "слишком много активных публикаций UVTT; повторите позже")

    slots_for_existing = MAX_STAGED_PREVIEWS - 1 - publishing_count
    failed_cap = min(MAX_RECOVERY_FAILED_ENTRIES, slots_for_existing)
    if len(failed_entries) > failed_cap:
        failed_entries.sort(key=lambda pair: pair[0])
        for _, item, _ in failed_entries[: len(failed_entries) - failed_cap]:
            shutil.rmtree(item, ignore_errors=True)
        failed_entries = failed_entries[len(failed_entries) - failed_cap :]

    normal_cap = max(0, slots_for_existing - len(failed_entries))
    if len(normal_entries) > normal_cap:
        normal_entries.sort(key=lambda pair: pair[0])
        for _, item, _ in normal_entries[: len(normal_entries) - normal_cap]:
            shutil.rmtree(item, ignore_errors=True)


def _write_staged_preview_sync(
    *,
    upload_dir: Path,
    preview_id: str,
    journal: dict[str, Any],
    preview_bytes: bytes,
    canonical_bytes: bytes | None,
    ext: str,
) -> None:
    root = staging_root(upload_dir)
    root.mkdir(parents=True, exist_ok=True)
    _prune_staged_sync(root, _now_utc())
    entry_dir = root / preview_id
    entry_dir.mkdir(parents=True, exist_ok=False)
    try:
        _atomic_write_bytes(entry_dir / "preview.webp", preview_bytes)
        if canonical_bytes is not None:
            _atomic_write_bytes(entry_dir / f"raster.{ext}", canonical_bytes)
        _atomic_write_json(entry_dir / "journal.json", journal)
    except Exception:
        _remove_dir_and_prune_root(entry_dir, root)
        raise


def _build_preview_dto(journal: dict[str, Any], campaign_id: str, generation: int) -> dict[str, Any]:
    plan = journal["plan"]
    walls = plan["walls"]
    lights = plan["lights"]
    door_count = sum(1 for w in walls if w["kind"] == "door")
    wall_count = len(walls) - door_count
    pid = journal["preview_id"]
    return {
        "preview_id": pid,
        "can_confirm": journal["can_confirm"],
        "format_version": plan["format_version"],
        "width": plan["width"],
        "height": plan["height"],
        "grid_size": plan["grid_size"],
        "lighting_ambient": plan["lighting_ambient"],
        "counts": {
            "walls": wall_count,
            "doors": door_count,
            "lights": len(lights),
            "enabled_lights": sum(1 for l in lights if l["enabled"]),
        },
        "walls": walls,
        "lights": lights,
        "warnings": plan["warnings"],
        "blocking_issues": plan["blocking_issues"],
        "loss_report": plan["loss_report"],
        "preview_image_url": (
            f"/api/scenes/uvtt/preview/{pid}/image?campaign_id={campaign_id}&generation={generation}"
        ),
    }


async def create_uvtt_preview(
    *,
    raw_bytes: bytes,
    actor: Actor,
    campaign_id: str,
    upload_dir: Path,
) -> dict[str, Any]:
    """Decode and validate a UVTT document off the event loop and stage it without creating a scene.

    CampaignTransport enforces single-campaign admission via operation(), while
    anyio.to_thread.run_sync keeps the event loop non-blocking for WS heartbeats.
    """
    if not actor.is_gm:
        raise HTTPException(403, "импорт UVTT доступен только ГМ")

    try:
        plan, scene_errors, canonical_bytes, ext, raster_sha256, preview_bytes = (
            await anyio.to_thread.run_sync(_decode_and_transcode_sync, raw_bytes)
        )
    except uvtt.UvttParseError as exc:
        raise HTTPException(
            422,
            detail={
                "message": exc.diagnostic.reason,
                "diagnostic": _diagnostic_dict(exc.diagnostic),
            },
        ) from None

    all_blocking = (*plan.blocking_issues, *scene_errors)
    all_report = (*plan.loss_report, *scene_errors)
    can_confirm = len(all_blocking) == 0

    now = _now_utc()
    preview_id = uuid.uuid4().hex
    scene_id = str(uuid.uuid4())
    upload_name = f"{uuid.uuid4().hex}.{ext}"

    journal: dict[str, Any] = {
        "preview_id": preview_id,
        "state": "staged",
        "scene_id": scene_id,
        "upload_name": upload_name,
        "ext": ext,
        "raster_sha256": raster_sha256,
        "campaign_id": campaign_id,
        "generation": actor.generation,
        "actor_id": actor.id,
        "session_hash": actor.session,
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(seconds=PREVIEW_TTL_SECONDS)).isoformat(),
        "can_confirm": can_confirm,
        "campaign_published": False,
        "plan": {
            "format_version": plan.source.metadata.version,
            "width": plan.width,
            "height": plan.height,
            "grid_size": plan.grid_size,
            "lighting_ambient": plan.lighting_ambient,
            "walls": [asdict(w) for w in plan.walls],
            "lights": [asdict(l) for l in plan.lights],
            "warnings": [_diagnostic_dict(d) for d in plan.warnings],
            "blocking_issues": [_diagnostic_dict(d) for d in all_blocking],
            "loss_report": [_diagnostic_dict(d) for d in all_report],
        },
    }

    await anyio.to_thread.run_sync(
        lambda: _write_staged_preview_sync(
            upload_dir=upload_dir,
            preview_id=preview_id,
            journal=journal,
            preview_bytes=preview_bytes,
            canonical_bytes=canonical_bytes if can_confirm else None,
            ext=ext,
        )
    )
    return _build_preview_dto(journal, campaign_id, actor.generation)


def _validate_preview_id(preview_id: str) -> str:
    if not isinstance(preview_id, str) or not _PREVIEW_ID_RE.fullmatch(preview_id):
        raise HTTPException(404, "превью импорта не найдено")
    return preview_id


def _load_authorized_journal_sync(
    *,
    upload_dir: Path,
    preview_id: str,
    actor: Actor,
    campaign_id: str,
) -> tuple[Path, dict[str, Any]]:
    _validate_preview_id(preview_id)
    if not actor.is_gm:
        raise HTTPException(403, "импорт UVTT доступен только ГМ")
    root = staging_root(upload_dir)
    entry_dir = root / preview_id
    jpath = entry_dir / "journal.json"
    if not jpath.is_file() or entry_dir.is_symlink() or jpath.is_symlink():
        raise HTTPException(404, "превью импорта не найдено")
    try:
        journal = _read_json(jpath)
    except Exception:
        raise HTTPException(404, "превью импорта повреждено") from None

    if journal.get("campaign_id") != campaign_id or journal.get("generation") != actor.generation:
        raise HTTPException(404, "превью импорта не найдено")
    if journal.get("actor_id") != actor.id or journal.get("session_hash") != actor.session:
        raise HTTPException(403, "сессия предпросмотра не принадлежит текущему ГМ")
    return entry_dir, journal


async def _load_authorized_journal(
    *,
    upload_dir: Path,
    preview_id: str,
    actor: Actor,
    campaign_id: str,
) -> tuple[Path, dict[str, Any]]:
    return await anyio.to_thread.run_sync(
        lambda: _load_authorized_journal_sync(
            upload_dir=upload_dir,
            preview_id=preview_id,
            actor=actor,
            campaign_id=campaign_id,
        )
    )


def _get_preview_image_path_sync(
    *,
    upload_dir: Path,
    preview_id: str,
    actor: Actor,
    campaign_id: str,
) -> Path:
    entry_dir, journal = _load_authorized_journal_sync(
        upload_dir=upload_dir, preview_id=preview_id, actor=actor, campaign_id=campaign_id
    )
    if journal.get("state") == "committed":
        raise HTTPException(404, "превью уже завершено")
    expires_at = datetime.fromisoformat(journal["expires_at"])
    if expires_at <= _now_utc():
        raise HTTPException(404, "срок действия превью истёк")
    img_path = entry_dir / "preview.webp"
    if not img_path.is_file() or img_path.is_symlink():
        raise HTTPException(404, "изображение превью не найдено")
    return img_path


async def get_preview_image_path(
    *,
    upload_dir: Path,
    preview_id: str,
    actor: Actor,
    campaign_id: str,
) -> Path:
    return await anyio.to_thread.run_sync(
        lambda: _get_preview_image_path_sync(
            upload_dir=upload_dir,
            preview_id=preview_id,
            actor=actor,
            campaign_id=campaign_id,
        )
    )


def _delete_uvtt_preview_sync(
    *,
    upload_dir: Path,
    preview_id: str,
    actor: Actor,
    campaign_id: str,
) -> None:
    entry_dir, journal = _load_authorized_journal_sync(
        upload_dir=upload_dir, preview_id=preview_id, actor=actor, campaign_id=campaign_id
    )
    if journal.get("state") == "publishing":
        raise HTTPException(409, "импорт уже выполняется")
    _remove_dir_and_prune_root(entry_dir, staging_root(upload_dir))


async def delete_uvtt_preview(
    *,
    upload_dir: Path,
    preview_id: str,
    actor: Actor,
    campaign_id: str,
) -> None:
    await anyio.to_thread.run_sync(
        lambda: _delete_uvtt_preview_sync(
            upload_dir=upload_dir,
            preview_id=preview_id,
            actor=actor,
            campaign_id=campaign_id,
        )
    )


def publish_file_from_staging(
    staging_raster: Path,
    upload_dir: Path,
    upload_name: str,
    expected_sha256: str,
) -> bool:
    """Atomically publish the staged canonical raster into UPLOAD_DIR with fsync.

    Returns True if a new file was written by this call, False if the exact
    content-verified file already existed (crash-recovery / replay safe).
    """
    data = staging_raster.read_bytes()
    actual_sha256 = hashlib.sha256(data).hexdigest()
    if actual_sha256 != expected_sha256:
        raise ValueError("Staged raster digest mismatch")

    upload_dir.mkdir(parents=True, exist_ok=True)
    target = upload_dir / upload_name
    if target.exists():
        if hashlib.sha256(target.read_bytes()).hexdigest() == expected_sha256:
            return False
        raise FileExistsError("Upload name collision")

    with NamedTemporaryFile(dir=upload_dir, prefix=UPLOAD_TEMP, delete=False) as output:
        temporary = Path(output.name)
        try:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
            output.close()
            if target.exists():
                if hashlib.sha256(target.read_bytes()).hexdigest() == expected_sha256:
                    return False
                raise FileExistsError("Upload name collision")
            temporary.replace(target)
            _fsync_dir(upload_dir)
            return True
        finally:
            output.close()
            temporary.unlink(missing_ok=True)


@dataclass(frozen=True)
class ConfirmHooks:
    """Optional failure-injection hooks for crash/rollback verification."""

    before_file_publish: Callable[[dict[str, Any]], None] | None = None
    after_file_publish: Callable[[dict[str, Any]], None] | None = None
    before_db_commit: Callable[[dict[str, Any]], None] | None = None
    after_db_commit: Callable[[dict[str, Any]], None] | None = None


async def _commit_db(db: AsyncSession) -> None:
    await lifecycle_commit(db)


def _revalidate_confirm_journal(journal: dict[str, Any]) -> None:
    if not journal.get("can_confirm"):
        blocking = journal.get("plan", {}).get("blocking_issues", [])
        reason = blocking[0]["reason"] if blocking else "импорт заблокирован ошибками валидации"
        raise HTTPException(422, detail={"message": reason, "blocking_issues": blocking})

    plan_data = journal["plan"]
    width = plan_data["width"]
    height = plan_data["height"]
    grid_size = plan_data["grid_size"]
    walls = plan_data["walls"]
    lights = plan_data["lights"]

    if (
        type(width) is not int
        or type(height) is not int
        or type(grid_size) is not int
        or not (MIN_SCENE_SIDE <= width <= MAX_SCENE_SIDE)
        or not (MIN_SCENE_SIDE <= height <= MAX_SCENE_SIDE)
        or not (MIN_GRID_SIZE <= grid_size <= MAX_GRID_SIZE)
    ):
        raise HTTPException(422, "размеры сцены или сетки вне допустимых пределов Laterna")
    if len(walls) > uvtt.MAX_SCENE_WALLS or len(lights) > uvtt.MAX_SCENE_LIGHTS:
        raise HTTPException(422, "превышен лимит стен или источников света сцены")


def _cleanup_heavy_staged_files_sync(entry_dir: Path, ext: str) -> None:
    (entry_dir / f"raster.{ext}").unlink(missing_ok=True)
    (entry_dir / "preview.webp").unlink(missing_ok=True)


def _verify_published_raster_sync(upload_dir: Path, upload_name: str, expected_sha256: str) -> str:
    target = upload_dir / upload_name
    if target.is_symlink() or not target.is_file():
        return "missing"
    if hashlib.sha256(target.read_bytes()).hexdigest() != expected_sha256:
        return "corrupted"
    return "valid"


def _mark_recovery_failed_sync(entry_dir: Path, journal: dict[str, Any], error_code: str) -> None:
    now = _now_utc()
    journal["state"] = "recovery_failed"
    journal["recovery_error"] = error_code
    journal["failed_at"] = now.isoformat()
    journal["expires_at"] = (now + timedelta(seconds=RECOVERY_FAILED_TTL_SECONDS)).isoformat()
    _atomic_write_json(entry_dir / "journal.json", journal)


def _mark_campaign_published_sync(*, upload_dir: Path, preview_id: str) -> None:
    if not isinstance(preview_id, str) or not _PREVIEW_ID_RE.fullmatch(preview_id):
        return
    entry_dir = staging_root(upload_dir) / preview_id
    jpath = entry_dir / "journal.json"
    if entry_dir.is_symlink() or jpath.is_symlink() or not jpath.is_file():
        return
    try:
        journal = _read_json(jpath)
    except Exception:
        return
    if journal.get("campaign_published"):
        return
    journal["campaign_published"] = True
    _atomic_write_json(jpath, journal)


async def mark_campaign_published(*, upload_dir: Path, preview_id: str) -> None:
    """Persist campaign WS publication acknowledgment in the staging journal for replay safety."""
    await anyio.to_thread.run_sync(
        lambda: _mark_campaign_published_sync(upload_dir=upload_dir, preview_id=preview_id)
    )


async def _reconcile_published_raster(
    entry_dir: Path,
    journal: dict[str, Any],
    upload_dir: Path,
) -> str | None:
    upload_name = journal["upload_name"]
    expected_sha256 = journal["raster_sha256"]
    staging_raster = entry_dir / f"raster.{journal['ext']}"

    status = await anyio.to_thread.run_sync(
        _verify_published_raster_sync, upload_dir, upload_name, expected_sha256
    )
    if status == "missing":
        has_staged = await anyio.to_thread.run_sync(
            lambda: staging_raster.is_file() and not staging_raster.is_symlink()
        )
        if has_staged:
            try:
                await anyio.to_thread.run_sync(
                    publish_file_from_staging,
                    staging_raster,
                    upload_dir,
                    upload_name,
                    expected_sha256,
                )
            except (OSError, ValueError, FileExistsError):
                pass
            status = await anyio.to_thread.run_sync(
                _verify_published_raster_sync, upload_dir, upload_name, expected_sha256
            )

    if status == "valid":
        return None
    if status == "missing":
        return "published_raster_missing"
    return "published_raster_digest_mismatch"


async def _replay_committed_scene(
    db: AsyncSession,
    *,
    scene: Scene,
    entry_dir: Path,
    journal: dict[str, Any],
    upload_dir: Path,
) -> dict[str, Any]:
    error_code = await _reconcile_published_raster(entry_dir, journal, upload_dir)
    if error_code is not None:
        await anyio.to_thread.run_sync(_mark_recovery_failed_sync, entry_dir, journal, error_code)
        raise HTTPException(
            500,
            "целостность опубликованного изображения сцены нарушена; импорт не может быть завершён",
        )

    was_committed = journal.get("state") == "committed"
    if not was_committed:
        journal["state"] = "committed"
        journal.setdefault("campaign_published", False)
        journal["expires_at"] = (_now_utc() + timedelta(seconds=COMMITTED_REPLAY_TTL_SECONDS)).isoformat()
        await anyio.to_thread.run_sync(_atomic_write_json, entry_dir / "journal.json", journal)
        await anyio.to_thread.run_sync(_cleanup_heavy_staged_files_sync, entry_dir, journal["ext"])

    walls_count = len((await db.scalars(select(Wall.id).where(Wall.scene_id == scene.id))).all())
    lights_count = len(
        (await db.scalars(select(LightSourceRecord.id).where(LightSourceRecord.scene_id == scene.id))).all()
    )
    return {
        "scene_id": scene.id,
        "name": scene.name,
        "folder_id": scene.folder_id,
        "background_url": scene.background_url,
        "width": scene.width,
        "height": scene.height,
        "grid_size": scene.grid_size,
        "walls_count": walls_count,
        "lights_count": lights_count,
        "idempotent_replay": True,
        "needs_campaign_publish": not bool(journal.get("campaign_published", False)),
    }


async def _unlink_if_unreferenced(
    db: AsyncSession, *, upload_dir: Path, upload_name: str
) -> bool:
    referenced = (
        await db.scalars(
            select(Scene.id).where(Scene.background_url == f"/uploads/{upload_name}").limit(1)
        )
    ).first()
    if referenced is not None:
        return False

    def _unlink() -> bool:
        target = upload_dir / upload_name
        if target.is_file() and not target.is_symlink():
            target.unlink(missing_ok=True)
            return True
        return False

    return await anyio.to_thread.run_sync(_unlink)


async def confirm_uvtt_import(
    db: AsyncSession,
    actor: Actor,
    campaign: Campaign,
    *,
    preview_id: str,
    name: str | None,
    folder_id: str | None,
    upload_dir: Path,
    hooks: ConfirmHooks | None = None,
    cleanup_on_error: bool = True,
) -> dict[str, Any]:
    """Re-validate, atomically publish raster + Scene/Walls/Lights, and support idempotent replays."""
    entry_dir, journal = await _load_authorized_journal(
        upload_dir=upload_dir, preview_id=preview_id, actor=actor, campaign_id=campaign.id
    )
    root = staging_root(upload_dir)

    scene_id = journal["scene_id"]
    upload_name = journal["upload_name"]
    state = journal.get("state")
    expires_at = datetime.fromisoformat(journal["expires_at"])
    expired = expires_at <= _now_utc()
    existing = await db.get(Scene, scene_id)
    if state == "recovery_failed":
        if expired:
            if cleanup_on_error:
                await anyio.to_thread.run_sync(_remove_dir_and_prune_root, entry_dir, root)
            raise HTTPException(410, "срок действия предпросмотра истёк")
        raise HTTPException(
            500,
            "целостность опубликованного изображения сцены нарушена; импорт не может быть завершён",
        )

    if expired:
        if cleanup_on_error:
            if state == "publishing" and existing is None:
                await _unlink_if_unreferenced(db, upload_dir=upload_dir, upload_name=upload_name)
            await anyio.to_thread.run_sync(_remove_dir_and_prune_root, entry_dir, root)
        raise HTTPException(410, "срок действия предпросмотра истёк")

    if existing is not None:
        if existing.campaign_id != campaign.id:
            raise HTTPException(404, "сцена не найдена")
        return await _replay_committed_scene(
            db, scene=existing, entry_dir=entry_dir, journal=journal, upload_dir=upload_dir
        )

    if state == "committed":
        raise HTTPException(409, "импортированная сцена больше недоступна")

    _revalidate_confirm_journal(journal)

    scene_name = str(name or "").strip()[:200] or "Импортированная сцена"
    if folder_id is not None:
        folder = await db.get(SceneFolder, folder_id) if isinstance(folder_id, str) else None
        if folder is None or folder.campaign_id != campaign.id:
            raise HTTPException(422, "папка не найдена")

    ext = journal["ext"]
    staging_raster = entry_dir / f"raster.{ext}"
    if not await anyio.to_thread.run_sync(
        lambda: staging_raster.is_file() and not staging_raster.is_symlink()
    ):
        raise HTTPException(410, "файл предпросмотра отсутствует")

    published_target = upload_dir / upload_name

    # Phase 1: Journal -> publishing, then atomically publish raster into UPLOAD_DIR.
    journal["state"] = "publishing"
    journal["scene_name"] = scene_name
    journal["folder_id"] = folder_id
    await anyio.to_thread.run_sync(_atomic_write_json, entry_dir / "journal.json", journal)

    commit_entered = False
    try:
        if hooks and hooks.before_file_publish:
            hooks.before_file_publish(journal)
        await anyio.to_thread.run_sync(
            publish_file_from_staging,
            staging_raster,
            upload_dir,
            upload_name,
            journal["raster_sha256"],
        )
        if hooks and hooks.after_file_publish:
            hooks.after_file_publish(journal)

        # Phase 2: Atomic DB commit for Scene + Walls + Lights.
        plan_data = journal["plan"]
        lighting_json = (
            json.dumps({"ambient": plan_data["lighting_ambient"]})
            if plan_data["lighting_ambient"] is not None
            else None
        )
        scene = Scene(
            id=scene_id,
            campaign_id=campaign.id,
            name=scene_name,
            folder_id=folder_id,
            width=plan_data["width"],
            height=plan_data["height"],
            grid_size=plan_data["grid_size"],
            grid_type="square",
            background_url=f"/uploads/{upload_name}",
            lighting_json=lighting_json,
        )
        db.add(scene)
        await db.flush()

        for w in plan_data["walls"]:
            db.add(
                Wall(
                    scene_id=scene.id,
                    x1=w["x1"],
                    y1=w["y1"],
                    x2=w["x2"],
                    y2=w["y2"],
                    kind=w["kind"],
                    door_state=w["door_state"],
                    blocks_movement=w["blocks_movement"],
                    blocks_sight=w["blocks_sight"],
                    owner_id=actor.id,
                )
            )
        for light in plan_data["lights"]:
            db.add(
                LightSourceRecord(
                    scene_id=scene.id,
                    anchor_kind="scene",
                    token_id=None,
                    x=light["x"],
                    y=light["y"],
                    bright_radius=light["bright_radius"],
                    dim_radius=light["dim_radius"],
                    enabled=light["enabled"],
                    visibility=light["visibility"],
                )
            )

        if hooks and hooks.before_db_commit:
            hooks.before_db_commit(journal)
        commit_entered = True
        await _commit_db(db)
    except BaseException as exc:
        await db.rollback()
        if cleanup_on_error:
            # On CancelledError inside lifecycle_commit, SQLite might have already committed;
            # leave state="publishing" so startup recovery or replay reconciles against SQLite.
            uncertain_commit = isinstance(exc, asyncio.CancelledError) and commit_entered
            if not uncertain_commit:
                await _unlink_if_unreferenced(db, upload_dir=upload_dir, upload_name=upload_name)
                if not await anyio.to_thread.run_sync(published_target.exists):
                    journal["state"] = "staged"
                    try:
                        await anyio.to_thread.run_sync(
                            _atomic_write_json, entry_dir / "journal.json", journal
                        )
                    except OSError:
                        pass
        if isinstance(exc, (HTTPException, asyncio.CancelledError)) or not cleanup_on_error:
            raise
        log.exception("UVTT confirm failed during publication")
        raise HTTPException(500, "не удалось завершить публикацию импортированной сцены") from None

    # Phase 3: Finalize journal for idempotent replay & remove heavy staged files.
    if hooks and hooks.after_db_commit:
        hooks.after_db_commit(journal)

    journal["state"] = "committed"
    journal["campaign_published"] = False
    journal["expires_at"] = (_now_utc() + timedelta(seconds=COMMITTED_REPLAY_TTL_SECONDS)).isoformat()
    await anyio.to_thread.run_sync(_atomic_write_json, entry_dir / "journal.json", journal)
    await anyio.to_thread.run_sync(_cleanup_heavy_staged_files_sync, entry_dir, ext)

    return {
        "scene_id": scene.id,
        "name": scene.name,
        "folder_id": scene.folder_id,
        "background_url": scene.background_url,
        "width": scene.width,
        "height": scene.height,
        "grid_size": scene.grid_size,
        "walls_count": len(plan_data["walls"]),
        "lights_count": len(plan_data["lights"]),
        "idempotent_replay": False,
        "needs_campaign_publish": True,
    }


def _scan_staging_journals_sync(root: Path) -> tuple[list[tuple[Path, dict[str, Any]]], int]:
    items: list[tuple[Path, dict[str, Any]]] = []
    invalid = 0
    if not root.exists() or root.is_symlink():
        return items, invalid
    for entry_dir in list(root.iterdir()):
        if not entry_dir.is_dir() or entry_dir.is_symlink():
            continue
        jpath = entry_dir / "journal.json"
        try:
            journal = _read_json(jpath)
            _ = (
                journal["state"],
                journal["scene_id"],
                journal["upload_name"],
                journal["ext"],
                journal["raster_sha256"],
                datetime.fromisoformat(journal["expires_at"]),
            )
        except Exception:
            shutil.rmtree(entry_dir, ignore_errors=True)
            invalid += 1
            continue
        items.append((entry_dir, journal))
    return items, invalid


def _cleanup_stale_upload_temps_sync(upload_dir: Path) -> int:
    removed = 0
    if not upload_dir.is_dir() or upload_dir.is_symlink():
        return removed
    for item in list(upload_dir.iterdir()):
        if item.name.startswith(UPLOAD_TEMP) and not item.is_symlink() and item.is_file():
            try:
                item.unlink(missing_ok=True)
                removed += 1
            except OSError:
                pass
    return removed


async def recover_uvtt_staging(
    db: AsyncSession, upload_dir: Path, *, startup: bool = False
) -> dict[str, int]:
    """Reconcile interrupted UVTT publications and prune expired staging directories."""
    root = staging_root(upload_dir)
    entries, invalid_cleaned = await anyio.to_thread.run_sync(_scan_staging_journals_sync, root)
    summary = {
        "committed_recovered": 0,
        "recovery_failed": 0,
        "orphaned_uploads_removed": 0,
        "stale_cleaned": 0,
        "invalid_cleaned": invalid_cleaned,
    }

    now = _now_utc()
    failed_entries: list[tuple[datetime, Path]] = []
    for entry_dir, journal in entries:
        state = journal["state"]
        scene_id = journal["scene_id"]
        upload_name = journal["upload_name"]
        ext = journal["ext"]
        expires_at = datetime.fromisoformat(journal["expires_at"])
        jpath = entry_dir / "journal.json"

        if state == "publishing":
            scene = await db.get(Scene, scene_id)
            if scene is not None:
                error_code = await _reconcile_published_raster(entry_dir, journal, upload_dir)
                if error_code is not None:
                    await anyio.to_thread.run_sync(_mark_recovery_failed_sync, entry_dir, journal, error_code)
                    log.error(
                        "UVTT startup recovery failed integrity check for preview=%s scene=%s: %s",
                        journal.get("preview_id"),
                        scene_id,
                        error_code,
                    )
                    failed_entries.append((_journal_timestamp(journal, "failed_at", "created_at"), entry_dir))
                    continue
                journal["state"] = "committed"
                journal.setdefault("campaign_published", False)
                journal["expires_at"] = (now + timedelta(seconds=COMMITTED_REPLAY_TTL_SECONDS)).isoformat()
                await anyio.to_thread.run_sync(_atomic_write_json, jpath, journal)
                await anyio.to_thread.run_sync(_cleanup_heavy_staged_files_sync, entry_dir, ext)
                summary["committed_recovered"] += 1
            else:
                removed = await _unlink_if_unreferenced(db, upload_dir=upload_dir, upload_name=upload_name)
                if removed:
                    summary["orphaned_uploads_removed"] += 1
                await anyio.to_thread.run_sync(_remove_dir_and_prune_root, entry_dir, root)
        elif state == "recovery_failed":
            if expires_at <= now:
                await anyio.to_thread.run_sync(_remove_dir_and_prune_root, entry_dir, root)
                summary["stale_cleaned"] += 1
            else:
                failed_entries.append((_journal_timestamp(journal, "failed_at", "created_at"), entry_dir))
        elif state in ("staged", "rolled_back"):
            if startup or expires_at <= now:
                await anyio.to_thread.run_sync(_remove_dir_and_prune_root, entry_dir, root)
                summary["stale_cleaned"] += 1
        elif state == "committed":
            if expires_at <= now:
                await anyio.to_thread.run_sync(_remove_dir_and_prune_root, entry_dir, root)
                summary["stale_cleaned"] += 1
        else:
            await anyio.to_thread.run_sync(_remove_dir_and_prune_root, entry_dir, root)
            summary["invalid_cleaned"] += 1

    if len(failed_entries) > MAX_RECOVERY_FAILED_ENTRIES:
        failed_entries.sort(key=lambda pair: pair[0])
        evict_count = len(failed_entries) - MAX_RECOVERY_FAILED_ENTRIES
        for _, entry_dir in failed_entries[:evict_count]:
            await anyio.to_thread.run_sync(_remove_dir_and_prune_root, entry_dir, root)
            summary["stale_cleaned"] += 1
        failed_entries = failed_entries[evict_count:]
    summary["recovery_failed"] = len(failed_entries)

    if startup:
        await anyio.to_thread.run_sync(_cleanup_stale_upload_temps_sync, upload_dir)

    await anyio.to_thread.run_sync(
        lambda: root.rmdir() if root.exists() and not any(root.iterdir()) else None
    )
    return summary
