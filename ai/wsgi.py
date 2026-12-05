"""Vercel / WSGI 入口。

本機仍用 ``ai/server.py`` 的標準庫 HTTP 伺服器；部署到 Vercel 時，
由這個 WSGI app 接手同一組路由與前端靜態檔。

環境變數（雲端部署必填）：
    DEEPSEEK_API_KEY
    LIUYAO_LLM_PROVIDER   （預設 deepseek）
    LIUYAO_LLM_MODEL      （預設 deepseek-chat）

雲端檔案系統是唯讀的，設定頁的「儲存」會回傳 403；請用上述環境變數。
"""

from __future__ import annotations

import json
import os
import sys
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
for _p in (ROOT / "src", HERE):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from flask import Flask, Response, jsonify, request, send_from_directory  # noqa: E402

from liuyao_ai import (  # noqa: E402
    access, accounts, billing, divination, knowledge, llm, prompt,
)
from liuyao_ai.ledger import Ledger  # noqa: E402
from server import WEB_DIR, board_from_body, parse_when  # noqa: E402

app = Flask(__name__, static_folder=None)
app.json.ensure_ascii = False


# ────────────────────────────── 共用 ──────────────────────────────

def _read_body() -> dict:
    raw = request.get_data(cache=True)
    if not raw:
        return {}
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as e:
        raise ValueError(f"請求內容不是合法 JSON：{e}") from e
    if not isinstance(data, dict):
        raise ValueError("請求內容必須是 JSON 物件")
    return data


def _error(message: str, status: int = 400):
    return jsonify({"ok": False, "error": message}), status


def _build_cast(body: dict) -> dict:
    question = str(body.get("question") or "").strip()
    if not question:
        raise ValueError("請先輸入占問的問題")
    hexagram = body.get("hexagram") or None
    moving = body.get("moving") or []
    if isinstance(moving, str):
        moving = [int(x) for x in moving.replace("，", ",").split(",") if x.strip()]
    moving = [int(x) for x in moving]
    line_values = body.get("line_values") or []
    if isinstance(line_values, str):
        line_values = [int(x) for x in line_values.replace("，", ",").split(",") if x.strip()]
    line_values = [int(x) for x in line_values]
    req = divination.CastRequest(
        question=question,
        hexagram=hexagram,
        moving=moving,
        yongshen=body.get("yongshen") or None,
        when=parse_when(body.get("when")),
        use_coins=bool(body.get("use_coins")),
        line_values=line_values,
        gender=str(body.get("gender") or ""),
    )
    return divination.build_cast(req)


def _resolve_board(body: dict) -> tuple[dict, str, str]:
    provided = board_from_body(body)
    if provided is not None:
        board, question = provided
        return board, question, "client"
    result = _build_cast(body)
    return result["board"], result["meta"]["question"], "server"


def _sse(events) -> Response:
    def generate():
        for event, data in events:
            yield f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

    resp = Response(generate(), mimetype="text/event-stream")
    resp.headers["Cache-Control"] = "no-cache, no-transform"
    resp.headers["X-Accel-Buffering"] = "no"
    return resp


def _refusal_events(board: dict, source: str, mode: str, refusal: dict):
    """政策攔下的拒答：不呼叫模型、不扣次數。"""
    def generate():
        yield "board", board
        yield "meta", {
            "provider": "知幾",
            "model": "內容政策",
            "prompt_chars": 0,
            "board_source": source,
            "mode": mode,
            "hexagram": board["hexagram"],
            "changed_hexagram": board.get("changed_hexagram"),
            "moving_positions": board["moving_positions"],
            "refused": refusal["kind"],
        }
        yield "delta", refusal["message"]
        yield "done", {"ok": True, "refused": True}

    return generate()


