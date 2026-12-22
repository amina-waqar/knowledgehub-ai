import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'

import { expect, test, type Page } from '@playwright/test'

// Not part of the normal run:  PERF=<results.json> npm run test:e2e -- performance
// PERF_NO_CSS=1 serves empty stylesheets, to separate the cost of styling.
const OUTPUT = process.env.PERF
const NO_CSS = process.env.PERF_NO_CSS === '1'
const ENTRIES = 50_000
const REPEATS = 30
const COLD_LOADS = 10
const API_REPEATS = 50
const PASSWORD = 'e2e-user-password'

test.skip(!OUTPUT, 'Set PERF to a results file to measure.')

function syntheticLog(): string {
  const services = ['checkout', 'cart', 'auth', 'nginx']
  const levels = ['INFO', 'INFO', 'INFO', 'INFO', 'INFO', 'INFO', 'INFO', 'WARN', 'WARN', 'ERROR']
  return Array.from({ length: ENTRIES }, (_, n) => {
    const time = new Date(Date.UTC(2026, 0, 1) + n * 1000).toISOString()
    return `${time} ${levels[(n * 7) % 10]} [${services[n % 4]}] request ${n} finished in ${(n * 37) % 900} ms`
  }).join('\n')
}

const FIRST_PAGE = new RegExp(`Showing 1–50 of ${ENTRIES.toLocaleString('en-US')} entries`)

type Request = { name: string; start: number; ttfb: number; download: number; end: number }
type Sample = {
  polled: number
  total: number
  painted: number
  requests: Request[]
}

/*
  Runs inside the page before any of its scripts. The clock starts at the
  browser's own click or input event, so nothing that Playwright does around the
  action (scrolling, waiting for the element to settle) is counted, and it stops
  when the expected text is in the document, with a second reading after the next
  frame has been produced. Requests come from the browser's resource timing.
*/
function installProbe(token: string) {
  localStorage.setItem('token', token)
  const scope = window as unknown as Record<string, unknown>
  let startedAt: number | null = null
  let waiting: { pattern: RegExp; resolve: (value: unknown) => void } | null = null

  const requestsSince = (since: number) =>
    (performance.getEntriesByType('resource') as PerformanceResourceTiming[])
      .filter((entry) => entry.initiatorType === 'fetch' && entry.startTime >= since)
      .map((entry) => ({
        name: new URL(entry.name).pathname,
        start: entry.startTime - since,
        ttfb: entry.responseStart - entry.requestStart,
        download: entry.responseEnd - entry.responseStart,
        end: entry.responseEnd - since,
      }))

  const begin = () => {
    if (waiting && startedAt === null) startedAt = performance.now()
  }
  addEventListener('click', begin, true)
  addEventListener('input', begin, true)

  const check = () => {
    if (!waiting || startedAt === null) return
    if (!waiting.pattern.test(document.body.textContent ?? '')) return
    const since = startedAt
    const visible = performance.now() - since
    const resolve = waiting.resolve
    waiting = null
    startedAt = null
    requestAnimationFrame(() =>
      requestAnimationFrame(() =>
        resolve({ total: visible, painted: performance.now() - since, requests: requestsSince(since) })
      )
    )
  }
  new MutationObserver(check).observe(document, { subtree: true, childList: true, characterData: true })

  scope.__expect = (source: string, flags: string) => {
    performance.clearResourceTimings()
    startedAt = null
    return new Promise((resolve) => {
      waiting = { pattern: new RegExp(source, flags), resolve }
      setTimeout(() => resolve(null), 15_000)
    })
  }

  // A page load starts at the navigation, so its clock needs no event.
  scope.__loaded = new Promise((resolve) => {
    const done = () => {
      if (!(document.body?.textContent ?? '').includes('No incidents found.')) return false
      const visible = performance.now()
      requestAnimationFrame(() =>
        requestAnimationFrame(() => {
          const navigation = performance.getEntriesByType('navigation')[0] as PerformanceNavigationTiming
          const paint = performance.getEntriesByName('first-contentful-paint')[0]
          const resources = (performance.getEntriesByType('resource') as PerformanceResourceTiming[]).map((entry) => ({
            name: new URL(entry.name).pathname,
            kind: entry.initiatorType,
            start: entry.startTime,
            ttfb: entry.responseStart - entry.requestStart,
            end: entry.responseEnd,
            transferred: entry.transferSize,
          }))
          resolve({
            total: visible,
            painted: performance.now(),
            documentEnd: navigation.responseEnd,
            domContentLoaded: navigation.domContentLoadedEventEnd,
            firstContentfulPaint: paint ? paint.startTime : null,
            resources,
          })
        })
      )
      return true
    }
    const watcher = new MutationObserver(() => {
      if (done()) watcher.disconnect()
    })
    watcher.observe(document, { subtree: true, childList: true, characterData: true })
    setTimeout(() => resolve(null), 15_000)
  })
}

