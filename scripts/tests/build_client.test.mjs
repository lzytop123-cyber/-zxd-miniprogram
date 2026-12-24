import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import vm from 'node:vm'
import { fileURLToPath } from 'node:url'
import { buildMiniprogram, buildServer, loadClient } from '../build_client.mjs'

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..')
const example = path.join(ROOT, 'clients/example.json')
const temp = () => fs.mkdtempSync(path.join(os.tmpdir(), 'client-'))

function withConfig(changes) {
  const file = path.join(temp(), 'c.json')
  fs.writeFileSync(file, JSON.stringify({ ...JSON.parse(fs.readFileSync(example, 'utf8')), ...changes }))
  return file
}

test('客户小程序用自己的 AppID、域名和店名，不带知行岛的分享图', () => {
  const out = temp()
  const c = loadClient(example)
  buildMiniprogram(c, out) // 里面有任何知行岛残留都会抛错
  const read = (f) => fs.readFileSync(path.join(out, f), 'utf8')
  assert.equal(JSON.parse(read('project.config.json')).appid, c.appId)
  assert.equal(JSON.parse(read('app.json')).window.navigationBarTitleText, c.fullName)
  assert.match(read('config.js'), /https:\/\/chenguang\.example\.com\/api/)
  assert.match(read('utils/agreements.js'), /某某区晨光自习室（个体工商户）/)
  assert.ok(!fs.existsSync(path.join(out, 'assets/share-cover.jpg')))
})

test('网关开门去掉插件和蓝牙，蓝牙开门保留插件', () => {
  for (const door of ['gateway', 'bluetooth']) {
    const out = temp()
    buildMiniprogram(loadClient(withConfig({ door })), out)
    const read = (f) => fs.readFileSync(path.join(out, f), 'utf8')
    const app = JSON.parse(read('app.json'))
    const bluetooth = door === 'bluetooth'
    assert.equal('plugins' in app, bluetooth)
    assert.equal('scope.bluetooth' in app.permission, bluetooth)
    assert.equal(read('pages/checkin/index.js').includes('requirePlugin('), bluetooth)
    assert.equal(read('utils/agreements.js').includes('蓝牙'), bluetooth)
    assert.equal(fs.existsSync(path.join(out, 'utils/remoteDoor.js')), !bluetooth)
  }
})

/** 在模拟的微信环境里加载打包后的客户入座页，点开门。 */
async function tapOpen({ confirm = true, location = { latitude: 1, longitude: 2, accuracy: 30 }, denied = false, reply } = {}) {
  const out = temp()
  buildMiniprogram(loadClient(example), out)
  const calls = []
  const toasts = []
  let page
  const wx = {
    showModal: (o) => o.success({ confirm }),
    getLocation: (o) => (location ? o.success(location) : o.fail({ errMsg: 'getLocation:fail' })),
    getSetting: (o) => o.success({ authSetting: { 'scope.userLocation': denied ? false : undefined } }),
    showToast: (o) => toasts.push(o.title),
    request: (o) => { calls.push(o); reply(o) },
    getStorageSync: () => '', setStorageSync() {}, removeStorageSync() {},
    showLoading() {}, hideLoading() {}, vibrateShort() {}, showShareMenu() {},
    getAccountInfoSync: () => ({ miniProgram: { envVersion: 'release', appId: 'x' } }),
    getSystemInfoSync: () => ({ platform: 'ios' }),
  }
  const sandbox = vm.createContext({
    wx, console, setTimeout, clearTimeout, setInterval, clearInterval,
    getApp: () => ({ globalData: {} }), getCurrentPages: () => [], App() {}, Page: (p) => { page = p },
  })
  const cache = {}
  const load = (file) => {
    const full = file.endsWith('.js') ? file : `${file}.js`
    if (cache[full]) return cache[full].exports
    const module = (cache[full] = { exports: {} })
    vm.runInContext(`(function (require, module, exports) {${fs.readFileSync(full, 'utf8')}\n})`, sandbox, { filename: full })(
      (name) => load(path.resolve(path.dirname(full), name)), module, module.exports)
    return module.exports
  }
  load(path.join(out, 'pages/checkin/index.js'))
  page.setData = (patch) => Object.assign(page.data, patch)
  let reloads = 0
  page.loadActive = () => { reloads += 1; return Promise.resolve() }
  Object.assign(page.data, { reservation: { id: 7, store_name: '晨光店' }, canOpen: true })
  await Promise.all([page.openDoorBle(), page.openDoorBle()]) // 连点两下
  return { calls, toasts, reloads, data: page.data }
}
const answer = (statusCode, data) => (o) => o.success({ statusCode, data })

