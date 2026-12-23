const { isDevEnv } = require('../config')

function isMockPrepay(wechatPay) {
  return wechatPay && String(wechatPay.package || '').includes('mock_prepay')
}

function isPayCancelled(err) {
  if (!err) return false
  if (err.cancelled || err.code === 'PAY_CANCEL') return true
  const msg = String(err.errMsg || err.message || '')
  return /cancel/i.test(msg)
}

// 微信支付能力被限制（例如入口场景受限、账号风控、未实名、或小程序/商户号限权）
function isPayBanned(err) {
  if (!err) return false
  const msg = String(err.errMsg || err.message || '')
  return /banned/i.test(msg)
}

function collectPayClientContext(meta) {
  const ctx = {}
  try {
    if (typeof wx !== 'undefined') {
      const enter = typeof wx.getEnterOptionsSync === 'function'
        ? wx.getEnterOptionsSync()
        : (typeof wx.getLaunchOptionsSync === 'function' ? wx.getLaunchOptionsSync() : null)
      if (enter && enter.scene != null) ctx.scene = Number(enter.scene)

      if (typeof wx.getDeviceInfo === 'function') {
        const dev = wx.getDeviceInfo() || {}
        if (dev.platform) ctx.platform = String(dev.platform)
        if (dev.system) ctx.system = String(dev.system)
        const bm = [dev.brand, dev.model].filter(Boolean).join(' ').trim()
        if (bm) ctx.brand_model = bm
      } else if (typeof wx.getSystemInfoSync === 'function') {
        const sys = wx.getSystemInfoSync() || {}
        if (sys.platform) ctx.platform = String(sys.platform)
        if (sys.system) ctx.system = String(sys.system)
        const bm = [sys.brand, sys.model].filter(Boolean).join(' ').trim()
        if (bm) ctx.brand_model = bm
        if (sys.version) ctx.wechat_version = String(sys.version)
        if (sys.SDKVersion) ctx.sdk_version = String(sys.SDKVersion)
      }

      if (typeof wx.getAppBaseInfo === 'function') {
        const base = wx.getAppBaseInfo() || {}
        if (base.version) ctx.wechat_version = String(base.version)
        if (base.SDKVersion) ctx.sdk_version = String(base.SDKVersion)
      }
    }
  } catch (_) {
    // ignore context collection errors
  }

  try {
    if (typeof getCurrentPages === 'function') {
      const pages = getCurrentPages() || []
      const cur = pages[pages.length - 1]
      if (cur && cur.route) ctx.page = String(cur.route)
    }
  } catch (_) {
    // ignore
  }

  if (meta && typeof meta === 'object') {
    if (meta.orderType) ctx.order_type = String(meta.orderType)
    if (meta.orderNo) ctx.order_no = String(meta.orderNo)
    if (meta.reservationId != null) ctx.reservation_id = Number(meta.reservationId)
    if (meta.storeId != null) ctx.store_id = Number(meta.storeId)
    if (meta.amount != null) ctx.amount = String(meta.amount)
    if (meta.page) ctx.page = String(meta.page)
  }
  return ctx
}

function reportWechatPayError(err, meta) {
  try {
    const { request } = require('./request')
    const ctx = collectPayClientContext(meta)
    const payload = {
      err_msg: String((err && (err.errMsg || err.message)) || 'unknown'),
      ...ctx,
    }
    if (err && err.errno != null && Number.isFinite(Number(err.errno))) {
      payload.errno = Number(err.errno)
    }
    request({
      url: '/payment/client-error',
      method: 'POST',
      data: payload,
      silent: true,
    }).catch(() => {})
  } catch (_) {
    // ignore reporting failures
  }
}

function formatWechatPayFailContent(err, fallbackHint) {
  const rawMsg = String((err && (err.errMsg || err.message)) || '微信支付调用失败').trim()
  const errnoPart = err && err.errno != null ? ` (errno: ${err.errno})` : ''
  const scene = err && err.payContext && err.payContext.scene != null ? err.payContext.scene : null
  const scenePart = scene != null ? `\n入口场景：${scene}` : ''
  const alt = fallbackHint ? `也可${fallbackHint}。` : ''
  return `微信返回：${rawMsg}${errnoPart}${scenePart}\n请关闭小程序后从微信重新搜索「知行岛自习室」进入再试；${alt}`.trim()
}

