import { useEffect, useMemo, useRef, useState } from 'react';
import { translate, translateNotice, getSavedLanguage, saveLanguage } from './translations.js';
import { storedValue, unreadCounts, deliveryText } from './operator-tools.js';

const isPackagedRuntime = typeof window !== 'undefined' && window.location?.protocol === 'file:';
const runtimeParams = isPackagedRuntime
  ? new URLSearchParams(window.location.search)
  : null;
const runtimeApiUrl = runtimeParams?.get('apiUrl')?.replace(/\/+$/, '') || '';
const backendMode = runtimeParams?.get('backendMode') === 'remote' ? 'remote' : 'local';
const API = isPackagedRuntime
  ? (runtimeApiUrl || 'http://127.0.0.1:8000')
  : '/api';
const BRIDGE = isPackagedRuntime ? 'http://127.0.0.1:3002' : '/bridge';
const NO_REPEAT_WINDOW = 5;
const expectedProvider = runtimeParams?.get('whatsappProvider') || null;
const metaRuntime = expectedProvider === 'meta';

function areMessagesEquivalent(a, b) {
  if (a === b) return true;
  if (!Array.isArray(a) || !Array.isArray(b)) return false;
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i += 1) {
    const left = a[i] || {};
    const right = b[i] || {};
    if (
      left.id !== right.id
      || left.delivery_status !== right.delivery_status
      || left.delivery_error_code !== right.delivery_error_code
      || left.status !== right.status
      || left.message !== right.message
      || left.timestamp !== right.timestamp
      || left.chat_id !== right.chat_id
      || left.direction !== right.direction
      || left.whatsapp_message_id !== right.whatsapp_message_id
      || Boolean(left.has_media) !== Boolean(right.has_media)
      || left.file_name !== right.file_name
      || left.media_url !== right.media_url
      || left.mime_type !== right.mime_type
    ) {
      return false;
    }
  }
  return true;
}

function formatTime(ts, language = 'es') {
  const d = new Date(ts);
  if (Number.isNaN(d.getTime())) return ts;
  const locale = { en: 'en-US', es: 'es', pt: 'pt-BR' }[language] || 'es';
  const date = d.toLocaleDateString(locale, { month: '2-digit', day: '2-digit', year: '2-digit' });
  const time = d.toLocaleTimeString(locale, { hour: 'numeric', minute: '2-digit' });
  return `${date}, ${time}`;
}

function short(text) {
  return String(text || '').length > 58 ? `${String(text || '').slice(0, 58)}...` : String(text || '');
}

function fileToBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const raw = String(reader.result || '');
      resolve(raw.includes(',') ? raw.split(',', 2)[1] : raw);
    };
    reader.onerror = () => reject(reader.error || new Error('No se pudo leer el archivo'));
    reader.readAsDataURL(file);
  });
}

function normalizeContactAsChat(contact) {
  const chatId = contact?.chat_id || contact?.id || '';
  return {
    chat_id: chatId,
    chat_name: contact?.name || contact?.pushname || contact?.shortName || contact?.phone || chatId,
    last_message: contact?.source === 'local' ? 'Contacto local' : 'Contacto de WhatsApp',
    last_time: '',
    last_time_label: '',
    last_ts: 0,
    unread: 0,
    is_group: isGroupChatId(chatId),
    source: contact?.source || 'contact',
    _matchedFilter: true,
  };
}

function extractChatHandle(chatId) {
  if (!chatId) return '';
  return String(chatId).split('@')[0] || String(chatId);
}

function formatChatName(chatId, chatName, language = 'es') {
  const name = String(chatName || '').trim();
  if (name && name !== String(chatId)) return name;

  const handle = extractChatHandle(chatId);
  if (/^\d+$/.test(handle)) return `+${handle}`;
  return handle || String(chatId || translate(language, 'Sin contacto'));
}

