"""Promo code redemption backed by Upstash Redis.

設計：
* 優惠碼與兌換紀錄存在 Redis，不經過 Supabase。
* 兌換用單一 Lua script 完成：Rate Limit、碼狀態、期限、上限、同人重複、
  使用次數、使用者 Promo 題數、兌換紀錄，全部原子處理。
* 使用者的一般登入題數仍留在 Supabase；本模組只管理 Promo 題數。
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Any

import httpx

from . import promo_local as local_store

ROOT = Path(__file__).resolve().parent.parent.parent
log = logging.getLogger("liuyao.promo")

CODE_RE = re.compile(r"^[A-Z0-9_-]{1,32}$")
RATE_WINDOW_SECONDS = 600
RATE_MAX_ATTEMPTS = 8

DEFAULT_CODES = {
    "ADMINZHIJI50": {"credits": 50, "admin_only": False, "active": True},
    "FOLLOW5": {"credits": 5, "admin_only": False, "active": True},
}

REDEEM_SCRIPT = r"""
local codeKey = KEYS[1]
local usersKey = KEYS[2]
local userCreditsKey = KEYS[3]
local logKey = KEYS[4]
local attemptsKey = KEYS[5]
local userId = ARGV[1]
local now = tonumber(ARGV[2])
local window = tonumber(ARGV[3])
local maxAttempts = tonumber(ARGV[4])
local code = ARGV[5]
local isAdmin = ARGV[6]

local attempts = tonumber(redis.call('INCR', attemptsKey))
if attempts == 1 then
  redis.call('EXPIRE', attemptsKey, window)
end
if isAdmin ~= '1' and attempts > maxAttempts then
  return {'rate_limited'}
end

if redis.call('EXISTS', codeKey) == 0 then
  return {'not_found'}
end
if redis.call('HGET', codeKey, 'active') ~= '1' then
  return {'inactive'}
end

local expiresAt = tonumber(redis.call('HGET', codeKey, 'expires_at') or '0')
if expiresAt > 0 and now >= expiresAt then
  return {'expired'}
end

local maxUses = tonumber(redis.call('HGET', codeKey, 'max_uses') or '0')
local used = tonumber(redis.call('HGET', codeKey, 'used_count') or '0')
if isAdmin ~= '1' and maxUses > 0 and used >= maxUses then
  return {'used_up'}
end

local adminOnly = redis.call('HGET', codeKey, 'admin_only') or '0'
if adminOnly == '1' and isAdmin ~= '1' then
  return {'not_found'}
end

if isAdmin ~= '1' and redis.call('SISMEMBER', usersKey, userId) == 1 then
  return {'already'}
end

local credits = tonumber(redis.call('HGET', codeKey, 'credits') or '0')
if credits <= 0 then
  return {'invalid'}
end

redis.call('SADD', usersKey, userId)
redis.call('HINCRBY', codeKey, 'used_count', 1)
local total = redis.call('INCRBY', userCreditsKey, credits)
redis.call('RPUSH', logKey, cjson.encode({
  code = code,
  user_id = userId,
  credits = credits,
  at = now
}))
redis.call('LTRIM', logKey, -10000, -1)
return {'ok', tostring(credits), tostring(total)}
"""

CONSUME_SCRIPT = r"""
local left = tonumber(redis.call('GET', KEYS[1]) or '0')
if left <= 0 then
  return -1