test('客户点开门：确认、定位后只发一次请求', async () => {
  const r = await tapOpen({ reply: answer(200, { code: 0, data: {} }) })
  assert.equal(r.calls.length, 1)
  assert.equal(r.calls[0].url, 'https://chenguang.example.com/api/ble/unlock/7')
  assert.deepEqual({ ...r.calls[0].data }, { latitude: 1, longitude: 2, accuracy: 30 })
  assert.deepEqual([r.toasts, r.reloads, r.data.opening, r.data.lastOpenError], [['门已开启'], 1, false, ''])
})

test('点“还没到”或不给定位时，不会发开门请求', async () => {
  const cancel = await tapOpen({ confirm: false })
  assert.deepEqual([cancel.calls.length, cancel.data.opening, cancel.data.lastOpenError], [0, false, ''])
  const denied = await tapOpen({ location: null, denied: true })
  assert.deepEqual([denied.calls.length, denied.data.blePermissionError], [0, true])
  assert.match(denied.data.lastOpenError, /允许使用位置信息/)
})

test('开门失败时显示服务器给的原因，断网时提醒先推门', async () => {
  const far = await tapOpen({ reply: answer(400, { detail: '你现在不在门店附近，到门口后再开门' }) })
  assert.equal(far.data.lastOpenError, '你现在不在门店附近，到门口后再开门')
  const lost = await tapOpen({ reply: (o) => o.fail({ errMsg: 'request:fail timeout' }) })
  assert.match(lost.data.lastOpenError, /先推一下门/)
  assert.deepEqual([lost.calls.length, lost.data.opening, lost.toasts.length], [1, false, 0])
})

test('服务器包不带知行岛的知识库、环境文件和测试', () => {
  const out = temp()
  buildServer(loadClient(example), out)
  assert.ok(fs.existsSync(path.join(out, 'backend/app/main.py')))
  assert.ok(!fs.existsSync(path.join(out, 'backend/app/knowledge')))
  assert.ok(!fs.existsSync(path.join(out, 'backend/tests')))
  assert.ok(!fs.readdirSync(path.join(out, 'backend')).some((f) => f.startsWith('.env')))
})

test('会和知行岛冲突的配置直接拒绝', () => {
  for (const bad of [
    { id: 'zxd-pro' }, { appId: 'wx4d3a834429fc6538' }, { domain: 'islandspace.top' },
    { port: 8000 }, { port: 8001 }, { redisDb: 0 }, { door: 'none' }, { invitePrefix: 'ZXD' }, { brandName: "a'b" },
  ]) assert.throws(() => loadClient(withConfig(bad)), /有问题/, JSON.stringify(bad))
})

