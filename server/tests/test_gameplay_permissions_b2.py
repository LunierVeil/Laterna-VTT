"""PB12-B2: real SQLite, REST and WS contract regressions."""
import json
from uuid import uuid4
import pytest
from app import db as persistence
from app.models import Scene
from .test_access_policy_b1 import client, _login_gm, _create_player, _active_scene_id, _ws_send


@pytest.fixture(autouse=True)
def restore_campaign_toggles(client):
    from sqlalchemy import select, delete
    from app.models import CampaignPermission
    async def snapshot():
        async with persistence.SessionLocal() as db:
            return [dict(campaign_id=r.campaign_id, permission_key=r.permission_key, enabled=r.enabled, updated_at=r.updated_at) for r in await db.scalars(select(CampaignPermission))]
    original=client.portal.call(snapshot)
    yield
    async def restore():
        async with persistence.SessionLocal() as db:
            await db.execute(delete(CampaignPermission))
            db.add_all([CampaignPermission(**r) for r in original])
            await db.commit()
    client.portal.call(restore)


def setup(client):
    gm, gid = _login_gm(client)
    sid = _active_scene_id(client, gm)
    player, uid = _create_player(client, gm, sid, 'B2-' + uuid4().hex[:10])
    return gm, gid, sid, player, uid


def test_defaults_override_inheritance_and_no_privilege_escalation(client):
    gm, gid, sid, player, uid = setup(client)
    defaults = {'map.ping': True, 'map.draw': False, 'companion.create': False}
    assert client.get('/api/campaign', headers=player).json()['my_permissions'] == defaults
    with client.websocket_connect(f'/ws/scene/{sid}', headers=gm) as ws:
        ws.receive_json(); ws.receive_json()
        assert _ws_send(ws, 'permission.set', {'permission_key':'map.ping', 'enabled':False})['type'] == 'reply'
        assert client.get('/api/campaign', headers=player).json()['my_permissions']['map.ping'] is False
        assert _ws_send(ws, 'permission.set', {'permission_key':'map.ping','user_id':uid,'effect':'allow'})['type'] == 'reply'
        assert client.get('/api/campaign', headers=player).json()['my_permissions']['map.ping'] is True
        assert _ws_send(ws, 'permission.set', {'permission_key':'map.ping','user_id':uid,'effect':None})['type'] == 'reply'
        assert client.get('/api/campaign', headers=player).json()['my_permissions']['map.ping'] is False
        for payload in [{'permission_key':'invalid','enabled':True}, {'permission_key':'map.draw','enabled':1}, {'permission_key':'map.draw','user_id':'missing','effect':'allow'}]:
            assert _ws_send(ws,'permission.set',payload)['type']=='error'
    with client.websocket_connect(f'/ws/scene/{sid}', headers=player) as ws:
        ws.receive_json(); ws.receive_json()
        assert _ws_send(ws,'permission.set',{'permission_key':'map.ping','enabled':True,'is_gm':True})['type']=='error'
        assert _ws_send(ws,'character.create',{'owner_id':gid})['type']=='error'


@pytest.mark.parametrize('name', ['combat.add','combat.set','combat.roll','combat.remove','combat.next','combat.end'])
def test_all_combat_mutations_gm_only_before_hidden_lookup(client, name):
    gm,gid,sid,player,uid=setup(client)
    async def state():
        async with persistence.SessionLocal() as db:
            row=await db.get(Scene,sid)
            return row.seq,row.combat_json
    before=client.portal.call(state)
    with client.websocket_connect(f'/ws/scene/{sid}', headers=player) as ws:
        ws.receive_json(); ws.receive_json()
        result=_ws_send(ws,name,{'token_id':'hidden','entry_id':'hidden'})
        assert result['type']=='error'
        assert 'ГМ' in result['message']
        assert client.portal.call(state)==before
        ws.send_json({'id':'roll','name':'dice.roll','payload':{'formula':'1d20'}})
        while True:
            message=ws.receive_json()
            if message['type']=='chat':
                assert message['message']['roll']['total'] >= 1
                break


def ask(ws, name, payload, key=None):
    key=key or str(uuid4())
    ws.send_json({'id':key,'name':name,'payload':payload})
    while True:
        msg=ws.receive_json()
        if msg.get('cmd_id') == key and msg['type'] in ('reply','error','event'):
            return msg


