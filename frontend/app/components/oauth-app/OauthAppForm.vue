<script setup lang="ts">
const api = useAPI()
const toast = useToast()
const { t } = useI18n()
// https でない開発時の画面（Clipboard APIを使えない）でも、古い方法でコピーする
const { copy } = useClipboard({ legacy: true })
const modelValue = defineModel<OAuthApp | null>()
const emit = defineEmits<{
  created: [value: OAuthApp]
  updated: [value: OAuthApp]
  failed: [error: unknown]
}>()

const emptyForm = () => ({
  id: null as string | null,
  service: OAuthService.GOOGLE as OAuthService,
  clientId: '',
  // client secret は書き込み専用。編集では、入力したときだけ送る
  clientSecret: '',
  tenantId: '',
  hostedDomain: '',
  // 1行に1つ。送るときに配列にする
  allowedEmailDomains: '',
  isActive: true,
})
const form = ref(emptyForm())

watch(
  modelValue,
  (value) => {
    form.value = value
      ? {
          ...emptyForm(),
          id: value.id,
          service: value.service,
          clientId: value.clientId,
          tenantId: value.tenantId ?? '',
          hostedDomain: value.hostedDomain ?? '',
          allowedEmailDomains: value.allowedEmailDomains.join('\n'),
          isActive: value.isActive ?? true,
        }
      : emptyForm()
  },
  { immediate: true },
)

const isEdit = computed(() => Boolean(form.value.id))
const isMicrosoft = computed(() => form.value.service === OAuthService.MICROSOFT)

const { onSubmit, loading, errors } = createSubmit({
  form,
  fn: ({ id, service, clientSecret, tenantId, hostedDomain, allowedEmailDomains, ...rest }) => {
    // 種類に関係しない項目は空にして送る（サーバーは、その種類で使わない項目に値があると入力エラーにする）
    const data = {
      ...rest,
      tenantId: service === OAuthService.MICROSOFT ? tenantId : '',
      hostedDomain: service === OAuthService.GOOGLE ? hostedDomain : '',
      allowedEmailDomains: parseDomains(allowedEmailDomains),
    }
    if (!id) return api.manage.oauthApps().create({ ...data, service, clientSecret })
    return api.manage.oauthApps(id).patch({ ...data, ...(clientSecret ? { clientSecret } : {}) })
  },
  onSuccess: (result) => {
    if (form.value.id) emit('updated', result)
    else emit('created', result)
    modelValue.value = result
    toast.add({ title: t('保存しました'), color: 'success' })
  },
  onError: (err) => {
    emit('failed', err)
    toast.add({ title: t('エラー'), description: makeErrorMsg(err), color: 'error' })
  },
})

// 必須項目が埋まっているかだけを確認する。形式の検証はサーバーに任せる
const canPost = computed(() => {
  const f = form.value
  if (!f.clientId || parseDomains(f.allowedEmailDomains).length === 0) return false
  if (!isEdit.value && !f.clientSecret) return false
  return isMicrosoft.value ? Boolean(f.tenantId) : Boolean(f.hostedDomain)
})

const callbackUrl = computed(() => modelValue.value?.callbackUrl ?? oauthCallbackUrl())
const copyCallbackUrl = async () => {
  await copy(callbackUrl.value)
  toast.add({ title: t('コピーしました'), color: 'success' })
}

const clientSecretHint = computed(() => {
  const current = modelValue.value
  if (current?.hasClientSecret && current.clientSecretHint)
    return t('登録済み（末尾 {hint}）。差し替えるときだけ入力します', { hint: current.clientSecretHint })
  if (current?.hasClientSecret) return t('登録済み。差し替えるときだけ入力します')
  return undefined
})

const scopeHint = computed(() =>
  isMicrosoft.value
    ? t(
        'アプリのAPIのアクセス許可に、Microsoft Graphの委任されたアクセス許可 Files.Read.All・Sites.Read.All・User.Read・offline_access を加えます。テナントの設定によっては、管理者の同意が要ります',
      )
    : t('OAuthの同意画面を「内部」にし、scopeに drive.readonly を加えます（「内部」なら、Googleの審査は要りません）'),
)

defineExpose({ onSubmit, loading, canPost })
</script>

<template>
  <DFormStack>
    <DFormAlert :errors="errors" />

    <DRadioGroup
      v-if="!isEdit"
      v-model="form.service"
      :label="$t('種類')"
      :items="oauthServiceItems(t)"
      variant="card"
      required
      :error-messages="errors.service"
    />
    <!-- 種類は作成した後は変えられない。変えるときは削除して作り直す -->
    <DTextField
      v-else
      :model-value="modelValue?.serviceDisplay"
      :label="$t('種類')"
      disabled
      :hint="$t('作成した後は変更できません')"
    />

    <DFormField
      :label="$t('リダイレクトURI')"
      :hint="$t('プロバイダのアプリの登録に、このURLをリダイレクトURIとして登録します')"
    >
      <div class="flex items-center gap-2">
        <code class="min-w-0 flex-1 truncate rounded bg-elevated px-2 py-1.5 text-xs">{{ callbackUrl }}</code>
        <DBtn size="xs" color="neutral" variant="outline" icon="i-lucide-copy" @click="copyCallbackUrl">
          {{ $t('コピー') }}
        </DBtn>
      </div>
    </DFormField>
    <UAlert color="neutral" variant="subtle" icon="i-lucide-info" :description="scopeHint" />

    <DTextField v-model="form.clientId" :label="$t('client ID')" required :error-messages="errors.clientId" />
    <DTextField
      v-model="form.clientSecret"
      type="password"
      autocomplete="new-password"
      :label="$t('client secret')"
      :required="!isEdit"
      :hint="clientSecretHint"
      :error-messages="errors.clientSecret"
    />
    <DTextField
      v-if="isMicrosoft"
      v-model="form.tenantId"
      :label="$t('テナントID')"
      required
      :hint="$t('Entra IDの「ディレクトリ（テナント）ID」。他のテナントのアカウントは接続できません')"
      :error-messages="errors.tenantId"
    />
    <DTextField
      v-else
      v-model="form.hostedDomain"
      :label="$t('Workspaceのドメイン')"
      required
      placeholder="example.co.jp"
      :hint="$t('このドメインのWorkspaceのアカウントだけを接続できます')"
      :error-messages="errors.hostedDomain"
    />
    <DTextarea
      v-model="form.allowedEmailDomains"
      :label="$t('許可するメールアドレスのドメイン')"
      required
      placeholder="example.co.jp"
      :hint="$t('1行に1つ。メールアドレスがこのドメインのアカウントだけを接続できます')"
      :error-messages="flattenRowErrors(errors.allowedEmailDomains)"
    />
    <DSwitch
      v-model="form.isActive"
      :label="$t('有効')"
      :hint="$t('無効にすると、この連携先で接続した個人Connectorは使えなくなります')"
      :error-messages="errors.isActive"
    />
  </DFormStack>
</template>
