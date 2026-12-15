globalThis.__AUTO_MAS_PLUGIN_MODULE__ = (function () {
  const { vue, antd, ui, icons } = globalThis.__AUTO_MAS_HOST__
  const { computed, defineComponent, h, onMounted, reactive, ref } = vue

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
      const error = ref('')
      const status = ref(null)
      const profiles = ref([])
      const selectedProfileId = ref('')
      const profileSaving = ref(false)
      const profileEditor = reactive({
        open: false,
        id: '',
        name: '',
        userName: '',
        domain: '',
      })
      const diag = reactive({
        loading: false,
        result: null,
        error: '',
        time: '',
      })
      const form = reactive({
        userName: '',
        domain: '',
        password: '',
        enabled: true,
      })

      function applyStatus(data) {
        status.value = data
        profiles.value = Array.isArray(data?.profiles) ? data.profiles : []
        const detectedUser = data?.currentUserName || ''
        const detectedDomain = data?.currentDomain || ''
        // Winlogon 里没有配置过账户时，用当前 Windows 登录账户作为初始值。
        form.userName = data?.userName || detectedUser || ''
        form.domain = data?.domain || detectedDomain || ''
        form.enabled = Boolean(data?.enabled)
        // 密码不回填；留空表示保持现有 LSA 密钥。
        form.password = ''
        const active = profiles.value.find(item => item.active)
        selectedProfileId.value = active ? active.id : ''
      }

      function setProfiles(list, preferredId) {
        profiles.value = Array.isArray(list) ? list : []
        if (preferredId) selectedProfileId.value = preferredId
        if (
          selectedProfileId.value &&
          !profiles.value.some(item => item.id === selectedProfileId.value)
        ) {
          selectedProfileId.value = ''
        }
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
                ? t('settings.profiles.switchPasswordRequired')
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

      const selectedProfile = computed(
        () => profiles.value.find(item => item.id === selectedProfileId.value) || null
      )
      const profileOptions = computed(() =>
        profiles.value.map(item => ({
          value: item.id,
          label: `${item.name} · ${item.domain ? `${item.domain}\\` : ''}${item.userName}`,
        }))
      )

      function selectProfile(id) {
        selectedProfileId.value = id || ''
        if (!id) return
        const profile = profiles.value.find(item => item.id === id)
        if (!profile) return
        form.userName = profile.userName || ''
        form.domain = profile.domain || ''
        form.password = ''
        panel.notify('info', t('settings.profiles.loaded', { name: profile.name }))
      }

      function openProfileEditor(mode) {
        if (mode === 'edit') {
          const profile = selectedProfile.value
          if (!profile) return
          profileEditor.open = true
          profileEditor.id = profile.id
          profileEditor.name = profile.name
          profileEditor.userName = profile.userName
          profileEditor.domain = profile.domain
          return
        }
        profileEditor.open = true
        profileEditor.id = ''
        profileEditor.name = ''
        profileEditor.userName = (form.userName || '').trim()
        profileEditor.domain = (form.domain || '').trim()
      }

      function closeProfileEditor() {
        profileEditor.open = false
      }

      async function submitProfile() {
        if (profileSaving.value) return
        const isEdit = Boolean(profileEditor.id)
        const name = profileEditor.name.trim()
        const userName = profileEditor.userName.trim()
        if (!name) {
          panel.notify('warning', t('settings.profiles.nameRequired'))
          return
        }
        if (name.length > 32) {
          panel.notify('warning', t('settings.profiles.tooLong'))
          return
        }
        if (!userName) {
          panel.notify('warning', t('settings.userRequired'))
          return
        }
        profileSaving.value = true
        try {
          const result = await panel.request('POST', '/profiles/save', {
            id: profileEditor.id,
            name,
            userName,
            domain: profileEditor.domain.trim(),
          })
          if (!result.ok || result.data?.code !== 200) {
            throw new Error(result.data?.message || t('settings.profiles.saveFailed'))
          }
          const savedId = result.data.data?.savedId || profileEditor.id
          setProfiles(result.data.data?.profiles, savedId)
          profileEditor.open = false
          panel.notify('success', t(isEdit ? 'settings.profiles.updated' : 'settings.profiles.saved'))
        } catch (exception) {
          panel.notify('error', String(exception?.message || exception || t('settings.profiles.saveFailed')))
        } finally {
          profileSaving.value = false
        }
      }

      async function deleteProfile() {
        const profile = selectedProfile.value
        if (!profile) return
        try {
          const result = await panel.request('POST', '/profiles/delete', { id: profile.id })
          if (!result.ok || result.data?.code !== 200) {
            throw new Error(result.data?.message || t('settings.profiles.deleteFailed'))
          }
          setProfiles(result.data.data?.profiles, '')
          panel.notify('success', t('settings.profiles.deleted'))
        } catch (exception) {
          panel.notify('error', String(exception?.message || exception || t('settings.profiles.deleteFailed')))
        }
      }

      async function runDiagnose() {
        if (diag.loading) return
        diag.loading = true
        diag.error = ''
        try {
          const result = await panel.request('POST', '/diagnose', {})
          if (!result.ok || result.data?.code !== 200) {
            throw new Error(result.data?.message || t('settings.diag.failed'))
          }
          const data = result.data.data || {}
          diag.result = Array.isArray(data.items) ? data.items : []
          const now = new Date()
          const pad = value => String(value).padStart(2, '0')
          diag.time = `${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`
        } catch (exception) {
          diag.error = String(exception?.message || exception || t('settings.diag.failed'))
          diag.result = null
        } finally {
          diag.loading = false
        }
      }

      const diagSummary = computed(() => {
        const items = diag.result || []
        let errors = 0
        let warnings = 0
        for (const item of items) {
          if (item.level === 'error') errors += 1
          else if (item.level === 'warn') warnings += 1
        }
        return { errors, warnings, total: items.length }
      })
      const diagTone = computed(() => {
        if (!diag.result) return 'neutral'
        const summary = diagSummary.value
        if (summary.errors > 0) return 'error'
        if (summary.warnings > 0) return 'warning'
        return 'success'
      })
      const diagLabel = computed(() => {
        const summary = diagSummary.value
        if (summary.errors > 0 || summary.warnings > 0) {
          return t('settings.diag.issues', {
            errors: summary.errors,
            warnings: summary.warnings,
          })
        }
        return t('settings.diag.passed')
      })
      const diagPassedText = computed(() => {
        const summary = diagSummary.value
        if (summary.errors === 0 && summary.warnings === 0) {
          return t('settings.diag.summaryPassed', { count: summary.total })
        }
        return ''
      })

      function fillCurrentAccount() {
        if (!status.value?.currentUserName) return
        form.userName = status.value.currentUserName
        form.domain = status.value.currentDomain || ''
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

      const renderProfiles = () => {
        const current = selectedProfile.value
        return h('div', { class: 'autologon-profiles' }, [
          h('div', { class: 'autologon-profiles-head' }, [
            h('span', { class: 'autologon-field-label' }, [
              h('span', {}, t('settings.profiles.label')),
              help('settings.profiles.label', 'settings.profiles.help'),
            ]),
            h(
              antd.Button,
              {
                size: 'small',
                icon: h(icons.PlusOutlined),
                disabled: saving.value || profileSaving.value,
                onClick: () => openProfileEditor('create'),
              },
              { default: () => t('settings.profiles.create') }
            ),
          ]),
          profiles.value.length
            ? h('div', { class: 'autologon-profiles-row' }, [
                h(
                  antd.Select,
                  {
                    class: 'autologon-profile-select',
                    value: selectedProfileId.value || undefined,
                    placeholder: t('settings.profiles.placeholder'),
                    options: profileOptions.value,
                    disabled: saving.value || profileSaving.value,
                    onChange: value => selectProfile(value),
                  }
                ),
                current?.active
                  ? h('span', { class: 'autologon-profile-active' }, [
                      h(icons.CheckCircleFilled),
                      h('span', {}, t('settings.profiles.active')),
                    ])
                  : null,
                h('div', { class: 'autologon-profile-buttons' }, [
                  h(
                    antd.Button,
                    {
                      size: 'small',
                      type: 'text',
                      icon: h(icons.EditOutlined),
                      disabled: !current || saving.value || profileSaving.value,
                      onClick: () => openProfileEditor('edit'),
                    },
                    { default: () => t('settings.profiles.edit') }
                  ),
                  h(
                    antd.Popconfirm,
                    {
                      title: t('settings.profiles.deleteConfirm', { name: current?.name || '' }),
                      okText: t('settings.profiles.deleteOk'),
                      cancelText: t('settings.profiles.deleteCancel'),
                      okButtonProps: { danger: true },
                      onConfirm: () => void deleteProfile(),
                    },
                    {
                      default: () =>
                        h(
                          antd.Button,
                          {
                            size: 'small',
                            type: 'text',
                            danger: true,
                            icon: h(icons.DeleteOutlined),
                            disabled: !current || saving.value || profileSaving.value,
                          },
                          { default: () => t('settings.profiles.delete') }
                        ),
                    }
                  ),
                ]),
              ])
            : h('div', { class: 'autologon-profiles-empty' }, t('settings.profiles.empty')),
          profileEditor.open
            ? h('div', { class: 'autologon-profile-editor' }, [
                h(
                  'div',
                  { class: 'autologon-profile-editor-title' },
                  t(profileEditor.id ? 'settings.profiles.editorEdit' : 'settings.profiles.editorCreate')
                ),
                h('div', { class: 'autologon-profile-editor-grid' }, [
                  field(
                    label('settings.profiles.name'),
                    h(antd.Input, {
                      value: profileEditor.name,
                      placeholder: t('settings.profiles.namePlaceholder'),
                      maxlength: 32,
                      disabled: profileSaving.value,
                      'onUpdate:value': value => {
                        profileEditor.name = value
                      },
                    })
                  ),
                  field(
                    label('settings.user'),
                    h(antd.Input, {
                      value: profileEditor.userName,
                      placeholder: t('settings.userPlaceholder'),
                      disabled: profileSaving.value,
                      'onUpdate:value': value => {
                        profileEditor.userName = value
                      },
                    })
                  ),
                  field(
                    label('settings.domain'),
                    h(antd.Input, {
                      value: profileEditor.domain,
                      placeholder: t('settings.domainPlaceholder'),
                      disabled: profileSaving.value,
                      'onUpdate:value': value => {
                        profileEditor.domain = value
                      },
                    })
                  ),
                ]),
                h('div', { class: 'autologon-profile-editor-footer' }, [
                  h(
                    antd.Button,
                    { size: 'small', disabled: profileSaving.value, onClick: closeProfileEditor },
                    { default: () => t('settings.profiles.cancel') }
                  ),
                  h(
                    antd.Button,
                    {
                      size: 'small',
                      type: 'primary',
                      loading: profileSaving.value,
                      onClick: () => void submitProfile(),
                    },
                    { default: () => t('settings.profiles.save') }
                  ),
                ]),
              ])
            : null,
        ])
      }

      const renderDiagnose = () => {
        const items = diag.result || []
        const hero = diag.error
          ? h(antd.Alert, {
              type: 'error',
              showIcon: true,
              class: 'autologon-settings-alert',
              message: diag.error,
            })
          : diag.loading
            ? h('div', { class: 'autologon-diag-loading' }, [
                h(antd.Spin, { size: 'small' }),
                h('span', {}, t('settings.diag.running')),
              ])
            : diag.result
              ? [
                  h('div', { class: 'autologon-diag-summary' }, [
                    h(ui.StatusChip, { tone: diagTone.value }, { default: () => diagLabel.value }),
                    diagPassedText.value
                      ? h('span', { class: 'autologon-diag-summary-text' }, diagPassedText.value)
                      : null,
                    h(
                      'span',
                      { class: 'autologon-diag-time' },
                      t('settings.diag.checkedAt', { time: diag.time })
                    ),
                  ]),
                  h(
                    'div',
                    { class: 'autologon-diag-list' },
                    items.map((item, index) =>
                      h(
                        'div',
                        {
                          key: `${item.key}-${index}`,
                          class: ['autologon-diag-item', `autologon-diag-item--${item.level}`],
                        },
                        [
                          h(
                            'span',
                            { class: 'autologon-diag-icon' },
                            h(icons[LEVEL_ICONS[item.level] || 'InfoCircleFilled'])
                          ),
                          h('div', { class: 'autologon-diag-body' }, [
                            h(
                              'span',
                              { class: 'autologon-diag-title' },
                              t(`settings.diag.items.${item.key}.title`)
                            ),
                            h(
                              'span',
                              { class: 'autologon-diag-detail' },
                              t(
                                `settings.diag.items.${item.key}.${item.code || item.level}`,
                                item.params || {}
                              )
                            ),
                          ]),
                        ]
                      )
                    )
                  ),
                ]
              : h('div', { class: 'autologon-diag-idle' }, [
                  h('span', { class: 'autologon-diag-idle-icon' }, h(icons.SafetyCertificateOutlined)),
                  h('span', { class: 'autologon-diag-idle-text' }, t('settings.diag.idle')),
                ])

        return h(
          ui.SectionCard,
          {
            variant: 'card',
            title: t('settings.diag.title'),
          },
          {
            actions: () =>
              h(
                antd.Button,
                {
                  icon: h(icons.SafetyCertificateOutlined),
                  loading: diag.loading,
                  disabled: saving.value,
                  onClick: () => void runDiagnose(),
                },
                { default: () => t(diag.result ? 'settings.diag.rerun' : 'settings.diag.run') }
              ),
            default: () => [
              hero,
              h(antd.Alert, {
                type: 'info',
                showIcon: true,
                class: 'autologon-security-note',
                message: t('settings.diag.uacHint'),
              }),
            ],
          }
        )
      }

      return () => {
        if (loading.value && !status.value) {
          return h('div', { class: 'autologon-settings-loading' }, [
            h(antd.Spin, { size: 'small' }),
            h('span', { class: 'autologon-settings-loading-text' }, t('settings.loading')),
          ])
        }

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
                          },
                        })
                      ),
                  }),
                ],
              }),
              field(
                label('settings.password', 'settings.password', 'settings.helpPassword'),
                h(antd.Input.Password, {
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
              ),
              h('div', { class: 'autologon-enable-row' }, [
                h('div', { class: 'autologon-enable-copy' }, [
                  h('span', { class: 'autologon-enable-label' }, [
                    h('span', {}, t('settings.enable')),
                    help('settings.enable', 'settings.helpEnable'),
                  ]),
                ]),
                h(antd.Switch, {
                  checked: form.enabled,
                  disabled: saving.value,
                  'aria-label': t('settings.enable'),
                  onChange: value => {
                    form.enabled = value
                  },
                }),
              ]),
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
                        onClick: () => void load(),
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

        return h('div', { class: 'autologon-settings-page' }, [
          h(
            ui.SectionCard,
            {
              variant: 'card',
              title: t('settings.title'),
            },
            {
              default: () => [statusBanner, renderProfiles(), formBody],
            }
          ),
          h(
            ui.SectionCard,
            {
              variant: 'card',
              title: t('settings.statusSection'),
            },
            {
              default: () => [stats, ...alerts],
            }
          ),
          renderDiagnose(),
        ])
      }
    },
  })
})()