def barrier(ws):
    key=str(uuid4())
    ws.send_json({'id':key,'name':'chat.say','payload':{'text':key}})
    while True:
        msg=ws.receive_json()
        if msg['type']=='chat' and msg['message']['text']==key:
            return


def grants(client, uid):
    from sqlalchemy import select
    from app.models import AccessGrant
    async def read():
        async with persistence.SessionLocal() as db:
            return [(g.id,g.consumed_request_key,g.consumed_by_object_id,g.revoked_at) for g in await db.scalars(select(AccessGrant).where(AccessGrant.user_id==uid).order_by(AccessGrant.created_at,AccessGrant.id))]
    return client.portal.call(read)


@pytest.mark.parametrize('basis', ['deny','allow','campaign','class','once','none'])
def test_companion_precedence_and_consumption(client,basis):
    gm,gid,sid,player,uid=setup(client)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        if basis!='none':
            once=ask(g,'grant.create',{'user_id':uid,'grant_kind':'companion_once'})
            assert once['type']=='reply'
        if basis in ('allow','deny'):
            assert ask(g,'permission.set',{'permission_key':'companion.create','user_id':uid,'effect':basis})['type']=='reply'
        if basis in ('campaign','deny'):
            assert ask(g,'permission.set',{'permission_key':'companion.create','enabled':True})['type']=='reply'
        if basis in ('class','deny'):
            assert ask(g,'grant.create',{'user_id':uid,'grant_kind':'class_entitlement','source_ref':'gm-reviewed:class-feature'})['type']=='reply'
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p:
        p.receive_json();p.receive_json()
        result=ask(p,'character.create',{'system':'mob','role':'companion','name':'Companion'})
        assert result['type']==('error' if basis in ('deny','none') else 'reply')
    consumed=[r for r in grants(client,uid) if r[1]]
    assert len(consumed)==(1 if basis=='once' else 0)


def test_companion_retry_survives_restart_other_allow_changed_payload_revocation_transfer_delete(client):
    gm,gid,sid,player,uid=setup(client)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        for _ in range(2): assert ask(g,'grant.create',{'user_id':uid,'grant_kind':'companion_once'})['type']=='reply'
    key=str(uuid4())
    payload={'system':'mob','role':'companion','name':'Once'}
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p:
        p.receive_json();p.receive_json()
        cid=ask(p,'character.create',payload,key)['payload']['character']['id']
        barrier(p)
    before=grants(client,uid)
    assert before[0][1] == key and before[1][1] is None
    # Restart transient state: durable identity remains exclusively in SQLite.
    from app.handlers import _last_ping
    _last_ping.clear()
    client.portal.call(persistence.engine.dispose)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        assert ask(g,'permission.set',{'permission_key':'companion.create','enabled':True})['type']=='reply'
        assert ask(g,'grant.revoke',{'grant_id':before[0][0]})['type']=='reply'
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p:
        p.receive_json();p.receive_json()
        replay=ask(p,'character.create',{'system':'dnd5e','name':'Changed payload'},key)
        assert replay['payload']['character']['id']==cid
        assert replay['payload']['character']['name']=='Once'
        barrier(p)
    assert [r[:3] for r in grants(client,uid)]==[r[:3] for r in before]
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        assert ask(g,'character.transfer_ownership',{'id':cid,'owner_id':gid})['type']=='reply'
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p:
        p.receive_json();p.receive_json()
        result=ask(p,'character.create',payload,key)
        assert result['type']=='error' and cid not in json.dumps(result)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        assert _ws_send(g,'character.delete',{'id':cid})['type']=='character_deleted'
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p:
        p.receive_json();p.receive_json()
        assert ask(p,'character.create',payload,key)['type']=='error'
    assert sum(bool(r[1]) for r in grants(client,uid))==1


