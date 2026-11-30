import { expect, test } from '@playwright/test'
import { AUTH_FILE, runStatus, SEED, sendWith, uniqueWord } from './support'

// 会話で seed_dev の Skill（確認用の部門の公開済みの Skill。資料を1つ持つ）を指定して使う
test.use({ storageState: AUTH_FILE })

test('指定した Skill を読み込み、資料を読める', async ({ page }) => {
  test.setTimeout(240_000)
  await sendWith(page, `${uniqueWord()} [skill]`, { skill: SEED.skill })
  // 資料は Sandbox の /workspace/master に置かれるので、Sandbox の起動を待つ
  await expect(page.getByText('Skillの手順と資料を確かめました（偽のLLM）。')).toBeVisible({ timeout: 180_000 })
  await expect(page.getByText('取引先コードで台帳を引く。').first()).toBeVisible()
  await expect(runStatus(page)).toHaveText('完了')
})
