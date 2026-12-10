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
    },
  },
})
