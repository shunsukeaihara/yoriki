import { expect, test } from '@playwright/test'
import { AUTH_FILE, runStatus, SEED, sendWith, uniqueWord } from './support'

// 会話で seed_dev の Connector（確認用のスキーマ devtools_check の取引先・請求）を指定して照会する
test.use({ storageState: AUTH_FILE })

test('指定した Connector を Tool で照会できる', async ({ page }) => {
  await sendWith(page, `${uniqueWord()} [query]`, { connector: SEED.connector })
  await expect(page.getByText('照会の結果です。')).toBeVisible()
  // 確認用の取引先の台帳の3件
  for (const name of ['A商事', 'B物産', 'C工業']) await expect(page.getByText(name).first()).toBeVisible()
  await expect(runStatus(page)).toHaveText('完了')
})

test('Sandbox のスクリプトから Connector を照会できる', async ({ page }) => {
  test.setTimeout(240_000)
  await sendWith(page, `${uniqueWord()} [script]`, { connector: SEED.connector })
  // Sandbox の起動を待つ。スクリプトは取引先2件と、表の説明（2つ）を出す
  await expect(page.getByText('スクリプトの結果です。')).toBeVisible({ timeout: 180_000 })
  await expect(page.getByText("2 ['A商事', 'B物産']").first()).toBeVisible()
  await expect(page.getByText('2 tables').first()).toBeVisible()
  await expect(runStatus(page)).toHaveText('完了')
})
