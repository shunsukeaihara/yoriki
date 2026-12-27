import { mockNuxtImport } from '@nuxt/test-utils/runtime'
import { beforeEach, describe, expect, it, vi } from 'vitest'

const { get } = vi.hoisted(() => ({ get: vi.fn() }))
mockNuxtImport('useAPI', () => () => ({ http: { get } }))

const page = (results: string[], next: string | null = null) => ({ results, next, previous: null })

describe('useCursorList の refresh', () => {
  const fetch = vi.fn()
  beforeEach(() => {
    fetch.mockReset()
    get.mockReset()
  })

  it('最後に読んだ条件で読み直し、入力の途中の条件は使わない', async () => {
    const params = ref({ name: 'a' })
    fetch.mockResolvedValue(page(['1']))
    const list = useCursorList<string, { name: string }>(fetch, params)
    await list.reload()
    params.value.name = 'ab'
    fetch.mockResolvedValue(page(['2']))
    const refreshing = list.refresh()
    expect(list.loading.value).toBe(false) // 読み込み中の表示を出さない
    await refreshing
    expect(fetch).toHaveBeenLastCalledWith({ name: 'a' })
    expect(list.items.value).toEqual(['2'])
  })

  it('次のページを見ているときは、そのページを読み直す', async () => {
    fetch.mockResolvedValue(page(['1'], '/next'))
    get.mockResolvedValue(page(['2']))
    const list = useCursorList<string, object>(fetch, ref({}))
    await list.reload()
    await list.loadNext()
    await list.refresh()
    expect(fetch).toHaveBeenCalledTimes(1)
    expect(get.mock.calls).toEqual([['/next'], ['/next']])
  })

  it('失敗したら前の表示を残す', async () => {
    fetch.mockResolvedValueOnce(page(['1'])).mockRejectedValueOnce(new Error('network'))
    const list = useCursorList<string, object>(fetch, ref({}))
    await list.reload()
    await list.refresh()
    expect(list.items.value).toEqual(['1'])
    expect(list.error.value).toBeNull()
  })

  it('読み直しの間にページを移ったら、読み直しの結果を捨てる', async () => {
    let finish = (_: unknown) => {}
    fetch.mockResolvedValueOnce(page(['1'], '/next')).mockReturnValueOnce(new Promise((resolve) => (finish = resolve)))
    get.mockResolvedValue(page(['2']))
    const list = useCursorList<string, object>(fetch, ref({}))
    await list.reload()
    const refreshing = list.refresh()
    await list.loadNext()
    finish(page(['古い']))
    await refreshing
    expect(list.items.value).toEqual(['2'])
  })
})
