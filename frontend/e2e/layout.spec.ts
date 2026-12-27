import fs from 'node:fs'
import path from 'node:path'

import { expect, test, type Page } from '@playwright/test'

// Optional: SCREENSHOT_DIR=<folder> npm run test:e2e -- layout   saves a full-page
// screenshot of every screen at every width. Without it the checks still run.
const SHOTS = process.env.SCREENSHOT_DIR
const PASSWORD = 'e2e-user-password'

// 125% and 200% browser zoom leave the page the same number of CSS pixels as a
// window of width / 1.25 or width / 2, which is what the layout responds to.
const WIDTHS = [1920, 1536, 1440, 1280, 1152, 1024, 960, 768, 640, 390, 320]
const SIDEBAR_BREAKPOINT = 860

const LONG_WORD = 'X'.repeat(260)
const LOG = [
  ...Array.from(
    { length: 30 },
    (_, n) => `2026-12-01T10:${String(n).padStart(2, '0')}:00Z INFO [cart] request ${n} completed`
  ),
  '2026-12-01T11:00:00Z ERROR [checkout] database timeout, connection pool exhausted',
  `2026-12-01T11:00:05Z WARN [checkout] very long message ${LONG_WORD}`,
  `2026-12-01T11:00:09Z ERROR [payments] {"event":"charge_failed","detail":"${LONG_WORD}","retry":true}`,
  'a line nothing recognises',
].join('\n')
const RUNBOOK =
  '# Database timeouts\n\nDatabase timeouts are usually caused by connection pool exhaustion. Check pool usage.\n'
const WORKSPACE_NAME = 'Platform Reliability Engineering and Operations (EMEA)'

async function noPageOverflow(page: Page, label: string) {
  const result = await page.evaluate(() => {
    const root = document.documentElement
    const limit = root.clientWidth
    // Elements that stick out of the window and are not inside something that scrolls.
    const strays: string[] = []
    for (const element of document.querySelectorAll('body *')) {
      const box = element.getBoundingClientRect()
      if (box.width === 0 || box.right <= limit + 1) continue
      // Contents of a closed disclosure are not displayed (the browser skips their layout).
      const closed = element.closest('details:not([open])')
      if (closed && !element.closest('summary') && element !== closed) continue
      let scrolls = false
      for (let parent = element.parentElement; parent; parent = parent.parentElement) {
        const overflow = getComputedStyle(parent).overflowX
        if (overflow === 'auto' || overflow === 'scroll' || overflow === 'hidden') {
          scrolls = true
          break
        }
      }
      if (!scrolls && strays.length < 5) {
        strays.push(`${element.tagName.toLowerCase()}.${String(element.className).split(' ')[0]}`)
      }
    }
    return { scroll: root.scrollWidth, limit, strays }
  })
  expect.soft(result.scroll, `${label}: page scrolls sideways (${result.strays.join(', ')})`).toBeLessThanOrEqual(result.limit)
  expect.soft(result.strays, `${label}: content outside the window`).toEqual([])
}

async function shell(page: Page, width: number, label: string) {
  const viewport = page.viewportSize()!
  const sidebar = (await page.locator('.sidebar').boundingBox())!
  const main = (await page.locator('.main-content').boundingBox())!

  if (width > SIDEBAR_BREAKPOINT) {
    expect.soft(sidebar.x, `${label}: sidebar starts at the left edge`).toBe(0)
    expect.soft(sidebar.width, `${label}: sidebar width`).toBeCloseTo(248, 0)
    expect.soft(sidebar.height, `${label}: sidebar fills the height`).toBeGreaterThanOrEqual(viewport.height - 1)
    expect.soft(main.x, `${label}: content sits beside the sidebar`).toBeCloseTo(sidebar.width, 0)
    expect.soft(main.x + main.width, `${label}: content reaches the right edge`).toBeCloseTo(width, 0)
  } else {
    expect.soft(sidebar.width, `${label}: top bar spans the window`).toBeCloseTo(width, 0)
  }

  // Everything needed to navigate is reachable without scrolling sideways.
  for (const name of ['Incidents', 'Documents', 'Analytics', 'Workspace']) {
    const box = await page.getByRole('navigation', { name: 'Main' }).getByRole('button', { name }).boundingBox()
    expect.soft(box, `${label}: ${name} navigation`).not.toBeNull()
    expect.soft(box!.x, `${label}: ${name} is inside the window`).toBeGreaterThanOrEqual(0)
    expect.soft(box!.x + box!.width, `${label}: ${name} is inside the window`).toBeLessThanOrEqual(width + 1)
  }
  const logout = (await page.getByRole('button', { name: 'Log out' }).boundingBox())!
  expect.soft(logout.x + logout.width, `${label}: log out is inside the window`).toBeLessThanOrEqual(width + 1)
}

