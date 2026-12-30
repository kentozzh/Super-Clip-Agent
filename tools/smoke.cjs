const { _electron } = require('playwright')
const path = require('node:path')
const fs = require('node:fs')
const http = require('node:http')
const assert = require('node:assert/strict')
const { once } = require('node:events')
async function run() {
  const profile = path.resolve('.build/smoke-profile')
  fs.mkdirSync(profile, { recursive: true })
  const server = http
    .createServer((req, res) => {
      req.resume()
      const result = { title: '联调样片', highlight: 1 }
      res.writeHead(200, { 'content-type': 'application/json' })
      res.end(JSON.stringify({ choices: [{ message: { content: JSON.stringify(result) } }] }))
    })
    .listen(0, '127.0.0.1')
  await once(server, 'listening')
  const mock = 'http://127.0.0.1:' + server.address().port + '/v1'
  let app
  try {
    const { Agent } = require('../src/agent.cjs')
    const agent = new Agent(profile, () => {})
    fs.writeFileSync(path.join(profile, 'settings.json'), JSON.stringify({ ...agent.config, endpoint: mock }))
    const env = { ...process.env, SUPER_CLIP_HEADLESS: '1' }
    delete env.ELECTRON_RUN_AS_NODE
    app = await _electron.launch({
      executablePath: path.resolve('dist/SuperClip/Super Clip.exe'),
      env,
      timeout: 20000,
    })
    const page = await app.firstWindow({ timeout: 12000 })
    page.setDefaultTimeout(18000)
    const errors = []
    page.on('pageerror', (e) => errors.push(e.message))
    await page.waitForLoadState('domcontentloaded')
    const hidden = await app.evaluate(({ BrowserWindow }) => !BrowserWindow.getAllWindows()[0].isVisible())
    assert.equal(hidden, true)
    await app.evaluate(({ dialog }, folder) => {
      dialog.showOpenDialog = async () => ({ canceled: false, filePaths: [folder] })
    }, path.resolve('.local/input/preview-test/联调样片'))
    await page.locator('#setup').click()
    await page.getByText('检测当前配置').click()
    await page.getByText(/下载内核可用/).waitFor()
    await page.locator('#close').click()
    await page.locator('#attach').click()
    await page.getByText('联调样片', { exact: true }).waitFor()
    await page.getByText('独立高光', { exact: true }).click()
    await page.locator('#prompt').fill('做一条高光')
    await page.locator('#send').click()
    await page.getByText('确认费用并制作').waitFor({ timeout: 30000 })
    assert.ok(await page.locator('#thread').isVisible())
    await page.getByText('取消计划').click()
    await page.getByText(/已取消计划/).waitFor()
    await page.locator('#new').click()
    await page.locator('#past').click()
    await page.getByText('已记录').first().waitFor()
    assert.deepEqual(errors, [])
    console.log(
      'PASS: packaged hidden window, real download doctor, local model stub, real MAAC preview, cancellation, history',
    )
  } catch (e) {
    if (app) console.log((await app.windows()[0]?.locator('body').innerText())?.slice(-600))
    throw e
  } finally {
    if (app) await app.close()
    server.close()
  }
}
run().catch((e) => {
  console.error(e)
  process.exitCode = 1
})
