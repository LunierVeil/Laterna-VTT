"""PB-11 AS-IS probes: a stalled valid peer must not stall a healthy peer.

Real production handshake/dispatcher, temporary worlds, event-controlled transport.
These acceptance regressions intentionally expose the missing PB-11 isolation.
"""

import asyncio
import json
import sqlite3
from contextlib import contextmanager
from uuid import uuid4

import pytest

from app import campaign_context, campaign_lifecycle as lifecycle, main, ws_delivery
from app.hub import hub
from app.models import Character, Scene, Token
from .test_campaign_isolation import worlds, game_headers, owner_headers, select  # noqa: F401


def probe(worlds, monkeypatch, *, healthy_command):
    client, tokens, _ = worlds
    headers = game_headers(client, tokens['a'])
    url = '/ws/scene/sa?campaign_id=a&generation=7'
    with client.websocket_connect(url, headers=headers) as first_client:
        for _ in range(3):
            first_client.receive_json()
        with client.websocket_connect(url, headers=headers) as second_client:
            for _ in range(3):
                second_client.receive_json()

            async def check():
                peers = hub.connections()
                assert len(peers) == 2
                _, slow, actor = peers[0]
                _, healthy, viewer = peers[1]
                async with main.projection_session() as db:
                    assert await campaign_context.current(db, actor, scene_id='sa')
                    assert await campaign_context.current(db, viewer, scene_id='sa')
                assert hub.registered('sa', slow, actor)
                assert hub.registered('sa', healthy, viewer)
                entered, release, received = asyncio.Event(), asyncio.Event(), asyncio.Event()
                slow_send, healthy_send = slow.send_json, healthy.send_json

                async def stalled(message, **kwargs):
                    if message['type'] == 'chat':
                        entered.set()
                        await release.wait()
                    await slow_send(message, **kwargs)

                async def observed(message, **kwargs):
                    await healthy_send(message, **kwargs)
                    if message['type'] == 'chat':
                        received.set()

                monkeypatch.setattr(slow, 'send_json', stalled)
                monkeypatch.setattr(healthy, 'send_json', observed)
                publication = asyncio.create_task(main.handle_raw(slow, 'sa', actor, json.dumps({
                    'id': str(uuid4()), 'name': 'chat.say', 'payload': {'text': 'PB11 slow peer probe'}})))
                command = None
                try:
                    # Proves the real command committed and reached its first send.
                    await asyncio.wait_for(entered.wait(), 2)
                    if healthy_command:
                        command = asyncio.create_task(main.handle_raw(healthy, 'sa', viewer, json.dumps({
                            'id': str(uuid4()), 'name': 'scene.update',
                            'payload': {'name': 'PB11 healthy command'}})))
                        try:
                            await asyncio.wait_for(asyncio.shield(command), 1)
                        except TimeoutError:
                            raise AssertionError('healthy authenticated command blocked by another peer send') from None
                        async with main.projection_session() as db:
                            scene = await db.get(Scene, 'sa')
                            assert scene.name == 'PB11 healthy command' and scene.seq == 18
                    else:
                        try:
                            await asyncio.wait_for(received.wait(), 1)
                        except TimeoutError:
                            raise AssertionError('healthy recipient blocked behind another peer in production fanout') from None
                    assert not release.is_set()
                finally:
                    # Release exactly this synthetic transport; never orphan tasks.
                    release.set()
                    await publication
                    if command is not None:
                        await command

            client.portal.call(check)


def test_slow_peer_does_not_block_healthy_delivery(worlds, monkeypatch):
    probe(worlds, monkeypatch, healthy_command=False)


def test_slow_peer_does_not_block_healthy_command(worlds, monkeypatch):
    probe(worlds, monkeypatch, healthy_command=True)


@contextmanager
def connected(worlds):
    client, tokens, database = worlds
    headers = game_headers(client, tokens['a'])
    url = '/ws/scene/sa?campaign_id=a&generation=7'
    with client.websocket_connect(url, headers=headers) as first:
        for _ in range(3):
            first.receive_json()
        with client.websocket_connect(url, headers=headers) as second:
            for _ in range(3):
                second.receive_json()
            peers = client.portal.call(hub.connections)
            assert len(peers) == 2
            yield client, peers, headers, database


