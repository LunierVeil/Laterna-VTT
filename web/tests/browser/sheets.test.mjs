import { test } from 'node:test';
import assert from 'node:assert/strict';
import { mkdir } from 'node:fs/promises';
import { resolve } from 'node:path';
import { randomUUID } from 'node:crypto';
import { browser, base, api, gm, player, sceneId, control, setSceneId,
  until, probe, command, pageFor, openSheet, closeSheet, scene, capture,
  stageToken, atToken, nextToken, restartServer } from './fixture.mjs';


test('B03: open PC and mob sheets retain geometry without overlaps after a scene switch',{timeout:120000},async () => {
  const p = await pageFor(gm);
  for(const system of ['dnd5e','mob']) {
    const c = (await command('character.create',{name:`Layout ${system}`,system})).payload.character;
    await until(() => p.evaluate(async id => !!(await import('/src/state/store.ts')).useUi.getState().characters[id],c.id),'sheet delivered');
    if(system==='dnd5e') {
      await command('character.list',{id:c.id,path:'weapons',op:'add',item:{name:'Long weapon name',attack:5,damage:'1d8+3'}});
      await command('character.list',{id:c.id,path:'equipment',op:'add',item:{name:'Travel equipment',qty:3,weight:2}});
    }
    await openSheet(p,c.id);
    const blocks = await p.locator('.sheet-block').evaluateAll(es=>es.map(e=>({x:e.offsetLeft,y:e.offsetTop,w:e.offsetWidth,h:e.offsetHeight})));
    const next = (await command('scene.create',{name:`Layout scene ${system}`})).payload.id;
    await p.getByRole('tab',{name:'Сцены',exact:true}).click();
    await p.locator('.scene-row').filter({hasText:`Layout scene ${system}`}).getByRole('button',{name:'Открыть',exact:true}).click();
    await until(() => p.evaluate(async () => (await import('/src/state/store.ts')).useUi.getState().sceneName.startsWith('Layout scene')), 'scene switched');
    assert.deepEqual(await p.locator('.sheet-block').evaluateAll(es=>es.map(e=>({x:e.offsetLeft,y:e.offsetTop,w:e.offsetWidth,h:e.offsetHeight}))),blocks);
    const overlaps=await p.locator('.sheet-block').evaluateAll(es=>es.some((a,i)=>es.slice(i+1).some(b=>{const x=a.getBoundingClientRect(),y=b.getBoundingClientRect();return x.width&&x.height&&y.width&&y.height&&x.left<y.right&&x.right>y.left&&x.top<y.bottom&&x.bottom>y.top;})));
    assert.equal(overlaps,false,'sheet blocks overlap after scene switch');
    await closeSheet(p); await p.setViewportSize({width:1280,height:900});
    await p.getByRole('tab',{name:'Сцены',exact:true}).click();
    // Return via campaign's initial scene, without reloading the page.
    await p.locator('.scene-row').filter({has: p.locator(`[title="${(await scene(p)).name}"]`)}).getByRole('button',{name:'Открыть',exact:true}).click();
    await command('scene.delete',{id:next});
  }
  await p.close();
});

test('B05: damage from sheet and token card consumes temporary hp and broadcasts the remainder',{timeout:90000},async () => {
  const p=await pageFor(gm);const c=(await command('character.create',{name:'Damage hero'})).payload.character;
  const set={'vitals.hp.current':20,'vitals.hp.max':20,'vitals.hp.temp':10};await command('character.update',{id:c.id,set});
  await until(()=>p.evaluate(async id=>(await import('/src/state/store.ts')).useUi.getState().characters[id]?.data.vitals?.hp?.temp===10,c.id),'hp delivered');
  await openSheet(p,c.id);const input=p.getByRole('textbox',{name:'изменить хиты на',exact:true});await input.fill('-4');await input.press('Enter');
  await until(()=>p.evaluate(async id=>{const h=(await import('/src/state/store.ts')).useUi.getState().characters[id]?.data.vitals.hp;return h.current===20&&h.temp===6;},c.id),'sheet damage');
  await closeSheet(p);
  const tok=(await command('token.add',{x:315,y:315,character_id:c.id})).payload.token;
  // Select via the UI store (same selection consumed by TokenCard); damage still uses real controls and WS.
  await until(() => p.evaluate(id => window.observedStage.tokens.has(id),tok.id),'token rendered');
  await p.evaluate(id=>window.observedStage.select(id),tok.id);
  await p.locator('.token-card').waitFor();const damage=p.locator('.token-card').getByRole('textbox',{name:'изменить хиты на',exact:true});
  await damage.fill('-9');await damage.press('Enter');
  await until(()=>p.evaluate(async id=>{const h=(await import('/src/state/store.ts')).useUi.getState().characters[id]?.data.vitals.hp;return h.current===17&&h.temp===0;},c.id),'token card damage');

  // PB21-B1-F03: Mob TokenCard damage routes through atomic token.state (temp_hp absorption, sibling isolation, concurrent safety)
  const mob=(await command('character.create',{name:'Ogre warrior',system:'mob'})).payload.character;
  await command('character.update',{id:mob.id,set:{'hp.max':40}});
  const m1=(await command('token.add',{x:210,y:210,character_id:mob.id})).payload.token;
  const m2=(await command('token.add',{x:290,y:210,character_id:mob.id})).payload.token;
  await command('token.state',{id:m1.id,op:'temp_hp',amount:10});
  await until(()=>p.evaluate(([a,b])=>window.observedStage.tokens.has(a)&&window.observedStage.tokens.has(b),[m1.id,m2.id]),'mob tokens rendered');
  await p.evaluate(id=>window.observedStage.select(id),m1.id);
  await p.locator('.token-card').waitFor();
  const mobDmg=p.locator('.token-card').getByRole('textbox',{name:'изменить хиты на',exact:true});
  await mobDmg.fill('-15');await mobDmg.press('Enter');
  await until(async()=>{
    const tokens=(await(await p.request.get(`${api}/api/scenes/${sceneId}`)).json()).tokens;
    const t1=tokens.find(t=>t.id===m1.id), t2=tokens.find(t=>t.id===m2.id);
    return t1?.hp===35&&t1?.instance_state?.temp_hp===0&&t2?.hp===40&&t2?.instance_state?.temp_hp===0;
  },'mob token.state temp_hp absorbed and sibling untouched');

  // Concurrent TokenCard damage from two GM clients must not lose updates
  const p2=await pageFor(gm);
  await until(()=>p2.evaluate(id=>window.observedStage.tokens.has(id),m1.id),'mob token rendered on second page');
  await p2.evaluate(id=>window.observedStage.select(id),m1.id);
  await p2.locator('.token-card').waitFor();
  const mobDmg2=p2.locator('.token-card').getByRole('textbox',{name:'изменить хиты на',exact:true});
  await mobDmg.fill('-5');
  await mobDmg2.fill('-7');
  await Promise.all([mobDmg.press('Enter'),mobDmg2.press('Enter')]);
  await until(async()=>{
    const tokens=(await(await p.request.get(`${api}/api/scenes/${sceneId}`)).json()).tokens;
    const t1=tokens.find(t=>t.id===m1.id), t2=tokens.find(t=>t.id===m2.id);
    return t1?.hp===23&&t1?.instance_state?.temp_hp===0&&t2?.hp===40;
  },'concurrent mob TokenCard damage has zero lost updates');
  await command('token.remove',{id:m1.id});await command('token.remove',{id:m2.id});
  await p2.close();await p.close();
});


