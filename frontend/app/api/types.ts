import type { CamelCasedPropertiesDeep } from 'type-fest'
import type { ListParams } from './resource'
import type { components } from './schema'

// API の型は schema.yaml（drf-spectacular）から生成する（docs/frontend-conventions.md §3.3）
type Schemas = components['schemas']
type Api<K extends keyof Schemas> = CamelCasedPropertiesDeep<Schemas[K]>

export type MyUser = Api<'MyUser'>
export type Session = Api<'Session'>
export type AuthProvider = Api<'AuthProvider'>

export type ProviderKindEnum = Schemas['ProviderKindEnum']
export type LLMConnection = Api<'LLMConnection'>
export type LLMConnectionWrite = Api<'LLMConnectionRequest'>
export type LLMConnectionUpdate = Api<'LLMConnectionUpdateRequest'>
export type LLMConnectionCheck = Api<'LLMConnectionCheck'>
export type MinimumLLMConnection = Api<'MinimumLLMConnection'>
export type ModelProfile = Api<'ModelProfile'>
export type ModelProfileWrite = Api<'ModelProfileRequest'>
export type ModelProfileVersion = Api<'ModelProfileVersion'>
export type RuntimeProfile = Api<'RuntimeProfile'>
export type RuntimeProfileWrite = Api<'RuntimeProfileRequest'>
export type RuntimeProfileVersion = Api<'RuntimeProfileVersion'>

// 予算（design.md §9.1）。金額は米ドルの10進数の文字列
export type BudgetStatus = Api<'BudgetStatus'>
export type BudgetSettings = Api<'BudgetSettings'>
export type BudgetSettingsWrite = Api<'PatchedBudgetSettingsRequest'>
export type DepartmentBudget = Api<'DepartmentBudget'>
export type DepartmentBudgetWrite = Api<'PatchedDepartmentBudgetRequest'>
export type MyBudget = Api<'MyBudget'>
export type BudgetUsage = Api<'BudgetUsage'>
export type MyUsage = Api<'MyUsage'>
export type UsageMonths = Api<'UsageMonths'>
export type BudgetAlert = Api<'BudgetAlert'>
export type BudgetAlertKindEnum = Schemas['BudgetAlertKindEnum']
export type UsageCategoryEnum = Schemas['UsageCategoryEnum']
export type PlatformSettings = Api<'PlatformSettings'>
export type PythonPackage = Api<'PythonPackage'>
export type PythonPackageWrite = Api<'PythonPackageRequest'>
export type PlatformSettingsWrite = Api<'PatchedPlatformSettingsRequest'>

// 一覧の検索条件（バックエンドの FilterSet と合わせる）
export type LLMConnectionListParams = ListParams & { name?: string; kind?: ProviderKindEnum; isActive?: boolean }
export type ModelProfileListParams = ListParams & { name?: string; connection?: string; isActive?: boolean }
export type RuntimeProfileListParams = ListParams & { name?: string; isActive?: boolean }
export type PythonPackageListParams = ListParams & { name?: string; isActive?: boolean }

// Plugin（基盤管理者。design.md §3.11.1）と、新しく作る入口・出口・Connectorの接続で選べる種別（PluginのAdapter）
export type PluginInfo = Api<'Plugin'>
export type PluginExtension = Api<'PluginExtension'>
export type PluginUpdate = Api<'PatchedPluginRequest'>
export type PluginListParams = ListParams & {
  search?: string
  builtin?: boolean
  enabled?: boolean
  deployed?: boolean
}
export type SelectableExtension = Api<'SelectableExtension'>

// Workerの一覧と、全体・1台ごとのdrain（基盤管理者。deployment.md §6）
export type WorkerInfo = Api<'Worker'>
export type WorkerDrainState = Api<'WorkerDrain'>
export type ExtensionType = 'trigger' | 'notification' | 'storage' | 'connector' | 'channel'

