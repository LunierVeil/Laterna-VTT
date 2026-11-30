"""Standalone SQLite power-loss probe, independent of Laterna application code."""
import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import threading

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--scratch", type=Path, required=True)
parser.add_argument("--mode")
parser.add_argument("--pause")
parser.add_argument("--resume", type=Path)
parser.add_argument("--require-standard-user", action="store_true")
parser.add_argument("--config", type=Path, default=Path(r"P:\PB08C\sqlite-mode.txt"))
parser.add_argument("--zip")
parser.add_argument("--historical-archive")
args = parser.parse_args()
if args.require_standard_user:
    import ctypes
    assert os.name == "nt" and not ctypes.windll.shell32.IsUserAnAdmin()
    print("PB08C_WINDOWS_STANDARD_USER", flush=True)
if args.resume:
    root = args.resume
    with closing(sqlite3.connect(root / "probe.db")) as connection:
        assert connection.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        actual = connection.execute("SELECT value FROM probe").fetchone()[0]
        print(json.dumps({"actual": actual, "expected": "confirmed", "sqlite": sqlite3.sqlite_version}), flush=True)
        assert actual == "confirmed", "Successful commit lost after hypervisor power-off"
    print("PASS: post-restart invariants for confirmed-write", flush=True)
else:
    journal, synchronous = args.config.read_text().strip().split()
    root = Path(tempfile.mkdtemp(prefix="pb08c-", dir=args.scratch))
    connection = sqlite3.connect(root / "probe.db")
    connection.execute("CREATE TABLE probe(value TEXT NOT NULL)")
    connection.execute("INSERT INTO probe VALUES ('baseline')")
    connection.commit()
    connection.close()
    with (root / "probe.db").open("r+b") as database:
        os.fsync(database.fileno())
    connection = sqlite3.connect(root / "probe.db")
    assert connection.execute(f"PRAGMA journal_mode={journal}").fetchone()[0] == journal.lower()
    connection.execute(f"PRAGMA synchronous={synchronous}")
    connection.execute("UPDATE probe SET value='confirmed'")
    connection.commit()
    print(json.dumps({"python": sys.version, "sqlite": sqlite3.sqlite_version,
                      "journal": connection.execute("PRAGMA journal_mode").fetchone()[0],
                      "synchronous": connection.execute("PRAGMA synchronous").fetchone()[0]}), flush=True)
    print(f"PB08C_VM_FIXTURE {root}", flush=True)
    print("PB08C_VM_CHECKPOINT confirmed-write", flush=True)
    threading.Event().wait()
