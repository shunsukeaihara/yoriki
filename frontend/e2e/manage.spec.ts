import { readFile } from 'node:fs/promises'
import { expect, test, type Page } from '@playwright/test'
import { AUTH_FILE, MEMBER, PLATFORM, PLATFORM_AUTH_FILE, SEED } from './support'

// 管理画面（/manage）。項目は持つ permission で出し分ける（authorization.md §10）

test.describe('確認用の社員', () => {
  test.use({ storageState: AUTH_FILE })

  test('管理画面への入口が出ず、開くと権限がないと出る', async ({ page }) => {
    await page.goto('/conversations')
    await expect(page.getByText(MEMBER.name, { exact: true })).toBeVisible()
    await expect(page.getByRole('link', { name: '管理', exact: true })).toBeHidden()
    await page.goto('/manage')
    await expect(page.getByText('このページを表示する権限がありません。')).toBeVisible()
  })
})

test.describe('確認用の基盤の担当', () => {
  test.use({ storageState: PLATFORM_AUTH_FILE })

  /** サイドメニューの項目 */
  const menuLink = (page: Page, name: string) => page.getByRole('navigation').getByRole('link', { name, exact: true })

  test('管理画面のメニューに、持つ permission の項目だけが出る', async ({ page }) => {
    await page.goto('/conversations')
    await page.getByRole('link', { name: '管理', exact: true }).click()
    // 最初の項目へ移る
    await expect(page).toHaveURL(/\/manage\/llm_connections$/)
    for (const name of ['LLMの接続', 'モデル設定', 'Runtime Profile', 'DBの接続先', 'ユーザー', '部門', '監査ログ'])
      await expect(menuLink(page, name)).toBeVisible()
    for (const name of [
      'Pythonのpackage',
      '出口（通知先）',
      'システムのタスク',
      '予算',
      'SSOの設定',
      'Plugin',
      '基盤の設定',
    ])
      await expect(menuLink(page, name)).toBeHidden()
  })

  test('seed_dev のものの一覧から詳細を開ける', async ({ page }) => {
    const pages: [string, string][] = [
      ['/manage/llm_connections', SEED.llmConnection],
      ['/manage/model_profiles', SEED.modelProfile],
      ['/manage/runtime_profiles', SEED.runtimeProfile],
      ['/manage/database_connections', SEED.dbConnection],
      ['/manage/connectors', SEED.connector],
    ]
    for (const [path, name] of pages) {
      await page.goto(path)
      await page.getByRole('link', { name, exact: true }).click()
      await expect(page.getByRole('dialog').getByLabel('名前')).toHaveValue(name)
    }
    await page.goto('/manage/users')
    await page.getByRole('link', { name: MEMBER.email, exact: true }).click()
    await expect(page.getByRole('dialog').getByLabel('表示名')).toHaveValue(MEMBER.name)
  })

  test('部門に所属を足して外すと、監査ログに残り、CSV に書き出せる', async ({ page }) => {
    await page.goto('/manage/departments')
    await page.getByRole('link', { name: SEED.otherDepartment, exact: true }).click()
    const drawer = page.getByRole('dialog', { name: '部門' })
    const memberRow = drawer.getByRole('row').filter({ hasText: MEMBER.email })
    await expect(drawer.getByRole('heading', { name: '所属' })).toBeVisible()
    await expect(memberRow).toBeHidden()

    await drawer.getByRole('button', { name: '所属を追加' }).click()
    const add = page.getByRole('dialog', { name: '所属を追加' })
    await add.getByRole('button', { name: '社員' }).click()
    await page.getByPlaceholder('検索').fill('check-member')
    await page.getByRole('option', { name: new RegExp(MEMBER.email) }).click()
    await add.getByRole('button', { name: '保存' }).click()
    await expect(memberRow).toBeVisible()

    await memberRow.getByRole('button', { name: '外す' }).click()
    await page
      .getByRole('dialog', { name: /部門から外しますか/ })
      .getByRole('button', { name: '外す' })
      .click()
    await expect(page.getByText('外しました', { exact: true })).toBeVisible()
    await expect(memberRow).toBeHidden()

    // 監査ログ（新しい順）。部門の所属を、自分が操作したものに絞る
    await page.goto('/manage/audit_logs')
    await page.getByRole('button', { name: '対象の種類' }).click()
    await page.getByRole('option', { name: '部門の所属', exact: true }).click()
    await page.getByRole('button', { name: '操作した人' }).click()
    await page.getByPlaceholder('検索').fill('check-platform')
    await page.getByRole('option', { name: new RegExp(PLATFORM.email) }).click()
    await page.getByRole('button', { name: '絞り込む' }).click()
    const repr = `${SEED.otherDepartment} ${MEMBER.name}`
    const rows = page.getByRole('row').filter({ hasText: repr })
    await expect(rows.nth(0)).toContainText('削除')
    await expect(rows.nth(1)).toContainText('作成')
    await expect(rows.nth(0)).toContainText(PLATFORM.email)

    const download = page.waitForEvent('download')
    await page.getByRole('button', { name: 'CSVで書き出す' }).click()
    const csv = await readFile(await (await download).path(), 'utf8')
    const lines = csv.split(/\r?\n/).filter((line) => line.includes(repr))
    expect(lines[0]).toContain('削除')
    expect(lines[1]).toContain('作成')
  })
})