async def stall_chat(peers, monkeypatch):
    _, peer, actor = peers[0]
    entered = asyncio.Event()
    finished = asyncio.Event()
    delivered = []
    original = peer.send_json

    async def blocked(message, **kwargs):
        if message['type'] == 'chat':
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                finished.set()
        delivered.append(message)
        await original(message, **kwargs)

    monkeypatch.setattr(peer, 'send_json', blocked)
    await main.handle_raw(peer, 'sa', actor, json.dumps({
        'id': str(uuid4()), 'name': 'chat.say', 'payload': {'text': 'committed before barrier'}}))
    await asyncio.wait_for(entered.wait(), 2)
    return hub._deliveries[peer], finished, delivered


@pytest.mark.parametrize('limit', ['frames', 'bytes'])
def test_overflow_retires_only_its_transport_without_revoking_session(worlds, monkeypatch, limit):
    with connected(worlds) as (client, peers, _, database):
        async def check():
            delivery, finished, sent = await stall_chat(peers, monkeypatch)
            peer, actor = peers[0][1:]
            byte_limit = ws_delivery.QUEUE_BYTES
            if limit == 'bytes':
                monkeypatch.setattr(ws_delivery, 'QUEUE_BYTES', delivery.bytes + 30)
            accepted = []
            async with lifecycle.operation():
                for _ in range(ws_delivery.QUEUE_FRAMES):
                    accepted.append(await hub.send(peer, {'type': 'chat', 'message': {'text': 'queued'}}))
                    if not accepted[-1]:
                        break
            assert accepted[-1] is False
            monkeypatch.setattr(ws_delivery, 'QUEUE_BYTES', byte_limit)
            assert len(delivery.queue) == 0 and delivery.retired
            assert not hub.registered('sa', peer, actor)
            assert len(hub.connections()) == 1
            await asyncio.wait_for(delivery.task, 3)
            assert finished.is_set() and not hub._deliveries.get(peer)
            assert not any(m['type'] == 'chat' for m in sent)
            async with main.projection_session() as db:
                assert await campaign_context.current(db, actor, scene_id='sa')
            healthy, viewer = peers[1][1:]
            await main.handle_raw(healthy, 'sa', viewer, json.dumps({
                'id': str(uuid4()), 'name': 'scene.update', 'payload': {'name': 'healthy after overflow'}}))
            receipt = hub._deliveries[healthy].last_receipt
            assert await asyncio.wait_for(receipt, 2)
        client.portal.call(check)
        with sqlite3.connect(database) as db:
            assert db.execute("SELECT name,seq FROM scenes WHERE id='sa'").fetchone() == ('healthy after overflow', 18)


def test_logout_cancels_inflight_and_discards_queued_private_dto(worlds, monkeypatch):
    with connected(worlds) as (client, peers, headers, database):
        async def prepare():
            delivery, finished, sent = await stall_chat(peers, monkeypatch)
            async with lifecycle.operation():
                async with main.projection_session() as db:
                    character = await db.get(Character, 'char-a')
                    await main.publish_character('character.updated', {'character': character.to_dict()}, False)
            assert delivery.queue and delivery.queue[0].message['type'] == 'character'
            return delivery, finished, sent
        delivery, finished, sent = client.portal.call(prepare)
        response = client.post('/api/logout', headers=headers)
        assert response.status_code == 200, response.text

        async def check():
            assert finished.is_set() and delivery.task.done()
            assert not hub.connections() and not hub._deliveries
            assert not any(m['type'] == 'character' for m in sent)
            async with main.projection_session() as db:
                assert not await campaign_context.current(db, peers[0][2], scene_id='sa')
        client.portal.call(check)
        with sqlite3.connect(database) as db:
            assert db.execute("SELECT seq FROM scenes WHERE id='sa'").fetchone() == (17,)


