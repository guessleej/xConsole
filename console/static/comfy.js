/* ComfyUI串接：畫圖、影片頁的另一個來源。
   管理員：1 連上ComfyUI → 2 指定ComfyUI資料夾（可略過）→ 3 匯入工作流 → 4 產生；使用者只看到產生。
   進度每 1.5 秒只換掉那幾個字與長條，不重畫整塊。 */

const COMFY_KIND = { image: "圖片", video: "影片" };

async function comfyPane(holder, kind) {
  clearInterval(holder._comfyWait);
  loading(holder);
  let st;
  try { st = await api("/api/comfy"); } catch (ex) { errNote(holder, ex.message); return; }
  if (!holder.isConnected) return;
  holder.textContent = "";
  const admin = isAdmin();
  const top = el("div", "comfy-top");
  top.appendChild(comfyStatusLine(st));
  const tabs = el("div", "tabbar");
  const body = el("div", "stack");
  holder.append(top, ...(admin ? [tabs] : []), body);
  const reload = (tab) => { if (tab) S.comfyTab = tab; comfyPane(holder, kind); };
  const steps = comfySteps(st, kind, (t) => paint(t));
  const paint = (tab) => {
    S.comfyTab = tab;
    tabs.textContent = "";
    // 分頁照設定順序編號：沒做完的那一步點一顆小圓點
    [["conn", "1 連線與資料夾", !st.online], ["wf", `2 工作流（${st.workflows.length}）`, !st.workflows.length], ["gen", "3 產生", false]].forEach(([k, label, dot]) => {
      const b = el("button", null, label);
      if (dot) b.appendChild(el("span", "tab-dot"));
      if (k === tab) b.setAttribute("aria-current", "true");
      b.onclick = () => paint(k);
      tabs.appendChild(b);
    });
    body.textContent = "";
    if (admin && (tab !== "gen" || steps.some((s) => !s.done && !s.optional))) body.appendChild(renderSteps(steps));
    if (tab === "conn" && admin) comfyConn(body, st, reload);
    else if (tab === "wf" && admin) comfyWorkflows(body, st, kind, reload);
    else body.appendChild(comfyGen(st, kind, () => paint(admin ? (st.online ? "wf" : "conn") : "gen")));
  };
  const want = admin && ["conn", "wf", "gen"].includes(S.comfyTab) ? S.comfyTab : "gen";
  paint(admin && !st.configured ? "conn" : want);
  if (st.bundled && !st.online) comfyWaitOnline(holder, () => reload());
}

/* 內建ComfyUI剛開機要一兩分鐘才起得來：連上的那一刻重畫一次，不用使用者自己按重新整理 */
function comfyWaitOnline(holder, reload) {
  clearInterval(holder._comfyWait);          // 同一塊重畫過就只留最新的那一個
  const t = holder._comfyWait = setInterval(async () => {
    if (!holder.isConnected || holder._comfyWait !== t) { clearInterval(t); return; }
    try {
      if ((await api("/api/comfy")).online) { clearInterval(t); reload(); }
    } catch (_) { /* 下一輪再看 */ }
  }, 5000);
}

function comfyStatusLine(st) {
  const d = el("div", "comfy-status small");
  if (!st.configured) { d.appendChild(el("span", "chip", "還沒串接ComfyUI")); return d; }
  d.appendChild(el("span", "chip " + (st.online ? "ok" : "bad"), st.online ? "已連線" : "連不上"));
  if (st.version) d.appendChild(el("span", null, `ComfyUI ${st.version}`));
  if (st.bundled) d.appendChild(el("span", null, `內建ComfyUI・${(S.fleet?.nodes || []).find((n) => n.id === st.bundled)?.name || st.bundled}`));
  else if (st.url) d.appendChild(el("span", "mono", st.url));
  const dev = (st.devices || [])[0];
  if (dev?.name) d.appendChild(el("span", "muted", dev.name + (dev.vram_gib ? `・${fmt(dev.vram_gib)} GiB` : "")));
  if (!st.online && st.error) d.appendChild(el("span", "bad-t", st.error));
  return d;
}

function comfySteps(st, kind, paint) {
  const steps = [
    { t: "連上ComfyUI", why: "ComfyUI是用拉方塊、接線來產生圖片和影片的免費工具。這台已經有就直接接上；沒有就從三種方法挑一種裝", done: !!st.online,
      go: ["去設定", () => paint("conn")] },
    { t: "指定ComfyUI資料夾", why: "可以略過。告訴系統ComfyUI裝在哪個資料夾，這裡才看得到它有哪些模型，缺模型時也講得出要放哪裡", done: !!st.folder, optional: true,
      go: ["去指定", () => paint("conn")] },
    { t: "匯入工作流", why: "工作流就是在ComfyUI裡接好的一整組步驟。在ComfyUI存檔（.json）後匯進來，之後在這裡打一句話就能產生", done: st.workflows.length > 0,
      go: ["去匯入", () => paint("wf")] },
    { t: `產生${COMFY_KIND[kind]}`, why: "挑一個工作流、用文字描述想要的畫面、按「產生」；進度和成品會出現在右邊",
      done: !!st.online && st.workflows.some((w) => w.kind === kind && !w.warnings.length), go: ["去產生", () => paint("gen")] },
  ];
  const firstOpen = steps.findIndex((s) => !s.done && !s.optional);
  steps.forEach((s, i) => {
    if (s.done) s.state = "done";
    else if (s.optional) s.state = steps[0].done ? "skip" : "blocked";
    else s.state = i === firstOpen ? "now" : "blocked";
  });
  return steps;
}

/* ---------------------------------------------------------------- 1 連線與資料夾 */

/* 雙軌：先接已經裝好的ComfyUI，沒有才挑「自己裝」或「一鍵裝內建版」；兩種都有編輯器、入門模型、共用xConsole的畫圖模型 */
function comfyConn(body, st, reload) {
  const many = (S.fleet?.nodes || []).filter((n) => n.online && !n.managed).length > 1;
  const showBundle = !st.hide_bundle || !!st.bundled;
  if (st.bundled) {
    body.appendChild(comfyBundle(st, reload));
    if (many) body.appendChild(comfyClass());
    body.appendChild(comfyFold("改接自己裝的ComfyUI", [comfyUrlCard(st, reload)], false));
  } else if (st.url) {
    body.append(comfyOwn(st, reload), comfyFolder(st, reload), comfyFold("改網址、金鑰或CA憑證", [comfyUrlCard(st, reload)], false));
    if (showBundle) body.appendChild(comfyFold("改用一鍵安裝的內建ComfyUI", [comfyBundle(st, reload)], false));
  } else body.appendChild(comfyStart(st, reload, showBundle, many));
  body.appendChild(comfyPrefs(st, reload));
}

function comfyFold(label, nodes, open) {
  const d = el("details", "comfy-other");
  d.appendChild(el("summary", null, label));
  d.append(...nodes);
  d.open = open;
  return d;
}

function comfyStart(st, reload, showBundle, many) {
  const wrap = el("div");
  const c = card("先找這台有沒有ComfyUI", "裝過的話直接接上，原本的模型和作品都照常能用，不用重裝");
  const out = el("div", "comfy-found");
  const again = el("button", "btn sm", "再找一次");
  const use = async (url, b) => {
    b.disabled = true;
    let r;
    try { r = await api("/api/comfy/settings", { method: "POST", body: { url } }); } catch (ex) { toast(ex.message, "bad"); b.disabled = false; return; }
    if (!r.online) { toast(`沒連上：${r.error}`, "bad"); b.disabled = false; return; }
    S.comfyModels = null;
    toast(`已接上ComfyUI ${r.version || ""}`, "ok");
    reload("conn");
  };
  const run = async () => {
    again.disabled = true;
    out.textContent = "正在找這台電腦（和學校管理的電腦）上有沒有開著的ComfyUI…";
    let r;
    try { r = await api("/api/comfy/detect"); } catch (ex) { out.textContent = ex.message; again.disabled = false; return; }
    if (!out.isConnected) return;
    again.disabled = false;
    out.textContent = "";
    if (!r.found.length) {
      out.appendChild(el("p", "small muted", "沒找到開著的ComfyUI。裝過的話，先把ComfyUI打開（桌面版直接開程式；免安裝版執行資料夾裡名稱是run開頭的檔案），等它的畫面出現，再回來按「再找一次」。沒裝過的話，從下面兩種方法挑一種。"));
      return;
    }
    r.found.forEach((f) => {
      const b = el("button", "btn primary", `接上：${f.url}${f.version ? `（ComfyUI ${f.version}）` : ""}`);
      b.onclick = () => use(f.url, b);
      out.appendChild(b);
    });
  };
  again.onclick = run;
  const acts = el("div", "slot-actions");
  acts.append(el("span", "spacer"), again);
  c.append(out, acts);
  wrap.appendChild(c);

  const own = card("自己裝ComfyUI", "適合已經用過ComfyUI、想自己管理它的人。到官網下載安裝，打開ComfyUI後回到這裡按上面的「再找一次」");
  const dl = el("a", "btn", "ComfyUI官網下載");
  dl.href = "https://www.comfy.org/download";
  dl.target = "_blank";
  dl.rel = "noopener";
  const r1 = el("div", "slot-actions");
  r1.append(dl);
  own.append(el("p", "small muted", "接上後一樣能從這裡打開ComfyUI的操作畫面、下載練習用的模型，也能讓它直接用xConsole已經下載的畫圖模型。"),
    r1, comfyFold("進階：ComfyUI裝在別台電腦，手動填網址", [comfyUrlCard(st, reload)], false));
  wrap.appendChild(own);

  if (showBundle) {
    const bc = card("一鍵安裝內建ComfyUI", "最省事：按一下就裝好，需要的程式全部包在一起，不用另外裝任何東西；系統會依這台的顯示卡挑合適的版本");
    const pick = el("button", "btn", "選這個");
    const holder = el("div");
    const open = () => {
      S.comfyPickBundle = true;
      pick.hidden = true;
      holder.appendChild(comfyBundle(st, reload));
      if (many) holder.appendChild(comfyClass());
    };
    pick.onclick = open;
    const r2 = el("div", "slot-actions");
    r2.append(el("span", "small muted", "第一次用ComfyUI建議選這個；全班一起裝、沒有網路的教室也用這個"), el("span", "spacer"), pick);
    bc.append(r2);
    wrap.append(bc, holder);
    if (S.comfyPickBundle) open();
  }
  run();
  return wrap;
}

