"use strict";
(() => {
  const nav = document.querySelector('.side-nav');
  if (!nav) return;
  const key = 'balance.navigation-order.v1';
  const profiles = window.accountProfiles;
  const demoSetup = window.browserDemoSetup;
  const unified = profiles?.canAdd || profiles?.activeId;
  const items = () => [...nav.querySelectorAll('.nav-link[data-view], .nav-link[data-account-id]')];
  const visibleItems = () => items().filter(link => !link.hidden);
  const itemId = item => item.dataset.accountId ? `account:${item.dataset.accountId}`
    : item.dataset.view || item.dataset.kind || item.getAttribute('href')?.slice(1);
  const accountKind = link => link.dataset.accountKind || link.dataset.view;
  const savedOrder = () => demoSetup?.navigationOrder ? demoSetup.navigationOrder()
    : profiles?.activeId ? profiles.navigationOrder() : profiles?.navigationOrder() ?? window.sharedSettings.get(key);
  const status = document.createElement('span');
  status.className = 'visually-hidden';
  status.setAttribute('role', 'status');
  nav.after(status);
  function apply(saved) {
    if (!Array.isArray(saved)) return;
    const current = items();
    const byId = new Map(current.map(link => [itemId(link), link]));
    const ordered = [];
    for (const id of saved) {
      if (!byId.has(id)) continue;
      ordered.push(byId.get(id));
      byId.delete(id);
    }
    for (const link of byId.values()) {
      if (!link.dataset.accountId) ordered.push(link);
    }
    for (const link of byId.values()) {
      if (!link.dataset.accountId) continue;
      const previous = ordered.findLastIndex(item => accountKind(item) === accountKind(link));
      ordered.splice(previous < 0 ? ordered.length : previous + 1, 0, link);
    }
    if (ordered.some((link, index) => link !== current[index])) nav.append(...ordered);
    syncAccountOrder();
  }
  let changed = false, saveQueue = Promise.resolve();
  window.sharedSettings.ready.then(()=>{
    if(!changed)apply(savedOrder());
  }).catch(e=>{status.textContent=e.message;status.className='nav-save-error';});
  function syncAccountOrder() {
    const order = items().map(itemId);
    for (const id of ['home-accounts', 'home-connections']) {
      const container = document.getElementById(id);
      if (!container) continue;
      const children = [...container.children];
      order.forEach(id => children.filter(child => itemId(child) === id).forEach(child => container.append(child)));
      children.filter(child => !order.includes(itemId(child))).forEach(child => container.append(child));
    }
  }
  window.syncAccountOrder = syncAccountOrder;
  syncAccountOrder();
  function save() {
    changed=true;
    syncAccountOrder();
    const order=items().map(itemId);
    status.className='visually-hidden';
    status.textContent='메뉴 순서를 저장하는 중…';
    saveQueue=saveQueue.catch(()=>{}).then(async()=>{
      try {
        await window.sharedSettings.ready;
        if (demoSetup?.saveNavigationOrder) {
          demoSetup.saveNavigationOrder(order);
          status.textContent='메뉴 순서를 저장했습니다.';
        } else {
          if (unified) await profiles.saveNavigationOrder(order);
          else await window.sharedSettings.save(key,order);
          status.textContent='메뉴 순서를 서버에 저장했습니다.';
        }
      } catch(e) {
        status.textContent=e.message;
        status.className='nav-save-error';
        try {
          if (unified) await profiles.load();
          else await window.sharedSettings.refresh();
          apply(savedOrder());
        } catch {}
      }
    });
  }
  let drag = null, suppressClick = false;
  function addGrip(link) {
    if (link.querySelector('.nav-grip')) return;
    link.draggable = false;
    const grip = document.createElement('span');
    grip.className = 'nav-grip';
    grip.textContent = '⠿';
    grip.tabIndex = 0;
    grip.setAttribute('role', 'button');
    const label = link.querySelector('span').childNodes;
    const name = [...label].map(n => n.hidden || n.tagName === 'SMALL' ? '' : n.textContent).join('').trim();
    grip.setAttribute('aria-label', name + ' 순서 이동');
    grip.title = '드래그 또는 방향키로 메뉴 순서 변경';
    grip.addEventListener('keydown', event => {
      if (!['ArrowUp','ArrowDown','ArrowLeft','ArrowRight'].includes(event.key)) return;
      event.preventDefault(); event.stopPropagation();
      const list = visibleItems(), index = list.indexOf(link);
      const next = index + (['ArrowUp','ArrowLeft'].includes(event.key) ? -1 : 1);
      if (next < 0 || next >= list.length) return;
      nav.insertBefore(link, next < index ? list[next] : list[next].nextSibling);
      grip.focus(); save();
    });
    link.append(grip);
  }
  items().forEach(addGrip);
  window.refreshAccountNavigation = () => {
    items().forEach(addGrip);
    if (!changed) apply(savedOrder());
  };
  nav.addEventListener('pointerdown', event => {
    const link = event.target.closest('.nav-link');
    if (!link || event.button !== 0 || drag) return;
    if (event.pointerType !== 'mouse' && !event.target.closest('.nav-grip')) return;
    if (event.target.closest('.nav-grip')) event.preventDefault();
    drag = {link, id:event.pointerId, x:event.clientX, y:event.clientY, active:false, before:items()};
  });
  window.addEventListener('pointermove', event => {
    if (!drag || drag.id !== event.pointerId) return;
    if (!drag.active && Math.hypot(event.clientX-drag.x, event.clientY-drag.y) < 6) return;
    if (!drag.active) {
      drag.active = true;
      nav.setPointerCapture(event.pointerId);
      drag.link.classList.add('nav-dragging');
      nav.classList.add('nav-sorting');
    }
    event.preventDefault();
    const target = document.elementFromPoint(event.clientX, event.clientY)?.closest('.nav-link');
    if (!target || target === drag.link || target.parentElement !== nav) return;
    const list = visibleItems(), from = list.indexOf(drag.link), to = list.indexOf(target);
    const rect = target.getBoundingClientRect();
    const horizontal = getComputedStyle(nav).gridTemplateColumns.split(' ').length > 1;
    const point = horizontal ? event.clientX : event.clientY;
    const middle = horizontal ? rect.left + rect.width / 2 : rect.top + rect.height / 2;
    if ((from < to && point >= middle) || (from > to && point <= middle)) {
      nav.insertBefore(drag.link, from < to ? target.nextSibling : target);
    }
  }, {passive:false});
  function finish(event, cancel = false) {
    if (!drag || drag.id !== event.pointerId) return;
    const current = drag; drag = null;
    if (nav.hasPointerCapture(current.id)) nav.releasePointerCapture(current.id);
    current.link.classList.remove('nav-dragging');
    nav.classList.remove('nav-sorting');
    if (!current.active) return;
    if (cancel) current.before.forEach(a => nav.append(a));
    else save();
    suppressClick = true;
    setTimeout(() => { suppressClick = false; }, 0);
  }
  window.addEventListener('pointerup', event => finish(event));
  window.addEventListener('pointercancel', event => finish(event, true));
  nav.addEventListener('click', event => {
    if (suppressClick || event.target.closest('.nav-grip')) {
      event.preventDefault(); event.stopImmediatePropagation();
    }
  }, true);
})();
