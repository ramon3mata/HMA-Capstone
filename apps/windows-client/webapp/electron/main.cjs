const { app, BrowserWindow, shell, dialog, ipcMain, Notification, clipboard } = require('electron');
const { preferenceStore, notificationContent } = require('./operator-tools.cjs');
const { openDocument, cleanupDocuments } = require('./documents.cjs');
const { trustedBackend, trustedRenderer, credentialHeaders, redactLog } = require('./security.cjs');
const { randomBytes } = require('node:crypto');
const path = require('path');
const fs = require('fs');
const { waitForUrl } = require('./service-health.cjs');
const { format } = require('node:util');
const { spawn } = require('child_process');
const { pathToFileURL } = require('url');
if (process.platform === 'win32') app.setAppUserModelId('com.hma.aibot');

// Optional administrator-managed profile location; default existing profile stays
// unchanged. This controls persistence only, never authentication or providers.
const configuredProfile = String(process.env.VALENTINA_DESKTOP_PROFILE || '').trim();
if (configuredProfile) {
  if (!path.isAbsolute(configuredProfile)) throw new Error('desktop_profile_must_be_absolute');
  fs.mkdirSync(configuredProfile, { recursive: true, mode: 0o700 });
  if (fs.lstatSync(configuredProfile).isSymbolicLink()
      || fs.realpathSync(configuredProfile) !== path.resolve(configuredProfile)) throw new Error('unsafe_desktop_profile');
  app.setPath('userData', configuredProfile);
}

let mainWindow = null;
let backendProcess = null;
let bridgeStarted = false;
let bridgeStartPromise = null;

const APP_NAME = 'HMA AI-BOT';
const SPARK_RAG_URL = process.env.RAG_API_URL || 'http://127.0.0.1:8011';
const BACKEND_MODE = String(
  process.env.VALENTINA_BACKEND_MODE || 'local'
).trim().toLowerCase();
const REMOTE_BACKEND_URL = String(
  process.env.VALENTINA_REMOTE_BACKEND_URL || ''
).trim().replace(/\/+$/, '');
const USE_REMOTE_BACKEND = BACKEND_MODE === 'remote';
const OPERATOR_TOKEN = String(process.env.VALENTINA_OPERATOR_TOKEN || '').trim()
  || (USE_REMOTE_BACKEND ? '' : randomBytes(32).toString('hex'));
const BRIDGE_TOKEN = String(process.env.VALENTINA_BRIDGE_TOKEN || '').trim() || randomBytes(32).toString('hex');
// The bridge runs in this main process. Secrets never enter renderer URLs/state.
process.env.VALENTINA_BRIDGE_TOKEN = BRIDGE_TOKEN;
if (OPERATOR_TOKEN) process.env.VALENTINA_OPERATOR_TOKEN = OPERATOR_TOKEN;

const WHATSAPP_PROVIDER = String(
  process.env.WHATSAPP_PROVIDER || 'baileys'
).trim().toLowerCase();

const USE_META = WHATSAPP_PROVIDER === 'meta';

const gotSingleInstanceLock = app.requestSingleInstanceLock();

if (!gotSingleInstanceLock) {
  app.quit();
  process.exit(0);
}

function focusExistingWindow() {
  if (!mainWindow) return;

  if (mainWindow.isMinimized()) {
    mainWindow.restore();
  }

  mainWindow.show();
  mainWindow.focus();
}

app.on('second-instance', () => {
  appendLog(ELECTRON_LOG, 'Second instance blocked. Focusing existing window.');
  focusExistingWindow();
});


function getAppRoot() {
  if (app.isPackaged) {
    return process.resourcesPath;
  }

  return path.resolve(__dirname, '..', '..');
}

function getDistIndexPath() {
  return path.join(__dirname, '..', 'dist', 'index.html');
}

function getBackendExePath() {
  if (app.isPackaged) {
    return path.join(process.resourcesPath, 'backend', 'hma-backend.exe');
  }

  return path.resolve(__dirname, '..', '..', 'dist', 'hma-backend', 'hma-backend.exe');
}

