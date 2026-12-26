import path from 'node:path'

import { expect, test } from '@playwright/test'

import { DATA, observe, PASSWORD, shot, signIn, signUp, unique } from './support'

// Registration mode: open. Run with: python acceptance/m2/server.py start open AUTH_RATE_LIMIT_ENABLED=false
test.describe('open registration: account handling', () => {
  test('sign-up validation, duplicates, workspace creation, logout and login', async ({ page, request }) => {
    const name = `ui_user_${unique()}`
    await page.goto('/')
    await page.getByRole('button', { name: 'Create an account' }).click()
    await expect(page.getByRole('heading', { name: 'Get started' })).toBeVisible()
    await shot(page, 'c1-signup-empty')

    // Each validation message
    await page.getByRole('button', { name: 'Create account' }).click()
    await shot(page, 'c2-signup-empty-submit')
    observe('signup-empty-submit', await page.locator('form').innerText())

    await page.getByLabel('Choose a username').fill('a b')
    await page.getByLabel('Email address').fill('not-an-email')
    await page.getByLabel('Choose a password').fill('short')
    await page.getByLabel('Repeat the password').fill('different')
    await page.getByRole('button', { name: 'Create account' }).click()
    await shot(page, 'c3-signup-all-errors')
    observe('signup-all-errors', await page.locator('form').innerText())

    // Password mismatch alone
    await page.getByLabel('Choose a username').fill(name)
    await page.getByLabel('Email address').fill(`${name}@example.com`)
    await page.getByLabel('Choose a password').fill(PASSWORD)
    await page.getByLabel('Repeat the password').fill(PASSWORD + 'x')
    await page.getByRole('button', { name: 'Create account' }).click()
    await expect(page.getByText('The two passwords do not match.')).toBeVisible()
    await shot(page, 'c4-password-mismatch')

    // A common password is refused by the server and the message reaches the screen
    await page.getByLabel('Choose a password').fill('password1234')
    await page.getByLabel('Repeat the password').fill('password1234')
    await page.getByRole('button', { name: 'Create account' }).click()
    await expect(page.getByText(/too common/i)).toBeVisible()
    await shot(page, 'c5-common-password')

    // Visibility toggles on both fields
    const pw = page.getByLabel('Choose a password')
    await pw.fill(PASSWORD)
    await page.getByRole('button', { name: 'Show', exact: true }).first().click()
    expect(await pw.getAttribute('type')).toBe('text')
    await page.getByRole('button', { name: 'Hide', exact: true }).first().click()

    // Success
    await page.getByLabel('Repeat the password').fill(PASSWORD)
    await page.getByRole('button', { name: 'Create account' }).click()
    await expect(page.getByRole('region', { name: 'Getting started' })).toBeVisible()
    await expect(page.locator('aside').getByText(`${name}'s workspace`).last()).toBeVisible()
    await shot(page, 'c6-after-signup-personal-workspace')

    // Log out, log back in
    await page.getByRole('button', { name: 'Log out' }).click()
    await expect(page.getByRole('button', { name: 'Enter workspace' })).toBeVisible()
    await signIn(page, { username: name, password: PASSWORD })
    await expect(page.locator('aside').getByText(`${name}'s workspace`).last()).toBeVisible()

    // Duplicate account through the UI (same username, same email)
    await page.getByRole('button', { name: 'Log out' }).click()
    await page.goto('/')
    await page.getByRole('button', { name: 'Create an account' }).click()
    await page.getByLabel('Choose a username').fill(name)
    await page.getByLabel('Email address').fill(`${name}@example.com`)
    await page.getByLabel('Choose a password').fill(PASSWORD)
    await page.getByLabel('Repeat the password').fill(PASSWORD)
    await page.getByRole('button', { name: 'Create account' }).click()
    await expect(page.getByText(/could not create that account/i)).toBeVisible()
    await shot(page, 'c7-duplicate-account')
    observe('duplicate-account-message', await page.locator('form').innerText())

    // "Sign in instead" path exists on the sign-up screen
    await expect(page.getByRole('button', { name: /sign in/i }).first()).toBeVisible()
    expect(await page.evaluate(() => JSON.stringify({ ...localStorage }) + JSON.stringify({ ...sessionStorage }))).not.toContain(PASSWORD)
    void request
  })
})

test.describe('open registration: a first-time user', () => {
  test('complete first-time journey, written from the point of view of someone who has never seen the tool', async ({ page }) => {
    test.setTimeout(900_000)
    const name = `newbie_${unique()}`
    await page.setViewportSize({ width: 1280, height: 800 })
    const t0 = Date.now()
    await signUp(page, name)
    const guide = page.getByRole('region', { name: 'Getting started' })
    await expect(guide).toBeVisible()
    observe('first-landing-guide-text', await page.locator('main').innerText())
    await shot(page, 'd1-first-landing')

    await page.getByRole('button', { name: 'See a sample investigation' }).click()
    await expect(page.getByText('This is an invented example.', { exact: true })).toBeVisible()
    observe('sample-investigation-text', await page.locator('main').innerText())
    await shot(page, 'd2-sample-investigation', { fullPage: true })

    // Upload
    await page.getByRole('button', { name: 'Documents' }).click()
    await shot(page, 'd3-documents-empty')
    await page.getByLabel('Document title').fill('Shop logs, Thursday morning')
    await page.getByLabel('Choose file').setInputFiles(path.join(DATA, 'S1_checkout_db.log'))
    await page.getByRole('button', { name: 'Upload Document' }).click()
    await expect(page.getByText(/uploaded successfully/)).toBeVisible()
    await shot(page, 'd4-uploaded')
    observe('upload-feedback', await page.locator('main').innerText())

    // Describe the problem in everyday words with an approximate time
    await page.getByRole('button', { name: 'Incidents' }).click()
    await shot(page, 'd5-incident-form')
    observe('incident-form-text', await page.locator('main').innerText())
    await page.getByLabel('Title').fill('People cannot pay')
    await page.getByLabel('Description').fill('Customers say the pay button just spins and then shows an error.')
    await page.getByText('More details (optional)').click()
    await page.getByLabel('When did it start? (optional)').fill('2026-12-10T09:32')
    await shot(page, 'd6-incident-form-filled')
    await page.getByRole('button', { name: 'Create Incident' }).click()

    const found = page.getByRole('region', { name: 'What we found in your logs' })
    await expect(found).toBeVisible()
    await expect(found.getByText(/match/).first()).toBeVisible()
    observe('findings-text', await found.innerText())
    await shot(page, 'd7-findings')
    await found.scrollIntoViewIfNeeded()
    await shot(page, 'd8-findings-full', { fullPage: true })
    observe('time-to-first-findings-seconds', (Date.now() - t0) / 1000)

    // Supporting evidence: every control the findings offer for looking at the logs
    const buttons = await found.getByRole('button').allInnerTexts()
    observe('findings-buttons', buttons)

    // Follow-up question to the AI
    const question = page.getByLabel('Ask a question about this incident')
    await question.fill('What is the most likely cause and what should I check first?')
    const asked = Date.now()
    await page.getByRole('button', { name: 'Ask AI' }).click()
    await expect(page.locator('.answer-card').first()).toBeVisible({ timeout: 600_000 })
    observe('ai-seconds', (Date.now() - asked) / 1000)
    observe('ai-answer-text', await page.locator('main').innerText())
    await shot(page, 'd9-ai-answer', { fullPage: true })
  })
})
