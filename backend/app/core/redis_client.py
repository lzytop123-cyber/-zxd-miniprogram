import json
import threading
import time
from typing import Any


class MemoryRedis:
    def __init__(self):
        self._store: dict[str, tuple[str, float | None]] = {}
        self._lock = threading.Lock()

    def get(self, key: str):
        item = self._store.get(key)
        if not item:
            return None
        value, expire_at = item
        if expire_at and time.time() > expire_at:
            self._store.pop(key, None)
            return None
        return value

    def set(self, key: str, value: str, nx: bool = False, ex: int | None = None):
        with self._lock:
            if nx and self.get(key) is not None:
                return False
            expire_at = time.time() + ex if ex else None
            self._store[key] = (value, expire_at)
            return True

    def setex(self, key: str, seconds: int, value: str):
        self._store[key] = (value, time.time() + seconds)

    def incr(self, key: str) -> int:
        with self._lock:
            count = int(self.get(key) or 0) + 1
            expire_at = self._store[key][1] if key in self._store else None
            self._store[key] = (str(count), expire_at)
            return count

    def expire(self, key: str, seconds: int):
        if key in self._store:
            self._store[key] = (self._store[key][0], time.time() + seconds)

    def delete(self, key: str):
        self._store.pop(key, None)


_memory_redis = MemoryRedis()
_redis_client = None


def get_redis():
    global _redis_client
    if _redis_client is not None:
        return _redis_client
    try:
        import redis

        client = redis.from_url(settings.redis_url, decode_responses=True, socket_connect_timeout=1)
        client.ping()
        _redis_client = client
    except Exception:
        _redis_client = _memory_redis
    return _redis_client


from app.core.config import settings  # noqa: E402


def cache_get(key: str) -> Any | None:
    client = get_redis()
    value = client.get(key)
    if value is None:
        return None
    try:
        return json.loads(value)
    except json.JSONDecodeError:
        return value


def cache_set(key: str, value: Any, expire_seconds: int | None = None) -> None:
    client = get_redis()
    payload = json.dumps(value, default=str) if not isinstance(value, str) else value
    if expire_seconds:
        client.setex(key, expire_seconds, payload)
    else:
        client.set(key, payload)


def cache_delete(key: str) -> None:
    get_redis().delete(key)


class RedisLock:
    def __init__(self, key: str, expire: int = 5, wait: float = 0):
        self.key = key
        self.expire = expire
        # 锁被占用时最多等待的秒数；会阻塞当前线程，不要在事件循环里使用
        self.wait = wait
        self.acquired = False

    def __enter__(self):
        client = get_redis()
        deadline = time.monotonic() + self.wait
        while True:
            self.acquired = bool(client.set(self.key, "1", nx=True, ex=self.expire))
            if self.acquired or time.monotonic() >= deadline:
                return self
            time.sleep(0.02)

    def __exit__(self, exc_type, exc_val, exc_tb):
        if self.acquired:
            get_redis().delete(self.key)
