import { expect, test } from '@playwright/test';

async function openDemo(page, baseURL, account) {
  const origin = new URL(baseURL);
  expect(['127.0.0.1', 'localhost']).toContain(origin.hostname);

  const unexpected = [];
  // The Pages demo handles API requests inside its worker. Only static files
  // should reach the HTTP server. Prevent traffic to any external host.
  await page.context().route(/^https?:\/\//, route => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin === origin.origin && !/^\/(api|auth)(\/|$)/.test(url.pathname)
        && ['GET', 'HEAD'].includes(request.method())) {
      return route.continue();
    }
    unexpected.push(request.url());
    return route.abort();
  });

  await page.goto(`/demo.html#${account}`);
  await expect(page.getByRole('button', { name: '데모 초기화' })).toBeEnabled({ timeout: 45_000 });
  return unexpected;
}

async function demoOverview(page) {
  return page.evaluate(async () => {
    const token = document.querySelector('meta[name="rebalancer-token"]').content;
    const response = await fetch('/api/overview', { headers: { 'X-Rebalancer-Token': token } });
    if (!response.ok) throw new Error(`Overview request failed: ${response.status}`);
    return response.json();
  });
}

test('home shows about twenty million won across the five demo accounts', async ({ page, baseURL }) => {
  const unexpectedRequests = await openDemo(page, baseURL, 'home');
  const total = page.locator('#home-grand-value');
  await expect(total).toHaveText(/^[\d,]+원$/);
  const totalText = await total.innerText();
  const totalWon = Number(totalText.replace(/[,원]/g, ''));
  expect(Math.abs(totalWon - 20_000_000)).toBeLessThan(500_000);
  await expect(page.locator('#home-accounts').getByText('조회 완료', { exact: true })).toHaveCount(5);

  const history = page.getByRole('img', { name: /^총자산 · 원화 평가액 추이/ });
  await expect(history).toHaveAccessibleName(new RegExp(`${totalText}$`));
  expect(unexpectedRequests).toEqual([]);
});

