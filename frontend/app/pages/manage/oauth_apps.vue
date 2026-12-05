<script setup lang="ts">
import type { TableColumn } from '@nuxt/ui'

definePageMeta({ permission: ManagePagePermissions.OAUTH_APP })

const { hasPermission } = usePermission()
const api = useAPI()
const { t } = useI18n()
const reloadKey = ref(0)
const reload = () => (reloadKey.value = Date.now())
const params = ref({})

const columns: TableColumn<OAuthApp>[] = [
  { accessorKey: 'serviceDisplay', header: t('種類') },
  { accessorKey: 'clientId', header: t('client ID') },
  { accessorKey: 'allowedEmailDomains', header: t('許可するドメイン') },
  { accessorKey: 'isActive', header: t('有効') },
  { accessorKey: 'updated', header: t('更新日時') },
]
</script>

<template>
  <div>
    <UContainer>
      <ListPageTitle
        :title="$t('個人Connectorの連携先')"
        :description="
          $t(
            '社員が自分のファイル（Google Drive、OneDrive・SharePoint）を接続するときのOAuthのアプリを登録します。種類ごとに1つ登録でき、社員は業務画面の「Connector」で接続します',
          )
        "
      >
        <template #end>
          <OauthAppDialog v-if="hasPermission(PermissionCode.ADD_OAUTH_APP)" @saved="reload">
            <template #trigger="{ on }">
              <DBtn icon="i-lucide-plus" v-on="on">{{ $t('連携先を追加') }}</DBtn>
            </template>
          </OauthAppDialog>
        </template>
      </ListPageTitle>

      <DDataTable
        v-model:reload-key="reloadKey"
        :columns="columns"
        :fetch="api.manage.oauthApps().list"
        :params="params"
      >
        <template #serviceDisplay-cell="{ row }">
          <NuxtLink :to="`/manage/oauth_apps/${row.original.id}`" class="text-primary">
            {{ row.original.serviceDisplay }}
          </NuxtLink>
        </template>
        <template #clientId-cell="{ row }">
          <span class="font-mono">{{ row.original.clientId }}</span>
        </template>
        <template #allowedEmailDomains-cell="{ row }">{{ row.original.allowedEmailDomains.join('、') }}</template>
        <template #isActive-cell="{ row }">
          <UBadge :color="row.original.isActive ? 'success' : 'neutral'" variant="subtle">
            {{ row.original.isActive ? $t('有効') : $t('無効') }}
          </UBadge>
        </template>
        <template #updated-cell="{ row }">{{ formatDatetime(row.original.updated) }}</template>
      </DDataTable>
    </UContainer>
    <NuxtPage @changed="reload" />
  </div>
</template>