def test_switch_discards_queued_generation_and_does_not_revive_aba(worlds, monkeypatch):
    client, tokens, _ = worlds
    owner = owner_headers(client)
    with connected(worlds) as (_, peers, headers, database):
        delivery, finished, sent = client.portal.call(stall_chat, peers, monkeypatch)
        async def queue():
            async with lifecycle.operation():
                assert await hub.send(peers[0][1], {'type': 'character_deleted', 'id': 'old-private-id'})
        client.portal.call(queue)
        result = select(client, owner, 'b', 'a', 7)
        assert result.status_code == 200, result.text
        assert finished.is_set() and delivery.task.done()
        assert all(m['type'] != 'character_deleted' for m in sent)
        assert select(client, owner, 'a', 'b', 8).status_code == 200
        assert client.get('/api/me', headers=headers).json() is None
        login = client.post('/api/login', json={'name': 'GM', 'password': 'qualification-password'}, headers={
            'origin': 'http://testserver', 'x-laterna-request': '1', 'x-laterna-campaign-id': 'a',
            'x-laterna-campaign-generation': '9'})
        assert login.status_code == 200, login.text
        with sqlite3.connect(database) as db:
            assert db.execute('SELECT active_campaign_id,generation FROM instance_state').fetchone() == ('a', 9)
            assert db.execute("SELECT seq FROM scenes WHERE id='sa'").fetchone() == (17,)


def test_shutdown_reaps_inflight_queue_and_all_writer_tasks(worlds, monkeypatch):
    with connected(worlds) as (client, peers, _, _):
        async def check():
            delivery, finished, _ = await stall_chat(peers, monkeypatch)
            owned = [d.task for d in hub._deliveries.values()]
            await hub.shutdown()
            assert finished.is_set() and delivery.retired
            assert all(task.done() for task in owned)
            assert not hub._deliveries and not hub.connections() and hub.users() == []
        client.portal.call(check)


def test_bootstrap_orders_queued_chat_after_campaign_before_presence(worlds, monkeypatch):
    client, tokens, _ = worlds
    headers = game_headers(client, tokens['a'])
    with client.websocket_connect('/ws/scene/sa?campaign_id=a&generation=7', headers=headers) as active:
        for _ in range(3):
            active.receive_json()
        original = main.send_initial
        entered, release = client.portal.call(asyncio.Event), client.portal.call(asyncio.Event)
        captured = []

        async def held(ws, sid, actor, message, **kwargs):
            if message['type'] == 'campaign' and not captured:
                captured.append(ws)
                entered.set()
                await release.wait()
            return await original(ws, sid, actor, message, **kwargs)

        monkeypatch.setattr(main, 'send_initial', held)
        with client.websocket_connect('/ws/scene/sa?campaign_id=a&generation=7', headers=headers) as initializing:
            assert initializing.receive_json()['type'] == 'snapshot'
            async def change():
                await asyncio.wait_for(entered.wait(), 2)
                assert len(hub.connections()) == 1, 'initializing is not presence or inbound membership'
                _, peer, actor = hub.connections()[0]
                await main.handle_raw(peer, 'sa', actor, json.dumps({
                    'id': str(uuid4()), 'name': 'chat.say', 'payload': {'text': 'bootstrap gap message'}}))
                release.set()
            client.portal.call(change)
            frames = []
            while not frames or frames[-1]['type'] != 'presence':
                frames.append(initializing.receive_json())
            assert [m['type'] for m in frames] == ['campaign', 'chat', 'presence']
            assert frames[1]['message']['text'] == 'bootstrap gap message'


