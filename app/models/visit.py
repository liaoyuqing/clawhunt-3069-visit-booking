"""参观预约相关表：可约时段 visit_slot 与预约单 visit_booking。"""

from __future__ import annotations

import datetime as dt
import uuid
from enum import StrEnum

import sqlalchemy as sa
from sqlalchemy import (
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Time,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.domain.booking_state import BookingStatus
from app.models.base import Base, TimestampMixin

NOTE_MAX_LEN = 200
VISITOR_MIN = 1
VISITOR_MAX = 5
VERIFY_CODE_LEN = 6
CAPACITY_DEFAULT = 3


class SlotStatus(StrEnum):
    """可约时段状态。"""

    OPEN = "open"
    CLOSED = "closed"


class Purpose(StrEnum):
    """参观目的。"""

    OFFICE = "office"
    EVENT = "event"
    MEMBERSHIP = "membership"
    OTHER = "other"


class BookingSource(StrEnum):
    """预约来源渠道。"""

    SITE = "site"
    MINI = "mini"
    FRONT_DESK = "front_desk"


def enum_column(enum_cls: type[StrEnum], name: str, length: int = 16) -> sa.Enum:
    """非原生枚举：落 VARCHAR + CHECK，SQLite 与 PostgreSQL 行为一致。"""
    return sa.Enum(
        enum_cls,
        name=name,
        native_enum=False,
        create_constraint=True,
        length=length,
        validate_strings=True,
        values_callable=lambda cls: [member.value for member in cls],
    )


class VisitSlot(Base, TimestampMixin):
    """可约时段：某天某个时间段可供若干组客户参观。"""

    __tablename__ = "visit_slot"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    visit_date: Mapped[dt.date] = mapped_column("date", Date, nullable=False)
    start_time: Mapped[dt.time] = mapped_column(Time, nullable=False)
    end_time: Mapped[dt.time] = mapped_column(Time, nullable=False)
    capacity: Mapped[int] = mapped_column(
        Integer,
        nullable=False,
        default=CAPACITY_DEFAULT,
        server_default=text(str(CAPACITY_DEFAULT)),
    )
    booked_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    space_scope: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[SlotStatus] = mapped_column(
        enum_column(SlotStatus, "visit_slot_status"),
        nullable=False,
        default=SlotStatus.OPEN,
        server_default=text("'open'"),
    )

    bookings: Mapped[list["VisitBooking"]] = relationship(
        back_populates="slot", lazy="selectin", order_by="VisitBooking.created_at"
    )

    __table_args__ = (
        CheckConstraint("capacity >= 1", name="visit_slot_capacity_min"),
        CheckConstraint("booked_count >= 0", name="visit_slot_booked_min"),
        CheckConstraint(
            "booked_count <= capacity", name="visit_slot_booked_within_capacity"
        ),
        CheckConstraint("end_time > start_time", name="visit_slot_time_order"),
    )

    @property
    def remaining(self) -> int:
        """剩余可约组数。"""
        return max(self.capacity - self.booked_count, 0)

    @property
    def is_full(self) -> bool:
        return self.booked_count >= self.capacity


class VisitBooking(Base, TimestampMixin):
    """参观预约单。mobile 列存密文，mobile_hash 为 HMAC 盲索引（查重用）。"""

    __tablename__ = "visit_booking"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    booking_no: Mapped[str] = mapped_column(String(20), nullable=False)
    slot_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("visit_slot.id", ondelete="RESTRICT"),
        nullable=False,
    )
    visitor_name: Mapped[str] = mapped_column(String(64), nullable=False)
    mobile_ciphertext: Mapped[str] = mapped_column("mobile", String(255), nullable=False)
    mobile_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    company_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    visitor_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    interest_space_slug: Mapped[str | None] = mapped_column(String(64), nullable=True)
    purpose: Mapped[Purpose] = mapped_column(
        enum_column(Purpose, "visit_booking_purpose"),
        nullable=False,
        default=Purpose.OFFICE,
    )
    note: Mapped[str | None] = mapped_column(String(NOTE_MAX_LEN), nullable=True)
    status: Mapped[BookingStatus] = mapped_column(
        enum_column(BookingStatus, "visit_booking_status"),
        nullable=False,
        default=BookingStatus.PENDING,
        server_default=text("'pending'"),
    )
    verify_code: Mapped[str] = mapped_column(String(VERIFY_CODE_LEN), nullable=False)
    manage_token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    source: Mapped[BookingSource] = mapped_column(
        enum_column(BookingSource, "visit_booking_source"),
        nullable=False,
        default=BookingSource.SITE,
    )
    consent_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    cancelled_reason: Mapped[str | None] = mapped_column(String(NOTE_MAX_LEN), nullable=True)

    slot: Mapped[VisitSlot] = relationship(back_populates="bookings", lazy="joined")

    __table_args__ = (
        CheckConstraint(
            "visitor_count BETWEEN 1 AND 5", name="visit_booking_visitor_count_range"
        ),
        CheckConstraint(
            "length(note) <= 200", name="visit_booking_note_len"
        ),
        CheckConstraint(
            "length(cancelled_reason) <= 200", name="visit_booking_cancel_reason_len"
        ),
        CheckConstraint(
            "length(verify_code) = 6", name="visit_booking_verify_code_len"
        ),
    )


class VisitBookingNoSeq(Base):
    """预约号日序号表：booking_no = VB + yyyymmdd + 4 位日序号。"""

    __tablename__ = "visit_booking_no_seq"

    seq_date: Mapped[dt.date] = mapped_column(Date, primary_key=True)
    last_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    updated_at: Mapped[dt.datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=sa.func.now()
    )
    __table_args__ = (
        CheckConstraint("last_seq >= 1", name="visit_booking_no_seq_min"),
    )


Index(
    "uq_visit_slot_window",
    VisitSlot.site_id,
    VisitSlot.visit_date,
    VisitSlot.start_time,
    VisitSlot.space_scope,
    unique=True,
)
Index("ix_visit_slot_site_date", VisitSlot.site_id, VisitSlot.visit_date)
Index("uq_visit_booking_no", VisitBooking.booking_no, unique=True)
Index(
    "ix_visit_booking_mobile_hash",
    VisitBooking.org_id,
    VisitBooking.mobile_hash,
)
Index(
    "uq_visit_booking_active_mobile",
    VisitBooking.org_id,
    VisitBooking.mobile_hash,
    VisitBooking.slot_id,
    unique=True,
    sqlite_where=text("status IN ('pending', 'confirmed', 'rescheduled', 'checked_in')"),
    postgresql_where=text("status IN ('pending', 'confirmed', 'rescheduled', 'checked_in')"),
)
Index("ix_visit_booking_slot_status", VisitBooking.slot_id, VisitBooking.status)
Index("ix_visit_booking_manage_token", VisitBooking.manage_token_hash)
