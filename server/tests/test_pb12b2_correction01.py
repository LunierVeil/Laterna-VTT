"""Correction 01: deterministic real WS, expiry time and active combat."""
from datetime import datetime,timedelta,timezone
import json
import pytest
from sqlalchemy import select
from app import main,access_policy as policy,db as persistence
from app.models import Scene,Token,Character
from .test_gameplay_permissions_b2 import client,setup,ask,barrier


def drain(client):
    import asyncio
    from app.hub import hub
    from app.campaign_lifecycle import operation
    async def finish():
        async with operation():
            receipts=[d.last_receipt for d in hub._deliveries.values() if not d.retired and d.last_receipt is not None]
        async with asyncio.timeout(5):
            assert all(await asyncio.gather(*receipts))
    client.portal.call(finish)


@pytest.fixture(autouse=True)
def restore_toggles_under_admission(client):
    from app.models import CampaignPermission
    from sqlalchemy import delete
    from app.campaign_lifecycle import operation,commit
    async def capture():
        async with persistence.SessionLocal() as db:
            return [dict(campaign_id=r.campaign_id,permission_key=r.permission_key,enabled=r.enabled,updated_at=r.updated_at) for r in await db.scalars(select(CampaignPermission))]
    original=client.portal.call(capture)
    yield
    async def restore():
        async with operation():
            async with persistence.SessionLocal() as db:
                await db.execute(delete(CampaignPermission))
                db.add_all([CampaignPermission(**r) for r in original])
                await commit(db)
    client.portal.call(restore)


@pytest.mark.parametrize('kind',['companion_once','class_entitlement'])
def test_connected_gameplay_expiry_updates_all_tabs_once(client,monkeypatch,kind,finite_gameplay_grants):
    gm,gid,sid,player,uid=setup(client)
    now=datetime.now(timezone.utc);clock=[now]
    monkeypatch.setattr(policy,'_now_utc',lambda:clock[0])
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        finite_reply=ask(g,'grant.create',{'user_id':uid,'grant_kind':kind,'source_ref':'reviewed','expires_in_seconds':30})
        assert finite_reply['type']=='reply'
        finite_gameplay_grants(finite_reply['payload']['grant']['id'])
        drain(client)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as a,client.websocket_connect(f'/ws/scene/{sid}',headers=player) as b:
        for ws in (a,b):
            ws.receive_json();assert ws.receive_json()['my_permissions']['companion.create'] is True
            barrier(ws)
        clock[0]=now+timedelta(seconds=300) # delayed tick, not sliding-window
        client.portal.call(main.notify_expired_temp_grants)
        for ws in (a,b):
            key='expiry-barrier';ws.send_json({'name':'chat.say','payload':{'text':key}})
            seen=[]
            while True:
                m=ws.receive_json()
                if m['type']=='chat' and m['message']['text']==key:break
                if m['type']=='permissions.updated':seen.append(m)
            assert len(seen)==1 and seen[0]['my_permissions']['companion.create'] is False
        client.portal.call(main.notify_expired_temp_grants)
        for ws in (a,b):
            ws.send_json({'name':'chat.say','payload':{'text':'repeat-barrier'}})
            while True:
                m=ws.receive_json()
                assert m['type']!='permissions.updated'
                if m['type']=='chat' and m['message']['text']=='repeat-barrier':break
        drain(client)


