# Stripe Checkout 與 Webhook 實作說明

## 架構

```
瀏覽器                       Flask / Vercel                     Stripe
  │  POST /api/stripe/checkout   │                                │
  │  Authorization: Bearer ...   │                                │
  ├─────────────────────────────>│ 1. 驗 Supabase token → user_id  │
  │                              │ 2. resolve_price(plan)          │
  │                              ├───────────────────────────────>│ /v1/prices?lookup_keys[]
  │                              │<───────────────────────────────┤ price_id
  │                              │ 3. POST /v1/checkout/sessions   │
  │                              ├───────────────────────────────>│ metadata{user_id,plan_key}
  │  302 → checkout.stripe.com   │                                │
  │<─────────────────────────────┤                                │
  │  付款完成 → /billing-success.html?session_id=...               │
  │                              │ GET /api/stripe/session         │
  │                              ├───────────────────────────────>│ 取回 session
  │                              │ fulfill() 寫帳本（冪等）        │
  │                              │                                │
  │                              │ POST /api/stripe/webhook        │
  │                              │<───────────────────────────────┤ checkout.completed
  │                              │ 驗簽 → 去重 → 更新 tier/題數    │ invoice.paid
  │                              │                                │ subscription.deleted
```

### 檔案規劃

| 檔案 | 責任 |
|---|---|
| `ai/liuyao_ai/billing.py` | 方案目錄、`lookup_key` → price、建立 Checkout、Portal、驗簽、事件處理 |
| `ai/liuyao_ai/ledger.py` | 權限帳本：訂閱層級、加購包題數、Stripe 物件對應、事件冪等（Upstash／SQLite 雙後端） |
| `ai/liuyao_ai/accounts.py` | 額度合併（每日／加購包／贈送／Promo）、`tier_for_user` 先讀帳本 |
| `ai/wsgi.py`、`ai/server.py` | 路由：checkout／session／entitlement／portal／webhook |
| `ai/web/pricing.html` | 三欄定價頁；未登入導向 `/login.html?next=/pricing.html` |
| `ai/web/billing-success.html` | 付款完成頁；顯示方案與加購題數 |
| `ai/tests/_check_billing.py` | 不連網的單元與事件測試 |

### 為什麼這樣設計

1. **Price 用 `lookup_key` 解析**，不寫死 price id：test／live 只要換金鑰與
   `STRIPE_PRICE_*`，程式不用改。環境變數有值時優先使用。
2. **Checkout 一律帶 `client_reference_id` 與 metadata**：`user_id`、`plan_key`、`tier`。
   訂閱另寫進 `subscription_data.metadata`，之後 `invoice.paid`、`subscription.deleted`
   才找得到人。
3. **權限寫進帳本，不靠 Email 比對**：`ent:<uid>` 存 tier／status／到期日；
   `pack:<uid>` 存加購包題數；`link:sub:*`、`link:cust:*` 反查使用者。
4. **付款完成頁與 Webhook 都會 fulfill，兩邊都以 session id 冪等**：
   本機沒有 webhook 也能測試；正式環境重送事件不會重複加題。
5. **加購包不改變層級**：買 10 題仍是免費層，內容規則與免費相同。

## 事件處理

| 事件 | 動作 |
|---|---|
| `checkout.session.completed` | 一次性方案 → 加題數；訂閱 → 寫 tier／status／customer／subscription |
| `checkout.session.async_payment_failed` | 標記 `payment_failed`，不加題 |
| `invoice.paid` | 續訂成功 → `active`、更新 `current_period_end` |
| `customer.subscription.updated` | 同步狀態；取消或欠費 → tier `free` |
| `customer.subscription.deleted` | 立即取消 → tier `free`、status `canceled` |

## 環境變數

```bash
STRIPE_SECRET_KEY=sk_test_...
STRIPE_WEBHOOK_SECRET=whsec_...
PUBLIC_BASE_URL=https://your-domain

# 可留空，改用 lookup_key
STRIPE_PRICE_LIGHT_PACK=price_...
STRIPE_PRICE_STANDARD=price_...
STRIPE_PRICE_PREMIUM=price_...
```

## 測試方式

### 1. 不連網（CI 用）

```bash
python ai/tests/_check_billing.py     # 方案、Checkout 參數、驗簽、事件、冪等、扣減
python ai/tests/_check_wsgi.py        # 路由與 SSE
python -m pytest tests/ -q            # 排盤引擎
```

### 2. 本機端到端

```bash
python ai/server.py
# 開 http://127.0.0.1:8848/pricing.html
# 先登入（checkout 需要 user_id），按方案 → Stripe Checkout
# 卡號 4242 4242 4242 4242，任意未來到期日、CVC
```

沒有 webhook 也能看到結果：付款完成頁的 `/api/stripe/session` 會補寫權限。

### 3. 本機收 Webhook

```bash
stripe listen --forward-to localhost:8848/api/stripe/webhook
# 把輸出的 whsec_... 填進 .env 的 STRIPE_WEBHOOK_SECRET
stripe trigger checkout.session.completed
```

### 4. 驗證權限

```bash
curl -H "Authorization: Bearer <supabase access token>" \
  http://127.0.0.1:8848/api/stripe/entitlement
```

回傳 `tier`、訂閱狀態與 `pack_credits`。

## 上線檢查清單

- [ ] 三個 price 的 `lookup_key` 已設定（或設 `STRIPE_PRICE_*`）
- [ ] 真人批算是 **recurring / month**（一次性價格不能用在 subscription mode）
- [ ] Vercel 環境變數：`STRIPE_SECRET_KEY`、`STRIPE_WEBHOOK_SECRET`、`PUBLIC_BASE_URL`
- [ ] Webhook 端點指向 `https://<domain>/api/stripe/webhook`，勾選四個事件
- [ ] live key 與 live price 是另一組 id，上線前重測一次
