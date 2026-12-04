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
   - 頂列「思考：開／關」：每次請求帶chat_template_kwargs.enable_thinking，不必重新載入模型。
   - 左欄可以篩「全部／收藏」與分類，每則對話可以設分類與標籤；附件可以拖進來或貼上截圖。
   共用的 renderRich、codeBlock、openPreview 在 pages.js。 */

const CHAT2 = { list: null, cur: null, q: "", blob: {}, media: {}, ctx: {}, migrated: false, sideOpen: false, filter: "all", cat: "" };
const TOOL_LABEL = { current_time: "查時間", calculator: "計算機", list_machines: "列出機器", machine_detail: "看這台的狀態", recommend_models: "查推薦模型", installed_models: "查已下載的模型",
  read_web_page: "讀網頁", web_search: "聯網搜尋", list_files: "列出檔案", read_file: "讀檔", write_file: "寫檔", run_command: "執行指令" };
const TOOL_KIND_ZH = { file_write: "寫檔", command: "執行指令" };
const STAR_SVG = '<svg viewBox="0 0 20 20" width="18" height="18" aria-hidden="true"><path d="M10 1.8l2.5 5.2 5.7.8-4.1 4 1 5.6L10 14.7l-5.1 2.7 1-5.6-4.1-4 5.7-.8z"/></svg>';
const CHAT_DEF_KEY = "xconsole-chat-defaults";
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

const chatDefaults = () => { try { return JSON.parse(localStorage.getItem(CHAT_DEF_KEY) || "{}") || {}; } catch (_) { return {}; } };

function chatTargets2() {
  const out = [];
  (S.fleet?.nodes || []).filter((n) => n.online).forEach((n) => (n.state.slots || [])
    .filter((s) => isApiSlot(s) && s.busy && ((s.caps || []).includes("文字") || s.kind === "llama" || s.kind === "strata"))
    .forEach((s) => out.push({ key: `slot:${n.id}:${s.id}`, group: "本機模型", label: `${s.model || s.unit}（${n.name}）`, n, s,
      vision: (s.caps || []).includes("看圖"), local: true, url: `/api/node/${n.id}/chat/${s.id}`,
      think: (s.caps || []).includes("思考"), thinkDefault: s.config?.thinking !== "off",
      ctx: s.config?.max_context || null })));
  (S.providers || []).filter((p) => p.key_set).forEach((p) => out.push({ key: `prov:${p.id}`, group: "第三方 API",
    label: `${p.name}・${p.default_model || ""}`, prov: p, local: false, url: `/api/providers/${p.id}/chat`, cn: p.cn_origin, ctx: 32768 }));
  return out;
}

