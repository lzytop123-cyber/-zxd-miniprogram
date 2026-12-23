const auth = require('../../../utils/auth')
const { request, invalidateCache, formatRequestError } = require('../../../utils/request')
const routes = require('../../../utils/routes')
const { seatDisplay } = require('../../../utils/seat-layout')

function parseDate(iso) {
  return new Date(String(iso).replace(' ', 'T'))
}

function formatRange(start, end) {
  const s = parseDate(start)
  const e = parseDate(end)
  const pad = (n) => (n < 10 ? '0' + n : '' + n)
  const fmtDate = (d) => `${d.getMonth() + 1}月${d.getDate()}日`
  const fmtTime = (d) => `${pad(d.getHours())}:${pad(d.getMinutes())}`
  if (fmtDate(s) === fmtDate(e)) {
    return `${fmtDate(s)} ${fmtTime(s)} - ${fmtTime(e)}`
  }
  return `${fmtDate(s)} ${fmtTime(s)} ~ ${fmtDate(e)} ${fmtTime(e)}`
}

function formatSeatNum(seatCode) {
  const display = seatDisplay({ seat_code: seatCode || '' })
  return display.mapLabel ? `${display.mapLabel}号` : (seatCode || '-')
}

function zoneTone(zoneName) {
  if (zoneName === '沉浸区') return 'immersion'
  if (zoneName === '标准区') return 'standard'
  return 'default'
}

function sourceTone(paySourceLabel) {
  const s = paySourceLabel || ''
  if (s.includes('美团') || s.includes('点评')) return 'meituan'
  if (s.includes('抖音')) return 'douyin'
  if (s.includes('微信')) return 'wechat'
  if (s.includes('余额')) return 'balance'
  if (s.includes('期限') || s.includes('发放') || s.includes('赠送')) return 'card'
  if (s === '待支付') return 'pending'
  return 'default'
}

function enrichOrder(item) {
  const tone =
    item.status === 1
      ? 'active'
      : item.status === 3
        ? 'muted'
        : item.status === 2
          ? 'done'
          : item.pay_status !== 1
            ? 'warn'
            : 'booked'
  const canOpen =
    item.pay_status === 1 && [0, 1].includes(item.status) && parseDate(item.end_time) > new Date()
  const canPay = item.pay_status !== 1 && item.status === 0 && parseDate(item.end_time) > new Date()
  const canCancelPaid =
    item.pay_status === 1 && item.status === 0 && parseDate(item.end_time) > new Date()
  const canChangeSeat = canOpen

  const display = seatDisplay({ seat_code: item.seat_code || '' })
  // 以平面图区名为准（标准区/沉浸区），避免库里残留 A区/C区
  const zoneName = display.zoneName || item.zone_name || ''
  const seatNum = formatSeatNum(item.seat_code)
  const seatLine = zoneName ? `${seatNum} · ${zoneName}` : seatNum

  const usageLabel = item.usage_label || item.bill_type_label || item.bill_type || '预约'
  const paySourceLabel = item.pay_source_label || (item.pay_status !== 1 ? '待支付' : '—')
  const priceText =
    item.final_price != null && Number(item.final_price) > 0
      ? `¥${item.final_price}`
      : '期限卡抵扣'

  return {
    ...item,
    timeRange: formatRange(item.start_time, item.end_time),
    seatNum,
    zoneName,
    seatLine,
    zoneTone: zoneTone(zoneName),
    usageLabel,
    paySourceLabel,
    sourceTone: sourceTone(paySourceLabel),
    priceText,
    statusLabel: item.status_label || '未知',
    statusHint: item.status_hint || '',
    statusTone: tone,
    canOpen,
    canPay,
    canCancelPaid,
    canChangeSeat,
  }
}

function safeEnrichOrder(item) {
  try {
    return enrichOrder(item)
  } catch (e) {
    console.warn('[orders] enrich failed', item && item.id, e)
    return {
      ...item,
      timeRange: item.start_time && item.end_time ? `${item.start_time} ~ ${item.end_time}` : '-',
      seatLine: item.seat_code || '-',
      usageLabel: item.bill_type || '预约',
      paySourceLabel: item.pay_status !== 1 ? '待支付' : '—',
      priceText: '—',
      statusLabel: item.status_label || '未知',
      statusHint: '',
      statusTone: 'default',
      canOpen: false,
      canPay: false,
      canChangeSeat: false,
    }
  }
}

const ORDER_TABS = [
  { key: 'all', label: '全部' },
  { key: 'active', label: '进行中' },
  { key: 'upcoming', label: '待入座' },
  { key: 'done', label: '已完成' },
]

function filterOrdersByTab(orders, tab) {
  const list = Array.isArray(orders) ? orders : []
  if (tab === 'active') return list.filter((o) => o.status === 1)
  if (tab === 'upcoming') return list.filter((o) => o.status === 0)
  if (tab === 'done') return list.filter((o) => o.status === 2 || o.status === 3)
  return list
}

