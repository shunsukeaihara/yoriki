import type { AxiosResponse } from 'axios'

const createAPI = () => {
  const config = useRuntimeConfig()
  const { $i18n } = useNuxtApp()
  const http = createHttp(config.public.apiEndpoint, () => $i18n.locale.value, {
    // 未ログインならログイン画面へ。ログイン後は元のページへ戻る
    onUnauthorized: async () => {
      const current = useRouter().currentRoute.value
      if (current.path !== '/login') await navigateTo({ path: '/login', query: { next: current.fullPath } })
    },
  })
  // CSV等のファイルを受け取る。エラーの本文（Blob）はJSONとして読み直してから投げる
  const download = async (url: string, params?: object) => {
    try {
      return await http.get<Blob, AxiosResponse<Blob>>(url, { params, responseType: 'blob', timeout: DOWNLOAD_TIMEOUT })
    } catch (error) {
      await parseBlobError(error)
      throw error
    }
  }

  return {
    http,
    // リソースは backend の ViewSet ごとに追加する（docs/frontend-conventions.md §3.2）
    auth: {
      session: {
        // ログイン状態を返し、CSRF の Cookie を受け取る
        get: () => http.get<Session, Session>('app/v1/auth/session/'),
        // パスワードでのログイン（SSO が有効なら基盤管理者だけ）
        create: (data: Login) => http.post<Session, Session>('app/v1/auth/session/', data),
        delete: () => http.delete<undefined, undefined>('app/v1/auth/session/'),
      },
      // ログイン画面に出すログインの方法（SSO の認証基盤と、パスワードの欄を出すか）
      methods: {
        get: () => http.get<AuthMethods, AuthMethods>('app/v1/auth/providers/'),
      },
      // 招待・再設定のリンク。token はリンクの URL のフラグメントにあり、本文で送る
      invitations: {
        verify: (token: string) =>
          http.post<InvitationToken, InvitationToken>('app/v1/auth/invitations/verify/', { token }),
        accept: (data: InvitationAccept) => http.post<Session, Session>('app/v1/auth/invitations/accept/', data),
      },
    },
    account: {
      get: () => http.get<MyUser, MyUser>('app/v1/my/'),
      // 自分が見られる予算の今月の利用額・上限・残額（design.md §9.1）
      budgets: () => http.get<MyBudget[], MyBudget[]>('app/v1/my/budgets/'),
      // 見られる計上先の月の内訳と、自分の利用の内訳、選べる月（design.md §9.7）
      budgetUsage: (month?: string) =>
        http.get<BudgetUsage[], BudgetUsage[]>('app/v1/my/budgets/usage/', { params: { month } }),
      usage: (month?: string) => http.get<MyUsage, MyUsage>('app/v1/my/usage/', { params: { month } }),
      usageMonths: () => http.get<UsageMonths, UsageMonths>('app/v1/my/usage/months/'),
      // 内訳のCSV：計上先の1つ（部門のID、またはシステムの枠なら system）と、自分の利用（design.md §9.7）
      exportBudgetUsage: (budget: string, month?: string) =>
        download('app/v1/my/budgets/usage/export/', { budget, month }),
      exportUsage: (month?: string) => download('app/v1/my/usage/export/', { month }),
    },
    // 会話で選べるモデル設定。選択肢として全件を返す（ページングしない）
    modelProfiles: {
      list: () => http.get<AppModelProfile[], AppModelProfile[]>('app/v1/model_profiles/'),
    },
    conversations: (id?: string) => ({
      ...resource<Conversation, ConversationWrite, ConversationListParams>(http, 'app/v1/conversations', id),
      // アーカイブする（発言するとアーカイブを解除する。design.md §8）
      archive: () => http.post<Conversation, Conversation>(`app/v1/conversations/${id}/archive/`),
      // AppConversationMessageViewSet は list と create だけ
      messages: () => ({
        list: (params?: ListParams) =>
          http.get<Paginated<Message>, Paginated<Message>>(`app/v1/conversations/${id}/messages/`, { params }),
        create: (data: MessageWrite) => http.post<Message, Message>(`app/v1/conversations/${id}/messages/`, data),
      }),
      // 添付と成果物。添付は multipart で送る（メッセージで送るまでは一覧に出ない）
      artifacts: (aid?: string) => ({
        ...readOnlyResource<Artifact, ArtifactListParams>(http, `app/v1/conversations/${id}/artifacts`, aid),
        upload: (file: File) => {
          const form = new FormData()
          form.append('file', file)
          return http.post<Artifact, Artifact>(`app/v1/conversations/${id}/artifacts/`, form, {
            timeout: UPLOAD_TIMEOUT,
          })
        },
        // ブラウザのリンクで開く（ダウンロードとして返る）
        downloadUrl: () => `${config.public.apiEndpoint}app/v1/conversations/${id}/artifacts/${aid}/download/`,
      }),
    }),
    // 本人の個人Connector（サービスごと。design.md §4.9.7）。接続は、返した同意の画面のURLへ画面ごと移る
    personalConnectors: {
      list: () => http.get<PersonalService[], PersonalService[]>('app/v1/personal_connectors/'),
      patch: (service: OAuthServiceEnum, data: PersonalConnectorUpdate) =>
        http.patch<PersonalService, PersonalService>(`app/v1/personal_connectors/${service}/`, data),
      connect: (service: OAuthServiceEnum) =>
        http.post<OAuthAuthorization, OAuthAuthorization>(`app/v1/personal_connectors/${service}/connect/`),
      disconnect: (service: OAuthServiceEnum) =>
        http.post<undefined, undefined>(`app/v1/personal_connectors/${service}/disconnect/`),
    },
    // 会話で使える Connector（入力欄の `@` の候補と、Skill で宣言する Connector の候補）
    connectors: {
      list: (params?: ListParams) =>
        http.get<Paginated<AppConnector>, Paginated<AppConnector>>('app/v1/connectors/', { params }),
      get: (id: string) => http.get<AppConnectorDetail, AppConnectorDetail>(`app/v1/connectors/${id}/`),
    },
    // 本人の画面の通知（通知欄）。中身はタスクの名前と Run の状態だけ
    notifications: {
      list: (params?: NotificationListParams) =>
        http.get<Paginated<AppNotification>, Paginated<AppNotification>>('app/v1/notifications/', { params }),
      unreadCount: () => http.get<NotificationCount, NotificationCount>('app/v1/notifications/unread_count/'),
      read: (id: string) => http.post<AppNotification, AppNotification>(`app/v1/notifications/${id}/read/`),
      readAll: () => http.post<NotificationCount, NotificationCount>('app/v1/notifications/read_all/'),
    },
    // Skill（design.md §3）。中身の編集は Draft で行い、公開すると版になる
    skills: (id?: string) => ({
      ...readOnlyResource<Skill, SkillListParams>(http, 'app/v1/skills', id),
      create: (data: SkillCreate) => http.post<Skill, Skill>('app/v1/skills/', data),
      // 名前だけを変えられる（公開の権限が要る）
      patch: (data: Partial<SkillWrite>) => http.patch<Skill, Skill>(`app/v1/skills/${id}/`, data),
      delete: () => http.delete<undefined, undefined>(`app/v1/skills/${id}/`),
      publish: (data: SkillPublish) => http.post<SkillVersion, SkillVersion>(`app/v1/skills/${id}/publish/`, data),
      rollback: (data: SkillRollback) => http.post<SkillVersion, SkillVersion>(`app/v1/skills/${id}/rollback/`, data),
      suspend: (data: SkillSuspend) => http.post<Skill, Skill>(`app/v1/skills/${id}/suspend/`, data),
      resume: (data: SkillSuspend) => http.post<Skill, Skill>(`app/v1/skills/${id}/resume/`, data),
      // 版は版番号で識別する。一覧は中身を含まない
      versions: (number?: number) => ({
        list: (params?: ListParams) =>
          http.get<Paginated<MinimumSkillVersion>, Paginated<MinimumSkillVersion>>(`app/v1/skills/${id}/versions/`, {
            params,
          }),
        get: () => http.get<SkillVersion, SkillVersion>(`app/v1/skills/${id}/versions/${number}/`),
      }),
      // AppSkillChangeViewSet は list だけ
      changes: () => ({
        list: (params?: ListParams) =>
          http.get<Paginated<SkillChange>, Paginated<SkillChange>>(`app/v1/skills/${id}/changes/`, { params }),
      }),
      // Draft は Skill ごとに1つ（ページングしない）。変更では、編集を始めた時点の revision を送る
      drafts: (draftId?: string) => ({
        list: () => http.get<SkillDraft[], SkillDraft[]>(`app/v1/skills/${id}/drafts/`),
        get: () => http.get<SkillDraft, SkillDraft>(`app/v1/skills/${id}/drafts/${draftId}/`),
        create: (data: SkillDraftOpen) => http.post<SkillDraft, SkillDraft>(`app/v1/skills/${id}/drafts/`, data),
        patch: (data: Partial<SkillDraftWrite>) =>
          http.patch<SkillDraft, SkillDraft>(`app/v1/skills/${id}/drafts/${draftId}/`, data),
        delete: (revision: number) =>
          http.delete<undefined, undefined>(`app/v1/skills/${id}/drafts/${draftId}/`, { params: { revision } }),
        // 資料は key で識別し、ファイルは multipart で送る
        assets: (key?: string) => ({
          create: (data: SkillDraftAssetWrite) =>
            http.post<SkillDraftAsset, SkillDraftAsset>(
              `app/v1/skills/${id}/drafts/${draftId}/assets/`,
              toFormData(data),
              { timeout: UPLOAD_TIMEOUT },
            ),
          patch: (data: SkillDraftAssetUpdate) =>
            http.patch<SkillDraftAsset, SkillDraftAsset>(
              `app/v1/skills/${id}/drafts/${draftId}/assets/${key}/`,
              toFormData(data),
              { timeout: UPLOAD_TIMEOUT },
            ),
          // 検証の条件（CSVの必須列・キー列・型等）を変える。公開の権限が要る
          checks: (data: SkillDraftAssetChecks) =>
            http.put<SkillDraftAsset, SkillDraftAsset>(
              `app/v1/skills/${id}/drafts/${draftId}/assets/${key}/checks/`,
              data,
            ),
          delete: (revision: number) =>
            http.delete<undefined, undefined>(`app/v1/skills/${id}/drafts/${draftId}/assets/${key}/`, {
              params: { revision },
            }),
        }),
      }),
      // 評価ケース（ページングしない）。添付は multipart で送る（design.md §3.7.1）
      evaluationCases: (caseId?: string) => ({
        list: () => http.get<SkillEvaluationCase[], SkillEvaluationCase[]>(`app/v1/skills/${id}/evaluation_cases/`),
        create: (data: SkillEvaluationCaseWrite) =>
          http.post<SkillEvaluationCase, SkillEvaluationCase>(
            `app/v1/skills/${id}/evaluation_cases/`,
            evaluationCaseForm(data),
            { timeout: UPLOAD_TIMEOUT },
          ),
        patch: (data: Partial<SkillEvaluationCaseWrite>) =>
          http.patch<SkillEvaluationCase, SkillEvaluationCase>(
            `app/v1/skills/${id}/evaluation_cases/${caseId}/`,
            evaluationCaseForm(data),
            { timeout: UPLOAD_TIMEOUT },
          ),
        delete: () => http.delete<undefined, undefined>(`app/v1/skills/${id}/evaluation_cases/${caseId}/`),
      }),
      // Draftの評価。一覧は結果を含まない
      evaluations: (evaluationId?: string) => ({
        list: (params?: ListParams) =>
          http.get<Paginated<MinimumSkillEvaluation>, Paginated<MinimumSkillEvaluation>>(
            `app/v1/skills/${id}/evaluations/`,
            { params },
          ),
        get: () => http.get<SkillEvaluation, SkillEvaluation>(`app/v1/skills/${id}/evaluations/${evaluationId}/`),
        create: (data: SkillEvaluationCreate) =>
          http.post<SkillEvaluation, SkillEvaluation>(`app/v1/skills/${id}/evaluations/`, data),
        cancel: () =>
          http.post<SkillEvaluation, SkillEvaluation>(`app/v1/skills/${id}/evaluations/${evaluationId}/cancel/`),
      }),
      // 資料の原本。ブラウザのリンクで開く（ダウンロードとして返る）
      fileUrl: (fileId: string) => `${config.public.apiEndpoint}app/v1/skills/${id}/files/${fileId}/download/`,
    }),
    // タスク（design.md §4.1）。一覧は管理できるものだけ。保存のたびに版が増え、更新では編集を始めた時点の version を送る
    tasks: (id?: string) => ({
      list: (params?: TaskListParams) => http.get<Paginated<Task>, Paginated<Task>>('app/v1/tasks/', { params }),
      get: () => http.get<TaskDetail, TaskDetail>(`app/v1/tasks/${id}/`),
      create: (data: TaskCreate) => http.post<TaskDetail, TaskDetail>('app/v1/tasks/', data),
      patch: (data: TaskUpdate) => http.patch<TaskDetail, TaskDetail>(`app/v1/tasks/${id}/`, data),
      delete: () => http.delete<undefined, undefined>(`app/v1/tasks/${id}/`),
      suspend: () => http.post<TaskDetail, TaskDetail>(`app/v1/tasks/${id}/suspend/`),
      resume: () => http.post<TaskDetail, TaskDetail>(`app/v1/tasks/${id}/resume/`),
      // 手動実行。いつも multipart で送る（taskRunForm()）。version は画面で確かめた版（違えば409）で、入力の項目の
      // 名前と重ならないようクエリで送る。fromRun は再実行の元の実行（design.md §11.9）で、型がファイルの項目に元の実行での
      // パスを入れると、同じファイルを渡す
      run: (version: number, inputs: TaskRunInputs, fromRun?: string) =>
        http.post<Run, Run>(`app/v1/tasks/${id}/run/`, taskRunForm(inputs), {
          timeout: UPLOAD_TIMEOUT,
          params: { version, from_run: fromRun },
        }),
      // 修正チャット（design.md §11.11）でタスクを動かす。conversation を省くと新しい修正チャットを作る（応答のRunの
      // conversation が修正チャット）。手動実行と同じく multipart で送る。clientRequestId は要求ごとに画面が作るIDで、
      // 応答が失われた後の再送では、前に動かしたRunが返る。fromRun は元の実行（実行記録から始める・もう一度動かす）で、
      // 型がファイルの項目に元の実行でのパスを入れると、同じファイルを渡す。項目でないファイル（入口の本文等）も引き継ぐ
      fixChat: (
        version: number,
        clientRequestId: string,
        inputs: TaskRunInputs,
        conversation?: string,
        fromRun?: string,
      ) =>
        http.post<Run, Run>(`app/v1/tasks/${id}/fix_chat/`, taskRunForm(inputs), {
          timeout: UPLOAD_TIMEOUT,
          params: { version, conversation, from_run: fromRun, client_request_id: clientRequestId },
        }),
      // チャットから起動できるかの切り替え（版を作らない）
      chatLaunch: (data: TaskChatLaunch) => http.post<TaskDetail, TaskDetail>(`app/v1/tasks/${id}/chat_launch/`, data),
      // 版は版番号で識別する。1つの版は、中身と、base の版（省くと1つ前の版）からの変更を返す（design.md §11.9）
      revisions: (number?: number) => ({
        list: (params?: ListParams) =>
          http.get<Paginated<TaskRevision>, Paginated<TaskRevision>>(`app/v1/tasks/${id}/revisions/`, { params }),
        get: (base?: number) =>
          http.get<TaskRevisionDetail, TaskRevisionDetail>(`app/v1/tasks/${id}/revisions/${number}/`, {
            params: { base },
          }),
      }),
      // Runの履歴（結果とログを見られるもの）。会話のメッセージは、タスクのRunでは会話のAPIに出ないのでここで読む
      runs: (rid?: string) => ({
        ...readOnlyResource<TaskRun, TaskRunListParams>(http, `app/v1/tasks/${id}/runs`, rid),
        messages: () => ({
          list: (params?: ListParams) =>
            http.get<Paginated<Message>, Paginated<Message>>(`app/v1/tasks/${id}/runs/${rid}/messages/`, { params }),
        }),
        // 停止。チャットから起動した人も、自分が起動したRunを止められる
        cancel: (data: RunCancel) => http.post<TaskRun, TaskRun>(`app/v1/tasks/${id}/runs/${rid}/cancel/`, data),
        // 論理削除（ログを見られる人。動いていれば停止を依頼する。design.md §8）
        delete: () => http.delete<undefined, undefined>(`app/v1/tasks/${id}/runs/${rid}/`),
      }),
      // Runの配信の履歴と送り直し（エージェントは動かし直さない）
      deliveries: (did?: string) => ({
        ...readOnlyResource<Delivery, DeliveryListParams>(http, `app/v1/tasks/${id}/deliveries`, did),
        retry: () => http.post<Delivery, Delivery>(`app/v1/tasks/${id}/deliveries/${did}/retry/`),
      }),
      // タスクの入口（Webhook）。作成と鍵の作り直しの応答にだけ、鍵か、Yorikiが作った署名の秘密（key）が入る
      triggers: (triggerId?: string) => ({
        ...readOnlyResource<TriggerBinding, ListParams>(http, `app/v1/tasks/${id}/triggers`, triggerId),
        create: (data: TriggerBindingWrite) =>
          http.post<TriggerBindingKey, TriggerBindingKey>(`app/v1/tasks/${id}/triggers/`, data),
        patch: (data: Partial<TriggerBindingUpdate>) =>
          http.patch<TriggerBinding, TriggerBinding>(`app/v1/tasks/${id}/triggers/${triggerId}/`, data),
        delete: () => http.delete<undefined, undefined>(`app/v1/tasks/${id}/triggers/${triggerId}/`),
        suspend: () => http.post<TriggerBinding, TriggerBinding>(`app/v1/tasks/${id}/triggers/${triggerId}/suspend/`),
        resume: () => http.post<TriggerBinding, TriggerBinding>(`app/v1/tasks/${id}/triggers/${triggerId}/resume/`),
        // 署名の入口では、送り元が作った秘密を送れる（送らなければYorikiが作り、応答の key で一度だけ返す）
        rotateKey: (data?: { secret?: string }) =>
          http.post<TriggerBindingKey, TriggerBindingKey>(
            `app/v1/tasks/${id}/triggers/${triggerId}/rotate_key/`,
            data ?? {},
          ),
        // スケジュールのcron式から、これから動く時刻を出す（保存しない。triggerId は使わない）
        schedulePreview: (schedule: string) =>
          http.post<SchedulePreview, SchedulePreview>(`app/v1/tasks/${id}/triggers/schedule_preview/`, { schedule }),
        // サンプルのpayloadで取り出しを試す（保存しない）
        preview: (data: TriggerPreviewRequest) =>
          http.post<TriggerPreview, TriggerPreview>(`app/v1/tasks/${id}/triggers/${triggerId}/preview/`, data),
        revisions: (number?: number) =>
          readOnlyResource<TriggerBindingRevision>(
            http,
            `app/v1/tasks/${id}/triggers/${triggerId}/revisions`,
            number?.toString(),
          ),
        receipts: (params?: ListParams) =>
          http.get<Paginated<TriggerReceipt>, Paginated<TriggerReceipt>>(
            `app/v1/tasks/${id}/triggers/${triggerId}/receipts/`,
            { params },
          ),
      }),
      // 編集画面で選ぶ候補（その範囲のタスクに登録できるもの。authorization.md §7.2）
      skillChoices: (params: TaskChoiceParams) =>
        http.get<Paginated<TaskSkillChoice>, Paginated<TaskSkillChoice>>('app/v1/tasks/skill_choices/', { params }),
      connectorChoices: (params: TaskChoiceParams) =>
        http.get<Paginated<AppConnector>, Paginated<AppConnector>>('app/v1/tasks/connector_choices/', { params }),
    }),
    // チャットから起動できるタスク（入力欄の `/` の候補）と起動。起動は手動実行と同じく multipart で送り、起動した会話と
    // 画面で確かめた版はクエリで送る。起動した会話にはRunを指すカードが足される
    launchableTasks: (id?: string) => ({
      list: (params?: ListParams) =>
        http.get<Paginated<LaunchableTask>, Paginated<LaunchableTask>>('app/v1/launchable_tasks/', { params }),
      // clientRequestId は起動ごとに画面が作るID。応答が失われた後の再送では、前に起動したRunが返る
      run: (conversation: string, version: number, clientRequestId: string, inputs: TaskRunInputs) =>
        http.post<TaskRun, TaskRun>(`app/v1/launchable_tasks/${id}/run/`, taskRunForm(inputs), {
          timeout: UPLOAD_TIMEOUT,
          params: { conversation, version, client_request_id: clientRequestId },
        }),
    }),
    // 新しく作る入口・出口・Connectorの接続で選べる種別（使えて、廃止予定でないPluginのAdapter）。全件を返す
    pluginExtensions: {
      list: (type: ExtensionType) =>
        http.get<SelectableExtension[], SelectableExtension[]>('app/v1/plugin_extensions/', { params: { type } }),
    },
    // タスクの編集画面で選ぶ出口の候補（タスクを管理できる範囲の、停止していないもの）
    destinations: {
      list: (params: DestinationChoiceParams) =>
        http.get<Paginated<DestinationChoice>, Paginated<DestinationChoice>>('app/v1/destinations/', { params }),
    },
    // タスクをまたいだ実行の履歴（本番の実行のうち結果を見られるもの。修正チャットのRunは出さない）。1つのRunは
    // tasks(id).runs(rid) で読む
    taskRuns: {
      list: (params?: TaskRunHistoryParams) =>
        http.get<Paginated<TaskRun>, Paginated<TaskRun>>('app/v1/task_runs/', { params }),
    },
    runs: (id?: string) => ({
      ...readOnlyResource<Run, RunListParams>(http, 'app/v1/runs', id),
      cancel: (data: RunCancel) => http.post<Run, Run>(`app/v1/runs/${id}/cancel/`, data),
      // AppRunEventViewSet は list だけ
      events: () => ({
        list: (params?: ListParams) =>
          http.get<Paginated<RunStreamEvent>, Paginated<RunStreamEvent>>(`app/v1/runs/${id}/events/`, { params }),
      }),
      // AppScriptCallViewSet は list だけ
      scriptCalls: () => ({
        list: (params?: ListParams) =>
          http.get<Paginated<ScriptCall>, Paginated<ScriptCall>>(`app/v1/runs/${id}/script_calls/`, { params }),
      }),
      // AppSubagentViewSet は list だけ
      subagents: () => ({
        list: (params?: ListParams) =>
          http.get<Paginated<Subagent>, Paginated<Subagent>>(`app/v1/runs/${id}/subagents/`, { params }),
      }),
      // Runの添付と成果物（タスクのRunのファイルは、会話のAPIではなくここで取得する）
      artifacts: (aid?: string) => ({
        ...readOnlyResource<Artifact, ArtifactListParams>(http, `app/v1/runs/${id}/artifacts`, aid),
        downloadUrl: () => `${config.public.apiEndpoint}app/v1/runs/${id}/artifacts/${aid}/download/`,
      }),
      clarifications: (cid?: string) => ({
        ...readOnlyResource<Clarification, ClarificationListParams>(http, `app/v1/runs/${id}/clarifications`, cid),
        answer: (data: ClarificationAnswer) =>
          http.post<Clarification, Clarification>(`app/v1/runs/${id}/clarifications/${cid}/answer/`, data),
      }),
    }),
    manage: {
      users: (id?: string) => ({
        ...readOnlyResource<ManageUser, ManageUserListParams>(http, 'v1/users', id),
        // 作成の応答にだけ、招待のリンク（invitation）が入る
        create: (data: ManageUserWrite) => http.post<ManageUserCreated, ManageUserCreated>('v1/users/', data),
        patch: (data: Partial<ManageUserUpdate>) => http.patch<ManageUser, ManageUser>(`v1/users/${id}/`, data),
        invitation: () => http.post<InvitationLink, InvitationLink>(`v1/users/${id}/invitation/`),
      }),
      // 部門（部門のSkill・Connector等の所有の単位）と所属
      departments: (id?: string) => ({
        ...resource<Department, DepartmentWrite>(http, 'v1/departments', id),
        members: (memberId?: string) => ({
          ...readOnlyResource<DepartmentMembership, DepartmentMembershipListParams>(
            http,
            `v1/departments/${id}/members`,
            memberId,
          ),
          create: (data: DepartmentMembershipWrite) =>
            http.post<DepartmentMembership, DepartmentMembership>(`v1/departments/${id}/members/`, data),
          // 所属は変更せず、消して作り直す
          delete: () => http.delete<undefined, undefined>(`v1/departments/${id}/members/${memberId}/`),
        }),
      }),
      groups: {
        list: () => http.get<Group[], Group[]>('v1/groups/'),
      },
      // 個人Connectorの連携先（OAuthのアプリ。種類ごとに1つ）
      oauthApps: (id?: string) => ({
        ...resource<OAuthApp, OAuthAppWrite>(http, 'v1/oauth_apps', id),
        // 更新では種類を送れない
        patch: (data: Partial<OAuthAppUpdate>) => http.patch<OAuthApp, OAuthApp>(`v1/oauth_apps/${id}/`, data),
      }),
      ssoProviders: (id?: string) => ({
        ...resource<SSOProvider, SSOProviderWrite>(http, 'v1/sso_providers', id),
        // 更新では種別を送れない
        patch: (data: Partial<SSOProviderUpdate>) =>
          http.patch<SSOProvider, SSOProvider>(`v1/sso_providers/${id}/`, data),
      }),
      llmConnections: (id?: string) => ({
        ...resource<LLMConnection, LLMConnectionWrite, LLMConnectionListParams>(http, 'v1/llm_connections', id),
        // 更新では種別と base URL（接続先）を送れない
        update: (data: LLMConnectionUpdate) =>
          http.put<LLMConnection, LLMConnection>(`v1/llm_connections/${id}/`, data),
        patch: (data: Partial<LLMConnectionUpdate>) =>
          http.patch<LLMConnection, LLMConnection>(`v1/llm_connections/${id}/`, data),
        check: () => http.post<LLMConnectionCheck, LLMConnectionCheck>(`v1/llm_connections/${id}/check/`),
      }),
      modelProfiles: (id?: string) => ({
        ...resource<ModelProfile, ModelProfileWrite, ModelProfileListParams>(http, 'v1/model_profiles', id),
        // 版は版番号で識別する
        versions: (number?: number) =>
          readOnlyResource<ModelProfileVersion>(http, `v1/model_profiles/${id}/versions`, number?.toString()),
      }),
      // 予算の既定の上限（システムの枠の今月の利用額も返す）と、部門ごとの上書き
      budgetSettings: {
        get: () => http.get<BudgetSettings, BudgetSettings>('v1/budgets/settings/'),
        patch: (data: BudgetSettingsWrite) => http.patch<BudgetSettings, BudgetSettings>('v1/budgets/settings/', data),
      },
      // 計上先（部門のID、またはシステムの枠なら system）の月の内訳と、選べる月（design.md §9.7）
      budgetUsage: (budget: string, month?: string) =>
        http.get<BudgetUsage, BudgetUsage>('v1/budgets/usage/', { params: { budget, month } }),
      // 内訳のCSV。計上先が空なら全部門とシステムの枠
      exportBudgetUsage: (budget?: string, month?: string) => download('v1/budgets/usage/export/', { budget, month }),
      budgetMonths: () => http.get<UsageMonths, UsageMonths>('v1/budgets/months/'),
      departmentBudgets: (id?: string) => ({
        list: (params?: ListParams) =>
          http.get<Paginated<DepartmentBudget>, Paginated<DepartmentBudget>>('v1/budgets/departments/', { params }),
        patch: (data: DepartmentBudgetWrite) =>
          http.patch<DepartmentBudget, DepartmentBudget>(`v1/budgets/departments/${id}/`, data),
      }),
      // 基盤の設定（ワークスペースの保存期限）
      platformSettings: {
        get: () => http.get<PlatformSettings, PlatformSettings>('v1/platform_settings/'),
        patch: (data: PlatformSettingsWrite) =>
          http.patch<PlatformSettings, PlatformSettings>('v1/platform_settings/', data),
      },
      pythonPackages: (id?: string) =>
        resource<PythonPackage, PythonPackageWrite, PythonPackageListParams>(http, 'v1/python_packages', id),
      // Plugin。行は配備されているコードから作られ、変えられるのは有効か（enabled）だけ
      plugins: (id?: string) => ({
        ...readOnlyResource<PluginInfo, PluginListParams>(http, 'v1/plugins', id),
        patch: (data: PluginUpdate) => http.patch<PluginInfo, PluginInfo>(`v1/plugins/${id}/`, data),
      }),
      // Workerの一覧と、全体・1台ごとのdrainと解除（deployment.md §6）
      workers: (id?: string) => ({
        ...readOnlyResource<WorkerInfo, ListParams>(http, 'v1/workers', id),
        drain: () => http.post<WorkerInfo, WorkerInfo>(`v1/workers/${id}/drain/`),
        resume: () => http.delete<WorkerInfo, WorkerInfo>(`v1/workers/${id}/drain/`),
      }),
      workerDrain: {
        get: () => http.get<WorkerDrainState, WorkerDrainState>('v1/workers/drain/'),
        start: () => http.post<WorkerDrainState, WorkerDrainState>('v1/workers/drain/'),
        stop: () => http.delete<WorkerDrainState, WorkerDrainState>('v1/workers/drain/'),
      },
      runtimeProfiles: (id?: string) => ({
        ...resource<RuntimeProfile, RuntimeProfileWrite, RuntimeProfileListParams>(http, 'v1/runtime_profiles', id),
        makeDefault: () => http.post<RuntimeProfile, RuntimeProfile>(`v1/runtime_profiles/${id}/make_default/`),
        versions: (number?: number) =>
          readOnlyResource<RuntimeProfileVersion>(http, `v1/runtime_profiles/${id}/versions`, number?.toString()),
      }),
      // 社内DBの接続先と資格情報。確認と表の一覧は接続先のDBにつなぐので、接続のタイムアウトまで待つ（waitSeconds）
      databaseConnections: (id?: string) => ({
        ...resource<DatabaseConnection, DatabaseConnectionWrite, DatabaseConnectionListParams>(
          http,
          'v1/database_connections',
          id,
        ),
        // 更新では種別を送れない
        update: (data: DatabaseConnectionUpdate) =>
          http.put<DatabaseConnection, DatabaseConnection>(`v1/database_connections/${id}/`, data),
        patch: (data: Partial<DatabaseConnectionUpdate>) =>
          http.patch<DatabaseConnection, DatabaseConnection>(`v1/database_connections/${id}/`, data),
        check: (waitSeconds: number) =>
          http.post<ConnectorCheck, ConnectorCheck>(`v1/database_connections/${id}/check/`, null, waitFor(waitSeconds)),
        // 接続先のアカウントが読める表・ビューの一覧（Connectorで公開する表を選ぶ）
        tables: (waitSeconds: number) =>
          http.get<ConnectorTables, ConnectorTables>(`v1/database_connections/${id}/tables/`, waitFor(waitSeconds)),
      }),
      // 出口（Webhook・Zapier・画面の通知・Slackのチャネル）。作成と署名の鍵の作り直しの応答にだけ、署名の鍵が入る
      destinations: (id?: string) => ({
        ...readOnlyResource<Destination, DestinationListParams>(http, 'v1/destinations', id),
        create: (data: DestinationWrite) => http.post<DestinationSecret, DestinationSecret>('v1/destinations/', data),
        // 更新では種類・範囲・部門を送れない
        patch: (data: Partial<DestinationUpdate>) =>
          http.patch<Destination, Destination>(`v1/destinations/${id}/`, data),
        delete: () => http.delete<undefined, undefined>(`v1/destinations/${id}/`),
        suspend: () => http.post<Destination, Destination>(`v1/destinations/${id}/suspend/`),
        resume: () => http.post<Destination, Destination>(`v1/destinations/${id}/resume/`),
        rotateSecret: () => http.post<DestinationSecret, DestinationSecret>(`v1/destinations/${id}/rotate_secret/`),
        // 作成と一覧の絞り込みで選ぶ部門（所属を問わず有効なすべて）
        departments: (params?: ListParams) =>
          http.get<Paginated<MinimumDepartment>, Paginated<MinimumDepartment>>('v1/destinations/departments/', {
            params,
          }),
        revisions: (number?: number) =>
          readOnlyResource<DestinationRevision>(http, `v1/destinations/${id}/revisions`, number?.toString()),
      }),
      // 連携の接続（Slackのアプリ等）。資格情報（bot token・signing secret）は書くだけで返らない
      channelConnections: (id?: string) => ({
        ...resource<ChannelConnection, ChannelConnectionWrite, ChannelConnectionListParams>(
          http,
          'v1/channel_connections',
          id,
        ),
        // 更新では種類を送れない。資格情報は送ったものだけを変える
        update: (data: ChannelConnectionUpdate) =>
          http.put<ChannelConnection, ChannelConnection>(`v1/channel_connections/${id}/`, data),
        patch: (data: Partial<ChannelConnectionUpdate>) =>
          http.patch<ChannelConnection, ChannelConnection>(`v1/channel_connections/${id}/`, data),
        suspend: () => http.post<ChannelConnection, ChannelConnection>(`v1/channel_connections/${id}/suspend/`),
        resume: () => http.post<ChannelConnection, ChannelConnection>(`v1/channel_connections/${id}/resume/`),
        // チャットツールから取るチャネルの一覧（capability list_channels の種類だけ）
        channels: () => http.get<ChannelList, ChannelList>(`v1/channel_connections/${id}/channels/`),
      }),
      // 発行済みの入口（Webhook）の一覧（見るだけ。入口はタスクの画面で作る。authorization.md §5.5）
      triggerBindings: () => ({
        list: (params?: TriggerBindingListParams) =>
          http.get<Paginated<TriggerBindingListItem>, Paginated<TriggerBindingListItem>>('v1/trigger_bindings/', {
            params,
          }),
      }),
      // 監査ログ（見るだけ。所属・持ち主で絞らず全件。design.md §8）
      auditLogs: () => ({
        list: (params?: AuditLogListParams) =>
          http.get<Paginated<AuditLog>, Paginated<AuditLog>>('v1/audit_logs/', { params }),
        // 絞り込みの選択肢：対象の種類（auditlogに登録したModel）と操作した人（無効にしたユーザーも含む）
        contentTypes: () => http.get<AuditLogContentType[], AuditLogContentType[]>('v1/audit_logs/content_types/'),
        actors: (params?: ListParams & { search?: string }) =>
          http.get<Paginated<MinimumUser>, Paginated<MinimumUser>>('v1/audit_logs/actors/', { params }),
        // 一覧と同じ絞り込みの結果のCSV（上限を超えると400。design.md §8）
        export: (params?: AuditLogListParams) => download('v1/audit_logs/export/', params),
      }),
      connectors: (id?: string) => ({
        ...resource<Connector, ConnectorWrite, ConnectorListParams>(http, 'v1/connectors', id),
        // 更新では使うDB接続を送れない
        update: (data: ConnectorUpdate) => http.put<Connector, Connector>(`v1/connectors/${id}/`, data),
        patch: (data: Partial<ConnectorUpdate>) => http.patch<Connector, Connector>(`v1/connectors/${id}/`, data),
        // 作成と一覧の絞り込みで選ぶ接続先と部門（部門は所属を問わず有効なすべて）。接続先・部門の管理の権限がなくても選べる
        connections: (params?: ListParams) =>
          http.get<Paginated<MinimumDatabaseConnection>, Paginated<MinimumDatabaseConnection>>(
            'v1/connectors/connections/',
            { params },
          ),
        departments: (params?: ListParams) =>
          http.get<Paginated<MinimumDepartment>, Paginated<MinimumDepartment>>('v1/connectors/departments/', {
            params,
          }),
        // 公開する表を選ぶための、使う接続先の表・ビューの一覧
        tables: (waitSeconds: number) =>
          http.get<ConnectorTables, ConnectorTables>(`v1/connectors/${id}/tables/`, waitFor(waitSeconds)),
        // 公開している表・ビューの説明（エージェントに見せる内容）と試し実行。接続先のDBにつなぐので、
        // 接続と実行のタイムアウト（waitSeconds。connectorWaitSeconds()）まで待つ
        describe: (waitSeconds: number) =>
          http.get<ConnectorTables, ConnectorTables>(`v1/connectors/${id}/describe/`, waitFor(waitSeconds)),
        query: (data: ConnectorQuery, waitSeconds: number) =>
          http.post<ConnectorQueryResult, ConnectorQueryResult>(
            `v1/connectors/${id}/query/`,
            data,
            waitFor(waitSeconds),
          ),
        versions: (number?: number) =>
          readOnlyResource<ConnectorVersion>(http, `v1/connectors/${id}/versions`, number?.toString()),
      }),
    },
  }
}

