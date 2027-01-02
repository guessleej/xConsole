/* 殼層：頂列只放大區、左側把這一區的頁照操作先後分成編號步驟、每頁的頁首、搜尋、通知、頭像選單。
   動線與每一區放什麼見 docs/WORKFLOW.md。頁面內容由各view函式畫在#main；這裡只管「現在在哪一頁、下一步去哪」。
   renderNav()每15秒會跟著自動更新跑一次：節點只在換頁時重建，其餘只改有變的字。 */

const UI_ICON = {
  home: '<path d="M3 10.5 12 3l9 7.5V20a1 1 0 0 1-1 1h-5v-6H9v6H4a1 1 0 0 1-1-1Z"/>',
  server: '<rect x="3" y="4" width="18" height="7" rx="2"/><rect x="3" y="13" width="18" height="7" rx="2"/><path d="M7 7.5h.01M7 16.5h.01"/>',
  pulse: '<path d="M22 12h-4l-3 9L9 3l-3 9H2"/>',
  chip: '<rect x="6" y="6" width="12" height="12" rx="2"/><path d="M9 2v4M15 2v4M9 18v4M15 18v4M2 9h4M2 15h4M18 9h4M18 15h4"/>',
  star: '<path d="m12 3 2.7 5.6 6.1.9-4.4 4.3 1 6.1-5.4-2.9-5.4 2.9 1-6.1L3.2 9.5l6.1-.9Z"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.8-3.8"/>',
  box: '<path d="m21 8-9-5-9 5v8l9 5 9-5ZM3 8l9 5 9-5M12 13v8"/>',
  play: '<path d="M7 4.5v15l12-7.5Z"/>',
  link: '<path d="M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.7 1.7M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.7-1.7"/>',
  grid: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',
  disk: '<ellipse cx="12" cy="5" rx="8" ry="3"/><path d="M4 5v14c0 1.7 3.6 3 8 3s8-1.3 8-3V5M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3"/>',
  book: '<path d="M4 5a2 2 0 0 1 2-2h13v15H6a2 2 0 0 0-2 2ZM4 20a2 2 0 0 0 2 2h13v-4M8 7h7M8 11h5"/>',
  chat: '<path d="M21 12a8 8 0 0 1-8 8H4l2-3a8 8 0 1 1 15-5Z"/>',
  bot: '<rect x="4" y="8" width="16" height="12" rx="3"/><path d="M12 8V4M9 13h.01M15 13h.01M9 17h6"/>',
  phone: '<rect x="6" y="2" width="12" height="20" rx="3"/><path d="M11 18h2"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  image: '<rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="9" cy="10" r="1.8"/><path d="m21 16-5-5-9 9"/>',
  canvas: '<path d="M4 8V4h4M20 8V4h-4M4 16v4h4M20 16v4h-4"/><rect x="8" y="8" width="8" height="8" rx="1"/>',
  video: '<rect x="2" y="6" width="14" height="12" rx="2"/><path d="m16 11 6-4v10l-6-4"/>',
  wave: '<path d="M4 10v4M8 6v12M12 3v18M16 7v10M20 10v4"/>',
  film: '<rect x="3" y="4" width="18" height="16" rx="2"/><path d="M8 4v16M16 4v16M3 9h5M3 15h5M16 9h5M16 15h5"/>',
  mic: '<rect x="9" y="2" width="6" height="12" rx="3"/><path d="M5 11a7 7 0 0 0 14 0M12 18v4"/>',
  users: '<circle cx="9" cy="8" r="4"/><path d="M2 21a7 7 0 0 1 14 0M16 4a4 4 0 0 1 0 8M22 21a7 7 0 0 0-5-6.7"/>',
  user: '<circle cx="12" cy="8" r="4"/><path d="M5 21a7 7 0 0 1 14 0"/>',
  key: '<circle cx="8" cy="15" r="5"/><path d="m11.5 11.5 9-9M17 6l3 3M14 9l2 2"/>',
  lock: '<rect x="5" y="11" width="14" height="10" rx="2"/><path d="M8 11V7a4 4 0 0 1 8 0v4"/>',
  plug: '<path d="M9 2v6M15 2v6M6 8h12v4a6 6 0 0 1-12 0ZM12 18v4"/>',
  refresh: '<path d="M21 12a9 9 0 1 1-2.6-6.4M21 3v6h-6"/>',
  flag: '<path d="M4 22V4h13l-2 4 2 4H4"/>',
  report: '<path d="M4 20V10M10 20V4M16 20v-7M22 20H2"/>',
  log: '<path d="M6 2h9l5 5v15H6ZM14 2v6h6M9 13h7M9 17h7"/>',
  copy: '<rect x="8" y="8" width="13" height="13" rx="2"/><path d="M16 8V5a2 2 0 0 0-2-2H5a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h3"/>',
  brush: '<path d="M14 4l6 6-9 9H5v-6ZM12 6l6 6"/>',
  warn: '<path d="M12 9v4M12 17h.01M10.3 3.9 2 18a2 2 0 0 0 1.7 3h16.6a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0Z"/>',
  check: '<path d="M5 12.5l4.5 4.5L19 7.5"/>',
  right: '<path d="M9 6l6 6-6 6"/>',
  down: '<path d="M6 9l6 6 6-6"/>',
};
function uiIcon(name) {
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  s.setAttribute("viewBox", "0 0 24 24");
  s.setAttribute("class", "ui-i");
  s.setAttribute("aria-hidden", "true");
  s.innerHTML = UI_ICON[name] || UI_ICON.box;
  return s;
}

// 原文記在節點上：英日韓介面的字會被翻譯程式換掉，拿畫面上的字比對會以為每次都有變
function setText(n, v) { if (n._t !== v) { n._t = v; n.textContent = v; } }

/* ---------------------------------------------------------------- 有哪些頁、怎麼分區 */

