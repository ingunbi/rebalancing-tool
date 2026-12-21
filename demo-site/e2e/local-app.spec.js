import { expect, test } from '@playwright/test';
import { spawn, spawnSync } from 'node:child_process';
import { copyFileSync, existsSync, mkdtempSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = fileURLToPath(new URL('../../', import.meta.url));
const venvPython = join(root, '.venv', process.platform === 'win32' ? 'Scripts/python.exe' : 'bin/python');
const python = process.env.REBALANCE_TEST_PYTHON || (existsSync(venvPython) ? venvPython : 'python3');
const password = 'local-browser-fixture-pass';

async function startLocalApp(login) {
  const directory = mkdtempSync(join(tmpdir(), 'rebalance-browser-fixture-'));
  const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => !/^KIS_/i.test(key)));
  env.PYTHONDONTWRITEBYTECODE = '1';
  const targets = join(directory, 'targets.yaml');
  let server;
  const stop = async () => {
    if (server?.pid && server.exitCode === null && server.signalCode === null) {
      const exited = new Promise(resolve => server.once('exit', resolve));
      server.kill();
      await exited;
    }
    rmSync(directory, { recursive: true, force: true });
  };
  try {
    copyFileSync(join(root, 'targets.example.yaml'), targets);
    if (login) {
      const setup = spawnSync(python, ['-c',
        'from kis_rebalancer.web_auth import save_password; import sys; save_password(sys.argv[1], sys.argv[2])',
        join(directory, '.web-auth.json'), password], { cwd: directory, env, encoding: 'utf-8' });
      if (setup.status !== 0) throw new Error(`Local password setup failed: ${setup.stderr || setup.error}`);
    }
    server = spawn(python, ['-m', 'kis_rebalancer', '--targets', targets,
      '--env-file', join(directory, '.env'), 'ui', '--port', '0', '--no-browser',
      ...(login ? ['--require-password'] : [])], { cwd: directory, env, stdio: ['ignore', 'pipe', 'pipe'] });
    let startup = '';
    const url = await new Promise((resolve, reject) => {
      const timer = setTimeout(() => reject(new Error(`Local app startup timed out: ${startup}`)), 15000);
      const finish = (callback, value) => {
        clearTimeout(timer);
        callback(value);
      };
      server.stdout.on('data', chunk => {
        startup += chunk;
        const address = startup.match(/http:\/\/127\.0\.0\.1:\d+\//)?.[0];
        if (address) finish(resolve, address);
      });
      server.stderr.on('data', chunk => { startup += chunk; });
      server.once('error', error => finish(reject, error));
      server.once('exit', code => finish(reject, new Error(`Local app exited (${code}): ${startup}`)));
    });
    return { url, stop };
  } catch (error) {
    await stop();
    throw error;
  }
}

async function openLocal(page, url) {
  const origin = new URL(url).origin;
  await page.context().route(/^https?:\/\//, route => {
    const request = route.request();
    return new URL(request.url()).origin === origin ? route.continue() : route.abort();
  });
  await page.goto(url + '#home');
}

function menu(page) {
  return page.locator('.side-nav .nav-link:visible');
}

async function addUS(page) {
  await page.locator('#account-add-open').click();
  await expect(page.locator('#account-add-kind option')).toHaveCount(5);
  await page.locator('#account-add-kind').selectOption('us');
  await page.locator('#account-add-submit').click();
  await expect(page).toHaveURL(/\?account=[a-f0-9]{32}#us$/);
  await expect(page.getByRole('button', { name: '연결 전 계좌 삭제', exact: true })).toBeVisible();
}

test('fresh local app guides password setup without creating account slots', async ({ page }) => {
  const app = await startLocalApp(false);
  try {
    await openLocal(page, app.url);
    await expect(page.locator('#home-empty-accounts')).toBeVisible();
    await expect(menu(page)).toHaveCount(1);
    await expect(page.locator('#home-accounts .home-account-card')).toHaveCount(0);
    await expect(page.locator('#account-add-open')).toBeHidden();
    await expect(page.locator('#home-account-setup')).toBeVisible();
    await page.goto(app.url + '#irp');
    await expect(page).toHaveURL(/#home$/);
  } finally {
    await app.stop();
  }
});

test('fresh protected local app lists only explicitly added accounts', async ({ page }) => {
  const app = await startLocalApp(true);
  try {
    await openLocal(page, app.url);
    await page.locator('#password').fill(password);
    await expect(page.locator('#login-submit')).toBeEnabled();
    await page.locator('#login-submit').click();
    await expect(page.locator('#home-empty-accounts')).toBeVisible();
    await expect(menu(page)).toHaveCount(1);
    await expect(page.locator('#home-accounts .home-account-card')).toHaveCount(0);
    await expect(page.locator('#account-add-open')).toBeVisible();

    await addUS(page);
    const first = page.url();
    await expect(menu(page)).toHaveCount(2);
    await expect(page.locator('.side-nav [data-account-id]')).toContainText('미국주식');
    await expect(page.locator('.side-nav [data-account-id]')).not.toContainText('미국주식 2');
    await expect(page.locator('#portfolio-name')).toHaveText('미국주식 리밸런싱');
    await page.locator('.side-nav [data-view="home"]').click();
    await expect(page.locator('#home-accounts .home-account-card')).toHaveCount(1);

    await addUS(page);
    expect(page.url()).not.toBe(first);
    await expect(menu(page)).toHaveCount(3);
    await expect(page.locator('.side-nav [data-account-id]').nth(1)).toContainText('미국주식 2');
    await page.reload();
    await expect(menu(page)).toHaveCount(3);
    await page.getByRole('button', { name: '연결 전 계좌 삭제', exact: true }).click();
    await page.getByRole('dialog', { name: '연결 전 계좌 삭제' }).getByRole('button', { name: '삭제', exact: true }).click();
    await expect(page).toHaveURL(/\/#home$/);
    await expect(menu(page)).toHaveCount(2);
    await expect(page.locator('#home-accounts .home-account-card')).toHaveCount(1);
    await expect(page.locator('.side-nav [data-account-id]')).toHaveAttribute('href', first);
  } finally {
    await app.stop();
  }
});
