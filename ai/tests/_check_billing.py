"""檢查 Stripe 方案、Checkout 參數、Webhook 簽章與權限帳本（不呼叫網路）。"""

from __future__ import annotations

import hashlib
import hmac
import json
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
AI_DIR = HERE.parent
ROOT = AI_DIR.parent
for p in (str(ROOT), str(AI_DIR), str(ROOT / "src")):
    if p not in sys.path:
        sys.path.insert(0, p)

from liuyao_ai import billing, ledger  # noqa: E402

ledger.use_memory_backend()

fails = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    if not ok:
        fails.append(f"{name}: got={got!r} want={want!r}")
    print(("OK   " if ok else "FAIL ") + f"{name}: {got}")


def signed(payload: bytes, secret: str) -> str:
    ts = int(time.time())
    sig = hmac.new(secret.encode(), f"{ts}.".encode() + payload, hashlib.sha256).hexdigest()
    return f"t={ts},v1={sig}"


def _err(fn):
    try:
        fn()
    except (ValueError, billing.StripeError):
        return True
    return False


cfg = billing.BillingConfig(
    secret_key="sk_test_dummy",
    webhook_secret="whsec_test_dummy",
    base_url="http://127.0.0.1:8848",
)

print("=== 1. 方案目錄 ===")
check("有三個方案", sorted(billing.PLANS), ["light_pack", "premium", "standard"])
check("輕問包一次性", billing.PLANS["light_pack"].mode, "payment")
check("輕問包 10 題", billing.PLANS["light_pack"].credits, 10)
check("深問月繳", billing.PLANS["standard"].mode, "subscription")
check("深問層級", billing.PLANS["standard"].tier, "standard")
check("親批層級", billing.PLANS["premium"].tier, "premium")
check("lookup_key 正確", billing.PLANS["standard"].lookup_key, "liuyao_standard_month")
check("舊名稱 monthly → standard", billing.resolve_plan("monthly").key, "standard")
check("未知方案丟錯", _err(lambda: billing.resolve_plan("vip")), True)


print("\n=== 2. Price 解析（lookup_key） ===")
billing.clear_price_cache()
calls = []


def fake_request(cfg_, method, path, params=None, query=None, timeout=20.0):
    calls.append({"method": method, "path": path, "params": params, "query": query})
    if path == "/prices":
        return {"data": [{"id": "price_from_lookup", "lookup_key": "liuyao_standard_month"}]}
    if path == "/checkout/sessions":
        return {"id": "cs_test_new", "url": "https://checkout.stripe.test/cs_test_new"}
    return {}


billing._request = fake_request
check("用 lookup_key 查到 price", billing.resolve_price(cfg, billing.PLANS["standard"]), "price_from_lookup")
check("查詢帶 lookup_keys", calls[-1]["query"]["lookup_keys[]"], "liuyao_standard_month")
check("第二次走快取", billing.resolve_price(cfg, billing.PLANS["standard"]), "price_from_lookup")
check("快取沒有再打 API", len(calls), 1)

print("\n=== 3. 建立 Checkout ===")
result = billing.create_checkout(cfg, "user-1", "standard", email="a@example.com")
params = calls[-1]["params"]
check("回傳 url", result["url"], "https://checkout.stripe.test/cs_test_new")
check("模式 subscription", params["mode"], "subscription")
check("client_reference_id", params["client_reference_id"], "user-1")
check("metadata user_id", params["metadata"]["user_id"], "user-1")
check("metadata plan_key", params["metadata"]["plan_key"], "standard")
check("訂閱 metadata", params["subscription_data"]["metadata"]["tier"], "standard")
check("email 帶入", params["customer_email"], "a@example.com")
check("成功頁網址", "{CHECKOUT_SESSION_ID}" in params["success_url"], True)

