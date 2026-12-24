/**
 * 微信隐私接口（头像、相册、剪贴板等）失败时的统一归类与提示。
 *
 * - refused：用户没有同意《用户隐私保护指引》。微信规定拒绝后 10 秒内再次调用会直接失败、不再弹窗。
 * - undeclared：公众平台的《用户隐私保护指引》里没有声明这一项，代码无法绕过，只能去后台补充。
 * - denied：手机系统或小程序设置里关掉了权限。
 */
const UNDECLARED_CODES = [112, 1025, 1026]

function errorText(err) {
  return String((err && (err.errMsg || err.message)) || '')
}

function errorCode(err) {
  if (!err) return 0
  return Number(err.errno || err.errCode || 0) || 0
}

function classifyPrivacyError(err) {
  const msg = errorText(err).toLowerCase()
  const code = errorCode(err)
  if (UNDECLARED_CODES.includes(code) || /not declared in the privacy|privacy api banned/.test(msg)) {
    return 'undeclared'
  }
  if (code === 104 || msg.includes('privacy')) return 'refused'
  if (msg.includes('cancel')) return 'cancel'
  if (/auth|deny|denied|permission/.test(msg)) return 'denied'
  return 'other'
}

function openPermissionSetting() {
  // 相册、相机是手机系统给微信的权限，优先打开系统里的微信授权页
  if (typeof wx.openAppAuthorizeSetting === 'function') {
    wx.openAppAuthorizeSetting({ fail: () => wx.openSetting({}) })
    return
  }
  wx.openSetting({})
}

/**
 * 提示失败原因。用户自己取消时不提示。
 * @param {object} err wx 接口 fail 回调的参数
 * @param {string} action 正在做的事，如「更换头像」
 * @param {{ onSetting?: Function }} options onSetting：点「去设置」时的动作，默认打开系统授权页
 * @returns {string} 失败类型
 */
function showPrivacyError(err, action, options = {}) {
  const type = classifyPrivacyError(err)
  if (type === 'cancel') return type
  console.warn(`[privacy] ${action} 失败`, type, err)

  if (type === 'refused') {
    wx.showModal({
      title: '需要你的同意',
      content: `同意《用户隐私保护指引》后才能${action}。请约 10 秒后再点一次，并在弹窗中选择「同意」。`,
      showCancel: false,
      confirmText: '知道了',
      confirmColor: '#2D6A4F',
    })
  } else if (type === 'undeclared') {
    wx.showModal({
      title: `暂时无法${action}`,
      content: `请联系店长处理，其他功能不受影响。（错误码 ${errorCode(err) || 112}）`,
      showCancel: false,
      confirmText: '知道了',
      confirmColor: '#2D6A4F',
    })
  } else if (type === 'denied') {
    wx.showModal({
      title: '需要开启权限',
      content: `请在设置中允许相关权限，再回来${action}。`,
      confirmText: '去设置',
      confirmColor: '#2D6A4F',
      success: (res) => {
        if (res.confirm) (options.onSetting || openPermissionSetting)()
      },
    })
  } else {
    // 带上微信的原始报错，用户或审核人员截图后就能直接看出原因
    wx.showModal({
      title: `${action}失败`,
      content: `请重试。如果仍不行，请截图发给店长。（${errorText(err) || '微信没有返回原因'}）`,
      showCancel: false,
      confirmText: '知道了',
      confirmColor: '#2D6A4F',
    })
  }
  return type
}

function copyText(text, successTitle = '已复制') {
  wx.setClipboardData({
    data: String(text),
    success: () => wx.showToast({ title: successTitle, icon: 'success' }),
    fail: (err) => showPrivacyError(err, '复制'),
  })
}

module.exports = { classifyPrivacyError, showPrivacyError, copyText }