const ADVANCED = "進階";
const PAGES = {
  home: { t: "工作台", why: "等你處理的事，和現在的狀況", i: "home" },
  one: { t: "這台機器", why: "現在跑什麼、還剩多少記憶體", i: "server" },
  monitor: { t: "監測", why: "每2秒更新一次，只看不改設定", i: "pulse" },
  mhome: { t: "模型總覽", why: "這台跑得動多大的模型", i: "home" },
  engine: { t: "推理引擎", why: "模型要靠它才跑得起來，一鍵安裝", i: "chip" },
  rec: { t: "推薦模型", why: "照這台的記憶體挑好，標了速度與放不放得下", i: "star" },
  hf: { t: "搜尋 Hugging Face", why: "推薦清單裡沒有的，到這裡找", i: "search" },
  run: { t: "執行模型", why: "選一顆已下載的模型，看放不放得下，再按啟動", i: "play" },
  installed: { t: "已安裝的模型", why: "看佔多少空間、換上或移除", i: "box" },
  apis: { t: "API 串接", why: "讓程式編輯器與其他系統也能用這台的模型", i: "link" },
  slots: { t: "角色欄位", why: "一台同時跑好幾個模型時，各自放在哪一格", i: "grid" },
  store: { t: "存放區", why: "模型檔放在哪顆硬碟、還剩多少", i: "disk" },
  chat: { t: "對話", why: "跟模型聊天、附檔、畫圖", i: "chat" },
  kb: { t: "知識庫", why: "放進自己的檔案，提問時先查再答、附出處", i: "book" },
  agent: { t: "Agent任務", why: "交代一件事，它自己規劃、寫檔、跑指令", i: "bot" },
  team: { t: "專家與團隊", why: "換做事方式：找一位專家，或讓幾位輪流做", i: "users" },
  skills: { t: "技能", why: "教Agent固定的做法，一鍵裝好或自己寫", i: "book" },
  schedule: { t: "定時任務", why: "到時間自動叫模型做一件事，結果存成對話或推送到手機", i: "clock" },
  away: { t: "手機與Telegram", why: "離開座位也能看進度、按允許、接著交代", i: "phone" },
  sd: { t: "畫圖與影片模型", why: "先下載一顆，畫圖與影片才做得出來", i: "box" },
  image: { t: "畫圖", why: "寫一句描述就產出圖", i: "image" },
  canvas: { t: "畫布", why: "把圖擺在一起，選幾張當參考接著改", i: "canvas" },
  voice: { t: "做語音", why: "錄音轉文字、文字念成語音、複製聲音", i: "wave" },
  video: { t: "生成影片", why: "寫一句描述，或從一張圖往下演", i: "video" },
  lipsync: { t: "對口型影片", why: "讓照片裡的人跟著聲音對嘴", i: "mic" },
  remake: { t: "仿拍影片", why: "照一段影片的分鏡，換成你的主題重拍", i: "film" },
  "set:overview": { t: "設定總覽", why: "照左邊的編號，一步一步做", i: "home" },
  "set:machines": { t: "機器", why: "加一台、改名稱與位址、停用或移除", i: "server" },
  "set:groups": { t: "群組", why: "同一組的機器一起換模型、套同一份設定", i: "users" },
  "set:license": { t: "金鑰與授權", why: "試用到什麼時候、輸入正式金鑰", i: "key" },
  "set:tls": { t: "HTTPS 與憑證", why: "換憑證不必找工程師、不必重開機", i: "lock" },
  "set:account": { t: "帳號與安全", why: "改密碼、看登入紀錄、別台電腦能不能連進來", i: "user" },
  "set:users": { t: "使用者帳號", why: "每個人一個帳號，只看得到自己的對話", i: "users" },
  "set:providers": { t: "第三方 API", why: "接雲端的模型，以及選聯網搜尋用的服務", i: "plug" },
  "set:mcp": { t: "MCP服務", why: "讓模型能呼叫外部的工具", i: "link" },
  "set:update": { t: "版本與更新", why: "看現在是哪一版、換新版、換回上一版", i: "refresh" },
  "set:issues": { t: "問題回報", why: "看大家回報的問題、回覆與改進度", i: "flag" },
  "set:report": { t: "使用報告", why: "多少人在用、設備有沒有用到，給主管看的月報", i: "report" },
  "set:logs": { t: "記錄", why: "模型服務的輸出與誰做過什麼", i: "log" },
  "set:data": { t: "資料放在哪", why: "硬碟快滿了，把對話與記錄搬到別的磁碟", i: "disk" },
  "set:mirror": { t: "內部鏡像", why: "機器不必每台都連外網下載模型", i: "copy" },
  "set:brand": { t: "品牌與外觀", why: "換單位名稱、系統名稱與 Logo", i: "brush" },
  "set:modules": { t: "企業版模組", why: "上傳云碩提供的模組套件", i: "box" },
  mykeys: { t: "API 金鑰", why: "在程式編輯器裡用這台的模型", i: "key" },
  account: { t: "我的帳號", why: "改密碼、看自己回報過的問題", i: "user" },
};
const page = (id, section, opt) => ({ id, section: section || "", ...(PAGES[id] || {}), ...opt });

const multiNode = () => (S.fleet?.nodes || []).length > 1;

// 照角色給大區，最多六個；順序是實際使用的先後。menu：不放頂列，收在頭像選單
function uiAreas() {
  const admin = isAdmin(), role = myRole();
  const desk = { id: "desk", label: "工作台", items: [page("home"), ...(multiNode() ? [page("one")] : []), page("monitor")] };
  const chat = { id: "chat", label: "對話", items: [page("chat"), page("kb")] };
  const agent = { id: "agent", label: "Agent", items: [page("agent", "交代工作"), page("team", "挑幫手與技能"), page("skills", "挑幫手與技能"),
    page("schedule", "排定時間做"), page("away", "離開座位也能管")] };
  const create = { id: "create", label: "創作", items: [...(admin ? [page("sd", "準備模型")] : []),
    page("image", "畫圖"), page("canvas", "畫圖"), page("voice", "做語音"), page("video", "做影片"), page("lipsync", "做影片"), page("remake", "做影片")] };
  const me = { id: "me", label: "個人", menu: true, items: [page("mykeys"), page("account")] };
  if (role === "user") return [chat, agent, create, me];
  if (!admin) {
    return [desk, { id: "model", label: "模型", items: [page("run")] }, chat, agent, create,
      { id: "set", label: "群組", items: [page("set:groups")] }, me];
  }
  const model = { id: "model", label: "模型", setup: true, items: [page("mhome"),
    page("engine", "裝推理引擎"),
    page("rec", "下載模型"), page("hf", "下載模型", { optional: true }),
    page("run", "啟動模型", { needs: ["engine", "rec"] }), page("installed", "啟動模型", { optional: true }),
    page("apis", "給其他程式用", { optional: true }),
    page("slots", ADVANCED), page("store", ADVANCED)] };
  const ent = ENT_PAGES.map((p) => ({ id: "set:" + p.key, section: "企業版功能", t: p.label, why: "企業版模組提供的功能", i: "grid" }));
  const set = { id: "set", label: "設定", setup: true, items: S.appWindow
    ? [page("set:overview"), page("set:license", "金鑰與帳號"), page("set:account", "金鑰與帳號"),
      page("set:providers", "接外部服務", { optional: true }), page("set:mcp", "接外部服務", { optional: true }),
      page("set:update", "日常維護"), page("set:data", "日常維護"), page("set:logs", "日常維護"), ...(S.lanOn ? [page("set:tls", ADVANCED)] : [])]
    : [page("set:overview"), page("set:machines", "加入機器"), page("set:groups", "加入機器", { optional: true }),
      page("set:license", "設好安全"), page("set:tls", "設好安全"), page("set:account", "設好安全"),
      page("set:users", "開帳號", { optional: true }),
      page("set:providers", "接外部服務", { optional: true }), page("set:mcp", "接外部服務", { optional: true }),
      page("set:update", "日常維護"), page("set:data", "日常維護"), page("set:issues", "日常維護"), page("set:report", "日常維護"), page("set:logs", "日常維護"), ...ent,
      page("set:mirror", ADVANCED), page("set:brand", ADVANCED), page("set:modules", ADVANCED)] };
  return [desk, model, chat, agent, create, set];
}
const pageDef = (id) => uiAreas().flatMap((a) => a.items).find((p) => p.id === id) || null;
const areaOf = (id, areas) => (areas || uiAreas()).find((a) => a.items.some((p) => p.id === id)) || null;

