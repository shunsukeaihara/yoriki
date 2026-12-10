import { expect, test, type Page } from '@playwright/test'
import { AUTH_FILE, expectFinished, runStatus, uniqueWord } from './support'

// 確認用の社員の個人のタスク（seed_dev。docs/development.md §6.1）。依頼に偽の LLM の台本の語を書いて動きを選ぶ
test.use({ storageState: AUTH_FILE })

const TASK = '確認用のタスク（seed_dev）'

type InputFile = { name: string; mimeType: string; buffer: Buffer }

/** タスクの画面から手動で実行し、実行の履歴から、その実行の画面を開く */
const runTask = async (page: Page, request: string, file?: InputFile) => {
  await page.goto('/tasks')
  await page.getByRole('link', { name: TASK }).click()
  await page.getByRole('button', { name: '実行', exact: true }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('依頼').fill(request)
  if (file) await dialog.getByLabel('資料').setInputFiles(file)
  await dialog.getByRole('button', { name: '実行', exact: true }).click()
  await expect(page.getByText('実行を始めました', { exact: true })).toBeVisible()
  // 実行の履歴（新しい順）の先頭が、今の実行
  await page.getByRole('table').getByRole('link').first().click()
  await expect(page).toHaveURL(/\/tasks\/[^/]+\/runs\/[^/]+$/)
  // 概要の欄の入力
  await expect(page.getByRole('complementary').getByText(request)).toBeVisible()
}

test('タスクを手動で実行し、結果を見られる', async ({ page }) => {
  const word = uniqueWord()
  await runTask(page, `${word} を確かめて`)
  await expect(page.getByText(/を受け取りました。/)).toBeVisible()
  await expect(runStatus(page)).toHaveText('完了')
})

test('動いているタスクの実行を停止できる', async ({ page }) => {
  await runTask(page, `${uniqueWord()} [long]`)
  await expect(page.getByText('2行目を')).toBeVisible()
  await page.getByRole('button', { name: '停止', exact: true }).click()
  await page.getByRole('dialog').getByRole('button', { name: '停止', exact: true }).click()
  await expect(runStatus(page)).toHaveText('停止済み')
  await expectFinished(page)
  await expect(page.getByText('長い答えの終わりです。')).toBeHidden()
})

test('ファイルを渡して実行すると、Sandbox で読める', async ({ page }) => {
  test.setTimeout(240_000)
  const word = uniqueWord()
  await runTask(page, `${uniqueWord()} [input]`, {
    name: 'request.txt',
    mimeType: 'text/plain',
    buffer: Buffer.from(`確認用の資料 ${word}\n`),
  })
  // Sandbox の起動を待つ
  await expect(page.getByText('入力のファイルを読みました。')).toBeVisible({ timeout: 180_000 })
  await expect(page.getByText(`確認用の資料 ${word}`).first()).toBeVisible()
  await expect(runStatus(page)).toHaveText('完了')
})

// 確認用のタスクのスケジュールの入口（seed_dev。年1回）。開発用の口で今動かす（docs/development.md §6.4）
const SCHEDULE = '確認用のスケジュール（seed_dev）'

test('スケジュールの入口を今動かすと、受付の履歴から実行の結果を見られる', async ({ page }) => {
  await page.goto('/tasks')
  await page.getByRole('link', { name: TASK }).click()
  await page.getByRole('tab', { name: '入口' }).click()
  await page.getByRole('link', { name: SCHEDULE }).click()
  await expect(page).toHaveURL(/\/tasks\/[^/]+\/triggers\/[^/]+$/)
  const [, taskId, triggerId] = new URL(page.url()).pathname.match(/^\/tasks\/([^/]+)\/triggers\/([^/]+)$/) ?? []

  // 画面のJavaScriptと同じく、CSRFのCookieをヘッダーに付けて送る
  const fired = await page.evaluate(async (path) => {
    const token = document.cookie.match(/(?:^|; )csrftoken=([^;]+)/)?.[1] ?? ''
    const response = await fetch(path, { method: 'POST', headers: { 'X-CSRFToken': token } })
    return { status: response.status, body: await response.json() }
  }, `/api/dev/schedules/${triggerId}/fire/`)
  expect(fired.status).toBe(200)
  expect(fired.body.failure).toBe('')
  const runId: string = fired.body.run

  await page.getByRole('tab', { name: '受付の履歴' }).click()
  await page.getByRole('button', { name: '読み直す' }).click()
  await page.locator(`a[href="/tasks/${taskId}/runs/${runId}"]`).click()
  await expect(page).toHaveURL(new RegExp(`/tasks/${taskId}/runs/${runId}$`))
  await expect(page.getByText(/を受け取りました。/)).toBeVisible()
  await expect(runStatus(page)).toHaveText('完了')
})
