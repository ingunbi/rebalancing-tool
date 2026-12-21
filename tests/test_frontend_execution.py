"""Run the real browser script against a small DOM and fake HTTP responses.

These transitions are easy to miss in backend tests: a completed execution must
release editing without making the already-used plan executable again.
"""

from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]

SPEC = r"""
const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const vm = require('node:vm');

class Element {
  constructor(tag = 'div') {
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.dataset = {};
    this.style = {};
    this.attributes = {};
    this.value = '';
    this.selectionStart = 0;
    this.hidden = false;
    this.disabled = false;
    this.checked = false;
    this.open = false;
    this.textContent = '';
    this.events = {};
    this.classList = { toggle() {}, add() {}, remove() {} };
  }
  setAttribute(name, value) {
    this.attributes[name] = String(value);
    if (name === 'value') this.value = String(value);
    if (name.startsWith('data-')) this.dataset[name.slice(5)] = String(value);
  }
  removeAttribute(name) { delete this.attributes[name]; }
  append(...nodes) {
    for (const node of nodes) if (node instanceof Element) node.parentElement = this;
    this.children.push(...nodes);
  }
  replaceChildren(...nodes) {
    this.children = [];
    this.append(...nodes);
  }
  remove() {
    const parent = this.parentElement;
    parent.children = parent.children.filter(child => child !== this);
    this.parentElement = null;
  }
  addEventListener(name, listener) { this.events[name] = listener; }
  querySelectorAll(selector) {
    const result = [];
    const walk = node => {
      for (const child of node.children) {
        if (!(child instanceof Element)) continue;
        if (selector.startsWith('input') && child.tagName === 'INPUT'
            && (!selector.includes('[data-symbol]') || 'symbol' in child.dataset)) result.push(child);
        walk(child);
      }
    };
    walk(this);
    return result;
  }
  querySelector(selector) {
    if (!this.parts) this.parts = new Map();
    if (!this.parts.has(selector)) this.parts.set(selector, new Element());
    return this.parts.get(selector);
  }
  get tBodies() { return [this.querySelector('tbody')]; }
  get firstChild() { return this.children[0]; }
  scrollIntoView() {}
  focus() {}
  setSelectionRange(start) { this.selectionStart = start; }
  showModal() { this.open = true; }
  close() { this.open = false; }
}

function content(node) {
  return node instanceof Element ? node.textContent + node.children.map(content).join('') : String(node);
}

function plan(id = 'old-plan') {
  return {
    plan_id: id, env: 'demo', account: 'fake', ttl_seconds: 300,
    allow_sell: true, has_trades: true, total_value: 1500, account_cash: 500,
    cash: 100, reserved_cash: 400, est_cash_after: 50, account_est_cash_after: 450,
    sell_amount: 0, sell_count: 0, buy_amount: 50, buy_count: 1,
    cash_weight: .1, cash_target_weight: 0, est_cash_after_weight: .05,
    preferences: {weights: {AAA:'100'}, cash_usage: {mode:'amount', value:'100'}},
    rows: [{symbol:'AAA', label:'Example', price:100, qty:10, target_qty:11,
      current_weight:.9, target_weight:1, post_weight:.95, trade_qty:1,
      limit_price:100, trade_amount:100, side:'buy'}],
    settings: {fee_rate:.0025, limit_offset_pct:.5, unmanaged:'ignore', cash_source:'usd'},
    blocking_orders:[], warnings:[], ignored:[], market_note:null,
  };
}

async function app(krFixtures = null, {loginEnabled = false} = {}) {
  const elements = new Map();
  const html = fs.readFileSync('src/kis_rebalancer/static/index.html', 'utf8');
  const realIds = new Set([...html.matchAll(/\bid="([^"]+)"/g)].map(match => match[1]));
  const element = id => {
    if (!elements.has(id)) elements.set(id, new Element());
    return elements.get(id);
  };
  const calls = [];
  const responses = [];
  const hashListeners = [];
  const fetch = async (path, options) => {
    calls.push({path, method:options.method, body:options.body});
    const readOnlyFixture = options.method === 'GET' && krFixtures && Object.hasOwn(krFixtures, path);
    if (/\/api\/execute(?:\/|$)/.test(path) && !readOnlyFixture) throw new Error('Unexpected trading request');
    let status = 200, body;
    if (krFixtures && Object.hasOwn(krFixtures, path)) {
      const fixture = krFixtures[path];
      if (typeof fixture === 'function') ({status = 200, body} = await fixture(options));
      else body = fixture;
    } else if (path === '/api/accounts/domestic') {
      body = {kind:'domestic', source:'kis', env:'demo', configured:true, account:'demo-domestic',
        totals:{total_value:'100000', holdings_value:'90000', deposit:'10000', pnl:'0', pnl_pct:'0'},
        holdings:[{symbol:'069500', name:'Example ETF', qty:'1', avg_price:'90000', price:'90000', value:'90000', pnl:'0', pnl_pct:'0'}], notes:[]};
    } else if (/^\/api\/accounts\/(pension|irp|isa)$/.test(path)) {
      body = {kind:path.split('/').pop(), source:'kis', broker:'한국투자증권', env:null,
        configured:false, status:'unconfigured', account:null, totals:null, holdings:[], notes:[],
        setup_message:'계좌 이전을 마친 뒤 연결해 주세요.'};
    } else if (path === '/api/orders') {
      body = {orders:[]};
    } else if (path === '/api/plan') {
      assert.ok(responses.length, 'Plan response must be provided explicitly');
      ({status = 200, body} = responses.shift());
    } else {
      throw new Error(`Unexpected request ${options.method} ${path}`);
    }
    return {ok:status >= 200 && status < 300, status, json:async () => body};
  };
  const context = vm.createContext({
    document: { addEventListener() {}, hidden:false,
      body:new Element('body'),
      getElementById:id => realIds.has(id) ? element(id) : null,
      createElement:tag => new Element(tag),
      querySelector:selector => selector === 'meta[name="login-enabled"]' ? {content:String(loginEnabled)}
        : selector.startsWith('meta') ? {content:'fake-token'} : element(selector),
      querySelectorAll:() => [],
    },
    Node:Element, Option:class extends Element { constructor(text,value) { super('option'); this.textContent=text; this.value=value; } },
    location:{hash:'#domestic'}, window:{addEventListener(type, callback) {
      if (type === 'hashchange') hashListeners.push(callback);
    }},
    fetch, setInterval:() => 0, setTimeout:(fn, ms) => { const timer = setTimeout(fn, ms); timer.unref(); return timer; }, clearTimeout, AbortController, structuredClone, console,
  });
  const source = fs.readFileSync('src/kis_rebalancer/static/app.js', 'utf8');
  vm.runInContext(source + '\n;globalThis.subject = {state, refreshUsFills, finished, loadPlan, loadOrders, restoreExecution, renderAutoBuyProgress, updateEditor, updateActionBar, setEditorPreferences, confirmReady, openConfirm, loadAccount, setViewFromHash};', context);
  // Settle the initial read-only account page before testing the US editor.
  await new Promise(resolve => setImmediate(resolve));
  const subject = context.subject;
  if (krFixtures) vm.runInContext(fs.readFileSync('src/kis_rebalancer/static/kr-orders.js', 'utf8'), context);
  subject.state.view = 'us';
  subject.state.plan = plan();
  subject.state.planAt = Date.now();
  subject.setEditorPreferences(subject.state.plan.preferences);
  element('confirm-input').value = 'yes';
  return {subject, element, calls, responses, location:context.location, krOrderUI:context.window.krOrderUI,
    changeHash(hash) {
      context.location.hash = hash;
      hashListeners.forEach(callback => callback());
    },
    loadWonPlanner: async (targets, {kind = 'isa', saved = null, legacyPrice = null, readOnly = false, scoped = false} = {}) => {
      context.window.ISA_TARGETS = {targets};
      context.window.sharedSettings = {ready: Promise.resolve(), get: () => saved};
      context.localStorage = {getItem: key => key === 'kr-order-price-mode' ? legacyPrice : null};
      if (scoped) context.window.accountProfiles = {activeId: 'fixture-profile'};
      vm.runInContext(fs.readFileSync('src/kis_rebalancer/static/irp.js', 'utf8'), context);
      await context.window.renderIrpPlanner({
        kind, env: 'demo', configured: true, account: `demo-${kind}`, holdings: [],
        totals: {cash_d2: '0'}, read_only: readOnly,
      });
    },
    loadPerformance:()=>vm.runInContext(fs.readFileSync('src/kis_rebalancer/static/account-performance.js','utf8'), context)};
}

function completed(subject, element) {
  subject.state.busy = true;
  subject.state.execId = 'completed-execution';
  subject.state.results = [{ok:true, symbol:'AAA', side:'buy', qty:1, limit_price:100, order_no:'FAKE'}];
  element('exec').hidden = false;
  subject.finished('fake-log.json');
}

test('completed sales and partial buy receipts are shown with the remaining cash shortfall', async () => {
  const {subject, element} = await app();
  subject.renderAutoBuyProgress({auto_sell_filled:true, plan:{sell_count:5},
    auto_cash:{required:'546.563', available:'100', shortfall:'446.563'},
    auto_remaining:[{symbol:'AAA', qty:4}],
    results:[{symbol:'AAA', side:'buy', qty:2, ok:true, order_no:'FAKE'}]});
  assert.equal(element('.stepper [data-step="wait"]').dataset.state, 'done');
  assert.equal(element('.stepper [data-step="buy"]').dataset.state, 'warn');
  const detail = element('.stepper [data-step="buy"]').querySelector('.step-detail').textContent;
  assert.match(detail, /매수 2주 접수 · 남은 수량 AAA 4주/);
  assert.match(detail, /부족 \$446\.56/);
});

test('US confirmation and completed result show quantities skipped for the budget', async () => {
  const {subject,element} = await app();
  const p = subject.state.plan;
  p.excluded_buys = [{symbol:'AAA', qty:2}];
  subject.openConfirm();
  assert.match(element('confirm-excluded-buys').textContent, /예상 매수 제외 AAA 2주/);
  assert.equal(element('confirm-excluded-buys').hidden, false);
  subject.restoreExecution({plan:p, env:p.env, account:p.account, exec_id:'done', state:'done',
      excluded_buys:[{symbol:'AAA',qty:3}], auto_one_batch:true, auto_sell_filled:true, log_path:'fake-log.json',
      results:[{symbol:'AAA', side:'buy', qty:1, ok:true, order_no:'FAKE', limit_price:100}]});
  assert.match(content(element('exec-done')), /매수 제외 AAA 3주/);
});

test('domestic confirmation and completed order show the quantities excluded from buying', async () => {
  const excluded = [{symbol:'069500', name:'Example ETF', qty:4}];
  const row = {symbol:'069500', name:'Example ETF', side:'buy', qty:2, limit_price:'10000'};
  const account = {kind:'domestic', env:'real', account:'masked', configured:true};
  const {krOrderUI, element, calls} = await app({
    '/api/domestic/orders': {records:[], deferred:[], execution:{...account, records:[], excluded_buys:excluded,
      deferred:{state:'partial', message:'매수 종료', sales:[]}, message:'일부 매수 종료'}},
    '/api/domestic/orders/open': {orders:[]},
    '/api/domestic/orders/prepare': {...account, rows:[row], buy_budget:'25000', buy_budget_live:true,
      excluded_buys:excluded},
  });
  krOrderUI.connect(account);
  await new Promise(resolve => setImmediate(resolve));
  assert.match(element('kr-exec-summary').textContent, /매수 제외 Example ETF 4주/);
  krOrderUI.ready(account, {}, {rows:[{trade_qty:2}], buys:20000, sells:0});
  element('kr-order-price-mode').value = 'best';
  await element('kr-order-prepare').onclick();
  assert.equal(JSON.parse(calls.filter(call => call.path.endsWith('/orders/prepare')).at(-1).body).price_mode, 'best');
  assert.equal(element('kr-order-dialog').open, true);
  assert.match(element('kr-confirm-cash').textContent, /25,000원.*한투 주문가능금액/);
  assert.match(element('kr-order-review-excluded').textContent, /매수 제외 Example ETF 4주/);
});

test('domestic buy-only order confirmation rejects a sell in the prepared plan', async () => {
  const account = {kind:'domestic', env:'demo', account:'masked', configured:true};
  const sell = {symbol:'069500', name:'Example ETF', side:'sell', qty:2, limit_price:'10000'};
  const {krOrderUI, element, calls} = await app({
    '/api/domestic/orders': {records:[], deferred:[]},
    '/api/domestic/orders/open': {orders:[]},
    '/api/domestic/orders/prepare': {...account, no_sell:true, rows:[sell]},
  });
  krOrderUI.connect(account);
  await new Promise(resolve => setImmediate(resolve));
  krOrderUI.ready(account, {no_sell:true}, {rows:[{trade_qty:2}], buys:20000, sells:0});
  await element('kr-order-prepare').onclick();

  const prepared = calls.find(call => call.path.endsWith('/orders/prepare'));
  assert.equal(JSON.parse(prepared.body).no_sell, true);
  assert.equal(element('kr-order-dialog').open, false);
  assert.match(element('kr-order-message').textContent, /매수 전용 주문안이 올바르지 않습니다/);
  assert.ok(calls.every(call => !call.path.endsWith('/orders/execute')));
});

test('US execution tracks buy fills until every buy is filled', async () => {
  const {subject, element, calls} = await app({
    '/api/execute/us-run/fills': {status:'ok', fills:{B1:3, B2:0}},
  });
  const p = subject.state.plan;
  subject.restoreExecution({plan:p, env:p.env, account:p.account, exec_id:'us-run', state:'done', log_path:'fake.json',
    results:[{symbol:'AAA', side:'sell', qty:2, ok:true, order_no:'S1', limit_price:100},
             {symbol:'BBB', side:'buy', qty:3, ok:true, order_no:'B1', limit_price:100},
             {symbol:'CCC', side:'buy', qty:5, ok:true, order_no:'B2', limit_price:100}]});
  await subject.refreshUsFills();
  assert.equal(calls.filter(call => call.path === '/api/execute/us-run/fills').length, 1);
  const step = element('.stepper [data-step="buy-fill"]');
  assert.equal(step.dataset.state, 'active');
  assert.match(step.querySelector('.step-detail').textContent, /2건 중 1건 전량 체결/);
  const text = node => node instanceof Element ? node.textContent + node.children.map(text).join('') : String(node ?? '');
  const rows = element('exec-results').tBodies[0].children.map(text);
  assert.match(rows[1], /체결/);
  assert.match(rows[2], /접수 · 미체결/);
  assert.doesNotMatch(rows[0], /미체결/);
});

test('execution panel shows buy fills after the sale step', async () => {
  const account = {kind:'domestic', env:'real', account:'masked', configured:true};
  const rec = (side, symbol, qty, filled) => ({side, symbol, name:symbol, qty, limit_price:'1000', state:'accepted', order_no:'1', filled_qty:filled});
  const records = [rec('sell','305080',3,3), rec('buy','379800',12,12), rec('buy','069500',8,5)];
  const {krOrderUI, element} = await app({
    '/api/domestic/orders': {records:[], deferred:[], execution:{...account, records, fills_status:'ok', unsubmitted:[],
      excluded_buys:[{symbol:'069500', name:'069500', qty:1}],
      deferred:{state:'partial', message:'매수 2건 접수 · 주문가능금액에 맞춰 매수 종료', sales:[{symbol:'305080'}], sales_filled:true},
      message:'접수 3건'}},
    '/api/domestic/orders/open': {orders:[]},
  });
  krOrderUI.connect(account);
  await new Promise(resolve => setImmediate(resolve));
  const step = name => element('kr-order-panel').querySelector(`[data-step="${name}"]`);
  assert.equal(step('buy').dataset.state, 'done');
  assert.equal(step('buy-fill').dataset.state, 'active');
  assert.match(step('buy-fill').querySelector('.step-detail').textContent, /2건 중 1건 전량 체결/);
  const text = node => node instanceof Element ? node.textContent + node.children.map(text).join('') : String(node ?? '');
  const rows = element('kr-exec-results').tBodies[0].children.map(text);
  assert.match(rows[1], /체결/);
  assert.match(rows[2], /일부 체결 5\/8주/);
});

test('a late US open-order response cannot replace the newer order list', async () => {
  const pending = [];
  const {subject, element} = await app({
    '/api/orders': () => new Promise(resolve => pending.push(resolve)),
  });
  const row = {order_no:'PENDING-US', symbol:'AAA', side:'buy', qty:3, filled_qty:0, remaining_qty:3, price:100};
  const orders = element('orders');

  for (const staleResponse of [{body:{orders:[]}}, {status:503, body:{error:'Old lookup failed'}}]) {
    const old = subject.loadOrders();
    const current = subject.loadOrders();
    assert.equal(pending.length, 2);
    const [finishOld, finishCurrent] = pending.splice(0);
    finishCurrent({body:{orders:[row]}});
    await current;
    assert.match(content(orders), /PENDING-US/);

    finishOld(staleResponse);
    await old;
    assert.match(content(orders), /PENDING-US/);
    assert.doesNotMatch(content(orders), /미체결 주문이 없습니다|Old lookup failed/);
    assert.equal(element('orders-refresh').disabled, false);
  }
});

test('the US open-orders shortcut refreshes an already-started account', async () => {
  const row = {order_no:'PENDING-US', symbol:'AAA', side:'buy', qty:3, filled_qty:0, remaining_qty:3, price:100};
  const {subject, element, calls, changeHash} = await app({'/api/orders': {orders:[row]}});
  subject.state.status = {env:'demo', account:'fake'};
  subject.state.usStarted = true;
  changeHash('#open-orders');
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(calls.filter(call => call.method === 'GET' && call.path === '/api/orders').length, 1);
  assert.match(content(element('orders')), /PENDING-US/);
});

test('a domestic account reload refreshes open orders and the skip link preserves the list', async () => {
  const account = {kind:'domestic', env:'real', account:'masked', configured:true,
    totals:{cash_d2:'10000'}, holdings:[], notes:[]};
  const openPath = '/api/domestic/orders/open';
  const row = {order_no:'PENDING-KR', symbol:'069500', side:'buy', qty:3, filled_qty:0, remaining_qty:3, price:10000};
  let currentOrders = [];
  const {subject, element, calls, changeHash, krOrderUI} = await app({
    '/api/accounts/domestic': account,
    '/api/domestic/orders': {records:[], deferred:[], execution:null},
    [openPath]: () => ({body:{orders:currentOrders}}),
  });
  subject.state.view = 'domestic';
  krOrderUI.connect(account);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(calls.filter(call => call.path === openPath).length, 1);

  currentOrders = [row];
  krOrderUI.connect({...account});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(calls.filter(call => call.path === openPath).length, 2);
  const list = element('kr-open-orders-list');
  assert.match(content(list), /PENDING-KR/);

  changeHash('#main-content');
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(element('kr-open-orders').hidden, false);
  assert.equal(element('kr-open-orders-link').hidden, false);
  assert.match(content(list), /PENDING-KR/);
});

test('pension open-order dialog confirms and submits only the displayed remainder', async () => {
  const base = '/api/pension/orders';
  const row = {order_no:'00123', symbol:'379800', side:'buy', qty:'50', filled_qty:'13',
    remaining_qty:'37', price:'10000', date:'2026-12-08'};
  const {krOrderUI, element, location, calls} = await app({
    [base]: {records:[], deferred:[]},
    [base + '/open']: {orders:[row], management_enabled:true},
    [base + '/change/quote']: {bid:{price:'9995', qty:'40'}, ask:{price:'10010', qty:'500'},
      price:'10010', qty_at_price:'500', side:'buy', market_order:true},
    [base + '/change/prepare']: {ticket_id:'fake-ticket'},
    [base + '/change/execute']: {state:'accepted', message:'37주 가격 정정 접수'},
  });
  location.hash = '#pension';
  krOrderUI.connect({kind:'pension', env:'real', account:'masked', configured:true});
  await new Promise(resolve => setImmediate(resolve));
  const buttons = node => node instanceof Element
    ? (node.tagName === 'BUTTON' ? [node] : node.children.flatMap(buttons)) : [];
  const [amend, cancel] = buttons(element('kr-open-orders-list'));
  assert.match(amend.attributes['aria-label'], /가격 정정/);
  assert.match(cancel.attributes['aria-label'], /잔량 취소/);
  amend.events.click();
  assert.equal(element('order-change-dialog').open, true);
  assert.match(element('order-change-details').textContent, /미체결 37주/);
  assert.equal(element('order-change-submit').disabled, true);
  await new Promise(resolve => setImmediate(resolve));
  // Opening only reads the order book; nothing is prepared or sent.
  assert.deepEqual(calls.filter(call => call.path.includes('/change/')).map(call => call.path), [base + '/change/quote']);
  assert.match(element('order-change-book').textContent, /매수 1호가 9,995원 \(40주\).*매도 1호가 10,010원 \(500주\)/);
  assert.equal(element('order-change-best').disabled, false);
  element('order-change-best').onclick();
  assert.equal(element('order-change-price').value, '10010');
  assert.match(element('order-change-estimate').textContent, /바로 체결/);
  element('order-change-price').value = '10005';
  element('order-change-price').oninput();
  await element('order-change-submit').onclick();
  const [, prepared, submitted] = calls.filter(call => call.path.includes('/change/'));
  assert.equal(JSON.parse(prepared.body).action, 'amend');
  assert.equal(JSON.parse(prepared.body).remaining_qty, '37');
  assert.equal(JSON.parse(prepared.body).price, '10005');
  assert.deepEqual(JSON.parse(submitted.body), {ticket_id:'fake-ticket', confirm:true});
  assert.match(element('order-change-status').textContent, /37주 가격 정정 접수/);

  // Market amend: no price is sent and the price field is locked.
  amend.events.click();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(element('order-change-market').hidden, false);
  element('order-change-market').onclick();
  assert.equal(element('order-change-price').disabled, true);
  assert.equal(element('order-change-market').attributes['aria-pressed'], 'true');
  assert.match(element('order-change-submit').textContent, /시장가 정정 접수/);
  await element('order-change-submit').onclick();
  const market = calls.filter(call => call.path === base + '/change/prepare').at(-1);
  assert.equal(JSON.parse(market.body).action, 'market');
  assert.equal('price' in JSON.parse(market.body), false);
});

test('pension registration submits the credentials and reloads the connected balance', async () => {
  const accountPath = '/api/accounts/pension';
  const connectPath = `${accountPath}/connect`;
  const fixtures = {
    [accountPath]: {kind:'pension', configured:false, can_connect:true, env:null, holdings:[]},
    [connectPath]: {account:'55****44-22'},
  };
  const {subject, element, location, calls} = await app(fixtures);
  location.hash = '#pension';
  await subject.setViewFromHash();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(element('pension-connect').hidden, false);
  element('pension-connect-account').value = '55554444-22';
  element('pension-connect-key').value = 'fake-key';
  element('pension-connect-secret').value = 'fake-secret';
  fixtures[accountPath] = {kind:'pension', configured:true, env:'real', account:'55****44-22', holdings:[], totals:{}};
  await element('pension-connect').events.submit({preventDefault(){}});
  assert.deepEqual(JSON.parse(calls.find(call => call.path === connectPath).body),
    {account:'55554444-22', app_key:'fake-key', app_secret:'fake-secret'});
  assert.equal(element('pension-connect-secret').value, '');
  assert.equal(element('pension-connect').hidden, true);
  assert.equal(element('account').textContent, '55****44-22');
});

test('trade history renders one verified row for a partly filled site order', async () => {
  const fill = {symbol:'005930', name:'삼성전자', order_no:'0012', side:'buy', date:'2026-12-07',
    time:'132000', time_basis:'한국 주문시각', order_qty:'4', filled_qty:'2', remaining_qty:'2',
    fill_price:'75000', fill_amount:'150000', currency:'KRW', channel:'사이트 주문', result:'partial_open'};
  const {element, loadPerformance} = await app({
    '/api/history': {accounts:[]},
    '/api/fills/domestic': {status:'ok', open_status:'ok', as_of:'2026-12-07T04:20:00Z',
      start:'2026-12-07', end:'2026-12-07', entries:[fill], orders:[fill]},
  });
  loadPerformance();
  await new Promise(resolve => setImmediate(resolve));
  const [group] = element('fills-groups').children;
  const [,body] = group.children[1].firstChild.children;
  assert.equal(body.children.length, 1);
  const cells = body.firstChild.children.map(cell=>cell.textContent);
  assert.ok(cells.includes('일부 체결 · 잔량 미체결'));
  assert.ok(cells.includes('주문 4주 · 체결 2주 · 미체결 2주'));
  assert.ok(cells.includes('사이트 주문'));
});

test('finished execution unlocks comparison but cannot confirm the used plan', async () => {
  const {subject, element, calls} = await app();
  completed(subject, element);
  assert.equal(subject.state.busy, false);
  assert.equal(subject.state.execId, null);
  assert.equal(element('editor-fields').disabled, false);
  assert.equal(element('compare-preferences').disabled, false);
  assert.equal(element('save-preferences').disabled, false);
  assert.equal(element('editor-execution-link').hidden, true);
  assert.equal(element('exec').hidden, false, 'Finished results remain visible');
  assert.equal(element('execute').disabled, true);
  assert.equal(subject.confirmReady(), false);
  subject.openConfirm();
  assert.equal(element('confirm').open, false, 'Old plan cannot reopen confirmation');
  assert.ok(calls.every(call => !call.path.startsWith('/api/execute')));
});

test('comparison after completion obtains a fresh plan and preserves the cash draft', async () => {
  const {subject, element, responses, calls} = await app();
  completed(subject, element);
  responses.push({body:plan('new-plan')});
  await subject.loadPlan();
  assert.equal(subject.state.plan.plan_id, 'new-plan');
  assert.equal(subject.state.loading, false);
  assert.equal(subject.state.dirty, false);
  assert.equal(subject.state.execId, null);
  assert.equal(element('exec').hidden, true);
  assert.equal(element('editor-fields').disabled, false);
  assert.equal(element('compare-preferences').disabled, false);
  assert.equal(element('execute').disabled, false);
  const request = calls.find(call => call.path === '/api/plan');
  assert.equal(request.method, 'POST');
  assert.deepEqual(JSON.parse(request.body).cash_usage, {mode:'amount', value:'100'});
  assert.equal(Object.hasOwn(JSON.parse(request.body), 'symbols'), false);
  assert.equal(calls.filter(call => call.path.startsWith('/api/execute')).length, 0);
});

test('US comparison sends the current-price default and preserves saved overrides', async t => {
  for (const [saved, expected] of [[undefined, 'current'], ['best', 'best'], ['offset', 'offset']]) {
    await t.test(saved ?? 'no saved price', async () => {
      const {subject, element, responses, calls} = await app();
      const preferences = {...plan().preferences, ...(saved ? {price_mode: saved} : {})};
      subject.setEditorPreferences(preferences);
      assert.equal(element('us-order-price-mode').value, expected);

      responses.push({body: {...plan(), price_mode: expected, preferences: {...preferences, price_mode: expected}}});
      await subject.loadPlan();
      const compare = calls.findLast(call => call.method === 'POST' && call.path === '/api/plan');
      assert.equal(JSON.parse(compare.body).price_mode, expected);
      assert.equal(element('us-order-price-mode').value, expected);
    });
  }
});

test('won accounts preserve saved and legacy order prices without sharing them across accounts', async t => {
  const cases = [
    ['current price is the default', {}, 'current'],
    ['saved current wins', {saved: {price_mode: 'current'}, legacyPrice: 'best'}, 'current'],
    ['saved best wins', {saved: {price_mode: 'best'}, legacyPrice: 'current'}, 'best'],
    ['legacy current is kept', {legacyPrice: 'current'}, 'current'],
    ['legacy best is kept', {legacyPrice: 'best'}, 'best'],
    ['scoped account ignores legacy best', {scoped: true, legacyPrice: 'best'}, 'current'],
    ['IRP default ignores legacy best', {kind: 'irp', legacyPrice: 'best'}, 'current'],
    ['read-only default ignores legacy best', {readOnly: true, legacyPrice: 'best'}, 'current'],
    ['IRP keeps an explicit comparison price', {kind: 'irp', saved: {price_mode: 'best'}}, 'best'],
  ];
  for (const [label, options, expected] of cases) {
    await t.test(label, async () => {
      const {element, loadWonPlanner} = await app();
      await loadWonPlanner([], options);
      assert.equal(element('kr-order-price-mode').value, expected);
    });
  }
});

test('won accounts restore saved comparison options including an explicit unmanaged choice', async t => {
  const cases = [
    ['existing account', {unmanaged: 'sell'}, false, 'sell'],
    ['scoped account explicitly includes every holding', {unmanaged: null}, true, ''],
    ['scoped account without a saved choice', {}, true, 'ignore'],
  ];
  for (const [label, options, scoped, expected] of cases) {
    await t.test(label, async () => {
      const {element, loadWonPlanner} = await app();
      const saved = {band_pp: '4.25', min_trade: '12345', ...options};
      await loadWonPlanner([], {saved, scoped});
      assert.equal(element('irp-band').value, '4.25');
      assert.equal(element('irp-min-trade').value, '12,345');
      assert.equal(element('irp-unmanaged').value, expected);
    });
  }
});

test('edited US tickers keep the cash draft and require comparison before saving', async () => {
  const edited = {symbols: ['AAA', 'QQQ'], weights: {AAA: '50', QQQ: '30'},
    cash_usage: {mode: 'amount', value: '75.25'}, buy_limit: null, price_mode: 'current'};
  const {subject, element, responses, calls} = await app({'/api/preferences': edited});
  const original = {...plan().preferences, weights: {AAA: '50', BBB: '40'}};
  subject.state.savedPreferences = original;
  subject.setEditorPreferences(original);
  element('cash-value').value = '75.25';

  const entry = element('us-target-symbol');
  const draftRow = element('us-target-entry');
  const editors = element('us-target-editors');
  assert.equal(draftRow.hidden, true);
  element('us-target-add').events.click();
  assert.equal(draftRow.hidden, false);
  entry.value = '  qqq  ';
  let prevented = false;
  entry.events.keydown({key: 'Enter', preventDefault() { prevented = true; }});
  assert.equal(prevented, true);
  const cards = element('weight-inputs');
  const inputs = () => cards.querySelectorAll('input[data-symbol]');
  assert.deepEqual(inputs().map(input => input.dataset.symbol), ['AAA', 'BBB', 'QQQ']);
  assert.equal(editors.children.length, 3);
  assert.equal(draftRow.hidden, true);
  assert.equal(inputs()[2].value, '0');
  assert.equal(element('cash-value').value, '75.25');
  assert.equal(subject.state.planAt, 0);
  assert.equal(element('execute').disabled, true);

  element('us-target-add').events.click();
  entry.value = 'qqq';
  element('us-target-confirm').events.click();
  assert.match(element('us-target-status').textContent, /이미 목표 종목/);
  assert.equal(inputs().length, 3);
  assert.equal(draftRow.hidden, false);
  const remove = editors.children[1].children[2];
  assert.equal(remove.attributes['aria-label'], 'BBB 목표 종목 삭제');
  remove.events.click();
  assert.equal(editors.children.length, 2);
  inputs()[1].value = '30';
  cards.events.input();
  assert.equal(element('save-preferences').disabled, true);
  assert.match(element('editor-message').textContent, /먼저 비교/);
  await element('save-preferences').events.click();
  assert.equal(calls.some(call => call.path === '/api/preferences'), false);

  responses.push({status: 502, body: {error: 'Price lookup failed'}});
  await subject.loadPlan();
  assert.equal(inputs()[1].value, '30');
  assert.equal(element('save-preferences').disabled, true);

  const compared = {...plan('compared'), preferences: edited};
  responses.push({body: compared}, {body: compared});
  await subject.loadPlan();
  assert.equal(element('save-preferences').disabled, false);
  assert.deepEqual(JSON.parse(calls.findLast(call => call.path === '/api/plan').body), {...edited, no_sell: false});
  await element('save-preferences').events.click();
  assert.deepEqual(JSON.parse(calls.find(call => call.path === '/api/preferences').body), edited);
  assert.deepEqual(Array.from(subject.state.savedPreferences.symbols), edited.symbols);

  editors.children[1].children[2].events.click();
  element('reset-preferences').events.click();
  assert.deepEqual(inputs().map(input => input.dataset.symbol), ['AAA', 'QQQ']);
  assert.equal(editors.children[1].children[2].attributes['aria-label'], 'QQQ 목표 종목 삭제');
  assert.equal(inputs()[1].value, '30');
  assert.equal(element('cash-value').value, '75.25');
  assert.ok(calls.every(call => !call.path.startsWith('/api/execute')));
});

test('restoring the US defaults leaves cash, order rules, and saved tickers intact until comparison', async () => {
  const {subject, element, responses, calls} = await app();
  const defaults = {...plan().preferences, weights: {AAA: '70', BBB: '20'}};
  const saved = {...plan().preferences, symbols: ['QQQ'], weights: {QQQ: '95'}, price_mode: 'offset'};
  subject.state.defaultPreferences = defaults;
  subject.state.savedPreferences = saved;
  subject.state.plan.preferences = saved;
  subject.setEditorPreferences(saved);
  element('cash-value').value = '125.25';
  element('buy-limit').value = '1,234.50';
  element('no-sell').checked = true;

  element('us-target-defaults').events.click();
  const weights = element('weight-inputs').querySelectorAll('input[data-symbol]');
  assert.deepEqual(weights.map(input => [input.dataset.symbol, input.value]), [['AAA', '70'], ['BBB', '20']]);
  assert.equal(element('us-target-editors').children.length, 2);
  assert.equal(element('cash-mode').value, 'amount');
  assert.equal(element('cash-value').value, '125.25');
  assert.equal(element('buy-limit').value, '1,234.50');
  assert.equal(element('no-sell').checked, true);
  assert.equal(element('save-preferences').disabled, true);
  assert.equal(element('execute').disabled, true);
  assert.equal(subject.state.savedPreferences, saved);
  assert.ok(calls.every(call => call.method === 'GET'));

  const preferences = {symbols: ['AAA', 'BBB'], weights: defaults.weights,
    cash_usage: {mode: 'amount', value: '125.25'}, buy_limit: '1234.50', price_mode: 'offset'};
  responses.push({body: {...plan('defaults'), preferences, allow_sell: false}});
  await subject.loadPlan();
  assert.deepEqual(JSON.parse(calls.findLast(call => call.path === '/api/plan').body),
    {...preferences, no_sell: true});
  assert.equal(element('save-preferences').disabled, false);
  assert.equal(subject.state.savedPreferences, saved);
  assert.equal(calls.some(call => call.path === '/api/preferences'), false);
});

test('the US editor locks ticker edits when an execution needs review', async () => {
  const {subject, element} = await app();
  subject.state.defaultPreferences = subject.state.plan.preferences;
  subject.state.execId = 'active-execution';
  subject.updateEditor();
  const cards = element('weight-inputs');
  assert.equal(element('editor-fields').disabled, true);
  assert.equal(element('us-target-add').disabled, true);
  assert.equal(element('us-target-defaults').disabled, true);
  element('us-target-symbol').value = 'QQQ';
  element('us-target-add').events.click();
  element('us-target-confirm').events.click();
  assert.equal(element('us-target-entry').hidden, true);
  element('us-target-editors').children[0].children[2].events.click();
  assert.deepEqual(cards.querySelectorAll('input[data-symbol]').map(input => input.dataset.symbol), ['AAA']);
});


test('both currency editors show the cash remainder and flag excess weights', async () => {
  const {subject, element, loadWonPlanner} = await app();
  const weights = ['32.09', '60.12', '7.79'];
  subject.setEditorPreferences({
    weights: {AAA: weights[0], BBB: weights[1], CCC: weights[2]},
    cash_usage: {mode: 'all', value: '0'},
  });
  await loadWonPlanner(weights.map((weight, index) => ({
    symbol: String(index + 1).padStart(6, '0'), weight,
  })));
  assert.equal(element('weight-total').textContent, '100.00%');
  assert.equal(element('irp-weight-total').textContent, '100.00%');
  assert.equal(element('target-cash-weight').textContent, '0.00%');
  assert.equal(element('irp-cash-weight').textContent, '0.00%');

  const usWeight = element('weight-inputs').querySelectorAll('input')[2];
  const wonWeight = element('irp-targets').querySelectorAll('input')[2];
  assert.equal(wonWeight.attributes.step, 'any');
  usWeight.value = wonWeight.value = '6.79';
  element('weight-inputs').events.input();
  element('irp-form').events.input({target: wonWeight});
  assert.equal(element('target-cash-weight').textContent, '1.00%');
  assert.equal(element('irp-cash-weight').textContent, '1.00%');

  usWeight.value = wonWeight.value = '7.8';
  element('weight-inputs').events.input();
  element('irp-form').events.input({target: wonWeight});
  assert.equal(element('target-cash-weight').textContent, '합계 확인 필요');
  assert.equal(element('irp-cash-weight').textContent, '합계 확인 필요');
  assert.equal(element('compare-preferences').disabled, true);
});

test('grouped dollar fields preserve decimal amounts and send ungrouped values', async () => {
  const {subject, element, calls, responses} = await app();
  subject.state.plan.account_cash = 250000;
  subject.setEditorPreferences({
    weights: {AAA:'100'},
    cash_usage: {mode:'amount', value:'1500.25'},
    buy_limit: '12345.50',
  });
  const cash = element('cash-value');
  const limit = element('buy-limit');
  assert.equal(cash.value, '1,500.25');
  assert.equal(limit.value, '12,345.50');

  cash.value = '100000.50';
  cash.selectionStart = 6;
  cash.events.input({target: cash});
  assert.equal(cash.value, '100,000.50');
  assert.equal(cash.selectionStart, 7);
  responses.push({body:plan('new-plan')});
  await subject.loadPlan();
  const request = JSON.parse(calls.find(call => call.path === '/api/plan').body);
  assert.deepEqual(request.cash_usage, {mode:'amount', value:'100000.50'});
  assert.equal(request.buy_limit, '12345.50');

  cash.value = '1.234,56';
  cash.events.input({target: cash});
  assert.equal(cash.value, '1.234,56');
  assert.equal(element('compare-preferences').disabled, true);

  element('cash-mode').value = 'percent';
  element('cash-mode').events.change();
  assert.equal(cash.type, 'number');
  assert.equal(cash.value, '100');
  element('cash-mode').value = 'amount';
  element('cash-mode').events.change();
  assert.equal(cash.type, 'text');
});

test('saved weights get a confirmation even if the following comparison fails', async () => {
  const preferences = plan().preferences;
  for (const comparisonSucceeds of [true, false]) {
    const {subject, element, calls, responses} = await app({'/api/preferences': preferences});
    responses.push(comparisonSucceeds
      ? {body:plan('saved-plan')}
      : {status:502, body:{error:'Price lookup failed'}});
    await element('save-preferences').events.click();
    assert.equal(calls.filter(call => call.path === '/api/preferences' && call.method === 'POST').length, 1);
    assert.equal(subject.state.savedPreferences.weights.AAA, '100');
    assert.match(element('editor-message').textContent,
      comparisonSucceeds ? /설정을 저장하고 다시 비교했습니다/ : /설정은 저장했습니다/);
    if (!comparisonSucceeds) assert.equal(element('execute').disabled, true);
    assert.ok(calls.every(call => !call.path.startsWith('/api/execute')));
  }
});

test('a server conflict restores an unresolved execution and keeps controls locked', async () => {
  const {subject, element, responses, calls} = await app();
  responses.push({status:409, body:{code:'busy', error:'Review the previous execution', execution:{
    exec_id:'unresolved', plan_id:'old-plan', plan:plan(), env:'demo', account:'fake',
    state:'error', failure_phase:'sells', failure_kind:'unknown',
    error:{message:'Order response unavailable'}, results:[], log_path:'fake-log.json',
  }}});
  await subject.loadPlan();
  assert.equal(subject.state.loading, false);
  assert.equal(subject.state.execId, 'unresolved');
  assert.equal(subject.state.busy, true);
  assert.equal(element('editor-fields').disabled, true);
  assert.equal(element('compare-preferences').disabled, true);
  assert.equal(element('save-preferences').disabled, true);
  assert.equal(element('editor-execution-link').hidden, false);
  assert.equal(subject.confirmReady(), false);
  assert.equal(element('exec').hidden, false);
  assert.equal(calls.filter(call => call.path.startsWith('/api/execute')).length, 0);
});

test('failed quote calculation releases editing while leaving execution disabled', async () => {
  const {subject, element, responses} = await app();
  completed(subject, element);
  responses.push({status:502, body:{code:'kis', error:'Price lookup failed'}});
  await subject.loadPlan();
  assert.equal(subject.state.loading, false);
  assert.equal(subject.state.busy, false);
  assert.equal(element('editor-fields').disabled, false);
  assert.equal(element('compare-preferences').disabled, false);
  assert.equal(element('execute').disabled, true);
  assert.equal(subject.confirmReady(), false);
  assert.equal(element('exec').hidden, false, 'A failed comparison retains the previous results');
  assert.equal(element('alert').textContent, 'Price lookup failed');
});

test('unconnected accounts hide the previous balance and have no refresh or manual entry', async () => {
  const {subject, element, calls, location} = await app();
  location.hash = '#domestic';
  subject.setViewFromHash();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(element('account-data').hidden, false);
  assert.equal(element('account-refresh').hidden, false);
  assert.equal(element('account-rows').children.length, 1);
  for (const kind of ['pension', 'irp', 'isa']) {
    location.hash = `#${kind}`;
    subject.setViewFromHash();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(element('account-data').hidden, true);
    assert.equal(element('account-empty').hidden, false);
    assert.equal(element('account-refresh').hidden, true);
    assert.equal(element('account-rows').children.length, 0);
    assert.equal(element('account').textContent, '');
    assert.equal(element('env-badge').textContent, '연결 전');
    assert.equal(element('account-meta').textContent, '계좌 연결 전');
    assert.match(element('account-empty-title').textContent, /한국투자증권.*연결 전/);
    assert.equal(element('account-empty-message').textContent, '계좌 이전을 마친 뒤 연결해 주세요.');
    if (kind === 'irp') assert.match(element('account-notice').textContent, /한투 앱에서 매매/);
  }
  assert.ok(calls.every(call => call.method === 'GET'));
  const html = fs.readFileSync('src/kis_rebalancer/static/index.html', 'utf8');
  assert.doesNotMatch(html, /신한|isa-editor|isa-edit|account-source/);
});

test('switching account pages preserves the US cash draft and comparison controls', async () => {
  const {subject, element, calls, location} = await app();
  subject.state.usStarted = true;
  element('cash-value').value = '75';
  location.hash = '#isa';
  subject.setViewFromHash();
  await new Promise(resolve => setImmediate(resolve));
  location.hash = '#us';
  subject.setViewFromHash();
  assert.equal(element('us-view').hidden, false);
  assert.equal(element('account-view').hidden, true);
  assert.equal(element('cash-value').value, '75');
  assert.equal(subject.state.plan.plan_id, 'old-plan');
  assert.equal(element('editor-fields').disabled, false);
  assert.equal(element('compare-preferences').disabled, false);
  assert.ok(calls.every(call => call.method === 'GET'));
});

test('key reconnection works when the old balance lookup fails and clears submitted inputs', async () => {
  const account = '11****44-29';
  let attempts = 0;
  const {subject, element, calls, location} = await app({
    '/api/accounts/domestic/connection': {can_reconnect:false, account:null, shared_with:null},
    '/api/accounts/irp/connection': {can_reconnect:true, account, shared_with:null},
    '/api/accounts/irp': () => attempts < 2
      ? {status:502, body:{error:'Old key rejected'}}
      : {body:{kind:'irp', configured:true, read_only:true, env:'real', account, totals:{}, holdings:[]}},
    '/api/accounts/irp/reconnect': () => ++attempts === 1
      ? {status:400, body:{error:'New key rejected'}}
      : {body:{account}},
  }, {loginEnabled:true});
  location.hash = '#irp';
  subject.setViewFromHash();
  await new Promise(resolve => setImmediate(resolve));
  assert.match(element('account-error').textContent, /Old key rejected/);
  const button = element('account-reconnect-open');
  const dialog = element('reconnect-dialog');
  const key = element('reconnect-key');
  const secret = element('reconnect-secret');
  assert.equal(button.hidden, false);
  button.events.click({currentTarget:button});
  assert.equal(dialog.open, true);
  assert.match(element('reconnect-account').textContent, /퇴직연금 IRP.*11\*\*\*\*44-29/);
  key.value = 'UNSUBMITTED_FIXTURE_KEY';
  secret.value = 'UNSUBMITTED_FIXTURE_SECRET';
  element('reconnect-cancel').events.click();
  assert.equal(dialog.open, false);
  assert.deepEqual([key.value, secret.value], ['', '']);

  button.events.click({currentTarget:button});
  key.value = 'FIRST_FIXTURE_KEY';
  secret.value = 'FIRST_FIXTURE_SECRET';
  const submit = element('account-reconnect').events.submit;
  await submit({preventDefault() {}});
  assert.equal(dialog.open, true);
  assert.match(element('reconnect-error').textContent, /New key rejected/);
  assert.deepEqual([key.value, secret.value], ['', '']);

  key.value = 'SECOND_FIXTURE_KEY';
  secret.value = 'SECOND_FIXTURE_SECRET';
  await submit({preventDefault() {}});
  assert.equal(dialog.open, false);
  assert.deepEqual([key.value, secret.value], ['', '']);
  assert.equal(element('reconnect-notice').textContent, 'API 키를 다시 연결했습니다.');
  assert.equal(element('account-data').hidden, false);
  const writes = calls.filter(call => call.method === 'POST');
  assert.deepEqual(writes.map(call => call.path), ['/api/accounts/irp/reconnect', '/api/accounts/irp/reconnect']);
  assert.deepEqual(JSON.parse(writes[1].body), {app_key:'SECOND_FIXTURE_KEY', app_secret:'SECOND_FIXTURE_SECRET'});
});

"""


def test_frontend_execution_transitions():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required for the browser state regression test")
    result = subprocess.run(
        [node, "-"], input=SPEC, text=True, capture_output=True, cwd=ROOT, timeout=20
    )
    assert result.returncode == 0, result.stdout + result.stderr
