"use strict";

// 서버가 화면을 열 때마다 새로 만든 토큰. API 를 부를 때 꼭 같이 보냅니다.
const TOKEN = document.querySelector('meta[name="rebalancer-token"]').content;
const LOGIN_ENABLED = document.querySelector('meta[name="login-enabled"]')?.content === "true";
const WAIT_SECONDS = 60; // 매도 체결을 기다릴 시간
const POLL_MS = 3000;

const $ = (id) => document.getElementById(id);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const homeCurrencyKey = "balance.home.display-currency";

function initialHomeCurrency() {
  if (window.browserDemoSetup) return "KRW";
  try { return localStorage.getItem(homeCurrencyKey) === "USD" ? "USD" : "KRW"; }
  catch { return "KRW"; }
}

const state = {
  fillCells: new Map(),
  fillTimer: null,
  fillExecId: null,
  status: null,
  plan: null,
  scopedUsCash: null,
  planAt: 0,
  planRequest: 0,
  ordersRequest: 0,
  busy: false, // 주문 진행 중
  loading: false,
  execId: null,
  results: [],
  preferences: null,
  savedPreferences: null,
  defaultPreferences: null,
  dirty: false,
  view: "home",
  usStarted: false,
  accounts: {},
  accountRequest: 0,
  accountReady: {},
  connectionInfo: null,
  connectionRequest: 0,
  reconnectPrompt: null,
  reconnecting: false,
  home: null,
  homeAt: 0,
  homeLoading: false,
  homeCurrency: initialHomeCurrency(),
  history: null,
  historySeries: `combined-${initialHomeCurrency()}`,
};

// ---------------------------------------------------------------- 공통

async function api(method, path, body) {
  let res;
  try {
    res = await fetch(path, {
      method,
      headers: { "Content-Type": "application/json", "X-Rebalancer-Token": TOKEN },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch (e) {
    const err = new Error("화면 서버에 연결할 수 없습니다. 터미널에서 rebalance ui 가 켜져 있는지 확인하세요.");
    err.code = "network";
    throw err;
  }
  let data = {};
  try {
    data = await res.json();
  } catch (_) {}
  if (!res.ok) {
    if (res.status === 401 && data.code === "auth_required") {
      $("auth-expired").hidden = false;
      state.planAt = 0;
      state.dirty = true;
      updateActionBar();
    }
    const err = new Error(data.error || `요청이 실패했습니다 (${res.status})`);
    err.status = res.status;
    err.code = data.code;
    err.data = data;
    throw err;
  }
  return data;
}

function h(tag, attrs, ...children) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k === "style") Object.assign(el.style, v);
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const c of children.flat()) {
    if (c == null || c === false) continue;
    el.append(c instanceof Node ? c : String(c));
  }
  return el;
}

const usdFmt = new Intl.NumberFormat("en-US", { style: "currency", currency: "USD" });
const usd = (x) => (x == null ? "–" : usdFmt.format(x));
const pct = (x) => (x == null ? "–" : `${(x * 100).toFixed(2)}%`);
const qty = (n) => Number(n).toLocaleString("en-US");
function pp(x) {
  const v = Math.round(x * 10000) / 100;
  if (v === 0) return "±0.00%p";
  return `${v > 0 ? "+" : "−"}${Math.abs(v).toFixed(2)}%p`;
}
const sideText = (side) => (side === "buy" ? "매수" : "매도");

function showAlert(message) {
  const el = $("alert");
  if (!message) {
    el.hidden = true;
    el.textContent = "";
    return;
  }
  el.textContent = message;
  el.hidden = false;
  el.scrollIntoView({ block: "nearest", behavior: "smooth" });
}

function setLoading(text) {
  $("loading").hidden = !text;
  if (text) $("loading-text").textContent = text;
}

// ---------------------------------------------------------------- 계좌별 조회 화면

const wonFmt = new Intl.NumberFormat("ko-KR", { maximumFractionDigits: 0 });
const won = (value) => value == null ? "제공되지 않음" : `${wonFmt.format(value)}원`;
const rate = (value) => value == null ? "—" : `${Number(value) > 0 ? "+" : ""}${Number(value).toFixed(2)}%`;
const signedWon = (value) => value == null ? "—" : `${Number(value) > 0 ? "+" : ""}${won(value)}`;
const dateTime = (value) => value ? new Intl.DateTimeFormat("ko-KR", { timeZone: "Asia/Seoul", month: "long", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false }).format(new Date(value)) : "—";
const accountTitles = { domestic: "국내주식", pension: "연금저축", irp: "퇴직연금 IRP", isa: "ISA" };
const siteOrderKinds = new Set(["us", "domestic", "isa", "pension"]);
const accountDescriptions = {
  domestic: "한국투자증권 일반계좌의 국내주식·ETF 잔고를 확인하세요.",
  pension: "한국투자증권 연금저축 계좌의 국내주식·ETF 잔고를 확인하세요.",
  irp: "한국투자증권 퇴직연금 IRP 계좌의 주식·ETF·ETN 잔고를 확인하세요.",
  isa: "한국투자증권 ISA 계좌의 국내주식·ETF 잔고를 확인하세요.",
};

function renderAccountCapability(kind, readOnly) {
  const canOrder = siteOrderKinds.has(kind) && !readOnly;
  $("account-capability").textContent = canOrder ? "사이트 지정가 주문" : "사이트에서 리밸런싱 비교";
  if (canOrder) {
    $("account-notice").textContent = "목표 비중을 비교한 뒤 아래에서 지정가 주문을 준비할 수 있습니다.";
  } else {
    $("account-notice").textContent = kind === "irp"
      ? "한투 Open API는 IRP 주문을 지원하지 않습니다. 리밸런싱을 비교한 뒤 한투 앱에서 매매하세요."
      : "리밸런싱을 비교한 뒤 한투 앱에서 매매하세요.";
  }
}

function baseAccountVisible(kind) {
  return kind === "home" || (window.isBaseAccountVisible?.(kind)
    ?? (!window.accountProfiles?.isBaseUnlinked?.(kind) && !window.browserDemoSetup?.isBaseAccountRemoved?.(kind)));
}

function setViewFromHash() {
  const hash = location.hash.slice(1);
  const usAnchors = ["us", "plan-editor", "comparison", "order-plan", "open-orders", "exec"];
  const view = hash === "main-content" ? state.view
    : Object.hasOwn(accountTitles, hash) ? hash : usAnchors.includes(hash) ? "us" : "home";
  const profiles = window.accountProfiles;
  const demoSetup = window.browserDemoSetup;
  const scopedKind = profiles?.activeKind;
  if (scopedKind && view !== scopedKind) {
    location.assign(`/#${view}`);
    return;
  }
  if (!scopedKind && !demoSetup?.activeAccountId && !baseAccountVisible(view)) {
    location.replace(demoSetup ? "#home" : "/#home");
    return;
  }
  const switched = view !== state.view;
  if (switched) {
    if (state.view === "us" && state.status?.can_connect && !$("us-connect").hidden) state.usStarted = false;
    if (state.view !== "home") clearAccountConnection(state.view);
    state.reconnectPrompt = null;
    dismissReconnect();
    showReconnectNotice("");
    showAccountNameNotice("");
    for (const id of ["account-name-dialog", "account-add-dialog", "account-delete-dialog", "account-unlink-dialog"]) {
      if ($(id).open) $(id).close();
    }
  }
  state.view = view;
  if (switched) loadReconnectInfo(view);
  if ($("irp-planner")) $("irp-planner").hidden = true;
  document.body.dataset.view = view;
  $("home-view").hidden = view !== "home";
  $("us-view").hidden = view !== "us";
  $("account-view").hidden = view === "us" || view === "home";
  $("view-currency").textContent = view === "home" ? "USD · KRW" : view === "us" ? "USD" : "KRW";
  renderAccountHeading();
  document.querySelectorAll(".nav-link[data-view]").forEach((link) => {
    if (link.dataset.view === view && !scopedKind && !demoSetup?.activeAccountId) link.setAttribute("aria-current", "page");
    else link.removeAttribute("aria-current");
  });
  if (view === "home") {
    $("market").hidden = true;
    $("env-badge").hidden = true;
    $("account").textContent = "";
    loadHome();
  } else if (view === "us") {
    const s = state.plan || state.status;
    if (s) renderHeader(s.env, s.account, s.market_note);
    if (!state.usStarted) { state.usStarted = true; boot(); }
    else if (switched || hash === "open-orders") refreshVisibleOpenOrders();
  } else {
    $("market").hidden = true;
    $("env-badge").hidden = true;
    $("account").textContent = "";
    $("account-description").textContent = accountDescriptions[view];
    renderAccountCapability(view, state.accounts[view]?.read_only);
    $("pension-connect").hidden = true;
    // 새로고침 버튼은 연결된 계좌를 확인한 뒤 renderAccount에서 표시합니다.
    $("account-refresh").hidden = !state.accounts[view]?.configured;
    loadAccount(view);
  }
}

// ---------------------------------------------------------------- 전체 계좌 홈 (조회 전용)

const homeTitles = { us: "미국주식", ...accountTitles };
const accountNameKey = kind => `balance.account-name.v1.${kind}`;
const savedAccountName = kind => window.sharedSettings?.get?.(accountNameKey(kind));
const defaultAccountName = kind => (window.accountProfiles?.activeKind === kind && window.accountProfiles?.defaultName)
  || window.browserDemoSetup?.accountDefaultName?.(kind) || homeTitles[kind] || "";
const accountDisplayName = kind => savedAccountName(kind) || defaultAccountName(kind);
const listedAccounts = () => window.browserDemoSetup?.listAdditionalAccounts?.() || window.accountProfiles?.list() || [];

function renderAccountHeading() {
  const kind = state.view;
  if (kind === "home") {
    $("view-breadcrumb").textContent = "전체 계좌";
    return;
  }
  const scoped = window.accountProfiles?.activeKind === kind || Boolean(window.browserDemoSetup?.activeAccountId);
  const custom = scoped || Boolean(savedAccountName(kind)) || defaultAccountName(kind) !== homeTitles[kind];
  const title = kind === "us" && !custom && state.status?.portfolio_name
    ? state.status.portfolio_name : `${accountDisplayName(kind)} 리밸런싱`;
  $("view-breadcrumb").textContent = custom ? title : `${homeTitles[kind]} 리밸런싱`;
  $(kind === "us" ? "portfolio-name" : "account-title").textContent = title;
}

function renderAccountNames() {
  const profiles = window.accountProfiles;
  const demoSetup = window.browserDemoSetup;
  const scoped = profiles?.activeId ? profiles : demoSetup?.activeAccountId ? demoSetup : null;
  for (const element of document.querySelectorAll(".nav-link[data-view] .nav-account-custom")) {
    const kind = element.dataset.accountName;
    const name = scoped ? scoped.baseAccountName(kind) || homeTitles[kind] : accountDisplayName(kind);
    setNavAccountName(element, name, name !== homeTitles[kind]);
  }
  for (const option of $("fills-account").options || []) {
    option.textContent = accountDisplayName(option.value);
  }
  if (state.view !== "home") {
    const prefix = connectionFormId(state.view);
    const input = $(`${prefix}-name`);
    if (!$(prefix).hidden && input.value === input.dataset.initialName) {
      input.value = savedAccountName(state.view) || "";
      input.dataset.initialName = input.value;
    }
  }
  renderAccountHeading();
  renderProfileNav();
  const pending = deletableAccount();
  $("us-connect-delete").hidden = pending?.kind !== "us";
  $("pension-connect-delete").hidden = !pending || pending.kind === "us";
  if (state.view === "home" && state.home) renderHome(state.home);
}

function setNavAccountName(element, name, custom) {
  element.previousElementSibling.hidden = custom;
  element.hidden = !custom;
  element.textContent = custom ? name : "";
  element.closest(".nav-link").querySelector(".nav-grip")?.setAttribute("aria-label", `${name} 순서 이동`);
}

function renderProfileNav() {
  const profiles = window.accountProfiles;
  const demoSetup = window.browserDemoSetup;
  for (const link of document.querySelectorAll(".nav-link[data-view]")) {
    link.hidden = !baseAccountVisible(link.dataset.view);
  }
  if (!profiles?.canAdd && !profiles?.activeId && !demoSetup?.listAdditionalAccounts) return;
  const accounts = listedAccounts();
  const nav = document.querySelector(".side-nav");
  const existing = new Map([...nav.querySelectorAll("[data-account-id]")].map(link => [link.dataset.accountId, link]));
  const listedIds = new Set(accounts.map(account => account.id));
  for (const [id, link] of existing) {
    if (!listedIds.has(id)) link.remove();
  }
  for (const account of accounts) {
    const active = account.id === (profiles?.activeId ?? demoSetup?.activeAccountId);
    let link = existing.get(account.id);
    if (!link) {
      const original = nav.querySelector(`.nav-link[data-view="${account.kind}"]`);
      const previous = [...nav.querySelectorAll(`[data-account-kind="${account.kind}"]`)].at(-1) || original;
      link = original.cloneNode(true);
      link.removeAttribute("data-view");
      link.removeAttribute("aria-current");
      link.hidden = false;
      link.querySelector(".nav-grip")?.remove();
      link.dataset.accountId = account.id;
      link.dataset.accountKind = account.kind;
      link.href = account.href;
      if (active) link.setAttribute("aria-current", "page");
      previous.after(link);
    }
    const saved = active ? savedAccountName(account.kind) : undefined;
    const name = (saved ?? account.name) || account.defaultName;
    setNavAccountName(link.querySelector(".nav-account-custom"), name, true);
  }
  if (demoSetup) window.refreshAccountNavigation?.();
}

async function loadAccountNavigation() {
  const profiles = window.accountProfiles;
  if (!profiles?.canAdd && !profiles?.activeId) return;
  const notice = $("account-navigation-error");
  try {
    await window.sharedSettings.ready.catch(() => {});
    await profiles.load();
    if (!profiles.activeId && !baseAccountVisible(state.view)) {
      location.replace("/#home");
      return;
    }
    renderAccountNames();
    window.refreshAccountNavigation?.();
    document.dispatchEvent(new Event("account-navigation-updated"));
    notice.hidden = true;
  } catch (e) {
    notice.textContent = `계좌 메뉴를 불러오지 못했습니다. ${e.message}`;
    notice.hidden = false;
  }
}

function showAccountNameNotice(message, failed = false) {
  const notice = $("account-name-notice");
  notice.textContent = message;
  notice.className = failed ? "callout danger" : "callout info";
  notice.hidden = !message;
}

function accountNameFrom(input) {
  const name = input.value.trim();
  if (Array.from(name).length > 32 || /[\p{Cc}\p{Cs}\u2028\u2029]/u.test(input.value)) {
    throw new Error("계좌 이름을 줄바꿈 없이 32자 이내로 입력해 주세요.");
  }
  return name;
}

async function saveAccountName(kind, name) {
  await window.sharedSettings.ready;
  try {
    await window.sharedSettings.save(accountNameKey(kind), name);
  } catch (e) {
    await window.sharedSettings.refresh().catch(() => {});
    renderAccountNames();
    throw e;
  }
  renderAccountNames();
}

function openAccountNameEditor() {
  const kind = state.view;
  if (!Object.hasOwn(homeTitles, kind)) return;
  const dialog = $("account-name-dialog");
  dialog.dataset.kind = kind;
  const defaultName = defaultAccountName(kind);
  $("account-name-value").value = savedAccountName(kind) || "";
  $("account-name-value").placeholder = defaultName;
  $("account-name-default").textContent = `기본 이름은 ${defaultName}입니다. 비워 두면 기본 이름으로 표시됩니다.`;
  $("account-name-error").hidden = true;
  dialog.showModal();
  $("account-name-value").focus();
}

async function submitAccountName(event) {
  event.preventDefault();
  const dialog = $("account-name-dialog");
  const kind = dialog.dataset.kind;
  const button = $("account-name-save");
  if (!dialog.open || !Object.hasOwn(homeTitles, kind) || button.disabled) return;
  const error = $("account-name-error");
  error.hidden = true;
  button.disabled = $("account-name-cancel").disabled = true;
  try {
    await saveAccountName(kind, accountNameFrom($("account-name-value")));
    if (dialog.open && dialog.dataset.kind === kind) {
      dialog.close();
      showAccountNameNotice("계좌 이름을 저장했습니다.");
    }
  } catch (e) {
    error.textContent = e.message;
    error.hidden = false;
  } finally {
    button.disabled = $("account-name-cancel").disabled = false;
  }
}

