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
        self.published_tokens: dict[WebSocket, frozenset[str]] = {}
        self.published_visuals: dict[WebSocket, dict | None] = {}

    def lock(self, scene_id: str) -> asyncio.Lock:
        return self._locks[scene_id]

    async def join(self, scene_id: str, ws: WebSocket, actor: Actor) -> None:
        self._rooms[scene_id][ws] = actor

    def leave(self, scene_id: str, ws: WebSocket) -> None:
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

    def registered(self, scene_id: str, ws: WebSocket, actor: Actor) -> bool:
        """Transport membership is separate from a still-valid session cookie."""
        bound = self._rooms.get(scene_id, {}).get(ws)
        return bound is not None and bound == actor

    async def broadcast_all(self, message: dict) -> None:
        for _, ws, _ in self.connections():
            await self.send(ws, message)

    async def broadcast_all_each(self, make) -> None:
        """Всей кампании, но каждому своё: make(actor) -> dict."""
        for _, ws, actor in self.connections():
            await self.send(ws, make(actor))

    async def broadcast(self, scene_id: str, message: dict) -> None:
        for ws in list(self._rooms.get(scene_id, {})):
            await self.send(ws, message)

    async def broadcast_each(self, scene_id: str, make) -> None:
        for ws, actor in list(self._rooms.get(scene_id, {}).items()):
            await self.send(ws, make(actor))

    async def close(self, ws: WebSocket, *, code: int) -> None:
        """Close inline within the caller's lifecycle deadline; never detach work."""
        try:
            async with asyncio.timeout(2):
                await ws.close(code=code)
        except Exception:
            pass

    async def send(self, ws: WebSocket, message: dict, *, actor=None) -> bool:
        from .campaign_lifecycle import nested
        async with nested():
            return await self._send(ws, message, actor=actor)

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
                    if subject[1] is not None and message.get("type") in {"snapshot", "campaign"}:
                        message = dict(message, campaign_id=subject[1].campaign_id, generation=subject[1].generation)
                await ws.send_json(message)
                if message.get('type') == 'snapshot':
                    self.published_tokens[ws] = frozenset(t['id'] for t in message['scene']['tokens'])
                    self.published_visuals[ws] = message['scene'].get('visuals')
                return True
        except Exception:
            for sid, candidate, _ in self.connections():
                if candidate is ws:
                    self.leave(sid, ws)
            await self.close(ws, code=1011)
            return False


hub = Hub()
