import { expect, test, type Page } from '@playwright/test'
import {
  ADMIN_AUTH_FILE,
  AUTH_FILE,
  expectFinished,
  runStatus,
  SEED,
  sendWith,
  startConversation,
  uniqueWord,
} from './support'

test.use({ storageState: AUTH_FILE })

// 会話で seed_dev の Skill（確認用の部門の公開済みの Skill。資料を1つ持つ）を指定して使う
test('指定した Skill を読み込み、資料を読める', async ({ page }) => {
  test.setTimeout(240_000)
  await sendWith(page, `${uniqueWord()} [skill]`, { skill: SEED.skill })
  // 資料は Sandbox の /workspace/master に置かれるので、Sandbox の起動を待つ
  await expect(page.getByText('Skillの手順と資料を確かめました（偽のLLM）。')).toBeVisible({ timeout: 180_000 })
  await expect(page.getByText('取引先コードで台帳を引く。').first()).toBeVisible()
  await expect(runStatus(page)).toHaveText('完了')
})

/** Draft を保存する（変更がなくなると「保存」を押せなくなる） */
const saveDraft = async (page: Page) => {
  const save = page.getByRole('button', { name: '保存', exact: true })
  await save.click()
  await expect(save).toBeDisabled()
}

/** 保存した Draft を公開する */
const publishDraft = async (page: Page, reason: string) => {
  await page.getByRole('button', { name: '公開', exact: true }).click()
  const dialog = page.getByRole('dialog', { name: '公開' })
  await dialog.getByLabel('変更理由').fill(reason)
  await dialog.getByRole('button', { name: '公開する' }).click()
  await expect(dialog).toBeHidden()
}

// 画面で個人の Skill を作り、評価して公開し、会話の修正チャットで直して、最後に削除する。作ったものは削除するので、
// 流すたびに一覧が長くならない（途中で失敗したときは残るが、名前が毎回違うので次の実行には影響しない）
test('個人の Skill を作り、評価して公開し、会話で直して削除できる', async ({ page }) => {
  test.setTimeout(240_000)
  const name = `${uniqueWord()} のSkill`

  await page.goto('/skills')
  await page.getByRole('button', { name: 'Skillを作る' }).click()
  const create = page.getByRole('dialog', { name: 'Skillを作る' })
  await create.getByLabel('名前').fill(name)
  await create.getByLabel('説明').fill('E2Eで作ったSkill')
  await create.getByRole('button', { name: '作る', exact: true }).click()
  await expect(page).toHaveURL(/\/skills\/[^/]+$/)
  await expect(page.getByRole('heading', { name, level: 1 })).toBeVisible()
  await expect(page.getByText('未公開', { exact: true })).toBeVisible()

  // 最初の版を公開する
  await page.getByLabel('手順').fill('依頼を確かめて答える。')
  await page.getByRole('checkbox', { name: 'read' }).check()
  await saveDraft(page)
  await publishDraft(page, '最初の公開')
  await expect(page.getByText('版 1 を公開中')).toBeVisible()

  // 評価ケースを作り、手順を変えた Draft を評価する（公開中の版と Draft の両方で動かし、偽の LLM が判定する）
  await page.getByRole('tab', { name: '評価' }).click()
  await page.getByRole('button', { name: '評価ケースを追加' }).click()
  const caseDialog = page.getByRole('dialog', { name: '評価ケースを追加' })
  await caseDialog.getByLabel('名前').fill('取引先の確認')
  await caseDialog.getByLabel('依頼の文').fill(`${uniqueWord()} の取引先を確かめて`)
  await caseDialog.getByLabel('確認する観点').fill('依頼に答えている')
  await caseDialog.getByRole('button', { name: '追加', exact: true }).click()
  await expect(caseDialog).toBeHidden()

  await page.getByRole('tab', { name: '編集中のDraft' }).click()
  await page.getByRole('button', { name: '編集を始める' }).click()
  await page.getByLabel('手順').fill('依頼を確かめて、短く答える。')
  await saveDraft(page)

  await page.getByRole('tab', { name: '評価' }).click()
  await page.getByRole('button', { name: 'Draftを評価' }).click()
  const evaluate = page.getByRole('dialog', { name: 'Draftを評価' })
  await evaluate.getByRole('button', { name: '評価する' }).click()
  await expect(page.getByText('評価を始めました。数分かかります', { exact: true })).toBeVisible()
  // 評価の画面へ移る
  await expect(page).toHaveURL(/\/skills\/[^/]+\/evaluations\/[^/]+$/)
  await expect(page.getByText('通過', { exact: true })).toBeVisible()
  await expect(page.getByText('判定：同じ')).toBeVisible()
  await expect(page.getByText('偽のLLMの判定です。どちらも同じ答えでした。')).toBeVisible()

  // 評価した Draft を公開する
  await page.getByRole('link', { name: 'Skillへ' }).click()
  await page.getByRole('tab', { name: '編集中のDraft' }).click()
  await publishDraft(page, '評価して公開')
  await expect(page.getByText('版 2 を公開中')).toBeVisible()

  // 会話の入力欄の一覧で Skill の「編集」を選んで頼むと、Skill の編集の Run が直して公開する
  const first = `${uniqueWord()} を準備して`
  await startConversation(page, first)
  await expect(page.getByText(`（偽のLLM）「${first}」を受け取りました。`)).toBeVisible()
  await expectFinished(page)
  await page.getByRole('button', { name: 'Skillを指定' }).click()
  await page.getByRole('option', { name }).filter({ hasText: '第2版を元に編集' }).click()
  await expect(page.getByText(`Skillの編集：${name}`)).toBeVisible()
  const prompt = page.getByPlaceholder(/^Skillをどう変えるかを入力してください/)
  await prompt.fill(`${uniqueWord()} [skill-edit]`)
  await prompt.press('Enter')
  await expect(page.getByText('Skillを直しました。')).toBeVisible()
  await page.goto('/skills')
  await page.getByRole('link', { name, exact: true }).click()
  await expect(page.getByText('版 3 を公開中')).toBeVisible()
  await expect(page.getByText('偽のLLMが直した説明').first()).toBeVisible()

  // 削除すると一覧から消える
  await page.getByRole('button', { name: '削除', exact: true }).click()
  await page.getByRole('dialog').getByRole('button', { name: '削除', exact: true }).click()
  await expect(page).toHaveURL(/\/skills$/)
  await expect(page.getByRole('link', { name, exact: true })).toBeHidden()
})

