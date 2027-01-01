/* ================================================================ 對話的周邊：設定與提示詞、匯出、匯入與備份、問題清單、輸入框高度
   主流程在chat.js，這裡都是從那一頁開出來的視窗與小選單。 */

const CHAT_INPUT_H_KEY = "xconsole-chat-input-h";

/* ---- 對話設定：系統提示詞（可以存好幾組）與取樣參數 */
async function openChatSettings(cur, t, done) {
  const st = cur.settings || {};
  const d = el("div", "chat-set");
  const sys = el("textarea");
  sys.rows = 4;
  sys.maxLength = 8000;
  sys.placeholder = "例：你是一名資深的 Python 工程師，回答簡潔，程式碼要有中文註解。\n或：請用條列方式回答。";
  sys.value = st.system || "";
  d.appendChild(promptPicker(sys));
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
  const def = chatDefaults();
  const hasDef = chatDefKey(def) !== chatDefKey({});
  const wasDef = hasDef && chatDefKey(def) === chatDefKey(st);
  cb.checked = wasDef;
  asDef.append(cb, document.createTextNode("之後的新對話也用這組設定"));
  d.appendChild(asDef);
  d.appendChild(el("p", "small muted", wasDef ? "這組就是新對話的預設；取消勾選並儲存，新對話就回到不帶設定"
    : hasDef ? "新對話目前用的是另一組預設；勾選並儲存會換成這一組" : "新對話目前不帶任何設定"));
  const reset = el("button", "btn sm", "恢復預設");
  reset.onclick = () => { sys.value = ""; Object.values(inputs).forEach((i) => { i.value = ""; }); };
  d.appendChild(reset);
  schedDialog("對話設定", d, [["儲存", "primary", () => {
    const out = {};
    for (const [k, label, , lo, hi] of CHAT_PARAMS) {
      const raw = inputs[k].value.trim();
      if (raw === "") continue;
      const v = Number(raw), whole = ["top_k", "max_tokens", "seed"].includes(k);
      if (!Number.isFinite(v) || v < lo || v > hi || (whole && !Number.isInteger(v))) throw new Error(`${label}要在${lo}～${hi}之間${whole ? "的整數" : ""}`);
      out[k] = v;
    }
    if (sys.value.trim()) out.system = sys.value.trim();
    ["tools", "think", "tool_allow", "kbs"].forEach((k) => { if (st[k] !== undefined) out[k] = st[k]; });       // 不在這個視窗裡改的，照留
    cur.settings = out;
    try {
      if (cb.checked) { const { tools, tool_allow, kbs, ...keep } = out; localStorage.setItem(CHAT_DEF_KEY, JSON.stringify(keep)); }
      else if (wasDef) localStorage.removeItem(CHAT_DEF_KEY);
    } catch (_) { /* 無痕視窗存不了 */ }
    toast(cb.checked ? "已套用到這則對話，之後的新對話也用這組設定" : wasDef ? "已套用到這則對話，新對話不再帶這組設定" : "已套用到這則對話", "ok");
    done();
  }]]);
}

