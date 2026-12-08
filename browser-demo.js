"use strict";

(() => {
  const fetchAsset = window.fetch.bind(window);
  const pending = new Map();
  let worker;
  let failed = false;
  let nextId = 0;
  let startupTimeout;

  function statusMessage(message) {
    function show() {
      document.getElementById("browser-demo-status").textContent = message;
    }
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", show, { once: true });
    else show();
  }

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
        statusMessage("공개 데모 · 가상 잔고와 시세로 체험하세요. 모의 주문은 이 탭에서만 처리되며 IRP는 비중을 비교할 수 있습니다.");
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
    if (failed) return Promise.resolve(unavailable());
    return new Promise(resolve => {
      const id = ++nextId;
      pending.set(id, resolve);
      worker.postMessage({
        id, path: input, method: options.method || "GET",
        headers: JSON.stringify(Object.fromEntries(new Headers(options.headers))),
        body: options.body || "",
      });
    });
  };
})();
