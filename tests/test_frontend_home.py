"""Exercise the home screen with fake balances; never connect to a broker."""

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
    this.events = {};
    this.value = '';
    this.hidden = false;
    this.disabled = false;
    this.checked = false;
    this.open = false;
    this._text = '';
    this.classList = {toggle() {}, add() {}, remove() {}};
  }
  get textContent() {
    return this._text + this.children.map(node => node instanceof Element ? node.textContent : String(node)).join(' ');
  }
  set textContent(value) { this._text = String(value); this.children = []; }
  setAttribute(name, value) {
    this.attributes[name] = String(value);
    if (name === 'value') this.value = String(value);
    if (name.startsWith('data-')) this.dataset[name.slice(5)] = String(value);
  }
  getAttribute(name) { return this.attributes[name] ?? null; }
  removeAttribute(name) { delete this.attributes[name]; }
  append(...nodes) { this.children.push(...nodes); }
  replaceChildren(...nodes) { this._text = ''; this.children = nodes; }
  addEventListener(name, listener) { this.events[name] = listener; }
  querySelectorAll(selector) {
    const found = [];
    for (const child of this.children) {
      if (!(child instanceof Element)) continue;
      if (selector.startsWith('input') && child.tagName === 'INPUT') found.push(child);
      found.push(...child.querySelectorAll(selector));
    }
    return found;
  }
  querySelector(selector) {
    if (!this.parts) this.parts = new Map();
    if (!this.parts.has(selector)) this.parts.set(selector, new Element());
    return this.parts.get(selector);
  }
  get tBodies() { return [this.querySelector('tbody')]; }
  scrollIntoView() {}
  focus() {}
  showModal() { this.open = true; }
  close() { this.open = false; }
}

function emptyHistory() {
  return {enabled:true, record_time:'16:30', record_count:0, first_date:null, last_date:null, currencies:[]};
}

function sampleHistory() {
  const series = [
    {date:'2026-11-25', total_value:'1000.00', pnl:'100', partial:false},
    {date:'2026-11-26', total_value:'990.00', pnl:'90', partial:true},
    {date:'2026-11-27', total_value:'1100.00', pnl:'150', partial:false},
  ];
  const periods = [
    {key:'1w', label:'1주', base_date:'2026-11-25', end_date:'2026-11-27', value_change:'100.00', value_change_pct:'10', pnl_change:'50', excluded:[]},
    {key:'1m', label:'1개월', base_date:null, end_date:'2026-11-27'},
  ];
  return {enabled:true, record_time:'16:30', record_count:3, first_date:'2026-11-25', last_date:'2026-11-27',
    currencies:[{currency:'USD', series, periods},
                {currency:'KRW', series:[{date:'2026-11-27', total_value:'500000', pnl:'0', partial:false}],
                 periods:[{key:'1w', label:'1주', base_date:'2026-11-20', end_date:'2026-11-27', value_change:'-20000', value_change_pct:'-3.85', pnl_change:'-20000', excluded:['isa']}]}]};
}

