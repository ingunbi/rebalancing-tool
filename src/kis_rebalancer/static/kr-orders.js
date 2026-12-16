"use strict";
(() => {
  const el = id => document.getElementById(id);
  const names = { domestic: '국내주식', isa: 'ISA', pension: '연금저축' };
  const current = () => location.hash === '#main-content' ? document.body.dataset.view : location.hash.slice(1);
  const won = value => Number(value).toLocaleString('ko-KR') + '원';
  const sideText = side => side === 'buy' ? '매수' : '매도';
  const confirmation = kind => `${names[kind]} 전체 주문`;
  let account = null;
  let draft = null;
  let plan = null;
  let busy = false;
  let version = 0;
  let recordsRequest = 0;
  let openRequest = 0;
  let lastExecution = '';
  let lastHistory = '';
  let blocked = false;
  let demoPending = false;

  function syncAction() {
    el('kr-order-prepare').disabled = busy || blocked || !draft;
  }

  function invalidate() {
    version++;
    draft = null;
    plan = null;
    syncAction();
    if (!busy) el('kr-order-dialog').close();
  }

  function route() {
    invalidate();
    account = null;
    blocked = false;
    demoPending = false;
    recordsRequest++;
    openRequest++;
    lastExecution = '';
    lastHistory = '';
    for (const id of ['kr-order-action', 'kr-order-panel', 'kr-open-orders', 'kr-open-orders-link']) el(id).hidden = true;
    for (const id of ['kr-order-deferred', 'kr-order-records', 'kr-open-orders-list']) el(id).replaceChildren();
    el('kr-open-orders-list').removeAttribute('aria-busy');
    el('kr-open-orders-refresh').disabled = false;
  }

  function connect(data) {
    if (data.kind !== current() || !Object.hasOwn(names, data.kind) || !data.configured || data.read_only) {
      route();
      return;
    }
    if (account?.kind === data.kind && account.account === data.account && account.env === data.env) {
      if (!el('kr-open-orders-refresh').disabled) refreshOpenOrders();
      return;
    }
    route();
    account = data;
    el('kr-open-orders').hidden = false;
    el('kr-open-orders-link').hidden = false;
    records();
    refreshOpenOrders();
  }

  function ready(data, payload, comparison) {
    if (!account || account.kind !== data.kind || current() !== data.kind) return;
    const sellCount = comparison.rows.filter(row => row.trade_qty < 0).length;
    const buyCount = comparison.rows.filter(row => row.trade_qty > 0).length;
    const orderable = !data.read_only && !comparison.simulation && sellCount + buyCount > 0;
    draft = orderable ? structuredClone(payload) : null;
    el('kr-order-action').hidden = false;
    el('kr-action-title').textContent = sellCount + buyCount
      ? `매도 ${sellCount}건 ${won(comparison.sells)} · 매수 ${buyCount}건 ${won(comparison.buys)}`
      : '리밸런싱 주문할 종목이 없습니다.';
    el('kr-order-message').textContent = comparison.simulation
      ? '입금 예정 금액으로 계산한 비교입니다. 주문하려면 실제 예수금으로 다시 비교하세요.'
      : data.env === 'demo' ? '가상 잔고와 시세를 사용해 모의 체결을 체험할 수 있습니다.'
        : '실행을 누르면 최신 가격과 수량을 확인할 수 있습니다.';
    el('kr-order-prepare').textContent = data.env === 'demo' ? '모의 리밸런싱 실행…' : '리밸런싱 실행…';
    syncAction();
  }

  function orderCells(row, lastCell) {
    return [
      h('td', { 'data-label': '구분' }, h('span', { class: `tag ${row.side}` }, sideText(row.side))),
      h('td', { class: 'sym cell-primary', 'data-label': '종목' }, row.symbol,
        row.name && row.name !== row.symbol ? h('span', { class: 'sym-label' }, row.name) : null),
      h('td', { class: 'num', 'data-label': '수량' }, `${row.qty}주`),
      h('td', { class: 'num', 'data-label': '지정가' }, won(row.limit_price)),
      lastCell,
    ];
  }

  function excludedText(rows) {
    return rows?.length ? `매수 제외 ${rows.map(row => `${row.name || row.symbol} ${row.qty}주`).join(' · ')}` : '';
  }

  async function prepare() {
    if (busy || blocked || !draft || !account) return;
    const requested = account;
    const revision = version;
    busy = true;
    syncAction();
    el('kr-order-message').textContent = '잔고·현재가·미체결 주문을 확인하는 중…';
    try {
      const result = await api('POST', `/api/${requested.kind}/orders/prepare`, {...draft, price_mode: el('kr-order-price-mode').value});
      if (account !== requested || revision !== version) return;
      if (draft.no_sell && (result.no_sell !== true || result.rows.some(row => row.side !== 'buy'))) {
        throw new Error('매수 전용 주문안이 올바르지 않습니다. 다시 비교해 주세요.');
      }
      plan = result;
      showConfirmation(requested.kind);
      el('kr-order-message').textContent = '최종 주문안을 확인해 주세요. 주문안은 3분간 유효합니다.';
    } catch (error) {
      if (account === requested && version === revision) el('kr-order-message').textContent = error.message;
    } finally {
      busy = false;
      syncAction();
    }
  }

  function showConfirmation(kind) {
    const grouped = ['sell', 'buy'].map(side => {
      const orders = plan.rows.filter(row => row.side === side);
      const total = orders.reduce((sum, row) => sum + Number(row.limit_price) * row.qty, 0);
      return orders.length ? `${sideText(side)} ${orders.length}건 ${won(total)}` : null;
    });
    el('kr-confirm-env').className = `env-banner ${plan.env}`;
    el('kr-confirm-env').textContent = ENV[plan.env].banner(plan.account);
    el('kr-confirm-market').hidden = plan.env === 'demo';
    el('kr-confirm-market').textContent = '주문 가능 시간은 KRX 거래일 09:00~15:20(한국시간)입니다.';
    const best = plan.price_mode === 'best';
    el('kr-order-review').textContent = [plan.no_sell && '매도 없이 매수만', ...grouped].filter(Boolean).join(' · ') +
      (best ? ' (상대 1호가 지정가 기준, 수수료 제외)' : ' (현재가 지정가 기준, 수수료 제외)');
    const sells = plan.rows.some(row => row.side === 'sell');
    const basis = plan.env === 'demo' ? '모의 주문가능금액' : plan.buy_budget_live ? '한투 주문가능금액' : '비교에 사용한 현금';
    el('kr-confirm-cash').textContent = plan.sale_proceeds_only ? `예상 매수 예산 ${won(plan.buy_budget)} · 매도대금만 사용`
      : `예상 매수 예산 ${won(plan.buy_budget)} · ${basis}${sells ? '과 예상 매도대금 반영' : ' 기준'}`;
    if (plan.buy_limit != null) el('kr-confirm-cash').textContent += ` · 설정 한도 ${won(plan.buy_limit)} (예상 수수료 포함)`;
    const excluded = excludedText(plan.excluded_buys);
    el('kr-order-review-excluded').hidden = !excluded;
    el('kr-order-review-excluded').textContent = excluded;
    el('kr-order-review-list').replaceChildren(...plan.rows.map(row => h('tr', {}, ...orderCells(row,
      h('td', { class: 'num', 'data-label': '금액' }, won(Number(row.limit_price) * row.qty))))));
    const buyingPower = plan.env === 'demo' ? '모의 주문가능금액' : '실제 주문가능금액';
    el('kr-order-review-guide').textContent = `표시된 수량을 상한으로 ${sells ? '매도가 전량 체결된 뒤 ' : ''}${buyingPower}에 맞춰 한 번 주문합니다. 이후 자금이 들어와도 제외된 수량은 자동 주문되지 않습니다.` +
      (best && sells && plan.rows.some(row => row.side === 'buy') ? ' 매수 가격은 매도 체결 후 그때의 매도 1호가로 다시 정합니다.' : '');
    el('kr-order-confirm-label').textContent = `진행하려면 ‘${confirmation(kind)}’ 문구를 입력하세요.`;
    el('kr-order-confirm').value = '';
    el('kr-order-dialog-error').textContent = '';
    const submitButton = el('kr-order-submit');
    submitButton.disabled = true;
    submitButton.className = `btn ${plan.env === 'real' ? 'danger' : 'primary'}`;
    submitButton.textContent = plan.env === 'real' ? '실제 주문 넣기' : plan.env === 'demo' ? '모의 주문 넣기' : '주문 넣기';
    el('kr-order-dialog').showModal();
    el('kr-order-confirm').focus();
  }

  async function submit() {
    if (busy || !plan || !account || el('kr-order-confirm').value !== confirmation(account.kind)) return;
    const requested = account;
    const order = { plan_id: plan.id, batch: true, confirm: el('kr-order-confirm').value };
    busy = true;
    el('kr-order-submit').disabled = true;
    el('kr-order-cancel').disabled = true;
    syncAction();
    el('kr-order-dialog').close();
    el('kr-order-message').textContent = '주문을 제출하는 중…';
    try {
      const result = await api('POST', `/api/${requested.kind}/orders/execute`, order);
      if (account === requested) el('kr-order-message').textContent = result.message;
    } catch (error) {
      if (account === requested) el('kr-order-message').textContent = error.message;
    } finally {
      busy = false;
      el('kr-order-cancel').disabled = false;
      if (account === requested) {
        invalidate();
        await records();
        if (account === requested) {
          if (!el('kr-order-panel').hidden) el('kr-order-panel').scrollIntoView({ behavior: 'smooth', block: 'start' });
          refreshOpenOrders();
          document.dispatchEvent(new Event('kr-order-updated'));
        }
      }
      syncAction();
    }
  }

  function setStep(name, state, detail) {
    const step = el('kr-order-panel').querySelector(`[data-step="${name}"]`);
    step.dataset.state = state;
    step.querySelector('.step-detail').textContent = detail;
  }

  const statusLabels = {
    accepted: '접수', rejected: '거절', submitting: '접수 확인 중',
    unknown: '확인 필요', externally_checked: '한투 앱 확인',
  };

  function resultTag(row) {
    if (row.state === 'accepted' && row.filled_qty != null) {
      const filled = Number(row.filled_qty);
      const label = filled >= row.qty ? (row.filled ? '모의 체결' : '체결') : filled > 0 ? `일부 체결 ${filled}/${row.qty}주` : '접수 · 미체결';
      return h('span', { class: `tag ${filled >= row.qty ? 'ok' : 'pending'}` }, label);
    }
    return h('span', { class: `tag ${row.state === 'accepted' ? 'ok' : 'fail'}` }, statusLabels[row.state] || '확인 필요');
  }

  function renderExecution(execution, kind) {
    const panel = el('kr-order-panel');
    panel.hidden = !execution;
    if (!execution) return;
    const { records, deferred: job } = execution;
    const waiting = job?.state === 'waiting';
    const sells = records.filter(row => row.side === 'sell');
    const buys = records.filter(row => row.side === 'buy');
    const accepted = rows => rows.filter(row => row.state === 'accepted').length;
    const sellStatus = !sells.length ? 'skip' : accepted(sells) === sells.length ? 'done' : 'warn';
    setStep('sell', sellStatus, sells.length ? `${sells.length}건 중 ${accepted(sells)}건 접수` : '매도 접수 기록 없음');
    if (job?.sales_filled || (execution.env === 'demo' && sells.length && sells.every(row => row.filled))) {
      setStep('wait', 'done', '매도 전량 체결 확인');
    } else if (waiting && job.sales.length) {
      setStep('wait', 'active', '매도 전량 체결 대기 중');
    } else {
      setStep('wait', 'skip', sells.length ? '체결 내역은 거래 이력에서 확인하세요.' : '매도 없음');
    }
    if (waiting) {
      const checkingCash = job.sales_filled || !job.sales.length;
      setStep('buy', checkingCash ? 'active' : 'todo',
        checkingCash ? job.message : '매도가 체결되면 주문가능금액을 다시 확인합니다.');
    } else {
      const demoBuys = execution.env === 'demo' && buys.length && accepted(buys) === buys.length;
      const filled = buys.filter(row => row.filled).length;
      if (demoBuys && filled < buys.length) {
        setStep('buy', 'active', `모의 매수 체결 대기 · ${filled}/${buys.length}건 체결`);
      } else {
        // 주문가능금액에 맞춰 일부 수량을 뺀 것은 실패가 아닙니다. 거절·확인 필요만 경고로 표시합니다.
        const buyStatus = buys.length && accepted(buys) !== buys.length ? 'warn'
          : buys.length ? 'done' : job?.state === 'partial' ? 'warn' : 'skip';
        const detail = demoBuys ? `모의 매수 ${filled}건 체결` : job?.message ||
          (buys.length ? `${buys.length}건 중 ${accepted(buys)}건 접수` : '매수 접수 기록 없음');
        setStep('buy', buyStatus, detail);
      }
    }
    const fillable = buys.filter(row => row.state === 'accepted');
    if (!fillable.length) {
      setStep('buy-fill', waiting ? 'todo' : 'skip', waiting ? '매수 접수 후 체결을 확인합니다.' : '체결을 확인할 매수 없음');
    } else if (execution.fills_status !== 'ok') {
      setStep('buy-fill', 'skip', '체결 내역은 거래 이력에서 확인하세요.');
    } else {
      const done = fillable.filter(row => row.filled_qty >= row.qty).length;
      setStep('buy-fill', done === fillable.length ? 'done' : 'active',
        done === fillable.length ? '매수 전량 체결 확인' : `${fillable.length}건 중 ${done}건 전량 체결 · 체결 대기 중`);
    }
    el('kr-exec-env').textContent = ENV[execution.env].banner(execution.account);
    const summary = el('kr-exec-summary');
    summary.hidden = false;
    summary.textContent = [execution.message, excludedText(execution.excluded_buys)].filter(Boolean).join(' · ');
    const results = el('kr-exec-results');
    results.hidden = !records.length;
    results.tBodies[0].replaceChildren(...records.map(row => h('tr', {}, ...orderCells(row,
      h('td', { 'data-label': '결과' }, resultTag(row))),
      h('td', { class: 'result-message', 'data-label': '주문번호 / 메시지' }, row.order_no || row.message))));
    const choices = el('kr-order-deferred');
    choices.replaceChildren();
    if (waiting) {
      const orders = job.rows.filter(row => execution.unsubmitted.includes(row.symbol));
      const button = h('button', { class: 'btn', type: 'button' }, '자동 매수 대기 취소');
      button.onclick = async () => {
        button.disabled = true;
        try {
          await api('POST', `/api/${kind}/orders/cancel-deferred`, { id: job.id });
          await loadRecordsFor(kind);
        } catch (error) {
          if (account?.kind === kind) summary.textContent = error.message;
          button.disabled = false;
        }
      };
      choices.append(h('p', { class: 'muted small' }, `대기 중인 매수 ${orders.map(row => `${row.symbol} ${row.qty}주`).join(' · ')}`), button);
    }
  }

  function renderHistory(rows, kind) {
    rows = rows.filter(row => ['unknown', 'submitting'].includes(row.state));
    el('kr-order-history').hidden = !rows.length;
    el('kr-order-records').replaceChildren(...rows.map(row => {
      const card = h('div', { class: 'kr-order-record' },
        h('strong', {}, `${row.name} · ${sideText(row.side)} ${row.qty}주 · 지정가 ${won(row.limit_price)}`),
        h('p', {}, `${new Date(row.at).toLocaleString('ko-KR')} · ${row.message}${row.order_no ? ' · 주문번호 ' + row.order_no : ''}`));
      const input = h('input', { class: 'input', placeholder: '한투 확인 완료', 'aria-label': '한투 앱 확인 문구' });
      const button = h('button', { class: 'btn small', type: 'button' }, '앱 확인 기록');
      button.disabled = true;
      input.oninput = () => { button.disabled = input.value !== '한투 확인 완료' || busy; };
      button.onclick = async () => {
        button.disabled = true;
        try {
          await api('POST', `/api/${kind}/orders/acknowledge`, { id: row.id, confirm: input.value });
          await loadRecordsFor(kind);
        } catch (error) {
          if (account?.kind === kind) el('kr-exec-summary').textContent = error.message;
          button.disabled = false;
        }
      };
      card.append(h('p', {}, '한투 앱에서 주문·체결·미체결을 확인한 후 확인 기록을 남겨 주세요.'), input, button);
      el('kr-order-history').open = true;
      return card;
    }));
  }

  async function loadRecordsFor(kind) {
    if (account?.kind === kind) await records();
  }

  async function records() {
    const requested = account;
    if (!requested) return;
    const request = ++recordsRequest;
    try {
      const result = await api('GET', `/api/${requested.kind}/orders`);
      if (account !== requested || recordsRequest !== request) return;
      blocked = result.deferred.some(job => job.state === 'waiting') ||
        result.records.some(row => ['unknown', 'submitting'].includes(row.state));
      const wasPending = demoPending;
      if (requested.env === 'demo') {
        demoPending = blocked || (result.execution?.records || []).some(row => row.state === 'accepted' && !row.filled);
        blocked = blocked || demoPending;
      }
      syncAction();
      const execution = JSON.stringify(result.execution);
      const history = JSON.stringify(result.records);
      if (execution !== lastExecution) {
        renderExecution(result.execution, requested.kind);
        lastExecution = execution;
        if (requested.env === 'demo') refreshOpenOrders();
      }
      if (history !== lastHistory) {
        renderHistory(result.records, requested.kind);
        lastHistory = history;
      }
      if (wasPending && !demoPending) {
        document.dispatchEvent(new CustomEvent('kr-order-updated', { detail: { demoFilled: requested.kind } }));
      }
    } catch (error) {
      if (account === requested && recordsRequest === request && !el('kr-order-panel').hidden) {
        el('kr-exec-summary').textContent = `주문 기록 조회 지연 · ${error.message}`;
        lastExecution = '';
      }
    }
  }

  async function refreshOpenOrders() {
    const requested = account;
    if (!requested || requested.kind !== current()) return;
    const request = ++openRequest;
    const list = el('kr-open-orders-list');
    const button = el('kr-open-orders-refresh');
    button.disabled = true;
    list.setAttribute('aria-busy', 'true');
    if (!list.firstChild) list.textContent = '미체결 주문을 확인하는 중…';
    try {
      const { orders, management_enabled } = await api('GET', `/api/${requested.kind}/orders/open`);
      if (account === requested && openRequest === request) {
        if (!Array.isArray(orders)) throw new Error('미체결 주문 응답이 올바르지 않습니다.');
        const management = management_enabled ? {kind: requested.kind, account: requested.account, refresh: refreshOpenOrders} : null;
        list.replaceChildren(orders.length ? ordersTable(orders, won, management) : h('div', { class: 'empty' }, '미체결 주문이 없습니다.'));
      }
    } catch (error) {
      if (account === requested && openRequest === request) list.textContent = `조회하지 못했습니다: ${error.message}`;
    } finally {
      if (account === requested && openRequest === request) {
        list.removeAttribute('aria-busy');
        button.disabled = false;
      }
    }
  }

  window.krOrderUI = { connect, invalidate, ready, refreshOpenOrders };
  el('kr-order-prepare').onclick = prepare;
  el('kr-open-orders-refresh').onclick = refreshOpenOrders;
  el('kr-order-cancel').onclick = () => el('kr-order-dialog').close();
  el('kr-order-confirm').oninput = () => {
    el('kr-order-submit').disabled = busy || !account || el('kr-order-confirm').value !== confirmation(account.kind);
  };
  el('kr-order-submit').onclick = submit;
  window.addEventListener('hashchange', () => { if (account?.kind !== current()) route(); });
  setInterval(() => { if (!document.hidden && !busy && account?.env !== 'demo') records(); }, 10000);
  setInterval(() => { if (!document.hidden && !busy && demoPending) records(); }, 1500);
})();
