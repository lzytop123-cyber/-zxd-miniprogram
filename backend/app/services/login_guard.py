"""后台登录失败限流：按来源 IP + 账号计数，另对单个 IP 设总量上限。"""

from __future__ import annotations

import hashlib
import logging

from fastapi import HTTPException, Request

from app.core.redis_client import get_redis

logger = logging.getLogger(__name__)

WINDOW_SECONDS = 15 * 60
MAX_PER_ACCOUNT = 5
MAX_PER_IP = 30


def _client_ip(request: Request) -> str:
    # X-Real-IP 由 nginx 用真实来源地址覆盖；X-Forwarded-For 可由客户端伪造，不能用于限流
    return (request.headers.get("x-real-ip") or "").strip() or (
        request.client.host if request.client else "unknown"
    )


def _account_key(ip: str, username: str) -> str:
    # 与 MySQL 默认排序规则一致地忽略大小写，防止变换写法绕过
    digest = hashlib.sha256(username.strip().lower().encode()).hexdigest()[:32]
    return f"admin_login:account:{ip}:{digest}"


def _hit(client, key: str) -> int:
    client.set(key, "0", nx=True, ex=WINDOW_SECONDS)
    count = int(client.incr(key))
    if count == 1:
        client.expire(key, WINDOW_SECONDS)
    return count


def check_login_attempt(request: Request, username: str) -> None:
    """验证密码之前计数，超过上限直接拒绝。缓存不可用时不阻断登录。"""
    ip = _client_ip(request)
    try:
        client = get_redis()
        blocked = _hit(client, _account_key(ip, username)) > MAX_PER_ACCOUNT
        blocked = _hit(client, f"admin_login:ip:{ip}") > MAX_PER_IP or blocked
    except Exception:
        logger.warning("admin login rate limit unavailable", exc_info=True)
        return
    if blocked:
        raise HTTPException(status_code=429, detail="登录尝试次数过多，请 15 分钟后再试")


def clear_login_attempts(request: Request, username: str) -> None:
    try:
        get_redis().delete(_account_key(_client_ip(request), username))
    except Exception:
        logger.warning("admin login rate limit unavailable", exc_info=True)
