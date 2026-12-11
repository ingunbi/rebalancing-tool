"use strict";
// 원화 계좌 비교 화면: 실행 API·주문 ID를 사용하지 않습니다.
(() => {
  const root = document.getElementById('irp-planner');
  if (!root) return;
  const el = id => document.getElementById(id);
  const money = n => `${Number(n).toLocaleString('ko-KR', {maximumFractionDigits:0})}원`;
  let account = null, draftKey = '', revision = 0, loading = false, requestId = 0, renderId = 0;
  const names = {domestic:'국내주식',pension:'연금저축',irp:'IRP',isa:'ISA'};
  const targetLimit = 30;
  const targetEntry = {
    add:'irp-add', entry:'irp-target-entry', symbol:'irp-target-symbol', name:'irp-target-name', status:'irp-target-status',
  };
  const node = (tag, attrs = {}, ...children) => {
    const n = document.createElement(tag);
    Object.entries(attrs).forEach(([k,v]) => k.startsWith('on') ? n.addEventListener(k.slice(2),v) : n.setAttribute(k,v));
    children.flat().forEach(c => c != null && n.append(c));
    return n;
  };
  const settlementCash = data => Object.hasOwn(data, 'settlement_cash') ? data.settlement_cash
    : Object.hasOwn(data.totals, 'cash_d2') ? data.totals.cash_d2 : data.totals.deposit;
  function showCashBasis(data) {
    const settled = settlementCash(data);
    el('irp-deposit-note').textContent = `D+2 정산예수금 ${settled == null ? '확인 불가' : money(settled)} · 최근 체결을 반영한 금액이며 주문가능금액과 다를 수 있습니다.`;
  }
  function invalidate() {
    revision++;
    window.krOrderUI?.invalidate();
    el('irp-results').hidden = true;
    for (const key of ['total', 'cash', 'sell', 'buy']) el('kr-stat-' + key).textContent = '—';
    for (const key of ['cash', 'sell', 'buy']) el('kr-stat-' + key + '-sub').textContent = '';
    if (account) showCashBasis(account);
    el('irp-message').textContent = '설정이 바뀌었습니다. 다시 비교해 주세요.';
  }
  function addRow(t = {}) {
    const row = node('div', {class:'weight-field'});
    const code = node('span', {class:'weight-symbol'}, t.symbol || '새 종목');
    const name = node('span', {class:'weight-description',title:t.name || ''}, t.name || '종목 정보를 입력하세요');
    const weight = node('input', {type:'number',min:'0',max:'100',step:'any',inputmode:'decimal',value:t.weight ?? 0,'data-field':'weight','aria-label':`${t.name || t.symbol || '새 종목'} 목표 비중 (%)`});
    const details = targetEditorRow({
      fieldLabel:'종목코드',
      fieldAttrs:{'data-field':'symbol', 'aria-label':'종목코드', maxlength:6, inputmode:'numeric', value:t.symbol || ''},
      nameAttrs:{'data-field':'name', 'aria-label':'종목명', maxlength:80, value:t.name || ''},
      removeLabel:`${t.symbol || '새 종목'} 목표 종목 삭제`,
      onRemove:()=>{
        if (loading || el('irp-fields').disabled) return;
        row.remove();
        details.remove();
        setTargetStatus(targetEntry, `${code.textContent} 종목을 목표 목록에서 삭제했습니다.`);
        invalidate();
        total();
        el(targetEntry.add).focus();
      },
    });
    row.targetEditor = details;
    el('irp-target-editors').append(details);
    details.addEventListener('input', ()=>{
      const symbol = details.querySelector('[data-field=symbol]').value.trim();
      const description = details.querySelector('[data-field=name]').value.trim();
      code.textContent = symbol || '새 종목';
      name.textContent = description || '종목 정보를 입력하세요';
      name.title = description;
      weight.setAttribute('aria-label', `${description || code.textContent} 목표 비중 (%)`);
      details.querySelector('button').setAttribute('aria-label', `${code.textContent} 목표 종목 삭제`);
    });
    row.append(code, name, node('label', {class:'percent-input'},weight,node('span',{'aria-hidden':'true'},'%')));
    el('irp-targets').append(row);
    total();
    return weight;
  }
  function confirmTarget() {
    if (el(targetEntry.entry).hidden || loading || el('irp-fields').disabled) return;
    const input = el(targetEntry.symbol);
    const symbol = input.value.trim();
    const targets = rows();
    let error;
    if (!/^\d{6}$/.test(symbol)) error = '종목코드는 숫자 6자리로 입력해 주세요.';
    else if (targets.some(target => target.symbol === symbol)) error = `${symbol}은 이미 목표 종목에 있습니다.`;
    else if (targets.length >= targetLimit) error = `목표 종목은 최대 ${targetLimit}개까지 추가할 수 있습니다.`;
    if (error) {
      setTargetStatus(targetEntry, error, true);
      input.focus();
      return;
    }
    const weight = addRow({symbol, name:el(targetEntry.name).value.trim(), weight:0});
    setTargetEntry(targetEntry, false);
    setTargetStatus(targetEntry, `${symbol} 종목을 추가했습니다. 목표 비중을 입력하세요.`);
    invalidate();
    weight.focus();
  }
  function rows() {
    return [...el('irp-targets').children].map(row => Object.fromEntries([...row.querySelectorAll('input'),...row.targetEditor.querySelectorAll('input')].map(i=>[i.dataset.field,i.value.trim()])));
  }
  function total() {
    const targets = rows();
    const value = targets.reduce((s,r)=>s+Number(r.weight),0);
    el(targetEntry.add).disabled = targets.length >= targetLimit;
    el('irp-weight-total').textContent = `${Number.isFinite(value)?value.toFixed(2):'—'}%`;
    el('irp-cash-weight').textContent = Number.isFinite(value) && value <= 100 + 1e-9 ? `${Math.max(0, 100 - value).toFixed(2)}%` : '합계 확인 필요';
  }
  function controls() {
    el('irp-cash-field').hidden = el('irp-cash-mode').value === 'deposit';
    el('irp-buy-limit-help').textContent = el('irp-no-sell').checked
      ? '매수만 선택한 상태에서 총매수 한도에 0을 입력하면 주문할 수량이 없습니다.'
      : '총매수 한도에 0을 입력하면 매도대금만 사용합니다.';
  }
  function payload() { return {targets:rows(),cash_mode:el('irp-cash-mode').value,cash:ungroupAmount(el('irp-cash').value.trim()),fee_pct:el('irp-fee').value,
    buy_limit:ungroupAmount(el('irp-buy-limit').value.trim()) || null}; }
  function restore(useDefaults = false) {
    const saved = useDefaults ? null : window.sharedSettings.get(draftKey);
    setTargetEntry(targetEntry, false);
    setTargetStatus(targetEntry, '');
    el('irp-targets').replaceChildren();
    el('irp-target-editors').replaceChildren();
    const targets = Array.isArray(saved?.targets) ? saved.targets.slice(0,targetLimit).filter(t=>t&&typeof t==='object') : window.ISA_TARGETS.targets.map(t=>({...t}));
    const known = new Set(targets.map(t=>t.symbol));
    (account.holdings || []).forEach(p=>{if(!known.has(p.symbol))targets.push({symbol:p.symbol,name:p.name,weight:0});});
    if (!targets.length) targets.push({});
    targets.forEach(addRow);
    if (!useDefaults) {
      el('irp-cash-mode').value = ['deposit','amount','simulation'].includes(saved?.cash_mode) ? saved.cash_mode : 'deposit';
      el('irp-cash').value = groupAmount(saved?.cash ?? 0);
      el('irp-buy-limit').value = groupAmount(saved?.buy_limit ?? '');
      el('irp-fee').value = saved?.fee_pct ?? '0.02';
    }
    controls(); invalidate();
    el('irp-message').textContent = saved ? '서버에 저장한 설정을 불러왔습니다.' : '기본 목표 비중을 적용했습니다. 추가 보유 종목은 0%로 표시합니다.';
  }
  window.renderIrpPlanner = async data => {
    const renderRequest=++renderId;
    root.hidden = !Object.hasOwn(names,data.kind) || !data.configured;
    if (root.hidden) {
      setTargetEntry(targetEntry, false);
      setTargetStatus(targetEntry, '');
      return;
    }
    el('irp-fields').disabled=true;
    try {await window.sharedSettings.ready;} catch(e) {el('irp-message').textContent=e.message;return;}
    if(renderRequest!==renderId)return;
    el('irp-fields').disabled=false;
    const key = `balance.${data.kind}.draft.v1.${data.env}.${data.account}`;
    account = data;
    root.setAttribute('aria-label', `${names[data.kind]} 리밸런싱 비교`);
    el('irp-defaults').hidden = false;

    if (draftKey !== key) {
      draftKey = key;
      el('irp-advanced').open = false;
      el('irp-no-sell').checked = false;
      restore();
    } else {
      const known = new Set(rows().map(t=>t.symbol));
      data.holdings.forEach(p=>{if(!known.has(p.symbol))addRow({symbol:p.symbol,name:p.name,weight:0});});
      invalidate();
    }
    showCashBasis(data);
    if (data.holdings.length || Number(settlementCash(data))>0 || el('irp-cash-mode').value==='simulation') compare(false);
    else el('irp-message').textContent += ' 계좌가 비어 있으면 입금 예정 금액으로 가상 비교하세요.';
  };
  function render(result, draft) {
    el('irp-results').hidden = false;
    window.krOrderUI?.ready(account,draft,result);
    const sellCount = result.rows.filter(row => row.trade_qty < 0).length;
    const buyCount = result.rows.filter(row => row.trade_qty > 0).length;
    el('kr-stat-total').textContent = money(result.total);
    el('kr-stat-cash-label').textContent = result.simulation ? '가정 현금' : 'D+2 정산예수금';
    const settled = settlementCash(account);
    el('kr-stat-cash').textContent = result.simulation ? money(result.cash) : settled == null ? '—' : money(settled);
    const cashBasis = result.sale_proceeds_only ? '매도대금만 사용' : `${result.simulation ? '가정 금액' : '사용할 현금'} ${money(result.cash)}`;
    el('kr-stat-cash-sub').textContent = `${cashBasis} · 거래 후 남는 대상 현금 ${money(result.cash_after)}`;
    for (const [side, count, amount] of [['sell', sellCount, result.sells], ['buy', buyCount, result.buys]]) {
      const value = el('kr-stat-' + side);
      value.textContent = count ? money(amount) : '없음';
      value.className = `stat-value ${count ? side : 'zero'}`;
      el('kr-stat-' + side + '-sub').textContent = count ? `${count}건 · 현재가 기준` : '거래할 종목 없음';
    }
    if (result.buy_budget != null) {
      const basis = result.buy_budget_live ? '한투 주문가능금액' : '비교에 사용한 현금';
      el('kr-stat-buy-sub').textContent = result.sale_proceeds_only ? `예상 매수 예산 ${money(result.buy_budget)} · 매도대금만 반영`
        : `예상 매수 예산 ${money(result.buy_budget)} · ${basis}${sellCount ? '과 예상 매도대금 반영' : ' 기준'}`;
      if (result.buy_limit != null) el('kr-stat-buy-sub').textContent += ` · 설정 한도 ${money(result.buy_limit)}`;
    }
    const comparisonBasis = [
      result.simulation ? '입금 예정 금액을 가정한 비교' : '조회 잔고 기준 비교',
      result.no_sell && '매도 없이 매수만',
      new Date(result.as_of).toLocaleString('ko-KR'),
      !account.read_only && !result.simulation && '최종 주문 조건은 확인창에서 확인하세요.',
    ];
    el('irp-result-basis').textContent = comparisonBasis.filter(Boolean).join(' · ');
    const rows = result.rows.map(row => {
      const note = row.excluded_buy_qty ? `매수 제외 ${row.excluded_buy_qty}주` : '';
      return {...row, label: row.name, current_weight: Number(row.current_pct) / 100,
        target_weight: Number(row.weight) / 100, post_weight: Number(row.after_pct) / 100,
        limit_price: account.read_only || result.simulation ? null : row.price, trade_amount: row.amount, note};
    });
    const chartRows = rows.map(row => ({symbol: row.symbol, label: row.label, current: row.current_weight,
      target: row.target_weight, after: row.post_weight}));
    chartRows.push({symbol:'KRW', label:'대상 내 현금', current:Number(result.cash_current_pct)/100,
      target:Number(result.cash_target_pct)/100, after:Number(result.cash_after_pct)/100});
    renderAllocationRows(chartRows, el('irp-chart'));
    const before = Math.max(...chartRows.map(row => Math.abs(row.current - row.target)));
    const after = Math.max(...chartRows.map(row => Math.abs(row.after - row.target)));
    el('kr-drift-before').textContent = `${(before * 100).toFixed(2)}%p`;
    el('kr-drift-after').textContent = `${(after * 100).toFixed(2)}%p`;
    el('kr-trade-count').textContent = `${sellCount + buyCount}종목`;
    el('kr-estimated-fees').textContent = money(result.fees);
    renderOrderRows(rows, el('irp-trades'), money);
    const manual = !['domestic','isa','pension'].includes(account.kind);
    const sequence = manual && sellCount && buyCount
      ? ' 한투 앱에서 매도를 먼저 하고, 매도대금이 주문가능금액에 들어오면 매수하세요.' : '';
    const amount = result.no_sell ? '사용할 현금' : '현금(매도대금 포함)';
    el('irp-message').textContent = (result.adjusted ? `${amount}이나 매수 한도에 맞춰 일부 매수 수량을 줄였습니다.`
      : manual ? '비교가 완료됐습니다. 실제 매매는 한투 앱에서 진행하세요.'
        : '비교가 완료됐습니다. 주문 계획 아래에서 리밸런싱을 실행할 수 있습니다.') + sequence;
  }
  async function compare(save) {

    invalidate();
    const data = payload();
    const draft = {...data, no_sell:el('irp-no-sell').checked};
    const wholeWon = value => isAmount(value) && Number.isInteger(Number(value)) && Number(value) <= 1e12;
    if ((data.cash_mode !== 'deposit' && !wholeWon(data.cash))
        || (data.buy_limit !== null && !wholeWon(data.buy_limit))) {
      el('irp-message').textContent = '사용 금액과 총매수 한도를 0원 이상 1조 원 이하의 정수로 입력하세요.';
      return;
    }
    const requested = revision;
    const request = ++requestId;
    const savedKey = draftKey;
    const kind = account.kind;
    let saved = false;
    loading=true; el('irp-fields').disabled=true;
    el('irp-message').textContent=`${names[account.kind]} 잔고와 현재가를 조회해 비교하는 중…`;
    try {
      if(save){await window.sharedSettings.save(savedKey,data);saved=true;}
      const response=await fetch(`/api/${kind}/compare`,{method:'POST',headers:{'Content-Type':'application/json','X-Rebalancer-Token':document.querySelector('meta[name="rebalancer-token"]').content},body:JSON.stringify(draft)});
      const result=await response.json();
      if(!response.ok)throw new Error(result.error || '비교하지 못했습니다.');
      if(requested!==revision)return;
      if (draft.no_sell && (result.no_sell !== true || result.rows.some(row => row.trade_qty < 0))) {
        throw new Error('매수 전용 비교 결과가 올바르지 않습니다.');
      }
      render(result,draft);
      if(saved)el('irp-message').textContent+=' 설정을 서버에 저장했습니다.';
    } catch(e) { if(requested===revision) el('irp-message').textContent=(saved?'설정은 서버에 저장했습니다. 비교 실패: ':'')+e.message; }
    finally {if(request===requestId){loading=false;el('irp-fields').disabled=false;}}
  }
  document.querySelectorAll('#account-view [data-plan-section]').forEach(button=>button.addEventListener('click',()=>{
    const section=el(button.dataset.planSection);
    if(section.closest('[hidden]')) {el('irp-message').textContent='설정으로 다시 비교하면 결과를 확인할 수 있습니다.';return;}
    if (section.id === 'kr-open-orders') window.krOrderUI?.refreshOpenOrders();
    section.scrollIntoView({behavior:'smooth',block:'start'});
  }));
  const isTargetEntryInput = target => target === el(targetEntry.symbol) || target === el(targetEntry.name);
  el('irp-defaults').addEventListener('click',()=>restore(true));
  el('irp-form').addEventListener('submit', e=>{e.preventDefault();compare(false);});
  el('irp-form').addEventListener('input', ({target}) => {
    if (isTargetEntryInput(target)) {
      setTargetStatus(targetEntry, '');
      return;
    }
    if (target === el('irp-no-sell')) return;
    if (target === el('irp-cash') || target === el('irp-buy-limit')) formatAmountInput(target);
    invalidate();total();controls();
  });
  el('irp-form').addEventListener('change', ({target}) => {
    if (isTargetEntryInput(target)) return;
    controls();
    if (target === el('irp-no-sell')) {
      compare(false);
      return;
    }
    invalidate();
  });
  el(targetEntry.add).addEventListener('click', ()=>{
    if (el(targetEntry.add).disabled || loading || el('irp-fields').disabled) return;
    setTargetStatus(targetEntry, '');
    setTargetEntry(targetEntry, true);
  });
  el('irp-target-confirm').addEventListener('click', confirmTarget);
  for (const id of [targetEntry.symbol, targetEntry.name]) {
    el(id).addEventListener('keydown', event => {
      if (event.key !== 'Enter' || event.isComposing) return;
      event.preventDefault();
      confirmTarget();
    });
  }
  el('irp-save').addEventListener('click',()=>compare(true));
  el('irp-restore').addEventListener('click',async()=>{
    const key=draftKey;
    try {await window.sharedSettings.refresh();if(key===draftKey)restore();}
    catch(e){if(key===draftKey)el('irp-message').textContent=e.message;}
  });
})();