function mediaSrc(mediaUrl) {
  const raw = String(mediaUrl || '').trim();
  if (!raw) return '';
  if (/^https?:\/\//i.test(raw) || raw.startsWith('data:')) return raw;
  return `${BRIDGE}${raw.startsWith('/') ? raw : `/${raw}`}`;
}

function isPreviewableImage(message) {
  return Boolean(message?.media_url) && String(message?.mime_type || '').toLowerCase().startsWith('image/');
}

function getStatusIcon(status) {
  if (status === 'read' || status === 'delivered') return '✓✓';
  if (status === 'accepted') return '✓';
  if (status === 'unknown') return '?';
  if (status === 'failed') return '!';
  if (status === 'sent') return '✓';
  if (status === 'pending') return '✓';
  return '';
}

function timestampMs(ts) {
  const value = Date.parse(ts);
  return Number.isNaN(value) ? 0 : value;
}

function isGroupChatId(value) {
  return String(value || '').endsWith('@g.us');
}

function isIgnoredChatId(chatId, chatName = '') {
  const id = String(chatId || '').trim().toLowerCase();
  const name = String(chatName || '').trim().toLowerCase();

  if (!id && !name) return true;

  // WhatsApp statuses / stories should not appear as chats.
  if (id === 'status' || id === 'status@broadcast') return true;
  if (id.endsWith('@broadcast')) return true;
  if (name === 'status' || name === 'estados') return true;

  return false;
}

function getAvatarLetters(chatName, chatId) {
  const base = String(chatName || extractChatHandle(chatId) || '?').trim();
  if (!base) return '?';

  const parts = base.split(/\s+/).filter(Boolean);
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();

  return `${parts[0][0] || ''}${parts[1][0] || ''}`.toUpperCase();
}

function parseGroupMessage(text) {
  const raw = String(text || '').trim();
  const idx = raw.indexOf(':');

  if (idx <= 0 || idx > 34) {
    return { sender: '', body: raw };
  }

  const possibleSender = raw.slice(0, idx).trim();
  const rest = raw.slice(idx + 1).trim();

  if (!possibleSender || !rest) {
    return { sender: '', body: raw };
  }

  if (/^https?:\/\//i.test(possibleSender)) {
    return { sender: '', body: raw };
  }

  return {
    sender: possibleSender,
    body: rest,
  };
}

function cleanPreviewMessage(chatId, message) {
  if (!isGroupChatId(chatId)) return String(message || '');
  const parsed = parseGroupMessage(message);
  if (!parsed.sender) return String(message || '');
  return `${parsed.sender}: ${parsed.body}`;
}

function getAiStatusText(backendOk, remoteAiOk, aiProvider) {
  if (!backendOk) return 'Backend desconectado';
  if (!remoteAiOk) return 'Spark AI no disponible';
  return `Spark AI activa (${aiProvider})`;
}

function canDeleteThroughBaileys(message) {
  const id = String(message?.whatsapp_message_id || message?.message_id || '');
  return id.startsWith('baileys:');
}

function getLearningStatusText(result) {
  if (!result) return '';
  const spark = result.spark_feedback;
  if (!spark) return 'Entrenamiento local guardado.';
  if (spark.ok) return 'Enviado y aprendido en Spark.';
  if (spark.skipped) return `Enviado. No se entrenó en Spark: ${spark.reason}.`;
  return 'Enviado. Feedback local guardado, pero Spark no confirmó aprendizaje.';
}

// Spanish text for the outreach reason codes from outreach_candidates.py.
const OUTREACH_RULE_NAMES = {
  1: 'Consentimiento',
  2: 'Inactividad',
  3: 'Intentos y frecuencia',
  4: 'Categoría',
  5: 'Tema',
};

const OUTREACH_REASON_TEXT = {
  DO_NOT_CONTACT: () => 'El cliente pidió no ser contactado.',
  OPTED_OUT: () => 'El cliente se dio de baja del outreach.',
  MANUAL_REVIEW: () => 'Perfil marcado para revisión manual.',
  FLAGGED_FOR_DELETION: () => 'Perfil marcado para eliminación.',
  OPERATOR_REJECTED: () => 'Rechazado por un operador (no es una baja del cliente).',
  NO_INTERACTION_HISTORY: () => 'No hay mensajes del cliente registrados.',
  TOO_RECENT: (r) => `Escribió hace ${r.days_inactive} días; se requieren al menos 90 días sin actividad.`,
  STALE: (r) => `Sin actividad hace ${r.days_inactive} días; el límite es 1095 días.`,
  ALREADY_PENDING_APPROVAL: () => 'Ya tiene un mensaje pendiente de aprobación.',
  CUSTOMER_ENGAGED: () => 'El cliente respondió al outreach.',
  ATTEMPT_CAP_REACHED: () => 'Ya se enviaron los 3 intentos permitidos.',
  COOLDOWN_ACTIVE: () => 'Se envió outreach hace menos de 7 días.',
  CATEGORY_UNKNOWN: () => 'No tiene categoría Training o Research.',
  CATEGORY_OTHER: () => 'Categoría Other: requiere atención manual.',
  INSUFFICIENT_TOPIC_CLARITY: () => 'No hay un tema de interés concreto.',
};

const OUTREACH_ERROR_TEXT = {
  not_a_candidate: 'El cliente ya no cumple las reglas de outreach.',
  not_approved: 'El cliente no tiene una aprobación vigente.',
  not_rejected: 'El cliente no estaba rechazado.',
  profile_not_found: 'No se encontró el perfil del cliente.',
};

// Extra messages right after an outreach message count as the same attempt.
const OUTREACH_FOLLOW_UP_MS = 15 * 60 * 1000;

const OUTREACH_SEND_ERROR_TEXT = {
  outreach_approval_expired: 'La aprobación de contacto proactivo ya no es válida.',
  outreach_validation_failed: 'No se pudo verificar la aprobación de contacto proactivo.',
  outreach_awaiting_reply: 'Ya se envió el mensaje de outreach. Espera la respuesta del cliente o una nueva aprobación.',
  outreach_record_pending: 'El intento de outreach anterior no se pudo registrar. Inténtalo de nuevo antes de enviar otro mensaje.',
  outreach_customer_opted_out: 'El cliente pidió no ser contactado; no se le pueden enviar mensajes.',
  outreach_check_failed: 'No se pudo verificar la aprobación de contacto proactivo.',
};

function outreachTime(value) {
  const time = value ? Date.parse(value) : NaN;
  return Number.isFinite(time) ? time : null;
}

// Decides how a send in an outreach chat is treated. `result` is the fresh
// /outreach result for the chat and `lock` is what this browser saved when
// it saw the approval. A chat stays locked until the customer writes again.
function outreachSendDecision(result, lock, now) {
  const lastInbound = outreachTime(result?.last_inbound_at);
  const repliedAfter = (moment) => lastInbound !== null && moment !== null && lastInbound > moment;
  const sentAt = lock?.sentAt ?? outreachTime(result?.last_outreach_sent_at);

  if (lock?.pendingRecord) {
    if (repliedAfter(lock.sentAt)) return { action: 'regular', release: true };
    if (result?.is_candidate && result?.operator_approved) return { action: 'record_first' };
    return { action: 'blocked', reason: 'outreach_approval_expired' };
  }

  if (result?.is_candidate && result?.operator_approved) return { action: 'outreach' };

  if (sentAt !== null && !repliedAfter(sentAt)) {
    if (now - sentAt < OUTREACH_FOLLOW_UP_MS) return { action: 'follow_up' };
    return { action: 'blocked', reason: 'outreach_awaiting_reply' };
  }

  if (lock && !repliedAfter(outreachTime(lock.since))) {
    return { action: 'blocked', reason: 'outreach_approval_expired' };
  }

  return { action: 'regular', release: Boolean(lock) };
}

const OUTREACH_TABS = [
  ['review', 'Por revisar'],
  ['approved', 'Aprobados'],
  ['contacted', 'Contactados'],
  ['ineligible', 'No elegibles'],
];

function outreachReasonText(result, reason, language = 'es') {
  if (!reason) return '';
  const t = (value) => translate(language, value);
  if (reason.code === 'TOO_RECENT') {
    return `${t('Escribió hace')} ${result.days_inactive} ${t('días; se requieren al menos 90 días sin actividad.')}`;
  }
  if (reason.code === 'STALE') {
    return `${t('Sin actividad hace')} ${result.days_inactive} ${t('días; el límite es 1095 días.')}`;
  }
  const text = OUTREACH_REASON_TEXT[reason.code];
  return text ? text(result) : reason.message;
}

function outreachCodes(result) {
  return (result.exclusion_reasons || []).map((reason) => reason.code);
}

function outreachGroup(result) {
  if (result.is_candidate) return result.operator_approved ? 'approved' : 'review';
  // Consent problems always win, even for customers who were contacted.
  const consentBlocked = (result.exclusion_reasons || []).some((reason) => reason.rule === 1);
  if (!consentBlocked && result.outreach_attempt_count > 0) return 'contacted';
  return 'ineligible';
}

function contactedStatus(result) {
  const codes = outreachCodes(result);
  if (codes.includes('CUSTOMER_ENGAGED')) return 'Respondió';
  if (codes.includes('ATTEMPT_CAP_REACHED')) return 'Límite de intentos alcanzado';
  if (codes.includes('COOLDOWN_ACTIVE')) return 'Esperando respuesta';
  return 'Contactado';
}

function topicLabel(tag) {
  return String(tag || '').split('.').pop().replace(/_/g, ' ');
}

export default function App() {
  const [language, setLanguage] = useState(getSavedLanguage);
  const preferenceTouched = useRef(false);
  const t = (text) => translate(language, text);

  function changeLanguage(nextLanguage) {
    preferenceTouched.current = true;
    setLanguage(nextLanguage);
    saveLanguage(nextLanguage);
    window.hmaDesktop?.savePreferences({ language: nextLanguage }).catch(() => {});
  }

  const languageSelector = (
    <div className="wa-language-toggle" role="group" aria-label={t('Idioma')}>
      <button
        type="button"
        className={language === 'en' ? 'active' : ''}
        aria-pressed={language === 'en'}
        onClick={() => changeLanguage('en')}
        title="English"
      >EN</button>
      <button
        type="button"
        className={language === 'es' ? 'active' : ''}
        aria-pressed={language === 'es'}
        onClick={() => changeLanguage('es')}
        title="Español"
      >ES</button>
      <button type="button" className={language === 'pt' ? 'active' : ''}
        aria-pressed={language === 'pt'} onClick={() => changeLanguage('pt')} title="Português">PT</button>
    </div>
  );

  const [messages, setMessages] = useState([]);
  const [filter, setFilter] = useState('all');
  const [chatId, setChatId] = useState(localStorage.getItem('selectedChatId') || '');
  const [backendOk, setBackendOk] = useState(false);
  const [simulation, setSimulation] = useState(false);
  const [whatsappProvider, setWhatsappProvider] = useState(
    metaRuntime ? 'meta' : 'unknown'
  );
  const [metaConfigured, setMetaConfigured] = useState(false);
  const [providerMismatch, setProviderMismatch] = useState(false);
  const isMeta = whatsappProvider === 'meta';
  const [bridgeOk, setBridgeOk] = useState(false);
  const [bridgeReady, setBridgeReady] = useState(false);
  const [remoteAiOk, setRemoteAiOk] = useState(false);
  const [modelState, setModelState] = useState('unavailable');
  const [ragAvailable, setRagAvailable] = useState(false);
  const [aiProvider, setAiProvider] = useState('spark');
  const [qrAvailable, setQrAvailable] = useState(false);
  const [qrUrl, setQrUrl] = useState('');
  const [switchingAccount, setSwitchingAccount] = useState(false);
  const [draft, setDraft] = useState('');
  const [suggestion, setSuggestion] = useState('');
  const [lastSuggestion, setLastSuggestion] = useState('');
  const [loadingSuggestion, setLoadingSuggestion] = useState(false);
  const [recentSuggestions, setRecentSuggestions] = useState([]);
  const [lastAutoForId, setLastAutoForId] = useState(null);
  const [draftDirty, setDraftDirty] = useState(false);
  const [sendState, setSendState] = useState('idle');
  const [sendNotice, setSendNotice] = useState('');
  const [sendNoticeType, setSendNoticeType] = useState('ok');
  const [selectedPendingId, setSelectedPendingId] = useState(null);
  const [metrics, setMetrics] = useState(null);
  const [showAdvancedLearning, setShowAdvancedLearning] = useState(false);
  const [lastLearningResult, setLastLearningResult] = useState(null);
  const [bridgeChats, setBridgeChats] = useState([]);
  const [historyByChat, setHistoryByChat] = useState({});
  const [chatSearch, setChatSearch] = useState('');
  const [loadingHistory, setLoadingHistory] = useState(false);
  const [localContacts, setLocalContacts] = useState([]);
  const [contactResults, setContactResults] = useState([]);
  const [contactSearching, setContactSearching] = useState(false);
  const [showContactForm, setShowContactForm] = useState(false);
  const [newContactName, setNewContactName] = useState('');
  const [newContactPhone, setNewContactPhone] = useState('');
  const [fileSending, setFileSending] = useState(false);
  const [openingDocument, setOpeningDocument] = useState(null);
  const [documentStage, setDocumentStage] = useState('Descargando documento...');
  const [notificationPrefs, setNotificationPrefs] = useState(() => storedValue('hmaNotificationPreferences', { notifications: false, previews: false }));
  const [showPreferences, setShowPreferences] = useState(false);
  const [readThrough, setReadThrough] = useState(() => storedValue(`hmaReadThrough:${API}`, {}));
  const [messagesLoaded, setMessagesLoaded] = useState(false);
  const notificationSeen = useRef(null);
  const [notesState, setNotesState] = useState({});
  const [notesSaving, setNotesSaving] = useState(false);
  const [toolNotice, setToolNotice] = useState('');
  const [threadSearch, setThreadSearch] = useState('');
  const selectionCleared = useRef(false);
  const unread = useMemo(() => unreadCounts(messages, readThrough), [messages, readThrough]);
  const [view, setView] = useState('chats');
  const [outreachTab, setOutreachTab] = useState('review');
  const [outreachResults, setOutreachResults] = useState([]);
  const [outreachLoaded, setOutreachLoaded] = useState(false);
  const [outreachLoading, setOutreachLoading] = useState(false);
  const [outreachError, setOutreachError] = useState('');
  const [outreachBusy, setOutreachBusy] = useState('');
  const [rejectTarget, setRejectTarget] = useState(null);
  const [rejectNote, setRejectNote] = useState('');
  const [expandedOutreach, setExpandedOutreach] = useState(null);
  const selectedChatIdRef = useRef(chatId);
  const reviewedInboundRef = useRef(null);
  const draftRevisionRef = useRef(0);
  const sendBusyRef = useRef(false);
  const refreshBusyRef = useRef(false);
  const [profileState, setProfileState] = useState({});
  const customerProfile = profileState.chatId === chatId ? profileState.profile : null;
  const contactBlocked = customerProfile?.do_not_contact || customerProfile?.outreach?.outreach_status === 'OPTED_OUT';

  useEffect(() => {
    let cancelled = false;
    window.hmaDesktop?.getPreferences().then((preferences) => {
      if (cancelled || !preferences) return;
      if (!preferenceTouched.current) {
        if (preferences.initialized === false) window.hmaDesktop.savePreferences({ language: getSavedLanguage() }).catch(() => {});
        else { setLanguage(preferences.language); saveLanguage(preferences.language); }
      }
      setNotificationPrefs({ notifications: preferences.notifications, previews: preferences.previews });
    }).catch(() => {});
    return () => { cancelled = true; };
  }, []);

  useEffect(() => window.hmaDocuments?.onState?.(({ messageId }) => {
    if (messageId === openingDocument) setDocumentStage('Abriendo...');
  }), [openingDocument]);

  useEffect(() => {
    const controller = new AbortController();
    setNotesState({ chatId, loading: true });
    setToolNotice(''); setThreadSearch('');
    if (chatId && backendOk) fetch(`${API}/customer-notes?chat_id=${encodeURIComponent(chatId)}`,
      { signal: controller.signal }).then(async (response) => {
      const data = await response.json();
      if (!controller.signal.aborted) setNotesState({ chatId, text: data.notes || '', error: !response.ok });
    }).catch(() => { if (!controller.signal.aborted) setNotesState({ chatId, error: true }); });
    return () => controller.abort();
  }, [chatId, backendOk]);

  useEffect(() => {
    if (!messagesLoaded) return;
    const ids = new Set(messages.map(message => message.id));
    const previous = notificationSeen.current;
    notificationSeen.current = ids;
    if (!previous || !notificationPrefs.notifications) return;
    for (const message of messages.filter(item => item.direction === 'inbound' && !previous.has(item.id)).slice(0, 5)) {
      window.hmaDesktop?.notifyIncoming({ messageId: message.id,
        preview: notificationPrefs.previews ? `${message.chat_name || ''}: ${message.message || ''}` : '' }).catch(() => {});
    }
  }, [messages, messagesLoaded, notificationPrefs]);

  useEffect(() => {
    function markVisibleRead() {
      if (!chatId || view !== 'chats' || document.hidden || !document.hasFocus()) return;
      const maximum = Math.max(0, ...messages.filter(item => item.chat_id === chatId && item.direction === 'inbound').map(item => item.id));
      setReadThrough(previous => {
        if (Number(previous[chatId] || 0) >= maximum) return previous;
        const next = Object.fromEntries([...Object.entries(previous), [chatId, maximum]].slice(-2000));
        try { localStorage.setItem(`hmaReadThrough:${API}`, JSON.stringify(next)); } catch { /* usable without storage */ }
        return next;
      });
    }
    markVisibleRead();
    window.addEventListener('focus', markVisibleRead);
    document.addEventListener('visibilitychange', markVisibleRead);
    return () => { window.removeEventListener('focus', markVisibleRead); document.removeEventListener('visibilitychange', markVisibleRead); };
  }, [messages, chatId, view]);

  async function updateNotificationPreferences(patch) {
    const next = { ...notificationPrefs, ...patch };
    setNotificationPrefs(next);
    try {
      localStorage.setItem('hmaNotificationPreferences', JSON.stringify(next));
      if (window.hmaDesktop && !(await window.hmaDesktop.savePreferences(next))) throw new Error();
    } catch { setToolNotice('No se pudieron guardar las preferencias.'); }
  }

  async function saveCustomerNotes() {
    const target = chatId;
    setNotesSaving(true);
    try {
      const response = await fetch(`${API}/customer-notes`, { method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ chat_id: target, notes: notesState.text || '' }) });
      if (!response.ok) throw new Error();
      if (selectedChatIdRef.current === target) setToolNotice('Notas guardadas.');
    } catch { if (selectedChatIdRef.current === target) setToolNotice('No se pudieron guardar las notas.'); }
    finally { setNotesSaving(false); }
  }

  async function copyResponse() {
    try {
      if (window.hmaDesktop) { if (!(await window.hmaDesktop.copyResponse(draft))) throw new Error(); }
      else await navigator.clipboard.writeText(draft);
      setToolNotice('Respuesta copiada.');
    } catch { setToolNotice('No se pudo copiar la respuesta.'); }
  }

  useEffect(() => {
    document.documentElement.lang = language === 'pt' ? 'pt-BR' : language;
  }, [language]);

  useEffect(() => {
    if (!chatId || !backendOk) return undefined;
    let cancelled = false;
    let timer;
    const controller = new AbortController();
    async function loadProfile() {
      try {
        const response = await fetch(`${API}/customer-profile?chat_id=${encodeURIComponent(chatId)}`,
          { signal: AbortSignal.any([controller.signal, AbortSignal.timeout(10000)]) });
        const data = await response.json();
        if (!response.ok || !data.ok) throw new Error('profile_unavailable');
        if (!cancelled) setProfileState({ chatId, profile: data.profile });
      } catch {
        if (!cancelled) setProfileState({ chatId, error: true });
      } finally {
        if (!cancelled) timer = setTimeout(loadProfile, 10000);
      }
    }
    setProfileState({ chatId, loading: true });
    loadProfile();
    return () => { cancelled = true; clearTimeout(timer); controller.abort(); };
  }, [chatId, backendOk]);

  const [topic, setTopic] = useState('otro');
  const [label, setLabel] = useState('info');
  const [keywords, setKeywords] = useState('general');
  const [responseWeight, setResponseWeight] = useState('3');

  const BURST_WINDOW_MS = 40 * 1000;

  const normalizedMessages = useMemo(() => {
    return messages.map((m) => ({ ...m, _ts: timestampMs(m.timestamp) }));
  }, [messages]);

  const uiMessages = useMemo(() => {
    // Meta response linkage is authoritative. An unknown/failed outbound must
    // never make unrelated incoming messages appear answered.
    if (isMeta) return normalizedMessages.map((m) => ({ ...m, effective_status: m.status }));
    const lastOutboundByChat = new Map();
    for (const m of normalizedMessages) {
      if (m.direction === 'outbound') {
        const prev = lastOutboundByChat.get(m.chat_id) || 0;
        if (m._ts > prev) lastOutboundByChat.set(m.chat_id, m._ts);
      }
    }

    return normalizedMessages.map((m) => {
      const lastOutboundTs = lastOutboundByChat.get(m.chat_id) || 0;
      const effectiveStatus =
        m.direction === 'inbound' && m.status === 'pending' && lastOutboundTs >= m._ts
          ? 'sent'
          : m.status;
      return { ...m, effective_status: effectiveStatus };
    });
  }, [normalizedMessages, isMeta]);

  const chats = useMemo(() => {
    const map = new Map();

    for (const c of bridgeChats || []) {
      if (!c?.chat_id || isIgnoredChatId(c.chat_id, c.chat_name)) continue;

      const lastTs = Number(c.last_ts || timestampMs(c.last_time) || 0);
      const timeLabel = lastTs
        ? new Date(lastTs).toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit' })
        : '';

      map.set(c.chat_id, {
        chat_id: c.chat_id,
        chat_name: c.chat_name,
        last_message: c.last_message || '',
        last_time: c.last_time || '',
        last_time_label: timeLabel,
        last_ts: lastTs,
        unread: Number(c.unread || 0),
        is_group: Boolean(c.is_group || isGroupChatId(c.chat_id)),
        source: c.source || 'whatsapp_web',
        _matchedFilter: filter === 'all' || filter === 'unread',
      });
    }

    for (const contact of localContacts || []) {
      const c = normalizeContactAsChat(contact);
      if (c.chat_id && !isIgnoredChatId(c.chat_id, c.chat_name) && !map.has(c.chat_id)) map.set(c.chat_id, c);
    }

    for (const m of uiMessages) {
      if (isIgnoredChatId(m.chat_id, m.chat_name)) continue;
      if (!m.message?.trim()) continue;
      const acceptedOutbound = m.direction === 'outbound' && m.status === 'accepted';
      if (filter !== 'all' && filter !== 'unread' && m.effective_status !== filter && !(filter === 'sent' && acceptedOutbound)) continue;

      const timeLabel = m._ts
        ? new Date(m._ts).toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit' })
        : '';

      if (!map.has(m.chat_id)) {
        map.set(m.chat_id, {
          chat_id: m.chat_id,
          chat_name: m.chat_name,
          last_message: m.message,
          last_time: m.timestamp,
          last_time_label: timeLabel,
          last_ts: m._ts,
          unread: m.direction === 'inbound' && m.effective_status === 'pending' ? 1 : 0,
          is_group: isGroupChatId(m.chat_id),
          source: 'local_db',
          _matchedFilter: true,
        });
      } else {
        const c = map.get(m.chat_id);
        c._matchedFilter = true;
        if (m.chat_name && (!c.chat_name || c.chat_name === c.chat_id)) c.chat_name = m.chat_name;
        if (m.direction === 'inbound' && m.effective_status === 'pending') c.unread += 1;
        if (m._ts > Number(c.last_ts || 0)) {
          c.last_message = m.message;
          c.last_time = m.timestamp;
          c.last_ts = m._ts;
          c.last_time_label = timeLabel;
          c.source = 'local_db';
        }
      }
    }

    const query = chatSearch.trim().toLowerCase();

    return [...map.values()]
      .filter((c) => c._matchedFilter)
      .map(c => ({ ...c, unread: unread[c.chat_id] || 0 }))
      .filter(c => filter !== 'unread' || c.unread > 0)
      .filter((c) => {
        if (!query) return true;
        const haystack = [
          c.chat_id,
          c.chat_name,
          extractChatHandle(c.chat_id),
          c.last_message,
          c.is_group ? 'grupo' : '',
        ].join(' ').toLowerCase();
        return haystack.includes(query) || uiMessages.some(message => message.chat_id === c.chat_id && String(message.message || '').toLowerCase().includes(query));
      })
      .sort((a, b) => Number(b.last_ts || 0) - Number(a.last_ts || 0));
  }, [uiMessages, filter, bridgeChats, chatSearch, localContacts, unread]);

  const selectedMessages = useMemo(() => {
    const combined = new Map();

    function addMessage(m) {
      if (!m || isIgnoredChatId(m.chat_id, m.chat_name) || m.chat_id !== chatId || !String(m.message || '').trim()) return;

      const key = String(
        m.whatsapp_message_id ||
        m.message_id ||
        `${m.direction || ''}|${m.timestamp || ''}|${m.message || ''}`
      );

      const sourceName = String(m.source || '');
      const isHistorical = sourceName.includes('history');
      const normalized = {
        ...m,
        source: sourceName || 'local_db',
        _ts: timestampMs(m.timestamp),
        effective_status: m.effective_status || (
          m.direction === 'inbound' && isHistorical ? 'sent' : (m.status || 'sent')
        ),
      };

      const existing = combined.get(key);
      if (!existing) {
        combined.set(key, normalized);
        return;
      }

      // Prefer local DB rows because they include pending/sent state used by the AI panel.
      const existingIsBridge = String(existing.source || '').includes('history')
        || String(existing.source || '').startsWith('upsert_')
        || existing.source === 'live';
      const normalizedIsBridge = String(normalized.source || '').includes('history')
        || String(normalized.source || '').startsWith('upsert_')
        || normalized.source === 'live';
      if (existingIsBridge && !normalizedIsBridge) {
        combined.set(key, normalized);
      }
    }

    for (const m of historyByChat[chatId] || []) addMessage(m);
    for (const m of uiMessages || []) addMessage(m);

    return [...combined.values()].sort((a, b) => timestampMs(a.timestamp) - timestampMs(b.timestamp));
  }, [uiMessages, historyByChat, chatId]);

  const latestInbound = useMemo(() => {
    const inbound = selectedMessages.filter((m) => m.direction !== 'outbound' && m.message_type !== 'document');
    return inbound[inbound.length - 1];
  }, [selectedMessages]);

  const pendingInbounds = useMemo(
    () => selectedMessages.filter((m) => m.direction !== 'outbound' && m.message_type !== 'document' && m.effective_status === 'pending'),
    [selectedMessages]
  );

  const selectedPending = useMemo(() => {
    if (!pendingInbounds.length) return latestInbound || null;
    const explicit = pendingInbounds.find((m) => m.id === selectedPendingId);
    return explicit || pendingInbounds[pendingInbounds.length - 1];
  }, [pendingInbounds, selectedPendingId, latestInbound]);

  useEffect(() => {
    reviewedInboundRef.current = selectedPending?.id;
  }, [selectedPending?.id]);

  const selectedChat = useMemo(
    () => chats.find((c) => c.chat_id === chatId) || messages.find((m) => m.chat_id === chatId)
      || bridgeChats.find((c) => c.chat_id === chatId) || localContacts.map(normalizeContactAsChat).find((c) => c.chat_id === chatId) || null,
    [chats, messages, bridgeChats, localContacts, chatId]
  );

  const isSelectedGroup = useMemo(
    () => isGroupChatId(selectedChat?.chat_id || chatId),
    [selectedChat, chatId]
  );

  const aiStatusText = useMemo(
    () => getAiStatusText(backendOk, remoteAiOk, aiProvider),
    [backendOk, remoteAiOk, aiProvider]
  );

  // Every chat the app knows about, ignoring the sidebar filter and search.
  const chatNameById = useMemo(() => {
    const names = new Map();
    for (const c of bridgeChats || []) names.set(c.chat_id, c.chat_name);
    for (const contact of localContacts || []) {
      const c = normalizeContactAsChat(contact);
      if (c.chat_id && !names.has(c.chat_id)) names.set(c.chat_id, c.chat_name);
    }
    for (const m of messages || []) {
      if (!m.chat_id || !String(m.message || '').trim()) continue;
      if (!names.has(m.chat_id) || (m.chat_name && names.get(m.chat_id) === m.chat_id)) {
        names.set(m.chat_id, m.chat_name || m.chat_id);
      }
    }
    return names;
  }, [bridgeChats, localContacts, messages]);

  const approvedOutreach = useMemo(
    () => outreachResults.find((r) => r.chat_id === chatId && r.is_candidate && r.operator_approved) || null,
    [outreachResults, chatId]
  );

  const outreachByTab = useMemo(() => {
    const groups = { review: [], approved: [], contacted: [], ineligible: [] };
    for (const result of outreachResults) groups[outreachGroup(result)].push(result);
    return groups;
  }, [outreachResults]);

  useEffect(() => {
    if (!messagesLoaded) return;
    if (!chatId && selectionCleared.current) return;
    const exists = [...messages, ...bridgeChats, ...localContacts].some((c) => c.chat_id === chatId);
    if (exists) return;
    if (chats.length === 0) { setChatId(''); localStorage.removeItem('selectedChatId'); return; }
    if (!chatId || !exists) {
      setChatId(chats[0].chat_id);
      localStorage.setItem('selectedChatId', chats[0].chat_id);
    }
  }, [chats, chatId, messagesLoaded, messages, bridgeChats, localContacts]);

  useEffect(() => {
    selectedChatIdRef.current = chatId;
    draftRevisionRef.current += 1;
  }, [chatId]);

  useEffect(() => {
    setDraft('');
    setSuggestion('');
    setRecentSuggestions([]);
    setDraftDirty(false);
    setLastAutoForId(null);
    setSelectedPendingId(null);
    setLastLearningResult(null);
  }, [chatId]);

  useEffect(() => {
    setRecentSuggestions([]);
  }, [latestInbound?.id]);

  useEffect(() => {
    if (!pendingInbounds.length) {
      setSelectedPendingId(null);
      return;
    }
    if (!selectedPendingId || !pendingInbounds.some((m) => m.id === selectedPendingId)) {
      setSelectedPendingId(pendingInbounds[pendingInbounds.length - 1].id);
    }
  }, [pendingInbounds, selectedPendingId]);

  function buildQuestionBundle(anchor) {
    if (!anchor) return { text: '', ids: [] };
    const anchorTs = timestampMs(anchor.timestamp);
    const candidates = pendingInbounds.filter((m) => {
      const delta = Math.abs(timestampMs(m.timestamp) - anchorTs);
      return delta <= BURST_WINDOW_MS;
    });
    const ordered = [...candidates].sort((a, b) => timestampMs(a.timestamp) - timestampMs(b.timestamp));
    const ids = ordered.map((m) => m.id);
    if (ordered.length <= 1) {
      return { text: String(anchor.message || ''), ids: [anchor.id] };
    }

    const lines = ordered.map((m, idx) => `${idx + 1}. ${String(m.message || '').trim()}`);
    return {
      text: `Cliente envio varios mensajes seguidos. Responde cubriendo todos:\n${lines.join('\n')}`,
      ids,
    };
  }

  function trackSuggestion(text) {
    const normalized = String(text || '').trim();
    if (!normalized) return;
    setRecentSuggestions((prev) => {
      const next = [...prev, normalized];
      return next.slice(-NO_REPEAT_WINDOW);
    });
  }

  async function refresh() {
    if (refreshBusyRef.current) return;
    refreshBusyRef.current = true;
    const timeout = 15000;
    const bridgeSignal = AbortSignal.timeout(2000);
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), timeout);

    try {
      const [backendRes, bridgeRes, messagesRes, metricsRes, contactsRes, bridgeChatsRes] = await Promise.allSettled([
        fetch(`${API}/health`, { signal: controller.signal })
          .then((r) => (r.ok ? r.json() : Promise.reject(`Health: HTTP ${r.status}`))),
        (whatsappProvider !== 'baileys' ? Promise.resolve({ ok: false, ready: false })
          : fetch(`${BRIDGE}/status`, { signal: bridgeSignal })
          .then((r) => (r.ok ? r.json() : Promise.reject(`Status: HTTP ${r.status}`)))),
        fetch(`${API}/messages`, { signal: controller.signal })
          .then((r) => (r.ok ? r.json() : Promise.reject(`Messages: HTTP ${r.status}`))),
        fetch(`${API}/metrics`, { signal: controller.signal })
          .then((r) => (r.ok ? r.json() : Promise.reject(`Metrics: HTTP ${r.status}`))),
        fetch(`${API}/contacts`, { signal: controller.signal })
          .then((r) => (r.ok ? r.json() : Promise.reject(`Contacts: HTTP ${r.status}`))),
        (whatsappProvider !== 'baileys' ? Promise.resolve({ chats: [] })
          : fetch(`${BRIDGE}/chats?limit=500`, { signal: bridgeSignal })
          .then((r) => (r.ok ? r.json() : Promise.reject(`Bridge chats: HTTP ${r.status}`)))),
      ]);

      if (backendRes.status === 'fulfilled') {
        const health = backendRes.value || {};
        setSimulation(health.simulation === true);
        const provider = String(health.ai_provider || 'spark');
        const sparkReady =
          provider === 'spark' &&
          Boolean(health.rag_api_url_configured) &&
          (health.spark_model_available === true || health.spark_generation_allowed === true);
        setModelState(health.spark_model_status || (health.spark_model_available ? 'available' : 'unavailable'));
        setRagAvailable(health.rag_service_available === true || health.spark_model_available === true);

        const actualProvider = health.whatsapp_provider;
        const validProvider = ['meta', 'baileys'].includes(actualProvider);
        const mismatch = !validProvider ||
          Boolean(expectedProvider && expectedProvider !== actualProvider);

        setProviderMismatch(mismatch);

        setWhatsappProvider(
          mismatch ? 'unknown' : actualProvider
        );

        setMetaConfigured(!mismatch && health.meta_configured === true);
        setBackendOk(!mismatch && Boolean(health.ok));
        setAiProvider(provider);
        setRemoteAiOk(!mismatch && Boolean(health.ok) && sparkReady);
      } else {
        setBackendOk(false);
        setRemoteAiOk(false);
        setRagAvailable(false); setModelState('unavailable');
      }

      if (bridgeRes.status === 'fulfilled') {
        setBridgeOk(Boolean(bridgeRes.value?.ok));
        setBridgeReady(Boolean(bridgeRes.value?.ready));
        setQrAvailable(Boolean(bridgeRes.value?.qrAvailable));
        setQrUrl(
          bridgeRes.value?.qrAvailable
            ? (bridgeRes.value?.qrDataUrl || (bridgeRes.value?.qrUrl ? `${BRIDGE}${bridgeRes.value.qrUrl}` : ''))
            : ''
        );
      } else {
        setBridgeOk(false);
        setBridgeReady(false);
        setQrAvailable(false);
        setQrUrl('');
      }

      if (messagesRes.status === 'fulfilled' && Array.isArray(messagesRes.value?.messages)) {
        setMessagesLoaded(true);
        const newMessages = messagesRes.value.messages;
        setMessages((prev) => {
          if (areMessagesEquivalent(prev, newMessages)) return prev;

          if (window.__valentina_debug && newMessages.length !== prev.length) {
            console.log(`[VALENTINA] Messages updated: ${prev.length} -> ${newMessages.length}`);
          }
          return newMessages;
        });
      }

      if (metricsRes.status === 'fulfilled') {
        setMetrics(metricsRes.value?.metrics || null);
      }

      if (contactsRes.status === 'fulfilled' && Array.isArray(contactsRes.value?.contacts)) {
        setLocalContacts(contactsRes.value.contacts);
      }

      if (bridgeChatsRes.status === 'fulfilled' && Array.isArray(bridgeChatsRes.value?.chats)) {
        const nextChats = bridgeChatsRes.value.chats.filter(
          (chat) => chat?.chat_id && !isIgnoredChatId(chat.chat_id, chat.chat_name)
        );
        setBridgeChats(nextChats);
      }
    } finally {
      clearTimeout(timeoutId);
      refreshBusyRef.current = false;
    }
  }

  // Outreach results aren't part of the 3.5s polling; they reload on demand.
  async function loadOutreach() {
    setOutreachLoading(true);
    try {
      const response = await fetch(`${API}/outreach`, { signal: AbortSignal.timeout(15000) });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.ok) throw new Error(data.error || `HTTP ${response.status}`);
      const results = Array.isArray(data.results) ? data.results : [];
      setOutreachResults(results);
      rememberApprovals(results);
      setOutreachError('');
    } catch (err) {
      console.warn('Outreach load failed:', err.message);
      setOutreachError('No se pudieron cargar los candidatos de outreach.');
    } finally {
      setOutreachLoaded(true);
      setOutreachLoading(false);
    }
  }

  async function runOutreachAction(path, targetChatId, extra = {}) {
    setOutreachBusy(targetChatId);
    setOutreachError('');
    try {
      const response = await fetch(`${API}${path}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ chat_id: targetChatId, ...extra }),
        signal: AbortSignal.timeout(15000),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.ok) throw new Error(data.error || `HTTP ${response.status}`);
    } catch (err) {
      setOutreachError(OUTREACH_ERROR_TEXT[err.message] || `No se pudo guardar: ${err.message}`);
    } finally {
      setOutreachBusy('');
      await loadOutreach();
    }
  }

  function rejectOutreach(targetChatId) {
    setRejectNote('');
    setRejectTarget(targetChatId);
  }

  function confirmRejectOutreach() {
    const targetChatId = rejectTarget;
    setRejectTarget(null);
    runOutreachAction('/outreach/reject', targetChatId, { note: rejectNote.trim() });
  }

  function openOutreachChat(targetChatId) {
    if (!chatNameById.has(targetChatId)) {
      setOutreachError('Este cliente todavía no tiene un chat disponible.');
      return;
    }
    setFilter('all');
    setChatSearch('');
    setChatId(targetChatId);
    localStorage.setItem('selectedChatId', targetChatId);
    setView('chats');
  }

  // Saved per chat so a reload doesn't clear it.
  function outreachLockKey(targetChatId) {
    return `hma-outreach-lock:${API}:${targetChatId}`;
  }

  function readOutreachLock(targetChatId) {
    try {
      return JSON.parse(localStorage.getItem(outreachLockKey(targetChatId)) || 'null');
    } catch {
      return null;
    }
  }

  function saveOutreachLock(targetChatId, lock) {
    if (lock) localStorage.setItem(outreachLockKey(targetChatId), JSON.stringify(lock));
    else localStorage.removeItem(outreachLockKey(targetChatId));
  }

  function rememberApprovals(results) {
    for (const result of results) {
      if (!result.is_candidate || !result.operator_approved || !result.approved_at) continue;
      const lock = readOutreachLock(result.chat_id);
      if (lock?.since !== result.approved_at && !lock?.pendingRecord) {
        saveOutreachLock(result.chat_id, { since: result.approved_at });
      }
    }
  }

  function needsOutreachCheck(targetChatId) {
    if (readOutreachLock(targetChatId)) return true;
    const cached = outreachResults.find((result) => result.chat_id === targetChatId);
    if (!cached) return false;
    if (cached.operator_approved) return true;
    const sentAt = outreachTime(cached.last_outreach_sent_at);
    const inboundAt = outreachTime(cached.last_inbound_at);
    return sentAt !== null && (inboundAt === null || inboundAt < sentAt);
  }

  // Returns 'outreach', 'follow_up' or 'regular', or throws when the send
  // has to be blocked.
  async function checkOutreachSend(targetChatId) {
    if (!needsOutreachCheck(targetChatId)) return { action: 'regular' };

    const response = await fetch(`${API}/outreach`, {
      cache: 'no-store',
      signal: AbortSignal.timeout(15000),
    }).catch(() => null);
    const data = await response?.json().catch(() => ({}));

    if (!response?.ok || !data?.ok || !Array.isArray(data.results)) {
      throw new Error('outreach_validation_failed');
    }

    setOutreachResults(data.results);
    rememberApprovals(data.results);

    const current = data.results.find((result) => result.chat_id === targetChatId);
    let lock = readOutreachLock(targetChatId);
    let decision = outreachSendDecision(current, lock, Date.now());

    if (decision.action === 'record_first') {
      if (!(await recordOutreachSent(targetChatId))) throw new Error('outreach_record_pending');
      lock = { ...lock, pendingRecord: false };
      saveOutreachLock(targetChatId, lock);
      decision = outreachSendDecision({ ...current, operator_approved: false }, lock, Date.now());
    }

    if (decision.action === 'blocked') throw new Error(decision.reason);
    if (decision.release) saveOutreachLock(targetChatId, null);
    return { action: decision.action, approvedAt: current?.approved_at };
  }

  // The local backend checks outreach itself and records the attempt before
  // sending, so the UI only saves the send time for the follow-up window.
  async function rememberOutreachSent(targetChatId, approvedAt, serverAction) {
    if (serverAction === 'outreach') {
      saveOutreachLock(targetChatId, { since: approvedAt, sentAt: Date.now() });
    }
    await loadOutreach();
    return true;
  }

  async function finishOutreachSend(targetChatId, approvedAt) {
    // Saved before recording, so a failed or interrupted record isn't lost.
    const lock = { since: approvedAt, sentAt: Date.now(), pendingRecord: true };
    saveOutreachLock(targetChatId, lock);
    const recorded = await recordOutreachSent(targetChatId);
    if (recorded) saveOutreachLock(targetChatId, { ...lock, pendingRecord: false });
    return recorded;
  }

  async function recordOutreachSent(targetChatId) {
    try {
      const response = await fetch(`${API}/outreach/sent`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ chat_id: targetChatId }),
        signal: AbortSignal.timeout(15000),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.ok) throw new Error(data.error || `HTTP ${response.status}`);
      return true;
    } catch (err) {
      console.warn('Outreach send could not be recorded:', err.message);
      return false;
    } finally {
      await loadOutreach();
    }
  }

  useEffect(() => {
    loadOutreach();
  }, []);

  useEffect(() => {
    refresh();

    console.log('[Valentina] Frontend initialized - polling every 3.5s');

    window.__valentina = { debug: true };
    console.log('[Valentina] Debug tools available: window.__valentina');

    const id = setInterval(refresh, 3500);
    return () => clearInterval(id);
  }, [whatsappProvider]);

  useEffect(() => {
    if (isMeta || !bridgeReady || !chatId) return undefined;

    let cancelled = false;
    const controller = new AbortController();

    async function loadHistory() {
      setLoadingHistory(true);
      try {
        const response = await fetch(
          `${BRIDGE}/chats/${encodeURIComponent(chatId)}/messages?limit=250`,
          { signal: controller.signal }
        );
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const data = await response.json();
        if (cancelled) return;

        const nextMessages = Array.isArray(data.messages)
          ? data.messages
              .filter((message) => String(message?.message || '').trim())
              .map((message) => ({
                ...message,
                source: String(message.source || '').includes('history')
                  ? 'whatsapp_history'
                  : (message.source || 'whatsapp_bridge'),
              }))
          : [];

        setHistoryByChat((prev) => ({
          ...prev,
          [chatId]: nextMessages,
        }));
      } catch (err) {
        if (err.name !== 'AbortError') {
          console.warn('Bridge history load failed:', err.message);
        }
      } finally {
        if (!cancelled) setLoadingHistory(false);
      }
    }

    loadHistory();
    const id = setInterval(loadHistory, 3500);

    return () => {
      cancelled = true;
      clearInterval(id);
      controller.abort();
    };
  }, [isMeta, bridgeReady, chatId]);

  useEffect(() => {
    const query = chatSearch.trim();
    if (isMeta || !bridgeReady || query.length < 2) {
      setContactResults([]);
      setContactSearching(false);
      return;
    }

    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 12000);
    const timer = setTimeout(async () => {
      setContactSearching(true);
      try {
        const response = await fetch(`${BRIDGE}/debug-contacts?q=${encodeURIComponent(query)}&limit=25`, {
          signal: controller.signal,
        });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const data = await response.json();
        setContactResults(Array.isArray(data.contacts) ? data.contacts : []);
      } catch (err) {
        console.warn('Contact search failed:', err.message);
        setContactResults([]);
      } finally {
        clearTimeout(timeoutId);
        setContactSearching(false);
      }
    }, 450);

    return () => {
      clearTimeout(timer);
      clearTimeout(timeoutId);
      controller.abort();
    };
  }, [isMeta, bridgeReady, chatSearch]);

  useEffect(() => {
    window.__valentina = {
      ...(window.__valentina || {}),
      getState: () => ({
        chatsCount: chats.length,
        messagesCount: messages.length,
        selectedChatId: chatId,
        selectedMessagesCount: selectedMessages.length,
        bridgeReady,
        backendOk,
        remoteAiOk,
        aiProvider,
        qrAvailable,
        bridgeChatsCount: bridgeChats.length,
        loadingHistory,
      }),
      getChats: () => chats,
      getMessages: () => messages,
      getSelectedMessages: () => selectedMessages,
      getBridgeChats: () => bridgeChats,
      getChatId: () => chatId,
    };
  }, [chats, messages, selectedMessages, bridgeChats, chatId, bridgeReady, backendOk, remoteAiOk, aiProvider, qrAvailable, loadingHistory]);

  async function requestSuggestion() {
    if (!selectedPending || loadingSuggestion || !remoteAiOk ||
        !outreachLoaded || approvedOutreach) return;
    const hasPrevious = Boolean((lastSuggestion || suggestion || draft || '').trim());
    const mode = hasPrevious ? 'alternate' : 'default';
    const bundle = buildQuestionBundle(selectedPending);
    const requestedChat = chatId;
    const revision = draftRevisionRef.current;
    setLoadingSuggestion(true);
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 20000);
    try {
      const response = await fetch(`${API}/generate-response`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          question: bundle.text,
          chat_id: chatId,
          mode,
          previous_response: hasPrevious ? (lastSuggestion || suggestion || draft) : '',
          recent_responses: recentSuggestions,
        }),
        signal: controller.signal,
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const data = await response.json();
      const text = String(data.response || '').trim();
      if (selectedChatIdRef.current !== requestedChat || draftRevisionRef.current !== revision
          || reviewedInboundRef.current !== selectedPending.id) return;
        if (
          data.ok === false ||
          !text ||
          text.startsWith('No se pudo generar la respuesta')
        ) {
          throw new Error('Spark AI generation unavailable');
        }
      setSuggestion(text);
      setDraft(text);
      setDraftDirty(false);
      setLastSuggestion(text);
      trackSuggestion(text);
      setLastAutoForId(selectedPending.id);
    } catch (err) {
      console.error('Failed to generate suggestion:', err.message);
      setSendNoticeType('error');
      setSendNotice('No se pudo generar respuesta. Revisa Spark AI.');
      setTimeout(() => setSendNotice(''), 3000);
    } finally {
      clearTimeout(timeoutId);
      setLoadingSuggestion(false);
    }
  }

  useEffect(() => {
    if (!selectedPending || loadingSuggestion || !remoteAiOk) return;
    if (selectedPending.id === lastAutoForId) return;
    if (pendingInbounds.length !== 1) return;
    // Outreach messages are written by the operator, so no automatic draft.
    if (!outreachLoaded || approvedOutreach) return;

    const bundle = buildQuestionBundle(selectedPending);

    const requestedChat = chatId;
    const revision = draftRevisionRef.current;

    (async () => {
      setLoadingSuggestion(true);
      const controller = new AbortController();
      const timeoutId = setTimeout(() => controller.abort(), 20000);
      try {
        const response = await fetch(`${API}/generate-response`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            question: bundle.text,
            chat_id: chatId,
            mode: 'default',
            recent_responses: recentSuggestions,
          }),
          signal: controller.signal,
        });
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        const data = await response.json();

        const text = String(data.response || '').trim();
        if (selectedChatIdRef.current !== requestedChat || draftRevisionRef.current !== revision
            || reviewedInboundRef.current !== selectedPending.id) return;
        if (
          data.ok === false ||
          !text ||
          text.startsWith('No se pudo generar la respuesta')
        ) {
          throw new Error('Spark AI generation unavailable');
        }
        setSuggestion(text);
        if (!draftDirty || !draft.trim()) {
          setDraft(text);
          setDraftDirty(false);
        }
        setLastSuggestion(text);
        trackSuggestion(text);
        setLastAutoForId(selectedPending.id);
      } catch (err) {
        console.warn('Auto-suggestion failed:', err.message);
        setLastAutoForId(selectedPending.id);
        setSendNoticeType('error');
        setSendNotice('No se pudo generar respuesta. Revisa Spark AI.');
      } finally {
        clearTimeout(timeoutId);
        setLoadingSuggestion(false);
      }
    })();
  }, [selectedPending, pendingInbounds.length, chatId, draftDirty, draft, lastAutoForId, loadingSuggestion, recentSuggestions, remoteAiOk, outreachLoaded, approvedOutreach]);

  async function saveLearningFromSend(answerText) {
    if (!selectedPending || !String(answerText || '').trim()) return null;

    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 10000);

    try {
      const response = await fetch(`${API}/feedback`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          approved: true,
          chat_id: chatId,
          message_id: selectedPending.id,
          question: String(selectedPending.message || ''),
          ai_draft: String(suggestion || ''),
          answer: String(answerText || '').trim(),
          note: 'auto_from_send',
          topic: topic || 'otro',
          label: label || 'info',
          keywords: String(keywords || 'general').split(',').map((k) => k.trim()).filter(Boolean),
          response_weight: Number(responseWeight || 3),
        }),
        signal: controller.signal,
      });

      if (!response.ok) {
        console.warn(`Feedback request failed: HTTP ${response.status}`);
        return { ok: false, error: `HTTP ${response.status}` };
      }

      return await response.json();
    } catch (err) {
      console.warn('Failed to save feedback:', err.message);
      return { ok: false, error: err.message };
    } finally {
      clearTimeout(timeoutId);
    }
  }

  function postWhatsAppMessage(options) {
    return fetch(`${API}/send-whatsapp`, options);
  }

  async function sendMetaReply(chatId, text, chat, bundle, signal) {
    const key = `hma-meta-request:${API}:${chatId}`;
    const saved = JSON.parse(localStorage.getItem(key) || 'null');

    const digest = await crypto.subtle.digest(
      'SHA-256',
      new TextEncoder().encode(text)
    );

    const fingerprint = Array.from(
      new Uint8Array(digest),
      byte => byte.toString(16).padStart(2, '0')
    ).join('');

    if (saved && saved.fingerprint !== fingerprint) {
      throw new Error('meta_previous_request_unresolved');
    }

    const requestId = saved?.requestId || Array.from(
      crypto.getRandomValues(new Uint8Array(16)),
      byte => byte.toString(16).padStart(2, '0')
    ).join('');

    localStorage.setItem(key, JSON.stringify({
      requestId,
      fingerprint,
    }));

    const response = await postWhatsAppMessage({
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        chat_id: chatId,
        chat_name: chat?.chat_name || chatId,
        message: text,
        request_id: requestId,
        responded_message_ids: bundle.ids,
        learning: selectedPending ? {
          ai_draft: suggestion, topic, label,
          keywords: keywords.split(',').map((word) => word.trim()).filter(Boolean),
          response_weight: Number(responseWeight || 3),
        } : undefined,
      }),
      signal,
    });

    const data = await response.json().catch(() => ({}));

    if (!response.ok || !data.ok) {
      const code = data.error || `HTTP ${response.status}`;

      if ([
        'meta_customer_opted_out',
        'meta_customer_unknown',
        'meta_customer_identity_conflict',
        'meta_template_required',
        'meta_no_inbound_history',
        'meta_not_configured',
        'meta_invalid_message',
        'meta_invalid_recipient',
        'outreach_approval_expired',
        'outreach_awaiting_reply',
        'outreach_customer_opted_out',
        'outreach_check_failed',
      ].includes(code) && !saved) {
        localStorage.removeItem(key);
      }

      throw new Error(code);
    }

    if (data.delivery_status !== 'accepted') {
      throw new Error('meta_request_uncertain');
    }

    localStorage.removeItem(key);
    return data;
  }

  async function sendMessage() {
    const text = draft.trim();
    if (!text || !chatId || sendBusyRef.current || !backendOk || providerMismatch || contactBlocked) return;
    sendBusyRef.current = true;
    draftRevisionRef.current += 1;
    const sendingRevision = draftRevisionRef.current;
    setSendState('sending');
    setSendNotice('');
    setLastLearningResult(null);
    const chat = chats.find((c) => c.chat_id === chatId);
    const bundle = buildQuestionBundle(selectedPending);
    const controller = new AbortController();
    // Meta transport can take 20s, followed by bounded 5s learning and DB work.
    const timeoutId = setTimeout(() => controller.abort(), isMeta ? 45000 : 25000);
    let bookkeepingWarning = false;
    let serverOutreach = null;
    const sendChatId = chatId;

    try {
      const outreach = await checkOutreachSend(sendChatId);
      const outreachTarget = outreach.action === 'outreach' ? sendChatId : null;
      const partOfOutreach = outreach.action !== 'regular';

      if (isMeta) {
        if (!backendOk || !metaConfigured) {
          throw new Error('meta_not_configured');
        }

        if (outreachTarget) {
          throw new Error('meta_template_required');
        }

        const result = await sendMetaReply(
          chatId, text, chat, bundle, controller.signal
        );

        if (selectedChatIdRef.current !== chatId) return;
        setLastLearningResult(result.learning || null);

        if (draftRevisionRef.current === sendingRevision) {
          setDraft('');
          setDraftDirty(false);
        }
        setSendState('ok');
        setSendNoticeType(result.bookkeeping_warning || result.learning?.ok === false ? 'warn' : 'ok');
        setSendNotice(result.bookkeeping_warning
          ? 'Meta aceptó el mensaje, pero el registro está incompleto.'
          : result.learning?.ok === false
          ? 'Meta aceptó el mensaje, pero no se pudo completar el aprendizaje.'
          : 'Mensaje aceptado por Meta; entrega no confirmada.');

        await refresh();
        return;
      }

      if (backendMode === 'remote') {
        const bridgeResponse = await fetch(`${BRIDGE}/send`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            to: chatId,
            text,
          }),
          signal: controller.signal,
        });

        const bridgeData = await bridgeResponse.json().catch(() => ({}));

        if (!bridgeResponse.ok || !bridgeData.ok) {
          throw new Error(bridgeData.error || `HTTP ${bridgeResponse.status}`);
        }

        const whatsappMessageId = String(
          bridgeData.message_id || bridgeData.id || ''
        ).trim();

        if (!whatsappMessageId) {
          console.warn('WhatsApp send succeeded but bridge returned no message ID.');
          bookkeepingWarning = true;
        } else {
          try {
            const confirmResponse = await fetch(`${API}/confirm-whatsapp-send`, {
              method: 'POST',
              headers: { 'Content-Type': 'application/json' },
              body: JSON.stringify({
                chat_id: chatId,
                whatsapp_message_id: whatsappMessageId,
                responded_message_ids: bundle.ids,
              }),
            });

            const confirmData = await confirmResponse.json().catch(() => ({}));

            if (!confirmResponse.ok || !confirmData.ok) {
              bookkeepingWarning = true;
              console.warn(
                'Remote send bookkeeping failed:',
                confirmData.error || `HTTP ${confirmResponse.status}`,
              );
            }
          } catch (err) {
            bookkeepingWarning = true;
            console.warn('Remote send bookkeeping failed:', err.message);
          }
        }
      } else {
        const response = await postWhatsAppMessage({
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            chat_id: chatId,
            chat_name: chat?.chat_name || 'Chat',
            sender_name: 'Valentina',
            message: text,
            responded_message_ids: bundle.ids,
          }),
          signal: controller.signal,
        });

        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
        serverOutreach = data.outreach;
      }

      // An outreach message isn't a reply to the customer's last message,
      // so it counts as the outreach attempt instead of learning feedback.
      const outreachRecorded = !outreachTarget ? true
        : backendMode === 'remote'
          ? await finishOutreachSend(outreachTarget, outreach.approvedAt)
          : await rememberOutreachSent(outreachTarget, outreach.approvedAt, serverOutreach);
      const learningResult = partOfOutreach ? null : await saveLearningFromSend(text);
      setLastLearningResult(learningResult);

      setDraft('');
      setDraftDirty(false);
      setSendState('ok');

      if (!outreachRecorded) {
        setSendNoticeType('warn');
        setSendNotice('Mensaje enviado, pero no se pudo registrar el intento de outreach.');
      } else if (bookkeepingWarning) {
        setSendNoticeType('warn');
        setSendNotice('Mensaje enviado. No se pudo confirmar todo el registro remoto.');
      } else if (outreachTarget) {
        setSendNoticeType('ok');
        setSendNotice('Mensaje de outreach enviado y registrado.');
      } else if (partOfOutreach) {
        setSendNoticeType('ok');
        setSendNotice('Mensaje enviado como parte del mismo intento de outreach.');
      } else {
        setSendNoticeType(learningResult?.spark_feedback?.ok ? 'ok' : 'warn');
        setSendNotice(getLearningStatusText(learningResult) || 'Mensaje enviado.');
      }

      setTimeout(() => setSendNotice(''), 3500);
      await refresh();
    } catch (err) {
      console.error('Send message error:', err.message);
      setSendState('error');
      setSendNoticeType('error');
      setSendNotice(
        OUTREACH_SEND_ERROR_TEXT[err.message] || (isMeta
          ? (
              err.message === 'meta_template_required'
                ? 'Se requiere una plantilla aprobada por Meta.'
                : err.message === 'meta_customer_opted_out'
                ? 'El cliente solicitó no recibir mensajes.'
                : 'No se pudo confirmar el envío. Revisa el estado antes de reintentar.'
            )
          : 'No se pudo enviar. Intenta de nuevo.')
      );
      setTimeout(() => setSendNotice(''), 3500);
    } finally {
      clearTimeout(timeoutId);
      sendBusyRef.current = false;
      setSendState('idle');
    }
  }

  function openContact(contact) {
    const c = normalizeContactAsChat(contact);
    if (!c.chat_id) return;
    setBridgeChats((prev) => {
      const others = prev.filter((item) => item.chat_id !== c.chat_id);
      return [c, ...others];
    });
    setChatId(c.chat_id);
    localStorage.setItem('selectedChatId', c.chat_id);
    setChatSearch(c.chat_name || extractChatHandle(c.chat_id));
  }

  async function saveLocalContact() {
    const name = newContactName.trim();
    const phone = newContactPhone.trim();
    if (!name || !phone) {
      setSendNoticeType('error');
      setSendNotice('Escribe nombre y número.');
      setTimeout(() => setSendNotice(''), 3000);
      return;
    }

    const digits = phone.replace(/[^\d]/g, '');
    const chat_id = phone.includes('@') ? phone : `${digits}@c.us`;

    try {
      const response = await fetch(`${API}/contacts`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ name, phone: digits || phone, chat_id, source: 'local' }),
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const data = await response.json();
      if (data.contact) {
        setLocalContacts((prev) => [data.contact, ...prev.filter((c) => c.chat_id !== data.contact.chat_id)]);
        openContact(data.contact);
      }
      setNewContactName('');
      setNewContactPhone('');
      setShowContactForm(false);
      setSendNoticeType('ok');
      setSendNotice('Contacto guardado.');
      setTimeout(() => setSendNotice(''), 3000);
    } catch (err) {
      setSendNoticeType('error');
      setSendNotice(`No se pudo guardar contacto: ${err.message}`);
      setTimeout(() => setSendNotice(''), 3500);
    }
  }

  async function sendFileFromInput(event) {
    const file = event.target.files?.[0];
    event.target.value = '';
    if (isMeta || !file || !chatId) return;

    setFileSending(true);
    setSendNotice('');
    const sendChatId = chatId;
    try {
      const file_b64 = await fileToBase64(file);
      const chat = chats.find((c) => c.chat_id === chatId);

      const outreach = await checkOutreachSend(sendChatId);
      const outreachTarget = outreach.action === 'outreach' ? sendChatId : null;

      const response = backendMode === 'remote'
        ? await fetch(`${BRIDGE}/send-file`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              to: chatId,
              caption: draft.trim(),
              file_name: file.name,
              file_b64,
            }),
          })
        : await fetch(`${API}/send-whatsapp-file`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
              chat_id: chatId,
              chat_name: chat?.chat_name || 'Chat',
              sender_name: 'Valentina',
              caption: draft.trim(),
              file_name: file.name,
              file_type: file.type,
              file_b64,
            }),
          });

      const data = await response.json().catch(() => ({}));
      if (!response.ok || data.ok === false) {
        throw new Error(data.error || `HTTP ${response.status}`);
      }

      const outreachRecorded = !outreachTarget ? true
        : backendMode === 'remote'
          ? await finishOutreachSend(outreachTarget, outreach.approvedAt)
          : await rememberOutreachSent(outreachTarget, outreach.approvedAt, data.outreach);

      setDraft('');
      setDraftDirty(false);
      setSendNoticeType(outreachRecorded ? 'ok' : 'warn');
      setSendNotice(outreachRecorded
        ? 'Archivo enviado.'
        : 'Archivo enviado, pero no se pudo registrar el intento de outreach.');
      setTimeout(() => setSendNotice(''), 3500);
      await refresh();
    } catch (err) {
      setSendNoticeType('error');
      setSendNotice(
        OUTREACH_SEND_ERROR_TEXT[err.message] || `No se pudo enviar archivo: ${err.message}`
      );
      setTimeout(() => setSendNotice(''), 4500);
    } finally {
      setFileSending(false);
    }
  }

  async function deleteSentMessage(message) {
    if (isMeta) return;
    const messageId = message?.whatsapp_message_id || message?.message_id;
    if (!messageId || !canDeleteThroughBaileys(message)) {
      setSendNoticeType('warn');
      setSendNotice('Solo se pueden eliminar mensajes enviados con el nuevo bridge Baileys.');
      setTimeout(() => setSendNotice(''), 4000);
      return;
    }

    const ok = window.confirm(t('Intentar eliminar este mensaje enviado? WhatsApp puede rechazarlo si ya es muy antiguo.'));
    if (!ok) return;

    try {
      const deleteUrl = backendMode === 'remote'
        ? `${BRIDGE}/delete-message`
        : `${API}/delete-whatsapp-message`;

      const response = await fetch(deleteUrl, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ chat_id: message.chat_id || chatId, message_id: messageId }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok || !data.ok) throw new Error(data.error || `HTTP ${response.status}`);
      setSendNoticeType('ok');
      setSendNotice('Solicitud de eliminación enviada a WhatsApp.');
      setTimeout(() => setSendNotice(''), 3500);
      await refresh();
    } catch (err) {
      setSendNoticeType('error');
      setSendNotice(`No se pudo eliminar: ${err.message}`);
      setTimeout(() => setSendNotice(''), 4500);
    }
  }

  async function openMessageDocument(message) {
    if (openingDocument !== null) return;
    setOpeningDocument(message.id);
    setDocumentStage('Descargando documento...');
    try {
      if (!window.hmaDocuments) {
        setSendNotice('Disponible en la aplicación de escritorio.');
        setSendNoticeType('warn');
        return;
      }
      const result = await window.hmaDocuments.open(message.id);
      if (!result?.ok) throw new Error(result?.error || 'document_unavailable');
      setSendNotice('Documento abierto en la aplicación predeterminada.');
      setSendNoticeType('ok');
    } catch (error) {
      setSendNotice(({ document_media_expired_or_unavailable: 'El documento de Meta venció o ya no está disponible.',
        document_meta_not_configured: 'El administrador debe configurar el acceso a documentos de Meta.',
        document_meta_download_failed: 'No se pudo descargar el documento. Intenta de nuevo.',
        document_active_content: 'Documento bloqueado por contenido activo.',
        document_invalid_size_or_type: 'El documento supera el límite de 10 MiB o no es PDF/DOCX.' })[error.message]
        || 'Documento no disponible o no permitido.');
      setSendNoticeType('error');
    } finally {
      setOpeningDocument(null);
    }
  }

  async function logoutWhatsappSession() {
    if (isMeta) return;
    const ok = window.confirm(t('Se cerrará la sesión actual de WhatsApp. ¿Deseas continuar?'));
    if (!ok) return;

    setSwitchingAccount(true);
    const controller = new AbortController();
    const timeoutId = setTimeout(() => controller.abort(), 15000);
    try {
      const response = await fetch(`${BRIDGE}/logout`, {
        method: 'POST',
        signal: controller.signal,
      });
      if (!response.ok) {
        console.warn(`Logout request failed: HTTP ${response.status}`);
      }
      setQrAvailable(true);
      setBridgeReady(false);
      setTimeout(() => {
        refresh();
      }, 1200);
    } catch (err) {
      console.error('Logout error:', err.message);
    } finally {
      clearTimeout(timeoutId);
      setSwitchingAccount(false);
    }
  }

  function renderOutreachCard(result) {
    const group = outreachGroup(result);
    const reasons = result.exclusion_reasons || [];
    const busy = outreachBusy === result.chat_id;
    const expanded = expandedOutreach === result.chat_id;
    const attempts = Number(result.outreach_attempt_count || 0);
    const rejected = outreachCodes(result).includes('OPERATOR_REJECTED');

    let badge = 'Elegible';
    let summary = 'Cumple las 5 reglas de outreach.';
    if (group === 'review' && attempts > 0) summary = `${t(summary)} ${t('Sería el intento')} ${attempts + 1} ${t('de')} 3.`;
    if (group === 'approved') {
      badge = 'Aprobado';
      summary = `${t('Aprobado')} ${formatTime(result.approved_at)}. ${t('Abre el chat y escribe el mensaje')} (${t('intento')} ${attempts + 1} ${t('de')} 3).`;
    } else if (group === 'contacted') {
      badge = contactedStatus(result);
      summary = outreachReasonText(result, reasons[0], language);
    } else if (group === 'ineligible') {
      badge = rejected ? 'Rechazado' : 'No elegible';
      summary = outreachReasonText(result, reasons[0], language);
    }

    return (
      <article key={result.chat_id} className={`wa-outreach-card ${group}`}>
        <div className="wa-outreach-card-head">
          <div>
            <strong>{formatChatName(result.chat_id, chatNameById.get(result.chat_id))}</strong>
            <small>{extractChatHandle(result.chat_id)}</small>
          </div>
          <span className={`wa-outreach-badge ${group}`}>{t(badge)}</span>
        </div>

        <div className="wa-outreach-facts">
          <span>{t('Inactivo')}: {result.days_inactive ?? '—'} {t('días')}</span>
          <span>{t('Categoría')}: {(result.eligible_categories || []).map(t).join(', ') || '—'}</span>
          <span>{t('Intentos')}: {attempts} {t('de')} 3</span>
          {result.last_outreach_sent_at ? (
            <span>{t('Último envío')}: {formatTime(result.last_outreach_sent_at)}</span>
          ) : null}
        </div>

        {(result.topic_tags || []).length ? (
          <div className="wa-outreach-topics">
            {result.topic_tags.map((tag) => <span key={tag}>{t(topicLabel(tag))}</span>)}
          </div>
        ) : null}

        <p className="wa-outreach-reason">{t(summary)}</p>
        {rejected && result.operator_rejection_note ? (
          <p className="wa-outreach-note">{t('Nota')}: {result.operator_rejection_note}</p>
        ) : null}

        {reasons.length > 1 ? (
          <button
            type="button"
            className="wa-link subtle"
            onClick={() => setExpandedOutreach(expanded ? null : result.chat_id)}
          >
            {expanded ? t('Ocultar razones') : `${t('Ver todas las razones')} (${reasons.length})`}
          </button>
        ) : null}
        {expanded ? (
          <ul className="wa-outreach-reasons">
            {reasons.map((reason) => (
              <li key={reason.code}>
                <strong>{t(OUTREACH_RULE_NAMES[reason.rule])}:</strong> {t(outreachReasonText(result, reason, language))}
              </li>
            ))}
          </ul>
        ) : null}

        <div className="wa-outreach-actions">
          {group === 'review' ? (
            <button type="button" className="primary" disabled={busy}
              onClick={() => runOutreachAction('/outreach/approve', result.chat_id)}>
              {t('Aprobar')}
            </button>
          ) : null}
          {group === 'approved' || group === 'contacted' ? (
            <button type="button" className="primary" onClick={() => openOutreachChat(result.chat_id)}>
              {t('Abrir chat')}
            </button>
          ) : null}
          {group === 'review' || group === 'approved' ? (
            <button type="button" className="wa-secondary-btn" disabled={busy}
              onClick={() => rejectOutreach(result.chat_id)}>
              {t('Rechazar')}
            </button>
          ) : null}
          {group === 'review' ? (
            <button type="button" className="wa-secondary-btn" onClick={() => openOutreachChat(result.chat_id)}>
              {t('Abrir chat')}
            </button>
          ) : null}
          {group === 'ineligible' && rejected ? (
            <button type="button" className="wa-secondary-btn" disabled={busy}
              onClick={() => runOutreachAction('/outreach/restore', result.chat_id)}>
              {t('Restaurar')}
            </button>
          ) : null}
        </div>
      </article>
    );
  }

  const outreachEmptyText = {
    review: 'No hay candidatos nuevos por revisar.',
    approved: 'No hay clientes aprobados esperando un mensaje.',
    contacted: 'Todavía no se ha enviado outreach a ningún cliente.',
    ineligible: 'No hay clientes excluidos.',
  };

  if (whatsappProvider === 'unknown'
      || (isMeta ? !backendOk : (!bridgeReady || !bridgeOk))) {
    return (
      <div className="wa-login-screen">
        <div className="wa-login-container">
          <div className="wa-login-logo">
            {languageSelector}
            <h1>HMA AI-BOT</h1>
            <p>{t("WhatsApp Asistente de IA")}</p>
          </div>
          {providerMismatch ? (
            <div className="wa-login-error">
              <h2>{t("Proveedor de WhatsApp incompatible")}</h2>
              <p>{t("Verifica la configuración del servidor y de la aplicación.")}</p>
            </div>
          ) : isMeta || whatsappProvider === 'unknown' ? (
            <div className="wa-login-wait">
              <h2>{t("Conectando al servidor")}</h2>
              <p>{t("Esperando conexión con el backend.")}</p>
            </div>
          ) : qrAvailable && qrUrl ? (
            <div className="wa-login-qr">
              <h2>{t("Escanea el código QR")}</h2>
              <p>{t("Usa tu teléfono para escanear este código QR y conectar tu cuenta de WhatsApp")}</p>
              <img src={qrUrl} alt={t("Escanea el código QR")} />
              <p className="wa-login-hint">{t("El código QR se actualiza cada 15 segundos")}</p>
            </div>
          ) : bridgeOk ? (
            <div className="wa-login-wait">
              <h2>{t("Cargando...")}</h2>
              <p>{t("Por favor espera mientras se conecta el servicio de WhatsApp")}</p>
            </div>
          ) : (
            <div className="wa-login-error">
              <h2>{t("Error de conexión")}</h2>
              <p>{t("No se pudo conectar con el servicio de WhatsApp. Por favor intenta de nuevo.")}</p>
            </div>
          )}
        </div>
      </div>
    );
  }

  return (
    <div className="wa-root">
      <aside className="wa-sidebar">
        {simulation ? <div role="status" className="wa-outreach-banner">{t('SIMULACIÓN: IA y envíos de prueba; ningún mensaje real.')}</div> : null}
        <div className="wa-top">
          <span>HMA AI-BOT</span>
          <div className="wa-top-actions">
            <button
              className={`wa-link ${view === 'outreach' ? 'on' : ''}`}
              onClick={() => {
                if (view !== 'outreach') loadOutreach();
                setView(view === 'outreach' ? 'chats' : 'outreach');
              }}
            >
              {t('Contacto proactivo')}
            </button>
            {!isMeta && (
              <button className="wa-link" onClick={logoutWhatsappSession} disabled={switchingAccount}>
                {switchingAccount ? t("Cerrando...") : t("Cerrar sesion")}
              </button>
            )}
          </div>
        </div>
        <div className="wa-filters">
          {['all', 'pending', 'sent', 'unread'].map((f) => (
            <button key={f} className={filter === f ? 'on' : ''} onClick={() => setFilter(f)}>
              {f === 'all' ? t("Todos") : f === 'pending' ? t("Pendientes") : f === 'sent' ? t("Enviados") : `${t('Sin leer')} (${Object.values(unread).reduce((sum, count) => sum + count, 0)})`}
            </button>
          ))}
        </div>
        <div className="wa-status-row">
          <span className={backendOk ? 'ok' : 'bad'}>
            <span className={`wa-dot ${backendOk ? 'on' : 'off'}`} /> {t('Servidor')}
          </span>
          <span className={(isMeta ? metaConfigured : bridgeOk) ? 'ok' : 'bad'}>
            <span className={`wa-dot ${(isMeta ? metaConfigured : bridgeOk) ? 'on' : 'off'}`} />
            {isMeta ? t('Meta configurado') : t('Puente')}
          </span>
          <span className={ragAvailable ? 'ok' : 'bad'} title={t('Servicio RAG')}>
            <span className={`wa-dot ${ragAvailable ? 'on' : 'off'}`} /> RAG
          </span>
          <span className={modelState === 'unknown' ? 'uncertain' : remoteAiOk ? 'ok' : 'bad'} title={t(modelState === 'unknown' ? 'RAG conectado; modelo sin verificar.' : 'Spark AI')}>
            <span className={`wa-dot ${modelState === 'available' ? 'on' : 'off'}`} /> {t(modelState === 'unknown' ? 'Modelo sin verificar' : 'Spark AI')}
          </span>
        </div>
        <div className="wa-operator-settings">
          <button type="button" className="wa-link" aria-expanded={showPreferences} onClick={() => setShowPreferences(value => !value)}>{t('Preferencias')}</button>
          {showPreferences ? <fieldset>
            <legend>{t('Notificaciones de escritorio')}</legend>
            {!window.hmaDesktop ? <p>{t('Disponible en la aplicación de escritorio.')}</p> : null}
            <label><input type="checkbox" checked={notificationPrefs.notifications === true} disabled={!window.hmaDesktop}
              onChange={event => updateNotificationPreferences({ notifications: event.target.checked })} />{t('Notificar mensajes nuevos')}</label>
            <label><input type="checkbox" checked={notificationPrefs.previews === true} disabled={!window.hmaDesktop || !notificationPrefs.notifications}
              onChange={event => updateNotificationPreferences({ previews: event.target.checked })} />{t('Mostrar vistas previas en notificaciones')}</label>
            <p>{t('Las vistas previas están desactivadas de forma predeterminada.')}</p>
          </fieldset> : null}
        </div>
        <div className="wa-search-wrap">
          <input
            className="wa-search-input"
            aria-label={t('Buscar conversaciones')}
            value={chatSearch}
            onChange={(e) => setChatSearch(e.target.value)}
            placeholder={t("Buscar nombre, número, grupo o mensaje...")}
          />
        </div>
        <div className="wa-contact-tools">
          <button type="button" onClick={() => setShowContactForm((v) => !v)}>{t("+ Contacto")}</button>
          {contactSearching ? <span>{t("Buscando WhatsApp...")}</span> : null}
        </div>
        {showContactForm ? (
          <div className="wa-contact-form">
            <input value={newContactName} onChange={(e) => setNewContactName(e.target.value)} placeholder={t("Nombre")} />
            <input value={newContactPhone} onChange={(e) => setNewContactPhone(e.target.value)} placeholder={t("Número con país, ej. 51999999999")} />
            <div>
              <button type="button" onClick={saveLocalContact}>{t("Guardar")}</button>
              <button type="button" onClick={() => setShowContactForm(false)}>{t("Cancelar")}</button>
            </div>
          </div>
        ) : null}
        {contactResults.length > 0 ? (
          <div className="wa-contact-results">
            <small>{t("Resultados WhatsApp")}</small>
            {contactResults.slice(0, 6).map((contact, idx) => (
              <button key={`${contact.chat_id || contact.id}-${idx}`} type="button" onClick={() => openContact(contact)}>
                <strong>{contact.name || contact.pushname || contact.shortName || extractChatHandle(contact.chat_id || contact.id)}</strong>
                <span>{contact.number || extractChatHandle(contact.chat_id || contact.id)}</span>
              </button>
            ))}
          </div>
        ) : null}
        <div className="wa-chats">
          {!chats.length ? <p className="wa-empty-state">{t(messagesLoaded ? 'No hay conversaciones que coincidan.' : 'Cargando...')}</p> : null}
          {chats.map((c) => {
            const isGroup = isGroupChatId(c.chat_id);
            const preview = cleanPreviewMessage(c.chat_id, c.last_message);

            return (
              <button
                key={c.chat_id}
                className={`wa-chat ${chatId === c.chat_id ? 'active' : ''}`}
                onClick={() => {
                  setChatId(c.chat_id);
                  localStorage.setItem('selectedChatId', c.chat_id);
                  setView('chats');
                }}
              >
                <div className={`wa-chat-avatar ${isGroup ? 'group' : ''}`}>
                  {isGroup ? (
                    <div className="wa-chat-avatar-group">
                      <span />
                      <span />
                    </div>
                  ) : (
                    <span className="wa-chat-avatar-text">
                      {getAvatarLetters(c.chat_name, c.chat_id)}
                    </span>
                  )}
                </div>
                <div className="wa-chat-main">
                  <div className="wa-chat-header">
                    <strong>{formatChatName(c.chat_id, c.chat_name, language)}</strong>
                    <span className="wa-chat-time">{c.last_ts ? new Date(c.last_ts).toLocaleTimeString('en-US', { hour: '2-digit', minute: '2-digit' }) : c.last_time_label}</span>
                  </div>
                  <small className="wa-chat-id">
                    {isGroup ? t("Grupo") : extractChatHandle(c.chat_id)}
                  </small>
                  <p>{short(preview)}</p>
                </div>
                {c.unread > 0 ? <span className="wa-unread">{c.unread}</span> : null}
              </button>
            );
          })}
        </div>
      </aside>

      {view === 'outreach' ? (
        <section className="wa-outreach">
          <header className="wa-outreach-head">
            <div>
              <h2>{t('Contacto proactivo')}</h2>
              <p>
                {t("Revisa los candidatos y aprueba o rechaza. El mensaje lo escribes y lo envías tú desde el chat; nada se genera ni se envía automáticamente.")}
              </p>
            </div>
            <div className="wa-outreach-head-actions">
              {languageSelector}
              <button type="button" className="wa-secondary-btn" onClick={loadOutreach} disabled={outreachLoading}>
                {outreachLoading ? t('Actualizando...') : t('Actualizar')}
              </button>
              <button type="button" className="wa-secondary-btn" onClick={() => setView('chats')}>
                {t('Volver al chat')}
              </button>
            </div>
          </header>

          <nav className="wa-outreach-tabs">
            {OUTREACH_TABS.map(([key, title]) => (
              <button
                key={key}
                type="button"
                className={outreachTab === key ? 'on' : ''}
                onClick={() => setOutreachTab(key)}
              >
                {t(title)} <span>{outreachByTab[key].length}</span>
              </button>
            ))}
          </nav>

          {outreachError ? <div className="wa-toast error">{translateNotice(language, outreachError)}</div> : null}

          <div className="wa-outreach-list">
            {outreachByTab[outreachTab].length
              ? outreachByTab[outreachTab].map(renderOutreachCard)
              : <div className="wa-empty-state">{t(outreachEmptyText[outreachTab])}</div>}
          </div>

          {rejectTarget ? (
            <div className="wa-outreach-dialog-backdrop" onClick={() => setRejectTarget(null)}>
              <div
                className="wa-outreach-dialog"
                role="dialog"
                aria-modal="true"
                aria-labelledby="wa-reject-title"
                onClick={(event) => event.stopPropagation()}
                onKeyDown={(event) => { if (event.key === 'Escape') setRejectTarget(null); }}
              >
                <h3 id="wa-reject-title">
                  {t('¿Rechazar a')} {formatChatName(rejectTarget, chatNameById.get(rejectTarget))}?
                </h3>
                <p>
                  {t("Saldrá de la lista de outreach y no se le enviará ningún mensaje. No es una baja: puedes restaurarlo desde \"No elegibles\".")}
                </p>
                <label htmlFor="wa-reject-note">{t('Motivo (opcional)')}</label>
                <textarea
                  id="wa-reject-note"
                  rows={3}
                  autoFocus
                  value={rejectNote}
                  onChange={(event) => setRejectNote(event.target.value)}
                  placeholder={t('Ej.: el cliente pidió que lo contactáramos más adelante')}
                />
                <div className="wa-outreach-dialog-actions">
                  <button type="button" className="wa-secondary-btn" onClick={() => setRejectTarget(null)}>
                    {t('Cancelar')}
                  </button>
                  <button type="button" className="primary danger" onClick={confirmRejectOutreach}>
                    {t('Rechazar')}
                  </button>
                </div>
              </div>
            </div>
          ) : null}
        </section>
      ) : null}

      <main className="wa-main" hidden={view === 'outreach'}>
        <header className="wa-main-head">
          <div className="wa-main-avatar-wrap">
            <div className={`wa-chat-avatar header-avatar ${isSelectedGroup ? 'group' : ''}`}>
              {isSelectedGroup ? (
                <div className="wa-chat-avatar-group">
                  <span />
                  <span />
                </div>
              ) : (
                <span className="wa-chat-avatar-text">
                  {getAvatarLetters(selectedChat?.chat_name, selectedChat?.chat_id || chatId)}
                </span>
              )}
            </div>
            <div className="wa-header-left">
              <div className="wa-header-title-row">
                <h2>{selectedChat ? formatChatName(selectedChat.chat_id, selectedChat.chat_name, language) : t("Selecciona una conversación")}</h2>
                {selectedChat && isSelectedGroup ? <span className="wa-group-badge">{t("Grupo")}</span> : null}
              </div>
              <small className="wa-header-subline">
                {selectedChat
                  ? `${isSelectedGroup ? t("Grupo") : extractChatHandle(selectedChat.chat_id)} · ${selectedMessages.length} ${t('mensajes')}`
                  : t("Sin conversación seleccionada")}
              </small>
            </div>
          </div>
          <div className="wa-header-right">
            {languageSelector}
            <button className="wa-icon-btn" aria-label={t('Buscar')} title={t('Buscar')} onClick={() => document.getElementById('thread-search')?.focus()}>⌕</button>
            <button className="wa-icon-btn" aria-label={t('Cerrar conversación')} title={t('Cerrar conversación')} onClick={() => { selectionCleared.current = true; setChatId(''); localStorage.removeItem('selectedChatId'); }}>×</button>
          </div>
        </header>
        {selectedChat ? (
          <details className="wa-customer-profile" open>
            <summary>{t('Perfil del cliente')} {contactBlocked ? ` · ${t('No contactar')}` : ''}</summary>
            <div className="wa-profile-content" aria-live="polite">
              <code>{chatId}</code>
              {profileState.loading && profileState.chatId === chatId ? <p>{t('Cargando...')}</p> : null}
              {profileState.error && profileState.chatId === chatId ? <p role="status">{t('No se pudo cargar el perfil.')}</p> : null}
              {customerProfile ? <>
                <p className={contactBlocked ? 'wa-profile-blocked' : ''}>
                  {contactBlocked ? t('No contactar') : t('Sin baja registrada; consentimiento no confirmado.')}
                </p>
                <dl>
                  <dt>{t('Categorías')}</dt><dd>{customerProfile.categories.map(t).join(', ') || t('Sin datos registrados')}</dd>
                  <dt>{t('Intereses activos')}</dt><dd>{customerProfile.interests.filter((item) => item.status === 'active').map((item) => item.label).join(', ') || t('Sin datos registrados')}</dd>
                  <dt>{t('Programas de interés')}</dt><dd>{customerProfile.programs.filter((item) => item.status === 'active').map((item) => item.name).join(', ') || t('Sin datos registrados')}</dd>
                </dl>
                {customerProfile.outreach ? <div>
                  <strong>{t('Contacto proactivo')}: {t(customerProfile.outreach.is_candidate ? 'Elegible' : 'No elegible')}</strong>
                  {customerProfile.outreach.exclusion_reasons.map((reason) => <p key={reason.code}>{t(outreachReasonText(customerProfile.outreach, reason, language))}</p>)}
                </div> : null}
              </> : !profileState.loading && !profileState.error ? <p>{t('Sin datos registrados')}</p> : null}
            </div>
          </details>
        ) : null}
        {selectedChat ? <details className="wa-customer-notes">
          <summary>{t('Notas del cliente')}</summary>
          <p>{t('Notas operativas privadas; no se envían a la IA.')}</p>
          <label htmlFor="customer-notes">{t('Notas del cliente')}</label>
          <textarea id="customer-notes" maxLength={4000} value={notesState.chatId === chatId ? notesState.text || '' : ''}
            disabled={notesState.chatId !== chatId || notesState.loading || notesState.error}
            onChange={event => setNotesState({ chatId, text: event.target.value })} />
          {notesState.error ? <p role="status">{t('No se pudieron cargar las notas.')}</p> : null}
          <button type="button" onClick={saveCustomerNotes} disabled={notesSaving || notesState.chatId !== chatId || notesState.loading || notesState.error}>
            {t(notesSaving ? 'Guardando...' : 'Guardar notas')}</button>
        </details> : null}
        {selectedChat ? <input id="thread-search" className="wa-thread-search" aria-label={t('Buscar en la conversación')}
          placeholder={t('Buscar en la conversación')} value={threadSearch} onChange={event => setThreadSearch(event.target.value)} /> : null}
        <section className="wa-thread">
          {!selectedChat ? <p className="wa-empty-state">{t('Selecciona una conversación')}</p> : null}
          {selectedMessages.filter(message => !threadSearch || `${message.message || ''} ${message.file_name || ''}`.toLowerCase().includes(threadSearch.toLowerCase())).map((m) => {
            const parsed = m.direction !== 'outbound' && isSelectedGroup
              ? parseGroupMessage(m.message)
              : { sender: '', body: m.message };

            const messageBody = m.direction !== 'outbound' && isSelectedGroup && parsed.sender
              ? parsed.body
              : m.message;

            return (
              <article key={m.id} className={`wa-bubble ${m.direction === 'outbound' ? 'out' : 'in'}`}>
                {m.direction !== 'outbound' && isSelectedGroup && parsed.sender ? (
                  <div className="wa-bubble-sender">{parsed.sender}</div>
                ) : null}
                {!isMeta && isPreviewableImage(m) ? (
                  <img
                    className="wa-media-preview"
                    src={mediaSrc(m.media_url)}
                    alt={m.file_name || t("Imagen de WhatsApp")}
                  />
                ) : m.has_media ? (
                  <div className="wa-file-chip">
                    📎 {m.file_name || t('Archivo adjunto')}
                    {m.file_name ? <small> · {m.file_name.split('.').pop().toUpperCase()}</small> : null}
                    {/\.(pdf|docx)$/i.test(m.file_name || '') && Number.isSafeInteger(m.id) ? (
                      <button type="button" className="wa-document-open" onClick={() => openMessageDocument(m)}
                        disabled={openingDocument !== null}>
                        {t(openingDocument === m.id ? documentStage : 'Abrir documento')}
                      </button>
                    ) : <small> · {t('Solo se admiten PDF y DOCX disponibles.')}</small>}
                  </div>
                ) : null}
                {messageBody ? <p>{m.message_type === 'document' && messageBody === '[Document]' ? t('Archivo adjunto') : messageBody}</p> : null}
                {m.delivery_status === 'failed' ? <p role="status" className="wa-delivery-error">{t('No se pudo entregar el mensaje. No se reenviará automáticamente.')}
                  {m.delivery_error_code ? ` (Meta ${m.delivery_error_code})` : ''}</p> : null}
                <time>
                  <span>{formatTime(m.timestamp, language)}</span>
                  {m.direction === 'outbound' && <span className={`wa-status ${m.delivery_status || m.status}`}
                    aria-label={t(deliveryText(m))} title={t(deliveryText(m))}>
                    {getStatusIcon(m.delivery_status || m.status)} {t(deliveryText(m))}</span>}
                  {!isMeta && m.direction === 'outbound' && m.status !== 'deleted' && canDeleteThroughBaileys(m) ? (
                    <button className="wa-delete-msg" type="button" onClick={() => deleteSentMessage(m)} title={t("Eliminar mensaje enviado")}>{t("Eliminar")}</button>
                  ) : null}
                </time>
              </article>
            );
          })}
        </section>
      </main>

      <aside className="wa-review" hidden={view === 'outreach'}>
        <div className="wa-review-head">
          <div className="wa-review-title-row">
            <div>
              <h3>{t("Asistente de IA")}</h3>
              <p>{t("Genera, edita y envía respuestas con revisión humana.")}</p>
            </div>
            <span className={`wa-ai-pill ${modelState === 'unknown' ? 'uncertain' : remoteAiOk ? 'ok' : 'bad'}`}>
              {modelState === 'unknown' ? t('Modelo sin verificar') : remoteAiOk ? t('Spark activa') : t('Spark no disponible')}
            </span>
          </div>

          <p className="wa-ai-subtitle">{modelState === 'unknown' ? t('RAG conectado; modelo sin verificar.') : t(aiStatusText.split(' (')[0]) + (aiStatusText.includes(' (') ? ' (' + aiStatusText.split(' (')[1] : '')}</p>
          {toolNotice ? <p role="status" className="wa-tool-notice">{t(toolNotice)}</p> : null}

          {metrics ? (
            <p className="wa-metrics-inline">
              {t('Cobertura')}: {metrics.coverage_pct}% · {t('Pendientes')}: {metrics.pending_total} · {t('Aprobadas')}: {metrics.approved_total}
            </p>
          ) : null}

          {approvedOutreach ? (
            <div className="wa-outreach-banner">
              <strong>{t('Cliente aprobado para outreach')}</strong>
              <span>
                {t('El próximo mensaje que envíes contará como intento')} {approvedOutreach.outreach_attempt_count + 1} {t('de')} 3.
                {' '}{t('Escríbelo tú; no se genera automáticamente.')}
              </span>
              {isMeta ? <span>{t('Se requiere una plantilla aprobada por Meta.')}</span> : null}
            </div>
          ) : null}
        </div>

        {pendingInbounds.length > 0 ? (
          <div className="wa-pending-card">
            <div className="wa-pending-card-head">
              <strong>{t("Mensajes pendientes")}</strong>
              <span>{pendingInbounds.length}</span>
            </div>
            <div className="wa-pending-list">
              {pendingInbounds.map((m) => (
                <button
                  key={m.id}
                  className={`wa-pending-item ${selectedPending?.id === m.id ? 'active' : ''}`}
                  onClick={() => setSelectedPendingId(m.id)}
                  type="button"
                >
                  #{m.id} · {short(cleanPreviewMessage(chatId, String(m.message || '')))}
                </button>
              ))}
            </div>
          </div>
        ) : (
          <div className="wa-empty-state">
            {t("No hay mensajes pendientes en esta conversación.")}
          </div>
        )}

        <div className="wa-ai-actions-top">
          <button className="primary" onClick={requestSuggestion} disabled={!selectedPending || loadingSuggestion || !remoteAiOk || !outreachLoaded || Boolean(approvedOutreach)}>
            {loadingSuggestion ? t("Generando...") : t("Generar respuesta")}
          </button>
          <button
            className="wa-secondary-btn"
            type="button"
            onClick={() => {
              draftRevisionRef.current += 1;
              setDraft('');
              setSuggestion('');
              setDraftDirty(false);
            }}
            disabled={!draft && !suggestion}
          >
            {t("Limpiar")}
          </button>
          <button type="button" className="wa-secondary-btn" disabled={!draft} onClick={copyResponse}>{t('Copiar respuesta')}</button>
        </div>

        <label className="wa-compose-label" htmlFor="ai-draft">
          {t("Respuesta sugerida / editable")}
        </label>
        <textarea
          id="ai-draft"
          value={draft}
          onChange={(e) => {
            draftRevisionRef.current += 1;
            setDraft(e.target.value);
            setDraftDirty(true);
          }}
          placeholder={t("Genera una respuesta o escribe una manualmente...")}
          className="wa-textarea-input"
        />

        <div className="wa-learning-summary">
          <div>
            <strong>{t("Aprendizaje")}</strong>
            <p>{t("Al enviar, se guarda localmente y Spark aprende solo si la respuesta pasa el filtro de calidad.")}</p>
          </div>
          <button
            type="button"
            className="wa-link subtle"
            onClick={() => setShowAdvancedLearning((v) => !v)}
          >
            {showAdvancedLearning ? t("Ocultar avanzado") : t("Avanzado")}
          </button>
        </div>

        {showAdvancedLearning ? (
          <div className="wa-structured-fields">
            <label>
              {t("Tema")}
              <select value={topic} onChange={(e) => setTopic(e.target.value)}>
                <option value="">{t("Selecciona un tema")}</option>
                <option value="curso">{t("Curso")}</option>
                <option value="soporte">{t("Soporte")}</option>
                <option value="saludo">{t("Saludo")}</option>
                <option value="reclamo">{t("Reclamo")}</option>
                <option value="info">{t("Información")}</option>
                <option value="otro">{t("Otro")}</option>
              </select>
            </label>
            <label>
              {t("Tipo")}
              <select value={label} onChange={(e) => setLabel(e.target.value)}>
                <option value="">{t("Selecciona un tipo")}</option>
                <option value="info">{t("Info")}</option>
                <option value="reclamo">{t("Reclamo")}</option>
                <option value="saludo">{t("Saludo")}</option>
                <option value="soporte">{t("Soporte")}</option>
                <option value="otro">{t("Otro")}</option>
              </select>
            </label>
            <label>
              {t("Palabras clave")}
              <input
                type="text"
                value={keywords}
                onChange={(e) => setKeywords(e.target.value)}
                placeholder={t("general, pago, curso...")}
              />
            </label>
            <label>
              {t("Peso de aprendizaje")}
              <input
                type="number"
                min={1}
                max={5}
                value={responseWeight}
                onChange={(e) => setResponseWeight(e.target.value)}
              />
            </label>
          </div>
        ) : null}

        <div className="wa-actions">
          <label className={`wa-attach-btn ${isMeta || fileSending || !chatId ? 'disabled' : ''}`}
            title={isMeta ? t('El envío de archivos no está disponible con Meta.') : undefined}>
            📎 {t('Adjuntar')}
            <input type="file" onChange={sendFileFromInput} disabled={isMeta || fileSending || !chatId} />
          </label>
          <button
            className="send"
            onClick={sendMessage}
            disabled={!draft.trim() || sendState === 'sending'
              || !backendOk || contactBlocked || (isMeta && !metaConfigured)}
            title={t('El envío requiere tu revisión y aprobación.')}
          >
            {sendState === 'sending' ? t("Enviando...") : t("Enviar")}
          </button>
        </div>

        {sendNotice ? <div role="status" className={`wa-toast ${sendNoticeType}`}>{translateNotice(language, sendNotice)}</div> : null}
        {suggestion ? <div className="wa-note">{t("Sugerencia IA aplicada al borrador.")}</div> : null}
        {lastLearningResult?.spark_feedback ? (
          <div className="wa-learning-result">
            {translateNotice(language, getLearningStatusText(lastLearningResult))}
          </div>
        ) : null}
      </aside>
    </div>
  );
}
