<script setup lang="ts">
/**
 * 使えるConnector（authorization.md §7.3）。個人Connector（本人のファイル。design.md §4.9.7）の接続・切断・名前と説明の
 * 変更と、会話で使える部門・全社のConnectorの一覧（見るだけ）。
 * 接続は同意の画面へ画面ごと移り、戻ると ?connected= か ?oauth_error= が付いてここへ戻る
 */
import type { TableColumn } from '@nuxt/ui'

const api = useAPI()
const route = useRoute()
const router = useRouter()
const toast = useToast()
const confirm = useConfirmDialog()
const { t } = useI18n()

const { data: services, refresh } = await useAsyncData('personal-connectors', () => api.personalConnectors.list())

// 同意の画面から戻ったときの結果を知らせ、URLから消す（再読み込みで2度知らせない）
onMounted(() => {
  const { connected, oauth_error: oauthError } = route.query
  if (!connected && !oauthError) return
  if (connected) toast.add({ title: t('接続しました'), color: 'success' })
  else
    toast.add({
      title: t('接続できませんでした'),
      description: oauthErrorMessage(String(oauthError), t),
      color: 'error',
    })
  router.replace({ query: {} })
})

const connecting = ref<string | null>(null)
const connect = async (entry: PersonalService) => {
  connecting.value = entry.service
  try {
    const { authorizationUrl } = await api.personalConnectors.connect(entry.service)
    window.location.assign(authorizationUrl)
  } catch (err) {
    connecting.value = null
    toast.add({ title: t('エラー'), description: makeErrorMsg(err), color: 'error' })
  }
}

const disconnect = async (entry: PersonalService) => {
  const ok = await confirm({
    title: t('切断しますか？'),
    description: t(
      'エージェントは、このサービスのファイルを読めなくなります。名前と説明は残り、接続し直すと同じ個人Connectorに戻ります',
    ),
    confirmLabel: t('切断'),
    color: 'error',
  })
  if (!ok) return
  try {
    await api.personalConnectors.disconnect(entry.service)
    toast.add({ title: t('切断しました'), color: 'success' })
    await refresh()
  } catch (err) {
    toast.add({ title: t('エラー'), description: makeErrorMsg(err), color: 'error' })
  }
}

const statusOf = (entry: PersonalService) => {
  if (entry.status === null) return { label: t('未接続'), color: 'neutral' as const }
  if (entry.status === OAuthTokenStatus.REAUTH_REQUIRED) return { label: t('再接続が必要'), color: 'warning' as const }
  if (!entry.available) return { label: t('使えません'), color: 'neutral' as const }
  return { label: t('接続済み'), color: 'success' as const }
}

const reloadKey = ref(0)
const params = ref({})
const columns: TableColumn<AppConnector>[] = [
  { accessorKey: 'name', header: t('名前') },
  { accessorKey: 'scopeDisplay', header: t('範囲') },
  { accessorKey: 'description', header: t('説明') },
]
</script>

