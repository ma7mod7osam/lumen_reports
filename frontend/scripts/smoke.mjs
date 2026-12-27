// Copyright (c) 2026 Lumen Solutions. All rights reserved.
// SPDX-License-Identifier: LicenseRef-Lumen-Proprietary
// Proprietary and confidential. See license.txt. "Lumen Reports" is a trademark of Lumen Solutions.
//
// Opens every page in a real browser and uses it, in both languages.
//
//   LUMEN_USER=... LUMEN_PASSWORD=... node smoke.mjs http://site:8000 [--shots folder] [--board slug]
//
// Every server side check passed while the audit page refused all visitors, and
// again while each of its pickers raised an error. Neither could be seen from
// Python. This needs Node 22 or newer and an installed Edge, Chrome or Chromium,
// and nothing to download: it speaks to the browser over its own debugging port.
// Set BROWSER to point at one that is not in the usual places. Development only,
// it signs in with the account it is given and changes nothing it finds.
import { spawn, spawnSync } from 'node:child_process'
import { existsSync, mkdirSync, mkdtempSync, readdirSync, readFileSync, rmSync, statSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'

const base = (process.argv[2] || '').replace(/\/$/, '')
const shots = process.argv.includes('--shots') ? process.argv[process.argv.indexOf('--shots') + 1] : ''
const wanted = process.argv.includes('--board') ? process.argv[process.argv.indexOf('--board') + 1] : ''
const { LUMEN_USER: user, LUMEN_PASSWORD: password } = process.env
if (!base || !user || !password) {
  console.error('usage: LUMEN_USER=... LUMEN_PASSWORD=... node smoke.mjs http://site:8000 [--shots folder]')
  process.exit(2)
}
if (shots) mkdirSync(shots, { recursive: true })

const browserPath = [
  process.env.BROWSER,
  'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
  'C:/Program Files/Google/Chrome/Application/chrome.exe',
  '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome',
  '/usr/bin/google-chrome',
  '/usr/bin/chromium',
  '/usr/bin/chromium-browser',
].find((p) => p && existsSync(p))
if (!browserPath) {
  console.error('No Edge, Chrome or Chromium was found. Set BROWSER to one.')
  process.exit(2)
}

const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms))
// On Windows a browser that has ended can hold its profile for minutes, so what
// one run cannot delete the next one does. The hour spares a run beside this one
function removeProfile(path) {
  try {
    rmSync(path, { recursive: true, force: true })
  } catch {
    /* still held */
  }
}
for (const name of readdirSync(tmpdir())) {
  const path = join(tmpdir(), name)
  if (/^lumen-smoke-\w{6}$/.test(name) && Date.now() - statSync(path).mtimeMs > 3600000) removeProfile(path)
}
const profile = mkdtempSync(join(tmpdir(), 'lumen-smoke-'))
const browser = spawn(
  browserPath,
  ['--headless=new', '--remote-debugging-port=0', `--user-data-dir=${profile}`, '--no-first-run',
    '--no-default-browser-check', '--hide-scrollbars', '--window-size=1360,900',
    '--disable-gpu', '--disable-extensions', '--disable-sync', '--disable-component-update',
    '--disable-background-networking', '--disable-backgrounding-occluded-windows', '--disable-renderer-backgrounding',
    // Windows reaches a bench inside WSL over IPv4 only, and tries IPv6 first
    '--host-resolver-rules=MAP *.localhost 127.0.0.1', 'about:blank'],
  { stdio: 'ignore' }
)

async function connect() {
  const file = join(profile, 'DevToolsActivePort')
  for (let i = 0; i < 100 && !existsSync(file); i++) await sleep(100)
  const [port, path] = readFileSync(file, 'utf8').split('\n')
  const socket = new WebSocket(`ws://127.0.0.1:${port}${path}`)
  await new Promise((resolve, reject) => {
    socket.onopen = resolve
    socket.onerror = () => reject(new Error('the browser did not accept a connection'))
  })
  let id = 0
  const waiting = new Map()
  const listeners = new Map()
  socket.onmessage = ({ data }) => {
    const message = JSON.parse(data)
    if (message.id) {
      const asked = waiting.get(message.id)
      waiting.delete(message.id)
      message.error ? asked?.reject(new Error(message.error.message)) : asked?.resolve(message.result)
    } else listeners.get(message.sessionId)?.(message)
  }
  return {
    listeners,
    send: (method, params = {}, sessionId) =>
      new Promise((resolve, reject) => {
        const mine = ++id
        const late = setTimeout(() => {
          waiting.delete(mine)
          reject(new Error(`the browser never answered ${method}`))
        }, 20000)
        const done = (settle) => (value) => {
          clearTimeout(late)
          settle(value)
        }
        waiting.set(mine, { resolve: done(resolve), reject: done(reject) })
        socket.send(JSON.stringify({ id: mine, method, params, sessionId }))
      }),
  }
}

