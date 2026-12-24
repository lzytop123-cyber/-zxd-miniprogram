import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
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

test('没有通通锁插件权限时去掉插件，有权限时保留', () => {
  for (const enabled of [false, true]) {
    const out = temp()
    buildMiniprogram(loadClient(withConfig({ bluetoothPlugin: enabled })), out)
    const app = JSON.parse(fs.readFileSync(path.join(out, 'app.json'), 'utf8'))
    const checkin = fs.readFileSync(path.join(out, 'pages/checkin/index.js'), 'utf8')
    assert.equal('plugins' in app, enabled)
    assert.equal('scope.bluetooth' in app.permission, enabled)
    assert.ok(app.permission['scope.userLocation'])
    assert.equal(checkin.includes('requirePlugin('), enabled)
    assert.equal(checkin.includes('请联系店长开门'), !enabled)
  }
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
    { port: 8000 }, { port: 8001 }, { redisDb: 0 }, { bluetoothPlugin: undefined }, { invitePrefix: 'ZXD' }, { brandName: "a'b" },
  ]) assert.throws(() => loadClient(withConfig(bad)), /有问题/, JSON.stringify(bad))
})