/* 接上的是自己裝的ComfyUI：編輯器、入門模型、共用xConsole的畫圖模型（改它的設定檔前先問） */
function comfyOwn(st, reload) {
  const c = card("自己裝的ComfyUI", "xConsole不會動它的程式；下面要改什麼都要你按了才做");
  const r1 = el("div", "slot-actions");
  const a = el("a", "btn primary", "打開ComfyUI");
  a.href = st.url;
  a.target = "_blank";
  a.rel = "noopener";
  const loop = /^https?:\/\/(127\.0\.0\.1|localhost|\[::1\])(:|\/|$)/.test(st.url);
  r1.append(a, el("span", "small muted", loop ? "只能在裝ComfyUI的那台電腦上打開" : "會開一個新視窗；左邊的「範本」有現成的例子，點一個再按「執行」就能看到結果"));
  const more = el("div");
  c.append(r1, more);
  if (!st.folder) {
    more.appendChild(el("p", "small muted", "在下面指定這個ComfyUI裝在哪個資料夾後，這裡就能下載練習用的模型，也能讓它直接用xConsole已經下載的畫圖模型。"));
    return c;
  }
  const draw = (r) => {
    more.textContent = "";
    if (r.starter) more.appendChild(comfyOwnStarter(r.starter, st, () => refresh()));
    if (r.share) more.appendChild(comfyOwnShare(r.share, () => refresh()));
  };
  const refresh = async () => {
    try { S.comfyModels = await api("/api/comfy/models"); } catch (ex) { more.textContent = ""; errNote(more, ex.message); return; }
    if (more.isConnected) draw(S.comfyModels);
  };
  if (S.comfyModels?.starter) draw(S.comfyModels); else refresh();
  return c;
}

function comfyOwnStarter(s, st, done) {
  const row = el("div", "slot-actions");
  if (s.have) { row.appendChild(el("span", "chip ok", `練習用的模型（${s.label}）已經有了`)); return row; }
  const go = el("button", "btn", `下載練習用的模型（${s.label}，${fmt(s.gib)} GiB）`);
  const info = el("span", "small muted", "第一次用要先下載：ComfyUI範本裡的例子要用這個模型才產得出圖");
  const nid = st.folder.node;
  const poll = async () => {
    if (!row.isConnected) return;
    let b;
    try { b = await api(`/api/node/${nid}/comfy/bundle`); } catch (ex) { info.textContent = `讀不到進度：${ex.message}`; setTimeout(poll, 4000); return; }
    const j = b.job;
    if (!j || j.kind !== "starter") { done(); return; }
    if (j.state === "running") {
      info.textContent = `${COMFY_PHASE[j.phase] || j.phase}：${fmt(j.done_bytes / 1073741824)}／${fmt(j.total_bytes / 1073741824)} GiB${j.speed ? `・${fmtSpeed(j.speed)}` : ""}${j.note ? `・${j.note}` : ""}`;
      setTimeout(poll, 2000);
      return;
    }
    if (j.state === "done") toast("練習用的模型下載好了，在ComfyUI按F5重新整理就看得到", "ok");
    else if (j.state === "failed") toast(`練習用的模型下載失敗：${j.error}`, "bad");
    done();
  };
  go.onclick = async () => {
    go.disabled = true;
    try { await api("/api/comfy/starter", { method: "POST", body: {} }); } catch (ex) { toast(ex.message, "bad"); go.disabled = false; return; }
    poll();
  };
  row.append(go, info);
  return row;
}

function comfyOwnShare(sh, done) {
  const row = el("div", "slot-actions");
  if (!sh.file) {
    row.appendChild(el("span", "small muted", "還沒辦法共用模型：桌面版要先打開ComfyUI一次；免安裝版請確認上面選的是ComfyUI的主資料夾（裡面有main.py這個檔）"));
    return row;
  }
  const set = async (on) => {
    try { await api("/api/comfy/share", { method: "POST", body: { on } }); } catch (ex) { toast(ex.message, "bad"); return; }
    toast(on ? "加好了：重新打開ComfyUI就會讀到" : "已拿掉：重新打開ComfyUI就不再列出", "ok");
    done();
  };
  if (sh.on) {
    const off = el("button", "btn sm", "停止共用");
    off.onclick = () => set(false);
    row.append(el("span", "chip ok", "ComfyUI已經能用xConsole下載的畫圖模型"), el("span", "spacer"), off);
    return row;
  }
  const on = el("button", "btn", "讓ComfyUI也能用xConsole下載的畫圖模型");
  on.onclick = () => {
    const bodyNode = el("div");
    bodyNode.append(el("p", null, "會在這個檔的最後加一段設定，其他內容不動；原檔先備份成同名的 .xconsole-bak："),
      el("p", "mono small", sh.file),
      el("p", null, "之後ComfyUI的模型選單也會列出在xConsole「下載畫圖模型」下載的模型，同一份檔兩邊用，不用重複下載。ComfyUI要重新打開才會讀到；按「停止共用」會把這一段拿掉。"));
    modal({ title: "改ComfyUI的模型路徑設定", confirmText: "同意並加入", bodyNode, onConfirm: () => set(true) });
  };
  row.append(on, el("span", "small muted", "同一個模型不用下載兩次，省硬碟空間"));
  return row;
}

function comfyPrefs(st, reload) {
  const row = el("div", "slot-actions comfy-prefs");
  const lb = el("label", "small");
  const ck = el("input");
  ck.type = "checkbox";
  ck.checked = !!st.hide_bundle;
  ck.disabled = !!st.bundled;
  lb.append(ck, document.createTextNode(" 不提供一鍵安裝的內建ComfyUI（只接自己裝的）"));
  ck.onchange = async (e) => {
    const hide = e.target.checked;
    try { await api("/api/comfy/prefs", { method: "POST", body: { hide_bundle: hide } }); } catch (ex) { toast(ex.message, "bad"); e.target.checked = !hide; return; }
    reload("conn");
  };
  row.append(lb, ...(st.bundled ? [el("span", "small muted", "正在用內建版，要先改接自己裝的才能關掉")] : []));
  return row;
}

