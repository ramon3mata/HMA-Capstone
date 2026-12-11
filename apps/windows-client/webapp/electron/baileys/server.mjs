import express from 'express'
import QRCode from 'qrcode'
import pino from 'pino'
import makeWASocket, {
  Browsers,
  DisconnectReason,
  fetchLatestWaWebVersion,
  makeCacheableSignalKeyStore,
  useMultiFileAuthState,
} from 'baileys'
import { DatabaseSync } from 'node:sqlite'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import bridgeSecurityModule from '../bridge-security.cjs'

const PORT = Number(process.env.BAILEYS_PORT || 3002)
const PYTHON_WEBHOOK_URL = process.env.PYTHON_WEBHOOK_URL || 'http://127.0.0.1:8000/webhook'
const FORWARD_WEBHOOK = String(process.env.BAILEYS_FORWARD_WEBHOOK || 'false').toLowerCase() === 'true'

function resolveDataDir() {
  const configured = String(process.env.VALENTINA_DATA_DIR || '').trim()
  if (configured) return path.resolve(configured)
  const localAppData = String(process.env.LOCALAPPDATA || '').trim()
  if (localAppData) return path.resolve(localAppData, 'ValentinaReview')
  return path.resolve(os.homedir(), '.valentina-review')
}

const DATA_DIR = resolveDataDir()
const AUTH_DIR = path.join(DATA_DIR, 'baileys_auth')
const PUBLIC_DIR = path.join(DATA_DIR, 'baileys_public')
const DB_PATH = path.join(DATA_DIR, 'baileys_bridge.db')
const QR_PATH = path.join(PUBLIC_DIR, 'whatsapp-qr.png')

fs.mkdirSync(DATA_DIR, { recursive: true })
fs.mkdirSync(AUTH_DIR, { recursive: true })
fs.mkdirSync(PUBLIC_DIR, { recursive: true })

const logger = pino({ level: process.env.BAILEYS_LOG_LEVEL || 'silent' })
const db = new DatabaseSync(DB_PATH)

db.exec(`
  PRAGMA journal_mode=WAL;
  PRAGMA synchronous=NORMAL;
  PRAGMA busy_timeout=5000;

  CREATE TABLE IF NOT EXISTS contacts (
    chat_id TEXT PRIMARY KEY,
    name TEXT NOT NULL DEFAULT '',
    notify TEXT NOT NULL DEFAULT '',
    phone TEXT NOT NULL DEFAULT '',
    updated_at INTEGER NOT NULL DEFAULT 0
  );

  CREATE TABLE IF NOT EXISTS chats (
    chat_id TEXT PRIMARY KEY,
    chat_name TEXT NOT NULL DEFAULT '',
    last_message TEXT NOT NULL DEFAULT '',
    last_ts INTEGER NOT NULL DEFAULT 0,
    unread INTEGER NOT NULL DEFAULT 0,
    is_group INTEGER NOT NULL DEFAULT 0,
    source TEXT NOT NULL DEFAULT 'baileys'
  );

  CREATE TABLE IF NOT EXISTS messages (
    message_id TEXT PRIMARY KEY,
    raw_id TEXT NOT NULL DEFAULT '',
    chat_id TEXT NOT NULL,
    from_me INTEGER NOT NULL DEFAULT 0,
    participant TEXT NOT NULL DEFAULT '',
    sender_name TEXT NOT NULL DEFAULT '',
    chat_name TEXT NOT NULL DEFAULT '',
    message TEXT NOT NULL DEFAULT '',
    timestamp INTEGER NOT NULL DEFAULT 0,
    type TEXT NOT NULL DEFAULT 'unknown',
    has_media INTEGER NOT NULL DEFAULT 0,
    file_name TEXT,
    mimetype TEXT,
    status TEXT NOT NULL DEFAULT 'sent',
    key_json TEXT NOT NULL,
    message_json TEXT NOT NULL DEFAULT '{}',
    source TEXT NOT NULL DEFAULT 'live'
  );

  CREATE INDEX IF NOT EXISTS idx_messages_chat_ts
    ON messages(chat_id, timestamp);

  CREATE TABLE IF NOT EXISTS jid_aliases (
    lid_jid TEXT PRIMARY KEY,
    pn_jid TEXT NOT NULL UNIQUE,
    updated_at INTEGER NOT NULL DEFAULT 0
  );

  CREATE TABLE IF NOT EXISTS sync_state (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
  );
`)

