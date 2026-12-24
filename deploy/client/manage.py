#!/usr/bin/env python3
"""在知行岛的服务器上，再装一套客户的系统（systemd + SQLite，和知行岛同样的方式）。

用知行岛后端的 Python 运行，要 root：

    PY=/opt/zxd-pro/backend/venv/bin/python
    $PY manage.py check      # 只读检查，不改任何东西
    $PY manage.py install    # 安装或更新；更新前先备份，启动失败自动退回
    $PY manage.py secrets    # 逐项填客户的密钥，输入时不显示，直接回车跳过
    $PY manage.py backup     # 备份客户数据库（安装后每天自动运行一次）

客户的系统有自己的目录、系统用户、数据库、端口、Redis 分库和 Nginx 配置文件。
本工具不修改 /opt/zxd-pro、zxd-backend 服务和知行岛的 Nginx 配置。
"""
import getpass
import json
import os
import pwd
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
CLIENT = json.loads((HERE / "client.json").read_text(encoding="utf-8"))
ID = CLIENT["id"]
# CLIENT_TEST_PREFIX 只给自动测试用，正式安装不要设置
PREFIX = Path(os.environ.get("CLIENT_TEST_PREFIX", "/"))
ZXD_ENV = PREFIX / "opt/zxd-pro/backend/.env"
ROOT = PREFIX / "opt" / ID
BACKEND = ROOT / "backend"
ENV = BACKEND / ".env"
DB = BACKEND / "app.db"
BACKUPS = ROOT / "backups"
UNITS = PREFIX / "etc/systemd/system"
NGINX = PREFIX / "etc/nginx/conf.d" / f"{ID}.conf"
CERTS = (PREFIX / "etc/letsencrypt/live" / CLIENT["domain"], PREFIX / "etc/nginx/ssl" / ID)
ACME = PREFIX / "var/www" / f"{ID}-acme"
SERVICE = f"{ID}-backend"
CODE = ("app", "scripts", "requirements.txt")
# 线上服务器共 1.6G 内存、没有 swap；后端平时占 150 到 190 MB
MAX_MEMORY_MB = 400
MIN_MEMORY_MB = 450
MIN_DISK_MB = 2000
KEEP_BACKUPS = 14


SECRETS = (
    ("WX_APP_SECRET", "客户小程序的 AppSecret"),
    ("TTLOCK_CLIENT_ID", "通通锁开放平台应用的 client_id"),
    ("TTLOCK_CLIENT_SECRET", "通通锁开放平台应用的 client_secret"),
    ("TTLOCK_USERNAME", "管理客户门锁的通通锁账号"),
    ("TTLOCK_PASSWORD", "这个通通锁账号的密码"),
)


class Stop(Exception):
    pass


def say(text):
    print(text, flush=True)


def run(*cmd, **kwargs):
    result = subprocess.run([str(c) for c in cmd], capture_output=True, text=True, **kwargs)
    if result.returncode:
        raise Stop(f"命令失败：{' '.join(map(str, cmd))}\n{(result.stdout + result.stderr)[-3000:]}")
    return result.stdout


def read_env(path):
    values = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.split("=", 1)
                values[key.strip()] = value.strip().strip("\"'")
    return values


def zxd_redis_url():
    return read_env(ZXD_ENV).get("REDIS_URL") or "redis://localhost:6379/0"


def client_redis_url():
    """和知行岛用同一个 Redis，换一个分库；门锁令牌、锁和缓存就不会串。"""
    base = re.sub(r"/\d*$", "", zxd_redis_url().split("?")[0])
    return f"{base}/{CLIENT['redisDb']}"


def redis_db(url):
    match = re.search(r"://[^/]*/(\d+)", url)
    return int(match.group(1)) if match else 0


def redis_keys(url):
    """分库里已有多少数据；这台机器上的 AI 精批等服务可能也在用 Redis。"""
    import redis

    client = redis.from_url(url, socket_connect_timeout=2, socket_timeout=2)
    try:
        return client.dbsize()
    finally:
        client.close()


def port_busy():
    with socket.socket() as s:
        s.settimeout(1)
        return s.connect_ex(("127.0.0.1", CLIENT["port"])) == 0