function comfyUrlCard(st, reload) {
  const c = card("自己裝的ComfyUI網址", "ComfyUI可以在這台，也可以在別台；在別台要用 --listen 啟動");
  const fUrl = textInput(st.url || "", "例：http://127.0.0.1:8188");
  const fKey = el("input");
  fKey.type = "password";
  fKey.autocomplete = "off";
  fKey.placeholder = st.key_set ? "已設定；空白＝保留原金鑰" : "選填：ComfyUI前面有反向代理或登入外掛才需要";
  const clearKey = el("label", "small");
  const ck = el("input");
  ck.type = "checkbox";
  clearKey.append(ck, document.createTextNode(" 清掉已存的金鑰"));
  clearKey.hidden = !st.key_set;
  const fCa = el("textarea", "short mono");
  fCa.placeholder = "-----BEGIN CERTIFICATE-----\n（選填）對方是https且用自建CA或自簽憑證時，貼上對方的CA憑證";
  const caBox = fieldBox("對方的CA憑證", fCa, st.ca_set ? "已匯入一張；貼新的會換掉，空白＝保留" : "不提供關閉憑證驗證的選項：匯入對方的CA才是正確做法");
  const find = el("button", "btn sm", "找本機的ComfyUI");
  const found = el("div", "comfy-found");
  find.onclick = async () => {
    find.disabled = true;
    found.textContent = "找找看 8188、8000、8189 這幾個埠，以及納管的每台機器…";
    let r;
    try { r = await api("/api/comfy/detect"); } catch (ex) { found.textContent = ex.message; find.disabled = false; return; }
    find.disabled = false;
    found.textContent = "";
    if (!r.found.length) {
      found.appendChild(el("p", "small muted", "沒找到正在執行的ComfyUI。ComfyUI要開著才找得到：桌面版要把程式打開（8000埠），可攜版要執行它的 run_*.bat（8188埠）；"
        + "在別台的話要加 --listen，然後把網址填在上面。只指定資料夾不會連上。"));
      return;
    }
    r.found.forEach((f) => {
      const b = el("button", "btn sm", `用這個：${f.url}${f.version ? `（ComfyUI ${f.version}）` : ""}`);
      b.onclick = () => { fUrl.value = f.url; fUrl.focus(); };
      found.appendChild(b);
    });
  };
  const err = el("div");
  const result = el("div");
  const save = el("button", "btn primary", "儲存並測試");
  const test = el("button", "btn", "重新測試");
  test.hidden = !st.configured;
  const disconnect = el("button", "btn danger", "中斷串接");
  disconnect.hidden = !st.configured;
  const showResult = (r) => {
    result.textContent = "";
    result.appendChild(el("p", "note " + (r.online ? "ok" : "bad"), r.online
      ? `連上了：ComfyUI ${r.version || "（沒有回報版本）"}${(r.devices || [])[0]?.name ? `，${r.devices[0].name}` : ""}`
      : `沒連上：${r.error}`));
  };
  save.onclick = async () => {
    errNote(err, "");
    save.disabled = true;
    let r;
    try {
      r = await api("/api/comfy/settings", { method: "POST", body: { url: fUrl.value.trim(), key: fKey.value.trim(), clear_key: ck.checked,
        ...(fCa.value.trim() ? { ca_pem: fCa.value.trim() } : {}) } });
    } catch (ex) { errNote(err, ex.message); save.disabled = false; return; }
    save.disabled = false;
    fKey.value = "";
    S.comfyModels = null;
    if (r.online) { toast(`已連上 ComfyUI ${r.version || ""}`, "ok"); reload("conn"); } else showResult(r);
  };
  test.onclick = async () => {
    test.disabled = true;
    try { showResult(await api("/api/comfy/test", { method: "POST", body: {} })); } catch (ex) { errNote(err, ex.message); }
    test.disabled = false;
  };
  disconnect.onclick = () => modal({ title: "中斷ComfyUI串接", danger: true, confirmText: "中斷",
    bodyNode: el("p", null, "清掉網址、金鑰與CA憑證；匯入的工作流與已產出的圖片、影片都留著，之後重新連上就能再用。"),
    onConfirm: async () => {
      try { await api("/api/comfy/settings", { method: "POST", body: { url: "" } }); } catch (ex) { toast(ex.message, "bad"); return; }
      reload("conn");
    } });
  const acts = el("div", "slot-actions");
  acts.append(find, el("span", "spacer"), disconnect, test, save);
  c.append(fieldBox("網址", fUrl, "ComfyUI預設是 8188 埠；ComfyUI桌面版是 8000。網際網路上的ComfyUI一律用https"),
    found, fieldBox("金鑰", fKey, "只放在 Authorization 標頭送出，不會出現在網址；存的時候加密"), clearKey, caBox, err, result, acts);
  return c;
}

/* ---- 內建ComfyUI：ComfyUI、Python、PyTorch與所有套件包成一份離線套件，依顯示卡分版；
   下載在背景跑（可以關掉頁面、可以取消、重按接著下載），沒有網路的機器從資料夾裝。 */
const COMFY_PHASE = { start: "準備中", download: "下載中", mirror: "等學校的主控台準備安裝檔", verify: "檢查下載的檔案是否完整", extract: "安裝中", check: "檢查顯示卡", ready: "啟動ComfyUI", done: "裝好了" };
const COMFY_SERVICE = { active: "執行中", activating: "啟動中", inactive: "已停止", failed: "啟動失敗", deactivating: "停止中" };

function comfyBundle(st, reload) {
  const c = card("內建ComfyUI", "確認下面幾項後按「一鍵安裝」。下載和安裝都在背景進行，可以先去做別的事");
  const nodes = (S.fleet?.nodes || []).filter((n) => n.online);
  if (!nodes.length) { c.appendChild(el("p", "note warn", "沒有連得上的機器。")); return c; }
  const fNode = selectInput(nodes.map((n) => [n.id, n.name]), st.bundled || nodes[0].id);
  const inner = el("div");
  c.append(fieldBox("裝在哪台", fNode, "裝在要拿來產圖的那台電腦；只有一台就不用改"), inner);
  let timer = null;
  const draw = async () => {
    clearTimeout(timer);
    loading(inner);
    let b;
    try { b = await api(`/api/node/${fNode.value}/comfy/bundle`); } catch (ex) { inner.textContent = ""; errNote(inner, ex.message); return; }
    if (!inner.isConnected) return;
    inner.textContent = "";
    comfyBundleBody(inner, b, fNode.value, st, reload, draw, (t) => { timer = t; });
  };
  fNode.onchange = draw;
  draw();
  return c;
}

