import { createHash } from 'node:crypto'
import { describe, expect, it, vi } from 'vitest'
import { STYLE_HASHES, contentSecurityPolicy, inlineScriptHashes } from '../../../server/utils/csp'

const hash = (text: string) => `'sha256-${createHash('sha256').update(text).digest('base64')}'`

describe('inlineScriptHashes', () => {
  it('インラインのスクリプトと importmap を、書かれたままの中身でハッシュにする', () => {
    const html = '<script type="importmap">{"imports":{}}</script><body><script>\nconst a = "日本語"\n</script></body>'
    expect(inlineScriptHashes(html)).toEqual([hash('{"imports":{}}'), hash('\nconst a = "日本語"\n')])
  })

  it('src のあるものと JSON は除き、同じ中身は1つにする', () => {
    const html =
      '<script type="module" src="/_nuxt/a.js" crossorigin></script>' +
      '<script type="application/json" data-src="x">[1]</script><script>a()</script><script>a()</script>'
    expect(inlineScriptHashes(html)).toEqual([hash('a()')])
  })
})

describe('contentSecurityPolicy', () => {
  it("script-src に 'unsafe-inline' を含めない", () => {
    const scriptSrc = contentSecurityPolicy('<script>a()</script>')
      .split('; ')
      .find((directive) => directive.startsWith('script-src'))
    expect(scriptSrc).toBe(`script-src 'self' ${hash('a()')}`)
  })

  it("style-src は 'unsafe-inline' を使わず、決まった <style> のハッシュだけを許可する", () => {
    const styleSrc = contentSecurityPolicy('')
      .split('; ')
      .find((directive) => directive.startsWith('style-src'))
    expect(styleSrc).toBe(`style-src 'self' ${STYLE_HASHES.join(' ')}`)
  })
})

describe('STYLE_HASHES', () => {
  it('Nuxt UI の色と vaul-vue が画面に入れる <style> をすべて含む（足りないと本番の CSP で止まる）', async () => {
    // vaul-vue は読み込んだときに <style> を入れる。Nuxt UI の UDrawer（UDashboardSidebar が狭い画面で使う）から読む
    await import('@nuxt/ui/components/Drawer.vue')
    // Nuxt UI の色の <style> は head の描画の後に入る
    await vi.waitFor(() => {
      if (!document.querySelector('style#nuxt-ui-colors')) throw new Error('nuxt-ui-colors がまだない')
    })
    const styles = [...document.querySelectorAll('style')].map((style) => style.textContent ?? '')
    expect(styles.some((text) => text.includes('[data-vaul-drawer]'))).toBe(true)
    expect(styles.map(hash).toSorted()).toEqual([...STYLE_HASHES].toSorted())
  })
})
