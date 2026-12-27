import { mockNuxtImport, mountSuspended } from '@nuxt/test-utils/runtime'
import { flushPromises } from '@vue/test-utils'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { TaskRunList } from '#components'

const { list } = vi.hoisted(() => ({ list: vi.fn() }))
mockNuxtImport('useAPI', () => () => ({ tasks: () => ({ runs: () => ({ list }) }), http: { get: vi.fn() } }))
mockNuxtImport('useUserEvents', () => () => {})

describe('TaskRunList', () => {
  beforeEach(() => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] })
    list.mockReset()
    list.mockResolvedValue({ results: [], next: null, previous: null })
  })
  afterEach(() => vi.useRealTimers())

  it('表示している間だけ定期的に読み直し、また見えたらすぐ読む', async () => {
    const wrapper = await mountSuspended(TaskRunList, { props: { taskId: 't1', active: true } })
    await flushPromises()
    expect(list).toHaveBeenCalledTimes(1)
    vi.advanceTimersByTime(TASK_RUNS_REFRESH_MS)
    await flushPromises()
    expect(list).toHaveBeenCalledTimes(2)

    await wrapper.setProps({ active: false })
    vi.advanceTimersByTime(TASK_RUNS_REFRESH_MS * 3)
    await flushPromises()
    expect(list).toHaveBeenCalledTimes(2)

    await wrapper.setProps({ active: true })
    await flushPromises()
    expect(list).toHaveBeenCalledTimes(3)
    wrapper.unmount()
  })
})
