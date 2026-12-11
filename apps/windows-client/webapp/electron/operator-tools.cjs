const fs = require('node:fs');
const path = require('node:path');
const { randomUUID } = require('node:crypto');

const defaults = { language: 'es', notifications: false, previews: false };
function cleanPreferences(value = {}) {
  return { language: ['es', 'en', 'pt'].includes(value.language) ? value.language : 'es',
    notifications: value.notifications === true, previews: value.previews === true };
}
function preferenceStore(directory) {
  const file = path.join(directory, 'operator-preferences.json');
  function read() {
    try {
      if (fs.lstatSync(directory).isSymbolicLink() || fs.realpathSync(directory) !== path.resolve(directory)
          || fs.lstatSync(file).isSymbolicLink() || fs.statSync(file).size > 4096) return { ...defaults };
      return cleanPreferences(JSON.parse(fs.readFileSync(file, 'utf8')));
    } catch { return { ...defaults }; }
  }
  return { read, save(patch) {
    if (!patch || typeof patch !== 'object' || Array.isArray(patch)
        || Object.keys(patch).some(key => !Object.hasOwn(defaults, key))) throw new Error('invalid_preferences');
    const value = cleanPreferences({ ...read(), ...patch });
    fs.mkdirSync(directory, { recursive: true, mode: 0o700 });
    if (fs.lstatSync(directory).isSymbolicLink() || fs.realpathSync(directory) !== path.resolve(directory)) throw new Error('invalid_preferences_path');
    const temporary = path.join(directory, `${randomUUID()}.tmp`);
    try {
      fs.writeFileSync(temporary, JSON.stringify(value), { flag: 'wx', mode: 0o600 });
      fs.renameSync(temporary, file);
    } finally { if (fs.existsSync(temporary)) fs.unlinkSync(temporary); }
    return value;
  } };
}
function notificationContent(preferences, payload) {
  if (!preferences.notifications || !payload || !Number.isSafeInteger(payload.messageId) || payload.messageId < 1) return null;
  const generic = { en: 'New incoming message', es: 'Nuevo mensaje recibido', pt: 'Nova mensagem recebida' };
  const body = preferences.previews && typeof payload.preview === 'string'
    ? payload.preview.replace(/[\x00-\x1f]/g, ' ').slice(0, 240) : generic[preferences.language];
  return { title: 'HMA AI-BOT', body: body || generic[preferences.language], silent: true };
}
module.exports = { preferenceStore, cleanPreferences, notificationContent };
