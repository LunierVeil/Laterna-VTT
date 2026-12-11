import { test } from 'node:test';
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { gm, player, sceneId, command, pageFor, probe, until, stageToken, restartServer, control, api } from './fixture.mjs';

test('Initiative: linked bonus, server d20 result, owner/GM rights and missing bonus fallback', {timeout:120000}, async () => {
  const sent = [];
  const observe = page => page.on('websocket', ws => ws.on('framesent', frame => {
    try {const msg = JSON.parse(String(frame.payload)); if (msg.type === 'cmd') sent.push({page, ...msg});} catch {}
  }));
  gm.on('page', observe); player.on('page', observe);
  const master = await pageFor(gm), owner = await pageFor(player);
  try {
    for (const p of [master, owner]) await p.evaluate(() => {window.initiativeStage=window.observedStage;window.initiativeMounts=window.stageMounts.length;});
    await probe(owner, sceneId);
    const c = (await command('character.create', {name:'Initiative owner'}, owner)).payload.character;
    await command('character.update', {id:c.id, set:{'vitals.initiative':3}}, owner);
    const own = (await command('token.add', {x:175,y:175,character_id:c.id})).payload.token;
    const empty = (await command('character.create', {name:'Initiative no bonus'})).payload.character;
    const missing = (await command('token.add', {x:315,y:175,character_id:empty.id})).payload.token;
    const unlinked = (await command('token.add', {x:455,y:175,name:'Initiative unlinked'})).payload.token;
    for (const p of [master, owner]) {
      await until(() => stageToken(p, own.id), 'linked initiative token rendered');
      await p.getByRole('button', {name:'Трекер инициативы', exact:true}).click();
    }
    await until(() => owner.evaluate(async id => (await import('/src/state/store.ts')).useUi.getState().characters[id]?.data.vitals?.initiative === 3, c.id), 'linked bonus applied on owner');
    const select = async (p, id) => {await until(() => stageToken(p,id), 'token visible before selection'); await p.evaluate(id => window.observedStage.select(id), id);};
    await select(master, own.id);
    await master.locator('.initiative').getByRole('button', {name:`В бой: ${own.name}`,exact:true}).click();
    const ownEntry = await until(() => owner.evaluate(async id => (await import('/src/state/store.ts')).useUi.getState().combat?.entries.find(e=>e.token_id===id), own.id), 'GM added player initiative entry');
    const row = (p, name) => p.locator('.init-row').filter({has:p.locator('.init-name', {hasText:name})});
    const ownRow = row(owner,own.name);
    await row(master,own.name).getByRole('textbox', {name:`${own.name}: инициатива`,exact:true}).fill('12');
    await row(master,own.name).getByRole('textbox', {name:`${own.name}: инициатива`,exact:true}).press('Enter');
    await until(() => master.evaluate(async id => (await import('/src/state/store.ts')).useUi.getState().combat?.entries.find(e=>e.id===id)?.init===12, ownEntry.id), 'manual initiative delivered');
    const roll = async (p, name, entryId, bonus) => {
      const mark = sent.length, r = row(p,name);
      await r.getByRole('button', {name:'🎲',exact:true}).click();
      const cmd = await until(() => sent.slice(mark).find(m=>m.page===p&&m.name==='combat.roll'&&m.payload.entry_id===entryId), 'actual combat.roll frame');
      assert.deepEqual(cmd.payload, {entry_id:entryId,bonus});
      const event = await until(() => p.received.find(m=>m.type==='event'&&m.name==='combat.updated'&&m.cmd_id===cmd.id), 'correlated server combat result');
      const result = event.payload.combat.entries.find(e=>e.id===entryId);
      assert.ok(Number.isInteger(result.roll.die)&&result.roll.die>=1&&result.roll.die<=20);
      assert.equal(result.roll.formula, bonus ? `1d20${bonus>0?'+':''}${bonus}` : '1d20');
      assert.equal(result.init, result.roll.die+bonus);
      await until(async () => await r.getByRole('textbox', {name:`${name}: инициатива`,exact:true}).inputValue()===String(result.init), 'server total rendered');
      await until(async () => await r.locator('.init-roll').textContent()===`d20: ${result.roll.die}`, 'server die rendered');
      assert.equal(await r.locator('.init-roll').getAttribute('title'), result.roll.formula);
      return result;
    };
    assert.equal(await ownRow.getByRole('textbox').count(),0);
    assert.equal(await ownRow.getByRole('button').count(),0);
    const gmResult = await roll(master, own.name, ownEntry.id, 3);
    await until(async () => await ownRow.locator('.init-value').textContent()===String(gmResult.init), 'GM roll broadcasts to owner');
    // A player cannot add a GM-owned token; hidden UI is also enforced by the server.
    await select(owner, missing.id);
    assert.equal(await owner.locator('.initiative').getByRole('button', {name:`В бой: ${missing.name}`,exact:true}).count(),0);
    const deny = async (name,payload) => {
      const id=randomUUID(); await owner.evaluate(({id,name,payload})=>window.probe.send(JSON.stringify({type:'cmd',id,name,payload})),{id,name,payload});
      const reply=await until(()=>owner.received.find(m=>m.type==='error'&&m.cmd_id===id), 'permission rejection');
      assert.match(reply.message,/ГМ/);
    };
    await deny('combat.add',{token_id:missing.id});
    for (const name of ['combat.add','combat.set','combat.roll','combat.remove','combat.next','combat.end']) await deny(name,{token_id:own.id,entry_id:ownEntry.id,init:1});
    for (const token of [missing,unlinked]) {
      await select(master,token.id);
      await master.locator('.initiative').getByRole('button',{name:`В бой: ${token.name}`,exact:true}).click();
      const entry=await until(()=>master.evaluate(async id=>(await import('/src/state/store.ts')).useUi.getState().combat?.entries.find(e=>e.token_id===id),token.id),'GM added fallback entry');
      await roll(master,token.name,entry.id,0);
      await row(owner,token.name).waitFor();
      assert.equal(await row(owner,token.name).getByRole('textbox').count(),0);
      assert.equal(await row(owner,token.name).getByRole('button',{name:'🎲',exact:true}).count(),0);
      await deny('combat.roll',{entry_id:entry.id,bonus:0});
    }
    for (const p of [master, owner]) assert.equal(await p.evaluate(() => window.observedStage===window.initiativeStage&&window.observedStage.app.canvas.isConnected&&window.stageMounts.length===window.initiativeMounts),true,'bindings rerenders preserve Stage/canvas identity');
    const rollId=randomUUID();
    await owner.evaluate(id=>window.probe.send(JSON.stringify({id,name:'dice.roll',payload:{formula:'1d20',label:'B2 player roll'}})),rollId);
    await until(()=>owner.received.find(m=>m.type==='chat'&&m.message.roll?.label==='B2 player roll'),'ordinary player roll preserved');
    await command('permission.set',{permission_key:'map.ping',enabled:false});
    await until(()=>owner.getByLabel('Мои разрешения').textContent().then(t=>t.includes('Пинг: нет')),'effective deny rendered');
    const pingMark=sent.length;
    await owner.keyboard.down('Alt');await owner.locator('canvas').click({position:{x:120,y:220}});await owner.keyboard.up('Alt');
    assert.equal(sent.slice(pingMark).some(m=>m.page===owner&&m.name==='ping'),false,'denied UI never dispatches ping');
    await deny('ping',{x:120,y:220});
    await owner.reload();await owner.locator('canvas').waitFor();await probe(owner,sceneId);
    await until(()=>owner.getByLabel('Мои разрешения').textContent().then(t=>t.includes('Пинг: нет')),'reconnect restores denied permission');
    await command('permission.set',{permission_key:'map.ping',enabled:true});
    await until(()=>owner.getByLabel('Мои разрешения').textContent().then(t=>t.includes('Пинг: да')),'permission restore delivered');

    // Real process restart: consumed request key remains in SQLite; no client retry queue.
    const uid=await owner.evaluate(async()=>(await import('/src/state/store.ts')).useUi.getState().me.id);
    for(let i=0;i<2;i++) await command('grant.create',{user_id:uid,grant_kind:'companion_once'});
    const createId=randomUUID();
    const retry=async payload=>{
      await owner.evaluate(({id,payload})=>{window.delivered=[];window.probe.send(JSON.stringify({id,name:'character.create',payload}));},{id:createId,payload});
      const result=await until(()=>owner.evaluate(id=>window.delivered.find(m=>m.cmd_id===id),createId),'durable companion creation reply');
      assert.equal(result.type,'reply',JSON.stringify(result));return result.payload.character;
    };
    const created=await retry({system:'mob',role:'companion',name:'Durable B2 companion'});
    await restartServer();
    await probe(control,sceneId);await probe(owner,sceneId);
    await command('permission.set',{permission_key:'companion.create',enabled:true});
    const replay=await retry({system:'dnd5e',name:'changed retry payload'});
    assert.equal(replay.id,created.id);assert.equal(replay.name,'Durable B2 companion');
    const list=await (await player.request.get(`${api}/api/characters`)).json();
    assert.equal(list.filter(c=>c.id===created.id).length,1);

  } finally {
    gm.off('page',observe); player.off('page',observe);
    await master.close(); await owner.close();
  }
});