/** One window, and everything that goes wrong in it. A window rather than a tab:
 * a tab behind another draws nothing, and waiting for its picture never ends. */
async function openTab(cdp) {
  const { targetId } = await cdp.send('Target.createTarget', { url: 'about:blank', newWindow: true })
  const { sessionId } = await cdp.send('Target.attachToTarget', { targetId, flatten: true })
  const send = (method, params) => cdp.send(method, params, sessionId)
  const wrong = []
  cdp.listeners.set(sessionId, ({ method, params }) => {
    if (method === 'Runtime.exceptionThrown') {
      const e = params.exceptionDetails
      wrong.push(`threw: ${(e.exception?.description || e.text).split('\n')[0]}`)
    }
    if (method === 'Runtime.consoleAPICalled' && params.type === 'error')
      wrong.push(`console: ${params.args.map((a) => a.value ?? a.description ?? '').join(' ').split('\n')[0]}`)
    // socket.io is left out: a bench without its realtime server is still a bench
    if (method === 'Network.responseReceived' && params.response.status >= 400 && !params.response.url.includes('socket.io'))
      wrong.push(`${params.response.status}: ${params.response.url.replace(base, '')}`)
  })
  await Promise.all(['Runtime.enable', 'Network.enable', 'Page.enable'].map((m) => send(m)))
  await send('Emulation.setDeviceMetricsOverride', { width: 1360, height: 900, deviceScaleFactor: 1, mobile: false })
  const run = async (code) => {
    const { result, exceptionDetails } = await send('Runtime.evaluate', {
      expression: `(async () => { ${code} })()`, awaitPromise: true, returnByValue: true,
    })
    if (exceptionDetails) throw new Error(exceptionDetails.exception?.description?.split('\n')[0] || exceptionDetails.text)
    return result.value
  }
  const until = async (what, condition, ms = 40000) => {
    const end = Date.now() + ms
    while (Date.now() < end) {
      if (await run(`return !!(${condition})`).catch(() => false)) return
      await sleep(120)
    }
    throw new Error(`waited ${ms / 1000}s for ${what}`)
  }
  return {
    wrong, run, until,
    // low in the middle: a widget keeps its buttons, delete among them, at the top
    // and its resize handle in a corner
    click: async (selector) => {
      const at = await run(`const r = document.querySelector('${selector}').getBoundingClientRect(); return { x: r.x + r.width / 2, y: Math.min(r.bottom, innerHeight) - 14 }`)
      for (const type of ['mousePressed', 'mouseReleased'])
        await send('Input.dispatchMouseEvent', { type, ...at, button: 'left', clickCount: 1 })
    },
    go: (path) => send('Page.navigate', { url: path.startsWith('/') ? base + path : path }),
    shot: async (name) => {
      if (!shots) return
      const { data } = await send('Page.captureScreenshot', { format: 'png' })
      writeFileSync(join(shots, `${name}.png`), Buffer.from(data, 'base64'))
    },
  }
}

const FULL = "document.querySelector('#app')?.innerText.trim().length > 40 && !document.querySelector('.skel')"
const rows = "document.querySelectorAll('.tablewrap tbody tr').length"
const press = (en, ar) => `
  const button = [...document.querySelectorAll('button')].find((b) => ['${en}', '${ar}'].includes(b.textContent.trim()))
  if (!button) throw new Error('no button says ${en}')
  if (button.disabled) throw new Error('${en} cannot be pressed')
  button.click()`
const answered = `document.querySelector('.err.inline') || (${rows} && !document.querySelector('.tablewrap.waiting') && ![...document.querySelectorAll('button')].some((b) => b.disabled && /^(Run|تشغيل)$/.test(b.textContent.trim())))`

