import type { AxiosResponse } from 'axios'

/** Content-Disposition の filename（なければ fallback） */
const filenameOf = (res: AxiosResponse<Blob>, fallback: string): string => {
  const header = String(res.headers['content-disposition'] ?? '')
  return /filename="([^"]+)"/.exec(header)?.[1] ?? fallback
}

/** API が返したファイル（responseType: 'blob'）を、ブラウザの保存として渡す */
export const saveDownloadedFile = (res: AxiosResponse<Blob>, fallbackName: string) => {
  const url = URL.createObjectURL(res.data)
  const a = document.createElement('a')
  a.href = url
  a.download = filenameOf(res, fallbackName)
  document.body.appendChild(a)
  a.click()
  a.remove()
  URL.revokeObjectURL(url)
}
