const auth = require('../../utils/auth')
const { request, invalidateCache, formatRequestError } = require('../../utils/request')
const routes = require('../../utils/routes')
const { completeWechatPay, ensureCardPurchasePaid, isPayCancelled, isPayBanned, formatWechatPayFailContent } = require('../../utils/pay')
const { handleTabScroll } = require('../../utils/tabbar')
const { syncTabBar } = require('../../utils/features')
const { enableShareMenu, shareAppMessage, shareTimeline } = require('../../utils/share')
const { requestCardExpireSubscribe } = require('../../utils/subscribe')
const {
  PKG_CATEGORY_TABS,
  enrichPackage,
  filterPackages,
  buildPackageDetail,
} = require('../../utils/cardDisplay')

Page({
  data: {
    loggedIn: false,
    stores: [],
    storeId: null,
    storeName: '',
    packages: [],
    displayPackages: [],
    categoryTabs: PKG_CATEGORY_TABS,
    activeCategory: 'all',
    loading: false,
    loadError: '',
    buying: false,
    detailVisible: false,
    detail: null,
    canUseBalance: true,
    buyLoaded: false,
  },

  onShareAppMessage() {
    return shareAppMessage({ title: '知行岛自习空间 · 套餐选购' })
  },

  onShareTimeline() {
    return shareTimeline({ title: '知行岛自习空间 · 套餐选购' })
  },

  onShow() {
    enableShareMenu()
    syncTabBar(this, '/pages/packages/index')
    this._tabbarLastTop = 0
    this.setData({ loggedIn: auth.isLoggedIn() })
    this.refreshPage({ silent: true })
  },

  onPageScroll(e) {
    handleTabScroll(this, e.scrollTop)
  },

  onPullDownRefresh() {
    this.refreshPage({ force: true }).finally(() => wx.stopPullDownRefresh())
  },

  refreshPage(options = {}) {
    const { force = false, silent = false } = options
    return this.ensureBuyLoaded({ force, silent })
  },

  ensureBuyLoaded(options = {}) {
    const { force = false, silent = false } = options
    if (!force && this.data.buyLoaded && this.data.stores.length) {
      if (this.data.storeId) {
        return this.loadPackages(this.data.storeId, { silent: true })
      }
      return Promise.resolve()
    }
    return this.loadStores({ force, silent })
  },

  loadStores(options = {}) {
    const { force = false, silent = false } = options
    const hasStores = this.data.stores.length > 0
    this.setData({ loadError: '' })
    return request({ url: '/store/list', silent: true, force })
      .then((stores) => {
        const list = stores || []
        let savedStoreId = null
        try {
          const v = wx.getStorageSync('lastSelectedStoreId')
          if (v) savedStoreId = Number(v) || null
        } catch (_) {}
        const storeId = this.data.storeId || savedStoreId || list[0]?.id || null
        const store = list.find((s) => Number(s.id) === Number(storeId)) || list[0]
        this.setData({
          stores: list,
          storeId: store?.id || null,
          storeName: store?.name || '',
          canUseBalance: !(store && store.benefits_isolated),
          buyLoaded: true,
        })
        if (store?.id) return this.loadPackages(store.id, { force, silent: silent || hasStores })
      })
      .catch(() => {
        this.setData({
          buyLoaded: true,
          loading: false,
          loadError: '门店加载失败，请检查网络后重试',
        })
        if (!hasStores) wx.showToast({ title: '加载门店失败', icon: 'none' })
      })
  },

  onStoreChange(e) {
    const idx = Number(e.detail.value)
    const store = this.data.stores[idx]
    if (!store) return
    try {
      wx.setStorageSync('lastSelectedStoreId', store.id)
    } catch (_) {}
    this.setData({
      storeId: store.id,
      storeName: store.name,
      canUseBalance: !store.benefits_isolated,
      activeCategory: 'all',
      packages: [],
      displayPackages: [],
      loadError: '',
    })
    return this.loadPackages(store.id, { force: true })
  },

  loadPackages(storeId, options = {}) {
    const { force = false, silent = false } = options
    const requestId = (this._packageRequestId || 0) + 1
    this._packageRequestId = requestId
    const hasPackages = this.data.packages.length > 0 && this.data.storeId === storeId
    if (!hasPackages || force) {
      if (!silent || !hasPackages) {
        this.setData({ loading: !hasPackages, packages: hasPackages ? this.data.packages : [], displayPackages: hasPackages ? this.data.displayPackages : [] })
      }
    }
    this.setData({ loadError: '' })
    return request({ url: `/card/packages?store_id=${storeId}`, silent: true, force })
      .then((data) => {
        if (requestId !== this._packageRequestId || this.data.storeId !== storeId) return
        const packages = (data.items || []).map(enrichPackage)
        this.setData({
          packages,
          displayPackages: filterPackages(packages, this.data.activeCategory),
          storeName: data.store_name || this.data.storeName,
          loading: false,
          loadError: '',
        })
      })
      .catch(() => {
        if (requestId !== this._packageRequestId || this.data.storeId !== storeId) return
        this.setData({
          loading: false,
          packages: [],
          displayPackages: [],
          loadError: '套餐加载失败，请检查网络后重试',
        })
        if (!hasPackages) wx.showToast({ title: '加载套餐失败', icon: 'none' })
      })
  },

  retryPackages() {
    if (!this.data.storeId) return this.loadStores({ force: true })
    return this.loadPackages(this.data.storeId, { force: true })
  },

  switchCategory(e) {
    const key = e.currentTarget.dataset.key
    if (key === this.data.activeCategory) return
    this.setData({
      activeCategory: key,
      displayPackages: filterPackages(this.data.packages, key),
    })
  },

  showPackageDetail(e) {
    const idx = Number(e.currentTarget.dataset.index)
    const pkg = this.data.displayPackages[idx]
    if (!pkg) return
    const store = (this.data.stores || []).find((s) => Number(s.id) === Number(this.data.storeId))
    this.setData({
      detailVisible: true,
      detail: buildPackageDetail(pkg),
      canUseBalance: !(store && store.benefits_isolated),
    })
  },

  closeDetail() {
    this.setData({ detailVisible: false, detail: null })
  },

  noop() {},

  goExchange() {
    wx.navigateTo({
      url: routes.buildExchangeUrl({ storeId: this.data.storeId }),
    })
  },

  goLogin() {
    auth.goLogin('/pages/packages/index')
  },

  _findPackageById(id) {
    if (id == null || id === '') return null
    const numId = Number(id)
    return (
      (this.data.packages || []).find((p) => Number(p.id) === numId) ||
      (this.data.displayPackages || []).find((p) => Number(p.id) === numId) ||
      null
    )
  },

  buy(e) {
    const pkgId = e?.currentTarget?.dataset?.id
    const billType = e?.currentTarget?.dataset?.type || this.data.detail?.bill_type
    const pkg = this._findPackageById(pkgId) || (this.data.detail?.id ? this.data.detail : null)
    const target = pkg || (billType ? { bill_type: billType } : null)
    if (!target) return
    if (!auth.requireLogin('/pages/packages/index')) return
    const store = (this.data.stores || []).find((s) => s.id === this.data.storeId)
    if (store && store.benefits_isolated) {
      this.doPurchase(target, 'wechat')
      return
    }
    wx.showActionSheet({
      itemList: ['微信支付', '余额支付'],
      success: (res) => {
        const payType = res.tapIndex === 1 ? 'balance' : 'wechat'
        this.doPurchase(target, payType)
      },
    })
  },

  buyFromDetail(e) {
    const detail = this.data.detail
    const payType = e?.currentTarget?.dataset?.pay || 'wechat'
    if (!detail || (!detail.id && !detail.bill_type)) return
    const store = (this.data.stores || []).find((s) => Number(s.id) === Number(this.data.storeId))
    if (payType === 'balance' && (store?.benefits_isolated || !this.data.canUseBalance)) {
      wx.showToast({ title: '该门店暂不支持余额支付', icon: 'none' })
      return
    }
    if (!auth.requireLogin('/pages/packages/index')) return
    this.closeDetail()
    this.doPurchase(detail, payType)
  },

  async doPurchase(pkgOrBillType, payType = 'wechat') {
    const { storeId, buying } = this.data
    const pkg = typeof pkgOrBillType === 'string'
      ? { bill_type: pkgOrBillType }
      : (pkgOrBillType || {})
    const packageId = pkg.package_id || pkg.id || null
    const billType = pkg.card_type || pkg.bill_type || null
    if (buying || !storeId || (!packageId && !billType)) return

    this.setData({ buying: true })
    wx.showLoading({ title: '提交订单...' })
    try {
      const payload = { store_id: storeId, pay_type: payType }
      if (packageId) payload.package_id = Number(packageId)
      if (billType) payload.bill_type = billType
      const res = await request({
        url: '/card/purchase',
        method: 'POST',
        data: payload,
      })

      let confirmed = res
      if (payType === 'wechat') {
        const wp = res.wechat_pay
        await completeWechatPay(
          wp,
          () => request({ url: `/card/purchase/${res.order_no}/mock`, method: 'POST' }),
          {
            orderType: 'card_purchase',
            orderNo: res.order_no,
            storeId,
            amount: res.amount != null ? res.amount : pkg.price,
          }
        )
        confirmed = await ensureCardPurchasePaid(res.order_no, wp)
      } else {
        invalidateCache('/user/wallet')
        invalidateCache('/user/profile')
      }

      wx.hideLoading()
      invalidateCache('/user/cards')
      await requestCardExpireSubscribe({ force: true })
      const cardName = (confirmed && confirmed.card_name) || res.card_name || res.label || pkg.label || pkg.title || '期限卡'
      const finalType = (confirmed && confirmed.card_type) || res.card_type || billType || 'hourly'
      const finalHours = Number((confirmed && confirmed.hours) ?? res.hours ?? pkg.hours ?? 0)
      const isMultiUse = Boolean(
        (confirmed && confirmed.allow_multi_use != null ? confirmed.allow_multi_use : null) ??
        (res.allow_multi_use != null ? res.allow_multi_use : null) ??
        pkg.allow_multi_use ??
        pkg.hourlyMultiUse
      )
      wx.showModal({
        title: '购买成功',
        content: `已购买：${cardName}`,
        confirmText: '去选座预约',
        cancelText: '查看卡包',
        confirmColor: '#2D6A4F',
        success: (r) => {
          if (r.confirm) {
            const targetBill = finalType === 'night_monthly' ? 'night' : finalType
            const hoursParam =
              targetBill === 'hourly' &&
              !isMultiUse &&
              Number.isFinite(finalHours) &&
              finalHours >= 1 &&
              finalHours <= 12
                ? `&hours=${Math.floor(finalHours)}`
                : ''
            wx.navigateTo({ url: `${routes.bookingIndex}?storeId=${storeId}&billType=${targetBill}${hoursParam}` })
          } else {
            wx.navigateTo({ url: routes.profileCards })
          }
        },
      })
    } catch (err) {
      wx.hideLoading()
      if (isPayCancelled(err)) {
        wx.showToast({ title: '已取消支付', icon: 'none' })
        return
      }
      if (isPayBanned(err)) {
        wx.showModal({
          title: '微信支付暂不可用',
          content: typeof formatWechatPayFailContent === 'function'
            ? formatWechatPayFailContent(err, '改用「团购券兑换」领取套餐卡')
            : String((err && (err.errMsg || err.message)) || '微信支付未能发起'),
          confirmText: '去兑换',
          cancelText: '知道了',
          success: (r) => {
            if (r.confirm) this.goExchange()
          },
        })
        return
      }
      wx.showToast({ title: formatRequestError(err) || '购买失败', icon: 'none' })
    } finally {
      this.setData({ buying: false })
    }
  },
})
