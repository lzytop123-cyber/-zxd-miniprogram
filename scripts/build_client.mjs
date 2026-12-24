#!/usr/bin/env node
/**
 * 给其他自习室客户生成一套独立的小程序、管理后台和服务器安装包。
 *
 *   node scripts/build_client.mjs clients/<客户>.json
 *
 * 知行岛自己的源文件不会被改动：这里只读取源文件，把替换后的副本写到 dist/clients/<id>/。
 * 副本里只要还留有知行岛的店名、域名或 AppID，就会报错停止。
 */
import { execFileSync } from 'node:child_process'
import fs from 'node:fs'
import path from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const TEXT = /\.(js|json|wxml|wxss|wxs|ts|vue|css|html|svg)$/
const LEFTOVER = /岛|zhixing|islandspace|zxd|wx4d3a834429fc6538|千峰|理工大|融创/i

/** 座位图：一张不带座位号的 PNG 平面图，加上每个座位在图上的位置。第一次安装时写进客户的空库。 */
export function loadSeatMap(file) {
  const map = JSON.parse(fs.readFileSync(file, 'utf8'))
  const problems = []
  const imagePath = path.resolve(path.dirname(file), map.image || '')
  const png = map.image && fs.existsSync(imagePath) ? fs.readFileSync(imagePath) : null
  if (!png || png.toString('latin1', 1, 4) !== 'PNG') {
    problems.push('image 要是一张存在的 PNG 图片')
  } else {
    if (png.length > 2 * 1024 * 1024) problems.push('平面图不能超过 2MB')
    const drawn = png.readUInt32BE(16) / png.readUInt32BE(20)
    if (!(Math.abs(map.width / map.height - drawn) < 0.01)) problems.push('width 和 height 的比例要和图片一致')
  }
  const zones = Array.isArray(map.zones) ? map.zones : []
  const seats = zones.flatMap((z) => z.seats || [])
  if (!seats.length) problems.push('至少要有一个座位')
  if (zones.some((z) => !z.name)) problems.push('每个区域都要有 name')
  const codes = seats.map((s) => s.code)
  if (seats.some((s) => s.type === 'double' && !/^[^-]+-[^-]+$/.test(s.code))) problems.push('双人位的 code 要写成“17-18”这样')
  if (codes.some((code) => typeof code !== 'string' || !code.trim())) problems.push('每个座位都要有 code')
  const repeated = codes.filter((code, i) => codes.indexOf(code) !== i)
  if (repeated.length) problems.push(`座位号重复：${repeated.join('、')}`)
  const outside = seats.filter((s) => !(s.x >= 0 && s.x <= map.width && s.y >= 0 && s.y <= map.height))
  if (outside.length) problems.push(`座位不在图片范围内：${outside.map((s) => s.code).join('、')}`)
  if (problems.length) throw new Error(`${file} 有问题：\n- ${problems.join('\n- ')}`)
  return { width: map.width, height: map.height, zones, imagePath }
}

