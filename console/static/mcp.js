/* ================================================================ MCP服務
   管理員在「設定 › MCP服務」接外部的MCP服務，對話、Agent與定時任務的模型就能呼叫它們的工具。
   - 每個服務一列：狀態、工具清單、服務日誌；停用、重新連線、編輯、刪除；「呼叫前不詢問」「開放給一般使用者」兩個開關。
   - 新增與編輯用表單；也可以把Claude Desktop、Cursor的mcpServers整份貼上（機密顯示成「（已設定）」，原樣留著就沿用）。
   - 有服務在連線中時每1.5秒問一次狀態，只換有變的那一列；正在改的JSON不動。
   - 對話頁「選擇工具」選單：內建工具與MCP工具逐項開關（MCP依服務分組），記在這個瀏覽器。 */

const MCP_KIND = { stdio: "本機程式", http: "網路服務", sse: "網路服務（舊版SSE）" };
const MCP_STATE = { ready: ["已連線", "ok"], starting: ["連線中", "warn"], error: ["連線失敗", "bad"], disabled: ["已停用", "idle"] };
const MCP_RT = [["npx", "Node.js（npx）", "https://nodejs.org/"], ["uvx", "uv（uvx）", "https://docs.astral.sh/uv/getting-started/installation/"],
  ["docker", "Docker", "https://docs.docker.com/get-docker/"], ["python", "Python", "https://www.python.org/downloads/"]];
const MCP_NEED = { npx: "Node.js", uvx: "uv" };
const MCP_RT_PKG = { npx: "node", uvx: "uv" };       // 主控台能一鍵裝的執行環境
const rtBusy = (j) => j && (j.state === "downloading" || j.state === "unpacking");
const TOOLS_OFF_KEY = "xconsole-tools-off";
const MCP_OFF_KEY = "xconsole-mcp-off";

const readList = (k) => { try { const v = JSON.parse(localStorage.getItem(k) || "[]"); return Array.isArray(v) ? v : []; } catch (_) { return []; } };
const writeList = (k, v) => { try { localStorage.setItem(k, JSON.stringify([...new Set(v)])); } catch (_) { /* 無痕視窗存不了：這次有效就好 */ } };
function toolsOff() { return readList(TOOLS_OFF_KEY); }
function mcpOff() { return readList(MCP_OFF_KEY); }

// 詢問視窗的內容（對話與Agent共用）：哪個服務的哪個工具、帶什麼參數
function mcpAskBody(a) {
  const d = el("div");
  d.appendChild(el("p", "small", `MCP服務可以操作對應的軟體或資料（例如讀寫檔案、操作瀏覽器、在Blender裡建模）。「${a.server}」的工具 ${a.mcp_tool} 要用這些參數，確認沒問題再允許：`));
  const pre = el("pre", "mono code-pre mcp-args");
  pre.textContent = a.args || "{}";
  d.appendChild(pre);
  return d;
}

/* ---------------------------------------------------------------- 對話頁的工具選單 */
function openToolMenu(anchor, nodeId) {
  const old = document.querySelector(".tool-menu");
  if (old) { old.remove(); return; }
  const pop = el("div", "tool-menu");
  pop.setAttribute("role", "dialog");
  pop.setAttribute("aria-label", "選擇工具");
  pop.appendChild(el("p", "small muted", "讀取中…"));
  anchor.parentNode.appendChild(pop);
  const close = () => { pop.remove(); document.removeEventListener("mousedown", outside, true); document.removeEventListener("keydown", esc); };
  const outside = (e) => { if (!pop.contains(e.target) && e.target !== anchor) close(); };
  const esc = (e) => { if (e.key === "Escape") close(); };
  document.addEventListener("mousedown", outside, true);
  document.addEventListener("keydown", esc);
  api(`/api/assistant/tools?node=${encodeURIComponent(nodeId)}`).then((d) => { if (pop.isConnected) drawToolMenu(pop, d); })
    .catch((ex) => { if (pop.isConnected) errNote(pop, ex.message); });
}

