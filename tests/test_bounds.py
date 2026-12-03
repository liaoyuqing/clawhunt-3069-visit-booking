"""边界与校验：人数、备注、核销码、预约号、容量调整、查重、枚举与数据库兜底。"""

from __future__ import annotations

import datetime as dt

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import DataError, IntegrityError

from app.domain.booking_state import BookingStatus
from app.models import SlotStatus, VisitBooking, VisitBookingNoSeq, VisitSlot
from app.services import booking as service
from app.services.booking_no import (
    BookingNoError,
    BookingNoExhaustedError,
    format_booking_no,
    parse_booking_no,
)
from support import ORG_ID, SITE_ID, book, make_request, make_slot


@pytest.mark.parametrize("count", [0, 6, -1, 99])
def test_visitor_count_out_of_range_is_rejected(db, cipher, count: int) -> None:
    slot = make_slot(db)
    with pytest.raises(service.BookingValidationError):
        book(db, slot, cipher, visitor_count=count)
    db.rollback()


@pytest.mark.parametrize("count", [1, 3, 5])
def test_visitor_count_within_range_is_accepted(db, cipher, count: int) -> None:
    slot = make_slot(db, capacity=5)
    result = book(db, slot, cipher, visitor_count=count, mobile=f"1350000000{count}")
    assert result.booking.visitor_count == count
    db.commit()


def test_note_length_boundary(db, cipher) -> None:
    slot = make_slot(db, capacity=5)
    exact = book(db, slot, cipher, note="宽" * 200, mobile="13500000001")
    assert len(exact.booking.note) == 200

    with pytest.raises(service.BookingValidationError) as excinfo:
        book(db, slot, cipher, note="宽" * 201, mobile="13500000002")
    assert "200" in str(excinfo.value)
    db.rollback()


@pytest.mark.parametrize("code", ["12345", "1234567", "abcdef", "12 456", ""])
def test_verify_code_must_be_six_digits(code: str) -> None:
    with pytest.raises(service.BookingValidationError):
        service.validate_verify_code(code)


def test_verify_code_accepts_leading_zeros() -> None:
    assert service.validate_verify_code("000000") == "000000"


def test_booking_no_format_and_increment(db, cipher) -> None:
    slot = make_slot(db, capacity=5)
    numbers = [
        book(db, slot, cipher, mobile=f"1340000000{index}").booking.booking_no
        for index in range(1, 4)
    ]
    day = slot.visit_date
    assert numbers == [f"VB{day:%Y%m%d}{index:04d}" for index in (1, 2, 3)]
    assert all(len(number) == 14 for number in numbers)
    assert parse_booking_no(numbers[0]) == (day, 1)
    db.commit()


def test_booking_no_resets_on_a_new_day(db, cipher) -> None:
    first_day = make_slot(db, day=dt.date.today() + dt.timedelta(days=5))
    second_day = make_slot(
        db,
        day=dt.date.today() + dt.timedelta(days=6),
        start=dt.time(14, 0),
        end=dt.time(15, 0),
    )
    first = book(db, first_day, cipher, mobile="13400000011").booking.booking_no
    second = book(db, second_day, cipher, mobile="13400000012").booking.booking_no
    assert first.endswith("0001")
    assert second.endswith("0001")
    assert first != second
    db.commit()


def test_booking_no_exhaustion_is_rejected(db, cipher) -> None:
    slot = make_slot(db)
    db.add(VisitBookingNoSeq(seq_date=slot.visit_date, last_seq=9999))
    db.flush()
    with pytest.raises(BookingNoExhaustedError):
        book(db, slot, cipher, mobile="13400000021")
    db.rollback()


def test_booking_no_parse_rejects_bad_format() -> None:
    with pytest.raises(BookingNoError):
        parse_booking_no("VB2026123")
    with pytest.raises(BookingNoError):
        parse_booking_no("AB202612030001")
    assert format_booking_no(dt.date(2026, 12, 3), 7) == "VB202612030007"


def test_capacity_cannot_shrink_below_booked(db, cipher) -> None:
    slot = make_slot(db, capacity=3)
    book(db, slot, cipher, mobile="13400000031")
    book(db, slot, cipher, mobile="13400000032")
    db.commit()

    with pytest.raises(service.CapacityBelowBookedError) as excinfo:
        service.set_capacity(db, slot.id, 1)
    assert "小于已占用" in str(excinfo.value)
    db.rollback()

    assert service.set_capacity(db, slot.id, 2) == 2
    db.commit()

    with pytest.raises(service.BookingValidationError):
        service.set_capacity(db, slot.id, 0)
    db.rollback()


def test_capacity_overflow_is_rejected(db, cipher) -> None:
    slot = make_slot(db, capacity=3)
    for index in range(3):
        book(db, slot, cipher, mobile=f"1340000004{index}")
    db.commit()
    with pytest.raises(service.SlotCapacityError):
        book(db, slot, cipher, mobile="13400000049")
    db.rollback()


def test_duplicate_mobile_in_same_slot_is_rejected(db, cipher) -> None:
    slot = make_slot(db, capacity=5)
    book(db, slot, cipher, mobile="13400000051")
    db.commit()

    with pytest.raises(service.DuplicateBookingError) as excinfo:
        book(db, slot, cipher, mobile="13400000051")
    assert "重复" in str(excinfo.value)
    db.rollback()


