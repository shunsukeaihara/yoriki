<script setup lang="ts">
/**
 * タスクの中身の編集（design.md §4.1・§11.9）。保存すると新しい版ができ、次のRunから使う。保存では編集を始めた時点の
 * version を送り、その間に他の人が版を作っていたら409になる。範囲と部門は変えられない。
 *
 * 選べるSkill・Connector・通知先は、タスクの範囲で決まる候補のAPIから読む（authorization.md §5.4・§7.2）。Skillの
 * 宣言したConnector・Toolとの組合せ、機密とモデル、通知の条件は、保存のときにサーバーが確かめて項目ごとに返す
 */
const props = defineProps<{ task: TaskDetail }>()
const api = useAPI()
const toast = useToast()
const { t } = useI18n()
const emit = defineEmits<{ updated: [value: TaskDetail]; failed: [error: unknown] }>()

/** 版に入る項目。今の版（タスク）からも、以前の版からも作る */
const toContent = (source: TaskDetail | TaskRevisionDetail) => ({
  description: source.description,
  promptTemplate: source.promptTemplate,
  inputs: toInputRows(source.inputs),
  skills: (source.skills ?? []).map((s) => ({ ...s })),
  connectors: [...(source.connectors ?? [])],
  modelProfile: source.modelProfile,
  effort: source.effort,
  handlesSensitiveData: source.handlesSensitiveData,
  outputSchema: schemaToText(source.outputSchema),
  destination: source.destination ?? null,
  notifyEvents: [...(source.notifyEvents ?? [])] as string[],
  notifyContent: source.notifyContent as NotifyContentEnum,
  notificationInstructions: source.notificationInstructions ?? '',
  interactionDestination: source.interactionDestination ?? null,
})
const toForm = (task: TaskDetail) => ({
  name: task.name,
  budgetDepartment: task.budgetDepartment ?? null,
  ...toContent(task),
  hourlyRunsLimit: task.hourlyRunsLimit ?? null,
  concurrentRunsLimit: task.concurrentRunsLimit ?? null,
  runCostLimit: task.runCostLimit ?? null,
  changeReason: '',
})
const form = ref(toForm(props.task))
const saved = ref(JSON.stringify(form.value))
const version = ref(props.task.version ?? 0)
// 名前は版の外にあり、名前だけの変更では版が増えないので、変えたときだけ送る（古い画面から、別の人が変えた名前を
// 黙って戻さないように）
const savedName = ref(props.task.name)
// 個人タスクの予算を計上する部門も版の外にあり、変えたときだけ送る（design.md §9.1）
const savedBudgetDepartment = ref(props.task.budgetDepartment ?? null)
// 実行の上限も版の外にあり、変えたときだけ送る（design.md §9.3・§9.4）
const savedLimits = ref({
  hourlyRunsLimit: props.task.hourlyRunsLimit ?? null,
  concurrentRunsLimit: props.task.concurrentRunsLimit ?? null,
  runCostLimit: props.task.runCostLimit ?? null,
})
const budgetDepartments = useBudgetDepartments()
const budgetDepartmentItems = computed(() => {
  const items = budgetDepartments.items.value
  const current = props.task.budgetDepartmentInfo
  if (current && !items.some((i) => i.value === current.id))
    return [{ value: current.id, title: t('{name}（所属していません）', { name: current.name }) }, ...items]
  return items
})
const showBudgetDepartment = computed(
  () =>
    props.task.scope === TaskScope.PERSONAL &&
    (budgetDepartments.choosable.value || budgetDepartmentItems.value.length > budgetDepartments.items.value.length),
)

// 上限を空にしたときに従う値（基盤の既定と、計上先の予算の1回の上限）
const limitDefaults = computed(() => props.task.limitDefaults)
const limitHint = (lead: string, value: string | null): string =>
  lead +
  (value === null
    ? t('空なら無制限です。0なら本番の実行を受け付けません')
    : t('空なら既定（{value}）に従います。0なら本番の実行を受け付けません', { value }))
