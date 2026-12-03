"""AC1：非法状态流转必须抛异常，且允许边/禁止边与常量表完全一致。"""

from __future__ import annotations

import itertools

import pytest
from sqlalchemy.orm import sessionmaker

from app.domain.booking_state import (
    ALLOWED_TRANSITIONS,
    TERMINAL_STATUSES,
    BookingStateError,
    BookingStatus,
    IllegalTransitionError,
    UnknownStatusError,
    allowed_targets,
    can_transition,
    coerce_status,
    is_terminal,
    transition,
    transition_matrix,
)
from app.services import booking as service

ALL = list(BookingStatus)

EXPECTED: dict[BookingStatus, set[BookingStatus]] = {
    BookingStatus.PENDING: {BookingStatus.CONFIRMED, BookingStatus.CANCELLED},
    BookingStatus.CONFIRMED: {
        BookingStatus.CHECKED_IN,
        BookingStatus.NO_SHOW,
        BookingStatus.CANCELLED,
        BookingStatus.RESCHEDULED,
    },
    BookingStatus.RESCHEDULED: {BookingStatus.CONFIRMED, BookingStatus.CANCELLED},
    BookingStatus.CANCELLED: set(),
    BookingStatus.CHECKED_IN: set(),
    BookingStatus.NO_SHOW: set(),
}

ILLEGAL_EDGES = [
    ("cancelled", "confirmed"),
    ("cancelled", "pending"),
    ("cancelled", "checked_in"),
    ("checked_in", "confirmed"),
    ("checked_in", "cancelled"),
    ("no_show", "pending"),
    ("no_show", "confirmed"),
    ("pending", "checked_in"),
    ("pending", "no_show"),
    ("pending", "rescheduled"),
    ("confirmed", "pending"),
    ("rescheduled", "checked_in"),
]


def test_constant_table_matches_requirement_text() -> None:
    """常量表逐条对应工单原文的三句话。"""
    assert {status: set(targets) for status, targets in ALLOWED_TRANSITIONS.items()} == EXPECTED
    assert TERMINAL_STATUSES == {
        BookingStatus.CANCELLED,
        BookingStatus.CHECKED_IN,
        BookingStatus.NO_SHOW,
    }


def test_full_matrix_36_combinations() -> None:
    """遍历 6×6=36 种组合，逐条断言与常量表一致。"""
    combos = list(itertools.product(ALL, ALL))
    assert len(combos) == 36
    for current, target in combos:
        expected = target in EXPECTED[current]
        assert can_transition(current, target) is expected, (current, target)
        if expected:
            assert transition(current, target) is target, (current, target)
        else:
            with pytest.raises(IllegalTransitionError):
                transition(current, target)


def test_transition_matrix_helper_has_36_rows() -> None:
    matrix = transition_matrix()
    assert len(matrix) == 36
    assert sum(1 for row in matrix if row["allowed"]) == 8


@pytest.mark.parametrize(("source", "target"), ILLEGAL_EDGES)
def test_illegal_edges_raise(source: str, target: str) -> None:
    """AC1 的核心断言：非法边必须抛异常（覆盖 12 条非法边）。"""
    with pytest.raises(IllegalTransitionError) as excinfo:
        transition(source, target)
    assert excinfo.value.current.value == source
    assert excinfo.value.target.value == target
    assert "非法状态流转" in str(excinfo.value)


def test_legal_edges_return_target() -> None:
    legal = [
        ("pending", "confirmed"),
        ("pending", "cancelled"),
        ("confirmed", "checked_in"),
        ("confirmed", "no_show"),
        ("confirmed", "cancelled"),
        ("confirmed", "rescheduled"),
        ("rescheduled", "confirmed"),
        ("rescheduled", "cancelled"),
    ]
    for source, target in legal:
        assert transition(source, target) is BookingStatus(target)


@pytest.mark.parametrize("status", [BookingStatus.CANCELLED, BookingStatus.CHECKED_IN, BookingStatus.NO_SHOW])
def test_terminal_states_have_no_outgoing(status: BookingStatus) -> None:
    assert is_terminal(status) is True
    assert allowed_targets(status) == frozenset()
    for target in ALL:
        with pytest.raises(IllegalTransitionError):
            transition(status, target)


