"""预约号分配：VB + yyyymmdd + 4 位日序号（如 VB202612030001）。

并发安全：用一条原子 upsert（PostgreSQL / SQLite 均支持 ON CONFLICT DO UPDATE）在
visit_booking_no_seq 上自增并 RETURNING，天然串行化同一日期的分配，避免「先查后写」竞态。
"""

from __future__ import annotations

import datetime as dt
import re

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.visit import VisitBookingNoSeq

BOOKING_NO_PREFIX = "VB"
MAX_DAILY_SEQ = 9999
_BOOKING_NO = re.compile(r"^VB(?P<day>[0-9]{8})(?P<seq>[0-9]{4})$")


class BookingNoError(ValueError):
    """预约号相关错误。"""


class BookingNoExhaustedError(BookingNoError):
    """当日序号用尽（> 9999）。"""


def format_booking_no(day: dt.date, seq: int) -> str:
    """拼装预约号，序号不足 4 位补零。"""
    if not 1 <= seq <= MAX_DAILY_SEQ:
        raise BookingNoError(f"日序号必须在 1..{MAX_DAILY_SEQ} 之间，实际 {seq}")
    return f"{BOOKING_NO_PREFIX}{day:%Y%m%d}{seq:04d}"


def parse_booking_no(value: str) -> tuple[dt.date, int]:
    """解析预约号，返回 (日期, 序号)。"""
    matched = _BOOKING_NO.fullmatch((value or "").strip())
    if not matched:
        raise BookingNoError(f"预约号格式非法：{value!r}，应为 VB+8 位日期+4 位序号")
    day = dt.datetime.strptime(matched.group("day"), "%Y%m%d").date()
    return day, int(matched.group("seq"))


def allocate_booking_no(session: Session, day: dt.date) -> str:
    """为指定日期分配下一个预约号（调用方负责提交/回滚）。"""
    table = VisitBookingNoSeq.__table__
    dialect = session.get_bind().dialect.name

    if dialect == "postgresql":
        from sqlalchemy.dialects.postgresql import insert as dialect_insert
    elif dialect == "sqlite":
        from sqlalchemy.dialects.sqlite import insert as dialect_insert
    else:  # pragma: no cover - 仅作防御
        raise BookingNoError(f"不支持的数据库方言 {dialect}")

    statement = dialect_insert(table).values(seq_date=day, last_seq=1)
    statement = statement.on_conflict_do_update(
        index_elements=[table.c.seq_date],
        set_={"last_seq": table.c.last_seq + 1},
    ).returning(table.c.last_seq)
    seq = int(session.execute(statement).scalar_one())
    if seq > MAX_DAILY_SEQ:
        raise BookingNoExhaustedError(
            f"{day} 的预约号序号已用尽（上限 {MAX_DAILY_SEQ}），请联系前台人工处理"
        )
    return format_booking_no(day, seq)


def peek_next_seq(session: Session, day: dt.date) -> int:
    """只读查看下一序号（测试/运营看板用）。"""
    current = session.execute(
        select(VisitBookingNoSeq.last_seq).where(VisitBookingNoSeq.seq_date == day)
    ).scalar_one_or_none()
    return (current or 0) + 1
