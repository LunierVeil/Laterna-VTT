"""PB-20 campaign integration on synthetic SQLite and real command transport."""
import json
import asyncio
import subprocess
import sys

import pytest

from .test_handlers import client, gm, sockets, run, recv_until, session_headers
from app.bestiary.catalog import load_catalog
from app.bestiary.campaign_npc import mob_from_srd
from app import sheet_data


@pytest.fixture(scope='module')
def scene_id(client, gm):
    return client.get('/api/campaign', headers=gm).json()['active_scene_id']


@pytest.fixture(scope='module')
def player(client, gm, scene_id):
    with client.websocket_connect(f'/ws/scene/{scene_id}', headers=gm) as ws:
        ws.receive_json()
        token = run(ws, 'pb20-invite', 'invite.create', {})['payload']['token']
        recv_until(ws, lambda m: m.get('type') == 'campaign')
    response = client.post('/api/invite/accept', json={'token':token, 'name':'PB20 Player', 'password':'playerpass1'})
    id_ = response.json()['id']
    return {'id':id_, 'headers':session_headers(client, response)}


def test_catalog_is_authenticated_and_gm_only(client, gm, player):
    assert client.get('/api/bestiary').status_code == 401
    assert client.get('/api/bestiary', headers=player['headers']).status_code == 403
    response = client.get('/api/bestiary', headers=gm)
    assert response.status_code == 200
    assert response.headers.get('cache-control') == 'private, no-store'
    assert 'cookie' in (response.headers.get('vary') or '').lower()
    assert len(response.json()['templates']) == 58
    assert response.json()['manifest'] == load_catalog().manifest.model_dump(mode='json')
    assert client.get('/api/bestiary', headers={**gm, 'X-Laterna-Campaign-Id':'foreign'}).status_code == 409
    assert client.get('/api/bestiary', headers={**gm, 'X-Laterna-Campaign-Generation':'999999'}).status_code == 409
    from .http_client import RawTestClient
    assert RawTestClient.request(client, 'GET', '/api/bestiary', headers={'cookie': gm['cookie']}).status_code == 428


