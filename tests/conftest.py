"""pytest 公共装置。

默认在临时 SQLite 文件库上运行（零依赖复现）；设置 TEST_DATABASE_URL 指向
PostgreSQL 16 时，同一套用例改跑真库（独立 schema，用完即删，不碰库内其他对象）。
"""

from __future__ import annotations

import base64
import os
from collections.abc import Iterator

import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

# 必须在导入 app 之前注入：密钥只存在于运行时环境变量，仓库内没有任何密钥字面量。
os.environ.setdefault("SITE_PII_KEY", base64.urlsafe_b64encode(os.urandom(32)).decode())

from app.crypto.pii import PiiCipher  # noqa: E402
from app.db import build_engine, make_session_factory  # noqa: E402
from app.models import Base  # noqa: E402

TEST_DATABASE_URL = os.environ.get("TEST_DATABASE_URL", "").strip()
IS_POSTGRES = TEST_DATABASE_URL.startswith("postgresql")
PG_SCHEMA = "clawhunt_3069_test"


def _with_search_path(url: str, schema: str) -> str:
    option = "-c%20search_path%3D" + schema
    separator = "&" if "?" in url else "?"
    return f"{url}{separator}options={option}"


def pytest_report_header(config) -> str:
    target = TEST_DATABASE_URL or "sqlite (temporary file, WAL)"
    return f"visit-booking test target: {target.split('@')[-1] if '@' in target else target}"


@pytest.fixture(scope="session")
def engine(tmp_path_factory) -> Iterator[Engine]:
    if IS_POSTGRES:
        admin = create_engine(TEST_DATABASE_URL, isolation_level="AUTOCOMMIT", future=True)
        with admin.connect() as conn:
            conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{PG_SCHEMA}"'))
        admin.dispose()

        created = build_engine(_with_search_path(TEST_DATABASE_URL, PG_SCHEMA))
        with created.begin() as conn:
            Base.metadata.drop_all(conn)
            Base.metadata.create_all(conn)
        try:
            yield created
        finally:
            with created.begin() as conn:
                Base.metadata.drop_all(conn)
            created.dispose()
            admin = create_engine(
                TEST_DATABASE_URL, isolation_level="AUTOCOMMIT", future=True
            )
            with admin.connect() as conn:
                conn.execute(text(f'DROP SCHEMA IF EXISTS "{PG_SCHEMA}" CASCADE'))
            admin.dispose()
    else:
        db_path = tmp_path_factory.mktemp("sqlite") / "visit.db"
        created = build_engine("sqlite:///" + str(db_path).replace("\\", "/"))
        with created.begin() as conn:
            Base.metadata.create_all(conn)
        try:
            yield created
        finally:
            created.dispose()


@pytest.fixture(scope="session")
def session_factory(engine: Engine) -> sessionmaker[Session]:
    return make_session_factory(engine)


@pytest.fixture(scope="session")
def cipher() -> PiiCipher:
    return PiiCipher.from_env()


@pytest.fixture
def db(session_factory: sessionmaker[Session]) -> Iterator[Session]:
    session = session_factory()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


@pytest.fixture(autouse=True)
def _clean_tables(engine: Engine) -> Iterator[None]:
    yield
    with engine.begin() as conn:
        for table in reversed(Base.metadata.sorted_tables):
            conn.execute(table.delete())
