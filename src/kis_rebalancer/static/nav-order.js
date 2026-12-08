"use strict";
(() => {
  const nav = document.querySelector('.side-nav');
  if (!nav) return;
  const key = 'balance.navigation-order.v1';
  const items = () => [...nav.querySelectorAll('.nav-link[data-view]')];
  const original = items();
  const status = document.createElement('span');
  status.className = 'visually-hidden';
  status.setAttribute('role', 'status');
  nav.after(status);
  function apply(saved) {
    if (!Array.isArray(saved)) return;
    const byId = new Map(original.map(a => [a.dataset.view, a]));
    [...new Set(saved)].forEach(id => { if (byId.has(id)) nav.append(byId.get(id)); });
    original.filter(a => !saved.includes(a.dataset.view)).forEach(a => nav.append(a));
    syncAccountOrder();
  }
  let changed = false, saveQueue = Promise.resolve();
  window.sharedSettings.ready.then(()=>{
    if(!changed)apply(window.sharedSettings.get(key));
  }).catch(e=>{status.textContent=e.message;status.className='nav-save-error';});
  function syncAccountOrder() {
    const order = items().map(a => a.dataset.view);
    for (const id of ['home-accounts', 'home-connections']) {
      const container = document.getElementById(id);
      if (!container) continue;
      const children = [...container.children];
      const kind = child => child.dataset.kind || child.getAttribute('href')?.slice(1);
      order.forEach(view => children.filter(child => kind(child) === view).forEach(child => container.append(child)));
      children.filter(child => !order.includes(kind(child))).forEach(child => container.append(child));
    }
  }
  window.syncAccountOrder = syncAccountOrder;
  syncAccountOrder();
  function save() {
    changed=true;
    syncAccountOrder();
    const order=items().map(a=>a.dataset.view);
    status.className='visually-hidden';
    status.textContent='메뉴 순서를 저장하는 중…';
    saveQueue=saveQueue.catch(()=>{}).then(async()=>{
      try {
        await window.sharedSettings.ready;
        await window.sharedSettings.save(key,order);
        status.textContent='메뉴 순서를 서버에 저장했습니다.';
      } catch(e) {
        status.textContent=e.message;
        status.className='nav-save-error';
        try {await window.sharedSettings.refresh();apply(window.sharedSettings.get(key));}catch{}
      }
    });
  }
  let drag = null, suppressClick = false;
  original.forEach(link => {
    link.draggable = false;
    const grip = document.createElement('span');
    grip.className = 'nav-grip';
    grip.textContent = '⠿';
    grip.tabIndex = 0;
    grip.setAttribute('role', 'button');
    const label = link.querySelector('span').childNodes;
    const name = [...label].map(n => n.nodeType === 3 ? n.textContent : n.tagName === 'SMALL' ? '' : n.textContent).join('').trim();
    grip.setAttribute('aria-label', name + ' 순서 이동');
    grip.title = '드래그 또는 방향키로 메뉴 순서 변경';
    grip.addEventListener('keydown', event => {
      if (!['ArrowUp','ArrowDown','ArrowLeft','ArrowRight'].includes(event.key)) return;
      event.preventDefault(); event.stopPropagation();
      const list = items(), index = list.indexOf(link);
      const next = index + (['ArrowUp','ArrowLeft'].includes(event.key) ? -1 : 1);
      if (next < 0 || next >= list.length) return;
      nav.insertBefore(link, next < index ? list[next] : list[next].nextSibling);
      grip.focus(); save();
    });
    link.append(grip);
  });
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
    const list = items(), from = list.indexOf(drag.link), to = list.indexOf(target);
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
