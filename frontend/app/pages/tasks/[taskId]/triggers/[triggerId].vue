<script setup lang="ts">
/**
 * タスクの入口の画面（タスクを管理できる人。authorization.md §5.5）。Webhookは受け取り方の編集（保存のたびに版）、
 * サンプルのpayloadで試す、受付の履歴、版の履歴、停止・鍵（署名の入口では秘密）の作り直し・削除。スケジュールは、いつ動かすか・入力の値の
 * 編集（保存のたびに版）、これから動く時刻、受付の履歴（始められなかった理由を含む）、版の履歴、停止・削除（design.md §4.2）
 */
import { AxiosError } from 'axios'
import TriggerBindingForm from '~/components/trigger-binding/TriggerBindingForm.vue'
import TriggerBindingScheduleForm from '~/components/trigger-binding/TriggerBindingScheduleForm.vue'

const route = useRoute()
const api = useAPI()
const toast = useToast()
const confirm = useConfirmDialog()
const { t } = useI18n()
const taskId = route.params.taskId as string
const triggerId = route.params.triggerId as string
const trigger = () => api.tasks(taskId).triggers(triggerId)

const { data: binding, error, refresh } = await useAsyncData(`task-trigger-${triggerId}`, () => trigger().get())
if (error.value) throw createError(error.value) // 404 / 403 はエラー画面にする

const backPath = `/tasks/${taskId}?tab=triggers`
const formRef = ref<InstanceType<typeof TriggerBindingForm> | null>(null)
const scheduleFormRef = ref<InstanceType<typeof TriggerBindingScheduleForm> | null>(null)
const isSchedule = computed(() => binding.value?.extension === TriggerExtension.SCHEDULE)
const isSignature = computed(() => !isSchedule.value && isSignatureAuth(binding.value?.auth))
// 保存のボタンが使うフォーム
const activeForm = computed(() => (isSchedule.value ? scheduleFormRef.value : formRef.value))
const tab = ref('settings')
const revisionsReloadKey = ref(0)
const receiptsReloadKey = ref(0)
// 編集の間に他の人が版を作っていた（409）。最新の状態を読み込んでから編集し直す
const conflicted = ref(false)
// 作り直した鍵・Yorikiが作った署名の秘密。この画面を閉じるまで表示する（サーバーは二度と返さない）
const issuedKey = ref<string | null>(null)
const busy = ref(false)

// 試すのは、編集中の受け取り方（保存していないもの）。フォームがまだなければ今の版（送らない項目はサーバーが今の版を使う）
const previewSettings = computed(() => formRef.value?.settings ?? { eventIdPath: binding.value?.eventIdPath ?? '' })

const onUpdated = () => {
  conflicted.value = false
  revisionsReloadKey.value = Date.now()
}
const onFailed = (err: unknown) => {
  conflicted.value = err instanceof AxiosError && err.response?.status === 409
}
// 他の人の版を読み込み、未保存の入力を捨てて合わせ直す
const reloadLatest = async () => {
  await refresh()
  if (error.value) {
    toast.add({ title: t('エラー'), description: makeErrorMsg(error.value), color: 'error' })
    return
  }
  formRef.value?.reset()
  scheduleFormRef.value?.reset()
  conflicted.value = false
  revisionsReloadKey.value = Date.now()
}

const run = async (fn: () => Promise<void>) => {
  busy.value = true
  try {
    await fn()
  } catch (err) {
    toast.add({ title: t('エラー'), description: makeErrorMsg(err), color: 'error' })
  } finally {
    busy.value = false
  }
}

const onSuspend = async () => {
  const ok = await confirm({
    title: t('入口を停止しますか？'),
    description: isSchedule.value
      ? t('「{name}」は、停止を解くまで予定時刻になっても動きません。停止の間の予定は、後から動かしません', {
          name: binding.value?.name ?? '',
        })
      : t('「{name}」は新しい要求を受け付けず、送り元には403を返します', { name: binding.value?.name ?? '' }),
    confirmLabel: t('停止'),
    color: 'error',
  })
  if (!ok) return
  await run(async () => {
    binding.value = await trigger().suspend()
    toast.add({ title: t('停止しました'), color: 'success' })
  })
}
const onResume = () =>
  run(async () => {
    binding.value = await trigger().resume()
    toast.add({ title: t('停止を解きました'), color: 'success' })
  })

