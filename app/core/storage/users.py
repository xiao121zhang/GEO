"""系统用户表（geo_users）持久化操作。"""

from .connection import _execute, _fetch_one, _format_dt, _now_str, init_db


def _normalize_user_row(row: dict | None) -> dict | None:
    if not row:
        return None
    return {
        "id": int(row["id"]),
        "username": str(row["username"]),
        "password_hash": str(row["password_hash"]),
        "role": str(row.get("role") or "user"),
        "is_active": bool(row.get("is_active", 1)),
        "created_at": _format_dt(row.get("created_at")),
        "updated_at": _format_dt(row.get("updated_at")),
    }


def get_user_by_username(username: str) -> dict | None:
    init_db()
    uname = (username or "").strip()
    if not uname:
        return None
    row = _fetch_one(
        "SELECT id, username, password_hash, role, is_active, created_at, updated_at "
        "FROM geo_users WHERE username = ?",
        (uname,),
    )
    return _normalize_user_row(row)


def get_user_by_id(user_id: int) -> dict | None:
    init_db()
    row = _fetch_one(
        "SELECT id, username, password_hash, role, is_active, created_at, updated_at "
        "FROM geo_users WHERE id = ?",
        (int(user_id),),
    )
    return _normalize_user_row(row)


def create_user(username: str, password_hash: str, role: str = "user") -> dict:
    """注册新用户；若用户名已存在则抛出 ValueError。"""
    init_db()
    uname = (username or "").strip()
    if get_user_by_username(uname):
        raise ValueError("该用户名已被注册，请更换其他用户名")
    now = _now_str()
    user_role = "admin" if role == "admin" else "user"
    _, uid = _execute(
        """
        INSERT INTO geo_users (username, password_hash, role, is_active, created_at, updated_at)
        VALUES (?, ?, ?, 1, ?, ?)
        """,
        (uname, password_hash, user_role, now, now),
    )
    return {
        "id": uid,
        "username": uname,
        "role": user_role,
        "is_active": True,
        "created_at": now,
        "updated_at": now,
    }