test('Alpha skills: grouped main controls, expertise/manual/automatic bonuses, search and server rolls preserve data',{timeout:90000},async()=>{
 const p=await pageFor(gm);const c=(await command('character.create',{name:'Skills preserved'})).payload.character;
 await command('character.update',{id:c.id,set:{'abilities.str.score':18,'abilities.str.save':2,'abilities.str.save_bonus':9,proficiency:3,'skills.athletics.prof':2,'skills.athletics.bonus':13,'info.class':'Воин'}});
 await until(()=>p.evaluate(async id=>(await import('/src/state/store.ts')).useUi.getState().characters[id]?.data.skills?.athletics?.bonus===13,c.id),'skills delivered');
 await p.evaluate(()=>localStorage.setItem('lanterna.sheetTab','skills'));await openSheet(p,c.id);
 assert.equal(await p.locator('.sheet').getByRole('tab',{name:'Главное',exact:true}).getAttribute('aria-selected'),'true');
 const group=p.getByRole('article',{name:'Сила',exact:true});await group.waitFor();
 assert.equal(await group.getByRole('button',{name:'Атлетика',exact:true}).count(),1);assert.equal(await p.locator('.ability-check').count(),24);
 assert.equal(await group.locator('[data-path="skills.athletics"] .check-bonus').textContent(),'+13*');
 const before=p.received.length;await group.getByRole('button',{name:'Атлетика',exact:true}).click();
 await until(()=>p.received.slice(before).some(m=>m.type==='chat'&&m.message.roll?.formula==='1d20+13'),'server skill roll');
 await p.locator('.sheet').getByRole('button',{name:'Редактировать',exact:true}).click();
 const manual=p.getByRole('textbox',{name:'Атлетика: свой бонус',exact:true});await manual.fill('');await manual.press('Enter');
 const prof=p.getByRole('combobox',{name:'Атлетика: владение',exact:true});await prof.selectOption('1');
 await p.locator('.sheet').getByRole('button',{name:'Готово',exact:true}).click();
 await until(async()=> (await group.locator('[data-path="skills.athletics"] .check-bonus').textContent())==='+7','computed bonus');
 await group.getByRole('button',{name:'Атлетика: владение',exact:true}).click();
 await until(async()=> (await group.locator('[data-path="skills.athletics"] .check-bonus').textContent())==='+10','expertise');
 assert.equal(await group.locator('[data-path="abilities.str"] .check-bonus').textContent(),'+9*');
 await p.getByRole('searchbox',{name:'Поиск по листу'}).fill('Атлетика');assert.match(await p.locator('.search-results').textContent(),/Атлетика.*\+10/);
 const stored=(await(await p.request.get(`${api}/api/characters`)).json()).find(x=>x.id===c.id).data;
 assert.equal(stored.info.class,'Воин');assert.equal(stored.abilities.str.save_bonus,9);assert.equal(stored.skills.athletics.prof,2);assert.equal(stored.skills.athletics.bonus,null);
 await p.close();
});


test('Final sheets: native middle autoscroll cannot escape the sheet; wheel and reopening work',{timeout:120000},async()=>{
 const p=await pageFor(gm);await p.setViewportSize({width:1024,height:620});
 await p.evaluate(()=>document.addEventListener('mousedown',e=>{if(e.button===1)window.middleEvents.push(e.defaultPrevented);}));
 for(const system of ['dnd5e','mob']){
  const c=(await command('character.create',{system,name:`Autoscroll ${system}`})).payload.character;
  const notes=Array(150).fill('Long accessible sheet content').join('\n');await command('character.update',{id:c.id,set:{notes}});
  for(const editing of [false,true]){
   await openSheet(p,c.id);if(system==='dnd5e')await p.locator('.sheet').getByRole('tab',{name:'О персонаже',exact:true}).click();
   const sheet=p.locator('.sheet');if(editing)await sheet.getByRole('button',{name:'Редактировать',exact:true}).click();
   await sheet.evaluate(e=>e.scrollTop=0);await p.evaluate(()=>window.middleEvents=[]);
   const before=await sheet.boundingBox();await p.mouse.click(before.x+before.width-30,before.y+70,{button:'middle'});await p.mouse.move(before.x+before.width-30,610);await p.waitForTimeout(500);
   const after=await sheet.boundingBox(),data=await p.evaluate(()=>({root:document.scrollingElement.scrollTop,overlay:document.querySelector('.sheet-overlay').scrollTop,sheet:document.querySelector('.sheet').scrollTop,middle:window.middleEvents}));
   assert.deepEqual(data.middle,[true]);assert.equal(data.root,0);assert.equal(data.overlay,0);assert.equal(data.sheet,0);assert.deepEqual(after,before);assert.ok(after.y>=-1&&after.y+after.height<=621);
   assert.equal(await sheet.evaluate(e=>getComputedStyle(e).overflowY),'auto');
   await p.mouse.move(before.x+before.width-25,before.y+before.height/2);await p.mouse.wheel(0,500);await until(()=>sheet.evaluate(e=>e.scrollTop>0),'ordinary wheel remains available');
   await sheet.evaluate(e=>e.scrollTop=e.scrollHeight);assert.equal(await sheet.evaluate(e=>e.scrollTop+e.clientHeight>=e.scrollHeight-1),true,'all sheet content is reachable');
   await sheet.evaluate(e=>e.scrollTop=0);await closeSheet(p);await openSheet(p,c.id);assert.ok((await sheet.boundingBox()).y>=0);await closeSheet(p);
  }
  assert.equal((await(await gm.request.get(`${api}/api/characters`)).json()).find(x=>x.id===c.id).data.notes,notes);
 }
 await p.close();
});

