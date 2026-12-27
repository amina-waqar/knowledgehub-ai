import path from 'node:path'

import { expect, test } from '@playwright/test'

import { DATA, observe, shot, signUp, unique } from './support'

// Two independently registered accounts, each in its own browser context. Open mode.
test('a second account sees nothing of the first, in the UI and through direct requests with its own token', async ({ browser }) => {
  const ctxA = await browser.newContext({ timezoneId: 'UTC' })
  const ctxB = await browser.newContext({ timezoneId: 'UTC' })
  const a = await ctxA.newPage()
  const b = await ctxB.newPage()
  const nameA = `isoa_${unique()}`
  const nameB = `isob_${unique()}`

  await signUp(a, nameA)
  await expect(a.getByRole('region', { name: 'Getting started' })).toBeVisible()
  await a.getByRole('button', { name: 'Documents' }).click()
  await a.getByLabel('Document title').fill('Account A private logs')
  await a.getByLabel('Choose file').setInputFiles(path.join(DATA, 'S1_checkout_db.log'))
  await a.getByRole('button', { name: 'Upload Document' }).click()
  await expect(a.getByText(/uploaded successfully/)).toBeVisible()
  await a.getByRole('button', { name: 'Incidents' }).click()
  await a.getByLabel('Title').fill('Account A secret incident')
  await a.getByLabel('Description').fill('Customers cannot pay.')
  await a.getByRole('button', { name: 'Create Incident' }).click()
  await expect(a.getByRole('region', { name: 'What we found in your logs' })).toBeVisible()

  // The ids A's page used
  const idsA = await a.evaluate(async () => {
    const token = localStorage.getItem('token')!
    const ws = localStorage.getItem('workspaceId')
    const h: Record<string, string> = { Authorization: `Bearer ${token}` }
    if (ws) h['X-Workspace-Id'] = ws
    const docs = await (await fetch('/documents', { headers: h })).json()
    const inc = await (await fetch('/incidents', { headers: h })).json()
    const list = Array.isArray(docs) ? docs : docs.documents
    const ilist = Array.isArray(inc) ? inc : inc.incidents
    return { doc: list[0].id as number, inc: ilist[0].id as number, ws }
  })

  await signUp(b, nameB)
  await expect(b.getByRole('region', { name: 'Getting started' })).toBeVisible()
  await b.getByRole('button', { name: 'Documents' }).click()
  await expect(b.getByText('No documents found.')).toBeVisible()
  await expect(b.getByText('Account A private logs')).toHaveCount(0)
  await shot(b, 'k1-account-b-documents-empty')
  await b.getByRole('button', { name: 'Incidents' }).click()
  await expect(b.getByText('Account A secret incident')).toHaveCount(0)
  await expect(b.getByText('No incidents found.')).toBeVisible()
  await shot(b, 'k2-account-b-incidents-empty')
  await b.getByRole('button', { name: 'Analytics' }).click()
  observe('isolation-b-analytics', await b.locator('main').innerText())

  // Direct requests with B's token against A's resources, including naming A's workspace
  const probes = await b.evaluate(async (ids) => {
    const token = localStorage.getItem('token')!
    const base: Record<string, string> = { Authorization: `Bearer ${token}` }
    const out: Record<string, number> = {}
    const get = async (k: string, url: string, h: Record<string, string>) => { out[k] = (await fetch(url, { headers: h })).status }
    await get('incident', `/incidents/${ids.inc}`, base)
    await get('evidence', `/incidents/${ids.inc}/evidence`, base)
    await get('entries', `/logs/${ids.doc}/entries`, base)
    await get('clusters', `/logs/${ids.doc}/clusters`, base)
    if (ids.ws) {
      await get('incident-named-A-workspace', `/incidents`, { ...base, 'X-Workspace-Id': ids.ws })
    }
    return out
  }, idsA)
  observe('isolation-direct-probes-status', probes)
  for (const [k, v] of Object.entries(probes)) expect([k, v]).toEqual([k, 404])
  await ctxA.close()
  await ctxB.close()
})