const onRotate = async () => {
  const ok = await confirm({
    title: t('鍵を作り直しますか？'),
    description: t('前の鍵はすぐに使えなくなります。送り元の設定を新しい鍵に変えるまで、要求は401で断ります'),
    confirmLabel: t('作り直す'),
  })
  if (!ok) return
  await run(async () => {
    const { key, ...rest } = await trigger().rotateKey()
    issuedKey.value = key
    binding.value = rest
    toast.add({ title: t('鍵を作り直しました'), color: 'success' })
  })
}

const onSecretRotated = ({ key, ...rest }: TriggerBindingKey) => {
  issuedKey.value = key
  binding.value = rest
}

const onDelete = async () => {
  const ok = await confirm({
    title: t('入口を削除しますか？'),
    description: isSchedule.value
      ? t('「{name}」は、これから動きません。動いているRunは止めません', { name: binding.value?.name ?? '' })
      : t('「{name}」の鍵・署名の秘密はすぐに使えなくなります。受け付けたRunは止めません', {
          name: binding.value?.name ?? '',
        }),
    confirmLabel: t('削除'),
    color: 'error',
  })
  if (!ok) return
  try {
    await trigger().delete()
    toast.add({ title: t('削除しました'), color: 'success' })
    await navigateTo(backPath)
  } catch (err) {
    toast.add({ title: t('エラー'), description: makeErrorMsg(err), color: 'error' })
  }
}

const tabs = computed(() => [
  { label: t('設定'), value: 'settings', slot: 'settings' as const },
  ...(isSchedule.value ? [] : [{ label: t('取り出しを試す'), value: 'preview', slot: 'preview' as const }]),
  { label: t('受付の履歴'), value: 'receipts', slot: 'receipts' as const },
  { label: t('版の履歴'), value: 'revisions', slot: 'revisions' as const },
])
</script>