def test_duplicate_allowed_again_after_cancel(db, cipher) -> None:
    slot = make_slot(db, capacity=5)
    first = book(db, slot, cipher, mobile="13400000052")
    db.commit()

    service.transition_booking(db, first.booking, "cancelled", reason="改天再来")
    db.commit()

    second = book(db, slot, cipher, mobile="13400000052")
    assert second.booking.booking_no != first.booking.booking_no
    db.commit()


def test_closed_slot_is_rejected(db, cipher) -> None:
    slot = make_slot(db, status=SlotStatus.CLOSED)
    with pytest.raises(service.SlotClosedError):
        book(db, slot, cipher)
    db.rollback()


def test_past_date_is_rejected(db, cipher) -> None:
    slot = make_slot(db, day=dt.date.today() - dt.timedelta(days=1))
    with pytest.raises(service.BookingValidationError):
        book(db, slot, cipher)
    db.rollback()


def test_soft_deleted_slot_is_not_usable(db, cipher) -> None:
    slot = make_slot(db)
    db.commit()
    slot_id = slot.id
    db.execute(
        sa.update(VisitSlot)
        .where(VisitSlot.id == slot_id)
        .values(deleted_at=sa.func.now())
    )
    db.commit()

    with pytest.raises(service.SlotNotFoundError):
        service.load_slot(db, slot_id)
    db.rollback()


@pytest.mark.parametrize(("field", "value"), [("purpose", "shopping"), ("source", "fax")])
def test_invalid_enum_values_are_rejected(db, cipher, field: str, value: str) -> None:
    slot = make_slot(db)
    with pytest.raises(service.BookingValidationError):
        book(db, slot, cipher, **{field: value})
    db.rollback()


@pytest.mark.parametrize("mobile", ["12345", "23800000001", "1380000000", "138000000012"])
def test_invalid_mobile_is_rejected(db, cipher, mobile: str) -> None:
    slot = make_slot(db)
    with pytest.raises(service.BookingValidationError):
        book(db, slot, cipher, mobile=mobile)
    db.rollback()


@pytest.mark.parametrize(("column", "value"), [("purpose", "shopping"), ("source", "fax")])
def test_db_check_rejects_invalid_enum(db, cipher, column: str, value: str) -> None:
    """绕过 ORM 的枚举校验（用字面量直接下发），数据库 CHECK 仍要拦住非法枚举值。"""
    slot = make_slot(db, capacity=5)
    result = book(db, slot, cipher, mobile="13400000071")
    db.commit()
    with pytest.raises(IntegrityError):
        db.execute(
            sa.update(VisitBooking)
            .where(VisitBooking.id == result.booking.id)
            .values(**{column: sa.literal(value)})
        )
        db.flush()
    db.rollback()


def test_slot_defaults_to_three_groups(db) -> None:
    slot = make_slot(db)
    db.commit()
    db.refresh(slot)
    assert slot.capacity == 3
    assert slot.booked_count == 0
    assert slot.remaining == 3
    assert slot.status is SlotStatus.OPEN


def test_db_check_rejects_visitor_count_zero(db, cipher, session_factory) -> None:
    """绕过服务层直接写库，数据库 CHECK 仍要拦住 0 人。"""
    slot = make_slot(db)
    db.commit()
    with session_factory() as session:
        session.add(
            VisitBooking(
                org_id=ORG_ID,
                site_id=SITE_ID,
                booking_no="VB202612030901",
                slot_id=slot.id,
                visitor_name="测试访客",
                mobile_ciphertext="v1." + "A" * 40,
                mobile_hash="1" * 64,
                visitor_count=0,
                purpose="office",
                status=BookingStatus.PENDING,
                verify_code="123456",
                manage_token_hash="2" * 64,
                source="site",
            )
        )
        with pytest.raises(IntegrityError):
            session.flush()
        session.rollback()


def test_db_check_rejects_overlong_note(db, cipher, session_factory) -> None:
    slot = make_slot(db)
    db.commit()
    with session_factory() as session:
        session.add(
            VisitBooking(
                org_id=ORG_ID,
                site_id=SITE_ID,
                booking_no="VB202612030902",
                slot_id=slot.id,
                visitor_name="测试访客",
                mobile_ciphertext="v1." + "B" * 40,
                mobile_hash="3" * 64,
                visitor_count=2,
                purpose="office",
                note="宽" * 201,
                status=BookingStatus.PENDING,
                verify_code="123456",
                manage_token_hash="4" * 64,
                source="site",
            )
        )
        # PostgreSQL 在 varchar(200) 上先抛长度截断（DataError），SQLite 走 CHECK（IntegrityError）：
        # 两者都表示数据库层拒绝超长备注，测试只要求「写不进库」。
        with pytest.raises((IntegrityError, DataError)):
            session.flush()
        session.rollback()


def test_db_check_rejects_capacity_below_booked(db, cipher) -> None:
    slot = make_slot(db, capacity=3)
    book(db, slot, cipher, mobile="13400000061")
    book(db, slot, cipher, mobile="13400000062")
    db.commit()
    with pytest.raises(IntegrityError):
        db.execute(
            sa.update(VisitSlot).where(VisitSlot.id == slot.id).values(capacity=1)
        )
        db.flush()
    db.rollback()
