const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const test = require('node:test')
const vm = require('node:vm')

const ROOT = path.resolve(__dirname, '..')

function loadPage(relativePath, stubs, wx = {}) {
  let definition
  const filename = path.join(ROOT, relativePath)
  const context = {
    Page(value) { definition = value },
    require(id) {
      if (!(id in stubs)) throw new Error(`Missing test stub: ${id}`)
      return stubs[id]
    },
    wx,
    console,
    Date,
    Promise,
    Set,
    clearInterval,
    clearTimeout,
    decodeURIComponent,
    encodeURIComponent,
    setInterval,
    setTimeout,
  }
  vm.runInNewContext(fs.readFileSync(filename, 'utf8'), context, { filename })
  return definition
}

function pageInstance(definition, data = {}) {
  return {
    ...definition,
    data: { ...definition.data, ...data },
    setData(patch, callback) {
      Object.assign(this.data, patch)
      if (callback) callback()
    },
  }
}

const pad = (n) => (n < 10 ? '0' + n : '' + n)

function bookingStubs(nowClock = '14:00') {
  return {
    '../../utils/request': { request: async () => ({}), formatRequestError: (e) => e.message },
    '../../utils/auth': { isLoggedIn: () => true, goLogin() {} },
    '../../utils/routes': { bookingIndex: '/pages/booking/index' },
    '../../utils/seat-layout': { getLayout: () => ({ planSeatCount: 27, applySeats: (s) => s }) },
    '../../utils/seat-map-image': {
      buildImageMarkers: () => [],
      seatDisplayImage: () => ({ mapLabel: '', zoneName: '', seatCode: '' }),
    },
    '../../config': { resolveStaticUrl: (u) => u },
    './utils/debounce': { debounce: (fn) => fn },
    '../../utils/cardDisplay': {
      dailyPassDays: () => 1, isOfficeNightMonthlyCard: () => false, isCardUsable: () => false,
      cardValidUntil: () => '', officeNightPassDays: () => 30, monthlyPassDays: () => 30,
      weeklyPassDays: () => 7, quarterlyPassDays: () => 90, periodPassSpan: () => 1,
      formatPassDurationLabel: () => '', periodPassRuleText: () => '', formatCard: (x) => x,
      cardValidityHint: () => '', OFFICE_NIGHT_USAGE_RULE: '', OFFICE_NIGHT_BOOKING_HINT: '',
    },
    '../../utils/storeHours': {
      STORE_HOURS_LABEL: '7:30-23:30',
      defaultHourlyStartClock: () => nowClock,
      validateStoreTimeRange: () => '',
      clampHourlyClocks: (d, s, e) => ({ startClock: s, endClock: e }),
      STORE_OPEN: { start: '07:30', end: '23:30' },
      compareClock: (a, b) => {
        const [ah, am] = a.split(':').map(Number)
        const [bh, bm] = b.split(':').map(Number)
        return ah * 60 + am - (bh * 60 + bm)
      },
      storeRangeDateTimes: () => ({}),
      nightRangeDateTimes: () => ({}),
      clockRangeDateTimes: () => ({}),
      defaultDailyClocks: () => ({ startClock: nowClock, endClock: '23:30' }),
    },
    './utils/datetime': {
      formatLocalDateTime: () => '',
      todayStr: () => '2026-12-04',
      addDays: (x) => x,
      combineDateTime: (d, c) => `${d}T${c}:00`,
      nowTimeStr: () => nowClock,
      pad,
    },
  }
}

test('booking page initializes with 3 hours when navigated with hours=3', () => {
  const def = loadPage('pages/booking/index.js', bookingStubs('14:00'), {
    getStorageSync: () => false,
    showToast() {},
  })
  const page = pageInstance(def)
  page._loadSeatMap = () => Promise.resolve()
  page._fetchPricing = () => Promise.resolve()
  page.loadUserCards = () => Promise.resolve()
  page.refreshPreview = () => {}

  page.onLoad({ storeId: '2', billType: 'hourly', hours: '3' })

  assert.equal(page.data.startClock, '14:00')
  assert.equal(page.data.endClock, '17:00')
  assert.equal(page.data.hours, 3)
  assert.equal(page.data.quickHours, 3)
})

