const express = require('express');
const axios = require('axios');
const qrcode = require('qrcode-terminal');
const qrcodeImage = require('qrcode');
const fs = require('fs');
const path = require('path');
const { Client, LocalAuth } = require('whatsapp-web.js');
const { bridgeSecurity } = require('./bridge-security.cjs');

const PYTHON_WEBHOOK_URL = process.env.PYTHON_WEBHOOK_URL || 'http://127.0.0.1:8000/webhook';
const PORT = Number(process.env.WWEBJS_PORT || 3001);

function resolveDataDir() {
  const envDir = String(process.env.VALENTINA_DATA_DIR || '').trim();
  if (envDir) return path.resolve(envDir);

  const localAppData = String(process.env.LOCALAPPDATA || '').trim();
  if (localAppData) return path.resolve(localAppData, 'ValentinaReview');

  return path.resolve(__dirname, 'data');
}

const DATA_DIR = resolveDataDir();
const PUBLIC_DIR = path.join(DATA_DIR, 'bridge_public');
const QR_PNG_PATH = path.join(PUBLIC_DIR, 'whatsapp-qr.png');
const AUTH_BASE_DIR = path.join(DATA_DIR, '.wwebjs_auth');
const CLIENT_ID = 'hma-bot';

let latestQrDataUrl = '';
let client = null;
let reinitTimer = null;

const app = express();
app.disable('x-powered-by');
app.use(bridgeSecurity(process.env.VALENTINA_BRIDGE_TOKEN || ''));
app.use(express.json({ limit: '1mb' }));
app.use('/public', express.static(PUBLIC_DIR));

const AUTH_DIR = path.join(AUTH_BASE_DIR, `session-${CLIENT_ID}`);

const bridgeState = {
  ready: false,
  qrAvailable: false,
};

const seenInbound = new Set();
const sentMessageCache = new Map();

function log(message) {
  console.log(`[bridge] ${message}`);
}

function serializedWid(value) {
  if (!value) return '';
  if (typeof value === 'string') return value;
  if (value._serialized) return String(value._serialized);
  if (value.user && value.server) return `${value.user}@${value.server}`;
  return '';
}

function getSerializedMessageId(message) {
  const id = message?.id;
  if (!id) return '';
  if (id._serialized) return String(id._serialized);

  const rawId = String(id.id || '');
  const remote =
    serializedWid(id.remote) ||
    String(message?.fromMe ? (message?.to || '') : (message?.from || message?.to || ''));
  const fromMe = typeof id.fromMe === 'boolean' ? id.fromMe : Boolean(message?.fromMe);

  if (rawId && remote) return `${fromMe ? 'true' : 'false'}_${remote}_${rawId}`;
  return rawId;
}

function rememberSentMessage(message) {
  if (!message) return '';

  const fullId = getSerializedMessageId(message);
  const rawId = String(message?.id?.id || '');
  const aliases = [...new Set([fullId, rawId].filter(Boolean))];

  for (const id of aliases) sentMessageCache.set(id, message);

  while (sentMessageCache.size > 1000) {
    const oldest = sentMessageCache.keys().next().value;
    if (!oldest) break;
    sentMessageCache.delete(oldest);
  }
  return fullId || rawId;
}

async function waitForRecentSentMessageId(chatId, { hasMedia = null, body = '', timeoutMs = 10000 } = {}) {
  const deadline = Date.now() + timeoutMs;
  const wantedChat = String(chatId || '');
  const wantedBody = String(body || '').trim();

  while (Date.now() < deadline) {
    const entries = Array.from(sentMessageCache.entries()).reverse();
    for (const [cachedId, message] of entries) {
      if (!message?.fromMe) continue;

      const messageChat = String(message?.to || message?.from || '');
      if (wantedChat && messageChat && wantedChat !== messageChat) continue;
      if (hasMedia !== null && Boolean(message?.hasMedia) !== Boolean(hasMedia)) continue;

      const actualBody = String(message?.body || message?.caption || '').trim();
      if (wantedBody && actualBody && wantedBody !== actualBody) continue;

      const fullId = getSerializedMessageId(message) || cachedId;
      if (fullId) return fullId;
    }
    await wait(200);
  }
  return '';
}

function extensionFromMime(mimeType, fallbackName = '') {
  const fromName = path.extname(String(fallbackName || '')).replace('.', '').toLowerCase();
  if (fromName) return fromName;
  const mime = String(mimeType || '').toLowerCase();
  const known = {
    'image/jpeg': 'jpg',
    'image/png': 'png',
    'image/webp': 'webp',
    'image/gif': 'gif',
    'application/pdf': 'pdf',
    'application/msword': 'doc',
    'application/vnd.openxmlformats-officedocument.wordprocessingml.document': 'docx',
    'application/vnd.ms-excel': 'xls',
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': 'xlsx',
    'audio/ogg': 'ogg',
    'audio/mpeg': 'mp3',
    'video/mp4': 'mp4',
  };
  return known[mime] || (mime.includes('/') ? mime.split('/').pop().replace(/[^a-z0-9]/g, '') : '') || 'bin';
}

function mediaLabel(messageType, fileName = '') {
  const type = String(messageType || '').toLowerCase();
  if (type === 'image') return 'Imagen recibida';
  if (type === 'sticker') return 'Sticker recibido';
  if (type === 'video') return 'Video recibido';
  if (type === 'audio' || type === 'ptt') return 'Audio recibido';
  if (type === 'document') return fileName ? `Archivo recibido: ${fileName}` : 'Archivo recibido';
  return fileName ? `Archivo recibido: ${fileName}` : 'Contenido multimedia recibido';
}