/** サーバーが外へつなぐ要求の待ち時間。サーバー側のタイムアウトより少し長く待ち、通常のタイムアウトより短くしない */
const waitFor = (seconds: number) => ({ timeout: Math.max(API_TIMEOUT, (seconds + 15) * 1000) })

/** multipart で送る本文。null・undefined の項目は送らない（キーは snake_case に変換されないので、1語の項目だけに使う） */
const toFormData = (data: Record<string, string | number | Blob | null | undefined>) => {
  const form = new FormData()
  for (const [key, value] of Object.entries(data)) {
    if (value === null || value === undefined) continue
    form.append(key, value instanceof Blob ? value : String(value))
  }
  return form
}

/**
 * タスクの手動実行・チャットからの起動の multipart の本文。inputs はJSONの文字列にする（項目の名前のキーを変換しない
 * ため）。型がファイルの項目は、項目の名前のフィールドでファイルを付ける。空の値は送らない
 */
const taskRunForm = (inputs: TaskRunInputs) => {
  const form = new FormData()
  const values: Record<string, unknown> = {}
  for (const [name, value] of Object.entries(inputs)) {
    if (value instanceof File) form.append(name, value)
    else if (value !== null && value !== '') values[name] = value
  }
  form.append('inputs', JSON.stringify(values))
  return form
}

/** 評価ケースの multipart の本文（キーは snake_case）。省いた項目は送らない（部分更新） */
const evaluationCaseForm = (data: Partial<SkillEvaluationCaseWrite>) => {
  const form = new FormData()
  const text: [string, string | undefined][] = [
    ['name', data.name],
    ['prompt', data.prompt],
    ['criteria', data.criteria],
  ]
  for (const [key, value] of text) if (value !== undefined) form.append(key, value)
  if (data.required !== undefined) form.append('required', String(data.required))
  if (data.expectedResult !== undefined) form.append('expected_result', JSON.stringify(data.expectedResult))
  for (const file of data.addFiles ?? []) form.append('add_files', file)
  for (const fileId of data.removeFiles ?? []) form.append('remove_files', fileId)
  return form
}

let api: ReturnType<typeof createAPI> | null = null

export const useAPI = () => (api ??= createAPI())
