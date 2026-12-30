const test = require('node:test')
const assert = require('node:assert/strict')
const os = require('node:os')
const path = require('node:path')
const fs = require('node:fs')
const { randomUUID } = require('node:crypto')
const { Agent } = require('../src/agent.cjs')
const { counts, LocalEngine, environment } = require('../src/local.cjs')
function home(t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'portable-agent-'))
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }))
  return dir
}
const options = {
  mix: { mode: 'produce_n', count: 1 },
  highlights: { variants: ['highlight', 'prefixed'], target: { mode: 'fixed', count: 1 } },
}
test('download cache is not a series and a second real series is still rejected', async (t) => {
  const root = home(t)
  const engine = new LocalEngine(root, () => ({ output: root }), () => '')
  const input = path.join(root, 'input')
  const show = path.join(input, 'Example')
  const cache = path.join(input, '.short-download-cache')
  fs.mkdirSync(cache, { recursive: true })
  fs.writeFileSync(path.join(cache, 'chunk.mp4'), 'partial')
  await assert.rejects(engine.call('scan_directory', { root: input }), /未发现连续分集/)
  fs.mkdirSync(show)
  for (let i = 1; i <= 5; i++) fs.writeFileSync(path.join(show, `Example - E0${i}.mp4`), String(i))
  const manifest = await engine.call('scan_directory', { root: input })
  assert.equal(manifest.manifest_id, show)
  const preview = await engine.call('preview_batch', { ...manifest, defaults: options })
  assert.equal(preview.items[0].episodeTotal, 5)
  const plan = JSON.parse(fs.readFileSync(engine.file(preview.plan_id, 'plan'), 'utf8'))
  assert.equal(plan.first, 1)
  assert.equal(plan.files.length, 5)
  assert.equal(plan.quotas.total, 3)
  fs.mkdirSync(path.join(input, 'Other'))
  await assert.rejects(engine.call('scan_directory', { root: input }), /未发现连续分集/)
})
test('bounds match native windows and variant multiplicity', () => {
  assert.deepEqual(counts(options, 5), { mix: 1, high: 1, total: 3, invalid: false })
  assert.equal(counts(options, 1).invalid, true)
  assert.equal(counts({ mix: { mode: 'all' }, highlights: { variants: [] } }, 5).total, 9)
  assert.equal(
    counts({ mix: { mode: 'off' }, highlights: { variants: ['prefixed'], target: { mode: 'half' } } }, 5)
      .total,
    3,
  )
})
test('new installs and old settings both use the portable local engine, secrets remain in memory', (t) => {
  const root = home(t)
  fs.writeFileSync(
    path.join(root, 'settings.json'),
    JSON.stringify({ input: '/legacy', skill: '/old', engine: '/external' }),
  )
  const app = new Agent(root, () => {}, { videos: root })
  assert(app.engine instanceof LocalEngine)
  assert(!app.settings().engine && !app.settings().skill)
  assert(app.settings().input.startsWith(root))
  const cfg = {
    ...app.settings(),
    key: 'temporary-1',
    clipKey: 'temporary-2',
    ycHost: 'localhost',
    ycUser: 'user',
    ycPassword: 'temporary-3',
    ycDatabase: 'drama',
  }
  app.configure(cfg)
  assert(!JSON.stringify(app.settings()).includes('temporary-'))
  assert(!fs.readFileSync(path.join(root, 'settings.json'), 'utf8').includes('temporary-'))
  assert.equal(app.ycEnv().YC_PASSWORD, cfg.ycPassword)
  assert.equal(app.ycEnv().YC_TITLE_TABLE, undefined)
  app.configure({ ...cfg, ycTitles: 'shows', ycEpisodes: 'clips' })
  assert.equal(app.ycEnv().YC_TITLE_TABLE, 'shows')
  assert.equal(app.ycEnv().YC_EPISODE_TABLE, 'clips')
  app.configure({ ...cfg, ycHost: 'other', ycPassword: '' })
  assert.equal(app.ycEnv().YC_PASSWORD, '')
  assert.equal(environment().DASHSCOPE_API_KEY, undefined)
})
test('changed source stops before model and repeat receipt does not resubmit', async (t) => {
  const root = home(t),
    dir = path.join(root, 'input', 'Test')
  fs.mkdirSync(dir, { recursive: true })
  for (const n of [1, 2]) fs.writeFileSync(path.join(dir, 'E' + n + '.mp4'), 'original' + n)
  const engine = new LocalEngine(
    root,
    () => ({ output: root }),
    () => 'never-used',
  )
  const { manifest_id } = await engine.call('scan_directory', { root: path.dirname(dir) })
  const { plan_id, max_files } = await engine.call('preview_batch', { manifest_id, defaults: options })
  assert.equal(max_files, 3)
  fs.appendFileSync(path.join(dir, 'E1.mp4'), 'changed')
  const request_id = randomUUID()
  const batch = await engine.call('start_batch', { plan_id, request_id })
  await engine.queue
  assert.deepEqual(await engine.call('start_batch', { plan_id, request_id }), batch)
  const r = await engine.call('get_batch', batch)
  assert.equal(r.state, 'failed')
  assert.match(r.issues[0].code, /分集已改变/)
  assert.equal(r.outputs.length, 0)
})
test('preview uses the episode number in the filename stem, ignoring the 4 in mp4', async (t) => {
  const root = home(t)
  const engine = new LocalEngine(root, () => ({ output: root }), () => '')
  for (const [file, first] of [['E001.mp4', 1], ['Show 2026 - E12.MP4', 12], ['E003.mov', 3]]) {
    const dir = path.join(root, String(first))
    fs.mkdirSync(dir)
    fs.writeFileSync(path.join(dir, file), 'sample')
    const { plan_id } = await engine.call('preview_batch', { manifest_id: dir, defaults: options })
    const plan = JSON.parse(fs.readFileSync(engine.file(plan_id, 'plan'), 'utf8'))
    assert.equal(plan.first, first)
  }
})
test('missing credentials keep a plan confirmable and do not create a receipt', async (t) => {
  const dir = home(t)
  const engine = new LocalEngine(
    dir,
    () => ({ output: dir }),
    () => '',
  )
  const request_id = randomUUID()
  const plan_id = randomUUID()
  fs.writeFileSync(engine.file(plan_id, 'plan'), '{}')
  await assert.rejects(engine.call('start_batch', { request_id, plan_id }), /密钥/)
  assert.deepEqual(await engine.call('list_batches', { request_id }), { items: [] })
})
