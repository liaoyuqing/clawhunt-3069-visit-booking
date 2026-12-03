"""预约单状态机。

纯函数、无 IO、无框架依赖，便于单测与在服务层/接口层复用。

允许的边（与工单原文一致）：
    pending     -> confirmed | cancelled
    confirmed   -> checked_in | no_show | cancelled | rescheduled
    cancelled / checked_in / no_show 为终态（无出边）

工单未规定 rescheduled 的出边，但明确把终态限定为上述三个，因此 rescheduled
是「待改约确认」的中间态，允许回到 confirmed（新时段已重新确认）或 cancelled。
该解释同时记录在 docs/field-dictionary.md 与 README 的「已知限制」。
"""

from __future__ import annotations

from enum import StrEnum
from types import MappingProxyType
from typing import Final, Mapping


class BookingStatus(StrEnum):
    """预约单状态。"""

    PENDING = "pending"
    CONFIRMED = "confirmed"
    RESCHEDULED = "rescheduled"
    CANCELLED = "cancelled"
    CHECKED_IN = "checked_in"
    NO_SHOW = "no_show"


class BookingStateError(ValueError):
    """状态机错误基类（继承 ValueError，调用方可用它兜住参数级错误）。"""


class UnknownStatusError(BookingStateError):
    """传入的字符串不是合法状态。"""

    def __init__(self, value: object) -> None:
        self.value = value
        allowed = ", ".join(status.value for status in BookingStatus)
        super().__init__(f"未知的预约状态 {value!r}；合法取值：{allowed}")


class IllegalTransitionError(BookingStateError):
    """非法状态流转（本次验收 AC1 的核心断言对象）。"""

    def __init__(self, current: BookingStatus, target: BookingStatus) -> None:
        self.current = current
        self.target = target
        allowed = sorted(item.value for item in ALLOWED_TRANSITIONS[current])
        allowed_text = ", ".join(allowed) if allowed else "无（终态）"
        super().__init__(
            f"非法状态流转：{current.value} -> {target.value}；"
            f"{current.value} 允许的下一状态：{allowed_text}"
        )


TERMINAL_STATUSES: Final[frozenset[BookingStatus]] = frozenset(
    {BookingStatus.CANCELLED, BookingStatus.CHECKED_IN, BookingStatus.NO_SHOW}
)

ALLOWED_TRANSITIONS: Final[Mapping[BookingStatus, frozenset[BookingStatus]]] = (
    MappingProxyType(
        {
            BookingStatus.PENDING: frozenset(
                {BookingStatus.CONFIRMED, BookingStatus.CANCELLED}
            ),
            BookingStatus.CONFIRMED: frozenset(
                {
                    BookingStatus.CHECKED_IN,
                    BookingStatus.NO_SHOW,
                    BookingStatus.CANCELLED,
                    BookingStatus.RESCHEDULED,
                }
            ),
            BookingStatus.RESCHEDULED: frozenset(
                {BookingStatus.CONFIRMED, BookingStatus.CANCELLED}
            ),
            BookingStatus.CANCELLED: frozenset(),
            BookingStatus.CHECKED_IN: frozenset(),
            BookingStatus.NO_SHOW: frozenset(),
        }
    )
)


def coerce_status(value: BookingStatus | str) -> BookingStatus:
    """把字符串或枚举统一成 BookingStatus；非法值抛 UnknownStatusError。"""
    if isinstance(value, BookingStatus):
        return value
    if isinstance(value, str):
        try:
            return BookingStatus(value.strip().lower())
        except ValueError as exc:
            raise UnknownStatusError(value) from exc
    raise UnknownStatusError(value)


def is_terminal(value: BookingStatus | str) -> bool:
    """是否终态（终态没有任何出边）。"""
    return coerce_status(value) in TERMINAL_STATUSES


def allowed_targets(value: BookingStatus | str) -> frozenset[BookingStatus]:
    """当前状态允许流转到的目标集合；终态返回空集合。"""
    return ALLOWED_TRANSITIONS[coerce_status(value)]


def can_transition(current: BookingStatus | str, target: BookingStatus | str) -> bool:
    """布尔版判定，不抛异常（供接口层预判/前端按钮态）。"""
    source = coerce_status(current)
    destination = coerce_status(target)
    return destination in ALLOWED_TRANSITIONS[source]


def transition(
    current: BookingStatus | str, target: BookingStatus | str
) -> BookingStatus:
    """执行状态流转：合法则返回目标状态，非法抛 IllegalTransitionError。

    纯函数：不读写数据库、不改对象，调用方负责持久化。
    """
    source = coerce_status(current)
    destination = coerce_status(target)
    if destination not in ALLOWED_TRANSITIONS[source]:
        raise IllegalTransitionError(source, destination)
    return destination


def transition_matrix() -> list[dict[str, object]]:
    """导出全部 (current, target, allowed) 组合，供文档与测试逐条核对。"""
    return [
        {
            "current": source.value,
            "target": destination.value,
            "allowed": destination in ALLOWED_TRANSITIONS[source],
        }
        for source in BookingStatus
        for destination in BookingStatus
    ]
