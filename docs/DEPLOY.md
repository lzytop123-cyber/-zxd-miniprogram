# 知行岛 · 生产上线指南

本文档对应路线 **① 准备上线**：部署 + 微信/云老板真实对接 + 小程序提审前联调。

> **详细部署与配置步骤**（Docker、`.env` 怎么填、笔记本当服务器、MySQL 要不要装）见 **[SERVER-SETUP.md](./SERVER-SETUP.md)**。

> 当前生产安全校验要求 `APP_ENV=production` 且 `PRE_WECHAT_LAUNCH=false`；`true` 会拒绝启动。本文历史审核期 dev/mock 联调说明仅适用于隔离的开发环境，不能直接用于生产 Compose。

> **小程序/商户审核中？** 可先走 **[无微信阶段](#无微信阶段审核中)**（A + C + 后台 + Nginx），微信审核通过后再补 [B. 微信小程序](#b-微信小程序)。

---

## 无微信阶段（审核中）

微信 AppID、商户号尚未就绪时，按下列顺序执行，**跳过 B 节**。

| 步骤 | 动作 |
|------|------|
| 1 | 购买 Linux 服务器（Ubuntu 22.04），开放 80/443 |
| 2 | 安装 Docker + Docker Compose |
| 3 | 上传代码，生成 `backend/.env`（见下方脚本） |
| 4 | `docker compose -f docker-compose.prod.yml --env-file .env.docker up -d --build` |
| 5 | `docker compose ... --env-file .env.docker exec api python scripts/init_production.py` |
| 6 | Nginx 反代 API（可先 HTTP + IP，备案后再 HTTPS） |
| 7 | 构建并部署 `admin-web/dist` |
| 8 | 后台提前建好团购对应的卡 |
| 9 | `python scripts/deploy_check.py` 通过 |

**环境变量要点**（`backend/.env.production.example`）：

```env
APP_ENV=production
PRE_WECHAT_LAUNCH=false         # 正式生产必须；true 会拒绝启动
CORS_ORIGINS=https://admin.你的域名.com
COUPON_PROVIDER=meituan         # 云老板真实核销
MEITUAN_CLIENT_ID=...
MEITUAN_SECRET=...
MEITUAN_SHOP_ID=...
# WX_* 留空即可，勿填占位 AppID
```

**首次在 Windows 生成生产 .env**（只在目标文件不存在时生成，不读取开发凭证、不输出密码）：

```powershell
.\deploy\prepare-production-env.ps1 -ApiBase "https://api.你的域名.com" -AdminOrigin "https://admin.你的域名.com"
# 上传到服务器：backend/.env.docker → backend/.env，根目录 .env.docker 保持不变
```

详细步骤见 **[SERVER-SETUP.md](./SERVER-SETUP.md)** 第三节。

**Linux 服务器一键脚本**：

```bash
chmod +x deploy/setup-server.sh
./deploy/setup-server.sh --initialize   # 仅新数据库首次部署
```

此阶段能力：

- 后台管理、团购映射、订单查询
- 美团/云老板真实兑换（需映射齐全）
- 小程序开发者工具 + **勾选「不校验合法域名」** + 本地/HTTP API 联调（`miniprogram/config.js` 指向服务器地址）
- 期限卡支付、mock-pay（`PRE_WECHAT_LAUNCH=true` 且未配商户号时）

暂不可用（等 B 节）：真机 HTTPS 合法域名、真实微信登录/支付、手机号组件。

正式生产保持 `PRE_WECHAT_LAUNCH=false` 并填齐真实微信配置。审核联调若需 dev/mock，应使用 `APP_ENV=development` 的隔离环境，不能把它作为正式上线验收。

---

## 阶段总览

| 阶段 | 目标 | 预计 |
|------|------|------|
| A | 服务器 + MySQL + Redis + HTTPS | 1–2 天 |
| B | 微信小程序 + 支付配置 | 1–2 天 |
| C | 云老板团购核销 | 0.5–1 天 |
| D | 通通锁蓝牙 | 0.5–1 天 |
| E | 联调验收 + 提审 | 1–2 天 |

---

## A. 基础设施

### A1. 服务器要求

- Linux（推荐 Ubuntu 22.04）或 Windows Server
- 2 核 4G 起，开放 443（HTTPS）
- 域名：`api.your-domain.com`（API）、`admin.your-domain.com`（后台，可选）

### A2. Docker 一键启动（推荐）

完整配置说明见 **[docs/SERVER-SETUP.md](./SERVER-SETUP.md)** 第三节。

```bash
# 0. 准备两个配置文件（见 SERVER-SETUP.md §3.3）
#    - 根目录 .env.docker          → MySQL 密码
#    - backend/.env                → 应用配置（含云老板、管理员密码）

# 1. 启动 MySQL + Redis + API（无需单独安装 MySQL）
docker compose -f docker-compose.prod.yml --env-file .env.docker up -d --build

# 2. 初始化数据库（首次）
docker compose -f docker-compose.prod.yml --env-file .env.docker exec api python scripts/init_production.py

# 3. 自检
docker compose -f docker-compose.prod.yml --env-file .env.docker exec api python scripts/deploy_check.py
```

验证：`curl http://127.0.0.1:8000/health` → `{"status":"ok"}`

**API + 后台已部署？** 继续 **[POST-DEPLOY.md](./POST-DEPLOY.md)**（小程序联调、团购映射、验收）。

### 日常更新与首次初始化

现有服务器日常更新：

```powershell
.\deploy\deploy-to-server.ps1 -SshHost SERVER_IP -ApiDomain api.你的域名.com
```

脚本复用服务器 `backend/.env` 和根目录 `.env.docker`，不会重新生成密码、清空微信配置或运行 seed。发布包排除本机环境文件、数据库、上传文件和证书；`backend/uploads` 固定挂到容器 `/app/uploads`，API 仅监听服务器 `127.0.0.1:8000`，公网经 Nginx 接入。

新服务器先运行准备脚本，手工填写并审阅真实凭据，通过安全渠道上传两个 env 文件（后端文件改名为 `backend/.env`），设置权限 `chmod 600 backend/.env .env.docker`，再加 `-Initialize` 首次建表和 seed。**不要对已有业务库使用 `-Initialize` 或重跑 `init_production.py`，seed 会重写价格及团购映射。** 数据库结构升级使用对应版本迁移，不能用 seed 代替迁移。

Linux 对应命令是 `bash deploy/run-production.sh`，仅新库首次加 `--initialize`。两种入口都先构建镜像并复用 `validate_for_production()` 自检，再替换运行容器；健康检查或部署自检失败会返回非零，发布方必须处理失败。已有服务器缺少 `CORS_ORIGINS` 时先补后台真实来源，不能用 `*`。

调度器使用真实 Redis 租约，每个 worker 保留 30 秒重试；旧进程退出会按 owner 释放锁，崩溃时旧锁最多 120 秒后过期。Redis 失效期间暂停定时任务，恢复后重试接管；查看 scheduler 日志确认已恢复。备份与隔离恢复演练见 [POST-DEPLOY.md](./POST-DEPLOY.md)。

### A3. 手动部署（不用 Docker）

```bash
cd backend
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.production.example .env
# 编辑 .env，DATABASE_URL 指向 MySQL

docker compose up -d          # 仅 MySQL + Redis
python scripts/init_production.py
uvicorn app.main:app --host 0.0.0.0 --port 8000 --workers 2
```

### A4. HTTPS 反向代理

参考 `deploy/nginx.conf.example`，配置 SSL 证书（Let's Encrypt 或云厂商）。

**备案前**：可先用 `deploy/nginx-http.conf.example`（HTTP + IP），仅用于后台与 API 联调；小程序真机仍须 HTTPS 备案域名（见 B 节）。

**重要**：小程序 `request合法域名` 必须是 **HTTPS**，且备案域名。

---

## B. 微信小程序

### B1. 公众平台配置

1. [微信公众平台](https://mp.weixin.qq.com) → 开发 → 开发管理 → 开发设置  
2. 记录 **AppID**、**AppSecret** → 写入 `backend/.env`  
3. **服务器域名** → request 合法域名：`https://api.your-domain.com`  
4. 企业主体才能用：手机号快速验证、订阅消息、通通锁插件

### B2. 小程序端修改

编辑 `miniprogram/config.js`：

```javascript
const API_BASE = 'https://api.your-domain.com/api'  // 生产域名
```

微信开发者工具 → **取消**「不校验合法域名」→ 真机预览测试。

### B3. 微信支付

1. [微信支付商户平台](https://pay.weixin.qq.com) 开通 JSAPI 支付  
2. 关联小程序 AppID  
3. 下载 API 证书 → 放到 `backend/certs/`  
4. 填写 `.env`：

```env
APP_ENV=production
WX_PAY_MCHID=商户号
WX_PAY_SERIAL_NO=证书序列号
WX_PAY_API_V3_KEY=APIv3密钥
WX_PAY_CERT_PATH=./certs/apiclient_cert.pem
WX_PAY_KEY_PATH=./certs/apiclient_key.pem
```

5. 商户平台配置 **支付回调 URL**：  
   `https://api.your-domain.com/api/payment/wechat/notify`

> 生产环境在 `APP_ENV=production` 且填写 `WX_PAY_*` 证书后会走真实微信支付 v3；开发环境仍用 mock-pay，**生产环境 mock 接口已禁用**。

### B4. 手机号绑定

需企业小程序 + 开通「手机号快速验证组件」。生产环境 `APP_ENV=production` 会走真实微信接口。

---

## C. 云老板团购（美团/抖音）

1. 联系云老板开通 ISP 团购核销  
2. 获取 `clientId`、`secret`、`shopId`  
3. 写入 `backend/.env`（支持 `MEITUAN_*` 或 `YUNLAOBAN_*` 命名）：

```env
MEITUAN_CLIENT_ID=xxx
MEITUAN_SECRET=xxx
MEITUAN_SHOP_ID=xxx
MEITUAN_PLATFORM=1
COUPON_PROVIDER=meituan
```

4. 后台 **团购映射** 提前建好每个团购发什么卡，见下方 C2

Mock 末位规则仅在 `COUPON_PROVIDER=mock` 或无云老板凭证时生效。

### C1. 每家店分别选择核销通道

后台 **门店管理 → 编辑** 里，美团和抖音各选一个通道：

| 设置 | 选“云飞”时 | 不选“云飞”时 |
|------|------------|--------------|
| 美团核销 | 用“云飞门店 ID” | 走云老板，用“云老板门店 ID”，留空用 `MEITUAN_SHOP_ID` |
| 抖音核销 | 用“云飞门店 ID” | 走抖音官方；没有配置抖音官方时走云老板 |

云飞的应用凭证是 `backend/.env` 里的 `YUNFEI_APP_ID`、`YUNFEI_APP_SECRET`，所有门店共用。

### C2. 提前建好团购对应的卡

系统不按团购名称猜天数。在 **团购映射** 里建过的团购，顾客兑换时直接核销发卡。

- **从云飞拉取**：门店填了云飞门店 ID 后，点“从云飞拉取团购”，在“还没设置的团购”里选好发什么卡并保存。还没开售的团购也会列出来，代金券和已下架的不会。系统每 2 小时自动拉取一次。美团只要填了云飞门店 ID 就能拉取；抖音要把通道也设为云飞才能拉取。
- **手动新建**：点“手动新建”，填团购 ID、名称和发什么卡。抖音填抖音来客里的商品 ID。
- 填的是商家后台显示的团购 ID 或商品 ID，而验券返回的是套餐编号时，第一次兑换会自动换成实际编号。如果名称里的天数和建卡时不一致，或同一个团购有几个套餐，就不会自动沿用，要在后台再设置一次。
- **没建过的团购**：顾客兑换时不核销券，团购出现在“还没设置的团购”里。保存后系统自动核销并发卡，顾客不用重新提交。等待超过 7 天的券不再自动兑换，顾客可以重新提交。
- 标着“未核对”的是以前可能按名称自动生成的，仍能正常兑换。核对天数后点“核对无误”。平台上改了团购名称里的天数时，系统不会改发卡天数，只会重新标为“未核对”。

### C3. 把一家店的美团从云老板换到云飞

换通道后同一个团购的编号可能不同，所以要先设置好再切换：

1. 在“来客核销”小程序确认这家店的美团已授权
2. **门店管理** 里只填“云飞门店 ID”并保存，先不改“美团核销”
3. **团购映射** 选这家店，点“从云飞拉取团购”，把“还没设置的团购”全部设置好。以前建过的会自动带出原来的天数
4. 用一张没用过的真实券核对编号。下面的脚本只让云飞查券，不核销，也不改数据；`--store` 是后台的门店编号，`--shop` 是云飞门店 ID：

   ```bash
   cd /opt/zxd-pro/backend
   venv/bin/python -B - --store 1 --shop 云飞门店ID --code 券码 < scripts/check_yunfei_store.py
   ```

   最后显示“编号和上面的团购列表一致”再继续。显示不在列表里时先不要切换
5. 回到 **门店管理**，把“美团核销”改成“云飞”并保存。系统会再检查一次，有没设置的团购或云飞读取失败时不会切换，继续用原来的通道
6. 在小程序里兑换刚才那张券，核对发的卡和美团后台的核销门店

一单买了几张同样的券时，每个券码单独兑换，每次只核销一张、发一张卡。

**退回原来的通道**：把“美团核销”改回“云老板”并保存，原来的门店 ID 和团购映射都还在。前提是这家店在云老板的授权还有效；已经解绑的，要先在云老板重新绑定，否则只能先在美团经营宝核销，再到后台手动发卡。

**把后端退回旧版本**：**先** 在后台把这家店改回“云老板”，再退版本，数据库不用还原。旧版的两个平台共用一个通道，不先改回来，这家店的抖音券也会兑换不了。已经退了版本的，在旧版后台把“核销通道”改回默认，效果一样。旧版不会处理“等店长确认”的券，这些券没有核销，顾客可以重新提交。

---

## D. 通通锁蓝牙

1. [通通锁开放平台](https://open.sciener.com) 创建应用  
2. 填写 `TTLOCK_*` 环境变量  
3. 小程序 `app.json` 恢复通通锁插件（需企业 AppID）  
4. 后台 **蓝牙锁管理** 录入真实 lockId / lockData

---

## E. 上线前检查清单

### 安全

- [ ] `SECRET_KEY` 已改为随机长字符串  
- [ ] `ADMIN_PASSWORD` 已改为强密码  
- [ ] `.env` 未提交 Git  
- [ ] 生产环境 mock-pay / mock-recharge 不可用（已代码禁用）

### 功能

- [ ] 微信登录（真机）  
- [ ] 选座预约 + 微信支付  
- [ ] 美团兑换 → 期限卡 → 预约支付  
- [ ] 没建过的团购兑换时不核销，设置后自动核销发卡
- [ ] 蓝牙开门（真锁或门店实测）  
- [ ] 后台订单、座位、团购映射可查

### 运维

- [ ] MySQL 每日备份  
- [ ] 日志与进程守护（systemd / Docker restart）  
- [ ] 运行 `python scripts/test_sprint4.py` 通过（开发环境回归）

---

## 后台前端部署

```bash
cd admin-web
npm install
npm run build
# 将 dist/ 上传到 Nginx root（见 nginx.conf.example admin 站点）
```

构建前复制 `admin-web/.env.production.example` 为 `.env.production`，设置 `VITE_API_BASE=https://api.your-domain.com/api`。

---

## 常见问题

**Q: 小程序 request 失败**  
A: 检查合法域名、HTTPS 证书、后端 CORS；真机关闭「不校验域名」再测。

**Q: 登录仍是 dev_openid**  
A: `WX_APPID` 不能是 `your_wx_appid` 占位符，且 `APP_ENV=production`。

**Q: 团购兑换 400**  
A: 检查云老板凭证、deal 映射、券码是否已兑换。见下方「美团核销不可用」。

**Q: 服务器美团核销用不了 / 假券能兑真券不行**  
A: 多半是 `backend/.env` **未配置云老板凭证**，API 走了 Mock（按券码末位数字模拟，不调云老板）。  
在服务器检查：

```bash
docker compose -f docker-compose.prod.yml --env-file .env.docker exec api python scripts/test_yunlaoban.py
```

若显示 `use_mock = True`，编辑 `backend/.env` 补上（从本机开发 `.env` 复制）：

```env
MEITUAN_CLIENT_ID=...
MEITUAN_SECRET=...
MEITUAN_SHOP_ID=19762149503545
COUPON_PROVIDER=meituan
```

然后 `docker compose ... restart api`。后台登录后也可访问 `GET /api/admin/system/coupon` 查看 `use_mock` 是否为 `false`。

**Q: SQLite 数据如何迁 MySQL**  
A: 生产请用 `init_production.py` 重新 seed；历史订单需单独导出导入。

---