async function persistMessageMedia(message, messageId) {
  const result = {
    hasMedia: Boolean(message?.hasMedia),
    fileName: String(message?._data?.filename || ''),
    mimeType: String(message?._data?.mimetype || ''),
    mediaUrl: '',
  };
  if (!result.hasMedia || typeof message.downloadMedia !== 'function') return result;

  try {
    const media = await message.downloadMedia();
    if (!media?.data) return result;
    result.fileName = String(media.filename || result.fileName || 'archivo');
    result.mimeType = String(media.mimetype || result.mimeType || 'application/octet-stream');
    const buffer = Buffer.from(media.data, 'base64');
    const maxBytes = Number(process.env.VALENTINA_INBOUND_MEDIA_MAX_BYTES || 25 * 1024 * 1024);
    if (!buffer.length || buffer.length > maxBytes) return result;

    const mediaDir = path.join(PUBLIC_DIR, 'media');
    fs.mkdirSync(mediaDir, { recursive: true });
    const safeId = String(messageId || Date.now()).replace(/[^a-zA-Z0-9_.-]+/g, '_').slice(-160);
    const ext = extensionFromMime(result.mimeType, result.fileName);
    const storedName = `${safeId}.${ext}`;
    fs.writeFileSync(path.join(mediaDir, storedName), buffer);
    result.mediaUrl = `/public/media/${storedName}`;
  } catch (error) {
    console.warn(`Could not persist media ${messageId}: ${error?.message || String(error)}`);
  }
  return result;
}

function resolveBrowserExecutablePath() {
  const envPath = String(process.env.PUPPETEER_EXECUTABLE_PATH || process.env.CHROME_PATH || '').trim();
  if (envPath && fs.existsSync(envPath)) return envPath;

  if (process.platform === 'win32') {
    const candidates = [
      process.env.LOCALAPPDATA && path.join(process.env.LOCALAPPDATA, 'Google', 'Chrome', 'Application', 'chrome.exe'),
      process.env.PROGRAMFILES && path.join(process.env.PROGRAMFILES, 'Google', 'Chrome', 'Application', 'chrome.exe'),
      process.env['PROGRAMFILES(X86)'] && path.join(process.env['PROGRAMFILES(X86)'], 'Google', 'Chrome', 'Application', 'chrome.exe'),
      process.env.LOCALAPPDATA && path.join(process.env.LOCALAPPDATA, 'Microsoft', 'Edge', 'Application', 'msedge.exe'),
      process.env.PROGRAMFILES && path.join(process.env.PROGRAMFILES, 'Microsoft', 'Edge', 'Application', 'msedge.exe'),
      process.env['PROGRAMFILES(X86)'] && path.join(process.env['PROGRAMFILES(X86)'], 'Microsoft', 'Edge', 'Application', 'msedge.exe'),
    ].filter(Boolean);

    for (const candidate of candidates) {
      if (fs.existsSync(candidate)) return candidate;
    }
  }

  if (process.platform === 'darwin') {
    const candidates = [
      '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
      '/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge',
    ];
    for (const candidate of candidates) {
      if (fs.existsSync(candidate)) return candidate;
    }
  }

  if (process.platform === 'linux') {
    const candidates = [
      '/usr/bin/google-chrome',
      '/usr/bin/google-chrome-stable',
      '/usr/bin/chromium',
      '/usr/bin/chromium-browser',
      '/usr/bin/microsoft-edge',
    ];
    for (const candidate of candidates) {
      if (fs.existsSync(candidate)) return candidate;
    }
  }

  return '';
}

function buildClient() {
  const executablePath = resolveBrowserExecutablePath();

  return new Client({
    authStrategy: new LocalAuth({ clientId: CLIENT_ID, dataPath: AUTH_BASE_DIR }),
    puppeteer: {
      headless: true,
      executablePath: executablePath || undefined,
      timeout: 60000,
      protocolTimeout: 60000,
      dumpio: false,
      args: [
        '--disable-dev-shm-usage',
        '--disable-gpu',
        '--disable-extensions',
        '--disable-background-networking',
      ],
    },
  });
}

function scheduleReinit(delayMs = 2500) {
  if (reinitTimer) return;

  reinitTimer = setTimeout(() => {
    reinitTimer = null;
    try {
      client = buildClient();
      registerClientEvents(client);
      safeInitialize(client);
    } catch (err) {
      console.error(`Bridge reinit failed: ${err.message}`);
      scheduleReinit(4000);
    }
  }, delayMs);
}

function safeInitialize(instance) {
  Promise.resolve(instance.initialize()).catch((err) => {
    console.error(`client.initialize failed: ${err.message}`);
    bridgeState.ready = false;
    bridgeState.qrAvailable = false;
    scheduleReinit(3500);
  });
}

function normalizeContactJid(message, contact) {
  const serialized = contact?.id?._serialized;
  if (serialized) return serialized;

  if (contact?.id?.user && contact?.id?.server) {
    return `${contact.id.user}@${contact.id.server}`;
  }

  return message?.from || '';
}