// The investigation reads as one centred column; every other screen uses the
// whole main panel. Measured against the panel's own padding.
async function columnPlacement(page: Page, width: number, name: string, centred: boolean) {
  if (width <= SIDEBAR_BREAKPOINT) return
  const main = (await page.locator('.main-content').boundingBox())!
  const column = (await page.locator('.page:not([hidden])').first().boundingBox())!
  const left = column.x - main.x
  const right = main.x + main.width - (column.x + column.width)
  const label = `${width}px ${name}`
  if (centred && main.width - left - right > 52 * 16 + 80) {
    expect.soft(column.width, `${label}: column keeps a comfortable width`).toBeLessThanOrEqual(52 * 16 + 1)
    expect.soft(Math.abs(left - right), `${label}: column is centred in the panel`).toBeLessThanOrEqual(1)
  } else if (!centred) {
    expect.soft(Math.abs(left - right), `${label}: content is symmetric in the panel`).toBeLessThanOrEqual(1)
    expect.soft(left, `${label}: content uses the full panel width`).toBeLessThanOrEqual(32)
  }
}

async function capture(page: Page, width: number, name: string) {
  await noPageOverflow(page, `${width}px ${name}`)
  await shell(page, width, `${width}px ${name}`)
  if (SHOTS) {
    fs.mkdirSync(SHOTS, { recursive: true })
    await page.screenshot({ path: path.join(SHOTS, `${name}-${width}.png`), fullPage: true })
  }
}

