"""引擎与会话工厂。

SQLite 分支的并发语义：连接进入 autocommit，事务由 SQLAlchemy 的 begin 事件显式发 BEGIN
（deferred），配合 WAL + busy_timeout=30s。写路径的第一条语句就是条件 UPDATE，因此在事务
开启时即取得写锁并排队等待，不会出现「先读后写」的锁升级冲突；纯读事务不占写锁。
生产环境一律 PostgreSQL 16，行锁语义见 services/booking.py。
"""

from __future__ import annotations

import random
import time
from collections.abc import Callable, Iterator
from typing import TypeVar

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

SQLITE_BUSY_TIMEOUT_MS = 30_000
SQLITE_LOCK_HINTS = ("database is locked", "database table is locked", "database schema is locked")
T = TypeVar("T")


def _is_sqlite(url: str) -> bool:
    return url.startswith("sqlite")


def build_engine(url: str, *, echo: bool = False) -> Engine:
    """按 URL 造引擎；SQLite 追加 WAL 与写锁前置，PostgreSQL 直接用连接池。"""
    if _is_sqlite(url):
        engine = create_engine(
            url,
            echo=echo,
            future=True,
            connect_args={"check_same_thread": False, "timeout": 30},
        )

        @event.listens_for(engine, "connect")
        def _on_connect(dbapi_connection, _record):
            dbapi_connection.isolation_level = None
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS}")
            cursor.execute("PRAGMA synchronous=NORMAL")
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

        @event.listens_for(engine, "begin")
        def _on_begin(connection):
            connection.exec_driver_sql("BEGIN")

        return engine

    return create_engine(
        url, echo=echo, future=True, pool_pre_ping=True, pool_size=10, max_overflow=5
    )


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    """会话工厂：不自动提交，事务边界由服务层控制。"""
    return sessionmaker(bind=engine, expire_on_commit=False, class_=Session)


def is_lock_error(exc: BaseException) -> bool:
    """是否 SQLite 的写锁冲突（PostgreSQL 上永不触发）。"""
    if not isinstance(exc, OperationalError):
        return False
    message = str(getattr(exc, "orig", exc)).lower()
    return any(hint in message for hint in SQLITE_LOCK_HINTS)


def run_with_retry(
    factory: sessionmaker[Session],
    work: Callable[[Session], T],
    *,
    attempts: int = 8,
    base_delay: float = 0.02,
) -> T:
    """在独立会话里执行 work 并提交；SQLite 写锁冲突时退避重试。

    PostgreSQL 上锁冲突由行锁排队解决，不会走到重试分支；SQLite 本地开发/测试时，
    并发写事务可能瞬时拿不到写锁，重试整笔事务即可，容量判定仍由条件更新保证不变式。
    """
    last_error: BaseException | None = None
    for attempt in range(attempts):
        session = factory()
        try:
            result = work(session)
            session.commit()
            return result
        except OperationalError as exc:
            session.rollback()
            if not is_lock_error(exc) or attempt == attempts - 1:
                raise
            last_error = exc
            time.sleep(base_delay * (2**attempt) + random.uniform(0, 0.01))
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
    raise last_error  # pragma: no cover - 循环必然 return 或 raise


def session_scope(factory: sessionmaker[Session]) -> Iterator[Session]:
    """脚本/测试用的短事务上下文。"""
    session = factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