export type TlsEnum = Schemas['TlsEnum']
export type DatabaseConnection = Api<'DatabaseConnection'>
export type DatabaseConnectionWrite = Api<'DatabaseConnectionRequest'>
export type DatabaseConnectionUpdate = Api<'DatabaseConnectionUpdateRequest'>
export type MinimumDatabaseConnection = Api<'MinimumDatabaseConnection'>
export type Connector = Api<'Connector'>
export type ConnectorWrite = Api<'ConnectorRequest'>
export type ConnectorUpdate = Api<'ConnectorUpdateRequest'>
export type ConnectorTableEntry = Api<'ConnectorTableEntry'>
export type ConnectorCheck = Api<'ConnectorCheck'>
export type ConnectorTable = Api<'ConnectorTable'>
export type ConnectorTables = Api<'ConnectorTables'>
export type ConnectorQuery = Api<'ConnectorQueryRequest'>
export type ConnectorQueryResult = Api<'ConnectorQueryResult'>
export type ConnectorVersion = Api<'ConnectorVersion'>
// 会話で使えるConnector（入力欄の `@` の候補）
export type AppConnector = Api<'AppConnector'>
// 使えるConnectorの詳細（Skillで使う表を宣言するときの候補）
export type AppConnectorDetail = Api<'AppConnectorDetail'>
export type DatabaseConnectionListParams = ListParams & { name?: string; extension?: string; isActive?: boolean }
export type ConnectorScopeEnum = Schemas['ConnectorScopeEnum']
export type ConnectorListParams = ListParams & {
  name?: string
  connection?: string
  extension?: string
  isActive?: boolean
  isSensitive?: boolean
  scope?: ConnectorScopeEnum
  department?: string
}

// 個人Connector（design.md §4.9.7）。連携先は基盤の管理、個人Connectorは本人が接続する
export type OAuthServiceEnum = Schemas['OAuthServiceEnum']
export type OAuthTokenStatusEnum = Schemas['OAuthTokenStatusEnum']
export type OAuthApp = Api<'OAuthApp'>
export type OAuthAppWrite = Api<'OAuthAppRequest'>
export type OAuthAppUpdate = Api<'OAuthAppUpdateRequest'>
export type PersonalService = Api<'PersonalService'>
export type PersonalConnectorUpdate = Api<'PatchedPersonalConnectorUpdateRequest'>
export type OAuthAuthorization = Api<'OAuthAuthorization'>

export type SSOProviderKindEnum = Schemas['SSOProviderKindEnum']
export type SSOProvider = Api<'SSOProvider'>
export type SSOProviderWrite = Api<'SSOProviderRequest'>
export type SSOProviderUpdate = Api<'SSOProviderUpdateRequest'>

export type AuthMethods = Api<'AuthMethods'>
export type Login = Api<'LoginRequest'>
export type InvitationToken = Api<'InvitationToken'>
export type InvitationAccept = Api<'InvitationAcceptRequest'>
export type InvitationLink = Api<'InvitationLink'>
export type ManageUser = Api<'ManageUser'>
export type ManageUserCreated = Api<'ManageUserCreate'>
export type ManageUserWrite = Api<'ManageUserCreateRequest'>
export type ManageUserUpdate = Api<'ManageUserUpdateRequest'>
export type Group = Api<'Group'>

export type ManageUserListParams = ListParams & { isActive?: boolean; group?: string }

export type MyDepartment = Api<'MyDepartment'>
export type Department = Api<'Department'>
export type MinimumDepartment = Api<'MinimumDepartment'>
export type DepartmentWrite = Api<'DepartmentRequest'>
export type DepartmentMembership = Api<'DepartmentMembership'>
export type DepartmentMembershipWrite = Api<'DepartmentMembershipRequest'>
export type DepartmentMembershipListParams = ListParams & { q?: string }