function comfyBundleBody(inner, b, nid, st, reload, redraw, setTimer) {
  const job = b.job && b.job.state !== "done" ? b.job : null;
  const using = st.bundled === nid;
  if (!b.supported) { inner.appendChild(el("p", "note warn", b.pick_why)); return; }
  if (!b.pin) { inner.appendChild(el("p", "note warn", "這一版xConsole沒有附ComfyUI套件的版本資訊，請先更新xConsole。")); return; }
  const inst = b.installed;
  if (b.managed && !inst) {
    inner.appendChild(el("p", "note", "這台由學校統一管理：ComfyUI由老師在學校的主控台替全班安裝，裝好後這裡就會出現「打開ComfyUI」。"));
    return;
  }
  if (inst) {
    const line = el("div", "comfy-status small");
    const svc = el("span", "chip " + (b.service === "active" ? "ok" : b.service === "failed" ? "bad" : ""), COMFY_SERVICE[b.service] || b.service || "");
    line.append(svc, el("span", null, `ComfyUI ${inst.comfyui}`),
      el("span", "muted", inst.device === "cpu" ? "只用處理器" : `${inst.device_name || inst.device}`),
      el("span", "muted", comfyTargetLabel(b, inst.target)));
    if (using) line.appendChild(el("span", "chip ok", "主控台正在用這台"));
    inner.appendChild(line);
    if (inst.device === "cpu" && !String(inst.target).endsWith("-cpu")) {
      inner.appendChild(el("p", "note warn", "這次裝的版本沒用到顯示卡，產圖會很慢。請更新顯示卡的驅動程式，或在下面換成符合這台顯示卡的版本重裝。"));
    }
    inner.appendChild(el("p", "assume", `模型放在${inst.models}；產出的圖片和影片放在${inst.data}。換版本或重裝都不會刪掉它們。`));
    inner.appendChild(comfyLearn(b, nid, () => startPoll()));
    const acts = el("div", "slot-actions");
    const run = b.service === "active";
    const bStart = el("button", "btn " + (run ? "" : "primary"), run ? "重新啟動" : "啟動");
    const bStop = el("button", "btn", "停止");
    bStop.hidden = !run;
    const auto = el("label", "small");
    const ck = el("input");
    ck.type = "checkbox";
    ck.checked = !!b.enabled;
    auto.append(ck, document.createTextNode(" 開機時自動啟動"));
    const bUse = el("button", "btn primary", "主控台改用這台的ComfyUI");
    bUse.hidden = using;
    const bLog = el("button", "btn sm", "看記錄");
    const bDel = el("button", "btn danger sm", "解除安裝");
    const ctl = async (action, extra = {}) => {
      try { await api(`/api/node/${nid}/comfy/bundle/ctl`, { method: "POST", body: { action, ...extra } }); } catch (ex) { toast(ex.message, "bad"); return false; }
      return true;
    };
    bStart.onclick = async () => { bStart.disabled = true; if (await ctl(run ? "restart" : "start")) { toast("ComfyUI啟動中，第一次要載入約半分鐘"); setTimeout(() => reload("conn"), 8000); } bStart.disabled = false; };
    bStop.onclick = async () => { if (await ctl("stop")) reload("conn"); };
    ck.onchange = async (e) => {
      const on = e.target.checked;
      if (!(await ctl(on ? "enable" : "disable"))) e.target.checked = !on;
    };
    bUse.onclick = async () => {
      bUse.disabled = true;
      try { await api("/api/comfy/bundle/use", { method: "POST", body: { node: nid } }); } catch (ex) { toast(ex.message, "bad"); bUse.disabled = false; return; }
      toast("主控台已改用內建的ComfyUI", "ok");
      reload("conn");
    };
    const logBox = el("pre", "log build-log");
    logBox.hidden = true;
    bLog.onclick = async () => {
      if (!logBox.hidden) { logBox.hidden = true; return; }
      try { logBox.textContent = (await api(`/api/node/${nid}/comfy/bundle/log`)).lines.join("\n") || "（還沒有記錄）"; } catch (ex) { logBox.textContent = ex.message; }
      logBox.hidden = false;
    };
    bDel.onclick = () => {
      const purge = el("input");
      purge.type = "checkbox";
      const lb = el("label", "small");
      lb.append(purge, document.createTextNode(" 連模型、上傳與產出的檔案一起刪掉（不能復原）"));
      const bodyNode = el("div");
      bodyNode.append(el("p", null, "停止並移除ComfyUI程式與執行環境。模型與產出預設留著，之後重裝會接著用。"), lb);
      modal({ title: "解除安裝內建ComfyUI", danger: true, confirmText: "解除安裝", bodyNode, hasInput: true,
        onConfirm: async () => { if (await ctl("uninstall", { purge: purge.checked })) reload("conn"); } });
    };
    if (b.managed) {
      acts.append(el("span", "small muted", "這台由學校統一管理：啟動、停止、換版由老師處理"), el("span", "spacer"), bLog, bUse);
    } else acts.append(bStart, bStop, auto, el("span", "spacer"), bLog, bDel, bUse);
    inner.append(acts, logBox);
  }
  // 安裝（或換版）：選版本與來源
  const box = el("div", inst ? "comfy-reinstall" : "");
  const choices = b.choices || [];
  const fT = selectInput(choices.map((x) => [x.target, `${x.label}・下載${fmt(x.gib)} GiB`]), job?.target || inst?.target || b.pick);
  const why = el("div", "assume", b.pick ? `建議：${comfyTargetLabel(b, b.pick)}（${b.pick_why}）` : b.pick_why);
  const src = selectInput([["net", "從網路下載（建議）"], ["local", "從這台電腦的資料夾安裝（給沒有網路的電腦：先把安裝檔複製進來）"]], b.local.length ? "local" : "net");
  const fDir = textInput(b.local[0] || "", "放著離線套件的資料夾");
  const dirBox = fieldBox("安裝檔放在哪個資料夾", fDir,
    "把xconsole-comfyui-manifest.json和這個版本的所有.tar.xz.001、.002…安裝檔放在同一個資料夾。" + (b.local.length ? `這台找到：${b.local.join("、")}` : ""));
  const need = el("div", "assume");
  const sync = () => {
    dirBox.hidden = src.value !== "local";
    const x = choices.find((y) => y.target === fT.value);
    const short = x && b.free_gib !== null && x.gib + x.unpacked_gib + 2 > b.free_gib;
    need.textContent = x ? `要下載${fmt(x.gib)} GiB，裝好後約佔${fmt(x.unpacked_gib)} GiB；這台的硬碟還有${fmt(b.free_gib)} GiB，${short ? "不夠，請先清出空間" : "夠用"}。` : "";
    need.className = short ? "assume bad-t" : "assume";
  };
  fT.onchange = src.onchange = sync;
  if (b.manifest_error && !choices.length) box.appendChild(el("p", "note warn", `拿不到套件清單：${b.manifest_error}。沒有網路的機器請選「從這台的資料夾安裝」。`));
  if (choices.length) box.appendChild(fieldBox(inst ? "換版本或重裝" : "版本", fT, null));
  box.append(why, fieldBox("來源", src, null), dirBox, need);
  const prog = el("div", "dl");
  const head = el("div", "small");
  const bar = el("div", "bar");
  const seg = el("div", "seg");
  bar.appendChild(seg);
  const meta = el("div", "small muted");
  prog.append(head, bar, meta);
  const go = el("button", "btn " + (inst ? "" : "primary"), inst ? "重新安裝" : "一鍵安裝");
  const stop = el("button", "btn", "取消");
  const acts = el("div", "slot-actions");
  acts.append(go, stop, el("span", "spacer"));
  box.append(acts, prog);
  box.removeChild(prog);
  if (b.managed) { /* 學生自己的電腦：安裝與換版由老師做 */ } else if (inst) {
    const more = el("details");
    more.appendChild(el("summary", "small", "換版本或重新安裝"));
    more.appendChild(box);
    more.open = !!job && job.kind !== "starter";
    inner.appendChild(more);
  } else inner.appendChild(box);
  inner.appendChild(prog);
  sync();
  const paint = (j) => {
    const running = j && j.state === "running";
    go.hidden = running;
    stop.hidden = !running;
    fT.disabled = src.disabled = fDir.disabled = running;
    prog.hidden = !j;
    if (!j) return;
    const pct = j.total_bytes ? Math.min(100, (j.done_bytes / j.total_bytes) * 100) : 0;
    seg.style.width = `${pct.toFixed(1)}%`;
    const what = j.kind === "starter" ? "下載練習用的模型" : "安裝";
    stop.hidden = !running;
    if (running && j.kind === "starter" && stop.parentNode !== prog) prog.appendChild(stop);   // 安裝區收在摺疊裡，取消鈕要看得到
    head.textContent = j.state === "failed" ? `${what}失敗：${j.error}` : j.state === "cancelled" ? "已取消；再按一次會接著下載"
      : (COMFY_PHASE[j.phase] || j.phase) + (j.file && j.files > 1 ? `：第${Math.min(j.files_done + 1, j.files)}／${j.files}個檔` : "");
    head.className = j.state === "failed" ? "small bad-t" : "small";
    meta.textContent = [`${fmt(j.done_bytes / 1073741824)}／${fmt(j.total_bytes / 1073741824)} GiB`,
      running && j.speed ? fmtSpeed(j.speed) : null, running ? etaText(j.eta) : null, j.note, ...(j.warnings || [])].filter(Boolean).join("・");
  };
  const poll = async () => {
    if (!inner.isConnected) return;
    let s;
    try { s = await api(`/api/node/${nid}/comfy/bundle`); } catch (ex) { meta.textContent = `讀不到進度：${ex.message}`; setTimer(setTimeout(poll, 4000)); return; }
    if (!inner.isConnected) return;
    paint(s.job);
    if (s.job && s.job.state === "running") { setTimer(setTimeout(poll, 2000)); return; }
    if (s.job && s.job.state === "done" && s.job.kind === "starter") {
      toast("練習用的模型下載好了，打開ComfyUI就能直接產圖", "ok");
      redraw();
      return;
    }
    if (s.job && s.job.state === "done") {
      toast("ComfyUI裝好了", "ok");
      if (!st.configured || st.bundled === nid) {
        try { await api("/api/comfy/bundle/use", { method: "POST", body: { node: nid } }); } catch (ex) { toast(ex.message, "bad"); }
      }
      reload("conn");
    }
  };
  go.onclick = async () => {
    go.disabled = true;
    try {
      await api(`/api/node/${nid}/comfy/bundle/install`, { method: "POST",
        body: { target: fT.value || "auto", ...(src.value === "local" ? { local: fDir.value.trim() } : {}) } });
      poll();
    } catch (ex) { toast(ex.message, "bad"); } finally { go.disabled = false; }
  };
  stop.onclick = async () => {
    try { await api(`/api/node/${nid}/comfy/bundle/cancel`, { method: "POST", body: {} }); } catch (ex) { toast(ex.message, "bad"); }
  };
  function startPoll() { poll(); }
  paint(job);
  if (job && job.state === "running") poll();
}

/* 學生學ComfyUI要的兩樣：打得開ComfyUI自己的節點編輯畫面，以及一顆內建範本直接能跑的入門模型 */
function comfyLearn(b, nid, onStarted) {
  const box = el("div", "comfy-learn");
  const row = el("div", "slot-actions");
  if (b.editor) {
    const a = el("a", "btn primary", "打開ComfyUI");
    a.href = b.editor;
    a.target = "_blank";
    a.rel = "noopener";
    row.appendChild(a);
    row.appendChild(el("span", "small muted", "會開一個新視窗；左邊的「範本」有現成的例子（用文字產圖、用圖改圖、把圖放大），點一個再按「執行」就能看到結果"));
  } else if (b.service !== "active") {
    row.appendChild(el("span", "small muted", "ComfyUI啟動後，這裡會出現「打開ComfyUI」"));
  } else {
    row.appendChild(el("span", "small muted", `ComfyUI只能在裝它的那台電腦上打開：請到那台打開xConsole，或在那台的瀏覽器開http://127.0.0.1:${b.installed.port}`));
  }
  box.appendChild(row);
  const s = b.starter;
  if (s) {
    const r2 = el("div", "slot-actions");
    if (s.have) r2.appendChild(el("span", "chip ok", `練習用的模型（${s.label}）已經下載好了`));
    else if (b.managed) r2.appendChild(el("span", "small muted", `練習用的模型（${s.label}）還沒下載，請老師在學校的主控台替全班下載`));
    else {
      const go = el("button", "btn", `下載練習用的模型（${s.label}，${fmt(s.gib)} GiB）`);
      go.onclick = async () => {
        go.disabled = true;
        try { await api(`/api/node/${nid}/comfy/bundle/starter`, { method: "POST", body: {} }); onStarted(); }
        catch (ex) { toast(ex.message, "bad"); go.disabled = false; }
      };
      r2.append(go, el("span", "small muted", "第一次用要先下載：ComfyUI範本裡的例子要用這個模型才產得出圖。下載好之後打開ComfyUI，直接按「執行」就會出圖"));
    }
    box.appendChild(r2);
  }
  return box;
}

