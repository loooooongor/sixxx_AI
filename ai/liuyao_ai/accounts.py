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
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from . import promo as promo_store
from .ledger import Ledger
from .promo import PromoError, PromoRateLimited, PromoUnavailable
from .tiers import ALIASES as TIER_ALIASES
from .tiers import PLAN_TIERS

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
M_PLAN = "liuyao_plan"
M_SUBSCRIBED = "liuyao_subscribed"
M_BONUS_AT = "liuyao_bonus_at"

#: 登入贈送的體驗題數有效期（天）；過期作廢，避免長期錨定「免費 10 題」。
BONUS_TTL_DAYS = 14

#: Stripe 查詢快取：email -> (tier, 時間戳)。避免每次解卦都打 Stripe。
TIER_CACHE_TTL = 300
_TIER_CACHE: dict[str, tuple[str, float]] = {}


class AuthError(RuntimeError):
    """登入憑證無效或過期。"""


class QuotaError(RuntimeError):
    """Supabase 或額度服務暫時不可用。"""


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
             allowed: bool, promo_credits: int = 0, pack_credits: int = 0,
             consumed_from: str = "") -> dict:
    remaining = ((free_remaining + credits + promo_credits + pack_credits)
                 if logged_in else (guest_remaining or 0))
    limit_reached = remaining <= 0
    return {
        "logged_in": logged_in,
        "email": email,
        "credits": credits,
        "promo_credits": promo_credits,
        "pack_credits": pack_credits,
        "free_remaining": free_remaining,
        "guest_remaining": guest_remaining,
        "remaining": remaining,
        "allowed": allowed,
        "limit_reached": limit_reached,
        "needs_login": (not logged_in) and not allowed,
        # 這次扣的是哪一種額度；拒答時用它退回。空字串代表沒有扣。
        "consumed_from": consumed_from,
    }


def _guest_quota(cookie: str | None, consume: bool) -> tuple[dict, str | None]:
    day, used = parse_guest_cookie(cookie)
    today = _today()
    if day != today:
        day, used = today, 0
    allowed = used < FREE_PER_DAY
    new_cookie = None
    consumed_from = ""
    if consume and allowed:
        used += 1
        new_cookie = guest_cookie_value(day, used)
        consumed_from = "guest"
    left = max(0, FREE_PER_DAY - used)
    return (
        _payload(
            logged_in=False,
            email=None,
            credits=0,
            free_remaining=0,
            guest_remaining=left,
            allowed=allowed,
            consumed_from=consumed_from,
        ),
        new_cookie,
    )