function drawToolMenu(pop, d) {
  pop.textContent = "";
  const off = new Set(toolsOff());
  const moff = new Set(mcpOff());
  const item = (label, on, onChange, cls) => {
    const l = el("label", "tool-item" + (cls ? " " + cls : ""));
    const cb = el("input");
    cb.type = "checkbox";
    cb.checked = on;
    cb.onchange = (e) => onChange(e.target.checked);
    l.append(cb, el("span", null, label));
    return [l, cb];
  };
  const setOff = (name, on) => { if (on) off.delete(name); else off.add(name); writeList(TOOLS_OFF_KEY, [...off]); };
  pop.appendChild(el("div", "tool-grp", "內建工具"));
  d.tools.forEach((n) => pop.appendChild(item(TOOL_LABEL[n] || n, !off.has(n), (on) => setOff(n, on))[0]));
  const head = el("div", "tool-grp", "MCP服務");
  if (d.mcp_admin) {
    const m = el("button", "link-btn", d.mcp.length ? "管理" : "新增");
    m.onclick = () => { pop.remove(); S.settingsTab = "mcp"; go("settings"); };
    head.appendChild(m);
  }
  pop.appendChild(head);
  if (!d.mcp.length) {
    pop.appendChild(el("p", "small muted", d.mcp_admin ? "還沒有接MCP服務。可以接檔案系統、瀏覽器、Blender等，讓模型操作其他軟體。"
      : "管理員還沒有開放MCP服務給你。"));
  }
  d.mcp.forEach((s) => {
    const [label, cls] = MCP_STATE[s.state] || [s.state, "idle"];
    const usable = s.state === "ready";
    const subs = [];
    const [row, cb] = item(s.name, usable && !moff.has(s.id), (on) => {
      if (on) moff.delete(s.id); else moff.add(s.id);
      writeList(MCP_OFF_KEY, [...moff]);
      subs.forEach((x) => { x.disabled = !on; });
    }, "tool-srv");
    cb.disabled = !usable;
    row.append(el("span", "chip " + cls, usable ? `${s.tools.length}個工具` : label));
    if (s.autoApprove) row.appendChild(el("span", "chip", "不詢問"));
    pop.appendChild(row);
    s.tools.forEach((t) => {
      const [r, c] = item(t.name, !off.has(t.model_name), (on) => setOff(t.model_name, on), "tool-sub");
      c.disabled = moff.has(s.id);
      r.title = t.description || "";
      subs.push(c);
      pop.appendChild(r);
    });
  });
  pop.appendChild(el("p", "small muted", "記在這個瀏覽器；沒設「呼叫前不詢問」的MCP服務，模型每次要用都會先問你。"));
}