/** The audit page, the way an auditor uses it. */
async function audit(tab) {
  await tab.until('the filter choices', "document.querySelectorAll('select').length >= 5 && [...document.querySelectorAll('select')].some((s) => s.options.length > 3)")
  const refused = async () => {
    const said = await tab.run("return document.querySelector('.err.inline')?.innerText || ''")
    if (said) throw new Error(`the page said: ${said}`)
  }
  // a wide period, so that there is more than one page of it
  await tab.run(`
    const set = (el, v) => { el.value = v; el.dispatchEvent(new Event('input')); el.dispatchEvent(new Event('change')) }
    set(document.querySelector('input[type=date]'), '2020-01-01')`)
  await tab.run(press('Run', 'تشغيل'))
  await tab.until('an answer', answered)
  await refused()
  const first = await tab.run(`return { rows: ${rows}, top: document.querySelector('.tablewrap tbody tr').innerText }`)
  if (await tab.run("return !!document.querySelector('.pager')")) {
    await tab.run(press('Older', 'الأقدم'))
    await tab.until('the next page', answered)
    await refused()
    const second = await tab.run("return document.querySelector('.tablewrap tbody tr').innerText")
    if (second === first.top) throw new Error('Older showed the same page again')
    await tab.run(press('Newer', 'الأحدث'))
    await tab.until('the page before', answered)
    if ((await tab.run("return document.querySelector('.tablewrap tbody tr').innerText")) !== first.top)
      throw new Error('Newer did not come back to the first page')
  }
  // Every picker, one at a time, and what comes back has to be what was picked.
  // They were broken for a month, and the page showed nothing wrong until someone
  // read the rows. Company, module, doctype, person, action and status, and the
  // column of the table each one is about
  const columns = [0, 1, 2, 10, 5, 4]
  const cells = (column) => `[...document.querySelectorAll('.tablewrap tbody tr')].map((r) => r.cells[${column}].innerText.trim())`
  await tab.run(press('Run', 'تشغيل'))
  await tab.until('every row again', answered)
  const seen = await tab.run(`return [${columns.map((c) => `${cells(c)}.find(Boolean) || ''`).join(', ')}]`)
  for (const [i, value] of seen.entries()) {
    if (!value) continue // nothing on the page has one, a company for example
    const picked = await tab.run(`
      const all = [...document.querySelectorAll('.lfield select')]
      all.forEach((s, at) => {
        s.selectedIndex = at === ${i} ? [...s.options].findIndex((o) => [o.value, o.text.trim()].includes(${JSON.stringify(value)})) : 0
        s.dispatchEvent(new Event('change'))
      })
      return all[${i}].selectedIndex`)
    if (picked < 1) throw new Error(`picker ${i + 1} does not offer ${value}, which the table shows`)
    await tab.run(press('Run', 'تشغيل'))
    await tab.until(`an answer for ${value}`, `document.querySelector('.err.inline') || ![...document.querySelectorAll('button')].some((b) => b.disabled && /^(Run|تشغيل)$/.test(b.textContent.trim()))`)
    await refused()
    const got = await tab.run(`return ${cells(columns[i])}`)
    if (!got.length) throw new Error(`picking ${value} found nothing, and there is some`)
    const other = got.find((c) => c !== value)
    if (other !== undefined) throw new Error(`picking ${value} also brought ${other || 'an empty one'}`)
  }
  await tab.run(press('Export CSV', 'تصدير CSV'))
  await tab.until('the file', `document.querySelector('.err.inline') || [...document.querySelectorAll('button')].some((b) => !b.disabled && /CSV/.test(b.textContent))`)
  await refused()
  // the button is there only where the site can make a PDF
  if (await tab.run("return [...document.querySelectorAll('button')].some((b) => ['Schedule', 'الجدولة'].includes(b.textContent.trim()))")) {
    await tab.run(press('Schedule', 'الجدولة'))
    await tab.until('the schedules', "document.querySelector('.schedule .sp') && !document.querySelector('.schedule .skel')")
    if (await tab.run("return !!document.querySelector('.schedule .note.bad')")) throw new Error('the schedules could not be read')
  }
}

