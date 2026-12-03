"""参观预约 HTTP 接口。"""

from __future__ import annotations

import datetime as dt
import uuid

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.deps import get_cipher, get_session
from app.crypto.pii import PiiCipher
from app.domain.booking_state import allowed_targets
from app.models.visit import SlotStatus, VisitBooking, VisitSlot
from app.schemas import (
    BookingCreateIn,
    BookingCreatedOut,
    BookingOut,
    CapacityIn,
    SlotCreateIn,
    SlotOut,
    TransitionIn,
    to_booking_out,
    to_created_out,
    to_slot_out,
)
from app.services import booking as service
from app.services.booking import BookingRequest, BookingValidationError

router = APIRouter(prefix="/api/v1", tags=["visit"])


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "module": "visit-booking"}


@router.post("/visit-slots", response_model=SlotOut, status_code=status.HTTP_201_CREATED)
def create_slot(payload: SlotCreateIn, session: Session = Depends(get_session)) -> SlotOut:
    service.ensure_slot_window_free(
        session,
        site_id=payload.site_id,
        day=payload.date,
        start_time=payload.start_time,
        space_scope=payload.space_scope,
    )
    slot = VisitSlot(
        org_id=payload.org_id,
        site_id=payload.site_id,
        visit_date=payload.date,
        start_time=payload.start_time,
        end_time=payload.end_time,
        capacity=payload.capacity,
        booked_count=0,
        space_scope=(payload.space_scope or "").strip() or None,
        status=SlotStatus.OPEN,
    )
    session.add(slot)
    session.commit()
    session.refresh(slot)
    return to_slot_out(slot)


@router.get("/visit-slots", response_model=list[SlotOut])
def list_slots(
    site_id: uuid.UUID,
    date: dt.date | None = Query(None, description="按日期过滤，缺省取全部未来时段"),
    only_available: bool = False,
    limit: int = Query(50, ge=1, le=200),
    session: Session = Depends(get_session),
) -> list[SlotOut]:
    statement = select(VisitSlot).where(
        VisitSlot.site_id == site_id, VisitSlot.deleted_at.is_(None)
    )
    if date is not None:
        statement = statement.where(VisitSlot.visit_date == date)
    if only_available:
        statement = statement.where(
            VisitSlot.status == SlotStatus.OPEN,
            VisitSlot.booked_count < VisitSlot.capacity,
        )
    statement = statement.order_by(VisitSlot.visit_date, VisitSlot.start_time).limit(limit)
    slots = session.execute(statement).scalars().all()
    return [to_slot_out(slot) for slot in slots]


@router.post(
    "/visit-slots/{slot_id}/capacity",
    response_model=SlotOut,
)
def update_capacity(
    slot_id: uuid.UUID,
    payload: CapacityIn,
    session: Session = Depends(get_session),
) -> SlotOut:
    service.set_capacity(session, slot_id, payload.capacity)
    session.commit()
    slot = service.load_slot(session, slot_id)
    return to_slot_out(slot)


@router.post(
    "/visit-bookings",
    response_model=BookingCreatedOut,
    status_code=status.HTTP_201_CREATED,
)
def create_booking(
    payload: BookingCreateIn,
    session: Session = Depends(get_session),
    cipher: PiiCipher = Depends(get_cipher),
) -> BookingCreatedOut:
    request = BookingRequest(
        org_id=payload.org_id,
        site_id=payload.site_id,
        slot_id=payload.slot_id,
        visitor_name=payload.visitor_name,
        mobile=payload.mobile,
        company_name=payload.company_name,
        visitor_count=payload.visitor_count,
        interest_space_slug=payload.interest_space_slug,
        purpose=payload.purpose,
        note=payload.note,
        source=payload.source,
        consent_version=payload.consent_version,
    )
    result = service.create_booking(session, request, cipher)
    session.commit()
    session.refresh(result.booking)
    return to_created_out(result, cipher)


@router.get("/visit-bookings/{booking_no}", response_model=BookingOut)
def get_booking(
    booking_no: str,
    session: Session = Depends(get_session),
    cipher: PiiCipher = Depends(get_cipher),
) -> BookingOut:
    booking = service.find_by_booking_no(session, booking_no)
    return to_booking_out(booking, cipher)


@router.post("/visit-bookings/{booking_no}/transition", response_model=BookingOut)
def transition(
    booking_no: str,
    payload: TransitionIn,
    session: Session = Depends(get_session),
    cipher: PiiCipher = Depends(get_cipher),
) -> BookingOut:
    booking = service.find_by_booking_no(session, booking_no)
    if payload.target_status == "checked_in":
        if not payload.verify_code:
            raise BookingValidationError("核销需要提供 6 位核销码")
        service.check_in(session, booking, payload.verify_code)
    else:
        service.transition_booking(
            session, booking, payload.target_status, reason=payload.reason
        )
    session.commit()
    session.refresh(booking)
    return to_booking_out(booking, cipher)


@router.get("/visit-bookings/{booking_no}/allowed-next")
def allowed_next(booking_no: str, session: Session = Depends(get_session)) -> dict[str, list[str]]:
    booking: VisitBooking = service.find_by_booking_no(session, booking_no)
    return {"allowed_next": sorted(item.value for item in allowed_targets(booking.status))}