Page({
  data: {
    tabs: ORDER_TABS,
    activeTab: 'all',
    orders: [],
    filteredOrders: [],
    pageLoading: true,
    loadError: '',
    needLogin: false,
  },

  onShow() {
    this.bootstrap()
  },

  onPullDownRefresh() {
    this.bootstrap({ fromPull: true }).finally(() => wx.stopPullDownRefresh())
  },

  goLogin() {
    auth.goLogin(routes.profileOrders)
  },

  async bootstrap(options = {}) {
    const { fromPull = false } = options
    if (!auth.isLoggedIn()) {
      this.setData({
        pageLoading: false,
        needLogin: true,
        loadError: '',
        orders: [],
      })
      return
    }
    if (!fromPull || !this.data.orders.length) {
      this.setData({ pageLoading: true, loadError: '', needLogin: false })
    }
    try {
      await auth.waitForLogin()
      await this.confirmPendingPayment()
      await this.loadOrders({ force: true })
    } catch (e) {
      this.setData({
        pageLoading: false,
        loadError: formatRequestError(e) || '加载失败，请下拉刷新',
      })
    }
  },

  switchTab(e) {
    const tab = e.currentTarget.dataset.key || 'all'
    if (tab === this.data.activeTab) return
    this.setData({
      activeTab: tab,
      filteredOrders: filterOrdersByTab(this.data.orders, tab),
    })
  },

  retryLoad() {
    return this.bootstrap()
  },

  // 支付页未等到到账确认的订单，进入列表时再核对一次
  confirmPendingPayment() {
    const id = Number(wx.getStorageSync('pay_confirming_id'))
    if (!id) return Promise.resolve()
    return request({ url: `/reservation/${id}/confirm-pay`, method: 'POST', silent: true })
      .then(() => {
        wx.removeStorageSync('pay_confirming_id')
        invalidateCache('/reservation/')
      })
      .catch((err) => {
        // 已有明确结果（座位冲突退款、订单不存在）时不再重复核对
        if (err && [404, 409].includes(err.statusCode)) wx.removeStorageSync('pay_confirming_id')
      })
  },

  loadOrders() {
    invalidateCache('/reservation/list')
    return request({ url: '/reservation/list', silent: true, force: true })
      .then((orders) => {
        const list = (Array.isArray(orders) ? orders : []).map(safeEnrichOrder)
        this.setData({
          orders: list,
          filteredOrders: filterOrdersByTab(list, this.data.activeTab),
          pageLoading: false,
          loadError: '',
          needLogin: false,
        })
      })
      .catch((err) => {
        const is401 = !!(err && err.statusCode === 401)
        this.setData({
          pageLoading: false,
          needLogin: is401,
          loadError: is401 ? '' : (formatRequestError(err) || '加载失败，请重试'),
        })
        return Promise.reject(err)
      })
  },

  goOpen(e) {
    const id = Number(e.currentTarget.dataset.id)
    if (id) {
      wx.setStorageSync('checkin_selected_id', id)
    }
    invalidateCache('/reservation/active/list')
    wx.switchTab({ url: '/pages/checkin/index' })
  },

  goChangeSeat(e) {
    const id = Number(e.currentTarget.dataset.id)
    if (!id) return
    wx.navigateTo({ url: `${routes.profileChangeSeat}?id=${id}` })
  },

  goPay(e) {
    const id = Number(e.currentTarget.dataset.id)
    const o = this.data.orders.find((x) => x.id === id)
    if (!o) return
    const price = o.original_price != null ? o.original_price : o.final_price
    const url =
      `${routes.bookingOrder}?storeId=${o.store_id}` +
      `&storeName=${encodeURIComponent(o.store_name || '')}` +
      `&start=${encodeURIComponent(o.start_time)}&end=${encodeURIComponent(o.end_time)}` +
      `&seatId=${o.seat_id}&price=${price}` +
      `&seatCode=${encodeURIComponent(o.seat_code || '')}&billType=${o.bill_type}` +
      `&reservationId=${o.id}&orderNo=${encodeURIComponent(o.order_no || '')}`
    wx.navigateTo({ url })
  },

  cancelOrder(e) {
    const id = Number(e.currentTarget.dataset.id)
    if (!id) return
    wx.showModal({
      title: '取消预约',
      content: '确定取消该待支付订单吗？',
      confirmColor: '#52B788',
      success: (res) => {
        if (!res.confirm) return
        request({ url: `/reservation/${id}/cancel`, method: 'POST' })
          .then(() => {
            invalidateCache('/reservation/active/list')
            invalidateCache('/user/coupons')
            wx.showToast({ title: '已取消', icon: 'success' })
            this.loadOrders({ force: true })
          })
          .catch(() => {})
      },
    })
  },

  cancelPaidOrder(e) {
    const id = Number(e.currentTarget.dataset.id)
    if (!id) return
    wx.showModal({
      title: '取消预约并退款',
      content: '确定取消该预约吗？已支付金额或期限卡次数/时长将原路退回。',
      confirmText: '确认取消',
      confirmColor: '#E07A5F',
      success: (res) => {
        if (!res.confirm) return
        wx.showLoading({ title: '处理中...' })
        request({ url: `/reservation/${id}/cancel`, method: 'POST' })
          .then((result) => {
            wx.hideLoading()
            invalidateCache('/reservation/active/list')
            invalidateCache('/user/wallet')
            invalidateCache('/user/cards')
            invalidateCache('/user/profile')
            invalidateCache('/user/coupons')
            const pending = !!(result && result.refund_pending)
            wx.showToast({
              title: pending ? '已取消，退款处理中' : '已取消并退回',
              icon: pending ? 'none' : 'success',
            })
            this.loadOrders({ force: true })
          })
          .catch(() => {
            wx.hideLoading()
            this.loadOrders({ force: true }).catch(() => {})
          })
      },
    })
  },
})
