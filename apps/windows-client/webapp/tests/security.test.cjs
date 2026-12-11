const test = require('node:test');
const assert = require('node:assert/strict');
const express = require('express');
const http = require('node:http');
const { waitForUrl } = require('../electron/service-health.cjs');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { bridgeSecurity } = require('../electron/bridge-security.cjs');
const { trustedBackend, trustedRenderer, withinEndpoint, credentialHeaders, redactLog } = require('../electron/security.cjs');

test('backend URLs require HTTPS or loopback; credentials cannot reach another origin or path', () => {
  for (const value of ['http://remote.invalid', 'file:///secret', 'https://user:secret@backend.invalid',
    'https://backend.invalid?token=secret', 'https://backend.invalid#fragment']) assert.throws(() => trustedBackend(value));
  for (const value of ['https://backend.invalid/operator', 'http://127.0.0.1:8000']) assert.doesNotThrow(() => trustedBackend(value));
  assert.equal(withinEndpoint('https://backend.invalid/operator/messages', 'https://backend.invalid/operator'), true);
  for (const value of ['https://backend.invalid.evil/operator', 'https://evil.invalid/operator',
    'https://backend.invalid/operator-other/messages', 'https://backend.invalid/operator/../secret',
    'https://backend.invalid/operator/%2e%2e%2fsecret', 'https://backend.invalid/operator/%255csecret',
    'http://backend.invalid/operator/messages']) assert.equal(withinEndpoint(value, 'https://backend.invalid/operator'), false);
});

test('protected bridge readiness authenticates without forwarding credentials on redirects', async (t) => {
  const seen = [];
  const server = http.createServer((req, res) => {
    seen.push({ path: req.url, authorization: req.headers.authorization });
    if (req.url === '/redirect') {
      res.writeHead(302, { Location: '/exfiltrate' });
    } else res.writeHead(req.headers.authorization === 'Bearer synthetic-probe-token' ? 200 : 401);
    res.end();
  }).listen(0, '127.0.0.1');
  await new Promise((resolve) => server.once('listening', resolve));
  t.after(() => new Promise((resolve) => server.close(resolve)));
  const base = `http://127.0.0.1:${server.address().port}`;
  assert.equal(await waitForUrl(base + '/status', 30), false);
  assert.equal(await waitForUrl(base + '/status', 100, { Authorization: 'Bearer synthetic-probe-token' }), true);
  assert.equal(await waitForUrl(base + '/redirect', 100, { Authorization: 'Bearer synthetic-probe-token' }), false);
  assert.equal(seen.some((item) => item.path === '/exfiltrate'), false);
  assert.equal(seen.some((item) => item.path === '/status' && item.authorization === 'Bearer synthetic-probe-token'), true);
});

test('only the actual packaged renderer file can request privileged operations', () => {
  const index = path.resolve('dist/index.html');
  assert.equal(trustedRenderer(pathToFileURL(index).href + '?apiUrl=test', index), true);
  for (const value of ['data:text/html,test', 'https://evil.invalid', pathToFileURL(path.resolve('other.html')).href]) {
    assert.equal(trustedRenderer(value, index), false);
  }
});

test('redirects cannot inherit operator credentials outside their endpoint', () => {
  const base = 'https://backend.invalid/operator';
  const initial = credentialHeaders({}, base + '/messages', base, 'operator-secret', 'bridge-secret');
  assert.equal(initial.Authorization, 'Bearer operator-secret');
  for (const target of ['https://evil.invalid/messages', 'https://backend.invalid/other', 'http://127.0.0.1:9999/messages']) {
    assert.deepEqual(credentialHeaders(initial, target, base, 'operator-secret', 'bridge-secret'), {});
  }
  assert.deepEqual(credentialHeaders(initial, 'http://127.0.0.1:3002/send', base, 'operator-secret', 'bridge-secret'),
    { Authorization: 'Bearer bridge-secret' });
});

test('desktop logs redact tokens and URL credentials', () => {
  const logged = redactLog('configured-secret Bearer bearer-secret https://user:pass@backend.invalid/?api_key=query-secret', ['configured-secret']);
  for (const secret of ['configured-secret', 'bearer-secret', 'user:pass', 'query-secret']) assert.equal(logged.includes(secret), false);
  assert.equal(logged.includes('backend.invalid'), true);
});

test('production bridge cannot start with an empty credential', () => {
  const previous = process.env.HMA_ENV;
  try {
    process.env.HMA_ENV = 'PRODUCTION';
    assert.throws(() => bridgeSecurity(' '), /VALENTINA_BRIDGE_TOKEN/);
    assert.doesNotThrow(() => bridgeSecurity('synthetic-bridge-token'));
  } finally {
    if (previous === undefined) delete process.env.HMA_ENV;
    else process.env.HMA_ENV = previous;
  }
});

test('bridge auth and origin checks precede private files and send routes', async (t) => {
  const app = express();
  app.use(bridgeSecurity('synthetic-bridge-token'));
  let actions = 0;
  app.get('/health', (_req, res) => res.json({ ok: true }));
  app.use((_req, res) => { actions++; res.json({ ok: true }); });
  const server = app.listen(0, '127.0.0.1');
  await new Promise((resolve) => server.once('listening', resolve));
  t.after(() => new Promise((resolve) => server.close(resolve)));
  const base = `http://127.0.0.1:${server.address().port}`;
  for (const route of ['/send', '/send-file', '/public/customer.pdf', '/status']) {
    assert.equal((await fetch(base + route)).status, 401);
  }
  assert.equal(actions, 0);
  assert.equal((await fetch(base + '/health')).status, 200);
  const headers = { Authorization: 'Bearer synthetic-bridge-token', Origin: 'https://evil.invalid' };
  const denied = await fetch(base + '/send', { method: 'POST', headers });
  assert.equal(denied.status, 403);
  assert.equal(denied.headers.get('access-control-allow-origin'), null);
  assert.equal(actions, 0);
  headers.Origin = 'null';
  const allowed = await fetch(base + '/send', { method: 'POST', headers });
  assert.equal(allowed.status, 200);
  assert.equal(allowed.headers.get('access-control-allow-origin'), 'null');
  assert.equal(actions, 1);
  const reboundStatus = await new Promise((resolve, reject) => {
    http.get(base + '/send', { headers: { ...headers, Host: 'attacker.invalid' } }, (response) => {
      response.resume();
      resolve(response.statusCode);
    }).on('error', reject);
  });
  assert.equal(reboundStatus, 403);
});
