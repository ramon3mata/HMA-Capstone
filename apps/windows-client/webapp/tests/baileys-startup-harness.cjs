// Test-only loader: replace exactly the live bridge module before it can run.
const { app } = require('electron');
const path = require('node:path');
const { pathToFileURL } = require('node:url');
const { registerHooks } = require('node:module');
const express = require('express');
const { bridgeSecurity } = require('../electron/bridge-security.cjs');

app.setPath('userData', process.env.HMA_TEST_DATA);
global.hmaBridgeStartupRequests = [];
let server;
global.hmaStartTestBridge = async () => {
  const bridge = express();
  bridge.use((req, _res, next) => {
    global.hmaBridgeStartupRequests.push({ path: req.path,
      authorized: req.headers.authorization === `Bearer ${process.env.VALENTINA_BRIDGE_TOKEN}` });
    next();
  });
  bridge.use(bridgeSecurity(process.env.VALENTINA_BRIDGE_TOKEN));
  bridge.use((_req, res) => res.json({ ok: true, ready: false, chats: [], contacts: [] }));
  await new Promise((resolve, reject) => {
    server = bridge.listen(3002, '127.0.0.1', resolve).on('error', reject);
  });
};
const target = pathToFileURL(path.resolve(__dirname, '../electron/baileys/server.mjs')).href;
registerHooks({ load(url, context, nextLoad) {
  return url === target
    ? { format: 'module', source: 'await globalThis.hmaStartTestBridge();', shortCircuit: true }
    : nextLoad(url, context);
} });
app.on('before-quit', () => server?.close());
require('../electron/main.cjs');