@pytest.mark.parametrize('scope',['owned_by_previous','none'])
def test_active_combat_transfer_preserves_state_and_updates_owner(client,scope):
    gm,gid,sid,player,uid=setup(client)
    from .test_access_policy_b1 import _create_player,_ws_send
    other,oid=_create_player(client,gm,sid,'Combat correction '+scope)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        ask(g,'combat.end',{})
        cid=_ws_send(g,'character.create',{'system':'mob','role':'companion','owner_id':uid})['payload']['character']['id']
        _ws_send(g,'character.update',{'id':cid,'set':{'hp.max':20,'slots':{'1':{'total':2}}}})
        resource=_ws_send(g,'character.list',{'id':cid,'path':'resources','op':'add','item':{'name':'Preserved','max':3}})['character']['data']['resources'][0]['id']
        token=ask(g,'token.add',{'x':35,'y':35,'character_id':cid})['payload']['token']['id']
        for payload in ({'op':'damage','amount':3},{'op':'temp_hp','amount':4},{'op':'resource','resource_id':resource,'value':2},{'op':'slot','level':1,'value':1}):
            assert ask(g,'token.state',{'id':token,**payload})['type']=='event'
        async def preserved():
            async with persistence.SessionLocal() as db:
                t=await db.get(Token,token);c=await db.get(Character,cid);s=await db.get(Scene,sid)
                return (t.id,t.scene_id,t.hp,t.state_json,c.id,c.data_json,s.seq)
        original=client.portal.call(preserved)
        entry=ask(g,'combat.add',{'token_id':token})['payload']['combat']['entries'][-1]['id']
        ask(g,'combat.roll',{'entry_id':entry,'bonus':3});ask(g,'combat.next',{})
        original=client.portal.call(preserved)
        before=client.get(f'/api/scenes/{sid}',headers=gm).json()['combat']
        for owner in (oid,gid):
            assert ask(g,'character.transfer_ownership',{'id':cid,'owner_id':owner,'token_scope':scope})['type']=='reply'
            fresh=client.get(f'/api/scenes/{sid}',headers=gm).json()['combat']
            expected=owner if scope=='owned_by_previous' else uid
            assert next(e for e in fresh['entries'] if e['id']==entry)['owner_id']==expected
            for old,new in zip(before['entries'],fresh['entries']):
                assert {k:v for k,v in old.items() if k!='owner_id'}=={k:v for k,v in new.items() if k!='owner_id'}
            assert (fresh['round'],fresh['current'])==(before['round'],before['current'])
            assert client.portal.call(preserved)==original
            with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as fresh_ws:
                snapshot=fresh_ws.receive_json();fresh_ws.receive_json()
                assert snapshot['scene']['combat']==fresh
                drain(client)
        drain(client)


@pytest.mark.parametrize('kind',['companion_once','class_entitlement'])
@pytest.mark.parametrize('basis',['none','grant','campaign','allow','deny'])
def test_connected_expiry_preserves_alternative_bases_without_extra_frames(client,monkeypatch,kind,basis,finite_gameplay_grants):
    gm,gid,sid,player,uid=setup(client)
    now=datetime.now(timezone.utc);clock=[now]
    monkeypatch.setattr(policy,'_now_utc',lambda:clock[0])
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        finite_reply=ask(g,'grant.create',{'user_id':uid,'grant_kind':kind,'source_ref':'reviewed','expires_in_seconds':30})
        finite_gameplay_grants(finite_reply['payload']['grant']['id'])
        if basis=='grant':ask(g,'grant.create',{'user_id':uid,'grant_kind':'class_entitlement','source_ref':'permanent'})
        if basis=='campaign':ask(g,'permission.set',{'permission_key':'companion.create','enabled':True})
        if basis in ('allow','deny'):ask(g,'permission.set',{'permission_key':'companion.create','user_id':uid,'effect':basis})
        drain(client)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p:
        p.receive_json();assert p.receive_json()['my_permissions']['companion.create']==(basis!='deny')
        barrier(p);clock[0]=now+timedelta(days=1)
        client.portal.call(main.notify_expired_temp_grants)
        p.send_json({'name':'chat.say','payload':{'text':'end-expiry'}})
        frames=[]
        while True:
            msg=p.receive_json()
            if msg['type']=='chat' and msg['message']['text']=='end-expiry':break
            if msg['type']=='permissions.updated':frames.append(msg)
        assert len(frames)==(1 if basis=='none' else 0)
        if frames:assert frames[0]['my_permissions']['companion.create'] is False
        drain(client)


def test_companion_evaluation_crossing_expiry_is_coherent_and_refuses_safely(client,monkeypatch,finite_gameplay_grants):
    from app.campaign_context import resolve
    from app.command_support import CommandError
    from app.models import Campaign
    from app.hub import hub
    gm,gid,sid,player,uid=setup(client)
    now=datetime.now(timezone.utc)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        finite_reply=ask(g,'grant.create',{'user_id':uid,'grant_kind':'companion_once','expires_in_seconds':30})
        finite_gameplay_grants(finite_reply['payload']['grant']['id'])
        drain(client)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p:
        p.receive_json();p.receive_json();barrier(p)
        calls=[]
        def advancing():
            calls.append(1)
            return now if len(calls)==1 else now+timedelta(minutes=1)
        async def verify():
            actor=next(a for _,_,a in hub.transports() if a.id==uid)
            async with persistence.SessionLocal() as db:
                campaign=await db.get(Campaign,actor.campaign_id)
                monkeypatch.setattr(policy,'_now_utc',advancing)
                grant=await policy.companion_basis(db,campaign,actor,'time-boundary')
                assert grant is not None and len(calls)==1
                with pytest.raises(CommandError,match='запрещено'):
                    await policy.companion_basis(db,campaign,actor,'expired')
        client.portal.call(verify)
        drain(client)