function availableAccountTypes() {
  if (window.browserDemoSetup?.addAdditionalAccount) {
    return Object.keys(homeTitles).map(kind => ({ kind }));
  }
  if (!LOGIN_ENABLED || window.accountProfiles?.activeId) return [];
  if (window.accountProfiles?.canAdd) return window.accountProfiles.kinds.map(kind => ({ kind }));
  const accounts = state.home?.accounts || [];
  return accounts.filter(account => !account.configured && savedAccountName(account.kind) === undefined);
}

function openAccountAdd() {
  const types = availableAccountTypes();
  if (!types.length) return;
  const select = $("account-add-kind");
  select.replaceChildren(...types.map(({ kind }) => h("option", { value: kind }, homeTitles[kind])));
  $("account-add-name").value = "";
  $("account-add-name").placeholder = homeTitles[select.value];
  $("account-add-error").hidden = true;
  $("account-add-dialog").showModal();
  select.focus();
}

async function submitAccountAdd(event) {
  event.preventDefault();
  const dialog = $("account-add-dialog");
  const kind = $("account-add-kind").value;
  const button = $("account-add-submit");
  const account = availableAccountTypes().find(item => item.kind === kind);
  if (!dialog.open || button.disabled || !account) return;
  const error = $("account-add-error");
  error.hidden = true;
  button.disabled = $("account-add-cancel").disabled = true;
  try {
    const name = accountNameFrom($("account-add-name"));
    const demoSetup = window.browserDemoSetup;
    if (demoSetup?.addAdditionalAccount) {
      location.assign(demoSetup.addAdditionalAccount(kind, name));
      return;
    }
    if (window.accountProfiles?.canAdd) {
      location.assign(await window.accountProfiles.create(kind, name));
      return;
    }
    await saveAccountName(kind, name);
    if (dialog.open) {
      dialog.close();
      location.hash = kind;
    }
  } catch (e) {
    error.textContent = e.message;
    error.hidden = false;
  } finally {
    button.disabled = $("account-add-cancel").disabled = false;
  }
}

function deletableAccount() {
  if (window.browserDemoSetup?.canDeleteDraft?.(state.view)) return { kind: state.view };
  const profiles = window.accountProfiles;
  if (!profiles?.activeId || profiles.activeKind !== state.view) return null;
  return profiles.list().find(account => account.id === profiles.activeId && account.can_delete) || null;
}

function openAccountDelete(event) {
  const pending = deletableAccount();
  if (!pending || event.currentTarget.disabled) return;
  $("account-delete-summary").textContent = `‘${accountDisplayName(pending.kind)}’ 계좌를 목록에서 삭제할까요?`;
  $("account-delete-error").hidden = true;
  $("account-delete-dialog").showModal();
}

async function submitAccountDelete(event) {
  event.preventDefault();
  const dialog = $("account-delete-dialog");
  const submit = $("account-delete-submit");
  const cancel = $("account-delete-cancel");
  if (!dialog.open || submit.disabled || !deletableAccount()) return;
  const error = $("account-delete-error");
  error.hidden = true;
  submit.disabled = cancel.disabled = true;
  try {
    const demoSetup = window.browserDemoSetup;
    if (demoSetup?.deleteDraft) {
      history.replaceState(null, "", demoSetup.deleteDraft(state.view));
      location.reload();
    } else {
      await api("POST", "/api/account-profile/delete", {});
      location.replace("/#home");
    }
  } catch (e) {
    error.textContent = e.message;
    error.hidden = false;
    submit.disabled = cancel.disabled = false;
  }
}

function canUnlinkAccount() {
  const demoSetup = window.browserDemoSetup;
  if (demoSetup?.isLinkedAccount) return demoSetup.isLinkedAccount(state.view);
  const profiles = window.accountProfiles;
  const info = state.connectionInfo;
  if (!profiles?.activeId && (!profiles?.canAdd || profiles.isBaseUnlinked(state.view))) return false;
  return info?.kind === state.view && Boolean(info.account);
}

function unlinkDisabled() {
  return $("account-unlink-submit").disabled || state.reconnecting
    || (state.view === "us" && (state.busy || state.loading || Boolean(state.execId)));
}

function openAccountUnlink() {
  if (!canUnlinkAccount() || unlinkDisabled()) return;
  const dialog = $("account-unlink-dialog");
  dialog.dataset.kind = state.view;
  $("account-unlink-summary").textContent = `‘${accountDisplayName(state.view)}’ 계좌의 연결을 해제할까요?`;
  if (window.browserDemoSetup) {
    $("account-unlink-detail").textContent = "계좌가 홈과 왼쪽 메뉴에서 사라집니다. 저장한 종목과 비중은 이 데모 탭에 보관됩니다.";
  }
  $("account-unlink-error").hidden = true;
  dialog.showModal();
}

async function submitAccountUnlink(event) {
  event.preventDefault();
  const dialog = $("account-unlink-dialog");
  const submit = $("account-unlink-submit");
  const cancel = $("account-unlink-cancel");
  const kind = dialog.dataset.kind;
  if (!dialog.open || submit.disabled || kind !== state.view || !canUnlinkAccount() || unlinkDisabled()) return;
  const error = $("account-unlink-error");
  error.hidden = true;
  submit.disabled = cancel.disabled = true;
  try {
    const demoSetup = window.browserDemoSetup;
    let home = "/#home";
    if (demoSetup?.removeLinkedAccount) {
      home = demoSetup.removeLinkedAccount(kind);
    } else {
      const result = await api("POST", "/api/account-unlink", { kind });
      if (!result.unlinked) throw new Error("계좌 연결 해제를 확인하지 못했습니다.");
    }
    history.replaceState(null, "", home);
    location.reload();
  } catch (e) {
    error.textContent = e.message;
    error.hidden = false;
    submit.disabled = cancel.disabled = false;
  }
}

const homeSymbols = { us: "US", domestic: "KR", pension: "연금", irp: "IRP", isa: "ISA" };
const homeStatus = { ok: "조회 완료", partial: "일부 조회", error: "조회 실패", unconfigured: "연결 전", connected: "연결됨" };
const homeAmount = (value, currency) => value == null || value === "" || !Number.isFinite(Number(value))
  ? "—" : currency === "USD" ? usd(value) : won(value);
const homeConvertedAmount = (value, currency, rate) => currency === "USD" && rate != null && value != null && value !== ""
  ? homeAmount(Number(value) * rate, "KRW") : homeAmount(value, currency);

async function loadHome(force = false) {
  if (state.homeLoading) return;
  state.homeLoading = true;
  $("home-refresh").disabled = true;
  $("home-refresh").textContent = "조회 중…";
  $("home-loading").hidden = !!state.home;
  $("home-error").hidden = true;
  $("home-meta").textContent = state.home
    ? `마지막 조회 ${dateTime(state.home.as_of)} · 새로 조회 중…` : "연결된 계좌를 조회하는 중…";
  if (window.accountProfiles?.canAdd) {
    $("account-add-open").hidden = false;
    loadAccountNavigation();
  }
  try {
    const data = await api("GET", "/api/overview");
    state.home = data;
    state.homeAt = Date.now();
    renderHome(data);
    loadHistory();
    document.dispatchEvent(new Event("account-overview-updated"));
  } catch (e) {
    state.homeAt = 0;
    $("home-error").textContent = `전체 계좌를 새로 조회하지 못했습니다. ${e.message}${state.home ? " 아래는 마지막으로 조회한 자료입니다." : " 전체 새로고침으로 다시 확인해 주세요."}`;
    $("home-error").hidden = false;
    $("home-meta").textContent = state.home
      ? `마지막 성공 조회 ${dateTime(state.home.as_of)} · 새로고침 실패` : "조회 실패 · 다시 확인해 주세요";
  } finally {
    state.homeLoading = false;
    $("home-loading").hidden = true;
    $("home-refresh").disabled = false;
    $("home-refresh").textContent = "↻ 전체 새로고침";
  }
}

function renderHomeAmounts(data) {
  const accounts = homeAccounts(data);
  const currencies = data.currency_totals || [];
  const rate = Number(data.exchange_rate?.krw_per_usd);
  const rateAvailable = Number.isFinite(rate) && rate > 0;
  const selected = state.homeCurrency;
  const converted = selected === "KRW" && rateAvailable ? rate : null;
  const combined = data.combined_total;
  const alternate = selected === "KRW" ? "USD" : "KRW";
  const nativeTotals = currencies.filter(total => total.total_value != null);
  const displayCurrency = combined?.[selected] != null ? selected : combined?.[alternate] != null ? alternate
    : nativeTotals.length === 1 ? nativeTotals[0].currency : selected;
  const displayTotal = combined?.[displayCurrency] ?? (nativeTotals.length === 1 ? nativeTotals[0].total_value : null);
  $("home-grand-value").textContent = homeAmount(displayTotal, displayCurrency);
  const otherCurrency = displayCurrency === "KRW" ? "USD" : "KRW";
  const partialTotal = combined?.partial || currencies.find(total => total.currency === displayCurrency)?.partial;
  $("home-grand-detail").textContent = combined?.[otherCurrency] != null
    ? `${homeAmount(combined[otherCurrency], otherCurrency)} 환산 · ${combined.partial ? "일부 금액 미확인" : "조회된 달러·원화 자산 합계"}`
    : displayTotal != null ? `${displayCurrency} 조회 자산 합계 · 환산값 미확인${partialTotal ? " · 일부 금액 미확인" : ""}` : "달러 자산과 원화 자산이 모두 확인되면 표시됩니다.";
  $("home-fx-rate").textContent = rateAvailable
    ? `1 USD = ${rate.toLocaleString("ko-KR", { maximumFractionDigits: 4 })}원 · ${data.exchange_rate.source} · ${dateTime(data.exchange_rate.as_of)} 조회`
    : "환율을 확인하지 못했습니다.";
  for (const currency of ["KRW", "USD"]) {
    const button = $("home-display-" + currency.toLowerCase());
    button.setAttribute("aria-pressed", String(currency === selected));
    button.classList.toggle("active", currency === selected);
  }
  if (state.view === "home") $("view-currency").textContent = converted ? "KRW" : "USD · KRW";
  const usdCashLabels = new Set(accounts.filter(a => a.currency === "USD" && a.cash_label).map(a => a.cash_label));
  $("home-totals").replaceChildren(...["USD", "KRW"].map(currency => {
    const total = currencies.find(item => item.currency === currency);
    const inKrw = currency === "USD" && converted != null;
    const formatAmount = value => homeConvertedAmount(value, currency, converted);
    const caption = !total || total.total_value == null ? "합계 확인 전" : total.partial ? "확인된 금액 합계 · 일부 금액 미확인" : "조회된 자산 합계";
    return h("section", { class: "card", "aria-label": `${currency} 조회 자산` },
      h("div", { class: "home-currency-head" },
        h("span", {}, currency === "USD" ? "달러 자산" : "원화 자산"), h("span", { class: "currency-chip" }, inKrw ? "KRW 환산" : currency)),
      h("div", { class: "home-total-value" }, formatAmount(total?.total_value)),
      h("p", { class: "home-total-caption" }, inKrw && total?.total_value != null ? `${homeAmount(total.total_value, "USD")} · ${caption}` : caption),
      h("dl", { class: "home-total-breakdown" },
        h("div", {}, h("dt", {}, "주식 평가액"), h("dd", {}, formatAmount(total?.holdings_value))),
        h("div", {}, h("dt", {}, currency === "USD" ? (usdCashLabels.size === 1 ? [...usdCashLabels][0] : "조회된 달러 현금") : "D+2 정산예수금"), h("dd", {}, formatAmount(total?.cash)))),
    );
  }));
  $("home-additional-note").hidden = !accounts.some(a => a.id);
  $("home-additional-note").textContent = Array.isArray(data.profile_accounts)
    ? "계좌별 수익률과 거래 결과는 각 계좌 화면에서 확인하세요. 홈의 자산 추이에는 기존 계좌의 기록이 표시됩니다."
    : "홈 합계에 표시되지 않은 계좌의 잔고는 각 계좌 화면에서 확인할 수 있습니다.";
  $("home-accounts").replaceChildren(...accounts.map(a => renderHomeAccount(a, converted)));
  if (typeof window.syncAccountOrder === "function") window.syncAccountOrder();
}

function selectHomeCurrency(currency) {
  state.homeCurrency = currency;
  if (!window.browserDemoSetup) {
    try { localStorage.setItem(homeCurrencyKey, currency); } catch { /* Display still works for this page. */ }
  }
  if (state.home) renderHomeAmounts(state.home);
}

function renderHome(data) {
  $("home-error").hidden = true;
  $("home-meta").textContent = `조회 ${dateTime(data.as_of)} · 한국시간`;
  const accounts = homeAccounts(data);
  const accountCount = accounts.length;
  const hasDemo = accounts.some(a => a.env === "demo");
  const hasMock = accounts.some(a => a.env === "mock");
  const canAdd = Boolean(availableAccountTypes().length);
  const loadingRegistry = Boolean(window.accountProfiles?.canAdd && !window.accountProfiles.navigationLoaded?.());
  $("home-data").hidden = accountCount === 0;
  $("home-empty-accounts").hidden = accountCount > 0 || loadingRegistry;
  $("home-empty-accounts").textContent = canAdd
    ? "등록된 계좌가 없습니다. + 계좌 추가를 눌러 첫 계좌를 등록해 주세요."
    : "등록된 계좌가 없습니다.";
  $("home-account-setup").hidden = LOGIN_ENABLED || hasDemo || Boolean(window.browserDemoSetup);
  $("account-add-open").hidden = !canAdd;
  if (!accountCount && !loadingRegistry) $("home-meta").textContent = "등록된 계좌 없음";
  if (hasDemo || hasMock) $("home-meta").textContent += hasDemo ? " · 데모 자료 포함" : " · 모의계좌 포함";
  renderHomeAmounts(data);
  const available = accounts.filter(a => a.status === "ok" || a.status === "partial").length;
  const pendingAccounts = accounts.filter(a => !a.configured).map(homeAccountName);
  const pending = pendingAccounts.length;
  const failed = accounts.filter(a => a.status === "error").length;
  const partial = accounts.filter(a => a.status === "partial").length;
  const details = [pending ? `연결 전 ${pending}개` : "", failed ? `조회 실패 ${failed}개` : ""].filter(Boolean).join(" · ");
  $("home-coverage").replaceChildren(
    h("div", { class: "home-coverage-number" }, String(available), h("span", {}, ` / ${accountCount}`)),
    h("p", { class: "home-coverage-description" }, `홈 조회 ${available}개 · 등록 계좌 ${accountCount}개${partial ? ` · 일부 조회 ${partial}개` : ""}`),
    h("p", { class: "home-coverage-pending" }, details || (accounts.some(a => a.status === "connected")
      ? "등록 계좌의 연결 상태를 확인했습니다." : "모든 화면을 조회했습니다.")),
  );
  $("home-connections").replaceChildren(...accounts.map(a => h("a", {
    href: a.id ? a.href : `#${a.kind}`, class: `home-connection ${a.status === "connected" ? "ok" : a.status}`,
    "data-account-id": a.id, "aria-label": `${homeAccountName(a)} ${homeStatus[a.status] || "확인 필요"}`,
  }, h("span", { class: "connection-dot", "aria-hidden": "true" }), !a.id && a.kind === "irp" && !savedAccountName(a.kind) ? "IRP" : homeAccountName(a))));
  window.syncAccountOrder?.();
  const issues = [];
  if (pending) issues.push(`연결 대기: ${pendingAccounts.join(" · ")}. 계좌를 연결하면 자산을 확인할 수 있습니다.`);
  if (failed || partial) issues.push("조회에 실패했거나 일부만 확인된 항목이 있습니다. 표시된 금액은 계좌별 상태와 함께 확인해 주세요.");
  $("home-notice").textContent = issues.join(" ");
  $("home-notice").hidden = !issues.length;
}

function visibleHomeAccounts(data) {
  return (data.accounts || []).filter(account => baseAccountVisible(account.kind));
}

function homeAccounts(data) {
  const metadata = new Map(listedAccounts().map(a => [a.id, a]));
  const profiles = Array.isArray(data.profile_accounts) ? data.profile_accounts.map(row => {
    const saved = metadata.get(row.id) || {};
    return {...saved, ...row, defaultName: row.default_name || row.defaultName || saved.defaultName};
  }) : [...metadata.values()];
  const scoped = profiles.map(a => ({...a, status: a.status || (a.configured ? "connected" : "unconfigured")}));
  return [...visibleHomeAccounts(data), ...scoped];
}

function homeAccountName(a) {
  return a.id ? a.name || a.defaultName || homeTitles[a.kind] : accountDisplayName(a.kind);
}

