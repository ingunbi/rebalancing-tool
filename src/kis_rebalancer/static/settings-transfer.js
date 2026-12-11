"use strict";
(() => {
  const oldOrigin = 'https://old-balance.example.com';
  const newOrigin = 'https://balance.example.com';
  const menuKey = 'balance.navigation-order.v1';
  const allowedKey = key => key === menuKey || /^balance\.(domestic|pension|irp|isa)\.draft\.v1\.(real|mock|demo)\.[0-9*\-]+$/.test(key);
  const status = document.getElementById('transfer-status');
  const button = document.getElementById('transfer-start');
  const home = document.getElementById('transfer-home');
  const read = () => Object.fromEntries(Object.keys(localStorage).filter(allowedKey).map(key=>[key,localStorage.getItem(key)]));
  function valid(entries) {
    if (!entries || Array.isArray(entries) || typeof entries !== 'object' || Object.keys(entries).length > 50 || JSON.stringify(entries).length > 100000) return false;
    return Object.entries(entries).every(([key,value])=>{
      if(!allowedKey(key) || typeof value !== 'string')return false;
      try {
        const data=JSON.parse(value);
        if(key===menuKey)return Array.isArray(data) && data.length<=6 && data.every(k=>['home','us','domestic','pension','irp','isa'].includes(k));
        return data && Array.isArray(data.targets) && data.targets.length<=30 &&
          data.targets.every(t=>t && /^[0-9]{6}$/.test(t.symbol) && Number.isFinite(Number(t.weight)) && Number(t.weight)>=0 && Number(t.weight)<=100);
      } catch {return false;}
    });
  }
  if(location.origin===oldOrigin) {
    let entries;
    try { entries=read(); } catch {status.textContent='브라우저 저장소를 읽지 못했습니다.';return;}
    const count=Object.keys(entries).length;
    status.textContent=`이 브라우저에서 메뉴 순서 ${Object.hasOwn(entries,menuKey)?1:0}개, 계좌별 비중 설정 ${Object.keys(entries).filter(k=>k!==menuKey).length}개를 찾았습니다. 미국주식 비중은 같은 서버에 저장되어 새 주소에서도 유지됩니다.\n메뉴 순서: ${entries[menuKey] ? JSON.parse(entries[menuKey]).join(" → ") : "저장 없음"}`;
    if(!count)return;
    button.hidden=false;
    let target=null;
    const nonce=crypto.randomUUID();
    button.addEventListener('click',()=>{
      target=window.open(newOrigin+'/settings-transfer.html#'+nonce,'balance-settings-transfer');
      if(!target) {status.textContent='팝업을 허용한 뒤 다시 눌러 주세요.';return;}
      status.textContent='새 주소에 설정을 전달하는 중…';
    });
    window.addEventListener('message',event=>{
      if(event.origin!==newOrigin || event.source!==target || event.data?.nonce!==nonce)return;
      if(event.data.type==='balance-settings-ready')target.postMessage({type:'balance-settings-data',nonce,entries},newOrigin);
      if(event.data.type==='balance-settings-done')status.textContent=`설정 ${event.data.count}개를 새 주소로 옮겼습니다. 기존 주소의 설정도 유지됩니다.`;
    });
  } else if(location.origin===newOrigin) {
    const source=window.opener;
    const nonce=location.hash.slice(1);
    history.replaceState(null,'',location.pathname);
    if(!source || !/^[a-f0-9-]{36}$/.test(nonce)) {
      status.textContent='기존 주소에서 이전을 시작해 주세요.';
      home.href=oldOrigin+'/settings-transfer.html';home.textContent='기존 설정 가져오기';home.hidden=false;return;
    }
    status.textContent='기존 주소의 설정을 기다리는 중…';
    let complete=false;
    window.addEventListener('message',event=>{
      if(complete || event.origin!==oldOrigin || event.source!==source || event.data?.type!=='balance-settings-data' || event.data.nonce!==nonce)return;
      const entries=event.data.entries;
      if(!valid(entries)){status.textContent='설정 형식을 확인하지 못해 이전하지 않았습니다.';return;}
      const before={};
      try {
        for(const key of Object.keys(entries))before[key]=localStorage.getItem(key);
        localStorage.setItem('balance.settings-migration.backup.v1',JSON.stringify(before));
        for(const [key,value] of Object.entries(entries))localStorage.setItem(key,value);
        if(Object.entries(entries).some(([key,value])=>localStorage.getItem(key)!==value))throw new Error();
        complete=true;
        status.textContent=`설정 ${Object.keys(entries).length}개 이전 완료\n메뉴 순서와 저장된 계좌별 비중 설정을 확인했습니다. 미국주식 설정은 기존 서버 값을 그대로 사용합니다.`;
        home.hidden=false;
        source.postMessage({type:'balance-settings-done',nonce,count:Object.keys(entries).length},oldOrigin);
      } catch {
        for(const [key,value] of Object.entries(before)){try{value===null?localStorage.removeItem(key):localStorage.setItem(key,value);}catch{}}
        status.textContent='설정을 저장하지 못했습니다. 기존 주소의 설정은 그대로 유지됩니다.';
      }
    });
    source.postMessage({type:'balance-settings-ready',nonce},oldOrigin);
  } else status.textContent='설정 이전을 지원하지 않는 주소입니다.';
})();
