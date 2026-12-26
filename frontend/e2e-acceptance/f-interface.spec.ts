import fs from 'node:fs'
import path from 'node:path'

import { expect, test, type APIRequestContext, type Page } from '@playwright/test'

import { DATA, observe, PASSWORD, shot, signIn, unique } from './support'

// Interface defects reported earlier, responsive layouts, keyboard, contrast, loading/empty/error states.
// Needs a server in open mode (rate limit off): python acceptance/m2/server.py start open AUTH_RATE_LIMIT_ENABLED=false
async function seed(request: APIRequestContext, logs: string[], incident?: { title: string; description: string; started_at?: string }) {
  const username = `ui_${unique()}`
  expect((await request.post('/auth/signup', { data: { username, email: `${username}@example.com`, password: PASSWORD } })).status()).toBe(201)
  const token = (await (await request.post('/auth/login', { data: { username, password: PASSWORD } })).json()).access_token as string
  const h = { Authorization: `Bearer ${token}` }
  for (const file of logs) {
    const r = await request.post('/admin/upload', { headers: h, multipart: { title: file, file: { name: file, mimeType: 'text/plain', buffer: fs.readFileSync(path.join(DATA, file)) } } })
    expect(r.status()).toBe(201)
  }
  let incidentId = 0
  if (incident) incidentId = (await (await request.post('/incidents', { headers: h, data: incident })).json()).id
  return { username, incidentId }
}

async function overflow(page: Page) {
  return page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth)
}

const VIEWPORTS = [
  { name: 'desktop', width: 1280, height: 800 },
  { name: 'tablet', width: 820, height: 1180 },
  { name: 'mobile', width: 390, height: 844 },
]

test.describe('previously reported interface defects', () => {
  test('findings: reasons are never empty, text is not cut mid-message, evidence opens with feedback', async ({ page, request }) => {
    const { username } = await seed(request, ['S1_checkout_db.log'], { title: 'People cannot pay', description: 'Customers say the pay button just spins and then shows an error.', started_at: '2026-12-10T09:32:00Z' })
    await signIn(page, { username, password: PASSWORD })
    await page.getByText('People cannot pay').first().click()
    const found = page.getByRole('region', { name: 'What we found in your logs' })
    await expect(found).toBeVisible()

    // Open every "Why this was chosen" and check each bullet has text
    await expect(found.getByText('Why this was chosen').first()).toBeVisible()
    const whys = found.getByText('Why this was chosen')
    const n = await whys.count()
    expect(n).toBeGreaterThan(0)
    for (let i = 0; i < n; i++) await whys.nth(i).click()
    const bullets = await found.locator('details li').allInnerTexts()
    observe('why-chosen-bullets', bullets)
    expect(bullets.length).toBeGreaterThan(0)
    expect(bullets.filter((b) => b.trim().length < 3)).toEqual([])
    await shot(page, 'g1-why-this-was-chosen-open')

    // No message ends in an ellipsis chopped mid-word
    const messages = await found.locator('code, pre, .evidence-message, .log-message').allInnerTexts()
    observe('displayed-messages', messages)
    for (const m of messages) expect(m).not.toMatch(/\w…$|\w\.\.\.$/)

    // "Open log file" gives feedback: scrolls to and focuses the log entries
    await found.getByRole('button', { name: 'Open log file' }).first().click()
    await expect(page.getByRole('heading', { name: /Log entries|Entries/i }).first()).toBeInViewport()
    await shot(page, 'g2-open-log-file-lands-on-entries')
    observe('after-open-log', await page.locator('main').innerText())
  })

  test('recurring problems: only repeated failures, patterns not variable lines, service labels marked', async ({ page, request }) => {
    const { username } = await seed(request, ['S1_checkout_db.log'])
    await signIn(page, { username, password: PASSWORD })
    await page.getByRole('button', { name: 'Documents' }).click()
    await page.getByRole('listitem').filter({ hasText: 'S1_checkout_db.log' }).getByRole('button', { name: 'Explore entries' }).click()
    await page.getByText('Recurring problems').click()
    const list = page.locator('.frequent')
    await expect(list).toBeVisible()
    const text = await list.innerText()
    observe('recurring-problems-text', text)
    expect(text).not.toMatch(/GET \/catalog.*200/)         // successful requests
    expect(text).not.toContain('expires in 57 days')      // a one-off advisory
    expect(text).not.toContain('malformed cookie')        // single occurrence
    expect(text).toMatch(/<NUM>|<ID>|<\w+>/)              // normalised pattern
    await shot(page, 'g3-recurring-problems')
    // Show the whole list scope as well
    const all = page.getByRole('button', { name: /all message groups|show all|everything/i }).first()
    if (await all.count()) { await all.click(); await shot(page, 'g4-recurring-all-scope'); observe('recurring-all-scope', await list.innerText()) }
    // "Show these entries" scrolls, filters and says so
    await list.getByRole('button', { name: 'Show these entries' }).first().click()
    await expect(page.getByText(/Filtered to one message group/)).toBeVisible()
    await expect(page.getByRole('heading', { name: 'Log entries' })).toBeInViewport()
    await shot(page, 'g5-show-these-entries')
  })

  test('answer: strong log match with no runbook does not say there is insufficient evidence', async ({ page, request }) => {
    test.setTimeout(900_000)
    const { username } = await seed(request, ['S1_checkout_db.log'], { title: 'People cannot pay', description: 'ledger-pg connection pool exhaustion causing charge timeouts', started_at: '2026-12-10T09:32:00Z' })
    await signIn(page, { username, password: PASSWORD })
    await page.getByText('People cannot pay').first().click()
    await page.getByLabel('Ask a question about this incident').fill('What is the likely cause?')
    const t0 = Date.now()
    await page.getByRole('button', { name: 'Ask AI' }).click()
    await expect(page.locator('.answer-card').first()).toBeVisible({ timeout: 600_000 })
    observe('answer-seconds-no-runbook', (Date.now() - t0) / 1000)
    const t = await page.locator('main').innerText()
    observe('answer-no-runbook-text', t)
    expect(t).not.toMatch(/insufficient evidence/i)
    await shot(page, 'g6-answer-no-runbook-strong-logs', { fullPage: true })
  })
})