function renderHomeAccount(a, rate) {
  const ready = a.status === "ok" || a.status === "partial";
  const name = homeAccountName(a);
  const registered = Boolean(a.id) || savedAccountName(a.kind) !== undefined;
  const identity = [a.id || savedAccountName(a.kind) ? homeTitles[a.kind] : null, a.account || "한국투자증권"].filter(Boolean).join(" · ");
  const action = a.configured ? "상세 보기" : registered ? "API 연결" : "연결 안내";
  const t = ready ? a.totals : null;
  const env = a.env === "demo" ? "데모" : a.env === "mock" ? "모의" : a.env === "real" ? "실계좌" : null;
  const formatAmount = value => homeConvertedAmount(value, a.currency, rate);
  const details = ready
    ? h("dl", { class: "home-account-details" },
        h("div", {}, h("dt", {}, "보유 종목"), h("dd", {}, a.holding_count == null ? "—" : `${a.holding_count}개`)),
        h("div", {}, h("dt", {}, "주식 평가액"), h("dd", {}, formatAmount(t?.holdings_value))),
        h("div", {}, h("dt", {}, a.cash_label || "조회 현금"), h("dd", {}, formatAmount(t?.cash))),
        h("div", {}, h("dt", {}, "평가손익"), h("dd", { class: Number(t?.pnl) > 0 ? "buy" : Number(t?.pnl) < 0 ? "sell" : "" }, `${Number(t?.pnl) > 0 ? "+" : ""}${formatAmount(t?.pnl)}`)))
    : h("p", { class: "home-account-message" }, a.error || a.setup_message || (a.configured ? "계좌 화면에서 잔고를 확인할 수 있습니다." : "계좌를 연결하면 자산과 현황을 확인할 수 있습니다."));
  return h("article", { class: "card home-account-card", "data-kind": a.kind, "data-account-id": a.id },
    h("div", { class: "home-account-head" },
      h("span", { class: `home-account-icon ${a.kind}`, "aria-hidden": "true" }, homeSymbols[a.kind]),
      h("div", { class: "home-account-name" }, h("h3", {}, name), h("span", {}, identity)),
      h("span", { class: `home-state ${a.status}` }, homeStatus[a.status] || "확인 필요")),
    h("div", { class: `home-account-value ${ready ? "" : "unavailable"}` }, ready ? formatAmount(t?.total_value) : a.status === "connected" ? "계좌에서 확인" : a.configured ? "확인하지 못했어요" : "연결 후 표시됩니다"),
    details,
    ready && a.status === "partial" ? h("p", { class: "home-account-message" }, a.error || "일부 금액을 확인하지 못했습니다.") : null,
    ready ? h("p", { class: "home-account-time" }, `${env ? `${env} · ` : ""}${dateTime(a.as_of)} 조회${a.currency === "USD" && rate != null ? " · 원화 환산" : ""}`) : null,
    h("div", { class: "home-account-footer" },
      h("span", {}, !a.configured ? "계좌 연결 대기" : siteOrderKinds.has(a.kind) ? "리밸런싱 · 주문" : "리밸런싱 비교"),
      h("a", { class: a.configured ? "btn primary" : "btn", href: a.id ? a.href : `#${a.kind}`, "aria-label": `${name} ${action}` }, `${action} →`)),
  );
}

// ---------------------------------------------------------------- 자산 추이 (하루 한 번 기록, 조회 전용)

const SVG_NS = "http://www.w3.org/2000/svg";
function svg(tag, attrs, ...children) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs || {})) el.setAttribute(k, v);
  for (const c of children) if (c != null) el.append(c);
  return el;
}
const historyMoney = (value, currency) => value == null ? "—" : currency === "USD" ? usd(value) : won(value);
function signedMoney(value, currency) {
  if (value == null) return "—";
  const n = Number(value);
  return `${n > 0 ? "+" : n < 0 ? "−" : ""}${historyMoney(Math.abs(n), currency)}`;
}
const signClass = (value) => Number(value) > 0 ? "buy" : Number(value) < 0 ? "sell" : "";
const shortDate = (iso) => { const [, m, d] = iso.split("-"); return `${Number(m)}/${Number(d)}`; };

async function loadHistory() {
  try {
    state.history = await api("GET", "/api/history");
    renderHistory();
  } catch (e) {
    $("history-meta").textContent = `자산 기록을 불러오지 못했습니다. ${e.message}`;
    $("history-chart").hidden = true;
    $("history-periods").hidden = true;
    $("history-fx-note").hidden = true;
  }
}

function renderHistory() {
  const data = state.history;
  if (!data) return;
  const currencies = data.currencies || [];
  const fxNote = $("history-fx-note");
  fxNote.hidden = true;
  if (!data.enabled || !currencies.length) {
    $("history-tabs").replaceChildren();
    $("history-chart").hidden = true;
    $("history-periods").hidden = true;
    $("history-meta").textContent = data.enabled
      ? `아직 기록이 없습니다. 서버가 켜져 있으면 매일 ${data.record_time}(한국시간) 이후 하루 한 번 계좌별 평가액을 저장합니다.`
      : "이 서버에서는 자산 기록을 사용하지 않습니다.";
    return;
  }
  const labels = { KRW: "원화", USD: "달러" };
  const series = [
    ...(data.combined || []).map(c => ({ ...c, key: `combined-${c.currency}`, label: `총자산 · ${labels[c.currency]}`, combined: true })),
    ...currencies.map(c => ({ ...c, key: c.currency, label: `${labels[c.currency]} 자산` })),
  ];
  const current = series.find(c => c.key === state.historySeries) || series[0];
  state.historySeries = current.key;
  $("history-tabs").replaceChildren(...series.map(c => h("button", {
    type: "button", class: `history-tab ${c.key === current.key ? "active" : ""}`,
    "aria-pressed": c.key === current.key ? "true" : "false",
    onclick: () => { state.historySeries = c.key; renderHistory(); },
  }, c.label)));
  if (current.combined) {
    const skipped = data.record_count - current.series.length;
    const basis = current.series[0]?.exchange_rate?.source === "데모 환율" ? "데모 환율을 적용했습니다."
      : "자산과 함께 저장된 한투 환율을 적용합니다. 환율 저장 전의 기록은 한투 원·달러 종가를 적용하며, 휴장일은 직전 종가를 사용합니다.";
    fxNote.textContent = basis
      + (skipped ? ` 두 통화 기록 또는 환율을 확인할 수 없는 ${skipped}일은 빠졌습니다.` : "");
    fxNote.hidden = false;
  }
  const firstDate = current.series[0]?.date;
  const lastDate = current.series.at(-1)?.date;
  $("history-meta").textContent = current.combined && !firstDate ? "합산할 수 있는 기록을 아직 확인하지 못했습니다."
    : `${shortDate(firstDate)} ~ ${shortDate(lastDate)} · 기록 ${current.series.length}일 · 매일 ${data.record_time} 이후 하루 한 번 저장`;
  renderHistoryChart(current);
  $("history-periods").hidden = !current.periods.length;
  $("history-periods").replaceChildren(...current.periods.map(p => {
    if (!p.base_date) {
      return h("div", { class: "history-period empty" }, h("div", { class: "history-period-label" }, p.label),
        h("div", { class: "history-period-value" }, "—"), h("div", { class: "history-period-sub" }, "비교할 이전 기록 없음"));
    }
    const pctText = p.value_change_pct == null ? "" : ` (${rate(p.value_change_pct)})`;
    return h("div", { class: "history-period" },
      h("div", { class: "history-period-label" }, p.label, h("span", {}, `${shortDate(p.base_date)} 대비`)),
      h("div", { class: `history-period-value ${signClass(p.value_change)}` }, signedMoney(p.value_change, current.currency)),
      h("div", { class: "history-period-sub" }, `평가액${pctText}`),
      h("div", { class: `history-period-pnl ${signClass(p.pnl_change)}` }, `평가손익 ${signedMoney(p.pnl_change, current.currency)}`),
      p.excluded?.length ? h("div", { class: "history-period-sub" }, `시작일 기록이 없는 계좌 ${p.excluded.length}개 제외`) : null);
  }));
}

function renderHistoryChart(current) {
  const points = current.series.filter(p => p.total_value != null).map(p => ({ ...p, value: Number(p.total_value) }));
  const chart = $("history-chart");
  chart.hidden = false;
  if (points.length < 2) {
    chart.replaceChildren(h("p", { class: "history-chart-empty" }, "기록이 2일 이상 쌓이면 그래프가 표시됩니다."));
    return;
  }
  const W = 720, H = 190, top = 12, bottom = 8;
  const values = points.map(p => p.value);
  let min = Math.min(...values), max = Math.max(...values);
  if (max === min) { max += 1; min -= 1; }
  const pad = (max - min) * 0.08;
  min -= pad; max += pad;
  const x = (i) => (i / (points.length - 1)) * W;
  const y = (v) => top + (1 - (v - min) / (max - min)) * (H - top - bottom);
  const line = points.map((p, i) => `${i ? "L" : "M"}${x(i).toFixed(1)},${y(p.value).toFixed(1)}`).join(" ");
  const area = `${line} L${W},${H} L0,${H} Z`;
  const first = points[0], last = points[points.length - 1];
  const label = `${current.label} 평가액 추이, ${shortDate(first.date)} ${historyMoney(first.value, current.currency)}에서 ${shortDate(last.date)} ${historyMoney(last.value, current.currency)}`;
  const graphic = svg("svg", { viewBox: `0 0 ${W} ${H}`, preserveAspectRatio: "none", role: "img", "aria-label": label, class: "history-svg" },
    svg("path", { d: area, class: "history-area" }),
    svg("path", { d: line, class: "history-line", "vector-effect": "non-scaling-stroke" }),
    ...points.map((p, i) => svg("circle", { cx: x(i).toFixed(1), cy: y(p.value).toFixed(1), r: p.partial ? 3 : 6, class: p.partial ? "history-partial" : "history-hit" },
      svg("title", {}, [
        p.date, historyMoney(p.value, current.currency), p.partial ? "일부 계좌 기록 없음" : "",
        p.exchange_rate ? `1달러 = ${Number(p.exchange_rate.krw_per_usd).toLocaleString("ko-KR")}원 (${p.exchange_rate.source}${p.exchange_rate.date ? ` ${shortDate(p.exchange_rate.date)}` : ""})` : "",
      ].filter(Boolean).join(" · ")))));
  // replaceChildren는 null을 "null" 글자로 넣으므로 빈 항목을 걸러냅니다.
  chart.replaceChildren(...[
    h("div", { class: "history-axis" }, h("span", {}, historyMoney(max, current.currency)), h("span", {}, historyMoney(min, current.currency))),
    h("div", { class: "history-plot" }, graphic),
    h("div", { class: "history-dates" }, h("span", {}, shortDate(first.date)), h("span", {}, `${shortDate(last.date)} · ${historyMoney(last.value, current.currency)}`)),
    points.some(p => p.partial) ? h("p", { class: "history-chart-note" }, "작은 점은 일부 계좌를 조회하지 못한 날이라 합계가 실제보다 작을 수 있습니다.") : null,
  ].filter(Boolean));
}

function accountError(message) {
  $("account-error").textContent = message || "";
  $("account-error").hidden = !message;
}

const connectionFormId = kind => kind === "us" ? "us-connect" : "pension-connect";
const connectionAction = kind => `${homeTitles[kind] || ""} 계좌 연결`.trim();
const reconnectButtonIds = ["us-reconnect-open", "account-reconnect-open"];

function showReconnectNotice(message) {
  const notice = $("reconnect-notice");
  notice.textContent = message;
  notice.hidden = !message;
}

function updateReconnectActions() {
  const info = state.connectionInfo;
  const visible = info?.kind === state.view && info.can_reconnect;
  $("us-reconnect-open").hidden = !visible || state.view !== "us";
  $("account-reconnect-open").hidden = !visible || state.view === "us";
  $("us-reconnect-open").disabled = state.reconnecting || state.busy || state.loading || Boolean(state.execId);
  $("account-reconnect-open").disabled = state.reconnecting;
  const canUnlink = canUnlinkAccount();
  $("us-unlink-open").hidden = !canUnlink || state.view !== "us";
  $("account-unlink-open").hidden = !canUnlink || state.view === "us";
  $("us-unlink-open").disabled = $("account-unlink-open").disabled = unlinkDisabled();
}

async function loadReconnectInfo(kind) {
  const request = ++state.connectionRequest;
  state.connectionInfo = null;
  updateReconnectActions();
  if (kind === "home" || (!LOGIN_ENABLED && !window.browserDemoSetup)) return;
  try {
    const info = await api("GET", `/api/accounts/${kind}/connection`);
    if (request !== state.connectionRequest || state.view !== kind) return;
    state.connectionInfo = { ...info, kind };
    updateReconnectActions();
    if (info.account && !info.can_reconnect && info.reconnect_reason) showReconnectNotice(info.reconnect_reason);
    openPendingReconnect();
  } catch (_) {
    // This control can be unavailable independently of the balance request.
  }
}

function clearReconnectFields() {
  $("reconnect-key").value = "";
  $("reconnect-secret").value = "";
}

function dismissReconnect() {
  clearReconnectFields();
  if ($("reconnect-dialog").open) $("reconnect-dialog").close();
}

function openReconnect(event) {
  const info = state.connectionInfo;
  if (event.currentTarget.disabled || !info?.can_reconnect || info.kind !== state.view) return;
  showReconnectDialog(info);
}

function requestReconnectAfterBalanceFailure(kind, error) {
  if (error?.code !== "kis_credentials_invalid" || state.view !== kind) return;
  state.reconnectPrompt = { kind, message: error.message };
  openPendingReconnect();
}

function openPendingReconnect() {
  const prompt = state.reconnectPrompt;
  const info = state.connectionInfo;
  if (!prompt || prompt.kind !== state.view || info?.kind !== prompt.kind) return;
  state.reconnectPrompt = null;
  const trigger = $(info.kind === "us" ? "us-reconnect-open" : "account-reconnect-open");
  if (!info.can_reconnect || trigger.disabled || document.querySelector("dialog[open]")) return;
  showReconnectDialog(info, prompt.message);
}

function showReconnectDialog(info, reason = "") {
  const form = $("account-reconnect");
  clearReconnectFields();
  $("reconnect-error").hidden = true;
  $("reconnect-error").textContent = "";
  $("reconnect-trigger-message").textContent = reason;
  $("reconnect-trigger-message").hidden = !reason;
  $("reconnect-account").textContent = [accountDisplayName(info.kind), info.account].filter(Boolean).join(" · ");
  const shared = accountDisplayName(info.shared_with);
  $("reconnect-shared").textContent = shared ? `${shared}도 같은 API 키를 사용합니다.` : "";
  $("reconnect-shared").hidden = !shared;
  window.browserDemoSetup?.prepareReconnect?.(info.kind, form);
  $("reconnect-dialog").showModal();
  $("reconnect-key").focus();
}

function invalidateReconnectedAccounts(info) {
  const affected = [info.kind, info.shared_with].filter(Boolean);
  state.homeAt = 0;
  for (const kind of affected) {
    delete state.accounts[kind];
    delete state.accountReady[kind];
  }
  if (affected.includes("us")) {
    state.usStarted = false;
    state.planRequest++;
    state.plan = null;
    state.scopedUsCash = null;
    state.planAt = 0;
    state.dirty = true;
    state.loading = false;
    $("plan-view").hidden = true;
    updateActionBar();
  }
  return affected.includes(state.view);
}

async function reconnectAccount(event) {
  event.preventDefault();
  const info = state.connectionInfo;
  if (!$("reconnect-dialog").open || !info?.can_reconnect || info.kind !== state.view || state.reconnecting) return;
  const button = $(info.kind === "us" ? "us-reconnect-open" : "account-reconnect-open");
  if (button.disabled) return;
  const form = $("account-reconnect");
  const error = $("reconnect-error");
  const submit = $("reconnect-submit");
  const data = { app_key: $("reconnect-key").value, app_secret: $("reconnect-secret").value };
  state.reconnecting = true;
  updateReconnectActions();
  clearReconnectFields();
  error.hidden = true;
  submit.disabled = $("reconnect-cancel").disabled = true;
  submit.textContent = window.browserDemoSetup ? "가상 키 확인 중…" : "새 키 확인 중…";
  try {
    await api("POST", `/api/accounts/${info.kind}/reconnect`, data);
  } catch (e) {
    if (state.view === info.kind && $("reconnect-dialog").open) {
      error.textContent = e.message;
      error.hidden = false;
      window.browserDemoSetup?.prepareReconnect?.(info.kind, form);
      $("reconnect-key").focus();
    }
    return;
  } finally {
    state.reconnecting = false;
    submit.disabled = $("reconnect-cancel").disabled = false;
    submit.textContent = "새 키 확인하고 연결";
    updateReconnectActions();
  }

  dismissReconnect();
  if (!invalidateReconnectedAccounts(info)) return;
  const view = state.view;
  showReconnectNotice("API 키를 다시 연결했습니다.");
  if (view === "us") {
    state.usStarted = true;
    await boot();
  } else {
    window.krOrderUI?.invalidate();
    await loadAccount(view, true);
  }
}

