import { request, onCampaignReset } from "../../../shared/api/campaign-context";
import {useEffect,useRef,useState} from 'react';
import type {Scene,VisualLighting} from '../../../shared/api/protocol';
import type {SceneSocket} from '../../../shared/api/scene-socket';
import {uiActions} from '../../../state/public';

/** Explicit public, temporary GM settings. No token mapping or persisted drafts. */
function LegacyVisualLightingSettings({socket,sceneId}:{socket:SceneSocket;sceneId:string}){
 const [supported,setSupported]=useState(false),[ambient,setAmbient]=useState<'none'|'full'>('full');
 const [sources,setSources]=useState<VisualLighting['sources']>([]),[enabled,setEnabled]=useState(false);
 const dirty=useRef(false);
 useEffect(()=>{
  dirty.current=false;setSupported(false);setEnabled(false);setSources([]);
  const apply=(scene:Scene)=>{
   if(scene.id!==sceneId)return;
   setSupported(scene.visuals!==undefined&&!scene.lighting?.settings);setEnabled(Boolean(scene.visuals?.settings));
   if(!dirty.current){setAmbient(scene.visuals?.settings?.ambient??'full');setSources(scene.visuals?.settings?.sources??[]);}
  };
  const controller=new AbortController();
  void request(`/api/scenes/${sceneId}`,{credentials:'include',signal:controller.signal}).then(async r=>{if(!r.ok)return;const scene=await r.json();if(!controller.signal.aborted)apply(scene);}).catch(()=>{});
  const off=socket.on(m=>{if(m.type==='snapshot')apply(m.scene);});
  return()=>{controller.abort();off();};
 },[socket,sceneId]);
 if(!supported)return null;
 const submit=()=>{
  if(sources.some(s=>![s.x,s.y,s.radius].every(Number.isFinite)||s.radius<=0))return uiActions.flashError('Укажи конечные координаты и радиус больше нуля');
  dirty.current=false;socket.send('scene.visuals',{settings:{ambient,sources}});
 };
 return <details><summary>Свет и обзор (экспериментально)</summary>
  <p className="muted side-note">Публичные временные источники. Не сохраняются после перезапуска. {enabled?'Включено.':'Выключено.'}</p>
  <label>Окружающий свет<select aria-label="Окружающий свет" value={ambient} onChange={e=>{dirty.current=true;setAmbient(e.target.value as 'none'|'full');}}><option value="full">Полный</option><option value="none">Нет</option></select></label>
  {sources.map((s,index)=><fieldset key={index}><legend>Источник {index+1}</legend>
   {(['x','y','radius'] as const).map(key=><label key={key}>{key==='radius'?'Радиус, px':key.toUpperCase()}<input aria-label={`Источник ${index+1}: ${key}`} type="number" value={s[key]} onChange={e=>{dirty.current=true;setSources(rows=>rows.map((r,i)=>i===index?{...r,[key]:Number(e.target.value)}:r));}} /></label>)}
   <button type="button" className="tool" onClick={()=>{dirty.current=true;setSources(rows=>rows.filter((_,i)=>i!==index));}}>Убрать источник {index+1}</button>
  </fieldset>)}
  <button type="button" className="tool" disabled={sources.length>=15} onClick={()=>{dirty.current=true;setSources(rows=>[...rows,{x:100,y:100,radius:300}]);}}>Добавить источник</button>
  <button type="button" className="tool" onClick={submit}>Применить свет и обзор</button>
  <button type="button" className="tool" disabled={!enabled} onClick={()=>{dirty.current=false;socket.send('scene.visuals',{settings:null});}}>Выключить свет и обзор</button>
 </details>;
}


