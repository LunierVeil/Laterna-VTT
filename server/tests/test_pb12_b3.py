"""B3 authoritative management projection: real HTTP and SQLite."""
from .test_gameplay_permissions_b2 import client,setup,ask,restore_campaign_toggles


def test_management_projection_is_gm_only_and_tracks_once_grants(client):
    gm,gid,sid,player,uid=setup(client)
    before=client.get('/api/campaign',headers=gm).json()['permissions']
    assert before['players'][uid]['map.ping'] is True
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as ws:
        ws.receive_json();ws.receive_json()
        grant=ask(ws,'grant.create',{'user_id':uid,'grant_kind':'companion_once'})['payload']['grant']['id']
        view=client.get('/api/campaign',headers=gm).json()['permissions']
        assert view['players'][uid]['companion.create'] is True
        assert any(g['id']==grant for g in view['companion_grants'])
        assert 'permissions' not in client.get('/api/campaign',headers=player).json()
        assert ask(ws,'grant.revoke',{'grant_id':grant})['type']=='reply'
        assert not any(g['id']==grant for g in client.get('/api/campaign',headers=gm).json()['permissions']['companion_grants'])


def test_connected_gm_management_expires_once_with_existing_notifier(client,monkeypatch,finite_gameplay_grants):
    from datetime import datetime,timedelta,timezone
    from app import access_policy as policy,main
    from .test_pb12b2_correction01 import drain
    gm,gid,sid,player,uid=setup(client)
    now=datetime.now(timezone.utc);clock=[now]
    monkeypatch.setattr(policy,'_now_utc',lambda:clock[0])
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as ws:
        ws.receive_json();ws.receive_json()
        gid=finite_gameplay_grants(ask(ws,'grant.create',{'user_id':uid,'grant_kind':'companion_once','expires_in_seconds':30})['payload']['grant']['id'])
        drain(client)
        clock[0]=now+timedelta(seconds=300)
        client.portal.call(main.notify_expired_temp_grants)
        ws.send_json({'name':'chat.say','payload':{'text':'gm-expiry-barrier'}})
        latest=None
        while True:
            msg=ws.receive_json()
            if msg['type']=='permissions.updated':latest=msg['permissions']
            if msg['type']=='chat' and msg['message']['text']=='gm-expiry-barrier':break
        assert latest is not None
        assert latest['players'][uid]['companion.create'] is False
        assert all(g['id']!=gid for g in latest['companion_grants'])
        drain(client)


def test_typed_reference_identity_does_not_expand_character_access(client):
    from app import db as persistence,access_policy as policy
    from app.models import Character
    from app.campaign_context import resolve
    from app.hub import hub
    from .test_access_policy_b1 import _ws_send
    gm,gid,sid,player,uid=setup(client)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=player) as ws:
        ws.receive_json();ws.receive_json()
        cid=_ws_send(ws,'character.create',{'name':'Typed identity'})['payload']['character']['id']
        async def verify():
            actor=next(a for _,_,a in hub.transports() if a.id==uid)
            async with persistence.SessionLocal() as db:
                ctx=await resolve(db,actor.session);char=await db.get(Character,cid)
                refs=[policy.ResourceRef.from_character(char),policy.ResourceRef('material',cid,char.campaign_id)]
                assert await policy.filter_readable_refs(db,ctx,refs)=={('character',cid)}
        client.portal.call(verify)


def test_temporary_character_show_preserves_active_combat(client):
    from app import db as persistence
    from app.models import Scene
    from .test_access_policy_b1 import _ws_send
    from .test_pb12b2_correction01 import drain
    gm,gid,sid,player,uid=setup(client)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as ws:
        ws.receive_json();ws.receive_json()
        cid=_ws_send(ws,'character.create',{'name':'Shown during combat','system':'mob'})['payload']['character']['id']
        tid=ask(ws,'token.add',{'x':35,'y':35,'character_id':cid})['payload']['token']['id']
        ask(ws,'combat.add',{'token_id':tid});ask(ws,'combat.next',{})
        async def state():
            async with persistence.SessionLocal() as db:
                s=await db.get(Scene,sid);return s.seq,s.combat_json
        before=client.portal.call(state)
        assert ask(ws,'grant.create',{'user_id':uid,'grant_kind':'object_temp','target_kind':'character','target_id':cid,'expires_in_seconds':60})['type']=='reply'
        assert client.portal.call(state)==before
        assert client.get(f'/api/characters/{cid}',headers=player).status_code==200
        drain(client)