// S.view＋各頁自己記的子狀態 → 左側的哪一頁
function pageOf(v = S.view) {
  if (v === "home" || v === "overview") return homeAll() || !multiNode() ? "home" : "one";
  if (v.startsWith("group:")) return "home";
  if (v === "models" || v.startsWith("lib:")) return LIB_PAGES.includes(S.libTab) ? S.libTab : "rec";
  if (v.startsWith("node:")) return "slots";
  if (v.startsWith("api:")) return "apis";
  if (v === "image") return lsGet("xc.sdMode") === "canvas" && (S.createSrc || lsGet("xc.createSrc")) !== "comfy" ? "canvas" : "image";
  if (v === "video") { const t = S.vidTab || lsGet("xc.vidTab"); return ["lipsync", "remake"].includes(t) ? t : "video"; }
  if (v === "settings") {
    const tab = settingsTab();
    return tab === "engine" ? "engine" : tab === "me" ? "account" : "set:" + tab;
  }
  return v;
}

const LIB_PAGES = ["rec", "installed", "sd", "hf", "store"];
// 把這一頁的子狀態（模型頁的哪一塊、設定的哪一項…）擺好，回要畫的view
function viewOf(id) {
  if (LIB_PAGES.includes(id)) { S.libTab = id; return "models"; }
  if (id === "home" || id === "one") { S.homeAll = id === "one" ? false : null; return "home"; }
  if (id === "slots") return "node:" + (curNode()?.id || "");
  if (id === "image" || id === "canvas") {
    lsSet("xc.sdMode", id === "canvas" ? "canvas" : "form");
    if (id === "canvas") { S.createSrc = "engine"; lsSet("xc.createSrc", "engine"); }
    return "image";
  }
  if (["video", "lipsync", "remake"].includes(id)) {
    S.vidTab = id === "video" ? "gen" : id;
    lsSet("xc.vidTab", S.vidTab);
    return "video";
  }
  if (id === "engine" || id.startsWith("set:")) { S.settingsTab = id.replace("set:", ""); return "settings"; }
  return id;
}
function goPage(id) {
  const v = viewOf(id);
  // 已經在模型頁：只換下面那一塊，不重新向各機要資料
  if (v === "models" && S.view === "models" && S.libPaint) {
    renderNav();
    if (S.libPaint()) { pushHash(); window.scrollTo({ top: 0, behavior: "instant" }); return; }
  }
  go(v);
}

/* 網址後面帶目前這一頁：瀏覽器的上一頁能用，重新整理也停在原頁 */
const hashOf = () => "#" + (/^(group|api):/.test(S.view) ? S.view : pageOf());
function pushHash() {
  const h = hashOf();
  if (decodeURIComponent(location.hash) !== h) history.pushState(null, "", h);
}
function openHash() {
  const h = decodeURIComponent(location.hash.slice(1));
  if (/^(group|api):/.test(h) && myRole() !== "user") { S.view = h; return true; }
  if (!pageDef(h)) return false;
  S.view = viewOf(h);
  return true;
}
window.addEventListener("popstate", () => { if (S.fleet && !$("#app").hidden && openHash()) render(); });

/* ---------------------------------------------------------------- 每一步的狀態：全部由真實資料算
   回null：這頁不列入進度。done true＝做好了、false＝還沒、undefined＝資料還沒回來 */

function pageFact(id) {
  const n = curNode(), st = n?.online ? n.state : null, act = S.me?.activation;
  if (["engine", "rec", "run"].includes(id) && !st) return null;
  switch (id) {
    case "engine": { const ready = !!st.engine && ["llama_server", ...Object.keys(SIDE)].some((k) => st.engine[k]); return { done: ready && !st.engine.building, text: st.engine?.building ? "安裝中" : ready ? "已安裝" : "" }; }
    case "rec": {
      const c = modelCount(n);
      return c === null ? null : { done: c === undefined ? undefined : c > 0, text: c ? `已下載${c}顆` : "" };
    }
    case "run": { const r = runningSlot(n); return { done: !!r, text: r ? r.model || r.role : "" }; }
    case "apis": case "set:providers": case "set:mcp": case "set:groups": case "set:users": return { done: false };
    case "set:machines": { const ns = S.fleet?.nodes || []; return { done: ns.length > 0, text: ns.length ? `${ns.length}台` : "" }; }
    case "set:license": return act ? { done: !!act.active, text: act.days_left >= 0 ? `還有${act.days_left}天` : "" } : null;
    case "set:tls": return S.tls && !S.appWindow ? { done: !S.tls.selfSigned && !S.tls.urgent, text: S.tls.selfSigned ? "暫用自簽" : "" } : null;
    default: return null;
  }
}

// 這台下載了幾顆語言模型：沒有人讀過就去問一次，一分鐘內不重問。undefined＝還在讀、null＝讀不到
function modelCount(n) {
  const c = (S.libCount = S.libCount || {})[n.id];
  if (!c || Date.now() - c.at > 60000) {
    S.libCount[n.id] = { at: Date.now(), count: c?.count };
    api(`/api/node/${n.id}/library`).then((lib) => noteLib(n, lib), () => { S.libCount[n.id].count = null; });
  }
  return S.libCount[n.id].count;
}
function noteLib(n, lib) {
  const was = S.libCount?.[n.id]?.count;
  const count = (lib.gguf || []).length + (lib.strata || []).length + (lib.basalt || []).length + sideModels(lib).mlx.length;
  (S.libCount = S.libCount || {})[n.id] = { at: Date.now(), count };
  if (was !== count) renderNav();
}

