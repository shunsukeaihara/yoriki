<script setup lang="ts">
/** Skillの名前を変える（公開の権限が要る。サーバーでも確かめる） */
const props = defineProps<{ skill: Skill }>()
const emit = defineEmits<{ updated: [value: Skill] }>()
const api = useAPI()
const toast = useToast()
const { t } = useI18n()
const open = defineModel<boolean>('open', { default: false })

const form = ref({ name: '' })

const { onSubmit, loading, errors } = createSubmit({
  form,
  fn: (data) => api.skills(props.skill.id).patch(data),
  onSuccess: (result) => {
    emit('updated', result)
    open.value = false
    toast.add({ title: t('保存しました'), color: 'success' })
  },
  onError: (err) => toast.add({ title: t('エラー'), description: makeErrorMsg(err), color: 'error' }),
})

// 開くたびに、今のSkillの状態から始める
watch(open, (value) => {
  if (!value) return
  form.value = { name: props.skill.name }
  errors.value = {}
})
</script>

<template>
  <DDialog v-model:open="open">
    <template #header>{{ $t('名前を変更') }}</template>
    <template #content>
      <DFormStack>
        <DFormAlert :errors="errors" />
        <DTextField
          v-model="form.name"
          :label="$t('名前')"
          required
          :hint="$t('会話で / で指定するときの名前も変わります')"
          :error-messages="errors.name"
        />
      </DFormStack>
    </template>
    <template #footer="{ closeDialog }">
      <DBtn color="neutral" variant="ghost" @click="closeDialog()">{{ $t('キャンセル') }}</DBtn>
      <DBtn :disabled="!form.name.trim()" :loading="loading" @click="onSubmit">{{ $t('更新') }}</DBtn>
    </template>
  </DDialog>
</template>
