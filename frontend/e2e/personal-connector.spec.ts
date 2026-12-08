import { expect, test, type Page } from '@playwright/test'
import { AUTH_FILE, MEMBER, runStatus, SEED, sendWith, uniqueWord } from './support'

// 個人Connector（本人のファイル）。seed_dev の偽の連携先（Google。docs/development.md §6.3）で、同意の画面から
// 接続し、会話でファイルを読んで、切断する。seed_dev が確認用の社員の接続を切っておくので、未接続から始まる
test.use({ storageState: AUTH_FILE })
test.describe.configure({ mode: 'serial' })

const status = (page: Page, label: string) => page.getByText(label, { exact: true })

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

test('接続した個人Connectorのファイルを会話で読み、切断できる', async ({ page }) => {
  test.setTimeout(240_000)
  await openConsent(page)
  await expect(page.getByText(`アカウント：${MEMBER.email}`)).toBeVisible()
  await page.getByRole('link', { name: '許可' }).click()
  await expect(page).toHaveURL(/\/connectors$/)
  await expect(page.getByText('接続しました', { exact: true })).toBeVisible()
  await expect(status(page, '接続済み')).toBeVisible()
  await expect(page.getByText(`アカウント：${MEMBER.email}`)).toBeVisible()

  // 偽のDriveで探して、CSVを取得し、読む（Sandbox の起動を待つ）
  await sendWith(page, `${uniqueWord()} [files]`, { connector: SEED.personalConnector })
  await expect(page.getByText('ファイルの中身です。')).toBeVisible({ timeout: 180_000 })
  for (const name of ['北の森商店', '南風物流']) await expect(page.getByText(name).first()).toBeVisible()
  await expect(runStatus(page)).toHaveText('完了')

  await page.goto('/connectors')
  await page.getByRole('button', { name: '切断', exact: true }).click()
  await page.getByRole('dialog').getByRole('button', { name: '切断', exact: true }).click()
  await expect(page.getByText('切断しました', { exact: true })).toBeVisible()
  await expect(status(page, '未接続')).toBeVisible()
})
