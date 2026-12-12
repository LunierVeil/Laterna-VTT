"""TEMPORARY PB13-CI01 observer; remove after single diagnostic experiment."""
import asyncio
import json
from time import monotonic_ns
LIMIT = 6000
_count = 0
_owner = None

def trace(event, **fields):
    global _count
    if _count >= LIMIT:
        return
    _count += 1
    from .hub import hub
    task = asyncio.current_task()
    record = dict(tag="PB13-CI01", n=_count, t_ns=monotonic_ns(), event=event,
                  task=id(task), owner=_owner, pending=[id(e) for e in hub.pending_starts()][:32])
    record.update(fields)
    print(json.dumps(record, separators=(",", ":")), flush=True)
    if _count == LIMIT:
        print('{"tag":"PB13-CI01","event":"trace_limit"}', flush=True)

def owner(value):
    global _owner
    _owner = value
