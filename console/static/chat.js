/* ================================================================ 對話
   本機執行中的模型，或管理者在設定裡加的第三方 API。
   - 對話紀錄存在主控台（加密落地，/api/chats*），換瀏覽器、重新整理都在；左邊可以搜尋、改名、刪除。
   - 每則回答：複製、重新生成、調整回答（更簡潔…改用英文）、編輯、刪除；重新生成與調整回答會留下各版本可切換。
   - 對話設定：系統提示詞與取樣參數（第三方 API 只送它支援的標準參數，由主控台把關）。
   - 按「畫圖」「影片」或打 /畫、/改圖、/影片 才產出（不依文字猜）；附圖或接著上一張說「把…改成…」改圖，
     說「直式」「9:16」「5秒」會照著調尺寸與長度。
   - 快超過上下文時，把較早的對話摘要起來再送（畫面上原文照留），標示「已壓縮前 N 則」。
   - 「工具」打開時，本機模型可以讀網頁、聯網搜尋（管理者設了搜尋端點才有）、讀寫自己的Agent工作資料夾，
     管理員另外可以查主控台與執行指令；寫檔與執行指令一律先問，可勾「本次對話不再詢問同類操作」。
     管理者接上的MCP服務也在這裡：旁邊的選單可以逐項關掉工具，MCP依服務分組；沒設「呼叫前不詢問」的服務一樣先問。
   - 頂列「思考」：自動、關、低、中、高，每次請求帶think_level，由代理或主控台換成那個模型認得的寫法，不必重新載入模型。
   - 「知識庫」勾了就先查再答：段落接在問題前面，回答裡的出處編號由knowledge.js核對，點了看原文。
   - 送出當下就存檔，回答途中每幾秒存一次；中途斷掉會標明停在哪，可以接著寫。
   - 左欄可以篩「全部／收藏」、分類與標籤，可以勾選多則一次刪除；欄寬可以拖，寬螢幕也能收起。
   - 一則可以附好幾張圖與文件（拖進整個視窗、貼上截圖都行），點圖開看圖器；模型看不懂圖時說明原因並給一鍵修法。
   - 還沒載入對話模型也能直接畫圖、做影片；第三方API可以挑它提供的模型，工具照樣能用。
   共用的 renderRich、codeBlock、openPreview 在 pages.js。 */

const CHAT2 = { list: null, cur: null, q: "", blob: {}, media: {}, ctx: {}, migrated: false, sideOpen: false, filter: "all", cat: "",
  picking: false, picked: new Set() };
const CHAT_SIDE_HIDDEN_KEY = "xconsole-chat-side-hidden";
const TOOL_LABEL = { current_time: "查時間", calculator: "計算機", list_machines: "列出機器", machine_detail: "看這台的狀態", recommend_models: "查推薦模型", installed_models: "查已下載的模型",
  read_web_page: "讀網頁", web_search: "聯網搜尋", search_knowledge: "查知識庫", list_files: "列出檔案", read_file: "讀檔", write_file: "寫檔", run_command: "執行指令" };
const TOOL_KIND_ZH = { file_write: "寫檔", command: "執行指令" };
const STAR_SVG = '<svg viewBox="0 0 20 20" width="18" height="18" aria-hidden="true"><path d="M10 1.8l2.5 5.2 5.7.8-4.1 4 1 5.6L10 14.7l-5.1 2.7 1-5.6-4.1-4 5.7-.8z"/></svg>';
const CHAT_DEF_KEY = "xconsole-chat-defaults";
const CHAT_SCROLL_KEY = "xconsole-chat-scroll";
const PARTIAL_SAVE_MS = 4000;     // 回答途中多久存一次
const CONTINUE_MAX = 3;           // 第三方API回答太長被截斷，最多自動接著寫幾次
const CONTINUE_ASK = "你上一則回答因為長度到了上限，寫到一半就停了。請從斷掉的地方直接接著寫：不要重複已經寫過的內容，不要重新開頭，也不要加任何說明。";
const REWRITE = [
  ["shorter", "更簡潔", "把你上一個回答改寫得更簡潔，保留所有重點，只輸出改寫後的內容。"],
  ["longer", "更詳細", "把你上一個回答改寫得更詳細，補充說明與例子，只輸出改寫後的內容。"],
  ["formal", "更正式", "把你上一個回答改寫成正式的書面語氣，只輸出改寫後的內容。"],
  ["casual", "更口語", "把你上一個回答改寫得更口語、更好懂，只輸出改寫後的內容。"],
  ["rephrase", "換個說法", "用不同的說法重寫你上一個回答，意思不變，只輸出改寫後的內容。"],
  ["english", "改用英文", "Rewrite your previous answer in English. Output only the rewritten answer."],
];
// 對話設定欄位：鍵、標籤、說明、範圍（跟主控台 chats.SETTINGS 同一組）
const CHAT_PARAMS = [
  ["temperature", "溫度", "越高越有創意、越低越穩定，常用 0.6～1.0", 0, 2, 0.05],
  ["top_p", "Top P", "只從累計機率前 P 的詞裡挑，常用 0.8～0.95", 0, 1, 0.01],
  ["top_k", "Top K", "只從機率最高的 K 個詞裡挑，常用 20～40", 0, 1000, 1],
  ["min_p", "Min P", "過濾機率太低的詞，常用 0～0.05", 0, 1, 0.01],
  ["repeat_penalty", "重複懲罰", "大於 1 減少重複用詞，常用 1.0～1.1", 0.5, 2, 0.01],
  ["presence_penalty", "新話題", "大於 0 鼓勵聊新的內容，常用 0～1.5", -2, 2, 0.1],
  ["max_tokens", "最大回覆長度", "單次回答最多幾個 token；空白＝不限", 1, 131072, 1],
  ["seed", "隨機種子", "固定種子，同樣的問題會得到一樣的回答；空白＝隨機", -1, 2147483647, 1],
];
const STD_PARAMS = ["temperature", "top_p", "presence_penalty", "max_tokens", "seed"];

// 寬螢幕收起左欄：記在這台瀏覽器；給值就存，不給就讀
function chatSideHidden(v) {
  try {
    if (v === undefined) return localStorage.getItem(CHAT_SIDE_HIDDEN_KEY) === "1";
    if (v) localStorage.setItem(CHAT_SIDE_HIDDEN_KEY, "1"); else localStorage.removeItem(CHAT_SIDE_HIDDEN_KEY);
  } catch (_) { /* 無痕：只這一頁 */ }
  return !!v;
}

// 新對話預設不含工具開關與勾選的知識庫；比對時兩邊都拿掉、照鍵排序
const chatDefKey = (o) => { const { tools, tool_allow, kbs, ...keep } = o || {}; return JSON.stringify(Object.keys(keep).sort().map((k) => [k, keep[k]])); };
const chatDefaults = () => { try { return JSON.parse(localStorage.getItem(CHAT_DEF_KEY) || "{}") || {}; } catch (_) { return {}; } };

const CHAT_IMG_MAX = 6;           // 一則最多附幾張圖（主控台 chats.IMGS_PER_MSG）
const CHAT_IMG_HIST = 3;          // 圖與文件全文只帶最近幾則有附的使用者訊息，更早的只告訴模型附過什麼
const CHAT_IMG_SEND = 8;          // 一次請求最多帶幾張圖
const CHAT_IMG_EDGE = 2048;       // 附圖長邊超過就縮：模型看圖本來就會縮小，原圖太大只會把請求撐爆
const CHAT_IMG_SHRINK = 1.5 * 1024 * 1024;
const PROV_MODELS_TTL = 10 * 60 * 1000;

// 這則訊息附的圖（多張存images；舊紀錄只有一張image）。工具回傳的圖不算使用者附的
const msgImgs = (m) => (m.images?.length ? m.images : m.image && !m.gen && !m.tool_img ? [m.image] : []);

// 工具步驟存進回答：之後打開這段對話還看得到模型用了哪些工具、帶了什麼參數、哪一步出錯
function stepCards(steps) {
  return (steps || []).slice(0, 40).map((x) => ({ tool: x.tool, label: x.label || TOOL_LABEL[x.tool] || x.tool,
    args: typeof x.args === "string" ? x.args : JSON.stringify(x.args || {}), ...(x.error ? { error: String(x.error) } : {}),
    ...(x.denied ? { denied: true } : {}) }));
}

// 回答到一半出錯：重新讀一次機器狀態，講出是機器斷線、模型崩潰還是模型被停掉
async function whyCut(t, since) {
  if (!t?.local) return "";
  try { await refresh(); } catch (_) { return "主控台連不到這台機器，可能關機或網路斷了。"; }
  const n = (S.fleet?.nodes || []).find((x) => x.id === t.n.id);
  if (!n?.online) return "主控台連不到這台機器，可能關機或網路斷了。";
  const s = (n.state?.slots || []).find((x) => x.id === t.s.id);
  if (s?.crash && s.crash.at * 1000 >= since - 5000) return crashText(n, s, s.crash);
  if (!s?.busy) return "這顆模型已經沒有在執行，可能被停掉或換成別的模型了。";
  return "";
}

// 第三方服務對重複的前文有快取價：這一次有多少是從快取讀的
function cacheText(u) {
  const hit = u?.prompt_tokens_details?.cached_tokens ?? u?.prompt_cache_hit_tokens;
  return hit && u.prompt_tokens ? `快取命中${Math.round((hit / u.prompt_tokens) * 100)}%` : null;
}

function provTarget(p, model) {
  const mod = model || p.default_model || "";
  return { key: `prov:${p.id}` + (model && model !== p.default_model ? `|${encodeURIComponent(model)}` : ""), group: "第三方 API",
    label: provName(p, mod), prov: p, model: mod, local: false, url: `/api/providers/${p.id}/chat`, cn: p.cn_origin, origin: originText({ ...p, model: mod }),
    ctx: (p.models || []).find((m) => m.id === mod)?.ctx || 32768 };
}

// 看圖：欄位標了「看圖」，而且沒有因為兼容模式第4級以上被拿掉看圖元件
function slotVision(s) {
  return (s.caps || []).includes("看圖") && !((s.config?.safe_level || 0) >= 4 && s.config?.mmproj);
}

function chatTargets2(want) {
  const out = [];
  (S.fleet?.nodes || []).filter((n) => n.online).forEach((n) => (n.state.slots || [])
    .filter((s) => isApiSlot(s) && s.busy && ((s.caps || []).includes("文字") || (isLlm(s) && !(s.caps || []).includes("嵌入"))))
    .forEach((s) => out.push({ key: `slot:${n.id}:${s.id}`, group: "本機模型", label: `${s.model || s.unit}（${n.name}）`, n, s,
      vision: slotVision(s), local: true, url: `/api/node/${n.id}/chat/${s.id}`,
      think: thinkOptions(s), thinkDefault: s.config?.thinking !== "off",
      ctx: s.config?.max_context || null })));
  (S.providers || []).filter((p) => p.key_set).forEach((p) => provPicks(p).forEach((m) => out.push(provTarget(p, m.id))));
  // 存著的對話用的是第三方的另一個模型：清單還沒抓回來也先放進去，不要被換回預設模型
  const mt = String(want || "").match(/^prov:([0-9a-f]{12})\|(.+)$/);
  const p = mt && (S.providers || []).find((x) => x.id === mt[1] && x.key_set);
  if (p && !p.models?.length) { try { out.push(provTarget(p, decodeURIComponent(mt[2]))); } catch (_) { /* 網址編碼壞掉就用預設模型 */ } }
  return out;
}

/* 思考強度：這個模型能選哪幾種，空清單＝沒得選。沒有"level"或"budget"的模型樣板只認得開關，或完全不會思考 */
const THINK_ZH = { "": "自動", off: "關", low: "低", medium: "中", high: "高" };
const THINK_ALL = ["", "off", "low", "medium", "high"];
function thinkOptions(s) {
  const c = s.config || {};
  if (s.kind === "strata" || s.kind === "basalt") return !(s.caps || []).includes("思考") ? [] : s.kind === "basalt" ? THINK_ALL : ["", "off", "medium"];
  return c.think_control ? THINK_ALL : c.think_switch ? ["", "off"] : [];
}
const thinkChoices = (t) => (!t ? [] : t.local ? t.think || [] : S.thinkNo?.[t.key] ? [] : THINK_ALL);
function thinkLevel(cur, t) {
  const v = cur.settings?.think;
  const now = v === true ? "medium" : v === false ? "off" : v || "";
  return thinkChoices(t).includes(now) ? now : "";
}

// 第三方API提供的模型清單（每家最多30個），十分鐘內不重抓
async function provModels(p) {
  S.provModels = S.provModels || {};
  const hit = S.provModels[p.id];
  if (hit && Date.now() - hit.at < PROV_MODELS_TTL) return hit.ids;
  const r = await api(`/api/providers/${p.id}/models`, { method: "POST", body: {} });
  const ids = (r.models || []).map((x) => x.id).slice(0, 30);
  S.provModels[p.id] = { at: Date.now(), ids };
  return ids;
}

// 附圖太大就縮：長邊超過CHAT_IMG_EDGE或檔案超過1.5 MB才重新編碼，小圖原樣保留（截圖的文字才不會糊）
async function chatImage(f) {
  if (f.size > 20 * 1024 * 1024) throw new Error(`${f.name}：圖片最大 20 MB`);
  const raw = "data:" + f.type + ";base64," + await readB64(f);
  const img = await new Promise((ok, bad) => { const i = new Image(); i.onload = () => ok(i); i.onerror = () => bad(new Error(`${f.name}：讀不出這張圖`)); i.src = raw; });
  const big = Math.max(img.naturalWidth, img.naturalHeight);
  if (big <= CHAT_IMG_EDGE && f.size <= CHAT_IMG_SHRINK) return raw;
  const k = Math.min(1, CHAT_IMG_EDGE / big);
  const c = document.createElement("canvas");
  c.width = Math.max(1, Math.round(img.naturalWidth * k));
  c.height = Math.max(1, Math.round(img.naturalHeight * k));
  c.getContext("2d").drawImage(img, 0, 0, c.width, c.height);
  const out = c.toDataURL(f.type === "image/png" && f.size <= 4 * 1024 * 1024 ? "image/png" : "image/jpeg", 0.9);
  if (out.length > 5.5 * 1024 * 1024) throw new Error(`${f.name}：縮小後還是太大`);
  return out;
}

function newChat(target) {
  return { id: null, title: "新對話", target, msgs: [], settings: { ...chatDefaults() }, summary: null, mode: "chat",
    draft: "", images: [], docs: [], busy: false };
}

/* ---- 存取主控台 */

async function loadChatList() {
  try {
    const r = await api("/api/chats" + (CHAT2.q ? "?q=" + encodeURIComponent(CHAT2.q) : ""));
    CHAT2.list = r.items;
    CHAT2.cleared = r.cleared || null;
    // 管理者清除過：還留在記憶體裡的那則已經不在主控台了，不能再顯示
    if (CHAT2.cleared && !CHAT2.q && CHAT2.cur?.id && !CHAT2.list.some((it) => it.id === CHAT2.cur.id)) CHAT2.cur = null;
  } catch (_) { CHAT2.list = CHAT2.list || []; }
  return CHAT2.list;
}

// 以前存在瀏覽器分頁的對話，第一次進來時搬到主控台（搬完清掉分頁裡那份）
async function migrateOldChats() {
  if (CHAT2.migrated) return;
  CHAT2.migrated = true;
  let old = [];
  try { old = JSON.parse(sessionStorage.getItem("xconsole-chats") || "[]"); } catch (_) { old = []; }
  if (!Array.isArray(old) || !old.length) return;
  let n = 0;
  const left = [];
  for (const s of old) {
    const msgs = (s.msgs || []).filter((m) => m && (m.role === "user" || m.role === "assistant"));
    if (!msgs.length) continue;
    try { await api("/api/chats/save", { method: "POST", body: { title: s.title || "新對話", target: s.target || "", msgs: msgs.map(packMsg), settings: {} } }); n += 1; }
    catch (_) { left.push(s); }                  // 沒搬成功的留著，下次進來再試，不能直接丟掉
  }
  try { if (left.length) sessionStorage.setItem("xconsole-chats", JSON.stringify(left)); else sessionStorage.removeItem("xconsole-chats"); } catch (_) { /* 無痕 */ }
  if (n) toast(`已把這個分頁裡的 ${n} 則對話存到主控台`, "ok");
  if (left.length) toast(`還有 ${left.length} 則舊對話沒搬成功，下次打開對話頁會再試`, "bad");
}

// 一則回答的一個版本：內容與跟著內容走的那些（出處、有沒有被截斷）
const ALT_KEYS = ["reasoning", "stat", "cites", "kb_note", "cut"];
const altOf = (m) => ({ content: m.content || "", ...Object.fromEntries(ALT_KEYS.filter((k) => m[k]).map((k) => [k, m[k]])) });
const useAlt = (m, a) => Object.assign(m, Object.fromEntries(ALT_KEYS.map((k) => [k, undefined])), a);