def available_memory_mb():
    text = Path("/proc/meminfo").read_text()
    return int(re.search(r"MemAvailable:\s+(\d+)", text).group(1)) // 1024


def other_nginx_uses_domain():
    pattern = re.compile(rf"server_name[^;]*(?<![\w.-]){re.escape(CLIENT['domain'])}(?![\w.-])")
    for folder in ("conf.d", "sites-enabled"):
        for path in sorted((PREFIX / "etc/nginx" / folder).glob("*")):
            if path != NGINX and path.is_file() and pattern.search(path.read_text(errors="replace")):
                return path
    return None


def problems():
    found = []
    first = not ENV.is_file()
    if ID.startswith("zxd"):
        found.append("客户 id 不能以 zxd 开头")
    if ROOT.exists() and not (ROOT / "client.json").is_file():
        found.append(f"{ROOT} 已存在，但不是本工具建的，请换一个客户 id")
    if first and (UNITS / f"{SERVICE}.service").exists():
        found.append(f"已经有名为 {SERVICE} 的服务")
    if first and port_busy():
        found.append(f"端口 {CLIENT['port']} 已被占用，请在客户配置里换一个")
    if first and available_memory_mb() < MIN_MEMORY_MB:
        found.append(f"可用内存只有 {available_memory_mb()} MB，至少要 {MIN_MEMORY_MB} MB")
    place = ROOT if ROOT.exists() else PREFIX
    free = shutil.disk_usage(place).free // 1024 // 1024
    if free < MIN_DISK_MB:
        found.append(f"磁盘只剩 {free} MB，至少要 {MIN_DISK_MB} MB")
    url = read_env(ENV).get("REDIS_URL") or client_redis_url()
    if redis_db(url) == redis_db(zxd_redis_url()):
        found.append("客户和知行岛用了同一个 Redis 分库，请改客户的 redisDb")
    elif first:
        try:
            if redis_keys(url):
                found.append(f"Redis 分库 {redis_db(url)} 已经有别的服务在用，请换一个 redisDb")
        except Exception as error:
            found.append(f"连不上 Redis：{error.__class__.__name__}")
    clash = other_nginx_uses_domain()
    if clash:
        found.append(f"{CLIENT['domain']} 已经写在 {clash} 里")
    return found


def check():
    found = problems()
    for text in found:
        say(f"[不通过] {text}")
    say(f"可用内存 {available_memory_mb()} MB，客户后端最多用 {MAX_MEMORY_MB} MB")
    if found:
        raise Stop("检查没有通过，什么都没有改")
    say("[通过] 可以安装，和知行岛没有冲突")


def write(path, text, mode=0o644):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".new")
    temp.touch(mode=mode)
    temp.write_text(text, encoding="utf-8")
    os.chmod(temp, mode)
    os.replace(temp, path)


def managed_env():
    """每次安装都按客户配置更新；其他设置和密钥保留服务器上的。"""
    origin = f"https://{CLIENT['domain']}"
    return {
        "BRAND_NAME": CLIENT["brandName"],
        "BRAND_FULL_NAME": CLIENT["fullName"],
        "ASSISTANT_NAME": CLIENT["assistantName"],
        "INVITE_CODE_PREFIX": CLIENT["invitePrefix"],
        "BASE_URL": origin,
        "CORS_ORIGINS": origin,
        "WX_APPID": CLIENT["appId"],
        "CUSTOMER_UNLOCK_MODE": "remote" if CLIENT["door"] == "gateway" else "ble",
        "TTLOCK_REMOTE_UNLOCK_ENABLED": "true" if CLIENT["door"] == "gateway" else "false",
    }