test('the US open-orders shortcut fetches fresh orders and the KR skip link keeps the list visible', async ({ page, baseURL }) => {
  const unexpectedRequests = await openDemo(page, baseURL, 'us');
  const usOrders = page.locator('#orders');
  await expect(usOrders).toBeVisible();
  await expect(usOrders).toHaveText('미체결 주문이 없습니다.');

  // Simulate orders placed outside this tab using only read-only demo responses.
  await page.evaluate(() => {
    const openOrders = new Map([
      ['/api/orders', {
        order_no: 'DEMO-US-OPEN', symbol: 'SPYM', side: 'buy',
        qty: 7, filled_qty: 3, remaining_qty: 4, price: 100,
      }],
      ['/api/domestic/orders/open', {
        order_no: 'DEMO-KR-OPEN', symbol: '069500', side: 'buy',
        qty: 17, filled_qty: 8, remaining_qty: 9, price: 10000,
      }],
    ]);
    const demoFetch = window.fetch.bind(window);
    window.fetch = (url, options) => {
      if (options?.method === 'GET' && openOrders.has(url)) {
        return Promise.resolve(Response.json({ orders: [openOrders.get(url)] }));
      }
      return demoFetch(url, options);
    };
  });

  await page.getByRole('link', { name: '미체결 주문', exact: true }).click();
  await expect(page).toHaveURL(/#open-orders$/);
  await expect(usOrders.getByRole('cell', { name: 'DEMO-US-OPEN', exact: true })).toBeVisible();
  await expect(usOrders.locator('[data-label="미체결 수량"]')).toHaveText('4');

  await page.locator('.nav-link[data-view="domestic"]').click();
  const domesticOrders = page.locator('#kr-open-orders');
  const domesticOrder = domesticOrders.getByRole('cell', { name: 'DEMO-KR-OPEN', exact: true });
  await expect(domesticOrder).toBeVisible();
  const skipLink = page.getByRole('link', { name: '본문으로 바로 가기' });
  await skipLink.focus();
  await skipLink.press('Enter');
  await expect(page).toHaveURL(/#main-content$/);
  await expect(page.locator('body')).toHaveAttribute('data-view', 'domestic');
  await expect(domesticOrder).toBeVisible();
  await expect(domesticOrders.locator('[data-label="미체결 수량"]')).toHaveText('9');
  expect(unexpectedRequests).toEqual([]);
});

test('US demo adds and removes targets, groups dollar amounts, and restores saved settings', async ({ page, baseURL }) => {
  const unexpectedRequests = await openDemo(page, baseURL, 'us');
  const editor = page.locator('#preferences-form');
  const chart = page.locator('#allocation-chart');
  const editorStatus = editor.locator('#editor-message');
  const cashMode = editor.getByRole('combobox', { name: '현금 사용 방식' });
  const cash = editor.getByLabel('사용 금액 (USD)', { exact: true });
  const limit = editor.getByLabel('총매수 한도 (USD)', { exact: true });
  const compare = editor.getByRole('button', { name: '이 설정으로 다시 비교', exact: true });
  const save = editor.getByRole('button', { name: '저장하고 다시 비교', exact: true });
  const weight = symbol => editor.getByLabel(`${symbol} 목표 비중 (%)`, { exact: true });
  const add = editor.locator('#us-target-add');

  await expect(chart.getByText('SPYM', { exact: true })).toBeVisible();
  await expect(weight('SPYM')).toHaveValue(/^50(?:\.0+)?$/);
  await expect(weight('IEF')).toHaveValue(/^25(?:\.0+)?$/);
  await expect(weight('IAU')).toHaveValue(/^15(?:\.0+)?$/);
  await expect(weight('QQQ')).toHaveCount(0);

  await expect(add).toBeHidden();
  await editor.locator('#us-advanced > summary').click();
  await add.click();
  const ticker = editor.locator('#us-target-symbol');
  await expect(ticker).toBeFocused();
  await ticker.fill('qqq');
  await ticker.press('Enter');
  await expect(weight('QQQ')).toHaveValue('0');
  await editor.getByRole('button', { name: 'IAU 목표 종목 삭제', exact: true }).click();
  await expect(weight('IAU')).toHaveCount(0);

  await weight('QQQ').fill('15');
  await weight('SPYM').fill('45.25');
  await expect(editor.locator('#weight-total')).toHaveText('85.25%');
  await expect(editor.locator('#target-cash-weight')).toHaveText('14.75%');
  await expect(editorStatus).toContainText('종목을 변경한 뒤 먼저 비교해 주세요.');
  await expect(save).toBeDisabled();

  await cashMode.selectOption('amount');
  await cash.clear();
  await cash.pressSequentially('100000.50');
  await expect(cash).toHaveValue('100,000.50');
  await expect(compare).toBeDisabled();

  await cash.fill('100.50');
  await limit.pressSequentially('12345.67');
  await expect(limit).toHaveValue('12,345.67');
  await compare.click();
  await expect(chart.getByText('QQQ', { exact: true })).toBeVisible();
  await expect(chart.getByText('IAU', { exact: true })).toHaveCount(0);
  await expect(save).toBeEnabled();

  await save.click();
  await expect(editorStatus).toHaveText('설정을 저장하고 다시 비교했습니다.');
  await page.reload();

  await expect(chart.getByText('QQQ', { exact: true })).toBeVisible({ timeout: 45_000 });
  await expect(weight('QQQ')).toHaveValue('15');
  await expect(weight('SPYM')).toHaveValue('45.25');
  await expect(weight('IEF')).toHaveValue(/^25(?:\.0+)?$/);
  await expect(weight('IAU')).toHaveCount(0);
  await expect(cashMode).toHaveValue('amount');
  await expect(cash).toHaveValue('100.50');
  await expect(limit).toHaveValue('12,345.67');
  expect(unexpectedRequests).toEqual([]);
});

test('ISA demo groups whole-won amounts and uses them in the comparison', async ({ page, baseURL }) => {
  const unexpectedRequests = await openDemo(page, baseURL, 'isa');
  const editor = page.locator('#irp-form');
  const results = page.locator('#irp-results');
  const cash = editor.getByLabel('계산에 포함할 총현금 (원)', { exact: true });
  const limit = editor.getByLabel('총매수 한도 (원)', { exact: true });

  await expect(results).toBeVisible();
  await editor.getByRole('combobox', { name: '현금 사용 방식' }).selectOption('simulation');
  await cash.clear();
  await cash.pressSequentially('1000000');
  await limit.pressSequentially('300000');
  await expect(cash).toHaveValue('1,000,000');
  await expect(limit).toHaveValue('300,000');

  await editor.getByRole('button', { name: '이 설정으로 다시 비교', exact: true }).click();
  await expect(results).toBeVisible();
  await expect(results.locator('#irp-result-basis')).toContainText('입금 예정 금액을 가정한 비교');
  expect(unexpectedRequests).toEqual([]);
});

test('all five accounts share the advanced editor layout and target actions', async ({ page, baseURL }) => {
  await page.setViewportSize({ width: 390, height: 900 });
  const unexpectedRequests = await openDemo(page, baseURL, 'us');

  for (const view of ['us', 'domestic', 'isa', 'pension', 'irp']) {
    await test.step(view, async () => {
      const nav = page.locator(`.nav-link[data-view="${view}"]`);
      if (view !== 'us') await nav.click();
      await expect(nav).toHaveAttribute('aria-current', 'page');

      const us = view === 'us';
      const prefix = us ? 'us' : 'irp';
      const advanced = page.locator(`#${prefix}-advanced`);
      const entry = advanced.locator(`#${prefix}-target-entry`);
      const rows = advanced.locator('.target-editors > .target-editor');
      const limit = page.locator(us ? '#buy-limit' : '#irp-buy-limit');
      await expect(advanced.locator('summary')).toBeVisible();
      await expect(advanced).not.toHaveAttribute('open', '');
      await advanced.locator('summary').click();
      await expect(advanced.getByRole('heading', { level: 3 })).toHaveText(['목표 종목', '비교 옵션']);
      await expect(advanced.locator('.advanced-actions button')).toHaveText([
        '기본 종목·비중 불러오기', '+ 종목 추가',
      ]);
      await expect(advanced.locator('.advanced-option-fields label > span')).toHaveText([
        '예상 매매 비용률 (%)',
        '허용 비중 오차 (%p)',
        us ? '최소 거래금액 (USD)' : '최소 거래금액 (원)',
        '목표 밖 보유 종목',
        view === 'irp' ? '비교 가격' : '주문 가격',
      ]);
      await expect(rows.first().locator('.editor-field')).toHaveCount(2);

      await limit.fill('1234');
      await advanced.getByRole('button', { name: '기본 종목·비중 불러오기' }).click();
      await expect(limit).toHaveValue('1,234');
      const count = await rows.count();

      await expect(entry).toBeHidden();
      await advanced.getByRole('button', { name: '+ 종목 추가', exact: true }).click();
      await expect(entry).toBeVisible();
      await expect(entry.locator('.editor-field')).toHaveCount(2);
      const symbol = entry.locator(`#${prefix}-target-symbol`);
      await expect(symbol).toBeFocused();
      await symbol.fill(us ? 'QQQ' : '123456');
      await entry.getByRole('button', { name: '추가', exact: true }).click();
      await expect(entry).toBeHidden();
      await expect(rows).toHaveCount(count + 1);
      await rows.last().getByRole('button', { name: /삭제/ }).click();
      await expect(rows).toHaveCount(count);
      expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBe(390);
    });
  }

  expect(unexpectedRequests).toEqual([]);
});

test('US demo compares a hypothetical deposit without enabling execution and restores comparison settings', async ({ page, baseURL }) => {
  const unexpectedRequests = await openDemo(page, baseURL, 'us');
  const editor = page.locator('#preferences-form');
  const advanced = editor.locator('#us-advanced');
  const cashMode = editor.getByRole('combobox', { name: '현금 사용 방식' });
  const cash = editor.locator('#cash-value');
  const minimum = editor.locator('#us-min-trade');
  const status = editor.locator('#editor-message');

  await cashMode.selectOption('simulation');
  await cash.fill('123456.78');
  await advanced.locator('summary').click();
  await advanced.locator('#us-fee').fill('0.4');
  await advanced.locator('#us-band').fill('1.5');
  await minimum.fill('1000');
  await advanced.locator('#us-order-price-mode').selectOption('best');
  await editor.getByRole('button', { name: '저장하고 다시 비교', exact: true }).click();
  await expect(status).toHaveText('설정을 저장하고 다시 비교했습니다.');
  await expect(page.locator('#plan-meta')).toContainText('입금 예정 금액을 가정한 비교');
  await expect(page.locator('#stat-cash-sub')).toContainText('가정 현금 $123,456.78');
  await expect(page.locator('#execute')).toBeDisabled();

  await page.reload();
  await expect(page.locator('#plan-meta')).toContainText('입금 예정 금액을 가정한 비교', { timeout: 45_000 });
  await expect(cashMode).toHaveValue('simulation');
  await expect(cash).toHaveValue('123,456.78');
  await advanced.locator('summary').click();
  await expect(advanced.locator('#us-fee')).toHaveValue('0.4');
  await expect(advanced.locator('#us-band')).toHaveValue('1.5');
  await expect(minimum).toHaveValue('1,000');
  await expect(advanced.locator('#us-order-price-mode')).toHaveValue('best');
  await expect(page.locator('#execute')).toBeDisabled();
  expect(unexpectedRequests).toEqual([]);
});

test('the demo defaults to the current price and restores optional opposing quote choices', async ({ page, baseURL }) => {
  const unexpectedRequests = await openDemo(page, baseURL, 'us');
  const usPrice = page.locator('#us-order-price-mode');
  const krPrice = page.locator('#kr-order-price-mode');
  const usSummary = page.locator('#us-advanced > summary');
  const krSummary = page.locator('#irp-advanced > summary');
  const krResults = page.locator('#irp-results');
  const goTo = view => page.locator(`.nav-link[data-view="${view}"]`).click();

  await expect(page.locator('#settings-note')).toContainText('현재가 지정가');
  await usSummary.click();
  await expect(usPrice).toHaveValue('current');
  await expect(usPrice.locator('option[value="current"]')).toHaveText('현재가 지정가 (기본)');
  await expect(usPrice.locator('option[value="best"]')).toHaveText(/상대 1호가 지정가/);
  await usPrice.selectOption('best');
  await page.locator('#save-preferences').click();
  await expect(page.locator('#editor-message')).toHaveText('설정을 저장하고 다시 비교했습니다.');
  await expect(page.locator('#settings-note')).toContainText('상대 1호가 지정가');

  for (const view of ['domestic', 'isa', 'pension', 'irp']) {
    await test.step(view, async () => {
      await goTo(view);
      await expect(krResults).toBeVisible();
      await krSummary.click();
      await expect(krPrice).toHaveValue('current');

      if (view === 'irp') {
        await expect(krResults.locator('#irp-result-basis')).toContainText('현재가 참고 지정가');
        await expect(page.locator('#kr-order-prepare')).toBeHidden();
      } else {
        await expect(krPrice.locator('option[value="current"]')).toHaveText('현재가 지정가 (기본)');
        await expect(krPrice.locator('option[value="best"]')).toHaveText(/상대 1호가 지정가/);
      }
    });
  }

  await goTo('domestic');
  const prepare = page.locator('#kr-order-prepare');
  const order = page.getByRole('dialog', { name: '주문 확인' });
  const cancel = order.getByRole('button', { name: '취소', exact: true });
  await prepare.click();
  await expect(order.locator('#kr-order-review')).toContainText('현재가 지정가');
  await cancel.click();

  await krSummary.click();
  await krPrice.selectOption('best');
  await prepare.click();
  await expect(order.locator('#kr-order-review')).toContainText('상대 1호가 지정가');
  await cancel.click();
  await page.locator('#irp-band').fill('4.25');
  await page.locator('#irp-min-trade').fill('12345');
  await page.locator('#irp-unmanaged').selectOption('sell');
  await page.locator('#irp-save').click();
  await expect(page.locator('#irp-message')).toContainText('설정을 서버에 저장했습니다.');

  await page.reload();
  await expect(krResults).toBeVisible({ timeout: 45_000 });
  await krSummary.click();
  await expect(krPrice).toHaveValue('best');
  await expect(page.locator('#irp-band')).toHaveValue('4.25');
  await expect(page.locator('#irp-min-trade')).toHaveValue('12,345');
  await expect(page.locator('#irp-unmanaged')).toHaveValue('sell');

  await goTo('isa');
  await expect(krResults).toBeVisible();
  await krSummary.click();
  await expect(krPrice).toHaveValue('current');
  await expect(page.locator('#irp-band')).toHaveValue('0');
  await expect(page.locator('#irp-min-trade')).toHaveValue('0');

  await goTo('us');
  await usSummary.click();
  await expect(usPrice).toHaveValue('best');
  expect(unexpectedRequests).toEqual([]);
});

test('KR demo compares a percent of cash and respects the same trade band', async ({ page, baseURL }) => {
  const unexpectedRequests = await openDemo(page, baseURL, 'domestic');
  const editor = page.locator('#irp-form');
  const advanced = editor.locator('#irp-advanced');
  const results = page.locator('#irp-results');
  const compare = editor.getByRole('button', { name: '이 설정으로 다시 비교', exact: true });
  const tradeCount = results.locator('#kr-trade-count');

  for (const view of ['domestic', 'isa', 'pension', 'irp']) {
    await test.step(view, async () => {
      const nav = page.locator(`.nav-link[data-view="${view}"]`);
      if (view !== 'domestic') await nav.click();
      await expect(nav).toHaveAttribute('aria-current', 'page');
      await expect(results).toBeVisible();
      const settled = Number((await page.locator('#kr-stat-cash').innerText()).replace(/[,원]/g, ''));
      expect(settled).toBeGreaterThan(0);

      await editor.getByRole('combobox', { name: '현금 사용 방식' }).selectOption('percent');
      await editor.locator('#irp-cash').fill('50');
      await expect(editor.locator('#irp-cash-value-label')).toContainText('%');
      await compare.click();
      await expect(results).toBeVisible();
      await expect(page.locator('#kr-stat-cash-sub')).toContainText(`사용할 현금 ${Math.floor(settled / 2).toLocaleString('ko-KR')}원`);
      await expect(tradeCount).not.toHaveText('0종목');

      await advanced.locator('summary').click();
      await advanced.locator('#irp-band').fill('100');
      await compare.click();
      await expect(tradeCount).toHaveText('0종목');

      if (view === 'irp') {
        await advanced.locator('#irp-band').fill('0');
        await advanced.locator('#kr-order-price-mode').selectOption('best');
        await expect(results.locator('#irp-result-basis')).toContainText('상대 1호가 참고 지정가');
        await expect(page.locator('#kr-order-prepare')).toBeHidden();
      }
    });
  }

  expect(unexpectedRequests).toEqual([]);
});

test('KR demo buy-only uses cash without selling and keeps IRP comparison-only', async ({ page, baseURL }) => {
  const unexpectedRequests = await openDemo(page, baseURL, 'domestic');
  const editor = page.locator('#irp-form');
  const advanced = editor.locator('#irp-advanced');
  const noSell = advanced.locator('#irp-no-sell');
  const results = page.locator('#irp-results');
  const rows = results.locator('#irp-trades');
  const cash = editor.getByLabel('계산에 포함할 총현금 (원)', { exact: true });
  const compare = editor.getByRole('button', { name: '이 설정으로 다시 비교', exact: true });
  const save = editor.getByRole('button', { name: '저장하고 다시 비교', exact: true });
  const firstWeight = editor.locator('#irp-targets input[data-field="weight"]').first();
  const prepare = page.locator('#kr-order-prepare');
  const wonAmount = async selector => Number((await page.locator(selector).innerText()).replace(/[,원]/g, ''));

  for (const account of ['domestic', 'isa', 'pension', 'irp']) {
    await test.step(account, async () => {
      const nav = page.locator(`.nav-link[data-view="${account}"]`);
      if (account !== 'domestic') await nav.click();
      await expect(nav).toHaveAttribute('aria-current', 'page');
      await expect(advanced).not.toHaveAttribute('open', '');
      await advanced.locator('summary').click();
      await expect(noSell).not.toBeChecked();
      await editor.getByRole('combobox', { name: '현금 사용 방식' }).selectOption('amount');
      await cash.fill('100000');
      if (account === 'irp') {
        await firstWeight.fill('44');
        await save.click();
        await expect(editor.locator('#irp-message')).toContainText('설정을 서버에 저장했습니다.');
      } else {
        await compare.click();
      }
      await expect(results).toBeVisible();
      await expect(rows.locator('.tag.sell').first()).toBeVisible();

      await advanced.getByText('매도 없이 매수만', { exact: true }).click();
      await expect(noSell).toBeChecked();
      await expect(results.locator('#irp-result-basis')).toContainText('매도 없이 매수만');
      await expect(rows.locator('.tag.sell')).toHaveCount(0);
      await expect(rows.locator('.tag.buy').first()).toBeVisible();
      await expect(cash).toHaveValue('100,000');
      const cost = await wonAmount('#kr-stat-buy') + await wonAmount('#kr-estimated-fees');
      expect(cost).toBeGreaterThan(0);
      expect(cost).toBeLessThanOrEqual(100000);

      if (account === 'irp') {
        await expect(prepare).toBeHidden();
      } else {
        await prepare.click();
        const order = page.getByRole('dialog', { name: '주문 확인' });
        await expect(order).toBeVisible();
        await expect(order.locator('#kr-order-review')).toContainText('매도 없이 매수만');
        await expect(order.locator('#kr-order-review-list .tag.buy').first()).toBeVisible();
        await expect(order.locator('#kr-order-review-list .tag.sell')).toHaveCount(0);
        await order.getByRole('button', { name: '취소', exact: true }).click();
        await expect(order).toBeHidden();
      }
    });
  }

  await page.reload();
  await expect(results).toBeVisible({ timeout: 45_000 });
  await advanced.locator('summary').click();
  await expect(noSell).not.toBeChecked();
  await expect(firstWeight).toHaveValue('44');
  await expect(cash).toHaveValue('100,000');
  await expect(rows.locator('.tag.sell').first()).toBeVisible();
  expect(unexpectedRequests).toEqual([]);
});

test('first-connection demo opens all five forms with isolated sample accounts', async ({ page, baseURL }) => {
  const unexpectedRequests = await openDemo(page, baseURL, 'us');
  const usEditor = page.locator('#preferences-form');
  const usWeight = usEditor.getByLabel('SPYM 목표 비중 (%)', { exact: true });
  const krEditor = page.locator('#irp-form');
  const krLimit = krEditor.locator('#irp-buy-limit');
  const selectAccount = view => page.locator(`.nav-link[data-view="${view}"]`).click();
  const demoPreferences = () => page.evaluate(() => Object.fromEntries(
    Object.entries(localStorage).filter(([key]) => key === 'balance.public-demo.us-preferences.v1' || key.includes('.draft.v1.')),
  ));

  await usWeight.fill('45');
  await usEditor.getByRole('button', { name: '저장하고 다시 비교', exact: true }).click();
  await expect(usEditor.locator('#editor-message')).toHaveText('설정을 저장하고 다시 비교했습니다.');
  await selectAccount('domestic');
  await krLimit.fill('1234');
  await krEditor.getByRole('button', { name: '저장하고 다시 비교', exact: true }).click();
  await expect(krEditor.locator('#irp-message')).toContainText('설정을 서버에 저장했습니다.');
  const ordinaryDemoPreferences = await demoPreferences();
  expect(Object.keys(ordinaryDemoPreferences)).toHaveLength(2);
  await expect(page.locator('#browser-demo-setup-link')).toHaveAttribute('href', /[?]setup=1(?:#|$)/);

  await page.goto('/demo.html?setup=1#home');
  await expect(page.getByRole('button', { name: '연결 체험 다시 시작', exact: true })).toBeEnabled({ timeout: 45_000 });
  const nav = page.getByRole('navigation', { name: '계좌 화면', exact: true });
  const cards = page.locator('#home-accounts .home-account-card');
  await expect(nav.locator('.nav-link:visible')).toHaveCount(1);
  await expect(cards).toHaveCount(0);
  const emptyOverview = await demoOverview(page);
  expect(emptyOverview.summary).toMatchObject({ configured_count: 0, available_count: 0, unconfigured_count: 0 });
  expect(emptyOverview.currency_totals.every(total => total.total_value === null)).toBe(true);
  expect(emptyOverview.combined_total).toBeNull();
  await expect(page.locator('#history-chart')).toBeHidden();
  await page.goto('/demo.html?setup=1#us');
  await expect(page).toHaveURL(/[?]setup=1#home$/);
  await expect(page.getByRole('button', { name: '연결 체험 다시 시작', exact: true })).toBeEnabled({ timeout: 45_000 });
  const setupNames = { us: '첫 해외 계좌', isa: '첫 절세 계좌' };
  const defaultNames = { us: '미국주식', domestic: '국내주식', isa: 'ISA', pension: '연금저축', irp: '퇴직연금 IRP' };
  const accountNumbers = new Set();
  const addAccount = page.locator('#home-view').getByRole('button', { name: /계좌 추가$/ });
  const addDialog = page.getByRole('dialog', { name: '계좌 추가', exact: true });
  const addType = addDialog.getByRole('combobox', { name: '계좌 유형', exact: true });
  const addName = addDialog.getByRole('textbox', { name: '계좌 이름', exact: true });

  for (const [view, productCode] of [['us', '01'], ['domestic', '01'], ['isa', '01'], ['pension', '22'], ['irp', '29']]) {
    await test.step(view, async () => {
      const us = view === 'us';
      if (!us) await selectAccount('home');
      await addAccount.click();
      await expect(addDialog).toBeVisible();
      await expect(addType.locator('option')).toHaveCount(5);
      await addType.selectOption(view);
      const chosenName = setupNames[view] || '';
      await addName.fill(chosenName);
      await addDialog.getByRole('button', { name: '계좌 추가', exact: true }).click();
      await expect(addDialog).toBeHidden();
      await expect(page).toHaveURL(new RegExp(`[?]setup=1&account=[^#]+#${view}$`));
      const id = new URL(page.url()).searchParams.get('account');
      expect(id).toBeTruthy();
      const accountLink = nav.locator(`[data-account-id="${id}"]`);
      const prefix = us ? 'us-connect' : 'pension-connect';
      const form = page.locator(`#${prefix}`);
      const accountNumber = form.locator(`#${prefix}-account`);
      const appKey = form.locator(`#${prefix}-key`);
      const appSecret = form.locator(`#${prefix}-secret`);
      const accountName = form.getByRole('textbox', { name: '계좌 이름', exact: true });
      const environment = form.getByRole('combobox', { name: '거래 환경' });
      const connectedView = page.locator(us ? '#plan-view' : '#account-data');
      await expect(form).toBeVisible();
      await expect(connectedView).toBeHidden();
      if (us) {
        await selectAccount('home');
        const added = page.locator('#home-accounts [data-kind="us"]');
        await expect(added.locator('.home-state')).toHaveText('연결 전');
        const pending = await demoOverview(page);
        expect(pending.accounts).toEqual([]);
        expect(pending.profile_accounts).toEqual([expect.objectContaining({ id, configured: false, totals: null })]);
        expect(pending.summary).toMatchObject({ configured_count: 0, available_count: 0, unconfigured_count: 1 });
        await added.getByRole('link', { name: `${chosenName} API 연결`, exact: true }).click();
        await expect(form).toBeVisible();
      }
      await expect(accountName).toBeEditable();
      await expect(accountName).toHaveValue(chosenName);
      await expect(accountLink).toContainText(chosenName || defaultNames[view]);
      await expect(accountNumber).toHaveValue(new RegExp(`^\\d{8}-${productCode}$`));
      const number = (await accountNumber.inputValue()).split('-')[0];
      expect(number).not.toBe('00000000');
      expect(accountNumbers.has(number)).toBe(false);
      accountNumbers.add(number);
      await expect(appKey).toHaveValue('DEMO_APP_KEY');
      await expect(appSecret).toHaveValue('DEMO_APP_SECRET');
      for (const field of [accountNumber, appKey, appSecret]) {
        await expect(field).toHaveJSProperty('readOnly', true);
      }
      if (us || view === 'domestic') {
        await expect(environment).toBeVisible();
        await expect(environment).toBeDisabled();
        await expect(environment).toHaveValue('mock');
      } else {
        await expect(environment).toBeHidden();
      }

      const connectedName = us ? '수정한 첫 해외 계좌' : chosenName;
      if (us) await accountName.fill(connectedName);
      await form.locator('button[type="submit"]').click();
      await expect(form).toBeHidden();
      await expect(connectedView).toBeVisible();
      await expect(accountLink).toContainText(connectedName || defaultNames[view]);
      await expect(page.locator(us ? '#portfolio-name' : '#account-title')).toContainText(connectedName || defaultNames[view]);

      if (us) {
        await expect(usWeight).toHaveValue(/^50(?:\.0+)?$/);
        await usWeight.fill('55');
        await usEditor.getByRole('button', { name: '저장하고 다시 비교', exact: true }).click();
        await expect(usEditor.locator('#editor-message')).toHaveText('설정을 저장하고 다시 비교했습니다.');
      } else if (view === 'domestic') {
        await expect(krLimit).toHaveValue('');
        await krLimit.fill('2345');
        await krEditor.getByRole('button', { name: '저장하고 다시 비교', exact: true }).click();
        await expect(krEditor.locator('#irp-message')).toContainText('설정을 서버에 저장했습니다.');
      } else if (view === 'irp') {
        await expect(page.locator('#kr-order-prepare')).toBeHidden();
      }
    });
  }

  await page.getByRole('button', { name: '연결 체험 다시 시작', exact: true }).click();
  await expect(page).toHaveURL(/[?]setup=1#home$/);
  await expect(page.getByRole('button', { name: '연결 체험 다시 시작', exact: true })).toBeEnabled({ timeout: 45_000 });
  await expect(nav.locator('.nav-link:visible')).toHaveCount(1);
  await expect(cards).toHaveCount(0);
  const back = page.getByRole('link', { name: '일반 데모로 돌아가기', exact: true });
  await back.click();
  await expect(cards).toHaveCount(5, { timeout: 45_000 });
  expect(new URL(page.url()).searchParams.has('setup')).toBe(false);

  await selectAccount('us');
  await expect(usWeight).toHaveValue('45');
  await expect(page.locator('.nav-link[data-view="us"]')).toContainText('미국주식');
  await expect(page.locator('.nav-link[data-view="us"]')).not.toContainText('첫 해외 계좌');
  await expect(page.locator('.nav-link[data-view="isa"]')).not.toContainText('첫 절세 계좌');
  await selectAccount('domestic');
  await expect(krLimit).toHaveValue('1,234');
  expect(await demoPreferences()).toEqual(ordinaryDemoPreferences);
  expect(unexpectedRequests).toEqual([]);
});

test('first-connection demo retains previously linked and registered base accounts', async ({ page, baseURL }) => {
  const unexpectedRequests = await openDemo(page, baseURL, 'home');
  await page.evaluate(() => sessionStorage.setItem('balance.public-demo.setup.v1', JSON.stringify({
    base: {
      linked: ['us'],
      settings: {
        'balance.account-name.v1.us': '기존 가상 해외 계좌',
        'balance.account-name.v1.domestic': '기존 연결 대기 국내 계좌',
      },
      preferences: null,
    },
    accounts: [],
  })));
  await page.goto('/demo.html?setup=1#home');
  await expect(page.getByRole('button', { name: '연결 체험 다시 시작', exact: true })).toBeEnabled({ timeout: 45_000 });
  const nav = page.getByRole('navigation', { name: '계좌 화면', exact: true });
  const cards = page.locator('#home-accounts .home-account-card');
  const usLink = nav.locator('.nav-link[data-view="us"]');
  const domesticLink = nav.locator('.nav-link[data-view="domestic"]');
  await expect(cards).toHaveCount(2);
  await expect(nav.locator('.nav-link:visible')).toHaveCount(3);
  await expect(usLink).toContainText('기존 가상 해외 계좌');
  await expect(domesticLink).toContainText('기존 연결 대기 국내 계좌');
  await usLink.click();
  await expect(page.locator('#plan-view')).toBeVisible();
  await expect(page.locator('#us-connect')).toBeHidden();
  await domesticLink.click();
  await expect(page.locator('#pension-connect')).toBeVisible();
  await expect(page.getByRole('button', { name: '연결 전 계좌 삭제', exact: true })).toBeVisible();
  expect(unexpectedRequests).toEqual([]);
});

test('first-connection demo lists accounts of the same type together with separate targets', async ({ page, baseURL }) => {
  const unexpectedRequests = await openDemo(page, baseURL, 'us');
  const ordinaryWeight = '47';
  const editor = page.locator('#preferences-form');
  const weight = editor.getByLabel('SPYM 목표 비중 (%)', { exact: true });
  const extraTargetWeight = editor.getByLabel('QQQ 목표 비중 (%)', { exact: true });
  const saveTargets = editor.getByRole('button', { name: '저장하고 다시 비교', exact: true });
  const editorMessage = editor.locator('#editor-message');
  const sidebar = page.getByRole('complementary', { name: '주 메뉴', exact: true });
  const nav = sidebar.getByRole('navigation', { name: '계좌 화면', exact: true });
  const navHome = nav.locator('.nav-link[data-view="home"]');
  const otherUsLinks = nav.locator('.nav-link[data-account-kind="us"][data-account-id]');
  const activeLink = nav.locator('a[aria-current="page"]');
  const addAccount = page.locator('#home-view').getByRole('button', { name: /계좌 추가$/ });
  const addDialog = page.getByRole('dialog', { name: '계좌 추가', exact: true });
  const form = page.locator('#us-connect');
  const accountNumber = form.locator('#us-connect-account');
  const accountCards = page.locator('#home-accounts .home-account-card[data-kind="us"]');
  const cardNamed = name => accountCards.filter({ has: page.getByRole('heading', { name, exact: true }) });
  const firstName = '장기 해외 주식';
  const initialSecondName = '단기 해외 주식';
  const secondName = '비상금 해외 주식';

  const save = async () => {
    await saveTargets.click();
    await expect(editorMessage).toHaveText('설정을 저장하고 다시 비교했습니다.');
  };
  const saveWeight = async next => {
    await weight.fill(next);
    await save();
  };
  const openNewAccount = async name => {
    await addAccount.click();
    await expect(addDialog).toBeVisible();
    await addDialog.getByRole('combobox', { name: '계좌 유형', exact: true }).selectOption('us');
    await addDialog.getByRole('textbox', { name: '계좌 이름', exact: true }).fill(name);
    await addDialog.getByRole('button', { name: '계좌 추가', exact: true }).click();
    await expect(form).toBeVisible();
    await expect(form.getByRole('textbox', { name: '계좌 이름', exact: true })).toHaveValue(name);
  };
  const connect = async name => {
    await form.locator('button[type="submit"]').click();
    await expect(form).toBeHidden();
    await expect(page.locator('#portfolio-name')).toContainText(name);
    await expect(page.locator('#plan-view')).toBeVisible();
  };

  await saveWeight(ordinaryWeight);
  await page.goto('/demo.html?setup=1#home');
  await expect(page.getByRole('button', { name: '연결 체험 다시 시작', exact: true })).toBeEnabled({ timeout: 45_000 });
  await openNewAccount('');
  await expect(page).toHaveURL(/[?]setup=1&account=[^#]+#us$/);
  const firstUrl = page.url();
  const firstAccountId = new URL(firstUrl).searchParams.get('account');
  expect(firstAccountId).toBeTruthy();
  const navFirst = otherUsLinks.and(nav.locator(`[data-account-id="${firstAccountId}"]`));
  await expect(navFirst).toContainText('미국주식');
  await expect(navFirst.locator('.nav-account-custom')).toHaveText('미국주식');
  await expect(accountNumber).toHaveValue(/^\d{8}-01$/);
  const firstAccountNumber = await accountNumber.inputValue();
  await form.getByRole('textbox', { name: '계좌 이름', exact: true }).fill(firstName);
  await connect(firstName);
  await expect(weight).toHaveValue(/^50(?:\.0+)?$/);
  await saveWeight('45');

  await navHome.click();
  await openNewAccount('');
  await expect(page).toHaveURL(/[?]setup=1&account=[^#]+#us$/);
  await expect(accountNumber).toHaveValue(/^\d{8}-01$/);
  await expect(accountNumber).not.toHaveValue(firstAccountNumber);
  await expect(accountNumber).toHaveJSProperty('readOnly', true);
  const secondAccountId = new URL(page.url()).searchParams.get('account');
  expect(secondAccountId).toBeTruthy();
  const navSecond = otherUsLinks.and(nav.locator(`[data-account-id="${secondAccountId}"]`));
  const secondUrl = new URL(firstUrl);
  secondUrl.searchParams.set('account', secondAccountId);
  await expect(navSecond.locator('.nav-account-custom')).toHaveText('미국주식 2');
  await form.getByRole('textbox', { name: '계좌 이름', exact: true }).fill(initialSecondName);
  await connect(initialSecondName);
  await expect(sidebar.getByRole('navigation')).toHaveCount(1);
  await expect(sidebar.getByText('추가 계좌', { exact: true })).toHaveCount(0);
  await expect(navFirst).toContainText(firstName);
  await expect(navSecond).toContainText(initialSecondName);
  await expect(navSecond).toHaveAttribute('aria-current', 'page');
  await expect(otherUsLinks.first()).toHaveAttribute('data-account-id', firstAccountId);
  await expect(otherUsLinks.last()).toHaveAttribute('data-account-id', secondAccountId);
  await expect(navSecond.locator('svg path')).toHaveAttribute('d', await navFirst.locator('svg path').getAttribute('d'));
  await expect(navSecond.locator('small')).toHaveText(await navFirst.locator('small').innerText());
  await expect(navFirst.locator('.nav-grip')).toBeVisible();
  await expect(navSecond.locator('.nav-grip')).toBeVisible();
  await expect.poll(() => navFirst.evaluate(link => link.href)).toBe(firstUrl);
  await expect(activeLink).toHaveCount(1);
  await expect(weight).toHaveValue(/^50(?:\.0+)?$/);
  await editor.locator('#us-advanced > summary').click();
  await editor.locator('#us-target-add').click();
  const ticker = editor.locator('#us-target-symbol');
  await ticker.fill('QQQ');
  await ticker.press('Enter');
  await extraTargetWeight.fill('8');
  await weight.fill('42');
  await editor.getByRole('button', { name: '이 설정으로 다시 비교', exact: true }).click();
  await expect(saveTargets).toBeEnabled();
  await save();

  await page.getByRole('button', { name: '계좌 이름 수정', exact: true }).click();
  const rename = page.getByRole('dialog', { name: '계좌 이름 수정', exact: true });
  const nameField = rename.getByRole('textbox', { name: '계좌 이름', exact: true });
  await expect(nameField).toHaveValue(initialSecondName);
  await nameField.fill(secondName);
  await rename.getByRole('button', { name: '이름 저장', exact: true }).click();
  await expect(rename).toBeHidden();
  await expect(page.locator('#portfolio-name')).toContainText(secondName);
  await expect(navFirst).toContainText(firstName);
  await expect(navSecond).toContainText(secondName);
  await expect(navSecond).not.toContainText(initialSecondName);
  await expect(navSecond).toHaveAttribute('aria-current', 'page');

  await navSecond.locator('.nav-grip').press('ArrowUp');
  await expect(otherUsLinks.first()).toHaveAttribute('data-account-id', secondAccountId);
  await expect(page.getByRole('status').filter({ hasText: '메뉴 순서를 저장했습니다.' })).toHaveCount(1);

  await navHome.click();
  await expect(navHome).toHaveAttribute('aria-current', 'page');
  await expect(activeLink).toHaveCount(1);
  await expect(otherUsLinks.first()).toHaveAttribute('data-account-id', secondAccountId);
  await expect(accountCards).toHaveCount(2);
  await expect(cardNamed(firstName)).toHaveAttribute('data-account-id', firstAccountId);
  await expect(cardNamed(secondName)).toHaveAttribute('data-account-id', secondAccountId);
  const overview = await demoOverview(page);
  expect(overview.accounts).toEqual([]);
  expect(overview.profile_accounts.map(account => account.id).sort()).toEqual([firstAccountId, secondAccountId].sort());
  expect(overview.summary).toMatchObject({ configured_count: 2, available_count: 2 });
  const expectedUsd = overview.profile_accounts.reduce((sum, account) => sum + Number(account.totals.total_value), 0);
  expect(overview.currency_totals.find(total => total.currency === 'USD').total_value).toBeCloseTo(expectedUsd);
  expect(expectedUsd).toBeGreaterThan(0);
  const won = value => `${value.toLocaleString('ko-KR', { maximumFractionDigits: 0 })}원`;
  await expect(page.locator('#home-grand-value')).toHaveText(won(overview.combined_total.KRW));
  for (const card of [cardNamed(firstName), cardNamed(secondName)]) {
    await expect(card.locator('.home-account-value')).toHaveText(/^\d[\d,]*원$/);
  }
  await expect(navFirst).toContainText(firstName);
  await expect.poll(() => navFirst.evaluate(link => link.href)).toBe(firstUrl);
  await expect.poll(() => navSecond.evaluate(link => link.href)).toBe(secondUrl.href);

  await navSecond.click();
  await expect(page).toHaveURL(secondUrl.href);
  await expect(navSecond).toHaveAttribute('aria-current', 'page');
  await expect(activeLink).toHaveCount(1);
  await expect(page.locator('#portfolio-name')).toContainText(secondName);
  await expect(weight).toHaveValue('42');
  await expect(extraTargetWeight).toHaveValue('8');

  await navFirst.click();
  await expect(page).toHaveURL(firstUrl);
  await expect(navFirst).toHaveAttribute('aria-current', 'page');
  await expect(activeLink).toHaveCount(1);
  await expect(navSecond).toBeVisible();
  await expect(page.locator('#portfolio-name')).toContainText(firstName);
  await expect(weight).toHaveValue('45');
  await expect(extraTargetWeight).toHaveCount(0);

  await navSecond.click();
  await expect(page).toHaveURL(secondUrl.href);
  await expect(navSecond).toHaveAttribute('aria-current', 'page');
  await expect(activeLink).toHaveCount(1);
  await expect(weight).toHaveValue('42');
  await expect(extraTargetWeight).toHaveValue('8');

  await page.goto('/demo.html#us');
  await expect(weight).toHaveValue(ordinaryWeight, { timeout: 45_000 });
  await expect(extraTargetWeight).toHaveCount(0);
  await expect(otherUsLinks).toHaveCount(0);
  await navHome.click();
  await expect(accountCards).toHaveCount(1);
  await expect(cardNamed(firstName)).toHaveCount(0);
  await expect(cardNamed(secondName)).toHaveCount(0);
  expect(unexpectedRequests).toEqual([]);
});

test('first-connection demo deletes only the selected unconnected draft', async ({ page, baseURL }) => {
  const unexpectedRequests = await openDemo(page, baseURL, 'home');
  const nav = page.getByRole('navigation', { name: '계좌 화면', exact: true });
  const navHome = nav.locator('a[data-view="home"]');
  const navUS = nav.locator('a[data-view="us"]');
  const namedLink = name => nav.getByRole('link', { name: new RegExp(name) });
  const card = name => page.locator('#home-accounts .home-account-card').filter({
    has: page.getByRole('heading', { name, exact: true }),
  });
  const add = page.locator('#home-view').getByRole('button', { name: /계좌 추가$/ });
  const addDialog = page.getByRole('dialog', { name: '계좌 추가', exact: true });
  const deleteButton = page.getByRole('button', { name: '연결 전 계좌 삭제', exact: true });
  const deleteDialog = page.getByRole('dialog', { name: '연결 전 계좌 삭제', exact: true });
  const confirmDelete = deleteDialog.getByRole('button', { name: '삭제', exact: true });
  const domesticForm = page.locator('#pension-connect');
  const usForm = page.locator('#us-connect');
  const activeName = '연결된 국내 계좌';
  const draftName = '연결 대기 국내 계좌';
  const newName = '새 국내 계좌';
  const baseDraftName = '연결 대기 미국 계좌';

  const addAccount = async (kind, name, form) => {
    await add.click();
    await addDialog.getByRole('combobox', { name: '계좌 유형', exact: true }).selectOption(kind);
    await addDialog.getByRole('textbox', { name: '계좌 이름', exact: true }).fill(name);
    await addDialog.getByRole('button', { name: '계좌 추가', exact: true }).click();
    await expect(form).toBeVisible();
    await expect(form.getByRole('textbox', { name: '계좌 이름', exact: true })).toHaveValue(name);
  };

  await page.goto('/demo.html?setup=1#home');
  await expect(page.getByRole('button', { name: '연결 체험 다시 시작', exact: true })).toBeEnabled({ timeout: 45_000 });
  await addAccount('domestic', activeName, domesticForm);
  await expect(deleteButton).toBeVisible();
  await domesticForm.locator('button[type="submit"]').click();
  await expect(page.locator('#account-data')).toBeVisible();
  await expect(deleteButton).toBeHidden();
  await navHome.click();

  await addAccount('domestic', draftName, domesticForm);
  const draftUrl = page.url();
  const draftAccountId = new URL(draftUrl).searchParams.get('account');
  expect(draftAccountId).toBeTruthy();
  await deleteButton.click();
  await expect(deleteDialog).toContainText(draftName);
  await deleteDialog.getByRole('button', { name: '취소', exact: true }).click();
  await expect(deleteDialog).toBeHidden();
  await expect(page).toHaveURL(draftUrl);
  await expect(namedLink(draftName)).toBeVisible();
  await deleteButton.click();
  await confirmDelete.click();
  await expect(page).toHaveURL(/[?]setup=1#home$/);
  await expect(card(activeName)).toBeVisible();
  await expect(card(draftName)).toHaveCount(0);
  await expect(namedLink(draftName)).toHaveCount(0);
  await page.reload();
  await expect(card(activeName)).toBeVisible();
  await expect(card(draftName)).toHaveCount(0);
  await expect(namedLink(draftName)).toHaveCount(0);
  await page.goto(draftUrl);
  await expect(page).toHaveURL(/[?]setup=1#home$/);
  await expect(card(activeName)).toBeVisible();

  await addAccount('domestic', newName, domesticForm);
  const replacementId = new URL(page.url()).searchParams.get('account');
  expect(replacementId).toBeTruthy();
  expect(replacementId).not.toBe(draftAccountId);
  await expect(deleteButton).toBeVisible();
  await navHome.click();
  await addAccount('us', baseDraftName, usForm);
  await expect(page).toHaveURL(/[?]setup=1&account=[^#]+#us$/);
  await deleteButton.click();
  await expect(deleteDialog).toContainText(baseDraftName);
  await confirmDelete.click();
  await expect(page).toHaveURL(/[?]setup=1#home$/);
  await expect(navUS).toBeHidden();
  await expect(card(baseDraftName)).toHaveCount(0);
  await expect(card(activeName)).toBeVisible();
  await expect(card(newName)).toBeVisible();
  expect(unexpectedRequests).toEqual([]);
});

test('first-connection demo unlinks only the selected connected account', async ({ page, baseURL }) => {
  const unexpectedRequests = await openDemo(page, baseURL, 'us');
  const unlinkButton = page.getByRole('button', { name: '계좌 연결 해제', exact: true });
  const unlinkDialog = page.getByRole('dialog', { name: '계좌 연결 해제', exact: true });
  const confirmUnlink = unlinkDialog.getByRole('button', { name: '연결 해제', exact: true });
  const nav = page.getByRole('navigation', { name: '계좌 화면', exact: true });
  const navHome = nav.locator('a[data-view="home"]');
  const navBase = nav.locator('a[data-view="us"]');
  const namedLink = name => nav.getByRole('link', { name: new RegExp(name) });
  const card = name => page.locator('#home-accounts .home-account-card').filter({
    has: page.getByRole('heading', { name, exact: true }),
  });
  const home = page.locator('#home-view');
  const add = home.getByRole('button', { name: /계좌 추가$/ });
  const addDialog = page.getByRole('dialog', { name: '계좌 추가', exact: true });
  const form = page.locator('#us-connect');
  const editor = page.locator('#preferences-form');
  const weight = editor.getByLabel('SPYM 목표 비중 (%)', { exact: true });
  const baseName = '장기 운용';
  const secondName = '단기 운용';
  const replacementName = '신규 운용';

  const addUsAccount = async name => {
    await add.click();
    await addDialog.getByRole('combobox', { name: '계좌 유형', exact: true }).selectOption('us');
    await addDialog.getByRole('textbox', { name: '계좌 이름', exact: true }).fill(name);
    await addDialog.getByRole('button', { name: '계좌 추가', exact: true }).click();
    await expect(form).toBeVisible();
    await expect(unlinkButton).toBeHidden();
    await form.locator('button[type="submit"]').click();
    await expect(page.locator('#portfolio-name')).toContainText(name);
    await expect(page.locator('#plan-view')).toBeVisible();
    await expect(unlinkButton).toBeVisible();
  };
  const saveWeight = async value => {
    await weight.fill(value);
    await editor.getByRole('button', { name: '저장하고 다시 비교', exact: true }).click();
    await expect(editor.locator('#editor-message')).toHaveText('설정을 저장하고 다시 비교했습니다.');
  };

  await expect(unlinkButton).toBeHidden();
  await page.goto('/demo.html?setup=1#home');
  await addUsAccount(baseName);
  const baseUrl = page.url();
  expect(new URL(baseUrl).searchParams.get('account')).toBeTruthy();
  await saveWeight('44');
  await navHome.click();
  await addUsAccount(secondName);
  const secondUrl = page.url();
  const secondAccountId = new URL(secondUrl).searchParams.get('account');
  expect(secondAccountId).toBeTruthy();
  await saveWeight('36');

  await test.step('cancel leaves the selected account and its settings intact', async () => {
    await unlinkButton.click();
    await expect(unlinkDialog).toContainText(secondName);
    await unlinkDialog.getByRole('button', { name: '취소', exact: true }).click();
    await expect(unlinkDialog).toBeHidden();
    await expect(weight).toHaveValue('36');
    await navHome.click();
    await expect(card(baseName)).toBeVisible();
    await expect(card(secondName)).toBeVisible();
    await namedLink(secondName).click();
    await expect(weight).toHaveValue('36');
  });

  await test.step('confirmation removes only the selected extra account', async () => {
    await unlinkButton.click();
    await confirmUnlink.click();
    await expect(page).toHaveURL(/[?]setup=1#home$/);
    await expect(card(baseName)).toBeVisible();
    await expect(card(secondName)).toHaveCount(0);
    await expect(namedLink(secondName)).toHaveCount(0);
    await page.reload();
    await expect(card(baseName)).toBeVisible();
    await expect(card(secondName)).toHaveCount(0);
    await expect(namedLink(secondName)).toHaveCount(0);

    await page.goto(secondUrl);
    await expect(page).toHaveURL(/[?]setup=1#home$/);
    await expect(card(baseName)).toBeVisible();
    await expect(card(secondName)).toHaveCount(0);
    await namedLink(baseName).click();
    await expect(weight).toHaveValue('44');
  });

  await test.step('a replacement keeps its own identity when the base account is unlinked', async () => {
    await navHome.click();
    await addUsAccount(replacementName);
    const replacementId = new URL(page.url()).searchParams.get('account');
    expect(replacementId).toBeTruthy();
    expect(replacementId).not.toBe(secondAccountId);
    await expect(weight).toHaveValue(/^50(?:\.0+)?$/);
    await saveWeight('39');

    await namedLink(baseName).click();
    await expect(weight).toHaveValue('44');
    await unlinkButton.click();
    await expect(unlinkDialog).toContainText(baseName);
    await confirmUnlink.click();
    await expect(page).toHaveURL(/[?]setup=1#home$/);
    await expect(add).toBeVisible();
    await expect(navBase).toBeHidden();
    await expect(card(baseName)).toHaveCount(0);
    await expect(card(replacementName)).toBeVisible();

    await page.goto(baseUrl);
    await expect(page).toHaveURL(/[?]setup=1#home$/);
    await expect(navBase).toBeHidden();
    await namedLink(replacementName).click();
    await expect(weight).toHaveValue('39');
  });
  expect(unexpectedRequests).toEqual([]);
});

test('demo saves editable display names for all five accounts without changing the accounts or targets', async ({ page, baseURL }) => {
  const unexpectedRequests = await openDemo(page, baseURL, 'us');
  const accounts = [
    ['us', '미국주식', '해외 장기 운용'],
    ['domestic', '국내주식', '국내 배당 운용'],
    ['isa', 'ISA', '중기 절세 운용'],
    ['pension', '연금저축', '개인 은퇴 준비'],
    ['irp', '퇴직연금 IRP', '퇴직금 운용'],
  ];
  const nav = kind => page.locator(`.nav-link[data-view="${kind}"]`);
  const title = kind => page.locator(kind === 'us' ? '#portfolio-name' : '#account-title');
  const editName = page.getByRole('button', { name: '계좌 이름 수정', exact: true });
  const dialog = page.getByRole('dialog', { name: '계좌 이름 수정', exact: true });
  const accountName = dialog.getByRole('textbox', { name: '계좌 이름', exact: true });
  const saveName = dialog.getByRole('button', { name: '이름 저장', exact: true });
  const currentTargets = kind => page.locator(kind === 'us' ? '#weight-inputs' : '#irp-targets').evaluate((container, accountKind) => ({
    symbols: [...container.querySelectorAll('.weight-symbol')].map(symbol => symbol.textContent),
    weights: [...container.querySelectorAll(accountKind === 'us' ? 'input[data-symbol]' : 'input[data-field="weight"]')]
      .map(field => Number(field.value)),
  }), kind);
  const usEditor = page.locator('#preferences-form');
  const usWeight = usEditor.getByLabel('SPYM 목표 비중 (%)', { exact: true });

  await usWeight.fill('46');
  await usEditor.getByRole('button', { name: '저장하고 다시 비교', exact: true }).click();
  await expect(usEditor.locator('#editor-message')).toHaveText('설정을 저장하고 다시 비교했습니다.');

  const savedTargets = new Map();
  for (const [kind, defaultName, alias] of accounts) {
    await test.step(kind, async () => {
      await nav(kind).click();
      await expect(nav(kind)).toHaveAttribute('aria-current', 'page');
      await expect(nav(kind)).toContainText(defaultName);
      await expect(title(kind)).toContainText(kind === 'us' ? '데모 포트폴리오' : defaultName);
      const editor = page.locator(kind === 'us' ? '#preferences-form' : '#irp-form');
      const firstWeight = editor.locator(kind === 'us' ? '#weight-inputs input[data-symbol]' : '#irp-targets input[data-field="weight"]').first();
      await expect(firstWeight).toBeVisible();
      await expect(firstWeight).toBeEnabled();
      savedTargets.set(kind, await currentTargets(kind));
      const accountBefore = await page.locator('#account').textContent();

      await editName.click();
      await expect(dialog).toBeVisible();
      await accountName.fill(alias);
      await saveName.click();
      await expect(dialog).toBeHidden();
      await expect(nav(kind)).toContainText(alias);
      await expect(nav(kind)).toHaveAttribute('href', `#${kind}`);
      await expect(title(kind)).toContainText(alias);
      await expect(page).toHaveURL(new RegExp(`#${kind}$`));
      await expect(page.locator('#account')).toHaveText(accountBefore);
      await expect.poll(() => currentTargets(kind)).toEqual(savedTargets.get(kind));
    });
  }

  await nav('home').click();
  await page.reload();
  for (const [kind, , alias] of accounts) {
    await expect(nav(kind)).toContainText(alias, { timeout: 45_000 });
    const card = page.locator(`#home-accounts [data-kind="${kind}"]`);
    await expect(card.getByRole('heading', { name: alias, exact: true })).toBeVisible();
    await expect(card.getByRole('link', { name: `${alias} 상세 보기` })).toHaveAttribute('href', `#${kind}`);
  }

  await nav('us').click();
  await expect(usWeight).toHaveValue('46');
  await editName.click();
  await expect(accountName).toHaveValue('해외 장기 운용');
  await accountName.fill('두 번째 해외 이름');
  await saveName.click();
  await expect(title('us')).toContainText('두 번째 해외 이름');
  await expect(usWeight).toHaveValue('46');

  await nav('isa').click();
  await expect(nav('isa')).toHaveAttribute('aria-current', 'page');
  await editName.click();
  await expect(accountName).toHaveValue('중기 절세 운용');
  await accountName.clear();
  await saveName.click();
  await expect(dialog).toBeHidden();
  await expect(title('isa')).toContainText('ISA');
  await expect.poll(() => currentTargets('isa')).toEqual(savedTargets.get('isa'));

  await page.reload();
  await expect(nav('us')).toContainText('두 번째 해외 이름', { timeout: 45_000 });
  await expect(title('isa')).toContainText('ISA');
  await expect(nav('isa')).not.toContainText('중기 절세 운용');
  expect(unexpectedRequests).toEqual([]);
});

test('demo rejects invalid keys and reconnects without changing saved targets on all five accounts', async ({ page, baseURL }) => {
  const unexpectedRequests = await openDemo(page, baseURL, 'us');
  const usEditor = page.locator('#preferences-form');
  const krEditor = page.locator('#irp-form');
  const usWeight = usEditor.getByLabel('SPYM 목표 비중 (%)', { exact: true });
  const save = editor => editor.getByRole('button', { name: '저장하고 다시 비교', exact: true }).click();
  const navigate = view => page.locator(`.nav-link[data-view="${view}"]`).click();
  const storedPreferences = () => page.evaluate(() => Object.fromEntries(
    Object.entries(localStorage).filter(([key]) => key === 'balance.public-demo.us-preferences.v1' || key.includes('.draft.v1.')),
  ));

  await usWeight.fill('46');
  await save(usEditor);
  await expect(usEditor.locator('#editor-message')).toHaveText('설정을 저장하고 다시 비교했습니다.');
  await navigate('domestic');
  await krEditor.locator('#irp-buy-limit').fill('1234');
  await save(krEditor);
  await expect(krEditor.locator('#irp-message')).toContainText('설정을 서버에 저장했습니다.');
  const ordinaryPreferences = await storedPreferences();
  expect(Object.keys(ordinaryPreferences)).toHaveLength(2);
  await expect(page.locator('#browser-demo-reconnect-link')).toHaveAttribute('href', /[?]reconnect=1(?:#|$)/);

  await page.goto('/demo.html?reconnect=1#us');
  const dialog = page.getByRole('dialog', { name: 'API 키 다시 연결' });
  const sample = dialog.getByRole('combobox', { name: '가상 키 예시', exact: true });
  const account = dialog.locator('#reconnect-account');
  const key = dialog.locator('#reconnect-key');
  const secret = dialog.locator('#reconnect-secret');
  const error = dialog.getByRole('alert');
  const notice = page.locator('#reconnect-notice');
  const submit = dialog.getByRole('button', { name: '새 키 확인하고 연결', exact: true });
  for (const view of ['us', 'domestic', 'isa', 'pension', 'irp']) {
    await test.step(view, async () => {
      const us = view === 'us';
      if (!us) await navigate(view);
      const nav = page.locator(`.nav-link[data-view="${view}"]`);
      await expect(nav).toHaveAttribute('aria-current', 'page');
      const editor = us ? usEditor : krEditor;
      const weights = editor.locator(us ? '#weight-inputs input[data-symbol]' : '#irp-targets input[data-field="weight"]');
      const symbols = editor.locator(us ? '#weight-inputs .weight-symbol' : '#irp-targets .weight-symbol');
      const weight = weights.first();
      await expect(weight).toBeEnabled();
      if (us) {
        await editor.locator('#us-advanced > summary').click();
        await editor.locator('#us-target-add').click();
        const ticker = editor.locator('#us-target-symbol');
        await ticker.fill('QQQ');
        await ticker.press('Enter');
        await editor.getByLabel('QQQ 목표 비중 (%)', { exact: true }).fill('1');
      }
      const previous = Number(await weight.inputValue());
      expect(previous).toBeGreaterThan(1);
      const chosen = String(previous - 1);
      await weight.fill(chosen);
      if (us) await editor.getByRole('button', { name: '이 설정으로 다시 비교', exact: true }).click();
      await save(editor);
      await expect(editor.locator(us ? '#editor-message' : '#irp-message')).toContainText(
        us ? '저장하고 다시 비교했습니다.' : '설정을 서버에 저장했습니다.',
      );
      const targets = async () => ({
        weights: await weights.evaluateAll(fields => fields.map(field => Number(field.value))),
        symbols: await symbols.allTextContents(),
      });
      const savedTargets = await targets();

      const open = page.locator(us ? '#us-reconnect-open' : '#account-reconnect-open');
      await open.click();
      await expect(account).toContainText('데모 계좌');
      const linkedAccount = await account.innerText();
      await expect(sample).toHaveValue('success');
      await sample.selectOption({ label: '잘못된 가상 키' });
      await expect(key).toHaveValue('DEMO_RECONNECT_INVALID_APP_KEY');
      await expect(secret).toHaveValue('DEMO_RECONNECT_INVALID_APP_SECRET');
      await expect(key).toHaveJSProperty('readOnly', true);
      await expect(secret).toHaveJSProperty('readOnly', true);
      await submit.click();
      await expect(dialog).toBeVisible();
      await expect(error).toHaveText('가상 인증에 실패했습니다. 기존 연결과 저장한 종목·비중은 유지됩니다.');
      await expect(error).toBeVisible();
      await expect(sample).toHaveValue('failure');
      await expect(account).toHaveText(linkedAccount);
      await expect(notice).toBeHidden();

      await dialog.getByRole('button', { name: '취소', exact: true }).click();
      await expect(dialog).toBeHidden();
      await expect(page.locator(us ? '#plan-view' : '#account-data')).toBeVisible();
      expect(await targets()).toEqual(savedTargets);
      await weight.fill(String(previous));
      await editor.getByRole('button', { name: '저장한 설정 불러오기', exact: true }).click();
      await expect.poll(targets).toEqual(savedTargets);

      await open.click();
      await expect(account).toHaveText(linkedAccount);
      await expect(error).toBeHidden();
      await sample.selectOption({ label: '성공하는 가상 키' });
      await expect(key).toHaveValue('DEMO_RECONNECTED_APP_KEY');
      await expect(secret).toHaveValue('DEMO_RECONNECTED_APP_SECRET');
      await submit.click();
      await expect(dialog).toBeHidden();
      await expect(notice).toContainText('API 키를 다시 연결했습니다.');
      await expect(page.locator('#reconnect-key')).toHaveValue('');
      await expect(page.locator('#reconnect-secret')).toHaveValue('');
      await expect(weight).toHaveValue(chosen);
      await expect(weight).toBeEnabled();
      expect(await targets()).toEqual(savedTargets);
    });
  }

  await page.locator('#browser-demo-reconnect-link').click();
  await expect(page).toHaveURL(/\/demo\.html#irp$/);
  await navigate('us');
  await expect(usWeight).toHaveValue('46');
  await navigate('domestic');
  await expect(krEditor.locator('#irp-buy-limit')).toHaveValue('1,234');
  expect(await storedPreferences()).toEqual(ordinaryPreferences);
  expect(unexpectedRequests).toEqual([]);
});

test('demo opens reconnection automatically when the existing key is rejected in each account', async ({ page, baseURL }) => {
  const unexpectedRequests = await openDemo(page, baseURL, 'us');
  const dialog = page.getByRole('dialog', { name: 'API 키 다시 연결' });
  const triggerMessage = dialog.locator('#reconnect-trigger-message');
  const authFailure = '한투 인증에 실패했습니다. 새 App Key와 App Secret으로 다시 연결해 주세요.';
  const usEditor = page.locator('#preferences-form');
  const usWeight = usEditor.getByLabel('SPYM 목표 비중 (%)', { exact: true });
  const navigate = view => page.locator(`.nav-link[data-view="${view}"]`).click();

  await expect(page.locator('#plan-view')).toBeVisible();
  await expect(dialog).toBeHidden();
  await usWeight.fill('47');
  await usEditor.getByRole('button', { name: '저장하고 다시 비교', exact: true }).click();
  await expect(usEditor.locator('#editor-message')).toHaveText('설정을 저장하고 다시 비교했습니다.');
  const savedUsTargets = await page.evaluate(() => localStorage.getItem('balance.public-demo.us-preferences.v1'));
  expect(savedUsTargets).toBeTruthy();

  await page.goto('/demo.html?reconnect=1&invalid-key=1#us');
  for (const view of ['us', 'domestic', 'isa', 'pension', 'irp']) {
    await test.step(view, async () => {
      const us = view === 'us';
      if (!us) await navigate(view);
      const refresh = page.locator(us ? '#refresh' : '#account-refresh');
      const balanceError = page.locator(us ? '#alert' : '#account-error');

      await expect(dialog).toBeVisible({ timeout: 45_000 });
      await expect(triggerMessage).toHaveText(authFailure);
      await expect(triggerMessage).toBeVisible();
      await expect(dialog.locator('#reconnect-account')).toContainText('데모 계좌');

      await dialog.getByRole('button', { name: '취소', exact: true }).click();
      await expect(balanceError).toContainText(authFailure);
      await expect(balanceError).toBeVisible();
      await expect(dialog).toBeHidden();
      await refresh.click();
      await expect(dialog).toBeVisible();
      await expect(triggerMessage).toBeVisible();

      await dialog.getByRole('combobox', { name: '가상 키 예시', exact: true })
        .selectOption({ label: '성공하는 가상 키' });
      await dialog.getByRole('button', { name: '새 키 확인하고 연결', exact: true }).click();
      await expect(page.locator('#reconnect-notice')).toContainText('API 키를 다시 연결했습니다.');
      await expect(page.locator(us ? '#plan-view' : '#account-data')).toBeVisible();
      await expect(balanceError).toBeHidden();
      await expect(dialog).toBeHidden();
    });
  }

  await navigate('us');
  await usWeight.fill('48');
  await usEditor.getByRole('button', { name: '저장하고 다시 비교', exact: true }).click();
  await expect(usEditor.locator('#editor-message')).toHaveText('설정을 저장하고 다시 비교했습니다.');
  await page.getByRole('button', { name: '기존 가상 키 무효화' }).click();
  await expect(dialog).toBeVisible();
  await expect(triggerMessage).toHaveText(authFailure);
  await dialog.getByRole('button', { name: '새 키 확인하고 연결', exact: true }).click();
  await expect(dialog).toBeHidden();
  await expect(page.locator('#reconnect-notice')).toContainText('API 키를 다시 연결했습니다.');
  await expect(usWeight).toHaveValue('48');

  await page.goto('/demo.html#us');
  await expect(page.locator('#plan-view')).toBeVisible({ timeout: 45_000 });
  await expect(usWeight).toHaveValue('47');
  await expect(dialog).toBeHidden();
  expect(await page.evaluate(() => localStorage.getItem('balance.public-demo.us-preferences.v1'))).toBe(savedUsTargets);
  expect(unexpectedRequests).toEqual([]);
});
