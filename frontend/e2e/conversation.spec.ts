import { readFile } from 'node:fs/promises'
import { expect, test } from '@playwright/test'
import { AUTH_FILE, expectFinished, runStatus, startConversation, stopButton, uniqueWord } from './support'

// 応答は偽の LLM の既定の台本（docs/development.md §6.2）が決める
test.use({ storageState: AUTH_FILE })

test('会話を始めて応答を受け、続けて依頼できる', async ({ page }) => {
  const [first, second] = [uniqueWord(), uniqueWord()]
  await startConversation(page, `${first} を調べて`)
  await expect(page.getByText(`（偽のLLM）「${first} を調べて」を受け取りました。`)).toBeVisible()
  await expectFinished(page)

  const prompt = page.getByRole('textbox')
  await prompt.fill(`${second} も調べて`)
  await prompt.press('Enter')
  await expect(page.getByText(`（偽のLLM）「${second} も調べて」を受け取りました。`)).toBeVisible()
  await expectFinished(page)

  // 開き直しても同じ表示に戻る
  await page.reload()
  await expect(page.getByText(`（偽のLLM）「${first} を調べて」を受け取りました。`)).toBeVisible()
  await expect(page.getByText(`（偽のLLM）「${second} も調べて」を受け取りました。`)).toBeVisible()
})

test('会話のタイトルを変更できる', async ({ page }) => {
  const [word, title] = [uniqueWord(), uniqueWord()]
  await startConversation(page, `${word} を調べて`)
  await expectFinished(page)
  // 最初の発言の1行目がタイトルになる
  const sidebarItem = page.getByRole('link', { name: `${word} を調べて` })
  await expect(sidebarItem).toBeVisible()

  await page.getByRole('button', { name: 'メニュー' }).click()
  await page.getByRole('menuitem', { name: 'タイトルを変更' }).click()
  const dialog = page.getByRole('dialog')
  const input = dialog.getByRole('textbox', { name: 'タイトル' })
  await expect(input).toHaveValue(`${word} を調べて`)
  // 空には戻せない
  await input.fill(' ')
  await expect(dialog.getByRole('button', { name: '更新' })).toBeDisabled()
  await input.fill(`${title} の確認`)
  await dialog.getByRole('button', { name: '更新' }).click()
  await expect(dialog).toBeHidden()
  // 見出しとサイドバーの一覧が変わり、開き直しても残る
  await expect(page.getByRole('link', { name: `${title} の確認` })).toBeVisible()
  await page.reload()
  await expect(page.getByRole('link', { name: `${title} の確認` })).toBeVisible()
  await expect(page.getByText(`${title} の確認`).first()).toBeVisible()
})

test('動いている Run を停止できる', async ({ page }) => {
  await startConversation(page, `${uniqueWord()} [long]`)
  // 書きかけの応答が少しずつ届く（SSE）
  await expect(page.getByText('2行目を')).toBeVisible()
  await expect(page.getByText('長い答えの終わりです。')).toBeHidden()
  await stopButton(page).click()
  // 応答の途中で打ち切る（harness.md §10.8）。途中までの文は会話に残る
  await expect(runStatus(page)).toHaveText('停止済み')
  await expectFinished(page)
  await expect(page.getByText('停止により途中まで')).toBeVisible()
  await expect(page.getByText('2行目を')).toBeVisible()
  await expect(page.getByText('長い答えの終わりです。')).toBeHidden()
})

test('Sandbox のコマンドの途中で Run を停止できる', async ({ page }) => {
  test.setTimeout(240_000)
  await startConversation(page, `${uniqueWord()} [sleep]`)
  // 短いコマンドで Sandbox が起動したのを確かめてから、2分かかるコマンドを動かす（偽の LLM の台本）
  await expect(page.getByText('長いコマンドを動かします。')).toBeVisible({ timeout: 180_000 })
  await stopButton(page).click()
  // コマンドの終わりを待たずに止まる
  await expect(runStatus(page)).toHaveText('停止済み')
  await expectFinished(page)
  await expect(page.getByText('長いコマンドの結果です。')).toBeHidden()
})

test('確認に回答すると Run が再開する', async ({ page }) => {
  await startConversation(page, `${uniqueWord()} [ask]`)
  await expect(page.getByRole('paragraph').filter({ hasText: 'どの月の請求書を確かめますか。' })).toBeVisible()
  await page.getByRole('radio', { name: '11月' }).click()
  await page.getByRole('button', { name: '回答する' }).click()
  await expect(page.getByText('回答を受け取りました。')).toBeVisible()
  await expect(runStatus(page)).toHaveText('完了')
})

test('Sandbox で書いた成果物をダウンロードできる', async ({ page }) => {
  test.setTimeout(240_000)
  const word = uniqueWord()
  await startConversation(page, `${word} [file]`)
  // Sandbox の起動を待つ
  await expect(page.getByText('/workspace/output/result.md に書きました。')).toBeVisible({ timeout: 180_000 })
  await expect(runStatus(page)).toHaveText('完了')

  // 広い画面では、添付と成果物の欄が開いている
  const download = page.waitForEvent('download')
  await page.getByRole('link', { name: /result\.md/ }).click()
  const path = await (await download).path()
  expect(await readFile(path, 'utf8')).toContain(`${word} [file]`)
})

test('サブエージェントに任せ、その報告を受けて答える', async ({ page }) => {
  test.setTimeout(240_000)
  await startConversation(page, `${uniqueWord()} [subagent]`)
  await expect(page.getByText('作業領域の確認をサブエージェントに任せます。')).toBeVisible()
  // 子は Sandbox でコマンドを動かしてから報告する。報告が届くと、親が続きを答える
  await expect(page.getByText('サブエージェントの報告を受け取りました。')).toBeVisible({ timeout: 180_000 })
  await expectFinished(page)
})
