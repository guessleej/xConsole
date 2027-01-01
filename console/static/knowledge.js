/* ================================================================ 知識庫
   把自己的檔案放進來，對話與Agent回答時先去裡面找，再附上出處（點編號看原文）。
   - 檔案在主控台抽字、切段、加密存放；檢索一律在主控台用提問者本人的身分做，看不到的知識庫查不到。
   - 有嵌入模型在跑：文字比對加語意相近的段落；沒有也能用，只比對文字。頁面上說明現在是哪一種。
   - 回答裡的[數字]由這裡核對：對不上檢索結果的拿掉，留下來的才變成可以點的編號。 */

const KB_FILE_EXAMPLES = "PDF、Word、Excel、PowerPoint、純文字、Markdown、網頁、電子書、程式碼";
const KB_POLL = 2000;
// 選檔視窗給選的副檔名，跟主控台extract.py收的一樣
const DOC_ACCEPT = ".adoc,.asm,.astro,.awk,.bat,.bib,.c,.cc,.cfg,.cjs,.clj,.cmake,.cmd,.conf,.cpp,.cs,.css,.csv,.cxx,.dart,.diff,.dockerfile,.docx,.eml,"
  + ".epub,.erl,.ex,.exs,.f90,.fish,.go,.gradle,.graphql,.groovy,.h,.hcl,.hh,.hpp,.hs,.htm,.html,.ics,.ini,.ipynb,.java,.jl,.js,.json,"
  + ".jsonl,.jsx,.kt,.kts,.less,.log,.lua,.m,.makefile,.markdown,.md,.mjs,.mk,.ml,.mm,.nim,.odp,.ods,.odt,.org,.pas,.patch,.pdf,.php,.pl,"
  + ".plist,.pm,.pptx,.properties,.proto,.ps1,.py,.r,.rb,.rs,.rst,.rtf,.s,.sass,.scala,.scss,.sh,.sol,.sql,.srt,.svelte,.swift,.tex,.tf,"
  + ".toml,.ts,.tsv,.tsx,.txt,.vb,.vbs,.vcf,.vtt,.vue,.xlsx,.xml,.yaml,.yml,.zig,.zsh";

async function kbFetch(fresh) {
  if (!fresh && S.kb) return S.kb;
  S.kb = await api("/api/kb");
  return S.kb;
}
const kbMode = (d) => (d.embed.length ? "hybrid" : "text");
const kbFileErr = (name, ex) => `${name}：${ex.message}`;

/* ---- 出處 */