test('no screen overflows the window at any width', async ({ page, browser, request }) => {
  test.setTimeout(300_000)

  await request.post('/auth/signup', {
    data: { username: 'layout', email: 'layout@example.com', password: PASSWORD },
  })
  const { access_token: token } = await (
    await request.post('/auth/login', { data: { username: 'layout', password: PASSWORD } })
  ).json()
  const auth = { Authorization: `Bearer ${token}` }

  for (const [title, name, content] of [
    ['Checkout log', 'checkout.log', LOG],
    ['DB guide', 'guide.md', RUNBOOK],
  ]) {
    const uploaded = await request.post('/admin/upload', {
      headers: auth,
      multipart: { title, file: { name, mimeType: 'text/plain', buffer: Buffer.from(content) } },
    })
    expect(uploaded.status()).toBe(201)
  }
  const workspace = await request.post('/workspaces', { headers: auth, data: { name: WORKSPACE_NAME } })
  expect(workspace.status()).toBe(201)
  const incident = await request.post('/incidents', {
    headers: auth,
    data: {
      title: `Checkout database timeouts ${LONG_WORD}`,
      description: `Customers see timeouts at checkout. ${'Pool usage is high. '.repeat(12)}`,
      severity: 'high',
    },
  })
  expect(incident.status()).toBe(201)
  const incidentTitle = (await incident.json()).title as string

  await page.setViewportSize({ width: 1440, height: 900 })
  await page.goto('/')
  await page.evaluate((value) => localStorage.setItem('token', value), token)

  // A visitor who is not signed in, at each width.
  const visitor = await (await browser.newContext()).newPage()
  const personal = "layout's workspace"

  for (const width of WIDTHS) {
    await page.setViewportSize({ width, height: 900 })
    await page.reload()
    await expect(page.getByLabel('Workspace', { exact: true })).toBeEnabled()
    await page.getByLabel('Workspace', { exact: true }).selectOption({ label: personal })

    await visitor.setViewportSize({ width, height: 900 })
    await visitor.goto('/')
    await expect(visitor.getByRole('button', { name: /Enter workspace/ })).toBeVisible()
    await noPageOverflow(visitor, `${width}px sign-in`)
    if (SHOTS) await visitor.screenshot({ path: path.join(SHOTS, `signin-${width}.png`), fullPage: true })

    // The long workspace name is readable in the sidebar.
    await page.getByLabel('Workspace', { exact: true }).selectOption({ label: WORKSPACE_NAME })
    await expect(page.getByText(WORKSPACE_NAME, { exact: true }).last()).toBeVisible()
    await capture(page, width, 'sidebar-long-workspace')
    await page.getByLabel('Workspace', { exact: true }).selectOption({ label: personal })

    await page.getByRole('button', { name: 'Incidents', exact: true }).click()
    await expect(page.getByRole('heading', { level: 1, name: 'Incidents' })).toBeVisible()
    await expect(page.getByText(incidentTitle)).toBeVisible()
    await capture(page, width, 'incidents')

    await page.getByText(incidentTitle).click()
    await expect(page.getByRole('region', { name: 'What we found in your logs' })).toBeVisible()
    await page.getByLabel('Ask a question about this incident').fill('Why are there database timeouts?')
    await page.getByRole('button', { name: 'Ask AI' }).click()
    await expect(page.getByRole('heading', { name: 'AI-generated recommendation' })).toBeVisible()
    await capture(page, width, 'incident-investigation')
    await columnPlacement(page, width, 'incident-investigation', true)

    const fromEvidence = page.getByRole('region', { name: 'Retrieved evidence' }).getByRole('button', { name: 'Open log file' }).first()
    await fromEvidence.click()
    await expect(page.getByRole('heading', { level: 1, name: 'Checkout log' })).toBeVisible()
    await expect(page.getByText('Showing 1–')).toBeVisible()
    await capture(page, width, 'log-from-evidence')

    await page.getByRole('navigation', { name: 'Breadcrumb' }).getByRole('button', { name: 'Incidents' }).click()

    await page.getByRole('button', { name: 'Documents', exact: true }).click()
    await expect(page.getByRole('heading', { level: 1, name: 'Documents' })).toBeVisible()
    await capture(page, width, 'documents')
    await columnPlacement(page, width, 'documents', false)

    await page.getByRole('listitem').filter({ hasText: 'checkout.log' }).getByRole('button', { name: 'Explore entries' }).click()
    await expect(page.getByText('Showing 1–')).toBeVisible()
    await page.getByRole('checkbox', { name: 'Load raw lines' }).check()
    await page.getByText('Ingestion details').click()
    await page.getByText('Recurring problems').click()
    await expect(page.getByText('Raw line', { exact: true }).first()).toBeVisible()
    await capture(page, width, 'log-explorer')
    await columnPlacement(page, width, 'log-explorer', false)

    // The table is the one thing allowed to scroll sideways, inside its own box.
    const table = await page.locator('.table-scroll').evaluate((element) => ({
      client: element.clientWidth,
      scroll: element.scrollWidth,
    }))
    expect.soft(table.client, `${width}px: table container fits the window`).toBeLessThanOrEqual(width)

    await page.getByRole('button', { name: 'Analytics', exact: true }).click()
    await expect(page.getByRole('heading', { level: 1, name: 'Analytics' })).toBeVisible()
    await expect(page.getByText('Total questions')).toBeVisible()
    await capture(page, width, 'analytics')
    await columnPlacement(page, width, 'analytics', false)

    await page.getByRole('button', { name: 'Workspace', exact: true }).click()
    await expect(page.getByRole('heading', { level: 1, name: 'Workspace' })).toBeVisible()
    await expect(page.getByRole('heading', { name: 'Members' })).toBeVisible()
    await capture(page, width, 'workspace')
  }
})

test('keyboard focus is always visible', async ({ page, request }) => {
  await request.post('/auth/signup', {
    data: { username: 'keys', email: 'keys@example.com', password: PASSWORD },
  })
  await page.setViewportSize({ width: 1280, height: 800 })
  await page.goto('/')
  await page.getByLabel('Username').fill('keys')
  await page.getByLabel('Password').fill(PASSWORD)
  await page.keyboard.press('Enter')
  await expect(page.getByLabel('Workspace', { exact: true })).toBeEnabled()

  for (const screen of ['Incidents', 'Documents', 'Analytics', 'Workspace']) {
    await page.getByRole('button', { name: screen, exact: true }).click()
    await page.locator('body').click({ position: { x: 600, y: 5 } })

    const unseen: string[] = []
    for (let step = 0; step < 14; step++) {
      await page.keyboard.press('Tab')
      const state = await page.evaluate(() => {
        const element = document.activeElement
        if (!element || element === document.body) return null
        const style = getComputedStyle(element)
        return {
          label: element.getAttribute('aria-label') ?? element.textContent?.trim().slice(0, 30) ?? element.tagName,
          visible: style.outlineStyle !== 'none' || style.boxShadow !== 'none',
        }
      })
      if (state && !state.visible) unseen.push(state.label)
    }
    expect.soft(unseen, `${screen}: focused controls with no visible focus style`).toEqual([])
  }
})
