import pytest
from app import config
from .test_gameplay_permissions_b2 import client,setup,ask,restore_campaign_toggles
from .test_access_policy_b1 import _ws_send
from .test_pb12b2_correction01 import drain


def test_real_optin_discovery_flag_off_recovery_and_acl_independence(client,monkeypatch):
    monkeypatch.setattr(config,'EXPERIMENTAL_VISIBILITY',True)
    gm,gid,sid,player,uid=setup(client)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p:
        p.receive_json();p.receive_json()
        pc=_ws_send(p,'character.create',{'name':'PB14 PC'})['payload']['character']['id']
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as ws:
        ws.receive_json();ws.receive_json()
        observer=ask(ws,'token.add',{'x':105,'y':105,'character_id':pc,'owner_id':uid})['payload']['token']['id']
        npc=_ws_send(ws,'character.create',{'name':'PB14 NPC','system':'mob'})['payload']['character']['id']
        tid=ask(ws,'token.add',{'x':175,'y':105,'character_id':npc})['payload']['token']['id']
        def change(**payload):
            result=ask(ws,'scene.lighting',payload)
            assert result['type']=='event',result
            drain(client)
        change(op='scene',settings={'ambient':'none'})
        change(op='vision',token_id=observer,enabled=True,range=None)
        scene=lambda:client.get(f'/api/scenes/{sid}',headers=player).json()
        assert tid not in [t['id'] for t in scene()['tokens']]
        change(op='create',source={'anchor_kind':'scene','x':105,'y':105,'bright_radius':50,'dim_radius':100,'enabled':True,'visibility':'public'})
        assert tid in [t['id'] for t in scene()['tokens']]
        assert client.get(f'/api/characters/{npc}',headers=player).status_code==404
        assert ask(ws,'acl.set',{'object_kind':'character','object_id':npc,'mode':'all'})['type']=='reply'
        drain(client)
        monkeypatch.setattr(config,'EXPERIMENTAL_VISIBILITY',False)
        assert tid not in [t['id'] for t in scene()['tokens']]
        assert client.get(f'/api/characters/{npc}',headers=player).status_code==200
        with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as live:
            initial=live.receive_json();live.receive_json()
            assert tid not in [t['id'] for t in initial['scene']['tokens']]
            change(op='scene',settings=None) # explicit GM recovery, even flag off
            while True:
                projection=live.receive_json()
                if projection['type']=='snapshot':break
            assert tid in [t['id'] for t in projection['scene']['tokens']]
            assert projection['scene'].get('visuals') is None
        assert tid in [t['id'] for t in scene()['tokens']]


@pytest.fixture(autouse=True)
def restore_lighting(client):
    from app import db as persistence
    from app.campaign_lifecycle import operation,commit
    from app.models import Scene,Token,LightSourceRecord
    from sqlalchemy import select,delete
    async def snapshot():
        async with persistence.SessionLocal() as db:
            return ({s.id:s.lighting_json for s in await db.scalars(select(Scene))}, {t.id:t.vision_json for t in await db.scalars(select(Token))}, set(await db.scalars(select(LightSourceRecord.id))))
    scenes,tokens,old=client.portal.call(snapshot)
    owned_campaigns=set()
    yield owned_campaigns
    drain(client)
    async def restore():
        async with operation():
            async with persistence.SessionLocal() as db:
                for row in await db.scalars(select(LightSourceRecord)):
                    if row.id not in old:await db.delete(row)
                for row in await db.scalars(select(Scene)):row.lighting_json=scenes.get(row.id)
                for row in await db.scalars(select(Token)):row.vision_json=tokens.get(row.id)
                from app.models import Campaign
                for campaign_id in owned_campaigns:
                    await db.execute(delete(Token).where(Token.scene_id.in_(select(Scene.id).where(Scene.campaign_id==campaign_id))))
                    await db.execute(delete(Scene).where(Scene.campaign_id==campaign_id))
                    await db.execute(delete(Campaign).where(Campaign.id==campaign_id))
                await commit(db)
    client.portal.call(restore)


