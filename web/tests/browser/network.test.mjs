import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { resolve } from 'node:path';
import { randomUUID } from 'node:crypto';
import { browser, base, api, gm, player, sceneId, control, setSceneId,
  until, probe, command, pageFor, openSheet, closeSheet, scene, capture,
  stageToken, atToken, nextToken } from './fixture.mjs';


test('B06: portrait edits and mob deletion update both live scenes after automatic reconnect',{timeout:90000},async()=>{
  const early=(await command('token.add',{x:105,y:105,name:'Buffered session token'})).payload.token;
  const master=await pageFor(gm,{trackSockets:true,beforeStageMount:async p=>{
    const start=p.received.length;
    await command('token.move',{id:early.id,x:175,y:105});
    await command('token.move',{id:early.id,x:245,y:175});
    await until(()=>p.received.slice(start).filter(m=>m.name==='token.moved'&&m.payload.id===early.id).length===2,'ordered events arrive before mount');
    assert.equal(await p.locator('canvas').count(),0);
  }}), observer=await pageFor(player);const frames=observer.received;
  await until(async()=>{const t=await stageToken(master,early.id);return t?.data.x===245&&t.data.y===175;},'snapshot then ordered events replay after mount');
  assert.equal(await master.evaluate(()=>window.observedStages.filter(s=>s.isAlive&&s.app.canvas.isConnected).length),1,'one live renderer');
  assert.equal(await master.evaluate(()=>window.sceneSockets.filter(s=>s.readyState===1).length),1,'one live app connection');
  const firstSocket=await master.evaluate(()=>window.sceneSockets.findIndex(s=>s.readyState===1));
  const c=(await command('character.create',{name:'Portrait mob',system:'mob'})).payload.character;
  await command('character.update',{id:c.id,set:{'hp.max':8}});
  // Upload a real PNG through the application endpoint (not a synthetic URL).
  const png=await master.locator('canvas').screenshot();
  const upload=await gm.request.post(`${api}/api/uploads`,{data:png,headers:{'Content-Type':'image/png'}});assert.equal(upload.status(),200);const url=(await upload.json()).url;
  const plain=(await command('token.add',{x:245,y:245,character_id:c.id})).payload.token;
  const own=(await command('token.add',{x:385,y:245,character_id:c.id,image_url:url})).payload.token;
  await command('character.update',{id:c.id,set:{portrait:url}});
  for(const p of [master,observer]) await until(async()=> (await stageToken(p,plain.id))?.image===url && (await stageToken(p,plain.id))?.imageVisible,'portrait texture rendered');
  // PB13: catalog requests a protected derivative; scene textures retain originals.
  const derivative = `/api/media/${url.split('/').pop()}/thumbnail`;
  await master.getByRole('tab',{name:'Персонажи',exact:true}).click();
  await master.getByRole('tab',{name:'Мобы и NPC',exact:true}).click();
  const avatar = master.locator(`.mob-avatar img[src^="${derivative}"]`);
  await until(()=>avatar.evaluateAll(images=>images.some(img=>img.complete&&img.naturalWidth>0)),'protected catalog thumbnail loaded');
  assert.equal((await gm.request.get(`${api}${derivative}`)).status(),200);
  // A visible token source also authorizes derivative reads.
  assert.equal((await player.request.get(`${api}${derivative}`)).status(),200);
  assert.equal((await(await gm.request.get(`${api}/api/characters/${c.id}`)).json()).data.portrait,url);

  assert.ok(frames.some(m=>m.type==='tokens_refresh'));
  assert.equal(frames.some(m=>m.type==='character'&&m.character.id===c.id),false,'mob sheet stays private');
  assert.ok(frames.some(m=>m.type==='snapshot'&&m.scene.tokens.some(t=>t.id===plain.id&&t.portrait_url===url)));
  await command('character.update',{id:c.id,set:{portrait:null}});
  for(const p of [master,observer]) {
    await until(async()=> (await stageToken(p,plain.id))?.image===null,'portrait cleared');
    assert.equal((await stageToken(p,own.id)).image,url,'own image preserved');
  }
  await until(()=>master.evaluate(id=>window.observedStage.tokens.has(id),plain.id),'master token');
  await master.evaluate(id=>window.observedStage.select(id),plain.id);
  assert.equal((await stageToken(master,plain.id)).hpVisible,true);
  // A scene snapshot alone cannot repair private sheets missed while offline.
  // Keep the valid session/React sheet host and hold only its reconnect transport.
  await openSheet(master,c.id);
  const epoch=await master.evaluate(async()=> (await import('/src/state/store.ts')).useUi.getState().sessionEpoch);
  let releaseUpdate;
  const updateGate=new Promise(resolve=>{releaseUpdate=resolve;});
  await master.routeWebSocket('**/ws/scene/**',async ws=>{await updateGate;ws.connectToServer();});
  await master.evaluate(()=>new Promise(resolve=>{const ws=window.sceneSockets.find(s=>s.readyState===1);ws.addEventListener('close',()=>resolve(),{once:true});ws.close();}));
  await command('character.update',{id:c.id,name:'Saved while disconnected'});
  assert.notEqual(await master.evaluate(async id=>(await import('/src/state/store.ts')).useUi.getState().characters[id]?.name,c.id),'Saved while disconnected','the private update was genuinely missed');
  releaseUpdate();
  await until(()=>master.evaluate(async id=>(await import('/src/state/store.ts')).useUi.getState().characters[id]?.name==='Saved while disconnected',c.id),'same-session catalog refresh after missed update');
  assert.equal(await master.evaluate(async()=> (await import('/src/state/store.ts')).useUi.getState().sessionEpoch),epoch);
  assert.equal(await master.evaluate(async()=> (await import('/src/state/store.ts')).useUi.getState().openCharacterId),c.id);
  let releaseDelete;
  const deleteGate=new Promise(resolve=>{releaseDelete=resolve;});
  await master.routeWebSocket('**/ws/scene/**',async ws=>{await deleteGate;ws.connectToServer();});
  await master.evaluate(()=>new Promise(resolve=>{const ws=window.sceneSockets.find(s=>s.readyState===1);ws.addEventListener('close',()=>resolve(),{once:true});ws.close();}));
  await command('character.delete',{id:c.id});
  assert.ok(await master.evaluate(async id=>Boolean((await import('/src/state/store.ts')).useUi.getState().characters[id]),c.id),'the deletion was genuinely missed before reconnect');
  releaseDelete();
  await until(()=>master.evaluate(async id=>{const state=(await import('/src/state/store.ts')).useUi.getState();return !state.characters[id]&&state.openCharacterId===null;},c.id),'same-session catalog refresh removes deleted sheet');
  assert.equal(await master.evaluate(async()=> (await import('/src/state/store.ts')).useUi.getState().sessionEpoch),epoch);
  for(const p of [master,observer]) await until(async()=>{const t=await stageToken(p,plain.id);return t&&t.data.character_id===null&&!t.hpVisible;},'detached rendered token');
  assert.equal((await stageToken(observer,own.id)).image,url);
  assert.ok(frames.some(m=>m.type==='snapshot'&&m.scene.tokens.some(t=>t.id===plain.id&&t.character_id===null&&t.hp===null)));
  assert.equal(await master.evaluate(i=>window.sceneSockets[i].readyState,firstSocket),3,'old connection closed after resync');
  assert.equal(await master.evaluate(()=>window.sceneSockets.filter(s=>s.readyState===1).length),1,'reconnect leaves one live connection');
  // PB13 acceptance: isolated, unplaced Character; no token/background alternative.
  const secret=(await command('character.create',{name:'PB13 revoke portrait'})).payload.character;
  const mediaUpload=await gm.request.post(`${api}/api/uploads`,{data:await master.locator('canvas').screenshot(),headers:{'Content-Type':'image/png'}});
  assert.equal(mediaUpload.status(),200);const source=(await mediaUpload.json()).url;
  await command('character.update',{id:secret.id,set:{portrait:source}});
  const thumb=`/api/media/${source.split('/').pop()}/thumbnail`,preview=thumb.replace('/thumbnail','/preview');
  assert.equal((await player.request.get(`${api}${thumb}`)).status(),404);
  const uid=(await(await player.request.get(`${api}/api/me`)).json()).id;
  await command('acl.set',{object_kind:'character',object_id:secret.id,mode:'selected',user_ids:[uid]});
  await until(()=>observer.evaluate(async id=>!!(await import('/src/state/store.ts')).useUi.getState().characters[id],secret.id),'selected authoritative Character');
  // Existing player portrait UI retains its canonical src. Test transport uses
  // the protected thumbnail bytes, since production thumbnail catalog is GM-only.
  await observer.route(`**${source}*`,async route=>{
    const response=await observer.request.get(`${api}${thumb}`);
    await route.fulfill({response});
  });
  await openSheet(observer,secret.id);
  await until(()=>observer.locator(`img[src*="${source}"]`).evaluateAll(es=>es.some(e=>e.complete&&e.naturalWidth>0)),'player decoded protected thumbnail in portrait UI');
  assert.equal((await player.request.get(`${api}${preview}`)).status(),200);
  await command('acl.set',{object_kind:'character',object_id:secret.id,mode:'gm_only'});
  await until(()=>observer.evaluate(async id=>{const s=(await import('/src/state/store.ts')).useUi.getState();return !s.characters[id]&&s.openCharacterId!==id;},secret.id),'authoritative final-basis revoke purges sheet');
  assert.equal(await observer.locator(`img[src*="${source}"]`).count(),0);
  for(const path of [thumb,preview])assert.equal((await player.request.get(`${api}${path}`)).status(),404);
  await observer.reload();
  await until(()=>observer.evaluate(async()=>(await import('/src/state/store.ts')).useUi.getState().connected),'authorized reload/reconnect');
  assert.equal(await observer.evaluate(async id=>!!(await import('/src/state/store.ts')).useUi.getState().characters[id],secret.id),false);
  assert.equal(await observer.locator(`img[src*="${source}"]`).count(),0);
  for(const path of [thumb,preview])assert.equal((await player.request.get(`${api}${path}`)).status(),404);
  await command('character.delete',{id:secret.id});
  await master.close();await observer.close();
});