/* ---------------------------------------------------------------- 設定 › MCP服務 */
async function settingsMcp(wrap) {
  const c = card("MCP服務", "接上外部的MCP服務，對話、Agent與定時任務的模型就能操作其他軟體：讀寫指定的資料夾、操作瀏覽器、查版本庫、在Blender裡建模");
  wrap.appendChild(c);
  const head = c.querySelector(".card-head");
  head.appendChild(el("span", "spacer"));
  const add = el("button", "btn sm primary", "新增服務");
  head.appendChild(add);
  const body = el("div");
  c.appendChild(body);
  loading(body);
  let d;
  try { d = await api("/api/admin/mcp"); } catch (ex) { errNote(body, ex.message); return; }
  body.textContent = "";
  body.appendChild(el("p", "note warn", "本機程式型的服務在主控台這台以主控台的帳號執行，等於讓它執行程式：只接信任的來源。"
    + "模型要呼叫的工具預設每次都先問使用者；只有設成「呼叫前不詢問」的服務，定時任務才用得到。"));
  const rt = el("div", "mcp-rt");
  body.appendChild(rt);
  const list = el("div", "mcp-list");
  body.appendChild(list);
  const st = { d, dirty: false, timer: 0 };
  // 執行環境那一列：Node.js、uv沒有就給一鍵安裝（下載官方原檔、核對sha256，裝在主控台自己的資料夾），裝的時候顯示進度
  function drawRt() {
    const items = [el("span", "small muted", `主控台這台（${st.d.os}）：`)];
    const errs = [];
    MCP_RT.forEach(([k, name, link]) => {
      const has = st.d.runtimes[k];
      const pkg = MCP_RT_PKG[k];
      const job = pkg && st.d.rt_install?.[pkg];
      if (has) { items.push(el("span", "chip ok", `${name}：有`)); return; }
      if (rtBusy(job)) {
        const pct = job.total ? `${Math.floor((job.got / job.total) * 100)}%` : fmtBytes(job.got);
        items.push(el("span", "chip warn", `${job.label}：${job.state === "unpacking" ? "解壓縮中" : `下載中 ${pct}`}`));
        return;
      }
      if (job?.supported) {
        const b = el("button", "btn sm primary", `一鍵安裝${MCP_NEED[k]}`);
        b.title = `下載官方的${job.label}，核對sha256後裝在主控台自己的資料夾；不改系統設定、不需要系統管理員權限`;
        b.onclick = async () => {
          b.disabled = true;
          try { apply(await api(`/api/admin/mcp/runtime/${pkg}`, { method: "POST", body: {} })); } catch (ex) { toast(ex.message, "bad"); b.disabled = false; }
        };
        items.push(b);
        if (job.state === "failed" && job.error) errs.push(el("p", "note bad", `${job.label}沒有裝好：${job.error}`));
        return;
      }
      const a = el("a", "chip warn", `${name}：沒有，按這裡看怎麼裝`);
      a.href = link;
      a.target = "_blank";
      a.rel = "noopener";
      items.push(a);
    });
    const sig = JSON.stringify([st.d.runtimes, st.d.rt_install]);
    if (rt.dataset.sig === sig) return;
    rt.dataset.sig = sig;
    rt.replaceChildren(...items, ...errs);
    wrap.querySelectorAll(".mcp-need").forEach((w) => { w.hidden = !!st.d.runtimes[w.dataset.need]; });
  }

  const tc = card("加常用服務", "都是開發者官方文件裡的寫法，來源都不是中國廠商；按一下帶進新增表單，改好路徑或網址再儲存");
  wrap.appendChild(tc);
  const tpls = el("div", "mcp-tpls");
  d.templates.forEach((t) => {
    const b = el("button", "mcp-tpl");
    b.append(el("b", null, t.name), el("span", "small", t.note));
    if (t.by) b.appendChild(el("span", "small muted", `來源：${t.by}`));
    if (t.need) {
      const w = el("span", "small warn-t mcp-need", `要先有${MCP_NEED[t.need]}：按上面的「一鍵安裝${MCP_NEED[t.need]}」`);
      w.dataset.need = t.need;
      w.hidden = !!d.runtimes[t.need];
      b.appendChild(w);
    }
    b.onclick = () => openMcpEdit(st, null, t, apply);
    tpls.appendChild(b);
  });
  tc.appendChild(tpls);
  tc.appendChild(el("p", "small muted", "Photoshop、達文西、資料庫等軟體也有社群做的MCP服務：在GitHub搜尋「軟體名 MCP」，把說明裡的設定貼到下面即可；社群版請先確認來源。"));

  const jc = card("用JSON設定", "跟Claude Desktop、Cursor的mcpServers格式一樣，可以直接貼上");
  wrap.appendChild(jc);
  const ta = el("textarea", "mono mcp-json");
  ta.rows = 14;
  ta.spellcheck = false;
  ta.setAttribute("aria-label", "MCP設定（JSON）");
  ta.value = d.export;
  ta.oninput = (_e) => { st.dirty = true; };
  jc.appendChild(ta);
  jc.appendChild(el("p", "small muted", `機密（env的值、headers的值）顯示成「${d.secret_mark}」，原樣留著就沿用原本的值。`
    + "另外可以加四個鍵：disabled（停用）、autoApprove（呼叫前不詢問）、shared（開放給一般使用者）、timeout（每次呼叫最多幾秒，5～600）。"));
  const jerr = el("div");
  jc.appendChild(jerr);
  const acts = el("div", "slot-actions");
  const merge = el("button", "btn primary", "合併進現有設定");
  const replace = el("button", "btn danger", "以這份取代全部");
  const reset = el("button", "btn", "還原成目前的設定");
  acts.append(merge, replace, reset);
  jc.appendChild(acts);
  const sendJson = async (rep) => {
    jerr.textContent = "";
    try {
      const r = await api("/api/admin/mcp/import", { method: "POST", body: { text: ta.value, replace: rep } });
      const parts = [r.added.length ? `新增${r.added.join("、")}` : "", r.changed.length ? `更新${r.changed.join("、")}` : "",
        r.deleted.length ? `刪除${r.deleted.join("、")}` : ""].filter(Boolean);
      toast(parts.length ? `已儲存：${parts.join("；")}` : "沒有變動", "ok");
      st.dirty = false;
      apply(r);
    } catch (ex) { errNote(jerr, ex.message); }
  };
  merge.onclick = () => sendJson(false);
  replace.onclick = () => modal({ title: "以這份取代全部", bodyNode: el("p", null, "JSON裡沒有寫到的服務會被刪除，連同它們的機密；確定嗎？"),
    confirmText: "取代", danger: true, onConfirm: () => sendJson(true) });
  reset.onclick = () => { ta.value = st.d.export; st.dirty = false; jerr.textContent = ""; };
  add.onclick = () => openMcpEdit(st, null, null, apply);

  // 只換有變的那一列；展開中的工具清單與日誌維持展開
  function draw() {
    const rows = new Map([...list.children].map((n) => [n.dataset.id, n]));
    if (!st.d.servers.length) {
      list.textContent = "";
      list.appendChild(el("p", "small muted", "還沒有MCP服務。按右上角「新增服務」、用下面的常用服務，或把Claude Desktop的設定貼到最下面。"));
    } else list.querySelector(":scope > p")?.remove();
    st.d.servers.forEach((s, i) => {
      const sig = JSON.stringify([s.state, s.error, s.info, s.tools.length, s.autoApprove, s.shared, s.disabled, s.name, s.log.length, s.config]);
      const cur = rows.get(s.id);
      rows.delete(s.id);
      if (cur && cur.dataset.sig === sig) { if (list.children[i] !== cur) list.insertBefore(cur, list.children[i] || null); return; }
      const row = mcpRow(s, st, apply);
      row.dataset.sig = sig;
      if (cur) {
        cur.querySelectorAll("details").forEach((x, k) => { const n = row.querySelectorAll("details")[k]; if (n) n.open = x.open; });
        cur.replaceWith(row);
      } else list.insertBefore(row, list.children[i] || null);
    });
    rows.forEach((n) => n.remove());
    if (!st.dirty) ta.value = st.d.export;
    drawRt();
    clearTimeout(st.timer);
    if (st.d.servers.some((s) => s.state === "starting") || Object.values(st.d.rt_install || {}).some(rtBusy)) st.timer = setTimeout(poll, 1500);
  }
  async function poll() {
    if (!list.isConnected) return;
    try { st.d = await api("/api/admin/mcp"); } catch (_) { st.timer = setTimeout(poll, 3000); return; }
    if (list.isConnected) draw();
  }
  function apply(r) { st.d = r; draw(); }
  draw();
}