function getRealChatId(message, chat) {
  if (chat?.id?._serialized) return chat.id._serialized;
  if (message?.fromMe && message?.to) return message.to;
  if (message?.from) return message.from;
  if (message?.to) return message.to;
  return '';
}

function getSenderId(message, contact) {
  if (message?.author) return message.author;
  if (contact?.id?._serialized) return contact.id._serialized;
  return message?.from || '';
}


function normalizeTimestamp(value) {
  const numeric = Number(value || 0);
  if (Number.isFinite(numeric) && numeric > 0) {
    return new Date(numeric * 1000).toISOString();
  }
  return new Date().toISOString();
}

function serializeChat(chat) {
  const chatId = chat?.id?._serialized || '';
  const lastMessage = chat?.lastMessage || null;
  const rawTs = Number(lastMessage?.timestamp || chat?.timestamp || 0);
  let name = '';

  try {
    name =
      chat?.name ||
      chat?.formattedTitle ||
      chat?.contact?.pushname ||
      chat?.contact?.name ||
      String(chatId || '').split('@')[0] ||
      'Chat';
  } catch (_err) {
    name = String(chatId || '').split('@')[0] || 'Chat';
  }

  return {
    chat_id: chatId,
    chat_name: name,
    is_group: Boolean(chat?.isGroup || String(chatId).endsWith('@g.us')),
    unread: Number(chat?.unreadCount || 0),
    last_message: String(lastMessage?.body || lastMessage?.caption || ''),
    last_time: rawTs ? normalizeTimestamp(rawTs) : '',
    last_ts: rawTs ? rawTs * 1000 : 0,
    source: 'whatsapp_web',
  };
}

