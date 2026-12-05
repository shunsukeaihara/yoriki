<script setup lang="ts">
/** 会話のタイトルを変える。空には戻せない（サーバーでも確かめる） */
const props = defineProps<{ conversation: Conversation }>()
const emit = defineEmits<{ updated: [value: Conversation] }>()
const open = defineModel<boolean>('open', { default: false })
const api = useAPI()
const toast = useToast()
const { t } = useI18n()

const form = ref({ title: '' })
watch(open, (value) => {
  if (!value) return
  form.value = { title: props.conversation.title ?? '' }
  errors.value = {}
})

const { onSubmit, loading, errors } = createSubmit({
  form,
  fn: (data) => api.conversations(props.conversation.id).patch(data),
  onSuccess: (result) => {
    emit('updated', result)
    open.value = false
    toast.add({ title: t('保存しました'), color: 'success' })
  },
  onError: (err) => toast.add({ title: t('エラー'), description: makeErrorMsg(err), color: 'error' }),
})
</script>

<template>
  <DDialog v-model:open="open">
    <template #header>{{ $t('タイトルを変更') }}</template>
    <template #content>
      <form @submit.prevent="form.title.trim() && onSubmit()">
        <DFormStack>
          <DFormAlert :errors="errors" />
          <DTextField
            v-model="form.title"
            :label="$t('タイトル')"
            required
            :maxlength="200"
            autofocus
            :error-messages="errors.title"
          />
        </DFormStack>
      </form>
    </template>
    <template #footer>
      <DBtn color="neutral" variant="ghost" @click="open = false">{{ $t('キャンセル') }}</DBtn>
      <DBtn :disabled="!form.title.trim()" :loading="loading" @click="onSubmit">{{ $t('更新') }}</DBtn>
    </template>
  </DDialog>
</template>
