const test = require('node:test')
const assert = require('node:assert/strict')
const path = require('node:path')

function loadPayWithMocks({ requestImpl, wxOverrides = {} }) {
  const payPath = path.resolve(__dirname, '../utils/pay.js')
  const reqPath = path.resolve(__dirname, '../utils/request.js')
  const cfgPath = path.resolve(__dirname, '../config.js')

  const origReq = require.cache[reqPath]
  const origCfg = require.cache[cfgPath]
  const origPay = require.cache[payPath]
  const origWx = global.wx
  const origGetCurrentPages = global.getCurrentPages

  require.cache[reqPath] = {
    id: reqPath,
    filename: reqPath,
    loaded: true,
    exports: { request: requestImpl },
  }
  require.cache[cfgPath] = {
    id: cfgPath,
    filename: cfgPath,
    loaded: true,
    exports: { isDevEnv: () => false },
  }
  delete require.cache[payPath]

  global.wx = {
    getEnterOptionsSync: () => ({ scene: 1154 }),
    getDeviceInfo: () => ({ platform: 'android', system: 'Android 14', brand: 'Xiaomi', model: '23116PN5BC' }),
    getAppBaseInfo: () => ({ version: '8.0.50', SDKVersion: '3.5.0' }),
    ...wxOverrides,
  }
  global.getCurrentPages = () => [{ route: 'pages/booking/order' }]

  const mod = require(payPath)
  const cleanup = () => {
    delete require.cache[payPath]
    if (origPay) require.cache[payPath] = origPay
    if (origReq) require.cache[reqPath] = origReq
    else delete require.cache[reqPath]
    if (origCfg) require.cache[cfgPath] = origCfg
    else delete require.cache[cfgPath]
    global.wx = origWx
    global.getCurrentPages = origGetCurrentPages
  }
  return { mod, cleanup }
}

test('completeWechatPay reports real errMsg, errno, and scene on non-cancel failure', async () => {
  const reported = []
  const { mod, cleanup } = loadPayWithMocks({
    requestImpl: async (opts) => {
      reported.push(opts)
      return { logged: true }
    },
    wxOverrides: {
      requestPayment({ fail }) {
        fail({ errMsg: 'requestPayment:fail banned', errno: 103 })
      },
    },
  })

  try {
    let caught = null
    try {
      await mod.completeWechatPay(
        { timeStamp: '1', nonceStr: 'n', package: 'prepay_id=real', paySign: 's' },
        null,
        { orderType: 'reservation', orderNo: 'RES123', reservationId: 9, storeId: 2, amount: 17 }
      )
    } catch (e) {
      caught = e
    }

    assert.ok(caught)
    assert.equal(mod.isPayBanned(caught), true)
    assert.equal(caught.errMsg, 'requestPayment:fail banned')
    assert.equal(caught.errno, 103)
    assert.equal(reported.length, 1)
    assert.equal(reported[0].url, '/payment/client-error')
    assert.equal(reported[0].method, 'POST')
    assert.equal(reported[0].data.err_msg, 'requestPayment:fail banned')
    assert.equal(reported[0].data.errno, 103)
    assert.equal(reported[0].data.scene, 1154)
    assert.equal(reported[0].data.store_id, 2)
    assert.equal(reported[0].data.order_no, 'RES123')

    const text = mod.formatWechatPayFailContent(caught, '改用余额或期限卡支付')
    assert.match(text, /requestPayment:fail banned/)
    assert.match(text, /errno: 103/)
    assert.match(text, /入口场景：1154/)
  } finally {
    cleanup()
  }
})

test('completeWechatPay does not report user cancel', async () => {
  const reported = []
  const { mod, cleanup } = loadPayWithMocks({
    requestImpl: async (opts) => {
      reported.push(opts)
      return { logged: true }
    },
    wxOverrides: {
      requestPayment({ fail }) {
        fail({ errMsg: 'requestPayment:fail cancel' })
      },
    },
  })

  try {
    let caught = null
    try {
      await mod.completeWechatPay(
        { timeStamp: '1', nonceStr: 'n', package: 'prepay_id=real', paySign: 's' },
        null,
        { orderType: 'recharge', orderNo: 'RCH1' }
      )
    } catch (e) {
      caught = e
    }

    assert.ok(caught)
    assert.equal(mod.isPayCancelled(caught), true)
    assert.equal(reported.length, 0)
  } finally {
    cleanup()
  }
})
