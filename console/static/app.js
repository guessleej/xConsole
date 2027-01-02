/* xConsole 主控台前端。
   規範：console-ui-architecture（頂部雙列、每頁同一副骨架、含輸入欄位的彈窗禁止點背景關閉、
   Enter 要擋中文輸入法）＋ xcloud-web-style（品牌色、無色條、無 emoji、頁面不准很長）。 */

const S = {
  fleet: null,      // 最近一次彙整結果
  view: "home",     // 有哪些頁見 shell.js；另有 group:<id>、node:<id>、api:<node>:<slot> 這些子頁
  sub: null,        // 子頁
  busy: new Set(),  // 正在動作中的欄位，避免重複點
  timer: null,
  lastOk: 0,
};

const $ = (sel, root = document) => root.querySelector(sel);
const el = (tag, cls, text) => {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined) n.textContent = text;
  return n;
};
// 中國來源一律同一個紅底標籤（清單 #27）：只標示不擋，政府案不得使用
// 受群組管理的機器：外部API白名單外的服務不給選（清單 #24）
const usableProviders = (r) => (r.items || []).filter((p) => !p.blocked);

// 一個服務給人選的模型：管理者勾了哪些就列哪些，預設的那個一定在最前面
function provPicks(p) {
  const rows = p.models || [];
  const first = rows.find((m) => m.id === p.default_model) || (p.default_model ? { id: p.default_model, label: "" } : null);
  return [...(first ? [first] : []), ...rows.filter((m) => m !== first)];
}
const provName = (p, id) => `${p.name}・${(p.models || []).find((m) => m.id === id)?.label || id || ""}`;

// 欄位的稱呼：角色＋層級；沒有層級就只寫角色，不留一個懸空的「・」
const slotName = (s) => [s.role, s.tier].filter(Boolean).join("・");

function cnChip() {
  const c = el("span", "chip cn", "中國來源");
  c.title = "這顆模型或它用到的元件（例如文字編碼器）來自中國：內部測試可以用，政府案不得使用";
  return c;
}

// 模型是哪一國、哪一家做的：先比對廠商欄位，沒有再比對名稱。云碩排最前面（xVITA 等是云碩拿別家模型微調後發布的）。
// 國家查不確定的廠商不放進來，畫面照實寫「國家未標示」
const ORIGINS = [
  [/云碩|xcloud|xvita|xreadable|xgemable/i, "台灣", "云碩"],
  [/taide/i, "台灣", "國科會 TAIDE"],
  [/qwen|阿里|通義|(?<![a-z])wan(?![a-z])|z[-_ ]?image/i, "中國", "阿里巴巴"],
  [/deepseek/i, "中國", "DeepSeek"],
  [/(?<![a-z])glm|智譜|z\.ai/i, "中國", "智譜"],
  [/kimi|moonshot|月之暗面/i, "中國", "月之暗面"],
  [/minimax|海螺/i, "中國", "MiniMax"],
  [/hunyuan|騰訊|(?<![a-z])hy4/i, "中國", "騰訊"],
  [/螞蟻|inclusionai|(?<![a-z])ling-\d/i, "中國", "螞蟻集團"],
  [/ernie|百度/i, "中國", "百度"],
  [/doubao|seed-oss|seedream|seedance|字節/i, "中國", "字節跳動"],
  [/baichuan|百川/i, "中國", "百川智能"],
  [/internlm/i, "中國", "上海人工智慧實驗室"],
  [/openmoss|(?<![a-z])moss[-_ ]?(image|video|tts)/i, "中國", "OpenMOSS"],
  [/gemma|google|gemini/i, "美國", "Google"],
  [/llama|muse-glimmer|(?<![a-z])meta(?![a-z])/i, "美國", "Meta"],
  [/gpt-oss|openai|(?<![a-z])gpt-\d/i, "美國", "OpenAI"],
  [/anthropic|claude/i, "美國", "Anthropic"],
  [/nemotron|nvidia/i, "美國", "NVIDIA"],
  [/granite|(?<![a-z])ibm(?![a-z])/i, "美國", "IBM"],
  [/(?<![a-z])phi-?\d|microsoft/i, "美國", "Microsoft"],
  [/liquid ai|(?<![a-z])lfm\d/i, "美國", "Liquid AI"],
  [/thinking machines|inkling/i, "美國", "Thinking Machines"],
  [/allen ?ai|olmo/i, "美國", "Allen AI"],
  [/hugging ?face|smollm/i, "美國", "Hugging Face"],
  [/mistral|magistral|devstral|ministral|pixtral|codestral|nemochonk/i, "法國", "Mistral AI"],
  [/black forest|(?<![a-z])flux/i, "德國", "Black Forest Labs"],
  [/(?<![a-z])krea(?![a-z])/i, "美國", "Krea"],
  [/runway|stable[-_ ]?diffusion[-_ ]?v?1[-._ ]5/i, "美國", "Runway"],
  [/stability|stable[-_ ]?diffusion|sdxl|(?<![a-z])sd3/i, "英國", "Stability AI"],
  [/lightricks|(?<![a-z])ltx/i, "以色列", "Lightricks"],
];

function originOf(m) {
  const find = (t) => ORIGINS.find(([rx]) => rx.test(t || ""));
  // 服務名稱帶著引擎名（xc-slot1-llama.service），只在沒有模型名稱時才拿來猜，而且llama後面要接版本才算模型
  const unit = m.model || typeof m.unit !== "string" ? "" : m.unit.replace(/llama(?![-_ ]?\d)/gi, "");
  const names = [m.repo, m.title, m.name, m.model, unit, m.default_model, m.id].filter((x) => typeof x === "string").join(" ");
  const hit = find(m.vendor) || find(names);
  const country = hit ? hit[1] : m.cn_origin && !m.vendor ? "中國" : "";      // 有廠商名但查不到國家：不推定是中國公司
  return { country, vendor: m.vendor || (hit ? hit[2] : ""), mixed: !!m.cn_origin && country !== "中國" };
}

const originMain = (o) => o.country && o.vendor ? `${o.country}・${o.vendor}` : o.vendor ? `${o.vendor}・國家未標示`
  : o.country === "中國" ? "中國來源" : o.country || "來源未標示";

// 選單文字用：「美國・Google」；混了中國元件的（例如文字編碼器）再加「・中國來源」
function originText(m) {
  const o = originOf(m);
  return originMain(o) + (o.mixed ? "・中國來源" : "");
}

function originChips(m) {
  const o = originOf(m);
  const f = document.createDocumentFragment();
  const cn = o.country === "中國";
  const main = el("span", cn ? "chip cn" : "chip", originMain(o));
  main.title = cn ? "中國來源的模型：內部測試可以用，政府案不得使用"
    : o.country ? `${o.country}的${o.vendor}開發的模型` : "查不到這顆模型是哪一國做的；用在政府案之前請先確認來源";
  f.appendChild(main);
  if (o.mixed) f.appendChild(cnChip());
  return f;
}
const fmt = (n, d = 1) => (n === null || n === undefined || Number.isNaN(n)) ? "—" : Number(n).toFixed(d);
const int = (n) => (n === null || n === undefined) ? "—" : Math.round(n).toLocaleString(uiLocale());
const tpsText = (v) => (v < 1 ? "不到 1 tok/s" : `${fmt(v, 1)} tok/s`);

// 執行頁、監測頁開著時每隔幾秒讀一次這台的即時數字；換頁、區塊被拿掉或分頁藏到背景就不讀
function liveLoop(nodeId, anchor, onData, ms = 2000) {
  const v = S.view;
  const alive = () => anchor.isConnected && S.view === v;
  const tick = async () => {
    if (!alive()) return;
    if (!document.hidden) {
      try { onData(await api(`/api/node/${nodeId}/live`)); } catch (_) { /* 這一輪讀不到，下一輪再試 */ }
    }
    if (alive()) setTimeout(tick, ms);
  };
  tick();
}

function toast(msg, kind) {
  const t = el("div", "toast" + (kind ? " " + kind : ""), msg);
  $("#toasts").appendChild(t);
  setTimeout(() => t.remove(), kind === "bad" || kind === "warn" ? 9000 : 4500);
}

async function api(path, opts = {}) {
  const res = await fetch(path, {
    method: opts.method || "GET",
    headers: { "Content-Type": "application/json" },
    body: opts.body ? JSON.stringify(opts.body) : undefined,
    credentials: "same-origin",
    signal: opts.signal,
  });
  let data = {};
  try { data = await res.json(); } catch (_) { /* 沒有 JSON 就算了 */ }
  if (res.status === 401 && !opts.noRelogin) { showLogin(); throw new Error("請先登入"); }
  if (!res.ok) { const e = new Error(data.error || `伺服器回 ${res.status}`); e.data = data; e.status = res.status; throw e; }
  if (typeof i18nData === "function") i18nData(data);
  return data;
}

/* ---------------------------------------------------------------- 客戶品牌
   賣給客戶時換單位名稱、系統名稱與 Logo。登入頁也要換，所以走不用登入的 /api/branding。
   頁尾的 Powered by xCloudinfo 寫死在 index.html，不在這裡處理、也不開放關掉。 */

function letterIcon(ch) {
  const esc = String(ch).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&apos;" }[c]));
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32"><rect width="32" height="32" rx="8" fill="#bf181f"/>` +
    `<text x="16" y="22" font-family="sans-serif" font-size="17" font-weight="bold" fill="white" text-anchor="middle">${esc}</text></svg>`;
  return "data:image/svg+xml," + encodeURIComponent(svg);
}

// 頁面原本寫的就是預設品牌。先記下來：從「有自訂」退回「沒自訂」時（例如只上傳過 Logo 又移除）要整組還原，
// 不能直接 return，否則 Logo 還掛著、標題還是客戶的
const BRAND_DEFAULT = {
  title: document.title,
  name: $("#brand-name").textContent,
  loginTitle: $("#login-title").textContent,
  loginOrg: $("#login-org").textContent,
  mark: $("#brand-mark").textContent,
  icon: document.querySelector("link[rel=icon]")?.getAttribute("href"),
};

function resetBranding() {
  document.title = BRAND_DEFAULT.title;
  $("#brand-name").textContent = BRAND_DEFAULT.name;
  $("#login-title").textContent = BRAND_DEFAULT.loginTitle;
  $("#login-org").textContent = BRAND_DEFAULT.loginOrg;
  $("#brand-mark").textContent = BRAND_DEFAULT.mark;
  $("#brand-mark").hidden = false;
  for (const id of ["#brand-logo", "#login-logo"]) {
    const img = $(id);
    img.hidden = true;
    img.removeAttribute("src");
    img.alt = "";
  }
  const icon = document.querySelector("link[rel=icon]");
  if (icon && BRAND_DEFAULT.icon) icon.setAttribute("href", BRAND_DEFAULT.icon);
}

function applyBranding(b) {
  document.documentElement.classList.remove("brand-pending");
  if (!b) return;
  S.brand = b;
  if (!b.custom) { resetBranding(); return; }
  const first = [...b.org][0] || "x";
  document.title = `${b.product}｜${b.org}`;
  $("#brand-name").textContent = b.product;
  $("#login-title").textContent = b.product;
  $("#login-org").textContent = b.org;
  $("#brand-mark").textContent = first;
  for (const id of ["#brand-logo", "#login-logo"]) {
    const img = $(id);
    if (b.logo) {
      if (img.getAttribute("src") !== b.logo.url) img.src = b.logo.url;   // 同一張不重設，避免重新載入閃一下
      img.alt = b.org;
    }
    img.hidden = !b.logo;
  }
  $("#brand-mark").hidden = !!b.logo;
  // 橫式 Logo 縮成分頁小圖示會擠成一團：用單位名稱第一個字產生
  const icon = document.querySelector("link[rel=icon]");
  if (icon) icon.href = letterIcon(first);
}

async function loadBranding() {
  try {
    const res = await fetch("/api/branding", { credentials: "same-origin" });
    applyBranding(res.ok ? await res.json() : null);
  } catch (_) {
    applyBranding(null);                  // 拿不到就維持預設，但一定要把品牌區顯示出來
  }
}

/* ---------------------------------------------------------------- 登入 */

function showLogin() {
  $("#login").hidden = false;
  $("#app").hidden = true;
  if (S.timer) { clearInterval(S.timer); S.timer = null; }
}

/* 登入失敗一定要讓人一眼看出來：紅底整塊、錯誤碼、還能再試幾次。
   以前密碼錯會被 api() 當成「登入逾時」改寫成灰色小字「請先登入」，使用者以為什麼事都沒發生。 */
function loginErrorText(ex) {
  if (!ex.status) return "連不到主控台，請確認網路，或防火牆有沒有放行這台電腦（錯誤碼 NET）";
  if (ex.status === 401) {
    const left = ex.data?.remaining;
    if (left === 0) return "帳號或密碼不對（錯誤碼 401）。登入已暫停，請 15 分鐘後再試";
    return "帳號或密碼不對（錯誤碼 401）" + (left ? `。再錯 ${left} 次會暫停登入 15 分鐘` : "");
  }
  return `${ex.message}（錯誤碼 ${ex.status}）`;
}

$("#login-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const err = $("#login-err"), btn = $(".login-submit"), pw = $("#pw");
  err.hidden = true;
  pw.removeAttribute("aria-invalid");
  btn.disabled = true;
  btn.textContent = "登入中…";
  try {
    await api("/api/login", { method: "POST", noRelogin: true, body: { username: $("#un").value.trim(), password: pw.value } });
    pw.value = "";
    start();
  } catch (ex) {
    err.textContent = loginErrorText(ex);
    err.hidden = false;
    pw.setAttribute("aria-invalid", "true");
    pw.select();
  } finally {
    btn.disabled = false;
    btn.textContent = "登入";
  }
});

/* ---------------------------------------------------------------- 即時問題回報（清單 #19）
   錯誤出現的地方就有回報鈕：回報人只寫一句話，畫面、機器、哪個數字由系統帶入；送出當下回條。 */
S.checking = new Set();
async function loadChecking() {
  try { S.checking = new Set((await api("/api/issues/checking", { noRelogin: true })).targets || []); } catch (_) { /* 沒登入時不用 */ }
}

function reportBtn(target, label) {
  const b = el("button", "linkbtn report-btn", S.checking.has(target) ? "查核中" : label);
  b.type = "button";
  if (S.checking.has(target)) b.title = "有人回報這個數字，云碩正在查核";
  b.onclick = (e) => { e.stopPropagation(); reportModal({ target, label }); };
  return b;
}

function reportModal(extra = {}, preset = "") {
  const body = el("div");
  body.appendChild(el("p", "note", extra.target ? `回報：${extra.target}` : "哪裡不對？寫一句話就好，畫面與機器會自動帶上。"));
  const ta = el("textarea");
  ta.maxLength = 500;
  ta.value = preset;
  ta.placeholder = "例：這台明明還有 20 GiB，這裡卻寫 2 GiB";
  body.appendChild(ta);
  const blk = el("input");
  blk.type = "checkbox";
  const bl = el("label", "grp-checks");
  bl.append(blk, document.createTextNode("現在完全不能用（列為緊急）"));
  body.appendChild(bl);
  const files = el("input");
  files.type = "file";
  files.multiple = true;
  files.accept = "image/*,audio/*,video/*";
  const fl = el("label", "field wide", "附截圖、錄音或錄影（選填，最多 5 個）");
  fl.appendChild(files);
  body.appendChild(fl);
  const auto = [`畫面 ${S.view}`, S.node ? `機器 ${S.node}` : "", extra.target ? `對象 ${extra.target}` : ""].filter(Boolean).join("、");
  body.appendChild(el("p", "small muted", `會一起送：${auto}`));
  modal({ title: "回報問題", bodyNode: body, hasInput: true, confirmText: "送出", onConfirm: async () => {
    const text = ta.value.trim();
    if (!text) { toast("寫一句話說明哪裡不對", "bad"); reportModal(extra, ""); return; }
    let r;
    try {
      r = await api("/api/issues", { method: "POST", body: { text, blocking: blk.checked, page: S.view, target: extra.target || "",
        context: { 畫面: S.view, 機器: S.node || "", 對象: extra.target || "" } } });
    } catch (ex) { toast(ex.message, "bad"); reportModal(extra, text); return; }
    const bad = [];
    for (const f of [...files.files].slice(0, 5)) {
      const res = await fetch(`/api/issues/${r.id}/attach`, { method: "POST", credentials: "same-origin", body: f,
        headers: { "Content-Type": "application/octet-stream", "X-XConsole-Upload": "1", "X-Filename": encodeURIComponent(f.name) } });
      if (!res.ok) bad.push(`${f.name}：${((await res.json().catch(() => ({}))).error) || res.status}`);
    }
    const d = el("div");
    d.appendChild(el("p", "note", `工單 #${r.id}・${r.level}${r.senior ? "（主管帳號，自動列緊急）" : ""}`));
    d.appendChild(el("p", null, r.level === "緊急" ? `已立刻通知云碩；${taipei(r.reply_due)} 前會有人回覆，預計 ${taipei(r.due)} 處理完。`
      : `預計 ${taipei(r.due)} 前處理完。處理進度可以到「我的帳號」看。`));
    if (bad.length) d.appendChild(el("p", "note bad", `有附件沒收到：${bad.join("；")}`));
    modal({ title: "已收到回報", bodyNode: d, confirmText: "好" });
  } });
}

$("#report").addEventListener("click", () => reportModal());

$("#logout").addEventListener("click", async () => {
  try { await api("/api/logout", { method: "POST" }); } catch (_) { /* 失敗也要回登入頁 */ }
  showLogin();
});

/* ---------------------------------------------------------------- 彈窗 */

function modal({ title, bodyNode, confirmText, danger, onConfirm, hasInput }) {
  const host = $("#modal-host");
  const overlay = el("div", "overlay");
  const box = el("div", "modal");
  box.appendChild(el("h3", null, title));
  if (bodyNode) box.appendChild(bodyNode);
  const actions = el("div", "actions");
  const cancel = el("button", "btn", "取消");
  cancel.onclick = () => overlay.remove();
  actions.appendChild(cancel);
  if (confirmText) {
    const ok = el("button", "btn " + (danger ? "danger" : "primary"), confirmText);
    ok.onclick = async () => { overlay.remove(); await onConfirm?.(); };
    actions.appendChild(ok);
  }
  box.appendChild(actions);
  overlay.appendChild(box);
  // 含輸入欄位的彈窗一律不掛背景點擊關閉（全域鐵則：填到一半點到背景整張表單會蒸發）
  if (!hasInput) overlay.addEventListener("click", (e) => { if (e.target === overlay) overlay.remove(); });
  const esc = (e) => { if (e.key === "Escape") { overlay.remove(); document.removeEventListener("keydown", esc); } };
  document.addEventListener("keydown", esc);
  host.appendChild(overlay);
  return overlay;
}

/* 輸入框的 Enter 要擋中文輸入法組字（注音選字的 Enter 不能當送出） */
function imeGuard(input, onEnter, opts = {}) {
  let composing = false;
  input.addEventListener("compositionstart", () => { composing = true; });
  input.addEventListener("compositionend", () => { composing = false; });
  input.addEventListener("keydown", (e) => {
    if (e.key !== "Enter") return;
    if (composing || e.isComposing || e.keyCode === 229) return;
    if (opts.shiftNewline && e.shiftKey) return;         // 對話框：Shift+Enter 換行
    e.preventDefault();
    onEnter();
  });
}

/* ---------------------------------------------------------------- 捲動漸入 */

/* ---------------------------------------------------------------- 導覽 */

function groups() {
  const g = new Map();
  (S.fleet?.nodes || []).forEach((n) => {
    if (!g.has(n.group)) g.set(n.group, []);
    g.get(n.group).push(n);
  });
  return g;
}

const myRole = () => S.me?.role || "admin";
const isAdmin = () => myRole() === "admin";
// 受管的系統代理（學校或公司統一裝的）：這台只能看狀態、對話，換模型與設定由那邊的主控台管，代理也會拒絕
const managedNode = () => !!(S.fleet?.nodes || []).find((n) => n.id === S.node)?.managed;
const MANAGED_NOTE = "這台由學校或公司統一管理：在這裡可以看狀態、對話、看已安裝的模型；換模型、改設定請洽管理者。";
const canOperate = () => (isAdmin() || myRole() === "operator") && !managedNode();

function go(view) {
  if (view === "overview") view = "home";
  if (view === "lib") view = "models";
  if (view === "logs") { S.settingsTab = "logs"; view = "settings"; }
  if (view === "assist") view = "chat";
  if (view.startsWith("lib:")) { setNode(view.slice(4)); view = "models"; }
  if (view.startsWith("node:")) { setNode(view.slice(5)); S.lastNode = view.slice(5); }
  if (view.startsWith("api:")) setNode(view.split(":")[1]);
  S.view = view;
  render();
  pushHash();
  window.scrollTo({ top: 0, behavior: "instant" });
  // 進場動畫只在使用者自己切頁時播一次，自動更新不會再播
  const main = $("#main");
  main.classList.add("ui-enter");
  clearTimeout(S.enterTimer);
  S.enterTimer = setTimeout(() => main.classList.remove("ui-enter"), 900);
}

/* ---------------------------------------------------------------- 共用片段 */

function poolBar(pool, slots, kind) {
  /* 一條堆疊長條：各模型佔多少 ＋ 剩餘 ＋ 底線位置。 */
  const total = pool.total_gib || 1;
  const wrap = el("div", "pool");
  const head = el("div", "pool-head");
  head.appendChild(el("span", "name", kind));
  const right = el("span", "mono small");
  right.textContent = `已用 ${fmt(pool.used_gib)} / ${fmt(total)} GiB　剩 ${fmt(pool.free_gib)}`;
  head.appendChild(right);
  wrap.appendChild(head);

  const bar = el("div", "bar");
  const colors = ["#bf181f", "#0891b2", "#7c3aed", "#d97706", "#2e7d32", "#db2777"];
  let used = 0;
  const legend = [];
  // RSS 會把共用頁重複算，可能超過池子實際用量；歸帳總和夾在 pool.used_gib 以內，
  // 否則長條會畫出比「已用」還長的彩色段。
  const cap = pool.used_gib || 0;
  slots.forEach((s, i) => {
    let v = kind === "系統記憶體" ? s.ram_gib : s.vram_gib;
    if (!v || !s.busy) return;
    v = Math.min(v, Math.max(0, cap - used));
    if (v <= 0.05) return;
    used += v;
    const seg = el("div", "seg");
    seg.style.width = (v / total * 100) + "%";
    seg.style.background = colors[i % colors.length];
    seg.title = `${s.role}：${fmt(v)} GiB`;
    bar.appendChild(seg);
    legend.push([colors[i % colors.length], `${s.role} ${fmt(v)}`]);
  });
  const other = Math.max(0, (pool.used_gib || 0) - used);
  if (other > 0.2) {
    const seg = el("div", "seg");
    seg.style.width = (other / total * 100) + "%";
    seg.style.background = "rgba(130,145,158,.5)";
    seg.title = `其他（系統與未歸帳）：${fmt(other)} GiB`;
    bar.appendChild(seg);
    legend.push(["rgba(130,145,158,.5)", `其他 ${fmt(other)}`]);
  }
  if (pool.floor_gib) {
    const f = el("div", "floor");
    f.style.left = ((total - pool.floor_gib) / total * 100) + "%";
    f.title = `底線：再往右就低於 ${pool.floor_gib} GiB，不准再載`;
    bar.appendChild(f);
  }
  wrap.appendChild(bar);

  const lg = el("div", "bar-legend");
  legend.forEach(([c, t]) => {
    const s = el("span");
    const i = el("i");
    i.style.background = c;
    s.appendChild(i);
    s.appendChild(document.createTextNode(t));
    lg.appendChild(s);
  });
  if (pool.floor_gib) {
    const s = el("span", null);
    const i = el("i");
    i.style.background = "var(--bad)";
    s.appendChild(i);
    s.appendChild(document.createTextNode(`底線 ${pool.floor_gib} GiB`));
    lg.appendChild(s);
  }
  wrap.appendChild(lg);
  return wrap;
}

function kvRow(k, v) {
  const r = el("div", "kv");
  r.appendChild(el("span", "k", k));
  r.appendChild(el("span", "v", v));
  return r;
}

/* ---------------------------------------------------------------- 欄位卡 */

// 代理每 5 分鐘真的請模型生 1 個 token；連續兩次回錯誤才標壞。常見是 GPU 重置後引擎的運算環境死了，重啟就好
function genBrokenText(g) {
  const at = g.at ? new Date(g.at * 1000).toLocaleString(uiLocale(), { hour12: false }) : "";
  return `服務還開著、模型清單也回得來，但請它生字回錯誤（${at}）：${g.error || "沒有回答"}。通常是 GPU 重置過，按「重新啟動」多半就好了。`;
}

function slotCard(node, s, unified) {
  if (!s.unit) {
    const c = el("div", "slot empty");
    c.appendChild(el("div", "role", `${slotName(s)}`));
    const b = el("button", "btn sm", "放入");
    // 空欄位直接從模型庫挑一顆 GGUF 放進來（自動配埠、啟動）
    b.onclick = () => openSwap(node, s);
    const g = el("button", "btn sm", "設定");
    g.onclick = () => openSlotEditor(node, s);
    const acts = el("div", "slot-actions");
    acts.append(b, g);
    c.appendChild(acts);
    return c;
  }

  const c = el("div", "slot");
  const top = el("div", "slot-top");
  const broken = s.gen?.ok === false;      // 模型清單回得來，但實際請它生字回錯誤
  const dot = el("span", "dot" + (broken ? " bad" : s.state === "active" ? " on"
    : s.state === "activating" || s.state === "deactivating" ? " warn"
      : s.state === "failed" ? " bad" : ""));
  top.appendChild(dot);
  top.appendChild(el("span", "role", `${slotName(s)}`));
  top.appendChild(el("span", "spacer"));
  top.appendChild(el("span", "tier", broken ? "生不出字" : s.state_label));
  c.appendChild(top);
  if (broken) c.appendChild(el("p", "note bad", genBrokenText(s.gen)));

  c.appendChild(el("div", "model", s.model || s.unit));
  if (s.quant) c.appendChild(el("div", "quant", s.quant));

  const chips = el("div", "chips");
  if (s.unit) chips.appendChild(originChips(s));
  (s.caps || []).forEach((cap) => chips.appendChild(el("span", "chip", cap)));
  if (s.port) chips.appendChild(el("span", "chip brand", ":" + s.port));
  if (s.gpu_ids?.length) chips.appendChild(el("span", "chip", "卡 " + s.gpu_ids.join("、")));
  if (s.critical) chips.appendChild(el("span", "chip brand", "關鍵服務"));
  c.appendChild(chips);

  if (s.config?.max_context) {
    c.appendChild(kvRow("上下文", int(s.config.max_context) + (s.config.parallel > 1 ? ` ×${s.config.parallel}` : "")));
  }
  if (s.busy) {
    // 統一記憶體機沒有獨立顯存，列一行「顯存 0.0」只會誤導
    if (!unified) c.appendChild(kvRow("顯示記憶體" + (s.vram_exact ? "" : "（整機）"), fmt(s.vram_gib) + " GiB"));
    c.appendChild(kvRow(unified ? "記憶體" : "系統記憶體", fmt(s.ram_gib) + " GiB"));
  }
  const m = s.measure;
  if (m) {
    c.appendChild(kvRow("匯入 tok/s", `${fmt(m.prefill_min, 0)}～${fmt(m.prefill_max, 0)}`));
    c.appendChild(kvRow("生成 tok/s", `${fmt(m.decode_min, 0)}～${fmt(m.decode_max, 0)}`));
    c.appendChild(kvRow("量過最長提示", int(m.longest_prompt)));
  }

  const acts = el("div", "slot-actions");
  const mk = (label, action, cls) => {
    const b = el("button", "btn sm" + (cls ? " " + cls : ""), label);
    b.disabled = S.busy.has(node.id + "/" + s.id);
    b.onclick = () => doAction(node, s, action);
    return b;
  };
  if (s.state === "active" || s.state === "activating") {
    acts.appendChild(mk("重啟", "restart"));
    acts.appendChild(mk("停止", "stop", "danger"));
  } else {
    acts.appendChild(mk("啟動", "start", "primary"));
  }
  if (isLlm(s)) {
    const sw = el("button", "btn sm", "換模型");
    sw.onclick = () => openSwap(node, s);
    acts.appendChild(sw);
  }
  if ((s.kind === "llama" || s.kind in SIDE) && s.unit) {
    const rb = el("button", "btn sm", "執行設定");
    rb.title = "上下文長度、思考模式、區網存取；看預估速度與載入時間";
    rb.onclick = () => { if (s.kind === "llama") { openRunSettings(node, s); return; } setNode(node.id); S.runSlot = s.id; S.runEng = s.kind; go("run"); };
    acts.appendChild(rb);
  }
  if (isApiSlot(s)) {
    const ab = el("button", "btn sm", "API");
    ab.title = "網址、模型名稱、上下文、各工具設定範例與實測";
    ab.onclick = () => go(`api:${node.id}:${s.id}`);
    acts.appendChild(ab);
  }
  const lg = el("button", "btn sm", "記錄");
  lg.onclick = () => { S.sub = { node: node.id, slot: s.id }; go("logs"); };
  acts.appendChild(lg);
  const cfg = el("button", "btn sm", "設定");
  cfg.onclick = () => openSlotEditor(node, s);
  acts.appendChild(cfg);
  c.appendChild(acts);
  return c;
}

/* 換模型：Strata 家族與 GGUF（llama.cpp）一起列。跨引擎時同一個埠換人接手，IDE 網址不用改；
   失敗會整組換回原本那顆。空欄位也走這裡（「放入模型」）。 */
async function openSwap(node, s, pre) {
  const empty = !s.unit;
  const body = el("div");
  body.appendChild(el("p", "small muted", "讀取這台裝了哪些模型…"));
  const ov = modal({ title: `${slotName(s)} ${empty ? "放入模型" : "換模型"}`, bodyNode: body, hasInput: true });
  ov.querySelector(".modal").classList.add("wide");

  let cat;
  try {
    cat = await api(`/api/node/${node.id}/catalog/${s.id}`);
  } catch (ex) {
    body.textContent = "";
    body.appendChild(el("p", "note bad", "讀不到模型清單：" + ex.message));
    return;
  }
  body.textContent = "";

  let chosen = null;
  const ctxRow = el("div", "form-row");
  ctxRow.hidden = true;
  const sizable = (engine) => engine === "llama" || engine in SIDE;
  const ctxIn = el("input");
  ctxIn.type = "number";
  const ctxHint = el("div", "assume");
  const ctxWrap = el("div");
  ctxWrap.appendChild(el("label", null, "上下文長度（token）"));
  ctxWrap.appendChild(ctxIn);
  ctxWrap.appendChild(ctxHint);
  ctxRow.appendChild(ctxWrap);

  /* 多卡（獨立顯存、兩張以上）才出現：這顆模型用哪幾張卡。預設帶建議——單張放得下就綁最空的那張，
     少了跨卡傳輸，其他卡還能跑別的模型；放不下才用最少張數一起扛。沒勾任何一張＝全部卡都用。 */
  const cards = node.state?.pools?.gpus || [];
  const multi = node.state?.pools?.memory_model === "discrete" && cards.length > 1 && node.state.pools.bindable !== false;
  const gpuRow = el("div");
  gpuRow.hidden = true;
  const gpuHint = el("div", "assume");
  const boxes = [];
  const selfIds = (s.gpu_ids || []).map(String);
  const selCards = cards.filter((c) => !selfIds.length || selfIds.includes(String(c.id)));
  const selTot = selCards.reduce((a, c) => a + c.total_gib, 0) || 1;
  const mine = s.busy ? (s.vram_gib || 0) : 0;
  // 換的時候這個欄位會先釋放：它現在佔的量攤回它現在用的卡
  const avail = (c) => c.free_gib + (selCards.includes(c) ? mine * c.total_gib / selTot : 0);
  const vfloor = node.state?.pools?.floors?.vram || 0;
  let curNeed = 0;
  let touched = selfIds.length > 0;            // 已經綁過卡的欄位維持原本的選擇，不自動改
  const recommend = (need) => {
    const by = [...cards].sort((a, b) => avail(b) - avail(a));
    for (let k = 1; k <= by.length; k++) {
      const pick = by.slice(0, k);
      const tot = pick.reduce((a, c) => a + c.total_gib, 0);
      // 跟代理的准入同一條公式：需求與底線都照卡的大小分到每張卡（不一致的話，畫面說放不下、按下去卻放行）
      if (pick.every((c) => avail(c) - need * c.total_gib / tot >= vfloor * c.total_gib / tot)) return pick.map((c) => String(c.id));
    }
    return null;
  };
  const updGpu = () => {
    if (!multi) return;
    const rec = recommend(curNeed);
    if (!touched) boxes.forEach((b) => { b.checked = rec ? rec.includes(b.value) : true; });
    const picked = boxes.filter((b) => b.checked).map((b) => b.value);
    gpuHint.textContent = (!rec ? `每種組合都放不下約 ${fmt(curNeed)} GiB，套用時會被准入擋下。`
      : rec.length === 1 ? `建議只用卡 ${rec[0]}：單張放得下，少了跨卡傳輸，其他卡可以跑別的模型。`
        : `建議用卡 ${rec.join("、")} 一起扛：要約 ${fmt(curNeed)} GiB，${rec.length - 1} 張放不下。`)
      + (picked.length ? "" : "　沒勾任何一張＝全部卡都用。");
  };
  if (multi) {
    gpuRow.appendChild(el("label", "field", "用哪幾張卡"));
    const g = el("div", "gpu-pick");
    cards.forEach((c) => {
      const l = el("label", "gpu-opt");
      const cb = el("input");
      cb.type = "checkbox";
      cb.value = String(c.id);
      cb.checked = selfIds.includes(cb.value);
      cb.onchange = (_e) => { touched = true; updGpu(); };
      l.appendChild(cb);
      l.appendChild(document.createTextNode(` 卡 ${c.id}　可用 ${fmt(avail(c))} / ${fmt(c.total_gib)} GiB`));
      g.appendChild(l);
      boxes.push(cb);
    });
    gpuRow.appendChild(g);
    gpuRow.appendChild(gpuHint);
  }

  const row = (m, engine) => {
    const r = el("label", "pick");
    const radio = el("input");
    radio.type = "radio";
    radio.name = "model";
    radio.dataset.id = m.id || "";
    // llama.cpp 的現役模型可以再選一次：用來改上下文或改綁卡
    const blocked = (m.current && !sizable(engine)) || (engine === "strata" ? !m.has_tokenizer || !m.ready : false);
    radio.disabled = blocked;
    radio.onchange = (_e) => {
      chosen = { ...m, engine };
      okBtn.disabled = false;
      ctxRow.hidden = !sizable(engine);
      gpuRow.hidden = !(multi && engine === "llama");
      if (engine === "llama") {
        ctxIn.value = m.ctx_default;
        const par = m.parallel || 1;   // 滑動視窗每條序列各留一個視窗，所以兩部分都乘並行數
        const kvAt = (c) => ((m.kv_full_bpt || 0) * c + (m.kv_swa_bpt || 0) * Math.min(c, m.swa_window || c)) * par / 1073741824;
        const upd = () => {
          const c = Number(ctxIn.value) || m.ctx_default;
          curNeed = (m.est_vram_gib || 0) + kvAt(c);
          updGpu();
          ctxHint.textContent = `這顆最多 ${int(m.ctx_train)}；上下文 ${int(c)} 時 KV 約 ${fmt(kvAt(c))} GiB，`
            + `加權重共約 ${fmt(m.est_vram_gib + kvAt(c))} GiB。套用前還會再做一次記憶體試算。`;
        };
        ctxIn.oninput = upd;
        upd();
      } else if (engine in SIDE) {
        const best = sideBest(m);
        ctxIn.value = Math.min(best || 32768, 32768);
        ctxIn.oninput = null;
        ctxHint.textContent = best ? `這顆最多 ${int(m.ctx_train)}；整張卡都給它時，這台最長約 ${int(best)}。套用前還會再做一次記憶體試算。`
          : "這台的記憶體放不下這顆，套用時會被擋下來。";
      }
    };
    r.appendChild(radio);
    const t = el("div", "pick-main");
    t.appendChild(el("div", "model", `${m.name}${m.quant ? " " + m.quant : ""}`));
    const meta = engine === "llama"
      ? `${m.size_gib} GiB${m.shards > 1 ? `・${m.shards} 個分片` : ""}・${m.arch}・最長 ${int(m.ctx_train)}・預估約 ${fmt(m.est_vram_gib + m.est_kv_gib)} GiB`
      : engine in SIDE ? `${m.size_gib} GiB・最長 ${int(m.ctx_train)}`
      : `${m.size_gib} GiB・${m.shards} 個分片`;
    t.appendChild(el("div", "small muted", meta + (m.current ? (engine === "llama" ? "・目前使用中（可改上下文或用哪幾張卡）" : engine in SIDE ? "・目前使用中（可改上下文）" : "・目前使用中") : "")));
    r.appendChild(t);
    const chips = el("div", "chips");
    if (sizable(engine) && m.vision) chips.appendChild(el("span", "chip", "看圖"));
    chips.appendChild(originChips(m));
    if (engine === "llama" && m.fits_total === false) chips.appendChild(el("span", "chip bad", "這台放不下"));
    if (engine === "llama" && m.auto_cpu_moe) chips.appendChild(el("span", "chip warn", `自動分層：${m.auto_cpu_moe} 層專家放系統記憶體`));
    if (engine === "strata" && !m.has_tokenizer) chips.appendChild(el("span", "chip", "缺 tokenizer"));
    r.appendChild(chips);
    return r;
  };

  const sec = (title, why, items, engine) => {
    body.appendChild(el("h4", "pick-h", title));
    body.appendChild(el("p", "small muted", why));
    const list = el("div", "pick-list");
    items.forEach((m) => list.appendChild(row(m, engine)));
    if (!items.length) list.appendChild(el("p", "small muted", "沒有。"));
    body.appendChild(list);
  };

  if (!empty && cat.models?.length) {
    sec("Strata 引擎", "把大型模型拆開放在顯示卡與系統記憶體，長上下文最省記憶體。", cat.models, "strata");
  }
  if (cat.can_llama) {
    sec("llama.cpp 引擎（GGUF）", `其他模型都走這裡（Gemma、gpt-oss、Llama…）。存放區：${cat.gguf_root}`, cat.gguf || [], "llama");
    if (cat.basalt?.length) {
      sec("Basalt 引擎（NVIDIA RTX 50、DGX Spark）", "只跑 .basalt 檔，在新一代 NVIDIA 顯示卡上速度最快。",
        cat.basalt.map((m) => ({ ...m, current: m.in_use === s.id })), "basalt");
      if (!cat.basalt_engine) body.appendChild(el("p", "note bad", "這台還沒安裝 Basalt 引擎，請先到「推理引擎」安裝。"));
    }
    // 沒裝Magnitude的機器不列：它用的是上面同一批GGUF，列兩次會看不懂
    const more = sideModels(cat);
    const mine = (m, k) => ({ ...m, current: s.kind === k && m.in_use === s.id });
    if (cat.mlx_engine && more.mlx.length) sec("MLX 引擎（蘋果晶片的Mac）", "MLX格式的模型。", more.mlx.map((m) => mine(m, "mlx")), "mlx");
    if (cat.magnitude_engine && more.magnitude.length) sec("Magnitude 引擎（實驗性質）", "跟上面同一批GGUF模型檔，換這個引擎來跑。", more.magnitude.map((m) => mine(m, "magnitude")), "magnitude");
    if (!cat.llama_server) body.appendChild(el("p", "note bad", "這台找不到 llama-server，GGUF 模型還不能啟動。請先編好 llama.cpp，或在登錄檔 machine.llama_server 指定路徑。"));
  }
  [...(cat.orphans || []), ...(cat.gguf_problems || [])].forEach((o) => body.appendChild(el("p", "note warn", `${o.name}：${o.missing}`)));
  body.appendChild(ctxRow);
  body.appendChild(gpuRow);

  const lib = el("button", "btn sm", "到模型庫下載或管理模型");
  lib.onclick = () => { ov.remove(); go(`lib:${node.id}`); };
  const libRow = el("div", "slot-actions");
  libRow.appendChild(lib);
  if (isAdmin() && (s.kind !== "strata" || s.strata_managed)) {
    const ins = el("button", "btn sm", s.kind === "strata" ? "重裝 Strata 或換大小" : "安裝 Strata 到這個欄位");
    ins.onclick = () => { ov.remove(); openStrataInstall(node.id, () => go(`run:${node.id}`), { slot: s.id }); };
    libRow.appendChild(ins);
  }
  body.appendChild(libRow);
  body.appendChild(el("p", "small muted",
    (empty ? "會替這個欄位配一個沒人用的埠並啟動。" : "套用時會先備份設定、做記憶體試算，再重啟；換到另一個引擎時，舊引擎會停掉並取消開機自啟，新引擎接手同一個埠，IDE 的網址不用改。")
    + "模型要重新載入，大約一到數分鐘；載入失敗會自動換回原本的設定。"));

  const actions = ov.querySelector(".actions");
  const okBtn = el("button", "btn primary", empty ? "放入並啟動" : "套用並重啟");
  okBtn.disabled = true;
  okBtn.onclick = async () => {
    const m = chosen;
    const req = m.engine === "llama"
      ? { engine: "llama", model: m.id, ctx: Number(ctxIn.value) || m.ctx_default,
        ...(multi ? { gpus: (() => { const g = boxes.filter((b) => b.checked).map((b) => b.value); return g.length && g.length < cards.length ? g : null; })() } : {}) }
      : isSide(m) ? { engine: m.engine, model: m.id, ctx: Number(ctxIn.value) || 32768 }
      : { pack: m.pack, native: m.native };
    const go2 = async (force) => {
      ov.remove();
      toast(`${empty ? "放入" : "換"} ${m.name} 中，模型要重新載入…`);
      S.busy.add(node.id + "/" + s.id);
      try {
        const r = await api(`/api/node/${node.id}/slot/${s.id}/model`, { method: "POST", body: { ...req, force } });
        toast(`已換成 ${r.model}${r.switched_engine ? `（引擎改為 ${ENGINE[r.engine]?.name || "Strata"}）` : ""}`
          + (multi && r.engine === "llama" ? (r.gpus ? `，用卡 ${r.gpus.join("、")}` : "，全部卡一起用") : ""), "ok");
        S.apiNotice = S.apiNotice || {};
        S.apiNotice[node.id + "/" + s.id] = `已換成 ${r.model}。IDE 裡的模型名稱請改成 ${r.api_model_name || "下面的模型名稱"}，`
          + "上下文與輸出上限照下面填，再按「實測一次」。";
        S.busy.delete(node.id + "/" + s.id);
        await refresh();
        go(`api:${node.id}:${s.id}`);
        showAutoKey(node.id, s.id, r);
        return;
      } catch (ex) {
        const v = ex.data?.admit;
        if (v && !force) {
          const d = el("div");
          v.reasons.forEach((x) => d.appendChild(el("p", "note bad", x)));
          if (v.kv_note) d.appendChild(el("p", "note", v.kv_note));
          d.appendChild(el("p", "small muted", "統一記憶體的機器一旦吃爆，不是服務掛掉而是整台卡死，要到現場重開。"));
          modal({ title: `擋下來了：${m.name} 放不下`, bodyNode: d, confirmText: "我知道風險，仍要套用", danger: true, onConfirm: () => go2(true) });
        } else toast((empty ? "放入失敗：" : "換模型失敗：") + ex.message, "bad");
      }
      S.busy.delete(node.id + "/" + s.id);
      await refresh();
    };
    if (s.critical && !empty) {
      const d = el("div");
      d.appendChild(el("p", "note warn", s.note || "這是標記為關鍵的服務。"));
      d.appendChild(el("p", "small muted", `換成 ${m.name} 期間這個欄位會中斷。確定要換？`));
      modal({ title: "更換關鍵服務的模型", bodyNode: d, confirmText: "確定更換", danger: true, onConfirm: () => go2(false) });
    } else go2(false);
  };
  actions.appendChild(okBtn);
  // 從模型庫按「換上」進來的：直接選好那顆（okBtn 要先建好，change 會用到它）
  const preRadio = pre && [...body.querySelectorAll("input[name=model]")].find((r) => r.dataset.id === pre && !r.disabled);
  if (preRadio) {
    preRadio.checked = true;
    preRadio.dispatchEvent(new Event("change"));
    setTimeout(() => preRadio.closest("label").scrollIntoView({ block: "nearest" }), 0);
  }
}

/* ---------------------------------------------------------------- 模型
   目前這台機器的模型：推薦模型｜已安裝｜畫圖與影片模型｜搜尋 Hugging Face｜存放區，
   右上「匯入本機 GGUF」。每顆都標等級、預估速度與三色分層條；裝好的按「執行」帶到執行頁。 */
// 模型頁上按了下載、換上、移除後原地重畫：留在原來捲到的位置，不跳回頂端（從別頁切過來才從頂端開始）
async function viewLib() {
  const main = $("#main");
  const again = main.dataset.page === "models";
  const y = window.scrollY;
  if (again) main.style.minHeight = main.offsetHeight + "px";
  try { await viewLibPage(); } finally { main.style.minHeight = ""; }
  if (S.view !== "models") return;
  main.dataset.page = "models";
  if (again) window.scrollTo(0, y);
}

async function viewLibPage() {
  const v = S.view;
  const only = curNode()?.id || null;
  if (!only) { go("home"); return; }
  const scope = S.fleet.nodes.filter((n) => n.id === only);
  const main = $("#main");
  main.textContent = "";
  const wrap = el("div", "wrap");
  main.appendChild(wrap);
  const wait = el("section", "card");
  loading(wait);
  wrap.appendChild(wait);

  const libs = await Promise.all(scope.filter((n) => n.online).map((n) =>
    api(`/api/node/${n.id}/library`).then((lib) => ({ n, lib }), (ex) => ({ n, err: ex.message }))));
  if (S.view !== v) return;
  wait.remove();
  const ok = libs.filter((x) => x.lib);
  ok.forEach(({ n, lib }) => noteLib(n, lib));
  const imp = el("button", "btn sm", "匯入本機 GGUF");
  imp.onclick = () => {
    if (!ok.length) return;
    const d = el("div", "stack");
    d.append(libUploadCard(ok, only), libManualCard(ok));
    const ov = modal({ title: "匯入本機 GGUF", bodyNode: d, hasInput: true });
    ov.querySelector(".modal").classList.add("wide");
  };
  const down = [...scope.filter((n) => !n.online).map((n) => `${n.name}：${n.error || "連不上代理"}`),
    ...libs.filter((x) => x.err).map((x) => `${x.n.name}：${x.err}`)];
  down.forEach((t) => wrap.appendChild(el("p", "note bad", t)));
  if (!ok.length) return;

  const models = ok.flatMap(({ n, lib }) => [...(lib.strata || []), ...[...(lib.basalt || []), ...sideModels(lib).mlx].map((m) => ({ ...m, plan: sidePlan(m) })), ...(lib.gguf || [])].map((m) => ({ ...m, node: n })));
  const body = el("div", "stack");
  const jobs = ok.map(({ n, lib }) => ({ n, jobs: lib.downloads || [] })).filter((x) => x.jobs.length);
  if (jobs.some((x) => x.jobs.some(jobActive))) {
    const jc = libJobsCard(jobs);
    wrap.appendChild(jc);
    watchLibJobs(v, jc, jobs);
  }
  ok.forEach((x) => { if (x.lib.store?.offline) wrap.appendChild(storeOfflineNote(x)); });
  ok.forEach(({ n, lib }) => { const f = foundDirsNote(n, lib); if (f) wrap.appendChild(f); });
  wrap.appendChild(body);

  // 換到同一份資料的另一頁時只重畫這一塊，不重新向各機要資料
  function paint() {
    if (!body.isConnected) return false;
    const tab = pageOf();
    headActs(tab === "sd" ? null : imp);
    body.textContent = "";
    if (tab === "rec") libRec(body, ok, only, v);
    else if (tab === "sd") libSd(body, ok, only, v);
    else if (tab === "installed") body.appendChild(libInstalledCard(ok, models, jobs));
    else if (tab === "hf") {
      body.appendChild(libDownloadCard(ok, only));
      // 畫圖／影片模型是好幾個檔組成的，不在這裡一個一個下載；不在推薦清單上的可以自己手動組
      const sdNote = el("p", "small muted");
      const sdBtn = el("button", "linkbtn", "手動組一顆不在清單上的畫圖／影片模型");
      sdBtn.onclick = () => openSdManual((ok.find((x) => x.n.id === only) || ok[0]).n);
      sdNote.append("已經有 GGUF 檔案就按右上「匯入本機 GGUF」。畫圖與影片模型請到「創作 › 畫圖與影片模型」一鍵下載（主體、文字編碼器、VAE 一起）。", sdBtn);
      body.appendChild(sdNote);
    } else body.append(libStoreCard(ok), ...(isAdmin() ? ok.filter(({ lib }) => lib.move).map((x) => storeMoveCard(x, ok.length > 1)) : []), ...ok.filter(({ lib }) => lib.trash).map((x) => trashCard(x, ok.length > 1)));
    return true;
  }
  S.libPaint = () => {
    if (!paint()) return false;
    // 換頁先用手上的資料畫；外接硬碟剛拔插、模型剛搬過的話，跟機器核對後再重畫一次
    const sign = (xs) => JSON.stringify(xs.map(({ lib }) => [lib.root, lib.store?.offline, (lib.gguf || []).map((m) => m.id)]));
    Promise.all(ok.map(({ n }) => api(`/api/node/${n.id}/library`).then((lib) => ({ lib })))).then((now) => {
      if (body.isConnected && sign(now) !== sign(ok) && !document.querySelector(".overlay") && !wrap.contains(document.activeElement)) viewLib();
    }, () => {});
    return true;
  };
  paint();
}

async function libRec(body, ok, only, v) {
  const pickN = only ? ok[0] : ok.find((x) => x.n.id === S.recNode) || ok[0];
  if (ok.length > 1 && !only) {
    const sel = el("div", "tabbar rec-for");
    sel.appendChild(el("span", "small muted", "推薦給："));
    ok.forEach(({ n }) => {
      const b = el("button", null, n.name);
      if (n.id === pickN.n.id) b.setAttribute("aria-current", "true");
      b.onclick = () => { S.recNode = n.id; body.textContent = ""; libRec(body, ok, only, v); };
      sel.appendChild(b);
    });
    body.appendChild(sel);
  }
  const holder = el("div", "stack");
  body.appendChild(holder);
  loading(holder);
  let rec;
  try { rec = await getRec(pickN.n.id); } catch (ex) { errNote(holder, ex.message); return; }
  if (S.view !== v || !holder.isConnected) return;
  holder.textContent = "";
  const n = S.fleet.nodes.find((x) => x.id === pickN.n.id) || pickN.n;
  holder.append(recList(n, rec, pickN.lib, { after: viewLib }));     // 硬體卡在概覽，模型頁直接是清單
}

// 開啟位置：網頁版顯示完整路徑可複製；那台有桌面時（單機版、有人登入）可以直接用檔案總管打開
function openModelFolder(n, m) {
  const sep = m.path.includes("\\") ? "\\" : "/";
  const dir = m.path.slice(0, m.path.lastIndexOf(sep)) || m.path;
  const d = el("div");
  const pre = el("pre", "code-pre mono small");
  pre.textContent = dir;
  d.appendChild(pre);
  const row = el("div", "slot-actions");
  const cp = el("button", "btn sm", "複製路徑");
  cp.onclick = () => copyText(dir);
  const op = el("button", "btn sm primary", `在 ${n.name} 上打開資料夾`);
  const note = el("p", "small muted", "「打開資料夾」會在那台的桌面跳出檔案總管；那台沒有人登入桌面時打不開，就用上面的路徑。");
  op.onclick = async () => {
    try { await api(`/api/node/${n.id}/desktop/open`, { method: "POST", body: { path: dir } }); toast("已在那台打開", "ok"); }
    catch (ex) { note.textContent = "打不開：" + ex.message; note.className = "small warn-t"; }
  };
  row.append(cp, el("span", "spacer"), op);
  d.append(row, note);
  modal({ title: `${m.name}${m.quant ? " " + m.quant : ""} 的位置`, bodyNode: d });
}

function libInstalledCard(ok, models, jobs) {
  const ic = card("已安裝的模型", `${models.length} 顆`);
  ic.id = "lib-installed";
  const binned = ok.reduce((a, { lib }) => a + (lib.trash?.count || 0), 0);
  if (binned) {
    const t = el("button", "btn sm", `資源回收筒（${binned}）`);
    t.onclick = () => goPage("store");
    ic.querySelector(".card-head").append(el("span", "spacer"), t);
  }
  const sb = el("div", "scrollbox");
  const tb = el("table", "api-table");
  const cols = ["模型", ...(ok.length > 1 ? ["機器"] : []), "大小", "這台跑起來", "架構／最長上下文", "使用中", ""];
  tb.innerHTML = "<thead><tr>" + cols.map((h) => `<th${h === "大小" ? ' class="num"' : ""}>${h}</th>`).join("") + "</tr></thead>";
  const tbody = el("tbody");
  models.forEach((m) => {
    const n = m.node;
    const tr = el("tr");
    const nm = el("td");
    nm.appendChild(el("div", null, `${m.name}${m.quant ? " " + m.quant : ""}`));
    if (m.just_imported) { nm.firstChild.append(" ", el("span", "chip brand", "剛匯入")); tr.classList.add("hl"); }
    else if (m.imported) nm.firstChild.append(" ", el("span", "chip idle", "匯入"));
    nm.firstChild.append(" ", originChips(m));
    nm.appendChild(el("div", "small muted", [ENGINE[m.engine]?.name || "Strata",
      m.external ? `其他資料夾${m.external}` : null].filter(Boolean).join("・")));
    tr.appendChild(nm);
    if (ok.length > 1) tr.appendChild(el("td", null, n.name));
    tr.appendChild(el("td", "num", `${fmt(m.size_gib)} GiB`));
    const pc = el("td");
    pc.appendChild(planCell(m.plan));
    tr.appendChild(pc);
    tr.appendChild(el("td", "small", m.engine === "llama" ? archText(m) : isSide(m) ? `${m.vision ? "看圖／" : ""}最長${int(m.ctx_train)}` : "Qwen3.8-Flash-Next"));
    const slot = (n.state?.slots || []).find((x) => x.id === m.in_use);
    tr.appendChild(el("td", "small", m.in_use ? (slot ? `${slot.role}${slot.tier ? "・" + slot.tier : ""}${slot.busy ? "・執行中" : ""}` : m.in_use) : "—"));
    const td = el("td", "row-acts");
    const sw = el("button", "btn sm primary", m.in_use ? "執行設定" : "執行");
    sw.onclick = () => runModel(n, m);
    td.appendChild(sw);
    if (m.path) {
      const loc = el("button", "btn sm", "開啟位置");
      loc.onclick = () => openModelFolder(n, m);
      td.appendChild(loc);
    }
    if ((m.engine === "llama" && !m.external) || isSide(m)) {
      const bs = isSide(m);
      const b = el("button", "btn sm danger", "刪除");
      b.disabled = !!m.in_use;
      b.title = m.in_use ? "有欄位正在用，先換成別的模型" : "";
      b.onclick = () => {
        const d = el("div");
        const days = ok.find((x) => x.n.id === n.id)?.lib.trash?.days ?? 0;
        d.appendChild(el("p", days ? "note" : "note bad", days
          ? `這顆模型（約${fmt(m.size_gib)} GiB）會先放進資源回收筒，${days}天內都能還原。這段時間還是占著硬碟空間，急著要空間就到「存放區」清空資源回收筒。`
          : `會從${n.name}的硬碟直接刪除這顆模型的檔案（約${fmt(m.size_gib)} GiB），無法復原。`));
        modal({ title: `刪除 ${m.name}${m.quant ? " " + m.quant : ""}`, bodyNode: d, confirmText: days ? "移到資源回收筒" : "永久刪除", danger: true, onConfirm: async () => {
          try { const r = await api(`/api/node/${n.id}/${bs ? m.engine : "library"}/delete`, { method: "POST", body: bs ? { model: m.id } : { id: m.id } }); toast(r.trash ? "已移到資源回收筒，可以到「存放區」還原" : `已刪除，釋出 ${r.freed_gib} GiB`, "ok"); } catch (ex) { toast(ex.message, "bad"); }
          if (S.rec) delete S.rec[n.id];
          viewLib();
        } });
      };
      td.appendChild(b);
    }
    tr.appendChild(td);
    tbody.appendChild(tr);
  });
  if (!models.length) {
    const tr = el("tr");
    const td = el("td", null, ok.some(({ lib }) => lib.store?.offline) ? "放模型的外接硬碟沒接上，接回來就會出現。" : "還沒有模型。到「推薦模型」挑一顆下載、到「搜尋 Hugging Face」找，或按右上「匯入本機 GGUF」。");
    td.colSpan = cols.length;
    tr.appendChild(td);
    tbody.appendChild(tr);
  }
  tb.appendChild(tbody);
  sb.appendChild(tb);
  ic.appendChild(sb);
  // 剛從這個瀏覽器匯入完：捲到那一列，不必自己找
  if (S.justImportedAt && Date.now() - S.justImportedAt < 60000) {
    S.justImportedAt = 0;
    requestAnimationFrame(() => tbody.querySelector("tr.hl")?.scrollIntoView({ block: "center", behavior: "smooth" }));
  }
  ok.forEach(({ n, lib }) => (lib.problems || []).forEach((x) => ic.appendChild(problemNote(n, x, render))));
  // 已結束的下載紀錄（失敗的原因）放在這裡看；進行中的在頁首另有一張即時更新的卡
  if (jobs.length && !jobs.some((x) => x.jobs.some(jobActive))) ic.appendChild(libJobsCard(jobs));
  return ic;
}

// 掃到但不能用的模型檔：說明原因；少的是Qwen4共用對照檔時給一鍵補上
function problemNote(n, x, onDone) {
  const box = el("div", "note warn");
  box.appendChild(el("p", null, `${n.name}　${x.name}：${x.missing}`));
  if (x.code === "qwen4_table" && isAdmin()) {
    const b = el("button", "btn sm", "補上對照檔");
    b.title = `這台已經有同一份就直接共用，沒有才下載（${fmt(x.size_gib)} GiB）`;
    b.onclick = async () => {
      b.disabled = true;
      let r;
      try { r = await api(`/api/node/${n.id}/library/table`, { method: "POST", body: { model: x.name } }); } catch (ex) { toast(ex.message, "bad"); b.disabled = false; return; }
      toast(r.reused ? "這台已經有同一份對照檔，補好了，可以啟動了" : `開始下載對照檔（${fmt(r.size_gib)} GiB），下載完就能啟動`, "ok");
      onDone?.();
    };
    box.appendChild(b);
  }
  return box;
}

// 已安裝清單的結構欄：架構・層數・MoE幾個專家選幾個（或稠密）・單檔或分片・看圖／最長上下文
function archText(m) {
  const parts = [m.arch];
  if (m.layers) parts.push(`${m.layers}層`);
  parts.push(m.moe ? (m.experts ? `MoE ${m.experts}專家選${m.experts_used || "?"}` : "MoE") : "稠密");
  parts.push(m.shards > 1 ? `${m.shards}個分片` : "單檔");
  if (m.vision) parts.push("看圖");
  return parts.join("・") + (m.ctx_train ? `／最長${int(m.ctx_train)}` : "");
}

function libStoreCard(ok) {
  const sc = card("存放區", ok.length > 1 ? `${ok.length} 台` : "");
  sc.id = "lib-store";
  const stb = el("table", "api-table");
  stb.innerHTML = "<thead><tr><th>機器</th><th>存放區</th><th class='num'>剩餘空間</th><th>硬碟</th><th>llama.cpp</th><th>Strata</th><th>其他引擎</th><th></th></tr></thead>";
  const sbody = el("tbody");
  ok.forEach(({ n, lib }) => {
    const tr = el("tr");
    tr.appendChild(el("td", null, n.name));
    tr.appendChild(el("td", "mono break", lib.root));
    tr.appendChild(el("td", "num", `${fmt(lib.free_gib, 0)} / ${fmt(lib.total_gib, 0)} GiB`));
    tr.appendChild(el("td", "small nowrap" + (lib.hdd ? " bad-t" : ""), lib.hdd === true ? "機械硬碟（載入慢）" : lib.hdd === false ? "固態硬碟" : "—"));
    const tdl = el("td", lib.llama_server ? "small" : "small bad-t", lib.llama_server ? "找得到" : "找不到 llama-server，GGUF 還不能啟動");
    if (!lib.llama_server) {
      const b = el("button", "btn sm primary", "一鍵安裝");
      b.onclick = () => openEngineBuild(n.id);
      tdl.append(" ", b);
    }
    tr.appendChild(tdl);
    const ready = (lib.strata || []).filter((m) => m.ready).length;
    const tds = el("td", "small", ready ? `已裝 ${ready} 顆` : "還沒裝");
    if (isAdmin()) {
      const b = el("button", "btn sm" + (ready ? "" : " primary"), ready ? "再裝一顆" : "安裝 Strata");
      b.onclick = () => openStrataInstall(n.id, () => viewLib());
      tds.append(" ", b);
    }
    tr.appendChild(tds);
    const tdb = el("td", "small");
    sideKinds(n).forEach((k) => {
      const cnt = k === "magnitude" ? 0 : (k === "mlx" ? sideModels(lib).mlx : lib.basalt || []).length;
      const b = el("button", "btn sm", ENGINE[k].name + (cnt ? `・${cnt}顆` : ""));
      b.onclick = () => openSide(n.id, k, () => viewLib());
      tdb.append(b, " ");
    });
    tr.appendChild(tdb);
    const set = el("td", "row-acts");
    const sb = el("button", "btn sm", "更改");
    sb.onclick = () => openMachineSettings(n.id);
    set.appendChild(sb);
    tr.appendChild(set);
    sbody.appendChild(tr);
  });
  stb.appendChild(sbody);
  const ssb = el("div", "scrollbox");
  ssb.appendChild(stb);
  sc.appendChild(ssb);
  sc.appendChild(el("p", "small muted", "Strata 引擎把大型模型拆開放在顯示卡與系統記憶體，按「安裝 Strata」由 xConsole 下載、設定並接上欄位；Basalt 引擎只跑 .basalt 檔，要新一代 NVIDIA 顯示卡；MLX 引擎只在蘋果晶片的 Mac 上跑；其他模型都是 GGUF，走 llama.cpp，也可以換 Magnitude 來跑。"));
  ok.forEach(({ n, lib }) => sc.appendChild(modelDirsBox(n, lib, ok.length > 1)));
  return sc;
}

// 放模型的外接硬碟拔掉了：講清楚東西沒有不見，列出上面原本有哪些
function storeOfflineNote({ n, lib }) {
  const w = el("div", "note warn"), last = lib.store.last || [];
  w.appendChild(el("b", null, `${n.name}放模型的外接硬碟沒接上`));
  w.appendChild(el("p", null, `模型沒有不見，都還在那顆硬碟上（原本的位置：${lib.store.path}）。把硬碟接回來，大約10秒內會自動認出來，換了插孔或磁碟代號也可以。`));
  if (last.length) {
    w.appendChild(el("p", "small", `上面有${last.length}顆：${last.slice(0, 6).map((m) => `${m.name}${m.quant ? " " + m.quant : ""}`).join("、")}${last.length > 6 ? "…" : ""}`));
  }
  const b = el("button", "btn sm", "硬碟不用了，改放別的位置");
  b.onclick = () => openMachineSettings(n.id);
  const row = el("div", "slot-actions");
  row.appendChild(b);
  w.appendChild(row);
  return w;
}

// 資源回收筒：刪掉的模型在這裡留幾天，可以還原，也可以先清掉把空間拿回來
function trashCard({ n, lib }, many) {
  const c = card("資源回收筒", many ? n.name : "");
  c.id = "lib-trash";
  const body = el("div");
  c.appendChild(body);
  const call = async (act, req, done) => {
    try { const r = await api(`/api/node/${n.id}/library/trash/${act}`, { method: "POST", body: req }); toast(done(r), "ok"); }
    catch (ex) { toast(ex.message, "bad"); return; }
    if (S.rec) delete S.rec[n.id];
    if (act === "restore") viewLib(); else draw();
  };
  const ask = (title, text, req) => modal({ title, bodyNode: el("p", "note bad", text), confirmText: "永久刪除", danger: true,
    onConfirm: () => call("purge", req, (r) => `已清掉，騰出${fmt(r.freed_gib)} GiB`) });
  const draw = async () => {
    let t;
    try { t = await api(`/api/node/${n.id}/library/trash`); } catch (ex) { errNote(body, ex.message); return; }
    lib.trash = { count: t.items.length, total_gib: t.total_gib, days: t.days };
    body.textContent = "";
    const top = el("div", "line-row");
    top.appendChild(el("span", "small muted", t.items.length ? `${t.items.length}筆，占用${fmt(t.total_gib)} GiB` : "是空的。刪掉的模型會先放在這裡。"));
    top.appendChild(el("span", "spacer"));
    const keep = selectInput([[0, "不保留，直接刪除"], [3, "保留3天"], [7, "保留7天"], [14, "保留14天"], [30, "保留30天"], [90, "保留90天"]], t.days);
    keep.setAttribute("aria-label", "刪掉的模型保留多久");
    keep.onchange = (e) => call("days", { days: Number(e.target.value) }, () => "已改好保留天數");
    top.appendChild(keep);
    if (t.items.length) {
      const all = el("button", "btn sm danger", "全部清空");
      all.onclick = () => ask("清空資源回收筒", `裡面的${t.items.length}筆會永久刪除，騰出約${fmt(t.total_gib)} GiB，無法復原。`, { all: true });
      top.appendChild(all);
    }
    body.appendChild(top);
    const list = el("div", "trash-list");
    t.items.forEach((x) => {
      const r = el("div", "line-row");
      r.appendChild(el("span", "mono small break", x.name));
      r.appendChild(el("span", "small muted", `${fmt(x.size_gib)} GiB・${new Date(x.until * 1000).toLocaleDateString(uiLocale())}後自動刪除`));
      r.appendChild(el("span", "spacer"));
      const back = el("button", "btn sm primary", "還原");
      back.disabled = !x.ok;
      back.onclick = () => call("restore", { id: x.id }, () => `已還原${x.name}`);
      const rm = el("button", "btn sm", "立刻刪除");
      rm.onclick = () => ask(`永久刪除${x.name}`, `會騰出約${fmt(x.size_gib)} GiB，無法復原。`, { id: x.id });
      r.append(back, rm);
      list.appendChild(r);
    });
    body.appendChild(list);
  };
  loading(body);
  draw();
  return c;
}

// 其他模型資料夾（LM Studio、自己放的 C:\models）：只讀，加進來就列在「已安裝」，檔案不搬、不複製、不刪
async function modelDirAct(n, body, okText) {
  try { await api(`/api/node/${n.id}/library/dirs`, { method: "POST", body }); toast(okText, "ok"); }
  catch (ex) { toast(ex.message, "bad"); return; }
  if (S.rec) delete S.rec[n.id];
  viewLib();
}

function modelDirsBox(n, lib, many) {
  const box = el("div", "stack");
  const h = el("div", "card-head");
  h.appendChild(el("h3", null, many ? `${n.name} 的其他模型資料夾` : "其他模型資料夾"));
  h.appendChild(el("span", "spacer"));
  const add = el("button", "btn sm", "加入資料夾");
  add.onclick = () => openFolderBrowser(n, () => { if (S.rec) delete S.rec[n.id]; viewLib(); }, { kind: "models" });
  h.appendChild(add);
  box.appendChild(h);
  box.appendChild(el("p", "small muted", "別的程式（例如LM Studio）下載的、或自己放的 GGUF 所在的資料夾。xConsole 只讀這些資料夾，不會搬動、複製或刪除裡面的檔案；往下最多找三層。"));
  const dirs = lib.model_dirs || [];
  if (!dirs.length) box.appendChild(el("p", "small muted", "還沒有加入其他資料夾。"));
  dirs.forEach((x) => {
    const r = el("div", "line-row");
    r.appendChild(el("span", "mono small", x.path));
    r.appendChild(el("span", "small " + (x.exists ? "muted" : "bad-t"), x.exists ? `${x.count} 顆模型` : "資料夾不見了（拔掉的外接碟？）"));
    r.appendChild(el("span", "spacer"));
    const rm = el("button", "btn sm", "移出清單");
    rm.title = "只是不再列出，檔案不會被刪";
    rm.onclick = () => modelDirAct(n, { remove: x.path }, "已移出清單，檔案沒有動");
    r.appendChild(rm);
    box.appendChild(r);
  });
  (lib.dir_suggestions || []).forEach((x) => {
    const r = el("div", "line-row");
    r.appendChild(el("span", "mono small", x.path));
    r.appendChild(el("span", "small muted", `找到 ${x.count} 個模型檔，共 ${fmt(x.size_gib, 0)} GiB`));
    r.appendChild(el("span", "spacer"));
    const b = el("button", "btn sm primary", "加入");
    b.onclick = () => modelDirAct(n, { add: x.path }, `已加入 ${x.path}`);
    r.appendChild(b);
    box.appendChild(r);
  });
  return box;
}

// 只給「不用再提醒」這種個人偏好用；無痕模式或封鎖儲存時讀寫會丟錯，當成沒存
function lsGet(k) { try { return localStorage.getItem(k); } catch (_) { return null; } }
function lsSet(k, v) { try { localStorage.setItem(k, v); } catch (_) { /* 存不了就下次再提醒 */ } }

// 模型庫頁首：這台已經有別的程式下載的模型 → 一鍵加進來（不要叫人重新下載一份）
function foundDirsNote(n, lib) {
  const found = (lib.dir_suggestions || []).filter((x) => !lsGet(`xc-dirhide:${n.id}:${x.path}`));
  if (!found.length) return null;
  const w = el("div", "note warn");
  const total = found.reduce((a, x) => a + x.count, 0);
  w.appendChild(el("div", null, `${n.name} 上已經有 ${total} 個模型檔：${found.map((x) => `${x.path}（${x.count} 個，${fmt(x.size_gib, 0)} GiB）`).join("、")}。`
    + "加進模型庫就能直接執行，檔案不搬、不複製，也不會被刪。"));
  const row = el("div", "slot-actions");
  const b = el("button", "btn sm primary", found.length > 1 ? "全部加入" : "加入模型庫");
  b.onclick = async () => {
    b.disabled = true;
    for (const x of found) {
      try { await api(`/api/node/${n.id}/library/dirs`, { method: "POST", body: { add: x.path } }); }
      catch (ex) { toast(`${x.path}：${ex.message}`, "bad"); }
    }
    toast("已加入，到「已安裝」看", "ok");
    if (S.rec) delete S.rec[n.id];
    S.libTab = "installed";
    viewLib();
  };
  const no = el("button", "btn sm", "不用");
  no.onclick = () => { found.forEach((x) => lsSet(`xc-dirhide:${n.id}:${x.path}`, "1")); w.remove(); };
  row.append(b, no, el("span", "small muted", "之後也可以到「模型 › 存放區」加入或移出"));
  w.appendChild(row);
  return w;
}

function libDownloadCard(ok, only) {
  const dc = card("從 Hugging Face 下載", "每台一次下載一個；大檔會分好幾條線同時下載，斷線自動重連");
  dc.id = "lib-dl";
  const form = el("div", "form-row");
  const fNode = el("select");
  ok.forEach(({ n, lib }) => {
    const o = el("option", null, `${n.name}（剩 ${fmt(lib.free_gib, 0)} GiB）`);
    o.value = n.id;
    fNode.appendChild(o);
  });
  if (only) fNode.value = only;
  const fRepo = el("input");
  fRepo.type = "text";
  fRepo.placeholder = "例：unsloth/gemma-4-E4B-it-GGUF";
  const fTok = el("input");
  fTok.type = "password";
  fTok.autocomplete = "off";
  fTok.placeholder = "需要授權的模型才填";
  if (ok.length > 1) {
    const w0 = el("div"); w0.appendChild(el("label", null, "下載到哪台")); w0.appendChild(fNode);
    form.appendChild(w0);
  }
  const w1 = el("div"); w1.appendChild(el("label", null, "模型名稱（作者/模型）")); w1.appendChild(fRepo);
  const w2 = el("div"); w2.appendChild(el("label", null, "Hugging Face 令牌（選填）")); w2.appendChild(fTok);
  w2.appendChild(el("div", "assume", "這裡填的只用這一次；要一直用就按「存起來」（加密保存在主控台，畫面看不到內容）"));
  w2.appendChild(hfTokenRow(fTok));
  form.appendChild(w1);
  form.appendChild(w2);
  // 不知道完整名稱時先用關鍵字找（照下載數排），點一下就帶進上面的名稱並列出量化
  const sRow = el("div", "search-row");
  const fQ = textInput("", "關鍵字（例：gemma 4、gpt-oss），或直接貼 Hugging Face 網址");
  const sBtn = el("button", "btn sm", "搜尋");
  sRow.append(fQ, sBtn);
  const sOut = el("div", "hf-results");
  sOut.hidden = true;
  dc.append(sRow, sOut, form);
  const search = async () => {
    const q = fQ.value.trim();
    if (!q) return;
    // 貼的是網址或「作者/模型」：直接列出這個 repo 的量化，不用先搜尋
    const direct = hfRepoOf(q);
    if (direct) { fRepo.value = direct; sOut.hidden = true; listBtn.click(); return; }
    sOut.hidden = false;
    loading(sOut);
    let r;
    try { r = await api(`/api/node/${fNode.value}/library/hf/search`, { method: "POST", body: { q, token: fTok.value } }); } catch (ex) { errNote(sOut, ex.message); return; }
    sOut.textContent = "";
    if (!r.results.length) { sOut.appendChild(el("p", "small muted", "找不到含這個關鍵字的 GGUF。")); return; }
    r.results.forEach((x) => {
      const b = el("button", "hf-hit");
      b.appendChild(el("span", "mono", x.repo));
      b.appendChild(originChips(x));
      b.appendChild(el("span", "small muted", `下載 ${int(x.downloads)}・${x.updated || ""}`));
      b.onclick = () => { fRepo.value = x.repo; sOut.hidden = true; listBtn.click(); };
      sOut.appendChild(b);
    });
  };
  sBtn.onclick = search;
  imeGuard(fQ, search);
  const listBtn = el("button", "btn primary", "列出可下載的量化");
  const la = el("div", "slot-actions");
  la.appendChild(listBtn);
  dc.appendChild(la);
  const choices = el("div");
  dc.appendChild(choices);
  if (S.hfQ) { fQ.value = S.hfQ; S.hfQ = null; setTimeout(search); }
  fNode.onchange = (_e) => { choices.textContent = ""; };
  [fRepo, fTok].forEach((i) => imeGuard(i, () => listBtn.click()));
  listBtn.onclick = async () => {
    const nodeId = fNode.value;
    choices.textContent = "";
    choices.appendChild(el("p", "small muted", "查詢中…"));
    let r;
    const stale = () => fNode.value !== nodeId;   // 查詢途中換了目標機器：舊結果丟掉，免得下載按鈕綁在上一台
    const repo = hfRepoOf(fRepo.value) || fRepo.value.trim();
    fRepo.value = repo;
    try { r = await api(`/api/node/${nodeId}/library/hf`, { method: "POST", body: { repo, token: fTok.value } }); } catch (ex) {
      if (stale()) return;
      choices.textContent = "";
      choices.appendChild(el("p", "note bad", ex.message));
      return;
    }
    if (stale()) return;
    choices.textContent = "";
    if (!r.choices.length) {
      // 原始權重（safetensors）的 repo：推理引擎只吃 GGUF，自動找別人轉好的 GGUF 版本給人挑
      choices.appendChild(el("p", "note", `${repo} 是原始權重，沒有 GGUF 檔。下面是別人轉好的 GGUF 版本（照下載數排），點一下列出量化：`));
      const alt = el("div", "hf-results");
      choices.appendChild(alt);
      loading(alt);
      const name = repo.split("/").pop().replace(/-(GGUF|gguf)$/, "");
      let found = [];
      try { found = (await api(`/api/node/${nodeId}/library/hf/search`, { method: "POST", body: { q: name.slice(0, 80), token: fTok.value } })).results; } catch (_) { found = []; }
      if (stale()) return;
      alt.textContent = "";
      if (!found.length) { alt.appendChild(el("p", "small muted", "還沒有人轉成 GGUF。可以換一個名稱搜尋，或等社群轉好再來。")); return; }
      found.forEach((x) => {
        const b = el("button", "hf-hit");
        b.appendChild(el("span", "mono", x.repo));
        b.appendChild(originChips(x));
        b.appendChild(el("span", "small muted", `下載 ${int(x.downloads)}・${x.updated || ""}`));
        b.onclick = () => { fRepo.value = x.repo; listBtn.click(); };
        alt.appendChild(b);
      });
      return;
    }
    if (r.choices.some((c) => c.cn_origin)) choices.appendChild(el("p", "note warn", "這是中國來源的模型：內部測試可以用，政府案不得使用。"));
    let mm = null;
    if (r.mmproj.length) {
      const w = el("div");
      w.appendChild(el("label", "field", "看圖用的 mmproj（選填）"));
      mm = el("select");
      [["", "不下載（只用文字）"], ...r.mmproj.map((x) => [x, x])].forEach(([val, t]) => { const o = el("option", null, t); o.value = val; mm.appendChild(o); });
      w.appendChild(mm);
      choices.appendChild(w);
    }
    const sb = el("div", "scrollbox");
    const tb = el("table", "api-table");
    tb.innerHTML = "<thead><tr><th>量化</th><th class='num'>大小</th><th>這台跑起來</th><th></th><th></th></tr></thead>";
    const tbody = el("tbody");
    r.choices.forEach((c) => {
      const tr = el("tr");
      const qn = el("td", "mono", (c.dir ? c.dir + "/" : "") + (c.aux ? c.stem : (c.quant || c.stem)));
      if (r.pick && c.stem === r.pick) qn.appendChild(el("span", "chip brand", "建議"));
      tr.appendChild(qn);
      tr.appendChild(el("td", "num", `${fmt(c.size_gib)} GiB`));
      const pc = el("td");
      if (!c.aux) pc.appendChild(planCell(c.plan));
      tr.appendChild(pc);
      tr.appendChild(el("td", "small muted", !c.fits_disk ? "磁碟不夠"
        : c.aux ? "輔助檔（推測解碼用），不是主模型" : (c.files.length > 1 ? `${c.files.length} 個分片` : "")));
      const td = el("td");
      const b = el("button", "btn sm primary", "下載");
      b.disabled = !c.fits_disk;
      b.onclick = async () => {
        if (stale()) { toast("目標機器換了，請重新列出可下載的量化", "bad"); return; }
        try {
          await api(`/api/node/${nodeId}/library/download`, { method: "POST", body: { repo: r.repo, stem: c.stem, mmproj: mm?.value || null, token: fTok.value } });
          toast(`開始下載 ${c.stem}`, "ok");
          fTok.value = "";
          viewLib();
        } catch (ex) { toast(ex.message, "bad"); }
      };
      td.appendChild(b);
      tr.appendChild(td);
      tbody.appendChild(tr);
    });
    tb.appendChild(tbody);
    sb.appendChild(tb);
    choices.appendChild(sb);
    choices.appendChild(el("p", "assume", "等級與速度依這台的記憶體與頻寬估算；藍色＝放顯示卡、綠色＝放系統記憶體、灰色＝放硬碟（最慢）。實際載入前還會再做一次記憶體試算。"));
  };
  return dc;
}

// 給別台機器連進來用的位址：單機模式的主控台用 127.0.0.1 連代理，那不是別人能連的位址
const hostOf = (n) => {
  const h = n.state?.machine?.ip || n.host;
  return /^(127\.|localhost$|::1$)/.test(h) ? "<這台的 IP>" : h;
};

// 不經 Hugging Face：自己把檔案放進存放區。醫院這類不能連外的環境就是走這條。
function libManualCard(ok) {
  const c = card("手動放入", "不能連外、或模型已經在別台機器上時");
  let cur = ok[0];
  const body = el("div");
  const draw = () => {
    body.textContent = "";
    const root = cur.lib.root;
    body.appendChild(el("p", "small", "存放區底下一顆模型一個資料夾，放好之後重新整理這頁就會出現，不用重啟。"));
    body.appendChild(el("pre", "log tree",
      `${root}/\n├── gemma-4-E4B-it/\n│   ├── gemma-4-E4B-it-Q4_K_M.gguf      同一個資料夾可放多種量化\n│   └── mmproj-F16.gguf                 看圖模型的視覺檔，檔名以 mmproj 開頭\n└── gpt-oss-120b/\n    ├── gpt-oss-120b-00001-of-00002.gguf 分片放同一個資料夾，要齊才會出現\n    └── gpt-oss-120b-00002-of-00002.gguf`));
    // 指令要能原封不動貼上執行：<資料夾> 這種佔位在 shell 裡會被當成重新導向，改成先設變數
    const user = (root.match(/^\/home\/([^/]+)\//) || [])[1] || "帳號";
    body.appendChild(copyRow("1. 在這台建資料夾", `F=gemma-4-E4B-it; mkdir -p "${root}/$F"`));
    body.appendChild(copyRow("2. 在來源機器上傳過來", `F=gemma-4-E4B-it; rsync -avP "./$F/" "${user}@${hostOf(cur.n)}:${root}/$F/"`));
    body.appendChild(el("p", "assume", "F 換成模型的資料夾名稱。第 2 行在來源機器、模型資料夾的上一層執行，從那台直接傳給這台，不要經過自己的電腦中轉。直接丟在存放區根目錄的 .gguf 不會被認到。"));
  };
  if (ok.length > 1) {
    const sel = el("select");
    ok.forEach((x, i) => { const o = el("option", null, x.n.name); o.value = String(i); sel.appendChild(o); });
    sel.onchange = (e) => { cur = ok[Number(e.target.value)]; draw(); };
    const w = el("div", "form-row");
    const d = el("div"); d.appendChild(el("label", null, "放到哪台")); d.appendChild(sel);
    w.appendChild(d);
    c.appendChild(w);
  }
  draw();
  c.appendChild(body);
  return c;
}

const jobActive = (j) => j.state === "running" || j.state === "queued";

// 沒下載完就結束的（取消、失敗、中斷）在硬碟上留著暫存檔，移除紀錄時一起刪
const jobUnfinished = (j) => !jobActive(j) && j.state !== "done";

async function removeJobs(entries, picks) {
  let freed = 0;
  let failed = 0;
  for (const { n, j } of picks) {
    try {
      freed += (await api(`/api/node/${n.id}/library/download/${j.id}/remove`, { method: "POST", body: {} })).freed_gib || 0;
      const jobs = entries.find((x) => x.n === n).jobs;
      if (jobs.includes(j)) jobs.splice(jobs.indexOf(j), 1);   // 原地改：每 3 秒更新的那一輪拿的是同一個陣列
    } catch (ex) { failed += 1; toast(`${n.name}：${ex.message}`, "bad"); }
  }
  if (picks.length > failed) toast(freed ? `已移除紀錄，騰出 ${fmt(freed)} GiB` : "已移除紀錄");
}

function confirmRemoveJobs(entries, picks, jc) {
  const unfinished = picks.filter(({ j }) => jobUnfinished(j)).length;
  const go = async () => {
    await removeJobs(entries, picks);
    if (!jc.isConnected) return;               // 確認期間這張卡已被下一輪更新換掉，下一輪會照新的紀錄畫
    const left = entries.filter((x) => x.jobs.length);
    if (!left.length) { jc.remove(); return; }
    const fresh = libJobsCard(left);
    jc.replaceWith(fresh);
    if (left.some((x) => x.jobs.some(jobActive))) watchLibJobs(S.view, fresh, left);   // 舊卡離開畫面，原本那輪會自己停
  };
  if (!unfinished) { go(); return; }
  modal({
    title: picks.length > 1 ? `清除 ${picks.length} 筆已結束的下載` : "移除這筆下載紀錄",
    bodyNode: el("p", null, picks.length > 1
      ? `其中 ${unfinished} 筆沒下載完，硬碟上的暫存檔會一起刪掉，之後要用得重新下載。下載完成的模型檔不會動。`
      : "這筆沒下載完，硬碟上的暫存檔會一起刪掉，之後要用得重新下載。"),
    confirmText: "移除", danger: true, onConfirm: go,
  });
}

function libJobsCard(entries) {
  const jc = card("下載紀錄", "進行中的下載每 3 秒更新");
  const ended = entries.flatMap(({ n, jobs }) => jobs.filter((j) => !jobActive(j)).map((j) => ({ n, j })));
  if (ended.length > 1) {
    const all = el("button", "btn sm", "清除已結束");
    all.onclick = () => confirmRemoveJobs(entries, ended, jc);
    jc.querySelector(".card-head").append(el("span", "spacer"), all);
  }
  const multi = entries.length > 1;
  entries.forEach(({ n, jobs }) => jobs.slice(0, 5).forEach((j) => {
    const g = el("div", "dl");
    const pct = j.total ? Math.floor((j.done / j.total) * 100) : 0;
    const exact = j.total ? (j.done / j.total) * 100 : 0;
    // 大檔1%就好幾百MB：前10%顯示一位小數，看得出在動
    const pctText = exact > 0 && exact < 10 ? fmt(exact, 1) : String(pct);
    const label = j.gone === "some" ? "檔案不完整" : j.gone ? "檔案已刪除"
      : { queued: "排隊中", running: j.verifying ? "核對檔案中" : j.total ? `下載中${pctText}%` : "準備中",
        done: "完成", failed: "失敗", cancelled: "已取消", interrupted: "中斷了，按重試接著下載" }[j.state] || j.state;
    const top = el("div", "dl-top");
    top.appendChild(el("span", "mono", `${multi ? n.name + "　" : ""}${j.sd_model ? j.title : j.repo + "　" + j.stem}`));
    top.appendChild(el("span", "spacer"));
    top.appendChild(el("span", "small " + (j.state === "failed" ? "bad-t" : j.gone ? "warn-t" : "muted"), label));
    if (jobActive(j)) {
      const c = el("button", "btn sm", "取消");
      c.onclick = async () => { try { await api(`/api/node/${n.id}/library/download/${j.id}/cancel`, { method: "POST", body: {} }); } catch (ex) { toast(ex.message, "bad"); } };
      top.appendChild(c);
    } else {
      // 畫圖、影片模型下載完：下載視窗說「完成後按去畫圖」，這裡就要有那顆鈕
      if (j.state === "done" && !j.gone && j.sd_model && j.sd_kind) {
        const use = el("button", "btn sm primary", j.sd_kind === "video" ? "去產影片" : "去畫圖");
        use.onclick = () => { setNode(n.id); S.sdModel = j.sd_model; go(j.sd_kind === "video" ? "video" : "image"); };
        top.appendChild(use);
      }
      if (jobUnfinished(j) && j.dest) {
        const again = el("button", "btn sm primary", "重試");
        again.title = "接著下載，已經下載的部分不會重來";
        again.onclick = async () => {
          again.disabled = true;
          try { await api(`/api/node/${n.id}/library/download/${j.id}/retry`, { method: "POST", body: {} }); viewLib(); }
          catch (ex) { toast(ex.message, "bad"); again.disabled = false; }
        };
        top.appendChild(again);
      }
      const r = el("button", "btn sm", "移除");
      r.onclick = () => confirmRemoveJobs(entries, [{ n, j }], jc);
      top.appendChild(r);
    }
    g.appendChild(top);
    const bar = el("div", "bar");
    const fill = el("div", "seg");
    fill.style.width = (j.state === "done" ? 100 : pct) + "%";
    bar.appendChild(fill);
    g.appendChild(bar);
    g.appendChild(el("div", "small muted", dlDetail(j)));
    jc.appendChild(g);
  }));
  return jc;
}

const fmtSpeed = (b) => b >= 1048576 ? `每秒${fmt(b / 1048576, 1)} MB` : `每秒${fmt(b / 1024, 0)} KB`;
function etaText(sec) {
  if (sec == null) return "";
  return sec > 3600 ? `剩約${fmt(sec / 3600, 1)}小時` : sec > 60 ? `剩約${Math.ceil(sec / 60)}分鐘` : "剩不到1分鐘";
}

// 一筆下載的細節：已下載／總量・速度・剩餘時間・第幾個檔；不到1 GiB用MB，才看得出在動
function dlDetail(j) {
  const done = j.done > 0 && j.done < 1073741824 ? `${Math.max(1, Math.round(j.done / 1048576))} MB` : `${fmt(j.done / 1073741824)} GiB`;
  const run = j.state === "running";
  return [`${done} / ${fmt(j.total / 1073741824)} GiB`, run && j.speed_bps ? fmtSpeed(j.speed_bps) : null, run ? etaText(j.eta_sec) : null,
    j.file_count > 1 && run ? `第${Math.min((j.file_index || 0) + 1, j.file_count)}／${j.file_count}個檔` : null,
    run && j.route ? `從${j.route}下載` : null,
    run && j.retry ? `${j.why}，第${j.retry}次重新連線` : null,
    j.error || null].filter(Boolean).join("・");
}

// 下載進行中只換掉「下載紀錄」這一張卡。以前是每 3 秒整頁 viewLib()：主區塊先清空、出現載入中、
// 再全部重建，頁長塌掉又長回來，畫面每 3 秒跳一次，Hugging Face 欄位打到一半的字也被清掉（2026-10-22 中原主機實際踩到）。
// 下載結束時已安裝清單要跟著變，才整頁重畫那一次。
function watchLibJobs(view, jc, entries) {
  clearTimeout(S.libTimer);
  if (!entries.some((x) => x.jobs.some(jobActive))) return;
  S.libTimer = setTimeout(async () => {
    if (S.view !== view || !jc.isConnected) return;
    let now;
    try {
      now = await Promise.all(entries.map(async (x) => ({ n: x.n, jobs: x.jobs.some(jobActive)
        ? ((await api(`/api/node/${x.n.id}/library`)).downloads || []) : x.jobs })));
    } catch (ex) { watchLibJobs(view, jc, entries); return; }
    if (S.view !== view || !jc.isConnected) return;
    if (!now.some((x) => x.jobs.some(jobActive))) {
      if (document.querySelector(".overlay")) { watchLibJobs(view, jc, entries); return; }   // 有彈窗開著就晚點再重畫
      S.rec = {};                          // 推薦列上的「下載中」要變成「換上」
      S.sdRec = {};
      viewLib();
      return;
    }
    const fresh = libJobsCard(now);
    jc.replaceWith(fresh);
    watchLibJobs(view, fresh, now);
  }, 3000);
}


/* ================================================================ 從瀏覽器匯入 GGUF
   分塊送（每塊 32 MB）、可以續傳：中斷後再選同一個檔案，會從主機已收到的位置接著送。 */
// 跟代理的 edge_sha256 同一個算法：頭 4 MB ＋ 尾 4 MB（檔案小於 8 MB 時尾段從 4 MB 處開始）
async function edgeSha256(f) {
  const E = 4 * 1024 * 1024;
  const parts = [await f.slice(0, E).arrayBuffer()];
  if (f.size > E) parts.push(await f.slice(Math.max(E, f.size - E), f.size).arrayBuffer());
  const buf = new Uint8Array(parts.reduce((a, p) => a + p.byteLength, 0));
  let o = 0;
  parts.forEach((p) => { buf.set(new Uint8Array(p), o); o += p.byteLength; });
  return [...new Uint8Array(await crypto.subtle.digest("SHA-256", buf))].map((b) => b.toString(16).padStart(2, "0")).join("");
}

async function sha256Hex(blob) {
  return [...new Uint8Array(await crypto.subtle.digest("SHA-256", await blob.arrayBuffer()))].map((b) => b.toString(16).padStart(2, "0")).join("");
}

function libUploadCard(ok, only) {
  const c = card("從這台電腦匯入 GGUF", "不用轉格式；檔案直接送到那台的存放區");
  const form = el("div", "form-row");
  const fNode = selectInput(ok.map(({ n, lib }) => [n.id, `${n.name}（剩 ${fmt(lib.free_gib, 0)} GiB）`]), only || ok[0]?.n.id);
  const fFile = el("input");
  fFile.type = "file";
  fFile.accept = ".gguf";
  fFile.multiple = true;
  const fFolder = textInput("", "預設用第一個檔名");
  if (ok.length > 1) form.appendChild(fieldBox("匯入到哪台", fNode));
  form.append(fieldBox("GGUF 檔案", fFile, "分片模型請一次選齊所有分片；看圖模型把 mmproj 一起選"),
    fieldBox("放進哪個資料夾", fFolder, "一顆模型一個資料夾"));
  c.appendChild(form);
  const prog = el("div");
  const go_ = el("button", "btn primary", "開始匯入");
  const stop = el("button", "btn sm", "暫停");
  stop.hidden = true;
  const row = el("div", "slot-actions");
  row.append(go_, stop);
  c.append(row, prog);
  let ctl = null;
  stop.onclick = () => ctl?.abort();
  go_.onclick = async () => {
    const files = [...fFile.files];
    if (!files.length) { errNote(prog, "先選檔案"); return; }
    if (files.some((f) => !/\.gguf$/i.test(f.name))) { errNote(prog, "只收 .gguf 檔"); return; }
    const folder = (fFolder.value.trim() || files[0].name.replace(/\.gguf$/i, "").replace(/-\d{5}-of-\d{5}$/, "")).replace(/[^\w.-]+/g, "-").replace(/^[^A-Za-z0-9]+/, "").slice(0, 80);
    const nid = fNode.value;
    ctl = new AbortController();
    go_.disabled = true; stop.hidden = false;
    prog.textContent = "";
    const line = el("p", "small mono", "準備中…");
    const bar = el("div", "bar thin");
    const fill = el("div", "seg");
    bar.appendChild(fill);
    prog.append(line, bar);
    const CH = 32 * 1024 * 1024;
    const total = files.reduce((a, f) => a + f.size, 0);
    let doneBytes = 0;
    const skipped = [];
    try {
      for (const f of files) {
        const name = f.name.replace(/[^\w.+-]+/g, "-");
        const st = await api(`/api/node/${nid}/library/upload/status`, { method: "POST", body: { folder, name } });
        if (st.exists) {
          // 同名檔已經在：大小與頭尾各 4 MB 的 sha256 都一樣才當成同一個（續傳時前面已送完的分片）；不一樣就停下來講清楚
          if (st.size !== f.size || st.edge_sha256 !== await edgeSha256(f)) {
            throw new Error(`${folder}/${name} 已經有一個不一樣的檔案。請換一個資料夾名稱，或先到「已安裝」刪掉舊的`);
          }
          skipped.push(name);
          doneBytes += f.size;
          continue;
        }
        let off = st.received || 0;                      // 續傳：從主機已收到的位置接著送
        while (off < f.size) {
          const chunk = f.slice(off, Math.min(off + CH, f.size));
          const res = await fetch(`/api/node/${nid}/library/upload?` + new URLSearchParams({ folder, name, offset: off, total: f.size }), {
            method: "POST", body: chunk, signal: ctl.signal, credentials: "same-origin",
            headers: { "Content-Type": "application/octet-stream", "X-XConsole-Upload": "1" } });
          const r = await res.json().catch(() => ({}));
          if (res.status === 409 && r.received !== undefined) { off = r.received; continue; }
          if (!res.ok) throw new Error(r.error || `伺服器回 ${res.status}`);
          off = r.received;
          const pct = Math.floor(((doneBytes + off) / total) * 100);
          fill.style.width = pct + "%";
          line.textContent = `${f.name}　${fmt((doneBytes + off) / 1073741824)} / ${fmt(total / 1073741824)} GiB（${pct}%）`;
        }
        doneBytes += f.size;
      }
      toast(`已匯入到 ${folder}/${skipped.length ? `（${skipped.length} 個檔案已經在、內容相同，沒有重送）` : ""}`, "ok");
      if (S.rec) delete S.rec[nid];
      S.libTab = "installed";
      S.justImportedAt = Date.now();
      viewLib();
    } catch (ex) {
      line.textContent = ex.name === "AbortError" ? "已暫停；再按一次「開始匯入」會從中斷的地方接著送" : "匯入失敗：" + ex.message;
    } finally {
      go_.disabled = false; stop.hidden = true;
    }
  };
  return c;
}

/* ================================================================ 執行設定
   上下文一鍵切換（每個選項都先用准入公式試算放不放得下）、思考模式、區網存取，並顯示預估速度與載入時間。 */
async function openRunSettings(node, s) {
  const body = el("div");
  loading(body);
  const ov = modal({ title: `${s.role}・${s.model || ""}　執行設定`, bodyNode: body, hasInput: true });
  ov.querySelector(".modal").classList.add("wide");
  let info;
  try { info = await api(`/api/node/${node.id}/apiinfo/${s.id}`); } catch (ex) { errNote(body, ex.message); return; }
  const run = info.run;
  body.textContent = "";
  if (!run) { body.appendChild(el("p", "note", "這個欄位不是 llama.cpp 跑的，執行設定請到 API 串接頁。")); return; }
  const stats = el("div", "tiles light");
  const tile = (k, v, sub) => { const t = el("div", "tile"); t.append(el("div", "k", k), el("div", "v", v)); if (sub) t.appendChild(el("div", "s", sub)); return t; };
  stats.append(
    tile("預估速度", run.tok_s != null ? `約 ${fmt(run.tok_s, 0)} tok/s` : "未知", run.tok_s != null ? "依記憶體頻寬估算，實際以實測為準" : "到「這台的設定」填記憶體頻寬"),
    tile("載入時間", run.load_sec != null ? `${run.load_sec} 秒` : run.load_est_sec != null ? `約 ${run.load_est_sec} 秒` : "—",
      run.load_sec != null ? "上次實際載入" : "還沒實際載入過，依磁碟速度估"),
    tile("模型", `${fmt(run.size_gib)} GiB`, run.ctx_train ? `最長上下文 ${int(run.ctx_train)}` : ""));
  body.appendChild(stats);

  let ctx = info.max_context, thinking = run.thinking, lan = run.lan;
  body.appendChild(el("h4", "pick-h", "上下文長度"));
  const ctxBar = el("div", "tabbar run-ctx");
  const ctxNote = el("p", "small muted");
  const drawCtx = () => {
    ctxBar.textContent = "";
    run.options.forEach((o) => {
      const b = el("button", null, `${o.ctx / 1024}K`);
      b.title = o.allow ? `KV 約 ${fmt(o.kv_gib)} GiB；載完最壞剩 ${fmt(o.worst_gib)} GiB` : (o.reason || "放不下");
      if (o.ctx === ctx) b.setAttribute("aria-current", "true");
      b.disabled = !o.allow && o.ctx !== info.max_context;
      b.onclick = () => { ctx = o.ctx; drawCtx(); };
      ctxBar.appendChild(b);
    });
    const o = run.options.find((x) => x.ctx === ctx);
    ctxNote.textContent = o ? `${int(ctx)} 個 token：KV 約 ${fmt(o.kv_gib)} GiB，載完最壞還剩 ${fmt(o.worst_gib)} GiB。放不下的選項會反灰（游標移上去看原因）。`
      : `目前 ${int(ctx)}（不在常用選項裡）。`;
  };
  drawCtx();
  body.append(ctxBar, ctxNote);

  body.appendChild(el("h4", "pick-h", "思考模式"));
  const thBar = el("div", "tabbar");
  const drawTh = () => {
    thBar.textContent = "";
    [["auto", "照模型預設"], ["on", "開：先想再答"], ["off", "關：直接回答"]].forEach(([k, label]) => {
      const b = el("button", null, label);
      if (k === thinking) b.setAttribute("aria-current", "true");
      b.disabled = !run.thinking_supported && k !== "auto";
      b.onclick = () => { thinking = k; drawTh(); };
      thBar.appendChild(b);
    });
  };
  drawTh();
  body.append(thBar, el("p", "small muted", run.thinking_supported ? "只對會思考的模型有用（例 gpt-oss、Granite、Nemotron）；關掉回答比較快，但難題可能答得比較差。"
    : "這支 llama.cpp 太舊，不支援切換思考模式；到「這台的設定」重新安裝推理引擎。"));

  body.appendChild(el("h4", "pick-h", "區網存取"));
  const lanBox = el("label", "check-row");
  const cb = el("input");
  cb.type = "checkbox";
  cb.checked = lan;
  cb.onchange = (e) => { lan = e.target.checked; };
  lanBox.append(cb, document.createTextNode(" 讓區網裡的其他電腦（IDE、手機）連得到這個模型"));
  body.append(lanBox, el("p", "small muted", "關掉就只有這台自己連得到（127.0.0.1）；主控台的網頁對話照樣能用。新開放時系統會自動配一把金鑰，別台電腦要帶金鑰才連得進來。"));
  const err = el("div");
  body.appendChild(err);
  formButton(ov, "套用並重新載入", "primary", async () => {
    const want = {};
    if (ctx !== info.max_context) want.max_context = ctx;
    if (thinking !== run.thinking) want.thinking = thinking;
    if (lan !== run.lan) want.lan = lan;
    if (!Object.keys(want).length) { ov.remove(); return; }
    errNote(err, "");
    err.appendChild(el("p", "note", "重新載入模型中，大模型要幾分鐘…"));
    let r;
    try {
      r = await api(`/api/node/${node.id}/apiinfo/${s.id}/settings`, { method: "POST", body: want });
    } catch (ex) { errNote(err, ex.message); return; }
    ov.remove();
    showAutoKey(node.id, s.id, r);
    toast("已套用並重新載入", "ok");
    await refresh();
  });
}

/* ================================================================ 推薦模型
   先讀懂這台（晶片、記憶體、頻寬、存放區）→ 依記憶體算出每顆模型放不放得下、
   放在哪、大概多快、該下載哪個量化 → 一鍵下載 → 換上欄位。數字全由主控台 recommend.py 算，畫面不自己算。 */

// 等級的字：流暢／能跑／很慢（要用硬碟）／跑不動
const LEVEL = { smooth: ["流暢", "ok"], ok: ["能跑", "warn"], disk: ["很慢", "bad"], no: ["跑不動", "bad"], unknown: ["待更新", "idle"] };

async function getRec(nid, fresh) {
  S.rec = S.rec || {};
  const c = S.rec[nid];
  if (!fresh && c && Date.now() - c.at < 60000) return c.data;
  const data = await api(`/api/node/${nid}/recommend`);
  S.rec[nid] = { at: Date.now(), data };
  return data;
}

function capHeadline(cap) {
  if (!cap) return "還讀不到這台的記憶體";
  if (!cap.fast) return cap.memory_model === "discrete" && !cap.cards ? "這台沒有 GPU" : "記憶體扣掉底線後放不下推薦的模型";
  return cap.max_dense_b ? `流暢執行 ${cap.max_dense_b}B 以內的模型` : "適合跑 4B 以下的小模型";
}

function capNote(cap) {
  if (cap && !cap.speed_known && cap.fast) return "還不知道這台的記憶體頻寬，速度算不出來：這裡只照記憶體容量估。到「這台的設定」填頻寬，推薦會標出預估速度。";
  if (cap?.max_fit_b > cap?.max_dense_b) {
    return `記憶體放得下約 ${cap.max_fit_b}B 的稠密模型，但超過 ${cap.max_dense_b}B 會低於每秒 10 個 token；`
      + "MoE 模型每次只動用一部分參數，更大的也跑得順。";
  }
  if (cap?.max_moe_b && cap.max_moe_b > cap.max_dense_b) {
    return `顯示卡放不下時，MoE 模型會自動把部分專家層放到系統記憶體繼續跑——最大約 ${cap.max_moe_b}B（4 位元量化），只是比較慢。`;
  }
  return cap?.note || "";
}

// 一條橫向分層長條：越左越快，最右邊是硬碟（記憶體放不下時兜底）。marker＝正在跑的模型占多少，標在長條上
const TIER_DISK_PCT = 18;            // 硬碟段固定寬度：照真實大小畫，幾TB的碟會把記憶體擠成一條線
function tierBar(cap, marker, diskFree) {
  const box = el("div", "tier");
  const total = cap.tiers.reduce((a, t) => a + Math.max(t.gib, 0), 0) || 1;
  const memPct = 100 - TIER_DISK_PCT;
  if (marker) {
    const pos = marker.gib <= total ? (marker.gib / total) * memPct : Math.min(99, memPct + Math.min(1, (marker.gib - total) / total) * TIER_DISK_PCT);
    const m = el("div", "tier-mark");
    m.style.left = `clamp(0px, calc(${pos}% - 1px), calc(100% - 2px))`;
    box.appendChild(m);
    // 標籤放在長條這一層、不掛在細線上：靠右半邊時往左長，寬度不超過那一側，太長就截斷（手機上才不會把整頁撐寬）
    const text = `${marker.label}・${fmt(marker.gib, 0)} GiB`;
    const tag = el("span", "tier-tag", text);
    tag.title = text;
    if (pos > 50) { tag.style.right = `calc(${100 - pos}% - 12px)`; tag.style.maxWidth = `calc(${pos}% + 12px)`; }
    else { tag.style.left = `max(0px, calc(${pos}% - 12px))`; tag.style.maxWidth = `calc(${100 - pos}% + 12px)`; }
    box.appendChild(tag);
  }
  const bar = el("div", "tier-bar");
  const mem = el("div", "tier-mem");
  mem.style.flex = `0 0 calc(${memPct}% - 4px)`;
  cap.tiers.forEach((t) => {
    const seg = el("div", "tier-seg " + t.kind);
    seg.style.flex = `${Math.max(t.gib, total * 0.08)} 1 0`;
    seg.appendChild(el("b", null, t.label));
    seg.appendChild(el("span", null, `${fmt(t.gib, 0)} GiB`));
    seg.title = `${t.label}・${fmt(t.gib, 0)} GiB`;
    mem.appendChild(seg);
  });
  const disk = el("div", "tier-seg disk");
  disk.style.flex = "1 1 0";
  disk.appendChild(el("b", null, "硬碟・兜底"));
  disk.appendChild(el("span", null, diskFree != null ? `剩${fmt(diskFree, 0)} GiB` : "用到才讀"));
  disk.title = "記憶體放不下的部分從硬碟按需讀取，能跑但很慢";
  bar.append(mem, disk);
  // 窄到放不下標籤的段只留數字，標籤看滑鼠提示；寬度跟著視窗變，每次變寬窄都重新判斷
  const fit = () => bar.querySelectorAll(".tier-seg").forEach((s) => {
    s.classList.remove("tight");
    s.classList.toggle("tight", [...s.children].some((x) => x.scrollWidth > x.clientWidth + 1));
  });
  if (window.ResizeObserver) new ResizeObserver(fit).observe(bar);
  box.appendChild(bar);
  box.appendChild(el("div", "small muted", cap.memory_model === "discrete" && cap.slow
    ? "模型先放進顯示卡，放不下的專家層依序放到系統記憶體，再放不下的從硬碟讀。越靠左越快。"
    : cap.memory_model === "unified_split" ? "模型放 GPU 那一塊；系統那一塊只給引擎，吃爆會拖死整台，載入前一律先試算。"
      : "載入前先試算載完最壞剩多少，低於保留量就擋下，不會把整台拖死。"));
  return box;
}

// 沒有顯示卡、或顯示晶片不適合跑模型的機器：模型全在系統記憶體，不列「0 GiB的顯示卡」
const cpuOnlyPools = (p) => p?.memory_model === "discrete" && !p.vram?.total_gib && !(p.gpus || []).some((g) => g.total_gib);

// 這台的硬體卡：左邊「能跑多大」＋分層長條，右邊硬體摘要
function hwCard(n, rec) {
  const st = n.state;
  const cap = rec.capacity;
  const c = el("section", "card hw");
  const left = el("div", "hw-main");
  left.appendChild(el("h2", null, capHeadline(cap)));
  left.appendChild(el("p", "small muted", capNote(cap)));
  if (mmUnsure(n) && S.view !== "home") {                  // 工作台的通知已經寫了同一件事
    const w = el("div", "note warn");
    w.appendChild(document.createTextNode(`記憶體架構還沒確認：現在照「${MEM_LABEL[st.pools.memory_model]}」算，`
      + `偵測建議是「${MEM_LABEL[st.chip.suggest]}」。架構不對，推薦與載入前的試算都會不準。`));
    const b = el("button", "btn sm primary", "確認記憶體架構");
    b.onclick = () => openMachineSettings(n.id);
    w.appendChild(b);
    left.appendChild(w);
  }
  // 標正在跑的模型與實際用量。以前標的是推薦模型（xVITA 31B・30 GiB），機器明明在跑別顆，
  // 看的人會以為在跑它，數字也跟上面的標題對不起來；推薦留在「模型」頁
  // 純 CPU 的機器用量在系統記憶體；統一記憶體兩塊都算；獨顯只算顯示記憶體。
  // 欄位沒綁特定顯示卡時，顯示記憶體是整台分攤的（含其他程式），要標明是整機用量，不能說成模型本身多大
  const rs = runningSlot(n);
  const onRam = cap.cpu_only, onGpu = !onRam && cap.memory_model === "discrete";
  const used = rs && (onRam ? rs.ram_gib || 0 : (rs.vram_gib || 0) + (onGpu ? 0 : rs.ram_gib || 0));
  const whole = !onRam && rs?.vram_exact === false ? "（整機用量）" : "";
  if (cap.tiers.length) left.appendChild(tierBar(cap, used ? { label: `現在執行${rs.model || rs.role}${whole}`, gib: used } : null, rec.store?.free_gib));
  c.appendChild(left);

  const right = el("div", "hw-side");
  const ch = rec.chip || {};
  const p = st.pools;
  const row = (k, v, sub, act) => {
    const r = el("div", "hw-row");
    r.appendChild(el("span", "k", k));
    const d = el("div", "v");
    d.appendChild(el("div", null, v));
    if (sub || act) {
      const sd = el("div", "small muted", sub || "");
      if (act) { sd.append("　"); sd.appendChild(act); }       // 「更改」跟說明同一行，右欄不要比左欄高一截
      d.appendChild(sd);
    }
    r.appendChild(d);
    right.appendChild(r);
  };
  const link = (t, fn) => { const a = el("button", "linkbtn", t); a.onclick = fn; return a; };
  const g = p.unified || p.vram;
  // 沒偵測到顯示卡（或認不出型號）：給管理員「手動指定」，偵測錯的機器不必等改程式
  const own = cap.cpu_only ? ch.cpu_preferred : null;       // 有顯示晶片但這台該用CPU跑（高通Adreno）
  const noGpu = !own && (cap.cpu_only || !ch.gpu);
  const manual = noGpu && isAdmin() ? link("有顯示卡？手動指定", () => openMachineSettings(n.id)) : null;
  row(p.memory_model === "discrete" ? "顯示卡" : "晶片", own ? own.name : cap.cpu_only ? "沒有偵測到可用的顯示卡" : ch.gpu || "認不出型號",
    own ? own.why : cap.cpu_only ? "模型用CPU執行" : g ? memLine(p.memory_model === "unified_single" ? "統一記憶體" : "顯示記憶體", g, cap.cards) : "", manual);
  row("處理器", ch.cpu || "—", ch.cores ? `${ch.cores} 執行緒` : "");
  if (p.memory_model !== "unified_single") row("系統記憶體", `${fmt(p.ram.total_gib, 0)} GiB${st.mem_kind ? " " + st.mem_kind : ""}`, `可用${fmt(p.ram.free_gib, 1)} GiB`);
  row("記憶體頻寬", ch.bandwidth_gbs ? `${ch.bandwidth_gbs} GB/s` : "未知",
    ch.bandwidth_gbs ? ch.bandwidth_src : "估不出速度，請到這台的設定填", link("更改", () => openMachineSettings(n.id)));
  if (rec.store) {
    row("模型存放區", rec.store.root, `剩 ${fmt(rec.store.free_gib, 0)} GiB${rec.store.hdd === true ? "，機械硬碟（大模型載入會很慢）" : rec.store.hdd === false ? "，固態硬碟" : ""}`,
      link("更改", () => openMachineSettings(n.id)));
  }
  const again = link("重新偵測", async () => {
    try { await getRec(n.id, true); toast("已重新讀取", "ok"); } catch (ex) { toast(ex.message, "bad"); }
    render();
  });
  right.appendChild(again);
  c.appendChild(right);
  return c;
}

// 看圖用的投影檔由主控台挑（recommend.pick_mmproj），記憶體試算、磁碟檢查與實際下載用同一個
const recMmproj = (it) => it.mmproj_pick || null;

// 一列推薦：名稱與說明 ｜ 量化（可改） ｜ 適配程度、放在哪、預估速度 ｜ 下載／換上
// 「新」：釋出四個月內
function isNew(released) {
  const m = /^(\d{4})-(\d{2})/.exec(released || "");
  if (!m) return false;
  const now = new Date();
  return (now.getFullYear() - Number(m[1])) * 12 + (now.getMonth() + 1 - Number(m[2])) <= 4;
}

function relLabel(released) {
  const [y, mo] = (released || "").split("-");
  return y ? (mo ? `${y}年${Number(mo)}月釋出` : `${y}年`) : "";
}

// 推薦清單的一列：名稱＋標籤＋釋出月／來源・說明｜量化（推薦）＋大小｜等級＋速度＋分層條｜下載
function recRow(n, it, lib, ctx) {
  const row = el("div", "rec-row");
  const draw = (stem) => {
    row.textContent = "";
    const p = it.plans.find((x) => x.stem === stem);
    const main = el("div", "rec-main");
    const t = el("div", "rec-title");
    t.appendChild(el("b", null, it.title));
    if (it.vision) t.appendChild(el("span", "chip info", "看圖"));
    if (isNew(it.released)) t.appendChild(el("span", "chip new", "新"));
    (it.tags || []).filter((x) => x === "自家" || x === "繁中").forEach((x) => t.appendChild(el("span", "chip" + (x === "自家" ? " brand" : ""), x)));
    t.appendChild(originChips(it));
    if (it.released) t.appendChild(el("span", "small muted", relLabel(it.released)));
    main.appendChild(t);
    const src = (it.repo || "").split("/")[0];
    main.appendChild(el("div", "small muted", [it.vendor, src && src !== it.vendor ? src : null, it.desc].filter(Boolean).join(" · ")));
    row.appendChild(main);

    const q = el("div", "rec-quant");
    if (!it.plans.length) {
      q.appendChild(el("span", "small muted", "還沒從 Hugging Face 讀到大小"));
    } else if (ctx.compact) {
      q.appendChild(el("b", "mono", p?.quant || "單一檔案"));
      q.appendChild(el("span", "small muted", p ? `${fmt(p.size_gib)} GiB` : ""));
    } else {
      const sel = el("select");
      it.plans.forEach((x) => {
        const tag = [x.stem === it.pick && "推薦", x.installed_id && "已下載"].filter(Boolean).join("・");
        const o = el("option", null, `${x.quant || "單一檔案"}${tag ? "（" + tag + "）" : ""}`);
        o.value = x.stem;
        sel.appendChild(o);
      });
      sel.value = stem;
      sel.onchange = (e) => draw(e.target.value);
      q.appendChild(sel);
      // 看圖模型連投影檔（mmproj）一起下載，這裡算的是兩個合計；概覽只算主檔，所以要寫明
      const mmGib = it.vision ? recMmproj(it)?.gib || 0 : 0;
      q.appendChild(el("span", "small muted", p ? `${fmt(p.size_gib + mmGib)} GiB${mmGib ? "（含投影檔）" : ""}` : ""));
    }
    row.appendChild(q);

    const fit = el("div", "rec-fit");
    const [lbl, cls] = p ? levelOf(p) : LEVEL[it.level] || LEVEL.unknown;
    const line = el("div", "rec-fit-line");
    line.appendChild(el("span", "chip " + cls, lbl));
    if (p) line.appendChild(el("span", "small muted", p.tok_s != null ? (p.tok_s < 1 ? "不到1 tok/s" : `約 ${fmt(p.tok_s, p.tok_s < 10 ? 1 : 0)} tok/s`) : "速度未知"));
    fit.appendChild(line);
    if (p) {
      const bar = splitBar(p.split);
      bar.title = p.place;                          // 放在哪：滑過去看（只畫一條）
      fit.appendChild(bar);
    }
    row.appendChild(fit);

    row.appendChild(recAction(n, it, p, lib, ctx));
  };
  draw(it.installed || it.pick || it.plans[0]?.stem);
  return row;
}

// 推薦的動作：使用中／執行／下載中／下載。big＝首選主卡上的大按鈕，下載寫出大小
function recAction(n, it, p, lib, ctx, big) {
  const act = el("div", "rec-act");
  const sz = big ? "btn primary" : "btn sm primary";
  const libM = p?.installed_id && (lib?.gguf || []).find((m) => m.id === p.installed_id);
  if (p?.in_use) {
    act.appendChild(el("span", "chip ok", "使用中"));
  } else if (libM) {
    const b = el("button", sz, "執行");
    b.onclick = () => runModel(n, libM);
    act.appendChild(b);
  } else if (it.job) {
    act.appendChild(el("span", "small muted", `下載中${it.job.total ? Math.floor((it.job.done / it.job.total) * 100) : 0}%`));
  } else if (p) {
    const mm = it.vision ? recMmproj(it) : null;
    const b = el("button", sz, big ? `下載${fmt(p.size_gib + (mm?.gib || 0))} GiB` : "下載");
    b.disabled = !p.fits_disk;
    b.title = !p.fits_disk ? "存放區空間不夠（另需保留10 GiB）" : p.level === "no" ? "這台記憶體不夠，下載了也跑不動" : "";
    b.onclick = () => recDownload(n, it, p, mm, ctx);
    act.appendChild(b);
  }
  return act;
}

// 卡數併進同一句樣板，英文介面才會整句翻，不會留下半句中文
function memLine(kind, g, cards) {
  const total = fmt(g.total_gib, 0), used = fmt(g.used_gib, 1);
  return cards > 1 ? `${kind} ${total} GiB，已用${used} GiB（${cards}張）` : `${kind} ${total} GiB，已用${used} GiB`;
}

// 首選主卡：推薦清單裡最適合這台的那一顆放大，三格寫預計速度、放在哪、量化，旁邊一顆大按鈕
function recFeatured(n, it, lib, ctx) {
  const p = it.plans.find((x) => x.stem === (it.installed || it.pick)) || it.plans[0];
  const c = el("div", "rec-featured");
  const head = el("div", "rec-feat-head");
  const t = el("div", "rec-title");
  t.appendChild(el("span", "chip brand", "首選"));
  t.appendChild(el("b", null, it.title));
  if (it.vision) t.appendChild(el("span", "chip info", "看圖"));
  if (isNew(it.released)) t.appendChild(el("span", "chip new", "新"));
  t.appendChild(originChips(it));
  head.appendChild(t);
  if (p) {
    const [lbl, cls] = levelOf(p);
    head.appendChild(el("span", "chip " + cls, lbl));
  }
  c.appendChild(head);
  const src = (it.repo || "").split("/")[0];
  c.appendChild(el("p", "small muted rec-meta", [it.vendor, src && src !== it.vendor ? src : null, it.desc].filter(Boolean).join(" · ")));
  if (p) {
    const tiles = el("div", "rec-feat-tiles");
    const tile = (k, v) => { const d = el("div", "rec-feat-tile"); d.append(el("span", "small muted", k), el("b", null, v)); tiles.appendChild(d); };
    tile("預計速度", p.tok_s != null ? (p.tok_s < 1 ? "不到1 tok/s" : `約${fmt(p.tok_s, p.tok_s < 10 ? 1 : 0)} tok/s`) : "速度未知");
    tile("放在哪", p.place || "—");
    tile("量化", `${p.quant || "單一檔案"}・${fmt(p.size_gib)} GiB`);
    c.appendChild(tiles);
    c.appendChild(splitBar(p.split, { big: true }));
  }
  c.appendChild(recAction(n, it, p, lib, ctx, true));
  return c;
}

function recDownload(n, it, p, mm, ctx) {
  const d = el("div");
  d.appendChild(el("p", null, `把 ${it.title} ${p.quant || ""}（${fmt(p.size_gib)} GiB${mm ? `，含看圖用的元件 ${fmt(mm.gib)} GiB` : ""}）下載到 ${n.name}？`));
  d.appendChild(el("p", "small muted", `${p.place}，預估約 ${p.tok_s != null ? fmt(p.tok_s, 0) + " tok/s" : "（速度未知）"}。下載在背景進行，中斷了再按一次會接續；完成後在清單上按「執行」，或到「模型 › 執行模型」按「啟動模型」。`));
  modal({ title: "下載模型", bodyNode: d, confirmText: "開始下載", onConfirm: async () => {
    try {
      await api(`/api/node/${n.id}/library/download`, { method: "POST", body: { repo: it.repo, stem: p.stem, mmproj: mm?.path || null } });
      toast("已開始下載", "ok");
    } catch (ex) { toast(ex.message, "bad"); return; }
    if (S.rec) delete S.rec[n.id];
    ctx.after?.();
  } });
}

// 推薦清單（模型庫的「推薦模型」分頁）：一排篩選（適合我的電腦／全部／對話／程式設計／看圖／推理），下面一列一顆。
// 「適合我的電腦」只列流暢與能跑的；「全部」連很慢、跑不動的也列（寫原因），排在後面
function recList(n, rec, lib, ctx) {
  const c = el("div", "rec-wrap");
  const bar = el("div", "chip-row");
  const list = el("div", "rec-list");
  const uses = [["fit", "適合我的電腦"], ["all", "全部"], ["chat", "對話"], ["code", "程式設計"], ["vision", "看圖"], ["reason", "推理"]];
  const useOk = (x, k) => k === "all" || (k === "fit" ? ["smooth", "ok"].includes(x.level)
    : k === "reason" ? (x.tags || []).includes("推理") : k === "vision" ? x.use === "vision" || x.vision : x.use === k);
  const fill = () => {
    bar.textContent = "";
    uses.forEach(([k, label]) => {
      const b = el("button", "pill", label);
      if ((S.recUse || "fit") === k) b.setAttribute("aria-current", "true");
      b.onclick = () => { S.recUse = k; fill(); };
      bar.appendChild(b);
    });
    bar.appendChild(el("span", "spacer"));
    const mg = el("button", "linkbtn small", "管理推薦清單");
    mg.onclick = openCatalog;
    bar.appendChild(mg);
    list.textContent = "";
    const rank = { smooth: 0, ok: 1, disk: 2, no: 3, unknown: 4 };
    const rows = rec.items.filter((x) => useOk(x, S.recUse || "fit"))
      .sort((a, b) => (rank[a.level] ?? 4) - (rank[b.level] ?? 4) || a.order - b.order);
    // 「適合我的電腦」最上面放首選主卡（跟概覽同一個來源：rec.featured），其餘照舊一列一顆
    const feat = (S.recUse || "fit") === "fit" ? rec.items.find((x) => x.repo === rec.featured) : null;
    if (feat) list.appendChild(recFeatured(n, feat, lib, ctx));
    rows.filter((it) => it !== feat).forEach((it) => list.appendChild(recRow(n, it, lib, ctx)));
    if (!rows.length && !feat) list.appendChild(el("p", "small muted pad", (S.recUse || "fit") === "fit"
      ? "推薦清單裡沒有這台跑得順的模型；按「全部」看要用硬碟或跑不動的，或到「搜尋 HuggingFace」找小一點的。"
      : "這個分類裡沒有模型。"));
  };
  fill();
  c.append(bar, list);
  const a = rec.assumptions;
  c.appendChild(el("p", "small muted", `速度是估算：記憶體頻寬 × ${Math.round(a.efficiency * 100)}% ÷ 每個 token 要讀的權重（MoE 只算被選中的專家），`
    + (a.fitted ? `上下文以 ${int(a.ctx)} 計、低於 ${a.smooth_toks} tok/s 不算流暢；效率是這台實測過的模型擬合出來的，每層另加 ${a.layer_ms} 毫秒。標「中國來源」的模型政府案不得使用。`
      : `上下文以 ${int(a.ctx)} 計、低於 ${a.smooth_toks} tok/s 不算流暢；在這台對話過之後會依實測自動校正。標「中國來源」的模型政府案不得使用。`)));
  return c;
}

// 精簡版（總覽）：硬體卡＋前三名
function recTop(n, rec, lib, ctx) {
  const c = card("為這台機器推薦");
  const head = c.querySelector(".card-head");
  head.appendChild(el("span", "spacer"));
  const all = el("button", "btn sm", "全部模型");
  all.onclick = () => { S.libTab = "rec"; go("lib:" + n.id); };
  head.appendChild(all);
  const top = rec.top.map((r) => rec.items.find((x) => x.repo === r)).filter(Boolean);
  const feat = rec.items.find((x) => x.repo === rec.featured);
  if (feat) c.appendChild(recFeatured(n, feat, lib, ctx));
  top.filter((it) => it !== feat).slice(0, window.innerWidth > 640 ? 3 : 1).forEach((it) => c.appendChild(recRow(n, it, lib, { ...ctx, compact: true })));
  if (!top.length && !feat) c.appendChild(el("p", "small muted", "推薦清單裡沒有這台放得下的模型。"));
  return c;
}

// 推薦清單的線上更新：每天從 GitHub 取回最新清單，只會多出新模型；不能連外的機器改用匯入清單檔
function catalogOnline(kind, changed) {
  const box = el("div", "cat-online");
  const draw = (st) => {
    box.textContent = "";
    const k = st[kind] || {};
    const auto = el("label", "check-row");
    const cb = el("input");
    cb.type = "checkbox";
    cb.checked = st.auto;
    cb.onchange = async (e) => {
      const toggle = e.target;
      toggle.disabled = true;
      try { draw(await api("/api/catalog/online/auto", { method: "POST", body: { on: toggle.checked } })); toast(toggle.checked ? "已開啟每天自動更新" : "已關閉自動更新", "ok"); }
      catch (ex) { toast(ex.message, "bad"); toggle.checked = !toggle.checked; toggle.disabled = false; }
    };
    auto.append(cb, document.createTextNode(" 每天自動從網路更新推薦清單（只會多出新模型，改過、移除過的照舊）"));
    box.appendChild(auto);
    const when = (t) => new Date(t * 1000).toLocaleString(uiLocale(), { dateStyle: "short", timeStyle: "short" });
    let line;
    if (!k.fetched) line = "還沒從網路更新過，目前用的是這一版隨附的清單。";
    else if (!k.active) line = "主控台換過版本，先用新版隨附的清單，下一次檢查會再取回最新的。";
    else {
      const t = when(k.fetched), names = k.added.map((a) => a.title).join("、");
      if (k.source === "import") line = k.added.length ? `${t}匯入，新增 ${k.added.length} 顆：${names}` : `${t}匯入，沒有新模型。`;
      else line = k.added.length ? `${t}更新，新增 ${k.added.length} 顆：${names}` : `${t}更新，沒有新模型。`;
    }
    box.appendChild(el("p", "small muted", line));
    if (st.ok === false && st.error) box.appendChild(el("p", "note warn", `上次檢查沒有成功：${st.error}`));
    const row = el("div", "slot-actions");
    const now = el("button", "btn sm", "立即檢查");
    now.onclick = async () => {
      now.disabled = true;
      now.textContent = "檢查中…";
      try {
        const r = await api("/api/catalog/online/check", { method: "POST", body: {} });
        const got = r.added[kind] || [];
        toast(got.length ? `新增 ${got.length} 顆：${got.map((a) => a.title).join("、")}` : "已經是最新的推薦清單", "ok");
        if (r.errors?.length) toast(r.errors.join("；"), "bad");
      } catch (ex) { toast(ex.message, "bad"); }
      changed();
    };
    const file = el("input");
    file.type = "file";
    file.accept = ".json,application/json";
    file.hidden = true;
    file.onchange = async (e) => {
      const input = e.currentTarget;
      const f = input.files[0];
      input.value = "";
      if (!f) return;
      if (f.size > 4 * 1024 * 1024) { toast("清單檔太大（最多 4 MB）", "bad"); return; }
      let rows;
      try { rows = JSON.parse(await f.text()); } catch (_) { toast("這個檔不是 JSON", "bad"); return; }
      try {
        const r = await api("/api/catalog/online/import", { method: "POST", body: { kind, rows } });
        const got = r.added[kind] || [];
        toast(got.length ? `已匯入，新增 ${got.length} 顆：${got.map((a) => a.title).join("、")}` : "已匯入，沒有新模型", "ok");
      } catch (ex) { toast(ex.message, "bad"); }
      changed();
    };
    const imp = el("button", "btn sm", "匯入清單檔");
    imp.onclick = () => file.click();
    const src = el("a", "linkbtn small", "線上清單在哪");
    src.href = st.source;
    src.target = "_blank";
    src.rel = "noopener noreferrer";
    src.title = kind === "sd" ? "不能連外的機器：在別台下載 sd_catalog_default.json，再按「匯入清單檔」" : "不能連外的機器：在別台下載 catalog_default.json，再按「匯入清單檔」";
    row.append(now, imp, file, el("span", "spacer"), src);
    box.appendChild(row);
  };
  loading(box);
  api("/api/catalog/online").then(draw, (ex) => errNote(box, ex.message));
  return box;
}

// 推薦清單的管理（管理者在網頁上增改刪；大小與架構由代理讀 Hugging Face 檔頭）
async function openCatalog() {
  const body = el("div");
  loading(body);
  const ov = modal({ title: "管理推薦清單", bodyNode: body, hasInput: true });
  ov.querySelector(".modal").classList.add("wide");
  const after = () => { S.rec = {}; };
  const draw = async () => {
    let data;
    try { data = await api("/api/catalog"); } catch (ex) { errNote(body, ex.message); return; }
    body.textContent = "";
    body.appendChild(el("p", "small muted", "這份清單決定每台機器的「推薦模型」列出哪些；順序就是同等級時的排列先後。"
      + "大小、量化、架構與 MoE 比例都由機器從 Hugging Face 的檔頭讀，不必手填。中國來源的模型會自動標出來（政府案不得使用）。"));
    body.appendChild(catalogOnline("text", () => { after(); draw(); }));
    const sb = el("div", "scrollbox cat-box");
    const tb = el("table", "api-table");
    tb.innerHTML = "<thead><tr><th>名稱</th><th>Hugging Face</th><th>用途</th><th>量化</th><th>更新於</th><th></th></tr></thead>";
    const tbody = el("tbody");
    data.items.forEach((e, i) => {
      const tr = el("tr");
      tr.appendChild(el("td", "cat-name", e.title || e.repo));
      tr.appendChild(el("td", "mono small", e.repo));
      tr.appendChild(el("td", "small nowrap", data.uses[e.use] || "—"));
      tr.appendChild(el("td", "small nowrap", e.quants?.length ? `${e.quants.length} 種` : "還沒讀到"));
      tr.appendChild(el("td", "small nowrap", e.refreshed ? new Date(e.refreshed * 1000).toLocaleDateString(uiLocale()) : "—"));
      const td = el("td", "row-acts");
      const mv = (t, step, dis) => {
        const b = el("button", "btn sm", t);
        b.disabled = dis;
        b.onclick = async () => {
          try { await api("/api/catalog/move", { method: "POST", body: { repo: e.repo, step } }); } catch (ex) { toast(ex.message, "bad"); }
          after(); draw();
        };
        return b;
      };
      const ed = el("button", "btn sm", "編輯");
      ed.onclick = () => catalogEditor(e, data.uses, () => { after(); draw(); });
      const del = el("button", "btn sm danger", "移除");
      del.onclick = () => modal({ title: `移除 ${e.title || e.repo}`, bodyNode: el("p", null, "只從推薦清單拿掉；已經下載到各台的模型不受影響。"),
        confirmText: "移除", danger: true, onConfirm: async () => {
          try { await api("/api/catalog/delete", { method: "POST", body: { repo: e.repo } }); toast("已移除", "ok"); } catch (ex) { toast(ex.message, "bad"); }
          after(); draw();
        } });
      td.append(mv("上移", -1, i === 0), mv("下移", 1, i === data.items.length - 1), ed, del);
      tr.appendChild(td);
      tbody.appendChild(tr);
    });
    tb.appendChild(tbody);
    sb.appendChild(tb);
    body.appendChild(sb);
    const row = el("div", "slot-actions");
    const add = el("button", "btn sm primary", "新增模型");
    add.onclick = () => catalogEditor(null, data.uses, () => { after(); draw(); });
    const all = el("button", "btn sm", "全部從 Hugging Face 重新讀取");
    all.onclick = async () => {
      all.disabled = true;
      all.textContent = "讀取中，一顆約 5 秒…";
      try {
        const r = await api("/api/catalog/refresh-all", { method: "POST", body: {} });
        toast(r.errors?.length ? `更新 ${r.updated.length} 顆；${r.errors.join("；")}` : `已更新 ${r.updated.length} 顆`, r.errors?.length ? "bad" : "ok");
      } catch (ex) { toast(ex.message, "bad"); }
      after(); draw();
    };
    row.append(add, el("span", "spacer"), all);
    body.appendChild(row);
  };
  ov.querySelector(".actions .btn").textContent = "關閉";
  ov.querySelector(".actions .btn").addEventListener("click", () => render());
  draw();
}

function catalogEditor(e, uses, done) {
  const body = el("div");
  const f = el("div", "form-row");
  const fRepo = textInput(e?.repo, "例：unsloth/gemma-4-E4B-it-GGUF");
  fRepo.disabled = !!e;
  const fTitle = textInput(e?.title, "畫面上顯示的名稱，例：Gemma 4 E4B");
  const fUse = selectInput(Object.entries(uses), e?.use || "chat");
  const fVendor = textInput(e?.vendor, "例：Google、云碩 xVITA");
  const fTags = textInput((e?.tags || []).join("、"), "例：繁中、看圖（最多 6 個）");
  const fMatch = textInput(e?.match, "選填，例：coder-v2");
  f.append(fieldBox("Hugging Face 名稱", fRepo, "GGUF 的 repo；新增時會讀它的檔頭，約 5 秒"), fieldBox("顯示名稱", fTitle),
    fieldBox("用途", fUse), fieldBox("來源", fVendor), fieldBox("標籤", fTags),
    fieldBox("檔名要含", fMatch, "同一個 repo 放了好幾個不同模型時，只列檔名含這段字的量化；改了要勾下面的重新讀取"));
  body.appendChild(f);
  const fDesc = el("textarea");
  fDesc.value = e?.desc || "";
  fDesc.placeholder = "一句話：這顆擅長什麼、適合誰用（最多 160 字）";
  body.appendChild(fieldBox("說明", fDesc));
  const again = el("label", "check-row");
  const cb = el("input");
  cb.type = "checkbox";
  cb.checked = !e;
  again.append(cb, document.createTextNode(" 儲存時重新從 Hugging Face 讀大小與架構"));
  if (e) body.appendChild(again);
  const err = el("div");
  body.appendChild(err);
  [fRepo, fTitle, fVendor, fTags, fMatch].forEach((i) => imeGuard(i, () => {}));
  const ov = modal({ title: e ? `編輯 ${e.title || e.repo}` : "新增推薦模型", bodyNode: body, hasInput: true });
  ov.querySelector(".modal").classList.add("wide");
  const b = formButton(ov, "儲存", "primary", async () => {
    b.textContent = "儲存中…";
    try {
      await api("/api/catalog/save", { method: "POST", body: { repo: fRepo.value.trim(), title: fTitle.value.trim(), use: fUse.value,
        vendor: fVendor.value.trim(), tags: fTags.value, desc: fDesc.value.trim(), match: fMatch.value.trim(),
        refresh: !e || cb.checked } });
    } catch (ex) { b.textContent = "儲存"; errNote(err, ex.message); return; }
    ov.remove();
    toast("已儲存", "ok");
    done();
  });
}

/* ================================================================ 畫圖與影片
   畫圖／影片模型：先裝 stable-diffusion.cpp 引擎 → 照這台記憶體挑一顆、主體＋文字編碼器＋VAE
   一次下載齊 → 產圖。產圖前一律先照三種記憶體架構試算，不夠就擋；數字全由主控台 recommend.py 與代理算。 */

const SD_KIND = { image: "畫圖", video: "影片" };
const SD_ROLE = { model: "完整模型", diffusion: "擴散模型", clip_l: "CLIP-L", clip_g: "CLIP-G", t5xxl: "T5-XXL",
  llm: "文字編碼器", vae: "VAE", audio_vae: "音訊 VAE", connectors: "嵌入連接器" };
// Hugging Face 令牌存在主控台：受限模型（Llama、部分 Gemma）下載時自動帶上；走鏡像的機器不會送出
function hfTokenRow(fTok) {
  const row = el("div", "slot-actions hf-tok");
  const st = el("span", "small muted", "已存的令牌：讀取中…");
  const save = el("button", "btn sm", "存起來");
  const clear = el("button", "btn sm", "清除已存的");
  row.append(st, el("span", "spacer"), save, clear);
  const show = (set) => { st.textContent = set ? "已存的令牌：已設定（沒填上面那格時自動用它）" : "已存的令牌：沒有"; clear.hidden = !set; };
  api("/api/settings").then((r) => show(r.hf_token_set)).catch(() => { st.textContent = ""; });
  save.onclick = async () => {
    try { await api("/api/settings/hf", { method: "POST", body: { token: fTok.value.trim() } }); } catch (ex) { toast(ex.message, "bad"); return; }
    fTok.value = "";
    show(true);
    toast("已加密存在主控台", "ok");
  };
  clear.onclick = async () => {
    try { await api("/api/settings/hf", { method: "POST", body: { clear: true } }); } catch (ex) { toast(ex.message, "bad"); return; }
    show(false);
  };
  return row;
}

async function getSdRec(nid, fresh) {
  S.sdRec = S.sdRec || {};
  const c = S.sdRec[nid];
  if (!fresh && c && Date.now() - c.at < 30000) return c.data;
  const data = await api(`/api/node/${nid}/sd/recommend`);
  S.sdRec[nid] = { at: Date.now(), data };
  return data;
}

// 畫圖／影片模型分頁：說明＋「自己組一顆」、還沒裝引擎時一條「先安裝畫圖 / 影片引擎」，
// 下面切換「畫圖模型」「影片模型」，每一顆都列（跑不動的也列、寫原因），已下載的直接「去畫圖／去產影片」
async function libSd(body, ok, only, v) {
  const pickN = only ? ok[0] : ok.find((x) => x.n.id === S.recNode) || ok[0];
  if (ok.length > 1 && !only) {
    const sel = el("div", "chip-row");
    sel.appendChild(el("span", "small muted", "這台機器："));
    ok.forEach(({ n }) => {
      const b = el("button", "pill", n.name);
      if (n.id === pickN.n.id) b.setAttribute("aria-current", "true");
      b.onclick = () => { S.recNode = n.id; body.textContent = ""; libSd(body, ok, only, v); };
      sel.appendChild(b);
    });
    body.appendChild(sel);
  }
  const holder = el("div", "stack");
  body.appendChild(holder);
  loading(holder);
  const n = S.fleet.nodes.find((x) => x.id === pickN.n.id) || pickN.n;
  let rec;
  try { rec = await getSdRec(n.id); } catch (ex) { errNote(holder, ex.message); return; }
  if (S.view !== v || !holder.isConnected) return;
  holder.textContent = "";
  const redraw = () => { delete S.sdRec[n.id]; body.textContent = ""; libSd(body, ok, only, v); };
  const toGen = (id, kind) => { S.sdModel = id; go(kind === "video" ? "video" : "image"); };

  const intro = el("div", "sd-intro");
  const txt = el("div", "small muted");
  txt.append(el("div", null, "每顆模型包含主體、文字編碼器和 VAE，一鍵全部下載。照這台的記憶體推薦了合適的量化版本，也可以自己選。"),
    el("div", null, `存放在 ${rec.root || "—"}，剩 ${fmt(rec.free_gib, 0)} GiB。`));
  const man = el("button", "btn sm", "自己組一顆");
  man.title = "不在清單上的模型：自己挑主體、文字編碼器、VAE 的檔案";
  man.onclick = () => openSdManual(n);
  const imp = el("button", "btn sm", "匯入模型檔");
  imp.title = "電腦裡已經有的 GGUF／safetensors 主體檔：上傳到這台，缺的文字編碼器、VAE 自動下載";
  imp.onclick = () => openSdImport(n, rec, redraw);
  const own1 = el("button", "btn sm", "用這台的檔組一顆");
  own1.title = "檔案都已經在這台了：自己挑主體、文字編碼器、VAE，存成一顆模型";
  own1.onclick = () => openSdCustom(n, rec, redraw);
  intro.append(txt, el("span", "spacer"), imp, own1, man);
  holder.appendChild(intro);

  if (!rec.sd_cli || rec.building) {
    const eng = el("div", "sd-engine");
    const t = el("div");
    t.append(el("b", null, rec.building ? "正在安裝畫圖 / 影片引擎…" : "先安裝畫圖 / 影片引擎"),
      el("div", "small muted", "第一次使用要下載 stable-diffusion.cpp（依這台的顯示卡挑版本），畫圖和影片共用，以後不用再裝。"));
    const go1 = el("button", "btn primary", rec.building ? "看進度" : "一鍵安裝");
    go1.onclick = () => openEngineBuild(n.id, "sd", redraw);
    eng.append(t, el("span", "spacer"), go1);
    holder.appendChild(eng);
  }
  const seg = el("div", "tabbar"), list = el("div", "rec-list sd-list");
  const show = (kind) => {
    S.sdKind = kind;
    [...seg.children].forEach((b) => { if (b.dataset.k === kind) b.setAttribute("aria-current", "true"); else b.removeAttribute("aria-current"); });
    list.replaceChildren(...rec.items.filter((x) => x.kind === kind).sort((a, b) => a.order - b.order)
      .map((it) => sdRow(n, rec, it, redraw, (id) => toGen(id, kind))));
  };
  [["image", "畫圖模型"], ["video", "影片模型"]].forEach(([k, label]) => {
    const b = el("button", null, `${label}（${rec.items.filter((x) => x.kind === k).length}）`);
    b.dataset.k = k;
    b.onclick = () => show(k);
    seg.appendChild(b);
  });
  holder.append(seg, list);
  show(S.sdKind || "image");
  const own = rec.models.filter((m) => !rec.items.some((it) => it.plans.some((p) => p.installed_id === m.id)));
  if (own.length) holder.appendChild(sdMine(n, { ...rec, models: own }, redraw));
  holder.appendChild(el("p", "small muted", "「要約」＝所有權重加上產圖時的計算緩衝（以清單的預設尺寸計）。擴散模型吃的是算力不是頻寬，速度不估算，"
    + "產過一次後顯示這台的實測。標「中國來源」的模型（含文字編碼器、VAE）政府案不得使用。"));
}

const sdMeasured = (m) => m ? `實測：${m.w}×${m.h}${m.frames > 1 ? `、${m.frames} 格` : ""}、${m.steps} 步 ${fmt(m.secs, 0)} 秒，最高用 ${fmt(m.peak_gib)} GiB` : "";
// 畫圖／影片的等級：流暢／較慢／跑不動，後面一句講原因
const SD_LEVEL = { smooth: ["流暢", "ok"], ok: ["較慢", "warn"], no: ["跑不動", "bad"], unknown: ["待更新", "idle"] };
const SD_WHY = { ok: "部分放記憶體，生成較慢", no: "視訊記憶體和記憶體都不夠" };
const SD_TAG_INFO = new Set(["能改圖", "只能改圖", "圖生影片", "多圖參考", "影片聲音參考", "需要上傳圖片", "首尾幀", "透明背景"]);
// 授權排除的地區（MiniMax-H3 系列）：只標示、不擋，所在地區與用途由使用者自己判斷
const SD_REGION = { US: "美國", EU: "歐盟", GB: "英國", KR: "韓國" };
function sdRegionNote(codes, cls = "sd-region") {
  const p = el("div", cls);
  p.appendChild(el("span", null, "授權不准在這些地區使用："));
  codes.forEach((c) => p.appendChild(el("span", "chip warn", SD_REGION[c] || c)));
  return p;
}
// 這台的畫圖引擎比這顆要的舊：說清楚要哪一版、這台是哪一版，管理員可以直接按更新
function sdEngineNote(n, rec, it, redraw) {
  const w = el("div", "note warn sd-engine-old");
  w.appendChild(el("span", null, `這顆要畫圖引擎master-${it.min_build}以上才讀得懂，這台是master-${rec.sd_build}`));
  if (isAdmin()) {
    const b = el("button", "btn sm", "更新畫圖引擎");
    b.onclick = () => openEngineBuild(n.id, "sd", redraw);
    w.appendChild(b);
  } else w.appendChild(el("span", null, "請管理員更新畫圖引擎"));
  return w;
}

function sdRow(n, rec, it, redraw, toGen) {
  const row = el("div", "rec-row");
  const draw = (path) => {
    row.textContent = "";
    const p = it.plans.find((x) => x.path === path);
    const main = el("div", "rec-main");
    const t = el("div", "rec-title");
    t.appendChild(el("b", null, it.title));
    (it.tags || []).forEach((x) => t.appendChild(el("span", "chip " + (x === "畫圖" || x === "影片" ? "brand"
      : x === "帶聲音" || x === "快速" ? "ok" : x === "不可商用" ? "warn" : SD_TAG_INFO.has(x) ? "info" : "idle"), x)));
    t.appendChild(originChips(it));
    if (it.engine_old) t.appendChild(el("span", "chip warn", "需要較新版畫圖引擎"));
    if (it.released) t.appendChild(el("span", "small muted", relLabel(it.released)));
    main.appendChild(t);
    main.appendChild(el("div", "small muted", [it.vendor, it.desc].filter(Boolean).join(" · ")));
    if (it.excluded_regions?.length) main.appendChild(sdRegionNote(it.excluded_regions));
    if (it.engine_old) main.appendChild(sdEngineNote(n, rec, it, redraw));
    row.appendChild(main);
    const q = el("div", "rec-quant");
    if (!it.plans.length) q.appendChild(el("span", "small muted", "還沒從 Hugging Face 讀到檔案"));
    else {
      const sel = el("select");
      it.plans.forEach((x) => {
        const tag = [x.path === it.pick && "推薦", x.ready && "已下載"].filter(Boolean).join("・");
        const o = el("option", null, `${x.quant || "原始"}${tag ? "（" + tag + "）" : ""}`);
        o.value = x.path;
        sel.appendChild(o);
      });
      sel.value = path;
      sel.onchange = (e) => draw(e.target.value);
      q.appendChild(sel);
      if (p) q.appendChild(el("span", "small muted", `共 ${fmt(p.size_gib)} GiB`));
    }
    row.appendChild(q);
    const fit = el("div", "rec-fit");
    const lv = p?.level || it.level;
    const [lbl, cls] = SD_LEVEL[lv] || SD_LEVEL.unknown;
    const line = el("div", "rec-fit-line");
    line.appendChild(el("span", "chip " + cls, lbl));
    if (p) {
      const why = el("span", "small muted", p.measured ? sdMeasured(p.measured) : SD_WHY[lv] || p.place);
      why.title = `${p.place}，產的時候要約 ${fmt(p.need_gib, 0)} GiB`;
      line.appendChild(why);
    }
    fit.appendChild(line);
    row.appendChild(fit);
    const act = el("div", "rec-act");
    if (p?.ready) {
      const b = el("button", "btn sm primary", it.kind === "video" ? "去產影片" : "去畫圖");
      b.onclick = () => toGen(p.installed_id);
      act.appendChild(b);
    } else if (it.job) {
      const pct = el("span", "small muted", sdJobPct(it.job));
      act.appendChild(pct);
      watchSdRowJob(n, it, row, pct, redraw);
    } else if (p && !isAdmin()) {
      act.appendChild(el("span", "small muted", "請管理員下載"));
    } else if (p) {
      const b = el("button", "btn sm primary", p.installed_id ? "補齊下載" : p.download_gib ? `下載 ${fmt(p.download_gib)} GiB` : "加入（檔案都在了）");
      b.disabled = !p.fits_disk;
      b.title = !p.fits_disk ? "存放區空間不夠（另需保留 10 GiB）" : lv === "no" ? "這台記憶體不夠，下載了也跑不動" : "";
      b.onclick = () => sdModelDownload(n, rec, it, p, redraw);
      if (it.excluded_regions?.length) {
        const group = el("div");
        group.appendChild(b);
        group.appendChild(el("div", "small muted", "受限地區需另行採購授權"));
        act.appendChild(group);
      } else act.appendChild(b);
    }
    row.appendChild(act);
  };
  draw(it.installed || it.pick || it.plans[0]?.path);
  return row;
}

const sdJobPct = (j) => `下載中 ${j.total ? Math.floor((j.done / j.total) * 100) : 0}%`;

// 畫圖、影片頁上的下載列：每3秒重讀一次，只換百分比；下載完（或失敗）才整頁重畫一次，換成「去產影片」
function watchSdRowJob(n, it, row, pct, redraw) {
  setTimeout(async () => {
    if (!pct.isConnected) return;
    let cur;
    try { cur = (await getSdRec(n.id, true)).items.find((x) => x.repo === it.repo && x.kind === it.kind); }
    catch (_) { watchSdRowJob(n, it, row, pct, redraw); return; }
    if (!pct.isConnected) return;
    if (cur?.job) {
      const t = sdJobPct(cur.job);
      if (pct.textContent !== t) pct.textContent = t;
      watchSdRowJob(n, it, row, pct, redraw);
    } else redraw();
  }, 3000);
}

// 不能叫 sdDownload：作品牆的「下載作品」也叫這個名字，後宣告的會蓋掉前一個
function sdModelDownload(n, rec, it, p, redraw) {
  const d = el("div");
  d.appendChild(el("p", null, `把 ${it.title} ${p.quant || ""} 下載到 ${n.name}？共 ${p.parts.length} 個檔、${fmt(p.size_gib)} GiB；`
    + (p.download_gib < p.size_gib ? `這台已經有其中幾個共用檔，實際要下載 ${fmt(p.download_gib)} GiB：` : "全部都要下載：")));
  const ul = el("ul", "small");
  p.parts.forEach((x) => ul.appendChild(el("li", null, `${SD_ROLE[x.role] || x.role}：${x.repo}/${x.path}（${fmt(x.size_gib, 2)} GiB）`)));
  d.appendChild(ul);
  d.appendChild(el("p", "small muted", `${p.place}，產圖時要約 ${fmt(p.need_gib, 0)} GiB。下載在背景進行，中斷了再按一次會接續；完成後在這一列或模型頁的下載紀錄按「去畫圖」或「去產影片」。`));
  if (it.excluded_regions?.length) {
    const w = sdRegionNote(it.excluded_regions, "note warn sd-region");
    w.appendChild(el("span", null, "受限地區需另行採購授權"));
    d.appendChild(w);
  }
  if (it.engine_old) d.appendChild(el("p", "note warn", `這台的畫圖引擎是master-${rec.sd_build}，這顆要master-${it.min_build}以上：可以先下載，產生前要先更新畫圖引擎。`));
  modal({ title: "下載畫圖／影片模型", bodyNode: d, confirmText: "開始下載", onConfirm: async () => {
    try {
      const r = await api(`/api/node/${n.id}/sd/download`, { method: "POST", body: { repo: it.repo, path: p.path } });
      toast(r.id ? "已開始下載" : "需要的檔案都已經在這台了，可以直接產圖", "ok");
    } catch (ex) { toast(ex.message, "bad"); return; }
    if (S.sdRec) delete S.sdRec[n.id];
    if (S.view === "models") viewLib();   // 模型頁：上方的下載紀錄會出現並自己更新
    else redraw();                        // 畫圖、影片頁留在原頁，下載列自己更新進度
  } });
}

function sdMine(n, rec, redraw) {
  const c = card("已下載的畫圖與影片模型", rec.models.length ? `${rec.models.length} 顆` : "");
  if (!rec.models.length) { c.appendChild(el("p", "small muted", "還沒有。到「推薦模型」挑一顆下載。")); return c; }
  const tb = el("table", "api-table");
  tb.innerHTML = "<thead><tr><th>名稱</th><th>種類</th><th class='num'>大小</th><th>狀態</th><th>實測</th><th></th></tr></thead>";
  const tbody = el("tbody");
  rec.models.forEach((m) => {
    const tr = el("tr");
    const nm = el("td");
    nm.appendChild(el("div", null, m.title));
    if (m.internal) nm.appendChild(el("span", "chip", "手動組"));
    if (m.custom) nm.appendChild(el("span", "chip", "自己加的"));
    nm.appendChild(originChips(m));
    tr.appendChild(nm);
    tr.appendChild(el("td", "small nowrap", SD_KIND[m.kind]));
    tr.appendChild(el("td", "num", `${fmt(m.size_gib)} GiB`));
    tr.appendChild(el("td", "small", m.job ? `下載中 ${m.job.total ? Math.floor((m.job.done / m.job.total) * 100) : 0}%`
      : m.ready ? "可以用" : `缺：${m.missing.map((r) => SD_ROLE[r] || r).join("、")}（到推薦模型按「補齊下載」）`));
    tr.appendChild(el("td", "small muted", m.measured ? sdMeasured(m.measured) : "還沒產過"));
    const td = el("td", "row-acts");
    const del = el("button", "btn sm danger", m.custom ? "移除" : "刪除");
    if (m.custom) del.onclick = () => sdCustomRemove(n, m, redraw);
    else del.onclick = () => modal({ title: `刪除 ${m.title}`, bodyNode: el("p", null, "刪掉這顆獨用的檔（不可復原）；別顆也在用的共用檔（例：同一份文字編碼器）會留著。"),
      confirmText: "刪除", danger: true, onConfirm: async () => {
        try { const r = await api(`/api/node/${n.id}/sd/delete`, { method: "POST", body: { id: m.id } }); toast(`已刪除，空出 ${fmt(r.freed_gib)} GiB`, "ok"); } catch (ex) { toast(ex.message, "bad"); return; }
        redraw();
      } });
    td.appendChild(del);
    tr.appendChild(td);
    tbody.appendChild(tr);
  });
  tb.appendChild(tbody);
  const sb = el("div", "scrollbox cat-box");
  sb.appendChild(tb);
  c.appendChild(sb);
  return c;
}

/* ---- 產生：左邊填，右邊看進度與結果；進度每2秒只換掉進度那幾個字與長條。下面是作品牆 */
// 畫幅：圖片＝比例×清晰度（1K≈100萬像素、2K≈400萬、4K≈1600萬），寬高取64的倍數；
// 影片＝比例×480P／720P，寬高取32的倍數（Wan2.2 5B要32的倍數）；有參考圖時跟著參考圖的比例（約100萬像素、32的倍數：Qwen-Image 2.1、H3-Image要32）
const IMG_SIZES = [["1:1", 1024, 1024], ["3:4", 896, 1152], ["4:3", 1152, 896], ["9:16", 768, 1344], ["16:9", 1344, 768]];
const IMG_RES = [["0.5K", 512 * 512], ["1K", 1024 * 1024], ["2K", 2048 * 2048], ["4K", 4096 * 4096]];
const clampTo = (v, step, lo, hi) => Math.max(lo, Math.min(hi, Math.round(v / step) * step));
function imgDims(ratio, res, cw, ch) {
  if (res === "custom") return [clampTo(+cw || 1024, 64, 256, 4096), clampTo(+ch || 1024, 64, 256, 4096)];
  const [, bw, bh] = IMG_SIZES.find((x) => x[0] === ratio) || IMG_SIZES[0];
  const area = (IMG_RES.find((x) => x[0] === res) || IMG_RES[1])[1];
  return [clampTo(Math.sqrt((area * bw) / bh), 64, 256, 4096), clampTo(Math.sqrt((area * bh) / bw), 64, 256, 4096)];
}
const imgSlowNote = (w, h) => (w * h > 6e6 ? "4K比1K慢十倍以上、記憶體也吃很多；建議先用1K出滿意的圖，再用同樣的種子出4K"
  : w * h > 2.5e6 ? "2K比1K慢3～4倍" : "");
function refDims(ar) {
  const r = Math.max(0.4, Math.min(2.5, +ar || 1));
  return [clampTo(Math.sqrt(1048576 * r), 32, 512, 1536), clampTo(Math.sqrt(1048576 / r), 32, 512, 1536)];
}
const VID_ASPECTS = [["orig", "原圖比例"], ["16:9", "橫式 16:9"], ["9:16", "直式 9:16"], ["1:1", "1:1"], ["4:3", "4:3"], ["3:4", "3:4"], ["custom", "自訂"]];
// 橫式、直式沿用驗證過的尺寸，其他比例照同樣的總像素換算
const VID_FIXED = { "480|16:9": [832, 480], "480|9:16": [480, 832], "720|16:9": [1280, 704], "720|9:16": [704, 1280] };
const VID_AREA = { 480: 832 * 480, 720: 1280 * 704 };
function vidDims(aspect, vres, ar, cw, ch) {
  if (aspect === "custom") return [clampTo(+cw || 832, 32, 256, 1280), clampTo(+ch || 480, 32, 256, 1280)];
  if (VID_FIXED[`${vres}|${aspect}`]) return VID_FIXED[`${vres}|${aspect}`];
  let r = aspect === "orig" ? +ar : aspect.split(":").reduce((a, b) => a / b);
  if (!r || !Number.isFinite(r)) return VID_FIXED[`${vres}|16:9`] || VID_FIXED["480|16:9"];
  r = Math.max(0.4, Math.min(2.5, r));                     // 太長太窄的圖照2.5:1算
  const area = VID_AREA[vres] || VID_AREA[480];
  return [clampTo(Math.sqrt(area * r), 32, 256, 1280), clampTo(Math.sqrt(area / r), 32, 256, 1280)];
}
const VID_MAX_SECS = 20;
const vidSecs = (v) => Math.max(1, Math.min(VID_MAX_SECS, Math.round(+v || 2)));
// 秒數→格數：秒數×每秒格數＋1，再對齊這顆的影格規則（LTX 8n+1、Wan 4n+1、MiniMax-H3 不限）
function vidFrames(secs, fps, step) {
  const s = step > 1 ? step : 1;
  return Math.max(1, Math.round((vidSecs(secs) * (fps || 24)) / s)) * s + 1;
}

/* ---- 參考圖：進來先縮到長邊2048、4 MB以內（手機照片常常10 MB以上）；縮圖用Blob網址顯示 */
const PIC_TYPES = ["image/png", "image/jpeg", "image/webp"];
async function sdPicFrom(blob) {
  if (!PIC_TYPES.includes(blob.type)) throw new Error("圖片只收PNG、JPEG、WebP");
  const bmp = await createImageBitmap(blob);
  const ar = bmp.width / bmp.height;
  const k = Math.min(1, 2048 / Math.max(bmp.width, bmp.height));
  let out = blob;
  if (k < 1 || blob.size > 4 * 1024 * 1024) {
    const cv = document.createElement("canvas");
    cv.width = Math.round(bmp.width * k);
    cv.height = Math.round(bmp.height * k);
    cv.getContext("2d").drawImage(bmp, 0, 0, cv.width, cv.height);
    out = await new Promise((ok) => cv.toBlob(ok, "image/jpeg", 0.92));
  }
  bmp.close?.();
  return { b64: await readB64(out), mime: out.type, ar, blob: out, url: URL.createObjectURL(out) };
}
const sdPicB64 = (b64, mime) => sdPicFrom(new Blob([Uint8Array.from(atob(b64), (ch) => ch.charCodeAt(0))], { type: mime }));
const sdPicUrl = (p) => `data:${p.mime};base64,${p.b64}`;

// 一格放圖的地方：可選檔、可拖進來；max 張以內，第一張排最前面（決定比例、當第一格畫面）
function sdPicks(max, onChange) {
  let list = [];
  const node = el("div", "sd-picks");
  const input = el("input");
  input.type = "file";
  input.accept = PIC_TYPES.join(",");
  input.hidden = true;
  const add = el("button", "btn sm", "選圖");
  add.type = "button";
  const draw = () => {
    input.multiple = max > 1;
    node.replaceChildren(input, ...list.map((p, i) => {
      const t = el("div", "sd-pick");
      const im = el("img");
      im.src = p.url;
      im.alt = `第 ${i + 1} 張`;
      const x = el("button", "sd-pick-x", "×");
      x.type = "button";
      x.setAttribute("aria-label", "拿掉這張");
      x.onclick = () => { URL.revokeObjectURL(p.url); list.splice(i, 1); draw(); onChange?.(); };
      t.append(im, x);
      return t;
    }), add);
    add.hidden = list.length >= max;
    add.textContent = list.length ? "再加一張" : "選圖";
  };
  const put = async (files) => {
    for (const f of [...files].slice(0, Math.max(0, max - list.length))) {
      try { list.push(await sdPicFrom(f)); } catch (ex) { toast(ex.message, "bad"); }
    }
    draw();
    onChange?.();
  };
  add.onclick = () => input.click();
  input.onchange = (e) => { const fs = [...e.currentTarget.files]; e.currentTarget.value = ""; put(fs); };
  node.addEventListener("dragover", (e) => e.preventDefault());
  node.addEventListener("drop", (e) => { e.preventDefault(); put(e.dataTransfer.files); });
  const drop = (from) => from.forEach((p) => URL.revokeObjectURL(p.url));
  draw();
  return {
    node,
    put,
    list: () => list,
    set: (arr) => { drop(list); list = arr.slice(0, max); drop(arr.slice(max)); draw(); onChange?.(); },
    setMax: (m) => { max = m; drop(list.slice(m)); list = list.slice(0, m); draw(); },
  };
}

/* ---- 分塊上傳模型檔或LoRA到那台（續傳、同名同內容不重送），同GGUF匯入 */
async function sdUpload(nid, kind, f, onProg, signal) {
  const name = f.name.replace(/[^\w.+-]+/g, "-").replace(/^[^A-Za-z0-9]+/, "");
  const st = await api(`/api/node/${nid}/sd/upload/status`, { method: "POST", body: { kind, name } });
  if (st.exists) {
    if (st.size !== f.size || st.edge_sha256 !== await edgeSha256(f)) throw new Error(`這台已經有一個不一樣的 ${name}，請先刪掉舊的，或把檔案改名`);
    return name;
  }
  const CH = 32 * 1024 * 1024;
  let off = st.received || 0;
  while (off < f.size) {
    const res = await fetch(`/api/node/${nid}/sd/upload?` + new URLSearchParams({ kind, name, offset: off, total: f.size }), {
      method: "POST", body: f.slice(off, Math.min(off + CH, f.size)), signal, credentials: "same-origin",
      headers: { "Content-Type": "application/octet-stream", "X-XConsole-Upload": "1" } });
    const r = await res.json().catch(() => ({}));
    if (res.status === 409 && r.received !== undefined) { off = r.received; continue; }
    if (!res.ok) throw new Error(r.error || `伺服器回 ${res.status}`);
    off = r.received;
    onProg?.(off, f.size);
  }
  return name;
}

/* ---- 參考影片、參考聲音、仿拍的原片：分塊傳到那台，回上傳編號 */
const MEDIA_CHUNK = 8 * 1024 * 1024;
async function sdMediaUp(nid, kind, file, onProg, alive = () => true) {
  let up = "";
  for (let off = 0; off < file.size; off += MEDIA_CHUNK) {
    const b64 = await readB64(file.slice(off, off + MEDIA_CHUNK));
    if (!alive()) return null;
    const r = await api(`/api/node/${nid}/sd/media/upload`, { method: "POST", body: { kind, name: file.name, offset: off, total: file.size, up, b64 } });
    up = r.up;
    onProg?.(Math.min(1, (off + MEDIA_CHUNK) / file.size));
  }
  if (!up) throw new Error("這個檔是空的，請換一個");
  return up;
}
const SD_REF_KINDS = { video: { kind: "refvideo", accept: ".mp4,.webm,.mov,video/mp4,video/webm,video/quicktime", max: 3, mb: 200, add: "選影片" },
  audio: { kind: "refaudio", accept: ".mp3,.wav,.flac,.ogg,.m4a,audio/*", max: 3, mb: 50, add: "選聲音" } };
function sdRefFiles(n, what, onChange) {
  const K = SD_REF_KINDS[what];
  let items = [];
  const node = el("div", "sd-refs");
  const input = el("input");
  input.type = "file";
  input.accept = K.accept;
  input.multiple = true;
  input.hidden = true;
  const add = el("button", "btn sm", K.add);
  add.type = "button";
  add.onclick = () => input.click();
  const draw = () => {
    add.hidden = items.length >= K.max;
    node.replaceChildren(input, ...items.map((x) => x.node), add);
  };
  const put = async (file) => {
    if (file.size > K.mb << 20) { toast(`一個檔最大${K.mb} MB`, "bad"); return; }
    const it = { up: "", busy: true, node: el("div", "sd-ref") };
    const nm = el("span", "sd-ref-n", file.name);
    nm.dataset.i18nSkip = "";
    const st = el("span", "small muted", "上傳中…");
    const x = el("button", "link-btn", "拿掉");
    x.type = "button";
    x.onclick = () => { items = items.filter((y) => y !== it); draw(); onChange?.(); };
    it.node.append(nm, st, x);
    items.push(it);
    draw();
    onChange?.();
    try {
      const up = await sdMediaUp(n.id, K.kind, file, (p) => { st.textContent = `${Math.floor(p * 100)}%`; }, () => items.includes(it));
      if (!up) return;
      it.up = up;
      st.textContent = "已上傳";
    } catch (ex) { st.textContent = ex.message; st.className = "small bad-t"; }
    it.busy = false;
    onChange?.();
  };
  input.onchange = (e) => {
    const fs = [...e.currentTarget.files].slice(0, K.max - items.length);
    e.currentTarget.value = "";
    fs.forEach(put);
  };
  draw();
  return { node, value: () => items.filter((x) => x.up).map((x) => x.up), busy: () => items.some((x) => x.busy),
    clear: () => { items = []; draw(); } };
}

/* ---- LoRA：挑這台LoRA資料夾裡的檔、設強度、可以疊好幾個；管理員可以匯入、刪除、開資料夾 */
function sdLoraBox(n, onChange) {
  const box = el("div", "sd-loras");
  let have = [];
  let picked = [];
  let loaded = false;
  const list = el("div", "sd-lora-list");
  const addSel = el("select");
  addSel.setAttribute("aria-label", "要加的LoRA");
  const add = el("button", "btn sm", "加上");
  add.type = "button";
  const addRow = el("div", "slot-actions");
  addRow.append(addSel, add);
  const tools = el("div", "slot-actions");
  const note = el("div", "assume", "LoRA要跟模型同一家族才有用（例：FLUX的LoRA只能配FLUX、SD1.5的只能配SD1.5）。強度直接填0～1.5，1是原本的力道；點名稱可以先關掉、再點一次打開。");
  box.append(list, addRow, note, tools);
  const paint = () => {
    list.replaceChildren(...picked.map((p, i) => {
      const r = el("div", "sd-lora");
      const nm = el("button", "sd-lora-n");
      nm.type = "button";
      const nmText = el("span", "mono small", p.name);
      nmText.dataset.i18nSkip = "";
      const nmState = el("span", "chip");
      nm.append(nmState, nmText);
      const w = numInput(p.weight);
      w.max = "1.5"; w.step = "0.05";
      w.setAttribute("aria-label", `${p.name} 的強度`);
      const show = () => {
        nm.setAttribute("aria-pressed", String(!p.off));
        nm.title = p.off ? "點一下打開" : "點一下先關掉，不用拿掉";
        nmState.textContent = p.off ? "關" : "開";
        w.disabled = !!p.off;
      };
      show();
      nm.onclick = () => { p.off = !p.off; show(); onChange?.(); };
      w.oninput = (e) => { p.weight = Math.max(0, Math.min(1.5, Number(e.target.value) || 0)); onChange?.(); };
      w.onchange = (e) => { e.target.value = String(p.weight); };
      const x = el("button", "link-btn", "拿掉");
      x.type = "button";
      x.onclick = () => { picked.splice(i, 1); paint(); onChange?.(); };
      r.append(nm, w, x);
      return r;
    }));
    const left = have.filter((h) => !picked.some((p) => p.name === h.name));
    addSel.replaceChildren(...left.map((h) => { const o = el("option", null, `${h.name}（${fmt(h.size_gib, 2)} GiB）`); o.value = h.name; return o; }));
    addRow.hidden = !left.length || picked.length >= 8;
    note.hidden = !have.length;
  };
  add.onclick = () => { if (addSel.value) { picked.push({ name: addSel.value, weight: 1 }); paint(); onChange?.(); } };
  const reload = async () => {
    try { have = (await api(`/api/node/${n.id}/sd/loras`)).items || []; } catch (_) { have = []; }
    loaded = true;
    picked = picked.filter((p) => have.some((h) => h.name === p.name));
    paint();
    tools.replaceChildren();
    if (!have.length) tools.appendChild(el("span", "small muted", isAdmin() ? "這台還沒有LoRA，可以匯入.safetensors檔。" : "這台還沒有LoRA，要用請找管理員匯入。"));
    if (isAdmin()) {
      const pick = el("input");
      pick.type = "file";
      pick.accept = ".safetensors";
      pick.hidden = true;
      const up = el("button", "btn sm", "匯入LoRA");
      up.type = "button";
      const prog = el("span", "small muted");
      up.onclick = () => pick.click();
      pick.onchange = async (e) => {
        const input = e.currentTarget;
        const f = input.files[0];
        input.value = "";
        if (!f) return;
        up.disabled = true;
        try {
          await sdUpload(n.id, "lora", f, (a, b) => { prog.textContent = `${Math.floor((a / b) * 100)}%`; });
          toast(`已匯入 ${f.name}`, "ok");
          prog.textContent = "";
          await reload();
        } catch (ex) { prog.textContent = ""; toast("匯入失敗：" + ex.message, "bad"); } finally { up.disabled = false; }
      };
      const open = el("button", "btn sm", "開啟LoRA資料夾");
      open.type = "button";
      open.onclick = async () => {
        try { await api(`/api/node/${n.id}/sd/folder/open`, { method: "POST", body: { which: "lora" } }); } catch (ex) {
          if (ex.data?.path) sdFolderOpen(n.id, { can_open: false, path: ex.data.path }); else toast(ex.message, "bad");
        }
      };
      const del = el("button", "btn sm", "刪除LoRA");
      del.type = "button";
      del.hidden = !have.length;
      del.onclick = () => {
        const sel = selectInput(have.map((h) => [h.name, h.name]));
        modal({ title: "從這台刪除LoRA", bodyNode: fieldBox("要刪的LoRA", sel, "檔案會從這台的LoRA資料夾刪除，救不回來"), confirmText: "刪除",
          danger: true, hasInput: true, onConfirm: async () => {
            try { await api(`/api/node/${n.id}/sd/lora/delete`, { method: "POST", body: { name: sel.value } }); } catch (ex) { toast(ex.message, "bad"); return; }
            await reload();
            onChange?.();
          } });
      };
      tools.append(pick, up, open, del, prog);
    }
  };
  reload();
  return {
    node: box,
    value: () => picked.filter((p) => p.weight > 0 && !p.off).map((p) => ({ name: p.name, weight: p.weight })),
    saved: () => picked.map((p) => ({ name: p.name, weight: p.weight, off: !!p.off })),
    // 清單還沒讀回來時先照收，讀回來再拿掉這台已經沒有的
    set: (arr) => {
      picked = (Array.isArray(arr) ? arr : []).filter((p) => p && (!loaded || have.some((h) => h.name === p.name)))
        .map((p) => ({ name: String(p.name), weight: Math.max(0, Math.min(1.5, Number(p.weight) || 0)), off: !!p.off }));
      paint();
    },
  };
}

const SD_COUNT_MAX = 20;
const SD_REMOTE_COUNT_MAX = 8;
// 權重放哪裡：只有插獨立顯示卡的機器才有得選
const SD_PLACES = [["auto", "自動：放不下才分出去"], ["gpu", "只用獨立顯示卡（最快）"], ["split", "文字編碼器放系統記憶體"], ["ram", "全部放系統記憶體（最慢）"]];
const SD_EDIT_LABEL = { both: "能畫也能改圖", only: "只能改圖", draw: "只能畫圖" };

function sdModelLabel(m) {
  if (m.remote) return `${m.title}（遠端・${m.remote.kind_name}・${originText(m)}）`;
  const what = m.kind === "image" && SD_EDIT_LABEL[m.edit] ? SD_EDIT_LABEL[m.edit] : SD_KIND[m.kind];
  return `${m.title}（${what}${m.internal ? "・手動組" : ""}・${originText(m)}${m.engine_old ? "・需要較新版畫圖引擎" : ""}）`;
}

// 遠端畫圖服務在模型選單裡長得跟本機模型一樣；只畫圖，A1111吃一張參考圖，OpenAI相容不吃
const sdRemoteModel = (s) => ({ id: "remote:" + s.id, remote: s, kind: "image", title: s.name + (s.model ? `・${s.model}` : ""),
  edit: "draw", cn_origin: s.cn_origin, ready: true, defaults: { width: 1024, height: 1024, steps: 20, cfg: 7, sampler: "euler" } });

// 產出編號：本機代理的是8碼，遠端畫圖服務（存在主控台）的是12碼
const sdIsRemoteJob = (jid) => /^[0-9a-f]{12}$/.test(jid);
const sdJobUrl = (nid, jid) => (sdIsRemoteJob(jid) ? `/api/sdremote/jobs/${jid}` : `/api/node/${nid}/sd/jobs/${jid}`);

// 表單內容記在這個瀏覽器：每台機器、畫圖與影片各一份；參考圖不記（太大，也不該留在瀏覽器裡）
const SD_FORM_FIELDS = ["model", "prompt", "negative", "ratio", "res", "cw", "ch", "aspect", "vres", "secs", "steps", "cfg", "seed",
  "sampler", "fps", "count", "strength", "loras", "place"];
const sdFormKey = (nid, kind) => `xconsole-sdform:${nid}:${kind || "all"}`;
function sdFormLoad(nid, kind) {
  try {
    const v = JSON.parse(localStorage.getItem(sdFormKey(nid, kind)) || "null");
    if (!v || typeof v !== "object" || Array.isArray(v)) return null;
    return Object.fromEntries(SD_FORM_FIELDS.filter((k) => typeof v[k] === "string" && v[k].length <= 2000).map((k) => [k, v[k]]));
  } catch (_) { return null; }
}
function sdFormSave(nid, kind, v) {
  try { localStorage.setItem(sdFormKey(nid, kind), JSON.stringify(v)); } catch (_) { /* 無痕或存滿：下次回來用預設值 */ }
}

// 沒有模型時：直接列這台跑得動的推薦（每顆都有下載鈕），不要讓人走到死路
function sdNoModel(n, rec, kind, redraw, toRec) {
  const box = el("div", "stack");
  const items = rec.items.filter((x) => x.kind === kind && x.plans.length)
    .sort((a, b) => ({ smooth: 0, ok: 1, no: 2, unknown: 3 }[a.level] - { smooth: 0, ok: 1, no: 2, unknown: 3 }[b.level]) || a.order - b.order);
  box.appendChild(el("p", "small muted", isAdmin() ? `這台還沒有下載好的${kind === "video" ? "影片" : "畫圖"}模型。照這台的記憶體挑好了，按下載就能用：`
    : `這台還沒有下載好的${kind === "video" ? "影片" : "畫圖"}模型，請管理員從下面挑一顆下載：`));
  const list = el("div", "rec-list sd-list");
  items.slice(0, 3).forEach((it) => list.appendChild(sdRow(n, rec, it, redraw, (id) => { S.sdModel = id; redraw(); })));
  box.appendChild(list);
  if (isAdmin()) {
    const all = el("button", "btn sm", "查看全部");
    all.onclick = toRec;
    const row = el("div", "slot-actions");
    row.append(el("span", "spacer"), all);
    box.appendChild(row);
  }
  return box;
}

function sdGen(n, rec, redraw, toRec, kind) {
  const root = el("div", "stack");
  const wrap = el("div", "grid pair sd-gen");
  const ready = rec.sd_cli ? rec.models.filter((m) => m.ready && (!kind || m.kind === kind)) : [];
  const choices = [...ready, ...(kind === "video" ? [] : (rec.remote || []).map(sdRemoteModel))];
  const left = card("產生", rec.sd_cli ? "" : "還沒安裝畫圖引擎");
  const right = card("結果");
  wrap.append(left, right);
  const out = el("div", "sd-out");
  right.append(out);
  if (!rec.sd_cli) {
    const w = el("div", "note warn");
    w.appendChild(document.createTextNode("這台還沒安裝 stable-diffusion.cpp。"));
    if (isAdmin()) {
      const b = el("button", "btn sm primary", "一鍵安裝");
      b.onclick = () => openEngineBuild(n.id, "sd", redraw);
      w.appendChild(b);
    } else w.appendChild(document.createTextNode("請找管理員安裝。"));
    left.appendChild(w);
  } else if (!ready.length) left.appendChild(sdNoModel(n, rec, kind || "image", redraw, toRec));
  const saved = sdFormLoad(n.id, kind);
  const first = [S.sdModel, saved?.model].find((id) => choices.some((m) => m.id === id));
  const fModel = el("select");
  [["這台的模型", ready], ["遠端畫圖服務", choices.filter((m) => m.remote)]].forEach(([label, ms]) => {
    if (!ms.length) return;
    const g = el("optgroup");
    g.label = label;
    ms.forEach((m) => { const o = el("option", null, sdModelLabel(m)); o.value = m.id; g.appendChild(o); });
    fModel.appendChild(g);
  });
  if (first) fModel.value = first;
  const fPrompt = el("textarea");
  fPrompt.placeholder = kind === "video" ? "想要的畫面與動作。例：一隻橘貓在草地上追蝴蝶，鏡頭跟著移動，陽光明亮，電影感"
    : "想要的畫面，中文英文都可以。例：雪地裡的一隻紅狐狸，清晨的光，照片風格";
  fPrompt.maxLength = 2000;
  const fNeg = el("textarea", "short");
  fNeg.placeholder = "不要出現的內容（選填）。例：blurry, text, watermark";
  fNeg.maxLength = 1000;
  const fSteps = numInput(null);
  const fCfg = numInput(null);
  const fSeed = numInput(-1);
  fSeed.min = "-1";
  fSeed.step = "1";
  const fSampler = selectInput(["euler", "euler_a", "heun", "dpm2", "dpm++2s_a", "dpm++2m", "dpm++2mv2", "ipndm", "ipndm_v", "lcm", "ddim_trailing", "tcd"].map((x) => [x, x]));
  const fCount = selectInput([...Array(SD_COUNT_MAX).keys()].map((x) => [String(x + 1), `${x + 1} 張`]));
  // 畫幅：圖片＝比例＋清晰度（或自訂寬高）；影片＝比例＋480P／720P（或自訂）
  const fRatio = selectInput(IMG_SIZES.map(([k]) => [k, k]), "1:1");
  const fRes = selectInput([...IMG_RES.map(([k]) => [k, k]), ["custom", "自訂寬高"]], "1K");
  const fAspect = selectInput(VID_ASPECTS, "16:9");
  const fVres = selectInput([["480", "480P"], ["720", "720P"]], "480");
  const fW = numInput(1024);
  const fH = numInput(1024);
  fW.setAttribute("aria-label", "寬");
  fH.setAttribute("aria-label", "高");
  const custom = el("div", "sd-wh");
  custom.append(fW, el("span", "muted", "×"), fH);
  const sizeRow = el("div", "sd-size");
  const sizeNote = el("div", "assume");
  const sizeBox = fieldBox("畫幅", sizeRow);
  sizeBox.appendChild(sizeNote);
  const fSecs = numInput(2);
  fSecs.min = "1"; fSecs.max = String(VID_MAX_SECS); fSecs.step = "1";
  const secsNote = el("div", "assume");
  const secsBox = fieldBox("長度（秒）", fSecs);
  secsBox.appendChild(secsNote);
  const fFps = numInput(24);
  const fpsBox = fieldBox("每秒格數", fFps);
  // 圖片：picsA＝參考圖（一般模型一張、改圖與多圖參考最多4張）；picsB＝影片的最後一格（只有支援首尾幀的模型）
  const picsA = sdPicks(1, () => { syncSize(); syncGo(); checkAdmit(); remember(); });
  const picsB = sdPicks(1, () => { syncGo(); });
  const picsABox = fieldBox("參考圖（選填）", picsA.node, "");
  dropTarget(kind === "video" ? "當影片的第一格畫面" : "當參考圖", (files) => {
    if (picsABox.hidden) { toast("這顆模型不吃參考圖，換一顆能改圖或圖生影片的模型再拖進來", "bad"); return; }
    picsA.put(files.filter((f) => PIC_TYPES.includes(f.type)));
  });
  const picsBBox = fieldBox("最後一格畫面（選填）", picsB.node, "影片會從第一格演到這一格");
  const fStrength = numInput(0.75);
  fStrength.min = "0.05"; fStrength.max = "1"; fStrength.step = "0.05";
  const strengthBox = fieldBox("重繪強度", fStrength, "0.3 左右只改細節，0.8 以上幾乎重畫");
  const lora = sdLoraBox(n, () => { checkAdmit(); remember(); });
  const loraBox = fieldBox("LoRA（選填）", lora.node);
  const countBox = fieldBox("張數", fCount, "同一組設定一次產幾張，種子依序加一");
  const negBox = fieldBox("不要出現的內容", fNeg);
  const stepsBox = fieldBox("步數", fSteps, "清單的預設通常就是最佳值");
  const stepPick = el("div", "sd-steps");
  stepsBox.insertBefore(stepPick, stepsBox.lastChild);
  const fPlace = selectInput(SD_PLACES, "auto");
  const placeBox = fieldBox("權重放哪裡", fPlace, "顯示卡記憶體不夠時，可以把模型的一部分留在系統記憶體，用時間換空間");
  const hasCard = n.state?.pools?.memory_model === "discrete" && (n.state.pools.gpus || []).length > 0;
  const refV = sdRefFiles(n, "video", () => syncGo());
  const refA = sdRefFiles(n, "audio", () => syncGo());
  const refVBox = fieldBox("參考影片（選填，最多3段）", refV.node, "照這幾段的動作與運鏡拍；每段只看前15秒");
  const refABox = fieldBox("參考聲音（選填，最多3段）", refA.node, "照這幾段的人聲或音樂產生聲音；每段只聽前15秒");
  const cfgBox = fieldBox("引導強度", fCfg, "越大越照提示詞畫；選模型時已填好這顆適合的值");
  const seedBox = fieldBox("種子", fSeed, "-1＝隨機；同種子同設定會產出同一張");
  const samplerBox = fieldBox("取樣方法", fSampler);
  const fr = el("div", "form-row");
  fr.append(countBox, secsBox, fpsBox, stepsBox, cfgBox, seedBox, samplerBox, placeBox);
  const admit = el("div", "sd-admit small");
  const err = el("div");
  const go = el("button", "btn primary", "產生");
  const goWhy = el("p", "small warn-t sd-go-why");
  goWhy.hidden = true;
  const row = el("div", "slot-actions");
  row.append(admit, el("span", "spacer"), go);
  const foot = el("div", "sd-foot");
  foot.append(err, row, goWhy);
  const form = el("div", "sd-form");
  if (choices.length) {
    form.append(fieldBox("模型", fModel), fieldBox("提示詞", fPrompt), negBox, picsABox, picsBBox, refVBox, refABox, strengthBox, sizeBox, fr, loraBox);
    left.append(form, foot);
  }

  const model = () => choices.find((m) => m.id === fModel.value);
  const refMode = (m) => m?.defaults?.image === "ref";
  const hd = (m) => !!m?.caps?.hd;
  const dims = () => {
    const m = model();
    const pics = picsA.list();
    if (m?.kind === "video") return vidDims(fAspect.value, fVres.value === "720" && hd(m) ? "720" : "480", pics[0]?.ar, fW.value, fH.value);
    if (pics[0]?.ar) return refDims(pics[0].ar);
    return imgDims(fRatio.value, fRes.value, fW.value, fH.value);
  };
  const frames = () => vidFrames(fSecs.value, Number(fFps.value) || model()?.defaults?.fps || 24, model()?.defaults?.frame_step || 8);
  const syncSize = () => {
    const m = model();
    if (!m) return;
    const video = m.kind === "video";
    const followRef = !video && picsA.list().length > 0;
    const isCustom = video ? fAspect.value === "custom" : fRes.value === "custom";
    sizeRow.replaceChildren(...(followRef ? [el("span", "small muted", "跟著參考圖的比例")]
      : video ? [fAspect, fVres, ...(isCustom ? [custom] : [])] : [fRatio, fRes, ...(isCustom ? [custom] : [])]));
    [fW, fH].forEach((x) => { x.min = "256"; x.max = video ? "1280" : "4096"; x.step = video ? "32" : "64"; });
    const [w, h] = dims();
    const notes = [`實際尺寸 ${w}×${h}`];
    if (!video && !followRef && imgSlowNote(w, h)) notes.push(imgSlowNote(w, h));
    if (isCustom && !followRef) notes.push(`寬高會自動取${video ? 32 : 64}的倍數，範圍 256～${video ? 1280 : 4096}`);
    if (video && fAspect.value === "orig" && !picsA.list().length) notes.push("還沒選第一格畫面，先照 16:9；選了圖就照圖的比例");
    if (video && fVres.value === "720" && !hd(m)) notes.push("這顆只支援480P");
    sizeNote.textContent = notes.join("。");
    if (video) {
      const f = frames();
      const fps = Number(fFps.value) || 24;
      secsNote.textContent = `約 ${((f - 1) / fps).toFixed(1)} 秒（${f} 格）。影片產得比較慢，秒數加倍，時間和記憶體也跟著明顯增加。`
        + (/wan/i.test(`${m.catalog || ""} ${m.title}`) && vidSecs(fSecs.value) > 5 ? "Wan 模型照 5 秒左右訓練，超過 5 秒畫面可能變差。" : "");
    }
  };
  // 產生鈕：試算不夠、正在產、或這顆一定要圖卻還沒選圖，都先停用，並寫出為什麼
  const gate = { admit: true, busy: false };
  const syncGo = () => {
    const m = model();
    const need = !!m?.defaults?.needs_image && !picsA.list().length;
    const old = !!m?.engine_old;
    const upping = refV.busy() || refA.busy();
    go.disabled = gate.busy || !gate.admit || need || old || upping;
    goWhy.hidden = !need && !old && !upping;
    if (upping) goWhy.textContent = "參考素材還在上傳，傳完就能產生";
    if (old) goWhy.textContent = "這台的畫圖引擎太舊，讀不懂這顆：請管理員到「模型 › 推理引擎」按「更新畫圖引擎」";
    else if (need) goWhy.textContent = m.edit === "only" ? "這顆只能改圖：先選一張要修改的圖片" : refMode(m) ? "這顆要先選至少一張參考圖" : "這顆要先選一張圖片當第一格畫面";
  };
  const setBusy = (on) => { gate.busy = on; syncGo(); };
  const remember = () => {
    if (!model()) return;
    sdFormSave(n.id, kind, { model: fModel.value, prompt: fPrompt.value, negative: fNeg.value, ratio: fRatio.value, res: fRes.value,
      cw: fW.value, ch: fH.value, aspect: fAspect.value, vres: fVres.value, secs: fSecs.value, steps: fSteps.value, cfg: fCfg.value,
      seed: fSeed.value, sampler: fSampler.value, fps: fFps.value, count: fCount.value, strength: fStrength.value,
      loras: JSON.stringify(lora.saved()), place: fPlace.value });
  };
  left.addEventListener("input", remember);
  left.addEventListener("change", remember);
  // keep：剛還原過上次的設定或「用同樣的設定」，只調欄位顯示，不把數值蓋回模型預設
  const applyDefaults = (m, keep) => {
    if (!m) return;
    const d = m.defaults || {};
    const video = m.kind === "video";
    const remote = m.remote;
    const caps = m.caps || {};
    if (!keep) {
      fSteps.value = d.steps ?? 20;
      fCfg.value = d.cfg ?? 1;
      fSampler.value = d.sampler || "euler";
      fFps.value = d.fps || 24;
      if (video) fSecs.value = d.frames && d.fps ? Math.max(1, Math.round((d.frames - 1) / d.fps)) : 2;
      // 照模型訓練的尺寸：SD 1.5這類512的小模型用1K會畫出重複、變形的圖
      else if (!remote && d.width && d.height) fRes.value = d.width * d.height <= 512 * 512 ? "0.5K" : "1K";
    }
    if (video) {
      [...fAspect.options].forEach((o) => { o.hidden = o.value === "orig" && !caps.i2v; });
      if (fAspect.value === "orig" && !caps.i2v) fAspect.value = "16:9";
      [...fVres.options].forEach((o) => { o.disabled = o.value === "720" && !hd(m); });
      if (!hd(m)) fVres.value = "480";
    }
    if (remote && Number(fCount.value) > SD_REMOTE_COUNT_MAX) fCount.value = String(SD_REMOTE_COUNT_MAX);
    [...fCount.options].forEach((o) => { o.hidden = o.disabled = !!remote && Number(o.value) > SD_REMOTE_COUNT_MAX; });
    const presets = Array.isArray(d.step_presets) ? d.step_presets : [];
    stepPick.hidden = !presets.length;
    fSteps.hidden = presets.length > 0;
    if (presets.length && !presets.includes(Number(fSteps.value))) fSteps.value = d.steps;
    stepPick.replaceChildren(...presets.map((x, i) => {
      const b = el("button", "btn sm toggle", i ? `${x} 步` : `${x} 步（快速）`);
      b.type = "button";
      b.setAttribute("aria-pressed", String(Number(fSteps.value) === x));
      b.onclick = () => {
        fSteps.value = String(x);
        stepPick.querySelectorAll("button").forEach((y) => y.setAttribute("aria-pressed", String(y === b)));
        remember();
      };
      return b;
    }));
    placeBox.hidden = !hasCard || !!remote;
    refVBox.hidden = refABox.hidden = !caps.refs_av;
    if (!caps.refs_av) { refV.clear(); refA.clear(); }
    secsBox.hidden = fpsBox.hidden = !video;
    countBox.hidden = video;
    loraBox.hidden = !!remote;
    negBox.hidden = remote?.kind === "openai";
    stepsBox.hidden = cfgBox.hidden = seedBox.hidden = samplerBox.hidden = remote?.kind === "openai";
    // 圖片的用法照模型：改圖（Qwen-Image-Edit、FLUX.2 klein）、多圖參考（H3）走參考圖；其他是起始畫面／重繪
    const ref = refMode(m);
    const must = !!d.needs_image;
    const opt = must ? "" : "（選填）";
    const takesPic = remote ? remote.img2img : !video || caps.i2v;
    picsA.setMax(ref ? (video ? 9 : 4) : 1);
    picsABox.hidden = !takesPic;
    picsABox.querySelector("label.field").textContent = ref ? (video ? `參考圖（1～9張）${opt}` : `要改的圖（最多4張）${opt}`)
      : video ? `第一格畫面${opt}` : `參考圖${opt}`;
    const hint = picsABox.querySelector(".assume") || picsABox.appendChild(el("div", "assume"));
    hint.textContent = ref ? (video ? "影片裡會出現這些圖的人物、商品或場景" : "照提示詞改圖：換背景、改顏色、改圖裡的文字、加減東西；第一張決定比例")
      : video ? "從這張圖開始，照提示詞接著往下演" : "在這張圖上面照提示詞重畫";
    if (must) hint.textContent += "。這顆一定要先選圖";
    picsBBox.hidden = !(video && caps.end_frame);
    if (picsBBox.hidden) picsB.set([]);
    if (!takesPic) picsA.set([]);
    picsChanged();
    syncSize();
    syncGo();
  };
  const picsChanged = () => {
    const m = model();
    strengthBox.hidden = !m || m.kind === "video" || refMode(m) || !picsA.list().length || m.remote?.kind === "openai";
    go.textContent = m?.kind === "video" ? "產生影片" : refMode(m) && picsA.list().length ? "修改圖片" : "產生圖片";
  };
  const params = () => {
    const m = model();
    const [w, h] = dims();
    const pics = picsA.list();
    const p = { prompt: fPrompt.value.trim(), negative: fNeg.value.trim(), width: w, height: h,
      steps: Number(fSteps.value), cfg: Number(fCfg.value), seed: Number(fSeed.value), sampler: fSampler.value };
    if (m.remote) p.service = m.remote.id; else p.model = m.id;
    if (m.kind === "video") Object.assign(p, { frames: frames(), fps: Number(fFps.value) || 24 });
    else p.count = Number(fCount.value);
    if (pics.length && refMode(m)) p.ref_images = pics.map(sdPicUrl);
    else if (pics.length) {
      p.init_image = sdPicUrl(pics[0]);
      if (m.kind === "image") p.strength = Number(fStrength.value);
    }
    if (m.kind === "video" && picsB.list().length && pics.length) p.end_image = sdPicUrl(picsB.list()[0]);
    if (!m.remote && lora.value().length) p.loras = lora.value();
    if (!placeBox.hidden && fPlace.value !== "auto") p.place = fPlace.value;
    if (refV.value().length) p.ref_videos = refV.value();
    if (refA.value().length) p.ref_audios = refA.value();
    return p;
  };
  // 試算：換模型、尺寸、長度、LoRA時問代理一次（產的時候還會再算一次，這裡只是先讓人知道夠不夠）
  let admitSeq = 0;
  const checkAdmit = async () => {
    const m = model();
    if (!m) return;
    picsChanged();
    const seq = ++admitSeq;
    if (m.remote) {
      admit.className = "sd-admit small muted";
      admit.textContent = "遠端服務：在對方的機器上產生，不佔這台的記憶體";
      gate.admit = true;
      syncGo();
      return;
    }
    const p = params();
    admit.textContent = "試算記憶體中…";
    admit.className = "sd-admit small muted";
    let r;
    try {
      r = await api(`/api/node/${n.id}/sd/admit`, { method: "POST", body: { model: p.model, width: p.width, height: p.height, frames: p.frames,
        fps: p.fps, loras: p.loras, place: p.place } });
    } catch (ex) { if (seq === admitSeq) admit.textContent = ex.message; return; }
    if (seq !== admitSeq) return;
    const pool = r.pools.unified || r.pools.vram || r.pools.ram;
    admit.className = "sd-admit small " + (r.allow ? (r.warnings.length ? "warn-t" : "ok-t") : "bad-t");
    admit.textContent = r.allow
      ? `${r.warnings.length ? "記憶體勉強夠" : "記憶體夠"}：這次約要 ${fmt(r.need_gib, 0)} GiB${r.measured ? "（依實測）" : "（估算）"}，產的時候最少還剩 ${fmt(pool.worst)} GiB，系統要留 ${fmt(pool.floor, 0)} GiB${r.warnings.length ? "。" + r.warnings.join("；") : ""}`
      : r.reasons.join("；");
    gate.admit = r.allow;
    syncGo();
    if (!r.allow && m.kind === "image" && !picsA.list().length) offerSmaller(p, seq);
  };
  // 畫圖放不下：同比例往小試，找到放得下的尺寸就給一顆鈕直接換，不要只叫人自己猜要改多小
  const offerSmaller = async (p, seq) => {
    for (const k of [0.75, 0.5]) {
      const w = Math.max(256, Math.round((p.width * k) / 64) * 64);
      const h = Math.max(256, Math.round((p.height * k) / 64) * 64);
      let r;
      try {
        r = await api(`/api/node/${n.id}/sd/admit`, { method: "POST", body: { model: p.model, width: w, height: h, loras: p.loras, place: p.place } });
      } catch { return; }
      if (seq !== admitSeq) return;
      if (!r.allow) continue;
      const b = el("button", "btn sm primary", `改用 ${w}×${h}（放得下）`);
      b.onclick = () => {
        fRes.value = "custom";
        fW.value = w;
        fH.value = h;
        sizeChanged();
      };
      admit.append(" ", b);
      return;
    }
  };
  const sizeChanged = () => { syncSize(); checkAdmit(); };
  fPlace.onchange = checkAdmit;
  fModel.onchange = (e) => { S.sdModel = e.target.value; applyDefaults(model()); checkAdmit(); };
  [fRatio, fRes, fAspect, fVres].forEach((x) => { x.onchange = sizeChanged; });
  [fW, fH, fSecs, fFps].forEach((x) => { x.onchange = sizeChanged; });
  go.onclick = async () => {
    errNote(err, "");
    setBusy(true);
    const m = model();
    // 中文提示詞：這台有執行中的對話模型就先翻成英文（多數畫圖、影片模型看英文效果最好），翻好的放回框裡讓人看得到
    if (/[㐀-鿿]/.test(fPrompt.value) && !m.remote) {
      const chat = (n.state?.slots || []).find((x) => isLlm(x) && x.busy && (x.caps || ["文字"]).includes("文字"));
      if (chat) {
        const zh = fPrompt.value;
        go.textContent = "翻譯提示詞中…";
        try {
          const o = await api(`/api/node/${n.id}/chat/${chat.id}`, { method: "POST", body: { stream: false, max_tokens: 300, temperature: 0.2,
            messages: [{ role: "system", content: "You write prompts for " + (m.kind === "video" ? "text-to-video" : "text-to-image")
              + " models. Rewrite the user's request as ONE concise English prompt made of comma-separated descriptive phrases "
              + "(subject, setting, style, lighting, camera). Output only the prompt." }, { role: "user", content: zh }] } });
          const en = String(o.choices?.[0]?.message?.content || "").replace(/^["'「]|["'」]$/g, "").split("\n").find((x) => x.trim()) || "";
          if (en.trim().length >= 3) { fPrompt.value = en.trim(); remember(); toast("已把中文提示詞翻成英文（原文：" + zh.slice(0, 40) + "）", "ok"); }
        } catch (_) { /* 翻不了就用原文 */ }
      } else toast("這台沒有執行中的對話模型，提示詞照中文送出；FLUX、LTX 這類模型看英文效果比較好", "warn");
      picsChanged();
    }
    let r;
    try { r = await api(m.remote ? "/api/sdremote/generate" : `/api/node/${n.id}/sd/generate`, { method: "POST", body: params() }); } catch (ex) {
      errNote(err, ex.data?.admit ? ex.data.admit.reasons.join("；") : ex.message);
      setBusy(false);
      return;
    }
    wall.reload();
    watchGen(n, r.id, out, ctl);
  };

  // 「用同樣的設定」：模型換回去、全部參數照這件填回來（畫幅對不到比例就改成自訂寬高）
  const setSize = (m, w, h) => {
    if (m.kind === "video") {
      const hit = VID_ASPECTS.flatMap(([a]) => ["480", "720"].map((v) => [a, v])).find(([a, v]) => a !== "orig" && a !== "custom"
        && String(vidDims(a, v)) === `${w},${h}`);
      if (hit) { fAspect.value = hit[0]; fVres.value = hit[1]; } else { fAspect.value = "custom"; fW.value = w; fH.value = h; }
      return;
    }
    const hit = IMG_SIZES.flatMap(([a]) => IMG_RES.map(([v]) => [a, v])).find(([a, v]) => String(imgDims(a, v)) === `${w},${h}`);
    if (hit) { fRatio.value = hit[0]; fRes.value = hit[1]; } else { fRes.value = "custom"; fW.value = w; fH.value = h; }
  };
  const restoreSaved = (v) => {
    if (typeof v.prompt === "string") fPrompt.value = v.prompt;
    if (typeof v.negative === "string") fNeg.value = v.negative;
    if (v.model !== fModel.value) return;              // 參數是那顆模型的；換了模型就用新模型的預設
    const num = (x) => typeof x === "string" && x.trim() !== "" && Number.isFinite(Number(x));
    const opt = (sel, x) => { if ([...sel.options].some((o) => o.value === x && !o.disabled && !o.hidden)) sel.value = x; };
    [[fRatio, v.ratio], [fRes, v.res], [fAspect, v.aspect], [fVres, v.vres], [fSampler, v.sampler], [fCount, v.count], [fPlace, v.place]].forEach(([s, x]) => opt(s, x));
    [[fW, v.cw], [fH, v.ch], [fSecs, v.secs], [fSteps, v.steps], [fCfg, v.cfg], [fSeed, v.seed], [fFps, v.fps], [fStrength, v.strength]]
      .forEach(([i, x]) => { if (num(x)) i.value = x; });
    try { lora.set(JSON.parse(v.loras || "[]")); } catch (_) { /* 舊版存的沒有LoRA */ }
  };
  const reuse = async (j) => {
    if (choices.some((m) => m.id === j.model)) { fModel.value = j.model; S.sdModel = j.model; applyDefaults(model()); }
    const m = model();
    fPrompt.value = j.prompt;
    fNeg.value = j.negative || "";
    fSeed.value = j.seed;
    setSize(m, j.width, j.height);
    fSteps.value = j.steps;
    fCfg.value = j.cfg;
    if (j.sampler) fSampler.value = j.sampler;
    if (j.frames) { fFps.value = j.fps; fSecs.value = Math.max(1, Math.round((j.frames - 1) / (j.fps || 24))); }
    fCount.value = String(j.count || 1);
    if (j.strength) fStrength.value = j.strength;
    fPlace.value = SD_PLACES.some(([k]) => k === j.place) ? j.place : "auto";
    refV.clear();
    refA.clear();
    lora.set(j.loras || []);
    picsA.set([]);
    picsB.set([]);
    const base = sdJobUrl(n.id, j.id);
    const get = (path) => api(base + path).then((r) => sdPicB64(r.b64, r.mime)).catch(() => null);
    const firsts = await Promise.all([j.init ? get("/init") : null, ...(j.refs || []).map((_, k) => get(`/ref/${k}`))]);
    picsA.set(firsts.filter(Boolean));
    if (j.end) { const e = await get("/end"); if (e) picsB.set([e]); }
    applyDefaults(m, true);
    remember();
    checkAdmit();
    toast((j.ref_videos || []).length + (j.ref_audios || []).length ? "已帶入這件的設定；參考影片與聲音要重新選檔"
      : "已帶入這件的全部設定（提示詞、畫幅、張數、步數、引導強度、種子、取樣方法、參考圖、LoRA）", "ok");
    left.scrollIntoView({ behavior: "smooth", block: "start" });
  };
  if (choices.length) {
    applyDefaults(model());
    if (saved) { restoreSaved(saved); applyDefaults(model(), true); }
    checkAdmit();
  }

  const ctl = { busy: setBusy, reload: () => wall.reload(),
    reuse: (j) => (j.kind === "lipsync" ? lipReuseFrom(j) : (!kind || j.kind === kind) && choices.some((m) => m.id === j.model) ? reuse : null) };
  const wall = sdWall(n, kind, { reuse: ctl.reuse,
    onDeleted: (jid) => { if (out.dataset.job === jid) sdOutIdle(out); },
    onLoaded: (jobs) => {
      if (out.dataset.job || out.dataset.idle) return;
      const run = jobs.find((j) => j.state === "running" && (!kind || j.kind === kind));
      const last = jobs.find((j) => !kind || j.kind === kind);
      if (run) watchGen(n, run.id, out, ctl);
      else if (last) showJob(n, last, out, ctl);
      else sdOutIdle(out);
    } });
  root.append(wrap, ...(kind === "video" && ready.length ? [ffmpegCard(n)] : []), wall.card);
  wall.reload();
  return root;
}

function sdOutIdle(out) {
  clearTimeout(S.genTimer);
  out.textContent = "";
  delete out.dataset.job;
  out.dataset.idle = "1";
  out.appendChild(el("p", "small muted", "左邊填好按「產生」，進度與結果會出現在這裡；產過的都在下面的作品牆。"));
}

function watchGen(n, jid, out, ctl) {
  clearTimeout(S.genTimer);
  out.textContent = "";
  out.dataset.job = jid;
  delete out.dataset.idle;
  const head = el("div", "small");
  const bar = el("div", "bar");
  const seg = el("div", "seg");
  bar.appendChild(seg);
  const meta = el("div", "small muted mono");
  const stages = el("div", "sd-stages");
  const cancel = el("button", "btn sm", "取消");
  cancel.onclick = async () => { try { await api(`${sdJobUrl(n.id, jid)}/cancel`, { method: "POST", body: {} }); } catch (ex) { toast(ex.message, "bad"); } };
  const top = el("div", "slot-actions");
  top.append(head, el("span", "spacer"), cancel);
  out.append(top, bar, meta, stages);
  ctl.busy(true);
  const tick = async () => {
    if (!out.isConnected || out.dataset.job !== jid) return;
    let j;
    try { j = await api(sdJobUrl(n.id, jid)); } catch (ex) { meta.textContent = "讀不到進度：" + ex.message; S.genTimer = setTimeout(tick, 3000); return; }
    if (!out.isConnected || out.dataset.job !== jid) return;
    const many = (j.count || 1) > 1 ? j.count : 1, at = Math.min(many, Math.max(1, j.img || 1));
    const pct = j.total ? Math.min(100, Math.floor(((at - 1 + j.step / j.total) / many) * 100)) : 0;
    head.textContent = `${j.title}：${j.phase}${many > 1 && j.step ? `　第 ${at}/${many} 張` : ""}${j.step ? `　${j.step}/${j.total} 步` : ""}`;
    seg.style.width = pct + "%";
    sdStages(stages, j);
    // 影片在內顯上要二三十分鐘：直接算出還要多久，不要讓人自己拿每步秒數去乘
    const mins = (sec) => sec < 60 ? `${Math.round(sec)} 秒` : `${Math.floor(sec / 60)} 分 ${Math.round(sec % 60)} 秒`;
    const steps = j.total ? (many - at) * j.total + j.total - j.step : 0;
    const left = j.s_per_it && steps > 0 ? `，大約還要 ${Math.ceil(steps * j.s_per_it / 60)} 分鐘` : "";
    meta.textContent = `${j.width}×${j.height}${j.frames ? `、${j.frames} 格` : ""}、種子 ${j.seed}${j.s_per_it ? `、每步 ${fmt(j.s_per_it, 1)} 秒` : ""}、已經 ${mins(Date.now() / 1000 - j.created)}${left}`
      + (j.offload ? "　權重放系統記憶體（較慢）" : "");
    if (j.state === "running") { S.genTimer = setTimeout(tick, 2000); return; }
    ctl.busy(false);
    const jobs = await ctl.reload();
    showJob(n, (jobs || []).find((x) => x.id === jid) || j, out, ctl);
    if (j.state === "done" && S.sdRec) delete S.sdRec[n.id];       // 實測寫回模型了，推薦列要顯示
  };
  tick();
}

const SD_SECS = (s) => (s < 60 ? `${fmt(s, s < 10 ? 1 : 0)} 秒` : `${Math.floor(s / 60)} 分 ${Math.round(s % 60)} 秒`);
// 各階段花多久：走過的列秒數，正在跑的照開始時間往上加。列數沒變就只改字，不重建
function sdStages(box, j) {
  const rows = (j.stages || []).map((x) => [x.stage, x.secs]);
  if (j.state === "running" && j.stage_at) {
    const secs = Math.max(0, Date.now() / 1000 - j.stage_at), hit = rows.find((r) => r[0] === j.phase);
    if (hit) hit[1] += secs; else rows.push([j.phase, secs]);
  }
  while (box.children.length > rows.length) box.lastChild.remove();
  rows.forEach(([name, secs], i) => {
    let r = box.children[i];
    if (!r) { r = el("div", "sd-stage"); r.append(el("span"), el("b")); box.appendChild(r); }
    const on = j.state === "running" && name === j.phase;
    r.classList.toggle("on", on);
    setText(r.firstChild, name);
    setText(r.lastChild, SD_SECS(secs));
  });
  box.hidden = !rows.length;
}

// 一件作品的規格：自己放進資料夾的檔、接起來的影片沒有步數種子這些欄位，就只寫知道的
function sdJobInfo(j) {
  const t = [j.title];
  if (j.width && j.height) t.push(`${j.width}×${j.height}`);
  if (j.frames) t.push(`${j.frames} 格`);
  if ((j.count || 1) > 1) t.push(`${j.count} 張`);
  if (j.init) t.push(j.kind === "video" ? "從參考圖開始" : `參考圖重繪 ${j.strength}`);
  if ((j.ref_videos || []).length) t.push(`參考影片 ${j.ref_videos.length} 段`);
  if ((j.ref_audios || []).length) t.push(`參考聲音 ${j.ref_audios.length} 段`);
  if (j.steps !== undefined) t.push(`${j.steps} 步`, `引導 ${j.cfg}`, `種子 ${j.seed}`);
  if (j.secs) t.push(SD_SECS(j.secs));
  if (j.peak_gib) t.push(`最高用 ${fmt(j.peak_gib)} GiB`);
  return t.join("・");
}

// 影片直接給播放器網址，瀏覽器自己分段拿，進度條才拖得動
const sdStreamUrl = (nid, j) => `/api/node/${nid}/sd/jobs/${j.id}/file/0`;

// 刪掉一件產出：先問一次（電腦上的檔一起刪、救不回來）。失敗、取消、中斷的也能刪，不然會一直留在作品牆上
function sdConfirmDelete(n, j, done) {
  const shots = j.state === "done" ? (j.outs || []).length || 1 : 0;
  const body = el("p", null, `${shots > 1 ? `這件有${shots}張，會一起刪掉，` : ""}${sdIsRemoteJob(j.id) ? "主控台存的檔案" : "這台電腦作品資料夾裡的檔案"}也一起刪除，刪了救不回來。`);
  modal({ title: "刪除這件作品？", bodyNode: body, confirmText: "刪除", danger: true, onConfirm: async () => {
    try { await api(`${sdJobUrl(n.id, j.id)}/delete`, { method: "POST", body: {} }); } catch (ex) { toast(ex.message, "bad"); return; }
    sdCacheDrop(n.id, j.id);
    done?.();
  } });
}

// 引擎算壞但沒報錯（例：LTX 開 flash attention 全白、聲音滿格）：代理檢查產出後回的問題，每項一行（逐句翻譯）
function sdSuspectNote(probs) {
  const p = el("div", "note warn");
  p.appendChild(el("strong", "", "產出看起來是壞的"));
  [].concat(probs).forEach((t) => p.appendChild(el("div", "", t)));
  p.appendChild(el("div", "small", "這多半是推理引擎在這台算錯，不是提示詞的問題，換描述也不會好；請回報管理者。"));
  return p;
}

async function showJob(n, j, out, ctl) {
  clearTimeout(S.genTimer);
  out.textContent = "";
  out.dataset.job = j.id;
  delete out.dataset.idle;
  const del = el("button", "btn sm danger", "刪除");
  del.onclick = () => sdConfirmDelete(n, j, () => { sdOutIdle(out); ctl.reload(); });
  const info = el("div", "small muted", sdJobInfo(j));
  if (j.state !== "done") {
    out.appendChild(el("p", "note " + (j.state === "failed" ? "bad" : "warn"), j.error || { cancelled: "已取消", interrupted: "代理重啟過，這件沒產完" }[j.state] || j.state));
    out.appendChild(info);
    const acts = el("div", "slot-actions");
    acts.append(el("span", "spacer"), del);
    out.appendChild(acts);
  } else {
    const box = el("div", "sd-media");
    box.appendChild(el("p", "small muted", "讀取中…"));
    if (j.suspect) out.appendChild(sdSuspectNote(j.suspect));
    out.append(box, info);
    // 一次多張：第一張先出來，其他張接著抓；點縮圖換大圖，點大圖開全螢幕
    const count = (j.outs || []).length || 1;
    let first;
    try { first = sdIsVideo(j) ? { mime: "video/", url: sdStreamUrl(n.id, j) } : await sdShot(n.id, j.id, 0, false); } catch (ex) { box.textContent = ex.message; return; }
    if (out.dataset.job !== j.id) return;
    let cur = 0;
    box.textContent = "";
    const media = el(first.mime.startsWith("video") ? "video" : "img");
    media.src = first.url;
    if (media.tagName === "VIDEO") { media.controls = true; media.loop = true; media.preload = "metadata"; media.playsInline = true; } else {
      media.alt = j.prompt;
      media.classList.add("zoomable");
      media.title = "點一下全螢幕看";
      media.onclick = () => sdViewer(n, [...Array(count).keys()].map((i) => ({ job: j, i })), cur, { reuseOf: ctl.reuse });
    }
    box.appendChild(media);
    if (count > 1) {
      const strip = el("div", "sd-strip");
      out.insertBefore(strip, info);
      for (let i = 0; i < count; i++) {
        let sh;
        try { sh = i ? await sdShot(n.id, j.id, i, false) : first; } catch (_) { continue; }     // 少一張不影響其他張
        if (out.dataset.job !== j.id) return;
        const b = el("button", "sd-thumb");
        b.setAttribute("aria-label", `第 ${i + 1} 張`);
        const im = el("img");
        im.src = sh.url;
        im.alt = "";
        b.appendChild(im);
        b.onclick = () => { media.src = sh.url; cur = i; strip.querySelectorAll(".sd-thumb").forEach((x) => x.removeAttribute("aria-current")); b.setAttribute("aria-current", "true"); };
        if (i === 0) b.setAttribute("aria-current", "true");
        strip.appendChild(b);
      }
    }
    const acts = el("div", "slot-actions");
    const dl = el("button", "btn sm", "下載");
    dl.onclick = () => sdDownload(n.id, j, cur);
    acts.appendChild(dl);
    const again = ctl.reuse(j);
    if (again) {
      const b = el("button", "btn sm", "用同樣的設定");
      b.onclick = () => again(j);
      acts.appendChild(b);
    }
    const cp = el("button", "btn sm", "複製提示詞");
    cp.onclick = () => copyText(j.prompt);
    acts.append(cp, el("span", "spacer"), del);
    out.appendChild(acts);
  }
  if ((j.stages || []).length) {
    const st = el("div", "sd-stages");
    sdStages(st, j);
    out.appendChild(st);
  }
  const pr = el("p", "sd-prompt small", j.prompt);
  pr.dataset.i18nSkip = "";
  out.appendChild(pr);
}

/* ---- 作品：縮圖與原檔的Blob網址快取（換批、開檢視器、回到這頁都不必重抓），最多留SD_CACHE_MAX份 */
const SD_CACHE = new Map();
const SD_CACHE_MAX = 80;
function sdShot(nid, jid, i, thumb) {
  const key = `${nid}/${jid}/${i}/${thumb ? "t" : "f"}`;
  if (SD_CACHE.has(key)) {
    const hit = SD_CACHE.get(key);
    SD_CACHE.delete(key);
    SD_CACHE.set(key, hit);
    return hit;
  }
  // 遠端畫圖服務的產出存在主控台，沒有另外縮圖
  const remote = sdIsRemoteJob(jid);
  const url = `${sdJobUrl(nid, jid)}/${thumb && !remote ? "thumb" : "output"}/${i}`;
  const p = (thumb && !remote ? sdThumbQueue(() => api(url)) : api(url)).then((r) => {
    const bin = Uint8Array.from(atob(r.b64), (ch) => ch.charCodeAt(0));
    const blob = new Blob([bin], { type: r.mime });
    return { mime: r.mime, name: r.name, count: r.count || 1, blob, url: URL.createObjectURL(blob) };
  });
  SD_CACHE.set(key, p);
  p.catch(() => SD_CACHE.delete(key));
  while (SD_CACHE.size > SD_CACHE_MAX) {
    const [k, old] = SD_CACHE.entries().next().value;
    SD_CACHE.delete(k);
    old.then((s) => URL.revokeObjectURL(s.url), () => {});
  }
  return p;
}
// 舊作品的縮圖要代理第一次現縮（純Python，大圖要幾秒）：一次只送三張，免得一整批同時排隊逾時
const SD_THUMB_Q = { running: 0, wait: [] };
function sdThumbQueue(fn) {
  return new Promise((ok, bad) => {
    const run = () => {
      SD_THUMB_Q.running++;
      fn().then(ok, bad).finally(() => { SD_THUMB_Q.running--; SD_THUMB_Q.wait.shift()?.(); });
    };
    if (SD_THUMB_Q.running < 3) run(); else SD_THUMB_Q.wait.push(run);
  });
}
function sdCacheDrop(nid, jid) {
  for (const [k, p] of SD_CACHE) {
    if (k.startsWith(`${nid}/${jid}/`)) { SD_CACHE.delete(k); p.then((s) => URL.revokeObjectURL(s.url), () => {}); }
  }
}
async function sdDownload(nid, j, only) {
  // 影片存成MP4：手機、剪輯軟體、通訊軟體都吃；原檔留在作品資料夾
  if (sdIsVideo(j)) {
    const src = sdStreamUrl(nid, j);
    const probe = await fetch(`${src}/mp4`, { headers: { Range: "bytes=0-0" }, credentials: "same-origin" }).catch(() => null);
    const isWebm = /webm$/.test(j.out || "");
    if (!probe?.ok) toast("這台還沒有影片工具，先存原檔；管理員到「仿拍影片」頁可以一鍵安裝", "warn");
    const a = el("a");
    a.href = probe?.ok ? `${src}/mp4` : src;
    a.download = (String(j.prompt || "").replace(/[^\p{L}\p{N}]+/gu, "-").slice(0, 40).replace(/^-|-$/g, "") || "video") + (probe?.ok || !isWebm ? ".mp4" : ".webm");
    document.body.appendChild(a);
    a.click();
    a.remove();
    return;
  }
  const count = (j.outs || []).length || 1;
  for (const i of only === undefined ? [...Array(count).keys()] : [only]) {
    let sh;
    try { sh = await sdShot(nid, j.id, i, false); } catch (ex) { toast(ex.message, "bad"); return; }
    const a = el("a");
    a.href = sh.url;
    a.download = sh.name;
    document.body.appendChild(a);
    a.click();
    a.remove();
  }
}

// 作品資料夾：桌面版、代理就在這台、人也坐在這台才直接打開；其餘給路徑讓人複製（不給一顆按了在別台跳視窗的按鈕）
function sdFolderInfo(nid) {
  S.sdFolder = S.sdFolder || {};
  if (!S.sdFolder[nid]) {
    S.sdFolder[nid] = api(`/api/node/${nid}/sd/folder`);
    S.sdFolder[nid].catch(() => { delete S.sdFolder[nid]; });
  }
  return S.sdFolder[nid];
}
function sdFolderButton(nid, cls) {
  const slot = el("span", "sd-folder-slot");
  sdFolderInfo(nid).then((info) => {
    const b = el("button", cls || "btn sm", info.can_open ? "開啟作品資料夾" : "作品存放位置");
    b.onclick = () => sdFolderOpen(nid, info);
    slot.appendChild(b);
  }, () => {});
  return slot;
}
async function sdFolderOpen(nid, info) {
  if (info.can_open) {
    try { await api(`/api/node/${nid}/sd/folder/open`, { method: "POST", body: {} }); return; }
    catch (ex) { toast("打不開：" + ex.message, "bad"); }
  }
  const d = el("div");
  d.appendChild(el("p", "small muted", "作品存在產生它的那台電腦上，到那台的這個資料夾就找得到："));
  const pre = el("pre", "code-pre mono small");
  pre.textContent = info.path;
  const row = el("div", "slot-actions");
  const cp = el("button", "btn sm primary", "複製路徑");
  cp.onclick = () => copyText(info.path);
  row.append(el("span", "spacer"), cp);
  d.append(pre, row);
  modal({ title: "作品存放位置", bodyNode: d });
}

/* ---- 作品牆：畫圖、影片分開兩個分頁，一次只顯示一批（SD_WALL_PAGE件），換批時整批取代、不往下接 */
const SD_WALL_PAGE = 12;
const SD_WALL_RANGE = [["all", "全部"], ["1", "今天"], ["7", "近7天"], ["30", "近30天"]];

// 對口型影片跟一般影片排在作品牆的同一個分頁
const sdTabOf = (j) => (j.kind === "lipsync" ? "video" : j.kind);
const sdIsVideo = (j) => sdTabOf(j) === "video";

// 純計算：照分頁、時間範圍、關鍵字篩出這一批（測試直接呼叫這一支）
function sdWallSlice(jobs, f, now) {
  const q = String(f.q || "").trim().toLowerCase();
  const since = f.range && f.range !== "all" ? now / 1000 - Number(f.range) * 86400 : 0;
  const hits = jobs.filter((j) => sdTabOf(j) === f.tab && (!since || j.created >= since)
    && (!q || String(j.prompt || "").toLowerCase().includes(q)));
  const pages = Math.max(1, Math.ceil(hits.length / SD_WALL_PAGE));
  const page = Math.min(Math.max(0, f.page | 0), pages - 1);
  return { hits, pages, page, items: hits.slice(page * SD_WALL_PAGE, (page + 1) * SD_WALL_PAGE) };
}

// 批次按鈕：太多批時只留第一批、目前前後、最後一批
function sdWallPageList(pages, cur) {
  if (pages <= 7) return [...Array(pages).keys()];
  const keep = new Set([0, pages - 1, cur - 1, cur, cur + 1].filter((x) => x >= 0 && x < pages));
  const out = [];
  [...keep].sort((a, b) => a - b).forEach((x, k, arr) => { if (k && x - arr[k - 1] > 1) out.push(null); out.push(x); });
  return out;
}

function sdWall(n, kind, opts) {
  S.sdWallF = S.sdWallF || {};
  const f = S.sdWallF[n.id] = { tab: kind || "image", page: 0, q: "", range: "all", ...(S.sdWallF[n.id] || {}) };
  if (kind) f.tab = kind;
  const c = card("作品");
  c.classList.add("sd-wall");
  const tabs = el("div", "tabbar");
  const q = el("input");
  q.type = "search";
  q.placeholder = "找提示詞";
  q.value = f.q;
  q.setAttribute("aria-label", "找提示詞");
  const range = selectInput(SD_WALL_RANGE, f.range);
  range.setAttribute("aria-label", "時間範圍");
  const bar = el("div", "sd-wall-bar");
  bar.append(tabs, el("span", "spacer"), q, range);
  const grid = el("div", "sd-wall-grid");
  const foot = el("div", "sd-wall-foot");
  const count = el("span", "small muted");
  const pager = el("div", "tabbar sd-wall-pages");
  foot.append(count, el("span", "spacer"), pager);
  c.append(bar, grid, foot);
  let jobs = [];
  let dir = "";
  let viewItems = [];               // 檢視器能切換的範圍：篩選後全部產好的作品（不只這一批），一次多張的每張各一格
  const tiles = new Map();          // id → { node, sig }：重新整理時沒變的那幾格原樣留著，畫面不跳
  const tabBtn = {};
  [["image", "畫圖"], ["video", "影片"]].forEach(([k, label]) => {
    const b = el("button", null, label);
    b.dataset.label = label;
    b.onclick = () => { if (f.tab !== k) { f.tab = k; f.page = 0; paint(); } };
    tabBtn[k] = b;
    tabs.appendChild(b);
  });
  const paintTabs = () => {
    Object.entries(tabBtn).forEach(([k, b]) => {
      b.textContent = `${b.dataset.label}（${jobs.filter((j) => sdTabOf(j) === k).length}）`;
      if (k === f.tab) b.setAttribute("aria-current", "true"); else b.removeAttribute("aria-current");
    });
  };
  const view = (j) => sdViewer(n, viewItems, viewItems.findIndex((x) => x.job.id === j.id), { reuseOf: opts.reuse });
  const tile = (j) => {
    const t = el("div", "sd-tile");
    const shot = el("button", "sd-tile-shot");
    if (j.width && j.height) shot.style.setProperty("--ar", `${j.width} / ${j.height}`);
    shot.setAttribute("aria-label", j.state === "done" ? "全螢幕看這件" : "這件沒有產出");
    const status = { running: "產生中", failed: "失敗", cancelled: "已取消", interrupted: "中斷" }[j.state];
    if (status) {
      shot.disabled = true;
      shot.appendChild(el("span", "sd-tile-state " + (j.state === "running" ? "muted" : "bad-t"), status));
    } else {
      const isVideo = sdIsVideo(j);
      const m = el(isVideo ? "video" : "img");
      const bad = () => { shot.textContent = ""; shot.appendChild(el("span", "sd-tile-state bad-t", "讀不到")); };
      shot.appendChild(m);
      if (isVideo) {
        Object.assign(m, { muted: true, preload: "metadata", playsInline: true, loop: true, onerror: bad, src: `${sdStreamUrl(n.id, j)}#t=0.01` });       // 帶時間點，還沒播就先畫出第一格
        // 滑過或用鍵盤移到就先播給人看，移開回到開頭
        const on = () => { m.play().catch(() => {}); }, off = () => { m.pause(); m.currentTime = 0; };
        shot.addEventListener("pointerenter", on);
        shot.addEventListener("pointerleave", off);
        shot.addEventListener("focus", on);
        shot.addEventListener("blur", off);
      } else {
        m.alt = "";
        sdShot(n.id, j.id, 0, true).then((s) => { m.src = s.url; }, bad);
      }
      if (j.imported) shot.appendChild(el("span", "sd-tile-badge", "資料夾裡的檔"));
      if ((j.outs || []).length > 1) shot.appendChild(el("span", "sd-tile-badge", `${j.outs.length}張`));
      if (j.suspect) shot.appendChild(el("span", "sd-tile-badge warn", "可能壞了"));
      shot.onclick = () => view(j);
    }
    const p = el("div", "sd-tile-p", j.prompt);
    p.dataset.i18nSkip = "";
    p.title = j.prompt;
    const meta = el("div", "small muted", new Date(j.created * 1000).toLocaleString(uiLocale(), { hour12: false, month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" }));
    const acts = el("div", "sd-tile-acts");
    const cp = el("button", "link-btn", "複製提示詞");
    cp.onclick = () => copyText(j.prompt);
    acts.appendChild(cp);
    if (j.state === "done") {
      const dl = el("button", "link-btn", "下載");
      dl.onclick = () => sdDownload(n.id, j);
      acts.appendChild(dl);
    }
    if (j.state !== "running") {
      const del = el("button", "link-btn danger-t", "刪除");
      del.onclick = () => sdConfirmDelete(n, j, () => removed(j.id));
      acts.appendChild(del);
    }
    t.append(shot, p, meta, acts);
    return t;
  };
  const removed = (jid) => {
    jobs = jobs.filter((x) => x.id !== jid);
    opts.onDeleted?.(jid);
    paint();
  };
  const paint = () => {
    paintTabs();
    const s = sdWallSlice(jobs, f, Date.now());
    f.page = s.page;
    viewItems = s.hits.filter((j) => j.state === "done")
      .flatMap((j) => (sdIsVideo(j) ? [0] : [...Array((j.outs || []).length || 1).keys()]).map((i) => ({ job: j, i })));
    if (!s.items.length) {
      tiles.clear();
      const empty = el("div", "sd-wall-empty");
      empty.appendChild(el("p", null, jobs.some((j) => sdTabOf(j) === f.tab)
        ? "沒有符合條件的作品，換個關鍵字或時間範圍。"
        : `還沒有${f.tab === "video" ? "影片" : "圖片"}作品。產出的檔案同時存在產生它的那台電腦上：`));
      if (dir && !jobs.some((j) => sdTabOf(j) === f.tab)) {
        const pre = el("pre", "code-pre mono small", dir);
        empty.append(pre, sdFolderButton(n.id));
      }
      grid.replaceChildren(empty);
    } else {
      const keep = new Map();
      const nodes = s.items.map((j) => {
        const sig = `${j.state}|${j.suspect ? 1 : 0}|${(j.outs || []).length}`;
        const old = tiles.get(j.id);
        const node = old && old.sig === sig ? old.node : tile(j);
        keep.set(j.id, { node, sig });
        return node;
      });
      if (nodes.length !== grid.children.length || nodes.some((x, k) => grid.children[k] !== x)) grid.replaceChildren(...nodes);
      tiles.clear();
      keep.forEach((v, k) => tiles.set(k, v));
    }
    count.textContent = s.hits.length ? `第${s.page * SD_WALL_PAGE + 1}–${s.page * SD_WALL_PAGE + s.items.length}件，共${s.hits.length}件` : "";
    pager.textContent = "";
    if (s.pages > 1) {
      sdWallPageList(s.pages, s.page).forEach((x) => {
        if (x === null) { pager.appendChild(el("span", "small muted", "…")); return; }
        const b = el("button", null, String(x + 1));
        b.setAttribute("aria-label", `第${x + 1}批`);
        if (x === s.page) b.setAttribute("aria-current", "true");
        b.onclick = () => { f.page = x; paint(); };
        pager.appendChild(b);
      });
    }
  };
  let qTimer;
  q.oninput = (e) => { const v = e.target.value; clearTimeout(qTimer); qTimer = setTimeout(() => { f.q = v; f.page = 0; paint(); }, 250); };
  range.onchange = (e) => { f.range = e.target.value; f.page = 0; paint(); };
  grid.appendChild(el("p", "small muted", "讀取中…"));

  // 遠端畫圖服務的作品存在主控台，跟這台的作品排在一起（照時間）
  const reload = async () => {
    let r;
    let far = [];
    try {
      [r, far] = await Promise.all([api(`/api/node/${n.id}/sd/jobs`),
        kind === "video" ? [] : api("/api/sdremote/jobs").then((x) => x.jobs || [], () => [])]);
    } catch (ex) { errNote(grid, ex.message); return jobs; }
    if (!c.isConnected && jobs.length) return jobs;
    jobs = [...(r.jobs || []), ...far].sort((a, b) => b.created - a.created);
    dir = r.dir || "";
    paint();
    opts.onLoaded?.(jobs);
    return jobs;
  };
  return { card: c, reload };
}

/* ---- 全螢幕檢視器：左右鍵或按鈕切上下張、滾輪縮放、拖曳平移、雙擊切1:1原尺寸、下載；影片開大播放器。沒有輸入欄位，點背景也能關
   opts.shot(item)：圖由呼叫端給（畫布、對話附圖）；opts.plain：不是作品，沒有提示詞與「用同樣的設定」 */
const VIEW_ZOOM_MAX = 8;
function sdViewer(n, items, start, opts = {}) {
  if (!items.length) return;
  let at = Math.min(Math.max(0, start), items.length - 1);
  let actual = false;
  const back = document.activeElement;
  const ov = el("div", "sd-viewer");
  ov.setAttribute("role", "dialog");
  ov.setAttribute("aria-modal", "true");
  ov.setAttribute("aria-label", opts.plain ? "看圖" : "作品檢視");
  const stage = el("div", "sd-viewer-stage");
  const prev = el("button", "sd-viewer-nav prev", "‹");
  prev.setAttribute("aria-label", opts.plain ? "上一張" : "上一件作品");
  const next = el("button", "sd-viewer-nav next", "›");
  next.setAttribute("aria-label", opts.plain ? "下一張" : "下一件作品");
  const top = el("div", "sd-viewer-top");
  const pos = el("span", "sd-viewer-pos");
  const zoomT = el("span", "sd-viewer-pos");
  const one = el("button", "btn sm", "1:1原尺寸");
  one.title = "也可以在圖上按兩下；滾輪縮放、按住拖曳移動";
  const dl = el("button", "btn sm", opts.plain ? "存檔" : "下載");
  const cp = el("button", "btn sm", "複製提示詞");
  const again = el("button", "btn sm", "用同樣的設定");
  const close = el("button", "btn sm", "關閉");
  close.setAttribute("aria-label", "關閉（Esc）");
  top.append(pos, zoomT, el("span", "spacer"), one, dl, ...(opts.plain ? [] : [cp, again]), close);
  const cap = el("div", "sd-viewer-cap");
  cap.dataset.i18nSkip = "";
  ov.append(top, stage, prev, next, cap);
  // 畫布上自己上傳的圖不是作品，由畫布給圖
  const shotOf = (it) => (opts.shot ? opts.shot(it) : sdIsVideo(it.job) ? { mime: "video/", url: sdStreamUrl(n.id, it.job) }
    : sdShot(n.id, it.job.id, it.i, false));

  // 縮放與平移：在「整張放進畫面」的大小上再放大（1～8倍），以游標位置為中心；回到1倍就置中
  const view = { k: 1, x: 0, y: 0 };
  let shown = null;
  const media = () => (shown?.tagName === "IMG" && shown.isConnected ? shown : null);
  const apply = () => {
    const m = media();
    if (!m) return;
    if (view.k <= 1) { view.k = 1; view.x = 0; view.y = 0; }
    m.style.transform = view.k === 1 ? "" : `translate(${view.x}px, ${view.y}px) scale(${view.k})`;
    stage.classList.toggle("zoomed", view.k > 1);
    zoomT.textContent = view.k > 1 ? `${Math.round(view.k * 100)}%` : "";
  };
  const zoomAt = (k, cx, cy) => {
    const r = stage.getBoundingClientRect();
    const px = cx - (r.left + r.width / 2), py = cy - (r.top + r.height / 2);
    const nk = Math.min(VIEW_ZOOM_MAX, Math.max(1, k));
    view.x = px - ((px - view.x) * nk) / view.k;
    view.y = py - ((py - view.y) * nk) / view.k;
    view.k = nk;
    apply();
  };
  stage.addEventListener("wheel", (e) => {
    if (actual || !media()) return;
    e.preventDefault();
    zoomAt(view.k * (e.deltaY < 0 ? 1.2 : 1 / 1.2), e.clientX, e.clientY);
  }, { passive: false });
  let drag = null;
  stage.addEventListener("pointerdown", (e) => {
    if (e.button !== 0 || !media() || (!actual && view.k <= 1)) return;
    drag = { x: e.clientX, y: e.clientY, vx: view.x, vy: view.y, sl: stage.scrollLeft, st: stage.scrollTop, moved: false };
    stage.setPointerCapture(e.pointerId);
  });
  stage.addEventListener("pointermove", (e) => {
    if (!drag) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
    if (actual) { stage.scrollLeft = drag.sl - dx; stage.scrollTop = drag.st - dy; return; }
    view.x = drag.vx + dx;
    view.y = drag.vy + dy;
    apply();
  });
  const endDrag = () => { if (drag?.moved) stage.dataset.dragged = "1"; drag = null; };
  stage.addEventListener("pointerup", endDrag);
  stage.addEventListener("pointercancel", endDrag);
  const setActual = (on) => {
    actual = on;
    one.setAttribute("aria-pressed", String(actual));
    stage.classList.toggle("actual", actual);
    view.k = 1;
    apply();
  };
  // 放大後按下會被拖曳的pointer capture接走，dblclick的目標變成stage，所以兩種都算
  stage.addEventListener("dblclick", (e) => { const m = media(); if (m && (e.target === m || e.target === stage)) setActual(!actual); });

  const show = async () => {
    const { job, i } = items[at];
    pos.textContent = `${at + 1}／${items.length}`;
    prev.disabled = at === 0;
    next.disabled = at === items.length - 1;
    cap.textContent = job.prompt || "";
    cap.hidden = !job.prompt;
    one.hidden = sdIsVideo(job);
    again.hidden = !opts.reuseOf?.(job);
    stage.replaceChildren(el("p", "sd-viewer-wait", "讀取中…"));
    view.k = 1;
    apply();
    const want = at;
    let sh;
    try { sh = await shotOf(items[at]); } catch (ex) { stage.replaceChildren(el("p", "sd-viewer-wait", ex.message)); return; }
    if (want !== at || !ov.isConnected) return;
    const m = el(sh.mime.startsWith("video") ? "video" : "img");
    m.src = sh.url;
    m.draggable = false;
    if (m.tagName === "VIDEO") { m.controls = true; m.loop = true; m.autoplay = true; m.playsInline = true; } else m.alt = job.prompt || "";
    stage.classList.toggle("actual", actual && m.tagName === "IMG");
    stage.replaceChildren(m);
    shown = m;
  };
  const move = (d) => { const to = at + d; if (to >= 0 && to < items.length) { at = to; show(); } };
  const shut = () => {
    document.removeEventListener("keydown", onKey, true);
    document.documentElement.classList.remove("viewer-open");
    ov.remove();
    back?.focus?.();
  };
  const onKey = (e) => {
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); shut(); return; }
    if (e.target?.tagName === "VIDEO") return;             // 影片自己的左右鍵是快轉倒轉
    if (e.key === "ArrowLeft") { e.preventDefault(); move(-1); }
    else if (e.key === "ArrowRight") { e.preventDefault(); move(1); }
  };
  prev.onclick = () => move(-1);
  next.onclick = () => move(1);
  one.onclick = () => setActual(!actual);
  dl.onclick = async () => {
    if (!opts.shot) { sdDownload(n.id, items[at].job, items[at].i); return; }
    const sh = await shotOf(items[at]);
    const a = el("a");
    a.href = sh.url;
    a.download = sh.name;
    document.body.appendChild(a);
    a.click();
    a.remove();
  };
  cp.onclick = () => copyText(items[at].job.prompt);
  again.onclick = () => { const { job } = items[at]; const r = opts.reuseOf?.(job); shut(); r?.(job); };
  close.onclick = shut;
  ov.addEventListener("click", (e) => {
    // 拖曳平移放開時也會觸發click：剛拖過就不當成點背景
    if (stage.dataset.dragged) { delete stage.dataset.dragged; return; }
    if (e.target === ov || (e.target === stage && view.k <= 1 && !actual)) shut();
  });
  document.addEventListener("keydown", onKey, true);
  document.documentElement.classList.add("viewer-open");       // 背後的頁面不跟著滾輪捲走
  $("#modal-host").appendChild(ov);
  close.focus();
  show();
}

// 一般的圖（對話附圖、工具回的圖、操作電腦的截圖）用同一個檢視器：list＝[{url, name, mime, caption}]
function openImages(list, start = 0) {
  const items = list.filter((x) => x?.url).map((x) => ({ job: { id: "", prompt: x.caption || "", kind: "image" }, i: 0, it: x }));
  sdViewer(null, items, start, { plain: true, shot: (it) => Promise.resolve({ mime: it.it.mime || "image/png", name: it.it.name || "image.png", url: it.it.url }) });
}

/* ---- 可拖曳的欄寬：拖中間那條調寬窄、按兩下回到預設、記在這個瀏覽器。
   edge＝側欄在左（left）或右（right）；寬度寫進holder的CSS變數name，版面由CSS的grid自己排 */
function paneResizer(holder, { name, key, def, min, max, edge, label }) {
  const bar = el("div", "pane-resizer");
  bar.setAttribute("role", "separator");
  bar.setAttribute("aria-orientation", "vertical");
  bar.setAttribute("aria-label", label);
  bar.title = `${label}（按兩下回到預設寬度）`;
  bar.tabIndex = 0;
  const limit = (w) => Math.round(Math.max(min, Math.min(max, holder.clientWidth ? holder.clientWidth - 360 : max, w)));
  const pad = () => parseFloat(getComputedStyle(holder)[edge === "left" ? "paddingLeft" : "paddingRight"]) || 0;
  const place = (w) => {
    holder.style.setProperty(name, `${w}px`);
    const gap = parseFloat(getComputedStyle(holder).columnGap) || 16;
    bar.style[edge] = `${pad() + w + gap / 2 - 5}px`;
    bar.setAttribute("aria-valuenow", String(w));
  };
  let saved = NaN;
  try { saved = parseInt(localStorage.getItem(key), 10); } catch (_) { /* 無痕：用預設 */ }
  let w = Number.isFinite(saved) ? Math.max(min, Math.min(max, saved)) : def;
  const keep = (x) => { w = x; place(w); try { localStorage.setItem(key, String(w)); } catch (_) { /* 無痕 */ } };
  bar.onpointerdown = (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    bar.setPointerCapture(e.pointerId);
    bar.classList.add("on");
    const r = holder.getBoundingClientRect();
    const k = r.width / (holder.offsetWidth || r.width || 1);      // 字體大小用CSS zoom放大時，滑鼠座標與CSS像素差這個倍數
    const p0 = pad();
    bar.onpointermove = (ev) => place(w = limit((edge === "left" ? ev.clientX - r.left : r.right - ev.clientX) / k - p0));
    bar.onpointerup = bar.onpointercancel = () => {
      bar.onpointermove = bar.onpointerup = bar.onpointercancel = null;
      bar.classList.remove("on");
      keep(w);
    };
  };
  bar.ondblclick = () => { keep(def); try { localStorage.removeItem(key); } catch (_) { /* 無痕 */ } };
  bar.onkeydown = (e) => {
    const d = e.key === "ArrowLeft" ? -16 : e.key === "ArrowRight" ? 16 : 0;
    if (!d) return;
    e.preventDefault();
    keep(limit(w + (edge === "left" ? d : -d)));
  };
  holder.appendChild(bar);
  place(w);
  return bar;
}

/* ---- 語音輸入：用說話的那台電腦自己的聽寫（不經過主控台、不經過模型）。
   應用程式視窗在Windows上：主控台就在這台，直接替你按Win＋H；其他情況告訴你在自己的電腦上怎麼叫出聽寫 */
function clientOs() {
  const p = `${navigator.userAgentData?.platform || ""} ${navigator.platform || ""} ${navigator.userAgent || ""}`;
  if (/android|iphone|ipad|ipod/i.test(p)) return "mobile";
  if (/win/i.test(p)) return "windows";
  if (/mac/i.test(p)) return navigator.maxTouchPoints > 1 ? "mobile" : "mac";
  return "linux";
}
function voiceButton(input) {
  const os = (S.appWindow && S.me?.host_os) || clientOs();
  if (os === "linux") return null;                 // Linux桌面沒有內建的系統聽寫，放了按鈕也沒東西可叫
  const b = el("button", "iconbtn voice-btn");
  b.type = "button";
  b.title = "語音輸入";
  b.setAttribute("aria-label", "語音輸入");
  b.innerHTML = '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">'
    + '<rect x="9" y="3" width="6" height="11" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v3"/></svg>';
  b.onclick = async () => {
    input.focus();
    if (S.appWindow && os === "windows") {
      try {
        await api("/api/desktop/dictation", { method: "POST", body: {} });
        toast("已叫出Windows聽寫：直接說話，字會打進輸入框；說完按Esc或再按一次麥克風", "ok");
        return;
      } catch (_) { /* 叫不出來就改成告訴他怎麼按 */ }
    }
    const how = { windows: "按鍵盤的Win＋H叫出Windows聽寫，直接說話，字就會打進輸入框。",
      mac: "連按兩下Fn鍵（或地球鍵）叫出macOS的聽寫，直接說話，字就會打進輸入框；第一次用要先到「系統設定 › 鍵盤 › 聽寫」打開。",
      mobile: "點輸入框叫出鍵盤，按鍵盤上的麥克風直接說話。" }[os];
    const d = el("div");
    d.appendChild(el("p", null, how));
    d.appendChild(el("p", "small muted", S.appWindow ? "聽寫用的是這台電腦的麥克風與作業系統內建的聽寫，不會把聲音送到主控台或模型。"
      : "聽寫用的是你現在操作的這台電腦（開著瀏覽器的這台）的麥克風與作業系統內建聽寫，不是主控台所在的那台機器，聲音也不會送到主控台或模型。"));
    modal({ title: "語音輸入", bodyNode: d });
    input.focus();
  };
  return b;
}

/* ---- 整個視窗都能拖檔進來：每一頁登記「放到哪裡」（例：對話的附件），換頁時清掉；
   頁面裡自己有收檔的地方（例：Agent的附件區）先處理掉就不再重複收 */
function dropTarget(label, fn) { S.dropTo = { label, fn, view: S.view }; }
(function dropAnywhere() {
  const ov = el("div", "drop-all");
  ov.hidden = true;
  const t = el("b");
  const sub = el("div", "small");
  const card = el("div", "drop-card");
  card.append(t, sub);
  ov.appendChild(card);
  document.body.appendChild(ov);
  let timer = 0;
  const hasFiles = (e) => [...(e.dataTransfer?.types || [])].includes("Files");
  const target = () => (S.dropTo && S.dropTo.view === S.view && !$("#app").hidden ? S.dropTo : null);
  window.addEventListener("dragover", (e) => {
    if (!hasFiles(e)) return;
    e.preventDefault();
    const to = target();
    e.dataTransfer.dropEffect = to ? "copy" : "none";
    if (ov.hidden || t.textContent !== (to ? to.label : "這一頁不收檔案")) {
      t.textContent = to ? to.label : "這一頁不收檔案";
      sub.textContent = to ? "鬆開滑鼠就放進來" : "到對話、Agent或畫圖頁再拖進來";
      ov.classList.toggle("no", !to);
      ov.hidden = false;
    }
    clearTimeout(timer);
    timer = setTimeout(() => { ov.hidden = true; }, 200);
  });
  window.addEventListener("drop", (e) => {
    ov.hidden = true;
    if (!hasFiles(e)) return;
    if (e.defaultPrevented) return;                 // 頁面裡的收檔區已經收了
    e.preventDefault();                             // 不讓瀏覽器把檔案直接打開、離開主控台
    const to = target();
    if (to && e.dataTransfer.files.length) to.fn([...e.dataTransfer.files]);
  });
})();

/* ---- 外觀：深淺色（含跟隨系統）、字體大小、全螢幕。設定記在這個瀏覽器 */
const THEME_KEY = "xconsole-theme";
const ZOOM_KEY = "xconsole-zoom";
const TONE_KEY = "xconsole-tone";
// 佈景只換底色與面板的色調；品牌紅、狀態色、圖表的資料色都不動，深淺色各有一組（style.css的data-tone）
const TONES = [["", "冷灰藍（預設）"], ["neutral", "中性灰"], ["green", "霧綠"], ["sea", "海藍"], ["violet", "灰紫"]];
const ZOOMS = [[0.9, "小"], [1, "標準"], [1.1, "大"], [1.25, "更大"], [1.4, "最大"]];
const darkQuery = window.matchMedia?.("(prefers-color-scheme: dark)");
function themePref() { try { return localStorage.getItem(THEME_KEY) || "system"; } catch (_) { return "system"; } }
function applyTheme() {
  const p = themePref();
  document.documentElement.setAttribute("data-theme", p === "system" ? (darkQuery?.matches ? "dark" : "light") : p);
}
function tonePref() { const t = lsGet(TONE_KEY) || ""; return TONES.some(([v]) => v === t) ? t : ""; }
function applyTone() { const t = tonePref(); if (t) document.documentElement.dataset.tone = t; else delete document.documentElement.dataset.tone; }
function zoomPref() { try { const z = parseFloat(localStorage.getItem(ZOOM_KEY)); return ZOOMS.some(([v]) => v === z) ? z : 1; } catch (_) { return 1; } }
function applyZoom() { const z = zoomPref(); document.documentElement.style.zoom = z === 1 ? "" : String(z); document.documentElement.style.setProperty("--z", String(z)); }
function toggleFullscreen() {
  if (document.fullscreenElement) document.exitFullscreen?.().catch(() => {});
  else document.documentElement.requestFullscreen?.().catch((ex) => toast(`這個瀏覽器不讓網頁切全螢幕：${ex.message}`, "bad"));
}
function openLook(anchor) {
  if (document.querySelector(".look-pop")) { document.querySelector(".look-pop").remove(); return; }
  const pop = el("div", "look-pop");
  pop.setAttribute("role", "dialog");
  pop.setAttribute("aria-label", "外觀");
  const seg = (title, opts, cur, pick) => {
    pop.appendChild(el("div", "look-h", title));
    const row = el("div", "look-seg");
    opts.forEach(([v, l]) => {
      const b = el("button", "btn sm" + (v === cur ? " primary" : ""), l);
      b.setAttribute("aria-pressed", String(v === cur));
      b.onclick = () => { pick(v); row.querySelectorAll("button").forEach((x, k) => { const on = opts[k][0] === v; x.classList.toggle("primary", on); x.setAttribute("aria-pressed", String(on)); }); };
      row.appendChild(b);
    });
    pop.appendChild(row);
  };
  seg("深淺色", [["system", "跟隨系統"], ["light", "淺色"], ["dark", "深色"]], themePref(), (v) => {
    try { localStorage.setItem(THEME_KEY, v); } catch (_) { /* 無痕：這次有效 */ }
    applyTheme();
  });
  const pick = (title, opts, cur, fn) => {
    const s = selectInput(opts, cur);
    s.setAttribute("aria-label", title);
    s.onchange = (e) => fn(e.target.value);
    pop.append(el("div", "look-h", title), s);
  };
  pick("佈景色調", TONES, tonePref(), (v) => { lsSet(TONE_KEY, v); applyTone(); });
  pick("字體大小", ZOOMS.map(([v, l]) => [String(v), `${l}（${Math.round(v * 100)}%）`]), String(zoomPref()), (v) => { lsSet(ZOOM_KEY, v); applyZoom(); });
  if (document.fullscreenEnabled) {
    const fs = el("button", "btn sm look-fs", document.fullscreenElement ? "離開全螢幕" : "全螢幕");
    fs.title = S.appWindow ? "也可以按F11" : "也可以按瀏覽器的全螢幕鍵";
    fs.onclick = () => { pop.remove(); toggleFullscreen(); };
    pop.appendChild(fs);
  }
  const tb = $("#topbar");
  tb.appendChild(pop);
  const r = anchor.getBoundingClientRect(), t = tb.getBoundingClientRect();
  const k = t.width / (tb.offsetWidth || t.width || 1);
  pop.style.top = `${(r.bottom - t.top) / k + 8}px`;
  pop.style.right = `${Math.max(8, (t.right - r.right) / k)}px`;
  const close = (e) => {
    if (e.type === "keydown" ? e.key !== "Escape" : pop.contains(e.target) || anchor.contains(e.target)) return;
    pop.remove();
    document.removeEventListener("pointerdown", close, true);
    document.removeEventListener("keydown", close, true);
  };
  document.addEventListener("pointerdown", close, true);
  document.addEventListener("keydown", close, true);
}

/* ---- 匯入模型檔：電腦裡已經有的主體檔上傳到這台，從檔名認是哪一家，其他元件照清單上那一家下載 */
function openSdImport(n, rec, redraw) {
  const body = el("div");
  const fFile = el("input");
  fFile.type = "file";
  fFile.accept = ".gguf,.safetensors,.sft";
  const fFam = selectInput([["", "（請選）"], ...rec.items.map((it) => [it.repo, `${it.title}（${SD_KIND[it.kind]}）`])], "");
  const guess = el("div", "assume", "選了檔案會從檔名認是哪一家");
  const line = el("p", "small mono");
  const bar = el("div", "bar thin");
  const fill = el("div", "seg");
  bar.appendChild(fill);
  bar.hidden = true;
  const go1 = el("button", "btn primary", "開始匯入");
  const stop = el("button", "btn sm", "暫停");
  stop.hidden = true;
  const row = el("div", "slot-actions");
  row.append(el("span", "spacer"), stop, go1);
  const famBox = fieldBox("是哪一家", fFam);
  famBox.appendChild(guess);
  body.append(el("p", "small muted", "把電腦裡已經有的畫圖／影片主體檔（GGUF 或 safetensors）上傳到這台。文字編碼器、VAE 這些其他元件照清單上同一家下載，量化跟主體一樣；已經在這台的不會重複下載。"),
    fieldBox("主體檔", fFile), famBox, row, line, bar);
  const ov = modal({ title: "匯入畫圖／影片模型檔", bodyNode: body, hasInput: true });
  ov.querySelector(".modal").classList.add("wide");
  fFile.onchange = async (e) => {
    const f = e.currentTarget.files[0];
    if (!f) return;
    let r = {};
    try { r = await api("/api/sd/guess", { method: "POST", body: { name: f.name } }); } catch (_) { /* 認不出就讓人自己選 */ }
    const it = rec.items.find((x) => x.repo === r.repo);
    fFam.value = it ? it.repo : "";
    guess.textContent = it ? `從檔名認出是「${it.title}」；不對的話自己改` : "從檔名認不出是哪一家，請自己選；選錯了產不出圖";
  };
  let ctl = null;
  stop.onclick = () => ctl?.abort();
  go1.onclick = async () => {
    const f = fFile.files[0];
    if (!f) { line.textContent = "先選檔案"; return; }
    if (!/\.(gguf|safetensors|sft)$/i.test(f.name)) { line.textContent = "只收 .gguf、.safetensors、.sft"; return; }
    if (!fFam.value) { line.textContent = "先選是哪一家"; return; }
    ctl = new AbortController();
    go1.disabled = true;
    stop.hidden = false;
    bar.hidden = false;
    line.textContent = "準備中…";
    try {
      const name = await sdUpload(n.id, "model", f, (a, b) => {
        const pct = Math.floor((a / b) * 100);
        fill.style.width = pct + "%";
        line.textContent = `${f.name}　${fmt(a / 1073741824)} / ${fmt(b / 1073741824)} GiB（${pct}%）`;
      }, ctl.signal);
      line.textContent = "上傳完成，組合其他元件中…";
      const r = await api(`/api/node/${n.id}/sd/adopt`, { method: "POST", body: { name, repo: fFam.value } });
      toast(r.id ? "已匯入；缺的文字編碼器、VAE 正在下載" : "已匯入，可以直接產生", "ok");
      ov.remove();
      if (S.sdRec) delete S.sdRec[n.id];
      viewLib();
    } catch (ex) {
      line.textContent = ex.name === "AbortError" ? "已暫停；再按一次「開始匯入」會從中斷的地方接著送" : "匯入失敗：" + ex.message;
    } finally {
      go1.disabled = false;
      stop.hidden = true;
    }
  };
}

/* ---- 遠端畫圖服務（管理員）：A1111／Forge／sd-server 或 OpenAI 相容。金鑰加密存在主控台，畫面只顯示「已設定」 */
async function openSdRemote(after) {
  const body = el("div");
  const ov = modal({ title: "遠端畫圖服務", bodyNode: body, hasInput: true });
  ov.querySelector(".modal").classList.add("wide");
  const list = async () => {
    loading(body);
    let r;
    try { r = await api("/api/sdremote"); } catch (ex) { errNote(body, ex.message); return; }
    body.textContent = "";
    body.append(el("p", "small muted", "接別台已經在跑的畫圖服務：A1111、Forge、stable-diffusion.cpp 的 sd-server（/sdapi/v1），或 OpenAI 相容的 /v1/images/generations。"
      + "只能畫圖、不能套 LoRA；A1111 類可以帶一張參考圖重畫，OpenAI 相容的不行。設好之後，畫圖頁的模型選單就會出現。"),
    el("p", "note warn", "提示詞與參考圖會送到對方的伺服器。政府案與含個資的內容請用這台的模型；中國來源的服務政府案不得使用。"));
    if (!r.items.length) body.appendChild(el("p", "small muted", "還沒有遠端畫圖服務。"));
    r.items.forEach((s) => {
      const rowEl = el("div", "prov-row");
      const t = el("div");
      const name = el("b", null, s.name);
      t.appendChild(name);
      t.appendChild(originChips(s));
      t.appendChild(el("div", "small muted mono", `${s.kind_name}・${s.url}${s.model ? `・${s.model}` : ""}`));
      t.appendChild(el("div", "small muted", `${s.key_set ? "金鑰：已設定" : "沒有金鑰"}${s.ca_set ? "・已匯入對方的 CA" : ""}`));
      const edit = el("button", "btn sm", "編輯");
      edit.onclick = () => form(s, r.kinds);
      const del = el("button", "btn sm danger", "刪除");
      del.onclick = () => modal({ title: `刪除 ${s.name}？`, bodyNode: el("p", null, "設定與加密存著的金鑰一起刪除；用它產過的作品留著。"), confirmText: "刪除", danger: true,
        onConfirm: async () => {
          try { await api(`/api/sdremote/${s.id}/delete`, { method: "POST", body: {} }); } catch (ex) { toast(ex.message, "bad"); return; }
          after?.();
          list();
        } });
      rowEl.append(t, el("span", "spacer"), edit, del);
      body.appendChild(rowEl);
    });
    const add = el("button", "btn sm primary", "新增遠端服務");
    add.onclick = () => form(null, r.kinds);
    const acts = el("div", "slot-actions");
    acts.append(el("span", "spacer"), add);
    body.appendChild(acts);
  };
  const form = (s, kinds) => {
    body.textContent = "";
    const fName = textInput(s?.name || "", "例：設計部的 Forge");
    fName.maxLength = 40;
    const fKind = selectInput(Object.entries(kinds), s?.kind || "a1111");
    const fUrl = textInput(s?.url || "", "例：http://sd-server.lan:7860 或 https://api.example.com/v1");
    const fKey = el("input");
    fKey.type = "password";
    fKey.autocomplete = "new-password";
    fKey.placeholder = s?.key_set ? "已設定（留空＝不換）" : "沒有就留空";
    const clearKey = el("label", "small");
    const ck = el("input");
    ck.type = "checkbox";
    clearKey.append(ck, document.createTextNode(" 清掉已設定的金鑰"));
    clearKey.hidden = !s?.key_set;
    const fModel = textInput(s?.model || "", "留空＝對方目前載入的那一顆");
    const dl = el("datalist");
    dl.id = "sdr-models-" + Math.random().toString(36).slice(2, 8);
    fModel.setAttribute("list", dl.id);
    const fCa = el("textarea", "short mono");
    fCa.placeholder = "-----BEGIN CERTIFICATE-----（對方用自建 CA 才要貼）";
    const clearCa = el("label", "small");
    const cc = el("input");
    cc.type = "checkbox";
    clearCa.append(cc, document.createTextNode(" 拿掉已匯入的 CA"));
    clearCa.hidden = !s?.ca_set;
    const msg = el("div");
    const test = el("button", "btn sm", "測試連線");
    const save = el("button", "btn primary", "存起來");
    const back = el("button", "btn sm", "回清單");
    const acts = el("div", "slot-actions");
    acts.append(back, el("span", "spacer"), test, save);
    const keyBox = fieldBox("金鑰（選填）", fKey, "A1111／Forge 開了 --api-auth 就填「帳號:密碼」，其他填 API 金鑰。只走 Authorization 標頭，加密存在主控台；換了網址要重新填。");
    keyBox.appendChild(clearKey);
    const caBox = fieldBox("對方的 CA 憑證（選填）", fCa, "https 一律驗證對方的憑證；對方是自建 CA 就把 CA 憑證貼在這裡，不提供關閉驗證。");
    caBox.appendChild(clearCa);
    body.append(fieldBox("名稱", fName), fieldBox("介面類型", fKind), fieldBox("網址", fUrl, "http 只能連區網或本機；網際網路上的服務要用 https"),
      keyBox, fieldBox("模型", fModel, "按「測試連線」會列出對方有的模型"), dl, caBox, msg, acts);
    const fields = () => ({ id: s?.id, name: fName.value.trim(), kind: fKind.value, url: fUrl.value.trim(), key: fKey.value.trim(),
      clear_key: ck.checked, model: fModel.value.trim(), ca_pem: fCa.value.trim(), clear_ca: cc.checked });
    back.onclick = list;
    test.onclick = async () => {
      errNote(msg, "");
      test.disabled = true;
      try {
        const r = await api("/api/sdremote/test", { method: "POST", body: fields() });
        dl.replaceChildren(...r.models.map((x) => { const o = el("option"); o.value = x; return o; }));
        msg.replaceChildren(el("p", "note ok", r.models.length ? `連得上，對方有 ${r.models.length} 顆模型，可以在「模型」挑` : "連得上，但對方沒列出模型（模型欄留空就用對方目前那一顆）"));
      } catch (ex) { errNote(msg, ex.message); } finally { test.disabled = false; }
    };
    save.onclick = async () => {
      errNote(msg, "");
      save.disabled = true;
      try { await api("/api/sdremote/save", { method: "POST", body: fields() }); } catch (ex) { errNote(msg, ex.message); save.disabled = false; return; }
      toast("已存起來", "ok");
      after?.();
      list();
    };
    fName.focus();
  };
  list();
}

/* ---- 清單管理：管理者在網頁上增改刪；檔案與大小由代理讀 Hugging Face 的檔案清單 */
async function openSdCatalog(after) {
  const body = el("div");
  loading(body);
  const ov = modal({ title: "管理畫圖與影片清單", bodyNode: body, hasInput: true });
  ov.querySelector(".modal").classList.add("wide", "xwide");
  const changed = () => { S.sdRec = {}; };
  const draw = async () => {
    let data;
    try { data = await api("/api/sd/catalog"); } catch (ex) { errNote(body, ex.message); return; }
    body.textContent = "";
    body.appendChild(el("p", "small muted", "這份清單決定每台機器「畫圖與影片」列出哪些模型；順序就是同等級時的排列先後。每顆寫明主體、文字編碼器、VAE 各是哪個 repo 的哪個檔，"
      + "大小由機器從 Hugging Face 讀。中國來源的模型照樣可以加入，畫面上會標出來——文字編碼器、VAE 是中國來源也算。"));
    body.appendChild(catalogOnline("sd", () => { changed(); draw(); }));
    const sb = el("div", "scrollbox cat-box");
    const tb = el("table", "api-table");
    tb.innerHTML = "<thead><tr><th>名稱</th><th>主體</th><th>種類</th><th>元件</th><th>更新於</th><th></th></tr></thead>";
    const tbody = el("tbody");
    data.items.forEach((e, i) => {
      const tr = el("tr");
      tr.appendChild(el("td", "cat-name", e.title));
      tr.appendChild(el("td", "mono small", e.repo));
      tr.appendChild(el("td", "small nowrap", data.kinds[e.kind]));
      tr.appendChild(el("td", "small", e.parts.map((p) => data.roles[p.role]).join("、")));
      tr.appendChild(el("td", "small nowrap", e.refreshed ? new Date(e.refreshed * 1000).toLocaleDateString(uiLocale()) : "—"));
      const td = el("td", "row-acts");
      const mv = (t, step, dis) => {
        const b = el("button", "btn sm", t);
        b.disabled = dis;
        b.onclick = async () => {
          try { await api("/api/sd/catalog/move", { method: "POST", body: { repo: e.repo, step } }); } catch (ex) { toast(ex.message, "bad"); }
          changed(); draw();
        };
        return b;
      };
      const ed = el("button", "btn sm", "編輯");
      ed.onclick = () => sdCatalogEditor(e, data, () => { changed(); draw(); });
      const del = el("button", "btn sm danger", "移除");
      del.onclick = () => modal({ title: `移除 ${e.title}`, bodyNode: el("p", null, "只從清單拿掉；已經下載到各台的不受影響。"),
        confirmText: "移除", danger: true, onConfirm: async () => {
          try { await api("/api/sd/catalog/delete", { method: "POST", body: { repo: e.repo } }); toast("已移除", "ok"); } catch (ex) { toast(ex.message, "bad"); }
          changed(); draw();
        } });
      td.append(mv("上移", -1, i === 0), mv("下移", 1, i === data.items.length - 1), ed, del);
      tr.appendChild(td);
      tbody.appendChild(tr);
    });
    tb.appendChild(tbody);
    sb.appendChild(tb);
    body.appendChild(sb);
    const row = el("div", "slot-actions");
    const add = el("button", "btn sm primary", "新增模型");
    add.onclick = () => sdCatalogEditor(null, data, () => { changed(); draw(); });
    const all = el("button", "btn sm", "全部從 Hugging Face 重新讀取");
    all.onclick = async () => {
      all.disabled = true;
      all.textContent = "讀取中…";
      try {
        const r = await api("/api/sd/catalog/refresh-all", { method: "POST", body: {} });
        toast(r.errors?.length ? `更新 ${r.updated.length} 顆；${r.errors.join("；")}` : `已更新 ${r.updated.length} 顆`, r.errors?.length ? "bad" : "ok");
      } catch (ex) { toast(ex.message, "bad"); }
      changed(); draw();
    };
    row.append(add, el("span", "spacer"), all);
    body.appendChild(row);
  };
  ov.querySelector(".actions .btn").textContent = "關閉";
  ov.querySelector(".actions .btn").addEventListener("click", () => after?.());
  draw();
}

// 元件列：每列一個檔（種類、repo、檔名或檔名開頭）。allowMatch＝清單用（可寫檔名開頭讓機器挑量化）；手動組裝只收完整檔名
function sdPartsEditor(parts, roles, allowMatch) {
  const box = el("div", "sd-parts" + (allowMatch ? "" : " exact"));
  const rows = [];
  const add = (p = {}) => {
    const r = el("div", "sd-part");
    const fRole = selectInput(Object.entries(roles), p.role || (rows.length ? "vae" : "diffusion"));
    const fRepo = textInput(p.repo, "作者/模型");
    const fHow = selectInput([["path", "檔名"], ["match", "檔名開頭"]], p.match ? "match" : "path");
    fHow.hidden = !allowMatch;
    const fVal = textInput(p.path || p.match, "例：vae/ae.safetensors");
    [fRepo, fVal].forEach((i) => imeGuard(i, () => {}));
    const rm = el("button", "btn sm", "移除");
    const item = { r, read: () => ({ role: fRole.value, repo: fRepo.value.trim(), [fHow.value]: fVal.value.trim() }) };
    rm.onclick = () => { rows.splice(rows.indexOf(item), 1); r.remove(); };
    r.append(fRole, fRepo, fHow, fVal, rm);
    rows.push(item);
    box.insertBefore(r, more);
  };
  const more = el("button", "btn sm", "加一個元件");
  more.onclick = () => add();
  box.appendChild(more);
  (parts.length ? parts : [{}]).forEach(add);
  return { node: box, read: () => rows.map((x) => x.read()) };
}

function sdDefaultsEditor(d, kind, samplers) {
  const f = el("div", "form-row");
  const w = numInput(d.width ?? 1024), h = numInput(d.height ?? 1024), st = numInput(d.steps ?? 20), cfg = numInput(d.cfg ?? 1);
  const sm = selectInput(samplers.map((x) => [x, x]), d.sampler || "euler");
  const fr = numInput(d.frames ?? 33), fps = numInput(d.fps ?? 24);
  const frBox = fieldBox("影格數（影片）", fr), fpsBox = fieldBox("每秒格數（影片）", fps);
  f.append(fieldBox("預設寬", w), fieldBox("預設高", h), fieldBox("步數", st), fieldBox("引導強度", cfg), fieldBox("取樣方法", sm), frBox, fpsBox);
  const setKind = (k) => { frBox.hidden = fpsBox.hidden = k !== "video"; };
  setKind(kind);
  return { node: f, setKind, read: () => ({ width: Number(w.value), height: Number(h.value), steps: Number(st.value), cfg: Number(cfg.value),
    sampler: sm.value, frames: Number(fr.value), fps: Number(fps.value) }) };
}

function sdCatalogEditor(e, meta, done) {
  const body = el("div");
  const f = el("div", "form-row");
  const fRepo = textInput(e?.repo, "主體所在的 repo，例：leejet/FLUX.1-schnell-gguf");
  fRepo.disabled = !!e;
  const fTitle = textInput(e?.title, "例：FLUX.1 schnell");
  const fKind = selectInput(Object.entries(meta.kinds), e?.kind || "image");
  const fVendor = textInput(e?.vendor, "例：Black Forest Labs");
  const fLic = textInput(e?.license, "例：apache-2.0");
  const fTags = textInput((e?.tags || []).join("、"), "例：快速、可商用（最多 6 個）");
  f.append(fieldBox("Hugging Face 名稱", fRepo), fieldBox("顯示名稱", fTitle), fieldBox("種類", fKind), fieldBox("來源", fVendor),
    fieldBox("授權", fLic), fieldBox("標籤", fTags));
  body.appendChild(f);
  const fDesc = el("textarea", "short");
  fDesc.value = e?.desc || "";
  fDesc.placeholder = "一句話：擅長什麼、適合誰用（最多 160 字）";
  body.appendChild(fieldBox("說明", fDesc));
  body.appendChild(el("h4", "pick-h", "元件"));
  body.appendChild(el("p", "small muted", "主體選「擴散模型」或「完整模型」，repo 要跟上面的 Hugging Face 名稱一樣。寫「檔名開頭」時，機器會在開頭相符的 .gguf 裡照記憶體挑量化，其他元件跟著主體的位元數。"));
  const parts = sdPartsEditor(e?.parts || [], meta.roles, true);
  body.appendChild(parts.node);
  body.appendChild(el("h4", "pick-h", "預設參數"));
  const defs = sdDefaultsEditor(e?.defaults || {}, e?.kind || "image", meta.samplers);
  fKind.onchange = (e) => defs.setKind(e.target.value);
  body.appendChild(defs.node);
  body.appendChild(el("h4", "pick-h", "版本與授權"));
  const lim = el("div", "form-row");
  const fMin = numInput(e?.min_build ?? "", "不限就留空");
  fMin.step = "1";
  lim.appendChild(fieldBox("最低畫圖引擎版本", fMin, "stable-diffusion.cpp 正式版 master- 後面的編號；這台比它舊就標「需要較新版畫圖引擎」，也不准產生"));
  const regBox = el("div", "chip-row");
  const regs = (meta.regions || []).map((c) => {
    const r = el("label", "check-row");
    const cb = el("input");
    cb.type = "checkbox";
    cb.checked = (e?.excluded_regions || []).includes(c);
    r.append(cb, document.createTextNode(" " + (SD_REGION[c] || c)));
    regBox.appendChild(r);
    return [c, cb];
  });
  lim.appendChild(fieldBox("授權不准使用的地區", regBox, "勾了會在清單與下載前標出來，只提醒、不擋"));
  body.appendChild(lim);
  const err = el("div");
  body.appendChild(err);
  [fRepo, fTitle, fVendor, fLic, fTags].forEach((i) => imeGuard(i, () => {}));
  const ov = modal({ title: e ? `編輯 ${e.title}` : "新增畫圖／影片模型", bodyNode: body, hasInput: true });
  ov.querySelector(".modal").classList.add("wide", "xwide");
  const b = formButton(ov, "儲存", "primary", async () => {
    b.textContent = "讀取 Hugging Face 中…";
    try {
      await api("/api/sd/catalog/save", { method: "POST", body: { repo: fRepo.value.trim(), title: fTitle.value.trim(), kind: fKind.value,
        vendor: fVendor.value.trim(), license: fLic.value.trim(), tags: fTags.value, desc: fDesc.value.trim(),
        parts: parts.read(), defaults: { ...(e?.defaults || {}), ...defs.read() }, min_build: fMin.value.trim(),
        excluded_regions: regs.filter(([, cb]) => cb.checked).map(([c]) => c) } });
    } catch (ex) { b.textContent = "儲存"; errNote(err, ex.message); return; }
    ov.remove();
    toast("已儲存", "ok");
    done();
  });
}

function sdCustomRemove(n, m, redraw) {
  const body = el("div");
  const r = el("label", "check-row");
  const cb = el("input");
  cb.type = "checkbox";
  r.append(cb, el("span", null, "這顆獨用的檔案也一起刪掉（不能復原）"));
  body.append(el("p", null, "從清單拿掉，檔案留在這台，之後可以再組一次。"), r);
  modal({ title: `移除 ${m.title}`, bodyNode: body, confirmText: "移除", danger: true, hasInput: true, onConfirm: async () => {
    try { await api(`/api/node/${n.id}/sd/delete`, { method: "POST", body: { id: m.id, keep_files: !cb.checked } }); } catch (ex) { toast(ex.message, "bad"); return; }
    toast("已移除", "ok");
    redraw();
  } });
}

// 用這台已經有的檔組一顆：選「跟哪一顆同一類」就沿用它的參數與元件種類，已經有的文字編碼器、VAE先幫忙選好
async function openSdCustom(n, rec, redraw) {
  const get = () => api(`/api/node/${n.id}/sd/files`);
  let have, meta;
  try { [have, meta] = await Promise.all([get(), api("/api/sd/catalog")]); } catch (ex) { toast(ex.message, "bad"); return; }
  const body = el("div");
  body.appendChild(el("p", "small muted", "清單上沒有的模型，只要檔案在這台就能用：挑主體，再配上它要的文字編碼器和VAE。配錯了不會弄壞東西，只是產不出圖。"));
  const fTitle = textInput("", "例：我的動畫風模型");
  fTitle.maxLength = 40;
  imeGuard(fTitle, () => {});
  const fBase = selectInput([["", "都不是，我自己填"], ...rec.items.map((it) => [it.repo, `${it.title}（${SD_KIND[it.kind]}）`])], "");
  const fKind = selectInput(Object.entries(meta.kinds), S.sdKind || "image");
  const kindBox = fieldBox("種類", fKind);
  const f = el("div", "form-row");
  f.append(fieldBox("名稱", fTitle), fieldBox("跟哪一顆同一類", fBase, "選了就沿用那一顆的步數、取樣方法與改圖方式"), kindBox);
  body.appendChild(f);

  const box = el("div", "sd-parts exact");
  let rows = [];
  const fileOpts = () => [["", "（不用）"], ...have.items.map((x) => [x.ref, `${x.name}（${fmt(x.size_gib)} GiB・${x.models.length ? x.models.join("、") : i18nText("自己匯入")}）`])];
  const add = (role, ref) => {
    const r = el("div", "sd-part sd-have");
    const fRole = selectInput(Object.entries(meta.roles), role);
    fRole.setAttribute("aria-label", "元件種類");
    const fRef = selectInput(fileOpts(), ref || "");
    fRef.dataset.i18nSkip = "";
    fRef.setAttribute("aria-label", "檔案");
    const rm = el("button", "btn sm", "移除");
    const item = { fRef, read: () => ({ role: fRole.value, have: fRef.value }) };
    rm.onclick = () => { rows = rows.filter((x) => x !== item); r.remove(); };
    r.append(fRole, fRef, rm);
    rows.push(item);
    box.insertBefore(r, more);
  };
  const more = el("button", "btn sm", "加一個元件");
  more.onclick = () => add("vae");
  box.appendChild(more);
  const defs = sdDefaultsEditor({}, fKind.value, meta.samplers);
  const defBox = el("div");
  defBox.append(el("h4", "pick-h", "預設參數"), defs.node);
  const setRows = () => {
    box.querySelectorAll(".sd-part").forEach((x) => x.remove());
    rows = [];
    const it = rec.items.find((x) => x.repo === fBase.value);
    const parts = it?.plans?.[0]?.parts || [{ role: "diffusion" }, { role: "clip_l" }, { role: "vae" }];
    const main = new Set(["diffusion", "model"]);
    parts.forEach((p) => add(p.role, main.has(p.role) ? "" : have.items.find((x) => p.repo && x.repo === p.repo && x.path === p.path)?.ref));
    kindBox.hidden = defBox.hidden = !!it;
  };
  fBase.onchange = setRows;
  fKind.onchange = (e) => defs.setKind(e.target.value);

  // 檔案還不在這台：直接上傳，傳完馬上出現在選單裡
  const pick = el("input");
  pick.type = "file";
  pick.accept = ".gguf,.safetensors,.sft";
  pick.hidden = true;
  const up = el("button", "btn sm", "上傳檔案到這台");
  const line = el("span", "small mono");
  let ctl = null;
  up.onclick = () => (ctl ? ctl.abort() : pick.click());
  pick.onchange = async (e) => {
    const file = e.currentTarget.files[0];
    e.currentTarget.value = "";
    if (!file) return;
    ctl = new AbortController();
    up.textContent = "停止上傳";
    try {
      await sdUpload(n.id, "model", file, (a, b) => { line.textContent = `${file.name}　${Math.floor((a / b) * 100)}%`; }, ctl.signal);
      have = await get();
      rows.forEach((r) => { const v = r.fRef.value; r.fRef.replaceChildren(...selectInput(fileOpts()).childNodes); r.fRef.value = v; });
      line.textContent = "上傳好了，在下面的選單裡";
    } catch (ex) { line.textContent = ex.name === "AbortError" ? "停下來了；再選同一個檔會接著送" : ex.message; }
    ctl = null;
    up.textContent = "上傳檔案到這台";
  };
  const upRow = el("div", "slot-actions sd-up-row");
  upRow.append(el("h4", "pick-h", "檔案"), el("span", "spacer"), line, pick, up);
  body.append(upRow);
  if (!have.items.length) body.appendChild(el("p", "note warn", "這台還沒有畫圖或影片的模型檔。先按「上傳檔案到這台」，或到清單下載一顆。"));
  body.append(box, defBox);
  const err = el("div");
  body.appendChild(err);
  setRows();
  const ov = modal({ title: `用這台的檔組一顆（${n.name}）`, bodyNode: body, hasInput: true });
  ov.querySelector(".modal").classList.add("wide", "xwide");
  ov.querySelector(".actions .btn").addEventListener("click", () => ctl?.abort());
  formButton(ov, "儲存", "primary", async () => {
    const it = rec.items.find((x) => x.repo === fBase.value);
    try {
      await api(`/api/node/${n.id}/sd/custom`, { method: "POST", body: { title: fTitle.value.trim(), base: fBase.value, kind: it ? it.kind : fKind.value,
        defaults: it ? {} : defs.read(), parts: rows.map((r) => r.read()).filter((p) => p.have) } });
    } catch (ex) { errNote(err, ex.message); return; }
    ov.remove();
    toast("已存成一顆模型，可以直接拿來用", "ok");
    redraw();
  });
}

// 手動組一顆不在清單上的模型；中國來源（含文字編碼器、VAE）照樣可以用，畫面上標出來
async function openSdManual(n) {
  let meta;
  try { meta = await api("/api/sd/catalog"); } catch (ex) { toast(ex.message, "bad"); return; }
  const body = el("div");
  body.appendChild(el("p", "note warn", "不在推薦清單上的模型可以在這裡自己組。中國來源的模型（文字編碼器、VAE 也算）照樣可以用，畫面上會標出來；政府案依規定不得使用。"));
  const f = el("div", "form-row");
  const fTitle = textInput("", "例：Qwen-Image Q4（測試）");
  const fKind = selectInput(Object.entries(meta.kinds), "image");
  const fTok = el("input");
  fTok.type = "password";
  fTok.autocomplete = "off";
  fTok.placeholder = "需要授權的 repo 才填";
  f.append(fieldBox("顯示名稱", fTitle), fieldBox("種類", fKind), fieldBox("Hugging Face 權杖", fTok, "只在這次下載用，不會存下來"));
  body.appendChild(f);
  body.appendChild(el("h4", "pick-h", "元件（每列一個檔，寫完整的檔名，含子資料夾）"));
  const parts = sdPartsEditor([], meta.roles, false);
  body.appendChild(parts.node);
  body.appendChild(el("h4", "pick-h", "預設參數"));
  const defs = sdDefaultsEditor({}, "image", meta.samplers);
  fKind.onchange = (e) => defs.setKind(e.target.value);
  body.appendChild(defs.node);
  const err = el("div");
  body.appendChild(err);
  imeGuard(fTitle, () => {});
  const ov = modal({ title: `手動組一顆（${n.name}）`, bodyNode: body, hasInput: true });
  ov.querySelector(".modal").classList.add("wide", "xwide");
  const b = formButton(ov, "開始下載", "primary", async () => {
    const title = fTitle.value.trim();
    const slug = (title.toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "") || "model").slice(0, 40);
    b.textContent = "核對檔案中…";
    try {
      const r = await api(`/api/node/${n.id}/sd/download`, { method: "POST", body: { token: fTok.value, manual: {
        id: `test-${slug}-${Math.random().toString(16).slice(2, 6)}`, title, kind: fKind.value, parts: parts.read(), defaults: defs.read() } } });
      toast(r.id ? "已開始下載" : "檔案都在了", "ok");
    } catch (ex) { b.textContent = "開始下載"; errNote(err, ex.message); return; }
    ov.remove();
    if (S.sdRec) delete S.sdRec[n.id];
    S.libTab = "sd";
    viewLib();
  });
}

async function doAction(node, s, action) {
  const key = node.id + "/" + s.id;
  const verbs = { start: "啟動", stop: "停止", restart: "重啟" };

  // 啟動與重啟前先問准入：這是整套東西最重要的一道
  if (action !== "stop") {
    let verdict;
    try { verdict = await api(`/api/node/${node.id}/admit/${s.id}`, { method: "POST" }); } catch (ex) {
      toast(ex.message, "bad"); return;
    }
    if (!verdict.allow) {
      const body = el("div");
      verdict.reasons.forEach((r) => body.appendChild(el("p", "note bad", r)));
      if (verdict.kv_note) body.appendChild(el("p", "note", verdict.kv_note));
      body.appendChild(el("p", "small muted",
        "強制執行可能讓這台機器記憶體耗盡。統一記憶體的機器一旦吃爆，不是服務掛掉而是整台卡死，要到現場重開。"));
      modal({
        title: `擋下來了：不建議${verbs[action]}「${s.role}」`,
        bodyNode: body, confirmText: "我知道風險，仍要執行", danger: true,
        onConfirm: () => run(node, s, action, true),
      });
      return;
    }
    if (verdict.warnings?.length) toast(verdict.warnings.join("；"), "");
  }

  if (action !== "start" && s.critical) {
    const body = el("div");
    body.appendChild(el("p", "note warn", s.note || "這是標記為關鍵的服務。"));
    body.appendChild(el("p", "small muted", `確定要${verbs[action]}「${slotName(s)}」？`));
    modal({
      title: `${verbs[action]}關鍵服務`, bodyNode: body,
      confirmText: `確定${verbs[action]}`, danger: true,
      onConfirm: () => run(node, s, action, true),
    });
    return;
  }
  await run(node, s, action, false);
}

async function run(node, s, action, force) {
  const key = node.id + "/" + s.id;
  const verbs = { start: "啟動", stop: "停止", restart: "重啟" };
  S.busy.add(key);
  render();
  try {
    await api(`/api/node/${node.id}/slot/${s.id}/${action}`, { method: "POST", body: { force } });
    toast(`${node.name} 的「${s.role}」已${verbs[action]}`, "ok");
  } catch (ex) {
    toast(`${verbs[action]}失敗：${ex.message}`, "bad");
  } finally {
    S.busy.delete(key);
    await refresh();
  }
}

/* ---------------------------------------------------------------- API 串接
   換完模型之後，IDE（GitHub Copilot、OpenCode、Continue、Cline…）與其他服務要知道四件事：
   打哪個網址、模型名稱、上下文多長、要不要金鑰。這裡讓管理者在網頁上改、看範例、實測。 */

// 哪些欄位算「有 API」：Strata 引擎，或能力標了文字／嵌入且有埠
const isLlm = (s) => s.kind === "llama" || s.kind === "strata" || s.kind in SIDE;
const isApiSlot = (s) => !!s.unit && !!s.port && (isLlm(s) || (s.caps || []).some((c) => c === "文字" || c === "嵌入"));

// 剛產生的金鑰只放在這個分頁的記憶體裡，重新整理就沒了（後端也只回這一次）
S.newKeys = S.newKeys || {};

function copyText(text) {
  const done = () => toast("已複製", "ok");
  if (navigator.clipboard?.writeText) {
    navigator.clipboard.writeText(text).then(done, () => fallback());
  } else fallback();
  function fallback() {
    const t = el("textarea");
    t.value = text;
    t.style.cssText = "position:fixed;left:-9999px";
    document.body.appendChild(t);
    t.select();
    try { document.execCommand("copy"); done(); } catch (_) { toast("複製失敗，請手動選取", "bad"); }
    t.remove();
  }
}

function copyRow(k, v, opts = {}) {
  const r = el("div", "copyrow");
  r.appendChild(el("span", "k", k));
  const val = el("code", "v", v ?? "—");
  r.appendChild(val);
  if (v && !opts.noCopy) {
    const b = el("button", "btn sm", "複製");
    b.onclick = () => copyText(v);
    r.appendChild(b);
  } else r.appendChild(el("span"));
  return r;
}

function apiOutTokens(info) {
  if (info.max_tokens) return info.max_tokens;
  return Math.min(16384, Math.floor((info.max_context || 32768) / 4));
}

/* 依目前設定產生各工具的設定範例。金鑰：剛產生的就直接填；設了但看不到就放提示字；沒設就不放。 */
function apiExamples(node, info, gwUrl) {
  // gwUrl 有給＝走加密入口：網址是主控台的 https，金鑰一定要帶（剛產生的個別金鑰會直接填入）
  const base = gwUrl || info.public_url;
  const name = info.model_name || "（模型名稱）";
  const ctx = info.max_context || 32768;
  const out = apiOutTokens(info);
  // 剛產生的個別金鑰：只在它能用這一格、而且還沒撤銷時才帶進範例（只授權別格的金鑰帶進來只會 403）
  const gk = S.gwKey;
  const gkOk = gk && (gk.slots === "*" || (gk.slots || []).includes(node.id + "/" + info.slot));
  const newKey = gwUrl ? (gkOk ? gk.key : null) : S.newKeys[node.id + "/" + info.slot];
  const needKey = !!gwUrl || !!info.api_key_set;
  const key = newKey || (needKey ? "<貼上金鑰>" : "");
  const label = `${info.role}（${node.name}）`;
  const pid = ("xconsole-" + node.name.replace(/[^\w]/g, "") + "-" + info.slot).toLowerCase();
  const j = (o) => JSON.stringify(o, null, 2);
  const origin = base.replace(/\/v1\/?$/, "");
  const ex = [];

  ex.push({
    key: "copilot", label: "GitHub Copilot（VS Code）",
    note: "貼進 VS Code 的 settings.json。也可以在 Copilot 對話框的模型選單 → 管理模型 → 新增「OpenAI Compatible」，"
      + "填同樣的網址與模型名稱。網址填到 /v1；若你的版本要求完整路徑，改填 " + base + "/chat/completions。",
    code: `"github.copilot.chat.customOAIModels": ${j({
      [name]: {
        name: label, url: base, toolCalling: info.tools !== false, vision: !!info.vision, thinking: false,
        maxInputTokens: ctx - out, maxOutputTokens: out, requiresAPIKey: needKey,
      },
    })}`,
  });
  ex.push({
    key: "fields", label: "GitHub Copilot 桌面版／其他 IDE",
    note: "只要工具有「OpenAI 相容（OpenAI Compatible）」的自訂提供者，就填這幾欄。",
    code: [
      `提供者類型   OpenAI Compatible`,
      `Base URL     ${base}`,
      `模型名稱     ${name}`,
      `API 金鑰     ${key || "不需要（工具要求必填就隨便填一串）"}`,
      `上下文長度   ${ctx}`,
      `輸出上限     ${out}`,
      `工具呼叫     ${info.tools === false ? "不支援" : "支援（代理模式可用）"}`,
      `看圖         ${info.vision ? "支援" : "不支援"}`,
    ].join("\n"),
  });
  const ocProvider = {
    npm: "@ai-sdk/openai-compatible", name: label,
    options: { baseURL: base, ...(needKey ? { apiKey: "{env:XCONSOLE_API_KEY}" } : {}) },
    models: { [name]: { name: info.model || name, tool_call: info.tools !== false, limit: { context: ctx, output: out } } },
  };
  ex.push({
    key: "opencode", label: "OpenCode",
    note: "存成專案根目錄的 opencode.json，或 ~/.config/opencode/opencode.json。"
      + (needKey ? "金鑰放在環境變數 XCONSOLE_API_KEY，不寫進設定檔。" : ""),
    code: j({ $schema: "https://opencode.ai/config.json", provider: { [pid]: ocProvider }, model: `${pid}/${name}` }),
  });
  ex.push({
    key: "continue", label: "Continue",
    note: "加進 ~/.continue/config.yaml 的 models。",
    code: [
      "models:",
      `  - name: ${label}`,
      "    provider: openai",
      `    model: ${name}`,
      `    apiBase: ${base}`,
      ...(key ? [`    apiKey: ${key}`] : []),
      "    roles: [chat, edit, apply]",
      ...(info.tools !== false ? ["    capabilities: [tool_use]"] : []),
      "    defaultCompletionOptions:",
      `      contextLength: ${ctx}`,
      `      maxTokens: ${out}`,
    ].join("\n"),
  });
  ex.push({
    key: "cline", label: "Cline／Roo Code",
    note: "設定 → API Provider 選「OpenAI Compatible」，填這幾欄。",
    code: [
      `Base URL         ${base}`,
      `API Key          ${key || "隨便填一串（伺服器沒設金鑰）"}`,
      `Model ID         ${name}`,
      `Context Window   ${ctx}`,
      `Max Output       ${out}`,
    ].join("\n"),
  });
  if ((info.dialects || []).includes("anthropic")) {
    ex.push({
      key: "claude", label: "Claude Code（Anthropic 介面）",
      note: "這個引擎也講 Anthropic 的 /v1/messages，Claude Code 可以直接接。",
      code: [
        `export ANTHROPIC_BASE_URL=${origin}`,
        `export ANTHROPIC_AUTH_TOKEN=${key || "none"}`,
        `export ANTHROPIC_MODEL=${name}`,
        "claude",
      ].join("\n"),
    });
  }
  ex.push({
    key: "curl", label: "curl",
    note: "在任何一台連得到的電腦上貼上執行，回「連線成功」就通了。",
    code: [
      `curl ${base}/chat/completions \\`,
      `  -H "Content-Type: application/json" \\`,
      ...(key ? [`  -H "Authorization: Bearer ${key}" \\`] : []),
      `  -d '${JSON.stringify({ model: name, messages: [{ role: "user", content: "請只回答：連線成功" }] })}'`,
    ].join("\n"),
  });
  ex.push({
    key: "python", label: "Python",
    note: "用官方 openai 套件（pip install openai）。串到自己的服務時照這樣寫。",
    code: [
      "from openai import OpenAI",
      "",
      `client = OpenAI(base_url="${base}", api_key=${key ? `"${key}"` : '"none"'})`,
      "r = client.chat.completions.create(",
      `    model="${name}",`,
      '    messages=[{"role": "user", "content": "請只回答：連線成功"}],',
      ")",
      "print(r.choices[0].message.content)",
    ].join("\n"),
  });
  return ex;
}

function apiSteps(info) {
  const t = info.last_test;
  const steps = [
    { t: "確認服務在跑", why: "IDE 打過來要有人接；沒在跑就先到「模型 › 執行模型」啟動",
      done: !!info.online, need: "（服務沒有回應）" },
    { t: "確認網址、模型名稱與上下文", why: "這三個要原封不動填進 IDE；上下文不夠，IDE 一輪的提示就送不出去",
      done: !!info.online && !!info.model_name && (info.served || []).some((m) => m.id === info.model_name) },
    { t: "決定要不要金鑰", why: "有金鑰才不會讓內網任何人都能用；開了之後每個工具都要補上金鑰",
      done: !!info.api_key_set, optional: true },
    { t: "實測一次", why: "從這台本機、主控台經網路、加密入口各打一次，連工具呼叫一起驗，確認 IDE 真的連得上",
      done: !!(t && t.ok) },
    { t: "關掉明文直連", why: "老師都改用加密入口之後再關；關掉之後金鑰與對話不再以明文在網路上傳",
      done: info.bind === "127.0.0.1", optional: true },
  ];
  const firstOpen = steps.findIndex((s) => !s.done && !s.optional);
  steps.forEach((s, i) => {
    if (s.done) s.state = "done";
    else if (s.optional && (firstOpen === -1 || i < firstOpen)) s.state = "skip";
    else if (i === firstOpen) s.state = "now";
    else s.state = "blocked";
  });
  return steps;
}

/* ---------------------------------------------------------------- 加密入口與金鑰
   IDE 改填主控台的 https 網址（/v1），每位老師或每門課各用一把金鑰；撤銷一把不影響其他人。
   完整金鑰只在產生當下回一次，存在這個分頁的記憶體裡讓設定範例帶入，重新整理就沒了。 */

const KEY_STATE = { active: "使用中", revoked: "已撤銷", expired: "已過期" };

function slotLabel(sk) {
  if (sk === "*") return "全部";
  const [nid, sid] = sk.split("/");
  const n = (S.fleet?.nodes || []).find((x) => x.id === nid);
  const sl = (n?.state?.slots || []).find((x) => x.id === sid);
  return n ? `${n.name} ${sl ? sl.role : sid}` : sk;
}

function gatewayCard(list, onData) {
  const c = isAdmin() ? card("加密入口與金鑰", "IDE 填這個 https 網址，每位老師或每門課各用一把金鑰；撤銷一把，其他人不受影響")
    : card("我的 API 金鑰", "IDE 填這個 https 網址與你自己的金鑰；金鑰外流就撤銷再產生一把，不影響別人");
  const body = el("div");
  c.appendChild(body);
  const reload = () => {
    loading(body);
    api("/api/keys").then((d) => { renderKeys(body, d, list, reload); onData?.(d); })
      .catch((ex) => { body.textContent = ""; body.appendChild(el("p", "note bad", ex.message)); });
  };
  reload();
  return c;
}

function renderKeys(body, d, list, reload) {
  body.textContent = "";
  S.gwUrl = d.url;
  body.appendChild(copyRow("網址（Base URL）", d.url));
  body.appendChild(el("p", "small muted", (isAdmin() ? "模型名稱照下面各格的填。" : "")
    + "金鑰只在產生當下顯示一次，主控台只留雜湊；忘了就撤銷再產生一把。"));
  const bar = el("div", "slot-actions");
  const add = el("button", "btn primary", "產生金鑰");
  add.onclick = () => keyForm(null, list, reload);
  bar.appendChild(add);
  if (isAdmin()) {
    const urlb = el("button", "btn", "修改網址");
    urlb.onclick = () => gatewayUrlForm(d, reload);
    bar.appendChild(urlb);
  } else if (d.max_own) {
    bar.appendChild(el("span", "small muted", `每個人最多 ${d.max_own} 把有效的金鑰`));
  }
  body.appendChild(bar);
  if (!d.items.length) {
    body.appendChild(el("p", "note", isAdmin() ? "還沒有金鑰。按「產生金鑰」替每位老師或每門課各發一把。"
      : "你還沒有金鑰。按「產生金鑰」產生一把，貼到 IDE 的 API 金鑰欄。"));
    return;
  }
  const sb = el("div", "scrollbox");
  const tb = el("table", "api-table");
  const hr = el("tr");
  const own = isAdmin();                       // 管理員看全部：多一欄是誰的（使用者自己產生的，或管理員發的）
  ["名稱", ...(own ? ["擁有者"] : []), "金鑰開頭", "能用的模型", "畫圖與影片", "同時上限", "本月請求", "本月 token（輸入／輸出）", "最後使用", "狀態", ""]
    .forEach((h) => hr.appendChild(el("th", null, h)));
  const th = el("thead");
  th.appendChild(hr);
  tb.appendChild(th);
  const tbody = el("tbody");
  d.items.forEach((k) => {
    const tr = el("tr");
    const u = k.usage || {};
    const slots = k.slots === "*" ? "全部" : (k.slots || []).map(slotLabel).join("、");
    const cells = [k.name, ...(own ? [k.owner || (k.source === "legacy" ? "直連金鑰" : "管理員發的")] : []), `${k.prefix}…`, slots,
      k.media ? "可以" : "不行", String(k.max_inflight), int(u.requests), `${int(u.prompt_tokens)}／${int(u.completion_tokens)}`,
      k.last_used ? new Date(k.last_used * 1000).toLocaleString(uiLocale(), { hour12: false }) : "還沒用過",
      KEY_STATE[k.state] + (k.expires && k.state === "active" ? `（${new Date(k.expires * 1000).toLocaleDateString(uiLocale())} 到期）` : "")];
    cells.forEach((v, i) => tr.appendChild(el("td", i === (own ? 2 : 1) ? "mono" : null, v)));
    const act = el("td");
    if (k.state !== "revoked") {
      const e = el("button", "btn sm", "修改");
      e.onclick = () => keyForm(k, list, reload);
      const r = el("button", "btn sm danger", "撤銷");
      r.onclick = () => {
        const dd = el("div");
        dd.appendChild(el("p", "note warn", `撤銷「${k.name}」之後，用這把金鑰的工具會立刻連不上，不能復原；其他金鑰不受影響。`));
        if (k.source === "legacy") dd.appendChild(el("p", "small muted", "這是模型的直連金鑰（大家共用一把），自動加進加密入口。撤銷前先確認最後使用時間：還有人在用，就先發新金鑰給他。"));
        modal({ title: "撤銷金鑰", bodyNode: dd, confirmText: "撤銷", danger: true, onConfirm: async () => {
          try {
            await api(`/api/keys/${k.id}/revoke`, { method: "POST", body: {} });
            if (S.gwKey?.id === k.id) S.gwKey = null;           // 撤銷了就不再帶進範例
            toast("已撤銷", "ok");
          } catch (ex) { toast(ex.message, "bad"); }
          reload();
        } });
      };
      act.appendChild(e);
      act.appendChild(r);
    }
    tr.appendChild(act);
    tbody.appendChild(tr);
  });
  tb.appendChild(tbody);
  sb.appendChild(tb);
  body.appendChild(sb);
}

function keyForm(k, list, done, pre) {
  // pre：上一次送出被擋下時填的值（彈窗按下就關了，錯誤時重開並帶回原本填的，不用重打）
  const v = pre || (k ? { name: k.name, slots: k.slots, max_inflight: k.max_inflight, media: k.media } : { slots: "*", max_inflight: 2 });
  const d = el("div", "form-row");
  const fld = (label, input, hint) => {
    const w = el("div");
    w.appendChild(el("label", null, label));
    w.appendChild(input);
    if (hint) w.appendChild(el("div", "assume", hint));
    d.appendChild(w);
    return input;
  };
  const fName = el("input");
  fName.value = v.name || "";
  fName.placeholder = isAdmin() ? "例：資工系 王老師、機器學習（週三）" : "例：我的筆電 VS Code";
  fld("名稱", fName, isAdmin() ? "撤銷時靠這個認是誰的" : "撤銷時靠這個認是哪一把");
  const all = el("label", "check-row");
  const fAll = el("input");
  fAll.type = "checkbox";
  fAll.checked = v.slots === "*";
  all.appendChild(fAll);
  all.appendChild(el("span", null, "全部模型（之後新開的也能用）"));
  const box = el("div");
  box.appendChild(all);
  const picks = list.map(([n, sl]) => {
    const r = el("label", "check-row");
    const cb = el("input");
    cb.type = "checkbox";
    cb.value = `${n.id}/${sl.id}`;
    cb.checked = v.slots !== "*" && (v.slots || []).includes(cb.value);
    r.appendChild(cb);
    r.appendChild(el("span", null, `${n.name} ${slotName(sl)}`));
    box.appendChild(r);
    return cb;
  });
  const sync = () => picks.forEach((cb) => { cb.disabled = fAll.checked; cb.parentNode.classList.toggle("disabled", fAll.checked); });
  fAll.onchange = sync;
  sync();
  fld("能用的模型", box);
  const mr = el("label", "check-row");
  const fMedia = el("input");
  fMedia.type = "checkbox";
  fMedia.checked = !!v.media;
  mr.append(fMedia, el("span", null, "可以用畫圖與影片"));
  fld("畫圖與影片", mr, "勾了，拿這把金鑰的程式就能請這裡產圖、產影片；會佔用顯示卡，不需要就不要勾。管理員也要在畫圖、影片頁打開「開放程式使用」");
  const fIn = el("input");
  fIn.type = "number";
  fIn.min = "1";
  fIn.max = "16";
  fIn.value = String(v.max_inflight || 2);
  fld("同時進行的請求上限", fIn, "一個人同時最多送幾個請求，免得把整台佔滿；一般 2 就夠");
  const fExp = el("input");
  fExp.type = "number";
  fExp.min = "0";
  fExp.max = "3650";
  fExp.value = v.expires_days !== undefined ? String(v.expires_days) : k ? "" : "0";
  fExp.placeholder = k ? "留空＝不改" : "";
  fld("有效天數", fExp, k ? "從現在起算；0＝不到期；留空＝不改" : "0＝不到期；給一學期用可以填 150");
  [fName, fIn, fExp].forEach((i) => imeGuard(i, () => {}));
  modal({ title: k ? `修改金鑰：${k.name}` : "產生金鑰", bodyNode: d, hasInput: true, confirmText: k ? "儲存" : "產生", onConfirm: async () => {
    const body = { name: fName.value.trim(), slots: fAll.checked ? "*" : picks.filter((cb) => cb.checked).map((cb) => cb.value),
      max_inflight: Number(fIn.value), media: fMedia.checked };
    if (fExp.value !== "") body.expires_days = Number(fExp.value);
    try {
      const r = await api(k ? `/api/keys/${k.id}/update` : "/api/keys/create", { method: "POST", body });
      if (r.key) { S.gwKey = { key: r.key, id: r.item.id, slots: r.item.slots }; showGatewayKey(r.key, r.url, body.name); } else {
        if (S.gwKey?.id === k?.id) S.gwKey.slots = r.item.slots;      // 改了能用的模型：範例帶不帶這把跟著改
        toast("已儲存", "ok");
      }
      done();
    } catch (ex) { toast(ex.message, "bad"); keyForm(k, list, done, body); }
  } });
  fName.focus();
}

function showGatewayKey(key, url, name) {
  const d = el("div");
  d.appendChild(el("p", "note warn", "這把金鑰只顯示這一次。關掉之後主控台不會再顯示它，請現在交給使用的人。"));
  d.appendChild(copyRow("名稱", name, { noCopy: true }));
  d.appendChild(copyRow("網址（Base URL）", url));
  d.appendChild(copyRow("金鑰", key));
  d.appendChild(el("p", "small muted", "在這個分頁重新整理之前，各格 API 串接頁的設定範例會直接帶入這把金鑰。"));
  keyModal("新的金鑰", d);
}

/* ---- 畫圖與影片的API範例：網址與金鑰跟對話模型共用，模型名稱帶這裡實際裝好的 */
function mediaExamples(d) {
  const key = S.gwKey?.key || "<貼上金鑰>", url = d.url;
  const of = (kind) => (d.media_models || []).find((m) => m.kind === kind)?.id || "（模型名稱）";
  const img = of("image"), vid = of("video"), auth = `  -H "Authorization: Bearer ${key}" \\`;
  const save = "| python3 -c \"import sys,json,base64; open('out.png','wb').write(base64.b64decode(json.load(sys.stdin)['data'][0]['b64_json']))\"";
  return [
    { key: "img", label: "產圖", note: "送出後等到圖產好才回，圖片以base64放在回應裡；一次最多10張，用n指定。", code: [
      `curl ${url}/images/generations \\`, auth, '  -H "Content-Type: application/json" \\',
      `  -d '${JSON.stringify({ model: img, prompt: "a red fox in the snow, morning light", size: "1024x1024", n: 1 })}' \\`, `  ${save}`].join("\n") },
    { key: "edit", label: "改圖", note: "附上1～4張圖，照prompt修改；一張最大4 MB，收PNG、JPEG、WebP。", code: [
      `curl ${url}/images/edits \\`, auth, `  -F model=${img} \\`, '  -F prompt="change the background to a beach" \\',
      '  -F "image[]=@photo.png" \\', `  ${save}`].join("\n") },
    { key: "vid", label: "產影片", note: "影片要排隊，先拿到工作編號，再查進度，好了才下載MP4。編號只有建立它的那把金鑰看得到，影片留7天。", code: [
      "# 1. 建立工作，回應的id就是工作編號", `curl ${url}/videos \\`, auth, '  -H "Content-Type: application/json" \\',
      `  -d '${JSON.stringify({ model: vid, prompt: "waves on a beach at sunset", seconds: 3 })}'`, "",
      "# 2. 查進度：status變成completed就是好了", `curl ${url}/videos/<工作編號> -H "Authorization: Bearer ${key}"`, "",
      "# 3. 下載MP4", `curl ${url}/videos/<工作編號>/content -H "Authorization: Bearer ${key}" -o out.mp4`, "",
      "# 不要了就取消", `curl -X POST ${url}/videos/<工作編號>/cancel -H "Authorization: Bearer ${key}"`].join("\n") },
    { key: "py", label: "Python", note: "用官方openai套件（pip install openai）。", code: [
      "import base64", "from openai import OpenAI", "", `client = OpenAI(base_url="${url}", api_key="${key}", timeout=900)`, "",
      `r = client.images.generate(model="${img}", prompt="a red fox in the snow", size="1024x1024")`,
      'open("out.png", "wb").write(base64.b64decode(r.data[0].b64_json))', "",
      `v = client.videos.create_and_poll(model="${vid}", prompt="waves on a beach at sunset", seconds="3")`,
      'client.videos.download_content(v.id).write_to_file("out.mp4")'].join("\n") },
  ];
}
function mediaApiCard() {
  const c = card("畫圖與影片的API", "網址與金鑰跟上面同一組，格式跟OpenAI相同");
  const body = el("div");
  c.appendChild(body);
  c.fill = (d) => {
    body.textContent = "";
    const on = d.media || {}, rows = d.media_models || [];
    const chips = el("div", "chip-row");
    [["image", "畫圖"], ["video", "影片"]].forEach(([k, t]) => chips.appendChild(el("span", "chip" + (on[k] ? " ok" : ""), `${t}：${on[k] ? "開放中" : "還沒開放"}`)));
    body.appendChild(chips);
    if (!on.image && !on.video) {
      body.appendChild(el("p", "note", isAdmin() ? "現在程式還不能用。到「創作 › 畫圖」或「生成影片」，按右上角的「開放程式使用」，再把金鑰的「可以用畫圖與影片」勾起來。"
        : "管理員還沒開放程式使用，需要的話請找管理員。"));
      if (isAdmin()) {
        const b = el("button", "btn sm primary", "到畫圖頁打開");
        b.onclick = () => goPage("image");
        body.appendChild(b);
      }
      return;
    }
    const names = rows.filter((m) => on[m.kind]);
    if (!names.length) body.appendChild(el("p", "note", "還沒有裝好的畫圖或影片模型；先到「創作 › 畫圖與影片模型」下載一顆。"));
    names.slice(0, 6).forEach((m) => body.appendChild(copyRow(`${m.title}（${SD_KIND[m.kind]}）`, m.id)));
    if (names.length > 6) body.appendChild(el("p", "small muted", "其餘的模型名稱可以用 /v1/models 查到。"));
    const exs = mediaExamples(d).filter((x) => (x.key === "vid" ? on.video : x.key === "py" ? on.image && on.video : on.image));
    const tabs = el("div", "tabbar"), note = el("p", "small muted"), pre = el("pre", "code"), acts = el("div", "slot-actions");
    const cp = el("button", "btn sm", "複製這段");
    const show = (x) => {
      S.mediaTab = x.key;
      [...tabs.children].forEach((b) => b.setAttribute("aria-current", String(b.dataset.k === x.key)));
      setText(note, x.note);
      pre.textContent = x.code;
      cp.onclick = () => copyText(x.code);
    };
    exs.forEach((x) => { const b = el("button", null, x.label); b.dataset.k = x.key; b.onclick = () => show(x); tabs.appendChild(b); });
    acts.appendChild(cp);
    body.append(tabs, note, pre, acts);
    show(exs.find((x) => x.key === S.mediaTab) || exs[0]);
  };
  return c;
}

function gatewayUrlForm(d, done) {
  const w = el("div", "form-row");
  const f = el("input");
  f.value = d.url_custom ? d.url : "";
  f.placeholder = d.url;
  const b = el("div");
  b.appendChild(el("label", null, "加密入口網址"));
  b.appendChild(f);
  b.appendChild(el("div", "assume", "留空＝主控台憑證上的第一個名稱加 9400 埠。前面另有反向代理（例如走 443）時改成那個，要 https:// 開頭、/v1 結尾"));
  w.appendChild(b);
  imeGuard(f, () => {});
  modal({ title: "加密入口網址", bodyNode: w, hasInput: true, confirmText: "儲存", onConfirm: async () => {
    try { await api("/api/keys/settings", { method: "POST", body: { public_url: f.value.trim() } }); toast("已儲存", "ok"); } catch (ex) { toast(ex.message, "bad"); }
    done();
  } });
}

/* 全部機器的 API 一覽：要串 IDE 或其他服務時，從這裡挑一個 */
function viewApis() {
  const main = $("#main");
  main.textContent = "";
  const wrap = el("div", "wrap");
  main.appendChild(wrap);
  const list = [];
  (S.fleet.nodes || []).forEach((n) => (n.state?.slots || []).filter(isApiSlot).forEach((s) => list.push([n, s])));
  const mediaC = mediaApiCard();
  wrap.appendChild(gatewayCard(list, mediaC.fill));
  const c = card("各格的 API", "每一格的模型名稱、上下文與直連網址；改設定、實測、看工具設定範例按右邊的按鈕");
  if (!list.length) {
    c.appendChild(el("p", "note", "目前沒有提供 API 的模型。先到「模型 › 執行模型」啟動一顆文字模型。"));
    wrap.append(c, mediaC);
    return;
  }
  const sb = el("div", "scrollbox");
  const tb = el("table", "api-table");
  const th = el("thead");
  const hr = el("tr");
  ["機器", "欄位", "模型名稱（填進 IDE）", "直連網址", "上下文", "直連金鑰", "上次實測", ""].forEach((h) => hr.appendChild(el("th", null, h)));
  th.appendChild(hr);
  tb.appendChild(th);
  const body = el("tbody");
  list.forEach(([n, s]) => {
    const tr = el("tr");
    const cells = [n.name, `${slotName(s)}`, "讀取中…", "", int(s.config?.max_context), "", "", ""].map((v) => el("td", null, v));
    cells.forEach((td) => tr.appendChild(td));
    cells[2].className = "mono";
    cells[3].className = "mono";
    const b = el("button", "btn sm primary", "設定與實測");
    b.onclick = () => go(`api:${n.id}:${s.id}`);
    cells[7].textContent = "";
    cells[7].appendChild(b);
    tr.style.cursor = "pointer";
    tr.onclick = (e) => { if (e.target.tagName !== "BUTTON") go(`api:${n.id}:${s.id}`); };
    body.appendChild(tr);
    api(`/api/node/${n.id}/apiinfo/${s.id}/brief`).then((info) => {
      cells[2].textContent = info.model_name || "—";
      cells[3].textContent = info.bind === "127.0.0.1" ? "已關閉（只走加密入口）" : info.public_url;
      cells[4].textContent = int(info.max_context);
      cells[5].textContent = info.api_key_set ? "有" : "沒有";
      cells[6].textContent = info.last_test
        ? `${info.last_test.ok ? "通過" : "失敗"}・${new Date(info.last_test.at * 1000).toLocaleString(uiLocale(), { hour12: false })}` : "還沒測";
    }).catch((ex) => { cells[2].textContent = ex.message; });
  });
  tb.appendChild(body);
  sb.appendChild(tb);
  c.appendChild(sb);
  c.appendChild(el("p", "small muted", "直連網址是 http：金鑰與對話內容會以明文在網路上傳。老師都改用上面的加密入口之後，"
    + "可以到各格的頁面把直連關掉（只走加密入口）。"));
  wrap.append(c, mediaC);
}

async function viewApi() {
  const [, nodeId, slotId] = S.view.split(":");
  const node = S.fleet.nodes.find((x) => x.id === nodeId);
  const main = $("#main");
  main.textContent = "";
  const wrap = el("div", "wrap");
  main.appendChild(wrap);
  if (!node) { go("apis"); return; }
  const slot = (node.state?.slots || []).find((x) => x.id === slotId) || { role: slotId };

  const head = card(`API 串接：${node.name} ${slotName(slot)}`,
    [slot.model, slot.quant].filter(Boolean).join(" ") || "");
  wrap.appendChild(head);
  loading(head.appendChild(el("div")));
  let info;
  try {
    [info, S.gwInfo] = await Promise.all([api(`/api/node/${nodeId}/apiinfo/${slotId}`), api("/api/keys").catch(() => null)]);
  } catch (ex) {
    head.lastChild.textContent = "";
    head.lastChild.appendChild(el("p", "note bad", ex.message));
    return;
  }
  if (S.view !== `api:${nodeId}:${slotId}`) return;     // 讀取期間使用者已經切走
  head.lastChild.remove();
  if (S.apiNotice?.[nodeId + "/" + slotId]) {
    head.appendChild(el("p", "note warn", S.apiNotice[nodeId + "/" + slotId]));
    delete S.apiNotice[nodeId + "/" + slotId];
  }
  head.appendChild(renderSteps(apiSteps(info)));

  /* ---- 連線資訊 ｜ 設定 */
  const pair = el("div", "grid pair");
  wrap.appendChild(pair);
  const ci = card("連線資訊", info.online ? "服務有回應" : "服務沒有回應");
  const newKey = S.newKeys[nodeId + "/" + slotId];
  const lanOff = info.bind === "127.0.0.1";
  if (S.gwInfo) ci.appendChild(copyRow("加密入口網址（建議）", S.gwInfo.url));
  ci.appendChild(copyRow("直連網址", lanOff ? "已關閉（只聽這台自己）" : info.public_url, { noCopy: lanOff }));
  ci.appendChild(copyRow("模型名稱", info.model_name));
  ci.appendChild(copyRow("上下文長度", info.max_context ? String(info.max_context) : null));
  ci.appendChild(copyRow("單次輸出上限", info.max_tokens ? String(info.max_tokens) : `引擎預設（範例填 ${apiOutTokens(info)}）`, { noCopy: !info.max_tokens }));
  if (S.gwInfo) ci.appendChild(copyRow("加密入口的金鑰", "每人一把，在「API 串接」頁產生", { noCopy: true }));
  ci.appendChild(copyRow("直連金鑰", lanOff ? "主控台內部使用，不顯示" : newKey || (info.api_key_set ? "已設定（只在產生當下顯示一次）" : "沒有設定"),
    { noCopy: !newKey || lanOff }));
  ci.appendChild(copyRow("支援的介面", (info.dialects || []).map((d) => ({ openai: "OpenAI", anthropic: "Anthropic", responses: "Responses" }[d])).join("、"), { noCopy: true }));
  ci.appendChild(copyRow("工具呼叫／看圖", `${info.tools === false ? "不支援" : info.tools ? "支援" : "未知"}／${info.vision ? "支援" : "不支援"}`, { noCopy: true }));
  if ((info.served || []).length && !(info.served || []).some((m) => m.id === info.model_name)) {
    ci.appendChild(el("p", "note warn", `服務實際回報的模型名稱是 ${info.served.map((m) => m.id).join("、")}，跟設定檔不一致，IDE 請填實際的那個。`));
  }
  if (!info.online) ci.appendChild(el("p", "note bad", `本機打 :${info.port}/v1/models 沒有回應（${info.status || "連不上"}）。`));
  pair.appendChild(ci);

  const fc = card("設定", info.editable ? "改完會重啟這個模型並用新設定實際打一次，打不通自動換回" : "這個服務的設定檔不由 xConsole 管理，只能改對外網址");
  const form = el("div", "form-row");
  const field = (label, input, hint) => {
    const w = el("div");
    w.appendChild(el("label", null, label));
    w.appendChild(input);
    if (hint) w.appendChild(el("div", "assume", hint));
    form.appendChild(w);
    return input;
  };
  const mk = (type, val, ph) => { const i = el("input"); i.type = type; i.value = val ?? ""; if (ph) i.placeholder = ph; return i; };
  const fUrl = field("對外網址", mk("text", info.public_url_custom ? info.public_url : "", info.default_url),
    "IDE 所在的電腦要打的位址。留空＝這台的 IP 與埠；前面有反向代理或內部網域時改成那個");
  const fName = field("模型名稱", mk("text", info.model_name), "IDE 裡填的就是這個；自己取過的名稱，換模型時會沿用");
  const fCtx = field("上下文長度（token）", mk("number", info.max_context), "調大前會先做記憶體試算，不夠會擋下");
  const fOut = field("單次輸出上限（token）", mk("number", info.max_tokens || "", "留空＝引擎預設"), "要小於上下文長度");
  const fKey = el("select");
  [["keep", info.api_key_set ? "維持現在的金鑰" : "維持不使用金鑰"], ["new", info.api_key_set ? "重新產生金鑰（舊的立即失效）" : "產生金鑰"],
    ...(info.api_key_set ? [["none", "不使用金鑰"]] : [])].forEach(([v, t]) => { const o = el("option", null, t); o.value = v; fKey.appendChild(o); });
  field("API 金鑰", fKey, "金鑰只在產生的當下顯示一次；之後忘了就重新產生");
  [fName, fCtx, fOut].forEach((i) => { if (!info.editable) i.disabled = true; });
  if (!info.editable) fKey.disabled = true;
  fc.appendChild(form);
  const save = el("button", "btn primary", "儲存");
  const acts = el("div", "slot-actions");
  acts.appendChild(save);
  fc.appendChild(acts);
  [fUrl, fName, fCtx, fOut].forEach((i) => imeGuard(i, () => save.click()));
  pair.appendChild(fc);

  save.onclick = () => {
    const body = {};
    const url = fUrl.value.trim();
    if (url !== (info.public_url_custom ? info.public_url : "")) body.public_url = url;
    if (info.editable) {
      if (fName.value.trim() !== (info.model_name || "")) body.model_name = fName.value.trim();
      if (Number(fCtx.value) !== Number(info.max_context)) body.max_context = Number(fCtx.value);
      if ((fOut.value || "") !== String(info.max_tokens || "")) body.max_tokens = fOut.value ? Number(fOut.value) : null;
      if (fKey.value !== "keep") body.key = fKey.value;
    }
    if (!Object.keys(body).length) { toast("沒有變更"); return; }
    const restart = ["model_name", "max_context", "max_tokens", "key"].some((k) => k in body);
    const send = async (force) => {
      save.disabled = true;
      save.textContent = restart ? "套用中，模型重新載入約一到兩分鐘…" : "儲存中…";
      try {
        const r = await api(`/api/node/${nodeId}/apiinfo/${slotId}/settings`, { method: "POST", body: { ...body, force } });
        if (r.api_key) {
          S.newKeys[nodeId + "/" + slotId] = r.api_key;
          showNewKey(r.api_key);
        } else if (body.key === "none") delete S.newKeys[nodeId + "/" + slotId];
        toast(r.message || "已儲存", "ok");
      } catch (ex) {
        const v = ex.data?.admit;
        if (v && !force) {
          const d = el("div");
          v.reasons.forEach((x) => d.appendChild(el("p", "note bad", x)));
          modal({ title: "上下文調大之後記憶體不夠", bodyNode: d, confirmText: "我知道風險，仍要套用", danger: true, onConfirm: () => send(true) });
        } else toast(ex.message, "bad");
      }
      viewApi();
    };
    if (!restart) { send(false); return; }
    const d = el("div");
    d.appendChild(el("p", "small muted", "會改寫這個模型的設定檔（先自動備份）並重啟；重啟期間這個模型的 API 會中斷約一到兩分鐘。"
      + "套用後會用新設定實際打一次，打不通就自動換回原本的設定。"));
    if (slot.critical) d.appendChild(el("p", "note warn", slot.note || "這是標記為關鍵的服務。"));
    if ("model_name" in body) d.appendChild(el("p", "note warn", `模型名稱改成 ${body.model_name} 之後，所有已串接的工具都要改成新名稱。`));
    if (body.key === "new") d.appendChild(el("p", "note warn", info.api_key_set ? "舊金鑰會立即失效，所有已串接的工具都要換上新金鑰。" : "開了金鑰之後，所有已串接的工具都要補上金鑰才連得上。"));
    if (body.key === "none") d.appendChild(el("p", "note warn", "拿掉金鑰之後，內網任何連得到這台的人都能使用這個模型。"));
    modal({ title: "套用並重啟", bodyNode: d, confirmText: "套用並重啟", danger: !!slot.critical, onConfirm: () => send(false) });
  };

  /* ---- 直連（明文）或只走加密入口 */
  let dc = null;
  if (info.editable) {
    dc = card("明文直連", lanOff ? `已關閉：模型只聽這台自己，外面只能經加密入口連` : `開著：別台電腦可以用 ${info.public_url} 直接連（http，明文）`);
    dc.appendChild(el("p", "small muted", lanOff
      ? "要讓 IDE 再直連，按下面重新開放，再到「設定」產生一把直連金鑰（模型現在用的是只有主控台知道的內部金鑰）。"
      : "老師都改用加密入口之後再關。關的時候會把現在的直連金鑰先加進加密入口（經加密入口照樣能用，等你確認大家都換了再撤銷），"
        + "再讓模型改聽這台自己並換上一把內部金鑰，然後重啟模型。"));
    const db = el("button", "btn " + (lanOff ? "" : "primary"), lanOff ? "重新開放直連" : "改成只走加密入口");
    // 直連本來就沒有金鑰：沒有舊金鑰可以搬過去，加密入口又一定要金鑰。先要有一把能用這格的個別金鑰發下去才能關
    const sk = nodeId + "/" + slotId;
    const usable = (S.gwInfo?.items || []).filter((k) => k.state === "active" && (k.slots === "*" || (k.slots || []).includes(sk)));
    const keyless = !lanOff && !info.api_key_set;
    if (keyless) {
      dc.appendChild(el("p", "note warn", usable.length
        ? "現在直連不用金鑰，加密入口一定要金鑰：關掉之後，還沒拿到個別金鑰的人會立刻連不上。先確認每個人都已經換成加密入口的網址與個別金鑰。"
        : "現在直連不用金鑰，加密入口一定要金鑰，而且還沒有任何一把能用這一格。請先在「API 串接」頁產生金鑰發給要用的人，再回來關直連。"));
      if (!usable.length) db.disabled = true;
    }
    db.onclick = () => {
      const d = el("div");
      d.appendChild(el("p", "small muted", "會重啟這個模型，重啟期間 API 中斷約一到兩分鐘；套用後實際打一次，打不通就自動換回。"));
      if (slot.critical) d.appendChild(el("p", "note warn", slot.note || "這是標記為關鍵的服務，請排在不上課的時段。"));
      if (!lanOff) d.appendChild(el("p", "note warn", keyless
        ? `還在用直連網址的工具會連不上，要改成加密入口的網址，並換上個別金鑰（目前有 ${usable.length} 把能用這一格）。`
        : "還在用直連網址的工具會連不上，要改成加密入口的網址（金鑰可以先不換）。"));
      modal({ title: lanOff ? "重新開放直連" : "改成只走加密入口", bodyNode: d, confirmText: "套用並重啟", danger: !!slot.critical, onConfirm: async () => {
        db.disabled = true;
        db.textContent = "套用中，模型重新載入約一到兩分鐘…";
        try {
          const r = await api(`/api/node/${nodeId}/apiinfo/${slotId}/gateway`, { method: "POST", body: { only: !lanOff } });
          toast(r.message || "已套用", "ok");
        } catch (ex) { toast(ex.message, "bad"); }
        viewApi();
      } });
    };
    const da = el("div", "slot-actions");
    da.appendChild(db);
    dc.appendChild(da);
  }

  /* ---- 實測 ｜ 工具設定範例 */
  const pair2 = el("div", "grid pair");
  wrap.appendChild(pair2);
  const tc = card("實測", info.last_test ? `上次：${info.last_test.ok ? "通過" : "失敗"}・${new Date(info.last_test.at * 1000).toLocaleString(uiLocale(), { hour12: false })}（台北時間）` : "還沒測過");
  tc.appendChild(el("p", "small muted", "在這台本機打模型清單、一般對話與工具呼叫；再從主控台經網路打直連網址，最後用一把臨時金鑰打一次加密入口。"));
  let fTestKey = null;
  if (info.api_key_set && !newKey) {
    const w = el("div");
    w.appendChild(el("label", "field", "金鑰（選填，只用這一次、不保存；填了會連經網路的那一段一起完整驗）"));
    fTestKey = el("input");
    fTestKey.type = "password";
    fTestKey.autocomplete = "off";
    w.appendChild(fTestKey);
    tc.appendChild(w);
  }
  const res = el("div");
  const tb = el("button", "btn primary", "實測一次");
  if (fTestKey) imeGuard(fTestKey, () => tb.click());
  tb.disabled = !info.online;
  tb.onclick = async () => {
    tb.disabled = true;
    tb.textContent = "測試中…";
    res.textContent = "";
    try {
      const r = await api(`/api/node/${nodeId}/apiinfo/${slotId}/test`, { method: "POST", body: { key: newKey || fTestKey?.value || "" } });
      const rows = [...(r.checks || []),
        ...(r.network ? [{ name: "從主控台經網路連直連網址", ok: r.network.ok, ms: r.network.ms, detail: r.network.detail, skipped: r.network.skipped }] : []),
        ...(r.gateway ? [{ name: "經加密入口（https）", ok: r.gateway.ok, ms: r.gateway.ms, detail: r.gateway.detail }] : [])];
      rows.forEach((c) => {
        const g = el("div", "res-group " + (c.ok ? "ok" : "bad"));
        const h4 = el("h4", null, `${c.skipped ? "略過" : c.ok ? "通過" : "失敗"}　${c.name}`);
        g.appendChild(h4);
        g.appendChild(el("div", "small", `${c.detail || ""}${c.ms ? `（${int(c.ms)} 毫秒）` : ""}`));
        res.appendChild(g);
      });
      toast(r.ok ? "全部通過，可以貼到 IDE 了" : "有項目沒通過，看下面的說明", r.ok ? "ok" : "bad");
    } catch (ex) { res.appendChild(el("p", "note bad", ex.message)); }
    tb.disabled = false;
    tb.textContent = "再測一次";
  };
  const ta = el("div", "slot-actions");
  ta.appendChild(tb);
  tc.appendChild(ta);
  tc.appendChild(res);
  // 實測卡較短：明文直連收在它底下同一欄，頁面不用多一整列
  const leftCol = el("div", "col-stack");
  leftCol.appendChild(tc);
  if (dc) leftCol.appendChild(dc);
  pair2.appendChild(leftCol);

  const ec = card("工具設定範例", "依上面的設定即時產生");
  const gwUrl = S.gwInfo?.url;
  if (S.apiMode === undefined || (lanOff && S.apiMode === "direct")) S.apiMode = gwUrl ? "gw" : "direct";
  if (gwUrl && !lanOff) {
    const mb = el("div", "tabbar");
    [["gw", "加密入口（建議）"], ["direct", "直連"]].forEach(([k, t]) => {
      const b = el("button", null, t);
      b.setAttribute("aria-current", S.apiMode === k ? "true" : "false");
      b.onclick = () => { S.apiMode = k; viewApi(); };
      mb.appendChild(b);
    });
    ec.appendChild(mb);
  }
  const exs = apiExamples(node, info, S.apiMode === "gw" ? gwUrl : null);
  if (S.apiMode === "gw" && !(S.gwKey && (S.gwKey.slots === "*" || (S.gwKey.slots || []).includes(nodeId + "/" + slotId)))) ec.appendChild(el("p", "small muted", "金鑰欄要填個別金鑰：在「API 串接」頁按「產生金鑰」，這個分頁裡的範例就會直接帶入。"));
  const tabs = el("div", "tabbar");
  const note = el("p", "small muted");
  const pre = el("pre", "code");
  const cp = el("button", "btn sm", "複製這段");
  let cur = exs.find((x) => x.key === S.apiTab) || exs[0];
  const show = (x) => {
    cur = x;
    S.apiTab = x.key;
    [...tabs.children].forEach((b) => b.setAttribute("aria-current", b.dataset.k === x.key ? "true" : "false"));
    note.textContent = x.note;
    pre.textContent = x.code;
  };
  exs.forEach((x) => {
    const b = el("button", null, x.label);
    b.dataset.k = x.key;
    b.onclick = () => show(x);
    tabs.appendChild(b);
  });
  cp.onclick = () => copyText(cur.code);
  ec.appendChild(tabs);
  ec.appendChild(note);
  ec.appendChild(pre);
  const ea = el("div", "slot-actions");
  ea.appendChild(cp);
  ec.appendChild(ea);
  show(cur);
  pair2.appendChild(ec);
}

// 金鑰只顯示一次：誤點背景不能就關掉，要自己按「關閉」
function keyModal(title, bodyNode) {
  const ov = modal({ title, bodyNode, hasInput: true });
  ov.querySelector(".actions .btn").textContent = "關閉";
}

// 剛開放給區網的模型，系統會自動配一把直連金鑰，只回傳這一次
function showAutoKey(nodeId, slotId, r) {
  if (!r?.api_key) return;
  S.newKeys[nodeId + "/" + slotId] = r.api_key;
  showNewKey(r.api_key, "別台電腦也連得到這個模型，所以系統自動配了一把金鑰，沒帶金鑰的會被擋下。只在這個網頁對話的話用不到它，直接關掉就好。");
}

function showNewKey(k, why) {
  const d = el("div");
  if (why) d.appendChild(el("p", null, why));
  d.appendChild(el("p", "note warn", "這把金鑰只顯示這一次。關掉之後主控台與節點都不會再顯示它；忘了就重新產生。"));
  const r = copyRow("金鑰", k);
  d.appendChild(r);
  d.appendChild(el("p", "small muted", "在這個分頁重新整理之前，下面的設定範例會直接帶入這把金鑰。"));
  keyModal("新的 API 金鑰", d);
}

/* ---------------------------------------------------------------- 畫面 */

function viewOverview() {
  const wrap = el("div", "wrap");
  notices().forEach((x) => wrap.appendChild(noticeBox(x)));
  const sig = signalsCard(), launch = launchRow("set", "系統上線順序");
  if (sig) wrap.appendChild(sig);
  if (launch) wrap.appendChild(launch);
  // 每個群組一張卡，標題列「N／M 台就緒」與下一步，裡面每台一張小卡
  const gs = (S.fleet.groups || []).filter((g) => g.members || g.name !== "未分類");
  gs.forEach((g) => wrap.appendChild(groupCard(g, S.fleet.nodes.filter((n) => (n.group || "未分類") === g.name), true)));
  paintMain(wrap);
}

const READY_CHIP = { ready: "ok", preparing: "brand", differs: "warn", nofit: "bad", failed: "bad", offline: "bad", rejoin: "bad", clone: "bad", disabled: "warn", revoked: "bad", over_seat: "warn" };

// 群組裡一台的小卡：名稱、狀態、原因；準備中有下載進度條。點進去就是「這台」的概覽
function readyCard(n) {
  const r = n.ready || { code: n.online ? "ready" : "offline", label: n.online ? "在線" : "離線", detail: "" };
  const c = el("button", "ready-card " + r.code);
  c.type = "button";
  c.setAttribute("aria-label", `${n.name}：${r.label}`);
  const top = el("div", "ready-top");
  top.append(el("span", "ready-name", n.name), el("span", "chip " + (READY_CHIP[r.code] || ""), r.label));
  c.appendChild(top);
  if (r.detail) c.appendChild(el("div", "ready-detail small", r.detail));
  if (r.pct != null) {
    const bar = el("div", "ready-bar");
    const fill = el("span");
    fill.style.width = `${Math.max(2, Math.min(100, r.pct))}%`;
    bar.appendChild(fill);
    c.appendChild(bar);
  }
  c.onclick = () => { setNode(n.id); S.homeAll = false; go("home"); };
  return c;
}

// 一排模型名稱，每個後面接它的來源（國家・廠商；中國來源紅底）。群組總覽、群組設定共用
function modelChips(names, cn) {
  const box = el("div", "chips");
  names.forEach((m) => {
    box.appendChild(el("span", "chip idle mono", m));
    box.appendChild(originChips({ name: m, cn_origin: cn.includes(m) }));
  });
  return box;
}

// ---- 請求協助（清單 #23）
// 管理端：概覽列出各台送來的求助，維運與管理員標「我來處理」「已處理」，進度寫回那台；新的一進來就跳提示。
// 受管機器上的桌面App：頂列一顆「請求協助」，送出後看得到老師或IT是不是在處理。
const SIG_STATE = { sent: ["等人處理", "chip bad"], seen: ["處理中", "chip warn"], done: ["已處理", "chip ok"] };
const SIG_SHOW = 8;
const sigKey = (x) => `${x.node}/${x.seq}-${Math.round(x.at)}`;
const managedHere = () => (S.fleet?.nodes || []).find((n) => n.managed && n.online);

async function loadSignals() {
  const m = managedHere();
  $("#sig-top").hidden = !m;
  if (m) {
    try {
      const got = await api(`/api/node/${m.id}/signal`);
      const last = got.items?.[got.items.length - 1];
      const was = S.mySig;
      if (was && last && was.seq === last.seq && was.state !== last.state) {
        toast(last.state === "done" ? "你的求助已處理完" : `${last.by || "管理者"}看到你的求助了，正在處理`, "ok");
      }
      S.mySig = last || null;
      S.mySigs = got.items || [];
    } catch (_) { /* 本機通道暫時問不到，下一輪再問 */ }
  }
  if (myRole() === "user") return;
  try {
    const got = await api("/api/signals");
    const fresh = S.signals ? got.items.filter((x) => x.state === "sent" && !S.sigSeen.has(sigKey(x))) : [];
    S.sigSeen = new Set(got.items.map(sigKey));
    S.signals = got;
    fresh.slice(0, 3).forEach((x) => toast(`${x.name}（${x.who}）請求協助${x.text ? "：" + x.text : ""}`, "warn"));
  } catch (_) { /* 問不到就沿用上一次的 */ }
}

function signalsCard() {
  const items = S.signals?.items || [];
  if (!items.length) return null;
  const card = el("section", "card");
  const head = el("div", "card-head");
  head.appendChild(el("h2", null, "請求協助"));
  head.appendChild(el("span", "sub", S.signals.open ? `${S.signals.open} 件待處理` : "都處理完了"));
  card.appendChild(head);
  const can = isAdmin() || myRole() === "operator";
  const list = el("div", "sig-list");
  items.slice(0, SIG_SHOW).forEach((x) => {
    const row = el("div", "sig-row");
    const [label, cls] = SIG_STATE[x.state];
    row.appendChild(el("span", cls, label));
    const body = el("div", "sig-main");
    body.appendChild(el("div", "sig-who", `${x.name}（${x.group}）・${x.who}`));
    body.appendChild(el("div", "sig-text", x.text || "沒有留說明"));
    body.appendChild(el("div", "small muted", taipei(x.at) + (x.by && x.state !== "sent" ? `・${x.by}${x.state === "done" ? "處理完" : "處理中"}` : "")));
    row.appendChild(body);
    if (can && x.state !== "done") {
      const acts = el("div", "row-acts");
      if (x.state === "sent") acts.appendChild(sigButton(x, "seen", "我來處理"));
      acts.appendChild(sigButton(x, "done", "已處理"));
      row.appendChild(acts);
    }
    list.appendChild(row);
  });
  card.appendChild(list);
  if (items.length > SIG_SHOW) card.appendChild(el("p", "small muted", `另有 ${items.length - SIG_SHOW} 件；處理完的7天後收起來`));
  return card;
}

function sigButton(x, state, label) {
  const b = el("button", "btn sm" + (state === "seen" ? " primary" : ""), label);
  b.onclick = async () => {
    b.disabled = true;
    try {
      const r = await api(`/api/signals/${encodeURIComponent(x.node)}/${x.seq}-${Math.round(x.at)}`, { method: "POST", body: { state } });
      if (r.changed && !r.synced) toast("已記下；那台現在連不上，連上後會通知使用者", "warn");
      await loadSignals();
      quietRender();
    } catch (ex) {
      toast(ex.message, "bad");
      b.disabled = false;
    }
  };
  return b;
}

function openHelp() {
  const m = managedHere();
  if (!m) return;
  const body = el("div");
  body.appendChild(el("p", "note", "寫一句遇到什麼狀況（可以不寫），送出後管理這台的老師或IT會看到，處理進度會顯示在這裡。"));
  const ta = el("textarea", "sig-input");
  ta.maxLength = 200;
  ta.rows = 3;
  ta.placeholder = "例如：模型一直沒回應、畫面卡住";
  body.appendChild(ta);
  const mine = (S.mySigs || []).slice().reverse();
  if (mine.length) {
    body.appendChild(el("div", "sig-who", "最近送出的"));
    mine.slice(0, 3).forEach((x) => {
      const row = el("div", "sig-row");
      const [label, cls] = SIG_STATE[x.state];
      row.appendChild(el("span", cls, label));
      row.appendChild(el("div", "small", `${taipei(x.at)}${x.text ? "：" + x.text : ""}${x.by && x.state !== "sent" ? `（${x.by}）` : ""}`));
      body.appendChild(row);
    });
  }
  modal({
    title: "請求協助", bodyNode: body, confirmText: "送出", hasInput: true,
    onConfirm: async () => {
      try {
        await api(`/api/node/${m.id}/signal`, { method: "POST", body: { text: ta.value } });
        toast("已送出，管理者會看到", "ok");
        await loadSignals();
      } catch (ex) {
        toast(ex.message, "bad");
      }
    },
  });
  ta.focus();
}

function groupCard(g, members, link) {
  const card = el("section", "card");
  const head = el("div", "card-head");
  head.appendChild(el("h2", null, g.name));
  head.appendChild(el("span", "sub", g.members ? `${g.ready}／${g.members} 台就緒` : "還沒有機器"));
  head.appendChild(el("span", "spacer"));
  if (g.next) head.appendChild(el("span", "small muted", `下一步：${g.next.n}. ${g.next.t}`));
  if (link) {
    const b = el("button", "btn sm", "看這個群組");
    b.onclick = () => go("group:" + g.id);
    head.appendChild(b);
  }
  card.appendChild(head);
  if ((g.models || []).length) card.appendChild(modelChips(g.models, g.cn_models || []));
  if (g.members) {
    const bar = el("div", "ready-bar wide");
    const fill = el("span");
    fill.style.width = `${Math.round(100 * g.ready / g.members)}%`;
    bar.appendChild(fill);
    card.appendChild(bar);
    const grid = el("div", "ready-grid");
    members.forEach((n) => grid.appendChild(readyCard(n)));
    card.appendChild(grid);
  } else {
    card.appendChild(el("p", "small muted", "產生這個群組的加入碼，在每台執行安裝，機器就會出現在這裡。"));
  }
  return card;
}

// 一個群組的頁面：最上面是從零到能用的五步（狀態由主控台的真實資料算），下面是每台的狀態
function viewGroup() {
  const g = (S.fleet.groups || []).find((x) => x.id === S.view.slice(6));
  if (!g) { S.homeAll = true; go("home"); return; }
  const members = S.fleet.nodes.filter((n) => (n.group || "未分類") === g.name);
  const wrap = el("div", "wrap");
  const sc = el("section", "card");
  const act = {
    join: ["產生加入碼", () => openAddMachine(g.name)],
    settings: ["填群組設定", () => { S.settingsTab = "groups"; S.groupEdit = g.id; go("settings"); }],
    prepare: ["看各台進度", () => { S.settingsTab = "groups"; S.groupEdit = g.id; go("settings"); }],
    ready: ["看各台進度", () => { S.settingsTab = "groups"; S.groupEdit = g.id; go("settings"); }],
  };
  sc.appendChild(renderSteps(g.steps.map((s) => ({ t: s.t, why: s.why, state: s.state, done: s.state === "done" || s.state === "skip",
    optional: s.state === "skip", blocked: s.state === "blocked", need: s.need ? `（要先完成第 ${s.need} 步）` : "",
    go: act[s.key] }))));
  wrap.appendChild(sc);
  wrap.appendChild(groupLayoutCard(g, members));
  paintMain(wrap);
}

// 群組的成員卡：預設是格狀清單；企業版模組註冊了排列方式（例如座位圖）就多一排切換，選過的記在這台瀏覽器
function groupLayoutCard(g, members) {
  const card = groupCard(g, members, false);
  const lays = ENT_LAYOUTS.filter((l) => { try { return l.applies({ id: g.id, name: g.name, kind: g.kind }); } catch (_) { return false; } });
  if (!lays.length || !g.members) return card;
  const saved = lsGet("xc.layout." + g.id);
  const pick = saved === "list" ? null : lays.find((l) => l.key === saved) || lays[0];
  const tabs = el("div", "tabbar layout-tabs");
  [[null, "清單"], ...lays.map((l) => [l, l.label])].forEach(([l, label]) => {
    const b = el("button", null, label);
    b.type = "button";
    b.setAttribute("aria-current", String(l === pick));
    b.onclick = () => { lsSet("xc.layout." + g.id, l ? l.key : "list"); render(); };
    tabs.appendChild(b);
  });
  card.insertBefore(tabs, card.querySelector(".ready-bar"));
  if (!pick) return card;
  const box = el("div", "layout-box");
  const ctx = {
    group: { id: g.id, name: g.name, kind: g.kind, version: g.version },
    members: members.map((n) => ({ id: n.id, name: n.name, online: !!n.online, ready: n.ready || null })),
    canEdit: myRole() === "admin" || myRole() === "operator",
    memberCard: (id) => { const n = members.find((x) => x.id === id); return n ? readyCard(n) : null; },
    refresh: quietRender,
  };
  try {
    pick.render(box, ctx);
  } catch (ex) {
    box.textContent = "";
    box.appendChild(el("p", "note warn", `「${pick.label}」畫不出來：${String(ex.message || ex).slice(0, 120)}；先改用「清單」，並請向云碩回報`));
  }
  card.querySelector(".ready-grid").replaceWith(box);
  return card;
}

// 記憶體架構沒確認、又跟偵測建議不同：推薦與准入都照錯的架構在算
const mmUnsure = (n) => !n.state.machine.confirmed && n.state.chip?.suggest && n.state.chip.suggest !== n.state.pools.memory_model;

function viewNode() {
  const n = S.fleet.nodes.find((x) => x.id === S.view.slice(5)) || curNode();
  if (!n) { go("home"); return; }

  const wrap = el("div", "wrap");
  const head = el("section", "card");
  const h = el("div", "card-head");
  h.appendChild(el("h2", null, n.name));
  h.appendChild(el("span", "sub", n.host));
  head.appendChild(h);

  if (!n.online) {
    head.appendChild(el("p", "note bad", n.error || "連不上這台的代理"));
    wrap.appendChild(head);
    paintMain(wrap);
    return;
  }
  const st = n.state;
  const setBtn = el("button", "btn sm", "這台的設定");
  setBtn.onclick = () => openMachineSettings(n.id);
  const libBtn = el("button", "btn sm", "這台的模型庫");
  libBtn.onclick = () => go("lib:" + n.id);
  h.appendChild(el("span", "spacer"));
  h.append(setBtn, libBtn);
  if (st.machine.note) head.appendChild(el("p", "note", st.machine.note));
  if (n.managed) head.appendChild(el("p", "note", MANAGED_NOTE));
  if (st.disabled_by_admin) head.appendChild(el("p", "note bad",
    `這台已被管理者停用（${taipei(st.disabled_by_admin.at)}），模型服務都停了，不能啟動或換模型，請洽IT。管理者在「設定 → 機器」按「停用／清除」選「恢復」。`));
  // 新機器從零到能用的順序軸：全部完成就不顯示（已經設好的機器不佔版面）
  const info = S.minfo?.[n.id];
  if (info) {
    const steps = machineSteps(n, info);
    if (steps.some((x) => !x.done && !x.optional)) head.appendChild(renderSteps(steps));
  } else if (!S.minfoAsked?.[n.id]) {
    S.minfoAsked = { ...(S.minfoAsked || {}), [n.id]: true };
    machineInfo(n.id).then(() => { if (S.view === "node:" + n.id) quietRender(); }).catch(() => {});
  }

  // 情境切換
  const profs = Object.entries(st.profiles || {});
  const hasStrata = st.slots.some((x) => x.kind === "strata");
  if (profs.length || hasStrata || st.slots.some((x) => x.unit)) {
    const row = el("div", "slot-actions");
    if (profs.length) row.appendChild(el("span", "small muted", "情境："));
    profs.forEach(([key, p]) => {
      const b = el("button", "btn sm" + (st.machine.profile === key ? " primary" : ""), p.name);
      b.title = p.why || "";
      b.onclick = () => modal({
        title: `切換到「${p.name}」`,
        bodyNode: (() => {
          const d = el("div");
          if (p.why) d.appendChild(el("p", "note", p.why));
          d.appendChild(el("p", "small muted",
            "會改寫設定檔並重啟對應服務（先自動備份，失敗會還原回上一版）。重啟期間這台的模型會短暫中斷。"));
          return d;
        })(),
        confirmText: "套用並重啟", danger: true,
        onConfirm: async () => {
          toast("套用中，模型要重新載入，約一到兩分鐘…");
          try {
            await api(`/api/node/${n.id}/profile/${key}`, { method: "POST", body: { force: true } });
            toast(`已切換到「${p.name}」`, "ok");
          } catch (ex) { toast("切換失敗：" + ex.message, "bad"); }
          await refresh();
        },
      });
      row.appendChild(b);
    });
    const stopAll = el("button", "btn sm danger", "全部停止");
    stopAll.onclick = () => modal({
      title: "停止這台所有模型",
      bodyNode: (() => {
        const d = el("div");
        d.appendChild(el("p", "note bad",
          "會停掉這台上所有已登錄的欄位。標記為關鍵的服務預設會跳過，除非你在下面確認。"));
        return d;
      })(),
      confirmText: "全部停止（跳過關鍵服務）", danger: true,
      onConfirm: async () => {
        try {
          const r = await api(`/api/node/${n.id}/all/stop`, { method: "POST", body: { force: false } });
          const skipped = r.results.filter((x) => x.code === 409).length;
          toast(`已送出；跳過 ${skipped} 個關鍵服務`, "ok");
        } catch (ex) { toast(ex.message, "bad"); }
        await refresh();
      },
    });
    if (hasStrata) {
      // 情境只調 Strata 欄位的參數（上下文、並行數、自動縮輸出上限），沒有 Strata 欄位的機器不顯示
      const mp = el("button", "btn sm", profs.length ? "管理情境" : "新增情境");
      mp.title = "一組參數一鍵切換，例如寫程式要長上下文、抓料要多並行";
      mp.onclick = () => openProfiles(n);
      row.appendChild(mp);
    }
    row.appendChild(el("span", "spacer"));
    if (st.slots.some((x) => x.unit)) row.appendChild(stopAll);
    head.appendChild(row);
  }
  wrap.appendChild(head);

  // 角色欄位
  const slotsCard = el("section", "card");
  const sh = el("div", "card-head");
  sh.appendChild(el("h2", null, "角色欄位"));
  sh.appendChild(el("span", "sub",
    `${st.slots.filter((s) => s.busy).length} 個運作中，共 ${st.slots.length} 格`));
  const addSlot = el("button", "btn sm", "新增欄位");
  addSlot.onclick = () => openSlotEditor(n, null);
  sh.appendChild(addSlot);
  slotsCard.appendChild(sh);
  if (!st.slots.length) slotsCard.appendChild(el("p", "note", "這台還沒有欄位。按「新增欄位」建一格空欄位，再到模型庫挑模型放進來。"));
  const grid = el("div", "grid slots");
  const unified = st.pools.memory_model === "unified_single";
  st.slots.filter((s) => s.unit).forEach((s) => grid.appendChild(slotCard(n, s, unified)));
  slotsCard.appendChild(grid);
  // 空欄位壓成一排矮卡：要讓人看出還缺什麼，但不該佔掉整頁高度
  const empties = st.slots.filter((s) => !s.unit);
  if (empties.length) {
    slotsCard.appendChild(el("p", "small muted", `還空著 ${empties.length} 格`));
    const eg = el("div", "empties");
    empties.forEach((s) => eg.appendChild(slotCard(n, s, unified)));
    slotsCard.appendChild(eg);
  }
  wrap.appendChild(slotsCard);

  // 記憶體
  const memCard = el("section", "card");  // 與硬體並排
  const mh = el("div", "card-head");
  mh.appendChild(el("h2", null, "記憶體"));
  const nCards = (st.pools.gpus || []).length;
  mh.appendChild(el("span", "sub", st.pools.memory_model !== "discrete" ? (st.pools.model_note || "")
    : nCards ? `${nCards} 張卡，顯示記憶體與系統記憶體各一塊` : st.chip?.cpu_preferred ? "模型用CPU執行，只算系統記憶體" : "沒有偵測到 GPU，只算系統記憶體"));
  memCard.appendChild(mh);
  const cards = st.pools.gpus || [];
  if (st.pools.memory_model === "unified_single") {
    memCard.appendChild(poolBar(st.pools.unified, st.slots, "統一記憶體"));
  } else {
    // 沒有 GPU 的機器不畫顯存條（總量 0 會被畫成一條 1 GiB 的假長條）
    if (cards.length) memCard.appendChild(poolBar(st.pools.vram, st.slots, cards.length > 1 ? `顯示記憶體（${cards.length} 張卡合計）` : "顯示記憶體"));
    // 多卡時每張卡一條：總量夠不代表每張都夠，llama.cpp 把模型按層拆到各張卡上，先滿的那張會先出事
    if (cards.length > 1) {
      const per = el("div", "gpu-list");
      cards.forEach((g) => {
        const r = el("div", "gpu-row");
        const on = st.slots.filter((x) => x.busy && (x.gpu_ids || []).map(String).includes(String(g.id))).map((x) => x.role);
        r.appendChild(el("span", "small", `卡 ${g.id}${g.name ? "　" + g.name.replace(/^NVIDIA /, "") : ""}${on.length ? "・" + on.join("、") : ""}`));
        const bar = el("div", "bar thin");
        const seg = el("div", "seg");
        seg.style.width = (g.total_gib ? Math.min(100, g.used_gib / g.total_gib * 100) : 0) + "%";
        bar.appendChild(seg);
        r.appendChild(bar);
        r.appendChild(el("span", "mono small", `${fmt(g.used_gib)} / ${fmt(g.total_gib)} GiB`));
        per.appendChild(r);
      });
      memCard.appendChild(per);
    }
    memCard.appendChild(poolBar(st.pools.ram, st.slots, "系統記憶體"));
  }
  const sw = st.pools.swap;
  if (sw?.total_gib) {
    memCard.appendChild(el("p", "small muted",
      `置換空間：已用 ${fmt(sw.used_gib)} / ${fmt(sw.total_gib)} GiB`));
  }
  const ramPool = st.pools.ram;
  if (ramPool && ramPool.free_gib < ramPool.floor_gib) {
    memCard.appendChild(el("p", "note bad",
      `系統記憶體只剩 ${fmt(ramPool.free_gib)} GiB，已低於 ${ramPool.floor_gib} GiB 的底線。` +
      (st.pools.memory_model === "discrete" ? "再載東西進去，系統會開始用置換空間，整台變慢。"
        : "這台是統一記憶體機，再載東西進去有機會把整台拖死。")));
  }
  // 硬體與溫度
  const hwCard = el("section", "card");
  const hh = el("div", "card-head");
  hh.appendChild(el("h2", null, "硬體"));
  const src = st.hw_source === "self" ? "本代理直接量測" : "機群監控代理";
  hh.appendChild(el("span", "sub", "資料來源：" + src));
  hwCard.appendChild(hh);
  const hgrid = el("div", "hw-grid");
  const box = (title, rows) => {
    const d = el("div");
    d.appendChild(el("div", "role", title));
    rows.forEach(([k, v]) => d.appendChild(kvRow(k, v)));
    return d;
  };
  hgrid.appendChild(box("GPU", [
    ["使用率", st.gpu.use === null || st.gpu.use === undefined ? "—" : fmt(st.gpu.use, 0) + " %"],
    ["溫度", st.gpu.temp ? fmt(st.gpu.temp, 0) + " °C" : "—"],
    ["耗電", st.gpu.power ? fmt(st.gpu.power, 0) + " W" : "—"],
    ["時脈", st.gpu.clock ? `${int(st.gpu.clock.current_mhz)} / ${int(st.gpu.clock.max_mhz)} MHz` : "—"],
  ]));
  hgrid.appendChild(box("CPU 與系統", [
    ["負載", fmt(st.cpu.load, 2)],
    ["核心", int(st.cpu.cores)],
    ["已開機", st.uptime_sec ? fmt(st.uptime_sec / 86400, 1) + " 天" : "—"],
  ]));
  const t = (st.temps || []).slice(0, 5).map((x) => [x.label || x.source, fmt(x.celsius, 0) + " °C"]);
  if (t.length) hgrid.appendChild(box("溫度", t));
  const d = (st.disks || [])[0];
  if (d) {
    hgrid.appendChild(box("磁碟", [
      ["掛載", d.mount],
      ["已用", `${fmt(d.used / 1073741824, 0)} / ${fmt(d.total / 1073741824, 0)} GiB`],
      ["使用率", fmt(d.pct, 0) + " %"],
    ]));
  }
  hwCard.appendChild(hgrid);
  const twoCol = el("div", "grid pair");
  twoCol.appendChild(memCard);
  twoCol.appendChild(hwCard);
  wrap.appendChild(twoCol);

  // 埠口（固定高度在區塊內捲，不讓頁面一路變長）
  const portCard = el("section", "card");
  const ph = el("div", "card-head");
  ph.appendChild(el("h2", null, "監控中的埠"));
  ph.appendChild(el("span", "sub", `共 ${st.ports.length} 個，對外 ${st.ports.filter((x) => x.external).length} 個`));
  portCard.appendChild(ph);
  const sb = el("div", "scrollbox");
  const tb = el("table", "nowrap");
  tb.innerHTML = "<thead><tr><th class='num'>埠</th><th>類別</th><th>是什麼</th><th>範圍</th></tr></thead>";
  const body = el("tbody");
  st.ports.forEach((p) => {
    const tr = el("tr");
    tr.appendChild(Object.assign(el("td", "num mono"), { textContent: p.port }));
    tr.appendChild(el("td", null, p.kind));
    tr.appendChild(el("td", null, p.label));
    tr.appendChild(el("td", null, p.external ? "對外" : "僅本機"));
    body.appendChild(tr);
  });
  tb.appendChild(body);
  sb.appendChild(tb);
  portCard.appendChild(sb);
  wrap.appendChild(portCard);

  paintMain(wrap);
}

function viewLogs() {
  const main = $("#main");
  main.textContent = "";
  const wrap = el("div", "wrap");
  const card = el("section", "card");

  const picker = el("div", "slot-actions");
  const nodeSel = el("select");
  S.fleet.nodes.filter((n) => n.online).forEach((n) => {
    const o = el("option", null, n.name);
    o.value = n.id;
    nodeSel.appendChild(o);
  });
  // 帶進來的機器或服務已離線、不在這台：退回第一個選項，不要把「選不到」當成「沒有」
  const pick = (sel, want) => { sel.value = want || ""; if (sel.selectedIndex < 0) sel.selectedIndex = 0; };
  pick(nodeSel, S.sub?.node);
  const slotSel = el("select");
  const fillSlots = () => {
    slotSel.textContent = "";
    const n = S.fleet.nodes.find((x) => x.id === nodeSel.value);
    (n?.state.slots || []).filter((s) => s.unit).forEach((s) => {
      const o = el("option", null, `${slotName(s)}（${s.unit}）`);
      o.value = s.id;
      slotSel.appendChild(o);
    });
    if (!slotSel.options.length) slotSel.appendChild(el("option", null, "這台沒有模型服務")).value = "";
    pick(slotSel, S.sub?.slot);
  };
  fillSlots();
  nodeSel.onchange = (_e) => { fillSlots(); load(); };
  slotSel.onchange = (_e) => load();
  const nw = el("div"); nw.style.flex = "1"; nw.appendChild(nodeSel);
  const sw2 = el("div"); sw2.style.flex = "2"; sw2.appendChild(slotSel);
  picker.appendChild(nw);
  picker.appendChild(sw2);
  const rb = el("button", "btn sm", "重新讀取");
  picker.appendChild(rb);
  card.appendChild(picker);

  const pre = el("pre", "log", "讀取中…");
  const none = el("div", "note");          // 沒有服務可看時取代黑底記錄框，不去讀一個空的路徑
  card.append(pre, none);
  const load = async () => {
    const empty = !nodeSel.value || !slotSel.value;
    pre.hidden = empty;
    none.hidden = !empty;
    slotSel.disabled = !slotSel.options[0]?.value;
    if (empty) {
      none.textContent = "";
      if (!nodeSel.value) { none.append("目前沒有連得上的機器，沒有記錄可看。"); return; }
      none.append("這台還沒有模型服務，沒有記錄可看。到模型庫下載模型並按「換上」，服務的記錄就會出現在這裡。　");
      const b = el("button", "btn sm primary", "到模型庫");
      b.onclick = () => go("lib:" + nodeSel.value);
      none.appendChild(b);
      return;
    }
    pre.textContent = "讀取中…";
    try {
      const d = await api(`/api/node/${nodeSel.value}/logs/${slotSel.value}`);
      pre.textContent = d.text || "（沒有內容）";
      pre.scrollTop = pre.scrollHeight;
    } catch (ex) { pre.textContent = "讀不到：" + ex.message; }
  };
  rb.onclick = load;
  load();

  wrap.appendChild(card);
  main.appendChild(wrap);
}

/* ================================================================ 設定頁（五個分頁）
   分頁順序照管理者實際的先後：先確認機器都連得上 → 處理憑證 → 看使用報告 → 帳號；
   品牌只在交機時設一次，放最後。 */

// 使用者貼的 Hugging Face 網址或名稱 → 「作者/模型」；不是這兩種回 null
function hfRepoOf(text) {
  const t = String(text || "").trim();
  const u = t.match(/^(?:https?:\/\/)?(?:www\.)?(?:huggingface\.co|hf\.co)\/([A-Za-z0-9][\w.-]{0,95})\/([A-Za-z0-9][\w.-]{0,95})/);
  if (u) return `${u[1]}/${u[2]}`;
  return /^[A-Za-z0-9][\w.-]{0,95}\/[A-Za-z0-9][\w.-]{0,95}$/.test(t) ? t : null;
}

const SETTINGS_TABS = [
  ["overview", "設定總覽"],
  ["machines", "機器"], ["groups", "群組"], ["mirror", "內部鏡像"], ["engine", "推理引擎"], ["providers", "第三方 API"], ["mcp", "MCP服務"], ["tls", "HTTPS 與憑證"], ["report", "使用報告"],
  ["issues", "問題回報"],
  ["logs", "記錄"], ["users", "使用者帳號"], ["account", "帳號與安全"], ["update", "版本與更新"], ["data", "資料放在哪"], ["license", "金鑰與授權"], ["brand", "品牌與外觀"],
  ["modules", "企業版模組"],
];
// 企業版模組的頁面：模組的前端檔呼叫XC.registerPage({key, label, render(wrap)}) 加在設定頁（只給管理員）
const ENT_PAGES = [];
// 企業版模組的群組排列方式（例如座位圖）：XC.registerLayout({key, label, applies(group), render(wrap, ctx)})。
// 資料與每15秒的更新由核心負責：每次更新核心重叫render，再只換掉有變的部分，所以render要照資料畫、同樣資料畫出同樣的DOM
const ENT_LAYOUTS = [];
const MOD_KEY = /^[a-z][a-z0-9_]{0,31}$/;
window.XC = Object.freeze({
  registerPage(p) {
    if (!p || !MOD_KEY.test(p.key || "") || typeof p.render !== "function" || ENT_PAGES.some((x) => x.key === p.key)) return false;
    ENT_PAGES.push({ key: "ent_" + p.key, label: String(p.label || p.key).slice(0, 20), render: p.render });
    if (S.view === "settings") render();
    return true;
  },
  registerLayout(l) {
    if (!l || !MOD_KEY.test(l.key || "") || typeof l.render !== "function" || ENT_LAYOUTS.some((x) => x.key === l.key)) return false;
    ENT_LAYOUTS.push({ key: l.key, label: String(l.label || l.key).slice(0, 20), render: l.render,
      applies: typeof l.applies === "function" ? l.applies : () => true });
    if (S.view.startsWith("group:")) render();
    return true;
  },
  api: (path, opt) => api(path, opt), el, card, toast, cnChip, originChips,
});
// 桌面版（一般人單機用）：只留會用到的，照先後排；機群、使用報告、品牌是管理一群機器才用的。
// HTTPS 與憑證只在打開區網存取（別台電腦要連進來）時才有意義
const DESKTOP_TABS = ["account", "engine", "update", "data", "license", "providers", "mcp", "logs"];

function settingsTabs() {
  if (!isAdmin()) return [["groups", "群組"], ["me", "我的帳號"]];
  if (!S.appWindow) return SETTINGS_TABS.concat(ENT_PAGES.map((p) => [p.key, p.label]));
  const keys = ["overview"].concat(DESKTOP_TABS, S.lanOn ? ["tls"] : []);
  return keys.map((k) => SETTINGS_TABS.find(([key]) => key === k));
}

// 現在是設定的哪一項；記著的那項這個角色看不到就回第一項
function settingsTab() {
  const tabs = settingsTabs();
  return tabs.some(([k]) => k === S.settingsTab) ? S.settingsTab : tabs[0][0];
}

function viewSettings() {
  const tab = settingsTab();
  if (tab === "logs") return viewLogs();
  const main = $("#main");
  main.textContent = "";
  const wrap = el("div", "wrap");
  main.appendChild(wrap);
  ({ overview: viewSetOverview, machines: settingsMachines, groups: settingsGroups, engine: settingsEngine, providers: settingsProviders, tls: settingsTls, report: settingsReport,
     users: settingsUsers, account: settingsAccount, update: settingsUpdate, license: settingsLicense, brand: settingsBrand, me: myAccountInto,
     modules: settingsModules, mirror: settingsMirror, data: settingsData, issues: settingsIssues, mcp: settingsMcp, ...Object.fromEntries(ENT_PAGES.map((p) => [p.key, p.render])) }[tab] || viewSetOverview)(wrap);
}

/* ---------------------------------------------------------------- 問題回報（清單 #19）
   通知名單、主管帳號、郵件伺服器在這裡設；沒設好的地方頁面最上面講清楚。下面是所有工單，點進去改進度、回覆、標查核中。 */
const ISSUE_STATES = ["已受理", "處理中", "已完成", "已結案"];

async function settingsIssues(wrap) {
  const c = card("問題回報", "長官或使用者看到數字不對，按畫面上的「回報」就會到這裡；緊急件會立刻寄信給云碩");
  wrap.appendChild(c);
  const body = el("div");
  c.appendChild(body);
  let r;
  try { r = await api("/api/issues"); } catch (ex) { body.appendChild(el("p", "note bad", ex.message)); return; }
  r.warnings.forEach((w) => body.appendChild(el("p", "note bad", w)));
  body.appendChild(el("p", "small muted", `處理中 ${r.open} 件，其中緊急 ${r.urgent_open} 件`));
  const lines = (a) => (a || []).join("\n");
  const form = el("div", "grp-form");
  const fTo = groupField(form, "云碩收件人（email，一行一個）", el("textarea"), true);
  fTo.value = lines(r.cfg.recipients);
  const fSchool = groupField(form, "學校窗口（處理完一起通知，email，一行一個）", el("textarea"), true);
  fSchool.value = lines(r.cfg.school);
  const fSen = groupField(form, "主管帳號（送出的回報自動列緊急，一行一個登入帳號，例如校長、副校長）", el("textarea"), true);
  fSen.value = lines(r.cfg.seniors);
  const fRh = groupField(form, "緊急件初步回覆時限（小時）", groupInputBox("number", r.cfg.urgent_reply_hours, { min: 0.25, max: 24, step: 0.25 }));
  const fNd = groupField(form, "一般件預計完成（天）", groupInputBox("number", r.cfg.normal_days, { min: 1, max: 30, step: 1 }));
  const fHost = groupField(form, "郵件伺服器（SMTP）", groupInputBox("text", r.smtp.host || "", { placeholder: "smtp.office365.com" }));
  const fPort = groupField(form, "埠", groupInputBox("number", r.smtp.port || "", { min: 1, max: 65535, placeholder: "587" }));
  const fSec = el("select");
  [["starttls", "STARTTLS（587）"], ["ssl", "SSL（465）"], ["none", "不加密（只限內網的轉信主機）"]].forEach(([v, t]) => {
    const o = el("option", null, t); o.value = v; o.selected = v === (r.smtp.security || "starttls"); fSec.appendChild(o);
  });
  groupField(form, "加密方式", fSec);
  const fUser = groupField(form, "登入帳號（沒有就留空）", groupInputBox("text", r.smtp.user || "", { autocomplete: "off" }));
  const fPw = groupField(form, r.smtp.password_set ? "密碼（已設定；留空就沿用）" : "密碼", groupInputBox("password", "", { autocomplete: "new-password" }));
  const fFrom = groupField(form, "寄件人（email）", groupInputBox("text", r.smtp.from || "", { placeholder: "xconsole@example.edu.tw" }));
  c.appendChild(form);
  const act = el("div", "slot-actions");
  const save = el("button", "btn primary", "儲存");
  const test = el("button", "btn", "寄測試信給云碩收件人");
  act.append(save, test);
  c.appendChild(act);
  const ls = (t) => t.value.split(/\n+/).map((x) => x.trim()).filter(Boolean);
  save.onclick = async () => {
    try {
      await api("/api/issues/settings", { method: "POST", body: {
        cfg: { recipients: ls(fTo), school: ls(fSchool), seniors: ls(fSen), urgent_reply_hours: Number(fRh.value), normal_days: Number(fNd.value) },
        smtp: { host: fHost.value.trim(), port: fPort.value ? Number(fPort.value) : null, security: fSec.value, user: fUser.value.trim(),
          password: fPw.value, from: fFrom.value.trim() } } });
      toast("已儲存", "ok");
      S.settingsTab = "issues";
      go("settings");
    } catch (ex) { toast(ex.message, "bad"); }
  };
  test.onclick = async () => {
    try { const t = await api("/api/issues/test-mail", { method: "POST", body: {} }); toast(`已寄給 ${t.to.join("、")}`, "ok"); } catch (ex) { toast(ex.message, "bad"); }
  };

  const tc = card("工單", "點一筆看說明、附件與寄信紀錄，改進度或回覆；回覆與處理完都會通知回報人");
  wrap.appendChild(tc);
  if (!r.items.length) { tc.appendChild(el("p", "small muted", "還沒有人回報。")); return; }
  const t = el("table", "tbl");
  r.items.forEach((x) => {
    const tr = el("tr");
    tr.className = "clickable";
    const td = el("td");
    td.appendChild(el("div", null, `#${x.id}・${x.text}`));
    td.appendChild(el("div", "small muted", `${x.by}・${x.page}${x.target ? "・" + x.target : ""}`));
    tr.appendChild(td);
    tr.appendChild(el("td", "small nowrap " + (x.level === "緊急" && ["已受理", "處理中"].includes(x.state) ? "bad-t" : ""),
      `${x.level}・${x.state}${x.checking ? "・查核中" : ""}`));
    tr.appendChild(el("td", "small nowrap muted", taipei(x.at)));
    tr.onclick = () => issueDetail(x);
    t.appendChild(tr);
  });
  tc.appendChild(t);
}

function issueDetail(x) {
  const d = el("div");
  d.appendChild(el("p", null, x.text));
  d.appendChild(el("p", "small muted", `${x.by}（${x.role || "—"}）・${taipei(x.at)}・${x.level}・預計 ${taipei(x.due)} 前處理完`));
  const ctx = Object.entries(x.context || {}).filter(([, v]) => v).map(([k, v]) => `${k}：${v}`).join("、");
  if (ctx) d.appendChild(el("p", "small", `當時的畫面：${ctx}`));
  (x.files || []).forEach((f) => {
    const a = el("a", "linkbtn", `附件：${f.name}（${fmt(f.size / 2 ** 20)} MB）`);
    a.href = `/api/issues/${x.id}/file/${f.id}`;
    a.target = "_blank";
    a.rel = "noopener";
    d.appendChild(el("div")).appendChild(a);
  });
  (x.replies || []).forEach((rp) => d.appendChild(el("p", "small", `${taipei(rp.at)} ${rp.by}：${rp.text}`)));
  const fail = (x.mails || []).filter((m) => !m.ok);
  if (fail.length) d.appendChild(el("p", "note bad", `有 ${fail.length} 封通知沒寄出去：${fail[fail.length - 1].error}`));
  const st = el("select");
  ISSUE_STATES.forEach((v) => { const o = el("option", null, v); o.value = v; o.selected = v === x.state; st.appendChild(o); });
  const f1 = el("label", "field", "進度");
  f1.appendChild(st);
  d.appendChild(f1);
  const ck = el("input");
  ck.type = "checkbox";
  ck.checked = !!x.checking;
  const cl = el("label", "grp-checks");
  cl.append(ck, document.createTextNode("查核中（用到這個數字的畫面會提醒）"));
  d.appendChild(cl);
  const rp = el("textarea");
  rp.placeholder = "回覆回報人（會寄信通知他）";
  const f2 = el("label", "field wide", "回覆");
  f2.appendChild(rp);
  d.appendChild(f2);
  modal({ title: `工單 #${x.id}`, bodyNode: d, hasInput: true, confirmText: "儲存", onConfirm: async () => {
    try {
      await api(`/api/issues/${x.id}/update`, { method: "POST", body: { state: st.value, checking: ck.checked, reply: rp.value.trim() || null } });
      toast("已更新", "ok");
      loadChecking();
      S.settingsTab = "issues";
      go("settings");
    } catch (ex) { toast(ex.message, "bad"); }
  } });
}

/* ---------------------------------------------------------------- 內部鏡像（清單 #13）
   主控台先從 Hugging Face 取得並核對 SHA-256，群組裡的機器跟主控台拿（群組設定的來源要勾「內部鏡像」）。
   機器第一次要某個檔時主控台才去下載；也可以在這裡先下載好。下載中每 5 秒只更新進度那一塊。 */
async function settingsMirror(wrap) {
  const v = S.view;
  const c = card("內部鏡像", "群組設定的「模型可以從哪裡取得」勾了「內部鏡像」，群組裡的機器就跟主控台拿，不必每台都連外網");
  wrap.appendChild(c);
  c.appendChild(el("p", "note", "主控台從 Hugging Face 取得每個檔都會核對 SHA-256，對不上就刪掉重下載。受限模型用「模型 › 推理引擎」裡的 Hugging Face 令牌。"));
  const form = el("div", "grp-form");
  const fRepo = groupField(form, "先下載的模型（作者/模型）", groupInputBox("text", "", { placeholder: "unsloth/gemma-3-4b-it-GGUF" }));
  const fQuant = groupField(form, "量化（空的就是這個 repo 全部的 GGUF）", groupInputBox("text", "", { placeholder: "Q4_K_M" }));
  c.appendChild(form);
  const act = el("div", "slot-actions");
  const go = el("button", "btn primary", "先下載到內部鏡像");
  act.appendChild(go);
  c.appendChild(act);
  const list = el("div");
  c.appendChild(list);
  let last = "";
  const draw = (st) => {
    const sig = JSON.stringify(st);
    if (sig === last) return;
    last = sig;
    list.textContent = "";
    list.appendChild(el("p", "small muted", `存放在 ${st.root}・剩 ${fmt(st.free_gib)} GiB`));
    if (st.jobs.length) {
      const t = el("table", "tbl");
      st.jobs.forEach((j) => {
        const tr = el("tr");
        tr.appendChild(el("td", "mono small", j.key));
        tr.appendChild(el("td", "small nowrap " + (j.state === "failed" ? "bad-t" : ""), j.state === "failed" ? `失敗：${j.error || ""}`
          : j.state === "running" ? `下載中 ${j.total ? Math.floor((100 * j.done) / j.total) : 0}%` : "排隊中"));
        t.appendChild(tr);
      });
      list.appendChild(t);
    }
    if ((st.comfyui || []).length) {
      list.appendChild(el("h3", null, "ComfyUI離線套件（主控台下載一次、教室的機器直接拿）"));
      const ct = el("table", "tbl");
      st.comfyui.forEach((r) => {
        const tr = el("tr");
        const nm = el("td");
        nm.appendChild(el("div", "mono", r.release));
        nm.appendChild(el("div", "small muted", `${r.files.length}個檔`));
        tr.append(nm, el("td", "num", `${fmt(r.size / 2 ** 30)} GiB`));
        const td = el("td", "row-acts");
        const del = el("button", "btn sm danger", "刪除");
        del.onclick = () => modal({ title: `刪除ComfyUI套件 ${r.release}`, bodyNode: el("p", "note bad",
          "刪掉主控台上這一版的套件；已經裝好的機器不受影響，還沒裝的機器會改從網路下載。"),
          confirmText: "刪除", danger: true, onConfirm: async () => {
            try { await api("/api/mirror/comfyui/delete", { method: "POST", body: { release: r.release } }); toast("已刪除", "ok"); } catch (ex) { toast(ex.message, "bad"); return; }
            load();
          } });
        td.appendChild(del);
        tr.appendChild(td);
        ct.appendChild(tr);
      });
      list.appendChild(ct);
    }
    if ((st.engines || []).length) {
      list.appendChild(el("h3", null, "推理引擎（同機型編一次、其他台直接拿）"));
      const et = el("table", "tbl");
      st.engines.forEach((e) => {
        const tr = el("tr");
        const nm = el("td");
        nm.appendChild(el("div", "mono", e.platform));
        nm.appendChild(el("div", "small muted", `llama.cpp ${e.tag}・從 ${e.from || "—"} 收進來・${taipei(e.at)}`));
        tr.appendChild(nm);
        tr.appendChild(el("td", "num", `${fmt(e.size / 2 ** 20, 0)} MiB`));
        const td = el("td", "row-acts");
        const del = el("button", "btn sm danger", "刪除");
        del.onclick = () => modal({ title: `刪除 ${e.platform} 的推理引擎包`, bodyNode: el("p", "note bad",
          "刪掉主控台上這一包；已經裝好的機器不受影響。同機型還沒裝的機器，會改由其中一台重新編一次。"),
          confirmText: "刪除", danger: true, onConfirm: async () => {
            try { await api("/api/mirror/engine/delete", { method: "POST", body: { name: e.name } }); toast("已刪除", "ok"); } catch (ex) { toast(ex.message, "bad"); return; }
            load();
          } });
        td.appendChild(del);
        tr.appendChild(td);
        et.appendChild(tr);
      });
      list.appendChild(et);
      list.appendChild(el("h3", null, "模型"));
    }
    if (!st.repos.length) {
      list.appendChild(el("p", "note", "內部鏡像還沒有任何模型。群組裡的機器第一次要模型時主控台會自動下載，也可以在上面先下載。"));
      return;
    }
    const t = el("table", "tbl");
    st.repos.forEach((r) => {
      const tr = el("tr");
      const nm = el("td");
      nm.appendChild(el("div", "mono", r.repo));
      nm.appendChild(el("div", "small muted", r.files.map((f) => f.path).join("、")));
      tr.appendChild(nm);
      tr.appendChild(el("td", "num", `${fmt(r.size / 2 ** 30)} GiB`));
      const td = el("td", "row-acts");
      const del = el("button", "btn sm danger", "刪除");
      del.onclick = () => modal({ title: `從內部鏡像刪除 ${r.repo}`, bodyNode: el("p", "note bad",
        `刪掉主控台上這個模型的 ${r.files.length} 個檔（約 ${fmt(r.size / 2 ** 30)} GiB），無法復原；機器上已經下載好的不受影響，之後要用會重新從 Hugging Face 下載。`),
        confirmText: "永久刪除", danger: true, onConfirm: async () => {
          try { await api("/api/mirror/delete", { method: "POST", body: { repo: r.repo } }); toast("已刪除", "ok"); } catch (ex) { toast(ex.message, "bad"); return; }
          load();
        } });
      td.appendChild(del);
      tr.appendChild(td);
      t.appendChild(tr);
    });
    list.appendChild(t);
  };
  const load = async () => {
    try { draw(await api("/api/mirror")); } catch (ex) { list.textContent = ""; list.appendChild(el("p", "note bad", ex.message)); }
  };
  go.onclick = async () => {
    go.disabled = true;
    try {
      const r = await api("/api/mirror/prefetch", { method: "POST", body: { repo: fRepo.value.trim(), quant: fQuant.value.trim() } });
      toast(r.files.length ? `排進 ${r.files.length} 個檔` : "這個 repo 沒有符合的 GGUF", r.files.length ? "ok" : "warn");
    } catch (ex) { toast(ex.message, "bad"); }
    go.disabled = false;
    load();
  };
  await load();
  const tick = async () => {
    if (S.view !== v || S.settingsTab !== "mirror" || !list.isConnected) return;
    if (last.includes('"state":"running"') || last.includes('"state":"queued"')) await load();
    setTimeout(tick, 5000);
  };
  setTimeout(tick, 5000);
}

/* ---------------------------------------------------------------- 企業版模組
   云碩給的模組套件（zip）在這裡上傳：主控台驗過簽章、逐檔sha256、資料夾權限、核心API版本才換上並熱載入；
   沒通過就維持原本的（沒有模組就是一般版），並寫出原因與修法。 */
async function settingsModules(wrap) {
  const v = S.view;
  const c = card("企業版模組", "教育包、企業包等企業功能。沒有模組時就是一般版，所有核心功能照常");
  wrap.appendChild(c);
  const body = el("div");
  c.appendChild(body);
  const draw = (st) => {
    body.textContent = "";
    if (st.loaded) {
      body.appendChild(el("p", "note", `已載入：${st.name} ${st.version}（${st.routes}條路由${st.static ? "，含畫面" : ""}）`));
    } else if (st.reason) {
      body.appendChild(el("p", "note warn", `沒有載入，主控台以一般版執行：${st.reason}`));
      if (st.fix) body.appendChild(el("p", "small muted", `怎麼處理：${st.fix}`));
    } else {
      body.appendChild(el("p", "note", "還沒有安裝企業版模組，主控台以一般版執行。"));
    }
    body.appendChild(el("p", "small muted", `核心API第${st.core_api}版；內建的云碩公鑰${st.keys}把。簽章是防止被竄改的模組被載入，授權由模組自己檢查。`));
    if (st.console_id) {
      const idRow = el("div", "slot-actions");
      const cp = el("button", "btn sm", "複製");
      cp.onclick = () => copyText(st.console_id);
      idRow.append(el("span", "small", "主控台識別碼"), el("code", null, st.console_id), cp);
      body.append(idRow, el("p", "small muted", "企業版授權綁這個識別碼。申請或續約授權時把它交給云碩；重開機、升級、換憑證都不會變，換一台主控台才會不同。"));
    }
    const bar = el("div", "slot-actions");
    const fFile = el("input");
    fFile.type = "file";
    fFile.accept = ".zip,application/zip";
    const err = el("div");
    const up = el("button", "btn sm primary", "上傳模組套件");
    up.onclick = async () => {
      const f = fFile.files[0];
      if (!f) { errNote(err, "先選云碩給的模組套件（.zip）"); return; }
      up.disabled = true;
      try {
        const res = await fetch("/api/modules/upload", { method: "POST", credentials: "same-origin",
          headers: { "Content-Type": "application/octet-stream", "X-XConsole-Upload": "1" }, body: f });
        const j = await res.json().catch(() => ({}));
        if (!res.ok) throw new Error((j.error || `伺服器回 ${res.status}`) + (j.fix ? `。${j.fix}` : "") + (j.kept_previous ? "（已換回原本的模組）" : ""));
        toast("模組已驗證並載入；重新整理頁面就會出現模組的畫面", "ok");
        draw(j);
      } catch (ex) { errNote(err, ex.message); }
      up.disabled = false;
    };
    const re = el("button", "btn sm", "重新載入");
    re.onclick = async () => { try { draw(await api("/api/modules/reload", { method: "POST", body: {} })); } catch (ex) { errNote(err, ex.message); } };
    bar.append(fFile, up, re);
    if (st.loaded || st.reason) {
      const rm = el("button", "btn sm", "移除模組");
      rm.onclick = () => modal({ title: "移除企業版模組", danger: true, confirmText: "移除", hasInput: true,
        bodyNode: el("p", "small muted", "移除後主控台以一般版執行。模組存的資料留在資料庫裡，之後重新安裝同一個模組會接著用。"),
        onConfirm: async () => { try { draw(await api("/api/modules/remove", { method: "POST", body: {} })); } catch (ex) { errNote(err, ex.message); } } });
      bar.appendChild(rm);
    }
    body.append(bar, err);
  };
  loading(body);
  let st;
  try { st = await api("/api/modules"); } catch (ex) { errNote(body, ex.message); return; }
  if (S.view !== v) return;
  draw(st);
}

const DESKTOP_UPDATE_NOTE = "會下載新版安裝檔、核對sha256後打開它。換上新版時要結束xConsole，正在跑的模型會跟著停；設定、金鑰與下載好的模型都會留著。";

/* ---------------------------------------------------------------- 版本與更新
   主控台：檢查 GitHub 上的新版 → 一鍵更新（核對 sha256、先備份、失敗自動還原）→ 主控台重新啟動後自動重新整理。
   不能連外的機器：在別台下載安裝包，這裡手動上傳並貼上 sha256。可以退回上一版。
   各機代理：跟主控台隨附的那一份比，不一樣就可以在這裡推過去。 */
async function settingsUpdate(wrap) {
  const v = S.view;
  const c = card("版本與更新", "主控台與各機代理的版本；更新前一律核對sha256");
  wrap.appendChild(c);
  const body = el("div");
  c.appendChild(body);
  loading(body);
  let ov;
  try { ov = await api("/api/update"); } catch (ex) { errNote(body, ex.message); return; }
  if (S.view !== v) return;
  body.textContent = "";
  body.appendChild(el("div", "tiles light", null));
  const tiles = body.lastChild;
  const agentsTile = tileOf("各機代理", `${ov.nodes.filter((n) => n.current).length}/${ov.nodes.length} 台是最新`, "跟主控台隨附的那一份比");
  tiles.append(tileOf("主控台版本", ov.current || "未知", `來源：github.com/${ov.repo}`), agentsTile);
  const jobBox = el("div");
  body.appendChild(jobBox);
  // 下載中只換進度數字與長條，不整塊重畫：取消鈕才不會在滑鼠底下一直被換掉
  let dl = null;
  const drawJob = (job) => {
    if (job?.state === "downloading" && dl) { dlFill(job); return; }
    jobBox.textContent = "";
    dl = null;
    if (!job?.state) return;
    if (job.state === "downloading") {
      const box = el("div", "note warn upd-dl");
      const txt = el("div", "upd-dl-t");
      const bar = el("div", "bar thin");
      const seg = el("div", "seg");
      bar.appendChild(seg);
      const rate = el("span", "small muted");
      const stop = el("button", "btn sm", "取消下載");
      stop.onclick = async () => {
        stop.disabled = true;
        try { await api("/api/update/cancel", { method: "POST", body: {} }); } catch (ex) { toast(ex.message, "bad"); stop.disabled = false; }
      };
      const row = el("div", "upd-dl-row");
      row.append(rate, el("span", "spacer"), stop);
      box.append(txt, bar, row);
      jobBox.appendChild(box);
      dl = { txt, seg, rate };
      dlFill(job);
      return;
    }
    const msg = { checking: "檢查更新包…", installing: "安裝相依套件…", applying: "備份並換上新版…",
      restarting: `換好了，主控台重新啟動中（備份 ${job.backup || ""}）…`, failed: `更新沒有成功：${job.error}`,
      cancelled: "已取消下載，目前的版本照常使用；要更新時再按一次就好。", installer_ready: job.message || "安裝檔已下載並核對過" }[job.state] || job.state;
    jobBox.appendChild(el("p", "note " + (job.state === "failed" ? "bad" : job.state === "cancelled" ? "" : "warn"), msg));
  };
  const dlFill = (job) => {
    const mb = (x) => fmt(x / 1048576, 1);
    const t = job.total ? `下載中：${mb(job.got || 0)} / ${mb(job.total)} MB（${Math.floor(((job.got || 0) / job.total) * 100)}%）`
      : `下載中：已下載${mb(job.got || 0)} MB`;
    if (dl.txt.textContent !== t) dl.txt.textContent = t;
    dl.seg.style.width = job.total ? `${Math.min(100, ((job.got || 0) / job.total) * 100)}%` : "0%";
    const r = [job.bps ? `每秒${mb(job.bps)} MB` : null,
      job.eta != null ? (job.eta < 60 ? `大約還要${job.eta}秒` : `大約還要${Math.ceil(job.eta / 60)}分鐘`) : null].filter(Boolean).join("・");
    if (dl.rate.textContent !== r) dl.rate.textContent = r;
  };
  drawJob(ov.job);
  const watchJob = async () => {
    for (;;) {
      await new Promise((ok) => setTimeout(ok, dl ? 1000 : 2000));
      let r;
      try { r = await api("/api/update"); } catch (_) { r = null; }
      if (!r) { jobBox.textContent = ""; jobBox.appendChild(el("p", "note warn", "主控台重新啟動中，等它回來…")); continue; }
      if (r.job?.state === "restarting") { drawJob(r.job); continue; }
      if (r.current !== ov.current || (!r.job?.state && ov.job?.state === "restarting")) { toast(`已更新到 ${r.current}，重新載入頁面`, "ok"); setTimeout(() => location.reload(), 1200); return; }
      drawJob(r.job);
      if (!["checking", "downloading", "installing", "applying"].includes(r.job?.state)) return;
    }
  };

  // ---- 檢查新版
  body.appendChild(el("h4", "pick-h", "主控台"));
  const chk = el("div");
  const chkBtn = el("button", "btn primary", "檢查新版");
  body.append(chkBtn, chk);
  chkBtn.onclick = async () => {
    chk.textContent = "";
    loading(chk);
    let r;
    try { r = await api("/api/update/check", { method: "POST", body: {} }); } catch (ex) { chk.textContent = ""; errNote(chk, ex.message); return; }
    chk.textContent = "";
    chk.appendChild(el("p", "note " + (r.newer ? "warn" : ""), r.newer ? `有新版 ${r.latest}（目前 ${r.current}）${r.published ? "，" + new Date(r.published).toLocaleDateString(uiLocale()) + " 發布" : ""}` : `目前就是最新版（${r.current}）`));
    if (r.notes) { const pre = el("pre", "code-pre small upd-notes"); pre.textContent = r.notes; chk.appendChild(pre); }
    const pkg = ov.desktop ? r.installer : r.asset;
    if (r.newer && ov.desktop && !pkg) chk.appendChild(el("p", "note", "這一版還沒有這台能用的安裝檔。剛發布的版本要等十幾分鐘才會附上，晚點再檢查一次。"));
    if (r.newer && pkg && ov.portable) {
      const ol = el("ol", "small");
      ["下載新版，解壓縮到一個新的資料夾。", "在系統匣的xConsole圖示按右鍵，選「結束xConsole」。",
        `把這一份的data資料夾整個搬到新資料夾裡（現在在${ov.data}）。`, "打開新資料夾裡的xConsole.exe；確認都正常之後，舊的資料夾就可以刪掉。"].forEach((t) => ol.appendChild(el("li", "break", t)));
      const get = el("a", "btn primary", `下載新版${r.latest}`);
      get.href = pkg.url;
      get.target = "_blank";
      get.rel = "noopener noreferrer";
      chk.append(el("p", "note", "這是免安裝版，不會自己更新，換新版照這樣做："), ol, get);
      if (pkg.sha256) chk.appendChild(el("p", "small muted break", `下載後可以核對sha256：${pkg.sha256}`));
    } else if (r.newer && pkg) {
      chk.appendChild(el("p", "small muted", `安裝包 ${pkg.name}（${fmt((pkg.size || 0) / 1048576, 1)} MB），sha256 ${pkg.sha256 ? pkg.sha256.slice(0, 16) + "…" : "GitHub 沒有提供，不能自動更新"}`));
      const go = el("button", "btn primary", `更新到 ${r.latest}`);
      go.disabled = !pkg.sha256;
      const apply = async () => {
        try { await api("/api/update/apply", { method: "POST", body: {} }); } catch (ex) { toast(ex.message, "bad"); return; }
        drawJob({ state: "checking" });
        watchJob();
      };
      go.onclick = () => modal({ title: `更新到 ${r.latest}`, bodyNode: el("p", null, ov.desktop ? DESKTOP_UPDATE_NOTE
        : "會先備份目前的檔，換上新版後主控台重新啟動（大約十幾秒，頁面會自動重新載入）。正在跑的模型不受影響。"),
        confirmText: "開始更新", onConfirm: apply });
      chk.appendChild(go);
      // 從頂列的新版通知按了「立即更新」：已經看過更新內容並確認，這裡直接開始
      if (S.updateNow === r.latest && !go.disabled) { S.updateNow = null; apply(); }
    }
    S.updateNow = null;
  };
  if (S.updateNow) chkBtn.click();

  // ---- 手動上傳
  const up = el("details", "upd-manual");
  up.appendChild(el("summary", null, "不能連外：手動上傳更新包"));
  const fFile = el("input");
  fFile.type = "file";
  fFile.accept = ".gz,.tgz,application/gzip";
  const fSha = textInput("", "從 GitHub 版本頁抄 sha256（64 碼）");
  fSha.maxLength = 64;
  const upBtn = el("button", "btn sm primary", "上傳並更新");
  const upErr = el("div");
  up.append(el("p", "small muted", `在能上網的電腦到 github.com/${ov.repo}/releases 下載 xconsole-版本.tar.gz，並抄下它的 sha256；兩樣都對了才會更新。`),
    fieldBox("更新包", fFile), fieldBox("sha256", fSha), upBtn, upErr);
  // 桌面版換的是整個應用程式，更新包上傳了也用不了
  if (ov.desktop) {
    const offline = el("details", "upd-manual");
    offline.append(el("summary", null, "不能連外：在別台下載安裝檔"),
      el("p", "small muted", `在能上網的電腦到 github.com/${ov.repo}/releases 下載這個系統的安裝檔，拿到這台打開，照畫面裝完就是新版。`));
    body.appendChild(offline);
  } else {
    body.appendChild(up);
  }
  upBtn.onclick = async () => {
    errNote(upErr, "");
    const f = fFile.files[0];
    if (!f) { errNote(upErr, "先選更新包"); return; }
    if (!/^[0-9a-f]{64}$/i.test(fSha.value.trim())) { errNote(upErr, "sha256 要是 64 碼的十六進位"); return; }
    if (f.size > 64 * 1024 * 1024) { errNote(upErr, "更新包要在 64 MB 以內"); return; }
    upBtn.disabled = true;
    try {
      const res = await fetch(`/api/update/upload?sha256=${fSha.value.trim().toLowerCase()}`, { method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/octet-stream", "X-XConsole-Upload": "1" }, body: f });
      const j = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(j.error || `伺服器回 ${res.status}`);
    } catch (ex) { errNote(upErr, ex.message); upBtn.disabled = false; return; }
    drawJob({ state: "checking" });
    watchJob();
  };

  // ---- 退回上一版
  if (ov.backups?.length) {
    const b = ov.backups[0];
    const rb = el("button", "btn sm", `退回上一版（${b.version}，${new Date(b.at * 1000).toLocaleString(uiLocale(), { hour12: false })} 備份）`);
    rb.onclick = () => modal({ title: "退回上一版", bodyNode: el("p", null, `把主控台換回 ${b.version}，然後重新啟動。各機代理不會跟著退，需要的話在下面個別處理。`),
      confirmText: "退回", danger: true, onConfirm: async () => {
        try { await api("/api/update/rollback", { method: "POST", body: {} }); } catch (ex) { toast(ex.message, "bad"); return; }
        drawJob({ state: "restarting" });
        watchJob();
      } });
    body.appendChild(rb);
  }

  // ---- 分批更新（清單 #30）：放在各機清單前面，一次更新很多台是最常做的事
  const camps = updCampaignList(() => redrawNodes());
  body.append(updCampaignForm(ov, camps.refresh), camps.box);

  // ---- 各機：代理與桌面App
  body.appendChild(el("h4", "pick-h", "各機代理與桌面App"));
  const tb = el("table", "api-table");
  tb.innerHTML = "<thead><tr><th>機器</th><th>群組</th><th>代理</th><th>桌面App</th><th></th></tr></thead>";
  const tbody = el("tbody");
  const nodeRow = (n) => {
    const tr = el("tr");
    tr.append(el("td", null, n.name), el("td", "small", n.group || ""));
    const stTd = el("td", "small " + (n.current ? "ok-t" : "warn-t"), !n.online ? (n.old_agent ? "代理太舊（沒有線上更新），請用安裝程式或部署腳本更新一次" : "連不上")
      : n.current ? "最新" : `跟主控台隨附的不同（${(n.sha256 || "").slice(0, 8)}）`);
    tr.append(stTd, el("td", "small", updAppText(n)));
    const td = el("td", "row-acts");
    if (n.online && !n.current) {
      const b = el("button", "btn sm primary", "更新這台代理");
      b.onclick = async () => {
        b.disabled = true;
        try { await api(`/api/update/agent/${n.id}`, { method: "POST", body: {} }); } catch (ex) { toast(ex.message, "bad"); b.disabled = false; return; }
        stTd.textContent = "已送出新版，代理重新啟動中…";
        // 只更新這一列：等代理回來再問一次它的版本
        for (let i = 0; i < 20; i++) {
          await new Promise((ok) => setTimeout(ok, 3000));
          let r;
          try { r = await api("/api/update"); } catch (_) { continue; }
          const me = r.nodes.find((x) => x.id === n.id);
          if (me?.online) {
            stTd.textContent = me.current ? "最新" : "已重新啟動，但版本還是不同";
            stTd.className = "small " + (me.current ? "ok-t" : "warn-t");
            b.remove();
            return;
          }
        }
        stTd.textContent = "代理一分鐘內沒有回來，請到那台看服務狀態";
      };
      td.appendChild(b);
    }
    if (n.online && n.bak) {
      const rb = el("button", "btn sm", "退回上一版");
      rb.onclick = () => modal({ title: `${n.name}：代理退回上一版`, bodyNode: el("p", null, "換回上次更新前的那一份代理並重新啟動；結果在上面「最近的分批更新」看得到。再退一次會回到現在這一版。"),
        confirmText: "退回", danger: true, onConfirm: async () => {
          try { await api("/api/update/campaigns", { method: "POST", body: { kind: "rollback", scope: { nodes: [n.id] }, canary: 0 } }); } catch (ex) { toast(ex.message, "bad"); return; }
          toast("已排進分批更新", "ok");
          camps.refresh();
        } });
      td.appendChild(rb);
    }
    tr.appendChild(td);
    return tr;
  };
  const rowSig = (n) => JSON.stringify([n.name, n.group, n.online, n.current, n.sha256, n.bak, n.app, n.old_agent]);
  const rows = new Map();
  ov.nodes.forEach((n) => {
    const tr = nodeRow(n);
    rows.set(n.id, { tr, sig: rowSig(n) });
    tbody.appendChild(tr);
  });
  // 分批更新有機器做完時呼叫：只換內容變了的那幾列與台數，不整張重畫
  const redrawNodes = async () => {
    let r;
    try { r = await api("/api/update"); } catch (_) { return; }
    if (S.view !== v) return;
    const cnt = agentsTile.querySelector(".v");
    const text = `${r.nodes.filter((n) => n.current).length}/${r.nodes.length} 台是最新`;
    if (cnt && cnt.textContent !== text) cnt.textContent = text;
    r.nodes.forEach((n) => {
      const old = rows.get(n.id);
      const sig = rowSig(n);
      if (old?.sig === sig) return;
      const tr = nodeRow(n);
      if (old) old.tr.replaceWith(tr); else tbody.appendChild(tr);
      rows.set(n.id, { tr, sig });
    });
  };
  tb.appendChild(tbody);
  body.appendChild(tb);
  if (["checking", "downloading", "installing", "applying", "restarting"].includes(ov.job?.state)) watchJob();
}

function updAppText(n) {
  if (!n.online) return "";
  if (n.app == null) return "—";
  if (!n.app.length) return "沒有安裝";
  return n.app.map((r) => (r.user ? `${r.version}（${String(r.user).split("\\").pop()}）` : r.version)).join("、");
}

const UPD_KIND = { agent: "代理換成主控台隨附的版本", app: "桌面App換成", rollback: "代理退回上一版" };
const UPD_STATE = { running: ["進行中", "info"], paused: ["已暫停", "warn"], stopped: ["失敗停下", "bad"], keeping: ["持續中", "ok"],
  done: ["完成", "ok"], canceled: ["已取消", ""] };
const UPD_STEP = { pending: "待做", sending: "進行中", waiting: "等待中", done: "完成", skipped: "略過", failed: "失敗",
  superseded: "被新的一批取代", canceled: "已取消" };
const UPD_STEP_CLS = { done: "ok-t", failed: "bad-t", waiting: "warn-t", sending: "info-t" };

function updCampaignForm(ov, refresh) {
  const box = el("div", "upd-batch");
  box.appendChild(el("h4", "pick-h", "分批更新"));
  box.appendChild(el("p", "small muted", "一次更新很多台：先試前幾台（先導），全部成功才做其餘；任何一台失敗整批停下，等你看過原因再決定重試、略過或取消。離線的機器等它連上再做。"));
  const grid = el("div", "upd-grid");
  const fKind = selectInput([["agent", UPD_KIND.agent], ["app", "更新桌面App"], ["rollback", UPD_KIND.rollback]], "agent");
  const fVer = textInput("", "留空＝GitHub 最新正式版，例 2026.12.1");
  const verBox = fieldBox("桌面App版本", fVer, "每台自己問 GitHub 拿安裝檔與官方 sha256，核對過才裝；使用者開著App就等關掉，不替人關");
  const fScope = selectInput([["all", "全部機器"], ["groups", "指定群組"], ["nodes", "指定機器"]], "all");
  const fCanary = numInput(1);
  fCanary.step = "1";
  const fPar = numInput(4);
  fPar.step = "1";
  fPar.min = "1";
  grid.append(fieldBox("要做什麼", fKind), verBox, fieldBox("範圍", fScope), fieldBox("先導台數", fCanary, "這幾台先做，成功了才做其餘"),
    fieldBox("同時幾台", fPar));
  box.appendChild(grid);
  const pick = el("div", "upd-pick");
  box.appendChild(pick);
  const groupsList = [...new Set(ov.nodes.map((n) => n.group).filter(Boolean))];
  const boxes = new Map();
  const drawPick = () => {
    pick.textContent = "";
    boxes.clear();
    const items = fScope.value === "groups" ? groupsList.map((g) => [g, `${g}（${ov.nodes.filter((n) => n.group === g).length} 台）`])
      : fScope.value === "nodes" ? ov.nodes.map((n) => [n.id, n.name]) : [];
    items.forEach(([val, label]) => {
      const cb = el("input");
      cb.type = "checkbox";
      boxes.set(val, cb);
      const row = el("label", "upd-check");
      row.append(cb, document.createTextNode(label));
      pick.appendChild(row);
    });
  };
  const fWinOn = el("input");
  fWinOn.type = "checkbox";
  const fFrom = el("input");
  fFrom.type = "time";
  fFrom.value = "22:00";
  const fTo = el("input");
  fTo.type = "time";
  fTo.value = "06:00";
  const winRow = el("div", "upd-win");
  const winLabel = el("label", "upd-check");
  winLabel.append(fWinOn, document.createTextNode("只在這個時段做（主控台這台的時間，可以跨午夜）"));
  winRow.append(winLabel, fFrom, el("span", "small muted", "到"), fTo);
  const fKeep = el("input");
  fKeep.type = "checkbox";
  const keepRow = el("label", "upd-check");
  keepRow.append(fKeep, document.createTextNode("持續（還原卡教室）：做完之後每 10 分鐘再查，重開機被還原回舊版就重做"));
  box.append(winRow, keepRow);
  const sync = () => {
    verBox.hidden = fKind.value !== "app";
    keepRow.hidden = fKind.value === "rollback";
    fFrom.disabled = fTo.disabled = !fWinOn.checked;
  };
  fKind.onchange = sync;
  fWinOn.onchange = sync;
  fScope.onchange = drawPick;
  sync();
  const err = el("div");
  const go = el("button", "btn primary", "開始分批更新");
  box.append(go, err);
  go.onclick = () => {
    errNote(err, "");
    const picked = [...boxes].filter(([, cb]) => cb.checked).map(([k]) => k);
    if (fScope.value !== "all" && !picked.length) { errNote(err, fScope.value === "groups" ? "勾選至少一個群組" : "勾選至少一台機器"); return; }
    const ver = fVer.value.trim();
    if (fKind.value === "app" && ver && !/^\d{4}\.\d{1,2}\.\d{1,3}$/.test(ver)) { errNote(err, "版本號要像 2026.12.1；留空就用 GitHub 最新正式版"); return; }
    const canary = Math.max(0, parseInt(fCanary.value, 10) || 0);
    const par = Math.max(1, parseInt(fPar.value, 10) || 1);
    const count = fScope.value === "all" ? ov.nodes.length : fScope.value === "nodes" ? picked.length
      : ov.nodes.filter((n) => picked.includes(n.group)).length;
    const scope = fScope.value === "all" ? { all: true } : { [fScope.value]: picked };
    const body = { kind: fKind.value, scope, canary, parallel: par, keep: fKeep.checked && fKind.value !== "rollback",
      window: fWinOn.checked ? { start: fFrom.value, end: fTo.value } : null, ...(fKind.value === "app" && ver ? { version: ver } : {}) };
    const what = fKind.value === "app" ? `桌面App換成 ${ver || "GitHub 最新正式版"}` : UPD_KIND[fKind.value];
    const plan = [`${what}，範圍約 ${count} 台。`, canary ? `先做 ${Math.min(canary, count)} 台，全部成功才做其餘；` : "不先試，直接分批做；",
      `同時最多 ${par} 台，任何一台失敗就整批停下。`, body.window ? `只在 ${body.window.start}～${body.window.end} 之間做。` : "",
      body.keep ? "做完之後持續檢查，被還原就重做。" : ""].join("");
    modal({ title: "開始分批更新", bodyNode: el("p", null, plan), confirmText: "開始", onConfirm: async () => {
      try { await api("/api/update/campaigns", { method: "POST", body }); } catch (ex) { errNote(err, ex.message); return; }
      toast("已開始分批更新", "ok");
      refresh();
    } });
  };
  return box;
}

// 最近的分批更新：每 4 秒（有在跑的才這麼勤）只換有變的字，不整個重畫
function updCampaignList(onSettled) {
  const box = el("div", "upd-camps");
  box.appendChild(el("h4", "pick-h", "最近的分批更新"));
  const list = el("div", "upd-list");
  const empty = el("p", "small muted", "還沒有分批更新的紀錄。");
  box.append(list, empty);
  const views = new Map();
  const v = S.view;
  let timer = null;
  let settled = null;
  const setText = (node, text, cls) => {
    if (node.textContent !== text) node.textContent = text;
    if (cls !== undefined && node.className !== cls) node.className = cls;
  };
  const act = async (url, label) => {
    try { await api(url, { method: "POST", body: {} }); } catch (ex) { toast(ex.message, "bad"); return; }
    toast(label, "ok");
    refresh();
  };
  const build = (c) => {
    const root = el("div", "upd-camp");
    const head = el("div", "upd-camp-head");
    const title = el("strong", null, (c.kind === "app" ? `${UPD_KIND.app} ${c.target}` : UPD_KIND[c.kind]));
    const chip = el("span", "chip");
    const prog = el("span", "small");
    const when = el("span", "small muted", `${new Date(c.created * 1000).toLocaleString(uiLocale(), { hour12: false })}　${c.by || ""}`);
    head.append(title, chip, prog, when);
    const note = el("p", "note");
    const acts = el("div", "row-acts");
    const tb = el("table", "api-table");
    tb.innerHTML = "<thead><tr><th>機器</th><th>順序</th><th>狀態</th><th>說明</th><th></th></tr></thead>";
    const tbody = el("tbody");
    tb.appendChild(tbody);
    const rows = new Map();
    c.steps.forEach((s) => {
      const tr = el("tr");
      const st = el("td", "small");
      const detail = el("td", "small");
      const btn = el("td", "row-acts");
      tr.append(el("td", null, s.name), el("td", "small", s.wave === 0 ? "先導" : "其餘"), st, detail, btn);
      tbody.appendChild(tr);
      rows.set(s.node, { st, detail, btn, state: null });
    });
    const more = el("details", "upd-steps");
    more.append(el("summary", null, "各台進度"), tb);
    root.append(head, note, acts, more);
    return { root, chip, prog, note, acts, rows, state: null };
  };
  const draw = (items) => {
    empty.hidden = items.length > 0;
    items.forEach((c, i) => {
      let w = views.get(c.id);
      if (!w) {
        w = build(c);
        views.set(c.id, w);
        list.insertBefore(w.root, list.children[i] || null);
      }
      const [label, tone] = UPD_STATE[c.state] || [c.state, ""];
      setText(w.chip, label, "chip " + tone);
      const fin = c.steps.filter((s) => s.state === "done").length;
      const skip = c.steps.filter((s) => s.state === "skipped").length;
      setText(w.prog, `${fin}／${c.steps.length} 台完成${skip ? `，略過 ${skip}` : ""}`);
      const why = c.state === "stopped" ? c.note : c.state === "running" && !c.in_window && c.opts.window
        ? `等時段：${c.opts.window.start}～${c.opts.window.end}` : c.state === "keeping" ? "做完了，持續檢查中（被還原就重做）" : c.note || "";
      setText(w.note, why || "", "note " + (c.state === "stopped" ? "bad" : "warn"));
      w.note.hidden = !why;
      if (w.state !== c.state) {
        w.state = c.state;
        w.acts.textContent = "";
        const b = (t, path, msg, cls = "btn sm") => { const x = el("button", cls, t); x.onclick = () => act(`/api/update/campaigns/${c.id}/${path}`, msg); w.acts.appendChild(x); };
        if (c.state === "running" || c.state === "keeping") b("暫停", "pause", "已暫停");
        if (c.state === "paused") b("繼續", "resume", "已繼續", "btn sm primary");
        if (c.state === "stopped") b("重試失敗的", "retry", "重試中", "btn sm primary");
        if (["running", "paused", "stopped", "keeping"].includes(c.state)) {
          const x = el("button", "btn sm danger", "取消這一批");
          x.onclick = () => modal({ title: "取消這一批", bodyNode: el("p", null, "還沒做的機器不再做；已經做完的不會退回（要退回請另開一批「代理退回上一版」）。"),
            confirmText: "取消這一批", danger: true, onConfirm: () => act(`/api/update/campaigns/${c.id}/cancel`, "已取消") });
          w.acts.appendChild(x);
        }
        if (c.state === "stopped" || c.steps.some((s) => s.state === "waiting")) w.root.querySelector("details").open = true;
      }
      c.steps.forEach((s) => {
        const r = w.rows.get(s.node);
        if (!r) return;
        setText(r.st, UPD_STEP[s.state] || s.state, "small " + (UPD_STEP_CLS[s.state] || ""));
        setText(r.detail, s.state === "failed" || (s.state === "pending" && s.error) ? (s.error || "") : (s.detail || ""));
        const canSkip = ["pending", "waiting", "failed"].includes(s.state) && ["running", "paused", "stopped"].includes(c.state);
        if (r.state !== `${s.state}|${canSkip}`) {
          r.state = `${s.state}|${canSkip}`;
          r.btn.textContent = "";
          if (canSkip) {
            const x = el("button", "btn sm", "略過這台");
            x.onclick = () => act(`/api/update/campaigns/${c.id}/skip/${encodeURIComponent(s.node)}`, `已略過 ${s.name}`);
            r.btn.appendChild(x);
          }
        }
      });
    });
    const keep = new Set(items.map((c) => c.id));
    [...views.keys()].filter((k) => !keep.has(k)).forEach((k) => { views.get(k).root.remove(); views.delete(k); });
  };
  const refresh = async () => {
    clearTimeout(timer);
    if (S.view !== v || (timer !== null && !box.isConnected)) return;
    let r = null;
    try { r = await api("/api/update/campaigns"); } catch (_) { r = null; }
    if (S.view !== v) return;
    if (r) {
      draw(r.items);
      // 有機器做完（或退回）就請版本表重抓：只比對簽名，沒變就不動
      const sig = r.items.map((c) => c.steps.filter((s) => s.state === "done").map((s) => `${c.id}:${s.node}:${s.finished}`).join()).join("|");
      if (settled !== null && sig !== settled && onSettled) onSettled();
      settled = sig;
    }
    const live = r?.items.some((c) => ["running", "paused", "stopped", "keeping"].includes(c.state));
    timer = setTimeout(refresh, live ? 4000 : 15000);
  };
  refresh();
  return { box, refresh };
}

function card(title, sub) {
  const c = el("section", "card");
  const h = el("div", "card-head"), bare = (t) => String(t || "").replace(/\s/g, "");
  if (bare(title) !== bare(PAGES[pageOf()]?.t)) h.appendChild(el("h2", null, title));    // 頁首已經寫過的標題不重複
  if (sub) h.appendChild(el("span", "sub", sub));
  c.appendChild(h);
  return c;
}

function readB64(file) {
  return new Promise((ok, bad) => {
    const r = new FileReader();
    r.onload = () => ok(String(r.result).split(",")[1] || "");
    r.onerror = () => bad(new Error(`讀不到 ${file.name}`));
    r.readAsDataURL(file);
  });
}

function download(name, text, type) {
  const a = el("a");
  a.href = URL.createObjectURL(new Blob([text], { type }));
  a.download = name;
  document.body.appendChild(a);
  a.click();
  setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
}

function loading(node) {
  node.textContent = "";
  node.appendChild(el("p", "small muted", "讀取中…"));
}

/* 頂部到期提醒：剩 7 天內或已過期，每一頁都看得到 */
// 這個工作階段的環境：是不是應用程式視窗、區網存取、憑證還剩幾天、金鑰狀態。頁首與通知從這裡讀
async function loadSession() {
  try {
    const me = await api("/api/me");
    S.appWindow = !!me.app_window;
    S.lanOn = !!me.lan_access;
    if (S.me && me.activation) S.me.activation = me.activation;
    $("#logout").hidden = S.appWindow;         // 應用程式的視窗不用登入，也就不放登出（別台電腦連進來的照樣有）
    S.tls = me.tls && me.tls.level ? { ...me.tls, urgent: ["urgent", "expired"].includes(me.tls.level) } : null;
  } catch (_) { S.tls = null; }
}

/* ---------------------------------------------------------------- 1 機器 */

/* ---------------------------------------------------------------- 群組 */

const GROUP_LOCK_NAMES = { models: "要哪些模型", profile: "執行參數", reserve_user_gib: "保留記憶體", allowed_models: "只准用的模型", gpu_power_limit: "顯卡功耗上限" };
const GROUP_SRC_NAMES = { group: "同群組互傳", mirror: "內部鏡像", huggingface: "Hugging Face" };
const GROUP_APPLY_NAMES = { now: "立即", boot: "下次開機", at: "指定時間" };

function groupField(form, label, node, wide) {
  const f = el("label", "field" + (wide ? " wide" : ""), label);
  f.appendChild(node);
  form.appendChild(f);
  return node;
}

function groupInputBox(type, value, attrs) {
  const i = el("input");
  i.type = type;
  if (value !== null && value !== undefined) i.value = value;
  Object.assign(i, attrs || {});
  return i;
}

async function settingsGroups(wrap) {
  let d;
  const head = card("群組", "同一群組的機器用同一份設定；設定一改，版本號就加一");
  wrap.appendChild(head);
  try { d = await api("/api/groups"); } catch (ex) { head.appendChild(el("p", "note warn", ex.message)); return; }
  if (isAdmin()) head.appendChild(el("p", "small muted",
    "先建群組（例如一間教室、一個部門），再到「機器」把機器放進來，最後在這裡填群組設定。存檔後每台機器會先「準備」（下載並核對模型），到了套用時機才「套用」（換上模型、生效鎖定），上課或上班中改設定不會提早換掉正在用的模型。"));
  const add = el("div", "slot-actions");
  const fName = groupInputBox("text", "", { placeholder: "新群組名稱，例：電腦教室 A" });
  fName.style.maxWidth = "280px";
  const fKind = el("select");
  d.kinds.forEach((k) => { const o = el("option", null, k); o.value = k; fKind.appendChild(o); });
  fKind.style.maxWidth = "120px";
  const ab = el("button", "btn sm primary", "新增群組");
  ab.onclick = async () => {
    try {
      const r = await api("/api/groups", { method: "POST", body: { name: fName.value.trim(), kind: fKind.value } });
      S.groupEdit = r.group.id;
      toast("已新增群組", "ok");
      render();
    } catch (ex) { toast(ex.message, "bad"); }
  };
  [fName, fKind, ab].forEach((x) => add.appendChild(x));
  if (isAdmin()) head.appendChild(add);
  else head.appendChild(el("p", "note", canOperate() ? "你是維運：可以改群組設定（模型、上下文、套用時機）並套用；新增、刪除群組與加機器要管理員。"
    : "你是檢視帳號：看得到群組設定與各台進度，改設定要維運或管理員。"));

  const list = card("全部群組", `${d.groups.length} 個`);
  const tbl = el("table", "api-table");
  const hr = el("tr");
  ["名稱", "種類", "機器", "設定版本", "就緒", "已套用", "更新時間（台北時間）", ""].forEach((h) => hr.appendChild(el("th", null, h)));
  tbl.appendChild(hr);
  d.groups.forEach((g) => {
    const tr = el("tr");
    tr.appendChild(el("td", null, g.name));
    tr.appendChild(el("td", null, g.kind));
    tr.appendChild(el("td", null, `${g.members} 台`));
    tr.appendChild(el("td", "mono", `v${g.version}`));
    tr.appendChild(el("td", "nowrap", g.members ? `${g.ready}/${g.members}` : "—"));
    tr.appendChild(el("td", "nowrap", g.members ? `${g.done}/${g.members}` : "—"));
    tr.appendChild(el("td", "nowrap", new Date(g.updated * 1000).toLocaleString(uiLocale(), { hour12: false, timeZone: "Asia/Taipei" })));
    const td = el("td", "nowrap");
    const eb = el("button", "btn sm" + (S.groupEdit === g.id ? " primary" : ""), canOperate() ? "編輯設定" : "看設定");
    eb.onclick = () => { S.groupEdit = S.groupEdit === g.id ? null : g.id; render(); };
    td.appendChild(eb);
    if (isAdmin()) {
      const jb = el("button", "btn sm", "產生加入碼");
      jb.onclick = () => openAddMachine(g.name);
      td.appendChild(jb);
    }
    if (g.name !== "未分類" && isAdmin()) {
      const db = el("button", "btn sm", "刪除");
      db.onclick = () => modal({
        title: `刪除群組「${g.name}」`, hasInput: false, danger: true, confirmText: "刪除",
        bodyNode: el("p", "small muted", g.members
          ? `這個群組有 ${g.members} 台機器。刪除後它們移到「未分類」，機器本身不受影響。`
          : "這個群組沒有機器。"),
        onConfirm: async () => {
          try { const r = await api(`/api/groups/${g.id}/delete`, { method: "POST" }); toast((r.moved ? `已刪除，${r.moved} 台移到「未分類」` : "已刪除") + (r.join_codes_revoked ? `；這個群組還能用的 ${r.join_codes_revoked} 個加入碼一起作廢` : ""), "ok"); }
          catch (ex) { toast(ex.message, "bad"); }
          if (S.groupEdit === g.id) S.groupEdit = null;
          render();
        },
      });
      td.appendChild(db);
    }
    tr.appendChild(td);
    tbl.appendChild(tr);
  });
  const tw = el("div", "md-table-wrap");
  tw.appendChild(tbl);
  list.appendChild(tw);
  wrap.appendChild(list);

  const g = d.groups.find((x) => x.id === S.groupEdit);
  if (g) {
    wrap.appendChild(groupEditor(g, d));
    wrap.appendChild(await groupHistory(g));
    wrap.appendChild(groupMembers(g));
  }
  if (isAdmin()) wrap.appendChild(await joinCodesCard());
}

const GROUP_PHASE = { queued: "收到，排隊中", preparing: "準備中", waiting_boot: "已準備，等下次開機套用", waiting_time: "已準備，等指定時間套用",
  applying: "套用中", done: "已套用", failed: "失敗", idle: "—" };

const GROUP_FIELD_NAMES = { models: "模型", allowed_models: "只准用的模型", allowed_providers: "外部 API", profile: "執行參數", reserve_user_gib: "保留記憶體",
  gpu_power_limit: "功耗上限", storage_root: "存放位置", sources: "模型來源", locked: "鎖定", apply_at: "套用時機" };

async function groupHistory(g) {
  const c = card("設定歷史", "每改一次設定留一版；退回某一版會產生新的版本號，各台照新版本重新準備與套用");
  let d;
  try { d = await api(`/api/groups/${g.id}/history`); } catch (ex) { c.appendChild(el("p", "note warn", ex.message)); return c; }
  if (d.history.length < 2) {
    c.appendChild(el("p", "small muted", `還沒有舊版本。之後每存一次不同的設定，這裡就多一版，最多保留最近 ${d.max} 版。`));
    return c;
  }
  const tbl = el("table", "api-table");
  const hr = el("tr");
  ["版本", "時間（台北時間）", "誰改的", "說明", "跟目前設定不同的地方", ""].forEach((h) => hr.appendChild(el("th", null, h)));
  tbl.appendChild(hr);
  d.history.forEach((h) => {
    const tr = el("tr");
    tr.appendChild(el("td", "mono", `v${h.version}`));
    tr.appendChild(el("td", "nowrap", new Date(h.at * 1000).toLocaleString(uiLocale(), { hour12: false, timeZone: "Asia/Taipei" })));
    tr.appendChild(el("td", null, h.by || "—"));
    tr.appendChild(el("td", null, h.note || "—"));
    tr.appendChild(el("td", "small", h.current ? "目前使用中" : h.diff.length ? h.diff.map((k) => GROUP_FIELD_NAMES[k] || k).join("、") : "內容相同"));
    const td = el("td", "nowrap");
    if (!h.current && h.diff.length && canOperate()) {
      const b = el("button", "btn sm", "退回這一版");
      b.onclick = () => modal({
        title: `把「${g.name}」退回 v${h.version}`, hasInput: false, confirmText: "退回",
        bodyNode: el("p", "small muted", `會用 v${h.version} 的設定產生新的一版 v${g.version + 1}，改到的項目：${h.diff.map((k) => GROUP_FIELD_NAMES[k] || k).join("、")}。各台照這一版的套用時機重新準備與套用。`),
        onConfirm: async () => {
          try {
            const r = await api(`/api/groups/${g.id}/rollback`, { method: "POST", body: { version: h.version } });
            toast(r.changed ? `已退回，設定版本升到 v${r.group.version}` : "這一版跟目前設定相同，版本不動", "ok");
          } catch (ex) { toast(ex.message, "bad"); }
          render();
        },
      });
      td.appendChild(b);
    }
    tr.appendChild(td);
    tbl.appendChild(tr);
  });
  const tw = el("div", "md-table-wrap");
  tw.appendChild(tbl);
  c.appendChild(tw);
  return c;
}

function groupMembers(g) {
  const c = card("各台進度", `設定 v${g.version}；就緒 ${g.ready}/${g.members}、已套用 ${g.done}/${g.members}`);
  const rb = el("button", "btn sm", "重新整理");
  rb.onclick = () => render();
  const ra = el("div", "slot-actions");
  ra.appendChild(rb);
  c.appendChild(ra);
  if (!g.nodes.length) {
    c.appendChild(el("p", "small muted", "這個群組還沒有機器。到「機器」把機器的群組改成這一個。"));
    return c;
  }
  const tbl = el("table", "api-table");
  const hr = el("tr");
  ["機器", "已準備", "已套用", "狀態", "最後一步"].forEach((h) => hr.appendChild(el("th", null, h)));
  tbl.appendChild(hr);
  g.nodes.forEach((m) => {
    const tr = el("tr");
    tr.appendChild(el("td", null, m.name || m.id));
    tr.appendChild(el("td", "mono", m.prepared ? `v${m.prepared}` : "—"));
    tr.appendChild(el("td", "mono", m.applied ? `v${m.applied}` : "—"));
    const status = !m.checked ? "還沒連到（主動連回的機器要在線才送）"
      : m.error && !m.phase ? m.error : GROUP_PHASE[m.phase] || m.phase || "—";
    tr.appendChild(el("td", m.phase === "failed" || (m.error && !m.phase) ? "bad" : null, status));
    const last = m.steps[m.steps.length - 1];
    tr.appendChild(el("td", "small", last ? last.step : "—"));
    tbl.appendChild(tr);
  });
  const tw = el("div", "md-table-wrap");
  tw.appendChild(tbl);
  c.appendChild(tw);
  return c;
}

// 還原卡（清單 #18）：沒有接回憑證、但主機板識別碼跟某一格一樣的機器，先當新機器納管，等管理者或老師核准才接回那一格
function rejoinPendingBox(g) {
  const box = el("div", "grp-plan");
  box.appendChild(el("h3", null, "待核准接回"));
  box.appendChild(el("p", "note", "主機板識別碼不是秘密、照抄得到，所以要人確認：確定是同一台（例如還原卡把系統碟還原了）才按「接回」。"));
  const names = Object.fromEntries((S.fleet?.nodes || []).map((n) => [n.id, n.name]));
  const t = el("table", "tbl");
  g.rejoin_pending.forEach((p) => {
    const tr = el("tr");
    const td = el("td");
    td.appendChild(el("div", null, `${names[p.node] || p.node} 想接回原來的 ${names[p.claims] || p.claims}`));
    td.appendChild(el("div", "small muted", `${taipei(p.at)}・${p.why}`));
    tr.appendChild(td);
    const acts = el("td", "row-acts");
    [["approve", "接回", "btn sm primary"], ["reject", "當成新機器", "btn sm"]].forEach(([act, label, cls]) => {
      const b = el("button", cls, label);
      b.disabled = !canOperate();
      b.onclick = async () => {
        try {
          await api(`/api/groups/${g.id}/rejoin/${encodeURIComponent(p.node)}/${act}`, { method: "POST", body: {} });
          toast(act === "approve" ? "已接回原來那一格" : "已當成新機器", "ok");
          tr.remove();
        } catch (ex) { toast(ex.message, "bad"); }
      };
      acts.appendChild(b);
    });
    tr.appendChild(acts);
    t.appendChild(tr);
  });
  box.appendChild(t);
  return box;
}

// 混合機型（清單 #14）：每種機型會拿到哪一版、大概多快、放不下給替代方案；可依機型覆寫（一行一個，空的就照群組設定）
function groupPlanBox(g, ovBoxes) {
  const box = el("div", "grp-plan");
  box.appendChild(el("h3", null, "每種機型會拿到哪一版"));
  const body = el("div");
  box.appendChild(body);
  loading(body);
  api(`/api/groups/${g.id}/plan`).then((r) => {
    body.textContent = "";
    if (!r.classes.length) {
      body.appendChild(el("p", "note", r.unknown.length ? `還讀不到 ${r.unknown.join("、")} 的硬體，等它們連上主控台再看。` : "這個群組還沒有機器。"));
      return;
    }
    body.appendChild(el("p", "small muted", r.note));
    r.classes.forEach((c) => {
      const sec = el("div", "grp-class");
      sec.appendChild(el("b", null, c.label));
      sec.appendChild(el("div", "small muted", `${c.nodes.length} 台：${c.nodes.join("、")}`));
      const t = el("table", "tbl");
      c.rows.forEach((x) => {
        const tr = el("tr");
        const nm = el("td");
        nm.appendChild(el("div", "mono small", x.model === "auto" ? "auto（依硬體挑）" : x.model));
        if (x.spec && x.spec !== x.model) nm.appendChild(el("div", "mono", `→ ${x.spec}`));
        if (x.model !== "auto") nm.appendChild(originChips({ model: x.spec || x.model, cn_origin: x.cn }));
        tr.appendChild(nm);
        tr.appendChild(el("td", "small nowrap " + (x.level === "no" || !x.spec ? "bad-t" : ""), x.spec ? x.level_name || "—" : "挑不出來"));
        tr.appendChild(el("td", "num small", x.tok_s ? `約 ${fmt(x.tok_s)} tok/s` : "—"));
        tr.appendChild(el("td", "small", x.why || (x.alt ? `放不下：改用 ${x.alt}` : x.place)));
        t.appendChild(tr);
      });
      sec.appendChild(t);
      const ov = el("textarea");
      ov.value = (c.override || []).join("\n");
      ov.disabled = !canOperate();
      ov.placeholder = "空的就照群組設定";
      ovBoxes[c.key] = ov;
      const f = el("label", "field wide", "這種機型改用（一行一個；空的就照群組設定）");
      f.appendChild(ov);
      sec.appendChild(f);
      body.appendChild(sec);
    });
    if (r.unknown.length) body.appendChild(el("p", "small muted", `還讀不到硬體的：${r.unknown.join("、")}`));
  }).catch((ex) => { body.textContent = ""; body.appendChild(el("p", "note bad", ex.message)); });
  return box;
}

function groupEditor(g, d) {
  const st = g.settings || d.defaults;
  const p = st.profile || {};
  const c = card(`「${g.name}」的設定`, `目前版本 v${g.version}；內容有變才會加一`);
  const form = el("div", "grp-form");
  const fName = groupField(form, "群組名稱", groupInputBox("text", g.name, { disabled: g.name === "未分類" || !isAdmin() }));
  const fKind = el("select");
  fKind.disabled = !isAdmin();
  d.kinds.forEach((k) => { const o = el("option", null, k); o.value = k; o.selected = k === g.kind; fKind.appendChild(o); });
  groupField(form, "種類（只是標籤）", fKind);
  const lines = (a) => (a || []).join("\n");
  const fModels = groupField(form, "要哪些模型（一行一個；寫 auto 由主控台依每台硬體挑版本）", el("textarea"), true);
  fModels.value = lines(st.models);
  const fAllowed = groupField(form, "只准用的模型（一行一個；空的就是不限）", el("textarea"), true);
  fAllowed.value = lines(st.allowed_models);
  const ap = st.allowed_providers;
  const fProvMode = el("select");
  [["any", "不限"], ["none", "只用本機模型，不連外部 API"], ["list", "只准下面這些主機"]].forEach(([v, t]) => {
    const o = el("option", null, t); o.value = v; o.selected = v === (ap == null ? "any" : ap.length ? "list" : "none"); fProvMode.appendChild(o);
  });
  groupField(form, "外部 API（第三方 API 與連外的 MCP 服務，由每台的主控台強制）", fProvMode);
  const fProv = groupField(form, "准連的主機（一行一個：api.openai.com、*.example.com、203.0.113.0/24；本機一律可以）", el("textarea"), true);
  fProv.value = lines(ap);
  const provSync = () => { fProv.parentElement.hidden = fProvMode.value !== "list"; };
  fProvMode.onchange = provSync;
  provSync();
  if ((g.cn_models || []).length) {
    const cn = el("div", "field wide", "設定裡的中國來源模型（照樣可以用，政府案不得使用）");
    cn.appendChild(modelChips(g.cn_models, g.cn_models));
    form.appendChild(cn);
  }
  const num = (v) => (v === null || v === undefined ? "" : v);
  const fCtx = groupField(form, "上下文長度（token，空的就是不指定）", groupInputBox("number", num(p.ctx), { min: 512, step: 512 }));
  const fPar = groupField(form, "並行數", groupInputBox("number", num(p.parallel), { min: 1, max: 64 }));
  const fThink = el("select");
  [["", "不指定"], ["on", "開"], ["off", "關"]].forEach(([v, t]) => {
    const o = el("option", null, t); o.value = v; o.selected = v === (p.thinking === true ? "on" : p.thinking === false ? "off" : ""); fThink.appendChild(o);
  });
  groupField(form, "思考", fThink);
  const fTemp = groupField(form, "溫度（0～2）", groupInputBox("number", num(p.temperature), { min: 0, max: 2, step: 0.05 }));
  const fTopP = groupField(form, "top_p（0～1）", groupInputBox("number", num(p.top_p), { min: 0, max: 1, step: 0.05 }));
  const fRes = groupField(form, "保留給使用者其他程式的記憶體（GiB，加在系統記憶體的底線上）", groupInputBox("number", num(st.reserve_user_gib), { min: 0, step: 1 }));
  const fUser = el("select");
  [["unload", "先卸載模型，記憶體夠了再自動開回來（工作站建議）"], ["keep", "不動（伺服器）"]].forEach(([v, t]) => {
    const o = el("option", null, t); o.value = v; o.selected = v === (st.user_first || "unload"); fUser.appendChild(o);
  });
  groupField(form, "使用者的程式把記憶體用光時", fUser);
  const fLaptop = el("input");
  fLaptop.type = "checkbox";
  fLaptop.checked = st.laptop_care !== false;
  const lapRow = el("label", "grp-checks");
  lapRow.append(fLaptop, document.createTextNode("筆電省電：用電池時不下載、不換上大模型；計費網路（例如手機熱點）時不下載"));
  groupField(form, "筆電", lapRow, true);
  const fRejoin = el("input");
  fRejoin.type = "checkbox";
  fRejoin.checked = !!st.allow_rejoin;
  const rjRow = el("label", "grp-checks");
  rjRow.append(fRejoin, document.createTextNode("允許接回（還原卡）：機器拿得出那一格的接回憑證就接回；拿不出來但主機板識別碼一樣的，列進待核准"));
  groupField(form, "還原卡", rjRow, true);
  const fPow = groupField(form, "顯卡功耗上限（瓦，空的就是不限）", groupInputBox("number", num(st.gpu_power_limit), { min: 30, step: 10 }));
  const rl = st.rate_limit || {};
  const fRate = groupField(form, "下載限速（每台 Mbps，空的就是不限）", groupInputBox("number", num(rl.mbps), { min: 1, step: 10 }));
  const hoursBox = el("div", "grp-hours");
  const addHour = (h) => {
    const row = el("div", "grp-hour");
    const days = {};
    ["一", "二", "三", "四", "五", "六", "日"].forEach((t, i) => {
      const l = el("label");
      const cb = el("input");
      cb.type = "checkbox";
      cb.checked = (h.days || []).includes(i + 1);
      l.append(cb, document.createTextNode(t));
      row.appendChild(l);
      days[i + 1] = cb;
    });
    const from = groupInputBox("time", h.from || "08:00");
    const to = groupInputBox("time", h.to || "17:00");
    const del = el("button", "btn sm", "刪除這段");
    del.type = "button";
    del.onclick = () => row.remove();
    row.append(from, el("span", "small muted", "到"), to, del);
    row.read = () => ({ days: Object.keys(days).filter((k) => days[k].checked).map(Number), from: from.value, to: to.value });
    hoursBox.appendChild(row);
  };
  (rl.hours || []).forEach(addHour);
  const addBtn = el("button", "btn sm", "加一段限速時段");
  addBtn.type = "button";
  addBtn.onclick = () => addHour({ days: [1, 2, 3, 4, 5] });
  const hoursWrap = el("div");
  hoursWrap.append(hoursBox, addBtn);
  groupField(form, "限速時段（每台機器自己的時間；沒有時段就是整天都限）", hoursWrap, true);
  const fRoot = groupField(form, "模型存放位置（完整路徑；還原卡要指到不還原的磁碟；空的用預設）", groupInputBox("text", st.storage_root || "", { placeholder: "/data/xconsole 或 D:\\xconsole" }), true);

  const checks = (names, on) => {
    const box = el("div", "grp-checks");
    const cbs = {};
    Object.entries(names).forEach(([k, t]) => {
      const l = el("label");
      const cb = el("input");
      cb.type = "checkbox"; cb.checked = on.includes(k);
      l.appendChild(cb);
      l.appendChild(document.createTextNode(t));
      box.appendChild(l);
      cbs[k] = cb;
    });
    return [box, cbs];
  };
  const [srcBox, srcCb] = checks(GROUP_SRC_NAMES, st.sources || []);
  groupField(form, "模型可以從哪裡取得（至少選一個）", srcBox, true);
  const [lockBox, lockCb] = checks(GROUP_LOCK_NAMES, st.locked || []);
  groupField(form, "鎖定（使用者在自己那台不能改）", lockBox, true);

  const fApply = el("select");
  Object.entries(GROUP_APPLY_NAMES).forEach(([k, t]) => { const o = el("option", null, t); o.value = k; o.selected = k === (st.apply_at?.mode || "now"); fApply.appendChild(o); });
  groupField(form, "套用時機", fApply);
  const at = st.apply_at?.at ? new Date(st.apply_at.at * 1000) : null;
  // datetime-local 用瀏覽器本地時間；送出前換成時間戳，主控台以自己的時鐘為準
  const local = at ? new Date(at.getTime() - at.getTimezoneOffset() * 60000).toISOString().slice(0, 16) : "";
  const fAt = groupField(form, "指定時間（選「指定時間」才用）", groupInputBox("datetime-local", local));
  c.appendChild(form);
  if ((g.rejoin_pending || []).length) c.appendChild(rejoinPendingBox(g));
  const ovBoxes = {};
  c.appendChild(groupPlanBox(g, ovBoxes));

  const act = el("div", "slot-actions");
  const sb = el("button", "btn primary", "儲存設定");
  sb.onclick = async () => {
    const n = (i) => (i.value.trim() === "" ? null : Number(i.value));
    const ls = (t) => t.value.split(/\n+/).map((x) => x.trim()).filter(Boolean);
    const profile = {};
    if (n(fCtx) !== null) profile.ctx = n(fCtx);
    if (n(fPar) !== null) profile.parallel = n(fPar);
    if (fThink.value) profile.thinking = fThink.value === "on";
    if (n(fTemp) !== null) profile.temperature = n(fTemp);
    if (n(fTopP) !== null) profile.top_p = n(fTopP);
    const apply = { mode: fApply.value };
    if (apply.mode === "at") {
      if (!fAt.value) { toast("選了「指定時間」就要填時間", "bad"); return; }
      apply.at = Math.floor(new Date(fAt.value).getTime() / 1000);
    }
    const settings = {
      models: ls(fModels), allowed_models: ls(fAllowed), profile,
      allowed_providers: { any: null, none: [], list: ls(fProv) }[fProvMode.value],
      reserve_user_gib: n(fRes), gpu_power_limit: n(fPow), storage_root: fRoot.value.trim(),
      rate_limit: n(fRate) === null ? null : { mbps: n(fRate), hours: [...hoursBox.children].map((r) => r.read()) },
      sources: Object.keys(srcCb).filter((k) => srcCb[k].checked),
      locked: Object.keys(lockCb).filter((k) => lockCb[k].checked), apply_at: apply,
      user_first: fUser.value, laptop_care: fLaptop.checked, allow_rejoin: fRejoin.checked,
      overrides: { ...(st.overrides || {}), ...Object.fromEntries(Object.entries(ovBoxes).map(([k, t]) => [k, ls(t)])) },
    };
    try {
      const r = await api(`/api/groups/${g.id}/update`, { method: "POST", body: { name: fName.value.trim(), kind: fKind.value, settings } });
      toast(r.changed ? `已儲存，設定版本升到 v${r.group.version}` : "已儲存（設定內容沒變，版本不動）", "ok");
      render();
    } catch (ex) { toast(ex.message, "bad"); }
  };
  if (canOperate()) act.appendChild(sb);
  c.appendChild(act);
  return c;
}

async function settingsMachines(wrap) {
  const c = card("納管的機器", `共 ${S.fleet.nodes.length} 台`);
  const add = el("button", "btn sm primary", "加一台機器");
  add.onclick = openAddMachine;
  c.querySelector(".card-head").append(el("span", "spacer"), add);
  // 兩句分成兩個文字節點：翻譯是整句比對，拼成一個節點就對不到字典
  const how = el("p", "small muted");
  how.append(document.createTextNode("機器怎麼來的：按「加一台機器」產生一行安裝指令，到那台貼上執行，就會自動出現在這裡；單機版安裝時會先把本機放進來。"),
    i18nGap(), document.createTextNode("主控台連各機代理一律走 HTTPS，只接受加入時收到的那張代理憑證，不會退回明文或關掉驗證。"));
  c.appendChild(how);
  const box = el("div");
  loading(box);
  c.appendChild(box);
  wrap.appendChild(c);

  let nodes;
  try { nodes = (await api("/api/nodes")).nodes; } catch (ex) { box.textContent = ex.message; return; }
  if (!nodes.length) {
    box.textContent = "";
    box.appendChild(el("p", "note", "還沒有納管任何機器。按右上角「加一台機器」開始。"));
    return;
  }
  const MM = { unified_split: "統一記憶體（切兩塊）", unified_single: "統一記憶體（單一池）", discrete: "獨立顯示記憶體" };
  const sb = el("div", "scrollbox");
  const tb = el("table");
  tb.innerHTML = "<thead><tr><th>機器</th><th>群組</th><th>位址</th><th>記憶體架構</th><th>連線</th><th>代理憑證</th><th></th></tr></thead>";
  const body = el("tbody");
  nodes.forEach((n) => {
    const live = S.fleet.nodes.find((x) => x.id === n.id);
    const tr = el("tr");
    tr.appendChild(el("td", "nowrap", n.name));
    tr.appendChild(el("td", "nowrap", n.group));
    const push = n.link === "push";   // 工作站：防火牆擋連入，由那台主動連回主控台
    const local = n.link === "user";  // 受管的系統代理：經本機通道連，不走網路
    tr.appendChild(Object.assign(el("td", "mono break"), { textContent: local ? "本機通道（受管的系統代理）"
      : push ? `${n.host}（由這台連回）` : `${n.host}:${n.agent_port || 9401}` }));
    tr.appendChild(el("td", "nowrap", live?.online ? (MM[live.state.pools.memory_model] || "—") : "—"));
    tr.appendChild(el("td", "nowrap " + (live?.online && !n.clone ? "" : "bad-t"), n.clone ? "疑似複製" : live?.online ? "在線" : (push ? "沒有連回" : "連不上")));
    tr.appendChild(Object.assign(el("td", "mono small break"),
      { textContent: local ? "不需要（作業系統驗身分）" : push ? "不需要（連回時驗權杖）" : n.trusted ? (n.trust_fingerprint || "").slice(0, 23) + "…" : "尚未信任" }));
    const td = el("td", "row-acts");
    const e = el("button", "btn sm", "修改");
    e.onclick = () => openMachineSettings(n.id);
    const r = el("button", "btn sm danger", "移除");
    r.onclick = () => removeMachine(n);
    const sf = el("button", "btn sm", "停用／清除");
    sf.onclick = () => openSafety(n);
    td.append(e, sf, r);
    if (n.clone) {
      const c = el("button", "btn sm", "解除疑似複製");
      c.onclick = () => clearClone(n, n.clone);
      td.prepend(c);
    }
    tr.appendChild(td);
    body.appendChild(tr);
  });
  tb.appendChild(body);
  sb.appendChild(tb);
  box.textContent = "";
  box.appendChild(sb);
}

const SAFETY_HOW = {
  disable: "停掉這台所有模型服務並取消開機自啟，本機不能再啟動或換模型，群組設定先收著不套用。按「恢復」照原樣開回來。",
  enable: "取消停用：停用前開機自啟的模型服務照原樣開回來，停用期間收到的群組設定開始準備與套用。",
  wipe: "停掉模型服務，刪掉Agent工作資料夾、畫圖與影片的產出、模型服務的記錄檔，取消連結進來的外部資料夾（裡面的檔案不動），並清除每位使用者桌面App裡的對話。勾選後連xConsole存放區裡的模型一起刪。刪了不能復原。",
  chats: "只清除對話：每位使用者桌面App裡的對話、附圖與Agent任務紀錄。App開著的馬上清，沒開的等下次開啟時清，清完回報則數；模型服務照常執行。刪了不能復原。",
  revoke: "這台丟掉權杖與連回設定，主控台也不再對它下指令；要重新加入才能再管理。遺失或離職收回的機器，先排「清除」再排這一筆。",
};
const SAFETY_STATE = { pending: "待送", sending: "送出中", done: "已完成", canceled: "已取消", superseded: "被後下的取代" };

function chatsReport(r, id) {
  if (!r || r.id !== id) return "本機App的對話：沒有回報（已被後下的清除取代，或這台現在連不上）";
  const users = Object.entries(r.users || {});
  if (!users.length) return "本機App的對話：等使用者開App時清除";
  return "本機App已清除：" + users.map(([u, x]) => `${u}：${int(x.chats)}則對話、${int(x.tasks)}件Agent任務`).join("；")
    + "。其他使用者下次開App時清除";
}

function taipei(ts) {
  return ts ? new Date(ts * 1000).toLocaleString(uiLocale(), { hour12: false, timeZone: "Asia/Taipei" }) : "—";
}

async function openSafety(n) {
  const body = el("div");
  const ov = modal({ title: `${n.name} 的停用與清除`, bodyNode: body, hasInput: true });
  ov.querySelector(".modal").classList.add("wide");
  const load = async () => {
    loading(body);
    let d;
    try { d = await api(`/api/node/${n.id}/safety`); } catch (ex) { body.textContent = ""; errNote(body, ex.message); return; }
    body.textContent = "";
    const status = d.revoked ? `身分已撤銷（${taipei(d.revoked.at)}，${d.revoked.by || "—"}）`
      : d.disabled ? `已停用（${taipei(d.disabled.at)}，${d.disabled.by || "—"}）` : "正常";
    body.appendChild(el("p", d.revoked || d.disabled ? "note warn" : "note", `目前狀態：${status}`));
    body.appendChild(el("p", "small muted", d.push && !d.online
      ? "這台現在沒有連回。指令會存在主控台，沒有期限，它下次連上時在群組對齊之前先執行；還沒送出前可以取消。"
      : "指令存在主控台，這台連得上就馬上送；連不上的話每分鐘再試，沒有期限。還沒送出前可以取消。"));

    if (d.cmds.length) {
      const tbl = el("table", "api-table");
      const hr = el("tr");
      ["指令", "下指令的人", "時間（台北時間）", "狀態", ""].forEach((h) => hr.appendChild(el("th", null, h)));
      tbl.appendChild(hr);
      d.cmds.forEach((c) => {
        const tr = el("tr");
        tr.appendChild(el("td", "nowrap", d.kinds[c.kind] + (c.opts.models ? "（含模型）" : "")));
        tr.appendChild(el("td", null, c.by || "—"));
        tr.appendChild(el("td", "nowrap", taipei(c.created)));
        const st = el("td", c.error ? "bad-t" : null, SAFETY_STATE[c.state] || c.state);
        if (c.state === "pending" && c.error) st.appendChild(el("div", "small", `上次沒送成：${c.error}`));
        if (c.state === "done") st.appendChild(el("div", "small muted", taipei(c.done)));
        if (c.state === "done" && (c.kind === "chats" || c.kind === "wipe")) st.appendChild(el("div", "small", chatsReport(d.chats_report, c.id)));
        tr.appendChild(st);
        const td = el("td", "nowrap");
        if (c.state === "pending") {
          const b = el("button", "btn sm", "取消");
          b.onclick = async () => {
            try { await api(`/api/node/${n.id}/safety/${c.id}/cancel`, { method: "POST", body: {} }); toast("已取消", "ok"); }
            catch (ex) { toast(ex.message, "bad"); }
            load();
          };
          td.appendChild(b);
        }
        tr.appendChild(td);
        tbl.appendChild(tr);
      });
      const tw = el("div", "md-table-wrap");
      tw.appendChild(tbl);
      body.appendChild(tw);
    }
    if (d.revoked) return;

    const form = el("div", "grp-form");
    const kind = el("select");
    Object.entries(d.kinds).forEach(([k, t]) => { const o = el("option", null, t); o.value = k; kind.appendChild(o); });
    groupField(form, "要做什麼", kind);
    const how = el("p", "small muted");
    const modelsBox = el("label", "grp-checks");
    const models = el("input");
    models.type = "checkbox";
    modelsBox.append(models, document.createTextNode("連存放區裡的模型一起刪"));
    const confirmIn = groupInputBox("text", "", { placeholder: n.name, autocomplete: "off" });
    const confirmField = groupField(form, `輸入這台的名稱「${n.name}」確認`, confirmIn, true).parentNode;
    form.appendChild(modelsBox);
    const go = el("button", "btn danger", "送出");
    const sync = () => {
      how.textContent = SAFETY_HOW[kind.value];
      modelsBox.style.display = kind.value === "wipe" ? "" : "none";
      confirmField.style.display = kind.value === "enable" ? "none" : "";
      go.className = "btn " + (kind.value === "enable" ? "primary" : "danger");
    };
    kind.onchange = sync;
    sync();
    go.onclick = async () => {
      try {
        const r = await api(`/api/node/${n.id}/safety`, { method: "POST",
          body: { kind: kind.value, confirm: confirmIn.value.trim(), models: kind.value === "wipe" && models.checked } });
        toast(r.superseded.length ? `已排入，取代了還沒送出的 ${r.superseded.length} 筆` : "已排入", "ok");
      } catch (ex) { toast(ex.message, "bad"); }
      load();
    };
    body.append(form, how);
    const act = el("div", "slot-actions");
    act.appendChild(go);
    body.appendChild(act);
  };
  load();
}

function importTrust(n) {
  const d = el("div");
  d.appendChild(el("p", "small muted",
    `選 ${n.name} 代理的憑證檔（在該機的 ~/.xconsole/agent-cert.pem）。主控台之後只接受這張憑證，其他人冒充會被拒絕。`));
  const inp = el("input");
  inp.type = "file";
  inp.accept = ".pem,.crt,.cer";
  d.appendChild(inp);
  modal({
    title: `匯入 ${n.name} 的代理憑證`, bodyNode: d, confirmText: "匯入", hasInput: true,
    onConfirm: async () => {
      if (!inp.files[0]) { toast("沒有選檔案", "bad"); return; }
      try {
        const r = await api(`/api/node/${n.id}/trusted-ca`, { method: "POST", body: { file: await readB64(inp.files[0]) } });
        toast(`已信任 ${n.name}：${r.summary.fingerprint256.slice(0, 23)}…`, "ok");
        render();
      } catch (ex) { toast(ex.message, "bad"); }
    },
  });
}

/* ---------------------------------------------------------------- 2 HTTPS 與憑證 */

function tlsSteps(st, ui) {
  const cur = st.current || {};
  const imported = cur.source === "imported";
  const steps = [
    { t: "確認使用者會打的網址", why: "憑證必須涵蓋這些網址與 IP，不然使用者會看到憑證錯誤",
      done: (st.hostnames || []).length > 0 },
    { t: "取得憑證", why: "已有憑證就直接上傳；沒有就在下面產生 CSR 交給憑證廠商",
      done: imported || !!st.csr || !!ui.inspected },
    { t: "上傳並檢查", why: "先看懂哪裡有問題再決定套不套，不會直接換上去",
      done: imported || !!(ui.inspected && ui.inspected.ok) },
    { t: "套用", why: "不必重開機，新連線立刻生效；失敗會自動換回原本那張", done: imported },
    { t: "開啟 HSTS", why: "讓瀏覽器以後一律走 HTTPS，不會被降級成 http",
      done: !!cur.hsts, blocked: !st.hsts_allowed, need: "（要先換成正式憑證）" },
  ];
  let firstOpen = steps.findIndex((s) => !s.done);
  steps.forEach((s, i) => {
    if (s.done) s.state = "done";
    else if (s.blocked && i !== firstOpen) s.state = "blocked";
    else if (i === firstOpen) s.state = s.blocked ? "blocked" : "now";
    else s.state = "blocked";
  });
  return steps;
}

function renderSteps(steps) {
  const box = el("div");
  const done = steps.filter((s) => s.done).length;
  const next = steps.findIndex((s) => s.state === "now");
  const head = el("div", "steps-head");
  head.appendChild(el("span", "count", `${done}/${steps.length} 步完成`));
  const required = steps.filter((s) => !s.optional);
  head.appendChild(el("span", "next", next >= 0 ? `下一步：${next + 1}. ${steps[next].t}`
    : required.every((s) => s.done) ? (done === steps.length ? "全部完成" : "必要步驟都完成了，其餘可略過")
      : "還有步驟要先完成前面的才能做"));
  box.appendChild(head);
  const g = el("div", "steps");
  steps.forEach((s, i) => {
    const d = el("div", "step " + s.state);
    const t = el("div", "t");
    t.appendChild(el("span", "n", String(i + 1)));
    t.appendChild(document.createTextNode(s.t));
    d.appendChild(t);
    d.appendChild(el("div", "why", s.why));
    const lbl = { done: "已完成", now: "現在做這步", blocked: "還不能做", skip: "可略過" }[s.state];
    const need = s.state === "blocked"
      ? (s.blocked && s.need ? s.need : `（要先完成第 ${steps.findIndex((x) => !x.done && !x.optional) + 1} 步）`) : "";
    const stEl = el("span", "st", lbl);
    if (need) stEl.append(i18nGap(), document.createTextNode(need));      // 分開放：翻譯才對得到「還不能做」與「（要先完成第 n 步）」
    d.appendChild(stEl);
    if (s.go && s.state !== "done" && s.state !== "blocked") {
      const b = el("button", "btn sm" + (s.state === "now" ? " primary" : ""), s.go[0]);
      b.onclick = s.go[1];
      d.appendChild(b);
    }
    g.appendChild(d);
  });
  box.appendChild(g);
  // 手機上順序軸是橫向滑動的：把「現在做這步」捲到眼前，不要讓人以為只有第一步
  setTimeout(() => {
    const now = g.querySelector(".step.now");
    if (now && g.scrollWidth > g.clientWidth) g.scrollLeft = now.offsetLeft - g.offsetLeft;
  }, 0);
  return box;
}

async function settingsTls(wrap) {
  const ui = S.tlsUi || (S.tlsUi = {});
  let st;
  const top = el("section", "card");
  loading(top);
  wrap.appendChild(top);
  try { st = await api("/api/tls/status"); } catch (ex) { top.textContent = ex.message; return; }
  const cur = st.current || {};

  // ---- 順序軸
  top.textContent = "";
  top.appendChild(renderSteps(tlsSteps(st, ui)));

  // ---- 目前憑證
  const cc = card("目前使用的憑證", cur.source === "imported" ? "已匯入" : "暫用自簽");
  const lvl = cur.level === "ok" ? "" : cur.level === "warn" ? "warn" : "bad";
  if (cur.selfSigned) cc.appendChild(el("p", "note warn",
    "目前是系統自己產生的暫用自簽憑證，使用者第一次連線會看到安全警告。正式上線請匯入憑證廠商或貴單位 CA 簽發的憑證。"));
  const rows = [
    ["涵蓋的網址", [...(cur.dns || []), ...(cur.ips || [])].join("、") || "—"],
    ["發行者", cur.issuer || "—"],
    ["到期", `${cur.validToTaipei}（台北時間），剩 ${cur.daysLeft} 天`],
    ["金鑰", cur.key || "—"],
    ["憑證鏈", `${cur.chainLength || 1} 張`],
    ["指紋（SHA-256 前 16 碼）", (cur.fingerprint256 || "").slice(0, 47)],
    ["套用時間", cur.appliedAtTaipei ? cur.appliedAtTaipei + "（台北時間）" : "—"],
  ];
  const kvb = el("div");
  kvb.style.maxWidth = "640px";
  rows.forEach(([k, v]) => {
    const r = kvRow(k, v);
    if (k === "到期" && lvl) r.querySelector(".v").style.color = lvl === "warn" ? "var(--warn)" : "var(--bad)";
    kvb.appendChild(r);
  });
  cc.appendChild(kvb);
  const ccAct = el("div", "slot-actions");
  const rb = el("button", "btn sm", "還原上一張");
  rb.disabled = !(st.history || []).length;
  rb.title = (st.history || [])[0] ? `上一張：${st.history[0].subject}，${st.history[0].validToTaipei} 到期` : "沒有上一張";
  rb.onclick = () => modal({
    title: "還原上一張憑證", hasInput: false, danger: true, confirmText: "還原",
    bodyNode: el("p", "small muted", `會換回 ${st.history[0]?.subject || "上一張"}（${st.history[0]?.validToTaipei || ""} 到期）。新連線立刻生效，不必重開。`),
    onConfirm: async () => {
      try { const r = await api("/api/tls/rollback", { method: "POST" }); toast(r.message, "ok"); } catch (ex) { toast(ex.message, "bad"); }
      await loadSession();
      render();
    },
  });
  ccAct.appendChild(rb);
  const bs = el("button", "btn sm", "依目前網址重產暫用自簽");
  bs.onclick = () => modal({
    title: "重新產生暫用自簽", danger: cur.source === "imported", confirmText: "重新產生",
    bodyNode: el("p", "small muted", cur.source === "imported"
      ? "目前是正式憑證。換回暫用自簽之後，使用者連線會看到安全警告，確定嗎？"
      : "會依「使用者會打的網址」重新產一張暫用自簽，瀏覽器需要再確認一次。"),
    onConfirm: async () => {
      try { const r = await api("/api/tls/bootstrap", { method: "POST", body: { confirm: true } }); toast(r.message, "ok"); } catch (ex) { toast(ex.message, "bad"); }
      render();
    },
  });
  ccAct.appendChild(bs);
  cc.appendChild(ccAct);
  // 兩欄排：一張卡一整列會讓這頁長到兩屏半，管理者要一直往下捲
  const row1 = el("div", "grid pair"), row2 = el("div", "grid pair"), row3 = el("div", "grid pair");
  wrap.append(row1, row2, row3);
  row1.appendChild(cc);

  // ---- 第 1 步：網址
  const hc = card("1. 使用者會打的網址", "一行一個，網域或 IP 都可以");
  const ta = el("textarea");
  ta.value = (st.hostnames || []).join("\n");
  hc.appendChild(ta);
  const hb = el("button", "btn sm", "儲存網址");
  hb.onclick = async () => {
    const list = ta.value.split(/\s+/).map((x) => x.trim()).filter(Boolean);
    try { await api("/api/tls/settings", { method: "POST", body: { hostnames: list } }); toast("網址已儲存", "ok"); render(); }
    catch (ex) { toast(ex.message, "bad"); }
  };
  const hbr = el("div", "slot-actions");
  hbr.appendChild(hb);
  hc.appendChild(hbr);
  row1.appendChild(hc);

  // ---- 第 2 步：CSR
  const csrc = card("2. 還沒有憑證：產生 CSR 交給憑證廠商", "私鑰在這台伺服器上產生並加密保存，不會離開伺服器");
  if (st.csr) {
    csrc.appendChild(el("p", "note", `已有一份待配對的 CSR（${st.csr.cn}，${st.csr.createdTaipei}（台北時間）產生）。`
      + "廠商簽回憑證後，在下面第 3 步只要上傳憑證，系統會自動對上這把私鑰。"));
    const dl = el("button", "btn sm primary", "下載 CSR");
    dl.onclick = async () => {
      try {
        const res = await fetch("/api/tls/csr", { credentials: "same-origin" });
        if (!res.ok) throw new Error("下載失敗");
        download(`${st.csr.cn}.csr`, await res.text(), "application/pkcs10");
      } catch (ex) { toast(ex.message, "bad"); }
    };
    const r = el("div", "slot-actions"); r.appendChild(dl); csrc.appendChild(r);
  }
  const fr = el("div", "form-row");
  const mk = (label, node) => { const d = el("div"); d.appendChild(el("label", null, label)); d.appendChild(node); fr.appendChild(d); return node; };
  // 不預填：憑證廠商要的是完整網域名稱，預填主機名稱（例 HP-Z2-Mini-G1a）會被直接退件
  const cnI = mk("主要網址（CN）", Object.assign(el("input"), { type: "text", value: "", placeholder: "例：xconsole.貴單位網域.tw" }));
  const orgI = mk("單位名稱（選填）", Object.assign(el("input"), { type: "text", value: "" }));
  const ktI = mk("金鑰類型", el("select"));
  [["rsa2048", "RSA 2048（相容性最好）"], ["ec256", "ECC P-256（較新、較快）"]].forEach(([v, t]) => { const o = el("option", null, t); o.value = v; ktI.appendChild(o); });
  // 手機上先收起來：大多數人手上已經有憑證，直接做第3步
  const form = el("details", "upd-manual");
  form.open = window.innerWidth > 860;
  form.append(el("summary", null, "填資料產生 CSR"), fr,
    el("p", "small muted", "其他網址會自動放進 CSR 的主體別名（SAN）：" + (st.hostnames || []).join("、")));
  csrc.appendChild(form);
  const gb = el("button", "btn sm", st.csr ? "重新產生 CSR（舊的會作廢）" : "產生 CSR");
  gb.onclick = async () => {
    try {
      const r = await api("/api/tls/csr", { method: "POST",
        body: { cn: cnI.value.trim(), org: orgI.value.trim(), key_type: ktI.value, hostnames: st.hostnames } });
      download(`${cnI.value.trim()}.csr`, r.csr, "application/pkcs10");
      toast("CSR 已產生並下載，請交給憑證廠商", "ok");
      render();
    } catch (ex) { toast(ex.message, "bad"); }
  };
  const gr = el("div", "slot-actions"); gr.appendChild(gb); form.appendChild(gr);
  row2.appendChild(csrc);

  // ---- 第 3、4 步：上傳、檢查、套用
  const up = card("3. 上傳並檢查　4. 套用", "PFX／P12、PEM、CER、CRT、KEY、P7B 都可以，順序不拘");
  const dz = el("div", "dropzone");
  dz.append(el("strong", null, "把憑證檔拖到這裡，或點這裡選檔"), document.createTextNode("可以一次選多個檔案（例如憑證、私鑰、中繼憑證三個檔）"));
  const fi = el("input");
  fi.type = "file"; fi.multiple = true; fi.hidden = true;
  fi.accept = ".pfx,.p12,.pem,.cer,.crt,.key,.p7b,.p7c,.der";
  dz.appendChild(fi);
  const fl = el("div", "filelist");
  const pwBox = el("div", "form-row");
  pwBox.style.marginTop = "10px";
  const pfxPw = Object.assign(el("input"), { type: "password", autocomplete: "off", placeholder: "PFX 匯出時設定的密碼" });
  const keyPw = Object.assign(el("input"), { type: "password", autocomplete: "off", placeholder: "私鑰的密碼" });
  const pfxWrap = el("div"); pfxWrap.appendChild(el("label", null, "PFX／P12 密碼")); pfxWrap.appendChild(pfxPw);
  const keyWrap = el("div"); keyWrap.appendChild(el("label", null, "私鑰密碼")); keyWrap.appendChild(keyPw);
  pfxWrap.hidden = true; keyWrap.hidden = true;
  pwBox.appendChild(pfxWrap); pwBox.appendChild(keyWrap);
  const res = el("div");
  const act = el("div", "slot-actions");
  const ib = el("button", "btn sm primary", "檢查");
  const ab = el("button", "btn sm", "套用這張憑證");
  ab.disabled = true;
  act.appendChild(ib); act.appendChild(ab);
  ui.files = ui.files || [];

  const showFiles = async () => {
    fl.textContent = "";
    let needPfx = false, needKey = false;
    for (const f of ui.files) {
      fl.appendChild(el("span", "chip", f.name));
      if (/\.(pfx|p12)$/i.test(f.name)) needPfx = true;
      if (/\.(pem|key)$/i.test(f.name) && f.size < 200000) {
        const txt = await f.text();
        if (/ENCRYPTED/.test(txt)) needKey = true;
      }
    }
    // 偵測到 PFX 才出現密碼欄、偵測到加密私鑰才出現私鑰密碼欄
    pfxWrap.hidden = !needPfx && !ui.inspected?.need_password;
    keyWrap.hidden = !needKey && !ui.inspected?.need_key_password;
  };
  const addFiles = (list) => {
    for (const f of list) if (!ui.files.some((x) => x.name === f.name && x.size === f.size)) ui.files.push(f);
    ui.inspected = null; ab.disabled = true; res.textContent = "";
    showFiles();
  };
  dz.onclick = () => fi.click();
  fi.onchange = (e) => addFiles(e.currentTarget.files);
  dz.addEventListener("dragover", (e) => { e.preventDefault(); dz.classList.add("over"); });
  dz.addEventListener("dragleave", () => dz.classList.remove("over"));
  dz.addEventListener("drop", (e) => { e.preventDefault(); dz.classList.remove("over"); addFiles(e.dataTransfer.files); });
  [pfxPw, keyPw].forEach((x) => imeGuard(x, () => ib.click()));

  const showResult = (r) => {
    res.textContent = "";
    const grp = (cls, title, items) => {
      if (!items?.length) return;
      const g = el("div", "res-group " + cls);
      g.appendChild(el("h4", null, title));
      const ul = el("ul");
      items.forEach((t) => ul.appendChild(el("li", null, t)));
      g.appendChild(ul);
      res.appendChild(g);
    };
    grp("bad", "不能套用", r.errors);
    grp("warn", "要注意", r.warnings);
    grp("ok", "可以套用", r.passes);
    if (r.summary) {
      const s = r.summary;
      res.appendChild(el("p", "small muted", `這張憑證：${s.subject}，發行者 ${s.issuer}，${s.validToTaipei}（台北時間）到期，`
        + `涵蓋 ${[...s.dns, ...s.ips].join("、")}，指紋 ${s.fingerprint256.slice(0, 23)}…`));
    }
  };
  ib.onclick = async () => {
    if (!ui.files.length) { toast("請先選擇檔案", "bad"); return; }
    ib.disabled = true;
    try {
      const files = [];
      for (const f of ui.files) files.push({ name: f.name, data: await readB64(f) });
      const r = await api("/api/tls/inspect", { method: "POST", body: { files, password: pfxPw.value, key_password: keyPw.value } });
      ui.inspected = r;
      showResult(r);
      ab.disabled = !r.ok;
      if (r.need_password) pfxWrap.hidden = false;
      if (r.need_key_password) keyWrap.hidden = false;
    } catch (ex) { toast(ex.message, "bad"); }
    ib.disabled = false;
  };
  ab.onclick = () => {
    const s = ui.inspected.summary;
    modal({
      title: "套用這張憑證", confirmText: "套用",
      bodyNode: el("p", "small muted", `換成 ${s.subject}（${s.issuer}，${s.validToTaipei} 到期）。`
        + "新連線立刻使用，已連上的不會中斷；系統會實際連自己一次核對，不對就自動換回原本那張。"),
      onConfirm: async () => {
        try {
          const r = await api("/api/tls/apply", { method: "POST", body: { token: ui.inspected.token } });
          toast(r.message, "ok");
          ui.files = []; ui.inspected = null;
        } catch (ex) { toast(ex.message, "bad"); }
        await loadSession();
        render();
      },
    });
  };
  up.appendChild(dz); up.appendChild(fl); up.appendChild(pwBox); up.appendChild(act); up.appendChild(res);
  row2.appendChild(up);
  if (ui.files.length) showFiles();
  if (ui.inspected) { showResult(ui.inspected); ab.disabled = !ui.inspected.ok; }

  // ---- 第 5 步：HSTS
  const hs = card("5. HSTS", "讓瀏覽器以後一律走 HTTPS");
  const lab = el("label", "switch" + (st.hsts_allowed ? "" : " disabled"));
  const cb = el("input");
  cb.type = "checkbox"; cb.checked = !!cur.hsts; cb.disabled = !st.hsts_allowed;
  lab.appendChild(cb);
  lab.appendChild(document.createTextNode(cur.hsts ? "已開啟" : "未開啟"));
  hs.appendChild(lab);
  hs.appendChild(el("p", "small muted", st.hsts_allowed
    ? "開啟後一年內，瀏覽器不會再用 http 連這台。之後憑證出問題時，使用者連「略過警告」都沒有，所以只在正式憑證驗證過後才開。"
    : "目前是暫用自簽或憑證已過期，不能開啟——開了之後憑證一出問題，使用者連「略過警告」都沒有。"));
  cb.onchange = async (e) => {
    const on = e.target.checked;
    try { await api("/api/tls/settings", { method: "POST", body: { hsts: on } }); toast(on ? "HSTS 已開啟" : "HSTS 已關閉", "ok"); }
    catch (ex) { toast(ex.message, "bad"); }
    render();
  };
  row3.appendChild(hs);
  await settingsLinkCard(row3);
}

// 工作站主動連回用的通道：另一個埠、另一張憑證。換上面那張管理網頁的憑證不會影響它
async function settingsLinkCard(wrap) {
  let li;
  try { li = await api("/api/link"); } catch (ex) { return; }
  const day = (t) => t ? new Date(t * 1000).toLocaleString(uiLocale(), { hour12: false, timeZone: "Asia/Taipei" }).slice(0, 10) : "—";
  const ring = li.ring || {};
  let c = card("工作站連回通道", `主動連回的機器 ${li.nodes} 台；這裡的憑證和上面的管理網頁憑證分開，換那張不會讓工作站斷線`);
  const kv = el("div");
  kv.style.maxWidth = "640px";
  kv.appendChild(kvRow("通道埠", li.listen && li.listen.ok ? `${li.port}（有在聽）` : (li.listen && li.listen.error) || `${li.port}（沒有在聽）`));
  const name = { current: "使用中", next: "輪替中（發給各台）", retired: "退役（保留到期就刪）" };
  (ring.keys || []).forEach((k) => kv.appendChild(kvRow(`通道憑證・${name[k.state] || k.state}`,
    `${k.fingerprint256.slice(0, 16)}…，${day(k.created)} 產生` + (k.retire_at ? `，${day(k.retire_at)} 刪除（台北時間）` : ""))));
  c.appendChild(kv);
  if (li.listen && !li.listen.ok) c.appendChild(el("p", "note warn", "通道埠沒有在聽：主動連回的工作站都連不上。請確認這個埠沒被別的程式占用，再重開主控台。"));
  if (ring.rotating) c.appendChild(el("p", "note", ring.waiting.length
    ? `新的通道憑證正在發給各台，在線的都收到後自動換上。還在等：${ring.waiting.slice(0, 20).join("、")}${ring.waiting.length > 20 ? ` 等 ${ring.waiting.length} 台` : ""}`
    : "新的通道憑證已發出，正在換上。"));
  // 對外網址與代理伺服器只有筆電在外面連回、或公司網路要經代理時才用得到：收起來，有填過就預設打開
  const more = el("details", "upd-manual");
  more.open = !!((li.public || []).length || li.proxy);
  more.appendChild(el("summary", null, "換通道憑證、對外網址與代理伺服器"));
  c.appendChild(more);
  const cc0 = c;
  c = more;
  c.appendChild(el("p", "small muted",
    `換通道憑證時，舊的會再保留 ${ring.retain_days || 30} 天：這段時間關機或沒帶回來的機器，一連上就自動拿到新的；超過 ${ring.retain_days || 30} 天都沒上線的要重新加入。`));
  const act = el("div", "slot-actions");
  const rb = el("button", "btn sm", "換通道憑證");
  rb.disabled = !!ring.rotating;
  rb.title = ring.rotating ? "上一次還沒完成" : "";
  rb.onclick = () => modal({
    title: "換通道憑證", hasInput: false, confirmText: "換",
    bodyNode: el("p", "small muted", "會產生一張新的通道憑證，經現有的通道發給每台主動連回的機器。在線的都收到後才換上，工作站不會斷線。"),
    onConfirm: async () => {
      try { const r = await api("/api/link/rotate", { method: "POST" }); toast(r.message, "ok"); } catch (ex) { toast(ex.message, "bad"); }
      render();
    },
  });
  act.appendChild(rb);
  c.appendChild(act);
  c.appendChild(el("h3", null, "對外網址"));
  c.appendChild(el("p", "small muted",
    "筆電帶回家或在外面時，從這些位址連回來（一行一個，寫成「主機:埠」，例如 vpn.example.com:9402）。對外只要開通道埠，不必開管理網頁的埠。各台在辦公室裡照樣走內部位址，連不到才改走這些。"));
  const ta = el("textarea");
  ta.value = (li.public || []).join("\n");
  c.appendChild(ta);
  c.appendChild(el("h3", null, "代理伺服器"));
  c.appendChild(el("p", "small muted",
    "公司網路要經代理伺服器才能連到主控台時填，寫成 http://主機:埠。留空就用各台自己的系統設定；都不通時各台會改直連試試。需要帳密的代理伺服器請設在各台的系統設定，主控台不保存代理伺服器的密碼。"));
  const px = el("input");
  px.type = "text";
  px.value = li.proxy || "";
  px.placeholder = "http://proxy.example.com:3128";
  c.appendChild(px);
  const sb = el("button", "btn sm", "儲存並發給各台");
  sb.onclick = async () => {
    const pub = ta.value.split(/\s+/).map((x) => x.trim()).filter(Boolean);
    try {
      await api("/api/link/settings", { method: "POST", body: { public: pub, proxy: px.value.trim() } });
      toast("已儲存，在線的工作站幾秒內就會收到", "ok");
      render();
    } catch (ex) { toast(ex.message, "bad"); }
  };
  const sr = el("div", "slot-actions");
  sr.appendChild(sb);
  c.appendChild(sr);
  wrap.appendChild(cc0);
}

/* ---------------------------------------------------------------- 3 使用報告 */

async function settingsReport(wrap) {
  const days = S.reportDays || 30;
  const head = card("服務使用報告", "數字全由系統的取樣與操作紀錄算出");
  const per = el("div", "slot-actions");
  per.appendChild(el("span", "small muted", "期間："));
  [7, 30, 90].forEach((d) => {
    const b = el("button", "btn sm" + (d === days ? " primary" : ""), `近 ${d} 天`);
    b.onclick = () => { S.reportDays = d; render(); };
    per.appendChild(b);
  });
  per.appendChild(el("span", "spacer"));
  const dj = el("button", "btn sm", "下載 JSON");
  per.appendChild(dj);
  head.appendChild(per);
  const box = el("div");
  loading(box);
  head.appendChild(box);
  wrap.appendChild(head);

  let r;
  try { r = await api(`/api/admin/usage-report?days=${days}`); } catch (ex) { box.textContent = ex.message; return; }
  dj.onclick = () => download(`xConsole-使用報告-近${days}天.json`, JSON.stringify(r, null, 1), "application/json");
  box.textContent = "";
  box.appendChild(el("p", "small muted", `${r.period.from} 至 ${r.period.to}（台北時間）`));
  if (r.period.note) box.appendChild(el("p", "note warn", i18nUi(r.period.note)));

  const fmtN = (v) => (v === null || v === undefined) ? "—" : Number(v).toLocaleString(uiLocale());
  const t = r.build_vs_buy.local;
  const tiles = el("div", "tiles light");
  const tile = (k, v, s) => { const d = el("div", "tile"); d.appendChild(el("div", "k", k)); d.appendChild(el("div", "v", v)); if (s) d.appendChild(el("div", "s", s)); return d; };
  tiles.appendChild(tile("登入次數", fmtN(r.people.logins_ok), `失敗 ${fmtN(r.people.logins_failed)} 次`));
  tiles.appendChild(tile("操作次數", fmtN(r.people.operations), `${fmtN(r.people.distinct_users)} 個帳號`));
  tiles.appendChild(tile("地端處理請求", fmtN(t.requests), `匯入 ${fmtN(t.prompt)} token`));
  tiles.appendChild(tile("快取命中", r.build_vs_buy.cache_hit_ratio === null ? "—" : `${(r.build_vs_buy.cache_hit_ratio * 100).toFixed(1)}%`, "重用的提示占比"));
  tiles.appendChild(tile("GPU 用電", `${r.spend.gpu_energy_kwh} 度`, r.spend.est_ntd ? `約 NT$ ${fmtN(r.spend.est_ntd)}` : "未設電價"));
  tiles.appendChild(tile("待處理", String(r.health.items.length), r.health.summary));
  box.appendChild(tiles);

  // 設備
  const ac = card("設備有沒有用到");
  const sb = el("div", "scrollbox");
  const tb = el("table");
  tb.innerHTML = "<thead><tr><th>機器</th><th>在線比例</th><th>池子平均／峰值</th><th>系統記憶體最低</th><th>低於底線</th><th>運作中欄位</th></tr></thead>";
  const body = el("tbody");
  r.assets.nodes.forEach((n) => {
    const tr = el("tr");
    [n.node, n.online_ratio === null ? "—" : `${(n.online_ratio * 100).toFixed(1)}%`,
     `${fmt(n.pool_used_avg_gib)}／${fmt(n.pool_used_peak_gib)} GiB（共 ${fmt(n.pool_total_gib, 0)}）`,
     n.memory_model === "unified_single" ? "單一池" : `${fmt(n.ram_free_min_gib)} GiB`,
     `${n.below_floor_samples} 次`, `${fmt(n.slots_busy_avg, 1)}／${n.slots_total}`].forEach((v) => tr.appendChild(el("td", null, v)));
    body.appendChild(tr);
  });
  if (!r.assets.nodes.length) { const tr = el("tr"); const td = el("td", null, "本期還沒有取樣資料"); td.colSpan = 6; tr.appendChild(td); body.appendChild(tr); }
  tb.appendChild(body); sb.appendChild(tb); ac.appendChild(sb);
  wrap.appendChild(ac);

  // 健康
  const hc = card("系統健康與治理", r.health.summary);
  if (!r.health.items.length) hc.appendChild(el("p", "note", "本期無異常。"));
  r.health.items.forEach((it) => {
    const g = el("div", "res-group " + (it.level === "緊急" ? "bad" : "warn"));
    g.appendChild(el("h4", null, `${it.level}：${it.what}`));
    g.appendChild(el("div", "small", it.fix));
    hc.appendChild(g);
  });
  wrap.appendChild(hc);

  // 估算假設
  const sc = card("估算用的假設", "沒有設定就不換算金額，報告裡會寫明");
  sc.appendChild(el("p", "assume", r.spend.assumption));
  sc.appendChild(el("p", "assume", r.build_vs_buy.assumption || r.build_vs_buy.cloud_equivalent?.assumption || ""));
  let cfg;
  try { cfg = (await api("/api/settings")).report || {}; } catch (_) { cfg = {}; }
  // 填單價是罕用的管理動作，平常收起來；假設的文字說明上面照常顯示
  const det = el("details");
  const sumy = el("summary", "small", "修改估算假設（電價、雲端參考單價）");
  sumy.style.cursor = "pointer";
  det.appendChild(sumy);
  const fr = el("div", "form-row");
  fr.style.marginTop = "10px";
  const mk = (label, v, ph) => { const d = el("div"); d.appendChild(el("label", null, label)); const i = Object.assign(el("input"), { type: "text", value: v ?? "", placeholder: ph || "" }); d.appendChild(i); fr.appendChild(d); return i; };
  const ref = cfg.cloud_ref || {};
  const pI = mk("電價（NT$／度）", cfg.price_ntd_per_kwh, "例：貴單位電費單上的平均單價");
  const nI = mk("雲端參考模型名稱", ref.name, "例：某雲端模型");
  const iI = mk("每百萬輸入 token（US$）", ref.usd_per_mtok_in, "照該模型官方定價填");
  const oI = mk("每百萬輸出 token（US$）", ref.usd_per_mtok_out, "照該模型官方定價填");
  const fI = mk("匯率（NT$／US$）", ref.ntd_per_usd, "選填");
  det.appendChild(fr);
  sc.appendChild(det);
  const sv = el("button", "btn sm", "儲存假設");
  sv.onclick = async () => {
    try {
      await api("/api/settings", { method: "POST", body: { report: { price_ntd_per_kwh: pI.value,
        cloud_ref: { name: nI.value, usd_per_mtok_in: iI.value, usd_per_mtok_out: oI.value, ntd_per_usd: fI.value } } } });
      toast("已儲存，報告會依新的假設重算", "ok"); render();
    } catch (ex) { toast(ex.message, "bad"); }
  };
  const svr = el("div", "slot-actions"); svr.appendChild(sv); det.appendChild(svr);
  sc.appendChild(el("p", "small muted", "要產出給主管看的 Word 月報，在有 xConsole 原始碼的電腦上執行："
    + "python3 scripts/report/build_usage_report.py --days 30"));
  wrap.appendChild(sc);
}

/* ---------------------------------------------------------------- 4 帳號與安全 */

// 桌面版：區網存取開關（預設只有這台自己用；打開才讓別台電腦連進來，走 HTTPS＋密碼）
function settingsLan(wrap, me) {
  const c = card("區網存取", me.lan_access ? `別台電腦可以用 https://這台的位址:${me.https_port} 連進來（要登入）`
    : "目前只有這台電腦自己能用");
  const row = el("div", "slot-actions");
  const b = el("button", "btn sm" + (me.lan_access ? "" : " primary"), me.lan_access ? "關閉區網存取" : "打開區網存取");
  b.onclick = async () => {
    b.disabled = true;
    try {
      await api("/api/settings/lan", { method: "POST", body: { on: !me.lan_access } });
      toast(me.lan_access ? "已關閉，主控台重新啟動中" : "已打開，主控台重新啟動中", "ok");
      setTimeout(() => location.reload(), 4000);
    } catch (ex) { toast(ex.message, "bad"); b.disabled = false; }
  };
  row.appendChild(b);
  c.appendChild(row);
  if (me.password_unset) c.appendChild(el("p", "small muted", "要先在下面設一組密碼，才能打開區網存取。"));
  wrap.appendChild(c);
}

function passwordCard(wrap, me, after) {
  const first = me.app_window && me.password_unset;
  const c = card(first ? "設定密碼" : "變更密碼", first ? "這台的視窗不用密碼；別台電腦連進來（區網存取）時要用這組密碼登入"
    : `目前登入：${me.username || me.user || "admin"}`);
  const fr = el("div", "form-row");
  const mk = (label) => { const d = el("div"); d.appendChild(el("label", null, label)); const i = Object.assign(el("input"), { type: "password", autocomplete: "new-password" }); d.appendChild(i); fr.appendChild(d); return i; };
  const o = first ? { value: "" } : mk(me.must_change ? "目前的密碼（管理員給的一次性密碼）" : "目前的密碼");
  const n1 = mk("新密碼（至少 12 碼）");
  const n2 = mk("再輸入一次新密碼");
  c.appendChild(fr);
  const b = el("button", "btn sm primary", first ? "設定密碼" : "變更密碼");
  const go2 = async () => {
    if (n1.value !== n2.value) { toast("兩次輸入的新密碼不一樣", "bad"); return; }
    try {
      const r = await api("/api/account/password", { method: "POST", body: { old: o.value, new: n1.value } });
      toast(r.message, "ok");
      if (after) after(); else if (me.app_window) { n1.value = n2.value = ""; render(); } else setTimeout(showLogin, 800);
    } catch (ex) { toast(ex.message, "bad"); }
  };
  b.onclick = go2;
  [o, n1, n2].filter((x) => x.tagName).forEach((x) => imeGuard(x, go2));
  const br = el("div", "slot-actions"); br.appendChild(b); c.appendChild(br);
  c.appendChild(el("p", "small muted", "密碼以 PBKDF2-SHA256（20 萬輪）加鹽雜湊後存檔，不存明文。變更後所有已登入的裝置都會被登出。"));
  wrap.appendChild(c);
  return c;
}

async function settingsAccount(wrap) {
  let me = {};
  try { me = await api("/api/settings"); } catch (_) { /* 沒拿到就顯示預設 */ }
  if (me.desktop) { S.lanOn = !!me.lan_access; settingsLan(wrap, me); }
  passwordCard(wrap, me);

  const ac = card("最近的操作紀錄", "只記操作與結果，不記密碼、私鑰與權杖");
  const box = el("div");
  loading(box);
  ac.appendChild(box);
  wrap.appendChild(ac);
  try {
    const items = (await api("/api/admin/audit?limit=200")).items;
    const LABEL = { "auth.login": "登入", "slot.start": "啟動", "slot.stop": "停止", "slot.restart": "重啟",
      "model.swap": "換模型", "profile.apply": "切換情境", "all.stop": "全部停止", "tls.inspect": "檢查憑證",
      "tls.apply": "套用憑證", "tls.rollback": "還原憑證", "tls.csr": "產生 CSR", "tls.hsts": "HSTS 開關",
      "tls.hostnames": "修改網址", "tls.bootstrap": "重產自簽", "tls.expiry_notice": "憑證到期提醒",
      "trust.import": "信任代理憑證", "account.password": "變更密碼", "settings.report": "修改報告假設",
      "branding.update": "修改品牌名稱", "branding.logo": "更換 Logo" };
    const sb = el("div", "scrollbox");
    const tb = el("table");
    tb.innerHTML = "<thead><tr><th>時間（台北）</th><th>帳號</th><th>來源</th><th>動作</th><th>對象</th><th>結果</th></tr></thead>";
    const body = el("tbody");
    items.forEach((a) => {
      const tr = el("tr");
      [new Date(a.ts * 1000).toLocaleString(uiLocale(), { timeZone: "Asia/Taipei", hour12: false }),
       a.user || "—", a.ip || "—", LABEL[a.action] || a.action, a.target || "—",
       a.ok ? "成功" : ((a.detail && a.detail.blocked) ? "被准入擋下" : "失敗")].forEach((v) => tr.appendChild(el("td", null, v)));
      body.appendChild(tr);
    });
    if (!items.length) { const tr = el("tr"); const td = el("td", null, "還沒有紀錄"); td.colSpan = 6; tr.appendChild(td); body.appendChild(tr); }
    tb.appendChild(body); sb.appendChild(tb);
    box.textContent = ""; box.appendChild(sb);
  } catch (ex) { box.textContent = ex.message; }
}

/* ---------------------------------------------------------------- 使用金鑰
   裝好就自動試用30天，之後要輸入金鑰才能操作；沒有或過期只能看。輸入金鑰的地方一直在「設定 › 金鑰與授權」。
   試用到期後管理員一登入就先看到輸入金鑰的頁（可以按「先看看」略過），之後上方一直有提醒，直到輸入為止。 */

// 金鑰沒輸入或到期：每一頁上方都提醒，因為什麼都不能操作。還在期限內的只放進通知
function actBanner() {
  const b = $("#act-banner"), a = S.me?.activation;
  b.hidden = !a || !a.message || a.active || (isAdmin() && S.view === "home");      // 工作台的通知已經寫了
  if (b.hidden) return;
  setText(b.firstElementChild, isAdmin() ? a.message : "這台xConsole還沒輸入金鑰或金鑰已到期：目前只能看，不能操作。請管理者輸入金鑰");
  b.lastElementChild.hidden = !isAdmin();
}

// 金鑰的狀態與輸入框（第一次進來的頁與「設定 › 金鑰與授權」共用）
function activationInto(c, a, done) {
  const facts = el("dl", "act-facts");
  const row = (k, v) => { facts.append(el("dt", null, k), el("dd", null, v)); };
  const ed = a.edition === "desktop" ? "個人版（桌面版）" : "伺服器版";
  row("這台是", ed);
  if (a.kind) {
    row("目前的金鑰", a.auto ? "30天試用（裝好自動開始，不必輸入金鑰）" : a.trial ? "30天試用" : "正式金鑰");
    if (a.to) row("發給", a.to);
    row("到期日", a.days_left < 0 ? `${a.expires}（已到期）` : `${a.expires}（還有${a.days_left}天）`);
    if (a.serial) row("序號", a.serial);
  } else row("目前的金鑰", "還沒輸入");
  row("主控台識別碼", a.console_id);
  c.appendChild(facts);
  const how = el("p", "small muted");
  if (a.auto && a.active) how.append("試用期間什麼都能用。");
  how.append("要正式金鑰請寫信到service@cloudinfo.com.tw，並附上上面的主控台識別碼；收到金鑰後貼在下面，按「套用金鑰」就好。");
  c.appendChild(how);
  const box = el("textarea", "act-key");
  box.placeholder = "把整段金鑰貼在這裡（XCK1.開頭）";
  box.spellcheck = false;
  box.autocomplete = "off";
  c.appendChild(box);
  const act = el("div", "slot-actions");
  const apply = el("button", "btn primary", "套用金鑰");
  const copyId = el("button", "btn", "複製主控台識別碼");
  copyId.onclick = () => copyText(a.console_id);
  act.append(apply, copyId);
  c.appendChild(act);
  apply.onclick = async () => {
    if (!box.value.trim()) { toast("請先貼上金鑰", "bad"); box.focus(); return; }
    apply.disabled = true;
    try {
      const st = await api("/api/activation", { method: "POST", body: { key: box.value } });
      S.me.activation = st;
      toast(`金鑰已套用，可以用到${st.expires}`, "ok");
      done(st);
    } catch (ex) { toast(ex.message, "bad"); } finally { apply.disabled = false; }
  };
}

function viewActivation() {
  shellBlank();
  const main = $("#main");
  main.textContent = "";
  const wrap = el("div", "wrap");
  main.appendChild(wrap);
  const a = S.me.activation;
  const c = card(a.auto ? "30天試用已到期" : a.kind ? "金鑰已到期" : "輸入金鑰",
    a.kind ? "輸入正式金鑰就能繼續操作" : "xConsole要輸入金鑰才能載入模型、對話與管理機器");
  c.appendChild(el("p", null, a.kind
    ? "到期之後畫面與資料都還在，只是不能操作。輸入金鑰，馬上就能繼續用。"
    : "把云碩給你的金鑰整段貼到下面，按「套用金鑰」就好。"));
  // 換頁後回到頁首：提醒列在頂部導覽下方，停在捲下去的位置會被蓋住
  activationInto(c, a, () => { scrollTo(0, 0); start(); });
  const skip = el("button", "btn", "先看看（只能看，不能操作）");
  skip.onclick = () => { S.actSkip = true; scrollTo(0, 0); start(); };
  c.querySelector(".slot-actions").appendChild(skip);
  wrap.appendChild(c);
}

function settingsLicense(wrap) {
  const c = card("金鑰與授權", "這台xConsole的使用金鑰：試用或正式、什麼時候到期");
  wrap.appendChild(c);
  activationInto(c, S.me.activation, () => { S.settingsTab = "license"; go("settings"); });
}

/* ---------------------------------------------------------------- 使用者自己的頁：第一次登入改密碼、API 金鑰、我的帳號 */

// 管理員給的是一次性密碼：第一次登入只能改密碼，其他頁都看不到（伺服器端也一樣擋）
function viewForcePassword() {
  shellBlank();
  const main = $("#main");
  main.textContent = "";
  const wrap = el("div", "wrap");
  main.appendChild(wrap);
  const intro = card(`歡迎，${S.me.display || S.me.user}`, "第一次登入請先換一組自己的密碼");
  intro.appendChild(el("p", "small muted", "管理員給你的是一次性密碼。換好之後會回到登入頁，用新密碼再登入一次。"));
  wrap.appendChild(intro);
  passwordCard(wrap, { ...S.me, username: S.me.user }, () => setTimeout(showLogin, 800));
}

function viewMyKeys() {
  const main = $("#main");
  main.textContent = "";
  const wrap = el("div", "wrap");
  main.appendChild(wrap);
  const list = [];
  (S.fleet.nodes || []).forEach((n) => (n.state?.slots || []).filter(isApiSlot).forEach((s) => list.push([n, s])));
  const how = card("在 IDE 裡用這台的模型", "GitHub Copilot、Continue、Cline 這類工具選「OpenAI 相容」，填網址、金鑰與模型名稱");
  const models = el("p", "small");
  how.appendChild(models);
  wrap.appendChild(how);
  const mediaC = mediaApiCard();
  wrap.append(gatewayCard(list, (d) => {
    models.textContent = d.models?.length ? `現在可以用的模型名稱：${d.models.join("、")}` : "現在沒有正在跑的模型，請找管理員。";
    mediaC.fill(d);
  }), mediaC);
}

function viewMyAccount() {
  const main = $("#main");
  main.textContent = "";
  const wrap = el("div", "wrap");
  main.appendChild(wrap);
  myAccountInto(wrap);
}

function myAccountInto(wrap) {
  const c = card(S.me.display || S.me.user, `帳號：${S.me.user}`);
  c.appendChild(el("p", "small muted", "你的對話紀錄、Agent 工作資料夾、畫圖與影片產出只有你自己看得到。管理員不會看你的對話內容。"));
  wrap.appendChild(c);
  passwordCard(wrap, { ...S.me, username: S.me.user });
  const mine = card("我的回報", "回報過的問題與處理進度");
  wrap.appendChild(mine);
  api("/api/issues/mine").then((r) => {
    if (!r.items.length) { mine.appendChild(el("p", "small muted", "還沒有回報過。按右上角的頭像，選「回報問題」就可以回報。")); return; }
    const t = el("table", "tbl");
    r.items.forEach((x) => {
      const tr = el("tr");
      const td = el("td");
      td.appendChild(el("div", null, `#${x.id}・${x.text}`));
      if (x.replies.length) td.appendChild(el("div", "small muted", `云碩回覆：${x.replies[x.replies.length - 1].text}`));
      tr.appendChild(td);
      tr.appendChild(el("td", "small nowrap", `${x.level}・${x.state}${x.checking ? "・查核中" : ""}`));
      tr.appendChild(el("td", "small nowrap muted", taipei(x.at)));
      t.appendChild(tr);
    });
    mine.appendChild(t);
  }).catch((ex) => mine.appendChild(el("p", "note bad", ex.message)));
}

/* ---------------------------------------------------------------- 使用者帳號（管理員）
   一間教室一次要開幾十個帳號：單筆新增或貼上名單批次匯入，系統產一次性密碼，第一次登入一定要改。
   使用者只能用對話、Agent、畫圖、影片與自己的 API 金鑰；管理員看不到他們的對話內容。 */
const ROLE_LABEL = { admin: "管理員", operator: "維運", viewer: "檢視", user: "使用者" };
const ROLE_OPTS = [["user", "使用者（對話、Agent、畫圖、影片、自己的 API 金鑰）"],
  ["viewer", "檢視（再加上看機器狀態與群組設定，不能操作）"],
  ["operator", "維運（再加上換模型、啟動停止、套用群組設定；不能加機器、改帳號）"], ["admin", "管理員（全部）"]];
// 匯入名單的角色欄：英文代號或中文都收，認不得的當使用者（最少權限）
const ROLE_IN = { admin: "admin", 管理員: "admin", operator: "operator", 維運: "operator", viewer: "viewer", 檢視: "viewer" };
const scopeText = (u, gl) => (u.role === "admin" || !(u.scope || []).length ? "全部"
  : u.scope.map((id) => (gl.find((g) => g.id === id) || {}).name || "（已刪除的群組）").join("、"));

async function settingsUsers(wrap) {
  const v = S.view;
  const c = card("使用者帳號", "老師與學生各一個帳號；使用者只能用對話、Agent、畫圖、影片與自己的API金鑰，維運與檢視可以限定只管哪些群組");
  wrap.appendChild(c);
  const body = el("div");
  c.appendChild(body);
  const reload = async () => {
    loading(body);
    let d;
    try {
      [d, S.userGroups] = await Promise.all([api("/api/users"), api("/api/groups").then((r) => r.groups)]);
    } catch (ex) { errNote(body, ex.message); return; }
    if (S.view !== v) return;
    body.textContent = "";
    const bar = el("div", "slot-actions");
    const add = el("button", "btn primary", "新增帳號");
    add.onclick = () => userForm(null, reload);
    const imp = el("button", "btn", "批次匯入");
    imp.onclick = () => userImport(reload);
    bar.append(add, imp);
    body.appendChild(bar);
    const sb = el("div", "scrollbox");
    const tb = el("table", "api-table");
    const hr = el("tr");
    ["帳號", "顯示名稱", "角色", "負責群組", "狀態", "上次登入", ""].forEach((h) => hr.appendChild(el("th", null, h)));
    const th = el("thead");
    th.appendChild(hr);
    tb.appendChild(th);
    const tbody = el("tbody");
    d.items.forEach((u) => {
      const tr = el("tr");
      const state = u.disabled ? "停用" : u.must_change ? "等他第一次登入改密碼" : "使用中";
      [u.username, u.display, ROLE_LABEL[u.role] || u.role, scopeText(u, S.userGroups), state,
        u.last_login ? new Date(u.last_login * 1000).toLocaleString(uiLocale(), { hour12: false }) : "還沒登入過"]
        .forEach((x, i) => tr.appendChild(el("td", i === 0 ? "mono" : null, x)));
      const act = el("td");
      const btn = (t, cls, fn) => { const b = el("button", "btn sm" + (cls ? " " + cls : ""), t); b.onclick = fn; act.appendChild(b); };
      btn("修改", "", () => userForm(u, reload));
      btn("重設密碼", "", () => modal({ title: `重設 ${u.display} 的密碼`, bodyNode: el("p", "small muted", "會產生一組新的一次性密碼，他現在的登入會被登出，下次登入要先改密碼。"),
        confirmText: "重設", onConfirm: async () => {
          try { const r = await api(`/api/users/${encodeURIComponent(u.username)}/reset`, { method: "POST", body: {} }); showOneTime([{ ...r.user, password: r.password }]); } catch (ex) { toast(ex.message, "bad"); }
          reload();
        } }));
      if (u.username !== d.me) {
        btn(u.disabled ? "啟用" : "停用", "", async () => {
          try { await api(`/api/users/${encodeURIComponent(u.username)}/update`, { method: "POST", body: { disabled: !u.disabled } }); toast(u.disabled ? "已啟用" : "已停用，他現在的登入已失效", "ok"); } catch (ex) { toast(ex.message, "bad"); }
          reload();
        });
        btn("刪除", "danger", () => {
          const dd = el("div");
          dd.appendChild(el("p", "note warn", `刪除 ${u.display}（${u.username}）會一起刪掉他的對話紀錄與附圖，撤銷他的 API 金鑰，不能復原。`));
          dd.appendChild(el("p", "small muted", "他的 Agent 工作資料夾不會刪，改歸你管理。只是暫時不讓他用的話，按「停用」就好。"));
          modal({ title: "刪除帳號", bodyNode: dd, confirmText: "刪除", danger: true, onConfirm: async () => {
            try { const r = await api(`/api/users/${encodeURIComponent(u.username)}/delete`, { method: "POST", body: {} }); toast(`已刪除，撤銷了 ${r.revoked_keys} 把金鑰`, "ok"); } catch (ex) { toast(ex.message, "bad"); }
            reload();
          } });
        });
      }
      tr.appendChild(act);
      tbody.appendChild(tr);
    });
    tb.appendChild(tbody);
    sb.appendChild(tb);
    body.appendChild(sb);
    body.appendChild(el("p", "small muted", `新密碼至少 ${d.pw_min} 碼。最後一位管理員不能被停用、降級或刪除；也不能停用或刪除自己。`));
  };
  reload();
}

function userForm(u, done, pre) {
  const v = pre || (u ? { display: u.display, role: u.role, scope: u.scope || [] } : { role: "user", scope: [] });
  const d = el("div", "form-row");
  const fld = (label, input, hint) => { const w = el("div"); w.appendChild(el("label", null, label)); w.appendChild(input); if (hint) w.appendChild(el("div", "assume", hint)); d.appendChild(w); return input; };
  let fUser = null;
  if (!u) {
    fUser = el("input");
    fUser.value = v.username || "";
    fUser.placeholder = "例：s1101、t0001@cloudinfo.com.tw";
    fld("帳號", fUser, "學號、員工編號或 email；建好之後不能改");
  }
  const fDisp = el("input");
  fDisp.value = v.display || "";
  fDisp.placeholder = "例：王小明";
  fld("顯示名稱", fDisp);
  const fRole = selectInput(ROLE_OPTS, v.role);
  fld("角色", fRole);
  // 負責群組：老師只管自己那間。都不勾＝不限群組；管理員一律看全部
  const sw = el("div", "grp-checks");
  const cbs = (S.userGroups || []).map((g) => {
    const lb = el("label");
    const cb = el("input");
    cb.type = "checkbox";
    cb.value = g.id;
    cb.checked = (v.scope || []).includes(g.id);
    lb.append(cb, document.createTextNode(` ${g.name}`));
    sw.appendChild(lb);
    return cb;
  });
  // 負責的群組被刪了：id 還留在範圍裡（他才會什麼都看不到）。照樣列出來並勾著，改別的欄位時不會被當成「都不勾＝全部」
  const gone = (v.scope || []).filter((id) => !(S.userGroups || []).some((g) => g.id === id));
  gone.forEach((id) => {
    const lb = el("label");
    const cb = el("input");
    cb.type = "checkbox";
    cb.value = id;
    cb.checked = true;
    lb.append(cb, el("span", null, "（已刪除的群組）"));
    sw.appendChild(lb);
    cbs.push(cb);
  });
  const scopeRow = fld("負責群組", sw, "只看得到、只管得到勾選的群組裡的機器；都不勾＝全部群組");
  const syncScope = () => { scopeRow.parentNode.hidden = fRole.value === "admin"; };
  fRole.addEventListener("change", syncScope);
  syncScope();
  [fUser, fDisp].filter(Boolean).forEach((i) => imeGuard(i, () => {}));
  modal({ title: u ? `修改 ${u.username}` : "新增帳號", bodyNode: d, hasInput: true, confirmText: u ? "儲存" : "新增", onConfirm: async () => {
    const body = { display: fDisp.value.trim(), role: fRole.value,
      scope: fRole.value === "admin" ? [] : cbs.filter((c) => c.checked).map((c) => c.value).sort() };
    try {
      if (u) {
        await api(`/api/users/${encodeURIComponent(u.username)}/update`, { method: "POST", body });
        const moved = u.role !== body.role || (u.scope || []).join() !== body.scope.join();
        toast(moved ? "已儲存；角色或負責群組改了，他要重新登入" : "已儲存", "ok");
      } else {
        const r = await api("/api/users/create", { method: "POST", body: { ...body, username: fUser.value.trim() } });
        showOneTime([{ ...r.user, password: r.password }]);
      }
      done();
    } catch (ex) { toast(ex.message, "bad"); userForm(u, done, { ...body, username: fUser?.value.trim() }); }
  } });
  (fUser || fDisp).focus();
}

// 貼上名單：一行一個，「帳號,顯示名稱,角色」（角色可省略＝使用者）。也可以直接選 CSV 檔
function userImport(done) {
  const d = el("div");
  d.appendChild(el("p", "small muted", "一行一個帳號，格式：帳號,顯示名稱,角色。角色填admin（管理員）、operator（維運）、viewer（檢視），不填或填user是使用者。負責群組匯入後再逐一設定。一次最多500個。"));
  const ta = el("textarea");
  ta.rows = 8;
  ta.placeholder = "s1101,王小明\ns1102,李小華\nt0001,陳老師,admin";
  d.appendChild(ta);
  const f = el("input");
  f.type = "file";
  f.accept = ".csv,text/csv,text/plain";
  f.onchange = async (e) => { const picked = e.currentTarget.files[0]; if (picked) ta.value = (await picked.text()).replace(/^\ufeff/, ""); };
  d.appendChild(f);
  modal({ title: "批次匯入帳號", bodyNode: d, hasInput: true, confirmText: "匯入", onConfirm: async () => {
    const rows = ta.value.split(/\r?\n/).map((l) => l.trim()).filter((l) => l && !/^帳號|^username/i.test(l)).map((l) => {
      const [username, display, role] = l.split(/[,\t]/).map((x) => (x || "").trim());
      return { username, display, role: ROLE_IN[role] || "user" };
    });
    if (!rows.length) { toast("沒有讀到任何一行", "bad"); return; }
    try {
      const r = await api("/api/users/import", { method: "POST", body: { rows } });
      if (r.created.length) showOneTime(r.created, r.errors);
      else toast(`沒有建立任何帳號：${(r.errors[0] || {}).error || ""}`, "bad");
      done();
    } catch (ex) { toast(ex.message, "bad"); }
  } });
}

// 一次性密碼只顯示這一次：可以下載成 CSV 發給學生，主控台自己不留
function showOneTime(rows, errors) {
  const d = el("div");
  d.appendChild(el("p", "note warn", "這些一次性密碼只顯示這一次，主控台不會再顯示。請現在下載或抄下來交給本人；他第一次登入要先改密碼。"));
  const sb = el("div", "scrollbox");
  const tb = el("table");
  const tbody = el("tbody");
  rows.forEach((r) => {
    const tr = el("tr");
    [r.username, r.display, r.password].forEach((x, i) => tr.appendChild(el("td", i === 2 ? "mono" : null, x)));
    tbody.appendChild(tr);
  });
  tb.appendChild(tbody);
  sb.appendChild(tb);
  d.appendChild(sb);
  if (errors?.length) {
    d.appendChild(el("p", "note bad", `有 ${errors.length} 行沒建立：` + errors.slice(0, 5).map((e) => `第 ${e.row} 行 ${e.username}：${e.error}`).join("；")));
  }
  const dl = el("button", "btn sm primary", "下載成 CSV");
  // 逗號、引號要加引號包起來；= + - @ 開頭的前面補 '，免得試算表把名字當公式執行
  const cell = (v) => {
    let t = String(v ?? "");
    if (/^[=+\-@\t\r]/.test(t)) t = "'" + t;
    return /[",\r\n]/.test(t) ? `"${t.replace(/"/g, '""')}"` : t;
  };
  dl.onclick = () => download(`xconsole-帳號-${new Date().toISOString().slice(0, 10)}.csv`,
    "\ufeff帳號,顯示名稱,一次性密碼\r\n" + rows.map((r) => [r.username, r.display, r.password].map(cell).join(",")).join("\r\n") + "\r\n", "text/csv");
  const a = el("div", "slot-actions");
  a.appendChild(dl);
  d.appendChild(a);
  d.appendChild(el("p", "small muted", "這個檔案裡有密碼：發完就刪掉，不要寄到群組或放在共用雲端。"));
  modal({ title: rows.length > 1 ? `建立了 ${rows.length} 個帳號` : "一次性密碼", bodyNode: d });
}

/* ---------------------------------------------------------------- 5 品牌與外觀 */

function settingsBrand(wrap) {
  const b = S.brand || { org: "", product: "", logo: null, custom: false };

  const c = card("品牌與外觀", "賣給客戶時換成客戶的名稱與 Logo；頁尾固定顯示 Powered by xCloudinfo 云碩科技");
  const pv = el("div", "brand-preview");
  const pvImg = el("img");
  const pvMark = el("span", "brand-mark");
  const pvName = el("span");
  pv.append(pvMark, pvImg, pvName);
  const showPreview = (org, product, logo) => {
    pvName.textContent = product || "（系統名稱）";
    pvMark.textContent = [...(org || "x")][0];
    pvImg.hidden = !logo;
    pvMark.hidden = !!logo;
    if (logo && pvImg.getAttribute("src") !== logo.url) { pvImg.src = logo.url; pvImg.alt = org; }
  };
  c.appendChild(el("p", "small muted", "預覽（頁首會長這樣）"));
  c.appendChild(pv);

  const fr = el("div", "form-row");
  const mk = (label, value, hint) => {
    const d = el("div");
    d.appendChild(el("label", null, label));
    const i = Object.assign(el("input"), { type: "text", maxLength: 40, value });
    d.appendChild(i);
    if (hint) d.appendChild(el("p", "small muted", hint));
    fr.appendChild(d);
    return i;
  };
  const org = mk("單位名稱", b.custom ? b.org : "", "例：中原大學。用在 Logo 的替代文字、分頁標題與登入頁");
  const product = mk("系統名稱", b.custom ? b.product : "", "例：AI 模型主控台。顯示在頁首與登入頁大標");
  c.appendChild(fr);
  const live = () => showPreview(org.value.trim(), product.value.trim(), S.brand && S.brand.logo);
  org.addEventListener("input", live);
  product.addEventListener("input", live);
  live();

  const save = async () => {
    try {
      const r = await api("/api/branding", { method: "POST", body: { org: org.value.trim(), product: product.value.trim() } });
      applyBranding(r.branding);
      live();
      toast("已套用，所有頁面與登入頁都換成新的名稱", "ok");
    } catch (ex) { toast(ex.message, "bad"); }
  };
  [org, product].forEach((x) => imeGuard(x, save));
  const sr = el("div", "slot-actions");
  const sb = el("button", "btn sm primary", "儲存名稱");
  sb.onclick = save;
  sr.appendChild(sb);
  c.appendChild(sr);
  wrap.appendChild(c);

  const lc = card("Logo", "PNG、JPEG、WebP，1 MB 以內；不收 SVG");
  const now = el("div", "small muted");
  const paint = () => {
    now.textContent = S.brand && S.brand.logo
      ? `目前使用 ${S.brand.logo.width}×${S.brand.logo.height} 像素的 Logo`
      : "還沒有上傳 Logo，頁首用單位名稱的第一個字代替";
    rm.hidden = !(S.brand && S.brand.logo);
  };
  const file = Object.assign(el("input"), { type: "file", accept: "image/png,image/jpeg,image/webp" });
  file.hidden = true;
  const pick = el("button", "btn sm primary", "選擇圖檔上傳");
  pick.onclick = () => file.click();
  const rm = el("button", "btn sm", "移除 Logo");
  file.onchange = async (e) => {
    const input = e.currentTarget;
    const f = input.files && input.files[0];
    input.value = "";
    if (!f) return;
    if (f.size > 1024 * 1024) { toast("Logo 要在 1 MB 以內", "bad"); return; }
    try {
      const r = await api("/api/branding/logo", { method: "POST", body: { data: await readB64(f) } });
      applyBranding(r.branding); live(); paint();
      toast("Logo 已更換", "ok");
    } catch (ex) { toast(ex.message, "bad"); }
  };
  rm.onclick = async () => {
    try {
      const r = await api("/api/branding/logo", { method: "POST", body: { remove: true } });
      applyBranding(r.branding); live(); paint();
      toast("已移除 Logo", "ok");
    } catch (ex) { toast(ex.message, "bad"); }
  };
  lc.appendChild(now);
  const lr = el("div", "slot-actions");
  lr.append(pick, rm, file);
  lc.appendChild(lr);
  lc.appendChild(el("p", "small muted", "建議用橫式、透明背景、高度 64 像素以上的圖。Logo 一律放在白底上顯示，深色模式也看得清楚。瀏覽器分頁的小圖示用單位名稱第一個字產生。"));
  paint();
  wrap.appendChild(lc);
}

function render() {
  if (!S.fleet) return;
  S.live = null;                 // 換頁就清掉上一頁的局部更新
  if (!S.quiet) $("#main").dataset.page = "";   // 定時的安靜重畫也算原地重畫
  renderNav();
  const v = S.view;
  if (v === "home" || v === "overview") viewHome();
  else if (v.startsWith("group:")) viewGroup();
  else if (v === "mhome") viewModelHome();
  else if (v === "models") viewLib();
  else if (v === "run") viewRun();
  else if (v === "monitor") viewMonitor();
  else if (v.startsWith("node:")) viewNode();
  else if (v === "apis") viewApis();
  else if (v.startsWith("api:")) viewApi();
  else if (v === "chat") viewChat();
  else if (v === "kb") viewKb();
  else if (v === "agent") viewAgent();
  else if (v === "team") viewTeam();
  else if (v === "skills") viewSkills();
  else if (v === "schedule") viewSchedule();
  else if (v === "away") viewAway();
  else if (v === "image") viewCreate("image");
  else if (v === "video") viewCreate("video");
  else if (v === "voice") viewVoice();
  else if (v === "settings") viewSettings();
  else if (v === "mykeys") viewMyKeys();
  else if (v === "account") viewMyAccount();
  else viewHome();
}


/* ================================================================ 機器的納管與設定：全部在網頁上做完
   加一台機器（一次性安裝指令）→ 這台的設定（記憶體架構、底線、存放區、llama-server）→ 新增欄位 → 放入模型。
   以前這些都要工程師跑部署腳本或手改 registry.json／fleet.json，管理者看得到機器卻不知道它怎麼來的。 */

const MEM_LABEL = {
  unified_split: "統一記憶體・切兩塊（AMD AI 395 這類）",
  unified_single: "統一記憶體・單一池（DGX Spark、Jetson）",
  discrete: "獨立顯示記憶體（一般 GPU 伺服器）",
};

function fieldBox(label, input, hint) {
  const d = el("div");
  d.appendChild(el("label", "field", label));
  d.appendChild(input);
  if (hint) d.appendChild(el("div", "assume", hint));
  return d;
}
function textInput(v, ph) { const i = el("input"); i.type = "text"; i.value = v ?? ""; if (ph) i.placeholder = ph; return i; }
function numInput(v, ph) { const i = el("input"); i.type = "number"; i.step = "any"; i.min = "0"; i.value = v ?? ""; if (ph) i.placeholder = ph; return i; }
function selectInput(opts, v) {
  const s = el("select");
  opts.forEach(([val, t]) => { const o = el("option", null, t); o.value = val; s.appendChild(o); });
  if (v !== undefined && opts.some(([val]) => val === v)) s.value = v;
  return s;
}
function groupInput(v) {
  const i = textInput(v, "例：NVIDIA 伺服器");
  const id = "grp-" + Math.random().toString(36).slice(2, 8);
  const dl = el("datalist");
  dl.id = id;
  [...new Set((S.fleet?.nodes || []).map((n) => n.group).filter(Boolean))].forEach((g) => { const o = el("option"); o.value = g; dl.appendChild(o); });
  i.setAttribute("list", id);
  return [i, dl];
}
// 送出失敗時彈窗留著、錯誤顯示在窗內（modal() 的確定鈕會先關窗，填了半天的表單會蒸發）
function formButton(ov, text, cls, fn) {
  const b = el("button", "btn " + cls, text);
  b.onclick = async () => { b.disabled = true; try { await fn(); } finally { b.disabled = false; } };
  ov.querySelector(".actions").appendChild(b);
  return b;
}
function errNote(box, msg) {
  box.textContent = "";
  if (msg) box.appendChild(el("p", "note bad", msg));
}

async function machineInfo(nid, fresh) {
  S.minfo = S.minfo || {};
  if (!fresh && S.minfo[nid]) return S.minfo[nid];
  S.minfo[nid] = await api(`/api/node/${nid}/machine`);
  return S.minfo[nid];
}

// Windows工作站執行環境（內附Python與相依、Visual C++執行階段）：主控台備妥之後，「加一台機器」的Windows腳本從主控台拿，
// 那台不必先裝Python、不必連pypi.org。來源：依主控台版本從GitHub下載（核對sha256），或在這裡上傳（主控台不能連外時）
function winrtBox(rt) {
  const box = el("div");
  const line = el("p", "note");
  const acts = el("div", "slot-actions");
  const err = el("p", "small");
  box.append(line, acts, err);
  let timer = null;
  const draw = (s) => {
    const job = s.job || {};
    line.className = "note" + (s.ready ? "" : " warn");
    line.textContent = s.ready ? `Windows執行環境已備妥（${s.version}，${fmt((s.size || 0) / 1048576, 0)} MB）：那台不必先裝Python，也不必連pypi.org`
      : job.state === "downloading" ? `正在從GitHub下載Windows執行環境…${job.got ? fmt(job.got / 1048576, 0) + " MB" : ""}`
        : "主控台還沒備妥Windows執行環境：那台要先有Python 3.9以上並能連pypi.org。按「從GitHub下載」，或把正式版附的xconsole-runtime-<版本>-win-x64.zip上傳到這裡"
          + (job.state === "failed" ? `（上次下載失敗：${job.error}）` : "");
    acts.hidden = !!s.ready || job.state === "downloading";
  };
  const poll = async () => {
    clearTimeout(timer);
    if (!box.isConnected) return;
    let s;
    try { s = await api("/api/winrt"); } catch (_) { return; }
    draw(s);
    if (s.job?.state === "downloading") timer = setTimeout(poll, 2000);
  };
  const dl = el("button", "btn sm", "從GitHub下載");
  dl.onclick = async () => {
    errNote(err, "");
    try { await api("/api/winrt/fetch", { method: "POST", body: {} }); } catch (ex) { errNote(err, ex.message); }
    poll();
  };
  const fFile = el("input");
  fFile.type = "file";
  fFile.accept = ".zip,application/zip";
  const ub = el("button", "btn sm", "上傳執行環境包");
  ub.onclick = async () => {
    const f = fFile.files[0];
    if (!f) { errNote(err, "先選xconsole-runtime-<版本>-win-x64.zip"); return; }
    ub.disabled = true;
    try {
      const res = await fetch("/api/winrt/upload", { method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/octet-stream", "X-XConsole-Upload": "1" }, body: f });
      const j = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(j.error || `伺服器回 ${res.status}`);
      errNote(err, "");
    } catch (ex) { errNote(err, ex.message); }
    ub.disabled = false;
    poll();
  };
  acts.append(dl, fFile, ub);
  draw(rt || {});
  if (rt?.job?.state === "downloading") timer = setTimeout(poll, 2000);
  return box;
}

function openAddMachine(group) {
  const body = el("div");
  body.appendChild(el("p", "small muted",
    "主控台會產生一行安裝指令。到要加入的機器上貼上執行，它會裝好節點代理、自動出現在這裡。一間教室可以共用同一行指令：設好可用次數與名稱樣板，每台貼上同一行就好。"));
  const form = el("div", "form-row");
  const fName = textInput("", "選填，例：A{01..20}；不填就用各台的主機名稱");
  const [fGroup, dl] = groupInput(group || "");
  const fHost = textInput(location.host);
  const fUses = numInput(1);
  fUses.step = "1"; fUses.min = "1"; fUses.max = "1000";
  const fMin = numInput(30);
  fMin.step = "1"; fMin.min = "5"; fMin.max = "10080";
  const fCidr = textInput("", "選填，例：198.51.100.0/24");
  const fReplace = selectInput([["", "不是，這是新的一台"], ...(S.fleet?.nodes || []).map((x) => [x.id, `${x.name}（${x.host}）`])], "");
  const replaceBox = fieldBox("這是哪一台重新安裝？", fReplace, "代理重裝或換了 IP 時選它，加入後會更新那一筆，名稱與群組不變；新機器不用選");
  fUses.oninput = (e) => { replaceBox.hidden = Number(e.target.value) > 1; if (replaceBox.hidden) fReplace.value = ""; };
  form.append(fieldBox("名稱", fName, "多台時用樣板：A{01..20} 依加入順序給 A01、A02…"), fieldBox("群組", fGroup),
    fieldBox("可用次數", fUses, "這行指令最多能加入幾台"), fieldBox("有效時間（分鐘）", fMin, "5 分鐘到 7 天（10080 分鐘）"),
    fieldBox("只收這些網段", fCidr, "選填；填了之後，網段以外的機器拿到指令也加入不了"),
    fieldBox("主控台位址", fHost, "要加入的那台機器連得到的位址（IP:埠）"), replaceBox);
  body.append(form, dl);
  const out = el("div");
  body.appendChild(out);
  const ov = modal({ title: "加一台機器", bodyNode: body, hasInput: true });
  ov.querySelector(".modal").classList.add("wide");
  let run = 0;
  const gen = formButton(ov, "產生安裝指令", "primary", async () => {
    let r;
    try {
      r = await api("/api/nodes/join-code", { method: "POST", body: { name: fName.value.trim(), group: fGroup.value.trim(), console: fHost.value.trim(), replace: fReplace.value,
        uses: Math.round(Number(fUses.value) || 1), minutes: Math.round(Number(fMin.value) || 30), cidrs: fCidr.value.trim() } });
    } catch (ex) { errNote(out, ex.message); return; }
    const me = ++run;                       // 重新產生時，舊指令的等待就不再更新畫面
    gen.textContent = "重新產生";
    out.textContent = "";
    // 依那台的作業系統給指令：Linux 與 macOS 同一行 curl；Windows 是 PowerShell
    const osBar = el("div", "tabbar");
    const osBox = el("div");
    const showOs = (k) => {
      S.joinOs = k;
      osBar.querySelectorAll("button").forEach((b) => b.setAttribute("aria-current", String(b.dataset.k === k)));
      osBox.textContent = "";
      const need = el("ul", "small muted need-list");
      if (k === "win") {
        osBox.appendChild(el("h4", "pick-h", "在那台開「Windows PowerShell」，貼上執行（建議按右鍵「以系統管理員身分執行」）"));
        osBox.appendChild(copyRow("安裝指令", r.command_windows));
        const det = el("details", "small");
        det.appendChild(el("summary", null, "這行指令實際做什麼（解碼後的原文）"));
        det.appendChild(el("pre", "log", r.command_windows_text));
        osBox.appendChild(det);
        osBox.appendChild(winrtBox(r.winrt));
        ["以系統管理員身分執行：裝成開機自動啟動（不必有人登入），並在防火牆開 9401（主控台連代理）與 8090～8289（模型 API）；"
          + "一般身分執行：只在這個帳號登入後才跑，防火牆要另外請管理員開",
        r.winrt?.ready ? "那台不必先裝Python，也不必連pypi.org：腳本從主控台下載內附Python的執行環境，核對sha256後才解開"
          : "主控台還沒備妥Windows執行環境時，那台要有Python 3.9以上並能連pypi.org（沒有的話會問要不要用winget安裝）；上面備妥之後再貼指令就不必",
        "llama.cpp 不用自己編：加入後在「這台的設定」按一鍵安裝，會依顯示卡下載官方預編譯版（NVIDIA 用 CUDA、AMD／Intel 用 Vulkan）",
        "下載時只接受主控台這一張憑證（比對整張憑證的 SHA-256），不是關掉驗證"].forEach((t) => need.appendChild(el("li", null, t)));
      } else if (k === "silent") {
        // 大量部署：安裝包先派送到每台，加入碼放回應檔，指令裡只有主控台位址與憑證指紋
        osBox.appendChild(el("h4", "pick-h", "用 Intune、SCCM、Jamf、Ansible 或映像派送，不必到每台貼指令"));
        const steps = el("ol", "small need-list");
        ["把 xConsole 安裝包派送到每台並解開（裡面有 install 資料夾）",
          "把下面的加入碼寫進回應檔，只有系統管理員碰得到：Windows 擁有者是 Administrators、權限只給 SYSTEM 與 Administrators；Linux 與 macOS 擁有者 root、權限 600",
          "用系統管理員（Windows 可用 SYSTEM）或 root 在安裝包資料夾裡執行下面的指令；安裝程式讀完回應檔就刪掉"].forEach((t) => steps.appendChild(el("li", null, t)));
        osBox.appendChild(steps);
        osBox.appendChild(copyRow("加入碼（寫進回應檔）", r.silent.code));
        osBox.appendChild(copyRow("Windows 指令", r.silent.windows));
        osBox.appendChild(copyRow("Windows 回應檔權限（PowerShell）", "icacls C:\\Windows\\Temp\\xconsole-join.txt /setowner *S-1-5-32-544; icacls C:\\Windows\\Temp\\xconsole-join.txt /inheritance:r /grant:r *S-1-5-18:F *S-1-5-32-544:F"));
        osBox.appendChild(copyRow("Linux／macOS 指令", r.silent.unix));
        ["加入碼不放在指令列也不放環境變數：會留在行程清單與派送紀錄。安裝程式看到 -JoinCode 參數一律拒絕；也可以用標準輸入給（回應檔寫成 -）",
          "裝成開機自動啟動，沒有人登入也會跑：Windows 是 SYSTEM 排程；Linux 建專用帳號 xconsole；macOS 建隱藏帳號 _xconsole、裝成 LaunchDaemon",
          "Windows 可以加 -DataDrive D: 把程式、資料與模型放到 D 槽；Linux 與 macOS 用 --data-dir",
          "指令裡的指紋是主控台目前憑證的 SHA-256，安裝程式只接受這一張；主控台換成正式憑證後指紋會變，請重新抄，或拿掉指紋改用一般驗證",
          "macOS 的背景服務用不到 Metal 時，模型改用 CPU 跑，機器頁的記憶體區會標出來"].forEach((t) => need.appendChild(el("li", null, t)));
      } else {
        osBox.appendChild(el("h4", "pick-h", "到那台機器上，用一般帳號（不要用 root）開終端機貼上執行"));
        osBox.appendChild(copyRow("安裝指令", r.command));
        ["Ubuntu：要有 python3、curl、openssl（預設都有）；會建立 systemd 使用者服務並設成開機自啟",
          "macOS（Apple Silicon）：只要有 python3（沒有的話先執行 xcode-select --install）；會建立 launchd 服務，登入後自動啟動。"
            + "第一次會問是否允許 python3 接受傳入連線，請按允許",
          `那台要連得到 ${fHost.value.trim()}；主控台要連得到那台的 9401 埠，有防火牆要先開`,
          "最後把代理的憑證與權杖送回主控台；下載時釘住主控台憑證的公鑰，不是關掉驗證"].forEach((t) => need.appendChild(el("li", null, t)));
      }
      osBox.appendChild(need);
    };
    [["unix", "Linux／macOS"], ["win", "Windows"], ["silent", "大量部署"]].forEach(([k, label]) => {
      const b = el("button", null, label);
      b.dataset.k = k;
      b.onclick = () => showOs(k);
      osBar.appendChild(b);
    });
    out.append(osBar, osBox);
    showOs(S.joinOs || "unix");
    const until = new Date(r.expires_at * 1000).toLocaleString(uiLocale(), { hour12: false, timeZone: "Asia/Taipei" });
    out.appendChild(el("p", "small muted", r.uses > 1
      ? `這行指令可以加入 ${r.uses} 台，${until}（台北時間）前有效。${r.names.length ? `名稱依加入順序：${r.names[0]}～${r.names[r.names.length - 1]}。` : ""}指令只顯示這一次，關掉視窗後請到「設定／群組」的加入碼清單查進度或作廢。`
      : `這行指令只能加入 1 台，${until}（台北時間）前有效。指令只顯示這一次。`));
    const st = el("p", "note", "等待那台執行…（這個視窗開著會自動更新）");
    out.appendChild(st);
    let seen = 0;
    const poll = async () => {
      if (!ov.isConnected || me !== run) return;
      let j;
      try { j = await api(`/api/nodes/join-code/${r.id}`); } catch (_) { setTimeout(poll, 3000); return; }
      if (!ov.isConnected || me !== run) return;
      if (j.uses > 1 && j.state === "waiting") {
        st.className = j.error ? "note bad" : "note";
        st.textContent = `已加入 ${j.used}／${j.uses} 台${j.nodes.length ? "：" + j.nodes.map((x) => x.name).join("、") : ""}` + (j.error ? `。最近一次失敗：${j.error}` : "。其他台貼上同一行就好（這個視窗開著會自動更新）");
        if (j.used > seen) { seen = j.used; refresh(); }   // 有新的一台加入才重抓清單，不每 3 秒重畫
        setTimeout(poll, 3000);
        return;
      }
      if (j.state === "joined" && j.uses > 1) {
        st.className = "note ok";
        st.textContent = `${j.uses} 台都加入了：${j.nodes.map((x) => x.name).join("、")}`;
        await refresh();
        gen.remove();
        return;
      }
      if (j.state === "revoked") { st.className = "note bad"; st.textContent = "這個加入碼已作廢"; return; }
      if (j.state === "joined") {
        st.className = "note ok";
        st.textContent = "已加入。" + (j.linger === false ? "提醒：那台還沒開 linger，帳號登出後代理會停，請照安裝畫面最後一行處理。" : "");
        await refresh();
        const next = el("button", "btn primary", "到這台設定記憶體與欄位");
        next.onclick = () => { ov.remove(); go("node:" + j.node_id); openMachineSettings(j.node_id); };
        ov.querySelector(".actions").appendChild(next);
        gen.remove();
        return;
      }
      if (j.state === "expired") { st.className = "note bad"; st.textContent = "加入碼過期了，請按「重新產生」"; return; }
      st.className = j.error ? "note bad" : "note";
      st.textContent = j.error ? `那台執行了，但還沒加入成功：${j.error}` : "等待那台執行…（這個視窗開著會自動更新）";
      setTimeout(poll, 3000);
    };
    setTimeout(poll, 3000);
  });
  [fName, fGroup, fHost, fCidr].forEach((i) => imeGuard(i, () => gen.click()));
}

const JOIN_STATE = { waiting: "可用", joined: "已用完", expired: "已過期", revoked: "已作廢" };

async function joinCodesCard() {
  const c = card("加入碼", "看每個加入碼加入了哪些機器；還沒用完的可以作廢");
  const add = el("div", "slot-actions");
  const nb = el("button", "btn sm primary", "產生加入碼");
  nb.onclick = () => openAddMachine();
  add.appendChild(nb);
  c.appendChild(add);
  let d;
  try { d = await api("/api/nodes/join-codes"); } catch (ex) { c.appendChild(el("p", "note warn", ex.message)); return c; }
  if (!d.codes.length) { c.appendChild(el("p", "small muted", "還沒有加入碼。產生後指令只顯示一次，這裡只看得到進度，看不到碼本身。")); return c; }
  const tbl = el("table", "api-table");
  const hr = el("tr");
  ["產生時間（台北時間）", "群組", "名稱", "已用", "到期（台北時間）", "狀態", "加入的機器", ""].forEach((h) => hr.appendChild(el("th", null, h)));
  tbl.appendChild(hr);
  const t = (x) => new Date(x * 1000).toLocaleString(uiLocale(), { hour12: false, timeZone: "Asia/Taipei" });
  d.codes.forEach((j) => {
    const tr = el("tr");
    tr.appendChild(el("td", "nowrap", t(j.created)));
    tr.appendChild(el("td", null, j.group || "未分類"));
    tr.appendChild(el("td", "mono", j.template || j.name || "主機名稱"));
    tr.appendChild(el("td", "nowrap", `${j.used}／${j.uses}`));
    tr.appendChild(el("td", "nowrap", t(j.expires_at)));
    const sc = el("td", "nowrap", JOIN_STATE[j.state] || j.state);
    if (j.cidrs.length) sc.appendChild(el("div", "small muted", "限 " + j.cidrs.join("、")));
    if (j.error && j.state === "waiting") sc.appendChild(el("div", "small bad-t", j.error));
    tr.appendChild(sc);
    tr.appendChild(el("td", "small", j.nodes.map((x) => x.name).join("、") || "—"));
    const td = el("td", "nowrap");
    if (j.state === "waiting") {
      const rb = el("button", "btn sm", "作廢");
      rb.onclick = () => modal({
        title: "作廢加入碼", hasInput: false, danger: true, confirmText: "作廢",
        bodyNode: el("p", "small muted", `作廢後，還沒執行這行指令的機器就加入不了；已加入的 ${j.used} 台不受影響。`),
        onConfirm: async () => {
          try { await api(`/api/nodes/join-code/${j.id}/revoke`, { method: "POST" }); toast("已作廢", "ok"); } catch (ex) { toast(ex.message, "bad"); }
          render();
        },
      });
      td.appendChild(rb);
    }
    tr.appendChild(td);
    tbl.appendChild(tr);
  });
  const tw = el("div", "md-table-wrap");
  tw.appendChild(tbl);
  c.appendChild(tw);
  return c;
}

async function openMachineSettings(nid) {
  const n = S.fleet.nodes.find((x) => x.id === nid);
  if (!n) return;
  const body = el("div");
  loading(body);
  const ov = modal({ title: `${n.name} 的設定`, bodyNode: body, hasInput: true });
  ov.querySelector(".modal").classList.add("wide");
  let rec, info = null, infoErr = "";
  try { rec = (await api("/api/nodes")).nodes.find((x) => x.id === nid); } catch (ex) { errNote(body, ex.message); return; }
  if (n.online) { try { info = await machineInfo(nid, true); } catch (ex) { infoErr = ex.message; } }
  body.textContent = "";

  // 桌面版（一般人單機用）：位址、埠、代理憑證是管理一群機器才會動的，收起來（值照樣送回，不影響儲存）
  const basic = el("div");
  basic.hidden = !!S.appWindow;
  body.appendChild(basic);
  basic.appendChild(el("h4", "pick-h", "基本"));
  const f1 = el("div", "form-row");
  const fName = textInput(rec.name);
  const [fGroup, dl] = groupInput(rec.group);
  const fHost = textInput(rec.host);
  const fPort = numInput(rec.agent_port || 9401);
  f1.append(fieldBox("名稱", fName), fieldBox("群組", fGroup), fieldBox("位址", fHost, "主控台連這台代理用的 IP 或主機名稱；改了會先實際連一次，連不上就不改"),
    fieldBox("代理的埠", fPort));
  basic.append(f1, dl);
  const tr = el("div", "slot-actions");
  tr.appendChild(el("span", "small muted", rec.trusted ? `信任的代理憑證：${(rec.trust_fingerprint || "").slice(0, 23)}…` : "還沒信任這台的代理憑證"));
  tr.appendChild(el("span", "spacer"));
  const tb = el("button", "btn sm", "匯入新憑證（代理重裝後用）");
  tb.onclick = () => importTrust(rec);
  tr.appendChild(tb);
  basic.appendChild(tr);
  if (n.online && n.state?.identity) basic.appendChild(identityBox(n.state.identity));

  let fMM, fRam, fVram, fBw, fRbw, fRoot, fRootC, fLlama, fLlamaC, fSd, fSdC, fStrata, fNote, fAgent, fGpuMode, fGpuName, fGpuVendor, fGpuVram, fHfMirror, fGhProxy, fDesk;
  if (!info) {
    body.appendChild(el("p", "note warn", `這台現在連不上，只能改上面的基本資料；記憶體與模型存放等連上之後再設定。${infoErr}`));
  } else {
    const st = info.settings;
    body.appendChild(el("h4", "pick-h", "記憶體"));
    const f2 = el("div", "form-row");
    fMM = selectInput(Object.entries(MEM_LABEL), st.memory_model);
    fRam = numInput(st.ram_floor_gib);
    fVram = numInput(st.vram_floor_gib);
    const ph = () => {
      const d = info.defaults[fMM.value] || {};
      fRam.placeholder = `預設 ${d.ram ?? "—"}`;
      fVram.placeholder = `預設 ${d.vram ?? "—"}`;
    };
    fMM.onchange = ph;
    ph();
    const det = info.detect;
    f2.append(fieldBox("記憶體架構", fMM, `偵測建議：${MEM_LABEL[det.memory_model]}。${det.why}`),
      fieldBox("系統記憶體底線（GiB）", fRam, "載入後系統記憶體至少要剩這麼多；空白＝預設"),
      fieldBox("顯示記憶體底線（GiB）", fVram, "多張卡時照卡的大小分到每張；空白＝預設"));
    body.appendChild(f2);
    if (st.memory_model !== det.memory_model) {
      const b = el("button", "btn sm", "改成偵測建議");
      b.onclick = () => { fMM.value = det.memory_model; ph(); };
      body.appendChild(b);
    }
    body.appendChild(el("p", "small muted",
      `這台：${det.gpus.length ? det.gpus.map((g) => `卡 ${g.id} ${g.name || ""}${g.vram_gib ? " " + g.vram_gib + " GiB" : ""}`).join("、") : info.chip?.cpu_preferred?.name || "沒有偵測到 GPU"}；系統記憶體 ${det.ram_gib} GiB`));
    // 手動指定顯示卡：偵測不到（例：Windows 的內顯被當成沒有）或顯存讀錯時用
    const ovr = st.gpu_override;
    const fg = el("div", "form-row");
    fGpuMode = selectInput([["auto", "自動偵測（建議）"], ["cpu", "不用 GPU，只用 CPU"],
      ...(info.chip?.cpu_preferred ? [] : [["manual", "手動指定一張卡"]])],
      ovr === "cpu" ? "cpu" : ovr && !info.chip?.cpu_preferred ? "manual" : "auto");
    fGpuName = textInput(ovr?.name || "", "例：AMD Radeon 880M");
    fGpuName.maxLength = 80;
    fGpuVendor = selectInput([["amd", "AMD"], ["intel", "Intel"], ["nvidia", "NVIDIA"], ["apple", "Apple"]], ovr?.vendor || "amd");
    fGpuVram = numInput(ovr?.vram_gib ?? "", "GiB");
    fGpuVram.min = "0.5";
    const seen = det.displays || [];
    const fSeen = selectInput([["", "自己填"], ...seen.map((d, i) => [String(i), `${d.name}${d.vram_gib ? `（${fmt(d.vram_gib, 0)} GiB）` : ""}`])], "");
    fSeen.onchange = (e) => {
      const d = seen[Number(e.target.value)];
      if (!e.target.value || !d) return;
      fGpuName.value = d.name;
      fGpuVendor.value = d.vendor || "amd";
      if (d.vram_gib) fGpuVram.value = d.vram_gib;
    };
    const manualBoxes = [...(seen.length ? [fieldBox("這台看到的顯示卡", fSeen, "選一張，下面三格會自動填好")] : []), fieldBox("顯示卡名稱", fGpuName), fieldBox("廠牌", fGpuVendor, "決定裝哪一版推理引擎（AMD／Intel 走 Vulkan）"),
      fieldBox("顯存（GiB）", fGpuVram, "內顯填專用記憶體；Windows 的內顯另外會借用一半系統記憶體，不必加進來")];
    const syncGpu = () => manualBoxes.forEach((b) => { b.hidden = fGpuMode.value !== "manual"; });
    fGpuMode.onchange = syncGpu;
    fg.append(fieldBox("顯示卡", fGpuMode, "偵測錯了才改。改了之後推薦、記憶體試算與推理引擎版本都照這裡算"), ...manualBoxes);
    syncGpu();
    body.appendChild(fg);

    // 推薦清單估速度用：每產生一個 token 都要把權重從記憶體讀一遍，速度上限看頻寬
    const ch = info.chip || {};
    const f2b = el("div", "form-row");
    fBw = numInput(st.bandwidth_gbs, ch.bandwidth_spec_gbs ? `規格書 ${ch.bandwidth_spec_gbs}` : "認不出晶片，請填");
    fRbw = numInput(st.ram_bandwidth_gbs, "沒填時假設 50");
    f2b.append(fieldBox("記憶體頻寬（GB/s）", fBw,
      `${ch.gpu ? "偵測到：" + ch.gpu + "。" : ""}推薦模型的預估速度照這個算；空白＝用規格書標稱值`),
    fieldBox("系統記憶體頻寬（GB/s）", fRbw, "只有獨立顯示卡機會用到：放不下的 MoE 專家搬到系統記憶體時，那部分照這個算"));
    body.appendChild(f2b);

    body.appendChild(el("h4", "pick-h", "模型存放"));
    const f3 = el("div", "form-row");
    const disk = (x) => `${x.external ? "外接" : ""}${x.hdd ? "機械硬碟，大模型載入會很慢" : "SSD"}・剩 ${fmt(x.free_gib, 0)} GiB${x.fat ? "・FAT32格式，超過4 GB的模型放不下" : ""}`;
    const defDisk = info.storage.find((x) => x.path === info.effective.gguf_root);
    const rootOpts = [["", `預設：${info.effective.gguf_root}${defDisk ? "（" + disk(defDisk) + "）" : ""}`],
      ...info.storage.filter((x) => x !== defDisk).map((x) => [x.path, `${x.path}（${disk(x)}）`]),
      ["__custom", "自訂路徑…"]];
    const curRoot = st.gguf_root || "";
    fRoot = selectInput(rootOpts, rootOpts.some(([v]) => v === curRoot) ? curRoot : "__custom");
    fRootC = textInput(rootOpts.some(([v]) => v === curRoot) ? "" : curRoot, "例：/media/data/models/gguf");
    fRootC.hidden = fRoot.value !== "__custom";
    fRoot.onchange = (e) => { fRootC.hidden = e.target.value !== "__custom"; };
    const rootBox = fieldBox("存放區", fRoot, "一顆模型一個資料夾；建議放SSD。這裡只改位置、不搬檔案；要連模型一起搬，到「模型 › 存放區」按「選新位置」");
    rootBox.appendChild(fRootC);
    const llOpts = [["", `自動挑選（目前：${info.effective.llama_server || "找不到"}）`],
      ...info.llama.map((x) => [x.path, `${x.path}（${x.build ? "build " + x.build + "・" : ""}${x.backend}${x.ok ? "" : "・跑不起來"}）`]),
      ["__custom", "自訂路徑…"]];
    const curL = st.llama_server || "";
    fLlama = selectInput(llOpts, llOpts.some(([v]) => v === curL) ? curL : "__custom");
    fLlamaC = textInput(llOpts.some(([v]) => v === curL) ? "" : curL, "例：/opt/llama.cpp/build/bin/llama-server");
    fLlamaC.hidden = fLlama.value !== "__custom";
    fLlama.onchange = (e) => { fLlamaC.hidden = e.target.value !== "__custom"; };
    const llBox = fieldBox("llama-server", fLlama, "GGUF 模型靠它跑；自動挑選會用家目錄下版本最新、有 GPU 加速的那支");
    llBox.appendChild(fLlamaC);
    const sdOpts = [["", `自動挑選（目前：${info.effective.sd_cli || "還沒安裝"}）`],
      ...(info.sd || []).map((x) => [x.path, `${x.path}${x.build ? "（master-" + x.build + "）" : ""}`]), ["__custom", "自訂路徑…"]];
    const curS = st.sd_cli || "";
    fSd = selectInput(sdOpts, sdOpts.some(([v]) => v === curS) ? curS : "__custom");
    fSdC = textInput(sdOpts.some(([v]) => v === curS) ? "" : curS, "例：/opt/stable-diffusion.cpp/build/bin/sd-cli");
    fSdC.hidden = fSd.value !== "__custom";
    fSd.onchange = (e) => { fSdC.hidden = e.target.value !== "__custom"; };
    const sdBox = fieldBox("sd-cli（畫圖與影片）", fSd, `畫圖模型放在 ${info.effective.sd_root}（跟存放區同一層）；在模型庫的「畫圖與影片」可以一鍵安裝`);
    sdBox.appendChild(fSdC);
    fStrata = textInput(st.strata_root || "", `空白＝預設：${info.effective.strata_root}`);
    f3.append(rootBox, llBox, sdBox, fieldBox("Strata 安裝位置", fStrata,
      "Strata 程式與 Qwen3.8-Flash-Next 模型放這裡，一顆約 60～95 GB；換了位置，已經裝好的照樣能跑、不會搬過去"));
    body.appendChild(f3);
    const bb = el("div", "slot-actions");
    if (!info.llama.length && !st.llama_server) {
      bb.appendChild(el("span", "small bad-t", "這台還沒有安裝推理引擎（llama.cpp），模型還不能啟動。"));
    }
    bb.appendChild(el("span", "spacer"));
    // 有的機器下載官方預編譯版、有的在這台編譯：按鈕不說「編譯」，交給安裝視窗依系統說明
    const bbtn = el("button", "btn sm" + (info.llama.length ? "" : " primary"), info.llama.length ? "更新推理引擎" : "安裝推理引擎");
    bbtn.onclick = () => openEngineBuild(nid);
    bb.appendChild(bbtn);
    body.appendChild(bb);
    // 下載來源：連不上 Hugging Face 或 GitHub 的網路環境用（例：公司防火牆、對岸）
    body.appendChild(el("h4", "pick-h", "下載來源"));
    const fd = el("div", "form-row");
    fHfMirror = textInput(st.hf_mirror || "", "空白＝官方 https://huggingface.co");
    fGhProxy = textInput(st.github_proxy || "", "空白＝直連 GitHub");
    fd.append(fieldBox("Hugging Face 鏡像", fHfMirror, "例：https://hf-mirror.com。走鏡像時不會送出 Hugging Face 令牌（鏡像是第三方）"),
      fieldBox("GitHub 加速字首", fGhProxy, "例：https://ghfast.top/。只用在下載推理引擎；版本與 sha256 仍直接問 GitHub，對不上就不裝"));
    body.appendChild(fd);
    // Agent：會在這台建檔、跑指令，預設關閉；打開後只能動 ~/xconsole-agent/ 底下，每條指令要人按允許
    body.appendChild(el("h4", "pick-h", "Agent"));
    const agRow = el("label", "check-row");
    fAgent = el("input");
    fAgent.type = "checkbox";
    fAgent.checked = !!(st.agent_enabled ?? info.agent_enabled);
    agRow.append(fAgent, document.createTextNode(" 允許 Agent 在這台工作（建檔、寫程式、跑指令）"));
    body.append(agRow, el("p", "small muted", "檔案只能動工作資料夾裡面：~/xconsole-agent/ 底下的，或在 Agent 頁連結進來的資料夾（系統資料夾、家目錄本身、.ssh 這類設定夾不能連）。指令以代理的身分執行，每條都要人在網頁上按允許，並寫進記錄。不需要就保持關閉。"));
    body.appendChild(el("h4", "pick-h", "操作電腦"));
    const pcRow = el("label", "check-row");
    fDesk = el("input");
    fDesk.type = "checkbox";
    fDesk.checked = !!st.desktop_enabled;
    pcRow.append(fDesk, document.createTextNode(" 讓模型操作這台的桌面（看螢幕、控制滑鼠鍵盤）"));
    const dk = info.desktop || {};
    // 不能操作桌面就停用；已經開著的保留可以取消勾選（後端只擋「從關到開」）
    if (!dk.how && !fDesk.checked) { fDesk.disabled = true; pcRow.classList.add("disabled"); }
    body.append(pcRow, el("p", "small " + (dk.how ? "muted" : "warn-t"), dk.how
      ? `${dk.how === "helper" ? "由桌面小幫手代為操作（使用者登入後才有桌面）" : "代理直接操作這台的桌面"}。對話頁按「操作電腦」使用；每一步預設都要人按允許，每個動作寫進記錄。不需要就保持關閉。`
      : `這台現在不能操作桌面：${dk.why || "沒有圖形桌面"}`));
    body.appendChild(el("h4", "pick-h", "備註"));
    fNote = el("textarea");
    fNote.value = st.note || "";
    fNote.placeholder = "給接手的人看：這台是做什麼的、有什麼要小心";
    body.appendChild(fNote);
  }
  const err = el("div");
  body.appendChild(err);
  [fName, fGroup, fHost, fPort, fStrata].filter(Boolean).forEach((i) => imeGuard(i, () => {}));
  formButton(ov, "儲存", "primary", async () => {
    try {
      await api(`/api/nodes/${nid}/update`, { method: "POST", body: { name: fName.value.trim(), group: fGroup.value.trim(), host: fHost.value.trim(), agent_port: Number(fPort.value) } });
      if (info) {
        await api(`/api/node/${nid}/machine`, { method: "POST", body: {
          memory_model: fMM.value, ram_floor_gib: fRam.value, vram_floor_gib: fVram.value, note: fNote.value,
          bandwidth_gbs: fBw.value, ram_bandwidth_gbs: fRbw.value,
          gguf_root: fRoot.value === "__custom" ? fRootC.value.trim() : fRoot.value,
          llama_server: fLlama.value === "__custom" ? fLlamaC.value.trim() : fLlama.value,
          sd_cli: fSd.value === "__custom" ? fSdC.value.trim() : fSd.value, strata_root: fStrata.value.trim(), agent_enabled: fAgent.checked,
          gpu_override: fGpuMode.value === "manual" ? { name: fGpuName.value.trim(), vendor: fGpuVendor.value, vram_gib: Number(fGpuVram.value) } : fGpuMode.value,
          hf_mirror: fHfMirror.value.trim(), github_proxy: fGhProxy.value.trim(), desktop_enabled: fDesk.checked } });
      }
    } catch (ex) { errNote(err, ex.message); return; }
    ov.remove();
    toast("已儲存", "ok");
    if (S.minfo) delete S.minfo[nid];
    if (S.rec) delete S.rec[nid];          // 架構、頻寬、存放區都會改變推薦結果
    await refresh();
    render();
  });
}

// 同一個身分同時從兩個地方連回：列出看到的每一支（位址、主機板識別碼、網卡），管理者處理完才解除
function clearClone(rec, info) {
  const d = el("div");
  d.appendChild(el("p", "note bad", `${rec.name} 的身分同時從下面幾個地方連回，分不出哪一台是原本那台，主控台已停止對它下指令。`));
  const tb = el("table");
  tb.innerHTML = "<thead><tr><th>位址</th><th>主機板識別碼</th><th>實體網卡</th><th>最後連回</th></tr></thead>";
  const body = el("tbody");
  (info.seen || []).forEach((s) => {
    const tr = el("tr");
    tr.appendChild(Object.assign(el("td", "mono"), { textContent: s.ip || "—" }));
    tr.appendChild(Object.assign(el("td", "mono small"), { textContent: s.smbios || (s.basis === "disk" ? "無效，改看系統碟" : "讀不到") }));
    tr.appendChild(Object.assign(el("td", "mono small"), { textContent: (s.macs || []).join("、") || "—" }));
    tr.appendChild(el("td", "nowrap", s.at ? new Date(s.at * 1000).toLocaleString() : "—"));
    body.appendChild(tr);
  });
  tb.appendChild(body);
  d.appendChild(tb);
  d.appendChild(el("p", "small", "處理方式：到上面每一台重新跑一次安裝程式（大量部署就再派送一次回應檔）。新版代理一啟動就會發現自己是複製出來的，丟掉舊身分、以新身分加入；原本那台照舊。處理完再按「解除」。"));
  d.appendChild(el("p", "small muted", "還沒處理就解除，只要兩台還同時在連回，主控台會在兩分鐘內再標一次。"));
  modal({ title: `解除 ${rec.name} 的疑似複製`, bodyNode: d, confirmText: "解除", onConfirm: async () => {
    try { await api(`/api/nodes/${rec.id}/clone-clear`, { method: "POST", body: {} }); toast(`已解除 ${rec.name} 的疑似複製`, "ok"); } catch (ex) { toast(ex.message, "bad"); }
    await refresh();
    render();
  } });
}

// 這台的身分：判定依據、主機板識別碼、網卡（只給參考）、重灌與重新加入的紀錄
function identityBox(idt) {
  const box = el("div");
  box.appendChild(el("h4", "pick-h", "身分與複製偵測"));
  const basis = { smbios: "主機板識別碼（SMBIOS UUID）", disk: "系統碟序號（主機板識別碼無效）" }[idt.basis]
    || "無法判定（主機板識別碼與系統碟序號都讀不到）";
  box.appendChild(kvRow("判定依據", basis));
  if (idt.smbios) box.appendChild(kvRow("主機板識別碼", idt.smbios + (idt.smbios_valid ? "" : "（無效）")));
  if (idt.macs?.length) box.appendChild(kvRow("實體網卡", idt.macs.join("、")));
  if (idt.rejoin) box.appendChild(el("p", "note bad", `需要重新加入：${idt.rejoin.reason}`));
  (idt.notes || []).slice(-3).forEach((x) => box.appendChild(el("p", "small muted", `${new Date(x.at * 1000).toLocaleString()}　${x.text}`)));
  box.appendChild(el("p", "small muted", "網卡只記下來給你參考：筆電換網路、接擴充座都會變，不拿來判定是不是同一台。"));
  return box;
}

function removeMachine(rec) {
  const d = el("div");
  d.appendChild(el("p", "note warn", `${rec.name} 會從主控台移除，之後不再顯示、不再取樣。那台機器上的代理、模型與欄位都不會被動。`));
  d.appendChild(el("p", "small muted", "之後要再加回來，按「加一台機器」在那台重跑一次安裝指令即可，欄位與模型都還在。"));
  modal({ title: `移除 ${rec.name}`, bodyNode: d, confirmText: "移除", danger: true, onConfirm: async () => {
    try { await api(`/api/nodes/${rec.id}/remove`, { method: "POST", body: {} }); toast(`已移除 ${rec.name}`, "ok"); } catch (ex) { toast(ex.message, "bad"); }
    await refresh();
    render();
  } });
}

// 新增或修改一個欄位。欄位只收白名單欄位：記錄檔與設定檔的路徑不能從網頁改（改得到就能讀任意檔案）
async function openSlotEditor(n, s) {
  const isNew = !s;
  const engine = s && isLlm(s);
  const body = el("div");
  loading(body);
  const ov = modal({ title: isNew ? `${n.name} 新增欄位` : `${slotName(s)} 的設定`, bodyNode: body, hasInput: true });
  ov.querySelector(".modal").classList.add("wide");
  let units = [];
  if (isNew) { try { units = (await machineInfo(n.id, true)).units || []; } catch (ex) { errNote(body, ex.message); return; } }
  body.textContent = "";

  let type = "empty";
  const svcRow = el("div", "form-row");
  const fUnit = selectInput(units.map((u) => [u, u]));
  if (isNew) {
    const pick = el("div", "pick-list");
    const opt = (val, title, why, disabled) => {
      const l = el("label", "pick");
      const r = el("input");
      r.type = "radio";
      r.name = "slot-type";
      r.checked = val === type;
      r.disabled = disabled;
      r.onchange = (_e) => { type = val; svcRow.hidden = val !== "service"; portBox.hidden = val !== "service"; modelBox.hidden = val !== "service"; };
      l.appendChild(r);
      const t = el("div", "pick-main");
      t.appendChild(el("div", "model", title));
      t.appendChild(el("div", "small muted", why));
      l.appendChild(t);
      pick.appendChild(l);
    };
    opt("empty", "空欄位", "之後到模型庫挑一顆 GGUF 放進來，xConsole 會替它建服務、配埠、算記憶體");
    opt("service", "登記這台已經在跑的服務", units.length ? "例如瀏覽器、語音、代理程式這類 systemd 使用者服務；登記後可以在這裡啟停、看記錄、算進記憶體"
      : "這台沒有可以登記的使用者服務（已登記的、xConsole 自己的都不列）", !units.length);
    body.appendChild(pick);
    svcRow.appendChild(fieldBox("服務", fUnit, "systemctl --user 看得到的服務"));
    svcRow.hidden = true;
    body.appendChild(svcRow);
  }
  const f = el("div", "form-row");
  const fRole = textInput(s?.role, "例：主腦、嵌入、語音辨識");
  const fTier = textInput(s?.tier, "例：高、低、眼睛");
  const fModel = textInput(s?.model, "畫面上顯示的名稱");
  const fPort = numInput(s?.port);
  const fCaps = textInput((s?.caps || []).join("、"), "例：文字、看圖（用頓號分開）");
  const fV = numInput(s?.est_vram_gib, "0");
  const fR = numInput(s?.est_ram_gib, "0");
  const modelBox = fieldBox("顯示名稱", fModel);
  const portBox = fieldBox("埠", fPort, "這個服務聽的埠（選填）");
  modelBox.hidden = portBox.hidden = engine || (isNew && type !== "service") || (!isNew && !s.unit);
  f.append(fieldBox("角色", fRole), fieldBox("等級", fTier, "選填"), modelBox, portBox, fieldBox("能力標籤", fCaps, "選填，最多 6 個"),
    fieldBox("預估顯示記憶體（GiB）", fV, engine ? "放入模型時會自動算，通常不用改" : "准入試算用，選填"),
    fieldBox("預估系統記憶體（GiB）", fR, "准入試算用，選填"));
  body.appendChild(f);
  if (engine) body.appendChild(el("p", "small muted", "這是模型引擎的欄位：埠、上下文、金鑰在「API 串接」頁改，模型用「換模型」換。"));
  const crit = el("label", "gpu-opt check-row");
  const fCrit = el("input");
  fCrit.type = "checkbox";
  fCrit.checked = !!s?.critical;
  crit.append(fCrit, document.createTextNode(" 關鍵服務：停止、重啟、換模型前要多確認一次；「全部停止」會略過它"));
  body.appendChild(crit);
  const fNote = el("textarea");
  fNote.value = s?.note || "";
  fNote.placeholder = "給接手的人看：這格是做什麼的、停掉會影響誰";
  body.appendChild(fieldBox("備註", fNote));
  const err = el("div");
  body.appendChild(err);
  [fRole, fTier, fModel, fCaps].forEach((i) => imeGuard(i, () => {}));

  if (!isNew) {
    const del = el("button", "btn danger", "移除這個欄位");
    const running = s.state === "active" || s.state === "activating";
    del.disabled = running;
    del.title = running ? "服務還在跑，先停止再移除" : "";
    del.onclick = () => {
      const d = el("div");
      d.appendChild(el("p", "note warn", s.kind === "llama" || s.kind in SIDE
        ? `會一起刪掉 xConsole 替這格建的 ${ENGINE[s.kind].name} 服務與它的設定、金鑰檔。模型檔留在存放區，不會被刪。`
        : s.unit ? `只是取消登記，${s.unit} 這個服務本身不會被動。` : "這是空欄位，移除後就不會再出現。"));
      // 疊在欄位設定窗上面的確認窗：不給點背景關（點偏了會連底下填到一半的設定窗一起誤會）
      modal({ title: `移除 ${slotName(s)}`, bodyNode: d, confirmText: "移除", danger: true, hasInput: true, onConfirm: async () => {
        try { await api(`/api/node/${n.id}/slot/${s.id}/delete`, { method: "POST", body: {} }); toast("已移除", "ok"); ov.remove(); } catch (ex) { toast(ex.message, "bad"); }
        await refresh();
      } });
    };
    ov.querySelector(".actions").prepend(del);
  }
  formButton(ov, isNew ? "新增" : "儲存", "primary", async () => {
    const payload = {
      role: fRole.value.trim(), tier: fTier.value.trim(), note: fNote.value, critical: fCrit.checked,
      caps: fCaps.value.split(/[、,，\s]+/).map((x) => x.trim()).filter(Boolean),
      est_vram_gib: fV.value, est_ram_gib: fR.value,
    };
    if (!modelBox.hidden) payload.model = fModel.value.trim();
    if (!portBox.hidden) payload.port = fPort.value;
    try {
      if (isNew) await api(`/api/node/${n.id}/slots/add`, { method: "POST", body: { type, unit: type === "service" ? fUnit.value : undefined, ...payload } });
      else await api(`/api/node/${n.id}/slot/${s.id}/edit`, { method: "POST", body: payload });
    } catch (ex) { errNote(err, ex.message); return; }
    ov.remove();
    toast(isNew ? "已新增欄位" : "已儲存", "ok");
    await refresh();
  });
}


// 情境：一組 Strata 參數一鍵切換。網頁上只開放上下文長度、並行數、自動縮輸出上限三項
function openProfiles(n) {
  const st = n.state;
  const body = el("div");
  body.appendChild(el("p", "small muted", "情境是一組參數，按一下就把 Strata 欄位切過去（會改設定並重啟，失敗自動還原）。例如寫程式要長上下文、抓料要多並行。"));
  const list = el("div", "pick-list");
  const profs = Object.entries(st.profiles || {});
  if (!profs.length) list.appendChild(el("p", "note", "這台還沒有情境。"));
  let ov;
  profs.forEach(([key, p]) => {
    const r = el("div", "pick");
    const t = el("div", "pick-main");
    t.appendChild(el("div", "model", p.name + (st.machine.profile === key ? "（目前）" : "")));
    t.appendChild(el("div", "small muted", p.why || ""));
    r.appendChild(t);
    const e = el("button", "btn sm", "修改");
    e.onclick = () => { ov.remove(); openProfileEditor(n, key, p); };
    const d = el("button", "btn sm danger", "刪除");
    d.onclick = () => modal({ title: `刪除情境「${p.name}」`, bodyNode: el("p", "small muted", "只刪掉這個情境，服務目前的設定不會變。"),
      confirmText: "刪除", danger: true, hasInput: true, onConfirm: async () => {
        try { await api(`/api/node/${n.id}/profiles/${key}/delete`, { method: "POST", body: {} }); toast("已刪除", "ok"); ov.remove(); } catch (ex) { toast(ex.message, "bad"); }
        await refresh();
      } });
    const acts = el("div", "row-acts");
    acts.append(e, d);
    r.appendChild(acts);
    list.appendChild(r);
  });
  body.appendChild(list);
  ov = modal({ title: `${n.name} 的情境`, bodyNode: body });
  ov.querySelector(".modal").classList.add("wide");
  formButton(ov, "新增情境", "primary", async () => { ov.remove(); openProfileEditor(n, null, null); });
}

function openProfileEditor(n, key, p) {
  const st = n.state;
  const strata = st.slots.filter((x) => x.kind === "strata");
  const body = el("div");
  const f = el("div", "form-row");
  const fName = textInput(p?.name, "例：寫程式後端");
  const fWhy = textInput(p?.why, "例：Copilot 一輪會送四萬 token，上下文要夠長");
  f.append(fieldBox("名稱", fName), fieldBox("為什麼要切到這個情境", fWhy, "給接手的人看"));
  body.appendChild(f);
  const rows = [];
  strata.forEach((s) => {
    const ch = (p?.changes || []).find((c) => c.slot === s.id) || {};
    body.appendChild(el("h4", "pick-h", `${slotName(s)}（${s.model || s.unit}）`));
    const g = el("div", "form-row");
    const fCtx = numInput(ch.args?.["--max-context"], `不改（目前 ${int(s.config?.max_context)}）`);
    const fPar = numInput(ch.config?.parallel, `不改（目前 ${s.config?.parallel || 1}）`);
    const cur = ch.config?.fit_max_tokens;
    const fFit = selectInput([["", "不改"], ["true", "開：太長時自動縮輸出上限"], ["false", "關"]], cur === undefined ? "" : String(cur));
    g.append(fieldBox("上下文長度（token）", fCtx, "2,048～1,048,576；套用前會做記憶體試算"), fieldBox("並行數", fPar, "1～16；並行越多，每條能用的上下文越少"),
      fieldBox("自動縮輸出上限", fFit));
    body.appendChild(g);
    rows.push({ slot: s.id, fCtx, fPar, fFit });
  });
  const err = el("div");
  body.appendChild(err);
  [fName, fWhy].forEach((i) => imeGuard(i, () => {}));
  const ov = modal({ title: key ? `修改情境「${p.name}」` : "新增情境", bodyNode: body, hasInput: true });
  ov.querySelector(".modal").classList.add("wide");
  formButton(ov, "儲存", "primary", async () => {
    const changes = rows.map((r) => ({ slot: r.slot, max_context: r.fCtx.value, parallel: r.fPar.value,
      fit_max_tokens: r.fFit.value === "" ? null : r.fFit.value === "true" }));
    try { await api(`/api/node/${n.id}/profiles/save`, { method: "POST", body: { key: key || "", name: fName.value.trim(), why: fWhy.value.trim(), changes } }); }
    catch (ex) { errNote(err, ex.message); return; }
    ov.remove();
    toast("已儲存情境，按情境按鈕就會套用", "ok");
    await refresh();
  });
}


// 在網頁上編譯 llama.cpp：系統套件要 IT 用 sudo 裝，這裡只檢查並列出指令；下載、設定、編譯由代理在背景做
// 在網頁上編譯推理引擎：kind＝llama（文字模型用的 llama-server）或 sd（畫圖與影片用的 sd-cli）
const ENGINE = { llama: { name: "llama.cpp", exe: "llama-server" }, sd: { name: "stable-diffusion.cpp", exe: "sd-cli" },
  strata: { name: "Strata", exe: "Strata" }, basalt: { name: "Basalt", exe: "basalt" },
  magnitude: { name: "Magnitude", exe: "magnitude-inference" }, mlx: { name: "MLX", exe: "mlx_lm" } };

/* Basalt、Magnitude、MLX：安裝、更新、挑模型都在同一種視窗。進度每 3 秒只換狀態與數字，不重畫整個視窗。 */
const SIDE = {
  basalt: {
    title: (name) => `${name}的Basalt引擎`, use: "新一代NVIDIA顯示卡上最快", step2: "二、下載模型",
    intro: "在新一代 NVIDIA 顯示卡（RTX 50 系列、DGX Spark、RTX Spark 筆電）上跑得最快的引擎，只認得 .basalt 檔。先安裝引擎，再下載一顆模型，就能到「執行模型」啟動。",
    need: "Basalt在新一代NVIDIA顯示卡上最快，要先安裝引擎、再下載.basalt格式的模型。這台能不能用，打開後會先檢查。",
    trial: "RTX 40 系列用的是社群移植版，屬於實驗性質：能跑的模型比較少，出錯時請改用 llama.cpp。",
    noSee: "到「執行模型」把「看圖」打開再重新載入；顯示記憶體不夠時把上下文調短一點。這顆本來就不會看圖的話，請換一顆標了「看圖」的模型。",
  },
  magnitude: {
    title: (name) => `${name}的Magnitude引擎`, use: "實驗性質：直接用電腦裡已經有的GGUF模型", step2: "二、選一顆模型",
    intro: "另一套跑GGUF模型的引擎，屬於實驗性質。直接用電腦裡已經有的模型檔，不必重新下載；先安裝引擎，再從下面選一顆按「執行」。",
    need: "Magnitude直接用電腦裡已經有的GGUF模型，不必重新下載，只要先安裝引擎。屬於實驗性質，跑不起來時請改回llama.cpp。",
    trial: "第一次啟動要替這台的顯示卡編譯程式，可能要5分鐘以上，之後會快很多。不是每一種模型都能跑，跑不起來時請改回llama.cpp。",
    noSee: "這顆模型本身不會看圖，或少了看圖組件（mmproj）。請換一顆標了「看圖」的模型。",
  },
  mlx: {
    title: (name) => `${name}的MLX引擎`, use: "蘋果晶片的Mac專用", step2: "二、下載模型",
    intro: "蘋果替自家晶片做的引擎，只能在蘋果晶片（M1以後）的Mac上跑，用的是MLX格式的模型。先安裝引擎，再下載一顆模型，就能到「執行模型」啟動。",
    need: "MLX是蘋果替自家晶片做的引擎，要先安裝引擎、再下載MLX格式的模型。",
    trial: "",
    noSee: "MLX引擎目前只能處理文字。要看圖請改用llama.cpp，跑一顆標了「看圖」的模型。",
  },
};
const isSide = (m) => m.engine in SIDE;
// 這台要列哪幾套：MLX只在蘋果晶片的Mac列出來，其他機器永遠用不到
const sideKinds = (n) => Object.keys(SIDE).filter((k) => k !== "mlx" || n.state?.engine?.mlx_ok);
const kvKeys = (m) => m.kv_options || ["f16"];
// 這台最長能開多長的上下文：整張卡都給它、用建議的 KV 精度
const sideBest = (m) => Math.max(0, ...((m.plans || {})[kvKeys(m)[0]] || []).filter((x) => x.ok).map((x) => x.ctx));
// 換成跟其他引擎一樣的規劃格式，分層圖與等級標示共用
function sidePlan(m, ctx, kv) {
  const rows = (m.plans || {})[kv || kvKeys(m)[0]];
  if (!rows) return null;
  const fit = rows.filter((x) => x.ok);
  const p = ctx ? rows.find((x) => x.ctx === ctx) : fit.find((x) => x.ctx >= 32768) || fit[fit.length - 1] || rows[0];
  if (!p) return null;
  return { level: !p.ok ? "no" : p.spill_gib ? "ok" : "smooth", ctx: p.ctx, tok_s: m.measured_tok_s ?? null, measured: m.measured_tok_s != null,
    load_sec: m.load_sec, split: { gpu: p.vram_gib, ram: p.ram_gib, disk: 0 }, spill: p.spill_gib,
    place: p.ok ? null : fit.length ? `上下文縮到${int(fit[fit.length - 1].ctx)}以下就放得下。` : "這台放不下這顆。" };
}
// 同一個GGUF交給Magnitude跑時的樣子：試算與實測都跟llama.cpp分開
const asMagnitude = (m) => ({ ...m, engine: "magnitude", plan: null, ...m.magnitude });
// 一台機器裡這兩種引擎可以執行的模型，總覽、執行頁與對話共用
const sideModels = (lib) => ({ magnitude: (lib.gguf || []).filter((m) => m.magnitude?.ok).map(asMagnitude), mlx: (lib.mlx || []).filter((m) => m.complete) });

async function openSide(nid, kind, onDone) {
  const n = S.fleet.nodes.find((x) => x.id === nid);
  const eng = ENGINE[kind].name, text = SIDE[kind], own = kind === "magnitude";
  const body = el("div", "stack");
  loading(body);
  const ov = modal({ title: text.title(n?.name || ""), bodyNode: body, hasInput: kind === "mlx" });
  ov.querySelector(".modal").classList.add("wide");
  const closeBtn = ov.querySelector(".actions .btn");
  if (closeBtn) closeBtn.textContent = "關閉";
  // Magnitude沒有自己的模型清單：列電腦裡已經有的GGUF，不能用的寫原因
  const load = async () => {
    const d = await api(`/api/node/${nid}/${kind}`);
    if (own) {
      const lib = await api(`/api/node/${nid}/library`);
      d.models = (lib.gguf || []).map((m) => ({ ...asMagnitude(m), downloaded: true })).sort((a, b) => b.ok - a.ok);
    } else if (kind === "mlx") d.models.forEach((m) => { m.downloaded = m.complete; });
    return d;
  };
  let r;
  try { r = await load(); } catch (ex) { body.textContent = ""; errNote(body, ex.message); return; }
  if (!ov.isConnected) return;
  body.textContent = "";
  body.appendChild(el("p", "small muted", text.intro));
  if (!r.support.ok) {
    const w = el("div", "note warn");
    w.append(el("b", null, `這台用不了 ${eng}`), el("p", "small", `${r.support.reason}。${r.support.alternative}。`));
    body.appendChild(w);
  }
  const post = async (path, b, okText) => {
    try { await api(`/api/node/${nid}/${kind}/${path}`, { method: "POST", body: b || {} }); } catch (ex) { toast(ex.message + (ex.data?.alternative ? `。${ex.data.alternative}。` : ""), "bad"); return false; }
    if (okText) toast(okText, "ok");
    poll(true);
    return true;
  };
  // 第一步：引擎
  const s1 = el("section", "stack");
  const h1 = el("div", "run-top-row");
  const ver = el("span", "small muted");
  const inst = el("button", "btn sm primary"), cancel = el("button", "btn sm danger", "取消安裝");
  inst.onclick = () => post("install", {}, `開始安裝 ${eng}，可以關掉這個視窗，之後再回來看進度`);
  cancel.onclick = () => post("install/cancel");
  h1.append(el("h4", "pick-h", "一、安裝引擎"), ver, el("span", "spacer"), cancel, inst);
  const state = el("p", "note"), log = el("pre", "log build-log");
  s1.append(h1, state, log);
  // 第二步：模型
  const s2 = el("section", "stack");
  s2.appendChild(el("h4", "pick-h", text.step2));
  const note = el("p", "small muted"), sb = el("div", "scrollbox side-models"), tb = el("table", "api-table");
  tb.innerHTML = "<thead><tr><th>模型</th><th class='num'>大小</th><th>這台跑起來</th><th></th></tr></thead>";
  const tbody = el("tbody"), rows = {};
  tb.appendChild(tbody);
  sb.appendChild(tb);
  s2.append(note, sb);
  if (kind === "mlx" && r.support.ok && isAdmin()) s2.appendChild(mlxOther(nid, post));
  body.append(s1, s2);
  const fitText = (m) => {
    if (own && !m.ok) return m.reason;
    if (!m.plans) return m.fits === false ? "放不下" : m.fits ? "放得下" : own ? "可以用" : "—";
    const best = sideBest(m);
    const p = sidePlan(m, best || undefined);
    return !best ? "放不下" : `上下文最長${int(best)}` + (p?.spill ? `，約${fmt(p.spill, 0)} GiB改放系統記憶體` : "");
  };
  const remove = (m) => {
    const d = el("div");
    d.appendChild(el("p", "note bad", `會從 ${n.name} 的磁碟永久刪除這顆模型的檔案（約 ${fmt(m.size_gib)} GiB），無法復原。`));
    modal({ title: `刪除 ${m.name}`, bodyNode: d, confirmText: "永久刪除", danger: true, hasInput: true, onConfirm: () => post("delete", { model: m.id }, `已刪除${m.name}`) });
  };
  const draw = (d) => {
    r = d;
    const j = d.install || {}, running = j.state === "running";
    ver.textContent = d.installed ? `已安裝 ${d.installed.tag}` + (d.update ? `，有新版 ${d.latest}` : "，是最新版") : `還沒安裝（最新版 ${d.latest}）`;
    inst.hidden = running || !d.support.ok || !isAdmin();
    inst.className = "btn sm" + (d.installed && !d.update ? "" : " primary");
    inst.textContent = !d.installed ? (["failed", "cancelled", "interrupted"].includes(j.state) ? "繼續安裝" : "安裝") : d.update ? "更新" : "重新安裝";
    cancel.hidden = !running || !isAdmin();
    const st = { running: `安裝中：${j.phase || ""}${j.pct != null ? `（${j.pct}%）` : ""}`, failed: `沒有完成：${j.error || ""}`, cancelled: j.error || "已取消",
      interrupted: j.error || "" }[j.state] || (own || d.support.experimental ? text.trial : "");
    state.hidden = !st || !d.support.ok;
    state.className = "note" + (running ? "" : ["failed", "cancelled", "interrupted"].includes(j.state) ? " bad" : " warn");
    if (state.textContent !== st) state.textContent = st;
    log.hidden = !running && j.state !== "failed";
    const atEnd = log.scrollTop + log.clientHeight >= log.scrollHeight - 4;
    const lines = (j.log_tail || []).join("\n");
    if (log.textContent !== lines) log.textContent = lines;
    if (atEnd) log.scrollTop = log.scrollHeight;
    const nt = own ? (d.models.length ? "電腦裡已經有的GGUF模型；不會複製，也不會改動原本的檔案。" : "電腦裡還沒有GGUF模型，先到「推薦模型」下載一顆。") : `放在 ${d.root}，剩 ${fmt(d.free_gib, 0)} GiB。`;
    if (note.textContent !== nt) note.textContent = nt;
    sb.hidden = !d.models.length;
    const busy = d.models.some((m) => m.job && ["running", "queued"].includes(m.job.state));
    const ids = new Set(d.models.map((m) => m.id));
    Object.keys(rows).filter((id) => !ids.has(id)).forEach((id) => { rows[id].tr.remove(); delete rows[id]; });
    d.models.forEach((m) => {
      let x = rows[m.id];
      if (!x) {
        const tr = el("tr"), nm = el("td"), act = el("td", "row-acts");
        const head = el("div", null, `${m.name}${m.quant ? "・" + m.quant : ""} `);
        head.appendChild(originChips(m));
        if (m.vision) head.append(" ", el("span", "chip", "看圖"));
        nm.append(head, el("div", "small muted", [m.about, m.license ? `授權：${m.license}` : ""].filter(Boolean).join("・")));
        const b = el("button", "btn sm"), del = el("button", "btn sm danger", "刪除"), st2 = el("span", "small muted"), fit = el("td", "small");
        act.append(st2, " ", b);
        if (kind === "mlx") act.append(" ", del);
        tr.append(nm, el("td", "num", `${fmt(m.size_gib, kind === "basalt" ? 0 : 1)} GiB`), fit, act);
        tbody.appendChild(tr);
        x = rows[m.id] = { tr, b, del, st: st2, fit };
      }
      const act = m.job && ["running", "queued"].includes(m.job.state);
      const pct = act && m.job.total ? `${Math.floor(m.job.done / m.job.total * 100)}%` : "";
      const t = act ? `下載中 ${pct}` : !m.downloaded && ["error", "failed"].includes(m.job?.state) ? "下載沒有完成" : "";
      if (x.st.textContent !== t) x.st.textContent = t;
      const ft = fitText(m);
      if (x.fit.textContent !== ft) x.fit.textContent = ft;
      x.b.hidden = act || (!m.downloaded && !isAdmin()) || (own && !m.ok);
      x.b.disabled = !m.downloaded ? busy || !d.support.ok : !d.installed;
      x.b.textContent = m.downloaded ? "執行" : m.job ? "繼續下載" : "下載";
      x.b.className = "btn sm" + (m.downloaded ? " primary" : "");
      x.b.onclick = () => { if (m.downloaded) { ov.remove(); runModel(n, m); } else post("download", kind === "mlx" ? { repo: m.repo } : { model: m.id }, `開始下載 ${m.name}`); };
      x.del.hidden = act || !isAdmin() || !m.path;
      x.del.disabled = !!m.in_use;
      x.del.onclick = () => remove(m);
    });
    return running || busy;
  };
  let timer = 0, was = false;
  const step = (d) => {
    const active = draw(d);
    if (was && !active) { if (S.rec) delete S.rec[nid]; onDone?.(); }
    was = active;
    clearTimeout(timer);
    if (active && ov.isConnected) timer = setTimeout(poll, 3000);
  };
  async function poll() {
    if (!ov.isConnected) return;
    try { const d = await load(); if (ov.isConnected) step(d); } catch (_) { timer = setTimeout(poll, 3000); }
  }
  step(r);
}

// 清單以外的MLX模型：貼Hugging Face名稱，先查大小、授權與能不能跑，再決定要不要下載
function mlxOther(nid, post) {
  const d = el("details", "run-perf");
  const sm = el("summary");
  sm.append(el("b", null, "下載清單以外的模型"), el("span", "small muted run-perf-sum", "貼Hugging Face上的MLX模型名稱"));
  const box = el("div", "run-perf-body"), row = el("div", "search-row"), out = el("div");
  const repo = textInput("", "例：mlx-community/granite-4.0-h-1b-4bit");
  repo.setAttribute("aria-label", "Hugging Face模型名稱");
  const go2 = el("button", "btn sm", "檢查");
  row.append(repo, go2);
  box.append(row, out);
  d.append(sm, box);
  const check = async () => {
    const name = hfRepoOf(repo.value.trim()) || repo.value.trim();
    if (!name || go2.disabled) return;
    go2.disabled = true;
    out.textContent = "查詢中…";
    let r;
    try { r = await api(`/api/node/${nid}/mlx/check`, { method: "POST", body: { repo: name } }); } catch (ex) { errNote(out, ex.message); return; } finally { go2.disabled = false; }
    out.textContent = "";
    const best = sideBest(r);
    const head = el("p", null, `${r.name}・${fmt(r.size_gib)} GiB `);
    head.appendChild(originChips(r));
    out.append(head, el("p", "small muted", [r.license ? `授權：${r.license}` : "沒有標授權，商用前請先到模型頁確認", best ? `這台上下文最長${int(best)}` : "這台放不下"].join("・")));
    if (!r.check.ok) { out.appendChild(el("p", "note bad", r.check.reason)); return; }
    const b = el("button", "btn sm primary", "下載");
    b.onclick = async () => { b.disabled = true; if (await post("download", { repo: r.repo }, `開始下載 ${r.name}`)) out.textContent = ""; else b.disabled = false; };
    out.appendChild(b);
  };
  go2.onclick = check;
  imeGuard(repo, check);
  return d;
}

/* Strata 引擎：從清單下載或用自己的檔案，選上下文、看圖與要接上的欄位，代理以非互動方式跑 Strata 自己的 setup，
   裝好接上欄位並啟動。進度每 3 秒只換狀態、下載條與記錄的文字，不重畫整個視窗。 */
async function openStrataInstall(nid, onDone, opts = {}) {
  const n = S.fleet.nodes.find((x) => x.id === nid);
  const body = el("div", "stack");
  loading(body);
  const ov = modal({ title: `${n?.name || ""}的Strata引擎`, bodyNode: body, hasInput: true });
  ov.querySelector(".modal").classList.add("wide");
  let r;
  try { r = await api(`/api/node/${nid}/strata/install`); } catch (ex) { errNote(body, ex.message); return; }
  if (!ov.isConnected) return;
  body.textContent = "";
  body.appendChild(el("p", "small muted", `這台：系統記憶體 ${fmt(r.ram_gib, 0)} GiB` + (r.vram_gib ? `＋顯存 ${fmt(r.vram_gib, 0)} GiB` : "（統一記憶體或沒有獨立顯卡）")
    + `。Strata 版本 ${r.tag || "（取不到）"}，裝在 ${r.root}（剩 ${fmt(r.free_gib, 0)} GiB）。`));

  const run = async (path, payload, okText) => {
    try { await api(`/api/node/${nid}/strata/${path}`, { method: "POST", body: payload }); } catch (ex) { toast(ex.message, "bad"); return; }
    if (okText) toast(okText, "ok");
    poll();
  };
  // 有新版：同一顆模型、同樣設定，只換引擎
  const ups = el("div", "stack");
  (r.updates || []).forEach((u) => {
    const box = el("div", "note");
    box.append(el("b", null, `欄位 ${u.slot} 的Strata有新版：${u.from} 換成 ${u.to}`),
      el("p", "small", u.active ? "模型與設定都不變，模型檔不會重新下載；更新時模型會停幾分鐘，新版起不來會自動換回舊版。"
        : "這個欄位現在跑的是別的引擎，先切回Strata再更新。"));
    const b = el("button", "btn sm primary", "更新Strata");
    b.disabled = !u.active;
    b.onclick = () => run("update", { slot: u.slot }, "開始更新Strata，可以關掉這個視窗，之後再回來看進度");
    box.appendChild(b);
    ups.appendChild(box);
  });
  body.appendChild(ups);

  const srcBar = el("div", "tabbar");
  srcBar.setAttribute("aria-label", "模型從哪裡來");
  let own = !!r.install?.own && r.install.state !== "done";
  const families = r.families || [], sizes = r.sizes || [];
  const fFam = selectInput(families.map((f) => [f.id, `${f.title}・${originText(f)}`]), r.pick[0]);
  const fSize = el("select");
  const famNote = el("div", "assume"), sizeNote = el("div", "assume"), pageNote = el("p", "note warn");
  const dl = el("div", "form-row"), mine = el("div", "form-row");
  dl.append(fieldBox("模型", fFam, null), fieldBox("大小", fSize, null));
  dl.firstChild.appendChild(famNote);
  dl.lastChild.appendChild(sizeNote);
  const files = r.own_files || [];
  const fPick = selectInput([["", files.length ? "從找到的檔挑一個" : "存放區裡沒有找到跑得動的檔"], ...files.map((p) => [p, p.split(/[\\/]/).pop()])], "");
  const fPath = textInput(r.install?.own?.path || "", "例：/home/me/models/My-Glimmer.gguf");
  const fName = textInput(r.install?.own?.label || "", "空白就用檔名");
  fPick.onchange = (e) => { if (e.target.value) fPath.value = e.target.value; };
  mine.append(fieldBox("這台已經有的檔", fPick), fieldBox("或填完整路徑", fPath, ".gguf、.strata 檔或整個資料夾；檔案留在原來的位置，不會搬動"),
    fieldBox("顯示名稱", fName, "給人看的名字，例：公司微調版"));
  [fPath, fName].forEach((i) => imeGuard(i, () => {}));

  const showSize = () => {
    const x = sizes.find((y) => y.family === fFam.value && y.model === fSize.value) || {};
    sizeNote.textContent = [`下載約 ${fmt(x.download_gib, 0)} GiB`, `整個模型放進記憶體要約 ${x.ram_gib} GiB`, x.note || ""].filter(Boolean).join("。");
    sizeNote.className = "assume" + (x.note ? " warn-t" : "");
    pageNote.hidden = own || !x.pagefile;
    pageNote.textContent = x.pagefile || "";
  };
  // 一個家族最多二十幾種大小：這台放得下的排前面，沒有拒答的版本另外一組
  const showFam = (fam, want) => {
    const f = families.find((x) => x.id === fam) || {};
    famNote.textContent = [f.about, f.gpu_note].filter(Boolean).join("。");
    famNote.className = "assume" + (f.gpu_note ? " warn-t" : "");
    const all = sizes.filter((x) => x.family === fam);
    fSize.textContent = "";
    [["這台放得下", (x) => !x.free && !x.note], ["放得下、但沒有拒答限制的版本", (x) => x.free && !x.note], ["記憶體不夠，會很慢", (x) => x.note]].forEach(([label, test]) => {
      const list = all.filter(test);
      if (!list.length) return;
      const g = el("optgroup");
      g.label = label;
      list.forEach((x) => { const o = el("option", null, `${x.model}${x.recommended ? "（推薦）" : ""}・${fmt(x.download_gib, 0)} GiB`); o.value = x.model; g.appendChild(o); });
      fSize.appendChild(g);
    });
    const good = all.filter((x) => !x.note && !x.free);
    fSize.value = want || all.find((x) => x.recommended)?.model || (good[good.length - 1] || all[0])?.model || "";
    showSize();
  };
  fFam.onchange = (e) => showFam(e.target.value);
  fSize.onchange = showSize;

  const fCtx = selectInput([["32768", "32K"], ["65536", "64K"], ["131072", "128K（建議）"], ["262144", "256K"], ["524288", "512K"], ["1048576", "1M"]], String(r.context || 131072));
  const visOpts = r.os === "darwin" ? [["yes", "開"], ["no", "不看圖"]]
    : [["gpu", "用顯示卡算（要多約 1 GB 顯存）"], ["cpu", "用 CPU 算（顯存留給模型）"], ["no", "不看圖"]];
  const fVis = selectInput(visOpts, r.vision);
  const slotOpts = [["new", "新增一個欄位"], ...(r.slots || []).filter((x) => x.ok).map((x) =>
    [x.id, `${x.id}：${x.kind === "empty" ? "空欄位" : x.kind === "strata" ? `換掉現在這顆（${x.model || ""}）` : `現在跑 ${x.model || "別的引擎"}，換成 Strata（同一個埠）`}`])];
  const fSlot = selectInput(slotOpts, opts.slot && slotOpts.some(([v]) => v === opts.slot) ? opts.slot : "new");
  const form = el("div", "form-row");
  form.append(fieldBox("上下文長度", fCtx, "越長越佔記憶體；超過模型上限會自動用最長的"), fieldBox("看圖", fVis), fieldBox("接到哪個欄位", fSlot));
  const setSrc = (v) => {
    own = v;
    srcBar.textContent = "";
    [[false, "從清單下載"], [true, "用自己的檔案"]].forEach(([k, label]) => {
      const b = el("button", null, label);
      if (k === own) b.setAttribute("aria-current", "true");
      b.onclick = () => setSrc(k);
      srcBar.appendChild(b);
    });
    dl.hidden = own;
    mine.hidden = !own;
    showSize();
  };
  body.append(srcBar, dl, mine, pageNote, form);
  body.appendChild(el("p", "small muted", "會安裝云碩驗證過的Strata版本與這台顯示卡用的引擎，裝好後接上欄位並啟動。"
    + "下載中斷或取消後，再按「繼續安裝」會從斷掉的地方接著下載。載入失敗會整組換回原本的模型。"));
  const prog = el("div");
  body.appendChild(prog);
  const head = el("p", "note");
  const bar = el("div", "bar thin");
  const fill = el("div", "seg");
  bar.appendChild(fill);
  const dlLine = el("p", "small mono");
  const warn = el("p", "note warn");
  const log = el("pre", "log build-log");
  const closeBtn = ov.querySelector(".actions .btn");
  const label = (j) => ({ running: `${j.update_from ? "更新中" : "安裝中"}：${j.phase || ""}${j.step ? "（" + j.step + "）" : ""}`,
    done: `裝好了：欄位 ${j.slot} 已改用 Strata ${j.tag || ""}（${j.model || ""}）`, failed: `沒有完成：${j.error || ""}`,
    cancelled: j.error || "已取消", interrupted: j.error })[j.state] || "";
  const draw = (j, running) => {
    startBtn.hidden = running;
    cancelBtn.hidden = !running;
    ups.hidden = running || (j.state === "done" && !!j.update_from);
    body.querySelectorAll("select,input,.tabbar button").forEach((x) => { x.disabled = running; });
    startBtn.textContent = j.resumable && ["failed", "cancelled", "interrupted"].includes(j.state) ? "繼續安裝" : j.state === "done" ? "再裝一顆" : "開始安裝";
    if (closeBtn) {
      closeBtn.textContent = j.state === "done" ? "完成" : "關閉";
      closeBtn.className = "btn" + (j.state === "done" ? " primary" : "");
    }
    if (!j.state || j.state === "none") { prog.hidden = true; return; }
    prog.hidden = false;
    if (!prog.firstChild) prog.append(head, warn, bar, dlLine, log);
    head.className = "note " + (j.state === "done" ? "ok" : j.state === "running" ? "" : "bad");
    head.textContent = label(j);
    warn.textContent = (j.warnings || []).join("；");
    warn.hidden = !warn.textContent;
    const d = j.download;
    bar.hidden = !(running && d && d.total);
    if (d && d.total) fill.style.width = `${d.pct || 0}%`;
    dlLine.textContent = running && d && d.total ? `${d.label}　${fmt(d.done / 1073741824, 1)} / ${fmt(d.total / 1073741824, 1)} GiB（${d.pct || 0}%）` : "";
    const atEnd = log.scrollTop + log.clientHeight >= log.scrollHeight - 4;
    log.textContent = (j.log_tail || []).join("\n") || "（還沒有輸出）";
    if (atEnd) log.scrollTop = log.scrollHeight;
  };
  const startBtn = formButton(ov, "開始安裝", "primary", () => {
    if (own && !fPath.value.trim()) { toast("先挑一個檔，或填完整路徑", "bad"); return undefined; }
    return run("install", { ...(own ? { path: fPath.value.trim(), label: fName.value.trim() } : { family: fFam.value, model: fSize.value }),
      context: Number(fCtx.value), vision: fVis.value, slot: fSlot.value }, "開始安裝 Strata，可以關掉這個視窗，之後再回來看進度");
  });
  const cancelBtn = formButton(ov, "取消安裝", "danger", () => run("install/cancel", {}));
  const job = r.install || {};
  const back = job.state !== "done" && families.some((f) => f.id === job.family);      // 上次沒裝完：選項回到上次選的，按「繼續安裝」接著下載
  if (back) fFam.value = job.family;
  if (job.state !== "done" && (back || own)) {
    fCtx.value = String(job.context); fVis.value = job.vision;
    if ([...fSlot.options].some((o) => o.value === job.target)) fSlot.value = job.target;
  }
  showFam(fFam.value, back && !own ? job.model : undefined);
  setSrc(own);
  draw(job, job.state === "running");
  async function poll() {
    if (!ov.isConnected) return;
    let j;
    try { j = await api(`/api/node/${nid}/strata/install/progress`); } catch (_) { setTimeout(poll, 3000); return; }
    if (!ov.isConnected) return;
    const running = j.state === "running";
    draw(j, running);
    if (running) setTimeout(poll, 3000);
    else {
      if (S.rec) delete S.rec[nid];
      onDone?.(j);
    }
  }
  if (job.state === "running") setTimeout(poll, 3000);
}
const ACCEL_LABEL = { auto: "自動挑選（建議）", cuda: "NVIDIA CUDA", vulkan: "Vulkan（NVIDIA、AMD、Intel都能用）", cpu: "只用CPU" };
async function openEngineBuild(nid, kind = "llama", onDone, opts = {}) {
  const n = S.fleet.nodes.find((x) => x.id === nid);
  const eng = ENGINE[kind];
  const body = el("div");
  loading(body);
  const ov = modal({ title: `${n?.name || ""} 安裝 ${eng.name}`, bodyNode: body });
  ov.querySelector(".modal").classList.add("wide");
  let b;
  try { b = await api(`/api/node/${nid}/${kind}/build`); } catch (ex) { errNote(body, ex.message); return; }
  body.textContent = "";
  const pre = b.prereqs;
  // macOS、Windows 與實測過的 Linux 機型下載官方預編譯版（幾分鐘）；其他 Linux 在這台編譯（CUDA／ROCm 跟著這台的驅動走）
  const dl = pre.mode === "prebuilt";
  const verb = dl ? "安裝" : "編譯";
  if (!dl) {
    body.appendChild(el("p", "small muted", `會下載 ${eng.name} 最新的正式版、在這台編譯 ${eng.exe}。加速方式：${{ cuda: "NVIDIA CUDA", hip: "AMD ROCm", vulkan: "Vulkan（Intel／AMD）", cpu: "只用 CPU" }[pre.backend] || pre.backend}。`));
  }
  if (opts.minBuild) body.appendChild(el("p", "note", `這顆模型需要b${opts.minBuild}以後的版本；驗證過的版本還不夠新時，會改抓官方最新版。`));
  if ((b.accels || []).length) {
    const acc = selectInput(b.accels.map((k) => [k, ACCEL_LABEL[k]]), b.accel);
    acc.disabled = b.running;
    acc.onchange = async (e) => {
      acc.disabled = true;
      try { await api(`/api/node/${nid}/engine/accel`, { method: "POST", body: { accel: e.target.value } }); } catch (ex) { toast(ex.message, "bad"); acc.disabled = false; acc.value = b.accel; return; }
      ov.remove();
      openEngineBuild(nid, kind, onDone, opts);
    };
    body.appendChild(fieldBox("加速方式", acc, "平常用自動就好。自動選的跑不起來，或是沒有輸出畫面的NVIDIA礦卡認不到時，再自己指定；選好之後按安裝，下次啟動模型就用它。"));
  }
  if (b.other) body.appendChild(el("p", "note warn", `這台正在安裝 ${ENGINE[b.other].name}，等它裝完才能裝這個（同時編兩個會把記憶體吃光）。`));
  pre.notes.forEach((t) => body.appendChild(el("p", "note", t)));
  if (!dl) body.appendChild(el("p", "small", "編譯工具：" + Object.entries(pre.tools).map(([k, v]) => `${k} ${v ? "有" : "缺"}`).join("、")));
  if (pre.missing.length) {
    body.appendChild(el("p", "note bad", "這台缺少編譯工具，要先請 IT 用有 sudo 權限的帳號裝好（網頁不代裝系統套件）："));
    body.appendChild(copyRow("請 IT 執行", pre.apt));
  }
  if (b.installed.length) body.appendChild(el("p", "small muted", `已經有的 ${eng.exe}：` + b.installed.map((x) => `${x.path}（${x.build ? "build " + x.build + "・" : ""}${x.backend}）`).join("、")));
  const prog = el("div");
  body.appendChild(prog);
  const head = el("p", "note");
  const log = el("pre", "log build-log");
  const closeBtn = ov.querySelector(".actions .btn");          // 視窗本身的「取消」：裝好之後改成「完成」
  const draw = (j, tail, running) => {
    prog.textContent = "";
    // 按鈕的顯示在最前面處理：還沒裝過（沒有狀態）時也不能出現「取消安裝」
    startBtn.hidden = running;
    startBtn.className = "btn " + (j.state === "done" ? "" : "primary");
    cancelBtn.hidden = !running;
    imp.hidden = running || j.state === "done";
    if (closeBtn) {
      closeBtn.textContent = j.state === "done" ? "完成" : "取消";
      closeBtn.className = "btn" + (j.state === "done" ? " primary" : "");
    }
    if (!j.state) return;
    const v = j.mode === "import" ? "匯入" : verb;
    const label = { running: `${v}中：${j.phase}`, done: `裝好了：${j.exe}`, failed: `失敗：${j.error || ""}`, cancelled: "已取消",
      paused: j.error, interrupted: j.error }[j.state] || j.state;
    head.className = "note " + (j.state === "done" ? "ok" : j.state === "running" ? "" : j.state === "paused" ? "warn" : "bad");
    head.textContent = `${j.tag || ""}　${label}`;
    prog.appendChild(head);
    if (j.fallback) prog.appendChild(el("p", "note warn", j.fallback));
    if (j.state === "done") prog.appendChild(el("p", "small muted", kind === "sd" ? "裝好了。回模型庫的「畫圖與影片」下載一顆模型就能產圖。"
      : "裝好了，按「完成」回去，接著到「模型 › 推薦模型」下載一顆。"));
    log.textContent = (tail || []).join("\n") || "（還沒有輸出）";
    // 裝好之後下載記錄收進「詳細記錄」，畫面只留結果
    if (j.state === "done") {
      const det = el("details", "build-detail");
      det.appendChild(el("summary", "small muted", "詳細記錄"));
      det.appendChild(log);
      prog.appendChild(det);
    } else prog.appendChild(log);
    log.scrollTop = log.scrollHeight;
    // 預編譯版下載中可以暫停；暫停或下載到一半失敗，再按會從斷掉的位置接著下載
    const dlNow = running && j.mode === "prebuilt" && j.phase === "下載";
    cancelBtn.textContent = dlNow ? "暫停下載" : `取消${v}`;
    if (dl) startBtn.textContent = j.state === "paused" || (j.state === "failed" && j.resumable) ? "繼續下載"
      : j.state === "done" ? "更新到最新版" : startLabel;
  };
  const startLabel = dl ? "一鍵安裝（下載幾十到幾百 MB）" : "開始編譯（約 10～30 分鐘）";
  const startBtn = formButton(ov, startLabel, "primary", async () => {
    try { await api(`/api/node/${nid}/${kind}/build`, { method: "POST", body: opts.minBuild ? { min_build: opts.minBuild } : {} }); } catch (ex) { errNote(prog, ex.message); return; }
    toast(`開始${verb}，可以關掉這個視窗，之後再回來看進度`, "ok");
    poll();
  });
  startBtn.disabled = pre.missing.length > 0 || !!b.other;
  startBtn.title = pre.missing.length ? "先請 IT 裝好編譯工具" : dl ? "" : "編譯會用掉一半的 CPU 核心，正在跑的模型可能變慢";
  const cancelBtn = formButton(ov, `取消${verb}`, "danger", async () => {
    try { await api(`/api/node/${nid}/${kind}/build/cancel`, { method: "POST", body: {} }); } catch (ex) { toast(ex.message, "bad"); }
  });
  const imp = engineImportBox(nid, kind, eng, () => poll());
  if (opts.importOpen) imp.open = true;           // 執行頁按「匯入安裝包」進來：直接展開匯入那一段
  body.appendChild(imp);
  draw(b.job, b.log_tail, b.running);
  // 進行中每 3 秒只換掉狀態與記錄的文字，不重畫整個視窗
  async function poll() {
    if (!ov.isConnected) return;
    let r;
    try { r = await api(`/api/node/${nid}/${kind}/build/progress`); } catch (_) { setTimeout(poll, 3000); return; }
    if (!ov.isConnected) return;
    draw(r.job, r.log_tail, r.running);
    if (r.running) setTimeout(poll, 3000);
    else {
      if (S.minfo) delete S.minfo[nid];
      onDone?.(r.job);
    }
  }
  if (b.running) setTimeout(poll, 3000);
}

/* 手動匯入安裝包：不能連外的機器，在別台電腦下載官方的壓縮檔，從這裡送上去裝。分塊送、可以暫停與續傳。 */
function engineImportBox(nid, kind, eng, onStart) {
  const box = el("details", "eng-import");
  box.appendChild(el("summary", null, "這台不能連外？改成手動匯入安裝包"));
  box.appendChild(el("p", "small muted", `在能上網的電腦到 ${eng.name} 官方 GitHub 的版本頁，下載這台系統與顯示卡用的壓縮檔`
    + `（.zip 或 .tar.gz），在這裡選檔送上去。檔案旁邊的 sha256 一併貼上，送齊後會核對，對不上就不裝。`));
  const fFile = el("input");
  fFile.type = "file";
  fFile.accept = ".zip,.gz,.tgz";
  const fSha = textInput("", "選填，64 個字元");
  const form = el("div", "form-row");
  form.append(fieldBox("安裝包", fFile), fieldBox("官方的 sha256", fSha, "不確定就留空，裝完會把算出來的值寫在記錄裡，請自己核對"));
  const line = el("p", "small mono");
  const bar = el("div", "bar thin");
  const fill = el("div", "seg");
  bar.appendChild(fill);
  bar.hidden = true;
  const goB = el("button", "btn primary", "送上去並安裝");
  const stopB = el("button", "btn sm", "暫停");
  stopB.hidden = true;
  const row = el("div", "slot-actions");
  row.append(goB, stopB);
  box.append(form, row, bar, line);
  let ctl = null;
  stopB.onclick = () => ctl?.abort();
  goB.onclick = async () => {
    const f = fFile.files[0];
    if (!f) { line.textContent = "先選安裝包"; return; }
    if (!/\.(zip|tar\.gz|tgz)$/i.test(f.name)) { line.textContent = "只收 .zip、.tar.gz、.tgz"; return; }
    const sha = fSha.value.trim().toLowerCase();
    if (sha && !/^[0-9a-f]{64}$/.test(sha)) { line.textContent = "sha256 要是 64 個十六進位字元"; return; }
    const name = f.name.replace(/[^\w.+-]+/g, "-").replace(/^[^A-Za-z0-9]+/, "");
    ctl = new AbortController();
    goB.disabled = true; stopB.hidden = false; bar.hidden = false;
    try {
      // 伺服器上同名的舊包（上次裝失敗留下的）一律換掉；送到一半的，開頭一樣才接著送，不一樣就從頭送
      const st = await api(`/api/node/${nid}/${kind}/import/status`, { method: "POST", body: { name } });
      let off = st.received || 0;
      if (st.exists || (off && (off > f.size || st.head_sha256 !== await sha256Hex(f.slice(0, Math.min(off, 4 * 1024 * 1024)))))) {
        await api(`/api/node/${nid}/${kind}/import/cancel`, { method: "POST", body: { name } });
        off = 0;
      }
      const CH = 32 * 1024 * 1024;
      while (off < f.size) {
        const res = await fetch(`/api/node/${nid}/${kind}/import?` + new URLSearchParams({ name, offset: off, total: f.size }), {
          method: "POST", body: f.slice(off, Math.min(off + CH, f.size)), signal: ctl.signal, credentials: "same-origin",
          headers: { "Content-Type": "application/octet-stream", "X-XConsole-Upload": "1" } });
        const r = await res.json().catch(() => ({}));
        if (res.status === 409 && r.received !== undefined) { off = r.received; continue; }
        if (!res.ok) throw new Error(r.error || `伺服器回 ${res.status}`);
        off = r.received;
        const pct = Math.floor((off / f.size) * 100);
        fill.style.width = pct + "%";
        line.textContent = `${f.name}　${fmt(off / 1048576, 0)} / ${fmt(f.size / 1048576, 0)} MB（${pct}%）`;
      }
      await api(`/api/node/${nid}/${kind}/import/install`, { method: "POST", body: { name, sha256: sha } });
      line.textContent = "送齊了，正在核對、解壓縮、試跑；進度看上面";
      onStart?.();
    } catch (ex) {
      line.textContent = ex.name === "AbortError" ? "已暫停；再按一次會從斷掉的地方接著送" : "匯入失敗：" + ex.message;
    } finally {
      goB.disabled = false; stopB.hidden = true;
    }
  };
  return box;
}

function machineSteps(n, info) {
  const st = n.state;
  const steps = [
    { t: "確認記憶體架構", why: "准入試算照這個算；選錯會放行一個會把整台拖死的載入",
      done: info.settings.confirmed || info.settings.memory_model === info.detect.memory_model,
      go: ["這台的設定", () => openMachineSettings(n.id)] },
    { t: "新增欄位", why: "一格放一個模型或服務；欄位決定角色、埠與記憶體預估",
      done: st.slots.length > 0, go: ["新增欄位", () => openSlotEditor(n, null)] },
    { t: "確認模型存放與 llama.cpp", why: "GGUF 模型放在存放區、靠 llama.cpp 跑；要找得到編好的 llama-server",
      done: !!info.effective.llama_server,
      go: info.effective.llama_server ? ["這台的設定", () => openMachineSettings(n.id)] : ["編譯 llama.cpp", () => openEngineBuild(n.id)] },
    { t: "放入模型", why: "到模型庫下載或手動放入，再到空欄位按「放入」",
      done: st.slots.some((x) => x.unit), go: ["到模型庫", () => go("lib:" + n.id)] },
    { t: "到 API 串接實測", why: "換完模型會自動帶過去；按「實測一次」確認 IDE 連得上", done: false, optional: true,
      go: ["到 API 串接", () => go("apis")] },
  ];
  const first = steps.findIndex((x) => !x.done && !x.optional);
  steps.forEach((x, i) => { x.state = x.done ? "done" : x.optional ? "skip" : i === first ? "now" : "blocked"; });
  return steps;
}

/* ---------------------------------------------------------------- 主迴圈 */

// 自動更新時只換內容有變的元素：沒變的原封不動（背景光暈的動畫不重播、按鈕不閃）。
// 子元素數量或種類對不上、或元素裡直接夾著文字，就整個換掉，不去猜怎麼對應。
// 留下來的元素：屬性換成新的（長條寬度這類只改 style 的），事件處理也換成新的
// （按鈕的 onclick 抓著當時的資料，留舊的會用到過期的值，例如改名後再按一次改名帶出舊名稱）。
const SWAP_HANDLERS = ["onclick", "onchange", "oninput", "onkeydown", "onsubmit", "ondragstart", "ondragend", "ondragover", "ondragleave", "ondrop"];
function swapChanged(oldEl, newEl) {
  const a = [...oldEl.children], b = [...newEl.children];   // 先拍下來：換掉時新元素會被搬走，活的清單會縮
  const same = oldEl.outerHTML === newEl.outerHTML;
  const pure = (x) => x.childNodes.length === x.children.length;
  if (!same && (oldEl.tagName !== newEl.tagName || !a.length || a.length !== b.length || !pure(oldEl) || !pure(newEl))) {
    oldEl.replaceWith(newEl);
    return;
  }
  if (!same) {
    // style 要走 CSSOM：CSP 不准 style 屬性，setAttribute("style") 寫得進去但瀏覽器不套用
    [...oldEl.attributes].forEach((at) => { if (at.name !== "style" && !newEl.hasAttribute(at.name)) oldEl.removeAttribute(at.name); });
    [...newEl.attributes].forEach((at) => { if (at.name !== "style" && oldEl.getAttribute(at.name) !== at.value) oldEl.setAttribute(at.name, at.value); });
    if (oldEl.style.cssText !== newEl.style.cssText) oldEl.style.cssText = newEl.style.cssText;
  }
  SWAP_HANDLERS.forEach((h) => { if (oldEl[h] !== newEl[h]) oldEl[h] = newEl[h]; });
  a.forEach((x, i) => swapChanged(x, b[i]));
}

// 資料更新造成的重畫：不播動畫、捲動位置不動。使用者按導覽切頁才走 render()。
function quietRender() {
  const y = window.scrollY;
  S.quiet = true;
  try { render(); } finally { S.quiet = false; }
  if (window.scrollY !== y) window.scrollTo(0, y);
}

async function refresh() {
  try {
    S.fleet = await api("/api/fleet");
    await loadSignals();
    S.lastOk = Date.now();
    crashNotify();
    if (typeof checkAgentNotices === "function") checkAgentNotices();   // 不等它：通知慢一點沒關係，別卡住畫面更新
    checkWatching();
    $("#live").hidden = true;
    // 設定頁與記錄頁有表單或捲到一半的內容，自動更新時不重畫，否則選好的檔案、打到一半的密碼會蒸發
    // API 串接頁也一樣：有表單、有實測結果、剛產生的金鑰提示
    // 執行、Agent、畫圖、影片也一樣：有選到一半的設定、進行中的載入進度或任務，各自只更新自己那一塊
    // 剛登入的第一次一定整頁畫：使用者登入後直接落在對話頁，下面那條只換導覽列，頁面會一片空白
    if (S.firstPaint) {
      S.firstPaint = false;
      // 網址帶著哪一頁就開哪一頁；那一頁這個角色看不到，就從他的第一頁開始
      if (!openHash() && !pageDef(pageOf())) S.view = uiAreas()[0].items[0].id;
      render();
      return;
    }
    if (["settings", "apis", "chat", "kb", "models", "run", "agent", "team", "skills", "schedule", "away", "image", "voice", "video", "monitor"].includes(S.view) || S.view.startsWith("api:")) {
      renderNav();
      S.live?.();                // 有登記局部更新的頁（執行頁的狀態列）只換那一塊
    } else quietRender();
  } catch (ex) {
    $("#live").hidden = false;
  }
}

// 桌面版視窗開不出新視窗：開新視窗的連結改交給這台的預設瀏覽器
document.addEventListener("click", (e) => {
  const a = e.target.closest && e.target.closest('a[target="_blank"]');
  if (!a || e.defaultPrevented || !(S.me && S.me.app_window) || !/^https?:/i.test(a.href)) return;
  e.preventDefault();
  api("/api/desktop/open-url", { method: "POST", body: { url: a.href } })
    .catch((ex) => toast(`沒辦法打開瀏覽器：${ex.message}`, "bad"));
});

async function start() {
  $("#login").hidden = true;
  $("#app").hidden = false;
  S.upd = S.tls = null;                 // 換帳號登入（管理員登出、使用者登入）不能留著上一位的通知
  shellBlank();
  $("#sig-top").hidden = true;
  S.signals = S.mySig = S.mySigs = null;
  try { S.me = await api("/api/me"); } catch (_) { return; }
  if (S.me.must_change) { viewForcePassword(); return; }
  if (isAdmin() && S.me.activation && !S.me.activation.active && !S.actSkip) { viewActivation(); return; }
  loadChecking();
  await loadSession();
  checkUpdateNotice();
  S.firstPaint = true;
  // 企業版模組的畫面：模組有前端檔才載入（同源、CSP script-src 'self' 照舊）
  if (S.me.ent?.loaded && S.me.ent.static && !document.getElementById("ent-js")) {
    const sc = document.createElement("script");
    sc.id = "ent-js";
    sc.src = "/ent/static/main.js";
    document.head.appendChild(sc);
  }
  refresh();
  if (S.timer) clearInterval(S.timer);
  S.timer = setInterval(() => { if (!S.busy.size) refresh(); }, 15000);
}

$("#sig-top").onclick = openHelp;
loadBranding();

/* ---- 有新版要通知（只有管理員）：主控台啟動時與每天問一次GitHub；工作台與右上角的通知會列出來，
   每個版本第一次出現時跳一次彈窗列更新內容：跳過這個版本（記在主控台）／稍後／立即更新 */
const UPD_SEEN_KEY = "xconsole-update-seen";
async function checkUpdateNotice() {
  if (!isAdmin()) return;
  try { S.upd = await api("/api/update/notice"); } catch (_) { return; }
  // 主控台剛啟動、還沒問過 GitHub（啟動後約 30 秒才問）：一分鐘後再看一次，不用等下一輪
  if (!S.upd.checked) { clearTimeout(S.updRetry); S.updRetry = setTimeout(checkUpdateNotice, 60000); }
  renderNav();
  if (S.upd.show && lsGet(UPD_SEEN_KEY) !== S.upd.latest) {
    lsSet(UPD_SEEN_KEY, S.upd.latest);
    updateNoticeModal(S.upd);
  }
}
if (!S.updTimer) S.updTimer = setInterval(() => { if (S.me && isAdmin()) checkUpdateNotice(); }, 6 * 3600 * 1000);

function updateNoticeModal(n) {
  const d = el("div");
  d.appendChild(el("p", null, `有新版v${n.latest}（目前v${n.current}）${n.published ? "，" + new Date(n.published).toLocaleDateString(uiLocale()) + " 發布" : ""}。`));
  if (n.notes) {
    d.appendChild(el("h4", "pick-h", "更新內容"));
    const pre = el("pre", "code-pre small upd-notes");
    pre.textContent = n.notes;
    d.appendChild(pre);
  }
  d.appendChild(el("p", "small muted", n.desktop ? DESKTOP_UPDATE_NOTE
    : "立即更新會先備份目前的檔、核對sha256，換上新版後主控台重新啟動（大約十幾秒）。正在跑的模型不受影響。"));
  const ov = modal({ title: `有新版v${n.latest}`, bodyNode: d });
  const actions = ov.querySelector(".actions");
  actions.textContent = "";
  const skip = el("button", "btn", "跳過這個版本");
  skip.onclick = async () => {
    ov.remove();
    try { await api("/api/update/skip", { method: "POST", body: { version: n.latest } }); } catch (ex) { toast(ex.message, "bad"); return; }
    S.upd.show = false;
    renderNav();
    toast(`已跳過v${n.latest}；之後有更新的版本會再通知，或到「設定 › 版本與更新」手動檢查`, "ok");
  };
  const later = el("button", "btn", "稍後");
  later.onclick = () => ov.remove();
  const now = el("button", "btn primary", "立即更新");
  now.onclick = () => { ov.remove(); S.updateNow = n.latest; S.settingsTab = "update"; go("settings"); };
  actions.append(skip, el("span", "spacer"), later, now);
}

// 手動按重新整理：執行與模型頁沒有打到一半的字，直接重畫整頁拿最新狀態；其他頁照自動更新的規則
$("#refresh").addEventListener("click", async () => {
  closePops();
  await refresh();
  if (S.view === "run" || (S.view === "models" && S.libTab !== "hf")) render();
});

$("#theme").addEventListener("click", () => { closePops(); openLook($("#who")); });
applyTheme();
applyTone();
applyZoom();
darkQuery?.addEventListener?.("change", () => { if (themePref() === "system") applyTheme(); });
// 應用程式視窗沒有瀏覽器的全螢幕鍵：F11由頁面自己切
document.addEventListener("keydown", (e) => {
  if (e.key === "F11" && S.appWindow && !e.repeat) { e.preventDefault(); toggleFullscreen(); }
});

// 頂列玻璃化：捲動超過 20px 就加深
window.addEventListener("scroll", () => {
  const sc = window.scrollY > 20;
  const tb = $("#topbar");
  if (sc) tb.setAttribute("data-scrolled", ""); else tb.removeAttribute("data-scrolled");
}, { passive: true });

// 等全部程式檔都載完才開始：登入狀態回得比後面的檔案快時，會用到還沒定義的函式
document.addEventListener("DOMContentLoaded", async () => {
  await i18nInit();                          // 選了別的語言就先載字典，畫面一出來就是那個語言
  ["langpick-top", "langpick-login"].forEach((id) => { const h = document.getElementById(id); if (h) h.appendChild(i18nPicker()); });
  // xConsole 應用程式開的視窗：鑰匙放在網址 # 後面（不會送到伺服器），換成登入後馬上從網址拿掉
  const dk = location.hash.match(/^#desktop=([\w-]{32,128})$/);
  if (dk) {
    history.replaceState(null, "", location.pathname);
    try { await api("/api/desktop/enter", { method: "POST", body: { key: dk[1] } }); } catch (_) { /* 失敗就走一般登入 */ }
  }
  try {
    await api("/api/me");
    start();
  } catch (_) {
    showLogin();
  }
  i18nStart();
});
