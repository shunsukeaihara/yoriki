<script setup lang="ts">
/**
 * 画面の上部の「…」のメニュー。毎回は使わない操作（停止・削除・名前の変更等）をまとめ、主な操作だけを表に残す。
 * 危険な操作は color: 'error' を付け、押した後に確認ダイアログを出す
 */
import type { DropdownMenuItem } from '@nuxt/ui'

defineProps<{ items: DropdownMenuItem[] | DropdownMenuItem[][]; loading?: boolean }>()
</script>

<template>
  <UDropdownMenu :items="items" :content="{ align: 'end' }">
    <DBtn icon="i-lucide-ellipsis" color="neutral" variant="ghost" :loading="loading" :aria-label="$t('メニュー')" />
  </UDropdownMenu>
</template>