def test_companion_concurrent_once_and_atomic_attachment_failure(client,monkeypatch):
    gm,gid,sid,player,uid=setup(client)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        assert ask(g,'grant.create',{'user_id':uid,'grant_kind':'companion_once'})['type']=='reply'
    from app import command_dispatch
    original=command_dispatch.attachment_allowed
    async def reject(actor,name,payload):
        if actor.id==uid and name=='character.created':return False
        return await original(actor,name,payload)
    monkeypatch.setattr(command_dispatch,'attachment_allowed',reject)
    payload={'system':'mob','role':'companion','name':'Atomic'}
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p:
        p.receive_json();p.receive_json()
        assert ask(p,'character.create',payload)['type']=='error'
    assert not any(r[1] for r in grants(client,uid))
    assert not any(c['name']=='Atomic' for c in client.get('/api/characters',headers=player).json())
    monkeypatch.setattr(command_dispatch,'attachment_allowed',original)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as a, client.websocket_connect(f'/ws/scene/{sid}',headers=player) as b:
        for ws in (a,b): ws.receive_json();ws.receive_json()
        keys=[str(uuid4()),str(uuid4())]
        for ws,key in zip((a,b),keys):ws.send_json({'id':key,'name':'character.create','payload':payload})
        results=[]
        for ws,key in zip((a,b),keys):
            while True:
                msg=ws.receive_json()
                if msg.get('cmd_id')==key and msg['type'] in ('reply','error'):
                    results.append(msg);break
        assert sorted(m['type'] for m in results)==['error','reply']
    assert sum(bool(r[1]) for r in grants(client,uid))==1
    assert len([c for c in client.get('/api/characters',headers=player).json() if c['name']=='Atomic'])==1


@pytest.mark.parametrize('payload', [{'system':'mob'},{'system':'mob','role':'monster'},{'system':'mob','role':'npc'},{'system':'mob','role':'invalid'},{'owner_id':'fake','system':'mob','role':'companion'}])
def test_creation_bypass_denied(client,payload):
    gm,gid,sid,player,uid=setup(client)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p:
        p.receive_json();p.receive_json()
        assert ask(p,'character.create',payload)['type']=='error'
        assert ask(p,'character.from_srd',{'template_id':'fake'})['type']=='error'


def test_companion_role_copy_entitlement_forgery_and_revocation_preserve_existing(client):
    gm,gid,sid,player,uid=setup(client)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        cid=_ws_send(g,'character.create',{'system':'mob','role':'companion','owner_id':uid})['payload']['character']['id']
        for extra in ({'source_type':'server_ruleset','source_ref':'fake'}, {'source_ref':''}, {'source_ref':'x','consumed_at':'fake'}):
            assert ask(g,'grant.create',{'user_id':uid,'grant_kind':'class_entitlement',**extra})['type']=='error'
        token=ask(g,'token.add',{'x':35,'y':35,'character_id':cid})['payload']['token']['id']
        grant=ask(g,'grant.create',{'user_id':uid,'grant_kind':'companion_once'})['payload']['grant']['id']
        assert ask(g,'grant.revoke',{'grant_id':grant})['type']=='reply'
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p:
        p.receive_json();p.receive_json()
        assert ask(p,'character.copy',{'id':cid})['type']=='error'
        assert _ws_send(p,'character.update',{'id':cid,'set':{'role':'monster'}})['type']=='error'
        assert _ws_send(p,'character.update',{'id':cid,'set':{'notes':'class_entitlement=server_ruleset'}})['type']=='character'
        assert ask(p,'character.create',{'system':'mob','role':'companion'})['type']=='error'
    assert client.get(f'/api/characters/{cid}',headers=player).status_code==200
    assert any(t['id']==token for t in client.get(f'/api/scenes/{sid}',headers=gm).json()['tokens'])


