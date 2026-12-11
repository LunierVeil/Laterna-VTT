"""Reviewed-head bootstrap races: real sessions, dispatcher and deterministic barriers."""

import asyncio
import json
import sqlite3
from contextlib import contextmanager

import pytest

from app import campaign_lifecycle as lifecycle, main, ws_delivery
from app.hub import hub
from app.models import AuthSession, Token
from .test_campaign_isolation import worlds, game_headers, owner_headers, select  # noqa: F401


URL = '/ws/scene/sa?campaign_id=a&generation=7'


def player_session(client):
    async def seed():
        async with lifecycle.operation():
            async with main.SessionLocal() as db:
                campaign = await main.get_campaign(db)
                player = await main.auth.create_user(db, campaign, 'Bootstrap player', 'player-test-password', is_gm=False)
                token = await main.auth.create_session(db, player)
                (await db.get(Token, 'token-a')).owner_id = player.id
                await lifecycle.commit(db)
                return token, player.id
    return client.portal.call(seed)


@contextmanager
def paused_bootstrap(worlds, monkeypatch, phase):
    client, tokens, database = worlds
    token, player_id = player_session(client)
    headers = game_headers(client, token)
    with client.websocket_connect(URL, headers=game_headers(client, tokens['a'])) as gm:
        for _ in range(3):
            gm.receive_json()
        entered, release = client.portal.call(asyncio.Event), client.portal.call(asyncio.Event)
        captured = []
        if phase == 'capture':
            original = main.send_initial
            async def held(ws, sid, actor, message, **kwargs):
                if actor.id == player_id and message['type'] == 'snapshot' and not captured:
                    captured.append(message)
                    entered.set()
                    await release.wait()  # Outside admission: another real producer can commit.
                return await original(ws, sid, actor, message, **kwargs)
            monkeypatch.setattr(main, 'send_initial', held)
        else:
            original_run, original_send = ws_delivery.Delivery.run, hub.send
            async def held_writer(delivery):
                if delivery.actor.id == player_id:
                    await release.wait()  # Before acquiring writer admission, not inside its guard.
                await original_run(delivery)
            async def observed(ws, message, **kwargs):
                accepted = await original_send(ws, message, **kwargs)
                if kwargs.get('actor') and kwargs['actor'].id == player_id and message['type'] == 'snapshot':
                    captured.append(message)
                    entered.set()
                return accepted
            monkeypatch.setattr(ws_delivery.Delivery, 'run', held_writer)
            monkeypatch.setattr(hub, 'send', observed)
        with client.websocket_connect(URL, headers=headers) as player:
            async def ready():
                await asyncio.wait_for(entered.wait(), 2)
                assert len(hub.connections()) == 1
                assert hub.users() == ['GM'], 'initializing must not create ghost presence'
                return next(p for p in hub.connections() if p[2].is_gm)
            peer = client.portal.call(ready)
            try:
                yield client, gm, player, peer, release, captured, headers, database
            finally:
                client.portal.call(release.set)


def command(ws, cid, name, payload):
    ws.send_json({'id': cid, 'name': name, 'payload': payload})
    while True:
        message = ws.receive_json()
        if message.get('cmd_id') == cid:
            return message


