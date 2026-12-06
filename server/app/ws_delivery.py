"""Hub-owned FIFO delivery. No DB, projection policy or independent registry."""

from __future__ import annotations

import asyncio
from collections import deque
from copy import deepcopy
from dataclasses import dataclass
import json


QUEUE_FRAMES = 64
QUEUE_BYTES = 8 * 1024 * 1024
DRAIN_SECONDS = 2
READY_SECONDS = .05  # Concurrent pre-mutation grace for already authorized I/O.


@dataclass
class Packet:
    message: dict
    size: int
    receipt: asyncio.Future
    scene_bound: bool = True
    bootstrap: bool = False


class Delivery:
    def __init__(self, hub, scene_id, ws, actor):
        self.hub, self.scene_id, self.ws, self.actor = hub, scene_id, ws, actor
        self.initializing = True
        self.retired = False
        self.queue = deque()
        self.bytes = 0  # Includes the one in-flight packet.
        self.current = None
        self.last_receipt = None
        self.sending = None
        self.wake = asyncio.Event()
        self.started = asyncio.Event()
        self.started.set()
        self.close_code = None
        self.notice = False
        self.refusal_notice = False
        self.external_close = False
        self.queued_tokens = None
        self.queued_visuals = None
        self.task = asyncio.create_task(self.run(), name="laterna-ws-writer")

    def retire(self):
        self.retired = True
        while self.queue:
            packet = self.queue.popleft()
            self.bytes -= packet.size
            if not packet.receipt.done():
                packet.receipt.set_result(False)
        if self.sending is not None and not self.sending.done():
            self.sending.cancel()
        self.wake.set()
        self.started.set()

    def fail(self, code=1013, *, notice=False):
        self.close_code = code
        self.notice = notice
        self.hub.leave(self.scene_id, self.ws)

    def enqueue(self, message, *, scene_bound=True, bootstrap=False):
        size = len(json.dumps(message, ensure_ascii=False, separators=(",", ":")).encode())
        count = len(self.queue) + (self.current is not None)
        # One existing large snapshot is allowed when empty. This is a queue
        # budget, not a new persisted scene-size limit. Nothing queues behind it.
        if self.retired or count >= QUEUE_FRAMES or (count and self.bytes + size > QUEUE_BYTES):
            self.fail()
            return None
        message = deepcopy(message)
        receipt = asyncio.get_running_loop().create_future()
        self.last_receipt = receipt
        packet = Packet(message, size, receipt, scene_bound, bootstrap)
        if bootstrap:
            index = next((i for i, queued in enumerate(self.queue) if not queued.bootstrap), len(self.queue))
            self.queue.insert(index, packet)
        else:
            self.queue.append(packet)
        self.bytes += size
        if self.current is None:
            self.started.clear()
        if message.get("type") == "snapshot":
            self.queued_tokens = frozenset(t["id"] for t in message["scene"]["tokens"])
            self.queued_visuals = message["scene"].get("visuals")
        self.wake.set()
        return receipt

    async def run(self):
        from .campaign_lifecycle import operation
        try:
            while not self.retired:
                await self.wake.wait()
                if not self.queue or (self.initializing and not self.queue[0].bootstrap):
                    self.wake.clear()
                    continue
                packet = self.queue.popleft()
                self.current = packet
                self.started.clear()
                try:
                    async with asyncio.timeout(5):
                        async with operation(delivering=True):
                            if self.retired:
                                break
                            if not self.initializing and not self.hub.registered(self.scene_id, self.ws, self.actor):
                                self.fail()
                                break
                            allowed = await self.hub.delivery_current(self, packet)
                            if allowed is None:  # Superseded ephemeral preview, never a state event.
                                packet.receipt.set_result(True)
                                continue
                            if not allowed:
                                self.fail(4401 if self.refusal_notice else 1013, notice=self.refusal_notice)
                                break
                            # Disconnect/leave is synchronous and can occur
                            # while a freshness DB read yields to the event loop.
                            if self.retired or (not self.initializing and not self.hub.registered(self.scene_id, self.ws, self.actor)):
                                break
                            if packet.message.get('type') == 'presence':
                                packet.message = dict(packet.message, users=self.hub.users())
                            # Only this actual-send task crosses admission release.
                            # A mutation barrier owns its cancellation/join.
                            self.sending = asyncio.create_task(self.ws.send_json(packet.message), name="laterna-ws-send")
                            self.started.set()
                        # Do not let a transport which suppresses cancellation
                        # suppress the writer's five-second deadline too.
                        await asyncio.shield(self.sending)
                    if not self.retired:
                        self.hub.delivered(self.ws, packet.message)
                        if not packet.receipt.done():
                            packet.receipt.set_result(True)
                except asyncio.CancelledError:
                    if asyncio.current_task().cancelling():
                        raise
                    self.fail()
                except Exception:
                    self.fail(1011)
                finally:
                    if self.sending is not None and not self.sending.done():
                        self.sending.cancel()
                        _, pending = await asyncio.wait([self.sending], timeout=DRAIN_SECONDS)
                        if pending:
                            from .campaign_lifecycle import hold_delivery
                            hold_delivery()
                            # Explicit owned HOLD, not an abandoned task. No
                            # further frames or commits are admitted. A caller
                            # attempting bounded shutdown retains this registry.
                            await asyncio.shield(self.sending)
                    # A completed transport must be reaped even if the writer's
                    # timeout/cancellation interrupted its await.
                    if self.sending is not None and self.sending.done():
                        try:
                            self.sending.result()
                        except BaseException:
                            pass
                    self.bytes -= packet.size
                    if not packet.receipt.done():
                        packet.receipt.set_result(False)
                    self.current = None
                    if self.sending is not None and self.sending.done():
                        self.sending = None
                    if not self.queue:
                        self.wake.clear()
                        self.started.set()
        finally:
            self.hub.leave(self.scene_id, self.ws)
            # finish()/barrier() must prove actual-send completion before a
            # commit. Keep ownership in the hub if cancellation is resisted.
            if self.sending is None or self.sending.done():
                try:
                    if not self.external_close:
                        if self.hub.on_retire is not None and not asyncio.current_task().cancelling():
                            await self.hub.on_retire(self.ws)
                        if self.notice:
                            await self.hub._raw_send(self.ws, {"type": "auth_required"})
                        if self.close_code is not None:
                            await self.hub._raw_close(self.ws, code=self.close_code)
                finally:
                    if self.hub._deliveries.get(self.ws) is self:
                        self.hub._deliveries.pop(self.ws, None)
