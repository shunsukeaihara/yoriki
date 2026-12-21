export default defineNuxtConfig({
  compatibilityDate: '2026-10-01',
  ssr: false,
  devtools: { enabled: false },
  modules: ['@nuxt/eslint', '@nuxt/ui', '@nuxtjs/i18n', '@pinia/nuxt', '@vueuse/nuxt'],
  css: ['~/assets/css/main.css'],
  components: {
    dirs: [{ path: '~/components/common', pathPrefix: false }, '~/components'],
  },
  imports: {
    dirs: ['api'],
  },
  typescript: {
    // E2E も型を確かめる（Nuxt の自動 import の対象にはしない）
    nodeTsConfig: { include: ['../e2e/**/*'] },
  },
  i18n: {
    strategy: 'no_prefix',
    defaultLocale: 'ja',
    locales: [{ code: 'ja', language: 'ja-JP', name: '日本語', file: 'ja.json' }],
    detectBrowserLanguage: {
      useCookie: true,
      cookieKey: 'i18n_locale',
      fallbackLocale: 'ja',
    },
  },
  icon: {
    // 本番の画面は静的なファイル（nuxt generate）でサーバーを持たないので、使うアイコンをビルド時に JS へ入れる
    // （app/ の i-lucide-* と Nuxt UI の既定のアイコンを scan する）。外部（api.iconify.design）へは取りに行かない。
    // scan の既定は .ts を見ないので、メニュー等を書く composables も対象にする。
    // 名前を組み立てたアイコンは scan で見つからないので、文字列のまま書く
    provider: 'none',
    clientBundle: { scan: { globInclude: ['app/**/*.{vue,ts}'], globExclude: ['app/api/schema.d.ts'] } },
    fallbackToApi: false,
    // <svg> で描く。既定の CSS のモードはアイコンごとに <style> を入れるので、CSP の style-src で止まる
    // （docs/deployment.md §4.1）
    mode: 'svg',
  },
  nitro: {
    // 開発時だけ、/api を Django（uvicorn）へ転送して画面と API を同じオリジンにする。
    // 本番は nginx（または Cloudflare のルート）が同じ役割を持つ（docs/deployment.md §4・§8.7）
    devProxy: {
      '/api': { target: `${process.env.YORIKI_DEV_API_ORIGIN ?? 'http://localhost:8000'}/api`, xfwd: true },
    },
  },
  runtimeConfig: {
    public: {
      // 画面と同じオリジンの /api/ を使う。別オリジンにはしない（セッション Cookie で認証するため）
      apiEndpoint: '/api/',
    },
  },
})