@pytest.mark.parametrize('phase', ['capture', 'writer'])
def test_same_scene_mutation_recaptures_bootstrap_without_redirect_or_event_replay(worlds, monkeypatch, phase):
    with paused_bootstrap(worlds, monkeypatch, phase) as (client, gm, player, _, release, captured, headers, database):
        event = command(gm, 'b1', 'token.add', {'x': 35, 'y': 105})
        assert event['type'] == 'event' and event['seq'] == 18
        # Mirrors the original raw smoke: b2 is sent before awaiting bootstrap.
        player.send_json({'id': 'b2', 'name': 'token.add', 'payload': {'x': 35, 'y': 105}})
        client.portal.call(release.set)
        first = player.receive_json()
        if first['type'] == 'campaign':
            from starlette.websockets import WebSocketDisconnect
            with pytest.raises(WebSocketDisconnect) as closed:
                player.receive_json()
            pytest.fail(f'same-scene bootstrap falsely redirected, close={closed.value.code}')
        assert first['type'] == 'snapshot', 'same-scene mutation must not cause campaign redirect/close 4000'
        assert first['seq'] == 18 and captured[0]['seq'] == 17
        frames = [first]
        while frames[-1].get('cmd_id') != 'b2':
            frames.append(player.receive_json())
        assert frames[1]['type'] == 'campaign' and frames[2]['type'] == 'presence'
        assert not any(m.get('cmd_id') == 'b1' for m in frames), 'recaptured state must not be replayed as an event'
        assert frames[-1]['seq'] == 19
        assert first['scene']['tokens'] == [t for t in client.get('/api/scenes/sa', headers=headers).json()['tokens']
                                            if t['id'] != frames[-1]['payload']['token']['id']]
        assert not any(m['type'] == 'auth_required' for m in frames)
        with sqlite3.connect(database) as db:
            assert db.execute("SELECT seq FROM scenes WHERE id='sa'").fetchone() == (19,)


@pytest.mark.parametrize('phase', ['capture', 'writer'])
def test_recapture_chat_cut_has_no_loss_duplicates_or_reordering(worlds, monkeypatch, phase):
    with paused_bootstrap(worlds, monkeypatch, phase) as (client, gm, player, peer, release, _, _, database):
        original = main.send_initial
        campaign_entered, campaign_release = client.portal.call(asyncio.Event), client.portal.call(asyncio.Event)
        async def held_campaign(ws, sid, actor, message, **kwargs):
            if not actor.is_gm and message['type'] == 'campaign':
                campaign_entered.set()
                await campaign_release.wait()
            return await original(ws, sid, actor, message, **kwargs)
        monkeypatch.setattr(main, 'send_initial', held_campaign)
        async def say(text):
            await main.handle_raw(peer[1], 'sa', peer[2], json.dumps({'id': text, 'name': 'chat.say', 'payload': {'text': text}}))
        client.portal.call(say, 'before recapture 1')
        command(gm, 'change', 'token.add', {'x': 35, 'y': 105})
        client.portal.call(say, 'before recapture 2')
        client.portal.call(release.set)
        try:
            snapshot = player.receive_json()
            assert snapshot['type'] == 'snapshot' and snapshot['seq'] == 18
            client.portal.call(asyncio.wait_for, campaign_entered.wait(), 2)
            client.portal.call(say, 'after recapture')
        finally:
            client.portal.call(campaign_release.set)
        frames = []
        while not frames or frames[-1]['type'] != 'presence':
            frames.append(player.receive_json())
        assert [m['type'] for m in frames] == ['campaign', 'chat', 'presence']
        messages = snapshot['scene']['messages'] + [m['message'] for m in frames if m['type'] == 'chat']
        assert [m['text'] for m in messages] == ['before recapture 1', 'before recapture 2', 'after recapture']
        assert len({m['id'] for m in messages}) == 3
        with sqlite3.connect(database) as db:
            assert db.execute('SELECT count(*) FROM messages').fetchone() == (3,)


