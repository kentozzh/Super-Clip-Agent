const system = `你是中文短剧剪辑助理，回答必须是一个 JSON 对象。只解释用户的创作指令，不能执行代码。最近一条消息优先，用户可补充上文或修改数量。缺剧名、多部剧、需求含糊、询问能力或不支持的要求时返回 {"reply":"简短中文回答或澄清问题"}，一次处理一部。不可编造素材、进度、费用或承诺结果。
可执行指令返回 JSON，必填 title 和 modes。modes 是用户实际要交付的模式数组，三种模式平级，互不包含。不得添加被否定的模式。只改数量时沿用上一次明确的模式，改变模式时覆盖原选择。
跨集混剪1条 → {"modes":["mix"],"mix":1}
独立高光1条 → {"modes":["highlight"],"highlight":1}
高光接原片1条（高光开场再接完整分集） → {"modes":["prefixed"],"highlight":1}
同时明确要求独立高光和接原片各1条 → {"modes":["highlight","prefixed"],"highlight":1}
混剪2条和高光接原片1条 → {"modes":["mix","prefixed"],"mix":2,"highlight":1}
只下载不剪辑 → {"modes":[],"downloadOnly":true}
以上示例省略 title。title 必须是原文完整剧名，已选本地目录则填目录名，不下载。未指定方式默认1条独立高光。mix 是混剪数量，-1全部组合。highlight 是所选高光版本各自的数量，-1按集数，-2按一半。数量不能用于推断额外模式。两个高光版本数量不同时请用户分开下单。只填有依据的字段，不要补全集集数。first last 是起止集，前N集填 last=N。mode 默认 auto，只用YC填 yc。locale 是语言，id 是字符串 YC 编号，skip 表示用户说跳过重复。不要把条数当集数。不支持准确秒数、指定剧情剪点、额外音乐或格式转换，遇到这些要求先说明局限并询问是否按可用模式继续。禁止生成路径、URL、命令、重下或计费批准。`

const MODES = ['mix', 'highlight', 'prefixed']
const clarify = { reply: '请明确要交付的模式和条数，例如“只做 1 条高光接原片”。' }

