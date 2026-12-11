import { useEffect, useRef, useState } from "react";
import { useUi } from "../../../state/public";
import { request, campaignEpoch, onCampaignReset } from "../../../shared/api/campaign-context";
import type { SceneSocket } from "../../../shared/api/scene-socket";
import type { Character, GameplayPermissions, PermissionManagement } from "../../../shared/api/protocol";

type Mutation = {id:string; name:string; payload:Record<string,unknown>; ack?:{grant?:{id?:string};access?:{revision?:number}}};

// A command reply confirms commit, not delivery. Match only the affected saved
// fields (or the returned grant/revision), never an arbitrary DTO/publication.
function reconciled(t:Mutation, view:PermissionManagement|null, characters:Record<string,Character>):boolean {
  if(!t.ack)return false;
  const p=t.payload;
  if(t.name==='permission.set'&&view){
    const key=p.permission_key as keyof GameplayPermissions;
    return 'user_id' in p
      ? (view.overrides.find(o=>o.user_id===p.user_id&&o.permission_key===key)?.effect??null)===p.effect
      : view.campaign[key]===p.enabled;
  }
  if(t.name==='grant.create')return !!view?.companion_grants.some(g=>g.id===t.ack?.grant?.id);
  if(t.name==='grant.revoke')return !!view&&!view.companion_grants.some(g=>g.id===p.grant_id);
  const c=characters[String(p.object_id??p.id)];
  if(t.name==='acl.set')return !!c?.access&&c.access.revision===t.ack.access?.revision&&c.access.mode===p.mode;
  if(t.name==='character.transfer_ownership')return !!c&&c.owner_id===p.owner_id;
  return false;
}

const labels = {"map.ping":"Пинг", "map.draw":"Рисование", "companion.create":"Создание спутников"};

/** GM-only composition using existing transport; all displayed saved values come from the server. */
export function AccessControls({socket}:{socket:SceneSocket}) {
  const isGm=useUi(s=>s.isGm), connected=useUi(s=>s.connected);
  const accounts=useUi(s=>s.accounts), characters=useUi(s=>s.characters), sessionEpoch=useUi(s=>s.sessionEpoch);
  const [view,setView] = useState<PermissionManagement|null>(null), [pending,setPending] = useState<Mutation|null>(null);
  const [error,setError] = useState("");
  const [editEpoch,setEditEpoch] = useState(0);
  const ticket = useRef<Mutation|null>(null);
  const expiry=useRef<ReturnType<typeof setTimeout>>();
  const staleCharacters=useRef(new WeakSet<Character>());
  const latestCharacters=useRef(characters);latestCharacters.current=characters;
  const clearPending=()=>{clearTimeout(expiry.current);ticket.current=null;setPending(null);};
  useEffect(()=>{
    if(pending&&reconciled(pending,view,characters))clearPending();
  },[pending,view,characters]);
  useEffect(()=>{
    let live=true, revision=0; const epoch=campaignEpoch();
    const controller=new AbortController();
    const reset=()=>{
      revision++;controller.abort();clearPending();setView(null);setError('');setEditEpoch(n=>n+1);
      staleCharacters.current=new WeakSet(Object.values(latestCharacters.current));
    };
    const offReset=onCampaignReset(reset), offDisconnect=socket.onDisconnect(reset);
    const off=socket.on(msg=>{
      if(!live||campaignEpoch()!==epoch)return;
      if(msg.type==='campaign'||msg.type==='permissions.updated'){
        revision++;setView(msg.permissions??null);
      }
      if(ticket.current&&(msg.type==='reply'||msg.type==='error')&&msg.cmd_id===ticket.current.id){
        if(msg.type==='error'){clearPending();setError(msg.message);setEditEpoch(n=>n+1);}
        else {const accepted={...ticket.current,ack:msg.payload};ticket.current=accepted;setPending(accepted);}
      }
    });
    const version=revision;
    if(isGm&&connected)void request('/api/campaign',{signal:controller.signal}).then(async r=>{
      if(!r.ok)throw Error('Не удалось получить права');return r.json();
    }).then(data=>{if(live&&campaignEpoch()===epoch&&revision===version)setView(data.permissions??null);})
      .catch(e=>{if(live&&!controller.signal.aborted)setError(String(e));});
    return()=>{live=false;controller.abort();off();offReset();offDisconnect();clearTimeout(expiry.current);ticket.current=null;};
  },[socket,isGm,connected,sessionEpoch]);
  const send=(name:string,payload:Record<string,unknown>)=>{
    if(ticket.current||!connected||!socket.isOpen()||!view||!isGm)return;
    setError('');const id=socket.send(name,payload);if(!id){setError('Нет связи');return;}
    const mutation={id,name,payload};ticket.current=mutation;setPending(mutation);
    // One bounded local workflow; loss of ACK/projection uses the existing
    // authorized reconnect, with no mutation retry or queued replay.
    expiry.current=setTimeout(()=>{
      clearPending();setView(null);setEditEpoch(n=>n+1);staleCharacters.current=new WeakSet(Object.values(latestCharacters.current));
      void socket.resync();
    },10000);
  };
  if(!isGm)return null;
  const players=accounts.filter(a=>!a.is_gm);
  return <section aria-label="Управление доступом"><h3>Доступ и разрешения</h3>
    {error&&<p role="alert">{error}</p>}
    {pending&&<p role="status">Ожидается подтверждение сохранённого состояния</p>}
    <fieldset disabled={!connected||!socket.isOpen()||!view||!!pending}>
      <legend>Разрешения кампании</legend>
      {Object.entries(labels).map(([key,label])=><label key={key}><input type="checkbox" aria-label={`Кампания: ${label}`} checked={view?.campaign[key as keyof GameplayPermissions]??false}
        onChange={e=>send('permission.set',{permission_key:key,enabled:e.target.checked})}/>{label}</label>)}
      <p>Рисование — только разрешение; инструмент пока недоступен. Движение своего токена и HP не отключаются.</p>
      {players.map(p=><fieldset key={p.id}><legend>{p.name}</legend>
        {Object.entries(labels).map(([key,label])=><label key={key}>{label}<select aria-label={`${p.name}: ${label}`} value={view?.overrides.find(o=>o.user_id===p.id&&o.permission_key===key)?.effect??'inherit'}
          onChange={e=>send('permission.set',{user_id:p.id,permission_key:key,effect:e.target.value==='inherit'?null:e.target.value})}>
          <option value="inherit">Наследовать</option><option value="allow">Разрешить</option><option value="deny">Запретить</option></select>
          <span>Эффективно: {view?.players[p.id]?.[key as keyof GameplayPermissions]?'разрешено':'запрещено'}</span></label>)}
        <button className="tool" onClick={()=>send('grant.create',{user_id:p.id,grant_kind:'companion_once'})}>Разовый спутник: {p.name}</button>
        {view?.companion_grants.filter(g=>g.user_id===p.id).map(g=><div key={g.id}>Неиспользованный разовый доступ {g.expires_at&&`до ${g.expires_at}`}<button className="tool" aria-label={`Отозвать разовый доступ ${p.name}`} onClick={()=>send('grant.revoke',{grant_id:g.id})}>Отозвать</button></div>)}
      </fieldset>)}
      {view&&connected&&Object.values(characters).filter(c=>!staleCharacters.current.has(c)).map(c=><CharacterAccess key={`${c.id}:${editEpoch}:${sessionEpoch}:${connected}:${c.access?.revision}:${c.owner_id}`} character={c} send={send}/>)}
    </fieldset></section>;
}

