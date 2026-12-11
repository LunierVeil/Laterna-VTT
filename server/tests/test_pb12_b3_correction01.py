"""B3-F02: real mutation refusals, publication privacy and management stamps."""
import json
from uuid import uuid4

import pytest
from starlette.websockets import WebSocketDisconnect

from app import access_policy as policy, db as persistence, main
from app.campaign_context import resolve
from app.gameplay_visibility import Witnessed
from app.handlers import CAMPAIGN_HANDLERS
from app.hub import hub
from app.models import Character
from .test_gameplay_permissions_b2 import client, setup, ask, restore_campaign_toggles
from .test_access_policy_b1 import _create_player, _ws_send
from .test_pb12b2_correction01 import drain


def through_barrier(ws):
    marker='B3-'+uuid4().hex
    ws.send_json({'name':'chat.say','payload':{'text':marker}})
    frames=[]
    while True:
        msg=ws.receive_json()
        if msg['type']=='chat' and msg['message']['text']==marker:
            return frames
        frames.append(msg)


@pytest.mark.parametrize('mode',['gm_only','selected','all'])
def test_unauthorized_ws_mutations_and_private_create_edit_publications(client,mode):
    """AC01/02: nonselected; AC03: reader update AND delete; G209 real fanout."""
    gm,gid,sid,player,uid=setup(client)
    other,oid=_create_player(client,gm,sid,'Selected-'+uuid4().hex[:8])
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p, client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        p.receive_json();p.receive_json();g.receive_json();g.receive_json()
        cid=ask(g,'character.create',{'name':'B3 protected '+uuid4().hex})['payload']['character']['id']
        assert _ws_send(g,'character.update',{'id':cid,'set':{'notes':'PRIVATE-B3'}})['type']=='character'
        frames=through_barrier(p)
        assert cid not in json.dumps(frames), 'GM-only create/edit publication exposed ID'
        assert 'PRIVATE-B3' not in json.dumps(frames)
        if mode!='gm_only':
            assert ask(g,'acl.set',{'object_kind':'character','object_id':cid,'mode':mode,'user_ids':[oid] if mode=='selected' else []})['type']=='reply'
        drain(client)
        expected_status=200 if mode=='all' else 404
        assert client.get(f'/api/characters/{cid}',headers=player).status_code==expected_status
        before=client.get(f'/api/characters/{cid}',headers=gm).json()
        for name,payload in [('character.update',{'id':cid,'name':'Unauthorized change'}),('character.delete',{'id':cid})]:
            result=ask(p,name,payload)
            assert result['type']=='error', result
            assert cid not in json.dumps(result), 'refusal revealed protected identity'
        assert client.get(f'/api/characters/{cid}',headers=gm).json()==before
        # Publication after ACL selection remains hidden from a nonselected peer.
        assert _ws_send(g,'character.update',{'id':cid,'set':{'notes':'PRIVATE-EDIT-B3'}})['type']=='character'
        frames=through_barrier(p)
        if mode!='all':
            assert cid not in json.dumps(frames)
        assert 'PRIVATE-EDIT-B3' not in json.dumps(frames)
        drain(client)


def test_supported_character_note_reference_does_not_authorize_link_target(client):
    """PB12 supported text reference has no transitive read/write authority."""
    gm,gid,sid,player,uid=setup(client)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        secret=ask(g,'character.create',{'name':'Unlinked private target'})['payload']['character']['id']
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p:
        p.receive_json();p.receive_json()
        own=ask(p,'character.create',{'name':'Own linking sheet'})['payload']['character']['id']
        reference=f'[sheet](/api/characters/{secret})'
        assert _ws_send(p,'character.update',{'id':own,'set':{'notes':reference}})['type']=='character'
        assert client.get(f'/api/characters/{own}',headers=player).json()['data']['notes']==reference
        assert client.get(f'/api/characters/{secret}',headers=player).status_code==404
        assert ask(p,'character.update',{'id':secret,'name':'via-link'})['type']=='error'
        assert ask(p,'character.delete',{'id':secret})['type']=='error'
        async def policy_read():
            actor=next(a for _,_,a in hub.transports() if a.id==uid)
            async with persistence.SessionLocal() as db:
                ctx=await resolve(db,actor.session)
                chars=[await db.get(Character,id) for id in (own,secret)]
                refs=[policy.ResourceRef.from_character(c) for c in chars]
                assert await policy.filter_readable_refs(db,ctx,refs)=={('character',own)}
        client.portal.call(policy_read)
        drain(client)