<template>
  <UDashboardPanel :id="`task-trigger-${triggerId}`">
    <template #header>
      <UDashboardNavbar :title="binding?.name ?? $t('入口')">
        <template #leading>
          <DBtn
            :to="backPath"
            color="neutral"
            variant="ghost"
            icon="i-lucide-arrow-left"
            :aria-label="$t('タスクへ')"
          />
        </template>
        <template #right>
          <template v-if="binding">
            <DBtn v-if="binding.suspended" color="neutral" variant="outline" :loading="busy" @click="onResume">
              {{ $t('停止を解く') }}
            </DBtn>
            <DBtn v-else color="neutral" variant="outline" :loading="busy" @click="onSuspend">{{ $t('停止') }}</DBtn>
            <TriggerBindingSecretDialog v-if="isSignature" :binding="binding" @rotated="onSecretRotated">
              <template #trigger="{ on }">
                <DBtn color="neutral" variant="outline" :loading="busy" v-on="on">{{ $t('秘密を作り直す') }}</DBtn>
              </template>
            </TriggerBindingSecretDialog>
            <DBtn v-else-if="!isSchedule" color="neutral" variant="outline" :loading="busy" @click="onRotate">
              {{ $t('鍵を作り直す') }}
            </DBtn>
            <DBtn color="error" variant="ghost" icon="i-lucide-trash-2" :aria-label="$t('削除')" @click="onDelete">
              <span class="hidden sm:inline">{{ $t('削除') }}</span>
            </DBtn>
          </template>
        </template>
      </UDashboardNavbar>
    </template>

    <template #body>
      <UContainer v-if="binding" class="grid max-w-4xl min-w-0 gap-4">
        <UAlert
          v-if="binding.suspended"
          color="error"
          variant="subtle"
          icon="i-lucide-pause"
          :title="
            isSchedule ? $t('停止中です。予定時刻になっても動きません') : $t('停止中です。新しい要求を受け付けません')
          "
        />
        <TriggerBindingKeyWarning
          v-if="binding.keyNeedsRotation"
          :created-by="binding.keyCreatedBy"
          :signature="isSignature"
        />
        <UAlert
          v-if="conflicted"
          color="warning"
          variant="subtle"
          icon="i-lucide-refresh-cw"
          :title="$t('編集の間に、他の人が新しい版を作りました')"
          :actions="[
            { label: $t('最新の状態を読み込む'), color: 'warning', variant: 'outline', onClick: reloadLatest },
          ]"
        />
        <IntegrationIssuedSecret
          v-if="issuedKey"
          :label="isSignature ? $t('新しい署名の秘密') : $t('新しい鍵')"
          :value="issuedKey"
          :description="
            isSignature
              ? $t('送り元の設定を、この秘密に変えてください。秘密はこの画面を閉じると表示できません')
              : $t('送り元の設定を、この鍵に変えてください。鍵はこの画面を閉じると表示できません')
          "
        />
        <dl class="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm">
          <dt class="text-muted">{{ $t('起動するタスク') }}</dt>
          <dd>
            <NuxtLink :to="backPath" class="text-primary">{{ binding.taskInfo.name }}</NuxtLink>
            <UBadge v-if="binding.taskInfo.suspended" color="error" variant="subtle" size="sm" class="ml-1">
              {{ $t('タスクは停止中') }}
            </UBadge>
          </dd>
          <template v-if="isSchedule">
            <dt class="text-muted">{{ $t('いつ') }}</dt>
            <dd>{{ describeSchedule(binding.schedule, t) }}</dd>
            <dt class="text-muted">{{ $t('次の予定') }}</dt>
            <dd data-testid="schedule-next">
              {{ binding.nextFireAt && !binding.suspended ? formatDatetime(binding.nextFireAt) : '—' }}
            </dd>
          </template>
          <template v-else>
            <dt class="text-muted">{{ $t('URL') }}</dt>
            <dd>
              <code class="break-all text-xs">POST {{ hookUrl(binding.url) }}</code>
            </dd>
            <dt class="text-muted">{{ $t('認証') }}</dt>
            <dd>
              <template v-if="isSignature">
                <span>{{ binding.authDisplay }}</span>
                <span class="ml-2 text-xs text-muted">{{
                  $t('署名の入口では、実行の状態を確かめる口は使えません。結果は失敗の通知先で知ります')
                }}</span>
              </template>
              <code v-else class="text-xs">Authorization: Bearer {{ binding.keyPrefix }}…</code>
              <span v-if="binding.keyRotated" class="ml-2 text-xs text-muted">
                {{
                  isSignature
                    ? $t('秘密を設定した日時：{date}', { date: formatDatetime(binding.keyRotated) })
                    : $t('鍵を作った日時：{date}', { date: formatDatetime(binding.keyRotated) })
                }}
                <template v-if="binding.keyCreatedBy">
                  （{{ binding.keyCreatedBy.displayName || binding.keyCreatedBy.email }}）
                </template>
              </span>
            </dd>
          </template>
        </dl>
        <UTabs v-model="tab" :items="tabs" variant="link" :unmount-on-hide="false">
          <template #settings>
            <div class="grid gap-4 pt-4">
              <TriggerBindingScheduleForm
                v-if="isSchedule"
                ref="scheduleFormRef"
                v-model="binding"
                @updated="onUpdated"
                @failed="onFailed"
              />
              <TriggerBindingForm v-else ref="formRef" v-model="binding" @updated="onUpdated" @failed="onFailed" />
              <div class="flex justify-end border-t border-default pt-4">
                <DBtn :disabled="!activeForm?.canPost" :loading="activeForm?.loading" @click="activeForm?.onSubmit()">
                  {{ $t('更新') }}
                </DBtn>
              </div>
            </div>
          </template>
          <template v-if="!isSchedule" #preview>
            <div class="pt-4">
              <TriggerBindingPreview :task-id="taskId" :binding-id="triggerId" :settings="previewSettings" />
            </div>
          </template>
          <template #receipts>
            <div class="pt-4">
              <TriggerBindingReceiptList
                v-model:reload-key="receiptsReloadKey"
                :task-id="taskId"
                :binding-id="triggerId"
                :schedule="isSchedule"
              />
            </div>
          </template>
          <template #revisions>
            <div class="pt-4">
              <TriggerBindingRevisionList
                v-model:reload-key="revisionsReloadKey"
                :task-id="taskId"
                :binding-id="triggerId"
              />
            </div>
          </template>
        </UTabs>
      </UContainer>
    </template>
  </UDashboardPanel>
</template>
