/** 客户版开门：经门店网关远程开门，不需要蓝牙插件。由 scripts/build_client.mjs 放进客户小程序。 */

const { request, invalidateCache, formatRequestError } = require('./request')
const { getUserLocation, isLocationDenied } = require('./location')

const UNCONFIRMED = '网络不稳定，不确定门有没有打开。请先推一下门，没开再重试'

function confirmAtDoor(storeName) {
  return new Promise((resolve) => {
    wx.showModal({
      title: '到门口了吗？',
      content: `点“开门”后，${storeName || '门店'}的门会马上打开。请到门口再点。`,
      confirmText: '开门',
      cancelText: '还没到',
      confirmColor: '#2D6A4F',
      success: (res) => resolve(res.confirm),
      fail: () => resolve(false),
    })
  })
}

/** page 是入座页；沿用它的 data 字段。能不能开门以服务器判断为准。 */
async function openRemoteDoor(page) {
  const { reservation, canOpen } = page.data
  if (!reservation || !canOpen || page._opening) return
  page._opening = true
  page.setData({ opening: true, lastOpenError: '', blePermissionError: false })
  const fail = (text, needPermission = false) =>
    page.setData({ lastOpenError: text, blePermissionError: needPermission })
  try {
    if (!(await confirmAtDoor(reservation.store_name))) return

    wx.showLoading({ title: '正在确认位置…', mask: true })
    let place
    try {
      place = await getUserLocation()
    } catch (e) {
      const denied = await isLocationDenied()
      fail(denied
        ? '需要定位来确认你在门口。请允许使用位置信息后再开门'
        : '没有获取到位置。请打开手机定位，并允许微信使用位置信息后重试', denied)
      return
    }

    wx.showLoading({ title: '正在开门…', mask: true })
    await request({
      url: `/ble/unlock/${reservation.id}`,
      method: 'POST',
      data: { latitude: place.latitude, longitude: place.longitude, accuracy: place.accuracy },
      // 网关开门比普通请求慢
      timeout: 60000,
      silent: true,
    })
    wx.hideLoading()
    wx.showToast({ title: '门已开启', icon: 'success' })
    wx.vibrateShort()
    invalidateCache('/reservation/active/list')
    page.loadActive({ force: true })
  } catch (err) {
    // 有状态码说明服务器给了明确答复；没有则是断网或超时，门可能已经开了
    fail(err && (err.statusCode || err.code) ? formatRequestError(err) : UNCONFIRMED)
  } finally {
    wx.hideLoading()
    page._opening = false
    page.setData({ opening: false })
  }
}

module.exports = { openRemoteDoor }