def test_cancel_resistant_delivery_enters_hold_without_commit(worlds, monkeypatch):
    from fastapi import HTTPException
    with connected(worlds) as (client, peers, _, database):
        async def check():
            peer, actor = peers[0][1:]
            entered, release, cancelled = asyncio.Event(), asyncio.Event(), asyncio.Event()
            original = peer.send_json

            async def resistant(message, **kwargs):
                if message['type'] == 'chat':
                    entered.set()
                    while not release.is_set():
                        try:
                            await release.wait()
                        except asyncio.CancelledError:
                            cancelled.set()  # Resist every cancellation until the explicit barrier releases.
                await original(message, **kwargs)

            monkeypatch.setattr(peer, 'send_json', resistant)
            monkeypatch.setattr(ws_delivery, 'DRAIN_SECONDS', .05)
            monkeypatch.setattr(lifecycle, '_hold', False)
            await main.handle_raw(peer, 'sa', actor, json.dumps({
                'id': str(uuid4()), 'name': 'chat.say', 'payload': {'text': 'confirmed write'}}))
            await asyncio.wait_for(entered.wait(), 2)
            delivery = hub._deliveries[peer]
            try:
                with pytest.raises(HTTPException) as error:
                    async with lifecycle.operation():
                        async with main.SessionLocal() as db:
                            (await db.get(Scene, 'sa')).name = 'MUST NOT COMMIT'
                            await lifecycle.commit(db)
                assert error.value.status_code == 503 and lifecycle.blocked()
                assert cancelled.is_set() and delivery.sending is not None and not delivery.sending.done()
                assert hub._deliveries[peer] is delivery, 'pending task remains owned during HOLD'
                with pytest.raises(HTTPException) as refused:
                    async with lifecycle.operation():
                        raise AssertionError('HOLD must not reopen gameplay')
                assert refused.value.status_code == 503
                with sqlite3.connect(database) as db:
                    assert db.execute("SELECT name,seq FROM scenes WHERE id='sa'").fetchone() == ('PRIVATE-A', 17)
                    assert db.execute("SELECT count(*) FROM messages WHERE text='confirmed write'").fetchone() == (1,)
            finally:
                release.set()
                await asyncio.wait_for(delivery.task, 3)
                assert peer not in hub._deliveries
                monkeypatch.setattr(lifecycle, '_hold', False)
        client.portal.call(check)


@pytest.mark.parametrize('collision', [False, True], ids=['unique-drag', 'same-client-drag-id'])
def test_queued_preview_cannot_restart_after_stream_end(worlds, monkeypatch, collision):
    with connected(worlds) as (client, peers, _, _):
        async def check():
            source, actor = peers[0][1:]
            target = peers[1][1]
            sent = []
            original = target.send_json

            async def observed(message, **kwargs):
                sent.append(message)
                await original(message, **kwargs)

            monkeypatch.setattr(target, 'send_json', observed)
            drag_id = str(uuid4())
            async with lifecycle.operation():
                async with main.SessionLocal() as db:
                    scene = await db.get(Scene, 'sa')
                    if collision:
                        await main.previews.handle(db, scene, peers[1][2], target, {
                            'id': 'token-a', 'drag_id': drag_id, 'step': 1,
                            'base_seq': 17, 'x': 70, 'y': 70})
                    await main.previews.handle(db, scene, actor, source, {
                        'id': 'token-a', 'drag_id': drag_id, 'step': 1,
                        'base_seq': 17, 'x': 80, 'y': 80})
                stream = main.previews.streams[source]
                await main.previews.close(stream)
                receipt = hub._deliveries[target].last_receipt
            assert await asyncio.wait_for(receipt, 2)
            previews = [m for m in sent if m['type'] == 'token_preview']
            assert previews and all(m['end'] and 'x' not in m for m in previews)
            assert source not in main.previews.streams
            assert (target in main.previews.streams) == collision
            assert hub.registered('sa', source, actor)
        client.portal.call(check)


