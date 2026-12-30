const test = require('node:test')
const assert = require('node:assert/strict')
const { validate } = require('../src/planner.cjs')
const options = (text, raw) => validate(raw, text, '本地样片').options
const onlyPrefix = {
  mix: { mode: 'off' },
  highlights: { variants: ['prefixed'], target: { mode: 'fixed', count: 1 } },
}

test('original request keeps only the prefixed version even if model adds both', () => {
  const text =
    '只用已选择的本地文件夹中的全部 5 集，制作 1 条高光接原片，用精彩片段开场再接完整起始集，保存到本地。只要高光接原片，不要独立高光或混剪，不要下载。'
  assert.deepEqual(options(text, { mix: 0, highlight: 1, prefixed: true }), onlyPrefix)
  assert.deepEqual(options(text, { modes: ['highlight', 'prefixed'], highlight: 1 }), onlyPrefix)
})
test('positive requests, negations, and corrections override stray modes', () => {
  assert.deepEqual(options('先做独立高光\n改成只做一条接原片版', { mix: 1, highlight: 1 }), onlyPrefix)
  assert.deepEqual(
    options('独立高光1条，不要混剪和高光接原片', { mix: 1, prefixed: true, highlight: 1 }).highlights
      .variants,
    ['highlight'],
  )
  assert.deepEqual(
    options('只做混剪，不需要独立高光或高光接原片', { mix: 1, highlight: 1, prefixed: true }),
    { mix: { mode: 'produce_n', count: 1 }, highlights: { variants: [] } },
  )
  assert.deepEqual(
    options('只要一条高光接原片，不要下载', { modes: ['prefixed'], downloadOnly: true }),
    onlyPrefix,
  )
})
test('explicit combination keeps precisely the requested variants and counts', () => {
  const result = options('做2条混剪和1条高光接原片', { modes: ['mix', 'prefixed'], mix: 2, highlight: 1 })
  assert.deepEqual(result, { ...onlyPrefix, mix: { mode: 'produce_n', count: 2 } })
  assert.deepEqual(
    options('独立高光和高光接原片各一条', { modes: ['prefixed'], highlight: 1 }).highlights.variants,
    ['highlight', 'prefixed'],
  )
  assert.deepEqual(
    options('三种模式各1条', { modes: ['mix', 'highlight', 'prefixed'], mix: 1, highlight: 1 }).highlights
      .variants,
    ['highlight', 'prefixed'],
  )
})
test('a count-only correction keeps explicit model mode, unknown modes ask instead of paying', () => {
  assert.deepEqual(options('改为1条', { modes: ['prefixed'], highlight: 1 }), onlyPrefix)
  assert.ok(validate({ modes: ['unsupported'] }, '试试这个', '本地样片').reply)
  assert.ok(validate({ modes: ['mix', 'highlight'] }, '混剪或独立高光', '本地样片').reply)
})
test('describing the hook does not add an independent delivery', () => {
  assert.deepEqual(
    options('只做1条高光接原片，前面放一段高光，后面接完整分集', { modes: ['prefixed'], highlight: 1 }),
    onlyPrefix,
  )
  assert.deepEqual(
    options('用一个高光片段开场，接完整原片', { modes: ['prefixed'], highlight: 1 }),
    onlyPrefix,
  )
  assert.deepEqual(
    options('用本地素材做一条高光接原片\n集数改成前五集', { modes: ['prefixed'], highlight: 1 }),
    onlyPrefix,
  )
})
test('postposed exclusions and line breaks cannot add unwanted deliveries', () => {
  const raw = { modes: ['mix', 'highlight', 'prefixed'], mix: 1, highlight: 1 }
  assert.deepEqual(options('只要高光接原片，独立高光和混剪都不要。', raw), onlyPrefix)
  assert.deepEqual(options('高光接原片一条\n不要混剪和独立高光', raw), onlyPrefix)
  assert.deepEqual(options('做1条高光接原片不要重复开头', raw), onlyPrefix)
  assert.deepEqual(options('做一条高光接原片，混剪不需要，独立高光也不要', raw), onlyPrefix)
})
