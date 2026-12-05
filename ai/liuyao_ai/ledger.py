"""訂閱與加購包的權限帳本。

為什麼要另建一層：Vercel 的檔案系統唯讀，舊的 SQLite entitlement 在雲端寫不進去；
正式環境改用 Upstash Redis（REST），本機沒有 Upstash 時退回 SQLite。

資料形狀（全部是 JSON 字串）：
    ent:<user_id>           訂閱狀態 {tier,status,plan_key,subscription_id,customer_id,current_period_end,updated_at}
    pack:<user_id>          加購包剩餘題數（整數）
    link:sub:<subscription> 訂閱 ID → user_id
    link:cust:<customer>    Stripe 客戶 ID → user_id
    seen:<event_id>         已處理的事件（30 天 TTL，用於冪等）
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

import httpx

ROOT = Path(__file__).resolve().parent.parent.parent
DEFAULT_DB = ROOT / "ai" / "data" / "ledger.sqlite3"
EVENT_TTL = 30 * 86400

CONSUME_LUA = """
local left = tonumber(redis.call('GET', KEYS[1]) or '0')
local need = tonumber(ARGV[1])
if left < need then return -1 end
return redis.call('DECRBY', KEYS[1], need)
"""


def _env(name: str, default: str = "") -> str:
    if os.environ.get(name):
        return os.environ[name]
    for path in (ROOT / ".env", ROOT / "ai" / ".env"):
        try:
            for raw in path.read_text(encoding="utf-8-sig").splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                if key.strip() == name:
                    return value.strip().strip('"').strip("'")
        except OSError:
            continue
    return default


def redis_config() -> tuple[str, str]:
    url = (_env("UPSTASH_REDIS_REST_URL")
           or _env("KV_REST_API_URL")
           or _env("LIUYAO_REDIS_URL")).rstrip("/")
    token = (_env("UPSTASH_REDIS_REST_TOKEN")
             or _env("KV_REST_API_TOKEN")
             or _env("LIUYAO_REDIS_TOKEN"))
    return url, token


def configured() -> bool:
    url, token = redis_config()
    return bool(url and token)


# ────────────────────────────── 後端 ──────────────────────────────

class _RedisKV:
    """Upstash REST：每個方法對應一個 Redis 指令。"""

    def __init__(self, url: str, token: str):
        self.url = url
        self.token = token

    def cmd(self, *parts: Any) -> Any:
        try:
            with httpx.Client(timeout=8.0) as client:
                resp = client.post(
                    self.url,
                    headers={"Authorization": f"Bearer {self.token}",
                             "Content-Type": "application/json"},
                    json=[str(p) for p in parts],
                )
        except httpx.HTTPError as e:  # pragma: no cover - 網路錯誤
            raise LedgerError(f"連線 Redis 失敗：{type(e).__name__}") from e
        if resp.status_code >= 400:
            raise LedgerError(f"Redis HTTP {resp.status_code}")
        payload = resp.json()
        if isinstance(payload, dict) and payload.get("error"):
            raise LedgerError(str(payload["error"]))
        return payload.get("result") if isinstance(payload, dict) else None

    def get(self, key: str) -> str | None:
        return self.cmd("GET", key)

    def set(self, key: str, value: str, ttl: int = 0) -> None:
        if ttl:
            self.cmd("SET", key, value, "EX", ttl)
        else:
            self.cmd("SET", key, value)

    def set_nx(self, key: str, value: str, ttl: int = 0) -> bool:
        args = ["SET", key, value, "NX"]
        if ttl:
            args += ["EX", ttl]
        return bool(self.cmd(*args))

    def incr(self, key: str, amount: int) -> int:
        return int(self.cmd("INCRBY", key, amount) or 0)

    def hset(self, key: str, mapping: dict) -> None:
        args: list[Any] = ["HSET", key]
        for field, value in mapping.items():
            args += [field, value]
        self.cmd(*args)

    def hgetall(self, key: str) -> dict:
        values = self.cmd("HGETALL", key) or []
        return dict(zip(values[::2], values[1::2]))

    def consume(self, key: str, amount: int) -> int:
        return int(self.cmd("EVAL", CONSUME_LUA, "1", key, amount) or -1)


class _SqliteKV:
    """本機後備：單表 key/value，足夠開發與測試。"""

    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS kv (key TEXT PRIMARY KEY, value TEXT NOT NULL, expires INTEGER DEFAULT 0)"
        )
        self.conn.commit()

    def _alive(self, key: str) -> str | None:
        row = self.conn.execute(
            "SELECT value, expires FROM kv WHERE key = ?", (key,)).fetchone()
        if not row:
            return None
        value, expires = row
        if expires and expires < int(time.time()):
            self.conn.execute("DELETE FROM kv WHERE key = ?", (key,))
            self.conn.commit()
            return None
        return value

    def get(self, key: str) -> str | None:
        with self.lock:
            return self._alive(key)

    def set(self, key: str, value: str, ttl: int = 0) -> None:
        expires = int(time.time()) + ttl if ttl else 0
        with self.lock:
            self.conn.execute(
                "INSERT INTO kv (key, value, expires) VALUES (?, ?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value, expires = excluded.expires",
                (key, value, expires))
            self.conn.commit()

    def set_nx(self, key: str, value: str, ttl: int = 0) -> bool:
        with self.lock:
            if self._alive(key) is not None:
                return False
            self.set(key, value, ttl)
            return True

    def incr(self, key: str, amount: int) -> int:
        with self.lock:
            current = int(self._alive(key) or 0)
            self.set(key, str(current + amount))
            return current + amount

    def hset(self, key: str, mapping: dict) -> None:
        with self.lock:
            current = json.loads(self._alive(key) or "{}")
            current.update({k: str(v) for k, v in mapping.items()})
            self.set(key, json.dumps(current, ensure_ascii=False))

    def hgetall(self, key: str) -> dict:
        with self.lock:
            return json.loads(self._alive(key) or "{}")

    def consume(self, key: str, amount: int) -> int:
        with self.lock:
            current = int(self._alive(key) or 0)
            if current < amount:
                return -1
            self.set(key, str(current - amount))
            return current - amount


class LedgerError(RuntimeError):
    """帳本後端不可用。"""


_BACKEND: Any = None


def backend():
    """回傳目前可用的 KV 後端；優先用 Upstash，其次 SQLite。"""
    global _BACKEND
    if _BACKEND is not None:
        return _BACKEND
    url, token = redis_config()
    if url and token:
        _BACKEND = _RedisKV(url, token)
    else:
        raw = _env("LIUYAO_LEDGER_DB", str(DEFAULT_DB))
        path = Path(raw) if Path(raw).is_absolute() else ROOT / raw
        _BACKEND = _SqliteKV(path)
    return _BACKEND


def use_memory_backend() -> None:
    """測試用：換成全新的記憶體 SQLite。"""
    global _BACKEND
    _BACKEND = _SqliteKV(":memory:")


# ────────────────────────────── 帳本 ──────────────────────────────

class Ledger:
    """訂閱狀態、加購包題數與事件冪等。"""

    def __init__(self, kv=None):
        self.kv = kv if kv is not None else backend()

    # —— 訂閱 ——
    def get(self, user_id: str) -> dict:
        if not user_id:
            return {}
        raw = self.kv.hgetall(f"ent:{user_id}")
        if not raw:
            return {}
        out = dict(raw)
        for key in ("current_period_end", "updated_at"):
            try:
                out[key] = int(out.get(key) or 0)
            except ValueError:
                out[key] = 0
        return out

    def update(self, user_id: str, **fields) -> None:
        if not user_id:
            return
        mapping = {k: str(v) for k, v in fields.items() if v is not None}
        mapping["updated_at"] = str(int(time.time()))
        self.kv.hset(f"ent:{user_id}", mapping)

    def tier(self, user_id: str) -> str:
        record = self.get(user_id)
        if not record:
            return "free"
        status = str(record.get("status") or "")
        if status not in ("active", "trialing", "past_due"):
            return "free"
        tier = str(record.get("tier") or "free")
        return tier if tier in ("light", "standard", "premium") else "free"

    # —— 加購包 ——
    def pack(self, user_id: str) -> int:
        if not user_id:
            return 0
        try:
            return max(0, int(self.kv.get(f"pack:{user_id}") or 0))
        except (TypeError, ValueError):
            return 0

    def add_pack(self, user_id: str, amount: int, ref: str = "") -> int:
        """加題數；ref 用來避免同一筆付款重複加。"""
        if not user_id or amount <= 0:
            return self.pack(user_id)
        if ref and not self.kv.set_nx(f"packed:{ref}", "1", EVENT_TTL):
            return self.pack(user_id)
        return self.kv.incr(f"pack:{user_id}", amount)

    def consume_pack(self, user_id: str, amount: int = 1) -> int:
        if not user_id or amount <= 0:
            return self.pack(user_id)
        return self.kv.consume(f"pack:{user_id}", amount)

    # —— Stripe 物件對應 ——
    def link(self, kind: str, object_id: str, user_id: str) -> None:
        if kind in ("sub", "cust") and object_id and user_id:
            self.kv.set(f"link:{kind}:{object_id}", user_id)

    def uid_for(self, kind: str, object_id: str) -> str:
        if kind not in ("sub", "cust") or not object_id:
            return ""
        return self.kv.get(f"link:{kind}:{object_id}") or ""

    # —— 冪等 ——
    def first_time(self, event_id: str) -> bool:
        if not event_id:
            return True
        return self.kv.set_nx(f"seen:{event_id}", "1", EVENT_TTL)
