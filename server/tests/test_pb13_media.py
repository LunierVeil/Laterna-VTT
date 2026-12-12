"""PB-13 real HTTP/WS media lifecycle, isolated fixture data only."""
from io import BytesIO
from PIL import Image
import pytest
from app import config
from .test_gameplay_permissions_b2 import client,setup,ask,restore_campaign_toggles
from .test_access_policy_b1 import _ws_send
from .test_pb12b2_correction01 import drain


def upload(client,headers):
    out=BytesIO();Image.new('RGB',(800,600),'#bada55').save(out,'PNG')
    result=client.post('/api/uploads',headers=headers,content=out.getvalue())
    assert result.status_code==200
    return result.json()['url'],out.getvalue()


@pytest.mark.parametrize('variant',['thumbnail','preview'])
def test_protected_derivative_pending_and_committed_revoke(client,variant):
    gm,gid,sid,player,uid=setup(client)
    url,original=upload(client,gm);name=url.rsplit('/',1)[1]
    path=f'/api/media/{name}/{variant}'
    assert client.get(path,headers=gm).status_code==200
    assert client.get(path,headers=player).status_code==404
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as ws:
        ws.receive_json();ws.receive_json()
        cid=_ws_send(ws,'character.create',{'name':'PB13','data':{}})['payload']['character']['id']
        assert _ws_send(ws,'character.update',{'id':cid,'set':{'portrait':url}})['type']=='character'
        assert ask(ws,'acl.set',{'object_kind':'character','object_id':cid,'mode':'all'})['type']=='reply'
        drain(client)
        assert client.get(path,headers=player).status_code==200
        assert ask(ws,'acl.set',{'object_kind':'character','object_id':cid,'mode':'gm_only'})['type']=='reply'
        drain(client)
        assert client.get(path,headers=player).status_code==404
        assert (config.UPLOAD_DIR/name).read_bytes()==original


def test_commit_detach_consumes_pending_without_ttl_expiry(client):
    gm,gid,sid,player,uid=setup(client)
    url,_=upload(client,player)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as ws:
        ws.receive_json();ws.receive_json()
        cid=_ws_send(ws,'character.create',{'name':'PB13 owner'})['payload']['character']['id']
        assert _ws_send(ws,'character.update',{'id':cid,'set':{'portrait':url}})['type']=='character'
        assert client.get(url,headers=player).status_code==200
        assert _ws_send(ws,'character.update',{'id':cid,'set':{'portrait':None}})['type']=='character'
        assert client.get(url,headers=player).status_code==404
        assert (config.UPLOAD_DIR/url.rsplit('/',1)[1]).exists()


@pytest.mark.parametrize('representation',['original','thumbnail','preview'])
@pytest.mark.parametrize('phase',['headers','chunk'])
def test_expiry_rechecked_before_headers_and_every_chunk(client,monkeypatch,representation,phase):
    from datetime import datetime,timedelta,timezone
    from starlette.responses import FileResponse
    from app import access_policy as policy
    gm,gid,sid,player,uid=setup(client)
    now=datetime.now(timezone.utc);clock=[now]
    monkeypatch.setattr(policy,'_now_utc',lambda:clock[0])
    url,_=upload(client,gm);name=url.rsplit('/',1)[1]
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as ws:
        ws.receive_json();ws.receive_json()
        cid=_ws_send(ws,'character.create',{'name':'PB13 expiring'})['payload']['character']['id']
        _ws_send(ws,'character.update',{'id':cid,'set':{'portrait':url}})
        assert ask(ws,'grant.create',{'user_id':uid,'grant_kind':'object_temp','target_kind':'character','target_id':cid,'expires_in_seconds':60})['type']=='reply'
        drain(client)
    path=url if representation=='original' else f'/api/media/{name}/{representation}'
    assert client.get(path,headers=player).status_code==200 # also populate cache
    original=FileResponse.__call__;delivered=[];armed=True
    async def delayed(self,scope,receive,send):
        async def checked(msg):
            nonlocal armed
            if scope['path']==path:
                if armed and ((phase=='headers' and msg['type']=='http.response.start') or
                              (phase=='chunk' and msg['type']=='http.response.body' and delivered)):
                    armed=False;clock[0]=now+timedelta(seconds=61)
                await send(msg)
                if msg['type']=='http.response.body':delivered.append(msg.get('body',b''))
            else:await send(msg)
        return await original(self,scope,receive,checked)
    monkeypatch.setattr(FileResponse,'chunk_size',16)
    monkeypatch.setattr(FileResponse,'__call__',delayed)
    if phase=='headers':
        result=client.get(path,headers=player)
        assert result.status_code==404
        assert not result.content.startswith((b'RIFF',b'\x89PNG'))
    else:
        with pytest.raises(ConnectionError,match='Authorization revoked'):
            client.get(path,headers=player)
        assert len(delivered)==1 and len(delivered[0])==16


