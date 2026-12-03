"""测试数据工厂：全部为虚构数据，手机号使用 138 号段占位号码。"""

from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy.orm import Session

from app.crypto.pii import PiiCipher
from app.models import SlotStatus, VisitSlot
from app.services.booking import BookingRequest, BookingResult, create_booking

ORG_ID = uuid.UUID("11111111-1111-4111-8111-111111111111")
SITE_ID = uuid.UUID("22222222-2222-4222-8222-222222222222")
OTHER_SITE_ID = uuid.UUID("33333333-3333-4333-8333-333333333333")
CREATOR_ID = uuid.UUID("44444444-4444-4444-8444-444444444444")

FICTIONAL_MOBILE = "13800000001"
FICTIONAL_NAME = "张三"
FICTIONAL_COMPANY = "示例科技（虚构）"

DEFAULT_DAY = dt.date.today() + dt.timedelta(days=3)


def make_slot(
    session: Session,
    *,
    day: dt.date | None = None,
    start: dt.time = dt.time(10, 0),
    end: dt.time = dt.time(11, 0),
    capacity: int = 3,
    space_scope: str | None = None,
    status: SlotStatus = SlotStatus.OPEN,
    site_id: uuid.UUID = SITE_ID,
    booked_count: int = 0,
) -> VisitSlot:
    slot = VisitSlot(
        org_id=ORG_ID,
        site_id=site_id,
        visit_date=day or DEFAULT_DAY,
        start_time=start,
        end_time=end,
        capacity=capacity,
        booked_count=booked_count,
        space_scope=space_scope,
        status=status,
    )
    session.add(slot)
    session.flush()
    return slot


def make_request(slot: VisitSlot, **overrides) -> BookingRequest:
    payload = {
        "org_id": ORG_ID,
        "site_id": slot.site_id,
        "slot_id": slot.id,
        "visitor_name": FICTIONAL_NAME,
        "mobile": FICTIONAL_MOBILE,
        "company_name": FICTIONAL_COMPANY,
        "visitor_count": 1,
        "interest_space_slug": "space-a",
        "purpose": "office",
        "note": "想了解工位与会议室",
        "source": "site",
        "consent_version": "v1.0",
        "created_by": CREATOR_ID,
    }
    payload.update(overrides)
    return BookingRequest(**payload)


def book(
    session: Session,
    slot: VisitSlot,
    cipher: PiiCipher,
    *,
    enforce_duplicate: bool = True,
    **overrides,
) -> BookingResult:
    """创建一张预约单；默认开启手机号查重。"""
    return create_booking(
        session,
        make_request(slot, **overrides),
        cipher,
        enforce_duplicate=enforce_duplicate,
    )
