"""接口出入参模型（Pydantic v2）与序列化辅助。"""

from __future__ import annotations

import datetime as dt
import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.crypto.pii import PiiCipher, mask_mobile
from app.models.visit import VisitBooking, VisitSlot
from app.services.booking import BookingResult, masked_mobile


class SlotCreateIn(BaseModel):
    """创建可约时段。"""

    model_config = ConfigDict(extra="forbid")

    org_id: uuid.UUID
    site_id: uuid.UUID
    date: dt.date
    start_time: dt.time
    end_time: dt.time
    capacity: int = Field(3, ge=1, le=50)
    space_scope: str | None = Field(None, max_length=64)

    @model_validator(mode="after")
    def _check_window(self) -> "SlotCreateIn":
        if self.end_time <= self.start_time:
            raise ValueError("结束时间必须晚于开始时间")
        return self


class SlotOut(BaseModel):
    """时段响应。"""

    id: uuid.UUID
    org_id: uuid.UUID
    site_id: uuid.UUID
    date: dt.date
    start_time: dt.time
    end_time: dt.time
    capacity: int
    booked_count: int
    remaining: int
    space_scope: str | None
    status: str


class CapacityIn(BaseModel):
    """调整容量。"""

    model_config = ConfigDict(extra="forbid")
    capacity: int = Field(ge=1, le=50)


class BookingCreateIn(BaseModel):
    """官网/小程序/前台提交预约。"""

    model_config = ConfigDict(extra="forbid")

    org_id: uuid.UUID
    site_id: uuid.UUID
    slot_id: uuid.UUID
    visitor_name: str = Field(min_length=1, max_length=64)
    mobile: str = Field(pattern=r"^1[3-9][0-9]{9}$")
    company_name: str | None = Field(None, max_length=128)
    visitor_count: int = Field(1, ge=1, le=5)
    interest_space_slug: str | None = Field(None, max_length=64)
    purpose: Literal["office", "event", "membership", "other"] = "office"
    note: str | None = Field(None, max_length=200)
    source: Literal["site", "mini", "front_desk"] = "site"
    consent_version: str | None = Field("v1.0", max_length=32)


class BookingCreatedOut(BaseModel):
    """创建成功响应：核销码与管理令牌只在此刻返回一次。"""

    booking_no: str
    status: str
    verify_code: str
    manage_token: str
    masked_mobile: str
    date: dt.date
    start_time: dt.time
    end_time: dt.time
    visitor_count: int
    purpose: str
    source: str
    created_at: dt.datetime


class BookingOut(BaseModel):
    """预约单响应（手机号始终脱敏）。"""

    booking_no: str
    status: str
    visitor_name: str
    masked_mobile: str
    company_name: str | None
    visitor_count: int
    purpose: str
    note: str | None
    source: str
    consent_version: str | None
    cancelled_reason: str | None
    date: dt.date
    start_time: dt.time
    end_time: dt.time
    allowed_next: list[str]
    created_at: dt.datetime
    updated_at: dt.datetime


class TransitionIn(BaseModel):
    """状态流转请求。"""

    model_config = ConfigDict(extra="forbid")
    target_status: Literal[
        "pending", "confirmed", "rescheduled", "cancelled", "checked_in", "no_show"
    ]
    reason: str | None = Field(None, max_length=200)
    verify_code: str | None = Field(None, pattern=r"^[0-9]{6}$")


def to_slot_out(slot: VisitSlot) -> SlotOut:
    return SlotOut(
        id=slot.id,
        org_id=slot.org_id,
        site_id=slot.site_id,
        date=slot.visit_date,
        start_time=slot.start_time,
        end_time=slot.end_time,
        capacity=slot.capacity,
        booked_count=slot.booked_count,
        remaining=slot.remaining,
        space_scope=slot.space_scope,
        status=str(slot.status.value if hasattr(slot.status, "value") else slot.status),
    )


def to_created_out(result: BookingResult, cipher: PiiCipher) -> BookingCreatedOut:
    booking = result.booking
    return BookingCreatedOut(
        booking_no=booking.booking_no,
        status=str(booking.status),
        verify_code=result.verify_code,
        manage_token=result.manage_token,
        masked_mobile=masked_mobile(booking, cipher),
        date=booking.slot.visit_date,
        start_time=booking.slot.start_time,
        end_time=booking.slot.end_time,
        visitor_count=booking.visitor_count,
        purpose=str(booking.purpose),
        source=str(booking.source),
        created_at=booking.created_at,
    )


def to_booking_out(booking: VisitBooking, cipher: PiiCipher) -> BookingOut:
    from app.domain.booking_state import allowed_targets

    return BookingOut(
        booking_no=booking.booking_no,
        status=str(booking.status),
        visitor_name=booking.visitor_name,
        masked_mobile=masked_mobile(booking, cipher),
        company_name=booking.company_name,
        visitor_count=booking.visitor_count,
        purpose=str(booking.purpose),
        note=booking.note,
        source=str(booking.source),
        consent_version=booking.consent_version,
        cancelled_reason=booking.cancelled_reason,
        date=booking.slot.visit_date,
        start_time=booking.slot.start_time,
        end_time=booking.slot.end_time,
        allowed_next=sorted(item.value for item in allowed_targets(booking.status)),
        created_at=booking.created_at,
        updated_at=booking.updated_at,
    )
