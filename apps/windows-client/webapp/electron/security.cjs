const path = require('node:path');
const { fileURLToPath } = require('node:url');

function trustedBackend(value) {
  const target = new URL(value);
  const loopback = target.protocol === 'http:' && ['localhost', '127.0.0.1', '[::1]'].includes(target.hostname);
  if ((target.protocol !== 'https:' && !loopback) || target.username || target.password || target.search || target.hash) {
    throw new Error('untrusted_backend_endpoint');
  }
  if (/%(?:2f|5c|25|00|3f|23)/i.test(target.pathname)) throw new Error('ambiguous_backend_path');
  return target;
}

function withinEndpoint(value, base) {
  const target = new URL(value);
  const root = trustedBackend(base);
  const prefix = root.pathname.replace(/\/+$/, '');
  return target.origin === root.origin && !target.username && !target.password
    && !/%(?:2f|5c|25|00|3f|23)/i.test(target.pathname)
    && (target.pathname === prefix || target.pathname.startsWith(prefix + '/'));
}

function trustedRenderer(value, indexPath) {
  try {
    const target = new URL(value);
    return target.protocol === 'file:' && path.resolve(fileURLToPath(target)) === path.resolve(indexPath);
  } catch { return false; }
}

function credentialHeaders(existing, value, backend, operatorToken, bridgeToken) {
  const headers = Object.fromEntries(Object.entries(existing).filter(([key]) => key.toLowerCase() !== 'authorization'));
  // Recompute on every redirect so inherited headers cannot escape the configured path.
  if (operatorToken && withinEndpoint(value, backend)) headers.Authorization = `Bearer ${operatorToken}`;
  else if (bridgeToken && withinEndpoint(value, 'http://127.0.0.1:3002')) headers.Authorization = `Bearer ${bridgeToken}`;
  return headers;
}

function redactLog(value, secrets = []) {
  let output = String(value);
  for (const secret of secrets) if (secret) output = output.split(secret).join('[REDACTED]');
  return output.replace(/Bearer\s+[^\s"']+/gi, 'Bearer [REDACTED]')
    .replace(/(https?:\/\/)[^/\s@]+@/gi, '$1[REDACTED]@')
    .replace(/([?&](?:access_token|token|api_key|secret|password)=)[^&\s]+/gi, '$1[REDACTED]');
}

module.exports = { trustedBackend, withinEndpoint, trustedRenderer, credentialHeaders, redactLog };
