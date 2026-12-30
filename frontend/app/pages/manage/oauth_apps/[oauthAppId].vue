<script setup lang="ts">
import OauthAppForm from '~/components/oauth-app/OauthAppForm.vue'

const emit = defineEmits<{ changed: [] }>()
const route = useRoute()
const router = useRouter()
const api = useAPI()
const toast = useToast()
const confirm = useConfirmDialog()
const { t } = useI18n()
const { hasPermission } = usePermission()
const oauthAppId = route.params.oauthAppId as string

const { data: app, error } = await useAsyncData(`oauth-app-${oauthAppId}`, () => api.manage.oauthApps(oauthAppId).get())
if (error.value) throw createError(error.value) // 404 / 403 はエラー画面にする

const formRef = ref<InstanceType<typeof OauthAppForm> | null>(null)
const close = () => router.push('/manage/oauth_apps')

const onDelete = async () => {
  const ok = await confirm({
    title: t('連携先を削除しますか？'),
    description: t('この連携先で接続した個人Connectorは使えなくなります。新しく登録し直したら、社員は接続し直します'),
    confirmLabel: t('削除'),
    color: 'error',
  })
  if (!ok) return
  try {
    await api.manage.oauthApps(oauthAppId).delete()
    toast.add({ title: t('削除しました'), color: 'success' })
    emit('changed')
    close()
  } catch (err) {
    toast.add({ title: t('エラー'), description: makeErrorMsg(err), color: 'error' })
  }
}
</script>

<template>
  <DDrawer :open="true" :title="$t('個人Connectorの連携先')" @update:open="(open) => !open && close()">
    <template #content>
      <OauthAppForm ref="formRef" v-model="app" @updated="emit('changed')" />
    </template>
    <template #footer>
      <!-- 削除はサーバー側でも権限を確認し、権限がなければ403になる -->
      <DBtn v-if="hasPermission(PermissionCode.DELETE_OAUTH_APP)" color="neutral" variant="ghost" @click="onDelete">
        {{ $t('削除') }}
      </DBtn>
      <div class="flex-1" />
      <DBtn
        v-if="hasPermission(PermissionCode.CHANGE_OAUTH_APP)"
        :disabled="!formRef?.canPost"
        :loading="formRef?.loading"
        @click="formRef?.onSubmit()"
      >
        {{ $t('更新') }}
      </DBtn>
    </template>
  </DDrawer>
</template>
