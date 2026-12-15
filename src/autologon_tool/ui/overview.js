globalThis.__AUTO_MAS_PLUGIN_MODULE__ = (function () {
  const { vue, antd, ui, icons } = globalThis.__AUTO_MAS_HOST__
  const { computed, defineComponent, h, onMounted, ref } = vue

  return defineComponent({
    name: 'AutologonToolOverview',
    props: {
      panel: { type: Object, required: true },
    },
    setup(props) {
      const panel = props.panel
      const t = (key, params) => panel.t(key, params)
      const loading = ref(true)
      const busy = ref(false)
      const error = ref('')
      const state = ref(null)

      async function load() {
        loading.value = true
        error.value = ''
        try {
          const result = await panel.request('GET', '/status')
          if (!result.ok || result.data?.code !== 200) {
            throw new Error(result.data?.message || t('status.loadFailed'))
          }
          state.value = result.data.data
        } catch (exception) {
          error.value = String(exception?.message || exception || t('status.loadFailed'))
        } finally {
          loading.value = false
        }
      }

      async function openTool() {
        busy.value = true
        try {
          const result = await panel.request('POST', '/open')
          if (!result.ok || result.data?.code !== 200) {
            throw new Error(result.data?.message || t('status.openFailed'))
          }
          panel.notify('success', t('status.opened'))
        } catch (exception) {
          panel.notify('error', String(exception?.message || exception || t('status.openFailed')))
        } finally {
          busy.value = false
        }
      }

      const enabled = computed(() => Boolean(state.value?.enabled))
      const statusTone = computed(() => (enabled.value ? 'success' : 'neutral'))
      const statusText = computed(() =>
        enabled.value ? t('status.enabled') : t('status.disabled')
      )
      const secretText = computed(() => {
        const value = state.value?.secretSaved
        if (value === true) return t('status.secretSaved')
        if (value === false) return t('status.secretMissing')
        return t('status.secretUnknown')
      })

      const row = (label, value) =>
        h(
          ui.SettingRow,
          { label },
          {
            default: () => h('span', { class: 'autologon-value' }, value),
          }
        )

      onMounted(() => void load())

      return () => {
        const data = state.value
        return h('div', { class: 'autologon-tool' }, [
          h(
            ui.SectionCard,
            { variant: 'plain', title: t('status.title') },
            {
              actions: () =>
                h(
                  antd.Space,
                  { wrap: true },
                  {
                    default: () => [
                      h(
                        antd.Button,
                        {
                          icon: h(icons.ReloadOutlined),
                          loading: loading.value,
                          disabled: busy.value,
                          onClick: () => void load(),
                        },
                        { default: () => t('status.refresh') }
                      ),
                      h(
                        antd.Button,
                        {
                          type: 'primary',
                          icon: h(icons.SettingOutlined),
                          loading: busy.value,
                          disabled: loading.value,
                          onClick: () => void openTool(),
                        },
                        { default: () => t('status.open') }
                      ),
                    ],
                  }
                ),
              default: () => {
                if (loading.value && !data) {
                  return h('div', { class: 'autologon-loading' }, [
                    h(antd.Spin, { size: 'small' }),
                    h('span', { class: 'autologon-loading-text' }, t('status.loading')),
                  ])
                }
                if (error.value) {
                  return h(antd.Alert, {
                    type: 'error',
                    showIcon: true,
                    message: error.value,
                    action: h(
                      antd.Button,
                      { size: 'small', onClick: () => void load() },
                      { default: () => t('status.retry') }
                    ),
                  })
                }
                if (!data) {
                  return h(ui.NoData, { description: t('status.loadFailed') })
                }
                return [
                  h('div', { class: 'autologon-summary' }, [
                    h(
                      ui.StatusChip,
                      { tone: statusTone.value },
                      { default: () => statusText.value }
                    ),
                    h(
                      'span',
                      { class: 'autologon-summary-text' },
                      enabled.value ? t('status.enabledHint') : t('status.disabledHint')
                    ),
                  ]),
                  h('div', { class: 'autologon-rows' }, [
                    row(t('status.user'), data.userName || t('status.empty')),
                    row(t('status.domain'), data.domain || t('status.empty')),
                    row(t('status.secret'), secretText.value),
                  ]),
                  data.legacyPassword
                    ? h(antd.Alert, {
                        type: 'warning',
                        showIcon: true,
                        message: t('status.legacyWarning'),
                        class: 'autologon-alert',
                      })
                    : null,
                  h(antd.Alert, {
                    type: 'info',
                    showIcon: true,
                    message: t('status.permissionHint'),
                    class: 'autologon-alert',
                  }),
                  data.exeExists
                    ? null
                    : h(antd.Alert, {
                        type: 'error',
                        showIcon: true,
                        message: t('status.exeMissing'),
                        class: 'autologon-alert',
                      }),
                ]
              },
            }
          ),
        ])
      }
    },
  })
})()