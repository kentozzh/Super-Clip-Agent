const fs = require('node:fs')
const path = require('node:path')
const { randomUUID, createHash } = require('node:crypto')
const { spawn } = require('node:child_process')
const { createInterface } = require('node:readline')
const root = path.resolve(__dirname, '..')
const kernels = path.join(root, 'kernels')
const packaged =
  path.basename(root) === 'app' && path.basename(path.dirname(root)).toLowerCase() === 'resources'
const runtime = packaged
  ? path.resolve(root, '../runtime')
  : path.join(root, '.build/runtime', process.platform + '-' + process.arch)
const python = path.join(runtime, 'python', process.platform === 'win32' ? 'python.exe' : 'bin/python3.11')
const bin = path.join(runtime, 'bin')
const skill = path.join(kernels, 'download')
const required = [
  python,
  path.join(kernels, 'worker.py'),
  path.join(skill, 'scripts/short.mjs'),
  ...['ffmpeg', 'ffprobe'].map((f) => path.join(bin, f + (process.platform === 'win32' ? '.exe' : ''))),
  path.join(runtime, '.cache/models/faster-whisper-base.en/model.bin'),
]
const validate = () => {
  if (required.some((f) => !fs.existsSync(f))) throw Error('应用的运行文件不完整，请重新解压完整安装包。')
}
function environment() {
  const env = { ...process.env }
  for (const k of Object.keys(env))
    if (/^(PATH$|PYTHON|YC_|DASHSCOPE_|QWEN_|CLIPPER_|AUTO_CLIP_|MAC_|ELECTRON_RUN_AS_NODE)/i.test(k))
      delete env[k]
  return {
    ...env,
    PATH: bin + path.delimiter + process.env.PATH,
    PYTHONPATH: kernels,
    PYTHONUTF8: '1',
    PYTHONDONTWRITEBYTECODE: '1',
    PYTHONNOUSERSITE: '1',
    HF_HUB_OFFLINE: '1',
    HF_HUB_DISABLE_TELEMETRY: '1',
    NO_ALBUMENTATIONS_UPDATE: '1',
    OMP_NUM_THREADS: '1',
    OPENBLAS_NUM_THREADS: '1',
    CLIPPER_WINDOW_WORKERS: '1',
    CLIPPER_REVIEW_PREFETCH: '0',
    CLIPPER_MEDIA_TIMEOUT_SECONDS: '7200',
    SUPER_CLIP_PYTHON: python,
  }
}
function worker(spec, key, notify) {
  validate()
  return new Promise((resolve, reject) => {
    const env = environment()
    if (key) env.DASHSCOPE_API_KEY = key
    const p = spawn(python, ['-sPB', '-X', 'utf8', path.join(kernels, 'worker.py')], {
      cwd: runtime,
      env,
      windowsHide: true,
      stdio: ['pipe', 'pipe', 'pipe'],
    })
    let reason = '',
      failure
    const errors = createInterface({ input: p.stderr })
    errors.on('line', (line) => {
      const m = line.match(/^(\w+(?:Error|Exception)):/)
      if (m) reason = '（' + m[1] + '）'
    })
    p.on('error', () => reject(Error('内置 Python 启动失败。')))
    p.stdin.on('error', () => {})
    createInterface({ input: p.stdout }).on('line', (line) => {
      let row
      try {
        row = JSON.parse(line)
      } catch {
        return
      }
      try {
        if (row && typeof row === 'object') notify(row)
      } catch (e) {
        failure = e
      }
    })
    p.on('close', (code) =>
      failure
        ? reject(failure)
        : code === 0
          ? resolve()
          : reject(Error('内置剪辑进程退出' + reason + '，请检查磁盘空间和模型配置。')),
    )
    p.stdin.end(JSON.stringify(spec))
  })
}
async function digest(file) {
  const hash = createHash('sha256')
  for await (const buf of fs.createReadStream(file)) hash.update(buf)
  return hash.digest('hex')
}
function counts(options, n) {
  const mix = options.mix,
    high = options.highlights
  const available = [2, 3, 4].reduce((a, w) => a + Math.max(0, n - w + 1), 0)
  const total = mix.mode === 'off' ? 0 : Math.min(available, mix.count ?? available)
  const t = high.target
  const count = !high.variants.length
    ? 0
    : t.mode === 'episodes'
      ? n
      : t.mode === 'half'
        ? Math.ceil(n / 2)
        : t.count
  return {
    mix: total,
    high: count,
    total: total + count * high.variants.length,
    invalid: mix.mode !== 'off' && !available,
  }
}
function save(file, data) {
  fs.writeFileSync(file + '.tmp', JSON.stringify(data), { mode: 0o600 })
  fs.renameSync(file + '.tmp', file)
}
const load = (file) => JSON.parse(fs.readFileSync(file, 'utf8'))
const ordered = (dir) =>
  fs
    .readdirSync(dir)
    .filter((n) => /\.(mp4|mov)$/i.test(n))
    .sort((a, b) => a.localeCompare(b, 'en', { numeric: true }))
    .map((n) => path.join(dir, n))
