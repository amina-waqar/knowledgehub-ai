import { expect, test } from '@playwright/test'

import { observe, PASSWORD, shot, signIn, unique } from './support'

// Needs a server whose tokens last one minute:
//   python acceptance/m2/server.py start open AUTH_RATE_LIMIT_ENABLED=false ACCESS_TOKEN_EXPIRE_MINUTES=1
async function makeUser(request: import('@playwright/test').APIRequestContext) {
  const username = `sess_${unique()}`
  const r = await request.post('/auth/signup', { data: { username, email: `${username}@example.com`, password: PASSWORD } })
  expect(r.status()).toBe(201)
  const login = await request.post('/auth/login', { data: { username, password: PASSWORD } })
  const token = (await login.json()).access_token as string
  const h = { Authorization: `Bearer ${token}` }
  await request.post('/admin/upload', {
    headers: h,
    multipart: { title: 'logs', file: { name: 'a.log', mimeType: 'text/plain', buffer: Buffer.from('2026-12-10T09:30:00Z ERROR [pay] charge failed: timeout\n'.repeat(3)) } },
  })
  const inc = await request.post('/incidents', { headers: h, data: { title: 'Session test incident', description: 'Customers cannot pay.' } })
  expect(inc.status()).toBe(201)
  return username
}

test.describe('session expiry', () => {
  test('a session that ends while a question is being typed keeps the text and the page', async ({ page, request }) => {
    test.setTimeout(300_000)
    const username = await makeUser(request)
    await signIn(page, { username, password: PASSWORD })
    await page.getByRole('button', { name: 'Incidents' }).click()
    await page.getByText('Session test incident').first().click()
    const question = page.getByLabel('Ask a question about this incident')
    await question.fill('Why can nobody pay? (typed before the session ended)')
    const started = Date.now()
    await page.waitForTimeout(65_000) // the one-minute token has now expired
    await page.getByRole('button', { name: 'Ask AI' }).click()
    const dialog = page.getByRole('dialog')
    await expect(dialog).toContainText('Your session has ended')
    observe('session-dialog-text', await dialog.innerText())
    observe('seconds-until-dialog', (Date.now() - started) / 1000)
    await expect(question).toHaveValue('Why can nobody pay? (typed before the session ended)')
    await shot(page, 'e1-session-ended-while-typing')

    // Wrong password first, then the right one
    await dialog.getByLabel('Password', { exact: true }).fill('wrong-password-here')
    await dialog.getByRole('button', { name: 'Sign in' }).click()
    await expect(dialog).toContainText(/invalid|incorrect/i)
    await shot(page, 'e2-session-dialog-wrong-password')
    await dialog.getByLabel('Password', { exact: true }).fill(PASSWORD)
    await dialog.getByRole('button', { name: 'Sign in' }).click()
    await expect(dialog).toBeHidden()
    await expect(question).toHaveValue('Why can nobody pay? (typed before the session ended)')
    await expect(page.getByRole('navigation', { name: 'Main' }).getByRole('button', { name: 'Incidents' })).toHaveAttribute('aria-current', 'page')
    await shot(page, 'e3-after-reauth-same-page-same-text')
    expect(await page.evaluate(() => JSON.stringify({ ...localStorage }) + JSON.stringify({ ...sessionStorage }))).not.toContain(PASSWORD)
    // After signing back in the question can now be sent (not tried against the model here)
    await expect(page.getByRole('button', { name: 'Ask AI' })).toBeEnabled()
  })

  test('an expired token on a fresh page load asks for sign-in and returns to the page the user was on', async ({ page, request }) => {
    test.setTimeout(300_000)
    const username = await makeUser(request)
    await signIn(page, { username, password: PASSWORD })
    await page.getByRole('button', { name: 'Documents' }).click()
    await expect(page.getByRole('navigation', { name: 'Main' }).getByRole('button', { name: 'Documents' })).toHaveAttribute('aria-current', 'page')
    await page.waitForTimeout(65_000)
    await page.reload()
    await shot(page, 'e4-reload-with-expired-token')
    observe('after-reload-expired-token', await page.locator('body').innerText())
    const dialogOrLogin = page.getByRole('dialog').or(page.getByRole('button', { name: 'Enter workspace' }))
    await expect(dialogOrLogin.first()).toBeVisible()
    if (await page.getByRole('dialog').isVisible()) {
      await expect(page.getByRole('dialog').getByLabel('Username')).toHaveValue(username)
      await page.getByRole('dialog').getByLabel('Password', { exact: true }).fill(PASSWORD)
      await page.getByRole('dialog').getByRole('button', { name: 'Sign in' }).click()
    } else {
      await page.getByLabel('Username').fill(username)
      await page.getByLabel('Password', { exact: true }).fill(PASSWORD)
      await page.getByRole('button', { name: 'Enter workspace' }).click()
    }
    await expect(page.getByRole('navigation', { name: 'Main' }).getByRole('button', { name: 'Documents' })).toHaveAttribute('aria-current', 'page')
    await shot(page, 'e5-returned-to-documents')
  })
})
