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