// 存好的提示詞：挑一組填進下面的框，或把框裡的內容取個名字存起來。存在主控台，換瀏覽器也在
function promptPicker(sys) {
  const box = el("div", "prompt-pick");
  const sel = selectInput([["", "讀取中…"]], "");
  const name = textInput("", "取個名字，例：翻譯助手");
  name.maxLength = 40;
  const save = el("button", "btn sm", "存成一組"), del = el("button", "btn sm", "刪除這組");
  const err = el("div");
  box.append(fieldBox("存好的提示詞", sel), fieldBox("把下面的內容存起來", name), save, del, err);
  let items = [];
  const draw = (pick = "") => {
    sel.textContent = "";
    [["", items.length ? "挑一組填進下面" : "還沒有存過"], ...items.map((x) => [x.name, x.name])].forEach(([v, l]) => {
      const o = el("option", null, l);
      o.value = v;
      if (v) o.dataset.i18nSkip = "";
      sel.appendChild(o);
    });
    sel.value = pick;
    del.hidden = !pick;
  };
  const put = async (next, pick, msg) => {
    errNote(err, "");
    try { items = (await api("/api/chats/prompts", { method: "POST", body: { items: next } })).items; } catch (ex) { errNote(err, ex.message); return; }
    draw(pick);
    toast(msg, "ok");
  };
  sel.onchange = (e) => {
    const it = items.find((x) => x.name === e.target.value);
    if (it) { sys.value = it.text; name.value = it.name; }
    del.hidden = !it;
  };
  save.onclick = () => {
    const n = name.value.trim(), text = sys.value.trim();
    const at = items.findIndex((x) => x.name === n);
    const next = items.slice();
    if (at >= 0) next[at] = { name: n, text }; else next.push({ name: n, text });
    return put(next, n, at >= 0 ? "已更新這組提示詞" : "已存成一組提示詞");
  };
  del.onclick = () => put(items.filter((x) => x.name !== sel.value), "", "已刪除這組提示詞");
  imeGuard(name, () => save.click());
  api("/api/chats/prompts").then((r) => { items = r.items; draw(items.find((x) => x.text === sys.value.trim())?.name); }).catch((ex) => { draw(); errNote(err, ex.message); });
  return box;
}

/* ---- 匯出 */
const chatFile = (cur, ext) => `${(cur.title || "對話").replace(/[\\/:*?"<>|]/g, "_").slice(0, 40)}.${ext}`;

// 附圖內嵌進檔案，換一台主控台匯入也看得到；讀不到的標成沒存下來
async function exportChatJson(cur) {
  if (!cur.msgs.length) { toast("這則對話還是空的", "bad"); return; }
  const it = (CHAT2.list || []).find((x) => x.id === cur.id) || {};
  const messages = [];
  for (const m of cur.msgs.filter((x) => !x.pending)) {
    const o = packMsg(m);
    try {
      if (o.image) o.image = await imgDataUrl(o.image);
      if (o.images) o.images = await Promise.all(o.images.map(imgDataUrl));
    } catch (_) { delete o.image; delete o.images; delete o.tool_img; o.image_lost = true; }
    messages.push(o);
  }
  const doc = { format: "xconsole-chat", version: 1, exported_at: new Date().toISOString(), id: cur.id, title: cur.title || "對話",
    model: cur.target, created: it.created, updated: it.updated, fav: !!it.fav, category: it.category || "", tags: it.tags || [], settings: cur.settings || {},
    ...(cur.summary ? { summary: cur.summary } : {}), messages };
  download(chatFile(cur, "json"), JSON.stringify(doc, null, 2), "application/json;charset=utf-8");
}

function exportChat(cur) {
  if (!cur.msgs.length) { toast("這則對話還是空的", "bad"); return; }
  const lines = [`# ${cur.title || "對話"}`, ""];
  if (cur.settings?.system) lines.push(`> 系統提示詞：${cur.settings.system.replace(/\n/g, " ")}`, "");
  cur.msgs.forEach((m) => {
    lines.push(m.role === "user" ? "## 我" : "## 模型", "");
    (m.docs || []).forEach((d) => lines.push(`（附件：${d.name}）`));
    const nImg = msgImgs(m).length;
    if (nImg) lines.push(nImg > 1 ? `（附了${nImg}張圖）` : "（附了一張圖）");
    lines.push(m.gen ? genText(m.gen) : (m.content || ""), "");
    if (m.cites?.length) lines.push("出處：", ...m.cites.map((c) => `- [${c.n}] ${[c.kb_name, citeLabel(c)].filter(Boolean).join("・")}`), "");
  });
  download(chatFile(cur, "md"), lines.join("\n"), "text/markdown;charset=utf-8");
}