function overview() {
  const us = {kind:'us', title:'미국주식', broker:'한국투자증권', source:'kis', env:'demo',
    account:'10****90-01', configured:true, status:'ok', currency:'USD',
    as_of:'2026-11-27T10:00:00+09:00', holding_count:2,
    totals:{holdings_value:'1234.50', cash:'65.50', total_value:'1300.00', pnl:'34.50', purchase_value:'1200'},
    cash_label:'USD 주문가능금액', cash_note:'USD 현금만 포함', notes:[]};
  const domestic = {kind:'domestic', title:'국내주식', broker:'한국투자증권', source:'kis', env:'demo',
    account:'10****90-01', configured:true, status:'ok', currency:'KRW',
    as_of:us.as_of, holding_count:0,
    totals:{holdings_value:'0', cash:'0', total_value:'0', pnl:'0', purchase_value:'0'},
    cash_label:'원화 예수금', cash_note:'주문가능금액과 다를 수 있습니다', notes:[]};
  const pending = ['pension','irp','isa'].map(kind => ({
    kind, title:{pension:'연금저축',irp:'퇴직연금 IRP',isa:'ISA'}[kind],
    broker:'한국투자증권', source:'kis', env:null, account:null, configured:false,
    status:'unconfigured', currency:'KRW', as_of:null, holding_count:null, totals:null,
    setup_message:'계좌 이전 후 연결해 주세요.', notes:[],
  }));
  return {as_of:us.as_of, accounts:[us,domestic,...pending],
    currency_totals:[
      {currency:'USD', holdings_value:'1234.50', cash:'65.50', total_value:'1300.00', partial:false, available_count:1,expected_count:1},
      {currency:'KRW', holdings_value:'0', cash:'0', total_value:'0', partial:true, available_count:1,expected_count:4},
    ], summary:{available_count:2, configured_count:2, error_count:0, unconfigured_count:3}};
}