const median = (values: number[]) => [...values].sort((a, b) => a - b)[Math.floor(values.length / 2)]
const percentile = (values: number[], fraction: number) => {
  const sorted = [...values].sort((a, b) => a - b)
  return sorted[Math.min(sorted.length - 1, Math.ceil(fraction * sorted.length) - 1)]
}
const round = (value: number) => Math.round(value * 10) / 10
const stats = (values: number[]) => ({
  n: values.length,
  median: round(median(values)),
  p95: round(percentile(values, 0.95)),
  min: round(Math.min(...values)),
  max: round(Math.max(...values)),
})
// "/logs/12/entries" and "/logs/13/entries" are the same request for this purpose.
const label = (name: string) => name.replace(/\/\d+/g, '/:id')

function summarise(samples: Sample[]) {
  const last = (s: Sample) => Math.max(...s.requests.map((r) => r.end))
  const first = (s: Sample) => Math.min(...s.requests.map((r) => r.start))
  const withRequests = samples.filter((s) => s.requests.length > 0)
  const byRequest: Record<string, { start: number[]; ttfb: number[]; download: number[]; end: number[] }> = {}
  for (const sample of withRequests) {
    for (const request of sample.requests) {
      const group = (byRequest[label(request.name)] ??= { start: [], ttfb: [], download: [], end: [] })
      group.start.push(request.start)
      group.ttfb.push(request.ttfb)
      group.download.push(request.download)
      group.end.push(request.end)
    }
  }
  return {
    visible_ms: stats(samples.map((s) => s.total)),
    painted_ms: stats(samples.map((s) => s.painted)),
    polled_ms: stats(samples.map((s) => s.polled)),
    requests_per_action: median(samples.map((s) => s.requests.length)),
    // Time from the input event until the first request is sent (debounce included).
    first_request_sent_ms: withRequests.length ? stats(withRequests.map(first)) : null,
    // Time from the last response arriving until the text is in the document.
    render_after_last_response_ms: withRequests.length ? stats(withRequests.map((s) => s.total - last(s))) : null,
    requests: Object.fromEntries(
      Object.entries(byRequest).map(([name, group]) => [
        name,
        {
          sent_at_ms: round(median(group.start)),
          backend_wait_ms: round(median(group.ttfb)),
          download_ms: round(median(group.download)),
          answered_at_ms: round(median(group.end)),
        },
      ])
    ),
  }
}

async function measure(page: Page, source: RegExp, action: () => Promise<unknown>): Promise<Sample> {
  const result = page.evaluate(
    ({ pattern, flags }) => (window as unknown as { __expect: (s: string, f: string) => Promise<unknown> }).__expect(pattern, flags),
    { pattern: source.source, flags: source.flags }
  )
  const began = Date.now()
  await action()
  await expect(page.getByText(source).first()).toBeVisible()
  const polled = Date.now() - began
  const found = (await result) as Omit<Sample, 'polled'> | null
  if (!found) throw new Error(`The page never showed ${source}`)
  // Lets trailing work (a second request, an effect) finish before the next sample.
  await page.waitForTimeout(150)
  return { polled, ...found }
}