export function VisualLightingSettings(props:{socket:SceneSocket;sceneId:string}){
 return <><PersistedLightingSettings {...props}/><LegacyVisualLightingSettings {...props}/></>;
}
type Lighting = NonNullable<Scene['lighting']>;
type Source = Lighting['sources'][number];
function PersistedLightingSettings({socket,sceneId}:{socket:SceneSocket;sceneId:string}){
 const [data,setData]=useState<Lighting|null>(null),[pending,setPending]=useState(false);
 const [selected,setSelected]=useState(''),[editEpoch,setEditEpoch]=useState(0);
 const ticket=useRef(0),command=useRef<string|null>(null),ack=useRef<number|null>(null);
 const expiry=useRef<ReturnType<typeof setTimeout>>();
 useEffect(()=>{
  let alive=true;
  const clear=()=>{clearTimeout(expiry.current);command.current=null;ack.current=null;setPending(false);};
  const reset=()=>{ticket.current++;clear();setData(null);setSelected('');setEditEpoch(n=>n+1);};
  const apply=(s:Scene)=>{
   if(s.id!==sceneId)return;
   setData(s.lighting??{settings:null,sources:[],visions:{}});
   // Only a snapshot/read at or after this command's committed sequence can
   // settle the workflow. Earlier or unrelated projections are not receipts.
   if(ack.current!==null&&s.seq>=ack.current){clear();setEditEpoch(n=>n+1);}
  };
  const load=()=>{const t=++ticket.current;void request(`/api/scenes/${sceneId}`).then(async r=>{if(!r.ok)return;const s:Scene=await r.json();if(alive&&t===ticket.current&&socket.isOpen())apply(s);}).catch(()=>{});};
  reset();load();
  const off=socket.on(m=>{
   if(m.type==='snapshot'&&m.scene.id===sceneId){ticket.current++;apply(m.scene);}
   if(command.current&&'cmd_id' in m&&m.cmd_id===command.current){
    if(m.type==='error'){clear();setData(null);setEditEpoch(n=>n+1);uiActions.flashError(m.message);load();}
    else if(m.type==='event'){ack.current=m.seq;load();}
   }
  });
  const disconnect=socket.onDisconnect(reset),context=onCampaignReset(reset);
  return()=>{alive=false;ticket.current++;clearTimeout(expiry.current);command.current=null;off();disconnect();context();};
 },[socket,sceneId]);
 const send=(payload:Record<string,unknown>)=>{
  if(!socket.isOpen()||command.current||!data)return;
  ack.current=null;
  let id='';
  try{id=socket.send('scene.lighting',payload);}catch{uiActions.flashError('Нет связи');}
  if(!id){setData(null);setSelected('');setEditEpoch(n=>n+1);void socket.resync();return;}
  command.current=id;setPending(true);
  // Existing bounded read-only recovery, never a command replay.
  expiry.current=setTimeout(()=>{command.current=null;ack.current=null;setPending(false);setData(null);setSelected('');setEditEpoch(n=>n+1);void socket.resync();},10000);
 };
 const source=data?.sources.find(s=>s.id===selected);
 return <details><summary>Сохраняемый свет и зрение</summary>
  <p className="muted">Bright / Dim / Darkness · пиксели сцены. Legacy поля не преобразуются.</p>
  {pending&&<p role="status">Ожидается сохранённый свет</p>}
  <fieldset disabled={pending||!data||!socket.isOpen()}>
   <button className="tool" onClick={()=>send({op:'scene',settings:{ambient:'none'}})}>Включить: ambient none</button>
   <button className="tool" onClick={()=>send({op:'scene',settings:{ambient:'full'}})}>Включить: ambient full</button>
   <button className="tool" disabled={!data?.settings} onClick={()=>send({op:'scene',settings:null})}>Вернуть legacy видимость</button>
   {data?.sources.map(s=><div key={s.id}>{s.anchor_kind}: {s.bright_radius}/{s.dim_radius} · {s.visibility}
    <button className="tool" onClick={()=>send({op:'update',id:s.id,source:{enabled:!s.enabled}})}>{s.enabled?'Выключить':'Включить'} источник</button>
    <button className="tool" onClick={()=>send({op:'delete',id:s.id})}>Удалить источник</button>
   </div>)}
   <label>Источник<select aria-label="Выбор источника" value={source?.id??''} onChange={e=>setSelected(e.target.value)}><option value="">Новый источник</option>{data?.sources.map((v,i)=><option key={v.id} value={v.id}>Источник {i+1}: {v.bright_radius}/{v.dim_radius}</option>)}</select></label>
   {data&&<SourceEditor key={`${editEpoch}:${JSON.stringify(source??null)}:${selected}`} source={source} data={data} send={send}/>}
   {Object.entries(data?.visions??{}).map(([id,v])=><div key={`${id}:${editEpoch}:${JSON.stringify(v)}`}>Зрение {data?.names?.[id]??"токена"}
    <button className="tool" aria-label={`Зрение: ${data?.names?.[id]??"токен"}`} onClick={()=>send({op:'vision',token_id:id,enabled:!v?.enabled,range:v?.range??null})}>{v?.enabled?'Выключить':'Включить'}</button>
    <span className="muted">Сохранено: {v?.range??"без ограничения"}. Черновик дальности:</span><input type="number" aria-label={`Дальность: ${data?.names?.[id]??"токен"}`} defaultValue={v?.range??''} min="1" onBlur={e=>{const n=e.target.value===''?null:Number(e.target.value);if(n!==(v?.range??null))send({op:'vision',token_id:id,enabled:v?.enabled??false,range:n});}}/>
   </div>)}
  </fieldset>
 </details>;
}

/** A canonical change remounts this local draft. Edits send only changed fields. */
function SourceEditor({source:s,data,send}:{source?:Source;data:Lighting;send:(p:Record<string,unknown>)=>void}){
 return <form onSubmit={e=>{
  e.preventDefault();const f=new FormData(e.currentTarget),kind=String(f.get('anchor'));
  const next={anchor_kind:kind,token_id:kind==='token'?String(f.get('token')):null,x:kind==='scene'?Number(f.get('x')):null,y:kind==='scene'?Number(f.get('y')):null,bright_radius:Number(f.get('bright')),dim_radius:Number(f.get('dim')),enabled:f.has('enabled'),visibility:String(f.get('visibility'))};
  const patch=s?Object.fromEntries(Object.entries(next).filter(([k,v])=>v!==s[k as keyof Source])):next;
  send({op:s?'update':'create',...(s?{id:s.id}:{}),source:patch});
 }}>
  <label>Привязка<select aria-label="Привязка" name="anchor" defaultValue={s?.anchor_kind??'scene'}><option value="scene">Точка сцены</option><option value="token">Центр токена</option></select></label>
  <label>Токен<select aria-label="Токен" name="token" defaultValue={s?.token_id??''}><option value="">Выберите токен</option>{Object.keys(data.visions).map(id=><option key={id} value={id}>{data.names?.[id]??"Токен"}</option>)}</select></label>
  <label>X<input name="x" type="number" defaultValue={s?.x??100} required/></label><label>Y<input name="y" type="number" defaultValue={s?.y??100} required/></label>
  <label>Bright radius<input name="bright" type="number" defaultValue={s?.bright_radius??100} min="0" required/></label><label>Dim outer radius<input name="dim" type="number" defaultValue={s?.dim_radius??200} min="1" required/></label>
  <label>Видимость источника<select aria-label="Видимость источника" name="visibility" defaultValue={s?.visibility??'public'}><option value="public">Публичный</option><option value="gm">Только ГМ, включая эффект</option></select></label>
  <label><input name="enabled" type="checkbox" defaultChecked={s?.enabled??true}/>Источник включён</label>
  <button className="tool" disabled={!data.settings}>Сохранить источник</button>
 </form>;
}