const stmt = {
  upsertContact: db.prepare(`
    INSERT INTO contacts(chat_id,name,notify,phone,updated_at)
    VALUES(?,?,?,?,?)
    ON CONFLICT(chat_id) DO UPDATE SET
      name=CASE WHEN excluded.name<>'' THEN excluded.name ELSE contacts.name END,
      notify=CASE WHEN excluded.notify<>'' THEN excluded.notify ELSE contacts.notify END,
      phone=CASE WHEN excluded.phone<>'' THEN excluded.phone ELSE contacts.phone END,
      updated_at=excluded.updated_at
  `),
  getContact: db.prepare('SELECT * FROM contacts WHERE chat_id=?'),
  findLidByPhone: db.prepare(`
    SELECT chat_id FROM contacts
    WHERE phone=? AND chat_id LIKE '%@lid'
    ORDER BY updated_at DESC LIMIT 1
  `),
  upsertAlias: db.prepare(`
    INSERT INTO jid_aliases(lid_jid,pn_jid,updated_at) VALUES(?,?,?)
    ON CONFLICT(lid_jid) DO UPDATE SET
      pn_jid=excluded.pn_jid,updated_at=excluded.updated_at
  `),
  getAliasByLid: db.prepare('SELECT lid_jid,pn_jid FROM jid_aliases WHERE lid_jid=?'),
  getAliasByPn: db.prepare('SELECT lid_jid,pn_jid FROM jid_aliases WHERE pn_jid=?'),
  listUnresolvedDirectChats: db.prepare(`
    SELECT chat_id FROM chats
    WHERE is_group=0
      AND (chat_id LIKE '%@lid' OR chat_id LIKE '%@s.whatsapp.net')
      AND NOT EXISTS (
        SELECT 1 FROM jid_aliases a
        WHERE a.lid_jid=chats.chat_id OR a.pn_jid=chats.chat_id
      )
    ORDER BY last_ts DESC
    LIMIT ?
  `),
  getChatName: db.prepare('SELECT chat_name FROM chats WHERE chat_id=?'),
  upsertChat: db.prepare(`
    INSERT INTO chats(chat_id,chat_name,last_message,last_ts,unread,is_group,source)
    VALUES(?,?,?,?,?,?,?)
    ON CONFLICT(chat_id) DO UPDATE SET
      chat_name=CASE
        WHEN excluded.chat_name<>'' AND lower(excluded.chat_name) NOT IN ('yo','unknown')
          THEN excluded.chat_name
        ELSE chats.chat_name
      END,
      last_message=CASE WHEN excluded.last_ts>=chats.last_ts THEN excluded.last_message ELSE chats.last_message END,
      last_ts=MAX(chats.last_ts,excluded.last_ts),
      unread=CASE WHEN excluded.unread>=0 THEN excluded.unread ELSE chats.unread END,
      is_group=excluded.is_group,
      source=excluded.source
  `),
  bumpUnread: db.prepare('UPDATE chats SET unread=unread+1 WHERE chat_id=?'),
  clearUnread: db.prepare('UPDATE chats SET unread=0 WHERE chat_id=?'),
  upsertMessage: db.prepare(`
    INSERT INTO messages(
      message_id,raw_id,chat_id,from_me,participant,sender_name,chat_name,
      message,timestamp,type,has_media,file_name,mimetype,status,key_json,message_json,source
    ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
    ON CONFLICT(message_id) DO UPDATE SET
      sender_name=CASE WHEN excluded.sender_name<>'' THEN excluded.sender_name ELSE messages.sender_name END,
      chat_name=CASE
        WHEN excluded.chat_name<>'' AND lower(excluded.chat_name) NOT IN ('yo','unknown')
          THEN excluded.chat_name
        ELSE messages.chat_name
      END,
      message=CASE WHEN excluded.message<>'' THEN excluded.message ELSE messages.message END,
      timestamp=MAX(messages.timestamp,excluded.timestamp),
      type=excluded.type,
      has_media=excluded.has_media,
      file_name=COALESCE(excluded.file_name,messages.file_name),
      mimetype=COALESCE(excluded.mimetype,messages.mimetype),
      status=excluded.status,
      key_json=excluded.key_json,
      message_json=excluded.message_json,
      source=excluded.source
  `),
  getMessageBody: db.prepare(`
    SELECT message_json FROM messages WHERE chat_id=? AND raw_id=?
    ORDER BY timestamp DESC LIMIT 1
  `),
  getMessageBodyByRawId: db.prepare(`
    SELECT message_json FROM messages WHERE raw_id=?
    ORDER BY timestamp DESC LIMIT 1
  `),
  markDeleted: db.prepare(`
    UPDATE messages SET message='Este mensaje fue eliminado',type='revoked',has_media=0
    WHERE message_id=?
  `),
  markDeletedByRaw: db.prepare(`
    UPDATE messages SET message='Este mensaje fue eliminado',type='revoked',has_media=0
    WHERE raw_id=? AND chat_id=?
  `),
  mergeMessageChat: db.prepare('UPDATE messages SET chat_id=? WHERE chat_id=?'),
  renameMessages: db.prepare(`
    UPDATE messages SET chat_name=? WHERE chat_id=?
  `),
  deleteChat: db.prepare('DELETE FROM chats WHERE chat_id=?'),
  getLatestMessageForChat: db.prepare(`
    SELECT message,timestamp FROM messages
    WHERE chat_id=? AND type NOT IN ('internal','messageContextInfo','placeholderMessage')
    ORDER BY timestamp DESC LIMIT 1
  `),
  getChatMeta: db.prepare('SELECT unread,is_group,source FROM chats WHERE chat_id=?'),
  countMessageById: db.prepare('SELECT COUNT(*) AS total FROM messages WHERE message_id=?'),
  setState: db.prepare(`
    INSERT INTO sync_state(key,value) VALUES(?,?)
    ON CONFLICT(key) DO UPDATE SET value=excluded.value
  `),
  getState: db.prepare('SELECT value FROM sync_state WHERE key=?'),
  listChats: db.prepare(`
    SELECT chat_id,chat_name,last_message,
      CASE WHEN last_ts>0 THEN datetime(last_ts,'unixepoch')||'Z' ELSE '' END AS last_time,
      last_ts*1000 AS last_ts,unread,is_group,source
    FROM chats
    WHERE chat_id<>'status@broadcast' AND chat_id NOT LIKE '%@broadcast'
    ORDER BY last_ts DESC LIMIT ?
  `),
  getChat: db.prepare(`
    SELECT chat_id,chat_name,last_message,
      CASE WHEN last_ts>0 THEN datetime(last_ts,'unixepoch')||'Z' ELSE '' END AS last_time,
      last_ts*1000 AS last_ts,unread,is_group,source
    FROM chats WHERE chat_id=?
  `),
  listMessages: db.prepare(`
    SELECT message_id AS id,message_id AS whatsapp_message_id,chat_id,chat_name,sender_name,
      CASE WHEN from_me=1 THEN 'outbound' ELSE 'inbound' END AS direction,
      message,datetime(timestamp,'unixepoch')||'Z' AS timestamp,status,has_media,file_name,mimetype,type,source
    FROM (
      SELECT * FROM messages WHERE chat_id=? ORDER BY timestamp DESC LIMIT ?
    ) ORDER BY timestamp ASC
  `),
  searchContacts: db.prepare(`
    SELECT chat_id AS id,chat_id,
      CASE WHEN name<>'' THEN name WHEN notify<>'' THEN notify ELSE chat_id END AS name,
      notify AS pushname,phone,'baileys' AS source
    FROM contacts
    WHERE lower(chat_id) LIKE ? OR lower(name) LIKE ? OR lower(notify) LIKE ? OR lower(phone) LIKE ?
    ORDER BY CASE WHEN name<>'' THEN 0 ELSE 1 END,name,notify LIMIT ?
  `),
  stats: db.prepare(`
    SELECT
      (SELECT COUNT(*) FROM chats) AS chats,
      (SELECT COUNT(*) FROM contacts) AS contacts,
      (SELECT COUNT(*) FROM messages) AS messages,
      (SELECT COUNT(*) FROM messages WHERE source='history') AS history_messages,
      (SELECT COUNT(*) FROM messages WHERE source<>'history') AS live_messages
  `),
}

const state = {
  connection: 'starting',
  ready: false,
  qrAvailable: false,
  qrDataUrl: '',
  lastError: '',
  reconnects: 0,
  sync: {
    batches: 0,
    chats: 0,
    contacts: 0,
    messages: 0,
    progress: 0,
    isLatest: false,
    syncType: null,
    lastSyncAt: null,
  },
}