def first_env():
    features = CLIENT.get("features") or {}
    flag = lambda key: "true" if features.get(key) else "false"  # noqa: E731
    values = {
        "APP_ENV": "production",
        "PRE_WECHAT_LAUNCH": "false",
        "SECRET_KEY": secrets.token_hex(32),
        "ADMIN_USERNAME": "admin",
        "ADMIN_PASSWORD": secrets.token_urlsafe(12),
        "DATABASE_URL": "sqlite:///./app.db",
        "REDIS_URL": client_redis_url(),
        "KNOWLEDGE_FILE": "./data/knowledge.md",
        "FEATURE_STUDY_ASSISTANT": flag("studyAssistant"),
        "FEATURE_MARKETPLACE": flag("marketplace"),
        "WX_CONTENT_SECURITY_ENABLED": "true",
        "COUPON_PROVIDER": "auto",
        **managed_env(),
    }
    blanks = """
# 以下都填客户自己的，不要填知行岛的。改完后重新运行 manage.py install
WX_APP_SECRET=
WX_PAY_MCHID=
WX_PAY_SERIAL_NO=
WX_PAY_API_V3_KEY=
WX_PAY_CERT_PATH=./certs/apiclient_cert.pem
WX_PAY_KEY_PATH=./certs/apiclient_key.pem
WX_PAY_PUBLIC_KEY_PATH=./certs/pub_key.pem
WX_PAY_PUBLIC_KEY_ID=
TTLOCK_CLIENT_ID=
TTLOCK_CLIENT_SECRET=
TTLOCK_USERNAME=
TTLOCK_PASSWORD=
MEITUAN_CLIENT_ID=
MEITUAN_SECRET=
MEITUAN_SHOP_ID=
YUNFEI_APP_ID=
YUNFEI_APP_SECRET=
"""
    return "".join(f"{k}={v}\n" for k, v in values.items()) + blanks


def updated_env():
    lines, left = [], managed_env()
    for line in ENV.read_text(encoding="utf-8-sig").splitlines():
        key = line.split("=", 1)[0].strip()
        lines.append(f"{key}={left.pop(key)}" if key in left else line)
    return "\n".join(lines + [f"{k}={v}" for k, v in left.items()]) + "\n"


def fill_secrets():
    """密钥只在服务器上输入，不显示、不打印。微信支付的证书和密钥要另外放。"""
    if os.geteuid() != 0:
        raise Stop("请用 root 运行")
    if not sys.stdin.isatty():
        raise Stop("要本人在服务器终端里运行，才能输入密钥")
    if not ENV.is_file():
        raise Stop("还没有安装，请先运行 install")
    now, new = read_env(ENV), {}
    say("粘贴后按回车；屏幕上不会显示内容。不改的直接按回车。")
    for key, label in SECRETS:
        value = getpass.getpass(f"{label}（{'已填' if now.get(key) else '未填'}）：").strip()
        if not value:
            continue
        if "${" in value or not value.isprintable():
            raise Stop(f"{label}里有不能识别的字符，什么都没有保存")
        new[key] = value
        say(f"  收到 {len(value)} 个字符")
    if not new:
        say("没有改动")
        return
    escaped = {k: "'" + v.replace("\\", "\\\\").replace("'", "\\'") + "'" for k, v in new.items()}
    lines = []
    for line in ENV.read_text(encoding="utf-8-sig").splitlines():
        key = line.split("=", 1)[0].strip()
        lines.append(f"{key}={escaped.pop(key)}" if key in escaped else line)
    write(ENV, "\n".join(lines + [f"{k}={v}" for k, v in escaped.items()]) + "\n", 0o600)
    shutil.chown(ENV, ID, ID)
    run("systemctl", "restart", SERVICE)
    checks = healthy()
    if checks is None or checks["database"] != "ok" or checks["redis"] != "ok":
        raise Stop(f"已保存，但客户后端没有正常启动。用 journalctl -u {SERVICE} -n 50 看原因")
    say(f"已保存 {len(new)} 项，客户后端已重启")


def service_unit():
    return f"""[Unit]
Description={CLIENT['fullName']} backend
After=network.target redis-server.service redis.service

[Service]
User={ID}
WorkingDirectory={BACKEND}
Environment=PYTHONPATH={BACKEND} TZ=Asia/Shanghai
ExecStart={BACKEND}/venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port {CLIENT['port']} --workers 1 --proxy-headers
Restart=on-failure
RestartSec=5
# 客户的系统再忙也不能拖慢知行岛
MemoryMax={MAX_MEMORY_MB}M
CPUWeight=50
NoNewPrivileges=true
PrivateTmp=true

[Install]
WantedBy=multi-user.target
"""


