"use strict";
(() => {
  let entries = {};
  const browserCache = !window.browserDemoSetup && !window.accountProfiles?.activeId;
  const allowed = key => key === 'balance.navigation-order.v1'
    || /^balance\.account-name\.v1\.(us|domestic|isa|pension|irp)$/.test(key)
    || /^balance\.(domestic|pension|irp|isa)\.draft\.v1\.(?:(real|mock)\.[0-9*\-]{1,40}|demo\.데모 계좌)$/.test(key);
  async function api(method, data) {
    const response = await fetch('/api/settings', {
      method, headers:{'Content-Type':'application/json','X-Rebalancer-Token':document.querySelector('meta[name="rebalancer-token"]').content},
      ...(data ? {body:JSON.stringify(data)} : {})
    });
    const result=await response.json();
    if(!response.ok)throw new Error(result.error || '서버 설정을 저장하지 못했습니다.');
    return result;
  }
  function cache(key, value) {
    if (!browserCache) return;
    try{localStorage.setItem(key,JSON.stringify(value));}catch{}
  }
  async function refresh() {
    entries=(await api('GET')).entries;
    Object.entries(entries).forEach(([key,entry])=>cache(key,entry.value));
  }
  async function save(key,value) {
    const result=await api('POST',{key,value,version:entries[key]?.version || 0});
    entries[key]=result.entry;cache(key,result.entry.value);
    return result.entry.value;
  }
  const ready=(async()=>{
    await refresh();
    if (!browserCache) return;
    // Only migrate missing keys: an old browser must never overwrite server settings.
    let keys=[];
    try {keys=Object.keys(localStorage).filter(allowed);}catch{}
    for(const key of keys) {
      if(entries[key])continue;
      try {await save(key,JSON.parse(localStorage.getItem(key)));}
      catch(e) {await refresh();if(!entries[key])throw new Error('기존 브라우저 설정을 서버로 옮기지 못했습니다. '+e.message);}
    }
  })();
  ready.catch(()=>{}); // Individual views show failures; never claim a local-only save succeeded.
  window.sharedSettings={ready,refresh,save,get:key=>entries[key]?.value};
})();
