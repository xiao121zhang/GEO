"""用户认证与鉴权工具（纯标准库实现：明文密码存储 + HS256 JWT，仅限公司内网使用）。"""

import base64
import hashlib
import hmac
import json
import re
import time

import config

_USERNAME_RE = re.compile(r"^[\w\-\u4e00-\u9fff]{2,32}$")


def validate_username(raw: str) -> str:
    username = (raw or "").strip()
    if not _USERNAME_RE.fullmatch(username):
        raise ValueError("用户名需为 2～32 位中文、字母、数字、下划线或连字符")
    return username


def validate_password(raw: str) -> str:
    password = raw or ""
    if len(password) < 6 or len(password) > 64:
        raise ValueError("密码长度需在 6～64 位之间")
    return password


def hash_password(password: str) -> str:
    """内网模式：直接明文保存密码，方便管理员查库找回。"""
    return password or ""


def verify_password(password: str, stored_hash: str) -> bool:
    """比对输入密码与数据库存储密码（支持明文比对）。"""
    return hmac.compare_digest((password or "").encode("utf-8"), (stored_hash or "").encode("utf-8"))


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    pad = "=" * ((4 - len(segment) % 4) % 4)
    return base64.urlsafe_b64decode(segment + pad)


def create_access_token(user: dict, expire_hours: int | None = None) -> str:
    """签发 HS256 JWT 访问令牌。"""
    hours = expire_hours if expire_hours is not None else config.AUTH_TOKEN_EXPIRE_HOURS
    now = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "sub": int(user["id"]),
        "username": str(user["username"]),
        "role": str(user.get("role") or "user"),
        "iat": now,
        "exp": now + max(1, int(hours)) * 3600,
    }
    header_b64 = _b64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    payload_b64 = _b64url_encode(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    sig = hmac.new(config.AUTH_SECRET_KEY.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{header_b64}.{payload_b64}.{_b64url_encode(sig)}"


def verify_access_token(token: str) -> dict | None:
    """校验 HS256 JWT 签名与有效期，有效时返回 payload，无效返回 None。"""
    raw = (token or "").strip()
    parts = raw.split(".")
    if len(parts) != 3:
        return None
    header_b64, payload_b64, sig_b64 = parts
    try:
        signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
        expected_sig = hmac.new(
            config.AUTH_SECRET_KEY.encode("utf-8"), signing_input, hashlib.sha256
        ).digest()
        actual_sig = _b64url_decode(sig_b64)
        if not hmac.compare_digest(expected_sig, actual_sig):
            return None
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
        if not isinstance(payload, dict):
            return None
        if int(payload.get("exp", 0)) <= int(time.time()):
            return None
        if not isinstance(payload.get("sub"), int):
            return None
        return payload
    except Exception:
        return None