function newChat(target) {
  return { id: null, title: "新對話", target, msgs: [], settings: { ...chatDefaults() }, summary: null, mode: "chat",
    draft: "", image: null, docs: [], busy: false };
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

function packMsg(m) {
  const o = { role: m.role, content: m.content || "" };
  ["reasoning", "stat", "error"].forEach((k) => { if (m[k]) o[k] = m[k]; });
  if (m.image) o.image = m.image;
  if (m.image_lost) o.image_lost = true;
  if (m.tool_img) o.tool_img = true;
  if (m.docs?.length) o.docs = m.docs.map(({ name, text, chars, truncated, lost }) => ({ name, ...(text ? { text } : {}), ...(chars != null ? { chars } : {}), ...(truncated ? { truncated } : {}), ...(lost ? { lost } : {}) }));
  if (m.alts?.length > 1) { o.alts = m.alts.map(({ content, reasoning, stat }) => ({ content: content || "", ...(reasoning ? { reasoning } : {}), ...(stat ? { stat } : {}) })); o.alt = m.alt ?? m.alts.length - 1; }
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

// 存檔排隊：同一則對話不會同時送兩次（後一次等前一次拿到 id）
function saveChat(cur) {
  const run = async () => {
    const kept = cur.msgs.filter((m) => !m.pending);
    if (!kept.length) return;
    const r = await api("/api/chats/save", { method: "POST", body: { id: cur.id, title: cur.title, target: cur.target,
      msgs: kept.map(packMsg), settings: cur.settings, summary: cur.summary } });
    const first = !cur.id;
    cur.id = r.id;
    Object.entries(r.images || {}).forEach(([i, ref]) => { const m = kept[Number(i)]; if (m) { CHAT2.blob[ref] = m.image; m.image = ref; } });
    if (first || CHAT2.list) { await loadChatList(); CHAT2.drawSide?.(); }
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
  Object.assign(cur, { id: r.id, title: r.title, settings: r.settings || {}, summary: r.summary || null,
    msgs: (r.msgs || []).map((m) => ({ ...m })) });
  return cur;
}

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
const withDocs = (m) => (m.docs || []).map((d) => (d.text ? `【附件：${d.name}】\n${d.text}\n【附件結束】\n\n`
  : `（先前附了「${d.name}」，內容已經看不到了）\n`)).join("") + (m.content || "");
const genText = (g) => (g.state === "done" ? `（已產生${g.kind === "video" ? "一段影片" : ` ${g.count || 1} 張圖`}，提示詞：${g.prompt || g.asked || ""}）`
  : `（${g.kind === "video" ? "影片" : "圖片"}沒有產生成功）`);

const pcText = (cp) => `（操作電腦：${cp.goal}；${cp.state === "done" ? "完成，" + (cp.result || "") : cp.state === "stopped" ? "使用者停止" : "沒有完成，" + (cp.error || "")}）`;

async function buildHistory(cur, msgs, t) {
  const start = cur.summary?.upto || 0;
  const sent = msgs.slice(start).filter((m) => !m.pending && !m.error);
  const lastImg = t.vision ? sent.map((m) => !!m.image && !m.gen && !m.tool_img).lastIndexOf(true) : -1;
  const out = [];
  const sys = [cur.settings?.system, cur.summary?.text ? `以下是這段對話較早部分的摘要，請當作已知的前情：\n${cur.summary.text}` : null].filter(Boolean).join("\n\n");
  if (sys) out.push({ role: "system", content: sys });
  for (let i = 0; i < sent.length; i++) {
    const m = sent[i];
    const text = m.gen ? genText(m.gen) : m.computer ? pcText(m.computer) : withDocs(m);
    if (m.image && i === lastImg) {
      let url = null;
      try { url = await imgDataUrl(m.image); } catch (_) { url = null; }
      out.push({ role: m.role, content: url ? [{ type: "text", text }, { type: "image_url", image_url: { url } }] : `（先前附了一張圖，已經讀不到了）${text}` });
    } else out.push({ role: m.role, content: m.tool_img ? `（工具回了一張圖）${text}` : m.image && !m.gen ? `（先前附了一張圖）${text}` : m.image_lost ? `（先前附了一張圖，已經看不到了）${text}` : text });
  }
  return out;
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
  const body = { messages, stream: false, max_tokens: maxTokens || 1024, temperature: 0.2, ...(t.prov ? { model: t.prov.default_model } : {}) };
  const r = await api(t.url, { method: "POST", body });
  const msg = r.choices?.[0]?.message || {};
  return (msg.content || "").trim();
}

// 長對話壓縮：估計超過上下文 75% 時，把較早的（保留最後 4 則）摘要起來
async function maybeCompress(cur, t, msgs, note) {
  const ctx = t.ctx || 32768;
  const hist = await buildHistory(cur, msgs, t);
  const used = hist.reduce((a, m) => a + estTokens(typeof m.content === "string" ? m.content : m.content[0].text) + (Array.isArray(m.content) ? 800 : 0), 0);
  const reserve = Math.min(sampleBody(cur, t).max_tokens || 4096, Math.floor(ctx / 4));
  const from = cur.summary?.upto || 0;
  if (used + reserve <= ctx * 0.75 || msgs.length - from <= 6) return hist;
  let upto = msgs.length - 4;
  while (upto > from && msgs[upto]?.role !== "user") upto--;
  if (upto <= from) return hist;
  note("對話太長，正在把較早的部分整理成摘要…");
  const part = msgs.slice(from, upto).filter((m) => !m.pending && !m.error)
    .map((m) => `${m.role === "user" ? "使用者" : "助理"}：${(m.gen ? genText(m.gen) : withDocs(m)).slice(0, 6000)}`).join("\n\n");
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
  return buildHistory(cur, msgs, t);
}

/* ---- 串流一則回答 */

async function streamInto(t, body, reply, paint, signal) {
  const res = await fetch(t.url, { method: "POST", credentials: "same-origin", signal,
    headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  if (!res.ok) { const e = await res.json().catch(() => ({})); throw new Error(e.error || `伺服器回 ${res.status}`); }
  if (!(res.headers.get("Content-Type") || "").includes("event-stream")) {
    const j = await res.json();
    const m = j.choices?.[0]?.message || {};
    reply.content = m.content || ""; if (m.reasoning_content) reply.reasoning = m.reasoning_content;
    return { timings: j.timings, usage: j.usage };
  }
  const rd = res.body.getReader();
  const dec = new TextDecoder();
  let buf = "", timings = null, usage = null, last = 0, n = 0, t1 = 0;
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
      if (d === "[DONE]") continue;
      let j;
      try { j = JSON.parse(d); } catch (_) { continue; }
      if (j.timings) timings = j.timings;
      if (j.usage) usage = j.usage;
      const delta = j.choices?.[0]?.delta || {};
      if (delta.reasoning_content) reply.reasoning = (reply.reasoning || "") + delta.reasoning_content;
      if (delta.content) reply.content += delta.content;
      // llama.cpp 串流一個片段大約一個 token：從第一個字起算，生成中就看得到速度
      if (delta.content || delta.reasoning_content) { if (!n++) t1 = performance.now(); }
    }
    if (n > 1) reply.live = `${n} tokens・${tpsText((n - 1) / ((performance.now() - t1) / 1000 || 1))}`;
    // 只重畫這一則（最多每 120 毫秒一次）；使用者往上捲在看舊訊息時不把他拉回底部
    if (performance.now() - last > 120) { last = performance.now(); paint(); }
  }
  return { timings, usage };
}

/* ---- 在對話裡畫圖、做影片 */

// 產圖一律要明講：按「畫圖／影片」或打斜線指令。LocModel 3.6.2 也拿掉了依文字猜，
// 「畫一張流程圖」「讓這個柱狀圖動起來」都曾被當成要產圖、做影片
const GEN_CMD = /^\/(改圖|改|edit|畫|圖|image|img|draw|影片|video)(?:\s+|$)/i;
const EDIT_VERB = /(改|換|變|去掉|拿掉|刪掉|移除|擦掉|加上|加個|加一|增加|放上|調|修|替換|上色|風格|背景|衣服|髮型|顏色|美顏|修復|清晰|浮水印|戴上|穿上|拿著|更亮|更暗|亮一點|暗一點)/;
const EDIT_ASK = /(是什麼|寫了什麼|多少|辨識|看看|看一下|分析|描述|翻譯|摘要|總結|擷取|哪|怎麼|如何|為什麼|解釋|告訴我|能不能|可以嗎|嗎[？?]?$|[？?])/;
const REDRAW = /^(請|你)?(再|重新|另外)(畫|來|生成|做|產生)/;
const CN_NUM = { 一: 1, 兩: 2, 二: 2, 三: 3, 四: 4, 1: 1, 2: 2, 3: 3, 4: 4 };

// lastImage：這則對話上一個回答是剛畫好的圖，接著說「把背景換成海邊」就在那張上改（「再畫一張」還是重畫）
function detectGen(text, hasImage, mode, lastImage = false) {
  const s = text.trim();
  const cmd = (s.match(GEN_CMD) || [])[1]?.toLowerCase();
  const kind = cmd ? (cmd === "影片" || cmd === "video" ? "video" : "image") : mode === "video" || mode === "image" ? mode : null;
  if (!kind) return null;
  const body = cmd ? s.replace(GEN_CMD, "").trim() : s;
  if (kind === "video") return { kind, count: 1, edit: false, text: body };
  const count = Math.min(4, CN_NUM[(body.match(/([一兩二三四1-4])\s*[張幅]/) || [])[1]] || 1);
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

async function runGen(cur, t, reply, text, intent, initImage, paint) {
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
    ...(initImage && takesImage ? model.defaults?.image === "ref" ? { ref_images: [initImage] }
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
  if (S.view !== v) return;
  main.textContent = "";
  const wrap = el("div", "wrap chat-wrap");
  main.appendChild(wrap);
  wrap.appendChild(el("div", "crash-holder"));         // 模型崩潰停下來時的橫幅（pages.js的syncCrashBanner管）
  syncCrashBanner();
  const targets = chatTargets2();
  const shell = el("section", "card chat-shell");
  wrap.appendChild(shell);
  if (!targets.length && !CHAT2.list.length) {
    shell.classList.add("chat-none");
    shell.appendChild(el("h2", null, "還沒有可以對話的模型"));
    shell.appendChild(el("p", "small muted", "到「執行」啟動一顆模型，或請管理者在「設定 › 第三方 API」加一個服務。"));
    if (CHAT2.cleared) shell.appendChild(clearedNote());
    const b = el("button", "btn primary", "去執行");
    b.onclick = () => go("run");
    shell.appendChild(b);
    return;
  }
  let cur = CHAT2.cur && (CHAT2.cur.id || CHAT2.cur.msgs.length || CHAT2.cur.draft) ? CHAT2.cur : null;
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
  catSel.setAttribute("aria-label", "依分類篩選");
  filt.append(fAll, fFav, catSel);
  const sideX = el("button", "btn sm chat-side-x", "收起");
  sideX.onclick = () => { CHAT2.sideOpen = false; side.classList.remove("open"); };
  const sideTop = el("div", "chat-side-top");
  sideTop.append(newB, sideX);
  side.append(sideTop, search, filt, listBox);
  const mainCol = el("div", "chat-main");
  shell.append(side, mainCol);

  // 換對話、刪對話是使用者自己按的，整頁換掉；搜尋與存檔後只重畫左邊清單（drawSide）
  const pickChat = async (it) => {
    if (cur.busy) { toast("回答還在產生，先按停止再換對話", "bad"); return; }
    try { CHAT2.cur = await openChat(it.id); } catch (ex) { toast(ex.message, "bad"); return; }
    CHAT2.sideOpen = false;
    viewChat();
  };
  const dropChat = (it) => modal({ title: "刪除這則對話", bodyNode: el("p", null, `「${it.title}」連同附圖會從主控台刪掉，不能復原。`), confirmText: "刪除", danger: true,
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
    const cats = [...new Set(CHAT2.list.map((it) => it.category).filter(Boolean))].sort();
    if (CHAT2.cat && !cats.includes(CHAT2.cat)) CHAT2.cat = "";
    catSel.textContent = "";
    [["", "所有分類"], ...cats.map((c) => [c, c])].forEach(([v, t]) => { const o = el("option", null, t); o.value = v; catSel.appendChild(o); });
    catSel.value = CHAT2.cat;
    catSel.hidden = !cats.length;
    const rows = CHAT2.list.filter((it) => (CHAT2.filter !== "fav" || it.fav) && (!CHAT2.cat || it.category === CHAT2.cat));
    if (!rows.length) listBox.appendChild(el("p", "small muted", CHAT2.q ? "找不到符合的對話。" : CHAT2.filter === "fav" ? "還沒有收藏的對話；在對話旁按星號收藏。"
      : CHAT2.cat ? "這個分類沒有對話。" : "還沒有存下來的對話。"));
    rows.forEach((it) => {
      const row = el("div", "chat-item");
      if (cur.id === it.id) row.setAttribute("aria-current", "true");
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
  fAll.onclick = () => { CHAT2.filter = "all"; drawSide(); };
  fFav.onclick = () => { CHAT2.filter = "fav"; drawSide(); };
  catSel.onchange = () => { CHAT2.cat = catSel.value; drawSide(); };
  CHAT2.drawSide = drawSide;
  drawSide();
  let qT;
  search.oninput = () => { clearTimeout(qT); qT = setTimeout(async () => { CHAT2.q = search.value.trim(); await loadChatList(); drawSide(); }, 250); };
  newB.onclick = () => {
    if (cur.busy) return;
    CHAT2.cur = newChat(sel.value || targets[0]?.key || "");
    CHAT2.sideOpen = false;
    viewChat();
  };

  // ---- 右：頂列
  const bar = el("div", "chat-bar");
  const sideT = el("button", "btn sm chat-side-t", "對話紀錄");
  sideT.onclick = () => { CHAT2.sideOpen = !CHAT2.sideOpen; side.classList.toggle("open", CHAT2.sideOpen); };
  const sel = el("select", "chat-target");
  const grp = {};
  targets.forEach((t) => {
    if (!grp[t.group]) { grp[t.group] = el("optgroup"); grp[t.group].label = t.group; sel.appendChild(grp[t.group]); }
    const o = el("option", null, t.label + (t.cn ? "（中國來源）" : ""));
    o.value = t.key;
    grp[t.group].appendChild(o);
  });
  if (!targets.length) { const o = el("option", null, "（目前沒有執行中的模型，只能看紀錄）"); o.value = ""; sel.appendChild(o); sel.disabled = true; }
  sel.value = cur.target;
  const status = el("span", "small muted chat-status");
  const thinkB = el("button", "btn sm toggle chat-think");
  const setB = el("button", "btn sm", "對話設定");
  const expB = el("button", "btn sm", "匯出Markdown");
  const expJ = el("button", "btn sm", "匯出JSON");
  bar.append(sideT, sel, status, thinkB, setB, expB, expJ);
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
  };
  setB.onclick = () => openChatSettings(cur, tgt(), () => { syncStatus(); if (cur.id) saveChat(cur); });
  expB.onclick = () => exportChat(cur);
  expJ.onclick = () => exportChatJson(cur);
  // 思考：開／關：模型的對話樣板認得enable_thinking才能切；切了只影響之後的請求，不用重新載入模型
  const thinkOn = () => { const t = tgt(); return cur.settings?.think ?? (t?.thinkDefault !== false); };
  const syncThink = () => {
    const t = tgt();
    const ok = !!(t?.local && t.think);
    thinkB.disabled = !ok;
    thinkB.textContent = ok ? `思考：${thinkOn() ? "開" : "關"}` : "思考：不支援";
    thinkB.setAttribute("aria-pressed", String(ok && thinkOn()));
    thinkB.title = !t ? "先選一個模型" : !t.local ? "第三方API不一定認得這個參數，要開關思考請在對方服務端設定"
      : !t.think ? "這顆模型的對話樣板沒有思考開關（或代理是舊版）；要切換請換一顆會思考的模型"
        : "開：先想再答，難題答得比較好但比較慢；關：直接回答。每次送出時帶給模型，不必重新載入";
  };
  thinkB.onclick = () => {
    cur.settings = { ...(cur.settings || {}), think: !thinkOn() };
    syncThink();
    if (cur.id) saveChat(cur);
  };
  const thinkBody = (t) => (t?.local && t.think ? { chat_template_kwargs: { enable_thinking: thinkOn() } } : {});

  const box = el("div", "chat-box");
  mainCol.appendChild(box);
  const noteRow = el("div", "small muted chat-note");
  noteRow.hidden = true;
  const setNote = (s) => { noteRow.textContent = s; noteRow.hidden = !s; };

  const ctl = { busy: () => cur.busy };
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
    box.scrollTop = box.scrollHeight;
  };

  // ---- 輸入列
  const inputRow = el("div", "chat-input");
  const ta = el("textarea");
  ta.rows = 2;
  ta.value = cur.draft || "";
  ta.oninput = () => { cur.draft = ta.value; };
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
    const t = tgt();
    toolB.disabled = !t?.local;
    toolPick.hidden = !t?.local || !cur.settings?.tools;
    toolB.title = t?.local ? (isAdmin() ? "讓模型呼叫工具：查主控台、讀網頁、聯網搜尋、讀寫Agent工作資料夾、執行指令；寫檔與執行指令會先問你"
      : "讓模型呼叫工具：讀網頁、聯網搜尋、讀寫你自己的Agent工作資料夾；寫檔會先問你") : "第三方API不開放主控台的工具";
    ta.placeholder = cur.mode === "computer" ? "交代電腦要做的事，例：打開記事本，寫一段會議通知並存到桌面。Enter 送出"
      : cur.mode === "image" ? "描述想要的畫面，可以說「直式」「畫4張」；附一張圖，或接著說「把背景換成海邊」就是改圖。Enter 送出"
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
  toolPick.onclick = (e) => { e.stopPropagation(); const t = tgt(); if (t?.local) openToolMenu(toolPick, t.n.id); };
  const drawDocs = () => {
    docsRow.textContent = "";
    if (cur.image) {
      const c = el("span", "chat-doc", "圖片");
      const x = el("button", null, "×");
      x.setAttribute("aria-label", "拿掉圖片");
      x.onclick = () => { cur.image = null; drawDocs(); };
      c.appendChild(x);
      docsRow.appendChild(c);
    }
    cur.docs.forEach((d, i) => {
      const c = el("span", "chat-doc", d.busy ? `${d.name}（讀取中…）` : `${d.name}・${int(d.chars)} 字${d.truncated ? "（太長，只取前段）" : ""}`);
      if (!d.busy) {
        const x = el("button", null, "×");
        x.setAttribute("aria-label", `拿掉 ${d.name}`);
        x.onclick = () => { cur.docs.splice(i, 1); drawDocs(); };
        c.appendChild(x);
      }
      docsRow.appendChild(c);
    });
    docsRow.hidden = !cur.image && !cur.docs.length;
  };
  attBtn.onclick = () => attach.click();
  attach.accept = ".pdf,.docx,.xlsx,.pptx,.txt,.md,.csv,.json,.log,.html,.xml,.yaml,.yml,.py,.js,.ts,.sh,.sql,image/png,image/jpeg,image/webp";
  attBtn.title = "附文件（PDF、Word、Excel、PowerPoint、純文字、程式碼）或圖片（看圖、改圖、影片第一格）";
  attach.onchange = () => { const files = [...attach.files]; attach.value = ""; addFiles(files); };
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
      if (/^image\//.test(f.type)) {
        if (f.size > 4 * 1024 * 1024) { toast("圖片最大 4 MB", "bad"); continue; }
        cur.image = "data:" + f.type + ";base64," + await readB64(f);
        drawDocs();
        continue;
      }
      if (cur.docs.length >= 5) { toast("一則最多附 5 個檔案", "bad"); break; }
      if (f.size > 15 * 1024 * 1024) { toast(`${f.name} 超過 15 MB`, "bad"); continue; }
      const d = { name: f.name, busy: true };
      cur.docs.push(d);
      drawDocs();
      try {
        const r = await api("/api/extract", { method: "POST", body: { name: f.name, b64: await readB64(f) } });
        Object.assign(d, { busy: false, text: r.text, chars: r.chars, truncated: r.truncated, pages: r.pages });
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
  // 工具（查機器的助理）與操作電腦只有管理員能用：一般使用者不顯示，伺服器端也擋
  // 工具每個人都有（能用哪些由主控台依身分決定）；操作電腦只有管理員能用：一般使用者不顯示，伺服器端也擋
  tools.append(attach, attBtn, toolB, toolPick, ...(isAdmin() ? [pcB] : []), imgB, vidB, el("span", "spacer"), stopB, send);
  inputRow.append(docsRow, ta, tools);
  drawDocs();
  mainCol.append(noteRow, inputRow);
  sel.onchange = () => {
    if (sel.value.startsWith("load:")) { loadFromChat(sel.value.slice(5)); return; }
    cur.target = sel.value; syncMode(); syncStatus(); syncThink(); if (cur.id) saveChat(cur);
  };
  // 已下載、還沒在跑的模型也列進來，選了就載入：不必先跑去執行頁（維運與管理員才能換模型）
  const ln = curNode();
  if (canOperate() && ln?.online) {
    api(`/api/node/${ln.id}/library`).then((lib) => {
      const idle = (lib.gguf || []).concat(lib.strata || []).filter((m) => !m.in_use);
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
    d.appendChild(el("p", "small muted", "要調上下文長度、思考、區網存取，到「執行」頁載入。"));
    modal({ title: `載入${m.name}？`, bodyNode: d, confirmText: "載入", onConfirm: async () => {
      status.textContent = `正在載入${m.name}…（大模型要一兩分鐘）`;
      sel.disabled = true;
      let s = slot;
      try {
        if (!s) s = (await api(`/api/node/${n.id}/slots/add`, { method: "POST", body: { type: "empty", role: "主模型", tier: "", caps: ["文字"] } })).slot;
        const body = m.engine === "llama" ? { engine: "llama", model: m.id, ...(m.plan?.level === "disk" ? { allow_disk: true } : {}) }
          : { pack: m.pack, native: m.native };
        const r = await api(`/api/node/${n.id}/slot/${s.id}/model`, { method: "POST", body });
        toast(`已載入${r.model || m.name}`, "ok");
        (r.warnings || []).forEach((w) => toast(w, "warn"));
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

  // 產生一則回答（新的、重新生成、調整回答共用）：history 已組好；version＝留下舊版本
  async function answer(reply, msgsForCtx, extra, version) {
    const t = tgt();
    if (!t) { toast("這則對話的模型目前沒有在執行，先在上面換一個", "bad"); return; }
    if (version) {
      if (!reply.alts?.length) reply.alts = [{ content: reply.content, reasoning: reply.reasoning, stat: reply.stat }];
      Object.assign(reply, { content: "", reasoning: undefined, stat: undefined, error: undefined, pending: true });
      paintReply(reply, box, false, acts);
    }
    lock(true);
    const t0 = performance.now();
    cur.ctl = new AbortController();
    try {
      const before = cur.summary;
      let history = await maybeCompress(cur, t, msgsForCtx, setNote);
      if (cur.summary !== before) { drawAll(); syncStatus(); }
      if (extra) history = history.concat(extra);
      const hasImg = history.some((m) => Array.isArray(m.content));
      if (cur.settings?.tools && t.local && hasImg) setNote("這一則有附圖：工具只能處理文字，這次改用一般對話回答（看得到圖）");
      if (cur.settings?.tools && t.local && !hasImg) {
        // 系統提示詞與長對話的摘要都在 system 那一則：一起交給助理，壓縮過的前情才不會掉
        const sys = history.filter((m) => m.role === "system").map((m) => m.content).join("\n\n");
        let r = await api("/api/assistant", { method: "POST", signal: cur.ctl.signal, body: { node: t.n.id, slot: t.s.id,
          messages: history.filter((m) => m.role !== "system").map((m) => ({ role: m.role, content: m.content })),
          system: sys, sampling: sampleBody(cur, t), tool_allow: cur.settings?.tool_allow || [], tools_off: toolsOff(), mcp_off: mcpOff(),
          ...(t.think ? { think: thinkOn() } : {}) } });
        // 會動到電腦的工具（寫檔、執行指令）：主控台停下來問，答了再接著跑；同一則回答可能問好幾次
        while (r.ask) {
          setNote(r.ask.tool === "mcp" ? `模型想呼叫「${r.ask.server}」的工具，等你決定…` : `模型想${TOOL_KIND_ZH[r.ask.kind] || "動作"}，等你決定…`);
          const ans = await askTool(r.ask);
          setNote("");
          if (ans.always) {
            cur.settings = { ...(cur.settings || {}), tool_allow: [...new Set([...(cur.settings?.tool_allow || []), r.ask.kind])] };
          }
          r = await api("/api/assistant/continue", { method: "POST", signal: cur.ctl.signal, body: { run: r.run, ...ans } });
        }
        const used = (r.steps || []).map((x) => (x.label || TOOL_LABEL[x.tool] || x.tool) + (x.denied ? "（你拒絕了）" : ""));
        // MCP工具回傳的圖：第一張存進這則回答（標成工具回傳，下一輪不當成使用者附的圖），其他張數寫在統計裡
        if (r.images?.length) Object.assign(reply, { image: r.images[0], tool_img: true });
        Object.assign(reply, { content: r.content, reasoning: r.reasoning, pending: false,
          stat: [used.length ? `用了：${[...new Set(used)].join("、")}` : "沒有用到工具", r.images?.length > 1 ? `工具回了${r.images.length}張圖，這裡顯示第一張` : null,
            `${fmt((performance.now() - t0) / 1000, 1)} 秒`].filter(Boolean).join("・") });
        return;
      }
      const body = { messages: history, stream: true, ...sampleBody(cur, t), ...thinkBody(t), ...(t.prov ? { model: t.prov.default_model } : {}) };
      const { timings, usage } = await streamInto(t, body, reply, paintOf(reply), cur.ctl.signal);
      const sp = timings?.predicted_per_second;
      reply.live = null;
      if (sp) {
        cur.lastSpeed = sp;
        // 執行頁的狀態列用：這顆在這台最近一次實際的生成速度
        if (t.local) S.lastTps = { ...(S.lastTps || {}), [`${t.n.id}:${t.s.id}`]: sp };
      }
      reply.stat = [usage?.completion_tokens ? `${usage.completion_tokens} tokens` : null, `${fmt((performance.now() - t0) / 1000, 1)} 秒`,
        sp ? `${fmt(sp, 1)} tok/s` : null].filter(Boolean).join("・");
    } catch (ex) {
      reply.pending = false;
      if (ex.name === "AbortError") reply.stat = "已停止";
      else reply.error = ex.message;
    } finally {
      cur.ctl = null;
      reply.live = null;
      if (!reply.content && !reply.error && reply.stat !== "已停止") reply.content = "（沒有回答）";
      reply.pending = false;
      if (reply.alts) {
        reply.alts.push({ content: reply.content, reasoning: reply.reasoning, stat: reply.stat });
        if (reply.alts.length > 10) reply.alts.splice(0, reply.alts.length - 10);     // 主控台最多存 10 個版本：丟最舊的
        reply.alt = reply.alts.length - 1;
      }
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
    const t = tgt();
    if (cur.mode === "computer") { await runComputer(text); return; }
    const lastG = lastGenImage(cur);
    const intent = detectGen(text, !!cur.image, cur.mode, !!lastG);
    if (!t && !intent) { toast("這則對話的模型目前沒有在執行，先在上面換一個", "bad"); return; }
    if (cur.image && !intent && !t.vision) { toast("這個模型看不懂圖片；要問圖請換一個標了「看圖」的模型，要改圖請說「把…改成…」或按「畫圖」", "bad"); return; }
    const user = { role: "user", content: text, image: cur.image || null,
      ...(cur.docs.length ? { docs: cur.docs.map(({ name, text: tx, chars, truncated }) => ({ name, text: tx, chars, truncated })) } : {}) };
    if (!cur.msgs.length) cur.title = text.replace(/\s+/g, " ").slice(0, 30);
    cur.msgs.push(user);
    const reply = { role: "assistant", content: "", pending: true };
    cur.msgs.push(reply);
    let initImage = intent && cur.image ? cur.image : null;
    if (intent?.last) {
      try { initImage = await genImageUrl(lastG); intent.base = { node: lastG.node, job: lastG.job }; } catch (_) { intent.edit = false; }
    }
    ta.value = ""; cur.draft = ""; cur.image = null; cur.docs = []; drawDocs();
    if (box.querySelector(".chat-empty")) box.textContent = "";
    box.append(chatBubble(user, cur.msgs.length - 2, acts), chatBubble(reply, cur.msgs.length - 1, acts));
    box.scrollTop = box.scrollHeight;
    if (intent) {
      lock(true);
      try { await runGen(cur, t, reply, intent.text || text, intent, initImage, paintOf(reply)); } finally {
        reply.content = genText(reply.gen);
        lock(false);
        paintReply(reply, box, true, acts);
        saveChat(cur);
      }
      return;
    }
    await answer(reply, cur.msgs.slice(0, -1));
  };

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
    const model = t.local ? { kind: "local", node: t.n.id, slot: t.s.id } : { kind: "provider", id: t.prov.id, model: t.prov.default_model };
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
      Object.assign(cp, { state: j.state, error: j.error, result: j.result, steps: j.steps, _pending: j.pending, _always: j.always,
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
    copy: (m) => copyText(m.content || ""),
    regen: (i) => {
      const m = cur.msgs[i];
      if (cur.summary && i < cur.summary.upto) cur.summary = null;     // 改的是壓縮進摘要的那段：摘要作廢，下次再重算
      if (m.gen) return regenMedia(i);
      answer(m, cur.msgs.slice(0, i), null, true);
    },
    rewrite: (i, kind) => {
      const m = cur.msgs[i];
      if (cur.summary && i < cur.summary.upto) cur.summary = null;
      const rw = REWRITE.find((x) => x[0] === kind);
      answer(m, cur.msgs.slice(0, i + 1), [{ role: "user", content: rw[2] }], true);
    },
    alt: (i, d) => {
      const m = cur.msgs[i];
      const k = Math.max(0, Math.min(m.alts.length - 1, (m.alt ?? m.alts.length - 1) + d));
      m.alt = k;
      Object.assign(m, { content: m.alts[k].content, reasoning: m.alts[k].reasoning, stat: m.alts[k].stat });
      paintReply(m, box, true, acts);
      saveChat(cur);
    },
    edit: (i) => editMsg(i),
    del: (i) => {
      cur.msgs.splice(i, 1);
      if (cur.summary && i < cur.summary.upto) cur.summary = null;
      drawAll();
      if (cur.msgs.length) saveChat(cur);
      else if (cur.id) api(`/api/chats/${cur.id}/delete`, { method: "POST", body: {} }).then(() => { cur.id = null; loadChatList().then(drawSide); }).catch(() => {});
      syncStatus();
    },
    decide: async (m, allow, always) => {
      const cp = m.computer;
      try { await api(`/api/computer/tasks/${cp.task}/decide`, { method: "POST", body: { allow, always, pending: cp._pending?.id } }); } catch (ex) { toast(ex.message, "bad"); }
    },
    reuse: (dataUrl) => { cur.image = dataUrl; drawDocs(); ta.focus(); toast("已把這張圖放進附件：說「把…改成…」就會照著改", "ok"); },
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
    let init = null;
    if (m.gen.edit && u?.image) { try { init = await imgDataUrl(u.image); } catch (_) { init = null; } }
    else if (m.gen.edit && m.gen.base) { try { init = await genImageUrl(m.gen.base); } catch (_) { init = null; } }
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
    row.append(el("span", "spacer"), cancel, ok);
    b.append(ed, row);
    ed.focus();
    cancel.onclick = () => paintReply(m, box, true, acts);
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
      const intent = detectGen(v, !!m.image, wasGen || "chat");
      if (intent) {
        let init = null;
        if (m.image) { try { init = await imgDataUrl(m.image); } catch (_) { init = null; } }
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

function exportChatJson(cur) {
  if (!cur.msgs.length) { toast("這則對話還是空的", "bad"); return; }
  const it = (CHAT2.list || []).find((x) => x.id === cur.id) || {};
  const doc = { format: "xconsole-chat", version: 1, exported_at: new Date().toISOString(), id: cur.id, title: cur.title || "對話",
    model: cur.target, fav: !!it.fav, category: it.category || "", tags: it.tags || [], settings: cur.settings || {},
    ...(cur.summary ? { summary: cur.summary } : {}), messages: cur.msgs.filter((m) => !m.pending).map(packMsg) };
  download(`${(cur.title || "對話").replace(/[\\/:*?"<>|]/g, "_").slice(0, 40)}.json`, JSON.stringify(doc, null, 2), "application/json;charset=utf-8");
}

function openChatSettings(cur, t, done) {
  const st = cur.settings || {};
  const d = el("div", "chat-set");
  const sys = el("textarea");
  sys.rows = 4;
  sys.maxLength = 8000;
  sys.placeholder = "例：你是一名資深的 Python 工程師，回答簡潔，程式碼要有中文註解。\n或：請用條列方式回答。";
  sys.value = st.system || "";
  d.appendChild(fieldBox("系統提示詞", sys, "每次對話都會先告訴模型。用來設定角色、語氣、回答格式。留空＝不設定。"));
  const adv = el("details", "chat-adv");
  adv.appendChild(el("summary", null, "進階：模型參數"));
  adv.appendChild(el("p", "small muted", "留空＝用模型自己的預設值（大多數情況下最好）。改了效果不好，按「恢復預設」即可。"
    + (t && !t.local ? "　第三方 API 只會送出溫度、Top P、新話題、最大回覆長度與隨機種子。" : "")));
  const grid = el("div", "form-row");
  const inputs = {};
  CHAT_PARAMS.forEach(([k, label, hint, lo, hi, step]) => {
    const i = numInput(st[k] ?? "", "預設");
    i.min = String(lo); i.max = String(hi); i.step = String(step);
    i.setAttribute("aria-label", label);
    if (t && !t.local && !STD_PARAMS.includes(k)) i.disabled = true;
    inputs[k] = i;
    grid.appendChild(fieldBox(label, i, hint));
  });
  adv.appendChild(grid);
  if (CHAT_PARAMS.some(([k]) => st[k] !== undefined)) adv.open = true;
  d.appendChild(adv);
  const asDef = el("label", "check-row");
  const cb = el("input");
  cb.type = "checkbox";
  asDef.append(cb, document.createTextNode("之後的新對話也用這組設定"));
  d.appendChild(asDef);
  const reset = el("button", "btn sm", "恢復預設");
  reset.onclick = () => { sys.value = ""; Object.values(inputs).forEach((i) => { i.value = ""; }); };
  d.appendChild(reset);
  modal({ title: "對話設定", bodyNode: d, hasInput: true, confirmText: "儲存", onConfirm: () => {
    const out = {};
    for (const [k, label, , lo, hi] of CHAT_PARAMS) {
      const raw = inputs[k].value.trim();
      if (raw === "") continue;
      const v = Number(raw);
      if (!Number.isFinite(v) || v < lo || v > hi || (["top_k", "max_tokens", "seed"].includes(k) && !Number.isInteger(v))) {
        toast(`${label} 要在 ${lo}～${hi} 之間${["top_k", "max_tokens", "seed"].includes(k) ? "的整數" : ""}`, "bad");
        return;
      }
      out[k] = v;
    }
    if (sys.value.trim()) out.system = sys.value.trim();
    if (st.tools) out.tools = true;
    if (st.think !== undefined) out.think = st.think;
    if (st.tool_allow?.length) out.tool_allow = st.tool_allow;
    cur.settings = out;
    if (cb.checked) { const { tools, tool_allow, ...keep } = out; try { localStorage.setItem(CHAT_DEF_KEY, JSON.stringify(keep)); } catch (_) { /* 無痕 */ } }
    toast("已套用到這則對話", "ok");
    done();
  } });
}

function exportChat(cur) {
  if (!cur.msgs.length) { toast("這則對話還是空的", "bad"); return; }
  const lines = [`# ${cur.title || "對話"}`, ""];
  if (cur.settings?.system) lines.push(`> 系統提示詞：${cur.settings.system.replace(/\n/g, " ")}`, "");
  cur.msgs.forEach((m) => {
    lines.push(m.role === "user" ? "## 我" : "## 模型", "");
    (m.docs || []).forEach((d) => lines.push(`（附件：${d.name}）`));
    if (m.image) lines.push("（附了一張圖）");
    lines.push(m.gen ? genText(m.gen) : (m.content || ""), "");
  });
  download(`${(cur.title || "對話").replace(/[\\/:*?"<>|]/g, "_").slice(0, 40)}.md`, lines.join("\n"), "text/markdown;charset=utf-8");
}

/* ---- 一則訊息：文字與程式碼區塊分開畫；回答下方是動作列 */

function chatBubble(m, i, acts) {
  const b = el("div", "msg " + m.role);
  m._el = b;
  m._i = i;
  paintMsg(m, true, acts);
  return b;
}

function paintReply(m, box, final, acts) {
  const near = box.scrollHeight - box.scrollTop - box.clientHeight < 80;
  paintMsg(m, final, acts);
  if (near) box.scrollTop = box.scrollHeight;
}

function paintMsg(m, final, acts) {
  const b = m._el;
  if (!b) return;
  b.textContent = "";
  if (m.image && !m.gen) { const im = el("img", "msg-img"); im.src = imgSrc(m.image); im.alt = m.tool_img ? "工具回傳的圖片" : "附加的圖片"; b.appendChild(im); }
  else if (m.image_lost) b.appendChild(el("p", "small muted", "這則附的圖當時沒有存下來；要繼續問這張圖請重新附上。"));
  if (m.docs?.length) {
    const row = el("div", "chat-docs");
    m.docs.forEach((d) => row.appendChild(el("span", "chat-doc", `${d.name}・${int(d.chars || 0)} 字${d.lost ? "（內容沒存下來，要再問請重新附上）" : ""}`)));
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
  if (m.role === "assistant") renderRich(b, m.content || (m.pending ? "…" : ""), !final && !m.stat && !m.error);
  else b.appendChild(el("div", "msg-text", m.content));
  if (m.stat) b.appendChild(el("div", "msg-stat small muted", m.stat));
  else if (!final && m.live) b.appendChild(el("div", "msg-stat small muted mono", m.live));
  if (m.error) b.appendChild(el("p", "note bad", m.error));
  if (final && !m.pending && acts) b.appendChild(msgActs(m, acts));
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
    btn("重新生成", () => acts.regen(i()));
    row.appendChild(reportBtn(`對話答覆：${String(m.content || "").slice(0, 40)}`, "回報答錯"));
    const rw = el("select", "msg-rw");
    rw.setAttribute("aria-label", "調整回答");
    rw.disabled = acts.busy();
    [["", "調整回答…"], ...REWRITE.map(([k, l]) => [k, l])].forEach(([k, l]) => { const o = el("option", null, l); o.value = k; rw.appendChild(o); });
    rw.onchange = () => { const k = rw.value; rw.value = ""; if (k) acts.rewrite(i(), k); };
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
      go2.onclick = () => { S.libTab = "sd"; S.sdSub = "rec"; go("models"); };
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
    shots.forEach((sh) => {
      const cell = el("div", "msg-shot");
      const media = el(sh.mime.startsWith("video") ? "video" : "img");
      media.src = sh.url;
      if (media.tagName === "VIDEO") { media.controls = true; media.loop = true; } else media.alt = g.prompt || "";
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
  if (live && cp._shot) {
    const im = el("img", "pc-shot");
    im.src = "data:image/png;base64," + cp._shot;
    im.alt = "這台目前的螢幕";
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
