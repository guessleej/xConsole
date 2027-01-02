/* xConsole 主要頁面：概覽、執行、對話、Agent、畫圖、影片，以及設定裡的推理引擎與第三方 API。
   動線照 docs/WORKFLOW.md：這台機器從零到能用是一條路（裝引擎 → 下載模型 → 執行 → 對話／Agent／畫圖／影片），
   機群管理退到設定。全站共用「目前這台機器」（S.node），只有一台時不用選。
   共用的小工具（el、api、card、modal、imeGuard…）在 app.js。 */

/* ---------------------------------------------------------------- 目前這台機器 */

try { S.node = localStorage.getItem("xconsole-node") || null; } catch (_) { S.node = null; }

function curNode() {
  const ns = S.fleet?.nodes || [];
  return ns.find((n) => n.id === S.node) || ns.find((n) => n.online) || ns[0] || null;
}

function setNode(id) {
  S.node = id;
  try { localStorage.setItem("xconsole-node", id); } catch (_) { /* 無痕模式：只記在這個分頁 */ }
}

// 工作台標題旁直接改這台的顯示名稱（完整設定仍在「設定 › 機器 › 修改」）
function renameMachine(n) {
  const body = el("div");
  const fName = textInput(n.name, "例：AI 研究中心主機");
  body.appendChild(fieldBox("名稱", fName, "1～40 個字；工作台標題、機器清單與報表都用這個名稱"));
  const ov = modal({ title: "改機器名稱", bodyNode: body, hasInput: true });
  const save = async () => {
    try {
      await api(`/api/nodes/${n.id}/update`, { method: "POST", body: { name: fName.value.trim() } });
      ov.remove();
      toast("名稱已更新", "ok");
      await refresh();
    } catch (ex) { toast(ex.message, "bad"); }
  };
  imeGuard(fName, save);
  formButton(ov, "儲存", "primary", save);
  fName.focus();
  fName.select();
}

// 頂列右側的機器切換：只有一台時不顯示名稱（重複又會擠壞導覽列），連不上時留一個短標示
function renderNodePick() {
  const box = $("#nodepick");
  if (!box) return;
  const ns = S.fleet?.nodes || [];
  const n = curNode();
  box.textContent = "";
  if (!n) return;
  if (ns.length < 2) {
    if (!n.online) box.appendChild(el("span", "nodepick-off", "連不上"));
    return;
  }
  const sel = el("select", "nodepick-sel");
  sel.setAttribute("aria-label", "目前這台機器");
  for (const [gname, gnodes] of groups()) {
    const og = el("optgroup");
    og.label = gname;
    gnodes.forEach((x) => {
      const o = el("option", null, x.name + (x.online ? "" : "（連不上）"));
      o.value = x.id;
      og.appendChild(o);
    });
    sel.appendChild(og);
  }
  sel.value = n.id;
  sel.onchange = (e) => {
    setNode(e.target.value);
    // 從「全部機器」挑一台，就看那一台；停在某一格的子頁時回到那一頁的清單
    const id = pageOf();
    goPage(id === "home" ? "one" : id);
  };
  box.appendChild(sel);
}

/* ---------------------------------------------------------------- 共用：等級與三色分層條 */

// 藍色＝放顯示卡（最快）、綠色＝放系統記憶體、灰色＝放硬碟（最慢）
function splitBar(split, opts = {}) {
  const box = el("div", "split" + (opts.big ? " big" : ""));
  const s = split || {};
  const tot = (s.gpu || 0) + (s.ram || 0) + (s.disk || 0);
  if (!tot) return box;
  [["gpu", "放顯示卡"], ["ram", "放系統記憶體"], ["disk", "放硬碟"]].forEach(([k, label]) => {
    if (!s[k]) return;
    const seg = el("i", "split-" + k);
    seg.style.flexGrow = String(s[k]);
    seg.title = `${label} ${fmt(s[k])} GiB`;
    box.appendChild(seg);
  });
  box.title = "藍色＝放顯示卡（最快）、綠色＝放系統記憶體、灰色＝放硬碟（最慢）";
  return box;
}

// 等級的字：頻寬不知道時速度算不出來，放得下就說「放得下」，不要說成「勉強」
function levelOf(p) {
  if (p?.level === "ok" && p.tok_s == null && !p.cpu_moe) return ["放得下", "ok"];
  return LEVEL[p?.level] || LEVEL.unknown;
}

// 一格「等級＋預估速度＋分層條」：模型清單、搜尋結果、執行頁共用
function planCell(p) {
  const cell = el("div", "plan-cell");
  if (!p) { cell.appendChild(el("span", "chip idle", "待更新")); return cell; }
  const [lbl, cls] = levelOf(p);
  const top = el("div", "plan-top");
  top.appendChild(el("span", "chip " + cls, lbl));
  top.appendChild(el("span", "small mono", p.tok_s != null ? (p.tok_s < 1 ? "不到 1 tok/s" : `${p.measured ? "實測" : "約"} ${fmt(p.tok_s, 0)} tok/s`) : "速度未知"));
  if (p.guess) top.appendChild(el("span", "small muted", "（估算）"));
  else if (!p.measured && (p.calibrated || p.fit)) top.appendChild(el("span", "small muted", "（依這台實測校正）"));
  cell.appendChild(top);
  cell.appendChild(splitBar(p.split));
  return cell;
}

// 從任何清單按「執行」：帶到執行頁並選好這顆
function runModel(n, m) {
  setNode(n.id);
  S.runPick = m.id;
  S.runEng = m.engine;
  go("run");
}

const tileOf = (k, v, s) => {
  const t = el("div", "tile");
  t.append(el("div", "k", k), el("div", "v", v));
  if (s) t.appendChild(el("div", "s", s));
  return t;
};

// 只能把文字變成向量的嵌入模型：不能聊天，選聊天模型的地方都不列
const embedOnly = (s) => (s.caps || []).includes("嵌入") && !s.caps.includes("文字");
// 放語言模型的欄位：執行頁管理全部，聊天與Agent只列能聊天的
const modelSlots = (n) => (n?.state?.slots || []).filter((s) => isLlm(s) || (!s.unit && !s.kind));
const llmSlots = (n) => modelSlots(n).filter((s) => !embedOnly(s));
const runningSlot = (n) => llmSlots(n).find((s) => s.busy && s.unit);

/* ================================================================ 工作台
   由上到下：要人處理的事 → 還差哪幾步 → 現在在跑的模型 → 這台能跑多大。多台時先看全部機器，再切到單獨一台。 */

const homeAll = () => S.homeAll ?? (S.fleet?.nodes || []).length > 1;

function viewHome() {
  if (homeAll()) return viewOverview();
  const n = curNode(), wrap = el("div", "wrap");
  if (!n) {
    const c = isAdmin() ? card("還沒有機器", "先把一台機器加進來，主控台會讀出它的顯示卡、記憶體與磁碟，算出能跑多大的模型")
      : card("還沒有機器", "你負責的群組裡還沒有機器；要加機器或調整你負責的群組，請找管理員");
    if (isAdmin()) {
      const b = el("button", "btn primary", "加一台機器");
      b.onclick = openAddMachine;
      c.appendChild(b);
    }
    wrap.appendChild(c);
    paintMain(wrap);
    return;
  }
  if (isAdmin()) {
    const rn = el("button", "btn sm", "改名稱");
    rn.onclick = () => renameMachine(n);
    headActs(rn);
  }
  notices().forEach((x) => wrap.appendChild(noticeBox(x)));
  if (n.managed) wrap.appendChild(el("p", "note", MANAGED_NOTE));
  const sig = signalsCard();
  if (sig) wrap.appendChild(sig);
  if (n.online) {
    // 受管的機器：設定步驟是管理者的事，這裡不列
    const launch = n.managed ? null : launchRow("model", "讓這台跑起來"), ew = n.managed ? null : engineWarnBox(n), rs = runningSlot(n);
    if (launch) wrap.appendChild(launch);
    if (ew) wrap.appendChild(ew);
    if (rs) wrap.appendChild(statusBar(n, rs));
    if (isAdmin() && !n.managed) wrap.appendChild(hfSearchRow());
    recInto(wrap, n, (c) => wrap.appendChild(hwCard(n, c.data)));
  }
  paintMain(wrap);
}

// 知道想要哪一顆、推薦清單裡又沒有：直接在工作台搜，結果在「搜尋 Hugging Face」那一頁
function hfSearchRow() {
  const c = el("section", "card"), row = el("div", "search-row");
  const q = textInput("", "找別的模型：輸入關鍵字（例：gemma 4），或貼Hugging Face網址");
  q.setAttribute("aria-label", "搜尋Hugging Face上的模型");
  const go1 = el("button", "btn sm", "搜尋");
  const run = () => { if (!q.value.trim()) { q.focus(); return; } S.hfQ = q.value.trim(); goPage("hf"); };
  go1.onclick = (_e) => run();
  imeGuard(q, run);
  row.append(q, go1);
  c.appendChild(row);
  return c;
}

// 執行中的狀態列：模型、生成速度、記憶體、API 網址（複製）、去對話、停止
function statusBar(n, s) {
  const bar = el("section", "card status-bar");
  const dot = el("span", "run-dot");
  const name = el("div", "sb-name");
  name.append(dot, el("b", null, s.model || s.role));
  name.appendChild(originChips(s));
  name.appendChild(el("span", "small muted", `${s.role}・埠 ${s.port || "—"}`));
  const pool = cpuOnlyPools(n.state.pools) ? null : n.state.pools?.unified || n.state.pools?.vram;
  const ram = n.state.pools?.ram;
  const stats = el("div", "sb-stats");
  const stat = (key, k, v) => { const d = el("div"); d.dataset.k = key; d.append(el("span", "k", k), el("b", "mono", v)); stats.appendChild(d); };
  const last = S.lastTps?.[`${n.id}:${s.id}`];
  const sp = s.measure?.decode_max ?? s.measure?.decode_min;
  if (last) stat("speed", "生成速度・最近一次", tpsText(last));
  else if (sp) stat("speed", "生成速度・實測", tpsText(sp));
  if (pool) stat("pool", n.state.pools.memory_model === "discrete" ? "顯示記憶體" : "記憶體", `${fmt(pool.used_gib, 1)} / ${fmt(pool.total_gib, 0)} GiB`);
  if (ram && n.state.pools.memory_model !== "unified_single") stat("ram", "系統記憶體", `${fmt(ram.used_gib, 1)} / ${fmt(ram.total_gib, 0)} GiB`);
  const url = `http://${hostOf(n)}:${s.port}/v1`;
  const urlBox = el("div", "sb-url");
  urlBox.appendChild(el("code", "mono", url));
  const cp = el("button", "btn sm", "複製");
  cp.onclick = () => copyText(url);
  urlBox.appendChild(cp);
  const acts = el("div", "sb-acts");
  const chat = el("button", "btn sm primary", "去對話");
  chat.onclick = () => go("chat");
  const apiB = el("button", "btn sm", "API 串接");
  apiB.onclick = () => go(`api:${n.id}:${s.id}`);
  const stop = el("button", "btn sm danger", "停止模型");
  stop.onclick = () => doAction(n, s, "stop");
  acts.append(chat, apiB, stop);
  bar.append(name, stats, urlBox, acts);
  const real = actualText(s);
  if (real) bar.appendChild(el("div", "sb-actual small muted", "實際：" + real));
  (s.actual_warn || []).forEach((w) => bar.appendChild(el("p", "sb-note note " + (w.level === "bad" ? "bad" : w.level === "warn" ? "warn" : ""), w.text)));
  const cr = s.crash;
  if (cr && (cr.action === "restart" || cr.action === "safe_restart")) {
    bar.appendChild(el("p", "sb-note note", `${clockOf(cr.at)}模型行程意外退出，已${cr.action === "safe_restart" ? `改用兼容模式第${cr.level}級` : "自動"}重新啟動。`
      + (cr.reason ? `原因：${cr.reason}` : "")));
  }
  return bar;
}

const clockOf = (t) => new Date(t * 1000).toLocaleTimeString(uiLocale(), { hour: "2-digit", minute: "2-digit", hour12: false });
const KV_LABEL = { f16: "F16", q8_0: "Q8", q4_0: "Q4" };
// 沒選過就不帶-fa，由llama.cpp自己決定，所以照實寫「自動」
const faText = (fa) => fa === "on" ? "開" : fa === "off" ? "關" : "自動";

// 執行中卡的「實際」那一行：從引擎記錄讀到的放法，加上現在用的效能選項與兼容等級
function actualText(s) {
  const a = s.actual || {};
  const pf = s.perf || {};
  const parts = [];
  if (a.gpu_layers != null && a.total_layers) parts.push(`顯示卡上${a.gpu_layers}/${a.total_layers}層`);
  if (a.ctx) parts.push(`上下文${a.ctx >= 1024 ? Math.round(a.ctx / 1024) + "K" : a.ctx}`);
  if (a.auto_fit) parts.push("按實際空閒的顯示記憶體自動分配");
  if (s.kind === "llama" && pf.kv) parts.push(`Flash Attention ${faText(pf.fa)}・KV ${KV_LABEL[pf.kv] || pf.kv}`);
  if (pf.spec) parts.push(pf.spec === "mtp" ? "MTP推測解碼" : "n-gram推測解碼");
  if (pf.level) parts.push(`兼容模式第${pf.level}級`);
  return parts.join("・");
}

/* ================================================================ 執行
   選一顆已安裝的模型 → 自動分層規劃（顯示卡／系統記憶體／硬碟）→ 上下文、思考、區網 → 預估速度與載入時間
   → 啟動 → 載入進度 → 執行中狀態列。欄位（role slot）是進階概念：這台還沒有任何語言模型欄位時，
   啟動時自動建一格「主模型」，使用者不必先懂欄位。 */

const ctxLabel = (v) => v >= 1048576 ? "1M" : `${v / 1024}K`;
const RUN_CTX_OPTS = [8192, 16384, 32768, 65536, 131072, 262144, 524288, 1048576];

const rerun = () => { if (S.view === "run") viewRun(); };
// 機器斷線時整頁只剩一句提示：恢復連線要自己畫回來，不能等使用者重新整理
const whenBack = (wrap, draw) => { S.live = () => { if (wrap.isConnected && curNode()?.online) draw(); }; };
async function viewRun() {
  const main = $("#main");
  const v = S.view;
  const n = curNode();
  main.textContent = "";
  const wrap = el("div", "wrap");
  main.appendChild(wrap);
  if (!n || !n.online) {
    wrap.appendChild(el("p", "note warn", !n ? "還沒有機器。" : isAdmin() ? `${n.name} 連不上，換一台或到設定看這台的位址。` : `${n.name} 連不上，換一台，或請管理員確認這台有開、網路通。`));
    whenBack(wrap, viewRun);
    return;
  }
  if (!canOperate()) wrap.appendChild(el("p", "note", "你是檢視帳號：看得到這台在跑什麼、記憶體夠不夠；啟動、停止、換模型要維運或管理員。"));
  const holder = el("div", "stack");
  wrap.appendChild(holder);
  loading(holder);
  let lib;
  try { lib = await api(`/api/node/${n.id}/library`); } catch (ex) { errNote(holder, ex.message); return; }
  if (S.view !== v || !holder.isConnected) return;
  holder.textContent = "";
  S.runLib = lib;
  noteLib(n, lib);
  const fail = S.runFail?.node === n.id ? S.runFail : null;
  if (fail && n.state.engine?.building) fail.installing = true;
  else if (fail?.installing) {
    fail.installing = false;
    api(`/api/node/${n.id}/llama/build/progress`).then((r) => { if (r.job?.state === "done") { fail.ready = true; rerun(); } }).catch(() => {});
  }
  const slots = modelSlots(n);
  const rs = runningSlot(n);
  // 同一個GGUF可以交給llama.cpp或Magnitude跑：只有現在用的那個引擎才算使用中
  const mine = (k) => (m) => m.in_use && (slots.find((s) => s.id === m.in_use)?.kind || k) !== k ? { ...m, in_use: null } : m;
  const more = sideModels(lib);
  const byEng = { llama: (lib.gguf || []).map(mine("llama")), strata: lib.strata || [], basalt: lib.basalt || [], magnitude: more.magnitude.map(mine("magnitude")),
    ...(n.state.engine?.mlx_ok ? { mlx: more.mlx } : {}) };
  if (fail && !S.runPick && (!S.runEng || S.runEng === fail.engine)) [S.runPick, S.runEng] = [fail.model, fail.engine];
  // 先選引擎再選模型：換引擎時接手同一個欄位，原本的引擎會停掉，顯示記憶體不會兩邊都占著
  const engOf = (id) => Object.keys(byEng).find((k) => byEng[k].some((m) => m.id === id));
  const eng0 = (byEng[S.runEng]?.some((m) => m.id === S.runPick) ? S.runEng : engOf(S.runPick)) || S.runEng
    || Object.keys(byEng).find((k) => rs && byEng[k].some((m) => m.in_use === rs.id)) || localStorage.getItem("xc-run-eng:" + n.id);
  const engKind = byEng[eng0] ? eng0 : Object.keys(byEng).find((k) => byEng[k].length) || "llama";
  S.runEng = null;
  const lastKey = `xc-run-last:${n.id}:${engKind}`;
  const fits = (m) => m.in_use || (isSide(m) ? sidePlan(m) : m.plan)?.level !== "no";
  const models = byEng[engKind].filter((m) => S.runAll || m.id === S.runPick || fits(m));
  const hiddenN = byEng[engKind].length - models.length;

  // ---- 上方：選引擎、選模型
  const top = el("section", "card run-top");
  const tabs = el("div", "tabbar run-eng");
  tabs.setAttribute("aria-label", "推理引擎");
  Object.keys(byEng).forEach((k) => {
    const b = el("button", null, `${ENGINE[k].name}（${byEng[k].length}）`);
    b.title = { llama: "一般GGUF模型，任何電腦都能跑", strata: "大型模型在一般電腦上跑，長上下文最省記憶體" }[k] || SIDE[k].use;
    if (k === engKind) b.setAttribute("aria-current", "true");
    b.onclick = () => { localStorage.setItem("xc-run-eng:" + n.id, k); S.runEng = k; viewRun(); };
    tabs.appendChild(b);
  });
  top.appendChild(tabs);
  (lib.problems || []).filter((x) => x.code === "qwen4_table").forEach((x) => top.appendChild(problemNote(n, x, rerun)));
  const th = el("div", "run-top-row");
  th.appendChild(el("span", "small muted", rs ? "執行中" : "準備執行"));
  const sel = el("select", "run-model");
  if (!models.length) {
    const o = el("option", null, "還沒有已安裝的模型");
    o.value = "";
    sel.appendChild(o);
  }
  // in_use只代表欄位設定成這顆，停止後設定還在；服務真的在跑才標「執行中」
  const live = new Map(slots.filter((s) => s.busy).map((s) => [s.id, s.state === "activating" ? "（載入中）" : "（執行中）"]));
  models.forEach((m) => {
    const o = el("option", null, `${m.name}${m.quant ? "・" + m.quant : ""}・${fmt(m.size_gib)} GiB${live.get(m.in_use) || ""}`);
    o.value = m.id;
    sel.appendChild(o);
  });
  const picked = S.runPick;
  const want = picked || models.find((m) => m.in_use)?.id || localStorage.getItem(lastKey) || models[0]?.id || "";
  sel.value = models.some((m) => m.id === want) ? want : (models[0]?.id || "");
  S.runPick = null;
  const manage = el("button", "btn sm", "管理模型");
  manage.onclick = () => { S.libTab = "installed"; go("models"); };
  th.append(sel, el("span", "spacer"), manage);
  // 有好幾格語言模型欄位時才問放哪一格；只有一格或沒有就不打擾
  let slotSel = null;
  if (slots.length > 1) {
    slotSel = selectInput(slots.map((s) => [s.id, `${s.role}${s.tier ? "・" + s.tier : ""}　${s.unit ? (s.model || "") : "空欄位"}`]),
      S.runSlot || rs?.id || slots[0].id);
    slotSel.className = "run-slot";
    th.insertBefore(el("span", "small muted", "放在"), manage);
    th.insertBefore(slotSel, manage);
  }
  top.appendChild(th);
  const lower = el("div", "stack");
  sdGroups(n, sel, top, lower, picked);
  if (hiddenN) {
    const h = el("p", "small muted", `另有${hiddenN}顆這台放不下，沒有列出來。`);
    const sb = el("button", "link-btn", "全部顯示");
    sb.onclick = () => { S.runAll = true; viewRun(); };
    h.append(" ", sb);
    top.appendChild(h);
  }
  holder.append(top, lower);

  const cb = crashBanners([n]);
  if (cb) holder.insertBefore(cb, top);
  const ew = engineWarnBox(n);
  if (ew) top.appendChild(ew);

  // 這台還沒有推理引擎（llama.cpp）：GGUF模型啟動不了，先講清楚、給一鍵安裝與匯入安裝包，不要等按了啟動才出錯
  const eng = n.state.engine || {};
  if (engKind === "llama" && eng.llama_server === false && byEng.llama.length) {
    const e = el("div", "note warn run-noeng");
    e.appendChild(el("b", null, eng.building ? "推理引擎安裝中" : "先安裝推理引擎"));
    e.appendChild(el("p", "small", eng.building ? `${n.name}正在安裝llama.cpp，裝好之後就能啟動GGUF模型。`
      : `${n.name}還沒有llama.cpp，GGUF模型啟動不了。一鍵安裝會依這台的顯示卡挑加速方式；這台不能連外的話，可以在別台下載官方的壓縮檔（.zip）再匯入。`));
    const acts = el("div", "slot-actions");
    const ib = el("button", "btn sm primary", eng.building ? "看安裝進度" : "一鍵安裝");
    ib.onclick = () => openEngineBuild(n.id, "llama", async () => { await refresh(); if (S.view === "run") viewRun(); });
    acts.appendChild(ib);
    if (!eng.building) {
      const zb = el("button", "btn sm", "匯入安裝包（zip）");
      zb.title = "不能連外的機器：在別台下載llama.cpp官方的.zip或.tar.gz，從這裡送上去安裝";
      zb.onclick = () => openEngineBuild(n.id, "llama", async () => { await refresh(); if (S.view === "run") viewRun(); }, { importOpen: true });
      acts.appendChild(zb);
    }
    e.appendChild(acts);
    top.appendChild(e);
  }

  if (engKind in SIDE && !eng[engKind]) {
    const e = el("div", "note warn run-noeng");
    e.append(el("b", null, eng[engKind + "_building"] ? "推理引擎安裝中" : "先安裝推理引擎"),
      el("p", "small", SIDE[engKind].need));
    const b = el("button", "btn sm primary", eng[engKind + "_building"] ? "看安裝進度" : "檢查並安裝");
    b.onclick = () => openSide(n.id, engKind, async () => { await refresh(); if (S.view === "run") { S.runEng = engKind; viewRun(); } });
    e.appendChild(b);
    top.appendChild(e);
  }
  const ENG_NAME = ENGINE[engKind].name;
  if (engKind in SIDE && eng[engKind] && models.length) {
    const line = el("div", "run-top-row");
    const b = el("button", "btn sm", engKind === "magnitude" ? "看哪些模型可以用" : "下載其他模型或更新");
    b.onclick = () => openSide(n.id, engKind, async () => { await refresh(); if (S.view === "run") { S.runEng = engKind; viewRun(); } });
    line.append(el("span", "small muted", `${ENG_NAME} ${eng[engKind]}`), el("span", "spacer"), b);
    top.appendChild(line);
  }

  if (engKind === "strata" && models.length) {
    const tag = slots.find((s) => s.strata_tag)?.strata_tag;
    const line = el("div", "run-top-row");
    const t = el("span", "small muted", tag ? `Strata ${tag}` : "Strata");
    line.append(t, el("span", "spacer"));
    if (isAdmin()) {
      const b = el("button", "btn sm", "安裝其他模型或更新");
      b.onclick = () => openStrataInstall(n.id, async () => { await refresh(); if (S.view === "run") { S.runEng = "strata"; viewRun(); } }, { slot: rs?.id });
      line.appendChild(b);
      api(`/api/node/${n.id}/strata/install`).then((d) => {
        const up = (d.updates || [])[0];
        if (up && t.isConnected) { t.textContent = `Strata ${up.from}，有新版 ${up.to}`; b.textContent = "更新Strata"; b.classList.add("primary"); }
      }).catch(() => {});
    }
    top.appendChild(line);
  }

  if (!models.length && engKind !== "llama") {
    if (engKind === "strata" || eng[engKind]) {
      const e = el("div", "note");
      e.appendChild(document.createTextNode(engKind === "strata" ? "這台還沒有Strata的模型。安裝時選一顆，會一起下載並接上欄位。"
        : engKind === "magnitude" ? "這台還沒有Magnitude能用的GGUF模型，先到「推薦模型」下載一顆。" : `這台還沒有${ENG_NAME}的模型，先下載一顆。`));
      if (isAdmin()) {
        const b = el("button", "btn sm primary", engKind === "strata" ? "安裝 Strata" : engKind === "magnitude" ? "看推薦" : "下載模型");
        const after = async () => { await refresh(); if (S.view === "run") { S.runEng = engKind; viewRun(); } };
        b.onclick = () => {
          if (engKind === "strata") openStrataInstall(n.id, after);
          else if (engKind === "magnitude") { S.libTab = "rec"; go("models"); } else openSide(n.id, engKind, after);
        };
        e.appendChild(b);
      }
      top.appendChild(e);
    }
    if (rs) lower.appendChild(statusBar(n, rs));
    return;
  }
  if (!models.length) {
    const e = el("div", "note");
    e.appendChild(document.createTextNode("這台還沒有模型。先到「模型 › 推薦模型」挑一顆下載，或匯入你已經有的 GGUF。"));
    const b = el("button", "btn sm primary", "看推薦");
    b.onclick = () => { S.libTab = "rec"; go("models"); };
    e.appendChild(b);
    top.appendChild(e);
    if (rs) lower.appendChild(statusBar(n, rs));
    return;
  }

  if (["magnitude", "mlx"].includes(engKind) && !eng[engKind]) {
    if (rs) holder.appendChild(statusBar(n, rs));
    return;
  }

  const grid = el("div", "grid pair run-grid");
  const left = card("自動分層規劃", "模型先放進最快的那一層，放不下的依序往下放");
  const right = card("執行設定");
  grid.append(left, right);
  // 載入進度放在最上面：按下啟動後眼睛不用往下找
  const prog = el("div");
  const statusHolder = el("div");
  lower.append(prog, grid, statusHolder);
  if (rs) statusHolder.appendChild(statusBar(n, rs));
  if (rs) lower.appendChild(runLogBox(n, rs));
  if (rs) liveLoop(n.id, statusHolder, (lv) => statusLive(statusHolder, n, rs, lv));

  // thinking／lan 先顯示欄位現在的設定；使用者沒動過就不送，代理沿用原本的（不會悄悄改成 0.0.0.0）
  // 應用程式的視窗（一般人單機用）：新模型預設只給這台自己用、不先思考，跟代理的桌面版預設一致
  const kept = S.runKeep?.node === n.id && S.runKeep.model === sel.value ? S.runKeep.st : null;
  S.runKeep = null;
  const st = fail ? { ...fail.st, argsBox: null, base: null } : kept ? Object.assign(kept, { base: null, plans: {} })
    : { ctx: null, thinking: S.appWindow ? "off" : "auto", lan: !S.appWindow, disk: false, base: null, touched: {}, plans: {} };
  let infoFor = null;
  const draw = () => {
    const m = models.find((x) => x.id === sel.value);
    if (st.perfFor !== m.id) {
      st.perfFor = m.id;
      st.fa = m.perf?.fa || "auto";
      st.kv = m.perf?.kv || "f16";
      st.spec = (m.spec_modes || []).includes(m.perf?.spec) ? m.perf.spec : "off";
      st.par = m.perf?.parallel || 1;
      st.mmap = !!m.perf?.mmap;
      st.vision = m.engine === "strata" ? m.vision : m.perf?.vision !== false;
      st.touched.perf = false;
      if (isSide(m)) {
        const on = slots.find((s) => s.id === m.in_use)?.config || {};
        st.kv = kvKeys(m).includes(on.kv) ? on.kv : kvKeys(m)[0];
        st.vision = m.in_use ? !!on.vision : m.vision;
        if (m.in_use && !st.touched.thinking) st.thinking = on.thinking || "auto";
        if (m.in_use && !st.touched.lan) st.lan = on.lan !== false;
      }
    }
    const slotId = slotSel?.value || rs?.id || slots[0]?.id || null;
    const slot = slots.find((s) => s.id === slotId);
    const p = planAt(m, st);
    const running = !!(m.in_use && slot && m.in_use === slot.id && slot.busy);
    st.replan = () => { const pp = planAt(m, st); drawPlan(left, n, m, pp); return pp; };
    // 看圖、MTP草稿檔與同時請求數會改變占用：重算一份，回來之前先顯示上次的
    st.loadPlan = async () => {
      const key = optKey(m, st);
      if (m.engine !== "llama" || key === savedKey(m) || st.plans[key]) return;
      const q = new URLSearchParams({ model: m.id, spec: st.spec, vision: String(st.vision), parallel: String(st.par) });
      try { st.plans[key] = (await api(`/api/node/${n.id}/llama/plan?${q}`)).plan_kv; } catch (_) { return; }   // 算不出來不擋，啟動前代理會再試算
      if (right.isConnected && sel.value === m.id && optKey(m, st) === key) st.redraw();
    };
    st.loadPlan();
    drawPlan(left, n, m, p);
    drawSettings(right, n, m, p, slot, running, st, prog, statusHolder);
    if (slot?.unit && slot.id !== infoFor) {
      infoFor = slot.id;
      api(`/api/node/${n.id}/apiinfo/${slot.id}`).then((info) => {
        const run = info.run || (slot.kind === "strata" ? { lan: info.bind !== "127.0.0.1" } : null);
        if (!run || slot.id !== infoFor) return;
        st.base = { thinking: run.thinking || "auto", lan: run.lan !== false };
        if (!st.touched.thinking) st.thinking = st.base.thinking;
        if (!st.touched.lan) st.lan = st.base.lan;
        // 這支要 3～6 秒才回來，這段時間使用者可能已經換選別顆：照「現在選的」重算是不是在跑，
        // 不能沿用開頁時那顆的 running（不然選了沒在跑的模型，按鈕會寫成「套用設定並重新載入」）
        const cur = models.find((x) => x.id === sel.value);
        const curRunning = !!(cur.in_use && slot && cur.in_use === slot.id && slot.busy);
        if (right.isConnected) drawSettings(right, n, cur, planAt(cur, st), slot, curRunning, st, prog, statusHolder);
      }).catch(() => {});
    }
  };
  // 自動更新：平常只換狀態列的數字；欄位狀態真的變了（別處啟動、停止、當掉）才整頁重畫一次，選好的模型與改到一半的設定保留
  const sigOf = (nn) => JSON.stringify([!!nn.state?.engine?.building, modelSlots(nn).map((s) => [s.id, s.unit, s.model, s.busy])]);
  const sig = sigOf(n);
  S.live = () => {
    const n2 = curNode();
    if (!n2 || n2.id !== n.id || !holder.isConnected || S.view !== v) return;
    if (!n2.online || sigOf(n2) !== sig) {
      [S.runPick, S.runEng] = [sel.value, engKind];
      S.runKeep = Object.values(st.touched).some(Boolean) || st.argsBox?.d.open ? { node: n.id, model: sel.value, st } : null;
      viewRun();
      return;
    }
    const rs2 = runningSlot(n2);
    if (!rs2) return;
    const b = statusBar(n2, rs2);
    statusHolder.replaceChildren(b);
  };
  sel.onchange = (_e) => {
    if (showSd(sel, top, lower)) return;
    localStorage.setItem(lastKey, sel.value); st.ctx = null; st.touched.ctx = false; st.disk = false; draw();
  };
  if (slotSel) slotSel.onchange = (e) => { S.runSlot = e.target.value; st.base = null; st.touched = {}; st.thinking = S.appWindow ? "off" : "auto"; st.lan = !S.appWindow; draw(); };
  draw();
  if (fail) {
    const m = models.find((x) => x.id === fail.model && x.engine === fail.engine);
    prog.appendChild(failPanel(n, fail, m && ((btn, err) => startModel(n, m, slots.find((s) => s.id === fail.slot) || null, st, btn, err, prog, statusHolder))));
  }
}

