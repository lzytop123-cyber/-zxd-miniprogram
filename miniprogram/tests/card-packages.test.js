const test = require('node:test')
const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const vm = require('node:vm')

const ROOT = path.resolve(__dirname, '..')
const cardDisplay = require('../utils/cardDisplay')

function loadPage(relPath, mocks, wxOverrides = {}) {
  const code = fs.readFileSync(path.join(ROOT, relPath), 'utf8')
  let captured = null
  const sandbox = {
    Page: (def) => { captured = def },
    wx: {
      showToast() {},
      showLoading() {},
      hideLoading() {},
      showModal() {},
      showActionSheet() {},
      navigateTo() {},
      getStorageSync() { return null },
      setStorageSync() {},
      ...wxOverrides,
    },
    require: (id) => {
      if (Object.prototype.hasOwnProperty.call(mocks, id)) return mocks[id]
      throw new Error(`unexpected require: ${id}`)
    },
    console,
    setTimeout,
    clearTimeout,
    Date,
    Number,
    String,
    Boolean,
    Array,
    Object,
    Math,
    JSON,
    Promise,
  }
  vm.runInNewContext(code, sandbox, { filename: relPath })
  return captured
}

function pageInstance(def, dataOverrides = {}) {
  const inst = {
    data: { ...JSON.parse(JSON.stringify(def.data || {})), ...dataOverrides },
    setData(patch, cb) {
      Object.assign(this.data, patch)
      if (typeof cb === 'function') cb()
    },
  }
  for (const [k, v] of Object.entries(def)) {
    if (k !== 'data' && typeof v === 'function') inst[k] = v.bind(inst)
  }
  return inst
}

test('hourlyAllowsMultiUse respects explicit allow_multi_use switch before 50h fallback', () => {
  assert.equal(
    cardDisplay.hourlyAllowsMultiUse({ card_type: 'hourly', total_hours: 10, allow_multi_use: true }),
    true
  )
  assert.equal(
    cardDisplay.hourlyAllowsMultiUse({ card_type: 'hourly', total_hours: 50, allow_multi_use: false }),
    false
  )
  // Legacy cards without allow_multi_use fall back to >=50h threshold
  assert.equal(
    cardDisplay.hourlyAllowsMultiUse({ card_type: 'hourly', total_hours: 4 }),
    false
  )
  assert.equal(
    cardDisplay.hourlyAllowsMultiUse({ card_type: 'hourly', total_hours: 50 }),
    true
  )
})

test('enrichPackage, filterPackages, and buildPackageDetail support hourly tiers and badges', () => {
  const raw = [
    {
      id: 101,
      package_id: 101,
      name: '4小时畅学卡',
      card_type: 'hourly',
      bill_type: 'hourly',
      price: 39,
      original_price: 60,
      quota_value: 4,
      hours: 4,
      valid_days: 90,
      allow_multi_use: false,
      badge: '体验推荐',
    },
    {
      id: 102,
      package_id: 102,
      name: '10小时分次卡',
      card_type: 'hourly',
      bill_type: 'hourly',
      price: 99,
      quota_value: 10,
      hours: 10,
      valid_days: 90,
      allow_multi_use: true,
      badge: '可分次',
    },
    {
      id: 103,
      package_id: 103,
      name: '30次畅学卡',
      card_type: 'session',
      bill_type: 'session',
      price: 998,
      quota_value: 30,
      session_count: 30,
      valid_days: 360,
    },
  ]

  const enriched = raw.map(cardDisplay.enrichPackage)
  assert.equal(enriched[0].tagText, '4小时 · 90天效期 · 一次性核销')
  assert.equal(enriched[0].originalPriceText, '60')
  assert.equal(enriched[0].badgeText, '体验推荐')
  assert.equal(enriched[0].unitPriceText, '约 ¥9.75/小时')
  assert.equal(enriched[0].quotaSummary, '4小时')
  assert.equal(enriched[0].modeSummary, '一次性核销')
  assert.equal(enriched[1].tagText, '10小时 · 90天效期 · 可分次')
  assert.equal(enriched[1].hourlyMultiUse, true)
  assert.equal(enriched[1].unitPriceText, '约 ¥9.9/小时')
  assert.equal(enriched[2].tagText, '含30次 · 360天效期')
  assert.equal(enriched[2].quotaSummary, '30次')

  const hourlyOnly = cardDisplay.filterPackages(enriched, 'hourly')
  assert.equal(hourlyOnly.length, 2)
  const sessionOnly = cardDisplay.filterPackages(enriched, 'session')
  assert.equal(sessionOnly.length, 1)

  const detail4 = cardDisplay.buildPackageDetail(enriched[0])
  assert.equal(detail4.package_id, 101)
  assert.equal(detail4.allow_multi_use, false)
  assert.equal(detail4.unitPriceText, '约 ¥9.75/小时')
  assert.equal(detail4.quotaSummary, '4小时')
  assert.equal(detail4.validSummary, '90天')
  assert.equal(detail4.modeSummary, '一次性核销')
  assert.ok(detail4.lines.some((l) => l.includes('一次性核销')))

  const detail10 = cardDisplay.buildPackageDetail(enriched[1])
  assert.equal(detail10.allow_multi_use, true)
  assert.ok(detail10.lines.some((l) => l.includes('多次预约')))
})