const CITE_RX = /[[［【]\s*(\d{1,3}(?:\s*[,，、]\s*\d{1,3})*)\s*[\]］】](?!\()/g;
const CITE_CODE = /(```[\s\S]*?(?:```|$)|`[^`\n]*`)/;

// 跟主控台knowledge.check_cites同一套規則：只留檢索結果裡有的編號，[1,2]拆成[1][2]；程式碼不動
function checkCites(text, hits) {
  const ok = new Set(hits.map((h) => h.n)), used = new Set();
  const out = String(text || "").split(CITE_CODE).map((p, i) => (i % 2 ? p : p.replace(CITE_RX, (_, s) => s.match(/\d+/g).map(Number)
    .filter((n) => ok.has(n)).map((n) => { used.add(n); return `[${n}]`; }).join("")))).join("");
  return { text: out, cites: hits.filter((h) => used.has(h.n)) };
}
const stripCites = (text) => String(text || "").split(CITE_CODE).map((p, i) => (i % 2 ? p : p.replace(CITE_RX, ""))).join("");

// 存進對話的出處：帶著那一段原文，之後檔案刪掉了也看得到當時引用的內容
const citePack = (h) => ({ n: h.n, kb: h.kb, doc: h.doc, at: h.at, kb_name: String(h.kb_name || "").slice(0, 60), name: String(h.name || "").slice(0, 200),
  ...(h.page ? { page: String(h.page).slice(0, 80) } : {}), ...(h.head ? { head: String(h.head).slice(0, 120) } : {}), text: String(h.text || "").slice(0, 4000) });
const citeLabel = (c) => [c.name, c.page || c.head].filter(Boolean).join("・");

function citeMark(c) {
  const b = el("button", "cite", String(c.n));
  b.type = "button";
  b.title = citeLabel(c);
  b.setAttribute("aria-label", `看出處${c.n}的原文：${citeLabel(c)}`);
  b.onclick = () => openCite(c);
  return b;
}

// 回答下面的出處清單：標了哪幾個編號就列哪幾個
function citeList(cites) {
  const d = el("div", "cite-list");
  d.appendChild(el("div", "small", "出處（點一下看原文）"));
  cites.forEach((c) => {
    const b = el("button", "cite-row");
    b.type = "button";
    const t = el("span", "cite-name");
    t.append(el("span", null, citeLabel(c)), ...(c.text ? [el("span", "small muted", c.text.replace(/\s+/g, " ").slice(0, 60))] : []));
    t.dataset.i18nSkip = "";
    b.append(el("span", "cite", String(c.n)), t);
    b.onclick = () => openCite(c);
    d.appendChild(b);
  });
  return d;
}

// 出處是工作資料夾的檔案或網頁：顯示做事當時讀到的內容，網頁另外給連結
function openSource(c) {
  const d = el("div", "cite-doc"), t = el("div", "cite-raw", c.text || "（沒有留下內容）");
  t.dataset.i18nSkip = "";
  if (/^https?:\/\//i.test(c.url || "")) {
    const a = el("a", "small", c.url);
    a.href = c.url;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    d.appendChild(a);
  }
  d.append(el("p", "small muted", c.src === "web" ? "Agent當時讀到的網頁內容（節錄）：" : "Agent當時讀到的檔案內容（節錄）："), t);
  readModal(`出處${c.n}：${citeLabel(c)}`, d).querySelector(".modal").classList.add("wide");
}

// 原文：引用的那一段與前後幾段，可以往前往後翻；檔案已經刪掉就顯示回答當時存下來的那一段
async function openCite(c) {
  if (!c.kb) { openSource(c); return; }
  const d = el("div", "cite-doc");
  const head = el("p", "small muted", [c.kb_name, c.head].filter(Boolean).join("・"));
  head.dataset.i18nSkip = "";
  const box = el("div", "cite-text");
  const nav = el("div", "slot-actions");
  d.append(head, box, nav);
  loading(box);
  const ov = modal({ title: `出處${c.n}：${citeLabel(c)}`, bodyNode: d });
  ov.querySelector(".modal").classList.add("wide");
  ov.querySelector(".actions .btn").textContent = "關閉";
  const row = (text, where, hit) => {
    const p = el("div", "cite-part" + (hit ? " hit" : ""));
    if (where) p.appendChild(el("div", "small muted", where));
    const t = el("div", "cite-raw", text);
    t.dataset.i18nSkip = "";
    p.appendChild(t);
    box.appendChild(p);
    return p;
  };
  const show = async (at) => {
    let r;
    try { r = await api(`/api/kb/${c.kb}/doc/${c.doc}?at=${at}`); } catch (ex) {
      box.textContent = "";
      nav.textContent = "";
      if (c.text) row(c.text, c.page || "", true);
      box.appendChild(el("p", "note warn", c.text ? `${ex.message}。上面是回答當時引用的那一段。` : ex.message));
      return;
    }
    box.textContent = "";
    let hit = null;
    r.rows.forEach((x) => { const p = row(x.text, [`第${x.i + 1}段`, x.page].filter(Boolean).join("・"), x.i === c.at); if (x.i === c.at) hit = p; });
    nav.textContent = "";
    const prev = el("button", "btn sm", "看前面"), next = el("button", "btn sm", "看後面");
    prev.disabled = r.rows[0].i === 0;
    next.disabled = r.rows[r.rows.length - 1].i >= r.total - 1;
    prev.onclick = () => show(Math.max(0, r.at - 5));
    next.onclick = () => show(Math.min(r.total - 1, r.at + 5));
    nav.append(prev, next, el("span", "small muted", `這個檔共${int(r.total)}段`));
    if (hit) box.scrollTop = hit.offsetTop - box.offsetTop - 12;
  };
  show(c.at);
}

/* ---- 對話與Agent：勾選要查哪幾個知識庫 */

async function openKbMenu(anchor, picked, onPick) {
  const old = document.querySelector(".tool-menu");
  if (old) { old.remove(); return; }
  const pop = el("div", "tool-menu kb-menu");
  pop.setAttribute("role", "dialog");
  pop.setAttribute("aria-label", "選擇要查的知識庫");
  pop.appendChild(el("p", "small muted", "讀取中…"));
  anchor.parentNode.appendChild(pop);
  const close = () => { pop.remove(); document.removeEventListener("mousedown", outside, true); document.removeEventListener("keydown", esc); };
  const outside = (e) => { if (!pop.contains(e.target) && !anchor.contains(e.target)) close(); };
  const esc = (e) => { if (e.key === "Escape") close(); };
  document.addEventListener("mousedown", outside, true);
  document.addEventListener("keydown", esc);
  let d;
  try { d = await kbFetch(true); } catch (ex) { errNote(pop, ex.message); return; }
  if (!pop.isConnected) return;
  pop.textContent = "";
  const sel = new Set((picked || []).filter((id) => d.items.some((k) => k.id === id)));
  const head = el("div", "tool-grp", "回答前先查這些知識庫");
  const toPage = el("button", "link-btn", d.items.length ? "管理" : "建立知識庫");
  toPage.onclick = () => { close(); go("kb"); };
  head.appendChild(toPage);
  pop.appendChild(head);
  if (!d.items.length) pop.appendChild(el("p", "small muted", "還沒有知識庫。建一個、把檔案放進去，之後提問就能勾選它，回答會附上出處。"));
  d.items.forEach((k) => {
    const l = el("label", "tool-item");
    const cb = el("input");
    cb.type = "checkbox";
    cb.checked = sel.has(k.id);
    cb.disabled = !k.chunks;
    cb.onchange = (e) => {
      const on = e.target.checked;
      if (on && sel.size >= 10) { e.target.checked = false; toast("一次最多查10個知識庫", "bad"); return; }
      if (on) sel.add(k.id); else sel.delete(k.id);
      onPick([...sel]);
    };
    const name = el("span", null, k.name);
    name.dataset.i18nSkip = "";
    l.append(cb, name, el("span", "chip idle", k.chunks ? `${int(k.docs)}個檔` : "還沒有檔案"));
    pop.appendChild(l);
  });
  if (d.items.length) pop.appendChild(el("p", "small muted", kbMode(d) === "hybrid" ? "現在用文字比對加語意檢索：換個說法問也找得到。"
    : "現在只比對文字：問題裡要有文件用到的字。管理者可以在知識庫頁準備嵌入模型，換個說法也找得到。"));
  if (sel.size !== (picked || []).length) onPick([...sel]);       // 已經刪掉或不再分享的，勾選跟著拿掉
}

// 收檔：一個一個送，失敗的逐個說原因。回真的放進去幾個
async function kbAddFiles(kid, files, step) {
  let ok = 0;
  const bad = [];
  for (const [i, f] of files.entries()) {
    step?.(i, files.length, f.name);
    if (f.size > (S.kb?.file_mb || 30) * 1048576) { bad.push(`${f.name}超過${S.kb?.file_mb || 30} MB`); continue; }
    try { await api(`/api/kb/${kid}/add`, { method: "POST", body: { name: f.name, b64: await readB64(f) } }); ok += 1; } catch (ex) { bad.push(kbFileErr(f.name, ex)); }
  }
  S.kb = null;
  return { ok, bad };
}

// 附件太長、裝不進模型的上下文：改放進知識庫，提問時只帶相關的段落
function kbFromFiles(files, done) {
  kbFetch(true).then((d) => {
    const mine = d.items.filter((k) => k.mine);
    const body = el("div");
    const sel = selectInput([["", "建一個新的"], ...mine.map((k) => [k.id, k.name])], "");
    const name = textInput((files[0].name || "").replace(/\.[^.]+$/, "").slice(0, 60), "知識庫名稱");
    name.maxLength = 60;
    const nameBox = fieldBox("新知識庫的名稱", name);
    sel.onchange = (e) => { nameBox.hidden = !!e.target.value; };
    const line = el("p", "small muted");
    body.append(el("p", "small", "檔案放進知識庫後，這則對話提問時會先找出相關的段落再交給模型，不必整份塞進去。"), fieldBox("放進哪個知識庫", sel), nameBox, line);
    schedDialog("把檔案放進知識庫", body, [["放進去", "primary", async () => {
      const kid = sel.value || (await api("/api/kb/save", { method: "POST", body: { name: name.value.trim() } })).id;
      const r = await kbAddFiles(kid, files, (i, n, f) => { line.textContent = `正在讀${f}（${i + 1}/${n}）…`; });
      line.textContent = "";
      if (!r.ok) throw new Error(r.bad.join("；"));
      r.bad.forEach((b) => toast(b, "bad"));
      toast("已放進知識庫，這則對話會查它", "ok");
      done(kid);
    }]]);
  }).catch((ex) => toast(ex.message, "bad"));
}

/* ---- 知識庫頁：左邊是知識庫清單，右邊是選到的那一個 */

async function viewKb() {
  const main = $("#main"), v = S.view;
  let d;
  try { d = await kbFetch(true); } catch (ex) { if (S.view === v) { main.textContent = ""; const w = el("div", "wrap"); errNote(w, ex.message); main.appendChild(w); } return; }
  if (S.view !== v) return;
  main.textContent = "";
  const wrap = el("div", "wrap");
  main.appendChild(wrap);
  const modeBox = el("section", "card kb-mode");
  const grid = el("div", "kb-grid");
  const left = el("section", "card kb-list-card"), right = el("section", "card kb-detail");
  grid.append(left, right);
  wrap.append(modeBox, grid);
  if (!d.fts) {
    modeBox.appendChild(el("p", "note bad", "主控台這台的Python沒有全文檢索元件（SQLite FTS5），知識庫不能用。請管理者更新Python後重新啟動主控台。"));
    grid.hidden = true;
    return;
  }

  // ---- 現在怎麼找：只有內容變了才重畫
  let modeKey = "";
  const drawMode = () => {
    const su = d.setup;
    const key = JSON.stringify([d.embed, su && su.state, su && su.step, su && su.error]);
    if (key === modeKey) { const p = modeBox.querySelector(".kb-pct"); if (p && su) setText(p, kbSetupText(su)); return; }
    modeKey = key;
    modeBox.textContent = "";
    const h = el("div", "kb-mode-h");
    const on = d.embed.length > 0;
    h.append(el("h2", null, on ? "文字比對加語意檢索" : "目前只比對文字"), el("span", "chip " + (on ? "ok" : "idle"), on ? "兩種都用" : "沒有嵌入模型"));
    modeBox.appendChild(h);
    modeBox.appendChild(el("p", "small muted", on ? "先用文字比對找出用字相同的段落，再用嵌入模型找出意思相近的段落，兩邊合併排序。"
      : "現在照問題裡的字去找，文件裡要有同樣的字才找得到；換一種說法問可能就找不到。準備一個嵌入模型（把文字換成可以比較意思的數字）後，意思相近的段落也找得到。"));
    if (on) { modeBox.appendChild(el("p", "small muted", `目前用的嵌入模型：${d.embed.join("、")}`)); }
    if (on || !d.choices) { if (!on) modeBox.appendChild(el("p", "small muted", "嵌入模型要由管理者準備。")); return; }
    if (su?.state === "running") {
      const row = el("div", "slot-actions");
      row.appendChild(el("span", "small kb-pct", kbSetupText(su)));
      if (su.step === "download") {
        const c = el("button", "btn sm", "取消下載");
        c.onclick = async () => { c.disabled = true; try { await api("/api/kb/embed/cancel", { method: "POST", body: {} }); } catch (ex) { toast(ex.message, "bad"); c.disabled = false; } };
        row.appendChild(c);
      }
      modeBox.appendChild(row);
      return;
    }
    if (su?.state === "failed") modeBox.appendChild(el("p", "note bad", `上次沒有準備好：${su.error}`));
    const b = el("button", "btn sm primary", "準備嵌入模型");
    b.onclick = () => kbSetupDialog(d, () => tick(true));
    modeBox.appendChild(b);
  };

  // ---- 左：清單
  let listKey = "";
  const drawList = () => {
    const key = JSON.stringify([d.items.map((k) => [k.id, k.name, k.docs, k.chunks, k.vec_docs, k.job?.done, k.error, k.share]), S.kbId]);
    if (key === listKey) return;
    listKey = key;
    const top = left.querySelector(".kb-rows")?.scrollTop || 0;
    left.textContent = "";
    const h = el("div", "card-head");
    h.append(el("h2", null, "知識庫"), el("span", "spacer"));
    const add = el("button", "btn sm primary", "新增知識庫");
    add.onclick = () => kbEdit(d, null, (id) => { S.kbId = id; viewKb(); });
    h.appendChild(add);
    left.appendChild(h);
    if (!d.items.length) left.appendChild(el("p", "small muted", "還沒有知識庫。先新增一個，再把檔案放進去。"));
    const rows = el("div", "kb-rows");
    d.items.forEach((k) => {
      const b = el("button", "kb-row");
      if (k.id === S.kbId) b.setAttribute("aria-current", "true");
      const t = el("b", null, k.name);
      t.dataset.i18nSkip = "";
      b.append(t, el("span", "small muted", `${int(k.docs)}個檔・${int(k.chunks)}段${k.mine ? "" : "・別人分享的"}`));
      const st = kbState(k, d);
      if (st) b.appendChild(el("span", "chip " + st[1], st[0]));
      b.onclick = () => { S.kbId = k.id; drawList(); openOne(); };
      rows.appendChild(b);
    });
    left.appendChild(rows);
    rows.scrollTop = top;
  };

  // ---- 右：選到的知識庫
  let one = null, oneKey = "", filter = "";
  const openOne = async () => {
    const id = S.kbId;
    if (!d.items.some((k) => k.id === id)) {
      one = null;
      right.textContent = "";
      right.append(el("h2", null, "怎麼用"), (() => {
        const ol = el("ol", "kb-how");
        ["新增一個知識庫，例如「人事規章」。", `把檔案拖進來：${KB_FILE_EXAMPLES}都可以。`, "到「對話」按輸入框下面的「知識庫」，勾選要查的那個。",
          "直接提問。回答會標上編號，點編號就看得到原文那一段。"].forEach((x) => ol.appendChild(el("li", null, x)));
        return ol;
      })(), el("p", "small muted", "檔案與索引都加密存在主控台這台電腦。用這裡的模型回答時，內容不會送到網路上；選第三方API的模型時，查到的段落會跟問題一起送過去。掃描成圖片的PDF讀不出字，要先轉成有文字的檔。"));
      return;
    }
    let r;
    try { r = await api("/api/kb/" + id); } catch (ex) { errNote(right, ex.message); return; }
    if (S.view !== v || S.kbId !== id) return;
    const key = JSON.stringify([r, filter]);
    if (key === oneKey && one?.id === id) return;
    const same = one?.id === id && right.querySelector(".kb-docs");
    oneKey = key;
    one = r;
    if (same) { drawHead(); drawDocs(); } else drawOne();
  };
  const drawHead = () => {
    const k = one, h = right.querySelector(".kb-head");
    h.textContent = "";
    const t = el("h2", null, k.name);
    t.dataset.i18nSkip = "";
    h.append(t, el("span", "spacer"));
    if (k.mine) {
      const ed = el("button", "btn sm", "名稱與分享");
      ed.onclick = () => kbEdit(d, k, () => tick(true));
      const rb = el("button", "btn sm", "重建索引");
      rb.title = "換了嵌入模型，或檢索結果怪怪的時候用；檔案不必重新上傳";
      rb.onclick = async () => { try { await api(`/api/kb/${k.id}/rebuild`, { method: "POST", body: {} }); toast("開始重建索引", "ok"); tick(true); } catch (ex) { toast(ex.message, "bad"); } };
      const rm = el("button", "btn sm danger", "刪除");
      rm.onclick = () => modal({ title: "刪除這個知識庫？", danger: true, confirmText: "刪除", bodyNode: el("p", null, `「${k.name}」裡的${int(k.docs)}個檔案與索引會一起刪掉，不能復原。用它回答過的對話還在，編號點開會顯示當時引用的那一段。`),
        onConfirm: async () => { try { await api(`/api/kb/${k.id}/delete`, { method: "POST", body: {} }); } catch (ex) { toast(ex.message, "bad"); return; } S.kbId = ""; toast("已刪除", "ok"); viewKb(); } });
      h.append(ed, rb, rm);
    }
    const sub = right.querySelector(".kb-sub");
    sub.textContent = "";
    if (k.desc) { const p = el("p", "small", k.desc); p.dataset.i18nSkip = ""; sub.appendChild(p); }
    const share = k.share === "all" ? "分享給所有人" : Array.isArray(k.share) ? `分享給${k.share.length}個群組` : "只有自己看得到";
    sub.appendChild(el("p", "small muted", `${int(k.docs)}個檔・${int(k.chars)}字・${int(k.chunks)}段・${k.mine ? share : `由${k.owner}分享`}`));
    const st = kbState(k, d);
    if (k.error) sub.appendChild(el("p", "note warn", `語意索引沒有做完：${k.error}。文字比對照常能用，會自動再試。`));
    else if (st) sub.appendChild(el("p", "small muted", st[2]));
  };
  const drawDocs = () => {
    const box = right.querySelector(".kb-docs"), top = box.scrollTop;
    box.textContent = "";
    const rows = one.items.filter((x) => !filter || x.name.toLowerCase().includes(filter));
    if (!rows.length) box.appendChild(el("p", "small muted", one.items.length ? "沒有符合的檔名。" : one.mine ? "還沒有檔案。把檔案拖進來，或按「放進檔案」。" : "還沒有檔案。"));
    rows.forEach((x) => {
      const r = el("div", "kb-doc");
      const b = el("button", "link-btn kb-doc-n", x.name);
      b.dataset.i18nSkip = "";
      b.title = "看抽出來的文字";
      b.onclick = () => openCite({ n: "", kb: one.id, doc: x.id, at: 0, name: x.name, kb_name: one.name });
      r.append(b, el("span", "small muted", `${int(x.chars)}字・${int(x.chunks)}段${x.pages ? `・${int(x.pages)}頁` : ""}`));
      if (x.truncated) r.appendChild(el("span", "chip warn", `太長，只收前${int(x.chars)}字`));
      r.appendChild(el("span", "spacer"));
      if (one.mine) {
        const del = el("button", "btn sm", "移除");
        del.setAttribute("aria-label", `移除${x.name}`);
        del.onclick = () => modal({ title: "移除這個檔案？", danger: true, confirmText: "移除", bodyNode: el("p", null, `「${x.name}」的內容與索引會從知識庫刪掉。`),
          onConfirm: async () => { try { await api(`/api/kb/${one.id}/doc/${x.id}/delete`, { method: "POST", body: {} }); } catch (ex) { toast(ex.message, "bad"); return; } tick(true); } });
        r.appendChild(del);
      }
      box.appendChild(r);
    });
    box.scrollTop = top;
  };
  const addTo = async (files) => {
    if (!one?.mine) { toast(one ? "這是別人分享的知識庫，不能放檔案" : "先新增或選一個知識庫", "bad"); return; }
    if (!files.length) return;
    const kid = one.id, line = right.querySelector(".kb-up");
    line.hidden = false;
    const r = await kbAddFiles(kid, files, (i, n, f) => { line.textContent = `正在讀${f}（${i + 1}/${n}）…`; });
    line.hidden = true;
    if (r.ok) toast(`放進${r.ok}個檔案`, "ok");
    if (r.bad.length) {
      const ul = el("ul");
      r.bad.forEach((b) => ul.appendChild(el("li", "small", b)));
      modal({ title: `${r.bad.length}個檔案沒有放進去`, bodyNode: ul }).querySelector(".actions .btn").textContent = "知道了";
    }
    if (S.view === v) tick(true);
  };
  const drawOne = () => {
    right.textContent = "";
    filter = "";
    right.append(el("div", "card-head kb-head"), el("div", "kb-sub"));
    const bar = el("div", "kb-bar");
    if (one.mine) {
      const inp = el("input");
      inp.type = "file";
      inp.multiple = true;
      inp.accept = DOC_ACCEPT;
      inp.hidden = true;
      inp.onchange = (e) => { const fs = [...e.currentTarget.files]; e.currentTarget.value = ""; addTo(fs); };
      const b = el("button", "btn sm primary", "放進檔案");
      b.onclick = () => inp.click();
      bar.append(inp, b, el("span", "small muted", `也可以直接拖進來；一個檔最大${d.file_mb} MB`));
    }
    const q = el("input", "chat-search");
    q.type = "search";
    q.placeholder = "找檔名";
    q.setAttribute("aria-label", "找檔名");
    q.oninput = (e) => { filter = e.target.value.trim().toLowerCase(); drawDocs(); };
    bar.append(el("span", "spacer"), q);
    const up = el("p", "small kb-up");
    up.hidden = true;
    right.append(bar, up, el("div", "kb-docs"));
    right.appendChild(kbTry(() => one, v));
    drawHead();
    drawDocs();
  };

  if (!d.items.some((k) => k.id === S.kbId)) S.kbId = d.items[0]?.id || "";
  drawMode();
  drawList();
  await openOne();
  dropTarget("放進這個知識庫", addTo);

  // 有事在做才輪詢（準備模型、算向量），只換有變的那幾塊
  let timer = 0;
  const busy = () => d.setup?.state === "running" || d.items.some((k) => k.job);
  async function tick(now) {
    clearTimeout(timer);
    if (!modeBox.isConnected) return;
    if (now || busy()) {
      try { d = await kbFetch(true); } catch (_) { timer = setTimeout(tick, KB_POLL * 3); return; }
      if (!modeBox.isConnected) return;
      drawMode();
      drawList();
      await openOne();
    }
    if (busy()) timer = setTimeout(tick, KB_POLL);
  }
  if (busy()) timer = setTimeout(tick, KB_POLL);
}

const kbSetupText = (s) => (s.step === "download" ? `正在下載${s.name}…${s.pct}%` : `正在啟動${s.name}…（第一次要一兩分鐘）`);

// 語意索引的狀態：[標籤, 顏色, 說明]；全部做好、或這台沒有嵌入模型就不標
function kbState(k, d) {
  if (k.job) return [`整理中${Math.floor((100 * k.job.done) / (k.job.total || 1))}%`, "warn", "正在背景做語意索引；做完之前先用文字比對，可以照常提問。"];
  if (!k.chunks || !d.embed.length) return null;
  if (k.vec_model && !d.embed.includes(k.vec_model)) return ["只比對文字", "idle", `這個知識庫的語意索引是用${k.vec_model}做的，它現在沒有在跑。啟動它，或按「重建索引」改用現在的嵌入模型。`];
  return k.vec_docs < k.docs ? ["排隊中", "idle", "還有檔案沒做語意索引，馬上開始；先用文字比對。"] : null;
}

function kbEdit(d, k, done) {
  const body = el("div");
  const name = textInput(k?.name || "", "例：人事規章"), desc = el("textarea");
  name.maxLength = 60;
  desc.rows = 2;
  desc.maxLength = 300;
  desc.value = k?.desc || "";
  body.append(fieldBox("名稱", name), fieldBox("說明（選填）", desc, "寫給其他人看：裡面放了什麼、什麼時候更新的"));
  let picks = null, sel = null;
  if (d.can_share) {
    const now = k?.share || "";
    sel = selectInput([["", "只有自己"], ["all", "所有人"], ...(d.groups?.length ? [["some", "指定的群組"]] : [])], Array.isArray(now) ? "some" : now);
    const gs = el("div", "chips");
    picks = new Set(Array.isArray(now) ? now : []);
    (d.groups || []).forEach((g) => {
      const l = el("label", "tool-item"), cb = el("input");
      cb.type = "checkbox";
      cb.checked = picks.has(g.id);
      cb.onchange = (e) => { if (e.target.checked) picks.add(g.id); else picks.delete(g.id); };
      const t = el("span", null, g.name);
      t.dataset.i18nSkip = "";
      l.append(cb, t);
      gs.appendChild(l);
    });
    gs.hidden = sel.value !== "some";
    sel.onchange = (e) => { gs.hidden = e.target.value !== "some"; };
    body.append(fieldBox("誰可以查", sel, "分享出去的人可以提問、看原文段落，不能改內容"), gs);
  }
  const dlg = schedDialog(k ? "名稱與分享" : "新增知識庫", body, [[k ? "儲存" : "建立", "primary", async () => {
    const share = sel ? { share: sel.value === "some" ? [...picks] : sel.value } : {};
    const r = await api("/api/kb/save", { method: "POST", body: { ...(k ? { id: k.id } : {}), name: name.value.trim(), desc: desc.value.trim(), ...share } });
    S.kb = null;
    done(r.id);
  }]]);
  imeGuard(name, () => dlg.buttons[0].click());
  name.focus();
}

// 準備嵌入模型：選機器與模型，之後下載、找空欄位、啟動都由主控台做，關掉網頁也會繼續
function kbSetupDialog(d, done) {
  const nodes = (S.fleet?.nodes || []).filter((n) => n.online && !n.managed);
  if (!nodes.length) { toast("沒有連得上的機器可以跑嵌入模型", "bad"); return; }
  const body = el("div");
  const nSel = selectInput(nodes.map((n) => [n.id, n.name]), curNode()?.id);
  const cSel = selectInput(d.choices.map((c) => [c.id, `${c.name}（${c.vendor}）`]), d.choices[0].id);
  const why = el("p", "small muted");
  const explain = (id) => { const c = d.choices.find((x) => x.id === id); why.textContent = `${c.why}。下載約${int(c.size_mb)} MB，授權：${c.license}。`; };
  cSel.onchange = (e) => explain(e.target.value);
  explain(cSel.value);
  body.append(el("p", "small", "會下載模型檔，再開一格欄位把它跑起來。啟動前一樣會檢查這台的記憶體夠不夠。"), fieldBox("跑在哪一台", nSel), fieldBox("嵌入模型", cSel), why);
  schedDialog("準備嵌入模型", body, [["開始準備", "primary", async () => {
    await api("/api/kb/embed/setup", { method: "POST", body: { node: nSel.value, choice: cSel.value } });
    done();
  }]]);
}

// 試查：不經過模型，直接看會找到哪幾段，用來判斷檔案放得對不對
function kbTry(one, v) {
  const box = el("details", "kb-try");
  box.appendChild(el("summary", null, "試查：看一個問題會找到哪幾段"));
  const row = el("div", "kb-bar");
  const q = el("input", "chat-search");
  q.placeholder = "例：特休可以遞延嗎";
  q.setAttribute("aria-label", "試查的問題");
  const b = el("button", "btn sm", "查");
  const out = el("div", "kb-hits");
  row.append(q, b);
  box.append(row, out);
  const run = async () => {
    if (!q.value.trim()) return;
    b.disabled = true;
    let r;
    try { r = await api("/api/kb/search", { method: "POST", body: { kbs: [one().id], q: q.value.trim() } }); } catch (ex) { errNote(out, ex.message); b.disabled = false; return; }
    b.disabled = false;
    if (S.view !== v) return;
    out.textContent = "";
    out.appendChild(el("p", "small muted", r.hits.length ? `找到${r.hits.length}段（${r.mode === "hybrid" ? "文字比對加語意檢索" : "只比對文字"}）` : "沒有找到。換個說法，或用文件裡會出現的字再試一次。"));
    r.notes.forEach((x) => out.appendChild(el("p", "note warn", x)));
    r.hits.forEach((h) => out.appendChild(citeRowWithText(h)));
  };
  b.onclick = run;
  imeGuard(q, run);
  return box;
}
function citeRowWithText(h) {
  const b = el("button", "cite-row");
  const t = el("span", "cite-name");
  t.append(el("b", null, citeLabel(h)), el("span", "small muted", h.text.replace(/\s+/g, " ").slice(0, 120)));
  t.dataset.i18nSkip = "";
  b.append(el("span", "cite", String(h.n)), t);
  b.onclick = () => openCite(h);
  return b;
}