def test_raw_two_socket_combat_sequence_survives_bootstrap_mutation(worlds, monkeypatch):
    with paused_bootstrap(worlds, monkeypatch, 'capture') as (client, gm, player, _, release, _, _, _):
        gm_token = command(gm, 'b1', 'token.add', {'x': 35, 'y': 105})['payload']['token']['id']
        player.send_json({'id': 'b2', 'name': 'token.add', 'payload': {'x': 35, 'y': 105}})
        client.portal.call(release.set)
        while True:
            message = player.receive_json()
            if message.get('cmd_id') == 'b2':
                player_token = message['payload']['token']['id']
                break
        gm_entry = command(gm, 'b3', 'combat.add', {'token_id': gm_token})['payload']['combat']['entries'][0]['id']
        assert command(player, 'b4', 'combat.add', {'token_id': gm_token})['type'] == 'error'
        assert command(player, 'b5-denied', 'combat.add', {'token_id': player_token})['type'] == 'error'
        event = command(gm, 'b5', 'combat.add', {'token_id': player_token})
        entries = {e['token_id']: e['id'] for e in event['payload']['combat']['entries']}
        # Experimental own-only vision can hide the GM entry from the player.
        # Its ID is known from the GM's actual authoritative response.
        entries[gm_token] = gm_entry
        command(gm, 'b6', 'combat.set', {'entry_id': entries[gm_token], 'init': 20})
        assert command(player, 'b7-denied', 'combat.roll', {'entry_id': entries[player_token], 'bonus': -15})['type'] == 'error'
        command(gm, 'b7', 'combat.roll', {'entry_id': entries[player_token], 'bonus': -15})
        assert command(player, 'b8', 'combat.set', {'entry_id': entries[gm_token], 'init': 1})['type'] == 'error'
        assert command(gm, 'b9', 'combat.next', {})['payload']['combat']['current'] == entries[gm_token]
        assert command(player, 'b10', 'combat.next', {})['type'] == 'error'
        assert command(gm, 'b11', 'combat.next', {})['payload']['combat']['current'] == entries[player_token]
        assert command(player, 'b12-denied', 'combat.next', {})['type'] == 'error'
        assert command(gm, 'b12', 'combat.next', {})['payload']['combat']['round'] == 2
        command(gm, 'b13', 'combat.end', {})
        for index, token in enumerate((gm_token, player_token)):
            assert command(gm, f'b14{index}', 'token.remove', {'id': token})['type'] == 'event'
        assert len(client.portal.call(hub.connections)) == 2


def test_recapture_budget_exhaustion_is_read_only_resync_and_reaps_owned_writer(worlds, monkeypatch):
    from starlette.websockets import WebSocketDisconnect
    client = worlds[0]
    writer_release, queued = client.portal.call(asyncio.Event), client.portal.call(asyncio.Event)
    original_run, original_send = ws_delivery.Delivery.run, hub.send
    observed = []
    async def held_writer(delivery):
        if not delivery.actor.is_gm:
            await writer_release.wait()
        await original_run(delivery)
    async def initial_queued(ws, message, **kwargs):
        accepted = await original_send(ws, message, **kwargs)
        if kwargs.get('actor') and not kwargs['actor'].is_gm and message['type'] == 'snapshot':
            observed.append(hub._deliveries[ws])
            queued.set()
        return accepted
    monkeypatch.setattr(ws_delivery.Delivery, 'run', held_writer)
    monkeypatch.setattr(hub, 'send', initial_queued)
    # Exercise the real cap with two separate mutations, not a timeout/sleep.
    monkeypatch.setattr(ws_delivery, 'BOOTSTRAP_RECAPTURES', 1)
    with paused_bootstrap(worlds, monkeypatch, 'capture') as (client, gm, player, _, release, _, headers, database):
        command(gm, 'capture-cut', 'token.add', {'x': 35, 'y': 105})
        client.portal.call(release.set)
        client.portal.call(asyncio.wait_for, queued.wait(), 2)
        assert observed[0].bootstrap_recaptures == 1
        command(gm, 'writer-cut', 'token.add', {'x': 105, 'y': 105})
        client.portal.call(writer_release.set)
        with pytest.raises(WebSocketDisconnect) as closed:
            player.receive_json()
        assert closed.value.code == 1013, 'read-only resync, never auth_required or fictitious scene redirect'
        delivery = observed[0]
        client.portal.call(asyncio.wait_for, delivery.task, 2)
        assert delivery.retired and delivery.ws not in hub._deliveries
        assert delivery.current is None and delivery.sending is None and delivery.bytes == 0
        assert client.get('/api/characters', headers=headers).status_code == 200
        with sqlite3.connect(database) as db:
            assert db.execute("SELECT seq FROM scenes WHERE id='sa'").fetchone() == (19,)
        with client.websocket_connect(URL, headers=headers) as fresh:
            assert [fresh.receive_json()['type'] for _ in range(3)] == ['snapshot', 'campaign', 'presence']


