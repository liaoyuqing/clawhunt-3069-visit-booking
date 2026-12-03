"""FastAPI 应用入口：启动即校验环境变量，缺 SITE_PII_KEY 直接失败。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError

from app.api.routes import router
from app.config import ConfigError, Settings
from app.crypto.pii import PiiCipher, PiiKeyError
from app.db import build_engine, make_session_factory
from app.domain.booking_state import (
    BookingStateError,
    IllegalTransitionError,
    UnknownStatusError,
)
from app.services.booking import BookingError

STATUS_BY_CODE = {
    "validation_error": 422,
    "slot_not_found": 404,
    "booking_not_found": 404,
    "slot_full": 409,
    "slot_closed": 409,
    "duplicate_slot": 409,
    "capacity_below_booked": 409,
    "duplicate_booking": 409,
    "verify_code_mismatch": 400,
    "illegal_transition": 409,
    "unknown_status": 422,
}


def create_app(
    *,
    settings: Settings | None = None,
    engine=None,
    session_factory=None,
    cipher: PiiCipher | None = None,
) -> FastAPI:
    """组装应用；测试可注入 engine / session_factory / cipher。"""

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        resolved = settings or Settings.from_env()
        application.state.settings = resolved
        owns_engine = engine is None
        app_engine = engine or build_engine(resolved.database_url)
        application.state.engine = app_engine
        application.state.session_factory = session_factory or make_session_factory(app_engine)
        application.state.pii = cipher or PiiCipher.from_env()
        try:
            yield
        finally:
            if owns_engine:
                app_engine.dispose()

    application = FastAPI(
        title="会员空间平台 · 参观预约",
        version="1.0.0",
        lifespan=lifespan,
    )
    application.include_router(router)

    @application.exception_handler(BookingError)
    async def _handle_booking_error(_request: Request, exc: BookingError) -> JSONResponse:
        code = getattr(exc, "code", "booking_error")
        return JSONResponse(
            status_code=STATUS_BY_CODE.get(code, 400),
            content={"detail": str(exc), "code": code},
        )

    @application.exception_handler(IllegalTransitionError)
    async def _handle_illegal(
        _request: Request, exc: IllegalTransitionError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=409,
            content={
                "detail": str(exc),
                "code": "illegal_transition",
                "current": exc.current.value,
                "target": exc.target.value,
            },
        )

    @application.exception_handler(UnknownStatusError)
    async def _handle_unknown(
        _request: Request, exc: UnknownStatusError
    ) -> JSONResponse:
        return JSONResponse(
            status_code=422, content={"detail": str(exc), "code": "unknown_status"}
        )

    @application.exception_handler(BookingStateError)
    async def _handle_state(_request: Request, exc: BookingStateError) -> JSONResponse:
        return JSONResponse(
            status_code=409, content={"detail": str(exc), "code": "illegal_transition"}
        )

    @application.exception_handler(IntegrityError)
    async def _handle_integrity(_request: Request, exc: IntegrityError) -> JSONResponse:
        return JSONResponse(
            status_code=409,
            content={
                "detail": "数据约束冲突：重复的时段窗口、预约号或手机号",
                "code": "constraint_conflict",
            },
        )

    @application.exception_handler(ConfigError)
    async def _handle_config(_request: Request, exc: ConfigError) -> JSONResponse:
        return JSONResponse(
            status_code=500, content={"detail": str(exc), "code": "config_error"}
        )

    @application.exception_handler(PiiKeyError)
    async def _handle_pii_key(_request: Request, exc: PiiKeyError) -> JSONResponse:
        return JSONResponse(
            status_code=500, content={"detail": str(exc), "code": "pii_key_error"}
        )

    return application


app = create_app()