/* ---- 匯入與備份 */
const IMPORT_BATCH = 20, IMPORT_BATCH_CHARS = 8e6, IMPORT_FILE_MAX = 500 * 1024 * 1024;

// 一個檔案裡有幾則對話：我們自己匯出的一檔一則，其他服務匯出的是一整個清單
function chatsInFile(text) {
  let d;
  try { d = JSON.parse(text); } catch (_) { throw new Error("不是JSON檔，或檔案沒有下載完整"); }
  const list = Array.isArray(d) ? d : Array.isArray(d?.conversations) ? d.conversations : [d];
  if (!list.length) throw new Error("檔案裡沒有對話");
  // 清單裡直接是一則一則的訊息，就是一則對話
  return list.every((x) => x && typeof x === "object" && "role" in x && "content" in x) ? [{ messages: list }] : list;
}
// 分批送：一批太大主控台不收，一則一則送又太慢
function importBatches(list) {
  const out = [];
  let size = 0;
  list.forEach((x) => {
    const n = JSON.stringify(x).length;
    if (!out.length || out[out.length - 1].length >= IMPORT_BATCH || size + n > IMPORT_BATCH_CHARS) { out.push([]); size = 0; }
    out[out.length - 1].push(x);
    size += n;
  });
  return out;
}

async function importChats(files, line) {
  const sum = { added: 0, same: 0, full: 0, bad: [] };
  for (const f of files) {
    if (/\.zip$/i.test(f.name)) { sum.bad.push(`${f.name}：請先解壓縮，再選裡面的conversations.json`); continue; }
    if (f.size > IMPORT_FILE_MAX) { sum.bad.push(`${f.name}：超過500 MB`); continue; }
    let parts;
    try { parts = importBatches(chatsInFile(await f.text())); } catch (ex) { sum.bad.push(`${f.name}：${ex.message}`); continue; }
    for (const [i, items] of parts.entries()) {
      line.textContent = `正在匯入${f.name}（${i + 1}/${parts.length}批）…`;
      try {
        const r = await api("/api/chats/import", { method: "POST", body: { items } });
        ["added", "same", "full"].forEach((k) => { sum[k] += r[k]; });
        r.bad.forEach((b) => sum.bad.push(`${b.title || "沒有標題的對話"}：${b.error}`));
      } catch (ex) { sum.bad.push(`${f.name}第${i + 1}批：${ex.message}`); }
    }
  }
  line.textContent = "";
  return sum;
}

function importResult(r) {
  const box = el("div");
  const t = [r.added ? `匯入了${r.added}則` : "沒有新的對話匯入", r.same ? `${r.same}則已經在這裡，沒有重複放` : "",
    r.full ? `${r.full}則放不下：每個人最多存500則，先刪掉一些再匯入一次` : ""].filter(Boolean).join("；");
  box.appendChild(el("p", "note " + (r.added && !r.full ? "ok" : "warn"), t + "。"));
  if (r.bad.length) {
    box.appendChild(el("p", "small", `${r.bad.length}則沒有匯入：`));
    const ul = el("ul", "small chat-bad");
    r.bad.slice(0, 20).forEach((b) => ul.appendChild(el("li", null, b)));
    box.appendChild(ul);
  }
  return box;
}