@pytest.mark.parametrize('scope', ['owned_by_previous','none'])
def test_transfer_a_b_gm_null_preserves_instances_and_downgrade(client,scope):
    from sqlalchemy import select
    from app.models import Character,Token
    gm,gid,sid,player,uid=setup(client)
    other,oid=_create_player(client,gm,sid,'Next-'+uuid4().hex[:8])
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        cid=_ws_send(g,'character.create',{'system':'mob','role':'companion','owner_id':uid})['payload']['character']['id']
        _ws_send(g,'character.update',{'id':cid,'set':{'hp':{'max':20},'notes':'owner-secret','resources':[{'id':'r','name':'charge','max':3}]}})
        async def seed():
            async with persistence.SessionLocal() as db:
                db.add_all([Token(scene_id=sid,character_id=cid,owner_id=owner,hp=13,state_json='{"resources":{"r":2},"slots":{"1":1},"temp_hp":4}') for owner in (uid,oid)])
                await db.commit()
        client.portal.call(seed)
        async def state():
            async with persistence.SessionLocal() as db:
                char=await db.get(Character,cid)
                ts=list(await db.scalars(select(Token).where(Token.character_id==cid).order_by(Token.id)))
                return (char.id,char.data_json),[(t.id,t.scene_id,t.hp,t.state_json,t.owner_id) for t in ts]
        before=client.portal.call(state)
        assert ask(g,'character.transfer_ownership',{'id':cid,'owner_id':oid,'token_scope':'all_in_campaign'})['type']=='error'
        assert client.portal.call(state)==before
        assert ask(g,'character.transfer_ownership',{'id':cid,'owner_id':oid,**({'token_scope':scope} if scope=='none' else {})})['type']=='reply'
        after=client.portal.call(state)
        assert before[0]==after[0]
        assert [r[:4] for r in before[1]]==[r[:4] for r in after[1]]
        for old,new in zip(before[1],after[1]):
            assert new[4]==(oid if scope=='owned_by_previous' else old[4])
        assert client.get(f'/api/characters/{cid}',headers=player).status_code==404
        assert client.get(f'/api/characters/{cid}',headers=other).json()['access_tier']=='owner'
        assert ask(g,'acl.set',{'object_kind':'character','object_id':cid,'mode':'selected','user_ids':[oid]})['type']=='reply'
        assert ask(g,'character.transfer_ownership',{'id':cid,'owner_id':gid,'token_scope':scope})['type']=='reply'
        reader=client.get(f'/api/characters/{cid}',headers=other).json()
        assert reader['access_tier']=='reader' and 'notes' not in reader['data'] and reader.get('owner_id') is None
        assert ask(g,'character.transfer_ownership',{'id':cid,'owner_id':None,'token_scope':scope})['type']=='reply'
        final=client.portal.call(state)
        assert final[0]==before[0] and [r[:4] for r in final[1]]==[r[:4] for r in before[1]]
        assert all(r[4] is not None for r in final[1])
        assert _ws_send(g,'character.delete',{'id':cid})['type']=='character_deleted'


def test_ping_bounded_cache_active_entries_not_evicted_and_cleanup():
    from types import SimpleNamespace
    from app import handlers
    scene=SimpleNamespace(width=100,height=100)
    handlers._last_ping.clear()
    try:
        actors=[SimpleNamespace(campaign_id='cap',generation=3,id=str(i),name='p') for i in range(1025)]
        for actor in actors[:1024]:assert handlers.ping(scene,actor,{'x':1,'y':1},now=100) is not None
        assert handlers.ping(scene,actors[-1],{'x':1,'y':1},now=100.1) is None
        assert handlers.ping(scene,actors[0],{'x':1,'y':1},now=100.5) is None
        assert len(handlers._last_ping)==1024
        assert handlers.ping(scene,actors[-1],{'x':1,'y':1},now=100.8) is not None
        handlers.clear_ping_state('cap')
        assert not handlers._last_ping
    finally:handlers._last_ping.clear()


