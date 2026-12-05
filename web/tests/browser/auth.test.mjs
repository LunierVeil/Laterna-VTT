import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { resolve } from 'node:path';
import { randomUUID } from 'node:crypto';
import { browser, errors, base, api, gm, player, sceneId, control, setSceneId,
  until, probe, command, pageFor, openSheet, closeSheet, scene, capture,
  stageToken, atToken, nextToken, confirmInstanceOwner, loginFixtureGm } from './fixture.mjs';


test('Final shared invite: one copied link for independent users, repeat login, pause and revoke',{timeout:120000},async()=>{
 const master=await pageFor(gm),observer=await pageFor(player);await master.getByRole('tab',{name:'Игроки',exact:true}).click();
 await master.getByRole('button',{name:'Создать общую ссылку',exact:true}).click();
 const link=master.getByRole('textbox',{name:'Общая ссылка-приглашение'});await link.waitFor();
 await master.getByRole('textbox',{name:'Адрес сервера для игроков'}).fill('https://table.example:9443/path?gm=must-not-copy');
 const copied=await link.inputValue();assert.equal(new URL(copied).origin,'https://table.example:9443');assert.equal(new URL(copied).searchParams.has('gm'),false);
 await gm.grantPermissions(['clipboard-read','clipboard-write'],{origin:base});await master.getByRole('button',{name:'Копировать общую ссылку',exact:true}).click();assert.equal(await master.evaluate(()=>navigator.clipboard.readText()),copied);
 const token=new URL(copied).searchParams.get('invite');assert.ok(token.length>=40);
 const sessions=[];
 for(const name of ['Shared browser A','Shared browser B']){
  const ctx=await browser.newContext({viewport:{width:1280,height:900}}),p=await ctx.newPage();p.on('pageerror',e=>errors.push(e.message));
  await p.goto(`${base}/?invite=${encodeURIComponent(token)}`);await p.getByPlaceholder('Имя',{exact:true}).fill(name);await p.getByPlaceholder('Пароль, от 8 символов',{exact:true}).fill('browserpass123');await p.getByPlaceholder('Пароль ещё раз',{exact:true}).fill('browserpass123');await p.getByRole('button',{name:'Создать и войти',exact:true}).click();await p.locator('canvas').waitFor();
  assert.equal(await p.evaluate(async()=> (await import('/src/state/store.ts')).useUi.getState().isGm),false);assert.equal(new URL(p.url()).searchParams.has('invite'),false);sessions.push({ctx,p,name});
 }
 const before=(await(await gm.request.get(`${api}/api/campaign`)).json()).users.length;
 const ctx=await browser.newContext(),again=await ctx.newPage();await again.goto(`${base}/?invite=${token}`);await again.getByRole('checkbox',{name:'У меня есть аккаунт'}).check();await again.getByPlaceholder('Имя',{exact:true}).fill(sessions[0].name);await again.getByPlaceholder('Пароль, от 8 символов',{exact:true}).fill('browserpass123');await again.getByRole('button',{name:'Войти в кампанию',exact:true}).click();await again.locator('canvas').waitFor();assert.equal((await(await gm.request.get(`${api}/api/campaign`)).json()).users.length,before);
 await master.getByRole('checkbox',{name:'Приём новых игроков'}).uncheck();await until(async()=>!(await master.getByRole('checkbox',{name:'Приём новых игроков'}).isChecked())&&(await master.getByRole('checkbox',{name:'Приём новых игроков'}).isEnabled()),'pause applied');
 const info=await sessions[1].ctx.request.post(`${api}/api/invite/info`,{data:{token}});assert.equal((await info.json()).paused,true);
 await sessions[1].p.goto(`${base}/?invite=${token}`);await sessions[1].p.getByRole('button',{name:`Продолжить как ${sessions[1].name}`}).click();await sessions[1].p.locator('canvas').waitFor();
 const refused=await observer.request.post(`${api}/api/invite/accept`,{data:{token,name:'Paused new browser',password:'browserpass123'}});assert.equal(refused.status(),403);
 await master.getByRole('button',{name:'Отозвать общую ссылку',exact:true}).click();await master.getByRole('button',{name:'Создать общую ссылку',exact:true}).waitFor();assert.equal((await observer.request.post(`${api}/api/invite/info`,{data:{token}})).status(),404);
 for(const s of sessions)assert.equal((await s.ctx.request.get(`${api}/api/me`)).status(),200);
 assert.equal(JSON.stringify(observer.received).includes(token),false);assert.equal(await observer.getByRole('tab',{name:'Игроки',exact:true}).count(),0);
 const switching=sessions[0].p;
 await switching.getByRole('tab',{name:'Персонажи',exact:true}).click();
 await switching.getByRole('button',{name:'Новый персонаж',exact:true}).click();await switching.locator('.sheet').waitFor();
 const previous=await switching.evaluate(async()=>{const s=(await import('/src/state/store.ts')).useUi.getState();return {userId:s.me.id,characterId:s.openCharacterId};});assert.ok(previous.characterId);
 await closeSheet(switching);await switching.setViewportSize({width:390,height:844});
 await switching.getByRole('button',{name:'Открыть панели',exact:true}).click();
 await switching.getByRole('button',{name:'Свернуть инструменты',exact:true}).click();
 const panelPreferences=await switching.locator('.app').getAttribute('class');
 await switching.getByRole('button',{name:'выйти',exact:true}).click();
 await until(()=>switching.evaluate(async()=>{const s=(await import('/src/state/store.ts')).useUi.getState();return !s.me&&Object.keys(s.characters).length===0&&s.openCharacterId===null;}),'logout clears previous session data');
 assert.equal(await switching.locator('canvas').count(),0);
 await switching.getByRole('textbox',{name:'Имя',exact:true}).fill(sessions[1].name);await switching.getByLabel('Пароль',{exact:true}).fill('browserpass123');
 await switching.getByRole('button',{name:'Войти за стол',exact:true}).click();await switching.locator('canvas').waitFor();
 await until(()=>switching.evaluate(async old=>{const s=(await import('/src/state/store.ts')).useUi.getState();return s.me&&s.me.id!==old.userId&&!s.characters[old.characterId];},previous),'new identity has no previous character');
 assert.equal(await switching.locator('.app').getAttribute('class'),panelPreferences,'App panel preferences survive access/table unmount');
 for(const s of sessions)await s.ctx.close();await ctx.close();await master.close();await observer.close();
});


