"""AC2：10 个并发请求抢 3 个容量，最终只成功 3 个。

并发模型：每个线程独立 Session（独立连接），Barrier 让它们尽可能同时开抢；
断言成功数 = 3、失败 7 个且失败原因全部是容量不足、库内 booked_count = 3。

PostgreSQL 16 上由行锁 + 条件更新保证；SQLite 上由文件写锁 + busy_timeout 保证，
个别线程可能瞬时拿不到写锁，用 run_with_retry 退避重试整笔事务（PostgreSQL 分支不会触发）。
"""

from __future__ import annotations

import datetime as dt
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
import sqlalchemy as sa
from sqlalchemy.orm import Session, sessionmaker

from app.db import run_with_retry
from app.models import VisitBooking, VisitSlot
from app.services import booking as service
from support import make_request, make_slot

WORKERS = 10
CAPACITY = 3


def _book_worker(session_factory: sessionmaker[Session], request, cipher):
    """单个线程：独立连接、独立事务，成功返回预约号，容量不足返回标记。"""

    def work(session: Session) -> str:
        return service.create_booking(session, request, cipher).booking.booking_no

    try:
        return ("ok", run_with_retry(session_factory, work))
    except service.SlotCapacityError as exc:
        return ("capacity", str(exc))
    except Exception as exc:  # noqa: BLE001 - 任何意外都要落到 error 里，不能被吞掉
        return ("error", f"{type(exc).__name__}: {exc}")


def _run_round(session_factory, requests, cipher) -> list[tuple[str, str]]:
    count = len(requests)
    barrier = threading.Barrier(count)

    def worker(index: int) -> tuple[str, str]:
        barrier.wait(timeout=120)
        return _book_worker(session_factory, requests[index], cipher)

    with ThreadPoolExecutor(max_workers=count) as pool:
        futures = [pool.submit(worker, index) for index in range(count)]
        return [future.result() for future in futures]


def test_ten_concurrent_requests_only_three_succeed(db, cipher, session_factory) -> None:
    """AC2 主用例。"""
    slot = make_slot(db, capacity=CAPACITY)
    db.commit()
    slot_id = slot.id
    requests = [
        make_request(slot, mobile=f"1390000{index:04d}", visitor_name=f"访客{index:02d}")
        for index in range(WORKERS)
    ]

    outcomes = _run_round(session_factory, requests, cipher)

    succeeded = [item for item in outcomes if item[0] == "ok"]
    rejected = [item for item in outcomes if item[0] == "capacity"]
    errors = [item for item in outcomes if item[0] == "error"]

    assert len(outcomes) == WORKERS
    assert errors == [], errors
    assert len(succeeded) == CAPACITY, outcomes
    assert len(rejected) == WORKERS - CAPACITY
    assert all("时段已满" in message for _, message in rejected)

    db.expire_all()
    slot_after = db.get(VisitSlot, slot_id)
    assert slot_after.booked_count == CAPACITY

    rows = db.execute(sa.select(VisitBooking).where(VisitBooking.slot_id == slot_id)).scalars().all()
    assert len(rows) == CAPACITY
    assert {row.booking_no for row in rows} == {number for _, number in succeeded}
    db.commit()


def test_concurrent_booking_numbers_are_unique(db, cipher, session_factory) -> None:
    """并发下单时预约号不重号：20 个线程、容量 20，号段连续且唯一。"""
    slot = make_slot(db, capacity=20, start=dt.time(9, 0))
    db.commit()
    requests = [
        make_request(slot, mobile=f"1370000{index:04d}", visitor_name=f"访客{index:02d}")
        for index in range(20)
    ]

    outcomes = _run_round(session_factory, requests, cipher)
    numbers = [number for status, number in outcomes if status == "ok"]

    assert [status for status, _ in outcomes].count("ok") == 20
    assert len(set(numbers)) == 20
    day = slot.visit_date
    assert sorted(numbers) == [f"VB{day:%Y%m%d}{index:04d}" for index in range(1, 21)]
    db.commit()


def test_repeated_rounds_never_exceed_capacity(db, cipher, session_factory) -> None:
    """连续 3 轮、每轮一块全新的容量 2 时段：每轮都只成功 2 个，不多不少。"""
    for round_index in range(3):
        slot = make_slot(
            db, capacity=2, start=dt.time(9 + round_index, 0), end=dt.time(10 + round_index, 0)
        )
        db.commit()
        slot_id = slot.id
        requests = [
            make_request(
                slot,
                mobile=f"138{round_index}{index:07d}",
                visitor_name=f"访客{round_index}{index:02d}",
            )
            for index in range(6)
        ]

        outcomes = _run_round(session_factory, requests, cipher)
        statuses = [item[0] for item in outcomes]
        errors = [item for item in outcomes if item[0] == "error"]
        assert errors == [], errors
        assert statuses.count("ok") == 2, (round_index, outcomes)
        assert statuses.count("capacity") == 4, (round_index, outcomes)

        db.expire_all()
        assert db.get(VisitSlot, slot_id).booked_count == 2
        db.commit()


def test_sequential_fourth_booking_is_rejected(db, cipher) -> None:
    """顺序对照：容量 3 的第 4 次预约必须被拒绝。"""
    slot = make_slot(db, capacity=3)
    for index in range(3):
        service.create_booking(db, make_request(slot, mobile=f"1380000000{index + 1}"), cipher)
    with pytest.raises(service.SlotCapacityError):
        service.create_booking(db, make_request(slot, mobile="13800000009"), cipher)
    db.rollback()


def test_reserve_capacity_is_atomic_at_sql_level(db, cipher, session_factory) -> None:
    """直接对 reserve_capacity 施压：10 个线程只能推进 3 次。"""
    slot = make_slot(db, capacity=3)
    db.commit()
    slot_id = slot.id
    barrier = threading.Barrier(10)

    def worker() -> str:
        def work(session: Session) -> str:
            service.reserve_capacity(session, slot_id)
            return "ok"

        try:
            barrier.wait(timeout=120)
            return run_with_retry(session_factory, work)
        except service.SlotCapacityError:
            return "full"

    with ThreadPoolExecutor(max_workers=10) as pool:
        futures = [pool.submit(worker) for _ in range(10)]
        results = [future.result() for future in futures]

    assert results.count("ok") == 3
    assert results.count("full") == 7
    db.expire_all()
    assert db.get(VisitSlot, slot_id).booked_count == 3
    db.commit()