@pytest.mark.parametrize('kind',['character','permissions','scene'])
def test_real_queued_projections_rejected_after_real_ws_mutation(client,monkeypatch,kind):
    from app import main,access_policy as policy
    from app.campaign_context import resolve
    from app.campaign_lifecycle import operation
    from app.gameplay_visibility import Witnessed
    from app.hub import hub
    from app.models import Character
    from app.handlers import CAMPAIGN_HANDLERS
    from starlette.websockets import WebSocketDisconnect
    gm,gid,sid,player,uid=setup(client)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        cid=_ws_send(g,'character.create',{'owner_id':uid,**({'system':'mob','role':'companion'} if kind=='scene' else {})})['payload']['character']['id']
        ask(g,'acl.set',{'object_kind':'character','object_id':cid,'mode':'all'})
        if kind=='scene':
            assert _ws_send(g,'character.update',{'id':cid,'set':{'hp.max':17}})['type']=='character'
            token=ask(g,'token.add',{'x':35,'y':35,'character_id':cid})['payload']['token']['id']
            assert ask(g,'combat.add',{'token_id':token})['type']=='event'
    name='permission.set' if kind=='permissions' else 'character.transfer_ownership'
    original=CAMPAIGN_HANDLERS[name]
    async def queued(db,campaign,actor,payload):
        _,peer,viewer=next(t for t in hub.transports() if t[2].id==uid)
        ctx=await resolve(db,viewer.session)
        if kind=='character':
            char=await db.get(Character,cid)
            access=await policy.resolve_character_access(db,ctx,char)
            stale=Witnessed({'type':'character','character':policy.project_character_for(char,access)},None,access_stamp=access.stamp(char))
        elif kind=='scene':
            snapshot=await main.scene_snapshot(db,sid,viewer)
            assert any(t['id']==token and t['owner_id']==uid and t['hp']==17 and t['instance_state'] is not None for t in snapshot['tokens'])
            assert any(e['token_id']==token for e in snapshot['combat']['entries'])
            stale=main.protocol.snapshot(snapshot['seq'],snapshot,{'id':uid,'name':viewer.name,'is_gm':False})
        else:
            stale=Witnessed({'type':'permissions.updated',**await policy.permissions_view(db,ctx)},None,access_stamp=await policy.permissions_stamp(db,ctx))
        assert await hub.send(peer,stale)
        return await original(db,campaign,actor,payload)
    monkeypatch.setitem(CAMPAIGN_HANDLERS,name,queued)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p, client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        for ws in (p,g):ws.receive_json();ws.receive_json()
        payload={'permission_key':'map.ping','enabled':False} if kind=='permissions' else {'id':cid,'owner_id':gid}
        assert ask(g,name,payload)['type']=='reply'
        with pytest.raises(WebSocketDisconnect) as closed:
            while True:
                msg=p.receive_json()
                assert not (msg['type']=='character' and msg['character'].get('access_tier')=='owner')
                assert msg['type']!='permissions.updated'
                assert msg['type']!='snapshot'
        assert closed.value.code==1013
    # Fresh authorized reconnect and REST use the new projection, never the queued one.
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p:
        fresh=p.receive_json()
        if kind=='scene':
            projected=next(t for t in fresh['scene']['tokens'] if t['id']==token)
            assert projected['hp'] is None and projected['instance_state'] is None
        campaign=p.receive_json()
        if kind=='permissions':assert campaign['my_permissions']['map.ping'] is False
        else:assert client.get(f'/api/characters/{cid}',headers=player).json()['access_tier']=='reader'


def test_ping_reconnect_multi_tab_same_budget_and_campaign_cleanup(client,monkeypatch):
    from app import handlers,main
    gm,gid,sid,player,uid=setup(client)
    clock=[100.0]
    handlers._last_ping.clear()
    monkeypatch.setitem(handlers.EPHEMERAL,'ping',lambda scene,actor,payload:handlers.ping(scene,actor,payload,now=clock[0]))
    def ping_count(ws):
        key=str(uuid4());ws.send_json({'id':'ping','name':'ping','payload':{'x':1,'y':1}})
        ws.send_json({'id':key,'name':'chat.say','payload':{'text':key}})
        count=0
        while True:
            msg=ws.receive_json()
            if msg['type']=='ping':count+=1
            if msg['type']=='chat' and msg['message']['text']==key:return count
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p:
        p.receive_json();p.receive_json();assert ping_count(p)==1
    clock[0]=100.2
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as a,client.websocket_connect(f'/ws/scene/{sid}',headers=player) as b:
        for ws in (a,b):ws.receive_json();ws.receive_json()
        assert ping_count(a)==0 and ping_count(b)==0
        clock[0]=100.8
        assert ping_count(a)==1
        barrier(b) # drain A's broadcast before testing B's own attempt
        assert ping_count(b)==0
    async def cleanup():
        async with persistence.SessionLocal() as db:
            scene=await db.get(Scene,sid)
            await main.clear_campaign_transient(scene.campaign_id,[])
            assert not any(key[0]==scene.campaign_id for key in handlers._last_ping)
    client.portal.call(cleanup)


def test_all_toggles_off_preserve_owner_movement_and_instance_hp(client):
    from app.models import Token
    gm,gid,sid,player,uid=setup(client)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        for key in ('map.ping','map.draw','companion.create'):
            assert ask(g,'permission.set',{'permission_key':key,'enabled':False})['type']=='reply'
        cid=_ws_send(g,'character.create',{'system':'mob','role':'companion','owner_id':uid})['payload']['character']['id']
        _ws_send(g,'character.update',{'id':cid,'set':{'hp':{'max':20}}})
        token=ask(g,'token.add',{'x':35,'y':35,'character_id':cid})['payload']['token']['id']
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p:
        p.receive_json();p.receive_json()
        assert ask(p,'token.move',{'id':token,'x':105,'y':35})['type']=='event'
        result=ask(p,'token.state',{'id':token,'op':'damage','amount':8})
        assert result['type']=='event',result
        assert ask(p,'ping',{'x':1,'y':1})['type']=='error'
        pc=ask(p,'character.create',{'name':'Non-disableable PC'})['payload']['character']['id']
        barrier(p)
        assert _ws_send(p,'character.update',{'id':pc,'set':{'vitals.hp.current':9}})['type']=='character'
    async def read():
        async with persistence.SessionLocal() as db:
            row=await db.get(Token,token)
            return row.hp,row.x
    assert client.portal.call(read)==(12,105)


