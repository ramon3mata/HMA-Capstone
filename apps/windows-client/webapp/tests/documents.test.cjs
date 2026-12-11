const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const os = require('node:os');
const path = require('node:path');
const { openDocument, cleanupDocuments } = require('../electron/documents.cjs');

async function fixture(t, options = {}) {
  const cacheDir = await fs.mkdtemp(path.join(os.tmpdir(), 'hma-doc-test-'));
  t.after(() => fs.rm(cacheDir, { recursive: true, force: true }));
  const opened = [];
  const calls = [];
  return { opened, calls, options: {
    cacheDir, messageId: 1, apiUrl: 'https://backend.example.invalid',
    fetchImpl: async (...args) => {
      calls.push(args);
      return new Response(Buffer.from('%PDF-1.4\n%%EOF'), { headers: { 'content-type': 'application/pdf' } });
    },
    openPath: async (file) => { opened.push(file); return ''; }, ...options,
  } };
}

test('PDF opens only from fixed backend route into generated cache path', async (t) => {
  const f = await fixture(t);
  assert.equal((await openDocument(f.options)).ok, true);
  assert.match(f.opened[0], /[a-f0-9-]+\.pdf$/);
  assert.equal(f.calls[0][0], 'https://backend.example.invalid/documents/1');
  assert.equal(f.calls[0][1].redirect, 'error');
  assert.equal(await fs.readFile(f.opened[0], 'utf8'), '%PDF-1.4\n%%EOF');
});

test('DOCX uses Word extension and default application adapter', async (t) => {
  const f = await fixture(t, { fetchImpl: async () => new Response(Buffer.from([0x50, 0x4b, 3, 4, 1]), {
    headers: { 'content-type': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document' },
  }) });
  assert.equal((await openDocument(f.options)).ok, true);
  assert.match(f.opened[0], /\.docx$/);
});

test('renderer paths, objects and invalid IDs cannot trigger network or opening', async (t) => {
  const f = await fixture(t);
  for (const messageId of ['../secret', '1', {}, 0, -1, NaN, 1.1]) {
    await assert.rejects(openDocument({ ...f.options, messageId }));
  }
  assert.deepEqual(f.calls, []);
  assert.deepEqual(f.opened, []);
});

test('unsafe backend protocols and embedded credentials are rejected', async (t) => {
  const f = await fixture(t);
  for (const apiUrl of ['file:///secret', 'http://remote.invalid', 'https://user:secret@example.invalid',
    'https://example.invalid?token=secret', 'https://example.invalid#fragment']) {
    await assert.rejects(openDocument({ ...f.options, apiUrl }));
  }
  assert.deepEqual(f.calls, []);
});

test('HTTP errors, unsupported types and bad signatures never open', async (t) => {
  const f = await fixture(t);
  for (const response of [new Response('no', { status: 404 }),
    new Response('exe', { headers: { 'content-type': 'application/octet-stream' } }),
    new Response(Buffer.from([0x50, 0x4b, 3, 4, 1]), { headers: { 'content-type': 'constructor' } }),
    new Response('MZexe', { headers: { 'content-type': 'application/pdf' } })]) {
    await assert.rejects(openDocument({ ...f.options, fetchImpl: async () => response }));
  }
  assert.deepEqual(f.opened, []);
});

test('oversized header and streamed payload are rejected before opening', async (t) => {
  const f = await fixture(t);
  const response = () => new Response(Buffer.alloc(10 * 1024 * 1024 + 1), { headers: { 'content-type': 'application/pdf' } });
  await assert.rejects(openDocument({ ...f.options, fetchImpl: async () => response() }));
  await assert.rejects(openDocument({ ...f.options, fetchImpl: async () => new Response('', {
    headers: { 'content-type': 'application/pdf', 'content-length': String(11 * 1024 * 1024) },
  }) }));
  assert.deepEqual(f.opened, []);
});

test('missing default application reports failure and removes downloaded file', async (t) => {
  const f = await fixture(t, { openPath: async () => 'No association' });
  await assert.rejects(openDocument(f.options), /document_no_default_application/);
  assert.deepEqual(await fs.readdir(f.options.cacheDir), []);
});

test('OS opening exceptions also remove the cached customer document', async (t) => {
  const f = await fixture(t, { openPath: async () => { throw new Error('OS opening failed'); } });
  await assert.rejects(openDocument(f.options), /OS opening failed/);
  assert.deepEqual(await fs.readdir(f.options.cacheDir), []);
});

test('document authentication stays in headers and redirects remain blocked', async (t) => {
  const f = await fixture(t, { token: 'synthetic-document-token' });
  await openDocument(f.options);
  assert.deepEqual(f.calls[0][1].headers, { Authorization: 'Bearer synthetic-document-token' });
  assert.equal(f.calls[0][1].redirect, 'error');
  assert.equal(f.calls[0][0].includes('synthetic-document-token'), false);
});

test('cache cleanup removes expired generated files and preserves fresh or unrelated files', async (t) => {
  const f = await fixture(t);
  await openDocument(f.options);
  const expired = f.opened[0];
  const now = Date.now();
  await fs.utimes(expired, new Date(now - 86400001), new Date(now - 86400001));
  await fs.writeFile(path.join(f.options.cacheDir, 'operator-notes.pdf'), 'unrelated');
  await fs.mkdir(path.join(f.options.cacheDir, 'unrelated-directory'));
  await cleanupDocuments(f.options.cacheDir, now);
  assert.deepEqual((await fs.readdir(f.options.cacheDir)).sort(), ['operator-notes.pdf', 'unrelated-directory']);
  await openDocument(f.options);
  await cleanupDocuments(f.options.cacheDir, now);
  assert.equal((await fs.readdir(f.options.cacheDir)).length, 3);
});