test('packages page sends package_id on purchase and passes hours only for one-time hourly card', async () => {
  const purchaseRequests = []
  const navUrls = []
  let mockPurchaseResp = null

  const def = loadPage(
    'pages/packages/index.js',
    {
      '../../utils/auth': { isLoggedIn: () => true, requireLogin: () => true, goLogin() {} },
      '../../utils/request': {
        request: async (opts) => {
          if (opts.url === '/card/purchase') {
            purchaseRequests.push(opts.data)
            return mockPurchaseResp
          }
          return {}
        },
        invalidateCache() {},
        formatRequestError: () => '',
      },
      '../../utils/routes': {
        bookingIndex: '/pages/booking/index',
        profileCards: '/packageProfile/pages/profile/cards',
        buildExchangeUrl: () => '/pages/exchange/index',
      },
      '../../utils/pay': {
        completeWechatPay: async () => {},
        ensureCardPurchasePaid: async () => mockPurchaseResp,
        isPayCancelled: () => false,
        isPayBanned: () => false,
      },
      '../../utils/tabbar': { handleTabScroll() {} },
      '../../utils/features': { syncTabBar() {} },
      '../../utils/share': { enableShareMenu() {}, shareAppMessage: () => ({}), shareTimeline: () => ({}) },
      '../../utils/subscribe': { requestCardExpireSubscribe: async () => {} },
      '../../utils/cardDisplay': cardDisplay,
    },
    {
      showModal: ({ success }) => success && success({ confirm: true }),
      navigateTo: ({ url }) => navUrls.push(url),
    }
  )

  const pkg4 = cardDisplay.enrichPackage({
    id: 201,
    package_id: 201,
    name: '4小时畅学卡',
    card_type: 'hourly',
    bill_type: 'hourly',
    price: 39,
    hours: 4,
    quota_value: 4,
    valid_days: 90,
    allow_multi_use: false,
  })
  const pkg10 = cardDisplay.enrichPackage({
    id: 202,
    package_id: 202,
    name: '10小时分次卡',
    card_type: 'hourly',
    bill_type: 'hourly',
    price: 99,
    hours: 10,
    quota_value: 10,
    valid_days: 90,
    allow_multi_use: true,
  })

  const page = pageInstance(def, {
    storeId: 1,
    stores: [{ id: 1, name: '长风店', benefits_isolated: 0 }],
    packages: [pkg4, pkg10],
    displayPackages: [pkg4, pkg10],
  })

  mockPurchaseResp = {
    order_no: 'CRD1',
    card_id: 11,
    card_name: '4小时畅学卡',
    card_type: 'hourly',
    hours: 4,
    allow_multi_use: false,
  }
  await page.doPurchase(pkg4, 'balance')
  assert.deepEqual({ ...purchaseRequests[0] }, {
    store_id: 1,
    package_id: 201,
    bill_type: 'hourly',
    pay_type: 'balance',
  })
  assert.equal(navUrls[0], '/pages/booking/index?storeId=1&billType=hourly&hours=4')

  mockPurchaseResp = {
    order_no: 'CRD2',
    card_id: 12,
    card_name: '10小时分次卡',
    card_type: 'hourly',
    hours: 10,
    allow_multi_use: true,
  }
  await page.doPurchase(pkg10, 'balance')
  assert.deepEqual({ ...purchaseRequests[1] }, {
    store_id: 1,
    package_id: 202,
    bill_type: 'hourly',
    pay_type: 'balance',
  })
  assert.equal(navUrls[1], '/pages/booking/index?storeId=1&billType=hourly')
})
