/* ═══════════════════════════════════════════════════════════════
   六爻 · 問卦 — 前端邏輯（無框架，原生 JS）
   版面：左側占問紀錄，右側對話；卦盤收在對話流裡。
   ═══════════════════════════════════════════════════════════════ */
"use strict";

/* ───────────── 狀態 ───────────── */

const S = {
  board: null,            // 目前卦盤
  boardEl: null,          // 目前卦盤卡（DOM）
  question: "",           // 目前占問
  answer: "",             // 目前解卦全文
  busy: false,            // 起卦／串流中
  epoch: 0,               // 換局計數：避免舊串流寫進新畫面
  config: null,           // LLM 設定（公開資訊）
  subscribed: false,      // 月訂狀態（解鎖自訂 API）
  providers: [],
  glossary: {},
  history: [],            // localStorage 紀錄
  activeHistoryId: null,
  pendingRead: null,      // 設定金鑰後要補跑的解讀
  stage: "ask",           // ask | cast | read
  pendingQuestion: "",    // 已問、尚未起卦的問題
};

const prefs = {
  castVersion: 3,
  mode: "numbers",        // numbers | coin
  detail: "concise",      // detailed | concise
  gender: "",
  yongshen: "",
  whenMode: "now",        // now | custom
  when: "",
};

const draft = {
  coinLines: [],
  coinStep: 0,
  numberLines: ["", "", "", "", "", ""],
};

const HEXAGRAM_NAMES = {
  "000000": "坤為地",
  "100000": "地雷復",
  "010000": "地水師",
  "110000": "地澤臨",
  "001000": "地山謙",
  "101000": "地火明夷",
  "011000": "地風升",
  "111000": "地天泰",
  "000100": "雷地豫",
  "100100": "震為雷",
  "010100": "雷水解",
  "110100": "雷澤歸妹",
  "001100": "雷山小過",
  "101100": "雷火豐",
  "011100": "雷風恆",
  "111100": "雷天大壯",
  "000010": "水地比",
  "100010": "水雷屯",
  "010010": "坎為水",
  "110010": "水澤節",
  "001010": "水山蹇",
  "101010": "水火既濟",
  "011010": "水風井",
  "111010": "水天需",
  "000110": "澤地萃",
  "100110": "澤雷隨",
  "010110": "澤水困",
  "110110": "兌為澤",
  "001110": "澤山鹹",
  "101110": "澤火革",
  "011110": "澤風大過",
  "111110": "澤天夬",
  "000001": "山地剝",
  "100001": "山雷頤",
  "010001": "山水蒙",
  "110001": "山澤損",
  "001001": "艮為山",
  "101001": "山火賁",
  "011001": "山風蠱",
  "111001": "山天大畜",
  "000101": "火地晉",
  "100101": "火雷噬嗑",
  "010101": "火水未濟",
  "110101": "火澤睽",
  "001101": "火山旅",
  "101101": "離為火",
  "011101": "火風鼎",
  "111101": "火天大有",
  "000011": "風地觀",
  "100011": "風雷益",
  "010011": "風水渙",
  "110011": "風澤中孚",
  "001011": "風山漸",
  "101011": "風火家人",
  "011011": "巽為風",
  "111011": "風天小畜",
  "000111": "天地否",
  "100111": "天雷無妄",
  "010111": "天水訟",
  "110111": "天澤履",
  "001111": "天山遁",
  "101111": "天火同人",
  "011111": "天風姤",
  "111111": "乾為天"
};


const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));

const HISTORY_KEY = "liuyao.history";           // 固定 key，不再因版本改名
const HISTORY_LEGACY_KEYS = ["liuyao.history.v1"];
const HISTORY_BACKUP_KEY = "liuyao.history.backup.v1";
const PREFS_KEY = "liuyao.prefs.v1";
const MAX_HISTORY = 40;
const DEFAULT_HINT = "Enter 送出　·　Shift + Enter 換行";

// 變卦舊資料不一定有 wx 欄位，前端自備地支五行對照
const ZHI_WX = {
  子: "水", 丑: "土", 寅: "木", 卯: "木", 辰: "土", 巳: "火",
  午: "火", 未: "土", 申: "金", 酉: "金", 戌: "土", 亥: "水",
};

let termPop = null;
let toastTimer = 0;

/* ───────────── 登入與每日額度 ───────────── */

const AUTH_KEY = "liuyao.auth.v1";
let authCfg = null;        // { url, anon_key }
let authSession = null;    // { access_token, refresh_token, expires_at, user }
let quota = null;          // 後端回傳的額度狀態
let authMode = "login";

function loadAuthSession() {
  try {
    const raw = JSON.parse(localStorage.getItem(AUTH_KEY) || "null");
    if (raw && raw.access_token) authSession = raw;
  } catch {
    authSession = null;
  }
}

function saveAuthSession(session) {
  authSession = session;
  try {
    localStorage.setItem(AUTH_KEY, JSON.stringify(session));
  } catch (e) {
    console.warn("無法儲存登入狀態", e);
  }
}

function clearAuthSession() {
  authSession = null;
  try { localStorage.removeItem(AUTH_KEY); } catch { /* 忽略 */ }
}