@pytest.mark.parametrize("status", ALL)
def test_self_transition_is_illegal(status: BookingStatus) -> None:
    assert can_transition(status, status) is False
    with pytest.raises(IllegalTransitionError):
        transition(status, status)


def test_unknown_status_raises() -> None:
    with pytest.raises(UnknownStatusError):
        coerce_status("archived")
    with pytest.raises(UnknownStatusError):
        transition("pending", "archived")
    with pytest.raises(BookingStateError):
        can_transition("pending", "archived")


def test_coerce_is_case_insensitive_and_accepts_enum() -> None:
    assert coerce_status(" CHECKED_IN ") is BookingStatus.CHECKED_IN
    assert coerce_status(BookingStatus.PENDING) is BookingStatus.PENDING
    assert is_terminal("NO_SHOW") is True


def test_service_transition_persists_and_bumps_updated_at(db, cipher) -> None:
    from support import make_slot, book

    slot = make_slot(db)
    result = book(db, slot, cipher)
    db.commit()

    booking = service.find_by_booking_no(db, result.booking.booking_no)
    assert booking.status is BookingStatus.PENDING
    assert sorted(item.value for item in allowed_targets(booking.status)) == ["cancelled", "confirmed"]

    service.transition_booking(db, booking, "confirmed")
    db.commit()
    db.refresh(booking)
    assert booking.status is BookingStatus.CONFIRMED


def test_service_illegal_transition_leaves_row_untouched(db, cipher) -> None:
    from support import make_slot, book

    slot = make_slot(db)
    result = book(db, slot, cipher)
    db.commit()
    booking = service.find_by_booking_no(db, result.booking.booking_no)

    service.transition_booking(db, booking, "cancelled")
    db.commit()

    with pytest.raises(IllegalTransitionError):
        service.transition_booking(db, booking, "confirmed")
    db.rollback()
    db.refresh(booking)
    assert booking.status is BookingStatus.CANCELLED


def test_cancel_releases_capacity(db, cipher) -> None:
    from support import make_slot, book

    slot = make_slot(db, capacity=3)
    for index in range(3):
        book(db, slot, cipher, mobile=f"1380000000{index + 1}")
    db.commit()
    db.refresh(slot)
    assert slot.booked_count == 3

    first = db.execute(
        __import__("sqlalchemy").select(service.VisitBooking).order_by(service.VisitBooking.booking_no)
    ).scalars().first()
    service.transition_booking(db, first, "cancelled", reason="行程变更")
    db.commit()
    db.refresh(slot)
    assert slot.booked_count == 2


def test_check_in_requires_matching_verify_code(db, cipher) -> None:
    from support import make_slot, book

    slot = make_slot(db)
    result = book(db, slot, cipher)
    db.commit()
    booking = service.find_by_booking_no(db, result.booking.booking_no)
    service.transition_booking(db, booking, "confirmed")
    db.commit()

    wrong = "000000" if result.verify_code != "000000" else "111111"
    with pytest.raises(service.VerifyCodeMismatchError):
        service.check_in(db, booking, wrong)
    db.rollback()

    service.check_in(db, booking, result.verify_code)
    db.commit()
    db.refresh(booking)
    assert booking.status is BookingStatus.CHECKED_IN


def test_transition_from_terminal_after_check_in_fails(db, cipher) -> None:
    from support import make_slot, book

    slot = make_slot(db)
    result = book(db, slot, cipher)
    db.commit()
    booking = service.find_by_booking_no(db, result.booking.booking_no)
    service.transition_booking(db, booking, "confirmed")
    service.check_in(db, booking, result.verify_code)
    db.commit()

    for target in ("confirmed", "cancelled", "no_show", "rescheduled"):
        with pytest.raises(IllegalTransitionError):
            service.transition_booking(db, booking, target)
        db.rollback()


def test_session_factory_is_usable(session_factory: sessionmaker) -> None:
    """保证并发用例拿到的工厂可独立开连接。"""
    with session_factory() as session:
        assert session.execute(__import__("sqlalchemy").text("SELECT 1")).scalar() == 1
