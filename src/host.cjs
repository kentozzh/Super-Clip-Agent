const { Agent } = require('./agent.cjs')
const { createInterface } = require('node:readline')
const fs = require('node:fs')
const path = require('node:path')
const os = require('node:os')
const send = (data) => process.stdout.write(JSON.stringify(data) + '\n')
const agent = new Agent(path.join(os.homedir(), '.super-clip-remote'), (sessions) => send({ sessions }))
async function dispatch(method, args) {
  switch (method) {
    case 'state':
      return { config: agent.settings(), sessions: agent.list() }
    case 'send':
      return agent.handle({ id: args.id, action: args.action, text: args.text })
    case 'check':
      return agent.check()
    case 'configure':
      return agent.configure(args)
    case 'read': {
      const { id, index, offset } = args
      const file = agent.file(id, index)
      if (!Number.isSafeInteger(offset) || offset < 0) throw Error('无效的偏移。')
      const stream = await fs.promises.open(file, 'r')
      try {
        const { size } = await stream.stat()
        const buf = Buffer.alloc(1024 * 1024)
        const { bytesRead } = await stream.read(buf, 0, buf.length, offset)
        return { size, bytes: buf.subarray(0, bytesRead).toString('base64') }
      } finally {
        await stream.close()
      }
    }
    default:
      throw Error('不支持此操作。')
  }
}
createInterface({ input: process.stdin })
  .on('line', async (line) => {
    const { id, method, args } = JSON.parse(line)
    try {
      send({ id, result: await dispatch(method, args) })
    } catch (e) {
      send({ id, error: e.message })
    }
  })
  .on('close', () => {
    agent.engine.close()
    process.exit()
  })
