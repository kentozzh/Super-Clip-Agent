const { contextBridge, ipcRenderer } = require('electron')
contextBridge.exposeInMainWorld('clip', {
  call: (method, args) => ipcRenderer.invoke('request', method, args),
  listen: (cb) => ipcRenderer.on('update', (_event, value) => cb(value)),
})