for (const vp of VIEWPORTS) {
  test(`layout at ${vp.name} (${vp.width}x${vp.height})`, async ({ page, request }) => {
    const { username } = await seed(request, ['S1_checkout_db.log'], { title: 'People cannot pay', description: 'Customers say the pay button just spins and then shows an error.', started_at: '2026-12-10T09:32:00Z' })
    await page.setViewportSize({ width: vp.width, height: vp.height })
    await page.goto('/')
    await shot(page, `h-${vp.name}-1-signin`)
    expect(await overflow(page)).toBeLessThanOrEqual(0)
    await signIn(page, { username, password: PASSWORD })
    await shot(page, `h-${vp.name}-2-incidents`)
    expect(await overflow(page)).toBeLessThanOrEqual(0)
    await page.getByText('People cannot pay').first().click()
    await expect(page.getByRole('region', { name: 'What we found in your logs' })).toBeVisible()
    await expect(page.getByRole('heading', { name: 'Supporting evidence' })).toBeVisible()
    await shot(page, `h-${vp.name}-3-findings`)
    const o = await overflow(page)
    observe(`overflow-findings-${vp.name}`, o)
    expect(o).toBeLessThanOrEqual(0)
    await page.getByRole('button', { name: 'Documents' }).click()
    await page.getByRole('listitem').filter({ hasText: 'S1_checkout_db.log' }).getByRole('button', { name: 'Explore entries' }).click()
    await page.getByText('Recurring problems').click()
    await shot(page, `h-${vp.name}-4-recurring`)
    expect(await overflow(page)).toBeLessThanOrEqual(0)
    // Smallest rendered text
    const small = await page.evaluate(() => {
      let min = 99
      document.querySelectorAll('body *').forEach((e) => {
        const el = e as HTMLElement
        if (el.childNodes.length && Array.from(el.childNodes).some((n) => n.nodeType === 3 && (n.textContent || '').trim()) && el.offsetParent !== null) {
          min = Math.min(min, parseFloat(getComputedStyle(el).fontSize))
        }
      })
      return min
    })
    observe(`min-font-px-${vp.name}`, small)
    expect(small).toBeGreaterThanOrEqual(11)
  })
}

