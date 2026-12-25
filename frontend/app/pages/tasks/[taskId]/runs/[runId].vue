<script setup lang="ts">
/**
 * タスクの Run（design.md §11.9「自動実行の履歴」）。起動のしかたと起動元、受付時の版と入力、処理の状態、作業の記録と
 * 応答（会話の表示を読むだけで使う）、業務結果、添付と成果物、通知の配信の状態を出す。見られるのは Run の結果とログを
 * 見られる人（タスクを管理できる人。authorization.md §7.1）。「処理完了・通知失敗」でも結果は残り、「通知を再試行」は
 * 保存した内容を送り直すだけで、処理はやり直さない。終わった本番の実行は「再実行」から、入力を確かめて直し、タスクの
 * 今の版で新しい実行を始める（ログを見られて、今のタスクを手動実行できる人。design.md §11.9）。失敗した・出力がおかしかった実行は、
 * 「修正チャットで直す」から、この実行の入力（ファイルと入口の本文も同じもの）で修正チャットを始めて直す（ログを見られて、
 * 今のタスクも管理できる人。design.md §11.11）。
 * ログを見られる人は、この実行を削除できる（論理削除。動いていれば停止を依頼する。消した実行は誰にも見せず、まだ送って
 * いない通知も送らない。修正チャットの中の実行は、修正チャットの削除で消す。design.md §8）。
 *
 * チャットから起動した人は、結果（状態・自分の入力・応答・業務結果・成果物）だけを見る（`canViewLogs` が偽）。最初の
 * 依頼（タスクの依頼文から作る）、作業の記録、配信、Runのストリームはログなので出さない。
 *
 * 対話の出口（Slackのチャネル）のあるタスクの Run では、エージェントからの確認（質問）と回答の欄も出し、Slackの
 * スレッドと同じくこの画面からも答えられる（チャットから起動した人にも出す。design.md §4.7）
 */
import TaskRunClarifications from '~/components/task/TaskRunClarifications.vue'
import TaskRunDeliveries from '~/components/task/TaskRunDeliveries.vue'

const route = useRoute()
const api = useAPI()
const toast = useToast()
const confirm = useConfirmDialog()
const { t } = useI18n()
const taskId = route.params.taskId as string
const runId = route.params.runId as string

// タスクの定義は読まない（タスクを移した・消した後も、Runの結果を見られる人は開ける。authorization.md §7.1）
const {
  data: run,
  error: runError,
  refresh: refreshRun,
} = await useAsyncData(`task-${taskId}-run-${runId}`, () => api.tasks(taskId).runs(runId).get())
if (runError.value) throw createError(runError.value)

const messages = useMessages((params) => api.tasks(taskId).runs(runId).messages().list(params))
const {
  items: files,
  loading: filesLoading,
  fetchAll: fetchFiles,
} = useFetchAll(() => api.runs(runId).artifacts().list({ pageSize: 200 }))
await Promise.all([messages.refresh(), fetchFiles()])

const deliveriesRef = ref<InstanceType<typeof TaskRunDeliveries> | null>(null)
const clarificationsRef = ref<InstanceType<typeof TaskRunClarifications> | null>(null)
const canViewLogs = computed(() => run.value?.canViewLogs ?? false)

/** 読み直す。イベントが続けて届いても、まとめて1回にする（会話の画面と同じ） */
let syncing = false
let syncAgain = false
const syncNow = async () => {
  if (syncing) {
    syncAgain = true
    return
  }
  syncing = true
  try {
    do {
      syncAgain = false
      await Promise.all([
        refreshRun(),
        messages.refresh(),
        fetchFiles(),
        deliveriesRef.value?.reload(),
        clarificationsRef.value?.reload(),
      ])
    } while (syncAgain)
  } catch {
    // 裏の更新なので、失敗しても次のイベントか「読み直す」で戻る
  } finally {
    syncing = false
  }
}
const sync = useDebounceFn(syncNow, 300, { maxWait: 2000 })
const reload = async () => {
  await syncNow()
}

