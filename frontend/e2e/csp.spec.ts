import { expect, test } from '@playwright/test'
import { AUTH_FILE } from './support'

test.use({ storageState: AUTH_FILE })

test('CSP が画面を妨げず、許可していないインラインのスクリプトとスタイルを止める', async ({ page }) => {
  const violations: string[] = []
  await page.exposeFunction('reportViolation', (text: string) => violations.push(text))
  await page.addInitScript(() => {
    document.addEventListener('securitypolicyviolation', (e) => {
      void (window as unknown as { reportViolation: (text: string) => void }).reportViolation(
        `${e.effectiveDirective} ${e.blockedURI}`,
      )
    })
  })

  const response = await page.goto('/conversations')
  // 画面の CSP は生成のときに HTML の <meta> に書く。開発サーバー（pnpm dev）は付けない
  const meta = page.locator('meta[http-equiv="Content-Security-Policy"]')
  test.skip((await meta.count()) === 0, 'CSP のない構成')
  const policy = await meta.getAttribute('content')
  // ヘッダーは <meta> で効かない frame-ancestors 等だけで、スクリプトを制限しない（<meta> の許可まで止まるため）
  const header = response?.headers()['content-security-policy']
  expect(header).toContain("frame-ancestors 'none'")
  expect(header).not.toMatch(/default-src|script-src|style-src/)
  expect(policy).toMatch(/script-src 'self' 'sha256-/)
  expect(policy).not.toMatch(/script-src[^;]*'unsafe-inline'/)
  expect(policy).toMatch(/style-src 'self' 'sha256-/)
  expect(policy).not.toMatch(/style-src[^;]*'unsafe-inline'/)

  await expect(page.getByRole('radio', { name: '扱わない' })).toBeVisible()
  for (const path of ['/skills', '/tasks', '/runs', '/usage']) {
    await page.goto(path)
    await expect(page.getByRole('button', { name: 'ログアウト' })).toBeVisible()
  }
  expect(violations).toEqual([])

  await page.evaluate(() => {
    const script = document.createElement('script')
    script.textContent = 'window.__injected = true'
    document.body.append(script)
  })
  expect(await page.evaluate(() => '__injected' in window)).toBe(false)
  await expect.poll(() => violations).toEqual(['script-src-elem inline'])

  const color = await page.evaluate(() => {
    const style = document.createElement('style')
    style.textContent = 'body { color: rgb(1, 2, 3) !important }'
    document.head.append(style)
    return getComputedStyle(document.body).color
  })
  expect(color).not.toBe('rgb(1, 2, 3)')
  await expect.poll(() => violations).toEqual(['script-src-elem inline', 'style-src-elem inline'])
})
