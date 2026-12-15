globalThis.__AUTO_MAS_PLUGIN_MODULE__ = (function () {
  const { vue, antd, ui, icons } = globalThis.__AUTO_MAS_HOST__
  const { computed, defineComponent, h, onBeforeUnmount, onMounted, reactive, ref, Transition } =
        vue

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

  // 安全提示告示的关闭记录：保存关闭时的插件版本。
  // 主 / 次版本变化（非热修更新）时重新显示；补丁版本（热修）保持隐藏。
  const NOTICE_STORAGE_KEY = 'autologon_tool.permissionHintDismissed'

  function readDismissedVersion() {
    try {
      return window.localStorage.getItem(NOTICE_STORAGE_KEY) || ''
    } catch {
      return ''
    }
  }

  function versionLine(version) {
    const match = /^\s*[vV]?(\d+)\.(\d+)/.exec(String(version || ''))
    return match ? `${Number(match[1])}.${Number(match[2])}` : ''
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
      const noteDismissed = ref(false)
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
      // 上次加载 / 保存后的基线，用于判断是否有未保存的修改。
      const baseline = reactive({
        userName: '',
        domain: '',
        enabled: true,
      })
      const shaking = ref(false)
      let shakeTimer = null

      function applyStatus(data) {
        status.value = data
        syncNoticeState(data?.version)
        const detectedUser = data?.currentUserName || ''
        const detectedDomain = data?.currentDomain || ''
        // Winlogon 里没有配置过账户时，用当前 Windows 登录账户作为初始值。
        form.userName = data?.userName || detectedUser || ''
        form.domain = data?.domain || detectedDomain || ''
        form.enabled = Boolean(data?.enabled)
        // 密码不回填；留空表示保持现有 LSA 密钥。
        form.password = ''
        baseline.userName = form.userName
        baseline.domain = form.domain
        baseline.enabled = form.enabled
      }

      function resetVerify() {
        verify.level = ''
        verify.message = ''
      }

      function syncNoticeState(pluginVersion) {
        const dismissed = readDismissedVersion()
        if (!dismissed) {
          noteDismissed.value = false
          return
        }
        const dismissedLine = versionLine(dismissed)
        const currentLine = versionLine(pluginVersion)
        // 关闭过告示：仅当版本号主/次版本发生变化（非热修更新）时重新显示。
        noteDismissed.value = !(
          dismissedLine && currentLine && dismissedLine !== currentLine
        )
      }

      function dismissPermissionHint() {
        const pluginVersion = String(status.value?.version || '')
        try {
          window.localStorage.setItem(NOTICE_STORAGE_KEY, pluginVersion || '*')
        } catch {
          // 存储不可用时仅在本次页面会话内隐藏。
        }
        noteDismissed.value = true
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

      async function save() {
        if (saving.value) return
        const enabled = form.enabled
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
      const detectedAccount = computed(() => {
        const user = status.value?.currentUserName
        if (!user) return ''
        return status.value?.currentDomain
          ? `${status.value.currentDomain}\\${user}`
          : user
      })
      const pendingEnable = computed(
        () =>
          Boolean(status.value) &&
          form.enabled !== Boolean(status.value?.enabled)
      )
      const dirty = computed(
        () =>
          form.userName !== baseline.userName ||
          form.domain !== baseline.domain ||
          form.enabled !== baseline.enabled ||
          form.password.length > 0
      )

      function triggerShake() {
        if (shakeTimer) clearTimeout(shakeTimer)
        shaking.value = false
        requestAnimationFrame(() => {
          shaking.value = true
          shakeTimer = setTimeout(() => {
            shaking.value = false
            shakeTimer = null
          }, 700)
        })
      }

      // 展开 / 收起时的平滑高度动画
      const EXPAND_ANIM_MS = 260
      function onExpandEnter(el, done) {
        el.style.height = '0px'
        el.style.opacity = '0'
        void el.offsetHeight
        el.style.height = `${el.scrollHeight}px`
        el.style.opacity = '1'
        window.setTimeout(done, EXPAND_ANIM_MS + 20)
      }
      function onExpandAfterEnter(el) {
        el.style.height = ''
        el.style.opacity = ''
      }
      function onExpandLeave(el, done) {
        el.style.height = `${el.scrollHeight}px`
        el.style.opacity = '1'
        void el.offsetHeight
        el.style.height = '0px'
        el.style.opacity = '0'
        window.setTimeout(done, EXPAND_ANIM_MS + 20)
      }
      function onExpandAfterLeave(el) {
        el.style.height = ''
        el.style.opacity = ''
      }

      function showUnsavedWarning() {
        // 确保红色保存按钮可见并摇晃提醒。
        expanded.value = true
        triggerShake()
        const options = {
          title: t('settings.unsavedLeaveTitle'),
          content: t('settings.unsavedLeave'),
          okText: t('settings.unsavedLeaveOk'),
          centered: true,
        }
        if (antd.Modal && typeof antd.Modal.warning === 'function') {
          antd.Modal.warning(options)
        } else {
          panel.notify('warning', t('settings.unsavedLeave'))
        }
      }

      // 有未保存修改时拦截侧边栏菜单、返回按钮、路由链接等页面跳转。
      function onDocumentClick(event) {
        if (!dirty.value) return
        const target = event.target
        if (!(target instanceof Element)) return
        const nav = target.closest(
          '.ant-menu-item, .ant-menu-submenu-title, .app-page-header button, a[href^="#/"]'
        )
        if (!nav) return
        event.preventDefault()
        event.stopPropagation()
        event.stopImmediatePropagation()
        showUnsavedWarning()
      }

      function fillCurrentAccount() {
        if (!status.value?.currentUserName) return
        form.userName = status.value.currentUserName
        form.domain = status.value.currentDomain || ''
        resetVerify()
        panel.notify('success', t('settings.currentFilled'))
      }

      // 点击卡片头部任意空白区域（整个卡片气泡）即可展开 / 收起；开关、问号气泡、按钮等交互元素不触发。
      function onPageClick(event) {
        const target = event.target
        if (!(target instanceof Element)) return
        if (!target.closest('.section-header')) return
        if (
          target.closest(
            '.ant-switch, .autologon-help-trigger, button, a, input, textarea, select, .ant-popover'
          )
        ) {
          return
        }
        expanded.value = !expanded.value
      }

      onMounted(() => {
        document.addEventListener('click', onDocumentClick, true)
        void load()
      })
      onBeforeUnmount(() => {
        document.removeEventListener('click', onDocumentClick, true)
        if (shakeTimer) clearTimeout(shakeTimer)
      })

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
          h(antd.Switch, {
            checked: form.enabled,
            disabled: saving.value || loading.value,
            'aria-label': t('settings.enable'),
            onChange: value => {
              form.enabled = value
            },
          }),
          h(antd.Button, {
            size: 'small',
            class: 'autologon-expand-button',
            icon: h(expanded.value ? icons.DownOutlined : icons.RightOutlined),
            title: t(expanded.value ? 'settings.collapse' : 'settings.expand'),
            'aria-label': t(expanded.value ? 'settings.collapse' : 'settings.expand'),
            'aria-expanded': expanded.value,
            onClick: () => {
              expanded.value = !expanded.value
            },
          }),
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

        const userNameInput = h(antd.Input, {
          value: form.userName,
          placeholder: t('settings.userPlaceholder'),
          disabled: saving.value,
          'onUpdate:value': value => {
            form.userName = value
            resetVerify()
          },
        })
        const domainInput = h(antd.Input, {
          value: form.domain,
          placeholder: t('settings.domainPlaceholder'),
          disabled: saving.value,
          'onUpdate:value': value => {
            form.domain = value
            resetVerify()
          },
        })

        // 表单区块：横向标签布局，用户名 / 域并排，密码独占一行。
        const formPanel = h('div', { class: 'autologon-form-panel' }, [
          h('div', { class: 'autologon-fields' }, [
            h('div', { class: 'autologon-field-pair' }, [
              h('div', { class: 'autologon-field' }, [
                label('settings.user', 'settings.user', 'settings.helpUser'),
                h('div', { class: 'autologon-field-control' }, userNameInput),
              ]),
              h('div', { class: 'autologon-field' }, [
                label('settings.domain', 'settings.domain', 'settings.helpDomain'),
                h('div', { class: 'autologon-field-control' }, domainInput),
              ]),
            ]),
            h('div', { class: 'autologon-field' }, [
              label('settings.password', 'settings.password', 'settings.helpPassword'),
              h('div', { class: 'autologon-field-control' }, passwordBlock),
            ]),
          ]),
        ])

        // 底部操作栏：左侧当前账户信息，右侧保存 / 刷新。
        const actionBar = h('div', { class: 'autologon-action-bar' }, [
          h('div', { class: 'autologon-form-footer-left' }, [
            detectedAccount.value
              ? h('span', { class: 'autologon-detected' }, [
                  h(icons.UserOutlined),
                  h('span', {}, `${t('settings.detectedAccount')}: ${detectedAccount.value}`),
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
                  danger: dirty.value,
                  loading: saving.value,
                  icon: h(icons.SaveOutlined),
                  class: [
                    'autologon-save-button',
                    shaking.value ? 'autologon-save-button--shake' : null,
                  ],
                  onClick: () => void save(),
                },
                { default: () => t('settings.save') }
              ),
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
          noteDismissed.value
            ? null
            : h(
                antd.Alert,
                {
                  type: 'info',
                  showIcon: true,
                  class: 'autologon-security-note',
                  message: t('settings.permissionHint'),
                },
                {
                  action: () =>
                    h(antd.Button, {
                      type: 'text',
                      size: 'small',
                      class: 'autologon-note-dismiss',
                      icon: h(icons.CloseOutlined),
                      title: t('settings.permissionHintDismiss'),
                      'aria-label': t('settings.permissionHintDismiss'),
                      onClick: dismissPermissionHint,
                    }),
                }
              ),
        ]

        return [statusBanner, formPanel, actionBar, ...alerts]
      }

      return () => {
        if (loading.value && !status.value) {
          return h('div', { class: 'autologon-settings-loading' }, [
            h(antd.Spin, { size: 'small' }),
            h('span', { class: 'autologon-settings-loading-text' }, t('settings.loading')),
          ])
        }

        return h('div', { class: 'autologon-settings-page', onClick: onPageClick }, [
          h(
            ui.SectionCard,
            {
              variant: 'card',
              class: 'autologon-settings-card',
            },
            {
              title: () =>
                h('span', { class: 'autologon-card-title' }, [
                  h('span', {}, t('settings.title')),
                  help('settings.enable', 'settings.helpEnable'),
                ]),
              actions: headerActions,
              default: () =>
                h(
                  Transition,
                  {
                    css: false,
                    onEnter: onExpandEnter,
                    onAfterEnter: onExpandAfterEnter,
                    onLeave: onExpandLeave,
                    onAfterLeave: onExpandAfterLeave,
                  },
                  {
                    default: () =>
                      expanded.value
                        ? h('div', { class: 'autologon-expand-content' }, renderBody())
                        : null,
                  }
                ),
            }
          ),
        ])
      }
    },
  })
})()