// 動いている間は Run のストリームを受け取る（終わったら、最後のイベントで読み直す）。ストリームはログなので、結果だけを
// 見る人（チャットから起動した人）は、ログインユーザー宛ての Run の状態の通知で読み直す
const activeRunId = computed(() => (run.value && isActiveRun(run.value) ? run.value.id : null))
const live = useRunLive(
  computed(() => (canViewLogs.value ? activeRunId.value : null)),
  { onEvent: () => sync(), onReconnect: () => sync() },
)
useUserEvents(
  (event) => {
    if (!canViewLogs.value && event.type === 'run.status' && event.run === runId) sync()
  },
  { onReconnect: () => !canViewLogs.value && sync() },
)

// --- 表示 ---

const listPath = computed(() => `/tasks/${taskId}`)
const timeline = computed(() => buildTimeline(messages.items.value))
const timelineById = computed(() => new Map(timeline.value.map((item) => [item.id, item])))
const chatMessages = computed(() =>
  timeline.value.map((item) => ({
    id: item.id,
    role: item.kind === 'message' && item.message.role === MessageRole.USER ? 'user' : 'assistant',
    parts: [{ type: 'text', text: item.kind === 'message' ? item.message.body : '' }],
  })),
)
const itemOf = (id: string) => timelineById.value.get(id)
const chatStatus = computed(() => (activeRunId.value ? 'streaming' : 'ready'))

const formatValue = (value: unknown) =>
  value === null || value === undefined || value === ''
    ? '—'
    : typeof value === 'string'
      ? value
      : JSON.stringify(value)

const launchedBy = computed(() => {
  const value = run.value
  if (!value) return ''
  if (value.startedBy) return value.startedBy.displayName || value.startedBy.email
  if (value.receipt)
    return t('入口「{name}」（版 {number}）', {
      name: value.receipt.bindingName,
      number: value.receipt.bindingVersion,
    })
  return ''
})

const thread = computed(() => run.value?.taskInfo?.thread ?? null)
const threadStatusText = computed(() => {
  switch (thread.value?.status) {
    case 'none':
      return t('最初の質問（質問がなければ完了等の報告）のときに、スレッドを作ります')
    case 'pending':
      return t('スレッドを作っています')
    case 'unknown':
      return t('スレッドの親メッセージを送れたか分かりません（タスクを管理する人が、チャネルを確かめて送り直します）')
    default:
      return t('スレッドはありますが、リンクを得られませんでした')
  }
})

// --- 操作 ---

// 修正チャット（design.md §11.11）と再実行（§11.9）。タスクの今の定義（入力の項目）を読み、この実行の入力を初期値にして
// ダイアログを開く
const currentTask = ref<TaskDetail | null>(null)
const opening = ref<'fix' | 'rerun' | null>(null)
const sourceValues = computed<TaskRunInputs>(() =>
  Object.fromEntries((run.value?.inputs ?? []).map((i) => [i.name, i.value as TaskRunInputs[string]])),
)
const loadTask = async () => {
  try {
    currentTask.value = await api.tasks(taskId).get()
    return true
  } catch (err) {
    toast.add({ title: t('タスクを読めませんでした'), description: makeErrorMsg(err), color: 'error' })
    return false
  }
}
const fixOpen = ref(false)
const rerunOpen = ref(false)
const openDialog = async (kind: 'fix' | 'rerun') => {
  opening.value = kind
  try {
    if (await loadTask()) (kind === 'fix' ? fixOpen : rerunOpen).value = true
  } finally {
    opening.value = null
  }
}
// 再実行を始めたら、新しい実行の画面を開く
const onRerunStarted = (started: Run | TaskRun) => navigateTo(`/tasks/${taskId}/runs/${started.id}`)
// 修正チャットを始めたら、その会話を開く
const listStore = useConversationListStore()
const onFixStarted = async (started: Run) => {
  listStore.reload().catch(() => {})
  await navigateTo(`/conversations/${started.conversation}`)
}