test('PB12 REG-28: real expiry 1013 purges sheet, scene, caches and delayed HTTP before authorized reconnect',{timeout:45000},async()=>{
  const p=await pageFor(player,{trackSockets:true});await probe(p,sceneId);
  const privateChar=(await command('character.create',{name:'Expiry private sheet',system:'mob'})).payload.character;
  const token=(await command('token.add',{x:735,y:735,character_id:privateChar.id})).payload.token;
  await until(()=>stageToken(p,token.id),'token before security disconnect');
  await command('grant.create',{user_id:(await (await player.request.get(`${api}/api/me`)).json()).id,grant_kind:'object_temp',target_kind:'character',target_id:privateChar.id,expires_in_seconds:5});
  await until(()=>p.evaluate(async id=>!!(await import('/src/state/store.ts')).useUi.getState().characters[id],privateChar.id),'temporary private DTO');
  await openSheet(p,privateChar.id);
  await p.evaluate(id=>window.observedStage.select(id),token.id);
  let releaseRead,readCaptured;const readGate=new Promise(r=>releaseRead=r),captured=new Promise(r=>readCaptured=r);
  await p.route('**/api/characters',async route=>{
    const response=await route.fetch();const body=await response.body();readCaptured();await readGate;
    await route.fulfill({response,body});
  });
  await p.evaluate(async()=>{window.delayedCatalog=(await import('/src/app/session/useCampaignScene.ts')).loadCharacters();});
  await captured;
  let releaseReconnect;const reconnectGate=new Promise(r=>releaseReconnect=r);
  await p.routeWebSocket('**/ws/scene/**',async ws=>{await reconnectGate;ws.connectToServer();});
  await p.evaluate(()=>{window.securityCloses=[];for(const ws of window.sceneSockets)ws.addEventListener('close',e=>window.securityCloses.push(e.code));});
  await until(()=>p.evaluate(()=>window.securityCloses.includes(1013)),'server expiry security close',12000);
  const check=()=>p.evaluate(async()=>{
    const s=(await import('/src/state/store.ts')).useUi.getState(),stage=window.observedStage;
    return {characters:Object.keys(s.characters),open:s.openCharacterId,selected:s.selected,messages:s.messages.length,combat:s.combat,
      tokens:stage.tokens.size,walls:stage.walls.size,previews:stage.movementPreviews.size,media:stage.mediaResources.size,background:s.background};
  });
  const empty={characters:[],open:null,selected:null,messages:0,combat:null,tokens:0,walls:0,previews:0,media:0,background:null};
  await until(async()=>JSON.stringify(await check())===JSON.stringify(empty),'immediate full security purge');
  releaseRead();await p.evaluate(()=>window.delayedCatalog.settled);
  assert.deepEqual(await check(),empty,'late authorized-before-expiry HTTP cannot restore private DTO');
  const start=p.received.length;releaseReconnect();
  await until(()=>p.received.slice(start).some(m=>m.type==='snapshot'),'authorized reconnect');
  await until(()=>stageToken(p,token.id),'independently authorized token restored');
  assert.equal(await p.evaluate(async id=>!!(await import('/src/state/store.ts')).useUi.getState().characters[id],privateChar.id),false);
  await p.close();await command('token.remove',{id:token.id});await command('character.delete',{id:privateChar.id});
});