export type SkillScopeEnum = Schemas['SkillScopeEnum']
export type SkillAssetRoleEnum = Schemas['SkillAssetRoleEnum']
export type SkillRequirementEnum = Schemas['SkillRequirementEnum']
export type SkillChangeKindEnum = Schemas['SkillChangeKindEnum']
export type ToolName = Schemas['ToolsEnum']
export type Skill = Api<'Skill'>
export type SkillCreate = Api<'SkillCreateRequest'>
export type SkillWrite = Api<'SkillRequest'>
export type SkillVersion = Api<'SkillVersion'>
export type MinimumSkillVersion = Api<'MinimumSkillVersion'>
export type SkillAsset = Api<'SkillAsset'>
export type SkillChange = Api<'SkillChange'>
export type SkillPublish = Api<'SkillPublishRequest'>
export type SkillRollback = Api<'SkillRollbackRequest'>
export type SkillSuspend = Api<'SkillSuspendRequest'>
export type SkillDraft = Api<'SkillDraft'>
// Skillが宣言するConnectorと操作・表（design.md §4.9.1）
export type ConnectorDeclaration = Api<'ConnectorDeclaration'>
export type DeclaredConnector = Api<'DeclaredConnector'>
export type SkillDraftWrite = Api<'SkillDraftRequest'>
export type SkillDraftOpen = Api<'SkillDraftOpenRequest'>
export type SkillDraftAsset = Api<'SkillDraftAsset'>
export type ResourceVersion = Api<'ResourceVersion'>
export type AssetChecks = Api<'AssetChecks'>
export type AssetValidation = Api<'AssetValidation'>
export type AssetDiff = Api<'AssetDiff'>
export type AssetDiffCount = Api<'AssetDiffCount'>
export type SkillDraftAssetChecks = Api<'SkillDraftAssetChecksRequest'>
export type CsvEncodingEnum = Schemas['CsvEncodingEnum']
export type CsvDelimiterEnum = Schemas['CsvDelimiterEnum']
export type CsvColumnTypeEnum = Schemas['CsvColumnTypeEnum']
// 資料は multipart で送るので、file は File にする（生成した型は binary の string）
export type SkillDraftAssetWrite = Omit<Api<'SkillDraftAssetRequest'>, 'file'> & { file: File }
export type SkillDraftAssetUpdate = Omit<Api<'SkillDraftAssetUpdateRequest'>, 'file'> & { file?: File | null }
export type EvaluationStatusEnum = Schemas['EvaluationStatusEnum']
export type EvaluationVerdictEnum = Schemas['EvaluationVerdictEnum']
export type SkillEvaluationCase = Api<'SkillEvaluationCase'>
// 評価ケースは multipart で送る（添付のファイル）。expectedResult はJSONの値
export type SkillEvaluationCaseWrite = Omit<Api<'SkillEvaluationCaseRequest'>, 'addFiles' | 'expectedResult'> & {
  expectedResult?: unknown
  addFiles?: File[]
}
export type SkillEvaluation = Api<'SkillEvaluation'>
export type MinimumSkillEvaluation = Api<'MinimumSkillEvaluation'>
export type SkillEvaluationResult = Api<'SkillEvaluationResult'>
export type SkillEvaluationCreate = Api<'SkillEvaluationCreateRequest'>
export type EvaluationCheck = Api<'EvaluationCheck'>
export type SkillListParams = ListParams & {
  name?: string
  scope?: SkillScopeEnum
  department?: string
  suspended?: boolean
  published?: boolean
  editable?: boolean
}

export type AppModelProfile = Api<'AppModelProfile'>
export type Conversation = Api<'Conversation'>
export type ConversationWrite = Api<'ConversationRequest'>
export type Message = Api<'Message'>
export type MessageWrite = Api<'MessageRequest'>
export type MessageRoleEnum = Schemas['MessageRoleEnum']
export type InstructionKindEnum = Schemas['InstructionKindEnum']
export type InstructionStateEnum = Schemas['InstructionStateEnum']
export type Artifact = Api<'Artifact'>
export type ArtifactKindEnum = Schemas['ArtifactKindEnum']

export type RunStatusEnum = Schemas['RunStatusEnum']
export type RunEventKindEnum = Schemas['RunEventKindEnum']
export type Run = Api<'Run'>
export type RunKindEnum = Schemas['RunKindEnum']
export type RunSkillChange = Api<'RunSkillChange'>
export type RunTaskChange = Api<'RunTaskChange'>
export type Todo = Api<'Todo'>
export type RunCancel = Api<'RunCancelRequest'>
// モデル名が ClarificationRequest なので、これは出力用の型（入力用は ClarificationAnswerRequest）
export type Clarification = Api<'ClarificationRequest'>
export type ClarificationKindEnum = Schemas['ClarificationKindEnum']
export type ClarificationStatusEnum = Schemas['ClarificationStatusEnum']
export type ClarificationAnswer = Api<'ClarificationAnswerRequest'>
export type ClarificationAnswerItem = Api<'ClarificationAnswerItemRequest'>
// Skill のスクリプトからの Connector の呼出し（作業の記録で、そのときの shell・job_output の下に出す）
export type ScriptCall = Api<'ScriptCall'>
// サブエージェントの状態（作業の記録で、起動した subagent の呼出しの下に出す）
export type Subagent = Api<'Subagent'>
export type SubagentStatusEnum = Schemas['SubagentStatusEnum']
export type ToolStatusEnum = Schemas['ToolStatusEnum']

