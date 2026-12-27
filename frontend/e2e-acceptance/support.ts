import path from 'node:path'

import { expect, type Locator, type Page } from '@playwright/test'

export const SHOTS = path.resolve(process.cwd(), '..', 'docs', 'acceptance', 'm2-final', 'screenshots')
export const PASSWORD = 'Acceptance-Pass-Phrase-7'
export const ADMIN = { username: 'm2_acc_admin', password: 'Acc-Admin-Synthetic-91' }
export const DEMO = { username: 'm2_acc_demo', password: 'Acc-Demo-Synthetic-92' }
export const unique = () => `${Date.now().toString().slice(-7)}${Math.floor(Math.random() * 90 + 10)}`

export async function shot(page: Page, name: string, opts: { mask?: Locator[]; fullPage?: boolean } = {}) {
  await page.screenshot({ path: path.join(SHOTS, `${name}.png`), fullPage: opts.fullPage ?? false, mask: opts.mask, maskColor: '#444' })
}

export async function signIn(page: Page, who: { username: string; password: string }) {
  await page.goto('/')
  await page.getByLabel('Username').fill(who.username)
  await page.getByLabel('Password', { exact: true }).fill(who.password)
  await page.getByRole('button', { name: 'Enter workspace' }).click()
  await expect(page.getByRole('button', { name: 'Log out' })).toBeVisible()
}

export async function signUp(page: Page, username: string, extra?: { invite?: string }) {
  await page.goto('/')
  await page.getByRole('button', { name: 'Create an account' }).click()
  await page.getByLabel('Choose a username').fill(username)
  await page.getByLabel('Email address').fill(`${username}@example.com`)
  await page.getByLabel('Choose a password').fill(PASSWORD)
  await page.getByLabel('Repeat the password').fill(PASSWORD)
  if (extra?.invite) await page.getByLabel(/invitation code/i).fill(extra.invite)
  await page.getByRole('button', { name: 'Create account' }).click()
}

export const stamp = (minute: number, second = 0) =>
  `2026-12-10T09:${String(minute).padStart(2, '0')}:${String(second).padStart(2, '0')}Z`

import fs from 'node:fs'

const OBS = path.resolve(process.cwd(), '..', 'docs', 'acceptance', 'm2-final', 'data', 'ui-observations.jsonl')
// Append one observation (page text, timings, answers) for the written report. Never put secrets in here.
export function observe(name: string, data: unknown) {
  fs.appendFileSync(OBS, JSON.stringify({ name, at: new Date().toISOString(), data }) + '\n')
}

export const DATA = path.resolve(process.cwd(), '..', 'acceptance', 'm2', 'data')
