"""檢查知識庫選冊：旺衰必入選、伏神入選 14、描述型選象意。"""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
AI_DIR = HERE.parent
for p in (str(AI_DIR), str(AI_DIR.parent / "src")):
    if p not in sys.path:
        sys.path.insert(0, p)

from liuyao_ai import knowledge as K  # noqa: E402

fails = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    if not ok:
        fails.append(f"{name}: got={got!r} want={want!r}")
    print(("OK   " if ok else "FAIL ") + f"{name}: {got}")


kb = K.get_kb()
base = {"lines": [], "changed_hexagram": "地雷復"}

print("=== 1. 核心冊必入選 ===")
docs = kb.sections_for_board(base, "我下個月面試一份工作，想問能不能成？")
print("  求職：", docs)
check("含用神 02", "02" in docs)
check("含動靜暗破 04", "04" in docs)
check("含旺衰 03", "03" in docs)
check("最多 5 冊", len(docs) <= 5)

print("\n=== 2. 描述型選象意 ===")
docs = kb.sections_for_board(base, "請猜我心裡想著的一件物品是什麼？")
print("  猜物：", docs)
check("猜物含象意 13", "13" in docs)

print("\n=== 3. 用神伏藏選飛伏 ===")
fu_board = dict(base, yongshen_fu=[{"qin": "妻財", "pos": 2}])
docs = kb.sections_for_board(fu_board, "我想問財運")
print("  伏神：", docs)
check("用神伏藏含 14", "14" in docs)
check("仍有旺衰 03", "03" in docs)

print("\n=== 4. 占問會影響選冊 ===")
a = kb.sections_for_board(base, "請猜我心裡的物品")
b = kb.sections_for_board(base, "我下個月面試工作")
print("  猜物：", a, "求職：", b)
check("不同問題選冊不同", a != b)

print()
if fails:
    print(f"❌ {len(fails)} 項失敗")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("✅ 知識庫選冊全部通過")