let sock = null
let startInProgress = false
let reconnectTimer = null
let intentionalLogout = false

function log(message, extra='') {
  console.log(`[baileys] ${message}${extra ? ` ${extra}` : ''}`)
}

function nowSeconds() { return Math.floor(Date.now()/1000) }
function toNumber(value) {
  if (typeof value==='number') return Number.isFinite(value)?value:0
  if (typeof value==='bigint') return Number(value)
  if (typeof value==='string') { const n=Number(value); return Number.isFinite(n)?n:0 }
  if (value && typeof value.toNumber==='function') { try { return value.toNumber() } catch {} }
  if (value && typeof value.low==='number') return value.low>>>0
  return 0
}
function safeJson(value,fallback='{}') { try { return JSON.stringify(value??{}) } catch { return fallback } }
function isIgnoredJid(jid) {
  const v=String(jid||'').toLowerCase()
  return !v || v==='status@broadcast' || v.endsWith('@broadcast') || v.endsWith('@newsletter')
}
function isGroupJid(jid) { return String(jid||'').endsWith('@g.us') }

function tokenForKey(key) {
  const payload={
    remoteJid:String(key?.remoteJid||''),
    remoteJidAlt:key?.remoteJidAlt?String(key.remoteJidAlt):undefined,
    fromMe:Boolean(key?.fromMe),
    id:String(key?.id||''),
    participant:key?.participant?String(key.participant):undefined,
    participantAlt:key?.participantAlt?String(key.participantAlt):undefined,
  }
  return `baileys:${Buffer.from(JSON.stringify(payload),'utf8').toString('base64url')}`
}
function keyFromToken(token) {
  const raw=String(token||'')
  if (!raw.startsWith('baileys:')) throw new Error('message_id_not_from_baileys_bridge')
  const key=JSON.parse(Buffer.from(raw.slice(8),'base64url').toString('utf8'))
  if (!key.remoteJid || !key.id) throw new Error('invalid_baileys_message_id')
  return key
}

function unwrapMessage(content) {
  let current=content||null
  for (let i=0;i<8 && current;i+=1) {
    if (current.ephemeralMessage?.message) { current=current.ephemeralMessage.message; continue }
    if (current.viewOnceMessage?.message) { current=current.viewOnceMessage.message; continue }
    if (current.viewOnceMessageV2?.message) { current=current.viewOnceMessageV2.message; continue }
    if (current.viewOnceMessageV2Extension?.message) { current=current.viewOnceMessageV2Extension.message; continue }
    if (current.documentWithCaptionMessage?.message) { current=current.documentWithCaptionMessage.message; continue }
    if (current.deviceSentMessage?.message) { current=current.deviceSentMessage.message; continue }
    if (current.editedMessage?.message) { current=current.editedMessage.message; continue }
    break
  }
  return current||{}
}

function extractMessageInfo(messageContent) {
  const c=unwrapMessage(messageContent)
  if (c.placeholderMessage || c.messageContextInfo || c.senderKeyDistributionMessage) {
    return {body:'',type:'internal',hasMedia:false,skip:true}
  }
  if (typeof c.conversation==='string') return {body:c.conversation,type:'text',hasMedia:false}
  if (c.extendedTextMessage) return {body:String(c.extendedTextMessage.text||''),type:'text',hasMedia:false}
  if (c.imageMessage) return {body:String(c.imageMessage.caption||'Imagen recibida'),type:'image',hasMedia:true,mimetype:c.imageMessage.mimetype||'image/jpeg'}
  if (c.videoMessage) return {body:String(c.videoMessage.caption||'Video recibido'),type:'video',hasMedia:true,mimetype:c.videoMessage.mimetype||'video/mp4'}
  if (c.audioMessage) return {body:'Audio recibido',type:'audio',hasMedia:true,mimetype:c.audioMessage.mimetype||'audio/ogg'}
  if (c.documentMessage) {
    const fileName=String(c.documentMessage.fileName||'Documento recibido')
    return {body:String(c.documentMessage.caption||`Archivo recibido: ${fileName}`),type:'document',hasMedia:true,fileName,mimetype:c.documentMessage.mimetype||'application/octet-stream'}
  }
  if (c.stickerMessage) return {body:'Sticker recibido',type:'sticker',hasMedia:true,mimetype:c.stickerMessage.mimetype||'image/webp'}
  if (c.contactMessage) return {body:String(c.contactMessage.displayName||'Contacto recibido'),type:'contact',hasMedia:false}
  if (c.contactsArrayMessage) return {body:`${c.contactsArrayMessage.contacts?.length||0} contactos recibidos`,type:'contacts',hasMedia:false}
  if (c.locationMessage || c.liveLocationMessage) return {body:'Ubicación recibida',type:'location',hasMedia:false}
  if (c.reactionMessage) return {body:`Reacción: ${String(c.reactionMessage.text||'')}`.trim(),type:'reaction',hasMedia:false}
  if (c.buttonsResponseMessage) return {body:String(c.buttonsResponseMessage.selectedDisplayText||c.buttonsResponseMessage.selectedButtonId||''),type:'button_response',hasMedia:false}
  if (c.listResponseMessage) return {body:String(c.listResponseMessage.title||c.listResponseMessage.singleSelectReply?.selectedRowId||''),type:'list_response',hasMedia:false}
  if (c.templateButtonReplyMessage) return {body:String(c.templateButtonReplyMessage.selectedDisplayText||c.templateButtonReplyMessage.selectedId||''),type:'button_response',hasMedia:false}
  if (c.pollCreationMessage || c.pollCreationMessageV2 || c.pollCreationMessageV3) {
    const p=c.pollCreationMessage||c.pollCreationMessageV2||c.pollCreationMessageV3
    return {body:String(p.name||'Encuesta recibida'),type:'poll',hasMedia:false}
  }
  if (c.protocolMessage) {
    const protocolType=c.protocolMessage.type
    const isRevoke=protocolType==='REVOKE' || protocolType===0 || protocolType==='0'
    return {
      body:isRevoke?'Este mensaje fue eliminado':'',
      type:isRevoke?'revoked':'internal',
      hasMedia:false,
      skip:!isRevoke,
      revokeKey:isRevoke?(c.protocolMessage.key||null):null,
    }
  }
  const type=Object.keys(c)[0]||'unknown'
  return {body:type==='unknown'?'':`[${type}]`,type,hasMedia:false}
}