async function wait(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

async function getChatsWithRetry(maxAttempts = 4) {
  let lastError = null;

  for (let attempt = 1; attempt <= maxAttempts; attempt += 1) {
    try {
      if (client?.pupPage) {
        await client.pupPage.waitForFunction(
          () => Boolean(window.Store && window.Store.Chat),
          { timeout: 12000 }
        ).catch(() => {});
      }

      const chats = await client.getChats();
      if (Array.isArray(chats)) return chats;
      return [];
    } catch (error) {
      lastError = error;
      console.warn(`getChats attempt ${attempt}/${maxAttempts} failed: ${error?.message || String(error)}`);
      await wait(1800 * attempt);
    }
  }

  throw lastError || new Error('get_chats_failed');
}

function serializeError(error) {
  return {
    message: error?.message || String(error),
    name: error?.name || '',
    stack: error?.stack || '',
  };
}

function serializeMessage(message, chat) {
  const chatId = chat?.id?._serialized || message?.from || message?.to || '';
  const isGroup = Boolean(chat?.isGroup || String(chatId).endsWith('@g.us'));
  const fromMe = Boolean(message?.fromMe);
  const rawBody = String(message?.body || message?.caption || '');
  const senderId = message?.author || message?.from || '';
  const senderName =
    message?._data?.notifyName ||
    String(senderId || '').split('@')[0] ||
    '';

  const finalBody = !fromMe && isGroup && senderName ? `${senderName}: ${rawBody}` : rawBody;

  return {
    id: message?.id?._serialized || message?.id?.id || `${chatId}-${message?.timestamp || Date.now()}`,
    whatsapp_message_id: message?.id?._serialized || message?.id?.id || null,
    chat_id: chatId,
    chat_name: chat?.name || chat?.formattedTitle || chatId,
    sender_name: fromMe ? 'Yo' : senderName,
    message: finalBody,
    timestamp: normalizeTimestamp(message?.timestamp),
    direction: fromMe ? 'outbound' : 'inbound',
    status: 'sent',
    source: 'whatsapp_history',
    has_media: Boolean(message?.hasMedia),
  };
}

async function resolveTargetChatId(raw) {
  let candidateTo = String(raw || '').trim().replace(/\s+/g, '');
  let resolvedChatId = candidateTo;

  const alreadyHasRealJid =
    candidateTo.endsWith('@c.us') ||
    candidateTo.endsWith('@lid') ||
    candidateTo.endsWith('@g.us');

  if (!alreadyHasRealJid) {
    const digitsOnly = candidateTo.replace(/[^\d]/g, '');

    if (!digitsOnly) {
      throw new Error('invalid_chat_id');
    }

    candidateTo = `${digitsOnly}@c.us`;
    resolvedChatId = candidateTo;

    try {
      const numberId = await client.getNumberId(digitsOnly);
      if (typeof numberId === 'string' && numberId) {
        resolvedChatId = numberId;
      } else if (numberId && numberId._serialized) {
        resolvedChatId = numberId._serialized;
      } else if (numberId && numberId.user && numberId.server) {
        resolvedChatId = `${numberId.user}@${numberId.server}`;
      }
    } catch (err) {
      console.warn(`getNumberId failed for ${digitsOnly}: ${err.message}`);
    }
  }

  return { candidateTo, resolvedChatId };
}

function registerClientEvents(instance) {
  instance.on('qr', (qr) => {
    log('Scan this QR code to connect WhatsApp:');
    qrcode.generate(qr, { small: true });

    bridgeState.ready = false;
    bridgeState.qrAvailable = true;

    fs.mkdirSync(PUBLIC_DIR, { recursive: true });

    qrcodeImage
      .toFile(QR_PNG_PATH, qr, {
        type: 'png',
        width: 512,
        margin: 2,
        color: { dark: '#111111', light: '#ffffff' },
      })
      .catch((error) => {
        console.error('Failed to write QR PNG:', error.message);
      });

    qrcodeImage
      .toDataURL(qr, {
        type: 'image/png',
        width: 512,
        margin: 2,
        color: { dark: '#111111', light: '#ffffff' },
      })
      .then((dataUrl) => {
        latestQrDataUrl = dataUrl;
      })
      .catch((error) => {
        console.error('Failed to build QR data URL:', error.message);
      });
  });

  instance.on('ready', () => {
    log('whatsapp-web.js client is ready');
    bridgeState.ready = true;
    bridgeState.qrAvailable = false;
    latestQrDataUrl = '';

    try {
      if (fs.existsSync(QR_PNG_PATH)) fs.unlinkSync(QR_PNG_PATH);
    } catch (_error) {
      // ignore
    }
  });

  instance.on('auth_failure', (message) => {
    console.error('Authentication failure:', message);
    bridgeState.ready = false;
    bridgeState.qrAvailable = false;
    latestQrDataUrl = '';

    Promise.resolve(instance.destroy())
      .catch(() => {})
      .finally(() => {
        scheduleReinit(1500);
      });
  });

  instance.on('disconnected', (reason) => {
    console.error('Client disconnected:', reason);
    bridgeState.ready = false;
    bridgeState.qrAvailable = false;
    scheduleReinit(3000);
  });

  instance.on('message', forwardIncomingMessage);
  instance.on('message_create', forwardIncomingMessage);
}

async function forwardIncomingMessage(message) {
  try {
    if (!message || !message.from) return;

    let contact = null;
    let chat = null;

    try {
      contact = await message.getContact();
    } catch (_err) {}

    try {
      chat = await message.getChat();
    } catch (_err) {}

    const isGroup = Boolean(chat?.isGroup || String(message.from || '').endsWith('@g.us'));
    const realChatId = getRealChatId(message, chat);
    if (String(realChatId || '').toLowerCase() === 'status@broadcast' || String(message.from || '').toLowerCase() === 'status@broadcast') {
      log('Ignored WhatsApp status message');
      return;
    }
    const senderId = getSenderId(message, contact);

    const senderName =
      contact?.pushname ||
      contact?.name ||
      message.notifyName ||
      message?._data?.notifyName ||
      String(senderId || '').split('@')[0] ||
      '';

    const chatName =
      chat?.name ||
      (isGroup ? realChatId : senderName) ||
      realChatId;

    const contactJid = normalizeContactJid(message, contact);
    const waId = isGroup ? realChatId : contactJid;

    const messageId =
      getSerializedMessageId(message) ||
      `${realChatId}-${senderId}-${message.timestamp}`;

    if (message.fromMe) rememberSentMessage(message);

    const mediaInfo = await persistMessageMedia(message, messageId);
    const rawBody = String(message.body || message.caption || '').trim();
    const body = rawBody || (mediaInfo.hasMedia ? mediaLabel(message.type, mediaInfo.fileName) : 'Mensaje sin texto');
    const finalBody = !message.fromMe && isGroup && senderName ? `${senderName}: ${body}` : body;

    if (seenInbound.has(messageId)) return;
    seenInbound.add(messageId);

    if (seenInbound.size > 5000) {
      seenInbound.clear();
    }

    const payload = {
      object: 'whatsapp_business_account',
      entry: [
        {
          id: 'local-whatsapp-web-js',
          changes: [
            {
              field: 'messages',
              value: {
                contacts: [
                  {
                    wa_id: realChatId,
                    profile: {
                      name: chatName || '',
                    },
                  },
                ],
                messages: [
  {
    from: realChatId,
    id: messageId,
    timestamp: String(message.timestamp || Math.floor(Date.now() / 1000)),
    type: 'text',
    text: { body: finalBody },
    metadata: {
      is_group: isGroup,
      chat_id: realChatId,
      sender_id: senderId,
      sender_name: message.fromMe ? 'Yo' : senderName,
      chat_name: chatName,
      direction: message.fromMe ? 'outbound' : 'inbound',
      from_me: Boolean(message.fromMe),
      has_media: mediaInfo.hasMedia,
      file_name: mediaInfo.fileName,
      mime_type: mediaInfo.mimeType,
      media_url: mediaInfo.mediaUrl,
      message_type: String(message.type || (mediaInfo.hasMedia ? 'media' : 'text')),
                    },
                  },
                ],
              },
            },
          ],
        },
      ],
    };

    await axios.post(PYTHON_WEBHOOK_URL, payload, {
      headers: { 'Content-Type': 'application/json', ...(process.env.VALENTINA_OPERATOR_TOKEN
        ? { Authorization: `Bearer ${process.env.VALENTINA_OPERATOR_TOKEN}` } : {}) },
      maxRedirects: 0,
      timeout: 15000,
    });

    log(
      `${message.fromMe ? 'Outbound' : 'Inbound'} forwarded: group=${isGroup} chat_id=${realChatId} id=${messageId} message_length=${body.length}`
    );
  } catch (error) {
    console.error('Failed to forward WhatsApp message to Python webhook:', error.message);
  }
}

app.get('/chats', async (req, res) => {
  try {
    if (!bridgeState.ready) {
      return res.status(503).json({ ok: false, error: 'whatsapp_not_ready', chats: [] });
    }

    const limit = Math.max(20, Math.min(Number(req.query?.limit || 500), 500));
    const chats = await getChatsWithRetry(4);
    const serialized = chats
      .map((chat) => {
        try {
          return serializeChat(chat);
        } catch (err) {
          console.warn(`serializeChat failed: ${err?.message || String(err)}`);
          return null;
        }
      })
      .filter((chat) => chat && chat.chat_id)
      .sort((a, b) => Number(b.last_ts || 0) - Number(a.last_ts || 0))
      .slice(0, limit);

    return res.json({ ok: true, count: serialized.length, limit, chats: serialized });
  } catch (error) {
    const detail = serializeError(error);
    console.error('Failed to fetch WhatsApp chats:', detail.message, detail.stack);
    return res.status(500).json({ ok: false, error: detail.message, detail, chats: [] });
  }
});

app.get('/chats/:chatId/messages', async (req, res) => {
  try {
    if (!bridgeState.ready) {
      return res.status(503).json({ ok: false, error: 'whatsapp_not_ready', messages: [] });
    }

    const chatId = decodeURIComponent(String(req.params.chatId || '').trim());
    const limit = Math.max(20, Math.min(Number(req.query?.limit || 300), 500));

    if (!chatId) {
      return res.status(400).json({ ok: false, error: 'missing_chat_id', messages: [] });
    }

    if (client?.pupPage) {
      await client.pupPage.waitForFunction(
        () => Boolean(window.Store && window.Store.Chat),
        { timeout: 12000 }
      ).catch(() => {});
    }

    const chat = await client.getChatById(chatId);
    const messages = await chat.fetchMessages({ limit });
    const serialized = messages
      .map((message) => {
        try {
          return serializeMessage(message, chat);
        } catch (err) {
          console.warn(`serializeMessage failed: ${err?.message || String(err)}`);
          return null;
        }
      })
      .filter((message) => message && (String(message.message || '').trim() || message.has_media))
      .sort((a, b) => Date.parse(a.timestamp) - Date.parse(b.timestamp));

    return res.json({ ok: true, chat: serializeChat(chat), count: serialized.length, limit, messages: serialized });
  } catch (error) {
    const detail = serializeError(error);
    console.error('Failed to fetch WhatsApp chat messages:', detail.message, detail.stack);
    return res.status(500).json({ ok: false, error: detail.message, detail, messages: [] });
  }
});

app.post('/send', async (req, res) => {
  try {
    if (!bridgeState.ready) {
      return res.status(503).json({ error: 'whatsapp_not_ready' });
    }

    const to = String(req.body?.to || '').trim();
    const text = String(req.body?.text || '').trim();

    if (!to || !text) {
      return res.status(400).json({ error: 'Missing to or text' });
    }

    let candidateTo = '';
    let resolvedChatId = '';

    try {
      const resolved = await resolveTargetChatId(to);
      candidateTo = resolved.candidateTo;
      resolvedChatId = resolved.resolvedChatId;
    } catch (_err) {
      return res.status(400).json({ error: 'invalid_chat_id', to });
    }

    let sent;

    try {
      sent = await client.sendMessage(resolvedChatId, text, { waitUntilMsgSent: true });
    } catch (sendErr) {
      console.warn(`Primary send failed for ${resolvedChatId}, fallback ${candidateTo}: ${sendErr.message}`);
      sent = await client.sendMessage(candidateTo, text, { waitUntilMsgSent: true });
      resolvedChatId = candidateTo;
    }

    let sentId = rememberSentMessage(sent);
    if (!sentId) {
      sentId = await waitForRecentSentMessageId(resolvedChatId, {
        hasMedia: false,
        body: text,
        timeoutMs: 10000,
      });
    }

    return res.json({
      ok: true,
      status: 'sent',
      to: resolvedChatId,
      id: sentId || null,
    });
  } catch (error) {
    console.error('Failed to send WhatsApp message:', error.message);
    return res.status(500).json({ error: error.message });
  }
});


app.post('/send-file', async (req, res) => {
  try {
    if (!bridgeState.ready) {
      return res.status(503).json({ error: 'whatsapp_not_ready' });
    }

    const to = String(req.body?.to || '').trim();
    const filePath = String(req.body?.filePath || '').trim();
    const caption = String(req.body?.caption || '').trim();

    if (!to || !filePath) {
      return res.status(400).json({ error: 'Missing to or filePath' });
    }

    if (!fs.existsSync(filePath)) {
      return res.status(400).json({ error: 'file_not_found', filePath });
    }
    const permittedRoot = path.resolve(DATA_DIR, 'outgoing_files');
    if (path.dirname(path.resolve(filePath)) !== permittedRoot || !fs.existsSync(permittedRoot)
        || fs.realpathSync(permittedRoot) !== permittedRoot || fs.lstatSync(filePath).isSymbolicLink()
        || fs.realpathSync(filePath) !== path.resolve(filePath) || fs.statSync(filePath).size > 25 * 1024 * 1024) {
      return res.status(400).json({ error: 'file_not_permitted' });
    }

    const { candidateTo, resolvedChatId: firstResolved } = await resolveTargetChatId(to);
    let resolvedChatId = firstResolved;

    const { MessageMedia } = require('whatsapp-web.js');
    const media = MessageMedia.fromFilePath(filePath);

    let sent;
    try {
      sent = await client.sendMessage(resolvedChatId, media, { ...(caption ? { caption } : {}), waitUntilMsgSent: true });
    } catch (sendErr) {
      console.warn(`Primary file send failed for ${resolvedChatId}, fallback ${candidateTo}: ${sendErr.message}`);
      sent = await client.sendMessage(candidateTo, media, { ...(caption ? { caption } : {}), waitUntilMsgSent: true });
      resolvedChatId = candidateTo;
    }

    let sentId = rememberSentMessage(sent);
    if (!sentId) {
      sentId = await waitForRecentSentMessageId(resolvedChatId, {
        hasMedia: true,
        body: caption,
        timeoutMs: 12000,
      });
    }

    return res.json({
      ok: true,
      status: 'sent',
      to: resolvedChatId,
      filePath,
      caption,
      id: sentId || null,
    });
  } catch (error) {
    console.error('Failed to send WhatsApp file:', error.message);
    return res.status(500).json({ error: error.message });
  }
});

app.post('/delete-message', async (req, res) => {
  try {
    if (!bridgeState.ready) {
      return res.status(503).json({ error: 'whatsapp_not_ready' });
    }

    const chatId = String(req.body?.chat_id || req.body?.chatId || '').trim();
    const messageId = String(req.body?.message_id || req.body?.messageId || '').trim();

    if (!messageId) {
      return res.status(400).json({ error: 'Missing message_id' });
    }

    let target = sentMessageCache.get(messageId) || null;

    if (!target && typeof client.getMessageById === 'function') {
      try {
        target = await client.getMessageById(messageId);
      } catch (lookupError) {
        console.warn(`getMessageById failed for ${messageId}: ${lookupError?.message || String(lookupError)}`);
      }
    }

    if (!target) {
      return res.status(404).json({ ok: false, error: 'message_not_found_or_session_restarted' });
    }

    if (!target.fromMe) {
      return res.status(403).json({ ok: false, error: 'cannot_delete_message_not_sent_by_this_account' });
    }

    await target.delete(true, true);
    sentMessageCache.delete(messageId);

    return res.json({ ok: true, deleted: true, chat_id: chatId, message_id: messageId });
  } catch (error) {
    console.error('Failed to delete WhatsApp message:', error.message);
    return res.status(500).json({ ok: false, error: error.message });
  }
});

app.post('/logout', async (_req, res) => {
  try {
    bridgeState.ready = false;
    bridgeState.qrAvailable = false;
    seenInbound.clear();

    try {
      await client.logout();
    } catch (_err) {}

    try {
      await client.destroy();
    } catch (_err) {}

    try {
      fs.rmSync(AUTH_DIR, { recursive: true, force: true });
    } catch (_err) {}

    try {
      if (fs.existsSync(QR_PNG_PATH)) fs.unlinkSync(QR_PNG_PATH);
    } catch (_err) {}

    client = buildClient();
    registerClientEvents(client);
    safeInitialize(client);

    return res.json({ ok: true, message: 'logged_out_reinit' });
  } catch (error) {
    return res.status(500).json({ ok: false, error: error.message });
  }
});

app.get('/debug-store', async (_req, res) => {
  try {
    if (!bridgeState.ready || !client?.pupPage) {
      return res.status(503).json({ ok: false, error: 'whatsapp_not_ready' });
    }

    const result = await client.pupPage.evaluate(() => {
      const store = window.Store || {};
      const keys = Object.keys(store).sort();

      let chatCount = null;
      let msgCount = null;
      let chatSample = [];

      try {
        if (store.Chat?.getModelsArray) {
          const chats = store.Chat.getModelsArray();
          chatCount = chats.length;
          chatSample = chats.slice(0, 5).map((chat) => ({
            id: chat?.id?._serialized || String(chat?.id || ''),
            name: chat?.name || chat?.formattedTitle || '',
            isGroup: Boolean(chat?.isGroup),
            unreadCount: Number(chat?.unreadCount || 0),
            lastMessage: chat?.lastMessage?.body || '',
            timestamp: chat?.lastMessage?.timestamp || chat?.timestamp || null,
          }));
        } else if (store.Chat?.models) {
          const chats = Array.from(store.Chat.models);
          chatCount = chats.length;
          chatSample = chats.slice(0, 5).map((chat) => ({
            id: chat?.id?._serialized || String(chat?.id || ''),
            name: chat?.name || chat?.formattedTitle || '',
            isGroup: Boolean(chat?.isGroup),
            unreadCount: Number(chat?.unreadCount || 0),
            lastMessage: chat?.lastMessage?.body || '',
            timestamp: chat?.lastMessage?.timestamp || chat?.timestamp || null,
          }));
        }
      } catch (e) {
        chatCount = `error: ${e?.message || e}`;
      }

      try {
        if (store.Msg?.getModelsArray) {
          msgCount = store.Msg.getModelsArray().length;
        } else if (store.Msg?.models) {
          msgCount = Array.from(store.Msg.models).length;
        }
      } catch (e) {
        msgCount = `error: ${e?.message || e}`;
      }

      return {
        hasStore: Boolean(window.Store),
        keys,
        chatCount,
        msgCount,
        chatSample,
      };
    });

    return res.json({ ok: true, result });
  } catch (error) {
    return res.status(500).json({
      ok: false,
      error: error.message,
      detail: {
        name: error.name,
        stack: error.stack,
      },
    });
  }
});

app.get('/debug-wa-globals', async (_req, res) => {
  try {
    if (!bridgeState.ready || !client?.pupPage) {
      return res.status(503).json({ ok: false, error: 'whatsapp_not_ready' });
    }

    const result = await client.pupPage.evaluate(() => {
      const keys = Object.keys(window).sort();

      const interestingKeys = keys.filter((key) => {
        const lower = key.toLowerCase();
        return (
          lower.includes('store') ||
          lower.includes('wweb') ||
          lower.includes('webpack') ||
          lower.includes('chat') ||
          lower.includes('module') ||
          lower.includes('require')
        );
      });

      const probes = {};

      for (const key of interestingKeys.slice(0, 100)) {
        try {
          const value = window[key];
          probes[key] = {
            type: typeof value,
            keys: value && typeof value === 'object' ? Object.keys(value).slice(0, 25) : [],
          };
        } catch (e) {
          probes[key] = { error: String(e?.message || e) };
        }
      }

      return {
        location: window.location.href,
        title: document.title,
        readyState: document.readyState,
        hasStore: Boolean(window.Store),
        hasWWebJS: Boolean(window.WWebJS),
        hasWebpackChunk: Boolean(window.webpackChunkwhatsapp_web_client),
        hasWebpackJsonp: Boolean(window.webpackJsonp),
        interestingKeys,
        probes,
      };
    });

    return res.json({ ok: true, result });
  } catch (error) {
    return res.status(500).json({
      ok: false,
      error: error.message,
      detail: {
        name: error.name,
        stack: error.stack,
      },
    });
  }
});

app.get('/debug-wwebjs-chats', async (_req, res) => {
  try {
    if (!bridgeState.ready || !client?.pupPage) {
      return res.status(503).json({ ok: false, error: 'whatsapp_not_ready' });
    }

    const result = await client.pupPage.evaluate(async () => {
      if (!window.WWebJS || typeof window.WWebJS.getChats !== 'function') {
        return {
          ok: false,
          error: 'WWebJS.getChats_not_available',
          hasWWebJS: Boolean(window.WWebJS),
        };
      }

      try {
        const chats = await window.WWebJS.getChats();

        return {
          ok: true,
          isArray: Array.isArray(chats),
          count: Array.isArray(chats) ? chats.length : null,
          sample: Array.isArray(chats)
            ? chats.slice(0, 10).map((chat) => ({
                id:
                  chat?.id?._serialized ||
                  chat?.id ||
                  chat?._serialized ||
                  '',
                name:
                  chat?.name ||
                  chat?.formattedTitle ||
                  chat?.contact?.pushname ||
                  chat?.contact?.name ||
                  '',
                isGroup: Boolean(chat?.isGroup),
                unreadCount: Number(chat?.unreadCount || 0),
                lastMessage:
                  chat?.lastMessage?.body ||
                  chat?.lastMessage?.caption ||
                  '',
                timestamp:
                  chat?.lastMessage?.timestamp ||
                  chat?.timestamp ||
                  null,
                keys: Object.keys(chat || {}).slice(0, 30),
              }))
            : [],
        };
      } catch (e) {
        return {
          ok: false,
          error: e?.message || String(e),
          name: e?.name || '',
          stack: e?.stack || '',
        };
      }
    });

    return res.json({ ok: true, result });
  } catch (error) {
    return res.status(500).json({
      ok: false,
      error: error.message,
      detail: {
        name: error.name,
        stack: error.stack,
      },
    });
  }
});

app.get('/resolve-number/:number', async (req, res) => {
  try {
    if (!bridgeState.ready) {
      return res.status(503).json({ ok: false, error: 'whatsapp_not_ready' });
    }

    const rawNumber = String(req.params.number || '').trim();

    if (!rawNumber) {
      return res.status(400).json({ ok: false, error: 'missing_number' });
    }

    const resolved = await resolveTargetChatId(rawNumber);

    return res.json({
      ok: true,
      input: rawNumber,
      candidateTo: resolved.candidateTo,
      chat_id: resolved.resolvedChatId,
    });
  } catch (error) {
    return res.status(500).json({
      ok: false,
      error: error.message,
      detail: serializeError(error),
    });
  }
});

app.get('/resolve-number/:number', async (req, res) => {
  try {
    if (!bridgeState.ready) {
      return res.status(503).json({ ok: false, error: 'whatsapp_not_ready' });
    }

    const rawNumber = String(req.params.number || '').trim();

    if (!rawNumber) {
      return res.status(400).json({ ok: false, error: 'missing_number' });
    }

    const resolved = await resolveTargetChatId(rawNumber);

    return res.json({
      ok: true,
      input: rawNumber,
      candidateTo: resolved.candidateTo,
      chat_id: resolved.resolvedChatId,
    });
  } catch (error) {
    return res.status(500).json({
      ok: false,
      error: error.message,
      detail: serializeError(error),
    });
  }
});

app.get('/debug-contacts', async (req, res) => {
  try {
    if (!bridgeState.ready || !client?.pupPage) {
      return res.status(503).json({ ok: false, error: 'whatsapp_not_ready', contacts: [] });
    }

    const q = String(req.query?.q || '').trim().toLowerCase();
    const limit = Math.max(20, Math.min(Number(req.query?.limit || 100), 500));

    const result = await client.pupPage.evaluate(async ({ q, limit }) => {
      if (!window.WWebJS || typeof window.WWebJS.getContacts !== 'function') {
        return {
          ok: false,
          error: 'WWebJS.getContacts_not_available',
          hasWWebJS: Boolean(window.WWebJS),
          contacts: [],
        };
      }

      const contacts = await window.WWebJS.getContacts();

      const normalized = contacts
        .map((contact) => {
          const id =
            contact?.id?._serialized ||
            contact?.id ||
            contact?._serialized ||
            '';

          const name =
            contact?.name ||
            contact?.pushname ||
            contact?.shortName ||
            contact?.formattedName ||
            contact?.verifiedName ||
            '';

          const number =
            contact?.number ||
            contact?.userid ||
            String(id || '').split('@')[0] ||
            '';

          return {
            id,
            chat_id: id,
            name,
            pushname: contact?.pushname || '',
            shortName: contact?.shortName || '',
            number,
            isMe: Boolean(contact?.isMe),
            isUser: Boolean(contact?.isUser),
            isWAContact: Boolean(contact?.isWAContact),
            isMyContact: Boolean(contact?.isMyContact),
            type: contact?.type || '',
          };
        })
        .filter((contact) => {
          if (!q) return true;

          const haystack = [
            contact.id,
            contact.name,
            contact.pushname,
            contact.shortName,
            contact.number,
          ]
            .join(' ')
            .toLowerCase();

          return haystack.includes(q);
        })
        .slice(0, limit);

      return {
        ok: true,
        count: normalized.length,
        contacts: normalized,
      };
    }, { q, limit });

    return res.json(result);
  } catch (error) {
    return res.status(500).json({
      ok: false,
      error: error.message,
      detail: serializeError(error),
      contacts: [],
    });
  }
});

app.get('/debug-wwebjs-getchat/:chatId', async (req, res) => {
  try {
    if (!bridgeState.ready || !client?.pupPage) {
      return res.status(503).json({ ok: false, error: 'whatsapp_not_ready' });
    }

    const chatId = decodeURIComponent(String(req.params.chatId || '').trim());

    const result = await client.pupPage.evaluate(async ({ chatId }) => {
      const out = {
        chatId,
        hasWWebJS: Boolean(window.WWebJS),
        attempts: [],
      };

      if (!window.WWebJS) {
        out.error = 'WWebJS_not_available';
        return out;
      }

      async function attempt(name, fn) {
        try {
          const value = await fn();

          out.attempts.push({
            name,
            ok: true,
            type: typeof value,
            isArray: Array.isArray(value),
            keys: value && typeof value === 'object' ? Object.keys(value).slice(0, 40) : [],
            sample: value && typeof value === 'object'
              ? {
                  id: value?.id?._serialized || value?.id || value?._serialized || '',
                  name: value?.name || value?.formattedTitle || '',
                  isGroup: Boolean(value?.isGroup),
                  unreadCount: Number(value?.unreadCount || 0),
                  lastMessage: value?.lastMessage?.body || value?.lastMessage?.caption || '',
                  timestamp: value?.lastMessage?.timestamp || value?.timestamp || null,
                }
              : value,
          });
        } catch (e) {
          out.attempts.push({
            name,
            ok: false,
            error: e?.message || String(e),
            errorName: e?.name || '',
            stack: e?.stack || '',
          });
        }
      }

      await attempt('WWebJS.getChat(chatId)', async () => {
        return await window.WWebJS.getChat(chatId);
      });

      await attempt('WWebJS.getChat({ _serialized: chatId })', async () => {
        return await window.WWebJS.getChat({ _serialized: chatId });
      });

      await attempt('WWebJS.getChatModel(chatId)', async () => {
        return await window.WWebJS.getChatModel(chatId);
      });

      await attempt('WWebJS.getChatModel({ _serialized: chatId })', async () => {
        return await window.WWebJS.getChatModel({ _serialized: chatId });
      });

      return out;
    }, { chatId });

    return res.json({ ok: true, result });
  } catch (error) {
    return res.status(500).json({
      ok: false,
      error: error.message,
      detail: serializeError(error),
    });
  }
});

app.get('/health', (_req, res) => {
  res.json({ ok: true, ready: bridgeState.ready, qrAvailable: bridgeState.qrAvailable });
});

app.get('/status', (_req, res) => {
  const hasQrDataUrl = Boolean(latestQrDataUrl);
  const hasQrFile = fs.existsSync(QR_PNG_PATH);
  const hasQr = bridgeState.qrAvailable && (hasQrDataUrl || hasQrFile);

  res.json({
    ok: true,
    ready: bridgeState.ready,
    qrAvailable: hasQr,
    qrDataUrl: hasQrDataUrl ? latestQrDataUrl : null,
    qrUrl: hasQrFile ? '/public/whatsapp-qr.png' : null,
  });
});

app.listen(PORT, '127.0.0.1', () => {
  log(`bridge listening on http://127.0.0.1:${PORT}`);
});

process.on('uncaughtException', (err) => {
  console.error(`uncaughtException: ${err.message}`);
  bridgeState.ready = false;
  bridgeState.qrAvailable = false;
  scheduleReinit(2500);
});

process.on('unhandledRejection', (reason) => {
  const message = reason && reason.message ? reason.message : String(reason);
  console.error(`unhandledRejection: ${message}`);
  bridgeState.ready = false;
  bridgeState.qrAvailable = false;
});

client = buildClient();
registerClientEvents(client);
safeInitialize(client);