def _read_events(board: dict, question: str, source: str, mode: str = "detailed",
                 tier: str = "free", token: str | None = None,
                 consumed_from: str = ""):
    cfg = llm.LLMConfig.load()
    bundle = prompt.build_prompt(board, question, mode=mode, tier=tier)
    yield "board", board
    yield "meta", {
        "provider": cfg.spec["label"],
        "model": cfg.model,
        "prompt_chars": len(bundle.system) + len(bundle.user),
        "board_source": source,
        "mode": mode,
        "hexagram": board["hexagram"],
        "changed_hexagram": board.get("changed_hexagram"),
        "moving_positions": board["moving_positions"],
    }
    parts: list[str] = []
    try:
        for chunk in llm.stream_chat(cfg, bundle.system, bundle.messages()):
            parts.append(chunk)
            yield "delta", chunk
    except llm.LLMError as e:
        yield "error", {"message": str(e)}
    except Exception as e:  # noqa: BLE001
        traceback.print_exc()
        yield "error", {"message": f"伺服器錯誤：{type(e).__name__}"}
    else:
        refused = access.looks_refused("".join(parts))
        if refused and consumed_from:
            accounts.refund(token, consumed_from)
        yield "done", {"ok": True, "refused": refused}


# ────────────────────────────── 靜態檔 ──────────────────────────────

@app.get("/")
@app.get("/index.html")
def index():
    return send_from_directory(WEB_DIR, "index.html")


@app.get("/pricing.html")
def pricing_page():
    return send_from_directory(WEB_DIR, "pricing.html")


@app.get("/login.html")
def login_page():
    return send_from_directory(WEB_DIR, "login.html")


@app.get("/billing-success.html")
def billing_success_page():
    return send_from_directory(WEB_DIR, "billing-success.html")


@app.get("/guide.html")
def guide_page():
    return send_from_directory(WEB_DIR, "guide.html")


@app.get("/glossary.html")
def glossary_page():
    return send_from_directory(WEB_DIR, "glossary.html")


@app.get("/privacy.html")
def privacy_page():
    return send_from_directory(WEB_DIR, "privacy.html")


@app.get("/terms.html")
def terms_page():
    return send_from_directory(WEB_DIR, "terms.html")


@app.get("/robots.txt")
def robots_txt():
    return send_from_directory(WEB_DIR, "robots.txt")


@app.get("/sitemap.xml")
def sitemap_xml():
    return send_from_directory(WEB_DIR, "sitemap.xml")


@app.get("/site.webmanifest")
def site_webmanifest():
    return send_from_directory(WEB_DIR, "site.webmanifest")


@app.get("/404.html")
def not_found_page():
    return send_from_directory(WEB_DIR, "404.html"), 404


@app.get("/assets/<path:rel>")
def asset(rel: str):
    return send_from_directory(WEB_DIR / "assets", rel)


@app.get("/favicon.ico")
def favicon():
    return "", 204


# ────────────────────────────── API ──────────────────────────────

@app.get("/api/health")
def health():
    cfg = llm.LLMConfig.load()
    kb = knowledge.get_kb()
    return jsonify({
        "ok": True,
        "server": "LiuyaoAI/1.0",
        "cloud": bool(os.environ.get("VERCEL")),
        "sections_indexed": len(kb.sections),
        "docs_indexed": len(kb.doc_texts),
        "llm": cfg.public(),
    })


@app.get("/api/providers")
def providers():
    return jsonify({"ok": True, "providers": llm.provider_catalog()})


@app.get("/api/settings")
def get_settings():
    return jsonify({"ok": True, "settings": llm.LLMConfig.load().public()})