function getBackendStartInfo() {
  if (app.isPackaged) {
    const exe = path.join(process.resourcesPath, 'backend', 'hma-backend.exe');
    return { command: exe, args: [], cwd: path.dirname(exe), label: exe };
  }

  const root = path.resolve(__dirname, '..', '..');
  const pythonExe = process.platform === 'win32'
    ? path.join(root, '.venv', 'Scripts', 'python.exe')
    : path.join(root, '.venv', 'bin', 'python');
  const mainPy = path.join(root, 'backend', 'main.py');

  if (fs.existsSync(pythonExe) && fs.existsSync(mainPy)) {
    return { command: pythonExe, args: [mainPy], cwd: root, label: `${pythonExe} ${mainPy}` };
  }

  const exe = getBackendExePath();
  return { command: exe, args: [], cwd: path.dirname(exe), label: exe };
}

function getBridgeRuntimePath() {
  return path.join(__dirname, 'baileys', 'server.mjs');
}

function getDataDir() {
  const configured = String(process.env.VALENTINA_DATA_DIR || '').trim();
  if (configured) return path.resolve(configured);
  const localAppData = String(process.env.LOCALAPPDATA || '').trim();

  if (localAppData) {
    return path.join(localAppData, 'ValentinaReview');
  }

  return path.join(getAppRoot(), 'data');
}

const DATA_DIR = getDataDir();
const LOG_DIR = path.join(DATA_DIR, 'electron_logs');
const BACKEND_LOG = path.join(LOG_DIR, 'backend.log');
const BRIDGE_LOG = path.join(LOG_DIR, 'bridge.log');
const ELECTRON_LOG = path.join(LOG_DIR, 'electron.log');

const BACKEND_URL = 'http://127.0.0.1:8000/health';
const BRIDGE_URL = 'http://127.0.0.1:3002/status';

function ensureLogDir() {
  try {
    fs.mkdirSync(LOG_DIR, { recursive: true });
  } catch (_err) {
    // ignore
  }
}

function safeLogText(text) {
  return redactLog(text, [OPERATOR_TOKEN, BRIDGE_TOKEN, process.env.META_ACCESS_TOKEN,
    process.env.META_APP_SECRET, process.env.META_WEBHOOK_VERIFY_TOKEN, process.env.VALENTINA_SYNC_API_KEY]);
}

function appendLog(filePath, text) {
  ensureLogDir();
  text = safeLogText(text);

  try {
    fs.appendFileSync(filePath, `[${new Date().toISOString()}] ${text}\n`, 'utf8');
  } catch (_err) {
    // ignore
  }
}

function installConsoleBridgeLogs() {
  const originalLog = console.log;
  const originalWarn = console.warn;
  const originalError = console.error;

  console.log = (...args) => {
    const text = safeLogText(format(...args));
    appendLog(BRIDGE_LOG, text);
    originalLog(text);
  };

  console.warn = (...args) => {
    const text = safeLogText(format(...args));
    appendLog(BRIDGE_LOG, `WARN: ${text}`);
    originalWarn(text);
  };

  console.error = (...args) => {
    const text = safeLogText(format(...args));
    appendLog(BRIDGE_LOG, `ERROR: ${text}`);
    originalError(text);
  };
}

function checkRequiredFiles() {
  const backendInfo = getBackendStartInfo();
  const bridgeRuntime = getBridgeRuntimePath();
  const indexPath = getDistIndexPath();

  const missing = [];

  if (!fs.existsSync(indexPath)) missing.push(indexPath);
  if (!USE_REMOTE_BACKEND && !fs.existsSync(backendInfo.command)) {
    missing.push(backendInfo.command);
  }
  if (!USE_META && !fs.existsSync(bridgeRuntime)) missing.push(bridgeRuntime);

  if (missing.length > 0) {
    dialog.showErrorBox(
      `${APP_NAME} - Archivos faltantes`,
      `No se encontraron estos archivos:\n\n${missing.join('\n')}\n\nRevisa el instalador o vuelve a generar el build.`
    );
    return false;
  }

  return true;
}

