const { spawn } = require('node:child_process')
const { createInterface } = require('node:readline')
const fs = require('node:fs')
const path = require('node:path')

const { environment } = require('./local.cjs')
function create(home, credentials) {
  function run(skill, args, progress = () => {}) {
    return new Promise((resolve, reject) => {
      const child = spawn(process.execPath, [path.join(skill, 'scripts/short.mjs'), ...args], {
        cwd: skill,
        windowsHide: true,
        env: {
          ...environment(),
          ...Object.fromEntries(Object.entries(process.env).filter(([k]) => k.startsWith('YC_'))),
          ...credentials(),
          SUPER_CLIP_DOWNLOAD_HOME: path.join(home, 'download'),
          ELECTRON_RUN_AS_NODE: '1',
        },
        stdio: ['ignore', 'pipe', 'pipe'],
      })
      createInterface({ input: child.stderr }).on('line', (line) => {
        const m = line.match(/^bytes\/s (\d+) cap (\S+) disconnects (\d+)/)
        if (m)
          progress(
            '下载速度 ' +
              (Number(m[1]) / 1e6).toFixed(2) +
              ' MB/s，' +
              (m[2] === 'Infinity' ? '不限速' : '限速 ' + (Number(m[2]) / 1e6).toFixed(2) + ' MB/s') +
              '，本档断连重试 ' +
              m[3] +
              ' 次。',
          )
      })
      const rows = []
      createInterface({ input: child.stdout }).on('line', (line) => {
        let row
        try {
          row = JSON.parse(line)
        } catch {
          return
        }
        rows.push(row)
        if (row.saved) progress('已下载第 ' + row.ep + ' 集，等待完整性校验。')
        if (row.pending != null) progress('已解析片源，待下载 ' + row.pending + ' 集。')
      })
      child.on('error', () => reject(Error('无法启动下载内核，请检查设置中的路径。')))
      child.on('close', (code) => {
        if (!rows.length || ![0, 1, 2].includes(code))
          reject(Error('下载内核执行失败，请检查安装、运行锁和任务参数。'))
        else resolve(rows.at(-1))
      })
    })
  }
  async function prepare(skill, job, p, root) {
    const env = await run(skill, ['doctor'])
    if (env.missing?.length) throw Error('请安装 ' + env.missing.join('、') + ' 并加入 PATH。')
    if (env.active) throw Error('下载内核已有任务，请在该任务结束后重试。')
    fs.mkdirSync(root, { recursive: true })
    fs.writeFileSync(job, JSON.stringify({ mode: p.mode, skip: p.skip, items: [p.item], root }), {
      mode: 0o600,
    })
    const check = await run(skill, ['plan', job])
    if (!['resolve', 'history', 'confirm-redownload'].includes(check.action))
      throw Error('目录被占用，请选择空目录或核对历史任务。')
    return check
  }
  async function download(skill, job, slot, progress) {
    const r = await run(skill, ['run', job, ...(slot ? ['--confirm-redownload=' + slot] : [])], progress)
    if (r.choices?.length)
      throw Error(
        '有多个版本，请补充 YC 编号或语言。候选为 ' +
          r.choices
            .slice(0, 10)
            .map((c) => [c.id, c.locale, c.count].filter(Boolean).join(' / '))
            .join('，'),
      )
    if (!r.rangeOK)
      throw Error(
        r.missing
          ? '部分原片校验失败，缺集 ' +
              (r.missing.join('、') || '无') +
              '，损坏 ' +
              (r.bad?.join('、') || '无') +
              '。请检查原片目录。'
          : '未能取得有效分集，请核对完整剧名、语言、集数和片源配置。',
      )
    return r
  }
  return { prepare, download, run }
}
module.exports = { create }