async function app({hash = '', first = overview(), history = emptyHistory(), visibleBase = null, additional = []} = {}) {
  const elements = new Map();
  const html = fs.readFileSync('src/kis_rebalancer/static/index.html', 'utf8');
  const ids = new Set([...html.matchAll(/\bid="([^"]+)"/g)].map(match => match[1]));
  const element = id => {
    if (!elements.has(id)) elements.set(id, new Element());
    return elements.get(id);
  };
  const navLinks = ['home','us','domestic','pension','irp','isa'].map(view => {
    const el = new Element('a'); el.dataset.view = view; return el;
  });
  const calls = [];
  const historyCalls = [];
  const responses = [{body:first}];
  const fetch = async (path, options) => {
    if (path === '/api/history') {
      // 자산 기록은 저장된 파일만 읽는 별도 조회 API입니다.
      assert.equal(options.method, 'GET', 'History must be read-only');
      historyCalls.push(path);
      if (history instanceof Error) throw history;
      return {ok:true, status:200, json:async () => history};
    }
    calls.push({path, method:options.method, body:options.body});
    assert.equal(options.method, 'GET', 'Home must not send a mutating request');
    assert.equal(path, '/api/overview', 'Home must not create a rebalance plan or run orders');
    assert.ok(responses.length, 'A fake response must be queued for every request');
    const next = responses.shift();
    if (next.wait) await next.wait;
    if (next.error) throw next.error;
    const status = next.status ?? 200;
    return {ok:status < 400, status, json:async () => next.body};
  };
  const location = {hash, replace(url) { this.replaced = url; }};
  const window = {addEventListener(){}, scrollTo(){}};
  if (visibleBase !== null) window.isBaseAccountVisible = kind => kind === 'home' || visibleBase.includes(kind);
  if (additional.length) window.accountProfiles = {list: () => additional};
  const context = vm.createContext({
    Event: class Event {}, document:{dispatchEvent() {}, addEventListener() {}, hidden:false, body:new Element('body'),
      getElementById:id => ids.has(id) ? element(id) : null,
      createElement:tag => new Element(tag),
      createElementNS:(ns, tag) => new Element(tag),
      querySelector:selector => selector.startsWith('meta') ? {content:'fake-token'} : element(selector),
      querySelectorAll:selector => selector === '.nav-link[data-view]' ? navLinks : [],
    },
    Node:Element, location, window,
    fetch, setInterval:() => 0, setTimeout, clearTimeout, AbortController, console,
  });
  const source = fs.readFileSync('src/kis_rebalancer/static/app.js', 'utf8');
  vm.runInContext(source + '\n;globalThis.subject = {state, loadHome, renderHome, setViewFromHash, renderHistory, refreshVisibleHome};', context);
  await new Promise(resolve => setImmediate(resolve));
  return {document:context.document,subject:context.subject, element, calls, historyCalls, responses, location, navLinks};
}

test('automatic home refresh skips hidden, non-home and in-flight views', async () => {
  const {subject,document,calls} = await app();
  const initial=calls.length;
  document.hidden=true;subject.refreshVisibleHome();
  document.hidden=false;subject.state.view='us';subject.refreshVisibleHome();
  subject.state.view='home';subject.state.homeLoading=true;subject.refreshVisibleHome();
  assert.equal(calls.length,initial);
  subject.state.homeLoading=false;subject.refreshVisibleHome();
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(calls.length,initial+1);
});

test('opening the site defaults to a read-only account overview', async () => {
  const {subject,element,calls,navLinks} = await app();
  assert.equal(subject.state.view, 'home');
  assert.equal(element('home-view').hidden, false);
  assert.equal(element('us-view').hidden, true);
  assert.equal(element('account-view').hidden, true);
  assert.equal(element('home-loading').hidden, true);
  assert.equal(element('home-data').hidden, false);
  assert.equal(navLinks[0].getAttribute('aria-current'), 'page');
  assert.deepEqual(calls.map(({method,path}) => `${method} ${path}`), ['GET /api/overview']);
});

test('an empty account registry hides built-in slots and shows setup guidance', async () => {
  const {subject,element,navLinks,location} = await app({visibleBase: []});
  assert.equal(navLinks[0].hidden, false);
  assert.ok(navLinks.slice(1).every(link => link.hidden));
  assert.equal(element('home-data').hidden, true);
  assert.equal(element('home-accounts').children.length, 0);
  assert.equal(element('home-connections').children.length, 0);
  assert.equal(element('home-empty-accounts').hidden, false);
  assert.match(element('home-empty-accounts').textContent, /등록된 계좌가 없습니다/);
  assert.equal(element('home-account-setup').hidden, false);
  location.hash = '#us';
  subject.setViewFromHash();
  assert.equal(location.replaced, '/#home');
});

test('home counts registered profiles without exposing unused base accounts', async () => {
  const id = '1'.repeat(32);
  const additional = [{id, kind:'us', name:'장기 투자', defaultName:'미국주식 2', configured:false, href:`/?account=${id}#us`}];
  const {element,navLinks} = await app({visibleBase:['domestic'], additional});
  assert.equal(navLinks.find(link => link.dataset.view==='domestic').hidden, false);
  assert.ok(navLinks.filter(link => !['home','domestic'].includes(link.dataset.view)).every(link=>link.hidden));
  const cards = element('home-accounts').children;
  assert.equal(cards.length, 2);
  assert.equal(cards[0].getAttribute('data-kind'), 'domestic');
  assert.equal(cards[1].getAttribute('data-account-id'), id);
  assert.match(cards[1].textContent, /장기 투자/);
  assert.doesNotMatch(cards[1].textContent, /추가 계좌/);
  assert.match(element('home-coverage').textContent, /등록 계좌 2개/);
  assert.match(element('home-notice').textContent, /장기 투자/);
});

test('a registered profile with a queried balance renders once and contributes to the home amount', async () => {
  const id = '2'.repeat(32);
  const data = overview();
  const additional = [{id, kind:'domestic', name:'국내 투자', defaultName:'국내주식 2', configured:true, href:`/?account=${id}#domestic`},
    {id:'3'.repeat(32),kind:'isa',name:'삭제된 계좌',configured:true}];
  data.profile_accounts = [{...data.accounts[1], id, configured:true, status:'ok', holding_count:1,
    totals:{holdings_value:'97000', cash:'3000', total_value:'100000', pnl:'2000', purchase_value:'95000'}}];
  data.currency_totals = [
    {currency:'USD',total_value:null},
    {currency:'KRW',holdings_value:'97000', cash:'3000',total_value:'100000'},
  ];
  data.combined_total = {KRW:'100000', USD:null, partial:true};
  const {element} = await app({first:data, visibleBase:[], additional});
  const cards=element('home-accounts').children;
  assert.equal(cards.length,1);
  assert.match(cards[0].textContent,/국내 투자/);
  assert.match(cards[0].textContent,/100,000원/);
  assert.match(cards[0].textContent,/조회 완료/);
  assert.equal(element('home-grand-value').textContent,'100,000원');
  assert.match(element('home-grand-detail').textContent,/환산값 미확인/);
  assert.match(element('home-grand-detail').textContent,/일부 금액 미확인/);
  assert.match(element('home-coverage').textContent,/등록 계좌 1개/);
  assert.equal(element('home-connections').children.length,1);
});

test('base visibility starts from template metadata and follows the navigation registry', async () => {
  const source = fs.readFileSync('src/kis_rebalancer/static/account-profiles.js', 'utf8');
  const metadata = async (initial, enabled, result = {}) => {
    const values = {'account-profiles':String(enabled),'account-scope-id':'','account-scope-kind':''};
    if (initial !== undefined) values['visible-base-accounts'] = initial;
    const context = vm.createContext({URL, location:{href:'http://localhost/'}, document:{
      querySelector: selector => {
        const name = selector.match(/"([^"]+)"/)[1];
        return Object.hasOwn(values,name) ? {content:values[name]} : null;
      },
    }, window:{fetch:async()=>({ok:true,json:async()=>({profiles:[],base_names:{},...result})})}});
    vm.runInContext(source,context);
    return context.window;
  };
  const fresh = await metadata('',false);
  assert.ok(fresh.isBaseAccountVisible('home'));
  assert.equal(fresh.isBaseAccountVisible('us'), false);
  const legacy = await metadata(undefined,false);
  assert.ok(legacy.isBaseAccountVisible('us'));
  const configured = await metadata('us',true,{base_visible:['domestic'],base_unlinked:['us']});
  assert.ok(configured.isBaseAccountVisible('us'));
  await configured.accountProfiles.load();
  assert.equal(configured.isBaseAccountVisible('us'), false);
  assert.ok(configured.isBaseAccountVisible('domestic'));
  assert.equal(configured.isBaseAccountVisible('isa'), false);
});