async function main(cdp) {
  const door = await openTab(cdp)
  await door.go('/login')
  await door.until('the site', "document.readyState === 'complete'")
  const status = await door.run(`
    const body = new URLSearchParams(${JSON.stringify({ usr: user, pwd: password })})
    return (await fetch('/api/method/login', { method: 'POST', body })).status`)
  if (status !== 200) throw new Error(`could not sign in, the site answered ${status}`)
  const slug = await door.run(`
    const r = await fetch('/api/method/lumen_reports.api.get_dashboards', { method: 'POST', headers: { 'X-Frappe-CSRF-Token': window.csrf_token || '' } })
    const d = (await r.json()).message?.dashboards || []
    return d.length ? (d.find((b) => b.route_slug === ${JSON.stringify(wanted)}) || d[0]).route_slug : ''`)

  const board = `/lumen/dashboard/${encodeURIComponent(slug)}`
  const pages = [
    ['dashboards', '/lumen'],
    ['new', '/lumen/new'],
    ['ask', '/lumen/ask'],
    ['brand', '/lumen/brand'],
    ['audit', '/lumen/audit', audit],
    ...(slug
      ? [
          ['dashboard', board, (tab) => tab.until('the charts', "document.querySelector('[_echarts_instance_], .pbar, .tbl') && ![...document.querySelectorAll('.skel')].some((s) => s.getBoundingClientRect().top < innerHeight)")],
          ['studio', `${board}/edit`, async (tab) => {
            await tab.until('the board on the canvas', "document.querySelector('.builder-item')")
            const count = await tab.run("return Math.min([...document.querySelectorAll('.builder-item')].filter((i) => i.getBoundingClientRect().top < innerHeight - 40).length, 8)")
            for (let i = 1; i <= count; i++) {
              await tab.click(`.builder-item:nth-child(${i})`)
              await tab.until('the widget settings', "document.querySelector('.ins-body')")
              // long enough for its fields to arrive and be weighed as an edit
              await sleep(1300)
            }
            if (!(await tab.run("return !!document.querySelector('.savestate.saved')")))
              throw new Error('selecting a widget counted as changing the board')
          }],
          ['report', `${board}/report`, async (tab) => {
            await tab.until('the preview', "document.querySelector('iframe[src], .err')")
            if (await tab.run("return !!document.querySelector('.err')")) throw new Error('the preview was not made')
          }],
          ['embed', `/lumen/embed/${encodeURIComponent(slug)}`],
        ]
      : []),
  ]
  let failed = 0
  const windows = [door, await openTab(cdp)]
  for (const lang of ['en', 'ar']) {
    // the switch lives in the browser's storage, which both windows share, so
    // the languages take turns
    await door.go('/lumen')
    await door.until('the app', FULL)
    await door.run(`localStorage.setItem('lumen-lang', '${lang}')`)
    const queue = [...pages]
    // two at a time: a development server answers only a few requests at once
    await Promise.all(
      windows.map(async (tab) => {
        for (let page = queue.shift(); page; page = queue.shift()) {
          const [name, path, use] = page
          const began = Date.now()
          tab.wrong.length = 0
          try {
            await tab.go('about:blank')
            await tab.go(path)
            await tab.until('the page', `location.pathname.replace(/\\/$/, '') === '${path}' && ${FULL}`)
            const dir = await tab.run('return document.documentElement.dir')
            if (dir !== (lang === 'ar' ? 'rtl' : 'ltr')) tab.wrong.push(`the page reads ${dir || 'no direction'} in ${lang}`)
            await use?.(tab)
          } catch (e) {
            tab.wrong.push(e.message)
          }
          const seen = [...new Set(tab.wrong)]
          if (seen.length) failed++
          console.log(`${seen.length ? 'FAIL' : 'ok  '} ${lang} ${name.padEnd(11)} ${((Date.now() - began) / 1000).toFixed(1)}s`)
          seen.forEach((w) => console.log(`       ${w}`))
          await tab.shot(`${name}-${lang}`).catch((e) => console.log(`       no picture: ${e.message}`))
        }
      })
    )
  }
  if (!slug) console.log('No dashboard on this site, so the dashboard pages were not opened.')
  console.log(failed ? `${failed} failed` : 'every page opened and worked')
  return failed ? 1 : 0
}

// Killing the process that was started is not enough on Windows, where the real
// browser is a child of it: the first runs of this left a hundred of them behind
// and took all the memory of the machine. So ask it to close, then make sure.
let closing
function closeBrowser(cdp) {
  closing ??= (async () => {
    const gone = new Promise((resolve) => browser.once('exit', resolve))
    cdp?.send('Browser.close').catch(() => {})
    await Promise.race([gone, sleep(3000)])
    if (process.platform === 'win32') spawnSync('taskkill', ['/F', '/T', '/PID', String(browser.pid)], { stdio: 'ignore' })
    else browser.kill('SIGKILL')
    await sleep(300)
    removeProfile(profile)
  })()
  return closing
}

const LIMIT = 150000
let code = 1
let cdp
for (const signal of ['SIGINT', 'SIGTERM', 'SIGHUP']) process.on(signal, () => closeBrowser(cdp).then(() => process.exit(1)))
try {
  cdp = await connect()
  code = await Promise.race([
    main(cdp),
    sleep(LIMIT).then(() => {
      throw new Error(`stopped after ${LIMIT / 1000}s, before every page was opened`)
    }),
  ])
} catch (e) {
  console.error(e.message)
}
await closeBrowser(cdp)
process.exit(code)