async function openChatBackup(changed) {
  const d = el("div", "chat-io");
  const inp = el("input");
  inp.type = "file";
  inp.accept = ".json,application/json";
  inp.multiple = true;
  inp.hidden = true;
  const pick = el("button", "btn sm primary", "選檔案匯入");
  const line = el("p", "small muted"), res = el("div");
  pick.onclick = () => inp.click();
  inp.onchange = async (e) => {
    const files = [...e.currentTarget.files];
    e.currentTarget.value = "";
    if (!files.length) return;
    pick.disabled = true;
    res.textContent = "";
    const r = await importChats(files, line);
    pick.disabled = false;
    res.appendChild(importResult(r));
    if (r.added) changed();
  };
  const back = el("div");
  d.append(el("h4", null, "匯入對話"),
    el("p", "small muted", "收這裡匯出的JSON，以及其他對話服務匯出的conversations.json（下載到的是zip就先解壓縮）。同一則匯入第二次不會重複。檔案裡的工具開關與知識庫設定不會帶進來。"),
    inp, pick, line, res, el("h4", null, "每日備份"), back);
  const ov = modal({ title: "匯入與備份", bodyNode: d, hasInput: true });
  ov.querySelector(".modal").classList.add("wide");
  ov.querySelector(".actions .btn").textContent = "關閉";

  const draw = async () => {
    let r;
    try { r = await api("/api/chats/backups"); } catch (ex) { errNote(back, ex.message); return; }
    back.textContent = "";
    back.appendChild(el("p", "small muted", `主控台每天自動備份一次對話與附圖，留${r.keep_days}天，同樣加密。能救回刪掉或改壞的對話；整顆硬碟壞掉要靠整台電腦的備份。`));
    if (r.error) back.appendChild(el("p", "note bad", `上次備份沒有做完：${r.error}`));
    if (!r.items.length) back.appendChild(el("p", "small muted", "還沒有你的備份；主控台開著的時候，每天會自動做一次。"));
    r.items.forEach((x) => {
      const row = el("div", "chat-back");
      const say = !x.chats ? "備份的時候你還沒有對話" : x.gone ? `${int(x.chats)}則，其中${int(x.gone)}則現在已經不在` : `${int(x.chats)}則，現在都還在`;
      row.append(el("b", null, `${x.day.slice(0, 4)}/${x.day.slice(4, 6)}/${x.day.slice(6)}`), el("span", "small muted", say), el("span", "spacer"));
      const miss = el("button", "btn sm", "只找回不見的");
      miss.disabled = !x.gone;
      miss.onclick = () => restore(x, false);
      const all = el("button", "btn sm", "全部換回這一天");
      all.disabled = !x.chats;
      all.onclick = () => restore(x, true);
      row.append(miss, all);
      back.appendChild(row);
    });
    const acts = el("div", "slot-actions");
    if (isAdmin()) {
      const now = el("button", "btn sm", "現在備份一次");
      now.onclick = async () => { now.disabled = true; try { await api("/api/chats/backups/run", { method: "POST", body: {} }); toast("備份好了", "ok"); } catch (ex) { toast(ex.message, "bad"); } draw(); };
      acts.appendChild(now);
    }
    if (r.items.length) {
      const wipe = el("button", "btn sm danger", "刪掉我的備份");
      wipe.onclick = () => modal({ title: "刪掉你的所有對話備份？", danger: true, confirmText: "刪除", bodyNode: el("p", null, "只刪備份，現在的對話不動。刪掉之後，以前刪除的對話就找不回來了。"),
        onConfirm: async () => { try { await api("/api/chats/backups/forget", { method: "POST", body: {} }); toast("已刪掉你的備份", "ok"); } catch (ex) { toast(ex.message, "bad"); } draw(); } });
      acts.appendChild(wipe);
    }
    back.appendChild(acts);
  };
  const restore = (x, every) => {
    const go = async () => {
      try {
        const r = await api("/api/chats/backups/restore", { method: "POST", body: { day: x.day, every } });
        toast(`找回${r.restored}則` + (r.full ? `；${r.full}則放不下，先刪掉一些再試` : "") + (r.bad ? `；${r.bad}則的備份壞了，沒有放回` : ""), r.full || r.bad ? "bad" : "ok");
      } catch (ex) { toast(ex.message, "bad"); return; }
      // 目前開著的那則可能換回舊的內容：重新打開才不會拿畫面上的版本蓋回去
      if (every && CHAT2.cur?.id && !CHAT2.cur.busy) { CHAT2.cur = null; ov.remove(); if (S.view === "chat") viewChat(); return; }
      changed();
      draw();
    };
    if (!every) { go(); return; }
    modal({ title: "全部換回這一天的內容？", danger: true, confirmText: "換回", onConfirm: go,
      bodyNode: el("p", null, "備份裡有的對話都會換成那一天的內容，那天之後在這些對話裡新增的訊息會不見。那天之後才開的新對話不受影響。") });
  };
  draw();
}

