import test from 'node:test'
import assert from 'node:assert/strict'
import { Readable } from 'node:stream'
import { execFileSync } from 'node:child_process'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { config, key, inventory, plan, verify, save, wanted, name } from '../scripts/core.mjs'
import { yc, ycConfigured, resolve, watchPage } from '../scripts/sources.mjs'
import { Meter, Transport, download, playlist } from '../scripts/media.mjs'

function fixture(t) {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'short-test-'))
  t.after(() => fs.rmSync(dir, { recursive: true, force: true }))
  return dir
}
function response(data, code = 200, headers = {}) {
  return Object.assign(Readable.from([data]), {
    statusCode: code,
    headers: { 'content-length': String(data.length), ...headers },
  })
}
test('history, incomplete titles, slots and variants', (t) => {
  const root = fixture(t)
  const c = config({
    root,
    prefix: 'h',
    start: 2,
    items: ["Sample's Cut", 'Sample’s Cut', "Sample's Cut 2", "Sample's Cut (Dubbed)", 'A:B', 'A'],
  })
  const h = [
    { title: 'Sample’s Cut', complete: true },
    { title: 'A:B', complete: false },
  ]
  fs.mkdirSync(path.join(root, 'A'))
  fs.writeFileSync(path.join(root, 'A', 'old.txt'), 'keep')
  const p = plan(c, h, [])
  assert.deepEqual(
    p.map((x) => x.action),
    ['confirm-redownload', 'batch-repeat', 'resolve', 'resolve', 'resolve', 'occupied'],
  )
  assert.equal(p[4].slot, 'A - B')
  assert.equal(name('A:B', 4), 'A - B - E04.mp4')
  assert.deepEqual(wanted({ tail: 3 }, 5), [3, 4, 5])
  assert.throws(() => config({ items: [{ title: 'A', slot: '../v1' }] }))
  assert.throws(() => config({ items: [{ title: 'A', id: 9007199254740993 }] }))
})
const demo = { YC_SCHEMA_FILE: fileURLToPath(new URL('../../../config/yc-schema.example.json', import.meta.url)) }
test('YC ambiguous records do not resolve, NULL does not shift', () => {
  const title = "Sample's Title"
  const o = { title, key: key(title) }
  const a = ['9007199254740993', title, '3', 'en-US']
  assert.equal(yc(o, () => [a, ['2', title, '8', 'en-US']], demo).matches.length, 2)
  const x = yc(o, (q) => {
    assert.ok(q.startsWith('SELECT ') && !q.includes(title))
    return q.includes(' ORDER BY ')
      ? [
          [1, 'https://cdn.example/a', 'NULL'],
          [2, 'NULL', 'NULL'],
          [3, 'https://cdn.example/c', 'NULL'],
        ]
      : [a]
  }, demo)
  assert.equal(x.id, a[0])
  assert.deepEqual(x.links[2], [])
  assert.equal(x.links[3][0].type, 'mp4')
})
test('YC maps both queries and honors table overrides', () => {
  const env = { ...demo, YC_DATABASE: 'demo', YC_LOGIN_PATH: 'demo', YC_TITLE_TABLE: 'shows', YC_EPISODE_TABLE: 'clips' }
  assert.equal(ycConfigured(env), true)
  const calls = []
  const query = (q) => {
    calls.push(q)
    return calls.length === 1 ? [['7', 'Demo', '1', 'en']] : [['1', 'NULL', 'https://example.org/a']]
  }
  const result = yc({ id: '7', title: 'Demo', key: 'demo', locale: 'en' }, query, env)
  assert.deepEqual(calls, [
    "SELECT catalog_key,display_name,part_total,language_tag FROM shows WHERE catalog_key='7'",
    "SELECT part_number,download_link,playlist_link FROM clips WHERE catalog_ref='7' ORDER BY part_number",
  ])
  assert.equal(result.links[1][0].type, 'hls')
  yc({ title: 'Demo', key: 'demo' }, query, demo)
  assert.match(calls[2], / FROM demo_catalog WHERE display_name IN \(CONVERT\(0x44656d6f USING utf8mb4\)\)$/)
})
test('YC fails before querying for missing or unsafe schema identifiers', (t) => {
  const env = { YC_SCHEMA_FILE: path.join(fixture(t), 'schema.json'), YC_DATABASE: 'demo', YC_LOGIN_PATH: 'demo' }
  const attempt = () => yc({ title: 'Demo' }, () => assert.fail('unexpected query'), env)
  assert.throws(attempt, /^Error: YC schema unavailable$/)
  const schema = JSON.parse(fs.readFileSync(demo.YC_SCHEMA_FILE, 'utf8'))
  for (const invalid of [null, 'x'.repeat(65), 'a,b', 'a FROM b', 'a.b', ['abc']]) {
    save(env.YC_SCHEMA_FILE, { ...schema, parts: { ...schema.parts, position: invalid } })
    assert.equal(ycConfigured(env), false)
    assert.throws(attempt, /^Error: YC schema invalid$/)
  }
  save(env.YC_SCHEMA_FILE, schema)
  env.YC_TITLE_TABLE = 'demo;'
  assert.throws(attempt, /^Error: YC schema invalid$/)
})
test('source conflicts and HLS gates', async () => {
  const b =
    '<title>Title – Watch All 2 Episodes Free</title>{"number":1,"streamUrl":"https://test.example/1"}{"number":2,"streamUrl":"https://test.example/2"}'
  assert.equal(watchPage(b, 'Title').length, 2)
  assert.throws(() => watchPage(b.replace('"number":1', '"number":2'), 'Title'))
  assert.throws(() => watchPage(b, 'Another'))
  const net = {
    buffer: async (u) => ({
      data: Buffer.from(
        u.includes('watchdrama')
          ? b
          : u.includes('/api/')
            ? '[{"urls":["https://example.org/flickreels/20/ep1.m3u8"]}]'
            : '<title>Title Full Episodes Free | DramaDog</title>/api/eps/123',
      ),
    }),
  }
  const o = config({ items: ['Title'] }).items[0]
  const r = await resolve(net, { mode: 'external' }, o)
  assert.deepEqual(r.counts, [1, 2])
  const p = '#EXTM3U\n#EXTINF:3,\na.ts\n#EXT-X-ENDLIST'
  assert.throws(() => playlist(p + '\n#EXT-X-KEY:METHOD=AES-128', 'https://example.org/x'))
  assert.throws(() => playlist(p.replace('#EXT-X-ENDLIST', ''), 'https://example.org/x'))
})
test('default is unlimited, tracks bytes without pacing and restores unlimited after two reductions', async () => {
  const c = config({ items: ['Example'] })
  assert.equal(c.rate, Infinity)
  assert.equal(config({ items: ['Example'], mbps: 7 }).rate, 7)
  const m = new Meter(c.rate, 0)
  await m.charge(2000)
  assert.equal(m.bytes, 2000)
  assert.equal(m.next, 0)
  const batch = new Meter(c.rate, 0)
  batch.record(20e6, 500)
  batch.retry(800)
  batch.retry(900)
  assert.equal(batch.cap, Infinity)
  batch.retry(1000)
  assert.equal(batch.cap, 16e6)
  for (const time of [1100, 1200, 1300]) batch.retry(time)
  assert.equal(batch.cap, 12.8e6)
  batch.tick(301300)
  assert.equal(batch.cap, 16e6)
  batch.tick(601300)
  assert.equal(batch.cap, Infinity)
  assert.equal(batch.totalDisconnects, 6)
  assert.equal(batch.totalBytes, 20e6)
  assert.deepEqual(batch.stack, [])
})

