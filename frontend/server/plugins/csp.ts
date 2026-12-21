// 画面の HTML に CSP を <meta> で書く（docs/deployment.md §4.1）。本番の画面は nuxt generate で作る静的なファイルなので、
// 生成のときに HTML ごとにインラインのスクリプトのハッシュを計算して書き込む。中身はビルドで決まり、配る側（nginx、
// Cloudflare）には依らない。サーバーの HTML には利用者の入力が入らない（ssr: false）ので、Nuxt のスクリプトだけが許可される。
// 開発サーバーは、Vite がスクリプトを差し込むので付けない
export default defineNitroPlugin((nitroApp) => {
  if (import.meta.dev) return
  nitroApp.hooks.hook('render:response', (response) => {
    if (typeof response.body !== 'string' || !response.headers) return
    if (!String(response.headers['content-type'] ?? '').startsWith('text/html')) return
    response.body = withCspMeta(response.body)
  })
})
