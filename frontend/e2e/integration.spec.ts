import { expect, test, type Locator, type Page } from '@playwright/test'
import { ADMIN_AUTH_FILE, runStatus, SEED, sendWith, uniqueWord } from './support'

// 確認用の全社の担当が、接続先・Connector・出口を画面で作って変え、使ってから削除する。作ったものは削除するので、
// 流すたびに一覧が長くならない（途中で失敗したときは残るが、名前が毎回違うので次の実行には影響しない）
test.use({ storageState: ADMIN_AUTH_FILE })

// seed_dev が作る、確認用のスキーマの2つの表だけを読むロールのパスワード（api/src/devtools/seed.py の DB_ROLE_PASSWORD）
const DB_ROLE_PASSWORD = 'check-ro-pass'

/** 管理画面の一覧の「追加」から開くダイアログ */
const openAdd = async (page: Page, path: string, title: string) => {
  await page.goto(path)
  await page.getByRole('button', { name: '追加' }).click()
  return page.getByRole('dialog', { name: title })
}

/** 選択の欄で選ぶ（選択肢の名前には、種別等の補足が後ろに付くことがある） */
const choose = async (page: Page, field: Locator, option: string) => {
  await field.click()
  const escaped = option.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  await page.getByRole('option', { name: new RegExp(`^${escaped}`) }).click()
}

/**
 * 詳細のダイアログの「削除」から削除し、一覧から消えたことを確かめる（ダイアログが開いている間は、裏の一覧の
 * リンクが役割で探せないので、閉じるのを待ってから見る）
 */