def test_retirement_during_fresh_guard_cannot_start_a_late_send(worlds, monkeypatch):
    with connected(worlds) as (client, peers, _, _):
        async def check():
            peer, actor = peers[0][1:]
            entered, release = asyncio.Event(), asyncio.Event()
            sent = []
            original_guard = hub.delivery_guard
            original_send = peer.send_json
            async def held(delivery, packet):
                result = await original_guard(delivery, packet)
                if delivery.ws is peer and packet.message.get('type') == 'chat':
                    entered.set()
                    await release.wait()
                return result
            async def observed(message, **kwargs):
                sent.append(message)
                await original_send(message, **kwargs)
            monkeypatch.setattr(hub, 'delivery_guard', held)
            monkeypatch.setattr(peer, 'send_json', observed)
            async with lifecycle.operation():
                assert await hub.send(peer, {'type': 'chat', 'message': {'text': 'must not start after retirement'}})
            await asyncio.wait_for(entered.wait(), 2)
            delivery = hub._deliveries[peer]
            assert delivery.sending is None
            sent.clear()  # Observe exactly the post-retirement boundary, after initial presence.
            hub.leave('sa', peer)  # Synchronous disconnect may occur outside admission.
            release.set()
            await asyncio.wait_for(delivery.task, 3)
            assert not sent and not hub.registered('sa', peer, actor)
            async with main.projection_session() as db:
                assert await campaign_context.current(db, actor, scene_id='sa')
        client.portal.call(check)


def test_hold_cleanup_waits_for_existing_fresh_read_before_writer_cancel(worlds, monkeypatch):
    with connected(worlds) as (client, peers, _, _):
        async def check():
            peer = peers[0][1]
            entered, release, left_read = asyncio.Event(), asyncio.Event(), asyncio.Event()
            original = hub.delivery_guard
            async def held(delivery, packet):
                if delivery.ws is peer and packet.message.get('type') == 'chat':
                    entered.set()
                    try:
                        await release.wait()
                    finally:
                        left_read.set()
                return await original(delivery, packet)
            monkeypatch.setattr(hub, 'delivery_guard', held)
            monkeypatch.setattr(lifecycle, '_hold', False)
            async with lifecycle.operation():
                assert await hub.send(peer, {'type': 'chat', 'message': {'text': 'existing fresh read'}})
            await asyncio.wait_for(entered.wait(), 2)
            lifecycle.hold_delivery()
            cleanup_entered = asyncio.Event()
            async def finish():
                cleanup_entered.set()
                await hub.finish(peer)
            cleanup = asyncio.create_task(finish())
            await cleanup_entered.wait()  # finish has reached its locked admission wait.
            assert not left_read.is_set() and not cleanup.done()
            release.set()
            try:
                await asyncio.wait_for(cleanup, 3)
                assert left_read.is_set() and peer not in hub._deliveries
            finally:
                release.set()
                monkeypatch.setattr(lifecycle, '_hold', False)
        client.portal.call(check)


def test_unlinked_private_sheet_queue_rechecks_current_owner(worlds, monkeypatch):
    client, _, _ = worlds
    async def seed_player():
        async with lifecycle.operation():
            async with main.SessionLocal() as db:
                campaign = await main.get_campaign(db)
                user = await main.auth.create_user(db, campaign, 'Player', 'player-test-password', is_gm=False)
                token = await main.auth.create_session(db, user)
                db.add(Character(id='unlinked-private', campaign_id='a', owner_id=user.id,
                                 name='QUEUED PRIVATE SHEET', system='mob'))
                await lifecycle.commit(db)
                return token, user.id
    token, owner_id = client.portal.call(seed_player)
    headers = game_headers(client, token)
    with client.websocket_connect('/ws/scene/sa?campaign_id=a&generation=7', headers=headers) as player:
        for _ in range(3):
            player.receive_json()
        async def check():
            _, peer, actor = next(p for p in hub.connections() if p[2].id == owner_id)
            sent = []
            original = peer.send_json
            async def observed(message, **kwargs):
                sent.append(message)
                await original(message, **kwargs)
            monkeypatch.setattr(peer, 'send_json', observed)
            delivery = hub._deliveries[peer]
            async with lifecycle.operation():
                async with main.SessionLocal() as db:
                    sheet = await db.get(Character, 'unlinked-private')
                    assert await hub.send(peer, {'type': 'character', 'character': sheet.to_dict()})
                    sheet.owner_id = None  # An unlinked sheet is absent from capture_scene.
                    await lifecycle.commit(db)
            await asyncio.wait_for(delivery.task, 3)
            assert not any(m['type'] == 'character' for m in sent)
            assert not any(m['type'] == 'auth_required' for m in sent), 'stale private DTO means resync, not lost session'
            async with main.projection_session() as db:
                assert await campaign_context.current(db, actor, scene_id='sa')
        client.portal.call(check)


