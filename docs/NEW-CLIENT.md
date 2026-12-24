# 给新客户开一套系统

代码只有这一份。每个客户一个配置文件，打包时生成客户自己的小程序、后台和服务器安装包。
知行岛的 `miniprogram/` 和 `admin-web/` 源文件不会被改动。

## 1. 客户先准备好

- 用自己的营业执照注册并认证的小程序：AppID、AppSecret
- 微信支付商户号，已绑定这个 AppID：商户号、证书、APIv3 密钥
- 开门方式二选一：
  - 网关远程开门（个体户用这个）：门锁已连接通通锁网关，并在通通锁 App 的门锁设置里打开“远程开锁”
  - 蓝牙开门：小程序后台添加通通锁插件 `wx43d5971c94455481`，官方说明写着“仅支持企业账号添加”
- 通通锁开放平台应用（client_id 和 client_secret），以及管理这把锁的通通锁账号
- 小程序后台申请“获取当前地理位置”（`wx.getLocation`）接口。网关开门靠它确认顾客在门口，没有就开不了门
- 团购核销账号（云老板或云飞，用到才需要）
- 分享封面图（可以没有）

这些密钥只填在服务器的 `.env` 里，不要写进配置文件，也不要提交到 GitHub。

## 2. 写配置并打包

复制 `clients/example.json` 改成客户的，例如 `clients/chenguang.json`：

| 字段 | 说明 |
|---|---|
| `id` | 小写英文，用作服务器目录、服务和系统用户的名字，定了就不要改 |
| `brandName` / `fullName` | 短店名 / 小程序全名 |
| `brandEn` | 登录页的英文名 |
| `operatorName` | 营业执照上的名称，写进用户协议和隐私政策。没拿到可以先留空打体验版，协议里会写“营业执照名称待补”，提审前必须填 |
| `invitePrefix` | 邀请码开头，2 到 6 个大写字母 |
| `shareImage` | 分享封面图，相对配置文件的路径；留空时微信用页面截图 |
| `seatMap` | 座位图文件，相对配置文件的路径，格式见下；留空就以后在后台自己画 |
| `domain` | 客户系统的域名，要解析到服务器，后台和接口共用 |
| `port` / `redisDb` | 每个客户都要不同。8000、8001 和 Redis 0 已占用 |
| `door` | `gateway` 是网关远程开门，`bluetooth` 是蓝牙插件 |
| `features` | 第一次安装时的功能开关，以后在服务器 `.env` 里改 |

座位图是一个 JSON 加一张 PNG 平面图。图上只画墙和桌子，不写座位号，座位号由小程序显示。选座页的地图区域大约是 638 × 608 rpx，按这个尺寸画，桌子和座位块的大小正好对得上：单个座位块 60 × 38，双人位竖排 48 × 86、横排 95 × 44。`x`、`y` 是座位中心在图上的位置，按 `width`、`height` 的尺寸算：

```
{
  "image": "floor.png", "width": 880, "height": 840,
  "zones": [{ "name": "大厅", "seats": [{ "code": "1", "x": 165, "y": 450 }] }]
}
```

双人位写成一个座位，例如 `"code": "17-18", "type": "double"`，区域名写“双人位（2个座位）”。小程序会画成一个连起来的座位块，里面有 17、18 两个编号，整块算一个位；选中后显示区域名。
两个编号默认从上到下排，加 `"orient": "down"` 从下到上排，`"orient": "right"` 左右排。
`type` 现在只做标记，下单还是按 `standard` 的价格收费。

第一次安装时写入。以后更新版本时，只有座位位置没变、也没在后台改过座位图，才换成新包里的平面图；后台改过的不会被覆盖。
单人位默认桌子在上、椅背在下，桌子在下的加 `"orient": "down"`。
这个仓库是公开的，客户真实的配置和座位图不要提交到这里。

```
cd admin-web && npm install && cd ..
node scripts/build_client.mjs clients/chenguang.json
```

结果在 `dist/clients/<id>/`。副本里还有知行岛的店名、域名或 AppID 时会报错停止。

## 3. 装到服务器

把 `<id>-server.tar.gz` 传到服务器，用 root 运行：

```
mkdir -p /root/<id> && tar -xzf <id>-server.tar.gz -C /root/<id>
cd /root/<id>/server
PY=/opt/zxd-pro/backend/venv/bin/python
$PY manage.py check      # 只读，确认不会和知行岛冲突
$PY manage.py install
```

然后：

1. 按提示申请 HTTPS 证书，再运行一次 `install`。
2. 运行 `$PY /opt/<id>/manage.py secrets`，填客户的 AppSecret 和门锁密钥，输入时不显示。支付和团购编辑 `/opt/<id>/backend/.env` 填，支付证书放 `/opt/<id>/backend/certs/`。
3. 再运行一次 `install`，让设置生效。
4. 用 `.env` 里的 `ADMIN_USERNAME`、`ADMIN_PASSWORD` 登录 `https://<domain>`，填门店、价格和门锁，核对座位图（没打包座位图的在这里建座位），最后把门店改成营业。

网关开门还要做：门店管理里填准门店的经纬度（用高德坐标拾取器点大门），门锁管理里填通通锁的锁 ID。
顾客的手机定位要在门店 200 米内才能开门，室内定位误差最多再放宽 100 米。距离在 `.env` 里用 `REMOTE_UNLOCK_RADIUS_M` 改。
一家店有多把锁时，只开门锁管理里启用中的第一把。

更新版本：重新打包、上传，再运行 `install`。数据库、`.env`、证书和上传的图片都会保留，启动失败会自动退回上一版。
每天 04:20 自动备份数据库到 `/opt/<id>/backups/`，保留最近 14 份。备份和数据库在同一台服务器上，要防机器损坏还得另存一份。

## 4. 上传小程序

微信开发者工具打开 `dist/clients/<id>/miniprogram` 并上传。
在客户的小程序后台把 `https://<domain>` 加到 request、uploadFile 和 downloadFile 合法域名。

提审前请客户核对用户协议和隐私政策，并按实际情况填写《用户隐私保护指引》。
