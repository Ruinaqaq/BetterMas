globalThis.__AUTO_MAS_PLUGIN_MODULE__ = (function () {
  const { vue, antd, ui, icons } = globalThis.__AUTO_MAS_HOST__
  const { computed, defineComponent, h, onBeforeUnmount, onMounted, reactive, ref, Teleport, Transition } =
        vue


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
      })
      const verifyToast = reactive({
        visible: false,
        tone: 'ok',
        message: '',
      })
      let verifyToastTimer = null
      // 校验通过 / 未通过统一短时停留。
      const VERIFY_TOAST_MS = 2600
      const VERIFY_REASON_STATES = new Set([
        'invalidPassword',
        'accountDisabled',
        'accountLocked',
        'passwordExpired',
        'mustChangePassword',
        'accountExpired',
        'restricted',
        'logonTypeDenied',
        'invalidUser',
        'noSecret',
        'noUser',
        'unknown',
        'cancelled',
        'skipped',
      ])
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
      // 设置页标题区：隐藏宿主默认的「autologon_tool · 版本」副标题，把版本号做成标题右下角角标。
      let headerHeading = null
      let headerSubtitle = null
      let headerObserver = null

      function cleanupHeaderBadge() {
        if (headerObserver) {
          headerObserver.disconnect()
          headerObserver = null
        }
        if (headerSubtitle) {
          headerSubtitle.classList.remove('autologon-version-badge')
          delete headerSubtitle.dataset.autologonVersion
          headerSubtitle.style.removeProperty('--autologon-badge-left')
          headerSubtitle.style.removeProperty('--autologon-badge-top')
          headerSubtitle.removeAttribute('aria-label')
          headerSubtitle = null
        }
        if (headerHeading) {
          headerHeading.classList.remove('autologon-header-decorated')
          headerHeading = null
        }
      }

      function decorateHeaderBadge() {
        const heading = document.querySelector('.page-header-heading')
        if (!heading) return
        const subtitle = heading.querySelector('.page-header-subtitle')
        const title = heading.querySelector('.app-page-title')
        if (!subtitle || !title) return
        const match = /^autologon_tool\s*[·•]\s*(.+)$/.exec((subtitle.textContent || '').trim())
        if (!match) return
        const version = match[1].trim()
        const headingRect = heading.getBoundingClientRect()
        const titleRect = title.getBoundingClientRect()
        if (!headingRect.width || !titleRect.width) return
        if (headerSubtitle && headerSubtitle !== subtitle) cleanupHeaderBadge()
        headerHeading = heading
        headerSubtitle = subtitle
        // 紧挨标题文字右侧，并保持在同一行内（与标题行底部对齐）。
        const left = Math.max(0, titleRect.right - headingRect.left + 6)
        const top = Math.max(0, titleRect.bottom - headingRect.top - 20)
        subtitle.dataset.autologonVersion = version
        subtitle.setAttribute('aria-label', `版本 ${version}`)
        subtitle.style.setProperty('--autologon-badge-left', `${Math.round(left)}px`)
        subtitle.style.setProperty('--autologon-badge-top', `${Math.round(top)}px`)
        subtitle.classList.add('autologon-version-badge')
        heading.classList.add('autologon-header-decorated')
        if (!headerObserver) {
          headerObserver = new MutationObserver(() => {
            if (document.querySelector('.page-header-heading') === heading) {
              decorateHeaderBadge()
            }
          })
          headerObserver.observe(heading, { childList: true, characterData: true, subtree: true })
        }
      }

      const shaking = ref(false)
      const leaveAlert = ref(false)
      let shakeTimer = null
      let leaveAlertTimer = null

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
        leaveAlert.value = false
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

      function showVerifyToast(tone, message) {
        if (verifyToastTimer) clearTimeout(verifyToastTimer)
        verifyToast.tone = tone
        verifyToast.message = message
        verifyToast.visible = true
        verifyToastTimer = window.setTimeout(() => {
          verifyToast.visible = false
          verifyToastTimer = null
        }, VERIFY_TOAST_MS)
      }

      async function runVerify() {
        if (verify.loading) return
        verify.loading = true
        try {
          const result = await panel.request('POST', '/verify', {
            userName: form.userName,
            domain: form.domain,
            password: form.password,
          })
          if (!result.ok || result.data?.code !== 200) {
            throw new Error(result.data?.message || t('settings.verify.reason.failed'))
          }
          const data = result.data.data || {}
          const credential = data.credential || {}
          const state = String(credential.status || 'unknown')
          if (state === 'ok') {
            showVerifyToast('ok', t('settings.verify.pass'))
            return
          }
          let code = 0
          try {
            code = Number(credential.win32Error || 0)
          } catch {
            code = 0
          }
          const reasonKey = VERIFY_REASON_STATES.has(state)
            ? `settings.verify.reason.${state}`
            : 'settings.verify.reason.unknown'
          showVerifyToast('fail', t(reasonKey, { code }))
        } catch {
          showVerifyToast('fail', t('settings.verify.reason.failed'))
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
        // 只在用户表现出离开意图、弹出未保存提示时才把保存按钮变红并摇晃提醒。
        expanded.value = true
        if (leaveAlertTimer) {
          clearTimeout(leaveAlertTimer)
          leaveAlertTimer = null
        }
        leaveAlert.value = true
        triggerShake()
        const clearAlert = () => {
          leaveAlert.value = false
        }
        const options = {
          title: t('settings.unsavedLeaveTitle'),
          content: t('settings.unsavedLeave'),
          okText: t('settings.unsavedLeaveOk'),
          centered: true,
          onOk: clearAlert,
          afterClose: clearAlert,
        }
        if (antd.Modal && typeof antd.Modal.warning === 'function') {
          antd.Modal.warning(options)
        } else {
          panel.notify('warning', t('settings.unsavedLeave'))
          leaveAlertTimer = setTimeout(() => {
            leaveAlert.value = false
            leaveAlertTimer = null
          }, 1200)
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
        decorateHeaderBadge()
        window.setTimeout(decorateHeaderBadge, 60)
        void load()
      })
      onBeforeUnmount(() => {
        cleanupHeaderBadge()
        document.removeEventListener('click', onDocumentClick, true)
        if (shakeTimer) clearTimeout(shakeTimer)
        if (leaveAlertTimer) clearTimeout(leaveAlertTimer)
        if (verifyToastTimer) clearTimeout(verifyToastTimer)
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
        const verifyButton = h(
          antd.Button,
          {
            size: 'small',
            class: 'autologon-verify-button',
            icon: h(icons.SafetyCertificateOutlined),
            loading: verify.loading,
            disabled: saving.value || loading.value,
            title: t('settings.verify.hint'),
            onClick: () => void runVerify(),
          },
          { default: () => t('settings.verify.button') }
        )

        const statusPill = h(
          'span',
          {
            class: [
              'autologon-status-pill',
              statusTone.value === 'success'
                ? 'autologon-status-pill--ok'
                : 'autologon-status-pill--neutral',
            ],
          },
          [
            h(
              'span',
              { class: 'autologon-status-pill-icon' },
              h(
                icons[
                  statusTone.value === 'success'
                    ? 'CheckCircleFilled'
                    : 'CloseCircleFilled'
                ]
              )
            ),
            h('span', { class: 'autologon-status-pill-text' }, statusText.value),
          ]
        )

        const statusBanner = h('div', { class: 'autologon-status-banner' }, [
          h('div', { class: 'autologon-status-main' }, [statusPill]),
          h('div', { class: 'autologon-status-actions' }, [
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
            verifyButton,
          ]),
        ])

        const passwordInput = h(antd.Input.Password, {
          value: form.password,
          placeholder: status.value?.secretSaved
            ? t('settings.passwordKeep')
            : t('settings.passwordPlaceholder'),
          disabled: saving.value,
          autocomplete: 'new-password',
          'onUpdate:value': value => {
            form.password = value
          },
        })

        const userNameInput = h(antd.Input, {
          value: form.userName,
          placeholder: t('settings.userPlaceholder'),
          disabled: saving.value,
          'onUpdate:value': value => {
            form.userName = value
          },
        })
        const domainInput = h(antd.Input, {
          value: form.domain,
          placeholder: t('settings.domainPlaceholder'),
          disabled: saving.value,
          'onUpdate:value': value => {
            form.domain = value
          },
        })

        // 表单区块：用户名 / 域名 / 密码三栏横排。
        const formPanel = h('div', { class: 'autologon-form-panel' }, [
          h('div', { class: 'autologon-fields' }, [
            h('div', { class: 'autologon-field' }, [
              label('settings.user', 'settings.user', 'settings.helpUser'),
              h('div', { class: 'autologon-field-control' }, userNameInput),
            ]),
            h('div', { class: 'autologon-field' }, [
              label('settings.domain', 'settings.domain', 'settings.helpDomain'),
              h('div', { class: 'autologon-field-control' }, domainInput),
            ]),
            h('div', { class: 'autologon-field' }, [
              label('settings.password', 'settings.password', 'settings.helpPassword'),
              h('div', { class: 'autologon-field-control' }, passwordInput),
            ]),
          ]),
        ])

        // 底部操作栏：无背景容器，左侧当前账户信息，右侧保存。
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
          h(
            antd.Button,
            {
              type: 'primary',
              danger: leaveAlert.value,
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

        const verifyToastNode = h(Teleport, { to: 'body' }, [
          h(Transition, { name: 'autologon-toast' }, {
            default: () =>
              verifyToast.visible
                ? h(
                    'div',
                    {
                      class: [
                        'autologon-verify-toast',
                        `autologon-verify-toast--${verifyToast.tone}`,
                      ],
                      role: 'status',
                      'aria-live': 'polite',
                    },
                    [
                      h(
                        'span',
                        { class: 'autologon-verify-toast-icon' },
                        h(
                          icons[
                            verifyToast.tone === 'ok'
                              ? 'CheckCircleFilled'
                              : 'CloseCircleFilled'
                          ]
                        )
                      ),
                      h('span', { class: 'autologon-verify-toast-text' }, verifyToast.message),
                    ]
                  )
                : null,
          }),
        ])

        const headerRefreshNode = h(Teleport, { to: '.app-page-header' }, [
          h(
            antd.Button,
            {
              icon: h(icons.ReloadOutlined),
              class: 'autologon-header-refresh',
              disabled: saving.value || loading.value,
              onClick: () => {
                void load()
              },
            },
            { default: () => t('settings.refresh') }
          ),
        ])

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
          verifyToastNode,
          headerRefreshNode,
        ])
      }
    },
  })
})()