const { spawn } = require('node:child_process')
const { createInterface } = require('node:readline')
const path = require('node:path')
const fs = require('node:fs')
const { setTimeout: delay } = require('node:timers/promises')
class Remote {
  constructor(alias, notify, lost = () => {}) {
    if (!/^[A-Za-z0-9][A-Za-z0-9._@-]{0,150}$/.test(alias)) throw Error('请输入有效的 SSH 主机别名。')
    this.alias = alias
    this.notify = notify
    this.lost = lost
    this.pending = new Map()
    this.seq = 0
  }
  connect() {
    const child = (this.child = spawn(
      '/usr/bin/ssh',
      [
        '-T',
        '-o',
        'BatchMode=yes',
        '-o',
        'StrictHostKeyChecking=yes',
        '-o',
        'ConnectTimeout=10',
        this.alias,
        'C:\\SuperClip\\host.cmd',
      ],
      { stdio: ['pipe', 'pipe', 'ignore'] },
    ))
    const stop = () => {
      if (this.child !== child) return
      this.child = null
      for (const cb of this.pending.values())
        cb({ error: '工作站连接中断，请核对 SSH 别名、密钥和 C:\\SuperClip\\host.cmd。' })
      this.pending.clear()
      this.lost()
    }
    child.once('error', stop)
    child.once('close', stop)
    child.stdin.on('error', stop)
    createInterface({ input: child.stdout }).on('line', (line) => {
      let msg
      try {
        msg = JSON.parse(line)
      } catch {
        return
      }
      if (msg.sessions) this.notify(msg.sessions)
      else this.pending.get(msg.id)?.(msg)
    })
  }
  call(method, args) {
    if (!this.child) this.connect()
    const id = ++this.seq
    return new Promise((resolve, reject) => {
      const timer = setTimeout(
        () => {
          this.pending.delete(id)
          reject(Error('工作站响应超时，请检查网络。'))
        },
        method === 'check' ? 200000 : 45000,
      )
      this.pending.set(id, (m) => {
        clearTimeout(timer)
        this.pending.delete(id)
        if (m.error) reject(Error(m.error))
        else resolve(m.result)
      })
      this.child.stdin.write(JSON.stringify({ method, args, id }) + '\n')
    })
  }
  close() {
    this.child?.stdin.end()
  }
}
class Rate {
  constructor() {
    this.start = Date.now()
    this.at = this.start
    this.retries = 0
    this.stack = []
    this.limit = 0
    this.bytes = 0
  }
  retry() {
    this.at = Date.now()
    if (++this.retries < 3) return
    this.retries = 0
    const speed = this.limit || (this.bytes * 1000) / Math.max(1, this.at - this.start)
    if (speed > 1048576) {
      this.stack.push(this.limit)
      this.limit = Math.max(1048576, speed * 0.8)
    }
  }
  async charge(bytes, started) {
    this.bytes += bytes
    if (this.stack.length && Date.now() - this.at >= 300000) {
      this.limit = this.stack.pop()
      this.at = Date.now()
      this.retries = 0
    }
    if (this.limit) await delay(Math.max(0, (bytes * 1000) / this.limit - (Date.now() - started)))
  }
}
async function receive(remote, id, index, target, rate) {
  if (fs.existsSync(target)) return target
  fs.mkdirSync(path.dirname(target), { recursive: true })
  const temp = target + '.part'
  let offset = fs.existsSync(temp) ? fs.statSync(temp).size : 0
  for (let tries = 0; ; ) {
    const start = Date.now()
    let r
    try {
      r = await remote.call('read', { id, index, offset })
    } catch (e) {
      if (!/中断|超时/.test(e.message) || tries++ >= 6) throw e
      rate.retry()
      await delay(1500)
      continue
    }
    const bytes = Buffer.from(r.bytes, 'base64')
    if (offset + bytes.length > r.size || (!bytes.length && offset !== r.size))
      throw Error('成片大小变化，请检查工作站。')
    fs.appendFileSync(temp, bytes)
    offset += bytes.length
    await rate.charge(bytes.length, start)
    if (offset === r.size) break
  }
  fs.renameSync(temp, target)
  return target
}
module.exports = { Remote, receive, Rate }