@app.post("/api/settings")
def save_settings():
    body = _read_body()
    try:
        subscription = accounts.subscription_status(_bearer_token())
    except accounts.AuthError as e:
        return jsonify({"ok": False, "error": str(e), "need_login": True}), 401
    if not subscription.get("subscribed"):
        local = (not os.environ.get("VERCEL")
                 and request.remote_addr in ("127.0.0.1", "::1"))
        if not local:
            return jsonify({
                "ok": False,
                "error": "自訂 API 金鑰與模型只限訂閱用戶使用。",
                "need_subscription": True,
            }), 403
    cfg = llm.LLMConfig.load()

    if "provider" in body and body["provider"] in llm.PROVIDERS:
        new_provider = body["provider"]
        spec = llm.PROVIDERS[new_provider]
        if new_provider != cfg.provider:
            cfg.provider = new_provider
            cfg.base_url = spec["base_url"]
            cfg.model = spec["default_model"]
    if body.get("model"):
        cfg.model = str(body["model"]).strip()
    if body.get("base_url"):
        cfg.base_url = str(body["base_url"]).strip()
    if "api_key" in body:
        key = str(body["api_key"]).strip()
        if key:
            cfg.api_key = key
    if "clear_key" in body and body["clear_key"]:
        cfg.api_key = ""
    if "temperature" in body:
        cfg.temperature = max(0.0, min(1.5, float(body["temperature"])))
    if "max_tokens" in body:
        cfg.max_tokens = max(256, min(32000, int(body["max_tokens"])))

    try:
        cfg.save()
    except OSError as e:
        return _error(
            "雲端部署無法寫入本機設定檔。請在 Vercel 專案設定環境變數 "
            "DEEPSEEK_API_KEY、LIUYAO_LLM_PROVIDER、LIUYAO_LLM_MODEL。"
            f"（{e}）",
            403,
        )
    return jsonify({"ok": True, "settings": cfg.public()})


@app.get("/api/glossary")
def glossary():
    return jsonify({"ok": True, "glossary": knowledge.get_glossary()})


@app.get("/api/auth/config")
def auth_config():
    return jsonify({"ok": True, "auth": accounts.public_config()})


def _bearer_token() -> str:
    raw = request.headers.get("Authorization", "")
    if raw.lower().startswith("bearer "):
        return raw[7:].strip()
    return ""


def _cookie_secure() -> bool:
    return (request.headers.get("X-Forwarded-Proto", "") == "https"
            or request.is_secure)


@app.get("/api/subscription")
def subscription_status():
    try:
        status = accounts.subscription_status(_bearer_token())
    except accounts.AuthError as e:
        return jsonify({"ok": False, "error": str(e), "need_login": True}), 401
    except accounts.QuotaError as e:
        return jsonify({"ok": False, "error": str(e)}), 503
    return jsonify({"ok": True, **status})


@app.get("/api/quota")
def quota_status():
    try:
        quota, cookie = accounts.check(
            _bearer_token(), request.cookies.get(accounts.GUEST_COOKIE), consume=False)
    except accounts.AuthError as e:
        return jsonify({"ok": False, "error": str(e), "need_login": True}), 401
    except accounts.QuotaError as e:
        return jsonify({"ok": False, "error": str(e)}), 503
    resp = jsonify({"ok": True, "quota": quota})
    if cookie:
        resp.set_cookie(accounts.GUEST_COOKIE, cookie, max_age=accounts.COOKIE_MAX_AGE,
                        httponly=True, samesite="Lax", secure=_cookie_secure())
    return resp


@app.get("/api/stripe/session")
def stripe_session():
    cfg = billing.BillingConfig.load()
    session_id = request.args.get("session_id", "")
    session = billing.retrieve_session(cfg, session_id)
    summary = billing.summary_from(session)
    # 付款完成頁可能比 webhook 先到；這裡補寫一次（以 session id 冪等）。
    try:
        summary["fulfilled"] = billing.fulfill(cfg, session)
    except billing.StripeError as e:
        summary["fulfilled"] = {"fulfilled": False, "reason": str(e)}
    return jsonify(summary)


@app.get("/api/stripe/entitlement")
def stripe_entitlement():
    token = _bearer_token()
    if not token:
        return jsonify({"ok": False, "error": "請先登入。", "need_login": True}), 401
    user = accounts.verify_token(token)
    if not user:
        return jsonify({"ok": False, "error": "登入已過期，請重新登入。"}), 401
    user_id = str(user.get("id") or "")
    led = Ledger()
    return jsonify({
        "ok": True,
        "entitlement": led.get(user_id),
        "pack_credits": led.pack(user_id),
        "tier": led.tier(user_id),
    })


