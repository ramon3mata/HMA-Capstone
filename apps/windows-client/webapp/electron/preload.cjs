const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('hmaDocuments', Object.freeze({
  open: (messageId) => ipcRenderer.invoke('hma:open-document', messageId),
  onState: (listener) => {
    const handler = (_event, value) => { if (value?.state === 'opening') listener(value); };
    ipcRenderer.on('hma:document-state', handler);
    return () => ipcRenderer.removeListener('hma:document-state', handler);
  },
}));
contextBridge.exposeInMainWorld('hmaDesktop', Object.freeze({
  getPreferences: () => ipcRenderer.invoke('hma:preferences'),
  savePreferences: (patch) => ipcRenderer.invoke('hma:preferences', patch),
  copyResponse: (text) => ipcRenderer.invoke('hma:copy-response', text),
  notifyIncoming: (payload) => ipcRenderer.invoke('hma:incoming-notification', payload),
}));