// 公開の前に必須の評価ケース（design.md §3.7.1）。必須の印は部門・全社の Skill で公開の権限を持つ人だけが付けられるので、
// 確認用の全社の担当が部門の Skill を作って確かめる。作ったものは削除する
test.describe('公開の前に必須の評価ケース', () => {
  test.use({ storageState: ADMIN_AUTH_FILE })

  /** 「評価」のタブから Draft を評価し、1つのケースの結果を確かめて、Skill の「編集中のDraft」に戻る */
  const evaluateDraft = async (page: Page, expected: '通過' | '通過せず') => {
    await page.getByRole('tab', { name: '評価' }).click()
    await page.getByRole('button', { name: 'Draftを評価' }).click()
    await page.getByRole('dialog', { name: 'Draftを評価' }).getByRole('button', { name: '評価する' }).click()
    await expect(page).toHaveURL(/\/skills\/[^/]+\/evaluations\/[^/]+$/)
    await expect(page.getByText(expected, { exact: true })).toBeVisible()
    await page.getByRole('link', { name: 'Skillへ' }).click()
    await page.getByRole('tab', { name: '編集中のDraft' }).click()
  }

  test('必須のケースが今の Draft で通過するまで、部門の Skill を公開できない', async ({ page }) => {
    test.setTimeout(240_000)
    const name = `${uniqueWord()} の部門のSkill`
    const caseName = '取引先の確認'
    const publish = page.getByRole('button', { name: '公開', exact: true })
    const blocked = page.getByText('公開の前に必須の評価ケースが、今のDraftで通過していません', { exact: true })

    await page.goto('/skills')
    await page.getByRole('button', { name: 'Skillを作る' }).click()
    const create = page.getByRole('dialog', { name: 'Skillを作る' })
    await create.getByRole('radio', { name: /^部門/ }).check()
    await create.getByRole('button', { name: '部門' }).click()
    await page.getByRole('option', { name: SEED.department, exact: true }).click()
    await create.getByLabel('名前').fill(name)
    await create.getByLabel('説明').fill('E2Eで作った部門のSkill')
    await create.getByRole('button', { name: '作る', exact: true }).click()
    await expect(page.getByRole('heading', { name, level: 1 })).toBeVisible()
    await page.getByLabel('手順').fill('依頼を確かめて答える。')
    await saveDraft(page)
    await expect(publish).toBeEnabled()

    // 必須のケースを足すと、評価するまで公開できない
    await page.getByRole('tab', { name: '評価' }).click()
    await page.getByRole('button', { name: '評価ケースを追加' }).click()
    const add = page.getByRole('dialog', { name: '評価ケースを追加' })
    await add.getByLabel('名前').fill(caseName)
    await add.getByLabel('依頼の文').fill(`${uniqueWord()} の取引先を確かめて`)
    await add.getByRole('checkbox', { name: '公開の前に必須' }).check()
    await add.getByRole('button', { name: '追加', exact: true }).click()
    await expect(add).toBeHidden()
    await page.getByRole('tab', { name: '編集中のDraft' }).click()
    await expect(blocked).toBeVisible()
    await expect(publish).toBeDisabled()

    // 通過すると公開できるようになるが、その後に Draft を変えると、評価し直して通過するまで公開できない
    await evaluateDraft(page, '通過')
    await expect(publish).toBeEnabled()
    await expect(blocked).toBeHidden()
    // 業務結果の Schema があると、結果を出さない偽の LLM の答えでは通過しない
    const resultSchema = page.getByLabel('業務結果のSchema')
    await resultSchema.fill('{"type": "object", "properties": {"vendor": {"type": "string"}}, "required": ["vendor"]}')
    await saveDraft(page)
    await expect(blocked).toBeVisible()
    await expect(publish).toBeDisabled()
    await evaluateDraft(page, '通過せず')
    await expect(blocked).toBeVisible()
    await expect(publish).toBeDisabled()

    await resultSchema.fill('')
    await saveDraft(page)
    await evaluateDraft(page, '通過')
    await expect(publish).toBeEnabled()
    await publishDraft(page, '必須のケースを通過')
    await expect(page.getByText('版 1 を公開中')).toBeVisible()

    await page.getByRole('button', { name: '削除', exact: true }).click()
    await page.getByRole('dialog').getByRole('button', { name: '削除', exact: true }).click()
    await expect(page).toHaveURL(/\/skills$/)
    await expect(page.getByRole('link', { name, exact: true })).toBeHidden()
  })
})
