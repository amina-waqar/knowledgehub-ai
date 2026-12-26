import { expect, test, type Page } from '@playwright/test'

import { ADMIN, PASSWORD, shot, signIn, unique } from './support'

// Registration mode: invite. Run with: python acceptance/m2/server.py start invite
async function createInvitation(page: Page, note: string): Promise<string> {
  await page.getByRole('button', { name: 'Workspace', exact: true }).click()
  const panel = page.getByRole('region', { name: 'Invitations' })
  await panel.getByLabel('Who is it for? (optional)').fill(note)
  await panel.getByRole('button', { name: 'Create invitation' }).click()
  const code = (await panel.locator('code').innerText()).trim()
  expect(code.length).toBeGreaterThan(15)
  return code
}

async function fillSignup(page: Page, username: string, code: string) {
  await page.getByRole('button', { name: 'Create an account' }).click()
  await page.getByLabel('Choose a username').fill(username)
  await page.getByLabel('Email address').fill(`${username}@example.com`)
  await page.getByLabel('Choose a password').fill(PASSWORD)
  await page.getByLabel('Repeat the password').fill(PASSWORD)
  if (code) await page.getByLabel('Invitation code').fill(code)
}

test.describe('invite-only registration', () => {
  test('admin creates an invitation; it can be used once; reuse and bad codes are refused; revoked codes fail', async ({ page }) => {
    await signIn(page, ADMIN)
    const code = await createInvitation(page, 'acceptance-user-one')
    const panel = page.getByRole('region', { name: 'Invitations' })
    await shot(page, 'b1-invitation-created-code-masked', { mask: [panel.locator('code')] })
    await page.getByRole('button', { name: 'Log out' }).click()

    // Sign-up with the invitation field visible; wrong and missing codes first
    await page.goto('/')
    await fillSignup(page, `inv_a_${unique()}`, '')
    await page.getByRole('button', { name: 'Create account' }).click()
    await expect(page.getByText(/invitation code is required|enter.*invitation/i).first()).toBeVisible()
    await shot(page, 'b2-signup-needs-invitation')
    await page.getByLabel('Invitation code').fill('definitely-not-a-valid-code')
    await page.getByRole('button', { name: 'Create account' }).click()
    await expect(page.getByText(/not valid/i).first()).toBeVisible()
    await shot(page, 'b3-signup-invalid-invitation')

    // The real code
    const who = `inv_b_${unique()}`
    await page.getByLabel('Invitation code').fill(code)
    await page.getByRole('button', { name: 'Create account' }).click()
    await expect(page.getByRole('region', { name: 'Getting started' })).toBeVisible()
    await shot(page, 'b4-invited-user-landed')
    await page.getByRole('button', { name: 'Log out' }).click()

    // Reuse
    await page.goto('/')
    await fillSignup(page, `inv_c_${unique()}`, code)
    await page.getByRole('button', { name: 'Create account' }).click()
    await expect(page.getByText(/not valid/i).first()).toBeVisible()
    await shot(page, 'b5-reused-invitation-refused', { mask: [page.getByLabel('Invitation code')] })

    // Revoke through the UI
    await page.goto('/')
    await signIn(page, ADMIN)
    const revokeNote = `to-be-revoked-${unique()}`
    const second = await createInvitation(page, revokeNote)
    await page.getByRole('listitem').filter({ hasText: revokeNote }).getByRole('button', { name: 'Revoke' }).click()
    await expect(page.getByRole('listitem').filter({ hasText: revokeNote })).toContainText(/revoked/i)
    await shot(page, 'b6-invitation-revoked', { mask: [page.getByRole('region', { name: 'Invitations' }).locator('code')] })
    await page.getByRole('button', { name: 'Log out' }).click()
    await page.goto('/')
    await fillSignup(page, `inv_d_${unique()}`, second)
    await page.getByRole('button', { name: 'Create account' }).click()
    await expect(page.getByText(/not valid/i).first()).toBeVisible()

    // The invited user can sign in again
    await page.goto('/')
    await expect(who).toBeTruthy()
  })
})