end
return redis.call('DECRBY', KEYS[1], tonumber(ARGV[1]))
"""


class PromoError(RuntimeError):
    """優惠碼無效、停用、過期、達上限或已兌換。"""


class PromoRateLimited(PromoError):
    """嘗試次數過多。"""


class PromoUnavailable(RuntimeError):
    """Upstash 未設定或暫時不可用。"""


def _load_env() -> None:
    for path in (ROOT / ".env", ROOT / "ai" / ".env"):
        if not path.is_file():
            continue
        try:
            for raw in path.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, value = line.split("=", 1)
                key = key.strip()
                value = value.strip().strip('"').strip("'")
                if key and key not in os.environ:
                    os.environ[key] = value
        except OSError:
            pass


_load_env()


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _base_url() -> str:
    return (
        _env("UPSTASH_REDIS_REST_URL")
        or _env("KV_REST_API_URL")
        or _env("LIUYAO_REDIS_URL")
    ).rstrip("/")


def _token() -> str:
    return (
        _env("UPSTASH_REDIS_REST_TOKEN")
        or _env("KV_REST_API_TOKEN")
        or _env("LIUYAO_REDIS_TOKEN")
    )


def configured() -> bool:
    return bool(_base_url() and _token())


def _use_local() -> bool:
    """沒有 Upstash 時，本機用 SQLite；Vercel 仍要求設定 Upstash。"""
    return not configured() and not os.environ.get("VERCEL")


def available() -> bool:
    return configured() or _use_local()


def normalize_code(code: str) -> str:
    normalized = (code or "").strip().upper()
    if not normalized:
        raise PromoError("請輸入優惠碼")
    if not CODE_RE.fullmatch(normalized):
        raise PromoError("優惠碼格式不正確")
    return normalized


def _command(*parts: Any) -> Any:
    if not configured():
        raise PromoUnavailable("兌換服務尚未設定")
    url = _base_url()
    try:
        with httpx.Client(timeout=12.0) as client:
            response = client.post(
                url,
                headers={
                    "Authorization": f"Bearer {_token()}",
                    "Content-Type": "application/json",
                },
                json=list(parts),
            )
    except httpx.HTTPError as e:
        raise PromoUnavailable("兌換服務暫時不可用") from e
    if response.status_code >= 400:
        raise PromoUnavailable("兌換服務暫時不可用")
    try:
        payload = response.json()
    except ValueError as e:
        raise PromoUnavailable("兌換服務回應格式錯誤") from e
    if isinstance(payload, dict) and payload.get("error"):
        raise PromoUnavailable(str(payload["error"]))
    return payload.get("result") if isinstance(payload, dict) else None


def _eval(script: str, keys: list[str], args: list[Any]) -> Any:
    return _command("EVAL", script, str(len(keys)), *keys, *[str(a) for a in args])


def _code_key(code: str) -> str:
    return f"promo:code:{code}"


def _users_key(code: str) -> str:
    return f"promo:code:{code}:users"


def _user_credits_key(user_id: str) -> str:
    return f"promo:user:{user_id}:credits"


def _attempts_key(user_id: str) -> str:
    return f"promo:attempts:{user_id}"


def _ensure_default(code: str) -> None:
    """內建碼不存在時自動建立；已存在則保留管理員的設定。"""
    spec = DEFAULT_CODES.get(code)
    if not spec:
        return
    if _use_local():
        if local_store.get_code(code):
            return
        upsert_code(
            code,
            credits=spec["credits"],
            max_uses=0,
            active=spec["active"],
            admin_only=spec["admin_only"],
        )
        return
    key = _code_key(code)
    if _command("EXISTS", key):
        return
    upsert_code(
        code,
        credits=spec["credits"],
        max_uses=0,
        active=spec["active"],
        admin_only=spec["admin_only"],
    )


def get_credits(user_id: str) -> int:
    if not user_id:
        return 0
    if _use_local():
        return local_store.get_credits(user_id)
    if not configured():
        return 0
    try:
        value = _command("GET", _user_credits_key(user_id))
        return max(0, int(value or 0))
    except (PromoUnavailable, TypeError, ValueError) as e:
        log.warning("promo get credits failed: %s", type(e).__name__)
        return 0


def consume(user_id: str, amount: int = 1) -> int:
    """原子扣 Promo 題數；成功回傳剩餘，沒有額度回傳 -1。"""
    if amount <= 0:
        return get_credits(user_id)
    if _use_local():
        return local_store.consume(user_id, amount)
    try:
        value = _eval(CONSUME_SCRIPT, [_user_credits_key(user_id)], [amount])
        return int(value)
    except (PromoUnavailable, TypeError, ValueError) as e:
        log.warning("promo consume failed: %s", type(e).__name__)
        return -1


def refund_credits(user_id: str, amount: int = 1) -> int:
    """退回一次已扣的 Promo 題數（模型拒答時用）。"""
    if not user_id or amount <= 0:
        return get_credits(user_id)
    if _use_local():
        return local_store.refund(user_id, amount)
    try:
        value = _command("INCRBY", _user_credits_key(user_id), amount)
        return int(value)
    except (PromoUnavailable, TypeError, ValueError) as e:
        log.warning("promo refund failed: %s", type(e).__name__)
        return -1


def redeem(user_id: str, code: str, is_admin: bool = False) -> dict:
    """兌換優惠碼；所有檢查與寫入在同一個 Redis Lua script 完成。

    is_admin=True 時跳過 Rate Limit、每人一次與 max_uses 限制；
    `admin_only` 的碼仍只允許 admin 使用。
    """
    if not user_id:
        raise PromoError("請先登入")
    normalized = normalize_code(code)
    _ensure_default(normalized)
    if _use_local():
        result = local_store.redeem(user_id, normalized, is_admin=is_admin)
        if result.get("success"):
            return result
        status = result.get("error") or ""
        if status == "rate_limited":
            raise PromoRateLimited("嘗試次數過多，請 10 分鐘後再試")
        if status == "not_found":
            raise PromoError("優惠碼無效")
        if status == "inactive":
            raise PromoError("優惠碼已停用")
        if status == "expired":
            raise PromoError("優惠碼已過期")
        if status == "used_up":
            raise PromoError("優惠碼已達使用上限")
        if status == "already":
            raise PromoError("你已兌換過此碼")
        raise PromoUnavailable("兌換服務回應格式錯誤")
    try:
        result = _eval(
            REDEEM_SCRIPT,
            [
                _code_key(normalized),
                _users_key(normalized),
                _user_credits_key(user_id),
                "promo:redemptions",
                _attempts_key(user_id),
            ],
            [user_id, int(time.time()), RATE_WINDOW_SECONDS,
             RATE_MAX_ATTEMPTS, normalized, "1" if is_admin else "0"],
        )
    except PromoUnavailable:
        raise

    status = result[0] if isinstance(result, list) and result else ""
    if status == "ok":
        return {
            "success": True,
            "code": normalized,
            "credits_added": int(result[1]),
            "promo_credits": int(result[2]),
        }
    if status == "rate_limited":
        raise PromoRateLimited("嘗試次數過多，請 10 分鐘後再試")
    if status == "not_found":
        raise PromoError("優惠碼無效")
    if status == "inactive":
        raise PromoError("優惠碼已停用")
    if status == "expired":
        raise PromoError("優惠碼已過期")
    if status == "used_up":
        raise PromoError("優惠碼已達使用上限")
    if status == "already":
        raise PromoError("你已兌換過此碼")
    raise PromoUnavailable("兌換服務回應格式錯誤")


def upsert_code(code: str, credits: int, max_uses: int = 0,
                active: bool = True, expires_at: int = 0,
                admin_only: bool = False) -> dict:
    """建立或更新優惠碼（管理／測試用，不會重置已使用次數）。"""
    normalized = normalize_code(code)
    if credits <= 0:
        raise ValueError("credits 必須大於 0")
    if max_uses < 0:
        raise ValueError("max_uses 不可小於 0")
    if _use_local():
        return local_store.upsert_code(
            normalized, credits=credits, max_uses=max_uses,
            active=active, expires_at=expires_at, admin_only=admin_only,
        )
    key = _code_key(normalized)
    _command(
        "HSET", key,
        "credits", credits,
        "max_uses", max_uses,
        "active", "1" if active else "0",
        "expires_at", expires_at,
        "admin_only", "1" if admin_only else "0",
    )
    _command("HSETNX", key, "used_count", 0)
    _command("SADD", "promo:codes", normalized)
    return get_code(normalized) or {}


def seed_defaults() -> list[dict]:
    """建立內建兩個碼；已存在時不改動（可用 promo_admin.py seed 執行）。"""
    output = []
    for code, spec in DEFAULT_CODES.items():
        _ensure_default(code)
        output.append(get_code(code))
    return output


def get_code(code: str) -> dict:
    normalized = normalize_code(code)
    if _use_local():
        return local_store.get_code(normalized)
    values = _command("HGETALL", _code_key(normalized))
    if not values:
        return {}
    data = dict(zip(values[::2], values[1::2]))
    return {
        "code": normalized,
        "credits": int(data.get("credits") or 0),
        "max_uses": int(data.get("max_uses") or 0),
        "used_count": int(data.get("used_count") or 0),
        "active": data.get("active") == "1",
        "expires_at": int(data.get("expires_at") or 0),
        "admin_only": data.get("admin_only") == "1",
    }


def list_codes() -> list[dict]:
    if _use_local():
        return local_store.list_codes()
    codes = _command("SMEMBERS", "promo:codes") or []
    output = []
    for code in codes:
        try:
            item = get_code(code)
        except PromoError:
            continue
        if item:
            output.append(item)
    return sorted(output, key=lambda item: item["code"])


def recent_redemptions(limit: int = 20) -> list[dict]:
    if _use_local():
        return local_store.recent_redemptions(limit)
    rows = _command("LRANGE", "promo:redemptions", -limit, -1) or []
    output = []
    for raw in rows:
        try:
            output.append(json.loads(raw))
        except (TypeError, ValueError):
            continue
    return output