function isLidJid(jid) { return String(jid||'').endsWith('@lid') }
function isPnJid(jid) { return String(jid||'').endsWith('@s.whatsapp.net') }
function bareJid(jid) { return String(jid||'').split('@')[0] }

function registerAlias(first,second) {
  const a=String(first||'').trim(),b=String(second||'').trim()
  let lid='',pn=''
  if (isLidJid(a) && isPnJid(b)) { lid=a; pn=b }
  else if (isLidJid(b) && isPnJid(a)) { lid=b; pn=a }
  if (!lid || !pn) return null
  stmt.upsertAlias.run(lid,pn,nowSeconds())
  return {lid,pn}
}

function identityPair(jid,alt='') {
  const direct=registerAlias(jid,alt)
  if (direct) return direct
  const value=String(jid||'').trim()
  if (isLidJid(value)) {
    const alias=stmt.getAliasByLid.get(value)
    if (alias) return {lid:alias.lid_jid,pn:alias.pn_jid}
    const row=stmt.getContact.get(value)
    if (isPnJid(row?.phone)) return registerAlias(value,row.phone)||{lid:value,pn:row.phone}
    return {lid:value,pn:''}
  }
  if (isPnJid(value)) {
    const alias=stmt.getAliasByPn.get(value)
    if (alias) return {lid:alias.lid_jid,pn:alias.pn_jid}
    const row=stmt.findLidByPhone.get(value)
    if (row?.chat_id) return registerAlias(row.chat_id,value)||{lid:row.chat_id,pn:value}
    return {lid:'',pn:value}
  }
  return {lid:'',pn:''}
}

function canonicalChatJid(jid,alt='') {
  const value=String(jid||'').trim()
  if (isGroupJid(value)) return value
  const pair=identityPair(value,alt)
  return pair.lid||pair.pn||value
}

function directContactName(jid) {
  const row=stmt.getContact.get(String(jid||''))
  return String(row?.name||row?.notify||'').trim()
}

function contactName(jid,fallback='') {
  const value=String(jid||'').trim()
  const direct=directContactName(value)
  if (direct) return direct
  const pair=identityPair(value)
  const linked=directContactName(pair.pn)||directContactName(pair.lid)
  return String(linked||fallback||'').trim()
}

function chatDisplayName(jid,fallback='') {
  const value=String(jid||'').trim()
  const contact=contactName(value,'')
  if (contact) return contact
  const row=stmt.getChatName.get(value)
  const existing=String(row?.chat_name||'').trim()
  if (existing && !['yo','unknown'].includes(existing.toLowerCase())) return existing
  const safeFallback=String(fallback||'').trim()
  if (safeFallback && !['yo','unknown'].includes(safeFallback.toLowerCase())) return safeFallback
  return bareJid(value)
}

async function resolveIdentityFromSignalRepository(jid) {
  const value=String(jid||'').trim()
  if (!value || isGroupJid(value) || (!isLidJid(value) && !isPnJid(value))) {
    return {ok:false,jid:value,error:'unsupported_jid'}
  }

  const mapping=sock?.signalRepository?.lidMapping
  if (!mapping) return {ok:false,jid:value,error:'lid_mapping_repository_unavailable'}

  try {
    let lid='',pn=''
    if (isLidJid(value)) {
      if (typeof mapping.getPNForLID!=='function') {
        return {ok:false,jid:value,error:'getPNForLID_unavailable'}
      }
      pn=String((await mapping.getPNForLID(value))||'').trim()
      lid=value
    } else {
      if (typeof mapping.getLIDForPN!=='function') {
        return {ok:false,jid:value,error:'getLIDForPN_unavailable'}
      }
      lid=String((await mapping.getLIDForPN(value))||'').trim()
      pn=value
    }

    const pair=registerAlias(lid,pn)
    if (!pair) return {ok:false,jid:value,lid,pn,error:'mapping_not_found'}
    refreshAlias(pair)
    return {ok:true,jid:value,lid:pair.lid,pn:pair.pn,chat_name:chatDisplayName(pair.lid,bareJid(pair.pn))}
  } catch (error) {
    return {ok:false,jid:value,error:error?.message||String(error)}
  }
}

async function reconcileUnresolvedIdentities(limit=250) {
  const rows=stmt.listUnresolvedDirectChats.all(Math.max(1,Math.min(Number(limit||250),1000)))
  let resolved=0,unresolved=0
  for (const row of rows) {
    const result=await resolveIdentityFromSignalRepository(row.chat_id)
    if (result.ok) resolved+=1
    else unresolved+=1
    await new Promise(resolve=>setTimeout(resolve,15))
  }
  log('Identity reconciliation',`checked=${rows.length} resolved=${resolved} unresolved=${unresolved}`)
  return {checked:rows.length,resolved,unresolved}
}

function refreshAlias(pair) {
  if (!pair?.lid || !pair?.pn) return
  const name=directContactName(pair.pn)||directContactName(pair.lid)||bareJid(pair.pn)
  const pnContact=stmt.getContact.get(pair.pn)
  stmt.upsertContact.run(
    pair.lid,
    name,
    String(pnContact?.notify||name||''),
    pair.pn,
    nowSeconds()
  )
  stmt.mergeMessageChat.run(pair.lid,pair.pn)
  stmt.renameMessages.run(name,pair.lid)
  const lidMeta=stmt.getChatMeta.get(pair.lid)||{}
  const pnMeta=stmt.getChatMeta.get(pair.pn)||{}
  const latest=stmt.getLatestMessageForChat.get(pair.lid)||{}
  stmt.deleteChat.run(pair.pn)
  stmt.upsertChat.run(
    pair.lid,name,String(latest.message||''),Number(latest.timestamp||0),
    Math.max(Number(lidMeta.unread||0),Number(pnMeta.unread||0)),0,
    String(lidMeta.source||pnMeta.source||'baileys_alias')
  )
}