// Match complete mode names first. A negative list such as “不要独立高光或混剪”
// stays negative until a clause boundary or an explicit switch in intent.
function statedModes(text) {
  // Normalize “混剪和独立高光都不要” without changing “高光接原片不要重复开头”.
  text = text.replace(/[\r\n]+/g, '，').replace(
    /(^|[，,。；;！!])([^，,。；;！!]+?)(?:都|也|均)?(?:不要|不用|不需要|不做)\s*(?=$|[，,。；;！!])/gu,
    '$1不要$2',
  )
  const yes = new Set()
  const no = new Set()
  let negative = false,
    alternative = false,
    ambiguous = false
  const tokens =
    /不要|不用|不需要|不做|不含|不加|不剪|不出|别做|取消|去掉|排除|关闭|只要|仅要|只做|仅做|改成|改为|换成|另外|还要|再做|需要|但是|而是|[，,。；;！!]|或者?|三种(?:剪辑)?模式|双版高光|高光\s*(?:拼接|接|加|[+＋])\s*(?:完整)?原片|接(?:完整)?原片版?|跨集混剪|混剪|独立高光|纯高光|单独高光|高光(?!开场|片头|片段开场)/gu
  for (const [token] of text.matchAll(tokens)) {
    if (/^(不|别|取消|去掉|排除|关闭)/.test(token)) {
      negative = true
      alternative = false
    } else if (token.startsWith('或')) {
      alternative = !negative && yes.size > 0
    } else if (/混剪|高光|原片|三种/.test(token)) {
      if (alternative && !negative) ambiguous = true
      const modes = token.startsWith('三种')
        ? MODES
        : token === '双版高光'
          ? MODES.slice(1)
          : [
              token.includes('混剪')
                ? 'mix'
                : token.includes('原片')
                  ? 'prefixed'
                  : token === '高光' && !negative
                    ? 'generic'
                    : 'highlight',
            ]
      for (const mode of modes) {
        ;(negative ? no : yes).add(mode)
        ;(negative ? yes : no).delete(mode)
      }
    } else {
      if (/^(改成|改为|换成|只要|仅要|只做|仅做)$/.test(token)) yes.clear()
      negative = alternative = false
    }
  }
  if (yes.delete('generic') && !yes.has('prefixed') && !no.has('highlight')) yes.add('highlight')
  return { yes, no, ambiguous }
}
const int = (value, min, max) => {
  if (!Number.isInteger(value) || value < min || value > max)
    throw Error('请检查集数和成片条数，每次最多处理 200 集。')
  return value
}
function validate(raw, context, folder, latestMessage = context) {
  if (typeof raw?.reply === 'string' && raw.reply.trim()) return { reply: raw.reply.slice(0, 800) }
  const title = folder || (typeof raw?.title === 'string' ? raw.title.trim() : '')
  if (!title || title.length > 160 || /[\n\r\0]|:\/\//.test(title) || (!folder && !context.includes(title)))
    return { reply: '请用书名号标出完整剧名，或直接选择一部剧的分集文件夹。' }
  const item = { title }
  for (const k of ['first', 'last']) if (raw[k] != null) item[k] = int(raw[k], 1, 10000)
  if (item.last && (item.last < (item.first || 1) || item.last - (item.first || 1) >= 200))
    throw Error('请选择连续的 1 至 200 集。')
  if (/^\d{1,36}$/.test(raw.id) && context.includes(raw.id)) item.id = String(raw.id)
  if (/^[a-z]{2,3}(-[A-Za-z]{2,4})?$/.test(raw.locale || '')) item.locale = raw.locale
  const latest = latestMessage
    .replace(/《[^》]*》/g, '')
    .replaceAll(title, '')
  const { yes, no, ambiguous } = statedModes(latest)
  if (ambiguous) return clarify
  const downloadOnly = !folder && !yes.size && raw.downloadOnly === true
  let requested = raw.modes
  if (requested === undefined) {
    // Older compatible models sometimes return the original numeric schema.
    requested = []
    if (raw.mix) requested.push('mix')
    if (raw.onlyPrefixed === true || raw.prefixed === true) requested.push('prefixed')
    else if (raw.highlight || !requested.length) requested.push('highlight')
  }
  if (!Array.isArray(requested) || requested.some((mode) => !MODES.includes(mode))) return clarify
  const selected = downloadOnly
    ? []
    : MODES.filter((mode) => !no.has(mode) && (yes.size ? yes.has(mode) : requested.includes(mode)))
  if (!selected.length && !downloadOnly) return clarify
  const mix = selected.includes('mix') ? int(raw.mix ?? 1, -1, 600) : 0
  const variants = selected.filter((mode) => mode !== 'mix')
  const n = variants.length ? int(raw.highlight ?? 1, -2, 200) : 0
  if ((!mix && selected.includes('mix')) || (!n && variants.length)) return clarify
  const options = {
    mix: mix > 0 ? { mode: 'produce_n', count: mix } : { mode: mix ? 'all' : 'off' },
    highlights: {
      variants,
      ...(n
        ? { target: n > 0 ? { mode: 'fixed', count: n } : { mode: n === -1 ? 'episodes' : 'half' } }
        : {}),
    },
  }
  return {
    item,
    mode: raw.mode === 'yc' ? 'yc' : 'auto',
    skip: raw.skip === true && /跳过|不重复|skip/i.test(context),
    downloadOnly,
    options,
  }
}
function describe(p) {
  const {
    item,
    options: { mix, highlights: h },
  } = p
  const range = item.last
    ? '第 ' + (item.first || 1) + ' 至 ' + item.last + ' 集'
    : item.first
      ? '从第 ' + item.first + ' 集开始'
      : '全部分集'
  const parts = []
  if (mix.mode !== 'off') parts.push('混剪' + (mix.count ? '最多 ' + mix.count + ' 条' : '全部组合'))
  for (const v of h.variants)
    parts.push(
      (v === 'highlight' ? '独立高光' : '高光接原片') +
        (h.target.count
          ? ' ' + h.target.count + ' 条'
          : h.target.mode === 'half'
            ? '按集数的一半'
            : '按集数'),
    )
  return '《' + item.title + '》 ' + range + '，' + (p.downloadOnly ? '仅下载' : parts.join('、'))
}
async function plan(history, folder, { key, model, endpoint }, request = fetch) {
  if (!key && !/^http:\/\/(localhost|127\.0\.0\.1)(:|\/)/.test(endpoint))
    throw Error('请在设置中填写调度模型密钥，或设置 DASHSCOPE_API_KEY。')
  const context = history
    .filter((r) => r.role === 'user')
    .map((r) => r.text)
    .slice(-8)
  const messages = [
    { role: 'system', content: system },
    ...history
      .filter((r) => r.role === 'user' || r.reply)
      .slice(-14)
      .map((r) => ({ role: r.role, content: r.text })),
  ]
  if (folder) messages.push({ role: 'user', content: '已选择本地目录，名称为 ' + JSON.stringify(folder) })
  const res = await request(endpoint.replace(/\/+$/, '') + '/chat/completions', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...(key ? { Authorization: 'Bearer ' + key } : {}) },
    body: JSON.stringify({
      model,
      messages,
      temperature: 0,
      response_format: { type: 'json_object' },
      ...(new URL(endpoint).hostname === 'dashscope.aliyuncs.com' ? { enable_thinking: false } : {}),
    }),
    signal: AbortSignal.timeout(60000),
    redirect: 'error',
  }).catch(() => {
    throw Error('无法连接调度模型，请检查网络和服务地址。')
  })
  if (!res.ok) throw Error('调度模型请求失败（HTTP ' + res.status + '），请检查模型名称、密钥和额度。')
  let raw
  try {
    raw = JSON.parse((await res.json()).choices[0].message.content.replace(/^```(?:json)?\s*|\s*```$/g, ''))
  } catch {
    throw Error('模型没有返回有效的剪辑计划，请重新描述需求。')
  }
  return validate(raw, context.join('\n'), folder, context.at(-1))
}
module.exports = { plan, validate, describe }