// 把一區的頁照section收成步驟並編號；沒有section的是「總覽」，跟「進階」一樣不編號
function uiSteps(area) {
  const out = [];
  area.items.forEach((it) => {
    const last = out[out.length - 1];
    if (last && last.label === it.section) last.items.push(it); else out.push({ label: it.section, items: [it], n: 0, state: "" });
  });
  let n = 0, nowSet = false;
  out.forEach((s) => {
    if (!s.label || s.label === ADVANCED) return;
    s.n = ++n;
    if (!area.setup) return;
    const rows = s.items.map((it) => ({ it, x: pageFact(it.id) })).filter((r) => r.x);
    if (!rows.length) return;
    const must = rows.filter((r) => !r.it.optional), open = must.filter((r) => !r.x.done);
    s.detail = rows.map((r) => r.x.text).filter(Boolean).join("・");
    s.optional = !must.length;
    if (rows.some((r) => r.x.done === undefined)) s.state = "loading";
    else if (!open.length) s.state = must.length ? "done" : "skip";
    else {
      const wait = open.map((r) => out.find((o) => o !== s && o.n && o.n < s.n && o.state !== "done" && o.state !== "skip"
        && o.items.some((i) => (r.it.needs || []).includes(i.id)))).find(Boolean);
      s.goto = open[0].it.id;
      if (wait) { s.state = "blocked"; s.wait = wait.n; } else if (nowSet) s.state = "todo"; else { s.state = "now"; nowSet = true; }
    }
  });
  return out;
}
const STEP_TEXT = { done: "已完成", now: "現在做這步", blocked: "還不能做", todo: "還沒做", skip: "可略過", loading: "讀取中" };
function uiProgress(steps) {
  const all = steps.filter((s) => s.n && s.state), must = all.filter((s) => !s.optional);
  return { all, done: must.filter((s) => s.state === "done").length, total: must.length, next: all.find((s) => s.state === "now") || null };
}

/* ---------------------------------------------------------------- 頂列、左側、側滑選單 */

const UI = { areas: "", rail: "", head: "", drawer: "" };

function navList(area) {
  const box = el("div");
  uiSteps(area).forEach((s, i) => {
    const g = el("div", "ui-group"), list = el("div");
    g.dataset.area = area.id;
    g.dataset.i = i;
    g.setAttribute("role", "group");
    if (s.label === ADVANCED) {
      const b = el("button", "ui-gh");
      b.type = "button";
      b.append(uiIcon("right"), el("b", null, `進階（${s.items.length}）`), el("span"));
      b.onclick = () => { lsSet("xc.adv", lsGet("xc.adv") === "1" ? "" : "1"); paintRail(); };
      g.appendChild(b);
    } else if (area.items.length > 2) {
      // 點步驟標題就到這一步還沒做完的那一頁，不讓人點了沒反應
      const b = el("button", "ui-gh");
      b.type = "button";
      b.append(...(s.n ? [el("span", "ui-num", String(s.n)), el("b", null, s.label), el("span")] : [el("b", null, "總覽")]));
      b.onclick = () => { drawer(false); goPage(uiSteps(areaOf(s.items[0].id))[i].goto || s.items[0].id); };
      g.appendChild(b);
    }
    s.items.forEach((it) => {
      const b = el("button", "ui-link"), dot = el("span", "ui-todo");
      b.type = "button";
      b.dataset.id = it.id;
      b.title = it.why;
      dot.hidden = true;
      dot.title = "還沒完成";
      b.append(uiIcon(it.i), el("span", null, it.t), dot);
      b.onclick = () => { drawer(false); goPage(it.id); };
      list.appendChild(b);
    });
    g.appendChild(list);
    box.appendChild(g);
  });
  return box;
}

function paintRail() {
  const areas = uiAreas(), cur = pageOf();
  areas.forEach((area) => {
    const steps = uiSteps(area);
    document.querySelectorAll(`.ui-group[data-area="${area.id}"]`).forEach((g) => {
      const s = steps[g.dataset.i], head = g.querySelector(".ui-gh");
      if (!s || !head) return;
      if (s.label === ADVANCED) {
        const open = lsGet("xc.adv") === "1" || s.items.some((it) => it.id === cur);
        head.setAttribute("aria-expanded", String(open));
        setText(head.lastChild, open ? "" : "平常用不到");
        g.lastChild.hidden = !open;
      } else if (s.n) {
        if (head.dataset.state !== s.state) {
          head.dataset.state = s.state;
          head.firstChild.replaceChildren(s.state === "done" ? uiIcon("check") : String(s.n));
        }
        setText(head.lastChild, STEP_TEXT[s.state] || "");
        head.title = s.state === "blocked" ? `要先完成第${s.wait}步` : "";
      }
    });
    area.items.forEach((it) => {
      const open = area.setup && !it.optional && pageFact(it.id)?.done === false;
      document.querySelectorAll(`.ui-link[data-id="${CSS.escape(it.id)}"]`).forEach((b) => {
        if (it.id === cur) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current");
        b.querySelector(".ui-todo").hidden = !open;
      });
    });
  });
}