test('third disconnect uses recent throughput, then 80% of previous cap, restore every five minutes', () => {
  const m = new Meter(10, 0)
  const other = new Meter(6, 0)
  m.record(120e6, 5000)
  m.tick(15000)
  // The last logged rate was 8 MB/s, but the latest 15 s average is 5 MB/s.
  m.record(75e6, 24000)
  m.retry(28000)
  m.retry(29000)
  assert.equal(m.cap, 10e6)
  m.retry(30000)
  assert.equal(m.cap, 4e6)
  assert.equal(m.retries, 0)
  for (const time of [30100, 30200, 30300]) m.retry(time)
  assert.equal(m.cap, 3.2e6)
  assert.deepEqual(m.stack, [10e6, 4e6])
  assert.equal(other.cap, 6e6)
  assert.equal(other.retries, 0)
  m.retry(50000)
  m.tick(349999)
  assert.equal(m.cap, 3.2e6)
  m.tick(350000)
  assert.equal(m.cap, 4e6)
  assert.equal(m.retries, 0)
  m.tick(649999)
  assert.equal(m.cap, 4e6)
  m.tick(650000)
  assert.equal(m.cap, 10e6)
  assert.deepEqual(m.stack, [])
})

test('1 MB/s floor, low original cap and low actual speed remain stable', () => {
  for (const [cap, speed, expected] of [[10, 1.2, 1], [10, 1, 10], [10, 0.9, 10], [0.8, 0.8, 0.8]]) {
    const m = new Meter(cap, 0)
    m.record(speed * 1e6, 500)
    for (const t of [800, 900, 1000]) m.retry(t)
    assert.equal(m.cap, expected * 1e6)
    m.tick(301000)
    assert.equal(m.cap, cap * 1e6)
  }
})

