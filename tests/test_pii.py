"""AC3：直接读取数据库原始列时，mobile 必须是密文。"""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.config import ConfigError, Settings, validate_runtime_env
from app.crypto.pii import (
    PiiCipher,
    PiiDecryptError,
    PiiKeyError,
    mask_mobile,
    normalize_mobile,
    parse_key_material,
)
from app.main import create_app
from support import FICTIONAL_MOBILE, book, make_slot

REPO_ROOT = Path(__file__).resolve().parents[1]
PLAINTEXT = FICTIONAL_MOBILE


def test_raw_column_is_ciphertext(db, cipher) -> None:
    """AC3 主用例：绕过 ORM 用原生 SQL 读 mobile 列，取到的是密文且能解密还原。"""
    slot = make_slot(db)
    result = book(db, slot, cipher)
    db.commit()
    booking_no = result.booking.booking_no

    raw = db.execute(
        text("SELECT mobile FROM visit_booking WHERE booking_no = :number"),
        {"number": booking_no},
    ).scalar_one()

    assert isinstance(raw, str)
    assert raw != PLAINTEXT
    assert PLAINTEXT not in raw
    assert raw.startswith("v1.")
    assert cipher.decrypt(raw) == PLAINTEXT
    assert len(raw) > 40


def test_no_plaintext_anywhere_in_raw_row(db, cipher) -> None:
    """整行所有列都不含明文手机号。"""
    slot = make_slot(db)
    book(db, slot, cipher)
    db.commit()

    rows = db.execute(text("SELECT * FROM visit_booking")).mappings().all()
    assert rows
    for row in rows:
        for column, value in row.items():
            if isinstance(value, str):
                assert PLAINTEXT not in value, column


def test_mobile_hash_is_64_hex_digest(db, cipher) -> None:
    """mobile_hash 是 64 位十六进制（HMAC-SHA256），等同明文但不可反推。"""
    slot = make_slot(db)
    result = book(db, slot, cipher)
    db.commit()

    raw_hash = db.execute(
        text("SELECT mobile_hash FROM visit_booking WHERE booking_no = :number"),
        {"number": result.booking.booking_no},
    ).scalar_one()

    assert re.fullmatch(r"[0-9a-f]{64}", raw_hash)
    assert raw_hash == cipher.blind_index(PLAINTEXT)
    assert raw_hash != PLAINTEXT


def test_orm_attribute_returns_ciphertext(db, cipher) -> None:
    slot = make_slot(db)
    result = book(db, slot, cipher)
    db.commit()

    assert result.booking.mobile_ciphertext.startswith("v1.")
    assert result.booking.mobile_ciphertext != PLAINTEXT


def test_same_mobile_has_different_ciphertext_but_same_hash(cipher) -> None:
    first = cipher.encrypt(PLAINTEXT)
    second = cipher.encrypt(PLAINTEXT)
    assert first != second
    assert cipher.decrypt(first) == cipher.decrypt(second) == PLAINTEXT
    assert cipher.blind_index(PLAINTEXT) == cipher.blind_index(PLAINTEXT)


def test_wrong_key_cannot_decrypt(cipher) -> None:
    token = cipher.encrypt(PLAINTEXT)
    other = PiiCipher(os.urandom(32))
    with pytest.raises(PiiDecryptError):
        other.decrypt(token)


def test_tampered_ciphertext_is_rejected(cipher) -> None:
    token = cipher.encrypt(PLAINTEXT)
    version, payload = token.split(".", 1)
    flipped = ("A" if payload[0] != "A" else "B") + payload[1:]
    with pytest.raises(PiiDecryptError):
        cipher.decrypt(f"{version}.{flipped}")


def test_aad_is_bound_to_field(cipher) -> None:
    token = cipher.encrypt(PLAINTEXT, aad=b"another.field:v1")
    with pytest.raises(PiiDecryptError):
        cipher.decrypt(token)


def test_missing_env_key_fails_fast(monkeypatch) -> None:
    """缺 SITE_PII_KEY 时：配置校验、加密器构造、应用启动三处都要报错。"""
    monkeypatch.delenv("SITE_PII_KEY", raising=False)

    with pytest.raises(ConfigError):
        validate_runtime_env()
    with pytest.raises(ConfigError):
        Settings.from_env()
    with pytest.raises(PiiKeyError):
        PiiCipher.from_env()

    application = create_app()
    with pytest.raises(ConfigError):
        with TestClient(application):
            pass


def test_invalid_key_material_is_rejected(monkeypatch) -> None:
    monkeypatch.setenv("SITE_PII_KEY", "too-short")
    with pytest.raises(PiiKeyError):
        PiiCipher.from_env()
    assert len(parse_key_material(os.urandom(32).hex())) == 32


def test_key_is_not_hardcoded_in_source() -> None:
    """仓库源码里不得出现运行时密钥的字面量。"""
    secret = os.environ["SITE_PII_KEY"]
    assert len(secret) >= 32
    scanned = 0
    for path in sorted(REPO_ROOT.rglob("*.py")):
        if any(part in {".venv", "__pycache__"} for part in path.parts):
            continue
        scanned += 1
        assert secret not in path.read_text(encoding="utf-8"), path
    assert scanned > 10


def test_masking_and_normalization() -> None:
    assert mask_mobile("13800000001") == "138****0001"
    assert normalize_mobile("+86 138-0000-0001") == "13800000001"
    assert normalize_mobile("138 0000 0001") == "13800000001"
    with pytest.raises(Exception):
        normalize_mobile("12345")
