import { expect, test, type Page } from '@playwright/test'
import { AUTH_FILE, fireSchedule, MEMBER, runStatus, SEED, sendWith, uniqueWord } from './support'

// 個人Connector（本人のファイル）。seed_dev の偽の連携先（Google。docs/development.md §6.3）で、同意の画面から
// 接続し、会話と個人のタスク（手動実行・スケジュール）でファイルを読んで、切断する。seed_dev が確認用の社員の接続を
// 切っておくので、未接続から始まる。前のテストの状態を引き継ぐので、順に動かす
test.use({ storageState: AUTH_FILE })
test.describe.configure({ mode: 'serial' })

const status = (page: Page, label: string) => page.getByText(label, { exact: true })

/** 偽の Drive の CSV を読んだ答え（台本の [files]）を待つ。Sandbox の起動を待つ */
const expectFileContent = async (page: Page) => {
  await expect(page.getByText('ファイルの中身です。')).toBeVisible({ timeout: 180_000 })
  for (const name of ['北の森商店', '南風物流']) await expect(page.getByText(name).first()).toBeVisible()
  await expect(runStatus(page)).toHaveText('完了')
}

/** /connectors の「接続」から偽の同意の画面を開く */
const openConsent = async (page: Page) => {
  await page.goto('/connectors')
  await expect(status(page, '未接続')).toBeVisible()
  await page.getByRole('button', { name: '接続', exact: true }).click()
  await expect(page.getByRole('heading', { name: '確認用の同意の画面（偽のGoogle）' })).toBeVisible()
}

test('同意しなければ、接続せずに理由を知らせる', async ({ page }) => {
  await openConsent(page)
  await page.getByRole('link', { name: '拒否' }).click()
  await expect(page).toHaveURL(/\/connectors$/)
  await expect(page.getByText('接続を許可しませんでした', { exact: true })).toBeVisible()
  await expect(status(page, '未接続')).toBeVisible()
})

test('接続した個人Connectorのファイルを会話で読める', async ({ page }) => {
  test.setTimeout(240_000)
  await openConsent(page)
  await expect(page.getByText(`アカウント：${MEMBER.email}`)).toBeVisible()
  await page.getByRole('link', { name: '許可' }).click()
  await expect(page).toHaveURL(/\/connectors$/)
  await expect(page.getByText('接続しました', { exact: true })).toBeVisible()
  await expect(status(page, '接続済み')).toBeVisible()
  await expect(page.getByText(`アカウント：${MEMBER.email}`)).toBeVisible()

  // 偽のDriveで探して、CSVを取得し、読む
  await sendWith(page, `${uniqueWord()} [files]`, { connector: SEED.personalConnector })
  await expectFileContent(page)
})

// 個人のタスクで、持ち主の個人Connectorを使う。スケジュールの入口では、本人が無人の実行を有効にしたときだけ使う
// （authorization.md §6）。作ったタスクは削除する
test('個人のタスクの手動実行とスケジュールで、個人Connectorのファイルを読める', async ({ page }) => {
  test.setTimeout(300_000)
  const name = `${uniqueWord()} のファイルのタスク`
  await page.goto('/tasks')
  await page.getByRole('button', { name: 'タスクを作る' }).click()
  const create = page.getByRole('dialog', { name: 'タスクを作る' })
  await create.getByLabel('名前').fill(name)
  await create.getByLabel('依頼文').fill(`${uniqueWord()} [files]`)
  await create.getByRole('button', { name: '作る', exact: true }).click()
  await expect(page.getByRole('heading', { name, level: 1 })).toBeVisible()
  const taskPath = new URL(page.url()).pathname
  await page.getByRole('button', { name: 'Connector', exact: true }).click()
  await page.getByRole('option', { name: new RegExp(`^${SEED.personalConnector}`) }).click()
  await page.keyboard.press('Escape')
  await page.getByRole('button', { name: '通知先' }).click()
  await page.getByRole('option', { name: '画面の通知（本人）' }).click()
  await page.getByRole('checkbox', { name: '失敗' }).check()
  await page.getByRole('button', { name: '保存', exact: true }).click()
  await expect(page.getByText('版 2', { exact: true }).filter({ visible: true })).toBeVisible()

  // 手動実行
  await page.getByRole('button', { name: '実行', exact: true }).click()
  await page.getByRole('dialog').getByRole('button', { name: '実行', exact: true }).click()
  await expect(page.getByText('実行を始めました', { exact: true })).toBeVisible()
  await page.getByRole('table').getByRole('link').first().click()
  await expectFileContent(page)

  // スケジュールの入口。無人の実行を有効にしていなければ、始めずに理由を残す
  await page.goto(`${taskPath}?tab=triggers`)
  await page.getByRole('button', { name: '入口を追加' }).click()
  const add = page.getByRole('dialog', { name: '入口を追加' })
  const schedule = `${uniqueWord()} の毎朝のファイル`
  await add.getByLabel('名前').fill(schedule)
  await add.getByRole('button', { name: '保存', exact: true }).click()
  await expect(add).toBeHidden()
  await page.getByRole('link', { name: schedule }).click()
  await expect(page.getByRole('heading', { name: schedule, level: 1 })).toBeVisible()
  const triggerId = new URL(page.url()).pathname.split('/').pop() ?? ''
  const refused = await fireSchedule(page, triggerId)
  expect(refused.status).toBe(200)
  expect(refused.body.run).toBeNull()
  expect(refused.body.failure).not.toBe('')

  // 無人の実行を有効にすると、スケジュールで動いた Run が読める
  await page.getByRole('switch', { name: '個人Connectorを無人で使う' }).click()
  await page.getByLabel('変更理由').fill('無人の実行を有効にする')
  await page.getByRole('button', { name: '更新', exact: true }).click()
  await page.getByRole('tab', { name: '版の履歴' }).click()
  await expect(page.getByText('無人の実行を有効にする')).toBeVisible()
  const fired = await fireSchedule(page, triggerId)
  expect(fired.status).toBe(200)
  expect(fired.body.failure).toBe('')
  await page.goto(`${taskPath}/runs/${fired.body.run}`)
  await expectFileContent(page)

  // タスクを削除する（入口も一緒に消える）
  await page.goto(taskPath)
  await page.getByRole('button', { name: '削除', exact: true }).click()
  await page.getByRole('dialog').getByRole('button', { name: '削除', exact: true }).click()
  await expect(page).toHaveURL(/\/tasks$/)
  await expect(page.getByRole('link', { name, exact: true })).toBeHidden()
})

test('個人Connectorを切断できる', async ({ page }) => {
  await page.goto('/connectors')
  await expect(status(page, '接続済み')).toBeVisible()
  await page.getByRole('button', { name: '切断', exact: true }).click()
  await page.getByRole('dialog').getByRole('button', { name: '切断', exact: true }).click()
  await expect(page.getByText('切断しました', { exact: true })).toBeVisible()
  await expect(status(page, '未接続')).toBeVisible()
})
