/** 予算の金額（米ドルの10進数の文字列。design.md §9.1）。空の上限・残額は無制限 */
export const formatUsd = (value: string | null | undefined, unlimited: string): string => {
  if (value === null || value === undefined) return unlimited
  const amount = Number(value)
  const sign = amount < 0 ? '-' : ''
  return `${sign}$${Math.abs(amount).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`
}

/** 実行回数・同時実行数と上限（design.md §9.2）。空の上限は無制限 */
export const formatRunCount = (count: number, limit: number | null | undefined, unlimited: string): string =>
  `${count.toLocaleString('en-US')} / ${limit === null || limit === undefined ? unlimited : limit.toLocaleString('en-US')}`

/** 上限に対する利用の割合（0〜100）。無制限なら null */
export const budgetUsedPercent = (status: Pick<BudgetStatus, 'limit' | 'remaining'>): number | null => {
  if (status.limit === null) return null
  const limit = Number(status.limit)
  if (limit <= 0) return 100
  return Math.min(100, Math.max(0, ((limit - Number(status.remaining ?? 0)) / limit) * 100))
}

/**
 * 会話・個人タスク・個人のSkillの評価で、予算を計上する部門の選択肢（所属している部門）。所属が2つ以上のときだけ選ばせる
 * （1つならサーバーがその部門にし、なければシステムの枠に入る。design.md §9.1）
 */
export const useBudgetDepartments = () => {
  const account = useAccountStore()
  const items = computed(() => (account.user?.departments ?? []).map((d) => ({ value: d.id, title: d.name })))
  const choosable = computed(() => items.value.length > 1)
  return { items, choosable }
}

/** 内訳の分け方の表示名（design.md §9.7）。タスクの名前・会話の題名がないときに使う */
export const useUsageCategoryLabel = () => {
  const { t } = useI18n()
  const labels = computed<Record<UsageCategoryEnum, string>>(() => ({
    task: t('タスク'),
    personal_task: t('個人のタスク（まとめ）'),
    conversation: t('会話（まとめ）'),
    evaluation: t('Draftの評価（まとめ）'),
    deleted: t('削除した会話（まとめ）'),
  }))
  return (category: UsageCategoryEnum, name?: string | null): string => name || labels.value[category]
}

/** 予算の通知の文（design.md §9.6）。金額の種類は利用額、数の種類は数を上限と並べる */
export const useBudgetAlertText = () => {
  const { t } = useI18n()
  const budgetName = (alert: BudgetAlert): string => alert.budget.department?.name ?? t('システムの枠')
  const detail = (alert: BudgetAlert): string => {
    if (alert.amount !== null)
      return t('利用額 {spent} / 上限 {limit}', {
        spent: formatUsd(alert.amount, ''),
        limit: formatUsd(alert.limit, t('無制限')),
      })
    if (alert.count !== null) return t('{count}件 / 上限 {limit}', { count: alert.count, limit: Number(alert.limit) })
    return t('上限 {limit}', { limit: formatUsd(alert.limit, t('無制限')) })
  }
  return { budgetName, detail }
}

/** `YYYY-MM` を「2026年12月」の形にする */
export const useFormatMonth = () => {
  const { t } = useI18n()
  return (month: string): string => {
    const [year, m] = month.split('-')
    return t('{year}年{month}月', { year, month: Number(m) })
  }
}

/** Runの利用額（design.md §9.4）。1回の実行は小さい額が多いので、小数4桁まで出す */
export const formatRunCost = (value: string): string =>
  `$${Number(value).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 4 })}`
