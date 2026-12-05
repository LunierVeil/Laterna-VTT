import { test } from "node:test";
import assert from "node:assert/strict";
import { registerHooks } from "node:module";

// Match Vite's extensionless TS imports without replacing the store or access code.
registerHooks({resolve(specifier,context,next){
  try{return next(specifier,context);}catch(error){
    if(specifier.startsWith(".")&&!/\.[a-z]+$/i.test(specifier))return next(specifier+".ts",context);
    throw error;
  }
}});

const originalLocation=Object.getOwnPropertyDescriptor(globalThis,"location");
const originalHistory=Object.getOwnPropertyDescriptor(globalThis,"history");
const location={href:"https://table.example/?gm=bootstrap-key&invite=invite-token&keep=1#table"};
const replaced:string[]=[];
Object.defineProperty(globalThis,"location",{configurable:true,value:location});
Object.defineProperty(globalThis,"history",{configurable:true,value:{replaceState(_state:unknown,_title:string,url:URL){location.href=String(url);replaced.push(location.href);}}});
const originalStorage=Object.getOwnPropertyDescriptor(globalThis,"localStorage");
Object.defineProperty(globalThis,"localStorage",{configurable:true,value:{getItem:()=>null}});
const access=await import("../src/app/session/access.ts");
if(originalLocation)Object.defineProperty(globalThis,"location",originalLocation);else delete(globalThis as any).location;
if(originalHistory)Object.defineProperty(globalThis,"history",originalHistory);else delete(globalThis as any).history;
const {bootstrap, clearCampaignContext} = await import("../src/shared/api/campaign-context.ts");
const wireContext = {campaign_id:"test-a", generation:7, csrf:"synthetic-csrf"};
const {useUi}=await import("../src/state/store.ts");
if(originalStorage)Object.defineProperty(globalThis,"localStorage",originalStorage);else delete(globalThis as any).localStorage;

test("access consumes gm then invite once at module load and preserves unrelated URL state",async()=>{
  assert.equal(access.GM_KEY_FROM_URL,"bootstrap-key");assert.equal(access.INVITE_FROM_URL,"invite-token");
  assert.equal(replaced.length,2);
  assert.equal(new URL(replaced[0]).searchParams.has("gm"),false);
  assert.equal(new URL(replaced[0]).searchParams.has("invite"),true);
  assert.equal(location.href,"https://table.example/?keep=1#table");
  // A second consumer (or StrictMode rerender) sees the same cached module without browser globals.
  const again=await import("../src/app/session/access.ts");assert.equal(again,access);assert.equal(replaced.length,2);
});

test("gmKeyLogin preserves setup, session, error and request contracts",async t=>{
  const user={id:"gm",name:"GM",is_gm:true},previous=useUi.getState().me;
  t.after(()=>useUi.getState().setMe(previous));
  const replies=[Response.json({needs_setup:true}),Response.json(user),Response.json({detail:"ключ отклонён"},{status:403}),new Response("invalid",{status:403})];
  const fetch=t.mock.method(globalThis,"fetch",async(url)=>url==="/api/bootstrap" ? Response.json(wireContext) : replies.shift()!);
  const setup:string[]=[];
  assert.equal(await access.gmKeyLogin("setup-key",key=>setup.push(key)),null);
  assert.deepEqual(setup,["setup-key"]);assert.equal(useUi.getState().me,previous);
  assert.equal(await access.gmKeyLogin("valid-key",key=>setup.push(key)),null);assert.deepEqual(useUi.getState().me,{...user,campaign_id:"test-a",generation:7});
  assert.equal(await access.gmKeyLogin("invalid-key",key=>setup.push(key)),"ключ отклонён");
  assert.equal(await access.gmKeyLogin("invalid-key",key=>setup.push(key)),"ключ ГМ не подошёл");
  assert.deepEqual(setup,["setup-key"]);
  const sent = fetch.mock.calls.find(call => call.arguments[0] === "/api/gm/login")!.arguments;
  assert.equal(sent[0], "/api/gm/login");
  const options = sent[1] as RequestInit;
  assert.equal(options.method,"POST"); assert.equal(options.body,JSON.stringify({key:"setup-key"}));
  const headers = new Headers(options.headers);
  assert.equal(headers.get("X-Laterna-Campaign-Id"),"test-a");
  assert.equal(headers.get("X-Laterna-Campaign-Generation"),"7");
  assert.equal(headers.get("X-Laterna-Request"),"1");
  assert.equal(headers.get("Content-Type"),"application/json");
});

test("late GM login response cannot replace a newer identity or reopen setup", async t => {
  const initial = useUi.getState(); t.after(() => useUi.setState(initial, true));
  for (const reply of [{id: "old-gm", name: "Old GM", is_gm: true}, {needs_setup: true}]) {
    let resolve!: (value: Response) => void;
    const fetch = t.mock.method(globalThis, "fetch", (url) => url === "/api/bootstrap" ? Promise.resolve(Response.json(wireContext)) : new Promise<Response>(done => {resolve = done;}));
    const setup: string[] = [], request = access.gmKeyLogin("old-key", key => setup.push(key));
    const lease = access.captureSession();
    access.acceptSession(null); access.acceptSession({id: "new", name: "New", is_gm: false});
    assert.equal(lease(), false); resolve(Response.json(reply)); await request;
    assert.equal(useUi.getState().me?.id, "new"); assert.deepEqual(setup, []); fetch.mock.restore();
  }
});

test('late GM login body after a transport epoch change cannot install a session or setup', async t=>{
  clearCampaignContext();await useUi.getState().setMe(null);
  let resolve!: (value:unknown)=>void, started!: ()=>void;
  const body=new Promise(done=>{resolve=done;});const reading=new Promise<void>(done=>{started=done;});
  t.mock.method(globalThis,'fetch',async url=>url==='/api/bootstrap' ? Response.json(wireContext) :
    {ok:true,status:200,json:()=>{started();return body;}} as Response);
  const setup:string[]=[];const pending=access.gmKeyLogin('key',key=>setup.push(key));
  await reading;
  // An identity lease alone cannot observe transport-only invalidation.
  const {invalidateGameplayTransport}=await import('../src/shared/api/campaign-context.ts');
  invalidateGameplayTransport();resolve({id:'old-gm',name:'Old',is_gm:true,needs_setup:true});
  assert.equal(await pending,null);assert.equal(useUi.getState().me,null);assert.deepEqual(setup,[]);
  t.after(clearCampaignContext);
});