@pytest.mark.parametrize('phase',['headers','chunk'])
def test_scene_preview_rechecks_exact_background_source(client,monkeypatch,phase):
    from starlette.responses import FileResponse
    from app import db as persistence
    from app.models import Scene
    gm,gid,sid,player,uid=setup(client)
    first,_=upload(client,gm);second,_=upload(client,gm)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as ws:
        ws.receive_json();ws.receive_json()
        assert ask(ws,'scene.update',{'background_url':first})['type']=='event'
        drain(client)
    path=f'/api/scenes/{sid}/preview'
    assert client.get(path,headers=gm).status_code==200
    original=FileResponse.__call__;delivered=[];armed=True
    async def delayed(self,scope,receive,send):
        async def checked(msg):
            nonlocal armed
            if scope['path']==path:
                if armed and ((phase=='headers' and msg['type']=='http.response.start') or
                              (phase=='chunk' and msg['type']=='http.response.body' and delivered)):
                    armed=False
                    async with persistence.SessionLocal() as db:
                        scene=await db.get(Scene,sid);scene.background_url=second;await db.commit()
                await send(msg)
                if msg['type']=='http.response.body':delivered.append(msg.get('body',b''))
            else:await send(msg)
        return await original(self,scope,receive,checked)
    monkeypatch.setattr(FileResponse,'chunk_size',16);monkeypatch.setattr(FileResponse,'__call__',delayed)
    if phase=='headers':assert client.get(path,headers=gm).status_code==404
    else:
        with pytest.raises(ConnectionError,match='Authorization revoked'):client.get(path,headers=gm)
        assert len(delivered)==1 and len(delivered[0])==16


@pytest.mark.parametrize('variant',['thumbnail','preview'])
def test_derivative_cache_source_validation_and_strict_inputs(client,variant):
    from app import previews
    gm,gid,sid,player,uid=setup(client)
    url,original=upload(client,gm);name=url.rsplit('/',1)[1];path=f'/api/media/{name}/{variant}'
    first=client.get(path,headers=gm);assert first.status_code==200
    cached=previews.preview_file(url,variant);assert cached is not None
    stamp=cached.stat().st_mtime_ns
    assert client.get(path,headers=gm).content==first.content and cached.stat().st_mtime_ns==stamp
    cached.write_bytes(b'broken cache')
    assert client.get(path,headers=gm).content==first.content
    source=config.UPLOAD_DIR/name
    source.unlink();assert client.get(path,headers=gm).status_code==404
    source.write_bytes(b'\x89PNG\r\n\x1a\ninvalid')
    assert client.get(path,headers=gm).status_code==404
    source.write_bytes(original)
    for value in ('not-an-upload.png',name+'/extra','..%2f'+name):
        assert client.get(f'/api/media/{value}/{variant}',headers=gm).status_code==404
    assert client.get(f'/api/media/{name}/crop',headers=gm).status_code==404
    assert client.get('/uploads-previews/'+cached.name,headers=gm).content!=first.content


