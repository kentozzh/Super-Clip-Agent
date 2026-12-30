const { app, BrowserWindow, dialog, ipcMain, shell } = require('electron')
const path = require('node:path')
const { Agent } = require('./agent.cjs')
if (process.env.SUPER_CLIP_HEADLESS === '1') app.setPath('userData', path.resolve('.build', 'smoke-profile'))
const home = app.getPath('userData')
const html = path.join(__dirname, '../ui/index.html')
let win,
  local,
  folder,
  sessions = []
function update(rows) {
  sessions = rows
  if (win && !win.isDestroyed()) win.webContents.send('update', sessions)
}
async function handle(method, args) {
  switch (method) {
    case 'state':
      return { config: local.settings(), sessions: local.list() }
    case 'choose': {
      const r = await dialog.showOpenDialog(win, {
        properties: ['openDirectory'],
        title: '选择一部剧的分集目录',
      })
      if (!r.canceled) folder = r.filePaths[0]
      return folder && path.basename(folder)
    }
    case 'send': {
      const id = local.handle({
        id: args.id,
        text: args.text,
        action: args.action,
        folder: args.attached ? folder : null,
      })
      folder = undefined
      return id
    }
    case 'configure':
      return local.configure(args)
    case 'check':
      return local.check()
    case 'open': {
      const file = local.file(args.id, args.index)
      if (args.reveal) shell.showItemInFolder(file)
      else if (await shell.openPath(file)) throw Error('无法打开，请检查默认播放器。')
      return true
    }
    default:
      throw Error('无效请求。')
  }
}
function create() {
  win = new BrowserWindow({
    width: 1180,
    height: 820,
    minWidth: 660,
    minHeight: 590,
    show: false,
    autoHideMenuBar: true,
    backgroundColor: '#100f16',
    icon: path.join(__dirname, '../ui/icon.png'),
    webPreferences: {
      preload: path.join(__dirname, 'preload.cjs'),
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
    },
  })
  win.removeMenu()
  win.webContents.setWindowOpenHandler(() => ({ action: 'deny' }))
  win.webContents.on('will-navigate', (e) => e.preventDefault())
  win.webContents.session.setPermissionRequestHandler((_wc, _p, cb) => cb(false))
  if (process.env.SUPER_CLIP_HEADLESS !== '1') win.once('ready-to-show', () => win.show())
  win.on('close', (e) => {
    if (sessions.some((s) => s.busy)) {
      if (
        dialog.showMessageBoxSync(win, {
          message: '任务或文件传输仍在进行。退出可能中断本地任务，已产生的模型费用仍会结算。',
          buttons: ['继续等待', '退出'],
          cancelId: 0,
        }) === 0
      )
        e.preventDefault()
    }
  })
  win.loadFile(html)
}
if (!app.requestSingleInstanceLock()) app.quit()
else
  app.whenReady().then(() => {
    local = new Agent(home, update, {
      videos: process.env.SUPER_CLIP_HEADLESS === '1' ? path.join(home, 'videos') : app.getPath('videos'),
    })
    sessions = local.list()
    ipcMain.handle('request', (_event, method, args) => handle(method, args))
    create()
  })
app.on('window-all-closed', () => {
  local?.engine.close()
  app.quit()
})