def backup_units():
    service = f"""[Unit]
Description={CLIENT['fullName']} database backup

[Service]
Type=oneshot
ExecStart={BACKEND}/venv/bin/python {ROOT}/manage.py backup
"""
    timer = """[Unit]
Description=Daily database backup

[Timer]
OnCalendar=*-*-* 04:20:00
Persistent=true

[Install]
WantedBy=timers.target
"""
    return service, timer


def certificate():
    return next((d for d in CERTS if (d / "fullchain.pem").is_file() and (d / "privkey.pem").is_file()), None)


def nginx_conf(cert):
    http = f"""# {CLIENT['fullName']}，由 manage.py 生成
server {{
    listen 80;
    server_name {CLIENT['domain']};
    location /.well-known/acme-challenge/ {{
        root {ACME};
    }}
    location / {{
        {'return 301 https://$host$request_uri' if cert else 'return 503'};
    }}
}}
"""
    if not cert:
        return http
    return http + f"""
server {{
    listen 443 ssl;
    server_name {CLIENT['domain']};
    ssl_certificate {cert}/fullchain.pem;
    ssl_certificate_key {cert}/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    client_max_body_size 10m;

    root {ROOT}/admin;
    index index.html;

    location ~ ^/(api|static)/ {{
        proxy_pass http://127.0.0.1:{CLIENT['port']};
        proxy_http_version 1.1;
        proxy_connect_timeout 10s;
        proxy_read_timeout 90s;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
    }}

    location /assets/ {{
        expires 1y;
    }}

    location / {{
        add_header Cache-Control "no-cache";
        try_files $uri $uri/ /index.html;
    }}
}}
"""


def ensure_user():
    try:
        pwd.getpwnam(ID)
    except KeyError:
        run("useradd", "--system", "--no-create-home", "--shell", "/usr/sbin/nologin", ID)


def backup():
    if not DB.is_file():
        say("还没有数据库，不用备份")
        return None
    BACKUPS.mkdir(parents=True, exist_ok=True)
    os.chmod(BACKUPS, 0o700)
    target = BACKUPS / f"app-{datetime.now():%Y%m%d-%H%M%S}.db"
    source = sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=30)
    copy = sqlite3.connect(target)
    try:
        source.backup(copy)
        state = copy.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        copy.close()
        source.close()
    os.chmod(target, 0o600)
    if state != "ok":
        raise Stop(f"数据库备份检查不通过：{state}")
    for old in sorted(BACKUPS.glob("app-*.db"))[:-KEEP_BACKUPS]:
        old.unlink()
    say(f"数据库已备份到 {target}")
    return target


def healthy():
    url = f"http://127.0.0.1:{CLIENT['port']}/health"
    for _ in range(40):
        try:
            with urllib.request.urlopen(url, timeout=3) as response:
                return json.load(response)["checks"]
        except urllib.error.HTTPError as error:
            # 没填 AppSecret 等情况会返回 503，但服务已经起来了
            return json.load(error)["checks"]
        except Exception:
            time.sleep(1)
    return None


def as_client(*cmd):
    env = {"PATH": os.environ["PATH"], "PYTHONPATH": str(BACKEND), "TZ": "Asia/Shanghai"}
    return run("runuser", "-u", ID, "--", *cmd, cwd=BACKEND, env=env)


def place_code(source, target):
    for name in CODE:
        old, new = target / name, source / name
        if old.is_dir():
            shutil.rmtree(old)
        elif old.exists():
            old.unlink()
        if new.is_dir():
            shutil.copytree(new, old, ignore=shutil.ignore_patterns("__pycache__"))
        elif new.exists():
            shutil.copy2(new, old)