class LocalEngine {
  constructor(home, settings, key) {
    this.home = path.join(home, 'local-jobs')
    fs.mkdirSync(this.home, { recursive: true })
    this.settings = settings
    this.key = key
    this.queue = Promise.resolve()
    this.pending = new Map()
  }
  file(id, type) {
    if (!/^[0-9a-f-]{36}$/i.test(id)) throw Error('批次编号无效。')
    return path.join(this.home, id + '.' + type + '.json')
  }
  async doctor() {
    let ok = false
    await worker({ action: 'check' }, null, (r) => {
      if (r.ready) ok = true
    })
    if (!ok) throw Error('剪辑内核自检失败。')
  }
  async call(name, a = {}) {
    switch (name) {
      case 'get_system_status':
        validate()
        return { blockers: [], device: 'cpu' }
      case 'scan_directory': {
        const groups = fs
          .readdirSync(a.root, { withFileTypes: true })
          .filter((e) => e.isDirectory() && e.name !== '.short-download-cache')
        const dir = groups.length === 1 && path.join(a.root, groups[0].name)
        if (!dir || !ordered(dir).length) throw Error('未发现连续分集。')
        return { manifest_id: dir, group_count: 1, issue_count: 0 }
      }
      case 'preview_batch': {
        const files = ordered(a.manifest_id),
          quotas = counts(a.defaults, files.length)
        const id = randomUUID()
        const first = Number(path.parse(files[0]).name.match(/\d+/g)?.at(-1) ?? 1)
        const hashes = []
        for (const f of files) hashes.push(await digest(f))
        save(this.file(id, 'plan'), {
          files,
          hashes,
          first,
          quotas,
          variants: a.defaults.highlights.variants,
        })
        return {
          plan_id: id,
          accepted_count: quotas.invalid ? 0 : 1,
          items: [{ episodeTotal: files.length }],
          max_files: quotas.total,
        }
      }
      case 'start_batch': {
        const id = a.request_id,
          file = this.file(id, 'result')
        if (fs.existsSync(file)) return { batch_id: id }
        const plan = load(this.file(a.plan_id, 'plan'))
        const key = this.key()
        if (!key) throw Error('请先设置百炼剪辑密钥。')
        const row = { state: 'queued', summary: { verified: 0 }, outputs: [], issues: [], settled: false }
        save(file, row)
        this.queue = this.queue
          .then(() => this.execute(id, plan, key, row))
          .catch((e) => {
            row.state = 'failed'
            row.settled = true
            row.issues.push({ code: e.message })
            save(file, row)
          })
          .finally(() => this.pending.delete(id))
        this.pending.set(id, this.queue)
        return { batch_id: id }
      }
      case 'list_batches':
        return { items: fs.existsSync(this.file(a.request_id, 'result')) ? [{ batch_id: a.request_id }] : [] }
      case 'get_batch': {
        const row = load(this.file(a.batch_id, 'result'))
        if (!row.settled && !this.pending.has(a.batch_id)) {
          row.state = row.outputs.length ? 'partial' : 'failed'
          row.settled = true
          row.issues.push({ code: '上次制作中断，已保留完成的文件，未自动重新计费' })
          save(this.file(a.batch_id, 'result'), row)
        }
        return row
      }
      case 'wait_batch':
        return new Promise((resolve) => setTimeout(resolve, 1200))
      default:
        throw Error('未知的本地操作。')
    }
  }
  async execute(id, plan, key, row) {
    const file = this.file(id, 'result')
    const title = path.basename(path.dirname(plan.files[0]))
    const out = path.join(this.settings().output, title, id)
    const work = path.join(this.home, id)
    const { quotas, first, files, variants } = plan
    for (const [i, f] of files.entries())
      if ((await digest(f)) !== plan.hashes[i]) throw Error('分集已改变，已停止提交。')
    row.state = 'running'
    save(file, row)
    let cost = 0,
      priced = true
    const notify = (r) => {
      if (r.progress) row.progress = r.progress
      if (r.file) {
        if (path.dirname(r.file) !== out || !fs.statSync(r.file).size) throw Error('成片路径异常。')
        row.outputs.push({ verified: true, path: r.file, variant: r.variant })
        row.summary.verified = row.outputs.length
      }
      if (r.issue) row.issues.push({ code: r.issue })
      if ('cost' in r) {
        if (r.cost == null) priced = false
        cost += Number(r.cost || 0)
        row.summary.costs = { estimated_cny: priced ? Number(cost.toFixed(8)) : null }
      }
      if (r.guard) row.openingGuardMs = r.guard
      save(file, row)
    }
    const spec = { first, files, out, work }
    if (quotas.mix) await worker({ ...spec, action: 'mix', count: quotas.mix }, key, notify)
    if (quotas.high)
      await worker({ ...spec, action: 'highlights', count: quotas.high, variants }, key, notify)
    row.state = row.outputs.length === quotas.total ? 'completed' : row.outputs.length ? 'partial' : 'failed'
    row.settled = true
    delete row.progress
    save(file, row)
  }
  async rows(name, a) {
    const row = await this.call('get_batch', a.scope || a)
    return name === 'list_outputs' ? row.outputs : row.issues
  }
  close() {}
}
module.exports = { LocalEngine, skill, environment, counts, worker }
