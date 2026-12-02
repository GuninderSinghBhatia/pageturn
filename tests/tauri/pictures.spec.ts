import { test, expect } from '@playwright/test'
import { existsSync } from 'node:fs'
import { join } from 'node:path'
import { launch, type Running } from './helpers'

// Picture search in the real app: adding a book indexes its text, then its pictures, in the
// background (rag/index.rs, rag/pictures.rs). Uses the 991-page eval book (161 pictures), which
// is not in the repo: the test is skipped without it. PAGETURN_EVAL_PDF overrides the path.
const EVAL_PDF =
  process.env.PAGETURN_EVAL_PDF ??
  join(
    __dirname,
    '..',
    '..',
    'rag-service',
    'docs',
    '_OceanofPDF.com_AI_Engineering_Building_Applications_-_Chip_Huyen.pdf'
  )

let app: Running | null = null
test.afterEach(async () => {
  await app?.close()
  app = null
})

test('a book with pictures gets its picture index after its text', async () => {
  test.skip(!existsSync(EVAL_PDF), 'the eval book is not on this computer')
  test.setTimeout(30 * 60_000)
  app = await launch()
  const { page } = app
  const [book] = await page.evaluate((p) => window.api.library.import(p), [EVAL_PDF])
  await page.evaluate((id) => window.api.rag.indexBook(id, false), book.id)

  let sawTextDoneWhilePictures = false
  let last: unknown = null
  const end = Date.now() + 28 * 60_000
  while (Date.now() < end) {
    const s = await page.evaluate((id) => window.api.rag.indexStatus(id), book.id)
    last = s
    if (s.ok && s.state === 'failed') throw new Error(`indexing failed: ${s.error}`)
    // Ask works on the text while the pictures are indexed.
    if (s.ok && s.state === 'done' && s.pictures) sawTextDoneWhilePictures = true
    if (s.ok && s.state === 'done' && !s.pictures && typeof s.picturesIndexed === 'number') break
    await page.waitForTimeout(2000)
  }
  expect(last).toMatchObject({ ok: true, state: 'done', picturesIndexed: 161 })
  expect(sawTextDoneWhilePictures).toBe(true)
})