const deleteFrom = async (page: Page, dialog: Locator, name: string) => {
  await dialog.getByRole('button', { name: '削除', exact: true }).click()
  const confirm = page.getByRole('dialog', { name: /を削除しますか？$/ })
  await confirm.getByRole('button', { name: '削除', exact: true }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await expect(page.getByRole('link', { name, exact: true })).toBeHidden()
}

test('接続先と Connector を作って公開する表を選び、会話で照会して、削除できる', async ({ page }) => {
  const word = uniqueWord()
  const connectionName = `${word} の接続`
  const connectorName = `${word} のDB`

  // 接続先は seed_dev のものと同じ DB・ロールにつなぐ（ホスト等は環境で違うので、seed_dev の接続先から読む）
  await page.goto('/manage/database_connections')
  await page.getByRole('link', { name: SEED.dbConnection, exact: true }).click()
  const seed = page.getByRole('dialog')
  const values = {
    host: await seed.getByLabel('ホスト').inputValue(),
    port: await seed.getByLabel('ポート').inputValue(),
    database: await seed.getByLabel('DB名').inputValue(),
    user: await seed.getByLabel('ユーザー名').inputValue(),
    tls: (await seed.getByRole('button', { name: '通信の暗号化' }).textContent())?.trim() ?? '',
  }
  await seed.getByRole('button', { name: '閉じる' }).click()

  const connection = await openAdd(page, '/manage/database_connections', '接続先を追加')
  await connection.getByLabel('名前').fill(connectionName)
  await connection.getByLabel('ホスト').fill(values.host)
  await connection.getByLabel('ポート').fill(values.port)
  await connection.getByLabel('DB名').fill(values.database)
  await connection.getByLabel('ユーザー名').fill(values.user)
  await connection.getByLabel('パスワード').fill(DB_ROLE_PASSWORD)
  await choose(page, connection.getByRole('button', { name: '通信の暗号化' }), values.tls)
  await connection.getByRole('button', { name: '保存', exact: true }).click()
  await expect(connection).toBeHidden()
  await expect(page.getByRole('link', { name: connectionName, exact: true })).toBeVisible()

  // その接続先の上に、確認用の部門の Connector を作る（確認用の全社の担当も、その部門に所属する）
  const connector = await openAdd(page, '/manage/connectors', 'Connectorを追加')
  await connector.getByLabel('名前').fill(connectorName)
  await choose(page, connector.getByRole('button', { name: '接続先' }), connectionName)
  await choose(page, connector.getByRole('button', { name: '部門' }), SEED.department)
  await connector.getByLabel('説明').fill('E2Eで作った取引先のDB')
  await connector.getByLabel('既定のスキーマ').fill('devtools_check')
  await connector.getByRole('button', { name: '保存', exact: true }).click()
  // 作ると詳細のダイアログが開く
  const detail = page.getByRole('dialog', { name: connectorName })
  await expect(detail.getByText('現在の版：1')).toBeVisible()
  await detail.getByRole('tab', { name: '公開する表' }).click()
  await detail.getByRole('button', { name: '公開する表・ビュー' }).click()
  await page.getByRole('option', { name: /^devtools_check\.vendors/ }).click()
  await page.keyboard.press('Escape')
  await detail.getByRole('tabpanel', { name: '公開する表' }).getByLabel('変更理由').fill('取引先の表を公開する')
  await detail.getByRole('button', { name: '更新', exact: true }).click()
  await expect(detail.getByText('現在の版：2')).toBeVisible()
  await detail.getByRole('button', { name: '閉じる' }).click()

  // 会話で指定して照会する
  await sendWith(page, `${uniqueWord()} [query]`, { connector: connectorName })
  await expect(page.getByText('照会の結果です。')).toBeVisible()
  for (const name of ['A商事', 'B物産', 'C工業']) await expect(page.getByText(name).first()).toBeVisible()
  await expect(runStatus(page)).toHaveText('完了')

  // Connector、接続先の順に削除すると、一覧から消える
  await page.goto('/manage/connectors')
  await page.getByRole('link', { name: connectorName, exact: true }).click()
  await deleteFrom(page, page.getByRole('dialog', { name: connectorName }), connectorName)
  // 接続先を変えてから削除する
  await page.goto('/manage/database_connections')
  await page.getByRole('link', { name: connectionName, exact: true }).click()
  const edit = page.getByRole('dialog', { name: '接続先' })
  await edit.getByLabel('同時実行数の上限').fill('2')
  await edit.getByRole('button', { name: '更新', exact: true }).click()
  await expect(page.getByText('保存しました', { exact: true }).first()).toBeVisible()
  // 詳細はURLで開くので、読み直すと保存した値で開き直す
  await page.reload()
  await expect(edit.getByLabel('同時実行数の上限')).toHaveValue('2')
  await deleteFrom(page, edit, connectionName)
})

test('出口を作り、全社のタスクの Webhook の入口で起動した結果を受け取り、削除できる', async ({ page }) => {
  const word = uniqueWord()
  const destinationName = `${word} の通知`
  const taskName = `${word} の全社のタスク`

  // 全社のタスクが使う画面の通知（タスクを管理できる人の通知欄に載る）
  const destination = await openAdd(page, '/manage/destinations', '出口を追加')
  await destination.getByLabel('名前').fill(destinationName)
  await destination.getByRole('radio', { name: /^画面の通知/ }).check()
  await destination.getByRole('radio', { name: /^全社/ }).check()
  await destination.getByRole('button', { name: '保存', exact: true }).click()
  await expect(destination).toBeHidden()

  await page.goto('/tasks')
  await page.getByRole('button', { name: 'タスクを作る' }).click()
  const create = page.getByRole('dialog', { name: 'タスクを作る' })
  await create.getByRole('radio', { name: /^全社/ }).check()
  await create.getByLabel('名前').fill(taskName)
  await create.getByLabel('依頼文').fill('受け取った値を確かめて答えてください。')
  await create.getByRole('button', { name: '作る', exact: true }).click()
  await expect(page.getByRole('heading', { name: taskName, level: 1 })).toBeVisible()

  // 作った出口に、完了と失敗を知らせる（Webhook の入口には失敗の通知先が要る）
  await choose(page, page.getByRole('button', { name: '通知先' }), destinationName)
  await page.getByRole('checkbox', { name: '完了' }).check()
  await page.getByRole('checkbox', { name: '失敗' }).check()
  await page.getByRole('button', { name: '保存', exact: true }).click()
  await expect(page.getByText('版 2', { exact: true }).filter({ visible: true })).toBeVisible()

  await page.getByRole('tab', { name: '入口' }).click()
  await page.getByRole('button', { name: '入口を追加' }).click()
  const add = page.getByRole('dialog', { name: '入口を追加' })
  const webhook = `${word} の送り元`
  await add.getByLabel('名前').fill(webhook)
  await add.getByRole('button', { name: '保存', exact: true }).click()
  const created = page.getByRole('dialog', { name: '入口を追加しました' })
  const key = (await created.getByRole('code').first().textContent())?.trim() ?? ''
  const url = (await created.getByRole('code').nth(1).textContent())?.trim() ?? ''
  expect(key).toMatch(/^yrk_wh_/)

  // 送り元の代わりに、鍵を付けて送る
  const response = await page.request.post(url, {
    headers: { Authorization: `Bearer ${key}` },
    data: { event: 'invoice.created', invoice: { number: word } },
  })
  expect(response.status()).toBe(202)
  const runId: string = (await response.json()).run_id
  await created.getByRole('button', { name: '閉じる' }).last().click()

  // 入口の受付の履歴から、起動した実行の結果を開く
  await page.getByRole('link', { name: webhook }).click()
  await expect(page).toHaveURL(/\/tasks\/[^/]+\/triggers\/[^/]+$/)
  await page.getByRole('tab', { name: '受付の履歴' }).click()
  await page.getByRole('button', { name: '読み直す' }).click()
  await page.locator(`a[href$="/runs/${runId}"]`).click()
  await expect(page.getByText(/を受け取りました。/)).toBeVisible()
  await expect(runStatus(page)).toHaveText('完了')

  // 送った payload は添付のファイルになる
  await expect(page.getByRole('complementary').getByRole('link', { name: /^webhook_payload\.json/ })).toBeVisible()

  // 完了を、出口（画面の通知）がタスクを管理できる人の通知欄に載せる
  const summary = page.getByRole('complementary')
  await expect(summary.getByText(destinationName)).toBeVisible()
  await expect(summary.getByText('受付確認済み')).toBeVisible()
  await page.getByRole('button', { name: /^通知/ }).click()
  await expect(
    page.getByRole('dialog', { name: /^通知/ }).getByRole('button', { name: new RegExp(`^${taskName} 完了`) }),
  ).toBeVisible()
  await page.keyboard.press('Escape')

  // 出口の名前と送り方を変える（送り方を変えると版が増える）
  await page.goto('/manage/destinations')
  await page.getByRole('link', { name: destinationName, exact: true }).click()
  const renamed = `${destinationName}（変更）`
  const edit = page.getByRole('dialog', { name: destinationName })
  await edit.getByLabel('名前').fill(renamed)
  await edit.getByRole('switch', { name: '機密の結果を送ってよい' }).click()
  await edit.getByLabel('変更理由').fill('機密の結果も送る')
  await edit.getByRole('button', { name: '更新', exact: true }).click()
  const updated = page.getByRole('dialog', { name: renamed })
  await expect(updated.getByText('現在の版：2')).toBeVisible()
  await updated.getByRole('button', { name: '閉じる' }).click()

  // 入口、タスク、出口の順に削除する
  await page.goto('/tasks')
  await page.getByRole('link', { name: taskName, exact: true }).click()
  await page.getByRole('tab', { name: '入口' }).click()
  await page.getByRole('link', { name: webhook }).click()
  await expect(page.getByRole('heading', { name: webhook, level: 1 })).toBeVisible()
  await page.getByRole('button', { name: '削除', exact: true }).click()
  await page.getByRole('dialog').getByRole('button', { name: '削除', exact: true }).click()
  await expect(page).toHaveURL(/\/tasks\/[^/]+\?tab=triggers$/)
  await expect(page.getByRole('link', { name: webhook })).toBeHidden()
  await page.getByRole('button', { name: '削除', exact: true }).click()
  await page.getByRole('dialog').getByRole('button', { name: '削除', exact: true }).click()
  await expect(page).toHaveURL(/\/tasks$/)
  await expect(page.getByRole('link', { name: taskName, exact: true })).toBeHidden()
  await page.goto('/manage/destinations')
  await page.getByRole('link', { name: renamed, exact: true }).click()
  await deleteFrom(page, page.getByRole('dialog', { name: renamed }), renamed)
})
