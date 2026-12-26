import { expect, test } from '@playwright/test'

import { ADMIN, DEMO, shot, signIn } from './support'

// Registration mode: closed. Run with: python acceptance/m2/server.py start closed
test.describe('closed registration', () => {
  test('the sign-in screen offers no sign-up; sign in, wrong password, password toggle, log out and back in', async ({ page, request }) => {
    await page.goto('/')
    await expect(page.getByRole('button', { name: 'Enter workspace' })).toBeVisible()
    await expect(page.getByRole('button', { name: 'Create an account' })).toHaveCount(0)
    await shot(page, 'a1-closed-signin')

    // Password visibility control
    const password = page.getByLabel('Password', { exact: true })
    await password.fill('typed-secret-value')
    expect(await password.getAttribute('type')).toBe('password')
    await page.getByRole('button', { name: 'Show', exact: true }).click()
    expect(await password.getAttribute('type')).toBe('text')
    await page.getByRole('button', { name: 'Hide', exact: true }).click()
    expect(await password.getAttribute('type')).toBe('password')

    // Wrong credentials: a generic error, nothing signed in
    await page.getByLabel('Username').fill(DEMO.username)
    await page.getByRole('button', { name: 'Enter workspace' }).click()
    await expect(page.getByText('Invalid username or password.')).toBeVisible()
    await shot(page, 'a2-invalid-credentials')

    // Empty fields: validation before any request
    await page.reload()
    const enter = page.getByRole('button', { name: 'Enter workspace' })
    // With both fields empty the button is disabled (a submit cannot even be attempted)
    await expect(enter).toBeDisabled()
    await shot(page, 'a3-empty-submit')

    // Direct backend call is refused whatever the screen shows
    const r = await request.post('/auth/signup', { data: { username: 'ui_closed_probe', email: 'ui_closed_probe@example.com', password: 'Some-Long-Passphrase-1' } })
    expect(r.status()).toBe(403)

    // Valid sign in, log out, sign in again
    await signIn(page, DEMO)
    await shot(page, 'a4-signed-in-demo')
    await page.getByRole('button', { name: 'Log out' }).click()
    await expect(page.getByRole('button', { name: 'Enter workspace' })).toBeVisible()
    await signIn(page, DEMO)
    expect(await page.evaluate(() => JSON.stringify({ ...localStorage }) + JSON.stringify({ ...sessionStorage }))).not.toContain(DEMO.password)
  })

  test('admin can sign in; invitations panel is not offered in closed mode', async ({ page }) => {
    await signIn(page, ADMIN)
    await expect(page.getByRole('region', { name: 'Invitations' })).toHaveCount(0)
  })
})
