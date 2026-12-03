"""预约业务服务：容量占用、创建、状态流转、改约与核销。

容量占用采用条件更新（compare-and-set）：

    UPDATE visit_slot SET booked_count = booked_count + 1
     WHERE id = :id AND booked_count < capacity AND status = 'open' AND deleted_at IS NULL
     RETURNING booked_count

由数据库保证「读-判-写」的原子性：10 个并发请求只有 capacity 个能把 booked_count 推进，
其余语句影响 0 行，服务层据此抛 SlotCapacityError。PostgreSQL 行锁 + RETURNING 即 AC2 的
并发语义；SQLite 下同一语句串行落在文件写锁上，语义等价（差异见 README）。
"""

from __future__ import annotations

import datetime as dt
import hmac
import re
import uuid
from dataclasses import dataclass

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.crypto.pii import MobileFormatError, PiiCipher, mask_mobile, normalize_mobile
from app.domain.booking_state import BookingStatus, transition
from app.models.visit import (
    NOTE_MAX_LEN,
    VERIFY_CODE_LEN,
    VISITOR_MAX,
    VISITOR_MIN,
    BookingSource,
    Purpose,
    SlotStatus,
    VisitBooking,
    VisitSlot,
)
from app.services.booking_no import allocate_booking_no

_VERIFY_CODE_RE = re.compile(r"^[0-9]{6}$")
ACTIVE_BOOKING_STATUSES = ("pending", "confirmed", "rescheduled", "checked_in")


class BookingError(ValueError):
    """业务错误基类；code 供接口层映射 HTTP 状态与前端提示。"""

    code = "booking_error"


class BookingValidationError(BookingError):
    code = "validation_error"


class SlotNotFoundError(BookingError):
    code = "slot_not_found"


class DuplicateSlotError(BookingError):
    code = "duplicate_slot"


class SlotClosedError(BookingError):
    code = "slot_closed"


class SlotCapacityError(BookingError):
    code = "slot_full"


class CapacityBelowBookedError(BookingError):
    code = "capacity_below_booked"


class DuplicateBookingError(BookingError):
    code = "duplicate_booking"


class BookingNotFoundError(BookingError):
    code = "booking_not_found"


class VerifyCodeMismatchError(BookingError):
    code = "verify_code_mismatch"


@dataclass(frozen=True, slots=True)
class BookingRequest:
    """创建预约单的入参（与框架无关，接口层负责转换）。"""

    org_id: uuid.UUID
    site_id: uuid.UUID
    slot_id: uuid.UUID
    visitor_name: str
    mobile: str
    company_name: str | None = None
    visitor_count: int = 1
    interest_space_slug: str | None = None
    purpose: str = "office"
    note: str | None = None
    source: str = "site"
    consent_version: str | None = "v1.0"
    created_by: uuid.UUID | None = None


@dataclass(slots=True)
class BookingResult:
    """创建结果：verify_code 与 manage_token 只在本次响应中露出一次。"""

    booking: VisitBooking
    verify_code: str
    manage_token: str


def validate_visitor_count(value: int) -> int:
    """参观人数 1–5。"""
    if isinstance(value, bool) or not isinstance(value, int):
        raise BookingValidationError("参观人数必须是整数")
    if not VISITOR_MIN <= value <= VISITOR_MAX:
        raise BookingValidationError(
            f"参观人数必须在 {VISITOR_MIN}..{VISITOR_MAX} 之间，实际 {value}"
        )
    return value


def validate_note(value: str | None) -> str | None:
    """备注不超过 200 字（按字符计，与数据库 CHECK 一致）。"""
    if value is None:
        return None
    text_value = value.strip()
    if len(text_value) > NOTE_MAX_LEN:
        raise BookingValidationError(
            f"备注不能超过 {NOTE_MAX_LEN} 字，实际 {len(text_value)} 字"
        )
    return text_value or None


def validate_verify_code(value: str) -> str:
    """核销码必须是 6 位数字。"""
    code = (value or "").strip()
    if not _VERIFY_CODE_RE.fullmatch(code) or len(code) != VERIFY_CODE_LEN:
        raise BookingValidationError("核销码必须是 6 位数字")
    return code


def validate_enum(raw: str, enum_cls, field_name: str) -> str:
    """枚举字段校验，返回标准值。"""
    value = (raw or "").strip()
    allowed = [member.value for member in enum_cls]
    if value not in allowed:
        raise BookingValidationError(
            f"{field_name} 只能是 {', '.join(allowed)}，实际 {raw!r}"
        )
    return value


