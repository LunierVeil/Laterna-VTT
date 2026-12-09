"""Prepare a fenced Alpha upgrade candidate. PB-08C owns cutover and recovery."""

from collections.abc import Mapping
import hashlib
from itertools import zip_longest
import json
import os
from pathlib import Path
import shutil
from time import monotonic

from sqlalchemy import create_engine
from sqlalchemy.engine import URL
from sqlalchemy.pool import NullPool

from .data_home import StoragePaths, resolve_storage
from .instance_backup import MAX_MANIFEST, _deadline_check, _measure, _regular_file, _upload_paths, verify_backup
from .instance_restore import _restore_backup, lock_restore_destination
from .pre_upgrade import (
    FENCE, SOURCE_REVISION, UpgradeBlocked, UpgradeSnapshot, _directory_id, _mount_id,
    _require_known_schema, _require_owned_directory, _sync_directory, _sync_file, _write_exclusive, run_pre_upgrade,
)
from .schema_catalog import (
    CURRENT_REVISION, HISTORICAL_REVISIONS, INITIAL_REVISION, SchemaState, inspect_schema, schema_revision,
)
from .schema_migrations import stamp_alpha_staging, upgrade_beta_staging
from .storage_lock import own_storage
from .storage_preflight import UPGRADE_STAGING_PREFIX, _entry, open_quiescent_sqlite

_RESERVE = 2 * 1024**3


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def _validate_equivalence(snapshot: Path, staging: Path, schema: dict[str, set[str]],
                          manifest: dict, deadline: float, *, source_revision: str = SOURCE_REVISION,
                          target_revision: str | None = None,
                          active_campaign_id: str | None = None) -> None:
    with (open_quiescent_sqlite(snapshot / "lanterna.db") as source,
          open_quiescent_sqlite(staging / "lanterna.db") as target):
        for database in (source, target):
            database.set_progress_handler(lambda: monotonic() >= deadline, 1000)
        beta = source_revision in HISTORICAL_REVISIONS
        expected_revision = target_revision or (CURRENT_REVISION if beta else INITIAL_REVISION)
        expected_source_state = SchemaState.LEGACY_REVISION if beta else SchemaState.ALPHA
        expected_target_state = SchemaState.CURRENT if expected_revision == CURRENT_REVISION else SchemaState.LEGACY_REVISION
        if (inspect_schema(source) is not expected_source_state
                or inspect_schema(target) is not expected_target_state):
            raise UpgradeBlocked("Каталог или ревизия копии не прошли верификацию.")
        if schema_revision(target) != expected_revision:
            raise UpgradeBlocked("Целевая ревизия не соответствует переходу.")
        if beta:
            if schema_revision(source) != source_revision:
                raise UpgradeBlocked("Исходная ревизия не соответствует переходу.")
            if expected_revision == CURRENT_REVISION:
                if target.execute("SELECT 1 FROM tokens WHERE state_json IS NOT NULL LIMIT 1").fetchone() is not None:
                    raise UpgradeBlocked("Поле состояния токенов должно оставаться пустым при миграции.")
            if source_revision == INITIAL_REVISION:
                if target.execute("SELECT id,active_campaign_id,generation FROM instance_state").fetchall() != [(1, active_campaign_id, 0)]:
                    raise UpgradeBlocked("Не подтверждён явный выбор активной кампании.")
                if target.execute("SELECT 1 FROM owner_sessions LIMIT 1").fetchone() is not None:
                    raise UpgradeBlocked("Новая owner-сессия не должна появиться при миграции.")
        for table in sorted(schema):
            if beta and table == "alembic_version":
                continue
            # The frozen Alpha catalog supplies table names and primary keys.
            keys = source.execute(
                "SELECT name FROM pragma_table_info(?) WHERE pk > 0 ORDER BY pk", (table,),
            ).fetchall()
            if not keys:
                raise UpgradeBlocked("Не удалось определить порядок строк Alpha.")
            order = ", ".join(_quote(name) for name, in keys)
            columns = ", ".join(_quote(column) for column in sorted(schema[table])) if beta else "*"
            query = f"SELECT {columns} FROM main.{_quote(table)} ORDER BY {order}"
            for before, after in zip_longest(source.execute(query), target.execute(query)):
                _deadline_check(deadline)
                if before != after or any(type(a) is not type(b) for a, b in zip(before, after)):
                    raise UpgradeBlocked(f"Содержимое таблицы {table} изменилось при stamp.")

    expected_uploads = {staging / name for name in manifest["files"] if name.startswith("uploads/")}
    if set(_upload_paths(staging / "uploads", deadline)) != expected_uploads:
        raise UpgradeBlocked("Состав uploads изменился при stamp.")
    for name, expected in manifest["files"].items():
        path = staging / name
        if name != "lanterna.db" and _measure(path, deadline, limit=expected["size"]) != expected:
            raise UpgradeBlocked("Медиа или ключ изменились при stamp.")
        _sync_file(path)


def prepare_alpha_upgrade(paths: StoragePaths, destination: Path, *, server_dir: Path,
                          cwd: Path, env: Mapping[str, str]) -> UpgradeSnapshot:
    return _prepare_copy(paths, destination, server_dir=server_dir, cwd=cwd, env=env)


def prepare_beta_upgrade(paths: StoragePaths, destination: Path, *, server_dir: Path,
                         cwd: Path, env: Mapping[str, str],
                         source_revision: str = INITIAL_REVISION,
                         active_campaign_id: str | None = None,
                         expected_fence: dict | None = None) -> UpgradeSnapshot:
    return _prepare_copy(paths, destination, server_dir=server_dir, cwd=cwd, env=env,
                         source_revision=source_revision, active_campaign_id=active_campaign_id,
                         expected_fence=expected_fence)