def install():
    if os.geteuid() != 0:
        raise Stop("请用 root 运行")
    os.umask(0o022)
    check()
    first = not ENV.is_file()
    ensure_user()
    for folder in ("certs", "data", "uploads"):
        (BACKEND / folder).mkdir(parents=True, exist_ok=True)
    write(ENV, first_env() if first else updated_env(), 0o600)

    venv = BACKEND / "venv"
    if not (venv / "bin/python").exists():
        say("建立 Python 环境，第一次要几分钟")
        run(sys.executable, "-m", "venv", venv)
    say("安装依赖")
    run(venv / "bin/python", "-m", "pip", "install", "-q", "-r", HERE / "backend/requirements.txt")

    previous = ROOT / "previous"
    if not first:
        run("systemctl", "stop", SERVICE)
        backup()
        if previous.exists():
            shutil.rmtree(previous)
        previous.mkdir()
        place_code(BACKEND, previous)
        shutil.copytree(ROOT / "admin", previous / "admin")
    try:
        place_code(HERE / "backend", BACKEND)
        # 代码归 root；数据、.env 和证书归客户的系统用户，别的普通用户读不到
        for path in [BACKEND, ENV, *(p for f in ("certs", "data", "uploads") for p in (BACKEND / f, *(BACKEND / f).rglob("*")))]:
            shutil.chown(path, ID, ID)
        os.chmod(BACKEND, 0o750)
        os.chmod(BACKEND / "certs", 0o700)
        as_client(venv / "bin/python", "scripts/init_production.py")
        write(UNITS / f"{SERVICE}.service", service_unit())
        run("systemctl", "daemon-reload")
        run("systemctl", "enable", SERVICE)
        run("systemctl", "restart", SERVICE)
        checks = healthy()
        if checks is None or checks["database"] != "ok" or checks["redis"] != "ok":
            raise Stop(f"客户后端没有正常启动：{checks}。用 journalctl -u {SERVICE} -n 50 看原因")
        admin = ROOT / "admin"
        if admin.exists():
            shutil.rmtree(admin)
        shutil.copytree(HERE / "admin", admin)
    except Exception:
        if not first:
            say("更新失败，退回上一版代码（数据库不动）")
            run("systemctl", "stop", SERVICE)
            place_code(previous, BACKEND)
            if (ROOT / "admin").exists():
                shutil.rmtree(ROOT / "admin")
            shutil.copytree(previous / "admin", ROOT / "admin")
            run("systemctl", "start", SERVICE)
        raise

    if HERE != ROOT:
        shutil.copy2(HERE / "manage.py", ROOT / "manage.py")
        shutil.copy2(HERE / "client.json", ROOT / "client.json")
    service, timer = backup_units()
    write(UNITS / f"{ID}-backup.service", service)
    write(UNITS / f"{ID}-backup.timer", timer)
    run("systemctl", "daemon-reload")
    run("systemctl", "enable", "--now", f"{ID}-backup.timer")
    say(f"客户后端已启动，端口 {CLIENT['port']}，检查结果：{checks}")
    setup_nginx()
    if first:
        say(f"后台账号和密码在 {ENV} 的 ADMIN_USERNAME、ADMIN_PASSWORD，门店默认停业")


def setup_nginx():
    cert = certificate()
    ACME.mkdir(parents=True, exist_ok=True)
    old = NGINX.read_text(encoding="utf-8") if NGINX.is_file() else None
    write(NGINX, nginx_conf(cert))
    try:
        run("nginx", "-t")
        if str(NGINX) not in run("nginx", "-T"):
            raise Stop(f"Nginx 没有读取 {NGINX}，请检查 nginx.conf 里的 include")
    except Stop:
        # 立刻恢复，不影响正在运行的知行岛网站
        if old is None:
            NGINX.unlink()
        else:
            write(NGINX, old)
        raise
    run("systemctl", "reload", "nginx")
    if cert:
        say(f"网址已生效：https://{CLIENT['domain']}")
    else:
        say(f"还没有证书。先把 {CLIENT['domain']} 解析到这台服务器，再用网页验证申请证书，验证目录是 {ACME}")
        say(f"证书放在 {CERTS[0]}/ 或 {CERTS[1]}/，文件名 fullchain.pem 和 privkey.pem，然后再运行一次 install")


def main():
    commands = {"check": check, "install": install, "secrets": fill_secrets, "backup": backup}
    if len(sys.argv) != 2 or sys.argv[1] not in commands:
        print(__doc__)
        return 2
    try:
        commands[sys.argv[1]]()
    except Stop as error:
        say(f"已停止：{error}")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