function packMsg(msg) {
  // 正在重寫的那則：寫完之前存的是原本的版本；第一次寫的先標成中斷，網頁這時關掉才看得出沒寫完
  const m = !msg._open ? msg : msg.alts?.length ? useAlt({ ...msg }, msg.alts[msg.alt ?? msg.alts.length - 1]) : { ...msg, cut: "lost" };
  const o = { role: m.role, ...altOf(m) };
  if (m.error) o.error = m.error;
  if (m.image) o.image = m.image;
  if (m.images?.length) o.images = m.images.slice(0, CHAT_IMG_MAX);
  if (m.image_lost) o.image_lost = true;
  if (m.steps?.length) o.steps = m.steps.slice(-40).map(({ tool, label, args, error, denied }) => ({ tool, ...(label ? { label } : {}),
    ...(args ? { args: typeof args === "string" ? args : JSON.stringify(args) } : {}), ...(error ? { error } : {}), ...(denied ? { denied } : {}) }));
  if (m.tool_img) o.tool_img = true;
  if (m.docs?.length) o.docs = m.docs.map(({ name, text, chars, full, sent, truncated, lost }) => ({ name, ...(text ? { text } : {}), ...(chars != null ? { chars } : {}),
    ...(full != null ? { full } : {}), ...(sent != null ? { sent } : {}), ...(truncated ? { truncated } : {}), ...(lost ? { lost } : {}) }));
  if (m.alts?.length > 1) { o.alts = m.alts.map(altOf); o.alt = m.alt ?? m.alts.length - 1; }
  if (m.computer) {
    const { node, task, goal, state, result, error, steps, model, log } = m.computer;
    o.computer = { node, goal, ...(task ? { task } : {}), ...(state ? { state } : {}), ...(result ? { result } : {}), ...(error ? { error } : {}),
      ...(steps != null ? { steps } : {}), ...(model ? { model } : {}), log: (log || []).slice(-60) };
  }
  if (m.gen) {
    const { node, job, kind, prompt, model, title, state, error, asked, count, edit, base } = m.gen;
    o.gen = { node, kind, count: count || 1, ...(job ? { job } : {}), ...(prompt ? { prompt } : {}), ...(model ? { model } : {}), ...(title ? { title } : {}),
      ...(state ? { state } : {}), ...(error ? { error } : {}), ...(asked ? { asked } : {}), ...(edit ? { edit } : {}),
      ...(base?.node && base?.job ? { base: { node: base.node, job: base.job } } : {}) };
  }
  return o;
}

// 存檔排隊：同一則對話不會同時送兩次（後一次等前一次拿到 id）。partial：回答途中的存檔，左邊清單不必跟著重抓
function saveChat(cur, partial) {
  const run = async () => {
    const kept = cur.msgs.filter((m) => !m.pending || m.alts?.length);
    if (!kept.length) return;
    const put = () => api("/api/chats/save", { method: "POST", body: { id: cur.id, title: cur.title, target: cur.target,
      msgs: kept.map(packMsg), settings: cur.settings, summary: cur.summary, ...(cur.updated ? { base: cur.updated } : {}) } });
    let r;
    try { r = await put(); } catch (ex) {
      if (!ex.data?.stale) throw ex;
      // 手機上剛說了別的話：那邊的內容在前，這裡還沒存過的接在後面，兩邊都不會少
      const now = await api("/api/chats/" + cur.id);
      const mine = cur.msgs.slice(cur.savedN || 0);
      cur.msgs.splice(0, cur.msgs.length, ...now.msgs, ...mine);
      cur.updated = now.updated;
      kept.splice(0, kept.length, ...cur.msgs.filter((m) => !m.pending || m.alts?.length));
      r = await put();
      cur.merged = true;
    }
    const first = !cur.id;
    cur.id = r.id;
    cur.updated = r.updated;
    cur.savedN = kept.length;
    // 新附圖存好換成blob編號："3"＝第3則的image，"3.1"＝第3則images的第2張
    Object.entries(r.images || {}).forEach(([at, ref]) => {
      const [i, k] = at.split(".").map(Number);
      const m = kept[i];
      if (!m) return;
      if (Number.isNaN(k) || k === undefined) { CHAT2.blob[ref] = m.image; m.image = ref; return; }
      if (m.images?.[k] !== undefined) { CHAT2.blob[ref] = m.images[k]; m.images[k] = ref; }
    });
    if (first || !partial) { await loadChatList(); CHAT2.drawSide?.(); }
  };
  cur._save = (cur._save || Promise.resolve()).then(run).catch((ex) => {
    if (ex.status !== 410) { toast("對話沒存進主控台：" + ex.message, "bad"); return; }
    // 管理者清除了這台的對話：畫面上這則也收掉，換成新對話
    toast(ex.message, "bad");
    if (CHAT2.cur === cur) { CHAT2.cur = null; if (S.view === "chat") go("chat"); }
  });
  return cur._save;
}

async function openChat(id) {
  const r = await api("/api/chats/" + id);
  const cur = newChat(r.target);
  Object.assign(cur, { id: r.id, title: r.title, settings: r.settings || {}, summary: r.summary || null, updated: r.updated,
    msgs: (r.msgs || []).map((m) => ({ ...m })) });
  cur.savedN = cur.msgs.length;
  return cur;
}

// 同一則對話在別的地方（手機）有新的內容：讀回來，打到一半的字與附件留著
async function freshenChat() {
  const cur = CHAT2.cur;
  const it = cur?.id && !cur.busy && cur.updated && CHAT2.list.find((x) => x.id === cur.id);
  if (!it || (it.updated === cur.updated && !cur.merged)) return false;
  let now;
  try { now = await openChat(cur.id); } catch (_) { return false; }
  if (CHAT2.cur !== cur || cur.busy) return false;
  CHAT2.cur = Object.assign(now, { draft: cur.draft, images: cur.images, docs: cur.docs, mode: cur.mode });
  return true;
}
async function pullChat(cur) {
  await cur?._save;
  if (!cur?.id || cur.busy) return false;
  await loadChatList();
  if (CHAT2.cur !== cur || !(await freshenChat())) return false;
  if (S.view === "chat") viewChat();
  return true;
}
document.addEventListener("visibilitychange", (_e) => {
  if (!document.hidden && S.view === "chat") pullChat(CHAT2.cur);
});

const imgSrc = (ref) => (ref?.startsWith("blob:") ? `/api/chats/blob/${ref.slice(5)}` : ref);
async function imgDataUrl(ref) {
  if (!ref) return null;
  if (ref.startsWith("data:")) return ref;
  if (CHAT2.blob[ref]) return CHAT2.blob[ref];
  const res = await fetch(imgSrc(ref), { credentials: "same-origin" });
  if (!res.ok) throw new Error("讀不到附圖");
  const blob = await res.blob();
  const url = await new Promise((ok, bad) => { const fr = new FileReader(); fr.onload = () => ok(fr.result); fr.onerror = bad; fr.readAsDataURL(blob); });
  CHAT2.blob[ref] = url;
  return url;
}

/* ---- 送給模型的內容 */

const estTokens = (s) => Math.ceil(new TextEncoder().encode(s || "").length / 3);
// 開頭這一段最多幾個字，估計不超過tokens
function fitText(s, tokens) {
  let n = Math.max(0, Math.min(s.length, Math.floor(tokens * 3)));
  for (let k; n && (k = estTokens(s.slice(0, n))) > tokens;) n = Math.min(n - 1, Math.floor((n * tokens) / k));
  return n;
}
// 附件各帶幾個字：照目前模型的上下文，扣掉對話本身與留給回答的部分。最新一則先分，同一則的幾個檔平分，短的用不完讓給長的。
// held：另外要帶的東西（查到的知識庫段落）先占掉多少
function docPlan(cur, sent, t, held = 0) {
  const ctx = t?.ctx || 32768;
  const keep = Math.min(cur.settings?.max_tokens || 4096, Math.floor(ctx / 4));
  const rest = held + estTokens(cur.settings?.system) + estTokens(cur.summary?.text) + sent.reduce((a, m) => a + estTokens(m.content), 0);
  let room = Math.max(ctx * 0.1, ctx * 0.7 - keep - rest);
  const plan = new Map();
  [...recentWith(sent, (m) => m.docs?.some((d) => d.text))].sort((a, b) => b - a).forEach((i) => {
    const docs = sent[i].docs.filter((d) => d.text).sort((a, b) => a.text.length - b.text.length);
    docs.forEach((d, k) => {
      const n = fitText(d.text, room / (docs.length - k));
      room -= estTokens(d.text.slice(0, n));
      plan.set(d, n);
    });
  });
  return plan;
}
const docPart = (d, n) => `【附件：${d.name}】\n${d.text.slice(0, n)}\n` + (n < (d.full || d.text.length)
  ? `（這個附件太長，這次只帶了前${n}字，全文約${d.full || d.text.length}字。問到後面的內容時，請說明你只看得到前面這一段。）\n` : "") + "【附件結束】\n\n";
const withDocs = (m, plan) => (m.docs || []).map((d) => (d.text && (!plan || plan.get(d)) ? docPart(d, plan ? plan.get(d) : d.text.length)
  : d.text ? `（先前附了「${d.name}」，內容在較早的訊息裡，這次沒有再附上；需要的話請使用者重新附）\n` : `（先前附了「${d.name}」，內容已經看不到了）\n`)).join("") + (m.content || "");
const genText = (g) => (g.state === "done" ? `（已產生${g.kind === "video" ? "一段影片" : ` ${g.count || 1} 張圖`}，提示詞：${g.prompt || g.asked || ""}）`
  : `（${g.kind === "video" ? "影片" : "圖片"}沒有產生成功）`);

const pcText = (cp) => `（操作電腦：${cp.goal}；${cp.state === "done" ? "完成，" + (cp.result || "") : cp.state === "stopped" ? "使用者停止" : "沒有完成，" + (cp.error || "")}）`;

// 最近CHAT_IMG_HIST則有附圖／附文件的使用者訊息才帶原圖與全文，更早的只寫附過什麼：長對話不必每次重送
function recentWith(sent, has) {
  const out = new Set();
  for (let i = sent.length - 1; i >= 0 && out.size < CHAT_IMG_HIST; i--) if (sent[i].role === "user" && has(sent[i])) out.add(i);
  return out;
}

async function buildHistory(cur, msgs, t, held = 0) {
  const start = cur.summary?.upto || 0;
  const sent = msgs.slice(start).filter((m) => !m.pending && !m.error);
  const imgAt = t?.vision || (t && !t.local) ? recentWith(sent, (m) => msgImgs(m).length) : new Set();
  const plan = docPlan(cur, sent, t, held);
  plan.forEach((n, d) => { d.sent = n; });
  let room = CHAT_IMG_SEND;
  const out = [];
  const sys = [cur.settings?.system, cur.summary?.text ? `以下是這段對話較早部分的摘要，請當作已知的前情：\n${cur.summary.text}` : null].filter(Boolean).join("\n\n");
  if (sys) out.push({ role: "system", content: sys });
  const parts = [];
  for (let i = sent.length - 1; i >= 0; i--) {
    const m = sent[i];
    // 以前的出處編號對應的是當時查到的段落，這次重新編號，舊的要拿掉才不會混在一起；最後一則是要改寫的回答，照留
    const text = m.gen ? genText(m.gen) : m.computer ? pcText(m.computer) : m.cites && i < sent.length - 1 ? stripCites(m.content) : withDocs(m, plan);
    const imgs = msgImgs(m);
    if (imgs.length && imgAt.has(i) && room > 0) {
      const urls = [];
      for (const ref of imgs.slice(0, room)) {
        try { urls.push(await imgDataUrl(ref)); } catch (_) { /* 讀不到的那張略過 */ }
      }
      room -= urls.length;
      const lost = imgs.length - urls.length;
      parts.push({ role: m.role, content: urls.length ? [{ type: "text", text: (lost ? `（另有${lost}張圖這次沒有帶上）` : "") + text },
        ...urls.map((url) => ({ type: "image_url", image_url: { url } }))] : `（先前附了${imgs.length}張圖，已經讀不到了）${text}` });
    } else {
      parts.push({ role: m.role, content: m.tool_img ? `（工具回了一張圖）${text}` : imgs.length ? `（先前附了${imgs.length}張圖）${text}`
        : m.image_lost ? `（先前附了一張圖，已經看不到了）${text}` : text });
    }
  }
  return out.concat(parts.reverse());
}

function sampleBody(cur, t) {
  const st = cur.settings || {};
  const out = {};
  (t.local ? CHAT_PARAMS.map((p) => p[0]) : STD_PARAMS).forEach((k) => { if (st[k] !== undefined && st[k] !== null && st[k] !== "") out[k] = st[k]; });
  // 空白＝不限（交給模型服務自己的預設）；有填才送，而且不超過上下文的一半
  if (out.max_tokens !== undefined && t.ctx && out.max_tokens > t.ctx / 2) out.max_tokens = Math.max(256, Math.floor(t.ctx / 2));
  return out;
}

// 一次性（不串流）的請求：摘要、改寫畫圖提示詞用
async function askOnce(t, messages, maxTokens) {
  const body = { messages, stream: false, max_tokens: maxTokens || 1024, temperature: 0.2, ...(t.prov ? { model: t.model } : {}),
    ...(t.local && t.think?.includes("off") ? { think_level: "off" } : {}) };        // 整理文字不必先想，想了反而把長度用完
  const r = await api(t.url, { method: "POST", body });
  const msg = r.choices?.[0]?.message || {};
  return (msg.content || "").trim();
}

// 長對話壓縮：估計超過上下文 75% 時，把較早的（保留最後 4 則）摘要起來
async function maybeCompress(cur, t, msgs, note, held = 0) {
  const ctx = t.ctx || 32768;
  const hist = await buildHistory(cur, msgs, t, held);
  const used = held + hist.reduce((a, m) => a + estTokens(typeof m.content === "string" ? m.content : m.content[0].text)
    + (Array.isArray(m.content) ? 800 * (m.content.length - 1) : 0), 0);
  const reserve = Math.min(sampleBody(cur, t).max_tokens || 4096, Math.floor(ctx / 4));
  const from = cur.summary?.upto || 0;
  if (used + reserve <= ctx * 0.75 || msgs.length - from <= 6) return hist;
  let upto = msgs.length - 4;
  while (upto > from && msgs[upto]?.role !== "user") upto--;
  if (upto <= from) return hist;
  note("對話太長，正在把較早的部分整理成摘要…");
  const old = msgs.slice(from, upto).filter((m) => !m.pending && !m.error);
  const each = Math.max(300, Math.min(6000, Math.floor((ctx * 0.5) / (old.length || 1))));      // 整理用的內容也要放得進同一個模型
  const part = old.map((m) => `${m.role === "user" ? "使用者" : "助理"}：${(m.gen ? genText(m.gen) : withDocs(m)).slice(0, each)}`).join("\n\n");
  let text = "";
  try {
    text = await askOnce(t, [
      { role: "system", content: "你負責把對話整理成摘要，讓之後的對話可以接著進行。用繁體中文（台灣用語）條列，保留人名、數字、日期、做過的決定、使用者的偏好與還沒完成的事；不要加評論。800 字以內。" },
      { role: "user", content: (cur.summary?.text ? `先前的摘要：\n${cur.summary.text}\n\n接著的對話：\n` : "") + part },
    ], 1500);
  } catch (_) { text = ""; }
  if (!text) { note(""); return hist; }
  cur.summary = { text, upto };
  note("");
  return buildHistory(cur, msgs, t, held);
}

