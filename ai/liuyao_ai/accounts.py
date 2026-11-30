"""Supabase 登入驗證與每日／一次性額度。

設計：
* 未登入：以簽名 cookie 記錄「今日已用幾題」，每日 1 題。
* 已登入：Supabase `user_metadata` 記錄每日 1 題與一次性 5 題額度；
  以使用者的 access token 呼叫 `/auth/v1/user` 更新，不需要 service role key。
* 所有日期以香港時區計算。

注意：訪客額度靠 cookie，清 cookie 可重置；若要更嚴格，需另接
Postgres/KV 依 IP 或裝置記錄。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import os
import secrets
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

ROOT = Path(__file__).resolve().parent.parent.parent
TZ = ZoneInfo("Asia/Hong_Kong")
log = logging.getLogger("liuyao.accounts")

GUEST_COOKIE = "ly_guest"
COOKIE_MAX_AGE = 7 * 24 * 3600
FREE_PER_DAY = 1
LOGIN_BONUS = 5

# user_metadata 欄位
M_BONUS_GRANTED = "liuyao_bonus_granted"
M_CREDITS = "liuyao_credits"
M_FREE_DAY = "liuyao_free_day"
M_FREE_USED = "liuyao_free_used"


class AuthError(RuntimeError):
    """登入憑證無效或過期。"""


class QuotaError(RuntimeError):
    """Supabase 或額度服務暫時不可用。"""


class PromoError(RuntimeError):
    """優惠碼兌換失敗（格式錯誤、已用過、活動不存在等）。"""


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


def _base_url() -> str:
    return _env("SUPABASE_URL").rstrip("/")


def _anon_key() -> str:
    return _env("SUPABASE_ANON_KEY")


def configured() -> bool:
    return bool(_base_url() and _anon_key())


def public_config() -> dict | None:
    """回傳可安全放到前端的 Supabase 設定（publishable key 本就公開）。"""
    if not configured():
        return None
    return {"url": _base_url(), "anon_key": _anon_key()}


def _today() -> str:
    return datetime.now(TZ).date().isoformat()


def _headers(token: str | None = None) -> dict[str, str]:
    key = _anon_key()
    return {
        "apikey": key,
        "Authorization": f"Bearer {token or key}",
        "Content-Type": "application/json",
    }


def _quota_error(response: httpx.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        data = {}
    message = data.get("msg") or data.get("message") or data.get("error_description")
    return f"Supabase {response.status_code}" + (f"：{message}" if message else "")


# ────────────────────────────── Supabase ──────────────────────────────

def verify_token(token: str) -> dict | None:
    """以 Supabase 驗證 access token；無效回 None。"""
    if not token:
        return None
    if not configured():
        raise QuotaError("尚未設定 SUPABASE_URL／SUPABASE_ANON_KEY")
    try:
        with httpx.Client(timeout=10.0) as client:
            r = client.get(f"{_base_url()}/auth/v1/user", headers=_headers(token))
    except httpx.HTTPError as e:
        raise QuotaError(f"連線 Supabase 失敗：{type(e).__name__}") from e
    if r.status_code in (401, 403):
        return None
    if r.status_code != 200:
        raise QuotaError(_quota_error(r))
    return r.json()


def _update_metadata(token: str, metadata: dict) -> dict:
    try:
        with httpx.Client(timeout=10.0) as client:
            r = client.put(
                f"{_base_url()}/auth/v1/user",
                headers=_headers(token),
                json={"data": metadata},
            )
    except httpx.HTTPError as e:
        raise QuotaError(f"連線 Supabase 失敗：{type(e).__name__}") from e
    if r.status_code != 200:
        raise QuotaError(_quota_error(r))
    return r.json()


# ────────────────────────────── 訪客 cookie ──────────────────────────────

def _secret() -> str:
    secret = _env("LIUYAO_QUOTA_SECRET") or _env("SUPABASE_SERVICE_ROLE_KEY")
    return secret or "liuyao-development-quota-secret"


def _b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64d(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


def guest_cookie_value(day: str, used: int) -> str:
    payload = json.dumps(
        {"d": day, "u": int(used)}, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    sig = hmac.new(_secret().encode("utf-8"), payload, hashlib.sha256).digest()[:16]
    return _b64e(payload) + "." + _b64e(sig)


def parse_guest_cookie(value: str | None) -> tuple[str, int]:
    """回傳 (day, used)；簽名錯誤或格式不對時視為新訪客。"""
    if not value or "." not in value:
        return _today(), 0
    raw_part, sig_part = value.split(".", 1)
    try:
        raw = _b64d(raw_part)
        sig = _b64d(sig_part)
    except (ValueError, TypeError):
        return _today(), 0
    expected = hmac.new(_secret().encode("utf-8"), raw, hashlib.sha256).digest()[:16]
    if not hmac.compare_digest(expected, sig):
        return _today(), 0
    try:
        data = json.loads(raw.decode("utf-8"))
        day = str(data.get("d") or "")
        used = max(0, int(data.get("u") or 0))
    except (ValueError, TypeError):
        return _today(), 0
    return (day or _today()), used


# ────────────────────────────── 額度計算 ──────────────────────────────

def _payload(*, logged_in: bool, email: str | None, credits: int,
             free_remaining: int, guest_remaining: int | None,
             allowed: bool) -> dict:
    remaining = (free_remaining + credits) if logged_in else (guest_remaining or 0)
    limit_reached = remaining <= 0
    return {
        "logged_in": logged_in,
        "email": email,
        "credits": credits,
        "free_remaining": free_remaining,
        "guest_remaining": guest_remaining,
        "remaining": remaining,
        "allowed": allowed,
        "limit_reached": limit_reached,
        "needs_login": (not logged_in) and not allowed,
    }


def _guest_quota(cookie: str | None, consume: bool) -> tuple[dict, str | None]:
    day, used = parse_guest_cookie(cookie)
    today = _today()
    if day != today:
        day, used = today, 0
    allowed = used < FREE_PER_DAY
    new_cookie = None
    if consume and allowed:
        used += 1
        new_cookie = guest_cookie_value(day, used)
    left = max(0, FREE_PER_DAY - used)
    return (
        _payload(
            logged_in=False,
            email=None,
            credits=0,
            free_remaining=0,
            guest_remaining=left,
            allowed=allowed,
        ),
        new_cookie,
    )


def _user_quota(user: dict, token: str, consume: bool) -> tuple[dict, None]:
    meta = dict(user.get("user_metadata") or {})
    changed = False

    if not meta.get(M_BONUS_GRANTED):
        meta[M_BONUS_GRANTED] = True
        meta[M_CREDITS] = LOGIN_BONUS
        changed = True

    credits = max(0, int(meta.get(M_CREDITS) or 0))
    today = _today()
    if str(meta.get(M_FREE_DAY) or "") != today:
        meta[M_FREE_DAY] = today
        meta[M_FREE_USED] = 0
        changed = True
    used = max(0, int(meta.get(M_FREE_USED) or 0))

    free_left = max(0, FREE_PER_DAY - used)
    can_ask = (free_left + credits) > 0
    allowed = can_ask
    if consume:
        if free_left > 0:
            used += 1
            free_left -= 1
            meta[M_FREE_USED] = used
            changed = True
        elif credits > 0:
            credits -= 1
            meta[M_CREDITS] = credits
            changed = True
        else:
            allowed = False

    if changed:
        _update_metadata(token, meta)

    return (
        _payload(
            logged_in=True,
            email=user.get("email"),
            credits=credits,
            free_remaining=free_left,
            guest_remaining=None,
            allowed=allowed,
        ),
        None,
    )


def check(token: str | None = None, guest_cookie: str | None = None,
          consume: bool = False) -> tuple[dict, str | None]:
    """檢查額度；consume=True 時扣一次。

    Returns:
        (quota, new_guest_cookie)。new_guest_cookie 只在訪客扣額度後有值。
    Raises:
        AuthError: token 過期／無效。
        QuotaError: Supabase 未設定或暫時不可用。
    """
    if token:
        user = verify_token(token)
        if not user:
            raise AuthError("登入已過期，請重新登入")
        return _user_quota(user, token, consume)
    return _guest_quota(guest_cookie, consume)


def subscription_status(token: str | None) -> dict:
    """檢查訂閱狀態（用於解鎖自訂 API）。

    優先序：
    1. `LIUYAO_SUBSCRIPTION_OVERRIDE=1`（本機開發用）
    2. Supabase `user_metadata.liuyao_subscribed == true`
    3. 以登入者 Email 查 Stripe 的 active／trialing 訂閱
    """
    empty = {"subscribed": False, "logged_in": False, "plan": "", "status": ""}
    if not token:
        return empty
    user = verify_token(token)
    if not user:
        raise AuthError("登入已過期，請重新登入")

    email = str(user.get("email") or "")
    meta = user.get("user_metadata") or {}
    if str(_env("LIUYAO_SUBSCRIPTION_OVERRIDE") or "").lower() in ("1", "true", "yes"):
        return {"subscribed": True, "logged_in": True, "plan": "override",
                "status": "active", "email": email, "source": "override"}
    if meta.get("liuyao_subscribed") is True:
        return {"subscribed": True, "logged_in": True, "plan": "monthly",
                "status": "active", "email": email, "source": "metadata"}

    try:
        from . import billing
        cfg = billing.BillingConfig.load()
        if cfg.configured() and email:
            customers = billing._request(
                cfg, "GET", "/customers", query={"email": email, "limit": 1})
            rows = customers.get("data") or []
            if rows:
                customer_id = rows[0].get("id")
                subs = billing._request(
                    cfg, "GET", "/subscriptions",
                    query={"customer": customer_id, "status": "all", "limit": 10},
                )
                for sub in subs.get("data") or []:
                    status = str(sub.get("status") or "")
                    if status in ("active", "trialing"):
                        return {
                            "subscribed": True,
                            "logged_in": True,
                            "plan": "monthly",
                            "status": status,
                            "email": email,
                            "source": "stripe",
                        }
    except Exception as e:
        # Stripe 暫時不可用時不要誤判為已訂閱
        log.warning("subscription check failed: %s", type(e).__name__)

    return {"subscribed": False, "logged_in": True, "plan": "",
            "status": "", "email": email, "source": "none"}


def redeem_promo(token: str, code: str) -> dict:
    """呼叫 Supabase RPC `redeem_promo_code`，並把新增題數同步到 user_metadata。

    Supabase 函式若已自行更新 user_metadata，這裡不重複加；
    若它只寫入其他表，這裡補寫 `liuyao_credits`，讓本 App 的額度立即反映。
    """
    code = (code or "").strip().upper()
    if not code:
        raise PromoError("請輸入優惠碼")
    if not token:
        raise AuthError("請先登入")
    user = verify_token(token)
    if not user:
        raise AuthError("登入已過期，請重新登入")
    before_meta = dict(user.get("user_metadata") or {})
    before_credits = max(0, int(before_meta.get(M_CREDITS) or 0))

    try:
        with httpx.Client(timeout=15.0) as client:
            response = client.post(
                f"{_base_url()}/rest/v1/rpc/redeem_promo_code",
                headers=_headers(token),
                json={"input_code": code},
            )
    except httpx.HTTPError as e:
        raise QuotaError(f"連線 Supabase 失敗：{type(e).__name__}") from e

    log.warning("redeem_promo_code status=%s body=%s",
                response.status_code, (getattr(response, "text", "") or "")[:400])
    if response.status_code == 404:
        raise PromoError("兌換功能尚未設定（Supabase RPC redeem_promo_code 回傳 404）")
    if response.status_code in (401, 403):
        raise AuthError("登入已過期，請重新登入")
    if response.status_code != 200:
        raise PromoError(f"{_quota_error(response)}（RPC HTTP {response.status_code}）")

    try:
        payload = response.json()
    except ValueError as e:
        raise PromoError("兌換回應格式錯誤") from e
    if isinstance(payload, list):
        payload = payload[0] if payload else {}
    if not isinstance(payload, dict):
        raise PromoError("兌換回應格式錯誤")
    if not payload.get("success"):
        message = payload.get("error") or payload.get("message") or "優惠碼無效或已使用"
        raise PromoError(str(message))

    try:
        added = max(0, int(payload.get("credits_added") or 0))
    except (TypeError, ValueError):
        added = 0

    # 重新讀取使用者，判斷 RPC 是否已更新 user_metadata；沒有才補寫。
    fresh = verify_token(token) or user
    meta = dict(fresh.get("user_metadata") or {})
    current = max(0, int(meta.get(M_CREDITS) or 0))
    if added and current <= before_credits:
        meta[M_CREDITS] = before_credits + added
        _update_metadata(token, meta)
        current = meta[M_CREDITS]

    quota, _ = check(token, None, consume=False)
    return {
        "success": True,
        "credits_added": added,
        "credits": current,
        "quota": quota,
    }


def set_cookie_header(value: str, secure: bool = False) -> str:
    parts = [
        f"{GUEST_COOKIE}={value}",
        "Path=/",
        f"Max-Age={COOKIE_MAX_AGE}",
        "HttpOnly",
        "SameSite=Lax",
    ]
    if secure:
        parts.append("Secure")
    return "; ".join(parts)


def fresh_cookie() -> str:
    """建立一個「今日 0 題」的簽名 cookie（測試或除錯用）。"""
    return guest_cookie_value(_today(), 0)