function mcpRow(s, st, apply) {
  const row = el("div", "mcp-row");
  row.dataset.id = s.id;
  const [word, cls] = MCP_STATE[s.state] || [s.state, "idle"];
  const top = el("div", "mcp-top");
  const name = el("div", "mcp-name");
  name.append(el("span", "dot " + ({ ok: "on", warn: "warn", bad: "bad" }[cls] || "")), el("b", null, s.name),
    el("span", "chip " + cls, word), el("span", "small muted", MCP_KIND[s.kind] + (s.info ? `・${s.info}` : "")));
  const acts = el("div", "row-acts");
  const post = async (path, body) => {
    try { apply(await api(`/api/admin/mcp/${s.id}/${path}`, { method: "POST", body: body || {} })); } catch (ex) { toast(ex.message, "bad"); }
  };
  const toggle = el("button", "btn sm", s.disabled ? "啟用" : "停用");
  toggle.onclick = () => post("flags", { disabled: !s.disabled });
  acts.appendChild(toggle);
  if (!s.disabled) {
    const re = el("button", "btn sm", "重新連線");
    re.onclick = () => { re.disabled = true; re.textContent = "連線中…"; post("restart"); };
    acts.appendChild(re);
  }
  const ed = el("button", "btn sm", "編輯");
  ed.onclick = () => openMcpEdit(st, s, null, apply);
  const del = el("button", "btn sm danger", "刪除");
  del.onclick = () => modal({ title: `刪除 ${s.name}`, bodyNode: el("p", null, "設定與它的機密一起刪除，對話、Agent、定時任務就不能再用它的工具。"),
    confirmText: "刪除", danger: true, onConfirm: () => post("delete") });
  acts.append(ed, del);
  top.append(name, acts);
  row.appendChild(top);
  const flags = el("div", "mcp-flags");
  const flag = (label, on, key, hint) => {
    const l = el("label", "check-row small");
    const cb = el("input");
    cb.type = "checkbox";
    cb.checked = on;
    cb.onchange = (e) => post("flags", { [key]: e.target.checked });
    l.append(cb, document.createTextNode(" " + label));
    l.title = hint;
    flags.appendChild(l);
  };
  flag("呼叫前不詢問", s.autoApprove, "autoApprove", "勾了之後模型呼叫這個服務的工具不再先問；定時任務只能用勾了的服務");
  flag("開放給一般使用者", s.shared, "shared", "沒勾的話只有管理員的對話與Agent用得到");
  row.appendChild(flags);
  if (s.state === "error" && s.error) row.appendChild(el("p", "note bad", s.error));
  if (s.tools.length) {
    const dt = el("details", "mcp-tools");
    dt.appendChild(el("summary", "small", `${s.tools.length}個工具`));
    const ul = el("ul");
    s.tools.forEach((t) => {
      const li = el("li");
      li.append(el("b", "mono", t.name), el("span", "small muted", t.description ? `　${t.description.length > 140 ? t.description.slice(0, 140) + "…" : t.description}` : ""));
      ul.appendChild(li);
    });
    dt.appendChild(ul);
    row.appendChild(dt);
  }
  if (s.log.length) {
    const dl = el("details", "mcp-log");
    dl.appendChild(el("summary", "small", "服務日誌"));
    const pre = el("pre", "mono small");
    pre.textContent = s.log.join("\n");
    dl.appendChild(pre);
    row.appendChild(dl);
  }
  return row;
}

