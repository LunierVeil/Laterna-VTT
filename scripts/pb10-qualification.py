"""PB-10 extension of the PB-08 synthetic VM harness (no real DataHomes).

Uses the same fixture, receipts, power checkpoints and restart controller.
The VM controller must perform reboot or hypervisor power-off externally.
"""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
from runpy import run_path
import shutil
import sqlite3
import subprocess
from tempfile import mkdtemp

base = run_path(str(Path(__file__).with_name("pb08c-qualification.py")))
REVISION = "0002_campaign_context"


def paths(root):
    server, alpha, target, env, evidence = base["paths"](root)
    return server, root / "Baseline0001", target, env, evidence


def provision(root, candidate, mode, historical):
    server, alpha, target, env = base["provision"](root, candidate, mode, historical)
    baseline = root / "Baseline0001"
    base["prepare"](server, alpha, baseline, env)
    base["activate"](server, env)
    evidence = json.loads((root / "fixture.json").read_text())
    evidence["baseline"] = base["inventory"](baseline)
    (root / "fixture.json").write_text(json.dumps(evidence), encoding="utf-8")
    base["sync_fixture"](root, server)
    return paths(root)


def prepare(server, source, target, env):
    return base["cli"](server, env, "prepare-beta", "--source", str(source), "--destination", str(target))


def verify(server, target, env, *, expect_record=False):
    assert Path(base["cli"](server, env, "select").stdout.strip()) == target
    base["execute"](server, {**env, "LANTERNA_DATA_HOME": str(target)}, base["BOOT"])
    with closing(sqlite3.connect(target / "lanterna.db")) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("SELECT version_num FROM alembic_version").fetchall() == [(REVISION,)]
        cid, generation = db.execute("SELECT active_campaign_id,generation FROM instance_state WHERE id=1").fetchone()
        assert db.execute("SELECT count(*) FROM campaigns WHERE id=?", (cid,)).fetchone() == (1,)
        if expect_record:
            assert db.execute("SELECT name FROM campaigns").fetchone() == ("PB08C confirmed",)
            assert generation == 1
            assert db.execute("SELECT token_hash,generation FROM sessions WHERE user_id='pb10-qualified'").fetchall() == [("a" * 64, 1)]
            assert db.execute("SELECT token_hash FROM owner_sessions").fetchall() == [("b" * 64,)]


def confirmed_write(server, target, env, *, pause=False):
    code = """
import asyncio
from sqlalchemy import text
from app.db import SessionLocal
from app.main import app,lifespan
from app.campaign_lifecycle import operation,commit
async def run():
    async with lifespan(app):
        async with operation():
            async with SessionLocal() as db:
                assert (await db.execute(text('PRAGMA synchronous'))).scalar_one() == 3
                await db.execute(text("UPDATE campaigns SET name='PB08C confirmed'"))
                await db.execute(text("INSERT OR IGNORE INTO users SELECT 'pb10-qualified',id,'Qualified','synthetic-hash',1,CURRENT_TIMESTAMP FROM campaigns"))
                await db.execute(text("INSERT OR REPLACE INTO sessions VALUES (:hash,'pb10-qualified',CURRENT_TIMESTAMP,1)"), {'hash':'a'*64})
                await db.execute(text("INSERT OR REPLACE INTO owner_sessions VALUES (:hash,CURRENT_TIMESTAMP,'2099-01-01','synthetic-nonce')"), {'hash':'b'*64})
                await db.execute(text('UPDATE instance_state SET generation=1'))
                await commit(db)
                if len(sys.argv)>1:
                    print('PB08C_VM_CHECKPOINT confirmed-write',flush=True)
                    await asyncio.Event().wait()
asyncio.run(run())
"""
    active = {**env, "LANTERNA_DATA_HOME": str(target)}
    if pause:
        subprocess.run(base["python_command"](server, code, "pause"), cwd=server, env=active, check=True)
        raise RuntimeError("Confirmed commit checkpoint exited without interruption")
    base["execute"](server, active, code)