def ensure_slot_window_free(
    session: Session,
    *,
    site_id: uuid.UUID,
    day: dt.date,
    start_time: dt.time,
    space_scope: str | None,
) -> None:
    """同一站点、同一日期与开始时间、同一空间范围不允许重复建窗口。

    唯一索引 uq_visit_slot_window 对 space_scope IS NULL 不生效（SQL 里 NULL 互不相等），
    所以「全空间」时段的去重必须在这里补齐：同窗口冲突抛 DuplicateSlotError。
    """
    scope = (space_scope or "").strip() or None
    conditions = [
        VisitSlot.site_id == site_id,
        VisitSlot.visit_date == day,
        VisitSlot.start_time == start_time,
        VisitSlot.deleted_at.is_(None),
    ]
    if scope is None:
        conditions.append(VisitSlot.space_scope.is_(None))
    else:
        conditions.append(VisitSlot.space_scope == scope)
    existing = session.execute(select(VisitSlot.id).where(*conditions)).first()
    if existing is not None:
        raise DuplicateSlotError(
            f"该窗口已存在可约时段：{day} {start_time} 范围={scope or '全空间'}"
        )


def load_slot(session: Session, slot_id: uuid.UUID) -> VisitSlot:
    """取未被软删除的时段；不存在抛 SlotNotFoundError。"""
    slot = session.execute(
        select(VisitSlot)
        .where(VisitSlot.id == slot_id, VisitSlot.deleted_at.is_(None))
        .execution_options(populate_existing=True)
    ).scalar_one_or_none()
    if slot is None:
        raise SlotNotFoundError(f"时段不存在或已下线：{slot_id}")
    return slot


def reserve_capacity(session: Session, slot_id: uuid.UUID) -> int:
    """原子占用一个容量位；容量不足抛 SlotCapacityError，返回占用后的 booked_count。"""
    table = VisitSlot.__table__
    statement = (
        update(table)
        .where(
            table.c.id == slot_id,
            table.c.deleted_at.is_(None),
            table.c.status == SlotStatus.OPEN.value,
            table.c.booked_count < table.c.capacity,
        )
        .values(booked_count=table.c.booked_count + 1)
        .returning(table.c.booked_count)
        .execution_options(synchronize_session=False)
    )
    booked = session.execute(statement).scalar_one_or_none()
    if booked is not None:
        return int(booked)

    slot = load_slot(session, slot_id)
    if slot.status != SlotStatus.OPEN:
        raise SlotClosedError(f"时段未开放预约：{slot.visit_date} {slot.start_time}")
    raise SlotCapacityError(
        f"时段已满：capacity={slot.capacity}，已约 {slot.booked_count} 组"
    )


def release_capacity(session: Session, slot_id: uuid.UUID) -> int:
    """释放一个容量位（取消/改约出），返回影响行数。"""
    table = VisitSlot.__table__
    statement = (
        update(table)
        .where(table.c.id == slot_id, table.c.booked_count > 0)
        .values(booked_count=table.c.booked_count - 1)
        .execution_options(synchronize_session=False)
    )
    return int(session.execute(statement).rowcount or 0)


def set_capacity(session: Session, slot_id: uuid.UUID, capacity: int) -> int:
    """调整时段容量；新容量小于已占用组数时拒绝（不静默截断）。"""
    if isinstance(capacity, bool) or not isinstance(capacity, int) or capacity < 1:
        raise BookingValidationError("容量必须是 >= 1 的整数")
    table = VisitSlot.__table__
    statement = (
        update(table)
        .where(table.c.id == slot_id, table.c.booked_count <= capacity)
        .values(capacity=capacity)
        .returning(table.c.capacity)
        .execution_options(synchronize_session=False)
    )
    updated = session.execute(statement).scalar_one_or_none()
    if updated is None:
        slot = load_slot(session, slot_id)
        raise CapacityBelowBookedError(
            f"新容量 {capacity} 小于已占用 {slot.booked_count} 组，拒绝调整"
        )
    return int(updated)


def find_duplicate(
    session: Session,
    org_id: uuid.UUID,
    mobile_hash: str,
    slot_id: uuid.UUID,
) -> VisitBooking | None:
    """同一租户、同一手机号、同一时段是否已有有效预约（查重）。"""
    return session.execute(
        select(VisitBooking).where(
            VisitBooking.org_id == org_id,
            VisitBooking.mobile_hash == mobile_hash,
            VisitBooking.slot_id == slot_id,
            VisitBooking.status.in_(ACTIVE_BOOKING_STATUSES),
            VisitBooking.deleted_at.is_(None),
        )
    ).scalars().first()