// 畫圖與影片模型也列在同一個選單裡，分組放：這兩種用到才載入，不必先啟動，選了就帶去產生的頁
async function sdGroups(n, sel, top, lower, picked) {
  let rec;
  try { rec = await getSdRec(n.id); } catch (_) { return; }              // 讀不到就只列語言模型
  if (!sel.isConnected) return;
  const words = el("optgroup");
  words.label = "語言模型";
  const cur = sel.value;
  words.append(...sel.children);
  sel.appendChild(words);
  sel.value = cur;
  [["image", "畫圖模型"], ["video", "影片模型"]].forEach(([kind, label]) => {
    const rows = (rec.models || []).filter((m) => m.ready && m.kind === kind);
    if (!rows.length) return;
    const g = el("optgroup");
    g.label = label;
    rows.forEach((m) => {
      const o = el("option", null, `${m.title}・${fmt(m.size_gib)} GiB`);
      o.value = `sd:${m.id}`;
      o.dataset.sd = kind;
      g.appendChild(o);
    });
    sel.appendChild(g);
  });
  if (!sel.onchange) sel.onchange = (_e) => showSd(sel, top, lower);
  if (picked && [...sel.options].some((o) => o.dataset.sd && o.value === picked)) { sel.value = picked; showSd(sel, top, lower); }
}
function showSd(sel, top, lower) {
  top.querySelector(".run-sd")?.remove();
  const kind = sel.selectedOptions[0]?.dataset.sd;
  lower.hidden = !!kind;
  if (!kind) return false;
  const box = el("div", "note run-sd");
  box.appendChild(el("p", null, kind === "video" ? "影片模型不用先啟動：到影片頁按「產生」時才載入，做完就放掉記憶體。"
    : "畫圖模型不用先啟動：到畫圖頁按「產生」時才載入，做完就放掉記憶體。"));
  const b = el("button", "btn sm primary", kind === "video" ? "用這顆做影片" : "用這顆畫圖");
  b.onclick = () => { S.sdModel = sel.value.slice(3); go(kind); };
  box.appendChild(b);
  top.appendChild(box);
  return true;
}

// 影響記憶體占用的啟動選項；跟這顆上次存的一樣，就直接用模型頁一起算好的那一份
const optKey = (m, st) => `${m.id}|${st.spec === "mtp"}|${st.vision !== false}|${st.par || 1}`;
const savedKey = (m) => optKey(m, { spec: m.perf?.spec, vision: m.perf?.vision, par: m.perf?.parallel });

// 換上下文長度或KV精度：用一起算好的那一份（等級、分層、KV）；實測速度跟上下文長短關係不大，照舊用實測
function planAt(m, st) {
  const ctx = st.ctx, key = kvKeyOf(m, st);
  if (isSide(m)) return sidePlan(m, ctx, key);
  const pk = (st.plans[optKey(m, st)] || m.plan_kv)?.[key];
  const base = (pk ? pk.plan : m.plan) || null;
  const alt = ctx && (pk ? pk.by_ctx : m.plan_by_ctx)?.[ctx];
  if (!base || !alt) return base;
  return { ...base, ...alt, tok_s: base.measured ? base.tok_s : alt.tok_s };
}

// 實際用的KV精度與Flash Attention：兼容模式第1級起KV不量化、第2級起關Flash Attention（跟代理effective_perf一致）
const effKv = (m, st) => (m.safe_level || 0) >= 1 ? "f16" : st.kv || "f16";
const effFa = (m, st) => (m.safe_level || 0) >= 2 ? "off" : st.fa;
const kvKeyOf = (m, st) => { if (isSide(m)) return st.kv; const kv = effKv(m, st); return kv === "f16" ? "f16" : effFa(m, st) === "off" ? `${kv}/k` : kv; };
const KV_FACTOR = { f16: 1, q8_0: 34 / 64, q4_0: 18 / 64 };
const kvFactorOf = (m, st) => { const f = KV_FACTOR[effKv(m, st)] || 1; return (f + (effFa(m, st) === "off" ? 1 : f)) / 2; };

// 執行中的狀態列每2秒換數字：只改文字，不重畫整列
function statusLive(holder, n, s, lv) {
  const set = (key, text) => { const b = holder.querySelector(`[data-k="${key}"] b`); if (b && b.textContent !== text) b.textContent = text; };
  const mm = n.state.pools?.memory_model;
  const gpus = lv.gpus || [];
  if (mm === "discrete" && gpus.length) {
    set("pool", `${fmt(gpus.reduce((a, g) => a + (g.used_gib || 0), 0), 1)} / ${fmt(gpus.reduce((a, g) => a + (g.total_gib || 0), 0), 0)} GiB`);
  } else if (mm === "unified_single" && lv.ram) {
    set("pool", `${fmt(lv.ram.used_gib, 1)} / ${fmt(lv.ram.total_gib, 0)} GiB`);
  }
  if (lv.ram && mm !== "unified_single") set("ram", `${fmt(lv.ram.used_gib, 1)} / ${fmt(lv.ram.total_gib, 0)} GiB`);
  const last = S.lastTps?.[`${n.id}:${s.id}`];
  if (last) {
    const d = holder.querySelector('[data-k="speed"]');
    if (d) { d.querySelector(".k").textContent = "生成速度・最近一次"; set("speed", tpsText(last)); }
  }
}

function drawPlan(c, n, m, p) {
  c.querySelectorAll(":scope > :not(.card-head)").forEach((x) => x.remove());
  const pools = n.state.pools || {};
  const mm = pools.memory_model;
  const sp = p?.split || {};
  const rows = el("div", "plan-rows");
  const row = (kind, label, cap, used, note) => {
    const r = el("div", "plan-row " + kind);
    const h = el("div", "plan-row-head");
    h.append(el("b", null, label), el("span", "mono small", cap != null ? `${fmt(used || 0)} GiB / ${fmt(cap, 0)} GiB` : `${fmt(used || 0)} GiB`));
    const bar = el("div", "plan-bar");
    const fill = el("i");
    fill.style.width = cap ? `${Math.min(100, ((used || 0) / cap) * 100)}%` : (used ? "100%" : "0");
    bar.appendChild(fill);
    r.append(h, bar, el("div", "small muted", note));
    rows.appendChild(r);
  };
  const g = pools.unified || pools.vram;
  const gpuName = mm === "unified_single" ? "統一記憶體" : mm === "unified_split" ? "GPU 那一塊" : (n.state.chip?.gpu ? `顯示卡・${n.state.chip.gpu}` : "顯示卡");
  const onCpu = cpuOnlyPools(pools);
  if (!onCpu && (g || (pools.gpus || []).length)) {
    const kept = p?.cpu_moe && m.layers ? Math.max(0, m.layers - p.cpu_moe) : null;
    row("gpu", gpuName, g?.total_gib, sp.gpu, !sp.gpu ? "沒有放進這一層"
      : kept != null ? `注意力與共用權重${kept ? `、${kept}層專家` : ""}放這裡，最快`
      : mm === "discrete" ? "模型層放顯示卡，最快" : "模型放在這一塊，最快");
  }
  if (mm !== "unified_single") {
    const kind = n.state.mem_kind ? `・${n.state.mem_kind}` : "";
    row("ram", (mm === "unified_split" ? "系統那一塊" : "系統記憶體") + kind, pools.ram?.total_gib, sp.ram,
      mm === "unified_split" ? (sp.ram ? "放不下 GPU 那塊的權重以頁快取暫存在這裡，這部分隨時可以丟；KV 與引擎本身丟不掉，已算進准入，跑的時候有看門狗盯著" : "平常只給引擎用，模型不放這裡")
        : isSide(m) && sp.ram ? (p?.spill ? "放不下顯示卡的專家與引擎本身放這裡" : "只有引擎本身用到一點")
        : sp.ram ? (onCpu ? "模型放在這裡，用CPU執行" : p?.cpu_moe ? `剩下的${p.cpu_moe}層專家放這裡，比較慢` : "放不下顯示卡的專家層放這裡，比較慢")
        : `剩下的保留給系統（至少留 ${fmt(pools.floors?.ram, 0)} GiB）`);
  }
  row("disk", "硬碟・按需讀取", null, sp.disk,
    sp.disk ? "記憶體放不下的部分從硬碟映射，用到才讀；速度取決於硬碟，通常不到 1 tok/s" : "不需要");
  c.appendChild(rows);
  if (!p) {
    c.appendChild(el("p", "note", "還算不出這顆的分層（讀不到模型結構或這台的記憶體），載入前仍會做記憶體試算。"));
    return;
  }
  if (isSide(m)) {
    c.appendChild(el("p", "note" + (p.level === "no" ? " bad" : ""), p.level === "no" ? p.place
      : p.spill ? `顯示卡放不下全部，約${fmt(p.spill, 0)} GiB比較少用到的部分改放系統記憶體，會慢一點。` : "全部放進最快的一層。"));
    return;
  }
  const msg = { smooth: `全部放進最快的一層，預估約 ${fmt(p.tok_s, 0)} tok/s，很順。`,
    ok: p.cpu_moe ? `${p.cpu_moe} 層專家放系統記憶體，能跑但比較慢${p.tok_s != null ? `（約 ${fmt(p.tok_s, 0)} tok/s）` : ""}。`
      : p.tok_s == null ? "放得下。這台的記憶體頻寬還沒填，算不出速度；到「這台的設定」填了就會標出來。" : `放得下，但速度偏慢（約 ${fmt(p.tok_s, 0)} tok/s）。`,
    disk: p.tiered ? `MoE 模型依張量分層：注意力與共用權重${sp.gpu ? "放顯示卡" : "常駐記憶體"}，${p.cpu_moe} 層專家留在記憶體映射，`
        + (sp.disk ? `其中約 ${fmt(sp.disk, 0)} GiB 用到才從 SSD 讀` : "全部在記憶體裡") + `；每個字只讀被選中的少數專家，所以比整層搬出去快${p.tok_s != null ? `（約 ${p.tok_s < 1 ? "不到 1" : fmt(p.tok_s, 0)} tok/s）` : ""}。`
      : sp.disk ? `這台的記憶體放不下這顆，約 ${fmt(sp.disk, 0)} GiB 要從硬碟按需讀取；能跑，但很慢${p.tok_s != null ? `（約 ${p.tok_s < 1 ? "不到 1" : fmt(p.tok_s, 0)} tok/s）` : ""}，適合測試。`
      : "顯示卡放不下，部分層改放系統記憶體、權重用記憶體映射載入；能跑但比較慢。",
    no: p.place || "這台放不下這顆。" }[p.level] || "";
  c.appendChild(el("p", "note" + (p.level === "disk" ? " warn" : p.level === "no" ? " bad" : ""), msg));
  // 放硬碟那一層的速度看碟：機械硬碟比 SSD 慢十倍，提醒把存放區換到 SSD
  if (sp.disk && p.hdd === true) {
    c.appendChild(el("p", "note bad", "這顆的存放區在機械硬碟上，從硬碟按需讀取會比 SSD 慢約十倍。建議到「模型 › 存放區」把存放區改到 SSD 再執行。"));
  } else if (sp.disk && p.hdd === false) {
    c.appendChild(el("p", "small muted", "存放區在 SSD 上，放硬碟的那部分從 SSD 讀。"));
  }
}

function drawSettings(c, n, m, p, slot, running, st, prog, statusHolder) {
  // 規劃為了放得下把上下文縮短了（小機器）：沒自己選過就照那個長度啟動，不要又用模型預設的 32K
  if (st.ctx == null && !st.touched.ctx && p?.ctx_reduced && p.ctx) st.ctx = p.ctx;
  c.querySelectorAll(":scope > :not(.card-head)").forEach((x) => x.remove());
  const isLlama = m.engine === "llama", side = isSide(m), isStrata = m.engine === "strata";
  // 上下文：自動＝模型預設；每個選項標KV要多少（跟換模型視窗同一條公式，乘上KV精度）
  const par = st.par || 1;
  const kvAt = (ctx) => ((m.kv_full_bpt || 0) * ctx + (m.kv_swa_bpt || 0) * Math.min(ctx, m.swa_window || ctx)) * par / 1073741824 * kvFactorOf(m, st);
  const redraw = st.redraw = () => { st.loadPlan(); drawSettings(c, n, m, st.replan(), slot, running, st, prog, statusHolder); };
  if (isLlama) {
    c.appendChild(el("h4", "pick-h", `上下文長度・目前 ${st.ctx ? ctxLabel(st.ctx) : "自動"}`));
    const bar = el("div", "tabbar run-ctx");
    const opts = [null, ...RUN_CTX_OPTS.filter((x) => !m.ctx_train || x <= m.ctx_train)];
    opts.forEach((ctx) => {
      const b = el("button", null, ctx ? ctxLabel(ctx) : "自動");
      b.title = ctx ? `KV 約 ${fmt(kvAt(ctx))} GiB` : "用模型的預設";
      if (ctx === st.ctx) b.setAttribute("aria-current", "true");
      b.onclick = () => {
        st.ctx = ctx;
        st.touched.ctx = true;
        redraw();
      };
      bar.appendChild(b);
    });
    c.appendChild(bar);
    const eff = st.ctx || m.ctx_default || Math.min(m.ctx_train || 8192, 32768);
    c.appendChild(el("p", "small muted", `越長能讀越長的文件，但佔記憶體；${int(eff)} 個 token 時 KV 約 ${fmt(kvAt(eff))} GiB。`
      + `「自動」用模型預設${m.ctx_train ? `，這顆最長 ${int(m.ctx_train)}` : ""}。`));
  }
  const toggle = (label, sub, on, set, disabled, parent = c) => {
    const r = el("label", "switch-row");
    const t = el("div");
    t.append(el("b", null, label), el("div", "small muted", sub));
    const cb = el("input");
    cb.type = "checkbox";
    cb.className = "switch";
    cb.checked = on;
    cb.disabled = !!disabled;
    cb.onchange = (e) => set(e.target.checked, e.target);
    r.append(t, cb);
    parent.appendChild(r);
    return cb;
  };
  if (side) {
    const pick = (label, opts, cur, set) => {
      c.appendChild(el("h4", "pick-h", label));
      const bar = el("div", "tabbar run-ctx");
      opts.forEach(([v, text, off]) => {
        const b = el("button", null, text);
        b.disabled = !!off;
        if (v === cur) b.setAttribute("aria-current", "true");
        b.onclick = () => { set(v); redraw(); };
        bar.appendChild(b);
      });
      c.appendChild(bar);
    };
    const rows = (m.plans || {})[st.kv] || [];
    pick(`上下文長度・目前 ${st.ctx ? `${st.ctx / 1024}K` : "自動"}`, [[null, "自動"], ...rows.map((x) => [x.ctx, ctxLabel(x.ctx), !x.ok])], st.ctx,
      (v) => { st.ctx = v; st.touched.ctx = true; });
    if (kvKeys(m).length > 1) pick("KV快取精度", kvKeys(m).map((k) => [k, k.toUpperCase()]), st.kv, (v) => { st.kv = v; st.touched.side = true; });
    c.appendChild(el("p", "small muted", kvKeys(m).length > 1 ? "越長能讀越長的文件，但佔記憶體；按不下去的長度是這台放不下的。精度越低越省記憶體，建議用第一個。"
      : "越長能讀越長的文件，但佔記憶體；按不下去的長度是這台放不下的。"));
    if (m.engine === "magnitude" && m.load_sec == null) c.appendChild(el("p", "note warn", SIDE.magnitude.trial));
    if (m.engine === "basalt" && m.vision) toggle("看圖", "要多用約2 GiB顯示記憶體；不用看圖時關掉，可以開更長的上下文", st.vision, (v) => { st.vision = v; st.touched.side = true; });
  }
  if (isStrata) {
    c.appendChild(el("h4", "pick-h", `上下文長度・目前 ${st.ctx ? ctxLabel(st.ctx) : "跟現在一樣"}`));
    const bar = el("div", "tabbar run-ctx");
    [null, 32768, 65536, 131072, 262144, 524288, 1048576].forEach((v) => {
      const b = el("button", null, v ? ctxLabel(v) : "不變");
      if (v === st.ctx) b.setAttribute("aria-current", "true");
      b.onclick = () => { st.ctx = v; st.touched.ctx = true; redraw(); };
      bar.appendChild(b);
    });
    c.append(bar, el("p", "small muted", "越長能讀越長的文件，但佔記憶體；啟動前會先試算，放不下會擋下來。"));
  }
  if ((isLlama && m.mmproj_gib) || (isStrata && m.can_see)) {
    toggle("看圖", (isLlama ? `看圖元件要多用約${fmt(m.mmproj_gib)} GiB` : "看圖元件會多占記憶體") + "；不用看圖時關掉，可以開更長的上下文", st.vision,
      (v) => { st.vision = v; st.touched.vision = true; redraw(); }, isLlama && (m.safe_level || 0) >= 4);
  }
  if (isLlama || side) {
    if (!m.embedding) toggle("思考模式", "先想再答，難題答得比較好但比較慢（只對會思考的模型有用）", st.thinking === "on",
      (v) => { st.thinking = v ? "on" : (st.base && st.base.thinking !== "on" ? st.base.thinking : "auto"); st.touched.thinking = true; });
  }
  if (isLlama || side || isStrata) {
    toggle("區網存取", "讓區網裡的其他電腦（IDE、手機）連得到這個模型，新開放時會自動配一把金鑰；關掉只有這台自己連得到", st.lan,
      (v) => { st.lan = v; st.touched.lan = true; });
    if (isLlama) c.appendChild(perfBox(n, m, st, running, toggle, redraw));
  }

  const est = el("div", "tiles light run-est");
  est.append(
    tileOf(p?.measured ? "實測速度" : "預估速度", p?.tok_s != null ? (p.tok_s < 1 ? "不到 1 tok/s" : `${p.measured ? "" : "約 "}${fmt(p.tok_s, 0)} tok/s`) : "未知",
      p?.measured ? "這顆在這台實際對話量到的" : p?.fit ? `依這台實測擬合：頻寬效率 ${Math.round(p.fit.eff * 100)}%、每層 ${p.fit.layer_ms} 毫秒`
        : p?.calibrated ? `依記憶體頻寬估、乘上這台實測的校正（×${p.calibrated}）`
        : p?.tok_s != null ? "依記憶體頻寬估算；對話過一次就會改成實測" : side ? "對話過一次就會顯示實測速度" : "到這台的設定填記憶體頻寬"),
    tileOf("第一次載入", p?.load_sec != null ? `${fmt(p.load_sec, 0)}秒` : p?.load_est_sec != null ? `約${fmtDur(p.load_est_sec)}` : "—",
      p?.load_sec != null ? "上次實際載入" : "依磁碟速度估"));
  c.appendChild(est);

  // 要用硬碟：自動往後排（顯示卡→系統記憶體→硬碟），不必另外勾選；分層與速度上面已經寫清楚。
  // 每一種機器都可以，包括 BIOS 切兩塊的 AI 395（系統那塊只當頁快取，跑的時候有看門狗）
  const diskNeed = p?.level === "disk";
  const diskBlocked = diskNeed && p.disk_allowed === false;
  st.disk = diskNeed && !diskBlocked;
  const err = el("div");
  if (diskNeed && n.state.pools?.memory_model === "unified_split") {
    c.appendChild(el("p", "note", "這台的記憶體是 BIOS 切成兩塊的（例 AI 395）：放不下的部分會經過系統那一小塊從 SSD 讀。"
      + "那是作業系統隨時可以丟掉的頁快取，不會佔死；萬一系統那塊快被吃光，看門狗會自動停掉這個模型，不讓整台卡死。"));
  }
  const btn = el("button", "btn primary run-go", (running ? "套用設定並重新載入" : "啟動模型") + (st.disk && p.split?.disk ? "（會用到硬碟，很慢）" : ""));
  // 等級是照預設上下文算的；調短了就可能放得下，交給代理用這個長度重做一次記憶體試算
  const shorter = !!(st.ctx && p?.ctx && st.ctx < p.ctx);
  btn.disabled = (p?.level === "no" && !shorter) || (diskBlocked && !shorter);
  // 上次是看門狗停掉的：講清楚原因，不要讓人以為模型自己壞了
  if (diskNeed && m.disk_unsafe_args?.length) {
    c.appendChild(el("p", "note warn", `用硬碟執行時不會套用這幾個自訂引數：${m.disk_unsafe_args.join("、")}（它們會關掉檔案映射或鎖住記憶體，權重會變成丟不掉的記憶體）。`));
  }
  const wd = slot?.watchdog;
  if (wd && !running) {
    c.appendChild(el("p", "note warn", wd.message));
    if (wd.resume && canOperate()) {
      const keepB = el("button", "btn", "不要自動開回來");
      keepB.onclick = () => doAction(n, slot, "stop");
      c.appendChild(keepB);
    }
  }
  if (running && slot?.gen?.ok === false) c.appendChild(el("p", "note bad", genBrokenText(slot.gen)));
  btn.title = p?.level === "no" && !shorter ? "這台放不下這顆；可以先把上下文調短" : "";
  if (shorter && (p?.level === "no" || diskNeed)) {
    c.appendChild(el("p", "note", `上面的規劃是照 ${int(p.ctx)} 個 token 算的。調到${ctxLabel(st.ctx)}可能就放得下，按啟動會先用這個長度做一次記憶體試算，放不下會擋下來告訴你。`));
  }
  if (isLlama) c.appendChild(launchArgsBox(n, m, slot, running, st));
  c.append(btn, err);
  if (running && slot) {
    const stopB = el("button", "btn danger run-go", "停止模型");
    stopB.onclick = () => doAction(n, slot, "stop");
    c.appendChild(stopB);
  }
  btn.onclick = () => startModel(n, m, slot, st, btn, err, prog, statusHolder);
}