test('USD and KRW remain separate and a real zero balance is displayed', async () => {
  const {element} = await app();
  const totals = element('home-totals').textContent;
  assert.match(totals, /\$1,300\.00/);
  assert.match(totals, /0원/);
  assert.match(totals, /USD/);
  assert.match(totals, /KRW/);
  const cards = element('home-accounts').children;
  assert.equal(cards.length, 5);
  assert.match(cards[0].textContent, /\$1,300\.00/);
  assert.match(cards[0].textContent, /USD 주문가능금액/);
  assert.match(cards[1].textContent, /0원/);
  for (const card of cards.slice(2)) {
    assert.match(card.textContent, /연결 전/);
    assert.doesNotMatch(card.textContent, /0원/);
  }
});

test('home switches the combined total and USD assets without reloading balances', async () => {
  const data = overview();
  data.exchange_rate = {krw_per_usd:'1400', as_of:data.as_of, source:'한투 최초고시환율'};
  data.combined_total = {KRW:'1820000', USD:'1300', partial:true};
  const {element,calls} = await app({first:data});
  assert.equal(element('home-grand-value').textContent, '1,820,000원');
  assert.match(element('home-grand-detail').textContent, /\$1,300\.00 환산 · 일부 금액 미확인/);
  assert.match(element('home-fx-rate').textContent, /1 USD = 1,400원 · 한투 최초고시환율/);
  assert.match(element('home-totals').children[0].textContent, /1,820,000원/);
  const count=calls.length;
  element('home-display-usd').events.click();
  assert.equal(element('home-grand-value').textContent, '$1,300.00');
  assert.match(element('home-totals').children[0].textContent, /\$1,300\.00/);
  assert.doesNotMatch(element('home-accounts').children[0].textContent, /원화 환산/);
  assert.equal(element('home-display-usd').getAttribute('aria-pressed'), 'true');
  assert.equal(calls.length, count);
});

