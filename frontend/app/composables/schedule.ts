/**
 * スケジュールの入口（design.md §4.2）。画面ではよく使う形（毎時・毎日・平日・毎週・毎月と時刻）を選ぶか、cron式（5項目）を
 * 書く。保存はcron式にそろえ、基盤のタイムゾーンで解釈する（task/cron.py）。保存されたcron式がよく使う形に当たれば、
 * その形で開く
 */

// バックエンドの入口の種類（plugin.builtin の WEBHOOK_TRIGGER と、Pluginではない task.models の SCHEDULE_TRIGGER）
export const TriggerExtension = {
  WEBHOOK: BuiltinExtension.WEBHOOK_TRIGGER,
  SCHEDULE: 'yoriki.trigger.schedule',
} as const satisfies Record<string, TriggerExtensionEnum>

export type SchedulePreset = 'hourly' | 'daily' | 'weekdays' | 'weekly' | 'monthly' | 'cron'

export type ScheduleForm = {
  preset: SchedulePreset
  /** 毎時の分（0〜59） */
  minute: number
  /** 毎日・平日・毎週・毎月の時刻（HH:MM） */
  time: string
  /** 毎週の曜日（0が日曜日。文字列で持つ） */
  weekdays: string[]
  /** 毎月の日（1〜31） */
  day: number
  cron: string
}

export const emptyScheduleForm = (): ScheduleForm => ({
  preset: 'weekdays',
  minute: 0,
  time: '09:00',
  weekdays: ['1'],
  day: 1,
  cron: '',
})

const splitTime = (time: string): [number, number] => {
  const [h, m] = time.split(':').map((v) => Number.parseInt(v, 10))
  return [Number.isFinite(h) ? h! : 0, Number.isFinite(m) ? m! : 0]
}

/** フォームからcron式を作る */
export const toCron = (form: ScheduleForm): string => {
  const [hour, minute] = splitTime(form.time)
  switch (form.preset) {
    case 'hourly':
      return `${form.minute} * * * *`
    case 'daily':
      return `${minute} ${hour} * * *`
    case 'weekdays':
      return `${minute} ${hour} * * 1-5`
    case 'weekly': {
      const days = [...new Set(form.weekdays)].map(Number).sort((a, b) => a - b)
      return `${minute} ${hour} * * ${days.length ? days.join(',') : '*'}`
    }
    case 'monthly':
      return `${minute} ${hour} ${form.day} * *`
    default:
      return form.cron.trim().split(/\s+/).join(' ')
  }
}

const NUMBER = '(\\d{1,2})'
const pad = (value: number) => String(value).padStart(2, '0')

/** cron式をフォームにする。よく使う形に当たらなければ「cron式」で開く */
export const fromCron = (expression: string): ScheduleForm => {
  const text = expression.trim().split(/\s+/).join(' ')
  const base = { ...emptyScheduleForm(), cron: text }
  if (!text) return base
  const match = (pattern: string) => new RegExp(`^${pattern}$`).exec(text)
  let m = match(`${NUMBER} \\* \\* \\* \\*`)
  if (m && Number(m[1]) < 60) return { ...base, preset: 'hourly', minute: Number(m[1]) }
  const time = (minute: string, hour: string) => `${pad(Number(hour))}:${pad(Number(minute))}`
  const validTime = (minute: string, hour: string) => Number(minute) < 60 && Number(hour) < 24
  m = match(`${NUMBER} ${NUMBER} \\* \\* \\*`)
  if (m && validTime(m[1]!, m[2]!)) return { ...base, preset: 'daily', time: time(m[1]!, m[2]!) }
  m = match(`${NUMBER} ${NUMBER} \\* \\* 1-5`)
  if (m && validTime(m[1]!, m[2]!)) return { ...base, preset: 'weekdays', time: time(m[1]!, m[2]!) }
  m = match(`${NUMBER} ${NUMBER} \\* \\* ([0-6](?:,[0-6])*)`)
  if (m && validTime(m[1]!, m[2]!)) {
    const days = m[3]!.split(',')
    // 並びが正規の形（昇順・重複なし）のときだけ。違う書き方は書かれたまま見せる
    if (days.join(',') === [...new Set(days)].sort().join(','))
      return { ...base, preset: 'weekly', time: time(m[1]!, m[2]!), weekdays: days }
  }
  m = match(`${NUMBER} ${NUMBER} ${NUMBER} \\* \\*`)
  if (m && validTime(m[1]!, m[2]!) && Number(m[3]) >= 1 && Number(m[3]) <= 31)
    return { ...base, preset: 'monthly', time: time(m[1]!, m[2]!), day: Number(m[3]) }
  return { ...base, preset: 'cron' }
}

type T = (key: string, params?: Record<string, unknown>) => string

export const schedulePresetItems = (t: T) => [
  { value: 'hourly', title: t('毎時') },
  { value: 'daily', title: t('毎日') },
  { value: 'weekdays', title: t('平日') },
  { value: 'weekly', title: t('毎週') },
  { value: 'monthly', title: t('毎月') },
  { value: 'cron', title: t('cron式') },
]

export const weekdayItems = (t: T) => [
  { value: '1', title: t('月') },
  { value: '2', title: t('火') },
  { value: '3', title: t('水') },
  { value: '4', title: t('木') },
  { value: '5', title: t('金') },
  { value: '6', title: t('土') },
  { value: '0', title: t('日') },
]

/** 一覧等に出すスケジュールの短い説明（よく使う形ならその言葉、ほかはcron式） */
export const describeSchedule = (expression: string, t: T): string => {
  const form = fromCron(expression)
  const days = weekdayItems(t)
  switch (form.preset) {
    case 'hourly':
      return t('毎時 {minute}分', { minute: form.minute })
    case 'daily':
      return t('毎日 {time}', { time: form.time })
    case 'weekdays':
      return t('平日 {time}', { time: form.time })
    case 'weekly':
      return t('毎週 {days} {time}', {
        days: days
          .filter((d) => form.weekdays.includes(d.value))
          .map((d) => d.title)
          .join('・'),
        time: form.time,
      })
    case 'monthly':
      return t('毎月 {day}日 {time}', { day: form.day, time: form.time })
    default:
      return expression
  }
}