const stopping = ref(false)
const stop = async () => {
  const ok = await confirm({
    title: t('このRunを停止しますか？'),
    description: t('作業は次の区切りで止まります。停止の通知を設定していれば、通知も送ります'),
    confirmLabel: t('停止'),
    color: 'error',
  })
  if (!ok) return
  stopping.value = true
  try {
    await api.tasks(taskId).runs(runId).cancel({})
    await syncNow()
  } catch (err) {
    toast.add({ title: t('停止できませんでした'), description: makeErrorMsg(err), color: 'error' })
  } finally {
    stopping.value = false
  }
}

const canDelete = computed(() => canViewLogs.value && run.value?.launch !== RunLaunch.FIX)
const deleting = ref(false)
const remove = async () => {
  const ok = await confirm({
    title: t('この実行を削除しますか？'),
    description: t(
      '実行の記録・入力・成果物は、誰からも見えなくなります。動いていれば停止し、まだ送っていない通知も送りません',
    ),
    confirmLabel: t('削除'),
    color: 'error',
  })
  if (!ok) return
  deleting.value = true
  try {
    await api.tasks(taskId).runs(runId).delete()
    toast.add({ title: t('実行を削除しました'), color: 'success' })
    // タスクを移した・消した後でも開ける、タスクをまたいだ実行の履歴へ戻る
    await navigateTo('/runs')
  } catch (err) {
    toast.add({ title: t('削除できませんでした'), description: makeErrorMsg(err), color: 'error' })
  } finally {
    deleting.value = false
  }
}
</script>