function upsertContact(raw) {
  const jid=String(raw?.id||raw?.jid||raw?.lid||'').trim()
  if (!jid || isIgnoredJid(jid)) return
  const phone=String(raw?.phoneNumber||raw?.phone||raw?.pn||'').trim()
  stmt.upsertContact.run(
    jid,
    String(raw?.name||raw?.verifiedName||'').trim(),
    String(raw?.notify||raw?.pushName||'').trim(),
    phone,
    nowSeconds()
  )
  const pair=registerAlias(jid,phone)||registerAlias(raw?.lid,raw?.phoneNumber)
  if (pair) refreshAlias(pair)
}
function serializeHistoryChat(raw) {
  const rawJid=String(raw?.id||'').trim()
  if (!rawJid || isIgnoredJid(rawJid)) return null
  const jid=canonicalChatJid(rawJid,String(raw?.phoneNumber||raw?.phone||''))
  const ts=toNumber(raw?.conversationTimestamp||raw?.lastMessageRecvTimestamp||raw?.tcTokenSenderTimestamp||raw?.timestamp)
  return {
    chatId:jid,
    chatName:String(raw?.name||contactName(jid,bareJid(jid))).trim(),
    lastMessage:'',lastTs:ts,unread:Number(raw?.unreadCount||0),isGroup:isGroupJid(jid),source:'baileys_history'
  }
}
function saveChat(chat) {
  if (!chat?.chatId || isIgnoredJid(chat.chatId)) return
  stmt.upsertChat.run(chat.chatId,chat.chatName||'',chat.lastMessage||'',Number(chat.lastTs||0),Number.isFinite(Number(chat.unread))?Number(chat.unread):-1,chat.isGroup?1:0,chat.source||'baileys')
}
function messageRow(msg,source='live') {
  const key=msg?.key||{}
  const rawChatId=String(key.remoteJid||'').trim()
  const altChatId=String(key.remoteJidAlt||'').trim()
  if (!rawChatId || isIgnoredJid(rawChatId) || !key.id) return null

  if (!isGroupJid(rawChatId)) {
    const pair=registerAlias(rawChatId,altChatId)
    if (pair) refreshAlias(pair)
  }
  const participantRaw=String(key.participant||'').trim()
  const participantAlt=String(key.participantAlt||'').trim()
  const participantPair=registerAlias(participantRaw,participantAlt)
  if (participantPair) refreshAlias(participantPair)

  const chatId=canonicalChatJid(rawChatId,altChatId)
  const fromMe=Boolean(key.fromMe)
  const participant=canonicalChatJid(participantRaw||participantAlt,participantAlt||participantRaw)
  const senderName=fromMe?'Yo':String(msg?.pushName||contactName(participant||chatId,bareJid(participant||chatId))).trim()
  const info=extractMessageInfo(msg?.message)
  if (info.skip || (!String(info.body||'').trim() && !info.hasMedia)) return null
  const timestamp=toNumber(msg?.messageTimestamp)||nowSeconds()
  const chatName=isGroupJid(chatId)
    ? chatDisplayName(chatId,bareJid(chatId))
    : chatDisplayName(chatId,bareJid(chatId))
  const body=!fromMe && isGroupJid(chatId) && senderName && info.body?`${senderName}: ${info.body}`:info.body
  return {
    messageId:tokenForKey(key),rawId:String(key.id||''),chatId,fromMe,participant,senderName,chatName,
    body,timestamp,type:info.type,hasMedia:Boolean(info.hasMedia),fileName:info.fileName||null,
    mimetype:info.mimetype||null,status:fromMe?'sent':'pending',
    keyJson:safeJson({
      remoteJid:rawChatId,remoteJidAlt:altChatId||undefined,fromMe,id:String(key.id||''),
      participant:participantRaw||undefined,participantAlt:participantAlt||undefined
    }),
    messageJson:safeJson(msg?.message||{}),source,
  }
}
function saveMessage(msg,source='live',countUnread=false) {
  const content=unwrapMessage(msg?.message)
  if (content?.protocolMessage) {
    const protocolType=content.protocolMessage.type
    const isRevoke=protocolType==='REVOKE' || protocolType===0 || protocolType==='0'
    if (isRevoke && content.protocolMessage.key) {
      const target={...content.protocolMessage.key}
      if (!target.remoteJid) target.remoteJid=msg?.key?.remoteJid
      if (!target.remoteJidAlt && msg?.key?.remoteJidAlt) target.remoteJidAlt=msg.key.remoteJidAlt
      stmt.markDeleted.run(tokenForKey(target))
      const canonicalTarget=canonicalChatJid(target.remoteJid,target.remoteJidAlt||'')
      stmt.markDeletedByRaw.run(String(target.id||''),canonicalTarget)
    }
    return null
  }
  const r=messageRow(msg,source)
  if (!r) return null
  stmt.upsertMessage.run(r.messageId,r.rawId,r.chatId,r.fromMe?1:0,r.participant,r.senderName,r.chatName,r.body,r.timestamp,r.type,r.hasMedia?1:0,r.fileName,r.mimetype,r.status,r.keyJson,r.messageJson,r.source)
  saveChat({chatId:r.chatId,chatName:r.chatName,lastMessage:r.body,lastTs:r.timestamp,unread:-1,isGroup:isGroupJid(r.chatId),source:source==='history'?'baileys_history':'baileys_live'})
  if (countUnread && !r.fromMe) stmt.bumpUnread.run(r.chatId)
  return r
}

function webhookPayloadFor(r) {
  return {object:'whatsapp_business_account',entry:[{id:'hma-baileys',changes:[{field:'messages',value:{
    contacts:[{wa_id:r.chatId,profile:{name:r.chatName||r.senderName||r.chatId}}],
    messages:[{from:r.chatId,id:r.messageId,timestamp:String(r.timestamp),type:'text',text:{body:r.body},metadata:{
      direction:r.fromMe?'outbound':'inbound',from_me:r.fromMe,is_group:isGroupJid(r.chatId),chat_id:r.chatId,
      sender_id:r.participant||r.chatId,sender_name:r.senderName,chat_name:r.chatName,source:r.source,
      has_media:r.hasMedia,file_name:r.fileName,mimetype:r.mimetype
    }}]
  }}]}]}
}
async function forwardToBackend(r) {
  if (!FORWARD_WEBHOOK || !r || !r.body) return
  try {
    const response=await fetch(PYTHON_WEBHOOK_URL,{method:'POST',headers:{'Content-Type':'application/json',...(process.env.VALENTINA_OPERATOR_TOKEN ? {Authorization:`Bearer ${process.env.VALENTINA_OPERATOR_TOKEN}`} : {})},body:JSON.stringify(webhookPayloadFor(r)),signal:AbortSignal.timeout(15000),redirect:'error'})
    if (!response.ok) throw new Error(`HTTP ${response.status}`)
    log(`${r.fromMe?'Outbound':'Inbound'} forwarded:`,`chat_id=${r.chatId} id=${r.messageId} body=${r.body.slice(0,80)}`)
  } catch (error) { console.error(`[baileys] Failed to forward webhook: ${error?.message||error}`) }
}
function writeSyncState() { stmt.setState.run('sync',JSON.stringify(state.sync)) }
function scheduleReconnect(delayMs=3500) {
  if (intentionalLogout || reconnectTimer) return
  reconnectTimer=setTimeout(()=>{
    reconnectTimer=null
    startSocket().catch(error=>{ console.error(`[baileys] Reconnect failed: ${error?.message||error}`); scheduleReconnect(Math.min(delayMs*2,30000)) })
  },delayMs)
}