@app.post("/api/stripe/checkout")
def stripe_checkout():
    body = _read_body()
    cfg = billing.BillingConfig.load()
    if not cfg.configured():
        raise billing.StripeError("尚未設定 STRIPE_SECRET_KEY")

    token = _bearer_token()
    if not token:
        return jsonify({
            "ok": False, "error": "請先登入再購買。", "need_login": True,
        }), 401
    try:
        user = accounts.verify_token(token)
    except accounts.QuotaError as e:
        return _error(str(e), 503)
    if not user:
        return jsonify({
            "ok": False, "error": "登入已過期，請重新登入。", "need_login": True,
        }), 401

    user_id = str(user.get("id") or "")
    record = Ledger().get(user_id)
    result = billing.create_checkout(
        cfg, user_id, str(body.get("plan") or ""),
        email=str(user.get("email") or ""),
        customer_id=str(record.get("customer_id") or ""),
    )
    return jsonify({"ok": True, **result})


@app.post("/api/stripe/portal")
def stripe_portal():
    body = _read_body()
    customer_id = str(body.get("customer_id") or "")
    if not customer_id:
        token = _bearer_token()
        if token:
            user = accounts.verify_token(token)
            user_id = str((user or {}).get("id") or "")
            if user_id:
                customer_id = str(Ledger().get(user_id).get("customer_id") or "")
    result = billing.create_portal(billing.BillingConfig.load(), customer_id)
    return jsonify({"ok": True, **result})


@app.post("/api/stripe/webhook")
def stripe_webhook():
    payload = request.get_data(cache=True)
    signature = request.headers.get("Stripe-Signature", "")
    try:
        event = billing.handle_webhook(billing.BillingConfig.load(), payload, signature)
    except billing.StripeError as e:
        return _error(str(e), 400)
    return jsonify({"ok": True, "type": event.get("type")})


@app.post("/api/cast")
def cast():
    result = _build_cast(_read_body())
    return jsonify({"ok": True, **result})


# 注意：雲端不提供 /api/preview。
# 這支原本會把完整系統提示詞（含知識庫）回給任何未登入的人，
# 等於繞過免費版的內容邊界。本機開發仍可用 ai/server.py 的版本。


@app.post("/api/redeem")
@app.post("/api/promo/redeem")
def promo_redeem():
    body = _read_body()
    code = str(body.get("code") or "")
    try:
        result = accounts.redeem_promo(_bearer_token(), code)
    except accounts.AuthError as e:
        return jsonify({"ok": False, "error": str(e), "need_login": True}), 401
    except accounts.PromoRateLimited as e:
        return jsonify({"ok": False, "error": str(e), "rate_limited": True}), 429
    except accounts.PromoError as e:
        return jsonify({"ok": False, "error": str(e)}), 400
    except accounts.PromoUnavailable as e:
        return jsonify({"ok": False, "error": str(e)}), 503
    except accounts.QuotaError as e:
        return jsonify({"ok": False, "error": str(e)}), 503
    return jsonify({"ok": True, **result})