const hourlyHint = computed(() => {
  const value = limitDefaults.value.hourlyRuns
  return limitHint(t('直近1時間に受け付けた数で数えます。'), value === null ? null : t('{count}回', { count: value }))
})
const concurrentHint = computed(() => {
  const value = limitDefaults.value.concurrentRuns
  return limitHint(t('確認待ちの実行は数えません。'), value === null ? null : t('{count}件', { count: value }))
})
const runCostHint = computed(() =>
  limitDefaults.value.runCost === null
    ? t('修正チャットの実行にも効きます。空なら無制限です')
    : t('修正チャットの実行にも効きます。計上先の予算の上限（{amount}）以下にでき、空ならそれに従います', {
        amount: formatUsd(limitDefaults.value.runCost, ''),
      }),
)

// 編集欄に読み込んだ以前の版（design.md §11.9）。候補にない（今は使えない）Skill・Connector・出口・モデルの名前を引く
const restored = ref<TaskRevisionDetail | null>(null)

/** 中身を入れ直す（保存の後、最新の状態を読み込んだ後） */
const reset = (task: TaskDetail = props.task) => {
  form.value = toForm(task)
  saved.value = JSON.stringify(form.value)
  version.value = task.version ?? 0
  savedName.value = task.name
  savedBudgetDepartment.value = task.budgetDepartment ?? null
  savedLimits.value = {
    hourlyRunsLimit: task.hourlyRunsLimit ?? null,
    concurrentRunsLimit: task.concurrentRunsLimit ?? null,
    runCostLimit: task.runCostLimit ?? null,
  }
  errors.value = {}
  restored.value = null
  loadChoices()
}
/** 以前の版の中身を読み込む。保存するまでタスクは変わらない。保存していない変更は捨てる（親が確かめる） */
const restore = (revision: TaskRevisionDetail) => {
  reset()
  restored.value = revision
  form.value = {
    ...form.value,
    ...toContent(revision),
    changeReason: t('版 {number} の中身に戻す', { number: revision.number }),
  }
}
const dirty = computed(() => JSON.stringify(form.value) !== saved.value)

// 候補。タスクの範囲で決まり、範囲は変わらないので最初に読む
const choiceParams = taskChoiceParams(props.task)
const { items: skillChoices, fetchAll: fetchSkills } = useFetchAll(() => api.tasks().skillChoices(choiceParams))
const { items: connectorChoices, fetchAll: fetchConnectors } = useFetchAll(() =>
  api.tasks().connectorChoices(choiceParams),
)
// 結果の通知の出口と、対話の出口（Slack等のチャネル。design.md §4.6）は、候補を分けて読む
const { items: destinationChoices, fetchAll: fetchDestinations } = useFetchAll(() =>
  api.destinations.list({ ...choiceParams, channel: false }),
)
const { items: interactionChoices, fetchAll: fetchInteractionDestinations } = useFetchAll(() =>
  api.destinations.list({ ...choiceParams, channel: true }),
)
const models = ref<AppModelProfile[]>([])
// 候補は、開いたときと、タスクを読み直したとき（保存・最新の状態の読み込み）に読む（その間に公開された版等を出す）
const loadChoices = async () => {
  try {
    await Promise.all([
      fetchSkills(),
      fetchConnectors(),
      fetchDestinations(),
      fetchInteractionDestinations(),
      api.modelProfiles.list().then((list) => (models.value = list)),
    ])
  } catch (err) {
    toast.add({ title: t('エラー'), description: makeErrorMsg(err), color: 'error' })
  }
}
onMounted(loadChoices)

const connectorItems = computed(() => {
  const items = connectorChoices.value.map((c) => ({
    value: c.id,
    title: c.isSensitive ? `${c.name}（${t('機密')}）` : c.name,
    description: c.description,
  }))
  // 候補にない（無効・削除・範囲の外になった）登録済みのものも、外せるように出す
  for (const info of [...props.task.connectorsInfo, ...(restored.value?.connectorsInfo ?? [])]) {
    if (!items.some((i) => i.value === info.id) && form.value.connectors.includes(info.id))
      items.push({ value: info.id, title: `${info.name}（${t('このタスクでは使えません')}）`, description: '' })
  }
  return items
})