// SSE のイベント（realtime.md §3）。type で判別できる union 型
export type RunStreamEvent = Api<'RunStreamEvent'>
export type RunMessageEvent = Api<'RunMessageEvent'>
export type UserStreamEvent = Api<'UserStreamEvent'>

// 画面の通知（通知欄）
// ブラウザの Notification と名前が重なるので App を付ける
export type AppNotification = Api<'Notification'>
export type NotificationEventTypeEnum = Schemas['NotificationEventTypeEnum']
export type NotificationCount = Api<'NotificationCount'>
export type NotifyEventEnum = Schemas['NotifyEventEnum']
// 配信のイベント（結果の通知に加えて、対話の出口への質問と回答の受付。design.md §4.7）
export type DeliveryEventTypeEnum = Schemas['DeliveryEventTypeEnum']
export type NotificationListParams = ListParams & { unread?: boolean }

// タスク（design.md §4.1、authorization.md §5.3）。中身は今の版の値を平らに持ち、保存のたびに版が増える
export type TaskInputTypeEnum = Schemas['TaskInputTypeEnum']
export type NotifyContentEnum = Schemas['NotifyContentEnum']
export type Task = Api<'TaskDefinition'>
export type TaskDetail = Api<'TaskDefinitionDetail'>
export type TaskCreate = Api<'TaskDefinitionRequest'>
export type TaskUpdate = Api<'TaskDefinitionUpdateRequest'>
export type TaskRevision = Api<'TaskDefinitionRevision'>
export type TaskRevisionDetail = Api<'TaskDefinitionRevisionDetail'>
export type TaskRevisionChange = Api<'TaskRevisionChange'>
export type TaskRevisionFieldEnum = Schemas['TaskRevisionFieldEnum']
export type TaskInput = Api<'TaskInput'>
export type TaskSkill = Api<'TaskSkill'>
export type TaskReference = Api<'TaskReference'>
export type TaskSkillChoice = Api<'TaskSkillChoice'>
export type DestinationChoice = Api<'DestinationChoice'>
export type TaskChatLaunch = Api<'TaskChatLaunchRequest'>
// チャットから起動できるタスク（名前・説明・入力の項目だけ）と、会話のカードに出す起動したRun（authorization.md §7.1）
export type LaunchableTask = Api<'LaunchableTask'>
export type LaunchedTaskRun = Api<'LaunchedTaskRun'>
// 手動実行の入力の値。キーは項目の名前（変換しない）。型がファイルの項目は File か、修正チャットで引き継ぐ元の実行の
// ファイルのパス（文字）
export type TaskRunInputs = Record<string, string | number | boolean | File | null>
export type TaskListParams = ListParams & {
  name?: string
  scope?: SkillScopeEnum
  department?: string
  suspended?: boolean
}
// 編集画面の候補（Skill・Connector・出口）を求める範囲
export type TaskChoiceParams = ListParams & { scope: SkillScopeEnum; department?: string | null }
// 出口の候補。channel が true なら対話の出口（Slack等のチャネル）だけ、false なら結果の通知の出口だけ
export type DestinationChoiceParams = TaskChoiceParams & { channel?: boolean }
export type TaskRunListParams = ListParams & { status?: RunStatusEnum; launch?: RunLaunchEnum }
// タスクの名前は受付時のもの（部分一致）
export type TaskRunHistoryParams = TaskRunListParams & { taskName?: string }
// タスクのRun（起動のしかた、受付時の版と入力、配信の状態を足したもの）と、配信の履歴（タスクを管理できる人）
export type RunLaunchEnum = Schemas['RunLaunchEnum']
export type RunTriggerEnum = Schemas['RunTriggerEnum']
export type TaskRun = Api<'TaskRun'>
export type TaskRunReceipt = Api<'TaskRunReceipt'>
export type TaskRunDeliveryState = Api<'TaskRunDeliveryState'>
export type DeliveryStatusEnum = Schemas['DeliveryStatusEnum']
export type Delivery = Api<'Delivery'>
export type DeliveryAttempt = Api<'DeliveryAttempt'>
export type DeliveryListParams = ListParams & { run?: string; status?: DeliveryStatusEnum }

