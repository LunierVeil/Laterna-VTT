"""Publish a verified backup as a new, isolated DataHome."""

from collections.abc import Callable, Mapping
from contextlib import contextmanager, closing
import json
import os
from pathlib import Path
import shutil
import hashlib
import sqlite3
from tempfile import mkdtemp
from time import monotonic

from .data_home import resolve_storage
from .instance_backup import BackupError, _deadline_check, _measure, _publish, verify_backup
from .storage_lock import own_storage
from .storage_preflight import UPGRADE_STAGING_PREFIX, StorageError, _entry, check_storage
from .schema_catalog import supported_columns


def _same_directory(path: Path, original: os.stat_result) -> bool:
    return _entry(path, directory=True) and os.path.samestat(path.lstat(), original)


def restore_backup(backup_path: Path, destination_data_home: Path, schema: dict[str, set[str]], *,
                   external_gm_key: str | None = None) -> dict:
    """Restore into a nonexistent directory under an existing trusted parent."""
    if not backup_path.is_absolute() or not destination_data_home.is_absolute():
        raise BackupError("Для восстановления нужны абсолютные пути.")
    deadline = monotonic() + 120
    manifest = verify_backup(backup_path, schema, deadline=deadline)
    env = {}
    if manifest["key_mode"] == "external":
        if not external_gm_key or not external_gm_key.strip() or "\0" in external_gm_key:
            raise BackupError("Для восстановления и запуска нужен исходный LANTERNA_GM_KEY.")
        env["LANTERNA_GM_KEY"] = external_gm_key

    try:
        canonical_target = destination_data_home.resolve(strict=False)
        canonical_backup = backup_path.resolve(strict=True)
        if canonical_target == canonical_backup or canonical_backup in canonical_target.parents:
            raise BackupError("Целевой DataHome находится внутри резервной копии.")
        with lock_restore_destination(destination_data_home) as parent_identity:
            return _restore_backup(backup_path, destination_data_home, schema, manifest,
                                   parent_identity=parent_identity, deadline=deadline, env=env, revoke_sessions=True)
    except (OSError, StorageError, ValueError) as exc:
        raise BackupError(f"Не удалось восстановить DataHome: {exc}") from exc


@contextmanager
def lock_restore_destination(destination: Path):
    """Reserve a new DataHome through publication and retain its parent identity."""
    parent = destination.parent
    if not _entry(parent, directory=True):
        raise BackupError("Родительский каталог DataHome отсутствует.")
    parent_identity = parent.lstat()
    paths = resolve_storage({"LANTERNA_DATA_HOME": str(destination)}, server_dir=parent, cwd=parent)
    with own_storage(paths):
        _check_destination(destination, parent_identity)
        yield parent_identity


def _check_destination(destination: Path, parent_identity: os.stat_result) -> None:
    if not _same_directory(destination.parent, parent_identity):
        raise BackupError("Родительский каталог DataHome был заменён.")
    if os.path.lexists(destination):
        raise BackupError("Целевой DataHome уже существует.")


