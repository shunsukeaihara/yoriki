import type { Ref } from 'vue'

/** カーソル方式の一覧を前後のページに移動しながら読む */
export function useCursorList<T, TParams>(fetch: (params: TParams) => Promise<Paginated<T>>, params: Ref<TParams>) {
  const api = useAPI()
  const items = ref([]) as Ref<T[]>
  const next = ref<string | null>(null)
  const previous = ref<string | null>(null)
  const loading = ref(false)
  const error = ref<unknown>(null)

  const show = (page: Paginated<T>) => {
    items.value = page.results
    next.value = page.next
    previous.value = page.previous
  }
  // 今出しているページの読み方。入力の途中の検索条件で読み直さないよう、読んだときの条件を写しておく
  let request: (() => Promise<Paginated<T>>) | null = null
  // 後から始めた読み込みの結果を、先に始めた読み直しの結果で上書きしないための番号
  let sequence = 0

  // url を渡した場合は、DRF が返した next / previous の URL をそのまま取得する
  const load = async (url?: string | null) => {
    const id = ++sequence
    const snapshot = { ...params.value }
    request = url ? () => api.http.get<Paginated<T>, Paginated<T>>(url) : () => fetch(snapshot)
    loading.value = true
    error.value = null
    try {
      const page = await request()
      if (id === sequence) show(page)
    } catch (err) {
      if (id === sequence) error.value = err
    } finally {
      if (id === sequence) loading.value = false
    }
  }

  // 今のページを、最後に読んだ条件のまま、読み込み中の表示を出さずに読み直す（定期の読み直し）。失敗したら前の表示を残す
  let refreshing = false
  let again = false
  const refresh = async (): Promise<void> => {
    if (!request || loading.value) return
    if (refreshing) {
      again = true
      return
    }
    refreshing = true
    const id = sequence
    try {
      const page = await request()
      if (id === sequence) {
        show(page)
        error.value = null
      }
    } catch {
      // 次の読み直しで試す
    } finally {
      refreshing = false
    }
    if (again) {
      again = false
      await refresh()
    }
  }

  return {
    items,
    loading,
    error,
    hasNext: computed(() => Boolean(next.value)),
    hasPrevious: computed(() => Boolean(previous.value)),
    loadNext: () => load(next.value),
    loadPrevious: () => load(previous.value),
    reload: () => load(),
    refresh,
  }
}

/** 全ページを順に取得する。件数が少ないと分かっている一覧だけに使う */
export function useFetchAll<T>(fetch: () => Promise<Paginated<T>>) {
  const api = useAPI()
  const items = ref([]) as Ref<T[]>
  const loading = ref(false)
  const fetchAll = async () => {
    loading.value = true
    try {
      let page = await fetch()
      items.value = page.results
      while (page.next) {
        page = await api.http.get<Paginated<T>, Paginated<T>>(page.next)
        items.value = items.value.concat(page.results)
      }
    } finally {
      loading.value = false
    }
  }
  return { items, loading, fetchAll }
}