@pytest.mark.parametrize('representation',['original','thumbnail','preview'])
def test_darkness_media_denial_preserves_independent_acl(client,monkeypatch,representation):
    from .test_pb13_media import upload
    monkeypatch.setattr(config,'EXPERIMENTAL_VISIBILITY',True)
    gm,gid,sid,player,uid=setup(client)
    url,_=upload(client,gm)
    path=url if representation=='original' else f'/api/media/{url.split("/")[-1]}/{representation}'
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p:
        p.receive_json();p.receive_json();pc=_ws_send(p,'character.create',{})['payload']['character']['id']
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        observer=ask(g,'token.add',{'x':105,'y':105,'character_id':pc,'owner_id':uid})['payload']['token']['id']
        npc=_ws_send(g,'character.create',{'system':'mob'})['payload']['character']['id']
        _ws_send(g,'character.update',{'id':npc,'set':{'portrait':url}})
        tid=ask(g,'token.add',{'x':175,'y':105,'character_id':npc})['payload']['token']['id']
        def change(**payload):
            assert ask(g,'scene.lighting',payload)['type']=='event';drain(client)
        change(op='scene',settings={'ambient':'full'});change(op='vision',token_id=observer,enabled=True,range=None)
        assert client.get(path,headers=player).status_code==200
        change(op='scene',settings={'ambient':'none'})
        assert client.get(path,headers=player).status_code==404
        # Restore visibility before establishing an independent basis.
        change(op='scene',settings={'ambient':'full'})
        assert tid in [t['id'] for t in client.get(f'/api/scenes/{sid}',headers=player).json()['tokens']]
        assert ask(g,'acl.set',{'object_kind':'character','object_id':npc,'mode':'selected','user_ids':[uid]})['type']=='reply';drain(client)
        assert client.get(path,headers=player).status_code==200
        change(op='scene',settings={'ambient':'none'})
        assert tid not in [t['id'] for t in client.get(f'/api/scenes/{sid}',headers=player).json()['tokens']]
        assert client.get(f'/api/characters/{npc}',headers=player).status_code==200
        assert client.get(path,headers=player).status_code==200
        assert ask(g,'acl.set',{'object_kind':'character','object_id':npc,'mode':'gm_only'})['type']=='reply';drain(client)
        assert client.get(f'/api/characters/{npc}',headers=player).status_code==404
        assert client.get(path,headers=player).status_code==404


def test_source_mutation_fences_queued_management_snapshot(client,monkeypatch):
    from app import main
    from app.handlers import HANDLERS
    from app.hub import hub
    from starlette.websockets import WebSocketDisconnect
    from uuid import uuid4
    monkeypatch.setattr(config,'EXPERIMENTAL_VISIBILITY',True)
    gm,gid,sid,player,uid=setup(client)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        assert ask(g,'scene.lighting',{'op':'scene','settings':{'ambient':'full'}})['type']=='event';drain(client)
    original=HANDLERS['scene.lighting']
    async def enqueue(db,scene,actor,payload):
        _,peer,viewer=next(t for t in hub.transports() if t[2].id==gid)
        stale=await main.capture_initial(db,sid,viewer)
        assert await hub.send(peer,stale)
        return await original(db,scene,actor,payload)
    monkeypatch.setitem(HANDLERS,'scene.lighting',enqueue)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        g.send_json({'id':str(uuid4()),'name':'scene.lighting','payload':{'op':'scene','settings':{'ambient':'none'}}})
        with pytest.raises(WebSocketDisconnect) as closed:
            while True:
                message=g.receive_json()
                assert message['type']!='snapshot','stale lighting snapshot reached actual send'
        assert closed.value.code==1013
    assert client.get(f'/api/scenes/{sid}',headers=gm).json()['lighting']['settings']=={'ambient':'none'}