test('USD deposit fallback uses the same cash meaning in the total and account card', async () => {
  const data = overview();
  data.accounts[0].cash_label = 'USD 예수금';
  data.accounts[0].cash_note = '현금 = USD 예수금 $65.50';
  const {element} = await app({first:data});
  const total = element('home-totals').children[0].textContent;
  const account = element('home-accounts').children[0].textContent;
  for (const text of [total, account]) {
    assert.match(text, /USD 예수금/);
    assert.match(text, /\$65\.50/);
    assert.doesNotMatch(text, /USD 주문가능금액/);
  }
});

test('failed account data is not presented as a zero-valued asset', async () => {
  const data = overview();
  Object.assign(data.accounts[1], {status:'error', totals:null, as_of:null, error:'잔고 조회 실패'});
  Object.assign(data.currency_totals[1], {holdings_value:null,cash:null,total_value:null,available_count:0});
  Object.assign(data.summary, {available_count:1,error_count:1});
  const {element} = await app({first:data});
  assert.match(element('home-accounts').children[1].textContent, /실패|확인/);
  assert.doesNotMatch(element('home-accounts').children[1].textContent, /0원/);
  assert.doesNotMatch(element('home-totals').textContent, /0원/);
  assert.match(element('home-notice').textContent, /실패|일부|확인/);
});

test('a failed refresh labels the previous values and can recover', async () => {
  const {subject,element,responses,calls} = await app();
  const previous = element('home-totals').textContent;
  responses.push({status:502,body:{error:'일시적인 조회 실패'}});
  await subject.loadHome(true);
  assert.equal(element('home-totals').textContent, previous);
  assert.equal(element('home-error').hidden, false);
  assert.match(element('home-meta').textContent, /새로고침 실패/);
  assert.equal(element('home-refresh').disabled, false);
  assert.equal(subject.state.homeAt, 0);
  const updated = overview();
  updated.accounts[0].totals.total_value = '1400.00';
  updated.currency_totals[0].total_value = '1400.00';
  responses.push({body:updated});
  await subject.loadHome(true);
  assert.equal(element('home-error').hidden, true);
  assert.match(element('home-totals').textContent, /\$1,400\.00/);
  assert.ok(calls.every(call => call.method === 'GET' && call.path === '/api/overview'));
});

test('home navigation preserves the cash draft, plan, and pending execution', async () => {
  const {subject,element,location,calls} = await app();
  const plan = {plan_id:'keep-plan',env:'demo',account:'demo',market_note:null};
  subject.state.usStarted = true;
  subject.state.plan = plan;
  subject.state.preferences = {weights:{AAA:'100'},cash_usage:{mode:'amount',value:'75'}};
  subject.state.execId = 'pending-execution';
  subject.state.busy = true;
  element('cash-mode').value = 'amount';
  element('cash-value').value = '75';
  for (const hash of ['#us','#home','#comparison','#home','#plan-editor','#order-plan','#open-orders','#exec']) {
    location.hash = hash;
    subject.setViewFromHash();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(subject.state.view, hash === '#home' ? 'home' : 'us');
    assert.equal(element('cash-value').value, '75');
    assert.equal(element('cash-mode').value, 'amount');
    assert.equal(subject.state.plan, plan);
    assert.equal(subject.state.execId, 'pending-execution');
    assert.equal(subject.state.busy, true);
  }
  assert.equal(calls.length, 3, 'Every return to home must fetch a fresh overview');
});

test('a refresh finishing after navigation does not overwrite the current account header', async () => {
  const {subject,element,location,responses} = await app();
  subject.state.usStarted = true;
  subject.state.plan = {env:'demo',account:'demo',market_note:null};
  let release;
  responses.push({body:overview(),wait:new Promise(resolve => {release = resolve;})});
  const pending = subject.loadHome(true);
  location.hash = '#us';
  subject.setViewFromHash();
  const before = element('view-breadcrumb').textContent;
  release();
  await pending;
  assert.equal(subject.state.view, 'us');
  assert.equal(element('view-breadcrumb').textContent, before);
  assert.equal(element('home-view').hidden, true);
  assert.equal(element('us-view').hidden, false);
});

