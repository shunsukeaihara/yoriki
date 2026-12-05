<script setup lang="ts">
/** 個人Connectorの名前と説明の変更。説明はエージェントがConnectorを選ぶときに読む */
import DDialog from '../common/DDialog.vue'

const props = defineProps<{ entry: PersonalService }>()
const emit = defineEmits<{ saved: [value: PersonalService] }>()

const api = useAPI()
const toast = useToast()
const { t } = useI18n()
const dialog = ref<InstanceType<typeof DDialog> | null>(null)
const form = ref({ name: '', description: '' })

// 開くたびに今の値にし、前回の入力やエラーを残さない
const onOpen = (open: boolean) => {
  if (!open) return
  form.value = { name: props.entry.connector?.name ?? '', description: props.entry.connector?.description ?? '' }
  errors.value = {}
}

const { onSubmit, loading, errors } = createSubmit({
  form,
  fn: (data) => api.personalConnectors.patch(props.entry.service, data),
  onSuccess: (result) => {
    emit('saved', result)
    toast.add({ title: t('保存しました'), color: 'success' })
    dialog.value?.closeDialog()
  },
  onError: (err) => toast.add({ title: t('エラー'), description: makeErrorMsg(err), color: 'error' }),
})
</script>

<template>
  <DDialog ref="dialog" @update:open="onOpen">
    <template #trigger="{ on }">
      <slot name="trigger" :on="on" />
    </template>
    <template #header>{{ $t('個人Connectorを編集') }}</template>
    <template #content>
      <DFormStack>
        <DFormAlert :errors="errors" />
        <DTextField v-model="form.name" :label="$t('名前')" required :error-messages="errors.name" />
        <DTextarea
          v-model="form.description"
          :label="$t('説明')"
          :hint="$t('エージェントが、どのConnectorを使うかを決めるときに読みます')"
          :error-messages="errors.description"
        />
      </DFormStack>
    </template>
    <template #footer="{ closeDialog }">
      <DBtn color="neutral" variant="ghost" @click="closeDialog()">{{ $t('キャンセル') }}</DBtn>
      <DBtn :disabled="!form.name.trim()" :loading="loading" @click="onSubmit()">{{ $t('保存') }}</DBtn>
    </template>
  </DDialog>
</template>