test.describe('keyboard, focus, contrast, states', () => {
  test('sign-in is fully keyboard operable with a visible focus indicator', async ({ page }) => {
    await page.goto('/')
    const order: string[] = []
    for (let i = 0; i < 6; i++) {
      await page.keyboard.press('Tab')
      const info = await page.evaluate(() => {
        const e = document.activeElement as HTMLElement
        const cs = getComputedStyle(e)
        return { tag: e.tagName, label: (e.getAttribute('aria-label') || e.id || e.textContent || '').trim().slice(0, 30), outline: cs.outlineStyle + ' ' + cs.outlineWidth, shadow: cs.boxShadow !== 'none' }
      })
      order.push(JSON.stringify(info))
    }
    observe('keyboard-tab-order-signin', order)
    await shot(page, 'i1-keyboard-focus-signin')
    // The focused element has either an outline or a box shadow
    for (const o of order) { const j = JSON.parse(o); if (j.tag === 'BODY') continue; expect(j.outline.startsWith('none') ? j.shadow : true).toBeTruthy() }
    // Submit with Enter
    await page.getByLabel('Username').fill('m2_acc_demo')
    await page.getByLabel('Password', { exact: true }).fill('Acc-Demo-Synthetic-92')
    await page.keyboard.press('Enter')
    await expect(page.getByRole('button', { name: 'Log out' })).toBeVisible()
  })

  test('contrast of body text, muted text and buttons meets WCAG AA (4.5:1) on the main screens', async ({ page, request }) => {
    const { username } = await seed(request, ['S1_checkout_db.log'], { title: 'People cannot pay', description: 'Customers say the pay button just spins and then shows an error.', started_at: '2026-12-10T09:32:00Z' })
    const measure = async (label: string) => {
      const r = await page.evaluate(() => {
        const parse = (c: string) => (c.match(/[\d.]+/g) || []).map(Number)
        const lum = (rgb: number[]) => { const [r, g, b] = rgb.slice(0, 3).map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : Math.pow((v + 0.055) / 1.055, 2.4) }); return 0.2126 * r + 0.7152 * g + 0.0722 * b }
        const bg = (el: Element): number[] => { let e: Element | null = el; while (e) { const c = parse(getComputedStyle(e).backgroundColor); if (c.length >= 3 && (c[3] === undefined || c[3] > 0.9)) return c; e = e.parentElement } return [255, 255, 255] }
        const bad: { text: string; ratio: number; size: number }[] = []
        let checked = 0
        document.querySelectorAll('body *').forEach((el) => {
          const h = el as HTMLElement
          if (!h.offsetParent) return
          const own = Array.from(h.childNodes).filter((n) => n.nodeType === 3 && (n.textContent || '').trim()).map((n) => n.textContent!.trim()).join(' ')
          if (!own) return
          const cs = getComputedStyle(h)
          const fg = parse(cs.color); const b = bg(h)
          const L1 = lum(fg), L2 = lum(b)
          const ratio = (Math.max(L1, L2) + 0.05) / (Math.min(L1, L2) + 0.05)
          checked++
          const size = parseFloat(cs.fontSize); const bold = parseInt(cs.fontWeight) >= 700
          const need = size >= 24 || (size >= 18.66 && bold) ? 3 : 4.5
          if (ratio < need) bad.push({ text: own.slice(0, 40), ratio: Math.round(ratio * 100) / 100, size })
        })
        return { checked, bad: bad.slice(0, 12), badCount: bad.length }
      })
      observe(`contrast-${label}`, r)
      return r
    }
    await page.goto('/')
    const s1 = await measure('signin')
    await signIn(page, { username, password: PASSWORD })
    const s2 = await measure('incidents')
    await page.getByText('People cannot pay').first().click()
    await expect(page.getByRole('region', { name: 'What we found in your logs' })).toBeVisible()
    const s3 = await measure('findings')
    expect([s1.badCount, s2.badCount, s3.badCount]).toEqual([0, 0, 0])
  })

  test('empty states, loading state and error handling', async ({ page, request }) => {
    const { username } = await seed(request, [])
    await signIn(page, { username, password: PASSWORD })
    await page.getByRole('button', { name: 'Documents' }).click()
    await shot(page, 'j1-documents-empty')
    observe('documents-empty-text', await page.locator('main').innerText())
    await page.getByRole('button', { name: 'Analytics' }).click()
    await shot(page, 'j2-analytics-empty')
    observe('analytics-empty-text', await page.locator('main').innerText())
    await page.getByRole('button', { name: 'Incidents' }).click()

    // Loading: delay the investigation response and look at the screen meanwhile
    await page.route('**/incidents', async (route) => {
      if (route.request().method() === 'POST') await new Promise((r) => setTimeout(r, 2500))
      await route.continue().catch(() => undefined)
    })
    await page.getByLabel('Title').fill('Loading state check')
    await page.getByLabel('Description').fill('Customers cannot pay.')
    await page.getByRole('button', { name: 'Create Incident' }).click()
    await shot(page, 'j3-loading-state')
    observe('loading-state-button-text', await page.getByRole('button', { name: /Creating|Create Incident/ }).first().innerText())
    await page.waitForTimeout(3500)
    await page.unrouteAll({ behavior: 'ignoreErrors' })

    // Server error on upload and on incident creation: a readable message, no crash
    await page.getByRole('button', { name: 'Documents' }).click()
    await page.route('**/admin/upload', (route) => route.fulfill({ status: 500, contentType: 'application/json', body: '{"detail":"Internal error"}' }))
    await page.getByLabel('Document title').fill('will fail')
    await page.getByLabel('Choose file').setInputFiles(path.join(DATA, 'S6_healthy.log'))
    await page.getByRole('button', { name: 'Upload Document' }).click()
    await page.waitForTimeout(1200)
    await shot(page, 'j4-upload-server-error')
    observe('upload-error-text', await page.locator('main').innerText())
    await page.unrouteAll({ behavior: 'ignoreErrors' })
    // Offline
    await page.getByRole('button', { name: 'Incidents' }).click()
    await page.context().setOffline(true)
    await page.getByLabel('Title').fill('Offline check')
    await page.getByLabel('Description').fill('Customers cannot pay.')
    await page.getByRole('button', { name: 'Create Incident' }).click()
    await page.waitForTimeout(1500)
    await shot(page, 'j5-offline-error')
    observe('offline-error-text', await page.locator('main').innerText())
    await page.context().setOffline(false)
  })
})
