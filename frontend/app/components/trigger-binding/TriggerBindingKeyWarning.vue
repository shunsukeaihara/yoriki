<script setup lang="ts">
/**
 * 鍵・署名の秘密を作った人がタスクを管理できない入口の警告（自動では止めない。authorization.md §5.5）。作り直すと消える
 */
const props = defineProps<{ createdBy: MinimumUser | null; signature?: boolean }>()
const { t } = useI18n()
const description = computed(() => {
  if (props.signature)
    return props.createdBy
      ? t(
          '署名の秘密を設定した {name} さんは、今はこのタスクを管理できません。手元に秘密が残っているおそれがあります。秘密を作り直すかを確かめてください',
          { name: props.createdBy.displayName || props.createdBy.email },
        )
      : t('この秘密を誰が設定したかの記録がありません。秘密を作り直すかを確かめてください')
  return props.createdBy
    ? t(
        '鍵を作った {name} さんは、今はこのタスクを管理できません。手元に鍵が残っているおそれがあります。鍵を作り直すかを確かめてください',
        { name: props.createdBy.displayName || props.createdBy.email },
      )
    : t('この鍵を誰が作ったかの記録がなく、誰の手元にあるか分かりません。鍵を作り直すかを確かめてください')
})
</script>

<template>
  <UAlert
    color="warning"
    variant="subtle"
    icon="i-lucide-key-round"
    :title="signature ? $t('署名の秘密の作り直しを確かめてください') : $t('鍵の作り直しを確かめてください')"
    :description="description"
  />
</template>