function sleep(ms) {
  return new Promise((resolve) => setTimeout(resolve, ms))
}

/**
 * 微信支付客户端成功后，等待服务端确认 pay_status=1。
 * mock 预支付走 mock-pay，已在 completeWechatPay 内完成。
 */
async function ensureReservationPaid(reservationId, wechatPay) {
  const { request } = require('./request')

  if (isMockPrepay(wechatPay)) {
    const row = await request({
      url: `/reservation/${reservationId}`,
      silent: true,
      force: true,
    })
    if (!row || row.pay_status !== 1) {
      throw new Error('支付未完成，请稍后在「我的订单」查看')
    }
    return row
  }

  const attempts = 24
  for (let i = 0; i < attempts; i += 1) {
    try {
      return await request({
        url: `/reservation/${reservationId}/confirm-pay`,
        method: 'POST',
        silent: true,
      })
    } catch (e) {
      if (i === attempts - 1) {
        throw new Error('支付确认中，请稍后在「我的订单」查看或下拉刷新')
      }
      await sleep(500)
    }
  }
  throw new Error('支付确认超时')
}

/**
 * 完成微信支付；mock 预支付仅在 develop 环境可用。
 * 用户取消支付时抛出 cancelled=true 的错误，调用方勿展示原始 errMsg。
 */
function completeWechatPay(wechatPay, mockRequest, meta) {
  if (!wechatPay) return Promise.resolve()

  if (isMockPrepay(wechatPay)) {
    if (!isDevEnv()) {
      return Promise.reject(new Error('支付服务未配置，请联系店长'))
    }
    if (typeof mockRequest === 'function') {
      return mockRequest()
    }
    return Promise.resolve()
  }

  return new Promise((resolve, reject) => {
    wx.requestPayment({
      timeStamp: wechatPay.timeStamp,
      nonceStr: wechatPay.nonceStr,
      package: wechatPay.package,
      signType: wechatPay.signType || 'RSA',
      paySign: wechatPay.paySign,
      success: resolve,
      fail: (err) => {
        const msg = (err && err.errMsg) || ''
        if (/cancel/i.test(msg)) {
          const e = new Error('已取消支付')
          e.code = 'PAY_CANCEL'
          e.cancelled = true
          reject(e)
          return
        }
        const e = new Error(msg || '支付失败')
        e.errMsg = msg || '支付失败'
        if (err && err.errno != null) e.errno = err.errno
        e.rawError = err
        e.payContext = collectPayClientContext(meta)
        reportWechatPayError(e, meta)
        reject(e)
      },
    })
  })
}

/**
 * 购卡：微信支付成功后主动确认发卡（不等待微信回调）。
 */
async function ensureCardPurchasePaid(orderNo, wechatPay) {
  const { request } = require('./request')

  if (isMockPrepay(wechatPay)) {
    return
  }

  const attempts = 24
  for (let i = 0; i < attempts; i += 1) {
    try {
      return await request({
        url: `/card/purchase/${orderNo}/confirm-pay`,
        method: 'POST',
        silent: true,
      })
    } catch (e) {
      if (i === attempts - 1) {
        throw new Error('支付确认中，请稍后下拉刷新「我的期限卡」')
      }
      await sleep(500)
    }
  }
  throw new Error('支付确认超时')
}

/**
 * 余额充值：微信支付成功后主动确认入账（不等待微信回调）。
 */
async function ensureRechargePaid(orderNo, wechatPay) {
  const { request } = require('./request')

  if (isMockPrepay(wechatPay)) {
    return
  }

  const attempts = 24
  for (let i = 0; i < attempts; i += 1) {
    try {
      return await request({
        url: `/user/recharge/${orderNo}/confirm-pay`,
        method: 'POST',
        silent: true,
      })
    } catch (e) {
      if (i === attempts - 1) {
        throw new Error('充值确认中，请稍后下拉刷新「钱包」')
      }
      await sleep(500)
    }
  }
  throw new Error('充值确认超时')
}

module.exports = {
  isMockPrepay,
  isPayCancelled,
  isPayBanned,
  formatWechatPayFailContent,
  completeWechatPay,
  ensureReservationPaid,
  ensureCardPurchasePaid,
  ensureRechargePaid,
}