test('PB10: owner creates three campaigns, switches A→B→C→A and requires fresh game login',{timeout:120000},async()=>{
 const master=await pageFor(gm);
 // Separate cookie jar and SPA: this tab cannot receive the owner's local reset.
 const guest=await browser.newContext({viewport:{width:1280,height:900}});
 const invitation=await command('invite.create');
 assert.equal((await guest.request.post(`${api}/api/invite/accept`,{data:{token:invitation.payload.token,name:'Switch player',password:'switch-password123'}})).status(),200);
 const observer=await pageFor(guest,{trackSockets:true});
 await observer.evaluate(()=>{window.oldPlayerStage=window.observedStage;});
 const login=async()=>{
  await observer.getByRole('textbox',{name:'Имя',exact:true}).fill('Switch player');
  await observer.getByLabel('Пароль',{exact:true}).fill('switch-password123');
  const response=observer.waitForResponse(r=>r.url().endsWith('/api/login'));
  await observer.getByRole('button',{name:'Войти за стол',exact:true}).click();
  return response;
 };
 const a=(await(await gm.request.get(`${api}/api/bootstrap`)).json()).campaign_id;
 assert.equal((await gm.request.get(`${api}/api/campaigns`)).status(),401,'ordinary GM is not instance owner');
 const upload=await gm.request.post(`${api}/api/uploads`,{data:await master.locator('canvas').screenshot(),headers:{'Content-Type':'image/png'}});
 assert.equal(upload.status(),200);const image=(await upload.json()).url;
 await command('scene.update',{background_url:image});
 await until(()=>master.evaluate(()=>window.observedStage.map.texture.width>1),'A map texture loaded');
 const character=(await command('character.create',{name:'PB10 private A'})).payload.character;
 await openSheet(master,character.id);await closeSheet(master);
 await master.evaluate(()=>{window.retiredStage=window.observedStage;window.retiredTexture=window.observedStage.map.texture;});
 assert.ok(await master.evaluate(()=>window.retiredStage.mediaResources.size>0),'retired stage owns loaded A media');
 const manager=await confirmInstanceOwner(master);
 const names=['PB10 campaign B','PB10 campaign C'];
 for(const name of names){
  await manager.getByLabel('Название',{exact:true}).fill(name);
  await manager.getByLabel('Мастер новой кампании',{exact:true}).fill('Independent GM');
  await manager.getByLabel('Пароль мастера',{exact:true}).fill('campaign-password123');
  await manager.getByRole('button',{name:'Создать кампанию',exact:true}).click();
  await manager.locator('li').filter({hasText:name}).waitFor();
 }
 const catalog=(await(await gm.request.get(`${api}/api/campaigns`)).json()).campaigns;
 assert.equal(catalog.length,3);const original=catalog.find(item=>item.id===a).name;
 async function switchTo(name){
  await manager.locator('li').filter({hasText:name}).getByRole('button',{name:'Выбрать',exact:true}).click();
  await master.getByRole('alertdialog',{name:'Сменить активную кампанию?'}).getByRole('button',{name:'Переключить',exact:true}).click();
  await until(async()=> (await manager.locator('li').filter({hasText:name}).innerText()).includes('активна'),'selected campaign metadata');
  await until(()=>master.evaluate(async()=>{const s=(await import('/src/state/store.ts')).useUi.getState();return s.me===null&&Object.keys(s.characters).length===0&&s.openCharacterId===null&&!s.connected;}),'campaign-scoped store cleared');
  assert.equal(await master.locator('canvas').count(),0);
 }
 // Hold a real A DTO after HTTP completion, ignoring abort to exercise the epoch guard.
 await observer.evaluate(async sid=>{
  window.oldAppFrame=window.sceneSockets[0].onmessage;
  const {request,onCampaignReset}=await import('/src/shared/api/campaign-context.ts');
  window.stopResetProbe=onCampaignReset(()=>{window.socketsAtReset??=window.sceneSockets.length;});
  const {projectionActions}=await import('/src/state/bridge.ts');
  const nativeFetch=window.fetch;
  window.fetch=async (...args)=>{
   const response=await nativeFetch(...args);
   if(String(args[0]).includes('pb10-late')){
    const held=new Response(await response.arrayBuffer(),{status:response.status,headers:response.headers});
    window.oldDtoReady=true;
    return new Promise(resolve=>{window.releaseOldDto=()=>resolve(held);});
   }
   return response;
  };
  window.oldRead=request('/api/characters?pb10-late=1').then(r=>r.json()).then(data=>{
   projectionActions.setCharacters(data);window.oldDtoApplied=true;
  }).catch(()=>{window.oldDtoRejected=true;});
  const {SceneSocket}=await import('/src/shared/api/scene-socket.ts');
  window.oldTransport=new SceneSocket(sid);window.oldFrames=0;window.oldRollbacks=0;
  await new Promise(resolve=>{window.oldTransport.on(m=>{if(m.type==='snapshot')resolve();});window.oldTransport.connect();});
  window.oldTransport.on(()=>{window.oldFrames++;});
  const wire=window.sceneSockets.at(-1);const send=wire.send;wire.send=()=>{};
  window.pendingOldCommand=window.oldTransport.send('chat.say',{text:'withheld synthetic command'},{apply:()=>{},revert:()=>{window.oldRollbacks++;}});
  wire.send=send;window.oldFrame=wire.onmessage;
  // A distinct transport has a retry already scheduled before invalidation.
  window.retryTransport=new SceneSocket(sid);
  await new Promise(resolve=>{window.retryTransport.on(m=>{if(m.type==='snapshot')resolve();});window.retryTransport.connect();});
  const retryWire=window.sceneSockets.at(-1);
  await new Promise(resolve=>{const close=retryWire.onclose;retryWire.onclose=e=>{close(e);resolve();};retryWire.close();});
 },sceneId);
 await until(()=>observer.evaluate(()=>window.oldDtoReady),'old A DTO held');
 await switchTo(names[0]);
 await until(()=>observer.received.some(m=>m.type==='auth_required'),'independent player receives auth_required');
 await until(()=>observer.evaluate(async()=>{
  const s=(await import('/src/state/store.ts')).useUi.getState();
  const c=await import('/src/shared/api/campaign-context.ts');
  return s.me===null&&!s.connected&&Object.keys(s.characters).length===0&&s.openCharacterId===null&&c.campaignContext()===null;
 }),'player store and campaign transport context cleared');
 await until(()=>observer.evaluate(()=>!window.oldPlayerStage.isAlive&&window.oldPlayerStage.mediaResources.size===0),'player Pixi destroyed');
 assert.equal(await observer.locator('canvas').count(),0);

 assert.equal(await master.evaluate(()=>window.retiredStage.isAlive),false,'old Pixi stage destroyed');
 assert.equal(await master.evaluate(()=>window.retiredStage.mediaResources.size),0,'old media ownership retired');
 await until(()=>master.evaluate(()=>window.retiredTexture.destroyed),'old A GPU texture destroyed');
 assert.equal((await gm.request.get(`${api}/api/campaign`)).status(),401,'owner session does not confer gameplay membership');
 await manager.getByRole('button',{name:'Закрыть',exact:true}).click();
 await master.getByRole('textbox',{name:'Имя',exact:true}).fill('Independent GM');
 await master.getByLabel('Пароль',{exact:true}).fill('campaign-password123');
 await master.getByRole('button',{name:'Войти за стол',exact:true}).click();await master.locator('canvas').waitFor();
 assert.equal(JSON.stringify(await(await gm.request.get(`${api}/api/characters`)).json()).includes(character.id),false);
 assert.equal((await gm.request.get(`${api}${image}`)).status(),404,'B cannot reuse private A media');
 const bScene=(await(await gm.request.get(`${api}/api/campaign`)).json()).active_scene_id;
 await probe(control,bScene);const bInvite=await command('invite.create');
 const registration=await browser.newContext();
 assert.equal((await registration.request.post(`${api}/api/invite/accept`,{data:{token:bInvite.payload.token,name:'Switch player',password:'switch-password123'}})).status(),200);await registration.close();
 assert.equal((await login()).status(),200);await observer.locator('canvas').waitFor();
 await observer.evaluate(async()=>{
  window.releaseOldDto();await window.oldRead;window.framesBeforeLate=window.oldFrames;
  window.oldAppFrame({data:JSON.stringify({type:'character',character:{id:'late-A',name:'private A'}})});
  window.oldFrame({data:JSON.stringify({type:'error',cmd_id:window.pendingOldCommand,message:'late A rollback'})});
  window.oldFrame({data:JSON.stringify({type:'character',character:{id:'late-A',name:'private A'}})});
 });
 const socketsAfterB=await observer.evaluate(()=>window.sceneSockets.length);
 assert.equal(socketsAfterB,await observer.evaluate(()=>window.socketsAtReset+1),'only the B app socket opens after reset');
 await observer.waitForTimeout(1200);
 assert.equal(await observer.evaluate(()=>window.sceneSockets.length),socketsAfterB,'old retry never reconnects after B login');
 assert.deepEqual(await observer.evaluate(async()=>({rejected:window.oldDtoRejected,applied:!!window.oldDtoApplied,rollbacks:window.oldRollbacks,lateFrames:window.oldFrames-window.framesBeforeLate,
  oldCharacter:!!(await import('/src/state/store.ts')).useUi.getState().characters['late-A']})),
  {rejected:true,applied:false,rollbacks:0,lateFrames:0,oldCharacter:false},'old DTO, rollback and frames never apply');
 await observer.evaluate(()=>{window.oldTransport.close();window.retryTransport.close();window.stopResetProbe();});
 assert.equal(await observer.evaluate(async()=> (await import('/src/state/store.ts')).useUi.getState().me.is_gm),false);
 assert.equal((await guest.request.get(`${api}/api/campaigns`)).status(),401,'player never acquires owner session');
 await master.getByRole('button',{name:'Кампании',exact:true}).click();
 await manager.getByRole('heading',{name:'Новая кампания',exact:true}).waitFor();
 await switchTo(names[1]);
 await observer.getByRole('button',{name:'Войти за стол',exact:true}).waitFor();
 // Already on login with C metadata, then an external switch to A.
 await observer.evaluate(async()=>{await (await import('/src/shared/api/campaign-context.ts')).bootstrap();});
 await switchTo(original);
 assert.equal((await guest.request.get(`${api}/api/campaign`)).status(),401,'B session never revives in A');
 const attempts=[];observer.on('request',r=>{if(r.url().endsWith('/api/login'))attempts.push(r);});
 assert.equal((await login()).status(),409);await observer.locator('.gate-error').waitFor();
 assert.equal(attempts.length,1,'stale preauth is never replayed');
 assert.equal(await observer.evaluate(async()=> (await import('/src/shared/api/campaign-context.ts')).campaignContext()),null);
 assert.equal((await login()).status(),200);await observer.locator('canvas').waitFor();
 assert.equal(attempts.length,2,'next explicit login bootstraps without reload');
 assert.equal(await observer.evaluate(async()=> (await import('/src/state/store.ts')).useUi.getState().me.is_gm),false);

 assert.equal((await gm.request.get(`${api}/api/campaign`)).status(),401,'A cookie does not revive after A→B→C→A');
 await manager.getByRole('button',{name:'Закрыть',exact:true}).click();
 await loginFixtureGm(master);
 assert.ok((await(await gm.request.get(`${api}/api/characters`)).json()).some(item=>item.id===character.id),'persisted A sheet retained');
 await probe(control,sceneId);await command('character.delete',{id:character.id});await command('scene.update',{background_url:null});
 await guest.close();await master.close();
});
