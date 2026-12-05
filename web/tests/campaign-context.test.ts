import { test } from "node:test";
import assert from "node:assert/strict";
import { bootstrap, campaignContext, campaignEpoch, clearCampaignContext, contextualUrl, invalidateGameplayTransport, onCampaignReset, request } from "../src/shared/api/campaign-context.ts";
import { SceneSocket } from "../src/shared/api/scene-socket.ts";

const a = {campaign_id:"A", generation:7, csrf:"synthetic-nonce"};
const laterA = {...a, generation:9};
const deferred = <T>() => {let resolve!: (value:T)=>void;const promise=new Promise<T>(done=>{resolve=done;});return {promise,resolve};};

test("HTTP carries captured server preconditions and CSRF, never an owner credential",async t=>{
  clearCampaignContext();
  const mock=t.mock.method(globalThis,"fetch",async(url,options)=>url==="/api/bootstrap" ? Response.json(a) : Response.json({ok:true}));
  await request("/api/uploads",{method:"POST",body:new Blob(["synthetic"])});
  const [,options]=mock.mock.calls[1].arguments as [string,RequestInit];
  const headers=new Headers(options.headers);
  assert.equal(headers.get("X-Laterna-Campaign-Id"),"A");assert.equal(headers.get("X-Laterna-Campaign-Generation"),"7");
  assert.equal(headers.get("X-Laterna-CSRF"),a.csrf);assert.equal(headers.has("Authorization"),false);
  assert.equal(options.credentials,"same-origin");assert.match(contextualUrl("/uploads/x?preview=1"),/preview=1&campaign_id=A&generation=7$/);
  t.after(clearCampaignContext);
});

test("reset aborts pending HTTP and rejects its late result even if transport ignores abort",async t=>{
  clearCampaignContext();const reply=deferred<Response>();let signal:AbortSignal;
  t.mock.method(globalThis,"fetch",async(url,options)=>{if(url==="/api/bootstrap")return Response.json(a);signal=options!.signal!;return reply.promise;});
  await bootstrap();const pending=request("/api/scenes/old");const rejection=assert.rejects(pending,/Контекст изменился/);
  clearCampaignContext();assert.equal(signal!.aborted,true);reply.resolve(Response.json({private:"old DTO"}));await rejection;
  assert.equal(campaignContext(),null);
});

test("A→B→A changes generation and old bootstrap cannot repopulate the new context",async t=>{
  clearCampaignContext();let data=a;const late=deferred<Response>();let hold=false;
  t.mock.method(globalThis,"fetch",async()=>hold ? late.promise : Response.json(data));
  await bootstrap();hold=true;const pending=bootstrap();const rejection=assert.rejects(pending,/Контекст изменился/);
  clearCampaignContext();hold=false;data=laterA;await bootstrap();late.resolve(Response.json(a));await rejection;
  assert.deepEqual(campaignContext(),laterA);assert.match(contextualUrl("/ws/scene/s"),/generation=9$/);t.after(clearCampaignContext);
});

test("stale response invalidates gameplay once; a mutation is never replayed",async t=>{
  clearCampaignContext();let resets=0,posts=0;const off=onCampaignReset(()=>resets++);t.after(off);
  t.mock.method(globalThis,"fetch",async(url)=>{if(url==="/api/bootstrap")return Response.json(a);posts++;return Response.json({detail:"stale_context"},{status:409});});
  await request("/api/command",{method:"POST"});assert.equal(posts,1);assert.equal(resets,1);assert.equal(campaignContext(),null);
});

test("identity invalidation suppresses old socket rollback, frames, sends and scheduled retries",async t=>{
  clearCampaignContext();t.mock.method(globalThis,"fetch",async()=>Response.json(a));await bootstrap();
  const oldLocation=Object.getOwnPropertyDescriptor(globalThis,"location");
  Object.defineProperty(globalThis,"location",{configurable:true,value:{protocol:"http:",host:"test"}});
  t.after(()=>{if(oldLocation)Object.defineProperty(globalThis,"location",oldLocation);else delete(globalThis as any).location;clearCampaignContext();});
  const peers:Peer[]=[];
  class Peer {static OPEN=1;readyState=1;onopen:any;onclose:any;onmessage:any;sent:string[]=[];url:string;constructor(url:string){this.url=url;peers.push(this);}send(raw:string){this.sent.push(raw);}close(){this.readyState=3;this.onclose?.();}}
  const native=globalThis.WebSocket;globalThis.WebSocket=Peer as any;t.after(()=>{globalThis.WebSocket=native;});
  t.mock.timers.enable({apis:["setTimeout","setInterval","Date"]});
  const socket=new SceneSocket("old");t.after(()=>socket.close());socket.connect();peers[0].onopen();let reverts=0;const frames:unknown[]=[];socket.on(msg=>frames.push(msg));
  socket.send("token.move",{}, {apply:()=>{},revert:()=>reverts++});
  const before=campaignEpoch();invalidateGameplayTransport();assert.equal(campaignEpoch(),before+1);
  peers[0].onmessage({data:JSON.stringify({type:"error",cmd_id:JSON.parse(peers[0].sent[0]).id})});peers[0].close();
  assert.equal(reverts,0);assert.equal(socket.send("chat.say",{}),"");assert.deepEqual(frames,[]);
  t.mock.timers.tick(10000);assert.equal(peers.length,1);
  // A retry already scheduled immediately before an identity change must stop too.
  const retry=new SceneSocket("retry");t.after(()=>retry.close());retry.connect();peers[1].onopen();peers[1].close();
  invalidateGameplayTransport();t.mock.timers.tick(1000);assert.equal(peers.length,2);
});

for (const url of ['/api/login', '/api/gm/login', '/api/invite/info', '/api/invite/accept']) {
  test(`stale preauth ${url} clears context without replay; next explicit attempt bootstraps`, async t => {
    clearCampaignContext();let active=a;const calls:string[]=[];
    t.mock.method(globalThis,'fetch',async (path)=>{
      calls.push(String(path));
      if(path==='/api/bootstrap')return Response.json(active);
      return campaignContext()?.generation===7
        ? Response.json({detail:'stale_context'},{status:409}) : Response.json({detail:'wrong password'},{status:401});
    });
    await bootstrap();active=laterA;
    await request(url,{method:'POST'});
    assert.equal(campaignContext(),null);
    assert.deepEqual(calls,['/api/bootstrap',url],'no automatic replay or bootstrap');
    const denied=await request(url,{method:'POST'});
    assert.equal(denied.status,401);assert.deepEqual(campaignContext(),laterA,'bad password preserves fresh preauth metadata');
    assert.deepEqual(calls,['/api/bootstrap',url,'/api/bootstrap',url]);t.after(clearCampaignContext);
  });
}

test('old stale response body cannot clear a newer epoch',async t=>{
  clearCampaignContext();const body=deferred<any>();const parsing=deferred<void>();let active=a;
  t.mock.method(globalThis,'fetch',async url=>{
    if(url==='/api/bootstrap')return Response.json(active);
    return {status:409,clone:()=>({json:()=>{parsing.resolve();return body.promise;}})} as Response;
  });
  await bootstrap();const old=request('/api/login',{method:'POST'});const rejected=assert.rejects(old,/Контекст изменился/);
  await parsing.promise;clearCampaignContext();active=laterA;await bootstrap();
  body.resolve({detail:'stale_context'});await rejected;
  assert.deepEqual(campaignContext(),laterA);t.after(clearCampaignContext);
});