def _prepare_copy(paths: StoragePaths, destination: Path, *, server_dir: Path,
                  cwd: Path, env: Mapping[str, str], source_revision: str = SOURCE_REVISION,
                  active_campaign_id: str | None = None, expected_fence: dict | None = None) -> UpgradeSnapshot:
    """Publish a verified copy that remains blocked from normal startup."""
    if paths.data_home is None:
        raise UpgradeBlocked("Для переноса Alpha требуется единый исходный DataHome.")
    home = Path(paths.data_home)
    if (not home.is_absolute() or not destination.is_absolute()
            or destination != destination.resolve(strict=False)
            or home != home.resolve(strict=True)
            or not _entry(destination.parent, directory=True)):
        raise UpgradeBlocked("Используйте канонические пути и существующий родительский каталог цели.")
    if (home == destination or home in destination.parents or destination in home.parents
            or any(part.startswith(UPGRADE_STAGING_PREFIX) for part in (*home.parts, *destination.parts))):
        raise UpgradeBlocked("Цель и исходный DataHome должны быть независимыми.")
    parent = destination.parent
    mount = _mount_id(parent)
    _require_owned_directory(parent)
    if os.path.lexists(destination):
        raise UpgradeBlocked("Целевой DataHome уже существует.")
    if shutil.disk_usage(parent).free < _RESERVE + MAX_MANIFEST:
        raise UpgradeBlocked("Недостаточно свободного места на целевом томе.")
    parent_id = _directory_id(parent)

    def check_parent():
        if _mount_id(parent) != mount or _directory_id(parent) != parent_id:
            raise UpgradeBlocked("Родительский каталог или mount цели изменился.")

    def sync_publication():
        check_parent()
        _sync_directory(parent, parent_id)

    def copy_and_stamp(attempt: UpgradeSnapshot):
        check_parent()
        beta = source_revision in HISTORICAL_REVISIONS
        schema = (_require_known_schema(attempt.snapshot / "lanterna.db", source_revision=source_revision)
                  if beta else _require_known_schema(attempt.snapshot / "lanterna.db"))
        deadline = monotonic() + 120
        manifest = verify_backup(attempt.snapshot, schema, deadline=deadline)
        with _regular_file(attempt.snapshot / "manifest.json") as stream:
            encoded = stream.read(MAX_MANIFEST + 1)
        if (len(encoded) > MAX_MANIFEST or hashlib.sha256(encoded).hexdigest() != attempt.manifest_sha256
                or json.loads(encoded) != manifest):
            raise UpgradeBlocked("Manifest снимка изменился после выдачи receipt.")
        payload = sum(file["size"] for file in manifest["files"].values())
        if shutil.disk_usage(parent).free < 2 * payload + _RESERVE + MAX_MANIFEST:
            raise UpgradeBlocked("Недостаточно свободного места для проверенной целевой копии.")

        def prepare(staging: Path, verified: dict, deadline: float):
            check_parent()
            if verified != manifest or _mount_id(staging) != mount:
                raise UpgradeBlocked("Manifest или mount целевой копии изменился.")
            staged_paths = resolve_storage({"LANTERNA_DATA_HOME": str(staging)}, server_dir=server_dir, cwd=cwd)
            with own_storage(staged_paths):
                database = staging / "lanterna.db"
                staged_schema = (_require_known_schema(database, source_revision=source_revision)
                                 if beta else _require_known_schema(database))
                if staged_schema != schema:
                    raise UpgradeBlocked("Целевая копия не соответствует Alpha.")
                staged_id = _directory_id(staging)
                uploads_id = _directory_id(staging / "uploads")
                fence = {
                    "format": "laterna-prepared-upgrade-target-v1",
                    "attempt_id": attempt.attempt_id,
                    "source_revision": attempt.source_revision,
                    "target_revision": attempt.target_revision,
                    "manifest_sha256": attempt.manifest_sha256,
                }
                _write_exclusive(staging / FENCE, json.dumps(fence, sort_keys=True).encode())
                url = URL.create("sqlite", database=database.as_uri(), query={"uri": "true", "mode": "rw"})
                engine = create_engine(url, poolclass=NullPool)
                with engine.connect() as connection:
                    if beta:
                        upgrade_beta_staging(connection, active_campaign_id=active_campaign_id)
                    else:
                        stamp_alpha_staging(connection)
                if beta:
                    _validate_equivalence(attempt.snapshot, staging, schema, manifest, deadline,
                                          source_revision=source_revision, active_campaign_id=active_campaign_id)
                else:
                    _validate_equivalence(attempt.snapshot, staging, schema, manifest, deadline)
                _sync_directory(staging / "uploads", uploads_id)
                _sync_directory(staging, staged_id)
            check_parent()

        _restore_backup(attempt.snapshot, destination, schema, manifest, parent_identity=restore_parent,
                        deadline=deadline, env={}, prepare_upgrade=prepare, sync_publication=sync_publication)

    with lock_restore_destination(destination) as restore_parent:
        check_parent()
        return run_pre_upgrade(paths, server_dir=server_dir, cwd=cwd, env=env,
                               target_revision=CURRENT_REVISION if source_revision in HISTORICAL_REVISIONS else INITIAL_REVISION,
                               source_revision=source_revision, expected_fence=expected_fence, apply=copy_and_stamp)