test('Final NPC equipment: shared card editor CRUD, document, reload and player privacy',{timeout:90000},async()=>{
 const master=await pageFor(gm),observer=await pageFor(player);const c=(await command('character.create',{name:'Private equipment NPC',system:'mob'})).payload.character;
 await openSheet(master,c.id);await master.getByRole('tab',{name:'Снаряжение',exact:true}).click();await master.getByRole('button',{name:'+ Предмет',exact:true}).click();
 const editor=master.locator('.card-editing');await editor.getByPlaceholder('Название',{exact:true}).fill('Secret NPC sabre');await editor.getByLabel('Кол-во',{exact:true}).fill('2');await editor.locator('.ProseMirror').fill('Hidden silver properties');await editor.getByRole('button',{name:'Сохранить',exact:true}).click();
 await master.locator('.card-title').filter({hasText:'Secret NPC sabre'}).waitFor();
 let stored=(await(await gm.request.get(`${api}/api/characters`)).json()).find(x=>x.id===c.id);assert.equal(stored.data.equipment[0].qty,2);assert.match(JSON.stringify(stored.data.equipment[0].doc),/Hidden silver properties/);
 for(const width of [360,390,430,768]){await master.setViewportSize({width,height:850});const sheet=master.locator('.sheet'),r=await sheet.boundingBox();assert.ok(r.x>=-1&&r.x+r.width<=width+1);assert.equal(await sheet.evaluate(e=>e.scrollWidth<=e.clientWidth+1),true);}
 await master.setViewportSize({width:1280,height:900});
 await master.reload();await master.locator('canvas').waitFor();await openSheet(master,c.id);await master.getByRole('tab',{name:'Снаряжение',exact:true}).click();
 await master.locator('.card').filter({hasText:'Secret NPC sabre'}).getByTitle('править',{exact:true}).click();await editor.getByPlaceholder('Название',{exact:true}).fill('Secret NPC axe');await editor.getByLabel('Кол-во',{exact:true}).fill('3');await editor.getByRole('button',{name:'Сохранить',exact:true}).click();
 stored=(await until(async()=>{const s=(await(await gm.request.get(`${api}/api/characters`)).json()).find(x=>x.id===c.id);return s.data.equipment[0]?.name==='Secret NPC axe'?s:null;},'NPC edit persisted'));assert.equal(stored.data.equipment[0].qty,3);
 const card=master.locator('.card').filter({hasText:'Secret NPC axe'});await card.getByTitle('удалить',{exact:true}).click();await card.getByRole('button',{name:'Удалить?',exact:true}).click();await until(async()=>!(await(await gm.request.get(`${api}/api/characters`)).json()).find(x=>x.id===c.id).data.equipment.length,'NPC item removed');
 assert.equal(JSON.stringify(observer.received).includes('Secret NPC'),false);assert.equal((await(await player.request.get(`${api}/api/characters`)).json()).some(x=>x.id===c.id),false);
 await closeSheet(master);await master.close();await observer.close();
});

