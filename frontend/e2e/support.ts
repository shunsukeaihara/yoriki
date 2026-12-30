import { expect, type Page } from '@playwright/test'

// seed_dev の確認用の社員（docs/development.md §6.1）
export const MEMBER = {
  email: 'check-member@example.co.jp',
  password: process.env.YORIKI_E2E_PASSWORD ?? 'yoriki-check',
  name: '確認用の社員',
}

// seed_dev の確認用の基盤の担当（管理画面の確認。部門と所属・監査ログを扱い、LLM 等は見るだけ）
export const PLATFORM = {
  email: 'check-platform@example.co.jp',
  password: MEMBER.password,
  name: '確認用の基盤の担当',
}

// seed_dev の確認用の全社の担当（Connector・接続先・出口の管理、全社のタスク）
export const ADMIN = {
  email: 'check-admin@example.co.jp',
  password: MEMBER.password,
  name: '確認用の全社の担当',
}

/** ログインした状態（Cookie）を置くファイル。auth.setup.ts が作る */
export const AUTH_FILE = 'test-results/.auth/member.json'
export const PLATFORM_AUTH_FILE = 'test-results/.auth/platform.json'
export const ADMIN_AUTH_FILE = 'test-results/.auth/admin.json'

// seed_dev が作るもの（docs/development.md §6.1）
export const SEED = {
  department: '確認用の部門（seed_dev）',
  otherDepartment: '確認用の別の部門（seed_dev）',
  skill: '確認用のSkill（seed_dev）',
  connector: '確認用DB（seed_dev）',
  // 偽の連携先（Google・Microsoft）で接続すると作られる、確認用の社員の個人Connector
  personalConnector: 'Google Drive',
  microsoftConnector: 'OneDrive・SharePoint',
  dbConnection: '確認用DBの接続（seed_dev）',
  llmConnection: '偽LLM（seed_dev）',
  modelProfile: '偽モデル（seed_dev）',
  runtimeProfile: '文書処理（seed_dev）',
}

/** 確かめる応答（偽の LLM の答え）と、自分の依頼とを取り違えないよう、依頼ごとに違う語を付ける */
export const uniqueWord = () => `E2E-${crypto.randomUUID().slice(0, 8)}`

export const fillLogin = async (page: Page, email: string, password: string) => {
  await page.getByLabel('メールアドレス').fill(email)
  await page.getByLabel('パスワード').fill(password)
  await page.getByRole('button', { name: 'ログイン', exact: true }).click()
}

/** 機密を扱わない会話を、既定のモデル（偽モデル）で始める。会話の画面に移るまで待つ */
export const startConversation = async (page: Page, body: string) => {
  await page.goto('/conversations')
  await page.getByRole('radio', { name: '扱わない' }).click()
  await page.getByPlaceholder('依頼を入力してください').fill(body)
  await page.getByPlaceholder('依頼を入力してください').press('Enter')
  await expect(page).toHaveURL(/\/conversations\/[^/]+$/)
}

/**
 * 会話を始め、最初の応答の後に、入力欄のボタンから開く一覧で Skill・Connector を指定して依頼する
 * （指定できるのは会話の画面の入力欄だけ）
 */
export const sendWith = async (
  page: Page,
  body: string,
  { skill, connector }: { skill?: string; connector?: string },
) => {
  const first = `${uniqueWord()} を準備して`
  await startConversation(page, first)
  await expect(page.getByText(`（偽のLLM）「${first}」を受け取りました。`)).toBeVisible()
  await expectFinished(page)
  if (skill) {
    await page.getByRole('button', { name: 'Skillを指定' }).click()
    await page.getByRole('option', { name: skill }).click()
    await expect(page.getByRole('button', { name: 'Skillの指定を外す' })).toBeVisible()
  }
  if (connector) {
    await page.getByRole('button', { name: 'Connectorを指定' }).click()
    await page.getByRole('option', { name: connector }).click()
    await expect(page.getByRole('button', { name: 'Connectorの指定を外す' })).toBeVisible()
  }
  // 一覧の検索欄も textbox なので、入力欄はプレースホルダで探す
  const prompt = page.getByPlaceholder('依頼を入力してください')
  await prompt.fill(body)
  await prompt.press('Enter')
}

/** Run の状態の表示（Tool を使わずに完了した Run には出ない） */
export const runStatus = (page: Page) => page.getByTestId('run-status')

export const stopButton = (page: Page) => page.getByRole('button', { name: '停止', exact: true })

/** Run が終わるまで待つ（動いている間だけ「停止」が出る） */
export const expectFinished = (page: Page) => expect(stopButton(page)).toBeHidden()

/**
 * スケジュールの入口を、開発用の口で今動かす（docs/development.md §6.4）。画面の JavaScript と同じく、CSRF の Cookie を
 * ヘッダーに付けて送る。応答は、始めた Run（`run`）か、始められなかった理由（`failure`）
 */
export const fireSchedule = (page: Page, triggerId: string) =>
  page.evaluate(async (path) => {
    const token = document.cookie.match(/(?:^|; )csrftoken=([^;]+)/)?.[1] ?? ''
    const response = await fetch(path, { method: 'POST', headers: { 'X-CSRFToken': token } })
    return { status: response.status, body: await response.json() }
  }, `/api/dev/schedules/${triggerId}/fire/`)

/** 画面の上部の「…」のメニューから操作を選ぶ */
export async function chooseMenu(page: Page, name: string) {
  await page.getByRole('button', { name: 'メニュー', exact: true }).click()
  await page.getByRole('menuitem', { name, exact: true }).click()
}