def test_managed_send_timeout_reaps_writer_and_keeps_healthy_session(worlds, monkeypatch):
    with connected(worlds) as (client, peers, _, _):
        async def check():
            delivery, finished, _ = await stall_chat(peers, monkeypatch)
            await asyncio.wait_for(delivery.task, 8)
            assert finished.is_set() and delivery.retired
            assert delivery.sending is None and peers[0][1] not in hub._deliveries
            assert [peer for _, peer, _ in hub.connections()] == [peers[1][1]]
            async with main.projection_session() as db:
                assert await campaign_context.current(db, peers[1][2], scene_id='sa')
        client.portal.call(check)


def test_queued_presence_is_rebuilt_without_ghost_names(worlds, monkeypatch):
    with connected(worlds) as (client, peers, _, _):
        async def check():
            peer = peers[1][1]
            sent = []
            original = peer.send_json
            async def observed(message, **kwargs):
                sent.append(message)
                await original(message, **kwargs)
            monkeypatch.setattr(peer, 'send_json', observed)
            async with lifecycle.operation():
                assert await hub.send(peer, {'type': 'presence', 'users': ['GHOST']})
                receipt = hub._deliveries[peer].last_receipt
            assert await asyncio.wait_for(receipt, 2)
            assert [m['users'] for m in sent if m['type'] == 'presence'] == [['GM']]
        client.portal.call(check)


def test_initial_snapshot_keeps_capture_witness_across_later_hide(worlds, monkeypatch):
    client, tokens, _ = worlds
    async def seed():
        async with lifecycle.operation():
            async with main.SessionLocal() as db:
                campaign = await main.get_campaign(db)
                player = await main.auth.create_user(db, campaign, 'Bootstrap player', 'player-test-password', is_gm=False)
                token = await main.auth.create_session(db, player)
                (await db.get(Token, 'token-a')).owner_id = player.id
                await lifecycle.commit(db)
                return token, player.id
    token, player_id = client.portal.call(seed)
    gm_headers = game_headers(client, tokens['a'])
    player_headers = game_headers(client, token)
    with client.websocket_connect('/ws/scene/sa?campaign_id=a&generation=7', headers=gm_headers) as gm:
        for _ in range(3):
            gm.receive_json()
        entered, release = client.portal.call(asyncio.Event), client.portal.call(asyncio.Event)
        original = main.send_initial
        captured = []
        async def held(ws, sid, actor, message, **kwargs):
            if actor.id == player_id and message['type'] == 'snapshot' and not captured:
                captured.append(message)
                entered.set()
                await release.wait()
            return await original(ws, sid, actor, message, **kwargs)
        monkeypatch.setattr(main, 'send_initial', held)
        with client.websocket_connect('/ws/scene/sa?campaign_id=a&generation=7', headers=player_headers) as player:
            async def hide():
                await asyncio.wait_for(entered.wait(), 2)
                assert 'token-a' in {t['id'] for t in captured[0]['scene']['tokens']}
                _, peer, actor = next(p for p in hub.connections() if p[2].is_gm)
                try:
                    await main.handle_raw(peer, 'sa', actor, json.dumps({
                        'id': str(uuid4()), 'name': 'token.update', 'payload': {'id': 'token-a', 'layer': 'gm'}}))
                finally:
                    release.set()
            client.portal.call(hide)
            message = player.receive_json()
            assert message['type'] == 'campaign', 'fresh navigation, never an old snapshot signed by a new stamp'
            assert 'token-a' not in json.dumps(message)
            from starlette.websockets import WebSocketDisconnect
            with pytest.raises(WebSocketDisconnect) as closed:
                player.receive_json()
            assert closed.value.code == 4000