def test_fresh_initial_campaign_absorbs_earlier_provisional_metadata(worlds, monkeypatch):
    with paused_bootstrap(worlds, monkeypatch, 'capture') as (client, gm, player, _, release, _, _, _):
        original = main.send_initial
        entered, proceed = client.portal.call(asyncio.Event), client.portal.call(asyncio.Event)
        async def held_view(ws, sid, actor, message, **kwargs):
            if not actor.is_gm and message['type'] == 'campaign':
                entered.set()
                await proceed.wait()
            return await original(ws, sid, actor, message, **kwargs)
        monkeypatch.setattr(main, 'send_initial', held_view)
        client.portal.call(release.set)
        assert player.receive_json()['type'] == 'snapshot'
        client.portal.call(asyncio.wait_for, entered.wait(), 2)
        try:
            command(gm, 'name-1', 'scene.rename', {'id': 'sa', 'name': 'Earlier metadata'})
            command(gm, 'name-2', 'scene.rename', {'id': 'sa', 'name': 'Latest metadata'})
        finally:
            client.portal.call(proceed.set)
        frames = []
        while not frames or frames[-1]['type'] != 'presence':
            frames.append(player.receive_json())
        assert [m['type'] for m in frames] == ['campaign', 'presence']
        assert frames[0]['active_scene_name'] == 'Latest metadata'
        assert 'Earlier metadata' not in json.dumps(frames)


@pytest.mark.parametrize('phase', ['capture', 'writer'])
@pytest.mark.parametrize('change', ['switch', 'aba', 'logout', 'revoke', 'retire'])
def test_bootstrap_recapture_cannot_revive_revoked_or_rebound_session(worlds, monkeypatch, change, phase):
    from starlette.websockets import WebSocketDisconnect
    client = worlds[0]
    owner = owner_headers(client) if change in {'switch', 'aba'} else None
    with paused_bootstrap(worlds, monkeypatch, phase) as (client, gm, player, _, release, _, headers, _):
        command(gm, 'stale', 'token.add', {'x': 35, 'y': 105})
        if owner:
            assert select(client, owner, 'b', 'a', 7).status_code == 200
            if change == 'aba':
                assert select(client, owner, 'a', 'b', 8).status_code == 200
        elif change == 'logout':
            assert client.post('/api/logout', headers=headers).status_code == 200
        elif change == 'retire':
            async def retire():
                delivery = next(d for d in hub._deliveries.values() if not d.actor.is_gm)
                actor = delivery.actor
                hub.leave('sa', delivery.ws)
                await hub.finish(delivery.ws)
                async with main.projection_session() as db:
                    assert await main.context_current(db, actor, scene_id='sa'), 'retirement never revokes healthy cookies'
            client.portal.call(retire)
        else:
            async def revoke():
                async with lifecycle.operation():
                    async with main.SessionLocal() as db:
                        player_id = next(d.actor.id for d in hub._deliveries.values() if not d.actor.is_gm)
                        await db.execute(AuthSession.__table__.delete().where(AuthSession.user_id == player_id))
                        await lifecycle.commit(db)
            client.portal.call(revoke)
        client.portal.call(release.set)
        frames = []
        with pytest.raises(WebSocketDisconnect):
            while True:
                frames.append(player.receive_json())
        assert not any(m['type'] in {'snapshot', 'event', 'character', 'campaign'} for m in frames)
        assert 'Bootstrap player' not in client.portal.call(hub.users)
        assert not any(not a.is_gm for _, _, a in client.portal.call(hub.connections))
