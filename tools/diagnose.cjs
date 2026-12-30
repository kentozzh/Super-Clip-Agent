const path = require('node:path')
const os = require('node:os')
const { Agent } = require('../src/agent.cjs')
const home = path.join(os.tmpdir(), 'superclip-diagnostics')
const agent = new Agent(home, () => {})
agent
  .check()
  .then(console.log)
  .catch((e) => {
    console.error(e.message)
    process.exitCode = 1
  })