// 新增或編輯一個服務（tpl＝常用服務的範本）。送出失敗時視窗留著、錯誤寫在窗內
function openMcpEdit(st, s, tpl, apply) {
  const mark = st.d.secret_mark;
  const cfg = s ? s.config : tpl ? tpl.cfg : { command: "", args: [] };
  const taken = new Set(st.d.servers.map((x) => x.name));
  // 範本用英文的鍵當名稱：工具名稱只留英數字，給模型看的「mcp__files__read_file」才看得懂
  let nm = s ? s.name : tpl ? tpl.key : "";
  if (!s && nm) { const base = nm; for (let i = 2; taken.has(nm); i++) nm = `${base} ${i}`; }
  const d = el("div", "mcp-form");
  if (tpl) {
    const p = el("p", "small", tpl.note);
    if (tpl.link) { const a = el("a", null, "　說明文件"); a.href = tpl.link; a.target = "_blank"; a.rel = "noopener"; p.appendChild(a); }
    d.appendChild(p);
    if (tpl.need && !st.d.runtimes[tpl.need]) d.appendChild(el("p", "note warn", `主控台這台還沒有${MCP_NEED[tpl.need]}：可以先存起來，到「MCP服務」上方按「一鍵安裝${MCP_NEED[tpl.need]}」，裝好會自動重新連線。`));
  }
  const fName = textInput(nm, "例：filesystem");
  const kind = cfg.url ? (cfg.type === "sse" ? "sse" : "http") : "stdio";
  const fKind = selectInput([["stdio", "本機程式（stdio）"], ["http", "網路服務（Streamable HTTP）"], ["sse", "網路服務（舊版SSE）"]], kind);
  const fCmd = textInput(cfg.command || "", "例：npx、uvx、docker，或完整路徑");
  const fArgs = el("textarea", "mono");
  fArgs.rows = 4;
  fArgs.value = (cfg.args || []).join("\n");
  fArgs.placeholder = "-y\n@modelcontextprotocol/server-filesystem\n/home/me/Documents";
  const fCwd = textInput(cfg.cwd || "", "選填；完整路徑");
  const fEnv = el("textarea", "mono");
  fEnv.rows = 3;
  fEnv.value = Object.entries(cfg.env || {}).map(([k, v]) => `${k}=${v}`).join("\n");
  fEnv.placeholder = "GITHUB_TOKEN=ghp_…";
  const fUrl = textInput(cfg.url || "", "https://mcp.example.com/mcp");
  const fHdr = el("textarea", "mono");
  fHdr.rows = 3;
  fHdr.value = Object.entries(cfg.headers || {}).map(([k, v]) => `${k}: ${v}`).join("\n");
  fHdr.placeholder = "Authorization: Bearer 你的令牌";
  const fCa = el("textarea", "mono");
  fCa.rows = 3;
  fCa.value = cfg.ca || "";
  fCa.placeholder = "-----BEGIN CERTIFICATE-----（對方用公開憑證就留空）";
  const fTmo = numInput(cfg.timeout || "", "120");
  fTmo.min = "5";
  fTmo.max = "600";
  const chk = (label, on) => {
    const l = el("label", "check-row");
    const cb = el("input");
    cb.type = "checkbox";
    cb.checked = !!on;
    l.append(cb, document.createTextNode(" " + label));
    return [l, cb];
  };
  const [dL, fDis] = chk("停用（設定留著，不連線）", cfg.disabled);
  const [aL, fAuto] = chk("呼叫前不詢問（定時任務只能用勾了的服務）", cfg.autoApprove);
  const [sL, fShare] = chk("開放給一般使用者", cfg.shared);
  const stdioBox = el("div");
  stdioBox.append(fieldBox("指令", fCmd, "主控台這台要找得到這個程式；找不到時連線失敗會寫要裝什麼"),
    fieldBox("參數（一行一個）", fArgs), fieldBox("工作資料夾", fCwd),
    fieldBox("環境變數（一行一個，名稱=值）", fEnv, `金鑰放這裡：加密存放，之後顯示成「${mark}」；原樣留著就沿用`));
  const httpBox = el("div");
  httpBox.append(fieldBox("網址", fUrl, "要 https；本機與內網可以用 http。金鑰不要放在網址裡，寫在下面的標頭"),
    fieldBox("標頭（一行一個，名稱: 值）", fHdr, `加密存放，之後顯示成「${mark}」；原樣留著就沿用`),
    fieldBox("對方的CA憑證（自建CA才需要）", fCa, "PEM格式；用它驗證對方，不會關掉憑證檢查"));
  const sync = () => { stdioBox.hidden = fKind.value !== "stdio"; httpBox.hidden = fKind.value === "stdio"; };
  fKind.onchange = sync;
  sync();
  d.append(fieldBox("名稱", fName, "中英文、數字、空白、底線、點與連字號"), fieldBox("類型", fKind), stdioBox, httpBox,
    fieldBox("每次呼叫最多幾秒", fTmo, "留空＝120秒"), dL, aL, sL);
  const err = el("div");
  d.appendChild(err);
  const ov = modal({ title: s ? `編輯MCP服務 ${s.name}` : "新增MCP服務", bodyNode: d, hasInput: true });
  const lines = (t) => t.value.split("\n").map((x) => x.trim()).filter(Boolean);
  const pairs = (t, sep, what) => {
    const out = {};
    for (const ln of lines(t)) {
      const i = ln.indexOf(sep);
      if (i < 1) throw new Error(`${what}「${ln.slice(0, 30)}」要寫成 名稱${sep}值`);
      out[ln.slice(0, i).trim()] = ln.slice(i + 1).trim();
    }
    return out;
  };
  formButton(ov, "儲存並連線", "primary", async () => {
    err.textContent = "";
    let config;
    try {
      config = fKind.value === "stdio"
        ? { command: fCmd.value.trim(), args: fArgs.value.split("\n").map((x) => x.trim()).filter(Boolean), ...(fCwd.value.trim() ? { cwd: fCwd.value.trim() } : {}),
          env: pairs(fEnv, "=", "環境變數") }
        : { url: fUrl.value.trim(), ...(fKind.value === "sse" ? { type: "sse" } : {}), headers: pairs(fHdr, ":", "標頭"),
          ...(fCa.value.trim() ? { ca: fCa.value.trim() } : {}) };
    } catch (ex) { errNote(err, ex.message); return; }
    Object.assign(config, { disabled: fDis.checked, autoApprove: fAuto.checked, shared: fShare.checked, ...(fTmo.value ? { timeout: Number(fTmo.value) } : {}) });
    try {
      const r = await api("/api/admin/mcp/save", { method: "POST", body: { ...(s ? { id: s.id } : {}), name: fName.value.trim(), config } });
      ov.remove();
      toast(r.added.length ? "已新增，正在連線" : r.changed.length ? "已儲存" : "沒有變動", "ok");
      apply(r);
    } catch (ex) { errNote(err, ex.message); }
  });
  fName.focus();
}
