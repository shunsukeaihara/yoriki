<script setup lang="ts">
// 社員の画面の layout。サイドバーに会話の一覧を出す
import type { NavigationMenuItem } from '@nuxt/ui'

const { t } = useI18n()
const route = useRoute()
// 管理画面のメニューに表示できる項目があるときだけ、管理画面への入口を出す
const { links: manageLinks } = useManageMenu()

// 今いる画面の項目を示す（詳細の画面でも、その一覧の項目を示す）
const items = computed<NavigationMenuItem[]>(() =>
  [
    { label: t('Skill'), icon: 'i-lucide-book-open-check', to: '/skills' },
    { label: t('タスク'), icon: 'i-lucide-workflow', to: '/tasks' },
    { label: t('Connector'), icon: 'i-lucide-cable', to: '/connectors' },
    { label: t('実行履歴'), icon: 'i-lucide-history', to: '/runs' },
    { label: t('利用量'), icon: 'i-lucide-wallet', to: '/usage' },
  ].map((item) => ({ ...item, active: route.path === item.to || route.path.startsWith(`${item.to}/`) })),
)
</script>

<template>
  <UDashboardGroup>
    <UDashboardSidebar collapsible resizable :default-size="18" :ui="{ footer: 'border-t border-default' }">
      <template #header="{ collapsed }">
        <NuxtLink to="/conversations" class="px-3 font-semibold text-highlighted">
          {{ collapsed ? 'Y' : 'Yoriki' }}
        </NuxtLink>
        <NotificationBell v-if="!collapsed" class="ms-auto" />
      </template>

      <template #default="{ collapsed }">
        <DBtn
          to="/conversations"
          icon="i-lucide-square-pen"
          :label="collapsed ? undefined : $t('新しい会話')"
          :aria-label="$t('新しい会話')"
          color="neutral"
          variant="outline"
          block
          active-color="neutral"
          active-variant="outline"
          :class="collapsed ? undefined : 'justify-start'"
        />
        <NotificationBell v-if="collapsed" />
        <UNavigationMenu :items="items" :collapsed="collapsed" orientation="vertical" tooltip />
        <ConversationList :collapsed="collapsed" />
      </template>

      <template #footer="{ collapsed }">
        <SidebarFooter :collapsed="collapsed">
          <DBtn
            v-if="manageLinks.length > 0"
            to="/manage"
            variant="ghost"
            color="neutral"
            icon="i-lucide-settings"
            :label="collapsed ? undefined : $t('管理')"
            :aria-label="$t('管理')"
            block
            :class="collapsed ? undefined : 'justify-start'"
          />
        </SidebarFooter>
      </template>
    </UDashboardSidebar>

    <slot />
  </UDashboardGroup>
</template>