test('slow transfers do not trigger an extra cut, retries at recovery start a new interval', () => {
  const m = new Meter(6, 0)
  m.record(5e6, 500)
  for (const t of [800, 900, 1000]) m.retry(t)
  assert.equal(m.cap, 4e6)
  m.record(9e6, 18000)
  for (const t of [19000, 19500, 20000]) m.retry(t)
  assert.equal(m.cap, 4e6)
  m.retry(320000)
  assert.equal(m.cap, 6e6)
  assert.equal(m.retries, 1)
})

test('HTTP retries do not count as disconnects', async () => {
  const meter = new Meter(6)
  const net = new Transport(meter)
  let calls = 0
  await net.attempt(async () => {
    if (!calls++) throw Error('HTTP 503')
  })
  assert.equal(calls, 2)
  assert.equal(meter.retries, 0)
  assert.equal(meter.totalDisconnects, 0)
  assert.equal(meter.stack.length, 0)
})

test('MP4 checkpoint, If-Range and HLS TS with subtitle, no external requests', async (t) => {
  const root = fixture(t),
    cache = path.join(root, 'cache')
  const o = config({ root, items: ['Fixture'] }).items[0]
  const clip = path.join(root, 'example.mp4')
  const ts = path.join(root, 'example.ts')
  const ff = (args) =>
    execFileSync('ffmpeg', ['-v', 'error', '-nostdin', ...args], { windowsHide: true })
  ff([
    '-f',
    'lavfi',
    '-i',
    'color=c=red:s=160x90:r=24',
    '-f',
    'lavfi',
    '-i',
    'sine=frequency=330',
    '-t',
    '2',
    '-c:v',
    'libx264',
    '-c:a',
    'aac',
    clip,
  ])
  ff(['-i', clip, '-c', 'copy', '-f', 'mpegts', ts])
  const data = fs.readFileSync(clip),
    url = 'https://example.org/clip.mp4'
  let calls = 0
  const net = new Transport(new Meter(5), async (u, h) => {
    calls++
    if (u === url) {
      const pos = Number(h.Range.match(/\d+/)[0])
      if (calls === 2) throw Error('simulate stop')
      if (pos) assert.equal(h['If-Range'], '"v1"')
      const end = pos ? data.length : 100
      return response(data.subarray(pos, end), 206, {
        'content-range': 'bytes ' + pos + '-' + (end - 1) + '/' + data.length,
        etag: '"v1"',
      })
    }
    if (u.endsWith('.vtt'))
      return response(Buffer.from('WEBVTT\n\n00:00:00.100 --> 00:00:01.000\nSample\n'))
    if (String(u).endsWith('.ts')) return response(fs.readFileSync(ts))
    return Object.assign(response(Buffer.from('#EXTM3U\n#EXTINF:2,\nclip.ts\n#EXT-X-ENDLIST')), {
      finalURL: u,
    })
  })
  await assert.rejects(download(net, o, 1, { url }, cache), /simulate stop/)
  assert.equal(inventory(root).length, 0)
  await download(net, o, 1, { url }, cache)
  assert.deepEqual(fs.readFileSync(path.join(o.dir, name(o.title, 1))), data)
  await download(
    net,
    { ...o, sub: 'spa' },
    2,
    { type: 'hls', url: 'https://example.org/index.m3u8', subtitle: 'https://example.org/sub.vtt' },
    cache,
  )
  fs.copyFileSync(clip, path.join(o.dir, name(o.title, 3)))
  const result = await verify(o, 4, inventory(root))
  assert.deepEqual(result.duplicates, [[1, 3]])
  assert.deepEqual(result.missing, [4])
  assert.equal(result.valid, 2)
  const file = path.join(root, 'source.json')
  save(file, { title: o.title, count: 2, episodes: [{ ep: 2, type: 'mp4', url }] })
  const r = await resolve(net, { mode: 'manifest' }, { ...o, manifest: file })
  assert.equal(r.links[2][0].url, url)
})

