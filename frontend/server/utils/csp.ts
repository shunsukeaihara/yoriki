import { createHash } from 'node:crypto'

const INLINE_SCRIPT = /<script\b([^>]*)>([\s\S]*?)<\/script>/gi

/** CSP に書くハッシュ（'sha256-…'） */
export const hashSource = (text: string): string =>
  `'sha256-${createHash('sha256').update(text, 'utf8').digest('base64')}'`

/**
 * 画面の起動時にライブラリが入れる <style> のハッシュ。中身はビルドごとに決まった文字列で、利用者の入力は入らない。
 * - Nuxt UI の色の CSS 変数（<style id="nuxt-ui-colors">。app.config.ts の ui.colors と tailwindcss の色の表で決まる）
 * - vaul-vue（Nuxt UI の UDashboardSidebar が使う）の CSS
 * 色を変えた・Nuxt UI 等の版を上げて中身が変わったときは、test/nuxt/server/csp.test.ts が落ちて新しいハッシュを示すので、ここを直す
 */
export const STYLE_HASHES: readonly string[] = [
  "'sha256-i7SMe3zrZZOhmqt+0Sux9A/AB1BydIJbvPePIS6xOJs='",
  "'sha256-qduYmTACIPxqL+IgvJDDRy3W6Kz0AbLtwDgNkBpoHII='",
]

/** HTML のインラインのスクリプトのハッシュ（CSP の script-src に書く形）。src のあるものと、実行されない JSON は除く */
export const inlineScriptHashes = (html: string): string[] => {
  const hashes = new Set<string>()
  for (const [, attrs = '', body = ''] of html.matchAll(INLINE_SCRIPT)) {
    if (/\ssrc\s*=/i.test(attrs) || /\stype\s*=\s*["']?application\/json\b/i.test(attrs)) continue
    hashes.add(hashSource(body))
  }
  return [...hashes]
}

/**
 * 画面の HTML の CSP（docs/deployment.md §4.1）。<meta> で配るので、<meta> では効かない frame-ancestors は含めない
 * （配る側（nginx、Cloudflare の _headers）が固定のヘッダーで付ける）。
 * 画面と API は同じオリジンなので、外部への接続は許可しない。
 * インラインのスクリプトは Nuxt が書いたもの（importmap、色モードの初期化、window.__NUXT__）だけを、ハッシュで許可する。
 * スタイルは 'unsafe-inline' を使わず、ライブラリが入れる決まった <style> だけをハッシュで許可する（STYLE_HASHES）。
 * Vue の :style は CSSOM で入るので CSP に止められない
 */
export const contentSecurityPolicy = (html: string, styleHashes: readonly string[] = STYLE_HASHES): string =>
  [
    "default-src 'self'",
    ["script-src 'self'", ...inlineScriptHashes(html)].join(' '),
    ["style-src 'self'", ...styleHashes].join(' '),
    "img-src 'self' data: blob:",
    "font-src 'self' data:",
    "connect-src 'self'",
    "base-uri 'self'",
    "object-src 'none'",
    "form-action 'self' https:",
  ].join('; ')

/**
 * HTML の <head> に CSP の <meta> を入れる。<meta> の CSP はそれより後の要素にだけ効くので、どのスクリプトよりも前
 * （<meta charset> があればその直後、なければ <head> の直後）に置く。<head> がない HTML はそのまま返す
 */
export const withCspMeta = (html: string): string => {
  const meta = `<meta http-equiv="Content-Security-Policy" content="${contentSecurityPolicy(html)}">`
  const charset = /<meta\s+charset\b[^>]*>/i
  if (charset.test(html)) return html.replace(charset, (tag) => tag + meta)
  return html.replace(/<head\b[^>]*>/i, (head) => head + meta)
}
