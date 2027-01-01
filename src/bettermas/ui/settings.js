globalThis.__AUTO_MAS_PLUGIN_MODULE__ = (function () {
  const { vue, antd, ui, icons } = globalThis.__AUTO_MAS_HOST__
  const { computed, defineComponent, h, nextTick, onBeforeUnmount, onMounted, reactive, ref, Teleport, Transition, TransitionGroup, watch } =
        vue

  const NOTICE_STORAGE_KEY = 'bettermas.permissionHintDismissed'

  const ACTIVITY_SHOW_CARDS_STORAGE_KEY = 'bettermas.activityShowCards'

  const PLUGIN_SCRIPT_URL = (() => {
    try {
      const current = typeof document !== 'undefined' ? document.currentScript : null
      return current && current.src ? String(current.src) : ''
    } catch {
      return ''
    }
  })()

  function pluginStaticAssetUrl(file) {
    if (!file || !PLUGIN_SCRIPT_URL) return ''
    try {
      const scriptUrl = new URL(
        PLUGIN_SCRIPT_URL,
        typeof window !== 'undefined' ? window.location.href : undefined
      )
      const basePath = scriptUrl.pathname.slice(0, scriptUrl.pathname.lastIndexOf('/'))
      return `${scriptUrl.origin}${basePath}/assets/${file}`
    } catch {
      return ''
    }
  }

  function readDismissedVersion() {
    try {
      return window.localStorage.getItem(NOTICE_STORAGE_KEY) || ''
    } catch {
      return ''
    }
  }

  function readActivityShowCards() {
    try {
      const stored = window.localStorage.getItem(ACTIVITY_SHOW_CARDS_STORAGE_KEY)
      if (stored === '0') return false
      if (stored === '1') return true
    } catch {

    }
    return true
  }

  function writeActivityShowCards(value) {
    try {
      window.localStorage.setItem(ACTIVITY_SHOW_CARDS_STORAGE_KEY, value ? '1' : '0')
    } catch {

    }
  }

  function prefersReducedMotion() {
    try {
      return (
        typeof window !== 'undefined' &&
        typeof window.matchMedia === 'function' &&
        window.matchMedia('(prefers-reduced-motion: reduce)').matches
      )
    } catch (error) {
      return false
    }
  }

  const FOCUS_SETTING_KEYS = ['autoLogin', 'resolution', 'ime', 'activity', 'log', 'signflow', 'recorder', 'qqbot']

  function readFocusSettingKey() {
    try {
      const hash = String((typeof window !== 'undefined' && window.location.hash) || '')
      const queryIndex = hash.indexOf('?')
      const search =
        queryIndex >= 0
          ? hash.slice(queryIndex + 1)
          : String((typeof window !== 'undefined' && window.location.search) || '').replace(/^\?/, '')
      const key = String(new URLSearchParams(search).get('focus') || '').trim()
      return FOCUS_SETTING_KEYS.includes(key) ? key : ''
    } catch {
      return ''
    }
  }

  function readSettingsRecordUid() {
    try {
      const hash = String((typeof window !== 'undefined' && window.location.hash) || '')
      const match = /^#\/plugins\/([^/?#]+)\/settings(?:[?#]|$)/.exec(hash)
      return match ? decodeURIComponent(match[1]) : ''
    } catch {
      return ''
    }
  }

  function returnToToolsTab() {
    const uid = readSettingsRecordUid()
    try {
      if (typeof window !== 'undefined') window.location.hash = '#/tools'
    } catch {
      return
    }
    if (!uid || typeof document === 'undefined') return
    let attempts = 0
    const isTargetTab = tab => {
      const dataKey = tab.getAttribute('data-node-key') || (tab.dataset && tab.dataset.nodeKey) || ''
      if (dataKey && dataKey === uid) return true
      const button = tab.querySelector('.ant-tabs-tab-btn')
      const id = String((button && button.getAttribute('id')) || '')
      const controls = String((button && button.getAttribute('aria-controls')) || '')
      return (
        id.endsWith(`-tab-${uid}`) ||
        id.endsWith(`-${uid}`) ||
        controls.endsWith(`-panel-${uid}`) ||
        controls.endsWith(`-${uid}`)
      )
    }
    const trySelect = () => {
      attempts += 1
      const hash = String((typeof window !== 'undefined' && window.location.hash) || '')
      if (!hash.startsWith('#/tools')) return
      let matched = null
      document.querySelectorAll('.tools-tabs .ant-tabs-tab').forEach(tab => {
        if (matched) return
        if (isTargetTab(tab)) matched = tab
      })
      if (!matched) {
        if (attempts < 100) window.setTimeout(trySelect, 50)
        return
      }
      if (matched.classList.contains('ant-tabs-tab-active')) return
      const clickTarget = matched.querySelector('.ant-tabs-tab-btn') || matched
      try {
        clickTarget.click()
      } catch {

      }
      window.setTimeout(() => {
        if (!matched.isConnected || matched.classList.contains('ant-tabs-tab-active')) return
        try {
          matched.click()
        } catch {

        }
      }, 120)
    }
    window.setTimeout(trySelect, 30)
  }

  let hostNotifyWatchCleanup = null
  function openHostNotifySettings() {
    if (hostNotifyWatchCleanup) {
      hostNotifyWatchCleanup()
      hostNotifyWatchCleanup = null
    }
    try {
      if (typeof window !== 'undefined') window.location.hash = '#/settings?tab=notify'
    } catch {
      return
    }
    if (typeof document === 'undefined') return
    const isNotifyTab = tab => {
      const dataKey = tab.getAttribute('data-node-key') || (tab.dataset && tab.dataset.nodeKey) || ''
      if (dataKey === 'notify') return true
      const button = tab.querySelector('.ant-tabs-tab-btn')
      const id = String((button && button.getAttribute('id')) || '')
      const controls = String((button && button.getAttribute('aria-controls')) || '')
      return (
        id.endsWith('-tab-notify') ||
        id.endsWith('-notify') ||
        controls.endsWith('-panel-notify') ||
        controls.endsWith('-notify')
      )
    }
    const findNotifyTab = () => {
      let matched = null
      document.querySelectorAll('.settings-tabs .ant-tabs-tab').forEach(tab => {
        if (matched) return
        if (isNotifyTab(tab)) matched = tab
      })
      return matched
    }
    const selectNotifyTab = matched => {
      if (!matched) return false
      if (matched.classList.contains('ant-tabs-tab-active')) return true
      const clickTarget = matched.querySelector('.ant-tabs-tab-btn') || matched
      try {
        clickTarget.click()
      } catch {

      }
      window.setTimeout(() => {
        if (!matched.isConnected || matched.classList.contains('ant-tabs-tab-active')) return
        try {
          matched.click()
        } catch {

        }
      }, 120)
      return true
    }
    let observer = null
    let timer = null
    let elapsed = 0
    const intervalMs = 100
    const maxWaitMs = 60000
    const cleanup = () => {
      if (timer) {
        window.clearInterval(timer)
        timer = null
      }
      if (observer) {
        try {
          observer.disconnect()
        } catch {

        }
        observer = null
      }
      if (hostNotifyWatchCleanup === cleanup) hostNotifyWatchCleanup = null
    }
    const check = () => {
      const hash = String((typeof window !== 'undefined' && window.location.hash) || '')
      if (!hash.startsWith('#/settings')) return false
      const matched = findNotifyTab()
      if (!matched) return false
      if (selectNotifyTab(matched)) {
        cleanup()
        return true
      }
      return false
    }
    const startWatch = () => {
      if (check()) return

      if (typeof MutationObserver !== 'undefined' && document.body) {
        try {
          observer = new MutationObserver(() => {
            check()
          })
          observer.observe(document.body, { childList: true, subtree: true })
        } catch {
          observer = null
        }
      }
      timer = window.setInterval(() => {
        elapsed += intervalMs
        if (check() || elapsed >= maxWaitMs) cleanup()
      }, intervalMs)
      hostNotifyWatchCleanup = cleanup
    }
    window.setTimeout(startWatch, 30)
  }

  function versionLine(version) {
    const match = /^\s*[vV]?(\d+)\.(\d+)/.exec(String(version || ''))
    return match ? `${Number(match[1])}.${Number(match[2])}` : ''
  }

  return defineComponent({
    name: 'BetterMasSettings',
    props: {
      panel: { type: Object, required: true },
    },
    setup(props) {
      const panel = props.panel
      const t = (key, params) => panel.t(key, params)
      const loading = ref(true)
      const saving = ref(false)
      const expanded = ref(false)
      const focusCardKey = readFocusSettingKey()
      const error = ref('')
      const status = ref(null)
      const runtime = ref(null)

      const SETTINGS_SKELETON_TITLE_WIDTHS = [64, 112, 64, 80, 128, 96]
      function settingsSkeletonNode(options = {}) {
        return h(
          'div',
          {
            class: [
              'bettermas-settings-skeleton',
              { 'is-overlay': Boolean(options.overlay), 'is-leaving': Boolean(options.leaving) },
            ],
            'aria-hidden': 'true',
          },
          SETTINGS_SKELETON_TITLE_WIDTHS.map((width, index) =>
            h('div', { class: 'bettermas-skel-card', key: index }, [
              h('span', {
                class: 'bettermas-skel-block bettermas-skel-title',
                style: { width: `${width}px` },
              }),
              h('span', { class: 'bettermas-skel-card-actions' }, [
                h('span', { class: 'bettermas-skel-block bettermas-skel-switch' }),
                h('span', { class: 'bettermas-skel-block bettermas-skel-chevron' }),
              ]),
            ])
          )
        )
      }
      const skeletonLeaving = ref(false)
      const contentRevealing = ref(false)
      let skeletonRevealTimer = null
      watch(
        () => loading.value && !status.value,
        (pending, previous) => {
          if (previous && !pending && status.value) {
            skeletonLeaving.value = true
            contentRevealing.value = true
            if (skeletonRevealTimer) window.clearTimeout(skeletonRevealTimer)
            skeletonRevealTimer = window.setTimeout(() => {
              skeletonRevealTimer = null
              skeletonLeaving.value = false
              contentRevealing.value = false
            }, 580)
          }
        }
      )
      onBeforeUnmount(() => {
        if (skeletonRevealTimer) window.clearTimeout(skeletonRevealTimer)
        skeletonRevealTimer = null
      })
      const behavior = reactive({
        resolution: { enabled: false, restore: true, rules: [] },
        ime: { enabled: false, lock: false, restore: true },
        log: { enabled: true, autoAfterTask: true, days: 7, attachToNotification: false },
        recorder: {
          enabled: false,
          captureMode: 'fullscreen',
          resolution: 'original',
          fps: 30,
          bufferSeconds: 60,
          segmentSeconds: 8,
          showCursor: true,
          recordSystemAudio: false,
          hardwareEncoding: true,
          autoSnapshotOnLogError: true,
          attachToNotification: false,
          saveDir: '',
          autoCleanMode: 'off',
          autoCleanDays: 0,
          autoCleanSizeGB: 5,
        },
      })

      const recorderRuntime = reactive({
        loaded: false,
        loading: false,
        state: 'stopped',
        error: '',
        messageKey: 'idle',
        messageDetail: '',
        lastFailed: false,
        lastPath: '',
        lastSnapshotPath: '',
        testing: false,
        savingReplay: false,
        pickingDir: false,
        effectiveSaveDir: '',
        saveDirError: '',
        cleanupDays: 7,
      })

      const qqBot = reactive({
        loaded: false,
        loading: false,
        saving: false,
        expanded: false,
        enabled: false,
        supported: false,
        hooked: false,
        hostBound: false,
        hostEnabled: false,
        gatewayOnline: false,
        adminName: '',
        adminMasked: '',
        lastError: '',
        panelState: 'disabled',
        panelReady: false,
        panelError: '',
        taskControl: false,
        pluginManage: false,
        highRisk: false,
      })
      const QQ_BOT_PERMISSIONS = [
        { field: 'taskControl', configField: 'TaskControl' },
        { field: 'pluginManage', configField: 'PluginManage' },
        { field: 'highRisk', configField: 'HighRisk' },
      ]
      const RECORDER_CAPTURE_MODES = ['fullscreen', 'window']
      const RECORDER_RESOLUTIONS = ['original', '1440p', '1080p', '720p', '480p']
      const RECORDER_FPS_OPTIONS = [30, 60, 90, 120]
      const RECORDER_BUFFER_OPTIONS = [60, 180, 300, 600]
      const RECORDER_SEGMENT_OPTIONS = [4, 6, 8, 10, 15]
      const RECORDER_CLEAN_MODES = ['off', 'time', 'size']
      const normalizeBufferSeconds = value => {
        const numeric = Number(value)
        if (!Number.isFinite(numeric)) return RECORDER_BUFFER_OPTIONS[0]
        return RECORDER_BUFFER_OPTIONS.reduce((best, option) => {
          const delta = Math.abs(option - numeric)
          const bestDelta = Math.abs(best - numeric)
          if (delta < bestDelta || (delta === bestDelta && option > best)) return option
          return best
        }, RECORDER_BUFFER_OPTIONS[0])
      }
      const RECORDER_RESOLUTION_SIZES = {
        '1440p': [2560, 1440],
        '1080p': [1920, 1080],
        '720p': [1280, 720],
        '480p': [854, 480],
      }
      const formatRecorderSize = bytes => {
        if (!Number.isFinite(bytes) || bytes <= 0) return '0 MB'
        if (bytes >= 1024 ** 3) return `${(bytes / 1024 ** 3).toFixed(1)} GB`
        return `${Math.max(1, Math.round(bytes / 1024 ** 2))} MB`
      }

      const estimateRecorderBufferBytes = (seconds, resolution, fps) => {
        let width = 1920
        let height = 1080
        if (RECORDER_RESOLUTION_SIZES[resolution]) {
          ;[width, height] = RECORDER_RESOLUTION_SIZES[resolution]
        } else if (typeof window !== 'undefined' && window.screen) {
          const scale = Number(window.devicePixelRatio) || 1
          width = Math.round((Number(window.screen.width) || 1920) * scale)
          height = Math.round((Number(window.screen.height) || 1080) * scale)
        }
        const bitrate = Math.min(40_000_000, Math.max(2_000_000, width * height * fps * 0.14))
        return (bitrate / 8) * Math.max(0, Number(seconds) || 0)
      }
      const normalizeFps = value => {
        const numeric = Math.round(Number(value) || 30)
        return RECORDER_FPS_OPTIONS.includes(numeric) ? numeric : 30
      }
      const behaviorSaving = reactive({ resolution: false, ime: false, log: false, activity: false, signflow: false, recorder: false })

      const behaviorToggleUi = reactive({
        resolution: { pending: false, field: '', error: '', errorField: '' },
        ime: { pending: false, field: '', error: '', errorField: '' },
        log: { pending: false, field: '', error: '', errorField: '' },
        activity: { pending: false, field: '', error: '', errorField: '' },
        signflow: { pending: false, field: '', error: '', errorField: '' },
        recorder: { pending: false, field: '', error: '', errorField: '' },
      })
      const behaviorWatchSuppressed = { resolution: false, ime: false, log: false, activity: false, signflow: false, recorder: false }

      const signflowAccountOptimistic = reactive({})
      const EMPTY_ACCOUNT_OPTIMISTIC = { pending: false, error: '' }
      const accountOptimisticOf = uid => signflowAccountOptimistic[String(uid || '')] || EMPTY_ACCOUNT_OPTIMISTIC

      const behaviorExpanded = reactive({ resolution: false, ime: false, log: false, activity: false, signflow: false, recorder: false })

      const behaviorBaseline = reactive({ resolution: '', ime: '', log: '', activity: '', signflow: '', recorder: '' })
      const behaviorLeaveAlert = reactive({ resolution: false, ime: false, log: false, activity: false, signflow: false, recorder: false })
      const behaviorAutoError = reactive({ resolution: '', ime: '', log: '', activity: '', signflow: '', recorder: '' })
      const behaviorSavePromises = { resolution: null, ime: null, log: null, activity: null, signflow: null, recorder: null }
      const behaviorAutoSaveTimers = { resolution: null, ime: null, log: null, activity: null, signflow: null, recorder: null }
      let behaviorSaveChain = Promise.resolve()
      let focusApplied = false
      const focusExpandingKey = ref('')
      let focusFlashTimer = null
      let focusExpandTimer = null
      let focusExpandResolve = null

      const activity = reactive({
        loaded: false,
        loading: false,
        syncing: false,
        error: '',
        enabled: false,
        autoSync: true,
        attachToNotification: false,
        notifying: false,
        games: [],
        intervalHours: 6,
        minIntervalHours: 1,
        maxIntervalHours: 48,
        syncCooldownMinutes: 30,
        syncCached: false,
        endingSoonDays: 3,
        gameOptions: [],
        now: '',
        today: '',
        sync: {},
        summary: { total: 0, ongoing: 0, ending: 0, upcoming: 0, ended: 0 },
        activities: [],
        timeline: { start: '', end: '', total: 0, days: [] },
      })
      const activityView = reactive({
        expanded: false,
        gamesExpanded: false,
        showCards: readActivityShowCards(),
        game: 'all',
      })

      const SIGNFLOW_TOKEN_FIELDS = [
        { field: 'SklandToken', labelKey: 'settings.signflow.token.skland', platform: 'skland', qrPlatform: 'skland', smsPlatform: 'skland' },
        { field: 'MiyousheToken', labelKey: 'settings.signflow.token.miyoushe', platform: 'miyoushe', qrPlatform: 'miyoushe', smsPlatform: 'miyoushe' },
        { field: 'KuroToken', labelKey: 'settings.signflow.token.kuro', platform: 'kuro', smsPlatform: 'kuro' },
        { field: 'TaygedoToken', labelKey: 'settings.signflow.token.taygedo', platform: 'taygedo', smsPlatform: 'taygedo', passwordLogin: true },
      ]

      const SIGNFLOW_PROVIDER_CREDENTIAL = { cloud_genshin: 'miyoushe', cloud_starrail: 'miyoushe' }
      const SIGNFLOW_QR_PLATFORMS = { miyoushe: 'settings.signflow.token.miyoushe', skland: 'settings.signflow.token.skland' }
      const SIGNFLOW_SMS_PLATFORMS = {
        miyoushe: 'settings.signflow.token.miyoushe',
        skland: 'settings.signflow.token.skland',
        kuro: 'settings.signflow.token.kuro',
        taygedo: 'settings.signflow.token.taygedo',
      }

      const SIGNFLOW_SMS_CODE_LENGTH = 6
      const SIGNFLOW_SMS_CODE_EMPTY_CELLS = ['', '', '', '', '', '']
      const SIGNFLOW_STATE_KEYS = ['pending', 'running', 'waiting', 'done', 'failed', 'blocked']
      const SIGNFLOW_RESULT_KEYS = ['success', 'already', 'skipped', 'failed', 'risk']
      const signflow = reactive({
        loaded: false,
        loading: false,
        error: '',
        accepting: '',
        enabled: false,
        autoOnStartup: true,
        autoOnScriptRun: false,
        miyousheCoin: false,
        kuroCoin: false,
        taygedoCoin: false,
        notify: true,
        captchaAuto: true,
        autoRefreshCredentials: true,
        refreshingCredentials: '',
        pwd: {
          open: false,
          platform: '',
          phone: '',
          password: '',
          busy: false,
          message: '',
        },
        data: null,
        editor: null,
        editorSaving: false,
        credentialValidating: false,
        editorError: '',
        qr: {
          open: false,
          platform: '',
          label: '',
          loginId: '',
          qrUrl: '',
          status: '',
          message: '',
          timer: null,
        },
        sms: {
          open: false,
          platform: '',
          label: '',
          loginId: '',
          captchaId: '',
          captchaMode: 'geetest4',
          captchaGt: '',
          captchaChallenge: '',
          captchaRiskType: '',
          captchaSessionId: '',
          captchaNewCaptcha: true,
          phone: '',
          code: '',
          codeCells: ['', '', '', '', '', ''],
          sent: false,
          sending: false,
          loggingIn: false,
          cooldown: 0,
          cooldownTimer: null,
          status: '',
          message: '',
          captchaOpen: false,
          captchaNonce: '',
          captchaReady: false,
          captchaError: '',
        },
      })
      const LOG_DAYS_OPTIONS = [1, 3, 7, 14, 30]
      const LOG_SOFTWARE_GAME_LABELS = {
        bettergi: '原神',
        m7a: '崩坏：星穹铁道',
        maa: '明日方舟',
        maaend: '明日方舟：终末地',
        m9a: '重返未来：1999',
        baah: '蔚蓝档案',
        mss: '星塔旅人',
        aalc: '边狱巴士',
        maafgo: 'FGO',
      }
      const logSummary = reactive({
        loaded: false,
        scanning: false,
        clearing: false,
        notifying: false,
        softDeleted: false,
        data: null,
      })
      const catalog = reactive({ presets: [], scripts: [], running: [] })
      const noteDismissed = ref(false)

      const helpOpenKey = ref('')
      const verify = reactive({
        loading: false,
      })
      const verifyToast = reactive({
        visible: false,
        tone: 'ok',
        message: '',
      })
      let verifyToastTimer = null
      let ruleKeySeed = 0
      const nextRuleKey = () => ++ruleKeySeed

      const VERIFY_TOAST_MS = 2600

      const UNDO_SNACKBAR_MS = 6000
      const undoSnackbar = reactive({
        visible: false,
        kind: '',
        targetId: '',
        message: '',
        hovered: false,
        focused: false,
        paused: false,
        remainingMs: UNDO_SNACKBAR_MS,
        seq: 0,
      })

      const hiddenSignflowAccountUids = reactive({})
      let undoSnackbarTimer = null
      let undoSnackbarDeadline = 0
      let pendingUndoEntry = null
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

      const baseline = reactive({
        userName: '',
        domain: '',
        enabled: true,
      })

      const inlineValidation = reactive({
        userName: { touched: false, edited: false, typing: false, serverMessage: '' },
        domain: { touched: false, edited: false, typing: false },
        password: { touched: false, edited: false, typing: false, serverMessage: '' },
        signflowName: { touched: false, edited: false, typing: false },
        smsPhone: { touched: false, edited: false, typing: false },
      })
      const inlineFieldRefs = {
        userName: null,
        domain: null,
        password: null,
        signflowName: null,
        smsPhone: null,
      }

      function inlineResult(touched, message, fieldState = null) {
        if (message === null) return { state: 'default', message: '' }
        if (!touched) return { state: 'default', message: '' }
        if (!message) return { state: 'valid', message: '' }

        if (fieldState && fieldState.typing) return { state: 'default', message: '' }
        return { state: 'invalid', message }
      }

      function resetInlineFieldState(key) {
        const fieldState = inlineValidation[key]
        if (!fieldState) return
        fieldState.touched = false
        fieldState.edited = false
        fieldState.typing = false
        if (Object.prototype.hasOwnProperty.call(fieldState, 'serverMessage')) {
          fieldState.serverMessage = ''
        }
      }

      function normalizeLoginAccount(userName, domain) {
        let user = String(userName || '').trim()
        let dom = String(domain || '').trim()
        const slash = user.indexOf('\\')
        if (slash > 0 && slash < user.length - 1) {
          if (!dom) dom = user.slice(0, slash).trim()
          user = user.slice(slash + 1).trim()
        }
        return { user, domain: dom }
      }

      function loginAccountMatchesBaseline() {
        const current = normalizeLoginAccount(form.userName, form.domain)
        const saved = normalizeLoginAccount(baseline.userName, baseline.domain)
        return (
          current.user.toLowerCase() === saved.user.toLowerCase() &&
          current.domain.toLowerCase() === saved.domain.toLowerCase()
        )
      }

      function validateInlineUserName(value) {
        if (!form.enabled) return null
        const raw = String(value ?? '')
        const user = raw.trim()
        if (!user) return t('settings.inline.userRequired')

        if (raw !== user) return t('settings.inline.userSpace')
        if (user.includes('/')) return t('settings.inline.userSlash')
        const slash = user.indexOf('\\')
        if (slash !== -1) {
          const slashes = user.split('\\').length - 1
          const prefix = user.slice(0, slash).trim()
          const suffix = user.slice(slash + 1).trim()
          if (slashes > 1 || slash === 0 || slash === user.length - 1 || !prefix || !suffix) {
            return t('settings.inline.userFormat')
          }
        }
        return ''
      }

      function validateInlineDomain(value) {
        if (!form.enabled) return null
        const domain = String(value || '').trim()
        if (!domain) return null
        if (/\s/.test(domain)) return t('settings.inline.domainSpace')
        if (/[\\/]/.test(domain)) return t('settings.inline.domainSlash')
        if (domain.toLowerCase() === 'workgroup') return t('settings.inline.domainWorkgroup')
        return ''
      }

      function validateInlinePassword(value) {
        if (!form.enabled) return null
        const password = String(value || '')
        if (password.length > 0) return ''
        if (!loginAccountMatchesBaseline()) return t('settings.passwordRequired')
        if (!status.value?.secretSaved) return t('settings.inline.passwordMissing')
        return null
      }

      function validateInlineSignflowName(value) {
        const name = String(value || '').trim()
        if (!name) return t('settings.inline.signflowNameRequired')
        if (name.length > 80) return t('settings.inline.signflowNameTooLong', { count: name.length })
        const editor = signflow.editor
        const currentUid = editor && editor.mode === 'edit' ? String(editor.uid || '') : ''
        const accounts = Array.isArray(signflow.data?.accounts) ? signflow.data.accounts : []
        const duplicate = accounts.some(
          account =>
            !isSignflowAccountPendingDelete(account) &&
            String(account?.uid || '') !== currentUid &&
            String(account?.name || '').trim() === name
        )
        if (duplicate) return t('settings.inline.signflowNameDuplicate', { name })
        return ''
      }

      function validateInlineSmsPhone(value) {
        const phone = String(value || '').trim()
        if (!phone) return t('settings.inline.smsPhoneRequired')
        if (phone.length !== 11) return t('settings.inline.smsPhoneLength', { count: phone.length })
        if (!phone.startsWith('1')) return t('settings.inline.smsPhoneFirst')
        if (!/^1[3-9]/.test(phone)) return t('settings.inline.smsPhonePrefix')
        return ''
      }

      const inlineUserName = computed(() => {
        const result = inlineResult(
          inlineValidation.userName.touched,
          validateInlineUserName(form.userName),
          inlineValidation.userName
        )
        if (result.state !== 'invalid' && inlineValidation.userName.serverMessage) {
          return { state: 'invalid', message: inlineValidation.userName.serverMessage }
        }
        return result
      })
      const inlineDomain = computed(() =>
        inlineResult(
          inlineValidation.domain.touched,
          validateInlineDomain(form.domain),
          inlineValidation.domain
        )
      )
      const inlinePassword = computed(() => {
        const result = inlineResult(
          inlineValidation.password.touched,
          validateInlinePassword(form.password),
          inlineValidation.password
        )
        if (result.state !== 'invalid' && inlineValidation.password.serverMessage) {
          return { state: 'invalid', message: inlineValidation.password.serverMessage }
        }
        return result
      })
      const inlineSignflowName = computed(() =>
        inlineResult(
          inlineValidation.signflowName.touched,
          validateInlineSignflowName(signflow.editor?.name || ''),
          inlineValidation.signflowName
        )
      )
      const inlineSmsPhone = computed(() =>
        inlineResult(
          inlineValidation.smsPhone.touched,
          validateInlineSmsPhone(signflow.sms.phone),
          inlineValidation.smsPhone
        )
      )

      function resetInlineLoginValidation() {
        resetInlineFieldState('userName')
        resetInlineFieldState('domain')
        resetInlineFieldState('password')
      }

      function inlineControlClass(state = 'default') {
        return [
          'bettermas-field-control',
          'bettermas-inline-control',
          'bettermas-float-host',
          `bettermas-inline-control--${state}`,
        ]
      }

      function inlineCheckIcon() {
        return h('span', { class: 'bettermas-inline-check', 'aria-hidden': 'true' }, [
          h(icons.CheckCircleFilled),
        ])
      }

      function inlineMessageNode(key, message) {
        if (!message) return null
        return h(
          'div',
          {
            class: 'bettermas-inline-message',
            id: `bettermas-inline-${key}-message`,
            role: 'alert',
          },
          message
        )
      }

      function fieldHintNode(key, message) {
        if (!message) return null
        return h(
          'div',
          {
            class: 'bettermas-field-hint',
            id: `bettermas-inline-${key}-hint`,
          },
          message
        )
      }

      function focusInlineField(key) {
        const target = inlineFieldRefs[key]
        if (!target) return
        try {
          if (typeof target.focus === 'function') {
            target.focus()
            return
          }
        } catch (error) {

        }
        try {
          const node = target.$el || target
          const input =
            node && typeof node.focus === 'function'
              ? node
              : node && typeof node.querySelector === 'function'
                ? node.querySelector('input')
                : null
          if (input && typeof input.focus === 'function') input.focus()
        } catch (error) {

        }
      }

      let headerHeading = null
      let headerSubtitle = null
      let headerObserver = null
      let headerResizeHandler = null

      function cleanupHeaderBadge() {
        if (headerObserver) {
          headerObserver.disconnect()
          headerObserver = null
        }
        if (headerResizeHandler) {
          window.removeEventListener('resize', headerResizeHandler)
          headerResizeHandler = null
        }
        if (headerSubtitle) {
          headerSubtitle.classList.remove('bettermas-version-badge')
          delete headerSubtitle.dataset.bettermasVersion
          headerSubtitle.style.removeProperty('--bettermas-badge-left')
          headerSubtitle.style.removeProperty('--bettermas-badge-top')
          headerSubtitle.removeAttribute('aria-label')
          headerSubtitle = null
        }
        if (headerHeading) {
          headerHeading.classList.remove('bettermas-header-decorated')
          headerHeading = null
        }
      }

      function measureTitleInkBottom(title, titleRect) {
        try {
          const range = document.createRange()
          range.selectNodeContents(title)
          const rects = range.getClientRects()
          const lineRect = rects.length ? rects[rects.length - 1] : range.getBoundingClientRect()
          const cs = window.getComputedStyle(title)
          const canvas = document.createElement('canvas')
          const ctx = canvas.getContext('2d')
          if (!ctx || !lineRect || !lineRect.height) return titleRect.bottom
          ctx.font = `${cs.fontWeight} ${cs.fontSize} ${cs.fontFamily}`
          const metrics = ctx.measureText((title.textContent || '').trim())
          const fontAscent = metrics.fontBoundingBoxAscent
          const fontDescent = metrics.fontBoundingBoxDescent
          const inkDescent = metrics.actualBoundingBoxDescent
          if (
            typeof fontAscent !== 'number' || typeof fontDescent !== 'number' || typeof inkDescent !== 'number' ||
            !isFinite(fontAscent) || !isFinite(fontDescent) || !isFinite(inkDescent) ||
            fontAscent + fontDescent <= 0
          ) {
            return titleRect.bottom
          }
          const scale = lineRect.height / (fontAscent + fontDescent)
          return lineRect.top + (fontAscent + inkDescent) * scale
        } catch (error) {
          return titleRect.bottom
        }
      }

      function decorateHeaderBadge() {
        const heading = document.querySelector('.page-header-heading')
        if (!heading) return
        const subtitle = heading.querySelector('.page-header-subtitle')
        const title = heading.querySelector('.app-page-title')
        if (!subtitle || !title) return
        const match = /^bettermas\s*[·•]\s*(.+)$/.exec((subtitle.textContent || '').trim())
        if (!match) return

        const version = match[1].trim().replace(/^[vV]/, '')
        const headingRect = heading.getBoundingClientRect()
        const titleRect = title.getBoundingClientRect()
        if (!headingRect.width || !titleRect.width) return
        if (headerSubtitle && headerSubtitle !== subtitle) cleanupHeaderBadge()
        headerHeading = heading
        headerSubtitle = subtitle

        const left = Math.max(0, titleRect.right - headingRect.left + 6)
        const inkBottom = measureTitleInkBottom(title, titleRect)
        const top = Math.max(0, inkBottom - headingRect.top - 20)
        subtitle.dataset.bettermasVersion = version
        subtitle.setAttribute('aria-label', `版本 v${version}`)
        subtitle.style.setProperty('--bettermas-badge-left', `${Math.round(left)}px`)
        subtitle.style.setProperty('--bettermas-badge-top', `${Number(top.toFixed(2))}px`)
        subtitle.classList.add('bettermas-version-badge')
        heading.classList.add('bettermas-header-decorated')
        if (!headerObserver) {
          headerObserver = new MutationObserver(() => {
            if (document.querySelector('.page-header-heading') === heading) {
              decorateHeaderBadge()
            }
          })
          headerObserver.observe(heading, { childList: true, characterData: true, subtree: true })
        }
        if (!headerResizeHandler) {

          headerResizeHandler = () => {
            if (headerHeading) decorateHeaderBadge()
          }
          window.addEventListener('resize', headerResizeHandler)
        }
      }

      const shaking = ref(false)
      const leaveAlert = ref(false)
      let shakeTimer = null
      let leaveAlertTimer = null

      function applyStatus(data) {
        status.value = data
        runtime.value = data?.runtime || null
        applyBehavior()
        syncNoticeState(data?.version)
        const detectedUser = data?.currentUserName || ''
        const detectedDomain = data?.currentDomain || ''

        form.userName = data?.userName || detectedUser || ''
        form.domain = data?.domain || detectedDomain || ''
        form.enabled = Boolean(data?.enabled)

        form.password = ''
        baseline.userName = form.userName
        baseline.domain = form.domain
        baseline.enabled = form.enabled
        resetInlineLoginValidation()
        leaveAlert.value = false
      }

      function parseRuleLines(text) {
        const rows = []
        String(text || '').split(/\r?\n/).forEach(line => {
          const raw = line.split('#')[0].trim()
          if (!raw) return
          const parts = raw.split(/[=＝]/)
          if (parts.length < 2) return
          const left = parts[0].trim()
          const right = parts.slice(1).join('=').trim()
          let script = left
          let process = ''
          const selector = left.split(/\s*(?:->|=>|→)\s*/)
          if (selector.length >= 2) {
            script = selector[0].trim()
            process = selector.slice(1).join(' ').trim()
          }
          const match = /^(\d{2,5})\s*[xX×*]\s*(\d{2,5})(?:\s*(全屏|无边框(?:窗口)?|窗口化?|fullscreen|borderless(?:window)?|windowed|window|full|fs))?$/i.exec(
            right
          )
          if (!match) return
          const modeText = String(match[3] || '窗口').toLowerCase()
          let mode = 'window'
          if (/全屏|fullscreen|^full$|^fs$/.test(modeText)) mode = 'fullscreen'
          else if (/无边框|borderless/.test(modeText)) mode = 'borderless'
          rows.push({
            _key: nextRuleKey(),
            script: script || '*',
            process,
            width: Number(match[1]),
            height: Number(match[2]),
            mode,
          })
        })
        return rows
      }

      function ruleSignature(row) {
        return JSON.stringify([
          String(row?.script || '').trim(),
          String(row?.process || '').trim(),
          Number(row?.width) || 0,
          Number(row?.height) || 0,
          row?.mode || 'window',
        ])
      }

      function serializeRules(rows) {
        return rows
          .filter(row => String(row.script || '').trim())
          .map(row => {
            const script = String(row.script || '').trim() || '*'
            const process = String(row.process || '').trim()
            const mode =
              row.mode === 'fullscreen' ? '全屏' : row.mode === 'borderless' ? '无边框' : '窗口'
            const width = Number(row.width) || 1920
            const height = Number(row.height) || 1080
            return `${script}${process ? ` -> ${process}` : ''} = ${width}x${height} ${mode}`
          })
          .join('\n')
      }

      function resolutionSnapshot() {
        return JSON.stringify({
          enabled: Boolean(behavior.resolution.enabled),
          restore: Boolean(behavior.resolution.restore),
          rules: behavior.resolution.rules.map(row => ({
            script: String(row.script || '').trim(),
            process: String(row.process || '').trim(),
            width: Number(row.width) || 0,
            height: Number(row.height) || 0,
            mode: row.mode || 'window',
          })),
        })
      }

      function imeSnapshot() {
        return JSON.stringify({
          enabled: Boolean(behavior.ime.enabled),
          lock: Boolean(behavior.ime.lock),
          restore: Boolean(behavior.ime.restore),
        })
      }

      function logSnapshot() {
        return JSON.stringify({
          enabled: Boolean(behavior.log.enabled),
          autoAfterTask: Boolean(behavior.log.autoAfterTask),
          days: Number(behavior.log.days) || 7,
          attachToNotification: Boolean(behavior.log.attachToNotification),
        })
      }

      function recorderCleanSizeGB() {
        const value = Number(behavior.recorder.autoCleanSizeGB)
        if (!Number.isFinite(value) || value <= 0) return 5
        return Math.round(Math.max(0.1, Math.min(500, value)) * 100) / 100
      }

      function recorderCleanDays() {
        const value = Math.round(Number(behavior.recorder.autoCleanDays) || 0)
        return Math.max(0, Math.min(30, value))
      }

      function recorderSnapshot() {
        return JSON.stringify({
          enabled: Boolean(behavior.recorder.enabled),
          captureMode: RECORDER_CAPTURE_MODES.includes(behavior.recorder.captureMode)
            ? behavior.recorder.captureMode
            : 'fullscreen',
          resolution: String(behavior.recorder.resolution || 'original'),
          fps: normalizeFps(behavior.recorder.fps),
          bufferSeconds: normalizeBufferSeconds(behavior.recorder.bufferSeconds),
          segmentSeconds: Number(behavior.recorder.segmentSeconds) || 8,
          showCursor: Boolean(behavior.recorder.showCursor),
          recordSystemAudio: Boolean(behavior.recorder.recordSystemAudio),
          hardwareEncoding: Boolean(behavior.recorder.hardwareEncoding),
          autoSnapshotOnLogError: Boolean(behavior.recorder.autoSnapshotOnLogError),
          attachToNotification: Boolean(behavior.recorder.attachToNotification),
          saveDir: String(behavior.recorder.saveDir || '').trim(),
          autoCleanMode: RECORDER_CLEAN_MODES.includes(behavior.recorder.autoCleanMode)
            ? behavior.recorder.autoCleanMode
            : 'off',
          autoCleanDays: recorderCleanDays(),
          autoCleanSizeGB: recorderCleanSizeGB(),
        })
      }

      function activitySnapshot() {
        return JSON.stringify({
          enabled: Boolean(activity.enabled),
          autoSync: Boolean(activity.autoSync),
          attachToNotification: Boolean(activity.attachToNotification),
          games: [...activity.games].sort(),
        })
      }

      function cancelActivityAutoSaveTimer() {
        if (behaviorAutoSaveTimers.activity) {
          clearTimeout(behaviorAutoSaveTimers.activity)
          behaviorAutoSaveTimers.activity = null
        }
      }

      let activityCoverageTimer = null
      let activityCoverageSyncKey = ''
      let disposed = false
      function cancelActivityCoverageSync() {
        if (activityCoverageTimer) {
          window.clearTimeout(activityCoverageTimer)
          activityCoverageTimer = null
        }
      }
      function activitySelectedGamesKey() {
        return [...new Set(activity.games.map(value => String(value || '')).filter(Boolean))]
          .sort()
          .join(',')
      }
      function activityNeedsCoverageSync() {
        if (!activity.enabled || !activity.autoSync) return false
        const selected = [...new Set(activity.games.map(value => String(value || '')).filter(Boolean))]
        if (!selected.length) return false
        const syncInfo = activity.sync && typeof activity.sync === 'object' ? activity.sync : {}
        const covered = new Set(
          (Array.isArray(syncInfo.games) ? syncInfo.games : []).map(value => String(value || ''))
        )
        return selected.some(code => !covered.has(code))
      }
      function scheduleActivityCoverageSync() {
        cancelActivityCoverageSync()

        if (disposed || !activityNeedsCoverageSync()) return
        const key = activitySelectedGamesKey()
        if (!key || activityCoverageSyncKey === key) return
        activityCoverageSyncKey = key
        activityCoverageTimer = window.setTimeout(() => {
          activityCoverageTimer = null
          if (disposed || activity.loading || activity.syncing) {
            activityCoverageSyncKey = ''
            return
          }
          if (!activityNeedsCoverageSync()) return
          void syncActivity(true, false)
        }, 250)
      }

      function applyActivityView(data) {
        const source = data && typeof data === 'object' ? data : {}
        activity.gameOptions = Array.isArray(source.gameOptions) ? source.gameOptions : []
        activity.minIntervalHours = Number(source.minIntervalHours) || 1
        activity.maxIntervalHours = Number(source.maxIntervalHours) || 48
        activity.endingSoonDays = Number(source.endingSoonDays) || 3
        activity.syncCooldownMinutes = Number(source.syncCooldownMinutes) || 30
        activity.syncCached = Boolean(source.syncCached)
        activity.now = String(source.now || '')
        activity.today = String(source.today || '')
        activity.sync = source.sync && typeof source.sync === 'object' ? source.sync : {}
        activity.summary = source.summary && typeof source.summary === 'object'
          ? source.summary
          : { total: 0, ongoing: 0, ending: 0, upcoming: 0, ended: 0 }
        activity.activities = Array.isArray(source.activities) ? source.activities : []
        activity.timeline = source.timeline && typeof source.timeline === 'object'
          ? source.timeline
          : { start: '', end: '', total: 0, days: [] }
      }

      function applyActivitySettings(data) {
        const source = data && typeof data === 'object' ? data : {}
        activity.enabled = Boolean(source.enabled)
        activity.autoSync = source.autoSync !== undefined ? Boolean(source.autoSync) : Boolean(source.enabled)
        activity.attachToNotification = Boolean(source.attachToNotification)
        activity.games = Array.isArray(source.games) ? source.games.slice() : []
        activity.intervalHours = Number(source.intervalHours) || 6
        behaviorBaseline.activity = activitySnapshot()
        behaviorLeaveAlert.activity = false
        behaviorAutoError.activity = ''
        cancelActivityAutoSaveTimer()
      }

      async function loadActivity(silent = false, keepSettings = false) {
        if (activity.loading) return
        activity.loading = true
        if (!silent) activity.error = ''
        try {
          const result = await panel.request('GET', '/activity_calendar')
          if (!result?.ok || result.data?.code !== 200) {
            throw new Error(result?.data?.message || t('settings.activity.loadFailed'))
          }
          const data = result.data.data || {}
          const firstLoad = !activity.loaded
          const wasDirty = Boolean(behaviorBaseline.activity) && activitySnapshot() !== behaviorBaseline.activity
          applyActivityView(data)
          if (!keepSettings && (firstLoad || !wasDirty)) applyActivitySettings(data)
          activity.loaded = true
          activity.error = ''
        } catch (exception) {
          if (!silent) {
            activity.error = String(exception?.message || exception || t('settings.activity.loadFailed'))
          }
          if (!activity.loaded) {

            behaviorBaseline.activity = activitySnapshot()
          }
        } finally {
          activity.loading = false
          if (activity.loaded) scheduleActivityCoverageSync()
        }
      }

      async function flushActivityAutoSave() {
        cancelActivityAutoSaveTimer()
        if (!behaviorDirty.activity.value && !behaviorSavePromises.activity) return true
        return await autoSaveBehavior('activity')
      }

      async function syncActivity(silent = false, manual = true) {
        if (activity.syncing) return
        if (!activity.games.length) {
          if (!silent) showVerifyToast('fail', t('settings.activity.chooseGamesFirst'))
          return
        }
        activity.syncing = true
        try {

          const saved = await flushActivityAutoSave()
          if (!saved) return
          const result = await panel.request('POST', '/activity_calendar/sync', {
            manual: Boolean(manual),
          })
          if (!result?.ok || result.data?.code !== 200) {
            throw new Error(result?.data?.message || t('settings.activity.syncFailed'))
          }
          const data = result.data.data || {}
          const skipped = Boolean(result.data?.skipped)
          applyActivityView(data)
          const message = String(result.data?.message || activity.sync?.message || '')
          if (!silent) {
            if (skipped) {
              showVerifyToast('ok', message || t('settings.activity.syncCached', { minutes: activity.syncCooldownMinutes || 30 }))
            } else if (activity.sync?.ok) {
              showVerifyToast('ok', message || t('settings.activity.syncDone'))
            } else {
              showVerifyToast('fail', message || t('settings.activity.syncFailed'))
            }
          }
        } catch (exception) {
          if (!silent) {
            showVerifyToast(
              'fail',
              String(exception?.message || exception || t('settings.activity.syncFailed'))
            )
          }
        } finally {
          activity.syncing = false
        }
      }

      async function notifyActivity() {
        if (activity.notifying) return
        activity.notifying = true
        try {

          const saved = await flushActivityAutoSave()
          if (!saved) return
          const result = await panel.request('POST', '/activity_calendar/notify', {})
          if (!result?.ok || result.data?.code !== 200) {
            throw new Error(result?.data?.message || t('settings.activity.notifyFailed'))
          }
          const data = result.data.data || {}
          applyActivityView(data)
          showVerifyToast('ok', String(result.data?.message || t('settings.activity.notifyDone')))
        } catch (exception) {
          showVerifyToast(
            'fail',
            String(exception?.message || exception || t('settings.activity.notifyFailed'))
          )
        } finally {
          activity.notifying = false
        }
      }

      async function saveActivity() {
        const savedSnapshot = activitySnapshot()
        behaviorSaving.activity = true
        behaviorAutoError.activity = ''
        try {
          const saved = await panel.saveConfig(
            [
              { group: 'ActivityCalendar', field: 'Enabled', value: Boolean(activity.enabled) },
              { group: 'ActivityCalendar', field: 'AutoSync', value: Boolean(activity.autoSync) },
              {
                group: 'ActivityCalendar',
                field: 'AttachToNotification',
                value: Boolean(activity.attachToNotification),
              },
              { group: 'ActivityCalendar', field: 'Games', value: activity.games.join(',') },
            ],
            'commit'
          )
          dismissHostMessage()
          if (!saved?.ok) {
            throw new Error(saved?.message || t('settings.behavior.saveFailed'))
          }
          behaviorBaseline.activity = savedSnapshot
          behaviorLeaveAlert.activity = false
          await loadActivity(true, true)
          return true
        } catch (exception) {
          const message = String(
            exception?.message || exception || t('settings.behavior.saveFailed')
          )
          behaviorAutoError.activity = message
          showVerifyToast('fail', message)
          return false
        } finally {
          behaviorSaving.activity = false
        }
      }

      function signflowInt(value, min, max, fallback) {
        const number = Number(value)
        if (!Number.isFinite(number)) return fallback
        return Math.min(max, Math.max(min, Math.round(number)))
      }

      function normalizeSignflowTime(value) {
        const match = /^(\d{1,2}):(\d{1,2})$/.exec(String(value || '').trim())
        if (!match) return '08:00'
        const hour = signflowInt(match[1], 0, 23, 8)
        const minute = signflowInt(match[2], 0, 59, 0)
        return `${String(hour).padStart(2, '0')}:${String(minute).padStart(2, '0')}`
      }

      function signflowSnapshot() {
        return JSON.stringify({
          enabled: Boolean(signflow.enabled),
          autoOnStartup: Boolean(signflow.autoOnStartup),
          autoOnScriptRun: Boolean(signflow.autoOnScriptRun),
          miyousheCoin: Boolean(signflow.miyousheCoin),
          kuroCoin: Boolean(signflow.kuroCoin),
          taygedoCoin: Boolean(signflow.taygedoCoin),
          notify: Boolean(signflow.notify),
          captchaAuto: Boolean(signflow.captchaAuto),
          autoRefreshCredentials: Boolean(signflow.autoRefreshCredentials),
        })
      }

      function cancelSignflowAutoSaveTimer() {
        if (behaviorAutoSaveTimers.signflow) {
          clearTimeout(behaviorAutoSaveTimers.signflow)
          behaviorAutoSaveTimers.signflow = null
        }
      }

      function applySignflowView(data) {
        signflow.data = data && typeof data === 'object' ? data : {}
      }

      function applySignflowSettings(data) {
        const source = data && typeof data === 'object' ? data : {}
        signflow.enabled = Boolean(source.enabled)
        signflow.autoOnStartup = source.autoOnStartup !== undefined ? Boolean(source.autoOnStartup) : true
        signflow.autoOnScriptRun = source.autoOnScriptRun !== undefined ? Boolean(source.autoOnScriptRun) : false
        if (signflow.autoOnStartup && signflow.autoOnScriptRun) signflow.autoOnScriptRun = false
        signflow.miyousheCoin = Boolean(source.miyousheCoin)
        signflow.kuroCoin = Boolean(source.kuroCoin)
        signflow.taygedoCoin = Boolean(source.taygedoCoin)
        signflow.notify = source.notify !== undefined ? Boolean(source.notify) : true
        signflow.captchaAuto = source.captchaAuto !== undefined ? Boolean(source.captchaAuto) : true
        signflow.autoRefreshCredentials =
          source.autoRefreshCredentials !== undefined
            ? Boolean(source.autoRefreshCredentials)
            : true
        behaviorBaseline.signflow = signflowSnapshot()
        behaviorLeaveAlert.signflow = false
        behaviorAutoError.signflow = ''
        cancelSignflowAutoSaveTimer()
      }

      async function loadSignflow(silent = false, keepSettings = false) {
        if (signflow.loading) return
        signflow.loading = true
        if (!silent) signflow.error = ''
        try {
          const result = await panel.request('GET', '/signflow')
          if (!result?.ok || result.data?.code !== 200) {
            throw new Error(result?.data?.message || t('settings.signflow.loadFailed'))
          }
          const data = result.data.data || {}
          const firstLoad = !signflow.loaded
          const wasDirty = Boolean(behaviorBaseline.signflow) && signflowSnapshot() !== behaviorBaseline.signflow
          applySignflowView(data)
          if (!keepSettings && (firstLoad || !wasDirty)) applySignflowSettings(data)
          signflow.loaded = true
          signflow.error = ''
        } catch (exception) {
          if (!silent) {
            signflow.error = String(exception?.message || exception || t('settings.signflow.loadFailed'))
          }
          if (!signflow.loaded) {

            behaviorBaseline.signflow = signflowSnapshot()
          }
        } finally {
          signflow.loading = false
        }
      }

      async function wakeSignflow() {
        try {
          const result = await panel.request('POST', '/signflow/wake', {})
          if (result?.ok && result.data?.code === 200 && result.data?.data) {
            applySignflowView(result.data.data)
          }
        } catch (exception) {

        }
      }

      async function refreshSignflow() {
        if (signflow.loading) return
        await loadSignflow(false, true)
        if (signflow.error) {
          showVerifyToast('fail', signflow.error)
        } else {
          showVerifyToast('ok', t('settings.signflow.refreshed'))
        }
      }

      async function saveSignflow() {
        const savedSnapshot = signflowSnapshot()
        behaviorSaving.signflow = true
        behaviorAutoError.signflow = ''
        try {
          const updates = [
            { group: 'SignFlow', field: 'Enabled', value: Boolean(signflow.enabled) },
            { group: 'SignFlow', field: 'AutoOnStartup', value: Boolean(signflow.autoOnStartup) },
            { group: 'SignFlow', field: 'AutoOnScriptRun', value: Boolean(signflow.autoOnScriptRun) },
            { group: 'SignFlow', field: 'MiyousheCoin', value: Boolean(signflow.miyousheCoin) },
            { group: 'SignFlow', field: 'KuroCoin', value: Boolean(signflow.kuroCoin) },
            { group: 'SignFlow', field: 'TaygedoCoin', value: Boolean(signflow.taygedoCoin) },
            { group: 'SignFlow', field: 'Notify', value: Boolean(signflow.notify) },
            { group: 'SignFlow', field: 'CaptchaAuto', value: Boolean(signflow.captchaAuto) },
            {
              group: 'SignFlow',
              field: 'AutoRefreshCredentials',
              value: Boolean(signflow.autoRefreshCredentials),
            },
          ]
          const saved = await panel.saveConfig(updates, 'commit')
          dismissHostMessage()
          if (!saved?.ok) {
            throw new Error(saved?.message || t('settings.behavior.saveFailed'))
          }
          behaviorBaseline.signflow = savedSnapshot
          behaviorLeaveAlert.signflow = false
          await wakeSignflow()
          return true
        } catch (exception) {
          const message = String(
            exception?.message || exception || t('settings.behavior.saveFailed')
          )
          behaviorAutoError.signflow = message
          showVerifyToast('fail', message)
          return false
        } finally {
          behaviorSaving.signflow = false
        }
      }

      async function refreshSignflowCredentials(account) {
        const uid = String(account?.uid || '')
        if (!uid || signflow.refreshingCredentials) return
        signflow.refreshingCredentials = uid
        try {
          const result = await panel.request('POST', '/signflow/credentials/refresh', { uid })
          if (!result?.ok || result.data?.code !== 200) {
            throw new Error(result?.data?.message || t('settings.signflow.operationFailed'))
          }
          if (result.data?.data) applySignflowView(result.data.data)
          const refresh = result.data?.refresh && typeof result.data.refresh === 'object'
            ? result.data.refresh
            : {}
          const tone = ['ok', 'warn', 'fail'].includes(refresh.tone)
            ? refresh.tone
            : Number(refresh.failed || 0) > 0
              ? Number(refresh.changed || 0) > 0
                ? 'warn'
                : 'fail'
              : 'ok'
          showVerifyToast(
            tone,
            String(result.data?.message || t('settings.signflow.credentialStatusRefreshed'))
          )
        } catch (exception) {
          showVerifyToast(
            'fail',
            String(exception?.message || exception || t('settings.signflow.operationFailed'))
          )
        } finally {
          signflow.refreshingCredentials = ''
        }
      }

      function openSignflowPasswordLogin(platform = 'taygedo') {
        captureModalTrigger('pwd')
        signflow.pwd.open = true
        signflow.pwd.platform = String(platform || 'taygedo')
        signflow.pwd.phone = ''
        signflow.pwd.password = ''
        signflow.pwd.busy = false
        signflow.pwd.message = ''
      }

      function closeSignflowPasswordLogin() {
        if (signflow.pwd.busy) return
        signflow.pwd.open = false
        signflow.pwd.password = ''
        signflow.pwd.message = ''
      }

      async function submitSignflowPasswordLogin() {
        if (signflow.pwd.busy) return
        const phone = String(signflow.pwd.phone || '').trim()
        const password = String(signflow.pwd.password || '')
        if (!phone) {
          signflow.pwd.message = t('settings.signflow.passwordAccountRequired')
          return
        }
        if (!password) {
          signflow.pwd.message = t('settings.signflow.passwordRequired')
          return
        }
        signflow.pwd.busy = true
        signflow.pwd.message = ''
        try {
          const editorState = signflow.editor
          const uid = editorState?.mode === 'edit' ? String(editorState.uid || '') : ''
          const result = await panel.request('POST', '/signflow/login/password', {
            platform: String(signflow.pwd.platform || 'taygedo'),
            phone,
            password,
            uid,
          })
          const data = result?.data?.data
          if (!result?.ok || result.data?.code !== 200 || !data) {
            throw new Error(result?.data?.message || t('settings.signflow.passwordLoginFailed'))
          }
          if (data.account && editorState) {
            if (!editorState.existingTokens) editorState.existingTokens = {}
            editorState.existingTokens.TaygedoToken = true
            if (editorState.tokens) editorState.tokens.TaygedoToken = ''
            if (editorState.credentialErrors) delete editorState.credentialErrors.TaygedoToken
            signflow.editorError = ''
            // 其他平台字段/开关可能因账号刷新而变化，后台拉取一次最新状态
            void loadSignflow(true, true)
          } else if (data.credentialId && editorState) {
            if (!editorState.pendingTokens) editorState.pendingTokens = {}
            if (!editorState.existingTokens) editorState.existingTokens = {}
            editorState.pendingTokens.TaygedoToken = data.credentialId
            delete editorState.existingTokens.TaygedoToken
            if (editorState.tokens) editorState.tokens.TaygedoToken = ''
            if (editorState.credentialErrors) delete editorState.credentialErrors.TaygedoToken
            signflow.editorError = ''
          }
          signflow.pwd.busy = false
          signflow.pwd.open = false
          signflow.pwd.password = ''
          showVerifyToast('ok', t('settings.signflow.passwordLoginSuccess'))
        } catch (exception) {
          signflow.pwd.busy = false
          signflow.pwd.message = String(
            exception?.message || exception || t('settings.signflow.passwordLoginFailed')
          )
        }
      }

      async function runSignflow(targetId = '', force = false) {
        if (signflow.accepting) return
        const key = force ? (targetId ? `force:${targetId}` : 'force-all') : targetId ? `run:${targetId}` : 'all'
        signflow.accepting = key
        try {
          const body = { force: Boolean(force) }
          if (targetId) body.targetId = targetId
          const result = await panel.request('POST', '/signflow/run', body)
          if (!result?.ok || result.data?.code !== 200) {
            throw new Error(result?.data?.message || t('settings.signflow.operationFailed'))
          }
          if (result.data?.data) applySignflowView(result.data.data)
          showVerifyToast('ok', String(result.data?.message || t('settings.signflow.runStarted')))
          window.setTimeout(() => { void loadSignflow(true, true) }, 1200)
        } catch (exception) {
          showVerifyToast(
            'fail',
            String(exception?.message || exception || t('settings.signflow.operationFailed'))
          )
        } finally {
          signflow.accepting = ''
        }
      }

      async function resetSignflowTarget(targetId) {
        if (signflow.accepting) return
        signflow.accepting = `reset:${targetId}`
        try {
          const result = await panel.request('POST', '/signflow/reset', { targetId })
          if (!result?.ok || result.data?.code !== 200) {
            throw new Error(result?.data?.message || t('settings.signflow.operationFailed'))
          }
          if (result.data?.data) applySignflowView(result.data.data)
          showVerifyToast('ok', t('settings.signflow.resetDone'))
        } catch (exception) {
          showVerifyToast(
            'fail',
            String(exception?.message || exception || t('settings.signflow.operationFailed'))
          )
        } finally {
          signflow.accepting = ''
        }
      }

      function currentSignflowGameOptions() {
        const data = signflow.data && typeof signflow.data === 'object' ? signflow.data : {}
        return Array.isArray(data.gameOptions) ? data.gameOptions : []
      }

      function stopSignflowQrTimer() {
        if (signflow.qr.timer) {
          clearInterval(signflow.qr.timer)
          signflow.qr.timer = null
        }
      }

      function resetSignflowQr() {
        stopSignflowQrTimer()
        signflow.qr.open = false
        signflow.qr.platform = ''
        signflow.qr.label = ''
        signflow.qr.loginId = ''
        signflow.qr.qrUrl = ''
        signflow.qr.status = ''
        signflow.qr.message = ''
      }

      async function closeSignflowQr(cancel = true) {
        const loginId = signflow.qr.loginId
        const shouldCancel = cancel && loginId && !['Confirmed', 'Expired', 'Canceled'].includes(signflow.qr.status)
        resetSignflowQr()
        if (shouldCancel) {
          try {
            await panel.request('POST', '/signflow/login/qr/cancel', { loginId })
          } catch (exception) {

          }
        }
      }

      async function pollSignflowQr(loginId) {
        if (!signflow.qr.open || signflow.qr.loginId !== loginId) return
        try {
          const result = await panel.request('POST', '/signflow/login/qr/poll', { loginId })
          if (!signflow.qr.open || signflow.qr.loginId !== loginId) return
          if (!result?.ok) {
            throw new Error(result?.data?.message || t('settings.signflow.qrFailed'))
          }
          const payload = result.data?.data || {}
          const status = String(payload.status || result.data?.status || '')
          if (!status || status === 'Wait') return
          if (status === 'Scanned' || status === 'Init' || status === 'Created') {
            signflow.qr.status = status
            return
          }
          if (status === 'Confirmed') {
            const tokenField = String(payload.tokenField || '')
            const credentialId = String(payload.credentialId || '')
            const account = payload.account && typeof payload.account === 'object' ? payload.account : null
            if (!tokenField || (!credentialId && !account)) throw new Error(t('settings.signflow.qrFailed'))
            stopSignflowQrTimer()
            signflow.qr.status = 'Confirmed'
            if (signflow.editor) {
              if (!signflow.editor.pendingTokens) signflow.editor.pendingTokens = {}
              if (!signflow.editor.existingTokens) signflow.editor.existingTokens = {}
              if (credentialId) {
                signflow.editor.pendingTokens[tokenField] = credentialId
              } else {
                delete signflow.editor.pendingTokens[tokenField]
              }
              signflow.editor.tokens[tokenField] = ''
              signflow.editor.existingTokens[tokenField] = true
              if (signflow.editor.credentialErrors) {
                delete signflow.editor.credentialErrors[tokenField]
              }
              signflow.editorError = ''
            }
            resetSignflowQr()
            showVerifyToast('ok', t('settings.signflow.qrSuccess'))
            return
          }
          if (status === 'Expired' || status === 'Canceled') {
            stopSignflowQrTimer()
            signflow.qr.status = status
            return
          }
          throw new Error(result?.data?.message || t('settings.signflow.qrFailed'))
        } catch (exception) {
          if (!signflow.qr.open || signflow.qr.loginId !== loginId) return
          stopSignflowQrTimer()
          signflow.qr.status = 'Error'
          signflow.qr.message = String(exception?.message || exception || t('settings.signflow.qrFailed'))
        }
      }

      async function startSignflowQr(platform) {
        const target = String(platform || '')
        if (!SIGNFLOW_QR_PLATFORMS[target]) return
        captureModalTrigger('qr')
        stopSignflowQrTimer()
        signflow.qr.open = true
        signflow.qr.platform = target
        signflow.qr.label = t(SIGNFLOW_QR_PLATFORMS[target])
        signflow.qr.loginId = ''
        signflow.qr.qrUrl = ''
        signflow.qr.status = 'Loading'
        signflow.qr.message = ''

        nextTick(() => {
          if (!signflow.qr.open || signflow.qr.platform !== target) return
          const wrap = document.querySelector('.bettermas-sf-qr-modal')
          if (!wrap) return
          const active = document.activeElement
          if (active && active !== document.body && wrap.contains(active)) return
          try {
            wrap.focus({ preventScroll: true })
          } catch (error) {

          }
        })
        try {
          const uid = signflow.editor?.mode === 'edit' ? String(signflow.editor.uid || '') : ''
          const result = await panel.request('POST', '/signflow/login/qr/start', { platform: target, uid })
          if (!result?.ok || result.data?.code !== 200) {
            throw new Error(result?.data?.message || t('settings.signflow.qrFailed'))
          }
          const payload = result.data?.data || {}
          if (!payload.loginId || !payload.qrUrl) throw new Error(t('settings.signflow.qrFailed'))
          if (!signflow.qr.open || signflow.qr.platform !== target) return
          signflow.qr.loginId = String(payload.loginId)
          signflow.qr.qrUrl = String(payload.qrUrl)
          signflow.qr.status = 'Waiting'
          const loginId = signflow.qr.loginId
          signflow.qr.timer = setInterval(() => void pollSignflowQr(loginId), 2000)
        } catch (exception) {
          signflow.qr.status = 'Error'
          signflow.qr.message = String(exception?.message || exception || t('settings.signflow.qrFailed'))
        }
      }

      let smsCaptchaFrame = null
      const smsCodeInputs = []

      let signflowEditorTrigger = null
      let signflowQrTrigger = null
      let signflowSmsTrigger = null
      let signflowPwdTrigger = null
      let signflowSmsCaptchaTrigger = null

      function restoreElementFocus(target) {
        if (!target || !target.isConnected) return
        const focusTarget = () => {
          if (!target.isConnected) return
          if (typeof target.disabled === 'boolean' && target.disabled) return
          if (typeof target.getClientRects === 'function' && target.getClientRects().length === 0) return
          try {
            target.focus({ preventScroll: true })
          } catch (error) {

          }
        }
        if (typeof requestAnimationFrame === 'function') {
          requestAnimationFrame(() => requestAnimationFrame(focusTarget))
        } else {
          setTimeout(focusTarget, 0)
        }
      }

      function captureModalTrigger(kind, source = document.activeElement) {
        const el = source && source.nodeType === 1 ? source : null
        if (!el || el === document.body) return
        const scopeClass = {
          editor: 'bettermas-sf-editor-modal',
          qr: 'bettermas-sf-qr-modal',
          sms: 'bettermas-sf-sms-modal',
          pwd: 'bettermas-sf-pwd-modal',
          captcha: 'bettermas-sf-captcha-modal',
        }[kind]
        if (scopeClass && el.closest(`.${scopeClass}`)) return
        if (kind === 'editor') signflowEditorTrigger = el
        else if (kind === 'qr') signflowQrTrigger = el
        else if (kind === 'sms') signflowSmsTrigger = el
        else if (kind === 'pwd') signflowPwdTrigger = el
        else if (kind === 'captcha') signflowSmsCaptchaTrigger = el
      }

      function restoreModalFocus(kind) {
        const trigger =
          kind === 'editor'
            ? signflowEditorTrigger
            : kind === 'qr'
              ? signflowQrTrigger
              : kind === 'sms'
                ? signflowSmsTrigger
                : kind === 'pwd'
                  ? signflowPwdTrigger
                  : signflowSmsCaptchaTrigger
        if (kind === 'editor') signflowEditorTrigger = null
        else if (kind === 'qr') signflowQrTrigger = null
        else if (kind === 'sms') signflowSmsTrigger = null
        else if (kind === 'pwd') signflowPwdTrigger = null
        else if (kind === 'captcha') signflowSmsCaptchaTrigger = null
        restoreElementFocus(trigger)
      }

      function stopSignflowSmsCooldown() {
        if (signflow.sms.cooldownTimer) {
          clearInterval(signflow.sms.cooldownTimer)
          signflow.sms.cooldownTimer = null
        }
      }

      function resetSignflowSms() {
        stopSignflowSmsCooldown()
        smsCaptchaFrame = null
        signflow.sms.open = false
        signflow.sms.platform = ''
        signflow.sms.label = ''
        signflow.sms.loginId = ''
        signflow.sms.captchaId = ''
        signflow.sms.captchaMode = 'geetest4'
        signflow.sms.captchaGt = ''
        signflow.sms.captchaChallenge = ''
        signflow.sms.captchaRiskType = ''
        signflow.sms.captchaSessionId = ''
        signflow.sms.captchaNewCaptcha = true
        signflow.sms.phone = ''
        signflow.sms.code = ''
        signflow.sms.codeCells = ['', '', '', '', '', '']
        signflow.sms.sent = false
        signflow.sms.sending = false
        signflow.sms.loggingIn = false
        signflow.sms.cooldown = 0
        signflow.sms.status = ''
        signflow.sms.message = ''
        signflow.sms.captchaOpen = false
        signflow.sms.captchaNonce = ''
        signflow.sms.captchaReady = false
        signflow.sms.captchaError = ''
        inlineValidation.smsPhone.touched = false
        inlineValidation.smsPhone.edited = false
        inlineValidation.smsPhone.typing = false
        inlineFieldRefs.smsPhone = null
      }

      async function closeSignflowSms(cancel = true) {
        const loginId = signflow.sms.loginId
        const shouldCancel = cancel && Boolean(loginId) && !signflow.sms.loggingIn
        resetSignflowSms()
        if (shouldCancel) {
          try {
            await panel.request('POST', '/signflow/login/sms/cancel', { loginId })
          } catch (exception) {

          }
        }
      }

      function openSignflowSms(platform) {
        const target = String(platform || '')
        if (!SIGNFLOW_SMS_PLATFORMS[target]) return
        captureModalTrigger('sms')
        resetSignflowSms()
        signflow.sms.open = true
        signflow.sms.platform = target
        signflow.sms.label = t(SIGNFLOW_SMS_PLATFORMS[target])
      }

      function switchSignflowQrToSms() {
        const platform = signflow.qr.platform
        const item = SIGNFLOW_TOKEN_FIELDS.find(
          entry => entry.qrPlatform === platform && entry.smsPlatform
        )
        if (!item) return
        const trigger = signflowQrTrigger
        signflowQrTrigger = null
        if (trigger) signflowSmsTrigger = trigger
        void closeSignflowQr(true)
        openSignflowSms(item.smsPlatform)
      }

      function switchSignflowSmsToQr() {
        const platform = signflow.sms.platform
        const item = SIGNFLOW_TOKEN_FIELDS.find(
          entry => entry.smsPlatform === platform && entry.qrPlatform
        )
        if (!item) return
        if (signflow.sms.sending || signflow.sms.loggingIn) return
        const trigger = signflowSmsTrigger
        signflowSmsTrigger = null
        void closeSignflowSms(true)
        void startSignflowQr(item.qrPlatform)
        if (trigger) signflowQrTrigger = trigger
      }

      function switchSignflowSmsToPassword() {
        const platform = signflow.sms.platform
        const item = SIGNFLOW_TOKEN_FIELDS.find(
          entry => entry.smsPlatform === platform && entry.passwordLogin
        )
        if (!item) return
        if (signflow.sms.sending || signflow.sms.loggingIn) return
        const trigger = signflowSmsTrigger
        signflowSmsTrigger = null
        void closeSignflowSms(true)
        openSignflowPasswordLogin(item.smsPlatform)
        signflowPwdTrigger = trigger
      }

      function switchSignflowPasswordToSms() {
        if (signflow.pwd.busy) return
        const platform = signflow.pwd.platform || 'taygedo'
        const item = SIGNFLOW_TOKEN_FIELDS.find(
          entry => entry.smsPlatform === platform && entry.passwordLogin
        )
        if (!item) return
        const trigger = signflowPwdTrigger
        signflowPwdTrigger = null
        closeSignflowPasswordLogin()
        openSignflowSms(item.smsPlatform)
        signflowSmsTrigger = trigger
      }

      function startSignflowSmsCooldown(seconds = 60) {
        stopSignflowSmsCooldown()
        signflow.sms.cooldown = Math.max(0, Number(seconds) || 0)
        if (!signflow.sms.cooldown) return
        signflow.sms.cooldownTimer = setInterval(() => {
          signflow.sms.cooldown = Math.max(0, signflow.sms.cooldown - 1)
          if (!signflow.sms.cooldown) stopSignflowSmsCooldown()
        }, 1000)
      }

      function showSignflowSmsMessage(text, tone = 'error') {
        signflow.sms.status = tone
        signflow.sms.message = String(text || '')
      }

      function openSignflowSmsCaptcha(config = null) {
        captureModalTrigger('captcha')
        const source =
          config && typeof config === 'object' && !('nativeEvent' in config) ? config : null
        if (source) {
          const mode = String(source.mode || 'geetest4')
          signflow.sms.captchaMode = mode
          signflow.sms.captchaId = String(source.captchaId || source.gt || signflow.sms.captchaId || '')
          signflow.sms.captchaGt = String(
            source.gt ||
              source.captchaId ||
              (mode === 'geetest4' || mode === 'aigis' ? signflow.sms.captchaId : '') ||
              ''
          )
          signflow.sms.captchaChallenge = String(source.challenge || '')
          signflow.sms.captchaRiskType = String(source.riskType || '')
          signflow.sms.captchaSessionId = String(source.sessionId || '')
          signflow.sms.captchaNewCaptcha = source.newCaptcha !== false
        } else if (!signflow.sms.captchaGt) {
          signflow.sms.captchaMode = 'geetest4'
          signflow.sms.captchaGt = signflow.sms.captchaId || ''
        }
        signflow.sms.captchaNonce = `${Date.now()}-${Math.random().toString(36).slice(2)}`
        signflow.sms.captchaReady = false
        signflow.sms.captchaError = ''
        signflow.sms.captchaOpen = true
      }

      function encodeSignflowBase64Json(value) {
        try {
          const bytes = new TextEncoder().encode(JSON.stringify(value))
          let binary = ''
          bytes.forEach(byte => {
            binary += String.fromCharCode(byte)
          })
          return btoa(binary)
        } catch (error) {
          return btoa(unescape(encodeURIComponent(JSON.stringify(value))))
        }
      }

      function closeSignflowSmsCaptcha() {
        signflow.sms.captchaOpen = false
        signflow.sms.captchaNonce = ''
        signflow.sms.captchaReady = false
        signflow.sms.captchaError = ''
        smsCaptchaFrame = null
      }

      function onSignflowCaptchaMessage(event) {
        if (!signflow.sms.captchaOpen) return
        if (smsCaptchaFrame && event.source && event.source !== smsCaptchaFrame.contentWindow) return
        const data = event.data
        if (!data || typeof data !== 'object') return
        if (data.kind !== 'bettermas-sms-captcha' || data.nonce !== signflow.sms.captchaNonce) return
        if ('ready' in data) {
          signflow.sms.captchaReady = true
          signflow.sms.captchaError = ''
          return
        }
        if ('error' in data) {
          signflow.sms.captchaError = t('settings.signflow.smsCaptchaFailed')
          return
        }
        if ('solution' in data && data.solution && typeof data.solution === 'object') {
          const solution = { ...data.solution }
          const captchaMode = signflow.sms.captchaMode
          const sessionId = signflow.sms.captchaSessionId
          closeSignflowSmsCaptcha()
          if (captchaMode === 'aigis') {
            if (!sessionId) {
              showSignflowSmsMessage(t('settings.signflow.smsCaptchaFailed'))
              return
            }
            const aigis = `${sessionId};${encodeSignflowBase64Json(solution)}`
            void sendSignflowSmsCode({ aigis })
            return
          }
          void sendSignflowSmsCode(solution)
        }
      }

      async function ensureSignflowSmsSession() {
        if (signflow.sms.loginId) return true
        const phone = String(signflow.sms.phone || '').trim()
        if (!/^1[3-9]\d{9}$/.test(phone)) {
          inlineValidation.smsPhone.touched = true
          inlineValidation.smsPhone.typing = false
          focusInlineField('smsPhone')
          return false
        }
        const platform = signflow.sms.platform
        const uid = signflow.editor?.mode === 'edit' ? String(signflow.editor.uid || '') : ''
        const result = await panel.request('POST', '/signflow/login/sms/start', { platform, phone, uid })
        if (!result?.ok || result.data?.code !== 200) {
          throw new Error(result?.data?.message || t('settings.signflow.smsFailed'))
        }
        const payload = result.data?.data || {}
        if (!payload.loginId) throw new Error(t('settings.signflow.smsFailed'))
        signflow.sms.loginId = String(payload.loginId)
        signflow.sms.captchaId = String(payload.captchaId || '')
        signflow.sms.captchaMode = String(payload.captchaMode || 'geetest4')
        signflow.sms.captchaGt = signflow.sms.captchaMode === 'geetest4' ? String(payload.captchaId || '') : ''
        return true
      }

      async function requestSignflowSmsCode() {
        if (signflow.sms.sending || signflow.sms.loggingIn) return
        if (signflow.sms.cooldown > 0) return
        signflow.sms.sending = true
        try {
          if (!(await ensureSignflowSmsSession())) return
          if (signflow.sms.platform === 'kuro' && !signflow.captchaAuto) {
            openSignflowSmsCaptcha({
              mode: 'geetest4',
              captchaId: signflow.sms.captchaId,
            })
            return
          }
          await sendSignflowSmsCode(null)
        } catch (exception) {
          showSignflowSmsMessage(exception?.message || exception || t('settings.signflow.smsFailed'))
        } finally {
          signflow.sms.sending = false
        }
      }

      async function sendSignflowSmsCode(verification) {
        if (!signflow.sms.loginId) return
        signflow.sms.sending = true
        try {
          const result = await panel.request('POST', '/signflow/login/sms/send', {
            loginId: signflow.sms.loginId,
            verification: verification || null,
          })
          if (!result?.ok || result.data?.code !== 200) {
            throw new Error(result?.data?.message || t('settings.signflow.smsFailed'))
          }
          const payload = result.data?.data || {}
          if (payload.needCaptcha) {
            if (payload.message) showSignflowSmsMessage(String(payload.message))
            openSignflowSmsCaptcha(payload.captcha && typeof payload.captcha === 'object' ? payload.captcha : null)
            return
          }
          signflow.sms.sent = true
          startSignflowSmsCooldown(Number(payload.cooldown) || 60)
          const autoCaptcha =
            payload.autoCaptcha && typeof payload.autoCaptcha === 'object' ? payload.autoCaptcha : null
          const sentMessage = String(payload.message || t('settings.signflow.smsSent'))
          showSignflowSmsMessage(
            autoCaptcha?.solved
              ? `${sentMessage}（${t('settings.signflow.autoCaptchaSolved')}）`
              : sentMessage,
            'ok'
          )
          focusSignflowSmsCodeBox(0)
        } catch (exception) {
          showSignflowSmsMessage(exception?.message || exception || t('settings.signflow.smsFailed'))
        } finally {
          signflow.sms.sending = false
        }
      }

      async function submitSignflowSmsLogin() {
        if (signflow.sms.loggingIn || signflow.sms.sending) return
        const loginId = signflow.sms.loginId
        if (!loginId) {
          showSignflowSmsMessage(t('settings.signflow.smsNeedCode'))
          return
        }
        if (!signflow.sms.sent) {
          showSignflowSmsMessage(t('settings.signflow.smsNeedCode'))
          return
        }
        const codeValue = String(signflow.sms.code || '').trim()
        if (!smsCodeCellsComplete() || !/^\d{4,8}$/.test(codeValue)) {
          showSignflowSmsMessage(t('settings.signflow.smsCodeInvalid'))
          return
        }
        signflow.sms.loggingIn = true
        try {
          const result = await panel.request('POST', '/signflow/login/sms/login', {
            loginId,
            code: codeValue,
          })
          if (!result?.ok || result.data?.code !== 200) {
            throw new Error(result?.data?.message || t('settings.signflow.smsFailed'))
          }
          const payload = result.data?.data || {}
          const tokenField = String(payload.tokenField || '')
          const credentialId = String(payload.credentialId || '')
          const account = payload.account && typeof payload.account === 'object' ? payload.account : null
          if (!tokenField || (!credentialId && !account)) throw new Error(t('settings.signflow.smsFailed'))
          if (signflow.editor) {
            if (!signflow.editor.pendingTokens) signflow.editor.pendingTokens = {}
            if (!signflow.editor.existingTokens) signflow.editor.existingTokens = {}
            if (credentialId) {
              signflow.editor.pendingTokens[tokenField] = credentialId
            } else {
              delete signflow.editor.pendingTokens[tokenField]
            }
            signflow.editor.tokens[tokenField] = ''
            signflow.editor.existingTokens[tokenField] = true
            if (signflow.editor.credentialErrors) {
              delete signflow.editor.credentialErrors[tokenField]
            }
            signflow.editorError = ''
          }
          resetSignflowSms()
          showVerifyToast('ok', t('settings.signflow.smsSuccess'))
        } catch (exception) {
          showSignflowSmsMessage(exception?.message || exception || t('settings.signflow.smsFailed'))
        } finally {
          signflow.sms.loggingIn = false
        }
      }

      function syncSignflowSmsCode() {
        signflow.sms.code = signflow.sms.codeCells.join('')
      }

      function smsCodeCellsComplete() {
        return (
          signflow.sms.codeCells.length === SIGNFLOW_SMS_CODE_LENGTH &&
          signflow.sms.codeCells.every(cell => /^\d$/.test(cell))
        )
      }

      function focusSignflowSmsCodeBox(index) {
        const target = Math.max(0, Math.min(SIGNFLOW_SMS_CODE_LENGTH - 1, Number(index) || 0))
        void nextTick(() => {
          const input = smsCodeInputs[target]
          if (!input || input.disabled) return
          input.focus({ preventScroll: true })
          try {
            input.select()
          } catch (error) {

          }
        })
      }

      function maybeAutoSubmitSignflowSms() {
        if (!smsCodeCellsComplete()) return
        if (!signflow.sms.sent || signflow.sms.sending || signflow.sms.loggingIn) return
        void submitSignflowSmsLogin()
      }

      function writeSignflowSmsCodeDigits(startIndex, digits, wholeCode = false) {
        if (signflow.sms.codeCells.length !== SIGNFLOW_SMS_CODE_LENGTH) {
          signflow.sms.codeCells = [...SIGNFLOW_SMS_CODE_EMPTY_CELLS]
        }
        const cells = signflow.sms.codeCells
        const from = wholeCode && digits.length >= SIGNFLOW_SMS_CODE_LENGTH ? 0 : startIndex
        let cursor = Math.max(0, Math.min(SIGNFLOW_SMS_CODE_LENGTH - 1, from))
        for (const digit of digits) {
          if (cursor >= SIGNFLOW_SMS_CODE_LENGTH) break
          cells[cursor] = digit
          cursor += 1
        }
        syncSignflowSmsCode()
        if (smsCodeCellsComplete()) {
          focusSignflowSmsCodeBox(SIGNFLOW_SMS_CODE_LENGTH - 1)
          maybeAutoSubmitSignflowSms()
          return
        }
        const nextEmpty = cells.findIndex((cell, cellIndex) => cellIndex >= cursor && !cell)
        focusSignflowSmsCodeBox(nextEmpty >= 0 ? nextEmpty : cursor)
      }

      function focusSignflowSmsCodeNext(index) {
        if (smsCodeCellsComplete()) {
          focusSignflowSmsCodeBox(SIGNFLOW_SMS_CODE_LENGTH - 1)
          maybeAutoSubmitSignflowSms()
          return
        }
        const nextEmpty = signflow.sms.codeCells.findIndex(
          (cell, cellIndex) => cellIndex > index && !cell
        )
        focusSignflowSmsCodeBox(nextEmpty >= 0 ? nextEmpty : index + 1)
      }

      function handleSignflowSmsCodeInput(event, index) {
        const raw = String(event?.target?.value || '').replace(/\D/g, '')
        if (!raw) {
          signflow.sms.codeCells[index] = ''
          syncSignflowSmsCode()
          return
        }
        if (raw.length > 1) {
          if (event?.target) event.target.value = ''
          writeSignflowSmsCodeDigits(index, raw, raw.length >= SIGNFLOW_SMS_CODE_LENGTH)
          return
        }
        signflow.sms.codeCells[index] = raw
        syncSignflowSmsCode()
        focusSignflowSmsCodeNext(index)
      }

      function handleSignflowSmsCodeKeydown(event, index) {
        const key = event.key
        if (event.isComposing || event.ctrlKey || event.metaKey || event.altKey) return
        const cells = signflow.sms.codeCells
        if (key === 'Backspace') {
          event.preventDefault()
          if (cells[index]) cells[index] = ''
          else if (index > 0) cells[index - 1] = ''
          syncSignflowSmsCode()
          focusSignflowSmsCodeBox(Math.max(0, index - 1))
          return
        }
        if (key === 'Delete') {
          event.preventDefault()
          cells[index] = ''
          syncSignflowSmsCode()
          return
        }
        if (key === 'ArrowLeft') {
          event.preventDefault()
          focusSignflowSmsCodeBox(index - 1)
          return
        }
        if (key === 'ArrowRight') {
          event.preventDefault()
          focusSignflowSmsCodeBox(index + 1)
          return
        }
        if (key === 'Home') {
          event.preventDefault()
          focusSignflowSmsCodeBox(0)
          return
        }
        if (key === 'End') {
          event.preventDefault()
          focusSignflowSmsCodeBox(SIGNFLOW_SMS_CODE_LENGTH - 1)
          return
        }
        if (key === 'Enter') {
          event.preventDefault()
          if (smsCodeCellsComplete()) void submitSignflowSmsLogin()
          return
        }
        if (/^\d$/.test(key)) {
          event.preventDefault()
          cells[index] = key
          syncSignflowSmsCode()
          focusSignflowSmsCodeNext(index)
          return
        }
        if (key.length === 1) event.preventDefault()
      }

      function handleSignflowSmsCodePaste(event, index) {
        event.preventDefault()
        const clipboard =
          event.clipboardData || (typeof window !== 'undefined' ? window.clipboardData : null)
        const digits = String(clipboard?.getData('text') || '').replace(/\D/g, '')
        if (!digits) return
        writeSignflowSmsCodeDigits(index, digits, digits.length >= SIGNFLOW_SMS_CODE_LENGTH)
      }

      async function openSignflowEditor(account = null) {
        captureModalTrigger('editor')
        const tokens = {}
        const existingTokens = {}
        const pendingTokens = {}
        SIGNFLOW_TOKEN_FIELDS.forEach(item => {

          tokens[item.field] = ''
          existingTokens[item.field] = Boolean(account?.tokens?.[item.field])
        })
        if (account) {
          try {
            const result = await panel.request('POST', '/signflow/accounts/detail', {
              uid: String(account.uid || ''),
            })
            if (!result?.ok || result.data?.code !== 200) {
              throw new Error(result?.data?.message || t('settings.signflow.loadFailed'))
            }
            const detail = result.data?.data || {}
            const detailTokens =
              detail.tokens && typeof detail.tokens === 'object' ? detail.tokens : {}
            SIGNFLOW_TOKEN_FIELDS.forEach(item => {

              existingTokens[item.field] =
                Boolean(detailTokens[item.field]) || Boolean(account?.tokens?.[item.field])
            })
          } catch (exception) {
            showVerifyToast(
              'fail',
              String(exception?.message || exception || t('settings.signflow.loadFailed'))
            )
            return
          }
        }
        const gameSwitches = {}
        const savedSwitches =
          account && account.gameSwitches && typeof account.gameSwitches === 'object'
            ? account.gameSwitches
            : {}
        currentSignflowGameOptions().forEach(item => {
          const key = String(item?.key || '')
          if (!key) return
          gameSwitches[key] = savedSwitches[key] === true
        })
        signflow.editorError = ''
        resetInlineFieldState('signflowName')
        signflow.editor = account
          ? {
              mode: 'edit',
              uid: String(account.uid || ''),
              name: String(account.name || ''),
              tokens,
              existingTokens,
              pendingTokens,
              credentialErrors: {},
              gameSwitches,
              step: 0,
            }
          : {
              mode: 'add',
              uid: '',
              name: '',
              tokens,
              existingTokens,
              pendingTokens,
              credentialErrors: {},
              gameSwitches,
              step: 0,
            }
      }

      function closeSignflowEditor() {
        if (signflow.editorSaving) return
        if (signflow.qr.open) void closeSignflowQr(true)
        if (signflow.sms.open) void closeSignflowSms(true)
        signflow.editor = null
        signflow.editorError = ''
        signflow.credentialValidating = false
        resetInlineFieldState('signflowName')
        inlineFieldRefs.signflowName = null
      }

      function signflowManualTokens(editor = signflow.editor) {
        const tokens = {}
        if (!editor) return tokens
        SIGNFLOW_TOKEN_FIELDS.forEach(item => {
          const value = String(editor.tokens?.[item.field] || '').trim()
          if (value) tokens[item.field] = value
        })
        return tokens
      }

      async function validateSignflowManualCredentials(editor = signflow.editor) {
        if (!editor || signflow.credentialValidating) return false
        const tokens = signflowManualTokens(editor)
        editor.credentialErrors = editor.credentialErrors || {}
        Object.keys(editor.credentialErrors).forEach(field => {
          delete editor.credentialErrors[field]
        })
        signflow.editorError = ''
        if (!Object.keys(tokens).length) return true
        signflow.credentialValidating = true
        try {
          const result = await panel.request('POST', '/signflow/credentials/validate', {
            tokens,
          })
          if (signflow.editor !== editor) return false
          if (!result?.ok || result.data?.code !== 200) {
            throw new Error(
              result?.data?.message || t('settings.signflow.credentialValidateFailed')
            )
          }
          const rawItems = result.data?.data?.items
          const items = rawItems && typeof rawItems === 'object' ? rawItems : {}
          let firstInvalid = ''
          Object.keys(tokens).forEach(field => {
            const item = items[field] && typeof items[field] === 'object' ? items[field] : {}
            if (item.valid === true) return
            editor.credentialErrors[field] =
              String(item.message || '').trim() ||
              t('settings.signflow.credentialFormatInvalid')
            if (!firstInvalid) firstInvalid = field
          })
          if (!firstInvalid) return true
          signflow.editorError = t('settings.signflow.credentialFixBeforeNext')
          if (Number(editor.step) !== 1) editor.step = 1
          void nextTick(() => {
            const target =
              typeof document !== 'undefined'
                ? document.getElementById(`bettermas-signflow-token-${firstInvalid}`)
                : null
            if (target && typeof target.focus === 'function') {
              try {
                target.focus()
              } catch (error) {
                // 忽略焦点切换失败，错误提示仍会显示在输入框下方。
              }
            }
          })
          return false
        } catch (exception) {
          if (signflow.editor === editor) {
            signflow.editorError = String(
              exception?.message || exception || t('settings.signflow.credentialValidateFailed')
            )
          }
          return false
        } finally {
          signflow.credentialValidating = false
        }
      }

      async function saveSignflowAccount() {
        const editor = signflow.editor
        if (!editor || signflow.editorSaving) return
        signflow.editorSaving = true
        signflow.editorError = ''
        try {

          if (pendingUndoEntry?.kind === 'account') {
            const undone = await flushPendingUndoDelete('save')
            if (!undone) return
            if (signflow.editor !== editor) return
          }
          const name = String(editor.name || '').trim()
          inlineValidation.signflowName.touched = true
          inlineValidation.signflowName.typing = false
          if (inlineSignflowName.value.state === 'invalid') {
            if (Number(editor.step) !== 0) {
              editor.step = 0

              void nextTick(() => focusInlineField('signflowName'))
            } else {
              focusInlineField('signflowName')
            }
            return
          }
          if (!(await validateSignflowManualCredentials(editor))) return
          if (signflow.editor !== editor) return
          const tokens = {}
          const pendingTokens = {}
          SIGNFLOW_TOKEN_FIELDS.forEach(item => {
            const value = String(editor.tokens[item.field] || '').trim()
            if (value) tokens[item.field] = value
            const credentialId = String(editor.pendingTokens?.[item.field] || '').trim()
            if (!value && credentialId) pendingTokens[item.field] = credentialId
          })
          const gameSwitches = {}
          Object.keys(editor.gameSwitches || {}).forEach(key => {
            gameSwitches[key] = Boolean(editor.gameSwitches[key])
          })
          const payload = {
            name,
            tokens,
          }
          if (Object.keys(pendingTokens).length) payload.pendingTokens = pendingTokens
          if (editor.mode === 'edit' && editor.uid) payload.uid = String(editor.uid).trim()
          if (Object.keys(gameSwitches).length) payload.gameSwitches = gameSwitches
          const result = await panel.request('POST', '/signflow/accounts/save', payload)
          if (!result?.ok || result.data?.code !== 200) {
            throw new Error(result?.data?.message || t('settings.signflow.accountSaveFailed'))
          }
          if (result.data?.data) applySignflowView(result.data.data)
          if (signflow.qr.open) void closeSignflowQr(true)
          if (signflow.sms.open) void closeSignflowSms(true)
          signflow.editor = null
          showVerifyToast('ok', String(result.data?.message || t('settings.signflow.accountSaved')))
        } catch (exception) {
          signflow.editorError = String(
            exception?.message || exception || t('settings.signflow.accountSaveFailed')
          )
        } finally {
          signflow.editorSaving = false
        }
      }

      function handleSignflowCoinToggle(field, checked) {
        const key =
          field === 'kuroCoin' || field === 'taygedoCoin' ? field : 'miyousheCoin'
        if (!checked) {
          runOptimisticBehaviorToggle('signflow', key, () => {
            signflow[key] = false
          })
          return
        }
        if (signflow[key] || behaviorSwitchBusy('signflow')) return
        if (antd.Modal && typeof antd.Modal.confirm === 'function') {
          const triggerEl =
            document.activeElement && document.activeElement.nodeType === 1
              ? document.activeElement
              : null
          antd.Modal.confirm({
            centered: true,
            width: 440,
            closable: true,
            keyboard: true,
            maskClosable: false,
            wrapClassName:
              'bettermas-modal bettermas-sf-confirm-modal bettermas-sf-confirm-modal--danger',
            title: t(`settings.signflow.${key}RiskTitle`),
            content: t(`settings.signflow.${key}RiskContent`),
            okText: t(`settings.signflow.${key}Confirm`),
            cancelText: t(`settings.signflow.${key}Cancel`),
            okType: 'danger',
            onOk: () => {
              runOptimisticBehaviorToggle('signflow', key, () => {
                signflow[key] = true
              })
            },
            onCancel: () => {
              signflow[key] = false
            },
            afterClose: () => {
              restoreElementFocus(triggerEl)
            },
          })
        }
      }

      async function toggleSignflowAccount(account, enabled) {
        if (signflow.accepting || !account?.uid) return
        const uid = String(account.uid)
        const ui =
          signflowAccountOptimistic[uid] ||
          (signflowAccountOptimistic[uid] = { pending: false, error: '' })
        if (ui.pending) return
        const previous = account.enabled !== false
        const next = Boolean(enabled)
        if (previous === next) return

        const applyEnabled = value => {
          const current =
            (Array.isArray(signflow.accounts) ? signflow.accounts : []).find(
              item => String(item?.uid || '') === uid
            ) || account
          current.enabled = Boolean(value)
        }
        ui.error = ''
        ui.pending = true
        applyEnabled(next)
        signflow.accepting = `account:${uid}`
        try {
          const result = await panel.request('POST', '/signflow/accounts/save', {
            uid,
            enabled: next,
          })
          if (!result?.ok || result.data?.code !== 200) {
            throw new Error(result?.data?.message || t('settings.signflow.accountSaveFailed'))
          }
          if (result.data?.data) applySignflowView(result.data.data)
        } catch {
          applyEnabled(previous)
          ui.error = t('settings.optimistic.failedRolledBack')
        } finally {
          ui.pending = false
          signflow.accepting = ''
        }
      }

      async function clearSignflowCoinBlocked(account) {
        if (signflow.accepting || !account?.uid) return
        signflow.accepting = `account:${account.uid}`
        try {
          const result = await panel.request('POST', '/signflow/accounts/save', {
            uid: String(account.uid),
            clearCoinBlocked: true,
          })
          if (!result?.ok || result.data?.code !== 200) {
            throw new Error(result?.data?.message || t('settings.signflow.accountSaveFailed'))
          }
          if (result.data?.data) applySignflowView(result.data.data)
          showVerifyToast('ok', t('settings.signflow.coinBlockedCleared'))
        } catch (exception) {
          showVerifyToast(
            'fail',
            String(exception?.message || exception || t('settings.signflow.accountSaveFailed'))
          )
          await loadSignflow(true, true)
        } finally {
          signflow.accepting = ''
        }
      }

      function isSignflowAccountPendingDelete(account) {
        const uid = String(account?.uid || '')
        if (!uid) return false
        if (hiddenSignflowAccountUids[uid]) return true
        return Boolean(
          pendingUndoEntry?.kind === 'account' && String(pendingUndoEntry.id || '') === uid
        )
      }

      function findResolutionRuleIndex(entry, rules = behavior.resolution.rules) {
        if (!entry) return -1
        const index = rules.findIndex(row => String(row?._key) === String(entry.id))
        if (index >= 0) return index
        return rules.findIndex(row => ruleSignature(row) === entry.signature)
      }

      function startUndoSnackbar(entry) {
        if (pendingUndoEntry) void commitPendingUndo('superseded')
        pendingUndoEntry = entry
        undoSnackbar.seq += 1
        undoSnackbar.visible = true
        undoSnackbar.kind = entry.kind || ''
        undoSnackbar.targetId = entry.id || ''
        undoSnackbar.message = entry.message || ''
        undoSnackbar.hovered = false
        undoSnackbar.focused = false
        undoSnackbar.paused = false
        undoSnackbar.remainingMs = UNDO_SNACKBAR_MS
        undoSnackbarDeadline = Date.now() + UNDO_SNACKBAR_MS
        if (undoSnackbarTimer) clearTimeout(undoSnackbarTimer)
        undoSnackbarTimer = window.setTimeout(() => {
          undoSnackbarTimer = null
          void commitPendingUndo('timeout')
        }, UNDO_SNACKBAR_MS)
      }

      function syncUndoSnackbarPause() {
        if (!undoSnackbar.visible || !pendingUndoEntry) return
        const shouldPause = Boolean(undoSnackbar.hovered || undoSnackbar.focused)
        if (shouldPause === undoSnackbar.paused) return
        if (shouldPause) {
          undoSnackbar.remainingMs = Math.max(0, undoSnackbarDeadline - Date.now())
          if (undoSnackbarTimer) {
            clearTimeout(undoSnackbarTimer)
            undoSnackbarTimer = null
          }
          undoSnackbar.paused = true
          return
        }
        undoSnackbar.paused = false
        undoSnackbarDeadline = Date.now() + undoSnackbar.remainingMs
        undoSnackbarTimer = window.setTimeout(() => {
          undoSnackbarTimer = null
          void commitPendingUndo('timeout')
        }, undoSnackbar.remainingMs)
      }

      function resetUndoSnackbar() {
        if (undoSnackbarTimer) {
          clearTimeout(undoSnackbarTimer)
          undoSnackbarTimer = null
        }
        pendingUndoEntry = null
        undoSnackbar.visible = false
        undoSnackbar.kind = ''
        undoSnackbar.targetId = ''
        undoSnackbar.message = ''
        undoSnackbar.hovered = false
        undoSnackbar.focused = false
        undoSnackbar.paused = false
        undoSnackbar.remainingMs = UNDO_SNACKBAR_MS
      }

      async function commitPendingUndo(reason = 'timeout') {
        const entry = pendingUndoEntry
        if (!entry) {
          if (undoSnackbar.visible) resetUndoSnackbar()
          return true
        }
        resetUndoSnackbar()
        try {
          return await entry.commit(reason)
        } catch {
          return false
        }
      }

      function undoPendingDelete() {
        const entry = pendingUndoEntry
        if (!entry) return
        resetUndoSnackbar()
        try {
          entry.undo?.()
        } catch {

        }
      }

      async function flushPendingUndoDelete(reason = 'leave') {
        if (!pendingUndoEntry) return true
        return await commitPendingUndo(reason)
      }

      function requestDeleteSignflowAccount(account) {
        if (signflow.accepting || !account?.uid) return
        const uid = String(account.uid)
        if (pendingUndoEntry?.kind === 'account' && pendingUndoEntry.id === uid) return
        const displayName = String(account.name || uid)
        account._softDeleted = true
        hiddenSignflowAccountUids[uid] = true
        startUndoSnackbar({
          kind: 'account',
          id: uid,
          message: t('settings.undo.deletedAccount', { name: displayName }),
          commit: async () => {
            return await commitDeleteSignflowAccount(account)
          },
          undo: () => {
            delete hiddenSignflowAccountUids[uid]
            const latest = Array.isArray(signflow.data?.accounts) ? signflow.data.accounts : []
            latest.forEach(item => {
              if (String(item?.uid || '') === uid) delete item._softDeleted
            })
          },
        })
      }

      async function commitDeleteSignflowAccount(account) {
        const uid = String(account?.uid || '')
        if (!uid) return true
        const acceptingKey = `account:${uid}`
        signflow.accepting = acceptingKey
        try {
          const result = await panel.request('POST', '/signflow/accounts/delete', {
            uid,
          })
          if (!result?.ok || result.data?.code !== 200) {
            throw new Error(result?.data?.message || t('settings.signflow.accountDeleteFailed'))
          }
          if (result.data?.data) applySignflowView(result.data.data)
          else await loadSignflow(true, true)
          if (signflow.editor?.mode === 'edit' && signflow.editor.uid === uid) {
            signflow.editor = null
          }
          showVerifyToast('ok', String(result.data?.message || t('settings.signflow.deletedAccount')))
          return true
        } catch (exception) {
          showVerifyToast(
            'fail',
            String(exception?.message || exception || t('settings.signflow.accountDeleteFailed'))
          )
          await loadSignflow(true, true)
          return false
        } finally {
          delete hiddenSignflowAccountUids[uid]
          if (signflow.accepting === acceptingKey) signflow.accepting = ''
        }
      }

      function requestDeleteResolutionRule(row) {
        if (!row) return
        const id = String(row._key || '')
        if (pendingUndoEntry?.kind === 'resolution' && pendingUndoEntry.id === id) return
        const entry = {
          kind: 'resolution',
          id,
          signature: ruleSignature(row),
          message: t('settings.undo.deletedResolutionRule'),
          commit: async () => {
            const index = findResolutionRuleIndex(entry)
            if (index >= 0) behavior.resolution.rules.splice(index, 1)
            return await autoSaveBehavior('resolution')
          },
          undo: () => {
            behavior.resolution.rules.forEach(candidate => {
              if (
                String(candidate?._key || '') === entry.id ||
                ruleSignature(candidate) === entry.signature
              ) {
                delete candidate._softDeleted
              }
            })
          },
        }
        row._softDeleted = true
        startUndoSnackbar(entry)
      }

      function requestClearLogSummary() {
        if (logSummary.clearing || pendingUndoEntry?.kind === 'log') return
        logSummary.softDeleted = true
        startUndoSnackbar({
          kind: 'log',
          id: 'log-summary',
          message: t('settings.undo.clearedLogSummary'),
          commit: () => commitClearLogSummary(),
          undo: () => {
            logSummary.softDeleted = false
          },
        })
      }

      function formatSignflowDuration(totalSeconds) {
        const seconds = Math.max(0, Math.round(Number(totalSeconds) || 0))
        const hours = Math.floor(seconds / 3600)
        const minutes = Math.floor((seconds % 3600) / 60)
        if (hours > 0) return t('settings.signflow.durationHM', { hours, minutes })
        if (minutes > 0) return t('settings.signflow.durationM', { minutes })
        return t('settings.signflow.durationS', { seconds })
      }

      function applyBehavior() {
        const values = panel.values?.value || {}
        const resolution = values.Resolution || {}
        const inputMethod = values.InputMethod || {}
        const logValues = values.LogSummary || {}
        behavior.resolution.enabled = Boolean(resolution.FixedLaunch)
        behavior.resolution.restore = resolution.RestoreAfterTask !== false
        behavior.resolution.rules = parseRuleLines(resolution.GameResolutions || '')

        behavior.ime.enabled = Boolean(
          inputMethod.Enabled !== undefined ? inputMethod.Enabled : inputMethod.LockEnglish
        )
        behavior.ime.lock = Boolean(inputMethod.LockEnglish)
        behavior.ime.restore = inputMethod.RestoreAfterTask !== false
        behavior.log.enabled = logValues.Enabled !== false
        behavior.log.autoAfterTask = logValues.AutoAfterTask !== false
        behavior.log.attachToNotification = logValues.AttachToNotification === true
        const savedDays = Number(logValues.Days)
        behavior.log.days = LOG_DAYS_OPTIONS.includes(savedDays) ? savedDays : 7
        const recorderValues = values.Recorder || {}
        behavior.recorder.enabled = Boolean(recorderValues.Enabled)
        behavior.recorder.captureMode = RECORDER_CAPTURE_MODES.includes(recorderValues.CaptureMode)
          ? recorderValues.CaptureMode
          : 'fullscreen'
        behavior.recorder.resolution = RECORDER_RESOLUTIONS.includes(recorderValues.Resolution)
          ? recorderValues.Resolution
          : 'original'
        behavior.recorder.fps = normalizeFps(recorderValues.Fps)
        behavior.recorder.bufferSeconds = normalizeBufferSeconds(recorderValues.BufferSeconds)
        const savedSegment = Number(recorderValues.SegmentSeconds)
        behavior.recorder.segmentSeconds = Number.isFinite(savedSegment) && savedSegment >= 3 && savedSegment <= 30
          ? Math.round(savedSegment)
          : 8
        behavior.recorder.showCursor = recorderValues.ShowCursor !== false
        behavior.recorder.recordSystemAudio = recorderValues.RecordSystemAudio === true
        behavior.recorder.hardwareEncoding = recorderValues.HardwareEncoding !== false
        behavior.recorder.autoSnapshotOnLogError = recorderValues.AutoSnapshotOnLogError !== false
        behavior.recorder.attachToNotification = recorderValues.AttachToNotification === true
        behavior.recorder.saveDir = String(recorderValues.SaveDir || '').trim()
        behavior.recorder.autoCleanMode = RECORDER_CLEAN_MODES.includes(
          recorderValues.AutoCleanMode
        )
          ? recorderValues.AutoCleanMode
          : 'off'
        const savedCleanDays = Math.round(Number(recorderValues.AutoCleanDays) || 0)
        behavior.recorder.autoCleanDays = Math.max(0, Math.min(30, savedCleanDays))
        const savedCleanSize = Number(recorderValues.AutoCleanSizeGB)
        behavior.recorder.autoCleanSizeGB =
          Number.isFinite(savedCleanSize) && savedCleanSize > 0 ? savedCleanSize : 5
        const signflowValues = values.SignFlow || {}
        signflow.enabled = Boolean(signflowValues.Enabled)
        signflow.autoOnStartup = signflowValues.AutoOnStartup !== false
        signflow.autoOnScriptRun = signflowValues.AutoOnScriptRun === true
        if (signflow.autoOnStartup && signflow.autoOnScriptRun) signflow.autoOnScriptRun = false
        signflow.miyousheCoin = signflowValues.MiyousheCoin === true
        signflow.kuroCoin = signflowValues.KuroCoin === true
        signflow.taygedoCoin = signflowValues.TaygedoCoin === true
        signflow.notify = signflowValues.Notify !== false
        signflow.captchaAuto = signflowValues.CaptchaAuto !== false
        signflow.autoRefreshCredentials =
          signflowValues.AutoRefreshCredentials !== false
        const qqbotValues = values.QQBot || {}
        qqBot.taskControl = qqbotValues.TaskControl === true
        qqBot.pluginManage = qqbotValues.PluginManage === true
        qqBot.highRisk = qqbotValues.HighRisk === true

        signflow.editorError = ''
        behaviorBaseline.resolution = resolutionSnapshot()
        behaviorBaseline.ime = imeSnapshot()
        behaviorBaseline.log = logSnapshot()
        behaviorBaseline.signflow = signflowSnapshot()
        behaviorBaseline.recorder = recorderSnapshot()
        behaviorLeaveAlert.resolution = false
        behaviorLeaveAlert.ime = false
        behaviorLeaveAlert.log = false
        behaviorLeaveAlert.signflow = false
        behaviorLeaveAlert.recorder = false
        behaviorAutoError.resolution = ''
        behaviorAutoError.ime = ''
        behaviorAutoError.log = ''
        behaviorAutoError.signflow = ''
        behaviorAutoError.recorder = ''
        Object.keys(behaviorToggleUi).forEach(key => {
          const ui = behaviorToggleUi[key]
          ui.pending = false
          ui.field = ''
          ui.error = ''
          ui.errorField = ''
          behaviorWatchSuppressed[key] = false
        })
        Object.keys(behaviorAutoSaveTimers).forEach(key => {
          if (behaviorAutoSaveTimers[key]) {
            clearTimeout(behaviorAutoSaveTimers[key])
            behaviorAutoSaveTimers[key] = null
          }
        })
      }

      function formatLogTime(isoText) {
        if (!isoText) return ''
        const date = new Date(isoText)
        if (Number.isNaN(date.getTime())) return String(isoText)
        const pad = value => String(value).padStart(2, '0')
        return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
      }

      function applyRecorderStatus(data) {
        if (!data || typeof data !== 'object') return
        recorderRuntime.state = String(data.state || 'stopped')
        recorderRuntime.error = String(data.error || '')
        recorderRuntime.messageKey = String(data.messageKey || 'idle')
        recorderRuntime.messageDetail = String(data.messageDetail || '')
        recorderRuntime.lastFailed = Boolean(data.lastFailed)
        recorderRuntime.lastPath = String(data.lastPath || '')
        recorderRuntime.lastSnapshotPath = String(data.lastSnapshotPath || '')
        recorderRuntime.testing = Boolean(data.testing)
        recorderRuntime.savingReplay = Boolean(data.savingReplay)
        recorderRuntime.effectiveSaveDir = String(data.effectiveSaveDir || '')
        recorderRuntime.saveDirError = String(data.saveDirError || '')
        const cleanupDays = Number(data.cleanupDays)
        if (Number.isFinite(cleanupDays) && cleanupDays > 0) {
          recorderRuntime.cleanupDays = Math.round(cleanupDays)
        }
        recorderRuntime.loaded = true
      }

      function recorderMessageText() {
        const key = recorderRuntime.messageKey || 'idle'
        const bufferSeconds = normalizeBufferSeconds(behavior.recorder.bufferSeconds)
        return t(`settings.recorder.msg.${key}`, {
          detail: recorderRuntime.messageDetail || '',
          seconds: bufferSeconds,
          minutes: Math.round(bufferSeconds / 60),
        })
      }

      function applyQQBotStatus(data) {
        if (!data || typeof data !== 'object') return
        qqBot.enabled = Boolean(data.enabled)
        qqBot.supported = Boolean(data.supported)
        qqBot.hooked = Boolean(data.hooked)
        qqBot.hostBound = Boolean(data.hostBound)
        qqBot.hostEnabled = Boolean(data.hostEnabled)
        qqBot.gatewayOnline = Boolean(data.gatewayOnline)
        qqBot.adminName = String(data.adminName || '')
        qqBot.adminMasked = String(data.adminMasked || '')
        qqBot.lastError = String(data.lastError || '')
        qqBot.panelState = String(data.panelState || (qqBot.enabled ? 'pending' : 'disabled'))
        qqBot.panelReady = Boolean(data.panelReady)
        qqBot.panelError = String(data.panelError || '')
        const caps = data.capabilities && typeof data.capabilities === 'object' ? data.capabilities : {}
        if (typeof caps.taskControl === 'boolean') qqBot.taskControl = caps.taskControl
        if (typeof caps.pluginManage === 'boolean') qqBot.pluginManage = caps.pluginManage
        if (typeof caps.highRisk === 'boolean') qqBot.highRisk = caps.highRisk
      }

      async function loadQQBotStatus(refresh = false) {
        if (qqBot.loading) return
        qqBot.loading = true
        try {
          const result = refresh
            ? await panel.request('POST', '/qqbot/refresh', {})
            : await panel.request('GET', '/qqbot')
          if (result?.ok && result.data?.data) applyQQBotStatus(result.data.data)
        } catch {

        } finally {
          qqBot.loading = false
          qqBot.loaded = true
        }
      }

      async function saveQQBotEnabled(value) {
        if (qqBot.saving) return
        const previous = Boolean(qqBot.enabled)
        const next = Boolean(value)
        if (previous === next) return
        qqBot.enabled = next
        qqBot.saving = true
        try {
          const saved = await panel.saveConfig(
            [{ group: 'QQBot', field: 'Enabled', value: next }],
            'commit'
          )
          dismissHostMessage()
          if (!saved?.ok) {
            throw new Error(saved?.message || t('settings.behavior.saveFailed'))
          }
          await loadQQBotStatus(true)
        } catch (exception) {
          qqBot.enabled = previous
          showVerifyToast(
            'fail',
            String(exception?.message || exception || t('settings.behavior.saveFailed'))
          )
        } finally {
          qqBot.saving = false
        }
      }

      async function saveQQBotPermission(field, value) {
        if (qqBot.saving) return
        const meta = QQ_BOT_PERMISSIONS.find(item => item.field === field)
        if (!meta) return
        const previous = Boolean(qqBot[field])
        const next = Boolean(value)
        if (previous === next) return
        qqBot[field] = next
        qqBot.saving = true
        try {
          const saved = await panel.saveConfig(
            [{ group: 'QQBot', field: meta.configField, value: next }],
            'commit'
          )
          dismissHostMessage()
          if (!saved?.ok) {
            throw new Error(saved?.message || t('settings.behavior.saveFailed'))
          }
          await loadQQBotStatus(true)
        } catch (exception) {
          qqBot[field] = previous
          showVerifyToast(
            'fail',
            String(exception?.message || exception || t('settings.behavior.saveFailed'))
          )
        } finally {
          qqBot.saving = false
        }
      }

      function handleQQBotPermissionToggle(field, value) {
        if (qqBot.saving) return
        const next = Boolean(value)
        if (field === 'highRisk' && next && !qqBot.highRisk) {
          const title = t('settings.qqbot.highRiskTitle')
          const content = t('settings.qqbot.highRiskContent')
          if (antd.Modal && typeof antd.Modal.confirm === 'function') {
            const triggerEl =
              document.activeElement && document.activeElement.nodeType === 1
                ? document.activeElement
                : null
            antd.Modal.confirm({
              centered: true,
              width: 460,
              closable: true,
              keyboard: true,
              maskClosable: false,
              wrapClassName:
                'bettermas-modal bettermas-sf-confirm-modal bettermas-sf-confirm-modal--danger',
              title,
              content,
              okText: t('settings.qqbot.highRiskOk'),
              cancelText: t('settings.qqbot.highRiskCancel'),
              okType: 'danger',
              onOk: () => {
                if (!qqBot.highRisk) void saveQQBotPermission('highRisk', true)
              },
              onCancel: () => {
                qqBot.highRisk = false
              },
              afterClose: () => {
                restoreElementFocus(triggerEl)
              },
            })
            return
          }
          if (typeof window !== 'undefined' && typeof window.confirm === 'function') {
            if (!window.confirm(`${title}\n\n${content}`)) {
              qqBot.highRisk = false
              return
            }
          }
        }
        void saveQQBotPermission(field, next)
      }

      async function loadRecorderStatus(silent = false) {
        if (recorderRuntime.loading) return
        if (!silent) recorderRuntime.loading = true
        try {
          const result = await panel.request('GET', '/recorder')
          if (result?.ok && result.data?.code === 200) {
            applyRecorderStatus(result.data.data)
          }
        } catch {

        } finally {
          if (!silent) recorderRuntime.loading = false
        }
      }

      async function ensureRecorderSaved() {
        if (!behaviorDirty.recorder.value) return true
        return await autoSaveBehavior('recorder')
      }

      async function testRecorder() {
        if (recorderRuntime.testing) return
        if (!(await ensureRecorderSaved())) return
        recorderRuntime.testing = true
        try {
          const result = await panel.request('POST', '/recorder/test', {})
          const snapshot = result?.data?.data
          if (snapshot) applyRecorderStatus(snapshot)
          if (!result?.ok || result.data?.code !== 200) {
            throw new Error(result?.data?.message || t('settings.recorder.testFailed'))
          }
          showVerifyToast('ok', t('settings.recorder.testSavedToast'))
        } catch (exception) {
          showVerifyToast(
            'fail',
            String(exception?.message || exception || t('settings.recorder.testFailed'))
          )
        } finally {
          recorderRuntime.testing = false
          await loadRecorderStatus(true)
        }
      }

      async function openRecorderLocation() {
        try {
          const result = await panel.request('POST', '/recorder/open_location', {})
          const snapshot = result?.data?.data
          if (snapshot) applyRecorderStatus(snapshot)
          if (!result?.ok || result.data?.code !== 200) {
            throw new Error(result?.data?.message || t('settings.recorder.openFailed'))
          }
          showVerifyToast('ok', t('settings.recorder.opened'))
        } catch (exception) {
          showVerifyToast(
            'fail',
            String(exception?.message || exception || t('settings.recorder.openFailed'))
          )
        }
      }

      async function pickRecorderDir() {
        if (recorderRuntime.pickingDir) return
        recorderRuntime.pickingDir = true
        try {
          try {
            window.focus()
          } catch {

          }
          const current = String(behavior.recorder.saveDir || '').trim()
          const result = await panel.pickPath({
            mode: 'folder',
            title: t('settings.recorder.chooseDirTitle'),
            defaultPath: current || String(recorderRuntime.effectiveSaveDir || '').trim() || undefined,
          })
          if (!result || result.cancelled) return
          if (result.ok === false) {
            showVerifyToast(
              'fail',
              t(
                result.code === 'unavailable'
                  ? 'settings.recorder.pickUnavailable'
                  : 'settings.recorder.pickDirFailed'
              )
            )
            return
          }
          const selected = String(result.path || '').trim()
          if (!selected) return
          behavior.recorder.saveDir = selected
          await autoSaveBehavior('recorder')
        } catch (exception) {
          showVerifyToast(
            'fail',
            String(exception?.message || exception || t('settings.recorder.pickDirFailed'))
          )
        } finally {
          recorderRuntime.pickingDir = false
        }
      }

      function formatActivityShort(isoText) {
        const text = String(isoText || '')
        const match = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(text)
        if (!match) return text || ''
        return `${match[2]}-${match[3]} ${match[4]}:${match[5]}`
      }

      async function loadLogSummary() {
        try {
          const result = await panel.request('GET', '/log_summary')
          if (result?.ok && result.data?.code === 200) {
            logSummary.data = result.data.data || null
            logSummary.loaded = true
          }
        } catch {

        }
      }

      async function scanLogSummary() {
        if (logSummary.scanning) return
        logSummary.scanning = true
        try {
          const result = await panel.request('POST', '/log_summary/scan', {
            days: behavior.log.days,
          })
          if (!result?.ok || result.data?.code !== 200) {
            throw new Error(result?.data?.message || t('settings.log.scanFailed'))
          }
          logSummary.data = result.data.data || null
          logSummary.loaded = true
          const data = logSummary.data || {}
          const files = (data.sources || []).reduce(
            (sum, source) => sum + (Number(source.files) || 0),
            0
          )
          const entries = Number(data.totals?.entries) || 0
          if (!files && !entries) {
            showVerifyToast('fail', t('settings.log.scanNone'))
          } else {
            showVerifyToast('ok', t('settings.log.scanDone', { files, entries }))
          }
        } catch (exception) {
          showVerifyToast(
            'fail',
            String(exception?.message || exception || t('settings.log.scanFailed'))
          )
        } finally {
          logSummary.scanning = false
        }
      }

      async function notifyLogSummary() {
        if (logSummary.notifying) return
        logSummary.notifying = true
        try {
          const result = await panel.request('POST', '/log_summary/notify', {
            days: behavior.log.days,
          })
          if (!result?.ok || result.data?.code !== 200) {
            throw new Error(result?.data?.message || t('settings.log.notifyFailed'))
          }
          const data = result.data.data || {}
          if (Number(data.sent) > 0) {
            showVerifyToast('ok', t('settings.log.notifyDone', { count: Number(data.sent) || 0 }))
          } else if (data.empty) {
            showVerifyToast('fail', t('settings.log.notifyNone'))
          } else if (!Number(data.attempted)) {
            showVerifyToast('fail', t('settings.log.notifyNoChannel'))
          } else {
            showVerifyToast('fail', t('settings.log.notifyFailed'))
          }
        } catch (exception) {
          showVerifyToast(
            'fail',
            String(exception?.message || exception || t('settings.log.notifyFailed'))
          )
        } finally {
          logSummary.notifying = false
        }
      }

      async function commitClearLogSummary() {
        if (logSummary.clearing) return false
        logSummary.clearing = true
        logSummary.softDeleted = true
        try {
          const result = await panel.request('POST', '/log_summary/clear', {})
          if (!result?.ok || result.data?.code !== 200) {
            throw new Error(result?.data?.message || t('settings.log.clearFailed'))
          }
          logSummary.data = result.data.data || null
          logSummary.loaded = true
          showVerifyToast('ok', t('settings.log.cleared'))
          return true
        } catch (exception) {
          showVerifyToast(
            'fail',
            String(exception?.message || exception || t('settings.log.clearFailed'))
          )
          return false
        } finally {
          logSummary.clearing = false
          logSummary.softDeleted = false
        }
      }

      async function saveLogSummary() {
        const savedSnapshot = logSnapshot()
        behaviorSaving.log = true
        behaviorAutoError.log = ''
        try {
          const saved = await panel.saveConfig(
            [
              { group: 'LogSummary', field: 'Enabled', value: behavior.log.enabled },
              { group: 'LogSummary', field: 'AutoAfterTask', value: behavior.log.autoAfterTask },
              { group: 'LogSummary', field: 'Days', value: behavior.log.days },
              {
                group: 'LogSummary',
                field: 'AttachToNotification',
                value: behavior.log.attachToNotification,
              },
            ],
            'commit'
          )
          dismissHostMessage()
          if (!saved?.ok) {
            throw new Error(saved?.message || t('settings.behavior.saveFailed'))
          }
          await refreshRuntimeSnapshot()
          await loadLogSummary()
          behaviorBaseline.log = savedSnapshot
          behaviorLeaveAlert.log = false
          return true
        } catch (exception) {
          const message = String(
            exception?.message || exception || t('settings.behavior.saveFailed')
          )
          behaviorAutoError.log = message
          showVerifyToast('fail', message)
          return false
        } finally {
          behaviorSaving.log = false
        }
      }

      async function refreshRuntimeSnapshot() {
        try {
          const result = await panel.request('GET', '/status')
          if (result?.ok && result.data?.code === 200) {
            runtime.value = result.data.data?.runtime || null
          }
        } catch {

        }
      }

      async function saveRecorder() {
        const savedSnapshot = recorderSnapshot()
        behaviorSaving.recorder = true
        behaviorAutoError.recorder = ''
        try {
          const saved = await panel.saveConfig(
            [
              { group: 'Recorder', field: 'Enabled', value: behavior.recorder.enabled },
              {
                group: 'Recorder',
                field: 'CaptureMode',
                value: RECORDER_CAPTURE_MODES.includes(behavior.recorder.captureMode)
                  ? behavior.recorder.captureMode
                  : 'fullscreen',
              },
              { group: 'Recorder', field: 'Resolution', value: behavior.recorder.resolution },
              { group: 'Recorder', field: 'Fps', value: normalizeFps(behavior.recorder.fps) },
              {
                group: 'Recorder',
                field: 'BufferSeconds',
                value: normalizeBufferSeconds(behavior.recorder.bufferSeconds),
              },
              {
                group: 'Recorder',
                field: 'SegmentSeconds',
                value: Number(behavior.recorder.segmentSeconds) || 8,
              },
              { group: 'Recorder', field: 'ShowCursor', value: behavior.recorder.showCursor },
              {
                group: 'Recorder',
                field: 'RecordSystemAudio',
                value: behavior.recorder.recordSystemAudio,
              },
              {
                group: 'Recorder',
                field: 'HardwareEncoding',
                value: behavior.recorder.hardwareEncoding,
              },
              {
                group: 'Recorder',
                field: 'AutoSnapshotOnLogError',
                value: behavior.recorder.autoSnapshotOnLogError,
              },
              {
                group: 'Recorder',
                field: 'AttachToNotification',
                value: behavior.recorder.attachToNotification,
              },
              { group: 'Recorder', field: 'SaveDir', value: String(behavior.recorder.saveDir || '').trim() },
              {
                group: 'Recorder',
                field: 'AutoCleanMode',
                value: RECORDER_CLEAN_MODES.includes(behavior.recorder.autoCleanMode)
                  ? behavior.recorder.autoCleanMode
                  : 'off',
              },
              {
                group: 'Recorder',
                field: 'AutoCleanDays',
                value: recorderCleanDays(),
              },
              {
                group: 'Recorder',
                field: 'AutoCleanSizeGB',
                value: recorderCleanSizeGB(),
              },
            ],
            'commit'
          )
          dismissHostMessage()
          if (!saved?.ok) {
            throw new Error(saved?.message || t('settings.behavior.saveFailed'))
          }
          behaviorBaseline.recorder = savedSnapshot
          behaviorLeaveAlert.recorder = false
          await loadRecorderStatus(true)
          return true
        } catch (exception) {
          const message = String(
            exception?.message || exception || t('settings.behavior.saveFailed')
          )
          behaviorAutoError.recorder = message
          showVerifyToast('fail', message)
          return false
        } finally {
          behaviorSaving.recorder = false
        }
      }

      function dismissHostMessage() {
        try {
          antd.message?.destroy?.()
        } catch {

        }
      }

      function resolutionRulesInvalid() {
        return behavior.resolution.rules.some(row => {
          const width = Number(row.width)
          const height = Number(row.height)
          return (
            !String(row.script || '').trim() ||
            !Number.isFinite(width) || width < 320 || width > 16384 ||
            !Number.isFinite(height) || height < 320 || height > 16384
          )
        })
      }

      async function saveResolution() {
        if (resolutionRulesInvalid()) {
          behaviorAutoError.resolution = t('settings.resolution.invalid')
          return false
        }
        const savedSnapshot = resolutionSnapshot()
        behaviorSaving.resolution = true
        behaviorAutoError.resolution = ''
        try {
          const result = await panel.saveConfig(
            [
              {
                group: 'Resolution',
                field: 'FixedLaunch',
                value: behavior.resolution.enabled,
              },
              {
                group: 'Resolution',
                field: 'GameResolutions',
                value: serializeRules(behavior.resolution.rules),
              },
              {
                group: 'Resolution',
                field: 'RestoreAfterTask',
                value: behavior.resolution.restore,
              },
            ],
            'commit'
          )
          dismissHostMessage()
          if (!result?.ok) {
            throw new Error(result?.message || t('settings.behavior.saveFailed'))
          }
          await refreshRuntimeSnapshot()
          behaviorBaseline.resolution = savedSnapshot
          behaviorLeaveAlert.resolution = false
          return true
        } catch (exception) {
          const message = String(
            exception?.message || exception || t('settings.behavior.saveFailed')
          )
          behaviorAutoError.resolution = message
          showVerifyToast('fail', message)
          return false
        } finally {
          behaviorSaving.resolution = false
        }
      }

      async function saveInputMethod() {
        const savedSnapshot = imeSnapshot()
        behaviorSaving.ime = true
        behaviorAutoError.ime = ''
        try {
          const result = await panel.saveConfig(
            [
              { group: 'InputMethod', field: 'Enabled', value: behavior.ime.enabled },
              { group: 'InputMethod', field: 'LockEnglish', value: behavior.ime.lock },
              {
                group: 'InputMethod',
                field: 'RestoreAfterTask',
                value: behavior.ime.restore,
              },
            ],
            'commit'
          )
          dismissHostMessage()
          if (!result?.ok) {
            throw new Error(result?.message || t('settings.behavior.saveFailed'))
          }
          await refreshRuntimeSnapshot()
          behaviorBaseline.ime = savedSnapshot
          behaviorLeaveAlert.ime = false
          return true
        } catch (exception) {
          const message = String(
            exception?.message || exception || t('settings.behavior.saveFailed')
          )
          behaviorAutoError.ime = message
          showVerifyToast('fail', message)
          return false
        } finally {
          behaviorSaving.ime = false
        }
      }

      const runtimeHooks = computed(() => runtime.value?.hooks || { attached: [], errors: [] })
      const runtimeConflict = computed(() => {
        const errors = runtimeHooks.value.errors || []
        return errors.some(item => String(item).includes('其他插件接管'))
      })

      function syncNoticeState(pluginVersion) {
        const dismissed = readDismissedVersion()
        if (!dismissed) {
          noteDismissed.value = false
          return
        }
        const dismissedLine = versionLine(dismissed)
        const currentLine = versionLine(pluginVersion)

        noteDismissed.value = !(
          dismissedLine && currentLine && dismissedLine !== currentLine
        )
      }

      function dismissPermissionHint() {
        const pluginVersion = String(status.value?.version || '')
        try {
          window.localStorage.setItem(NOTICE_STORAGE_KEY, pluginVersion || '*')
        } catch {

        }
        noteDismissed.value = true
      }

      async function loadCatalog() {
        try {
          const result = await panel.request('GET', '/catalog')
          if (!result.ok || result.data?.code !== 200) return
          const data = result.data.data || {}
          catalog.presets = Array.isArray(data.presets) ? data.presets : []
          catalog.scripts = Array.isArray(data.scripts) ? data.scripts : []
          catalog.running = Array.isArray(data.running) ? data.running : []
        } catch {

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
          await loadCatalog()
          await loadLogSummary()
          await loadActivity()
          await loadSignflow()
          await loadRecorderStatus(true)
          await loadQQBotStatus()
          return true
        } catch (exception) {
          error.value = String(exception?.message || exception || t('settings.loadFailed'))
          return false
        } finally {
          loading.value = false
        }
      }

      async function refreshSettings() {
        if (loading.value || saving.value) return
        if (behaviorNeedsFlush()) {
          const saved = await flushBehaviorAutoSave()
          if (!saved) {
            showUnsavedWarning(true)
            return
          }
        }
        const ok = await load()
        if (ok) showVerifyToast('ok', t('settings.refreshed'))
        else showVerifyToast('fail', error.value || t('settings.loadFailed'))
      }

      async function save() {
        if (saving.value) return
        const enabled = form.enabled

        ;['userName', 'domain', 'password'].forEach(key => {
          inlineValidation[key].touched = true
          inlineValidation[key].typing = false
        })
        const firstInvalid = [
          ['userName', inlineUserName.value],
          ['domain', inlineDomain.value],
          ['password', inlinePassword.value],
        ].find(([, result]) => result.state === 'invalid')
        if (firstInvalid) {
          focusInlineField(firstInvalid[0])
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
            const failure = new Error(message)
            failure.reason = reason
            throw failure
          }
          applyStatus(result.data.data)
          form.enabled = enabled
          showVerifyToast('ok', result.data.message || t('settings.saved'))
        } catch (exception) {
          error.value = String(exception?.message || exception || t('settings.saveFailed'))
          if (exception?.reason === 'passwordRequired') {

            inlineValidation.password.touched = true
            inlineValidation.password.typing = false
            inlineValidation.password.serverMessage = t('settings.passwordRequired')
            focusInlineField('password')
          }
          showVerifyToast('fail', error.value)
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
      const dirty = computed(
        () =>
          form.userName !== baseline.userName ||
          form.domain !== baseline.domain ||
          form.enabled !== baseline.enabled ||
          form.password.length > 0
      )
      const resolutionDirty = computed(
        () => resolutionSnapshot() !== behaviorBaseline.resolution
      )
      const imeDirty = computed(() => imeSnapshot() !== behaviorBaseline.ime)
      const logDirty = computed(() => logSnapshot() !== behaviorBaseline.log)
      const activityDirty = computed(() => activitySnapshot() !== behaviorBaseline.activity)
      const signflowDirty = computed(() => signflowSnapshot() !== behaviorBaseline.signflow)
      const recorderDirty = computed(() => recorderSnapshot() !== behaviorBaseline.recorder)
      const behaviorDirty = {
        resolution: resolutionDirty,
        ime: imeDirty,
        log: logDirty,
        activity: activityDirty,
        signflow: signflowDirty,
        recorder: recorderDirty,
      }
      const anyDirty = computed(
        () =>
          dirty.value ||
          resolutionDirty.value ||
          imeDirty.value ||
          logDirty.value ||
          activityDirty.value ||
          signflowDirty.value ||
          recorderDirty.value
      )

      function triggerShake() {
        if (shakeTimer) clearTimeout(shakeTimer)
        shaking.value = false
        if (prefersReducedMotion()) return
        requestAnimationFrame(() => {
          shaking.value = true
          shakeTimer = setTimeout(() => {
            shaking.value = false
            shakeTimer = null
          }, 700)
        })
      }

      function autoSaveStatus(key) {
        const state = behaviorSaving[key]
          ? 'saving'
          : behaviorAutoError[key]
            ? 'error'
            : behaviorDirty[key].value
              ? 'pending'
              : 'saved'
        const text =
          state === 'saving'
            ? t('settings.autoSave.saving')
            : state === 'error'
              ? behaviorAutoError[key]
              : state === 'pending'
                ? t('settings.autoSave.pending')
                : t('settings.autoSave.saved')
        return h(
          'span',
          {
            class: `bettermas-autosave-status bettermas-autosave-status--${state}`,
            role: 'status',
          },
          text
        )
      }

      function handleBehaviorSnapshotChange(key) {
        if (behaviorWatchSuppressed[key] || behaviorToggleUi[key]?.pending) return
        clearBehaviorAutoSaveTimer(key)
        behaviorAutoError[key] = ''

      }

      function commitBehaviorAutoSave(key) {
        if (!key || !behaviorDirty[key]?.value) return
        clearBehaviorAutoSaveTimer(key)
        behaviorAutoError[key] = ''
        void autoSaveBehavior(key)
      }

      function commitBehaviorCardsExcept(activeKey = '') {
        Object.keys(behaviorDirty).forEach(key => {
          if (key === activeKey) return
          if (behaviorDirty[key].value) commitBehaviorAutoSave(key)
        })
      }

      async function autoSaveBehavior(key) {
        if (behaviorAutoSaveTimers[key]) {
          clearTimeout(behaviorAutoSaveTimers[key])
          behaviorAutoSaveTimers[key] = null
        }
        if (behaviorSavePromises[key]) {
          try {
            await behaviorSavePromises[key]
          } catch {

          }
          if (!behaviorDirty[key].value) return true
        }
        if (!behaviorDirty[key].value) return true
        const runner =
          key === 'resolution'
            ? saveResolution
            : key === 'ime'
              ? saveInputMethod
              : key === 'activity'
                ? saveActivity
                : key === 'signflow'
                  ? saveSignflow
                  : key === 'recorder'
                    ? saveRecorder
                    : saveLogSummary

        const promise = behaviorSaveChain.then(runner, runner)
        behaviorSaveChain = promise.catch(() => false)
        behaviorSavePromises[key] = promise
        try {
          return await promise
        } finally {
          if (behaviorSavePromises[key] === promise) behaviorSavePromises[key] = null
        }
      }

      async function flushBehaviorAutoSave() {
        Object.keys(behaviorAutoSaveTimers).forEach(key => {
          if (behaviorAutoSaveTimers[key]) {
            clearTimeout(behaviorAutoSaveTimers[key])
            behaviorAutoSaveTimers[key] = null
          }
        })

        const keys = ['resolution', 'ime', 'log', 'activity', 'signflow', 'recorder'].filter(
          key => behaviorDirty[key].value || behaviorSavePromises[key]
        )
        if (!keys.length) return true
        const results = await Promise.all(keys.map(key => autoSaveBehavior(key)))
        return results.every(Boolean)
      }

      function clearBehaviorAutoSaveTimer(key) {
        if (behaviorAutoSaveTimers[key]) {
          clearTimeout(behaviorAutoSaveTimers[key])
          behaviorAutoSaveTimers[key] = null
        }
      }

      function behaviorSwitchBusy(key, disabled = false) {
        return Boolean(disabled) || behaviorSaving[key] || Boolean(behaviorToggleUi[key]?.pending) || Boolean(behaviorSavePromises[key])
      }

      function behaviorSwitchPending(key, field) {
        const ui = behaviorToggleUi[key]
        return Boolean(ui?.pending && ui.field === field)
      }

      function behaviorSwitchError(key, field) {
        const ui = behaviorToggleUi[key]
        return ui?.error && ui.errorField === field ? ui.error : ''
      }

      function captureBehaviorSwitches(key) {
        if (key === 'resolution') {
          return { enabled: behavior.resolution.enabled, restore: behavior.resolution.restore }
        }
        if (key === 'ime') {
          return {
            enabled: behavior.ime.enabled,
            lock: behavior.ime.lock,
            restore: behavior.ime.restore,
          }
        }
        if (key === 'log') {
          return {
            enabled: behavior.log.enabled,
            autoAfterTask: behavior.log.autoAfterTask,
            attachToNotification: behavior.log.attachToNotification,
          }
        }
        if (key === 'activity') {
          return {
            enabled: activity.enabled,
            autoSync: activity.autoSync,
            attachToNotification: activity.attachToNotification,
          }
        }
        if (key === 'recorder') {
          return {
            enabled: behavior.recorder.enabled,
            showCursor: behavior.recorder.showCursor,
            recordSystemAudio: behavior.recorder.recordSystemAudio,
            hardwareEncoding: behavior.recorder.hardwareEncoding,
            attachToNotification: behavior.recorder.attachToNotification,
          }
        }
        return {
          enabled: signflow.enabled,
          autoOnStartup: signflow.autoOnStartup,
          autoOnScriptRun: signflow.autoOnScriptRun,
          miyousheCoin: signflow.miyousheCoin,
          kuroCoin: signflow.kuroCoin,
          taygedoCoin: signflow.taygedoCoin,
          notify: signflow.notify,
          captchaAuto: signflow.captchaAuto,
          autoRefreshCredentials: signflow.autoRefreshCredentials,
        }
      }

      function restoreBehaviorSwitches(key, snapshot) {
        if (!snapshot) return
        if (key === 'resolution') {
          behavior.resolution.enabled = snapshot.enabled
          behavior.resolution.restore = snapshot.restore
          return
        }
        if (key === 'ime') {
          behavior.ime.enabled = snapshot.enabled
          behavior.ime.lock = snapshot.lock
          behavior.ime.restore = snapshot.restore
          return
        }
        if (key === 'log') {
          behavior.log.enabled = snapshot.enabled
          behavior.log.autoAfterTask = snapshot.autoAfterTask
          behavior.log.attachToNotification = snapshot.attachToNotification
          return
        }
        if (key === 'activity') {
          activity.enabled = snapshot.enabled
          activity.autoSync = snapshot.autoSync
          activity.attachToNotification = snapshot.attachToNotification
          return
        }
        if (key === 'recorder') {
          behavior.recorder.enabled = snapshot.enabled
          behavior.recorder.showCursor = snapshot.showCursor
          if (snapshot.recordSystemAudio !== undefined) {
            behavior.recorder.recordSystemAudio = snapshot.recordSystemAudio
          }
          behavior.recorder.hardwareEncoding = snapshot.hardwareEncoding
          if (snapshot.attachToNotification !== undefined) {
            behavior.recorder.attachToNotification = snapshot.attachToNotification
          }
          return
        }
        signflow.enabled = snapshot.enabled
        signflow.autoOnStartup = snapshot.autoOnStartup
        signflow.autoOnScriptRun = snapshot.autoOnScriptRun
        signflow.miyousheCoin = snapshot.miyousheCoin
        signflow.kuroCoin = snapshot.kuroCoin
        signflow.taygedoCoin = snapshot.taygedoCoin
        signflow.notify = snapshot.notify
        if (snapshot.captchaAuto !== undefined) signflow.captchaAuto = snapshot.captchaAuto
        if (snapshot.autoRefreshCredentials !== undefined) {
          signflow.autoRefreshCredentials = snapshot.autoRefreshCredentials
        }
      }

      function runOptimisticBehaviorToggle(key, field, applyChange) {
        const ui = behaviorToggleUi[key]
        if (!ui || behaviorSwitchBusy(key) || behaviorWatchSuppressed[key]) return false
        const previous = captureBehaviorSwitches(key)
        ui.error = ''
        ui.errorField = ''
        ui.field = field
        ui.pending = true

        applyChange()
        void (async () => {
          const ok = await autoSaveBehavior(key)
          if (ok) {
            clearBehaviorAutoSaveTimer(key)
            ui.pending = false
            if (ui.field === field) ui.field = ''
            return
          }

          clearBehaviorAutoSaveTimer(key)
          behaviorWatchSuppressed[key] = true
          restoreBehaviorSwitches(key, previous)
          ui.pending = false
          if (ui.field === field) ui.field = ''
          ui.error = t('settings.optimistic.failedRolledBack')
          ui.errorField = field
          await nextTick()
          behaviorWatchSuppressed[key] = false
        })()
        return true
      }

      const optimisticBehaviorHandler = (key, field, apply) => value => {
        runOptimisticBehaviorToggle(key, field, () => apply(Boolean(value)))
      }

      const collapseMotionState = new WeakMap()
      function readMotionMs(token, fallback) {
        try {
          const raw = getComputedStyle(document.documentElement).getPropertyValue(token).trim()
          if (!raw) return fallback
          const num = parseFloat(raw)
          if (!Number.isFinite(num)) return fallback
          return /ms$/i.test(raw) ? num : num * 1000
        } catch (err) {
          return fallback
        }
      }
      function readHeightTransitionMs(el) {
        try {
          const style = getComputedStyle(el)
          const props = String(style.transitionProperty || '')
            .split(',')
            .map(item => item.trim())
          const durs = String(style.transitionDuration || '')
            .split(',')
            .map(item => item.trim())
          const index = props.indexOf('height')
          const raw = durs[index >= 0 ? index : 0]
          if (raw) {
            const num = parseFloat(raw)
            if (Number.isFinite(num) && num >= 0) return /ms$/i.test(raw) ? num : num * 1000
          }
        } catch (err) {

        }
        return readMotionMs('--bm-dur-component', 280)
      }
      function cancelCollapseMotion(el) {
        const prev = collapseMotionState.get(el)
        if (!prev) return
        if (prev.timer) window.clearTimeout(prev.timer)
        if (prev.onTransitionEnd) el.removeEventListener('transitionend', prev.onTransitionEnd)
        collapseMotionState.delete(el)
        el.style.willChange = ''
      }
      function clearCollapseMotionStyles(el) {
        el.style.height = ''
        el.style.opacity = ''
        el.style.transform = ''
        el.style.willChange = ''
        delete el.dataset.motion
      }
      function runCollapseMotion(el, config) {
        cancelCollapseMotion(el)
        const {
          kind,
          fromHeight,
          toHeight,
          fromOpacity,
          toOpacity,
          fromTransform,
          toTransform,
          done,
        } = config
        if (prefersReducedMotion()) {
          clearCollapseMotionStyles(el)
          if (kind === 'enter') done()
          else {
            delete el.dataset.motion
            done()
          }
          return
        }
        el.dataset.motion = kind
        el.style.height = `${Math.max(0, Math.round(fromHeight))}px`
        el.style.opacity = String(fromOpacity)
        if (fromTransform !== undefined) el.style.transform = fromTransform

        void el.offsetHeight
        const durationMs = readHeightTransitionMs(el)
        let finished = false
        const finish = () => {
          if (finished) return
          finished = true
          const state = collapseMotionState.get(el)
          if (state) {
            if (state.timer) window.clearTimeout(state.timer)
            if (state.onTransitionEnd) el.removeEventListener('transitionend', state.onTransitionEnd)
            collapseMotionState.delete(el)
          }
          el.style.willChange = ''
          if (kind === 'enter') {

            clearCollapseMotionStyles(el)
            done()
            return
          }

          delete el.dataset.motion
          done()
        }
        const onTransitionEnd = event => {
          if (event.target !== el || event.propertyName !== 'height') return
          finish()
        }
        el.addEventListener('transitionend', onTransitionEnd)
        const timer = window.setTimeout(finish, Math.max(180, durationMs + 120))
        collapseMotionState.set(el, { timer, onTransitionEnd })
        el.style.willChange =
          fromTransform !== undefined || toTransform !== undefined
            ? 'height, opacity, transform'
            : 'height, opacity'
        window.requestAnimationFrame(() => {
          if (finished) return
          el.style.height = `${Math.max(0, Math.round(toHeight))}px`
          el.style.opacity = String(toOpacity)
          if (toTransform !== undefined) el.style.transform = toTransform
          if (durationMs <= 0) window.requestAnimationFrame(finish)
        })
      }
      function onExpandEnter(el, done) {
        const targetHeight = el.scrollHeight
        runCollapseMotion(el, {
          kind: 'enter',
          fromHeight: 0,
          toHeight: targetHeight,
          fromOpacity: 0,
          toOpacity: 1,
          done,
        })
      }
      function onExpandAfterEnter(el) {
        clearCollapseMotionStyles(el)
      }
      function onExpandLeave(el, done) {
        const startHeight = el.scrollHeight
        runCollapseMotion(el, {
          kind: 'leave',
          fromHeight: startHeight,
          toHeight: 0,
          fromOpacity: 1,
          toOpacity: 0,
          done,
        })
      }
      function onExpandAfterLeave(el) {
        clearCollapseMotionStyles(el)
      }

      function onRuleEnter(el, done) {
        const targetHeight = el.scrollHeight
        runCollapseMotion(el, {
          kind: 'enter',
          fromHeight: 0,
          toHeight: targetHeight,
          fromOpacity: 0,
          toOpacity: 1,
          fromTransform: 'translateY(-4px)',
          toTransform: 'translateY(0)',
          done,
        })
      }
      function onRuleAfterEnter(el) {
        clearCollapseMotionStyles(el)
      }
      function onRuleLeave(el, done) {
        const startHeight = el.scrollHeight
        runCollapseMotion(el, {
          kind: 'leave',
          fromHeight: startHeight,
          toHeight: 0,
          fromOpacity: 1,
          toOpacity: 0,
          fromTransform: 'translateY(0)',
          toTransform: 'translateY(-4px)',
          done,
        })
      }
      function onRuleAfterLeave(el) {
        clearCollapseMotionStyles(el)
      }

      function showUnsavedWarning(autoOnly = false) {

        const dirtyBehaviorKeys = ['resolution', 'ime', 'log', 'activity', 'signflow', 'recorder'].filter(
          key => behaviorDirty[key].value
        )
        if (dirty.value) expanded.value = true
        if (leaveAlertTimer) {
          clearTimeout(leaveAlertTimer)
          leaveAlertTimer = null
        }
        leaveAlert.value = dirty.value
        if (dirty.value) triggerShake()
        dirtyBehaviorKeys.forEach(key => {
          behaviorExpanded[key] = true
          behaviorLeaveAlert[key] = true
        })
        const clearAlert = () => {
          leaveAlert.value = false
          dirtyBehaviorKeys.forEach(key => {
            behaviorLeaveAlert[key] = false
          })
        }
        const content = t(
          autoOnly && !dirty.value ? 'settings.unsavedLeaveAuto' : 'settings.unsavedLeave'
        )
        const triggerEl =
          document.activeElement && document.activeElement.nodeType === 1
            ? document.activeElement
            : null
        const options = {
          title: t('settings.unsavedLeaveTitle'),
          content,
          okText: t('settings.unsavedLeaveOk'),
          centered: true,
          width: 440,
          closable: true,
          keyboard: true,
          maskClosable: true,
          wrapClassName:
            'bettermas-modal bettermas-sf-confirm-modal bettermas-sf-confirm-modal--warning',
          onOk: clearAlert,
          afterClose: () => {
            clearAlert()
            restoreElementFocus(triggerEl)
          },
        }
        if (antd.Modal && typeof antd.Modal.warning === 'function') {
          antd.Modal.warning(options)
        } else {
          panel.notify('warning', content)
          leaveAlertTimer = setTimeout(() => {
            clearAlert()
            leaveAlertTimer = null
          }, 1200)
        }
      }

      let autoNavBypass = false
      let autoNavBusy = false
      let unregisterBeforeLeave = null

      function behaviorNeedsFlush() {
        return ['resolution', 'ime', 'log', 'activity', 'signflow', 'recorder'].some(
          key => behaviorDirty[key].value || behaviorSavePromises[key]
        )
      }

      async function handleBeforeLeave() {
        const hasPendingUndo = Boolean(pendingUndoEntry)
        if (!anyDirty.value && !behaviorNeedsFlush() && !hasPendingUndo) return true
        if (dirty.value) {
          if (behaviorNeedsFlush()) void flushBehaviorAutoSave()
          showUnsavedWarning(false)
          return false
        }
        if (hasPendingUndo) {
          const undone = await flushPendingUndoDelete('leave')
          if (!undone) {
            showUnsavedWarning(true)
            return false
          }
        }
        if (!behaviorNeedsFlush()) return !pendingUndoEntry
        const ok = await flushBehaviorAutoSave()
        if (ok && !anyDirty.value) return true
        showUnsavedWarning(true)
        return false
      }

      function onWindowBeforeUnload(event) {
        if (!anyDirty.value && !behaviorNeedsFlush()) return
        if (behaviorNeedsFlush()) void flushBehaviorAutoSave()
        event.preventDefault()
        event.returnValue = ''
      }

      function onWindowPageHide() {
        if (pendingUndoEntry) void flushPendingUndoDelete('pagehide')
      }

      function onDocumentClick(event) {
        if (autoNavBypass) return
        if (!anyDirty.value && !pendingUndoEntry) return
        const target = event.target
        if (!(target instanceof Element)) return
        const nav = target.closest(
          '.ant-menu-item, .ant-menu-submenu-title, .app-page-header button, a[href^="#/"]'
        )
        if (!nav) return
        event.preventDefault()
        event.stopPropagation()
        event.stopImmediatePropagation()
        if (dirty.value) {
          void flushBehaviorAutoSave()
          showUnsavedWarning(false)
          return
        }
        if (autoNavBusy) return
        autoNavBusy = true
        void (async () => {
          let ok = false
          try {
            let undone = true
            if (pendingUndoEntry) undone = await flushPendingUndoDelete('leave')
            ok = undone && (await flushBehaviorAutoSave())
          } finally {
            autoNavBusy = false
          }
          if (ok && !pendingUndoEntry && !anyDirty.value) {
            autoNavBypass = true
            try {
              if (nav.isConnected && typeof nav.click === 'function') nav.click()
            } finally {
              window.setTimeout(() => {
                autoNavBypass = false
              }, 0)
            }
            return
          }
          showUnsavedWarning(true)
        })()
      }

      function fillCurrentAccount() {
        if (!status.value?.currentUserName) return
        form.userName = status.value.currentUserName
        form.domain = status.value.currentDomain || ''
        panel.notify('success', t('settings.currentFilled'))
      }

      function setBehaviorExpanded(key, next) {
        if (!Object.prototype.hasOwnProperty.call(behaviorExpanded, key)) return
        const previous = behaviorExpanded[key]
        behaviorExpanded[key] = Boolean(next)
        if (previous && !behaviorExpanded[key]) commitBehaviorAutoSave(key)
      }

      function onPageClick(event) {
        const target = event.target
        if (!(target instanceof Element)) return
        const header = target.closest('.section-header')
        if (!header) return
        const card = header.closest('.bettermas-settings-card')
        if (!card) return
        if (
          target.closest(
            '.ant-switch, .bettermas-help-trigger, button, a, input, textarea, select, .ant-popover'
          )
        ) {
          return
        }
        const behaviorKey = card.getAttribute('data-bettermas-behavior')
        if (behaviorKey === 'qqbot') {
          qqBot.expanded = !qqBot.expanded
          if (qqBot.expanded) void loadQQBotStatus(true)
          return
        }
        if (behaviorKey && Object.prototype.hasOwnProperty.call(behaviorExpanded, behaviorKey)) {
          setBehaviorExpanded(behaviorKey, !behaviorExpanded[behaviorKey])
          return
        }
        expanded.value = !expanded.value
      }

      function onDocumentPointerDown(event) {
        const target = event.target
        if (!(target instanceof Element)) return
        if (
          target.closest(
            '.ant-select-dropdown, .ant-dropdown, .ant-popover, .ant-picker-dropdown, .ant-cascader-dropdown, .ant-modal-root, .ant-tooltip, .ant-message, .ant-notification'
          )
        ) {
          return
        }
        if (!target.closest('.bettermas-settings-page')) {
          commitBehaviorCardsExcept('')
          return
        }
        const card = target.closest('.bettermas-behavior-card')
        const activeKey = card ? card.getAttribute('data-bettermas-behavior') || '' : ''
        commitBehaviorCardsExcept(activeKey)
      }

      watch(
        () => panel.configRevision?.value,
        () => {

          if (
            behaviorSaving.resolution ||
            behaviorSaving.ime ||
            behaviorSaving.log ||
            behaviorSaving.activity ||
            behaviorSaving.signflow ||
            behaviorSaving.recorder
          ) return
          if (
            resolutionDirty.value ||
            imeDirty.value ||
            logDirty.value ||
            activityDirty.value ||
            signflowDirty.value ||
            recorderDirty.value
          ) return
          applyBehavior()
        }
      )

      watch(resolutionSnapshot, () => handleBehaviorSnapshotChange('resolution'))
      watch(imeSnapshot, () => handleBehaviorSnapshotChange('ime'))
      watch(logSnapshot, () => handleBehaviorSnapshotChange('log'))
      watch(activitySnapshot, () => handleBehaviorSnapshotChange('activity'))
      watch(signflowSnapshot, () => handleBehaviorSnapshotChange('signflow'))
      watch(recorderSnapshot, () => handleBehaviorSnapshotChange('recorder'))

      watch(
        () => activityView.gamesExpanded,
        (expanded, previous) => {
          if (previous && !expanded) commitBehaviorAutoSave('activity')
        }
      )

      let signflowPollTimer = null
      function startSignflowPolling() {
        if (signflowPollTimer) return
        signflowPollTimer = window.setInterval(() => {
          if (behaviorExpanded.signflow && signflow.loaded && !signflow.loading) {
            void loadSignflow(true, true)
          }
        }, 8000)
      }
      function stopSignflowPolling() {
        if (signflowPollTimer) {
          window.clearInterval(signflowPollTimer)
          signflowPollTimer = null
        }
      }
      watch(
        () => behaviorExpanded.signflow,
        expanded => {
          if (expanded && signflow.loaded && !signflow.loading) void loadSignflow(true, true)
        }
      )

      let recorderPollTimer = null
      function startRecorderPolling() {
        if (recorderPollTimer) return
        recorderPollTimer = window.setInterval(() => {
          if (behaviorExpanded.recorder && recorderRuntime.loaded && !recorderRuntime.loading) {
            void loadRecorderStatus(true)
          }
        }, 4000)
      }
      function stopRecorderPolling() {
        if (!recorderPollTimer) return
        window.clearInterval(recorderPollTimer)
        recorderPollTimer = null
      }
      watch(
        () => behaviorExpanded.recorder,
        expanded => {
          if (expanded) void loadRecorderStatus(true)
        }
      )

      function onDocumentScroll() {
        if (helpOpenKey.value) helpOpenKey.value = ''
      }

      let disposeSmoothWheelScroll = null
      function installSmoothWheelScroll() {
        if (typeof window === 'undefined' || typeof document === 'undefined') return () => {}
        const OWNED_SCROLL_SELECTOR = [
          ".mas-plugin-root[data-plugin-id='bettermas']",
          '.bettermas-settings-page',
          '.mas-plugin-popup-host[data-mas-popup-host]',
          '.bettermas-modal',
          '.bettermas-popconfirm',
          '.bettermas-help-popover',
          '.bettermas-help-tooltip',
          '.bettermas-tooltip',
          '.bettermas-undo-snackbar',
        ].join(', ')
        const isOwnedWheelTarget = target => {
          const el =
            target && target.nodeType === 1
              ? target
              : target && target.parentElement
                ? target.parentElement
                : null
          return Boolean(
            el && typeof el.closest === 'function' && el.closest(OWNED_SCROLL_SELECTOR)
          )
        }

        const states = new WeakMap()
        const active = new Set()
        let rafId = 0
        let lastFrame = 0

        const readScrollTau = () => {
          try {
            const raw = getComputedStyle(document.documentElement).getPropertyValue('--bm-dur-large')
            const ms = parseFloat(raw)

            if (Number.isFinite(ms) && ms > 0) return Math.max(55, Math.min(140, ms / 5.2))
          } catch (err) {

          }
          return 90
        }
        const tau = readScrollTau()

        const getState = el => {
          let state = states.get(el)
          if (!state) {
            state = {
              el,
              currentY: el.scrollTop,
              targetY: el.scrollTop,
              lastWritten: el.scrollTop,
              active: false,
            }
            states.set(el, state)
          }
          return state
        }

        const FLOATING_MENU_SELECTOR =
          '.ant-select-dropdown, .ant-dropdown, .ant-picker-dropdown, .ant-cascader-dropdown, .ant-mentions-dropdown'
        const isVirtualListHolder = el =>
          Boolean(el && el.classList && el.classList.contains('rc-virtual-list-holder'))

        const canScrollY = (el, delta, options = {}) => {
          if (!el || !el.isConnected) return false
          const max = el.scrollHeight - el.clientHeight
          if (max <= 1) return false
          const isVirtual = options.allowVirtual && isVirtualListHolder(el)
          if (!isVirtual) {
            const overflowY = getComputedStyle(el).overflowY
            if (!/(auto|scroll|overlay)/.test(overflowY)) return false
          }
          if (delta < 0 && el.scrollTop <= 0.5) return false
          if (delta > 0 && el.scrollTop >= max - 0.5) return false
          return true
        }

        const findScroller = (start, delta) => {
          let el = start && start.nodeType === 1 ? start : start && start.parentElement
          while (el && el !== document.documentElement && el !== document.body) {
            if (canScrollY(el, delta)) return el
            el = el.parentElement
          }
          const doc = document.scrollingElement || document.documentElement
          if (doc && canScrollY(doc, delta)) return doc
          return null
        }

        const findMenuScrollContext = (start, delta) => {
          const node = start && start.nodeType === 1 ? start : start && start.parentElement
          if (!node || typeof node.closest !== 'function') return null
          const menu = node.closest(FLOATING_MENU_SELECTOR)
          if (!menu) return null
          let el = node
          while (el && el !== menu.parentElement) {
            if (canScrollY(el, delta, { allowVirtual: true })) return { menu, scroller: el }
            el = el.parentElement
          }
          const virtualHolder = menu.querySelector('.rc-virtual-list-holder')
          if (canScrollY(virtualHolder, delta, { allowVirtual: true })) {
            return { menu, scroller: virtualHolder }
          }
          return { menu, scroller: null }
        }

        const stopState = state => {
          state.active = false
          active.delete(state)
        }

        const syncStateToActual = state => {
          const el = state.el
          state.currentY = el.scrollTop
          state.targetY = el.scrollTop
          state.lastWritten = el.scrollTop
        }

        const cancelAll = () => {
          for (const state of [...active]) {
            syncStateToActual(state)
            stopState(state)
          }
          if (rafId) {
            cancelAnimationFrame(rafId)
            rafId = 0
          }
          lastFrame = 0
        }

        const tick = now => {
          rafId = 0
          const ts = typeof now === 'number' ? now : performance.now()
          const dt = lastFrame ? Math.min(32, Math.max(4, ts - lastFrame)) : 16.67
          lastFrame = ts
          for (const state of [...active]) {
            const el = state.el
            if (!el || !el.isConnected) {
              stopState(state)
              continue
            }

            if (Math.abs(el.scrollTop - state.lastWritten) > 1.5) {
              syncStateToActual(state)
              stopState(state)
              continue
            }
            const diff = state.targetY - state.currentY
            if (Math.abs(diff) <= 0.35) {
              if (Math.abs(el.scrollTop - state.targetY) > 0.05) el.scrollTop = state.targetY
              state.currentY = el.scrollTop
              state.targetY = el.scrollTop
              state.lastWritten = el.scrollTop
              stopState(state)
              continue
            }
            const factor = 1 - Math.exp(-dt / tau)
            state.currentY += diff * factor
            el.scrollTop = state.currentY
            state.lastWritten = el.scrollTop
          }
          if (active.size > 0) {
            rafId = requestAnimationFrame(tick)
          } else {
            lastFrame = 0
          }
        }

        const onWheel = event => {
          if (prefersReducedMotion()) return
          if (event.defaultPrevented || event.ctrlKey || event.metaKey) return
          if (event.shiftKey) return
          if (!isOwnedWheelTarget(event.target)) return
          const rawDeltaY = event.deltaY
          if (!Number.isFinite(rawDeltaY) || Math.abs(rawDeltaY) < 0.01) return
          if (Math.abs(event.deltaX) > Math.abs(rawDeltaY)) return
          const menuContext = findMenuScrollContext(event.target, rawDeltaY)
          const scroller = menuContext ? menuContext.scroller : findScroller(event.target, rawDeltaY)
          if (!scroller) {
            if (menuContext) {

              event.preventDefault()
              event.stopPropagation()
            }
            return
          }
          const scale = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? Math.max(scroller.clientHeight, 1) : 1
          const delta = rawDeltaY * scale
          if (!delta) return
          event.preventDefault()
          if (menuContext) event.stopPropagation()

          const state = getState(scroller)
          if (!state.active || Math.abs(scroller.scrollTop - state.lastWritten) > 1.5) {
            syncStateToActual(state)
          }
          const max = scroller.scrollHeight - scroller.clientHeight
          const nextTarget = Math.max(0, Math.min(max, state.targetY + delta))
          if (Math.abs(nextTarget - state.targetY) < 0.01 && state.active) return
          state.targetY = nextTarget
          state.active = true
          active.add(state)
          if (!rafId) {
            lastFrame = 0
            rafId = requestAnimationFrame(tick)
          }
        }

        const onPointerDown = () => {
          if (active.size > 0) cancelAll()
        }
        const onKeyDown = event => {
          if (active.size === 0) return
          if (event.ctrlKey || event.metaKey || event.altKey) return
          cancelAll()
        }
        const onTouchStart = () => {
          if (active.size > 0) cancelAll()
        }
        window.addEventListener('wheel', onWheel, { passive: false, capture: true })
        window.addEventListener('pointerdown', onPointerDown, true)
        window.addEventListener('keydown', onKeyDown, true)
        window.addEventListener('touchstart', onTouchStart, { passive: true, capture: true })

        return () => {
          cancelAll()
          window.removeEventListener('wheel', onWheel, true)
          window.removeEventListener('pointerdown', onPointerDown, true)
          window.removeEventListener('keydown', onKeyDown, true)
          window.removeEventListener('touchstart', onTouchStart, true)
        }
      }

      let disposeScrollReveal = null
      function installScrollReveal() {
        if (typeof window === 'undefined' || typeof document === 'undefined') return () => {}
        if (prefersReducedMotion()) return () => {}
        if (typeof IntersectionObserver !== 'function') return () => {}
        if (typeof Element === 'undefined' || typeof Element.prototype.animate !== 'function') return () => {}

        const revealRoot = document.documentElement || document.body
        if (!revealRoot) return () => {}

        const CARD_SELECTOR = '.bettermas-behavior-card'
        const observed = new WeakSet()
        const animated = new WeakSet()
        let easeEnter = 'cubic-bezier(0.22, 1, 0.36, 1)'
        let durLarge = 480
        try {
          const rootStyle = getComputedStyle(document.documentElement)
          const tokenEase = rootStyle.getPropertyValue('--bm-ease-enter').trim()
          if (tokenEase) easeEnter = tokenEase
          const tokenDur = parseFloat(rootStyle.getPropertyValue('--bm-dur-large'))
          if (Number.isFinite(tokenDur) && tokenDur > 0) durLarge = tokenDur
        } catch (err) {

        }

        const revealCard = (el, delay = 0) => {
          if (animated.has(el)) return
          animated.add(el)
          observed.delete(el)
          const clearInline = () => {
            el.style.opacity = ''
            el.style.transform = ''
            el.style.willChange = ''
          }
          if (prefersReducedMotion()) {
            clearInline()
            return
          }
          try {
            const animation = el.animate(
              [
                { opacity: 0, transform: 'translateY(18px)' },
                { opacity: 1, transform: 'translateY(0)' },
              ],
              { duration: durLarge, delay, easing: easeEnter, fill: 'both' }
            )
            const settle = () => {
              try {
                animation.cancel()
              } catch (err) {

              }
              clearInline()
            }
            animation.finished.then(settle).catch(settle)
          } catch (err) {
            clearInline()
          }
        }

        const observer = new IntersectionObserver(
          entries => {
            const incoming = entries
              .filter(entry => entry.isIntersecting)
              .sort((a, b) => a.boundingClientRect.top - b.boundingClientRect.top)
            incoming.forEach((entry, index) => {
              const el = entry.target
              if (observed.has(el)) revealCard(el, Math.min(index, 4) * 60)
            })
          },
          { root: null, rootMargin: '0px 0px 0px 0px', threshold: 0.01 }
        )

        const observeCards = () => {
          if (prefersReducedMotion()) return
          document.querySelectorAll(CARD_SELECTOR).forEach(card => {
            if (animated.has(card) || observed.has(card)) return
            observed.add(card)

            card.style.opacity = '0'
            card.style.transform = 'translateY(18px)'
            card.style.willChange = 'opacity, transform'
            observer.observe(card)
          })
        }

        observeCards()

        let scanScheduled = false
        const nodeHasCard = node =>
          Boolean(
            node &&
              node.nodeType === 1 &&
              (node.matches?.(CARD_SELECTOR) || node.querySelector?.(CARD_SELECTOR))
          )
        const mutationsContainCard = mutations => {
          for (const mutation of mutations) {
            for (const node of mutation.addedNodes) {
              if (nodeHasCard(node)) return true
            }
          }
          return false
        }
        const scheduleScan = mutations => {
          if (scanScheduled) return
          if (Array.isArray(mutations) && !mutationsContainCard(mutations)) return
          scanScheduled = true
          window.requestAnimationFrame(() => {
            scanScheduled = false
            observeCards()
          })
        }
        const mutationObserver =
          typeof MutationObserver === 'function' ? new MutationObserver(scheduleScan) : null
        if (mutationObserver) mutationObserver.observe(revealRoot, { childList: true, subtree: true })
        const firstFrameTimer = window.setTimeout(observeCards, 80)

        const disposeScrollRevealLocal = () => {
          observer.disconnect()
          if (mutationObserver) mutationObserver.disconnect()
          window.clearTimeout(firstFrameTimer)
          document.querySelectorAll('.bettermas-behavior-card').forEach(card => {
            card.style.opacity = ''
            card.style.transform = ''
            card.style.willChange = ''
          })
        }
        return disposeScrollRevealLocal
      }

      function onSettingsBackCapture(event) {
        if (disposed || !focusCardKey || typeof document === 'undefined') return

        if (document.querySelector('.settings-dirty-bar')) return
        const target = event.target
        const button =
          target && target.closest
            ? target.closest('.app-page-header .page-header-main button')
            : null
        if (!button || button.closest('.page-header-heading')) return
        event.preventDefault()
        event.stopPropagation()
        event.stopImmediatePropagation()
        returnToToolsTab()
      }

      async function applySettingFocus(key) {
        if (!key || typeof document === 'undefined') return
        const findCard = () =>
          document.querySelector(
            `.mas-plugin-root[data-plugin-id='bettermas'] .bettermas-settings-page .bettermas-behavior-card[data-bettermas-behavior="${key}"]`
          )
        await nextTick()
        let card = findCard()
        if (!card) {
          await nextTick()
          card = findCard()
        }
        if (!card || disposed) return
        try {
          card.scrollIntoView({ behavior: 'auto', block: 'center' })
        } catch {
          card.scrollIntoView()
        }
        const reduceMotion = prefersReducedMotion()
        if (!reduceMotion) {
          await new Promise(resolve => {
            focusExpandResolve = resolve
            focusExpandTimer = window.setTimeout(() => {
              focusExpandTimer = null
              focusExpandResolve = null
              resolve()
            }, 600)
          })
          if (disposed || !card.isConnected) return
          focusExpandingKey.value = key
        }
        if (key === 'autoLogin') {
          expanded.value = true
        } else if (key === 'qqbot') {
          qqBot.expanded = true
          void loadQQBotStatus(true)
        } else if (Object.prototype.hasOwnProperty.call(behaviorExpanded, key)) {
          behaviorExpanded[key] = true
        }
        await nextTick()
        if (disposed || !card.isConnected) return
        if (reduceMotion) return
        card.classList.remove('is-focus-flash')
        void card.offsetWidth
        card.classList.add('is-focus-flash')
        if (focusFlashTimer) window.clearTimeout(focusFlashTimer)
        focusFlashTimer = window.setTimeout(() => {
          focusFlashTimer = null
          card.classList.remove('is-focus-flash')
          if (focusExpandingKey.value === key) focusExpandingKey.value = ''
        }, 1800)
      }

      watch(
        () => loading.value && !status.value,
        pending => {
          if (pending || focusApplied || !focusCardKey || !status.value) return
          focusApplied = true
          void applySettingFocus(focusCardKey)
        },
        { immediate: true }
      )

      onMounted(() => {
        disposeSmoothWheelScroll = installSmoothWheelScroll()
        disposeScrollReveal = installScrollReveal()
        document.addEventListener('click', onDocumentClick, true)
        document.addEventListener('click', onSettingsBackCapture, true)
        document.addEventListener('pointerdown', onDocumentPointerDown, true)
        document.addEventListener('scroll', onDocumentScroll, true)
        window.addEventListener('beforeunload', onWindowBeforeUnload)
        window.addEventListener('pagehide', onWindowPageHide)
        window.addEventListener('message', onSignflowCaptchaMessage)
        if (typeof panel.registerBeforeLeave === 'function') {
          unregisterBeforeLeave = panel.registerBeforeLeave(handleBeforeLeave)
        }
        decorateHeaderBadge()
        window.setTimeout(decorateHeaderBadge, 60)
        if (document.fonts?.ready?.then) {

          document.fonts.ready.then(() => decorateHeaderBadge()).catch(() => {})
        }
        applyBehavior()
        void load()
        startSignflowPolling()
        startRecorderPolling()
      })
      onBeforeUnmount(() => {
        disposed = true
        if (focusFlashTimer) {
          window.clearTimeout(focusFlashTimer)
          focusFlashTimer = null
        }
        if (focusExpandTimer) {
          window.clearTimeout(focusExpandTimer)
          focusExpandTimer = null
        }
        if (focusExpandResolve) {
          const resolve = focusExpandResolve
          focusExpandResolve = null
          resolve()
        }
        if (disposeSmoothWheelScroll) {
          disposeSmoothWheelScroll()
          disposeSmoothWheelScroll = null
        }
        if (disposeScrollReveal) {
          disposeScrollReveal()
          disposeScrollReveal = null
        }
        stopSignflowPolling()
        stopRecorderPolling()
        cancelActivityCoverageSync()
        cleanupHeaderBadge()
        document.removeEventListener('click', onDocumentClick, true)
        document.removeEventListener('click', onSettingsBackCapture, true)
        document.removeEventListener('pointerdown', onDocumentPointerDown, true)
        document.removeEventListener('scroll', onDocumentScroll, true)
        window.removeEventListener('beforeunload', onWindowBeforeUnload)
        window.removeEventListener('pagehide', onWindowPageHide)
        window.removeEventListener('message', onSignflowCaptchaMessage)
        if (typeof unregisterBeforeLeave === 'function') {
          unregisterBeforeLeave()
          unregisterBeforeLeave = null
        }
        if (shakeTimer) clearTimeout(shakeTimer)
        if (leaveAlertTimer) clearTimeout(leaveAlertTimer)
        if (verifyToastTimer) clearTimeout(verifyToastTimer)

        if (pendingUndoEntry) void flushPendingUndoDelete('unmount')
        if (undoSnackbarTimer) {
          clearTimeout(undoSnackbarTimer)
          undoSnackbarTimer = null
        }

        if (behaviorNeedsFlush()) void flushBehaviorAutoSave()
        Object.keys(behaviorAutoSaveTimers).forEach(key => {
          if (behaviorAutoSaveTimers[key]) {
            clearTimeout(behaviorAutoSaveTimers[key])
            behaviorAutoSaveTimers[key] = null
          }
        })
      })

      const resolvePopupContainer = triggerNode => {
        const root =
          triggerNode && typeof triggerNode.closest === 'function'
            ? triggerNode.closest('.mas-plugin-root')
            : null
        const host = root && typeof root.querySelector === 'function' ? root.querySelector('[data-mas-popup-host]') : null
        return host || document.body
      }

      const help = (titleKey, contentKey) =>
        h(
          antd.Popover,
          {
            title: t(titleKey),
            content: h('div', { class: 'bettermas-help-content' }, t(contentKey)),
            trigger: 'click',
            placement: 'topLeft',
            overlayClassName: 'bettermas-help-popover',
            open: helpOpenKey.value === titleKey,
            onOpenChange: open => {
              if (open) helpOpenKey.value = titleKey
              else if (helpOpenKey.value === titleKey) helpOpenKey.value = ''
            },
          },
          {
            default: () =>
              h(
                'span',
                {
                  class: 'bettermas-help-trigger',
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

      const prefersCoarsePointer = () => {
        try {
          return typeof window !== 'undefined' && window.matchMedia('(pointer: coarse)').matches
        } catch {
          return false
        }
      }
      const tooltipProps = () =>
        prefersCoarsePointer()
          ? { trigger: ['click', 'focus'] }
          : { trigger: ['hover', 'focus'], mouseEnterDelay: 0.35, mouseLeaveDelay: 0.08 }
      const isLongTipText = text => {
        const raw = String(text || '')
        if (raw.includes('\n')) return true
        let units = 0
        for (const char of raw) {
          units += /[\u2E80-\u9FFF\uF900-\uFAFF\uFF00-\uFFEF]/.test(char) ? 1 : 0.56
        }
        return units > 40
      }
      const tooltipNode = (content, node, options = {}) =>
        h(
          antd.Tooltip,
          {
            ...(options.key ? { key: options.key } : {}),
            title: h('div', { class: 'bettermas-help-tooltip-content' }, content),
            placement: options.placement || 'top',
            arrow: true,
            autoAdjustOverflow: true,
            ...tooltipProps(),
            overlayClassName: [
              'bettermas-tooltip',
              options.single ? 'bettermas-tooltip--single' : '',
              options.className || '',
            ]
              .filter(Boolean)
              .join(' '),
          },
          { default: () => node }
        )

      const detailPopover = (content, node, options = {}) =>
        h(
          antd.Popover,
          {
            ...(options.key ? { key: options.key } : {}),
            content: h(
              'div',
              {
                class: ['bettermas-help-content', options.contentClass || '']
                  .filter(Boolean)
                  .join(' '),
              },
              content
            ),
            placement: options.placement || 'top',
            arrow: true,
            autoAdjustOverflow: true,
            trigger: prefersCoarsePointer() ? 'click' : ['hover', 'focus'],
            mouseEnterDelay: 0.35,
            mouseLeaveDelay: 0.1,
            overlayClassName: ['bettermas-help-popover', 'bettermas-detail-popover', options.className || '']
              .filter(Boolean)
              .join(' '),
          },
          { default: () => node }
        )
      const adaptiveTip = (content, node, options = {}) =>
        isLongTipText(content) ? detailPopover(content, node, options) : tooltipNode(content, node, options)

      const inlineHelp = (titleKey, contentKey) => {
        const raw = t(contentKey)
        const trigger = h(
          'span',
          {
            class: 'bettermas-help-trigger',
            role: 'button',
            tabindex: 0,
            'aria-label': `${t(titleKey)}：${raw}`,
            onKeydown: event => {
              if (event.key === 'Enter' || event.key === ' ') {
                event.preventDefault()
                event.currentTarget.click()
              }
            },
          },
          h(icons.QuestionCircleOutlined)
        )
        if (isLongTipText(raw)) {
          return h(
            antd.Popover,
            {
              title: t(titleKey),
              content: h('div', { class: 'bettermas-help-content' }, raw),
              trigger: 'click',
              placement: 'top',
              arrow: true,
              overlayClassName: 'bettermas-help-popover',
            },
            { default: () => trigger }
          )
        }
        return tooltipNode(raw, trigger, { className: 'bettermas-tooltip--help' })
      }

      const floatLabel = (textKey, helpTitleKey, helpContentKey, fieldId) =>
        h('label', { class: 'bettermas-float-label', for: fieldId }, [
          h('span', { class: 'bettermas-float-label-text' }, t(textKey)),
          helpTitleKey && helpContentKey ? inlineHelp(helpTitleKey, helpContentKey) : null,
        ])

      const headerActions = () =>
        h('div', { class: 'bettermas-header-actions' }, [
          dirty.value
            ? h(
                antd.Tag,
                { color: 'orange', bordered: false, class: 'bettermas-unsaved-tag' },
                { default: () => t('settings.unsaved') }
              )
            : null,
          optimisticSpinnerSlot(false),
          h(antd.Switch, {
            checked: form.enabled,
            disabled: saving.value || loading.value,
            'aria-label': t('settings.enable'),
            onChange: value => {
              form.enabled = value
            },
          }),
          tooltipNode(
            t(expanded.value ? 'settings.collapse' : 'settings.expand'),
            h(antd.Button, {
              size: 'small',
              class: 'bettermas-expand-button',
              icon: h(icons.DownOutlined, { class: 'bettermas-expand-icon' }),
              'aria-label': t(expanded.value ? 'settings.collapse' : 'settings.expand'),
              'aria-expanded': expanded.value,
              onClick: () => {
                expanded.value = !expanded.value
              },
            }),
            { single: true }
          ),
        ])

      const optimisticSpinnerSlot = pending =>
        h(
          'span',
          {
            class: ['bettermas-optimistic-spinner-slot', { 'is-visible': Boolean(pending) }],
            'aria-hidden': 'true',
          },
          [h('span', { class: 'bettermas-optimistic-spinner-ring' })]
        )

      const optimismErrorNode = (message, extraClass = '') =>
        message
          ? h(
              'span',
              {
                class: ['bettermas-optimistic-error', extraClass],
                role: 'status',
                'aria-live': 'polite',
              },
              message
            )
          : null

      const switchRow = (
        titleKey,
        helpContentKey,
        checked,
        onChange,
        disabled = false,
        optimistic = {},
        iconUrl = ''
      ) => {
        const pending = Boolean(optimistic?.pending)
        const error = String(optimistic?.error || '')
        return h(
          'div',
          {
            class: [
              'bettermas-switch-row',
              {
                'is-optimistic-pending': pending,
                'is-optimistic-error': Boolean(error),
              },
            ],
          },
          [
            h('div', { class: 'bettermas-switch-text' }, [
              h('span', { class: 'bettermas-switch-title' }, [
                iconUrl
                  ? h('img', {
                      class: 'bettermas-switch-icon',
                      src: iconUrl,
                      alt: '',
                      draggable: false,
                    })
                  : null,
                h('span', {}, t(titleKey)),
                helpContentKey ? inlineHelp(titleKey, helpContentKey) : null,
              ]),
              optimismErrorNode(error, 'bettermas-optimistic-error--row'),
            ]),
            optimisticSpinnerSlot(pending),
            h(antd.Switch, {
              checked,
              disabled: Boolean(disabled || pending),
              'aria-busy': pending ? 'true' : undefined,
              onChange,
            }),
          ]
        )
      }

      const runtimeNote = () => {
        if (runtimeConflict.value) {
          return h(antd.Alert, {
            type: 'warning',
            showIcon: true,
            class: 'bettermas-settings-alert',
            message: t('settings.runtime.conflict'),
            description: (runtimeHooks.value.errors || []).join('；'),
          })
        }
        return null
      }

      const COMMON_RESOLUTIONS = [
        { width: 1280, height: 720 },
        { width: 1600, height: 900 },
        { width: 1920, height: 1080 },
        { width: 2560, height: 1440 },
        { width: 3840, height: 2160 },
      ]

      const normalize = value => String(value || '').trim().toLowerCase()
      const configuredScript = value =>
        catalog.scripts.find(item => normalize(item.name) === normalize(value)) || null
      const presetByType = type =>
        catalog.presets.find(item => item.scriptType === type) || null
      const presetByName = value => {
        const key = normalize(value)
        if (!key) return null
        return (
          catalog.presets.find(item =>
            [item.script, ...(item.aliases || [])].some(
              name => normalize(name) === key
            )
          ) || null
        )
      }
      const presetForScript = value => {
        const configured = configuredScript(value)
        return (
          (configured && presetByType(configured.scriptType)) ||
          presetByName(value) ||
          (configured?.process ? presetForProcess(configured.process) : null) ||
          null
        )
      }
      const presetForProcess = value => {
        const key = normalize(value)
        if (!key) return null
        return (
          catalog.presets.find(item =>
            (item.processes || []).some(process => normalize(process) === key)
          ) || null
        )
      }
      const presetForRow = row =>
        presetForScript(row.script) || presetForProcess(row.process)
      const recommendedSize = row => {
        const preset = presetForRow(row)
        return {
          width: Number(preset?.width) || 1920,
          height: Number(preset?.height) || 1080,
        }
      }

      const resolutionOptions = row => {
        const recommended = recommendedSize(row)
        const options = COMMON_RESOLUTIONS.map(item => ({
          value: `${item.width}x${item.height}`,
          label: `${item.width}×${item.height}${
            item.width === recommended.width && item.height === recommended.height
              ? t('settings.resolution.recommended')
              : ''
          }`,
        }))
        const value = `${row.width}x${row.height}`
        if (
          row.width &&
          row.height &&
          !options.some(item => item.value === value)
        ) {
          options.unshift({
            value,
            label: `${row.width}×${row.height}${t('settings.resolution.custom')}`,
          })
        }
        return options
      }

      const RES_GAME_ICON_FILES = {
        '明日方舟：终末地': 'game-end.webp',
        '明日方舟': 'game-ak.webp',
        '崩坏：星穹铁道': 'game-sr.webp',
        '重返未来：1999': 'game-r1999.webp',
        '崩坏学园2': 'game-bh2.webp',
        '崩坏3': 'game-bh3.webp',
        '战双帕弥什': 'game-pgr.webp',
        '碧蓝航线': 'game-azurlane.webp',
        '无限暖暖': 'game-nikki.webp',
        '星塔旅人': 'game-xtlr.webp',
        '蔚蓝档案': 'game-ba.webp',
        '绝区零': 'game-zzz.webp',
        '原神': 'game-ys.webp',
        '异环': 'game-nte.webp',
        '鸣潮': 'game-ww.webp',
        '幻塔': 'game-tof.webp',
        '逆水寒': 'game-nxx.webp',
      }

      const RES_SCRIPT_ICON_FILES = {
        BetterGIConfig: 'script-bettergi.png',
        GeneralConfig: 'script-general.png',
        MAAConfig: 'script-maa.png',
        MaaEndConfig: 'script-maaend.png',
        OkNteConfig: 'script-oknte.png',
        BAAHConfig: 'script-baah.png',
        ZzzOdConfig: 'script-zzzod.png',
        WhimboxConfig: 'script-whimbox.png',
        OkwwConfig: 'script-okww.png',
        HSRConfig: 'script-hsr.png',
        SRCConfig: 'script-src.png',
        M9AConfig: 'script-m9a.png',
        MSSConfig: 'script-mss.png',
        MaaFWConfig: 'script-maafw.png',
      }

      const resIconUrl = file => (file ? pluginStaticAssetUrl(file) : '')
      const resGameIconUrlFor = game => {
        const key = String(game || '').trim()
        if (!key) return ''
        if (RES_GAME_ICON_FILES[key]) return resIconUrl(RES_GAME_ICON_FILES[key])
        const hit = Object.keys(RES_GAME_ICON_FILES).find(
          name => key.includes(name) || name.includes(key)
        )
        return hit ? resIconUrl(RES_GAME_ICON_FILES[hit]) : ''
      }
      const resScriptIconUrl = (scriptType, scriptName = '') => {
        const preset = scriptName ? presetForScript(scriptName) : null
        const type = String(preset?.scriptType || scriptType || '')
        if (RES_SCRIPT_ICON_FILES[type]) return resIconUrl(RES_SCRIPT_ICON_FILES[type])
        return ''
      }
      const resProcessIconUrl = (process, presetHint = null) => {
        const preset = presetHint || presetForProcess(process)
        if (preset) {
          const gameUrl = resGameIconUrlFor(preset.game)
          if (gameUrl) return gameUrl
          return resScriptIconUrl(preset.scriptType, preset.script)
        }
        const configured = catalog.scripts.find(
          item => item.process && normalize(item.process) === normalize(process)
        )
        if (configured) {
          const configuredPreset = presetForScript(configured.name)
          const gameUrl = resGameIconUrlFor(configuredPreset?.game || configured.game)
          if (gameUrl) return gameUrl
          return resScriptIconUrl(configured.scriptType, configured.name)
        }
        return ''
      }
      const resOptionIconNode = (iconUrl, kind = 'script') => {
        if (iconUrl) {
          return h('img', {
            class: 'bettermas-res-option-icon',
            src: iconUrl,
            alt: '',
            loading: 'lazy',
            draggable: false,
          })
        }
        const fallbackIcon =
          kind === 'process'
            ? icons.DesktopOutlined || icons.ContainerOutlined || '▣'
            : icons.CodeOutlined || icons.FileTextOutlined || '‹›'
        return h(
          'span',
          {
            class: 'bettermas-res-option-icon bettermas-res-option-icon--fallback',
            'aria-hidden': 'true',
          },
          h(fallbackIcon)
        )
      }
      const resOptionLabel = (text, iconUrl, kind = 'script') =>
        h('span', { class: 'bettermas-res-option' }, [
          resOptionIconNode(iconUrl, kind),
          h('span', { class: 'bettermas-res-option-text' }, text),
        ])

      const scriptOptions = row => {
        const result = []
        const seen = new Set()
        const add = (value, label, iconUrl, kind = 'script') => {
          const key = normalize(value)
          if (!key || seen.has(key)) return
          seen.add(key)
          result.push({ value, label: resOptionLabel(label, iconUrl, kind), title: label })
        }
        add('*', `* · ${t('settings.resolution.anyScript')}`, '', 'script')
        catalog.scripts.forEach(item =>
          add(
            item.name,
            `${item.name}${t('settings.resolution.configured')}${
              item.game ? ` · ${item.game}` : ''
            }`,
            resScriptIconUrl(item.scriptType, item.name),
            'script'
          )
        )
        catalog.presets.forEach(item =>
          add(
            item.script,
            `${item.script} · ${item.game}`,
            resScriptIconUrl(item.scriptType, item.script),
            'script'
          )
        )
        if (row?.script) {
          add(
            row.script,
            `${row.script}${t('settings.resolution.custom')}`,
            resScriptIconUrl('', row.script),
            'script'
          )
        }
        return result
      }

      const processOptions = row => {
        const result = []
        const seen = new Set()
        const add = (value, label, iconUrl, kind = 'process') => {
          const key = normalize(value)
          if (!key || seen.has(key)) return
          seen.add(key)
          result.push({ value, label: resOptionLabel(label, iconUrl, kind), title: label })
        }
        catalog.running.forEach(process =>
          add(
            process,
            `${process}${t('settings.resolution.running')}`,
            resProcessIconUrl(process),
            'process'
          )
        )
        const preset = presetForRow(row)
        ;(preset?.processes || []).forEach(process =>
          add(process, process, resProcessIconUrl(process, preset), 'process')
        )
        catalog.presets.forEach(item => {
          const gameUrl = resGameIconUrlFor(item.game)
          const iconUrl = gameUrl || resScriptIconUrl(item.scriptType, item.script)
          ;(item.processes || []).forEach(process =>
            add(process, `${process} · ${item.game}`, iconUrl, 'process')
          )
        })
        catalog.scripts.forEach(item => {
          if (item.process) {
            add(
              item.process,
              `${item.process}${t('settings.resolution.fromScript')}`,
              resProcessIconUrl(item.process),
              'process'
            )
          }
        })
        if (row?.process) {
          add(
            row.process,
            `${row.process}${t('settings.resolution.custom')}`,
            resProcessIconUrl(row.process),
            'process'
          )
        }
        return result
      }

      const applyScriptPreset = (row, value) => {
        const preset = presetForScript(value)
        if (!preset) return
        const configured = configuredScript(value)
        row.process =
          configured?.process || (preset.processes || [])[0] || ''
        row.width = Number(preset.width) || 1920
        row.height = Number(preset.height) || 1080
      }

      const applyProcessPreset = row => {
        const preset = presetForProcess(row.process)
        if (!preset) return
        const current = presetForScript(row.script)
        const sameProcess =
          current &&
          (current.processes || []).some(
            process => normalize(process) === normalize(row.process)
          )
        if (!sameProcess) row.script = preset.script
        const recommended = recommendedSize(row)
        row.width = recommended.width
        row.height = recommended.height
      }

      const importConfiguredScripts = () => {
        if (!catalog.scripts.length) {
          showVerifyToast('fail', t('settings.resolution.importNone'))
          return
        }
        let added = 0
        let synced = 0
        catalog.scripts.forEach(item => {
          const preset = presetByType(item.scriptType) || presetByName(item.name)
          const process = item.process || (preset?.processes || [])[0] || ''
          const existing = behavior.resolution.rules.find(
            row => normalize(row.script) === normalize(item.name)
          )
          if (existing) {
            if (!existing.process && process) {
              existing.process = process
              synced += 1
            }
            return
          }
          behavior.resolution.rules.push({
            _key: nextRuleKey(),
            script: item.name,
            process,
            width: Number(preset?.width) || 1920,
            height: Number(preset?.height) || 1080,
            mode: 'window',
          })
          added += 1
        })
        showVerifyToast(
          'ok',
          added
            ? t('settings.resolution.imported', { count: added })
            : t('settings.resolution.importSynced', { count: synced })
        )
      }

      const modeOptions = () => [
        { value: 'window', label: t('settings.resolution.mode.window') },
        { value: 'borderless', label: t('settings.resolution.mode.borderless') },
        { value: 'fullscreen', label: t('settings.resolution.mode.fullscreen') },
      ]

      const addResolutionRule = () => {
        behavior.resolution.rules.push({
          _key: nextRuleKey(),
          script: '',
          process: '',
          width: 1920,
          height: 1080,
          mode: 'window',
        })
      }

      const emptyIllustrationShapes = kind => {
        const line = {
          stroke: '#52648a',
          'stroke-width': 2.2,
          'stroke-linecap': 'round',
          'stroke-linejoin': 'round',
        }
        const softLine = {
          stroke: '#93a2bd',
          'stroke-width': 2,
          'stroke-linecap': 'round',
          'stroke-linejoin': 'round',
        }
        const fill = { fill: 'rgba(255, 255, 255, 0.62)' }
        const badge = (cx, cy) => [
          h('circle', { cx, cy, r: 7, fill: '#52648a' }),
          h('path', {
            d: `M${cx} ${cy - 3.5}v7M${cx - 3.5} ${cy}h7`,
            stroke: '#ffffff',
            'stroke-width': 2,
            'stroke-linecap': 'round',
          }),
        ]
        if (kind === 'rules') {
          return [
            h('rect', { x: 9, y: 14, width: 32, height: 22, rx: 5, ...fill, ...line }),
            h('path', { d: 'M19 42h12M25 36v6', ...line }),
            h('path', { d: 'M17 22h16M17 27h9', ...softLine }),
            ...badge(40, 37),
          ]
        }
        if (kind === 'qqbot') {
          return [
            h('path', {
              d: 'M10 12h32a6 6 0 0 1 6 6v15a6 6 0 0 1-6 6H24l-9 8v-8h-5a6 6 0 0 1-6-6V18a6 6 0 0 1 6-6Z',
              ...fill,
              ...line,
            }),
            h('circle', { cx: 18, cy: 25, r: 2.2, fill: '#52648a' }),
            h('circle', { cx: 27, cy: 25, r: 2.2, fill: '#52648a' }),
            h('circle', { cx: 36, cy: 25, r: 2.2, fill: '#93a2bd' }),
            ...badge(42, 39),
          ]
        }
        if (kind === 'materials') {
          return [
            h('path', { d: 'M10 22l18-8 18 8-18 8-18-8Z', ...fill, ...line }),
            h('path', { d: 'M10 22v13l18 8V30', ...fill, ...line }),
            h('path', { d: 'M46 22v13l-18 8', ...line }),
            h('path', { d: 'M20 18l18 8', ...softLine }),
            ...badge(42, 40),
          ]
        }
        if (kind === 'sources') {
          return [
            h('path', {
              d: 'M9 18a4 4 0 0 1 4-4h8l4 5h18a4 4 0 0 1 4 4v16a4 4 0 0 1-4 4H13a4 4 0 0 1-4-4V18Z',
              ...fill,
              ...line,
            }),
            h('path', { d: 'M18 29h13M18 35h8', ...softLine }),
            ...badge(40, 38),
          ]
        }
        if (kind === 'account') {
          return [
            h('circle', { cx: 27, cy: 20, r: 8, ...fill, ...line }),
            h('path', { d: 'M12 44c1.5-7.5 7.2-11 15-11s13.5 3.5 15 11', ...line }),
            ...badge(41, 39),
          ]
        }
        if (kind === 'filter') {
          return [
            h('path', {
              d: 'M10 16h34L31 31v10l-8 4V31L10 16Z',
              ...fill,
              ...line,
            }),
            h('circle', { cx: 40, cy: 38, r: 6.5, fill: '#52648a' }),
            h('path', {
              d: 'M37.5 35.5l5 5M42.5 35.5l-5 5',
              stroke: '#ffffff',
              'stroke-width': 1.8,
              'stroke-linecap': 'round',
            }),
          ]
        }

        return [
          h('rect', { x: 10, y: 14, width: 36, height: 30, rx: 6, ...fill, ...line }),
          h('path', { d: 'M10 23h36M20 10v8M36 10v8', ...line }),
          h('circle', { cx: 19, cy: 31, r: 2.2, fill: '#52648a' }),
          h('circle', { cx: 28, cy: 31, r: 2.2, fill: '#93a2bd' }),
          h('circle', { cx: 37, cy: 31, r: 2.2, fill: '#93a2bd' }),
          h('circle', { cx: 19, cy: 38, r: 2.2, fill: '#93a2bd' }),
          ...badge(40, 39),
        ]
      }

      const renderEmptyIllustration = kind =>
        h(
          'div',
          {
            class: ['bettermas-empty-illustration', `bettermas-empty-illustration--${kind}`],
            'aria-hidden': 'true',
          },
          [
            h(
              'svg',
              {
                viewBox: '0 0 56 56',
                fill: 'none',
                focusable: 'false',
                'aria-hidden': 'true',
              },
              emptyIllustrationShapes(kind)
            ),
          ]
        )

      const renderEmptyState = options => {
        const {
          kind = 'calendar',
          title = '',
          description = '',
          actionLabel = '',
          actionIcon = null,
          actionLoading = false,
          actionDisabled = false,
          onAction = null,
          secondaryLabel = '',
          secondaryIcon = null,
          secondaryDisabled = false,
          onSecondary = null,
          compact = false,
          className = '',
        } = options || {}
        const primaryAction =
          actionLabel && typeof onAction === 'function'
            ? h(
                antd.Button,
                {
                  type: 'primary',
                  class: 'bettermas-empty-action',
                  icon: actionIcon,
                  loading: actionLoading,
                  disabled: actionDisabled,
                  onClick: onAction,
                },
                { default: () => actionLabel }
              )
            : null
        const secondaryAction =
          secondaryLabel && typeof onSecondary === 'function'
            ? h(
                antd.Button,
                {
                  type: 'text',
                  class: 'bettermas-empty-secondary',
                  icon: secondaryIcon,
                  disabled: secondaryDisabled,
                  onClick: onSecondary,
                },
                { default: () => secondaryLabel }
              )
            : null
        return h(
          'div',
          {
            class: [
              'bettermas-empty-state',
              compact ? 'bettermas-empty-state--compact' : '',
              className,
            ]
              .filter(Boolean)
              .join(' '),
          },
          [
            renderEmptyIllustration(kind),
            h('div', { class: 'bettermas-empty-title' }, title),
            description ? h('p', { class: 'bettermas-empty-desc' }, description) : null,
            primaryAction || secondaryAction
              ? h(
                  'div',
                  { class: 'bettermas-empty-actions' },
                  [primaryAction, secondaryAction].filter(Boolean)
                )
              : null,
          ]
        )
      }

      const renderResolutionBody = () => {
        const pendingResolution =
          undoSnackbar.visible && undoSnackbar.kind === 'resolution' ? pendingUndoEntry : null
        let hiddenRuleIndex = -1
        if (pendingResolution) hiddenRuleIndex = findResolutionRuleIndex(pendingResolution)
        const visibleRules =
          hiddenRuleIndex >= 0
            ? behavior.resolution.rules.filter((_, index) => index !== hiddenRuleIndex)
            : behavior.resolution.rules.slice()
        const rows = visibleRules.map((row, index) =>
          h('div', { class: 'bettermas-rule-item', key: row._key ?? `rule-${index}` }, [
            h('div', { class: 'bettermas-rule-row' }, [
            h(antd.Select, {
              value: row.script || undefined,
              class: 'bettermas-rule-script',
              options: scriptOptions(row),
              placeholder: t('settings.resolution.scriptPlaceholder'),
              showSearch: false,
              spellcheck: false,
              getPopupContainer: resolvePopupContainer,
              onChange: value => {
                row.script = value || ''
                if (value) applyScriptPreset(row, value)
              },
            }),
            h(antd.Select, {
              value: row.process || undefined,
              class: 'bettermas-rule-process',
              options: processOptions(row),
              placeholder: t('settings.resolution.processPlaceholder'),
              showSearch: false,
              spellcheck: false,
              getPopupContainer: resolvePopupContainer,
              onChange: value => {
                row.process = value || ''
                if (value) applyProcessPreset(row)
              },
            }),
            h(antd.Select, {
              value: `${row.width}x${row.height}`,
              class: 'bettermas-rule-resolution',
              options: resolutionOptions(row),
              getPopupContainer: resolvePopupContainer,
              onChange: value => {
                const [width, height] = String(value).split('x').map(Number)
                row.width = width || 0
                row.height = height || 0
              },
            }),
            h(antd.Select, {
              value: row.mode,
              class: 'bettermas-rule-mode',
              options: modeOptions(),
              getPopupContainer: resolvePopupContainer,
              onChange: value => {
                row.mode = value
              },
            }),
            tooltipNode(
              t('settings.resolution.remove'),
              h(antd.Button, {
                type: 'text',
                danger: true,
                class: 'bettermas-rule-remove',
                icon: h(icons.DeleteOutlined),
                'aria-label': t('settings.resolution.remove'),
                onClick: () => requestDeleteResolutionRule(row),
              }),
              { single: true }
            ),
          ])
        ])
        )

        const empty = visibleRules.length
          ? null
          : renderEmptyState({
              kind: 'rules',
              title: t('settings.emptyState.resolutionTitle'),
              description: t('settings.emptyState.resolutionDesc'),
              actionLabel: t('settings.emptyState.resolutionAction'),
              actionIcon: h(icons.PlusOutlined),
              onAction: addResolutionRule,
              secondaryLabel: t('settings.resolution.importConfigured'),
              secondaryIcon: h(icons.ReloadOutlined),
              onSecondary: importConfiguredScripts,
            })

        const ruleErrors = Array.isArray(runtime.value?.config?.ruleErrors)
          ? runtime.value.config.ruleErrors.map(item => String(item || '')).filter(Boolean)
          : []
        const ruleErrorAlert = ruleErrors.length
          ? h(antd.Alert, {
              type: 'warning',
              showIcon: true,
              class: 'bettermas-rule-errors',
              message: t('settings.resolution.ruleErrorsTitle', {
                count: ruleErrors.length,
              }),
              description: h(
                'ul',
                { class: 'bettermas-rule-errors-list' },
                ruleErrors.map((message, index) => h('li', { key: index }, message))
              ),
            })
          : null

        const statusBanner = h('div', { class: 'bettermas-status-banner' }, [
          h('div', { class: 'bettermas-status-main' }, [
            h(
              ui.StatusChip,
              { tone: behavior.resolution.enabled ? 'success' : 'neutral' },
              {
                default: () =>
                  behavior.resolution.enabled
                    ? t('settings.enabled')
                    : t('settings.disabled'),
              }
            ),
            h(
              antd.Tag,
              { color: 'blue', bordered: false, class: 'bettermas-account-tag' },
              {
                default: () => [
                  h(icons.UnorderedListOutlined, { class: 'bettermas-account-tag-icon' }),
                  h('span', {}, t('settings.behavior.rulesCount', {
                    count: visibleRules.length,
                  })),
                ],
              }
            ),
          ]),
          h('div', { class: 'bettermas-status-actions' }, [
            h(
              antd.Tag,
              {
                color: behavior.resolution.restore ? 'green' : 'default',
                bordered: false,
                class: 'bettermas-account-tag',
              },
              {
                default: () => [
                  h(icons.UndoOutlined, { class: 'bettermas-account-tag-icon' }),
                  h('span', {}, behavior.resolution.restore
                    ? t('settings.behavior.restoreOn')
                    : t('settings.behavior.restoreOff')),
                ],
              }
            ),
          ]),
        ])

        const settingsPanel = h('div', { class: 'bettermas-form-panel' }, [
          switchRow(
            'settings.resolution.restore',
            'settings.resolution.restoreDesc',
            behavior.resolution.restore,
            optimisticBehaviorHandler('resolution', 'restore', value => {
              behavior.resolution.restore = value
            }),
            behaviorSwitchBusy('resolution'),
            {
              pending: behaviorSwitchPending('resolution', 'restore'),
              error: behaviorSwitchError('resolution', 'restore'),
            }
          ),
        ])

        return [
          statusBanner,
          settingsPanel,
          h('div', { class: 'bettermas-form-panel bettermas-rule-panel' }, [
            visibleRules.length
              ? h('div', { class: 'bettermas-rule-head' }, [
                  h('span', {}, t('settings.resolution.script')),
                  h('span', {}, t('settings.resolution.process')),
                  h(
                    'span',
                    { class: 'bettermas-rule-head-cell' },
                    [
                      h('span', {}, t('settings.resolution.size')),
                      inlineHelp('settings.resolution.size', 'settings.resolution.recommendedHint'),
                    ]
                  ),
                  h('span', {}, t('settings.resolution.modeLabel')),
                  h('span', {}),
                ])
              : null,
            h(
              TransitionGroup,
              {
                tag: 'div',
                class: [
                  'bettermas-rule-list',
                  { 'bettermas-rule-list--empty': !rows.length },
                ],
                onEnter: onRuleEnter,
                onAfterEnter: onRuleAfterEnter,
                onLeave: onRuleLeave,
                onAfterLeave: onRuleAfterLeave,
              },
              { default: () => rows }
            ),
            empty,
            visibleRules.length
              ? h('div', { class: 'bettermas-rule-toolbar' }, [
                  h(
                    antd.Button,
                    {
                      type: 'dashed',
                      size: 'small',
                      class: 'bettermas-rule-add',
                      icon: h(icons.PlusOutlined),
                      onClick: addResolutionRule,
                    },
                    { default: () => t('settings.resolution.add') }
                  ),
                  h(
                    antd.Button,
                    {
                      type: 'default',
                      size: 'small',
                      icon: h(icons.ReloadOutlined),
                      onClick: importConfiguredScripts,
                    },
                    { default: () => t('settings.resolution.importConfigured') }
                  ),
                ])
              : null,
            ruleErrorAlert,
          ]),
          runtimeNote(),
          h('div', { class: 'bettermas-action-bar bettermas-action-bar--end' }, [
            autoSaveStatus('resolution'),
          ]),
        ]
      }

      const renderImeBody = () => [
        h('div', { class: 'bettermas-status-banner' }, [
          h('div', { class: 'bettermas-status-main' }, [
            h(
              ui.StatusChip,
              { tone: behavior.ime.enabled && behavior.ime.lock ? 'success' : 'neutral' },
              {
                default: () =>
                  behavior.ime.enabled && behavior.ime.lock
                    ? t('settings.enabled')
                    : t('settings.disabled'),
              }
            ),
            h(
              antd.Tag,
              { color: 'blue', bordered: false, class: 'bettermas-account-tag' },
              {
                default: () => [
                  h(icons.GlobalOutlined, { class: 'bettermas-account-tag-icon' }),
                  h('span', {}, t('settings.ime.english')),
                ],
              }
            ),
          ]),
          h('div', { class: 'bettermas-status-actions' }, [
            h(
              antd.Tag,
              {
                color: behavior.ime.restore ? 'green' : 'default',
                bordered: false,
                class: 'bettermas-account-tag',
              },
              {
                default: () => [
                  h(icons.UndoOutlined, { class: 'bettermas-account-tag-icon' }),
                  h('span', {}, behavior.ime.restore
                    ? t('settings.behavior.restoreOn')
                    : t('settings.behavior.restoreOff')),
                ],
              }
            ),
          ]),
        ]),
        h('div', { class: 'bettermas-form-panel' }, [
          switchRow(
            'settings.ime.lock',
            'settings.ime.lockDesc',
            behavior.ime.lock,
            optimisticBehaviorHandler('ime', 'lock', value => {
              behavior.ime.lock = value
            }),
            behaviorSwitchBusy('ime'),
            {
              pending: behaviorSwitchPending('ime', 'lock'),
              error: behaviorSwitchError('ime', 'lock'),
            }
          ),
          switchRow(
            'settings.ime.restore',
            'settings.ime.restoreDesc',
            behavior.ime.restore,
            optimisticBehaviorHandler('ime', 'restore', value => {
              behavior.ime.restore = value
            }),
            behaviorSwitchBusy('ime'),
            {
              pending: behaviorSwitchPending('ime', 'restore'),
              error: behaviorSwitchError('ime', 'restore'),
            }
          ),
        ]),
        runtimeNote(),
        runtime.value?.lastInput?.originalLanguage
          ? h(
              'div',
              { class: 'bettermas-runtime-note' },
              t('settings.ime.last', {
                language: runtime.value.lastInput.originalLanguage,
                hkl: runtime.value.lastInput.originalHkl || '',
              })
            )
          : null,
        h('div', { class: 'bettermas-action-bar bettermas-action-bar--end' }, [
          autoSaveStatus('ime'),
        ]),
      ]

      const renderLogSummaryBody = () => {

        const hideLogData = logSummary.softDeleted || logSummary.clearing
        const data = hideLogData ? {} : logSummary.data || {}
        const materials = Array.isArray(data.materials) ? data.materials : []
        const rawMaterialGroups = Array.isArray(data.materialGroups) ? data.materialGroups : []
        const sources = Array.isArray(data.sources) ? data.sources : []
        const totalEntries = Number(data.totals?.entries) || 0
        const totalMaterials = Number(data.totals?.materials) || 0
        const canClear = totalEntries > 0 || Boolean(data.lastScanAt)
        const numberText = value => Number(value || 0).toLocaleString('en-US')
        const materialGroups = rawMaterialGroups.length
          ? rawMaterialGroups
              .map((group, index) => {
                const list = Array.isArray(group.materials) ? group.materials : []
                const software = group.software || ''
                return {
                  key: `${software || group.game || 'group'}-${index}`,
                  software,
                  game: group.game || LOG_SOFTWARE_GAME_LABELS[software] || software || t('settings.log.materials'),
                  materials: list,
                  materialCount: Number(group.materialCount) || list.length,
                  qty: Number(group.qty) || list.reduce((sum, item) => sum + (Number(item.qty) || 0), 0),
                }
              })
              .filter(group => group.materials.length)
          : (() => {

              const grouped = new Map()
              for (const material of materials) {
                const software = (Array.isArray(material.software) && material.software[0]) || 'other'
                let group = grouped.get(software)
                if (!group) {
                  group = {
                    key: software,
                    software,
                    game: LOG_SOFTWARE_GAME_LABELS[software] || software,
                    materials: [],
                    materialCount: 0,
                    qty: 0,
                  }
                  grouped.set(software, group)
                }
                group.materials.push(material)
                group.materialCount += 1
                group.qty += Number(material.qty) || 0
              }
              return Array.from(grouped.values())
            })()

        const statusBanner = h('div', { class: 'bettermas-status-banner' }, [
          h('div', { class: 'bettermas-status-main' }, [
            h(
              ui.StatusChip,
              { tone: behavior.log.enabled ? 'success' : 'neutral' },
              {
                default: () =>
                  behavior.log.enabled ? t('settings.enabled') : t('settings.disabled'),
              }
            ),
            h(
              antd.Tag,
              { color: 'blue', bordered: false, class: 'bettermas-account-tag' },
              {
                default: () => [
                  h(icons.FileTextOutlined, { class: 'bettermas-account-tag-icon' }),
                  h('span', {}, t('settings.log.entriesTag', {
                    entries: totalEntries,
                    materials: totalMaterials,
                  })),
                ],
              }
            ),
          ]),
          h('div', { class: 'bettermas-status-actions' }, [
            h(
              antd.Tag,
              {
                color: data.lastScanAt ? 'green' : 'default',
                bordered: false,
                class: 'bettermas-account-tag',
              },
              {
                default: () => [
                  h(icons.ClockCircleOutlined, { class: 'bettermas-account-tag-icon' }),
                  h('span', {}, data.lastScanAt
                    ? t('settings.log.lastScan', { time: formatLogTime(data.lastScanAt) })
                    : t('settings.log.neverScanned')),
                ],
              }
            ),
          ]),
        ])

        const renderMaterialCard = material =>
          h(
            'div',
            {
              class: 'bettermas-material-card',
              key: material.name,
            },
            [
              material.icon
                ? h('img', {
                    class: 'bettermas-material-icon',
                    src: material.icon,
                    alt: '',
                    loading: 'lazy',
                    draggable: false,
                  })
                : h(
                    'span',
                    { class: 'bettermas-material-icon bettermas-material-icon-fallback' },
                    String(material.name || '?').slice(0, 1)
                  ),
              h('div', { class: 'bettermas-material-text' }, [
                h('div', { class: 'bettermas-material-name' }, material.name),
                h('div', { class: 'bettermas-material-qty' }, `×${numberText(material.qty)}`),
                Array.isArray(material.scripts) && material.scripts.length
                  ? h('div', { class: 'bettermas-material-source' }, material.scripts.join(' · '))
                  : null,
              ]),
            ]
          )

        const materialActions = h(
          'div',
          { class: 'bettermas-action-bar bettermas-log-material-actions' },
          [
            h('div', { class: 'bettermas-form-footer-left' }, [
              h(
                antd.Button,
                {
                  type: 'text',
                  size: 'small',
                  danger: true,
                  class: 'bettermas-log-clear',
                  icon: h(icons.DeleteOutlined),
                  loading: logSummary.clearing,
                  disabled: logSummary.clearing || !canClear,
                  onClick: () => requestClearLogSummary(),
                },
                { default: () => t('settings.log.clear') }
              ),
            ]),
            h('div', { class: 'bettermas-status-actions' }, [
              h(
                antd.Button,
                {
                  type: 'default',
                  loading: logSummary.scanning,
                  disabled: logSummary.clearing || logSummary.softDeleted,
                  icon: h(icons.ReloadOutlined),
                  onClick: () => {
                    void scanLogSummary()
                  },
                },
                {
                  default: () =>
                    logSummary.scanning ? t('settings.log.scanning') : t('settings.log.scan'),
                }
              ),
              h(
                antd.Button,
                {
                  type: 'default',
                  loading: logSummary.notifying,
                  icon: h(icons.SendOutlined),
                  disabled: logSummary.scanning || logSummary.clearing || logSummary.softDeleted,
                  onClick: () => {
                    void notifyLogSummary()
                  },
                },
                {
                  default: () =>
                    logSummary.notifying ? t('settings.log.notifying') : t('settings.log.notify'),
                }
              ),
            ]),
          ]
        )

        const bothLogEmpty = !materialGroups.length && !sources.length
        const logScanDisabled = logSummary.clearing || logSummary.softDeleted
        const materialsEmptyState = renderEmptyState({
          kind: 'materials',
          className: 'bettermas-log-empty-state',
          title: t(
            bothLogEmpty
              ? 'settings.emptyState.logAllEmptyTitle'
              : 'settings.emptyState.logMaterialsTitle'
          ),
          description: t(
            bothLogEmpty
              ? 'settings.emptyState.logAllEmptyDesc'
              : 'settings.emptyState.logMaterialsDesc',
            { days: behavior.log.days }
          ),
          actionLabel: t('settings.log.scan'),
          actionIcon: h(icons.ReloadOutlined),
          actionLoading: logSummary.scanning,
          actionDisabled: logScanDisabled,
          onAction: () => {
            void scanLogSummary()
          },
        })
        const materialsPanel = h('div', { class: 'bettermas-form-panel bettermas-log-panel' }, [
          h('div', { class: 'bettermas-log-section-title' }, [
            h(icons.ContainerOutlined, { class: 'bettermas-log-section-icon' }),
            h('span', {}, t('settings.log.materials')),
          ]),
          materialGroups.length
            ? h(
                'div',
                { class: 'bettermas-material-groups' },
                materialGroups.map(group =>
                  h(
                    'div',
                    {
                      class: 'bettermas-material-group',
                      key: group.key,
                    },
                    [
                      h('div', { class: 'bettermas-material-group-head' }, [
                        h('span', { class: 'bettermas-material-group-title' }, group.game),
                        h(
                          'span',
                          { class: 'bettermas-material-group-meta' },
                          t('settings.log.groupMeta', {
                            materials: group.materialCount,
                            qty: numberText(group.qty),
                          })
                        ),
                      ]),
                      h(
                        'div',
                        { class: 'bettermas-material-grid' },
                        group.materials.map(renderMaterialCard)
                      ),
                    ]
                  )
                )
              )
            : materialsEmptyState,
          materialGroups.length ? materialActions : null,
        ])

        const sourcesPanel =
          bothLogEmpty
            ? null
            : h('div', { class: 'bettermas-form-panel bettermas-log-panel' }, [
                h('div', { class: 'bettermas-log-section-title' }, [
                  h(icons.FolderOpenOutlined, { class: 'bettermas-log-section-icon' }),
                  h('span', {}, t('settings.log.sources')),
                ]),
                sources.length
                  ? h(
                      'div',
                      { class: 'bettermas-log-sources' },
                      sources.map((source, index) => {
                        const sourceKey = `${source.name || 'source'}-${index}`
                        const sourceDirs = Array.isArray(source.dirs)
                          ? source.dirs.map(item => String(item || '').trim()).filter(Boolean)
                          : []
                        const sourceNode = h(
                          'div',
                          {
                            class: 'bettermas-log-source',
                            key: sourceDirs.length ? undefined : sourceKey,
                          },
                          [
                            h('div', { class: 'bettermas-log-source-head' }, [
                              h('span', { class: 'bettermas-log-source-name' }, source.name || ''),
                              h(
                                'span',
                                { class: 'bettermas-log-source-kind' },
                                source.configured
                                  ? t('settings.log.sourceConfigured')
                                  : t('settings.log.sourceAuto')
                              ),
                            ]),
                            h('div', { class: 'bettermas-log-source-meta' }, source.found
                              ? t('settings.log.sourceFiles', {
                                  files: Number(source.files) || 0,
                                  entries: Number(source.entries) || 0,
                                })
                              : t('settings.log.sourceNoFiles')),
                          ]
                        )
                        return sourceDirs.length
                          ? adaptiveTip(sourceDirs.join('\n'), sourceNode, { key: sourceKey })
                          : sourceNode
                      })
                    )
                  : renderEmptyState({
                      kind: 'sources',
                      compact: true,
                      className: 'bettermas-log-empty-state',
                      title: t('settings.emptyState.logSourcesTitle'),
                      description: t('settings.emptyState.logSourcesDesc'),
                      actionLabel: t('settings.emptyState.logRescan'),
                      actionIcon: h(icons.ReloadOutlined),
                      actionLoading: logSummary.scanning,
                      actionDisabled: logScanDisabled,
                      onAction: () => {
                        void scanLogSummary()
                      },
                    }),
              ])

        const settingsPanel = h('div', { class: 'bettermas-form-panel' }, [
          switchRow(
            'settings.log.auto',
            'settings.log.autoDesc',
            behavior.log.autoAfterTask,
            optimisticBehaviorHandler('log', 'autoAfterTask', value => {
              behavior.log.autoAfterTask = value
            }),
            behaviorSwitchBusy('log'),
            {
              pending: behaviorSwitchPending('log', 'autoAfterTask'),
              error: behaviorSwitchError('log', 'autoAfterTask'),
            }
          ),
          switchRow(
            'settings.log.attach',
            'settings.log.attachDesc',
            behavior.log.attachToNotification,
            optimisticBehaviorHandler('log', 'attachToNotification', value => {
              behavior.log.attachToNotification = value
            }),
            behaviorSwitchBusy('log'),
            {
              pending: behaviorSwitchPending('log', 'attachToNotification'),
              error: behaviorSwitchError('log', 'attachToNotification'),
            }
          ),
          h('div', { class: 'bettermas-switch-row' }, [
            h('div', { class: 'bettermas-switch-text' }, [
              h('span', { class: 'bettermas-switch-title' }, [
                h('span', {}, t('settings.log.days')),
                inlineHelp('settings.log.days', 'settings.log.daysDesc'),
              ]),
            ]),
            h(antd.Select, {
              value: behavior.log.days,
              class: 'bettermas-log-days-select',
              options: LOG_DAYS_OPTIONS.map(days => ({
                value: days,
                label: t('settings.log.daysValue', { days }),
              })),
              getPopupContainer: resolvePopupContainer,
              onChange: value => {
                behavior.log.days = Number(value) || 7
              },
            }),
          ]),
        ])

        const actionBar = h('div', { class: 'bettermas-action-bar bettermas-action-bar--end' }, [
          autoSaveStatus('log'),
        ])

        return [
          statusBanner,
          settingsPanel,
          materialsPanel,
          sourcesPanel,
          runtimeNote(),
          actionBar,
        ]
      }

      const renderQQBotBody = () => {

        if (qqBot.loaded && qqBot.supported && (!qqBot.hostEnabled || !qqBot.hostBound)) {
          const errorNode = qqBot.lastError
            ? h(antd.Alert, {
                type: 'warning',
                showIcon: true,
                class: 'bettermas-qqbot-alert',
                message: qqBot.lastError,
              })
            : null
          return [
            h('div', { class: 'bettermas-qqbot bettermas-qqbot-unconfigured' }, [
              renderEmptyState({
                kind: 'qqbot',
                title: t('settings.qqbot.emptyTitle'),
                description: t('settings.qqbot.emptyDesc'),
                actionLabel: t('settings.qqbot.emptyAction'),
                actionIcon: h(icons.SettingOutlined),
                onAction: openHostNotifySettings,
                secondaryLabel: t('settings.qqbot.refresh'),
                secondaryIcon: h(icons.ReloadOutlined),
                secondaryDisabled: qqBot.loading,
                onSecondary: () => void loadQQBotStatus(true),
              }),
              errorNode,
            ]),
          ]
        }
        const stateKey = !qqBot.enabled
          ? 'disabled'
          : !qqBot.supported
            ? 'unsupported'
            : !qqBot.hostEnabled
              ? 'hostOff'
              : !qqBot.hostBound
                ? 'unbound'
                : qqBot.hooked && qqBot.gatewayOnline
                  ? 'ready'
                  : qqBot.gatewayOnline
                    ? 'waiting'
                    : 'connecting'
        const stateTone =
          stateKey === 'ready'
            ? 'success'
            : stateKey === 'unsupported'
              ? 'error'
              : stateKey === 'connecting' || stateKey === 'waiting'
                ? 'processing'
                : 'neutral'
        const adminDisplay = qqBot.adminName || qqBot.adminMasked || '—'
        const panelStateKeys = ['disabled', 'unsupported', 'waiting', 'pending', 'syncing', 'ready', 'error']
        const panelStateKey = panelStateKeys.includes(qqBot.panelState) ? qqBot.panelState : 'pending'
        const panelTagColor =
          panelStateKey === 'ready'
            ? 'green'
            : panelStateKey === 'error'
              ? 'red'
              : panelStateKey === 'waiting' || panelStateKey === 'pending' || panelStateKey === 'syncing'
                ? 'blue'
                : null

        const statusBanner = h('div', { class: 'bettermas-status-banner' }, [
          h('div', { class: 'bettermas-status-main' }, [
            h(ui.StatusChip, { tone: stateTone }, {
              default: () => t(`settings.qqbot.state.${stateKey}`),
            }),
            qqBot.hostBound
              ? h(
                  antd.Tag,
                  { color: 'blue', bordered: false, class: 'bettermas-account-tag' },
                  {
                    default: () => [
                      h(icons.UserOutlined, { class: 'bettermas-account-tag-icon' }),
                      h('span', {}, t('settings.qqbot.adminTag', { admin: adminDisplay })),
                    ],
                  }
                )
              : null,
            qqBot.enabled && qqBot.hostEnabled && qqBot.hostBound
              ? h(
                  antd.Tag,
                  {
                    color: panelTagColor || undefined,
                    bordered: false,
                    class: 'bettermas-account-tag',
                  },
                  {
                    default: () =>
                      `${t('settings.qqbot.panelLabel')}：${t(`settings.qqbot.panel.${panelStateKey}`)}`,
                  }
                )
              : null,
          ]),
          h('div', { class: 'bettermas-status-actions' }, [
            h(
              antd.Button,
              {
                size: 'small',
                icon: h(icons.ReloadOutlined),
                loading: qqBot.loading,
                disabled: qqBot.saving,
                onClick: () => void loadQQBotStatus(true),
              },
              { default: () => t('settings.qqbot.refresh') }
            ),
          ]),
        ])

        const hostHintNode =
          stateKey === 'hostOff' || stateKey === 'unbound'
            ? h(antd.Alert, {
                type: 'info',
                showIcon: true,
                class: 'bettermas-qqbot-alert',
                message: t('settings.qqbot.hostHint'),
              })
            : null
        const errorNode = qqBot.lastError
          ? h(antd.Alert, {
              type: 'warning',
              showIcon: true,
              class: 'bettermas-qqbot-alert',
              message: qqBot.lastError,
            })
          : null
        const panelErrorNode = qqBot.panelError
          ? h(antd.Alert, {
              type: 'warning',
              showIcon: true,
              class: 'bettermas-qqbot-alert',
              message: t('settings.qqbot.panelError', { error: qqBot.panelError }),
            })
          : null

        const permissionRows = QQ_BOT_PERMISSIONS.map(item => {
          const checked = Boolean(qqBot[item.field])
          const titleKey = `settings.qqbot.perm.${item.field}.title`
          const descKey = `settings.qqbot.perm.${item.field}.desc`
          const titleText = t(titleKey)
          return h(
            'div',
            {
              class: [
                'bettermas-switch-row',
                {
                  'is-enabled': checked,
                  'is-high-risk': item.field === 'highRisk',
                },
              ],
              key: item.field,
            },
            [
              h('div', { class: 'bettermas-switch-text' }, [
                h('span', { class: 'bettermas-switch-title' }, [
                  h('span', {}, titleText),
                  inlineHelp(titleKey, descKey),
                ]),
              ]),
              h(antd.Switch, {
                checked,
                disabled: qqBot.saving,
                'aria-label': titleText,
                onChange: value => handleQQBotPermissionToggle(item.field, value),
              }),
            ]
          )
        })
        const permissionPanel = h(
          'div',
          { class: 'bettermas-form-panel bettermas-qqbot-permissions' },
          permissionRows
        )

        return [
          statusBanner,
          h('div', { class: 'bettermas-qqbot' }, [
            hostHintNode,
            errorNode,
            panelErrorNode,
            permissionPanel,
          ]),
        ]
      }

      const renderRecorderBody = () => {
        const enabled = behavior.recorder.enabled
        const state = recorderRuntime.state
        const stateTone = !enabled
          ? 'neutral'
          : state === 'error'
            ? 'error'
            : state === 'running'
              ? 'success'
              : state === 'starting'
                ? 'processing'
                : 'neutral'
        const stateText = !enabled
          ? t('settings.disabled')
          : state === 'error'
            ? t('settings.recorder.status.error')
            : state === 'running'
              ? t('settings.recorder.status.running')
              : state === 'starting'
                ? t('settings.recorder.status.starting')
                : state === 'standby'
                  ? t('settings.recorder.status.standby')
                  : t('settings.recorder.status.waiting')
        const resolutionLabel = t(
          `settings.recorder.resolution.${RECORDER_RESOLUTIONS.includes(behavior.recorder.resolution) ? behavior.recorder.resolution : 'original'}`
        )
        const profileLabel = t('settings.recorder.profileTag', {
          resolution: resolutionLabel,
          fps: normalizeFps(behavior.recorder.fps),
        })
        const messageText = recorderMessageText()
        const lastPath = String(recorderRuntime.lastPath || '')
        const fileName = lastPath.split(/[\\/]/).filter(Boolean).pop() || lastPath
        const lastSnapshotPath = String(recorderRuntime.lastSnapshotPath || '')
        const snapshotName =
          lastSnapshotPath.split(/[\\/]/).filter(Boolean).pop() || lastSnapshotPath
        const bufferSeconds = normalizeBufferSeconds(behavior.recorder.bufferSeconds)
        const bufferMinutes = Math.round(bufferSeconds / 60)
        const recorderResolutionKey = RECORDER_RESOLUTIONS.includes(behavior.recorder.resolution)
          ? behavior.recorder.resolution
          : 'original'
        const bufferEstimateText = t('settings.recorder.buffer.estimate', {
          minutes: bufferMinutes,
          size: formatRecorderSize(
            estimateRecorderBufferBytes(
              bufferSeconds,
              recorderResolutionKey,
              normalizeFps(behavior.recorder.fps)
            )
          ),
          resolution: resolutionLabel,
          fps: normalizeFps(behavior.recorder.fps),
        })
        const busy = behaviorSaving.recorder || behaviorSwitchBusy('recorder')

        const statusBanner = h('div', { class: 'bettermas-status-banner' }, [
          h('div', { class: 'bettermas-status-main' }, [
            h(ui.StatusChip, { tone: stateTone }, { default: () => stateText }),
            h(
              antd.Tag,
              { color: 'blue', bordered: false, class: 'bettermas-account-tag' },
              {
                default: () => [
                  h(icons.DesktopOutlined, { class: 'bettermas-account-tag-icon' }),
                  h('span', {}, profileLabel),
                ],
              }
            ),
          ]),
          h('div', { class: 'bettermas-status-actions' }, [
            h(
              antd.Tag,
              {
                color: recorderRuntime.lastFailed ? 'red' : state === 'running' ? 'green' : 'default',
                bordered: false,
                class: 'bettermas-account-tag',
              },
              {
                default: () => [
                  h(icons.ClockCircleOutlined, { class: 'bettermas-account-tag-icon' }),
                  h(
                    'span',
                    {},
                    t('settings.recorder.bufferTag', {
                      minutes: bufferMinutes,
                    })
                  ),
                ],
              }
            ),
          ]),
        ])

        const optionsPanel = h('div', { class: 'bettermas-form-panel bettermas-recorder-options' }, [
          switchRow(
            'settings.recorder.showCursor.title',
            'settings.recorder.showCursor.help',
            behavior.recorder.showCursor,
            optimisticBehaviorHandler('recorder', 'showCursor', value => {
              behavior.recorder.showCursor = value
            }),
            behaviorSwitchBusy('recorder'),
            {
              pending: behaviorSwitchPending('recorder', 'showCursor'),
              error: behaviorSwitchError('recorder', 'showCursor'),
            }
          ),
          switchRow(
            'settings.recorder.systemAudio.title',
            'settings.recorder.systemAudio.help',
            behavior.recorder.recordSystemAudio,
            optimisticBehaviorHandler('recorder', 'recordSystemAudio', value => {
              behavior.recorder.recordSystemAudio = value
            }),
            behaviorSwitchBusy('recorder'),
            {
              pending: behaviorSwitchPending('recorder', 'recordSystemAudio'),
              error: behaviorSwitchError('recorder', 'recordSystemAudio'),
            }
          ),
          switchRow(
            'settings.recorder.hardware.title',
            'settings.recorder.hardware.help',
            behavior.recorder.hardwareEncoding,
            optimisticBehaviorHandler('recorder', 'hardwareEncoding', value => {
              behavior.recorder.hardwareEncoding = value
            }),
            behaviorSwitchBusy('recorder'),
            {
              pending: behaviorSwitchPending('recorder', 'hardwareEncoding'),
              error: behaviorSwitchError('recorder', 'hardwareEncoding'),
            }
          ),
          switchRow(
            'settings.recorder.autoSnapshot.title',
            'settings.recorder.autoSnapshot.help',
            behavior.recorder.autoSnapshotOnLogError,
            optimisticBehaviorHandler('recorder', 'autoSnapshotOnLogError', value => {
              behavior.recorder.autoSnapshotOnLogError = value
            }),
            behaviorSwitchBusy('recorder'),
            {
              pending: behaviorSwitchPending('recorder', 'autoSnapshotOnLogError'),
              error: behaviorSwitchError('recorder', 'autoSnapshotOnLogError'),
            }
          ),
          switchRow(
            'settings.recorder.attach.title',
            'settings.recorder.attach.help',
            behavior.recorder.attachToNotification,
            optimisticBehaviorHandler('recorder', 'attachToNotification', value => {
              behavior.recorder.attachToNotification = value
            }),
            behaviorSwitchBusy('recorder'),
            {
              pending: behaviorSwitchPending('recorder', 'attachToNotification'),
              error: behaviorSwitchError('recorder', 'attachToNotification'),
            }
          ),
        ])

        const numberOptions = (presets, current, unitKey) =>
          Array.from(new Set([...presets, Number(current) || 0]))
            .filter(value => Number.isFinite(value) && value > 0)
            .sort((a, b) => a - b)
            .map(seconds => ({
              value: seconds,
              label: t(unitKey, { seconds }),
            }))

        const selectControl = (value, options, onChange) =>
          h(antd.Select, {
            value,
            options,
            style: { width: '100%' },
            getPopupContainer: resolvePopupContainer,
            onChange,
          })

        const fieldNode = (labelKey, helpKey, control, extraClass = '') =>
          h('div', { class: ['bettermas-field', extraClass] }, [
            h('label', { class: 'bettermas-field-label' }, [
              h('span', {}, t(labelKey)),
              helpKey ? inlineHelp(labelKey, helpKey) : null,
            ]),
            h('div', { class: 'bettermas-field-control' }, [control]),
          ])

        const cleanMode = RECORDER_CLEAN_MODES.includes(behavior.recorder.autoCleanMode)
          ? behavior.recorder.autoCleanMode
          : 'off'
        const captureMode = RECORDER_CAPTURE_MODES.includes(behavior.recorder.captureMode)
          ? behavior.recorder.captureMode
          : 'fullscreen'
        const configuredCleanDays = recorderCleanDays()
        const cleanDays = Math.max(
          1,
          Math.min(30, Math.round(Number(behavior.log.days) || Number(recorderRuntime.cleanupDays) || 7))
        )
        const cleanRetentionOptions = [
          {
            value: 0,
            label: t('settings.recorder.cleanDaysValue', { days: cleanDays }),
          },
          ...Array.from(new Set([...LOG_DAYS_OPTIONS, configuredCleanDays]))
            .filter(days => days > 0)
            .sort((a, b) => a - b)
            .map(days => ({
              value: days,
              label: t('settings.recorder.cleanDaysOption', { days }),
            })),
        ]
        const cleanConditionField =
          cleanMode === 'size'
            ? fieldNode(
                'settings.recorder.cleanSize.title',
                'settings.recorder.cleanSize.help',
                h(antd.Input, {
                  value:
                    behavior.recorder.autoCleanSizeGB === 0 ||
                    behavior.recorder.autoCleanSizeGB === ''
                      ? ''
                      : behavior.recorder.autoCleanSizeGB,
                  type: 'number',
                  min: 0.1,
                  max: 500,
                  step: 0.5,
                  suffix: 'GB',
                  onChange: event => {
                    const raw = String(event?.target?.value ?? '').trim()
                    behavior.recorder.autoCleanSizeGB = raw === '' ? 0 : Number(raw)
                  },
                })
              )
            : cleanMode === 'time'
              ? fieldNode(
                  'settings.recorder.cleanRetention.title',
                  'settings.recorder.cleanRetention.help',
                  selectControl(configuredCleanDays, cleanRetentionOptions, value => {
                    const days = Math.round(Number(value) || 0)
                    behavior.recorder.autoCleanDays = Math.max(0, Math.min(30, days))
                  })
                )
              : fieldNode(
                  'settings.recorder.cleanCondition.title',
                  'settings.recorder.cleanCondition.help',
                  h(antd.Input, {
                    value: t('settings.recorder.cleanDisabled'),
                    disabled: true,
                  })
                )

        const settingsPanel = h('div', { class: 'bettermas-form-panel' }, [
          h('div', { class: 'bettermas-log-section-title' }, [
            h(icons.DesktopOutlined, { class: 'bettermas-log-section-icon' }),
            h('span', {}, t('settings.recorder.section.record')),
          ]),
          h('div', { class: 'bettermas-fields bettermas-recorder-fields' }, [
            fieldNode(
              'settings.recorder.resolution.title',
              'settings.recorder.resolution.help',
              selectControl(
                behavior.recorder.resolution,
                RECORDER_RESOLUTIONS.map(value => ({
                  value,
                  label: t(`settings.recorder.resolution.${value}`),
                })),
                value => {
                  behavior.recorder.resolution = String(value || 'original')
                }
              )
            ),
            fieldNode(
              'settings.recorder.fps.title',
              'settings.recorder.fps.help',
              selectControl(
                normalizeFps(behavior.recorder.fps),
                RECORDER_FPS_OPTIONS.map(fps => ({
                  value: fps,
                  label: t('settings.recorder.fpsValue', { fps }),
                })),
                value => {
                  behavior.recorder.fps = normalizeFps(value)
                }
              )
            ),
            fieldNode(
              'settings.recorder.buffer.title',
              'settings.recorder.buffer.help',
              selectControl(
                bufferSeconds,
                RECORDER_BUFFER_OPTIONS.map(seconds => ({
                  value: seconds,
                  label: t('settings.recorder.minutesValue', { minutes: Math.round(seconds / 60) }),
                })),
                value => {
                  const seconds = normalizeBufferSeconds(value)
                  behavior.recorder.bufferSeconds = seconds
                  if (Number(behavior.recorder.segmentSeconds) > seconds) {
                    behavior.recorder.segmentSeconds = seconds
                  }
                }
              )
            ),
            h(
              'div',
              { class: ['bettermas-recorder-buffer-hint', 'bettermas-field--wide'] },
              bufferEstimateText
            ),
            fieldNode(
              'settings.recorder.segment.title',
              'settings.recorder.segment.help',
              selectControl(
                behavior.recorder.segmentSeconds,
                numberOptions(
                  RECORDER_SEGMENT_OPTIONS,
                  behavior.recorder.segmentSeconds,
                  'settings.recorder.secondsValue'
                ).filter(option => option.value <= bufferSeconds),
                value => {
                  behavior.recorder.segmentSeconds = Number(value) || 8
                }
              )
            ),
            fieldNode(
              'settings.recorder.clean.title',
              'settings.recorder.clean.help',
              selectControl(
                cleanMode,
                RECORDER_CLEAN_MODES.map(value => ({
                  value,
                  label: t(`settings.recorder.clean.mode.${value}`),
                })),
                value => {
                  behavior.recorder.autoCleanMode = RECORDER_CLEAN_MODES.includes(value)
                    ? String(value)
                    : 'off'
                }
              )
            ),
            cleanConditionField,
            fieldNode(
              'settings.recorder.captureMode.title',
              'settings.recorder.captureMode.help',
              selectControl(
                captureMode,
                RECORDER_CAPTURE_MODES.map(value => ({
                  value,
                  label: t(`settings.recorder.captureMode.${value}`),
                })),
                value => {
                  behavior.recorder.captureMode = RECORDER_CAPTURE_MODES.includes(value)
                    ? String(value)
                    : 'fullscreen'
                }
              )
            ),
            fieldNode(
              'settings.recorder.saveDir.title',
              'settings.recorder.saveDir.help',
              h('div', { class: 'bettermas-recorder-path-row' }, [
                h(antd.Input, {
                  value: behavior.recorder.saveDir,
                  placeholder: recorderRuntime.effectiveSaveDir
                    ? t('settings.recorder.effectiveDir', {
                        path: recorderRuntime.effectiveSaveDir,
                      })
                    : t('settings.recorder.saveDirPlaceholder'),
                  title: recorderRuntime.effectiveSaveDir
                    ? t('settings.recorder.effectiveDir', {
                        path: recorderRuntime.effectiveSaveDir,
                      })
                    : undefined,
                  allowClear: true,
                  autocomplete: 'off',
                  onChange: event => {
                    behavior.recorder.saveDir = String(event?.target?.value ?? '')
                  },
                }),
                h(
                  antd.Button,
                  {
                    icon: h(icons.FolderOutlined),
                    loading: recorderRuntime.pickingDir,
                    disabled: busy || recorderRuntime.testing || recorderRuntime.savingReplay,
                    onClick: () => {
                      void pickRecorderDir()
                    },
                  },
                  { default: () => t('settings.recorder.chooseDir') }
                ),
              ]),
              'bettermas-field--path'
            ),
            recorderRuntime.saveDirError
              ? h(
                  'div',
                  {
                    class: [
                      'bettermas-recorder-path-hint',
                      'bettermas-field--wide',
                      'is-error',
                    ],
                  },
                  recorderRuntime.saveDirError
                )
              : null,
          ]),
        ])

        const actionBar = h('div', { class: 'bettermas-action-bar bettermas-recorder-action-bar' }, [
          h('div', { class: 'bettermas-recorder-result' }, [
            h(
              'span',
              {
                class: [
                  'bettermas-recorder-message',
                  { 'is-error': recorderRuntime.lastFailed },
                ],
                role: 'status',
                'aria-live': 'polite',
              },
              messageText
            ),
            lastPath
              ? tooltipNode(
                  lastPath,
                  h('span', { class: 'bettermas-recorder-file' }, fileName),
                  { single: true }
                )
              : null,
            lastSnapshotPath
              ? tooltipNode(
                  lastSnapshotPath,
                  h(
                    'span',
                    { class: 'bettermas-recorder-file' },
                    t('settings.recorder.lastSnapshot', { name: snapshotName })
                  ),
                  { single: true }
                )
              : null,
          ]),
          h('div', { class: 'bettermas-status-actions bettermas-recorder-buttons' }, [
            h(
              antd.Button,
              {
                icon: h(icons.FolderOpenOutlined),
                disabled: busy || recorderRuntime.testing || recorderRuntime.savingReplay,
                onClick: () => {
                  void openRecorderLocation()
                },
              },
              { default: () => t('settings.recorder.openLocation') }
            ),
            h(
              antd.Button,
              {
                type: 'primary',
                icon: h(icons.DesktopOutlined),
                loading: recorderRuntime.testing || behaviorSaving.recorder,
                disabled: busy || recorderRuntime.savingReplay,
                onClick: () => {
                  void testRecorder()
                },
              },
              {
                default: () =>
                  recorderRuntime.testing
                    ? t('settings.recorder.testing')
                    : t('settings.recorder.test'),
              }
            ),
          ]),
        ])

        return [
          statusBanner,
          optionsPanel,
          settingsPanel,
          actionBar,
          runtimeNote(),
          h('div', { class: 'bettermas-action-bar bettermas-action-bar--end' }, [
            autoSaveStatus('recorder'),
          ]),
        ]
      }

      const renderActivityBody = () => {
        if (!activity.loaded) {
          if (activity.error) {
            return [
              h(antd.Alert, {
                type: 'error',
                showIcon: true,
                class: 'bettermas-settings-alert',
                message: activity.error,
              }, {
                action: () =>
                  h(
                    antd.Button,
                    { size: 'small', onClick: () => void loadActivity() },
                    { default: () => t('settings.retry') }
                  ),
              }),
            ]
          }
          return [
            h('div', { class: 'bettermas-log-empty bettermas-activity-loading' }, [
              h(antd.Spin, { size: 'small' }),
              h('span', {}, t('settings.activity.loading')),
            ]),
          ]
        }

        const CAL_DAY_MS = 24 * 60 * 60 * 1000
        const CAL_GAME_KEYS = ['ys', 'sr', 'zzz', 'ww', 'ak', 'end', 'nte', 'xtlr', 'ba', 'nikki', 'r1999', 'azurlane']
        const CAL_GAME_ICON_FILES = {
          ys: 'game-ys.webp',
          sr: 'game-sr.webp',
          zzz: 'game-zzz.webp',
          ww: 'game-ww.webp',
          ak: 'game-ak.webp',
          end: 'game-end.webp',
          nte: 'game-nte.webp',
          xtlr: 'game-xtlr.webp',
          ba: 'game-ba.webp',
          nikki: 'game-nikki.webp',
          r1999: 'game-r1999.webp',
          azurlane: 'game-azurlane.webp',
        }
        const calGameKey = code => {
          const key = String(code || '').toLowerCase()
          return CAL_GAME_KEYS.includes(key) ? key : 'default'
        }
        const calAssetUrl = file => {
          if (!file) return ''
          if (PLUGIN_SCRIPT_URL) {
            try {
              const scriptUrl = new URL(
                PLUGIN_SCRIPT_URL,
                typeof window !== 'undefined' ? window.location.href : undefined
              )
              const basePath = scriptUrl.pathname.slice(0, scriptUrl.pathname.lastIndexOf('/'))
              return `${scriptUrl.origin}${basePath}/assets/${file}`
            } catch {

            }
          }
          const mount = panel.mount || {}
          if (!mount.pluginName || !mount.revision) return ''
          const origin =
            typeof window !== 'undefined' &&
            window.location &&
            /^https?:$/.test(window.location.protocol)
              ? window.location.origin
              : 'http://127.0.0.1:36163'
          return `${origin}/api/plugin/${encodeURIComponent(mount.pluginName)}/ui/${encodeURIComponent(
            mount.revision
          )}/assets/${file}`
        }
        const calGameIconUrl = gameKey => calAssetUrl(CAL_GAME_ICON_FILES[gameKey] || '')

        const summary = activity.summary || {}
        const sync = activity.sync || {}
        const hasSync = Boolean(sync.lastAt)
        const syncTone = !hasSync ? 'neutral' : sync.ok ? 'success' : 'warning'
        const syncChipText = !hasSync
          ? t('settings.activity.neverSynced')
          : sync.ok
            ? t('settings.activity.syncOk')
            : t('settings.activity.syncError')
        const syncDetailBase = hasSync
          ? `${t('settings.activity.lastSyncAt', { time: formatActivityShort(sync.lastAt) })}${sync.message ? ` · ${sync.message}` : ''}`
          : t('settings.activity.statusEmpty')
        const syncDetail = activity.syncCached
          ? `${syncDetailBase} · ${t('settings.activity.syncCachedTag', { minutes: activity.syncCooldownMinutes || 30 })}`
          : syncDetailBase

        const toggleGame = value => {
          if (activity.syncing) return
          if (activity.games.includes(value)) {
            activity.games = activity.games.filter(item => item !== value)
          } else {
            activity.games = [...activity.games, value]
          }
        }
        const gamesExpanded = Boolean(activityView.gamesExpanded)
        const selectedGameOptions = activity.gameOptions.filter(option =>
          activity.games.includes(String(option?.value || ''))
        )
        const compactGameIcons = selectedGameOptions
          .map(option => calGameIconUrl(calGameKey(String(option?.value || ''))))
          .filter(Boolean)
        const selectedGameNames = selectedGameOptions
          .map(option => String(option?.label || option?.value || ''))
          .filter(Boolean)
          .join('、')
        const gamePickerCompact = h(
          'div',
          { class: 'bettermas-activity-game-picker-compact' },
          [
            compactGameIcons.length
              ? adaptiveTip(
                  selectedGameNames,
                  h(
                    'span',
                    {
                      class: 'bettermas-activity-game-picker-icons',
                      tabindex: 0,
                      'aria-label': selectedGameNames,
                    },
                    compactGameIcons.map((url, index) =>
                      h('img', {
                        key: `${url}-${index}`,
                        class: 'bettermas-activity-game-picker-icon',
                        src: url,
                        alt: '',
                        loading: 'lazy',
                        draggable: false,
                      })
                    )
                  )
                )
              : h(
                  'span',
                  { class: 'bettermas-activity-game-picker-empty' },
                  t('settings.activity.gamesNone')
                ),
          ]
        )
        const gamePickerExpanded = h(
          'div',
          { class: 'bettermas-activity-game-picker-expanded' },
          [
            h('div', { class: 'bettermas-activity-game-picker-expanded-inner' }, [
              h('div', { class: 'bettermas-activity-game-picker-head' }, [
                h('div', { class: 'bettermas-activity-game-picker-actions' }, [
                  h(
                    antd.Button,
                    {
                      size: 'small',
                      type: 'link',
                      disabled: activity.loading || activity.syncing || !activity.gameOptions.length,
                      onClick: () => {
                        activity.games = activity.gameOptions.map(option => String(option.value))
                      },
                    },
                    { default: () => t('settings.activity.selectAll') }
                  ),
                  h(
                    antd.Button,
                    {
                      size: 'small',
                      type: 'link',
                      disabled: activity.loading || activity.syncing || !activity.games.length,
                      onClick: () => {
                        activity.games = []
                      },
                    },
                    { default: () => t('settings.activity.clearAll') }
                  ),
                ]),
              ]),
              h(
                'div',
                { class: 'bettermas-activity-game-grid' },
                activity.gameOptions.map(option => {
                  const value = String(option?.value || '')
                  const label = String(option?.label || value)
                  const selected = activity.games.includes(value)
                  const iconUrl = calGameIconUrl(calGameKey(value))
                  return h(
                    'button',
                    {
                      type: 'button',
                      key: value,
                      class: [
                        'bettermas-activity-game-chip',
                        selected ? 'is-selected' : '',
                      ]
                        .filter(Boolean)
                        .join(' '),
                      'aria-pressed': selected ? 'true' : 'false',
                      disabled: activity.loading || activity.syncing,
                      onClick: () => toggleGame(value),
                    },
                    [
                      iconUrl
                        ? h('img', {
                            class: 'bettermas-activity-game-chip-icon',
                            src: iconUrl,
                            alt: '',
                            loading: 'lazy',
                            draggable: false,
                          })
                        : null,
                      h('span', { class: 'bettermas-activity-game-chip-name' }, label),
                      h(
                        'span',
                        { class: 'bettermas-activity-game-chip-check', 'aria-hidden': 'true' },
                        selected ? '✓' : ''
                      ),
                    ]
                  )
                })
              ),
            ]),
          ]
        )
        const gamePicker = h(
          'div',
          {
            class: [
              'bettermas-activity-game-picker',
              gamesExpanded ? 'is-expanded' : 'is-collapsed',
            ].join(' '),
            role: 'group',
            'aria-label': t('settings.activity.games'),
          },
          [
            gamePickerCompact,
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
                default: () => (gamesExpanded ? gamePickerExpanded : null),
              }
            ),
          ]
        )
        const gamePickerToggle = h(
          antd.Button,
          {
            size: 'small',
            type: 'default',
            class: 'bettermas-activity-game-picker-toggle',
            disabled: activity.loading || activity.syncing || !activity.gameOptions.length,
            'aria-expanded': gamesExpanded,
            icon: h(icons.DownOutlined, {
              class: [
                'bettermas-picker-toggle-icon',
                gamesExpanded ? 'is-open' : '',
              ]
                .filter(Boolean)
                .join(' '),
            }),
            onClick: () => {
              activityView.gamesExpanded = !gamesExpanded
            },
          },
          {
            default: () =>
              gamesExpanded ? t('settings.collapse') : t('settings.activity.gamesChoose'),
          }
        )

        const statusBanner = h('div', { class: 'bettermas-status-banner bettermas-activity-status-banner' }, [
          h('div', { class: 'bettermas-status-main' }, [
            h(ui.StatusChip, { tone: syncTone }, { default: () => syncChipText }),
            adaptiveTip(
              syncDetail,
              h(
                antd.Tag,
                {
                  color: 'blue',
                  bordered: false,
                  class: 'bettermas-account-tag',
                },
                {
                  default: () => [
                    h(icons.CalendarOutlined, { class: 'bettermas-account-tag-icon' }),
                    h(
                      'span',
                      {},
                      t('settings.activity.statusTag', {
                        total: Number(summary.total) || 0,
                        ongoing: Number(summary.ongoing) || 0,
                        ending: Number(summary.ending) || 0,
                      })
                    ),
                  ],
                }
              )
            ),
          ]),
          h('div', { class: 'bettermas-status-actions' }, [
            adaptiveTip(
              syncDetail,
              h(
                antd.Tag,
                {
                  color: !hasSync ? 'default' : sync.ok ? 'green' : 'orange',
                  bordered: false,
                  class: 'bettermas-account-tag',
                },
                {
                  default: () => [
                    h(icons.ClockCircleOutlined, { class: 'bettermas-account-tag-icon' }),
                    h(
                      'span',
                      {},
                      hasSync
                        ? `${t('settings.activity.lastSyncAt', {
                            time: formatActivityShort(sync.lastAt),
                          })}${
                            activity.syncCached
                              ? ` · ${t('settings.activity.syncCachedTag', {
                                  minutes: activity.syncCooldownMinutes || 30,
                                })}`
                              : ''
                          }`
                        : t('settings.activity.neverSynced')
                    ),
                  ],
                }
              )
            ),
            h(
              antd.Button,
              {
                size: 'small',
                type: 'default',
                class: 'bettermas-activity-sync-button',
                loading: activity.syncing,
                disabled: !activity.games.length || activity.notifying,
                icon: h(icons.ReloadOutlined),
                onClick: () => void syncActivity(false, true),
              },
              {
                default: () =>
                  activity.syncing ? t('settings.activity.syncing') : t('settings.activity.syncNow'),
              }
            ),
            h(
              antd.Button,
              {
                size: 'small',
                type: 'default',
                class: 'bettermas-activity-notify-button',
                loading: activity.notifying,
                disabled: !activity.games.length || activity.syncing,
                icon: h(icons.SendOutlined),
                onClick: () => void notifyActivity(),
              },
              {
                default: () =>
                  activity.notifying
                    ? t('settings.activity.notifying')
                    : t('settings.activity.notifyNow'),
              }
            ),
          ]),
        ])

        const settingsPanel = h('div', { class: 'bettermas-form-panel' }, [
          switchRow(
            'settings.activity.autoSync',
            'settings.activity.autoSyncDesc',
            activity.autoSync,
            optimisticBehaviorHandler('activity', 'autoSync', value => {
              activity.autoSync = value
            }),
            behaviorSwitchBusy('activity', activity.syncing),
            {
              pending: behaviorSwitchPending('activity', 'autoSync'),
              error: behaviorSwitchError('activity', 'autoSync'),
            }
          ),
          switchRow(
            'settings.activity.attach',
            'settings.activity.attachDesc',
            activity.attachToNotification,
            optimisticBehaviorHandler('activity', 'attachToNotification', value => {
              activity.attachToNotification = value
            }),
            behaviorSwitchBusy('activity', activity.syncing || !activity.enabled),
            {
              pending: behaviorSwitchPending('activity', 'attachToNotification'),
              error: behaviorSwitchError('activity', 'attachToNotification'),
            }
          ),
          h('div', { class: 'bettermas-activity-setting-row bettermas-activity-setting-row--games' }, [
            h('div', { class: 'bettermas-activity-games-header' }, [
              h('div', { class: 'bettermas-switch-text' }, [
                h('span', { class: 'bettermas-switch-title' }, [
                  h('span', {}, t('settings.activity.games')),
                  inlineHelp('settings.activity.games', 'settings.activity.gamesDesc'),
                ]),
              ]),
              h('div', { class: 'bettermas-activity-games-top-actions' }, [
                h(
                  'span',
                  { class: 'bettermas-activity-game-picker-count' },
                  t('settings.activity.gamesSelected', {
                    count: activity.games.length,
                    total: activity.gameOptions.length,
                  })
                ),
                gamePickerToggle,
              ]),
            ]),
            h('div', { class: 'bettermas-activity-setting-control bettermas-activity-games-control' }, [
              gamePicker,
            ]),
          ]),
        ])

        const ledgerRows = Array.isArray(activity.activities) ? activity.activities : []
        const statusTextOf = status =>
          status === 'ending'
            ? t('settings.activity.statusEnding')
            : status === 'ongoing'
              ? t('settings.activity.statusOngoing')
              : status === 'upcoming'
                ? t('settings.activity.statusUpcoming')
                : t('settings.activity.statusEnded')

        const calNowMs = (() => {
          const parsed = Date.parse(String(activity.now || ''))
          return Number.isFinite(parsed) ? parsed : Date.now()
        })()
        const calRowHint = row => {
          const status = String(row?.status || '')
          if (status === 'ended') {
            return { tone: 'muted', text: t('settings.activity.hintEnded') }
          }
          const startMs = row?.startAt ? Date.parse(row.startAt) : NaN
          const endMs = row?.endAt ? Date.parse(row.endAt) : NaN
          if (status === 'upcoming') {
            let days = Number(row?.daysToStart)
            if (!Number.isFinite(days) || days <= 0) {
              days =
                Number.isFinite(startMs) && startMs > calNowMs
                  ? Math.max(1, Math.ceil((startMs - calNowMs) / CAL_DAY_MS))
                  : 0
            }
            if (days <= 0) return null
            return {
              tone: 'blue',
              text: t('settings.activity.hintStartIn', { days }),
            }
          }
          let days = Number(row?.daysLeft)
          if (!Number.isFinite(days) || days <= 0) {
            days =
              Number.isFinite(endMs) && endMs > calNowMs
                ? Math.max(1, Math.ceil((endMs - calNowMs) / CAL_DAY_MS))
                : 0
          }
          if (days <= 0) return { tone: 'muted', text: t('settings.activity.hintEnded') }
          const text = t('settings.activity.hintEndIn', { days })
          if (status === 'ending') return { tone: 'red', text }
          let elapsedRatio = Number(row?.elapsedRatio)
          if (!Number.isFinite(elapsedRatio)) {
            elapsedRatio =
              Number.isFinite(startMs) && Number.isFinite(endMs) && endMs > startMs
                ? (calNowMs - startMs) / (endMs - startMs)
                : NaN
          }
          if (Number.isFinite(elapsedRatio) && elapsedRatio > 0.5) {
            return { tone: 'orange', text }
          }
          return { tone: 'default', text }
        }

        const padCal = value => String(value).padStart(2, '0')
        const parseCalParts = text => {
          if (!text) return null
          const match = /^(\d{4})[-/](\d{1,2})[-/](\d{1,2})(?:[ T](\d{1,2}):(\d{2})(?::(\d{2}))?)?/.exec(
            String(text).trim()
          )
          if (!match) return null
          const y = Number(match[1])
          const m = Number(match[2])
          const d = Number(match[3])
          if (!y || !m || !d) return null
          return { y, m, d, hh: Number(match[4] || 0), mm: Number(match[5] || 0) }
        }
        const calSerial = parts => Math.floor(Date.UTC(parts.y, parts.m - 1, parts.d) / CAL_DAY_MS)
        const calPartsOfSerial = serial => {
          const date = new Date(serial * CAL_DAY_MS)
          const isoWeekday = date.getUTCDay() === 0 ? 7 : date.getUTCDay()
          return {
            y: date.getUTCFullYear(),
            m: date.getUTCMonth() + 1,
            d: date.getUTCDate(),
            weekday: isoWeekday,
          }
        }
        const calMd = parts => `${padCal(parts.m)}/${padCal(parts.d)}`
        const calWeekdayText = weekday => t(`settings.activity.weekday${Number(weekday) || 1}`)
        const CAL_GAME_ACCENTS = {
          ys: '#0e9aa7',
          sr: '#7c5bd6',
          zzz: '#d39a00',
          ww: '#5f7185',
          ak: '#2f9cf0',
          end: '#dfa300',
          nte: '#3b6fe0',
          xtlr: '#429e58',
          ba: '#3aa7e8',
          nikki: '#d66a9b',
          r1999: '#b58a4c',
          azurlane: '#4a86c8',
        }
        const calAccentOf = gameKey => CAL_GAME_ACCENTS[gameKey] || '#748196'
        const calPluginBaseUrl = () => {
          if (PLUGIN_SCRIPT_URL) {
            try {
              const scriptUrl = new URL(
                PLUGIN_SCRIPT_URL,
                typeof window !== 'undefined' ? window.location.href : undefined
              )
              const marker = scriptUrl.pathname.lastIndexOf('/ui/')
              if (marker > 0) {
                return `${scriptUrl.origin}${scriptUrl.pathname.slice(0, marker)}`
              }
            } catch {

            }
          }
          const mount = panel.mount || {}
          if (!mount.pluginName) return ''
          const origin =
            typeof window !== 'undefined' &&
            window.location &&
            /^https?:$/.test(window.location.protocol)
              ? window.location.origin
              : 'http://127.0.0.1:36163'
          return `${origin}/api/plugin/${encodeURIComponent(mount.pluginName)}`
        }
        const calRemoteCoverUrl = row => {
          const text = String(row?.cover || '').trim()
          return /^https?:\/\//i.test(text) ? text : ''
        }
        const calGenericCoverUrl = () => pluginStaticAssetUrl('activity/generic-fallback.jpg')
        const calCoverUrl = row => {
          const file = String(row?.coverCache || '').trim()
          if (file && /^[0-9a-f]{24}\.(?:jpg|png|webp|gif)$/i.test(file)) {
            const base = calPluginBaseUrl()
            if (base) {
              return `${base}/activity_calendar/cover?file=${encodeURIComponent(file)}`
            }
          }
          return calRemoteCoverUrl(row) || calGenericCoverUrl()
        }
        const calArtPos = row => {
          if (!row?.coverFallback) return '50% 36%'
          const seed = String(row?.externalKey || row?.name || '')
          let hash = 0
          for (let index = 0; index < seed.length; index += 1) {
            hash = (hash * 31 + seed.charCodeAt(index)) >>> 0
          }
          return `${18 + (hash % 65)}% 42%`
        }
        const calStampText = (row, clippedRight = false) => {
          const startParts = parseCalParts(row?.startAt)
          const endParts = parseCalParts(row?.endAt)
          const startMs = startParts ? Date.parse(row.startAt) : NaN
          const isUpcoming =
            row?.status === 'upcoming' || (Number.isFinite(startMs) && startMs > Date.now())
          if (isUpcoming) {
            if (!startParts) return t('settings.activity.calendarDeadlineTbd')
            return `${startParts.m}/${startParts.d} ${t('settings.activity.calendarOpen')}`
          }
          if (!endParts) return t('settings.activity.calendarDeadlineTbd')
          if (clippedRight) {
            return `${t('settings.activity.calendarUntil')} ${endParts.m}/${endParts.d}`
          }
          const hasTime = endParts.hh || endParts.mm
          const stamp = hasTime
            ? `${endParts.m}/${endParts.d} ${padCal(endParts.hh)}:${padCal(endParts.mm)}`
            : `${endParts.m}/${endParts.d}`
          return `${stamp} ${t('settings.activity.calendarDeadline')}`
        }

        const todayParts =
          parseCalParts(activity.today) ||
          (() => {
            const shifted = new Date(Date.now() + 8 * 60 * 60 * 1000)
            return {
              y: shifted.getUTCFullYear(),
              m: shifted.getUTCMonth() + 1,
              d: shifted.getUTCDate(),
            }
          })()
        const todaySerial = calSerial(todayParts)

        const timeline = activity.timeline || {}
        const timelineDays = Array.isArray(timeline.days) ? timeline.days : []
        const allNextEvents = []
        timelineDays.forEach(day => {
          if (!day || !Array.isArray(day.events) || !day.events.length) return
          const parts = parseCalParts(day.date)
          if (!parts) return
          const serial = calSerial(parts)
          day.events.forEach(event => {
            allNextEvents.push({
              ...event,
              serial,
              parts,
              weekday: Number(day.weekday) || parts.weekday,
              isToday: Boolean(day.isToday) || serial === todaySerial,
              isTomorrow: Boolean(day.isTomorrow),
            })
          })
        })

        const allRows = ledgerRows
          .filter(row => row && row.endAt)
          .map(row => {
            const start = parseCalParts(row.startAt)
            const end = parseCalParts(row.endAt)
            if (!end) return null
            const endSerial = calSerial(end)
            let startSerial = start ? calSerial(start) : endSerial
            if (startSerial > endSerial) startSerial = endSerial
            return { row, start, end, startSerial, endSerial }
          })
          .filter(Boolean)
          .sort(
            (a, b) =>
              a.startSerial - b.startSerial ||
              a.endSerial - b.endSerial ||
              String(a.row.name || '').localeCompare(String(b.row.name || ''))
          )
        const futureRows = allRows.filter(item => item.endSerial >= todaySerial)
        const expandedCalendar = Boolean(activityView.expanded)
        const baseRows = expandedCalendar ? allRows : futureRows

        const gameBuckets = new Map()
        baseRows.forEach(item => {
          const key = calGameKey(item.row.game)
          if (!gameBuckets.has(key)) {
            gameBuckets.set(key, {
              key,
              label: item.row.gameLabel || item.row.game || key,
              count: 0,
            })
          }
          gameBuckets.get(key).count += 1
        })
        const gameTabs = CAL_GAME_KEYS.filter(key => gameBuckets.has(key)).map(key =>
          gameBuckets.get(key)
        )
        const filterGame =
          activityView.game !== 'all' && gameBuckets.has(activityView.game)
            ? activityView.game
            : 'all'
        const filteredRows =
          filterGame === 'all'
            ? baseRows
            : baseRows.filter(item => calGameKey(item.row.game) === filterGame)
        const filteredAllRows =
          filterGame === 'all'
            ? allRows
            : allRows.filter(item => calGameKey(item.row.game) === filterGame)
        const nextEvents =
          filterGame === 'all'
            ? allNextEvents
            : allNextEvents.filter(event => calGameKey(event.game) === filterGame)
        const calendarEvents = {}
        nextEvents.forEach(event => {
          calendarEvents[event.serial] = (calendarEvents[event.serial] || []).concat(event)
        })

        const weekEndSerial = todaySerial + 6
        let winStart = todaySerial
        let winEnd = weekEndSerial
        if (expandedCalendar) {
          filteredRows.forEach(item => {
            winStart = Math.min(winStart, item.startSerial)
            winEnd = Math.max(winEnd, item.endSerial)
          })
        }
        const visibleRows = expandedCalendar
          ? filteredRows
          : filteredRows.filter(item => item.startSerial <= weekEndSerial && item.endSerial >= winStart)

        const hasMoreBeyondWeek =
          !expandedCalendar && filteredAllRows.length > visibleRows.length

        const eventKindText = kind =>
          kind === 'start'
            ? t('settings.activity.eventStart')
            : t('settings.activity.eventEnd')

        const nodesRibbon = filteredRows.length && visibleRows.length
          ? h('div', { class: 'bettermas-cal-nodes' }, [
              h('div', { class: 'bettermas-cal-nodes-head' }, [
            h(
              'span',
              { class: 'bettermas-cal-nodes-title' },
              t('settings.activity.calendarTimeline', {
                total:
                  filterGame === 'all'
                    ? Number(timeline.total) || nextEvents.length
                    : nextEvents.length,
              })
            ),
            timeline.start && timeline.end
              ? h(
                  'span',
                  { class: 'bettermas-cal-nodes-range' },
                  `${String(timeline.start).slice(5)} ~ ${String(timeline.end).slice(5)}`
                )
              : null,
          ]),
          nextEvents.length
            ? h(
                'div',
                { class: 'bettermas-cal-nodes-list' },
                nextEvents.map(event => {
                  const dayLabel = event.isToday
                    ? t('settings.activity.today')
                    : event.isTomorrow
                      ? t('settings.activity.tomorrow')
                      : `${calMd(event.parts)} ${calWeekdayText(event.weekday)}`
                  const title = `${dayLabel} ${event.time || ''} ${eventKindText(event.kind)} · ${
                    event.gameLabel || event.game || ''
                  } ${event.title || ''}`
                  const nodeGameIcon = calGameIconUrl(calGameKey(event.game))
                  const eventKey = event.id || `${event.date}-${event.time}-${event.title}`
                  return adaptiveTip(
                    title,
                    h(
                      'span',
                      {
                        class: [
                          'bettermas-cal-node',
                          event.kind === 'start'
                            ? 'bettermas-cal-node--start'
                            : 'bettermas-cal-node--end',
                        ],
                      },
                      [
                        h('span', { class: 'bettermas-cal-node-dot' }),
                        h('span', { class: 'bettermas-cal-node-day' }, dayLabel),
                        h('span', { class: 'bettermas-cal-node-time' }, event.time || ''),
                        h('span', { class: 'bettermas-cal-node-kind' }, eventKindText(event.kind)),
                        nodeGameIcon
                          ? h('img', {
                              class: 'bettermas-cal-node-game',
                              src: nodeGameIcon,
                              alt: '',
                              'aria-hidden': 'true',
                              draggable: false,
                              loading: 'lazy',
                            })
                          : null,
                        h('span', { class: 'bettermas-cal-node-title' }, event.title || ''),
                      ]
                    ),
                    { key: eventKey, single: true }
                  )
                })
              )
            : renderEmptyState({
                kind: 'calendar',
                compact: true,
                className: 'bettermas-cal-nodes-empty',
                title: t('settings.emptyState.activityTimelineTitle'),
                description: t('settings.emptyState.activityTimelineDesc'),
                actionLabel: activity.games.length
                  ? t('settings.activity.syncNow')
                  : t('settings.activity.gamesChoose'),
                actionIcon: activity.games.length ? h(icons.ReloadOutlined) : null,
                actionLoading: Boolean(activity.games.length && activity.syncing),
                actionDisabled: Boolean(activity.games.length && activity.notifying),
                onAction: () => {
                  if (activity.games.length) void syncActivity(false, true)
                  else activityView.gamesExpanded = true
                },
                secondaryLabel:
                  filterGame !== 'all' ? t('settings.emptyState.clearFilters') : '',
                onSecondary:
                  filterGame !== 'all'
                    ? () => {
                        activityView.game = 'all'
                      }
                    : null,
              }),
            ])
          : null

        let calendarCanvas = null
        let rangeTitle = t('settings.activity.monthLabel', {
          year: todayParts.y,
          month: todayParts.m,
        })
        const renderCalendarFooter = () =>
          h('div', { class: 'bettermas-cal-footer' }, [
            h('span', { class: 'bettermas-cal-hint' }, t('settings.activity.calendarHint')),
          ])
if (visibleRows.length) {
          const totalDays = winEnd - winStart + 1
          const gridStyle = {
            gridTemplateColumns: `repeat(${totalDays}, minmax(0, 1fr))`,
          }
          const monthSegments = []
          const dayCells = []
          for (let index = 0; index < totalDays; index += 1) {
            const serial = winStart + index
            const parts = calPartsOfSerial(serial)
            const monthKey = `${parts.y}-${parts.m}`
            const last = monthSegments[monthSegments.length - 1]
            if (last && last.key === monthKey) {
              last.span += 1
            } else {
              monthSegments.push({
                key: monthKey,
                span: 1,
                label: t('settings.activity.monthLabel', {
                  year: parts.y,
                  month: parts.m,
                }),
              })
            }
            dayCells.push({
              serial,
              parts,
              index,
              events: calendarEvents[serial] || [],
              isToday: serial === todaySerial,
              isMonthStart: parts.d === 1,
            })
          }
          rangeTitle = monthSegments.length
            ? monthSegments.length === 1
              ? monthSegments[0].label
              : `${monthSegments[0].label} — ${monthSegments[monthSegments.length - 1].label}`
            : null
          const rulerRow = h(
            'div',
            { class: 'bettermas-cal-ruler', style: gridStyle },
            dayCells.map(cell => {
              const eventTitle = cell.events
                .map(
                  event =>
                    `${event.time || ''} ${eventKindText(event.kind)} · ${
                      event.gameLabel || event.game || ''
                    } ${event.title || ''}`
                )
                .join('\n')
              const titleParts = [`${cell.parts.y}-${padCal(cell.parts.m)}-${padCal(cell.parts.d)}`]
              if (cell.isToday) titleParts.push(t('settings.activity.today'))
              if (eventTitle) titleParts.push(eventTitle)
              const monthStep = totalDays > 365 ? 3 : totalDays > 90 ? 2 : 1
              const nearToday =
                totalDays > 90 && Math.abs(cell.serial - todaySerial) <= 18
              const showMonthLabel =
                cell.isMonthStart &&
                !nearToday &&
                (totalDays <= 90 || cell.parts.m % monthStep === 1)
              const showDate =
                totalDays <= 14 || cell.index === 0 || cell.isToday || showMonthLabel
              const dateLabel =
                cell.index === 0 || cell.isMonthStart
                  ? `${cell.parts.m}/${cell.parts.d}`
                  : String(cell.parts.d)
              const rulerContent = titleParts.join(' · ')
              return adaptiveTip(
                rulerContent,
                h(
                  'div',
                  {
                    class: [
                      'bettermas-cal-ruler-cell',
                      cell.isToday ? 'bettermas-cal-ruler-cell--today' : null,
                    ],
                  },
                  showDate ? dateLabel : ''
                ),
                { key: cell.serial }
              )
            })
          )
          const gridOverlay = h(
            'div',
            {
              class: [
                'bettermas-cal-grid',
                totalDays > 21 ? 'bettermas-cal-grid--dense' : null,
              ],
              style: gridStyle,
              'aria-hidden': 'true',
            },
            dayCells.map(cell =>
              h('div', {
                class: [
                  'bettermas-cal-grid-cell',
                  cell.isMonthStart ? 'bettermas-cal-grid-cell--month' : null,
                ],
                key: cell.serial,
              })
            )
          )

          const labelCells = []
          const laneRows = []
          visibleRows.forEach((item, index) => {
            const row = item.row
            const startClamped = Math.max(item.startSerial, winStart)
            const endClamped = Math.min(item.endSerial, winEnd)
            const clippedRight = item.endSerial > winEnd
            const leftPct = ((startClamped - winStart) / totalDays) * 100
            const widthPct = Math.max(0.8, ((endClamped - startClamped + 1) / totalDays) * 100)
            const gameKey = calGameKey(row.game)
            const gameLabel = row.gameLabel || row.game || ''

            const visibleStart = item.startSerial < winStart ? todayParts : item.start
            const rangeText = visibleStart
              ? `${calMd(visibleStart)}–${calMd(item.end)}`
              : `~${calMd(item.end)}`
            const labelMeta = [gameLabel, statusTextOf(row.status)].filter(Boolean).join(' · ')
            const avatarText = String(gameLabel || '?').trim().slice(0, 1) || '?'
            const avatarIcon = calGameIconUrl(gameKey)
            const startShort =
              item.startSerial < winStart
                ? calMd(todayParts)
                : formatActivityShort(row.startAt) || '—'
            const timeRange = `${startShort} ~ ${formatActivityShort(row.endAt)}`
            const hint = calRowHint(row)
            const tooltip = `${gameLabel} · ${row.name || ''}\n${rangeText}\n${timeRange}\n${statusTextOf(
              row.status
            )}${hint ? ` · ${hint.text}` : ''}`
            const rowKey = `${row.externalKey || row.name || 'activity'}-${index}`
            labelCells.push(
              adaptiveTip(
                tooltip,
                h('div', { class: 'bettermas-cal-label' }, [
                  avatarIcon
                  ? h('img', {
                      class: [
                        'bettermas-cal-avatar',
                        'bettermas-cal-avatar--img',
                        `bettermas-cal-game--${gameKey}`,
                      ],
                      src: avatarIcon,
                      alt: '',
                      'aria-hidden': 'true',
                      draggable: false,
                      loading: 'lazy',
                    })
                  : h(
                      'span',
                      { class: ['bettermas-cal-avatar', `bettermas-cal-game--${gameKey}`] },
                      avatarText
                    ),
                h('span', { class: 'bettermas-cal-label-text' }, [
                  h('span', { class: 'bettermas-cal-label-name' }, row.name || ''),
                  h('span', { class: 'bettermas-cal-label-meta' }, labelMeta),
                ]),
                hint
                  ? h(
                      'span',
                      {
                        class: [
                          'bettermas-cal-label-hint',
                          `bettermas-cal-label-hint--${hint.tone}`,
                        ].join(' '),
                      },
                      hint.text
                    )
                  : null,
                ]),
                { key: rowKey, contentClass: 'bettermas-cal-detail' }
              )
            )
            const cover = calCoverUrl(row)
            const hasArt = Boolean(cover)
            const barStyle = {
              left: `${leftPct}%`,
              width: `${widthPct}%`,
              '--cal-accent': calAccentOf(gameKey),
            }
            if (hasArt) {
              const visibleArtShare = Math.min(1, widthPct / 100 / (2 / 3))
              barStyle['--cal-art-width'] = `${Math.min(
                700,
                (2 / 3 / (Math.max(widthPct, 0.1) / 100)) * 100
              )}%`
              barStyle['--cal-art-fade-start'] = `${visibleArtShare * 66.6667}%`
              barStyle['--cal-art-fade-end'] = `${visibleArtShare * 100}%`
            }
            const barChildren = []
            if (hasArt) {
              barChildren.push(
                h('img', {
                  class: 'bettermas-cal-art',
                  src: cover,
                  alt: '',
                  draggable: false,
                  loading: 'eager',
                  decoding: 'async',
                  referrerpolicy: 'no-referrer',
                  style: { objectPosition: calArtPos(row) },
                  onLoad: event => {
                    const image = event.target
                    const bar = image?.closest?.('.bettermas-cal-bar')
                    if (bar) bar.classList.add('bettermas-cal-bar--art')
                  },
                  onError: event => {
                    const image = event.target
                    if (!image) return
                    const remote = calRemoteCoverUrl(row)
                    const generic = calGenericCoverUrl()
                    const current = String(image.getAttribute('src') || '')
                    const stage = image.dataset.coverFallback || 'primary'
                    if (stage === 'primary' && remote && current !== remote) {
                      image.dataset.coverFallback = 'remote'
                      image.style.display = ''
                      image.src = remote
                      return
                    }
                    if (generic && current !== generic) {
                      image.dataset.coverFallback = 'generic'
                      image.style.display = ''
                      image.src = generic
                      return
                    }
                    const bar = image?.closest?.('.bettermas-cal-bar')
                    if (bar) bar.classList.remove('bettermas-cal-bar--art')
                    image.style.display = 'none'
                  },
                })
              )
            }
            barChildren.push(
              h('span', { class: 'bettermas-cal-bar-title' }, row.name || ''),
              h('span', { class: 'bettermas-cal-bar-meta' }, [
                h('span', { class: 'bettermas-cal-time-tag' }, calStampText(row, clippedRight)),
              ])
            )
            const barNode = h(
                    'div',
                    {
                      class: 'bettermas-cal-bar',
                      style: barStyle,
                      'aria-label': tooltip.replace(/\n/g, ' · '),
                    },
                    barChildren
                  )
            laneRows.push(
              h(
                'div',
                { class: 'bettermas-cal-lane-row', key: rowKey },
                adaptiveTip(tooltip, barNode, { contentClass: 'bettermas-cal-detail' })
              )
            )
          })

          const nowRatio = (todaySerial - winStart + 0.5) / totalDays
          const sideCol = h('div', { class: 'bettermas-cal-side' }, [
            h('div', { class: 'bettermas-cal-corner', 'aria-hidden': 'true' }),
            ...labelCells,
          ])
          const mainCol = h('div', { class: 'bettermas-cal-main' }, [
            h('div', { class: 'bettermas-cal-axis' }, [rulerRow]),
            h('div', { class: 'bettermas-cal-lanes' }, [gridOverlay, ...laneRows]),
            h('div', {
              class: 'bettermas-cal-now',
              style: { left: `${nowRatio * 100}%` },
              'aria-hidden': 'true',
            }),
          ])
          const board = h('div', { class: 'bettermas-cal-board' }, [sideCol, mainCol])
          calendarCanvas = h('div', { class: 'bettermas-activity-calendar-scroll' }, [
            h('div', { class: 'bettermas-activity-calendar' }, board),
            renderCalendarFooter(),
          ])
        } else if (filteredRows.length) {
          const weekFiltered = filterGame !== 'all'
          calendarCanvas = h('div', { class: 'bettermas-activity-calendar-scroll' }, [
            renderEmptyState({
              kind: weekFiltered ? 'filter' : 'calendar',
              compact: true,
              className: 'bettermas-activity-week-empty',
              title: t(
                weekFiltered
                  ? 'settings.emptyState.activityWeekFilteredTitle'
                  : 'settings.emptyState.activityWeekEmptyTitle'
              ),
              description: t('settings.emptyState.activityWeekEmptyDesc'),
              actionLabel: t('settings.emptyState.activityExpandAll'),
              actionIcon: h(icons.DownOutlined),
              onAction: () => {
                activityView.expanded = true
              },
              secondaryLabel: weekFiltered ? t('settings.emptyState.clearFilters') : '',
              onSecondary: weekFiltered
                ? () => {
                    activityView.game = 'all'
                  }
                : null,
            }),
            renderCalendarFooter(),
          ])
        }

        const laterActivityCount = expandedCalendar
          ? 0
          : Math.max(0, filteredRows.length - visibleRows.length)
        const showExpandToggle =
          (expandedCalendar || hasMoreBeyondWeek) && visibleRows.length > 0
        const expandButton = showExpandToggle
          ? h(
              antd.Button,
              {
                type: 'link',
                size: 'small',
                class: 'bettermas-cal-expand-btn',
                'aria-expanded': expandedCalendar,
                icon: h(icons.DownOutlined, {
                  class: [
                    'bettermas-cal-expand-icon',
                    expandedCalendar ? 'bettermas-cal-expand-icon--up' : null,
                  ],
                }),
                onClick: () => {
                  activityView.expanded = !activityView.expanded
                },
              },
              {
                default: () =>
                  expandedCalendar
                    ? t('settings.activity.calendarCollapse')
                    : t('settings.activity.calendarExpandAll'),
              }
            )
          : null
        const toolbar = h('div', { class: 'bettermas-cal-toolbar' }, [
          rangeTitle
            ? h('div', { class: 'bettermas-cal-range' }, [
                h('span', { class: 'bettermas-cal-range-title' }, rangeTitle),
              ])
            : null,
          h('div', { class: 'bettermas-cal-toolbar-actions' }, [
            laterActivityCount > 0
              ? h(
                  'span',
                  { class: 'bettermas-cal-more' },
                  t('settings.activity.calendarLater', { count: laterActivityCount })
                )
              : null,
            expandButton,
          ]),
        ])

        const gameTabsRow = gameTabs.length
          ? h(
              'div',
              {
                class: 'bettermas-cal-games',
                role: 'tablist',
                'aria-label': t('settings.activity.calendarGameFilter'),
              },
              [
                h(
                  'button',
                  {
                    type: 'button',
                    class: [
                      'bettermas-cal-game-tab',
                      filterGame === 'all' ? 'bettermas-cal-game-tab--active' : null,
                    ],
                    role: 'tab',
                    'aria-selected': filterGame === 'all',
                    onClick: () => {
                      activityView.game = 'all'
                    },
                  },
                  [
                    h(
                      'span',
                      { class: 'bettermas-cal-game-tab-label' },
                      t('settings.activity.calendarAllGames')
                    ),
                    h(
                      'span',
                      { class: 'bettermas-cal-game-tab-count' },
                      String(baseRows.length)
                    ),
                  ]
                ),
                ...gameTabs.map(tab => {
                  const iconUrl = calGameIconUrl(tab.key)
                  const active = filterGame === tab.key
                  return h(
                    'button',
                    {
                      type: 'button',
                      key: tab.key,
                      class: [
                        'bettermas-cal-game-tab',
                        active ? 'bettermas-cal-game-tab--active' : null,
                      ],
                      role: 'tab',
                      'aria-selected': active,
                      onClick: () => {
                        activityView.game = tab.key
                      },
                    },
                    [
                      iconUrl
                        ? h('img', {
                            class: 'bettermas-cal-game-tab-icon',
                            src: iconUrl,
                            alt: '',
                            'aria-hidden': 'true',
                            draggable: false,
                            loading: 'lazy',
                          })
                        : null,
                      h('span', { class: 'bettermas-cal-game-tab-label' }, tab.label),
                      h(
                        'span',
                        { class: 'bettermas-cal-game-tab-count' },
                        String(tab.count)
                      ),
                    ]
                  )
                }),
              ]
            )
          : null

        const showCards = activityView.showCards !== false
        const activityEmptyState = allRows.length
          ? renderEmptyState({
              kind: 'calendar',
              className: 'bettermas-activity-empty',
              title: t('settings.emptyState.activityNoFutureTitle'),
              description: t('settings.emptyState.activityNoFutureDesc'),
              actionLabel: t('settings.emptyState.activityExpandAll'),
              actionIcon: h(icons.DownOutlined),
              onAction: () => {
                activityView.expanded = true
              },
              secondaryLabel:
                filterGame !== 'all' ? t('settings.emptyState.clearFilters') : '',
              onSecondary:
                filterGame !== 'all'
                  ? () => {
                      activityView.game = 'all'
                    }
                  : null,
            })
          : renderEmptyState({
              kind: 'calendar',
              className: 'bettermas-activity-empty',
              title: t('settings.emptyState.activityNoDataTitle'),
              description: t(
                activity.games.length
                  ? 'settings.emptyState.activityNoDataDesc'
                  : 'settings.emptyState.activityNoDataDescNoGames'
              ),
              actionLabel: activity.games.length
                ? t('settings.activity.syncNow')
                : t('settings.activity.gamesChoose'),
              actionIcon: activity.games.length ? h(icons.ReloadOutlined) : null,
              actionLoading: Boolean(activity.games.length && activity.syncing),
              actionDisabled: Boolean(activity.games.length && activity.notifying),
              onAction: () => {
                if (activity.games.length) void syncActivity(false, true)
                else activityView.gamesExpanded = true
              },
            })
        const calendarBody = h('div', { class: 'bettermas-activity-overview-body' }, [
          toolbar,
          gameTabsRow,
          nodesRibbon,
          calendarCanvas || activityEmptyState,
        ])
        const calendarPanel = h(
          'div',
          {
            class: [
              'bettermas-form-panel',
              'bettermas-log-panel',
              'bettermas-activity-calendar-panel',
              showCards ? null : 'bettermas-activity-calendar-panel--collapsed',
            ]
              .filter(Boolean)
              .join(' '),
          },
          [
            h('div', { class: 'bettermas-activity-section-head' }, [
              h('div', { class: 'bettermas-log-section-title' }, [
                h(icons.CalendarOutlined, { class: 'bettermas-log-section-icon' }),
                h('span', {}, t('settings.activity.ledgerTitle')),
              ]),
              h('div', { class: 'bettermas-activity-section-tools' }, [
                h('div', { class: 'bettermas-activity-section-switch' }, [
                  h(
                    'span',
                    { class: 'bettermas-activity-section-switch-label' },
                    t('settings.activity.showCards')
                  ),
                  h(antd.Switch, {
                    checked: showCards,
                    'aria-label': t('settings.activity.showCards'),
                    onChange: value => {
                      activityView.showCards = Boolean(value)
                      writeActivityShowCards(Boolean(value))
                    },
                  }),
                ]),
              ]),
            ]),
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
                default: () => (showCards ? calendarBody : null),
              }
            ),
          ]
        )

        const actionBar = h('div', { class: 'bettermas-action-bar bettermas-action-bar--end' }, [
          autoSaveStatus('activity'),
        ])

        return [statusBanner, settingsPanel, calendarPanel, actionBar]
      }

      const renderSignflowBody = () => {
        const data = signflow.data || {}
        const summary = data.summary && typeof data.summary === 'object' ? data.summary : {}
        const targets = Array.isArray(data.targets) ? data.targets : []
        const accounts = Array.isArray(data.accounts) ? data.accounts : []
        const visibleAccounts = accounts.filter(account => !isSignflowAccountPendingDelete(account))
        const providers = Array.isArray(data.providers) ? data.providers : []
        const providerLabels =
          data.providerLabels && typeof data.providerLabels === 'object' ? data.providerLabels : {}
        const gameOptions = currentSignflowGameOptions()
        const providerLabel = name => String(providerLabels[name] || name || '')
        const SF_GAME_ICON_FILES = {
          'miyoushe:hk4e_cn': 'game-ys.webp',
          'miyoushe:hkrpg_cn': 'game-sr.webp',
          'miyoushe:nap_cn': 'game-zzz.webp',
          'miyoushe:bh2_cn': 'game-bh2.webp',
          'miyoushe:bh3_cn': 'game-bh3.webp',
          'miyoushe:nxx_cn': 'game-nxx.webp',
          'miyoushe:hyg_cn': 'game-hyg.webp',
          'skland:arknights': 'game-ak.webp',
          'skland:endfield': 'game-end.webp',
          'kuro:2': 'game-pgr.webp',
          'kuro:3': 'game-ww.webp',
          'taygedo:1256': 'game-tof.webp',
          'taygedo:1289': 'game-nte.webp',
          'taygedo:cloud': 'game-nte.webp',
          'cloud_genshin:genshin': 'game-ys.webp',
          'cloud_starrail:starrail': 'game-sr.webp',
        }
        const sfAssetUrl = file => {
          if (!file) return ''
          if (PLUGIN_SCRIPT_URL) {
            try {
              const scriptUrl = new URL(
                PLUGIN_SCRIPT_URL,
                typeof window !== 'undefined' ? window.location.href : undefined
              )
              const basePath = scriptUrl.pathname.slice(0, scriptUrl.pathname.lastIndexOf('/'))
              return `${scriptUrl.origin}${basePath}/assets/${file}`
            } catch {

            }
          }
          const mount = panel.mount || {}
          if (!mount.pluginName || !mount.revision) return ''
          const origin =
            typeof window !== 'undefined' &&
            window.location &&
            /^https?:$/.test(window.location.protocol)
              ? window.location.origin
              : 'http://127.0.0.1:36163'
          return `${origin}/api/plugin/${encodeURIComponent(mount.pluginName)}/ui/${encodeURIComponent(
            mount.revision
          )}/assets/${file}`
        }
        const sfGameIcon = item => {
          const file = SF_GAME_ICON_FILES[String(item?.key || '')] || ''
          const url = sfAssetUrl(file)
          if (url) {
            return h('img', {
              class: 'bettermas-sf-editor-game-icon',
              src: url,
              alt: '',
              loading: 'lazy',
              draggable: false,
            })
          }
          return h(
            'span',
            { class: 'bettermas-sf-editor-game-icon bettermas-sf-editor-game-icon--text' },
            String(item?.name || item?.key || '?').slice(0, 1)
          )
        }
        const SF_COMMUNITY_ICON_FILES = {
          miyoushe: 'community-miyoushe.webp',
          kuro: 'community-kuro.webp',
          taygedo: 'community-taygedo.webp',
        }
        const sfCommunityIconUrl = platform =>
          sfAssetUrl(SF_COMMUNITY_ICON_FILES[String(platform || '')] || '')
        const busy = Boolean(signflow.accepting) || behaviorSaving.signflow
        const stateLabels = {}
        SIGNFLOW_STATE_KEYS.forEach(key => {
          stateLabels[key] = t(`settings.signflow.state.${key}`)
        })
        const stateTones = {
          pending: 'neutral',
          running: 'processing',
          waiting: 'warning',
          done: 'success',
          failed: 'error',
          blocked: 'error',
        }
        const resultLabels = {}
        SIGNFLOW_RESULT_KEYS.forEach(key => {
          resultLabels[key] = t(`settings.signflow.result.${key}`)
        })

        const settingsPanel = h('div', { class: 'bettermas-form-panel' }, [
          switchRow(
            'settings.signflow.autoOnStartup',
            'settings.signflow.autoOnStartupDesc',
            Boolean(signflow.autoOnStartup),
            optimisticBehaviorHandler('signflow', 'autoOnStartup', value => {
              signflow.autoOnStartup = value
              if (value) signflow.autoOnScriptRun = false
            }),
            behaviorSwitchBusy('signflow'),
            {
              pending: behaviorSwitchPending('signflow', 'autoOnStartup'),
              error: behaviorSwitchError('signflow', 'autoOnStartup'),
            }
          ),
          switchRow(
            'settings.signflow.autoOnScriptRun',
            'settings.signflow.autoOnScriptRunDesc',
            Boolean(signflow.autoOnScriptRun),
            optimisticBehaviorHandler('signflow', 'autoOnScriptRun', value => {
              signflow.autoOnScriptRun = value
              if (value) signflow.autoOnStartup = false
            }),
            behaviorSwitchBusy('signflow'),
            {
              pending: behaviorSwitchPending('signflow', 'autoOnScriptRun'),
              error: behaviorSwitchError('signflow', 'autoOnScriptRun'),
            }
          ),
          switchRow(
            'settings.signflow.notify',
            'settings.signflow.notifyDesc',
            Boolean(signflow.notify),
            optimisticBehaviorHandler('signflow', 'notify', value => {
              signflow.notify = value
            }),
            behaviorSwitchBusy('signflow'),
            {
              pending: behaviorSwitchPending('signflow', 'notify'),
              error: behaviorSwitchError('signflow', 'notify'),
            }
          ),
          switchRow(
            'settings.signflow.captchaAuto',
            'settings.signflow.captchaAutoDesc',
            Boolean(signflow.captchaAuto),
            optimisticBehaviorHandler('signflow', 'captchaAuto', value => {
              signflow.captchaAuto = value
            }),
            behaviorSwitchBusy('signflow'),
            {
              pending: behaviorSwitchPending('signflow', 'captchaAuto'),
              error: behaviorSwitchError('signflow', 'captchaAuto'),
            }
          ),
          switchRow(
            'settings.signflow.autoRefreshCredentials',
            'settings.signflow.autoRefreshCredentialsDesc',
            Boolean(signflow.autoRefreshCredentials),
            optimisticBehaviorHandler('signflow', 'autoRefreshCredentials', value => {
              signflow.autoRefreshCredentials = value
            }),
            behaviorSwitchBusy('signflow'),
            {
              pending: behaviorSwitchPending('signflow', 'autoRefreshCredentials'),
              error: behaviorSwitchError('signflow', 'autoRefreshCredentials'),
            }
          ),
          ])

        let nextDueText = t('settings.signflow.nextDueNone')
        if (!signflow.enabled) {
          nextDueText = t('settings.signflow.disabledHint')
        } else if (data.nextDueIn !== null && data.nextDueIn !== undefined) {
          const nextSeconds = Math.max(0, Math.round(Number(data.nextDueIn) || 0))
          nextDueText =
            nextSeconds <= 1
              ? t('settings.signflow.nextDueNow')
              : t('settings.signflow.nextDueIn', { text: formatSignflowDuration(nextSeconds) })
        }
        const providersText = providers.length
          ? t('settings.signflow.providersValue', { names: providers.map(providerLabel).join(' · ') })
          : t('settings.signflow.providersNone')

        const refreshSignflowButton = h(
          antd.Button,
          {
            size: 'small',
            icon: h(icons.ReloadOutlined),
            loading: signflow.loading,
            disabled: Boolean(signflow.accepting),
            onClick: () => void refreshSignflow(),
          },
          { default: () => t('settings.signflow.refresh') }
        )
        const actionButtons = h('div', { class: 'bettermas-sf-actions' }, [
          h(
            antd.Button,
            {
              size: 'small',
              type: 'primary',
              icon: h(icons.SendOutlined),
              loading: signflow.accepting === 'all',
              disabled: busy || !targets.length,
              onClick: () => void runSignflow(),
            },
            { default: () => t('settings.signflow.runAll') }
          ),
          h(
            antd.Popconfirm,
            {
              overlayClassName: 'bettermas-popconfirm',
              title: t('settings.signflow.forceRunConfirm'),
              description: t('settings.signflow.forceRunConfirmDesc'),
              okText: t('settings.signflow.forceRunOk'),
              cancelText: t('settings.signflow.forceRunCancel'),
              okType: 'danger',
              placement: 'bottomRight',
              onConfirm: () => void runSignflow('', true),
            },
            {
              default: () =>
                h(
                  antd.Button,
                  {
                    size: 'small',
                    danger: true,
                    icon: h(icons.ReloadOutlined),
                    loading: signflow.accepting === 'force-all',
                    disabled: busy || !targets.length,
                  },
                  { default: () => t('settings.signflow.forceRunAll') }
                ),
            }
          ),
          refreshSignflowButton,
        ])

        const renderTokenTag = (account, item, switches) => {
          const tokens = account.tokens && typeof account.tokens === 'object' ? account.tokens : {}
          if (!tokens[item.field]) return null
          const communityGames = gameOptions
            .filter(game => {
              const provider = String(game.provider || String(game.key || '').split(':')[0] || '')
              return (SIGNFLOW_PROVIDER_CREDENTIAL[provider] || provider) === item.platform
            })
            .filter(game => switches[String(game.key || '')] !== false)
            .map(game => String(game.name || ''))
            .filter(Boolean)
          return tooltipNode(
            communityGames.length
              ? t('settings.signflow.gamesSummary', { names: communityGames.join('、') })
              : t('settings.signflow.gamesNone'),
            h('span', { class: 'bettermas-sf-token bettermas-sf-token--set', tabindex: 0 }, [
              h('span', { class: 'bettermas-sf-token-label' }, t(item.labelKey)),
            ]),
            { key: item.field }
          )
        }

        const renderAccount = account => {
          const uid = String(account.uid || '')
          const accountBusy = signflow.accepting === `account:${uid}`
          const accountUi = accountOptimisticOf(uid)
          const displayName = String(account.name || uid)
          const switches =
            account.gameSwitches && typeof account.gameSwitches === 'object'
              ? account.gameSwitches
              : {}
          const tokens = account.tokens && typeof account.tokens === 'object' ? account.tokens : {}
          const configuredFields = SIGNFLOW_TOKEN_FIELDS.filter(item => Boolean(tokens[item.field]))
          const credentialStatusAll = Array.isArray(data.credentialStatus) ? data.credentialStatus : []
          const statusEntry =
            credentialStatusAll.find(entry => String(entry?.uid || '') === uid) || null
          const statusItems = statusEntry && Array.isArray(statusEntry.items) ? statusEntry.items : []
          const statusConfigured = statusItems.filter(item => item && item.configured)
          const statusInvalid = statusConfigured.filter(item => !item.valid)
          const statusRefreshable = Number(statusEntry?.summary?.refreshable || 0)
          const refreshingCredentials = signflow.refreshingCredentials === uid
          const coinBlockedText = account.coinBlockedOn
            ? t('settings.signflow.coinBlocked', { date: String(account.coinBlockedOn) })
            : ''
          const credentialErrors = Array.isArray(account.credentialErrors)
            ? account.credentialErrors
            : []
          const credentialErrorText = credentialErrors.length
            ? t('settings.signflow.credentialInvalid', {
                names: credentialErrors
                  .map(field => {
                    const matched = SIGNFLOW_TOKEN_FIELDS.find(item => item.field === field)
                    if (matched) return t(matched.labelKey)
                    if (field === 'miyoushe_device_id' || field === 'miyoushe_device_fp') {
                      return t('settings.signflow.credentialDevice')
                    }
                    return String(field)
                  })
                  .join('、'),
              })
            : ''
          return h('div', { class: 'bettermas-sf-account', key: uid }, [
            h('div', { class: 'bettermas-sf-account-main' }, [
              h('div', { class: 'bettermas-sf-account-title' }, [
                h(icons.UserOutlined, { class: 'bettermas-sf-account-icon' }),
                h('div', { class: 'bettermas-sf-account-text' }, [
                  h('span', { class: 'bettermas-sf-account-name' }, displayName),
                ]),
              ]),
              configuredFields.length
                ? h(
                    'div',
                    { class: 'bettermas-sf-tokens' },
                    configuredFields.map(item => renderTokenTag(account, item, switches))
                  )
                : null,
              statusInvalid.length
                ? h('div', { class: 'bettermas-sf-account-warning bettermas-sf-account-warning--credential' }, [
                    h('span', {}, t('settings.signflow.credentialStatusInvalidSummary', {
                      detail: statusInvalid
                        .map(item => `${item.platformLabel}：${item.message || ''}`)
                        .join('；'),
                    })),
                  ])
                : null,
              credentialErrors.length
                ? h('div', { class: 'bettermas-sf-account-warning' }, [
                    h('span', {}, credentialErrorText),
                  ])
                : null,
              account.coinBlockedOn
                ? h('div', { class: 'bettermas-sf-account-warning' }, [
                    h('span', {}, coinBlockedText),
                    h(
                      antd.Button,
                      {
                        size: 'small',
                        disabled: busy || accountBusy,
                        onClick: () => void clearSignflowCoinBlocked(account),
                      },
                      { default: () => t('settings.signflow.coinBlockedClear') }
                    ),
                  ])
                : null,
              optimismErrorNode(accountUi.error, 'bettermas-sf-account-error'),
            ]),
            h('div', { class: ['bettermas-sf-account-actions', { 'is-optimistic-pending': accountUi.pending }] }, [
              optimisticSpinnerSlot(accountUi.pending),
              h(antd.Switch, {
                size: 'small',
                checked: account.enabled !== false,
                disabled: busy || accountUi.pending,
                'aria-busy': accountUi.pending ? 'true' : undefined,
                'aria-label': `${t('settings.signflow.enabled')}: ${displayName}`,
                onChange: value => void toggleSignflowAccount(account, value),
              }),
              h(
                antd.Button,
                {
                  size: 'small',
                  loading: refreshingCredentials,
                  disabled: busy || refreshingCredentials || statusRefreshable <= 0,
                  title:
                    statusRefreshable > 0
                      ? t('settings.signflow.credentialStatusRefreshHint')
                      : t('settings.signflow.credentialStatusRefreshUnavailable'),
                  onClick: () => void refreshSignflowCredentials(account),
                },
                { default: () => t('settings.signflow.credentialStatusRefresh') }
              ),
              h(
                antd.Button,
                {
                  size: 'small',
                  disabled: busy,
                  onClick: () => void openSignflowEditor(account),
                },
                { default: () => t('settings.signflow.edit') }
              ),
              h(antd.Button, {
                size: 'small',
                danger: true,
                disabled: busy,
                onClick: () => requestDeleteSignflowAccount(account),
              }, { default: () => t('settings.signflow.delete') }),
            ]),
          ])
        }

        const editor = signflow.editor
        const editorTitle = editor
          ? h('span', { class: 'bettermas-sf-editor-title' }, [
              editor.mode === 'edit'
                ? t('settings.signflow.editAccount')
                : t('settings.signflow.addAccount'),
            ])
          : t('settings.signflow.addAccount')
        const editorModal = h(
          antd.Modal,
          {
            open: Boolean(editor),
            title: editorTitle,
            footer: null,
            width: 560,
            centered: true,
            destroyOnClose: true,
            wrapClassName: 'bettermas-sf-editor-modal bettermas-modal',
            maskClosable: false,
            keyboard: !signflow.editorSaving,
            afterClose: () => restoreModalFocus('editor'),
            onCancel: () => closeSignflowEditor(),
          },
          {
            default: () => {
              if (!editor) return null
              const nameValidation = inlineSignflowName.value
              const credentialPlatforms = new Set(
                SIGNFLOW_TOKEN_FIELDS.filter(
                  item =>
                    Boolean(String(editor.tokens?.[item.field] || '').trim()) ||
                    Boolean(editor.existingTokens?.[item.field])
                ).map(item => item.platform)
              )
              const gameAvailable = item => {
                const provider = String(
                  item?.provider || String(item?.key || '').split(':')[0] || ''
                )
                const credentialPlatform = SIGNFLOW_PROVIDER_CREDENTIAL[provider] || provider
                return credentialPlatforms.has(credentialPlatform)
              }

              const hasGameStep = gameOptions.length > 0
              const stepDefs = hasGameStep
                ? [
                    { key: 'name', labelKey: 'settings.signflow.stepName' },
                    { key: 'credentials', labelKey: 'settings.signflow.stepCredentials' },
                    { key: 'games', labelKey: 'settings.signflow.stepGames' },
                    { key: 'coins', labelKey: 'settings.signflow.stepCoins' },
                  ]
                : [
                    { key: 'name', labelKey: 'settings.signflow.stepName' },
                    { key: 'credentials', labelKey: 'settings.signflow.stepCredentials' },
                    { key: 'coins', labelKey: 'settings.signflow.stepCoins' },
                  ]
              const coinsStepIndex = stepDefs.length - 1
              const lastStep = stepDefs.length - 1
              const currentStep = Math.min(Math.max(Number(editor.step) || 0, 0), lastStep)
              const isEditMode = editor.mode === 'edit'
              const stepState = index => {
                if (index === currentStep) return 'current'

                if (isEditMode || index < currentStep) return 'done'
                return 'upcoming'
              }
              const stepClickable = index =>
                index !== currentStep && (isEditMode || index < currentStep)
              const goStep = async index => {
                if (index < 0 || index > lastStep) return
                if (!stepClickable(index)) return
                if (index > currentStep && currentStep === 1) {
                  const valid = await validateSignflowManualCredentials(editor)
                  if (!valid || signflow.editor !== editor) return
                }
                editor.step = index
              }
              const goNext = async () => {
                if (currentStep >= lastStep) return
                if (currentStep === 0) {
                  inlineValidation.signflowName.touched = true
                  inlineValidation.signflowName.typing = false
                  if (inlineSignflowName.value.state === 'invalid') {
                    focusInlineField('signflowName')
                    return
                  }
                }
                if (currentStep === 1) {
                  const valid = await validateSignflowManualCredentials(editor)
                  if (!valid || signflow.editor !== editor) return
                }
                editor.step = currentStep + 1
              }
              const goPrev = () => {
                if (currentStep > 0) editor.step = currentStep - 1
              }
              const stepperNode = h('div', {
                class: ['bettermas-stepper', { 'is-complete': isEditMode }],
                'data-step': currentStep + 1,
              }, [
                h(
                  'ol',
                  { class: 'bettermas-stepper-list' },
                  stepDefs.map((step, index) => {
                    const state = stepState(index)
                    const clickable = stepClickable(index)
                    return h(
                      'li',
                      { class: ['bettermas-stepper-item', `is-${state}`], key: step.key },
                      [
                        h(
                          'button',
                          {
                            type: 'button',
                            class: ['bettermas-stepper-btn', { 'is-clickable': clickable }],
                            disabled: !clickable,
                            'aria-current': state === 'current' ? 'step' : undefined,
                            onClick: () => void goStep(index),
                          },
                          [
                            h(
                              'span',
                              { class: 'bettermas-stepper-node' },
                              state === 'done'
                                ? [h(icons.CheckOutlined)]
                                : [String(index + 1)]
                            ),
                            h(
                              'span',
                              { class: 'bettermas-stepper-label' },
                              t(step.labelKey)
                            ),
                          ]
                        ),
                      ]
                    )
                  })
                ),
                h('div', { class: 'bettermas-stepper-compact' }, [
                  h(
                    'span',
                    { class: 'bettermas-stepper-compact-text' },
                    t('settings.signflow.stepProgress', {
                      current: currentStep + 1,
                      total: stepDefs.length,
                    })
                  ),
                  h(
                    'div',
                    {
                      class: ['bettermas-stepper-progress', { 'is-complete': isEditMode }],
                      role: 'progressbar',
                      'aria-valuemin': 1,
                      'aria-valuemax': stepDefs.length,
                      'aria-valuenow': currentStep + 1,
                    },
                    stepDefs.map((step, index) =>
                      h('span', {
                        key: step.key,
                        class: [
                          'bettermas-stepper-seg',
                          { 'is-active': isEditMode || index <= currentStep },
                        ],
                      })
                    )
                  ),
                ]),
              ])
              return h('div', { class: 'bettermas-sf-editor' }, [
                h('p', { class: 'bettermas-modal-desc' }, t('settings.signflow.editorDesc')),
                stepperNode,
                currentStep === 0
                  ? h('div', { class: 'bettermas-sf-editor-step', key: 'step-name' }, [
                h('div', { class: 'bettermas-sf-editor-section' }, [
                  h('div', { class: 'bettermas-field' }, [
                    h('div', { class: inlineControlClass(nameValidation.state) }, [
                      h(antd.Input, {
                        id: 'bettermas-signflow-name',
                        value: editor.name,
                        placeholder: ' ',
                        disabled: signflow.editorSaving,
                        spellcheck: false,
                        autocomplete: 'off',
                        ref: el => {
                          inlineFieldRefs.signflowName = el
                        },
                        'aria-invalid': nameValidation.state === 'invalid' ? 'true' : 'false',
                        'aria-describedby':
                          nameValidation.state === 'invalid'
                            ? 'bettermas-inline-signflowName-message'
                            : undefined,
                        'onUpdate:value': value => {
                          editor.name = value
                          inlineValidation.signflowName.edited = true
                          inlineValidation.signflowName.typing = true
                        },
                        onBlur: () => {
                          inlineValidation.signflowName.typing = false
                          if (inlineValidation.signflowName.edited) {
                            inlineValidation.signflowName.touched = true
                          }
                        },
                      }),
                      floatLabel(
                        'settings.signflow.name',
                        'settings.signflow.name',
                        'settings.signflow.nameDesc',
                        'bettermas-signflow-name'
                      ),
                      nameValidation.state === 'valid' ? inlineCheckIcon() : null,
                      nameValidation.state === 'invalid'
                        ? inlineMessageNode('signflowName', nameValidation.message)
                        : null,
                    ]),
                  ]),
                ]),
                      ])
                  : null,
                currentStep === 1
                  ? h('div', { class: 'bettermas-sf-editor-step', key: 'step-credentials' }, [
                h('div', { class: 'bettermas-sf-editor-section bettermas-sf-editor-tokens' }, [
                  h('div', { class: 'bettermas-sf-editor-section-head' }, [
                    h('span', { class: 'bettermas-sf-editor-section-title' }, [
                      t('settings.signflow.credentialsTitle'),
                      inlineHelp(
                        'settings.signflow.credentialsTitle',
                        editor.mode === 'edit'
                          ? 'settings.signflow.tokensKeepHint'
                          : 'settings.signflow.tokensDesc'
                      ),
                    ]),
                  ]),
                  h(
                    'div',
                    { class: 'bettermas-sf-editor-token-list' },
                    SIGNFLOW_TOKEN_FIELDS.map(item => {
                      const useSms = Boolean(item.smsPlatform) && !item.qrPlatform
                      let loginControl = h('span', { class: 'bettermas-sf-editor-token-qr-slot' })
                      if (item.qrPlatform || item.smsPlatform) {
                        loginControl = h(
                          antd.Button,
                          {
                            class: 'bettermas-sf-editor-token-qr',
                            icon: h(
                              useSms ? icons.SafetyCertificateOutlined : icons.QrcodeOutlined
                            ),
                            disabled: signflow.editorSaving,
                            onClick: () => {
                              if (useSms) openSignflowSms(item.smsPlatform)
                              else void startSignflowQr(item.qrPlatform)
                            },
                          },
                          {
                            default: () =>
                              t(useSms ? 'settings.signflow.smsLogin' : 'settings.signflow.qrLogin'),
                          }
                        )
                      }
                      return h('div', { class: 'bettermas-sf-editor-token', key: item.field }, [
                        h('div', { class: 'bettermas-float-field' }, [
                          h(antd.Input.Password, {
                            id: `bettermas-signflow-token-${item.field}`,
                            value: editor.tokens[item.field] || '',
                            placeholder: ' ',
                            disabled: signflow.editorSaving,
                            autocomplete: 'new-password',
                            spellcheck: false,
                            'onUpdate:value': value => {
                              editor.tokens[item.field] = value
                              if (editor.credentialErrors?.[item.field]) {
                                delete editor.credentialErrors[item.field]
                              }
                              if (signflow.editorError) signflow.editorError = ''
                            },
                          }),
                          floatLabel(
                            item.labelKey,
                            null,
                            null,
                            `bettermas-signflow-token-${item.field}`
                          ),
                        ]),
                        loginControl,
                        editor.credentialErrors?.[item.field]
                          ? h(
                              'div',
                              {
                                class: 'bettermas-sf-editor-token-error',
                                role: 'alert',
                              },
                              String(editor.credentialErrors[item.field])
                            )
                          : null,
                      ])
                    })
                  ),
                ]),
                  ])
                  : null,
                currentStep === 2 && hasGameStep
                  ? h('div', { class: 'bettermas-sf-editor-step', key: 'step-games' }, [
                h('div', { class: 'bettermas-sf-editor-section bettermas-sf-editor-games' }, [
                      h('div', { class: 'bettermas-sf-editor-section-head' }, [
                        h('span', { class: 'bettermas-sf-editor-section-title' }, [
                          t('settings.signflow.gamesTitle'),
                          inlineHelp('settings.signflow.gamesTitle', 'settings.signflow.gamesDesc'),
                        ]),
                      ]),
                      h(
                        'div',
                        { class: 'bettermas-sf-editor-games-grid' },
                        gameOptions.map(item => {
                          const available = gameAvailable(item)
                          return h(
                            antd.Checkbox,
                            {
                              key: item.key,
                              class: [
                                'bettermas-sf-editor-game-option',
                                available ? '' : 'bettermas-sf-editor-game-option--disabled',
                              ]
                                .filter(Boolean)
                                .join(' '),
                              checked: available && editor.gameSwitches?.[item.key] === true,
                              disabled: signflow.editorSaving || !available,
                              onChange: event => {
                                if (!editor.gameSwitches) editor.gameSwitches = {}
                                editor.gameSwitches[item.key] = Boolean(event?.target?.checked)
                              },
                            },
                            {
                              default: () =>
                                h('span', { class: 'bettermas-sf-editor-game' }, [
                                  sfGameIcon(item),
                                  h(
                                    'span',
                                    { class: 'bettermas-sf-editor-game-name' },
                                    String(item.name || item.key)
                                  ),
                                ]),
                            }
                          )
                        })
                      ),
                    ]),
                  ])
                  : null,
                currentStep === coinsStepIndex
                  ? h('div', { class: 'bettermas-sf-editor-step', key: 'step-coins' }, [
                    h('div', { class: 'bettermas-sf-editor-section bettermas-sf-editor-coins' }, [
                      h('div', { class: 'bettermas-sf-editor-section-head' }, [
                        h('span', { class: 'bettermas-sf-editor-section-title' }, [
                          t('settings.signflow.coinsTitle'),
                          inlineHelp('settings.signflow.coinsTitle', 'settings.signflow.coinsDesc'),
                        ]),
                      ]),
                      h(
                        'div',
                        { class: 'bettermas-sf-editor-coin-list' },
                        [
                          {
                            field: 'miyousheCoin',
                            platform: 'miyoushe',
                            titleKey: 'settings.signflow.miyousheCoin',
                            descKey: 'settings.signflow.miyousheCoinDesc',
                          },
                          {
                            field: 'kuroCoin',
                            platform: 'kuro',
                            titleKey: 'settings.signflow.kuroCoin',
                            descKey: 'settings.signflow.kuroCoinDesc',
                          },
                          {
                            field: 'taygedoCoin',
                            platform: 'taygedo',
                            titleKey: 'settings.signflow.taygedoCoin',
                            descKey: 'settings.signflow.taygedoCoinDesc',
                          },
                        ].map(coin =>
                          h(
                            'div',
                            {
                              key: coin.field,
                              class: 'bettermas-sf-editor-coin-item',
                              'data-coin-field': coin.field,
                            },
                            switchRow(
                              coin.titleKey,
                              coin.descKey,
                              Boolean(signflow[coin.field]),
                              value => {
                                handleSignflowCoinToggle(coin.field, Boolean(value))
                              },
                              behaviorSwitchBusy('signflow'),
                              {
                                pending: behaviorSwitchPending('signflow', coin.field),
                                error: behaviorSwitchError('signflow', coin.field),
                              },
                              sfCommunityIconUrl(coin.platform)
                            )
                          )
                        )
                      ),
                    ]),
                  ])
                  : null,
                signflow.editorError
                  ? h('div', { class: 'bettermas-sf-editor-error' }, signflow.editorError)
                  : null,
                h('div', { class: 'bettermas-sf-editor-actions' }, [
                  h('div', { class: 'bettermas-sf-editor-actions-group' }, [
                    currentStep === 0
                      ? h(
                          antd.Button,
                          {
                            disabled: signflow.editorSaving,
                            onClick: closeSignflowEditor,
                          },
                          { default: () => t('settings.signflow.cancel') }
                        )
                      : h(
                          antd.Button,
                          {
                            disabled: signflow.editorSaving,
                            onClick: goPrev,
                          },
                          { default: () => t('settings.signflow.prevStep') }
                        ),
                  ]),
                  h('div', { class: 'bettermas-sf-editor-actions-group' }, [
                    currentStep < lastStep
                      ? h(
                          antd.Button,
                          {
                            type: 'primary',
                            disabled: signflow.editorSaving || signflow.credentialValidating,
                            loading: signflow.credentialValidating,
                            onClick: () => void goNext(),
                          },
                          { default: () => t('settings.signflow.nextStep') }
                        )
                      : h(
                          antd.Button,
                          {
                            type: 'primary',
                            icon: h(icons.SaveOutlined),
                            loading: signflow.editorSaving,
                            onClick: () => void saveSignflowAccount(),
                          },
                          { default: () => t('settings.signflow.saveAccount') }
                        ),
                  ]),
                ]),
              ])
            },
          }
        )

        const qrState = signflow.qr
        const qrStatusText = (() => {
          switch (qrState.status) {
            case 'Loading':
            case 'Waiting':
            case 'Init':
            case 'Created':
              return t('settings.signflow.qrWaiting')
            case 'Scanned':
              return t('settings.signflow.qrScanned')
            case 'Expired':
              return t('settings.signflow.qrExpired')
            case 'Canceled':
              return t('settings.signflow.qrCanceled')
            case 'Error':
              return qrState.message || t('settings.signflow.qrFailed')
            default:
              return t('settings.signflow.qrWaiting')
          }
        })()
        const qrSwitchItem = SIGNFLOW_TOKEN_FIELDS.find(
          item => item.qrPlatform === qrState.platform && item.smsPlatform
        )
        const qrModal = h(
          antd.Modal,
          {
            open: Boolean(qrState.open),
            title: qrState.label
              ? `${t('settings.signflow.qrTitle')} · ${qrState.label}`
              : t('settings.signflow.qrTitle'),
            footer: null,
            width: 440,
            centered: true,
            destroyOnClose: true,
            wrapClassName: 'bettermas-sf-sms-modal bettermas-sf-qr-modal bettermas-modal',
            afterClose: () => restoreModalFocus('qr'),
            onCancel: () => void closeSignflowQr(true),
          },
          {
            default: () =>
              h(
                'div',
                {
                  class: 'bettermas-sf-qr',
                  style: {
                    display: 'flex',
                    flexDirection: 'column',
                    alignItems: 'center',
                    gap: '14px',
                    padding: '0',
                  },
                },
                [
                  qrState.qrUrl
                    ? h('div', { class: 'bettermas-sf-qr-code' }, [
                        h(antd.QRCode, { value: qrState.qrUrl, size: 200, bordered: false }),
                      ])
                    : h(
                        'div',
                        {
                          class: 'bettermas-sf-qr-loading',
                          style: {
                            minHeight: '200px',
                            display: 'flex',
                            alignItems: 'center',
                            justifyContent: 'center',
                          },
                        },
                        [
                          qrState.status === 'Error'
                            ? null
                            : h('span', {
                                class: 'bettermas-skel-block bettermas-skel-qr',
                                'aria-hidden': 'true',
                              }),
                        ]
                      ),
                  h(
                    'div',
                    {
                      class: 'bettermas-sf-qr-status',
                      style: {
                        fontSize: '14px',
                        fontWeight: '600',
                        color: '#2b3140',
                        textAlign: 'center',
                        lineHeight: '20px',
                      },
                    },
                    qrStatusText
                  ),
                  h(
                    'div',
                    {
                      class: 'bettermas-sf-sms-actions bettermas-sf-qr-actions',
                      style: { alignSelf: 'stretch' },
                    },
                    [
                      qrSwitchItem
                        ? h(
                            antd.Button,
                            {
                              type: 'link',
                              class: 'bettermas-sf-mode-switch',
                              icon: h(icons.SwapOutlined),
                              onClick: switchSignflowQrToSms,
                            },
                            { default: () => t('settings.signflow.switchToSms') }
                          )
                        : null,
                      h(
                        antd.Button,
                        { onClick: () => void closeSignflowQr(true) },
                        { default: () => t('settings.signflow.cancel') }
                      ),
                      ['Expired', 'Canceled', 'Error'].includes(qrState.status)
                        ? h(
                            antd.Button,
                            {
                              type: 'primary',
                              onClick: () => void startSignflowQr(qrState.platform),
                            },
                            { default: () => t('settings.signflow.qrRegenerate') }
                          )
                        : null,
                    ]
                  ),
                ]
              ),
          }
        )

        const smsState = signflow.sms
        const smsPhoneValid = /^1[3-9]\d{9}$/.test(String(smsState.phone || '').trim())
        const smsSendLabel = smsState.sending
          ? t('settings.signflow.smsSending')
          : smsState.cooldown > 0
            ? t('settings.signflow.smsCooldown', { seconds: smsState.cooldown })
            : smsState.sent
              ? t('settings.signflow.smsResend')
              : t('settings.signflow.smsSend')
        const smsSwitchItem = SIGNFLOW_TOKEN_FIELDS.find(
          item => item.smsPlatform === smsState.platform && item.qrPlatform
        )
        const smsPasswordSwitchItem = SIGNFLOW_TOKEN_FIELDS.find(
          item => item.smsPlatform === smsState.platform && item.passwordLogin
        )
        const smsModal = h(
          antd.Modal,
          {
            open: Boolean(smsState.open),
            title: smsState.label
              ? `${t('settings.signflow.smsTitle')} · ${smsState.label}`
              : t('settings.signflow.smsTitle'),
            footer: null,
            width: 440,
            centered: true,
            destroyOnClose: true,
            wrapClassName: 'bettermas-sf-sms-modal bettermas-modal',
            maskClosable: !smsState.sending && !smsState.loggingIn,
            keyboard: !smsState.sending && !smsState.loggingIn,
            afterClose: () => restoreModalFocus('sms'),
            onCancel: () => void closeSignflowSms(true),
          },
          {
            default: () => {
              const phoneValidation = inlineSmsPhone.value
              return h('div', { class: 'bettermas-sf-sms' }, [
                h('div', { class: 'bettermas-sf-sms-field' }, [
                  h(
                    'div',
                    {
                      class: [
                        'bettermas-inline-control',
                        'bettermas-float-host',
                        `bettermas-inline-control--${phoneValidation.state}`,
                      ],
                    },
                    [
                      h(antd.Input, {
                        id: 'bettermas-signflow-sms-phone',
                        value: smsState.phone,
                        placeholder: ' ',
                        inputmode: 'tel',
                        autocomplete: 'off',
                        maxlength: 11,
                        disabled:
                          Boolean(smsState.loginId) || smsState.sending || smsState.loggingIn,
                        ref: el => {
                          inlineFieldRefs.smsPhone = el
                        },
                        'aria-invalid': phoneValidation.state === 'invalid' ? 'true' : 'false',
                        'aria-describedby':
                          phoneValidation.state === 'invalid'
                            ? 'bettermas-inline-smsPhone-message'
                            : undefined,
                        'onUpdate:value': value => {
                          smsState.phone = String(value || '').replace(/\D/g, '').slice(0, 11)
                          inlineValidation.smsPhone.edited = true
                          inlineValidation.smsPhone.typing = true
                        },
                        onBlur: () => {
                          inlineValidation.smsPhone.typing = false
                          if (inlineValidation.smsPhone.edited) {
                            inlineValidation.smsPhone.touched = true
                          }
                        },
                      }),
                      floatLabel(
                        'settings.signflow.smsPhone',
                        null,
                        null,
                        'bettermas-signflow-sms-phone'
                      ),
                      phoneValidation.state === 'valid' ? inlineCheckIcon() : null,
                      phoneValidation.state === 'invalid'
                        ? inlineMessageNode('smsPhone', phoneValidation.message)
                        : null,
                    ]
                  ),
                ]),
                h('div', { class: 'bettermas-sf-sms-field' }, [
                  h('span', { class: 'bettermas-sf-sms-label' }, t('settings.signflow.smsCode')),
                  h('div', { class: 'bettermas-sf-sms-code-row' }, [
                    h(
                      'div',
                      {
                        class: 'bettermas-sf-otp',
                        role: 'group',
                        'aria-label': t('settings.signflow.smsCode'),
                      },
                      (() => {
                        const nodes = []
                        const codeDisabled =
                          !smsState.sent || smsState.sending || smsState.loggingIn
                        const cells = smsState.codeCells || []
                        for (let index = 0; index < SIGNFLOW_SMS_CODE_LENGTH; index += 1) {
                          const digit = String(cells[index] || '')
                          nodes.push(
                            h('input', {
                              key: `sms-code-${index}`,
                              type: 'text',
                              class: [
                                'bettermas-sf-otp-box',
                                digit ? 'bettermas-sf-otp-box--filled' : '',
                              ],
                              value: digit,
                              maxlength: 1,
                              inputmode: 'numeric',
                              pattern: '[0-9]*',
                              autocomplete: index === 0 ? 'one-time-code' : 'off',
                              name: `bettermas-sms-code-${index}`,
                              disabled: codeDisabled,
                              'aria-label': `${t('settings.signflow.smsCode')} ${index + 1}/${SIGNFLOW_SMS_CODE_LENGTH}`,
                              ref: el => {
                                smsCodeInputs[index] = el
                              },
                              onInput: event => handleSignflowSmsCodeInput(event, index),
                              onKeydown: event => handleSignflowSmsCodeKeydown(event, index),
                              onPaste: event => handleSignflowSmsCodePaste(event, index),
                              onFocus: event => {
                                try {
                                  event.target.select()
                                } catch (error) {

                                }
                              },
                            })
                          )
                        }
                        return nodes
                      })()
                    ),
                    h(
                      antd.Button,
                      {
                        class: 'bettermas-sf-sms-send',
                        loading: smsState.sending,
                        disabled:
                          smsState.loggingIn ||
                          smsState.cooldown > 0 ||
                          (!smsState.loginId && !smsPhoneValid),
                        onClick: () => void requestSignflowSmsCode(),
                      },
                      { default: () => smsSendLabel }
                    ),
                  ]),
                ]),
                smsState.message
                  ? h(
                      'div',
                      {
                        class: [
                          'bettermas-sf-sms-message',
                          smsState.status === 'ok' ? 'bettermas-sf-sms-message--ok' : 'bettermas-sf-sms-message--error',
                        ].join(' '),
                      },
                      smsState.message
                    )
                  : null,
                h('div', { class: 'bettermas-sf-sms-actions' }, [
                  smsSwitchItem
                    ? h(
                        antd.Button,
                        {
                          type: 'link',
                          class: 'bettermas-sf-mode-switch',
                          icon: h(icons.SwapOutlined),
                          disabled: smsState.sending || smsState.loggingIn,
                          onClick: switchSignflowSmsToQr,
                        },
                        { default: () => t('settings.signflow.switchToQr') }
                      )
                    : null,
                  smsPasswordSwitchItem
                    ? h(
                        antd.Button,
                        {
                          type: 'link',
                          class: 'bettermas-sf-mode-switch',
                          icon: h(icons.SwapOutlined),
                          disabled: smsState.sending || smsState.loggingIn,
                          onClick: switchSignflowSmsToPassword,
                        },
                        { default: () => t('settings.signflow.switchToPassword') }
                      )
                    : null,
                  h(
                    antd.Button,
                    {
                      disabled: smsState.loggingIn,
                      onClick: () => void closeSignflowSms(true),
                    },
                    { default: () => t('settings.signflow.cancel') }
                  ),
                  h(
                    antd.Button,
                    {
                      type: 'primary',
                      loading: smsState.loggingIn,
                      disabled: smsState.sending || !smsState.sent,
                      onClick: () => void submitSignflowSmsLogin(),
                    },
                    { default: () => t('settings.signflow.smsSubmit') }
                  ),
                ]),
              ])
            },
          }
        )

        const captchaScriptUrl = pluginStaticAssetUrl('geetest.js')
        const captchaConfig = JSON.stringify({
          nonce: smsState.captchaNonce,
          mode: smsState.captchaMode || 'geetest4',
          captchaId: smsState.captchaId || smsState.captchaGt || '',
          gt: smsState.captchaGt || smsState.captchaId || '',
          challenge: smsState.captchaChallenge || '',
          riskType: smsState.captchaRiskType || '',
          userInfo: smsState.captchaSessionId
            ? JSON.stringify({ session_id: smsState.captchaSessionId })
            : '',
          newCaptcha: smsState.captchaNewCaptcha !== false,
        }).replace(/</g, '\\u003c')
        const captchaDoc =
          captchaScriptUrl && smsState.captchaNonce
            ? [
                '<!doctype html><html lang="zh-CN"><head><meta charset="UTF-8">',
                '<style>html,body{margin:0;padding:0;background:#fff;color:#555;font:14px/1.5 system-ui,-apple-system,"Microsoft YaHei",sans-serif}#status{margin:0 0 10px;text-align:center;min-height:21px}#captcha{min-height:320px}</style>',
                '</head><body><p id="status">正在加载验证，请稍候…</p><div id="captcha"></div>',
                `<script>window.__BETTERMAS_SMS_CAPTCHA__=${captchaConfig};<\/script>`,
                `<script src="${captchaScriptUrl.replace(/"/g, '&quot;')}"><\/script>`,
                '</body></html>',
              ].join('')
            : ''
        const smsCaptchaModal = h(
          antd.Modal,
          {
            open: Boolean(smsState.captchaOpen),
            title: t('settings.signflow.smsCaptchaTitle'),
            footer: null,
            width: 440,
            centered: true,
            destroyOnClose: true,
            wrapClassName: 'bettermas-sf-sms-modal bettermas-sf-captcha-modal bettermas-modal',
            maskClosable: true,
            afterClose: () => restoreModalFocus('captcha'),
            onCancel: closeSignflowSmsCaptcha,
          },
          {
            default: () =>
              h('div', { class: 'bettermas-sf-captcha-wrap' }, [
                h('p', { class: 'bettermas-modal-desc' }, t('settings.signflow.smsCaptchaDesc')),
                h('div', { class: 'bettermas-sf-captcha' }, [
                  smsState.captchaError
                    ? h('div', { class: 'bettermas-sf-captcha-error' }, [
                        h(
                          'div',
                          { class: 'bettermas-sf-sms-message bettermas-sf-sms-message--error' },
                          smsState.captchaError
                        ),
                      ])
                    : captchaDoc
                      ? h('iframe', {
                          key: smsState.captchaNonce,
                          ref: el => {
                            smsCaptchaFrame = el
                          },
                          srcdoc: captchaDoc,
                          class: 'bettermas-sf-captcha-frame',
                          title: t('settings.signflow.smsCaptchaTitle'),
                        })
                      : h(
                          'div',
                          { class: 'bettermas-sf-sms-message bettermas-sf-sms-message--error' },
                          t('settings.signflow.smsCaptchaFailed')
                        ),
                ]),
                h('div', { class: 'bettermas-sf-sms-actions bettermas-sf-captcha-actions' }, [
                  h(
                    antd.Button,
                    { onClick: closeSignflowSmsCaptcha },
                    { default: () => t('settings.signflow.cancel') }
                  ),
                  smsState.captchaError || !captchaDoc
                    ? h(
                        antd.Button,
                        {
                          type: 'primary',
                          onClick: openSignflowSmsCaptcha,
                        },
                        { default: () => t('settings.signflow.smsCaptchaRetry') }
                      )
                    : null,
                ]),
              ]),
          }
        )

        const accountsPanel = h('div', { class: 'bettermas-form-panel bettermas-log-panel bettermas-sf-panel' }, [
          h('div', { class: 'bettermas-sf-section-head' }, [
            h('div', { class: 'bettermas-log-section-title' }, [
              h(icons.UserOutlined, { class: 'bettermas-log-section-icon' }),
              h('span', {}, [
                t('settings.signflow.accountsTitle'),
                inlineHelp('settings.signflow.accountsTitle', 'settings.signflow.tokensDesc'),
              ]),
            ]),
            visibleAccounts.length
              ? h('div', { class: 'bettermas-sf-account-toolbar' }, [
                  actionButtons,
                  h(antd.Button, {
                    size: 'small',
                    icon: h(icons.PlusOutlined),
                    disabled: busy || Boolean(signflow.editor),
                    onClick: () => void openSignflowEditor(null),
                  }, { default: () => t('settings.signflow.add') }),
                ])
              : h('div', { class: 'bettermas-sf-account-toolbar' }, [refreshSignflowButton]),
          ]),
          signflow.error
            ? h('div', { class: 'bettermas-sf-error' }, String(signflow.error))
            : null,
          visibleAccounts.length
            ? h('div', { class: 'bettermas-sf-accounts' }, visibleAccounts.map(renderAccount))
            : renderEmptyState({
                kind: 'account',
                className: 'bettermas-sf-accounts-empty',
                title: t('settings.emptyState.signflowAccountsTitle'),
                description: t('settings.emptyState.signflowAccountsDesc'),
                actionLabel: t('settings.emptyState.signflowAccountsAction'),
                actionIcon: h(icons.PlusOutlined),
                actionDisabled: busy || Boolean(signflow.editor),
                onAction: () => void openSignflowEditor(null),
              }),
        ])

        const statusBanner = h('div', { class: 'bettermas-status-banner' }, [
          h('div', { class: 'bettermas-status-main' }, [
            h(ui.StatusChip, { tone: signflow.enabled ? 'success' : 'neutral' }, {
              default: () =>
                signflow.enabled ? t('settings.enabled') : t('settings.disabled'),
            }),
            adaptiveTip(
              providersText,
              h(
                antd.Tag,
                {
                  color: 'blue',
                  bordered: false,
                  class: 'bettermas-account-tag',
                },
                {
                  default: () => [
                    h(icons.UserOutlined, { class: 'bettermas-account-tag-icon' }),
                    h(
                      'span',
                      {},
                      t('settings.signflow.accountsCount', { count: visibleAccounts.length })
                    ),
                  ],
                }
              )
            ),
          ]),
          h('div', { class: 'bettermas-status-actions' }, [
            h(
              antd.Tag,
              {
                color: signflow.enabled && visibleAccounts.length ? 'green' : 'default',
                bordered: false,
                class: 'bettermas-account-tag',
              },
              {
                default: () => [
                  h(icons.ClockCircleOutlined, { class: 'bettermas-account-tag-icon' }),
                  h('span', {}, nextDueText),
                ],
              }
            ),
          ]),
        ])

        const pwdModal = h(
          antd.Modal,
          {
            open: Boolean(signflow.pwd.open),
            title: t('settings.signflow.passwordLoginTitle'),
            footer: null,
            width: 440,
            centered: true,
            destroyOnClose: true,
            wrapClassName: 'bettermas-sf-sms-modal bettermas-sf-pwd-modal bettermas-modal',
            maskClosable: !signflow.pwd.busy,
            keyboard: !signflow.pwd.busy,
            afterClose: () => restoreModalFocus('pwd'),
            onCancel: () => closeSignflowPasswordLogin(),
          },
          {
            default: () =>
              h('div', { class: 'bettermas-sf-sms bettermas-sf-pwd' }, [
                h(
                  'div',
                  { class: 'bettermas-sf-pwd-desc' },
                  t('settings.signflow.passwordLoginDesc')
                ),
                h('div', { class: 'bettermas-float-field' }, [
                  h(antd.Input, {
                    id: 'bettermas-signflow-pwd-account',
                    value: signflow.pwd.phone,
                    placeholder: ' ',
                    disabled: signflow.pwd.busy,
                    autocomplete: 'off',
                    maxlength: 32,
                    'onUpdate:value': value => {
                      signflow.pwd.phone = value
                    },
                    onPressEnter: () => void submitSignflowPasswordLogin(),
                  }),
                  floatLabel(
                    'settings.signflow.passwordAccountPlaceholder',
                    null,
                    null,
                    'bettermas-signflow-pwd-account'
                  ),
                ]),
                h('div', { class: 'bettermas-float-field' }, [
                  h(antd.Input.Password, {
                    id: 'bettermas-signflow-pwd-password',
                    value: signflow.pwd.password,
                    placeholder: ' ',
                    disabled: signflow.pwd.busy,
                    autocomplete: 'off',
                    'onUpdate:value': value => {
                      signflow.pwd.password = value
                    },
                    onPressEnter: () => void submitSignflowPasswordLogin(),
                  }),
                  floatLabel(
                    'settings.signflow.passwordPlaceholder',
                    null,
                    null,
                    'bettermas-signflow-pwd-password'
                  ),
                ]),
                signflow.pwd.message
                  ? h(
                      'div',
                      { class: 'bettermas-sf-sms-message bettermas-sf-sms-message--error', role: 'alert' },
                      signflow.pwd.message
                    )
                  : null,
                h('div', { class: 'bettermas-sf-sms-actions bettermas-sf-pwd-actions' }, [
                  h(
                    antd.Button,
                    {
                      type: 'link',
                      class: 'bettermas-sf-mode-switch',
                      icon: h(icons.SwapOutlined),
                      disabled: signflow.pwd.busy,
                      onClick: switchSignflowPasswordToSms,
                    },
                    { default: () => t('settings.signflow.switchToSms') }
                  ),
                  h(
                    antd.Button,
                    { disabled: signflow.pwd.busy, onClick: closeSignflowPasswordLogin },
                    { default: () => t('settings.signflow.cancel') }
                  ),
                  h(
                    antd.Button,
                    {
                      type: 'primary',
                      loading: signflow.pwd.busy,
                      onClick: () => void submitSignflowPasswordLogin(),
                    },
                    { default: () => t('settings.signflow.passwordSubmit') }
                  ),
                ]),
              ]),
          }
        )

        const actionBar = h('div', { class: 'bettermas-action-bar bettermas-action-bar--end' }, [
          autoSaveStatus('signflow'),
        ])

        return [
          statusBanner,
          h('div', { class: 'bettermas-sf' }, [
            settingsPanel,
            accountsPanel,
            actionBar,
            editorModal,
            pwdModal,
            qrModal,
            smsModal,
            smsCaptchaModal,
          ]),
        ]
      }

      const behaviorCard = (key, titleKey, helpKey, body, checked, onToggle, disabled = false) => {
        const enabledPending = behaviorSwitchPending(key, 'enabled')
        const enabledError = behaviorSwitchError(key, 'enabled')
        return h(
          ui.SectionCard,
          {
            variant: 'card',
            class: [
              'bettermas-settings-card',
              'bettermas-behavior-card',
              {
                'is-expanded': behaviorExpanded[key],
                'is-focus-expanding': focusExpandingKey.value === key,
              },
            ],
            'data-bettermas-behavior': key,
            'data-expanded': behaviorExpanded[key] ? 'true' : 'false',
          },
          {
            title: () =>
              h('span', { class: 'bettermas-card-title' }, [
                h('span', {}, t(titleKey)),
                help(titleKey, helpKey),
              ]),
            actions: () =>
              h(
                'div',
                {
                  class: [
                    'bettermas-header-actions',
                    {
                      'is-optimistic-pending': enabledPending,
                      'is-optimistic-error': Boolean(enabledError),
                    },
                  ],
                },
                [
                  behaviorDirty[key].value
                    ? h(
                        antd.Tag,
                        { color: 'orange', bordered: false, class: 'bettermas-unsaved-tag' },
                        { default: () => t('settings.unsaved') }
                      )
                    : null,
                  optimismErrorNode(enabledError, 'bettermas-optimistic-error--header'),
                  optimisticSpinnerSlot(enabledPending),
                  h(antd.Switch, {
                    checked,
                    disabled: behaviorSwitchBusy(key, Boolean(disabled)),
                    'aria-busy': enabledPending ? 'true' : undefined,
                    'aria-label': t(titleKey),
                    onChange: value => {
                      runOptimisticBehaviorToggle(key, 'enabled', () => onToggle(value))
                    },
                  }),
                  tooltipNode(
                    t(behaviorExpanded[key] ? 'settings.collapse' : 'settings.expand'),
                    h(antd.Button, {
                      size: 'small',
                      class: 'bettermas-expand-button',
                      icon: h(icons.DownOutlined, { class: 'bettermas-expand-icon' }),
                      'aria-label': t(
                        behaviorExpanded[key] ? 'settings.collapse' : 'settings.expand'
                      ),
                      'aria-expanded': behaviorExpanded[key],
                      onClick: () => {
                        setBehaviorExpanded(key, !behaviorExpanded[key])
                      },
                    }),
                    { single: true }
                  ),
                ]
              ),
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
                    behaviorExpanded[key]
                      ? h('div', { class: 'bettermas-expand-content' }, body)
                      : null,
                }
              ),
          }
        )
      }

      const renderBody = () => {
        const verifyButton = tooltipNode(
          t('settings.verify.hint'),
          h(
            antd.Button,
            {
              size: 'small',
              class: 'bettermas-verify-button',
              icon: h(icons.SafetyCertificateOutlined),
              loading: verify.loading,
              disabled: saving.value || loading.value,
              onClick: () => void runVerify(),
            },
            { default: () => t('settings.verify.button') }
          ),
          { single: true }
        )

        const statusBanner = h('div', { class: 'bettermas-status-banner' }, [
          h('div', { class: 'bettermas-status-main' }, [
            h(ui.StatusChip, { tone: statusTone.value }, { default: () => statusText.value }),
          ]),
          h('div', { class: 'bettermas-status-actions' }, [
            h(
              antd.Tag,
              { color: 'blue', bordered: false, class: 'bettermas-account-tag' },
              {
                default: () => [
                  h(icons.UserOutlined, { class: 'bettermas-account-tag-icon' }),
                  h('span', {}, detectedAccount.value || t('settings.empty')),
                ],
              }
            ),
            verifyButton,
          ]),
        ])

        const passwordValidation = inlinePassword.value
        const userNameValidation = inlineUserName.value
        const domainValidation = inlineDomain.value

        const passwordInput = h(antd.Input.Password, {
          id: 'bettermas-login-password',
          value: form.password,
          placeholder: ' ',
          disabled: saving.value,
          autocomplete: 'new-password',
          spellcheck: false,
          ref: el => {
            inlineFieldRefs.password = el
          },
          'aria-invalid': passwordValidation.state === 'invalid' ? 'true' : 'false',
          'aria-describedby':
            passwordValidation.state === 'invalid'
              ? 'bettermas-inline-password-message'
              : 'bettermas-inline-password-hint',
          'onUpdate:value': value => {
            form.password = value
            inlineValidation.password.serverMessage = ''
            inlineValidation.password.edited = true
            inlineValidation.password.typing = true
          },
          onBlur: () => {
            inlineValidation.password.typing = false
            if (inlineValidation.password.edited) {
              inlineValidation.password.touched = true
            }
          },
        })

        const userNameInput = h(antd.Input, {
          id: 'bettermas-login-username',
          value: form.userName,
          placeholder: ' ',
          disabled: saving.value,
          spellcheck: false,
          autocomplete: 'off',
          ref: el => {
            inlineFieldRefs.userName = el
          },
          'aria-invalid': userNameValidation.state === 'invalid' ? 'true' : 'false',
          'aria-describedby':
            userNameValidation.state === 'invalid'
              ? 'bettermas-inline-userName-message'
              : 'bettermas-inline-userName-hint',
          'onUpdate:value': value => {
            form.userName = value
            inlineValidation.userName.serverMessage = ''
            inlineValidation.password.serverMessage = ''
            inlineValidation.userName.edited = true
            inlineValidation.userName.typing = true
          },
          onBlur: () => {
            inlineValidation.userName.typing = false
            if (inlineValidation.userName.edited) {
              inlineValidation.userName.touched = true
            }
          },
        })
        const domainInput = h(antd.Input, {
          id: 'bettermas-login-domain',
          value: form.domain,
          placeholder: ' ',
          disabled: saving.value,
          spellcheck: false,
          autocomplete: 'off',
          ref: el => {
            inlineFieldRefs.domain = el
          },
          'aria-invalid': domainValidation.state === 'invalid' ? 'true' : 'false',
          'aria-describedby':
            domainValidation.state === 'invalid'
              ? 'bettermas-inline-domain-message'
              : 'bettermas-inline-domain-hint',
          'onUpdate:value': value => {
            form.domain = value
            inlineValidation.password.serverMessage = ''
            inlineValidation.domain.edited = true
            inlineValidation.domain.typing = true
          },
          onBlur: () => {
            inlineValidation.domain.typing = false
            if (inlineValidation.domain.edited) {
              inlineValidation.domain.touched = true
            }
          },
        })

        // 表单区块：用户名 / 域名 / 密码三栏横排，统一使用内联校验状态。
        const formPanel = h('div', { class: 'bettermas-form-panel bettermas-autologin-panel' }, [
          h('div', { class: 'bettermas-fields' }, [
            h('div', { class: 'bettermas-field' }, [
              h('div', { class: inlineControlClass(userNameValidation.state) }, [
                userNameInput,
                floatLabel(
                  'settings.user',
                  'settings.user',
                  'settings.helpUser',
                  'bettermas-login-username'
                ),
                userNameValidation.state === 'valid' ? inlineCheckIcon() : null,
                userNameValidation.state === 'invalid'
                  ? inlineMessageNode('userName', userNameValidation.message)
                  : null,
              ]),
              userNameValidation.state === 'invalid'
                ? null
                : fieldHintNode('userName', t('settings.userPlaceholder')),
            ]),
            h('div', { class: 'bettermas-field' }, [
              h('div', { class: inlineControlClass(domainValidation.state) }, [
                domainInput,
                floatLabel(
                  'settings.domain',
                  'settings.domain',
                  'settings.helpDomain',
                  'bettermas-login-domain'
                ),
                domainValidation.state === 'valid' ? inlineCheckIcon() : null,
                domainValidation.state === 'invalid'
                  ? inlineMessageNode('domain', domainValidation.message)
                  : null,
              ]),
              domainValidation.state === 'invalid'
                ? null
                : fieldHintNode('domain', t('settings.domainPlaceholder')),
            ]),
            h('div', { class: 'bettermas-field' }, [
              h('div', {
                class: [
                  ...inlineControlClass(passwordValidation.state),
                  { 'bettermas-float-host--raised': Boolean(status.value?.secretSaved) },
                ],
              }, [
                passwordInput,
                floatLabel(
                  'settings.password',
                  'settings.password',
                  'settings.helpPassword',
                  'bettermas-login-password'
                ),
                passwordValidation.state === 'valid' ? inlineCheckIcon() : null,
                passwordValidation.state === 'invalid'
                  ? inlineMessageNode('password', passwordValidation.message)
                  : null,
              ]),
              passwordValidation.state === 'invalid'
                ? null
                : fieldHintNode(
                    'password',
                    t(
                      status.value?.secretSaved
                        ? 'settings.passwordKeep'
                        : 'settings.passwordPlaceholder'
                    )
                  ),
            ]),
          ]),
        ])

        // 底部操作栏：无背景容器，左侧当前账户信息，右侧保存。
        const actionBar = h('div', { class: 'bettermas-action-bar' }, [
          h('div', { class: 'bettermas-form-footer-left' }, [
            detectedAccount.value
              ? h('span', { class: 'bettermas-detected' }, [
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
                    class: 'bettermas-fill-button',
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
                'bettermas-save-button',
                shaking.value ? 'bettermas-save-button--shake' : null,
              ],
              // 保留输入框焦点，避免 mousedown 先触发失焦校验导致错误文案撑开布局、按钮下移而吞掉第一次点击。
              onMousedown: event => event.preventDefault(),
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
                class: 'bettermas-settings-alert',
                message: t('settings.legacyWarning'),
              })
            : null,
          error.value
            ? h(antd.Alert, {
                type: 'error',
                showIcon: true,
                class: 'bettermas-settings-alert',
                message: error.value,
              }, {
                action: () =>
                  h(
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
                  class: 'bettermas-security-note',
                  message: t('settings.permissionHint'),
                },
                {
                  action: () =>
                    tooltipNode(
                      t('settings.permissionHintDismiss'),
                      h(antd.Button, {
                        type: 'text',
                        size: 'small',
                        class: 'bettermas-note-dismiss',
                        icon: h(icons.CloseOutlined),
                        'aria-label': t('settings.permissionHintDismiss'),
                        onClick: dismissPermissionHint,
                      }),
                      { single: true }
                    ),
                }
              ),
        ]

        return [statusBanner, formPanel, actionBar, ...alerts]
      }

      return () => {
        if (loading.value && !status.value) {
          return h('div', { class: 'bettermas-settings-page is-initial-loading' }, [
            settingsSkeletonNode(),
          ])
        }

        const verifyToastNode = h(Teleport, { to: 'body' }, [
          h(Transition, { name: 'bettermas-toast' }, {
            default: () =>
              verifyToast.visible
                ? h(
                    'div',
                    {
                      class: [
                        'bettermas-verify-toast',
                        `bettermas-verify-toast--${verifyToast.tone}`,
                      ],
                      role: 'status',
                      'aria-live': 'polite',
                    },
                    [
                      h(
                        'span',
                        { class: 'bettermas-verify-toast-icon' },
                        h(
                          verifyToast.tone === 'ok'
                            ? icons.CheckCircleFilled
                            : verifyToast.tone === 'warn'
                              ? icons.ExclamationCircleFilled ||
                                icons.ExclamationCircleOutlined ||
                                icons.CloseCircleFilled
                              : icons.CloseCircleFilled
                        )
                      ),
                      h('span', { class: 'bettermas-verify-toast-text' }, verifyToast.message),
                    ]
                  )
                : null,
          }),
        ])

        const undoSnackbarNode = h(Teleport, { to: 'body' }, [
          h(Transition, { name: 'bettermas-undo' }, {
            default: () =>
              undoSnackbar.visible
                ? h(
                    'div',
                    {
                      key: undoSnackbar.seq,
                      class: [
                        'bettermas-undo-snackbar',
                        { 'is-paused': undoSnackbar.paused },
                      ],
                      role: 'status',
                      'aria-live': 'polite',
                      onMouseenter: () => {
                        undoSnackbar.hovered = true
                        syncUndoSnackbarPause()
                      },
                      onMouseleave: () => {
                        undoSnackbar.hovered = false
                        syncUndoSnackbarPause()
                      },
                      onFocusin: () => {
                        undoSnackbar.focused = true
                        syncUndoSnackbarPause()
                      },
                      onFocusout: event => {
                        const next = event.relatedTarget
                        if (next && event.currentTarget && event.currentTarget.contains(next)) return
                        undoSnackbar.focused = false
                        syncUndoSnackbarPause()
                      },
                    },
                    [
                      h('span', { class: 'bettermas-undo-snackbar-text' }, undoSnackbar.message),
                      h(
                        'button',
                        {
                          type: 'button',
                          class: 'bettermas-undo-snackbar-action',
                          onClick: event => {
                            event.preventDefault()
                            event.stopPropagation()
                            undoPendingDelete()
                          },
                        },
                        t('settings.undo.action')
                      ),
                      h('span', {
                        class: 'bettermas-undo-snackbar-progress',
                        'aria-hidden': 'true',
                      }),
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
              class: 'bettermas-header-refresh',
              disabled: saving.value || loading.value,
              onClick: () => {
                void refreshSettings()
              },
            },
            { default: () => t('settings.refresh') }
          ),
        ])

        const autoLoginCard = h(
          ui.SectionCard,
          {
            variant: 'card',
            class: [
              'bettermas-settings-card',
              'bettermas-behavior-card',
              {
                'is-expanded': expanded.value,
                'is-focus-expanding': focusExpandingKey.value === 'autoLogin',
              },
            ],
            'data-bettermas-behavior': 'autoLogin',
            'data-expanded': expanded.value ? 'true' : 'false',
          },
          {
            title: () =>
              h('span', { class: 'bettermas-card-title' }, [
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
                      ? h('div', { class: 'bettermas-expand-content' }, renderBody())
                      : null,
                }
              ),
          }
        )

        const qqBotCard = h(
          ui.SectionCard,
          {
            variant: 'card',
            class: [
              'bettermas-settings-card',
              'bettermas-behavior-card',
              'bettermas-qqbot-card',
              {
                'is-expanded': qqBot.expanded,
              },
            ],
            'data-bettermas-behavior': 'qqbot',
            'data-expanded': qqBot.expanded ? 'true' : 'false',
          },
          {
            title: () =>
              h('span', { class: 'bettermas-card-title' }, [
                h('span', {}, t('settings.qqbot.title')),
                help('settings.qqbot.title', 'settings.qqbot.help'),
              ]),
            actions: () =>
              h('div', { class: 'bettermas-header-actions' }, [
                qqBot.saving ? optimisticSpinnerSlot(true) : null,
                h(antd.Switch, {
                  checked: qqBot.enabled,
                  disabled: qqBot.saving,
                  'aria-label': t('settings.qqbot.title'),
                  onChange: value => {
                    void saveQQBotEnabled(value)
                  },
                }),
                tooltipNode(
                  t(qqBot.expanded ? 'settings.collapse' : 'settings.expand'),
                  h(antd.Button, {
                    size: 'small',
                    class: 'bettermas-expand-button',
                    icon: h(icons.DownOutlined, { class: 'bettermas-expand-icon' }),
                    'aria-label': t(qqBot.expanded ? 'settings.collapse' : 'settings.expand'),
                    'aria-expanded': qqBot.expanded,
                    onClick: () => {
                      qqBot.expanded = !qqBot.expanded
                      if (qqBot.expanded) void loadQQBotStatus(true)
                    },
                  }),
                  { single: true }
                ),
              ]),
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
                    qqBot.expanded
                      ? h('div', { class: 'bettermas-expand-content' }, renderQQBotBody())
                      : null,
                }
              ),
          }
        )

        return h(
          'div',
          {
            class: [
              'bettermas-settings-page',
              {
                'is-skeleton-overlay': skeletonLeaving.value,
                'is-revealing': contentRevealing.value,
              },
            ],
            onClick: onPageClick,
          },
          [
          behaviorCard(
            'activity',
            'settings.activity.title',
            'settings.activity.help',
            renderActivityBody(),
            activity.enabled,
            value => {
              activity.enabled = value
            },
            activity.syncing
          ),
          behaviorCard(
            'resolution',
            'settings.resolution.title',
            'settings.resolution.help',
            renderResolutionBody(),
            behavior.resolution.enabled,
            value => {
              behavior.resolution.enabled = value
              // 关闭总开关后展开卡片，方便修改规则并保存。
              if (!value) behaviorExpanded.resolution = true
            }
          ),
          behaviorCard(
            'log',
            'settings.log.title',
            'settings.log.help',
            renderLogSummaryBody(),
            behavior.log.enabled,
            value => {
              behavior.log.enabled = value
            }
          ),
          behaviorCard(
            'recorder',
            'settings.recorder.title',
            'settings.recorder.help',
            renderRecorderBody(),
            behavior.recorder.enabled,
            value => {
              behavior.recorder.enabled = value
            }
          ),
          qqBotCard,
          behaviorCard(
            'ime',
            'settings.ime.title',
            'settings.ime.help',
            renderImeBody(),
            behavior.ime.enabled,
            value => {
              behavior.ime.enabled = value
              if (!value) behaviorExpanded.ime = true
            }
          ),
          autoLoginCard,
          behaviorCard(
            'signflow',
            'settings.signflow.title',
            'settings.signflow.help',
            renderSignflowBody(),
            signflow.enabled,
            value => {
              signflow.enabled = value
              if (!value) behaviorExpanded.signflow = true
            }
          ),
          skeletonLeaving.value
            ? settingsSkeletonNode({ overlay: true, leaving: true })
            : null,
          verifyToastNode,
          undoSnackbarNode,
          headerRefreshNode,
        ])
      }
    },
  })
})()