async function startSocket() {
  if (startInProgress) return
  startInProgress=true
  intentionalLogout=false
  try {
    const {state:authState,saveCreds}=await useMultiFileAuthState(AUTH_DIR)
    const {version,isLatest}=await fetchLatestWaWebVersion()
    log('Starting socket',`WA ${version.join('.')} latest=${isLatest}`)
    const current=makeWASocket({
      version,logger,browser:Browsers.ubuntu('Chrome'),
      auth:{creds:authState.creds,keys:makeCacheableSignalKeyStore(authState.keys,logger)},
      syncFullHistory:true,shouldSyncHistoryMessage:()=>true,emitOwnEvents:true,markOnlineOnConnect:false,
      generateHighQualityLinkPreview:false,
      getMessage:async key=>{
        const canonical=canonicalChatJid(String(key?.remoteJid||''),String(key?.remoteJidAlt||''))
        const row=stmt.getMessageBody.get(canonical,String(key?.id||''))||stmt.getMessageBodyByRawId.get(String(key?.id||''))
        if (!row?.message_json) return undefined
        try { return JSON.parse(row.message_json) } catch { return undefined }
      }
    })
    sock=current
    state.connection='connecting'; state.ready=false; state.lastError=''
    current.ev.on('creds.update',saveCreds)
    current.ev.on('connection.update',async update=>{
      if (sock!==current) return
      const {connection,lastDisconnect,qr,receivedPendingNotifications}=update
      if (qr) {
        state.qrAvailable=true
        state.qrDataUrl=await QRCode.toDataURL(qr,{errorCorrectionLevel:'M',margin:2,width:360})
        await QRCode.toFile(QR_PATH,qr,{errorCorrectionLevel:'M',margin:2,width:360})
        log('QR ready','open http://127.0.0.1:3002')
      }
      if (connection) state.connection=connection
      if (receivedPendingNotifications) log('Pending notifications received')
      if (connection==='open') {
        state.ready=true; state.qrAvailable=false; state.qrDataUrl=''; state.lastError=''
        try { if (fs.existsSync(QR_PATH)) fs.unlinkSync(QR_PATH) } catch {}
        log('WhatsApp socket is ready')
        setTimeout(()=>{
          reconcileUnresolvedIdentities(500).catch(error=>{
            console.error(`[baileys] Identity reconciliation failed: ${error?.message||error}`)
          })
        },1500)
      }
      if (connection==='close') {
        state.ready=false
        const code=lastDisconnect?.error?.output?.statusCode||lastDisconnect?.error?.data?.statusCode||lastDisconnect?.error?.statusCode||0
        state.lastError=String(lastDisconnect?.error?.message||`connection_closed_${code||'unknown'}`)
        const loggedOut=Number(code)===Number(DisconnectReason.loggedOut)
        log('Connection closed',`status=${code||'unknown'} reconnect=${!loggedOut&&!intentionalLogout}`)
        if (!loggedOut && !intentionalLogout) { state.reconnects+=1; scheduleReconnect(3500) }
        else if (loggedOut) { state.connection='logged_out'; state.qrAvailable=false }
      }
    })
    current.ev.on('messaging-history.set',event=>{
      const {chats=[],contacts=[],messages=[],isLatest=false,progress=0,syncType=null}=event||{}
      for (const c of contacts) upsertContact(c)
      for (const c of chats) { const s=serializeHistoryChat(c); if (s) saveChat(s) }
      for (const m of messages) saveMessage(m,'history',false)
      state.sync.batches+=1; state.sync.chats+=chats.length; state.sync.contacts+=contacts.length; state.sync.messages+=messages.length
      state.sync.progress=Number(progress||0); state.sync.isLatest=Boolean(isLatest); state.sync.syncType=syncType??null; state.sync.lastSyncAt=new Date().toISOString(); writeSyncState()
      log('History batch',`chats=${chats.length} contacts=${contacts.length} messages=${messages.length} progress=${progress} latest=${isLatest}`)
    })
    current.ev.on('messages.upsert',async ({messages=[],type})=>{
      for (const m of messages) {
        const r=saveMessage(m,type==='notify'?'live':`upsert_${type}`,type==='notify')
        if (r && (type==='notify'||type==='append')) await forwardToBackend(r)
      }
    })
    current.ev.on('messages.delete',event=>{
      for (const key of (Array.isArray(event?.keys)?event.keys:[])) {
        try {
          stmt.markDeleted.run(tokenForKey(key))
          stmt.markDeletedByRaw.run(
            String(key?.id||''),
            canonicalChatJid(String(key?.remoteJid||''),String(key?.remoteJidAlt||''))
          )
        } catch {}
      }
    })
    current.ev.on('contacts.upsert',contacts=>{ for (const c of contacts||[]) upsertContact(c) })
    current.ev.on('contacts.update',contacts=>{ for (const c of contacts||[]) upsertContact(c) })
    current.ev.on('lid-mapping.update',mapping=>{
      const entries=mapping instanceof Map
        ? [...mapping.entries()].map(([lid,pn])=>({lid,pn}))
        : Array.isArray(mapping)
          ? mapping
          : Object.entries(mapping||{}).map(([lid,pn])=>({lid,pn}))
      for (const item of entries) {
        const pair=registerAlias(item?.lid||item?.lidJid||item?.[0],item?.pn||item?.pnJid||item?.[1])
        if (pair) refreshAlias(pair)
      }
    })
    current.ev.on('chats.upsert',chats=>{ for (const c of chats||[]) { const s=serializeHistoryChat(c); if (s) saveChat(s) } })
    current.ev.on('chats.update',chats=>{ for (const c of chats||[]) { const s=serializeHistoryChat(c); if (s) saveChat(s) } })
  } finally { startInProgress=false }
}

