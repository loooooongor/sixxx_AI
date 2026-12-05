"""方案層級的最小共用定義。

層級只用三個付費名稱加一個免費：``free``、``light``、``standard``、``premium``。
理論問答只開放給 ``standard`` 以上；``light`` 與 ``free`` 一樣只解卦。
舊資料裡的 ``monthly``／``pro``／``paid`` 一律視為 ``standard``。
"""

from __future__ import annotations

PLAN_TIERS = ("light", "standard", "premium")
THEORY_TIERS = {"standard", "premium", "monthly", "pro", "paid"}

#: 舊名稱對應
ALIASES = {"paid": "standard", "pro": "standard", "monthly": "standard"}


def normalize(tier: str | None) -> str:
    """把各種寫法收斂成 free／light／standard／premium。"""
    value = str(tier or "").strip().lower()
    if not value:
        return "free"
    if value in PLAN_TIERS:
        return value
    if value == "free":
        return "free"
    return ALIASES.get(value, "free")


def can_theory(tier: str | None) -> bool:
    """這個層級可否回答六爻理論問題。"""
    return normalize(tier) in ("standard", "premium")