test('booking setHours clamps late-night endClock to store close instead of wrapping past midnight', () => {
  const toasts = []
  const def = loadPage('pages/booking/index.js', bookingStubs('22:00'), {
    getStorageSync: () => false,
    showToast: (opts) => toasts.push(opts.title),
  })
  const page = pageInstance(def, {
    billType: 'hourly',
    startDate: '2026-12-04',
    startClock: '22:00',
  })
  page.refreshPreview = () => {}

  page.setHours({ currentTarget: { dataset: { h: '3' } } })

  assert.equal(page.data.endClock, '23:30')
  assert.equal(page.data.quickHours, null)
  assert.match(toasts[0], /23:30/)
})

test('exchange goBookAfterSuccess passes hours=3 for 3-hour card and omits hours for 50-hour card', async () => {
  const navUrls = []
  let mockResult = {
    card_type: 'hourly',
    card_name: '「全区域通坐」三小时卡',
    remaining_hours: 3,
    total_hours: 3,
  }
  const def = loadPage(
    'pages/exchange/index.js',
    {
      '../../utils/request': {
        request: async () => mockResult,
        invalidateCache() {},
      },
      '../../utils/auth': { isLoggedIn: () => true, requireLogin() {} },
      '../../utils/routes': {
        bookingIndex: '/pages/booking/index',
        profileCards: '/packageProfile/pages/profile/cards',
        exchangeRecords: '/pages/exchange/records',
        buildExchangeUrl: () => '/pages/exchange/index',
      },
      '../../utils/privacy': { showPrivacyError() {} },
      './utils/storePick': { pickExchangeStore: () => ({}) },
    },
    {
      showModal: ({ success }) => success({ confirm: true }),
      showToast() {},
      vibrateShort() {},
      navigateTo: ({ url }) => navUrls.push(url),
    }
  )

  const page3h = pageInstance(def, {
    platform: 'meituan',
    platformLabel: '美团',
    storeId: 2,
    storeName: '知行岛自习室（理工大店）',
    storePicked: true,
    code: '0104106504832',
  })
  await page3h.submit()
  assert.equal(page3h.data.lastRedeemedHours, 3)
  page3h.goBookAfterSuccess()
  assert.equal(navUrls[0], '/pages/booking/index?storeId=2&billType=hourly&hours=3')

  mockResult = {
    card_type: 'hourly',
    card_name: '「可分次·十次通用库」50小时',
    remaining_hours: 50,
    total_hours: 50,
  }
  const page50h = pageInstance(def, {
    platform: 'meituan',
    platformLabel: '美团',
    storeId: 2,
    storeName: '知行岛自习室（理工大店）',
    storePicked: true,
    code: '0104106504899',
  })
  await page50h.submit()
  assert.equal(page50h.data.lastRedeemedHours, null)
  page50h.goBookAfterSuccess()
  assert.equal(navUrls[1], '/pages/booking/index?storeId=2&billType=hourly')
})

test('cards goBookCard passes hours=3 for 3-hour card and omits hours for 50-hour multi-use card', () => {
  const navUrls = []
  const def = loadPage(
    'packageProfile/pages/profile/cards.js',
    {
      '../../../utils/auth': { requireLogin: () => true },
      '../../../utils/request': { request: async () => [], invalidateCache() {}, formatRequestError: () => '' },
      '../../../utils/routes': { bookingIndex: '/pages/booking/index', storeSelect: '/pages/store/select' },
      '../../../utils/cardDisplay': { formatCard: (x) => x, isCardUsable: () => true },
    },
    {
      navigateTo: ({ url }) => navUrls.push(url),
    }
  )
  const page = pageInstance(def, {
    cards: [
      { id: 1, store_id: 2, card_type: 'hourly', remaining_hours: 3, total_hours: 3, hourlyMultiUse: false },
      { id: 2, store_id: 2, card_type: 'hourly', remaining_hours: 50, total_hours: 50, hourlyMultiUse: true },
    ],
  })

  page.goBookCard({ currentTarget: { dataset: { index: 0 } } })
  page.goBookCard({ currentTarget: { dataset: { index: 1 } } })

  assert.equal(navUrls[0], '/pages/booking/index?storeId=2&billType=hourly&hours=3')
  assert.equal(navUrls[1], '/pages/booking/index?storeId=2&billType=hourly')
})
