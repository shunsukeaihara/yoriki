<script setup lang="ts">
/**
 * 署名の入口の秘密の作り直し（design.md §4.2）。送り元が作った秘密を貼るか、空のままにしてYorikiに作らせる（作った秘密は
 * 応答で一度だけ返る）。前の秘密はすぐに使えなくなる
 */
const props = defineProps<{ binding: TriggerBinding }>()
const emit = defineEmits<{ rotated: [value: TriggerBindingKey] }>()
const api = useAPI()
const toast = useToast()
const { t } = useI18n()

const open = defineModel<boolean>('open', { default: false })
const form = ref({ secret: '' })

const { onSubmit, loading, errors } = createSubmit({
  form,
  fn: (f) =>
    api
      .tasks(props.binding.task)
      .triggers(props.binding.id)
      .rotateKey({ secret: f.secret || undefined }), // 秘密は前後の空白も含めてそのまま送る
  onSuccess: (result) => {
    emit('rotated', result)
    toast.add({ title: t('署名の秘密を作り直しました'), color: 'success' })
    open.value = false
  },
  onError: (err) => toast.add({ title: t('エラー'), description: makeErrorMsg(err), color: 'error' }),
})

// 開くたびに空の欄から始める
watch(open, (value) => {
  if (!value) return
  form.value = { secret: '' }
  errors.value = {}
})
</script>

<template>
  <DDialog v-model:open="open" :dismissible="!loading" :close="!loading">
    <template #header>{{ $t('署名の秘密を作り直す') }}</template>
    <template #content>
      <DFormStack>
        <DFormAlert :errors="errors" />
        <p class="text-sm">
          {{ $t('前の秘密はすぐに使えなくなります。送り元の設定を新しい秘密に変えるまで、要求は401で断ります') }}
        </p>
        <DTextField
          v-model="form.secret"
          type="password"
          autocomplete="off"
          :label="$t('送り元が作った秘密')"
          :hint="
            binding.auth === TriggerAuth.STANDARD_WEBHOOKS
              ? $t('whsec_ で始まる秘密です。空ならYorikiが作り、一度だけ表示します')
              : $t('16文字以上。空ならYorikiが作り、一度だけ表示します')
          "
          :error-messages="errors.secret"
          data-testid="trigger-secret"
        />
      </DFormStack>
    </template>
    <template #footer="{ closeDialog }">
      <DBtn color="neutral" variant="ghost" :disabled="loading" @click="closeDialog()">{{ $t('キャンセル') }}</DBtn>
      <DBtn :loading="loading" @click="onSubmit">{{ $t('作り直す') }}</DBtn>
    </template>
  </DDialog>
</template>