@pytest.mark.parametrize('target',['token','scene','character'])
def test_pending_retirement_uses_actual_attachment_commit_and_rollback(client,monkeypatch,target):
    from app import command_dispatch
    gm,gid,sid,player,uid=setup(client)
    actor=player if target=='character' else gm
    url,_=upload(client,actor)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=actor) as ws:
        ws.receive_json();ws.receive_json()
        if target=='character':
            cid=_ws_send(ws,'character.create',{'name':'PB13 rollback'})['payload']['character']['id']
            command,payload='character.update',{'id':cid,'set':{'portrait':url}}
            detach={'id':cid,'set':{'portrait':None}}
        elif target=='token':
            tid=ask(ws,'token.add',{'x':35,'y':35})['payload']['token']['id']
            command,payload='token.update',{'id':tid,'image_url':url};detach={'id':tid,'image_url':None}
        else:command,payload='scene.update',{'background_url':url};detach={'background_url':None}
        original=command_dispatch.commit
        async def fail(*args,**kwargs):raise RuntimeError('synthetic precommit failure')
        with monkeypatch.context() as patch:
            patch.setattr(command_dispatch,'commit',fail)
            assert ask(ws,command,payload)['type']=='error'
        assert client.get(url,headers=actor).status_code==200,'rollback preserves staging lease'
        send=_ws_send if target=='character' else ask
        result=send(ws,command,payload)
        assert result['type']!='error'
        assert client.get(url,headers=actor).status_code==200
        assert send(ws,command,detach)['type']!='error'
        assert client.get(url,headers=actor).status_code==404


def test_pending_scope_capacity_and_transient_restart_contract(client,monkeypatch):
    from app import media_access as media
    from app.roles import Actor
    gm,gid,sid,player,uid=setup(client)
    # Pure lease metadata is deliberately transient; original bytes remain.
    a=Actor(id=uid,name='stage',is_gm=False,session='s1',campaign_id='campaign',generation=7)
    clock=[100.0];monkeypatch.setattr(media,'monotonic',lambda:clock[0])
    with monkeypatch.context() as patch:
        from collections import OrderedDict
        patch.setattr(media,'_pending',OrderedDict());patch.setattr(media,'PENDING_LIMIT',2)
        media.remember_upload('first',a,'campaign')
        assert media.pending_allowed('first',a,'campaign')
        assert not media.pending_allowed('first',a,'foreign')
        assert not media.pending_allowed('first',a,'campaign',8)
        b=Actor(id=uid,name='stage',is_gm=False,session='s2',campaign_id='campaign',generation=7)
        assert not media.pending_allowed('first',b,'campaign')
        other=Actor(id='other',name='stage',is_gm=False,session='s1',campaign_id='campaign',generation=7)
        assert not media.pending_allowed('first',other,'campaign')
        media.remember_upload('second',a,'campaign');media.remember_upload('third',a,'campaign')
        assert not media.pending_allowed('first',a,'campaign')
        clock[0]+=media.PENDING_TTL
        assert not media.pending_allowed('second',a,'campaign')
        clock[0]=100.0
        assert media.pending_allowed('third',a,'campaign')
        media._pending.clear()
        assert not media.pending_allowed('third',a,'campaign')


@pytest.mark.parametrize('representation', ['original', 'thumbnail', 'preview'])
@pytest.mark.parametrize('ending', ['delete', 'transfer'])
def test_consumed_lease_never_returns_after_delete_or_transfer(client, representation, ending):
    gm, gid, sid, player, uid = setup(client)
    url, original = upload(client, player)
    path = url if representation == 'original' else f'/api/media/{url.rsplit("/",1)[1]}/{representation}'
    with client.websocket_connect(f'/ws/scene/{sid}', headers=player) as ws:
        ws.receive_json(); ws.receive_json()
        cid = _ws_send(ws, 'character.create', {'name': 'PB13 retiring'})['payload']['character']['id']
        assert _ws_send(ws, 'character.update', {'id': cid, 'set': {'portrait': url}})['type'] == 'character'
    assert client.get(path, headers=player).status_code == 200
    with client.websocket_connect(f'/ws/scene/{sid}', headers=gm) as ws:
        ws.receive_json(); ws.receive_json()
        if ending == 'delete':
            assert _ws_send(ws, 'character.delete', {'id': cid})['type'] == 'character_deleted'
        else:
            assert ask(ws, 'character.transfer_ownership', {'id': cid, 'owner_id': gid})['type'] == 'reply'
        drain(client)
        assert client.get(path, headers=player).status_code == 404
        assert (config.UPLOAD_DIR / url.rsplit('/',1)[1]).read_bytes() == original


