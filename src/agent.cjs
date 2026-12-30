const fs = require('node:fs')
const path = require('node:path')
const os = require('node:os')
const { randomUUID } = require('node:crypto')
const { LocalEngine, skill } = require('./local.cjs')
const { plan, describe } = require('./planner.cjs')
const downloader = require('./download.cjs')
const stages = {
  queued: '排队中',
  importing: '导入中',
  ready: '等待制作',
  running: '正在剪辑',
  verifying: '校验成片',
  completed: '制作结束',
  partial: '部分完成',
  blocked: '需要核实',
  failed: '制作失败',
}
const needsAction = ['repeat', 'confirm', 'check']
const endpoint = 'https://dashscope.aliyuncs.com/compatible-mode/v1'
const read = (file, fallback) => (fs.existsSync(file) ? JSON.parse(fs.readFileSync(file, 'utf8')) : fallback)
function save(file, data) {
  fs.mkdirSync(path.dirname(file), { recursive: true })
  fs.writeFileSync(file + '.tmp', JSON.stringify(data), { mode: 0o600 })
  fs.renameSync(file + '.tmp', file)
}
function safeFile(file) {
  return /\.(mp4|mov|mkv|m4v|webm)$/i.test(file) && fs.existsSync(file) && fs.lstatSync(file).isFile()
}
function defaults(videos = path.join(os.homedir(), 'Videos')) {
  const base = path.join(videos, 'Super Clip')
  return {
    input: path.join(base, '原片'),
    output: path.join(base, '成片'),
    model: process.env.SUPER_CLIP_MODEL || 'qwen-plus',
    endpoint: process.env.SUPER_CLIP_ENDPOINT || endpoint,
  }
}
function ready(status) {
  if (status.blockers.includes('ROOTS_NOT_CONFIGURED'))
    throw Error('工作台未授权素材目录。请在设置中查看接入说明，配置后在空闲时刷新工作台。')
  if (status.blockers.length) throw Error('剪辑工作台尚未就绪，需处理 ' + status.blockers.join('、'))
}
function selectEpisodes(folder, item) {
  const entries = fs
    .readdirSync(folder, { withFileTypes: true })
    .filter((e) => e.isFile() && safeFile(path.join(folder, e.name)))
  if (entries.some((e) => !/[.](mp4|mov)$/i.test(e.name)))
    throw Error('工作台只接受 MP4、MOV，请将其他视频先转换后再导入。')
  const ordered = entries
    .map((e) => ({ name: e.name, n: Number(path.parse(e.name).name.match(/\d+/g)?.at(-1)) }))
    .sort((a, b) => a.n - b.n)
  if (entries.length === 1 && !Number.isFinite(ordered[0].n)) ordered[0].n = 1
  const range = ordered.filter((e) => e.n >= (item.first ?? 0) && e.n <= (item.last ?? Infinity))
  if (
    !range.length ||
    range.length > 200 ||
    ordered.some((e) => !Number.isSafeInteger(e.n)) ||
    range.some((e, i) => e.n !== (item.first ?? range[0].n) + i) ||
    (item.last && range.at(-1).n !== item.last)
  )
    throw Error('请检查分集文件名，使用连续集号并确认所选范围有 1 至 200 集。')
  return range
}
async function stage(folder, item, root) {
  const rows = selectEpisodes(folder, item)
  const dest = path.join(root, path.basename(folder))
  await fs.promises.mkdir(dest, { recursive: true })
  for (const e of rows) {
    const src = path.join(folder, e.name),
      out = path.join(dest, 'E' + String(e.n).padStart(3, '0') + path.extname(e.name))
    await fs.promises.copyFile(src, out, fs.constants.COPYFILE_EXCL)
  }
}
class Agent {
  constructor(home, notify, deps = {}) {
    this.home = home
    this.notify = notify
    this.sessions = read(path.join(home, 'history.json'), [])
    const saved = read(path.join(home, 'settings.json'), {})
    this.config = deps.config || {
      ...defaults(deps.videos),
      ...Object.fromEntries(
        [
          'model',
          'endpoint',
          'input',
          'output',
          'ycHost',
          'ycPort',
          'ycUser',
          'ycDatabase',
          'ycTitles',
          'ycEpisodes',
        ]
          .filter((k) => saved[k] && (k !== 'input' || saved.output))
          .map((k) => [k, saved[k]]),
      ),
    }
    this.clipKey = ''
    this.ycPassword = ''
    this.engine =
      deps.engine ||
      new LocalEngine(
        home,
        () => this.config,
        () => this.editKey(),
      )
    this.llm = deps.plan || plan
    this.download = deps.downloader || downloader.create(home, () => this.ycEnv())
    this.key = ''
    for (const s of this.sessions) {
      if (!deps.engine && !s.local && (s.busy || needsAction.includes(s.state))) {
        s.state = 'idle'
        s.busy = false
        s.messages.push({
          role: 'assistant',
          text: '此为旧工作站会话，原有文件已保留。请在旧工作台核对未完成的批次。',
        })
      }
    }
    for (const s of this.sessions)
      if (s.busy) {
        s.busy = false
        s.state = s.request ? 'check' : 'idle'
        s.messages.push({
          role: 'assistant',
          text: s.request ? '上次会话中断，请核对原批次。' : '上次操作中断，请检查素材后继续。',
        })
      }
  }
  editKey() {
    return (
      this.clipKey || (this.config.endpoint === endpoint && this.key) || process.env.DASHSCOPE_API_KEY || ''
    )
  }
  ycEnv() {
    const c = this.config
    if (!c.ycHost) return {}
    return {
      YC_HOST: c.ycHost,
      YC_PORT: c.ycPort || '3306',
      YC_DATABASE: c.ycDatabase,
      YC_USER: c.ycUser,
      YC_PASSWORD: this.ycPassword,
      ...(c.ycTitles && { YC_TITLE_TABLE: c.ycTitles }),
      ...(c.ycEpisodes && { YC_EPISODE_TABLE: c.ycEpisodes }),
      YC_LOGIN_PATH: '',
    }
  }
  settings() {
    const c = this.config
    return {
      ...c,
      hasKey: Boolean(this.key || (c.endpoint === endpoint && process.env.DASHSCOPE_API_KEY)),
      hasClipKey: Boolean(this.editKey()),
      hasYCPassword: Boolean(this.ycPassword),
    }
  }
  configure({
    input,
    output,
    model,
    endpoint: url,
    key,
    clipKey,
    ycHost,
    ycPort,
    ycUser,
    ycPassword,
    ycDatabase,
    ycTitles,
    ycEpisodes,
  }) {
    if (this.sessions.some((s) => s.busy)) throw Error('请等待当前任务结束。')
    if (![input, output].every((p) => typeof p === 'string' && path.isAbsolute(p)) || !model?.trim())
      throw Error('请填写完整绝对路径和模型名称。')
    if (ycHost && (!ycDatabase || !ycUser || !/^\d{1,5}$/.test(ycPort || '3306') || Number(ycPort) > 65535))
      throw Error('请检查片源端口、数据库和用户名。')
    const parsed = new URL(url)
    if (
      parsed.username ||
      parsed.password ||
      parsed.search ||
      parsed.hash ||
      !(
        parsed.protocol === 'https:' ||
        (parsed.protocol === 'http:' && ['localhost', '127.0.0.1'].includes(parsed.hostname))
      )
    )
      throw Error('服务地址须为 HTTPS 或本机 HTTP。')
    this.key = key?.trim() || (url === this.config.endpoint ? this.key : '')
    this.clipKey = clipKey?.trim() || this.clipKey
    this.ycPassword =
      ycPassword ||
      (ycHost === this.config.ycHost && ycUser === this.config.ycUser && ycPort === this.config.ycPort
        ? this.ycPassword
        : '')
    this.config = {
      input,
      output,
      model: model.trim(),
      endpoint: url,
      ycHost,
      ycPort,
      ycDatabase,
      ycUser,
      ycTitles,
      ycEpisodes,
    }
    save(path.join(this.home, 'settings.json'), this.config)
    return this.settings()
  }
  list() {
    return this.sessions.map(({ id, name, state, busy, messages, progress, files, batch, folder }) => ({
      id,
      name,
      state,
      busy,
      messages,
      progress,
      batch,
      folder: folder && path.basename(folder),
      files: (files || []).map((f) => ({ name: path.basename(f), path: f })),
    }))
  }
  sync() {
    save(path.join(this.home, 'history.json'), this.sessions)
    this.notify(this.list())
  }
  message(s, text, reply = false) {
    s.messages.push({ role: 'assistant', text, reply })
    s.progress = ''
    this.sync()
  }
  async check() {
    const env = await this.download.run(skill, ['doctor'])
    await this.engine.doctor?.()
    const status = await this.engine.call('get_system_status')
    ready(status)
    return [
      env.missing.length ? '缺少 ' + env.missing.join('、') : '下载内核可用',
      env.YC_configured ? 'YC 已配置' : 'YC 未配置',
      status.device.toUpperCase() + ' 内置剪辑可用',
      this.editKey() ? '剪辑密钥已加载' : '未设置百炼剪辑密钥',
      this.settings().hasKey ? '调度密钥已加载' : '调度密钥未设置',
    ].join('，')
  }
  handle({ id, text, action, folder }) {
    let s = this.sessions.find((x) => x.id === id)
    if (!s) {
      if (!text || id) throw Error('找不到会话。')
      s = { id: randomUUID(), name: text.slice(0, 25), messages: [], state: 'idle', files: [] }
      this.sessions.unshift(s)
    }
    if (s.busy) throw Error('请等当前步骤完成。')
    if (action === 'cancel' && ['confirm', 'repeat'].includes(s.state)) {
      s.state = 'idle'
      this.message(s, '已取消计划，已保存的原片会保留。')
      return s.id
    }
    if (action) {
      if (!needsAction.includes(s.state) || s.state !== action) throw Error('此操作已失效。')
    } else {
      if (s.state === 'check') throw Error('请先核对原批次。')
      if (!text?.trim() || text.length > 3000) throw Error('请填写 1 至 3000 字的需求。')
      s.local = true
      s.messages.push({ role: 'user', text })
      if (folder) s.folder = folder
      s.request = s.batch = s.job = s.planId = s.slot = undefined
    }
    s.busy = true
    s.state = 'working'
    s.progress = '正在理解需求…'
    this.sync()
    this.execute(s, action)
      .catch((e) => {
        s.state = s.request ? 'check' : s.state === 'confirm' ? 'confirm' : 'idle'
        this.message(s, e.message + (s.request ? ' 请核对原批次，不要重新下单。' : ''))
      })
      .finally(() => {
        s.busy = false
        if (s.state === 'working') s.state = 'idle'
        s.progress = ''
        this.sync()
      })
    return s.id
  }
  async execute(s, action) {
    const c = this.config
    const progress = (text) => {
      s.progress = text
      this.sync()
    }
    if (action === 'check') {
      progress('核对原批次…')
      if (!s.batch) {
        const r = await this.engine.call('list_batches', { request_id: s.request })
        if (r.items.length !== 1) throw Error('尚未查到唯一提交回执。')
        s.batch = r.items[0].batch_id
      }
      return this.monitor(s, progress)
    }
    if (action === 'confirm') {
      if (this.engine instanceof LocalEngine && !this.editKey()) {
        s.state = 'confirm'
        throw Error('请在设置中填写百炼剪辑密钥。')
      }
      s.request = randomUUID()
      progress('正在提交已确认的计划…')
      const r = await this.engine.call('start_batch', { plan_id: s.planId, request_id: s.request })
      s.batch = r.batch_id
      this.sync()
      return this.monitor(s, progress)
    }
    if (!action) {
      const key = this.key || (c.endpoint === endpoint ? process.env.DASHSCOPE_API_KEY : '')
      const p = await this.llm(s.messages, s.folder && path.basename(s.folder), { ...c, key })
      if (p.reply) return this.message(s, p.reply, true)
      s.plan = p
      s.name = p.item.title
      if (!s.folder) this.message(s, '准备下载' + describe(p) + '。', true)
      s.root = path.join(c.input, randomUUID())
      s.job = path.join(this.home, 'jobs', path.basename(s.root) + '.json')
      fs.mkdirSync(path.dirname(s.job), { recursive: true })
      if (!p.downloadOnly) {
        progress('检查内置剪辑内核…')
        ready(await this.engine.call('get_system_status'))
      }
      if (s.folder) {
        progress('整理本地分集…')
        await stage(s.folder, p.item, s.root)
      } else {
        progress('检查下载环境与历史记录…')
        const check = await this.download.prepare(skill, s.job, p, s.root)
        if (check.action === 'history') return this.message(s, '已按要求跳过历史下载。')
        if (check.action === 'confirm-redownload') {
          s.state = 'repeat'
          s.slot = check.slot
          return this.message(
            s,
            '《' +
              p.item.title +
              '》有下载记录，历史有效集数 ' +
              check.records.map((r) => r.valid).join('、') +
              '，本次目录已有 ' +
              check.existing +
              ' 集。是否为这次任务重新下载？',
          )
        }
      }
    }
    if (!s.folder) {
      progress('正在查找可用分集…')
      const r = await this.download.download(skill, s.job, action === 'repeat' ? s.slot : null, progress)
      const dir = path.join(s.root, r.slot)
      this.message(s, '第 ' + r.first + ' 至 ' + r.last + ' 集已校验，共 ' + r.valid + ' 集。\n' + dir)
      if (s.plan.downloadOnly) {
        s.files.push(...selectEpisodes(dir, s.plan.item).map((e) => path.join(dir, e.name)))
        return
      }
    }
    progress('核对集序并预览制作计划…')
    const m = await this.engine.call('scan_directory', { root: s.root })
    if (m.group_count !== 1 || m.issue_count)
      throw Error('素材清单异常，请核对集序和目录权限。' + (m.summary.issues[0]?.code || ''))
    const preview = await this.engine.call('preview_batch', {
      manifest_id: m.manifest_id,
      defaults: s.plan.options,
    })
    if (!preview.accepted_count || preview.items[0].skip_reasons?.length)
      throw Error('素材不满足所选剪辑方式，混剪至少需要连续两集。')
    s.planId = preview.plan_id
    s.state = 'confirm'
    this.message(
      s,
      describe(s.plan) +
        '。\n已核对 ' +
        preview.items[0].episodeTotal +
        ' 集，最多产出 ' +
        preview.max_files +
        ' 条。剧情分析和选片会产生百炼费用，按实际用量结算。',
    )
  }
  async monitor(s, progress) {
    const batch_id = s.batch
    let b
    do {
      b = await this.engine.call('get_batch', { batch_id })
      progress((b.progress || stages[b.state] || b.state) + '，已校验 ' + (b.summary.verified ?? 0) + ' 条')
      if (b.settled || b.state === 'blocked') break
      await this.engine.call('wait_batch', { batch_id, after_revision: b.revision, timeout_s: 15 })
    } while (true)
    const rows = await this.engine.rows('list_outputs', { scope: { batch_id } })
    const files = rows.filter((r) => r.verified && r.path && safeFile(r.path)).map((r) => r.path)
    s.files = [...new Set([...s.files, ...files])]
    const cost = b.summary.costs?.estimated_cny
    const issues = b.state === 'completed' ? [] : await this.engine.rows('list_issues', { batch_id })
    const info = [
      stages[b.state],
      '本次已保存 ' + files.length + ' 条',
      cost != null ? '估算费用 ¥' + cost : '',
      ...new Set(issues.map((i) => i.code)),
    ].filter(Boolean)
    if (b.state === 'blocked') s.state = 'check'
    if (!files.length) info.push('未发现已校验的成片，请检查素材和模型配置')
    this.message(s, info.join('，') + '。')
  }
  file(id, index) {
    const file = this.sessions.find((s) => s.id === id)?.files[index]
    if (!file || !safeFile(file)) throw Error('文件已移动或不可用。')
    return file
  }
}
module.exports = { Agent, selectEpisodes, stage, safeFile }