def test_mutation_refusal_limits_and_rollback_preserve_canonical_rows(client,monkeypatch,restore_lighting):
    monkeypatch.setattr(config,'EXPERIMENTAL_VISIBILITY',True)
    gm,gid,sid,player,uid=setup(client)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        assert ask(g,'scene.lighting',{'op':'scene','settings':{'ambient':'none'}})['type']=='event';drain(client)
        source={'anchor_kind':'scene','x':100,'y':100,'bright_radius':10,'dim_radius':50,'enabled':False,'visibility':'gm'}
        for _ in range(15):assert ask(g,'scene.lighting',{'op':'create','source':source})['type']=='event'
        drain(client)
        path=f'/api/scenes/{sid}'
        before=client.get(path,headers=gm).json()
        assert len(before['lighting']['sources'])==15
        assert ask(g,'scene.lighting',{'op':'create','source':source})['type']=='error'
        assert client.get(path,headers=gm).json()==before
        id=before['lighting']['sources'][0]['id']
        from app import db as persistence
        from app.models import Campaign,Scene,Token
        async def foreign():
            async with persistence.SessionLocal() as db:
                c=Campaign(name='Foreign PB14');db.add(c);await db.flush()
                scene=Scene(campaign_id=c.id,name='Foreign scene');db.add(scene);await db.flush()
                token=Token(scene_id=scene.id,x=100,y=100);db.add(token);await db.commit();return token.id,c.id
        foreign_id,foreign_campaign=client.portal.call(foreign)
        restore_lighting.add(foreign_campaign)
        for override in [{'bright_radius':51},{'dim_radius':0},{'x':-1},{'enabled':1},{'anchor_kind':'token','token_id':foreign_id}]:
            assert ask(g,'scene.lighting',{'op':'update','id':id,'source':{**source,**override}})['type']=='error'
            assert client.get(path,headers=gm).json()==before
        from app import command_dispatch
        async def fail(*args,**kwargs):raise RuntimeError('synthetic precommit refusal')
        with monkeypatch.context() as patch:
            patch.setattr(command_dispatch,'commit',fail)
            assert ask(g,'scene.lighting',{'op':'delete','id':id})['type']=='error'
        assert client.get(path,headers=gm).json()==before
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p:
        p.receive_json();p.receive_json()
        for payload in [{'op':'scene','settings':None},{'op':'delete','id':id},{'op':'create','source':source},{'op':'vision','token_id':'missing','enabled':True,'range':None}]:
            assert ask(p,'scene.lighting',payload)['type']=='error'
        assert client.get(path,headers=gm).json()==before
        public=client.get(path,headers=player).json()
        assert 'lighting' not in public and id not in str(public)


def test_actual_token_anchor_create_and_delete_cascade_without_fk_pragma(client,monkeypatch):
    monkeypatch.setattr(config,'EXPERIMENTAL_VISIBILITY',True)
    gm,gid,sid,player,uid=setup(client)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        assert ask(g,'scene.lighting',{'op':'scene','settings':{'ambient':'full'}})['type']=='event';drain(client)
        tid=ask(g,'token.add',{'x':105,'y':105})['payload']['token']['id']
        assert ask(g,'scene.lighting',{'op':'create','source':{'anchor_kind':'token','token_id':tid,'bright_radius':10,'dim_radius':100,'visibility':'public','enabled':True}})['type']=='event';drain(client)
        assert any(s['token_id']==tid for s in client.get(f'/api/scenes/{sid}',headers=gm).json()['lighting']['sources'])
        assert ask(g,'token.remove',{'id':tid})['type']=='event';drain(client)
        assert not any(s['token_id']==tid for s in client.get(f'/api/scenes/{sid}',headers=gm).json()['lighting']['sources'])


