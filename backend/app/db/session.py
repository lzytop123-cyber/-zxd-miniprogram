from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker

from app.core.config import settings

connect_args = {}
if settings.database_url.startswith("sqlite"):
    # 写操作逐个进行，排队的请求最多等 20 秒
    connect_args = {"check_same_thread": False, "timeout": 20}

engine = create_engine(
    settings.database_url,
    pool_pre_ping=True,
    pool_recycle=3600,
    connect_args=connect_args,
)


def take_sqlite_write_lock(conn, clauseelement, multiparams, params, execution_options):
    """SQLite 没有行锁，会忽略 FOR UPDATE。改为在这一刻拿数据库写锁，其他写操作等它提交后再继续。

    已经在事务里时，说明本连接写过数据，写锁已在手上。拿到锁之后、提交之前不要请求外部接口，
    否则所有写操作都会跟着等。
    """
    if getattr(clauseelement, "_for_update_arg", None) is None:
        return
    connection = conn.connection.dbapi_connection
    if not connection.in_transaction:
        connection.execute("BEGIN IMMEDIATE")


if engine.dialect.name == "sqlite":
    event.listen(engine, "before_execute", take_sqlite_write_lock)

SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)


class Base(DeclarativeBase):
    pass


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
