<script setup lang="ts">
import DDialog from '../common/DDialog.vue'
import TriggerBindingScheduleForm from './TriggerBindingScheduleForm.vue'

/**
 * 入口の作成（タスクを管理できる人。authorization.md §5.5）。種類（Webhook・スケジュール）を選ぶ。個人のタスクは
 * スケジュールだけ。Webhookは名前と認証（鍵か署名。後から変えない。design.md §4.2）を決め、イベントIDの場所・項目の
 * 取り出し・上限は、作った後の画面でサンプルのpayloadを試しながら決める。作成の応答にだけ鍵（Yorikiが作った署名の
 * 秘密）が入るので、閉じる前に表示する。スケジュールは、いつ動かすかと入力の値を
 * ここで決める。結果の通知はタスクに1つなので、どの入口から起動したRunの結果も同じ出口へ届くことを示す
 */
const props = defineProps<{ task: TaskDetail }>()
const emit = defineEmits<{ saved: [value: TriggerBinding] }>()
const api = useAPI()
const router = useRouter()
const toast = useToast()
const { t } = useI18n()

const dialog = ref<InstanceType<typeof DDialog> | null>(null)
const scheduleForm = ref<InstanceType<typeof TriggerBindingScheduleForm> | null>(null)
const emptyForm = () => ({
  name: '',
  auth: TriggerAuth.KEY as TriggerAuthEnum,
  secret: '',
  signatureHeader: '',
  signatureEncoding: SignatureEncoding.HEX as SignatureEncodingEnum,
  signaturePrefix: '',
})
const authItems = computed(() => triggerAuthItems(t))
const encodingItems = computed(() => signatureEncodingItems(t))
// 作った入口の認証（作成の応答で表示を分ける）
const createdSignature = computed(() => isSignatureAuth(created.value?.auth))
const form = ref(emptyForm())
const created = ref<TriggerBindingKey | null>(null)
// 個人のタスクにはWebhookを付けない（authorization.md §5.4）
const personal = computed(() => props.task.scope === TaskScope.PERSONAL)
const kind = ref<TriggerExtensionEnum>(TriggerExtension.SCHEDULE)
const kindItems = computed(() => [
  { value: TriggerExtension.WEBHOOK, title: 'Webhook' },
  { value: TriggerExtension.SCHEDULE, title: t('スケジュール') },
])
// 作成のフォームを開くたびに作り直す
const formKey = ref(0)

const onOpen = (open: boolean) => {
  if (open) {
    form.value = emptyForm()
    created.value = null
    errors.value = {}
    kind.value = personal.value ? TriggerExtension.SCHEDULE : TriggerExtension.WEBHOOK
    formKey.value += 1
  }
}

const onScheduleCreated = (value: TriggerBinding) => {
  emit('saved', value)
  dialog.value?.closeDialog()
}

const { onSubmit, loading, errors } = createSubmit({
  form,
  // 受け取り方は既定（推奨の形式・1MiB）で作り、作った後の画面で決める
  fn: (f) =>
    api
      .tasks(props.task.id)
      .triggers()
      .create({
        name: f.name.trim(),
        extension: TriggerExtension.WEBHOOK,
        auth: f.auth,
        // 送り元が決めた秘密は前後の空白も含めてそのまま送る
        secret: isSignatureAuth(f.auth) && f.secret ? f.secret : undefined,
        // 本文の署名の形は、本文の署名の入口だけが使う（ほかでは空で送り、サーバーも空にする）
        signatureHeader: f.auth === TriggerAuth.HMAC ? f.signatureHeader.trim() : '',
        signatureEncoding: f.auth === TriggerAuth.HMAC ? f.signatureEncoding : '',
        signaturePrefix: f.auth === TriggerAuth.HMAC ? f.signaturePrefix : '',
        eventIdPath: '',
        maxPayloadBytes: DEFAULT_MAX_PAYLOAD_KIB * 1024,
        schedule: '',
        unattendedConnectors: false,
      }),
  onSuccess: (result) => {
    created.value = result
    emit('saved', result)
    toast.add({ title: t('保存しました'), color: 'success' })
  },
  onError: (err) => toast.add({ title: t('エラー'), description: makeErrorMsg(err), color: 'error' }),
})
const canPost = computed(
  () =>
    Boolean(form.value.name.trim()) &&
    (form.value.auth !== TriggerAuth.HMAC || Boolean(form.value.signatureHeader.trim())),
)

