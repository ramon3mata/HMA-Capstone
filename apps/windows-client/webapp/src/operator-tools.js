export function storedValue(key, fallback) {
  try { return JSON.parse(localStorage.getItem(key)) ?? fallback; } catch { return fallback; }
}
export function unreadCounts(messages, readThrough = {}) {
  const counts = {};
  const seen = new Set();
  for (const message of messages) {
    if (message.direction !== 'inbound' || !Number.isSafeInteger(message.id) || seen.has(message.id)) continue;
    seen.add(message.id);
    if (message.id > Number(readThrough[message.chat_id] || 0)) counts[message.chat_id] = (counts[message.chat_id] || 0) + 1;
  }
  return counts;
}
export function deliveryText(message) {
  return ({ accepted: 'Aceptado por Meta', sent: 'Enviado', delivered: 'Entregado', read: 'Leído',
    failed: 'Error de entrega', unknown: 'Envío sin confirmar', pending: 'Pendiente' })[message.delivery_status || message.status] || '';
}