function clearAccountConnection(kind) {
  const prefix = connectionFormId(kind);
  for (const field of ["name", "account", "key", "secret"]) $(`${prefix}-${field}`).value = "";
  $(`${prefix}-error`).hidden = true;
  $(`${prefix}-error`).textContent = "";
}

function showAccountConnection(kind, enabled) {
  const prefix = connectionFormId(kind);
  const form = $(prefix);
  const opening = enabled && form.hidden;
  form.hidden = !enabled;
  if (!enabled) return;
  if (opening) {
    const name = $(`${prefix}-name`);
    name.value = savedAccountName(kind) || "";
    name.dataset.initialName = name.value;
  }
  if (kind !== "us") {
    const products = {domestic: "01", pension: "22", irp: "29"};
    const account = $(`${prefix}-account`);
    account.setAttribute("pattern", `[0-9]{8}\\-?${products[kind] || "[0-9]{2}"}`);
    account.placeholder = `12345678-${products[kind] || "01"}`;
    $("pension-connect-env-field").hidden = kind !== "domestic";
    $(`${prefix}-submit`).textContent = connectionAction(kind);
  }
  window.browserDemoSetup?.prepareConnection?.(kind, form);
  $(`${prefix}-delete`).hidden = !deletableAccount();
}

async function connectAccount(event, kind) {
  event.preventDefault();
  const prefix = connectionFormId(kind);
  const button = $(`${prefix}-submit`);
  const remove = $(`${prefix}-delete`);
  if (state.view !== kind || $(prefix).hidden || button.disabled) return;
  const error = $(`${prefix}-error`);
  const nameField = $(`${prefix}-name`);
  let name;
  try { name = accountNameFrom(nameField); } catch (e) {
    error.textContent = e.message;
    error.hidden = false;
    nameField.focus();
    return;
  }
  const data = {
    account: $(`${prefix}-account`).value,
    app_key: $(`${prefix}-key`).value,
    app_secret: $(`${prefix}-secret`).value,
  };
  if (kind === "us" || kind === "domestic") data.env = $(`${prefix}-env`).value;
  $(`${prefix}-key`).value = $(`${prefix}-secret`).value = "";
  error.hidden = true;
  button.disabled = remove.disabled = true;
  button.textContent = window.browserDemoSetup ? "가상 계좌 확인 중…" : "한투 계좌 확인 중…";
  try {
    await api("POST", `/api/accounts/${kind}/connect`, data);
    remove.hidden = true;
    if (window.accountProfiles?.activeId) loadAccountNavigation();
    if (name !== (nameField.dataset.initialName || "")) {
      try { await saveAccountName(kind, name); } catch (e) {
        if (state.view === kind) showAccountNameNotice(`계좌를 연결했습니다. 이름을 다시 저장해 주세요. ${e.message}`, true);
      }
    }
    state.homeAt = 0;
    if (kind === "us") state.usStarted = false;
    else delete state.accounts[kind];
    if (state.view === kind) {
      clearAccountConnection(kind);
      loadReconnectInfo(kind);
      if (kind === "us") {
        state.usStarted = true;
        await boot();
      } else await loadAccount(kind, true);
    }
  } catch (e) {
    if (state.view === kind) {
      error.textContent = e.message;
      error.hidden = false;
    }
  } finally {
    button.disabled = remove.disabled = false;
    button.textContent = connectionAction(kind === "us" ? kind : state.view);
  }
}

async function loadAccount(kind, force = false) {
  if (!Object.hasOwn(accountTitles, kind)) return;
  const request = ++state.accountRequest;
  if (!force && state.accounts[kind] && Date.now() - (state.accounts[kind]._receivedAt || 0) < 5000) {
    state.accountReady[kind] = true;
    $("account-loading").hidden = true;
    $("account-refresh").disabled = false;
    accountError(null);
    renderAccount(state.accounts[kind]);
    return;
  }
  state.accountReady[kind] = false;
  $("account-data").hidden = true;
  $("account-empty").hidden = true;
  $("account-loading").hidden = false;
  $("account-refresh").disabled = true;
  $("account-meta").textContent = "";
  accountError(null);
  try {
    const data = await api("GET", `/api/accounts/${kind}`);
    if (request !== state.accountRequest) return;
    data._receivedAt = Date.now();
    state.accounts[kind] = data;
    state.accountReady[kind] = true;
    if (state.view === kind) renderAccount(data);
  } catch (e) {
    if (state.view === kind && request === state.accountRequest) {
      accountError(`잔고를 확인하지 못했습니다. ${e.message}`);
      $("account-data").hidden = true;
      $("account-empty").hidden = true;
      $("account-refresh").hidden = false;
      $("account-meta").textContent = "조회 실패 · 새로고침으로 다시 확인하세요";
      requestReconnectAfterBalanceFailure(kind, e);
    }
  } finally {
    if (state.view === kind && request === state.accountRequest) {
      $("account-loading").hidden = true;
      $("account-refresh").disabled = false;
    }
  }
}

function renderAccount(data) {
  if (state.view !== data.kind) return;
  renderAccountCapability(data.kind, data.read_only);
  window.krOrderUI?.connect(data);
  if (typeof window.renderIrpPlanner === "function") window.renderIrpPlanner(data);
  $("account").textContent = data.account || "";
  $("env-badge").hidden = false;
  $("env-badge").className = `badge ${data.env === "real" ? "real" : data.env === "demo" ? "demo" : "mock"}`;
  $("env-badge").textContent = !data.configured ? "연결 전" : data.env === "demo" ? "데모" : data.env === "real" ? "실계좌 조회" : "모의계좌 조회";
  $("account-data").hidden = !data.configured;
  $("account-empty").hidden = data.configured;
  $("account-refresh").hidden = !data.configured;
  showAccountConnection(data.kind, !data.configured && data.can_connect);
  if (!data.configured) {
    $("account-meta").textContent = "계좌 연결 전";
    $("account-empty-title").textContent = `한국투자증권 ${accountTitles[data.kind]} 계좌 연결 전`;
    $("account-empty-message").textContent = data.setup_message || "계좌 이전을 마친 뒤 한국투자증권 계좌를 연결해 주세요.";
    $("account-rows").replaceChildren();
    $("account-notes").replaceChildren();
    return;
  }
  $("account-meta").textContent = `조회 ${dateTime(data.as_of)} · 한국시간 · KRW 기준`;
  const t = data.totals;
  $("account-total").textContent = won(t.total_value);
  $("account-total-sub").textContent = "증권사에서 조회한 총평가금액";
  $("account-holdings").textContent = won(t.holdings_value);
  $("account-count").textContent = `보유 종목 ${data.holdings.length}개`;
  $("account-deposit").textContent = won(t.deposit);
  $("account-deposit-sub").textContent = "예수금과 주문가능금액은 서로 다릅니다";
  $("account-pnl").textContent = signedWon(t.pnl);
  $("account-pnl").className = `stat-value ${Number(t.pnl) > 0 ? "buy" : Number(t.pnl) < 0 ? "sell" : ""}`;
  $("account-return").textContent = `평가수익률 ${rate(t.pnl_pct)}`;
  $("account-cash-values").replaceChildren(...[["D+1 예수금", t.cash_d1], ["D+2 예수금", t.cash_d2], ["주문가능금액", t.orderable_cash]].map(([label, value]) => h("div", {}, h("dt", {}, label), h("dd", {}, won(value)))));
  $("holdings-description").textContent = "증권사 잔고 조회에 포함된 가격과 평가금액입니다.";
  $("account-rows").replaceChildren(...data.holdings.map((row) => h("tr", {},
    h("td", { class: "cell-primary", "data-label": "종목" }, h("span", { class: "sym" }, row.name), h("span", { class: "sym-label" }, row.symbol)),
    h("td", { class: "num", "data-label": "보유 수량" }, `${qty(row.qty)}주`),
    h("td", { class: "num", "data-label": "평균 매입가" }, won(row.avg_price)),
    h("td", { class: "num", "data-label": "현재가" }, won(row.price)),
    h("td", { class: "num cell-wide", "data-label": "평가금액" }, won(row.value)),
    h("td", { class: "num", "data-label": "평가손익" }, signedWon(row.pnl)),
    h("td", { class: "num", "data-label": "수익률" }, rate(row.pnl_pct)),
  )));
  $("account-no-holdings").hidden = data.holdings.length !== 0;
  $("account-notes").replaceChildren(...(data.notes || []).map(note => h("div", { class: "callout info" }, note)));
}

// ---------------------------------------------------------------- 비중 · 현금 편집

const US_TARGET_LIMIT = 30;
const US_TICKER = /^[A-Z][A-Z0-9]*(?:[.-][A-Z0-9]+)*$/i;

function ungroupAmount(value) {
  // Grouping separators belong to the integer part only.
  return String(value).replace(/^[+-]?[\d,]+/, whole => whole.replaceAll(",", ""));
}

function groupAmount(value) {
  return ungroupAmount(value).replace(/^[+-]?\d+(?=\.|$)/, whole =>
    whole.replace(/\B(?=(?:\d{3})+(?!\d))/g, ","));
}

function isAmount(value) {
  return /^\+?(?:\d+(?:\.\d*)?|\.\d+)(?:e[+-]?\d+)?$/i.test(value)
    && Number.isFinite(Number(value));
}

function formatAmountInput(input) {
  const previous = input.value;
  const formatted = groupAmount(previous);
  if (formatted === previous) return;
  const offset = previous.slice(0, input.selectionStart).replaceAll(",", "").length;
  input.value = formatted;
  let cursor = 0;
  for (let count = 0; cursor < formatted.length && count < offset; cursor++) {
    if (formatted[cursor] !== ",") count++;
  }
  input.setSelectionRange(cursor, cursor);
}

function cashValueInput(mode) {
  const input = $("cash-value");
  const type = mode === "percent" ? "number" : "text";
  if (input.type !== type) input.type = type;
  input.max = mode === "percent" ? "100" : "";
  return input;
}


function targetSymbols(preferences) {
  return preferences.symbols ?? Object.keys(preferences.weights);
}

function sameTargetOrder(left, right) {
  return left.length === right.length && left.every((symbol, i) => symbol === right[i]);
}

const usPlanNumbers = [
  ["fee_pct", "us-fee", "예상 매매 비용률", 1],
  ["band_pp", "us-band", "허용 비중 오차", 100],
  ["min_trade", "us-min-trade", "최소 거래금액", 1e12],
];
const usPlanChoices = [["unmanaged", "us-unmanaged", ""], ["price_mode", "us-order-price-mode", "current"]];
const usPlanFields = [...usPlanNumbers, ...usPlanChoices];

function preferencesOnly(p) {
  return {
    weights: { ...p.weights }, cash_usage: { ...p.cash_usage }, buy_limit: p.buy_limit ?? null,
    ...(p.symbols ? { symbols: [...p.symbols] } : {}),
    ...Object.fromEntries(usPlanFields.filter(([key]) => p[key] != null).map(([key]) => [key, p[key]])),
  };
}

function usWeightInputs() {
  return [...$("weight-inputs").querySelectorAll("input[data-symbol]")];
}

function targetEditorRow({ fieldLabel, fieldAttrs, nameAttrs, removeLabel, onRemove }) {
  return h("div", { class: "target-editor" },
    h("label", { class: "editor-field" }, h("span", {}, fieldLabel),
      h("input", { type: "text", class: "input", ...fieldAttrs })),
    h("label", { class: "editor-field" }, h("span", {}, "종목명"),
      h("input", { type: "text", class: "input", ...nameAttrs })),
    h("button", { type: "button", class: "btn small", "aria-label": removeLabel, onclick: onRemove }, "삭제"));
}

function setTargetEntry({ add, entry, symbol, name }, open) {
  $(entry).hidden = !open;
  $(add).setAttribute("aria-expanded", String(open));
  const input = $(symbol);
  if (open) {
    input.focus();
  } else {
    input.value = "";
    if (name) $(name).value = "";
  }
}

function setTargetStatus({ status, symbol }, message, invalid = false) {
  const result = $(status);
  result.textContent = message;
  result.classList.toggle("invalid", invalid);
  const input = $(symbol);
  if (invalid) input.setAttribute("aria-invalid", "true");
  else input.removeAttribute("aria-invalid");
}

const usTargetEntry = {
  add: "us-target-add", entry: "us-target-entry", symbol: "us-target-symbol", status: "us-target-status",
};

function targetStatus(message, invalid = false) {
  setTargetStatus(usTargetEntry, message, invalid);
}

function renderUsTarget(symbol, value) {
  const name = state.plan?.rows.find((row) => row.symbol === symbol)?.label;
  const id = `target-weight-${symbol}`;
  const card = h("div", { class: "weight-field" },
    h("label", { class: "weight-symbol", for: id }, symbol),
    h("span", { class: "weight-description" }, name || "목표 비중"),
    h("span", { class: "percent-input" },
      h("input", { id, type: "number", min: "0", max: "100", step: "any", inputmode: "decimal", value, "data-symbol": symbol, "aria-label": `${symbol} 목표 비중 (%)` }),
      h("span", { "aria-hidden": "true" }, "%")));
  const details = targetEditorRow({
    fieldLabel: "미국주식 티커",
    fieldAttrs: { readonly: true, value: symbol },
    nameAttrs: { readonly: true, value: name || "" },
    removeLabel: `${symbol} 목표 종목 삭제`,
    onRemove: () => {
      if (state.busy || state.loading || state.execId) return;
      card.remove();
      details.remove();
      targetStatus(`${symbol} 종목을 목표 목록에서 삭제했습니다.`);
      markEditorChanged();
      $(usTargetEntry.add).focus();
    },
  });
  return { card, details };
}

function addUsTarget() {
  if (!state.preferences || $(usTargetEntry.entry).hidden || state.busy || state.loading || state.execId) return;
  const input = $(usTargetEntry.symbol);
  const entered = input.value.trim();
  const symbol = entered.toUpperCase();
  const inputs = usWeightInputs();
  let error;
  if (entered.length > 15 || !US_TICKER.test(entered)) error = "미국주식 티커를 입력해 주세요. 예: QQQ";
  else if (inputs.some((weight) => weight.dataset.symbol === symbol)) error = `${symbol}은 이미 목표 종목에 있습니다.`;
  else if (inputs.length >= US_TARGET_LIMIT) error = `목표 종목은 최대 ${US_TARGET_LIMIT}개까지 추가할 수 있습니다.`;
  if (error) {
    targetStatus(error, true);
    input.focus();
    return;
  }
  const { card, details } = renderUsTarget(symbol, "0");
  $("weight-inputs").append(card);
  $("us-target-editors").append(details);
  setTargetEntry(usTargetEntry, false);
  targetStatus(`${symbol} 종목을 추가했습니다. 목표 비중을 입력하세요.`);
  markEditorChanged();
  card.querySelector("input").focus();
}

function setEditorTargets(preferences) {
  state.preferences = preferencesOnly(preferences);
  const rows = targetSymbols(preferences).map(symbol => renderUsTarget(symbol, preferences.weights[symbol]));
  $("weight-inputs").replaceChildren(...rows.map(row => row.card));
  $("us-target-editors").replaceChildren(...rows.map(row => row.details));
  setTargetEntry(usTargetEntry, false);
  targetStatus("");
}

function setEditorPreferences(preferences) {
  setEditorTargets(preferences);
  const { mode, value } = preferences.cash_usage;
  $("cash-mode").value = mode;
  cashValueInput(mode).value = mode === "percent" ? value : groupAmount(value);
  $("buy-limit").value = groupAmount(preferences.buy_limit ?? "");
  for (const [key, id] of usPlanNumbers) {
    const amount = preferences[key] ?? "";
    $(id).value = key === "min_trade" ? groupAmount(amount) : amount;
  }
  for (const [key, id, fallback] of usPlanChoices) $(id).value = preferences[key] ?? fallback;
  updateEditor();
}