const openSettings = () => {
  const id = created.value?.id
  dialog.value?.closeDialog()
  if (id) router.push(`/tasks/${props.task.id}/triggers/${id}`)
}
</script>

<template>
  <!-- 送信中は閉じられない（閉じて開き直すと、もう一度作れてしまう） -->
  <DDialog
    ref="dialog"
    :ui="{ content: 'sm:max-w-2xl' }"
    :dismissible="!loading"
    :close="!loading"
    @update:open="onOpen"
  >
    <template #trigger="{ on }">
      <slot name="trigger" :on="on" />
    </template>
    <template #header>{{ created ? $t('入口を追加しました') : $t('入口を追加') }}</template>
    <template #content>
      <DSelectButton
        v-if="!created && !personal"
        v-model="kind"
        :label="$t('種類')"
        :items="kindItems"
        class="mb-4"
        data-testid="trigger-kind"
      />
      <div v-if="!created && kind === TriggerExtension.SCHEDULE" class="grid gap-4">
        <TriggerBindingScheduleForm ref="scheduleForm" :key="formKey" :task="task" @updated="onScheduleCreated" />
        <div class="grid gap-1 text-sm">
          <span class="text-muted">{{ $t('結果の届け先') }}</span>
          <span v-if="task.destinationInfo">{{ task.destinationInfo.name }}</span>
          <span v-if="!task.destinationInfo && !task.interactionDestinationInfo" class="text-warning">{{
            $t('通知先がありません。スケジュールで起動するタスクには、失敗を知らせる通知先か対話の出口が必要です')
          }}</span>
        </div>
      </div>
      <div v-else-if="created" class="grid gap-3">
        <IntegrationIssuedSecret
          v-if="!createdSignature"
          :label="$t('入口の鍵')"
          :value="created.key ?? ''"
          :description="
            $t(
              '送り元に Authorization: Bearer で設定してもらいます。鍵はこの画面でしか表示できません。分からなくなったら、鍵を作り直します',
            )
          "
        />
        <IntegrationIssuedSecret
          v-else-if="created.key"
          :label="$t('署名の秘密')"
          :value="created.key"
          :description="
            $t(
              '送り元に署名の秘密として設定してもらいます。秘密はこの画面でしか表示できません。分からなくなったら、秘密を作り直します',
            )
          "
        />
        <p v-else class="text-sm">{{ $t('貼り付けた秘密で署名を確かめます。秘密は保存した後は表示しません') }}</p>
        <div class="grid gap-1 text-sm">
          <span class="text-muted">{{ $t('送り元に設定するURL') }}</span>
          <code class="break-all rounded-sm bg-elevated px-2 py-1 text-xs">{{ hookUrl(created.url) }}</code>
        </div>
      </div>
      <DFormStack v-else>
        <DFormAlert :errors="errors" />
        <DTextField
          v-model="form.name"
          :label="$t('名前')"
          required
          :hint="$t('送り元が分かる名前（例：経費SaaS）。送り元ごとに入口を分けます')"
          :error-messages="errors.name"
        />
        <DSelect
          v-model="form.auth"
          :label="$t('認証')"
          :items="authItems"
          :hint="
            $t(
              '送り元が Authorization ヘッダーを付けられないとき（SaaSのWebhook等）は署名を選びます。後から変えられません。署名の入口では、実行の状態を確かめる口は使えません',
            )
          "
          :error-messages="errors.auth"
          data-testid="trigger-auth"
        />
        <template v-if="isSignatureAuth(form.auth)">
          <DTextField
            v-model="form.secret"
            type="password"
            autocomplete="off"
            :label="$t('送り元が作った秘密')"
            :hint="
              form.auth === TriggerAuth.STANDARD_WEBHOOKS
                ? $t('whsec_ で始まる秘密です。空ならYorikiが作り、一度だけ表示します')
                : $t('16文字以上。空ならYorikiが作り、一度だけ表示します')
            "
            :error-messages="errors.secret"
          />
          <template v-if="form.auth === TriggerAuth.HMAC">
            <DTextField
              v-model="form.signatureHeader"
              :label="$t('署名のヘッダー')"
              required
              placeholder="X-Hub-Signature-256"
              :hint="$t('送り元が本文のHMAC-SHA256の署名を入れるヘッダーの名前です')"
              :error-messages="errors.signatureHeader"
            />
            <div class="grid grid-cols-2 gap-4">
              <DSelect
                v-model="form.signatureEncoding"
                :label="$t('署名の書き方')"
                :items="encodingItems"
                :error-messages="errors.signatureEncoding"
              />
              <DTextField
                v-model="form.signaturePrefix"
                :label="$t('署名の前に付く文字')"
                placeholder="sha256="
                :hint="$t('なければ空にします')"
                :error-messages="errors.signaturePrefix"
              />
            </div>
          </template>
        </template>
        <!-- サーバーの入力の誤り（失敗を知らせる通知先がない等）は、タスクの設定の問題なので欄の外に出す -->
        <p v-if="errors.task" class="text-sm text-error">{{ errors.task.join('、') }}</p>
        <div class="grid gap-1 text-sm" data-testid="trigger-destination">
          <span class="text-muted">{{ $t('結果の届け先') }}</span>
          <span v-if="task.destinationInfo">{{ task.destinationInfo.name }}</span>
          <span v-if="task.interactionDestinationInfo">
            {{ $t('対話の出口：{name}', { name: task.interactionDestinationInfo.name }) }}
          </span>
          <span v-if="!task.destinationInfo && !task.interactionDestinationInfo" class="text-warning">{{
            $t('通知先がありません。Webhookで起動するタスクには、失敗を知らせる通知先か対話の出口が必要です')
          }}</span>
          <span class="text-xs text-muted">{{
            $t(
              '結果の通知はタスクに1つなので、どの入口から起動しても同じ通知先に届きます。送り元ごとに届け先を分けたいときは、タスクを分けます',
            )
          }}</span>
        </div>
      </DFormStack>
    </template>
    <template #footer="{ closeDialog }">
      <template v-if="created">
        <DBtn color="neutral" variant="ghost" @click="closeDialog()">{{ $t('閉じる') }}</DBtn>
        <DBtn @click="openSettings">{{ $t('取り出しを設定する') }}</DBtn>
      </template>
      <template v-else-if="kind === TriggerExtension.SCHEDULE">
        <DBtn color="neutral" variant="ghost" :disabled="scheduleForm?.loading" @click="closeDialog()">
          {{ $t('キャンセル') }}
        </DBtn>
        <DBtn
          :disabled="!scheduleForm?.canPost"
          :loading="scheduleForm?.loading"
          data-testid="trigger-schedule-save"
          @click="scheduleForm?.onSubmit()"
        >
          {{ $t('保存') }}
        </DBtn>
      </template>
      <template v-else>
        <DBtn color="neutral" variant="ghost" :disabled="loading" @click="closeDialog()">
          {{ $t('キャンセル') }}
        </DBtn>
        <DBtn :disabled="!canPost" :loading="loading" @click="onSubmit">{{ $t('保存') }}</DBtn>
      </template>
    </template>
  </DDialog>
</template>