function startBackend() {
  if (backendProcess) return;

  const backendInfo = getBackendStartInfo();

  const env = {
    ...process.env,

    AI_PROVIDER: 'spark',
    RAG_API_URL: SPARK_RAG_URL,
    SPARK_RAG_LIMIT: process.env.SPARK_RAG_LIMIT || '3',

    ALLOW_LOCAL_OLLAMA_FALLBACK: 'false',
    ALLOW_PATTERN_FALLBACK: 'false',

    VALENTINA_DATA_DIR: DATA_DIR,
    WHATSAPP_BRIDGE_URL: 'http://127.0.0.1:3002',
  };

  appendLog(BACKEND_LOG, `Starting backend from ${backendInfo.label}`);
  appendLog(BACKEND_LOG, `RAG_API_URL=${SPARK_RAG_URL}`);
  appendLog(BACKEND_LOG, `VALENTINA_DATA_DIR=${DATA_DIR}`);

  backendProcess = spawn(backendInfo.command, backendInfo.args, {
    cwd: backendInfo.cwd,
    env,
    windowsHide: true,
    shell: false,
  });

  backendProcess.stdout.on('data', (data) => {
    appendLog(BACKEND_LOG, String(data));
  });

  backendProcess.stderr.on('data', (data) => {
    appendLog(BACKEND_LOG, String(data));
  });

  backendProcess.on('error', (err) => {
    appendLog(BACKEND_LOG, `Backend error: ${err.message}`);
  });

  backendProcess.on('exit', (code, signal) => {
    appendLog(BACKEND_LOG, `Backend exited. code=${code} signal=${signal}`);
    backendProcess = null;
  });
}

async function startBridge() {
  if (bridgeStarted) return;
  if (bridgeStartPromise) return bridgeStartPromise;

  const bridgeRuntime = getBridgeRuntimePath();

  process.env.PYTHON_WEBHOOK_URL = USE_REMOTE_BACKEND
    ? `${REMOTE_BACKEND_URL}/webhook`
    : 'http://127.0.0.1:8000/webhook';
  process.env.BAILEYS_PORT = '3002';
  process.env.BAILEYS_FORWARD_WEBHOOK = 'true';
  process.env.VALENTINA_DATA_DIR = DATA_DIR;

  appendLog(BRIDGE_LOG, `Starting Baileys bridge inside Electron from ${bridgeRuntime}`);
  appendLog(BRIDGE_LOG, `VALENTINA_DATA_DIR=${DATA_DIR}`);
  appendLog(BRIDGE_LOG, 'BAILEYS_FORWARD_WEBHOOK=true');

  installConsoleBridgeLogs();

  bridgeStartPromise = import(pathToFileURL(bridgeRuntime).href)
    .then(() => {
      bridgeStarted = true;
      appendLog(BRIDGE_LOG, 'Baileys bridge module loaded.');
    })
    .catch((err) => {
      bridgeStartPromise = null;
      appendLog(BRIDGE_LOG, `Baileys bridge import failed: ${err.message}`);
      throw err;
    });

  return bridgeStartPromise;
}

