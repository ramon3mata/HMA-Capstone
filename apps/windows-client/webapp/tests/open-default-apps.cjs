// Explicit smoke command: launches the real OS PDF/Word applications.
// Refuses to run against a backend that is not the isolated simulation.
const { app, shell } = require('electron');
const path = require('node:path');
const { openDocument } = require('../electron/documents.cjs');

const cacheDir = path.resolve(__dirname, '../test-results/default-app-smoke');
app.setPath('userData', path.join(cacheDir, 'electron-profile'));
app.whenReady().then(async () => {
  let failed = false;
  try {
    const apiUrl = 'http://127.0.0.1:8000';
    const token = String(process.env.VALENTINA_OPERATOR_TOKEN || '').trim();
    const headers = token ? { Authorization: `Bearer ${token}` } : {};
    const health = await (await fetch(`${apiUrl}/health`, { headers, redirect: 'error' })).json();
    if (health.simulation !== true) throw new Error('Isolated simulation backend is required');
    const { messages } = await (await fetch(`${apiUrl}/messages`, { headers, redirect: 'error' })).json();
    for (const name of ['SIMULATION-example.pdf', 'SIMULATION-example.docx']) {
      const message = messages.find((item) => item.file_name === name);
      if (!message) throw new Error(`Missing fixture: ${name}`);
      try {
        const result = await openDocument({ messageId: message.id, apiUrl, cacheDir, token, openPath: shell.openPath });
        console.log(JSON.stringify({ fixture: name, ...result, check: 'real OS openPath dispatch; visual rendering not inspected' }));
      } catch (error) {
        failed = true;
        console.log(JSON.stringify({ fixture: name, ok: false, error: error.message }));
      }
    }
  } catch (error) {
    failed = true;
    console.error(error.message);
  } finally {
    app.exit(failed ? 1 : 0);
  }
});
