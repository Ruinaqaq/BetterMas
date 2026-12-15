globalThis.__AUTO_MAS_PLUGIN_MODULE__ = (function () {
  const { vue, antd, ui, icons } = globalThis.__AUTO_MAS_HOST__
  const { computed, defineComponent, h, onMounted, reactive, ref } = vue

  const VERIFY_LEVELS = {
    ok: 'ok',
    mustChangePassword: 'warn',
    restricted: 'warn',
    cancelled: 'warn',
    skipped: 'info',
    noUser: 'info',
    invalidPassword: 'error',
    accountDisabled: 'error',
    accountLocked: 'error',
    passwordExpired: 'error',
    accountExpired: 'error',
    logonTypeDenied: 'error',
    invalidUser: 'error',
    noSecret: 'error',
    unknown: 'error',
  }

  const LEVEL_ICONS = {
    ok: 'CheckCircleFilled',
    warn: 'ExclamationCircleFilled',
    error: 'CloseCircleFilled',
    info: 'InfoCircleFilled',
  }

  return defineComponent({
    name: 'AutologonToolSettings',
    props: {
      panel: { type: Object, required: true },
    },
    setup(props) {
      const panel = props.panel
      const t = (key, params) => panel.t(key, params)
      const loading = ref(true)
      const saving = ref(false)
      const expanded = ref(false)
      const error = ref('')
      const status = ref(null)
      const verify = reactive({
        loading: false,
        level: '',
        message: '',
      })
      const form = reactive({
        userName: '',
        domain: '',
        password: '',
        enabled: true,
      })

      function applyStatus(data) {
        status.value = data
        const detectedUser = data?.currentUserName || ''
        const detectedDomain = data?.currentDomain || ''
        // Winlogon 里没有配置过账户时，用当前 Windows 登录账户作为初始值。
        form.userName = data?.userName || detectedUser || ''
        form.domain = data?.domain || detectedDomain || ''
        form.enabled = Boolean(data?.enabled)
        // 密码不回填；留空表示保持现有 LSA 密钥。
        form.password = ''
      }

      function resetVerify() {
        verify.level = ''
        verify.message = ''
      }

      async function load() {
        loading.value = true
        error.value = ''
        try {
          const result = await panel.request('GET', '/status')
          if (!result.ok || result.data?.code !== 200) {
            throw new Error(result.data?.message || t('settings.loadFailed'))
          }
          applyStatus(result.data.data)
        } catch (exception) {
          error.value = String(exception?.message || exception || t('settings.loadFailed'))
        } finally {
          loading.value = false
        }
      }

      async function save(enabledOverride) {
        if (saving.value) return
        const enabled = typeof enabledOverride === 'boolean' ? enabledOverride : form.enabled
        if (enabled && !form.userName.trim()) {
          panel.notify('error', t('settings.userRequired'))
          return
        }
        saving.value = true
        error.value = ''
        resetVerify()
        try {
          const result = await panel.request('POST', '/apply', {
            userName: form.userName,
            domain: form.domain,
            password: form.password,
            enabled,
          })
          if (!result.ok || result.data?.code !== 200) {
            const reason = result.data?.reason
            const message =
              reason === 'passwordRequired'
                ? t('settings.passwordRequired')
                : result.data?.message || t('settings.saveFailed')
            throw new Error(message)
          }
          applyStatus(result.data.data)
          form.enabled = enabled
          panel.notify('success', result.data.message || t('settings.saved'))
        } catch (exception) {
          error.value = String(exception?.message || exception || t('settings.saveFailed'))
          panel.notify('error', error.value)
        } finally {
          saving.value = false
        }
      }

      async function runVerify() {
        if (verify.loading) return
        verify.loading = true
        resetVerify()
        try {
          const result = await panel.request('POST', '/verify', {
            userName: form.userName,
            domain: form.domain,
            password: form.password,
          })
          if (!result.ok || result.data?.code !== 200) {
            throw new Error(result.data?.message || t('settings.verify.failed'))
          }
          const data = result.data.data || {}
          const credential = data.credential || {}
          const state = String(credential.status || 'unknown')
          let code = 0
          try {
            code = Number(credential.win32Error || 0)
          } catch {
            code = 0
          }
          const level = VERIFY_LEVELS[state] || 'warn'
          const message = t(`settings.verify.${state}`, { code })
          verify.level = level
          verify.message = message
          if (level === 'ok') panel.notify('success', message)
          else if (level === 'error') panel.notify('error', message)
          else panel.notify('warning', message)
        } catch (exception) {
          const message = String(exception?.message || exception || t('settings.verify.failed'))
          verify.level = 'error'
          verify.message = message
          panel.notify('error', message)
        } finally {
          verify.loading = false
        }
      }

      const statusTone = computed(() => (status.value?.enabled ? 'success' : 'neutral'))
      const statusText = computed(() =>
        status.value?.enabled ? t('settings.enabled') : t('settings.disabled')
      )
      const secretText = computed(() => {
        const value = status.value?.secretSaved
        if (value === true) return t('settings.secretSaved')
        if (value === false) return t('settings.secretMissing')
        return t('settings.secretUnknown')
      })
      const detectedAccount = computed(() => {
        const user = status.value?.currentUserName
        if (!user) return ''
        return status.value?.currentDomain
          ? `${status.value.currentDomain}\\${user}`
          : user
      })
      const configuredAccount = computed(() => {
        const user = status.value?.userName
        if (!user) return ''
        return status.value?.domain ? `${status.value.domain}\\${user}` : user
      })
      const pendingEnable = computed(
        () =>
          Boolean(status.value) &&
          form.enabled !== Boolean(status.value?.enabled)
      )

      function fillCurrentAccount() {
        if (!status.value?.currentUserName) return
        form.userName = status.value.currentUserName
        form.domain = status.value.currentDomain || ''
        resetVerify()
        panel.notify('success', t('settings.currentFilled'))
      }

      onMounted(() => void load())

      const help = (titleKey, contentKey) =>
        h(
          antd.Popover,
          {
            title: t(titleKey),
            content: h('div', { class: 'autologon-help-content' }, t(contentKey)),
            trigger: 'click',
            placement: 'topLeft',
          },
          {
            default: () =>
              h(
                'span',
                {
                  class: 'autologon-help-trigger',
                  role: 'button',
                  tabindex: 0,
                  'aria-label': t('settings.help'),
                  onKeydown: event => {
                    if (event.key === 'Enter' || event.key === ' ') {
                      event.preventDefault()
                      event.currentTarget.click()
                    }
                  },
                },
                h(icons.QuestionCircleOutlined)
              ),
          }
        )

      const label = (textKey, helpTitleKey, helpContentKey) =>
        h('span', { class: 'autologon-field-label' }, [
          h('span', {}, t(textKey)),
          helpTitleKey && helpContentKey ? help(helpTitleKey, helpContentKey) : null,
        ])

      const field = (labelNode, control) =>
        h(antd.Form.Item, { label: labelNode }, { default: () => control })

      const stat = (icon, labelKey, titleKey, valueText, helpContentKey, tone) =>
        h('div', { class: ['autologon-stat', tone ? `autologon-stat--${tone}` : null] }, [
          h('span', { class: 'autologon-stat-icon' }, h(icon)),
          h('div', { class: 'autologon-stat-body' }, [
            h('span', { class: 'autologon-stat-label' }, [
              h('span', {}, t(labelKey)),
              helpContentKey ? help(titleKey, helpContentKey) : null,
            ]),
            h('span', { class: 'autologon-stat-value', title: valueText }, valueText),
          ]),
        ])

      const renderVerifyResult = () => {
        if (!verify.message) return null
        const level = verify.level || 'info'
        return h(
          'div',
          { class: ['autologon-verify-result', `autologon-verify-result--${level}`] },
          [
            h(
              'span',
              { class: 'autologon-verify-result-icon' },
              h(icons[LEVEL_ICONS[level] || 'InfoCircleFilled'])
            ),
            h('span', { class: 'autologon-verify-result-text' }, verify.message),
          ]
        )
      }

      const headerActions = () =>
        h('div', { class: 'autologon-header-actions' }, [
          pendingEnable.value
            ? h(
                antd.Tag,
                { color: 'orange', bordered: false, class: 'autologon-unsaved-tag' },
                { default: () => t('settings.unsaved') }
              )
            : null,
          h('span', { class: 'autologon-header-enable' }, [
            h('span', { class: 'autologon-header-enable-label' }, [
              h('span', {}, t('settings.enable')),
              help('settings.enable', 'settings.helpEnable'),
            ]),
            h(antd.Switch, {
              checked: form.enabled,
              disabled: saving.value || loading.value,
              'aria-label': t('settings.enable'),
              onChange: value => {
                form.enabled = value
              },
            }),
          ]),
          h(
            antd.Button,
            {
              size: 'small',
              class: 'autologon-expand-button',
              icon: h(expanded.value ? icons.UpOutlined : icons.DownOutlined),
              'aria-expanded': expanded.value,
              onClick: () => {
                expanded.value = !expanded.value
              },
            },
            { default: () => t(expanded.value ? 'settings.collapse' : 'settings.expand') }
          ),
        ])

      const renderBody = () => {
        const statusBanner = h('div', { class: 'autologon-status-banner' }, [
          h('div', { class: 'autologon-status-main' }, [
            h(ui.StatusChip, { tone: statusTone.value }, { default: () => statusText.value }),
          ]),
          h(
            antd.Tag,
            { color: 'blue', bordered: false, class: 'autologon-account-tag' },
            {
              default: () => [
                h(icons.UserOutlined, { class: 'autologon-account-tag-icon' }),
                h('span', {}, detectedAccount.value || t('settings.empty')),
              ],
            }
          ),
        ])

        const passwordBlock = h('div', { class: 'autologon-password-block' }, [
          h('div', { class: 'autologon-password-row' }, [
            h(antd.Input.Password, {
              value: form.password,
              placeholder: status.value?.secretSaved
                ? t('settings.passwordKeep')
                : t('settings.passwordPlaceholder'),
              disabled: saving.value,
              autocomplete: 'new-password',
              'onUpdate:value': value => {
                form.password = value
                resetVerify()
              },
            }),
            h(
              antd.Button,
              {
                class: 'autologon-verify-button',
                icon: h(icons.SafetyCertificateOutlined),
                loading: verify.loading,
                disabled: saving.value || loading.value,
                title: t('settings.verify.hint'),
                onClick: () => void runVerify(),
              },
              { default: () => t('settings.verify.button') }
            ),
          ]),
          renderVerifyResult(),
        ])

        const formBody = h(
          antd.Form,
          { layout: 'vertical', class: 'autologon-settings-form', requiredMark: false },
          {
            default: () => [
              h(antd.Row, { gutter: [16, 0] }, {
                default: () => [
                  h(antd.Col, { xs: 24, md: 12 }, {
                    default: () =>
                      field(
                        label('settings.user', 'settings.user', 'settings.helpUser'),
                        h(antd.Input, {
                          value: form.userName,
                          placeholder: t('settings.userPlaceholder'),
                          disabled: saving.value,
                          'onUpdate:value': value => {
                            form.userName = value
                            resetVerify()
                          },
                        })
                      ),
                  }),
                  h(antd.Col, { xs: 24, md: 12 }, {
                    default: () =>
                      field(
                        label('settings.domain', 'settings.domain', 'settings.helpDomain'),
                        h(antd.Input, {
                          value: form.domain,
                          placeholder: t('settings.domainPlaceholder'),
                          disabled: saving.value,
                          'onUpdate:value': value => {
                            form.domain = value
                            resetVerify()
                          },
                        })
                      ),
                  }),
                ],
              }),
              field(
                label('settings.password', 'settings.password', 'settings.helpPassword'),
                passwordBlock
              ),
              h('div', { class: 'autologon-form-footer' }, [
                h('div', { class: 'autologon-form-footer-left' }, [
                  detectedAccount.value
                    ? h('span', { class: 'autologon-detected' }, [
                        h(icons.UserOutlined),
                        h(
                          'span',
                          {},
                          `${t('settings.detectedAccount')}: ${detectedAccount.value}`
                        ),
                      ])
                    : null,
                  detectedAccount.value
                    ? h(
                        antd.Button,
                        {
                          type: 'link',
                          size: 'small',
                          class: 'autologon-fill-button',
                          onClick: fillCurrentAccount,
                        },
                        { default: () => t('settings.useCurrentAccount') }
                      )
                    : null,
                ]),
                h(antd.Space, { wrap: true, size: 8 }, {
                  default: () => [
                    h(
                      antd.Button,
                      {
                        type: 'primary',
                        loading: saving.value,
                        icon: h(icons.SaveOutlined),
                        onClick: () => void save(),
                      },
                      { default: () => t('settings.save') }
                    ),
                    status.value?.enabled
                      ? h(
                          antd.Button,
                          {
                            danger: true,
                            disabled: saving.value,
                            onClick: () => void save(false),
                          },
                          { default: () => t('settings.disable') }
                        )
                      : null,
                    h(
                      antd.Button,
                      {
                        icon: h(icons.ReloadOutlined),
                        disabled: saving.value,
                        onClick: () => {
                          resetVerify()
                          void load()
                        },
                      },
                      { default: () => t('settings.refresh') }
                    ),
                  ],
                }),
              ]),
            ],
          }
        )

        const stats = h('div', { class: 'autologon-stats' }, [
          stat(
            icons.UserOutlined,
            'settings.detectedAccount',
            'settings.detectedAccount',
            detectedAccount.value || t('settings.empty'),
            'settings.helpDetected'
          ),
          stat(
            icons.KeyOutlined,
            'settings.configuredAccount',
            'settings.configuredAccount',
            configuredAccount.value || t('settings.empty'),
            'settings.helpConfigured'
          ),
          stat(
            icons.LockOutlined,
            'settings.currentSecret',
            'settings.currentSecret',
            secretText.value,
            'settings.helpSecret',
            status.value?.secretSaved === false ? 'warning' : null
          ),
        ])

        const alerts = [
          status.value?.legacyPassword
            ? h(antd.Alert, {
                type: 'warning',
                showIcon: true,
                class: 'autologon-settings-alert',
                message: t('settings.legacyWarning'),
              })
            : null,
          error.value
            ? h(antd.Alert, {
                type: 'error',
                showIcon: true,
                class: 'autologon-settings-alert',
                message: error.value,
                action: h(
                  antd.Button,
                  { size: 'small', onClick: () => void load() },
                  { default: () => t('settings.retry') }
                ),
              })
            : null,
          h(antd.Alert, {
            type: 'info',
            showIcon: true,
            class: 'autologon-security-note',
            message: t('settings.permissionHint'),
          }),
        ]

        return [statusBanner, formBody, stats, ...alerts]
      }

      return () => {
        if (loading.value && !status.value) {
          return h('div', { class: 'autologon-settings-loading' }, [
            h(antd.Spin, { size: 'small' }),
            h('span', { class: 'autologon-settings-loading-text' }, t('settings.loading')),
          ])
        }

        return h('div', { class: 'autologon-settings-page' }, [
          h(
            ui.SectionCard,
            {
              variant: 'card',
              title: t('settings.title'),
            },
            {
              actions: headerActions,
              default: () => (expanded.value ? renderBody() : null),
            }
          ),
        ])
      }
    },
  })
})()