result = billing.create_checkout(cfg, "user-1", "light_pack", customer_id="cus_1")
params = calls[-1]["params"]
check("加購包用 payment", params["mode"], "payment")
check("加購包 metadata", params["metadata"]["plan_key"], "light_pack")
check("加購包不建立訂閱", "subscription_data" not in params, True)
check("已有客戶帶 customer", params["customer"], "cus_1")
check("不回傳 plan 以外欄位", result["mode"], "payment")

print("\n=== 4. 付款完成 → 帳本 ===")
led = ledger.Ledger()
session = {
    "id": "cs_pack_1",
    "mode": "payment",
    "payment_status": "paid",
    "client_reference_id": "user-pack",
    "customer": "cus_pack",
    "metadata": {"plan_key": "light_pack", "user_id": "user-pack"},
}
out = billing.fulfill(cfg, session, led)
check("加購包完成", out["fulfilled"], True)
check("加 10 題", out["credits_added"], 10)
check("帳本 10 題", led.pack("user-pack"), 10)
billing.fulfill(cfg, session, led)
check("重複呼叫不重加", led.pack("user-pack"), 10)

session2 = {
    "id": "cs_sub_1",
    "mode": "subscription",
    "payment_status": "paid",
    "client_reference_id": "user-sub",
    "customer": "cus_sub",
    "subscription": "sub_1",
    "metadata": {"plan_key": "standard", "user_id": "user-sub", "tier": "standard"},
}
billing.fulfill(cfg, session2, led)
check("訂閱層級 standard", led.tier("user-sub"), "standard")
check("訂閱狀態", led.get("user-sub")["status"], "active")
check("客戶對應", led.uid_for("cust", "cus_sub"), "user-sub")
check("訂閱對應", led.uid_for("sub", "sub_1"), "user-sub")

print("\n=== 5. Webhook ===")
check("簽章可驗證", billing.verify_webhook(
    cfg, b'{"id":"evt","type":"x"}', signed(b'{"id":"evt","type":"x"}', cfg.webhook_secret))["type"], "x")
check("壞簽章拒絕", _err(lambda: billing.verify_webhook(
    cfg, b"{}", f"t={int(time.time())},v1=bad")), True)

event = {
    "id": "evt_pack_1",
    "type": "checkout.session.completed",
    "data": {"object": dict(session, id="cs_pack_2")},
}
payload = json.dumps(event).encode()
billing.handle_webhook(cfg, payload, signed(payload, cfg.webhook_secret), led)
check("webhook 加購包", led.pack("user-pack"), 20)

# 重送同一個 event id
billing.handle_webhook(cfg, payload, signed(payload, cfg.webhook_secret), led)
check("事件冪等", led.pack("user-pack"), 20)

invoice = {
    "id": "evt_inv_1",
    "type": "invoice.paid",
    "data": {"object": {
        "subscription": "sub_1",
        "lines": {"data": [{"period": {"end": 1893456000}}]},
        "metadata": {"user_id": "user-sub", "tier": "standard"},
    }},
}
payload = json.dumps(invoice).encode()
billing.handle_webhook(cfg, payload, signed(payload, cfg.webhook_secret), led)
record = led.get("user-sub")
check("invoice 更新到期日", record["current_period_end"], 1893456000)
check("invoice 保持 active", record["status"], "active")

deleted = {
    "id": "evt_del_1",
    "type": "customer.subscription.deleted",
    "data": {"object": {"id": "sub_1", "status": "canceled",
                        "metadata": {"user_id": "user-sub"}}},
}
payload = json.dumps(deleted).encode()
billing.handle_webhook(cfg, payload, signed(payload, cfg.webhook_secret), led)
check("取消後層級 free", led.tier("user-sub"), "free")
check("取消後狀態", led.get("user-sub")["status"], "canceled")

print("\n=== 6. 加購包扣減 ===")
check("扣 3 題", led.consume_pack("user-pack", 3), 17)
check("不足回 -1", led.consume_pack("user-pack", 999), -1)
check("餘額未變", led.pack("user-pack"), 17)

print()
if fails:
    print(f"❌ {len(fails)} 項失敗")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("✅ Stripe Billing 全部通過")
