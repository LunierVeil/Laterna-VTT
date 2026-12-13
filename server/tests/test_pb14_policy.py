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
        assert ask(g,'acl.set',{'object_kind':'character','object_id':npc,'mode':'all'})['type']=='reply';drain(client)
        assert client.get(path,headers=player).status_code==200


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