def test_omitted_or_malformed_settings_cannot_recover_dark_scene(client,monkeypatch):
    monkeypatch.setattr(config,'EXPERIMENTAL_VISIBILITY',True)
    gm,gid,sid,player,uid=setup(client)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p:
        p.receive_json();p.receive_json()
        pc=_ws_send(p,'character.create',{})['payload']['character']['id']
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        ask(g,'token.add',{'x':105,'y':105,'character_id':pc,'owner_id':uid})
        npc=ask(g,'token.add',{'x':175,'y':105})['payload']['token']['id']
        assert ask(g,'scene.lighting',{'op':'scene','settings':{'ambient':'none'}})['type']=='event';drain(client)
        before=client.get(f'/api/scenes/{sid}',headers=gm).json()
        for payload in [{'op':'scene'},{'op':'scene','settings':False},{'op':'scene','settings':{}},{'op':'scene','settings':[]}]:
            assert ask(g,'scene.lighting',payload)['type']=='error'
            assert client.get(f'/api/scenes/{sid}',headers=gm).json()==before
            with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p:
                projection=p.receive_json();p.receive_json()
                assert npc not in str(projection)
        monkeypatch.setattr(config,'EXPERIMENTAL_VISIBILITY',False)
        assert ask(g,'scene.lighting',{'op':'scene'})['type']=='error'
        assert ask(g,'scene.lighting',{'op':'scene','settings':None})['type']=='event';drain(client)
        assert client.get(f'/api/scenes/{sid}',headers=gm).json()['lighting']['settings'] is None


@pytest.mark.parametrize('missing',[False,True])
def test_corrupt_fk_valid_foreign_or_missing_anchor_fail_closed(client,monkeypatch,restore_lighting,missing):
    from app import db as persistence
    from app.models import Scene,Token,LightSourceRecord
    from app.campaign_lifecycle import operation,commit
    monkeypatch.setattr(config,'EXPERIMENTAL_VISIBILITY',True)
    gm,gid,sid,player,uid=setup(client)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p:
        p.receive_json();p.receive_json();pc=_ws_send(p,'character.create',{})['payload']['character']['id']
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        observer=ask(g,'token.add',{'x':105,'y':105,'character_id':pc,'owner_id':uid})['payload']['token']['id']
        npc=ask(g,'token.add',{'x':175,'y':105})['payload']['token']['id']
        for payload in [{'op':'scene','settings':{'ambient':'full'}},{'op':'vision','token_id':observer,'enabled':True,'range':None}]:
            assert ask(g,'scene.lighting',payload)['type']=='event';drain(client)
    assert npc in str(client.get(f'/api/scenes/{sid}',headers=player).json())
    # Defensive corruption injection, not a reachable command. Foreign token
    # exists and satisfies ordinary FK constraints; only scene ownership is bad.
    async def inject():
        async with operation():
            async with persistence.SessionLocal() as db:
                current=await db.get(Scene,sid)
                foreign=Scene(campaign_id=current.campaign_id,name='PB14 foreign');db.add(foreign);await db.flush()
                t=Token(scene_id=foreign.id,x=105,y=105);db.add(t);await db.flush()
                row=LightSourceRecord(scene_id=sid,anchor_kind='token',token_id='absent' if missing else t.id,bright_radius=1,dim_radius=100,enabled=True,visibility='gm')
                db.add(row);await commit(db);return foreign.id
    foreign=client.portal.call(inject)
    try:
        view=client.get(f'/api/scenes/{sid}',headers=player).json()
        assert npc not in str(view) and 'lighting' not in view
        with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p:
            assert npc not in str(p.receive_json());p.receive_json()
    finally:
        async def cleanup():
            from sqlalchemy import delete
            async with operation():
                async with persistence.SessionLocal() as db:
                    await db.execute(delete(LightSourceRecord).where(LightSourceRecord.scene_id==sid))
                    await db.execute(delete(Token).where(Token.scene_id==foreign))
                    await db.execute(delete(Scene).where(Scene.id==foreign));await commit(db)
        client.portal.call(cleanup)