def test_player_ws_campaign_and_permissions_hide_management_and_grant_ids(client):
    gm,gid,sid,player,uid=setup(client)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        grant=ask(g,'grant.create',{'user_id':uid,'grant_kind':'companion_once'})['payload']['grant']['id']
        drain(client)
        with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as p:
            p.receive_json();campaign=p.receive_json()
            assert campaign['type']=='campaign'
            assert 'permissions' not in campaign
            assert grant not in json.dumps(campaign)
            assert ask(g,'permission.set',{'permission_key':'map.draw','enabled':True})['type']=='reply'
            frames=through_barrier(p)
            updates=[m for m in frames if m['type']=='permissions.updated']
            assert updates, 'must exercise actual permissions.updated delivery'
            for msg in [campaign,*updates]:
                assert 'my_permissions' in msg
                assert 'permissions' not in msg
                encoded=json.dumps(msg)
                assert grant not in encoded
                assert all(key not in encoded for key in ('companion_grants','overrides','players'))
            drain(client)


@pytest.mark.parametrize('change',['create','revoke'])
def test_gm_management_digest_fences_changed_grant_identity_with_same_effective_permissions(client,monkeypatch,change):
    gm,gid,sid,player,uid=setup(client)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        assert ask(g,'permission.set',{'permission_key':'companion.create','enabled':True})['type']=='reply'
        grant=ask(g,'grant.create',{'user_id':uid,'grant_kind':'companion_once'})['payload']['grant']['id']
        drain(client)
    before=client.get('/api/campaign',headers=gm).json()['permissions']
    name='grant.create' if change=='create' else 'grant.revoke'
    original=CAMPAIGN_HANDLERS[name]
    async def enqueue_before_commit(db,campaign,actor,payload):
        _,peer,viewer=next(t for t in hub.transports() if t[2].id==gid)
        ctx=await resolve(db,viewer.session)
        stale=Witnessed({'type':'permissions.updated',**await policy.permissions_view(db,ctx)},None,access_stamp=await policy.permissions_stamp(db,ctx))
        # Same controlled admission/queued-frame harness as B2. The real handler
        # commits before this frame's actual-send guard may publish its contents.
        assert await hub.send(peer,stale)
        return await original(db,campaign,actor,payload)
    monkeypatch.setitem(CAMPAIGN_HANDLERS,name,enqueue_before_commit)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        payload={'user_id':uid,'grant_kind':'companion_once'} if change=='create' else {'grant_id':grant}
        g.send_json({'id':str(uuid4()),'name':name,'payload':payload})
        with pytest.raises(WebSocketDisconnect) as closed:
            while True:
                msg=g.receive_json()
                assert msg['type']!='permissions.updated', 'stale GM management frame reached actual send'
        assert closed.value.code==1013
    after=client.get('/api/campaign',headers=gm).json()['permissions']
    assert after['players']==before['players'], 'effective permission intentionally unchanged'
    assert after['companion_grants']!=before['companion_grants']
    assert len(after['companion_grants'])==len(before['companion_grants'])+(1 if change=='create' else -1)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();fresh=g.receive_json()
        assert fresh['permissions']==after
        drain(client)


def test_gm_management_http_freshness_includes_expiring_grant_identity(client,monkeypatch):
    from datetime import datetime,timedelta,timezone
    gm,gid,sid,player,uid=setup(client)
    now=datetime.now(timezone.utc)
    monkeypatch.setattr(policy,'_now_utc',lambda:now)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as g:
        g.receive_json();g.receive_json()
        assert ask(g,'permission.set',{'permission_key':'companion.create','enabled':True})['type']=='reply'
        grant=ask(g,'grant.create',{'user_id':uid,'grant_kind':'companion_once','expires_in_seconds':30})['payload']['grant']['id']
        drain(client)
    original=main.permissions_view
    formed=[]
    async def delayed(db,ctx):
        view=await original(db,ctx)
        formed.append(view)
        monkeypatch.setattr(policy,'_now_utc',lambda:now+timedelta(seconds=30))
        return view
    monkeypatch.setattr(main,'permissions_view',delayed)
    response=client.get('/api/campaign',headers=gm)
    assert formed[0]['permissions']['players'][uid]['companion.create'] is True
    assert any(g['id']==grant for g in formed[0]['permissions']['companion_grants'])
    assert response.status_code==401
    assert 'permissions' not in response.json() and grant not in response.text
