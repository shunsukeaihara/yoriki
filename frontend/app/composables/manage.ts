import type { NavigationMenuItem } from '@nuxt/ui'

/** ページへのリンク */
export type ManageMenuLink = NavigationMenuItem & {
  label: string
  to: string
  /** 項目を表示するのに必要な権限コード。配列はいずれか1つ。リンク先のページの definePageMeta と同じにする */
  permission: PermissionCode | PermissionCode[]
}
/** 項目をまとめる見出し。表示できる子が1つもなければ出さない */
export type ManageMenuGroup = NavigationMenuItem & { label: string; children: ManageMenuItem[] }
export type ManageMenuItem = ManageMenuLink | ManageMenuGroup

/** 管理画面のページに入れるpermission（見るか変えるか。authorization.md §10）。リンク先の definePageMeta と同じにする */
export const ManagePagePermissions = {
  LLM_CONNECTION: [PermissionCode.VIEW_LLM_CONNECTION, PermissionCode.CHANGE_LLM_CONNECTION],
  MODEL_PROFILE: [PermissionCode.VIEW_MODEL_PROFILE, PermissionCode.CHANGE_MODEL_PROFILE],
  RUNTIME_PROFILE: [PermissionCode.VIEW_RUNTIME_PROFILE, PermissionCode.CHANGE_RUNTIME_PROFILE],
  DATABASE_CONNECTION: [PermissionCode.VIEW_DATABASE_CONNECTION, PermissionCode.CHANGE_DATABASE_CONNECTION],
  CONNECTOR: [PermissionCode.VIEW_CONNECTOR, PermissionCode.CHANGE_CONNECTOR],
  OAUTH_APP: [PermissionCode.VIEW_OAUTH_APP, PermissionCode.CHANGE_OAUTH_APP],
  TRIGGER_BINDING: [PermissionCode.VIEW_TRIGGER_BINDING],
  DESTINATION: [PermissionCode.VIEW_DESTINATION, PermissionCode.CHANGE_DESTINATION],
  CHANNEL_CONNECTION: [PermissionCode.VIEW_CHANNEL_CONNECTION, PermissionCode.CHANGE_CHANNEL_CONNECTION],
  SYSTEM_SKILL: [PermissionCode.EDIT_SYSTEM_SKILLS, PermissionCode.PUBLISH_SYSTEM_SKILLS],
  SYSTEM_TASK: [PermissionCode.MANAGE_SYSTEM_TASKS],
  USER: [PermissionCode.VIEW_USER, PermissionCode.CHANGE_USER],
  DEPARTMENT: [PermissionCode.VIEW_DEPARTMENT, PermissionCode.CHANGE_DEPARTMENT],
  SSO_PROVIDER: [PermissionCode.VIEW_SSO_PROVIDER, PermissionCode.CHANGE_SSO_PROVIDER],
  BUDGET: [PermissionCode.VIEW_BUDGET, PermissionCode.CHANGE_BUDGET],
  PLATFORM_SETTINGS: [PermissionCode.VIEW_PLATFORM_SETTINGS, PermissionCode.CHANGE_PLATFORM_SETTINGS],
  PYTHON_PACKAGE: [PermissionCode.VIEW_PYTHON_PACKAGE, PermissionCode.CHANGE_PYTHON_PACKAGE],
  PLUGIN: [PermissionCode.VIEW_PLUGIN, PermissionCode.CHANGE_PLUGIN],
  WORKER: [PermissionCode.VIEW_WORKER, PermissionCode.CHANGE_WORKER],
  AUDIT_LOG: [PermissionCode.VIEW_LOG_ENTRY],
} satisfies Record<string, PermissionCode[]>

const isGroup = (item: ManageMenuItem): item is ManageMenuGroup => 'children' in item && Array.isArray(item.children)

/**
 * 管理画面（/manage）のサイドメニュー。見出しで入れ子にでき、権限のない項目は表示しない。
 * 表示できるリンクが1つもなければ、/manage には入れない（middleware/manage.ts）。
 * middleware からも呼ぶので、label は useI18n() ではなく useNuxtApp().$i18n.t で翻訳する
 */