function normalizeTarget(input) {
  const v=String(input||'').trim()
  if (!v) throw new Error('missing_chat_id')
  if (v.endsWith('@c.us')) return v.replace(/@c\.us$/,'@s.whatsapp.net')
  if (v.includes('@')) return v
  const digits=v.replace(/[^\d]/g,'')
  if (!digits) throw new Error('invalid_chat_id')
  return `${digits}@s.whatsapp.net`
}
function inferMime(filePath) {
  const ext=path.extname(filePath).toLowerCase()
  return ({
    '.pdf':'application/pdf','.doc':'application/msword','.docx':'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
    '.xls':'application/vnd.ms-excel','.xlsx':'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet','.txt':'text/plain','.csv':'text/csv',
    '.png':'image/png','.jpg':'image/jpeg','.jpeg':'image/jpeg','.webp':'image/webp','.gif':'image/gif','.mp4':'video/mp4','.mov':'video/quicktime',
    '.mp3':'audio/mpeg','.ogg':'audio/ogg','.wav':'audio/wav'
  })[ext]||'application/octet-stream'
}

const app=express()
app.disable('x-powered-by')
app.use(bridgeSecurityModule.bridgeSecurity(process.env.VALENTINA_BRIDGE_TOKEN || ''))
app.use(express.json({limit:'40mb'}))
app.use('/public',express.static(PUBLIC_DIR))

app.get('/',(_req,res)=>res.type('html').send(`<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>HMA Baileys Bridge</title><style>body{font-family:Segoe UI,Arial;background:#0b141a;color:#e9edef;margin:0;padding:30px}main{max-width:900px;margin:auto}.card{background:#202c33;border:1px solid #34434c;border-radius:14px;padding:20px;margin:14px 0}h1{margin-top:0}.ok{color:#00d49a}.bad{color:#ff7b7b}img{max-width:320px;background:#fff;padding:12px;border-radius:12px}pre{white-space:pre-wrap;word-break:break-word;background:#111b21;padding:14px;border-radius:10px}table{width:100%;border-collapse:collapse}td,th{padding:8px;border-bottom:1px solid #34434c;text-align:left}</style></head><body><main><h1>HMA Baileys Bridge - Integrado</h1><div class="card"><div id="connection">Cargando...</div><div id="sync"></div><div id="qr"></div></div><div class="card"><h2>Estadisticas</h2><pre id="stats"></pre></div><div class="card"><h2>Chats recientes</h2><table><tbody id="chats"></tbody></table></div></main><script>async function refresh(){const s=await fetch('/status').then(r=>r.json()).catch(()=>({ok:false}));document.querySelector('#connection').innerHTML='<b>Conexion:</b> <span class="'+(s.ready?'ok':'bad')+'">'+(s.connection||'desconocida')+'</span>';document.querySelector('#sync').textContent='Historial: '+JSON.stringify(s.historySync||{});document.querySelector('#qr').innerHTML=s.qrAvailable&&s.qrDataUrl?'<p>Escanea desde WhatsApp → Dispositivos vinculados:</p><img src="'+s.qrDataUrl+'">':'';const st=await fetch('/stats').then(r=>r.json()).catch(()=>({}));document.querySelector('#stats').textContent=JSON.stringify(st,null,2);const c=await fetch('/chats?limit=15').then(r=>r.json()).catch(()=>({chats:[]}));document.querySelector('#chats').replaceChildren(...(c.chats||[]).map(x=>{const row=document.createElement('tr');for(const value of [x.chat_name||x.chat_id,String(x.last_message||'').slice(0,90),x.last_time]){const cell=document.createElement('td');cell.textContent=String(value||'');row.append(cell)}return row}))}refresh();setInterval(refresh,2500)</script></body></html>`))

