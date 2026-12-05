"""檢查 Vercel 的單一 Flask Function 與 public/ 靜態檔。"""

from __future__ import annotations

import hashlib
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
AI_DIR = HERE.parent
ROOT = AI_DIR.parent
for p in (str(ROOT), str(AI_DIR), str(ROOT / "src")):
    if p not in sys.path:
        sys.path.insert(0, p)

from werkzeug.test import Client  # noqa: E402

from ai.wsgi import app as flask_app  # noqa: E402
from liuyao_ai import llm as llm_mod  # noqa: E402

# 測試不依賴本機是否填了真的 API key：給一個假的已設定狀態，
# 並停用寫檔，避免 /api/settings 把使用者的 llm.json 覆蓋。
llm_mod.LLMConfig.load = staticmethod(
    lambda: llm_mod.LLMConfig(
        provider="deepseek", model="deepseek-chat",
        api_key="sk-test-dummy", base_url="https://api.deepseek.com",
    )
)
llm_mod.LLMConfig.save = lambda self: None

fails = []


def check(name: str, got, want=True) -> None:
    ok = got == want
    if not ok:
        fails.append(f"{name}: got={got!r} want={want!r}")
    print(("OK   " if ok else "FAIL ") + f"{name}: {got}")


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


for rel in ("index.html", "login.html", "pricing.html", "billing-success.html",
            "robots.txt",
            "assets/app.css", "assets/app.js",
            "assets/coin-front.png", "assets/coin-back.png",
            "assets/coin-front.webp", "assets/coin-back.webp",
            "assets/login-quote.webp", "assets/favicon-32.webp",
            "assets/favicon-48.webp", "assets/favicon-32.png",
            "assets/apple-touch-icon.png", "assets/favicon.ico",
            "assets/logo-mark.webp", "site.webmanifest", "favicon.ico"):
    src = AI_DIR / "web" / rel
    dst = ROOT / "public" / rel
    check(f"public/{rel} 存在", dst.is_file(), True)
    if dst.is_file():
        check(f"public/{rel} 與 ai/web 同步", digest(dst), digest(src))

index_html = (ROOT / "public" / "index.html").read_text(encoding="utf-8")
check("public 首頁有品牌", "知幾筆記" in index_html, True)
check("首頁有提問標題", "此刻，你想問甚麼？" in index_html, True)
check("首頁移除引導句", "先問，再取卦" not in index_html and "猜你可能想問" not in index_html, True)
check("起卦表單預設隱藏", 'id="castForm" hidden' in index_html, True)
check("首頁有建議問題", "未來三個月能否找到工作？" in index_html, True)
check("首頁有 WebP favicon", "favicon-32.webp" in index_html, True)
check("首頁有 manifest", "site.webmanifest" in index_html, True)
check("首頁有執業卦師介紹", "祥師兄：以實戰論證真理" in index_html, True)
check("有 Person schema", '"@type":"Person"' in index_html, True)
check("卦師介紹在社交上方",
      index_html.find('id="practitioner"') < index_html.find('class="seo-social"'), True)
check("首頁有 IG", "instagram.com/loongcfu" in index_html, True)
check("首頁有 Threads", "threads.com/@loongcfu" in index_html, True)

print("\n=== SEO 基本條件 ===")
title = re.search(r"<title>(.*?)</title>", index_html)
check("title 有卦師訓練定位", bool(title and "執業卦師訓練" in title.group(1)), True)
desc = re.search(r'name="description" content="(.*?)"', index_html)
check("有 meta description", bool(desc), True)
if desc:
    check("description 長度 60–120", 60 <= len(desc.group(1)) <= 120, True)
check("唯一 h1", len(re.findall(r"<h1[\s>]", index_html)), 1)
check("內容區 h1 有 AI 六爻占卜", "AI 六爻占卜：執業卦師訓練的六爻解讀" in index_html, True)
check("title 有 AI 六爻占卜", "AI 六爻占卜" in title.group(1) if title else False, True)
check("meta 有 AI 六爻占卜", 'name="description" content="知幾 AI 六爻占卜' in index_html, True)
check("FAQ 為靜態 HTML", index_html.count("<details"), 8)
faq_ld = [b for b in re.findall(
    r'<script type="application/ld\+json">(.*?)</script>', index_html, re.S)
    if '"FAQPage"' in b]
check("有 FAQPage JSON-LD", len(faq_ld), 1)
if faq_ld:
    data = json.loads(faq_ld[0])
    check("FAQPage 有 8 條", len(data.get("mainEntity", [])), 8)