test('measure loading, filtering and paging', async ({ page, browser, request }) => {
  test.setTimeout(900_000)
  await request.post('/auth/signup', {
    data: { username: 'perf', email: 'perf@example.com', password: PASSWORD },
  })
  const { access_token: token } = await (
    await request.post('/auth/login', { data: { username: 'perf', password: PASSWORD } })
  ).json()
  const authorised = { Authorization: `Bearer ${token}` }
  const uploaded = await request.post('/admin/upload', {
    headers: authorised,
    multipart: {
      title: 'Large log',
      file: { name: 'large.log', mimeType: 'text/plain', buffer: Buffer.from(syntheticLog()) },
    },
    timeout: 300_000,
  })
  expect(uploaded.status()).toBe(201)
  const listed = (await (await request.get('/documents', { headers: authorised })).json()) as { documents: { id: number }[] }
  const documentId = listed.documents[0].id
  // The app sends its workspace with every call, so the timing does too.
  const spaces = (await (await request.get('/workspaces', { headers: authorised })).json()) as { workspaces: { id: number }[] }
  const appHeaders = { ...authorised, 'X-Workspace-Id': String(spaces.workspaces[0].id) }

  const emptyStyles = (target: { route: Page['route'] }) =>
    NO_CSS ? target.route('**/*.css', (route) => route.fulfill({ status: 200, contentType: 'text/css', body: '' })) : undefined

  // A fixed piece of work, timed in the page at the start and the end, so the run
  // records how fast this machine was while it measured.
  const calibrate = () =>
    page.evaluate(() => {
      const runs: number[] = []
      for (let n = 0; n < 7; n++) {
        const began = performance.now()
        let sum = 0
        for (let i = 0; i < 20_000_000; i++) sum += i % 7
        if (sum < 0) throw new Error('unreachable')
        runs.push(performance.now() - began)
      }
      return runs.sort((a, b) => a - b)[3]
    })

  // Backend alone: no browser, no rendering. Measured from Node, so it includes
  // the HTTP client; the browser's own figure for the same calls is in "requests".
  const apiPaths: Record<string, string> = {
    documents: '/documents',
    summary: `/logs/${documentId}/summary`,
    first_page: `/logs/${documentId}/entries?include_total=true&limit=50&offset=0`,
    error_filter: `/logs/${documentId}/entries?level=ERROR&include_total=true&limit=50&offset=0`,
    search: `/logs/${documentId}/entries?q=request%204999&include_total=true&limit=50&offset=0`,
    second_page: `/logs/${documentId}/entries?limit=50&offset=50`,
  }
  async function timeApi() {
    const out: Record<string, ReturnType<typeof stats>> = {}
    for (const [name, url] of Object.entries(apiPaths)) {
      const times: number[] = []
      for (let n = 0; n < API_REPEATS + 5; n++) {
        const began = performance.now()
        const response = await request.get(url, { headers: appHeaders })
        await response.body()
        if (n >= 5) times.push(performance.now() - began)
        expect(response.status()).toBe(200)
      }
      out[name] = stats(times)
    }
    // Opening the Explorer sends the summary and the first page together.
    const together: number[] = []
    const summaryTogether: number[] = []
    for (let n = 0; n < API_REPEATS + 5; n++) {
      const began = performance.now()
      let summaryDone = 0
      await Promise.all([
        request.get(apiPaths.summary, { headers: appHeaders }).then(async (r) => {
          await r.body()
          summaryDone = performance.now() - began
        }),
        request.get(apiPaths.first_page, { headers: appHeaders }).then(async (r) => {
          await r.body()
          if (n >= 5) together.push(performance.now() - began)
        }),
      ])
      if (n >= 5) summaryTogether.push(summaryDone)
    }
    // The same calls with a pause between them, as a person would make them. On
    // this class of laptop a processor that has just been idle answers the same
    // request about twice as slowly as one in a tight loop.
    for (const name of ['first_page', 'error_filter']) {
      const paced: number[] = []
      for (let n = 0; n < 35; n++) {
        await new Promise((resolve) => setTimeout(resolve, 250))
        const began = performance.now()
        await (await request.get(apiPaths[name], { headers: appHeaders })).body()
        if (n >= 5) paced.push(performance.now() - began)
      }
      out[`${name}_paced`] = stats(paced)
    }
    out.first_page_while_summary_runs = stats(together)
    out.summary_while_first_page_runs = stats(summaryTogether)
    return out
  }

  const probe = (target: { addInitScript: Page['addInitScript'] }) => target.addInitScript(installProbe, token)

  // Cold: a new browser context each time, so the page, script and styles all
  // come over the network. Warm: reloads in one context, where they are cached.
  const cold: unknown[] = []
  for (let n = 0; n < COLD_LOADS; n++) {
    const context = await browser.newContext()
    await emptyStyles(context)
    await probe(context)
    const fresh = await context.newPage()
    await fresh.goto('/')
    cold.push(await fresh.evaluate(() => (window as unknown as { __loaded: Promise<unknown> }).__loaded))
    await context.close()
  }
  const coldLoads = cold as { total: number; painted: number; firstContentfulPaint: number; documentEnd: number }[]

  await emptyStyles(page.context())
  await probe(page)
  await page.goto('/')
  await expect(page.getByText('No incidents found.')).toBeVisible()
  const calibrationStart = await calibrate()
  const apiBefore = await timeApi()

  const warm: { total: number; painted: number; resources: { name: string; kind: string; start: number; ttfb: number; end: number; transferred: number }[]; firstContentfulPaint: number; documentEnd: number }[] = []
  const reloadPolled: number[] = []
  for (let n = 0; n < REPEATS + 1; n++) {
    const began = Date.now()
    await page.reload()
    await expect(page.getByText('No incidents found.')).toBeVisible()
    reloadPolled.push(Date.now() - began)
    warm.push(await page.evaluate(() => (window as unknown as { __loaded: Promise<never> }).__loaded))
    await page.waitForTimeout(150)
  }
  // The first reload after the cold load is not yet a steady state.
  warm.shift()
  reloadPolled.shift()
  const calibrationAfterLoads = await calibrate()

  // Where the three requests of a reload start and end, to see which wait on which.
  const chain: Record<string, { start: number[]; end: number[]; ttfb: number[] }> = {}
  for (const load of warm) {
    for (const resource of load.resources.filter((r) => r.kind === 'fetch')) {
      const group = (chain[label(resource.name)] ??= { start: [], end: [], ttfb: [] })
      group.start.push(resource.start)
      group.end.push(resource.end)
      group.ttfb.push(resource.ttfb)
    }
  }

  const openDocuments = () => page.getByRole('button', { name: 'Documents', exact: true })
  const documentSamples: Sample[] = []
  const openSamples: Sample[] = []
  const filterSamples: Sample[] = []
  const searchSamples: Sample[] = []
  const nextSamples: Sample[] = []

  // The first Documents and first Explorer open of a fresh page are kept apart:
  // they are the cold case for the server and for the lazily used code paths.
  const firstDocuments = await measure(page, /large\.log/, () => openDocuments().click())
  const firstOpen = await measure(page, FIRST_PAGE, () => page.getByRole('button', { name: 'Explore entries' }).click())
  await expect(page.getByRole('region', { name: 'File summary' })).toBeVisible()

  for (let n = 0; n < REPEATS; n++) {
    filterSamples.push(await measure(page, /Showing 1–50 of 5,000 entries/, () => page.getByRole('checkbox', { name: 'ERROR' }).check()))
    await measure(page, FIRST_PAGE, () => page.getByRole('checkbox', { name: 'ERROR' }).uncheck())
    // Typed key by key, so the debounce is part of the figure.
    searchSamples.push(await measure(page, /of 11 entries/, () => page.getByLabel('Search messages').pressSequentially('request 4999', { delay: 30 })))
    await measure(page, FIRST_PAGE, () => page.getByRole('button', { name: 'Clear filters' }).click())
    nextSamples.push(await measure(page, /Showing 51–100/, () => page.getByRole('button', { name: 'Next' }).click()))
    await measure(page, /Showing 1–50 of/, () => page.getByRole('button', { name: 'Previous' }).click())
  }

  // Back to Documents and into the Explorer again, repeatedly.
  for (let n = 0; n < REPEATS; n++) {
    await page.getByRole('navigation', { name: 'Breadcrumb' }).getByRole('button', { name: 'Documents' }).click()
    await page.waitForTimeout(150)
    await page.getByRole('button', { name: 'Incidents', exact: true }).click()
    await page.waitForTimeout(150)
    documentSamples.push(await measure(page, /large\.log/, () => openDocuments().click()))
    openSamples.push(await measure(page, FIRST_PAGE, () => page.getByRole('button', { name: 'Explore entries' }).click()))
    await expect(page.getByRole('region', { name: 'File summary' })).toBeVisible()
  }

  const calibrationAfterActions = await calibrate()
  const calibrationEnd = await calibrate()
  const apiAfter = await timeApi()
  const entriesBody = await (await request.get(apiPaths.first_page, { headers: authorised })).body()

  const results = {
    conditions: {
      entries: ENTRIES,
      warm_samples: REPEATS,
      cold_loads: COLD_LOADS,
      api_samples: API_REPEATS,
      styles: NO_CSS ? 'emptied' : 'application',
      machine: `${os.cpus()[0].model.trim()} x${os.cpus().length}`,
      node: process.version,
      browser: browser.version(),
      // Milliseconds for a fixed loop, at the start and the end of the run.
      calibration_ms: {
        start: round(calibrationStart),
        after_loads: round(calibrationAfterLoads),
        after_actions: round(calibrationAfterActions),
        end: round(calibrationEnd),
      },
      readings:
        'visible = input event to text in the document; painted = to the second frame after that; polled = Playwright wait, which checks at 0, 100, 250 and 500 ms (the method the first baseline used).',
    },
    page_load: {
      cold: {
        visible_ms: stats(coldLoads.map((l) => l.total)),
        painted_ms: stats(coldLoads.map((l) => l.painted)),
        first_contentful_paint_ms: stats(coldLoads.map((l) => l.firstContentfulPaint)),
        document_received_ms: stats(coldLoads.map((l) => l.documentEnd)),
      },
      warm: {
        visible_ms: stats(warm.map((l) => l.total)),
        painted_ms: stats(warm.map((l) => l.painted)),
        polled_ms: stats(reloadPolled),
        polled_samples_ms: reloadPolled,
        first_contentful_paint_ms: stats(warm.map((l) => l.firstContentfulPaint)),
        document_received_ms: stats(warm.map((l) => l.documentEnd)),
        requests: Object.fromEntries(
          Object.entries(chain).map(([name, group]) => [
            name,
            { sent_at_ms: round(median(group.start)), backend_wait_ms: round(median(group.ttfb)), answered_at_ms: round(median(group.end)) },
          ])
        ),
      },
    },
    first_open_documents: { visible_ms: round(firstDocuments.total), requests: firstDocuments.requests.length },
    first_open_explorer: { visible_ms: round(firstOpen.total), requests: firstOpen.requests.length },
    open_documents: summarise(documentSamples),
    open_explorer: summarise(openSamples),
    severity_filter: summarise(filterSamples),
    typed_search: summarise(searchSamples),
    next_page: summarise(nextSamples),
    backend_alone: { first_pass_before_browser: apiBefore, second_pass_after_browser: apiAfter },
    entries_response_bytes: entriesBody.length,
  }
  fs.writeFileSync(path.resolve(OUTPUT!), JSON.stringify(results, null, 2))
  console.log(JSON.stringify(results, null, 2))
})
