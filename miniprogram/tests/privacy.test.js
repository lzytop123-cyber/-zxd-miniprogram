const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const test = require('node:test')
const vm = require('node:vm')

const ROOT = path.resolve(__dirname, '..')
const REFUSED = { errMsg: 'chooseMedia:fail privacy permission is not authorized', errno: 104 }
const UNDECLARED = { errMsg: 'chooseMedia:fail api scope is not declared in the privacy agreement', errno: 112 }

function createWx(overrides = {}) {
  const calls = { modals: [], toasts: [], album: 0 }
  return {
    calls,
    canIUse: () => true,
    showModal(options) { calls.modals.push(options) },
    showToast(options) { calls.toasts.push(options) },
    showLoading() {},
    hideLoading() {},
    compressImage(options) { options.success({ tempFilePath: 'wxfile://small.jpg' }) },
    ...overrides,
  }
}

/** 按真实相对路径加载 utils，页面依赖的登录、请求等用替身 */
function load(relativePath, wx, stubs = {}) {
  const filename = path.join(ROOT, relativePath)
  let page
  const module = { exports: {} }
  const context = {
    module,
    exports: module.exports,
    Page(value) { page = value },
    require(id) {
      if (id in stubs) return stubs[id]
      const target = path.relative(ROOT, path.resolve(path.dirname(filename), id))
      return load(`${target}.js`, wx, stubs)
    },
    wx,
    console: { ...console, warn() {} },
    Promise,
    setTimeout,
  }
  vm.runInNewContext(fs.readFileSync(filename, 'utf8'), context, { filename })
  return page || module.exports
}

function avatarPage(name, wx) {
  const uploads = []
  const stubs = {
    '../../../utils/auth': {
      uploadAvatar: async (file) => { uploads.push(file); return { id: 1 } },
      syncAppUser() {},
    },
    '../../../utils/request': {},
    '../../../utils/user': { normalizeUser: async (user) => user, pickAvatarDisplay: () => '' },
    '../../../utils/routes': {},
    '../../../utils/share': {},
  }
  const definition = load(`packageProfile/pages/profile/${name}.js`, wx, stubs)
  const page = { ...definition, data: { ...definition.data }, setData(patch) { Object.assign(this.data, patch) } }
  return { page, uploads }
}

test('隐私报错按原因归类', () => {
  const { classifyPrivacyError } = load('utils/privacy.js', createWx())
  assert.equal(classifyPrivacyError(UNDECLARED), 'undeclared')
  assert.equal(classifyPrivacyError({ errMsg: 'chooseAvatar:fail appid privacy api banned' }), 'undeclared')
  assert.equal(classifyPrivacyError(REFUSED), 'refused')
  assert.equal(classifyPrivacyError({ errMsg: 'chooseMedia:fail cancel' }), 'cancel')
  assert.equal(classifyPrivacyError({ errMsg: 'saveImageToPhotosAlbum:fail auth deny' }), 'denied')
  assert.equal(classifyPrivacyError({ errMsg: 'chooseMedia:fail system permission denied' }), 'denied')
  assert.equal(classifyPrivacyError(undefined), 'other')
})

for (const name of ['edit', 'login']) {
  test(`${name}：拒绝隐私授权后提示重试，不再去开相册，并保留微信头像入口`, async () => {
    const wx = createWx({ chooseMedia() { wx.calls.album += 1 } })
    const { page } = avatarPage(name, wx)
    await page.onChooseAvatarError({ detail: { ...REFUSED, errMsg: 'chooseAvatar:fail privacy permission is not authorized' } })
    assert.equal(wx.calls.album, 0)
    assert.equal(wx.calls.modals.length, 1)
    assert.match(wx.calls.modals[0].content, /同意/)
    assert.equal(page.data.canUseChooseAvatar, true)
  })

  test(`${name}：微信头像不可用时改从相册选，压缩后上传`, async () => {
    const wx = createWx({
      chooseMedia(options) { options.success({ tempFiles: [{ tempFilePath: 'wxfile://big.jpg' }] }) },
    })
    const { page, uploads } = avatarPage(name, wx)
    await page.onChooseAvatarError({ detail: UNDECLARED })
    assert.deepEqual(uploads, ['wxfile://small.jpg'])
    assert.equal(wx.calls.modals.length, 0)
  })

  test(`${name}：相册也未声明时弹窗带错误码`, async () => {
    const wx = createWx({ chooseMedia(options) { options.fail(UNDECLARED) } })
    const { page, uploads } = avatarPage(name, wx)
    await page.onChooseAvatarError({ detail: UNDECLARED })
    assert.equal(uploads.length, 0)
    assert.match(wx.calls.modals[0].content, /112/)
  })

  test(`${name}：用户取消时不打扰`, async () => {
    const wx = createWx({ chooseMedia() { wx.calls.album += 1 } })
    const { page } = avatarPage(name, wx)
    await page.onChooseAvatarError({ detail: { errMsg: 'chooseAvatar:fail cancel' } })
    assert.deepEqual(wx.calls, { modals: [], toasts: [], album: 0 })
  })
}

test('复制失败时给出提示，不再毫无反应', () => {
  const wx = createWx({ setClipboardData(options) { options.fail(UNDECLARED) } })
  load('utils/privacy.js', wx).copyText('ABC')
  assert.equal(wx.calls.modals.length, 1)
})

test('手机系统没给相册权限时，引导去系统授权页', async () => {
  let opened = 0
  const wx = createWx({
    chooseMedia(options) { options.fail({ errMsg: 'chooseMedia:fail:system permission denied' }) },
    openAppAuthorizeSetting() { opened += 1 },
  })
  const { page } = avatarPage('edit', wx)
  await page.chooseAvatarFromAlbum()
  assert.equal(wx.calls.modals[0].confirmText, '去设置')
  wx.calls.modals[0].success({ confirm: true })
  assert.equal(opened, 1)
})

test('原因不明时弹窗带上微信的原始报错', async () => {
  const wx = createWx({ chooseMedia(options) { options.fail({ errMsg: 'chooseMedia:fail internal error' }) } })
  const { page } = avatarPage('edit', wx)
  await page.chooseAvatarFromAlbum()
  assert.match(wx.calls.modals[0].content, /internal error/)
})
