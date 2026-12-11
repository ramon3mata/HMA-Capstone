import { test, expect, _electron } from '@playwright/test';
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';
import http from 'node:http';

test('real Electron preload and IPC open validated PDF and Word through controlled OS adapter', async () => {
  const temp = await fs.mkdtemp(path.join(os.tmpdir(), 'hma-electron-test-'));
  let desktop;
  try {
    desktop = await _electron.launch({
      args: [path.resolve('tests/electron-harness.cjs')],
      env: { ...process.env, HMA_TEST_DATA: temp, VALENTINA_DATA_DIR: temp,
        VALENTINA_OPERATOR_TOKEN: 'synthetic-browser-test-token',
        WHATSAPP_PROVIDER: 'meta', VALENTINA_BACKEND_MODE: 'remote',
        VALENTINA_REMOTE_BACKEND_URL: 'http://127.0.0.1:8000' },
    });
    const window = await desktop.firstWindow();
    await expect(window.getByText('SIMULATION Customer').first()).toBeVisible();
    expect(await window.evaluate(() => location.href.includes('synthetic-browser-test-token'))).toBe(false);
    expect(await window.evaluate(() => typeof window.require)).toBe('undefined');
    const preferences = await desktop.evaluate(({ BrowserWindow }) => BrowserWindow.getAllWindows()[0].webContents.getLastWebPreferences());
    expect(preferences.contextIsolation).toBe(true);
    expect(preferences.sandbox).toBe(true);
    expect(preferences.nodeIntegration).toBe(false);
    expect(await window.evaluate(() => {
      const script = document.createElement('script');
      script.textContent = 'globalThis.hmaInjectedScriptRan = true';
      document.head.append(script);
      return globalThis.hmaInjectedScriptRan === true;
    })).toBe(false);
    await expect(window.getByRole('button', { name: 'Abrir documento', exact: true })).toHaveCount(2);
    await window.getByRole('button', { name: 'Abrir documento', exact: true }).nth(0).click();
    await expect(window.getByText('Documento abierto en la aplicación predeterminada.')).toBeVisible();
    await window.getByRole('button', { name: 'Abrir documento', exact: true }).nth(1).click();
    await expect.poll(() => desktop.evaluate(() => global.hmaTestOpenedDocuments.length)).toBe(2);
    const opened = await desktop.evaluate(() => global.hmaTestOpenedDocuments);
    expect(opened.map((file) => file.extension).sort()).toEqual(['.docx', '.pdf']);
    expect(opened.every((file) => file.size > 100)).toBe(true);
    expect(await window.evaluate(() => window.hmaDocuments.open('../secret'))).toEqual({ ok: false, error: 'document_unavailable_or_not_permitted' });
    expect(await desktop.evaluate(() => global.hmaTestOpenedDocuments.length)).toBe(2);
    const unrelatedWindowResult = await desktop.evaluate(async ({ BrowserWindow }, preload) => {
      const other = new BrowserWindow({ show: false, webPreferences: {
        preload, sandbox: true, contextIsolation: true, nodeIntegration: false,
      } });
      try {
        await other.loadURL('data:text/html,<title>Unrelated test window</title>');
        return await other.webContents.executeJavaScript('window.hmaDocuments.open(4)');
      } finally {
        other.destroy();
      }
    }, path.resolve('electron/preload.cjs'));
    expect(unrelatedWindowResult).toEqual({ ok: false });
    expect(await desktop.evaluate(() => global.hmaTestOpenedDocuments.length)).toBe(2);
  } finally {
    if (desktop) await desktop.close();
    await fs.rm(temp, { recursive: true, force: true });
  }
});

test('Baileys desktop startup and renderer authenticate to the bridge without live WhatsApp', async () => {
  const temp = await fs.mkdtemp(path.join(os.tmpdir(), 'hma-bridge-startup-'));
  let desktop;
  let directRagRequests = 0;
  const privateRag = http.createServer((_req, res) => { directRagRequests++; res.writeHead(503); res.end(); });
  await new Promise((resolve) => privateRag.listen(0, '127.0.0.1', resolve));
  try {
    desktop = await _electron.launch({
      args: [path.resolve('tests/baileys-startup-harness.cjs')],
      env: { ...process.env, HMA_TEST_DATA: temp, VALENTINA_DATA_DIR: temp, HMA_ENV: 'production',
        WHATSAPP_PROVIDER: 'baileys', VALENTINA_BACKEND_MODE: 'remote',
        VALENTINA_OPERATOR_TOKEN: 'synthetic-browser-test-token', VALENTINA_BRIDGE_TOKEN: 'synthetic-startup-bridge-token',
        VALENTINA_REMOTE_BACKEND_URL: 'http://127.0.0.1:8000', RAG_API_URL: `http://127.0.0.1:${privateRag.address().port}`,
        RAG_API_UNIX_SOCKET: '/private/server-only-rag.sock' },
    });
    const window = await desktop.firstWindow();
    expect(await desktop.evaluate(() => global.hmaBridgeStartupRequests.some((item) => item.path === '/status' && item.authorized))).toBe(true);
    expect(await desktop.evaluate(async () => (await fetch('http://127.0.0.1:3002/status')).status)).toBe(401);
    expect(await window.evaluate(async () => (await fetch('http://127.0.0.1:3002/status')).status)).toBe(200);
    expect(await window.evaluate(() => location.href.includes('synthetic-startup-bridge-token'))).toBe(false);
    expect(await desktop.evaluate(() => global.hmaBridgeStartupRequests.some((item) => item.path.startsWith('/send')))).toBe(false);
    expect(directRagRequests).toBe(0);
    expect(await window.evaluate(() => location.href.includes('server-only-rag.sock'))).toBe(false);
  } finally {
    if (desktop) await desktop.close();
    await new Promise((resolve) => privateRag.close(resolve));
    await fs.rm(temp, { recursive: true, force: true });
  }
});
