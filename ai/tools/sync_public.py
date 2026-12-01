"""把 ai/web 的前端檔案同步到 Vercel 的 public/。

Vercel 會把 public/ 當成靜態網站根目錄；API 由根目錄 app.py 的 Flask
應用提供。每次改前端後執行：

    python ai/tools/sync_public.py
"""

from __future__ import annotations

import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "ai" / "web"
DST = ROOT / "public"


def main() -> int:
    if not (SRC / "index.html").is_file():
        print(f"找不到前端：{SRC}")
        return 1
    DST.mkdir(parents=True, exist_ok=True)
    for page in SRC.glob("*.html"):
        shutil.copy2(page, DST / page.name)
    for extra in (list(SRC.glob("*.txt")) + list(SRC.glob("*.xml"))
                  + list(SRC.glob("*.webmanifest")) + list(SRC.glob("*.ico"))):
        shutil.copy2(extra, DST / extra.name)

    # 逐檔覆寫，避免 rmtree 在有檔案被瀏覽器／防毒鎖住時整個同步失敗。
    assets_src = SRC / "assets"
    assets_dst = DST / "assets"
    assets_dst.mkdir(parents=True, exist_ok=True)
    for item in assets_src.rglob("*"):
        if not item.is_file():
            continue
        target = assets_dst / item.relative_to(assets_src)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(item, target)

    print(f"已同步 {SRC} → {DST}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
