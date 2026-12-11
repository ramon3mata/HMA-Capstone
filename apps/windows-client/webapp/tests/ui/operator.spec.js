import { test, expect } from '@playwright/test';

test('complete simulated operator workflow with Portuguese, profile, review and acceptance', async ({ page, request }) => {
  await page.goto('/');
  await expect(page.getByText('SIMULACIÓN: IA y envíos de prueba; ningún mensaje real.')).toBeVisible();
  await expect(page.locator('.wa-customer-profile')).toContainText('SIMULATION Leadership Program');
  await expect(page.locator('.wa-customer-profile')).toContainText('Capacitación');
  await page.getByRole('button', { name: 'Generar respuesta', exact: true }).click();
  await expect(page.locator('#ai-draft')).toHaveValue(/\[SIMULATION\]/);
  const before = await (await request.get('/api/messages')).json();
  expect(before.messages.filter((message) => message.direction === 'outbound')).toHaveLength(0);
  await page.getByRole('button', { name: 'PT', exact: true }).click();
  await expect(page.locator('.wa-customer-profile')).toContainText('Perfil do cliente');
  await expect(page.locator('.wa-customer-profile')).toContainText('Capacitação');
  await expect(page.locator('.wa-thread')).toContainText('Estamos interesados en capacitación de liderazgo');
  await expect(page.locator('html')).toHaveAttribute('lang', 'pt-BR');
  await page.screenshot({ path: 'test-results/operator-profile-pt.png' });
  await page.reload();
  await expect(page.getByRole('button', { name: 'PT', exact: true })).toHaveAttribute('aria-pressed', 'true');
  await page.getByRole('button', { name: 'Gerar resposta', exact: true }).click();
  await expect(page.locator('#ai-draft')).toHaveValue(/\[SIMULATION\]/);
  const edited = '[SIMULATION] Operator reviewed and edited the training information.';
  await page.locator('#ai-draft').fill(edited);
  await page.getByRole('button', { name: 'Enviar', exact: true }).click();
  await expect(page.getByText('Mensagem aceita pela Meta; entrega não confirmada.')).toBeVisible();
  await expect(page.locator('.wa-thread .out')).toContainText(edited);
  const after = await (await request.get('/api/messages')).json();
  expect(after.messages.filter((message) => message.direction === 'outbound')).toHaveLength(1);
  expect(after.messages.find((message) => message.direction === 'outbound').status).toBe('accepted');
  await page.getByRole('button', { name: 'Enviados', exact: true }).click();
  await expect(page.locator('.wa-chat.active')).toContainText('Operator reviewed and edited');
  await page.getByRole('button', { name: 'EN', exact: true }).click();
  await expect(page.locator('.wa-customer-profile')).toContainText('Customer profile');
  await page.getByRole('button', { name: 'ES', exact: true }).click();
  await expect(page.locator('.wa-customer-profile')).toContainText('Perfil del cliente');
});

test('opt-out blocks sending and outreach explains exclusion', async ({ page }) => {
  await page.goto('/');
  await expect(page.locator('.wa-chats')).toContainText('15550100993');
  await page.locator('.wa-chat').filter({ hasText: '15550100993' }).click();
  await expect(page.locator('.wa-customer-profile')).toContainText('No contactar');
  await page.locator('#ai-draft').fill('[SIMULATION] This must remain unsent.');
  await expect(page.getByRole('button', { name: 'Enviar', exact: true })).toBeDisabled();
  await page.getByRole('button', { name: 'Contacto proactivo', exact: true }).click();
  await page.getByRole('button', { name: /No elegibles/ }).click();
  await expect(page.locator('.wa-outreach')).toContainText('El cliente pidió no ser contactado.');
});

test('document actions are explicit and browser reports desktop requirement', async ({ page }) => {
  await page.goto('/');
  await expect(page.getByRole('button', { name: 'Abrir documento', exact: true })).toHaveCount(2);
  await expect(page.locator('.wa-thread')).toContainText('SIMULATION-example.pdf');
  await expect(page.locator('.wa-thread')).toContainText('SIMULATION-example.docx');
  await expect(page.locator('.wa-attach-btn')).toHaveClass(/disabled/);
  await expect(page.locator('.wa-attach-btn input')).toBeDisabled();
  await page.getByRole('button', { name: 'Abrir documento', exact: true }).first().click();
  await expect(page.getByText('Disponible en la aplicación de escritorio.')).toBeVisible();
});

test('provider mismatch prevents operator sending without bridge fallback', async ({ page }) => {
  const bridgeRequests = [];
  page.on('request', (request) => { if (request.url().includes('/bridge/')) bridgeRequests.push(request.url()); });
  await page.route('**/api/health', (route) => route.fulfill({ json: { ok: true, whatsapp_provider: 'invalid' } }));
  await page.goto('/');
  await expect(page.getByText('Proveedor de WhatsApp incompatible')).toBeVisible();
  await expect(page.getByRole('button', { name: 'Enviar', exact: true })).toHaveCount(0);
  expect(bridgeRequests).toEqual([]);
});

test('late AI response cannot replace operator edits', async ({ page }) => {
  let release;
  const ready = new Promise((resolve) => { release = resolve; });
  await page.route('**/api/generate-response', async (route) => {
    await ready;
    await route.fulfill({ json: { ok: true, response: '[SIMULATION] stale AI draft' } });
  });
  await page.goto('/');
  await page.getByRole('button', { name: 'Generar respuesta', exact: true }).click();
  await page.locator('#ai-draft').fill('Operator text entered while AI is pending.');
  release();
  await expect(page.getByRole('button', { name: 'Generar respuesta', exact: true })).toBeEnabled();
  await expect(page.locator('#ai-draft')).toHaveValue('Operator text entered while AI is pending.');
});