@app.post("/api/read")
def read():
    body = _read_body()
    board, question, source = _resolve_board(body)
    cfg = llm.LLMConfig.load()
    if not cfg.configured():
        return jsonify({
            "ok": False,
            "error": "尚未設定 LLM API key。雲端版請在平台設定 "
                     + cfg.spec["env_key"] + " 環境變數。",
            "board": board,
            "need_settings": True,
        }), 428
    mode = prompt.normalize_mode(body.get("detail") or body.get("mode"))
    token = _bearer_token()
    if mode == "detailed" and not token:
        return jsonify({"ok": False, "error": "詳細版需登入後使用。", "need_login": True}), 403

    # 先判斷內容邊界：政策攔下的問題直接拒答，不扣次數、不呼叫模型。
    tier = accounts.tier_for_token(token)
    refusal = access.classify(question, tier)
    if refusal:
        return _sse(_refusal_events(board, source, mode, refusal))

    try:
        quota, new_cookie, tier = accounts.check_tier(
            token, request.cookies.get(accounts.GUEST_COOKIE), consume=True)
    except accounts.AuthError as e:
        return jsonify({"ok": False, "error": str(e), "need_login": True}), 401
    except accounts.QuotaError as e:
        return jsonify({"ok": False, "error": str(e)}), 503
    if not quota.get("allowed"):
        message = ("今日 1 題免費額度已用完。註冊或登入可獲 5 題一次性額度。"
                   if quota.get("needs_login")
                   else "額度已用完。請明日再來，或查看方案。")
        return jsonify({
            "ok": False,
            "error": message,
            "need_login": bool(quota.get("needs_login")),
            "quota": quota,
        }), 402
    resp = _sse(_read_events(board, question, source, mode, tier, token,
                             quota.get("consumed_from") or ""))
    if new_cookie:
        resp.set_cookie(accounts.GUEST_COOKIE, new_cookie,
                        max_age=accounts.COOKIE_MAX_AGE, httponly=True,
                        samesite="Lax", secure=_cookie_secure())
    return resp


@app.post("/api/followup")
def followup():
    body = _read_body()
    board = body.get("board")
    if not isinstance(board, dict) or not board.get("hexagram"):
        raise ValueError("缺少卦盤資料")
    question = str(body.get("question") or "").strip()
    prior = str(body.get("prior_answer") or "").strip()
    followup_text = str(body.get("followup") or "").strip()
    if not followup_text:
        raise ValueError("請輸入追問內容")

    cfg = llm.LLMConfig.load()
    if not cfg.configured():
        return jsonify({
            "ok": False,
            "error": "尚未設定 LLM API key，無法追問。",
            "need_settings": True,
        }), 428

    mode = prompt.normalize_mode(body.get("detail") or body.get("mode"))
    token = _bearer_token()
    if mode == "detailed" and not token:
        return jsonify({"ok": False, "error": "詳細版需登入後使用。", "need_login": True}), 403
    tier = accounts.tier_for_token(token)
    refusal = access.classify(followup_text, tier)
    if refusal:
        return _sse(_refusal_events(board, "client", mode, refusal))
    bundle = prompt.build_followup(board, question, prior, followup_text, mode=mode,
                                   tier=tier)

    def events():
        try:
            for chunk in llm.stream_chat(cfg, bundle.system, bundle.messages()):
                yield "delta", chunk
        except llm.LLMError as e:
            yield "error", {"message": str(e)}
        except Exception as e:  # noqa: BLE001
            traceback.print_exc()
            yield "error", {"message": f"伺服器錯誤：{type(e).__name__}"}
        else:
            yield "done", {"ok": True}

    return _sse(events())


# ────────────────────────────── 錯誤處理 ──────────────────────────────

@app.errorhandler(ValueError)
def _on_value_error(e):
    return _error(str(e), 400)


@app.errorhandler(llm.LLMError)
def _on_llm_error(e):
    return _error(str(e), 502)


@app.errorhandler(billing.StripeError)
def _on_stripe_error(e):
    return _error(str(e), 502)


@app.errorhandler(404)
def _on_404(e):
    return _error("找不到此路徑", 404)


@app.errorhandler(Exception)
def _on_error(e):
    traceback.print_exc()
    return _error(f"伺服器錯誤：{type(e).__name__} {e}", 500)


if __name__ == "__main__":
    app.run(
        host=os.environ.get("LIUYAO_HOST", "127.0.0.1"),
        port=int(os.environ.get("LIUYAO_PORT", "8849")),
        threaded=True,
        debug=False,
    )