def test_permission_projection_private_override_and_corrupt_storage_fail_closed(client):
    from sqlalchemy import text
    gm,gid,sid,player,uid=setup(client)
    other,oid=_create_player(client,gm,sid,'Hidden-'+uuid4().hex[:8])
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        assert ask(g,'permission.set',{'permission_key':'map.draw','user_id':oid,'effect':'allow'})['type']=='reply'
    view=client.get('/api/campaign',headers=player)
    assert view.status_code==200 and 'permissions' not in view.json()
    assert 'overrides' not in view.text and 'grants' not in view.text
    async def corrupt(on):
        async with persistence.SessionLocal() as db:
            await db.execute(text('PRAGMA ignore_check_constraints=ON'))
            if on:await db.execute(text("INSERT INTO campaign_permissions VALUES (:cid,'map.draw',2,'bad')"),{'cid':(await db.get(Scene,sid)).campaign_id})
            else:await db.execute(text("DELETE FROM campaign_permissions WHERE permission_key='map.draw'"))
            await db.commit()
            await db.execute(text('PRAGMA ignore_check_constraints=OFF'))
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p:
        p.receive_json();p.receive_json();barrier(p)
        try:
            client.portal.call(corrupt,True)
            assert ask(p,'ping',{'x':1,'y':1})['type']=='error'
        finally:client.portal.call(corrupt,False)


def test_transfer_multitab_revoke_and_no_id_leak(client):
    gm,gid,sid,player,uid=setup(client)
    other,oid=_create_player(client,gm,sid,'Transfer-'+uuid4().hex[:8])
    outsider,xid=_create_player(client,gm,sid,'Outsider-'+uuid4().hex[:8])
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        cid=_ws_send(g,'character.create',{'owner_id':uid,'name':'Private transfer'})['payload']['character']['id']
    assert client.get(f'/api/characters/{cid}',headers=player).status_code==200
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as a,client.websocket_connect(f'/ws/scene/{sid}',headers=player) as b,client.websocket_connect(f'/ws/scene/{sid}',headers=other) as new,client.websocket_connect(f'/ws/scene/{sid}',headers=outsider) as never,client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        for ws in (a,b,new,never,g):ws.receive_json();ws.receive_json()
        assert ask(g,'character.transfer_ownership',{'id':cid,'owner_id':oid})['type']=='reply'
        def collect(ws):
            key=str(uuid4());ws.send_json({'name':'chat.say','payload':{'text':key}})
            result=[]
            while True:
                msg=ws.receive_json()
                if msg['type']=='chat' and msg['message']['text']==key:return result
                result.append(msg)
        from starlette.websockets import WebSocketDisconnect
        for ws in (a,b):
            with pytest.raises(WebSocketDisconnect) as closed:
                while True:
                    msg=ws.receive_json()
                    assert msg['type']!='character'
            assert closed.value.code==1013
        assert any(m['type']=='character' and m['character']['id']==cid and m['character']['access_tier']=='owner' for m in collect(new))
        assert cid not in json.dumps(collect(never))
    assert client.get(f'/api/characters/{cid}',headers=player).status_code==404


def test_transfer_foreign_target_and_corrupt_token_chain_no_partial_mutation(client):
    from app.models import Character,Token,Campaign,User
    gm,gid,sid,player,uid=setup(client)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        cid=_ws_send(g,'character.create',{'owner_id':uid})['payload']['character']['id']
        async def seed():
            async with persistence.SessionLocal() as db:
                campaign=Campaign(name='Foreign B2');db.add(campaign);await db.flush()
                scene=Scene(campaign_id=campaign.id,name='Foreign');db.add(scene)
                user=User(campaign_id=campaign.id,name='Foreign',password_hash='synthetic');db.add(user);await db.flush()
                token=Token(scene_id=scene.id,character_id=cid,owner_id=uid,hp=7,state_json='{}');db.add(token);await db.commit()
                return token.id,user.id
        tid,foreign=client.portal.call(seed)
        async def state():
            async with persistence.SessionLocal() as db:
                c=await db.get(Character,cid);t=await db.get(Token,tid)
                return (c.owner_id,c.data_json,t.owner_id,t.scene_id,t.hp,t.state_json)
        before=client.portal.call(state)
        try:
            for payload in ({'id':cid,'owner_id':foreign},{'id':cid,'owner_id':gid},{'id':'foreign-id','owner_id':uid}):
                assert ask(g,'character.transfer_ownership',payload)['type']=='error'
                assert client.portal.call(state)==before
        finally:
            async def cleanup():
                async with persistence.SessionLocal() as db:
                    await db.delete(await db.get(Token,tid));await db.commit()
            client.portal.call(cleanup)