def create_booking(
    session: Session,
    request: BookingRequest,
    cipher: PiiCipher,
    *,
    enforce_duplicate: bool = True,
) -> BookingResult:
    """创建预约单：校验 -> 占容量 -> 查重 -> 分配号 -> 加密落库。调用方负责提交。

    顺序上有意让条件 UPDATE 成为事务里的第一条语句：SQLite/PostgreSQL 都在此刻取写锁，
    避免「先读后写」的锁升级，也让并发竞争早早收敛到数据库上一行。
    """
    name = (request.visitor_name or "").strip()
    if not name or len(name) > 64:
        raise BookingValidationError("参观人姓名不能为空且不超过 64 字")

    try:
        mobile = normalize_mobile(request.mobile)
    except MobileFormatError as exc:
        raise BookingValidationError(str(exc)) from exc

    visitor_count = validate_visitor_count(request.visitor_count)
    note = validate_note(request.note)
    purpose = validate_enum(request.purpose, Purpose, "参观目的")
    source = validate_enum(request.source, BookingSource, "预约来源")

    # 第一条 SQL 即条件更新：容量不足会在此处被数据库拒绝（AC2 的原子闸门）。
    reserve_capacity(session, request.slot_id)

    slot = load_slot(session, request.slot_id)
    if slot.status != SlotStatus.OPEN:
        raise SlotClosedError(f"时段未开放预约：{slot.visit_date} {slot.start_time}")
    if slot.visit_date < dt.date.today():
        raise BookingValidationError("不能预约过去的日期")

    mobile_hash = cipher.blind_index_normalized(mobile)
    if enforce_duplicate and find_duplicate(session, request.org_id, mobile_hash, slot.id):
        raise DuplicateBookingError(
            f"{mask_mobile(mobile)} 在该时段的预约已存在，请勿重复提交"
        )

    booking_no = allocate_booking_no(session, slot.visit_date)
    verify_code = PiiCipher.new_verify_code()
    manage_token = PiiCipher.new_manage_token()

    booking = VisitBooking(
        org_id=request.org_id,
        site_id=request.site_id,
        booking_no=booking_no,
        slot_id=slot.id,
        visitor_name=name,
        mobile_ciphertext=cipher.encrypt(mobile),
        mobile_hash=mobile_hash,
        company_name=(request.company_name or "").strip() or None,
        visitor_count=visitor_count,
        interest_space_slug=(request.interest_space_slug or "").strip() or None,
        purpose=purpose,
        note=note,
        status=BookingStatus.PENDING,
        verify_code=verify_code,
        manage_token_hash=PiiCipher.hash_token(manage_token),
        source=source,
        consent_version=(request.consent_version or "").strip() or None,
        created_by=request.created_by,
    )
    session.add(booking)
    session.flush()
    return BookingResult(
        booking=booking, verify_code=verify_code, manage_token=manage_token
    )


def transition_booking(
    session: Session,
    booking: VisitBooking,
    target: str,
    *,
    reason: str | None = None,
) -> VisitBooking:
    """按状态机流转；非法流转抛 IllegalTransitionError，取消时释放容量。"""
    target_status = transition(booking.status, target)
    if target_status == BookingStatus.CANCELLED:
        booking.cancelled_reason = validate_note(reason) or "用户取消"
        release_capacity(session, booking.slot_id)
    booking.status = target_status
    session.flush()
    return booking


def check_in(
    session: Session,
    booking: VisitBooking,
    verify_code: str,
) -> VisitBooking:
    """前台核销：校验 6 位码后 confirmed -> checked_in。"""
    code = validate_verify_code(verify_code)
    if not hmac.compare_digest(booking.verify_code, code):
        raise VerifyCodeMismatchError("核销码不正确")
    return transition_booking(session, booking, BookingStatus.CHECKED_IN.value)


def reschedule_booking(
    session: Session,
    booking: VisitBooking,
    new_slot_id: uuid.UUID,
) -> VisitBooking:
    """改约到新时段：新时段先占位，成功后再释放旧时段。"""
    if booking.slot_id == new_slot_id:
        raise BookingValidationError("新旧时段相同，无需改约")
    new_slot = load_slot(session, new_slot_id)
    target_status = transition(booking.status, BookingStatus.RESCHEDULED.value)
    reserve_capacity(session, new_slot.id)
    release_capacity(session, booking.slot_id)
    booking.slot_id = new_slot.id
    booking.status = target_status
    session.flush()
    return booking


def find_by_booking_no(session: Session, booking_no: str) -> VisitBooking:
    """按预约号查单；不存在抛 BookingNotFoundError。"""
    booking = session.execute(
        select(VisitBooking).where(
            VisitBooking.booking_no == (booking_no or "").strip(),
            VisitBooking.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if booking is None:
        raise BookingNotFoundError(f"预约单不存在：{booking_no}")
    return booking


def find_by_manage_token(
    session: Session,
    token: str,
    cipher: PiiCipher,
) -> VisitBooking:
    """凭管理令牌查单（库内只存哈希）。"""
    digest = PiiCipher.hash_token(token or "")
    booking = session.execute(
        select(VisitBooking).where(
            VisitBooking.manage_token_hash == digest,
            VisitBooking.deleted_at.is_(None),
        )
    ).scalar_one_or_none()
    if booking is None:
        raise BookingNotFoundError("管理令牌无效或已失效")
    return booking


def decrypt_mobile(booking: VisitBooking, cipher: PiiCipher) -> str:
    """显式解密手机号（仅授权场景调用，禁止在列表接口里用）。"""
    return cipher.decrypt(booking.mobile_ciphertext)


def masked_mobile(booking: VisitBooking, cipher: PiiCipher) -> str:
    """解密后立刻脱敏，供响应体使用。"""
    return mask_mobile(decrypt_mobile(booking, cipher))