// 回答前先查勾選的知識庫。太短的追問（「那病假呢？」）連同上一個問題一起查，不然沒有線索
async function kbLookup(cur, msgs, t, signal) {
  const asked = msgs.filter((m) => m.role === "user").map((m) => m.content || "");
  const last = asked[asked.length - 1] || "", prev = asked[asked.length - 2];
  const r = await api("/api/kb/search", { method: "POST", signal, body: { kbs: cur.settings.kbs, room: Math.floor((t.ctx || 32768) * 0.3),
    q: last.trim().length < 12 && prev ? `${prev.slice(0, 300)}\n${last}` : last } });
  const note = [r.hits.length ? "" : "知識庫裡沒有查到相關的段落", r.skipped ? `有${r.skipped}個知識庫已經刪除或不再分享，這次沒有查` : "", ...r.notes].filter(Boolean).join("；");
  return { hits: r.hits.map(citePack), context: r.context, note: note.slice(0, 400) };
}
// 接著寫的時候，模型常把最後一句再寫一次：後段開頭跟前段結尾一樣的部分只留一份
function joinOver(had, next) {
  for (let n = Math.min(had.length, next.length, 600); n >= 8; n--) if (had.endsWith(next.slice(0, n))) return had + next.slice(n);
  return had + next;
}
// 查到的段落接在最後一個問題前面
function putBefore(history, text) {
  const m = history[history.length - 1];
  if (typeof m.content === "string") m.content = `${text}\n\n${m.content}`;
  else m.content = m.content.map((p, i) => (i ? p : { ...p, text: `${text}\n\n${p.text}` }));
}
// 回答寫完：對不上的編號拿掉。一個編號都沒標，就把查到的段落列出來讓人自己核對
const NO_CITE = "回答沒有標出處，下面是這次查到的段落，請自己核對";
function settleCites(reply, hits) {
  if (!hits.length) return;
  const r = checkCites(reply.content, hits);
  const bare = reply.content && !r.cites.length;
  reply.content = r.text;
  reply.cites = bare ? hits : r.cites.length ? r.cites : undefined;
  reply.kb_note = [...(reply.kb_note || "").split("；").filter((x) => x && x !== NO_CITE), ...(bare && !reply.cut ? [NO_CITE] : [])].join("；") || undefined;
}

/* ---- 串流一則回答 */