test('座位图打进服务器安装包，写错的座位图会报错', () => {
  const dir = temp()
  const png = Buffer.alloc(33)
  Buffer.from('89504e470d0a1a0a', 'hex').copy(png)
  png.writeUInt32BE(400, 16)
  png.writeUInt32BE(200, 20)
  fs.writeFileSync(path.join(dir, 'floor.png'), png)
  const seat = (code, x = 10, y = 10) => ({ code, x, y })
  const load = (seats, size = { width: 200, height: 100 }) => {
    const file = path.join(dir, 'seats.json')
    fs.writeFileSync(file, JSON.stringify({ image: 'floor.png', ...size, zones: [{ name: '大厅', seats }] }))
    return loadClient(withConfig({ seatMap: file }))
  }
  const out = temp()
  buildServer(load([seat('1'), seat('2', 20)]), out)
  const packed = path.join(out, 'backend/scripts/seat_map')
  assert.deepEqual(JSON.parse(fs.readFileSync(path.join(packed, 'seat_map.json'), 'utf8')).zones[0].seats.map((s) => s.code), ['1', '2'])
  assert.ok(fs.readFileSync(path.join(packed, 'floor.png')).equals(png))
  assert.ok(!('seatMapData' in JSON.parse(fs.readFileSync(path.join(out, 'client.json'), 'utf8'))))

  assert.throws(() => load([seat('1'), seat('1')]), /座位号重复：1/)
  assert.throws(() => load([seat('1', 300)]), /不在图片范围内：1/)
  assert.throws(() => load([seat('1')], { width: 100, height: 100 }), /比例要和图片一致/)
  assert.throws(() => load([]), /至少要有一个座位/)
  assert.throws(() => load([{ ...seat('17'), type: 'double' }]), /双人位的 code/)
})

test('客户用 islandspace.top 的子域名时，域名只替换一次', () => {
  const out = temp()
  buildMiniprogram(loadClient(withConfig({ domain: 'client.islandspace.top' })), out)
  const config = fs.readFileSync(path.join(out, 'config.js'), 'utf8')
  assert.match(config, /https:\/\/client\.islandspace\.top\/api/)
  assert.doesNotMatch(config, /client\.client|\/\/islandspace/)
})

test('客户的双人位画成一个连起来的座位块，两个编号都在', () => {
  const out = temp()
  buildMiniprogram(loadClient(example), out)
  const read = (f) => fs.readFileSync(path.join(out, f), 'utf8')
  const module = { exports: {} }
  vm.runInNewContext(read('utils/seat-map-image.js'), { module })
  const seats = [{ id: 1, seat_code: '1', seat_type: 'standard' }, { id: 2, seat_code: '17-18', seat_type: 'double' }]
  const markers = module.exports.buildImageMarkers(seats.map((s) => ({ seat_id: s.id, x_pct: 1, y_pct: 1 })), seats)
  assert.equal(markers.length, 2)
  assert.equal(markers[0].parts, null)
  assert.deepEqual(Array.from(markers[1].parts), ['17', '18'])
  const [down] = module.exports.buildImageMarkers([{ seat_id: 2, x_pct: 1, y_pct: 1, orient: 'down' }], seats)
  assert.deepEqual(Array.from(down.parts), ['18', '17'])
  const double = read('components/floor-plan-map/index.wxml').split('wx:if="{{seat.parts}}"')[1].split('<view wx:else class="seat-chip')
  assert.equal(double.length, 2)
  assert.match(double[0], /seat-chip--double[\s\S]*seat\.parts\[0\][\s\S]*seat\.parts\[1\]/)
})

test('没有营业执照名称时能打体验版，协议里写明待补', () => {
  const out = temp()
  buildMiniprogram(loadClient(withConfig({ operatorName: '' })), out)
  assert.match(fs.readFileSync(path.join(out, 'utils/agreements.js'), 'utf8'), /晨光自习室运营方（营业执照名称待补）/)
  assert.throws(() => loadClient(withConfig({ operatorName: '<b>' })), /operatorName/)
})

test('客户版图例只有可选、已选、不可选，知行岛的源文件不变', () => {
  const out = temp()
  buildMiniprogram(loadClient(example), out)
  for (const f of ['pages/store/seats.wxml', 'pages/booking/index.wxml', 'packageProfile/pages/profile/change-seat.wxml']) {
    const labels = [...fs.readFileSync(path.join(out, f), 'utf8').matchAll(/seat-dot \w+"><\/view><text>([^<]+)</g)].map((m) => m[1])
    assert.deepEqual(labels, ['可选', '已选', '不可选'], f)
  }
  assert.match(fs.readFileSync(path.join(ROOT, 'miniprogram/pages/store/seats.wxml'), 'utf8'), /使用中/)
})