export const useManageMenu = () => {
  const { hasAny } = usePermission()
  const { $i18n } = useNuxtApp()

  const all = computed<ManageMenuItem[]>(() => [
    {
      label: $i18n.t('LLMの接続'),
      icon: 'i-lucide-plug',
      to: '/manage/llm_connections',
      permission: ManagePagePermissions.LLM_CONNECTION,
    },
    {
      label: $i18n.t('モデル設定'),
      icon: 'i-lucide-cpu',
      to: '/manage/model_profiles',
      permission: ManagePagePermissions.MODEL_PROFILE,
    },
    {
      label: $i18n.t('Runtime Profile'),
      icon: 'i-lucide-box',
      to: '/manage/runtime_profiles',
      permission: ManagePagePermissions.RUNTIME_PROFILE,
    },
    {
      label: $i18n.t('Pythonのpackage'),
      icon: 'i-lucide-package',
      to: '/manage/python_packages',
      permission: ManagePagePermissions.PYTHON_PACKAGE,
    },
    {
      label: $i18n.t('Connector'),
      icon: 'i-lucide-cable',
      defaultOpen: true,
      children: [
        {
          label: $i18n.t('DB Connector'),
          icon: 'i-lucide-database',
          defaultOpen: true,
          children: [
            {
              label: $i18n.t('接続先'),
              icon: 'i-lucide-server',
              to: '/manage/database_connections',
              permission: ManagePagePermissions.DATABASE_CONNECTION,
            },
            {
              label: $i18n.t('Connector'),
              icon: 'i-lucide-table-2',
              to: '/manage/connectors',
              // 部門・全社・システムのConnectorを全件扱う（所属は問わない）
              permission: ManagePagePermissions.CONNECTOR,
            },
          ],
        },
        {
          // 本人が自分のファイルを接続するときのOAuthのアプリ（design.md §4.9.7）
          label: $i18n.t('個人Connectorの連携先'),
          icon: 'i-lucide-key-round',
          to: '/manage/oauth_apps',
          permission: ManagePagePermissions.OAUTH_APP,
        },
      ],
    },
    {
      label: $i18n.t('連携'),
      icon: 'i-lucide-arrow-left-right',
      defaultOpen: true,
      children: [
        {
          label: $i18n.t('入口（Webhook）'),
          icon: 'i-lucide-webhook',
          to: '/manage/trigger_bindings',
          permission: ManagePagePermissions.TRIGGER_BINDING,
        },
        {
          label: $i18n.t('出口（通知先）'),
          icon: 'i-lucide-send',
          to: '/manage/destinations',
          permission: ManagePagePermissions.DESTINATION,
        },
        {
          label: $i18n.t('連携の接続'),
          icon: 'i-lucide-link',
          to: '/manage/channel_connections',
          permission: ManagePagePermissions.CHANNEL_CONNECTION,
        },
      ],
    },
    {
      label: $i18n.t('システムのSkill'),
      icon: 'i-lucide-book-lock',
      to: '/manage/system_skills',
      permission: ManagePagePermissions.SYSTEM_SKILL,
    },
    {
      label: $i18n.t('システムのタスク'),
      icon: 'i-lucide-workflow',
      to: '/manage/system_tasks',
      permission: ManagePagePermissions.SYSTEM_TASK,
    },
    {
      label: $i18n.t('ユーザー'),
      icon: 'i-lucide-users',
      to: '/manage/users',
      permission: ManagePagePermissions.USER,
    },
    {
      label: $i18n.t('部門'),
      icon: 'i-lucide-building-2',
      to: '/manage/departments',
      permission: ManagePagePermissions.DEPARTMENT,
    },
    {
      label: $i18n.t('予算'),
      icon: 'i-lucide-wallet',
      to: '/manage/budgets',
      permission: ManagePagePermissions.BUDGET,
    },
    {
      label: $i18n.t('SSOの設定'),
      icon: 'i-lucide-key-round',
      to: '/manage/sso_providers',
      permission: ManagePagePermissions.SSO_PROVIDER,
    },
    {
      label: $i18n.t('Plugin'),
      icon: 'i-lucide-puzzle',
      to: '/manage/plugins',
      permission: ManagePagePermissions.PLUGIN,
    },
    {
      label: $i18n.t('Worker'),
      icon: 'i-lucide-server',
      to: '/manage/workers',
      permission: ManagePagePermissions.WORKER,
    },
    {
      label: $i18n.t('監査ログ'),
      icon: 'i-lucide-scroll-text',
      to: '/manage/audit_logs',
      permission: ManagePagePermissions.AUDIT_LOG,
    },
    {
      label: $i18n.t('基盤の設定'),
      icon: 'i-lucide-settings',
      to: '/manage/settings',
      permission: ManagePagePermissions.PLATFORM_SETTINGS,
    },
  ])

  const visible = (items: ManageMenuItem[]): ManageMenuItem[] =>
    items.flatMap((item): ManageMenuItem[] => {
      if (isGroup(item)) {
        const children = visible(item.children)
        return children.length ? [{ ...item, children }] : []
      }
      const { permission } = item as ManageMenuLink
      return hasAny(Array.isArray(permission) ? permission : [permission]) ? [item] : []
    })
  const flatten = (items: ManageMenuItem[]): ManageMenuLink[] =>
    items.flatMap((item): ManageMenuLink[] => (isGroup(item) ? flatten(item.children) : [item as ManageMenuLink]))

  /** サイドメニューに出す木 */
  const items = computed(() => visible(all.value))
  /** 表示できるリンク（メニューの順）。見出し・最初の移動先・入口の判定に使う */
  const links = computed(() => flatten(items.value))
  return { items, links }
}