test('PB21B2: unified creature editor, structured rolls, three independent instances, Temp HP bar, rest/recharge, reload and privacy',{timeout:180000},async()=>{
  const master = await pageFor(gm, {trackSockets:true});
  const observer = await pageFor(player);
  let mobId = null;
  let holdSpeedEcho = false;
  const speedEchoes = [];
  const speedCommands = [], speedErrors = [], heldSpeedErrors = [], speedRoutes = [];
  let rejectNextSpeed = false, holdSpeedError = false, dropNextSpeed = false;
  let speedReconnectGate = null, releaseSpeedReconnect = () => {};
  // Hold actual server projections, not saves: prove rapid edits compose
  // correctly while earlier canonical acknowledgements are still in flight.
  await master.routeWebSocket('**/ws/scene/**', async ws => {
    if (speedReconnectGate) await speedReconnectGate;
    const server = ws.connectToServer();
    speedRoutes.push({ws,server});
    ws.onMessage(message => {
      const cmd = JSON.parse(String(message));
      if (cmd.name === 'character.update' && cmd.payload.id === mobId && Object.hasOwn(cmd.payload.set ?? {}, 'speed')) {
        speedCommands.push(cmd);
        if (dropNextSpeed) {dropNextSpeed=false;return;}
        if (rejectNextSpeed) {
          rejectNextSpeed=false;
          // Real server validation rejects the whole speed mutation, with its
          // original cmd_id; the production backend is not modified or mocked.
          cmd.payload.set['slots.1.left']=1;
          server.send(JSON.stringify(cmd));return;
        }
      }
      server.send(message);
    });
    server.onMessage(message => {
      const dto = JSON.parse(String(message));
      if (dto.type === 'error') {
        speedErrors.push(dto);
        if (holdSpeedError && speedCommands.some(cmd=>cmd.id===dto.cmd_id)) {
          heldSpeedErrors.push({ws,message});return;
        }
      }
      if (holdSpeedEcho && dto.type === 'character' && dto.character.id === mobId) {
        speedEchoes.push({ws, message, speed:dto.character.data.speed});
      } else ws.send(message);
    });
  });
  await master.reload();
  await until(()=>master.evaluate(async()=> (await import('/src/state/store.ts')).useUi.getState().connected && window.observedStage?.isAlive),'instrumented sheet connection');
  const tokIds = [];
  try {
    // 1. Create author creature & configure via Unified Creature Editor
    const created = (await command('character.create',{name:'Огненный страж',system:'mob'})).payload.character;
    mobId = created.id;
    await command('character.update',{id:mobId,set:{'hp.max':40,ac:16,'abilities.str.score':18,legendary_intro:'3 легендарных действия в конце хода',lair_intro:'Инициатива 20'}});
    await until(()=>master.evaluate(async id=>(await import('/src/state/store.ts')).useUi.getState().characters[id]?.data?.hp?.max===40,mobId),'mob template delivered');
    await openSheet(master,mobId);
    const sheet = master.locator('.sheet');
    await sheet.waitFor();
    await sheet.getByRole('tab',{name:'Главное',exact:true}).click();

    const waitResync = async (beforeSnaps) => {
      await until(()=>master.received.filter(m=>m.type==='snapshot').length>beforeSnaps,'list resync snapshot');
      await until(()=>master.evaluate(async()=>(await import('/src/state/store.ts')).useUi.getState().connected),'socket reconnected');
    };

    // Add structured Action card (with compound damage formula, hit bonus, save DC, recharge) + Bonus / Legendary / Lair actions
    await sheet.getByRole('button',{name:'+ Действие',exact:true}).click();
    const editor = sheet.locator('.card-editing');
    await editor.getByPlaceholder('Название',{exact:true}).fill('Огненный клинок');
    await editor.getByLabel('Вид',{exact:true}).selectOption('melee');
    await editor.getByLabel('Попадание (+N)',{exact:true}).fill('7');
    await editor.getByLabel('Дистанция',{exact:true}).fill('10 фт');
    await editor.getByLabel('Урон (формула)',{exact:true}).fill('1d8+4 + 2d6');
    await editor.getByLabel('Тип урона',{exact:true}).fill('огонь');
    await editor.getByLabel('Спасбросок',{exact:true}).selectOption('dex');
    await editor.getByLabel('СЛ',{exact:true}).fill('15');
    await editor.getByLabel('Перезарядка',{exact:true}).fill('5-6');
    await editor.getByRole('button',{name:'Сохранить',exact:true}).click();
    await sheet.locator('.card-title',{hasText:'Огненный клинок'}).waitFor();

    for (const [btnLabel, title] of [['+ Бонусное действие','Рывок пламени'],['+ Легендарное действие','Удар хвостом'],['+ Действие логова','Вспышка магмы']]) {
      await sheet.getByRole('button',{name:btnLabel,exact:true}).click();
      await sheet.locator('.card-editing .card-title-input').fill(title);
      await sheet.locator('.card-editing').getByRole('button',{name:'Сохранить',exact:true}).click();
      await sheet.locator('.card-title',{hasText:title}).waitFor();
    }

    // Structured quick rolls via server dice.roll (normal + Shift advantage + compound damage)
    const rollStart = master.received.length;
    await sheet.locator('.card').filter({has:master.locator('.card-title',{hasText:'Огненный клинок'})}).getByRole('button',{name:'+7',exact:true}).click();
    await until(()=>master.received.slice(rollStart).some(m=>m.type==='chat'&&m.message.roll?.formula==='1d20+7'),'attack roll delivered');
    const advStart = master.received.length;
    await sheet.locator('.card').filter({has:master.locator('.card-title',{hasText:'Огненный клинок'})}).getByRole('button',{name:'+7',exact:true}).click({modifiers:['Shift']});
    await until(()=>master.received.slice(advStart).some(m=>m.type==='chat'&&m.message.roll?.formula==='2d20kh1+7'),'advantage roll delivered');
    const dmgStart = master.received.length;
    await sheet.locator('.card').filter({has:master.locator('.card-title',{hasText:'Огненный клинок'})}).getByRole('button',{name:'1d8+4+2d6 огонь',exact:true}).click();
    await until(()=>master.received.slice(dmgStart).some(m=>m.type==='chat'&&m.message.roll?.formula==='1d8+4+2d6'),'compound damage roll delivered');

    // Статблок: structured speeds (single source of truth) + server-ID template resources (turn & recharge)
    await sheet.getByRole('tab',{name:'Статблок',exact:true}).click();
    await command('character.update',{id:mobId,set:{speed:'10 фт'}});
    const projectedSpeed = () => master.evaluate(async id=>(await import('/src/state/store.ts')).useUi.getState().characters[id]?.data.speed,mobId);
    await until(async()=>await projectedSpeed()==='10 фт','initial canonical speed');
    await until(async()=>await sheet.getByLabel('Скорость: Ходьба',{exact:true}).inputValue()==='10','initial speed editor projection');
    holdSpeedEcho = true;
    await sheet.getByLabel('Скорость: Ходьба',{exact:true}).fill('30');
    await until(()=>speedEchoes.length===1,'walking save committed, echo held');
    await sheet.getByLabel('Скорость: Полёт',{exact:true}).fill('60');
    await until(()=>speedEchoes.length===2,'flying save committed, echo held');
    assert.equal(speedEchoes[1].speed,'30 фт, полёт 60 фт','pending walking edit survives flying save');
    await sheet.getByLabel('Парение',{exact:true}).check();
    await until(()=>speedEchoes.length===3,'hover save committed, echo held');
    assert.equal(speedEchoes[2].speed,'30 фт, полёт 60 фт (парение)');
    for (const echo of speedEchoes.splice(0)) {
      echo.ws.send(echo.message);
      await until(async()=>await projectedSpeed()===echo.speed,'ordered canonical speed echo');
      assert.equal(await sheet.getByLabel('Скорость: Ходьба',{exact:true}).inputValue(),'30');
      assert.equal(await sheet.getByLabel('Скорость: Полёт',{exact:true}).inputValue(),'60');
      assert.equal(await sheet.getByLabel('Парение',{exact:true}).isChecked(),true,'old echo cannot revert the pending hover');
    }
    holdSpeedEcho = false;
    await until(async()=> (await(await gm.request.get(`${api}/api/characters`)).json()).find(c=>c.id===mobId)?.data?.speed==='30 фт, полёт 60 фт (парение)','canonical speed persisted');

    // F07: an actual rejected command while connected must not survive as a
    // saved-looking draft or become the basis of the next legitimate edit.
    const canonicalSpeed = '30 фт, полёт 60 фт (парение)';
    const persistedSpeed = async () => (await(await gm.request.get(`${api}/api/characters/${mobId}`)).json()).data.speed;
    holdSpeedError = true;rejectNextSpeed = true;
    await sheet.getByLabel('Скорость: Ходьба',{exact:true}).fill('90');
    await until(()=>heldSpeedErrors.length===1,'real server speed rejection held');
    const rejectedId = speedCommands[speedCommands.length-1].id;
    assert.ok(speedErrors.some(msg=>msg.cmd_id===rejectedId));
    assert.equal(await persistedSpeed(),canonicalSpeed,'rejected mutation did not change server state');
    assert.equal(await master.evaluate(async()=>(await import('/src/state/store.ts')).useUi.getState().connected),true);
    assert.equal(await sheet.getByLabel('Скорость: Ходьба',{exact:true}).inputValue(),'90','draft waits for its own rejection');
    speedRoutes[speedRoutes.length-1].ws.send(JSON.stringify({type:'error',cmd_id:'unrelated-F07-command',message:'unrelated F07 error'}));
    await until(()=>master.evaluate(async()=>(await import('/src/state/store.ts')).useUi.getState().error==='unrelated F07 error'),'unrelated error handled');
    const unrelatedFrame = master.received.length;
    await command('character.update',{id:mobId,name:'Огненный страж'});
    await until(()=>master.received.slice(unrelatedFrame).some(msg=>msg.type==='character'&&msg.character.id===mobId),'unrelated canonical DTO delivered');
    assert.equal(await sheet.getByLabel('Скорость: Ходьба',{exact:true}).inputValue(),'90','unrelated error/DTO is not acceptance or rejection');
    holdSpeedError=false;
    const refusal=heldSpeedErrors.shift();refusal.ws.send(refusal.message);
    await until(async()=>await sheet.getByLabel('Скорость: Ходьба',{exact:true}).inputValue()==='30','matching error rolls back pending speed');
    assert.equal(await master.evaluate(async()=>(await import('/src/state/store.ts')).useUi.getState().connected),true,'rollback does not require disconnect');
    await sheet.getByLabel('Скорость: Полёт',{exact:true}).fill('70');
    await until(async()=>await persistedSpeed()==='30 фт, полёт 70 фт (парение)','legitimate edit excludes rejected walking speed');
    await until(async()=>await projectedSpeed()==='30 фт, полёт 70 фт (парение)','legitimate projection delivered');
    await sheet.getByLabel('Скорость: Полёт',{exact:true}).fill('60');
    await until(async()=>await projectedSpeed()===canonicalSpeed,'restore original canonical speed');

    // Hold reconnect and drop one outgoing mutation before the server sees it.
    // Disconnect must clear its local draft; a new socket never replays it.
    dropNextSpeed=true;
    await sheet.getByLabel('Скорость: Ходьба',{exact:true}).fill('80');
    await until(()=>speedCommands[speedCommands.length-1]?.payload.set.speed==='80 фт, полёт 60 фт (парение)','unsent pending draft recorded');
    speedReconnectGate=new Promise(resolve=>{releaseSpeedReconnect=resolve;});
    await master.evaluate(()=>new Promise(resolve=>{
      const ws=window.sceneSockets.find(s=>s.readyState===1);ws.addEventListener('close',()=>resolve(),{once:true});ws.close();
    }));
    await until(()=>master.evaluate(async()=>(await import('/src/state/store.ts')).useUi.getState().connected===false),'transport disconnected');
    await until(async()=>await sheet.getByLabel('Скорость: Ходьба',{exact:true}).inputValue()==='30','disconnect clears pending draft');
    releaseSpeedReconnect();speedReconnectGate=null;
    await until(()=>master.evaluate(async()=>(await import('/src/state/store.ts')).useUi.getState().connected),'authorized reconnect');
    assert.equal(await persistedSpeed(),canonicalSpeed);
    assert.equal(await sheet.getByLabel('Скорость: Ходьба',{exact:true}).inputValue(),'30');
    assert.equal(speedCommands.filter(cmd=>cmd.payload.set.speed==='80 фт, полёт 60 фт (парение)').length,1,'pending mutation never replayed');

    await sheet.getByLabel('Новый ресурс',{exact:true}).fill('Легендарные действия');
    await sheet.getByLabel('Максимум нового ресурса',{exact:true}).fill('3');
    await sheet.getByLabel('Режим восстановления',{exact:true}).selectOption('turn');
    let snaps = master.received.filter(m=>m.type==='snapshot').length;
    await sheet.getByRole('button',{name:'+ Ресурс',exact:true}).click();
    await sheet.getByText('Легендарные действия',{exact:true}).waitFor();
    await waitResync(snaps);

    await sheet.getByLabel('Новый ресурс',{exact:true}).fill('Дыхание огня');
    await sheet.getByLabel('Максимум нового ресурса',{exact:true}).fill('1');
    await sheet.getByLabel('Режим восстановления',{exact:true}).selectOption('recharge');
    snaps = master.received.filter(m=>m.type==='snapshot').length;
    await sheet.getByRole('button',{name:'+ Ресурс',exact:true}).click();
    await sheet.getByText('Дыхание огня',{exact:true}).waitFor();
    await waitResync(snaps);

    // Заклинания (mobTemplate mode): sets ONLY slots.1.total, NO sheet-level Осталось (slots.1.left)
    await sheet.getByRole('tab',{name:'Заклинания',exact:true}).click();
    const circle1 = sheet.locator('.spell-circle[aria-label="1 круг"]');
    assert.equal(await circle1.getByLabel('Осталось',{exact:true}).count(),0,'mob template spellbook omits sheet-level slots.1.left');
    await circle1.getByRole('button',{name:'разрешить правку ячеек',exact:true}).click();
    const totalInput = circle1.getByLabel('Всего ячеек',{exact:true});
    await totalInput.fill('3');
    await totalInput.press('Enter');
    await until(async()=> (await(await gm.request.get(`${api}/api/characters`)).json()).find(c=>c.id===mobId)?.data?.slots?.['1']?.total===3,'slot total saved');
    await closeSheet(master);

    // 2. Place THREE independent tokens of the same template
    for (let i = 0; i < 3; i++) {
      const tok = (await command('token.add',{character_id:mobId,x:140+i*110,y:210})).payload.token;
      tokIds.push(tok.id);
    }
    const [t1Id, t2Id, t3Id] = tokIds;
    await until(()=>master.evaluate(ids=>ids.every(id=>window.observedStage.tokens.has(id)),tokIds),'3 mob tokens rendered');

    // Select t1 -> open Instance Gameplay Sheet from TokenCard
    await master.evaluate(id=>window.observedStage.select(id),t1Id);
    await master.locator('.token-card').waitFor();
    await master.locator('.token-card').getByRole('button',{name:'Открыть лист',exact:true}).click();
    const instSheet = master.locator('.mob-instance-sheet');
    await instSheet.waitFor();

    // Mobile 360px responsiveness check on Instance Gameplay Sheet
    await master.setViewportSize({width:360,height:850});
    assert.equal(await instSheet.evaluate(e=>e.scrollWidth<=e.clientWidth+1),true,'instance sheet fits 360px');
    await master.setViewportSize({width:1280,height:900});

    // Temp HP grant (12) -> verify TokenCard +12 & PixiJS hpText "40+12/40", then explicit choice replace with 8
    await instSheet.getByLabel('Временные хиты',{exact:true}).fill('12');
    await instSheet.getByRole('button',{name:'Выдать врем. HP',exact:true}).click();
    await until(async()=>{
      const view = await master.evaluate(id=>window.observedStage.tokens.get(id)?.hpText?.text,t1Id);
      return view==='40+12/40';
    },'PixiJS HP bar shows main + Temp HP label');
    assert.ok((await master.locator('.token-card .card-stat-temp').textContent()).includes('+12'),'TokenCard shows Temp HP');

    await instSheet.getByLabel('Временные хиты',{exact:true}).fill('8');
    await instSheet.getByRole('button',{name:'Выдать врем. HP',exact:true}).click();
    await instSheet.getByRole('region',{name:'Выбор временных хитов'}).waitFor();
    await instSheet.getByRole('button',{name:'Заменить на 8',exact:true}).click();
    await until(async()=> (await master.evaluate(id=>window.observedStage.tokens.get(id)?.hpText?.text,t1Id))==='40+8/40','explicit temp HP replacement applied');

    // Damage -15 absorbs 8 Temp HP then 7 main HP -> 33/40
    const instDmg = instSheet.getByRole('textbox',{name:'изменить хиты на',exact:true});
    await instDmg.fill('-15');await instDmg.press('Enter');
    await until(async()=> (await scene(master)).tokens.find(t=>t.id===t1Id)?.hp===33,'damage applied via token.state');

    // Spend turn resource (3 -> 1), spend recharge resource (1 -> 0), spend 1st-circle slot (3 -> 2)
    await instSheet.getByRole('button',{name:'Потратить Легендарные действия',exact:true}).click();
    await instSheet.getByRole('button',{name:'Потратить Легендарные действия',exact:true}).click();
    await instSheet.getByRole('button',{name:'Потратить Дыхание огня',exact:true}).click();
    await instSheet.getByRole('button',{name:'Потратить ячейку 1 круга',exact:true}).first().click();
    await until(async()=>{
      const t = (await scene(master)).tokens.find(x=>x.id===t1Id);
      return t?.instance_state?.slots?.['1']===2 && Object.values(t?.instance_state?.resources??{}).includes(0);
    },'instance resources & slot spent');

    // Silent turn rest: restores turn resource to 3, NEVER auto-recharges recharge resource, emits ZERO public chat
    const chatBeforeRest = observer.received.filter(m=>m.type==='chat').length;
    await instSheet.getByRole('button',{name:'Начало хода',exact:true}).click();
    await until(async()=>{
      const t = (await scene(master)).tokens.find(x=>x.id===t1Id);
      const vals = Object.values(t?.instance_state?.resources??{}).sort();
      return vals.length===2 && vals[0]===0 && vals[1]===3;
    },'turn rest restored turn resource without auto-recharging recharge');
    assert.equal(observer.received.filter(m=>m.type==='chat').length,chatBeforeRest,'silent NPC rest leaks nothing to chat');

    // Manual recharge button restores recharge resource 0 -> 1
    await instSheet.getByRole('button',{name:'Перезарядить',exact:true}).click();
    await until(async()=>{
      const t = (await scene(master)).tokens.find(x=>x.id===t1Id);
      const vals = Object.values(t?.instance_state?.resources??{}).sort();
      return vals.length===2 && vals[0]===1 && vals[1]===3;
    },'manual recharge restored recharge resource');

    // Switch to Template Editor and edit hp.max -> 50 WITHOUT resetting existing tokens t1/t2/t3
    await instSheet.getByRole('button',{name:'Редактор шаблона',exact:true}).click();
    await sheet.getByRole('tab',{name:'Главное',exact:true}).click();
    await sheet.getByRole('button',{name:'Редактировать',exact:true}).click();
    const maxHpInput = sheet.getByLabel('Хиты',{exact:true});
    await maxHpInput.fill('50');await maxHpInput.press('Enter');
    await until(async()=> (await(await gm.request.get(`${api}/api/characters`)).json()).find(c=>c.id===mobId)?.data?.hp?.max===50,'template max HP updated');

    const tokensBeforeRestart = (await scene(master)).tokens;
    const st1 = tokensBeforeRestart.find(t=>t.id===t1Id);
    const st2 = tokensBeforeRestart.find(t=>t.id===t2Id);
    const st3 = tokensBeforeRestart.find(t=>t.id===t3Id);
    assert.equal(st1.hp,33);assert.equal(st1.instance_state.slots['1'],2);
    assert.equal(st2.hp,40);assert.equal(st2.instance_state.temp_hp,0);assert.equal(st2.instance_state.slots['1'],3);
    assert.equal(st3.hp,40);assert.equal(st3.instance_state.temp_hp,0);assert.equal(st3.instance_state.slots['1'],3);

    // Non-GM player sees ZERO private instance_state / Temp HP / mob template
    const playerScene = await scene(observer);
    const pt1 = playerScene.tokens.find(t=>t.id===t1Id);
    assert.equal(pt1.instance_state,null,'player never receives foreign mob instance_state');
    assert.equal((await stageToken(observer,t1Id)).hpVisible,false,'player never sees foreign mob HP bar');

    // Restart server + reload verifies durable persistence & absence of sheet-level slots.1.left
    await restartServer();
    await master.reload();
    await until(()=>master.evaluate(async id=>Boolean((await import('/src/state/store.ts')).useUi.getState().characters[id]),mobId),'mob reloaded after server restart');
    const persistedChar = (await(await gm.request.get(`${api}/api/characters`)).json()).find(c=>c.id===mobId);
    assert.equal('left' in (persistedChar.data.slots?.['1'] ?? {}),false,'no sheet-level slots.1.left persisted on mob');
    assert.equal(persistedChar.data.actions[0].title,'Огненный клинок');
    assert.equal(persistedChar.data.bonusActions[0].title,'Рывок пламени');
    assert.equal(persistedChar.data.legendaryActions[0].title,'Удар хвостом');
    assert.equal(persistedChar.data.lairActions[0].title,'Вспышка магмы');
    const persistedT1 = (await scene(master)).tokens.find(t=>t.id===t1Id);
    assert.equal(persistedT1.hp,33);assert.equal(persistedT1.instance_state.slots['1'],2);
  } finally {
    releaseSpeedReconnect();
    await master.setViewportSize({width:1280,height:900}).catch(()=>{});
    for (const id of tokIds) await command('token.remove',{id}).catch(()=>{});
    if (mobId) await command('character.delete',{id:mobId}).catch(()=>{});
    await master.close();
    await observer.close();
  }
});

