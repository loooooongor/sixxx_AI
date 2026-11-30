"""檢查登入額度邏輯（不連 Supabase，使用假的 token／metadata）。"""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
AI_DIR = HERE.parent
for p in (str(AI_DIR), str(AI_DIR.parent / "src")):
    if p not in sys.path:
        sys.path.insert(0, p)

from liuyao_ai import accounts  # noqa: E402

fails = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    if not ok:
        fails.append(f"{name}: got={got!r} want={want!r}")
    print(("OK   " if ok else "FAIL ") + f"{name}: {got}")


print("=== 1. 訪客 cookie ===")
cookie = accounts.fresh_cookie()
check("可解析今天", accounts.parse_guest_cookie(cookie)[0], accounts._today())
check("初始 0 題", accounts.parse_guest_cookie(cookie)[1], 0)
check("篡改無效", accounts.parse_guest_cookie(cookie + "x")[1], 0)

q, new_cookie = accounts.check(None, cookie, consume=False)
check("訪客可用 1 題", q["remaining"], 1)
q, new_cookie = accounts.check(None, cookie, consume=True)
check("扣額度成功", bool(new_cookie), True)
check("扣後 0 題", q["remaining"], 0)
q, _ = accounts.check(None, new_cookie, consume=True)
check("同日第二題被擋", q["allowed"], False)
check("提示登入", q["needs_login"], True)

print("\n=== 2. 登入者額度 ===")
meta = {}
accounts.verify_token = lambda token: {
    "email": "qa@example.com", "user_metadata": dict(meta),
}
accounts._update_metadata = lambda token, data: (meta.update(data) or {})

q, _ = accounts.check("token", None, consume=False)
check("首次登入發 5 題", q["credits"], accounts.LOGIN_BONUS)
check("另加每日 1 題", q["free_remaining"], 1)
check("合計 6 題", q["remaining"], 6)
q, _ = accounts.check("token", None, consume=True)
check("先扣每日免費", q["free_remaining"], 0)
check("5 題未動", q["credits"], accounts.LOGIN_BONUS)
for _ in range(accounts.LOGIN_BONUS):
    q, _ = accounts.check("token", None, consume=True)
check("5 題用完", q["credits"], 0)
check("仍可答當次", q["allowed"], True)
q, _ = accounts.check("token", None, consume=True)
check("之後被擋", q["allowed"], False)

print("\n=== 3. 訂閱解鎖 ===")
accounts.verify_token = lambda token: {
    "email": "qa@example.com",
    "user_metadata": {"liuyao_subscribed": True},
}
sub = accounts.subscription_status("token")
check("metadata 可解鎖", sub["subscribed"], True)
check("訂閱來源", sub["source"], "metadata")
check("未登入不可解鎖", accounts.subscription_status(None)["subscribed"], False)

print("\n=== 4. 優惠碼 RPC ===")
class _Resp:
    def __init__(self, payload, status=200):
        self.status_code = status
        self._payload = payload
    def json(self):
        return self._payload

class _Client:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []
    def __enter__(self): return self
    def __exit__(self, *args): return False
    def post(self, url, headers=None, json=None):
        self.calls.append((url, json))
        return _Resp(self.payload)

old_client = accounts.httpx.Client
promo_meta = {"liuyao_credits": 0}
accounts.verify_token = lambda token: {"email": "qa@example.com", "user_metadata": dict(promo_meta)}
accounts._update_metadata = lambda token, data: promo_meta.update(data)
accounts.check = lambda token, cookie, consume=False: ({"credits": promo_meta.get("liuyao_credits", 0)}, None)
fake = _Client({"success": True, "credits_added": 5})
accounts.httpx.Client = lambda *a, **k: fake
try:
    result = accounts.redeem_promo("token", " free5 ")
    check("RPC 參數 trim+大寫", fake.calls[0][1], {"input_code": "FREE5"})
    check("回傳新增 5 題", result["credits_added"], 5)
    check("同步到 metadata", promo_meta["liuyao_credits"], 5)
finally:
    accounts.httpx.Client = old_client

bad = _Client({"success": False, "error": "已使用"})
accounts.httpx.Client = lambda *a, **k: bad
try:
    try:
        accounts.redeem_promo("token", "USED")
        check("失敗要拋錯", False, True)
    except accounts.PromoError as e:
        check("失敗保留原額度", promo_meta["liuyao_credits"], 5)
        check("失敗訊息", "已使用" in str(e), True)
finally:
    accounts.httpx.Client = old_client

print()
if fails:
    print(f"❌ {len(fails)} 項失敗")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("✅ 登入額度全部通過")
