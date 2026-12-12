"""Producer teardown → restored time → real consumer handshake, no retry."""
from datetime import timedelta
import json

import pytest
from starlette.websockets import WebSocketDisconnect

from app import access_policy as policy,db as persistence,main
from app.campaign_context import resolve
from app.models import AccessGrant
from .conftest import finite_gameplay_grant_scope
from .test_gameplay_permissions_b2 import client,setup,ask,restore_campaign_toggles
from .test_pb12b2_correction01 import drain
from .test_pb12_b3 import test_connected_gm_management_expires_once_with_existing_notifier as producer


@pytest.mark.parametrize('kind',['companion_once','class_entitlement'])
def test_finite_producer_cleanup_precedes_clock_restore_and_consumer(client,monkeypatch,kind,finite_gameplay_grants):
    # A finite row that belongs to a different owner/scope must remain intact.
    wall=[policy._now_utc()]
    monkeypatch.setattr(policy,'_now_utc',lambda:wall[0])
    gm,gid,sid,player,uid=setup(client)
    with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as ws:
        ws.receive_json();ws.receive_json()
        sentinel=ask(ws,'grant.create',{'user_id':uid,'grant_kind':'class_entitlement','source_ref':'unrelated-fixture','expires_in_seconds':3600})['payload']['grant']['id']
        finite_gameplay_grants(sentinel)
        drain(client)
    owned=[]
    async def row(grant_id):
        async with persistence.SessionLocal() as db:
            r=await db.get(AccessGrant,grant_id)
            return {c.name:getattr(r,c.name) for c in r.__table__.columns} if r else None
    sentinel_before=client.portal.call(row,sentinel)
    # Exercise the actual existing producer, changing only the kind of its
    # finite assignment. Both kinds contribute to GM management witnesses.
    from app.handlers import CAMPAIGN_HANDLERS
    create=CAMPAIGN_HANDLERS['grant.create']
    async def assign(db,campaign,actor,payload):
        if payload.get('expires_in_seconds')==30:
            payload={**payload,'grant_kind':kind,'source_ref':'isolation-producer'}
        return await create(db,campaign,actor,payload)
    monkeypatch.setitem(CAMPAIGN_HANDLERS,'grant.create',assign)
    with monkeypatch.context() as producer_clock:
        with finite_gameplay_grant_scope(client) as track:
            def own(grant_id):
                owned.append(grant_id)
                return track(grant_id)
            producer(client,producer_clock,own)
            data=client.portal.call(row,owned[0])
            assert data['grant_kind']==kind
            assert policy._now_utc().replace(tzinfo=None)>data['expires_at'].replace(tzinfo=None)
        # Cleanup must complete while the producer clock is still expired.
        producer_time=policy._now_utc()
        assert client.portal.call(row,owned[0]) is None
    # Real-time restoration would revive this exact row if it were retained.
    expires=data['expires_at'].replace(tzinfo=wall[0].tzinfo)
    assert wall[0]<expires<producer_time
    trace={}
    original_send=main.send_initial
    async def crossing(ws,scene_id,actor,message,**kwargs):
        if message['type']=='campaign' and not trace:
            delivery=kwargs['transport']
            assert delivery.last_receipt.done() and delivery.last_receipt.result()
            assert not delivery.queue
            captured=message['permissions']
            wall[0]=expires+timedelta(seconds=1)
            async with main.projection_session() as db:
                ctx=await resolve(db,actor.session)
                fresh=(await policy.permissions_view(db,ctx))['permissions']
            trace.update(grant_id=owned[0],user_id=data['user_id'],
                captured_ids=[g['id'] for g in captured['companion_grants']],
                fresh_ids=[g['id'] for g in fresh['companion_grants']],
                before_player=captured['players'][data['user_id']],after_player=fresh['players'][data['user_id']])
        return await original_send(ws,scene_id,actor,message,**kwargs)
    monkeypatch.setattr(main,'send_initial',crossing)
    try:
        with client.websocket_connect(f'/ws/scene/{sid}',headers=gm) as ws:
            assert ws.receive_json()['type']=='snapshot'
            assert ws.receive_json()['type']=='campaign'
            drain(client)
    except WebSocketDisconnect as exc:
        pytest.fail(f'unexpected initial close {exc.code}; exact producer diff: {json.dumps(trace,sort_keys=True)}')
    assert trace['before_player']==trace['after_player']
    assert trace['captured_ids']==trace['fresh_ids']
    assert client.portal.call(row,owned[0]) is None
    assert client.portal.call(row,sentinel)==sentinel_before