const model = computed(() => models.value.find((m) => m.id === form.value.modelProfile))
const modelItems = computed(() => {
  const items = models.value.map((m) => ({
    value: m.id,
    title: m.isLocal ? `${m.name}（${t('ローカルLLM')}）` : m.name,
  }))
  for (const current of [props.task.modelProfileInfo, restored.value?.modelProfileInfo])
    if (current && !items.some((i) => i.value === current.id)) items.push({ value: current.id, title: current.name })
  return items
})
const effortItems = computed(() => [
  { value: '', title: t('モデルの既定') },
  ...(model.value?.effortValues ?? []).map((value) => ({ value, title: value })),
])
watch(
  () => form.value.modelProfile,
  () => {
    // 新しいモデルが受け付けないeffortは既定に戻す
    if (model.value && form.value.effort && !model.value.effortValues.includes(form.value.effort))
      form.value.effort = ''
  },
)

/** 出口の選択肢。候補にない（停止・削除・範囲の外になった）登録済みのものも、外せるように出す */
const destinationItemsOf = (choices: DestinationChoice[], registered: (DestinationChoice | null | undefined)[]) => {
  const items = choices.map((d) => ({
    value: d.id,
    title: d.allowsSensitiveResults ? `${d.name}（${t('機密の結果を送れます')}）` : d.name,
  }))
  for (const current of registered)
    if (current && !items.some((i) => i.value === current.id))
      items.push({ value: current.id, title: `${current.name}（${t('このタスクでは使えません')}）` })
  return items
}
const destinationItems = computed(() =>
  destinationItemsOf(destinationChoices.value, [props.task.destinationInfo, restored.value?.destinationInfo]),
)
const interactionItems = computed(() =>
  destinationItemsOf(interactionChoices.value, [
    props.task.interactionDestinationInfo,
    restored.value?.interactionDestinationInfo,
  ]),
)
watch(
  () => form.value.destination,
  (value) => {
    if (!value) form.value.notifyEvents = []
  },
)

// 通知の書き方は、完了の通知に業務結果を載せるときだけ使う（サーバーでも確かめる）
const canUseNotificationInstructions = computed(
  () =>
    Boolean(form.value.destination) &&
    form.value.notifyEvents.includes(NotifyEvent.COMPLETED) &&
    form.value.notifyContent !== NotifyContent.STATUS,
)

// JSONとして読めるかだけを入力中に示す。JSON Schemaとして正しいかはサーバーが確かめる
const outputSchema = computed(() => parseSchemaText(form.value.outputSchema, t))

const { onSubmit, loading, errors } = createSubmit({
  form,
  fn: (data) =>
    api.tasks(props.task.id).patch({
      version: version.value,
      ...(data.name !== savedName.value ? { name: data.name } : {}),
      ...(data.budgetDepartment !== savedBudgetDepartment.value ? { budgetDepartment: data.budgetDepartment } : {}),
      ...(data.hourlyRunsLimit !== savedLimits.value.hourlyRunsLimit ? { hourlyRunsLimit: data.hourlyRunsLimit } : {}),
      ...(data.concurrentRunsLimit !== savedLimits.value.concurrentRunsLimit
        ? { concurrentRunsLimit: data.concurrentRunsLimit }
        : {}),
      ...(data.runCostLimit !== savedLimits.value.runCostLimit ? { runCostLimit: data.runCostLimit } : {}),
      description: data.description,
      promptTemplate: data.promptTemplate,
      inputs: fromInputRows(data.inputs),
      skills: data.skills,
      connectors: data.connectors,
      modelProfile: data.modelProfile,
      effort: data.effort,
      handlesSensitiveData: data.handlesSensitiveData,
      outputSchema: outputSchema.value.value,
      destination: data.destination,
      notifyEvents: data.destination ? (data.notifyEvents as NotifyEventEnum[]) : [],
      notifyContent: data.notifyContent,
      notificationInstructions: data.notificationInstructions,
      interactionDestination: data.interactionDestination,
      changeReason: data.changeReason,
    }),
  onSuccess: (result) => {
    reset(result)
    emit('updated', result)
    toast.add({
      title:
        result.version === props.task.version
          ? t('保存しました')
          : t('版 {number} を作りました', { number: result.version }),
      color: 'success',
    })
  },
  onError: (err) => {
    emit('failed', err)
    toast.add({ title: t('エラー'), description: makeErrorMsg(err), color: 'error' })
  },
})

