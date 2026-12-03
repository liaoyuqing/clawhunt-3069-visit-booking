"""迁移用例：alembic upgrade/downgrade 与模型元数据的一致性。"""

from __future__ import annotations

import os
import pathlib

import pytest
import sqlalchemy as sa
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext

from app.models import Base

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]

MODEL_TABLES = {"visit_slot", "visit_booking", "visit_booking_no_seq"}


def _config(url: str) -> Config:
    cfg = Config(str(REPO_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(REPO_ROOT / "alembic"))
    # configparser 做 % 插值，连接串里的百分号需转义后再注入。
    cfg.set_main_option("sqlalchemy.url", url.replace("%", "%%"))
    return cfg


@pytest.fixture()
def migrated_url(tmp_path) -> str:
    url = f"sqlite:///{(tmp_path / 'mig.db').as_posix()}"
    command.upgrade(_config(url), "head")
    return url


def test_upgrade_creates_all_tables(migrated_url: str) -> None:
    engine = sa.create_engine(migrated_url)
    try:
        names = set(sa.inspect(engine).get_table_names())
    finally:
        engine.dispose()
    assert MODEL_TABLES <= names
    assert "alembic_version" in names


def test_migrated_columns_match_models(migrated_url: str) -> None:
    engine = sa.create_engine(migrated_url)
    try:
        inspector = sa.inspect(engine)
        for table in sorted(MODEL_TABLES):
            db_columns = {column["name"] for column in inspector.get_columns(table)}
            model_columns = {column.name for column in Base.metadata.tables[table].columns}
            assert db_columns == model_columns, f"{table} 列不一致"
    finally:
        engine.dispose()


def test_no_drift_between_migration_and_metadata(migrated_url: str) -> None:
    """迁移建出的库与模型元数据比对：不允许出现建表/加列级的漂移。"""
    engine = sa.create_engine(migrated_url)
    try:
        with engine.connect() as connection:
            context = MigrationContext.configure(connection)
            diffs = compare_metadata(context, Base.metadata)
    finally:
        engine.dispose()
    structural = [
        diff
        for diff in diffs
        if not isinstance(diff, tuple)
        or diff[0] not in {"add_index", "remove_index", "add_constraint", "remove_constraint"}
    ]
    assert structural == [], f"迁移与模型存在结构漂移：{structural}"


@pytest.mark.parametrize(
    "fragment",
    [
        "visitor_count BETWEEN 1 AND 5",
        "length(note) <= 200",
        "length(verify_code) = 6",
        "purpose IN ('office', 'event', 'membership', 'other')",
        "status IN ('pending', 'confirmed', 'rescheduled', 'cancelled', 'checked_in', 'no_show')",
        "source IN ('site', 'mini', 'front_desk')",
    ],
)
def test_booking_check_constraints_exist(migrated_url: str, fragment: str) -> None:
    engine = sa.create_engine(migrated_url)
    try:
        with engine.connect() as connection:
            ddl = connection.execute(
                sa.text("SELECT sql FROM sqlite_master WHERE type='table' AND name='visit_booking'")
            ).scalar_one()
    finally:
        engine.dispose()
    assert fragment.lower() in ddl.lower()


@pytest.mark.parametrize(
    "fragment",
    [
        "capacity >= 1",
        "booked_count >= 0",
        "booked_count <= capacity",
        "end_time > start_time",
        "status IN ('open', 'closed')",
    ],
)
def test_slot_check_constraints_exist(migrated_url: str, fragment: str) -> None:
    engine = sa.create_engine(migrated_url)
    try:
        with engine.connect() as connection:
            ddl = connection.execute(
                sa.text("SELECT sql FROM sqlite_master WHERE type='table' AND name='visit_slot'")
            ).scalar_one()
    finally:
        engine.dispose()
    assert fragment.lower() in ddl.lower()


def test_partial_unique_index_for_active_mobile(migrated_url: str) -> None:
    engine = sa.create_engine(migrated_url)
    try:
        with engine.connect() as connection:
            ddl = connection.execute(
                sa.text(
                    "SELECT sql FROM sqlite_master WHERE type='index' "
                    "AND name='uq_visit_booking_active_mobile'"
                )
            ).scalar_one()
    finally:
        engine.dispose()
    assert "where" in ddl.lower()
    assert "status" in ddl.lower()


def test_unique_booking_no_index_exists(migrated_url: str) -> None:
    engine = sa.create_engine(migrated_url)
    try:
        names = {
            index["name"] for index in sa.inspect(engine).get_indexes("visit_booking")
        }
        uniques = {
            constraint["name"]
            for constraint in sa.inspect(engine).get_unique_constraints("visit_booking")
        }
    finally:
        engine.dispose()
    assert "uq_visit_booking_no" in names | uniques


def test_downgrade_removes_every_table(migrated_url: str) -> None:
    command.downgrade(_config(migrated_url), "base")
    engine = sa.create_engine(migrated_url)
    try:
        names = set(sa.inspect(engine).get_table_names())
    finally:
        engine.dispose()
    assert names & MODEL_TABLES == set()


def test_upgrade_after_downgrade_is_repeatable(migrated_url: str) -> None:
    command.downgrade(_config(migrated_url), "base")
    command.upgrade(_config(migrated_url), "head")
    engine = sa.create_engine(migrated_url)
    try:
        names = set(sa.inspect(engine).get_table_names())
    finally:
        engine.dispose()
    assert MODEL_TABLES <= names
# --- PostgreSQL 16 实库迁移（仅在 TEST_DATABASE_URL 指向 PG 时运行）---------------------------

PG_URL = os.environ.get("TEST_DATABASE_URL", "").strip()
PG_MIG_SCHEMA = "clawhunt_3069_mig"


def _pg_url(schema: str) -> str:
    option = "-c%20search_path%3D" + schema
    separator = "&" if "?" in PG_URL else "?"
    return f"{PG_URL}{separator}options={option}"


@pytest.mark.skipif(
    not PG_URL.startswith("postgresql"),
    reason="需要 TEST_DATABASE_URL 指向 PostgreSQL 16 才会跑实库迁移用例",
)
def test_postgres_migration_upgrade_and_downgrade() -> None:
    admin = sa.create_engine(PG_URL, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(sa.text(f'DROP SCHEMA IF EXISTS "{PG_MIG_SCHEMA}" CASCADE'))
        connection.execute(sa.text(f'CREATE SCHEMA "{PG_MIG_SCHEMA}"'))
    url = _pg_url(PG_MIG_SCHEMA)
    try:
        command.upgrade(_config(url), "head")
        engine = sa.create_engine(url)
        try:
            inspector = sa.inspect(engine)
            names = set(inspector.get_table_names())
            assert MODEL_TABLES <= names
            for table in sorted(MODEL_TABLES):
                db_columns = {column["name"] for column in inspector.get_columns(table)}
                model_columns = {
                    column.name for column in Base.metadata.tables[table].columns
                }
                assert db_columns == model_columns, f"{table} 列不一致"
            indexes = {index["name"] for index in inspector.get_indexes("visit_booking")}
            assert "uq_visit_booking_active_mobile" in indexes
        finally:
            engine.dispose()

        command.downgrade(_config(url), "base")
        engine = sa.create_engine(url)
        try:
            remaining = set(sa.inspect(engine).get_table_names())
        finally:
            engine.dispose()
        assert remaining & MODEL_TABLES == set()
    finally:
        with admin.connect() as connection:
            connection.execute(sa.text(f'DROP SCHEMA IF EXISTS "{PG_MIG_SCHEMA}" CASCADE'))
        admin.dispose()