export function loadClient(file) {
  const c = JSON.parse(fs.readFileSync(file, 'utf8'))
  const problems = []
  const need = (ok, text) => ok || problems.push(text)
  const plain = (v) => typeof v === 'string' && v.trim() !== '' && !/['"`\\<>{}$\r\n]/.test(v)
  need(/^[a-z][a-z0-9-]{1,19}$/.test(c.id || ''), 'id 只能用小写字母、数字和短横线，字母开头，2 到 20 位')
  need(!/^zxd/.test(c.id || ''), 'id 不能以 zxd 开头，那是知行岛自己用的')
  for (const key of ['brandName', 'fullName', 'brandEn', 'assistantName', 'shareTitle']) {
    need(plain(c[key]), `${key} 必填，且不能含引号、尖括号等符号`)
  }
  need(!c.operatorName || plain(c.operatorName), 'operatorName 不能含引号、尖括号等符号')
  need(/^[A-Z]{2,6}$/.test(c.invitePrefix || '') && c.invitePrefix !== 'ZXD', 'invitePrefix 要 2 到 6 个大写字母，不能是 ZXD')
  need(/^wx[0-9a-f]{16}$/.test(c.appId || ''), 'appId 格式不对')
  need(c.appId !== 'wx4d3a834429fc6538', 'appId 是知行岛的，要换成客户自己的')
  need(/^([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}$/.test(c.domain || ''), 'domain 只写域名，不带 https://')
  need(!/^(www\.)?islandspace\.top$/.test(c.domain || ''), 'domain 是知行岛正在用的，要换一个（可以用它的子域名）')
  need(Number.isInteger(c.port) && c.port > 8001 && c.port < 65536, 'port 要大于 8001（8000 是知行岛的，8001 是 AI 精批的）')
  need(Number.isInteger(c.redisDb) && c.redisDb >= 1 && c.redisDb <= 15, 'redisDb 要在 1 到 15 之间（0 是知行岛的）')
  need(['gateway', 'bluetooth'].includes(c.door), 'door 要写 gateway（网关远程开门）或 bluetooth（蓝牙插件）')
  if (problems.length) throw new Error(`${file} 有问题：\n- ${problems.join('\n- ')}`)
  c.seatMapData = c.seatMap ? loadSeatMap(path.resolve(path.dirname(file), c.seatMap)) : null
  // 执照名称还没拿到时可以先打体验版；协议里明写“待补”，提审前一眼能看到
  c.draft = !c.operatorName
  if (c.draft) c.operatorName = `${c.fullName}运营方（营业执照名称待补）`
  c.shareImagePath = c.shareImage ? path.resolve(path.dirname(file), c.shareImage) : ''
  return c
}

/** 按顺序替换，长的在前。 */
export function rebrand(text, c) {
  const initial = [...c.brandName][0]
  const pairs = [
    ['https://islandspace.top', `https://${c.domain}`],
    ['islandspace.top', c.domain],
    ['wx4d3a834429fc6538', c.appId],
    ['zxd-miniprogram', `${c.id}-miniprogram`],
    ['ZHIXINGDAO · ZIXISHI', c.brandEn],
    ['沉浸自习，来知行岛', c.shareTitle],
    ['知行岛自习室运营方', c.operatorName],
    ['知行岛·自习室', c.fullName],
    ['知行岛自习室', c.fullName],
    ['知行岛自习空间', c.fullName],
    ['知行岛友', `${c.brandName}学员`],
    ['知行岛', c.brandName],
    ['岛民', '学员'],
    ['岛内学员', '店内学员'],
    ['同岛学员', '同店学员'],
    ['避免误核销到千峰等第一家店', '避免误核销到第一家店'],
    ['>岛<', `>${initial}<`],
  ]
  // 一次扫完，换好的内容不会再被换一遍（客户域名可能就是 islandspace.top 的子域名）
  const to = new Map(pairs)
  const any = new RegExp(pairs.map(([from]) => from.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('|'), 'g')
  return text.replace(any, (from) => to.get(from))
}

function assertClean(text, name, c) {
  // 客户自己的名称和域名可能碰巧含有这些字，先去掉再查
  const own = [c.domain, c.fullName, c.operatorName, c.shareTitle, c.brandName, c.brandEn]
  const rest = own.reduce((s, v) => s.split(v).join(''), text)
  const bad = rest.split('\n').find((line) => LEFTOVER.test(line))
  if (bad) {
    const at = bad.search(LEFTOVER)
    throw new Error(`${name} 里还有知行岛的内容：${bad.slice(Math.max(0, at - 40), at + 60).trim()}`)
  }
}

/** 每处都必须正好替换一次，源文件写法变了就报错，不会悄悄漏掉。 */
function swap(file, text, pairs) {
  return pairs.reduce((s, [from, to]) => {
    if (s.split(from).length !== 2) throw new Error(`${file} 的写法变了，请更新打包工具：${from.slice(0, 40)}`)
    return s.replace(from, () => to)
  }, text)
}

/** 图例只留可选、已选、不可选。后台和接口里的已约、使用中不变。 */
function threeStates(file, text) {
  const using = /^.*seat-dot occupied.*\r?\n/m
  const booked = '<view class="seat-dot reserved"></view><text>已约</text>'
  if (file.endsWith('booking/index.wxml') === using.test(text)) throw new Error(`${file} 的图例写法变了，请更新打包工具`)
  return swap(file, text.replace(using, ''), [[booked, booked.replace('已约', '不可选')]])
}

/**
 * 客户版的座位样式：座位像椅子，只用绿色和灰色。
 * 双人位（seat_type 为 double，编号写成“17-18”）画成一个连起来的座位块，两个编号中间一条细线。
 * 整块是一个座位，一起选中、一起变色。orient 为 up 时从上到下排，down 时从下到上排，left 或 right 时横着排。
 * 单人位的 orient 是人面对的方向：up 是桌子在上、椅背在下，down 相反。双人位 right 是椅背在上，left 是椅背在下。
 */
const SEAT_STYLE = {
  // 标题和下面的提示原来会挤在一起
  'pages/store/seats.wxss': (file, text) => `${text}\n.seat-head {\n  margin-bottom: 20rpx;\n}\n`,
  'pages/store/seats.wxml': threeStates,
  'packageProfile/pages/profile/change-seat.wxml': threeStates,
  'pages/booking/index.wxml': threeStates,
  'app.wxss': (file, text) => `${text}
.seat-dot {
  width: 28rpx;
  height: 28rpx;
  border-radius: 8rpx;
}

.seat-dot.available {
  background: #fff;
  border: 3rpx solid #2f7d5c;
}

.seat-dot.selected {
  background: #2f7d5c;
  border-color: #2f7d5c;
  box-shadow: none;
}

.seat-dot.reserved {
  background: #e3e6e4;
  border-color: #d3d9d6;
}
`,
  'components/floor-plan-map/index.wxss': (file, text) => `${text}
/* 座位画成椅子：方块是坐垫，外侧一条是椅背。外边距也能点，手指不用对得很准。
   只用绿色和灰色：白底绿框可选，实心绿已选，灰色不可选（已约和使用中） */
.floor--image:not(.floor--drawn) .seat-chip {
  --seat-face: #fff;
  --seat-edge: #2f7d5c;
  --seat-text: #22664a;
  position: relative;
  width: 60rpx;
  height: 38rpx;
  margin: 14rpx 24rpx;
  border: 3rpx solid var(--seat-edge);
  border-radius: 10rpx;
  box-shadow: none;
}

.floor--image:not(.floor--drawn) .seat-chip::before {
  content: '';
  position: absolute;
  left: 2rpx;
  right: 2rpx;
  bottom: -14rpx;
  height: 8rpx;
  border-radius: 4rpx;
  background: var(--seat-edge);
}

.orient-down .seat-chip::before,
.orient-right .seat-chip::before {
  top: -14rpx;
  bottom: auto !important;
}

.floor--image:not(.floor--drawn) .seat-chip .seat-chip-label {
  font-size: 24rpx;
  color: var(--seat-text);
}

.floor--image:not(.floor--drawn) .seat-chip.reserved,
.floor--image:not(.floor--drawn) .seat-chip.occupied {
  --seat-face: #e3e6e4;
  --seat-edge: #e3e6e4;
  --seat-text: #98a29d;
}

.floor--image:not(.floor--drawn) .seat-chip.is-selected {
  --seat-face: #2f7d5c;
  --seat-edge: #2f7d5c;
  --seat-text: #fff;
  box-shadow: none;
}

.floor--image:not(.floor--drawn) .seat-chip--double {
  flex-direction: column;
  width: auto;
  height: auto;
  margin: 8rpx 20rpx;
}

.floor--image:not(.floor--drawn) .seat-chip--left,
.floor--image:not(.floor--drawn) .seat-chip--right {
  flex-direction: row;
  margin: 16rpx 6rpx;
}

.seat-part {
  display: flex;
  align-items: center;
  justify-content: center;
  width: 46rpx;
  height: 42rpx;
}

.seat-part-line {
  align-self: stretch;
  min-width: 2rpx;
  min-height: 2rpx;
  background: var(--seat-text);
  opacity: 0.35;
}
`,
  'components/floor-plan-map/index.wxml': (file, text) => {
    const chip = "<view class=\"seat-chip {{seat.status}} {{selectedId===seat.id?'is-selected':''}}\">"
    const label = (part) => `<view class="seat-part"><text class="seat-chip-label {{selectedId===seat.id ? 'seat-chip-label--active' : ''}}">{{seat.parts[${part}]}}</text></view>`
    return swap(file, text, [[chip, `<view wx:if="{{seat.parts}}" class="seat-chip seat-chip--double seat-chip--{{seat.orient}} {{seat.status}} {{selectedId===seat.id?'is-selected':''}}">
                ${label(0)}
                <view class="seat-part-line"></view>
                ${label(1)}
              </view>
              ${chip.replace('<view', '<view wx:else')}`]])
  },
  'utils/seat-map-image.js': (file, text) => swap(file, text, [
    ['function buildImageMarkers(', `function doubleParts(code, orient) {
  const parts = String(code).split('-')
  return orient === 'down' ? parts.reverse() : parts
}

function buildImageMarkers(`],
    ["      has_outlet: seat.has_outlet,\n", "      has_outlet: seat.has_outlet,\n      parts: seat.seat_type === 'double' ? doubleParts(code, m.orient) : null,\n"],
  ]),
}

/** 网关开门（客户的小程序不能用通通锁插件）：去掉插件和蓝牙，开门按钮改为请求后端远程开门。 */
const REMOTE_DOOR = {
  'pages/checkin/index.wxml': (file, text) => swap(file, text, [
    ['一键蓝牙开门', '一键开门'],
    ['去开启蓝牙权限', '去开启定位权限'],
    ['        <button class="ble-recovery-btn ble-recovery-btn--primary" wx:if="{{bleLocked}}" bindtap="resetBleAndRetry">重置蓝牙并重试</button>\n', ''],
    ['icon-bluetooth', 'icon-map-pin'],
    ["'蓝牙开门'", "'开门'"],
    ['>靠近门锁<', '>到门口后点这里<'],
  ]),
  'pages/checkin/index.js': (file, text) => {
    const cut = (s, from, to, put) => {
      const a = s.indexOf(from)
      const b = s.indexOf(to, a)
      if (a < 0 || b < 0) throw new Error(`${file} 的写法变了，请更新打包工具：${from}`)
      return s.slice(0, a) + put + s.slice(b)
    }
    let out = cut(text, 'let plugin = null', 'function getRuntimeAppId()',
      "const { openRemoteDoor } = require('../../utils/remoteDoor')\n\n")
    out = cut(out, '// 从通通锁插件成功回包中', 'const { openRemoteDoor }', '')
    out = cut(out, '  loadBleKey(reservationId) {', '  startCountdown(reservation) {', '')
    out = cut(out, '  afterOpenSuccess(reservation, result) {', '  openBleSetting() {',
      '  openDoorBle() {\n    return openRemoteDoor(this)\n  },\n\n')
    return swap(file, out, [
      ['    const pluginState = detectPlugin()\n', ''],
      ['this.setData({ ...pluginState, runtimeAppId })', 'this.setData({ pluginReady: true, runtimeAppId })'],
      ['    this.loadBleKey(canOpen ? reservation.id : null)\n', ''],
      ['    this._keyRequestId = (this._keyRequestId || 0) + 1\n', ''],
      ['  mapBleOpenFailure,\n', ''],
    ])
  },
  'utils/agreements.js': (file, text) => swap(file, text, [
    ['入座与蓝牙开门', '入座与远程开门'],
    ['4. 位置信息（可选）：用于展示附近门店距离；您可拒绝授权，不影响浏览其他功能。',
      '4. 位置信息（可选）：用于展示附近门店距离，以及在您点击开门时确认您在门店附近；您可拒绝授权，拒绝后无法自助开门，不影响其他功能。'],
    ["        '5. 蓝牙权限（可选）：用于到店蓝牙开门/入座；仅在您使用相关功能时申请。',\n", ''],
    ["'6. 订单与交易信息", "'5. 订单与交易信息"],
    ["'7. 设备与日志信息", "'6. 设备与日志信息"],
    ['蓝牙锁等门禁服务商（完成开门，仅传输必要的开锁凭证）', '智能门锁服务商（完成开门，仅传输必要的开锁指令）'],
    ['撤回位置、蓝牙等授权', '撤回位置等授权'],
  ]),
  'app.json': (file, text) => {
    const json = JSON.parse(text)
    delete json.plugins
    delete json.permission['scope.bluetooth']
    json.permission['scope.userLocation'].desc = '用于展示附近门店距离，开门时确认您在门店附近'
    return JSON.stringify(json, null, 2) + '\n'
  },
  'project.config.json': (file, text) => {
    const json = JSON.parse(text)
    delete json.simulatorPluginLibVersion
    return JSON.stringify(json, null, 2) + '\n'
  },
}

const git = (...args) => execFileSync('git', ['-c', 'core.quotepath=off', ...args], { cwd: ROOT, encoding: 'utf8' })
const tracked = (dir) => git('ls-files', '-z', dir).split('\0').filter(Boolean)

function put(target, data) {
  fs.mkdirSync(path.dirname(target), { recursive: true })
  fs.writeFileSync(target, data)
}

export function buildMiniprogram(c, out) {
  const skip = /^miniprogram\/(tests\/|project\.private\.config\.json|package(-lock)?\.json)/
  for (const file of tracked('miniprogram').filter((f) => !skip.test(f))) {
    const raw = fs.readFileSync(path.join(ROOT, file))
    const target = path.join(out, path.relative('miniprogram', file))
    if (!TEXT.test(file)) {
      if (!file.endsWith('share-cover.jpg')) put(target, raw)
      continue
    }
    let text = rebrand(raw.toString('utf8'), c)
    const name = path.posix.relative('miniprogram', file)
    if (SEAT_STYLE[name]) text = SEAT_STYLE[name](file, text)
    if (file === 'miniprogram/utils/share.js') {
      const line = "const SHARE_IMAGE = '/assets/share-cover.jpg'"
      if (!text.includes(line)) throw new Error('utils/share.js 的分享图写法变了，请更新打包工具')
      // 没给分享图时用微信默认的页面截图
      text = text.replace(line, c.shareImagePath
        ? `const SHARE_IMAGE = '/assets/share-cover${path.extname(c.shareImagePath)}'`
        : 'const SHARE_IMAGE = undefined')
    }
    if (file === 'miniprogram/packageProfile/pages/profile/login.wxml') {
      // 登录页的小岛图案换成店名首字
      const mark = /<view class="welcome-mark">[\s\S]*?<\/view>\s*<\/view>/
      if (!mark.test(text)) throw new Error('login.wxml 的登录页图案写法变了，请更新打包工具')
      text = text.replace(mark, `<view class="login-logo" style="text-align:center">${[...c.brandName][0]}</view>`)
    }
    if (c.door === 'gateway') {
      if (REMOTE_DOOR[name]) text = REMOTE_DOOR[name](file, text)
      if (/requirePlugin\(|ttlock-plugin|openBluetoothAdapter/.test(text) || (/\.(wxml|json)$/.test(file) && text.includes('蓝牙'))) {
        throw new Error(`${file} 里还有蓝牙开门的内容，请更新打包工具`)
      }
    }
    assertClean(text, file, c)
    put(target, text)
  }
  if (c.door === 'gateway') {
    put(path.join(out, 'utils/remoteDoor.js'), fs.readFileSync(path.join(ROOT, 'deploy/client/miniprogram/remoteDoor.js')))
  }
  if (c.shareImagePath) {
    put(path.join(out, 'assets', `share-cover${path.extname(c.shareImagePath)}`), fs.readFileSync(c.shareImagePath))
  }
}

export async function buildAdmin(c, out) {
  const admin = path.join(ROOT, 'admin-web')
  const viteEntry = path.join(admin, 'node_modules/vite/dist/node/index.js')
  if (!fs.existsSync(viteEntry)) throw new Error('请先在 admin-web 目录运行 npm install')
  const { build } = await import(pathToFileURL(viteEntry).href)
  process.env.VITE_API_BASE = `https://${c.domain}/api`
  const src = path.join(admin, 'src').split(path.sep).join('/')
  await build({
    root: admin,
    logLevel: 'warn',
    build: { outDir: out, emptyOutDir: true },
    plugins: [{
      name: 'client-brand',
      enforce: 'pre',
      transform(code, id) {
        const file = id.split('?')[0].split(path.sep).join('/')
        if (!file.startsWith(src)) return null
        let text = code
        if (file.endsWith('/router/index.ts')) {
          // 软件推广页是 jerry 卖系统用的，客户后台不带
          const landing = /^.*path: '\/landing'.*\r?\n/m
          if (!landing.test(text)) throw new Error('推广页的路由写法变了，请更新打包工具')
          text = text.replace(landing, '')
        }
        return { code: rebrand(text, c), map: null }
      },
      transformIndexHtml: { order: 'pre', handler: (html) => rebrand(html, c) },
    }],
  })
  const walk = (dir) => fs.readdirSync(dir, { withFileTypes: true }).flatMap((e) =>
    e.isDirectory() ? walk(path.join(dir, e.name)) : [path.join(dir, e.name)])
  for (const file of walk(out).filter((f) => TEXT.test(f))) assertClean(fs.readFileSync(file, 'utf8'), file, c)
}

export function buildServer(c, out) {
  const keep = /^backend\/(app\/(?!knowledge\/)|requirements\.txt$|scripts\/(init_production|seed|deploy_check|check_yunfei_store)\.py$)/
  for (const file of tracked('backend').filter((f) => keep.test(f))) {
    put(path.join(out, file), fs.readFileSync(path.join(ROOT, file)))
  }
  put(path.join(out, 'manage.py'), fs.readFileSync(path.join(ROOT, 'deploy/client/manage.py')))
  const { shareImagePath, seatMap, seatMapData, ...info } = c
  if (seatMapData) {
    const { imagePath, ...map } = seatMapData
    put(path.join(out, 'backend/scripts/seat_map/seat_map.json'), JSON.stringify(map, null, 2) + '\n')
    put(path.join(out, 'backend/scripts/seat_map/floor.png'), fs.readFileSync(imagePath))
  }
  put(path.join(out, 'client.json'), JSON.stringify({ ...info, commit: git('rev-parse', 'HEAD').trim() }, null, 2) + '\n')
}

async function main() {
  const file = process.argv[2]
  if (!file) throw new Error('用法：node scripts/build_client.mjs clients/<客户>.json')
  const c = loadClient(path.resolve(file))
  const changed = git('status', '--porcelain', '--untracked-files=no').trim()
  if (changed) console.warn('注意：有还没提交的改动，也会打进客户的包里。')
  const out = path.join(ROOT, 'dist/clients', c.id)
  fs.rmSync(out, { recursive: true, force: true })
  buildMiniprogram(c, path.join(out, 'miniprogram'))
  buildServer(c, path.join(out, 'server'))
  await buildAdmin(c, path.join(out, 'server/admin'))
  execFileSync('tar', ['-czf', `${c.id}-server.tar.gz`, 'server'], { cwd: out })
  if (c.draft) console.warn('注意：还没有填 operatorName（营业执照名称），这个包只能做体验版，不能提审。')
  console.log(`已生成 ${path.relative(ROOT, out)}：`)
  console.log('  miniprogram/            用微信开发者工具打开并上传')
  console.log(`  ${c.id}-server.tar.gz   传到服务器安装，步骤见 docs/NEW-CLIENT.md`)
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  main().catch((err) => { console.error(err.message); process.exit(1) })
}