test('PB21B2 review fixes: role creation, reconnect input safety, read-only instance SpellBook, zero-max slots, RichText refs, ACL and draft isolation', {timeout:120000}, async () => {
  const master = await pageFor(gm, {trackSockets:true});
  const observer = await pageFor(player, {trackSockets:true});
  const charIds = [];
  const tokIds = [];
  const clickToken = async (p, id) => {
    await until(() => stageToken(p, id), `token ${id} rendered`);
    const pt = await atToken(p, id);
    await p.mouse.click(pt.x, pt.y);
  };
  try {
    const playerAcct = await until(() => master.evaluate(async () => (await import('/src/state/store.ts')).useUi.getState().accounts.find(a => !a.is_gm)), 'non-GM player account loaded');

    // === F02: Atomic role creation via UI (+ NPC, + Спутник with owner picker), player catalog & placement ===
    await master.getByRole('tab', {name:'Персонажи', exact:true}).click();
    await master.getByRole('tab', {name:'Мобы и NPC', exact:true}).click();
    await master.getByRole('button', {name:'+ NPC', exact:true}).click();
    const npcChar = await until(async () => (await (await gm.request.get(`${api}/api/characters`)).json()).find(c => c.name === 'Новый NPC' && c.system === 'mob'), 'UI + NPC created');
    charIds.push(npcChar.id);
    assert.equal(npcChar.data.role, 'npc', 'F02: + NPC atomically initializes data.role=npc');

    await master.getByRole('button', {name:'+ Спутник', exact:true}).click();
    await master.getByLabel('Владелец спутника', {exact:true}).selectOption(playerAcct.id);
    await master.getByRole('button', {name:'Создать спутника', exact:true}).click();
    const compChar = await until(async () => (await (await gm.request.get(`${api}/api/characters`)).json()).find(c => c.name === 'Новый спутник' && c.owner_id === playerAcct.id), 'UI + Спутник created for player');
    charIds.push(compChar.id);
    assert.equal(compChar.data.role, 'companion', 'F02: + Спутник atomically initializes data.role=companion');
    await command('character.update', {id: compChar.id, set: {'hp.max': 24, ac: 13}});

    // Player sees assigned companion in sidebar with role badge and can place an instance
    await observer.getByRole('tab', {name:'Персонажи', exact:true}).click();
    const compRow = observer.locator('.sheet-row').filter({hasText:'Новый спутник'});
    await compRow.waitFor();
    assert.match(await compRow.textContent(), /Спутник/, 'F02: player sidebar shows companion badge');
    await compRow.getByRole('button', {name:'На карту', exact:true}).click();
    const ownCompTok = await until(async () => (await scene(observer)).tokens.find(t => t.character_id === compChar.id && t.owner_id === playerAcct.id), 'player placed own companion');
    tokIds.push(ownCompTok.id);
    assert.equal(ownCompTok.hp, 24);

    // Authorized player owning both companion template and token can control combat state in TokenCard & MobInstanceSheet
    await clickToken(observer, ownCompTok.id);
    const ownCard = observer.locator('.token-card');
    await ownCard.waitFor();
    assert.ok(await ownCard.locator('.hp-controls, .hp-step').count() > 0, 'F08: TokenCard shows HP controls for authorized player companion');
    await ownCard.getByRole('button', {name:'Открыть лист', exact:true}).click();
    const ownInst = observer.locator('.mob-instance-sheet');
    await ownInst.waitFor();
    assert.equal(await ownInst.locator('.mob-acl-notice').count(), 0, 'F08: authorized player has no ACL denial notice');
    const ownHpInput = ownInst.getByLabel('изменить хиты на');
    await ownHpInput.fill('-4');
    await ownHpInput.press('Enter');
    await until(async () => (await scene(observer)).tokens.find(t => t.id === ownCompTok.id)?.hp === 20, 'F08: authorized player companion damage persisted');
    await ownInst.getByRole('button', {name:'Закрыть', exact:true}).click();

    // === UI ACL consistency: player owns Character, GM places SHARED (owner_id=null) token linked to it ===
    const sharedCompTok = (await command('token.add', {x: 315, y: 245, character_id: compChar.id, owner_id: null})).payload.token;
    tokIds.push(sharedCompTok.id);
    await until(async () => (await scene(observer)).tokens.some(t => t.id === sharedCompTok.id), 'shared companion token visible to player');
    const sharedView = (await scene(observer)).tokens.find(t => t.id === sharedCompTok.id);
    assert.equal(sharedView.hp, null, 'B1 ACL withholds hp on shared mob token');
    assert.equal(sharedView.instance_state, null, 'B1 ACL withholds instance_state on shared mob token');

    // Player selects the shared token: TokenCard shows "—" and NO HealthControls; Instance Sheet shows "Скрыто" and NO combat controls
    await clickToken(observer, sharedCompTok.id);
    const playerCard = observer.locator('.token-card');
    await playerCard.waitFor();
    assert.equal(await playerCard.locator('.hp-controls, .hp-step').count(), 0, 'UI ACL: TokenCard hides HP controls on unauthorized mob token');
    await playerCard.getByRole('button', {name:'Открыть лист', exact:true}).click();
    const playerInst = observer.locator('.mob-instance-sheet');
    await playerInst.waitFor();
    assert.match(await playerInst.locator('.mob-hp-readout').textContent(), /Скрыто/, 'UI ACL: instance sheet does not fabricate max HP');
    assert.ok(await playerInst.locator('.mob-acl-notice').isVisible(), 'UI ACL: explicit unavailable notice shown');
    assert.equal(await playerInst.locator('.mob-hp-bar').count(), 0, 'UI ACL: HP bar hidden');
    assert.equal(await playerInst.locator('.mob-temp-row').count(), 0, 'UI ACL: Temp HP controls hidden');
    assert.equal(await playerInst.locator('.mob-rest-bar').count(), 0, 'UI ACL: Rest bar hidden');
    await playerInst.getByRole('button', {name:'Закрыть', exact:true}).click();

    // === F04, F05, F06, F07, Draft Isolation on a 2-instance Caster Mob ===
    const caster = (await command('character.create', {name: 'Архимаг', system: 'mob', role: 'npc'})).payload.character;
    charIds.push(caster.id);
    await command('character.update', {id: caster.id, set: {
      'hp.max': 45, ac: 15,
      'slots.1.total': 4,
      equipment: [{id: 'c-eq-staff', name: 'Посох огня', qty: 2}],
    }});
    await command('character.list', {id: caster.id, path: 'resources', op: 'add', item: {name: 'Заряд посоха', max: 3, rest: 'short'}});
    const resId = await until(async () => (await (await gm.request.get(`${api}/api/characters`)).json()).find(c => c.id === caster.id)?.data?.resources?.[0]?.id, 'caster resource id persisted');
    const richDoc = {
      type: 'doc',
      content: [{
        type: 'paragraph',
        content: [
          {type: 'text', text: 'Тратит '},
          {type: 'resource', attrs: {id: resId, label: 'Заряд посоха'}},
          {type: 'text', text: ' и предмет '},
          {type: 'resource', attrs: {id: 'c-eq-staff', label: 'Посох огня'}},
        ],
      }],
    };
    await command('character.update', {id: caster.id, set: {
      actions: [{id: 'c-act-fire', title: 'Огненный луч', action_kind: 'ranged', hit_bonus: 6, damage: '2d6', damage_type: 'огонь', resource_id: resId, doc: richDoc}],
    }});
    await command('character.list', {id: caster.id, path: 'spells', op: 'add', item: {
      name: 'Огненная стрела', level: 1, prepared: true, roll: '1d20+6', doc: richDoc,
    }});

    // === F04: Intentional resource submission during disconnect MUST NOT clear user input ===
    await until(() => master.evaluate(async id => {
      const s = (await import('/src/state/store.ts')).useUi.getState();
      return Boolean(s.characters[id]?.data?.spells?.length) && s.connected && window.sceneSockets.some(ws => ws.readyState === 1);
    }, caster.id), 'caster synced and connected');
    await openSheet(master, caster.id);
    const tplSheet = master.locator('.sheet');
    await tplSheet.getByRole('tab', {name:'Статблок', exact:true}).click();
    const resInput = tplSheet.getByLabel('Новый ресурс', {exact:true});
    await resInput.fill('Ресурс в реконнекте');
    // Force real network offline on master page so reconnect cannot outrace Playwright on slow CI runners
    const cdp = await master.context().newCDPSession(master);
    try {
      await cdp.send('Network.emulateNetworkConditions', { offline: true, latency: 0, downloadThroughput: 0, uploadThroughput: 0 });
      await master.evaluate(() => { for (const ws of window.sceneSockets) { if (ws.readyState === 1) ws.close(); } });
      await until(() => master.evaluate(async () => !(await import('/src/state/store.ts')).useUi.getState().connected), 'socket disconnected');
      await tplSheet.locator('.mob-reconnect-banner').first().waitFor();
      await tplSheet.getByRole('button', {name:'+ Ресурс', exact:true}).click();
      assert.equal(await resInput.inputValue(), 'Ресурс в реконнекте', 'F04: resource input preserved when disconnected');
      assert.match(await tplSheet.locator('.sheet-hint').first().textContent(), /Нет связи с сервером/, 'F04: explicit offline error shown');
    } finally {
      await cdp.send('Network.emulateNetworkConditions', { offline: false, latency: 0, downloadThroughput: -1, uploadThroughput: -1 }).catch(() => {});
      await cdp.detach().catch(() => {});
    }
    // Wait for automatic reconnect and submit successfully
    await until(() => master.evaluate(async () => (await import('/src/state/store.ts')).useUi.getState().connected), 'socket reconnected');
    await tplSheet.getByRole('button', {name:'+ Ресурс', exact:true}).click();
    await tplSheet.getByText('Ресурс в реконнекте', {exact:true}).waitFor();
    await closeSheet(master);

    // Place TWO independent instances of Архимаг
    const m1 = (await command('token.add', {x: 175, y: 385, character_id: caster.id})).payload.token;
    const m2 = (await command('token.add', {x: 315, y: 385, character_id: caster.id})).payload.token;
    tokIds.push(m1.id, m2.id);
    // Spend 2 charges of Заряд посоха on m1 (1/3 left); m2 stays full (3/3)
    await command('token.state', {id: m1.id, op: 'resource', resource_id: resId, delta: -2});

    // === F05 + F07 + Draft Isolation on m1 vs m2 ===
    await clickToken(master, m1.id);
    await master.locator('.token-card').getByRole('button', {name:'Открыть лист', exact:true}).click();
    const instM1 = master.locator('.mob-instance-sheet');
    await instM1.waitFor();

    // F05: Instance SpellBook has NO template-editing controls
    const sb1 = instM1.locator('.spellbook');
    await sb1.waitFor();
    assert.equal(await sb1.getByLabel('Всего ячеек', {exact:true}).count(), 0, 'F05: no template max-slot input in instance SpellBook');
    assert.equal(await sb1.getByRole('button', {name:'разрешить правку ячеек', exact:true}).count(), 0, 'F05: no slot lock toggle in instance SpellBook');
    assert.equal(await sb1.locator('.circle-add').count(), 0, 'F05: no add-spell button in instance SpellBook');
    assert.equal(await sb1.locator('button.spell-prep').count(), 0, 'F05: prepared indicator is read-only (not a toggle button)');

    // Expand spell details in instance SpellBook: read-only (no Правка / Удалить), quick roll & spend slot work
    const spellRow1 = sb1.locator('.spell-row').filter({hasText:'Огненная стрела'});
    await spellRow1.getByRole('button', {name:'подробнее', exact:true}).click();
    assert.equal(await spellRow1.getByRole('button', {name:'Правка', exact:true}).count(), 0, 'F05: no spell edit button in instance mode');
    assert.equal(await spellRow1.getByRole('button', {name:'Удалить', exact:true}).count(), 0, 'F05: no spell delete button in instance mode');

    // F07: BOTH Action card RichText AND SpellBook RichText show m1's live resource (1/3) AND equipment (Посох огня ×2)
    const actionCard1 = instM1.locator('.card').filter({hasText:'Огненный луч'});
    assert.match(await actionCard1.textContent(), /Заряд посоха.*1\/3/, 'F07: action card shows m1 live resource 1/3');
    assert.match(await actionCard1.textContent(), /Посох огня.*×2/, 'F07: action card shows equipment qty ×2');
    assert.match(await spellRow1.textContent(), /Заряд посоха.*1\/3/, 'F07: SpellBook shows m1 live resource 1/3');
    assert.match(await spellRow1.textContent(), /Посох огня.*×2/, 'F07: SpellBook shows equipment qty ×2');

    // Quick roll from instance SpellBook + spend 1st-level slot (4 -> 3) via token.state (m2 unaffected!)
    const rollMark = master.received.length;
    await spellRow1.getByRole('button', {name:'Бросок 1d20+6', exact:true}).click();
    await until(() => master.received.slice(rollMark).some(m => m.type === 'chat' && m.message.roll?.formula === '1d20+6'), 'F05: instance spell roll delivered');
    await spellRow1.getByRole('button', {name:'Потратить ячейку', exact:true}).click();
    await until(async () => (await scene(master)).tokens.find(t => t.id === m1.id)?.instance_state?.slots?.['1'] === 3, 'F05: m1 slot spent 4->3');
    assert.equal((await scene(master)).tokens.find(t => t.id === m2.id)?.instance_state?.slots?.['1'], 4, 'F05: m2 slot unaffected (still 4)');

    // === F06: Lower template slots.1.total 4 -> 0 while m1 has remaining 3 ===
    await command('character.update', {id: caster.id, set: {'slots.1.total': 0}});
    const slotPill = instM1.locator('.mob-slot-pill[data-slot-level="1"]');
    await until(async () => (await slotPill.textContent())?.includes('3/0'), 'F06: 3/0 slot remains visible when total lowered to 0');
    assert.equal(await slotPill.getByRole('button', {name:'Восстановить ячейку 1 круга', exact:true}).isDisabled(), true, 'F06: + disabled when remaining >= total');
    await slotPill.getByRole('button', {name:'Потратить ячейку 1 круга', exact:true}).click();
    await until(async () => (await scene(master)).tokens.find(t => t.id === m1.id)?.instance_state?.slots?.['1'] === 2, 'F06: spending from 3/0 decrements to 2/0');

    // === Per-instance draft isolation: type unsaved Temp HP on m1, switch to m2 -> m2 draft is clean & shows 3/3 ===
    await instM1.getByLabel('Временные хиты', {exact:true}).fill('17');
    await instM1.getByRole('button', {name:'Закрыть', exact:true}).click();
    await clickToken(master, m2.id);
    await master.locator('.token-card').getByRole('button', {name:'Открыть лист', exact:true}).click();
    const instM2 = master.locator('.mob-instance-sheet');
    await instM2.waitFor();
    assert.equal(await instM2.getByLabel('Временные хиты', {exact:true}).inputValue(), '', 'Draft isolation: m2 does not inherit m1 tempInput draft');
    const actionCard2 = instM2.locator('.card').filter({hasText:'Огненный луч'});
    const spellRow2 = instM2.locator('.spellbook .spell-row').filter({hasText:'Огненная стрела'});
    await spellRow2.getByRole('button', {name:'подробнее', exact:true}).click();
    assert.match(await actionCard2.textContent(), /Заряд посоха.*3\/3/, 'F07: m2 action card shows m2 live resource 3/3');
    assert.match(await spellRow2.textContent(), /Заряд посоха.*3\/3/, 'F07: m2 SpellBook shows m2 live resource 3/3');
    assert.match(await spellRow2.textContent(), /Посох огня.*×2/, 'F07: m2 SpellBook preserves equipment qty ×2');
    await instM2.getByRole('button', {name:'Закрыть', exact:true}).click();
  } finally {
    for (const id of tokIds) await command('token.remove', {id}).catch(() => {});
    for (const id of charIds) await command('character.delete', {id}).catch(() => {});
    await master.close();
    await observer.close();
  }
});
