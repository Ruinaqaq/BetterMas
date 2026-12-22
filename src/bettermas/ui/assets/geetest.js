(function () {
  var config = window.__BETTERMAS_SMS_CAPTCHA__ || {}
  if (!config || !config.nonce) {
    try {
      config = JSON.parse(decodeURIComponent(location.hash.slice(1))) || {}
    } catch (error) {
      config = {}
    }
  }
  var status = document.getElementById('status')
  var failed = false
  var instance = null
  var mode = String(config.mode || 'geetest4')

  function notify(data) {
    try {
      parent.postMessage(
        Object.assign({ kind: 'bettermas-sms-captcha', nonce: config.nonce || '' }, data),
        '*'
      )
    } catch (error) {
      // 父页面已关闭时忽略
    }
  }

  function fail() {
    if (failed) return
    failed = true
    clearTimeout(loadTimer)
    if (status) status.textContent = '验证服务加载失败，请重试。'
    notify({ error: true })
  }

  var loadTimer = setTimeout(fail, 20000)
  window.addEventListener('pagehide', function () {
    clearTimeout(loadTimer)
    try {
      if (instance && typeof instance.destroy === 'function') instance.destroy()
    } catch (error) {
      // ignore
    }
  })

  function submitSolution(captcha) {
    var solution = {}
    try {
      solution = captcha.getValidate() || {}
    } catch (error) {
      solution = {}
    }
    if (!solution || typeof solution !== 'object') return
    var payload = {}
    Object.keys(solution).forEach(function (key) {
      var value = solution[key]
      if (value !== undefined && value !== null) payload[key] = String(value)
    })
    if (!failed) notify({ solution: payload })
  }

  function loadScript(src, onload) {
    var script = document.createElement('script')
    script.src = src
    script.onerror = fail
    script.onload = onload
    document.head.appendChild(script)
  }

  function startGeetest4() {
    if (typeof window.initGeetest4 !== 'function') return fail()
    var options = {
      captchaId: config.captchaId || config.gt || '',
      product: config.product || 'bind',
      language: 'zho',
      protocol: 'https://',
    }
    if (mode === 'aigis') {
      if (config.riskType) options.riskType = config.riskType
      if (config.userInfo) options.userInfo = config.userInfo
    }
    try {
      window.initGeetest4(options, function (captcha) {
        if (failed) {
          try { captcha.destroy() } catch (error) {}
          return
        }
        instance = captcha
        captcha.onReady(function () {
          if (failed) return
          clearTimeout(loadTimer)
          if (status) status.textContent = '请完成下方验证'
          try { captcha.showCaptcha() } catch (error) {}
          notify({ ready: true })
        })
        captcha.onSuccess(function () { submitSolution(captcha) })
        captcha.onError(fail)
      })
    } catch (error) {
      fail()
    }
  }

  function startGeetest3() {
    if (typeof window.initGeetest !== 'function') return fail()
    try {
      window.initGeetest(
        {
          gt: config.gt || config.captchaId || '',
          challenge: config.challenge || '',
          offline: false,
          new_captcha: config.newCaptcha !== false,
          product: 'bind',
          lang: 'zho',
          https: true,
        },
        function (captcha) {
          if (failed) return
          instance = captcha
          captcha.appendTo('#captcha')
          clearTimeout(loadTimer)
          if (status) status.textContent = '请完成下方验证'
          notify({ ready: true })
          captcha.onSuccess(function () { submitSolution(captcha) })
          captcha.onError(fail)
        }
      )
    } catch (error) {
      fail()
    }
  }

  if (mode === 'geetest3') {
    loadScript('https://static.geetest.com/static/js/gt.0.4.9.js', startGeetest3)
  } else {
    loadScript('https://static.geetest.com/v4/gt4.js', startGeetest4)
  }
})();