@pytest.mark.parametrize('kind',['companion_once','class_entitlement'])
def test_expired_grants_never_authorize_creation(client,monkeypatch,kind,finite_gameplay_grants):
    from datetime import datetime,timedelta,timezone
    from app import access_policy as policy
    gm,gid,sid,player,uid=setup(client)
    now=datetime.now(timezone.utc)
    monkeypatch.setattr(policy,'_now_utc',lambda:now)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        finite_reply=ask(g,'grant.create',{'user_id':uid,'grant_kind':kind,'source_ref':'reviewed-feature','expires_in_seconds':30})
        assert finite_reply['type']=='reply'
        finite_gameplay_grants(finite_reply['payload']['grant']['id'])
        barrier(g)
    monkeypatch.setattr(policy,'_now_utc',lambda:now+timedelta(seconds=30))
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p:
        p.receive_json();assert p.receive_json()['my_permissions']['companion.create'] is False
        assert ask(p,'character.create',{'system':'mob','role':'companion'})['type']=='error'
    assert not any(r[1] for r in grants(client,uid))


def test_permissions_http_expiry_after_dto_before_headers(client,monkeypatch,finite_gameplay_grants):
    from datetime import datetime,timedelta,timezone
    from app import access_policy as policy,main
    gm,gid,sid,player,uid=setup(client)
    now=datetime.now(timezone.utc)
    monkeypatch.setattr(policy,'_now_utc',lambda:now)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        finite_reply=ask(g,'grant.create',{'user_id':uid,'grant_kind':'companion_once','expires_in_seconds':30})
        assert finite_reply['type']=='reply'
        finite_gameplay_grants(finite_reply['payload']['grant']['id'])
        barrier(g)
    original=main.permissions_view
    formed=[]
    async def delayed(db,ctx):
        view=await original(db,ctx)
        formed.append(view)
        monkeypatch.setattr(policy,'_now_utc',lambda:now+timedelta(seconds=30))
        return view
    monkeypatch.setattr(main,'permissions_view',delayed)
    result=client.get('/api/campaign',headers=player)
    assert formed[0]['my_permissions']['companion.create'] is True
    assert result.status_code==401 and 'my_permissions' not in result.text


def test_import_only_pc_copy_pc_and_base_pc_hp_preserved(client):
    from pathlib import Path
    gm,gid,sid,player,uid=setup(client)
    source=(Path(__file__).parent/'fixtures'/'lss_sample.json').read_text()
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p:
        p.receive_json();p.receive_json()
        result=ask(p,'character.import',{'source':source,'system':'mob','role':'companion'})
        assert result['type']=='reply'
        char=result['payload']['character'];cid=char['id']
        assert char['system']=='dnd5e' and char['owner_id']==uid
        barrier(p)
        assert ask(p,'character.import',{'source':source,'owner_id':gid})['type']=='error'
        copied=ask(p,'character.copy',{'id':cid})
        assert copied['type']=='reply' and copied['payload']['character']['owner_id']==uid
        barrier(p)
        assert _ws_send(p,'character.update',{'id':cid,'set':{'vitals.hp.current':9}})['type']=='character'


@pytest.mark.parametrize('key', [None, '', 'x'*65])
def test_companion_once_rejects_missing_empty_or_oversized_request_key(client,key):
    gm,gid,sid,player,uid=setup(client)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        assert ask(g,'grant.create',{'user_id':uid,'grant_kind':'companion_once'})['type']=='reply'
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p:
        p.receive_json();p.receive_json()
        p.send_json({'id':key,'name':'character.create','payload':{'system':'mob','role':'companion'}})
        while True:
            msg=p.receive_json()
            if msg.get('cmd_id')==key and msg['type']=='error':break
    assert not any(row[1] for row in grants(client,uid))
