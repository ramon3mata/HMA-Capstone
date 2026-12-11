const http = require('node:http');
const https = require('node:https');

// Main-process service readiness. Node's transports do not follow redirects.
function waitForUrl(url, timeoutMs = 25000, headers = {}) {
  const startedAt = Date.now();
  return new Promise((resolve) => {
    function tryOnce() {
      if (Date.now() - startedAt >= timeoutMs) { resolve(false); return; }
      let target;
      try { target = new URL(url); } catch { resolve(false); return; }
      if (!['http:', 'https:'].includes(target.protocol) || target.username || target.password) {
        resolve(false);
        return;
      }
      const retry = () => {
        const remaining = timeoutMs - (Date.now() - startedAt);
        if (remaining <= 0) resolve(false);
        else setTimeout(tryOnce, Math.min(700, remaining));
      };
      const transport = target.protocol === 'https:' ? https : http;
      const req = transport.get(target, { headers }, (res) => {
        res.resume();
        if (res.statusCode >= 200 && res.statusCode < 300) resolve(true);
        else if (res.statusCode >= 300 && res.statusCode < 400) resolve(false);
        else retry();
      });
      req.on('error', retry);
      // Backend health can include a bounded private RAG/model probe. Do not
      // repeatedly abandon a healthy backend before that probe can finish.
      req.setTimeout(Math.max(1, Math.min(14000, timeoutMs - (Date.now() - startedAt))), () => req.destroy());
    }
    tryOnce();
  });
}

module.exports = { waitForUrl };