@pytest.mark.parametrize('representation', ['original', 'thumbnail', 'preview'])
def test_background_alternative_reference_and_no_read_grant_laundering(client, representation):
    gm, gid, sid, player, uid = setup(client)
    url, _ = upload(client, gm)
    path = url if representation == 'original' else f'/api/media/{url.rsplit("/",1)[1]}/{representation}'
    with client.websocket_connect(f'/ws/scene/{sid}', headers=gm) as ws:
        ws.receive_json(); ws.receive_json()
        cid = _ws_send(ws, 'character.create', {'name': 'PB13 hidden'})['payload']['character']['id']
        assert _ws_send(ws, 'character.update', {'id': cid, 'set': {'portrait': url}})['type'] == 'character'
        assert client.get(path, headers=player).status_code == 404
        # All/temporary readers can read derivatives but cannot attach their source.
        for access in ('all', 'temporary'):
            if access == 'all':
                assert ask(ws, 'acl.set', {'object_kind': 'character', 'object_id': cid, 'mode': 'all'})['type'] == 'reply'
            else:
                assert ask(ws, 'acl.set', {'object_kind': 'character', 'object_id': cid, 'mode': 'gm_only'})['type'] == 'reply'
                reply = ask(ws, 'grant.create', {'user_id': uid, 'grant_kind': 'object_temp', 'target_kind': 'character', 'target_id': cid, 'expires_in_seconds': 60})
                assert reply['type'] == 'reply'
                grant_id = reply['payload']['grant']['id']
            drain(client)
            assert client.get(path, headers=player).status_code == 200
            with client.websocket_connect(f'/ws/scene/{sid}', headers=player) as p:
                p.receive_json(); p.receive_json()
                own = _ws_send(p, 'character.create', {'name': 'PB13 no laundering'})['payload']['character']['id']
                before = client.get(f'/api/characters/{own}', headers=player).json()
                assert _ws_send(p, 'character.update', {'id': own, 'set': {'portrait': url, 'notes': 'atomic'}})['type'] == 'error'
                assert client.get(f'/api/characters/{own}', headers=player).json() == before
        # Active background is an independent legitimate reference, even after revoke.
        assert ask(ws, 'scene.update', {'background_url': url})['type'] == 'event'
        assert ask(ws, 'grant.revoke', {'grant_id': grant_id})['type'] == 'reply'
        drain(client)
        assert client.get(path, headers=player).status_code == 200
        assert ask(ws, 'scene.update', {'background_url': None})['type'] == 'event'
        assert client.get(path, headers=player).status_code == 404


@pytest.mark.parametrize('representation', ['original', 'thumbnail', 'preview'])
def test_acl_matrix_and_serialized_revoke(client, representation):
    from .test_access_policy_b1 import _create_player
    gm, gid, sid, player, uid = setup(client)
    other, oid = _create_player(client, gm, sid, 'PB13 nonselected '+representation)
    url, _ = upload(client, gm)
    path = url if representation == 'original' else f'/api/media/{url.rsplit("/",1)[1]}/{representation}'
    with client.websocket_connect(f'/ws/scene/{sid}', headers=gm) as ws:
        ws.receive_json(); ws.receive_json()
        cid = _ws_send(ws, 'character.create', {'name': 'PB13 ACL matrix'})['payload']['character']['id']
        _ws_send(ws, 'character.update', {'id': cid, 'set': {'portrait': url}})
        for mode, targets, expected in [('gm_only', [], (404,404)), ('all', [], (200,200)), ('selected', [uid], (200,404)), ('gm_only', [], (404,404))]:
            assert ask(ws, 'acl.set', {'object_kind':'character','object_id':cid,'mode':mode,'user_ids':targets})['type'] == 'reply'
            # ACK alone is not the publication barrier.
            drain(client)
            assert client.get(path, headers=gm).status_code == 200
            assert tuple(client.get(path, headers=h).status_code for h in (player,other)) == expected
        # All HTTP bodies above completed before the admitted WS revoke; new
        # requests after its committed publication must fail. Concurrent WS
        # revoke cannot interleave with a response holding operation admission.
        assert client.get(path, headers=player).status_code == 404


