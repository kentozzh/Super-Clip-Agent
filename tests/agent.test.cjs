const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs'),
  os = require('node:os'),
  path = require('node:path')
const { setTimeout: delay } = require('node:timers/promises')
const { Agent, selectEpisodes } = require('../src/agent.cjs')
const { plan, validate } = require('../src/planner.cjs')
const { receive, Rate } = require('../src/remote.cjs')

const dir = () => fs.mkdtempSync(path.join(os.tmpdir(), 'superclip-'))
async function until(agent, id) {
  for (let n = 0; n < 300; n++) {
    const s = agent.list().find((x) => x.id === id)
    if (s && !s.busy) return s
    await delay(5)
  }
  assert.fail('agent timeout')
}
function scenario({ repeat = false, unknown = false, downloadOnly = false } = {}) {
  const home = dir(),
    calls = []
  const config = { input: home, engine: home, model: 'example', endpoint: 'http://localhost' }
  const output = path.join(home, 'clip.mp4')
  fs.writeFileSync(output, 'approved')
  const engine = {
    async call(name, args) {
      calls.push(name)
      switch (name) {
        case 'get_system_status':
          return { blockers: [] }
        case 'scan_directory':
          return { manifest_id: 'm', group_count: 1, issue_count: 0 }
        case 'preview_batch':
          return { plan_id: 'p', accepted_count: 1, items: [{ episodeTotal: 1 }], max_files: 2 }
        case 'start_batch':
          assert.equal(args.plan_id, 'p')
          if (unknown) throw Error('lost')
          return { batch_id: 'b' }
        case 'list_batches':
          assert.match(args.request_id, /^[0-9a-f-]{36}$/)
          return { items: [{ batch_id: 'b' }] }
        case 'get_batch':
          return { state: 'completed', settled: true, summary: { verified: 1 } }
      }
    },
    async rows() {
      return [
        { verified: false, path: output },
        { verified: true, path: output },
        { verified: true, path: 'gone.mp4' },
      ]
    },
  }
  let folder
  const downloader = {
    async prepare(skill, job, p, root) {
      folder = path.join(root, '样片')
      return {
        action: repeat ? 'confirm-redownload' : 'resolve',
        records: [{ valid: 2 }],
        existing: 0,
        slot: '样片',
      }
    },
    async download(skill, job, slot) {
      assert.equal(slot, repeat ? '样片' : null)
      calls.push('download')
      fs.mkdirSync(folder, { recursive: true })
      fs.writeFileSync(path.join(folder, '样片 - E01.mp4'), 'file')
      return { slot: '样片', first: 1, last: 1, valid: 1 }
    },
  }
  const deps = {
    config,
    engine,
    downloader,
    plan: async () => validate({ title: '样片', highlight: 2, downloadOnly }, '样片'),
  }
  return { agent: new Agent(home, () => {}, deps), calls, home, deps }
}
test('strict planner preserves title and approved fields only', async () => {
  const p = await plan(
    [{ role: 'user', text: '下载《夏天》前8集混剪3条' }],
    null,
    { key: 'test', model: 'm', endpoint: 'https://model.invalid' },
    async (url, opts) => {
      assert.equal(url, 'https://model.invalid/chat/completions')
      assert.equal(opts.redirect, 'error')
      return {
        ok: true,
        json: async () => ({
          choices: [
            {
              message: {
                content: JSON.stringify({
                  title: '夏天',
                  last: 8,
                  mix: 3,
                  root: 'bad',
                  command: 'bad',
                  confirmed: true,
                }),
              },
            },
          ],
        }),
      }
    },
  )
  assert.deepEqual(p.item, { title: '夏天', last: 8 })
  assert.deepEqual(p.options.mix, { mode: 'produce_n', count: 3 })
  assert.deepEqual(p.options.highlights.variants, [])
  assert.equal(p.confirmed, undefined)
  assert.ok(validate({ title: '捏造' }, '原名').reply)
  assert.throws(() => validate({ title: '夏天', last: 0 }, '夏天'))
  assert.deepEqual(validate({ title: '夏天', onlyPrefixed: true }, '夏天').options.highlights.variants, [
    'prefixed',
  ])
})
test('repeat and fee approval are distinct, only verified files are shown', async () => {
  const { agent, calls } = scenario({ repeat: true })
  const id = agent.handle({ text: '样片' })
  assert.equal((await until(agent, id)).state, 'repeat')
  assert.ok(!calls.includes('download'))
  assert.throws(() => agent.handle({ id, action: 'confirm' }))
  agent.handle({ id, action: 'repeat' })
  assert.equal((await until(agent, id)).state, 'confirm')
  assert.ok(!calls.includes('start_batch'))
  agent.handle({ id, action: 'confirm' })
  assert.throws(() => agent.handle({ id, action: 'confirm' }))
  const s = await until(agent, id)
  assert.equal(s.files.length, 1)
  assert.equal(s.files[0].name, 'clip.mp4')
})
test('lost acknowledgement after restart uses request_id without resubmission', async () => {
  const { agent, calls, home, deps } = scenario({ unknown: true })
  const id = agent.handle({ text: '样片' })
  await until(agent, id)
  agent.handle({ id, action: 'confirm' })
  assert.equal((await until(agent, id)).state, 'check')
  const next = new Agent(home, () => {}, deps)
  next.handle({ id, action: 'check' })
  assert.equal((await until(next, id)).files.length, 1)
  assert.equal(calls.filter((x) => x === 'start_batch').length, 1)
})
test('download-only never contacts editing engine', async () => {
  const { agent, calls } = scenario({ downloadOnly: true })
  const id = agent.handle({ text: '仅下载样片' })
  assert.equal((await until(agent, id)).files.length, 1)
  assert.deepEqual(calls, ['download'])
})
test('cancel prevents paid submission', async () => {
  const { agent, calls } = scenario()
  const id = agent.handle({ text: '样片' })
  await until(agent, id)
  agent.handle({ id, action: 'cancel' })
  assert.throws(() => agent.handle({ id, action: 'confirm' }))
  assert.ok(!calls.includes('start_batch'))
})
test('folder selection enforces unique contiguous episode numbers', () => {
  const root = dir()
  for (const n of [5, 6, 8]) fs.writeFileSync(path.join(root, 'episode' + n + '.mp4'), 'test')
  assert.deepEqual(
    selectEpisodes(root, { first: 5, last: 6 }).map((x) => x.n),
    [5, 6],
  )
  assert.throws(() => selectEpisodes(root, {}))
})
test('remote file resumes partial; rate backs off at third failure', async () => {
  const target = path.join(dir(), 'test.mp4')
  fs.writeFileSync(target + '.part', 'a')
  const rate = new Rate()
  await receive(
    { call: async (_, a) => ({ bytes: Buffer.from('abc'.slice(a.offset)).toString('base64'), size: 3 }) },
    's',
    0,
    target,
    rate,
  )
  assert.equal(fs.readFileSync(target, 'utf8'), 'abc')
  rate.start = Date.now() - 1000
  rate.bytes = 10e6
  rate.retry()
  rate.retry()
  assert.equal(rate.limit, 0)
  rate.retry()
  assert.ok(rate.limit > 7e6 && rate.limit <= 8e6)
  rate.at = Date.now() - 301000
  await rate.charge(1, Date.now())
  assert.equal(rate.limit, 0)
})