function draftPreferences() {
  const weights = Object.create(null);
  const symbols = [];
  let sum = 0;
  for (const input of usWeightInputs()) {
    const symbol = input.dataset.symbol;
    const value = input.value.trim();
    if (!value || !Number.isFinite(Number(value)) || Number(value) < 0 || Number(value) > 100)
      throw new Error(`${symbol} 비중을 0~100%로 입력해 주세요.`);
    symbols.push(symbol);
    weights[symbol] = value;
    sum += Number(value);
  }
  if (!symbols.length) throw new Error("목표 종목을 한 개 이상 추가해 주세요.");
  if (sum > 100 + 1e-9) throw new Error(`비중 합계가 ${sum.toFixed(2)}%입니다. 100% 이하로 맞춰 주세요.`);
  const mode = $("cash-mode").value;
  const cash = $("cash-value").value.trim();
  const value = mode === "all" ? "0" : mode === "percent" ? cash : ungroupAmount(cash);
  if (!isAmount(value))
    throw new Error("사용할 현금을 0 이상으로 입력해 주세요.");
  if (mode === "percent" && Number(value) > 100) throw new Error("현금 사용 비율은 100% 이하여야 합니다.");
  if (mode === "simulation" && Number(value) > 1e12) throw new Error("입금 예정 금액은 1조 달러 이하여야 합니다.");
  const limit = ungroupAmount($("buy-limit").value.trim());
  if (limit && !isAmount(limit)) {
    throw new Error("총매수 한도를 0 이상으로 입력해 주세요.");
  }
  const available = state.plan?.account_cash ?? state.scopedUsCash;
  if (!(limit && Number(limit) === 0) && mode === "amount" && available != null && Number(value) > Number(available))
    throw new Error(`사용 금액은 조회한 현금 ${usd(available)} 이하여야 합니다.`);
  const baseline = state.preferences;
  const explicitSymbols = state.savedPreferences?.symbols || baseline?.symbols
    || (baseline && !sameTargetOrder(symbols, targetSymbols(baseline)));
  const options = {};
  for (const [key, id, label, max] of usPlanNumbers) {
    const amount = ungroupAmount($(id).value.trim());
    if (amount) {
      if (!isAmount(amount) || Number(amount) > max) throw new Error(`${label}: 0~${max.toLocaleString("ko-KR")} 범위로 입력해 주세요.`);
      options[key] = amount;
    } else if (state.savedPreferences?.[key] != null || baseline?.[key] != null) {
      options[key] = null;
    }
  }
  for (const [key, id, fallback] of usPlanChoices) {
    const option = $(id).value || fallback;
    if (key === "price_mode" || option !== fallback || state.savedPreferences?.[key] != null || baseline?.[key] != null) {
      options[key] = option || null;
    }
  }
  return { weights, cash_usage: { mode, value }, buy_limit: limit || null, ...(explicitSymbols ? { symbols } : {}), ...options };
}

function needsTargetComparison(draft) {
  const saved = state.savedPreferences || state.defaultPreferences || state.preferences;
  const symbols = targetSymbols(draft);
  if (!saved || sameTargetOrder(symbols, targetSymbols(saved))) return false;
  const compared = state.plan?.preferences;
  return !compared || !sameTargetOrder(symbols, targetSymbols(compared));
}

function updateEditor(message) {
  const locked = state.busy || state.loading || Boolean(state.execId);
  $("editor-fields").disabled = locked;
  $("editor-execution-link").hidden = !(state.busy || state.execId);
  $("no-sell").disabled = state.busy || state.loading;
  const mode = $("cash-mode").value;
  $("cash-value-field").hidden = mode === "all";
  $("cash-value-label").textContent = mode === "percent" ? "사용 비율 (%)" : mode === "simulation"
    ? "입금 예정 금액 (USD)" : "사용 금액 (USD)";
  const demo = (state.plan?.env || state.status?.env) === "demo";
  $("us-demo-ticker-help").hidden = !demo;
  const inputs = usWeightInputs();
  $(usTargetEntry.add).disabled = locked || !state.preferences || inputs.length >= US_TARGET_LIMIT;
  $("us-target-defaults").hidden = Boolean(window.accountProfiles?.activeId
    && (!state.defaultPreferences || !targetSymbols(state.defaultPreferences).length));
  $("us-target-defaults").disabled = locked || !state.defaultPreferences;
  const sum = inputs.reduce((total, input) => total + (Number(input.value) || 0), 0);
  $("weight-total").textContent = `${sum.toFixed(2)}%`;
  $("target-cash-weight").textContent = sum > 100 + 1e-9
    ? "합계 확인 필요" : `${Math.max(0, 100 - sum).toFixed(2)}%`;
  let draft;
  let error;
  try { draft = draftPreferences(); } catch (e) { error = e.message; }
  const compareTargetsFirst = draft && needsTargetComparison(draft);
  $("compare-preferences").disabled = locked || Boolean(error);
  $("save-preferences").disabled = locked || Boolean(error || compareTargetsFirst);
  const el = $("editor-message");
  el.classList.toggle("invalid", Boolean(error));
  el.textContent = message || error || (state.busy || state.execId ? "진행 중이거나 확인이 필요한 주문 기록이 있습니다. 아래 ‘실행 결과 보기’에서 상태를 확인해 주세요."
    : state.loading ? "잔고와 시세로 다시 비교하는 중…"
    : compareTargetsFirst ? "종목을 변경한 뒤 먼저 비교해 주세요."
    : state.dirty ? "설정이 바뀌었습니다. 다시 비교해야 이 설정으로 주문할 수 있습니다."
    : "비교 결과에 적용된 설정입니다. 저장하면 다음에 열 때도 사용합니다.");
  const available = state.plan?.account_cash ?? state.scopedUsCash;
  if (mode === "simulation") {
    $("cash-preview").textContent = draft
      ? `가상 입금 ${usd(draft.cash_usage.value)} · 비교 전용`
      : "입금 예정 금액으로 가상 비교합니다.";
  } else if (draft && ((draft.buy_limit != null && Number(draft.buy_limit) === 0)
      || (draft.cash_usage.mode !== "all" && Number(draft.cash_usage.value) === 0))) {
    $("cash-preview").textContent = "매도대금만 사용합니다.";
  } else if (available != null && draft) {
    const amount = draft.cash_usage.mode === "all" ? Number(available)
      : draft.cash_usage.mode === "amount" ? Math.floor((Number(draft.cash_usage.value) + 1e-10) * 100) / 100
      : Math.floor((Number(available) * Number(draft.cash_usage.value) / 100 + 1e-10) * 100) / 100;
    $("cash-preview").textContent = `조회 현금 ${usd(available)} · 사용할 한도 ${usd(amount)} · 별도 보유 ${usd(Number(available) - amount)}`;
  } else {
    $("cash-preview").textContent = "사용 한도는 다시 비교할 때 조회한 현금으로 확정합니다.";
  }
}

function markEditorChanged() {
  state.dirty = true;
  state.planAt = 0;
  $("confirm-go").disabled = true;
  updateEditor();
  updateActionBar();
}

async function initializePreferences() {
  let preferences;
  try {
    preferences = await api("GET", "/api/preferences");
  } catch (e) {
    if (!e.data?.defaults) throw e;
    preferences = { ...e.data.defaults, defaults: e.data.defaults };
    showAlert(`${e.message} 초기 설정을 불러왔습니다. 원하는 값을 저장해 복구할 수 있습니다.`);
  }
  state.savedPreferences = preferencesOnly(preferences);
  state.defaultPreferences = preferences.defaults;
  setEditorPreferences(preferences);
  $("plan-view").hidden = false;
}

async function savePreferences() {
  if (state.busy || state.loading || state.execId) return;
  let draft;
  try { draft = draftPreferences(); } catch (e) { updateEditor(e.message); return; }
  if (needsTargetComparison(draft)) { updateEditor(); return; }
  state.loading = true;
  state.dirty = true;
  state.planAt = 0;
  let saveMessage;
  updateEditor("설정을 저장하는 중…");
  updateActionBar();
  try {
    const saved = await api("POST", "/api/preferences", draft);
    state.savedPreferences = preferencesOnly(saved);
    state.loading = false;
    await loadPlan();
    saveMessage = state.planAt
      ? "설정을 저장하고 다시 비교했습니다."
      : "설정은 저장했습니다. 비교 오류를 확인해 주세요.";
  } catch (e) {
    showAlert(e.message);
    if (e.data?.execution) restoreExecution(e.data.execution);
  } finally {
    state.loading = false;
    updateEditor(saveMessage);
    updateActionBar();
  }
}

const ENV = {
  real: { badge: "실전투자", banner: (a) => `실전투자 계좌 ${a} · 실제 돈으로 주문됩니다.` },
  mock: { badge: "모의투자", banner: (a) => `모의투자 계좌 ${a} · 모의 주문입니다.` },
  demo: { badge: "데모", banner: () => "데모 계좌 · 가짜 데이터라서 실제 주문은 나가지 않습니다." },
};

function renderHeader(env, account, marketNote) {
  if (state.view !== "us") return;
  const badge = $("env-badge");
  if (env) {
    badge.textContent = ENV[env].badge;
    badge.className = `badge ${env}`;
    badge.hidden = false;
    $("account").textContent = env === "demo" ? "" : account || "";
  }
  const m = $("market");
  m.hidden = false;
  m.className = `market ${marketNote ? "closed" : "open"}`;
  $("market-text").textContent = marketNote ? "정규장 시간 외" : "정규장 시간대 · 휴장일 별도 확인";
  m.title = marketNote || "뉴욕 09:30~16:00 (휴장일은 판단하지 않습니다)";
}

// ---------------------------------------------------------------- 시작

async function boot() {
  showAlert(null);
  setLoading("계좌를 불러오는 중…");
  $("setup").hidden = true;
  showAccountConnection("us", false);
  try {
    const s = await api("GET", "/api/status");
    state.status = s;
    renderHeader(s.env, s.account, s.market_note);
    renderAccountHeading();
    if (s.setup_error) {
      setLoading(null);
      $("setup-error").textContent = s.setup_error;
      if (window.accountProfiles?.activeId) {
        $("us-legacy-setup-steps").hidden = true;
        $("us-legacy-setup-help").hidden = true;
      }
      $("setup").hidden = false;
      showAccountConnection("us", s.can_connect);
      return;
    }
    if (s.targets_error) {
      setLoading(null);
      showAlert(`${s.targets_file} 오류: ${s.targets_error}`);
      return;
    }
    await initializePreferences();
    if (window.accountProfiles?.activeId && !usWeightInputs().length) $("us-advanced").open = true;
    if (s.active_execution) {
      restoreExecution(s.active_execution);
      setLoading(null);
      loadOrders();
      return;
    }
    await loadPlan();
    loadOrders();
  } catch (e) {
    setLoading(null);
    showAlert(e.message);
  }
}

// ---------------------------------------------------------------- 계획

async function loadScopedUsBalance() {
  const request = ++state.planRequest;
  state.loading = true;
  state.plan = null;
  state.planAt = 0;
  state.dirty = true;
  state.scopedUsCash = null;
  $("us-plan-stats").hidden = true;
  $("comparison").hidden = true;
  $("order-plan").hidden = true;
  $("scope-us-balance").hidden = true;
  $("notices").replaceChildren();
  $("refresh").disabled = true;
  showAlert(null);
  setLoading("계좌 잔고를 조회하는 중…");
  updateEditor();
  updateActionBar();
  let balanceError;
  try {
    const balance = await api("GET", "/api/account-balance");
    if (request !== state.planRequest) return;
    state.scopedUsCash = balance.cash;
    $("scope-us-balance").textContent = `총 자산 ${usd(balance.total_value)} · 보유 종목 ${balance.holding_count}개 ${usd(balance.holdings_value)} · 현금 ${usd(balance.cash)}`;
    $("scope-us-balance").hidden = false;
  } catch (e) {
    if (request !== state.planRequest) return;
    showAlert(e.message);
    balanceError = e;
  } finally {
    if (request === state.planRequest) {
      state.loading = false;
      setLoading(null);
      $("refresh").disabled = state.busy;
      $("refresh").textContent = "잔고 다시 조회";
      updateEditor();
      updateActionBar();
      requestReconnectAfterBalanceFailure("us", balanceError);
    }
  }
}

async function loadPlan() {
  if (state.busy || state.loading) return;
  if (window.accountProfiles?.activeKind === "us" && !state.execId && !usWeightInputs().length) {
    await loadScopedUsBalance();
    return;
  }
  let draft;
  try { draft = draftPreferences(); } catch (e) { updateEditor(e.message); return; }
  state.loading = true;
  const request = ++state.planRequest;
  updateEditor("잔고와 시세로 다시 비교하는 중…");
  updateActionBar();
  showAlert(null);
  setLoading(state.plan ? null : "잔고와 시세를 조회하고 계산하는 중…");
  const btn = $("refresh");
  btn.disabled = true;
  btn.textContent = "계산 중…";
  let balanceError;
  try {
    const p = await api("POST", "/api/plan", { no_sell: $("no-sell").checked, ...draft });
    if (request !== state.planRequest) return;
    state.plan = p;
    state.dirty = false;
    state.planAt = Date.now();
    $("exec").hidden = true;
    renderHeader(p.env, p.account, p.market_note);
    renderPlan(p);
  } catch (e) {
    if (request !== state.planRequest) return;
    state.planAt = 0;
    showAlert(e.message);
    balanceError = e;
    if (e.data?.execution) restoreExecution(e.data.execution);
  } finally {
    if (request === state.planRequest) {
      state.loading = false;
      setLoading(null);
      btn.disabled = state.busy;
      btn.textContent = "다시 계산";
      updateEditor();
      updateActionBar();
      requestReconnectAfterBalanceFailure("us", balanceError);
    }
  }
}

function renderPlan(p) {
  $("plan-view").hidden = false;
  if (window.accountProfiles?.activeId) {
    $("us-plan-stats").hidden = false;
    $("comparison").hidden = false;
    $("order-plan").hidden = false;
    $("scope-us-balance").hidden = true;
  }
  $("no-sell").checked = !p.allow_sell;
  $("plan-meta").textContent = state.execId
    ? "확인한 계획의 주문 진행 상황을 보여드립니다."
    : `${p.simulation ? "입금 예정 금액을 가정한 비교 · " : ""}조회 ${dateTime(state.planAt)} · 한국시간 · USD 기준`;

  $("stat-total").textContent = usd(p.total_value);
  $("stat-total-sub").textContent = Number(p.reserved_cash) > 0 ? `별도 보유 현금 ${usd(p.reserved_cash)} 제외` : "목표 종목 평가액 + 사용할 현금";
  $("stat-cash").textContent = usd(p.account_cash ?? p.cash);
  const cashBasis = p.sale_proceeds_only ? "매도대금만 사용"
    : p.simulation ? `가정 현금 ${usd(p.cash)}` : `현재 현금 사용 한도 ${usd(p.cash)}`;
  $("stat-cash-sub").textContent = `${cashBasis} · 거래 후 총현금 예상 ${usd(p.account_est_cash_after ?? p.est_cash_after)}`;
  if (p.preferences) setEditorPreferences(p.preferences);
  setStat("sell", p.sell_amount, p.sell_count, p.allow_sell ? null : "매도 제외 모드");
  setStat("buy", p.buy_amount, p.buy_count);

  renderRows(p);
  renderComparison(p);
  renderNotices(p);
  renderSettings(p.settings, p.price_mode);
  updateActionBar();
}

function renderComparison(p) {
  const rows = p.rows.map((r) => ({
    symbol: r.symbol, label: r.label, current: r.current_weight, target: r.target_weight, after: r.post_weight,
  }));
  rows.push({ symbol: "USD", label: "대상 내 현금", current: p.cash_weight, target: p.cash_target_weight, after: p.est_cash_after_weight });
  renderAllocationRows(rows, $("allocation-chart"));
  const before = Math.max(...rows.map((r) => Math.abs(r.current - r.target)));
  const after = Math.max(...rows.map((r) => Math.abs(r.after - r.target)));
  $("drift-before").textContent = `${(before * 100).toFixed(2)}%p`;
  $("drift-after").textContent = `${(after * 100).toFixed(2)}%p`;
  $("estimated-fees").textContent = usd((p.buy_amount + p.sell_amount) * p.settings.fee_rate);
  $("trade-count").textContent = `${p.buy_count + p.sell_count}종목`;
}

function renderAllocationRows(rows, container) {
  const scale = Math.max(0.01, ...rows.flatMap((r) => [r.current, r.target, r.after]));
  container.replaceChildren(...rows.map((r) => h(
    "div", { class: "allocation-row" },
    h("div", { class: "allocation-label" },
      h("span", { class: "allocation-symbol" }, r.symbol),
      h("span", { class: "allocation-name" }, r.label)),
    h("div", { class: "allocation-series" },
      ...[["current", "현재"], ["target", "목표"], ["after", "예상"]].map(([key, label]) => h(
        "div", { class: "allocation-series-row", "aria-label": `${r.symbol} ${label} 비중 ${pct(r[key])}` },
        h("span", { class: "series-label" }, label),
        h("div", { class: "allocation-track", "aria-hidden": "true" },
          h("span", { class: `allocation-fill ${key}`, style: { width: `${Math.max(0, r[key]) / scale * 100}%` } })),
        h("span", { class: "allocation-value" }, pct(r[key])),
      )),
    ),
  )));
}

