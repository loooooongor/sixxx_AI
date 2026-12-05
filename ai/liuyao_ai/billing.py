"""Stripe Checkout（一次性與訂閱）＋ Webhook。

設計：
* 金鑰只從環境變數或本機 `.env` 讀取，不寫進程式碼。
* Price 以 ``lookup_key`` 在執行期解析（可用 ``STRIPE_PRICE_*`` 覆寫），
  所以 test 與 live 模式不需要改程式，只要環境變數不同。
* Checkout 一定帶 ``client_reference_id`` 與 ``metadata[user_id]/[plan_key]``，
  付款完成後由 Webhook 或付款完成頁把權限寫入 ``ledger``（Upstash／SQLite）。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import string
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, urlencode

import httpx

from .ledger import Ledger

API_BASE = "https://api.stripe.com/v1"
HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent

PRICE_CACHE_TTL = 600
_PRICE_CACHE: dict[str, tuple[str, float]] = {}


class StripeError(RuntimeError):
    """Stripe API 或設定錯誤；訊息不含金鑰。"""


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


@dataclass(frozen=True)
class Plan:
    """一個可販售的方案。"""

    key: str
    label: str
    mode: str            # payment / subscription
    tier: str            # 寫入帳本的層級
    lookup_key: str
    env_key: str
    credits: int = 0     # 一次性方案的題數
    monthly_quota: int = 0


PLANS: dict[str, Plan] = {
    "light_pack": Plan(
        key="light_pack", label="輕問包", mode="payment", tier="free",
        lookup_key="liuyao_light_pack", env_key="STRIPE_PRICE_LIGHT_PACK",
        credits=10,
    ),
    "standard": Plan(
        key="standard", label="AI 深度解答", mode="subscription", tier="standard",
        lookup_key="liuyao_standard_month", env_key="STRIPE_PRICE_STANDARD",
        monthly_quota=40,
    ),
    "premium": Plan(
        key="premium", label="真人批算", mode="subscription", tier="premium",
        lookup_key="liuyao_premium_month", env_key="STRIPE_PRICE_PREMIUM",
        monthly_quota=60,
    ),
}

#: 舊連結與舊資料的別名
PLAN_ALIASES = {"monthly": "standard", "single": "light_pack"}


def resolve_plan(value: str) -> Plan:
    key = str(value or "").strip().lower()
    key = PLAN_ALIASES.get(key, key)
    plan = PLANS.get(key)
    if not plan:
        raise ValueError(f"未知方案：{value}")
    return plan


@dataclass(frozen=True)
class BillingConfig:
    secret_key: str
    webhook_secret: str
    base_url: str

    @classmethod
    def load(cls) -> "BillingConfig":
        return cls(
            secret_key=_env("STRIPE_SECRET_KEY"),
            webhook_secret=_env("STRIPE_WEBHOOK_SECRET"),
            base_url=_env("PUBLIC_BASE_URL", "http://127.0.0.1:8848").rstrip("/"),
        )

    def configured(self) -> bool:
        return bool(self.secret_key)


def _pairs(prefix: str, value):
    if isinstance(value, dict):
        for key, val in value.items():
            yield from _pairs(f"{prefix}[{key}]" if prefix else str(key), val)
    elif isinstance(value, (list, tuple)):
        for i, val in enumerate(value):
            yield from _pairs(f"{prefix}[{i}]", val)
    elif isinstance(value, bool):
        yield prefix, "true" if value else "false"
    elif value is not None:
        yield prefix, str(value)


def _request(cfg: BillingConfig, method: str, path: str,
             params: dict | None = None, query: dict | None = None,
             timeout: float = 20.0) -> dict:
    if not cfg.secret_key:
        raise StripeError("尚未設定 STRIPE_SECRET_KEY")
    headers = {
        "Authorization": f"Bearer {cfg.secret_key}",
        "Content-Type": "application/x-www-form-urlencoded",
    }
    content = urlencode(list(_pairs("", params or {}))).encode("utf-8")
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.request(
                method,
                API_BASE + path,
                content=content if params is not None else None,
                params=query,
                headers=headers,
            )
    except httpx.HTTPError as e:
        raise StripeError(f"連線 Stripe 失敗：{type(e).__name__}") from e
    try:
        data = resp.json()
    except ValueError:
        data = {}
    if resp.status_code >= 400:
        message = (data.get("error") or {}).get("message") or f"Stripe API {resp.status_code}"
        raise StripeError(message)
    return data


# ────────────────────────────── Price ──────────────────────────────

def resolve_price(cfg: BillingConfig, plan: Plan) -> str:
    """取得 price id：先看環境變數，再用 lookup_key 查 Stripe（10 分鐘快取）。"""
    override = _env(plan.env_key)
    if override:
        return override

    cached = _PRICE_CACHE.get(plan.lookup_key)
    if cached and time.time() - cached[1] < PRICE_CACHE_TTL:
        return cached[0]

    data = _request(
        cfg, "GET", "/prices",
        query={"lookup_keys[]": plan.lookup_key, "active": "true", "limit": 1},
    )
    rows = data.get("data") or []
    if not rows:
        raise StripeError(
            f"找不到 {plan.lookup_key} 對應的 price；請在 Stripe 建立，"
            f"或設定 {plan.env_key}。"
        )
    price_id = str(rows[0].get("id") or "")
    if not price_id:
        raise StripeError("Stripe 回傳的 price 缺少 id")
    _PRICE_CACHE[plan.lookup_key] = (price_id, time.time())
    return price_id


def clear_price_cache() -> None:
    _PRICE_CACHE.clear()


# ────────────────────────────── Checkout ──────────────────────────────

def create_checkout(cfg: BillingConfig, user_id: str, plan_key: str,
                    email: str = "", customer_id: str = "",
                    base_url: str | None = None) -> dict:
    """建立 Checkout Session；回傳 ``{"id", "url", "plan"}``。"""
    if not user_id:
        raise ValueError("缺少 user_id，請先登入")
    plan = resolve_plan(plan_key)
    price = resolve_price(cfg, plan)
    base = (base_url or cfg.base_url).rstrip("/")

    params: dict = {
        "mode": plan.mode,
        "line_items": [{"price": price, "quantity": 1}],
        "success_url": f"{base}/billing-success.html?session_id={{CHECKOUT_SESSION_ID}}",
        "cancel_url": f"{base}/pricing.html",
        "allow_promotion_codes": True,
        "locale": "auto",
        "client_reference_id": user_id,
        "metadata": {"plan_key": plan.key, "user_id": user_id, "tier": plan.tier},
        "managed_payments": {"enabled": False},
        "integration_identifier": "zhiji_" + "".join(
            secrets.choice(string.ascii_lowercase) for _ in range(8)
        ),
    }

    if plan.mode == "payment":
        params["customer_creation"] = "always"
        params["payment_intent_data"] = {
            "metadata": {"plan_key": plan.key, "user_id": user_id},
        }
    else:
        params["subscription_data"] = {
            "metadata": {"plan_key": plan.key, "user_id": user_id, "tier": plan.tier},
        }

    if customer_id:
        params["customer"] = customer_id
        params.pop("customer_creation", None)
    elif email:
        params["customer_email"] = email

    try:
        session = _request(cfg, "POST", "/checkout/sessions", params)
    except StripeError as e:
        # 舊 API 版本可能不認得 integration_identifier；不影響 Checkout 本體。
        if "integration_identifier" not in str(e):
            raise
        params.pop("integration_identifier", None)
        session = _request(cfg, "POST", "/checkout/sessions", params)

    return {
        "id": session.get("id"),
        "url": session.get("url"),
        "plan": plan.key,
        "mode": plan.mode,
    }


def retrieve_session(cfg: BillingConfig, session_id: str) -> dict:
    if not session_id:
        raise ValueError("缺少 session_id")
    return _request(
        cfg, "GET", f"/checkout/sessions/{quote(session_id, safe='')}",
        query={"expand[]": ["subscription", "customer"]},
    )


def session_summary(cfg: BillingConfig, session_id: str) -> dict:
    return summary_from(retrieve_session(cfg, session_id))


def summary_from(session: dict) -> dict:
    """把 Checkout Session 整理成前端需要的摘要（不再呼叫網路）。"""
    customer = session.get("customer")
    customer_id = customer.get("id") if isinstance(customer, dict) else customer
    sub = session.get("subscription")
    sub_id = sub.get("id") if isinstance(sub, dict) else sub
    sub_status = sub.get("status") if isinstance(sub, dict) else None
    details = session.get("customer_details") or {}
    metadata = session.get("metadata") or {}
    return {
        "ok": True,
        "id": session.get("id"),
        "mode": session.get("mode"),
        "status": session.get("status"),
        "payment_status": session.get("payment_status"),
        "customer_id": customer_id,
        "email": details.get("email"),
        "plan_key": metadata.get("plan_key"),
        "user_id": session.get("client_reference_id") or metadata.get("user_id"),
        "subscription_id": sub_id,
        "subscription_status": sub_status,
        "amount_total": session.get("amount_total"),
        "currency": session.get("currency"),
    }


def create_portal(cfg: BillingConfig, customer_id: str,
                  base_url: str | None = None) -> dict:
    if not customer_id:
        raise ValueError("缺少 customer_id")
    base = (base_url or cfg.base_url).rstrip("/")
    session = _request(cfg, "POST", "/billing_portal/sessions", {
        "customer": customer_id,
        "return_url": f"{base}/billing-success.html",
    })
    return {"url": session.get("url")}


# ────────────────────────────── 付款結果 → 權限 ──────────────────────────────

def _metadata(session: dict) -> dict:
    meta = session.get("metadata") or {}
    return meta if isinstance(meta, dict) else {}


def fulfill(cfg: BillingConfig, session: dict, ledger: Ledger | None = None) -> dict:
    """把一筆已付款的 Checkout Session 寫進帳本；可重複呼叫（以 session id 冪等）。"""
    led = ledger or Ledger()
    meta = _metadata(session)
    user_id = str(session.get("client_reference_id") or meta.get("user_id") or "")
    plan_key = str(meta.get("plan_key") or "")
    if not user_id or not plan_key:
        return {"fulfilled": False, "reason": "missing_identity"}

    try:
        plan = resolve_plan(plan_key)
    except ValueError:
        return {"fulfilled": False, "reason": "unknown_plan"}

    customer = session.get("customer")
    customer_id = customer.get("id") if isinstance(customer, dict) else (customer or "")
    sub = session.get("subscription")
    subscription_id = sub.get("id") if isinstance(sub, dict) else (sub or "")
    paid = str(session.get("payment_status") or "") in ("paid", "no_payment_required")

    if customer_id:
        led.link("cust", str(customer_id), user_id)
    if subscription_id:
        led.link("sub", str(subscription_id), user_id)

    result = {"fulfilled": False, "user_id": user_id, "plan_key": plan.key}

    if plan.mode == "payment":
        if paid and plan.credits:
            led.add_pack(user_id, plan.credits, ref=str(session.get("id") or ""))
            led.update(user_id, customer_id=str(customer_id))
            result.update(fulfilled=True, credits_added=plan.credits,
                          pack_credits=led.pack(user_id))
        return result

    # 訂閱
    status = "active" if paid or str(session.get("status") or "") == "complete" else "pending"
    led.update(
        user_id,
        tier=plan.tier,
        status=status,
        plan_key=plan.key,
        subscription_id=str(subscription_id),
        customer_id=str(customer_id),
    )
    result.update(fulfilled=status == "active", status=status, tier=plan.tier)
    return result


# ────────────────────────────── Webhook ──────────────────────────────

def verify_webhook(cfg: BillingConfig, payload: bytes, signature: str,
                   tolerance: int = 300) -> dict:
    if not cfg.webhook_secret:
        raise StripeError("尚未設定 STRIPE_WEBHOOK_SECRET")
    if not signature:
        raise StripeError("缺少 Stripe-Signature")
    parts: dict[str, list[str]] = {}
    for item in signature.split(","):
        if "=" in item:
            key, value = item.split("=", 1)
            parts.setdefault(key, []).append(value)
    try:
        timestamp = int(parts["t"][0])
    except (KeyError, ValueError) as e:
        raise StripeError("Stripe-Signature 格式錯誤") from e
    if abs(time.time() - timestamp) > tolerance:
        raise StripeError("Webhook 時間戳過期")
    signed = str(timestamp).encode() + b"." + payload
    expected = hmac.new(cfg.webhook_secret.encode(), signed, hashlib.sha256).hexdigest()
    if not any(hmac.compare_digest(expected, sig) for sig in parts.get("v1", [])):
        raise StripeError("Webhook 簽章驗證失敗")
    try:
        return json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise StripeError("Webhook payload 不是合法 JSON") from e


def handle_webhook(cfg: BillingConfig, payload: bytes, signature: str,
                   ledger: Ledger | None = None) -> dict:
    """驗簽、去重，然後依事件類型更新權限。回傳原始 event。"""
    event = verify_webhook(cfg, payload, signature)
    led = ledger or Ledger()

    event_id = str(event.get("id") or "")
    if event_id and not led.first_time(event_id):
        return event

    event_type = str(event.get("type") or "")
    obj = (event.get("data") or {}).get("object") or {}

    if event_type in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
        fulfill(cfg, obj, led)

    elif event_type == "checkout.session.async_payment_failed":
        meta = _metadata(obj)
        user_id = str(obj.get("client_reference_id") or meta.get("user_id") or "")
        if user_id:
            led.update(user_id, status="payment_failed")

    elif event_type == "invoice.paid":
        _on_invoice_paid(obj, led)

    elif event_type == "customer.subscription.updated":
        _on_subscription(obj, led, default_status="active")

    elif event_type == "customer.subscription.deleted":
        _on_subscription(obj, led, default_status="canceled", force_free=True)

    return event


def _on_invoice_paid(invoice: dict, led: Ledger) -> None:
    sub = invoice.get("subscription")
    sub_id = sub.get("id") if isinstance(sub, dict) else (sub or "")
    meta = _metadata(sub if isinstance(sub, dict) else invoice)
    user_id = (str(meta.get("user_id") or "")
               or led.uid_for("sub", str(sub_id)))
    if not user_id:
        return
    period_end = 0
    lines = ((invoice.get("lines") or {}).get("data") or [])
    if lines:
        period_end = int((lines[0].get("period") or {}).get("end") or 0)
    fields = {"status": "active"}
    if period_end:
        fields["current_period_end"] = period_end
    if meta.get("tier"):
        fields["tier"] = str(meta["tier"])
    led.update(user_id, **fields)


def _on_subscription(sub: dict, led: Ledger, default_status: str,
                     force_free: bool = False) -> None:
    sub_id = str(sub.get("id") or "")
    meta = _metadata(sub)
    user_id = str(meta.get("user_id") or "") or led.uid_for("sub", sub_id)
    if not user_id:
        return

    status = str(sub.get("status") or default_status)
    if force_free or status in ("canceled", "unpaid", "incomplete_expired"):
        led.update(user_id, status="canceled", tier="free", subscription_id=sub_id)
        return

    tier = str(meta.get("tier") or "")
    record = led.get(user_id)
    if tier not in ("light", "standard", "premium"):
        tier = str(record.get("tier") or "standard")
    current = int(sub.get("current_period_end") or 0)
    led.update(user_id, status=status, tier=tier,
               subscription_id=sub_id, current_period_end=current or None)
