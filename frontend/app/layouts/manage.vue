<script setup lang="ts">
// 管理画面（/manage 以下）の layout。サイドメニューは権限のある項目だけを出す（composables/manage.ts）
import type { NavigationMenuItem } from '@nuxt/ui'

const route = useRoute()
const { groups, links } = useManageMenu()

// 見出しは押せない文字にし、すべての項目を1段に並べる。畳んだときは見出しを出さない
const menu = (collapsed?: boolean): NavigationMenuItem[][] =>
  groups.value.map(({ label, children }) => [...(collapsed ? [] : [{ label, type: 'label' as const }]), ...children])

// 表示中のページに対応するメニュー項目の名前を、上部の見出しにする
const title = computed(() => links.value.find((link) => route.path.startsWith(link.to))?.label ?? '')
</script>

<template>
  <UDashboardGroup>
    <UDashboardSidebar collapsible resizable :default-size="18" :ui="{ footer: 'border-t border-default' }">
      <template #header="{ collapsed }">
        <NuxtLink to="/manage" class="flex items-center gap-2 px-3 font-semibold text-highlighted">
          <span>{{ collapsed ? 'Y' : 'Yoriki' }}</span>
          <span v-if="!collapsed" class="text-sm font-normal text-muted">{{ $t('管理') }}</span>
        </NuxtLink>
      </template>

      <template #default="{ collapsed }">
        <UNavigationMenu :items="menu(collapsed)" :collapsed="collapsed" orientation="vertical" tooltip />
      </template>

      <template #footer="{ collapsed }">
        <SidebarFooter :collapsed="collapsed">
          <DBtn
            to="/"
            variant="ghost"
            color="neutral"
            icon="i-lucide-arrow-left"
            :label="collapsed ? undefined : $t('社員の画面へ')"
            :aria-label="$t('社員の画面へ')"
            block
            :class="collapsed ? undefined : 'justify-start'"
          />
        </SidebarFooter>
      </template>
    </UDashboardSidebar>

    <UDashboardPanel>
      <template #header>
        <UDashboardNavbar :title="title">
          <template #right>
            <!-- 一覧の画面の主な操作（ListPageHeader の #end）が入る -->
            <div id="page-actions" class="flex items-center gap-2" />
          </template>
        </UDashboardNavbar>
      </template>
      <template #body>
        <slot />
      </template>
    </UDashboardPanel>
  </UDashboardGroup>
</template>
