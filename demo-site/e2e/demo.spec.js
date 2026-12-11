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
