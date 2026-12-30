import { readdirSync, readFileSync } from 'node:fs'
import { join, relative } from 'node:path'
import { describe, expect, it } from 'vitest'

// 見た目の決まり（docs/frontend-conventions.md §7.6）を、画面のソースに書いた class で確かめる
const root = join(process.cwd(), 'app')
const files = readdirSync(root, { recursive: true, encoding: 'utf8' })
  .filter((name) => /\.(vue|ts)$/.test(name) && !name.endsWith('schema.d.ts'))
  .map((name) => join(root, name))

/** 決まりから外れた class の一覧（ファイル名と行番号つき） */
const violations = (pattern: RegExp, allowed: (match: string[]) => boolean) =>
  files.flatMap((file) =>
    readFileSync(file, 'utf8')
      .split('\n')
      .flatMap((line, index) =>
        [...line.matchAll(pattern)]
          .filter((match) => !allowed([...match]))
          .map((match) => `${relative(root, file)}:${index + 1} ${match[0].trim()}`),
      ),
  )

describe('見た目の決まり', () => {
  it('余白は 4・8・12・16・24・32・48px だけを使う', () => {
    const steps = ['0', '1', '2', '3', '4', '6', '8', '12', 'auto', 'px']
    const pattern =
      /(?<=[\s'":!-])(?:p|m|gap|space)(?:[xytblrse]|-[xy])?-(\[[^\]]+\]|\d+(?:\.\d+)?|auto|px)(?=[\s'"`!])/g
    expect(violations(pattern, ([, step]) => steps.includes(step!))).toEqual([])
  })

  it('文字は4つの大きさと3つの太さだけを使う', () => {
    const sizes = /(?<=[\s'":])text-(\[\d[^\]]*\]|xs|sm|base|lg|xl|\dxl)(?=[\s'"/])/g
    expect(violations(sizes, ([, size]) => ['xs', 'sm', 'base', 'xl'].includes(size!))).toEqual([])
    const weights = /(?<=[\s'":])font-(thin|extralight|light|normal|medium|semibold|bold|extrabold|black)(?=[\s'"])/g
    expect(violations(weights, ([, weight]) => ['normal', 'medium', 'semibold'].includes(weight!))).toEqual([])
    expect(violations(/(?<=[\s'":])(?:leading|tracking)-[\w.[\]]+/g, () => false)).toEqual([])
  })

  it('同じ意味のアイコンを、別の名前で使わない', () => {
    const retired = /i-lucide-(?:sparkles|book-lock|octagon-pause|pause-circle|play-circle|pause|rotate-cw)(?=['"\s])/g
    expect(violations(retired, () => false)).toEqual([])
  })
})