def test_srd_creation_independence_archive_acl_and_hp(client, gm, player, sockets, scene_id):
    g, p = sockets
    catalog_before = load_catalog().model_dump(mode='json')
    ids, tokens = [], []
    try:
        assert run(p, 'srd-denied', 'character.from_srd', {'template_id': 'srd51:goblin', 'is_gm': True})['type'] == 'error'
        for bad in (None, {}, 2, '', 'srd51:' + 'x' * 100, 'srd51:missing'):
            assert run(g, 'srd-bad', 'character.from_srd', {'template_id': bad})['type'] == 'error'
        for i in range(2):
            result = run(g, f'srd-create-{i}', 'character.from_srd', {
                'template_id': 'srd51:goblin', 'campaign_id': 'untrusted', 'owner_id': player['id'],
            })
            assert result['type'] == 'reply', result
            c = result['payload']['character']
            ids.append(c['id'])
            recv_until(g, lambda m: m.get('type') == 'character' and m['character']['id'] == c['id'])
            assert c['system'] == 'mob'
            assert c['owner_id'] != player['id']
            assert c['data']['hp']['max'] == 7
            assert c['data']['actions'][0]['id']
            archive = c['data']['srd_import']
            assert archive['snapshot']['statblock'] == load_catalog().get('srd51:goblin').statblock.model_dump(mode='json')
            assert archive['manifest'] == catalog_before['manifest']
            assert archive['catalog_schema_version'] == 1
            assert archive['snapshot']['id'] != c['id']
        assert ids[0] != ids[1]
        rows = client.get('/api/characters', headers=gm).json()
        first, second = [next(c for c in rows if c['id'] == id_) for id_ in ids]
        assert first['data']['srd_import']['snapshot']['id'] != second['data']['srd_import']['snapshot']['id']
        assert run(p, 'srd-read-denied', 'character.copy', {'id': ids[0]})['type'] == 'error'
        for name, extra in [
            ('character.update', {'name': 'Hacked', 'set': {'hp.max': 1}}),
            ('character.list', {'path': 'actions', 'op': 'remove', 'item_id': first['data']['actions'][0]['id']}),
            ('character.counter', {'path': 'hp.max', 'delta': -1}),
            ('character.delete', {}),
        ]:
            assert run(p, 'srd-player-denied', name, {'id': ids[0], **extra})['type'] == 'error'
        assert run(p, 'srd-token-denied', 'token.add', {'character_id': ids[0], 'x': 70, 'y': 70})['type'] == 'error'
        assert not any(c['id'] in ids for c in client.get('/api/characters', headers=player['headers']).json())
        p.send_json({'name':'chat.say','payload':{'text':'PB20 publication barrier'}})
        for _ in range(50):
            message = p.receive_json()
            assert message.get('type') != 'character', 'private SRD copy reached player WS'
            if message.get('type') == 'chat' and message['message']['text'] == 'PB20 publication barrier':
                break
        else:
            raise AssertionError('publication barrier was not delivered')
        for i, hp in enumerate((2, 5, 7)):
            t = run(g, f'srd-token-{i}', 'token.add', {'character_id': ids[0], 'x': 70 * (i + 1), 'y': 70})['payload']['token']
            tokens.append(t['id'])
            assert t['hp'] == 7
            run(g, f'srd-hp-{i}', 'token.update', {'id': t['id'], 'hp': hp})
        actions = first['data']['actions']
        actions[0]['title'] = 'Homebrew attack'
        g.send_json({'name': 'character.update', 'payload': {'id': ids[0], 'name': 'Homebrew', 'set': {'actions': actions, 'hp.max': 9, 'legacy_unknown': {'nested': None}}}})
        saved = recv_until(g, lambda m: m.get('type') == 'character' and m['character']['id'] == ids[0])['character']
        assert saved['data']['actions'][0]['id'] == first['data']['actions'][0]['id']
        assert saved['data']['srd_import'] == first['data']['srd_import']
        for name, payload in [
            ('character.update', {'set': {'srd_import': {}}}),
            ('character.update', {'set': {'srd_import.snapshot.id': 'forged'}}),
            ('character.update', {'name': 'MustNotApply', 'set': {'hp.max': 99, 'srd_import.manifest.id': 'forged'}}),
            ('character.list', {'path': 'srd_import.snapshot.statblock.actions', 'op': 'add', 'item': {'label': 'x'}}),
            ('character.list', {'path': 'srd_import.snapshot.statblock.actions', 'op': 'remove', 'item_id': 'x'}),
            ('character.counter', {'path': 'srd_import.catalog_schema_version', 'delta': 1}),
        ]:
            assert run(g, 'srd-archive-denied', name, {'id': ids[0], **payload})['type'] == 'error'
        rows = client.get('/api/characters', headers=gm).json()
        assert next(c for c in rows if c['id'] == ids[1]) == second
        assert next(c for c in rows if c['id'] == ids[0]) == saved
        scene = client.get(f'/api/scenes/{scene_id}', headers=gm).json()
        assert {t['id']: t['hp'] for t in scene['tokens'] if t['id'] in tokens} == dict(zip(tokens, (2, 5, 7)))
        player_scene = client.get(f'/api/scenes/{scene_id}', headers=player['headers']).json()
        assert all(t['hp'] is None for t in player_scene['tokens'] if t['id'] in tokens)
        # Full archive retained when copying an already edited sheet.
        copied = run(g, 'srd-copy', 'character.copy', {'id': ids[0]})['payload']['character']
        ids.append(copied['id'])
        assert copied['data']['actions'] == saved['data']['actions']
        assert copied['data']['legacy_unknown'] == {'nested': None}
        assert copied['data']['srd_import']['snapshot']['id'] != saved['data']['srd_import']['snapshot']['id']
        assert copied['data']['srd_import']['snapshot']['statblock'] == saved['data']['srd_import']['snapshot']['statblock']
        assert load_catalog().model_dump(mode='json') == catalog_before
    finally:
        for i, id_ in enumerate(tokens):
            run(g, f'srd-clean-token-{i}', 'token.remove', {'id': id_})
        for id_ in ids:
            g.send_json({'name': 'character.delete', 'payload': {'id': id_}})
            recv_until(g, lambda m: m.get('type') == 'character_deleted' and m['id'] == id_)


