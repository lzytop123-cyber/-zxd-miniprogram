const test = require('node:test')
const assert = require('node:assert/strict')
const path = require('node:path')

const root = path.resolve(__dirname, '..')

function mockModule(relative, exports) {
  const file = path.join(root, relative)
  require.cache[file] = { id: file, filename: file, loaded: true, exports }
}

function loadPage(relative, { request, wx }) {
  mockModule('utils/request.js', {
    request,
    formatRequestError: (e) => (e && e.message) || '',
    invalidateCache() {},
  })
  mockModule('utils/seat-layout.js', { getLayout: () => ({}), seatDisplay: () => ({}) })
  mockModule('utils/auth.js', { isLoggedIn: () => true, waitForLogin: async () => {} })
  let page
  global.Page = (p) => { page = p }
  global.getApp = () => ({ globalData: {} })
  global.getCurrentPages = () => []
  global.wx = { showLoading() {}, hideLoading() {}, showToast() {}, setStorageSync() {}, ...wx }
  const file = path.join(root, relative)
  delete require.cache[file]
  delete require.cache[path.join(root, 'utils/pay.js')]
  require(file)
  page.setData = function setData(patch) { Object.assign(this.data, patch) }
  return page
}

async function submit({ requestPayment, payResponse }) {
  const urls = []
  const modals = []
  const stored = {}
  const page = loadPage('pages/booking/order.js', {
    request: async ({ url }) => {
      urls.push(url)
      if (url === '/reservation/create') return { id: 7, order_no: 'N7' }
      if (url === '/reservation/pay') return payResponse
      if (url.endsWith('/confirm-pay')) {
        if (!payResponse.wechat_pay) return { id: 7, pay_status: 1 }
        throw new Error('支付尚未到账，请稍后再试')
      }
      return { id: 7, pay_status: 0, status: 0 }
    },
    wx: {
      requestPayment,
      showModal: (o) => modals.push(o),
      setStorageSync: (k, v) => { stored[k] = v },
      switchTab() {},
    },
  })
  Object.assign(page.data, { storeId: 1, seatId: 1, payType: 'wechat', billType: 'hourly' })
  const realTimeout = global.setTimeout
  global.setTimeout = (fn) => realTimeout(fn, 0)
  try {
    await page.submitOrder()
  } finally {
    global.setTimeout = realTimeout
  }
  return { urls, modals, stored, page }
}

const wechatPay = { package: 'prepay_id=real', timeStamp: '1', nonceStr: 'n', paySign: 's' }

test('已扣款但确认超时时保留订单', async () => {
  const { urls, modals, stored } = await submit({
    payResponse: { wechat_pay: wechatPay },
    requestPayment: (o) => o.success(),
  })
  assert.ok(!urls.includes('/reservation/7/cancel'))
  assert.equal(stored.pay_confirming_id, 7)
  assert.match(modals[0].content, /请勿重复支付/)
})

test('用户主动取消支付时仍释放座位', async () => {
  const { urls } = await submit({
    payResponse: { wechat_pay: wechatPay },
    requestPayment: (o) => o.fail({ errMsg: 'requestPayment:fail cancel' }),
  })
  assert.ok(urls.includes('/reservation/7/cancel'))
})

test('0 元订单不调起微信支付', async () => {
  const { page, urls } = await submit({
    payResponse: { wechat_pay: null },
    requestPayment: () => assert.fail('不应调起微信支付'),
  })
  assert.equal(page._payCompleted, true)
  assert.ok(!urls.includes('/reservation/7/cancel'))
})