test('late AI response cannot enter a different customer conversation', async ({ page }) => {
  let release;
  const ready = new Promise((resolve) => { release = resolve; });
  await page.route('**/api/generate-response', async (route) => {
    const chatId = route.request().postDataJSON().chat_id;
    if (chatId === '15550100991') await ready;
    await route.fulfill({ json: { ok: true, response: chatId === '15550100991'
      ? '[SIMULATION] response for previous customer' : '[SIMULATION] response for current customer' } });
  });
  await page.goto('/');
  await page.getByRole('button', { name: 'Generar respuesta', exact: true }).click();
  await page.locator('.wa-chat').filter({ hasText: '15550100993' }).click();
  await expect(page.locator('.wa-customer-profile')).toContainText('No contactar');
  release();
  await expect(page.getByRole('button', { name: 'Generar respuesta', exact: true })).toBeEnabled();
  await expect(page.locator('#ai-draft')).not.toHaveValue(/previous customer/);
});

test('uncertain request survives reload and editing cannot bypass its guard', async ({ page }) => {
  let sends = 0;
  await page.route('**/api/send-whatsapp', (route) => {
    sends += 1;
    return route.fulfill({ status: 502, json: { ok: false, error: 'meta_send_failed' } });
  });
  await page.goto('/');
  await expect(page.locator('.wa-customer-profile')).toContainText('SIMULATION Leadership Program');
  await page.locator('#ai-draft').fill('[SIMULATION] uncertain request');
  await page.getByRole('button', { name: 'Enviar', exact: true }).click();
  await expect(page.getByText('No se pudo confirmar el envío. Revisa el estado antes de reintentar.')).toBeVisible();
  expect(sends).toBe(1);
  await page.reload();
  await expect(page.locator('.wa-customer-profile')).toContainText('SIMULATION Leadership Program');
  await page.locator('#ai-draft').fill('[SIMULATION] different text after restart');
  await page.getByRole('button', { name: 'Enviar', exact: true }).click();
  await expect(page.getByText('No se pudo confirmar el envío. Revisa el estado antes de reintentar.')).toBeVisible();
  expect(sends).toBe(1);
});

test('accepted send does not erase text entered while the request was pending', async ({ page }) => {
  let release;
  const ready = new Promise((resolve) => { release = resolve; });
  await page.route('**/api/send-whatsapp', async (route) => {
    await ready;
    await route.fulfill({ json: { ok: true, provider: 'meta', delivery_status: 'accepted' } });
  });
  await page.goto('/');
  await expect(page.locator('.wa-customer-profile')).toContainText('SIMULATION Leadership Program');
  await page.locator('#ai-draft').fill('[SIMULATION] reviewed first message');
  const sending = page.waitForRequest('**/api/send-whatsapp');
  await page.getByRole('button', { name: 'Enviar', exact: true }).click();
  await sending;
  await page.locator('#ai-draft').fill('[SIMULATION] new text typed during acceptance');
  release();
  await expect(page.getByText('Mensaje aceptado por Meta; entrega no confirmada.')).toBeVisible();
  await expect(page.locator('#ai-draft')).toHaveValue('[SIMULATION] new text typed during acceptance');
});

test('late AI draft is discarded when switching pending questions in the same chat', async ({ page }) => {
  const now = Date.now();
  await page.route('**/api/messages', (route) => route.fulfill({ json: { messages: [
    { id: 502, chat_id: '15550100991', chat_name: 'SIMULATION Customer', message: 'Question B',
      timestamp: new Date(now).toISOString(), status: 'pending', direction: 'inbound' },
    { id: 501, chat_id: '15550100991', chat_name: 'SIMULATION Customer', message: 'Question A',
      timestamp: new Date(now - 120000).toISOString(), status: 'pending', direction: 'inbound' },
  ] } }));
  let release;
  const ready = new Promise((resolve) => { release = resolve; });
  await page.route('**/api/generate-response', async (route) => {
    await ready;
    await route.fulfill({ json: { ok: true, response: '[SIMULATION] answer to Question B' } });
  });
  await page.goto('/');
  await expect(page.locator('.wa-pending-item.active')).toContainText('Question B');
  await page.getByRole('button', { name: 'Generar respuesta', exact: true }).click();
  await page.locator('.wa-pending-item').filter({ hasText: 'Question A' }).click();
  await expect(page.locator('.wa-pending-item.active')).toContainText('Question A');
  release();
  await expect(page.getByRole('button', { name: 'Generar respuesta', exact: true })).toBeEnabled();
  await expect(page.locator('#ai-draft')).toHaveValue('');
});

test('Meta acceptance remains confirmable beyond the previous 25 second timeout', async ({ page }) => {
  await page.clock.install();
  let release;
  const ready = new Promise((resolve) => { release = resolve; });
  await page.route('**/api/send-whatsapp', async (route) => {
    await ready;
    await route.fulfill({ json: { ok: true, provider: 'meta', delivery_status: 'accepted' } });
  });
  await page.goto('/');
  await expect(page.locator('.wa-customer-profile')).toContainText('SIMULATION Leadership Program');
  await page.locator('#ai-draft').fill('[SIMULATION] acceptance with delayed learning');
  const sending = page.waitForRequest('**/api/send-whatsapp');
  await page.getByRole('button', { name: 'Enviar', exact: true }).click();
  await sending;
  await page.clock.fastForward(26000);
  release();
  await expect(page.getByText('Mensaje aceptado por Meta; entrega no confirmada.')).toBeVisible();
});
