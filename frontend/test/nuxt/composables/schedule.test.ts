import { describe, expect, it } from 'vitest'

const t = (key: string, params?: Record<string, unknown>) =>
  key.replace(/\{(\w+)\}/g, (_, name: string) => String(params?.[name] ?? ''))

describe('schedule', () => {
  it('makes a cron expression from each preset', () => {
    const base = emptyScheduleForm()
    expect(toCron({ ...base, preset: 'hourly', minute: 15 })).toBe('15 * * * *')
    expect(toCron({ ...base, preset: 'daily', time: '08:30' })).toBe('30 8 * * *')
    expect(toCron({ ...base, preset: 'weekdays', time: '09:00' })).toBe('0 9 * * 1-5')
    expect(toCron({ ...base, preset: 'weekly', time: '18:05', weekdays: ['5', '1', '0', '1'] })).toBe('5 18 * * 0,1,5')
    expect(toCron({ ...base, preset: 'monthly', time: '07:00', day: 25 })).toBe('0 7 25 * *')
    expect(toCron({ ...base, preset: 'cron', cron: '  */10   9-17 * * 1-5 ' })).toBe('*/10 9-17 * * 1-5')
  })

  it('opens a saved expression in its preset when it is one', () => {
    for (const preset of ['hourly', 'daily', 'weekdays', 'weekly', 'monthly'] as const) {
      const form = { ...emptyScheduleForm(), preset, minute: 45, time: '06:15', weekdays: ['2', '4'], day: 10 }
      const cron = toCron(form)
      expect(fromCron(cron).preset).toBe(preset)
      expect(toCron(fromCron(cron))).toBe(cron)
    }
    expect(fromCron('0 9 * * 4,2').preset).toBe('cron')
    expect(fromCron('*/15 * * * *').preset).toBe('cron')
    expect(fromCron('0 25 * * *').preset).toBe('cron')
    expect(fromCron('0 9 1 1 *')).toMatchObject({ preset: 'cron', cron: '0 9 1 1 *' })
  })

  it('describes a schedule in words', () => {
    expect(describeSchedule('0 9 * * 1-5', t)).toBe('平日 09:00')
    expect(describeSchedule('30 * * * *', t)).toBe('毎時 30分')
    expect(describeSchedule('0 18 * * 1,3', t)).toBe('毎週 月・水 18:00')
    expect(describeSchedule('0 7 25 * *', t)).toBe('毎月 25日 07:00')
    expect(describeSchedule('*/5 * * * *', t)).toBe('*/5 * * * *')
  })
})