test('home loads saved history read-only and explains the empty state', async () => {
  const {element,historyCalls,calls} = await app();
  assert.deepEqual(historyCalls, ['/api/history']);
  assert.ok(calls.every(call => call.path !== '/api/history'));
  assert.match(element('history-meta').textContent, /16:30/);
  assert.match(element('history-meta').textContent, /아직 기록이 없습니다/);
  assert.equal(element('history-chart').hidden, true);
  assert.equal(element('history-periods').hidden, true);
});

test('history shows separate currencies, period changes and partial days', async () => {
  const {subject,element} = await app({history:sampleHistory()});
  assert.match(element('history-meta').textContent, /11\/25 ~ 11\/27 · 기록 3일/);
  const tabs = element('history-tabs').children;
  assert.equal(tabs.length, 2);
  assert.equal(tabs[0].getAttribute('aria-pressed'), 'true');
  const chart = element('history-chart').textContent;
  assert.match(chart, /\$1,100\.00/);
  assert.match(chart, /일부 계좌/);
  const periods = element('history-periods').children;
  assert.match(periods[0].textContent, /\+\$100\.00/);
  assert.match(periods[0].textContent, /\+10\.00%/);
  assert.match(periods[0].textContent, /평가손익 \+\$50\.00/);
  assert.match(periods[1].textContent, /비교할 이전 기록 없음/);
  tabs[1].events.click();
  assert.equal(subject.state.historySeries, 'KRW');
  assert.match(element('history-chart').textContent, /2일 이상/);
  const krw = element('history-periods').children[0].textContent;
  assert.match(krw, /−20,000원/);
  assert.match(krw, /제외/);
  assert.doesNotMatch(krw, /\$/);
});

test('total assets switch between KRW and USD while keeping native series', async () => {
  const data = sampleHistory();
  const exchange_rate = {krw_per_usd:'1400', date:'2026-11-27', source:'한투 원·달러 종가'};
  data.combined = [['KRW', '3000000'], ['USD', '2142.86']].map(([currency, total_value]) => ({
    currency, periods:[], series:['2026-11-26','2026-11-27'].map(date => ({date,total_value,exchange_rate})),
  }));
  const {subject,element} = await app({history:data});
  assert.equal(element('history-tabs').children.length, 4);
  assert.equal(subject.state.historySeries, 'combined-KRW');
  assert.match(element('history-chart').textContent, /3,000,000원/);
  assert.match(element('history-chart').textContent, /1,400원/);
  assert.match(element('history-fx-note').textContent, /1일은 빠졌습니다/);
  element('history-tabs').children[1].events.click();
  assert.equal(subject.state.historySeries, 'combined-USD');
  assert.match(element('history-chart').textContent, /\$2,142\.86/);
  element('history-tabs').children[2].events.click();
  assert.equal(subject.state.historySeries, 'USD');
  assert.equal(element('history-fx-note').hidden, true);
});

test('chart without partial days never renders a literal null', async () => {
  const data = sampleHistory();
  data.currencies[0].series.forEach(point => { point.partial = false; });
  const {element} = await app({history:data});
  assert.ok(element('history-chart').children.every(child => child instanceof Element));
  assert.doesNotMatch(element('history-chart').textContent, /null/);
});

test('history failure does not break the account overview', async () => {
  const {element} = await app({history:new Error('offline')});
  assert.equal(element('home-data').hidden, false);
  assert.match(element('history-meta').textContent, /불러오지 못했습니다/);
  assert.equal(element('history-chart').hidden, true);
});
"""


def test_frontend_home_behaviour():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node.js is required for the browser state regression test")
    result = subprocess.run(
        [node, "-"], input=SPEC, text=True, capture_output=True, cwd=ROOT, timeout=20
    )
    assert result.returncode == 0, result.stdout + result.stderr