function renderNav() {
  if (!S.fleet || !S.me) return;
  const areas = uiAreas(), cur = pageOf(), area = areaOf(cur, areas);
  const nav = $("#nav"), sig = areas.map((a) => a.label + a.items.map((p) => p.id + p.t).join()).join("|");
  if (UI.areas !== sig || !nav.firstChild) {
    UI.areas = sig;
    UI.rail = UI.head = "";
    nav.replaceChildren(...areas.filter((a) => !a.menu).map((a) => {
      const b = el("button", "ui-area", a.label);
      b.type = "button";
      b.dataset.area = a.id;
      b.onclick = () => goPage(a.id === "create" && curNode()?.state?.engine?.sd_cli ? "image" : a.items[0].id);   // 引擎裝好了就直接進畫圖
      return b;
    }));
    $("#drawer-list").replaceChildren(...areas.flatMap((a) => [el("h2", null, a.label), navList(a)]));
    paintWho(areas);
  }
  nav.querySelectorAll(".ui-area").forEach((b) => {
    if (b.dataset.area === area?.id) b.setAttribute("aria-current", "true"); else b.removeAttribute("aria-current");
  });
  // 「模型」旁的小圓點：在哪一頁都看得到有沒有模型在跑、是不是正在載入
  const slots = llmSlots(curNode()).filter((s) => s.unit && s.busy), busy = slots.some((s) => s.state === "activating");
  const tab = nav.querySelector('[data-area="model"]');
  if (tab) {
    const dot = tab.querySelector(".run-dot") || tab.appendChild(el("span", "run-dot"));
    dot.hidden = !slots.length;
    dot.classList.toggle("busy", busy);
    dot.title = busy ? "模型載入中" : "有模型在跑";
  }
  // 不到三頁的區不占左側；工作台的頁放在頁首切換，內容才夠寬
  const rail = !!area && area.items.length > 2 && area.id !== "desk";
  $("#ui-app").toggleAttribute("data-norail", !rail);
  if (rail && UI.rail !== area.id + sig) {
    UI.rail = area.id + sig;
    setText($("#rail-title"), area.label);
    $("#rail-list").replaceChildren(navList(area));
  }
  paintRail();
  paintHead(area, cur, rail);
  paintNotices();
  actBanner();
  renderNodePick();
}

// 登入後還不能用系統的頁（改一次性密碼、輸入金鑰）：不給導覽，免得點了都是錯誤
function shellBlank() {
  UI.areas = UI.rail = UI.head = "";
  $("#nav").textContent = "";
  $("#drawer-list").textContent = "";
  $("#pagehead").textContent = "";
  $("#ui-app").setAttribute("data-norail", "");
}

function drawer(open) {
  document.documentElement.classList.toggle("ui-drawer-open", open);
  $("#menubtn").setAttribute("aria-expanded", String(open));
}
function foldRail(on) {
  document.documentElement.classList.toggle("ui-folded", on);
  lsSet("xc.fold", on ? "1" : "");
  const b = $("#rail-fold");
  b.title = on ? "展開左側清單" : "收合左側清單";
  b.setAttribute("aria-label", b.title);
}

/* ---------------------------------------------------------------- 頁首
   大區的第一頁是兩列的深色頁首（標題一列、數字一列），其他頁是一列淺色標題。對話頁要留高度給對話，不放頁首。 */

function subPage() {
  if (S.view.startsWith("group:")) {
    const g = (S.fleet.groups || []).find((x) => x.id === S.view.slice(6));
    return { t: g?.name || "群組", why: g ? `${g.kind || "一般"}・設定第${g.version}版` : "", back: "home" };
  }
  if (S.view.startsWith("api:")) {
    const [, nid, sid] = S.view.split(":");
    const n = S.fleet.nodes.find((x) => x.id === nid), s = (n?.state?.slots || []).find((x) => x.id === sid);
    return { t: [n?.name, s && slotName(s)].filter(Boolean).join("・") || "API 串接", why: "這一格的網址、模型名稱與金鑰，可以在這裡實測", back: "apis" };
  }
  return null;
}

function paintHead(area, id, rail) {
  const box = $("#pagehead"), sub = subPage(), def = pageDef(id) || PAGES[id] || { t: "", why: "" };
  const none = id === "chat", steps = area?.setup ? uiSteps(area) : null;
  const dark = !sub && !none && area && !area.menu && (area.items[0].id === id || area.id === "desk");
  const key = [id, S.view, area?.id, dark, UI.areas.length].join("|");
  if (UI.head !== key) {
    UI.head = key;
    box.className = none ? "" : dark ? "ui-head" : "ui-title";
    box.replaceChildren();
    if (none) { box.appendChild(el("h1", "sr-only", def.t)); return; }
    const row = el("div", "ui-head-row"), t = el("div", "ui-head-t"), acts = el("div", "ui-head-acts");
    t.append(el("h1"), el("p"));
    const mine = el("div", "ui-acts-page");
    mine.id = "ui-acts";
    acts.appendChild(mine);
    if (sub) {
      const b = el("button", "btn sm", `回${PAGES[sub.back].t}`);
      b.onclick = () => goPage(sub.back);
      acts.appendChild(b);
    } else if (!rail && area && area.items.length > 1 && !area.menu) {
      const seg = el("div", "tabbar");
      area.items.forEach((it) => {
        const b = el("button", null, it.t);
        if (it.id === id) b.setAttribute("aria-current", "true");
        b.onclick = () => goPage(it.id);
        seg.appendChild(b);
      });
      acts.appendChild(seg);
    }
    row.append(t, acts);
    box.appendChild(row);
    if (dark) box.appendChild(el("div", "ui-tiles"));
    if (steps) {
      const g = el("button", "btn primary sm ui-go"), sum = el("button", "ui-sum");
      sum.append(el("span"), uiIcon("down"));
      sum.onclick = () => { lsSet("xc.steps", lsGet("xc.steps") === "1" ? "" : "1"); renderNav(); };
      acts.append(g, sum);
    }
  }
  if (none) return;
  setText(box.querySelector("h1"), sub?.t || def.t);
  setText(box.querySelector("p"), sub ? sub.why : id === "home" && !multiNode() ? machineLine(curNode()) : id === "one" ? machineLine(curNode()) : def.why);
  if (dark) paintTiles(box.querySelector(".ui-tiles"), pageTiles(id));
  const panel = $("#steps-panel");
  const open = !!steps && lsGet("xc.steps") === "1" && id !== "set:overview";
  panel.hidden = !open;
  if (!steps) return;
  const p = uiProgress(steps), goB = box.querySelector(".ui-go"), sum = box.querySelector(".ui-sum");
  goB.hidden = !p.next || p.next.items.some((it) => it.id === id);
  if (p.next) { setText(goB, `下一步：${p.next.label}`); goB.onclick = () => goPage(p.next.goto); }
  sum.hidden = !p.total || id === "set:overview";
  sum.classList.toggle("done", p.done === p.total);
  sum.setAttribute("aria-expanded", String(open));
  setText(sum.firstChild, `${p.done}/${p.total}步完成・${open ? "收合" : "展開"}`);
  if (open) fillSteps(panel, p.all);
}

const machineLine = (n) => (!n ? "還沒有機器" : [n.name, n.online ? n.state?.chip?.gpu || n.state?.chip?.cpu : "連不上"].filter(Boolean).join("・"));