const canPost = computed(
  () =>
    dirty.value &&
    Boolean(form.value.name.trim()) &&
    Boolean(form.value.promptTemplate.trim()) &&
    !outputSchema.value.error,
)

defineExpose({ onSubmit, loading, canPost, dirty, reset, restore })
</script>

<template>
  <DFormStack>
    <DFormAlert :errors="errors" />
    <DTextField v-model="form.name" :label="$t('名前')" required :error-messages="errors.name" />
    <DSelect
      v-if="showBudgetDepartment"
      v-model="form.budgetDepartment"
      :label="$t('予算を計上する部門')"
      :hint="$t('このタスクの実行は、この部門の予算に入ります。版の外にあり、次の実行から使います')"
      :items="budgetDepartmentItems"
      :error-messages="errors.budgetDepartment"
    />
    <DTextarea
      v-model="form.description"
      :label="$t('説明')"
      :hint="$t('何をするタスクか。管理する人が一覧で見分けるのに使います')"
      :error-messages="errors.description"
      class="max-w-none"
    />

    <DFormSection :title="$t('依頼')">
      <DTextarea
        v-model="form.promptTemplate"
        :label="$t('依頼文')"
        required
        :rows="6"
        :hint="
          $t('Runの最初の依頼文です。{example} と書くと、入力の値を文字として埋め込みます', {
            example: '{{ inputs.名前 }}',
          })
        "
        :error-messages="errors.promptTemplate"
        class="max-w-none"
        :ui="{ base: 'font-mono' }"
      />
    </DFormSection>

    <TaskInputsField v-model="form.inputs" :errors="errors.inputs" />

    <DFormSection
      :title="$t('使うもの')"
      :description="
        $t(
          'ここで選んだSkillとConnectorを使うよう、エージェントに指示します。エージェントが使える範囲はタスクの範囲で決まり、必要ならほかのものも探して使います',
        )
      "
    >
      <TaskSkillsField
        v-model="form.skills"
        :label="$t('Skill')"
        :hint="$t('版を固定します。Skillが新しい版を公開しても、タスクを保存し直すまで変わりません')"
        :choices="skillChoices"
        :info="[...task.skillsInfo, ...(restored?.skillsInfo ?? [])]"
        :error-messages="flattenRowErrors(errors.skills)"
      />
      <DSelect
        v-model="form.connectors"
        :label="$t('Connector')"
        :hint="$t('使うよう指示するConnectorを選びます。タスクの範囲のConnectorは、選ばなくても使えます')"
        :items="connectorItems"
        multiple
        clearable
        searchable
        :error-messages="errors.connectors"
      />
    </DFormSection>

    <DFormSection :title="$t('モデル')">
      <DSelect
        v-model="form.modelProfile"
        :label="$t('モデル')"
        required
        :items="modelItems"
        :error-messages="errors.modelProfile"
      />
      <DSelect
        v-if="model?.effortValues.length"
        v-model="form.effort"
        :label="$t('effort')"
        :items="effortItems"
        :error-messages="errors.effort"
      />
      <DCheckbox
        v-model="form.handlesSensitiveData"
        :label="$t('個人情報・機密情報を扱う')"
        :hint="
          $t(
            '機密のSkill・Connectorを使えるようになり、ローカルLLMのモデルだけを使います。結果は、機密の結果を送ってよい通知先にだけ送ります',
          )
        "
        :error-messages="errors.handlesSensitiveData"
      />
      <DTextarea
        v-model="form.outputSchema"
        :label="$t('業務結果のSchema')"
        :hint="
          $t(
            'JSON Schemaで書きます。空ならSkillのものを使います。ファイルの項目（format: file）は、通知先へ渡す成果物を指します',
          )
        "
        :rows="4"
        :error-messages="outputSchema.error ? [outputSchema.error] : errors.outputSchema"
        class="max-w-none"
        :ui="{ base: 'font-mono' }"
      />
    </DFormSection>

    <DFormSection
      :title="$t('結果の通知')"
      :description="
        $t(
          '通知先は連携の管理者が登録したものから選びます。Webhookの入口があるタスクは、失敗の通知か対話の出口が必要です',
        )
      "
    >
      <DSelect
        v-model="form.destination"
        :label="$t('通知先')"
        :items="destinationItems"
        clearable
        :placeholder="$t('通知しない')"
        :error-messages="errors.destination"
      />
      <template v-if="form.destination">
        <DCheckboxGroup
          v-model="form.notifyEvents"
          :label="$t('通知するとき')"
          :items="notifyEventItems(t)"
          orientation="horizontal"
          :error-messages="errors.notifyEvents"
        />
        <DRadioGroup
          v-model="form.notifyContent"
          :label="$t('通知の内容')"
          :items="notifyContentItems(t)"
          :error-messages="errors.notifyContent"
        />
        <DTextarea
          v-if="canUseNotificationInstructions || form.notificationInstructions"
          v-model="form.notificationInstructions"
          :label="$t('通知の書き方')"
          :rows="4"
          :hint="
            $t(
              '完了の通知に載せる文章と、渡す成果物の選び方を書きます（任意）。業務の最後に、エージェントがこれに従って通知の文章を作ります。空なら決まった形で送ります',
            )
          "
          :error-messages="errors.notificationInstructions"
          class="max-w-none"
        />
      </template>
    </DFormSection>

    <DFormSection :title="$t('対話の出口')">
      <DSelect
        v-model="form.interactionDestination"
        :label="$t('対話の出口')"
        :items="interactionItems"
        clearable
        :placeholder="$t('使わない')"
        :hint="
          $t(
            'Slackのチャネルで、作業中の質問に答えてもらい、完了を報告します。チャネルの参加者が質問と結果を見られることを確かめてから選んでください。',
          )
        "
        :error-messages="errors.interactionDestination"
      />
    </DFormSection>

    <DFormSection
      :title="$t('実行の上限')"
      :description="
        $t(
          'このタスクの本番の実行（入口・手動実行・チャットからの起動）を受け付ける数を抑えます。達している間は受け付けを断り、動いている実行は止めません。上限に達したら、タスクを管理できる人に1日1回知らせます。修正チャットの実行は数えません。版の外にあり、保存するとすぐに使います',
        )
      "
    >
      <DNumberField
        v-model="form.hourlyRunsLimit"
        :label="$t('1時間あたりの実行回数の上限')"
        :hint="hourlyHint"
        :min="0"
        :error-messages="errors.hourlyRunsLimit"
      />
      <DNumberField
        v-model="form.concurrentRunsLimit"
        :label="$t('同時実行数の上限')"
        :hint="concurrentHint"
        :min="0"
        :error-messages="errors.concurrentRunsLimit"
      />
      <DDecimalField
        v-model="form.runCostLimit"
        :label="$t('1回の実行の金額の上限（米ドル）')"
        :hint="runCostHint"
        :decimal-places="2"
        :min="0.01"
        :error-messages="errors.runCostLimit"
      />
    </DFormSection>

    <DTextField
      v-model="form.changeReason"
      :label="$t('変更の理由')"
      :hint="$t('版の履歴に残します（任意）')"
      :error-messages="errors.changeReason"
    />
  </DFormStack>
</template>
