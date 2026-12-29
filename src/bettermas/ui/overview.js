globalThis.__AUTO_MAS_PLUGIN_MODULE__ = (function () {
  const { vue, antd, ui } = globalThis.__AUTO_MAS_HOST__
  const { computed, defineComponent, h, onBeforeUnmount, onMounted, ref, watch } = vue

  function pad2(value) {
    return String(value).padStart(2, '0')
  }

  function formatClock(value) {
    const date = value instanceof Date ? value : new Date(value)
    if (Number.isNaN(date.getTime())) return ''
    return `${pad2(date.getHours())}:${pad2(date.getMinutes())}:${pad2(date.getSeconds())}`
  }

  function escapeHtml(value) {
    return String(value).replace(/[&<>"']/g, ch => ({
      '&': '&amp;',
      '<': '&lt;',
      '>': '&gt;',
      '"': '&quot;',
      "'": '&#39;',
    })[ch])
  }

  function buildKanbanColumns(d, t, formatDuration) {
    const al = (d && d.autoLogin) || {}
    const rt = (d && d.runtime) || {}
    const act = (d && d.activity) || {}
    const actSummary = act.summary || {}
    const log = (d && d.log) || {}
    const rec = (d && d.recorder) || {}
    const sf = (d && d.signflow) || {}
    const sfSummary = sf.summary || {}
    const qq = (d && d.qqbot) || {}
    const qqCaps = qq.capabilities || {}
    const on = t('tools.common.on')
    const off = t('tools.common.off')
    const enabled = t('settings.enabled')
    const disabled = t('settings.disabled')
    const unset = t('tools.common.unset')

    const alUser = String(al.userName || '').trim()
    const alDomain = String(al.domain || '').trim()
    const alAccount = alUser && alDomain ? `${alDomain}\\${alUser}` : alUser || alDomain || unset
    const alNeedsAttention =
      Boolean(al.error) || al.exeExists === false || al.legacyPassword === true
    const autoLoginTags = [
      { label: al.enabled ? enabled : disabled, tone: al.enabled ? 'emerald' : 'slate' },
      { label: alAccount, tone: alUser || alDomain ? 'indigo' : 'slate' },
    ]
    if (alNeedsAttention) {
      autoLoginTags.push({ label: t('tools.kanban.chip.attention'), tone: 'rose' })
    }

    const ruleErrors = Array.isArray(rt.ruleErrors) ? rt.ruleErrors.filter(Boolean) : []
    const hookErrors = Array.isArray(rt.hookErrors) ? rt.hookErrors.filter(Boolean) : []
    const resolutionTags = [
      { label: rt.fixedResolution ? on : off, tone: rt.fixedResolution ? 'emerald' : 'slate' },
      {
        label: t('settings.behavior.rulesCount', { count: Number(rt.ruleCount) || 0 }),
        tone: 'sky',
      },
      {
        label: rt.restoreResolutionAfterTask
          ? t('settings.behavior.restoreOn')
          : t('settings.behavior.restoreOff'),
        tone: rt.restoreResolutionAfterTask ? 'violet' : 'slate',
      },
    ]
    if (ruleErrors.length || hookErrors.length) {
      resolutionTags.push({ label: t('tools.kanban.chip.attention'), tone: 'rose' })
    }

    const imeTags = [
      { label: rt.imeEnabled ? on : off, tone: rt.imeEnabled ? 'emerald' : 'slate' },
    ]
    if (rt.imeEnabled && rt.imeLockEnglish) {
      imeTags.push({ label: t('tools.kanban.chip.lockEnglish'), tone: 'sky' })
    }
    imeTags.push({
      label: rt.imeRestoreAfterTask
        ? t('settings.behavior.restoreOn')
        : t('settings.behavior.restoreOff'),
      tone: rt.imeRestoreAfterTask ? 'violet' : 'slate',
    })
    if (hookErrors.length) {
      imeTags.push({ label: t('tools.kanban.chip.attention'), tone: 'rose' })
    }

    const failedGames = Array.isArray(act.failedGames)
      ? act.failedGames.filter(Boolean)
      : []
    const activityTags = [
      { label: act.enabled ? enabled : disabled, tone: act.enabled ? 'emerald' : 'slate' },
      {
        label: t('tools.kpi.activityValue', { count: Number(actSummary.ongoing) || 0 }),
        tone: 'violet',
      },
      {
        label: t('tools.kpi.activityHint', { total: Number(actSummary.total) || 0 }),
        tone: 'sky',
      },
      {
        label: act.lastSyncAt
          ? act.syncOk
            ? t('settings.activity.syncOk')
            : t('settings.activity.syncError')
          : t('settings.activity.neverSynced'),
        tone: !act.lastSyncAt ? 'slate' : act.syncOk ? 'emerald' : 'rose',
      },
    ]
    if (failedGames.length) {
      activityTags.push({ label: t('tools.kanban.chip.attention'), tone: 'rose' })
    }

    const logTags = [
      { label: log.enabled ? enabled : disabled, tone: log.enabled ? 'emerald' : 'slate' },
      {
        label: t('settings.log.daysValue', { days: Number(log.days) || 0 }),
        tone: 'sky',
      },
      {
        label: t('tools.kpi.logValue', { entries: Number(log.entries) || 0 }),
        tone: 'amber',
      },
      {
        label: t('tools.kpi.logHint', { materials: Number(log.materials) || 0 }),
        tone: 'violet',
      },
    ]

    const recState = String(rec.state || 'stopped')
    const recResolution = ['original', '1440p', '1080p', '720p', '480p'].includes(rec.resolution)
      ? rec.resolution
      : 'original'
    const recorderTags = [
      { label: rec.enabled ? enabled : disabled, tone: rec.enabled ? 'emerald' : 'slate' },
    ]
    if (rec.enabled) {
      const recStateLabel =
        recState === 'running'
          ? t('settings.recorder.status.running')
          : recState === 'starting'
            ? t('settings.recorder.status.starting')
            : recState === 'error'
              ? t('settings.recorder.status.error')
              : t('settings.recorder.status.waiting')
      recorderTags.push({
        label: recStateLabel,
        tone:
          recState === 'running'
            ? 'emerald'
            : recState === 'starting'
              ? 'sky'
              : recState === 'error'
                ? 'rose'
                : 'slate',
      })
    }
    recorderTags.push(
      {
        label: t('settings.recorder.profileTag', {
          resolution: t(`settings.recorder.resolution.${recResolution}`),
          fps: Number(rec.fps) || 30,
        }),
        tone: 'indigo',
      },
      {
        label: t('settings.recorder.bufferTag', {
          minutes: Math.max(1, Math.round((Number(rec.bufferSeconds) || 60) / 60)),
        }),
        tone: 'amber',
      }
    )
    if (rec.enabled && recState === 'error') {
      recorderTags.push({ label: t('tools.kanban.chip.attention'), tone: 'rose' })
    }

    const sfDone = Number(sfSummary.done) || 0
    const sfTotal = Number(sfSummary.total) || 0
    const sfCommunities = Array.isArray(sf.communities)
      ? sf.communities.filter((id, index, list) =>
          ['miyoushe', 'skland', 'kuro', 'taygedo'].includes(id) && list.indexOf(id) === index
        )
      : []
    const signflowTags = [
      { label: sf.enabled ? enabled : disabled, tone: sf.enabled ? 'emerald' : 'slate' },
      ...sfCommunities.map(id => ({
        label: t(`settings.signflow.token.${id}`),
        tone: 'indigo',
      })),
      {
        label: t('tools.signflow.todayProgress', { done: sfDone, total: sfTotal }),
        tone: sfTotal > 0 && sfDone >= sfTotal ? 'emerald' : 'sky',
      },
    ]
    if (sf.enabled && !sfCommunities.length) {
      signflowTags.push({ label: t('tools.kanban.chip.noCommunity'), tone: 'slate' })
    }
    if (sf.enabled) {
      let nextDueText = t('tools.signflow.nextDueNone')
      if (sf.nextDueIn !== null && sf.nextDueIn !== undefined) {
        const nextSeconds = Math.max(0, Math.round(Number(sf.nextDueIn) || 0))
        nextDueText =
          nextSeconds <= 1
            ? t('tools.signflow.nextDueNow')
            : t('tools.signflow.nextDueIn', {
                text: formatDuration(nextSeconds),
              })
      }
      signflowTags.push({
        label: `${t('tools.signflow.nextDue')} ${nextDueText}`,
        tone: 'amber',
      })
    }

    const qqEnabled = qq.enabled !== false
    const qqReady = Boolean(
      qqEnabled && qq.supported && qq.hostEnabled && qq.hostBound && qq.hooked && qq.gatewayOnline
    )
    const qqAdmin = String(qq.adminName || '').trim() || String(qq.adminMasked || '').trim()
    const qqBotTags = qqEnabled
      ? [
          {
            label: qqReady
              ? t('tools.qqbot.connected')
              : t('tools.qqbot.disconnected'),
            tone: qqReady ? 'emerald' : 'slate',
          },
          { label: t('tools.qqbot.queryAlways'), tone: 'sky' },
        ]
      : [{ label: t('settings.qqbot.state.disabled'), tone: 'slate' }]
    if (qqEnabled && qqAdmin) {
      qqBotTags.push({
        label: t('tools.qqbot.admin', { admin: qqAdmin }),
        tone: 'indigo',
      })
    }
    if (qqEnabled && qqCaps.taskControl) {
      qqBotTags.push({ label: t('tools.qqbot.taskControl'), tone: 'amber' })
    }
    if (qqEnabled && qqCaps.pluginManage) {
      qqBotTags.push({ label: t('tools.qqbot.pluginManage'), tone: 'violet' })
    }
    if (qqEnabled && qqCaps.highRisk) {
      qqBotTags.push({ label: t('tools.qqbot.highRisk'), tone: 'rose' })
    }
    if (qq.lastError) {
      qqBotTags.push({ label: t('tools.kanban.chip.attention'), tone: 'rose' })
    }

    const card = (id, title, tags) => ({
      id,
      title,
      tags,
      setting: id,
    })

    return [
      {
        id: 'account',
        title: t('tools.kanban.col.account'),
        accent: '#6366f1',
        cards: [
          card('autoLogin', t('settings.title'), autoLoginTags),
          card('signflow', t('settings.signflow.title'), signflowTags),
          card('qqbot', t('settings.qqbot.title'), qqBotTags),
        ],
      },
      {
        id: 'guard',
        title: t('tools.kanban.col.guard'),
        accent: '#f59e0b',
        cards: [
          card('resolution', t('settings.resolution.title'), resolutionTags),
          card('ime', t('settings.ime.title'), imeTags),
        ],
      },
      {
        id: 'activity',
        title: t('tools.kanban.col.activity'),
        accent: '#8b5cf6',
        cards: [
          card('activity', t('settings.activity.title'), activityTags),
        ],
      },
      {
        id: 'log',
        title: t('tools.kanban.col.log'),
        accent: '#10b981',
        cards: [
          card('log', t('settings.log.title'), logTags),
          card('recorder', t('settings.recorder.title'), recorderTags),
        ],
      },
    ]
  }

  function mountKanbanBoard(container, options) {
    const t = options.translate
    const getColumns = options.getColumns
    const openSetting = options.openSetting
    const doc = container.ownerDocument
    const win = doc.defaultView || window
    const portal = container.closest('.bettermas-tools-page') || container

    const TOUCH_HOLD_MS = 200
    const MOUSE_THRESHOLD = 5
    const TOUCH_THRESHOLD = 8
    const AUTO_SCROLL_EDGE = 56
    const AUTO_SCROLL_MAX_STEP = 14
    const COLUMN_NAMES_KEY = 'bettermas.tools.kanban.columnNames.v1'
    const COLUMN_NAME_MAX = 20
    const state = { pending: null, drag: null, dropping: false }
    const timers = new Set()
    const overlays = new Set()
    const columnNameOverrides = {}
    let liveEl = null
    let destroyed = false
    let suppressClickUntil = 0
    let activeRenameCancel = null
    let autoScrollRaf = 0
    let autoScrollLast = 0

    try {
      const stored = JSON.parse(win.localStorage.getItem(COLUMN_NAMES_KEY) || '{}')
      if (stored && typeof stored === 'object' && !Array.isArray(stored)) {
        Object.keys(stored).forEach(id => {
          const name = typeof stored[id] === 'string' ? stored[id].trim().slice(0, COLUMN_NAME_MAX) : ''
          if (name) columnNameOverrides[id] = name
        })
      }
    } catch (error) {
      /* localStorage 不可用时仅保留本次页面内的重命名。 */
    }

    function saveColumnNames() {
      try {
        if (Object.keys(columnNameOverrides).length) {
          win.localStorage.setItem(COLUMN_NAMES_KEY, JSON.stringify(columnNameOverrides))
        } else {
          win.localStorage.removeItem(COLUMN_NAMES_KEY)
        }
      } catch (error) {
        /* 忽略存储异常，不影响看板使用。 */
      }
    }

    function columnTitle(column) {
      return columnNameOverrides[column.id] || column.title
    }

    const clamp = (value, min, max) => Math.min(max, Math.max(min, value))
    const clock = () => (win.performance && win.performance.now ? win.performance.now() : Date.now())

    function later(fn, ms) {
      const id = win.setTimeout(() => {
        timers.delete(id)
        if (!destroyed) fn()
      }, ms)
      timers.add(id)
      return id
    }

    function removeOverlay(overlay) {
      if (!overlay) return
      overlay.remove()
      overlays.delete(overlay)
    }

    function removeAllOverlays() {
      overlays.forEach(overlay => overlay.remove())
      overlays.clear()
    }

    /* ── 拖拽边缘自动滚动（窄屏横向看板 + 页面纵向滚动）────── */
    function findVerticalScroller() {
      let node = container.parentElement
      while (node && node !== doc.body && node !== doc.documentElement) {
        try {
          const style = win.getComputedStyle(node)
          if (/(auto|scroll|overlay)/.test(style.overflowY) && node.scrollHeight > node.clientHeight + 1) {
            return node
          }
        } catch (error) {
          /* 忽略单个节点的样式读取异常。 */
        }
        node = node.parentElement
      }
      return doc.scrollingElement || doc.documentElement
    }

    function edgeStep(distance) {
      const ratio = clamp(distance / AUTO_SCROLL_EDGE, 0, 1)
      return ratio <= 0 ? 0 : Math.max(1, Math.round(ratio * AUTO_SCROLL_MAX_STEP))
    }

    function stepAutoScroll(timestamp) {
      autoScrollRaf = 0
      const drag = state.drag
      if (!drag || destroyed) return
      const now = typeof timestamp === 'number' ? timestamp : clock()
      const dt = autoScrollLast ? Math.min(48, Math.max(8, now - autoScrollLast)) : 16
      autoScrollLast = now
      const scale = dt / 16
      const x = drag.pointerX
      const y = drag.pointerY
      const viewportWidth = win.innerWidth || (doc.documentElement && doc.documentElement.clientWidth) || 0
      const viewportHeight = win.innerHeight || (doc.documentElement && doc.documentElement.clientHeight) || 0
      let moved = false

      const scroller = findVerticalScroller()
      let verticalStep = 0
      if (scroller) {
        const isRoot =
          scroller === doc.scrollingElement || scroller === doc.documentElement || scroller === doc.body
        const rect = isRoot ? null : scroller.getBoundingClientRect()
        const top = Math.max(isRoot ? 0 : rect.top, 0)
        const bottom = Math.min(isRoot ? viewportHeight : rect.bottom, viewportHeight || Infinity)
        if (bottom - top > 80) {
          if (y < top + AUTO_SCROLL_EDGE) {
            verticalStep = -edgeStep(top + AUTO_SCROLL_EDGE - y)
          } else if (y > bottom - AUTO_SCROLL_EDGE) {
            verticalStep = edgeStep(y - (bottom - AUTO_SCROLL_EDGE))
          }
        }
        if (verticalStep) {
          const before = scroller.scrollTop
          scroller.scrollTop = before + verticalStep * scale
          if (Math.abs(scroller.scrollTop - before) > 0.01) moved = true
        }
      }

      // 纵向滚动优先；只有指针位于看板高度范围内且不在纵向边缘时才横向滚动，
      // 避免手机窄屏上从卡片起手向屏幕底部拖动时误触发横向滚动。
      if (!verticalStep && container.scrollWidth > container.clientWidth + 1) {
        const rect = container.getBoundingClientRect()
        const left = Math.max(rect.left, 0)
        const right = Math.min(rect.right, viewportWidth || rect.right)
        if (right - left > 80 && y >= rect.top - 12 && y <= rect.bottom + 12) {
          let horizontalStep = 0
          if (x < left + AUTO_SCROLL_EDGE) {
            horizontalStep = -edgeStep(left + AUTO_SCROLL_EDGE - x)
          } else if (x > right - AUTO_SCROLL_EDGE) {
            horizontalStep = edgeStep(x - (right - AUTO_SCROLL_EDGE))
          }
          if (horizontalStep) {
            const before = container.scrollLeft
            container.scrollLeft = before + horizontalStep * scale
            if (Math.abs(container.scrollLeft - before) > 0.01) moved = true
          }
        }
      }

      if (moved) updateDropTarget(x, y)
      if (state.drag === drag) autoScrollRaf = win.requestAnimationFrame(stepAutoScroll)
    }

    function startAutoScroll() {
      if (autoScrollRaf || destroyed || typeof win.requestAnimationFrame !== 'function') return
      autoScrollLast = 0
      autoScrollRaf = win.requestAnimationFrame(stepAutoScroll)
    }

    function stopAutoScroll() {
      if (!autoScrollRaf) return
      if (typeof win.cancelAnimationFrame === 'function') win.cancelAnimationFrame(autoScrollRaf)
      autoScrollRaf = 0
      autoScrollLast = 0
    }

    function tagsMarkup(card) {
      const hint = escapeHtml(t('tools.kanban.openHint', { item: card.title }))
      return card.tags
        .map(
          tag =>
            `<button type="button" class="bmt-kb-tag bmt-kb-tag--${escapeHtml(tag.tone)}" data-kb-open="${escapeHtml(card.setting)}" title="${hint}" aria-label="${hint}">${escapeHtml(tag.label)}</button>`
        )
        .join('')
    }

    function cardMarkup(card) {
      const title = escapeHtml(card.title)
      return `<article class="bmt-kb-card" data-kb-card-id="${escapeHtml(card.id)}" data-kb-open="${escapeHtml(card.setting)}" data-kb-title="${title}" aria-label="${title}">` +
        `<h5 class="bmt-kb-card-title">${title}</h5>` +
        `<div class="bmt-kb-card-foot"><div class="bmt-kb-tags">${tagsMarkup(card)}</div></div>` +
        '</article>'
    }

    function renderBoard() {
      const emptyText = escapeHtml(t('tools.kanban.empty'))
      const renameText = escapeHtml(t('tools.kanban.rename'))
      container.innerHTML = getColumns()
        .map(column => {
          const cards = column.cards.map(cardMarkup).join('')
          const title = columnTitle(column)
          const renameHint = escapeHtml(t('tools.kanban.renameHint', { column: title }))
          return `<section class="bmt-kb-col" data-kb-col="${escapeHtml(column.id)}" style="--bmt-kb-accent:${escapeHtml(column.accent)}">` +
            `<header class="bmt-kb-col-head"><h4 title="${escapeHtml(title)}">${escapeHtml(title)}</h4>` +
            `<button type="button" class="bmt-kb-rename" data-kb-rename="${escapeHtml(column.id)}" title="${renameHint}" aria-label="${renameHint}">${renameText}</button></header>` +
            `<div class="bmt-kb-list" data-empty="${emptyText}">${cards}</div></section>`
        })
        .join('')
      liveEl = doc.createElement('div')
      liveEl.className = 'bmt-kb-live'
      liveEl.setAttribute('aria-live', 'polite')
      liveEl.setAttribute('aria-atomic', 'true')
      container.appendChild(liveEl)
    }

    function beginColumnRename(columnEl) {
      if (destroyed || state.drag || !columnEl || columnEl.classList.contains('is-renaming')) return
      const columnId = columnEl.dataset.kbCol || ''
      const columnData = getColumns().find(column => column.id === columnId)
      const head = columnEl.querySelector('.bmt-kb-col-head')
      const heading = head && head.querySelector('h4')
      const button = head && head.querySelector('.bmt-kb-rename')
      if (!columnData || !head || !heading || !button) return
      if (activeRenameCancel) activeRenameCancel()

      const defaultTitle = columnData.title
      const input = doc.createElement('input')
      input.type = 'text'
      input.className = 'bmt-kb-col-rename-input'
      input.maxLength = COLUMN_NAME_MAX
      input.value = columnNameOverrides[columnId] || defaultTitle
      input.setAttribute('aria-label', t('tools.kanban.renameHint', { column: defaultTitle }))

      let finished = false
      const finish = (commit, restoreFocus = true) => {
        if (finished) return
        finished = true
        if (activeRenameCancel === cancel) activeRenameCancel = null
        if (commit && input.isConnected) {
          const next = input.value.trim().slice(0, COLUMN_NAME_MAX)
          if (next && next !== defaultTitle) columnNameOverrides[columnId] = next
          else delete columnNameOverrides[columnId]
          saveColumnNames()
        }
        input.remove()
        heading.hidden = false
        button.hidden = false
        columnEl.classList.remove('is-renaming')
        const finalTitle = columnTitle(columnData)
        heading.textContent = finalTitle
        heading.title = finalTitle
        const hint = t('tools.kanban.renameHint', { column: finalTitle })
        button.title = hint
        button.setAttribute('aria-label', hint)
        if (commit && !destroyed && finalTitle !== defaultTitle) {
          announce(t('tools.kanban.renamed', { column: finalTitle }))
        }
        if (restoreFocus && !destroyed && button.isConnected) button.focus()
      }
      const cancel = () => finish(false, false)
      activeRenameCancel = cancel

      input.addEventListener('keydown', event => {
        // 中文/日文输入法组词期间，Enter 用于确认候选词，不能当作提交列名。
        if (event.isComposing || event.keyCode === 229) return
        if (event.key === 'Enter') {
          event.preventDefault()
          event.stopPropagation()
          finish(true, true)
        } else if (event.key === 'Escape') {
          event.preventDefault()
          event.stopPropagation()
          finish(false, true)
        }
      })
      input.addEventListener('blur', () => finish(true, false))

      heading.hidden = true
      button.hidden = true
      columnEl.classList.add('is-renaming')
      head.insertBefore(input, button)
      input.focus()
      input.select()
    }

    function announce(message) {
      if (!liveEl) return
      liveEl.textContent = ''
      later(() => {
        if (liveEl) liveEl.textContent = message
      }, 30)
    }

    /* ── 待定手势（触屏长按 200ms 判定）────────────────── */
    function clearPending() {
      const pending = state.pending
      if (!pending) return
      if (pending.timer) win.clearTimeout(pending.timer)
      pending.card.classList.remove('is-pressing')
      state.pending = null
    }

    function onPointerDown(event) {
      if (destroyed) return
      if (event.pointerType === 'touch') return
      if (state.dropping || state.drag) return
      if (event.pointerType === 'mouse' && event.button !== 0) return
      const card = event.target.closest('.bmt-kb-card')
      if (!card || !container.contains(card) || card.classList.contains('is-placeholder')) return
      clearPending()

      const pending = {
        card,
        pointerId: event.pointerId,
        pointerType: event.pointerType,
        startX: event.clientX,
        startY: event.clientY,
        lastX: event.clientX,
        lastY: event.clientY,
        timer: null,
      }
      state.pending = pending
      if (pending.pointerType !== 'mouse') {
        card.classList.add('is-pressing')
        pending.timer = win.setTimeout(() => {
          if (state.pending !== pending || destroyed) return
          pending.timer = null
          startDrag(pending, pending.lastX, pending.lastY)
        }, TOUCH_HOLD_MS)
      }
    }

    /* ── 拖起：克隆浮层并让原卡片留在原位当占位坑 ────────── */
    function startDrag(pending, x, y) {
      if (destroyed || state.drag || state.dropping) return
      if (pending.timer) win.clearTimeout(pending.timer)
      pending.card.classList.remove('is-pressing')
      state.pending = null
      suppressClickUntil = Infinity

      const card = pending.card
      const rect = card.getBoundingClientRect()
      const homeParent = card.parentElement
      const homeNext = card.nextElementSibling
      const sourceColumn = card.closest('.bmt-kb-col')

      const overlay = doc.createElement('div')
      overlay.className = 'bmt-kb-overlay'
      overlay.style.width = `${rect.width}px`
      overlay.style.transform = `translate3d(${rect.left}px, ${rect.top}px, 0)`

      const inner = doc.createElement('div')
      inner.className = 'bmt-kb-overlay-inner'
      const clone = card.cloneNode(true)
      clone.classList.remove('is-landing', 'is-pressing', 'is-placeholder')
      clone.classList.add('is-kb-clone')
      clone.removeAttribute('data-kb-card-id')
      clone.setAttribute('aria-hidden', 'true')
      inner.appendChild(clone)
      overlay.appendChild(inner)
      portal.appendChild(overlay)
      overlays.add(overlay)

      card.classList.add('is-placeholder')
      card.setAttribute('aria-hidden', 'true')

      doc.body.classList.add('is-bmt-kb-dragging')
      overlay.getBoundingClientRect()
      inner.classList.add('is-lifted')

      const snapType = container.style.scrollSnapType
      if (container.scrollWidth > container.clientWidth + 1) container.style.scrollSnapType = 'none'
      startAutoScroll()

      const drag = {
        pointerId: pending.pointerId,
        pointerType: pending.pointerType,
        card,
        placeholder: card,
        homeParent,
        homeNext,
        overlay,
        inner,
        snapType,
        offsetX: x - rect.left,
        offsetY: y - rect.top,
        overlayX: rect.left,
        overlayY: rect.top,
        pointerX: x,
        pointerY: y,
        lastX: x,
        lastY: y,
        lastTime: clock(),
        vx: 0,
        tilt: 2.6,
        targetColumn: sourceColumn,
        targetList: homeParent,
      }
      state.drag = drag
      updateDropTarget(x, y)
    }

    function moveOverlay(x, y) {
      const drag = state.drag
      drag.overlayX = x - drag.offsetX
      drag.overlayY = y - drag.offsetY
      drag.overlay.style.transform = `translate3d(${drag.overlayX}px, ${drag.overlayY}px, 0)`
    }

    function updateTilt() {
      const drag = state.drag
      const raw = clamp(drag.vx * 3.4, -4, 4)
      const magnitude = clamp(Math.abs(raw), 2.2, 4)
      const target = drag.vx < -0.04 ? -magnitude : magnitude
      drag.tilt += (target - drag.tilt) * 0.28
      drag.inner.style.setProperty('--bmt-kb-tilt', `${drag.tilt.toFixed(2)}deg`)
    }

    /* ── 命中目标列与插入位置（占位坑随指针移动）─────────── */
    function updateDropTarget(x, y) {
      const drag = state.drag
      if (!drag) return

      const columns = Array.from(container.querySelectorAll('.bmt-kb-col'))
      let targetColumn = null
      let bestDistance = Infinity
      columns.forEach(column => {
        const rect = column.getBoundingClientRect()
        let distance = 0
        if (x < rect.left) distance = rect.left - x
        else if (x > rect.right) distance = x - rect.right
        if (distance < bestDistance) {
          bestDistance = distance
          targetColumn = column
        }
      })
      if (!targetColumn) return

      const list = targetColumn.querySelector('.bmt-kb-list')
      const cards = Array.from(list.querySelectorAll('.bmt-kb-card:not(.is-placeholder)'))
      let beforeCard = null
      for (const card of cards) {
        const rect = card.getBoundingClientRect()
        if (y < rect.top + rect.height / 2) {
          beforeCard = card
          break
        }
      }

      const placeholder = drag.placeholder
      const prevList = placeholder.parentElement
      const alreadyThere = prevList === list && placeholder.nextElementSibling === beforeCard

      if (!alreadyThere) {
        const affected = new Set([
          ...(prevList ? prevList.querySelectorAll('.bmt-kb-card:not(.is-placeholder)') : []),
          ...list.querySelectorAll('.bmt-kb-card:not(.is-placeholder)'),
        ])
        const firstRects = new Map()
        affected.forEach(card => firstRects.set(card, card.getBoundingClientRect()))

        list.insertBefore(placeholder, beforeCard)

        affected.forEach(card => {
          const first = firstRects.get(card)
          const last = card.getBoundingClientRect()
          const dx = first.left - last.left
          const dy = first.top - last.top
          if ((Math.abs(dx) > 0.5 || Math.abs(dy) > 0.5) && typeof card.animate === 'function') {
            card.animate(
              [{ transform: `translate(${dx}px, ${dy}px)` }, { transform: 'translate(0, 0)' }],
              { duration: 220, easing: 'cubic-bezier(0.2, 0.8, 0.2, 1)' }
            )
          }
        })
      }

      columns.forEach(column => column.classList.toggle('is-drop-target', column === targetColumn))
      drag.targetColumn = targetColumn
      drag.targetList = list
    }

    /* ── 松手：浮层落回占位坑 + scale 回弹 ────────────────── */
    function finishDrop() {
      const drag = state.drag
      if (!drag) return
      state.drag = null
      state.dropping = true
      stopAutoScroll()
      container.style.scrollSnapType = drag.snapType || ''
      suppressClickUntil = clock() + 400

      doc.body.classList.remove('is-bmt-kb-dragging')
      container.querySelectorAll('.bmt-kb-col.is-drop-target').forEach(column => column.classList.remove('is-drop-target'))

      const targetRect = drag.placeholder.getBoundingClientRect()
      const duration = 230

      drag.overlay.style.transition = `transform ${duration}ms cubic-bezier(0.22, 0.85, 0.3, 1)`
      drag.inner.style.transition = `transform ${duration}ms cubic-bezier(0.22, 0.85, 0.3, 1), box-shadow ${duration}ms ease`
      drag.overlay.style.transform = `translate3d(${targetRect.left}px, ${targetRect.top}px, 0)`
      drag.inner.style.transform = 'scale(1) rotate(0deg)'
      drag.inner.style.boxShadow = '0 4px 10px -8px rgba(16, 24, 40, 0.25)'

      later(() => {
        state.dropping = false
        removeOverlay(drag.overlay)
        if (!drag.card.isConnected) return

        drag.card.classList.remove('is-placeholder', 'is-landing')
        drag.card.removeAttribute('aria-hidden')
        void drag.card.offsetWidth
        drag.card.classList.add('is-landing')
        later(() => drag.card.classList.remove('is-landing'), 480)

        const targetTitle = drag.targetColumn.querySelector('h4').textContent.trim()
        announce(t('tools.kanban.moved', { title: drag.card.dataset.kbTitle || '', column: targetTitle }))
      }, Math.max(20, duration))
    }

    function cancelDrag() {
      const drag = state.drag
      if (!drag) return
      state.drag = null
      stopAutoScroll()
      container.style.scrollSnapType = drag.snapType || ''
      suppressClickUntil = clock() + 400
      doc.body.classList.remove('is-bmt-kb-dragging')
      container.querySelectorAll('.bmt-kb-col.is-drop-target').forEach(column => column.classList.remove('is-drop-target'))
      removeOverlay(drag.overlay)
      drag.card.classList.remove('is-placeholder', 'is-landing')
      drag.card.removeAttribute('aria-hidden')
      if (drag.homeParent && drag.homeParent.isConnected) {
        const next = drag.homeNext && drag.homeNext.parentElement === drag.homeParent ? drag.homeNext : null
        drag.homeParent.insertBefore(drag.card, next)
      }
    }

    /* ── 指针事件（鼠标 / 触控笔）──────────────────────── */
    function advanceDrag(x, y) {
      const drag = state.drag
      if (!drag) return
      const now = clock()
      const dt = Math.max(1, now - drag.lastTime)
      const vx = (x - drag.lastX) / dt
      drag.vx = drag.vx * 0.68 + vx * 0.32
      drag.lastX = x
      drag.lastY = y
      drag.lastTime = now
      drag.pointerX = x
      drag.pointerY = y

      moveOverlay(x, y)
      updateTilt()
      updateDropTarget(x, y)
    }

    function onPointerMove(event) {
      if (event.pointerType === 'touch') return
      if (state.pending && event.pointerId === state.pending.pointerId) {
        const pending = state.pending
        pending.lastX = event.clientX
        pending.lastY = event.clientY
        const dx = event.clientX - pending.startX
        const dy = event.clientY - pending.startY
        if (Math.hypot(dx, dy) > MOUSE_THRESHOLD) startDrag(pending, event.clientX, event.clientY)
        return
      }
      const drag = state.drag
      if (!drag || event.pointerId !== drag.pointerId) return
      advanceDrag(event.clientX, event.clientY)
    }

    function onPointerUp(event) {
      if (event.pointerType === 'touch') return
      if (state.pending && event.pointerId === state.pending.pointerId) {
        clearPending()
        return
      }
      const drag = state.drag
      if (drag && event.pointerId === drag.pointerId) {
        updateDropTarget(event.clientX, event.clientY)
        finishDrop()
      }
    }

    function onPointerCancel(event) {
      if (event.pointerType === 'touch') return
      if (state.pending && event.pointerId === state.pending.pointerId) {
        clearPending()
        return
      }
      if (state.drag && event.pointerId === state.drag.pointerId) cancelDrag()
    }

    /* ── 触屏事件：长按 200ms 激活，激活后接管滚动 ────────── */
    function findTouch(list, id) {
      for (let i = 0; i < list.length; i += 1) {
        if (list[i].identifier === id) return list[i]
      }
      return null
    }

    function onTouchStart(event) {
      if (destroyed || state.dropping || state.drag || state.pending) return
      if (event.touches.length !== 1) return
      const touch = event.touches[0]
      const card = event.target.closest('.bmt-kb-card')
      if (!card || !container.contains(card) || card.classList.contains('is-placeholder')) return

      const pending = {
        card,
        pointerId: touch.identifier,
        pointerType: 'touch',
        startX: touch.clientX,
        startY: touch.clientY,
        lastX: touch.clientX,
        lastY: touch.clientY,
        timer: null,
      }
      state.pending = pending
      card.classList.add('is-pressing')
      pending.timer = win.setTimeout(() => {
        if (state.pending !== pending || destroyed) return
        pending.timer = null
        startDrag(pending, pending.lastX, pending.lastY)
      }, TOUCH_HOLD_MS)
    }

    function onTouchMove(event) {
      const drag = state.drag
      if (drag && drag.pointerType === 'touch') {
        const touch = findTouch(event.touches, drag.pointerId) || findTouch(event.changedTouches, drag.pointerId)
        if (!touch) return
        if (event.cancelable) event.preventDefault()
        advanceDrag(touch.clientX, touch.clientY)
        return
      }

      const pending = state.pending
      if (!pending || pending.pointerType !== 'touch') return
      const touch = findTouch(event.touches, pending.pointerId) || findTouch(event.changedTouches, pending.pointerId)
      if (!touch) return
      pending.lastX = touch.clientX
      pending.lastY = touch.clientY
      const distance = Math.hypot(touch.clientX - pending.startX, touch.clientY - pending.startY)
      if (distance > TOUCH_THRESHOLD) {
        // 手指移动超过阈值视为滚动意图，放弃长按并保持原生滚动。
        clearPending()
      }
      // 待定阶段不调用 preventDefault：否则会锁死本次触摸的原生页面滚动。
    }

    function onTouchEnd(event) {
      const drag = state.drag
      if (drag && drag.pointerType === 'touch') {
        const ended = findTouch(event.changedTouches, drag.pointerId)
        if (!ended) return
        if (event.cancelable) event.preventDefault()
        updateDropTarget(ended.clientX, ended.clientY)
        finishDrop()
        return
      }
      if (state.pending && state.pending.pointerType === 'touch') clearPending()
    }

    function onTouchCancel() {
      if (state.drag && state.drag.pointerType === 'touch') cancelDrag()
      else if (state.pending && state.pending.pointerType === 'touch') clearPending()
    }

    function onKeyDown(event) {
      if (event.key !== 'Escape') return
      clearPending()
      if (state.drag) cancelDrag()
    }

    function onWindowBlur() {
      clearPending()
      if (state.drag) cancelDrag()
    }

    function onContextMenu(event) {
      if (event.target.closest('.bmt-kb-card')) event.preventDefault()
    }

    function onDragStart(event) {
      event.preventDefault()
    }

    function onContainerClick(event) {
      if (destroyed || state.drag || state.dropping) return
      if (clock() < suppressClickUntil) return
      const renameBtn =
        event.target && event.target.closest ? event.target.closest('[data-kb-rename]') : null
      if (renameBtn && container.contains(renameBtn)) {
        event.preventDefault()
        beginColumnRename(renameBtn.closest('.bmt-kb-col'))
        return
      }
      const target = event.target && event.target.closest ? event.target.closest('[data-kb-open]') : null
      if (!target || !container.contains(target)) return
      const key = target.getAttribute('data-kb-open')
      if (key && typeof openSetting === 'function') openSetting(key)
    }

    /* ── 词表更新时就地刷新文案，保留已调整的卡片顺序 ──────── */
    function relabel() {
      const columns = getColumns()
      const columnById = new Map(columns.map(column => [column.id, column]))
      const cardById = new Map()
      columns.forEach(column => {
        column.cards.forEach(card => cardById.set(card.id, card))
      })

      container.querySelectorAll('.bmt-kb-col').forEach(columnEl => {
        const columnData = columnById.get(columnEl.dataset.kbCol)
        if (columnData) {
          const title = columnTitle(columnData)
          const renameHint = t('tools.kanban.renameHint', { column: title })
          const renameBtn = columnEl.querySelector('.bmt-kb-rename')
          if (renameBtn) {
            renameBtn.textContent = t('tools.kanban.rename')
            renameBtn.title = renameHint
            renameBtn.setAttribute('aria-label', renameHint)
          }
          if (!columnEl.classList.contains('is-renaming')) {
            const heading = columnEl.querySelector('.bmt-kb-col-head h4')
            if (heading) {
              heading.textContent = title
              heading.title = title
            }
          }
          const input = columnEl.querySelector('.bmt-kb-col-rename-input')
          if (input) input.setAttribute('aria-label', t('tools.kanban.renameHint', { column: columnData.title }))
        }
        const list = columnEl.querySelector('.bmt-kb-list')
        if (list) list.dataset.empty = t('tools.kanban.empty')

        columnEl.querySelectorAll('.bmt-kb-card').forEach(cardEl => {
          const cardData = cardById.get(cardEl.dataset.kbCardId)
          if (!cardData) return
          const titleEl = cardEl.querySelector('.bmt-kb-card-title')
          if (titleEl) titleEl.textContent = cardData.title
          cardEl.dataset.kbTitle = cardData.title
          cardEl.setAttribute('aria-label', cardData.title)
          const tagsEl = cardEl.querySelector('.bmt-kb-tags')
          if (tagsEl) tagsEl.innerHTML = tagsMarkup(cardData)
        })
      })
    }

    function reset() {
      if (activeRenameCancel) activeRenameCancel()
      clearPending()
      if (state.drag) cancelDrag()
      state.dropping = false
      timers.forEach(id => win.clearTimeout(id))
      timers.clear()
      doc.body.classList.remove('is-bmt-kb-dragging')
      removeAllOverlays()
      Object.keys(columnNameOverrides).forEach(id => delete columnNameOverrides[id])
      saveColumnNames()
      renderBoard()
      announce(t('tools.kanban.resetDone'))
    }

    function destroy() {
      if (activeRenameCancel) activeRenameCancel()
      destroyed = true
      clearPending()
      if (state.drag) cancelDrag()
      stopAutoScroll()
      state.dropping = false
      timers.forEach(id => win.clearTimeout(id))
      timers.clear()
      doc.body.classList.remove('is-bmt-kb-dragging')
      removeAllOverlays()
      container.removeEventListener('pointerdown', onPointerDown)
      container.removeEventListener('touchstart', onTouchStart)
      container.removeEventListener('touchmove', onTouchMove)
      container.removeEventListener('touchend', onTouchEnd)
      container.removeEventListener('touchcancel', onTouchCancel)
      container.removeEventListener('contextmenu', onContextMenu)
      container.removeEventListener('dragstart', onDragStart)
      container.removeEventListener('click', onContainerClick)
      win.removeEventListener('pointermove', onPointerMove)
      win.removeEventListener('pointerup', onPointerUp)
      win.removeEventListener('pointercancel', onPointerCancel)
      win.removeEventListener('blur', onWindowBlur)
      doc.removeEventListener('keydown', onKeyDown)
      container.innerHTML = ''
    }

    container.addEventListener('pointerdown', onPointerDown)
    container.addEventListener('touchstart', onTouchStart, { passive: true })
    container.addEventListener('touchmove', onTouchMove, { passive: false })
    container.addEventListener('touchend', onTouchEnd, { passive: false })
    container.addEventListener('touchcancel', onTouchCancel, { passive: true })
    container.addEventListener('contextmenu', onContextMenu)
    container.addEventListener('dragstart', onDragStart)
    container.addEventListener('click', onContainerClick)
    win.addEventListener('pointermove', onPointerMove, { passive: true })
    win.addEventListener('pointerup', onPointerUp)
    win.addEventListener('pointercancel', onPointerCancel)
    win.addEventListener('blur', onWindowBlur)
    doc.addEventListener('keydown', onKeyDown)

    renderBoard()
    return { reset, relabel, destroy }
  }

  const KanbanBoard = defineComponent({
    name: 'BetterMasKanbanBoard',
    props: {
      translate: { type: Function, required: true },
      columns: { type: Array, required: true },
      onOpen: { type: Function, default: null },
    },
    setup(props) {
      const host = ref(null)
      let controller = null
      let signature = JSON.stringify(props.columns)

      onMounted(() => {
        if (!host.value) return
        signature = JSON.stringify(props.columns)
        controller = mountKanbanBoard(host.value, {
          translate: props.translate,
          getColumns: () => props.columns,
          openSetting: key => {
            if (typeof props.onOpen === 'function') props.onOpen(key)
          },
        })
      })

      onBeforeUnmount(() => {
        if (controller) controller.destroy()
        controller = null
      })

      watch(
        () => JSON.stringify(props.columns),
        next => {
          if (next === signature) return
          signature = next
          if (controller) controller.relabel()
        }
      )

      const handleReset = () => {
        if (controller) controller.reset()
      }

      return () =>
        h('section', { class: ['bmt-card', 'bmt-card--wide', 'bmt-kb-wrap-card'] }, [
          h('header', { class: 'bmt-card-head bmt-kb-head' }, [
            h('h3', { class: 'bmt-card-title' }, props.translate('tools.kanban.title')),
            h('div', { class: 'bmt-kb-head-right' }, [
              h('span', { class: 'bmt-kb-hint' }, props.translate('tools.kanban.hint')),
              h(
                'button',
                {
                  class: 'bmt-kb-reset',
                  type: 'button',
                  onClick: handleReset,
                },
                props.translate('tools.kanban.reset')
              ),
            ]),
          ]),
          h('div', { class: 'bmt-card-body' }, [
            h('div', { class: 'bmt-kb-board', ref: host }),
          ]),
        ])
    },
  })

  return defineComponent({
    name: 'BetterMasOverview',
    props: {
      panel: { type: Object, required: true },
    },
    setup(props) {
      const panel = props.panel
      const t = (key, params) => panel.t(key, params)

      const loading = ref(true)
      const refreshing = ref(false)
      const error = ref('')
      const refreshError = ref('')
      const data = ref(null)
      const loadedAt = ref(null)

      async function load(manual = false) {
        if (manual && refreshing.value) return
        if (data.value) refreshing.value = true
        else loading.value = true
        if (!manual) error.value = ''
        refreshError.value = ''
        try {
          const result = await panel.request('GET', '/overview')
          if (!result?.ok || result.data?.code !== 200) {
            throw new Error(result?.data?.message || t('tools.loadFailed'))
          }
          data.value = result.data.data || null
          loadedAt.value = new Date()
        } catch (exception) {
          const message = String(
            exception?.message || exception || t('tools.loadFailed')
          )
          if (data.value) refreshError.value = message
          else error.value = message
        } finally {
          loading.value = false
          refreshing.value = false
        }
      }

      onMounted(() => void load())

      // 首次加载：骨架屏按真实布局（页头 + 看板 + 页脚）摆放占位块；
      // 数据到达后骨架交叉淡出（300ms exit），真实内容 300ms 交错淡入。
      const SKELETON_COL_CARDS = [2, 2, 1, 1]
      const SKELETON_LINE_WIDTHS = [68, 54, 62, 48]

      function overviewSkeletonNode(options = {}) {
        return h(
          'div',
          {
            class: [
              'bettermas-tools-page',
              'bmt-skel',
              { 'is-overlay': Boolean(options.overlay), 'is-leaving': Boolean(options.leaving) },
            ],
            'aria-hidden': 'true',
          },
          [
            h('header', { class: 'bmt-head' }, [
              h('div', { class: 'bmt-head-main' }, [
                h('span', { class: 'bmt-skel-block bmt-skel-title' }),
                h('span', { class: 'bmt-skel-block bmt-skel-version' }),
              ]),
              h('div', { class: 'bmt-head-actions' }, [
                h('span', { class: 'bmt-skel-block bmt-skel-updated' }),
                h('span', { class: 'bmt-skel-block bmt-skel-btn' }),
              ]),
            ]),
            h('section', { class: 'bmt-card bmt-card--wide bmt-kb-wrap-card' }, [
              h('header', { class: 'bmt-card-head bmt-kb-head' }, [
                h('span', { class: 'bmt-skel-block bmt-skel-card-title' }),
                h('span', { class: 'bmt-skel-block bmt-skel-hint' }),
              ]),
              h(
                'div',
                { class: 'bmt-kb-board' },
                SKELETON_COL_CARDS.map((count, col) =>
                  h('div', { class: 'bmt-kb-col', key: col }, [
                    h('div', { class: 'bmt-kb-col-head' }, [
                      h('span', { class: 'bmt-skel-block bmt-skel-col-title' }),
                      h('span', { class: 'bmt-skel-block bmt-skel-rename' }),
                    ]),
                    h(
                      'div',
                      { class: 'bmt-kb-list' },
                      Array.from({ length: count }, (_, index) =>
                        h('div', { class: 'bmt-kb-card bmt-skel-card', key: index }, [
                          h('span', {
                            class: 'bmt-skel-block bmt-skel-line',
                            style: {
                              width: `${SKELETON_LINE_WIDTHS[(col + index) % SKELETON_LINE_WIDTHS.length]}%`,
                            },
                          }),
                          h('div', { class: 'bmt-kb-card-foot' }, [
                            h('span', { class: 'bmt-kb-tags' }, [
                              h('span', { class: 'bmt-skel-block bmt-skel-tag' }),
                              h('span', { class: 'bmt-skel-block bmt-skel-tag bmt-skel-tag--sm' }),
                            ]),
                            h('span', { class: 'bmt-skel-block bmt-skel-grip' }),
                          ]),
                        ])
                      )
                    ),
                  ])
                )
              ),
            ]),
            h('p', { class: 'bmt-skel-block bmt-skel-foot' }),
          ]
        )
      }

      const skeletonLeaving = ref(false)
      const contentRevealing = ref(false)
      let revealTimer = null
      watch(
        () => loading.value && !data.value,
        (pending, previous) => {
          if (previous && !pending && data.value) {
            skeletonLeaving.value = true
            contentRevealing.value = true
            if (revealTimer) window.clearTimeout(revealTimer)
            revealTimer = window.setTimeout(() => {
              revealTimer = null
              skeletonLeaving.value = false
              contentRevealing.value = false
            }, 580)
          }
        }
      )
      onBeforeUnmount(() => {
        if (revealTimer) window.clearTimeout(revealTimer)
        revealTimer = null
      })

      const updatedText = computed(() => {
        if (!loadedAt.value) return '—'
        return formatClock(loadedAt.value)
      })

      function formatDuration(totalSeconds) {
        const seconds = Math.max(0, Math.round(Number(totalSeconds) || 0))
        const hours = Math.floor(seconds / 3600)
        const minutes = Math.floor((seconds % 3600) / 60)
        if (hours > 0) {
          return t('settings.signflow.durationHM', { hours, minutes })
        }
        if (minutes > 0) return t('settings.signflow.durationM', { minutes })
        return t('settings.signflow.durationS', { seconds })
      }

      const kanbanBoardData = computed(() =>
        buildKanbanColumns(data.value, t, formatDuration)
      )

      function openSetting(key) {
        const uid = data.value && data.value.settingsRecordUid
        if (!uid) {
          if (typeof panel.notify === 'function') {
            panel.notify('error', t('tools.kanban.openFailed'))
          }
          return
        }
        try {
          window.location.hash =
            `#/plugins/${encodeURIComponent(String(uid))}/settings` +
            `?focus=${encodeURIComponent(String(key))}`
        } catch (exception) {
          if (typeof panel.notify === 'function') {
            panel.notify('error', t('tools.kanban.openFailed'))
          }
        }
      }

      const alertNode = (type, message, description) =>
        h(antd.Alert, {
          type,
          showIcon: false,
          message,
          description: description || undefined,
          class: 'bmt-alert',
        })

      return () => {
        const pageClass = 'bettermas-tools-page'

        if (loading.value && !data.value) {
          return overviewSkeletonNode()
        }

        if (error.value && !data.value) {
          return h('div', { class: pageClass }, [
            h(antd.Alert, {
              type: 'error',
              showIcon: false,
              message: t('tools.loadFailed'),
              description: error.value,
              class: 'bmt-state-alert',
              action: h(
                antd.Button,
                { size: 'small', onClick: () => void load() },
                { default: () => t('tools.retry') }
              ),
            }),
          ])
        }

        const d = data.value
        if (!d) {
          return h('div', { class: pageClass }, [
            h(ui.NoData, { description: t('tools.loadFailed') }),
          ])
        }

        const al = d.autoLogin || {}
        const rt = d.runtime || {}
        const act = d.activity || {}

        const header = h('header', { class: 'bmt-head' }, [
          h('div', { class: 'bmt-head-main' }, [
            h('h2', { class: 'bmt-title' }, t('tools.title')),
            d.version
              ? h('span', { class: 'bmt-version' }, `v${d.version}`)
              : null,
          ]),
          h('div', { class: 'bmt-head-actions' }, [
            h(
              'span',
              { class: 'bmt-updated' },
              t('tools.updatedAt', { time: updatedText.value })
            ),
            h(
              antd.Button,
              {
                size: 'small',
                loading: refreshing.value,
                onClick: () => void load(true),
              },
              { default: () => t('tools.refresh') }
            ),
          ]),
        ])

        const alerts = []
        if (Array.isArray(d.errors) && d.errors.length) {
          alerts.push(
            alertNode(
              'warning',
              t('tools.partialWarning', {
                sections: d.errors
                  .map(key => {
                    const mapped = key === 'runtime' ? 'protect' : key
                    return t(`tools.section.${mapped}`)
                  })
                  .join(' · '),
              })
            )
          )
        }
        if (refreshError.value) {
          alerts.push(alertNode('warning', refreshError.value))
        }
        if (al.legacyPassword) {
          alerts.push(alertNode('warning', t('status.legacyWarning')))
        }
        if (al.exeExists === false) {
          alerts.push(alertNode('error', t('status.exeMissing')))
        }
        if (al.error) {
          alerts.push(alertNode('error', String(al.error)))
        }
        const ruleErrors = Array.isArray(rt.ruleErrors)
          ? rt.ruleErrors.filter(Boolean)
          : []
        if (ruleErrors.length) {
          alerts.push(
            alertNode(
              'warning',
              t('tools.protect.ruleErrors'),
              h(
                'ul',
                { class: 'bmt-alert-list' },
                ruleErrors.map((message, index) =>
                  h('li', { key: index }, String(message))
                )
              )
            )
          )
        }
        const hookErrors = Array.isArray(rt.hookErrors)
          ? rt.hookErrors.filter(Boolean)
          : []
        if (hookErrors.length) {
          alerts.push(
            alertNode(
              'warning',
              t('tools.protect.hookErrors'),
              h(
                'ul',
                { class: 'bmt-alert-list' },
                hookErrors.map((message, index) =>
                  h('li', { key: index }, String(message))
                )
              )
            )
          )
        }
        const failedGames = Array.isArray(act.failedGames)
          ? act.failedGames.filter(Boolean)
          : []
        if (failedGames.length) {
          alerts.push(
            alertNode(
              'warning',
              t('tools.activity.syncFailed', { count: failedGames.length }),
              failedGames.join(' · ')
            )
          )
        }

        return h(
          'div',
          {
            class: [
              pageClass,
              {
                'is-skeleton-overlay': skeletonLeaving.value,
                'is-revealing': contentRevealing.value,
              },
            ],
          },
          [
            header,
            alerts.length
              ? h('div', { class: 'bmt-alerts bmt-top-alerts' }, alerts)
              : null,
            h('div', { class: 'bmt-grid' }, [
              h(KanbanBoard, {
                key: 'kanban-board',
                translate: t,
                columns: kanbanBoardData.value,
                onOpen: openSetting,
              }),
            ]),
            h('p', { class: 'bmt-footnote' }, t('tools.readOnlyNote')),
            skeletonLeaving.value
              ? overviewSkeletonNode({ overlay: true, leaving: true })
              : null,
          ]
        )
      }
    },
  })
})()