"use strict";
(() => {
  const el=id=>document.getElementById(id);
  const node=(tag,text='',cls='')=>{const n=document.createElement(tag);n.textContent=text;n.className=cls;return n;};
  const kinds=['us','domestic','pension','irp','isa'];
  const profiles=window.accountProfiles;
  const demoSetup=window.browserDemoSetup;
  const navigationReady=()=>!profiles?.canAdd||profiles.navigationLoaded();
  function availableKinds(){
    const activeKind=profiles?.activeKind||demoSetup?.listAdditionalAccounts?.().find(item=>item.id===demoSetup.activeAccountId)?.kind;
    return activeKind?[activeKind]:kinds.filter(kind=>window.isBaseAccountVisible?.(kind)
      ?? (!profiles?.isBaseUnlinked?.(kind)&&!demoSetup?.isBaseAccountRemoved?.(kind)));
  }
  let account='us', history=[], fills=[], generation=0, fillStatus='', historyError='', routed=false;
  const view=()=>kinds.includes(location.hash.slice(1))?location.hash.slice(1):['','home','main-content'].includes(location.hash.slice(1))?null:'us';
  async function get(path){
    const response=await fetch(path,{headers:{'X-Rebalancer-Token':document.querySelector('meta[name=rebalancer-token]').content}});
    const data=await response.json();if(!response.ok)throw new Error(data.error||'조회하지 못했습니다.');return data;
  }
  const money=(n,c)=>n==null?'—':Number(n).toLocaleString('ko-KR',{maximumFractionDigits:c==='USD'?4:0})+(c==='KRW'?'원':' '+c);
  const pct=n=>n==null?'—':Number(n).toFixed(2)+'%';
  function renderChart(){
    const selected=history.find(x=>x.kind===account);
    const available=availableKinds();
    el('account-performance-tabs').replaceChildren(...history.filter(x=>available.includes(x.kind)&&(!view()||x.kind===view())).map(x=>{
      const b=node('button',x.title,'history-tab'+(x.kind===account?' active':''));b.type='button';b.onclick=()=>select(x.kind);return b;
    }));
    const series=selected?.series||[], points=series.filter(p=>p.return_pct!==null&&Number.isFinite(Number(p.return_pct)));
    const chart=el('account-performance-chart');chart.replaceChildren();
    const last=series.at(-1);
    el('account-performance-status').textContent=historyError||(!last?'저장된 계좌 기록이 없습니다. 조회 기록이 쌓이면 표시됩니다.':`${selected.title} · ${last.date} · 평가수익률 ${pct(last.return_pct)} · 평가손익 ${money(last.pnl,selected.currency)}`);
    if(!points.length){chart.append(node('p','매입금액이 없거나 조회되지 않아 수익률을 계산할 수 없습니다.','history-chart-empty'));return;}
    const svg=(tag,attrs={},text='')=>{const n=document.createElementNS('http://www.w3.org/2000/svg',tag);for(const[k,v]of Object.entries(attrs))n.setAttribute(k,v);n.textContent=text;return n;};
    const W=900,H=230,pad=24, values=points.map(p=>Number(p.return_pct));
    let min=Math.min(0,...values),max=Math.max(0,...values);if(max===min){min-=1;max+=1;}
    const dates=series.map(p=>Date.parse(p.date)), start=Math.min(...dates),end=Math.max(...dates);
    const x=p=>end===start?W/2:pad+(Date.parse(p.date)-start)/(end-start)*(W-2*pad);
    const y=v=>H-pad-(v-min)/(max-min)*(H-2*pad);
    const graphic=svg('svg',{viewBox:`0 0 ${W} ${H}`,role:'img','aria-label':`${selected.title} 보유자산 평가수익률 추이`,class:'history-svg'});
    graphic.append(svg('line',{x1:pad,x2:W-pad,y1:y(0),y2:y(0),stroke:'#d4dfdb','stroke-dasharray':'4 4'}));
    let path='',pen=false;
    for(const p of series){if(p.return_pct===null){pen=false;continue;}path+=`${pen?'L':'M'}${x(p)},${y(Number(p.return_pct))} `;pen=true;}
    graphic.append(svg('path',{d:path,class:'history-line',fill:'none','vector-effect':'non-scaling-stroke'}));
    for(const p of points){const dot=svg('circle',{cx:x(p),cy:y(Number(p.return_pct)),r:5,class:'history-hit'});dot.append(svg('title',{},`${p.date} · ${pct(p.return_pct)}`));graphic.append(dot);}
    const axis=node('div','','history-axis');axis.append(node('span',pct(max)),node('span',pct(min)));chart.append(axis,graphic);
    const labels=node('div','','history-dates');labels.append(node('span',series[0].date),node('span',series.at(-1).date));chart.append(labels);
    if(points.length===1)chart.append(node('p','현재는 기록 1개입니다. 이후 기록부터 선으로 연결됩니다.','history-chart-note'));
  }
  function renderFills(){
    const selected=el('fills-symbol').value,symbols=[...new Set(fills.map(r=>r.symbol))].sort();
    el('fills-symbol').replaceChildren(new Option('전체 종목',''),...symbols.map(s=>new Option(s,s)));
    el('fills-symbol').value=symbols.includes(selected)?selected:'';
    const rows=fills.filter(r=>!el('fills-symbol').value||r.symbol===el('fills-symbol').value);
    el('fills-status').textContent=fillStatus;
    el('fills-groups').replaceChildren();
    for(const symbol of [...new Set(rows.map(r=>r.symbol))]){
      const group=rows.filter(r=>r.symbol===symbol),detail=node('details','','trade-history-group');detail.open=true;
      const name=group.find(r=>r.name&&r.name!==symbol)?.name;
      detail.append(node('summary',`${name?`${name} (${symbol})`:symbol} · ${group.length}건`));
      const wrap=node('div','','table-wrap'),table=node('table','','grid responsive-grid'),head=node('thead'),hr=node('tr');
      const labels=['주문 일시','구분','결과','수량','평균 체결가','체결 금액','거래 매체'];
      const statusLabels={filled:'전량 체결',partial:'일부 체결',partial_open:'일부 체결 · 잔량 미체결',open:'미체결',executed:'체결'};
      labels.forEach(l=>hr.append(node('th',l)));head.append(hr);table.append(head);const body=node('tbody');
      for(const r of group){const tr=node('tr'),time=r.time?.replace(/^(\d{2})(\d{2})(\d{2})$/,'$1:$2:$3')||'';
        const timestamp=r.date?[r.date,time].filter(Boolean).join(' '):'—';
        const quantities=[r.order_qty!=null?`주문 ${r.order_qty}주`:'',`체결 ${r.filled_qty}주`,
          r.remaining_qty!=null?`미체결 ${r.remaining_qty}주`:''].filter(Boolean).join(' · ');
        const values=[timestamp,r.side==='buy'?'매수':'매도',statusLabels[r.result]||'체결',quantities,
          money(r.fill_price,r.currency),money(r.fill_amount,r.currency),r.channel];
        values.forEach((value,i)=>{const td=node('td',value);td.dataset.label=labels[i];tr.append(td);});
        const hint=[r.date?r.time_basis:'',r.order_no?`주문번호 ${r.order_no}`:''].filter(Boolean).join(' · ');
        if(hint)tr.firstChild.append(node('span',hint,'sym-label'));
        body.append(tr);}
      table.append(body);wrap.append(table);detail.append(wrap);el('fills-groups').append(detail);
    }
  }
  async function loadFills(refresh=false){
    const id=++generation,requested=account;el('fills-refresh').disabled=true;
    if(!navigationReady()||!availableKinds().includes(requested)){
      fills=[];
      fillStatus=navigationReady()?'조회할 계좌를 선택해 주세요.':'계좌 목록을 불러오는 중…';
      renderFills();
      return;
    }
    el('fills-status').textContent='한투 거래 결과 조회 중…';
    try{const data=await get('/api/fills/'+requested+(refresh?'/refresh':''));if(id!==generation)return;fills=data.orders||data.entries||[];
      fillStatus=data.env==='demo'?`모의 거래 ${fills.length}건`:data.status==='ok'?`${fills.length}건 · 동기화 ${new Date(data.as_of).toLocaleString('ko-KR')} · 체결 조회 ${data.start} ~ ${data.end}`:data.message;
      if(data.open_status==='error')fillStatus+=' · 현재 미체결 주문은 조회하지 못했습니다.';
      else if(requested==='irp'&&(data.status==='ok'||data.status==='partial'))fillStatus+=' · IRP는 당일 조회와 이전 저장분을 표시합니다.';
      if(data.status==='ok'&&!fills.length&&data.open_status!=='error')fillStatus+=' · 조회된 거래 결과가 없습니다.';
    }catch(e){if(id!==generation)return;fillStatus=e.message+' · 새 조회에 실패했습니다.';}
    finally{if(id===generation){el('fills-refresh').disabled=false;renderFills();}}
  }
  async function loadChart(){try{const data=await get('/api/history');history=data.accounts||[];historyError='';}catch(e){historyError=e.message;}renderChart();}
  function select(kind){if(account!==kind){fills=[];fillStatus='';el('fills-symbol').value='';}account=kind;el('fills-account').value=kind;renderChart();renderFills();loadFills();}
  function updateAccountOptions(){
    const choices=availableKinds();
    el('account-performance').hidden=!choices.length;
    el('broker-fills').hidden=!choices.length;
    const picker=el('fills-account');
    for(const option of picker.options||[]) option.hidden=option.disabled=!choices.includes(option.value);
    picker.disabled=!navigationReady()||Boolean(view())||!choices.length;
    return choices;
  }
  function route(){
    const choices=updateAccountOptions();
    if(!navigationReady()){loadFills();return;}
    const kind=view();
    const next=kind||(choices.includes(account)?account:choices[0]);
    routed=true;
    select(choices.includes(next)?next:'');
    loadChart();
  }
  el('fills-account').addEventListener('change',()=>select(el('fills-account').value));
  el('fills-symbol').addEventListener('change',renderFills);
  el('fills-refresh').addEventListener('click',()=>loadFills(true));
  document.querySelectorAll('[data-open-trade-history]').forEach(b=>b.addEventListener('click',()=>el('broker-fills').scrollIntoView({behavior:'smooth'})));
  document.querySelectorAll('[data-open-account-performance]').forEach(b=>b.addEventListener('click',()=>el('account-performance').scrollIntoView({behavior:'smooth'})));
  window.addEventListener('hashchange',route);
  document.addEventListener('account-navigation-updated',()=>{
    if(!routed||!updateAccountOptions().includes(account)) route();
  });
  document.addEventListener('account-overview-updated',loadChart);
  document.addEventListener('kr-order-updated',()=>{loadFills();loadChart();});
  document.addEventListener('visibilitychange',()=>{if(!document.hidden){loadFills();loadChart();}});
  setInterval(()=>{if(!document.hidden){loadFills();loadChart();}},60000);
  route();
})();
