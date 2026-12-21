"use strict";

(() => {
  const fetchAsset = window.fetch.bind(window);
  const pending = new Map();
  const params = new URLSearchParams(location.search);
  const reconnectPreview = params.get("reconnect") === "1";
  const invalidKeyPreview = reconnectPreview && params.get("invalid-key") === "1";
  const setupPreview = !reconnectPreview && params.get("setup") === "1";
  const isolatedPreview = setupPreview || reconnectPreview;
  const previewProducts = { us: "01", domestic: "01", isa: "01", pension: "22", irp: "29" };
  const invalidKeys = new Set(invalidKeyPreview ? Object.keys(previewProducts) : []);
  const reconnectSamples = {
    success: { app_key: "DEMO_RECONNECTED_APP_KEY", app_secret: "DEMO_RECONNECTED_APP_SECRET" },
    failure: { app_key: "DEMO_RECONNECT_INVALID_APP_KEY", app_secret: "DEMO_RECONNECT_INVALID_APP_SECRET" },
  };
  const previewLabels = { us: "미국주식", domestic: "국내주식", isa: "ISA", pension: "연금저축", irp: "퇴직연금 IRP" };
  const setupStateKey = "balance.public-demo.setup.v1";
  const nameKey = kind => `balance.account-name.v1.${kind}`;
  const newScope = () => ({ linked: [], settings: {}, preferences: null });
  const setupState = setupPreview ? readSetupState() : null;
  const activeAccount = setupState?.accounts.find(account => !account.removed && account.id === params.get("account"));
  const activeScope = activeAccount?.scope ?? setupState?.base;
  const linkedInPreview = new Set(activeScope?.linked);
  const resetKey = "balance.public-demo.reset";
  const usPreferencesKey = "balance.public-demo.us-preferences.v1";
  const token = document.querySelector('meta[name="rebalancer-token"]').content;
  const apiHeaders = { "Content-Type": "application/json", "X-Rebalancer-Token": token };
  const setupText = "실제 계좌 정보는 필요하지 않습니다. 입력된 예시 정보로 이 탭에서만 가상 계좌를 연결합니다.";
  const readyText = reconnectPreview ? "API 키 재연결 체험 · 재연결 창에서 성공하는 가상 키나 잘못된 가상 키를 선택하세요."
    : setupPreview ? `최초 계좌 연결 체험 · ${setupText}`
      : "공개 데모 · 가상 잔고와 시세로 체험하세요. 모의 주문은 이 탭에서만 처리되며 IRP는 비중을 비교할 수 있습니다.";
  let worker;
  let failed = false;
  let nextId = 0;
  let startupTimeout;
  let finishStartup;
  const startup = new Promise(resolve => { finishStartup = resolve; });
  let resetState = null;

  try {
    if (!isolatedPreview) {
      resetState = JSON.parse(sessionStorage.getItem(resetKey));
      sessionStorage.removeItem(resetKey);
    }
  } catch {
    // Some browsers disable session storage.
  }

  function readSetupState() {
    try {
      const saved = JSON.parse(sessionStorage.getItem(setupStateKey));
      if (saved?.base && Array.isArray(saved.accounts)) {
        // Older setup previews treated a saved name as registration of an unconnected base slot.
        if (!Array.isArray(saved.draftBaseKinds)) {
          saved.draftBaseKinds = Object.keys(previewProducts).filter(kind =>
            Object.hasOwn(saved.base.settings || {}, nameKey(kind)) && !saved.base.linked?.includes(kind));
        }
        return saved;
      }
    } catch {
      // A new preview can still be used while storage is unavailable.
    }
    return { base: newScope(), accounts: [], draftBaseKinds: [] };
  }

  function storeSetupState(state = setupState) {
    try {
      sessionStorage.setItem(setupStateKey, JSON.stringify(state));
      return true;
    } catch {
      return false;
    }
  }

  function setupUrl(kind, id) {
    const target = new URL(location.href);
    target.searchParams.set("setup", "1");
    target.searchParams.delete("reconnect");
    target.searchParams.delete("invalid-key");
    if (id) target.searchParams.set("account", id);
    else target.searchParams.delete("account");
    target.hash = kind;
    return target.href;
  }

  if (setupPreview && !activeAccount) {
    const hash = location.hash.slice(1);
    const kind = ["plan-editor", "comparison", "order-plan", "open-orders", "exec"].includes(hash) ? "us" : hash;
    if (params.has("account") || (Object.hasOwn(previewProducts, kind) && !isBaseAccountVisible(kind))) {
      history.replaceState(history.state, "", setupUrl("home"));
    }
  }

  function addAdditionalAccount(kind, name) {
    if (!Object.hasOwn(previewProducts, kind)) throw new Error("계좌 유형을 선택해 주세요.");
    const number = setupState.accounts.length + 1;
    if (number > 99999999) throw new Error("추가 가능한 가상 계좌를 모두 사용했습니다.");
    const usedNames = new Set(setupState.accounts
      .filter(account => account.kind === kind && !account.removed).map(account => account.defaultName));
    if (isBaseAccountVisible(kind)) usedNames.add(previewLabels[kind]);
    let ordinal = 1;
    const label = () => ordinal === 1 ? previewLabels[kind] : `${previewLabels[kind]} ${ordinal}`;
    while (usedNames.has(label())) ordinal++;
    const account = {
      id: String(number),
      number: String(number).padStart(8, "0"),
      kind,
      defaultName: label(),
      scope: newScope(),
    };
    account.scope.settings[nameKey(kind)] = name;
    setupState.accounts.push(account);
    if (!storeSetupState()) {
      setupState.accounts.pop();
      throw new Error("이 탭에 가상 계좌를 저장하지 못했습니다. 브라우저 저장 설정을 확인해 주세요.");
    }
    return setupUrl(kind, account.id);
  }

  function listAdditionalAccounts() {
    return setupState.accounts.filter(account => !account.removed).map(({ id, defaultName, kind, scope }) => ({
      id, defaultName, kind,
      name: scope.settings[nameKey(kind)] || defaultName,
      configured: scope.linked.includes(kind),
      href: setupUrl(kind, id),
    }));
  }

  function isBaseAccountRemoved(kind) {
    return setupState?.removedBaseKinds?.includes(kind) ?? false;
  }

  function isBaseAccountVisible(kind) {
    if (kind === "home") return true;
    return !isBaseAccountRemoved(kind) && (setupState.base.linked.includes(kind) ||
      setupState.draftBaseKinds.includes(kind));
  }

  function isLinkedAccount(kind) {
    const available = activeAccount
      ? activeAccount.kind === kind && !activeAccount.removed
      : isBaseAccountVisible(kind);
    return available && linkedInPreview.has(kind);
  }

  function canDeleteDraft(kind) {
    if (!Object.hasOwn(previewProducts, kind) || isLinkedAccount(kind)) return false;
    const keys = Object.keys(activeScope.settings);
    if (activeAccount) {
      return activeAccount.kind === kind && !activeAccount.removed && !activeScope.linked.length
        && !activeScope.preferences && keys.every(key => key === nameKey(kind));
    }
    return !isBaseAccountRemoved(kind) && setupState.draftBaseKinds?.includes(kind) === true
      && (kind !== "us" || !activeScope.preferences)
      && !keys.some(key => key.startsWith(`balance.${kind}.draft.v1.`));
  }

  function deleteDraft(kind) {
    if (!canDeleteDraft(kind)) throw new Error("삭제할 연결 전 가상 계좌를 확인해 주세요.");

    const settings = { ...activeScope.settings };
    delete settings[nameKey(kind)];
    const changes = activeAccount
      ? { accounts: setupState.accounts.map(account => account === activeAccount ? { ...account, removed: true, scope: newScope() } : account) }
      : {
        base: { ...activeScope, settings },
        removedBaseKinds: [...(setupState.removedBaseKinds || []), kind],
        draftBaseKinds: setupState.draftBaseKinds.filter(accountKind => accountKind !== kind),
      };
    if (!storeSetupState({ ...setupState, ...changes })) {
      throw new Error("이 탭에 삭제를 저장하지 못했습니다. 브라우저 저장 설정을 확인해 주세요.");
    }

    // Keep removed IDs reserved so old links cannot open a later account.
    activeScope.settings = settings;
    if (activeAccount) activeAccount.removed = true;
    else {
      setupState.removedBaseKinds = changes.removedBaseKinds;
      setupState.draftBaseKinds = changes.draftBaseKinds;
    }
    return setupUrl("home");
  }

  function removeLinkedAccount(kind) {
    if (!isLinkedAccount(kind)) throw new Error("연결된 가상 계좌를 확인해 주세요.");

    const linked = activeScope.linked.filter(item => item !== kind);
    const scope = { ...activeScope, linked };
    const changes = activeAccount
      ? { accounts: setupState.accounts.map(account => account === activeAccount ? { ...account, removed: true, scope } : account) }
      : { base: scope, removedBaseKinds: [...(setupState.removedBaseKinds || []), kind] };
    if (!storeSetupState({ ...setupState, ...changes })) {
      throw new Error("이 탭에 연결 해제를 저장하지 못했습니다. 브라우저 저장 설정을 확인해 주세요.");
    }

    activeScope.linked = linked;
    linkedInPreview.delete(kind);
    if (activeAccount) activeAccount.removed = true;
    else setupState.removedBaseKinds = changes.removedBaseKinds;
    return setupUrl("home");
  }

  function statusMessage(message, resetEnabled) {
    function show() {
      document.getElementById("browser-demo-status").textContent = message;
      document.getElementById("browser-demo-reset").disabled = !resetEnabled;
    }
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", show, { once: true });
    else show();
  }

  function demoRequest(path, options = {}) {
    if (failed) return Promise.resolve(unavailable());
    return new Promise(resolve => {
      const id = ++nextId;
      pending.set(id, resolve);
      worker.postMessage({
        id, path, method: options.method || "GET",
        headers: JSON.stringify(Object.fromEntries(new Headers(options.headers))),
        body: options.body || "",
      });
    });
  }

  function fillSample(input, value) {
    input.value = value;
    input.readOnly = true;
    if (input.type === "password") input.autocomplete = "new-password";
  }

  function fillReconnectSample(form, choice) {
    const sample = reconnectSamples[choice];
    fillSample(form.querySelector("#reconnect-key"), sample.app_key);
    fillSample(form.querySelector("#reconnect-secret"), sample.app_secret);
  }

  if (isolatedPreview) {
    window.browserDemoSetup = {
      prepareReconnect(_kind, form) {
        let choice = form.querySelector("#demo-reconnect-sample");
        if (!choice) {
          const field = document.createElement("label");
          field.className = "editor-field";
          const label = document.createElement("span");
          label.textContent = "가상 키 예시";
          choice = document.createElement("select");
          choice.id = "demo-reconnect-sample";
          choice.className = "input";
          choice.add(new Option("성공하는 가상 키", "success"));
          choice.add(new Option("잘못된 가상 키", "failure"));
          choice.addEventListener("change", () => fillReconnectSample(form, choice.value));
          field.append(label, choice);
          form.querySelector("#reconnect-key").closest("label").before(field);
        }
        fillReconnectSample(form, choice.value);
      },
      prepareConnection(kind, form) {
        const sample = {
          account: `${activeAccount?.number ?? "00000000"}-${previewProducts[kind]}`,
          key: "DEMO_APP_KEY",
          secret: "DEMO_APP_SECRET",
        };
        for (const [name, value] of Object.entries(sample)) {
          fillSample(form.querySelector(`#${form.id}-${name}`), value);
        }
        const environment = form.querySelector(`#${form.id}-env`);
        environment.value = "mock";
        environment.disabled = true;
        if (kind === "us") {
          document.querySelector("#setup h2").textContent = "미국주식 계좌 연결 전";
          for (const item of document.querySelectorAll("#setup .steps-list, #setup-retry, #setup > p:not(#setup-error)")) {
            item.hidden = true;
          }
        } else {
          form.querySelector("a").hidden = true;
        }
      },
    };
    if (setupPreview) Object.assign(window.browserDemoSetup, {
      addAdditionalAccount,
      listAdditionalAccounts,
      canDeleteDraft,
      deleteDraft,
      isBaseAccountRemoved,
      isBaseAccountVisible,
      isLinkedAccount,
      removeLinkedAccount,
      activeAccountId: activeAccount?.id ?? null,
      baseAccountName: kind => setupState.base.settings[nameKey(kind)],
      accountDefaultName: kind => activeAccount?.kind === kind ? activeAccount.defaultName : undefined,
      navigationOrder: () => setupState.navigationOrder ?? setupState.base.settings["balance.navigation-order.v1"],
      saveNavigationOrder(order) {
        const previous = setupState.navigationOrder;
        setupState.navigationOrder = order;
        if (storeSetupState()) return;
        setupState.navigationOrder = previous;
        throw new Error("이 탭에 메뉴 순서를 저장하지 못했습니다.");
      },
    });
  }

  function unlinkedPreview(kind) {
    return {
      kind, configured: false, can_connect: true, status: "unconfigured", env: null, account: null,
      holdings: [], holding_count: null, totals: null, notes: [], as_of: null, setup_message: setupText,
      read_only: kind === "irp",
    };
  }

  function previewOverview(overview) {
    const byKind = new Map(overview.accounts.map(account => [account.kind, account]));
    const accounts = overview.accounts.filter(account => isBaseAccountVisible(account.kind))
      .map(account => setupState.base.linked.includes(account.kind) ? account : { ...account, ...unlinkedPreview(account.kind) });
    const profileAccounts = listAdditionalAccounts().map(({ id, kind, configured, name, defaultName, href }) => ({
      ...byKind.get(kind),
      ...(!configured ? unlinkedPreview(kind) : {}),
      id, name, default_name: defaultName, href,
    }));
    const allAccounts = [...accounts, ...profileAccounts];
    const currencyTotals = overview.currency_totals.map(({ currency }) => {
      const group = allAccounts.filter(account => account.currency === currency);
      const linked = group.filter(account => ["ok", "partial"].includes(account.status));
      const sum = field => {
        const values = linked.map(account => account.totals?.[field]).filter(value => value != null);
        return values.length ? values.reduce((total, value) => total + Number(value), 0) : null;
      };
      return {
        currency, holdings_value: sum("holdings_value"), cash: sum("cash"), total_value: sum("total_value"),
        available_count: linked.length, expected_count: group.length,
        partial: group.some(account => account.status !== "ok"),
      };
    });
    const combinedComponent = currency => allAccounts.some(account => account.currency === currency && account.configured)
      ? currencyTotals.find(item => item.currency === currency)?.total_value : 0;
    const usdTotal = combinedComponent("USD");
    const krwTotal = combinedComponent("KRW");
    const rate = Number(overview.exchange_rate?.krw_per_usd);
    const combined = allAccounts.some(account => account.configured) && rate > 0 && usdTotal != null && krwTotal != null
      ? { KRW: usdTotal * rate + krwTotal, USD: usdTotal + krwTotal / rate,
          partial: currencyTotals.some(item => item.partial) } : null;
    const summary = {
      available_count: allAccounts.filter(account => ["ok", "partial"].includes(account.status)).length,
      configured_count: allAccounts.filter(account => account.configured).length,
      error_count: allAccounts.filter(account => account.status === "error").length,
      unconfigured_count: allAccounts.filter(account => account.status === "unconfigured").length,
    };
    return { ...overview, accounts, profile_accounts: profileAccounts,
      currency_totals: currencyTotals, combined_total: combined, summary };
  }

  function acceptsReconnectSample(body) {
    try {
      const attempt = JSON.parse(body);
      const sample = reconnectSamples.success;
      return attempt?.app_key === sample.app_key && attempt?.app_secret === sample.app_secret;
    } catch {
      return false;
    }
  }

  function invalidKeyResponse() {
    return jsonResponse({
      code: "kis_credentials_invalid",
      error: "한투 인증에 실패했습니다. 새 App Key와 App Secret으로 다시 연결해 주세요.",
    }, 502);
  }

  async function previewRequest(path, options) {
    const method = options.method || "GET";
    if (activeAccount?.removed) return jsonResponse({ error: "가상 계좌의 연결을 해제했습니다. 홈에서 계좌를 선택해 주세요." }, 410);
    if (method === "POST") {
      const balanceKind = path === "/api/plan" ? "us" : /^\/api\/([a-z]+)\/compare$/.exec(path)?.[1];
      if (invalidKeys.has(balanceKind)) return invalidKeyResponse();
    }
    const match = /^\/api\/accounts\/([a-z]+)(?:\/(connect|connection|reconnect))?$/.exec(path);
    if (match && Object.hasOwn(previewProducts, match[1])) {
      const [, kind, action] = match;
      const linked = reconnectPreview || isLinkedAccount(kind);
      // Never forward credential payloads from either preview to the worker.
      if (method === "POST" && action === "connect") {
        if (setupPreview && (activeAccount ? activeAccount.kind !== kind : !isBaseAccountVisible(kind))) {
          return jsonResponse({ error: "등록된 가상 계좌를 찾지 못했습니다. 홈에서 계좌를 추가해 주세요." }, 410);
        }
        if (linked) return jsonResponse({ error: "이미 연결된 가상 계좌입니다." }, 409);
        linkedInPreview.add(kind);
        if (activeScope) {
          activeScope.linked = [...linkedInPreview];
          storeSetupState();
        }
        return jsonResponse({ account: "데모 계좌" });
      }
      if (method === "POST" && action === "reconnect") {
        if (!linked) return jsonResponse({ error: "가상 계좌를 먼저 연결하세요." }, 409);
        if (!acceptsReconnectSample(options.body)) {
          return jsonResponse({ error: "가상 인증에 실패했습니다. 기존 연결과 저장한 종목·비중은 유지됩니다." }, 400);
        }
        invalidKeys.delete(kind);
        return jsonResponse({ account: "데모 계좌" });
      }
      if (method === "GET" && action === "connection") {
        return jsonResponse({ can_reconnect: linked, account: linked ? "데모 계좌" : null, shared_with: null });
      }
      if (method === "GET" && !action) {
        if (!linked) return jsonResponse(unlinkedPreview(kind));
        if (invalidKeys.has(kind)) return invalidKeyResponse();
      }
    }
    if (setupPreview && method === "GET" && path === "/api/status" && !linkedInPreview.has("us")) {
      return jsonResponse({ setup_error: setupText, can_connect: true });
    }
    if (setupPreview && method === "GET" && path === "/api/overview") {
      const response = await demoRequest(path, options);
      return response.ok ? jsonResponse(previewOverview(await response.json())) : response;
    }
    if (setupPreview && method === "GET" && path === "/api/history") {
      return jsonResponse({ enabled: false, currencies: [], combined: [] });
    }
    const response = await demoRequest(path, options);
    if (activeScope && !activeAccount?.removed && method === "POST" && response.ok) {
      if (path === "/api/settings") {
        const { key } = JSON.parse(options.body);
        const { entry } = await response.clone().json();
        activeScope.settings[key] = entry.value;
        storeSetupState();
      } else if (path === "/api/preferences") {
        activeScope.preferences = usPreferences(await response.clone().json());
        storeSetupState();
      }
    }
    return response;
  }

  function readSavedUsPreferences() {
    try { return JSON.parse(localStorage.getItem(usPreferencesKey)); }
    catch { return null; }
  }

  function usPreferences({ weights, cash_usage, buy_limit, symbols, fee_pct, band_pp, min_trade, unmanaged, price_mode }) {
    return { weights, cash_usage, buy_limit, symbols, fee_pct, band_pp, min_trade, unmanaged, price_mode };
  }

  async function rememberUsPreferences(response) {
    try {
      const preferences = await response.clone().json();
      localStorage.setItem(usPreferencesKey, JSON.stringify(usPreferences(preferences)));
    } catch {
      // A browser with storage disabled can still save for the current worker.
    }
  }

  function clearSavedPlanSettings() {
    let storage;
    try { storage = localStorage; }
    catch { return; }
    storage.removeItem(usPreferencesKey);
    for (const kind of ["domestic", "isa", "pension", "irp"]) {
      storage.removeItem(`balance.${kind}.draft.v1.demo.데모 계좌`);
    }
  }

  async function resetDemo(scope) {
    let preferences = null;
    if (scope === "defaults") {
      // Wait for the old tab to finish restoring cached drafts before clearing them.
      await window.sharedSettings?.ready.catch(() => {});
      clearSavedPlanSettings();
    } else {
      const response = await demoRequest("/api/preferences", { headers: apiHeaders });
      if (!response.ok) throw new Error("저장한 비중을 확인하지 못했습니다.");
      const saved = await response.json();
      if (saved.saved) preferences = usPreferences(saved);
    }
    try {
      sessionStorage.setItem(resetKey, JSON.stringify({ scope, preferences }));
    } catch {
      if (preferences) throw new Error("저장한 비중을 유지할 수 없습니다.");
    }
    // Reloading creates a new worker with a fresh in-memory ledger and clears the old screen state.
    const { view } = document.body.dataset;
    history.replaceState(history.state, "", `#${view}`);
    document.body.dataset.browserDemoReset = "true";
    location.reload();
  }

  document.addEventListener("DOMContentLoaded", () => {
    const reset = document.getElementById("browser-demo-reset");
    if (activeAccount) {
      for (const link of document.querySelectorAll(".nav-link[data-view], .brand[href='#home']")) {
        const kind = link.dataset.view || "home";
        link.href = setupUrl(kind);
      }
    }
    function bindPreviewLink(kind, active) {
      const link = document.getElementById(`browser-demo-${kind}-link`);
      const updateHref = () => {
        const target = new URL(location.href);
        target.searchParams.delete("setup");
        target.searchParams.delete("reconnect");
        target.searchParams.delete("invalid-key");
        target.searchParams.delete("account");
        if (!active) {
          target.searchParams.set(kind, "1");
          if (kind === "setup") target.hash = "home";
        }
        link.href = target.href;
      };
      if (active) link.textContent = "일반 데모로 돌아가기";
      updateHref();
      window.addEventListener("hashchange", updateHref);
    }
    bindPreviewLink("setup", setupPreview);
    bindPreviewLink("reconnect", reconnectPreview);
    const simulateInvalidKey = document.getElementById("browser-demo-invalidate-key");
    if (reconnectPreview) {
      const updateVisibility = () => {
        simulateInvalidKey.hidden = !Object.hasOwn(previewProducts, document.body.dataset.view);
      };
      updateVisibility();
      window.addEventListener("hashchange", updateVisibility);
      simulateInvalidKey.addEventListener("click", () => {
        const kind = document.body.dataset.view;
        const refresh = document.getElementById(kind === "us" ? "refresh" : "account-refresh");
        if (refresh.hidden || refresh.disabled) return;
        invalidKeys.add(kind);
        refresh.click();
      });
    }
    if (isolatedPreview) {
      reset.textContent = reconnectPreview ? "재연결 체험 다시 시작" : "연결 체험 다시 시작";
      reset.addEventListener("click", () => {
        document.body.dataset.browserDemoReset = "true";
        if (setupPreview) {
          try { sessionStorage.removeItem(setupStateKey); } catch { /* The state exists only in this page. */ }
          history.replaceState(history.state, "", setupUrl("home"));
        }
        location.reload();
      });
      return;
    }
    const dialog = document.getElementById("browser-demo-reset-dialog");
    const trades = document.getElementById("demo-reset-trades");
    const defaults = document.getElementById("demo-reset-defaults");
    const cancel = document.getElementById("demo-reset-cancel");
    const apply = document.getElementById("demo-reset-apply");
    const error = document.getElementById("demo-reset-error");
    reset.addEventListener("click", () => {
      trades.checked = true;
      error.hidden = true;
      dialog.showModal();
    });
    cancel.addEventListener("click", () => dialog.close());
    dialog.addEventListener("cancel", event => {
      if (apply.disabled) event.preventDefault();
    });
    apply.addEventListener("click", async () => {
      const scope = defaults.checked ? "defaults" : "trades";
      apply.disabled = cancel.disabled = trades.disabled = defaults.disabled = true;
      apply.textContent = "초기화 중…";
      error.hidden = true;
      try {
        await resetDemo(scope);
      } catch (problem) {
        error.textContent = `초기화하지 못했습니다. ${problem.message}`;
        error.hidden = false;
        apply.disabled = cancel.disabled = trades.disabled = defaults.disabled = false;
        apply.textContent = "초기화";
      }
    });
  }, { once: true });

  if (setupPreview) window.addEventListener("pageshow", event => {
    if (event.persisted) location.reload();
  });

  function jsonResponse(body, status = 200) {
    return new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });
  }

  function unavailable() {
    return jsonResponse({ error: "데모를 열지 못했습니다. 페이지를 새로고침해 주세요." }, 503);
  }

  function stop() {
    clearTimeout(startupTimeout);
    failed = true;
    worker?.terminate();
    statusMessage("데모를 열지 못했습니다. 인터넷 연결을 확인한 뒤 페이지를 새로고침해 주세요.");
    for (const resolve of pending.values()) resolve(unavailable());
    pending.clear();
    finishStartup(false);
  }

  const preferences = setupPreview ? activeScope.preferences
    : isolatedPreview || resetState?.scope === "defaults" ? null : resetState?.preferences ?? readSavedUsPreferences();
  const restore = startup.then(async ready => {
    if (!ready) return false;
    const requests = Object.entries(activeScope?.settings ?? {}).map(([key, value]) => demoRequest("/api/settings", {
      method: "POST", headers: apiHeaders, body: JSON.stringify({ key, value, version: 0 }),
    }));
    if (preferences) requests.push(demoRequest("/api/preferences", {
      method: "POST", headers: apiHeaders, body: JSON.stringify(preferences),
    }));
    return (await Promise.all(requests)).every(response => response.ok);
  });

  try {
    const loaderUrl = new URL(document.currentScript.src);
    const workerUrl = new URL("./demo-worker.js", loaderUrl);
    workerUrl.search = loaderUrl.search;
    worker = new Worker(workerUrl, { type: "module" });
    startupTimeout = setTimeout(stop, 45000);
    worker.onerror = stop;
    worker.onmessage = ({ data }) => {
      if (data.fatal) return stop();
      if (data.ready) {
        clearTimeout(startupTimeout);
        finishStartup(true);
        restore.then(restored => {
          if (failed) return;
          const message = resetState?.scope === "defaults"
            ? "가상 잔고와 모의 주문·체결 기록을 초기화하고 목표 비중과 현금 설정을 기본값으로 돌렸습니다."
            : restored ? "가상 잔고와 모의 주문·체결 기록을 초기화했습니다."
              : "가상 잔고와 모의 거래는 초기화됐습니다. 저장한 미국주식 비중을 불러오지 못했습니다.";
          statusMessage(resetState ? message : restored ? readyText
            : "공개 데모 · 저장한 미국주식 설정을 불러오지 못했습니다. 기본 비중을 적용했습니다.", true);
        });
        return;
      }
      const resolve = pending.get(data.id);
      if (!resolve) return;
      pending.delete(data.id);
      resolve(new Response(data.body, { status: data.status, headers: { "Content-Type": "application/json" } }));
    };
  } catch {
    stop();
  }

  // The app uses root-relative API paths. Serve them inside this tab, while leaving static assets to Pages.
  window.fetch = (input, options = {}) => {
    if (typeof input !== "string" || !input.startsWith("/api/")) return fetchAsset(input, options);
    return restore.then(async () => {
      if (isolatedPreview) return failed ? unavailable() : previewRequest(input, options);
      const response = await demoRequest(input, options);
      if (input === "/api/preferences" && options.method === "POST" && response.ok) {
        await rememberUsPreferences(response);
      }
      return response;
    });
  };
})();