async function startServices() {
  ensureLogDir();

  if (!['meta', 'baileys'].includes(WHATSAPP_PROVIDER)) {
    dialog.showErrorBox(APP_NAME, 'Invalid WHATSAPP_PROVIDER.');
    return false;
  }

  if (USE_META && !USE_REMOTE_BACKEND) {
    dialog.showErrorBox(
      APP_NAME,
      'Meta requires VALENTINA_BACKEND_MODE=remote.'
    );
    return false;
  }

  if (USE_REMOTE_BACKEND) {
    try {
      trustedBackend(REMOTE_BACKEND_URL);
    } catch (_err) {
      dialog.showErrorBox(
        APP_NAME,
        'Meta requires an HTTPS backend URL or local SSH tunnel.'
      );
      return false;
    }
  }

  if (!checkRequiredFiles()) {
    return false;
  }


  if (USE_REMOTE_BACKEND) {
    if (!REMOTE_BACKEND_URL) {
      dialog.showErrorBox(
        `${APP_NAME} - Configuración remota incompleta`,
        'VALENTINA_REMOTE_BACKEND_URL es requerido cuando VALENTINA_BACKEND_MODE=remote.'
      );
      return false;
    }

    const remoteBackendOk = await waitForUrl(`${REMOTE_BACKEND_URL}/health`, 15000);

    if (!remoteBackendOk) {
      appendLog(
        ELECTRON_LOG,
        `Remote backend not reachable at ${REMOTE_BACKEND_URL}/health`
      );

      dialog.showErrorBox(
        `${APP_NAME} - Backend remoto no disponible`,
        `No se pudo conectar al backend remoto:\n${REMOTE_BACKEND_URL}`
      );

      return false;
    }

    appendLog(
      ELECTRON_LOG,
      `Remote backend reachable at ${REMOTE_BACKEND_URL}`
    );
  } else {
    startBackend();

    const backendOk = await waitForUrl(BACKEND_URL, 30000);
    if (!backendOk) {
      appendLog(BACKEND_LOG, 'Backend did not become ready in time.');

      dialog.showErrorBox(
        `${APP_NAME} - Backend no inició`,
        `No se pudo iniciar el backend local en 127.0.0.1:8000.\n\nRevisa el log:\n${BACKEND_LOG}`
      );

      return false;
    }
  }

  if (USE_META) {
    appendLog(ELECTRON_LOG, 'Meta mode: Baileys startup skipped.');
    return true;
  }

  try {
    await startBridge();
  } catch (err) {
    dialog.showErrorBox(
      `${APP_NAME} - Bridge no inició`,
      `No se pudo cargar el bridge de WhatsApp.\n\nError:\n${err.message}\n\nRevisa el log:\n${BRIDGE_LOG}`
    );

    return false;
  }

  const bridgeOk = await waitForUrl(BRIDGE_URL, 35000, { Authorization: `Bearer ${BRIDGE_TOKEN}` });
  if (!bridgeOk) {
    appendLog(BRIDGE_LOG, 'Bridge did not become ready in time.');

    dialog.showErrorBox(
      `${APP_NAME} - Bridge no inició`,
      `No se pudo iniciar el bridge de WhatsApp en 127.0.0.1:3002.\n\nRevisa el log:\n${BRIDGE_LOG}`
    );

    return false;
  }

  return true;
}

function createWindow() {
  mainWindow = new BrowserWindow({
    width: 1500,
    height: 900,
    minWidth: 1100,
    minHeight: 700,
    title: APP_NAME,
    backgroundColor: '#111b21',
    autoHideMenuBar: true,
    show: false,
    webPreferences: {
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      preload: path.join(__dirname, 'preload.cjs'),
    },
  });

  const indexPath = getDistIndexPath();
  const apiUrl = USE_REMOTE_BACKEND
    ? REMOTE_BACKEND_URL
    : 'http://127.0.0.1:8000';

  const session = mainWindow.webContents.session;
  session.setPermissionRequestHandler((_contents, _permission, callback) => callback(false));
  session.setPermissionCheckHandler(() => false);
  session.webRequest.onHeadersReceived((details, callback) => {
    const headers = { ...details.responseHeaders };
    if (trustedRenderer(details.url, indexPath)) {
      headers['Content-Security-Policy'] = [
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        + `connect-src 'self' ${new URL(apiUrl).origin} http://127.0.0.1:3002; `
        + "img-src 'self' data: blob: https: http://127.0.0.1:3002; "
        + "media-src 'self' data: blob: https: http://127.0.0.1:3002; "
        + "object-src 'none'; frame-src 'none'; base-uri 'none'; form-action 'none'",
      ];
    }
    callback({ responseHeaders: headers });
  });
  session.webRequest.onBeforeSendHeaders((details, callback) => {
    let headers = { ...details.requestHeaders };
    if (mainWindow && details.webContentsId === mainWindow.webContents.id
        && trustedRenderer(details.frame?.url || mainWindow.webContents.getURL(), indexPath)
        && !details.frame?.parent) {
      headers = credentialHeaders(headers, details.url, apiUrl, OPERATOR_TOKEN, BRIDGE_TOKEN);
    }
    callback({ requestHeaders: headers });
  });

  mainWindow.loadFile(indexPath, {
    query: {
      apiUrl,
      backendMode: USE_REMOTE_BACKEND ? 'remote' : 'local',
      whatsappProvider: WHATSAPP_PROVIDER,
    },
  });

  mainWindow.once('ready-to-show', () => {
    mainWindow.show();
  });

  mainWindow.webContents.setWindowOpenHandler(() => ({ action: 'deny' }));
  mainWindow.webContents.on('will-navigate', (event) => event.preventDefault());
  mainWindow.webContents.on('will-redirect', (event) => event.preventDefault());
  mainWindow.webContents.on('will-attach-webview', (event) => event.preventDefault());

  mainWindow.on('closed', () => {
    mainWindow = null;
  });
}