// 各頁自己的按鈕放在標題列右側；自動更新重畫時按鈕沒變就只換處理函式，不重建
function headActs(...nodes) {
  const box = $("#ui-acts");
  if (!box) return;
  const list = nodes.filter(Boolean), sig = list.map((b) => b.outerHTML).join("");
  if (S.quiet && box._sig === sig) { [...box.children].forEach((b, i) => swapChanged(b, list[i])); return; }
  box._sig = sig;
  box.replaceChildren(...list);
}

function fillSteps(box, all) {
  const sig = all.map((s) => s.label + s.state + (s.detail || "")).join("|");
  if (box._sig === sig && box.firstChild) return;
  box._sig = sig;
  box.replaceChildren(...all.map((s) => {
    const c = el("div", "ui-stepcard"), t = el("div"), num = el("span", "ui-num");
    c.dataset.state = t.dataset.state = s.state;
    num.append(s.state === "done" ? uiIcon("check") : String(s.n));
    t.append(num, el("span", null, s.label));
    c.append(t, el("em", null, STEP_TEXT[s.state]), el("span", null, s.state === "blocked" ? `要先完成第${s.wait}步` : s.detail || s.items[0].why));
    if (!["blocked", "loading"].includes(s.state)) {
      const b = el("button", "btn sm" + (s.state === "now" ? " primary" : ""), s.state === "done" ? "查看" : "去做");
      b.onclick = () => goPage(s.goto || s.items[0].id);
      c.appendChild(b);
    }
    return c;
  }));
}

// 工作台的「還差哪幾步」：一列收完，全部做完就不出現
function launchRow(areaId, title) {
  const area = uiAreas().find((a) => a.id === areaId);
  if (!area?.setup) return null;
  const p = uiProgress(uiSteps(area));
  if (!p.total || p.done === p.total || p.all.some((s) => s.state === "loading")) return null;
  const c = el("section", "card ui-launch");
  c.append(el("b", null, title), el("span", "chip brand", `${p.done}/${p.total}步完成`), el("span", "muted", p.next ? `下一步：${p.next.label}` : ""), el("span", "spacer"));
  if (p.next) {
    const b = el("button", "btn sm primary", "去做這步");
    b.onclick = () => goPage(p.next.goto);
    c.appendChild(b);
  }
  return c;
}

/* ---- 頁首的數字：名稱在左、數字在右、補充在下；還沒讀到顯示「—」，不先閃0 */
const HUE = { red: "#ff8e93", blue: "#6b9cf5", green: "#34c49a", violet: "#a78bfa", amber: "#f0a94a", cyan: "#3fbfd9" };
function paintTiles(box, list) {
  box.hidden = !list.length;
  if (box.children.length !== list.length) {
    box.replaceChildren(...list.map((t) => {
      const c = el("button", "ui-tile"), r = el("span", "ui-tile-r");
      c.type = "button";
      c.style.setProperty("--c", HUE[t.hue]);
      r.append(uiIcon(t.i), el("span", "ui-tile-l"), el("b", "ui-tile-n"));
      c.append(r, el("span", "ui-tile-s"));
      return c;
    }));
  }
  list.forEach((t, i) => {
    const c = box.children[i];
    c.onclick = t.go;
    c.classList.toggle("hot", !!t.hot);
    setText(c.querySelector(".ui-tile-l"), t.k);
    setText(c.querySelector(".ui-tile-n"), t.n ?? "—");
    setText(c.querySelector(".ui-tile-s"), t.s || "");
  });
}

function pageTiles(id) {
  const ns = S.fleet?.nodes || [], n = curNode(), st = n?.online ? n.state : null, admin = isAdmin();
  const to = (p) => (pageDef(p) ? () => goPage(p) : null);
  const onCpu = st && cpuOnlyPools(st.pools), pool = st && (onCpu ? st.pools.ram : st.pools?.unified || st.pools?.vram);
  const mem = { i: "chip", hue: "blue", k: st?.pools?.memory_model === "discrete" && !onCpu ? "顯示記憶體可用" : "記憶體可用",
    n: pool ? `${fmt(pool.free_gib, 0)} GiB` : null, s: pool ? `共 ${fmt(pool.total_gib, 0)} GiB` : "", go: to("monitor") };
  const rs = st && runningSlot(n), count = admin && st ? modelCount(n) : undefined;
  const running = { i: "play", hue: "green", k: "現在執行", n: st ? (rs ? "執行中" : "沒有") : null, s: rs ? rs.model || rs.role : st ? "選一顆模型啟動" : "連不上這台", go: to("run") };
  const down = { i: "box", hue: "violet", k: "已下載的模型", n: count == null ? null : `${count}顆`, s: count === 0 ? "到推薦模型挑一顆" : "可以隨時換上", go: to(count ? "installed" : "rec") };
  const engine = { i: "chip", hue: "cyan", k: "推理引擎", n: st ? (st.engine?.building ? "安裝中" : st.engine?.llama_server ? "已安裝" : "還沒裝") : null,
    s: st && !st.engine?.llama_server && !st.engine?.building ? "一鍵安裝" : "llama.cpp", go: to("engine") };
  if (id === "one" || (id === "home" && !homeAll())) return n ? [running, mem, engine, ...(admin ? [down] : [])] : [];
  if (id === "mhome") {
    const store = S.rec?.[n?.id]?.data?.store;
    return [running, down, mem, { i: "disk", hue: "amber", k: "存放區剩餘", n: store ? `${fmt(store.free_gib, 0)} GiB` : null, s: store?.hdd ? "機械硬碟，載入會很慢" : "放模型檔的硬碟", go: to("store") }];
  }
  if (id === "home") {
    const on = ns.filter((x) => x.online), ready = ns.filter((x) => x.ready);
    const slots = on.flatMap((x) => x.state.slots || []).filter((s) => s.unit);
    const sum = on.map((x) => x.state.pools.vram || x.state.pools.unified).filter(Boolean);
    return [
      { i: "server", hue: on.length < ns.length ? "red" : "green", k: "機器在線", n: `${on.length} / ${ns.length}`, s: on.length < ns.length ? `${ns.length - on.length}台連不上` : "全部連得上", hot: on.length < ns.length, go: to("set:machines") },
      { i: "check", hue: "cyan", k: "就緒", n: ready.length ? `${ready.filter((x) => x.ready.code === "ready").length} / ${ready.length}` : null, s: "已套用群組設定", go: to("set:groups") },
      { i: "play", hue: "violet", k: "模型運作中", n: `${slots.filter((s) => s.busy).length} / ${slots.length}`, s: "已登錄的欄位" },
      { i: "chip", hue: "blue", k: "顯示記憶體使用", n: `${fmt(sum.reduce((a, p) => a + (p.used_gib || 0), 0), 0)} GiB`, s: `共 ${fmt(sum.reduce((a, p) => a + (p.total_gib || 0), 0), 0)} GiB` }];
  }
  if (id === "set:overview") {
    const a = S.me?.activation, on = ns.filter((x) => x.online).length;
    return [
      { i: "server", hue: "green", k: "機器在線", n: `${on} / ${ns.length}`, s: on < ns.length ? "有機器連不上" : "全部連得上", hot: on < ns.length, go: to("set:machines") },
      { i: "key", hue: "amber", k: "使用金鑰", n: a ? (a.active ? (a.days_left > 3650 ? "永久" : `還有${a.days_left}天`) : "要輸入") : null, s: a ? (a.trial || a.auto ? "試用中" : a.active ? "正式金鑰" : "現在只能看") : "", hot: a && !a.active, go: to("set:license") },
      S.appWindow ? { i: "plug", hue: "violet", k: "區網存取", n: S.lanOn ? "開著" : "關著", s: S.lanOn ? "別台電腦連得進來" : "只有這台電腦能用", go: to("set:account") }
        : { i: "lock", hue: "violet", k: "憑證", n: S.tls ? (S.tls.selfSigned ? "自簽" : `剩${S.tls.daysLeft}天`) : null, s: S.tls?.selfSigned ? "建議換成正式憑證" : "HTTPS正常", hot: S.tls?.urgent, go: to("set:tls") },
      { i: "refresh", hue: "blue", k: "版本", n: S.upd?.current ? `v${S.upd.current}` : null, s: S.upd?.show ? `有新版v${S.upd.latest}` : S.upd?.checked ? "已是最新版" : "", go: to("set:update") }];
  }
  return [];
}