async function streamInto(t, body, reply, paint, signal) {
  const res = await fetch(t.url, { method: "POST", credentials: "same-origin", signal,
    headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  if (!res.ok) { const e = await res.json().catch(() => ({})); throw new Error(e.error || `伺服器回 ${res.status}`); }
  const noThink = res.headers.get("X-Think-Ignored") === "1";
  if (!(res.headers.get("Content-Type") || "").includes("event-stream")) {
    const j = await res.json();
    const m = j.choices?.[0]?.message || {};
    reply.content += m.content || "";
    if (m.reasoning_content || m.reasoning) reply.reasoning = (reply.reasoning || "") + (m.reasoning_content || m.reasoning);
    return { timings: j.timings, usage: j.usage, finish: j.choices?.[0]?.finish_reason, noThink };
  }
  const rd = res.body.getReader();
  const dec = new TextDecoder();
  let buf = "", timings = null, usage = null, last = 0, n = 0, t1 = 0, ended = false, finish = "";
  reply.pending = false;
  for (;;) {
    const { value, done } = await rd.read();
    if (done) break;
    buf += dec.decode(value, { stream: true });
    let i;
    while ((i = buf.indexOf("\n")) >= 0) {
      const ln = buf.slice(0, i).trim();
      buf = buf.slice(i + 1);
      if (!ln.startsWith("data:")) continue;
      const d = ln.slice(5).trim();
      if (d === "[DONE]") { ended = true; continue; }
      let j;
      try { j = JSON.parse(d); } catch (_) { continue; }
      if (j.error) throw new Error(j.error.message || j.error);
      if (j.timings) timings = j.timings;
      if (j.usage) usage = j.usage;
      if (j.choices?.[0]?.finish_reason) { ended = true; finish = j.choices[0].finish_reason; }
      const delta = j.choices?.[0]?.delta || {};
      const thought = delta.reasoning_content || (typeof delta.reasoning === "string" ? delta.reasoning : "");       // 兩種欄位名都有人用
      if (thought) reply.reasoning = (reply.reasoning || "") + thought;
      if (delta.content) reply.content += delta.content;
      // llama.cpp 串流一個片段大約一個 token：從第一個字起算，生成中就看得到速度
      if (delta.content || thought) { if (!n++) t1 = performance.now(); }
    }
    if (n > 1) reply.live = `${n} tokens・${tpsText((n - 1) / ((performance.now() - t1) / 1000 || 1))}`;
    // 只重畫這一則（最多每 120 毫秒一次）；使用者往上捲在看舊訊息時不把他拉回底部
    if (performance.now() - last > 120) { last = performance.now(); paint(); }
  }
  // 連線斷了卻沒收到結束記號：多半是模型行程在回答到一半時退出
  if (!ended) { const e = new Error("回答到一半連線就斷了"); e.cut = true; throw e; }
  return { timings, usage, finish, noThink };
}

/* ---- 在對話裡畫圖、做影片 */

// 產圖一律要明講：按「畫圖／影片」或打斜線指令。不依文字猜，
// 「畫一張流程圖」「讓這個柱狀圖動起來」都曾被當成要產圖、做影片
const GEN_CMD = /^\/(改圖|改|edit|畫|圖|image|img|draw|影片|video)(?:\s+|$)/i;
const EDIT_VERB = /(改|換|變|去掉|拿掉|刪掉|移除|擦掉|加上|加個|加一|增加|放上|調|修|替換|上色|風格|背景|衣服|髮型|顏色|美顏|修復|清晰|浮水印|戴上|穿上|拿著|更亮|更暗|亮一點|暗一點)/;
const EDIT_ASK = /(是什麼|寫了什麼|多少|辨識|看看|看一下|分析|描述|翻譯|摘要|總結|擷取|哪|怎麼|如何|為什麼|解釋|告訴我|能不能|可以嗎|嗎[？?]?$|[？?])/;
const REDRAW = /^(請|你)?(再|重新|另外)(畫|來|生成|做|產生)/;
const GEN_COUNT_MAX = 8;
const CN_NUM = { 一: 1, 兩: 2, 二: 2, 三: 3, 四: 4, 五: 5, 六: 6, 七: 7, 八: 8, 九: 9 };
// 「畫8張」「來六張」要幾張；「第3張」是指哪一張，不是張數。沒說就是1
function askedCount(s) {
  const n = (s.match(/(?:^|[^第\d一二三四五六七八九十])(\d+|[一二兩三四五六七八九]?十[一二三四五六七八九]?|[一兩二三四五六七八九])\s*[張幅]/) || [])[1];
  return !n ? 1 : /^\d/.test(n) ? Number(n) || 1 : n.includes("十") ? 10 : CN_NUM[n];
}

// lastImage：這則對話上一個回答是剛畫好的圖，接著說「把背景換成海邊」就在那張上改（「再畫一張」還是重畫）
function detectGen(text, hasImage, mode, lastImage = false) {
  const s = text.trim();
  const cmd = (s.match(GEN_CMD) || [])[1]?.toLowerCase();
  const kind = cmd ? (cmd === "影片" || cmd === "video" ? "video" : "image") : mode === "video" || mode === "image" ? mode : null;
  if (!kind) return null;
  const body = cmd ? s.replace(GEN_CMD, "").trim() : s;
  if (kind === "video") return { kind, count: 1, edit: false, text: body };
  const count = Math.min(GEN_COUNT_MAX, askedCount(body));
  if (hasImage) return { kind, count, edit: true, text: body };
  const wantEdit = cmd === "改圖" || cmd === "改" || cmd === "edit" || (EDIT_VERB.test(body) && !EDIT_ASK.test(body) && !REDRAW.test(body));
  if (lastImage && wantEdit) return { kind, count: 1, edit: true, last: true, text: body };
  return { kind, count, edit: false, text: body };
}

// 從一句話猜比例與影片長度；尺寸照模型預設的像素總量換比例，不會因為改直式就變大變慢
const GEN_ASPECT = [
  [/9\s*[:：比]\s*16|直式|直立|手機桌布|手機背景|限時動態|限動|短影音|reels|shorts|抖音/i, 9 / 16],
  [/16\s*[:：比]\s*9|橫式|電腦桌布|桌面桌布|寬螢幕|banner|封面/i, 16 / 9],
  [/3\s*[:：比]\s*4|海報/, 3 / 4],
  [/4\s*[:：比]\s*3/, 4 / 3],
  [/1\s*[:：比]\s*1|方形|正方形|頭像|大頭貼|logo|貼圖/i, 1],
];
function genOptions(kind, text, d = {}) {
  const w0 = d.width || 1024, h0 = d.height || 1024;
  const a = (GEN_ASPECT.find(([rx]) => rx.test(text)) || [])[1];
  const r16 = (x) => Math.max(256, Math.round(x / 16) * 16);
  const o = a ? { width: r16(Math.sqrt(w0 * h0 * a)), height: r16(Math.sqrt((w0 * h0) / a)) } : { width: w0, height: h0 };
  if (kind === "video") {
    const fps = d.fps || 24;
    const sec = Number((text.match(/(\d+(?:\.\d+)?)\s*秒/) || [])[1]);
    // 秒數換格數的規則跟畫圖頁一樣：1～20秒，對齊這顆的影格規則
    o.frames = sec > 0 ? vidFrames(sec, fps, d.frame_step || 8) : d.frames || 33;
    o.fps = fps;
  }
  return o;
}

// 這則對話裡同一種產出最近一次的提示詞：「再亮一點」就接著上一次改，不必重寫整句
function lastGenPrompt(cur, kind) {
  for (let i = cur.msgs.length - 1; i >= 0; i--) {
    const g = cur.msgs[i].gen;
    if (g?.prompt && g.kind === kind && g.state === "done") return g.prompt;
  }
  return "";
}

// 上一個回答如果是剛畫好的圖就回它（要接著改）；中間隔了一般回答就不算
function lastGenImage(cur) {
  for (let i = cur.msgs.length - 1; i >= 0; i--) {
    const m = cur.msgs[i];
    if (m.role !== "assistant") continue;
    return m.gen?.kind === "image" && m.gen.state === "done" && m.gen.job ? m.gen : null;
  }
  return null;
}

async function genImageUrl(g) {
  const [o] = await genMedia({ node: g.node, job: g.job, count: 1 });
  return `data:${o.mime};base64,${o.b64}`;
}

// 中文描述交給對話模型改寫成英文提示詞（多數畫圖模型英文效果最好）；沒有本機文字模型或改寫失敗就用原文。
// prev：上一次的提示詞，使用者是在微調上一張時就在它上面改
async function genPrompt(t, text, kind, edit, prev = "") {
  const fallback = prev && !edit && /^(再|換|改|把它|把這|繼續|同樣|一樣|還是|背景|顏色|風格|更|加上|去掉)/.test(text) ? `${prev}, ${text}` : text;
  if (!t?.local) return fallback;
  try {
    const out = await askOnce(t, [
      { role: "system", content: "You write prompts for " + (kind === "video" ? "text-to-video" : "text-to-image") + " models. Rewrite the user's request as ONE concise English prompt "
        + "made of comma-separated descriptive phrases (subject, setting, style, lighting, camera). "
        + (edit ? "The user is editing an existing picture: describe how the FINAL picture should look after the change. " : "")
        + (prev && !edit ? "If the request refines the previous picture, start from the previous prompt and apply only the change. " : "")
        + "Keep any text the user wants shown in the picture exactly as written. Output only the prompt, no quotes, no explanation." },
      { role: "user", content: (prev && !edit ? `Previous prompt: ${prev}\n\n` : "") + `Request: ${text}` },
    ], 300);
    const p = out.replace(/^["'「]|["'」]$/g, "").split("\n").find((x) => x.trim()) || "";
    return p.length >= 3 && p.length <= 1500 ? p.trim() : fallback;
  } catch (_) { return fallback; }
}

// 對話裡挑哪一顆：改圖優先挑能改圖的（目前選的那顆能改就用它 → Qwen-Image-Edit → 其他能改圖的），都沒有才用一般模型照圖重畫；
// 影片附了圖優先挑吃圖的；只吃圖的那顆沒附圖就換別顆，全都要圖就講清楚。回 { model, note } 或 { error }
function genPickModel(ready, kind, cur, opts = {}) {
  const now = ready.find((m) => m.id === cur);
  const first = (ok) => (now && ok(now) ? now : null) || ready.find(ok);
  if (kind === "image") {
    const draw = first((m) => m.edit !== "only");
    if (!opts.edit) return draw ? { model: draw } : { error: "這台只有「只能改圖」的模型：先附一張要改的圖，或請管理員下載畫圖模型" };
    const ed = (m) => m.edit === "both" || m.edit === "only";
    const pick = (now && ed(now) ? now : null) || ready.find((m) => ed(m) && /qwen[-_ ]?image[-_ ]?edit/i.test(`${m.catalog || ""} ${m.id} ${m.title}`))
      || ready.find(ed);
    if (pick) return { model: pick };
    return draw ? { model: draw, note: "沒有改圖模型，這次是重畫" } : { error: "這台沒有能用的畫圖模型" };
  }
  if (opts.hasImage) {
    const i2v = first((m) => m.caps?.i2v);
    return i2v ? { model: i2v } : { model: first((m) => m.caps?.t2v !== false) || ready[0], note: "這台的影片模型不吃圖，這次只照文字產生" };
  }
  const t2v = first((m) => m.caps?.t2v !== false);
  return t2v ? { model: t2v } : { error: "這台的影片模型都要先有一張圖（第一格畫面或參考圖），請在訊息附上圖片再送" };
}

function genNodeOf(t) {
  if (t?.local) return t.n;
  return curNode();
}

// initImages：附的圖（data網址），第一張是改圖的原圖或影片第一格；吃多圖參考的模型全部給它（最多4張）
async function runGen(cur, t, reply, text, intent, initImages, paint) {
  const initImage = initImages?.[0] || null;
  const n = genNodeOf(t);
  const prev = lastGenPrompt(cur, intent.kind);
  const g = reply.gen = { node: n?.id || "-", kind: intent.kind, count: intent.count || 1, asked: text, edit: !!intent.edit, state: "prepare",
    ...(intent.base ? { base: intent.base } : {}) };
  reply.pending = false;
  if (!n || !n.online) { Object.assign(g, { state: "failed", error: "沒有連得上的機器可以產生" }); return; }
  paint();
  let rec;
  try { rec = await getSdRec(n.id, true); } catch (ex) { Object.assign(g, { state: "failed", error: ex.message }); return; }
  if (!rec.sd_cli) { Object.assign(g, { state: "need_engine", error: `${n.name} 還沒安裝畫圖引擎（stable-diffusion.cpp）` }); return; }
  const ready = rec.models.filter((m) => m.ready && m.kind === intent.kind);
  if (!ready.length) { Object.assign(g, { state: "need_model", error: `${n.name} 還沒有下載好的${intent.kind === "video" ? "影片" : "畫圖"}模型` }); return; }
  const pickd = genPickModel(ready, intent.kind, S.sdModel, { edit: !!intent.edit, hasImage: !!initImage });
  if (pickd.error) { Object.assign(g, { state: "need_model", error: `${n.name}：${pickd.error}` }); return; }
  const model = pickd.model;
  g.model = model.id; g.title = model.title;
  if (pickd.note) g.note = pickd.note;
  const takesImage = intent.kind === "image" || model.caps?.i2v;
  g.state = "prompt"; paint();
  g.prompt = await genPrompt(t, text, intent.kind, intent.edit, prev);
  if (cur._genStop) { Object.assign(g, { state: "failed", error: "已停止" }); return; }
  const d = model.defaults || {};
  const opt = genOptions(intent.kind, text, d);
  const body = { model: model.id, prompt: g.prompt, negative: "", width: opt.width, height: opt.height,
    steps: d.steps ?? 20, cfg: d.cfg ?? 1, seed: -1, sampler: d.sampler || "euler",
    ...(intent.kind === "video" ? { frames: opt.frames, fps: opt.fps } : { count: g.count }),
    ...(initImage && takesImage ? model.defaults?.image === "ref" ? { ref_images: initImages.slice(0, 4) }
      : { init_image: initImage, ...(intent.kind === "image" ? { strength: 0.65 } : {}) } : {}) };
  let r;
  try { r = await api(`/api/node/${n.id}/sd/generate`, { method: "POST", body }); } catch (ex) {
    Object.assign(g, { state: "failed", error: ex.data?.admit ? ex.data.admit.reasons.join("；") : ex.message }); return;
  }
  Object.assign(g, { job: r.id, state: "running", _watch: true });
  if (cur._genStop) { api(`/api/node/${n.id}/sd/jobs/${r.id}/cancel`, { method: "POST", body: {} }).catch(() => {}); }
  await saveChat(cur);
  await watchChatGen(g, paint);
}

async function watchChatGen(g, paint) {
  for (;;) {
    let j;
    try { j = await api(`/api/node/${g.node}/sd/jobs/${g.job}`); } catch (ex) {
      if (/404|沒有這/.test(ex.message)) { Object.assign(g, { state: "gone" }); paint(); return; }
      await new Promise((ok) => setTimeout(ok, 3000)); continue;
    }
    g._p = j.total ? `${j.phase}　${j.step}/${j.total} 步` : j.phase;
    g._pct = j.total ? Math.floor((j.step / j.total) * 100) : 0;
    if (j.state === "running") { paint(); await new Promise((ok) => setTimeout(ok, 2000)); continue; }
    g.state = j.state === "done" ? "done" : "failed";
    if (j.state !== "done") g.error = j.error || { cancelled: "已取消", interrupted: "代理重啟過，這件沒產完" }[j.state] || j.state;
    if (j.suspect) g.suspect = j.suspect;
    paint();
    return;
  }
}

async function genMedia(g) {
  const key = `${g.node}/${g.job}`;
  if (CHAT2.media[key]) return CHAT2.media[key];
  const out = [];
  for (let i = 0; i < (g.count || 1); i++) {
    try {
      const r = await api(`/api/node/${g.node}/sd/jobs/${g.job}/output/${i}`);
      const bin = Uint8Array.from(atob(r.b64), (ch) => ch.charCodeAt(0));
      out.push({ ...r, url: URL.createObjectURL(new Blob([bin], { type: r.mime })), b64: r.b64 });
    } catch (ex) { if (!i) throw ex; }
  }
  CHAT2.media[key] = out;
  return out;
}

/* ---- 頁面 */

function clearedNote() {
  return el("p", "note warn", `管理者在${taipei(CHAT2.cleared.at)}（台北時間）清除了這台的對話（${int(CHAT2.cleared.chats)}則）`);
}

async function viewChat() {
  const main = $("#main");
  const v = S.view;
  if (!S.providers) {
    try { S.providers = usableProviders(await api("/api/providers")); } catch (_) { S.providers = []; }
  }
  await migrateOldChats();
  await loadChatList();                         // 每次進來都重抓：管理者可能剛清除了這台的對話
  await freshenChat();
  if (S.view !== v) return;
  main.textContent = "";
  const wrap = el("div", "wrap chat-wrap");
  main.appendChild(wrap);
  wrap.appendChild(el("div", "crash-holder"));         // 模型崩潰停下來時的橫幅（pages.js的syncCrashBanner管）
  syncCrashBanner();
  const targets = chatTargets2(CHAT2.cur?.target);
  const shell = el("section", "card chat-shell");
  shell.classList.toggle("side-hidden", chatSideHidden());
  wrap.appendChild(shell);
  // 沒有對話模型也沒有紀錄：有連得上的機器就照樣進對話頁（畫圖、做影片不用先載入對話模型），連機器都沒有才擋
  if (!targets.length && !CHAT2.list.length && !curNode()?.online) {
    shell.classList.add("chat-none");
    shell.appendChild(el("h2", null, "還沒有可以對話的模型"));
    shell.appendChild(el("p", "small muted", "到「模型 › 執行模型」啟動一顆，或請管理者在「設定 › 第三方 API」加一個服務。"));
    if (CHAT2.cleared) shell.appendChild(clearedNote());
    const b = el("button", "btn primary", "去執行");
    b.onclick = () => go("run");
    shell.appendChild(b);
    return;
  }
  let cur = CHAT2.cur && (CHAT2.cur.id || CHAT2.cur.msgs.length || CHAT2.cur.draft || CHAT2.cur.images?.length) ? CHAT2.cur : null;
  if (!cur) cur = CHAT2.cur = newChat(targets[0]?.key || "");
  if (targets.length && !targets.some((t) => t.key === cur.target)) cur.target = targets[0].key;

  // ---- 左：對話紀錄（可收合；窄螢幕變成抽屜）
  const side = el("aside", "chat-side");
  side.classList.toggle("open", CHAT2.sideOpen);
  const newB = el("button", "btn primary", "＋ 新對話");
  const search = el("input", "chat-search");
  search.type = "search";
  search.placeholder = "搜尋對話（標題與內容）";
  search.value = CHAT2.q;
  const listBox = el("div", "chat-list");
  const filt = el("div", "chat-filter");
  const fAll = el("button", "chip-btn", "全部");
  const fFav = el("button", "chip-btn", "收藏");
  const catSel = el("select", "chat-cat");
  catSel.setAttribute("aria-label", "依分類或標籤篩選");
  const pickB = el("button", "chip-btn", "選取");
  pickB.title = "勾選好幾則對話一次刪除";
  filt.append(fAll, fFav, catSel, pickB);
  const bulk = el("div", "chat-bulk");
  bulk.hidden = true;
  const sideX = el("button", "btn sm chat-side-x", "收起");
  sideX.title = "收起對話紀錄（寬螢幕會記住）";
  sideX.onclick = () => {
    CHAT2.sideOpen = false;
    side.classList.remove("open");
    if (window.matchMedia("(min-width: 861px)").matches) { chatSideHidden(true); shell.classList.add("side-hidden"); }
  };
  const sideTop = el("div", "chat-side-top");
  sideTop.append(newB, sideX);
  const ioB = el("button", "btn sm", "匯入與備份");
  ioB.title = "把匯出的對話檔放回來，或從每日備份找回刪掉的對話";
  ioB.onclick = () => openChatBackup(async () => { await loadChatList(); drawSide(); });
  const kbNav = el("button", "btn sm", "管理知識庫");
  kbNav.onclick = () => goPage("kb");
  const sideEnd = el("div", "chat-side-top chat-side-end");
  sideEnd.append(kbNav, ioB);
  side.append(sideTop, search, filt, bulk, listBox, sideEnd);
  const mainCol = el("div", "chat-main");
  shell.append(side, mainCol);
  paneResizer(shell, { name: "--chat-side", key: "xconsole-chat-side", def: 260, min: 200, max: 520, edge: "left", label: "調整對話紀錄欄寬" });

  // 換對話、刪對話是使用者自己按的，整頁換掉；搜尋與存檔後只重畫左邊清單（drawSide）
  const pickChat = async (it) => {
    if (cur.busy) { toast("回答還在產生，先按停止再換對話", "bad"); return; }
    try { CHAT2.cur = await openChat(it.id); } catch (ex) { toast(ex.message, "bad"); return; }
    CHAT2.sideOpen = false;
    viewChat();
  };
  const dropChat = (it) => modal({ title: "刪除這則對話", bodyNode: el("p", null, `「${it.title}」連同附圖會從主控台刪掉。每日備份裡最多再留7天，要找回來請按左下的「匯入與備份」。`), confirmText: "刪除", danger: true,
    onConfirm: async () => {
      try { await api(`/api/chats/${it.id}/delete`, { method: "POST", body: {} }); } catch (ex) { toast(ex.message, "bad"); return; }
      if (cur.id === it.id) CHAT2.cur = null;
      await loadChatList();
      viewChat();
    } });
  const setFav = async (it, on) => {
    try { await api(`/api/chats/${it.id}/meta`, { method: "POST", body: { fav: on } }); } catch (ex) { toast(ex.message, "bad"); return; }
    it.fav = on;
    drawSide();
  };
  const drawSide = () => {
    listBox.textContent = "";
    if (CHAT2.cleared) listBox.appendChild(clearedNote());
    fAll.setAttribute("aria-pressed", String(CHAT2.filter !== "fav"));
    fFav.setAttribute("aria-pressed", String(CHAT2.filter === "fav"));
    // 篩選選單：分類的值是分類名，標籤的值前面加「#」（分類名不會以#開頭：編輯時會擋）
    const cats = [...new Set(CHAT2.list.map((it) => it.category).filter(Boolean))].sort();
    const tags = [...new Set(CHAT2.list.flatMap((it) => it.tags || []))].sort();
    const keys = [...cats, ...tags.map((t) => "#" + t)];
    if (CHAT2.cat && !keys.includes(CHAT2.cat)) CHAT2.cat = "";
    catSel.textContent = "";
    catSel.appendChild(Object.assign(el("option", null, "所有分類與標籤"), { value: "" }));
    const og = (label, list) => {
      if (!list.length) return;
      const g = el("optgroup");
      g.label = label;
      list.forEach(([v, t]) => { const o = el("option", null, t); o.value = v; o.dataset.i18nSkip = ""; g.appendChild(o); });
      catSel.appendChild(g);
    };
    og("分類", cats.map((c) => [c, c]));
    og("標籤", tags.map((t) => ["#" + t, "#" + t]));
    catSel.value = CHAT2.cat;
    catSel.hidden = !keys.length;
    const hit = (it) => !CHAT2.cat || (CHAT2.cat.startsWith("#") ? (it.tags || []).includes(CHAT2.cat.slice(1)) : it.category === CHAT2.cat);
    const rows = CHAT2.list.filter((it) => (CHAT2.filter !== "fav" || it.fav) && hit(it));
    drawBulk(rows);
    if (!rows.length) listBox.appendChild(el("p", "small muted", CHAT2.q ? "找不到符合的對話。" : CHAT2.filter === "fav" ? "還沒有收藏的對話；在對話旁按星號收藏。"
      : CHAT2.cat ? "沒有符合這個分類或標籤的對話。" : "還沒有存下來的對話。"));
    rows.forEach((it) => {
      const row = el("div", "chat-item");
      if (cur.id === it.id) row.setAttribute("aria-current", "true");
      if (CHAT2.picking) {
        const cb = el("input");
        cb.type = "checkbox";
        cb.className = "chat-pick";
        cb.checked = CHAT2.picked.has(it.id);
        cb.setAttribute("aria-label", "選取這則對話");
        cb.onchange = (e) => { if (e.target.checked) CHAT2.picked.add(it.id); else CHAT2.picked.delete(it.id); drawBulk(rows); };
        row.appendChild(cb);
      }
      const star = el("button", "icon-btn chat-star" + (it.fav ? " on" : ""));
      star.innerHTML = STAR_SVG;
      star.setAttribute("aria-label", it.fav ? "取消收藏" : "收藏");
      star.setAttribute("aria-pressed", String(!!it.fav));
      star.title = it.fav ? "取消收藏" : "收藏";
      star.onclick = () => setFav(it, !it.fav);
      const b = el("button", "chat-item-main");
      b.appendChild(el("span", "chat-item-t", it.title || "新對話"));
      const when = new Date(it.updated * 1000).toLocaleString(uiLocale(), { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false });
      b.appendChild(el("span", "small muted", it.snippet || `${when}・${int(it.n_msgs || 0)}則`));
      if (it.category || it.tags?.length) {
        const lab = el("span", "chat-labels");
        if (it.category) lab.appendChild(el("span", "chip idle", it.category));
        (it.tags || []).forEach((t) => lab.appendChild(el("span", "chat-tag", "#" + t)));
        b.appendChild(lab);
      }
      b.onclick = () => pickChat(it);
      const ren = el("button", "icon-btn", "編輯");
      ren.title = "改標題、分類與標籤";
      ren.onclick = () => editChat(it, CHAT2.list, () => { if (cur.id === it.id) cur.title = it.title; drawSide(); });
      const del = el("button", "icon-btn danger-t", "刪除");
      del.onclick = () => dropChat(it);
      row.append(star, b, ren, del);
      listBox.appendChild(row);
    });
  };
  // 批次刪除：先按「選取」，勾好再刪；「全選」只選目前篩出來的那些
  function drawBulk(rows) {
    pickB.setAttribute("aria-pressed", String(!!CHAT2.picking));
    pickB.textContent = CHAT2.picking ? "完成" : "選取";
    bulk.hidden = !CHAT2.picking;
    if (!CHAT2.picking) return;
    CHAT2.picked = new Set([...CHAT2.picked].filter((id) => CHAT2.list.some((it) => it.id === id)));
    bulk.textContent = "";
    const all = el("button", "btn sm", rows.length && rows.every((it) => CHAT2.picked.has(it.id)) ? "全部取消" : "全選");
    all.onclick = () => {
      const on = !rows.every((it) => CHAT2.picked.has(it.id));
      rows.forEach((it) => { if (on) CHAT2.picked.add(it.id); else CHAT2.picked.delete(it.id); });
      drawSide();
    };
    const del = el("button", "btn sm danger", `刪除所選（${CHAT2.picked.size}）`);
    del.disabled = !CHAT2.picked.size;
    del.onclick = () => dropMany([...CHAT2.picked]);
    bulk.append(all, del);
  }
  const dropMany = (ids) => modal({ title: `刪除${ids.length}則對話`, bodyNode: el("p", null, `勾選的${ids.length}則對話連同附圖會從主控台刪掉。每日備份裡最多再留7天，要找回來請按左下的「匯入與備份」。`),
    confirmText: "刪除", danger: true, onConfirm: async () => {
      if (cur.busy && ids.includes(cur.id)) { toast("回答還在產生，先按停止再刪", "bad"); return; }
      let ok = 0;
      const bad = [];
      for (const id of ids) {
        try { await api(`/api/chats/${id}/delete`, { method: "POST", body: {} }); ok += 1; CHAT2.picked.delete(id); } catch (ex) { bad.push(ex.message); }
      }
      if (ids.includes(cur.id)) CHAT2.cur = null;
      toast(bad.length ? `刪了${ok}則，${bad.length}則沒刪成：${bad[0]}` : `已刪除${ok}則對話`, bad.length ? "bad" : "ok");
      if (!CHAT2.picked.size) CHAT2.picking = false;
      await loadChatList();
      viewChat();
    } });
  pickB.onclick = () => { CHAT2.picking = !CHAT2.picking; CHAT2.picked = new Set(); drawSide(); };
  fAll.onclick = () => { CHAT2.filter = "all"; drawSide(); };
  fFav.onclick = () => { CHAT2.filter = "fav"; drawSide(); };
  catSel.onchange = (e) => { CHAT2.cat = e.target.value; drawSide(); };
  CHAT2.drawSide = drawSide;
  drawSide();
  let qT;
  search.oninput = (e) => { const q = e.target.value.trim(); clearTimeout(qT); qT = setTimeout(async () => { CHAT2.q = q; await loadChatList(); drawSide(); }, 250); };
  newB.onclick = () => {
    if (cur.busy) { toast("回答還在產生，先按停止再開新對話", "bad"); return; }
    CHAT2.cur = newChat(sel.value || targets[0]?.key || "");
    CHAT2.sideOpen = false;
    viewChat();
  };

  // ---- 右：頂列
  const bar = el("div", "chat-bar");
  const sideT = el("button", "btn sm chat-side-t", "對話紀錄");
  sideT.onclick = () => {
    if (shell.classList.contains("side-hidden") && window.matchMedia("(min-width: 861px)").matches) {
      chatSideHidden(false);
      shell.classList.remove("side-hidden");
      return;
    }
    CHAT2.sideOpen = !CHAT2.sideOpen;
    side.classList.toggle("open", CHAT2.sideOpen);
  };
  const sel = el("select", "chat-target");
  const grp = {};
  targets.forEach((t) => {
    if (!grp[t.group]) { grp[t.group] = el("optgroup"); grp[t.group].label = t.group; sel.appendChild(grp[t.group]); }
    const o = el("option", null, t.label + (t.origin ? `（${t.origin}）` : t.cn ? "（中國來源）" : ""));
    o.value = t.key;
    grp[t.group].appendChild(o);
  });
  if (!targets.length) { const o = el("option", null, "（還沒有載入對話模型：可以直接畫圖、做影片）"); o.value = ""; sel.appendChild(o); sel.disabled = true; }
  sel.value = cur.target;
  // 第三方API沒有勾選過模型的：把它提供的其他模型也列出來（每家最多30個），不必回設定頁改預設模型
  targets.filter((t) => t.prov && !t.prov.models?.length && t.model === t.prov.default_model).forEach((t0) => {
    provModels(t0.prov).then((ids) => {
      const more = ids.filter((id) => id !== t0.prov.default_model);
      if (!more.length || !sel.isConnected) return;
      const g = el("optgroup");
      g.label = `${t0.prov.name}的其他模型`;
      more.forEach((id) => {
        const t = provTarget(t0.prov, id);
        if (!targets.some((x) => x.key === t.key)) targets.push(t);
        const o = el("option", null, `${t0.prov.name}・${id}`);
        o.value = t.key;
        o.dataset.i18nSkip = "";
        g.appendChild(o);
      });
      // 存著的對話用的那個模型先前放在第三方API那組：搬到這組，不要出現兩次
      [...grp["第三方 API"]?.children || []].forEach((o) => { if (o.value.includes("|") && more.some((id) => provTarget(t0.prov, id).key === o.value)) o.remove(); });
      sel.appendChild(g);
      sel.value = cur.target;
    }).catch(() => {});
  });
  const status = el("span", "small muted chat-status");
  const thinkS = el("select", "chat-think");
  thinkS.setAttribute("aria-label", "思考強度");
  const outB = el("button", "btn sm", "問題清單");
  outB.title = "列出這則對話的每個提問，點一下跳過去；也可以選回答時畫面怎麼捲";
  outB.setAttribute("aria-haspopup", "true");
  const setB = el("button", "btn sm", "對話設定");
  const expS = selectInput([["", "匯出…"], ["md", "匯出Markdown"], ["json", "匯出JSON"]], "");
  expS.className = "chat-exp";
  expS.setAttribute("aria-label", "匯出這則對話");
  bar.append(sideT, sel, status, thinkS, outB, setB, expS);
  mainCol.appendChild(bar);
  const tgt = () => targets.find((t) => t.key === sel.value);
  const syncStatus = () => {
    const t = tgt();
    if (!t) { status.textContent = "這則對話的模型目前沒有在執行"; return; }
    const st = cur.settings || {};
    const tuned = CHAT_PARAMS.some(([k]) => st[k] !== undefined && st[k] !== "") || st.system;
    status.textContent = (t.local ? `本機執行・對話不離開這台${cur.lastSpeed ? `・${fmt(cur.lastSpeed, 1)} tok/s` : ""}`
      : `第三方 API・對話內容會送到 ${t.prov.name}${t.cn ? "・中國來源，政府案不得使用" : ""}`)
      + (t.ctx ? `・上下文 ${int(t.ctx)}` : "") + (tuned ? "・已自訂設定" : "") + (cur.summary ? `・已壓縮前 ${cur.summary.upto} 則` : "");
    status.classList.toggle("warn-t", !t.local);
    status.title = status.textContent;               // 視窗窄時這行會截掉，移上去看得到全文
  };
  setB.onclick = () => openChatSettings(cur, tgt(), () => { syncStatus(); if (cur.id) saveChat(cur); });
  expS.onchange = (e) => { const k = e.target.value; e.target.value = ""; if (k === "json") exportChatJson(cur); else if (k) exportChat(cur); };
  outB.onclick = () => openOutline(outB, cur, (m) => { box.scrollTop = topIn(box, m._el) - 8; });
  // 思考強度：只影響之後的請求，不用重新載入模型；選不了的時候講原因
  const syncThink = () => {
    const t = tgt();
    const opts = thinkChoices(t);
    const old = t?.local && (t.s.caps || []).includes("思考") && !opts.length;
    thinkS.textContent = "";
    (opts.length ? opts : [""]).forEach((k) => {
      const two = k && !opts.includes("high");           // 只有開關的模型：選項寫「開」，不寫看起來有強弱的「中」
      const o = el("option", null, !opts.length ? "思考：不支援" : `思考：${two && k !== "off" ? "開" : THINK_ZH[k]}`);
      o.value = k;
      thinkS.appendChild(o);
    });
    thinkS.value = thinkLevel(cur, t);
    thinkS.disabled = !opts.length;
    thinkS.title = !t ? "先選一個模型" : !t.local && !opts.length ? "對方回覆這個模型不收思考強度，會照它自己的方式回答"
      : old ? "這台的代理是舊版，還不能調思考強度；請管理者更新代理" : !opts.length ? "這個模型不會先思考再回答，沒有強度可以調"
        : `自動：照模型自己的設定${t.local ? `（現在是${t.thinkDefault ? "會先思考" : "直接回答"}）` : ""}。關：直接回答，最快。低到高：先想再答，越高想得越久，難題答得比較好。`
          + (t.local ? "" : "第三方API的模型不一定收這個設定，不收時會告訴你。");
  };
  thinkS.onchange = (e) => {
    cur.settings = { ...(cur.settings || {}), think: e.target.value || undefined };
    if (cur.id) saveChat(cur);
  };
  const thinkBody = (t) => { const v = thinkLevel(cur, t); return v ? { think_level: v } : {}; };

  const box = el("div", "chat-box");
  mainCol.appendChild(box);
  const noteRow = el("div", "small muted chat-note");
  noteRow.hidden = true;
  const setNote = (s) => { noteRow.textContent = s; noteRow.hidden = !s; };

  const drawAll = () => {
    box.textContent = "";
    if (!cur.msgs.length) {
      const e = el("div", "chat-empty");
      e.append(el("h3", null, "有什麼可以幫你？"), el("p", "small muted", tgt()?.local === false ? "這個模型在外部服務，對話會送出去。" : "模型跑在你自己的機器上，對話不會上傳。"));
      const ex = el("div", "chips chat-ex");
      ["用 HTML 做一個會動的時鐘", "幫我把這段話改得更正式", "畫一張雪地裡的紅色狐狸", "解釋什麼是 MoE 模型"].forEach((x) => {
        const b = el("button", "chip-btn", x);
        b.onclick = () => { ta.value = x; cur.draft = x; ta.focus(); };
        ex.appendChild(b);
      });
      e.appendChild(ex);
      box.appendChild(e);
    }
    if (cur.summary?.upto) {
      const d = el("details", "chat-sum small");
      d.appendChild(el("summary", null, `前 ${cur.summary.upto} 則已壓縮成摘要送給模型（原文照留在下面）`));
      d.appendChild(el("div", "muted", cur.summary.text));
      box.appendChild(d);
    }
    cur.msgs.forEach((m, i) => box.appendChild(chatBubble(m, i, acts)));
    // 問題存下來了、回答還沒開始網頁就關掉：留一個重新回答的入口
    if (!cur.busy && cur.msgs.length && cur.msgs[cur.msgs.length - 1].role === "user") {
      const p = el("p", "note", "這個問題還沒有回答。");
      const b = el("button", "btn sm primary", "現在回答");
      b.onclick = () => {
        p.remove();
        const reply = { role: "assistant", content: "", pending: true };
        cur.msgs.push(reply);
        box.appendChild(chatBubble(reply, cur.msgs.length - 1, acts));
        answer(reply, cur.msgs.slice(0, -1));
      };
      p.appendChild(b);
      box.appendChild(p);
    }
    box.scrollTop = box.scrollHeight;
  };

  // ---- 輸入列
  const inputRow = el("div", "chat-input");
  const ta = el("textarea");
  ta.rows = 2;
  ta.value = cur.draft || "";
  ta.oninput = (e) => { cur.draft = e.target.value; };
  inputResizer(inputRow, ta);
  const tools = el("div", "chat-tools");
  const attach = el("input");
  attach.type = "file";
  attach.multiple = true;
  attach.hidden = true;
  const attBtn = el("button", "btn sm", "附件");
  const toolB = el("button", "btn sm toggle", "工具");
  const toolPick = el("button", "btn sm tool-pick", "選擇工具");
  toolPick.setAttribute("aria-haspopup", "true");
  toolPick.title = "逐項開關模型可以用的工具，MCP服務依服務分組";
  const kbB = el("button", "btn sm toggle", "知識庫");
  kbB.setAttribute("aria-haspopup", "true");
  kbB.title = "勾選要查的知識庫：回答前先到裡面找，答案會附出處，點編號看得到原文";
  const pcB = el("button", "btn sm toggle", "操作電腦");
  const imgB = el("button", "btn sm toggle", "畫圖");
  const vidB = el("button", "btn sm toggle", "影片");
  const docsRow = el("div", "chat-docs");
  const syncMode = () => {
    imgB.setAttribute("aria-pressed", String(cur.mode === "image"));
    vidB.setAttribute("aria-pressed", String(cur.mode === "video"));
    pcB.setAttribute("aria-pressed", String(cur.mode === "computer"));
    pcB.title = "讓看得懂圖的模型看這台的螢幕、控制滑鼠鍵盤，一步一步完成你交代的事；預設每一步都先問你";
    toolB.setAttribute("aria-pressed", String(!!cur.settings?.tools));
    const nKb = cur.settings?.kbs?.length || 0;
    kbB.setAttribute("aria-pressed", String(nKb > 0));
    kbB.textContent = nKb ? `知識庫（${nKb}）` : "知識庫";
    const t = tgt();
    toolB.disabled = !t;
    toolPick.hidden = !t || !cur.settings?.tools || (!t.local && !curNode());
    toolB.title = !t ? "先在上面選一個模型" : !t.local ? "讓第三方API的模型呼叫工具：查時間、計算機、讀網頁、聯網搜尋、MCP服務；工具在主控台執行，工作資料夾的檔案工具只給本機模型"
      : isAdmin() ? "讓模型呼叫工具：查主控台、讀網頁、聯網搜尋、讀寫Agent工作資料夾、執行指令；寫檔與執行指令會先問你"
        : "讓模型呼叫工具：讀網頁、聯網搜尋、讀寫你自己的Agent工作資料夾；寫檔會先問你";
    ta.placeholder = cur.mode === "computer" ? "交代電腦要做的事，例：打開記事本，寫一段會議通知並存到桌面。Enter 送出"
      : cur.mode === "image" ? "描述想要的畫面，可以說「直式」「畫4張」（一次最多8張）；附一張圖，或接著說「把背景換成海邊」就是改圖。Enter 送出"
      : cur.mode === "video" ? "描述影片內容，可以說「直式」「5秒」；附一張圖當第一格。Enter 送出"
      : "問點什麼（Enter 送出，Shift+Enter 換行）；要畫圖或做影片先按下面的「畫圖」「影片」，或打 /畫、/影片";
  };
  pcB.onclick = async () => {
    if (cur.mode === "computer") { cur.mode = "chat"; syncMode(); return; }
    const t = tgt();
    const n = t?.local ? t.n : curNode();
    if (!t) { toast("先在上面選一個模型", "bad"); return; }
    if (t.local && !t.vision) { toast("操作電腦要用看得懂圖的模型（標了「看圖」的）；先在上面換一個", "bad"); return; }
    let st;
    try { st = await api(`/api/node/${n.id}/desktop/status`); } catch (ex) { toast(ex.message, "bad"); return; }
    if (!st.enabled) { toast(`${n.name} 沒有開「讓模型操作這台的桌面」：請管理者到 設定 › 機器 › 這台的設定 打開`, "bad"); return; }
    if (!st.available) { toast(st.why || "這台現在不能操作桌面", "bad"); return; }
    const d = el("div");
    d.append(el("p", null, `打開後，模型可以看 ${n.name} 的螢幕，並控制滑鼠和鍵盤完成任務。預設每一步操作前都會先問你；隨時按「停止」可以中止。`),
      el("p", "note warn", "建議：先關掉含有隱私的視窗；不要讓它處理付款、轉帳、刪除檔案、輸入密碼。本機模型操作電腦的準確度有限，複雜的事可能做不到。"),
      el("p", "small muted", "在同一台電腦上操作時，這個網頁也會出現在螢幕上：可以用手機或另一台電腦開主控台看進度與按允許，或按「這次都允許」後把瀏覽器縮到最小。"));
    modal({ title: "允許模型操作這台電腦？", bodyNode: d, confirmText: "允許", onConfirm: () => { cur.mode = "computer"; cur.pcNode = n.id; syncMode(); ta.focus(); } });
  };
  imgB.onclick = () => { cur.mode = cur.mode === "image" ? "chat" : "image"; syncMode(); ta.focus(); };
  vidB.onclick = () => { cur.mode = cur.mode === "video" ? "chat" : "video"; syncMode(); ta.focus(); };
  toolB.onclick = () => { cur.settings = { ...(cur.settings || {}), tools: !cur.settings?.tools }; if (!cur.settings.tools) delete cur.settings.tools; syncMode(); };
  const setKbs = (ids) => {
    cur.settings = { ...(cur.settings || {}), kbs: ids };
    if (!ids.length) delete cur.settings.kbs;
    syncMode();
    if (cur.id) saveChat(cur);
  };
  kbB.onclick = () => openKbMenu(kbB, cur.settings?.kbs, setKbs);
  toolPick.onclick = (e) => { e.stopPropagation(); const t = tgt(); const nid = t?.local ? t.n.id : curNode()?.id; if (nid) openToolMenu(toolPick, nid); };
  const drawDocs = () => {
    docsRow.textContent = "";
    cur.images.forEach((src, i) => {
      const c = el("span", "chat-thumb");
      const im = el("img");
      im.src = imgSrc(src);
      im.alt = `附圖${i + 1}`;
      im.title = "點一下看大圖";
      im.onclick = () => openImages(cur.images.map((x, k) => ({ url: imgSrc(x), name: `附圖${k + 1}.png`, mime: "image/png" })), i);
      const x = el("button", "chat-thumb-x", "×");
      x.setAttribute("aria-label", `拿掉附圖${i + 1}`);
      x.onclick = () => { cur.images.splice(i, 1); drawDocs(); };
      c.append(im, x);
      docsRow.appendChild(c);
    });
    const from = cur.summary?.upto || 0;
    const plan = docPlan(cur, [...cur.msgs.slice(from).filter((m) => !m.pending && !m.error), { role: "user", content: ta.value, docs: cur.docs.filter((d) => !d.busy) }], tgt());
    cur.docs.forEach((d, i) => {
      const n = plan.get(d) ?? 0;
      const c = el("span", "chat-doc", d.busy ? `${d.name}（讀取中…）` : docLabel(d, n));
      if (!d.busy && n < d.full) {
        c.classList.add("cut");
        const k = el("button", "link-btn", "改放進知識庫");
        k.title = "提問時只找出相關的段落給模型，不必整份塞進去";
        k.onclick = () => kbFromFiles([d.file], (kid) => {
          cur.docs.splice(cur.docs.indexOf(d), 1);
          drawDocs();
          setKbs([...new Set([...(cur.settings?.kbs || []), kid])]);
        });
        c.appendChild(k);
      }
      if (!d.busy) {
        const x = el("button", null, "×");
        x.setAttribute("aria-label", `拿掉 ${d.name}`);
        x.onclick = () => { cur.docs.splice(i, 1); drawDocs(); };
        c.appendChild(x);
      }
      docsRow.appendChild(c);
    });
    docsRow.hidden = !cur.images.length && !cur.docs.length;
  };
  attBtn.onclick = () => attach.click();
  attach.accept = DOC_ACCEPT + ",image/png,image/jpeg,image/webp";
  attBtn.title = `附文件（${KB_FILE_EXAMPLES}）或圖片（看圖、改圖、影片第一格）；一則最多${CHAT_IMG_MAX}張圖、5個檔案，也可以把檔案拖進視窗任何地方`;
  attach.onchange = (e) => { const files = [...e.currentTarget.files]; e.currentTarget.value = ""; addFiles(files); };
  // 拖檔進輸入區、在輸入框貼上截圖：跟按「附件」走同一條路（同樣的大小與數量上限）
  inputRow.addEventListener("dragover", (e) => { if ([...(e.dataTransfer?.types || [])].includes("Files")) { e.preventDefault(); inputRow.classList.add("drop"); } });
  inputRow.addEventListener("dragleave", (e) => { if (!inputRow.contains(e.relatedTarget)) inputRow.classList.remove("drop"); });
  inputRow.addEventListener("drop", (e) => {
    inputRow.classList.remove("drop");
    const files = [...(e.dataTransfer?.files || [])];
    if (!files.length) return;
    e.preventDefault();
    addFiles(files);
  });
  ta.addEventListener("paste", (e) => {
    const files = [...(e.clipboardData?.files || [])].filter((f) => /^image\//.test(f.type));
    if (!files.length) return;                 // 一般文字照常貼上
    e.preventDefault();
    addFiles(files.map((f, i) => (f.name && f.name !== "image.png" ? f : new File([f], `截圖${i ? i + 1 : ""}.png`, { type: f.type }))));
  });
  async function addFiles(files) {
    for (const f of files) {
      if (/^image\/(png|jpeg|webp)$/.test(f.type)) {
        if (cur.images.length >= CHAT_IMG_MAX) { toast(`一則最多附 ${CHAT_IMG_MAX} 張圖`, "bad"); continue; }
        try { cur.images.push(await chatImage(f)); } catch (ex) { toast(ex.message, "bad"); }
        drawDocs();
        continue;
      }
      if (/^image\//.test(f.type)) { toast(`${f.name}：圖片只收PNG、JPEG、WebP`, "bad"); continue; }
      if (cur.docs.length >= 5) { toast("一則最多附 5 個檔案", "bad"); break; }
      if (f.size > 15 * 1024 * 1024) { toast(`${f.name}超過15 MB；這麼大的檔案請放進知識庫，提問時再勾選它`, "bad"); continue; }
      const d = { name: f.name, busy: true, file: f };
      cur.docs.push(d);
      drawDocs();
      try {
        const r = await api("/api/extract", { method: "POST", body: { name: f.name, b64: await readB64(f) } });
        Object.assign(d, { busy: false, text: r.text, chars: r.text.length, full: r.chars, truncated: r.truncated });
      } catch (ex) {
        cur.docs.splice(cur.docs.indexOf(d), 1);
        toast(`${f.name}：${ex.message}`, "bad");
      }
      drawDocs();
    }
  }
  const send = el("button", "btn primary", "送出");
  const stopB = el("button", "btn sm danger", "停止");
  stopB.hidden = true;
  // 工具每個人都有（能用哪些由主控台依身分決定）；操作電腦只有管理員能用：一般使用者不顯示，伺服器端也擋
  const mic = voiceButton(ta);
  tools.append(attach, attBtn, kbB, toolB, toolPick, ...(isAdmin() ? [pcB] : []), imgB, vidB, ...(mic ? [mic] : []), el("span", "spacer"), stopB, send);
  dropTarget("附到這則對話", (files) => addFiles(files));
  inputRow.append(docsRow, ta, tools);
  drawDocs();
  mainCol.append(noteRow, inputRow);
  sel.onchange = (e) => {
    const v = e.target.value;
    if (v.startsWith("load:")) { loadFromChat(v.slice(5)); return; }
    cur.target = v; syncMode(); syncStatus(); syncThink(); drawDocs(); if (!cur.msgs.length) drawAll(); if (cur.id) saveChat(cur);
  };
  // 已下載、還沒在跑的模型也列進來，選了就載入：不必先跑去執行頁（維運與管理員才能換模型）
  const ln = curNode();
  if (canOperate() && ln?.online) {
    api(`/api/node/${ln.id}/library`).then((lib) => {
      const idle = (lib.gguf || []).concat(lib.strata || [], [...(lib.basalt || []), ...sideModels(lib).mlx].map((m) => ({ ...m, plan: sidePlan(m) }))).filter((m) => !m.in_use && !m.embedding);
      if (!idle.length || !sel.isConnected) return;
      const g = el("optgroup");
      g.label = `${ln.name}已下載・選了就載入`;
      idle.forEach((m) => {
        const o = el("option", null, `${m.name}${m.quant ? "・" + m.quant : ""}・${fmt(m.size_gib)} GiB${m.plan?.level === "no" ? "（放不下）" : ""}`);
        o.value = `load:${m.id}`;
        o.disabled = m.plan?.level === "no";
        g.appendChild(o);
      });
      sel.appendChild(g);
      sel.disabled = false;
      CHAT2.idle = { node: ln.id, models: idle };
    }).catch(() => {});
  }
  const loadFromChat = (mid) => {
    sel.value = cur.target || "";
    const m = CHAT2.idle?.models.find((x) => x.id === mid);
    const n = (S.fleet?.nodes || []).find((x) => x.id === CHAT2.idle?.node);
    if (!m || !n) return;
    const slot = runningSlot(n) || llmSlots(n)[0] || null;
    const d = el("div");
    d.appendChild(el("p", null, slot?.busy ? `會換掉${n.name}現在在跑的「${slot.model}」，載入期間對話與API都暫停。`
      : `在${n.name}載入「${m.name}」。`));
    if (m.plan?.level === "disk") d.appendChild(el("p", "note warn", "這顆要用到硬碟才放得下，能跑但很慢。"));
    d.appendChild(el("p", "small muted", "要調上下文長度、思考、區網存取，到「模型 › 執行模型」載入。"));
    modal({ title: `載入${m.name}？`, bodyNode: d, confirmText: "載入", onConfirm: async () => {
      status.textContent = `正在載入${m.name}…（大模型要一兩分鐘）`;
      sel.disabled = true;
      let s = slot;
      try {
        if (!s) s = (await api(`/api/node/${n.id}/slots/add`, { method: "POST", body: { type: "empty", role: "主模型", tier: "", caps: ["文字"] } })).slot;
        const body = m.engine === "llama" ? { engine: "llama", model: m.id, ...(m.plan?.level === "disk" ? { allow_disk: true } : {}) }
          : isSide(m) ? { engine: m.engine, model: m.id } : { pack: m.pack, native: m.native };
        const r = await api(`/api/node/${n.id}/slot/${s.id}/model`, { method: "POST", body });
        toast(`已載入${r.model || m.name}`, "ok");
        (r.warnings || []).forEach((w) => toast(w, "warn"));
        showAutoKey(n.id, s.id, r);
        cur.target = `slot:${n.id}:${s.id}`;
        if (cur.id) saveChat(cur);
      } catch (ex) {
        toast(ex.data?.admit ? `${m.name}放不下：${ex.data.admit.reasons.join("；")}` : `載入失敗：${ex.message}`, "bad");
      }
      await refresh();
      if (S.view === v) viewChat();
    } });
  };
  syncMode();
  syncStatus();
  syncThink();

  const lock = (on) => {
    cur.busy = on; send.disabled = on; stopB.hidden = !on;
    if (on) cur._genStop = false;
    box.querySelectorAll(".msg-acts button, .msg-acts select").forEach((b) => { if (!b.closest(".pc-pending")) b.disabled = on; });
  };
  const paintOf = (m) => () => paintReply(m, box, false, acts);

  // 產生一則回答（新的、重新生成、調整回答、接著寫共用）。msgs：這則之前的對話
  // rewrite：拿現在這個回答照這句話改寫；version：留下舊版本；more：接在這則已經寫的後面
  async function answer(reply, msgs, { rewrite, version, more } = {}) {
    const t = tgt();
    if (!t) { toast("這則對話的模型目前沒有在執行，先在上面換一個", "bad"); return; }
    const was = reply.content, st = cur.settings || {};
    let hits = rewrite || more ? reply.cites || [] : [];
    if (version) {
      if (!reply.alts?.length) reply.alts = [altOf(reply)];
      useAlt(reply, { content: "", error: undefined, pending: true });
    }
    Object.assign(reply, { cut: undefined, error: undefined, _open: true });
    paintReply(reply, box, false, acts);
    lock(true);
    const t0 = performance.now(), t0w = Date.now();
    let savedAt = t0, gap = PARTIAL_SAVE_MS;
    const paint = () => {
      paintReply(reply, box, false, acts);
      if (reply.alts || performance.now() - savedAt < gap) return;
      const at = performance.now();
      savedAt = Infinity;                                  // 上一次還沒存完就不再排下一次
      saveChat(cur, true).then(() => { savedAt = performance.now(); gap = Math.max(PARTIAL_SAVE_MS, (savedAt - at) * 20); });
    };
    cur.ctl = new AbortController();
    const signal = cur.ctl.signal;
    try {
      let know = "";
      if (st.kbs?.length && !rewrite && !more) {
        setNote("正在查知識庫…");
        const r = await kbLookup(cur, msgs, t, signal);
        setNote("");
        hits = r.hits; know = r.context;
        if (r.note) reply.kb_note = r.note;
      }
      const before = cur.summary;
      const history = await maybeCompress(cur, t, msgs, setNote, estTokens(know) + (rewrite || more ? estTokens(was) : 0));
      if (cur.summary !== before) { drawAll(); syncStatus(); }
      if (msgs[msgs.length - 1]?.docs) paintMsg(msgs[msgs.length - 1], true, acts);        // 附件標籤換成這次真的帶了多少字
      if (know) putBefore(history, know);
      if (hits.length) reply.cites = hits;                 // 寫到一半就看得到可以點的編號
      if (rewrite) history.push({ role: "assistant", content: was }, { role: "user", content: rewrite });
      // 接著寫：已經寫很長的只帶最後一段，不然連問題都放不下
      const tail = () => { const n = Math.floor((t.ctx || 32768) * 0.35); return estTokens(reply.content) > n ? "…" + reply.content.slice(-fitText(reply.content, n)) : reply.content; };
      const onward = () => history.concat({ role: "assistant", content: tail() }, { role: "user", content: CONTINUE_ASK });
      if (st.tools && !more) {
        // 系統提示詞與長對話的摘要都在 system 那一則：一起交給助理，壓縮過的前情才不會掉
        const sys = history.filter((m) => m.role === "system").map((m) => m.content).join("\n\n");
        const who = t.local ? { node: t.n.id, slot: t.s.id } : { provider: t.prov.id, model: t.model };
        const level = thinkLevel(cur, t);
        let r = await api("/api/assistant", { method: "POST", signal, body: { ...who,
          messages: history.filter((m) => m.role !== "system").map((m) => ({ role: m.role, content: m.content })),
          system: sys, sampling: sampleBody(cur, t), tool_allow: st.tool_allow || [], tools_off: toolsOff(), mcp_off: mcpOff(),
          ...(level ? { think: level } : {}) } });
        // 會動到電腦的工具（寫檔、執行指令）：主控台停下來問，答了再接著跑；同一則回答可能問好幾次
        while (r.ask) {
          setNote(r.ask.tool === "mcp" ? `模型想呼叫「${r.ask.server}」的工具，等你決定…` : `模型想${TOOL_KIND_ZH[r.ask.kind] || "動作"}，等你決定…`);
          const ans = await askTool(r.ask);
          setNote("");
          if (ans.always) {
            cur.settings = { ...(cur.settings || {}), tool_allow: [...new Set([...(cur.settings?.tool_allow || []), r.ask.kind])] };
          }
          r = await api("/api/assistant/continue", { method: "POST", signal, body: { run: r.run, ...ans } });
        }
        const used = (r.steps || []).map((x) => (x.label || TOOL_LABEL[x.tool] || x.tool) + (x.denied ? "（你拒絕了）" : ""));
        reply.steps = stepCards(r.steps);
        // MCP工具回傳的圖：第一張存進這則回答（標成工具回傳，下一輪不當成使用者附的圖），其他張數寫在統計裡
        if (r.images?.length) Object.assign(reply, { image: r.images[0], tool_img: true });
        Object.assign(reply, { content: r.content, reasoning: r.reasoning, pending: false, ...(r.finish === "length" ? { cut: "length" } : {}),
          stat: [used.length ? `用了：${[...new Set(used)].join("、")}` : "沒有用到工具", r.images?.length > 1 ? `工具回了${r.images.length}張圖，這裡顯示第一張` : null,
            `${fmt((performance.now() - t0) / 1000, 1)} 秒`].filter(Boolean).join("・") });
        return;
      }
      let ask = more ? onward() : history, sp = 0, wrote = 0, lastUsage = null;
      for (let round = 0; ; round++) {
        const had = reply.content;
        const r = await streamInto(t, { messages: ask, stream: true, ...sampleBody(cur, t), ...thinkBody(t), ...(t.prov ? { model: t.model } : {}) }, reply, paint, signal);
        if (had) reply.content = joinOver(had, reply.content.slice(had.length));
        sp = r.timings?.predicted_per_second || 0;
        wrote += r.usage?.completion_tokens || 0;
        lastUsage = r.usage || lastUsage;
        if (r.noThink && !S.thinkNo?.[t.key]) {
          S.thinkNo = { ...(S.thinkNo || {}), [t.key]: true };
          syncThink();
          toast(`${t.model}不收思考強度，這次照它自己的方式回答`, "warn");
        }
        if (r.finish !== "length") break;
        // 自己填了最大回覆長度的，到了就停；沒填的是對方的上限，替使用者接著寫
        if (!t.prov || st.max_tokens || round >= CONTINUE_MAX || reply.content === had) { reply.cut = "length"; break; }
        setNote(`回答太長被對方截斷，正在接著寫（第${round + 1}次，最多${CONTINUE_MAX}次）…`);
        ask = onward();
      }
      reply.live = null;
      if (sp) {
        cur.lastSpeed = sp;
        // 執行頁的狀態列用：這顆在這台最近一次實際的生成速度
        if (t.local) S.lastTps = { ...(S.lastTps || {}), [`${t.n.id}:${t.s.id}`]: sp };
      }
      reply.stat = [wrote ? `${wrote} tokens` : null, `${fmt((performance.now() - t0) / 1000, 1)} 秒`,
        sp ? `${fmt(sp, 1)} tok/s` : null, cacheText(lastUsage)].filter(Boolean).join("・");
    } catch (ex) {
      if (ex.name === "AbortError") Object.assign(reply, { stat: "已停止", ...(reply.content ? { cut: "stopped" } : {}) });
      else {
        if (ex.data?.steps) reply.steps = stepCards(ex.data.steps);
        const why = await whyCut(t, t0w);
        reply.error = why ? `${ex.message}。${why}` : ex.message;
        if (reply.content) reply.cut = "lost";
      }
    } finally {
      cur.ctl = null;
      reply.live = null;
      settleCites(reply, hits);
      if (!reply.content && !reply.error && reply.stat !== "已停止") {
        reply.content = reply.cut === "length" ? "（還在思考，回答長度就用完了。把「思考」調低，或到「對話設定」調高最大回覆長度，再重新生成。）" : "（沒有回答）";
        reply.cut = undefined;
      }
      reply.pending = false;
      delete reply._open;
      if (version) {
        reply.alts.push(altOf(reply));
        if (reply.alts.length > 10) reply.alts.splice(0, reply.alts.length - 10);     // 主控台最多存 10 個版本：丟最舊的
        reply.alt = reply.alts.length - 1;
      } else if (reply.alts) reply.alts[reply.alt ?? reply.alts.length - 1] = altOf(reply);
      setNote("");
      lock(false);
      paintReply(reply, box, true, acts);
      syncStatus();
      saveChat(cur);
    }
  }

  const submit = async () => {
    const text = ta.value.trim();
    if (!text || cur.busy) return;
    if (cur.docs.some((d) => d.busy)) { toast("附件還在讀取，等一下再送", "bad"); return; }
    cur.draft = ta.value;
    if (await pullChat(cur)) { toast("這則對話在手機上有新的內容，已經讀回來。看過再按送出", "warn"); return; }
    const t = tgt();
    if (cur.mode === "computer") { await runComputer(text); return; }
    const lastG = lastGenImage(cur);
    const intent = detectGen(text, cur.images.length > 0, cur.mode, !!lastG);
    if (intent?.kind === "image" && askedCount(intent.text) > GEN_COUNT_MAX) toast(`一次最多${GEN_COUNT_MAX}張，先畫${GEN_COUNT_MAX}張`, "warn");
    if (!t && !intent) { toast("還沒有載入對話模型：在上面選一顆，或按「畫圖」「影片」直接產生", "bad"); return; }
    if (cur.images.length && !intent && t.local && !t.vision) { visionHelp(t, () => { ta.focus(); }); return; }
    const user = { role: "user", content: text, ...(cur.images.length ? { images: cur.images.slice() } : {}),
      ...(cur.docs.length ? { docs: cur.docs.map(({ name, text: tx, chars, full, truncated }) => ({ name, text: tx, chars, full, truncated })) } : {}) };
    if (!cur.msgs.length) cur.title = text.replace(/\s+/g, " ").slice(0, 30);
    const prev = cur.msgs[cur.msgs.length - 1];
    cur.msgs.push(user);
    if (prev?.cut) paintReply(prev, box, true, acts);       // 已經問下一題了，上一則的「接著寫」要收掉
    box.querySelector(":scope > .note")?.remove();
    const reply = { role: "assistant", content: "", pending: true };
    cur.msgs.push(reply);
    let initImages = intent ? cur.images.slice() : [];
    if (intent?.last) {
      try { initImages = [await genImageUrl(lastG)]; intent.base = { node: lastG.node, job: lastG.job }; } catch (_) { intent.edit = false; }
    }
    ta.value = ""; cur.draft = ""; cur.images = []; cur.docs = []; drawDocs();
    if (!matchMedia("(pointer: coarse)").matches) ta.focus();          // 按「送出」鈕也能接著打；手機不搶，不然鍵盤又彈出來
    if (box.querySelector(".chat-empty") || cur.msgs.length === 2) box.textContent = "";
    box.append(chatBubble(user, cur.msgs.length - 2, acts), chatBubble(reply, cur.msgs.length - 1, acts));
    box.scrollTop = box.scrollHeight;
    saveChat(cur, true);                                                // 問題先落地：回答到一半網頁關掉也還在
    if (intent) {
      lock(true);
      try { await runGen(cur, t, reply, intent.text || text, intent, initImages, paintOf(reply)); } finally {
        reply.content = genText(reply.gen);
        lock(false);
        paintReply(reply, box, true, acts);
        saveChat(cur);
      }
      return;
    }
    await answer(reply, cur.msgs.slice(0, -1));
  };

  // 模型看不懂圖：講清楚是哪個原因，給能一鍵做的修法（補下載看圖組件、恢復看圖），做完回到這則對話
  function visionHelp(t, done) {
    const s0 = t.s, n = t.n;
    const cfg = s0.config || {};
    const d = el("div");
    let fix = null;
    if (s0.kind in SIDE) {
      d.appendChild(el("p", null, `「${s0.model}」現在沒有開看圖，所以看不了圖。`));
      d.appendChild(el("p", "small muted", SIDE[s0.kind].noSee));
    } else if (s0.kind === "strata") {
      d.appendChild(el("p", null, `「${s0.model}」跑在Strata引擎上，安裝時沒有選看圖，所以看不了圖。`));
      d.appendChild(el("p", "small muted", "管理員可以在「模型庫」的存放區按「再裝一顆」，選同一個大小、看圖改成「用顯示卡算」或「用 CPU 算」，接到這個欄位重裝（模型已經下載過，不會重抓）；或在上面換一顆標了「看圖」的模型。"));
    } else if (cfg.mmproj && (cfg.safe_level || 0) >= 4) {
      d.appendChild(el("p", null, `「${s0.model}」先前顯示卡計算出錯，退到兼容模式第${cfg.safe_level}級，這一級會拿掉看圖元件，所以現在看不了圖。`));
      d.appendChild(el("p", "small muted", "按「恢復看圖並重新啟動」會改回一般模式再載入一次；如果又出錯，會照崩潰自動重啟的規則再退回兼容模式。"));
      if (canOperate()) fix = ["恢復看圖並重新啟動", () => restoreVision(n, s0)];
    } else {
      d.appendChild(el("p", null, `「${s0.model}」載入時沒有帶看圖組件（mmproj），所以看不了圖。`));
      d.appendChild(el("p", "small muted", "很多看圖模型的GGUF把看圖組件放成另一個檔。按「下載看圖組件」會到這顆模型的Hugging Face頁找配套的mmproj，"
        + "下載到同一個資料夾後重新載入；這顆本來就不會看圖的話會告訴你。也可以自己把mmproj檔放進模型資料夾，再重新載入。"));
      if (isAdmin()) fix = ["下載看圖組件", () => fetchMmproj(n, s0)];
      else d.appendChild(el("p", "small muted", "下載模型檔要管理員帳號，請管理員幫忙，或換一顆標了「看圖」的模型。"));
    }
    d.appendChild(el("p", "small muted", "附的圖還留在輸入框，修好或換了模型再送就好。"));
    const ov = modal({ title: "這個模型看不懂圖片", bodyNode: d, confirmText: fix?.[0], onConfirm: async () => { await fix[1](); done?.(); } });
    if (!fix) ov.querySelector(".actions .btn").textContent = "知道了";
  }

  async function slotModelId(n, s0) {
    const lib = await api(`/api/node/${n.id}/library`);
    const m = (lib.gguf || []).find((x) => x.path === s0.config?.model);
    if (!m) throw new Error("在模型庫裡找不到這顆模型的檔案");
    return m.id;
  }

  async function reloadSlot(n, s0, mid) {
    status.textContent = `正在重新載入${s0.model}…`;
    const r = await api(`/api/node/${n.id}/slot/${s0.id}/model`, { method: "POST", body: { engine: "llama", model: mid } });
    (r.warnings || []).forEach((w) => toast(w, "warn"));
    await refresh();
    toast(`${s0.model}重新載入好了，可以送圖了`, "ok");
    if (S.view === v) viewChat();
  }

  async function restoreVision(n, s0) {
    try {
      const mid = await slotModelId(n, s0);
      await api(`/api/node/${n.id}/llama/safe/reset`, { method: "POST", body: { model: mid } });
      await reloadSlot(n, s0, mid);
    } catch (ex) { toast(ex.data?.admit ? `放不下：${ex.data.admit.reasons.join("；")}` : ex.message, "bad"); syncStatus(); }
  }

  async function fetchMmproj(n, s0) {
    let mid, r;
    try {
      mid = await slotModelId(n, s0);
      r = await api(`/api/node/${n.id}/library/mmproj`, { method: "POST", body: { model: mid } });
    } catch (ex) { toast(ex.message, "bad"); return; }
    toast(`開始下載看圖組件${r.file}（${fmt(r.size_gib, 2)} GiB）`, "ok");
    for (;;) {
      await new Promise((ok) => setTimeout(ok, 2000));
      let lib;
      try { lib = await api(`/api/node/${n.id}/library`); } catch (_) { continue; }
      const j = (lib.downloads || []).find((x) => x.id === r.id);
      if (!j) { toast("看不到這個下載了，請到「模型 › 已安裝的模型」確認", "bad"); return; }
      if (S.view === v) status.textContent = `下載看圖組件中…${j.total ? Math.floor((j.done / j.total) * 100) : 0}%`;
      if (j.state === "done") break;
      if (j.state !== "running" && j.state !== "queued") { toast(`看圖組件沒有下載成功：${j.error || j.state}`, "bad"); syncStatus(); return; }
    }
    try { await reloadSlot(n, s0, mid); } catch (ex) { toast(ex.data?.admit ? `放不下：${ex.data.admit.reasons.join("；")}` : ex.message, "bad"); syncStatus(); }
  }

  // ---- 操作電腦：開一個任務，每秒問一次進度（截圖沒變就不重送），等人按允許
  async function runComputer(goal) {
    const t = tgt();
    const nid = cur.pcNode || (t?.local ? t.n.id : curNode()?.id);
    const user = { role: "user", content: goal };
    if (!cur.msgs.length) cur.title = goal.replace(/\s+/g, " ").slice(0, 30);
    const reply = { role: "assistant", content: "", computer: { node: nid, goal, state: "starting", model: t?.label, log: [] } };
    cur.msgs.push(user, reply);
    ta.value = ""; cur.draft = "";
    if (box.querySelector(".chat-empty")) box.textContent = "";
    box.append(chatBubble(user, cur.msgs.length - 2, acts), chatBubble(reply, cur.msgs.length - 1, acts));
    box.scrollTop = box.scrollHeight;
    lock(true);
    const model = t.local ? { kind: "local", node: t.n.id, slot: t.s.id } : { kind: "provider", id: t.prov.id, model: t.model };
    let r;
    try { r = await api("/api/computer/tasks", { method: "POST", body: { node: nid, model, goal } }); } catch (ex) {
      Object.assign(reply.computer, { state: "failed", error: ex.message });
      reply.content = "操作電腦沒有開始：" + ex.message;
      lock(false); paintReply(reply, box, true, acts); saveChat(cur); return;
    }
    const cp = reply.computer;
    cp.task = r.id;
    cp.state = "running";
    await saveChat(cur);                  // 先存：重新整理頁面後還找得回這個任務（停止與允許的按鈕）
    await watchComputer(reply);
  }

  // 任務進行中：每秒問一次進度（截圖沒變就不重送）。開新任務、或重新整理後打開這段對話都走這裡
  async function watchComputer(reply) {
    const cp = reply.computer;
    if (cp._watch) return;
    cp._watch = true;
    const id = cp.task;
    const mine = cur;
    mine.pcTask = id;
    lock(true);
    stopB.onclick = () => api(`/api/computer/tasks/${id}/stop`, { method: "POST", body: {} }).catch(() => {});
    for (;;) {
      let j;
      try { j = await api(`/api/computer/tasks/${id}${cp._shotId ? `?after=${cp._shotId}` : ""}`); } catch (ex) {
        if (/404|沒有這/.test(ex.message)) { Object.assign(cp, { state: "failed", error: "主控台重啟過，這個任務已經中斷" }); break; }
        await new Promise((ok) => setTimeout(ok, 2000)); continue;
      }
      if (j.shot) { cp._shot = j.shot; cp._shotId = j.shot_id; cp._size = j.size; }
      Object.assign(cp, { state: j.state, error: j.error, result: j.result, steps: j.steps, _pending: j.pending, _paused: j.paused, _always: j.always,
        log: j.log.map(({ type, text }) => ({ type, text })) });
      if (cur === mine) paintReply(reply, box, false, acts);
      if (!["running", "waiting_approval"].includes(j.state)) break;
      await new Promise((ok) => setTimeout(ok, 1000));
    }
    reply.content = cp.state === "done" ? `已完成：${cp.result || ""}` : cp.state === "stopped" ? "已停止操作電腦" : `操作電腦沒有完成：${cp.error || ""}`;
    mine.pcTask = null;
    cp._watch = false;
    if (cur === mine) {
      stopB.onclick = stopAll;
      lock(false);
      paintReply(reply, box, true, acts);
    }
    saveChat(mine);
  }

  // ---- 每則訊息的動作
  const acts = {
    busy: () => cur.busy,
    last: (m) => cur.msgs[cur.msgs.length - 1] === m,
    copy: (m) => copyText(m.content || ""),
    regen: (i) => {
      const m = cur.msgs[i];
      if (cur.summary && i < cur.summary.upto) cur.summary = null;     // 改的是壓縮進摘要的那段：摘要作廢，下次再重算
      if (m.gen) return regenMedia(i);
      answer(m, cur.msgs.slice(0, i), { version: true });
    },
    rewrite: (i, kind) => {
      const m = cur.msgs[i];
      if (cur.summary && i < cur.summary.upto) cur.summary = null;
      const rw = REWRITE.find((x) => x[0] === kind);
      answer(m, cur.msgs.slice(0, i), { version: true, rewrite: rw[2] + (m.cites?.length ? "句子後面的[數字]是出處編號，照原來的位置保留。" : "") });
    },
    more: (i) => { if (!cur.busy) answer(cur.msgs[i], cur.msgs.slice(0, i), { more: true }); },
    alt: (i, d) => {
      const m = cur.msgs[i];
      const k = Math.max(0, Math.min(m.alts.length - 1, (m.alt ?? m.alts.length - 1) + d));
      m.alt = k;
      useAlt(m, m.alts[k]);
      paintReply(m, box, true, acts);
      saveChat(cur);
    },
    edit: (i) => editMsg(i),
    del: (i) => {
      const m = cur.msgs[i];
      // 刪問題連同它的回答一起刪：只刪問題會留下一則沒頭沒尾的回答，下一輪模型也會看錯前後文
      let n = 1;
      while (m.role === "user" && cur.msgs[i + n]?.role === "assistant") n++;
      const go = () => {
        cur.msgs.splice(i, n);
        if (cur.summary && i < cur.summary.upto) cur.summary = null;
        drawAll();
        if (cur.msgs.length) saveChat(cur);
        else if (cur.id) api(`/api/chats/${cur.id}/delete`, { method: "POST", body: {} }).then(() => { cur.id = null; loadChatList().then(drawSide); }).catch(() => {});
        syncStatus();
      };
      if (n === 1) { go(); return; }
      modal({ title: "刪除這個問題和它的回答", danger: true, confirmText: "刪除", onConfirm: go,
        bodyNode: el("p", null, "這個問題和下面的回答會一起刪掉。") });
    },
    decide: async (m, allow, always) => {
      const cp = m.computer;
      try { await api(`/api/computer/tasks/${cp.task}/decide`, { method: "POST", body: { allow, always, pending: cp._pending?.id } }); } catch (ex) { toast(ex.message, "bad"); }
    },
    reuse: (dataUrl) => {
      if (cur.images.length >= CHAT_IMG_MAX) { toast(`一則最多附${CHAT_IMG_MAX}張圖，先移掉一張`, "bad"); return; }
      cur.images.push(dataUrl); drawDocs(); ta.focus(); toast("已把這張圖放進附件：說「把…改成…」就會照著改", "ok");
    },
    pc: (m) => { if (m.computer?.task && !m.computer._watch) watchComputer(m); },
    gen: (m) => {
      const g = m.gen;
      if (g.state === "running" && !g._watch) {
        g._watch = true;
        watchChatGen(g, paintOf(m)).then(() => { m.content = genText(g); paintReply(m, box, true, acts); saveChat(cur); });
      }
    },
  };

  async function regenMedia(i) {
    const m = cur.msgs[i];
    const u = cur.msgs[i - 1];
    const t = tgt();
    const intent = { kind: m.gen.kind, count: m.gen.count || 1, edit: !!m.gen.edit, ...(m.gen.base ? { base: m.gen.base } : {}) };
    let init = [];
    if (m.gen.edit && msgImgs(u || {}).length) { try { init = await Promise.all(msgImgs(u).map(imgDataUrl)); } catch (_) { init = []; } }
    else if (m.gen.edit && m.gen.base) { try { init = [await genImageUrl(m.gen.base)]; } catch (_) { init = []; } }
    const asked = m.gen.asked || u?.content || "";
    m.gen = null; m.content = ""; m.pending = true;
    paintReply(m, box, false, acts);
    lock(true);
    try { await runGen(cur, t, m, asked, intent, init, paintOf(m)); } finally {
      m.content = genText(m.gen); lock(false); paintReply(m, box, true, acts); saveChat(cur);
    }
  }

  function editMsg(i) {
    const m = cur.msgs[i];
    const b = m._el;
    b.textContent = "";
    const ed = el("textarea", "msg-edit");
    ed.value = m.content || "";
    ed.rows = Math.min(12, Math.max(3, ed.value.split("\n").length + 1));
    const row = el("div", "msg-acts");
    const cancel = el("button", "btn sm", "取消");
    const ok = el("button", "btn sm primary", m.role === "user" ? "儲存並重新送出" : "儲存");
    // 只改字不重問：修正打錯的字、留下紀錄用，下面的回答保持原樣
    const keep = m.role === "user" ? el("button", "btn sm", "只儲存") : null;
    row.append(el("span", "spacer"), cancel, ...(keep ? [keep] : []), ok);
    b.append(ed, row);
    ed.focus();
    cancel.onclick = () => paintReply(m, box, true, acts);
    if (keep) keep.onclick = () => {
      const v = ed.value.trim();
      if (!v) { toast("內容不能空白", "bad"); return; }
      if (cur.summary && i < cur.summary.upto) cur.summary = null;
      m.content = v;
      if (i === 0) cur.title = v.replace(/\s+/g, " ").slice(0, 30);
      paintReply(m, box, true, acts);
      saveChat(cur);
    };
    ok.onclick = async () => {
      const v = ed.value.trim();
      if (!v) { toast("內容不能空白", "bad"); return; }
      if (cur.summary && i < cur.summary.upto) cur.summary = null;
      if (m.role === "assistant") {
        m.content = v;
        if (m.alts) m.alts[m.alt ?? m.alts.length - 1].content = v;
        paintReply(m, box, true, acts);
        saveChat(cur);
        return;
      }
      m.content = v;
      const wasGen = cur.msgs[i + 1]?.gen?.kind;           // 改的是要產圖的那句：重送照樣產圖，不因為沒按鈕就變成一般回答
      cur.msgs.splice(i + 1);
      if (i === 0) cur.title = v.replace(/\s+/g, " ").slice(0, 30);
      const reply = { role: "assistant", content: "", pending: true };
      cur.msgs.push(reply);
      drawAll();
      const intent = detectGen(v, msgImgs(m).length > 0, wasGen || "chat");
      if (intent) {
        let init = [];
        try { init = await Promise.all(msgImgs(m).map(imgDataUrl)); } catch (_) { init = []; }
        lock(true);
        try { await runGen(cur, tgt(), reply, intent.text || v, intent, init, paintOf(reply)); } finally {
          reply.content = genText(reply.gen); lock(false); paintReply(reply, box, true, acts); saveChat(cur);
        }
        return;
      }
      answer(reply, cur.msgs.slice(0, -1));
    };
  }

  drawAll();
  send.onclick = submit;
  // 停止：文字回答中斷串流；畫圖、影片取消那台的產生工作（還在準備就不送出）
  const stopAll = () => {
    cur.ctl?.abort();
    cur._genStop = true;
    const g = [...cur.msgs].reverse().find((m) => m.gen)?.gen;
    if (g?.job && g.state === "running") api(`/api/node/${g.node}/sd/jobs/${g.job}/cancel`, { method: "POST", body: {} }).catch(() => {});
  };
  stopB.onclick = stopAll;
  imeGuard(ta, submit, { shiftNewline: true });
  ta.focus();
}

// 編輯一則對話：標題、分類（一則一個）、標籤（逗號或空白分開，最多10個）
function editChat(it, all, done) {
  const d = el("div");
  const inp = textInput(it.title || "", "新的標題");
  inp.maxLength = 80;
  const cat = textInput(it.category || "", "例：工作、課程、研究");
  cat.maxLength = 40;
  const dl = el("datalist");
  dl.id = "chat-cats-" + it.id;
  [...new Set((all || []).map((x) => x.category).filter(Boolean))].forEach((c) => { const o = el("option"); o.value = c; dl.appendChild(o); });
  cat.setAttribute("list", dl.id);
  const tags = textInput((it.tags || []).join("、"), "例：報價、客戶甲");
  d.append(fieldBox("標題", inp), fieldBox("分類", cat, "一則對話放一個分類；左欄可以依分類篩選"), dl,
    fieldBox("標籤", tags, "用逗號、頓號或空白分開，最多10個；搜尋也找得到標籤"));
  modal({ title: "編輯對話", bodyNode: d, hasInput: true, confirmText: "儲存", onConfirm: async () => {
    const v = inp.value.trim();
    if (!v) { toast("標題不能空白", "bad"); return; }
    if (cat.value.trim().startsWith("#")) { toast("分類不能以#開頭（#是標籤的記號）", "bad"); return; }
    const tl = [...new Set(tags.value.split(/[,，、\s]+/).map((x) => x.trim().replace(/^#/, "")).filter(Boolean))];
    if (tl.length > 10) { toast("標籤最多10個", "bad"); return; }
    try {
      if (v !== it.title) await api(`/api/chats/${it.id}/rename`, { method: "POST", body: { title: v } });
      const r = await api(`/api/chats/${it.id}/meta`, { method: "POST", body: { category: cat.value.trim(), tags: tl } });
      Object.assign(it, { title: v, category: r.category, tags: r.tags });
    } catch (ex) { toast(ex.message, "bad"); return; }
    done();
  } });
}

// 工具要動到電腦：寫檔給路徑與內容預覽，執行指令給整條指令，MCP給服務、工具與參數。回{ allow, always }
function askTool(a) {
  return new Promise((resolve) => {
    let d = el("div");
    const kindZh = TOOL_KIND_ZH[a.kind] || "動作";
    if (a.tool === "mcp") {
      d = mcpAskBody(a);
    } else if (a.tool === "write_file") {
      d.appendChild(el("p", "small", `模型想在工作資料夾「${a.folder}」寫入${a.path}（${int(a.chars || 0)}字），檔案已經存在就會整份覆蓋：`));
      const pre = el("pre", "mono code-pre");
      pre.textContent = (a.preview || "") + (a.chars > (a.preview || "").length ? "\n…（後面還有）" : "");
      d.appendChild(pre);
    } else {
      d.appendChild(el("p", "small", `模型想在工作資料夾「${a.folder}」執行這條指令，請確認它是安全的再允許：`));
      const pre = el("pre", "mono code-pre");
      pre.textContent = a.command || "";
      d.appendChild(pre);
    }
    const cb = el("input");
    cb.type = "checkbox";
    if (a.floor) d.appendChild(el("p", "floor-warn", `危險操作：每次都要你核准（${a.floor}）`));
    else {
      const r = el("label", "check-row");
      r.append(cb, document.createTextNode(a.tool === "mcp" ? ` 這次對話不再詢問「${a.server}」的工具` : ` 本次對話不再詢問同類操作（${kindZh}）`));
      d.appendChild(r);
    }
    const ov = modal({ title: a.tool === "mcp" ? `模型想呼叫「${a.server}」的工具 ${a.mcp_tool}` : a.tool === "write_file" ? "模型想寫入一個檔案"
      : a.floor ? "模型想執行一條危險指令" : "模型想執行一條指令",
      bodyNode: d, hasInput: true });
    const actions = ov.querySelector(".actions");
    actions.textContent = "";
    const finish = (allow) => { ov.remove(); resolve({ allow, always: allow && !a.floor && cb.checked }); };
    const no = el("button", "btn", "拒絕");
    no.onclick = () => finish(false);
    const yes = el("button", "btn primary", "允許");
    yes.onclick = () => finish(true);
    actions.append(no, yes);
    // Esc關掉視窗＝拒絕，不讓工具迴圈一直等
    new MutationObserver((_, ob) => { if (!ov.isConnected) { ob.disconnect(); resolve({ allow: false, always: false }); } })
      .observe(ov.parentNode || document.body, { childList: true });
  });
}

/* ---- 一則訊息：文字與程式碼區塊分開畫；回答下方是動作列 */

function chatBubble(m, i, acts) {
  const b = el("div", "msg " + m.role);
  m._el = b;
  m._i = i;
  paintMsg(m, true, acts);
  return b;
}

// node在捲動區裡的位置；頁面可能放大，換回捲動區自己的尺寸
function topIn(box, node) {
  const b = box.getBoundingClientRect();
  return box.scrollTop + (node.getBoundingClientRect().top - b.top) / (b.height / (box.offsetHeight || 1) || 1);
}
// 使用者停在底部才跟著捲；選了「停在問題」就捲到問題頂到最上面為止，從頭讀不必往回捲
function paintReply(m, box, final, acts) {
  const near = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
  paintMsg(m, final, acts);
  if (!near) return;
  const asked = m._el?.previousElementSibling;
  box.scrollTop = lsGet(CHAT_SCROLL_KEY) === "stay" && asked?.classList.contains("msg") ? Math.min(box.scrollHeight, topIn(box, asked) - 8) : box.scrollHeight;
}

// 附件標籤：字數、原檔多長、這次真的帶了多少
function docLabel(d, sent) {
  const full = d.full || d.chars || 0;
  return `${d.name}・${int(full)}字` + (d.lost ? "（內容沒存下來，要再問請重新附上）"
    : d.text && sent != null && sent < full ? `（太長，模型只看得到前${int(sent)}字）` : "");
}

function paintMsg(m, final, acts) {
  const b = m._el;
  if (!b) return;
  b.textContent = "";
  const pics = m.gen ? [] : m.tool_img ? [m.image] : msgImgs(m);
  if (pics.length) {
    const row = el("div", "msg-imgs" + (pics.length > 1 ? " many" : ""));
    const list = pics.map((x, k) => ({ url: imgSrc(x), name: `${m.tool_img ? "工具回傳" : "附圖"}${k + 1}.png`, mime: "image/png" }));
    pics.forEach((x, k) => {
      const im = el("img", "msg-img");
      im.src = imgSrc(x);
      im.alt = m.tool_img ? "工具回傳的圖片" : "附加的圖片";
      im.title = "點一下放大看";
      im.onclick = () => openImages(list, k);
      row.appendChild(im);
    });
    b.appendChild(row);
  } else if (m.image_lost) b.appendChild(el("p", "small muted", "這則附的圖當時沒有存下來；要繼續問這張圖請重新附上。"));
  if (m.docs?.length) {
    const row = el("div", "chat-docs");
    m.docs.forEach((d) => row.appendChild(el("span", "chat-doc", docLabel(d, d.sent))));
    b.appendChild(row);
  }
  if (m.gen) { paintGen(m, b, acts); return; }
  if (m.computer) { paintComputer(m, b, final, acts); return; }
  if (m.reasoning) {
    const d = el("details", "msg-think");
    d.open = !m.content && !final;
    d.appendChild(el("summary", null, m.content ? "思考過程" : "思考中…"));
    d.appendChild(el("div", "small muted", m.reasoning));
    b.appendChild(d);
  }
  if (m.steps?.length) b.appendChild(stepList(m.steps));
  if (m.role === "assistant") renderRich(b, m.content || (m.pending ? "…" : ""), !final && !m.stat && !m.error, m.cites);
  else b.appendChild(el("div", "msg-text", m.content));
  if (final && m.cut) b.appendChild(cutNote(m, acts));
  if (final && m.kb_note) b.appendChild(el("p", "small muted", m.kb_note));
  if (final && m.cites?.length) b.appendChild(citeList(m.cites));
  if (m.stat) b.appendChild(el("div", "msg-stat small muted", m.stat));
  else if (!final && m.live) b.appendChild(el("div", "msg-stat small muted mono", m.live));
  if (m.error) b.appendChild(el("p", "note bad", m.error));
  if (final && !m.pending && acts) b.appendChild(msgActs(m, acts));
}

// 沒寫完的回答：講停在哪、為什麼；最後一則可以直接接著寫
function cutNote(m, acts) {
  const p = el("p", "note" + (m.cut === "stopped" ? "" : " warn"), { length: "回答到了長度上限，停在這裡。", lost: "回答到一半就中斷了，這是中斷前存下來的部分。", stopped: "你按了停止，停在這裡。" }[m.cut]);
  if (acts?.last(m)) {
    const b = el("button", "btn sm", "接著寫");
    b.onclick = () => acts.more(m._i);
    p.appendChild(b);
  }
  return p;
}

// 用了哪些工具：預設收起，展開看每一步的參數與錯誤
function stepList(steps) {
  const d = el("details", "msg-steps");
  const bad = steps.filter((x) => x.error || x.denied).length;
  d.appendChild(el("summary", null, bad ? `用了${steps.length}個工具（${bad}個沒成功）` : `用了${steps.length}個工具`));
  const ol = el("ol");
  steps.forEach((x) => {
    const li = el("li");
    li.appendChild(el("b", null, x.label || TOOL_LABEL[x.tool] || x.tool));
    if (x.denied) li.appendChild(el("span", "small warn-t", "你拒絕了"));
    if (x.args && x.args !== "{}") { const a = el("div", "small muted mono"); a.dataset.i18nSkip = ""; a.textContent = x.args; li.appendChild(a); }
    if (x.error) li.appendChild(el("div", "small bad-t", x.error));
    ol.appendChild(li);
  });
  d.appendChild(ol);
  return d;
}

function msgActs(m, acts, media) {
  const row = el("div", "msg-acts");
  const i = () => m._i ?? -1;
  const btn = (label, fn) => { const x = el("button", "link-btn", label); x.disabled = acts.busy(); x.onclick = fn; row.appendChild(x); return x; };
  // 畫圖、影片那則：只有重新產生與刪除（文字的複製、調整回答、編輯對它沒有意義）
  if (media) {
    if (media !== "pc") btn("重新產生", () => acts.regen(i()));
    btn("刪除", () => acts.del(i()));
    return row;
  }
  btn("複製", () => acts.copy(m));
  if (m.role === "assistant") {
    if (m.content) row.appendChild(voReadButton(m));
    btn("重新生成", () => acts.regen(i()));
    row.appendChild(reportBtn(`對話答覆：${String(m.content || "").slice(0, 40)}`, "回報答錯"));
    const rw = el("select", "msg-rw");
    rw.setAttribute("aria-label", "調整回答");
    rw.disabled = acts.busy();
    [["", "調整回答…"], ...REWRITE.map(([k, l]) => [k, l])].forEach(([k, l]) => { const o = el("option", null, l); o.value = k; rw.appendChild(o); });
    rw.onchange = (e) => { const k = e.target.value; e.target.value = ""; if (k) acts.rewrite(i(), k); };
    row.appendChild(rw);
  }
  btn("編輯", () => acts.edit(i()));
  btn("刪除", () => acts.del(i()));
  if (m.alts?.length > 1) {
    const k = m.alt ?? m.alts.length - 1;
    row.appendChild(el("span", "spacer"));
    const prev = btn("‹", () => acts.alt(i(), -1));
    prev.setAttribute("aria-label", "上一個版本");
    prev.disabled = acts.busy() || k === 0;
    row.appendChild(el("span", "small muted", `第 ${k + 1}/${m.alts.length} 版`));
    const next = btn("›", () => acts.alt(i(), 1));
    next.setAttribute("aria-label", "下一個版本");
    next.disabled = acts.busy() || k === m.alts.length - 1;
  }
  return row;
}

function paintGen(m, b, acts) {
  const g = m.gen;
  const kindT = g.kind === "video" ? "影片" : "圖片";
  if (m.pending || ["prepare", "prompt"].includes(g.state)) {
    b.appendChild(el("div", "small muted", g.state === "prompt" ? `正在把描述整理成${kindT}提示詞…` : `準備產生${kindT}…`));
    return;
  }
  if (g.state === "running") {
    b.appendChild(el("div", "small", `${g.title || ""}：${g._p || "排隊中"}`));
    if (g.note) b.appendChild(el("div", "small warn-t", g.note));
    const bar = el("div", "bar thin");
    const seg = el("div", "seg");
    seg.style.width = (g._pct || 0) + "%";
    bar.appendChild(seg);
    b.appendChild(bar);
    if (g.prompt) b.appendChild(el("div", "small muted mono msg-prompt", g.prompt));
    acts?.gen(m);
    return;
  }
  if (g.state !== "done") {
    const msg = g.state === "gone" ? `這件${kindT}已經在畫圖頁刪掉了。` : g.error || `${kindT}沒有產生成功`;
    const p = el("p", "note " + (["need_engine", "need_model"].includes(g.state) ? "warn" : "bad"), msg);
    if (g.state === "need_engine" || g.state === "need_model") {
      const go2 = el("button", "btn sm primary", g.state === "need_engine" ? "去安裝畫圖引擎" : `去下載${g.kind === "video" ? "影片" : "畫圖"}模型`);
      go2.onclick = () => { S.libTab = "sd"; go("models"); };
      p.appendChild(go2);
    }
    b.appendChild(p);
    if (acts) b.appendChild(msgActs(m, acts, true));
    return;
  }
  const holder = el("div", "msg-media");
  holder.appendChild(el("p", "small muted", "讀取中…"));
  if (g.suspect) b.appendChild(sdSuspectNote(g.suspect));
  b.appendChild(holder);
  if (g.note) b.appendChild(el("div", "small warn-t", g.note));
  b.appendChild(el("div", "small muted", `${g.title || ""}${g.edit && !g.note ? "・改圖" : ""}・提示詞：${g.prompt || g.asked || ""}`));
  const row = el("div", "msg-acts");
  b.appendChild(row);
  genMedia(g).then((shots) => {
    holder.textContent = "";
    const pics = shots.filter((sh) => !sh.mime.startsWith("video")).map((sh) => ({ url: sh.url, name: sh.name || "image.png", mime: sh.mime, caption: g.prompt || "" }));
    shots.forEach((sh) => {
      const cell = el("div", "msg-shot");
      const media = el(sh.mime.startsWith("video") ? "video" : "img");
      media.src = sh.url;
      if (media.tagName === "VIDEO") { media.controls = true; media.loop = true; } else {
        media.alt = g.prompt || "";
        media.title = "點一下放大看";
        media.classList.add("zoomable");
        media.onclick = () => openImages(pics, pics.findIndex((x) => x.url === sh.url));
      }
      const dl = el("a", "link-btn", "下載");
      dl.href = sh.url; dl.download = sh.name || (g.kind === "video" ? "video.mp4" : "image.png");
      cell.append(media, dl);
      if (!sh.mime.startsWith("video") && acts) {
        const re = el("button", "link-btn", "用這張繼續改");
        re.onclick = () => acts.reuse(`data:${sh.mime};base64,${sh.b64}`);
        cell.appendChild(re);
      }
      holder.appendChild(cell);
    });
  }).catch((ex) => { holder.textContent = ""; holder.appendChild(el("p", "small muted", /404|沒有這/.test(ex.message) ? `這件${kindT}已經在畫圖頁刪掉了。` : `讀不到${kindT}：${ex.message}`)); });
  if (acts) {
    const r2 = msgActs(m, acts, true);
    const toPage = el("button", "link-btn", g.kind === "video" ? "到影片頁" : "到畫圖頁");
    toPage.onclick = () => go(g.kind === "video" ? "video" : "image");
    r2.append(toPage, sdFolderButton(g.node, "link-btn"));
    row.replaceWith(r2);
  }
}

function paintComputer(m, b, final, acts) {
  const cp = m.computer;
  const live = ["starting", "running", "waiting_approval"].includes(cp.state);
  if (live && cp.task) acts?.pc(m);
  const head = el("div", "small");
  head.textContent = `操作電腦・${cp.model || ""}・${{ starting: "準備中", running: "進行中", waiting_approval: "等你允許", done: "完成", stopped: "已停止", failed: "沒有完成" }[cp.state] || cp.state}`
    + (cp.steps ? `・已做 ${cp.steps} 步` : "");
  b.appendChild(head);
  if (live && cp._paused) b.appendChild(el("p", "note warn", "你正在用滑鼠或鍵盤，先暫停；停手3秒後會自己接著做。"));
  if (live && cp._shot) {
    const im = el("img", "pc-shot");
    im.src = "data:image/png;base64," + cp._shot;
    im.alt = "這台目前的螢幕";
    im.title = "點一下放大看";
    im.classList.add("zoomable");
    im.onclick = () => openImages([{ url: im.src, name: "螢幕截圖.png", mime: "image/png" }]);
    b.appendChild(im);
  }
  if (live && cp._pending) {
    const p = el("div", "pc-pending");
    p.appendChild(el("b", null, "下一步：" + cp._pending.text));
    if (cp._pending.floor) p.appendChild(el("p", "floor-warn", `危險操作：每次都要你核准（${cp._pending.floor}）`));
    const row = el("div", "msg-acts");
    const yes = el("button", "btn sm primary", "允許");
    const no = el("button", "btn sm", "拒絕");
    yes.onclick = () => acts?.decide(m, true, false);
    no.onclick = () => acts?.decide(m, false, false);
    row.append(yes, no);
    if (!cp._pending.floor) {
      const all = el("button", "btn sm", "這次都允許");
      all.onclick = () => acts?.decide(m, true, true);
      row.append(all);
    }
    p.appendChild(row);
    b.appendChild(p);
  }
  const log = (cp.log || []).filter((x) => x.type !== "note");
  if (log.length) {
    const d = el("details", "pc-log small");
    d.open = live;
    d.appendChild(el("summary", null, `步驟（${log.length}）`));
    const ol = el("ol");
    log.slice(-30).forEach((x) => ol.appendChild(el("li", x.type === "error" || x.type === "denied" ? "bad-t" : x.type === "plan" ? "muted" : "",
      ({ plan: "打算：", act: "做了：", denied: "被拒絕：", error: "失敗：", done: "完成：", stopped: "" }[x.type] || "") + x.text)));
    d.appendChild(ol);
    b.appendChild(d);
  }
  if (cp.state === "done") b.appendChild(el("div", "msg-text", cp.result || "完成"));
  if (cp.state === "failed") b.appendChild(el("p", "note bad", cp.error || "沒有完成"));
  if (final && !live && acts) b.appendChild(msgActs(m, acts, "pc"));
}