RESTORE = """
from pathlib import Path
from app.instance_backup import create_backup
from app.instance_restore import restore_backup
from app.offline_cutover import paths_for
from app.schema_catalog import supported_columns
from app.storage_lock import own_storage
from app.storage_preflight import open_quiescent_sqlite
source,backup,target=map(Path,sys.argv[1:])
with open_quiescent_sqlite(source/'lanterna.db') as db:
    schema=supported_columns(db)
paths=paths_for(source,Path(__file__).parent if '__file__' in globals() else Path.cwd())
with own_storage(paths):
    create_backup(paths,backup,schema,external_key=False)
restore_backup(backup,target,schema)
"""


def explicit_restore(root, server, target, env, *, pause=False):
    code = RESTORE
    if pause:
        code += "\nimport time\nprint('PB08C_VM_CHECKPOINT after-restore',flush=True)\nwhile True:time.sleep(1)\n"
        subprocess.run(base["python_command"](server, code, str(target), str(root / "PublicBackup"), str(root / "PublicRestore")), cwd=server, env=env, check=True)
        raise RuntimeError("Restore checkpoint exited without interruption")
    base["execute"](server, env, code, str(target), str(root / "PublicBackup"), str(root / "PublicRestore"))


def verify_restore(root, evidence):
    restored = root / "PublicRestore"
    base["verify_contents"](restored, evidence)
    with closing(sqlite3.connect(restored / "lanterna.db")) as db:
        assert db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert db.execute("PRAGMA foreign_key_check").fetchall() == []
        assert db.execute("SELECT generation FROM instance_state").fetchone() == (1,)
        assert db.execute("SELECT token_hash,generation FROM sessions").fetchall() == [("a" * 64, None)]
        assert db.execute("SELECT token_hash,expires_at FROM owner_sessions").fetchall() == [("b" * 64, "1970-01-01 00:00:00")]
    with closing(sqlite3.connect(root / "PublicBackup" / "lanterna.db")) as db:
        assert db.execute("SELECT generation FROM sessions").fetchall() == [(1,)]


# Existing recovery/rebind scenarios keep all their checks, with the exact
# expected child revision rather than weakening the known-catalog assertion.
base["check_replay"].__globals__["verify_beta"] = verify
base["check_rebind"].__globals__["verify_beta"] = verify
base["check_replay"].__globals__["confirmed_write"] = confirmed_write


PAUSE = base["PAUSE"].replace("elif point == 'staging':", "elif point == 'unused-alpha-staging':")
PAUSE = PAUSE.replace("from app.migration_cli import main", """
if point == 'staging':
    from app import schema_migrations
    original_revision = schema_migrations._write_revision
    def revision(*args, **kwargs):
        result = original_revision(*args, **kwargs)
        pause()
        return result
    schema_migrations._write_revision = revision
if point in ('before-source-fence', 'after-source-fence'):
    original_record = offline_cutover._write
    def record(path, value, **kwargs):
        if path.name == pre_upgrade.FENCE and point == 'before-source-fence':
            pause()
        result = original_record(path, value, **kwargs)
        if path.name == pre_upgrade.FENCE and point == 'after-source-fence':
            pause()
        return result
    offline_cutover._write = record
from app.migration_cli import main""")


def pause(root, point):
    server, source, target, env, _ = paths(root)
    sqlite_mode = {"sqlite-rollback": "DELETE", "sqlite-wal": "WAL"}.get(point)
    if sqlite_mode or point in {"activation", "after-activation", "recovery", "confirmed-write", "after-restore"}:
        prepare(server, source, target, env)
    if sqlite_mode or point in {"recovery", "confirmed-write", "after-restore"}:
        base["activate"](server, env)
    if point == "confirmed-write":
        # Existing checkpoint is directly after SessionLocal.commit(), while
        # the backend lifespan is live; no delay or guest shutdown is inserted.
        confirmed_write(server, target, env, pause=True)
        return
    if point == "after-restore":
        confirmed_write(server, target, env)
        explicit_restore(root, server, target, env, pause=True)
        return
    if sqlite_mode or point == "recovery":
        confirmed_write(server, target, env)
    if sqlite_mode:
        command = base["python_command"](server, base["INTERRUPTED_TRANSACTION"], str(target / "lanterna.db"), sqlite_mode, point)
    else:
        arguments = ["activate"] if point in {"activation", "after-activation"} else ["recover"] if point == "recovery" else ["prepare-beta", "--source", str(source), "--destination", str(target)]
        command = base["python_command"](server, PAUSE, point, *arguments)
    subprocess.run(command, cwd=server, env=env, check=True)
    raise RuntimeError("Checkpoint exited without VM interruption")


