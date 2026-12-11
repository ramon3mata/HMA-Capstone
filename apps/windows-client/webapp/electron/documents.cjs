const fs = require('node:fs/promises');
const path = require('node:path');
const { randomUUID } = require('node:crypto');
const { trustedBackend } = require('./security.cjs');

const MAX_BYTES = 10 * 1024 * 1024;
const EXTENSIONS = {
  'application/pdf': '.pdf',
  'application/vnd.openxmlformats-officedocument.wordprocessingml.document': '.docx',
};

async function cleanupDocuments(cacheDir, now = Date.now()) {
  try {
    // Only our generated regular files; never follow symlinks or traverse directories.
    const directory = await fs.lstat(cacheDir);
    if (!directory.isDirectory() || directory.isSymbolicLink() || await fs.realpath(cacheDir) !== path.resolve(cacheDir)) return;
    for (const entry of await fs.readdir(cacheDir, { withFileTypes: true })) {
      if (!entry.isFile() || !/^[a-f0-9-]{36}\.(pdf|docx)$/.test(entry.name)) continue;
      const file = path.join(cacheDir, entry.name);
      const stat = await fs.lstat(file);
      if (stat.isFile() && now - stat.mtimeMs >= 24 * 60 * 60 * 1000) await fs.unlink(file).catch(() => {});
    }
  } catch { /* A locked Windows document can be retried on the next cleanup. */ }
}

async function openDocument({ messageId, apiUrl, cacheDir, token = '', fetchImpl = fetch, openPath, onProgress = () => {} }) {
  if (!Number.isSafeInteger(messageId) || messageId < 1) throw new Error('document_invalid_id');
  trustedBackend(apiUrl);
  // Only an ID crosses IPC. The renderer cannot choose paths, URLs or commands.
  const response = await fetchImpl(`${apiUrl.replace(/\/+$/, '')}/documents/${messageId}`, {
    redirect: 'error', signal: AbortSignal.timeout(60000),
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  });
  const mime = response.headers.get('content-type')?.split(';')[0].trim().toLowerCase();
  const extension = Object.hasOwn(EXTENSIONS, mime) ? EXTENSIONS[mime] : undefined;
  if (!response.ok && mime === 'application/json') {
    let bytes = 0;
    const parts = [];
    for await (const part of response.body) {
      bytes += part.length;
      if (bytes > 8192) break;
      parts.push(part);
    }
    let code;
    try { code = JSON.parse(Buffer.concat(parts).toString('utf8')).error; } catch { /* sanitized below */ }
    if (['document_media_expired_or_unavailable', 'document_meta_not_configured',
      'document_meta_download_failed', 'document_active_content', 'document_invalid_size_or_type'].includes(code)) throw new Error(code);
  }
  if (!response.ok || !extension || Number(response.headers.get('content-length')) > MAX_BYTES) {
    throw new Error('document_not_permitted');
  }
  const chunks = [];
  let size = 0;
  for await (const chunk of response.body) {
    size += chunk.length;
    if (size > MAX_BYTES) throw new Error('document_too_large');
    chunks.push(chunk);
  }
  const content = Buffer.concat(chunks);
  if (size < 5 || (extension === '.pdf' ? content.subarray(0, 5).toString() !== '%PDF-' : content.readUInt32LE(0) !== 0x04034b50)) {
    throw new Error('document_invalid_signature');
  }
  await fs.mkdir(cacheDir, { recursive: true, mode: 0o700 });
  if ((await fs.lstat(cacheDir)).isSymbolicLink() || await fs.realpath(cacheDir) !== path.resolve(cacheDir)) {
    throw new Error('document_invalid_cache_path');
  }
  await cleanupDocuments(cacheDir);
  const output = path.join(cacheDir, `${randomUUID()}${extension}`);
  await fs.writeFile(output, content, { flag: 'wx', mode: 0o600 });
  try {
    onProgress('opening');
    const error = await openPath(output);
    if (error) throw new Error('document_no_default_application');
  } catch (error) {
    await fs.unlink(output).catch(() => {});
    throw error;
  }
  return { ok: true, size };
}

module.exports = { openDocument, cleanupDocuments };
