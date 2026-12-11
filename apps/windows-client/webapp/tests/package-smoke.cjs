// Explicit offline package check. Import libraries, never create WhatsApp clients.
const { app } = require('electron');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const { createRequire } = require('node:module');
const { pathToFileURL } = require('node:url');
const asar = require('@electron/asar');
const http = require('node:http');
const https = require('node:https');
const net = require('node:net');
const tls = require('node:tls');

const profile = fs.mkdtempSync(path.join(os.tmpdir(), 'hma-package-inspection-'));
app.setPath('userData', profile);
app.whenReady().then(async () => {
  try {
    let networkAttempts = 0;
    const denyNetwork = () => { networkAttempts++; throw new Error('Network is forbidden during package inspection'); };
    http.request = http.get = https.request = https.get = denyNetwork;
    net.connect = net.createConnection = net.Socket.prototype.connect = tls.connect = denyNetwork;
    global.fetch = denyNetwork;
    const resources = path.resolve(process.argv[2] || 'release/win-unpacked/resources');
    const archive = path.join(resources, 'app.asar');
    const names = asar.listPackage(archive).map((raw) => ({ raw, name: raw.replace(/\\/g, '/') }))
      .filter(({ raw }) => !asar.statFile(archive, raw.slice(1)).files);
    const forbidden = names.filter(({ name }) => /(^|\/)(tests?|__tests__|fixtures|examples|coverage|\.github|\.security-audit|test-results|playwright-report)(\/|$)|\.(?:test|spec)\.[cm]?[jt]sx?$|\.env|\.(?:map|sqlite|sqlite3|db)$/.test(name));
    if (forbidden.length) throw new Error(`Unexpected packaged artifacts: ${forbidden.map((item) => item.name).join(', ')}`);
    const markers = ['synthetic-browser-test-token', 'synthetic-test-app-secret', 'synthetic-demo-app-secret',
      'SIMULATION-example.pdf', 'wamid.simulation.inbound', 'hmaTestOpenedDocuments'];
    const credentialPattern = /-----BEGIN (?:RSA |EC |OPENSSH |ENCRYPTED )?PRIVATE KEY-----\s+[A-Za-z0-9+/=\r\n]{64,}-----END/;
    let inspectedBytes = 0;
    for (const { raw, name } of names) {
      const bytes = asar.extractFile(archive, raw.slice(1));
      inspectedBytes += bytes.length;
      if (markers.some((marker) => bytes.includes(marker)) || credentialPattern.test(bytes.toString('utf8'))) {
        throw new Error(`Credential or application fixture marker in ${name}`);
      }
    }
    // Resolve from the packaged application, rather than the development install.
    const packagedRequire = createRequire(path.join(archive, 'package.json'));
    const loaded = [];
    for (const name of ['axios', 'express', 'qrcode', 'qrcode-terminal', 'react', 'react-dom', 'pino', 'whatsapp-web.js']) {
      if (!packagedRequire.resolve(name).startsWith(archive + path.sep + 'node_modules' + path.sep)) {
        throw new Error(`Dependency resolved outside the package: ${name}`);
      }
      packagedRequire(name);
      loaded.push(name);
    }
    const baileysEntry = packagedRequire.resolve('baileys');
    if (!baileysEntry.startsWith(archive + path.sep + 'node_modules' + path.sep)) throw new Error('Baileys resolved outside the package');
    await import(pathToFileURL(baileysEntry).href);
    loaded.push('baileys');
    if (networkAttempts) throw new Error('A packaged dependency attempted network access');
    console.log(JSON.stringify({ ok: true, asarFiles: names.length, inspectedBytes, forbiddenArtifacts: 0,
      credentialOrFixtureMarkers: 0, loadedPackagedDependencies: loaded,
      whatsappClientsCreated: 0, networkAttempts }));
    app.exit(0);
  } catch (error) {
    console.error(error.message);
    app.exit(1);
  }
});
