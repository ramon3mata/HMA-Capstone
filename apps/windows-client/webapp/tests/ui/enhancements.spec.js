import { test, expect, _electron } from '@playwright/test';
import fs from 'node:fs/promises';
import os from 'node:os';
import path from 'node:path';

test('notes stay isolated across conversations, survive reload, and do not send or learn', async ({ page }) => {
  await page.goto('/');
  await page.locator('.wa-customer-notes summary').click();
  await expect(page.locator('#customer-notes')).toBeEnabled();
  await page.locator('#customer-notes').fill('Synthetic private operational note');
  await page.getByRole('button', {name:'Guardar notas',exact:true}).click();
  await expect(page.getByText('Notas guardadas.',{exact:true})).toBeVisible();
  await page.locator('.wa-chat').filter({hasText:'15550100993'}).click();
  await expect(page.locator('#customer-notes')).toHaveValue('');
  await page.locator('.wa-chat').filter({hasText:'SIMULATION Customer'}).first().click();
  await expect(page.locator('#customer-notes')).toHaveValue('Synthetic private operational note');
  await page.reload();
  await page.locator('.wa-customer-notes summary').click();
  await expect(page.locator('#customer-notes')).toHaveValue('Synthetic private operational note');
});

test('closing selection clears customer identity; search cannot leak stale profile', async ({page}) => {
  await page.goto('/');
  await expect(page.locator('.wa-customer-profile')).toContainText('SIMULATION Leadership Program');
  await page.getByRole('button',{name:'Cerrar conversación',exact:true}).click();
  await expect(page.locator('.wa-main-head')).toContainText('Sin conversación seleccionada');
  await expect(page.locator('.wa-customer-profile')).toHaveCount(0);
  await expect(page.locator('.wa-main-head')).not.toContainText('15550100991');
  await page.getByRole('textbox',{name:'Buscar conversaciones',exact:true}).fill('unmatched synthetic search');
  await expect(page.getByText('No hay conversaciones que coincidan.',{exact:true})).toBeVisible();
});

test('legacy RAG health permits a draft attempt while model remains explicitly unverified', async ({page}) => {
  await page.route('**/api/health', route => route.fulfill({json:{ok:true,whatsapp_provider:'meta',meta_configured:true,
    ai_provider:'spark',rag_api_url_configured:true,rag_service_available:true,
    spark_model_available:false,spark_model_status:'unknown',spark_generation_allowed:true}}));
  await page.goto('/');
  await expect(page.locator('.wa-ai-pill')).toHaveText('Modelo sin verificar');
  await expect(page.getByRole('button',{name:'Generar respuesta',exact:true})).toBeEnabled();
  await page.getByRole('button',{name:'Generar respuesta',exact:true}).click();
  await expect(page.locator('#ai-draft')).toHaveValue(/\[SIMULATION\]/);
  await expect(page.locator('.wa-ai-pill')).toHaveText('Modelo sin verificar');
});

test('delivery and unread indicators remain independent of pending operator work', async ({page}) => {
  const inbound={id:9001,chat_id:'15550100771',chat_name:'SIMULATION Unread',message:'Synthetic unread inquiry',
    timestamp:new Date().toISOString(),direction:'inbound',status:'pending'};
  await page.route('**/api/messages', route => route.fulfill({json:{messages:[inbound,
    {id:9002,chat_id:inbound.chat_id,chat_name:inbound.chat_name,message:'Synthetic accepted message',timestamp:inbound.timestamp,
      direction:'outbound',status:'accepted',delivery_status:'read'}]}}));
  await page.goto('/');
  await expect(page.locator('.wa-thread .wa-status.read')).toHaveText(/Leído/);
  await expect(page.locator('.wa-pending-item')).toContainText('Synthetic unread inquiry');
  await page.getByRole('button',{name:'PT',exact:true}).click();
  await expect(page.locator('.wa-thread .wa-status.read')).toHaveText(/Lida/);
});

test('incoming Meta document metadata renders locally without starting AI generation', async ({page}) => {
  let generations=0;
  await page.route('**/api/generate-response', route => { generations++; return route.abort(); });
  await page.route('**/api/messages', route => route.fulfill({json:{messages:[
    {id:9201,chat_id:'15550100771',chat_name:'SIMULATION Document customer',message:'[Document]',
      timestamp:new Date().toISOString(),direction:'inbound',status:'received',message_type:'document',
      has_media:true,file_name:'synthetic-meta-document.pdf',mime_type:'application/pdf'}]}}));
  await page.goto('/');
  await expect(page.locator('.wa-thread')).toContainText('synthetic-meta-document.pdf');
  await expect(page.locator('.wa-thread')).toContainText('Archivo adjunto');
  await expect(page.getByRole('button',{name:'Generar respuesta',exact:true})).toBeDisabled();
  expect(generations).toBe(0);
  await page.getByRole('button',{name:'PT',exact:true}).click();
  await expect(page.locator('.wa-thread')).toContainText('Anexo');
});

