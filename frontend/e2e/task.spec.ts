import { expect, test, type Page } from '@playwright/test'
import { AUTH_FILE, expectFinished, fireSchedule, runStatus, uniqueWord } from './support'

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

// 終わった実行の画面から、入力を直し、ファイルを引き継いで再実行する（design.md §11.9）
test('終わった実行を、入力を直して再実行できる', async ({ page }) => {
  const [first, second] = [uniqueWord(), uniqueWord()]
  await runTask(page, `${first} を確かめて`, {
    name: 'request.txt',
    mimeType: 'text/plain',
    buffer: Buffer.from('確認用の資料\n'),
  })
  await expect(runStatus(page)).toHaveText('完了')
  const source = new URL(page.url()).pathname

  await page.getByRole('button', { name: '再実行', exact: true }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByLabel('依頼')).toHaveValue(`${first} を確かめて`)
  await expect(dialog.getByText('request.txt')).toBeVisible()
  await dialog.getByLabel('依頼').fill(`${second} を確かめて`)
  await dialog.getByRole('button', { name: '再実行', exact: true }).click()

  // 新しい実行の画面に移る
  await expect(page).not.toHaveURL(new RegExp(`${source}$`))
  const overview = page.getByRole('complementary')
  await expect(overview.getByText(`${second} を確かめて`)).toBeVisible()
  await expect(overview.getByRole('link', { name: 'request.txt' })).toBeVisible()
  await expect(runStatus(page)).toHaveText('完了')
  await overview.getByRole('link', { name: '元の実行を開く' }).click()
  await expect(page).toHaveURL(new RegExp(`${source}$`))
  await expect(overview.getByText(`${first} を確かめて`)).toBeVisible()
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

  const fired = await fireSchedule(page, triggerId ?? '')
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

// 画面で個人のタスクを作り、入力の項目を足して実行し、スケジュールの入口を足して変え、最後に削除する。作ったものは
// 削除するので、流すたびに一覧が長くならない（途中で失敗したときは残るが、名前が毎回違うので次の実行には影響しない）
test('個人のタスクを作って実行し、スケジュールの入口を足して変え、削除できる', async ({ page }) => {
  const name = `${uniqueWord()} のタスク`
  await page.goto('/tasks')
  await page.getByRole('button', { name: 'タスクを作る' }).click()
  const create = page.getByRole('dialog', { name: 'タスクを作る' })
  await create.getByLabel('名前').fill(name)
  await create.getByLabel('依頼文').fill('確かめて答えてください。')
  await create.getByRole('button', { name: '作る', exact: true }).click()
  await expect(page).toHaveURL(/\/tasks\/[^/]+$/)
  await expect(page.getByRole('heading', { name, level: 1 })).toBeVisible()
  await expect(page.getByText('版 1', { exact: true }).filter({ visible: true })).toBeVisible()

  // 入力の項目を足して依頼文に埋め込み、失敗を画面の通知で知らせる（スケジュールの入口に要る）
  await page.getByRole('button', { name: '項目を足す' }).click()
  await page.getByLabel('名前', { exact: true }).last().fill('request')
  await page.getByLabel('画面に出す名前').fill('依頼')
  await page.getByRole('checkbox', { name: '必須' }).check()
  await page.getByLabel('依頼文').fill('{{ inputs.request }}')
  await page.getByRole('button', { name: '通知先' }).click()
  await page.getByRole('option', { name: '画面の通知（本人）' }).click()
  await page.getByRole('checkbox', { name: '失敗' }).check()
  await page.getByLabel('変更の理由').fill('入力の項目を足す')
  await page.getByRole('button', { name: '保存', exact: true }).click()
  await expect(page.getByText('版 2', { exact: true }).filter({ visible: true })).toBeVisible()

  // 足した項目に値を渡して実行する
  const word = uniqueWord()
  await page.getByRole('button', { name: '実行', exact: true }).click()
  const run = page.getByRole('dialog')
  await run.getByLabel('依頼').fill(`${word} を確かめて`)
  await run.getByRole('button', { name: '実行', exact: true }).click()
  await expect(page.getByText('実行を始めました', { exact: true })).toBeVisible()
  await page.getByRole('table').getByRole('link').first().click()
  // 入力の値は依頼文に埋め込まれる（データとして囲まれる）
  await expect(page.getByText(/を受け取りました。/)).toContainText(`${word} を確かめて`)
  await expect(page.getByText(`タスク「${name}」・版 2`)).toBeVisible()
  await expect(runStatus(page)).toHaveText('完了')

  // スケジュールの入口を足し、時刻を変える（版が増える）
  await page.goBack()
  await page.getByRole('tab', { name: '入口' }).click()
  await page.getByRole('button', { name: '入口を追加' }).click()
  const add = page.getByRole('dialog', { name: '入口を追加' })
  const schedule = `${uniqueWord()} の朝の確認`
  await add.getByLabel('名前').fill(schedule)
  await add.getByRole('button', { name: '毎日', exact: true }).click()
  await add.getByLabel('依頼').fill('スケジュールの依頼')
  await add.getByRole('button', { name: '保存', exact: true }).click()
  await expect(add).toBeHidden()
  await expect(page.getByRole('row', { name: new RegExp(schedule) })).toContainText('毎日 09:00')
  await page.getByRole('link', { name: schedule }).click()
  await expect(page).toHaveURL(/\/tasks\/[^/]+\/triggers\/[^/]+$/)
  await page.getByRole('button', { name: '平日', exact: true }).click()
  // 時刻は区切りごとの入力なので、キーで打つ
  await page.getByRole('spinbutton', { name: '時' }).click()
  await page.keyboard.type('10')
  await expect(page.getByRole('spinbutton', { name: '時' })).toHaveText('10')
  await page.getByLabel('変更理由').fill('平日の10時にする')
  await page.getByRole('button', { name: '更新', exact: true }).click()
  await expect(page.getByRole('definition').filter({ hasText: '平日 10:00' })).toBeVisible()
  await page.getByRole('tab', { name: '版の履歴' }).click()
  await expect(page.getByText('平日の10時にする')).toBeVisible()

  // 入口を削除し、タスクも削除すると一覧から消える
  await page.getByRole('button', { name: '削除', exact: true }).click()
  await page.getByRole('dialog').getByRole('button', { name: '削除', exact: true }).click()
  await expect(page).toHaveURL(/\/tasks\/[^/]+\?tab=triggers$/)
  await expect(page.getByRole('link', { name: schedule })).toBeHidden()
  await page.getByRole('button', { name: '削除', exact: true }).click()
  await page.getByRole('dialog').getByRole('button', { name: '削除', exact: true }).click()
  await expect(page).toHaveURL(/\/tasks$/)
  await expect(page.getByRole('link', { name, exact: true })).toBeHidden()
})

// 版の履歴で変わったところを見て、以前の版の中身を編集欄に読み込み、保存して戻す（design.md §11.9）
test('版の差分を見て、以前の版に戻せる', async ({ page }) => {
  const name = `${uniqueWord()} の版の確認`
  await page.goto('/tasks')
  await page.getByRole('button', { name: 'タスクを作る' }).click()
  const create = page.getByRole('dialog', { name: 'タスクを作る' })
  await create.getByLabel('名前').fill(name)
  await create.getByLabel('依頼文').fill('最初の依頼文です。')
  await create.getByRole('button', { name: '作る', exact: true }).click()
  await expect(page.getByRole('heading', { name, level: 1 })).toBeVisible()
  await page.getByLabel('依頼文').fill('直した依頼文です。')
  await page.getByRole('button', { name: '保存', exact: true }).click()
  await expect(page.getByText('版 2', { exact: true }).filter({ visible: true })).toBeVisible()

  // 1つ前の版からの変更
  await page.getByRole('tab', { name: '版の履歴' }).click()
  await page
    .getByRole('row', { name: /今の版/ })
    .getByRole('button', { name: '中身と差分' })
    .click()
  const detail = page.getByRole('dialog', { name: '版 2 の中身' })
  await expect(detail.getByText('版 1 からの変更')).toBeVisible()
  await expect(detail.getByText('-最初の依頼文です。', { exact: true })).toBeVisible()
  await expect(detail.getByText('+直した依頼文です。', { exact: true })).toBeVisible()
  await detail.getByRole('button', { name: '閉じる', exact: true }).last().click()

  // 今の版から変わるところを確かめて読み込む。保存するまで版は増えない
  await page.getByRole('button', { name: 'この版に戻す' }).click()
  const restore = page.getByRole('dialog', { name: '版 1 に戻す' })
  await expect(restore.getByText('+最初の依頼文です。', { exact: true })).toBeVisible()
  await restore.getByRole('button', { name: '編集欄に読み込む' }).click()
  await expect(page.getByLabel('依頼文')).toHaveValue('最初の依頼文です。')
  await expect(page.getByLabel('変更の理由')).toHaveValue('版 1 の中身に戻す')
  await expect(page.getByText('保存していない変更があります')).toBeVisible()
  await page.getByRole('button', { name: '保存', exact: true }).click()
  await expect(page.getByText('版 3', { exact: true }).filter({ visible: true })).toBeVisible()
  await page.getByRole('tab', { name: '版の履歴' }).click()
  await expect(page.getByRole('row', { name: /今の版/ })).toContainText('版 1 の中身に戻す')

  await page.getByRole('button', { name: '削除', exact: true }).click()
  await page.getByRole('dialog').getByRole('button', { name: '削除', exact: true }).click()
  await expect(page).toHaveURL(/\/tasks$/)
})
