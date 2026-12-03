"""FastAPI 依赖：会话、加密器。"""

from __future__ import annotations

from collections.abc import Iterator

from fastapi import Request
from sqlalchemy.orm import Session

from app.crypto.pii import PiiCipher


def get_session(request: Request) -> Iterator[Session]:
    factory = request.app.state.session_factory
    session: Session = factory()
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def get_cipher(request: Request) -> PiiCipher:
    return request.app.state.pii
