"""Bounded single-worker fence using the existing campaign lock."""

import asyncio
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from fastapi import HTTPException

from .hub import hub
from .ci01_diagnostic import trace, owner


@dataclass
class Admission:
    task: asyncio.Task
    waited: float = 0
    committing: bool = False
    uncertain: bool = False
    committed: bool = False
    publication: bool = False


_admission: ContextVar[Admission | None] = ContextVar("campaign_admission", default=None)
_hold = False
ADMISSION_SECONDS = 2
SELECT_WAIT_SECONDS = 5
OPERATION_SECONDS = 30
SELECT_SECONDS = 10


def blocked() -> bool:
    """Cleanup may reap owned transports during HOLD, never admit new work."""
    return _hold


def hold_delivery():
    """An owned transport resisted bounded cancellation: fail closed globally."""
    global _hold
    _hold = True


def publishing():
    """A committed gameplay change now owes a complete client publication."""
    value = held()
    if value is not None:
        value.publication = True


def held() -> Admission | None:
    value = _admission.get()
    return value if value is not None and value.task is asyncio.current_task() else None


@asynccontextmanager
async def operation(*, selecting: bool = False, delivering: bool = False):
    global _hold
    if held() is not None:
        raise RuntimeError("Reentrant lifecycle admission")
    if _hold:
        raise HTTPException(503, "campaign context HOLD")
    lock = hub.lock("campaign")
    start = asyncio.get_running_loop().time()
    trace("admission_request", selecting=selecting, delivering=delivering)
    try:
        async with asyncio.timeout(SELECT_WAIT_SECONDS if selecting else ADMISSION_SECONDS):
            while True:
                await lock.acquire()
                owner(id(asyncio.current_task()))
                trace("admission_acquired")
                pending = [] if selecting or delivering else hub.pending_starts()
                if not pending:
                    break
                # Yield the existing lock to a writer before a later mutation
                # supersedes an accepted seq event. No network wait under lock.
                trace("admission_yield_pending")
                owner(None)
                lock.release()
                await asyncio.gather(*(event.wait() for event in pending))
    except TimeoutError:
        trace("admission_timeout", elapsed=asyncio.get_running_loop().time()-start)
        raise HTTPException(409, "busy") from None
    value = Admission(asyncio.current_task(), waited=asyncio.get_running_loop().time() - start)
    token = _admission.set(value)
    try:
        if _hold:
            raise HTTPException(503, "campaign context HOLD")
        async with asyncio.timeout(SELECT_SECONDS if selecting else OPERATION_SECONDS):
            yield value
    except TimeoutError:
        if value.committed and value.publication:
            hub.abort_publication()
        if value.committing or value.uncertain:
            _hold = True
        raise HTTPException(503 if _hold else 409, "campaign context HOLD" if _hold else "busy") from None
    except asyncio.CancelledError:
        if value.committed and value.publication:
            hub.abort_publication()
        raise
    except Exception:
        if value.committed and value.publication:
            hub.abort_publication()
        if value.committing or value.uncertain:
            _hold = True
            raise HTTPException(503, "campaign context HOLD") from None
        raise
    finally:
        if value.committing or value.uncertain:
            _hold = True
        _admission.reset(token)
        trace("admission_release", committed=value.committed, uncertain=value.uncertain)
        owner(None)
        lock.release()


async def commit(db, *, media_leases=()):
    """Never turn cancellation during SQLite commit into a false rollback claim."""
    value = held()
    if value is not None:
        # WS producers release admission after enqueue, so physical delivery
        # must be quiescent before any authorization/projection change commits.
        trace("commit_barrier_enter")
        await hub.delivery_barrier()
        trace("commit_barrier_exit")
    try:
        await db.flush()
    except asyncio.CancelledError:
        if value is not None:
            value.uncertain = True
        raise
    if value is not None:
        value.committing = True
    try:
        trace("db_commit_enter")
        await db.commit()
        trace("db_commit_exit")
        if media_leases:
            from .media_access import consume_upload_leases
            consume_upload_leases(media_leases)
        if value is not None:
            value.committed = True
    except BaseException:
        if value is not None:
            value.uncertain = True
        raise
    finally:
        if value is not None:
            value.committing = False


@asynccontextmanager
async def nested():
    """Internal calls inherit admission explicitly, child tasks never do."""
    if held() is not None:
        yield held()
    else:
        async with operation() as value:
            yield value


@asynccontextmanager
async def scene_lock(scene_id: str):
    value = held()
    if value is None:
        raise RuntimeError("Scene lock requires lifecycle admission")
    lock = hub.lock(scene_id)
    if lock is hub.lock("campaign"):
        raise RuntimeError("Reentrant lifecycle lock")
    remaining = ADMISSION_SECONDS - value.waited
    if remaining <= 0:
        raise HTTPException(409, "busy")
    started = asyncio.get_running_loop().time()
    try:
        async with asyncio.timeout(remaining):
            await lock.acquire()
    except TimeoutError:
        trace("admission_timeout", elapsed=asyncio.get_running_loop().time()-start)
        raise HTTPException(409, "busy") from None
    finally:
        value.waited += asyncio.get_running_loop().time() - started
    try:
        yield
    finally:
        lock.release()
