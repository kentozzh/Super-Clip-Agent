const path = require('node:path')
const { spawn } = require('node:child_process')
const { createInterface } = require('node:readline')

class Workbench {
  constructor(root) {
    this.root = root
    this.pending = new Map()
    this.seq = 0
  }
  async connect() {
    const child = (this.child = spawn(
      path.join(this.root, 'runtime/host13/runtime/python311/python.exe'),
      ['-IB', '-X', 'utf8', path.join(this.root, 'tools/maac.py'), 'mcp'],
      { cwd: this.root, windowsHide: true, stdio: ['pipe', 'pipe', 'pipe'] },
    ))
    let diagnostic = ''
    child.stderr.on('data', (buf) => {
      diagnostic = (diagnostic + buf).slice(-1500)
    })
    const stop = () => {
      if (this.child !== child) return
      this.ready = null
      this.child = null
      for (const cb of this.pending.values()) cb({ error: true })
      this.pending.clear()
    }
    child.once('error', stop)
    child.once('close', stop)
    child.stdin.on('error', stop)
    createInterface({ input: child.stdout }).on('line', (line) => {
      let row
      try {
        row = JSON.parse(line)
      } catch {
        return
      }
      this.pending.get(row.id)?.(row)
    })
    try {
      await this.rpc('initialize', {
        protocolVersion: '2025-06-18',
        capabilities: {},
        clientInfo: { name: 'super-clip', version: require('../package.json').version },
      })
      child.stdin.write(JSON.stringify({ jsonrpc: '2.0', method: 'notifications/initialized' }) + '\n')
    } catch {
      child.kill()
      throw Error(
        /mcp-venv/.test(diagnostic)
          ? '请先为工作台安装 mcp-venv。'
          : '剪辑工作台连接失败，请检查安装目录、运行版本和工作台端口。',
      )
    }
  }
  rpc(method, params) {
    return new Promise((resolve, reject) => {
      const id = ++this.seq
      const timer = setTimeout(() => {
        this.pending.delete(id)
        reject(Error('工作台响应超时，请核对原批次。'))
      }, 180000)
      this.pending.set(id, (row) => {
        clearTimeout(timer)
        this.pending.delete(id)
        if (row.error) reject(Error('工作台连接中断或参数无效。'))
        else resolve(row.result)
      })
      this.child.stdin.write(JSON.stringify({ jsonrpc: '2.0', id, method, params }) + '\n')
    })
  }
  async call(name, args = {}) {
    await (this.ready ||= this.connect())
    const { structuredContent: r } = await this.rpc('tools/call', { name, arguments: args })
    if (!r?.ok) throw Error(r?.error?.message || '剪辑工作台返回了未知响应。')
    return r.data
  }
  async rows(name, args = {}) {
    let cursor
    const items = []
    do {
      const page = await this.call(name, { ...args, limit: 100, cursor })
      items.push(...page.items)
      cursor = page.next_cursor
    } while (cursor)
    return items
  }
  close() {
    this.child?.stdin.end()
  }
}
module.exports = { Workbench }