test('opening an unread conversation clears its local badge without resolving pending replies', async ({page}) => {
  const time = new Date().toISOString();
  await page.route('**/api/messages', route => route.fulfill({json:{messages:[
    {id:9101,chat_id:'15550100661',chat_name:'SIMULATION First',message:'First inquiry',timestamp:time,direction:'inbound',status:'pending'},
    {id:9102,chat_id:'15550100662',chat_name:'SIMULATION Second',message:'Second pending inquiry',timestamp:time,direction:'inbound',status:'pending'}]}}));
  await page.goto('/'); await page.bringToFront();
  const second=page.locator('.wa-chat').filter({hasText:'SIMULATION Second'});
  await expect(second.locator('.wa-unread')).toHaveText('1');
  await second.click();
  await expect(second.locator('.wa-unread')).toHaveCount(0);
  await expect(page.locator('.wa-pending-item')).toContainText('Second pending inquiry');
  await page.reload();
  await expect(page.locator('.wa-chat.active .wa-unread')).toHaveCount(0);
  await expect(page.locator('.wa-pending-item')).toContainText('Second pending inquiry');
});

test('desktop preferences survive restart and clipboard/notification IPC reject unrelated frames', async () => {
  const temp = await fs.mkdtemp(path.join(os.tmpdir(),'hma-enhanced-desktop-'));
  let desktop;
  const launch = () => _electron.launch({args:[path.resolve('tests/operator-enhancements-harness.cjs')],
    env:{...process.env,HMA_TEST_DATA:temp,VALENTINA_DATA_DIR:temp,WHATSAPP_PROVIDER:'meta',VALENTINA_BACKEND_MODE:'remote',
      VALENTINA_OPERATOR_TOKEN:'synthetic-browser-test-token',VALENTINA_REMOTE_BACKEND_URL:'http://127.0.0.1:8000'}});
  try {
    desktop = await launch();
    let window = await desktop.firstWindow();
    await expect(window.locator('.wa-customer-profile')).toBeVisible();
    await window.getByRole('button',{name:'Preferencias',exact:true}).click();
    const enabled=window.getByRole('checkbox',{name:'Notificar mensajes nuevos',exact:true});
    const preview=window.getByRole('checkbox',{name:'Mostrar vistas previas en notificaciones',exact:true});
    await expect(enabled).not.toBeChecked();
    await expect(preview).not.toBeChecked();
    await enabled.check();
    await window.evaluate(() => window.hmaDesktop.notifyIncoming({messageId:9901,preview:'Synthetic PRIVATE customer text'}));
    const samples = await desktop.evaluate(() => global.hmaNotificationSamples);
    expect(samples).toHaveLength(1);
    expect(samples[0].body).toBe('Nuevo mensaje recibido');
    await window.locator('#ai-draft').fill('[SIMULATION] reviewed clipboard response');
    await window.getByRole('button',{name:'Copiar respuesta',exact:true}).click();
    expect(await desktop.evaluate(() => global.hmaClipboardSamples)).toEqual(['[SIMULATION] reviewed clipboard response']);
    await window.getByRole('button',{name:'PT',exact:true}).click();
    await expect.poll(async () => JSON.parse(await fs.readFile(path.join(temp,'operator-preferences.json'),'utf8')).language).toBe('pt');
    const blocked = await desktop.evaluate(async ({BrowserWindow}, preload) => {
      const other=new BrowserWindow({show:false,webPreferences:{preload,sandbox:true,contextIsolation:true,nodeIntegration:false}});
      try {
        await other.loadURL('data:text/html,<title>Unrelated frame</title>');
        return await other.webContents.executeJavaScript('Promise.all([window.hmaDesktop.getPreferences(),window.hmaDesktop.copyResponse("blocked"),window.hmaDesktop.notifyIncoming({messageId:9999})])');
      } finally { other.destroy(); }
    }, path.resolve('electron/preload.cjs'));
    expect(blocked).toEqual([null,false,false]);
    await desktop.close(); desktop=undefined;
    desktop = await launch(); window = await desktop.firstWindow();
    await expect(window.getByRole('button',{name:'PT',exact:true})).toHaveAttribute('aria-pressed','true');
    await window.getByRole('button',{name:'Preferências',exact:true}).click();
    await expect(window.getByRole('checkbox',{name:'Notificar novas mensagens',exact:true})).toBeChecked();
    await expect(window.getByRole('checkbox',{name:'Mostrar prévias nas notificações',exact:true})).not.toBeChecked();
  } finally {
    if (desktop) await desktop.close();
    await fs.rm(temp,{recursive:true,force:true});
  }
});
