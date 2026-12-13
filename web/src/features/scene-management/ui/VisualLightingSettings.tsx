import { request } from "../../../shared/api/campaign-context";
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
function PersistedLightingSettings({socket,sceneId}:{socket:SceneSocket;sceneId:string}){
 const [data,setData]=useState<NonNullable<Scene['lighting']>>({settings:null,sources:[],visions:{}});
 const [pending,setPending]=useState(false);
 const form=useRef<HTMLFormElement>(null),ticket=useRef(0),command=useRef<string|null>(null),ack=useRef(false);
 useEffect(()=>{
  let alive=true;
  const reset=()=>{ticket.current++;command.current=null;ack.current=false;setPending(false);setData({settings:null,sources:[],visions:{}});form.current?.reset();};
  reset();
  const load=()=>{const t=++ticket.current;void request(`/api/scenes/${sceneId}`).then(async r=>{if(!r.ok)return;const s:Scene=await r.json();if(alive&&t===ticket.current&&s.id===sceneId){setData(s.lighting??{settings:null,sources:[],visions:{}});if(ack.current){command.current=null;setPending(false);}}}).catch(()=>{});};
  load();
  const off=socket.on(m=>{
   if(m.type==='snapshot'&&m.scene.id===sceneId){ticket.current++;setData(m.scene.lighting??{settings:null,sources:[],visions:{}});if(ack.current){command.current=null;setPending(false);}}
   if(command.current&&'cmd_id' in m&&m.cmd_id===command.current){
    if(m.type==='error'){command.current=null;setPending(false);uiActions.flashError(m.message);load();}
    else if(m.type==='event'){ack.current=true;load();}
   }
  });
  const disconnect=socket.onDisconnect(reset);
  return()=>{alive=false;ticket.current++;off();disconnect();};
 },[socket,sceneId]);
 const send=(payload:Record<string,unknown>)=>{if(!socket.isOpen()||command.current)return;ack.current=false;setPending(true);command.current=socket.send('scene.lighting',payload);};
 return <details><summary>Сохраняемый свет и зрение</summary>
  <p className="muted">Bright / Dim / Darkness · пиксели сцены. Legacy поля не преобразуются.</p>
  <fieldset disabled={pending||!socket.isOpen()}>
   <button className="tool" onClick={()=>send({op:'scene',settings:{ambient:'none'}})}>Включить: ambient none</button>
   <button className="tool" onClick={()=>send({op:'scene',settings:{ambient:'full'}})}>Включить: ambient full</button>
   <button className="tool" disabled={!data.settings} onClick={()=>send({op:'scene',settings:null})}>Вернуть legacy видимость</button>
   {data.sources.map(s=><div key={s.id}>{s.anchor_kind}: {s.bright_radius}/{s.dim_radius} · {s.visibility}
    <button className="tool" onClick={()=>send({op:'update',id:s.id,source:{enabled:!s.enabled}})}>{s.enabled?'Выключить':'Включить'} источник</button>
    <button className="tool" onClick={()=>send({op:'delete',id:s.id})}>Удалить источник</button>
   </div>)}
   <form ref={form} onSubmit={e=>{e.preventDefault();const f=new FormData(e.currentTarget),kind=String(f.get('anchor')),id=String(f.get('id'));send({op:id?'update':'create',...(id?{id}:{}),source:{anchor_kind:kind,token_id:kind==='token'?String(f.get('token')):null,x:Number(f.get('x')),y:Number(f.get('y')),bright_radius:Number(f.get('bright')),dim_radius:Number(f.get('dim')),enabled:true,visibility:String(f.get('visibility'))}});}}>
    <label>Источник<select name="id"><option value="">Новый источник</option>{data.sources.map((v,i)=><option key={v.id} value={v.id}>Источник {i+1}: {v.bright_radius}/{v.dim_radius}</option>)}</select></label>
    <label>Привязка<select name="anchor"><option value="scene">Точка сцены</option><option value="token">Центр токена</option></select></label>
    <label>Токен<select name="token">{Object.keys(data.visions).map(id=><option key={id} value={id}>{data.names?.[id]??"Токен"}</option>)}</select></label>
    <label>X<input name="x" type="number" defaultValue="100" required/></label><label>Y<input name="y" type="number" defaultValue="100" required/></label>
    <label>Bright radius<input name="bright" type="number" defaultValue="100" min="0" required/></label><label>Dim outer radius<input name="dim" type="number" defaultValue="200" min="1" required/></label>
    <label>Источник<select name="visibility"><option value="public">Публичный</option><option value="gm">Только ГМ, включая эффект</option></select></label>
    <button className="tool" disabled={!data.settings}>Сохранить источник</button>
   </form>
   {Object.entries(data.visions).map(([id,v])=><div key={id}>Зрение {data.names?.[id]??"токена"}
    <button className="tool" onClick={()=>send({op:'vision',token_id:id,enabled:!v?.enabled,range:v?.range??null})}>{v?.enabled?'Выключить':'Включить'}</button>
    <span className="muted">Сохранено: {v?.range??"без ограничения"}. Черновик дальности:</span><input type="number" aria-label={`Дальность: ${data.names?.[id]??"токен"}`} defaultValue={v?.range??''} min="1" onBlur={e=>{const n=e.target.value===''?null:Number(e.target.value);if(n!==v?.range)send({op:'vision',token_id:id,enabled:v?.enabled??false,range:n});}}/>
   </div>)}
  </fieldset>
 </details>;
}
