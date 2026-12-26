import { expect, test, type Page } from '@playwright/test'

// The sidebar's select shows the active workspace.
async function expectWorkspace(page: Page, name: string) {
  await expect(page.getByLabel('Workspace', { exact: true }).locator('option:checked')).toHaveText(name)
}

const PASSWORD = 'e2e-user-password'
const stamp = (n: number) =>
  `2026-12-01T${String(10 + Math.floor(n / 3600)).padStart(2, '0')}:${String(Math.floor(n / 60) % 60).padStart(2, '0')}:${String(n % 60).padStart(2, '0')}Z`

const LOG = [
  ...Array.from({ length: 120 }, (_, n) => `${stamp(n)} INFO [cart] request ${n} completed`),
  `${stamp(200)} ERROR [checkout] database timeout, connection pool exhausted password=example-not-real`,
  `${stamp(201)} WARN [checkout] <img src=x onerror=alert(1)> slow response`,
  'a line nothing recognises',
].join('\n')

const RUNBOOK =
  '# Database timeouts\n\nDatabase timeouts are usually caused by connection pool exhaustion. Check pool usage.\n'

async function upload(page: Page, title: string, name: string, content: string) {
  await page.getByLabel('Document title').fill(title)
  await page.getByLabel('Choose file').setInputFiles({ name, mimeType: 'text/plain', buffer: Buffer.from(content) })
  await page.getByRole('button', { name: 'Upload Document' }).click()
}

test('upload, explore, investigate and delete a log', async ({ page, request }) => {
  const dialogs: string[] = []
  page.on('dialog', (dialog) => {
    dialogs.push(dialog.message())
    void dialog.dismiss()
  })

  await request.post('/auth/signup', {
    data: { username: 'carol', email: 'carol@example.com', password: PASSWORD },
  })
  await page.goto('/')
  await page.getByLabel('Username').fill('carol')
  await page.getByLabel('Password').fill(PASSWORD)
  await page.getByRole('button', { name: /Enter workspace/ }).click()
  await expect(page.getByLabel('Workspace', { exact: true })).toBeEnabled()

  await page.getByRole('button', { name: 'Documents' }).click()
  await upload(page, 'Checkout log', 'checkout.log', LOG)
  await expect(page.getByText(/uploaded successfully/)).toContainText('123 entries')
  await upload(page, 'Same again', 'again.log', LOG)
  await expect(page.getByRole('alert')).toContainText(/already/i)
  await upload(page, 'DB guide', 'guide.md', RUNBOOK)
  await expect(page.getByText('DB guide uploaded successfully')).toBeVisible()

  // Explore: paging, filters, search, masking, raw lines and markup.
  await page.getByRole('listitem').filter({ hasText: 'checkout.log' }).getByRole('button', { name: 'Explore entries' }).click()
  await expect(page.getByRole('heading', { level: 1, name: 'Checkout log' })).toBeVisible()
  await expect(page.getByText('Showing 1–50 of 123 entries')).toBeVisible()
  await expect(page.getByText('Raw line', { exact: true })).toHaveCount(0)
  await page.getByRole('button', { name: 'Next' }).click()
  await expect(page.getByText('Showing 51–100 of 123 entries')).toBeVisible()
  await page.getByRole('button', { name: 'Next' }).click()
  await expect(page.getByText('Showing 101–123 of 123 entries')).toBeVisible()
  await expect(page.getByRole('button', { name: 'Next' })).toBeDisabled()

  await page.getByRole('checkbox', { name: 'ERROR' }).check()
  await expect(page.getByText('Showing 1–1 of 1 entries')).toBeVisible()
  await expect(page.getByRole('cell', { name: /password=\[REDACTED:key_value\]/ })).toBeVisible()
  await expect(page.getByText('example-not-real')).toHaveCount(0)
  await page.getByRole('checkbox', { name: 'Load raw lines' }).check()
  await page.getByText('Raw line', { exact: true }).click()
  await expect(page.getByText('example-not-real')).toHaveCount(0)

  await page.getByRole('button', { name: 'Clear filters' }).click()
  await page.getByLabel('Service').selectOption('checkout')
  await page.getByLabel('Search messages').fill('slow response')
  await expect(page.getByText('Showing 1–1 of 1 entries')).toBeVisible()
  await expect(page.locator('.log-table')).toContainText('<img src=x onerror=alert(1)>')
  await expect(page.locator('.log-table img')).toHaveCount(0)

  // Ask about an incident: recommendation and evidence are separate.
  await page.getByRole('button', { name: 'Incidents' }).click()
  await page.getByLabel('Title', { exact: true }).fill('Database timeouts')
  await page.getByRole('button', { name: 'Create Incident' }).click()
  await page.getByLabel('Ask a question about this incident').fill('Why are there database timeouts?')
  await page.getByRole('button', { name: 'Ask AI' }).click()
  await expect(page.getByRole('heading', { name: 'AI-generated recommendation' })).toBeVisible()
  const evidence = page.getByRole('region', { name: 'Retrieved evidence' })
  await expect(evidence).toContainText('DB guide')
  await expect(evidence).toContainText('[L1]')
  await evidence.getByRole('button', { name: 'Open log file' }).first().click()
  await expect(page.getByRole('heading', { level: 1, name: 'Checkout log' })).toBeVisible()
  // The same file details as when opened from Documents.
  await expect(page.getByText('checkout.log', { exact: true })).toBeVisible()
  await expect(page.getByText(/Uploaded/)).toBeVisible()
  await expect(page.getByText('Processed', { exact: true })).toBeVisible()
  await page.getByRole('navigation', { name: 'Breadcrumb' }).getByRole('button', { name: 'Database timeouts' }).click()
  await expect(page.getByRole('heading', { name: 'AI-generated recommendation' })).toBeVisible()

  // Another workspace sees none of it.
  await page.getByRole('button', { name: '+ New workspace' }).click()
  await page.getByLabel('New workspace name').fill('Empty team')
  await page.getByRole('button', { name: 'Create', exact: true }).click()
  await expectWorkspace(page, 'Empty team')
  await page.getByRole('button', { name: 'Documents' }).click()
  await expect(page.getByText('No documents found.')).toBeVisible()
  await page.getByLabel('Workspace', { exact: true }).selectOption({ label: "carol's workspace" })

  // Deleting needs the second button.
  await page.getByRole('button', { name: 'Delete Checkout log' }).click()
  await page.getByRole('button', { name: 'Cancel' }).click()
  await expect(page.getByRole('heading', { name: 'Checkout log' })).toBeVisible()
  await page.getByRole('button', { name: 'Delete Checkout log' }).click()
  await page.getByRole('button', { name: 'Delete permanently' }).click()
  await expect(page.getByText('Checkout log was deleted.')).toBeVisible()
  await expect(page.getByRole('heading', { name: 'Checkout log' })).toHaveCount(0)

  // Also removes the runbook's stored file, so the run leaves nothing behind.
  await page.getByRole('button', { name: 'Delete DB guide' }).click()
  await page.getByRole('button', { name: 'Delete permanently' }).click()
  await expect(page.getByText('DB guide was deleted.')).toBeVisible()

  // A token the server refuses returns to the sign-in screen.
  await page.evaluate(() => localStorage.setItem('token', 'expired'))
  await page.reload()
  // An ended session asks to sign in again over the page rather than discarding it.
  await expect(page.getByRole('dialog')).toContainText('Your session has ended')
  expect(dialogs).toEqual([])
})
