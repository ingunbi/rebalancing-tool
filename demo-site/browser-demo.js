"use strict";

(() => {
  const fetchAsset = window.fetch.bind(window);
  const pending = new Map();
  const resetKey = "balance.public-demo.reset";
  const usPreferencesKey = "balance.public-demo.us-preferences.v1";
  const token = document.querySelector('meta[name="rebalancer-token"]').content;
  const apiHeaders = { "Content-Type": "application/json", "X-Rebalancer-Token": token };
  const readyText = "공개 데모 · 가상 잔고와 시세로 체험하세요. 모의 주문은 이 탭에서만 처리되며 IRP는 비중을 비교할 수 있습니다.";
  let worker;
  let failed = false;
  let nextId = 0;
  let startupTimeout;
  let finishStartup;
  const startup = new Promise(resolve => { finishStartup = resolve; });
  let resetState = null;

  try {
    resetState = JSON.parse(sessionStorage.getItem(resetKey));
    sessionStorage.removeItem(resetKey);
  } catch {
    // Some browsers disable session storage.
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
    const dialog = document.getElementById("browser-demo-reset-dialog");
    const trades = document.getElementById("demo-reset-trades");
    const defaults = document.getElementById("demo-reset-defaults");
    const cancel = document.getElementById("demo-reset-cancel");
    const apply = document.getElementById("demo-reset-apply");
    const error = document.getElementById("demo-reset-error");
    document.getElementById("browser-demo-reset").addEventListener("click", () => {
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

  function unavailable() {
    return new Response(JSON.stringify({ error: "데모를 열지 못했습니다. 페이지를 새로고침해 주세요." }), {
      status: 503,
      headers: { "Content-Type": "application/json" },
    });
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

  const preferences = resetState?.scope === "defaults"
    ? null : resetState?.preferences ?? readSavedUsPreferences();
  const restore = startup.then(async ready => {
    if (!ready || !preferences) return ready;
    const response = await demoRequest("/api/preferences", {
      method: "POST", headers: apiHeaders, body: JSON.stringify(preferences),
    });
    return response.ok;
  });

  try {
    worker = new Worker(new URL("./demo-worker.js", document.currentScript.src), { type: "module" });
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
      const response = await demoRequest(input, options);
      if (input === "/api/preferences" && options.method === "POST" && response.ok) {
        await rememberUsPreferences(response);
      }
      return response;
    });
  };
})();