@pytest.mark.parametrize('representation', ['original', 'thumbnail', 'preview'])
def test_pending_http_scope_and_retirement(client, monkeypatch, representation):
    from app import media_access as media
    from collections import OrderedDict
    from .test_access_policy_b1 import _create_player
    gm, gid, sid, player, uid = setup(client)
    second, _ = _create_player(client, gm, sid, 'PB13 other uploader '+representation)
    login = client.post('/api/login', json={'name':client.get('/api/me',headers=player).json()['name'],'password':'player-password-123'})
    assert login.status_code == 200
    same_actor_new_session = {'cookie':login.headers['set-cookie'].split(';',1)[0]}
    clock = [100.0]
    monkeypatch.setattr(media, 'monotonic', lambda:clock[0])
    monkeypatch.setattr(media, '_pending', OrderedDict())
    monkeypatch.setattr(media, 'PENDING_LIMIT', 2)
    url, _ = upload(client, player)
    path = url if representation == 'original' else f'/api/media/{url.rsplit("/",1)[1]}/{representation}'
    assert client.get(path,headers=player).status_code == 200
    for headers in (gm, second, same_actor_new_session):
        assert client.get(path,headers=headers).status_code == 404
    for headers in ({'X-Laterna-Campaign-Id':'foreign'}, {'X-Laterna-Campaign-Generation':'999999'}):
        assert client.get(path,headers={**player,**headers}).status_code == 409
    clock[0] += media.PENDING_TTL
    assert client.get(path,headers=player).status_code == 404
    clock[0] = 100.0
    url, _ = upload(client, player)
    path = url if representation == 'original' else f'/api/media/{url.rsplit("/",1)[1]}/{representation}'
    upload(client,player); upload(client,player)
    assert client.get(path,headers=player).status_code == 404
    url, _ = upload(client,player)
    path = url if representation == 'original' else f'/api/media/{url.rsplit("/",1)[1]}/{representation}'
    assert client.get(path,headers=player).status_code == 200
    media._pending.clear() # controlled transient-state reset, not OS restart
    assert client.get(path,headers=player).status_code == 404


