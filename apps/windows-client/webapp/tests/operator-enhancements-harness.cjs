// Test-only OS adapters; excluded from production packaging.
const { app, Notification, clipboard } = require('electron');
app.setPath('userData', process.env.HMA_TEST_DATA);
global.hmaNotificationSamples = [];
global.hmaClipboardSamples = [];
const OriginalNotification = Notification;
OriginalNotification.prototype.show = function () {
  global.hmaNotificationSamples.push({ title: this.title, body: this.body });
};
clipboard.writeText = text => { global.hmaClipboardSamples.push(text); };
require('../electron/main.cjs');