@pytest.mark.parametrize('template', load_catalog().templates, ids=lambda t: t.id)
def test_every_template_materializes_losslessly_into_existing_sheet(template):
    name, data = mob_from_srd(template.id, 'sheet-id')
    s = template.statblock
    assert name == s.name
    assert data['srd_import']['snapshot']['statblock'] == s.model_dump(mode='json')
    assert data['hp']['max'] == s.hit_points
    assert data['cr'] == s.challenge_rating and data['xp'] == s.xp
    assert data['abilities'] == {k: {'score': v['score']} for k, v in s.abilities.model_dump().items()}
    assert data['srd_import']['snapshot']['statblock']['abilities'] == s.abilities.model_dump(mode='json')
    assert data['speed'] == s.movement
    card_ids = []
    for source, target in [('traits','traits'), ('actions','actions'), ('bonus_actions','bonusActions'),
                           ('reactions','reactions'), ('legendary_actions','legendaryActions')]:
        cards = data.get(target, [])
        assert [c['title'] for c in cards] == [c.label for c in getattr(s, source)]
        text = ['\n'.join(''.join(n['text'] for n in p.get('content', [])) for p in c['doc']['content']) for c in cards]
        assert text == [c.text for c in getattr(s, source)]
        card_ids.extend(c['id'] for c in cards)
    assert len(card_ids) == len(set(card_ids))
    sheet_data.check_value(data)
    assert json.loads(sheet_data.dump(data)) == data


def test_foreign_campaign_denied_and_fresh_process_reads_complete_snapshot(tmp_path):
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
    from app.db import Base
    from app.models import Campaign, User
    from app.roles import Actor
    from app import handlers
    from app.command_support import CommandError, _linked_character
    path = tmp_path / 'synthetic.sqlite'

    async def create():
        engine = create_async_engine(f'sqlite+aiosqlite:///{path}')
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            async with async_sessionmaker(engine, expire_on_commit=False)() as db:
                a, b = Campaign(id='a', name='A'), Campaign(id='b', name='B')
                db.add_all([a, b, User(id='gm-a',campaign_id='a',name='A',is_gm=True,password_hash='synthetic'),
                            User(id='gm-b',campaign_id='b',name='B',is_gm=True,password_hash='synthetic')])
                await db.flush()
                _, payload = await handlers.character_from_srd(db, a, Actor('gm-a','A',True), {'template_id':'srd51:ancient-red-dragon'})
                sheet = payload['character']
                await db.commit()
                for handler, extra in [
                    (handlers.character_update, {'set':{'hp.max':1}}),
                    (handlers.character_list, {'path':'actions','op':'remove','item_id':sheet['data']['actions'][0]['id']}),
                    (handlers.character_counter, {'path':'hp.max','delta':-1}),
                    (handlers.character_copy, {}), (handlers.character_delete, {}),
                ]:
                    with pytest.raises(CommandError, match='нет такого персонажа'):
                        await handler(db, b, Actor('gm-b','B',True), {'id':sheet['id'], **extra})
                with pytest.raises(CommandError, match='нет такого персонажа'):
                    await _linked_character(db, b.id, Actor('gm-b','B',True), sheet['id'])
                return sheet
        finally:
            await engine.dispose()

    sheet = asyncio.run(create())
    # No live engine, identity map or in-memory catalog participates in the read.
    script = "import sqlite3,json,sys; c=sqlite3.connect(sys.argv[1]); print(c.execute('SELECT data_json FROM characters WHERE id=?',(sys.argv[2],)).fetchone()[0]); c.close()"
    result = subprocess.run([sys.executable, '-c', script, str(path), sheet['id']], check=True, text=True, capture_output=True)
    assert json.loads(result.stdout) == sheet['data']