// 效能與穩定：Flash Attention、KV快取精度、推測解碼（跟著這顆模型存，按啟動或重新載入時生效），
// 崩潰自動重啟（整台一個開關，馬上生效），以及這顆記住的兼容模式等級
const SPEC_LABEL = { off: "關", mtp: "MTP", ngram: "n-gram" };
const PARALLEL_OPTS = [1, 2, 4, 8, 16];
function perfBox(n, m, st, running, toggle, redraw) {
  const d = el("details", "run-perf");
  d.setAttribute("name", "run-more");          // 跟「高階：啟動引數」一次只展開一區，兩區都開頁面會超過兩屏
  d.open = !!st.perfOpen && !st.argsBox?.d.open;
  d.addEventListener("toggle", () => { st.perfOpen = d.open; });
  const lv = m.safe_level || 0;
  const sumText = [`Flash Attention ${faText(effFa(m, st))}`, `KV ${KV_LABEL[effKv(m, st)]}`,
    (m.spec_modes || []).length ? `推測解碼${SPEC_LABEL[st.spec] || "關"}` : null, st.par > 1 ? `同時${st.par}個請求` : null, st.mmap ? "檔案映射開" : null,
    `崩潰自動重啟${n.state.engine?.auto_restart === false ? "關" : "開"}`, lv ? `兼容模式第${lv}級` : null].filter(Boolean).join("・");
  const sm = el("summary");
  sm.append(el("b", null, "效能與穩定"), el("span", "small muted run-perf-sum", sumText));
  d.appendChild(sm);
  const body = el("div", "run-perf-body");
  d.appendChild(body);
  const touch = () => { st.touched.perf = true; redraw(); };
  toggle("Flash Attention", "更快、更省顯示記憶體，建議一直開著；顯示卡算錯時可以先關掉試試", st.fa !== "off",
    (v) => { st.fa = v ? "on" : "off"; touch(); }, lv >= 2, body);
  body.appendChild(el("h4", "pick-h", "KV快取精度"));
  const kvBar = el("div", "tabbar run-kv");
  kvBar.setAttribute("role", "radiogroup");
  kvBar.setAttribute("aria-label", "KV快取精度");
  [["f16", "F16・最準"], ["q8_0", "Q8・省一半"], ["q4_0", "Q4・最省"]].forEach(([k, label]) => {
    const b = el("button", null, label);
    b.setAttribute("role", "radio");
    b.setAttribute("aria-checked", String(st.kv === k));
    if (st.kv === k) b.setAttribute("aria-current", "true");
    b.disabled = lv >= 1;
    b.onclick = () => { st.kv = k; touch(); };
    kvBar.appendChild(b);
  });
  body.appendChild(kvBar);
  body.appendChild(el("p", "small muted", "對話越長，KV快取越大。Q8約省一半、回答品質幾乎不變；Q4最省、能開更長的上下文，品質略降；F16最準但最佔記憶體。"
    + "上面的分層規劃與記憶體試算都照這裡選的精度算。" + (effFa(m, st) === "off" && st.kv !== "f16" ? "Flash Attention關掉時只能量化K，省得比較少。" : "")));
  const modes = m.spec_modes || [];
  if (modes.length) {
    body.appendChild(el("h4", "pick-h", "推測解碼加速"));
    const sb = el("div", "tabbar run-spec");
    sb.setAttribute("role", "radiogroup");
    sb.setAttribute("aria-label", "推測解碼加速");
    ["off", ...modes].forEach((k) => {
      const b = el("button", null, SPEC_LABEL[k]);
      b.setAttribute("role", "radio");
      b.setAttribute("aria-checked", String(st.spec === k));
      if (st.spec === k) b.setAttribute("aria-current", "true");
      b.disabled = lv >= 1;
      b.onclick = () => { st.spec = k; touch(); };
      sb.appendChild(b);
    });
    body.appendChild(sb);
    const sp = m.speed_by_spec || {};
    const got = ["off", "mtp", "ngram"].filter((k) => sp[k]).map((k) => `${SPEC_LABEL[k]} ${tpsText(sp[k])}`);
    body.appendChild(el("p", "small muted", "先猜後面幾個字再一次檢查，回答內容不變。會不會變快要看模型與用途，預設關閉；開了起不來會自動關掉。"
      + (got.length ? `這台實測：${got.join("、")}。` : "這台還沒有實測速度，開著對話幾次就會顯示在這裡。")));
  }
  if (m.mtp_missing && isAdmin()) {
    const row = el("div", "slot-actions");
    const b = el("button", "btn sm", "下載MTP草稿檔");
    b.onclick = async () => {
      b.disabled = true;
      try {
        const r = await api(`/api/node/${n.id}/library/mmproj`, { method: "POST", body: { model: m.id, kind: "mtp" } });
        toast(`開始下載${r.file}，下載完就能選MTP`, "ok");
      } catch (ex) { toast(ex.message, "bad"); b.disabled = false; }
    };
    row.append(el("span", "small muted", "這顆支援MTP加速，要的草稿檔放在另一個檔，還沒下載。"), b);
    body.appendChild(row);
  }
  body.appendChild(el("h4", "pick-h", "同時處理幾個請求"));
  const pb = el("div", "tabbar run-par");
  pb.setAttribute("role", "radiogroup");
  pb.setAttribute("aria-label", "同時處理幾個請求");
  [...new Set([...PARALLEL_OPTS, st.par])].sort((a, b) => a - b).forEach((k) => {
    const b = el("button", null, String(k));
    b.setAttribute("role", "radio");
    b.setAttribute("aria-checked", String(st.par === k));
    if (st.par === k) b.setAttribute("aria-current", "true");
    b.onclick = () => { st.par = k; touch(); };
    pb.appendChild(b);
  });
  body.append(pb, el("p", "small muted", "自己一個人用選1。好幾個人或好幾支程式會同時問的話再調高；每個請求都有自己完整的上下文，占用的記憶體跟著變成幾倍。"));
  toggle("檔案映射", "關著時整顆讀進記憶體，回答速度穩定，建議關著。打開後啟動比較快，記憶體吃緊時作業系統會把暫時用不到的部分丟掉、要用再讀",
    st.mmap, (v) => { st.mmap = v; touch(); }, false, body);
  if (canOperate()) {
    toggle("崩潰自動重啟", "模型行程意外退出時自動重新啟動並通知你（10分鐘內最多3次）；顯示卡計算出錯會一級一級改用比較保守的兼容模式",
      n.state.engine?.auto_restart !== false, async (v, cb) => {
        try {
          await api(`/api/node/${n.id}/llama/prefs`, { method: "POST", body: { auto_restart: v } });
          if (n.state.engine) n.state.engine.auto_restart = v;
          toast(v ? "已開啟崩潰自動重啟" : "已關閉崩潰自動重啟：模型退出後會停著，對話頁會告訴你", "ok");
        } catch (ex) { cb.checked = !v; toast(ex.message, "bad"); }
      }, false, body);
  }
  if (lv) {
    const w = el("div", "note warn");
    const levels = S.runLib?.safe_levels || {};
    const steps = Object.keys(levels).filter((k) => Number(k) <= lv).map((k) => levels[k]).join("；");
    w.appendChild(el("p", null, `這顆記住用兼容模式第${lv}級：${steps}。之前顯示卡計算出錯，退到這一級才跑得動，所以上面幾個加速選項暫時不能改。`));
    if (canOperate()) {
      const b = el("button", "btn sm", "恢復一般模式");
      b.onclick = async () => {
        try { await api(`/api/node/${n.id}/llama/safe/reset`, { method: "POST", body: { model: m.id } }); } catch (ex) { toast(ex.message, "bad"); return; }
        m.safe_level = 0;
        toast(running ? "已恢復；按「套用設定並重新載入」才會用一般模式" : "已恢復；下次啟動用一般模式", "ok");
        redraw();
      };
      w.appendChild(b);
    }
    body.appendChild(w);
  }
  if (canOperate()) {
    const row = el("div", "slot-actions");
    const one = el("button", "btn sm", "這顆恢復預設");
    one.title = "效能選項、自訂引數與兼容模式都清掉，下次啟動用預設的";
    one.onclick = async () => {
      if (await resetParams(n, { model: m.id }, `${m.name}已恢復預設參數，下次啟動生效`)) { S.runPick = m.id; rerun(); }
    };
    const every = el("button", "btn sm", "全部模型都恢復預設");
    every.onclick = () => resetAllParams(n);
    row.append(el("span", "spacer"), one, every);
    body.appendChild(row);
  }
  if (running && st.touched.perf) body.appendChild(el("p", "note", "效能選項改了，按「套用設定並重新載入」才會生效。"));
  return d;
}

// 高階：啟動引數。完整指令（正在跑的那一份，或照現在的設定按下啟動會用的）＋自訂引數（跟著這顆模型存，下次啟動或重新載入時生效）。
// 上面的設定一改就整塊重畫，這一區要沿用同一個元素：展開狀態與自訂引數框裡打到一半的字都不能被清掉，只重抓指令
function launchArgsBox(n, m, slot, running, st) {
  const box = st.argsBox;
  if (box && box.key === n.id + "/" + m.id) {
    box.running = running;
    box.refresh();
    return box.d;
  }
  const d = el("details", "run-adv");
  d.setAttribute("name", "run-more");          // 跟「效能與穩定」同一組，一次只展開一區
  const sm = el("summary", null, "高階：啟動引數");
  const tag = el("span", "chip warn", "已自訂");
  tag.hidden = !m.custom_args;
  sm.appendChild(tag);
  d.appendChild(sm);
  const body = el("div");
  d.appendChild(body);
  const me = st.argsBox = { key: n.id + "/" + m.id, d, running, refresh: () => {} };
  const fetchArgs = () => {
    const q = new URLSearchParams({ model: m.id, kv: st.kv || "f16", fa: st.fa || "auto", spec: st.spec || "off",
      parallel: String(st.par || 1), vision: String(st.vision !== false), mmap: String(!!st.mmap) });
    if (st.ctx) q.set("ctx", String(st.ctx));
    return api(`/api/node/${n.id}/llama/args?${q}`);
  };
  let built = false;
  d.addEventListener("toggle", async () => {
    if (!d.open || built) return;
    built = true;
    loading(body);
    let r;
    try { r = await fetchArgs(); } catch (ex) { errNote(body, ex.message); built = false; return; }
    body.textContent = "";
    const intro = el("p", "small muted");
    const pre = el("pre", "code-pre mono small run-cmd code-block");
    const cp = el("button", "btn sm", "複製指令");
    let cmd = "", fillText = "";
    cp.onclick = () => copyText(cmd);
    body.append(intro, pre, cp);
    const ta = el("textarea", "mono");
    ta.rows = 2;
    ta.maxLength = 2000;
    ta.placeholder = "例：-fa on -t 8 --n-cpu-moe 20\n或：-ot \"blk\\.(\\d+)\\.ffn_.*_exps\\.=CPU\"";
    ta.value = r.args || "";
    ta.setAttribute("aria-label", "自訂啟動引數");
    body.appendChild(fieldBox("自訂啟動引數", ta,
      "接在自動產生的參數後面，跟著這顆模型存。模型、監聽位址與埠、金鑰、任何檔案路徑由主控台管，不能在這裡改。"
      + "自己寫了 -ngl、-ot、--n-cpu-moe、-ts 時，自動分層就讓位；寫了 -c 時上下文用你的。記憶體試算仍照自動分層算，請自己確認放得下。"));
    const note = el("p", "note warn");
    note.hidden = !r.auto_layers_off;
    note.textContent = "已停用自動分層：分層由你寫的參數決定。";
    const row = el("div", "slot-actions");
    const save = el("button", "btn sm primary", "儲存引數");
    const fill = el("button", "btn sm", "填入目前全部參數");
    fill.title = "把上面那行指令裡能改的參數全部填進來，直接改數字（寫了 -ngl、-c之後自動分層與上下文就照你的）";
    const reset = el("button", "btn sm", "恢復自動");
    reset.hidden = !r.args;
    const help = el("a", "link-btn", "llama-server 參數說明");
    help.href = "https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md";
    help.target = "_blank";
    help.rel = "noopener noreferrer";
    const err = el("div");
    row.append(help, el("span", "spacer"), fill, reset, save);
    body.append(note, row, err);
    // 只換指令那一塊；輪到舊的請求晚回來時不蓋掉新的
    let seq = 0;
    const paint = (x) => {
      cmd = x.cmd || "";
      fillText = x.fill || "";
      intro.textContent = !x.cmd ? "這台還沒有推理引擎，裝好之後這裡會顯示完整的啟動指令。"
        : x.running ? "這顆正在跑，照目前設定的完整啟動指令（金鑰只放檔案位置，不在指令裡；自訂引數改過要重新載入才會照新的跑）："
          : "還沒啟動：照上面選的設定，按下啟動會用這一行（埠號與分層以實際啟動時為準）：";
      pre.hidden = cp.hidden = !x.cmd;
      if (x.cmd) HL.paint(pre, x.cmd, "sh");
      fill.hidden = !x.fill;
    };
    me.refresh = async () => {
      const my = ++seq;
      let x;
      try { x = await fetchArgs(); } catch (ex) { errNote(err, ex.message); return; }
      if (my === seq) paint(x);
    };
    paint(r);
    const put = async (text, okText) => {
      errNote(err, "");
      let out;
      try { out = await api(`/api/node/${n.id}/llama/args`, { method: "POST", body: { model: m.id, args: text } }); } catch (ex) { errNote(err, ex.message); return; }
      ta.value = out.args;
      note.hidden = !out.auto_layers_off;
      reset.hidden = tag.hidden = !out.args;
      m.custom_args = !!out.args;
      toast(okText, "ok");
      me.refresh();
    };
    fill.onclick = () => { ta.value = fillText; ta.focus(); };
    reset.onclick = () => put("", me.running ? "已清空自訂引數；按「套用設定並重新載入」就回到自動" : "已清空自訂引數，回到自動產生的參數");
    save.onclick = () => put(ta.value, me.running ? "已儲存；按「套用設定並重新載入」才會生效" : "已儲存；下次啟動這顆時生效");
  });
  return d;
}

const fmtDur = (sec) => sec >= 90 ? `${Math.floor(sec / 60)}分${Math.round(sec % 60)}秒` : `${Math.round(sec)}秒`;

// 啟動：沒有語言模型欄位就先建一格「主模型」；換模型的請求進行中，每秒問一次載入進度，只更新進度卡
async function startModel(n, m, slot, st, btn, err, prog, statusHolder, force = false) {
  errNote(err, "");
  btn.disabled = true;
  let s = slot;
  try {
    if (!s) {
      const r = await api(`/api/node/${n.id}/slots/add`, { method: "POST", body: { type: "empty", role: "主模型", tier: "", caps: ["文字"] } });
      s = r.slot;
    }
  } catch (ex) { errNote(err, ex.message); btn.disabled = false; return; }
  const key = n.id + "/" + s.id;
  S.busy.add(key);
  const req = m.engine === "llama"
    ? { engine: "llama", model: m.id, ...(st.ctx ? { ctx: st.ctx } : {}), ...(st.touched.thinking ? { thinking: st.thinking } : {}),
        ...(st.touched.lan ? { lan: st.lan } : {}), ...(st.disk ? { allow_disk: true } : {}),
        fa: st.fa || "auto", kv: st.kv || "f16", spec: st.spec || "off", vision: st.vision !== false, mmap: !!st.mmap, parallel: st.par || 1 }
    : isSide(m)
    ? { engine: m.engine, model: m.id, ...(st.ctx ? { ctx: st.ctx } : {}), ...(st.touched.thinking ? { thinking: st.thinking } : {}),
        ...(st.touched.lan ? { lan: st.lan } : {}), ...(m.engine === "basalt" ? { kv: st.kv, vision: !!st.vision } : {}) }
    : { pack: m.pack, native: m.native, ...(m.can_see ? { vision: !!st.vision } : {}), ...(st.ctx ? { ctx: st.ctx } : {}), ...(st.touched.lan ? { lan: st.lan } : {}) };
  const pc = progressCard(m);
  prog.textContent = "";
  prog.appendChild(pc.el);
  let done = false;
  const poll = async () => {
    if (done || !pc.el.isConnected) return;
    // 進度讀不到（舊版代理）也不影響載入本身：只更新經過時間
    try { pc.update(await api(`/api/node/${n.id}/slot/${s.id}/progress`)); } catch (_) { pc.update({ stage: "read", pct: null, message: "這台的代理不回報細部進度，載入完成會自動跳到下一步" }); }
    if (!done) setTimeout(poll, 1000);
  };
  setTimeout(poll, 600);
  try {
    const r = await api(`/api/node/${n.id}/slot/${s.id}/model`, { method: "POST", body: { ...req, force } });
    done = true;
    S.runFail = null;
    pc.update({ state: "ready", stage: "done", pct: 100 });
    toast(`已啟動 ${r.model}` + (r.ctx_auto ? `（記憶體不太夠，上下文自動縮到${ctxLabel(r.ctx_auto)}）` : ""), "ok");
    (r.warnings || []).forEach((w) => toast(w, "warn"));
    showAutoKey(n.id, s.id, r);
  } catch (ex) {
    done = true;
    pc.el.remove();
    const v = ex.data?.admit;
    if (v && !force) {
      const d = el("div");
      v.reasons.forEach((x) => d.appendChild(el("p", "note bad", x)));
      d.appendChild(el("p", "small muted", "上下文已經自動縮到 8K 試過了。可以先關掉其他程式、換小一點的量化，或到「模型 › 推薦模型」挑小一點的。"));
      // 這裡不重畫頁面：使用者按「仍要啟動」時，進度卡要接在現在這一頁上（之前重畫後才確認，進度卡掛在舊頁面上看不到）
      S.busy.delete(key);
      btn.disabled = false;
      modal({ title: `${m.name} 放不下`, bodyNode: d, confirmText: "我知道會很慢，仍要啟動", danger: true,
        onConfirm: () => startModel(n, m, s, st, btn, err, prog, statusHolder, true) });
      return;
    } else {
      const d = ex.data || {};
      S.runFail = { node: n.id, model: m.id, engine: m.engine, name: m.name, slot: s.id, st, text: ex.message, detail: d.detail, fix: d.fix || [],
        left: d.leftover || [], minBuild: d.engine_min || 0, ready: false };
      [S.runPick, S.runEng] = [m.id, m.engine];
    }
  }
  S.busy.delete(key);
  btn.disabled = false;
  await refresh();
  S.runKeep = null;                // 按過啟動就照存好的設定顯示，不再算「改到一半」
  if (S.view === "run") viewRun();
}

async function resetParams(n, body, okText) {
  try { await api(`/api/node/${n.id}/llama/params/reset`, { method: "POST", body }); } catch (ex) { toast(ex.message, "bad"); return false; }
  toast(okText, "ok");
  return true;
}
function resetAllParams(n) {
  const d = el("div");
  d.append(el("p", null, `${n.name}上每一顆模型的啟動設定都會清掉：效能選項、自訂引數與兼容模式。`),
    el("p", "small muted", "模型檔不會動；正在跑的模型照舊，下次啟動才用預設參數。"));
  modal({ title: "全部模型都恢復預設參數", bodyNode: d, confirmText: "全部恢復", danger: true,
    onConfirm: async () => { if (await resetParams(n, { all: true }, "全部模型都已恢復預設參數")) rerun(); } });
}