app.get('/health',(_req,res)=>res.json({ok:true,ready:state.ready,connection:state.connection,qrAvailable:state.qrAvailable}))
app.get('/status',(_req,res)=>res.json({ok:true,ready:state.ready,connection:state.connection,qrAvailable:state.qrAvailable&&Boolean(state.qrDataUrl||fs.existsSync(QR_PATH)),qrDataUrl:state.qrDataUrl||null,qrUrl:fs.existsSync(QR_PATH)?'/public/whatsapp-qr.png':null,lastError:state.lastError||null,reconnects:state.reconnects,forwardWebhook:FORWARD_WEBHOOK,historySync:state.sync,dataDir:DATA_DIR,dbPath:DB_PATH}))
app.get('/stats',(_req,res)=>res.json({ok:true,...stmt.stats.get(),historySync:state.sync}))
app.get('/chats',(req,res)=>{
  const limit=Math.max(1,Math.min(Number(req.query?.limit||120),500))
  const chats=stmt.listChats.all(limit).map(c=>({...c,is_group:Boolean(c.is_group)}))
  res.json({ok:true,count:chats.length,limit,chats})
})
app.get('/chats/:chatId/messages',(req,res)=>{
  const chatId=decodeURIComponent(String(req.params.chatId||'').trim())
  const limit=Math.max(1,Math.min(Number(req.query?.limit||80),500))
  if (!chatId) return res.status(400).json({ok:false,error:'missing_chat_id',messages:[]})
  stmt.clearUnread.run(chatId)
  const messages=stmt.listMessages.all(chatId,limit).map(m=>({...m,has_media:Boolean(m.has_media),source:m.source||'whatsapp_history'}))
  res.json({ok:true,chat:stmt.getChat.get(chatId)||null,count:messages.length,limit,messages})
})
app.get('/debug-contacts',(req,res)=>{
  const q=String(req.query?.q||'').trim().toLowerCase(),limit=Math.max(1,Math.min(Number(req.query?.limit||25),100)),p=`%${q}%`
  const contacts=stmt.searchContacts.all(p,p,p,p,limit)
  res.json({ok:true,count:contacts.length,contacts})
})
app.get('/resolve-jid',async (req,res)=>{
  const jid=String(req.query?.jid||'').trim()
  if (!jid) return res.status(400).json({ok:false,error:'missing_jid'})
  const result=await resolveIdentityFromSignalRepository(jid)
  res.status(result.ok?200:404).json(result)
})
app.post('/merge-alias',(req,res)=>{
  try {
    const lid=String(req.body?.lid||'').trim()
    const pn=String(req.body?.pn||'').trim()
    const pair=registerAlias(lid,pn)
    if (!pair) return res.status(400).json({ok:false,error:'expected_one_lid_and_one_phone_jid',lid,pn})
    refreshAlias(pair)
    res.json({ok:true,lid:pair.lid,pn:pair.pn,chat_name:chatDisplayName(pair.lid,bareJid(pair.pn))})
  } catch (error) {
    res.status(500).json({ok:false,error:error?.message||String(error)})
  }
})
app.post('/reconcile-identities',async (req,res)=>{
  const result=await reconcileUnresolvedIdentities(req.body?.limit||req.query?.limit||500)
  res.json({ok:true,...result})
})
app.post('/send',async (req,res)=>{
  try {
    if (!state.ready||!sock) return res.status(503).json({ok:false,error:'whatsapp_not_ready'})
    const to=normalizeTarget(req.body?.to),text=String(req.body?.text||'').trim()
    if (!text) return res.status(400).json({ok:false,error:'missing_text'})
    const sent=await sock.sendMessage(to,{text}),r=saveMessage(sent,'hma_send',false)
    await forwardToBackend(r)
    res.json({ok:true,status:'sent',to,id:r?.messageId||tokenForKey(sent.key),message_id:r?.messageId||tokenForKey(sent.key)})
  } catch (error) { console.error(`[baileys] Send failed: ${error?.message||error}`); res.status(500).json({ok:false,error:error?.message||String(error)}) }
})
app.post('/send-file',async (req,res)=>{
  try {
    if (!state.ready||!sock) return res.status(503).json({ok:false,error:'whatsapp_not_ready'})

    const to=normalizeTarget(req.body?.to)
    const caption=String(req.body?.caption||'').trim()
    const rawFilePath=String(req.body?.filePath||'').trim()
    const encoded=String(req.body?.file_b64||req.body?.file_base64||'').trim()
    const suppliedFileName=path.basename(String(req.body?.file_name||req.body?.fileName||'').trim())

    let buffer
    let fileName
    let filePath=''

    if (encoded) {
      if (!suppliedFileName) return res.status(400).json({ok:false,error:'file_name_required'})
      buffer=Buffer.from(encoded,'base64')
      if (!buffer.length) return res.status(400).json({ok:false,error:'invalid_file_b64'})
      if (buffer.length>25*1024*1024) return res.status(413).json({ok:false,error:'file_too_large_max_26214400_bytes'})
      fileName=suppliedFileName
    } else {
      if (!rawFilePath) return res.status(400).json({ok:false,error:'file_not_found',filePath:''})
      filePath=path.resolve(rawFilePath)
      const root=path.resolve(DATA_DIR,'outgoing_files')
      if (path.dirname(filePath)!==root || !fs.existsSync(root) || !fs.existsSync(filePath) || fs.realpathSync(root)!==root
          || fs.lstatSync(filePath).isSymbolicLink() || fs.realpathSync(filePath)!==filePath) {
        return res.status(400).json({ok:false,error:'file_not_permitted'})
      }
      if (!fs.existsSync(filePath)) return res.status(400).json({ok:false,error:'file_not_found',filePath})
      if (fs.statSync(filePath).size>25*1024*1024) return res.status(413).json({ok:false,error:'file_too_large'})
      buffer=fs.readFileSync(filePath)
      fileName=path.basename(filePath)
    }

    const mimetype=inferMime(fileName)
    let content
    if (mimetype.startsWith('image/')) content={image:buffer,caption,mimetype}
    else if (mimetype.startsWith('video/')) content={video:buffer,caption,mimetype}
    else if (mimetype.startsWith('audio/')) content={audio:buffer,mimetype,ptt:false}
    else content={document:buffer,fileName,mimetype,caption}

    const sent=await sock.sendMessage(to,content),r=saveMessage(sent,'hma_send_file',false)
    await forwardToBackend(r)
    res.json({
      ok:true,
      status:'sent',
      to,
      filePath,
      fileName,
      caption,
      id:r?.messageId||tokenForKey(sent.key),
      message_id:r?.messageId||tokenForKey(sent.key)
    })
  } catch (error) { console.error(`[baileys] File send failed: ${error?.message||error}`); res.status(500).json({ok:false,error:error?.message||String(error)}) }
})
app.post('/delete-message',async (req,res)=>{
  try {
    if (!state.ready||!sock) return res.status(503).json({ok:false,error:'whatsapp_not_ready'})
    const messageId=String(req.body?.message_id||req.body?.messageId||'').trim(),key=keyFromToken(messageId)
    const chatId=normalizeTarget(req.body?.chat_id||req.body?.chatId||key.remoteJid)
    key.remoteJid=chatId
    await sock.sendMessage(chatId,{delete:key})
    stmt.markDeleted.run(messageId)
    res.json({ok:true,deleted:true,chat_id:chatId,message_id:messageId})
  } catch (error) { console.error(`[baileys] Delete failed: ${error?.message||error}`); res.status(500).json({ok:false,error:error?.message||String(error)}) }
})
app.post('/logout',async (req,res)=>{
  intentionalLogout=true; state.ready=false; state.connection='logging_out'
  try { if (sock) await sock.logout() } catch {}
  sock=null
  try { fs.rmSync(AUTH_DIR,{recursive:true,force:true}); fs.mkdirSync(AUTH_DIR,{recursive:true}) } catch {}
  state.qrAvailable=false; state.qrDataUrl=''; state.connection='logged_out'; state.lastError=''
  const clearHistory=String(req.query?.clearHistory||req.body?.clearHistory||'false').toLowerCase()==='true'
  if (clearHistory) db.exec('DELETE FROM messages;DELETE FROM chats;DELETE FROM contacts;')
  setTimeout(()=>{ intentionalLogout=false; startSocket().catch(error=>{ state.lastError=error?.message||String(error); scheduleReconnect(4000) }) },1500)
  res.json({ok:true,message:'logged_out_reinit',clearHistory})
})

app.listen(PORT,'127.0.0.1',()=>{
  log(`Bridge listening on http://127.0.0.1:${PORT}`)
  log(`History database: ${DB_PATH}`)
  log(`Forward to Python webhook: ${FORWARD_WEBHOOK}`)
})
process.on('SIGINT',()=>{ log('Stopping bridge'); try { db.close() } catch {}; process.exit(0) })
process.on('uncaughtException',error=>{ console.error(`[baileys] uncaughtException: ${error?.stack||error}`); state.lastError=error?.message||String(error) })
process.on('unhandledRejection',reason=>{ console.error(`[baileys] unhandledRejection: ${reason?.stack||reason}`); state.lastError=reason?.message||String(reason) })
const savedSync=stmt.getState.get('sync')
if (savedSync?.value) { try { state.sync={...state.sync,...JSON.parse(savedSync.value)} } catch {} }
startSocket().catch(error=>{ console.error(`[baileys] Initial start failed: ${error?.stack||error}`); state.lastError=error?.message||String(error); scheduleReconnect(4000) })
