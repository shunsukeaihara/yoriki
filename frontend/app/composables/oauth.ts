type T = (key: string) => string

// バックエンドの connector.models.OAuthService と同じ値（個人Connectorのサービス。design.md §4.9.7）
export const OAuthService = {
  GOOGLE: 'google',
  MICROSOFT: 'microsoft',
} as const satisfies Record<string, OAuthServiceEnum>
export type OAuthService = (typeof OAuthService)[keyof typeof OAuthService]

// バックエンドの connector.models.OAuthTokenStatus と同じ値
export const OAuthTokenStatus = {
  ACTIVE: 1,
  REAUTH_REQUIRED: 2,
} as const satisfies Record<string, OAuthTokenStatusEnum>

/** 連携先の種類の選択肢。一覧の表示はサーバーの serviceDisplay を使う */
export const oauthServiceItems = (t: T) => [
  {
    value: OAuthService.GOOGLE,
    title: t('Google Drive'),
    description: t('Workspaceのドメインを確かめて、私物のGoogleアカウントは接続させません'),
  },
  {
    value: OAuthService.MICROSOFT,
    title: t('Microsoft（OneDrive・SharePoint）'),
    description: t('Entra IDのテナントを固定して、自社のアカウントだけを接続させます'),
  },
]

/** プロバイダのアプリに登録するリダイレクトURI（両方の種類で同じ）。作成後はサーバーの callbackUrl を使う */
export const oauthCallbackUrl = () => `${window.location.origin}/api/connector/oauth/callback/`

/** 接続の失敗（コールバックから /connectors へ戻るときの oauth_error）の説明 */
export const oauthErrorMessage = (code: string, t: T) => {
  const messages: Record<string, string> = {
    denied: t('接続を許可しませんでした'),
    account: t('このアカウントは接続できません。会社のアカウントで接続してください'),
    scope: t('ファイルを読む権限が許可されませんでした。同意の画面ですべての項目を許可してください'),
    state: t('接続の手続きの期限が切れたか、別の画面で始めたものです。もう一度接続してください'),
    unavailable: t('このサービスの連携先が無効になりました。管理者に確かめてください'),
  }
  return messages[code] ?? t('接続できませんでした。時間をおいてもう一度試してください')
}
