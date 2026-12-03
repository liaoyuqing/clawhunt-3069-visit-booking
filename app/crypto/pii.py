"""手机号等 PII 的加密存储与盲索引（查重）。

设计约束：
1. 根密钥只从环境变量 SITE_PII_KEY 读取，源码与仓库不含任何密钥字面量；缺失即抛 ConfigError。
2. 根密钥经 HKDF-SHA256 派生两把互不复用的子密钥：AES-256-GCM 加密键、HMAC-SHA256 盲索引键。
3. 密文格式 v1.<base64url(nonce|ct|tag)>，nonce 每次随机 12 字节，AAD 绑定字段语义防止跨字段重放。
4. mobile_hash 是 HMAC-SHA256 十六进制（64 位），可判等不可反推，用于同一手机号查重。
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import os
import re
import secrets

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from app.config import ENV_PII_KEY, ConfigError

CIPHER_VERSION = "v1"
NONCE_BYTES = 12
KEY_BYTES = 32
TAG_BYTES = 16
AAD_MOBILE = b"visit_booking.mobile:v1"
_HKDF_SALT = b"site-visit/pii/v1"
_INFO_ENC = b"aes-256-gcm"
_INFO_MAC = b"hmac-sha256"
_SEPARATORS = re.compile(r"[\s\-()]")
_MOBILE = re.compile(r"^1[3-9][0-9]{9}$")
MANAGE_TOKEN_BYTES = 32


class PiiError(RuntimeError):
    """加密相关错误的基类。"""


class PiiKeyError(PiiError, ConfigError):
    """密钥缺失或格式非法。"""


class PiiDecryptError(PiiError):
    """密文被篡改、AAD 不匹配或密钥不符。"""


class MobileFormatError(PiiError, ValueError):
    """手机号格式非法。"""


def _b64u_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64u_decode(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    try:
        return base64.urlsafe_b64decode(text + pad)
    except (binascii.Error, ValueError) as exc:
        raise PiiDecryptError("密文不是合法的 base64url 编码") from exc


def parse_key_material(raw: str) -> bytes:
    """把 SITE_PII_KEY 解析成 32 字节根密钥：64 位十六进制或 urlsafe base64。"""
    value = (raw or "").strip()
    if not value:
        raise PiiKeyError(
            f"缺少环境变量 {ENV_PII_KEY}：加密密钥只从环境变量读取，启动即报错"
        )
    if len(value) == KEY_BYTES * 2 and re.fullmatch(r"[0-9a-fA-F]{64}", value):
        return bytes.fromhex(value)
    try:
        material = _b64u_decode(value)
    except PiiDecryptError as exc:
        raise PiiKeyError(
            f"环境变量 {ENV_PII_KEY} 无法解析：请提供 32 字节密钥的 urlsafe base64 或 64 位十六进制"
        ) from exc
    if len(material) != KEY_BYTES:
        raise PiiKeyError(
            f"环境变量 {ENV_PII_KEY} 解析后为 {len(material)} 字节，要求 32 字节"
        )
    return material


def _derive(material: bytes, info: bytes) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(),
        length=KEY_BYTES,
        salt=_HKDF_SALT,
        info=info,
    ).derive(material)


def normalize_mobile(value: str) -> str:
    """规范化手机号：去空格/连字符/括号，剥离 +86，校验大陆号段。"""
    cleaned = _SEPARATORS.sub("", (value or "").strip())
    if cleaned.startswith("+86"):
        cleaned = cleaned[3:]
    elif len(cleaned) == 13 and cleaned.startswith("86"):
        cleaned = cleaned[2:]
    if not _MOBILE.fullmatch(cleaned):
        raise MobileFormatError("手机号格式非法：需为 11 位大陆手机号")
    return cleaned


def mask_mobile(value: str) -> str:
    """展示用脱敏：138****0001。"""
    cleaned = _SEPARATORS.sub("", (value or "").strip())
    if len(cleaned) < 7:
        return "*" * len(cleaned)
    return f"{cleaned[:3]}****{cleaned[-4:]}"


class PiiCipher:
    """手机号加密与盲索引。实例不可序列化，进程内单例即可。"""

    __slots__ = ("_aead", "_mac_key")

    def __init__(self, key_material: bytes) -> None:
        if len(key_material) != KEY_BYTES:
            raise PiiKeyError(f"根密钥必须为 {KEY_BYTES} 字节")
        self._aead = AESGCM(_derive(key_material, _INFO_ENC))
        self._mac_key = _derive(key_material, _INFO_MAC)

    @classmethod
    def from_env(cls) -> "PiiCipher":
        """从环境变量构造；缺失或非法直接抛 PiiKeyError（属 ConfigError）。"""
        return cls(parse_key_material(os.environ.get(ENV_PII_KEY, "")))

    def encrypt(self, plaintext: str, *, aad: bytes = AAD_MOBILE) -> str:
        if not isinstance(plaintext, str) or plaintext == "":
            raise PiiError("待加密内容不能为空")
        nonce = os.urandom(NONCE_BYTES)
        sealed = self._aead.encrypt(nonce, plaintext.encode("utf-8"), aad)
        return f"{CIPHER_VERSION}.{_b64u_encode(nonce + sealed)}"

    def decrypt(self, token: str, *, aad: bytes = AAD_MOBILE) -> str:
        if not isinstance(token, str) or "." not in token:
            raise PiiDecryptError("密文格式非法：缺少版本前缀")
        version, payload = token.split(".", 1)
        if version != CIPHER_VERSION:
            raise PiiDecryptError(f"不支持的密文版本 {version!r}")
        raw = _b64u_decode(payload)
        if len(raw) <= NONCE_BYTES:
            raise PiiDecryptError("密文长度非法")
        nonce, sealed = raw[:NONCE_BYTES], raw[NONCE_BYTES:]
        try:
            return self._aead.decrypt(nonce, sealed, aad).decode("utf-8")
        except InvalidTag as exc:
            raise PiiDecryptError("密文校验失败：密钥不符、AAD 不匹配或内容被篡改") from exc

    def blind_index(self, value: str) -> str:
        """归一化后做 HMAC-SHA256，返回 64 位小写十六进制。"""
        return self.blind_index_normalized(normalize_mobile(value))

    def blind_index_normalized(self, normalized: str) -> str:
        digest = hmac.new(
            self._mac_key, normalized.encode("utf-8"), hashlib.sha256
        ).digest()
        return digest.hex()

    @staticmethod
    def new_verify_code() -> str:
        """6 位数字核销码（前导零保留）。"""
        return f"{secrets.randbelow(1_000_000):06d}"

    @staticmethod
    def new_manage_token() -> str:
        """预约管理令牌：仅在创建响应中返回一次，库内只存哈希。"""
        return secrets.token_urlsafe(MANAGE_TOKEN_BYTES)

    @staticmethod
    def hash_token(token: str) -> str:
        """令牌哈希（sha256 十六进制）。令牌本身为 32 字节随机量，无需加盐。"""
        return hashlib.sha256((token or "").encode("utf-8")).hexdigest()
