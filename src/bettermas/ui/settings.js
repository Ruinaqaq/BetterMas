globalThis.__AUTO_MAS_PLUGIN_MODULE__ = (function () {
  const { vue, antd, ui, icons } = globalThis.__AUTO_MAS_HOST__
  const { computed, defineComponent, h, onBeforeUnmount, onMounted, reactive, ref, Teleport, Transition, TransitionGroup, watch } =
        vue


  // 安全提示告示的关闭记录：保存关闭时的插件版本。
  // 主 / 次版本变化（非热修更新）时重新显示；补丁版本（热修）保持隐藏。
  const NOTICE_STORAGE_KEY = 'bettermas.permissionHintDismissed'
  // 记录插件脚本自身地址，供面板静态资源（游戏图标）基于当前 revision 拼出 URL。
  const PLUGIN_SCRIPT_URL = (() => {
    try {
      const current = typeof document !== 'undefined' ? document.currentScript : null
      return current && current.src ? String(current.src) : ''
    } catch {
      return ''
    }
  })()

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
      const error = ref('')
      const status = ref(null)
      const runtime = ref(null)
      const behavior = reactive({
        resolution: { enabled: false, restore: true, rules: [] },
        ime: { enabled: false, lock: false, restore: true },
        log: { enabled: true, autoAfterTask: true, days: 7, attachToNotification: false },
      })
      const behaviorSaving = reactive({ resolution: false, ime: false, log: false, activity: false })
      // 四张功能卡片每次进入设置页都默认收起（无论是否启用）。
      const behaviorExpanded = reactive({ resolution: false, ime: false, log: false, activity: false })
      // 四张功能卡片各自的已保存快照，用于判断是否存在未保存修改。
      const behaviorBaseline = reactive({ resolution: '', ime: '', log: '', activity: '' })
      const behaviorLeaveAlert = reactive({ resolution: false, ime: false, log: false, activity: false })
      const behaviorAutoError = reactive({ resolution: '', ime: '', log: '', activity: '' })
      const behaviorSavePromises = { resolution: null, ime: null, log: null, activity: null }
      const BEHAVIOR_AUTO_SAVE_DELAY = 600
      const behaviorAutoSaveTimers = { resolution: null, ime: null, log: null, activity: null }
      let behaviorSaveChain = Promise.resolve()
      // 活动日历：自动同步活动结束时间 + 同步活动的游戏 + 同步状态 / 间隔 + 聚合时效台账与未来 7 天时间线的日期轴日历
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
        game: 'all',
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
        data: null,
      })
      const catalog = reactive({ presets: [], scripts: [], running: [] })
      const noteDismissed = ref(false)
      // 当前展开的帮助气泡（按帮助项的标题 i18n key 唯一标识）；滚动时收起，避免气泡脱离问号漂移。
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
      // 设置页标题区：隐藏宿主默认的「bettermas · 版本」副标题，把版本号做成标题右下角角标。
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

      // 测量标题文字字形墨迹的视觉底边（基线下方的实际落点），让版本角标底边与文字底线齐平，
      // 而不是与标题盒底边齐平（盒底边还包含字体行高的下沉留白，会让角标看起来偏低几个像素）。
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
        // 版本号统一不带前导 v：角标 CSS 的 ::after 会自己补 "v"。
        const version = match[1].trim().replace(/^[vV]/, '')
        const headingRect = heading.getBoundingClientRect()
        const titleRect = title.getBoundingClientRect()
        if (!headingRect.width || !titleRect.width) return
        if (headerSubtitle && headerSubtitle !== subtitle) cleanupHeaderBadge()
        headerHeading = heading
        headerSubtitle = subtitle
        // 紧挨标题文字右侧；底边与标题文字的视觉底线（字形墨迹底部）对齐。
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
          // 窗口宽度变化会改变标题落点，重新测量角标位置。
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
            // 首次读取失败时不让空快照把卡片标成「未保存」，否则离页确认会被卡住。
            behaviorBaseline.activity = activitySnapshot()
          }
        } finally {
          activity.loading = false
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
          // 先把 600ms 防抖中的游戏选择落库，确保后端按最新选择同步，避免同步中途旧配置覆盖视图。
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
          } else if (!skipped && !activity.sync?.ok) {
            showVerifyToast('fail', message || t('settings.activity.syncFailed'))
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
          // 发送通知前先落库待保存的游戏选择 / 开关，避免按旧配置生成图片通知。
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

      function applyBehavior() {
        const values = panel.values?.value || {}
        const resolution = values.Resolution || {}
        const inputMethod = values.InputMethod || {}
        const logValues = values.LogSummary || {}
        behavior.resolution.enabled = Boolean(resolution.FixedLaunch)
        behavior.resolution.restore = resolution.RestoreAfterTask !== false
        behavior.resolution.rules = parseRuleLines(resolution.GameResolutions || '')
        // 总开关 Enabled 与「任务期间固定英文输入法」LockEnglish 各自独立；
        // 旧配置没有 Enabled 时按 LockEnglish 兜底（后端也会做同样的迁移）。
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
        behaviorBaseline.resolution = resolutionSnapshot()
        behaviorBaseline.ime = imeSnapshot()
        behaviorBaseline.log = logSnapshot()
        behaviorLeaveAlert.resolution = false
        behaviorLeaveAlert.ime = false
        behaviorLeaveAlert.log = false
        behaviorAutoError.resolution = ''
        behaviorAutoError.ime = ''
        behaviorAutoError.log = ''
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

      // 活动日历的时间都是后端按北京时间（+08:00）输出的 ISO 串，直接截取月日时分，避免受本机时区影响。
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
          // 日志汇总读取失败不影响设置页其他功能，下次进入或点「读取日志」时重试。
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

      async function clearLogSummary() {
        if (logSummary.clearing) return
        logSummary.clearing = true
        try {
          const result = await panel.request('POST', '/log_summary/clear', {})
          if (!result?.ok || result.data?.code !== 200) {
            throw new Error(result?.data?.message || t('settings.log.clearFailed'))
          }
          logSummary.data = result.data.data || null
          logSummary.loaded = true
          showVerifyToast('ok', t('settings.log.cleared'))
        } catch (exception) {
          showVerifyToast(
            'fail',
            String(exception?.message || exception || t('settings.log.clearFailed'))
          )
        } finally {
          logSummary.clearing = false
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
          // 刷新失败不影响已保存结果，下次进入设置页会重新拉取。
        }
      }

      // 宿主 panel.saveConfig(..., 'commit') 成功后会自动弹一条 antd message（「配置已保存」）；
      // 插件自己已经有统一的气泡弹窗，这里清掉宿主的重复提示。
      function dismissHostMessage() {
        try {
          antd.message?.destroy?.()
        } catch {
          // 宿主未暴露 message 时忽略。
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

      async function loadCatalog() {
        try {
          const result = await panel.request('GET', '/catalog')
          if (!result.ok || result.data?.code !== 200) return
          const data = result.data.data || {}
          catalog.presets = Array.isArray(data.presets) ? data.presets : []
          catalog.scripts = Array.isArray(data.scripts) ? data.scripts : []
          catalog.running = Array.isArray(data.running) ? data.running : []
        } catch {
          // 目录接口不可用时保留手动输入，不影响分辨率设置本身。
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
        const ok = await load()
        if (ok) showVerifyToast('ok', t('settings.refreshed'))
        else showVerifyToast('fail', error.value || t('settings.loadFailed'))
      }

      async function save() {
        if (saving.value) return
        const enabled = form.enabled
        if (enabled && !form.userName.trim()) {
          showVerifyToast('fail', t('settings.userRequired'))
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
          showVerifyToast('ok', result.data.message || t('settings.saved'))
        } catch (exception) {
          error.value = String(exception?.message || exception || t('settings.saveFailed'))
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
      const behaviorDirty = {
        resolution: resolutionDirty,
        ime: imeDirty,
        log: logDirty,
        activity: activityDirty,
      }
      const anyDirty = computed(
        () =>
          dirty.value ||
          resolutionDirty.value ||
          imeDirty.value ||
          logDirty.value ||
          activityDirty.value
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
        if (behaviorAutoSaveTimers[key]) {
          clearTimeout(behaviorAutoSaveTimers[key])
          behaviorAutoSaveTimers[key] = null
        }
        behaviorAutoError[key] = ''
        if (!behaviorDirty[key].value) return
        behaviorAutoSaveTimers[key] = setTimeout(() => {
          behaviorAutoSaveTimers[key] = null
          void autoSaveBehavior(key)
        }, BEHAVIOR_AUTO_SAVE_DELAY)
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
            // 上一次保存失败时下面会按最新状态重新尝试。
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
                : saveLogSummary
        // 串行写入配置，避免分辨率 / 输入法 / 日志汇总几乎同时保存时互相覆盖宿主配置。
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
        // 同步把所有待保存项排入 behaviorSaveChain（宿主写入仍保持串行），
        // 避免卸载 / 关闭页面时只来得及发起第一张卡片的保存。
        const keys = ['resolution', 'ime', 'log', 'activity'].filter(
          key => behaviorDirty[key].value || behaviorSavePromises[key]
        )
        if (!keys.length) return true
        const results = await Promise.all(keys.map(key => autoSaveBehavior(key)))
        return results.every(Boolean)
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

      // 规则行新增 / 删除时平滑展开收起，避免新规则生硬地突然出现。
      // 使用明确的像素高度做过渡，并在下一帧再启动，避开新行挂载 4 个 Select 的首帧卡顿。
      const RULE_ANIM_MS = 220
      function onRuleEnter(el, done) {
        el.style.height = '0px'
        el.style.opacity = '0'
        el.style.transform = 'translateY(-4px)'
        const targetHeight = el.scrollHeight
        void el.offsetHeight
        window.requestAnimationFrame(() => {
          el.style.height = `${targetHeight}px`
          el.style.opacity = '1'
          el.style.transform = 'translateY(0)'
          window.setTimeout(done, RULE_ANIM_MS + 20)
        })
      }
      function onRuleAfterEnter(el) {
        el.style.height = ''
        el.style.opacity = ''
        el.style.transform = ''
      }
      function onRuleLeave(el, done) {
        const startHeight = el.scrollHeight
        el.style.height = `${startHeight}px`
        el.style.opacity = '1'
        el.style.transform = 'translateY(0)'
        void el.offsetHeight
        window.requestAnimationFrame(() => {
          el.style.height = '0px'
          el.style.opacity = '0'
          el.style.transform = 'translateY(-4px)'
          window.setTimeout(done, RULE_ANIM_MS + 20)
        })
      }
      function onRuleAfterLeave(el) {
        el.style.height = ''
        el.style.opacity = ''
        el.style.transform = ''
      }

      function showUnsavedWarning(autoOnly = false) {
        // 只有自动登录卡片是手动保存；下面三张卡片尽量先自动保存，仅在规则不完整 / 保存失败时弹窗。
        const dirtyBehaviorKeys = ['resolution', 'ime', 'log', 'activity'].filter(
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
        const options = {
          title: t('settings.unsavedLeaveTitle'),
          content,
          okText: t('settings.unsavedLeaveOk'),
          centered: true,
          onOk: clearAlert,
          afterClose: clearAlert,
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
        return ['resolution', 'ime', 'log', 'activity'].some(
          key => behaviorDirty[key].value || behaviorSavePromises[key]
        )
      }

      // 兜底拦截非点击触发的离页（快捷键、程序化路由跳转等）：
      // 能自动保存的先保存成功再放行，失败或自动登录卡片有手动草稿时留在本页。
      async function handleBeforeLeave() {
        if (!anyDirty.value && !behaviorNeedsFlush()) return true
        if (dirty.value) {
          if (behaviorNeedsFlush()) void flushBehaviorAutoSave()
          showUnsavedWarning(false)
          return false
        }
        if (!behaviorNeedsFlush()) return true
        const ok = await flushBehaviorAutoSave()
        if (ok && !anyDirty.value) return true
        showUnsavedWarning(true)
        return false
      }

      // 关闭 / 刷新页面时：先发起未完成保存，并让浏览器弹出离开确认，避免防抖窗口内的修改丢失。
      function onWindowBeforeUnload(event) {
        if (!anyDirty.value && !behaviorNeedsFlush()) return
        if (behaviorNeedsFlush()) void flushBehaviorAutoSave()
        event.preventDefault()
        event.returnValue = ''
      }

      // 未保存修改时拦截侧边栏菜单、返回按钮、路由链接等页面跳转。
      // 下面三张卡片会先立即自动保存，保存成功后自动继续跳转；规则不完整或失败才提示。
      function onDocumentClick(event) {
        if (autoNavBypass) return
        if (!anyDirty.value) return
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
            ok = await flushBehaviorAutoSave()
          } finally {
            autoNavBusy = false
          }
          if (ok && !anyDirty.value) {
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

      // 点击卡片头部任意空白区域（整个卡片气泡）即可展开 / 收起；开关、问号气泡、按钮等交互元素不触发。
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
        if (behaviorKey && Object.prototype.hasOwnProperty.call(behaviorExpanded, behaviorKey)) {
          behaviorExpanded[behaviorKey] = !behaviorExpanded[behaviorKey]
          return
        }
        expanded.value = !expanded.value
      }

      watch(
        () => panel.configRevision?.value,
        () => {
          // 自动保存进行中或用户还有草稿时，避免宿主配置回写覆盖正在编辑的内容。
          if (
            behaviorSaving.resolution ||
            behaviorSaving.ime ||
            behaviorSaving.log ||
            behaviorSaving.activity
          ) return
          if (resolutionDirty.value || imeDirty.value || logDirty.value || activityDirty.value) return
          applyBehavior()
        }
      )

      watch(resolutionSnapshot, () => handleBehaviorSnapshotChange('resolution'))
      watch(imeSnapshot, () => handleBehaviorSnapshotChange('ime'))
      watch(logSnapshot, () => handleBehaviorSnapshotChange('log'))
      watch(activitySnapshot, () => handleBehaviorSnapshotChange('activity'))

      // 帮助气泡挂载在 body 下，页面滚动（含插件设置页内部滚动容器）时不会跟着问号移动；
      // 滚动时直接收起当前打开的气泡，避免错位漂移。
      function onDocumentScroll() {
        if (helpOpenKey.value) helpOpenKey.value = ''
      }

      onMounted(() => {
        document.addEventListener('click', onDocumentClick, true)
        document.addEventListener('scroll', onDocumentScroll, true)
        window.addEventListener('beforeunload', onWindowBeforeUnload)
        if (typeof panel.registerBeforeLeave === 'function') {
          unregisterBeforeLeave = panel.registerBeforeLeave(handleBeforeLeave)
        }
        decorateHeaderBadge()
        window.setTimeout(decorateHeaderBadge, 60)
        if (document.fonts?.ready?.then) {
          // 字体加载完成后标题宽度可能变化，重新测量一次角标位置。
          document.fonts.ready.then(() => decorateHeaderBadge()).catch(() => {})
        }
        applyBehavior()
        void load()
      })
      onBeforeUnmount(() => {
        cleanupHeaderBadge()
        document.removeEventListener('click', onDocumentClick, true)
        document.removeEventListener('scroll', onDocumentScroll, true)
        window.removeEventListener('beforeunload', onWindowBeforeUnload)
        if (typeof unregisterBeforeLeave === 'function') {
          unregisterBeforeLeave()
          unregisterBeforeLeave = null
        }
        if (shakeTimer) clearTimeout(shakeTimer)
        if (leaveAlertTimer) clearTimeout(leaveAlertTimer)
        if (verifyToastTimer) clearTimeout(verifyToastTimer)
        // 组件卸载（含程序化跳转）前，把仍处于 600ms 防抖中的修改立即排队保存。
        if (behaviorNeedsFlush()) void flushBehaviorAutoSave()
        Object.keys(behaviorAutoSaveTimers).forEach(key => {
          if (behaviorAutoSaveTimers[key]) {
            clearTimeout(behaviorAutoSaveTimers[key])
            behaviorAutoSaveTimers[key] = null
          }
        })
      })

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

      // 展开内容里的小问号：悬停 / 聚焦显示轻量 Tooltip；卡片标题仍保留点击式 Popover（help）。
      const inlineHelp = (titleKey, contentKey) =>
        h(
          antd.Tooltip,
          {
            title: h('div', { class: 'bettermas-help-tooltip-content' }, t(contentKey)),
            placement: 'top',
            trigger: ['hover', 'focus'],
            overlayClassName: 'bettermas-help-tooltip',
          },
          {
            default: () =>
              h(
                'span',
                {
                  class: 'bettermas-help-trigger',
                  role: 'button',
                  tabindex: 0,
                  'aria-label': `${t(titleKey)}：${t(contentKey)}`,
                },
                h(icons.QuestionCircleOutlined)
              ),
          }
        )

      const label = (textKey, helpTitleKey, helpContentKey) =>
        h('span', { class: 'bettermas-field-label' }, [
          h('span', {}, t(textKey)),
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
            class: 'bettermas-expand-button',
            icon: h(expanded.value ? icons.DownOutlined : icons.RightOutlined),
            title: t(expanded.value ? 'settings.collapse' : 'settings.expand'),
            'aria-label': t(expanded.value ? 'settings.collapse' : 'settings.expand'),
            'aria-expanded': expanded.value,
            onClick: () => {
              expanded.value = !expanded.value
            },
          }),
        ])

      const switchRow = (titleKey, helpContentKey, checked, onChange, disabled = false) =>
        h('div', { class: 'bettermas-switch-row' }, [
          h('div', { class: 'bettermas-switch-text' }, [
            h('span', { class: 'bettermas-switch-title' }, [
              h('span', {}, t(titleKey)),
              helpContentKey ? inlineHelp(titleKey, helpContentKey) : null,
            ]),
          ]),
          h(antd.Switch, {
            checked,
            disabled,
            onChange,
          }),
        ])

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

      const scriptOptions = row => {
        const result = []
        const seen = new Set()
        const add = (value, label) => {
          const key = normalize(value)
          if (!key || seen.has(key)) return
          seen.add(key)
          result.push({ value, label })
        }
        add('*', `* · ${t('settings.resolution.anyScript')}`)
        catalog.scripts.forEach(item =>
          add(
            item.name,
            `${item.name}${t('settings.resolution.configured')}${
              item.game ? ` · ${item.game}` : ''
            }`
          )
        )
        catalog.presets.forEach(item =>
          add(item.script, `${item.script} · ${item.game}`)
        )
        if (row?.script) add(row.script, `${row.script}${t('settings.resolution.custom')}`)
        return result
      }

      const processOptions = row => {
        const result = []
        const seen = new Set()
        const add = (value, label) => {
          const key = normalize(value)
          if (!key || seen.has(key)) return
          seen.add(key)
          result.push({ value, label })
        }
        catalog.running.forEach(process =>
          add(process, `${process}${t('settings.resolution.running')}`)
        )
        const preset = presetForRow(row)
        ;(preset?.processes || []).forEach(process => add(process, process))
        catalog.presets.forEach(item => {
          ;(item.processes || []).forEach(process =>
            add(process, `${process} · ${item.game}`)
          )
        })
        catalog.scripts.forEach(item => {
          if (item.process) {
            add(item.process, `${item.process}${t('settings.resolution.fromScript')}`)
          }
        })
        if (row?.process) add(row.process, `${row.process}${t('settings.resolution.custom')}`)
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

      const renderResolutionBody = () => {
        const rows = behavior.resolution.rules.map((row, index) =>
          h('div', { class: 'bettermas-rule-item', key: row._key ?? `rule-${index}` }, [
            h('div', { class: 'bettermas-rule-row' }, [
            h(antd.Select, {
              value: row.script || undefined,
              class: 'bettermas-rule-script',
              options: scriptOptions(row),
              placeholder: t('settings.resolution.scriptPlaceholder'),
              showSearch: false,
              spellcheck: false,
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
              onChange: value => {
                row.process = value || ''
                if (value) applyProcessPreset(row)
              },
            }),
            h(antd.Select, {
              value: `${row.width}x${row.height}`,
              class: 'bettermas-rule-resolution',
              options: resolutionOptions(row),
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
              onChange: value => {
                row.mode = value
              },
            }),
            h(
              antd.Popconfirm,
              {
                title: t('settings.resolution.deleteConfirm'),
                okText: t('settings.resolution.deleteOk'),
                cancelText: t('settings.resolution.deleteCancel'),
                okType: 'danger',
                placement: 'topRight',
                onConfirm: () => {
                  behavior.resolution.rules.splice(index, 1)
                },
              },
              {
                default: () =>
                  h(antd.Button, {
                    type: 'text',
                    danger: true,
                    class: 'bettermas-rule-remove',
                    icon: h(icons.DeleteOutlined),
                    title: t('settings.resolution.remove'),
                    'aria-label': t('settings.resolution.remove'),
                  }),
              }
            ),
          ])
        ])
        )

        const empty = behavior.resolution.rules.length
          ? null
          : h('div', { class: 'bettermas-rule-empty' }, t('settings.resolution.empty'))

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
                    count: behavior.resolution.rules.length,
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

        return [
          statusBanner,
          h('div', { class: 'bettermas-form-panel bettermas-rule-panel' }, [
            h('div', { class: 'bettermas-rule-head' }, [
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
            ]),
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
            h('div', { class: 'bettermas-rule-toolbar' }, [
              h(
                antd.Button,
                {
                  type: 'dashed',
                  size: 'small',
                  class: 'bettermas-rule-add',
                  icon: h(icons.PlusOutlined),
                  onClick: () => {
                    behavior.resolution.rules.push({
                      _key: nextRuleKey(),
                      script: '',
                      process: '',
                      width: 1920,
                      height: 1080,
                      mode: 'window',
                    })
                  },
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
            ]),
            ruleErrorAlert,
            switchRow(
              'settings.resolution.restore',
              'settings.resolution.restoreDesc',
              behavior.resolution.restore,
              value => {
                behavior.resolution.restore = value
              }
            ),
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
            value => {
              behavior.ime.lock = value
            }
          ),
          switchRow(
            'settings.ime.restore',
            'settings.ime.restoreDesc',
            behavior.ime.restore,
            value => {
              behavior.ime.restore = value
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
        const data = logSummary.data || {}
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
              // 兼容旧版后端返回的扁平 materials：按 software 拆分展示，避免不同游戏混在一起。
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
              title: Array.isArray(material.scripts) ? material.scripts.join(' · ') : '',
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
                antd.Popconfirm,
                {
                  title: t('settings.log.clearConfirmTitle'),
                  description: t('settings.log.clearConfirmDesc'),
                  okText: t('settings.log.clearOk'),
                  cancelText: t('settings.log.clearCancel'),
                  okType: 'danger',
                  placement: 'topLeft',
                  disabled: logSummary.clearing || !canClear,
                  onConfirm: () => {
                    void clearLogSummary()
                  },
                },
                {
                  default: () =>
                    h(
                      antd.Button,
                      {
                        type: 'text',
                        size: 'small',
                        danger: true,
                        class: 'bettermas-log-clear',
                        icon: h(icons.DeleteOutlined),
                        disabled: logSummary.clearing || !canClear,
                      },
                      { default: () => t('settings.log.clear') }
                    ),
                }
              ),
            ]),
            h('div', { class: 'bettermas-status-actions' }, [
              h(
                antd.Button,
                {
                  type: 'default',
                  loading: logSummary.scanning,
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
                  disabled: logSummary.scanning,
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
            : h('div', { class: 'bettermas-log-empty' }, t('settings.log.materialsEmpty')),
          materialActions,
        ])

        const sourcesPanel = h('div', { class: 'bettermas-form-panel bettermas-log-panel' }, [
          h('div', { class: 'bettermas-log-section-title' }, [
            h(icons.FolderOpenOutlined, { class: 'bettermas-log-section-icon' }),
            h('span', {}, t('settings.log.sources')),
          ]),
          sources.length
            ? h(
                'div',
                { class: 'bettermas-log-sources' },
                sources.map((source, index) =>
                  h(
                    'div',
                    {
                      class: 'bettermas-log-source',
                      key: `${source.name || 'source'}-${index}`,
                      title: Array.isArray(source.dirs) ? source.dirs.join('\n') : '',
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
                )
              )
            : h('div', { class: 'bettermas-log-empty' }, t('settings.log.scanNone')),
        ])

        const settingsPanel = h('div', { class: 'bettermas-form-panel' }, [
          switchRow(
            'settings.log.auto',
            'settings.log.autoDesc',
            behavior.log.autoAfterTask,
            value => {
              behavior.log.autoAfterTask = value
            }
          ),
          switchRow(
            'settings.log.attach',
            'settings.log.attachDesc',
            behavior.log.attachToNotification,
            value => {
              behavior.log.attachToNotification = value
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
          materialsPanel,
          sourcesPanel,
          settingsPanel,
          runtimeNote(),
          actionBar,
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
                action: h(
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

        // ---- 活动日历基础常量：游戏图标与资源地址（游戏选择器 / 日历共用） ----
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
              // 回退到面板挂载信息。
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
        const gamePickerCompact = h(
          'div',
          { class: 'bettermas-activity-game-picker-compact' },
          [
            compactGameIcons.length
              ? h(
                  'span',
                  {
                    class: 'bettermas-activity-game-picker-icons',
                    'aria-hidden': 'true',
                    title: selectedGameOptions.map(option => String(option?.label || option?.value || '')).join('、'),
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
              : h(
                  'span',
                  { class: 'bettermas-activity-game-picker-empty' },
                  t('settings.activity.gamesNone')
                ),
            h(
              'span',
              { class: 'bettermas-activity-game-picker-count' },
              t('settings.activity.gamesSelected', {
                count: activity.games.length,
                total: activity.gameOptions.length,
              })
            ),
            h(
              antd.Button,
              {
                size: 'small',
                type: 'default',
                class: 'bettermas-activity-game-picker-toggle',
                disabled: activity.loading || activity.syncing || !activity.gameOptions.length,
                icon: h(icons.DownOutlined),
                onClick: () => {
                  activityView.gamesExpanded = true
                },
              },
              { default: () => t('settings.activity.gamesChoose') }
            ),
          ]
        )
        const gamePickerExpanded = [
          h('div', { class: 'bettermas-activity-game-picker-head' }, [
            h(
              'span',
              { class: 'bettermas-activity-game-picker-count' },
              t('settings.activity.gamesSelected', {
                count: activity.games.length,
                total: activity.gameOptions.length,
              })
            ),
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
              h(
                antd.Button,
                {
                  size: 'small',
                  type: 'link',
                  class: 'bettermas-activity-game-picker-collapse',
                  onClick: () => {
                    activityView.gamesExpanded = false
                  },
                },
                { default: () => t('settings.collapse') }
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
                  title: label,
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
        ]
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
          gamesExpanded ? gamePickerExpanded : gamePickerCompact
        )

        const settingsPanel = h('div', { class: 'bettermas-form-panel' }, [
          switchRow(
            'settings.activity.autoSync',
            'settings.activity.autoSyncDesc',
            activity.autoSync,
            value => {
              activity.autoSync = value
            },
            behaviorSaving.activity || activity.syncing
          ),
          switchRow(
            'settings.activity.attach',
            'settings.activity.attachDesc',
            activity.attachToNotification,
            value => {
              activity.attachToNotification = value
            },
            behaviorSaving.activity || activity.syncing || !activity.enabled
          ),
          h('div', { class: 'bettermas-activity-setting-row bettermas-activity-setting-row--games' }, [
            h('div', { class: 'bettermas-switch-text' }, [
              h('span', { class: 'bettermas-switch-title' }, [
                h('span', {}, t('settings.activity.games')),
                inlineHelp('settings.activity.games', 'settings.activity.gamesDesc'),
              ]),
            ]),
            h('div', { class: 'bettermas-activity-setting-control bettermas-activity-games-control' }, [
              gamePicker,
            ]),
          ]),
          h('div', { class: 'bettermas-activity-setting-row' }, [
            h('div', { class: 'bettermas-switch-text' }, [
              h('span', { class: 'bettermas-switch-title' }, [
                h('span', {}, t('settings.activity.status')),
                inlineHelp('settings.activity.status', 'settings.activity.statusDesc'),
              ]),
              h('span', { class: 'bettermas-activity-status-line' }, [
                h(ui.StatusChip, { tone: syncTone }, { default: () => syncChipText }),
                h(
                  'span',
                  { class: 'bettermas-activity-status-message', title: syncDetail },
                  syncDetail
                ),
              ]),
            ]),
            h('div', { class: 'bettermas-activity-setting-control' }, [
              h('div', { class: 'bettermas-activity-status-actions' }, [
                h(
                  antd.Button,
                  {
                    size: 'small',
                    type: 'default',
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
        // 活动标签右侧提示：未开始显示距开始天数，已开始显示距结束天数；
        // 剩余不足（后端 ending 状态）标红，开放时间已过一半标橙。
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

        // ---- 活动日历：把时效台账与未来 7 天时间线聚合到同一条日期轴上 ----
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
        const calDateKey = parts => `${parts.y}-${padCal(parts.m)}-${padCal(parts.d)}`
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
              // 回退到面板挂载信息。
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
        const calCoverUrl = row => {
          const file = String(row?.coverCache || '').trim()
          if (file && /^[0-9a-f]{24}\.(?:jpg|png|webp|gif)$/i.test(file)) {
            const base = calPluginBaseUrl()
            if (base) {
              return `${base}/activity_calendar/cover?file=${encodeURIComponent(file)}`
            }
          }
          const text = String(row?.cover || '').trim()
          return /^https?:\/\//i.test(text) ? text : ''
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

        // 未来 7 天节点：按日期归集，既画在日期标尺上，也在日历上方列出明细。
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

        // 默认窗口只展示今天及以后仍有效的数据；展开全部时把今天之前已结束的活动一并还原。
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

        // 按游戏分组：默认列出有未来活动的游戏；展开后也包含只有历史活动的游戏。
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
        // 默认一周窗口（今天 ~ 今天 + 6）；展开后从最早活动开始日覆盖到最晚结束日。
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
        // 折叠状态下只要还有被隐藏的活动（未来超出本周或今天之前的历史活动）就提供展开入口。
        const hasMoreBeyondWeek =
          !expandedCalendar && filteredAllRows.length > visibleRows.length

        const eventKindText = kind =>
          kind === 'start'
            ? t('settings.activity.eventStart')
            : t('settings.activity.eventEnd')

        const nodesRibbon = h('div', { class: 'bettermas-cal-nodes' }, [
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
                  return h(
                    'span',
                    {
                      class: [
                        'bettermas-cal-node',
                        event.kind === 'start'
                          ? 'bettermas-cal-node--start'
                          : 'bettermas-cal-node--end',
                      ],
                      key: event.id || `${event.date}-${event.time}-${event.title}`,
                      title,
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
                  )
                })
              )
            : h(
                'div',
                { class: 'bettermas-cal-nodes-empty' },
                t('settings.activity.calendarTimelineEmpty')
              ),
        ])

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
              return h(
                'div',
                {
                  class: [
                    'bettermas-cal-ruler-cell',
                    cell.isToday ? 'bettermas-cal-ruler-cell--today' : null,
                  ],
                  key: cell.serial,
                  title: titleParts.join(' · '),
                },
                showDate ? dateLabel : ''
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
            // 今天之前已经开始的活动，范围从今天起算，不再显示过去的起止日期。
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
              h('div', { class: 'bettermas-cal-label', key: rowKey, title: tooltip }, [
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
              ])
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
                    const bar = image?.closest?.('.bettermas-cal-bar')
                    if (bar) bar.classList.remove('bettermas-cal-bar--art')
                    if (image) image.style.display = 'none'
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
            laneRows.push(
              h(
                'div',
                { class: 'bettermas-cal-lane-row', key: rowKey },
                h(
                  'div',
                  {
                    class: 'bettermas-cal-bar',
                    style: barStyle,
                    title: tooltip,
                    'aria-label': tooltip.replace(/\n/g, ' · '),
                  },
                  barChildren
                )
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
          calendarCanvas = h('div', { class: 'bettermas-activity-calendar-scroll' }, [
            h(
              'div',
              { class: 'bettermas-cal-empty' },
              t('settings.activity.calendarWeekEmpty')
            ),
            renderCalendarFooter(),
          ])
        }

        const laterActivityCount = expandedCalendar
          ? 0
          : Math.max(0, filteredRows.length - visibleRows.length)
        const showExpandToggle = expandedCalendar || hasMoreBeyondWeek
        const expandButton = showExpandToggle
          ? h(
              antd.Button,
              {
                type: 'link',
                size: 'small',
                class: 'bettermas-cal-expand-btn',
                'aria-expanded': expandedCalendar,
                onClick: () => {
                  activityView.expanded = !activityView.expanded
                },
              },
              {
                icon: h(icons.DownOutlined, {
                  class: [
                    'bettermas-cal-expand-icon',
                    expandedCalendar ? 'bettermas-cal-expand-icon--up' : null,
                  ],
                }),
                default: () =>
                  expandedCalendar
                    ? t('settings.activity.calendarCollapse')
                    : t('settings.activity.calendarExpandAll', {
                        total: filteredAllRows.length,
                      }),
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
                    title: t('settings.activity.calendarAllGames'),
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
                      title: tab.label,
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

        const metaOngoing = filteredRows.filter(item => item.row.status === 'ongoing').length
        const metaEnding = filteredRows.filter(item => item.row.status === 'ending').length
        const metaUpcoming = filteredRows.filter(item => item.row.status === 'upcoming').length

        const calendarPanel = h(
          'div',
          { class: 'bettermas-form-panel bettermas-log-panel bettermas-activity-calendar-panel' },
          [
            h('div', { class: 'bettermas-activity-section-head' }, [
              h('div', { class: 'bettermas-log-section-title' }, [
                h(icons.CalendarOutlined, { class: 'bettermas-log-section-icon' }),
                h('span', {}, t('settings.activity.ledgerTitle')),
              ]),
              h(
                'span',
                { class: 'bettermas-activity-section-meta' },
                t('settings.activity.ledgerMeta', {
                  total: filteredRows.length,
                  ongoing: metaOngoing,
                  ending: metaEnding,
                  upcoming: metaUpcoming,
                })
              ),
            ]),
            toolbar,
            gameTabsRow,
            nodesRibbon,
            calendarCanvas ||
              h('div', { class: 'bettermas-log-empty' }, t('settings.activity.ledgerEmpty')),
          ]
        )

        const actionBar = h('div', { class: 'bettermas-action-bar bettermas-action-bar--end' }, [
          autoSaveStatus('activity'),
        ])

        return [settingsPanel, calendarPanel, actionBar]
      }

      const behaviorCard = (key, titleKey, helpKey, body, checked, onToggle, disabled = false) =>
        h(
          ui.SectionCard,
          {
            variant: 'card',
            class: ['bettermas-settings-card', 'bettermas-behavior-card'],
            'data-bettermas-behavior': key,
          },
          {
            title: () =>
              h('span', { class: 'bettermas-card-title' }, [
                h('span', {}, t(titleKey)),
                help(titleKey, helpKey),
              ]),
            actions: () =>
              h('div', { class: 'bettermas-header-actions' }, [
                behaviorDirty[key].value
                  ? h(
                      antd.Tag,
                      { color: 'orange', bordered: false, class: 'bettermas-unsaved-tag' },
                      { default: () => t('settings.unsaved') }
                    )
                  : null,
                h(antd.Switch, {
                  checked,
                  disabled: behaviorSaving[key] || Boolean(disabled),
                  'aria-label': t(titleKey),
                  onChange: onToggle,
                }),
                h(antd.Button, {
                  size: 'small',
                  class: 'bettermas-expand-button',
                  icon: h(
                    behaviorExpanded[key] ? icons.DownOutlined : icons.RightOutlined
                  ),
                  title: t(
                    behaviorExpanded[key] ? 'settings.collapse' : 'settings.expand'
                  ),
                  'aria-label': t(
                    behaviorExpanded[key] ? 'settings.collapse' : 'settings.expand'
                  ),
                  'aria-expanded': behaviorExpanded[key],
                  onClick: () => {
                    behaviorExpanded[key] = !behaviorExpanded[key]
                  },
                }),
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
                    behaviorExpanded[key]
                      ? h('div', { class: 'bettermas-expand-content' }, body)
                      : null,
                }
              ),
          }
        )

      const renderBody = () => {
        const verifyButton = h(
          antd.Button,
          {
            size: 'small',
            class: 'bettermas-verify-button',
            icon: h(icons.SafetyCertificateOutlined),
            loading: verify.loading,
            disabled: saving.value || loading.value,
            title: t('settings.verify.hint'),
            onClick: () => void runVerify(),
          },
          { default: () => t('settings.verify.button') }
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

        const passwordInput = h(antd.Input.Password, {
          value: form.password,
          placeholder: status.value?.secretSaved
            ? t('settings.passwordKeep')
            : t('settings.passwordPlaceholder'),
          disabled: saving.value,
          autocomplete: 'new-password',
          spellcheck: false,
          'onUpdate:value': value => {
            form.password = value
          },
        })

        const userNameInput = h(antd.Input, {
          value: form.userName,
          placeholder: t('settings.userPlaceholder'),
          disabled: saving.value,
          spellcheck: false,
          'onUpdate:value': value => {
            form.userName = value
          },
        })
        const domainInput = h(antd.Input, {
          value: form.domain,
          placeholder: t('settings.domainPlaceholder'),
          disabled: saving.value,
          spellcheck: false,
          'onUpdate:value': value => {
            form.domain = value
          },
        })

        // 表单区块：用户名 / 域名 / 密码三栏横排。
        const formPanel = h('div', { class: 'bettermas-form-panel' }, [
          h('div', { class: 'bettermas-fields' }, [
            h('div', { class: 'bettermas-field' }, [
              label('settings.user', 'settings.user', 'settings.helpUser'),
              h('div', { class: 'bettermas-field-control' }, userNameInput),
            ]),
            h('div', { class: 'bettermas-field' }, [
              label('settings.domain', 'settings.domain', 'settings.helpDomain'),
              h('div', { class: 'bettermas-field-control' }, domainInput),
            ]),
            h('div', { class: 'bettermas-field' }, [
              label('settings.password', 'settings.password', 'settings.helpPassword'),
              h('div', { class: 'bettermas-field-control' }, passwordInput),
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
                  class: 'bettermas-security-note',
                  message: t('settings.permissionHint'),
                },
                {
                  action: () =>
                    h(antd.Button, {
                      type: 'text',
                      size: 'small',
                      class: 'bettermas-note-dismiss',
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
          return h('div', { class: 'bettermas-settings-loading' }, [
            h(antd.Spin, { size: 'small' }),
            h('span', { class: 'bettermas-settings-loading-text' }, t('settings.loading')),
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
                          icons[
                            verifyToast.tone === 'ok'
                              ? 'CheckCircleFilled'
                              : 'CloseCircleFilled'
                          ]
                        )
                      ),
                      h('span', { class: 'bettermas-verify-toast-text' }, verifyToast.message),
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

        return h('div', { class: 'bettermas-settings-page', onClick: onPageClick }, [
          h(
            ui.SectionCard,
            {
              variant: 'card',
              class: 'bettermas-settings-card',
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
          verifyToastNode,
          headerRefreshNode,
        ])
      }
    },
  })
})()