def test_two_players_live_personal_union_anchor_transitions_and_acl(client,monkeypatch):
    from .test_access_policy_b1 import _create_player
    monkeypatch.setattr(config,'EXPERIMENTAL_VISIBILITY',True)
    gm,gid,sid,alice,aid=setup(client)
    bob,bid=_create_player(client,gm,sid,'PB14 second player')
    pcs=[]
    for headers in [alice,bob,alice]:
        with client.websocket_connect(f'/ws/scene/{sid}',headers=headers) as p:
            p.receive_json();p.receive_json();pcs.append(_ws_send(p,'character.create',{})['payload']['character']['id'])
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        def cmd(name,payload):
            result=ask(g,name,payload);assert result['type'] in ('event','reply'),result;drain(client);return result
        observers=[cmd('token.add',{'x':x,'y':105,'character_id':pc,'owner_id':uid})['payload']['token']['id'] for pc,uid,x in zip(pcs,[aid,bid,aid],[105,700,245])]
        npc=_ws_send(g,'character.create',{'system':'mob'})['payload']['character']['id']
        cmd('acl.set',{'object_kind':'character','object_id':npc,'mode':'selected','user_ids':[aid]})
        tid=cmd('token.add',{'x':280,'y':105,'character_id':npc})['payload']['token']['id']
        cmd('scene.lighting',{'op':'scene','settings':{'ambient':'none'}})
        for oid in observers:cmd('scene.lighting',{'op':'vision','token_id':oid,'enabled':True,'range':100})
        cmd('scene.lighting',{'op':'create','source':{'anchor_kind':'token','token_id':tid,'bright_radius':10,'dim_radius':80,'enabled':True,'visibility':'public'}})
        def view(headers):return client.get(f'/api/scenes/{sid}',headers=headers).json()
        def ids(headers):return [t['id'] for t in view(headers)['tokens']]
        assert tid in ids(alice) and tid not in ids(bob)
        assert client.get(f'/api/characters/{npc}',headers=alice).status_code==200
        source=client.get(f'/api/scenes/{sid}',headers=gm).json()['lighting']['sources'][0]['id']
        # Both recipient transports remain live throughout every transition.
        with client.websocket_connect(f'/ws/scene/{sid}',headers=alice) as live, client.websocket_connect(f'/ws/scene/{sid}',headers=bob) as other:
            import asyncio
            def bounded(ws):
                async def receive():
                    async with asyncio.timeout(5):return await ws._send_rx.receive()
                return ws.portal.call(receive)
            for ws in (live,other):
                monkeypatch.setattr(ws,'receive',lambda ws=ws:bounded(ws))
            latest=[live.receive_json()['scene'],other.receive_json()['scene']]
            assert tid in str(latest[0]) and tid not in str(latest[1])
            live.receive_json();other.receive_json();drain(client)
            def transition(name,payload,allowed):
                result=cmd(name,payload) # matching ACK, then bounded admitted receipt drain
                seq=result['seq']
                for index,(ws,visible) in enumerate(zip((live,other),allowed)):
                    previously_visible=tid in [t['id'] for t in latest[index]['tokens']]
                    frames=[]
                    while True:
                        message=ws.receive_json();frames.append(message)
                        if message.get('seq')==seq:break
                    # No-op recipients need no redundant snapshot. All actual
                    # send receipts are complete, so drain without timing guesses.
                    import anyio,json
                    async def remaining():
                        rows=[]
                        while True:
                            try:rows.append(ws._send_rx.receive_nowait())
                            except anyio.WouldBlock:return rows
                    for raw in ws.portal.call(remaining):
                        ws._raise_on_close(raw)
                        frames.append(json.loads(raw['text']))
                    for frame in frames:
                        if frame['type']=='snapshot':
                            assert frame['seq']==seq
                            latest[index]=frame['scene']
                    snapshot=latest[index]
                    assert (tid in [t['id'] for t in snapshot['tokens']])==visible
                    assert source not in str(frames),'management source identity leaked'
                    if not visible:
                        from copy import deepcopy
                        inspected=deepcopy(frames)
                        for frame in inspected:
                            if previously_visible and frame.get('name')=='fog.updated':
                                # A removal of an already delivered ID is the
                                # required purge, not a new identity disclosure.
                                removals=frame['payload'].get('remove_tokens',[])
                                frame['payload']['remove_tokens']=[t for t in removals if t!=tid]
                        assert tid not in str(inspected),'unauthorized target metadata leaked'
                        assert not snapshot['visuals']['settings']['sources']
                        if name=='token.move' and payload['id']==tid and payload['x']==287:
                            def coordinates(value):
                                if isinstance(value,dict):
                                    for key,item in value.items():
                                        if key in ('x','y'):yield item
                                        yield from coordinates(item)
                                elif isinstance(value,list):
                                    for item in value:yield from coordinates(item)
                            assert not {287,113}.intersection(coordinates(frames))
                canonical=client.get(f'/api/scenes/{sid}',headers=gm).json()
                assert next(t for t in canonical['tokens'] if t['id']==tid)['layer']=='tokens'
            transition('scene.lighting',{'op':'update','id':source,'source':{'visibility':'gm'}},(False,False))
            transition('scene.lighting',{'op':'update','id':source,'source':{'visibility':'public'}},(True,False))
            transition('scene.lighting',{'op':'vision','token_id':observers[2],'enabled':False,'range':100},(False,False))
            transition('token.move',{'id':observers[1],'x':315,'y':105},(False,True))
            # Hide the anchor independently; movement inside covered fog must
            # disclose neither its new coordinates nor a lighting effect.
            transition('fog.cover',{'x':270,'y':90,'w':30,'h':30},(False,False))
            transition('token.move',{'id':tid,'x':287,'y':113},(False,False))
            # Restore test position while still hidden, then reveal.
            transition('token.move',{'id':tid,'x':280,'y':105},(False,False))
            transition('fog.clear',{},(False,True))
        assert client.get(f'/api/characters/{npc}',headers=alice).status_code==200
        assert tid not in ids(alice)
        assert tid in ids(bob) and tid not in ids(alice)
        # Valid but independently excluded anchors cannot illuminate anything.
        for name,payload in [('fog.cover',{'x':275,'y':100,'w':10,'h':10}),('fog.clear',{}),('token.update',{'id':tid,'layer':'gm'})]:
            cmd(name,payload)
            if name!='fog.clear':
                public=view(bob)
                assert not public['visuals']['settings']['sources'] and tid not in str(public) and source not in str(public)
        saved=client.get(f'/api/scenes/{sid}',headers=gm).json()
        assert next(t for t in saved['tokens'] if t['id']==tid)['layer']=='gm'


