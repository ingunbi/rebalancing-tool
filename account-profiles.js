"use strict";

(() => {
  const meta = name => document.querySelector(`meta[name="${name}"]`)?.content || "";
  const kinds = ["us", "domestic", "isa", "pension", "irp"];
  const visibleKinds = value => Array.isArray(value) && value.every(kind => kinds.includes(kind)) ? new Set(value) : null;
  const initial = document.querySelector('meta[name="visible-base-accounts"]')?.content;
  const initialVisible = typeof initial === "string" ? visibleKinds(initial === "" ? [] : initial.split(",")) : null;
  let navigation = null;
  // Keep the built-in links as templates, including when a fresh server has no accounts.
  window.isBaseAccountVisible = kind => {
    if (kind === "home") return true;
    const demoSetup = window.browserDemoSetup;
    if (demoSetup?.isBaseAccountVisible) return demoSetup.isBaseAccountVisible(kind);
    if (demoSetup?.isBaseAccountRemoved?.(kind) || navigation?.unlinkedBase.has(kind)) return false;
    const visible = navigation?.visibleBase ?? initialVisible;
    return visible === null || visible.has(kind);
  };
  if (meta("account-profiles") !== "true") return;
  const pageUrl = new URL(location.href);
  const id = meta("account-scope-id");
  const kind = meta("account-scope-kind");
  const active = /^[0-9a-f]{32}$/.test(id) && kinds.includes(kind);
  const scopedRequest = pageUrl.searchParams.has("account") || Boolean(id);
  const fetchHere = window.fetch.bind(window);
  let loadingNavigation = null;

  if (scopedRequest) {
    // The HTML is served with a scope-specific token. Never let API calls from
    // this page use the default account, including a request that lost its query.
    window.fetch = (input, init) => {
      const request = input instanceof Request;
      const url = new URL(request ? input.url : input, pageUrl);
      if (url.origin === pageUrl.origin && (url.pathname.startsWith("/api/") || url.pathname === "/auth/logout")) {
        if (!active) return Promise.reject(new Error("계좌 화면을 다시 열어 주세요."));
        url.searchParams.set("account", id);
        return fetchHere(request ? new Request(url, input) : url.href, init);
      }
      return fetchHere(input, init);
    };
  }

  function profileUrl(profile) {
    if (!/^[0-9a-f]{32}$/.test(profile.id) || !kinds.includes(profile.kind)) {
      throw new Error("계좌 정보를 다시 조회해 주세요.");
    }
    const target = new URL("/", pageUrl);
    target.searchParams.set("account", profile.id);
    target.hash = profile.kind;
    return target.href;
  }

  async function request(path, method, data) {
    const response = await window.fetch(path, {
      method,
      headers: {
        "Content-Type": "application/json",
        "X-Rebalancer-Token": meta("rebalancer-token"),
      },
      ...(data ? { body: JSON.stringify(data) } : {}),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "계좌 정보를 확인하지 못했습니다.");
    return result;
  }

  function loadNavigation() {
    if (scopedRequest && !active) return Promise.resolve();
    if (!loadingNavigation) {
      loadingNavigation = request("/api/account-navigation", "GET").then(result => {
        navigation = {
          names: result.base_names,
          unlinkedBase: new Set(result.base_unlinked || []),
          visibleBase: visibleKinds(result.base_visible),
          order: (navigation?.order?.version || 0) > (result.order?.version || 0) ? navigation.order : result.order,
          profiles: result.profiles.map(profile => ({
            ...profile, defaultName: profile.default_name, href: profileUrl(profile),
          })),
        };
      }).finally(() => { loadingNavigation = null; });
    }
    return loadingNavigation;
  }

  window.accountProfiles = {
    activeId: active ? id : null,
    activeKind: active ? kind : null,
    defaultName: active ? meta("account-scope-name") : "",
    canAdd: !scopedRequest,
    kinds,
    list: () => navigation?.profiles || [],
    baseAccountName: kind => navigation?.names[kind],
    isBaseUnlinked: kind => navigation?.unlinkedBase.has(kind) || false,
    navigationLoaded: () => navigation !== null,
    navigationOrder: () => navigation?.order?.value,
    load: loadNavigation,
    async saveNavigationOrder(value) {
      if (!navigation) await loadNavigation();
      const { entry } = await request("/api/account-navigation", "POST", { value, version: navigation.order?.version || 0 });
      navigation.order = entry;
    },
    async create(kind, name) {
      if (scopedRequest) throw new Error("홈에서 계좌를 추가해 주세요.");
      return profileUrl(await request("/api/account-profiles", "POST", { kind, name }));
    },
  };

  if (active) {
    const hash = pageUrl.hash.slice(1);
    const usAnchors = ["plan-editor", "comparison", "order-plan", "open-orders", "exec"];
    if (hash !== kind && !(kind === "us" && usAnchors.includes(hash))) {
      pageUrl.hash = kind;
      history.replaceState(null, "", pageUrl);
    }
    for (const link of document.querySelectorAll(".nav-link[data-view], .brand[href='#home']")) {
      const view = link.dataset.view || "home";
      link.href = `/#${view}`;
    }
  }
})();