test('PB12B2 F01: drained ownership transfer purges private instances before reconnect',{timeout:120000},async()=>{
  const uid=(await (await player.request.get(`${api}/api/me`)).json()).id;
  for(const scope of ['owned_by_previous','none'])for(const reader of [false,true]){
    const c=(await command('character.create',{system:'mob',role:'companion',owner_id:uid,name:`Purge ${scope} ${reader}`})).payload.character;
    await command('character.update',{id:c.id,set:{'hp.max':20,slots:{'1':{total:2}},notes:'former owner private'}});
    const resource=(await command('character.list',{id:c.id,path:'resources',op:'add',item:{name:'Charge',max:3}})).character.data.resources.find(r=>r.name==='Charge').id;
    if(reader)await command('acl.set',{object_kind:'character',object_id:c.id,mode:'all'});
    const token=(await command('token.add',{x:735,y:735,character_id:c.id})).payload.token;
    for(const payload of [{op:'damage',amount:3},{op:'temp_hp',amount:4},{op:'resource',resource_id:resource,value:2},{op:'slot',level:1,value:1}])await command('token.state',{id:token.id,...payload});
    const pages=[await pageFor(player,{trackSockets:true}),await pageFor(player,{trackSockets:true})];
    let release;const reconnectGate=new Promise(r=>release=r);
    try{
      for(const p of pages){
        await until(()=>stageToken(p,token.id),'private instance rendered');await openSheet(p,c.id);
        await p.evaluate(id=>window.observedStage.select(id),token.id);
        const state=(await scene(p)).tokens.find(t=>t.id===token.id);
        assert.equal(state.hp,17);assert.equal(state.instance_state.temp_hp,4);
        assert.equal(state.instance_state.resources[resource],2);assert.equal(state.instance_state.slots['1'],1);
        const text=randomUUID();
        await p.evaluate(text=>window.sceneSockets.find(s=>s.readyState===1).send(JSON.stringify({name:'chat.say',payload:{text}})),text);
        await until(()=>p.received.some(m=>m.type==='chat'&&m.message.text===text),'all accepted publications drained');
        await p.routeWebSocket('**/ws/scene/**',async ws=>{await reconnectGate;ws.connectToServer();});
        await p.evaluate(()=>{window.transferClose=[];for(const ws of window.sceneSockets)ws.addEventListener('close',e=>window.transferClose.push(e.code));});
      }
      const gmId=(await (await gm.request.get(`${api}/api/me`)).json()).id;
      await command('character.transfer_ownership',{id:c.id,owner_id:gmId,token_scope:scope});
      for(const p of pages){
        await until(()=>p.evaluate(()=>window.transferClose.length>0),'transfer closes drained transport');
        assert.equal(await p.evaluate(()=>window.transferClose[0]),1013,'authorization downgrade requires security purge');
        await until(()=>p.evaluate(async()=>{const s=(await import('/src/state/store.ts')).useUi.getState(),stage=window.observedStage;return !s.connected&&Object.keys(s.characters).length===0&&s.selected===null&&s.openCharacterId===null&&s.combat===null&&stage.tokens.size===0&&stage.movementPreviews.size===0&&stage.mediaResources.size===0;}),'private state purged before reconnect');
      }
      release();
      for(const p of pages){
        await until(()=>p.evaluate(async()=> (await import('/src/state/store.ts')).useUi.getState().connected),'fresh authorized reconnect');
        await until(()=>stageToken(p,token.id),'fresh token projection');
        const t=(await scene(p)).tokens.find(t=>t.id===token.id);assert.equal(t.hp,null);assert.equal(t.instance_state,null);
        await until(()=>p.evaluate(async({id,reader})=>{const c=(await import('/src/state/store.ts')).useUi.getState().characters[id];return reader?c?.access_tier==='reader'&&!('notes' in c.data):!c;},{id:c.id,reader}),'current character access restored');
      }
    }finally{release();for(const p of pages)await p.close();await command('token.remove',{id:token.id});await command('character.delete',{id:c.id});}
  }
});

