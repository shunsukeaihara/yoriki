<script setup lang="ts">
// サイドバーの会話の一覧。Run の状態が変わったら、ログインユーザー宛ての通知で読み直す
defineProps<{ collapsed?: boolean }>()
const store = useConversationListStore()
const route = useRoute()
const toast = useToast()
const { t } = useI18n()

onMounted(async () => {
  try {
    await store.reload()
  } catch (err) {
    toast.add({ title: t('会話の一覧を読めませんでした'), description: makeErrorMsg(err), color: 'error' })
  }
})
useUserEvents(
  (event) => {
    // 一覧に出ない会話（評価・タスクの Run の会話）は読み直さない
    if (event.type === 'run.status' && event.listed) store.refreshOne(event.conversation)
  },
  {
    // 通知は保存しないので、切れていた間に変わった分は一覧ごと読み直す
    onReconnect: () => store.reload().catch(() => {}),
  },
)

const currentId = computed(() => route.params.conversationId as string | undefined)

const toggleArchived = async () => {
  try {
    await store.showArchived(!store.archived)
  } catch (err) {
    toast.add({ title: t('会話の一覧を読めませんでした'), description: makeErrorMsg(err), color: 'error' })
  }
}
</script>

<template>
  <div v-if="!collapsed" class="grid grid-cols-1 gap-1">
    <div class="flex h-8 min-w-0 items-center justify-between gap-2 ps-3">
      <span class="text-xs font-medium whitespace-nowrap text-muted">{{
        store.archived ? $t('アーカイブ') : $t('会話')
      }}</span>
      <DBtn
        size="sm"
        variant="ghost"
        color="neutral"
        :icon="store.archived ? 'i-lucide-arrow-left' : 'i-lucide-archive'"
        :aria-label="store.archived ? $t('会話の一覧へ戻る') : $t('アーカイブを見る')"
        :title="store.archived ? $t('会話の一覧へ戻る') : $t('アーカイブを見る')"
        @click="toggleArchived"
      />
    </div>
    <p v-if="store.archived && !store.loading && store.items.length === 0" class="px-3 py-1 text-sm text-muted">
      {{ $t('アーカイブした会話はありません') }}
    </p>
    <NuxtLink
      v-for="conversation in store.items"
      :key="conversation.id"
      :to="`/conversations/${conversation.id}`"
      :class="[
        'flex h-8 items-center gap-2 rounded-md px-3 text-sm hover:bg-elevated',
        conversation.id === currentId ? 'bg-elevated font-medium text-highlighted' : 'text-default',
      ]"
    >
      <UIcon
        v-if="conversation.task"
        name="i-lucide-messages-square"
        class="size-4 shrink-0 text-muted"
        :aria-label="$t('修正チャット')"
      />
      <span class="flex-1 truncate">{{ conversation.title || $t('新しい会話') }}</span>
      <UIcon
        v-if="conversation.handlesSensitiveData"
        name="i-lucide-shield"
        class="size-4 shrink-0 text-muted"
        :aria-label="$t('個人情報・機密情報を扱う')"
      />
      <UIcon
        v-if="conversation.activeRun?.status === RunStatus.WAITING_USER"
        name="i-lucide-message-circle-question"
        class="size-4 shrink-0 text-warning"
        :aria-label="conversation.activeRun.statusDisplay"
      />
      <UIcon
        v-else-if="conversation.activeRun"
        name="i-lucide-loader-circle"
        class="size-4 shrink-0 animate-spin text-info"
        :aria-label="conversation.activeRun.statusDisplay"
      />
    </NuxtLink>
    <DBtn
      v-if="store.hasMore"
      variant="link"
      color="neutral"
      :loading="store.loading"
      class="justify-start"
      @click="store.loadMore()"
    >
      {{ $t('さらに表示') }}
    </DBtn>
  </div>
</template>