test('Narto adapter retains unavailable gaps and resolves subtitles', async () => {
  const { runInNewContext } = await import('node:vm')
  const code = fs.readFileSync(new URL('../scripts/narto-page.js', import.meta.url), 'utf8')
  const list = [
    { number: 1, is_playable: false },
    { number: 2, is_playable: true, play_url: 'https://cdn.example/2.m3u8', subtitle_url: '/es/2.vtt' },
  ]
  const adapter = runInNewContext('(' + code + ')', {
    URL,
    location: new URL('https://narto-drama.com/detail/watch/sample/1?lang=es-ES'),
    document: {
      title: 'Sample',
      scripts: [{ textContent: 'episodeItemsRaw = ' + JSON.stringify(list) + ';' }],
    },
  })
  const result = adapter()
  assert.equal(result.count, 2)
  assert.equal(result.episodes[0].ep, 2)
  assert.equal(result.episodes[0].subtitle, 'https://narto-drama.com/es/2.vtt')
})

test('prior downloads require current per-slot approval, even after removal', (t) => {
  const root = fixture(t)
  const h = [
    { title: 'Full', complete: true, total: 10, valid: 10 },
    { title: 'Partial', valid: 2, total: 5, complete: false },
    { title: 'Range', rangeOK: true, first: 1, last: 2, total: 7 },
    { title: 'Requested', valid: 0 },
  ]
  const items = [{ title: 'Full', redownload: true }, 'Partial', 'Range', 'Requested', 'New']
  const c = config({ root, skip: false, items })
  const actions = (approved) => plan(c, h, inventory(root), approved).map(p => p.action)
  const pending = 'confirm-redownload'
  assert.deepEqual(actions(), [pending, pending, pending, 'resolve', 'resolve'])
  assert.deepEqual(actions(new Set(['Partial'])), [pending, 'resolve', pending, 'resolve', 'resolve'])
  assert.equal(actions()[1], pending)
  fs.mkdirSync(path.join(root, 'Full'))
  fs.writeFileSync(path.join(root, 'Full', name('Full', 1)), 'existing')
  assert.equal(actions()[0], pending)
  fs.writeFileSync(path.join(root, 'Full', 'unrelated.txt'), 'keep')
  assert.equal(actions(new Set(['Full']))[0], 'occupied')
  assert.equal(plan(config({ root, items, skip: true }), h, [])[0].action, 'history')
})

test('automatic folders use titles and keep old numbered folders discoverable', (t) => {
  const root = fixture(t)
  const title = "The Queen's Modern Man"
  const dubbed = 'É Bilionário[dublado]'
  const c = config({ root, start: 28, items: [title, title, dubbed, 'CON', 'A:B', 'A/B', '中文剧名'] })
  assert.equal(c.items[0].dir, path.join(root, title))
  assert.equal(c.items[2].slot, dubbed)
  assert.equal(c.items[3].slot, '_CON')
  assert.equal(c.items[4].slot, 'A - B')
  assert.notEqual(c.items[4].slot, c.items[5].slot)
  assert.equal(c.items[6].slot, '中文剧名')
  fs.mkdirSync(path.join(root, 'v7'))
  fs.writeFileSync(path.join(root, 'v7', name(title, 1)), 'keep')
  const p = plan(c, [], inventory(root))
  assert.equal(p[0].action, 'other-slot')
  assert.deepEqual(p[0].localSlots, ['v7'])
  assert.equal(p[1].action, 'batch-repeat')
  assert.equal(config({root, items:[{ title, slot: 'v7' }]}).items[0].slot, 'v7')
  assert.equal(config({root, items:[{ title, slot: title }]}).items[0].slot, title)
  for (const slot of ['..', '.', 'D:/Other', 'CON.txt', '.short-download-cache', 'a\\b', 'X.'])
    assert.throws(() => config({root, items:[{ title, slot }]}))
})