function comfyTargetLabel(b, t) {
  return (b.choices || []).find((x) => x.target === t)?.label || (t === b.pick && b.pick_label) || t;
}

function comfyFolder(st, reload) {
  const c = card("ComfyUI資料夾", "可以略過。指定ComfyUI裝在哪個資料夾，這裡才列得出它有哪些模型；ComfyUI本身還是要開著才連得上");
  const nodes = (S.fleet?.nodes || []).filter((n) => n.online);
  const f = st.folder;
  const fNode = selectInput(nodes.map((n) => [n.id, n.name]), f?.node);
  const path = el("div", "mono small", f ? f.path : "還沒指定");
  const pick = el("button", "btn sm", f ? "換一個資料夾" : "選資料夾");
  const rescan = el("button", "btn sm", "重新掃描");
  const clear = el("button", "btn sm", "不指定");
  rescan.hidden = clear.hidden = !f;
  const list = el("div");
  const err = el("div");
  const show = (r) => {
    list.textContent = "";
    const total = Object.values(r.folders).reduce((a, x) => a + x.length, 0);
    list.appendChild(el("p", "small muted", `${r.models}：共 ${total} 個模型檔${r.truncated ? "（太多了，只列前 2000 個）" : ""}。這些檔案歸ComfyUI管，xConsole只讀清單，不會刪除或搬動；要刪請在ComfyUI或檔案總管裡刪。`));
    const box = el("div", "scrollbox comfy-models");
    Object.entries(r.folders).forEach(([sub, rows]) => {
      box.appendChild(el("h4", "pick-h", `${sub}（${rows.length}）`));
      if (!rows.length) box.appendChild(el("p", "small muted", "沒有模型檔"));
      rows.forEach((m) => {
        const row = el("div", "comfy-model small");
        row.append(el("span", "mono", m.name), el("span", "muted", `${fmt(m.gib, 2)} GiB`));
        box.appendChild(row);
      });
    });
    list.appendChild(box);
  };
  const save = async (p) => {
    errNote(err, "");
    let r;
    try { r = await api("/api/comfy/folder", { method: "POST", body: { node: fNode.value, path: p } }); } catch (ex) { errNote(err, ex.message); return; }
    toast(p ? "已指定ComfyUI資料夾" : "已改成不指定", "ok");
    S.comfyModels = p ? r : null;
    reload("conn");
  };
  pick.onclick = () => {
    const n = nodes.find((x) => x.id === fNode.value);
    if (n) openFolderBrowser(n, save, { kind: "comfy" });
  };
  clear.onclick = () => save("");
  rescan.onclick = async () => {
    rescan.disabled = true;
    try { S.comfyModels = await api("/api/comfy/models"); show(S.comfyModels); } catch (ex) { errNote(err, ex.message); }
    rescan.disabled = false;
  };
  if (!nodes.length) c.appendChild(el("p", "note warn", "沒有連得上的機器：ComfyUI資料夾要在納管的機器上（代理會幫忙列出模型）。"));
  const row = el("div", "slot-actions");
  row.append(path, el("span", "spacer"), clear, rescan, pick);
  c.append(fieldBox("在哪台機器", fNode, "ComfyUI跟xConsole在同一台就選這台"), row, err, list);
  if (f && S.comfyModels) show(S.comfyModels);
  else if (f) api("/api/comfy/models").then((r) => { S.comfyModels = r; if (list.isConnected) show(r); }).catch((ex) => errNote(err, ex.message));
  return c;
}

/* ---------------------------------------------------------------- 2 工作流 */

function comfyWorkflows(body, st, kind, reload) {
  const imp = card("匯入工作流", "ComfyUI存的 .json 或「匯出（API）」的 .json 都可以");
  if (!st.online) imp.appendChild(el("p", "note warn", "要先連上ComfyUI才能匯入：系統要讀ComfyUI的節點定義，才看得懂工作流、檢查缺什麼。"));
  const file = el("input");
  file.type = "file";
  file.accept = ".json,application/json";
  file.hidden = true;
  const pick = el("button", "btn sm", "選 .json 檔");
  const picked = el("span", "small muted", "還沒選檔案");
  const fName = textInput("", "例：Z-Image 文生圖");
  fName.maxLength = 60;
  const fKind = selectInput([["auto", "自動判斷（看輸出節點）"], ["image", "圖片"], ["video", "影片"]], "auto");
  const err = el("div");
  const go = el("button", "btn primary", "匯入");
  go.disabled = !st.online;
  let text = null;
  pick.onclick = () => file.click();
  file.onchange = async (e) => {
    const input = e.currentTarget;
    const f = input.files[0];
    input.value = "";
    if (!f) return;
    if (f.size > 5 * 1024 * 1024) { toast("工作流檔最大 5 MB", "bad"); return; }
    text = await f.text();
    picked.textContent = `${f.name}（${fmt(f.size / 1024, 0)} KB）`;
    if (!fName.value.trim()) fName.value = f.name.replace(/\.json$/i, "").slice(0, 60);
  };
  go.onclick = async () => {
    errNote(err, "");
    if (!text) { errNote(err, "先選一個 .json 檔"); return; }
    go.disabled = true;
    let r;
    try { r = await api("/api/comfy/workflows/import", { method: "POST", body: { name: fName.value.trim(), kind: fKind.value, workflow: text } }); } catch (ex) {
      go.disabled = false;
      const p = el("div", "note bad");
      p.appendChild(el("strong", null, "沒有匯入"));
      (ex.data?.problems || [ex.message]).forEach((t) => p.appendChild(el("div", null, t)));
      (ex.data?.warnings || []).forEach((t) => p.appendChild(el("div", "small", t)));
      err.appendChild(p);
      return;
    }
    go.disabled = false;
    toast(`已匯入「${r.workflow.name}」（${COMFY_KIND[r.workflow.kind]}）`, "ok");
    if (r.warnings.length) S.comfyImportWarn = r.warnings;
    reload("wf");
  };
  const acts = el("div", "slot-actions");
  acts.append(pick, picked, el("span", "spacer"), go);
  const fr = el("div", "form-row");
  fr.append(fieldBox("名稱", fName), fieldBox("分類", fKind, "影片＝輸出節點是儲存影片這類"));
  imp.append(file, fr, acts, err);
  if (S.comfyImportWarn) {
    const w = el("div", "note warn");
    w.appendChild(el("strong", null, "匯入了，但還不能產生"));
    S.comfyImportWarn.forEach((t) => w.appendChild(el("div", null, t)));
    imp.appendChild(w);
    S.comfyImportWarn = null;
  }
  imp.appendChild(el("p", "small muted", "缺節點時：在ComfyUI打開這個工作流，用ComfyUI Manager的「安裝缺失節點」裝好、重啟ComfyUI，再回來匯入。"));
  body.appendChild(imp);

  const lc = card("已匯入的工作流", `${st.workflows.length} 個`);
  if (!st.workflows.length) lc.appendChild(el("p", "small muted", "還沒有。"));
  else {
    const tb = el("table", "api-table");
    tb.innerHTML = "<thead><tr><th>名稱</th><th>分類</th><th>可調整的欄位</th><th>狀態</th><th></th></tr></thead>";
    const tbody = el("tbody");
    st.workflows.forEach((w) => {
      const tr = el("tr");
      tr.appendChild(el("td", null, w.name));
      const k = selectInput([["image", "圖片"], ["video", "影片"]], w.kind);
      k.onchange = async (e) => {
        const sel = e.target;
        try { await api(`/api/comfy/workflows/${w.id}/update`, { method: "POST", body: { name: w.name, kind: sel.value } }); toast("已改分類", "ok"); w.kind = sel.value; } catch (ex) { toast(ex.message, "bad"); sel.value = w.kind; }
      };
      const tk = el("td", "comfy-kind");
      tk.appendChild(k);
      tr.appendChild(tk);
      tr.appendChild(el("td", "small", w.fields.map((f) => f.label).join("、") || "沒有（照原樣跑）"));
      tr.appendChild(el("td", "small nowrap " + (w.warnings.length ? "warn-t" : "ok-t"), w.warnings.length ? `${w.warnings.length} 個問題` : "可以用"));
      if (w.warnings.length) tr.lastChild.title = w.warnings.join("\n");
      const td = el("td", "row-acts");
      const ren = el("button", "btn sm", "改名");
      ren.onclick = () => {
        const i = textInput(w.name);
        i.maxLength = 60;
        const ov = modal({ title: "工作流改名", bodyNode: fieldBox("名稱", i), hasInput: true });
        const e2 = el("div");
        ov.querySelector(".modal").insertBefore(e2, ov.querySelector(".actions"));
        formButton(ov, "儲存", "primary", async () => {
          try { await api(`/api/comfy/workflows/${w.id}/update`, { method: "POST", body: { name: i.value.trim(), kind: w.kind } }); } catch (ex) { errNote(e2, ex.message); return; }
          ov.remove();
          reload("wf");
        });
        imeGuard(i, () => ov.querySelector(".actions .primary").click());
        i.focus();
      };
      const del = el("button", "btn sm danger", "刪除");
      del.onclick = () => modal({ title: `刪除「${w.name}」`, danger: true, confirmText: "刪除",
        bodyNode: el("p", null, "只刪xConsole裡的這份工作流；ComfyUI那邊的檔案與已經產出的圖片、影片都不動。"),
        onConfirm: async () => {
          try { await api(`/api/comfy/workflows/${w.id}/delete`, { method: "POST", body: {} }); } catch (ex) { toast(ex.message, "bad"); return; }
          reload("wf");
        } });
      const pf = el("button", "btn sm", "挑欄位");
      pf.title = "選這個工作流要給人填哪些欄位";
      pf.disabled = !st.online;
      pf.onclick = async () => { pf.disabled = true; try { await comfyPickFields(w, reload); } finally { pf.disabled = false; } };
      td.append(pf, ren, del);
      tr.appendChild(td);
      tbody.appendChild(tr);
    });
    tb.appendChild(tbody);
    const sb = el("div", "scrollbox comfy-wf-list");
    sb.appendChild(tb);
    lc.appendChild(sb);
  }
  body.appendChild(lc);
}

