/*
 * 部品の見た目の既定（docs/frontend-conventions.md §7.6）。画面ごとに上書きせず、ここで決める。
 * - 余白は 4・8・12・16・24・32・48px だけ
 * - 操作するもの（ボタン・入力欄・選択）の高さは 32px（既定）と 24px（sm。表の行・一覧の行の中）だけ
 * - アイコンは 16px だけ（警告の帯だけ、本文の行の高さに合わせて 20px）
 * - 色の役割：朱（primary）は操作とリンク、墨（neutral）は現在地と選択、紅（error）は失敗と危険の確認
 */
const controlSizes = {
  sm: { base: 'px-2 py-1 text-xs gap-1', leadingIcon: 'size-4', trailingIcon: 'size-4' },
  md: { base: 'px-3 gap-2', leading: 'ps-3', trailing: 'pe-3', leadingIcon: 'size-4', trailingIcon: 'size-4' },
}

export default defineAppConfig({
  ui: {
    colors: {
      primary: 'vermilion',
      neutral: 'sumi',
      success: 'moss',
      info: 'ai',
      warning: 'kincha',
      error: 'beni',
    },
    button: {
      slots: {
        // 無効のボタンは、押せるものと見分けやすいように既定（75%）より薄くする
        base: 'disabled:opacity-40 aria-disabled:opacity-40',
      },
      variants: {
        size: {
          sm: { base: 'px-2 py-1 text-xs gap-1' },
          md: { base: 'h-8 px-3 gap-2', leadingIcon: 'size-4', trailingIcon: 'size-4' },
          lg: { base: 'h-12 px-4 justify-center', leadingIcon: 'size-4', trailingIcon: 'size-4' },
        },
      },
      compoundVariants: [
        { size: 'sm', square: true, class: 'p-1' },
        { size: 'md', square: true, class: 'p-2' },
      ],
    },
    input: { variants: { size: { md: controlSizes.md } } },
    textarea: { variants: { size: { md: { base: 'px-3 py-2' } } } },
    selectMenu: { variants: { size: { md: controlSizes.md } } },
    inputDate: { variants: { size: { md: { base: 'px-3' } } } },
    formField: {
      slots: { description: 'text-xs', error: 'mt-1 text-xs', help: 'mt-1 text-xs' },
    },
    badge: {
      // 大きさは1つだけ（高さ 20px・12px の文字）。枠線は付けず、面の色だけで見せる
      variants: { size: { md: { base: 'h-5 px-2 py-0 rounded-sm', leadingIcon: 'size-3', trailingIcon: 'size-3' } } },
      defaultVariants: { variant: 'soft' },
    },
    alert: {
      slots: { root: 'gap-3 p-3', actions: 'gap-2' },
      variants: { orientation: { vertical: { actions: 'mt-2' } } },
      defaultVariants: { variant: 'soft' },
    },
    card: {
      // 見出し・本文・操作は余白で分け、中の区切り線は引かない
      slots: { header: 'p-4 pb-0 sm:px-4', body: 'p-4 sm:p-4', footer: 'p-4 pt-0 sm:px-4' },
      variants: { variant: { outline: { root: 'divide-y-0' } } },
    },
    container: {
      // 本文の左端を、上部の見出しの左端にそろえる（中央に寄せない。会話だけ中央に置く）
      base: 'mx-0 max-w-6xl px-0 sm:px-0 lg:px-0',
    },
    dashboardNavbar: { slots: { root: 'gap-2', left: 'gap-2', title: 'block', right: 'gap-2' } },
    dashboardSidebar: { slots: { header: 'gap-2', body: 'gap-4 px-3', footer: 'gap-2 px-3 py-3' } },
    navigationMenu: {
      slots: {
        root: 'gap-2',
        link: 'gap-2',
        linkLeadingIcon: 'size-4',
        label: 'px-3 py-1 text-xs font-medium text-muted',
      },
      compoundVariants: [{ orientation: 'vertical', collapsed: false, class: { link: 'h-8 px-3' } }],
      defaultVariants: { color: 'neutral' },
    },
    dropdownMenu: { variants: { size: { md: { item: 'gap-2', itemLeadingIcon: 'size-4' } } } },
    tabs: {
      variants: { size: { md: { trigger: 'px-3 py-2 gap-2' } } },
      // 選択中の下線は一覧の内側に引く（既定は枠線の上に引くので、横にスクロールできる一覧では切り取られて見えない）
      compoundVariants: [
        { orientation: 'horizontal', variant: 'link', class: { list: 'px-0', indicator: 'bottom-0 h-0.5' } },
      ],
      defaultVariants: { color: 'neutral' },
    },
    table: {
      // 見出しは控えめに、値は本文の色で。最初と最後の列は余白を取らず、表の端を本文の端にそろえる
      slots: {
        th: 'px-3 py-2 whitespace-nowrap text-xs font-medium text-muted first:ps-0 last:pe-0',
        td: 'px-3 py-3 text-default first:ps-0 last:pe-0',
      },
    },
    modal: { slots: { content: 'divide-y-0', header: 'gap-2', body: 'pt-0 sm:pt-0', footer: 'gap-2' } },
    slideover: {
      slots: { content: 'divide-y-0', header: 'gap-2', body: 'pt-0 sm:pt-0', footer: 'gap-2 border-t border-default' },
    },
  },
})
