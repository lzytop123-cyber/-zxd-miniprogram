/** 登录页与编辑资料页共用：微信头像选择失败后的处理，以及从相册选头像 */
const { classifyPrivacyError, showPrivacyError } = require('../../utils/privacy')

function canUseChooseAvatar() {
  return typeof wx.canIUse === 'function' ? wx.canIUse('button.open-type.chooseAvatar') : true
}

function chooseFromAlbum() {
  return new Promise((resolve, reject) => {
    const options = { count: 1, sizeType: ['compressed'], sourceType: ['album', 'camera'], fail: reject }
    if (typeof wx.chooseMedia === 'function') {
      wx.chooseMedia({
        ...options,
        mediaType: ['image'],
        success: (res) => resolve(res?.tempFiles?.[0]?.tempFilePath || ''),
      })
      return
    }
    wx.chooseImage({ ...options, success: (res) => resolve(res?.tempFilePaths?.[0] || '') })
  })
}

/** 后端只收 1MB 以内的头像，相册原图可能超过；压缩失败时仍用原图 */
function shrinkImage(filePath) {
  if (!filePath || typeof wx.compressImage !== 'function') return Promise.resolve(filePath)
  return new Promise((resolve) => {
    wx.compressImage({
      src: filePath,
      quality: 80,
      compressedWidth: 512,
      success: (res) => resolve(res?.tempFilePath || filePath),
      fail: () => resolve(filePath),
    })
  })
}

/** 从相册选头像。取消或失败时返回空串，失败原因已提示给用户 */
async function pickAvatarFromAlbum() {
  try {
    return await shrinkImage(await chooseFromAlbum())
  } catch (err) {
    showPrivacyError(err, '更换头像')
    return ''
  }
}

/**
 * 微信头像选择失败后怎么办。
 * @returns {boolean} true 表示应改用相册；false 表示用户取消，或没有同意隐私指引（已提示，此时相册也打不开）
 */
function shouldUseAlbum(err) {
  const type = classifyPrivacyError(err)
  if (type === 'cancel') return false
  if (type === 'refused') {
    showPrivacyError(err, '更换头像')
    return false
  }
  return true
}

module.exports = { canUseChooseAvatar, pickAvatarFromAlbum, shouldUseAlbum }
