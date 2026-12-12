"""Комнаты и рассылка.

Важная деталь: на каждую сцену свой asyncio.Lock. Все команды сцены
применяются строго по одной. Это убирает целый класс гонок (двое
двигают один токен, двое одновременно создают стену) ценой того, что
команды одной сцены не параллелятся. Для VTT это совершенно не узкое
место - там единицы действий в секунду.

Кампания пока одна, поэтому "все комнаты хаба" и есть вся кампания:
туда уходят чат, присутствие и изменения списка сцен.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict

from fastapi import WebSocket

from .roles import Actor


class Hub:
    def __init__(self) -> None:
        self._rooms: dict[str, dict[WebSocket, Actor]] = defaultdict(dict)
        self._locks: dict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
        # Optional application-owned freshness check; hub has no DB/policy imports.
        self.recipient_guard = None
        self.prepare_delivery = None
        self.delivery_guard = None
        self.on_retire = None
        self._deliveries = {}
        self.published_tokens: dict[WebSocket, frozenset[str]] = {}
        self.published_visuals: dict[WebSocket, dict | None] = {}

    def lock(self, scene_id: str) -> asyncio.Lock:
        return self._locks[scene_id]

    async def join(self, scene_id: str, ws: WebSocket, actor: Actor) -> None:
        self._rooms[scene_id][ws] = actor
        if ws in self._deliveries:
            self._deliveries[ws].initializing = False
            self._deliveries[ws].wake.set()

    def prepare(self, scene_id: str, ws: WebSocket, actor: Actor):
        """Initializing transport is owned, but not presence/inbound membership."""
        from .ws_delivery import Delivery
        if ws in self._deliveries:
            raise RuntimeError("Transport already managed")
        delivery = Delivery(self, scene_id, ws, actor)
        from .access_policy import _now_utc
        delivery.expiry_cursor = (_now_utc(), "")
        self._deliveries[ws] = delivery
        return delivery

    def leave(self, scene_id: str, ws: WebSocket) -> None:
        if ws in self._deliveries:
            self._deliveries[ws].retire()
        self.published_tokens.pop(ws, None)
        self.published_visuals.pop(ws, None)
        self._rooms[scene_id].pop(ws, None)
        if not self._rooms[scene_id]:
            self._rooms.pop(scene_id, None)

    def users(self) -> list[str]:
        """Кто онлайн во всей кампании, в какой бы сцене ни был."""
        return sorted({a.name for room in self._rooms.values() for a in room.values()})

    def connections(self) -> list[tuple[str, WebSocket, Actor]]:
        return [(sid, ws, a) for sid, room in self._rooms.items() for ws, a in room.items()]

    def transports(self):
        """Includes initializing transports for select/revocation cleanup."""
        result = {ws: (sid, ws, a) for sid, ws, a in self.connections()}
        result.update({ws: (d.scene_id, ws, d.actor) for ws, d in self._deliveries.items() if not d.retired})
        return list(result.values())

    def projected_tokens(self, ws):
        delivery = self._deliveries.get(ws)
        return delivery.queued_tokens if delivery is not None and delivery.queued_tokens is not None else self.published_tokens.get(ws, frozenset())

    def projected_visuals(self, ws):
        delivery = self._deliveries.get(ws)
        return delivery.queued_visuals if delivery is not None and delivery.queued_tokens is not None else self.published_visuals.get(ws)

    def delivered(self, ws, message):
        if message.get('type') == 'snapshot':
            self.published_tokens[ws] = frozenset(t['id'] for t in message['scene']['tokens'])
            self.published_visuals[ws] = message['scene'].get('visuals')

    async def delivery_current(self, delivery, packet):
        if packet.message.get('type') == 'presence':
            packet.message = dict(packet.message, users=self.users())
        if self.delivery_guard is not None:
            return await self.delivery_guard(delivery, packet)
        if self.recipient_guard is None:
            return True
        return await self.recipient_guard(delivery.scene_id, delivery.actor, packet.message,
                                          require_scene=delivery.initializing and packet.scene_bound)

    def pending_starts(self):
        """Prior accepted active publications reach their fresh guard first.

        Initializing FIFO waits for bootstrap and cannot block a producer.
        Stalled in-flight peers belong to the bounded mutation barrier.
        """
        return [d.started for d in self._deliveries.values() if not d.retired and not d.initializing
                and (d.queue or d.current is not None)
                and (d.sending is None or d.sending.done())]

    def abort_publication(self):
        # A lost post-commit fanout may have no scene seq (e.g. chat). Explicit
        # resync is required; cookies remain valid and commands are never replayed.
        for delivery in list(self._deliveries.values()):
            if not delivery.retired:
                delivery.fail()

    async def delivery_barrier(self, deliveries=None):
        """No incompatible physical send may cross a mutation boundary.

        Called by the lifecycle owner, never by a writer holding an inherited
        admission. Worker cleanup does not acquire lifecycle while we join sends.
        """
        from .campaign_lifecycle import held
        from .ws_delivery import DRAIN_SECONDS, READY_SECONDS
        value = held()
        if value is None:
            raise RuntimeError("Delivery barrier requires lifecycle admission")
        candidates = []
        for delivery in list(self._deliveries.values()) if deliveries is None else deliveries:
            if delivery.sending is not None and not delivery.sending.done():
                candidates.append((delivery, delivery.sending))
        if not candidates:
            return
        tasks = [task for _, task in candidates]
        try:
            # One concurrent grace for fast peers, independent of recipient N.
            _, pending = await asyncio.wait(tasks, timeout=READY_SECONDS)
            for delivery, task in candidates:
                if task in pending:
                    delivery.fail()
            if not pending:
                return
            _, pending = await asyncio.wait(pending, timeout=DRAIN_SECONDS)
            if pending:
                value.uncertain = True
                raise RuntimeError("WebSocket delivery did not stop; HOLD")
        except BaseException:
            for delivery, task in candidates:
                if not task.done():
                    delivery.fail()
            if any(not task.done() for task in tasks):
                value.uncertain = True
            raise

    async def finish(self, ws):
        """Reap the hub-owned writer; callers close the physical socket separately."""
        if ws not in self._deliveries:
            return
        from .ws_delivery import DRAIN_SECONDS
        from .campaign_lifecycle import held, operation, blocked
        if held() is not None:
            await self._finish(ws)
            return
        if blocked():
            # HOLD may originate in a network worker while a different writer
            # is still in its DB read. Drain that admission before cancellation;
            # this cleanup lock does not grant gameplay admission during HOLD.
            async with asyncio.timeout(DRAIN_SECONDS):
                async with self.lock('campaign'):
                    await self._finish(ws)
            return
        # Never task.cancel() a writer in its fresh DB read. First acquire the
        # same lifecycle fence; the only cancellable child then does network I/O.
        async with operation(delivering=True):
            await self._finish(ws)

    async def _finish(self, ws):
        from .ws_delivery import DRAIN_SECONDS
        delivery = self._deliveries.get(ws)
        if delivery is None:
            return
        delivery.external_close = True
        delivery.retire()
        delivery.task.cancel()
        tasks = [delivery.task]
        if delivery.sending is not None:
            tasks.append(delivery.sending)
        _, pending = await asyncio.wait(tasks, timeout=DRAIN_SECONDS)
        if pending:
            from .campaign_lifecycle import held
            if held() is not None:
                held().uncertain = True
            raise RuntimeError("WebSocket writer did not stop; HOLD")
        for task in tasks:
            try:
                task.result()
            except BaseException:
                pass
        if self._deliveries.get(ws) is delivery:
            self._deliveries.pop(ws, None)

    async def preview_barrier(self, *, scene_ids=None, drag_id=None):
        deliveries = [d for d in self._deliveries.values() if d.current is not None
                      and d.current.message.get('type') == 'token_preview'
                      and (scene_ids is None or d.scene_id in scene_ids)
                      and (drag_id is None or d.current.message.get('drag_id') == drag_id)]
        if deliveries:
            await self.delivery_barrier(deliveries)

    async def shutdown(self):
        peers = list(self._deliveries)
        for ws in peers:
            d = self._deliveries[ws]
            self.leave(d.scene_id, ws)
        # All writers and send tasks are joined before storage/lifespan releases.
        await asyncio.gather(*(self.finish(ws) for ws in peers))
        await asyncio.gather(*(self._raw_close(ws, code=1001) for ws in peers))

    def registered(self, scene_id: str, ws: WebSocket, actor: Actor) -> bool:
        """Transport membership is separate from a still-valid session cookie."""
        bound = self._rooms.get(scene_id, {}).get(ws)
        return bound is not None and bound == actor

    async def broadcast_all(self, message: dict) -> None:
        for _, ws, _ in self.transports():
            await self.send(ws, message)

    async def broadcast_all_each(self, make) -> None:
        """Всей кампании, но каждому своё: make(actor) -> dict."""
        for _, ws, actor in self.transports():
            await self.send(ws, make(actor))

    async def broadcast(self, scene_id: str, message: dict) -> None:
        for sid, ws, _ in self.transports():
            if sid == scene_id:
                await self.send(ws, message)

    async def broadcast_each(self, scene_id: str, make) -> None:
        for sid, ws, actor in self.transports():
            if sid == scene_id:
                await self.send(ws, make(actor))

    async def close(self, ws: WebSocket, *, code: int) -> None:
        from .ci01_diagnostic import trace
        trace("ws_server_close", socket=id(ws), code=code)
        """Close inline within the caller's lifecycle deadline; never detach work."""
        await self.finish(ws)
        await self._raw_close(ws, code=code)

    async def _raw_close(self, ws, *, code):
        try:
            async with asyncio.timeout(2):
                await ws.close(code=code)
        except Exception:
            pass

    async def send(self, ws: WebSocket, message: dict, *, actor=None, scene_bound=True) -> bool:
        from .campaign_lifecycle import nested
        async with nested():
            delivery = self._deliveries.get(ws)
            if delivery is not None and not delivery.retired and message.get('type') != 'auth_required':
                if self.prepare_delivery is not None:
                    message = await self.prepare_delivery(delivery.scene_id, delivery.actor, message)
                    if message is None:
                        delivery.fail(4401, notice=True)
                        return False
                return delivery.enqueue(self.bound_message(message, delivery.actor), scene_bound=scene_bound,
                                        bootstrap=actor is not None and delivery.initializing) is not None
            if delivery is not None:
                await self.finish(ws)
            return await self._send(ws, message, actor=actor)

    def bound_message(self, message, actor):
        if actor is not None and message.get('type') in {'snapshot', 'campaign'}:
            # Preserve internal Witnessed attributes on shallow copy.
            from copy import copy
            message = copy(message)
            message.update(campaign_id=actor.campaign_id, generation=actor.generation)
        return message

    async def _raw_send(self, ws, message):
        try:
            async with asyncio.timeout(5):
                await ws.send_json(message)
            return True
        except Exception:
            return False

    async def _send(self, ws: WebSocket, message: dict, *, actor=None) -> bool:
        try:
            async with asyncio.timeout(5):
                if self.recipient_guard:
                    connection = next(((sid, viewer) for sid, peer, viewer in self.connections() if peer is ws), None)
                    if connection is None and actor is None and message.get("type") not in {"auth_required", "heartbeat"}:
                        return False
                    subject = connection or (getattr(ws, "path_params", {}).get("scene_id", ""), actor)
                    if subject[1] is not None and not await self.recipient_guard(*subject, message):
                        for sid, peer, _ in self.connections():
                            if peer is ws:
                                self.leave(sid, ws)
                        await ws.send_json({"type": "auth_required"})
                        await self.close(ws, code=4401)
                        return False
                    message = self.bound_message(message, subject[1])
                await ws.send_json(message)
                self.delivered(ws, message)
                return True
        except Exception:
            for sid, candidate, _ in self.connections():
                if candidate is ws:
                    self.leave(sid, ws)
            await self.close(ws, code=1011)
            return False


hub = Hub()