/* ---------------------------------------------------------------- 3 產生 */

function comfyGen(st, kind, toSetup) {
  const wrap = el("div", "grid pair sd-gen comfy-gen");
  const wfs = st.workflows.filter((w) => w.kind === kind);
  const left = card("產生", "用ComfyUI的工作流");
  const right = card("結果");
  wrap.append(left, right);
  const out = el("div", "sd-out");
  const recent = el("div", "scrollbox sd-recent");
  right.append(out, el("h4", "pick-h", "最近產出"), recent);
  const blocked = !st.configured ? "還沒串接ComfyUI。" : !wfs.length ? `還沒有${COMFY_KIND[kind]}類的工作流。` : !st.online ? `ComfyUI連不上：${st.error}` : "";
  if (blocked) {
    const w = el("div", "note warn");
    w.appendChild(document.createTextNode(blocked));
    if (isAdmin()) {
      const b = el("button", "btn sm primary", !st.online ? "去設定連線" : "去匯入工作流");
      b.onclick = toSetup;
      w.appendChild(b);
    } else w.appendChild(document.createTextNode("請找管理員設定。"));
    left.appendChild(w);
  }
  const usable = wfs.find((w) => !w.warnings.length);
  const fWf = selectInput(wfs.map((w) => [w.id, w.name + (w.warnings.length ? "（有問題）" : "")]),
    wfs.some((w) => w.id === S.comfyWf) ? S.comfyWf : usable?.id);
  const fields = el("div", "comfy-fields");
  const form1 = el("div", "sd-form");
  const err = el("div");
  const go = el("button", "btn primary", kind === "video" ? "產生影片" : "產生圖片");
  const row = el("div", "slot-actions sd-foot");
  row.append(el("span", "spacer"), go);
  form1.append(fieldBox("工作流", fWf), fields, err);
  if (wfs.length && st.configured) left.append(form1, row);
  let form = null;
  const wf = () => wfs.find((w) => w.id === fWf.value);
  const build = () => {
    fields.textContent = "";
    const w = wf();
    if (!w) return;
    if (w.warnings.length) {
      const p = el("div", "note warn");
      w.warnings.forEach((t) => p.appendChild(el("div", null, t)));
      fields.appendChild(p);
    }
    form = comfyForm(w);
    fields.appendChild(form.node);
  };
  fWf.onchange = (e) => { S.comfyWf = e.target.value; build(); };
  build();
  go.onclick = async () => {
    errNote(err, "");
    const w = wf();
    if (!w || !form) return;
    go.disabled = true;
    let r;
    try { r = await api("/api/comfy/generate", { method: "POST", body: { workflow: w.id, values: form.values(), images: form.images() } }); } catch (ex) {
      errNote(err, (ex.data?.problems || [ex.message]).join("；"));
      go.disabled = false;
      return;
    }
    comfyWatch(r.id, out, recent, go, kind);
  };

  const ctx = { restore: (j) => {
    if (![...fWf.options].some((o) => o.value === j.wf)) return false;
    fWf.value = j.wf;
    S.comfyWf = j.wf;
    build();
    form.restore(j.values || {});
    return true;
  } };
  const loadRecent = async () => {
    let jobs = [];
    try { jobs = (await api("/api/comfy/jobs")).jobs.filter((j) => j.kind === kind); } catch (ex) { errNote(recent, ex.message); return []; }
    recent.textContent = "";
    if (!jobs.length) recent.appendChild(el("p", "small muted", "還沒有產出。"));
    jobs.forEach((j) => {
      const b = el("button", "sd-job");
      b.dataset.id = j.id;
      b.appendChild(el("span", "small mono", new Date(j.created * 1000).toLocaleString(uiLocale(), { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false })));
      b.appendChild(el("span", "sd-job-p", j.summary || j.wf_name));
      b.appendChild(el("span", "small " + (j.state === "failed" ? "bad-t" : "muted"),
        { running: "產生中", done: `${fmt(j.secs, 0)} 秒`, failed: "失敗", cancelled: "已取消", interrupted: "中斷" }[j.state] || j.state));
      b.onclick = () => (j.state === "running" ? comfyWatch(j.id, out, recent, go, kind) : comfyShow(j, out, recent, ctx));
      recent.appendChild(b);
    });
    return jobs;
  };
  S.comfyReload = loadRecent;
  S.comfyCtx = ctx;
  loadRecent().then((jobs) => {
    const run = jobs.find((j) => j.state === "running");
    if (run) comfyWatch(run.id, out, recent, go, kind);
    else if (jobs[0]) comfyShow(jobs[0], out, recent, ctx);
    else out.appendChild(el("p", "small muted", "左邊填好按「產生」，進度與結果會出現在這裡。"));
  });
  return wrap;
}

const COMFY_FIELD_KIND = { text: "文字", line: "一行文字", image: "圖片", number: "數字", seed: "種子", choice: "選單", bool: "開關" };

// 管理者挑這個工作流要給人填哪些欄位；沒挑過時系統自動判斷
async function comfyPickFields(w, reload) {
  let d;
  try { d = await api(`/api/comfy/workflows/${w.id}/fields`); } catch (ex) { toast(ex.message, "bad"); return; }
  const body = el("div");
  body.appendChild(el("p", "small muted", "勾起來的會出現在「產生」那一頁，名稱可以改成大家看得懂的說法；沒勾的照ComfyUI裡存的設定跑。"));
  const find = textInput("", "找節點或欄位");
  find.setAttribute("aria-label", "找節點或欄位");
  const count = el("span", "small muted");
  const top = el("div", "slot-actions");
  top.append(find, el("span", "spacer"), count);
  const tb = el("table", "api-table");
  tb.innerHTML = "<thead><tr><th>要填</th><th>畫面上的名稱</th><th>節點</th><th>種類</th><th>現在的值</th></tr></thead>";
  const tbody = el("tbody");
  const rows = d.fields.map((f) => {
    const tr = el("tr");
    const cb = el("input");
    cb.type = "checkbox";
    cb.checked = f.on;
    cb.disabled = f.must;
    cb.setAttribute("aria-label", f.label);
    const name = textInput(f.label);
    name.maxLength = 40;
    name.disabled = !f.on;
    imeGuard(name, () => {});
    cb.onchange = (e) => { name.disabled = !e.target.checked; sum(); };
    const cells = [cb, name, el("span", "small", `${f.title}・${f.input}`), el("span", "small nowrap", COMFY_FIELD_KIND[f.kind]), el("span", "small comfy-val", f.kind === "bool" ? (f.value === "True" || f.value === true ? "開" : "關") : String(f.value))];
    cells[2].dataset.i18nSkip = cells[4].dataset.i18nSkip = "";
    cells.forEach((x) => { const td = el("td"); td.appendChild(x); tr.appendChild(td); });
    if (f.must) tr.title = "沒選圖就跑不了，一定要留著";
    tbody.appendChild(tr);
    return { f, tr, cb, name };
  });
  const sum = () => { count.textContent = `已勾 ${rows.filter((r) => r.cb.checked).length} 個，最多 ${d.max} 個`; };
  sum();
  find.oninput = (e) => {
    const q = e.target.value.trim().toLowerCase();
    rows.forEach((r) => { r.tr.hidden = !!q && ![r.name.value, r.f.title, r.f.input].some((t) => String(t).toLowerCase().includes(q)); });
  };
  tb.appendChild(tbody);
  const sb = el("div", "scrollbox comfy-pick");
  sb.appendChild(tb);
  const err = el("div");
  body.append(top, sb, err);
  const ov = modal({ title: `挑「${w.name}」要填的欄位`, bodyNode: body, hasInput: true });
  ov.querySelector(".modal").classList.add("wide");
  const save = async (show) => {
    try { await api(`/api/comfy/workflows/${w.id}/fields`, { method: "POST", body: { show } }); } catch (ex) { errNote(err, ex.message); return; }
    ov.remove();
    toast("已儲存", "ok");
    reload("wf");
  };
  if (d.picked) formButton(ov, "回到自動判斷", "", () => save(null));
  formButton(ov, "儲存", "primary", () => save(rows.filter((r) => r.cb.checked).map((r) => ({ id: r.f.id, label: r.name.value.trim() === r.f.label && !d.picked ? "" : r.name.value.trim() }))));
}