def test_preview_expiry_and_resume_cannot_revive_old_stream_incarnation(worlds, monkeypatch):
    with connected(worlds) as (client, peers, _, _):
        async def check():
            source, actor = peers[0][1:]
            target = peers[1][1]
            sent = []
            original = target.send_json
            async def observed(message, **kwargs):
                sent.append(message)
                await original(message, **kwargs)
            monkeypatch.setattr(target, 'send_json', observed)
            payload = {'id': 'token-a', 'drag_id': str(uuid4()), 'step': 1, 'base_seq': 17, 'x': 80, 'y': 80}
            async with lifecycle.operation():
                async with main.SessionLocal() as db:
                    scene = await db.get(Scene, 'sa')
                    await main.previews.handle(db, scene, actor, source, payload)
                    previous = main.previews.streams[source]
                    await main.previews.close(previous, final=False)  # Same path as TTL expiry.
                    await main.previews.handle(db, scene, actor, source, {**payload, 'step': 2, 'x': 90})
                    assert main.previews.streams[source].incarnation != previous.incarnation
                receipt = hub._deliveries[target].last_receipt
            assert await asyncio.wait_for(receipt, 2)
            frames = [m for m in sent if m['type'] == 'token_preview']
            assert [(m['end'], m['step']) for m in frames] == [(True, 1), (False, 2)]
            assert frames[-1]['x'] == 90
        client.portal.call(check)


@pytest.mark.parametrize('deadline', [False, True], ids=['cancelled', 'deadline'])
def test_cancelled_committed_publication_requires_resync_without_revoking_sessions(worlds, monkeypatch, deadline):
    from fastapi import HTTPException
    if deadline:
        monkeypatch.setattr(lifecycle, 'OPERATION_SECONDS', 1)
    with connected(worlds) as (client, peers, _, database):
        async def check():
            entered = asyncio.Event()
            original = hub.broadcast_all_each
            async def held(make):
                entered.set()  # Production chat handler committed before entering fanout.
                await asyncio.Event().wait()
                await original(make)
            monkeypatch.setattr(hub, 'broadcast_all_each', held)
            peer, actor = peers[0][1:]
            publication = asyncio.create_task(main.handle_raw(peer, 'sa', actor, json.dumps({
                'id': str(uuid4()), 'name': 'chat.say', 'payload': {'text': 'committed cancelled publication'}})))
            await asyncio.wait_for(entered.wait(), 2)
            if deadline:
                with pytest.raises(HTTPException) as failed:
                    await publication
                assert failed.value.status_code == 409
            else:
                publication.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await publication
            assert not hub.connections(), 'no silent gap: a committed incomplete publication requires explicit resync'
            async with main.projection_session() as db:
                assert all([await campaign_context.current(db, viewer, scene_id='sa') for _, _, viewer in peers])
            assert not lifecycle.blocked(), 'known commit plus lost delivery is not an uncertain DB commit'
        client.portal.call(check)
        with sqlite3.connect(database) as db:
            assert db.execute("SELECT count(*) FROM messages WHERE text='committed cancelled publication'").fetchone() == (1,)
            assert db.execute("SELECT seq FROM scenes WHERE id='sa'").fetchone() == (17,)