<template>
  <UDashboardPanel :id="`task-run-${runId}`">
    <template #header>
      <UDashboardNavbar :title="run?.taskName">
        <template v-if="canViewLogs" #leading>
          <DBtn
            :to="listPath"
            color="neutral"
            variant="ghost"
            icon="i-lucide-arrow-left"
            :aria-label="$t('タスクへ')"
          />
        </template>
        <template #right>
          <DBtn color="neutral" variant="ghost" icon="i-lucide-refresh-cw" :aria-label="$t('読み直す')" @click="reload">
            <span class="hidden sm:inline">{{ $t('読み直す') }}</span>
          </DBtn>
          <UTooltip
            v-if="run?.canFixChat"
            :text="$t('この実行の入力で修正チャットを始め、作業を見ながら直します（結果は通知先に送りません）')"
          >
            <DBtn
              icon="i-lucide-messages-square"
              variant="outline"
              :loading="opening === 'fix'"
              :aria-label="$t('修正チャットで直す')"
              @click="openDialog('fix')"
            >
              <span class="hidden sm:inline">{{ $t('修正チャットで直す') }}</span>
            </DBtn>
          </UTooltip>
          <TaskFixChatDialog
            v-if="run?.canFixChat"
            v-model:open="fixOpen"
            :task="currentTask"
            :initial-values="sourceValues"
            :from-run-id="runId"
            @started="onFixStarted"
            @conflicted="loadTask"
          />
          <DBtn
            v-if="run?.canRerun"
            icon="i-lucide-repeat"
            variant="outline"
            :loading="opening === 'rerun'"
            :aria-label="$t('再実行')"
            @click="openDialog('rerun')"
          >
            <span class="hidden sm:inline">{{ $t('再実行') }}</span>
          </DBtn>
          <TaskRunDialog
            v-if="run?.canRerun"
            v-model:open="rerunOpen"
            :task="currentTask"
            :initial-values="sourceValues"
            :from-run-id="runId"
            @started="onRerunStarted"
            @conflicted="loadTask"
          />
          <DBtn
            v-if="run && isCancellable(run)"
            color="error"
            variant="ghost"
            icon="i-lucide-square"
            :loading="stopping"
            :aria-label="$t('停止')"
            @click="stop"
          >
            <span class="hidden sm:inline">{{ $t('停止') }}</span>
          </DBtn>
          <DBtn
            v-if="canDelete"
            color="error"
            variant="ghost"
            icon="i-lucide-trash-2"
            :loading="deleting"
            :aria-label="$t('削除')"
            @click="remove"
          >
            <span class="hidden sm:inline">{{ $t('削除') }}</span>
          </DBtn>
        </template>
      </UDashboardNavbar>
    </template>

    <template #body>
      <div v-if="run" class="mx-auto grid w-full max-w-6xl min-w-0 gap-6 lg:grid-cols-[minmax(0,1fr)_20rem]">
        <!-- 狭い画面では概要・通知・ファイルを先に、広い画面では右の欄に出す -->
        <!-- 確認（質問）と回答は、狭い画面でも先に出す（回答待ちを見落とさないように） -->
        <TaskRunClarifications
          ref="clarificationsRef"
          :run-id="runId"
          class="order-first min-w-0 lg:col-span-2"
          @answered="sync()"
        />
        <section class="order-2 grid min-w-0 content-start gap-4 lg:order-1">
          <div v-if="messages.hasOlder.value" class="flex justify-center">
            <DBtn variant="ghost" color="neutral" :loading="messages.loadingOlder.value" @click="messages.loadOlder()">
              {{ $t('以前のメッセージを表示') }}
            </DBtn>
          </div>
          <UChatMessages :messages="chatMessages" :status="chatStatus" :should-scroll-to-bottom="false">
            <template #content="{ message }">
              <template v-for="item in [itemOf(message.id)]" :key="item?.id">
                <template v-if="item?.kind === 'run'">
                  <RunWork
                    v-if="item.runId === run.id"
                    :show-log="canViewLogs"
                    :run="run"
                    :events="activeRunId ? live.events.value : undefined"
                    :delta="activeRunId ? live.delta.value : undefined"
                  />
                </template>
                <template v-else-if="item?.kind === 'message'">
                  <template v-if="item.message.role === MessageRole.AGENT">
                    <MarkdownContent :text="item.message.body" />
                    <ConversationPartialNote v-if="item.message.isPartial" class="mt-1" />
                  </template>
                  <p
                    v-else-if="item.message.role === MessageRole.SYSTEM"
                    class="flex items-start gap-2 text-sm whitespace-pre-wrap text-muted"
                  >
                    <UIcon name="i-lucide-info" class="mt-0.5 size-4 shrink-0" />
                    <span>{{ item.message.body }}</span>
                  </p>
                  <!-- 最初の依頼（タスクの依頼文に入力の値を埋め込んだもの。埋め込んだ値は目立たせる） -->
                  <p v-else><TaskPromptText :text="item.message.body" /></p>
                  <ul v-if="item.message.attachmentsInfo.length" class="mt-1 grid gap-0.5">
                    <li v-for="artifact in item.message.attachmentsInfo" :key="artifact.id">
                      <ArtifactLink :run-id="runId" :artifact="artifact" />
                    </li>
                  </ul>
                </template>
              </template>
            </template>
          </UChatMessages>
        </section>

        <aside class="order-1 grid min-w-0 content-start gap-6 lg:order-2">
          <section class="grid gap-2">
            <h3 class="text-xs font-semibold text-muted">{{ $t('概要') }}</h3>
            <div class="flex flex-wrap items-center gap-1.5">
              <RunStatusBadge :run="run" />
              <span
                v-if="run.endReasonDisplay && run.endReasonDisplay !== run.statusDisplay"
                class="text-xs text-muted"
                >{{ run.endReasonDisplay }}</span
              >
            </div>
            <dl class="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
              <dt class="text-muted">{{ $t('起動') }}</dt>
              <dd class="min-w-0 break-words">
                {{ run.launchDisplay }}<template v-if="launchedBy"><br />{{ launchedBy }}</template>
              </dd>
              <template v-if="run.sourceRun">
                <dt class="text-muted">{{ $t('再実行') }}</dt>
                <dd>
                  <NuxtLink :to="`/tasks/${taskId}/runs/${run.sourceRun}`" class="text-primary">
                    {{ $t('元の実行を開く') }}
                  </NuxtLink>
                </dd>
              </template>
              <template v-if="run.receipt?.scheduledFor">
                <dt class="text-muted">{{ $t('予定時刻') }}</dt>
                <dd>{{ formatDatetime(run.receipt.scheduledFor) }}</dd>
              </template>
              <template v-else-if="run.receipt?.dedupKey">
                <dt class="text-muted">{{ $t('重複のキー') }}</dt>
                <dd class="min-w-0 font-mono text-xs break-all">{{ run.receipt.dedupKey }}</dd>
              </template>
              <dt class="text-muted">{{ $t('タスクの版') }}</dt>
              <dd>{{ $t('版 {number}', { number: run.taskVersion }) }}</dd>
              <!-- モデル設定はタスクの定義なので、結果だけを見る人には出さない -->
              <template v-if="canViewLogs">
                <dt class="text-muted">{{ $t('モデル') }}</dt>
                <dd class="min-w-0 break-words">
                  {{ run.modelProfileName }}<template v-if="run.effort"> · {{ run.effort }}</template>
                </dd>
              </template>
              <template v-if="run.cost !== null">
                <dt class="text-muted">{{ $t('利用額') }}</dt>
                <dd><RunCost :cost="run.cost" :limit="run.costLimit" :estimated="run.costEstimated" /></dd>
              </template>
              <dt class="text-muted">{{ $t('受付') }}</dt>
              <dd>{{ formatDatetime(run.created) }}</dd>
              <dt class="text-muted">{{ $t('終了') }}</dt>
              <dd>{{ run.finished ? formatDatetime(run.finished) : '—' }}</dd>
            </dl>
          </section>

          <!-- 対話の出口のスレッド（design.md §4.7）。Webから回答できる人と同じ人に見せる -->
          <section v-if="thread" class="grid gap-2">
            <h3 class="text-xs font-semibold text-muted">{{ $t('対話のスレッド') }}</h3>
            <dl class="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
              <dt class="text-muted">{{ $t('出口') }}</dt>
              <dd class="min-w-0 break-words">{{ thread.destinationName }}</dd>
              <dt class="text-muted">{{ $t('チャネル') }}</dt>
              <dd class="min-w-0 break-words">{{ thread.channelName }}</dd>
            </dl>
            <ULink
              v-if="thread.status === 'created' && thread.url"
              :to="thread.url"
              target="_blank"
              rel="noopener noreferrer"
              class="inline-flex items-center gap-1 text-sm"
            >
              <UIcon name="i-lucide-external-link" class="size-4 shrink-0" />
              {{ $t('スレッドを開く') }}
            </ULink>
            <p v-else class="text-xs text-muted">{{ threadStatusText }}</p>
          </section>

          <section v-if="run.inputs.length" class="grid gap-2">
            <h3 class="text-xs font-semibold text-muted">{{ $t('入力') }}</h3>
            <dl class="grid gap-1.5 text-sm">
              <div v-for="input in run.inputs" :key="input.name">
                <dt class="text-xs text-muted">{{ input.label }}</dt>
                <dd class="break-words whitespace-pre-wrap">{{ formatValue(input.value) }}</dd>
              </div>
            </dl>
          </section>

          <section v-if="canViewLogs" class="grid gap-2">
            <h3 class="text-xs font-semibold text-muted">{{ $t('通知') }}</h3>
            <TaskRunDeliveries ref="deliveriesRef" :task-id="taskId" :run-id="runId" />
          </section>

          <section class="grid gap-2">
            <h3 class="text-xs font-semibold text-muted">{{ $t('添付と成果物') }}</h3>
            <ConversationFiles :run-id="runId" :items="files" :loading="filesLoading" />
          </section>
        </aside>
      </div>
    </template>
  </UDashboardPanel>
</template>