/* ---------------------------------------------------------------- 設定總覽、模型總覽 */

function viewSetOverview(wrap) {
  const area = uiAreas().find((a) => a.id === "set");
  const grid = el("div", "grid area-index"), sig = JSON.stringify(uiSteps(area).map((s) => s.state));
  if (wrap.firstElementChild?._sig === sig) return;
  grid._sig = sig;
  uiSteps(area).filter((s) => s.label).forEach((s) => {
    const c = el("section", "card"), h = el("div", "area-h");
    h.append(...(s.n ? [el("span", "ui-num", String(s.n))] : []), el("h2", null, s.label), el("span", "spacer"));
    if (s.state) h.appendChild(el("span", "chip " + ({ done: "ok", now: "brand" }[s.state] || "idle"), STEP_TEXT[s.state]));
    c.appendChild(h);
    s.items.forEach((it) => {
      const b = el("button", "area-row"), d = el("span");
      b.type = "button";
      d.append(el("b", null, it.t), el("span", "small muted", it.why));
      b.append(uiIcon(it.i), d, uiIcon("right"));
      b.onclick = () => goPage(it.id);
      c.appendChild(b);
    });
    grid.appendChild(c);
  });
  wrap.replaceChildren(grid);
  S.live = () => { if (wrap.isConnected) viewSetOverview(wrap); };      // 步驟狀態變了才重畫
}

// 這台跑得動多大、推薦哪幾顆。推薦資料一分鐘內不重問，回來了才補上，不擋畫面
function recInto(wrap, n, parts) {
  const cached = S.rec?.[n.id], v = S.view;
  if (cached) parts(cached);
  else { const h = el("section", "card"); loading(h); wrap.appendChild(h); }
  if (!cached || Date.now() - cached.at > 60000) {
    Promise.all([getRec(n.id, true), api(`/api/node/${n.id}/library`).catch(() => null)]).then(([, lib]) => {
      S.rec[n.id].lib = lib;
      if (lib) noteLib(n, lib);
      if (S.view === v) quietRender();
    }).catch(() => {});
  }
}

function viewModelHome() {
  const n = curNode(), wrap = el("div", "wrap");
  if (!n?.online) wrap.appendChild(el("p", "note warn", n ? `${n.name} 連不上，換一台或到設定看這台的位址。` : "還沒有機器。"));
  else recInto(wrap, n, (c) => wrap.append(hwCard(n, c.data), recTop(n, c.data, c.lib, { after: () => goPage("rec") })));
  paintMain(wrap);
}

// 自動更新只換有變的部分；使用者自己切過來才整頁放上去並播一次進場
function paintMain(wrap) {
  const main = $("#main"), old = main.children;
  if (S.quiet && old.length === 1 && old[0].matches("div.wrap")) {
    swapChanged(old[0], wrap);
    return;
  }
  main.replaceChildren(wrap);
}

/* ---------------------------------------------------------------- 通知：要人處理的事
   工作台整塊列出來，其他頁從右上角的鈴鐺看。id不變就算讀過，不會一直跳紅點 */

function notices() {
  const out = [], a = S.me?.activation, n = curNode();
  if (S.tls?.urgent) {
    out.push({ id: "tls" + S.tls.validToTaipei, t: S.tls.daysLeft < 0 ? "主控台憑證已過期" : `主控台憑證剩${S.tls.daysLeft}天到期`,
      b: `${S.tls.validToTaipei}（台北時間）到期，過期後使用者連線會看到錯誤。請匯入新憑證。`, act: isAdmin() ? ["匯入新憑證", () => goPage("set:tls")] : null });
  }
  if (a?.message && isAdmin()) out.push({ id: "act" + a.expires, t: a.active ? "使用金鑰" : "要輸入使用金鑰", b: a.message, act: [a.active ? "換金鑰" : "輸入金鑰", () => goPage("set:license")] });
  if (S.upd?.show && isAdmin()) out.push({ id: "upd" + S.upd.latest, t: `有新版v${S.upd.latest}`, b: `目前是v${S.upd.current}。更新前會先備份，不滿意可以換回來。`, act: ["看更新內容", () => updateNoticeModal(S.upd)] });
  if (myRole() === "user") return out;
  const off = (S.fleet?.nodes || []).filter((x) => !x.online);
  if (off.length) {
    out.push({ id: "off" + off.map((x) => x.id), t: off.length === 1 ? `${off[0].name}連不上` : `${off.length}台機器連不上`, b: isAdmin() ? "確認機器有開、網路通；位址換過的話，到設定改這台的位址。" : "請管理員確認機器有開、網路通。",
      act: isAdmin() && !S.appWindow ? ["看機器", () => goPage("set:machines")] : null });
  }
  if (n?.online && isAdmin() && !n.managed) {
    if (n.state.engine?.building) out.push({ id: "build", t: "推理引擎安裝中", b: `${n.name}正在安裝llama.cpp，裝好就能啟動模型。`, act: ["看進度", () => openEngineBuild(n.id)] });
    if (mmUnsure(n)) {
      out.push({ id: "mm" + n.id, t: "記憶體架構還沒確認", b: `偵測到${n.state.chip?.gpu || "這台的晶片"}，建議選「${MEM_LABEL[n.state.chip.suggest]}」。確認後，推薦與放不放得下才算得準。`,
        act: ["去確認", () => openMachineSettings(n.id)] });
    }
  }
  return out;
}