function setStat(kind, amount, count, override) {
  const v = $(`stat-${kind}`);
  v.textContent = count ? usd(amount) : "없음";
  v.className = `stat-value ${count ? kind : "zero"}`;
  $(`stat-${kind}-sub`).textContent = override || (count ? `${count}건 · 지정가 기준` : "거래할 종목 없음");
}

function renderRows(p) {
  renderOrderRows(p.rows, $("plan-rows"), usd);
  renderBuyExclusions("plan-excluded-buys", p.excluded_buys);
}

function buyExclusionText(rows) {
  return rows?.length ? `매수 제외 ${rows.map(row => `${row.symbol} ${qty(row.qty)}주`).join(" · ")}` : "";
}

function renderBuyExclusions(id, rows) {
  const note = $(id);
  const text = buyExclusionText(rows);
  note.textContent = text ? `예상 ${text}` : "";
  note.hidden = !text;
}

function renderOrderRows(rows, body, money) {
  const scale = Math.max(0.1, ...rows.flatMap((r) => [r.current_weight, r.target_weight, r.post_weight])) * 1.12;
  const w = (x) => `${Math.min(100, (x / scale) * 100)}%`;
  body.replaceChildren(
    ...rows.map((r) => {
      const drift = r.current_weight - r.target_weight;
      const postDrift = r.post_weight - r.target_weight;
      const trade =
        r.trade_qty > 0
          ? h("span", { class: "tag buy" }, `매수 ${qty(r.trade_qty)}`)
          : r.trade_qty < 0
            ? h("span", { class: "tag sell" }, `매도 ${qty(-r.trade_qty)}`)
            : h("span", { class: "faint" }, "—");
      return h(
        "tr",
        {},
        h("td", { class: "cell-primary", "data-label": "종목" }, h("span", { class: "sym" }, r.symbol), r.label ? h("span", { class: "sym-label" }, r.label) : null),
        h("td", { class: "num", "data-label": "현재가" }, money(r.price)),
        h("td", { class: "num", "data-label": "보유 수량" }, `${qty(r.qty)}주`, h("span", { class: "sym-label" }, `목표 ${qty(r.target_qty)}주`)),
        h(
          "td",
          { class: "weight-col cell-wide", "data-label": "현재 / 목표 비중" },
          h(
            "div",
            { class: "wbar", title: `현재 ${pct(r.current_weight)} · 목표 ${pct(r.target_weight)}` },
            h("div", { class: "wbar-fill", style: { width: w(r.current_weight) } }),
            h("div", { class: "wbar-target", style: { left: w(r.target_weight) } }),
          ),
          h(
            "div",
            { class: "wtext" },
            h("span", {}, pct(r.current_weight)),
            h("span", { class: "muted" }, `목표 ${pct(r.target_weight)}`),
            h("span", { class: `delta ${deltaClass(-drift)}` }, pp(drift)),
          ),
        ),
        h("td", { "data-label": "주문 수량" }, trade, r.note ? h("span", { class: "row-note" }, r.note) : null),
        h("td", { class: "num", "data-label": r.limit_price_label || "주문 지정가" }, r.trade_qty && r.limit_price != null ? money(r.limit_price) : "—"),
        h("td", { class: "num", "data-label": "예상 거래금액" }, r.trade_qty ? money(r.trade_amount) : ""),
        h(
          "td",
          { class: "num cell-wide", "data-label": "거래 후 비중" },
          h("div", {}, pct(r.post_weight)),
          h("div", { class: "small faint" }, `${qty(r.qty + r.trade_qty)}주 · ${pp(postDrift)}`),
        ),
      );
    }),
  );
}

// 목표보다 적으면(사야 하면) 빨강, 많으면(팔아야 하면) 파랑
function deltaClass(x) {
  if (Math.abs(x) < 0.00005) return "zero";
  return x > 0 ? "up" : "down";
}

function renderNotices(p) {
  const items = [];
  if (p.blocking_orders?.length) {
    items.push(
      h(
        "div",
        { class: "callout danger" },
        h("div", { class: "callout-title" }, "리밸런싱 대상 종목에 미체결 주문이 있어서 주문할 수 없습니다."),
        h("div", {}, "중복 주문을 막기 위해서입니다. HTS/MTS에서 정리한 뒤 다시 계산하세요."),
        ordersTable(p.blocking_orders),
      ),
    );
  }
  if (p.market_note) items.push(h("div", { class: "callout warn" }, p.market_note));
  for (const w of p.warnings) items.push(h("div", { class: "callout warn" }, w));
  if (p.ignored.length) {
    const list = p.ignored.map((x) => `${x.symbol} ${qty(x.qty)}주 (${usd(x.value)})`).join(", ");
    const how =
      p.settings.unmanaged === "ignore"
        ? "현재 목표 목록에 없어 계산과 주문에서 제외했습니다."
        : "";
    items.push(h("div", { class: "callout info" }, h("b", {}, "목표에 없는 보유 종목: "), list, ". ", how));
  }
  if (p.cash_note) items.push(h("div", { class: "callout info" }, h("b", {}, "현금: "), p.cash_note));
  $("notices").replaceChildren(...items);
}

function orderPriceLabel(mode, offset) {
  if (mode === "best") return "상대 1호가 지정가";
  if (mode === "current") return "현재가 지정가";
  return `현재가 ±${offset}% 지정가`;
}

function renderSettings(s, priceMode) {
  const parts = [
    orderPriceLabel(priceMode, s.limit_offset_pct),
    `예상 수수료 ${(s.fee_rate * 100).toFixed(2)}%`,
    s.band_pct ? `허용 범위 ${s.band_pct}%p` : null,
    s.min_trade_usd ? `최소 거래 ${usd(s.min_trade_usd)}` : null,
    s.cash_buffer_usd ? `남길 현금 ${usd(s.cash_buffer_usd)}` : null,
    `현금 기준 ${s.cash_source === "usd" ? "USD만" : "USD + 원화 환전분"}`,
  ].filter(Boolean);
  $("settings-note").textContent = `${parts.join(" · ")} · 목표 비중과 사용할 현금은 위 설정에서 바꿀 수 있습니다.`;
}

function planAgeSeconds() {
  return (Date.now() - state.planAt) / 1000;
}

function updateActionBar() {
  updateReconnectActions();
  const p = state.plan;
  const bar = $("action-bar");
  const btn = $("execute");
  if (!p || p.simulation || state.busy || state.execId || state.loading) {
    bar.hidden = true;
    btn.disabled = true;
    return;
  }
  bar.hidden = false;
  const left = Math.max(0, Math.floor(p.ttl_seconds - planAgeSeconds()));
  btn.classList.toggle("danger", p.env === "real");
  btn.classList.toggle("primary", p.env !== "real");

  if (state.dirty) {
    $("action-title").textContent = "편집한 설정으로 다시 비교해 주세요.";
    $("action-sub").textContent = "현재 비교표는 이전 설정의 결과입니다. 입력을 바꾼 뒤에는 바로 주문할 수 없습니다.";
    btn.disabled = true;
    return;
  }

  if (!p.has_trades) {
    $("action-title").textContent = "현재 조건에서 주문할 내역이 없습니다.";
    $("action-sub").textContent = "";
    btn.disabled = true;
    return;
  }
  $("action-title").textContent = [
    p.sell_count ? `매도 ${p.sell_count}건` : null,
    p.buy_count ? `매수 ${p.buy_count}건` : null,
  ]
    .filter(Boolean)
    .join(" · ") + "을 지정가로 주문합니다";

  if (p.blocking_orders?.length) {
    $("action-sub").textContent = "미체결 주문을 정리한 뒤 다시 계산하세요.";
    btn.disabled = true;
  } else if (left <= 0) {
    $("action-sub").textContent = "계산한 지 5분이 지났습니다. 시세가 바뀌었을 수 있으니 다시 계산하세요.";
    btn.disabled = true;
  } else {
    const m = Math.floor(left / 60);
    const s = String(left % 60).padStart(2, "0");
    $("action-sub").textContent = `이 계획으로 ${m}:${s} 안에 주문할 수 있습니다.`;
    btn.disabled = false;
  }
}

// ---------------------------------------------------------------- 미체결 주문

function ordersTable(orders, money = usd, management = null) {
  const headers = ["주문번호", "구분", "종목", "주문", "체결", "미체결", "주문가"];
  if (management) headers.push("주문 관리");
  return h(
    "div",
    { class: "table-wrap" },
    h(
      "table",
      { class: "grid compact responsive-grid" },
      h(
        "thead",
        {},
        h(
          "tr",
          {},
          headers.map((t, i) =>
            h("th", { class: i >= 3 ? "num" : null }, t),
          ),
        ),
      ),
      h(
        "tbody",
        {},
        orders.map((o) =>
          h(
            "tr",
            {},
            h("td", { "data-label": "주문번호" }, o.order_no),
            h("td", { "data-label": "구분" }, h("span", { class: `tag ${o.side}` }, sideText(o.side))),
            h("td", { class: "sym cell-primary", "data-label": "종목" }, o.symbol),
            h("td", { class: "num", "data-label": "주문 수량" }, qty(o.qty)),
            h("td", { class: "num", "data-label": "체결 수량" }, qty(o.filled_qty)),
            h("td", { class: "num", "data-label": "미체결 수량" }, qty(o.remaining_qty)),
            h("td", { class: "num", "data-label": "주문가" }, money(o.price)),
            management ? h("td", { class: "cell-wide", "data-label": "주문 관리" },
              h("div", { class: "open-order-actions" },
                Number(o.price) > 0 ? h("button", { type: "button", class: "btn small", "aria-label": `${o.symbol} 가격 정정`,
                  onclick: () => openOrderChange(management, o, "amend", money) }, "가격 정정") : null,
                h("button", { type: "button", class: "btn small", "aria-label": `${o.symbol} 잔량 취소`,
                  onclick: () => openOrderChange(management, o, "cancel", money) }, "잔량 취소"),
              )) : null,
          ),
        ),
      ),
    ),
  );
}

let orderChangeSession = 0;

function openOrderChange(management, order, action, money) {
  const session = ++orderChangeSession;
  const dialog = $("order-change-dialog");
  const price = $("order-change-price");
  const submit = $("order-change-submit");
  const close = $("order-change-close");
  const status = $("order-change-status");
  const estimate = $("order-change-estimate");
  const quick = $("order-change-quick");
  const best = $("order-change-best");
  const marketButton = $("order-change-market");
  const book = $("order-change-book");
  const amend = action === "amend";
  const label = amend ? "가격 정정" : "잔량 취소";
  const route = `/api/${management.kind}/orders/change`;
  const ref = { order_no: order.order_no, symbol: order.symbol, date: order.date };
  let busy = false;
  let finished = false;
  let market = false;
  let quote = null;
  $("order-change-title").textContent = label;
  $("order-change-details").textContent = `${management.account} · ${order.name || order.symbol} · ${sideText(order.side)} 미체결 ${qty(order.remaining_qty)}주`;
  $("order-change-original-price").textContent = `주문번호 ${order.order_no} · 기존 주문가 ${money(order.price)}`;
  $("order-change-price-field").hidden = !amend;
  quick.hidden = book.hidden = !amend;
  marketButton.hidden = management.kind === "us";
  marketButton.setAttribute("aria-pressed", "false");
  best.disabled = true;
  best.textContent = "상대 1호가";
  book.textContent = amend ? "현재 호가를 확인하는 중…" : "";
  price.value = amend ? String(order.price) : "";
  status.textContent = "";
  status.className = "small";
  close.disabled = false;
  close.onclick = () => dialog.close();
  dialog.oncancel = event => { if (busy) event.preventDefault(); };
  const validPrice = () => !amend || market || (Number(price.value) > 0 && Number(price.value) !== Number(order.price));
  const sync = () => {
    const locked = busy || finished;
    submit.textContent = market ? "시장가 정정 접수" : `${label} 접수`;
    submit.disabled = locked || !validPrice();
    price.disabled = locked || market;
    best.disabled = locked || !quote;
    marketButton.disabled = locked;
    marketButton.setAttribute("aria-pressed", String(market));
    estimate.hidden = !amend || !validPrice();
    if (market) {
      estimate.textContent = `남은 ${qty(order.remaining_qty)}주를 시장가로 바꿉니다. 바로 체결되며 체결가는 그때의 호가에 따라 달라집니다.`;
    } else if (!estimate.hidden) {
      const value = Number(price.value);
      const crosses = quote && (order.side === "sell" ? value <= Number(quote.price) : value >= Number(quote.price));
      const short = crosses && Number(quote.qty_at_price) < Number(order.remaining_qty);
      estimate.textContent = `정정 후 잔량 주문금액 ${money(value * Number(order.remaining_qty))} · 수수료 제외` +
        (crosses ? ` · 상대 호가에 닿아 바로 체결될 수 있는 가격입니다${short ? ` (1호가 잔량 ${qty(quote.qty_at_price)}주라 일부는 남을 수 있음)` : ""}` : "");
    }
  };
  price.oninput = sync;
  best.onclick = () => {
    if (!quote) return;
    market = false;
    price.value = quote.price;
    sync();
  };
  marketButton.onclick = () => {
    market = !market;
    sync();
  };
  submit.onclick = async () => {
    if (busy || finished || !validPrice()) return;
    busy = true;
    close.disabled = true;
    sync();
    status.textContent = "한투에서 현재 잔량을 확인하는 중…";
    let submitting = false;
    try {
      const { ticket_id } = await api("POST", `${route}/prepare`, {
        action: market ? "market" : action, ...ref,
        remaining_qty: order.remaining_qty, old_price: order.price, ...(amend && !market ? { price: price.value } : {}),
      });
      submitting = true;
      const result = await api("POST", `${route}/execute`, { ticket_id, confirm: true });
      finished = result.state !== "rejected";
      status.textContent = result.message;
      status.className = result.state === "accepted" ? "callout info" : "callout warn";
    } catch (error) {
      finished = submitting && (!error.status || error.status >= 500);
      status.textContent = finished ? "접수 여부를 확인하지 못했습니다. 미체결 목록과 주문 내역을 확인해 주세요." : error.message;
      status.className = "callout warn";
    } finally {
      busy = false;
      close.disabled = false;
      sync();
      management.refresh();
    }
  };
  sync();
  dialog.showModal();
  if (amend) {
    price.focus();
    api("POST", `${route}/quote`, ref).then(result => {
      if (session !== orderChangeSession || !dialog.open || finished) return;
      quote = result;
      const level = (name, side) => side ? `${name} ${money(side.price)} (${qty(side.qty)}주)` : `${name} 없음`;
      book.textContent = `${level("매수 1호가", result.bid)} · ${level("매도 1호가", result.ask)}`;
      best.textContent = `상대 1호가 ${money(result.price)}`;
      sync();
    }).catch(error => {
      if (session === orderChangeSession && dialog.open) book.textContent = `호가를 확인하지 못했습니다: ${error.message}`;
    });
  }
}

async function loadOrders() {
  const request = ++state.ordersRequest;
  const box = $("orders");
  const btn = $("orders-refresh");
  btn.disabled = true;
  box.setAttribute("aria-busy", "true");
  if (!box.firstChild) box.textContent = "미체결 주문을 확인하는 중…";
  try {
    const { orders, account, management_enabled } = await api("GET", "/api/orders");
    if (request !== state.ordersRequest) return;
    if (!Array.isArray(orders)) throw new Error("미체결 주문 응답이 올바르지 않습니다.");
    const management = management_enabled ? { kind: "us", account, refresh: loadOrders } : null;
    box.replaceChildren(orders.length ? ordersTable(orders, usd, management) : h("div", { class: "empty" }, "미체결 주문이 없습니다."));
  } catch (e) {
    if (request === state.ordersRequest) {
      box.replaceChildren(h("div", { class: "empty" }, `조회하지 못했습니다: ${e.message}`));
    }
  } finally {
    if (request === state.ordersRequest) {
      box.removeAttribute("aria-busy");
      btn.disabled = false;
    }
  }
}

function refreshVisibleOpenOrders() {
  if (document.hidden || state.busy) return;
  if (state.view === "us") {
    const status = state.status;
    if (status && !status.setup_error && !status.targets_error && !$("orders-refresh").disabled) loadOrders();
  } else if (siteOrderKinds.has(state.view) && !$("kr-open-orders").hidden && !$("kr-open-orders-refresh").disabled) {
    window.krOrderUI?.refreshOpenOrders();
  }
}

// ---------------------------------------------------------------- 확인 창

