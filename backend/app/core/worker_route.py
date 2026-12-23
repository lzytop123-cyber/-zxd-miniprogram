"""让会等数据库锁或外部接口的 async 路由在工作线程里执行。

后端只有一个事件循环。数据库驱动是同步的：在事件循环里等行锁时，持锁的那个请求也得不到
执行机会去提交或回滚，只能一起等到 innodb_lock_wait_timeout（默认 50 秒），期间所有用户都打不开。
"""
import asyncio
import inspect
from functools import wraps


def in_worker(register):
    """用法：把 ``@router.post(...)`` 写成 ``@in_worker(router.post(...))``，函数本身不变。"""

    def decorator(func):
        @wraps(func)
        def endpoint(*args, **kwargs):
            db = kwargs.get("db")
            try:
                return asyncio.run(func(*args, **kwargs))
            except BaseException:
                # 立刻放开行锁，不等请求收尾
                if db is not None:
                    db.rollback()
                raise

        # 去掉 __wrapped__，否则框架会把它当成协程函数放回事件循环执行
        endpoint.__signature__ = inspect.signature(func, eval_str=True)
        del endpoint.__wrapped__
        register(endpoint)
        return func

    return decorator
