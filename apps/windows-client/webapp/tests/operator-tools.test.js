import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import http from 'node:http';
import serviceHealth from '../electron/service-health.cjs';
import tools from '../electron/operator-tools.cjs';
import { unreadCounts, deliveryText } from '../src/operator-tools.js';
import { translate } from '../src/translations.js';

test('notifications default off; previews never escape without explicit opt-in', () => {
  const preferences = tools.cleanPreferences({});
  const message = { messageId: 12, preview: 'Synthetic private customer text' };
  assert.equal(tools.notificationContent(preferences, message), null);
  for (const language of ['es', 'en', 'pt']) {
    const generic = tools.notificationContent({ ...preferences, language, notifications: true }, message);
    assert.equal(generic.title, 'HMA AI-BOT');
    assert.equal(generic.body.includes('private'), false);
  }
  const visible = tools.notificationContent({ ...preferences, notifications: true, previews: true }, message);
  assert.equal(visible.body, message.preview);
  assert.equal(tools.notificationContent({ ...preferences, notifications: true }, { messageId: '../secret' }), null);
});

test('notification content is bounded plaintext, with no HTML or path operation', () => {
  const value = tools.notificationContent({language:'en',notifications:true,previews:true}, {messageId:1,preview:'x\n'+'a'.repeat(1000)});
  assert.equal(value.body.length, 240);
  assert.equal(value.body.includes('\n'), false);
});

test('language and privacy preferences survive a new process/store instance with a strict schema', () => {
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'hma-preferences-test-'));
  try {
    const store = tools.preferenceStore(root);
    assert.deepEqual(store.read(), {language:'es',notifications:false,previews:false});
    store.save({language:'pt',notifications:true});
    assert.deepEqual(tools.preferenceStore(root).read(), {language:'pt',notifications:true,previews:false});
    assert.throws(() => store.save({token:'synthetic-never-store'}));
    assert.equal(fs.readFileSync(path.join(root,'operator-preferences.json'),'utf8').includes('token'), false);
    fs.writeFileSync(path.join(root,'operator-preferences.json'), '{broken');
    assert.deepEqual(store.read(), {language:'es',notifications:false,previews:false});
  } finally { fs.rmSync(root, {recursive:true,force:true}); }
});

test('unread is independent from reply workflow and isolated per customer', () => {
  const messages = [
    {id:1,chat_id:'A',direction:'inbound',status:'pending'},
    {id:2,chat_id:'A',direction:'inbound',status:'sent'},
    {id:3,chat_id:'B',direction:'inbound',status:'pending'},
    {id:4,chat_id:'B',direction:'outbound',status:'read'},
  ];
  assert.deepEqual(unreadCounts([...messages,messages[2]], {A:1}), {A:1,B:1});
  assert.deepEqual(unreadCounts(messages, {A:2,B:3}), {});
  assert.equal(messages[0].status, 'pending');
});

test('delivery indicators distinguish API acceptance and actual receipts in every UI language', () => {
  const states=['accepted','sent','delivered','read','failed','unknown'];
  assert.equal(new Set(states.map(status => deliveryText({status}))).size, states.length);
  assert.equal(deliveryText({status:'accepted',delivery_status:'read'}), 'Leído');
  for (const status of states) for (const language of ['en','pt']) {
    assert.notEqual(translate(language, deliveryText({status})), deliveryText({status}));
  }
});

test('desktop startup allows a bounded backend model-health probe to finish', async () => {
  const server=http.createServer((_request,response) => setTimeout(() => { response.writeHead(200); response.end('{"ok":true}'); },2000));
  await new Promise(resolve => server.listen(0,'127.0.0.1',resolve));
  try { assert.equal(await serviceHealth.waitForUrl(`http://127.0.0.1:${server.address().port}/health`,4000), true); }
  finally { await new Promise(resolve => server.close(resolve)); }
});
