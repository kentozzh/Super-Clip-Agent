const $ = (id) => document.getElementById(id)
const promptBox = $('prompt'),
  thread = $('thread'),
  panel = $('panel'),
  content = $('content')
let sessions = [],
  current = '',
  config = {},
  attached = '',
  waiting = false
const node = (type, text, cls) => {
  const el = document.createElement(type)
  if (text) el.textContent = text
  if (cls) el.className = cls
  return el
}
function error(message) {
  const target = panel.open ? $('notice') : $('error')
  target.textContent = String(message)
    .replace(/^.*?Error:\s*/, '')
    .replace(/^Error:\s*/, '')
  target.hidden = !message
}
function act(fn) {
  return async () => {
    try {
      error('')
      await fn()
    } catch (e) {
      error(e.message)
    }
  }
}
function button(text, fn, cls) {
  const el = node('button', text, cls)
  el.onclick = act(fn)
  return el
}
function show(title) {
  $('heading').textContent = title
  content.replaceChildren()
  if (!panel.open) panel.showModal()
  error('')
}
$('close').onclick = () => panel.close()
panel.onclick = (e) => {
  const r = panel.getBoundingClientRect()
  if (e.clientX < r.left || e.clientX > r.right || e.clientY < r.top || e.clientY > r.bottom) panel.close()
}
const call = (method, args) => window.clip.call(method, args)
function openSession(id) {
  panel.close()
  current = id
  location.hash = id
  promptBox.value = ''
  attached = ''
  error('')
  draw()
  promptBox.focus()
}
function fileRow(s, f, i) {
  const row = node('div', null, 'entry')
  if (f.pending) {
    row.append(node('span', f.name + '　' + (f.error || '正在保存到本机…')))
    if (f.error) row.append(button('重试', async () => apply(await call('state'))))
  } else {
    const play = button(f.name, () => call('open', { id: s.id, index: i }))
    play.title = f.path
    row.append(
      play,
      button('定位文件', () => call('open', { id: s.id, index: i, reveal: true })),
    )
  }
  return row
}
function draw() {
  const s = sessions.find((x) => x.id === current)
  document.body.classList.toggle('chat', !!s)
  thread.hidden = $('new').hidden = !s
  $('model').querySelector('span').textContent = config.model || 'qwen-plus'
  $('attach').querySelector('span').textContent = attached || s?.folder || '本地素材'
  $('attach').title = attached ? '取消附加' : s?.folder ? '重新选择分集目录' : '选择一部剧的分集目录'
  $('send').disabled =
    promptBox.disabled =
    $('attach').disabled =
      waiting || !!s?.busy || s?.state === 'check'
  promptBox.placeholder = s?.busy
    ? '正在处理，请稍候…'
    : s?.state === 'check'
      ? '请先核对原批次'
      : s
        ? '继续描述，或修改剪辑要求…'
        : attached
          ? '想怎样剪辑这些分集？'
          : '例如，下载《剧名》的前 10 集，剪出 3 条独立高光…'
  const atEnd =
    thread.scrollHeight - thread.scrollTop - thread.clientHeight < 80 || thread.dataset.id !== current
  thread.dataset.id = current
  thread.replaceChildren()
  if (!s) return
  let previous
  for (const m of s.messages) {
    if (m.role === 'assistant' && previous !== 'assistant') {
      const label = node('h2')
      const logo = node('img')
      logo.src = 'mark.svg'
      logo.alt = ''
      logo.width = 24
      label.append(logo, 'Super Clip')
      thread.append(label)
    }
    thread.append(node('p', m.text, m.role))
    previous = m.role
  }
  if (s.batch) thread.append(node('small', '工作台批次 ' + s.batch))
  if (s.progress) thread.append(node('p', s.progress, 'muted'))
  const actions = node('div', null, 'actions')
  const titles = { repeat: '确认本次重下', confirm: '确认费用并制作', check: '核对原批次' }
  if (!s.busy && titles[s.state]) {
    actions.append(button(titles[s.state], () => send(s.state), 'primary'))
    if (s.state !== 'check') actions.append(button('取消计划', () => send('cancel')))
    thread.append(actions)
  }
  s.files.forEach((f, i) => thread.append(fileRow(s, f, i)))
  if (atEnd) thread.scrollTop = thread.scrollHeight
}
async function send(action) {
  if (waiting) return
  const text = promptBox.value.trim()
  if (!action && (!text || text.includes('《》'))) {
    promptBox.focus()
    return error(!text ? '先输入想剪的剧名或剪辑要求。' : '请在书名号中填入剧名。')
  }
  waiting = true
  try {
    const id = await call('send', {
      id: current,
      text: action ? undefined : text,
      action,
      attached: !!attached,
    })
    current = id
    location.hash = id
    promptBox.value = ''
    attached = ''
  } finally {
    waiting = false
    draw()
    thread.scrollTop = thread.scrollHeight
  }
}
$('send').onclick = act(() => send())
promptBox.onkeydown = (e) => {
  if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) {
    e.preventDefault()
    $('send').click()
  }
}
promptBox.oninput = () => error('')
document.querySelectorAll('[data-preset]').forEach(
  (el) =>
    (el.onclick = () => {
      const v = el.dataset.preset
      promptBox.value = attached ? v.split('，').at(-1) : v
      const index = attached ? promptBox.value.length : v.indexOf('》')
      promptBox.focus()
      promptBox.setSelectionRange(index, index)
      error('')
    }),
)
$('new').onclick = () => openSession('')
$('attach').onclick = act(async () => {
  attached = attached ? '' : (await call('choose')) || ''
  draw()
  promptBox.focus()
})
$('past').onclick = () => {
  show('会话记录')
  if (!sessions.length) content.append(node('p', '还没有会话。发送第一条剪辑需求后，会在这里保留记录。'))
  for (const s of sessions) {
    const row = node('div', null, 'entry')
    row.append(
      button(s.name, () => openSession(s.id)),
      node(
        'span',
        s.busy
          ? '进行中'
          : s.state === 'check'
            ? '待核实'
            : s.state !== 'idle'
              ? '待确认'
              : s.files.length
                ? s.files.length + ' 个文件'
                : '已记录',
      ),
    )
    content.append(row)
  }
  content.append(button('新建会话', () => openSession('')))
}
$('library').onclick = () => {
  show('我的成片')
  for (const s of sessions)
    if (s.files.length) {
      content.append(node('h3', s.name))
      s.files.forEach((f, i) => content.append(fileRow(s, f, i)))
    }
  if (!content.childElementCount)
    content.append(
      node('p', '还没有文件。下载或制作完成后，可在这里播放并定位本地文件。'),
      button('新建会话', () => openSession('')),
    )
}
function apply(data) {
  ;({ config, sessions } = data)
  if (!current && location.hash) current = location.hash.slice(1)
  draw()
  if (data.error) error(data.error)
}
function settings() {
  show('设置')
  const fields = {}
  function field(parent, k, label, placeholder = '', type = 'text') {
    const input = node('input')
    input.type = type
    input.autocomplete = 'off'
    input.id = 'cfg-' + k
    input.placeholder = placeholder
    input.value = config[k] || ''
    const caption = node('label', label)
    caption.htmlFor = input.id
    fields[k] = input
    parent.append(caption, input)
    return input
  }
  field(content, 'model', '调度模型')
  field(content, 'endpoint', '兼容 OpenAI 的 API 基础地址')
  field(
    content,
    'key',
    '调度密钥（仅本次运行）',
    config.hasKey ? '已加载，留空沿用' : '输入 API Key',
    'password',
  )
  content.append(
    node('p', '会话文本会发送给所选模型。调度按模型用量计费，剪辑费用在制作前另行确认。', 'muted'),
  )
  field(
    content,
    'clipKey',
    '百炼剪辑密钥（仅本次运行）',
    config.hasClipKey ? '已加载，留空沿用' : '默认沿用百炼调度密钥',
    'password',
  )
  const details = node('details')
  details.append(node('summary', '本地存储与 YC 片源'))
  field(details, 'input', '原片目录')
  field(details, 'output', '成片目录')
  details.append(node('p', '下载与剪辑内核已内置。可选填 YC 只读连接，留空会使用已配置的本机片源。', 'muted'))
  field(details, 'ycHost', 'YC 主机')
  field(details, 'ycPort', '端口', '3306')
  field(details, 'ycDatabase', '数据库')
  field(details, 'ycUser', '只读用户名')
  field(
    details,
    'ycPassword',
    '密码（仅本次运行）',
    config.hasYCPassword ? '已加载，留空沿用' : '',
    'password',
  )
  field(details, 'ycTitles', '剧目表', '留空使用本机映射')
  field(details, 'ycEpisodes', '分集表', '留空使用本机映射')
  details.append(node('p', 'YC 表和字段默认从用户主目录下的 .super-clip/yc-schema.local.json 读取。', 'muted'))
  content.append(details)
  const bar = node('div', null, 'actions')
  const check = button('检测当前配置', async () => {
    check.disabled = true
    try {
      error('正在检查内核…')
      error(await call('check'))
    } finally {
      check.disabled = false
    }
  })
  bar.append(
    button(
      '保存设置',
      async () => {
        const args = Object.fromEntries(Object.entries(fields).map(([k, v]) => [k, v.value.trim()]))
        config = await call('configure', args)
        panel.close()
        draw()
      },
      'primary',
    ),
    check,
  )
  content.append(bar)
}
$('setup').onclick = $('model').onclick = settings
window.onhashchange = () => {
  current = location.hash.slice(1)
  draw()
}
if (window.clip) {
  window.clip.listen((rows) => {
    sessions = rows
    draw()
  })
  call('state')
    .then(apply)
    .catch((e) => error(e.message))
} else $('send').onclick = () => error('请通过桌面应用连接本机内核。')
