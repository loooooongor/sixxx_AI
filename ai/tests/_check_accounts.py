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
check("一般使用者不是 admin", accounts.is_admin_user({
    "email": "qa@example.com", "user_metadata": {},
}), False)
check("metadata admin 可繞過限制", accounts.is_admin_user({
    "email": "qa@example.com", "user_metadata": {"liuyao_admin": True},
}), True)

print("\n=== 4. Promo 額度合併 ===")
promo_meta = {
    accounts.M_BONUS_GRANTED: True,
    accounts.M_CREDITS: 0,
    accounts.M_FREE_DAY: accounts._today(),
    accounts.M_FREE_USED: 1,
}
accounts.verify_token = lambda token: {
    "id": "user-1", "email": "qa@example.com", "user_metadata": dict(promo_meta),
}
accounts._update_metadata = lambda token, data: promo_meta.update(data)
old_get = accounts.promo_store.get_credits
old_consume = accounts.promo_store.consume
accounts.promo_store.get_credits = lambda uid: 5 if uid == "user-1" else 0
accounts.promo_store.consume = lambda uid, amount=1: 4
try:
    q, _ = accounts.check("token", None, consume=False)
    check("Promo 題數列入總額", q["remaining"], 5)
    check("Promo 欄位分開", q["promo_credits"], 5)
    q, _ = accounts.check("token", None, consume=True)
    check("扣用 Promo 題數", q["promo_credits"], 4)
    check("扣後剩 4", q["remaining"], 4)
finally:
    accounts.promo_store.get_credits = old_get
    accounts.promo_store.consume = old_consume

print()
if fails:
    print(f"❌ {len(fails)} 項失敗")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("✅ 登入額度全部通過")