def verify_restart(root, point):
    server, source, target, env, evidence = paths(root)
    alpha = root / "Alpha" / "server"
    assert base["inventory"](alpha) == evidence["original"]
    assert base["inventory"](source) == evidence["baseline"]
    if point in {"sqlite-rollback", "sqlite-wal", "recovery"}:
        base["cli"](server, env, "recover")
    if point in {"after-activation", "confirmed-write", "sqlite-rollback", "sqlite-wal", "recovery", "after-restore"}:
        verify(server, target, env, expect_record=point != "after-activation")
        base["verify_contents"](target, evidence)
        if point == "after-restore":
            verify_restore(root, evidence)
    else:
        base["execute"](server, {**env, "LANTERNA_DATA_HOME": str(target)}, base["BOOT"], success=False)
        # A complete prepared copy can resume activation explicitly. An
        # interrupted copy remains HOLD; it is never repaired by startup.
        if point == "activation":
            base["activate"](server, env)
            verify(server, target, env)
    for old in (alpha, source):
        base["execute"](server, {**env, "LANTERNA_DATA_HOME": str(old)}, base["BOOT"], success=False)
    base["check_empty_start_held"](root, server, env)
    print(f"PASS: post-restart invariants for {point}", flush=True)


def trial(root, candidate, mode, historical):
    server, source, target, env, evidence = provision(root, candidate, mode, historical)
    prepare(server, source, target, env)
    base["activate"](server, env)
    verify(server, target, env)
    confirmed_write(server, target, env)
    explicit_restore(root, server, target, env)
    verify_restore(root, evidence)
    for journal in ("DELETE", "WAL"):
        base["check_replay"](server, target, env, journal)
        base["verify_contents"](target, evidence)
    restored = base["check_rebind"](root, server, target, env)
    base["verify_contents"](restored, evidence)
    assert base["inventory"](source) == evidence["baseline"]
    assert base["inventory"](root / "Alpha" / "server") == evidence["original"]
    print(f"PASS: {mode} PB10 catalog, startup, SQLite recovery, exact rebind, UUID/media/key and retained sources", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--zip", type=Path)
    parser.add_argument("--historical-archive", type=Path)
    parser.add_argument("--require-standard-user", action="store_true")
    parser.add_argument("--scratch", type=Path, required=True)
    parser.add_argument("--mode", choices=("Profile", "Portable"), default="Profile")
    parser.add_argument("--pause", choices=("before-source-fence", "after-source-fence", "staging", "before-target-publish", "after-target-publish", "activation", "after-activation", "confirmed-write", "sqlite-rollback", "sqlite-wal", "recovery", "after-restore"))
    parser.add_argument("--resume", type=Path)
    args = parser.parse_args()
    if args.require_standard_user:
        import ctypes
        if os.name != "nt" or ctypes.windll.shell32.IsUserAnAdmin():
            parser.error("Windows qualification requires a standard user")
        print("PB08C_WINDOWS_STANDARD_USER", flush=True)
    if args.resume:
        if not args.pause or args.resume.parent.resolve() != args.scratch.resolve() or not args.resume.name.startswith("pb08c-"):
            parser.error("Invalid synthetic resume fixture")
        verify_restart(args.resume, args.pause)
        return
    root = Path(mkdtemp(prefix="pb08c-", dir=args.scratch))
    print(f"PB08C_VM_FIXTURE {root}", flush=True)
    if args.pause:
        provision(root, args.zip, args.mode, args.historical_archive)
        pause(root, args.pause)
    else:
        try:
            trial(root, args.zip, args.mode, args.historical_archive)
        finally:
            shutil.rmtree(root)


if __name__ == "__main__":
    main()
