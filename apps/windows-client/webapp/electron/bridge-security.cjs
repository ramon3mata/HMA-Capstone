const { timingSafeEqual } = require('node:crypto');

const LOCAL_ORIGINS = new Set(['null', 'http://127.0.0.1:5173', 'http://localhost:5173',
  'http://127.0.0.1:4173', 'http://localhost:4173', 'http://127.0.0.1:3002', 'http://127.0.0.1:3001']);

function bridgeSecurity(token = '') {
  token = String(token).trim();
  if (!token && String(process.env.HMA_ENV || '').trim().toLowerCase() === 'production') throw new Error('VALENTINA_BRIDGE_TOKEN is required in production');
  return (req, res, next) => {
    const origin = req.headers.origin;
    if (origin && !LOCAL_ORIGINS.has(origin)) return res.status(403).json({ ok: false, error: 'origin_not_permitted' });
    // Loopback binding alone does not prevent a browser DNS rebinding attack.
    if (!['127.0.0.1', 'localhost', '[::1]'].includes(req.hostname)) return res.status(403).json({ ok: false, error: 'host_not_permitted' });
    if (origin) res.setHeader('Access-Control-Allow-Origin', origin);
    res.setHeader('Vary', 'Origin');
    res.setHeader('Access-Control-Allow-Headers', 'Content-Type,Authorization');
    res.setHeader('Access-Control-Allow-Methods', 'GET,POST,OPTIONS');
    res.setHeader('Cache-Control', 'no-store');
    res.setHeader('X-Content-Type-Options', 'nosniff');
    if (req.method === 'OPTIONS') return res.sendStatus(204);
    if (req.path !== '/health' && token) {
      const supplied = Buffer.from(req.headers.authorization || '');
      const expected = Buffer.from(`Bearer ${token}`);
      if (supplied.length !== expected.length || !timingSafeEqual(supplied, expected)) return res.status(401).json({ ok: false, error: 'unauthorized' });
    }
    next();
  };
}

module.exports = { bridgeSecurity };