test('PB12B3: authoritative GM permissions, grants, ACL and transfer UI',{timeout:120000},async()=>{
  const master=await pageFor(gm,{trackSockets:true}),tab=await pageFor(gm),reader=await pageFor(player);
  let hold=null, held=[], acks=[], sent=[], reconnectGate=null;
  let inheritCommand=null, inheritCaptured=false, releaseInherit;
  const inheritDelivery=new Promise(resolve=>releaseInherit=resolve);
  await master.routeWebSocket('**/ws/scene/**',async ws=>{
    if(reconnectGate)await reconnectGate;
    const server=ws.connectToServer();
    ws.onMessage(raw=>{
      const cmd=JSON.parse(String(raw));sent.push(cmd);
      if(cmd.name==='permission.set'&&cmd.payload.user_id&&cmd.payload.effect===null)inheritCommand=cmd;
      server.send(raw);
    });
    server.onMessage(async raw=>{
      const msg=JSON.parse(String(raw));
      if(msg.type==='reply'||msg.type==='error')acks.push(msg);
      // Delay only the previous inherit projection to the commanding GM.
      // The player receives its real projection independently.
      if(inheritCommand&&!inheritCaptured&&msg.type==='permissions.updated'&&msg.permissions&&
         !msg.permissions.overrides.some(o=>o.user_id===inheritCommand.payload.user_id&&o.permission_key==='map.ping')){
        inheritCaptured=true;
        await inheritDelivery;
      }
      if((hold==='permissions'&&msg.type==='permissions.updated')||(hold==='character'&&msg.type==='character'))held.push(()=>ws.send(raw));
      else ws.send(raw);
    });
  });
  await master.reload();await master.locator('canvas').waitFor();
  try{
    const user=await (await player.request.get(`${api}/api/me`)).json();
    for(const p of [master,tab])await p.getByRole('tab',{name:'Игроки',exact:true}).click();
    const panel=master.getByRole('region',{name:'Управление доступом'});
    // section has no implicit region without accessible name in older Chromium; locate directly.
    const controls=master.locator('section[aria-label="Управление доступом"]');
    const toggle=controls.getByLabel('Кампания: Пинг',{exact:true});
    await until(()=>toggle.isEnabled(),'authoritative management loaded');
    hold='permissions';const beforeAck=acks.length;
    await toggle.click();await until(()=>acks.length>beforeAck,'real successful reply before held projection');
    assert.equal(acks.at(-1).type,'reply');
    await until(()=>held.length>0,'authoritative permissions publication held');
    // Real unrelated Character publication cannot reconcile this permission command.
    const unrelated=(await command('character.create',{name:'B3 unrelated projection'})).payload.character;
    await until(()=>controls.getByLabel(`ACL ${unrelated.name}`).count(),'unrelated projection delivered');
    const unrelatedError=acks.length;
    await master.evaluate(()=>window.sceneSockets.find(s=>s.readyState===1).send(JSON.stringify({id:crypto.randomUUID(),name:'permission.set',payload:{permission_key:'invalid.permission',enabled:true}})));
    await until(()=>acks.length>unrelatedError,'unrelated real server rejection');
    assert.equal(acks.at(-1).type,'error');
    assert.equal(await toggle.isEnabled(),false,'ACK alone must not enable stale controls');
    assert.equal(await toggle.isChecked(),true,'saved value remains canonical before projection');
    hold=null;held.splice(0).forEach(release=>release());
    await until(()=>toggle.isEnabled(),'relevant canonical projection reconciled');
    await until(()=>tab.getByLabel('Кампания: Пинг',{exact:true}).isChecked().then(v=>!v),'GM second tab update');
    await controls.getByLabel(`${user.name}: Пинг`,{exact:true}).selectOption('allow');
    await until(()=>reader.getByLabel('Мои разрешения').textContent().then(t=>t.includes('Пинг: да')),'individual allow');
    await controls.getByLabel(`${user.name}: Пинг`,{exact:true}).selectOption('inherit');
    await until(()=>reader.getByLabel('Мои разрешения').textContent().then(t=>t.includes('Пинг: нет')),'inherit removes override');
    await until(()=>inheritCaptured&&acks.some(m=>m.type==='reply'&&m.cmd_id===inheritCommand?.id),'inherit ACK with delayed GM projection');
    assert.equal(await controls.getByLabel(`${user.name}: Пинг`,{exact:true}).inputValue(),'allow','player reconciliation does not change GM saved override');
    assert.equal(await controls.getByRole('status').count(),1,'GM inherit workflow still pending');
    assert.equal(await toggle.isEnabled(),false,'player reconciliation alone does not unlock GM controls');
    const connectionState=()=>master.evaluate(async()=>({
      connected:(await import('/src/state/store.ts')).useUi.getState().connected,
      sockets:window.sceneSockets.length,open:window.sceneSockets.filter(s=>s.readyState===1).length
    }));
    const beforeReconciliation=await connectionState(), sentBeforeReconciliation=sent.length;
    assert.equal(beforeReconciliation.connected,true);assert.equal(beforeReconciliation.open,1);
    // Deliver the previous authoritative projection before arming another hold.
    // A player's view or a reply alone is not the commanding GM's completion.
    releaseInherit();
    await until(async()=>
      await controls.getByLabel(`${user.name}: Пинг`,{exact:true}).inputValue()==='inherit'&&
      await controls.getByRole('status').count()===0&&await toggle.isEnabled(),
      'GM canonical inherit and pending workflow reconciled');
    assert.deepEqual(await connectionState(),beforeReconciliation,'inherit reconciles without reconnect or timeout recovery');
    assert.equal(sent.length,sentBeforeReconciliation,'reconciliation does not replay or issue mutations');
    hold='permissions';const issueAck=acks.length;
    await controls.getByRole('button',{name:`Разовый спутник: ${user.name}`,exact:true}).click();
    await until(()=>acks.length>issueAck&&held.length>0,'issued grant ACK before projection');
    assert.equal(await controls.getByRole('button',{name:`Разовый спутник: ${user.name}`,exact:true}).isEnabled(),false,'cannot issue twice from stale grant view');
    hold=null;held.splice(0).forEach(release=>release());
    await until(()=>controls.getByLabel(`Отозвать разовый доступ ${user.name}`).count(),'authoritative grant identity');
    await controls.getByLabel(`Отозвать разовый доступ ${user.name}`).click();
    await until(()=>controls.getByLabel(`Отозвать разовый доступ ${user.name}`).count().then(n=>n===0),'grant revoked');
    await controls.getByRole('button',{name:`Разовый спутник: ${user.name}`,exact:true}).click();
    await until(()=>controls.getByLabel(`Отозвать разовый доступ ${user.name}`).count(),'second once issued');
    await probe(reader,sceneId);
    const companion=(await command('character.create',{name:'B3 consumed companion',system:'mob',role:'companion'},reader)).payload.character;
    await until(()=>controls.getByLabel(`Отозвать разовый доступ ${user.name}`).count().then(n=>n===0),'consumption removes active grant');
    const reconnectCount=master.received.filter(m=>m.type==='snapshot').length;
    await command('character.delete',{id:companion.id});
    await until(()=>master.received.filter(m=>m.type==='snapshot').length>reconnectCount,'delete authorized resync complete');
    await until(()=>toggle.isEnabled(),'management ready after resync');
    await master.evaluate(()=>{const ws=window.sceneSockets.find(s=>s.readyState===1),send=ws.send.bind(ws);ws.send=raw=>{const m=JSON.parse(raw);if(m.name==='permission.set'){m.payload.permission_key='invalid.permission';ws.send=send;}send(JSON.stringify(m));};});
    await toggle.click();
    await controls.getByRole('alert').waitFor();
    assert.equal(await toggle.isChecked(),false,'rejected change never becomes saved');
    const c=(await command('character.create',{name:'B3 managed sheet'})).payload.character;
    await until(()=>controls.getByLabel(`ACL ${c.name}`).count(),'character management appears');
    // A true no-op ownership command is accepted without requiring a changed DTO.
    hold='character';const noopAck=acks.length;
    await controls.getByRole('button',{name:`Передать ${c.name}`,exact:true}).click();
    await controls.getByRole('button',{name:`Подтвердить передачу ${c.name}`,exact:true}).click();
    await until(()=>acks.length>noopAck&&held.length>0,'no-op committed with Character echo held');
    await until(()=>toggle.isEnabled(),'no-op reconciles against unchanged authoritative owner');
    hold=null;held.splice(0).forEach(release=>release());
    // Lose the projection after a real commit, with an unrelated unsaved ACL draft.
    await controls.getByLabel(`ACL ${c.name}`).selectOption('selected');
    hold='permissions';const disconnectAck=acks.length,commandCount=sent.length;
    await toggle.click();
    await until(()=>acks.length>disconnectAck&&held.length>0,'committed permission before disconnect');
    let releaseReconnect;reconnectGate=new Promise(r=>releaseReconnect=r);
    await master.evaluate(()=>window.sceneSockets.find(s=>s.readyState===1).close());
    await until(()=>master.evaluate(async()=>!(await import('/src/state/store.ts')).useUi.getState().connected),'real socket disconnect');
    assert.equal(await controls.getByRole('status').count(),0,'disconnect clears pending');
    assert.equal(await controls.getByLabel(`ACL ${c.name}`).count(),0,'disconnect clears stale management and drafts');
    assert.equal(await toggle.isEnabled(),false);
    held=[];hold=null;reconnectGate=null;releaseReconnect();
    await until(()=>toggle.isEnabled(),'authorized reconnect management');
    await until(()=>controls.getByLabel(`ACL ${c.name}`).count(),'fresh canonical character catalog');
    assert.equal(await controls.getByLabel(`ACL ${c.name}`).inputValue(),'gm_only','unsaved ACL draft discarded');
    assert.equal(await toggle.isChecked(),true,'read committed permission after reconnect');
    assert.equal(sent.slice(commandCount).filter(m=>m.name==='permission.set').length,1,'no automatic mutation replay');
    await toggle.click();await until(()=>toggle.isEnabled().then(async enabled=>enabled&&!await toggle.isChecked()),'restore canonical ping');
    hold='character';const aclAck=acks.length;
    await controls.getByLabel(`ACL ${c.name}`).selectOption('all');
    await controls.getByRole('button',{name:`Сохранить доступ ${c.name}`,exact:true}).click();
    await until(()=>acks.length>aclAck&&held.length>0,'ACL ACK before Character publication');
    assert.equal(await toggle.isEnabled(),false,'ACL reply does not authorize stale editing');
    hold=null;held.splice(0).forEach(release=>release());
    await until(()=>toggle.isEnabled(),'matching Character ACL revision');
    await until(()=>reader.evaluate(async id=>!!(await import('/src/state/store.ts')).useUi.getState().characters[id],c.id),'ACL all delivered');
    const access=controls.getByRole('group',{name:`Доступ: ${c.name}`,exact:true});
    await access.getByLabel(`ACL ${c.name}`).selectOption('selected');
    await access.getByLabel(user.name,{exact:true}).check();
    await access.getByRole('button',{name:`Сохранить доступ ${c.name}`,exact:true}).click();
    await until(async()=> (await (await player.request.get(`${api}/api/characters/${c.id}`)).json()).access_tier==='reader','selected reader');
    assert.equal(JSON.stringify(await (await player.request.get(`${api}/api/characters/${c.id}`)).json()).includes('user_ids'),false);
    await access.getByLabel(`ACL ${c.name}`).selectOption('gm_only');
    await access.getByRole('button',{name:`Сохранить доступ ${c.name}`,exact:true}).click();
    await until(()=>reader.evaluate(async id=>!(await import('/src/state/store.ts')).useUi.getState().characters[id],c.id),'ACL revoke purges player catalog');
    await controls.getByLabel(`Новый владелец ${c.name}`).selectOption(user.id);
    await controls.getByRole('button',{name:`Передать ${c.name}`,exact:true}).click();
    await controls.getByRole('button',{name:`Подтвердить передачу ${c.name}`,exact:true}).click();
    await until(()=>reader.evaluate(async id=>(await import('/src/state/store.ts')).useUi.getState().characters[id]?.access_tier==='owner',c.id),'real ownership transfer');
    assert.equal(await reader.locator('[aria-label="Управление доступом"]').count(),0);
    const playerView=await (await player.request.get(`${api}/api/campaign`)).json();assert.equal(playerView.permissions,undefined);
    // A lost projection is bounded by the local workflow deadline, using
    // controlled browser time and the existing read-only reconnect mechanism.
    await master.clock.install();hold='permissions';const timeoutAck=acks.length;
    await toggle.click();await until(()=>acks.length>timeoutAck&&held.length>0,'projection deliberately lost after commit');
    let releaseTimeout;reconnectGate=new Promise(r=>releaseTimeout=r);
    await master.clock.fastForward(10001);
    await until(()=>master.evaluate(async()=>!(await import('/src/state/store.ts')).useUi.getState().connected),'deadline authorized resync');
    assert.equal(await controls.getByRole('status').count(),0,'deadline clears bounded pending');
    assert.equal(await toggle.isEnabled(),false);
    held=[];hold=null;reconnectGate=null;releaseTimeout();await master.clock.resume();
    await until(()=>toggle.isEnabled(),'deadline recovers canonical management');
    assert.equal(await toggle.isChecked(),true);
    await toggle.click();await until(()=>toggle.isEnabled().then(async ok=>ok&&!await toggle.isChecked()),'restore after lost publication');
    await master.reload();await master.locator('canvas').waitFor();await master.getByRole('tab',{name:'Игроки',exact:true}).click();
    await until(()=>master.getByLabel('Кампания: Пинг',{exact:true}).isEnabled(),'reconnect management');
    assert.equal(await master.getByLabel('Кампания: Пинг',{exact:true}).isChecked(),false);
    await command('permission.set',{permission_key:'map.ping',enabled:true});
    await command('character.delete',{id:c.id});
    await command('character.delete',{id:unrelated.id});
  }finally{await master.close();await tab.close();await reader.close();}
});
