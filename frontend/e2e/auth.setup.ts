import { expect, test as setup } from '@playwright/test'
import { ADMIN, ADMIN_AUTH_FILE, AUTH_FILE, fillLogin, MEMBER, PLATFORM, PLATFORM_AUTH_FILE } from './support'

// ログインの画面からログインし、その状態をほかのテストで使い回す
for (const [user, file] of [
  [MEMBER, AUTH_FILE],
  [PLATFORM, PLATFORM_AUTH_FILE],
  [ADMIN, ADMIN_AUTH_FILE],
] as const) {
  setup(`${user.name}でログインする`, async ({ page }) => {
    await page.goto('/login')
    await fillLogin(page, user.email, user.password)
    await expect(page).toHaveURL(/\/conversations$/)
    await page.context().storageState({ path: file })
  })
}