function CharacterAccess({character:c,send}:{character:Character;send:(name:string,payload:Record<string,unknown>)=>void}) {
  const accounts=useUi(s=>s.accounts), me=useUi(s=>s.me);
  const [mode,setMode]=useState(c.access?.mode??'gm_only'),[targets,setTargets]=useState(c.access?.user_ids??[]);
  const [owner,setOwner]=useState(c.owner_id??''),[scope,setScope]=useState('owned_by_previous'),[confirm,setConfirm]=useState(false);
  return <fieldset aria-label={`Доступ: ${c.name}`}><legend>{c.name}</legend>
    <p>Сохранённый доступ: {c.access?.mode??'gm_only'}. Только ГМ не отменяет доступ владельца.</p>
    <label>Черновик доступа<select aria-label={`ACL ${c.name}`} value={mode} onChange={e=>setMode(e.target.value as typeof mode)}><option value="gm_only">Только ГМ и владелец</option><option value="all">Все</option><option value="selected">Выбранные игроки</option></select></label>
    {mode==='selected'&&accounts.filter(a=>!a.is_gm).map(a=><label key={a.id}><input type="checkbox" checked={targets.includes(a.id)} onChange={e=>setTargets(e.target.checked?[...targets,a.id]:targets.filter(id=>id!==a.id))}/>{a.name}</label>)}
    <button className="tool" onClick={()=>send('acl.set',{object_kind:'character',object_id:c.id,mode,user_ids:mode==='selected'?targets:[]})}>Сохранить доступ {c.name}</button>
    <p>Текущий владелец: {accounts.find(a=>a.id===c.owner_id)?.name??'Без владельца'}</p>
    <select aria-label={`Новый владелец ${c.name}`} value={owner} onChange={e=>{setOwner(e.target.value);setConfirm(false);}}><option value="">Без владельца (не владение ГМ)</option>{accounts.map(a=><option key={a.id} value={a.id}>{a.name}{a.id===me?.id?' (ГМ)':''}</option>)}</select>
    <select aria-label={`Область передачи ${c.name}`} value={scope} onChange={e=>{setScope(e.target.value);setConfirm(false);}}><option value="owned_by_previous">Лист и токены прежнего владельца</option><option value="none">Только лист</option></select>
    {confirm?<><p>Передать {c.name}: {scope==='none'?'только лист':'лист и связанные токены прежнего владельца'}? Боевые значения сохраняются; приватные токены не станут общими.</p><button className="tool" onClick={()=>{send('character.transfer_ownership',{id:c.id,owner_id:owner||null,token_scope:scope});setConfirm(false);}}>Подтвердить передачу {c.name}</button><button onClick={()=>setConfirm(false)}>Отмена</button></>:<button className="tool" onClick={()=>setConfirm(true)}>Передать {c.name}</button>}
  </fieldset>;
}
