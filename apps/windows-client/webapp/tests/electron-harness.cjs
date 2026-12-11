// Test-only bootstrap. Production entry points have no simulated open switch.
const { app, shell } = require('electron');
const fs = require('node:fs');
const path = require('node:path');
app.setPath('userData', process.env.HMA_TEST_DATA);
const opened = [];
global.hmaTestOpenedDocuments = opened;
shell.openPath = async (file) => {
  const content = fs.readFileSync(file);
  opened.push({ extension: path.extname(file), size: content.length });
  return '';
};
require('../electron/main.cjs');
