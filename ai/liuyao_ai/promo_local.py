"""Promo 的本機開發後備（SQLite）；Vercel 不會使用。"""

from __future__ import annotations

from contextlib import closing

import os
import sqlite3
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_DB = ROOT / "ai" / "data" / "promo.local.sqlite3"
_LOCK = threading.Lock()


def _path() -> Path:
    return Path(os.environ.get("LIUYAO_PROMO_DB", str(DEFAULT_DB)))


def _conn() -> sqlite3.Connection:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), timeout=10, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS promo_codes (
          code TEXT PRIMARY KEY,
          credits INTEGER NOT NULL,
          max_uses INTEGER NOT NULL DEFAULT 0,
          used_count INTEGER NOT NULL DEFAULT 0,
          active INTEGER NOT NULL DEFAULT 1,
          expires_at INTEGER NOT NULL DEFAULT 0,
          admin_only INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS promo_redemptions (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          code TEXT NOT NULL,
          user_id TEXT NOT NULL,
          credits_added INTEGER NOT NULL,
          redeemed_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS promo_redemptions_user
          ON promo_redemptions (user_id, code);
        CREATE TABLE IF NOT EXISTS promo_credits (
          user_id TEXT PRIMARY KEY,
          credits INTEGER NOT NULL DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS promo_attempts (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          user_id TEXT NOT NULL,
          attempted_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS promo_attempts_user
          ON promo_attempts (user_id, attempted_at);
    """)
    return conn


def _row(row) -> dict:
    return dict(row) if row else {}


def get_credits(user_id: str) -> int:
    with _LOCK, closing(_conn()) as conn:
        row = conn.execute(
            "SELECT credits FROM promo_credits WHERE user_id = ?", (user_id,)
        ).fetchone()
        return max(0, int(row["credits"])) if row else 0


def consume(user_id: str, amount: int = 1) -> int:
    with _LOCK, closing(_conn()) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT credits FROM promo_credits WHERE user_id = ?", (user_id,)
            ).fetchone()
            left = int(row["credits"]) if row else 0
            if left < amount:
                conn.execute("ROLLBACK")
                return -1
            conn.execute(
                "UPDATE promo_credits SET credits = credits - ? WHERE user_id = ?",
                (amount, user_id),
            )
            conn.execute("COMMIT")
            return left - amount
        except Exception:
            conn.execute("ROLLBACK")
            raise


def refund(user_id: str, amount: int = 1) -> int:
    """退回一次已扣的 Promo 題數（拒答時用）。"""
    if amount <= 0:
        return get_credits(user_id)
    with _LOCK, closing(_conn()) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute(
                "INSERT INTO promo_credits (user_id, credits) VALUES (?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET credits = credits + excluded.credits",
                (user_id, amount),
            )
            conn.execute("COMMIT")
            return get_credits(user_id)
        except Exception:
            conn.execute("ROLLBACK")
            raise


def redeem(user_id: str, code: str, is_admin: bool = False) -> dict:
    now = int(time.time())
    with _LOCK, closing(_conn()) as conn:
        try:
            conn.execute("BEGIN IMMEDIATE")
            if not is_admin:
                attempts = conn.execute(
                    "SELECT COUNT(*) AS n FROM promo_attempts "
                    "WHERE user_id = ? AND attempted_at >= ?",
                    (user_id, now - 600),
                ).fetchone()["n"]
                if attempts >= 8:
                    conn.execute("ROLLBACK")
                    return {"error": "rate_limited"}
            conn.execute(
                "INSERT INTO promo_attempts (user_id, attempted_at) VALUES (?, ?)",
                (user_id, now),
            )
            row = conn.execute(
                "SELECT * FROM promo_codes WHERE code = ?", (code,)
            ).fetchone()
            if not row:
                conn.execute("COMMIT")
                return {"error": "not_found"}
            if not int(row["active"]):
                conn.execute("COMMIT")
                return {"error": "inactive"}
            if int(row["expires_at"]) and now >= int(row["expires_at"]):
                conn.execute("COMMIT")
                return {"error": "expired"}
            if int(row["admin_only"]) and not is_admin:
                conn.execute("COMMIT")
                return {"error": "not_found"}
            if not is_admin:
                used = int(row["used_count"])
                max_uses = int(row["max_uses"])
                if max_uses > 0 and used >= max_uses:
                    conn.execute("COMMIT")
                    return {"error": "used_up"}
                duplicate = conn.execute(
                    "SELECT 1 FROM promo_redemptions WHERE code = ? AND user_id = ?",
                    (code, user_id),
                ).fetchone()
                if duplicate:
                    conn.execute("COMMIT")
                    return {"error": "already"}
            credits = int(row["credits"])
            if credits <= 0:
                conn.execute("COMMIT")
                return {"error": "invalid"}

            conn.execute(
                "INSERT INTO promo_redemptions "
                "(code, user_id, credits_added, redeemed_at) VALUES (?, ?, ?, ?)",
                (code, user_id, credits, now),
            )
            conn.execute(
                "UPDATE promo_codes SET used_count = used_count + 1 WHERE code = ?",
                (code,),
            )
            conn.execute(
                "INSERT INTO promo_credits (user_id, credits) VALUES (?, ?) "
                "ON CONFLICT(user_id) DO UPDATE SET credits = credits + excluded.credits",
                (user_id, credits),
            )
            conn.execute("COMMIT")
            total = conn.execute(
                "SELECT credits FROM promo_credits WHERE user_id = ?", (user_id,)
            ).fetchone()["credits"]
            return {"success": True, "code": code, "credits_added": credits,
                    "promo_credits": int(total)}
        except Exception:
            conn.execute("ROLLBACK")
            raise


def upsert_code(code: str, credits: int, max_uses: int, active: bool,
                expires_at: int, admin_only: bool) -> dict:
    with _LOCK, closing(_conn()) as conn:
        conn.execute(
            "INSERT INTO promo_codes "
            "(code, credits, max_uses, used_count, active, expires_at, admin_only) "
            "VALUES (?, ?, ?, 0, ?, ?, ?) "
            "ON CONFLICT(code) DO UPDATE SET "
            "credits = excluded.credits, max_uses = excluded.max_uses, "
            "active = excluded.active, expires_at = excluded.expires_at, "
            "admin_only = excluded.admin_only",
            (code, credits, max_uses, 1 if active else 0, expires_at,
             1 if admin_only else 0),
        )
    return get_code(code)


def get_code(code: str) -> dict:
    with _LOCK, closing(_conn()) as conn:
        row = conn.execute(
            "SELECT * FROM promo_codes WHERE code = ?", (code,)
        ).fetchone()
    if not row:
        return {}
    return {
        "code": row["code"], "credits": int(row["credits"]),
        "max_uses": int(row["max_uses"]), "used_count": int(row["used_count"]),
        "active": bool(row["active"]), "expires_at": int(row["expires_at"]),
        "admin_only": bool(row["admin_only"]),
    }


def list_codes() -> list[dict]:
    with _LOCK, closing(_conn()) as conn:
        rows = conn.execute("SELECT code FROM promo_codes ORDER BY code").fetchall()
    return [get_code(row["code"]) for row in rows]


def recent_redemptions(limit: int = 20) -> list[dict]:
    with _LOCK, closing(_conn()) as conn:
        rows = conn.execute(
            "SELECT code, user_id, credits_added, redeemed_at "
            "FROM promo_redemptions ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(row) for row in rows]
