"use strict";
// 원화 계좌 비교 화면: 실행 API·주문 ID를 사용하지 않습니다.
(() => {
  const root = document.getElementById('irp-planner');
  if (!root) return;
  const el = id => document.getElementById(id);
  const money = n => `${Number(n).toLocaleString('ko-KR', {maximumFractionDigits:0})}원`;
  let account = null, draftKey = '', revision = 0, loading = false, requestId = 0, renderId = 0;
  const names = {domestic:'국내주식',pension:'연금저축',irp:'IRP',isa:'ISA'};
  const cashModes = ['deposit','amount','percent','simulation'];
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
    const mode = el('irp-cash-mode').value;
    const percent = mode === 'percent';
    const cash = el('irp-cash');
    const type = percent ? 'number' : 'text';
    if (cash.type !== type) {
      cash.type = type;
      cash.value = percent ? '100' : '0';
    }
    cash.inputMode = percent ? 'decimal' : 'numeric';
    cash.min = percent ? '0' : '';
    cash.max = percent ? '100' : '';
    cash.step = percent ? 'any' : '';
    el('irp-cash-field').hidden = mode === 'deposit';
    el('irp-cash-value-label').textContent = percent ? '사용 비율 (%)' : '계산에 포함할 총현금 (원)';
    el('irp-buy-limit-help').textContent = el('irp-no-sell').checked
      ? '매수만 선택한 상태에서 총매수 한도에 0을 입력하면 주문할 수량이 없습니다.'
      : '총매수 한도에 0을 입력하면 매도대금만 사용합니다.';
  }
  function payload() {
    return {targets:rows(), cash_mode:el('irp-cash-mode').value, cash:ungroupAmount(el('irp-cash').value.trim()),
      fee_pct:el('irp-fee').value, buy_limit:ungroupAmount(el('irp-buy-limit').value.trim()) || null,
      band_pp:el('irp-band').value || '0', min_trade:ungroupAmount(el('irp-min-trade').value.trim()) || '0',
      unmanaged:el('irp-unmanaged').value || null, price_mode:el('kr-order-price-mode').value};
  }
  function priceMode(savedMode) {
    if (savedMode === 'current' || savedMode === 'best') return savedMode;
    if (account.kind === 'irp' || account.read_only) return 'current';
    if (!window.browserDemoSetup && !window.accountProfiles?.activeId) {
      try {
        const legacyMode = localStorage.getItem('kr-order-price-mode');
        if (legacyMode === 'current' || legacyMode === 'best') return legacyMode;
      } catch {}
    }
    return 'current';
  }
  function includeHoldings(targets, add) {
    if (el('irp-unmanaged').value) return;
    const known = new Set(targets.map(t=>t.symbol));
    (account.holdings || []).forEach(p=>{if(!known.has(p.symbol))add({symbol:p.symbol,name:p.name,weight:0});});
  }
  function restore(useDefaults = false) {
    const saved = useDefaults ? null : window.sharedSettings.get(draftKey);
    const scoped = Boolean(window.accountProfiles?.activeId);
    setTargetEntry(targetEntry, false);
    setTargetStatus(targetEntry, '');
    el('irp-targets').replaceChildren();
    el('irp-target-editors').replaceChildren();
    const defaults = scoped ? [] : window.ISA_TARGETS.targets;
    const targets = Array.isArray(saved?.targets) ? saved.targets.slice(0,targetLimit).filter(t=>t&&typeof t==='object') : defaults.map(t=>({...t}));
    if (!useDefaults) {
      el('irp-cash-mode').value = cashModes.includes(saved?.cash_mode) ? saved.cash_mode : 'deposit';
      controls();
      el('irp-cash').value = saved?.cash_mode === 'percent' ? (saved.cash ?? 100) : groupAmount(saved?.cash ?? 0);
      el('irp-buy-limit').value = groupAmount(saved?.buy_limit ?? '');
      el('irp-fee').value = saved?.fee_pct ?? '0.02';
      el('irp-band').value = saved?.band_pp ?? '0';
      el('irp-min-trade').value = groupAmount(saved?.min_trade ?? '0');
      const defaultUnmanaged = scoped ? 'ignore' : '';
      el('irp-unmanaged').value = saved?.unmanaged === null ? ''
        : ['ignore','sell'].includes(saved?.unmanaged) ? saved.unmanaged : defaultUnmanaged;
      el('kr-order-price-mode').value = priceMode(saved?.price_mode);
    }
    if (!scoped || saved) includeHoldings(targets, target => targets.push(target));
    if (scoped && !targets.length) el('irp-advanced').open = true;
    if (!targets.length) targets.push({});
    targets.forEach(addRow);
    controls(); invalidate();
    el('irp-message').textContent = saved ? '서버에 저장한 설정을 불러왔습니다.' : scoped ? '목표 종목과 비중을 입력해 주세요.' : '기본 목표 비중을 적용했습니다.';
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
    const readOnly = data.kind === 'irp' || data.read_only;
    el('irp-price-mode-label').textContent = readOnly ? '비교 가격' : '주문 가격';
    el('irp-limit-price-title').textContent = readOnly ? '참고 지정가' : '주문 지정가';
    const scoped = Boolean(window.accountProfiles?.activeId);
    el('irp-defaults').hidden = scoped;

    if (draftKey !== key) {
      draftKey = key;
      el('irp-advanced').open = false;
      el('irp-no-sell').checked = false;
      restore();
    } else {
      includeHoldings(rows(), addRow);
      invalidate();
    }
    showCashBasis(data);
    if (scoped && !rows().some(row => row.symbol)) return;
    if (data.holdings.length || Number(settlementCash(data))>0 || el('irp-cash-mode').value==='simulation') compare(false);
    else el('irp-message').textContent += ' 계좌가 비어 있으면 입금 예정 금액으로 가상 비교하세요.';
  };
  function render(result, draft) {
    el('irp-results').hidden = false;
    window.krOrderUI?.ready(account,draft,result);
    const readOnly = account.kind === 'irp' || account.read_only;
    const usesBestQuote = !readOnly && !result.simulation && draft.price_mode === 'best';
    const priceLabel = readOnly ? '참고 지정가' : usesBestQuote ? '비교 기준가' : '주문 지정가';
    el('irp-limit-price-title').textContent = priceLabel;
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
      result.ignored_symbols?.length && `목표 외 보유 종목 ${result.ignored_symbols.length}개 제외`,
      new Date(result.as_of).toLocaleString('ko-KR'),
      readOnly && (result.price_mode === 'best' ? '상대 1호가 참고 지정가' : '현재가 참고 지정가'),
      readOnly && '수량과 예상 거래금액은 현재가 기준이며 지정가는 참고용입니다.',
      !readOnly && !result.simulation && (usesBestQuote
        ? '현재가로 비교했습니다. 상대 1호가 지정가는 주문 확인창에서 확인하세요.'
        : '최종 주문 조건은 확인창에서 확인하세요.'),
    ];
    el('irp-result-basis').textContent = comparisonBasis.filter(Boolean).join(' · ');
    const rows = result.rows.map(row => {
      const note = row.excluded_buy_qty ? `매수 제외 ${row.excluded_buy_qty}주` : row.note;
      const limitPrice = readOnly ? row.reference_price : result.simulation ? null : row.price;
      return {...row, label: row.name, current_weight: Number(row.current_pct) / 100,
        target_weight: Number(row.weight) / 100, post_weight: Number(row.after_pct) / 100,
        limit_price: limitPrice, limit_price_label: priceLabel,
        trade_amount: row.amount, note};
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
    const sequence = readOnly && sellCount && buyCount
      ? ' 한투 앱에서 매도를 먼저 하고, 매도대금이 주문가능금액에 들어오면 매수하세요.' : '';
    const amount = result.no_sell ? '사용할 현금' : '현금(매도대금 포함)';
    el('irp-message').textContent = (result.adjusted ? `${amount}이나 매수 한도에 맞춰 일부 매수 수량을 줄였습니다.`
      : readOnly ? '비교가 완료됐습니다. 실제 매매는 한투 앱에서 진행하세요.'
        : '비교가 완료됐습니다. 주문 계획 아래에서 리밸런싱을 실행할 수 있습니다.') + sequence;
  }
  async function compare(save) {

    invalidate();
    const data = payload();
    const draft = {...data, no_sell:el('irp-no-sell').checked};
    const wholeWon = value => isAmount(value) && Number.isInteger(Number(value)) && Number(value) <= 1e12;
    const percent = value => isAmount(value) && Number(value) <= 100;
    if ((['amount','simulation'].includes(data.cash_mode) && !wholeWon(data.cash))
        || (data.buy_limit !== null && !wholeWon(data.buy_limit)) || !wholeWon(data.min_trade)) {
      el('irp-message').textContent = '사용 금액, 총매수 한도, 최소 거래금액은 0원부터 1조 원까지 1원 단위로 입력하세요.';
      return;
    }
    if ((data.cash_mode === 'percent' && !percent(data.cash)) || !percent(data.band_pp)) {
      el('irp-message').textContent = '사용 비율과 허용 비중 오차는 0부터 100까지 입력하세요.';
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
      if (!response.ok) {
        const error = new Error(result.error || '비교하지 못했습니다.');
        error.code = result.code;
        throw error;
      }
      if(requested!==revision)return;
      if (draft.no_sell && (result.no_sell !== true || result.rows.some(row => row.trade_qty < 0))) {
        throw new Error('매수 전용 비교 결과가 올바르지 않습니다.');
      }
      render(result,draft);
      if(saved)el('irp-message').textContent+=' 설정을 서버에 저장했습니다.';
    } catch (e) {
      if (requested === revision) {
        el('irp-message').textContent = (saved ? '설정은 서버에 저장했습니다. 비교 실패: ' : '') + e.message;
        window.requestReconnectAfterBalanceFailure?.(kind, e);
      }
    }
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
    if (target === el('irp-no-sell') || target === el('kr-order-price-mode')) return;
    if ((target === el('irp-cash') && target.type === 'text') || target === el('irp-buy-limit')
        || target === el('irp-min-trade')) formatAmountInput(target);
    invalidate();total();controls();
  });
  el('irp-form').addEventListener('change', ({target}) => {
    if (loading || isTargetEntryInput(target)) return;
    controls();
    if (target === el('irp-no-sell') || target === el('kr-order-price-mode')) {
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
