import test from 'node:test';
import assert from 'node:assert/strict';
import worker from './worker.mjs';

const NativeRequest = globalThis.Request;
globalThis.Request = class extends NativeRequest {
  constructor(input, init = {}) { super(input, {...init, ...(init.body ? {duplex:'half'} : {})}); }
};
const base = 'https://balance.example.com';
const upstream = 'https://balance-upstream.example.com';

test('reject foreign or missing POST origin without forwarding', async () => {
  globalThis.fetch = () => { throw new Error('must not forward'); };
  for (const origin of [undefined,'https://evil.example','null']) {
    const headers = origin ? {Origin:origin} : {};
    const r = await worker.fetch(new Request(base+'/auth/login',{method:'POST',headers,body:'{}'}));
    assert.equal(r.status,403);
  }
});
test('forward trusted request, cookies and CSRF; preserve upstream errors', async () => {
  let calls=0;
  globalThis.fetch = async (req) => {
    calls++;
    assert.equal(req.url,upstream+'/api/isa/compare');
    assert.equal(req.headers.get('Origin'),upstream);
    assert.equal(req.headers.get('Cookie'),'session=test-only');
    assert.equal(req.headers.get('X-Rebalancer-Token'),'test-token');
    assert.equal(req.redirect,'manual');
    assert.equal(await req.text(),'{}');
    return new Response('unauthorized',{status:401,headers:{'Cache-Control':'private'}});
  };
  const r=await worker.fetch(new Request(base+'/api/isa/compare',{
    method:'POST',headers:{Origin:base,Cookie:'session=test-only','X-Rebalancer-Token':'test-token'},body:'{}'}));
  assert.equal(r.status,401);
  assert.equal(r.headers.get('Cache-Control'),'no-store');
  assert.equal(calls,1);
});
test('preserve secure cookies and rewrite own redirect',async()=>{
  globalThis.fetch=async()=>new Response(null,{status:303,headers:{
    Location:upstream+'/#home','Set-Cookie':'session=test; Secure; HttpOnly; SameSite=Strict; Path=/'}});
  const r=await worker.fetch(new Request(base+'/'));
  assert.equal(r.headers.get('Location'),base+'/#home');
  assert.match(r.headers.get('Set-Cookie'),/Secure; HttpOnly; SameSite=Strict/);
});
test('upstream failure returns 502 without retry',async()=>{
  let calls=0;globalThis.fetch=async()=>{calls++;throw new Error('private upstream details');};
  const r=await worker.fetch(new Request(base+'/'));
  assert.equal(r.status,502);assert.equal(calls,1);
  assert.ok(!(await r.text()).includes('private upstream'));
});
