"""Promo 模組單元測試（不連 Upstash）。"""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
AI_DIR = HERE.parent
for p in (str(AI_DIR), str(AI_DIR.parent / "src")):
    if p not in sys.path:
        sys.path.insert(0, p)

from liuyao_ai import promo  # noqa: E402

fails = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    if not ok:
        fails.append(f"{name}: got={got!r} want={want!r}")
    print(("OK   " if ok else "FAIL ") + f"{name}: {got}")


print("=== 1. 正規化 ===")
check("去空白轉大寫", promo.normalize_code("  welcome5  "), "WELCOME5")
for bad in ("", "   ", "A B", "中文碼", "A" * 33):
    try:
        promo.normalize_code(bad)
        check(f"拒絕 {bad!r}", False, True)
    except promo.PromoError:
        check(f"拒絕 {bad!r}", True)

print("\n=== 2. 兌換成功 ===")
calls = []
def fake_eval(script, keys, args):
    calls.append((keys, args))
    return ["ok", "5", "12"]
old_eval = promo._eval
old_command = promo._command
old_ensure = promo._ensure_default
promo._command = lambda *args: 1  # 內建碼 EXISTS / 建立查詢
promo._eval = fake_eval
try:
    result = promo.redeem("user-1", "welcome5")
    check("新增 5 題", result["credits_added"], 5)
    check("Promo 餘額 12", result["promo_credits"], 12)
    check("碼已正規化", calls[0][1][4], "WELCOME5")
    check("使用 user id", calls[0][1][0], "user-1")
    check("用戶額度 key", calls[0][0][2], "promo:user:user-1:credits")
    promo._ensure_default = lambda code: None
    promo.redeem("user-1", "FOLLOW5", is_admin=True)
    check("admin 旗標傳入 Lua", calls[1][1][5], "1")
finally:
    promo._eval = old_eval
    promo._command = old_command
    promo._ensure_default = old_ensure

print("\n=== 3. 錯誤映射 ===")
for status, message in (
    ("not_found", "優惠碼無效"),
    ("inactive", "優惠碼已停用"),
    ("expired", "優惠碼已過期"),
    ("used_up", "優惠碼已達使用上限"),
    ("already", "你已兌換過此碼"),
):
    promo._eval = lambda *a, status=status: [status]
    try:
        promo.redeem("user-1", "TEST")
        check(f"{status} 要拋錯", False, True)
    except promo.PromoError as e:
        check(f"{status} 訊息", message in str(e), True)
    finally:
        promo._eval = old_eval

promo._eval = lambda *a: ["rate_limited"]
try:
    promo.redeem("user-1", "TEST")
    check("rate limit 要拋錯", False, True)
except promo.PromoRateLimited:
    check("rate limit 類別", True)
finally:
    promo._eval = old_eval

print("\n=== 4. 查詢與扣減 ===")
old_command = promo._command
old_configured = promo.configured
promo.configured = lambda: True
promo._command = lambda *args: "7"
try:
    check("讀取 Promo 餘額", promo.get_credits("user-1"), 7)
finally:
    promo._command = old_command
    promo.configured = old_configured

promo._eval = lambda *a: 4
try:
    check("原子扣減回 4", promo.consume("user-1", 1), 4)
finally:
    promo._eval = old_eval

print()
if fails:
    print(f"❌ {len(fails)} 項失敗")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("✅ Promo 全部通過")