function stopServices() {
  try {
    if (backendProcess && !backendProcess.killed) {
      appendLog(BACKEND_LOG, 'Stopping backend...');
      backendProcess.kill();
    }
  } catch (_err) {
    // ignore
  }
}

app.whenReady().then(async () => {
  const preferences = preferenceStore(app.getPath('userData'));
  const authorizedFrame = (event) => Boolean(mainWindow && event.sender === mainWindow.webContents
    && event.senderFrame === mainWindow.webContents.mainFrame
    && trustedRenderer(event.senderFrame.url, getDistIndexPath()));
  ipcMain.handle('hma:preferences', (event, patch) => {
    if (!authorizedFrame(event)) return null;
    try { return patch === undefined ? { ...preferences.read(),
      initialized: fs.existsSync(path.join(app.getPath('userData'), 'operator-preferences.json')) } : preferences.save(patch); }
    catch { return null; }
  });
  ipcMain.handle('hma:copy-response', (event, text) => {
    if (!authorizedFrame(event) || typeof text !== 'string' || !text || text.length > 16384) return false;
    clipboard.writeText(text);
    return true;
  });
  const notified = new Set();
  let notificationWindow = 0;
  let notificationCount = 0;
  ipcMain.handle('hma:incoming-notification', (event, payload) => {
    if (!authorizedFrame(event) || !Notification.isSupported()) return false;
    const content = notificationContent(preferences.read(), payload);
    if (!content || notified.has(payload.messageId)) return false;
    if (Date.now() - notificationWindow > 60000) { notificationWindow = Date.now(); notificationCount = 0; }
    if (notificationCount >= 5) return false;
    notificationCount++;
    notified.add(payload.messageId);
    if (notified.size > 1000) notified.delete(notified.values().next().value);
    const notification = new Notification(content);
    notification.on('click', focusExistingWindow);
    notification.show();
    return true;
  });
  ipcMain.handle('hma:open-document', async (event, messageId) => {
    if (!mainWindow || event.sender !== mainWindow.webContents
        || event.senderFrame !== mainWindow.webContents.mainFrame
        || !trustedRenderer(event.senderFrame.url, getDistIndexPath())) return { ok: false };
    try {
      return await openDocument({
        messageId,
        apiUrl: USE_REMOTE_BACKEND ? REMOTE_BACKEND_URL : 'http://127.0.0.1:8000',
        cacheDir: path.join(app.getPath('userData'), 'document-cache'),
        token: OPERATOR_TOKEN,
        onProgress: (state) => { if (mainWindow) mainWindow.webContents.send('hma:document-state', { messageId, state }); },
        openPath: (file) => shell.openPath(file),
      });
    } catch (error) {
      const known = ['document_media_expired_or_unavailable', 'document_meta_not_configured',
        'document_meta_download_failed', 'document_active_content', 'document_invalid_size_or_type'];
      return { ok: false, error: known.includes(error.message) ? error.message : 'document_unavailable_or_not_permitted' };
    }
  });
  await cleanupDocuments(path.join(app.getPath('userData'), 'document-cache'));
  appendLog(ELECTRON_LOG, `${APP_NAME} starting. packaged=${app.isPackaged}`);
  appendLog(ELECTRON_LOG, `resourcesPath=${process.resourcesPath}`);
  appendLog(ELECTRON_LOG, `appRoot=${getAppRoot()}`);
  appendLog(ELECTRON_LOG, `dataDir=${DATA_DIR}`);

  const servicesStarted = await startServices();

  if (!servicesStarted) {
    app.quit();
    return;
  }

  createWindow();

  app.on('activate', () => {
    if (BrowserWindow.getAllWindows().length === 0) {
      createWindow();
    }
  });
});

app.on('before-quit', () => {
  stopServices();
});

app.on('window-all-closed', () => {
  if (process.platform !== 'darwin') {
    app.quit();
  }
});

process.on('uncaughtException', (err) => {
  appendLog(ELECTRON_LOG, `uncaughtException: ${err.message}`);
});

process.on('unhandledRejection', (reason) => {
  const message = reason && reason.message ? reason.message : String(reason);
  appendLog(ELECTRON_LOG, `unhandledRejection: ${message}`);
});