function openConfirm() {
  const p = state.plan;
  if (!p || p.simulation || !p.has_trades || state.busy || state.execId || state.loading || state.dirty || planAgeSeconds() >= p.ttl_seconds || p.blocking_orders?.length) return;
  const env = $("confirm-env");
  env.className = `env-banner ${p.env}`;
  env.textContent = ENV[p.env].banner(p.account);

  const market = $("confirm-market");
  market.hidden = !p.market_note;
  market.textContent = p.market_note || "";

  $("confirm-summary").textContent = [
    p.sell_count ? `매도 ${p.sell_count}건 ${usd(p.sell_amount)}` : null,
    p.buy_count ? `매수 ${p.buy_count}건 ${usd(p.buy_amount)}` : null,
  ]
    .filter(Boolean)
    .join(" · ") + ` (${orderPriceLabel(p.price_mode, p.settings.limit_offset_pct)} 기준, 수수료 제외)`;
  const buyLimit = p.buy_limit == null ? "" : ` 총매수 한도 ${usd(p.buy_limit)} (예상 수수료 포함).`;
  $("confirm-cash").textContent = p.sale_proceeds_only ? `이번 주문은 매도대금만 사용합니다. 별도 보유 현금 ${usd(p.reserved_cash || 0)}은 매수에서 제외합니다.${buyLimit}`
    : `현재 현금 중 ${usd(p.cash)}까지 사용합니다. 별도 보유 현금 ${usd(p.reserved_cash || 0)}은 매수에서 제외합니다. 매도대금은 매수에 사용할 수 있습니다.${buyLimit}`;
  renderBuyExclusions("confirm-excluded-buys", p.excluded_buys);

  const rows = [...p.rows.filter((r) => r.trade_qty < 0), ...p.rows.filter((r) => r.trade_qty > 0)];
  $("confirm-orders").replaceChildren(
    ...rows.map((r) =>
      h(
        "tr",
        {},
        h("td", { "data-label": "구분" }, h("span", { class: `tag ${r.side}` }, sideText(r.side))),
        h("td", { class: "sym cell-primary", "data-label": "종목" }, r.symbol),
        h("td", { class: "num", "data-label": "수량" }, `${qty(Math.abs(r.trade_qty))}주`),
        h("td", { class: "num", "data-label": "지정가" }, usd(r.limit_price)),
        h("td", { class: "num", "data-label": "금액" }, usd(r.trade_amount)),
      ),
    ),
  );

  const go = $("confirm-go");
  go.className = `btn ${p.env === "real" ? "danger" : "primary"}`;
  go.textContent = p.env === "real" ? "실제 주문 넣기" : "주문 넣기";
  go.disabled = true;
  const input = $("confirm-input");
  input.value = "";
  $("confirm-followup").textContent = p.sell_count && p.buy_count && p.env !== "demo"
    ? "매도가 전량 체결되고 대금이 주문가능금액에 반영되면, 확인한 수량과 지정가 안에서 가능한 만큼 한 번 주문합니다. 부족한 수량은 결과에 표시하고 종료합니다."
    : "주문가능금액을 다시 확인한 뒤 매수합니다. 현금이 부족하면 매수 수량이 줄어들 수 있습니다.";
  $("confirm").showModal();
  input.focus();
}

function confirmReady() {
  return !state.dirty && !state.loading && !state.busy && !state.execId
    && state.plan && !state.plan.simulation && planAgeSeconds() < state.plan.ttl_seconds
    && $("confirm-input").value.trim().toLowerCase() === "yes";
}

function submitConfirm() {
  if (!confirmReady()) return;
  const text = $("confirm-input").value;
  $("confirm").close();
  runExecution(text);
}

// ---------------------------------------------------------------- 주문 진행

function setBusy(on) {
  state.busy = on;
  $("refresh").disabled = on;
  $("no-sell").disabled = on;
  updateEditor();
  updateActionBar();
}

function setStep(step, st, detail) {
  const li = document.querySelector(`.stepper [data-step="${step}"]`);
  li.dataset.state = st;
  li.querySelector(".step-detail").textContent = detail || "";
  if (step === "buy" && ["skip", "fail"].includes(st) && !state.fillCells?.size) {
    setStep("buy-fill", "skip", "체결을 확인할 매수 없음");
  }
}

function fillTag(filled, ordered) {
  const label = filled >= ordered ? "체결" : filled > 0 ? `일부 체결 ${qty(filled)}/${qty(ordered)}주` : "접수 · 미체결";
  return h("span", { class: `tag ${filled >= ordered ? "ok" : "pending"}` }, label);
}

function scheduleUsFills(delay = 1500) {
  clearTimeout(state.fillTimer);
  if (state.fillCells?.size) state.fillTimer = setTimeout(refreshUsFills, delay);
}

async function refreshUsFills() {
  const execId = state.fillExecId;
  if (!execId || !state.fillCells?.size) return;
  try {
    const result = await api("GET", `/api/execute/${execId}/fills`);
    if (execId !== state.fillExecId) return;
    if (result.status !== "ok") {
      setStep("buy-fill", "skip", "체결 내역은 거래 이력에서 확인하세요.");
      return;
    }
    let done = 0;
    for (const [orderNo, cell] of state.fillCells) {
      const filled = Number(result.fills[orderNo] || 0);
      cell.td.replaceChildren(fillTag(filled, cell.qty));
      if (filled >= cell.qty) done++;
    }
    const all = done === state.fillCells.size;
    setStep("buy-fill", all ? "done" : "active",
      all ? "매수 전량 체결 확인" : `${state.fillCells.size}건 중 ${done}건 전량 체결 · 체결 대기 중`);
    if (!all) scheduleUsFills(20000);
  } catch {
    if (execId === state.fillExecId) scheduleUsFills(30000);
  }
}

function addResults(results) {
  if (!results.length) return;
  state.results.push(...results);
  const table = $("exec-results");
  table.hidden = false;
  table.tBodies[0].append(
    ...results.map((r) => {
      const result = h("td", { "data-label": "접수 결과" }, h("span", { class: `tag ${r.ok ? "ok" : "fail"}` }, r.ok ? "접수" : "실패"));
      if (r.ok && r.order_no && r.side === "buy") {
        // 실행이 끝나면 execId가 비워지므로 체결 확인용으로 따로 기억합니다.
        state.fillExecId = state.execId;
        state.fillCells.set(r.order_no, { td: result, qty: Number(r.qty) });
      }
      return h(
        "tr",
        {},
        h("td", { "data-label": "구분" }, h("span", { class: `tag ${r.side}` }, sideText(r.side))),
        h("td", { class: "sym cell-primary", "data-label": "종목" }, r.symbol),
        h("td", { class: "num", "data-label": "수량" }, `${qty(r.qty)}주`),
        h("td", { class: "num", "data-label": "지정가" }, usd(r.limit_price)),
        result,
        h("td", { class: `result-message cell-wide ${r.ok ? "" : "muted"}`, "data-label": r.ok ? "주문번호" : "안내" }, r.ok ? r.order_no : r.message),
      );
    }),
  );
  if (state.fillCells.size) {
    setStep("buy-fill", "active", "매수 체결을 확인하는 중…");
    scheduleUsFills();
  }
}

function setChoices(...nodes) {
  $("exec-choices").replaceChildren(...nodes);
}

function resetExecCard(p) {
  state.results = [];
  clearTimeout(state.fillTimer);
  state.fillCells = new Map();
  state.fillExecId = null;
  $("exec").hidden = false;
  $("exec-env").textContent = ENV[p.env].banner(p.account);
  $("exec-results").hidden = true;
  $("exec-results").tBodies[0].replaceChildren();
  $("exec-done").hidden = true;
  $("exec-summary").hidden = true;
  setChoices();
  for (const s of ["sell", "wait", "buy", "buy-fill"]) setStep(s, "todo", "");
  if (state.view === "us") $("exec").scrollIntoView({ block: "start", behavior: "smooth" });
}

function countOk(results) {
  return results.filter((r) => r.ok).length;
}

function restoreExecution(ex) {
  const p = { ...ex.plan, env: ex.env, account: ex.account, market_note: state.status?.market_note, blocking_orders: [] };
  state.plan = p;
  state.execId = ex.exec_id;
  state.planAt = 0;
  state.dirty = false;
  setBusy(true);
  renderHeader(ex.env, ex.account, p.market_note);
  renderPlan(p);
  resetExecCard(p);
  addResults(ex.results || []);
  const sells = state.results.filter((r) => r.side === "sell");
  const buys = state.results.filter((r) => r.side === "buy");
  setStep("sell", countOk(sells) ? "done" : "skip", sells.length ? `${countOk(sells)}건 접수 · ${sells.length - countOk(sells)}건 실패` : "매도 접수 기록 없음");
  if (ex.state === "done") {
    setStep("wait", ex.auto_sell_filled ? "done" : "skip",
      ex.auto_sell_filled ? `매도 ${p.sell_count}건 전량 체결 확인` : "진행 기록 복원");
    if (ex.auto_remaining?.length) {
      setStep("buy", "warn", `${autoBuySummary(ex)} · ${ex.auto_status || "자동 매수 대기 종료"}`);
    } else {
      setStep("buy", countOk(buys) ? "done" : "skip", ex.auto_status || (countOk(buys) ? `${countOk(buys)}건 접수 기록` : "매수 접수 기록 없음"));
    }
    return finished(ex.log_path, ex.excluded_buys);
  }
  if (ex.state === "error" || ex.state === "interrupted") {
    const message = ex.error?.message || ex.error || "처리가 중단되었습니다.";
    const lastFailed = [...state.results].reverse().find(r => !r.ok);
    const failure = ex.failure_phase || (lastFailed?.side === "sell" ? "sells" : lastFailed?.side === "buy" ? "buys" : ex.phase);
    const rejected = ex.failure_kind === "rejected" || /\[APBK1664\]/.test(String(message));
    const accepted = countOk(state.results);
    setStep("wait", "skip", "진행하지 않았습니다.");
    setStep("buy", "skip", "추가 주문을 보내지 않았습니다.");
    if (failure === "sells") {
      setStep("sell", "fail", rejected ? `증권사 주문 거부 · 접수 ${countOk(sells)}건` : "매도 단계 중단 · 접수 결과 확인 필요");
    } else if (failure === "wait") {
      setStep("wait", "warn", "매도 체결 상태를 확인하지 못했습니다.");
    } else {
      setStep("wait", sells.length ? "done" : "skip", sells.length ? "매수 단계로 진행한 기록" : "매도 없음");
      setStep("buy", "fail", rejected ? `증권사 주문 거부 · 접수 ${countOk(buys)}건` : "매수 단계 중단 · 접수 결과 확인 필요");
    }
    $("exec-summary").hidden = false;
    $("exec-summary").className = `execution-summary ${rejected ? "rejected" : "uncertain"}`;
    $("exec-summary").replaceChildren(h("strong", {}, rejected && !accepted ? "주문이 접수되지 않았습니다" : `주문 진행이 중단되었습니다 · ${accepted}건 접수 기록`), h("p", {}, message));
    const explanation = rejected && !accepted
      ? "증권사가 주문을 거부해 후속 주문을 보내지 않았습니다. 확인 후 비교 화면으로 돌아갈 수 있습니다."
      : accepted ? "접수된 주문은 그대로 남아 있습니다. 미체결 내역과 증권사 앱에서 결과를 확인해 주세요. 중단된 주문은 자동으로 다시 보내지 않습니다."
      : "주문 접수 여부를 확정하지 못했습니다. 미체결 내역과 증권사 앱에서 확인해 주세요. 같은 주문을 자동으로 다시 보내지 않습니다.";
    setChoices(
      h("div", { class: "callout info" }, explanation),
      h("div", { class: "choice-buttons exec-actions" },
        h("button", { class: "btn", onclick: loadOrders }, "미체결 조회"),
        h("button", { class: "btn primary", onclick: finishAndCompare }, "확인 후 비교로 돌아가기")),
    );
    return;
  }
  if (ex.auto_buy && ex.state === "awaiting_buys") return watchAutoBuys(ex);
  setStep("wait", "warn", "진행 중인 주문 기록을 불러왔습니다.");
  setChoices(
    h("div", { class: "callout info" }, "화면을 다시 열어도 주문을 중복 전송하지 않습니다. 진행 상황을 확인한 뒤 이어서 진행하세요."),
    h("div", { class: "choice-buttons" },
      h("button", { class: "btn primary", onclick: resumeExecution }, "체결 확인 후 매수 이어가기"),
      h("button", { class: "btn", onclick: finishWithoutBuys }, "추가 주문 없이 종료")),
  );
}

async function recoverExecution() {
  setChoices();
  try {
    let ex;
    if (state.execId) {
      ex = await api("GET", `/api/execute/${state.execId}`);
    } else {
      const status = await api("GET", "/api/status");
      state.status = status;
      ex = status.active_execution || status.latest_execution;
      if (ex && ex.plan_id !== state.plan?.plan_id) ex = null;
    }
    if (!ex) throw new Error("진행 기록을 찾지 못했습니다. 한투 앱에서 주문 여부를 확인한 뒤 화면을 새로고침해 주세요.");
    restoreExecution(ex);
  } catch (e) {
    showAlert(e.message);
    setChoices(h("button", { class: "btn", onclick: recoverExecution }, "진행 상황 다시 확인"));
  }
}

async function resumeExecution() {
  setChoices();
  try {
    const ex = await api("GET", `/api/execute/${state.execId}`);
    if (ex.state !== "awaiting_buys") return restoreExecution(ex);
    if (ex.pending.length) return waitFills(WAIT_SECONDS);
    setStep("wait", "done", "매도 미체결 없음 · 주문 가능 현금 확인 후 진행");
    return placeBuys(false);
  } catch (e) {
    showAlert(e.message);
    setChoices(h("button", { class: "btn", onclick: recoverExecution }, "진행 상황 확인"));
  }
}

function uncertainExecution(e) {
  showAlert(e.message);
  if (e.data?.execution) return restoreExecution(e.data.execution);
  setStep("buy", "warn", "응답을 확인하지 못했습니다. 주문을 다시 보내지 않고 처리 상태를 조회합니다.");
  setChoices(h("button", { class: "btn", onclick: recoverExecution }, "진행 상황 확인"));
}

async function runExecution(confirmText) {
  const p = state.plan;
  showAlert(null);
  setBusy(true);
  resetExecCard(p);
  setStep("sell", p.sell_count ? "active" : "skip", p.sell_count ? `${p.sell_count}건 주문 중…` : "매도할 종목 없음");

  let r;
  try {
    r = await api("POST", "/api/execute", { plan_id: p.plan_id, confirm: confirmText, auto_buy: true, reuse_sale_proceeds: true });
  } catch (e) {
    if (e.data?.execution || !e.status || e.status >= 500) return uncertainExecution(e);
    $("exec").hidden = true;
    setBusy(false);
    showAlert(e.message);
    if (e.code === "stale_plan" || e.code === "open_orders") {
      state.planAt = 0;
      updateActionBar();
    }
    return;
  }
  state.execId = r.exec_id;
  addResults(r.results);
  if (p.sell_count) {
    const ok = countOk(r.results);
    setStep("sell", ok === r.results.length ? "done" : ok ? "warn" : "fail", `${r.results.length}건 중 ${ok}건 접수`);
  }

  if (r.auto_buy && r.state === "awaiting_buys") return watchAutoBuys(r);
  if (r.next === "done") {
    setStep("wait", "skip", "매수할 종목 없음");
    setStep("buy", "skip", "매수할 종목 없음");
    return finished(r.log_path, r.excluded_buys);
  }
  if (r.next === "buys") {
    setStep("wait", "skip", p.sell_count ? "접수된 매도 없음" : "매도 없음");
    return placeBuys(false);
  }
  return waitFills(WAIT_SECONDS);
}

function autoBuySummary(ex) {
  const accepted = (ex.results || []).filter(r => r.side === "buy" && r.ok && r.order_no);
  const summary = [`매수 ${qty(accepted.reduce((total, r) => total + r.qty, 0))}주 접수`];
  if (ex.auto_remaining?.length) {
    summary.push(`남은 수량 ${ex.auto_remaining.map(row => `${row.symbol} ${qty(row.qty)}주`).join(", ")}`);
  }
  return summary.join(" · ");
}

function renderAutoBuyProgress(ex) {
  if (!ex.auto_sell_filled) {
    setStep("wait", ex.auto_check_error ? "warn" : "active",
      ex.auto_check_error ? "한투 체결 조회 지연 · 다시 확인 중" : "매도 전량 체결 대기 중");
    setStep("buy", "todo", "매도 체결과 주문가능금액이 확인되면 자동 제출합니다.");
    return;
  }
  setStep("wait", "done", `매도 ${ex.plan.sell_count}건 전량 체결 확인`);
  const cash = ex.auto_cash;
  const shortfall = cash && Number(cash.shortfall) > 0;
  let detail = ex.auto_status || "주문가능금액 확인 중";
  if (ex.auto_check_error) detail = "한투 매수 가능 여부 조회 지연 · 다시 확인 중";
  else if (shortfall && !ex.auto_one_batch) {
    detail = `주문가능금액 대기 · 필요 ${usd(cash.required)} · 사용 가능 ${usd(cash.available)} · 부족 ${usd(cash.shortfall)}`;
  } else if (ex.auto_one_batch && cash) {
    detail += ` · 현재 사용 가능 ${usd(cash.available)}`;
  }
  setStep("buy", shortfall || ex.auto_check_error ? "warn" : "active", `${autoBuySummary(ex)} · ${detail}`);
}