async function sbFetch(path, { method = "GET", body = null, token = null } = {}) {
  if (!authCfg) throw new Error("登入服務未設定");
  const headers = {
    "content-type": "application/json",
    apikey: authCfg.anon_key,
    Authorization: `Bearer ${token || authCfg.anon_key}`,
  };
  const res = await fetch(authCfg.url + path, {
    method,
    headers,
    body: body == null ? undefined : JSON.stringify(body),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const msg = data.msg || data.error_description || data.message || data.error
      || `HTTP ${res.status}`;
    const err = new Error(msg);
    err.status = res.status;
    throw err;
  }
  return data;
}

async function ensureAuthSession() {
  if (!authSession) return null;
  if (!authCfg) return authSession;
  if (Date.now() < (authSession.expires_at || 0) - 60_000) return authSession;
  if (!authSession.refresh_token) {
    clearAuthSession();
    return null;
  }
  try {
    const data = await sbFetch("/auth/v1/token?grant_type=refresh_token", {
      method: "POST",
      body: { refresh_token: authSession.refresh_token },
    });
    saveAuthSession({
      access_token: data.access_token,
      refresh_token: data.refresh_token || authSession.refresh_token,
      expires_at: Date.now() + (data.expires_in || 3600) * 1000,
      user: data.user
        ? { id: data.user.id, email: data.user.email }
        : authSession.user,
    });
    return authSession;
  } catch {
    clearAuthSession();
    return null;
  }
}

async function authHeaders() {
  const session = await ensureAuthSession();
  return session ? { Authorization: `Bearer ${session.access_token}` } : {};
}

async function consumeOAuthHash() {
  if (typeof URLSearchParams === "undefined") return false;
  const hash = new URLSearchParams(location.hash.replace(/^#/, ""));
  if (hash.get("error_description")) {
    toast(hash.get("error_description"));
  }
  const token = hash.get("access_token");
  if (!token) return false;
  let user = null;
  if (authCfg) {
    try {
      const res = await fetch(`${authCfg.url}/auth/v1/user`, {
        headers: {
          apikey: authCfg.anon_key,
          Authorization: `Bearer ${token}`,
        },
      });
      if (res.ok) user = await res.json();
    } catch {
      /* 沒有用戶資料也能先登入，額度查詢會再補 */
    }
  }
  saveAuthSession({
    access_token: token,
    refresh_token: hash.get("refresh_token") || "",
    expires_at: Date.now() + Number(hash.get("expires_in") || 3600) * 1000,
    user: user ? { id: user.id, email: user.email } : null,
  });
  history.replaceState(null, "", location.pathname + location.search);
  return true;
}

async function initAuth() {
  loadAuthSession();
  try {
    const res = await api("/api/auth/config");
    authCfg = res.auth || null;
  } catch {
    authCfg = null;
  }
  await consumeOAuthHash();
  await ensureAuthSession();
  await refreshQuota();
  await refreshSubscription();
}

async function refreshQuota() {
  try {
    const res = await api("/api/quota");
    quota = res.quota || null;
  } catch (e) {
    if (e.status === 401) {
      clearAuthSession();
      quota = null;
      try {
        const res = await api("/api/quota");
        quota = res.quota || null;
      } catch {
        /* 以訪客身分也讀不到時，保持隱藏 */
      }
    } else if (e.status === 503) {
      quota = null;
    }
  }
  renderQuota();
  renderAuthState();
  renderAuthPanels();
  renderQuotaBanner();
  renderSettingsLocks();
}

function renderQuotaBanner() {
  const banner = $("#quotaBanner");
  if (!banner) return;
  if (!quota || quota.remaining > 0) {
    banner.hidden = true;
    return;
  }
  const guest = !quota.logged_in;
  banner.hidden = false;
  $("#quotaBannerText").textContent = guest
    ? "今日免費額度已用完。註冊帳號可獲 5 題一次性免費額度。"
    : "額度已用完。追蹤 IG 與 Threads，輸入優惠碼可免費領 5 題。";
  const loginBtn = $("#quotaLoginBtn");
  const redeemBtn = $("#quotaRedeemBtn");
  if (loginBtn) loginBtn.hidden = !guest;
  if (redeemBtn) redeemBtn.hidden = guest;
}

async function refreshSubscription() {
  try {
    const res = await api("/api/subscription");
    S.subscribed = !!res.subscribed;
  } catch {
    S.subscribed = false;
  }
  renderSettingsLocks();
}

function renderSettingsLocks() {
  const locked = !S.subscribed;
  ["cfgProvider", "cfgModel", "cfgKey", "cfgBase", "cfgTemp", "cfgMax", "btnClearKey"]
    .forEach((id) => {
      const el = $("#" + id);
      if (el) el.disabled = locked;
    });
  const apiNote = $("#apiLockNote");
  if (apiNote) apiNote.hidden = !locked;

  const detailedBtn = $('#prefDetail [data-detail="detailed"]');
  const canDetailed = !!authSession;
  if (detailedBtn) {
    detailedBtn.disabled = !canDetailed;
    detailedBtn.title = canDetailed ? "" : "詳細版需登入後使用";
  }
  const detailNote = $("#detailLockNote");
  if (detailNote) detailNote.hidden = canDetailed;
  if (!canDetailed && prefs.detail === "detailed") {
    prefs.detail = "concise";
    savePrefs();
  }
  $$("#prefDetail .seg-btn").forEach((b) => {
    b.classList.toggle("is-on", b.dataset.detail === prefs.detail);
  });
}

function renderQuota() {
  const pill = $("#quotaPill");
  if (!pill) return;
  if (!quota) {
    pill.hidden = true;
    return;
  }
  pill.hidden = false;
  pill.classList.toggle("is-warn", !quota.remaining);
  if (quota.logged_in) {
    pill.textContent = quota.remaining > 0
      ? `今日可用 ${quota.remaining} 題`
      : "額度已用完";
    pill.title = `免費 ${quota.free_remaining} 題 · 一次性 ${quota.credits + (quota.promo_credits || 0)} 題`;
  } else {
    pill.textContent = quota.remaining > 0
      ? "今日 1 題免費"
      : "今日免費額度用完 · 註冊多 5 題";
    pill.title = "未登入每日 1 題；註冊可獲 5 題一次性額度";
  }
}

function renderAuthState() {
  const label = $("#accountLabel");
  const state = $("#acctState");
  if (!label || !state) return;
  if (authSession) {
    const email = authSession.user && authSession.user.email || "帳號";
    label.textContent = email.split("@")[0];
    state.textContent = quota ? `${quota.remaining} 題` : "已登入";
  } else {
    label.textContent = "登入";
    state.textContent = "領 5 題";
  }
}

function renderAuthPanels() {
  const out = $("#authLoggedOut");
  const inn = $("#authLoggedIn");
  if (!out || !inn) return;
  out.hidden = !!authSession;
  inn.hidden = !authSession;
  if (authSession) {
    const email = authSession.user && authSession.user.email || "已登入";
    $("#authTitle").textContent = "帳號與額度";
    $("#authSubtitle").textContent = "查看剩餘題數、兌換優惠碼或登出。";
    $("#authWho").textContent = email;
    $("#authQuota").innerHTML = quota
      ? `今日免費：<strong>${quota.free_remaining}</strong> 題<br>一次性額度：<strong>${quota.credits + (quota.promo_credits || 0)}</strong> 題`
        + (quota.promo_credits ? `<br><span class="auth-promo-note">其中 Promo：${quota.promo_credits} 題</span>` : "")
      : "正在讀取額度…";
  } else {
    $("#authTitle").textContent = "登入知幾";
    $("#authSubtitle").textContent = "登入可獲 5 題一次性額度；未登入每日 1 題。";
    $("#btnAuthSubmit").textContent = authMode === "signup" ? "註冊" : "登入";
    $("#authNote").textContent = authMode === "signup"
      ? "註冊後請到 Email 收確認信，再回來登入。"
      : "登入後會獲得 5 題一次性額度；未登入每日可免費問 1 題。";
    $("#authPassword").autocomplete = authMode === "signup" ? "new-password" : "current-password";
  }
}

function setAuthMode(mode) {
  authMode = mode === "signup" ? "signup" : "login";
  $$("#authMode .seg-btn").forEach((b) => {
    b.classList.toggle("is-on", b.dataset.authMode === authMode);
  });
  $("#authError").hidden = true;
  renderAuthPanels();
}

async function openAuth() {
  if (!authCfg) {
    try {
      const res = await api("/api/auth/config");
      authCfg = res.auth || null;
    } catch {
      authCfg = null;
    }
  }
  if (!authCfg) {
    toast("登入服務未設定，請先設定 SUPABASE_URL／SUPABASE_ANON_KEY");
    return;
  }
  if (!$("#settingsSheet").hidden) closeSettings();
  $("#authError").hidden = true;
  $("#authBackdrop").hidden = false;
  $("#authSheet").hidden = false;
  renderAuthPanels();
  setTimeout(() => $("#authEmail")?.focus(), 40);
}

function closeAuth() {
  const sheet = $("#authSheet");
  if (sheet) sheet.hidden = true;
  const backdrop = $("#authBackdrop");
  if (backdrop) backdrop.hidden = true;
}

function authError(message) {
  const el = $("#authError");
  if (!el) return;
  el.textContent = message;
  el.hidden = !message;
}

function authErrorMessage(message) {
  const text = String(message || "");
  if (/Invalid login credentials/i.test(text)) return "Email 或密碼不正確";
  if (/Email not confirmed/i.test(text)) return "請先到 Email 點擊確認信，再回來登入";
  if (/already registered/i.test(text)) return "此 Email 已註冊，請直接登入";
  if (/rate limit|too many/i.test(text)) return "嘗試次數過多，請稍後再試";
  if (/Password should be/i.test(text)) return "密碼至少 6 位";
  return text || "登入失敗，請再試一次";
}

async function submitAuth() {
  if (!authCfg) return authError("登入服務未設定");
  const email = $("#authEmail").value.trim();
  const password = $("#authPassword").value;
  if (!email || !email.includes("@")) return authError("請輸入有效的 Email");
  if (password.length < 6) return authError("密碼至少 6 位");

  const btn = $("#btnAuthSubmit");
  const label = btn.textContent;
  btn.disabled = true;
  btn.textContent = "處理中…";
  authError("");
  try {
    if (authMode === "signup") {
      const data = await sbFetch("/auth/v1/signup", {
        method: "POST",
        body: { email, password },
      });
      if (data.access_token) {
        saveAuthSession({
          access_token: data.access_token,
          refresh_token: data.refresh_token || "",
          expires_at: Date.now() + (data.expires_in || 3600) * 1000,
          user: { id: data.user?.id, email: data.user?.email || email },
        });
        await refreshQuota();
        await refreshSubscription();
        closeAuth();
        toast("註冊成功，已獲 5 題額度");
      } else {
        $("#authNote").textContent = "確認信已寄出，請到 Email 點擊連結後回來登入。";
      }
    } else {
      const data = await sbFetch("/auth/v1/token?grant_type=password", {
        method: "POST",
        body: { email, password },
      });
      saveAuthSession({
        access_token: data.access_token,
        refresh_token: data.refresh_token || "",
        expires_at: Date.now() + (data.expires_in || 3600) * 1000,
        user: { id: data.user?.id, email: data.user?.email || email },
      });
      await refreshQuota();
      await refreshSubscription();
      closeAuth();
      toast("已登入");
    }
  } catch (e) {
    authError(authErrorMessage(e.message));
  } finally {
    btn.disabled = false;
    btn.textContent = label;
    renderAuthPanels();
  }
}

async function logoutAuth() {
  const old = authSession;
  clearAuthSession();
  S.subscribed = false;
  quota = null;
  renderQuota();
  renderAuthState();
  renderAuthPanels();
  renderSettingsLocks();
  closeAuth();
  toast("已登出");
  if (old && authCfg) {
    sbFetch("/auth/v1/logout", { method: "POST", token: old.access_token }).catch(() => {});
  }
  await refreshQuota();
}

async function redeemPromo() {
  const input = $("#promoCodeApp");
  const msg = $("#promoMsgApp");
  const btn = $("#btnRedeemPromo");
  if (!input || !msg || !btn) return;
  const code = input.value.trim().toUpperCase();
  if (!code) {
    msg.textContent = "請輸入優惠碼";
    msg.className = "auth-msg is-on is-bad";
    input.focus();
    return;
  }
  btn.disabled = true;
  btn.textContent = "兌換中…";
  msg.className = "auth-msg";
  msg.textContent = "";
  console.debug("[promo] POST /api/redeem", { code });
  try {
    const data = await api("/api/redeem", {
      method: "POST",
      body: JSON.stringify({ code }),
    });
    console.debug("[promo] response", data);
    if (!data || data.ok === false || data.success === false) {
      throw new Error((data && data.error) || "優惠碼無效或已使用");
    }
    const added = Number(data.credits_added || 0);
    if (data.quota) quota = data.quota;
    renderQuota();
    renderAuthState();
    renderAuthPanels();
    renderQuotaBanner();
    msg.textContent = `兌換成功，已加 ${added} 題。`;
    msg.className = "auth-msg is-on is-ok";
    input.value = "";
    await refreshQuota();
  } catch (e) {
    console.debug("[promo] error", { message: e.message, status: e.status });
    msg.textContent = e.message || "兌換失敗，請再試一次";
    msg.className = "auth-msg is-on is-bad";
  } finally {
    btn.disabled = false;
    btn.textContent = "兌換";
  }
}

/* ───────────── 小工具 ───────────── */

function esc(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;").replace(/</g, "&lt;")
    .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

function pad2(n) { return String(n).padStart(2, "0"); }

function nowLocalInput() {
  const d = new Date();
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`
       + `T${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}

function relTime(iso) {
  const t = new Date(iso).getTime();
  if (!Number.isFinite(t)) return "";
  const diff = (Date.now() - t) / 1000;
  if (diff < 60) return "剛剛";
  if (diff < 3600) return `${Math.floor(diff / 60)} 分鐘前`;
  if (diff < 86400) return `${Math.floor(diff / 3600)} 小時前`;
  if (diff < 86400 * 30) return `${Math.floor(diff / 86400)} 天前`;
  const d = new Date(iso);
  return `${d.getMonth() + 1}/${d.getDate()}`;
}

function sleep(ms) { return new Promise((r) => setTimeout(r, ms)); }

function toast(msg) {
  const el = $("#toast");
  if (!el) return;
  el.textContent = msg;
  el.classList.add("is-on");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove("is-on"), 2000);
}

async function api(path, opts = {}) {
  const headers = { "content-type": "application/json", ...(await authHeaders()) };
  const res = await fetch(path, {
    ...opts,
    headers: { ...headers, ...(opts.headers || {}) },
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    const err = new Error(data.error || `HTTP ${res.status}`);
    err.status = res.status;
    err.data = data;
    err.needLogin = !!data.need_login;
    if (res.status === 401 || res.status === 402) throw err;
    if (!data.error) throw err;
  }
  return data;
}

function llmConfigured() {
  return !!(S.config && S.config.configured);
}

/* ───────────── 極簡 Markdown ───────────── */

function inlineMd(text) {
  let s = esc(text);
  s = s.replace(/`([^`]+)`/g, "<code>$1</code>");
  s = s.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  s = s.replace(/(^|[^*])\*([^*\n]+)\*/g, "$1<em>$2</em>");
  s = s.replace(/「([^」]{1,12})」/g, '<span class="quote">「$1」</span>');
  return s;
}

function renderMd(md) {
  const lines = String(md || "").split("\n");
  const out = [];
  let list = null;
  let quote = null;
  let para = [];

  const flushPara = () => {
    if (para.length) {
      out.push(`<p>${para.map(inlineMd).join("<br>")}</p>`);
      para = [];
    }
  };
  const flushList = () => {
    if (list) { out.push(`<${list.tag}>${list.items.join("")}</${list.tag}>`); list = null; }
  };
  const flushQuote = () => {
    if (quote) { out.push(`<blockquote>${quote.join("<br>")}</blockquote>`); quote = null; }
  };

  for (const raw of lines) {
    const line = raw.replace(/\s+$/, "");
    if (!line.trim()) { flushPara(); flushList(); flushQuote(); continue; }

    let m;
    if ((m = line.match(/^(#{1,6})\s+(.*)$/))) {
      flushPara(); flushList(); flushQuote();
      const lvl = Math.min(6, Math.max(2, m[1].length));
      out.push(`<h${lvl}>${inlineMd(m[2])}</h${lvl}>`);
      continue;
    }
    if ((m = line.match(/^>\s?(.*)$/))) {
      flushPara(); flushList();
      (quote = quote || []).push(inlineMd(m[1]));
      continue;
    }
    if ((m = line.match(/^\s*[-*·]\s+(.*)$/))) {
      flushPara(); flushQuote();
      if (!list || list.tag !== "ul") { flushList(); list = { tag: "ul", items: [] }; }
      list.items.push(`<li>${inlineMd(m[1])}</li>`);
      continue;
    }
    if ((m = line.match(/^\s*(\d+)[.、]\s+(.*)$/))) {
      flushPara(); flushQuote();
      if (!list || list.tag !== "ol") { flushList(); list = { tag: "ol", items: [] }; }
      list.items.push(`<li>${inlineMd(m[2])}</li>`);
      continue;
    }
    flushList(); flushQuote();
    para.push(line);
  }
  flushPara(); flushList(); flushQuote();
  return out.join("");
}

/* ───────────── 術語浮層 ───────────── */

function bindTerms(root) {
  $$("span.quote", root).forEach((el) => {
    const raw = el.textContent.replace(/[「」]/g, "");
    const def = S.glossary[raw];
    if (!def) return;
    el.classList.add("term");
    el.addEventListener("click", (e) => {
      e.stopPropagation();
      if (!termPop) return;
      termPop.innerHTML = `<h4>${esc(raw)}</h4>${esc(def)}`;
      termPop.hidden = false;
      const r = el.getBoundingClientRect();
      const w = termPop.offsetWidth, h = termPop.offsetHeight;
      let left = Math.min(r.left, innerWidth - w - 14);
      let top = r.bottom + 8;
      if (top + h > innerHeight - 10) top = r.top - h - 8;
      termPop.style.left = `${Math.max(10, left)}px`;
      termPop.style.top = `${Math.max(10, top)}px`;
    });
  });
}

/* ═══════════════════════════════════════════════════════════════
   初始化
   ═══════════════════════════════════════════════════════════════ */

function boot() {
  termPop = $("#termPop");
  loadAuthSession();
  fillCoinOptions();
  loadPrefs();
  loadHistory();
  bindEvents();
  syncPrefsUI();
  autosize();
  $("#prefWhen").value = prefs.when || nowLocalInput();
  $("#prompt").placeholder = "寫下你想問的事…";
  showAskStage();

  loadServerInfo();
  initAuth();
}

async function loadServerInfo() {
  try {
    const [health, provRes, glosRes] = await Promise.all([
      api("/api/health"),
      api("/api/providers"),
      api("/api/glossary"),
    ]);
    S.config = health.llm;
    S.providers = provRes.providers || [];
    S.glossary = glosRes.glossary || {};
    renderLlmState();
    fillProviders();
    fillHexagramList();
  } catch (e) {
    const el = $("#llmState");
    if (el) {
      el.textContent = "未連線";
      el.className = "llm-state is-off";
      el.title = "無法連線到本機伺服器，請確認 ai/start.bat 正在執行";
    }
    console.error(e);
  }
}

function renderLlmState() {
  const el = $("#llmState");
  if (!el) return;
  if (!S.config) {
    el.textContent = "未連線";
    el.className = "llm-state is-off";
    el.title = "無法連線到本機伺服器";
    return;
  }
  if (S.config.configured) {
    el.textContent = S.config.model || S.config.provider_label;
    el.className = "llm-state is-ok";
    el.title = `已設定：${S.config.provider_label}／${S.config.model}`;
  } else {
    el.textContent = "未設定金鑰";
    el.className = "llm-state is-warn";
    el.title = "點「設定」填入 API 金鑰後才能解卦";
  }
}

/* ───────────── 事件 ───────────── */

function bindEvents() {
  $("#btnNew").addEventListener("click", resetChat);
  $("#btnAccount").addEventListener("click", () => {
    if (authSession) openAuth();
    else location.href = "/login.html";
  });
  $("#btnCloseAuth").addEventListener("click", closeAuth);
  $("#authBackdrop").addEventListener("click", closeAuth);
  $("#btnAuthSubmit").addEventListener("click", submitAuth);
  $("#btnLogout").addEventListener("click", logoutAuth);
  $("#btnRedeemPromo").addEventListener("click", redeemPromo);
  $("#promoCodeApp").addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); redeemPromo(); }
  });
  $("#quotaRedeemBtn").addEventListener("click", () => {
    if (authSession) openAuth();
    else location.href = "/login.html";
  });
  $("#quotaClose").addEventListener("click", () => {
    const banner = $("#quotaBanner");
    if (banner) banner.hidden = true;
  });
  $$("#authMode .seg-btn").forEach((b) => {
    b.addEventListener("click", () => setAuthMode(b.dataset.authMode));
  });
  $("#authPassword").addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); submitAuth(); }
  });
  $("#btnSettings").addEventListener("click", openSettings);
  $("#btnCloseSettings").addEventListener("click", closeSettings);
  $("#sheetBackdrop").addEventListener("click", closeSettings);
  $("#btnSaveSettings").addEventListener("click", saveSettings);
  $("#btnClearKey").addEventListener("click", clearKey);
  $("#cfgProvider").addEventListener("change", onProviderChange);
  $("#cfgTemp").addEventListener("input", () => {
    $("#tempVal").textContent = Number($("#cfgTemp").value).toFixed(2);
  });
  $("#btnCopy").addEventListener("click", copyAnswer);

  $("#btnMenu").addEventListener("click", openNav);
  $("#navScrim").addEventListener("click", closeNav);

  $("#composer").addEventListener("submit", (e) => {
    e.preventDefault();
    handleSubmit();
  });
  $("#prompt").addEventListener("input", autosize);
  $("#prompt").addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey && !e.isComposing) {
      e.preventDefault();
      handleSubmit();
    }
  });

  $("#castMethod").addEventListener("change", onCastMethodChange);
  $("#btnCast").addEventListener("click", startFromForm);
  $("#btnBackAsk").addEventListener("click", backToAsk);
  $$(".suggest-chip").forEach((btn) => {
    btn.addEventListener("click", () => {
      const prompt = $("#prompt");
      prompt.value = btn.dataset.question || btn.textContent.trim();
      prompt.focus();
      autosize();
      clearCastError();
    });
  });
  $("#btnTossCoin").addEventListener("click", tossNextLine);
  $$("#castGender .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => setGender(btn.dataset.gender));
  });
  $$(".num-input").forEach((inp) => {
    inp.addEventListener("input", () => {
      const pos = Number(inp.dataset.pos);
      draft.numberLines[pos - 1] = inp.value.trim();
      clearCastError();
    });
  });
  $$(".coin-slot").forEach((btn) => {
    btn.addEventListener("click", tossNextLine);
  });
  $$("#prefWhenMode .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      $$("#prefWhenMode .seg-btn").forEach((b) => b.classList.toggle("is-on", b === btn));
      const custom = btn.dataset.when === "custom";
      $("#prefWhenWrap").hidden = !custom;
      if (custom && !$("#prefWhen").value) $("#prefWhen").value = nowLocalInput();
    });
  });
  $$("#prefDetail .seg-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      $$("#prefDetail .seg-btn").forEach((b) => b.classList.toggle("is-on", b === btn));
    });
  });

  document.addEventListener("click", (e) => {
    if (termPop && !termPop.contains(e.target)) termPop.hidden = true;
  });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (termPop) termPop.hidden = true;
    if (!$("#settingsSheet").hidden) closeSettings();
    if ($("#authSheet") && !$("#authSheet").hidden) closeAuth();
    closeNav();
  });

  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "hidden") persistAnswer();
  });
  window.addEventListener("beforeunload", persistAnswer);
}

function autosize() {
  const el = $("#prompt");
  if (!el || !el.style) return;
  el.style.height = "auto";
  const h = el.scrollHeight || 28;
  el.style.height = `${Math.min(Math.max(h, 28), 180)}px`;
}

function setBusyUI(busy, label) {
  S.busy = busy;
  const btn = $("#btnSend");
  const hint = $("#composerHint");
  if (btn) {
    btn.disabled = busy;
    btn.classList.toggle("is-busy", busy);
  }
  if (hint) hint.textContent = busy ? (label || "處理中…") : DEFAULT_HINT;
}

function flashWarn(msg, ms = 3600) {
  const el = $("#dockWarn");
  if (!el) return;
  el.textContent = msg;
  el.hidden = false;
  clearTimeout(flashWarn._t);
  flashWarn._t = setTimeout(() => { el.hidden = true; }, ms);
}

/* ═══════════════════════════════════════════════════════════════
   送出一問：先起卦，或接續追問
   ═══════════════════════════════════════════════════════════════ */

function handleSubmit() {
  const ta = $("#prompt");
  const text = ta.value.trim();
  if (!text) {
    flashWarn("先寫下所問何事。");
    ta.focus();
    return;
  }
  if (S.busy) return;
  if (!S.board) {
    if (S.stage === "cast") startFromForm();
    else enterCastStage();
  } else {
    sendFollowup(text);
  }
}

function showAskStage() {
  S.stage = "ask";
  S.pendingQuestion = "";
  const ask = $("#askStart");
  const cast = $("#castForm");
  const jump = $("#seoJump");
  const dock = $(".dock");
  if (ask) ask.hidden = false;
  if (cast) cast.hidden = true;
  if (jump) jump.hidden = false;
  if (dock) dock.hidden = false;
  $("#empty").hidden = false;
  $("#thread").hidden = true;
  showSeo(true);
}

function showCastStage() {
  S.stage = "cast";
  const ask = $("#askStart");
  const cast = $("#castForm");
  const jump = $("#seoJump");
  const dock = $(".dock");
  if (ask) ask.hidden = true;
  if (cast) cast.hidden = false;
  if (jump) jump.hidden = true;
  if (dock) dock.hidden = true;
  $("#empty").hidden = false;
  $("#thread").hidden = true;
  showSeo(false);
  const q = $("#castQuestion");
  if (q) q.textContent = S.pendingQuestion;
  const castBtn = $("#btnCast");
  if (castBtn) castBtn.disabled = false;
  clearCastError();
}

function showReadStage() {
  S.stage = "read";
  S.pendingQuestion = "";
  const ask = $("#askStart");
  const cast = $("#castForm");
  const dock = $(".dock");
  if (ask) ask.hidden = true;
  if (cast) cast.hidden = true;
  if (dock) dock.hidden = false;
  $("#empty").hidden = true;
  $("#thread").hidden = false;
  showSeo(false);
}

function enterCastStage() {
  const text = $("#prompt").value.trim();
  if (!text) {
    flashWarn("先寫下所問何事。");
    $("#prompt").focus();
    return;
  }
  S.pendingQuestion = text;
  showCastStage();
  if (!prefs.gender && $("#castGender .seg-btn")) {
    $("#castGender .seg-btn").focus();
  } else if (prefs.mode === "numbers") {
    const first = $$(".num-input").find((el) => !el.value);
    (first || $("#numLines .num-input")).focus();
  } else {
    $("#btnTossCoin").focus();
  }
}

function backToAsk() {
  showAskStage();
  const prompt = $("#prompt");
  if (prompt) {
    prompt.focus();
    autosize();
  }
  const vp = $("#viewport");
  if (vp) vp.scrollTop = 0;
}

function buildCastBody(question) {
  const body = {
    question,
    gender: prefs.gender || null,
    yongshen: prefs.yongshen || null,
  };
  if (prefs.whenMode === "custom" && prefs.when) {
    const d = new Date(prefs.when);
    if (!Number.isNaN(d.getTime())) body.when = { iso: d.toISOString() };
  }
  if (prefs.mode === "numbers") {
    body.line_values = numbersLineValues();
  } else if (prefs.mode === "coin") {
    body.line_values = draft.coinLines.slice();
  }
  return body;
}

async function startCast(question) {
  if (S.busy) return;
  const epoch = ++S.epoch;
  setBusyUI(true, "起卦・排盤中…");
  const castBtn = $("#btnCast");
  if (castBtn) castBtn.disabled = true;
  $("#dockWarn").hidden = true;
  $("#empty").hidden = true;
  $("#thread").hidden = false;
  showSeo(false);

  const pending = castingCard();
  $("#thread").appendChild(pending);
  scrollBottom(true);

  try {
    const [res] = await Promise.all([
      api("/api/cast", { method: "POST", body: JSON.stringify(buildCastBody(question)) }),
      sleep(420),
    ]);
    if (epoch !== S.epoch) return;
    if (!res || !res.ok) throw new Error((res && res.error) || "排盤失敗");

    const row = userRow(question, castStamp(res.board));
    $("#thread").insertBefore(row, pending);
    pending.remove();

    S.board = res.board;
    S.question = (res.meta && res.meta.question) || question;
    S.answer = "";

    const card = document.createElement("article");
    card.className = "board-card";
    card.innerHTML = renderBoard(res.board, res.meta || {});
    S.boardEl = card;
    $("#thread").appendChild(card);

    addHistory({
      id: `c${Date.now()}`,
      question: S.question,
      board: res.board,
      meta: res.meta || {},
      at: new Date().toISOString(),
    });

    $("#prompt").value = "";
    autosize();
    $("#prompt").placeholder = "針對此卦追問…";
    updateHeader();
    showReadStage();
    scrollBottom(true);

    if (!llmConfigured()) {
      setBusyUI(false);
      showSetupNotice();
      return;
    }
    await streamRead(res.board, S.question);
  } catch (e) {
    if (epoch !== S.epoch) return;
    pending.remove();
    setBusyUI(false);
    if (!S.board) {
      $("#thread").innerHTML = "";
      $("#thread").hidden = true;
      showCastStage();
      showCastError(e.message || String(e));
    }
    if (castBtn) castBtn.disabled = false;
    flashWarn(e.message || String(e), 6000);
  }
}

async function sendFollowup(text) {
  if (S.busy) return;
  if (!llmConfigured()) {
    showSetupNotice();
    toast("尚未設定 API 金鑰");
    return;
  }
  const epoch = ++S.epoch;
  setBusyUI(true, "解讀中…");
  $("#prompt").value = "";
  autosize();

  $("#thread").appendChild(userRow(text, "追問"));
  const article = buildAnswerEl();
  $("#thread").appendChild(article);
  scrollBottom(true);

  const bodyEl = $(".answer-body", article);
  const modelEl = $(".answer-model", article);
  let acc = "";

  try {
    await ssePost("/api/followup", {
      board: S.board,
      question: S.question,
      prior_answer: S.answer,
      followup: text,
      detail: prefs.detail,
    }, {
      delta: (t) => {
        if (epoch !== S.epoch) return;
        removeThinking(article);
        acc += t;
        bodyEl.innerHTML = renderMd(acc) + '<span class="caret"></span>';
        bindTerms(bodyEl);
        scrollBottom(false);
      },
      done: () => {
        if (epoch !== S.epoch) return;
        bodyEl.innerHTML = renderMd(acc);
        bindTerms(bodyEl);
        modelEl.textContent = "答";
        removeThinking(article);
        scrollBottom(false);
      },
      error: (d) => { throw new Error(d.message || "追問失敗"); },
    });
  } catch (e) {
    if (epoch !== S.epoch) return;
    removeThinking(article);
    const err = document.createElement("div");
    err.className = "err-box";
    err.textContent = e.message || String(e);
    article.appendChild(err);
    scrollBottom(false);
  } finally {
    if (epoch === S.epoch) setBusyUI(false);
  }
}

/* ───────────── SSE 解讀 ───────────── */

function buildAnswerEl() {
  const wrap = document.createElement("article");
  wrap.className = "answer";
  wrap.innerHTML = `
    <div class="answer-head">
      <span class="answer-seal">斷</span>
      <span class="answer-label">解卦</span>
      <span class="answer-model">解讀中…</span>
    </div>
    <div class="thinking">
      <span class="thinking-dots"><i></i><i></i><i></i></span>
      <span class="thinking-text">依八步斷卦…</span>
    </div>
    <div class="answer-body"></div>`;
  return wrap;
}

function removeThinking(article) {
  const t = $(".thinking", article);
  if (t && t.remove) t.remove();
  else if (t) t.hidden = true;
}

async function streamRead(board, question) {
  const epoch = ++S.epoch;
  const article = buildAnswerEl();
  $("#thread").appendChild(article);
  scrollBottom(true);

  const bodyEl = $(".answer-body", article);
  const modelEl = $(".answer-model", article);
  let acc = "";

  try {
    await ssePost("/api/read", {
      board,
      question: board.question || question,
      detail: prefs.detail,
    }, {
      board: (data) => {
        if (epoch !== S.epoch) return;
        if (!sameCast(data, board)) {
          console.warn("[liuyao] 卦盤不一致，已同步為伺服器實際解讀的卦盤", { shown: board, used: data });
          S.board = data;
          if (S.boardEl) S.boardEl.innerHTML = renderBoard(data, {});
          const item = S.history.find((h) => h.id === S.activeHistoryId);
          if (item) { item.board = data; saveHistory(); }
          const note = document.createElement("div");
          note.className = "err-box";
          note.textContent = "注意：解讀所用的卦盤與原先排出的不同，畫面已同步為實際解讀的卦盤。";
          article.parentNode && article.parentNode.insertBefore(note, article);
        }
      },
      meta: (data) => {
        if (epoch !== S.epoch) return;
        modelEl.textContent = `${data.provider} · ${data.model}`;
        removeThinking(article);
      },
      delta: (text) => {
        if (epoch !== S.epoch) return;
        removeThinking(article);
        acc += text;
        bodyEl.innerHTML = renderMd(acc) + '<span class="caret"></span>';
        bindTerms(bodyEl);
        scrollBottom(false);
      },
      error: (data) => { throw new Error(data.message || "解卦失敗"); },
      done: () => {
        if (epoch !== S.epoch) return;
        bodyEl.innerHTML = renderMd(acc);
        bindTerms(bodyEl);
        removeThinking(article);
        S.answer = acc;
        persistAnswer();
        updateHeader();
        refreshQuota();
        scrollBottom(false);
      },
    });
  } catch (e) {
    if (epoch !== S.epoch) return;
    removeThinking(article);
    if (acc) {
      bodyEl.innerHTML = renderMd(acc);
      bindTerms(bodyEl);
      S.answer = acc;
    }
    const err = document.createElement("div");
    err.className = "err-box";
    err.innerHTML = esc(e.message || String(e));
    if (e.needLogin) {
      const guest = !(e.quota && e.quota.logged_in);
      err.innerHTML += `<div class="err-actions"><button class="btn-outline" type="button">${guest ? "註冊領取 5 題" : "兌換優惠碼"}</button></div>`;
      const btn = $(".err-actions button", err);
      if (btn) {
        btn.addEventListener("click", () => {
          if (guest) location.href = "/login.html";
          else openAuth();
        });
      }
    } else if (e.needSettings || /API key|金鑰|設定/.test(e.message || "")) {
      err.innerHTML += '<div class="err-actions"><button class="btn-outline" type="button">前往設定</button></div>';
      const btn = $(".err-actions button", err);
      if (btn) btn.addEventListener("click", openSettings);
    }
    article.appendChild(err);
    scrollBottom(false);
  } finally {
    if (epoch === S.epoch) setBusyUI(false);
  }
}

function sameCast(a, b) {
  if (!a || !b) return false;
  const moving = (x) => (x.moving_positions || []).slice().sort((p, q) => p - q).join(",");
  return String(a.hexagram || "") === String(b.hexagram || "")
    && String(a.changed_hexagram || "") === String(b.changed_hexagram || "")
    && String(a.cast_time && a.cast_time.moment || "") === String(b.cast_time && b.cast_time.moment || "")
    && moving(a) === moving(b);
}

function ssePost(path, body, handlers) {
  return authHeaders().then((auth) => fetch(path, {
    method: "POST",
    headers: { "content-type": "application/json", ...auth },
    body: JSON.stringify(body),
  })).then(async (res) => {
    if (!res.ok) {
      const data = await res.json().catch(() => ({}));
      const err = new Error(data.error || `HTTP ${res.status}`);
      err.status = res.status;
      err.needSettings = !!data.need_settings;
      err.needLogin = !!data.need_login;
      err.quota = data.quota || null;
      if (data.quota) {
        quota = data.quota;
        renderQuota();
        renderAuthState();
        renderQuotaBanner();
      }
      throw err;
    }
    if (!res.body) throw new Error("此瀏覽器不支援串流回應。");

    const reader = res.body.getReader();
    const decoder = new TextDecoder("utf-8");
    let buf = "";

    const dispatch = (chunk) => {
      for (const block of chunk.split("\n\n")) {
        if (!block.trim()) continue;
        let event = "message";
        const dataLines = [];
        for (const line of block.split("\n")) {
          if (line.startsWith("event:")) event = line.slice(6).trim();
          else if (line.startsWith("data: ")) dataLines.push(line.slice(6));
          else if (line.startsWith("data:")) dataLines.push(line.slice(5));
        }
        if (!dataLines.length) continue;
        const raw = dataLines.join("\n");
        let payload = raw;
        try { payload = JSON.parse(raw); } catch { /* 純文字 */ }
        const h = handlers[event];
        if (h) h(payload);
      }
    };

    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buf += decoder.decode(value, { stream: true });
      const idx = buf.lastIndexOf("\n\n");
      if (idx >= 0) {
        const ready = buf.slice(0, idx + 2);
        buf = buf.slice(idx + 2);
        dispatch(ready);
      }
    }
    if (buf.trim()) dispatch(buf);
  });
}

/* ═══════════════════════════════════════════════════════════════
   對話元素
   ═══════════════════════════════════════════════════════════════ */

function userRow(text, stamp) {
  const div = document.createElement("div");
  div.className = "row row-user";
  div.innerHTML = `<div class="user-bubble">${esc(text)}</div>`
    + (stamp ? `<div class="row-meta">${esc(stamp)}</div>` : "");
  return div;
}

function castStamp(board) {
  const ct = (board && board.cast_time) || {};
  if (!ct.moment_display) return "起卦";
  return `${ct.moment_display}　${ct.shichen || ""}時　起卦`;
}

function castingCard() {
  const div = document.createElement("div");
  div.className = "casting";
  div.innerHTML = `
    <div class="casting-label">擲錢・排盤</div>
    <div class="casting-hex">
      <span class="casting-bar"></span><span class="casting-bar"></span>
      <span class="casting-bar"></span><span class="casting-bar"></span>
      <span class="casting-bar"></span><span class="casting-bar"></span>
    </div>`;
  return div;
}

function showSetupNotice() {
  if (!S.board) return;
  $$(".notice", $("#thread")).forEach((el) => el.remove());
  const el = document.createElement("div");
  el.className = "notice";
  el.innerHTML = `
    <span class="notice-mark">!</span>
    <div class="notice-body">
      <b>卦盤已排好，尚未設定 API 金鑰</b>
      <p>到「設定」填入金鑰，就能解這一卦；卦已定，不會重擲。</p>
    </div>
    <button class="btn-outline" type="button">前往設定</button>`;
  const btn = $("button", el);
  if (btn) {
    btn.addEventListener("click", () => {
      S.pendingRead = () => {
        if (!S.board) return;
        if (el.remove) el.remove();
        streamRead(S.board, S.question);
      };
      openSettings();
    });
  }
  $("#thread").appendChild(el);
  scrollBottom(true);
}

function scrollBottom(force) {
  const vp = $("#viewport");
  if (!vp) return;
  const gap = vp.scrollHeight - vp.scrollTop - vp.clientHeight;
  if (force || gap < 180) vp.scrollTop = vp.scrollHeight;
}

/* 進入問答後收起首頁的品牌說明與 FAQ，返回起卦畫面時再顯示。 */
function showSeo(show) {
  const el = $("#about");
  if (el) el.hidden = !show;
}

function updateHeader() {
  const title = S.question || "新的占問";
  const titleEl = $("#chatTitle");
  if (titleEl) {
    titleEl.textContent = title;
    titleEl.title = title;
  }
  const sub = $("#chatSub");
  if (sub) {
    if (S.board) {
      const b = S.board;
      const ct = b.cast_time || {};
      const gua = b.hexagram + (b.changed_hexagram && b.changed_hexagram !== b.hexagram ? " → " + b.changed_hexagram : "");
      sub.textContent = `${gua}　·　${ct.month_gz || ""}月${ct.day_gz || ""}日`;
      sub.hidden = false;
    } else {
      sub.textContent = "";
      sub.hidden = true;
    }
  }
  const copy = $("#btnCopy");
  if (copy) copy.hidden = !S.answer;
}

/* ═══════════════════════════════════════════════════════════════
   卦盤渲染（輸出寫入 #boardContent，再掛成卡片）
   ═══════════════════════════════════════════════════════════════ */

function renderBoard(board, meta) {
  const ct = board.cast_time || {};
  const changed = board.changed_hexagram && board.changed_hexagram !== board.hexagram
    ? board.changed_hexagram
    : "";
  const lines = board.lines || [];
  const changedByPos = new Map((board.changed_lines || []).map((l) => [l.pos, l]));

  const barHtml = (yinYang) => {
    const yin = yinYang === "陰";
    return yin
      ? '<div class="h-bars yin"><span class="h-bar"></span><span class="h-bar"></span></div>'
      : '<div class="h-bars yang"><span class="h-bar"></span></div>';
  };

  const mainRows = lines.map((ln) => {
    const flag = ln.pos === board.world_pos ? "世" : ln.pos === board.response_pos ? "應" : "";
    return `
      <div class="brow main ${ln.is_moving ? "is-moving" : ""}">
        <span class="b-shen">${esc(ln.shen)}</span>
        <span class="b-qin">${esc(ln.qin)}</span>
        <span class="b-najia">${esc(ln.gan)}${esc(ln.zhi)}${esc(ln.wx)}</span>
        <span class="b-bars-wrap">
          <span class="b-bars">${barHtml(ln.yin_yang)}</span>
          <span class="b-mark">${flag}</span>
        </span>
      </div>`;
  }).join("");

  const changedRows = changed
    ? lines.map((ln) => {
        const ch = changedByPos.get(ln.pos);
        if (!ch) return "";
        const wx = ch.wx || ZHI_WX[ch.zhi] || "";
        return `
          <div class="brow changed ${ln.is_moving ? "is-moving" : ""}">
            <span class="b-qin">${esc(ch.qin)}</span>
            <span class="b-najia">${esc(ch.gan)}${esc(ch.zhi)}${esc(wx)}</span>
            <span class="b-bars">${barHtml(ch.yin_yang)}</span>
          </div>`;
      }).join("")
    : "";

  const html = `
    <header class="b-head">
      <span class="b-four-label">四值</span>
      <span class="b-when">${esc(ct.year_gz)}年　${esc(ct.month_gz)}月　${esc(ct.day_gz)}日　${esc(ct.shichen)}時</span>
    </header>

    <div class="b-split${changed ? "" : " solo"}">
      <section class="b-side">
        <div class="b-col-head">
          <span class="b-col-name">${esc(board.hexagram)}</span>
          <span class="b-col-sub">${esc(board.palace)}宮 · ${esc(board.palace_wx)}</span>
        </div>
        <div class="b-rows">${mainRows}</div>
      </section>
      ${changed ? `<section class="b-side b-side-changed">
        <div class="b-col-head">
          <span class="b-col-name">${esc(changed)}</span>
          <span class="b-col-sub">變卦</span>
        </div>
        <div class="b-rows">${changedRows}</div>
      </section>` : ""}
    </div>`;

  const host = $("#boardContent");
  if (host) host.innerHTML = html;
  return html;
}

/* ═══════════════════════════════════════════════════════════════
   設定與占問偏好
   ═══════════════════════════════════════════════════════════════ */

function fillProviders() {
  const sel = $("#cfgProvider");
  if (!sel) return;
  sel.innerHTML = S.providers
    .map((p) => `<option value="${esc(p.id)}">${esc(p.label)}</option>`)
    .join("");
  if (S.config) sel.value = S.config.provider;
}

function fillHexagramList() {
  const names = [
    "乾為天", "坤為地", "水雷屯", "山水蒙", "水天需", "天水訟", "地水師", "水地比",
    "風天小畜", "天澤履", "地天泰", "天地否", "天火同人", "火天大有", "地山謙", "雷地豫",
    "澤雷隨", "山風蠱", "地澤臨", "風地觀", "火雷噬嗑", "山火賁", "山地剝", "地雷復",
    "天雷無妄", "山天大畜", "山雷頤", "澤風大過", "坎為水", "離為火", "澤山咸", "雷風恆",
    "天山遁", "雷天大壯", "火地晉", "地火明夷", "風火家人", "火澤睽", "水山蹇", "雷水解",
    "山澤損", "風雷益", "澤天夬", "天風姤", "澤地萃", "地風升", "澤水困", "水風井",
    "澤火革", "火風鼎", "震為雷", "艮為山", "風山漸", "雷澤歸妹", "雷火豐", "火山旅",
    "巽為風", "兌為澤", "風水渙", "水澤節", "風澤中孚", "雷山小過", "水火既濟", "火水未濟",
  ];
  const list = $("#hexList");
  if (list) list.innerHTML = names.map((n) => `<option value="${n}">`).join("");
}

function fillCoinOptions() {
  const options = [
    ["7", "少陽（一背二字）"],
    ["8", "少陰（二背一字）"],
    ["9", "老陽（三背）"],
    ["6", "老陰（三字）"],
  ];
  $$(".coin-line").forEach((sel) => {
    sel.innerHTML = '<option value="">請選</option>'
      + options.map(([v, label]) => `<option value="${v}">${label}</option>`).join("");
  });
}

function numberToLineValue(raw) {
  const n = Number(raw);
  if (!Number.isInteger(n) || n < 0) return null;
  let r = n % 8;
  if (r === 0) r = 8;
  if (r === 1) return 9;                 // 陽動
  if (r === 2 || r === 3 || r === 5) return 8; // 陰
  if (r === 4 || r === 6 || r === 7) return 7; // 陽
  if (r === 8) return 6;                 // 陰動
  return null;
}

function numbersLineValuesOf(raw) {
  const parts = String(raw || "").split(/[\s,，、]+/).filter(Boolean);
  if (parts.length !== 6) return null;
  const vals = parts.map(numberToLineValue);
  return vals.every((v) => v !== null) ? vals : null;
}

function numbersLineValues() {
  return numbersLineValuesOf(draft.numberLines.join(","));
}

function coinValueFromBacks(backs) {
  if (backs === 0) return 6;   // 三字，老陰
  if (backs === 1) return 7;   // 一背二字，少陽
  if (backs === 2) return 8;   // 二背一字，少陰
  return 9;                    // 三背，老陽
}

function hexagramNameFromDraft() {
  if (draft.coinLines.length !== 6) return "";
  const key = draft.coinLines.map((v) => (v === 7 || v === 9 ? "1" : "0")).join("");
  return HEXAGRAM_NAMES[key] || "";
}

function renderCoinResults() {
  const box = $("#coinResults");
  if (!box) return;
  const rows = [];
  for (let i = 5; i >= 0; i--) {
    const v = draft.coinLines[i];
    if (!v) {
      rows.push('<div class="hex-row is-empty"><i class="bar"></i></div>');
      continue;
    }
    const yang = v === 7 || v === 9;
    const moving = v === 6 || v === 9;
    const bars = yang
      ? '<i class="bar"></i>'
      : '<i class="bar"></i><i class="bar"></i>';
    const mark = moving ? `<b class="move">${v === 9 ? "○" : "×"}</b>` : "";
    rows.push(`<div class="hex-row ${yang ? "yang" : "yin"}${moving ? " moving" : ""}">${bars}${mark}</div>`);
  }
  box.innerHTML = rows.join("");
  const done = draft.coinStep >= 6;
  const name = done ? hexagramNameFromDraft() : "";
  const btn = $("#btnTossCoin");
  if (btn) {
    btn.textContent = name || "搖卦";
    btn.classList.toggle("is-done", done && Boolean(name));
    btn.disabled = done;
    if (typeof btn.setAttribute === "function") {
      btn.setAttribute("aria-label", name ? `卦已搖成：${name}` : "搖卦");
    }
  }
}

function loadPrefs() {
  try {
    const raw = JSON.parse(localStorage.getItem(PREFS_KEY) || "{}");
    if (raw.castVersion === 3
        && (raw.mode === "numbers" || raw.mode === "coin")) prefs.mode = raw.mode;
    if (raw.detail === "concise" || raw.detail === "detailed") prefs.detail = raw.detail;
    if (raw.gender === "male" || raw.gender === "female") prefs.gender = raw.gender;
    if (typeof raw.yongshen === "string") prefs.yongshen = raw.yongshen;
    if (raw.whenMode === "now" || raw.whenMode === "custom") prefs.whenMode = raw.whenMode;
    if (typeof raw.when === "string") prefs.when = raw.when;
  } catch {
    /* 忽略壞資料 */
  }
}

function savePrefs() {
  try {
    localStorage.setItem(PREFS_KEY, JSON.stringify(prefs));
  } catch (e) {
    console.warn("無法寫入本機偏好", e);
  }
}

function syncPrefsUI() {
  const method = $("#castMethod");
  if (method) method.value = prefs.mode;
  $$("#prefDetail .seg-btn").forEach((b) => b.classList.toggle("is-on", b.dataset.detail === prefs.detail));
  $$("#prefWhenMode .seg-btn").forEach((b) => b.classList.toggle("is-on", b.dataset.when === prefs.whenMode));
  const ys = $("#prefYongshen");
  if (ys) ys.value = prefs.yongshen;
  const when = $("#prefWhen");
  if (when && prefs.when) when.value = prefs.when;
  const whenWrap = $("#prefWhenWrap");
  if (whenWrap) whenWrap.hidden = prefs.whenMode !== "custom";
  syncCastPanels();
  updateDockNote();
  renderSettingsLocks();
}

function updateDockNote() {
  const el = $("#dockNote");
  if (!el) return;
  const bits = [];
  if (prefs.yongshen) bits.push(`用神 ${prefs.yongshen}`);
  if (prefs.whenMode === "custom" && prefs.when) {
    bits.push(`指定時間 ${prefs.when.replace("T", " ")}`);
  }
  el.textContent = bits.join("　·　");
  el.hidden = bits.length === 0;
}

function activeSeg(sel) {
  const on = $(`${sel} .seg-btn.is-on`);
  return on ? on.dataset : {};
}

function syncCastPanels() {
  const coin = $("#castCoinPanel");
  const nums = $("#castNumbersPanel");
  if (coin) coin.hidden = prefs.mode !== "coin";
  if (nums) nums.hidden = prefs.mode !== "numbers";
  $$("#castGender .seg-btn").forEach((b) => b.classList.toggle("is-on", b.dataset.gender === prefs.gender));
  $$(".num-input").forEach((inp) => {
    const pos = Number(inp.dataset.pos);
    inp.value = draft.numberLines[pos - 1] || "";
  });
  renderCoinResults();
}

function setGender(gender) {
  prefs.gender = gender;
  savePrefs();
  syncCastPanels();
  clearCastError();
}

function clearCastError() {
  const el = $("#castFormError");
  if (!el) return;
  el.textContent = "";
  el.hidden = true;
}

function showCastError(msg) {
  const el = $("#castFormError");
  if (!el) return;
  el.textContent = msg;
  el.hidden = false;
}

function resetCoinDraft() {
  coinBusy = false;
  draft.coinLines = [];
  draft.coinStep = 0;
  $$(".coin-slot .coin3d").forEach((el) => el.classList.remove("show-back", "is-flipping"));
  renderCoinResults();
}

function resetCastDraft() {
  resetCoinDraft();
  draft.numberLines = ["", "", "", "", "", ""];
  $$(".num-input").forEach((inp) => { inp.value = ""; });
  clearCastError();
}

function playCoinFlip() {
  return new Promise((resolve) => {
    const coins = $$(".coin-slot .coin3d");
    coins.forEach((el) => {
      el.classList.remove("is-flipping", "show-back");
      void el.offsetWidth;
      el.classList.add("is-flipping");
    });
    window.setTimeout(() => {
      coins.forEach((el) => el.classList.remove("is-flipping"));
      resolve();
    }, 960);
  });
}

let coinBusy = false;

async function tossNextLine() {
  if (coinBusy || draft.coinStep >= 6) return;
  coinBusy = true;
  clearCastError();
  const btn = $("#btnTossCoin");
  if (btn) btn.disabled = true;
  const faces = [Math.random() < 0.5, Math.random() < 0.5, Math.random() < 0.5];
  await playCoinFlip();
  $$(".coin-slot .coin3d").forEach((el, i) => el.classList.toggle("show-back", faces[i]));
  const backs = faces.filter(Boolean).length;
  draft.coinLines.push(coinValueFromBacks(backs));
  draft.coinStep += 1;
  renderCoinResults();
  coinBusy = false;
}

function onCastMethodChange() {
  prefs.mode = $("#castMethod").value === "coin" ? "coin" : "numbers";
  savePrefs();
  syncCastPanels();
  clearCastError();
}

function startFromForm() {
  const question = (S.pendingQuestion || $("#prompt").value).trim();
  if (!question) {
    showCastError("請先寫下所問何事。");
    backToAsk();
    return;
  }
  if (!prefs.gender) {
    showCastError("請先選性別；感情卦會用性別取用神。");
    return;
  }
  if (prefs.mode === "numbers") {
    const vals = numbersLineValues();
    if (!vals) {
      showCastError("請填好六個數字（例：13, 5, 24, 6, 4, 8）。");
      return;
    }
  } else if (prefs.mode === "coin") {
    if (draft.coinLines.length !== 6) {
      showCastError("請先依序搖完六爻。");
      return;
    }
  }
  clearCastError();
  startCast(question);
}

function openSettings() {
  if (!S.config) {
    toast("伺服器未連線，無法開啟設定");
    return;
  }
  if ($("#authSheet") && !$("#authSheet").hidden) closeAuth();
  syncSettingsForm();
  renderSettingsLocks();
  refreshSubscription();
  const err = $("#sheetError");
  if (err) err.hidden = true;
  $("#sheetBackdrop").hidden = false;
  $("#settingsSheet").hidden = false;
  const sheet = $("#settingsSheet");
  if (sheet && sheet.focus) setTimeout(() => sheet.focus(), 30);
  closeNav();
}

function syncSettingsForm() {
  if (!S.config) return;
  $("#cfgProvider").value = S.config.provider;
  $("#cfgModel").value = S.config.model || "";
  $("#cfgKey").value = "";
  $("#cfgKey").placeholder = S.config.has_key ? "已設定，留空不變" : "貼上 API key";
  const keyHint = $("#cfgKeyHint");
  if (keyHint) {
    keyHint.textContent = S.config.has_key
      ? `已設定（${S.config.key_hint || "已儲存"}）；留空則不變。`
      : "";
  }
  $("#cfgBase").value = S.config.base_url || "";
  $("#cfgBaseWrap").hidden = S.config.provider !== "custom";
  $("#cfgTemp").value = S.config.temperature;
  $("#tempVal").textContent = Number(S.config.temperature).toFixed(2);
  $("#cfgMax").value = S.config.max_tokens;

  const spec = S.providers.find((p) => p.id === S.config.provider);
  const list = $("#modelList");
  if (list) list.innerHTML = ((spec && spec.models) || []).map((m) => `<option value="${esc(m)}">`).join("");

  updateCfgNote();
  syncPrefsUI();
  if (!$("#prefWhen").value) $("#prefWhen").value = nowLocalInput();
}

function updateCfgNote() {
  const note = $("#cfgNote");
  if (!note) return;
  const pid = $("#cfgProvider").value;
  const meta = S.config && S.config.provider === pid ? S.config : null;
  const url = (meta && meta.key_url) || "";
  note.innerHTML = [
    "金鑰只儲存在本機 <code>ai/config/llm.json</code>，不會上傳到任何第三方。",
    url ? `取得金鑰：<a href="${esc(url)}" target="_blank" rel="noopener">${esc(url)}</a>` : "",
    meta && meta.env_key ? `也可改用環境變數 <code>${esc(meta.env_key)}</code>。` : "",
  ].filter(Boolean).join("<br>");
}

function closeSettings() {
  $("#sheetBackdrop").hidden = true;
  $("#settingsSheet").hidden = true;
}

function onProviderChange() {
  const pid = $("#cfgProvider").value;
  const p = S.providers.find((x) => x.id === pid);
  if (!p) return;
  $("#cfgModel").value = p.default_model || "";
  const list = $("#modelList");
  if (list) list.innerHTML = (p.models || []).map((m) => `<option value="${esc(m)}">`).join("");
  $("#cfgBaseWrap").hidden = pid !== "custom";
  // 切換供應商後，舊供應商的端點與金鑰不可沿用到新供應商
  $("#cfgBase").value = "";
  $("#cfgKey").value = "";
  $("#cfgKey").placeholder = "貼上 API key";
  const hint = $("#cfgKeyHint");
  if (hint) hint.textContent = "";
  updateCfgNote();
}

function showSheetError(msg) {
  const el = $("#sheetError");
  if (!el) return;
  el.textContent = msg;
  el.hidden = false;
}

async function saveSettings() {
  if (!S.config) return;

  const whenMode = (activeSeg("#prefWhenMode").when) || "now";
  const whenVal = $("#prefWhen").value;

  if (whenMode === "custom" && !whenVal) {
    showSheetError("請指定占卦時間，或改回「現在」。");
    return;
  }

  if (!S.subscribed) {
    prefs.detail = (activeSeg("#prefDetail").detail) || "concise";
    prefs.yongshen = $("#prefYongshen").value;
    prefs.whenMode = whenMode;
    prefs.when = whenVal;
    savePrefs();
    updateDockNote();
    closeSettings();
    toast("已儲存占問偏好；自訂 API 需訂閱後使用");
    return;
  }

  const pid = $("#cfgProvider").value;
  const p = S.providers.find((x) => x.id === pid);
  const baseUrl = $("#cfgBase").value.trim();
  const modelVal = $("#cfgModel").value.trim();
  if (pid === "custom" && !baseUrl) {
    showSheetError("自訂端點需要填 Base URL（例：https://your-endpoint/v1）。");
    return;
  }
  if (pid === "custom" && !modelVal) {
    showSheetError("自訂端點需要填模型名稱（例：deepseek-chat）。");
    return;
  }
  const payload = {
    provider: pid,
    model: modelVal || (p && p.default_model) || "",
    base_url: pid === "custom" ? baseUrl : "",
    temperature: Number($("#cfgTemp").value),
    max_tokens: Number($("#cfgMax").value),
  };
  const key = $("#cfgKey").value.trim();
  if (key) payload.api_key = key;

  const btn = $("#btnSaveSettings");
  btn.disabled = true;
  btn.textContent = "儲存中…";
  const errEl = $("#sheetError");
  if (errEl) errEl.hidden = true;

  try {
    const res = await api("/api/settings", { method: "POST", body: JSON.stringify(payload) });
    if (!res.ok) throw new Error(res.error || "儲存失敗");
    S.config = res.settings;

    prefs.detail = (activeSeg("#prefDetail").detail) || "concise";
    prefs.yongshen = $("#prefYongshen").value;
    prefs.whenMode = whenMode;
    prefs.when = whenVal;
    savePrefs();
    updateDockNote();
    renderLlmState();
    closeSettings();
    toast("設定已儲存");

    if (S.pendingRead && llmConfigured()) {
      const fn = S.pendingRead;
      S.pendingRead = null;
      setTimeout(fn, 120);
    }
  } catch (e) {
    showSheetError(e.message || String(e));
  } finally {
    btn.disabled = false;
    btn.textContent = "儲存設定";
  }
}

async function clearKey() {
  if (!S.config) return;
  const btn = $("#btnClearKey");
  btn.disabled = true;
  try {
    const res = await api("/api/settings", {
      method: "POST",
      body: JSON.stringify({ clear_key: true }),
    });
    if (!res.ok) throw new Error(res.error || "清除失敗");
    S.config = res.settings;
    $("#cfgKey").value = "";
    $("#cfgKey").placeholder = "貼上 API key";
    $("#cfgKeyHint").textContent = "金鑰已清除。";
    renderLlmState();
    toast("金鑰已清除");
  } catch (e) {
    showSheetError(e.message || String(e));
  } finally {
    btn.disabled = false;
  }
}

/* ═══════════════════════════════════════════════════════════════
   占問紀錄（localStorage）
   ═══════════════════════════════════════════════════════════════ */

function readHistoryList(key) {
  try {
    const value = JSON.parse(localStorage.getItem(key) || "[]");
    return Array.isArray(value) ? value : [];
  } catch {
    return [];
  }
}

function mergeHistoryLists(lists) {
  const seen = new Set();
  const merged = [];
  for (const list of lists) {
    for (const item of list) {
      if (!item || !item.board || !item.board.hexagram) continue;
      const id = item.id || `${item.board.hexagram}-${item.at || ""}`;
      if (seen.has(id)) continue;
      seen.add(id);
      merged.push(item);
    }
  }
  const time = (item) => {
    const digits = String(item.id || "").replace(/\D/g, "");
    return digits ? Number(digits) : 0;
  };
  merged.sort((a, b) => time(b) - time(a));
  return merged.slice(0, MAX_HISTORY);
}

function migrateHistory() {
  const stable = readHistoryList(HISTORY_KEY);
  const legacy = HISTORY_LEGACY_KEYS.flatMap((key) => readHistoryList(key));
  if (!stable.length && legacy.length) {
    try {
      if (!localStorage.getItem(HISTORY_BACKUP_KEY)) {
        const raw = localStorage.getItem(HISTORY_LEGACY_KEYS[0]);
        if (raw) localStorage.setItem(HISTORY_BACKUP_KEY, raw);
      }
    } catch {
      /* 備份失敗不影響主流程 */
    }
  }
  const merged = mergeHistoryLists([stable, legacy]);
  if (merged.length) {
    S.history = merged;
    saveHistory();
  } else {
    S.history = [];
  }
}

function loadHistory() {
  migrateHistory();
  S.history = S.history.filter((h) => h && h.board && h.board.hexagram);
  renderHistory();
}

function saveHistory() {
  const payload = JSON.stringify(S.history.slice(0, MAX_HISTORY));
  try {
    localStorage.setItem(HISTORY_KEY, payload);
  } catch (e) {
    console.warn("無法寫入本機紀錄", e);
  }
  // 同步鏡像到舊 key：舊版前端仍可讀到最新紀錄，刪除也不會被舊資料復活。
  try {
    localStorage.setItem(HISTORY_LEGACY_KEYS[0], payload);
  } catch {
    /* 鏡像失敗不影響固定 key */
  }
}

function addHistory(entry) {
  S.history = [entry, ...S.history.filter((h) => h.id !== entry.id)].slice(0, MAX_HISTORY);
  saveHistory();
  S.activeHistoryId = entry.id;
  renderHistory();
}

function renderHistory() {
  const ul = $("#history");
  if (!ul) return;
  const empty = $("#historyEmpty");
  if (empty) empty.hidden = S.history.length > 0;
  const count = $("#historyCount");
  if (count) count.textContent = S.history.length ? String(S.history.length) : "";

  ul.innerHTML = S.history.map((h) => {
    const b = h.board || {};
    const label = `${b.hexagram || ""}${b.changed_hexagram && b.changed_hexagram !== b.hexagram ? " → " + b.changed_hexagram : ""}`;
    return `<li>
      <button class="history-btn ${h.id === S.activeHistoryId ? "is-on" : ""}"
        data-id="${esc(h.id)}" type="button">
        <span class="history-title">${esc(h.question || "（未命名占問）")}</span>
        <span class="history-meta">${esc(label)}<i>·</i>${esc(relTime(h.at))}</span>
      </button>
      <button class="history-del" type="button" data-del="${esc(h.id)}"
        title="刪除這筆紀錄" aria-label="刪除這筆占問紀錄">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"
          stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
          <path d="M4 7h16M10 11v6M14 11v6M6.5 7l.9 13h9.2l.9-13M9 7V4.5A.5.5 0 0 1 9.5 4h5a.5.5 0 0 1 .5.5V7"/>
        </svg>
      </button>
    </li>`;
  }).join("");

  $$(".history-btn", ul).forEach((btn) => {
    btn.addEventListener("click", () => {
      const item = S.history.find((h) => h.id === btn.dataset.id);
      if (item) restoreHistory(item);
    });
  });
  $$(".history-del", ul).forEach((btn) => {
    btn.addEventListener("click", (e) => {
      e.stopPropagation();
      deleteHistory(btn.dataset.del);
    });
  });
}

function deleteHistory(id) {
  const item = S.history.find((h) => h.id === id);
  if (!item) return;
  const wasActive = S.activeHistoryId === id;
  S.history = S.history.filter((h) => h.id !== id);
  saveHistory();
  if (wasActive) {
    resetChat();
  } else {
    renderHistory();
  }
  toast("已刪除占問紀錄");
}

function restoreHistory(item) {
  if (S.busy) {
    toast("解讀進行中，請稍候");
    return;
  }
  S.epoch++;
  S.board = item.board;
  S.question = item.question;
  S.answer = (item.meta && item.meta.answer) || item.answer || "";
  S.activeHistoryId = item.id;
  S.boardEl = null;

  $("#empty").hidden = true;
  $("#thread").hidden = false;
  showReadStage();
  $("#thread").innerHTML = "";
  showSeo(false);
  $("#thread").appendChild(userRow(item.question, castStamp(item.board)));

  const card = document.createElement("article");
  card.className = "board-card";
  card.innerHTML = renderBoard(item.board, item.meta || {});
  S.boardEl = card;
  $("#thread").appendChild(card);

  if (S.answer) {
    const article = document.createElement("article");
    article.className = "answer";
    article.innerHTML = `
      <div class="answer-head">
        <span class="answer-seal">斷</span>
        <span class="answer-label">解卦</span>
        <span class="answer-model">${esc((item.meta && item.meta.provider_label) || "已存解讀")}</span>
      </div>
      <div class="answer-body">${renderMd(S.answer)}</div>`;
    $("#thread").appendChild(article);
    bindTerms(article);
  }

  $("#prompt").placeholder = "針對此卦追問…";
  $("#prompt").value = "";
  autosize();
  updateHeader();
  renderHistory();
  closeNav();
  scrollBottom(true);
  setBusyUI(false);
}

/* 保存解卦結果到紀錄 */
function persistAnswer() {
  if (!S.activeHistoryId || !S.answer) return;
  const item = S.history.find((h) => h.id === S.activeHistoryId);
  if (!item) return;
  item.answer = S.answer;
  item.meta = item.meta || {};
  item.meta.answer = S.answer;
  item.meta.provider = S.config ? S.config.provider_label : "";
  item.meta.provider_label = S.config ? S.config.provider_label : "";
  saveHistory();
  const copy = $("#btnCopy");
  if (copy) copy.hidden = false;
}

/* ═══════════════════════════════════════════════════════════════
   新局、複製、側欄
   ═══════════════════════════════════════════════════════════════ */

function resetChat() {
  S.epoch++;
  S.board = null;
  S.boardEl = null;
  S.question = "";
  S.answer = "";
  S.activeHistoryId = null;
  S.pendingRead = null;
  S.busy = false;

  const thread = $("#thread");
  thread.innerHTML = "";
  thread.hidden = true;
  $("#empty").hidden = false;
  showAskStage();
  $("#prompt").value = "";
  $("#prompt").placeholder = "寫下所問何事…";
  resetCastDraft();
  autosize();
  updateHeader();
  renderHistory();
  setBusyUI(false);
  $("#dockWarn").hidden = true;
  closeNav();
  const vp = $("#viewport");
  if (vp) vp.scrollTop = 0;
  $("#prompt").focus();
}

async function copyAnswer() {
  if (!S.answer) return;
  try {
    if (typeof navigator !== "undefined" && navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(S.answer);
    } else {
      const ta = document.createElement("textarea");
      ta.value = S.answer;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      document.execCommand("copy");
      if (ta.remove) ta.remove();
    }
    toast("已複製解卦內容");
  } catch {
    toast("複製失敗，請手動選取");
  }
}

function openNav() {
  document.body.classList.add("nav-open");
  const scrim = $("#navScrim");
  if (scrim) scrim.hidden = false;
}

function closeNav() {
  document.body.classList.remove("nav-open");
  const scrim = $("#navScrim");
  if (scrim) scrim.hidden = true;
}

/* ───────────── 啟動 ───────────── */

boot();