// 出口（Destination。連携の管理者）と入口（TriggerBinding。タスクを管理できる人）。authorization.md §5.5。中身は今の版の値を平らに持つ
export type Destination = Api<'Destination'>
// 作成と署名の鍵の作り直しの応答。署名の鍵はこのときだけ返る
export type DestinationSecret = Api<'DestinationSecret'>
export type DestinationWrite = Api<'DestinationRequest'>
export type DestinationUpdate = Api<'DestinationUpdateRequest'>
export type DestinationRevision = Api<'DestinationRevision'>
export type DestinationListParams = ListParams & {
  // 名前の一部（DRFの検索）
  search?: string
  extension?: string
  scope?: ConnectorScopeEnum
  department?: string
  suspended?: boolean
}
// 連携の接続（Slackのアプリ等。連携の管理者。design.md §4.6）。資格情報は書くだけで返らない
export type ChannelConnection = Api<'ChannelConnection'>
export type ChannelListenerStatus = Api<'ChannelListenerStatus'>
export type ChannelConnectionWrite = Api<'ChannelConnectionRequest'>
export type ChannelConnectionUpdate = Api<'ChannelConnectionUpdateRequest'>
// 対話の出口の登録で選ぶチャネル（チャットツールから取った一覧。unavailable が空でないものは選べない）
export type ChannelList = Api<'ChannelList'>
export type ChannelChoice = Api<'ChannelChoice'>
export type ChannelConnectionListParams = ListParams & { search?: string; extension?: string; suspended?: boolean }
export type TriggerBinding = Api<'TriggerBinding'>
export type TriggerBindingListItem = Api<'TriggerBindingList'>
export type MinimumUser = Api<'MinimumUser'>
// 作成と鍵の作り直しの応答。鍵はこのときだけ返る
export type TriggerBindingKey = Api<'TriggerBindingKey'>
export type TriggerBindingWrite = Api<'TriggerBindingRequest'>
export type TriggerBindingUpdate = Api<'TriggerBindingUpdateRequest'>
export type TriggerBindingRevision = Api<'TriggerBindingRevision'>
export type TriggerInput = Api<'TriggerInput'>
export type TriggerReceipt = Api<'TriggerReceipt'>
export type TriggerPreview = Api<'TriggerPreview'>
export type TriggerPreviewOutcomeEnum = Schemas['TriggerPreviewOutcomeEnum']
export type TriggerPreviewRequest = Api<'TriggerPreviewRequest'>
export type TriggerBindingListParams = ListParams & {
  search?: string
  suspended?: boolean
  keyNeedsRotation?: boolean
}
export type TriggerAuthEnum = Schemas['TriggerAuthEnum']
export type SignatureEncodingEnum = Schemas['SignatureEncodingEnum']
export type TriggerTaskInput = Api<'TriggerTaskInput'>
export type TriggerExtensionEnum = Schemas['TriggerExtensionEnum']
// スケジュールの入口のcron式から、これから動く時刻を出す（保存しない）
export type SchedulePreview = Api<'SchedulePreview'>
// 監査ログ（見るだけ。auditlog.view_logentry を持つ人。design.md §8）
export type AuditLog = Api<'AuditLog'>
export type AuditLogChange = Api<'AuditLogChange'>
export type AuditLogActionEnum = Schemas['AuditLogActionEnum']
export type AuditLogContentType = Api<'AuditLogContentType'>
// content_type：'<app_label>.<model>'、object_pk：記録に残った対象のID（完全に一致）、action：作成・変更・削除、
// actor：ユーザーのIDか 'system'（操作した人のない記録）、日付は 'YYYY-MM-DD'（両端を含む）
export type AuditLogListParams = ListParams & {
  contentType?: string
  objectPk?: string
  action?: Exclude<AuditLogActionEnum, 'access'>
  actor?: string
  timestampFrom?: string | null
  timestampTo?: string | null
}

// archived：trueならアーカイブした会話だけ（既定はアーカイブしていない会話）
export type ConversationListParams = ListParams & { archived?: boolean }
export type ArtifactListParams = ListParams & { kind?: ArtifactKindEnum }
export type RunListParams = ListParams & { status?: RunStatusEnum; conversation?: string }
export type ClarificationListParams = ListParams & { status?: ClarificationStatusEnum }
export type ToolCallInfo = Api<'ToolCallInfo'>
export type ToolResultInfo = Api<'ToolResultInfo'>