def _restore_backup(
    backup_path: Path, destination_data_home: Path, schema: dict[str, set[str]], manifest: dict, *,
    parent_identity: os.stat_result, deadline: float, env: Mapping[str, str],
    prepare_upgrade: Callable[[Path, dict, float], None] | None = None,
    sync_publication: Callable[[], None] | None = None,
    revoke_sessions: bool = False,
) -> dict:
    """Restore with the destination locks held by the caller."""
    _check_destination(destination_data_home, parent_identity)
    parent = destination_data_home.parent
    try:
        prefix = UPGRADE_STAGING_PREFIX if prepare_upgrade else ".laterna-restore-"
        temporary = Path(mkdtemp(prefix=prefix, dir=parent))
        temporary_identity = temporary.lstat()
        try:
            staging = temporary / "data"
            staging.mkdir(mode=0o700)
            staging_identity = staging.lstat()

            def check_staging():
                if not (_same_directory(parent, parent_identity)
                        and _same_directory(temporary, temporary_identity)
                        and _same_directory(staging, staging_identity)):
                    raise BackupError("Каталог восстановления был заменён.")

            check_staging()
            (staging / "uploads").mkdir(mode=0o700)
            # verify_backup matched these names to the exact on-disk inventory
            # and checked each upload name before we use it as a path.
            for name, expected in manifest["files"].items():
                check_staging()
                measured = _measure(backup_path / name, deadline, target=staging / name,
                                    limit=expected["size"])
                if measured != expected:
                    raise BackupError("Файл резервной копии изменился после проверки.")
            check_staging()
            staged_manifest = staging / "manifest.json"
            with staged_manifest.open("x", encoding="utf-8") as output:
                json.dump(manifest, output, ensure_ascii=False)
            if verify_backup(staging, schema, deadline=deadline) != manifest:
                raise BackupError("Manifest восстановленной копии не совпадает.")
            staged_paths = resolve_storage({"LANTERNA_DATA_HOME": str(staging)}, server_dir=parent, cwd=parent)
            if check_storage(staged_paths, server_dir=parent, cwd=parent, env=env, schema=schema) != "existing":
                raise BackupError("Восстановленная копия не прошла startup preflight.")
            check_staging()
            staged_manifest.unlink()
            if prepare_upgrade is not None:
                prepare_upgrade(staging, manifest, deadline)
            if revoke_sessions:
                _revoke_restored_sessions(staging / "lanterna.db", deadline)
                if check_storage(staged_paths, server_dir=parent, cwd=parent, env=env, schema=schema) != "existing":
                    raise BackupError("Восстановленная копия после отзыва сессий не прошла preflight.")
                # Public restore acknowledges a new, revoked copy. Flush the
                # copied media/key and directory entries before publishing it;
                # a SQLite commit alone cannot persist the surrounding tree.
                from .pre_upgrade import _sync_directory, _directory_id, _sync_file
                publication_parent = _directory_id(parent)
                for name in manifest["files"]:
                    _deadline_check(deadline)
                    _sync_file(staging / name)
                _sync_directory(staging / "uploads", _directory_id(staging / "uploads"))
                _sync_directory(staging, _directory_id(staging))
            _deadline_check(deadline)
            check_staging()
            _publish(staging, destination_data_home)
            if revoke_sessions:
                _sync_directory(parent, publication_parent)
            if sync_publication is not None:
                sync_publication()
        finally:
            # Never clean up a path now pointing at another directory.
            try:
                owned = _same_directory(parent, parent_identity) and _same_directory(temporary, temporary_identity)
            except (OSError, StorageError):
                owned = False
            if owned:
                shutil.rmtree(temporary)
        return manifest
    except (OSError, StorageError, ValueError) as exc:
        raise BackupError(f"Не удалось восстановить DataHome: {exc}") from exc


def _revoke_restored_sessions(database: Path, deadline: float) -> None:
    """Explicit restore policy. Exact PB-08 recovery/cutover copies skip this.

    Keep bearer hashes and all game data. Pre-PB10 sessions have no generation;
    expire them through their existing lifetime before a subsequent upgrade.
    """
    def quote(value):
        return '"' + value.replace('"', '""') + '"'

    try:
        with closing(sqlite3.connect(database.as_uri() + "?mode=rw", uri=True, timeout=0)) as db:
            db.set_progress_handler(lambda: int(monotonic() >= deadline), 1000)
            columns = supported_columns(db)
            current = "generation" in columns["sessions"]
            mutable = {("sessions", "generation" if current else "created_at"), ("owner_sessions", "expires_at")}

            def protected_digest():
                digest = hashlib.sha256()
                for table in sorted(columns):
                    info = db.execute("SELECT name,pk FROM pragma_table_info(?) ORDER BY cid", (table,)).fetchall()
                    selected = [name for name, _ in info if (table, name) not in mutable]
                    primary = [name for name, pk in sorted(info, key=lambda item: item[1]) if pk]
                    if not primary:
                        raise BackupError("Не определён порядок проверки восстановленных данных.")
                    digest.update(table.encode() + b"\0")
                    sql = f"SELECT {','.join(map(quote, selected))} FROM {quote(table)} ORDER BY {','.join(map(quote, primary))}"
                    for row in db.execute(sql):
                        _deadline_check(deadline)
                        digest.update(repr(row).encode() + b"\0")
                return digest.digest()

            mode = "PERSIST" if os.name == "nt" else "DELETE"
            if db.execute(f"PRAGMA journal_mode={mode}").fetchone() != (mode.lower(),):
                raise BackupError("Не подтверждён режим долговечного отзыва сессий.")
            db.execute("PRAGMA synchronous=EXTRA")
            if db.execute("PRAGMA synchronous").fetchone() != (3,):
                raise BackupError("Не подтверждён EXTRA для отзыва сессий.")
            db.execute("BEGIN IMMEDIATE")
            before = protected_digest()
            if current:
                db.execute("UPDATE sessions SET generation=NULL")
            else:
                db.execute("UPDATE sessions SET created_at='1970-01-01 00:00:00'")
            if "owner_sessions" in columns:
                db.execute("UPDATE owner_sessions SET expires_at='1970-01-01 00:00:00'")
            if protected_digest() != before or db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise BackupError("Отзыв сессий изменил защищённые данные восстановления.")
            db.commit()
        from .pre_upgrade import _sync_directory, _directory_id, _sync_file
        _sync_file(database)
        journal = database.with_name(database.name + "-journal")
        if journal.exists():
            _sync_file(journal)
        _sync_directory(database.parent, _directory_id(database.parent))
    except sqlite3.Error as exc:
        raise BackupError("Не удалось безопасно отозвать восстановленные сессии.") from exc
