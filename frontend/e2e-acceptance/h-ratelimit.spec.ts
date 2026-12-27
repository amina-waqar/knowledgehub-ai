import { expect, test } from '@playwright/test'

import { observe, PASSWORD, shot, signIn, unique } from './support'

// Rate limiting must be ON: python acceptance/m2/server.py start open AUTH_RATE_WINDOW_SECONDS=20
test('repeated wrong passwords in the browser end in a clear "try again later" message, not a lockout', async ({ page, request }) => {
  test.setTimeout(120_000)
  const username = `rl_ui_${unique()}`
  expect((await request.post('/auth/signup', { data: { username, email: `${username}@example.com`, password: PASSWORD } })).status()).toBe(201)
  await page.goto('/')
  let message = ''
  for (let i = 0; i < 7; i++) {
    await page.getByLabel('Username').fill(username)
    await page.getByLabel('Password', { exact: true }).fill(`wrong-password-number-${i}`)
    await page.getByRole('button', { name: 'Enter workspace' }).click()
    await page.waitForTimeout(700)
    message = await page.locator('.login-error, [role="alert"]').first().innerText().catch(() => '')
    if (/too many|try again|wait/i.test(message)) break
  }
  observe('ui-rate-limit-message', message)
  expect(message).toMatch(/too many|try again|wait/i)
  await shot(page, 'l1-rate-limited-signin')
  // The right password is refused while blocked, and accepted once the window has passed
  await page.getByLabel('Password', { exact: true }).fill(PASSWORD)
  await page.getByRole('button', { name: 'Enter workspace' }).click()
  await page.waitForTimeout(800)
  await expect(page.getByRole('button', { name: 'Log out' })).toHaveCount(0)
  await page.waitForTimeout(22_000)
  await page.getByRole('button', { name: 'Enter workspace' }).click()
  await expect(page.getByRole('button', { name: 'Log out' })).toBeVisible()
  void signIn
})