// 工作流可以調整的欄位：提示詞、不要出現的內容、輸入圖片、尺寸與步數這類數字、種子，加上管理者另外挑的
function comfyForm(w) {
  const node = el("div");
  const inputs = {};
  const imgs = {};
  const nums = el("div", "form-row");
  w.fields.forEach((f) => {
    if (f.kind === "text") {
      const t = el("textarea", f.role === "negative" ? "short" : "");
      t.value = f.value || "";
      t.maxLength = 20000;
      t.placeholder = f.role === "negative" ? "不要出現的內容（選填）" : "想要的畫面";
      inputs[f.id] = t;
      node.appendChild(fieldBox(f.label, t));
    } else if (f.kind === "image") {
      const state = { b64: null, mime: null, url: null };
      const fi = el("input");
      fi.type = "file";
      fi.accept = "image/png,image/jpeg,image/webp";
      fi.hidden = true;
      const thumb = el("img", "sd-init-thumb");
      thumb.alt = f.label;
      thumb.hidden = true;
      const pick = el("button", "btn sm", "選一張圖");
      const clear = el("button", "btn sm", "拿掉");
      clear.hidden = true;
      const set = (b64, mime) => {
        if (state.url) URL.revokeObjectURL(state.url);
        state.b64 = b64; state.mime = mime; state.url = null;
        if (b64) state.url = URL.createObjectURL(new Blob([Uint8Array.from(atob(b64), (ch) => ch.charCodeAt(0))], { type: mime }));
        thumb.hidden = clear.hidden = !b64;
        if (b64) thumb.src = state.url; else thumb.removeAttribute("src");
      };
      pick.onclick = () => fi.click();
      clear.onclick = () => set(null, null);
      fi.onchange = async (e) => {
        const input = e.currentTarget;
        const file = input.files[0];
        input.value = "";
        if (!file) return;
        if (file.size > 4 * 1024 * 1024) { toast("圖片最大 4 MB", "bad"); return; }
        if (!["image/png", "image/jpeg", "image/webp"].includes(file.type)) { toast("只收 PNG、JPEG、WebP", "bad"); return; }
        set(await readB64(file), file.type);
      };
      imgs[f.id] = state;
      const r = el("div", "sd-init");
      r.append(fi, thumb, pick, clear);
      node.appendChild(fieldBox(f.label + (f.required ? "" : "（選填）"), r, f.required ? "這個工作流一定要先選一張圖" : "不選就用工作流裡原本那張"));
    } else if (f.kind === "choice") {
      const has = f.options.includes(f.value);
      const s = selectInput([...(has ? [] : [[f.value, f.value]]), ...f.options.map((o) => [o, o])], f.value);
      s.dataset.i18nSkip = "";
      inputs[f.id] = s;
      nums.appendChild(fieldBox(f.label, s));
    } else if (f.kind === "bool") {
      const cb = el("input");
      cb.type = "checkbox";
      cb.checked = !!f.value;
      inputs[f.id] = cb;
      const r = el("label", "check-row");
      r.append(cb, el("span", null, "開"));
      nums.appendChild(fieldBox(f.label, r));
    } else if (f.kind === "line") {
      const i = textInput(f.value);
      i.maxLength = 500;
      imeGuard(i, () => {});
      inputs[f.id] = i;
      nums.appendChild(fieldBox(f.label, i));
    } else {
      const i = numInput(f.kind === "seed" ? -1 : f.value);
      if (f.kind === "seed") { i.min = "-1"; i.step = "1"; } else {
        i.step = f.int ? String(f.step || 1) : "any";
        if (f.min !== undefined) i.min = String(f.min); else i.removeAttribute("min");
        if (f.max !== undefined) i.max = String(f.max);
      }
      inputs[f.id] = i;
      nums.appendChild(fieldBox(f.label, i, f.kind === "seed" ? "-1＝隨機；同種子同設定會產出同一張" : f.min !== undefined && f.max !== undefined ? `${f.min}～${f.max}` : ""));
    }
  });
  if (nums.childElementCount) node.appendChild(nums);
  if (!w.fields.length) node.appendChild(el("p", "small muted", "這個工作流沒有可以在這裡調整的欄位，會照ComfyUI裡存的設定跑。"));
  return {
    node,
    values: () => Object.fromEntries(Object.entries(inputs).map(([k, i]) => [k, i.type === "checkbox" ? i.checked : i.type === "number" ? (i.value === "" ? "" : Number(i.value)) : i.value])),
    images: () => Object.fromEntries(Object.entries(imgs).filter(([, s]) => s.b64).map(([k, s]) => [k, `data:${s.mime};base64,${s.b64}`])),
    restore: (vals) => Object.entries(vals).forEach(([k, v]) => { if (!inputs[k]) return; if (inputs[k].type === "checkbox") inputs[k].checked = !!v; else inputs[k].value = v; }),
  };
}

function comfyWatch(jid, out, recent, go, kind) {
  clearTimeout(S.genTimer);
  out.textContent = "";
  const head = el("div", "small");
  const bar = el("div", "bar");
  const seg = el("div", "seg");
  bar.appendChild(seg);
  const meta = el("div", "small muted mono");
  const cancel = el("button", "btn sm", "取消");
  cancel.onclick = async () => {
    cancel.disabled = true;
    try { await api(`/api/comfy/jobs/${jid}/cancel`, { method: "POST", body: {} }); } catch (ex) { toast(ex.message, "bad"); cancel.disabled = false; }
  };
  const top = el("div", "slot-actions");
  top.append(head, el("span", "spacer"), cancel);
  out.append(top, bar, meta);
  go.disabled = true;
  recent.querySelectorAll(".sd-job").forEach((b) => b.toggleAttribute("aria-current", b.dataset.id === jid));
  const tick = async () => {
    if (!out.isConnected) return;
    let j;
    try { j = await api(`/api/comfy/jobs/${jid}`); } catch (ex) { meta.textContent = "讀不到進度：" + ex.message; S.genTimer = setTimeout(tick, 3000); return; }
    if (!out.isConnected) return;
    const nodePct = j.total_nodes ? (j.done_nodes || 0) / j.total_nodes : 0;
    const stepPct = j.steps ? j.step / j.steps : 0;
    seg.style.width = Math.floor(Math.max(nodePct, stepPct) * 100) + "%";
    head.textContent = `${j.wf_name}：${j.phase || ""}${j.steps ? `　${j.step}/${j.steps} 步` : ""}`;
    meta.textContent = (j.queue ? `前面還有 ${j.queue} 件排隊・` : "") + `已經 ${Math.round(Date.now() / 1000 - j.created)} 秒`
      + (j.live === false ? "・這台ComfyUI沒有即時進度，跑完會自動顯示" : "");
    if (j.state === "running") { S.genTimer = setTimeout(tick, 1500); return; }
    go.disabled = false;
    const jobs = await S.comfyReload?.();
    comfyShow((jobs || []).find((x) => x.id === jid) || j, out, recent, S.comfyCtx);
  };
  tick();
}