check("robots 禁止爬 /api", "Disallow: /api/" in
      (ROOT / "public" / "robots.txt").read_text(encoding="utf-8"), True)

login_html = (ROOT / "public" / "login.html").read_text(encoding="utf-8")
check("登入頁 noindex", 'name="robots" content="noindex"' in login_html, True)
check("登入頁有 Google", "provider=google" in login_html, True)
check("登入頁沒有 Apple", "Apple" not in login_html, True)
check("登入頁有優惠碼", 'id="promoCode"' in login_html, True)
check("登入頁有 IG", "instagram.com/loongcfu" in login_html, True)
check("登入頁有 Threads", "threads.com/@loongcfu" in login_html, True)

check("app.py 存在", (ROOT / "app.py").is_file(), True)
check("api/ 舊 wrapper 已移除", not (ROOT / "api").exists(), True)

vercel_cfg = json.loads((ROOT / "vercel.json").read_text(encoding="utf-8"))
check("framework 設為 flask", vercel_cfg.get("framework"), "flask")
check("不再用 api functions 設定", "functions" in vercel_cfg, False)
check("已移除 stripe rewrites", vercel_cfg.get("rewrites", []), [])

check("Flask app 可載入", callable(flask_app), True)

r = Client(flask_app).get("/api/health")
check("api.health 200", r.status_code, 200)
check("api.health JSON", json.loads(r.get_data(as_text=True)).get("ok"), True)

payload = json.dumps({"question": "部署測試", "hexagram": "地澤臨", "moving": [2]})
r = Client(flask_app).post("/api/cast", data=payload, content_type="application/json")
data = json.loads(r.get_data(as_text=True))
check("api.cast 200", r.status_code, 200)
check("api.cast 有卦", (data.get("board") or {}).get("hexagram"), "地澤臨")

for path in ("/api/providers", "/api/glossary", "/api/settings"):
    r = Client(flask_app).get(path)
    check(f"{path} 200", r.status_code, 200)

r = Client(flask_app).get("/api/auth/config")
check("auth/config 200", r.status_code, 200)
check("auth config 不含 secret", "sb_secret" not in r.get_data(as_text=True), True)
r = Client(flask_app).get("/api/quota")
check("quota 200", r.status_code, 200)
check("訪客每日額度", json.loads(r.get_data(as_text=True))["quota"]["remaining"], 1)
r = Client(flask_app).get("/api/subscription")
check("subscription 200", r.status_code, 200)
check("訪客未訂閱", json.loads(r.get_data(as_text=True)).get("subscribed"), False)
r = Client(flask_app).post("/api/promo/redeem", json={"code": "TEST"})
check("優惠碼未登入回 401", r.status_code, 401)
r = Client(flask_app).post("/api/redeem", json={"code": "TEST"})
check("/api/redeem 未登入回 401", r.status_code, 401)
r = Client(flask_app).post(
    "/api/read",
    json={"board": data.get("board"), "question": "詳細版測試", "detail": "detailed"},
)
check("訪客詳細版回 403", r.status_code, 403)
r = Client(flask_app).post(
    "/api/settings",
    json={"provider": "deepseek", "model": "deepseek-chat"},
    environ_base={"REMOTE_ADDR": "203.0.113.10"},
)
check("非訂閱者設定回 403", r.status_code, 403)

from liuyao_ai import accounts as account_mod  # noqa: E402
used = account_mod.guest_cookie_value(account_mod._today(), 1)
client = Client(flask_app)
client.set_cookie(account_mod.GUEST_COOKIE, used)
r = client.post(
    "/api/read",
    json={"board": data.get("board"), "question": "配額測試", "detail": "concise"},
)
check("訪客額度用完回 402", r.status_code, 402)
check("402 提示登入", json.loads(r.get_data(as_text=True)).get("need_login"), True)

r = Client(flask_app).get("/")
check("首頁 200", r.status_code, 200)
check("首頁有品牌", "知幾" in r.get_data(as_text=True), True)

r = Client(flask_app).get("/login.html")
check("登入頁 200", r.status_code, 200)
check("登入頁有 Google", "provider=google" in r.get_data(as_text=True), True)

print()
if fails:
    print(f"❌ {len(fails)} 項失敗")
    for f in fails:
        print("  -", f)
    sys.exit(1)
print("✅ Vercel 入口全部通過")