@pytest.mark.parametrize('cancel', [False, True], ids=['deadline', 'cancelled'])
def test_failed_select_drains_owned_queue_and_rejects_retired_inbound(worlds, monkeypatch, cancel):
    from fastapi import WebSocketDisconnect
    from .test_campaign_lifecycle import scope_for
    client, _, database = worlds
    owner = owner_headers(client)
    headers = {**owner, 'cookie': f"lanterna_owner={client.cookies['lanterna_owner']}",
               'content-type': 'application/json', 'x-laterna-campaign-id': 'a', 'x-laterna-campaign-generation': '7'}
    monkeypatch.setattr(lifecycle, 'SELECT_SECONDS', .15)
    with connected(worlds) as (_, peers, _, _):
        async def check():
            delivery, stopped, sent = await stall_chat(peers, monkeypatch)
            assert await hub._deliveries[peers[1][1]].last_receipt
            async with lifecycle.operation():
                assert await hub.send(peers[0][1], {'type': 'character_deleted', 'id': 'queued-before-failed-switch'})
            owned = [d.task for d in hub._deliveries.values()]
            entered = asyncio.Event()
            async def hung_close(**kwargs):
                entered.set()
                await asyncio.Event().wait()
            monkeypatch.setattr(peers[0][1], 'close', hung_close)
            responses = []
            body_sent = False
            async def receive():
                nonlocal body_sent
                if not body_sent:
                    body_sent = True
                    return {'type': 'http.request', 'body': b'{}', 'more_body': False}
                await asyncio.Event().wait()
            async def send(message):
                responses.append(message)
            with sqlite3.connect(database) as db:
                before = list(db.iterdump())
            task = asyncio.create_task(main.app(scope_for('/api/campaigns/b/select', headers, method='POST'), receive, send))
            await asyncio.wait_for(entered.wait(), 2)
            assert stopped.is_set() and delivery.retired and not hub.connections()
            if cancel:
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await task
            else:
                await task
                assert next(m['status'] for m in responses if m['type'] == 'http.response.start') == 409
            results = await asyncio.wait_for(asyncio.gather(*owned, return_exceptions=True), 3)
            assert all(task.done() for task in owned)
            assert all(result is None or isinstance(result, asyncio.CancelledError) for result in results)
            assert not hub._deliveries and not lifecycle.blocked()
            assert not any(m.get('id') == 'queued-before-failed-switch' for m in sent)
            async with main.projection_session() as db:
                assert await campaign_context.active_pair(db) == ('a', 7)
                assert await campaign_context.current(db, peers[1][2], scene_id='sa')
            with pytest.raises(WebSocketDisconnect):
                await main.handle_raw(peers[1][1], 'sa', peers[1][2], json.dumps({
                    'id': str(uuid4()), 'name': 'scene.update', 'payload': {'name': 'retired must not write'}}))
            with sqlite3.connect(database) as db:
                assert list(db.iterdump()) == before
        client.portal.call(check)


def test_initial_send_timeout_closes_transport_after_reaping_its_writer(worlds, monkeypatch):
    client, tokens, _ = worlds
    headers = game_headers(client, tokens['a'])
    entered, stopped, closed = client.portal.call(asyncio.Event), client.portal.call(asyncio.Event), client.portal.call(asyncio.Event)
    original_prepare = hub.prepare
    captured = []

    def prepare(sid, peer, actor):
        delivery = original_prepare(sid, peer, actor)
        captured.append(delivery)
        original_send, original_close = peer.send_json, peer.close
        async def stalled(message, **kwargs):
            if message['type'] == 'snapshot':
                entered.set()
                try:
                    await asyncio.Event().wait()
                finally:
                    stopped.set()
            await original_send(message, **kwargs)
        async def observed_close(**kwargs):
            closed.set()
            await original_close(**kwargs)
        monkeypatch.setattr(peer, 'send_json', stalled)
        monkeypatch.setattr(peer, 'close', observed_close)
        return delivery

    async def held_retirement(peer):
        # Force the handler to reap the writer before its owned close runs.
        # This models admission contention in cleanup, with no DB lock held.
        await asyncio.Event().wait()

    monkeypatch.setattr(hub, 'prepare', prepare)
    monkeypatch.setattr(hub, 'on_retire', held_retirement)
    with client.websocket_connect('/ws/scene/sa?campaign_id=a&generation=7', headers=headers) as ws:
        async def check():
            await asyncio.wait_for(entered.wait(), 2)
            try:
                await asyncio.wait_for(closed.wait(), 8)
            except TimeoutError:
                raise AssertionError('reaping the initial writer must not discard its required physical close') from None
            assert stopped.is_set() and captured[0].task.done()
            assert not hub._deliveries and not hub.connections()
        client.portal.call(check)
        from starlette.websockets import WebSocketDisconnect
        with pytest.raises(WebSocketDisconnect) as result:
            ws.receive_json()
        assert result.value.code == 1011