@pytest.mark.parametrize('change',['light','observer'])
def test_committed_change_fences_stale_player_frame_and_fresh_reconnect(client,monkeypatch,change):
    from app import main
    from app.handlers import HANDLERS
    from app.hub import hub
    from starlette.websockets import WebSocketDisconnect
    monkeypatch.setattr(config,'EXPERIMENTAL_VISIBILITY',True)
    gm,gid,sid,player,uid=setup(client)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p:
        p.receive_json();p.receive_json();pc=_ws_send(p,'character.create',{})['payload']['character']['id']
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        observer=ask(g,'token.add',{'x':105,'y':105,'character_id':pc,'owner_id':uid})['payload']['token']['id']
        npc=ask(g,'token.add',{'x':175,'y':105})['payload']['token']['id']
        for payload in [{'op':'scene','settings':{'ambient':'full'}},{'op':'vision','token_id':observer,'enabled':True,'range':None}]:
            assert ask(g,'scene.lighting',payload)['type']=='event';drain(client)
        original=HANDLERS['scene.lighting']
        async def enqueue(db,scene,actor,payload):
            _,peer,viewer=next(t for t in hub.transports() if t[2].id==uid)
            stale=await main.capture_initial(db,sid,viewer)
            assert npc in str(stale),'stale frame actually contains previously authorized NPC'
            assert await hub.send(peer,stale)
            return await original(db,scene,actor,payload)
        with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p:
            assert npc in str(p.receive_json());p.receive_json();drain(client)
            with monkeypatch.context() as patch:
                patch.setitem(HANDLERS,'scene.lighting',enqueue)
                payload={'op':'scene','settings':{'ambient':'none'}} if change=='light' else {'op':'vision','token_id':observer,'enabled':False,'range':None}
                assert ask(g,'scene.lighting',payload)['type']=='event'
                with pytest.raises(WebSocketDisconnect) as closed:
                    while True:
                        msg=p.receive_json()
                        assert npc not in str(msg),'stale NPC frame escaped actual-send fence'
                assert closed.value.code==1013
        drain(client)
        assert npc not in str(client.get(f'/api/scenes/{sid}',headers=player).json())
        with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as fresh:
            assert npc not in str(fresh.receive_json());fresh.receive_json()
