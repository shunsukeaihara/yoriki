<script setup lang="ts">
/** サイドバーの下の欄。ログイン中の人と、業務画面・管理画面の行き来（#default）、ログアウト */
defineProps<{ collapsed?: boolean }>()
const account = useAccountStore()
</script>

<template>
  <div class="flex w-full min-w-0 flex-col gap-1">
    <span v-if="account.user && !collapsed" class="truncate px-3 py-1 text-xs text-muted">
      {{ account.user.displayName || account.user.email }}
    </span>
    <slot />
    <DBtn
      variant="ghost"
      color="neutral"
      icon="i-lucide-log-out"
      :label="collapsed ? undefined : $t('ログアウト')"
      :aria-label="$t('ログアウト')"
      block
      :class="collapsed ? undefined : 'justify-start'"
      @click="account.logout()"
    />
  </div>
</template>
