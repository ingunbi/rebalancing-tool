"use strict";

(() => {
  const fetchAsset = window.fetch.bind(window);
  const pending = new Map();
  const resetKey = "balance.public-demo.reset";
  const token = document.querySelector('meta[name="rebalancer-token"]').content;
  const apiHeaders = { "Content-Type": "application/json", "X-Rebalancer-Token": token };
  const readyText = "공개 데모 · 가상 잔고와 시세로 체험하세요. 모의 주문은 이 탭에서만 처리되며 IRP는 비중을 비교할 수 있습니다.";
  let worker;
  let failed = false;
  let nextId = 0;
  let startupTimeout;
  let restore = Promise.resolve(true);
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

  async function resetDemo() {
    if (!window.confirm("이 탭의 모든 데모 계좌 잔고를 시작 상태로 되돌리고 모의 주문·체결 기록을 지울까요?")) return;
    statusMessage("가상 잔고와 모의 주문 기록을 초기화하고 있습니다…", false);
    try {
      const response = await demoRequest("/api/preferences", { headers: apiHeaders });
      if (!response.ok) throw new Error("저장한 비중을 확인하지 못했습니다.");
      const { saved, weights, cash_usage, buy_limit } = await response.json();
      const preferences = saved ? { weights, cash_usage, buy_limit } : null;
      try {
        sessionStorage.setItem(resetKey, JSON.stringify({ preferences }));
      } catch {
        if (preferences) throw new Error("저장한 비중을 유지할 수 없습니다.");
      }
      // Reloading creates a new worker with a fresh in-memory ledger and clears the old screen state.
      const { view } = document.body.dataset;
      history.replaceState(history.state, "", `#${view}`);
      document.body.dataset.browserDemoReset = "true";
      location.reload();
    } catch (error) {
      statusMessage(`초기화하지 못했습니다. ${error.message}`, !failed);
    }
  }

  document.addEventListener("DOMContentLoaded", () => {
    document.getElementById("browser-demo-reset").addEventListener("click", resetDemo);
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
  }

  try {
    worker = new Worker(new URL("./demo-worker.js", document.currentScript.src), { type: "module" });
    startupTimeout = setTimeout(stop, 45000);
    worker.onerror = stop;
    worker.onmessage = ({ data }) => {
      if (data.fatal) return stop();
      if (data.ready) {
        clearTimeout(startupTimeout);
        restore.then(restored => {
          if (failed) return;
          const message = restored ? "가상 잔고와 모의 주문·체결 기록을 초기화했습니다."
            : "가상 잔고와 모의 거래는 초기화됐습니다. 저장한 미국주식 비중을 불러오지 못했습니다.";
          statusMessage(resetState ? message : readyText, true);
        });
        return;
      }
      const resolve = pending.get(data.id);
      if (!resolve) return;
      pending.delete(data.id);
      resolve(new Response(data.body, { status: data.status, headers: { "Content-Type": "application/json" } }));
    };
    if (resetState?.preferences) {
      restore = demoRequest("/api/preferences", {
        method: "POST", headers: apiHeaders, body: JSON.stringify(resetState.preferences),
      }).then(response => response.ok, () => false);
    }
  } catch {
    stop();
  }

  // The app uses root-relative API paths. Serve them inside this tab, while leaving static assets to Pages.
  window.fetch = (input, options = {}) => {
    if (typeof input !== "string" || !input.startsWith("/api/")) return fetchAsset(input, options);
    return restore.then(() => demoRequest(input, options));
  };
})();