function noticeBox(x) {
  const d = el("div", "ui-notice"), t = el("div");
  d.dataset.id = x.id;
  t.append(el("b", null, x.t), el("span", null, x.b));
  d.append(uiIcon("warn"), t);
  if (x.act) {
    const b = el("button", "btn primary", x.act[0]);
    b.onclick = () => { closePops(); x.act[1](); };
    d.appendChild(b);
  }
  return d;
}

function paintNotices() {
  const list = notices(), seen = (lsGet("xc.seen") || "").split("|"), fresh = list.filter((x) => !seen.includes(x.id)).length;
  const cnt = $("#bell .ui-cnt"), menu = $("#bell-menu"), sig = JSON.stringify(list.map((x) => [x.id, x.t, x.b]));
  cnt.hidden = !fresh;
  setText(cnt, String(fresh || ""));
  $("#bell").setAttribute("aria-label", "通知");
  if (menu._sig === sig) return;
  menu._sig = sig;
  menu.replaceChildren(...(list.length ? list.map(noticeBox) : [el("p", "ui-mhead", "目前沒有要處理的事")]));
}

/* ---------------------------------------------------------------- 頭像選單、搜尋 */

function paintWho(areas) {
  const name = S.me.display || S.me.user || "管理員";
  setText($("#who-avatar"), name.trim().slice(0, 1).toUpperCase());
  setText($("#who-name"), name);
  setText($("#who-role"), ROLE_LABEL[myRole()] || "");
  const mine = areas.find((a) => a.menu)?.items || [page("set:account"), page("set:update")];
  $("#who-pages").replaceChildren(...mine.map((it) => {
    const b = el("button");
    b.type = "button";
    b.append(uiIcon(it.i), el("span", null, it.t));
    b.onclick = () => { closePops(); goPage(it.id); };
    return b;
  }));
}

function closePops() {
  document.querySelectorAll(".ui-menu").forEach((m) => { m.hidden = true; });
  document.querySelectorAll(".ui-pop > button").forEach((b) => b.setAttribute("aria-expanded", "false"));
}
function popover(btn, menu, onOpen) {
  btn.onclick = () => {
    const open = menu.hidden;
    closePops();
    menu.hidden = !open;
    btn.setAttribute("aria-expanded", String(open));
    if (open && onOpen) onOpen();
  };
}

// 找頁面：上下鍵選、Enter前往；選擇器可以點外面關
function openSearch() {
  if (!S.fleet || !S.me || $(".ui-cmd") || $("#app").hidden || !$("#nav").firstChild) return;
  const back = el("div", "overlay ui-cmd-back"), box = el("div", "ui-cmd"), q = el("input"), list = el("ul"), before = document.activeElement;
  const all = uiAreas().flatMap((a) => a.items.map((it) => ({ it, area: a.label })));
  const text = (x) => i18nText([x.area, x.it.t, x.it.section, x.it.why].join(" ")).toLowerCase() + x.it.t.toLowerCase();
  let hit = [], at = 0;
  const close = () => { back.remove(); before?.focus?.(); };
  const pick = (i) => { if (hit[i]) { close(); goPage(hit[i].it.id); } };
  const mark = () => [...list.children].forEach((li, i) => { li.setAttribute("aria-selected", String(i === at)); if (i === at && hit.length) li.scrollIntoView({ block: "nearest" }); });
  const draw = () => {
    const k = q.value.trim().toLowerCase();
    hit = all.filter((x) => text(x).includes(k));
    at = 0;
    list.replaceChildren(...(hit.length ? hit.map((x, i) => {
      const li = el("li");
      li.setAttribute("role", "option");
      li.append(uiIcon(x.it.i), el("span", null, x.it.t), el("small", null, x.area));
      li.onclick = () => pick(i);
      return li;
    }) : [el("li", null, "找不到符合的頁面")]));
    mark();
  };
  box.setAttribute("role", "dialog");
  box.setAttribute("aria-modal", "true");
  box.setAttribute("aria-label", "搜尋頁面");
  q.type = "text";
  q.placeholder = "輸入頁面名稱，例：憑證";
  q.setAttribute("aria-label", "搜尋頁面");
  list.setAttribute("role", "listbox");
  q.addEventListener("input", draw);
  q.addEventListener("keydown", (e) => {
    if (e.isComposing || e.keyCode === 229) return;
    if (e.key === "Escape") { e.stopPropagation(); close(); }
    if (e.key === "Tab") e.preventDefault();
    if ((e.key === "ArrowDown" || e.key === "ArrowUp") && hit.length) { e.preventDefault(); at = (at + (e.key === "ArrowDown" ? 1 : hit.length - 1)) % hit.length; mark(); }
  });
  imeGuard(q, () => pick(at));
  back.onclick = (e) => { if (e.target === back) close(); };
  box.append(q, list);
  back.appendChild(box);
  document.body.appendChild(back);
  draw();
  q.focus();
}

foldRail(lsGet("xc.fold") === "1");
$("#rail-fold").onclick = () => foldRail(!document.documentElement.classList.contains("ui-folded"));
$("#menubtn").onclick = () => drawer(true);
$("#drawer-x").onclick = $("#drawer-back").onclick = () => drawer(false);
$("#search").onclick = openSearch;
if (!/Mac|iPhone|iPad/.test(navigator.platform)) $("#search-key").textContent = "Ctrl K";
$("#live").onclick = () => refresh();
$("#act-banner").lastElementChild.onclick = () => goPage("set:license");
popover($("#who"), $("#who-menu"));
popover($("#bell"), $("#bell-menu"), () => { lsSet("xc.seen", notices().map((x) => x.id).join("|")); $("#bell .ui-cnt").hidden = true; });
document.addEventListener("pointerdown", (e) => { if (!e.target.closest(".ui-pop")) closePops(); });
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") { closePops(); drawer(false); }
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); openSearch(); }
});