def _user_quota(user: dict, token: str, consume: bool) -> tuple[dict, None]:
    meta = dict(user.get("user_metadata") or {})
    changed = False

    if not meta.get(M_BONUS_GRANTED):
        meta[M_BONUS_GRANTED] = True
        meta[M_CREDITS] = LOGIN_BONUS
        meta[M_BONUS_AT] = int(time.time())
        changed = True

    credits = max(0, int(meta.get(M_CREDITS) or 0))
    granted_at = int(meta.get(M_BONUS_AT) or 0)
    if (credits > 0 and granted_at
            and time.time() > granted_at + BONUS_TTL_DAYS * 86400):
        # 登入贈送的體驗題數有期限，過期即作廢，避免長期錨定「免費 10 題」。
        credits = 0
        meta[M_CREDITS] = 0
        changed = True

    today = _today()
    if str(meta.get(M_FREE_DAY) or "") != today:
        meta[M_FREE_DAY] = today
        meta[M_FREE_USED] = 0
        changed = True
    used = max(0, int(meta.get(M_FREE_USED) or 0))
    user_id = str(user.get("id") or "")
    promo_credits = promo_store.get_credits(user_id)
    ledger = Ledger()
    pack_credits = ledger.pack(user_id)

    free_left = max(0, FREE_PER_DAY - used)
    can_ask = (free_left + pack_credits + credits + promo_credits) > 0
    allowed = can_ask
    consumed_from = ""
    if consume:
        if free_left > 0:
            used += 1
            free_left -= 1
            meta[M_FREE_USED] = used
            changed = True
            consumed_from = "free"
        elif pack_credits > 0:
            left = ledger.consume_pack(user_id, 1)
            if left >= 0:
                pack_credits = left
                consumed_from = "pack"
            elif credits > 0:
                credits -= 1
                meta[M_CREDITS] = credits
                changed = True
                consumed_from = "credits"
        elif credits > 0:
            credits -= 1
            meta[M_CREDITS] = credits
            changed = True
            consumed_from = "credits"
        elif promo_credits > 0:
            left = promo_store.consume(user_id, 1)
            if left >= 0:
                promo_credits = left
                consumed_from = "promo"
            else:
                allowed = False
        else:
            allowed = False

    if changed:
        _update_metadata(token, meta)

    return (
        _payload(
            logged_in=True,
            email=user.get("email"),
            credits=credits,
            promo_credits=promo_credits,
            pack_credits=pack_credits,
            free_remaining=free_left,
            guest_remaining=None,
            allowed=allowed,
            consumed_from=consumed_from,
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


def check_tier(token: str | None = None, guest_cookie: str | None = None,
               consume: bool = False) -> tuple[dict, str | None, str]:
    """同 ``check()``，另外回傳服務層級（``paid`` / ``free``）。

    只在真正要解卦的路徑呼叫；層級的 Stripe 查詢有 5 分鐘快取，
    Supabase metadata 有 ``liuyao_plan`` 時不會打 Stripe。
    """
    if token:
        user = verify_token(token)
        if not user:
            raise AuthError("登入已過期，請重新登入")
        quota, new_cookie = _user_quota(user, token, consume)
        return quota, new_cookie, tier_for_user(user)
    quota, new_cookie = _guest_quota(guest_cookie, consume)
    return quota, new_cookie, "free"


def tier_for_user(user: dict | None, allow_lookup: bool = True) -> str:
    """判斷服務層級。

    優先序：
    1. `LIUYAO_TIER_OVERRIDE=light|standard|premium|free`（本機測試用）
    2. `user_metadata.liuyao_plan`（light／standard／premium）
    3. `user_metadata.liuyao_subscribed == true`
    4. 以 Email 查 Stripe 的 active／trialing 訂閱（5 分鐘快取）
    """
    if not user:
        return "free"

    override = str(_env("LIUYAO_TIER_OVERRIDE") or "").strip().lower()
    if override in PLAN_TIERS:
        return override
    if override in TIER_ALIASES:
        return TIER_ALIASES[override]
    if override == "free":
        return "free"

    user_id = str(user.get("id") or "")
    if user_id:
        try:
            record = Ledger().get(user_id)
        except Exception as e:  # noqa: BLE001 - 帳本不可用時退回 metadata
            log.warning("ledger tier failed: %s", type(e).__name__)
            record = {}
        if record:
            return Ledger().tier(user_id)

    meta = user.get("user_metadata") or {}
    plan = str(meta.get(M_PLAN) or "").strip().lower()
    if plan in PLAN_TIERS:
        return plan
    if plan in TIER_ALIASES:
        return TIER_ALIASES[plan]
    if meta.get(M_SUBSCRIBED) is True:
        return "standard"

    if not allow_lookup:
        return "free"
    email = str(user.get("email") or "").strip().lower()
    if not email:
        return "free"

    now = time.time()
    cached = _TIER_CACHE.get(email)
    if cached and now - cached[1] < TIER_CACHE_TTL:
        return cached[0]

    tier = "free"
    try:
        if _stripe_subscription(email):
            tier = "standard"
    except Exception as e:  # noqa: BLE001
        log.warning("tier lookup failed: %s", type(e).__name__)
    _TIER_CACHE[email] = (tier, now)
    return tier


def tier_for_token(token: str | None) -> str:
    """由 access token 取得層級；未登入或查詢失敗一律當免費版。"""
    if not token:
        return "free"
    try:
        user = verify_token(token)
    except QuotaError:
        return "free"
    return tier_for_user(user)


def refund(token: str | None, consumed_from: str) -> bool:
    """退回一次已扣的額度（模型拒答時用）。

    只處理登入者：訪客的 cookie 在串流開始時已經送出，無法中途改寫；
    訪客的問題會在呼叫模型之前由 ``access.classify()`` 攔下，不會扣數。
    """
    if not token or consumed_from not in ("free", "credits", "promo", "pack"):
        return False
    try:
        user = verify_token(token)
    except QuotaError:
        log.warning("refund skipped: quota service unavailable")
        return False
    if not user:
        return False

    if consumed_from == "pack":
        user_id = str(user.get("id") or "")
        if not user_id:
            return False
        try:
            Ledger().add_pack(user_id, 1)
        except Exception as e:  # noqa: BLE001
            log.warning("pack refund failed: %s", type(e).__name__)
            return False
        return True

    if consumed_from == "promo":
        user_id = str(user.get("id") or "")
        if not user_id:
            return False
        return promo_store.refund_credits(user_id, 1) >= 0

    meta = dict(user.get("user_metadata") or {})
    if consumed_from == "free":
        meta[M_FREE_USED] = max(0, int(meta.get(M_FREE_USED) or 0) - 1)
    else:
        meta[M_CREDITS] = max(0, int(meta.get(M_CREDITS) or 0)) + 1
    try:
        _update_metadata(token, meta)
    except QuotaError:
        log.warning("refund failed: quota service unavailable")
        return False
    return True


def _stripe_subscription(email: str) -> dict:
    """以 Email 查 Stripe 的 active／trialing 訂閱；沒有回 ``{}``。

    TODO（三層方案上線時）：改以 price id 對應 light／standard／premium，
    並以 `client_reference_id` 綁定 user id，不再依賴 Email 比對。
    """
    from . import billing

    cfg = billing.BillingConfig.load()
    if not (cfg.configured() and email):
        return {}
    customers = billing._request(
        cfg, "GET", "/customers", query={"email": email, "limit": 1}, timeout=4.0)
    rows = customers.get("data") or []
    if not rows:
        return {}
    customer_id = rows[0].get("id")
    subs = billing._request(
        cfg, "GET", "/subscriptions",
        query={"customer": customer_id, "status": "all", "limit": 10},
        timeout=4.0,
    )
    for sub in subs.get("data") or []:
        status = str(sub.get("status") or "")
        if status in ("active", "trialing"):
            return {"plan": "monthly", "status": status}
    return {}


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
    if meta.get(M_SUBSCRIBED) is True:
        return {"subscribed": True, "logged_in": True, "plan": "monthly",
                "status": "active", "email": email, "source": "metadata"}

    try:
        sub = _stripe_subscription(email)
    except Exception as e:
        # Stripe 暫時不可用時不要誤判為已訂閱
        log.warning("subscription check failed: %s", type(e).__name__)
        sub = {}
    if sub:
        return {"subscribed": True, "logged_in": True, "plan": sub["plan"],
                "status": sub["status"], "email": email, "source": "stripe"}

    return {"subscribed": False, "logged_in": True, "plan": "",
            "status": "", "email": email, "source": "none"}


def is_admin_user(user: dict) -> bool:
    """管理員可用 Admin-only 碼，且可重複兌換。"""
    if not user:
        return False
    meta = user.get("user_metadata") or {}
    if meta.get("liuyao_admin") is True or str(meta.get("role") or "").lower() == "admin":
        return True
    email = str(user.get("email") or "").strip().lower()
    if not email:
        return False
    admins = {
        item.strip().lower()
        for item in str(_env("LIUYAO_ADMIN_EMAILS") or "").split(",")
        if item.strip()
    }
    return email in admins


def redeem_promo(token: str, code: str) -> dict:
    """以 Upstash Redis 兌換優惠碼；Promo 題數與 Supabase 一般題數分開。"""
    if not token:
        raise AuthError("請先登入")
    user = verify_token(token)
    if not user:
        raise AuthError("登入已過期，請重新登入")
    user_id = str(user.get("id") or "")
    if not user_id:
        raise AuthError("登入資料缺少使用者 ID，請重新登入")

    result = promo_store.redeem(
        user_id, code, is_admin=is_admin_user(user))
    quota, _ = check(token, None, consume=False)
    return {
        "success": True,
        "code": result["code"],
        "credits_added": result["credits_added"],
        "promo_credits": result["promo_credits"],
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