/* ---- 問題清單：跳到某個提問，順便選回答時畫面怎麼捲 */
function openOutline(anchor, cur, jump) {
  const old = document.querySelector(".outline");
  if (old) { old.remove(); return; }
  const pop = el("div", "outline");
  pop.setAttribute("role", "dialog");
  pop.setAttribute("aria-label", "問題清單");
  const close = () => { pop.remove(); document.removeEventListener("mousedown", outside, true); document.removeEventListener("keydown", esc); };
  const outside = (e) => { if (!pop.contains(e.target) && !anchor.contains(e.target)) close(); };
  const esc = (e) => { if (e.key === "Escape") close(); };
  const how = selectInput([["", "跟著回答往下捲"], ["stay", "停在問題，從頭讀"]], lsGet(CHAT_SCROLL_KEY) || "");
  how.onchange = (e) => lsSet(CHAT_SCROLL_KEY, e.target.value);
  pop.appendChild(fieldBox("回答出來時", how));
  const asked = cur.msgs.filter((m) => m.role === "user");
  pop.appendChild(el("div", "tool-grp", asked.length ? `這則對話問了${asked.length}個問題` : "這則對話還沒有問題"));
  const ol = el("ol", "outline-list");
  asked.forEach((m) => {
    const li = el("li"), b = el("button", "link-btn", (m.content || "").replace(/\s+/g, " ").slice(0, 80) || "（沒有文字）");
    b.dataset.i18nSkip = "";
    b.onclick = () => { close(); jump(m); };
    li.appendChild(b);
    ol.appendChild(li);
  });
  pop.appendChild(ol);
  anchor.parentNode.appendChild(pop);
  document.addEventListener("mousedown", outside, true);
  document.addEventListener("keydown", esc);
  ol.lastElementChild?.scrollIntoView({ block: "nearest" });
}

/* ---- 輸入框上緣可以往上拉高，高度記在這個瀏覽器；鍵盤用上下鍵 */
function inputResizer(row, ta) {
  const bar = el("div", "input-grip");
  bar.tabIndex = 0;
  bar.setAttribute("role", "separator");
  bar.setAttribute("aria-orientation", "horizontal");
  bar.setAttribute("aria-label", "調整輸入框高度");
  bar.title = "往上拉可以把輸入框變高，按兩下恢復";
  const set = (h) => { ta.style.height = h ? `${Math.max(52, Math.min(h, window.innerHeight * 0.5))}px` : ""; };
  const keep = () => lsSet(CHAT_INPUT_H_KEY, String(Math.round(parseFloat(ta.style.height) || 0)));
  set(Number(lsGet(CHAT_INPUT_H_KEY)) || 0);
  bar.onpointerdown = (e) => {
    const y = e.clientY, h = ta.offsetHeight, k = ta.getBoundingClientRect().height / (h || 1) || 1;
    bar.setPointerCapture(e.pointerId);
    bar.onpointermove = (m) => set(h + (y - m.clientY) / k);
    bar.onpointerup = bar.onpointercancel = () => { bar.onpointermove = null; keep(); };
  };
  bar.ondblclick = () => { set(0); keep(); };
  bar.onkeydown = (e) => {
    if (e.key !== "ArrowUp" && e.key !== "ArrowDown") return;
    e.preventDefault();
    set(ta.offsetHeight + (e.key === "ArrowUp" ? 24 : -24));
    keep();
  };
  row.prepend(bar);
}