function reviewSaleProceeds(ex) {
  const dialog = $("reuse-confirm");
  const submit = $("reuse-go");
  const back = $("reuse-back");
  const error = $("reuse-error");
  $("reuse-account").textContent = `${ex.env === "real" ? "실전투자" : "모의투자"} · ${ex.account}`;
  $("reuse-orders").replaceChildren(...(ex.auto_remaining || []).map(row =>
    h("li", {}, `${row.symbol} ${row.qty}주 · 지정가 ${usd(row.limit_price)}`)));
  const retained = Number(ex.plan.reserved_cash || 0) + Number(ex.plan.settings?.cash_buffer_usd || 0);
  $("reuse-description").textContent = `따로 남겨둘 현금 ${usd(retained)}을 제외하고, 한투의 해외주문가능금액을 반영합니다.`;
  error.textContent = "";
  submit.disabled = false;
  back.disabled = false;
  back.onclick = () => dialog.close();
  dialog.oncancel = event => { if (submit.disabled) event.preventDefault(); };
  submit.onclick = async () => {
    submit.disabled = true;
    back.disabled = true;
    try {
      const updated = await api("POST", `/api/execute/${ex.exec_id}/reuse-sale-proceeds`, { confirm: true });
      dialog.close();
      if (state.execId === ex.exec_id) restoreExecution(updated);
    } catch (e) {
      error.textContent = e.message;
    } finally {
      submit.disabled = false;
      back.disabled = false;
    }
  };
  dialog.showModal();
}

let autoWatchVersion = 0;
async function watchAutoBuys(ex) {
  const version = ++autoWatchVersion;
  const id = ex.exec_id;
  renderAutoBuyProgress(ex);
  let canReuse;
  const updateChoices = status => {
    if (canReuse === status.can_reuse_sale_proceeds) return;
    canReuse = status.can_reuse_sale_proceeds;
    const buttons = [h("button", { class: "btn", onclick: finishWithoutBuys }, "자동 매수 대기 취소")];
    if (canReuse) buttons.unshift(h("button", { class: "btn primary", onclick: () => reviewSaleProceeds(ex) }, "매도대금으로 매수 이어가기"));
    setChoices(...buttons);
  };
  updateChoices({ ...ex, can_reuse_sale_proceeds: Boolean(ex.can_reuse_sale_proceeds) });
  while (state.busy && state.execId === id && autoWatchVersion === version) {
    await sleep(POLL_MS);
    if (!state.busy || state.execId !== id || autoWatchVersion !== version) return;
    try {
      const status = await api("GET", `/api/execute/${id}`);
      if (!state.busy || state.execId !== id || autoWatchVersion !== version) return;
      if (status.state !== "awaiting_buys") return restoreExecution(status);
      const newResults = status.results.slice(state.results.length);
      addResults(newResults);
      if (newResults.length) void loadOrders();
      ex = status;
      renderAutoBuyProgress(status);
      updateChoices(status);
    } catch (error) {
      if (state.busy && autoWatchVersion === version) renderAutoBuyProgress({ ...ex, auto_check_error: true });
    }
  }
}

async function waitFills(seconds) {
  setChoices();
  const deadline = Date.now() + seconds * 1000;
  setStep("wait", "active", "체결 확인 중…");
  for (;;) {
    let s;
    try {
      s = await api("GET", `/api/execute/${state.execId}`);
    } catch (e) {
      setStep("wait", "warn", `체결 조회 실패: ${e.message}`);
      return setChoices(
        h("button", { class: "btn", onclick: recoverExecution }, "진행 상황 확인"),
        h("button", { class: "btn", onclick: finishWithoutBuys }, "추가 주문 없이 종료"),
      );
    }
    if (s.state !== "awaiting_buys") return restoreExecution(s);
    if (!s.pending.length) {
      setStep("wait", "done", "매도가 모두 체결됐습니다");
      return placeBuys(false);
    }
    const left = Math.ceil((deadline - Date.now()) / 1000);
    if (left <= 0) {
      setStep("wait", "warn", `${seconds}초 안에 매도 ${s.pending.length}건이 체결되지 않았습니다`);
      return offerUnfilled(s.pending);
    }
    setStep("wait", "active", `미체결 ${s.pending.length}건 · 최대 ${left}초 더 기다립니다`);
    await sleep(POLL_MS);
  }
}

function offerUnfilled(pending) {
  setChoices(
    h(
      "div",
      { class: "choices" },
      h(
        "div",
        { class: "callout warn" },
        h("div", { class: "callout-title" }, "매도가 아직 다 체결되지 않았습니다."),
        h(
          "div",
          {},
          "매도 주문은 접수된 상태입니다. 지금 매수하면 현재 주문 가능한 현금 안에서만 사고, 모자란 만큼 매수 수량이 줄어듭니다.",
        ),
        pending?.length ? ordersTable(pending) : null,
      ),
      h(
        "div",
        { class: "choice-buttons" },
        h("button", { class: "btn", onclick: () => waitFills(WAIT_SECONDS) }, `${WAIT_SECONDS}초 더 기다리기`),
        h("button", { class: "btn primary", onclick: () => placeBuys(true) }, "지금 현금으로 매수 진행"),
        h("button", { class: "btn", onclick: finishWithoutBuys }, "매수하지 않고 끝내기"),
      ),
    ),
  );
}

async function placeBuys(proceedUnfilled) {
  setChoices();
  setStep("buy", "active", "주문 가능 현금을 다시 조회하고 매수 주문 중…");
  let r;
  try {
    r = await api("POST", `/api/execute/${state.execId}/buys`, { proceed_unfilled: proceedUnfilled });
  } catch (e) {
    if (e.code === "unfilled") {
      setStep("buy", "todo", "");
      setStep("wait", "warn", e.message);
      return offerUnfilled(e.data.pending);
    }
    return uncertainExecution(e);
  }
  addResults(r.results);
  const parts = [`주문 가능 현금 ${usd(r.cash)}`];
  for (const c of r.changes) parts.push(`${c.symbol} ${c.before}주 → ${c.after}주 (현금 부족)`);
  if (!r.results.length) {
    setStep("buy", "warn", `${parts[0]} · 현금이 부족해서 매수할 수 있는 종목이 없습니다`);
  } else {
    const ok = countOk(r.results);
    parts.push(`${r.results.length}건 중 ${ok}건 접수`);
    setStep("buy", ok === r.results.length ? (r.changes.length ? "warn" : "done") : ok ? "warn" : "fail", parts.join(" · "));
  }
  finished(r.log_path, r.excluded_buys);
}

async function finishWithoutBuys() {
  setChoices();
  try {
    const r = await api("POST", `/api/execute/${state.execId}/finish`);
    if (r.auto_buy) return restoreExecution(r);
    setStep("buy", "skip", "추가 주문 없이 종료했습니다");
    finished(r.log_path, r.excluded_buys);
  } catch (e) {
    showAlert(e.message);
  }
}

async function finishAndCompare() {
  setChoices(h("span", { class: "muted" }, "중단 기록을 정리하는 중…"));
  try {
    await api("POST", `/api/execute/${state.execId}/finish`);
    setBusy(false);
    closeExecution();
  } catch (e) {
    showAlert(e.message);
    setChoices(h("button", { class: "btn", onclick: recoverExecution }, "진행 기록 다시 확인"));
  }
}

function finished(logPath, excludedBuys) {
  const ok = countOk(state.results);
  const fail = state.results.length - ok;
  const done = $("exec-done");
  const excluded = buyExclusionText(excludedBuys);
  done.hidden = false;
  done.replaceChildren(
    h(
      "div",
      { class: "done-box" },
      h("div", {}, h("b", {}, `주문 접수 ${ok}건`), fail ? ` · 실패 ${fail}건` : ""),
      excluded ? h("div", { class: "small" }, excluded) : null,
      h(
        "div",
        { class: "muted small" },
        "접수는 체결과 다릅니다. 체결 여부는 아래 미체결 주문이나 HTS/MTS에서 확인하세요. ",
        "주문 기록: ",
        h("code", {}, logPath),
      ),
      h(
        "div",
        { class: "choice-buttons" },
        h("button", { class: "btn primary", onclick: closeExecution }, "다시 계산하기"),
      ),
    ),
  );
  // 완료된 실행 기록은 카드에 남기되, 편집 잠금에서는 해제합니다.
  // 이전 계획은 이미 사용했으므로 새 잔고로 비교하기 전에는 다시 실행할 수 없습니다.
  state.execId = null;
  state.planAt = 0;
  state.dirty = true;
  setBusy(false);
  updateEditor("주문 처리가 끝났습니다. 설정을 수정하고 새 잔고로 다시 비교할 수 있습니다.");
  loadOrders();
}

function closeExecution() {
  state.execId = null;
  state.plan = null;
  $("exec").hidden = true;
  loadPlan();
}

// ---------------------------------------------------------------- 이벤트

window.addEventListener("hashchange", setViewFromHash);
$("logout").hidden = !LOGIN_ENABLED;
$("logout").addEventListener("click", async () => {
  const button = $("logout");
  clearAccountConnection("us");
  clearAccountConnection("domestic");
  dismissReconnect();
  button.disabled = true;
  try {
    await api("POST", "/auth/logout", {});
    location.replace("/login");
  } catch (e) {
    if (e.code === "auth_required") location.replace("/login");
    else { showAlert(e.message); button.disabled = false; }
  }
});
$("account-refresh").addEventListener("click", () => loadAccount(state.view, true));
document.addEventListener("kr-order-updated", event => {
  if (event.detail?.demoFilled === state.view) loadAccount(state.view, true);
});
$("pension-connect").addEventListener("submit", event => connectAccount(event, state.view));
$("us-connect").addEventListener("submit", event => connectAccount(event, "us"));
for (const id of reconnectButtonIds) $(id).addEventListener("click", openReconnect);
$("account-reconnect").addEventListener("submit", reconnectAccount);
$("us-account-name-open").addEventListener("click", openAccountNameEditor);
$("account-name-open").addEventListener("click", openAccountNameEditor);
$("account-name-form").addEventListener("submit", submitAccountName);
$("account-name-cancel").addEventListener("click", () => $("account-name-dialog").close());
$("account-name-dialog").addEventListener("cancel", event => {
  if ($("account-name-save").disabled) event.preventDefault();
});
$("account-add-open").addEventListener("click", openAccountAdd);
$("account-add-kind").addEventListener("change", event => {
  $("account-add-name").placeholder = homeTitles[event.target.value];
});
$("account-add-form").addEventListener("submit", submitAccountAdd);
$("account-add-cancel").addEventListener("click", () => $("account-add-dialog").close());
$("account-add-dialog").addEventListener("cancel", event => {
  if ($("account-add-submit").disabled) event.preventDefault();
});
$("us-connect-delete").addEventListener("click", openAccountDelete);
$("pension-connect-delete").addEventListener("click", openAccountDelete);
$("account-delete-form").addEventListener("submit", submitAccountDelete);
$("account-delete-cancel").addEventListener("click", () => $("account-delete-dialog").close());
$("account-delete-dialog").addEventListener("cancel", event => {
  if ($("account-delete-submit").disabled) event.preventDefault();
});
$("us-unlink-open").addEventListener("click", openAccountUnlink);
$("account-unlink-open").addEventListener("click", openAccountUnlink);
$("account-unlink-form").addEventListener("submit", submitAccountUnlink);
$("account-unlink-cancel").addEventListener("click", () => $("account-unlink-dialog").close());
$("account-unlink-dialog").addEventListener("cancel", event => {
  if ($("account-unlink-submit").disabled) event.preventDefault();
});
$("reconnect-cancel").addEventListener("click", dismissReconnect);
$("reconnect-dialog").addEventListener("cancel", event => {
  if (state.reconnecting) event.preventDefault();
  else clearReconnectFields();
});
$("reconnect-dialog").addEventListener("close", () => {
  if (!$("reconnect-dialog").open) clearReconnectFields();
});
$("home-refresh").addEventListener("click", () => loadHome(true));
$("home-display-krw").addEventListener("click", () => selectHomeCurrency("KRW"));
$("home-display-usd").addEventListener("click", () => selectHomeCurrency("USD"));
$(usTargetEntry.add).addEventListener("click", () => {
  if ($(usTargetEntry.add).disabled) return;
  targetStatus("");
  setTargetEntry(usTargetEntry, true);
});
$("us-target-defaults").addEventListener("click", () => {
  if ($("us-target-defaults").disabled) return;
  setEditorTargets(state.defaultPreferences);
  targetStatus("기본 목표 종목과 비중을 불러왔습니다.");
  markEditorChanged();
});
$("us-target-confirm").addEventListener("click", addUsTarget);
$(usTargetEntry.symbol).addEventListener("input", () => targetStatus(""));
$(usTargetEntry.symbol).addEventListener("keydown", (event) => {
  if (event.key !== "Enter" || event.isComposing) return;
  event.preventDefault();
  addUsTarget();
});
$("weight-inputs").addEventListener("input", markEditorChanged);
$("cash-value").addEventListener("input", event => {
  if (["amount", "simulation"].includes($("cash-mode").value)) formatAmountInput(event.target);
  markEditorChanged();
});
$("buy-limit").addEventListener("input", event => {
  formatAmountInput(event.target);
  markEditorChanged();
});
for (const [key, id] of usPlanNumbers) {
  $(id).addEventListener("input", event => {
    if (key === "min_trade") formatAmountInput(event.target);
    markEditorChanged();
  });
}
for (const [, id] of usPlanChoices) $(id).addEventListener("change", markEditorChanged);
$("cash-mode").addEventListener("change", () => {
  const mode = $("cash-mode").value;
  cashValueInput(mode).value = mode === "percent" ? "100"
    : mode === "amount" ? groupAmount(state.plan?.account_cash ?? 0) : "0";
  markEditorChanged();
});
$("preferences-form").addEventListener("submit", (event) => {
  event.preventDefault();
  loadPlan();
});
$("save-preferences").addEventListener("click", savePreferences);
$("reset-preferences").addEventListener("click", () => {
  if (state.busy || state.loading || state.execId) return;
  setEditorPreferences(state.savedPreferences || state.defaultPreferences);
  markEditorChanged();
});
$("refresh").addEventListener("click", () => {
  if (state.execId && !state.busy) return closeExecution();
  loadPlan();
  refreshVisibleOpenOrders();
});
$("no-sell").addEventListener("change", () => {
  if (state.execId && !state.busy) return closeExecution();
  markEditorChanged();
  loadPlan();
});
$("orders-refresh").addEventListener("click", loadOrders);
document.querySelector('a[href="#open-orders"]')?.addEventListener("click", () => {
  if (location.hash === "#open-orders") refreshVisibleOpenOrders();
});
$("execute").addEventListener("click", openConfirm);
$("setup-retry").addEventListener("click", boot);
$("confirm-cancel").addEventListener("click", () => $("confirm").close());
$("confirm-input").addEventListener("input", () => {
  $("confirm-go").disabled = !confirmReady();
});
$("confirm-input").addEventListener("keydown", (e) => {
  if (e.key !== "Enter") return;
  // 창이 닫히면 포커스가 '주문 실행…' 버튼으로 돌아가서, 막지 않으면 같은 Enter 가 그 버튼을 다시 누릅니다.
  e.preventDefault();
  submitConfirm();
});
$("confirm-go").addEventListener("click", submitConfirm);

window.addEventListener("beforeunload", (e) => {
  if (state.busy && document.body.dataset.browserDemoReset !== "true") e.preventDefault();
});
setInterval(() => {
  updateActionBar();
  if ($("confirm").open) $("confirm-go").disabled = !confirmReady();
}, 1000);

renderProfileNav();
setViewFromHash();
if (state.view !== "home") loadAccountNavigation();
window.sharedSettings?.ready?.then(renderAccountNames).catch(() => {});

function refreshVisibleHome() {
  if (state.view === "home" && !document.hidden && !state.busy) loadHome(true);
}

function refreshVisibleAccount() {
  if (state.view === "home") refreshVisibleHome();
  else refreshVisibleOpenOrders();
}
document.addEventListener("visibilitychange", refreshVisibleAccount);
window.addEventListener("focus", refreshVisibleAccount);
setInterval(refreshVisibleAccount, 60000);