/* 啟動失敗：原因、能按的修復動作放在最上面，修好之後換成「重新載入模型」，用剛才選的設定再啟動一次。
   留在S.runFail裡，頁面重畫也不會不見。 */
function failPanel(n, fail, retry) {
  const c = card(`${fail.name}沒有啟動成功`);
  c.classList.add("run-fail");
  c.setAttribute("role", "alert");
  const fixed = () => { fail.ready = true; [S.runPick, S.runEng] = [fail.model, fail.engine]; rerun(); };
  c.appendChild(el("p", "note " + (fail.ready ? "ok" : "bad"), fail.ready ? "已經處理好了。按「重新載入模型」，會用剛才選的設定再啟動一次。" : fail.text));
  if (fail.installing) c.appendChild(el("p", "small muted", "推理引擎安裝中，裝好之後這裡會出現「重新載入模型」。"));
  if (!fail.ready && fail.left.length) {
    c.appendChild(el("p", "small", "有沒關乾淨的推理引擎還占著記憶體，可以先結束它："));
    c.appendChild(leftList(n, fail.left, fixed));
  }
  const acts = el("div", "slot-actions");
  const err = el("div");
  if (retry) {
    const again = el("button", "btn sm" + (fail.ready ? " primary" : ""), fail.ready ? "重新載入模型" : "再試一次");
    again.onclick = () => retry(again, err);
    acts.appendChild(again);
  }
  if (!fail.ready) acts.prepend(...fixButtons(n, fail, fixed));
  const close = el("button", "btn sm", "關閉");
  close.onclick = () => { S.runFail = null; c.remove(); };
  acts.append(el("span", "spacer"), close);
  c.append(acts, err);
  if (fail.detail) {
    const d = el("details", "small");
    const cp = el("button", "btn sm", "複製記錄");
    cp.onclick = () => copyText(fail.detail);
    d.append(el("summary", "muted", "記錄裡寫的原文"), el("pre", "log", fail.detail), cp);
    c.appendChild(d);
  }
  return c;
}

// 沒有模型在用、卻還占著記憶體的推理引擎：列出來，每一個都能結束
function leftList(n, rows, onDone) {
  const box = el("div", "stack");
  rows.forEach((x) => {
    const row = el("div", "run-top-row");
    row.append(el("span", "small", `${x.name}${x.ram_gib != null ? `・占用${fmt(x.ram_gib)} GiB` : ""}`), el("span", "small muted mono", `PID ${x.pid}`), el("span", "spacer"));
    if (canOperate()) {
      const b = el("button", "btn sm", "結束它");
      b.onclick = async () => {
        b.disabled = true;
        try { await api(`/api/node/${n.id}/engine/leftover/stop`, { method: "POST", body: { pid: x.pid } }); } catch (ex) { toast(ex.message, "bad"); b.disabled = false; return; }
        toast("已結束，記憶體會在幾秒內空出來", "ok");
        row.remove();
        onDone?.();
      };
      row.appendChild(b);
    }
    box.appendChild(row);
  });
  return box;
}

// 一鍵修復：更新推理引擎、重新安裝、改用CPU版引擎、恢復預設參數，外加顯示卡驅動的官方下載頁
function fixButtons(n, fail, fixed) {
  const fix = fail.fix, out = [];
  const add = (label, run, title) => {
    const b = el("button", "btn sm" + (out.length ? "" : " primary"), label);
    if (title) b.title = title;
    b.onclick = run;
    out.push(b);
  };
  const built = async (job) => { await refresh(); if (job?.state === "done") fixed(); };
  const install = () => openEngineBuild(n.id, "llama", built, { minBuild: fail.minBuild });
  if (isAdmin()) {
    if (fix.includes("update_engine")) add("更新推理引擎", install);
    if (fix.includes("reinstall")) add("重新安裝推理引擎", install, "NVIDIA顯示卡裝的是Vulkan版，重新安裝會換成CUDA版");
    if (fix.includes("cpu_engine")) add("改用CPU版引擎", () => useCpuEngine(n, built));
  } else if (["update_engine", "reinstall", "cpu_engine"].some((k) => fix.includes(k))) {
    out.push(el("span", "small muted", fix.includes("update_engine") ? "需要更新推理引擎，請管理員到「模型 › 推理引擎」處理。" : "需要管理員重新安裝推理引擎。"));
  }
  if (fix.includes("reset_params")) {
    add("恢復預設參數", async () => {
      if (!await resetParams(n, { model: fail.model }, `${fail.name}已恢復預設參數`)) return;
      fail.st = { ctx: null, thinking: fail.st.thinking, lan: fail.st.lan, disk: false, base: null, touched: {}, plans: {} };
      fixed();
    }, "效能選項、自訂引數與兼容模式都清掉");
  }
  const drv = driverPage(n.state?.chip?.gpu);
  if (drv && fix.includes("cpu_engine")) {
    const a = el("a", "link-btn", "下載最新顯示卡驅動");
    a.href = drv;
    a.target = "_blank";
    a.rel = "noopener noreferrer";
    out.push(a);
  }
  return out;
}

function driverPage(gpu) {
  const g = String(gpu || "");
  if (/nvidia|geforce|rtx|quadro|tesla/i.test(g)) return "https://www.nvidia.com/zh-tw/drivers/";
  if (/amd|radeon/i.test(g)) return "https://www.amd.com/zh-tw/support/download/drivers.html";
  if (/intel|arc|iris/i.test(g)) return "https://www.intel.com.tw/content/www/tw/zh/download-center/home.html";
  return null;
}

function useCpuEngine(n, after) {
  const d = el("div");
  d.appendChild(el("p", null, `${n.name}之後只用CPU跑模型，接著裝只用CPU的推理引擎。顯示卡驅動不合、引擎一啟動就退出時，用這個先讓模型跑得起來。`));
  d.appendChild(el("p", "small muted", "速度會比用顯示卡慢很多。驅動修好之後，到這台的設定把顯示卡改回「自動偵測」，再更新推理引擎就換回來。"));
  modal({ title: "改用CPU版引擎", bodyNode: d, confirmText: "改用CPU版", onConfirm: async () => {
    try { await api(`/api/node/${n.id}/engine/cpu`, { method: "POST", body: {} }); } catch (ex) { toast(ex.message, "bad"); return; }
    openEngineBuild(n.id, "llama", after);
  } });
}

// 推理引擎的版本跟這台的顯示卡配不配（Blackwell要CUDA 12.8以上、NVIDIA卡裝了Vulkan版…）：概覽與執行頁上方提醒
function engineWarnBox(n) {
  const ws = n.state?.engine?.warn || [];
  if (!ws.length) return null;
  const box = el("div", "note warn engine-warn");
  box.setAttribute("role", "alert");
  ws.forEach((w) => { box.appendChild(el("b", null, w.title)); box.appendChild(el("p", "small", w.text)); });
  if (isAdmin()) {
    const b = el("button", "btn sm primary", ws.some((w) => w.code === "nvidia_vulkan") ? "換成CUDA版" : "重新安裝推理引擎");
    b.onclick = () => openEngineBuild(n.id, "llama", async () => { await refresh(); render(); });
    box.appendChild(b);
  } else box.appendChild(el("p", "small muted", "請管理員到「模型 › 推理引擎」重新安裝。"));
  return box;
}

/* 模型崩潰：每次全站更新看一遍每台每個欄位的崩潰紀錄，新的才跳通知（同一筆不重複）；
   停下來沒有自動重啟的，在對話頁與執行頁上方掛橫幅，給「重新啟動模型」 */
function crashText(n, s, cr) {
  // 機器名與模型名各自放進整句，不先拼成「A的B」：那種兩頭都是變數的短樣板會把畫面上每一句含「的」的話都翻錯
  const host = n.name, m = s.model || s.role;
  const lv = cr.level ? `兼容模式第${cr.level}級` : "";
  return { restart: `${host}的${m}意外退出，已自動重新啟動。剛才沒答完的問題請重新送出。`,
    safe_restart: `${host}的${m}顯示卡計算出錯，已改用${lv}重新啟動。剛才沒答完的問題請重新送出。`,
    given_up: cr.gpu_error ? `${host}的${m}五級兼容模式都試過了，還是出顯示卡計算錯誤，先停下來了。`
      : `${host}的${m}10分鐘內自動重啟了3次還是退出，先停下來了。`,
    stopped: cr.gpu_error ? `${host}的${m}顯示卡計算出錯退出了。崩潰自動重啟關著，所以停著沒重開，也沒有自動改用兼容模式；打開崩潰自動重啟，下次出錯會自動一級一級退到兼容模式。`
      : `${host}的${m}意外退出了。崩潰自動重啟關著，所以停著沒重開。` }[cr.action] || `${host}的${m}意外退出了。`;
}

// 只通知開著頁面時才發生的崩潰：每台機器第一次讀到狀態時已經有的事件當成看過（沒處理完的由橫幅顯示），
// 不靠瀏覽器存的紀錄，換瀏覽器或清掉資料也不會把舊的再跳一次，也不受電腦時鐘不準影響
const CRASH_SEEN = new Set();
const CRASH_BASE = new Set();
function crashNotify() {
  (S.fleet?.nodes || []).forEach((n) => {
    if (!n.state) return;
    const first = !CRASH_BASE.has(n.id);
    CRASH_BASE.add(n.id);
    (n.state.slots || []).forEach((s) => {
      const cr = s.crash;
      const key = cr && `${n.id}:${s.id}:${cr.at}`;
      if (!cr || CRASH_SEEN.has(key)) return;
      CRASH_SEEN.add(key);
      if (!first) toast(crashText(n, s, cr), cr.action === "restart" || cr.action === "safe_restart" ? "warn" : "bad");
    });
  });
  syncCrashBanner();
}

function crashBanners(nodes) {
  const rows = [];
  nodes.forEach((n) => (n.state?.slots || []).forEach((s) => {
    if (s.crash && (s.crash.action === "given_up" || s.crash.action === "stopped") && !s.busy) rows.push([n, s]);
  }));
  if (!rows.length) return null;
  const wrap = el("div", "crash-wrap");
  rows.forEach(([n, s]) => {
    const cr = s.crash;
    const b = el("section", "card crash-banner");
    b.setAttribute("role", "alert");
    b.appendChild(el("b", null, "模型行程意外退出"));
    b.appendChild(el("p", null, crashText(n, s, cr)));
    if (cr.reason) b.appendChild(el("p", "small mono crash-reason", `${clockOf(cr.at)}　${cr.reason}`));
    if (cr.gpu_error && cr.action === "given_up") {
      b.appendChild(el("p", "small muted", "換別的模型也一樣的話，問題多半在推理引擎版本或顯示卡本身：可以先更新推理引擎；"
        + "關掉顯示卡超頻或降壓工具、恢復預設頻率；再不行就重新安裝顯示卡驅動。"));
    }
    const acts = el("div", "slot-actions");
    const close = el("button", "btn sm", "關閉");
    close.onclick = async () => {
      try { await api(`/api/node/${n.id}/slot/${s.id}/crash/dismiss`, { method: "POST", body: {} }); } catch (ex) { toast(ex.message, "bad"); return; }
      s.crash = null;
      syncCrashBanner();
      b.remove();
    };
    const log = el("button", "btn sm", "查看日誌");
    log.onclick = () => { setNode(n.id); go("run"); };
    acts.append(close, log);
    if (canOperate()) {
      const re = el("button", "btn sm primary", "重新啟動模型");
      re.onclick = async () => {
        re.disabled = true;
        try { await api(`/api/node/${n.id}/slot/${s.id}/restart`, { method: "POST", body: {} }); } catch (ex) { re.disabled = false; toast(ex.message, "bad"); return; }
        toast("已送出重新啟動，載入完成就能繼續對話", "ok");
        s.crash = null;
        b.remove();
        await refresh();
      };
      acts.appendChild(re);
    }
    b.appendChild(acts);
    wrap.appendChild(b);
  });
  return wrap;
}

// 對話頁上方的崩潰橫幅：有變才換，沒變不動（不抖）
function syncCrashBanner() {
  const holder = document.querySelector(".crash-holder");
  if (!holder) return;
  const fresh = crashBanners(S.fleet?.nodes || []);
  const sig = fresh ? fresh.textContent : "";
  if (holder.dataset.sig === sig) return;
  holder.dataset.sig = sig;
  holder.replaceChildren(...(fresh ? [fresh] : []));
}

// upload：用硬碟執行時，讀完檔案還要從映射搬進 GPU（AI 395 每秒約 50 MB，大模型要等很久）；一般載入不會出現這段
const STAGES = [["prepare", "準備"], ["read", "讀取模型"], ["upload", "搬進 GPU"], ["alloc", "分配快取"], ["warmup", "預熱"], ["done", "完成"]];

function progressCard(m) {
  const c = card(`正在啟動 ${m.name}`);
  c.classList.add("load-card");
  const pctEl = el("b", "load-pct mono", "0%");
  const h2 = c.querySelector("h2");
  c.querySelector(".card-head").append(el("span", "spacer"), pctEl);
  const sub = el("div", "small muted", "讀取模型資訊…");
  const track = el("div", "stage-track");
  const marks = STAGES.map(([, label]) => { const s = el("div", "stage", label); track.appendChild(s); return s; });
  const bar = el("div", "plan-bar load-bar");
  const fill = el("i");
  bar.appendChild(fill);
  const msg = el("div", "small mono muted load-msg");
  const lastLn = el("div", "small mono load-last");
  lastLn.hidden = true;
  lastLn.title = "llama-server記錄檔的最後一行";
  const hint = el("p", "note warn load-hint");
  hint.hidden = true;
  c.append(sub, track, bar, msg, lastLn, hint);
  const t0 = Date.now();
  return {
    el: c,
    update(r) {
      const i = Math.max(0, STAGES.findIndex(([k]) => k === r.stage));
      marks.forEach((x, j) => { x.className = "stage" + (j < i ? " done" : j === i ? " now" : ""); });
      // 讀權重的百分比只代表「讀取模型」那一段；整體進度依階段推進
      const pct = r.stage === "done" ? 100 : r.pct != null && r.stage === "read" ? Math.round(10 + r.pct * 0.5)
        : r.stage === "upload" ? Math.round(60 + (r.upload_pct || 0) * 0.25) : [3, 10, 60, 88, 94, 100][i];
      pctEl.textContent = `${pct}%`;
      fill.style.width = `${pct}%`;
      const sec = r.elapsed_sec ?? Math.round((Date.now() - t0) / 1000);
      sub.textContent = [`已用${fmtDur(sec)}`, r.read_gib != null && r.total_gib ? `讀了${fmt(r.read_gib)} / ${fmt(r.total_gib)} GiB` : null,
        r.read_mbps != null && r.stage === "read" ? `每秒${fmt(r.read_mbps, 0)} MB` : null,
        r.eta_sec != null ? `約再${fmtDur(r.eta_sec)}` : null].filter(Boolean).join("・");
      const ht = r.hint || "";
      if (hint.textContent !== ht) hint.textContent = ht;
      hint.hidden = !ht;
      msg.textContent = r.state === "failed" ? (r.message || "載入失敗") : (r.message || "");
      const ll = r.stage === "done" ? "" : (r.last_line || "");
      if (lastLn.textContent !== ll) lastLn.textContent = ll;
      lastLn.hidden = !ll;
      if (r.stage === "done") h2.textContent = `已啟動 ${m.name}`;
    },
  };
}

/* 聯網搜尋：對話「工具」與Agent的web_search用。勾幾家就照順序問，前一家沒回就換下一家；
   一家都沒勾就不給模型這個工具。金鑰加密落地，畫面只看得到「已設定」 */
async function settingsSearch(wrap) {
  const c = card("聯網搜尋", "對話打開「工具」、Agent做事時，模型可以用這裡勾的搜尋服務找資料；都沒勾就沒有聯網搜尋（讀網頁不受影響）");
  wrap.appendChild(c);
  const body = el("div");
  c.appendChild(body);
  loading(body);
  let cfg;
  try { cfg = await api("/api/settings/search"); } catch (ex) { errNote(body, ex.message); return; }
  body.textContent = "";
  body.appendChild(el("p", "small muted", "排在上面的先問；連不上、額度用完或被對方擋下，就自動換下一家。搜尋的字會送到你勾的服務。"));
  const list = el("div", "eng-list"), msg = el("div"), acts = el("div", "slot-actions");
  const save = el("button", "btn sm primary", "儲存"), test = el("button", "btn sm", "儲存並逐家測試");
  acts.append(save, test);
  body.append(list, acts, msg);
  let rows = [];
  const build = () => {
    const byId = Object.fromEntries(cfg.engines.map((e) => [e.id, e]));
    const ids = [...cfg.order, ...cfg.engines.map((e) => e.id).filter((id) => !cfg.order.includes(id))];
    rows = ids.map((id) => {
      const e = id === "custom" ? { ...byId[id], key_set: cfg.key_set } : byId[id], r = { id, e, box: el("div", "eng-row") };
      const top = el("label", "check-row");
      r.on = el("input");
      r.on.type = "checkbox";
      r.on.checked = cfg.order.includes(id);
      top.append(r.on, el("b", null, e.name), ...(e.official ? [] : [el("span", "chip warn", "非官方")]), ...(e.key_set ? [el("span", "chip ok", "已設金鑰")] : []));
      const up = el("button", "btn sm", "往上"), down = el("button", "btn sm", "往下");
      const move = (d) => {
        const i = rows.indexOf(r), k = i + d;
        if (k < 0 || k >= rows.length) return;
        rows.splice(i, 1);
        rows.splice(k, 0, r);
        list.append(...rows.map((x) => x.box));
      };
      up.onclick = () => move(-1);
      down.onclick = () => move(1);
      const head = el("div", "eng-head");
      head.append(top, el("span", "spacer"), up, down);
      r.more = el("div", "eng-more");
      if (e.why) r.more.appendChild(el("p", "small muted", e.why));
      const form = el("div", "form-row");
      if (id === "custom") {
        r.url = textInput(cfg.url, "例：https://searx.example.com/search?q={q}&format=json");
        r.header = textInput(cfg.header || "Authorization", "Authorization");
        form.append(fieldBox("搜尋端點", r.url, "SearXNG相容、回JSON的網址，{q}會換成搜尋字；常見做法是在內網架一台SearXNG"),
          fieldBox("金鑰標頭", r.header, "送金鑰用的標頭名稱；Authorization會加上Bearer"));
      }
      if (e.key || id === "custom") {
        r.key = el("input");
        r.key.type = "password";
        r.key.autocomplete = "off";
        r.key.placeholder = e.key_set ? "已設定（留空＝不變）" : e.key ? "必填" : "選填";
        form.appendChild(fieldBox("金鑰", r.key, "加密存在主控台，存了之後畫面上看不到"));
      }
      if (form.children.length) r.more.appendChild(form);
      if (e.key_set) {
        const cl = el("button", "link-btn", "清除金鑰");
        cl.onclick = async () => { if (await put({ clear_keys: [id] })) toast("已清除金鑰", "ok"); };
        r.more.appendChild(cl);
      }
      r.out = el("div");
      r.more.hidden = !r.on.checked;
      r.on.onchange = (ev) => { r.more.hidden = !ev.target.checked; };
      r.box.append(head, r.more, r.out);
      return r;
    });
    list.replaceChildren(...rows.map((r) => r.box));
  };
  const put = async (extra) => {
    msg.textContent = "";
    const sx = rows.find((r) => r.id === "custom");
    const keys = Object.fromEntries(rows.filter((r) => r.key?.value.trim()).map((r) => [r.id, r.key.value.trim()]));
    try {
      cfg = await api("/api/settings/search", { method: "POST", body: { url: sx.url.value.trim(), header: sx.header.value.trim(),
        order: rows.filter((r) => r.on.checked).map((r) => r.id), ...(Object.keys(keys).length ? { keys } : {}), ...extra } });
    } catch (ex) { errNote(msg, ex.message); return false; }
    build();
    return true;
  };
  save.onclick = async () => { if (await put({})) toast(cfg.ready ? "已儲存；對話的工具與Agent可以聯網搜尋" : "已儲存；目前沒有可以用的搜尋服務", "ok"); };
  test.onclick = async () => {
    if (!(await put({}))) return;
    if (!cfg.order.length) { errNote(msg, "先勾一家搜尋服務"); return; }
    test.disabled = true;
    rows.forEach((r) => { r.out.textContent = ""; if (r.on.checked) r.out.appendChild(el("p", "small muted", "測試中…")); });
    let r;
    try { r = await api("/api/settings/search/test", { method: "POST", body: { q: "台灣天氣" } }); } catch (ex) { rows.forEach((x) => { x.out.textContent = ""; }); errNote(msg, ex.message); test.disabled = false; return; }
    test.disabled = false;
    rows.forEach((x) => {
      x.out.textContent = "";
      const got = r.engines.find((y) => y.engine === x.e.name);
      if (!got) { if (x.on.checked) x.out.appendChild(el("p", "note warn", x.id === "custom" ? "還沒填搜尋端點，這家先跳過" : "還沒填金鑰，這家先跳過")); return; }
      x.out.appendChild(got.error ? el("p", "note bad", got.error) : el("p", "note ok", `可以用，找到${got.results.length}筆${got.results[0] ? `，第一筆：${got.results[0].title}` : ""}`));
    });
  };
  build();
}

/* 執行日誌：展開時每3秒讀一次這個欄位的記錄，只把新增的那幾行接在後面（不清空重畫、不跳捲軸）；
   使用者往上捲在看舊的就不拉回底部。收起來就不讀。 */
const RUN_LOG_MAX = 600;
// 一行記錄：錯誤紅、警告黃、xConsole自己寫的提示藍，開頭的時間戳灰。llama.cpp的等級是時間後面那個E／W／I／D
const LOG_TS = /^(\s*(?:\d+\.\d+\.\d+\.\d+|\d{4}-\d\d-\d\dT[\d:.+-]+|[A-Z][a-z]{2} \d+ [\d:]+)\s)/;
function logLevel(ln) {
  const lv = /^\s*[\d.]+\s+([DIWE])\s/.exec(ln);
  if (lv) return { E: "lv-e", W: "lv-w" }[lv[1]] || "";
  if (/\[xConsole\]/.test(ln)) return "lv-x";
  if (/\b(error|failed|fatal|abort)\b/i.test(ln)) return "lv-e";
  if (/\bwarn(ing)?\b/i.test(ln)) return "lv-w";
  return "";
}
function logLine(ln) {
  const row = el("span", "log-ln " + logLevel(ln));
  const ts = LOG_TS.exec(ln);
  if (ts) row.append(el("span", "lv-t", ts[1]), document.createTextNode(ln.slice(ts[1].length)));
  else row.textContent = ln;
  row.appendChild(document.createTextNode("\n"));
  return row;
}
function runLogBox(n, s) {
  const d = el("details", "run-log card");
  d.appendChild(el("summary", null, "執行日誌"));
  const pre = el("pre", "log run-log-pre");
  const note = el("p", "small muted", "讀取中…");
  let lines = [];
  const cp = el("button", "btn sm", "複製記錄");
  cp.onclick = () => copyText(lines.join("\n"));
  d.append(note, pre, cp);
  let timer = null;
  const tick = async () => {
    timer = null;
    if (!d.isConnected || !d.open) return;
    let r;
    try { r = await api(`/api/node/${n.id}/logs/${s.id}`); } catch (ex) { note.textContent = "讀不到：" + ex.message; note.hidden = false; timer = setTimeout(tick, 5000); return; }
    const now = String(r.text || "").split("\n");
    // 找上一次最後一行在新內容裡的位置，只接後面的；對不上（記錄檔輪替過）才整份換
    let add = now;
    if (lines.length) {
      const last = lines[lines.length - 1];
      const at = now.lastIndexOf(last);
      add = at >= 0 ? now.slice(at + 1) : now;
      if (at < 0) { pre.textContent = ""; lines = []; }
    }
    const near = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 40;
    if (add.length) {
      add.forEach((ln) => pre.appendChild(logLine(ln)));
      lines = lines.concat(add);
      if (lines.length > RUN_LOG_MAX * 1.5) {            // 太長就收成最後600行（偶爾一次，不是每次）
        lines = lines.slice(-RUN_LOG_MAX);
        pre.replaceChildren(...lines.map(logLine));
      }
      if (near) pre.scrollTop = pre.scrollHeight;
    }
    note.hidden = true;
    timer = setTimeout(tick, 3000);
  };
  d.addEventListener("toggle", () => { if (d.open && !timer) tick(); });
  return d;
}

/* 對話頁在 chat.js；下面的 renderRich、codeBlock、openPreview 對話與 Agent 共用。 */