<template>
  <UDashboardPanel id="connectors">
    <template #header>
      <UDashboardNavbar :title="$t('Connector')" />
    </template>
    <template #body>
      <UContainer class="flex flex-col gap-8">
        <section>
          <h2 class="mb-1 font-semibold">{{ $t('個人Connector') }}</h2>
          <p class="mb-4 text-sm text-muted">
            {{
              $t(
                '自分のアカウントで接続すると、エージェントが、あなたが見られるファイル（共有されたものを含む）を検索して読めます。あなただけが使え、ほかの人には見えません',
              )
            }}
          </p>
          <div v-if="!services?.length" class="text-sm text-muted">
            {{ $t('接続できるサービスはありません。管理者が連携先を登録すると接続できます') }}
          </div>
          <div v-else class="grid gap-3 md:grid-cols-2">
            <UCard v-for="entry in services" :key="entry.service" :data-testid="`personal-connector-${entry.service}`">
              <template #header>
                <div class="flex items-center gap-2">
                  <span class="font-semibold">{{ entry.connector?.name ?? entry.serviceDisplay }}</span>
                  <UBadge :color="statusOf(entry).color" variant="subtle" size="sm">
                    {{ statusOf(entry).label }}
                  </UBadge>
                </div>
                <div v-if="entry.connector && entry.connector.name !== entry.serviceDisplay" class="text-xs text-muted">
                  {{ entry.serviceDisplay }}
                </div>
              </template>
              <div class="flex flex-col gap-2 text-sm">
                <p v-if="entry.connector?.description" class="whitespace-pre-wrap">{{ entry.connector.description }}</p>
                <p v-if="entry.status === null" class="text-muted">
                  {{ $t('会社のアカウントで接続すると、エージェントがこのサービスのファイルを読めるようになります') }}
                </p>
                <div v-if="entry.status !== null" class="text-muted">
                  {{ $t('アカウント') }}：{{ entry.accountEmail }}
                  <span v-if="entry.connected">（{{ formatDatetime(entry.connected) }}）</span>
                </div>
                <UAlert
                  v-if="entry.status === OAuthTokenStatus.REAUTH_REQUIRED"
                  color="warning"
                  variant="subtle"
                  icon="i-lucide-triangle-alert"
                  :description="$t('接続の許可が取り消されたか、期限が切れました。接続し直してください')"
                />
                <UAlert
                  v-else-if="!entry.available"
                  color="neutral"
                  variant="subtle"
                  icon="i-lucide-info"
                  :description="$t('このサービスの連携先が無効になっています。管理者に確かめてください')"
                />
              </div>
              <template #footer>
                <div class="flex flex-wrap gap-2">
                  <DBtn
                    v-if="entry.available"
                    :icon="entry.status === null ? 'i-lucide-link' : 'i-lucide-refresh-cw'"
                    :loading="connecting === entry.service"
                    :variant="entry.usable ? 'outline' : 'solid'"
                    @click="connect(entry)"
                  >
                    {{ entry.status === null ? $t('接続') : $t('接続し直す') }}
                  </DBtn>
                  <PersonalConnectorEditDialog v-if="entry.connector" :entry="entry" @saved="refresh()">
                    <template #trigger="{ on }">
                      <DBtn color="neutral" variant="outline" icon="i-lucide-pencil" v-on="on">{{ $t('編集') }}</DBtn>
                    </template>
                  </PersonalConnectorEditDialog>
                  <DBtn
                    v-if="entry.status !== null"
                    color="error"
                    variant="ghost"
                    icon="i-lucide-unlink"
                    @click="disconnect(entry)"
                  >
                    {{ $t('切断') }}
                  </DBtn>
                </div>
              </template>
            </UCard>
          </div>
        </section>

        <section>
          <h2 class="mb-1 font-semibold">{{ $t('会話で使えるConnector') }}</h2>
          <p class="mb-4 text-sm text-muted">
            <!-- `@` は vue-i18n のリンクの記法なので、文字として出すには {'@'} と書く -->
            {{ $t("所属する部門と全社のConnectorです。会話の入力欄で「{'@'}」を入力して選べます") }}
          </p>
          <DDataTable v-model:reload-key="reloadKey" :columns="columns" :fetch="api.connectors.list" :params="params">
            <template #name-cell="{ row }">
              <div class="flex flex-wrap items-center gap-1.5">
                <span>{{ row.original.name }}</span>
                <UBadge v-if="row.original.isSensitive" color="warning" variant="subtle" size="sm">
                  {{ $t('機密') }}
                </UBadge>
              </div>
            </template>
            <template #scopeDisplay-cell="{ row }">
              <div>{{ row.original.scopeDisplay }}</div>
              <div v-if="row.original.departmentInfo" class="text-xs text-muted">
                {{ row.original.departmentInfo.name }}
              </div>
            </template>
            <template #description-cell="{ row }">
              <p class="line-clamp-2 max-w-md whitespace-normal text-sm text-muted">{{ row.original.description }}</p>
            </template>
          </DDataTable>
        </section>
      </UContainer>
    </template>
  </UDashboardPanel>
</template>