def test_character_copy_rejects_malformed_srd_import_with_command_error(tmp_path):
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
    from app.db import Base
    from app.models import Campaign, Character, User
    from app.roles import Actor
    from app import handlers
    from app.command_support import CommandError
    path = tmp_path / 'malformed.sqlite'

    async def check():
        engine = create_async_engine(f'sqlite+aiosqlite:///{path}')
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            async with async_sessionmaker(engine, expire_on_commit=False)() as db:
                c = Campaign(id='c1', name='C1')
                db.add_all([c, User(id='gm1', campaign_id='c1', name='GM', is_gm=True, password_hash='synthetic')])
                for idx, raw in enumerate(('{"srd_import":{}}', '{"srd_import":{"snapshot":null}}', '{"srd_import":"bad"}')):
                    db.add(Character(id=f'bad-{idx}', campaign_id='c1', owner_id='gm1', name=f'Bad {idx}', system='mob', data_json=raw))
                await db.flush()
                for idx in range(3):
                    with pytest.raises(CommandError, match='повреждён исходник SRD'):
                        await handlers.character_copy(db, c, Actor('gm1', 'GM', True), {'id': f'bad-{idx}'})
        finally:
            await engine.dispose()

    asyncio.run(check())


def test_character_copy_long_names_digit_transitions_and_srd_independence(tmp_path):
    from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker
    from app.db import Base
    from app.models import Campaign, Character, User
    from app.roles import Actor
    from app import handlers

    # Unit checks for normal names, max length, trailing spaces at cut, and 9->10 / 99->100 transitions.
    assert handlers._copy_character_name('Goblin', {'Goblin'}) == 'Goblin 2'
    assert handlers._copy_character_name('Goblin 2', {'Goblin', 'Goblin 2'}) == 'Goblin 3'
    long_base = 'A' * 200
    existing = {long_base}
    generated = []
    for _ in range(105):
        candidate = handlers._copy_character_name(long_base, existing)
        assert len(candidate) <= 200
        assert candidate not in existing
        existing.add(candidate)
        generated.append(candidate)
    assert generated[0] == f'{"A" * 198} 2'
    assert generated[7] == f'{"A" * 198} 9'
    assert generated[8] == f'{"A" * 197} 10'
    assert generated[97] == f'{"A" * 197} 99'
    assert generated[98] == f'{"A" * 196} 100'
    spaced = 'B' * 197 + '  Z'
    assert handlers._copy_character_name(spaced, {spaced}) == f'{"B" * 197} 2'

    # End-to-end DB check on a 200-char SRD mob copy across 9->10 transition.
    path = tmp_path / 'copy_names.sqlite'

    async def run_db():
        engine = create_async_engine(f'sqlite+aiosqlite:///{path}')
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            async with async_sessionmaker(engine, expire_on_commit=False)() as db:
                c = Campaign(id='c1', name='C1')
                actor = Actor('gm1', 'GM', True)
                db.add_all([c, User(id='gm1', campaign_id='c1', name='GM', is_gm=True, password_hash='synthetic')])
                await db.flush()
                _, created = await handlers.character_from_srd(db, c, actor, {'template_id': 'srd51:goblin'})
                orig = created['character']
                _, renamed = await handlers.character_update(db, c, actor, {'id': orig['id'], 'name': long_base})
                assert len(renamed['character']['name']) == 200
                copies = []
                for _ in range(10):
                    _, copied = await handlers.character_copy(db, c, actor, {'id': orig['id']})
                    copies.append(copied['character'])
                names = [ch['name'] for ch in copies]
                assert len(names) == len(set(names)) == 10
                assert all(len(n) <= 200 for n in names)
                assert names[0].endswith(' 2') and names[7].endswith(' 9') and names[8].endswith(' 10') and names[9].endswith(' 11')
                snap_ids = {orig['data']['srd_import']['snapshot']['id'], *(ch['data']['srd_import']['snapshot']['id'] for ch in copies)}
                assert len(snap_ids) == 11
                assert len({orig['id'], *(ch['id'] for ch in copies)}) == 11
                assert all(ch['data']['srd_import']['snapshot']['statblock'] == orig['data']['srd_import']['snapshot']['statblock'] for ch in copies)
        finally:
            await engine.dispose()

    asyncio.run(run_db())