@pytest.mark.parametrize('representation', ['original', 'thumbnail', 'preview'])
def test_ws_revoke_waits_for_admitted_media_response(client, monkeypatch, representation):
    import asyncio
    import json
    import math
    from pathlib import Path
    import threading
    from contextlib import asynccontextmanager
    from time import monotonic
    from uuid import uuid4
    from starlette.responses import FileResponse
    from starlette.websockets import WebSocketDisconnect
    from sqlalchemy import select
    from app import main, command_dispatch, campaign_lifecycle, db as persistence
    from app.models import ObjectAcl

    gm, gid, sid, player, uid = setup(client)
    url, _ = upload(client, gm)
    path = url if representation == 'original' else f'/api/media/{url.rsplit("/",1)[1]}/{representation}'
    with client.websocket_connect(f'/ws/scene/{sid}', headers=gm) as ws:
        ws.receive_json(); ws.receive_json()
        cid = _ws_send(ws,'character.create',{'name':'PB13 ordered revoke'})['payload']['character']['id']
        _ws_send(ws,'character.update',{'id':cid,'set':{'portrait':url}})
        assert ask(ws,'acl.set',{'object_kind':'character','object_id':cid,'mode':'all'})['type'] == 'reply'
        drain(client)
        assert client.get(path,headers=player).status_code == 200 # warm derivative cache
        key = str(uuid4())
        evidence = {'chunks':0, 'final':False, 'commits':0}
        boundary = asyncio.Event()
        done = threading.Event()
        errors, replies = [], []
        original_raw, original_operation = main.handle_raw, command_dispatch.operation
        original_commit, original_response = command_dispatch.commit, FileResponse.__call__

        async def receipt(socket, scene, actor, raw):
            if json.loads(raw).get('id') == key:
                evidence['receipt'] = monotonic()
                evidence['task'] = asyncio.current_task()
            return await original_raw(socket, scene, actor, raw)

        @asynccontextmanager
        async def admission(*args, **kwargs):
            target = asyncio.current_task() is evidence.get('task')
            if target:
                assert campaign_lifecycle.hub.lock('campaign').locked()
                evidence['admission_start'] = monotonic()
                boundary.set()
            try:
                async with original_operation(*args, **kwargs):
                    if target:evidence['admission_wait'] = monotonic()-evidence['admission_start']
                    yield
            except main.HTTPException as exc:
                if target:
                    evidence['admission_wait'] = monotonic()-evidence['admission_start']
                    evidence['admission_error'] = exc.status_code
                raise

        async def commit(*args, **kwargs):
            if asyncio.current_task() is evidence.get('task'):
                assert evidence['final'], 'revoke attempted commit before final HTTP emission'
                evidence['commits'] += 1
            return await original_commit(*args, **kwargs)

        async def mode():
            async with persistence.SessionLocal() as db:
                return await db.scalar(select(ObjectAcl.mode).where(ObjectAcl.object_id == cid, ObjectAcl.object_kind == 'character'))

        def revoke():
            try:
                ws.send_json({'id':key,'name':'acl.set','payload':{'object_kind':'character','object_id':cid,'mode':'gm_only'}})
                while True:
                    message=ws.receive_json()
                    if message.get('cmd_id') == key:
                        replies.append(message);return
            except BaseException as exc:
                errors.append(exc)
                if isinstance(exc, WebSocketDisconnect):evidence['close_code'] = exc.code
            finally:
                evidence['worker_end'] = monotonic()
                done.set()

        worker = threading.Thread(target=revoke,daemon=True)
        async def held(self,scope,receive,send):
            if scope['path'] != path:return await original_response(self,scope,receive,send)
            assert campaign_lifecycle.held() is not None
            evidence['response_start'] = monotonic()
            self.chunk_size = math.ceil(Path(self.path).stat().st_size/3)
            worker.start()
            async with asyncio.timeout(3):await boundary.wait()
            assert evidence.get('receipt') is not None
            async def checked(message):
                assert evidence['commits'] == 0
                assert await mode() == 'all', 'persisted revoke before final body'
                if message['type'] == 'http.response.body':evidence['chunks'] += 1
                await send(message)
                if message['type'] == 'http.response.body' and not message.get('more_body',False):
                    evidence['final'] = True
            await original_response(self,scope,receive,checked)
            evidence['response_duration'] = monotonic()-evidence['response_start']

        with monkeypatch.context() as patch:
            patch.setattr(main,'handle_raw',receipt)
            patch.setattr(command_dispatch,'operation',admission)
            patch.setattr(command_dispatch,'commit',commit)
            patch.setattr(FileResponse,'__call__',held)
            try:
                assert client.get(path,headers=player).status_code == 200
            finally:
                worker.join(timeout=3)
                if worker.is_alive():
                    ws.close()
                    worker.join(timeout=3)
                assert not worker.is_alive(), 'revoke worker survived bounded cleanup'
        assert done.is_set()
        print('PB13 ordering', {k:v for k,v in evidence.items() if k != 'task'}, 'errors', [repr(e) for e in errors])
        if errors:raise errors[0]
        assert replies[0]['type'] == 'reply' and replies[0]['cmd_id'] == key
        assert evidence['final'] and evidence['commits'] == 1 and 2 <= evidence['chunks'] <= 4
        drain(client)
        assert client.portal.call(mode) == 'gm_only'
        assert client.get(path,headers=player).status_code == 404