function comfyShow(j, out, recent, ctx) {
  clearTimeout(S.genTimer);
  out.textContent = "";
  recent.querySelectorAll(".sd-job").forEach((b) => b.toggleAttribute("aria-current", b.dataset.id === j.id));
  const info = el("div", "small muted", `${j.wf_name}・ComfyUI` + (j.secs ? `・${fmt(j.secs, 0)} 秒` : "") + (j.by ? `・${j.by}` : ""));
  const acts = el("div", "slot-actions");
  const del = el("button", "btn sm danger", "刪除");
  del.onclick = async () => {
    try { await api(`/api/comfy/jobs/${j.id}/delete`, { method: "POST", body: {} }); } catch (ex) { toast(ex.message, "bad"); return; }
    out.textContent = "";
    S.comfyReload?.();
  };
  if (j.state !== "done") {
    out.appendChild(el("p", "note " + (j.state === "failed" ? "bad" : "warn"), j.error || { cancelled: "已取消", interrupted: "中斷了" }[j.state] || j.state));
  } else {
    const box = el("div", "sd-media");
    const url = (i) => `/api/comfy/jobs/${j.id}/output/${i}`;
    const media = (o, i) => {
      const m = el(o.mime.startsWith("video") ? "video" : o.mime.startsWith("audio") ? "audio" : "img");
      m.src = url(i);
      if (m.tagName === "IMG") m.alt = j.summary || j.wf_name; else { m.controls = true; if (m.tagName === "VIDEO") m.loop = true; }
      return m;
    };
    let cur = j.outputs[0];
    box.appendChild(media(cur, 0));
    out.appendChild(box);
    if (j.outputs.length > 1) {
      const strip = el("div", "sd-strip");
      j.outputs.forEach((o, i) => {
        const b = el("button", "sd-thumb" + (o.mime.startsWith("image") ? "" : " comfy-thumb-file"));
        b.setAttribute("aria-label", `第 ${i + 1} 個`);
        if (o.mime.startsWith("image")) { const im = el("img"); im.src = url(i); im.alt = ""; b.appendChild(im); } else b.textContent = String(i + 1);
        b.toggleAttribute("aria-current", i === 0);
        b.onclick = () => {
          box.textContent = "";
          box.appendChild(media(o, i));
          cur = o;
          strip.querySelectorAll(".sd-thumb").forEach((x) => x.toggleAttribute("aria-current", x === b));
        };
        strip.appendChild(b);
      });
      out.appendChild(strip);
    }
    const dl = el("button", "btn sm", "下載");
    dl.onclick = () => { const a = el("a"); a.href = url(j.outputs.indexOf(cur)); a.download = cur.name; document.body.appendChild(a); a.click(); a.remove(); };
    acts.appendChild(dl);
  }
  if (ctx && j.values) {
    const again = el("button", "btn sm", "用同樣的設定");
    again.onclick = () => { if (ctx.restore(j)) toast("已帶入這件的設定（輸入圖片要重新選）", "ok"); else toast("這個工作流已經被刪掉了", "warn"); };
    acts.appendChild(again);
  }
  acts.append(el("span", "spacer"), del);
  out.append(info, acts);
  if (j.summary) out.appendChild(el("p", "sd-prompt small", j.summary));
}

/* 老師替一間教室（一個群組）一次處理：每台依自己的顯示卡自動挑版本；自動更新時只換有變的格子，不重畫整張表 */
function comfyClass() {
  const c = card("全班一起裝", "一次替整個群組（一間教室）安裝ComfyUI、下載練習用的模型、啟動或停止；每台依自己的顯示卡自動挑版本");
  const groups = [...new Set((S.fleet?.nodes || []).filter((n) => !n.managed).map((n) => n.group || "未分類"))];
  const fG = selectInput([["", "全部機器"], ...groups.map((g) => [g, g])], groups.length === 1 ? groups[0] : "");
  const wrap = el("div", "scrollbox comfy-class");
  const tb = el("table", "api-table");
  const thead = el("tr");
  const all = el("input");
  all.type = "checkbox";
  all.checked = true;
  all.setAttribute("aria-label", "全選");
  const th0 = el("th");
  th0.appendChild(all);
  thead.append(th0, ...["機器", "群組", "版本", "ComfyUI", "練習用的模型"].map((t) => el("th", null, t)));
  tb.appendChild(thead);
  wrap.appendChild(tb);
  const note = el("p", "small muted");
  const rows = new Map();
  let data = [], timer = null;
  const status = (r) => {
    if (r.error) return [`連不上：${r.error}`, "bad-t"];
    const j = r.job;
    if (j && j.state === "running") {
      const pct = j.total_bytes ? Math.floor((100 * j.done_bytes) / j.total_bytes) : 0;
      return [`${j.kind === "starter" ? "下載練習用的模型" : COMFY_PHASE[j.phase] || j.phase} ${pct}%`, ""];
    }
    if (j && j.state === "failed") return [`${j.kind === "starter" ? "練習用的模型" : "安裝"}失敗：${j.error}`, "bad-t"];
    if (!r.installed) return ["未安裝", "muted"];
    return [(COMFY_SERVICE[r.service] || r.service || "") + (r.device === "cpu" ? "・只用處理器" : ""), r.service === "active" ? "ok-t" : ""];
  };
  const paint = () => {
    const show = data.filter((r) => !fG.value || r.group === fG.value);
    for (const [id, row] of rows) row.tr.hidden = !show.some((r) => r.id === id);
    for (const r of show) {
      let row = rows.get(r.id);
      if (!row) {
        const ck = el("input");
        ck.type = "checkbox";
        ck.checked = all.checked;
        ck.setAttribute("aria-label", r.name);
        const td0 = el("td");
        td0.appendChild(ck);
        row = { tr: el("tr"), ck, ver: el("td"), st: el("td"), starter: el("td") };
        row.tr.append(td0, el("td", null, r.name), el("td", null, r.group), row.ver, row.st, row.starter);
        tb.appendChild(row.tr);
        rows.set(r.id, row);
      }
      const [txt, cls] = status(r);
      if (row.st.textContent !== txt) row.st.textContent = txt;
      row.st.className = cls;
      const ver = r.installed ? comfyTargetLabel({}, r.target) : r.pick_label || "—";
      if (row.ver.textContent !== ver) row.ver.textContent = ver;
      const sv = r.installed ? (r.starter ? "已下載" : "沒有") : "—";
      if (row.starter.textContent !== sv) row.starter.textContent = sv;
    }
    const busy = data.some((r) => r.job && r.job.state === "running");
    const done = data.filter((r) => r.installed).length;
    note.textContent = `${data.length}台中${done}台已裝好` + (busy ? "；有機器正在處理，這張表每5秒自動更新" : "");
    clearTimeout(timer);
    if (busy && c.isConnected) timer = setTimeout(load, 5000);
  };
  const load = async () => {
    try { data = (await api("/api/comfy/bundle/fleet")).nodes; } catch (ex) { note.textContent = ex.message; return; }
    paint();
  };
  const picked = () => data.filter((r) => (!fG.value || r.group === fG.value) && rows.get(r.id)?.ck.checked).map((r) => r.id);
  const batch = async (action, btn, okText) => {
    const nodes = picked();
    if (!nodes.length) { toast("請至少勾一台", "bad"); return; }
    btn.disabled = true;
    try {
      const out = await api("/api/comfy/bundle/batch", { method: "POST", body: { action, nodes } });
      const bad = out.results.filter((r) => !r.ok);
      toast(bad.length ? `${okText}：${out.results.length - bad.length}台；沒成功的：${bad.map((r) => `${r.name}：${r.error}`).join("；")}`
        : `${okText}：${out.results.length}台`, bad.length ? "bad" : "ok");
    } catch (ex) { toast(ex.message, "bad"); }
    btn.disabled = false;
    setTimeout(load, 1500);
  };
  const bInst = el("button", "btn primary", "一鍵安裝到勾選的機器");
  const bStarter = el("button", "btn", "下載練習用的模型");
  const bStart = el("button", "btn", "啟動");
  const bStop = el("button", "btn", "停止");
  const bMirror = el("button", "btn", "先把套件下載到主控台");
  const bRe = el("button", "btn sm", "重新整理");
  bInst.onclick = () => batch("install", bInst, "開始安裝");
  bStarter.onclick = () => batch("starter", bStarter, "開始下載練習用的模型");
  bStart.onclick = () => batch("start", bStart, "已啟動");
  bStop.onclick = () => batch("stop", bStop, "已停止");
  bRe.onclick = load;
  bMirror.onclick = async () => {
    const targets = [...new Set(data.filter((r) => picked().includes(r.id)).map((r) => r.pick).filter(Boolean))];
    if (!targets.length) { toast("請至少勾一台", "bad"); return; }
    bMirror.disabled = true;
    try {
      const out = await api("/api/mirror/comfyui/prefetch", { method: "POST", body: { targets } });
      toast(`主控台開始下載${out.files.length}個檔；在群組設定勾「內部鏡像」後，教室的機器會跟主控台拿`, "ok");
    } catch (ex) { toast(ex.message, "bad"); }
    bMirror.disabled = false;
  };
  all.onchange = (e) => { for (const row of rows.values()) row.ck.checked = e.target.checked; };
  fG.onchange = paint;
  const acts = el("div", "slot-actions");
  acts.append(bInst, bStarter, bStart, bStop, el("span", "spacer"), bMirror, bRe);
  c.append(fieldBox("群組", fG, null), note, wrap, acts,
    el("p", "assume", "全班同時從網路下載會佔滿學校的對外頻寬：先按「先把套件下載到主控台」，並在群組設定的「模型可以從哪裡取得」勾「內部鏡像」，套件就只由主控台下載一次，教室的機器改跟主控台拿（雜湊照樣核對）。"));
  load();
  return c;
}