// 把 ``` 圍起來的程式碼切出來；串流中最後一段沒收尾也照程式碼畫
// cites：這則回答的出處（編號→出處）；文字裡的[1]畫成可以點的按鈕，點了看原文
let MD_CITES = null;
function renderRich(box, text, streaming, cites) {
  MD_CITES = cites?.length ? new Map(cites.map((c) => [c.n, c])) : null;
  const parts = text.split(/^```/m);
  parts.forEach((seg, i) => {
    if (i % 2 === 0) {
      if (seg.trim()) box.appendChild(mdBlock(seg.replace(/^\n+|\n+$/g, "")));
      return;
    }
    const nl = seg.indexOf("\n");
    const lang = (nl >= 0 ? seg.slice(0, nl) : seg).trim().toLowerCase();
    const code = nl >= 0 ? seg.slice(nl + 1).replace(/\n$/, "") : "";
    box.appendChild(codeBlock(lang, code, streaming && i === parts.length - 1));
  });
  MD_CITES = null;
}

// 模型回答的 Markdown 排版：標題、清單、引用、分隔線、表格、粗體、斜體、行內程式碼、連結。
// 全部用 DOM 節點與 textContent 組出來（不用 innerHTML），模型吐什麼都不會變成可執行的內容
function mdBlock(text) {
  const root = el("div", "msg-text md");
  const lines = mathJoin(text).split("\n");
  let i = 0;
  const isTableRow = (l) => /^\s*\|.*\|\s*$/.test(l);
  const cells = (l) => l.trim().replace(/^\||\|$/g, "").split("|").map((c) => c.trim());
  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) { i++; continue; }
    let mt;
    if ((mt = line.match(/^\s{0,3}(#{1,6})\s+(.*)$/))) {
      root.appendChild(mdInline(el("h" + Math.min(6, mt[1].length + 2)), mt[2].replace(/\s+#+\s*$/, "")));
      i++; continue;
    }
    if (/^\s{0,3}([-*_])(\s*\1){2,}\s*$/.test(line)) { root.appendChild(el("hr")); i++; continue; }
    if (isTableRow(line) && i + 1 < lines.length && /^\s*\|?\s*:?-{2,}/.test(lines[i + 1])) {
      const t = el("table", "md-table");
      const tr = el("tr");
      cells(line).forEach((c) => tr.appendChild(mdInline(el("th"), c)));
      t.appendChild(el("thead")).appendChild(tr);
      const tb = t.appendChild(el("tbody"));
      i += 2;
      while (i < lines.length && isTableRow(lines[i])) {
        const r = el("tr");
        cells(lines[i]).forEach((c) => r.appendChild(mdInline(el("td"), c)));
        tb.appendChild(r);
        i++;
      }
      const wrap = el("div", "md-table-wrap");
      wrap.appendChild(t);
      root.appendChild(wrap);
      continue;
    }
    if (/^\s*>/.test(line)) {
      const q = el("blockquote");
      const buf = [];
      while (i < lines.length && /^\s*>/.test(lines[i])) { buf.push(lines[i].replace(/^\s*>\s?/, "")); i++; }
      q.appendChild(mdBlock(buf.join("\n")));
      root.appendChild(q);
      continue;
    }
    if ((mt = line.match(/^(\s*)([-*+]|\d{1,3}[.)])\s+/))) {
      const ordered = /\d/.test(mt[2]);
      const list = el(ordered ? "ol" : "ul");
      if (ordered) list.start = parseInt(mt[2], 10) || 1;
      const base = mt[1].length;
      while (i < lines.length) {
        const m2 = lines[i].match(/^(\s*)([-*+]|\d{1,3}[.)])\s+(.*)$/);
        if (!m2 || m2[1].length < base || /\d/.test(m2[2]) !== ordered) {
          // 縮排較深的接續行或子清單：併到上一項（保留換行）
          if (lines[i].trim() && /^\s{2,}/.test(lines[i]) && list.lastChild) {
            list.lastChild.appendChild(mdBlock(lines[i].trim()));
            i++; continue;
          }
          break;
        }
        if (m2[1].length > base && list.lastChild) { list.lastChild.appendChild(mdBlock(lines[i].trim())); i++; continue; }
        list.appendChild(mdInline(el("li"), m2[3]));
        i++;
      }
      root.appendChild(list);
      continue;
    }
    const buf = [];
    while (i < lines.length && lines[i].trim() && !/^\s{0,3}(#{1,6}\s|>|([-*+]|\d{1,3}[.)])\s)/.test(lines[i]) && !isTableRow(lines[i])) {
      buf.push(lines[i]); i++;
    }
    if (!buf.length) { buf.push(lines[i]); i++; }
    const p = el("p");
    buf.forEach((b, k) => { if (k) p.appendChild(document.createElement("br")); mdInline(p, b); });
    root.appendChild(p);
  }
  return root;
}

// 數學式排在一起比對：公式裡的*與_不是強調
const MD_INLINE_RX = /`([^`]+)`|\*\*(.+?)\*\*|__(.+?)__|(^|[^\w*])\*(?!\s)([^*\n]+?)\*(?![\w*])|(^|[^\w_])_(?!\s)([^_\n]+?)_(?![\w_])|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)|\[(\d{1,3})\]/.source + "|" + MATH_RX;
function mdInline(node, text) {
  // 依序找最先出現的記號：`程式碼`、**粗體**、*斜體*／_斜體_、[文字](網址)、[出處編號]、數學式
  // 不用 lookbehind（macOS 12 的 WebView 不支援，整支程式會載不起來）：斜體前面那個字元另外抓出來原樣放回
  const rx = new RegExp(MD_INLINE_RX, "g");
  let last = 0, mt;
  while ((mt = rx.exec(text))) {
    if (mt.index > last) node.appendChild(document.createTextNode(text.slice(last, mt.index)));
    if (mt[1] != null) node.appendChild(el("code", null, mt[1]));
    else if (mt[2] != null || mt[3] != null) node.appendChild(mdInline(el("strong"), mt[2] ?? mt[3]));
    else if (mt[5] != null || mt[7] != null) {
      const pre = mt[4] ?? mt[6];
      if (pre) node.appendChild(document.createTextNode(pre));
      node.appendChild(mdInline(el("em"), mt[5] ?? mt[7]));
    } else if (mt[10] != null) {
      const c = MD_CITES?.get(Number(mt[10]));
      node.appendChild(c ? citeMark(c) : document.createTextNode(mt[0]));
    } else if (mt[11] != null || mt[14] != null) node.appendChild(mathNode(mt[11] ?? mt[14], false));
    else if (mt[12] != null || mt[13] != null) node.appendChild(mathNode(mt[12] ?? mt[13], true));
    else {
      const a = el("a", null, mt[8]);
      a.href = mt[9];
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      node.appendChild(a);
    }
    last = rx.lastIndex;
  }
  if (last < text.length) node.appendChild(document.createTextNode(text.slice(last)));
  return node;
}

function codeBlock(lang, code, open) {
  const w = el("div", "code-block");
  const h = el("div", "code-head");
  const isHtml = lang === "html" || /^\s*<!doctype html|^\s*<html/i.test(code);
  const isSvg = !isHtml && (lang === "svg" || /^\s*(<\?xml[^>]*>\s*)?<svg[\s>]/i.test(code));
  h.appendChild(el("span", "mono small", lang || "程式碼"));
  h.appendChild(el("span", "spacer"));
  if (!open) {
    const cp = el("button", "btn sm", "複製");
    cp.onclick = () => copyText(code);
    const dl = el("button", "btn sm", isHtml ? "下載 .html" : isSvg ? "下載 .svg" : "下載");
    dl.onclick = () => download(`${isHtml ? "page" : isSvg ? "image" : "code"}-${fileStamp()}.${isHtml ? "html" : isSvg ? "svg" : extOf(lang)}`, code,
      (isHtml ? "text/html" : isSvg ? "image/svg+xml" : "text/plain") + ";charset=utf-8");
    h.append(cp, dl);
    if (isHtml || isSvg) {
      const pv = el("button", "btn sm primary", isSvg ? "預覽圖形" : "執行預覽");
      // SVG 包在置中的空白頁裡給同一個沙盒預覽（拿不到主控台的登入）
      pv.onclick = () => openPreview(isSvg ? `<!doctype html><meta charset="utf-8"><body style="margin:0;min-height:100vh;display:grid;place-items:center;background:#fff">${code}</body>` : code);
      h.appendChild(pv);
    }
  } else h.appendChild(el("span", "small muted", "產生中…"));
  const pre = el("pre", "mono");
  // 產生中每0.12秒重畫一次：只在寫完時上色一次，長程式碼才不會卡
  if (open) pre.textContent = code;
  else HL.paint(pre, code, lang);
  w.append(h, pre);
  return w;
}

const EXT_OF = { svg: "svg", html: "html", htm: "html", xml: "xml", python: "py", py: "py", javascript: "js", js: "js", jsx: "jsx", mjs: "mjs",
  typescript: "ts", ts: "ts", tsx: "tsx", vue: "vue", bash: "sh", sh: "sh", shell: "sh", zsh: "sh", powershell: "ps1", ps1: "ps1", pwsh: "ps1",
  bat: "bat", cmd: "bat", batch: "bat", css: "css", scss: "scss", json: "json", yaml: "yml", yml: "yml", toml: "toml", ini: "ini", sql: "sql",
  go: "go", rust: "rs", rs: "rs", java: "java", kotlin: "kt", kt: "kt", swift: "swift", c: "c", h: "h", cpp: "cpp", "c++": "cpp", cs: "cs",
  csharp: "cs", php: "php", ruby: "rb", rb: "rb", lua: "lua", r: "r", perl: "pl", dart: "dart", scala: "scala", markdown: "md", md: "md",
  dockerfile: "Dockerfile", makefile: "mk", csv: "csv", tex: "tex", latex: "tex" };
const extOf = (lang) => EXT_OF[String(lang || "").toLowerCase()] || "txt";
// 檔名帶時間：同一段對話下載好幾次不會一直覆蓋成同一個code.py
const fileStamp = () => { const d = new Date(), p = (x) => String(x).padStart(2, "0"); return `${d.getFullYear()}${p(d.getMonth() + 1)}${p(d.getDate())}-${p(d.getHours())}${p(d.getMinutes())}${p(d.getSeconds())}`; };

// 預覽：HTML 交給主控台存一份，回一個沙盒網址（不透明來源、30 分鐘過期），用全螢幕框架開
async function openPreview(html) {
  let r;
  try { r = await api("/api/preview", { method: "POST", body: { html } }); } catch (ex) { toast("預覽失敗：" + ex.message, "bad"); return; }
  const ov = el("div", "preview-ov");
  const bar = el("div", "preview-bar");
  bar.appendChild(el("span", "small", "執行預覽・在沙盒裡執行，拿不到主控台的登入；按 Esc 關閉"));
  bar.appendChild(el("span", "spacer"));
  const tab = el("a", "btn sm", "開新分頁");
  tab.href = r.url;
  tab.target = "_blank";
  tab.rel = "noopener";
  const reload = el("button", "btn sm", "重新整理");
  reload.title = "重新執行這段程式（例：動畫、遊戲從頭開始）";
  const fs = el("button", "btn sm", "全螢幕");
  fs.hidden = !document.fullscreenEnabled;
  const close = el("button", "btn sm primary", "關閉");
  bar.append(reload, fs, tab, close);
  const fr = el("iframe", "preview-frame");
  fr.setAttribute("sandbox", "allow-scripts allow-forms allow-modals allow-popups");
  fr.setAttribute("allowfullscreen", "");
  fr.src = r.url;
  ov.append(bar, fr);
  // 沙盒框架是不透明來源，碰不到它的location：換掉src才會重新載入
  reload.onclick = () => { fr.src = "about:blank"; setTimeout(() => { fr.src = r.url; }, 30); };
  fs.onclick = () => (document.fullscreenElement ? document.exitFullscreen() : ov.requestFullscreen()).catch((ex) => toast(ex.message, "bad"));
  const onFs = () => { fs.textContent = document.fullscreenElement === ov ? "離開全螢幕" : "全螢幕"; };
  document.addEventListener("fullscreenchange", onFs);
  const done = () => {
    if (document.fullscreenElement === ov) document.exitFullscreen().catch(() => {});
    ov.remove(); document.removeEventListener("keydown", esc); document.removeEventListener("fullscreenchange", onFs);
  };
  const esc = (e) => { if (e.key === "Escape") done(); };
  close.onclick = done;
  document.addEventListener("keydown", esc);
  document.body.appendChild(ov);
}

/* ================================================================ Agent
   交給 Agent 一件事：它在這台機器的工作資料夾裡規劃、建檔、寫程式、跑指令。每條指令都要人按允許
   （可以勾「這個任務之後不再問」）。檔案只能動工作資料夾裡的；指令在這台以代理的身分執行。 */

// 資料夾瀏覽器：只列子資料夾（不列檔案），不能選的標出原因；選好就連結給 Agent 用
// 資料夾瀏覽器。opts.kind="models"：挑一個放著模型檔的資料夾加進模型庫（只讀）；沒給＝Agent 工作資料夾
// opts.kind="comfy"：挑ComfyUI的根目錄或models資料夾，選好交給 done 存（這裡不呼叫API）
function openFolderBrowser(n, done, opts = {}) {
  const models = opts.kind === "models";
  const comfyDir = opts.kind === "comfy";
  const d = el("div", "fb");
  const head = el("div", "fb-head");
  const list = el("div", "fb-list scrollbox");
  const err = el("div");
  d.append(head, list, err);
  const ov = modal({ title: comfyDir ? "選這台的ComfyUI資料夾（根目錄或models）" : models ? "選這台放著模型檔的資料夾" : "選這台的一個資料夾給 Agent 用",
    bodyNode: d, hasInput: true });
  ov.querySelector(".modal").classList.add("wide");
  let cur = null;
  const pick = el("button", "btn primary", "用這個資料夾");
  ov.querySelector(".actions").appendChild(pick);
  const go2 = async (path) => {
    loading(list);
    let r;
    try { r = await api(`/api/node/${n.id}/${comfyDir ? "comfy" : models ? "library" : "agent"}/browse?path=${encodeURIComponent(path || "")}`); } catch (ex) { errNote(list, ex.message); return; }
    cur = r;
    head.textContent = "";
    const roots = el("div", "chips");
    r.roots.forEach((x) => { const b = el("button", "chip-btn", x.name); b.onclick = () => go2(x.path); roots.appendChild(b); });
    head.append(roots, el("div", "mono small fb-path", r.path));
    if (r.why) head.appendChild(el("p", "small warn-t", `這個資料夾不能用：${r.why}`));
    pick.disabled = !r.ok;
    list.textContent = "";
    if (r.parent) { const up = el("button", "fb-row", "↑ 上一層"); up.onclick = () => go2(r.parent); list.appendChild(up); }
    if (!r.dirs.length) list.appendChild(el("p", "small muted", "這裡沒有子資料夾。"));
    r.dirs.forEach((x) => {
      const b = el("button", "fb-row" + (x.ok ? "" : " fb-no"), x.name);
      if (!x.ok) b.title = x.why;
      b.onclick = () => go2(x.path);
      list.appendChild(b);
    });
  };
  pick.onclick = async () => {
    if (!cur?.ok) return;
    if (comfyDir) { ov.remove(); done(cur.path); return; }
    let r;
    try {
      r = models ? await api(`/api/node/${n.id}/library/dirs`, { method: "POST", body: { add: cur.path } })
        : await api(`/api/node/${n.id}/agent/folders/link`, { method: "POST", body: { path: cur.path } });
    } catch (ex) { errNote(err, ex.message); return; }
    ov.remove();
    toast(models ? `已加入：${cur.path}` : `已連結：${r.name}`, "ok");
    done(models ? cur.path : r.name);
  };
  go2("");
}

// Agent能用的模型：這台正在跑的對話模型，加上設好金鑰的第三方服務
function agentModels(n) {
  const out = llmSlots(n).filter((s) => s.busy && s.unit && s.port).map((s) => [`slot:${n.id}:${s.id}`, `${s.model || s.role}（本機）`]);
  (S.providers || []).filter((p) => p.key_set).forEach((p) => provPicks(p).forEach((m) =>
    out.push([`prov:${p.id}:${encodeURIComponent(m.id)}`, `${provName(p, m.id)}（${originText({ ...p, model: m.id })}）`])));
  return out;
}

// 選單的值（slot:機器:欄位 或 prov:服務）→ 送給伺服器的模型
function modelOf(v) {
  const [kind, a, b] = v.split(":");
  return kind === "slot" ? { kind: "local", node: a, slot: b } : { kind: "provider", id: a };
}
async function needProviders() {
  if (!S.providers) { try { S.providers = usableProviders(await api("/api/providers")); } catch (_) { S.providers = []; } }
}

function confirmTaskDelete() {
  modal({
    title: "刪除這個任務", danger: true, confirmText: "刪除", hasInput: false,
    bodyNode: el("p", "small", "任務的計畫、步驟紀錄與改動清單會一起刪除，刪了就找不回來；工作資料夾裡的檔案不會動。"),
    onConfirm: async () => {
      try { await api(`/api/agent/tasks/${S.agentTask}/delete`, { method: "POST", body: {} }); } catch (ex) { toast(ex.message, "bad"); return; }
      toast("已刪除任務", "ok");
      S.agentTask = "";
      viewAgent();
    },
  });
}
async function viewAgent() {
  const main = $("#main");
  const v = S.view;
  const n = curNode();
  main.textContent = "";
  const wrap = el("div", "wrap");
  main.appendChild(wrap);
  if (!n || !n.online) { wrap.appendChild(el("p", "note warn", n ? `${n.name} 連不上。` : "還沒有機器。")); return; }
  await needProviders();
  let folders;
  try { folders = await api(`/api/node/${n.id}/agent/folders`); } catch (ex) {
    if (S.view !== v) return;
    const c = card("Agent 還沒在這台開啟");
    if (!isAdmin()) {
      c.appendChild(el("p", "note", "管理員還沒在這台打開 Agent。需要用的話請找管理員。"));
      wrap.appendChild(c);
      return;
    }
    c.appendChild(el("p", "small muted", "Agent 會在這台機器上建檔、跑指令。為了安全，每台預設關閉，要管理者在「這台的設定」打開；"
      + "打開後檔案只能動工作資料夾裡面（~/xconsole-agent/ 底下的，或你連結進來的資料夾），每條指令都要人按允許。"));
    c.appendChild(el("p", "note", ex.message));
    const b = el("button", "btn primary", "到這台的設定開啟");
    b.onclick = () => openMachineSettings(n.id);
    c.appendChild(b);
    wrap.appendChild(c);
    return;
  }
  if (S.view !== v) return;
  let tasks = [], lib = null;
  try { tasks = (await api("/api/agent/tasks")).items || []; } catch (_) { /* 沒有就從頭開始 */ }
  try { lib = await agentLib(); } catch (_) { /* 拿不到範本與專家，照樣能自己交代 */ }
  if (S.view !== v) return;

  let models = agentModels(n);

  const grid = el("div", "agent-grid");
  const mainC = el("section", "card agent-main");
  const side = el("aside", "card agent-side");
  grid.append(mainC, side);
  wrap.appendChild(grid);
  paneResizer(grid, { name: "--agent-side", key: "xconsole-agent-side", def: 320, min: 240, max: 560, edge: "right", label: "調整任務清單欄寬" });

  // cur＝畫面上這件任務最新的狀態（輪詢時換掉）；選了任務就沿用它的工作資料夾，追問才接得上
  let cur = tasks.find((t) => t.id === S.agentTask) || null;
  if (cur) S.agentFolder = cur.folder;
  const bar = el("div", "chat-bar");
  const mSel = selectInput(models.length ? models : [["", "沒有可用的模型"]], S.agentModel || models[0]?.[0]);
  const fSel = selectInput([["", "選擇工作資料夾…"], ...(folders.folders || []).map((f) => [f.name,
    f.linked ? `${f.name}（連結：${f.path}${f.broken ? "・不能用了" : ""}）` : `${f.name}（${f.files} 個檔案）`])], S.agentFolder || "");
  const newF = el("button", "btn sm", "新增資料夾");
  const linkF = el("button", "btn sm", "連結這台的資料夾");
  linkF.title = "選這台上已經有的資料夾（例：專案原始碼）給 Agent 用；系統資料夾、家目錄本身、.ssh 這類設定夾不能選";
  linkF.onclick = () => openFolderBrowser(n, (name) => { S.agentFolder = name; viewAgent(); });
  const taskLabel = (t) => `${(t.prompt || t.id).slice(0, 20)}（${TASK_STATE[t.state] || t.state}${t.turns > 1 ? `・${t.turns}輪` : ""}）`;
  // 做過的任務照工作資料夾分組，最近做的資料夾在前
  const taskSel = el("select");
  taskSel.setAttribute("aria-label", "做過的任務");
  const folderLabel = (t) => (multiNode() ? `${S.fleet.nodes.find((x) => x.id === t.node)?.name || t.node}・${t.folder}` : t.folder);
  const addTask = (t, first) => {
    const key = `${t.node}/${t.folder}`, o = new Option(taskLabel(t), t.id);
    let g = [...taskSel.querySelectorAll("optgroup")].find((x) => x.dataset.key === key);
    o.dataset.i18nSkip = "";
    if (!g) {
      g = el("optgroup");
      g.dataset.key = key;
      g.dataset.i18nSkip = "";
      g.label = folderLabel(t);
      taskSel.insertBefore(g, first ? taskSel.children[1] || null : null);
    }
    g.insertBefore(o, first ? g.firstChild : null);
  };
  taskSel.appendChild(new Option("新任務", ""));
  tasks.forEach((t) => addTask(t));
  taskSel.value = cur ? cur.id : "";
  const expT = el("button", "btn sm", "匯出");
  expT.title = "把這件任務的交代、過程與結論存成一個Markdown檔（金鑰這類機密會遮掉）";
  expT.onclick = (_e) => exportText(`/api/agent/tasks/${cur.id}/export`, `Agent紀錄-${cur.folder}-${(cur.prompt || "").slice(0, 20)}`);
  const whoSel = el("select");
  whoSel.setAttribute("aria-label", "交給誰做");
  whoSel.title = "專家照自己的做事方式、用自己那幾樣工具；團隊是幾位輪流做，再合成一份";
  if (cur) S.agentWho = cur.who ? whoKey(cur.who.kind, cur.who.id) : "";
  fillWho(whoSel, lib, S.agentWho, cur?.who?.name);
  whoSel.onchange = (e) => { S.agentWho = e.target.value; controls(); };
  const delT = el("button", "btn sm danger", "刪除任務");
  delT.title = "刪除這個任務的計畫與步驟紀錄；工作資料夾裡的檔案不會動";
  delT.onclick = (_e) => confirmTaskDelete();
  const opts = el("div", "agent-opts");
  opts.append(mSel, fSel, whoSel);
  bar.append(newF, ...(isAdmin() ? [linkF] : []), el("span", "spacer"), taskSel, expT, delT);
  mainC.append(opts, bar);
  const noModel = el("div", "note warn agent-nomodel");
  noModel.appendChild(el("span", null, "還沒有模型可以用：到「模型 › 執行模型」啟動一顆，或請管理者在「設定 › 第三方 API」加一個服務。模型啟動好之後這裡會自動出現。"));
  const goRun = el("button", "btn sm primary", "去執行");
  goRun.onclick = () => go("run");
  noModel.appendChild(goRun);
  noModel.hidden = models.length > 0;
  mainC.appendChild(noModel);
  mSel.onchange = (e) => { S.agentModel = e.target.value; syncThink(); };
  // 頁面開著時模型才啟動好（或停掉）：自動更新只換選單的內容，選好的那顆還在就保留
  S.live = () => {
    const now = agentModels(curNode());
    if (now.map((x) => x.join("\t")).join("\n") === models.map((x) => x.join("\t")).join("\n")) return;
    const keep = mSel.value;
    models = now;
    mSel.replaceChildren(...(now.length ? now : [["", "沒有可用的模型"]]).map(([val, t]) => new Option(t, val)));
    mSel.value = now.some(([val]) => val === keep) ? keep : now[0]?.[0] || "";
    noModel.hidden = now.length > 0;
    syncThink();
  };
  fSel.onchange = (e) => {
    S.agentFolder = e.target.value;
    if (!cur) seen.treeData = [];
    drawSide(cur);
    controls();
    if (!cur) refreshTree();
  };
  taskSel.onchange = (e) => { S.agentTask = e.target.value; viewAgent(); };
  newF.onclick = () => {
    const d = el("div");
    const inp = textInput("");
    inp.placeholder = "例：port-morrow-game";
    d.appendChild(fieldBox("資料夾名稱", inp, "英數、連字號、底線；會建在 ~/xconsole-agent/ 底下"));
    const er = el("div");
    d.appendChild(er);
    const ov = modal({ title: "新增工作資料夾", bodyNode: d, hasInput: true });
    formButton(ov, "建立", "primary", async () => {
      try { await api(`/api/node/${n.id}/agent/folders/create`, { method: "POST", body: { name: inp.value.trim() } }); }
      catch (ex) { errNote(er, ex.message); return; }
      ov.remove();
      S.agentFolder = inp.value.trim();
      S.agentTask = "";
      viewAgent();
    });
  };

  const logBox = el("div", "agent-log");
  mainC.appendChild(logBox);
  // 即時狀態列：在想、在寫哪個檔（產生了多少）、在執行指令；用時每秒走，其他跟著輪詢換字，不重畫
  const liveBar = el("div", "agent-live");
  const liveLbl = el("span", "agent-live-label");
  const liveMeta = el("span", "agent-live-meta");
  liveBar.append(el("span", "agent-live-spin"), liveLbl, liveMeta);
  liveBar.hidden = true;
  mainC.appendChild(liveBar);
  // 串流中的回答與思考過程：固定在紀錄最後一格，新的步驟插在它前面
  const streamBox = el("div", "agent-stream");
  const thinkD = el("details", "agent-think");
  const thinkPre = el("pre", "mono small");
  thinkD.append(el("summary", "small", "思考過程"), thinkPre);
  const streamTxt = el("div", "msg assistant agent-stream-text");
  streamBox.append(thinkD, streamTxt);
  streamBox.hidden = true;
  const inputRow = el("div", "chat-input");
  const ta = el("textarea");
  // 打到一半的字與選好的附件跟著這個分頁走：切去別頁再回來還在，送出才清掉
  if (S.agentDraft?.user !== S.me?.user) S.agentDraft = { user: S.me?.user, text: "", att: [] };
  const draft = S.agentDraft;
  // 範本有好幾行，輸入框跟著長高，最多九行
  const fit = () => { ta.rows = Math.max(2, Math.min(9, draft.text.split("\n").reduce((a, line) => a + Math.ceil((line.length + 1) / 44), 0))); };
  const setInput = (text) => { ta.value = draft.text = text; fit(); };
  setInput(draft.text);
  ta.addEventListener("input", (_e) => { draft.text = ta.value; fit(); });
  // 權限模式、技能、專案記憶與斜線指令（agentkit.js）
  const kit = agentKit(n, { folder: () => fSel.value, live: () => isLive(cur), input: ta, onMode: () => controls(),
    run: (cmd) => { setInput(cmd); send.click(); } });
  opts.appendChild(kit.modeSel);
  bar.insertBefore(kit.skillsBtn, bar.querySelector(".spacer"));
  kit.loadSkills();
  const stopB = el("button", "btn sm danger", "停止");
  stopB.hidden = true;
  const newT = el("button", "btn sm", "開新任務");
  newT.title = "不接前面的任務，從頭交代一件新的事";
  newT.onclick = () => { S.agentTask = ""; viewAgent(); };
  const send = el("button", "btn primary", "交給Agent");
  const hint = el("span", "small muted");
  const tools = el("div", "chat-tools"), sendRow = el("span", "agent-send");
  sendRow.append(stopB, newT, send);
  // 附件：按鈕、拖檔進輸入區、在輸入框貼上截圖都走同一條路；送出時才上傳到工作資料夾的uploads/
  const attach = el("input");
  attach.type = "file";
  attach.multiple = true;
  attach.hidden = true;
  const attBtn = el("button", "btn sm", "附件");
  attBtn.title = "附圖片或文件給Agent（也可以拖進來、在輸入框貼上截圖）；送出時放進工作資料夾的uploads/，Agent會知道檔案在哪";
  attBtn.onclick = () => attach.click();
  attach.onchange = (e) => { const files = [...e.currentTarget.files]; e.currentTarget.value = ""; addFiles(files); };
  if (cur) S.agentMedia = !!cur.media;
  const mediaB = el("button", "btn sm toggle", "畫圖／影片");
  mediaB.title = "打開後，Agent可以用這台的畫圖與影片模型產生配圖、短影片，放進工作資料夾（同樣要過記憶體檢查）";
  mediaB.setAttribute("aria-pressed", String(!!S.agentMedia));
  mediaB.onclick = () => { S.agentMedia = !S.agentMedia; mediaB.setAttribute("aria-pressed", String(S.agentMedia)); };
  if (cur) { S.agentKbs = cur.kbs || []; S.agentThink = cur.think || ""; }
  const kbB = el("button", "btn sm toggle", "知識庫");
  kbB.setAttribute("aria-haspopup", "true");
  kbB.title = "勾選Agent可以查的知識庫：它會自己決定什麼時候查，用到的地方附出處";
  const setKbs = (ids) => {
    S.agentKbs = ids;
    kbB.textContent = ids.length ? `知識庫（${ids.length}）` : "知識庫";
    kbB.setAttribute("aria-pressed", String(ids.length > 0));
  };
  setKbs(S.agentKbs || []);
  kbB.onclick = () => openKbMenu(kbB, S.agentKbs, setKbs);
  const thinkS = el("select", "chat-think");
  thinkS.setAttribute("aria-label", "思考強度");
  thinkS.title = "越高想得越久，難的工作做得比較好，也比較慢；自動＝照模型自己的設定";
  thinkS.onchange = (e) => { S.agentThink = e.target.value; };
  function syncThink() {
    const s = llmSlots(curNode()).find((x) => mSel.value === `slot:${n.id}:${x.id}`);
    const opts = s ? thinkOptions(s) : mSel.value.startsWith("prov:") ? THINK_ALL : [];
    thinkS.replaceChildren(...opts.map((k) => new Option(`思考：${THINK_ZH[k]}`, k)));
    thinkS.hidden = !opts.length;
    thinkS.value = opts.includes(S.agentThink) ? S.agentThink : "";
  }
  syncThink();
  const attRow = el("div", "chat-docs");
  attRow.hidden = true;
  const insRow = el("div", "chat-docs agent-inserts");
  insRow.hidden = true;
  const mic = voiceButton(ta);
  tools.append(attach, attBtn, kbB, mediaB, thinkS, ...(mic ? [mic] : []), hint, sendRow);
  inputRow.append(kit.slashMenu, insRow, attRow, ta, tools);
  mainC.appendChild(inputRow);

  let att = draft.att;
  const drawAtt = () => {
    attRow.textContent = "";
    att.forEach((a, i) => {
      const c = el("span", "chat-doc", `${a.name}・${fmtBytes(a.size)}`);
      const x = el("button", null, "×");
      x.setAttribute("aria-label", `拿掉${a.name}`);
      x.onclick = () => { att.splice(i, 1); drawAtt(); };
      c.appendChild(x);
      attRow.appendChild(c);
    });
    attRow.hidden = !att.length;
  };
  const addFiles = (files) => {
    if (isLive(cur)) { toast("任務進行中只能補充文字；附件請等這一輪做完再附", "bad"); return; }
    for (const f of files) {
      if (att.length >= AGENT_ATTACH_MAX) { toast(`一次最多附${AGENT_ATTACH_MAX}個檔案`, "bad"); break; }
      if (f.size > AGENT_ATTACH_MB * 1048576) { toast(`${f.name}超過${AGENT_ATTACH_MB} MB`, "bad"); continue; }
      if (!f.size) { toast(`${f.name}是空的`, "bad"); continue; }
      att.push({ name: f.name, size: f.size, file: f });
    }
    drawAtt();
  };
  drawAtt();
  dropTarget("附到這個Agent任務", (files) => addFiles(files));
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
    const stamp = new Date().toTimeString().slice(0, 8).replace(/:/g, "");
    addFiles(files.map((f, i) => (f.name && f.name !== "image.png" ? f : new File([f], `截圖${stamp}${i ? "-" + (i + 1) : ""}.png`, { type: f.type }))));
  });
  // 上傳過的留著路徑：開任務失敗再按一次不會重傳一份
  const uploadAtt = async (folder) => {
    for (const a of att) {
      if (a.path) continue;
      const r = await api(`/api/node/${n.id}/agent/upload`, { method: "POST", body: { folder, name: a.name, b64: await readB64(a.file) } });
      a.path = r.path;
    }
    return att.map((a) => ({ path: a.path, name: a.name, size: a.size }));
  };

  // 進行中排隊的補充：只在清單變了才重畫，撤回的話放回輸入框
  let insKey = "";
  const drawInserts = (t) => {
    const list = isLive(t) ? t.inserts || [] : [];
    const k = list.map((x) => x.id).join(",");
    if (k === insKey) return;
    insKey = k;
    insRow.textContent = "";
    insRow.hidden = !list.length;
    if (!list.length) return;
    insRow.appendChild(el("span", "small muted", "排隊中的補充（Agent做完這一步就會看到）："));
    list.forEach((x) => {
      const c = el("span", "chat-doc", x.text.length > 60 ? x.text.slice(0, 60) + "…" : x.text);
      c.title = x.text;
      const b = el("button", null, "撤回");
      b.setAttribute("aria-label", "撤回這條補充");
      b.onclick = async () => {
        let r;
        try { r = await api(`/api/agent/tasks/${t.id}/withdraw`, { method: "POST", body: { id: x.id } }); } catch (ex) { toast(ex.message, "bad"); return; }
        if (!ta.value.trim()) setInput(r.text);
        if (cur) cur.inserts = (cur.inserts || []).filter((y) => y.id !== x.id);
        drawInserts(cur);
      };
      c.appendChild(b);
      insRow.appendChild(c);
    });
  };
  // 按停止或這一輪結束時還沒交給Agent的補充：放回輸入框（同一件同一輪只放一次）
  let restored = "";
  const restoreLeft = (t, left) => {
    const key = `${t.id}:${t.turns || 1}`;
    if (!left?.length || restored === key) return;
    restored = key;
    if (ta.value.trim()) return;
    setInput(left.join("\n"));
    toast("還沒交給Agent的補充已放回輸入框", "ok");
  };

  const setText = (node, s) => { if (node.textContent !== s) node.textContent = s; };
  const isLive = (t) => !!t && (t.state === "running" || t.state === "waiting_approval");
  const canFollow = () => !!cur && !isLive(cur) && cur.user === S.me?.user && cur.folder === fSel.value;
  const baseHint = isAdmin() ? "檔案只能動工作資料夾裡的；每條指令都會先問你"
    : "檔案只能動你自己的工作資料夾；你的帳號不能執行指令，需要執行的地方Agent會寫給你自己跑";
  const controls = () => {
    const live = isLive(cur);
    const fu = canFollow();
    const mine = !!cur && cur.user === S.me?.user;
    stopB.hidden = !live;
    send.disabled = live && !mine;
    kit.modeSel.disabled = whoSel.disabled = live;
    attBtn.disabled = live;
    mediaB.disabled = live || kit.modeSel.value === "read";
    kbB.disabled = thinkS.disabled = live;
    newT.hidden = !cur || live;
    delT.hidden = !cur || live || !mine;
    expT.hidden = !cur || !mine;
    setText(send, live ? "補充" : fu ? "接著交代" : "交給Agent");
    const sys = typeof chatDefaults === "function" ? (chatDefaults().system || "").trim() : "";
    const who = whoOf(lib, whoSel.value);
    setText(hint, live ? "任務進行中：送出的話排在下一步之前交給Agent，交出去之前可以撤回"
      : (who ? whoNote(lib, who) : fu ? "會接在這件任務後面：Agent看得到前面的交代、做過的操作與結論"
        : kit.modeSel.value === "read" ? AGENT_MODE_NOTE.read : baseHint) + (sys ? "；會一起帶上對話設定的系統提示詞" : ""));
    ta.placeholder = live ? "補充要求：例「標題改成藍色」「先不要動資料庫」（Enter送出）"
      : fu ? "接著交代：要改哪裡、再加什麼（Enter送出，Shift+Enter換行，打/看指令）"
      : "描述要做的事，越具體越好；可以附圖片或文件（Enter送出，Shift+Enter換行，打/看指令）";
  };

  const planBox = el("div");
  const filesBox = el("div");
  const treeBox = el("div");
  const planCount = el("span", "plan-count");
  const planH = el("h4", "pick-h", "計畫");
  planH.appendChild(planCount);
  const bg = bgBox();
  side.append(planH, planBox, bg.head, bg.box, el("h4", "pick-h", "改動的檔案"), filesBox, kit.memHead, kit.memBox, el("h4", "pick-h", "工作資料夾"), treeBox);
  // 輪詢每秒來一次：只換有變的那幾列，進行中那一項的轉圈動畫不重播；檔案樹沒變伺服器就不再送
  const seen = { files: null, tree: null, treeData: [], treeRev: null };
  const drawPlan = (plan) => {
    const done = plan.filter((x) => x.status === "done").length;
    const cnt = plan.length ? `${done}/${plan.length}` : "";
    if (planCount.textContent !== cnt) planCount.textContent = cnt;
    if (!plan.length) {
      if (!planBox.querySelector("p")) { planBox.textContent = ""; planBox.appendChild(el("p", "small muted", "Agent開始做事後，計畫會顯示在這裡")); }
      return;
    }
    planBox.querySelector("p")?.remove();
    const rows = [...planBox.children];
    plan.forEach((x, i) => {
      const cls = "plan-item " + (x.status || "");
      let r = rows[i];
      if (!r) { r = el("div", cls, x.text); planBox.appendChild(r); return; }
      if (r.className !== cls) r.className = cls;
      if (r.textContent !== x.text) r.textContent = x.text;
    });
    rows.slice(plan.length).forEach((r) => r.remove());
  };
  const drawSide = (t) => {
    drawPlan(t?.plan || []);
    bg.paint(t);
    kit.loadMem();
    const files = t?.files || [];
    if (t && "tree" in t) { seen.treeData = t.tree || []; seen.treeRev = t.tree_rev; }
    const fi = (folders.folders || []).find((f) => f.name === fSel.value);
    const fk = JSON.stringify(files);
    const tk = JSON.stringify([seen.treeData, fSel.value, fi?.path]);
    if (seen.files !== fk) {
      seen.files = fk;
      filesBox.textContent = "";
      drawFiles(files);
      if (files.some((f) => /^agents?\.md$/i.test(f.path))) kit.loadMem(true);       // Agent寫了專案記憶：側欄跟著換
    }
    if (seen.tree !== tk) { seen.tree = tk; treeBox.textContent = ""; drawTree(seen.treeData, fi); }
  };
  const drawFiles = (files) => {
    if (!files.length) filesBox.appendChild(el("p", "small muted", "還沒有改動"));
    files.forEach((f) => {
      const r = el("div", "file-row");
      const [label, tone] = FILE_ACTION[f.action] || FILE_ACTION.modified;
      const gone = f.action === "deleted";
      const name = gone ? el("span", "mono small file-gone", f.path) : el("button", "link-btn mono small file-open", f.path);
      if (!gone) {
        name.title = folders.can_open ? "在這台用預設程式打開（會執行的檔案改成打開所在的資料夾）" : "在網頁上看內容";
        name.onclick = () => openFile(f.path, f.action === "mkdir");
      }
      r.append(el("span", "chip " + tone, label), name);
      filesBox.appendChild(r);
    });
  };
  const openFile = async (path, dir) => {
    if (!cur) return;
    if (folders.can_open) {
      try {
        const r = await api(`/api/agent/tasks/${cur.id}/open`, { method: "POST", body: { path } });
        toast(r.folder ? "這種檔案不直接打開，已打開它所在的資料夾" : "已在這台打開", "ok");
      } catch (ex) { toast(ex.message, "bad"); }
      return;
    }
    if (dir) { toast("資料夾要到那台機器上看；右邊的工作資料夾清單列得到裡面的檔案", "warn"); return; }
    agentPreviewFile(n, cur.folder, path);
  };
  const folderPath = (fi) => (fi?.linked ? fi.path : folders.root
    ? folders.root + (folders.root.includes("\\") ? "\\" : "/") + fSel.value : `~/xconsole-agent/${fSel.value}`);
  const refreshTree = async () => {
    if (!fSel.value) return;
    let r;
    try { r = await api(`/api/node/${n.id}/agent/fs/list`, { method: "POST", body: { folder: fSel.value } }); } catch (ex) { toast(ex.message, "bad"); return; }
    seen.treeData = (r.files || []).map((x) => ({ path: x.path, dir: x.dir, size: x.size }));
    const fi = (folders.folders || []).find((f) => f.name === fSel.value);
    seen.tree = JSON.stringify([seen.treeData, fSel.value, fi?.path]);
    treeBox.textContent = "";
    drawTree(seen.treeData, fi);
  };
  const drawTree = (tree, fi) => {
    if (!fSel.value) treeBox.appendChild(el("p", "small muted", "還沒選資料夾"));
    else {
      const where = folderPath(fi);
      const row = el("div", "folder-path");
      // 看網頁的人就坐在那台：路徑是一顆按鈕，按了用檔案總管打開；否則只給路徑與複製
      const p = folders.can_open ? el("button", "link-btn mono small", where) : el("span", "mono small", where);
      if (folders.can_open) {
        p.title = "用檔案總管打開這個資料夾";
        p.onclick = async () => {
          try { await api(`/api/node/${n.id}/agent/folder/open`, { method: "POST", body: { folder: fSel.value } }); toast("已在這台打開", "ok"); }
          catch (ex) { toast(ex.message, "bad"); }
        };
      }
      const cp = el("button", "link-btn", "複製路徑");
      cp.onclick = () => copyText(where);
      const rf = el("button", "link-btn", "重新整理");
      rf.title = "重新列出資料夾裡的檔案（自己放了檔案進去時）";
      rf.onclick = refreshTree;
      const ex = el("button", "link-btn", "匯出紀錄");
      ex.title = "把這個資料夾做過的每一件任務存成一個Markdown檔";
      ex.onclick = (_e) => exportText(`/api/agent/export?node=${encodeURIComponent(n.id)}&folder=${encodeURIComponent(fSel.value)}`, `Agent紀錄-${fSel.value}`);
      row.append(p, cp, rf, ex);
      treeBox.appendChild(row);
    }
    if (fi?.linked) {
      const un = el("button", "link-btn", "取消連結（資料夾本身不動）");
      un.onclick = async () => {
        try { await api(`/api/node/${n.id}/agent/folders/unlink`, { method: "POST", body: { name: fi.name } }); } catch (ex) { toast(ex.message, "bad"); return; }
        S.agentFolder = "";
        S.agentTask = "";
        viewAgent();
      };
      treeBox.appendChild(un);
    }
    if (tree.length) {
      const pre = el("pre", "mono small agent-tree");
      pre.textContent = tree.map((x) => (x.dir ? x.path + "/" : `${x.path}  (${x.size != null ? fmtBytes(x.size) : ""})`)).join("\n");
      treeBox.appendChild(pre);
    }
  };

  const empty = () => {
    logBox.textContent = "";
    const e = el("div", "chat-empty" + (lib ? " agent-empty" : ""));
    e.append(el("h3", null, "交給 Agent 一個任務"),
      el("p", "small muted", lib ? "挑一個範本，把【】裡的字換成你的，再按「交給Agent」；也可以直接在下面自己寫。"
        : "它會在工作資料夾裡自己規劃、建檔、寫程式、跑測試，直到完成；做完還可以接著交代要改的地方。"));
    if (lib) e.appendChild(templateBoard(lib, (t) => {
      setInput(t.prompt);
      whoSel.value = S.agentWho = whoOf(lib, t.who) ? t.who : "";
      kit.showMode(t.mode);
      controls();
      selectBlank(ta);
    }));
    logBox.appendChild(e);
  };

  // 即時狀態：文字跟著輪詢換，用時另由每秒的計時器往前走
  let clockAt = 0;
  const liveText = (t) => {
    const lv = t.live || {};
    if (t.state === "waiting_approval" || lv.phase === "approval") return lv.write ? `等你允許寫入${lv.write}` : lv.label ? `等你允許呼叫${lv.label}` : "等你允許執行指令";
    const p = lv.path || "";
    if (lv.phase === "writing") return `${lv.tool === "edit_file" ? "正在準備修改" : "正在寫"}${p}（已產生${fmtBytes(lv.bytes || 0)}）`;
    if (lv.phase === "calling") return lv.tool === "run_command" ? "正在準備要執行的指令" : lv.tool === "update_plan" ? "正在更新計畫"
      : lv.tool === "finish" ? "正在寫總結" : `正在準備${TOOL_ZH[lv.tool] || lv.tool || "下一步"}`;
    if (lv.who && lv.phase === "thinking") return `輪到「${lv.who}」，正在想`;
    if (lv.phase === "running") return `正在執行指令：${(lv.command || "").slice(0, 80)}`;
    if (lv.phase === "tool") return lv.label ? `正在呼叫${lv.label}` : `正在${TOOL_ZH[lv.tool] || lv.tool}${p}`;
    if (lv.phase === "media") return `${lv.tool === "generate_video" ? "正在產生影片" : "正在產生圖片"}：${lv.label || ""}`;
    if (lv.phase === "compacting") return "上下文快滿了，正在把較早的工作過程整理成摘要";
    if (lv.phase === "answering") return "正在回答";
    if (lv.phase === "working") return "正在處理模型的回覆";
    return "正在思考";
  };
  const drawClock = () => {
    if (!cur || !isLive(cur)) return;
    const sec = Math.max(0, Math.floor((cur.now || 0) - (cur.turn_started || 0) + (Date.now() - clockAt) / 1000));
    const tok = (cur.tokens?.in || 0) + (cur.tokens?.out || 0);
    setText(liveMeta, `用時${durText(sec)}・第${cur.steps || 0}/${cur.max_steps || 0}步` + (tok ? `・${int(tok)} tokens` : ""));
  };
  const clock = setInterval(() => { if (!liveBar.isConnected) { clearInterval(clock); return; } drawClock(); }, 1000);
  const drawLive = (t) => {
    const live = isLive(t);
    liveBar.hidden = !live;
    if (live) { setText(liveLbl, liveText(t)); drawClock(); }
    const lv = live ? t.live || {} : {};
    const text = lv.phase === "answering" ? lv.text || "" : "";
    const think = lv.reasoning || "";
    thinkD.hidden = !think;
    setText(thinkPre, think);
    streamTxt.hidden = !text;
    setText(streamTxt, text);
    streamBox.hidden = !text && !think;
  };

  let next = 0;
  let lastText = null;
  const paint = (t, fresh) => {
    const nearEnd = logBox.scrollHeight - logBox.scrollTop - logBox.clientHeight < 80;
    if (fresh) {
      kit.showMode(t.mode);
      logBox.textContent = "";
      next = 0;
      lastText = null;
      if (t.prompt) logBox.appendChild(agentEntry({ type: "user", text: t.prompt, files: t.attach }));
      logBox.appendChild(streamBox);
    }
    const from = t.log_from || 0;
    // 計畫與完成在右側面板與每一輪的總結看得到，不在步驟裡重複列
    (t.log || []).slice(Math.max(0, next - from)).forEach((x) => {
      if (x.type === "text") lastText = x.text;
      if (["update_plan", "finish"].includes(x.tool)) return;
      logBox.insertBefore(agentEntry(x), streamBox);
    });
    next = t.log_next ?? from + (t.log || []).length;
    // 能追問之前存的任務沒有「總結」這一筆：做完時照舊補在最後
    if (t.state === "done" && t.summary && (t.turns || 1) <= 1 && !logBox.querySelector(".agent-summary") && t.summary !== lastText) {
      logBox.insertBefore(agentEntry({ type: "summary", text: t.summary }), streamBox);
    }
    drawLive(t);
    drawInserts(t);
    if (!isLive(t)) restoreLeft(t, t.leftover);
    if (fresh || nearEnd) logBox.scrollTop = logBox.scrollHeight;
    drawSide(t);
    controls();
  };

  let watching = 0;
  const watch = (id, fresh) => {
    const me = ++watching;
    S.agentWatch = id;               // 全站的完成通知看到這件就不另外跳：這頁自己會說
    let asked = null;
    let sawLive = false;
    let first = fresh;
    const tick = async () => {
      if (!logBox.isConnected || me !== watching) return;
      let t;
      const q = first ? "" : `?since=${next}${seen.treeRev != null ? `&tree=${seen.treeRev}` : ""}`;
      try { t = await api(`/api/agent/tasks/${id}${q}`); } catch (ex) { toast(ex.message, "bad"); return; }
      if (me !== watching || !logBox.isConnected) return;
      cur = t;
      clockAt = Date.now();
      paint(t, first);
      first = false;
      const opt = [...taskSel.options].find((o) => o.value === t.id);
      if (opt) setText(opt, taskLabel(t));
      if (t.state === "waiting_approval" && t.pending && asked !== t.pending.id) {
        asked = t.pending.id;
        askApprove(t);
      }
      if (isLive(t)) { sawLive = true; setTimeout(tick, 1000); return; }
      if (t.notice) api("/api/agent/notices/ack", { method: "POST", body: { ids: [t.id] } }).catch(() => {});
      if (!sawLive) return;
      kit.loadMem(true);
      if (t.state === "done") toast("Agent完成了", "ok");
      else if (t.state === "failed") toast("Agent 停在錯誤：" + (t.error || ""), "bad");
    };
    tick();
  };

  const askApprove = (t) => {
    if (t.pending.tool === "mcp") { askMcp(t); return; }
    if (t.pending.tool === "browser") { askBrowser(t); return; }
    const p = t.pending;
    const write = p.tool === "write_file" || p.tool === "edit_file";
    const d = write ? writeAskBody(t.folder, p) : el("div");
    if (!write) {
      d.appendChild(el("p", "small", `Agent 想在 ~/xconsole-agent/${t.folder} 裡執行這條指令，請確認它是安全的再允許：`));
      const pre = el("pre", "mono code-pre");
      pre.textContent = p.command;
      d.appendChild(pre);
    }
    if (p.bg) d.appendChild(el("p", "small muted", "這條會在背景執行：Agent接著做別的事，任務結束時會一起停掉。"));
    if (p.by) d.appendChild(askedBy(p.by));
    if (t.pending.why) d.appendChild(el("p", "small muted", t.pending.why));
    const floor = t.pending.floor;
    const cb = el("input");
    cb.type = "checkbox";
    if (floor) d.appendChild(el("p", "floor-warn", `危險操作：每次都要你核准（${floor}）`));
    else {
      const r = el("label", "check-row");
      r.append(cb, document.createTextNode(" 這一輪之後的寫檔與指令不再詢問"));
      d.appendChild(r);
    }
    const title = floor ? "Agent 想執行一條危險指令" : p.tool === "write_file" ? "Agent 想寫入一個檔案"
      : p.tool === "edit_file" ? "Agent 想修改一個檔案" : p.bg ? "Agent 想在背景執行一條指令" : "Agent 想執行一條指令";
    const ov = modal({ title, bodyNode: d, hasInput: true });
    const answer = async (allow) => {
      ov.remove();
      try { await api(`/api/agent/tasks/${t.id}/approve`, { method: "POST", body: { allow, always: allow && !floor && cb.checked } }); }
      catch (ex) { toast(ex.message, "bad"); }
    };
    const actions = ov.querySelector(".actions");
    actions.textContent = "";
    const no = el("button", "btn", "拒絕");
    no.onclick = () => answer(false);
    const yes = el("button", "btn primary", "允許");
    yes.onclick = () => answer(true);
    actions.append(no, yes);
  };

  const askBrowser = (t) => {
    const p = t.pending, d = browserAskBody(p);
    if (p.by) d.appendChild(askedBy(p.by));
    const ov = modal({ title: BROWSER_ASK[p.need]?.[0] || "Agent想操作瀏覽器", bodyNode: d, hasInput: true });
    const answer = async (allow) => {
      ov.remove();
      try { await api(`/api/agent/tasks/${t.id}/approve`, { method: "POST", body: { allow } }); } catch (ex) { toast(ex.message, "bad"); }
    };
    const no = el("button", "btn", "拒絕"), yes = el("button", "btn primary", "允許這一次");
    no.onclick = (_e) => answer(false);
    yes.onclick = (_e) => answer(true);
    ov.querySelector(".actions").replaceChildren(no, yes);
  };

  // MCP工具：服務沒設「呼叫前不詢問」就問；「不再詢問」只記這個服務，不影響指令的詢問
  const askMcp = (t) => {
    const p = t.pending;
    const d = mcpAskBody(p);
    const cb = el("input");
    cb.type = "checkbox";
    const r = el("label", "check-row");
    r.append(cb, document.createTextNode(` 這個任務不再詢問「${p.server}」的工具`));
    d.appendChild(r);
    const ov = modal({ title: `Agent 想呼叫「${p.server}」的工具 ${p.mcp_tool}`, bodyNode: d, hasInput: true });
    const answer = async (allow) => {
      ov.remove();
      try { await api(`/api/agent/tasks/${t.id}/approve`, { method: "POST", body: { allow, always: allow && cb.checked } }); }
      catch (ex) { toast(ex.message, "bad"); }
    };
    const actions = ov.querySelector(".actions");
    actions.textContent = "";
    const no = el("button", "btn", "拒絕");
    no.onclick = () => answer(false);
    const yes = el("button", "btn primary", "允許");
    yes.onclick = () => answer(true);
    actions.append(no, yes);
  };

  send.onclick = async () => {
    const text = ta.value.trim();
    if (isLive(cur)) {
      if (!text) return;
      let r;
      try { r = await api(`/api/agent/tasks/${cur.id}/insert`, { method: "POST", body: { text } }); } catch (ex) { toast(ex.message, "bad"); return; }
      setInput("");
      cur.inserts = [...(cur.inserts || []), r.item];
      drawInserts(cur);
      return;
    }
    if (!text && !att.length) return;
    const sl = text ? kit.slash(text) : null;
    if (sl === "handled") { setInput(""); kit.hideSlash(); return; }
    if (!mSel.value) { toast("先到「模型 › 執行模型」啟動一顆，或在設定加第三方 API", "bad"); return; }
    if (!fSel.value) { toast("先選一個工作資料夾（沒有就按「新增資料夾」）", "bad"); return; }
    const model = modelOf(mSel.value);
    const [whoKind, whoId] = whoSel.value.split(":");
    const follow = canFollow();
    let files = [];
    if (att.length) {
      send.disabled = true;
      try { files = await uploadAtt(fSel.value); } catch (ex) { toast(`附件放不進工作資料夾：${ex.message}`, "bad"); send.disabled = false; return; }
      send.disabled = false;
    }
    const sys = typeof chatDefaults === "function" ? (chatDefaults().system || "").trim() : "";
    const body = { model, role: whoKind === "role" ? whoId : "", team: whoKind === "team" ? whoId : "", mode: kit.modeSel.value, media: !!S.agentMedia && kit.modeSel.value !== "read", kbs: S.agentKbs || [], think: thinkS.value,
      ...(files.length ? { attach: files } : {}), ...(sys ? { system: sys } : {}), ...(sl || { prompt: text || "請看我附上的檔案" }) };
    let r;
    try {
      r = follow ? await api(`/api/agent/tasks/${cur.id}/continue`, { method: "POST", body })
        : await api("/api/agent/tasks", { method: "POST", body: { node: n.id, folder: fSel.value, ...body } });
    } catch (ex) { toast(ex.message, "bad"); return; }
    setInput("");
    att = draft.att = [];
    drawAtt();
    kit.hideSlash();
    // /continue沒選任務時接的是這個資料夾最近的那件：換成那件、整段重畫
    const fresh = !follow && r.id !== cur?.id;
    cur = r;
    S.agentTask = r.id;
    if (![...taskSel.options].some((o) => o.value === r.id)) addTask(r, true);
    taskSel.value = r.id;
    controls();
    watch(r.id, fresh);
  };
  stopB.onclick = async () => {
    let r;
    try { r = await api(`/api/agent/tasks/${S.agentTask}/stop`, { method: "POST", body: {} }); } catch (ex) { toast(ex.message, "bad"); return; }
    if (cur) restoreLeft(cur, r.leftover);
  };
  imeGuard(ta, () => send.click(), { shiftNewline: true });

  controls();
  if (cur) watch(cur.id, true); else { empty(); drawSide(null); refreshTree(); }
}

// 寫檔、改檔的允許視窗：哪個檔、寫什麼（整份只給開頭一段預覽）
function writeAskBody(folder, p) {
  const d = el("div");
  const where = `~/xconsole-agent/${folder}/${p.path}`;
  if (p.tool === "write_file") {
    d.appendChild(el("p", "small", `Agent 想把 ${where} 寫成下面的內容（共 ${p.chars.toLocaleString()} 字；檔案已存在會整份覆寫）：`));
    const pre = el("pre", "mono code-pre");
    pre.textContent = p.preview + (p.chars > p.preview.length ? "\n…（以下省略）" : "");
    d.appendChild(pre);
    return d;
  }
  d.appendChild(el("p", "small", `Agent 想修改 ${where}${p.replace_all ? "（出現的地方全部換掉）" : ""}：`));
  [["原本", p.old], ["改成", p.new]].forEach(([k, v]) => {
    d.appendChild(el("div", "small muted", k));
    const pre = el("pre", "mono code-pre");
    pre.textContent = v || "（空白）";
    d.appendChild(pre);
  });
  return d;
}

const TASK_STATE = { running: "進行中", waiting_approval: "等你允許", done: "完成", failed: "失敗", stopped: "已停止", interrupted: "已中斷" };
const fmtBytes = (b) => b >= 1048576 ? `${fmt(b / 1048576)} MB` : b >= 1024 ? `${fmt(b / 1024, 0)} KB` : `${b} B`;
const TOOL_ZH = { list_files: "列出檔案", read_file: "讀檔", write_file: "寫檔", edit_file: "修改檔案", run_command: "執行指令", update_plan: "更新計畫", finish: "完成",
  generate_image: "產生圖片", generate_video: "產生影片", search_knowledge: "查知識庫",
  start_command: "背景執行", check_command: "看背景進度", stop_command: "停止背景指令",
  browser_open: "打開網頁", browser_read: "讀目前的網頁", browser_click: "按網頁上的東西", browser_type: "在網頁上填字", browser_key: "按鍵",
  browser_scroll: "捲動網頁", browser_back: "回上一頁", browser_screenshot: "看網頁截圖", browser_download: "下載檔案" };
const FILE_ACTION = { created: ["新建", "ok"], overwritten: ["覆蓋", "warn"], modified: ["修改", "warn"], deleted: ["刪除", "bad"], mkdir: ["新建資料夾", "ok"] };
const AGENT_ATTACH_MAX = 6;
const AGENT_ATTACH_MB = 15;
const durText = (sec) => (sec >= 3600 ? `${Math.floor(sec / 3600)}:${String(Math.floor(sec / 60) % 60).padStart(2, "0")}` : `${Math.floor(sec / 60)}`)
  + `:${String(sec % 60).padStart(2, "0")}`;

// 一輪結束時的統計：耗時、步數、tokens、用的模型
function agentStats(x) {
  const parts = [`耗時${durText(x.secs || 0)}`, `${x.steps || 0}步`];
  if (x.tokens_in) parts.push(`輸入${int(x.tokens_in)} tokens`);
  if (x.tokens_out) parts.push(x.approx && !x.tokens_in ? `輸出約${int(x.tokens_out)} tokens` : `輸出${int(x.tokens_out)} tokens`);
  if (x.model) parts.push(x.model);
  return el("p", "agent-stats small muted", parts.join("・"));
}

// 在網頁上看工作資料夾裡的檔案（看網頁的人不在那台時）：網頁走沙盒預覽、圖片直接看、文字照原文，其他講去哪裡找
async function agentPreviewFile(n, folder, path) {
  const ext = (path.split(".").pop() || "").toLowerCase();
  const img = ["png", "jpg", "jpeg", "webp", "gif"].includes(ext);
  let r;
  try { r = await api(`/api/node/${n.id}/agent/fs/read`, { method: "POST", body: { folder, path, ...(img ? { raw: true } : {}) } }); }
  catch (ex) { toast(ex.message, "bad"); return; }
  if (["html", "htm"].includes(ext) && typeof r.content === "string" && !r.truncated) { openPreview(r.content); return; }
  const d = el("div", "agent-preview");
  if (img && r.b64) {
    const im = el("img", "agent-preview-img");
    im.src = `data:image/${ext === "jpg" ? "jpeg" : ext};base64,${r.b64}`;
    im.alt = path;
    d.appendChild(im);
  } else if (r.binary || typeof r.content !== "string") {
    d.appendChild(el("p", "small muted", "這種檔案沒辦法在網頁上看；請到那台機器的工作資料夾打開"));
  } else {
    const pre = el("pre", "mono code-pre agent-preview-text");
    pre.textContent = r.content;
    d.appendChild(pre);
    if (r.truncated) d.appendChild(el("p", "small muted", "檔案很大，只顯示前1 MB"));
  }
  modal({ title: path, bodyNode: d });
}

// 全站的Agent完成通知：任務做完、停下或出錯時人不在那件任務的畫面上，也跳一次通知（狀態記在主控台，不靠這頁開著）
async function checkAgentNotices() {
  if (!S.me || S.agentNoticeBusy) return;
  S.agentNoticeBusy = true;
  try {
    const items = (await api("/api/agent/notices")).items || [];
    if (!items.length) return;
    items.forEach((x) => {
      if (S.view === "agent" && S.agentWatch === x.id) return;     // 正在看這件：那一頁自己會說
      const msg = { done: `Agent任務「${x.title}」完成了`, failed: `Agent任務「${x.title}」出錯停下了`,
        interrupted: `Agent任務「${x.title}」因主控台重新啟動而中斷` }[x.state] || `Agent任務「${x.title}」已停止`;
      toast(msg, x.state === "done" ? "ok" : x.state === "failed" ? "bad" : "warn");
    });
    await api("/api/agent/notices/ack", { method: "POST", body: { ids: items.map((x) => x.id) } });
  } catch (_) { /* 下一輪再問 */ } finally { S.agentNoticeBusy = false; }
}

const askedBy = (name) => { const p = el("p", "small", "提出的成員："); p.appendChild(byLine(name)); return p; };
// 團隊裡是誰做的這一筆
const byLine = (name) => libText("span", "agent-by", name, "");

function agentEntry(x) {
  if (x.type === "user") {
    const d = el("div", "msg user" + (x.inserted ? " agent-insert-msg" : ""), x.inserted ? `補充：${x.text}` : x.text);
    if (x.files?.length) {
      const row = el("div", "chat-docs agent-files");
      x.files.forEach((f) => row.appendChild(el("span", "chat-doc", f)));
      d.appendChild(row);
    }
    return d;
  }
  if (x.type === "stats") return agentStats(x);
  if (x.type === "note") return el("p", "note", x.text || "");
  if (x.type === "text" || x.type === "summary") {
    const b = el("div", "msg assistant" + (x.type === "summary" ? " agent-summary" : ""));
    if (x.by) b.appendChild(byLine(x.by));
    renderRich(b, x.text || "", false, x.cites);
    if (x.cites?.length) b.appendChild(citeList(x.cites));
    return b;
  }
  if (x.type === "thinking") {
    const d = el("details", "agent-think");
    const pre = el("pre", "mono small");
    pre.textContent = x.text || "";
    d.append(el("summary", "small", "思考過程"), pre);
    return d;
  }
  if (x.type === "error") return el("p", "note bad", x.text || x.error || "錯誤");
  const r = el("div", "agent-step" + (x.type === "result" ? " result" : ""));
  if (x.by && x.type === "tool") r.appendChild(byLine(x.by));
  if (x.type === "tool") {
    const a = x.args || {};
    const at = a.start_line > 1 ? `（第${a.start_line}行起）` : "";
    r.append(el("span", "chip idle", x.label || TOOL_ZH[x.tool] || x.tool),
      el("span", "mono small", a.command || a.url || a.query || a.pattern || a.prompt || (a.name ? a.name + (a.path ? "/" + a.path : "") : "")
        || (a.path ? a.path + at : "") || a.file || a.text || a.key || (["update_plan", "finish"].includes(x.tool) || /^(browser|check|stop)_/.test(x.tool) || !Object.keys(a).length ? "" : JSON.stringify(a).slice(0, 160))));
  } else {
    r.append(el("span", "chip " + (x.ok === false ? "bad" : "ok"), x.ok === false ? "失敗" : "完成"), el("span", "small muted", x.label || TOOL_ZH[x.tool] || x.tool || ""));
    if (x.text) {
      let out = x.text;
      try {
        const j = JSON.parse(x.text);
        out = j.error ? j.error : [j.stdout, j.stderr, j.content, j.title, j.text, j.results && j.results.map((y) => `${y.title}\n${y.url}`).join("\n\n"),
          j.note, j.images, j.files && j.files.join("\n"), j.replaced != null ? `換了${j.replaced}處` : null,
          (j.exit_code ?? j.code) != null ? `結束碼${j.exit_code ?? j.code}${j.timed_out ? "（逾時）" : ""}` : null]
          .filter((v) => v !== undefined && v !== null && v !== "").join("\n") || x.text;
      } catch (_) { /* 不是JSON（讀檔回的是帶行號的文字）就照原文 */ }
      const d = el("details");
      d.appendChild(el("summary", "small", "結果"));
      const pre = el("pre", "mono small");
      pre.textContent = out;
      d.appendChild(pre);
      r.appendChild(d);
    }
    // MCP工具回傳的圖：直接看縮圖，點開看原圖
    if (x.image) {
      const im = el("img", "agent-shot");
      im.src = x.image;
      im.alt = "工具回傳的圖片";
      im.onclick = () => window.open(x.image, "_blank", "noopener");
      r.appendChild(im);
    } else if (x.image_big) r.appendChild(el("span", "small muted", "工具回了一張圖，太大沒有留在紀錄裡"));
  }
  return r;
}

/* ================================================================ 畫圖、影片
   寫一句描述就產出；模型與引擎沒準備好時帶去模型頁的「畫圖與影片模型」。 */

// 對外開放畫圖或影片：預設關著，管理者打開前先講清楚誰能用、會佔用什麼
function mediaSwitch(kind) {
  const b = el("button", "btn sm toggle", "開放程式使用");
  b.hidden = true;
  const paint = (on) => {
    b.hidden = false;
    b.setAttribute("aria-pressed", String(on));
    setText(b, on ? "程式可以使用" : "開放程式使用");
    b.title = on ? "拿到金鑰的程式現在可以從外面送工作進來；點一下關掉" : "讓其他系統用金鑰來產圖、產影片；現在是關著的";
  };
  const save = async (on) => {
    try {
      const r = await api("/api/keys/media", { method: "POST", body: { kind, on } });
      paint(r.media[kind]);
      toast(on ? "已開放；再到「API 串接」把金鑰的「可以用畫圖與影片」勾起來" : "已關閉，新的請求會被擋下", "ok");
    } catch (ex) { toast(ex.message, "bad"); }
  };
  b.onclick = () => {
    const on = b.getAttribute("aria-pressed") !== "true";
    const d = el("div");
    d.appendChild(el("p", null, on ? "打開之後，其他系統可以拿金鑰來這裡送工作，跟網頁上的工作排同一條隊、用同一張顯示卡。"
      : "關掉之後，程式送來的新請求會被擋下；已經在排隊或產好的還是查得到、下載得到。"));
    if (on) d.appendChild(el("p", "small muted", "只有勾了「可以用畫圖與影片」的金鑰能用，每把金鑰只看得到自己送的工作，每次使用都會記在稽核紀錄。"));
    modal({ title: on ? `開放程式使用${kind === "video" ? "影片" : "畫圖"}？` : `關閉程式使用${kind === "video" ? "影片" : "畫圖"}？`, bodyNode: d,
      confirmText: on ? "開放" : "關閉", onConfirm: () => save(on) });
  };
  api("/api/keys").then((d) => paint(!!d.media?.[kind]), () => {});
  return b;
}

async function viewCreate(kind) {
  const main = $("#main");
  const v = S.view;
  const n = curNode();
  main.textContent = "";
  const wrap = el("div", "wrap");
  main.appendChild(wrap);
  if (kind === "video" && pageOf() === "remake") {
    headActs();
    const holder = el("div", "stack");
    wrap.appendChild(holder);
    remakePane(holder);
    return;
  }
  if (kind === "video" && pageOf() === "lipsync") {
    headActs();
    const holder = el("div");
    wrap.appendChild(holder);
    if (!n || !n.online) { holder.appendChild(el("p", "note warn", n ? `${n.name} 連不上。` : "還沒有機器。")); return; }
    holder.className = "stack";
    lipsyncPane(holder, n);
    return;
  }
  // 兩種跑法：這台內建的引擎（stable-diffusion.cpp），或串接ComfyUI跑匯入的工作流
  S.createSrc = S.createSrc || lsGet("xc.createSrc") || "engine";
  const mode = kind === "image" ? pageOf() : "form", own = S.createSrc === "engine";
  const src = el("div", "tabbar src-switch");
  [["engine", "內建引擎"], ["comfy", "ComfyUI"]].forEach(([k, label]) => {
    const b = el("button", null, label);
    if (k === S.createSrc) b.setAttribute("aria-current", "true");
    b.onclick = () => { S.createSrc = k; lsSet("xc.createSrc", k); render(); };
    src.appendChild(b);
  });
  let rm = null;
  if (isAdmin() && own && kind === "image") {
    rm = el("button", "btn sm", "遠端畫圖服務");
    rm.title = "接別台的 A1111、Forge、sd-server，或 OpenAI 相容的畫圖 API";
    rm.onclick = () => openSdRemote(() => { if (S.view === v) viewCreate(kind); });
  }
  headActs(own && n ? sdFolderButton(n.id) : null, rm, isAdmin() && own && mode !== "canvas" ? mediaSwitch(kind) : null, mode === "canvas" ? null : src);
  const holder = el("div");
  wrap.appendChild(holder);
  if (S.createSrc === "comfy") { comfyPane(holder, kind); return; }
  if (!n || !n.online) { holder.appendChild(el("p", "note warn", n ? `${n.name} 連不上。` : "還沒有機器。")); return; }
  loading(holder);
  let rec;
  try {
    const [r, remote, comfy] = await Promise.all([getSdRec(n.id), kind === "image" ? api("/api/sdremote").then((x) => x.items || [], () => []) : [],
      mode === "canvas" ? api("/api/comfy").then((x) => (x.online ? x.workflows.filter((w) => w.kind === "image" && !w.warnings.length) : []), () => []) : []]);
    rec = { ...r, remote, comfy };
  } catch (ex) { errNote(holder, ex.message); return; }
  if (S.view !== v || !holder.isConnected) return;
  holder.textContent = "";
  const redraw = () => { delete S.sdRec[n.id]; viewCreate(kind); };
  const toRec = () => { S.libTab = "sd"; S.sdKind = kind; go("models"); };
  holder.appendChild(mode === "canvas" ? sdCanvas(n, rec, redraw, toRec) : sdGen(n, rec, redraw, toRec, kind));
}

/* ================================================================ 設定：推理引擎、第三方 API */

function settingsEngine(wrap) {
  const c = card("推理引擎", "每台機器的推理引擎；依顯示卡自動選加速方式，一鍵安裝或更新");
  const tb = el("table", "api-table");
  tb.innerHTML = "<thead><tr><th>機器</th><th>llama.cpp</th><th>畫圖引擎</th><th>其他引擎</th><th></th></tr></thead>";
  const tbody = el("tbody");
  (S.fleet.nodes || []).forEach((n) => {
    const e = n.state?.engine || {};
    const tr = el("tr");
    tr.appendChild(el("td", null, n.name + (n.online ? "" : "（連不上）")));
    tr.appendChild(el("td", "small", e.building ? "安裝中…" : e.llama_server ? "已安裝" : "還沒安裝"));
    tr.appendChild(el("td", "small", e.sd_building ? "安裝中…" : e.sd_cli ? "已安裝" : "還沒安裝"));
    const kinds = sideKinds(n);
    tr.appendChild(el("td", "small", kinds.map((k) => e[k + "_building"] ? `${ENGINE[k].name}安裝中…` : e[k] ? `${ENGINE[k].name} ${e[k]}` : "").filter(Boolean).join("、") || "還沒安裝"));
    const td = el("td", "row-acts");
    const a = el("button", "btn sm" + (e.llama_server ? "" : " primary"), e.llama_server ? "更新 llama.cpp" : "安裝 llama.cpp");
    a.disabled = !n.online;
    a.onclick = () => openEngineBuild(n.id);
    const b = el("button", "btn sm", e.sd_cli ? "更新畫圖引擎" : "安裝畫圖引擎");
    b.disabled = !n.online;
    b.onclick = () => openEngineBuild(n.id, "sd");
    const s = el("button", "btn sm", "Strata");
    s.disabled = !n.online;
    s.onclick = () => openStrataInstall(n.id);
    td.append(a, b, s, ...kinds.map((k) => {
      const x = el("button", "btn sm", ENGINE[k].name);
      x.title = SIDE[k].use;
      x.disabled = !n.online;
      x.onclick = () => openSide(n.id, k);
      return x;
    }));
    tr.appendChild(td);
    tbody.appendChild(tr);
  });
  tb.appendChild(tbody);
  c.appendChild(tb);
  c.appendChild(el("p", "small muted", "已經有自己編好的 llama-server，到「機器 › 這台的設定」指定路徑即可。"));
  wrap.appendChild(c);
}

async function settingsProviders(wrap) {
  settingsSearch(wrap);
  const c = card("第三方 API", "本機模型放不下、或要用更強的模型時，接雲端服務；對話、Agent與定時任務裡可以切換本機或這些服務");
  wrap.appendChild(c);
  const head = c.querySelector(".card-head");
  head.appendChild(el("span", "spacer"));
  const add = el("button", "btn sm primary", "新增 API");
  head.appendChild(add);
  const body = el("div");
  c.appendChild(body);
  loading(body);
  let r;
  try { r = await api("/api/providers"); } catch (ex) { errNote(body, ex.message); return; }
  S.providers = usableProviders(r);
  const items = r.items || [];
  body.textContent = "";
  body.appendChild(el("p", "note warn", "對話內容會送到該服務的伺服器。政府案與含個資的對話請用本機模型；中國來源的服務政府案不得使用。"));
  if (r.policy_error) body.appendChild(el("p", "note bad", r.policy_error));
  else if (r.allowed && !r.allowed.length) body.appendChild(el("p", "note", "這台受群組管理，管理者設定只准用本機模型：第三方 API 都不能用。"));
  else if (r.allowed) body.appendChild(el("p", "note", `這台受群組管理，外部 API 只准連：${r.allowed.join("、")}。`));
  if (!items.length) body.appendChild(el("p", "small muted", "還沒有第三方 API。"));
  items.forEach((p) => {
    const row = el("div", "prov-row");
    const t = el("div");
    const name = el("b", null, p.name);
    t.appendChild(name);
    t.appendChild(originChips(p));
    if (p.blocked) t.append(" ", el("span", "chip bad", "群組不允許"));
    t.appendChild(el("div", "small muted mono", `${p.base_url}・${p.default_model || "未設預設模型"}・金鑰${p.key_set ? "已設定" : "未設定"}`));
    if (p.models.length) t.appendChild(el("div", "small muted", `可以選的模型：${provPicks(p).map((m) => m.label || m.id).join("、")}`));
    if (p.usage) {
      const u = p.usage;
      t.appendChild(el("div", "small muted", `近30天用了${int(u.requests)}次，讀入${int(u.input)} token，輸出${int(u.output)} token`));
      if (u.input) t.appendChild(el("div", "small muted", `快取命中率${Math.round((u.cached / u.input) * 100)}%：重複的前文由對方從快取讀，費用比較低`));
    }
    if (p.blocked) t.appendChild(el("div", "small muted", p.blocked));
    const ed = el("button", "btn sm", "編輯");
    ed.onclick = () => openProvider(r.presets || [], p);
    const del = el("button", "btn sm danger", "刪除");
    del.onclick = () => modal({ title: `刪除 ${p.name}`, bodyNode: el("p", null, "金鑰會一起刪除，對話與 Agent 就不能再選這個服務。"),
      confirmText: "刪除", danger: true, onConfirm: async () => {
        try { await api(`/api/providers/${p.id}/delete`, { method: "POST", body: {} }); toast("已刪除", "ok"); } catch (ex) { toast(ex.message, "bad"); }
        viewSettings();
      } });
    const acts = el("div", "row-acts");
    acts.append(ed, del);
    row.append(t, acts);
    body.appendChild(row);
  });
  body.appendChild(el("p", "small muted", "金鑰只存在主控台這台，以 AES-256-GCM 加密；畫面與記錄永遠不會顯示金鑰內容。"));
  add.onclick = () => openProvider(r.presets || [], null);
}

// 抓到的模型要用哪些：打勾、改顯示名稱、填一次最多回多長。沒抓過清單就只列存著的
function provModelPicker(saved) {
  const box = el("div", "prov-picks");
  const find = textInput("", "找模型");
  find.setAttribute("aria-label", "找模型");
  const list = el("div", "prov-pick-list");
  const count = el("div", "small muted");
  let rows = [];
  const tally = () => {
    const n = rows.filter((r) => r.on.checked).length;
    count.textContent = n ? `勾了${n}個，對話、Agent與定時任務只列這幾個` : "都沒勾＝不限制，這個服務的模型都可以選";
  };
  const show = () => {
    const q = find.value.trim().toLowerCase();
    rows.forEach((r) => { r.row.hidden = !!q && !`${r.id} ${r.name.value}`.toLowerCase().includes(q); });
  };
  find.oninput = (_e) => show();
  const load = (models, chosen) => {
    const mine = new Map(chosen.map((m) => [m.id, m]));
    const all = [...chosen.map((m) => ({ ...models.find((x) => x.id === m.id), ...m })), ...models.filter((m) => !mine.has(m.id))];
    list.textContent = "";
    rows = all.map((m) => {
      const row = el("div", "prov-pick");
      const on = el("input");
      on.type = "checkbox";
      on.checked = mine.has(m.id);
      on.onchange = (_e) => tally();
      const lab = el("label", "prov-pick-id");
      lab.append(on, el("span", "mono", m.id));
      lab.appendChild(el("span", "small muted", originText(m)));
      const name = textInput(m.label || "", "顯示名稱");
      name.maxLength = 60;
      name.setAttribute("aria-label", `${m.id}的顯示名稱`);
      const out = numInput(m.out ?? "", "照對方");
      out.step = "1";
      out.setAttribute("aria-label", `${m.id}一次最多回幾個token`);
      const cap = el("label", "prov-pick-out small muted", "最多回");
      cap.append(out, document.createTextNode("token"));
      row.append(lab, name, cap);
      list.appendChild(row);
      return { id: m.id, ctx: m.ctx, row, on, name, out };
    });
    box.hidden = !rows.length;
    find.hidden = rows.length < 8;
    show();
    tally();
  };
  box.append(el("label", "field", "要給大家選的模型"), find, list, count);
  load([], saved);
  return { box, load, value: () => rows.filter((r) => r.on.checked).map((r) => ({ id: r.id, label: r.name.value.trim(),
    ...(r.ctx ? { ctx: r.ctx } : {}), ...(Number(r.out.value) > 0 ? { out: Math.round(Number(r.out.value)) } : {}) })) };
}

function openProvider(presets, p) {
  const d = el("div");
  const fPre = selectInput(presets.map((x) => [x.key, x.name]), presets[0]?.key);
  const fName = textInput(p?.name || "");
  const fUrl = textInput(p?.base_url || "");
  fUrl.placeholder = "https://…/v1";
  const fKey = el("input");
  fKey.type = "password";
  fKey.autocomplete = "off";
  fKey.placeholder = p?.key_set ? "已設定；留空＝不更改" : "貼上 API Key";
  const fModel = textInput(p?.default_model || "");
  const fProto = selectInput([["openai", "OpenAI相容（大部分服務）"], ["anthropic", "Anthropic原生（Claude）"]], p?.protocol || "openai");
  const listB = el("button", "btn sm", "取得模型清單");
  const picks = provModelPicker(p?.models || []);
  const hint = el("p", "small muted");
  const applyPreset = () => {
    const x = presets.find((y) => y.key === fPre.value);
    if (!x || p) return;
    fName.value = x.name;
    fUrl.value = x.base_url || "";
    fModel.value = x.default_model || "";
    fProto.value = x.protocol || "openai";
    picks.load(x.models || [], x.models || []);
    hint.textContent = x.note || "";
  };
  fPre.onchange = (_e) => { applyPreset(); };
  if (!p) applyPreset();
  const mRow = el("div", "prov-model-row");
  const mBox = fieldBox("預設模型", fModel);
  mRow.append(mBox, listB);
  // 自建 CA 的內網服務：匯入對方的 CA 憑證，不是關掉驗證
  const fCa = el("textarea", "mono");
  fCa.rows = 3;
  fCa.placeholder = p?.ca_set ? "已匯入 CA 憑證；留空＝不更改" : "-----BEGIN CERTIFICATE-----（對方是公開憑證就留空）";
  const caFile = el("input");
  caFile.type = "file";
  caFile.accept = ".pem,.crt,.cer";
  caFile.hidden = true;
  caFile.onchange = async (e) => { const input = e.currentTarget; const f = input.files[0]; input.value = ""; if (f) fCa.value = await f.text(); };
  const caPick = el("button", "btn sm", "從檔案讀取");
  caPick.type = "button";
  caPick.onclick = () => caFile.click();
  const caRow = fieldBox("對方的 CA 憑證（自建 CA 才需要）", fCa, "PEM 格式；連線時用它驗證對方，不會關掉憑證檢查");
  caPick.classList.add("prov-ca-pick");
  caRow.append(caPick, caFile);
  let fClearCa = null;
  const caClear = el("label", "check-row small");
  if (p?.ca_set) {
    fClearCa = el("input");
    fClearCa.type = "checkbox";
    caClear.append(fClearCa, document.createTextNode(" 清除已匯入的 CA 憑證"));
  }
  d.append(...(p ? [] : [fieldBox("服務商", fPre)]), fieldBox("名稱", fName), fieldBox("網址", fUrl, "要 https；只有內網位址可以用 http"),
    fieldBox("協定", fProto, "對方文件寫「OpenAI compatible」就選第一種；接Claude選第二種，才用得到快取與思考強度"),
    fieldBox("API Key", fKey), mRow, picks.box, caRow, ...(fClearCa ? [caClear] : []), hint);
  const err = el("div");
  d.appendChild(err);
  const ov = modal({ title: p ? `編輯 ${p.name}` : "新增第三方 API", bodyNode: d, hasInput: true });
  const save = async () => {
    const r = await api("/api/providers/save", { method: "POST", body: { ...(p ? { id: p.id } : {}), name: fName.value.trim(),
      base_url: fUrl.value.trim(), api_key: fKey.value, default_model: fModel.value.trim(),
      protocol: fProto.value, models: picks.value(),
      ...(fCa.value.trim() ? { ca_pem: fCa.value } : {}), ...(fClearCa?.checked ? { clear_ca: true } : {}) } });
    fKey.value = "";
    fCa.value = "";
    p = r.provider || p;
    return r;
  };
  listB.onclick = async () => {
    errNote(err, "");
    const wasNew = !p;
    const keyTyped = fKey.value, caTyped = fCa.value;
    try {
      const r = await save();
      const id = (r.provider || p).id;
      let m;
      try { m = await api(`/api/providers/${id}/models`, { method: "POST", body: {} }); } catch (ex) {
        // 新的一筆驗不過就收回，不留一筆壞掉的在對話與 Agent 的選單裡；金鑰放回欄位讓人改
        if (wasNew) {
          try { await api(`/api/providers/${id}/delete`, { method: "POST", body: {} }); } catch (_) { /* 刪不掉就留著，管理者看得到 */ }
          p = null;
          fKey.value = keyTyped;
          fCa.value = caTyped;
        }
        throw ex;
      }
      const dl = el("datalist");
      dl.id = "prov-models";
      (m.models || []).forEach((x) => { const o = el("option"); o.value = x.id; o.label = originText(x); dl.appendChild(o); });
      d.appendChild(dl);
      fModel.setAttribute("list", "prov-models");
      if (!fModel.value && m.models?.length) fModel.value = m.models[0].id;
      picks.load(m.models || [], picks.value());
      hint.textContent = `金鑰可用（${m.ms} 毫秒），有 ${(m.models || []).length} 個模型可選；點「預設模型」欄就會列出來，要給大家選的在下面打勾。`;
    } catch (ex) { errNote(err, ex.message); }
  };
  formButton(ov, "儲存", "primary", async () => {
    try { await save(); } catch (ex) { errNote(err, ex.message); return; }
    ov.remove();
    toast("已儲存", "ok");
    S.providers = null;
    viewSettings();
  });
}

/* ================================================================ 監測
   這台的CPU、記憶體、每張顯示卡、模型行程，每2秒更新；只讀系統資訊，不改任何設定。
   多台時下面列其他機器的摘要（跟全站一樣15秒更新），點一下切過去看。 */

const MON_SAMPLES = 60;          // 2秒一筆，畫最近2分鐘

function monLevel(v, warn, bad) { return v == null ? "" : v >= bad ? "bad" : v >= warn ? "warn" : ""; }

function sparkline(vals) {
  const ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  svg.setAttribute("viewBox", `0 0 ${MON_SAMPLES - 1} 100`);
  svg.setAttribute("preserveAspectRatio", "none");
  svg.setAttribute("class", "mon-spark");
  svg.setAttribute("aria-hidden", "true");
  const line = document.createElementNS(ns, "polyline");
  svg.appendChild(line);
  svg.update = (arr) => {
    const pts = arr.map((v, i) => `${i + MON_SAMPLES - arr.length},${100 - Math.max(0, Math.min(100, v ?? 0))}`).join(" ");
    line.setAttribute("points", pts);
  };
  svg.update(vals);
  return svg;
}

function monCard(title) {
  const c = el("section", "card mon-card");
  const h = el("div", "mon-head");
  const t = el("b", null, title);
  t.title = title;
  const v = el("span", "mon-v mono", "—");
  h.append(t, v);
  const bar = el("div", "plan-bar");
  const fill = el("i");
  bar.appendChild(fill);
  const sub = el("div", "small muted mon-sub");
  const spark = sparkline([]);
  c.append(h, bar, spark, sub);
  const hist = [];
  c.set = ({ pct, value, sub: s, level, title: tt }) => {
    if (tt && t.textContent !== tt) { t.textContent = tt; t.title = tt; }
    const text = value ?? (pct != null ? `${fmt(pct, 0)}%` : "讀不到");
    if (v.textContent !== text) v.textContent = text;
    v.className = "mon-v mono " + (level || "");
    fill.style.width = pct != null ? `${Math.max(0, Math.min(100, pct))}%` : "0";
    fill.className = level || "";
    if (sub.textContent !== s) sub.textContent = s || "";
    hist.push(pct);
    if (hist.length > MON_SAMPLES) hist.shift();
    spark.update(hist);
  };
  return c;
}

// 監測頁的提示：執行中顯示記憶體快滿、系統記憶體快滿、顯示卡太熱、正在跑卻幾乎沒用到顯示卡
function monTips(lv) {
  const out = [];
  const gs = lv.gpus || [];
  const full = gs.filter((g) => g.total_gib && g.used_gib / g.total_gib * 100 >= 97);
  const running = (lv.slots || []).some((s) => s.busy);
  if (full.length && running) out.push(`顯示卡${full.map((g) => g.id).join("、")}的顯示記憶體快滿了（97%以上）：再長的對話可能放不下，或被挪到共用記憶體變慢。可以把上下文調小、KV快取改Q8，或換小一號的量化。`);
  const r = lv.ram || {};
  if (r.total_gib && r.used_gib / r.total_gib * 100 >= 95) out.push("系統記憶體用到95%以上：關掉用不到的程式，或換小一點的模型，不然電腦會變很慢。");
  const hot = gs.filter((g) => g.temp != null && g.temp >= 85);
  if (hot.length) out.push(`顯示卡${hot.map((g) => g.id).join("、")}超過85°C：注意散熱，太熱會自動降頻變慢。`);
  if (running && gs.length && gs.every((g) => g.use != null && g.use < 5) && (lv.slots || []).some((s) => s.busy && (s.cpu_pct || 0) > 50)) {
    out.push("模型在跑，但顯示卡使用率不到5%、CPU很忙：模型大多在系統記憶體裡算，所以比較慢。到「模型 › 執行模型」看實際放進顯示卡幾層。");
  }
  return out;
}

function viewMonitor() {
  const main = $("#main");
  const v = S.view;
  const n = curNode();
  main.textContent = "";
  const wrap = el("div", "wrap");
  main.appendChild(wrap);
  if (!n || !n.online) {
    wrap.appendChild(el("p", "note warn", !n ? "還沒有機器。" : `${n.name} 連不上，換一台看。`));
    whenBack(wrap, viewMonitor);
    return;
  }
  const grid = el("div", "grid mon-grid");
  const cpu = monCard("CPU");
  const ram = monCard("記憶體");
  grid.append(cpu, ram);
  wrap.appendChild(grid);
  const gpuCards = new Map();
  const tips = el("div", "mon-tips");
  const gpuNote = el("p", "note mon-gpunote");
  gpuNote.hidden = true;
  wrap.append(gpuNote, tips);
  const procs = card("模型行程", "每個模型欄位正在回答幾則對話，以及各自占用多少CPU（占整台的百分比）與系統記憶體");
  const tbl = el("table");
  const tb = el("tbody");
  const thead = el("thead");
  const hr = el("tr");
  ["欄位", "模型", "狀態", "進行中的對話", "CPU", "系統記憶體"].forEach((x) => hr.appendChild(el("th", null, x)));
  thead.appendChild(hr);
  tbl.append(thead, tb);
  procs.appendChild(tbl);
  wrap.appendChild(procs);
  api(`/api/node/${n.id}/engine/leftover`).then(({ items }) => {
    if (!items.length || !procs.isConnected) return;
    const lc = card("沒關乾淨的推理引擎", "沒有任何模型在用，卻還占著記憶體。結束它不會影響正在跑的模型");
    lc.appendChild(leftList(n, items));
    procs.after(lc);
  }).catch(() => {});                          // 舊版代理沒有這一項：不顯示
  const others = (S.fleet?.nodes || []).filter((x) => x.id !== n.id);
  let otherBody = null;
  if (others.length) {
    const oc = card("其他機器", "跟全站一樣每15秒更新；點「看這台」切過去");
    const t2 = el("table");
    otherBody = el("tbody");
    const h2 = el("tr");
    ["機器", "CPU", "記憶體", "顯示卡使用率", ""].forEach((x) => h2.appendChild(el("th", null, x)));
    const th2 = el("thead");
    th2.appendChild(h2);
    t2.append(th2, otherBody);
    oc.appendChild(t2);
    wrap.appendChild(oc);
  }
  const drawOthers = () => {
    if (!otherBody) return;
    const rows = (S.fleet?.nodes || []).filter((x) => x.id !== n.id).map((x) => {
      const stt = x.state || {};
      const pl = stt.pools || {};
      const mem = pl.unified || pl.ram;
      const gu = (pl.gpus || []).map((g) => g.use).filter((u) => u != null);
      return [x, !x.online ? "連不上" : stt.cpu?.usage != null ? `${fmt(stt.cpu.usage, 0)}%` : "—",
        !x.online || !mem ? "—" : `${fmt(mem.used_gib, 1)} / ${fmt(mem.total_gib, 0)} GiB`,
        !x.online ? "—" : gu.length ? gu.map((u) => `${fmt(u, 0)}%`).join("・") : "—"];
    });
    const sig = JSON.stringify(rows.map((r) => r.slice(1).concat(r[0].id)));
    if (otherBody.dataset.sig === sig) return;
    otherBody.dataset.sig = sig;
    otherBody.replaceChildren(...rows.map(([x, c1, c2, c3]) => {
      const tr = el("tr");
      tr.append(el("td", null, x.name), el("td", "mono", c1), el("td", "mono", c2), el("td", "mono", c3));
      const td = el("td");
      const b = el("button", "btn sm", "看這台");
      b.onclick = () => { setNode(x.id); go("monitor"); };
      td.appendChild(b);
      tr.appendChild(td);
      return tr;
    }));
  };
  drawOthers();
  S.live = drawOthers;
  const onLive = (lv) => {
    const c = lv.cpu || {};
    cpu.set({ pct: c.usage, level: monLevel(c.usage, 80, 95),
      value: c.usage == null ? "讀不到" : undefined,
      sub: [c.name, c.cores ? `${c.cores}個執行緒` : null, c.usage == null && c.load != null ? `一分鐘負載${fmt(c.load, 2)}` : null]
        .filter(Boolean).join("・") });
    const r = lv.ram || {};
    const rp = r.total_gib ? (r.used_gib / r.total_gib) * 100 : null;
    ram.set({ pct: rp, level: monLevel(rp, 85, 95), value: rp == null ? "讀不到" : `${fmt(r.used_gib, 1)} / ${fmt(r.total_gib, 0)} GiB`,
      sub: [r.kind, rp != null ? `已用${fmt(rp, 0)}%` : null].filter(Boolean).join("・") });
    const seen = new Set();
    (lv.gpus || []).forEach((g, i) => {
      const key = String(g.id ?? i);
      seen.add(key);
      let gc = gpuCards.get(key);
      if (!gc) { gc = monCard(""); gpuCards.set(key, gc); grid.appendChild(gc); }
      const vp = g.total_gib ? (g.used_gib / g.total_gib) * 100 : null;
      const lvl = [monLevel(g.use, 80, 95), monLevel(vp, 90, 97), monLevel(g.temp, 80, 90)];
      gc.set({ title: `顯示卡${key}・${g.name || ""}`.replace(/・$/, ""), pct: g.use, level: lvl.includes("bad") ? "bad" : lvl.includes("warn") ? "warn" : "",
        value: g.use == null ? "使用率讀不到" : undefined,
        sub: [g.total_gib ? `顯示記憶體${fmt(g.used_gib, 1)} / ${fmt(g.total_gib, 0)} GiB` : null,
          g.temp != null ? `${fmt(g.temp, 0)}°C` : null, g.power != null ? `${fmt(g.power, 0)} W` : null,
          g.use == null && g.why ? g.why : null].filter(Boolean).join("・") });
    });
    gpuCards.forEach((gc, key) => { if (!seen.has(key)) { gc.remove(); gpuCards.delete(key); } });
    const gn = (lv.gpus || []).length ? "" : lv.gpu_note || "";
    if (gpuNote.textContent !== gn) gpuNote.textContent = gn;
    gpuNote.hidden = !gn;
    // 提示只換文字有變的那幾句，不整塊重建
    const tipList = monTips(lv);
    const tsig = tipList.join("|");
    if (tips.dataset.sig !== tsig) {
      tips.dataset.sig = tsig;
      tips.replaceChildren(...tipList.map((t) => el("p", "note warn", t)));
    }
    const slots = lv.slots || [];
    const sig = JSON.stringify(slots.map((s) => [s.id, s.model, s.state]));
    if (tb.dataset.sig !== sig) {
      tb.dataset.sig = sig;
      tb.replaceChildren(...(slots.length ? slots.map((s) => {
        const tr = el("tr");
        tr.dataset.slot = s.id;
        const dot = el("span", s.busy ? "run-dot" : "");
        const st = el("td");
        st.append(dot, document.createTextNode(s.state === "activating" ? "載入中" : s.busy ? "執行中" : "沒在跑"));
        const actTd = el("td", "mono");
        actTd.dataset.k = "act";
        const cpuTd = el("td", "mono");
        cpuTd.dataset.k = "cpu";
        const ramTd = el("td", "mono");
        ramTd.dataset.k = "ram";
        tr.append(el("td", null, s.role || s.id), el("td", null, s.model || "—"), st, actTd, cpuTd, ramTd);
        return tr;
      }) : [(() => { const tr = el("tr"); const td = el("td", "muted", "這台還沒有模型欄位。"); td.colSpan = 6; tr.appendChild(td); return tr; })()]));
    }
    // 數字每2秒只改文字
    slots.forEach((s) => {
      const tr = tb.querySelector(`tr[data-slot="${CSS.escape(s.id)}"]`);
      if (!tr) return;
      const cpuT = !s.busy ? "—" : s.cpu_pct != null ? `${fmt(s.cpu_pct, 0)}%` : "計算中";
      const ramT = s.busy ? `${fmt(s.ram_gib, 1)} GiB` : "—";
      const actT = !s.busy || !s.active ? "—" : `${s.active.busy} / ${s.active.slots}`;
      const act = tr.querySelector('[data-k="act"]');
      if (act.textContent !== actT) act.textContent = actT;
      const a = tr.querySelector('[data-k="cpu"]'), b = tr.querySelector('[data-k="ram"]');
      if (a.textContent !== cpuT) a.textContent = cpuT;
      if (b.textContent !== ramT) b.textContent = ramT;
    });
  };
  liveLoop(n.id, grid, onLive);
}
