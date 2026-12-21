type T = (key: string, params?: Record<string, unknown>) => string

// 配信の状態（delivery.models.DeliveryStatus。design.md §4.5）。表示はサーバーの statusDisplay を使う
export const DeliveryStatus = {
  PENDING: 1,
  SENDING: 2,
  RETRY_WAIT: 3,
  DELIVERED: 10,
  FAILED: 20,
  UNKNOWN: 21,
  CANCELLED: 30,
} as const satisfies Record<string, DeliveryStatusEnum>

/** 人が送り直せる状態（delivery.models.RETRYABLE_BY_HAND。失敗・確認待ち・取消） */
export const isRetryableDelivery = (delivery: Pick<Delivery, 'status'>) =>
  delivery.status === DeliveryStatus.FAILED ||
  delivery.status === DeliveryStatus.UNKNOWN ||
  delivery.status === DeliveryStatus.CANCELLED

export const deliveryStatusColor = (status: DeliveryStatusEnum) => {
  switch (status) {
    case DeliveryStatus.DELIVERED:
      return 'success'
    case DeliveryStatus.FAILED:
      return 'error'
    case DeliveryStatus.UNKNOWN:
    case DeliveryStatus.RETRY_WAIT:
      return 'warning'
    case DeliveryStatus.CANCELLED:
      return 'neutral'
    default:
      return 'primary'
  }
}

// 出口の範囲（delivery.models.DestinationScope。個人の出口はYorikiが作るので、管理では部門・全社・システム）
export const DestinationScope = ConnectorScope

/** 範囲の選択肢（作成と検索条件）。一覧の表示はサーバーの scopeDisplay を使う */
export const destinationScopeItems = (t: T) => [
  { value: DestinationScope.DEPARTMENT, title: t('部門'), description: t('その部門のタスクだけが使います') },
  { value: DestinationScope.COMPANY, title: t('全社'), description: t('全社のタスクが使います') },
  { value: DestinationScope.SYSTEM, title: t('システム'), description: t('システムのタスクだけが使います') },
]

/** 配信のイベントの名前（結果の通知と、対話の出口への質問・回答の受付。design.md §4.7） */
export const deliveryEventItems = (t: T) =>
  [
    ...notifyEventItems(t),
    { value: 'run.waiting_user', title: t('確認') },
    { value: 'clarification.answered', title: t('回答の受付') },
  ] satisfies { value: DeliveryEventTypeEnum; title: string }[]

/** 停止の検索条件 */
export const suspendedItems = (t: T) => [
  { value: false, title: t('動いているもの') },
  { value: true, title: t('停止中') },
]

// payloadの大きさの上限（task.models の DEFAULT_MAX_PAYLOAD_BYTES・MAX_PAYLOAD_BYTES。画面ではKiBで扱う）
export const DEFAULT_MAX_PAYLOAD_KIB = 1024
export const MAX_PAYLOAD_KIB = 10 * 1024
export const MIN_PAYLOAD_KIB = 1

// サンプルのpayloadを試したときの、受付がどうするか（task.serializers.TriggerPreviewOutcome）
export const TriggerPreviewOutcome = {
  ACCEPTED: 'accepted',
  REFUSED: 'refused',
  // 必須のファイルの項目があり、JSONのサンプルでは確かめられない
  UNCONFIRMED: 'unconfirmed',
} as const satisfies Record<string, TriggerPreviewOutcomeEnum>

/** 項目の取り出しの1行。名前はタスクの入力の項目から選び、場所はJSONのpathで書く */
export type TriggerInputRow = { name: string | null; path: string }

export const toTriggerInputRows = (inputs: readonly TriggerInput[] | undefined): TriggerInputRow[] =>
  (inputs ?? []).map((i) => ({ name: i.name, path: i.path }))

/** 送る形にする。名前・場所のどちらかが空の行は送らない（書きかけの行で保存を止めない） */
export const fromTriggerInputRows = (rows: readonly TriggerInputRow[]): TriggerInput[] =>
  rows.filter((r) => r.name && r.path.trim()).map((r) => ({ name: r.name!, path: r.path.trim() }))

/** 受け口の絶対URL（サーバーは /api/ からのパスを返す） */
export const hookUrl = (path: string) => (import.meta.client ? new URL(path, window.location.origin).href : path)

/** Webhookの入口の認証（design.md §4.2）。作るときに決め、変えない */
export const TriggerAuth = {
  KEY: 'key',
  /** 本文のHMAC-SHA256を、入口で決めたヘッダーに入れる形（GitHub・Shopify等） */
  HMAC: 'hmac',
  STANDARD_WEBHOOKS: 'standard_webhooks',
} as const satisfies Record<string, TriggerAuthEnum>

export const SignatureEncoding = {
  HEX: 'hex',
  BASE64: 'base64',
} as const satisfies Record<string, SignatureEncodingEnum>

export const isSignatureAuth = (auth: TriggerAuthEnum | undefined) =>
  auth === TriggerAuth.HMAC || auth === TriggerAuth.STANDARD_WEBHOOKS

export const triggerAuthItems = (t: (key: string) => string) => [
  { value: TriggerAuth.KEY, title: t('鍵（Authorization: Bearer）') },
  { value: TriggerAuth.HMAC, title: t('本文の署名（HMAC-SHA256）') },
  { value: TriggerAuth.STANDARD_WEBHOOKS, title: 'Standard Webhooks' },
]

export const signatureEncodingItems = (t: (key: string) => string) => [
  { value: SignatureEncoding.HEX, title: t('16進数（hex）') },
  { value: SignatureEncoding.BASE64, title: 'base64' },
]
