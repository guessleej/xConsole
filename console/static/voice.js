/* 做語音：錄音轉文字、文字念成語音、複製聲音、分離人聲與去雜音。四件事用頁籤切換，做法相同：
   還沒裝元件就在原地安裝，裝好了左邊填、右邊看進度與結果，做過的列在下面。
   跟別頁的串接也在這裡：逐字稿送去對話整理、對話回答念出來、對口型影片選用做好的聲音。 */

const VO_TABS = [["asr", "語音轉文字"], ["tts", "文字轉語音"], ["clone", "複製聲音"], ["sep", "分離與去雜音"]];
const VO_TASKS = { asr: ["asr"], tts: ["tts"], clone: ["clone"], sep: ["separate", "denoise"] };
const VO_PARTS = { asr: ["asr-turbo", "asr-large", "asr-small", "asr-base", "diar"], tts: ["tts-zh", "tts-jk"], clone: ["clone"], sep: ["separate", "denoise"] };
const VO_TASK_NAME = { asr: "語音轉文字", tts: "文字轉語音", clone: "複製聲音", separate: "分離人聲", denoise: "去雜音" };
const VO_TONE = { deep: "渾厚", low: "低沉", mid: "中等", bright: "明亮", high: "高亢", us: "美國口音", uk: "英國口音" };
const VO_LANG = { "": "自動判斷", zh: "中文", en: "英文", ja: "日文", ko: "韓文", yue: "粵語", vi: "越南文", th: "泰文", id: "印尼文",
  fr: "法文", de: "德文", es: "西班牙文", it: "義大利文", pt: "葡萄牙文" };
const VO_STAGE = { read: "讀取聲音", load: "載入模型", diar: "分辨說話的人", asr: "轉成文字", say: "念出來", ref: "聽參考聲音", split: "分離中", clean: "去雜音", mp3: "整理檔案" };
const VO_STATE = { queued: "排隊中", running: "進行中", done: "完成", failed: "沒做成", cancelled: "已取消", interrupted: "中斷了" };
const VO_PHASE = { start: "開始準備", uv: "下載安裝工具", venv: "建立執行環境", pip: "安裝套件", check: "確認套件能用", models: "下載元件", unpack: "解開檔案", done: "完成" };
const VO_FILE = { "voice.mp3": "MP3（檔案小）", "voice.wav": "WAV（原音質）", "vocals.mp3": "人聲 MP3", "vocals.wav": "人聲 WAV", "accompaniment.mp3": "伴奏 MP3",
  "accompaniment.wav": "伴奏 WAV", "clean.mp3": "MP3（檔案小）", "clean.wav": "WAV（原音質）" };
const VO_SAMPLE = { zh: "您好，這是試聽，聽聽看這個聲音喜不喜歡。", en: "Hello, this is a short sample of my voice.", ja: "こんにちは。この声の試し聞きです。", ko: "안녕하세요. 이 목소리를 들어 보세요." };
const VO_PAGE = 6;
// tab：現在哪一頁籤；draft：打到一半的字（切頁籤不會不見）；open：右邊開著哪一件；src：別頁或別件帶過來的聲音
const VO = { tab: "asr", draft: {}, open: {}, page: {}, src: null, flush: null, timer: 0, consent: false };

const voUrl = (n, path) => `/api/node/${n.id}/voice/${path}`;
const voPost = (n, path, body) => api(voUrl(n, path), { method: "POST", body: body || {} });
const voFile = (n, j, name, dl) => voUrl(n, `jobs/${j.id}/file/${name}${dl ? "?download=1" : ""}`);
const voActive = (j) => j.state === "queued" || j.state === "running";
const voTabOf = (task) => VO_TABS.find(([k]) => VO_TASKS[k].includes(task))[0];
const voSize = (b) => (b >= 1073741824 ? `${fmt(b / 1073741824)} GiB` : b >= 1e6 ? `${fmt(b / 1e6, 0)} MB` : `${Math.max(1, Math.round(b / 1e3))} KB`);

function voSave(url) {
  const a = el("a");
  a.href = url;
  a.download = "";
  document.body.appendChild(a);
  a.click();
  a.remove();
}
function voButton(text, cls, fn) {
  const b = el("button", "btn " + cls, text);
  b.type = "button";
  b.onclick = async () => { b.disabled = true; try { await fn(); } catch (ex) { toast(ex.message, "bad"); } finally { b.disabled = false; } };
  return b;
}
// 別頁帶過來：切到這一頁的哪個頁籤、先選好哪個聲音
function voOpen(tab, src) {
  VO.tab = tab;
  VO.src = src || null;
  if (S.view === "voice") viewVoice(); else go("voice");
}

/* ---------------------------------------------------------------- 整頁 */

async function viewVoice() {
  const n = curNode(), wrap = el("div", "wrap"), holder = el("div", "stack");
  $("#main").replaceChildren(wrap);
  wrap.appendChild(holder);
  const tabs = el("div", "tabbar src-switch vo-tabs");
  VO_TABS.forEach(([k, label]) => {
    const b = el("button", null, label);
    if (k === VO.tab) b.setAttribute("aria-current", "true");
    b.onclick = () => { if (k !== VO.tab) voOpen(k); };
    tabs.appendChild(b);
  });
  headActs(tabs);
  clearTimeout(VO.timer);
  if (!n || !n.online) { holder.appendChild(el("p", "note warn", n ? `${n.name} 連不上。` : "還沒有機器。")); return; }
  loading(holder);
  const c = { n, tab: VO.tab, holder };
  try {
    await VO.flush?.();
    [c.st, c.jobs] = await Promise.all([api(voUrl(n, "status")), voJobs(n)]);
  } catch (ex) {
    if (!holder.isConnected) return;
    errNote(holder, ex.message);
    if (ex.data?.old_agent && isAdmin()) holder.appendChild(voButton("去更新", "primary", () => goPage("set:update")));
    return;
  }
  if (!holder.isConnected) return;
  holder.textContent = "";
  if (!c.st.supported) { holder.appendChild(voUnsupported(c.st)); return; }
  c.setup = el("div");
  c.body = el("div");
  c.list = el("div");
  c.parts = el("div");
  holder.append(c.setup, c.body, c.list, c.parts);
  voSetupBox(c);
  voBody(c);
  voList(c);
  voParts(c);
  voPoll(c);
}
const voJobs = async (n) => (await api(voUrl(n, "jobs"))).jobs || [];

function voUnsupported(st) {
  const box = card("這台不支援語音功能"), ul = el("ul", "need-list");
  st.reasons.forEach((r) => ul.appendChild(el("li", null, r)));
  box.append(ul, el("p", "small muted", "可以在右上角換一台機器再試。"));
  return box;
}

const voReady = (c, tab) => c.st.env && VO_PARTS[tab].some((p) => p !== "diar" && c.st.parts[p].ready);
function voBody(c) {
  const ready = voReady(c, c.tab);
  c.body.replaceChildren(ready ? { asr: voAsr, tts: voTts, clone: voClone, sep: voSep }[c.tab](c) : voInstall(c));
  if (!ready && c.jobs.some((j) => j.mine && VO_TASKS[c.tab].includes(j.task))) {     // 元件移除了，做過的還是打得開
    const box = card("結果");
    c.out = el("div", "vo-out");
    c.shown = null;
    box.appendChild(c.out);
    c.body.firstElementChild.after(box);
  }
  if (c.out) voShow(c);
}

// 有東西在做或在安裝才輪詢；每一輪只換有變的那幾個字
function voPoll(c) {
  clearTimeout(VO.timer);
  if (!c.holder.isConnected) return;
  const busy = c.jobs.some(voActive), setting = c.st.setup?.state === "running";
  if (!busy && !setting) return;
  VO.timer = setTimeout(async () => {
    if (!c.holder.isConnected) return;
    try {
      if (busy) await voReload(c);
      if (setting) await voReloadSetup(c);
    } catch (_) { /* 這一輪讀不到，下一輪再試 */ }
    voPoll(c);
  }, document.hidden ? 8000 : 1500);
}
async function voReload(c) {
  c.jobs = await voJobs(c.n);
  if (!c.holder.isConnected) return;
  voList(c);
  if (c.out) voShow(c);
}
async function voReloadSetup(c) {
  const st = await api(voUrl(c.n, "status")), has = (s) => s.env + Object.values(s.parts).map((p) => p.ready).join(), was = has(c.st);
  if (!c.holder.isConnected) return;
  c.st = st;
  voSetupBox(c);
  if (st.setup?.state === "running") return;
  if (st.setup?.state === "done") toast("裝好了，可以開始用", "ok");
  voParts(c);
  if (has(st) === was) { c.body.querySelectorAll("[data-install]").forEach((b) => { b.disabled = false; }); return; }   // 取消或失敗：勾好的選項留著
  // 正在打字就不重畫表單，免得打到一半的字與輸入法狀態不見
  if (!c.body.contains(document.activeElement) || !/^(TEXTAREA|INPUT)$/.test(document.activeElement.tagName)) voBody(c);
}

/* ---------------------------------------------------------------- 安裝元件 */

function voMeta(p) {
  const f = document.createDocumentFragment(), chip = el("span", p.country === "中國" ? "chip cn" : "chip");
  chip.append(el("span", null, p.country), document.createTextNode("・"), el("span", null, p.by));
  f.append(chip, el("span", "small muted", voSize(p.mb * 1e6)), el("span", "small muted", p.license));
  return f;
}

function voInstall(c) {
  const why = { asr: "把錄音或影片變成逐字稿與字幕，還能分辨是誰在說話。全部在這台電腦上做，錄音不會傳到外面。",
    tts: "打字就能念成語音，也會附上字幕檔。全部在這台電腦上做。",
    clone: "錄幾秒鐘，就能用同一個人的聲音念出你打的字。只能用自己的聲音，或已經取得同意的聲音。",
    sep: "把歌曲的人聲跟伴奏分開，或去掉錄音裡的冷氣聲、風聲。" }[c.tab];
  const box = card("第一次用，先安裝元件", why);
  if (!isAdmin()) { box.appendChild(el("p", "note warn", "這台還沒安裝這項功能，請管理員到這一頁按「安裝」。")); return box; }
  const st = c.st, rows = el("div", "vo-pick"), sum = el("div", "assume"), picks = new Set();
  const row = (id, type, on) => {
    const p = st.parts[id], r = el("label", "vo-part"), i = el("input"), t = el("div"), h = el("div", "vo-part-h");
    i.type = type;
    i.name = "vo-part-" + type;
    i.checked = on;
    i.disabled = p.ready;
    if (on) picks.add(id);
    i.onchange = (e) => {
      if (type === "radio") VO_PARTS.asr.forEach((x) => { if (x !== "diar") picks.delete(x); });
      if (e.target.checked) picks.add(id); else picks.delete(id);
      total();
    };
    h.append(el("b", null, p.use), ...(id === st.asr_suggest ? [el("span", "chip ok", "這台建議")] : []));
    const m = el("div", "vo-part-m");
    m.append(el("span", "small", p.title), voMeta(p));
    t.append(h, m);
    r.append(i, t);
    return r;
  };
  const total = () => {
    const mb = [...picks].reduce((a, p) => a + (st.parts[p].ready ? 0 : st.parts[p].mb), 0) + (st.env ? 0 : 400);
    sum.textContent = `要下載約 ${voSize(mb * 1e6)}，存放位置剩 ${fmt(st.disk_free_gib, 0)} GiB。中途斷線或取消，再按一次會接著下載。`;
  };
  if (c.tab === "asr") {
    st.asr_suggest && VO_PARTS.asr.slice(0, 4).forEach((id) => rows.appendChild(row(id, "radio", id === st.asr_suggest)));
    rows.appendChild(row("diar", "checkbox", true));
  } else VO_PARTS[c.tab].forEach((id) => rows.appendChild(row(id, "checkbox", id !== "tts-jk")));
  total();
  const acts = el("div", "slot-actions"), go2 = voButton("安裝", "primary", () => {
    if (!picks.size) throw new Error("至少選一項");
    return voSetup(c, [...picks]);
  });
  go2.dataset.install = "";
  go2.disabled = st.setup?.state === "running";
  acts.append(go2, sum);
  box.append(rows, acts);
  return box;
}

async function voSetup(c, parts) {
  await voPost(c.n, "setup", { parts });
  await voReloadSetup(c);
  voPoll(c);
}

function voSetupBox(c) {
  const j = c.st.setup;
  if (!j || j.state === "done") { c.setup.replaceChildren(); c.prog = null; return; }
  if (!c.prog) {
    const box = card("安裝元件"), head = el("div", "small"), bar = el("div", "bar"), seg = el("div", "seg"), meta = lipMeta("small muted"), dl = el("div", "dl");
    const stop = voButton("取消", "sm", async () => { await voPost(c.n, "setup/cancel"); });
    bar.appendChild(seg);
    dl.append(head, bar, meta);
    box.appendChild(dl);
    if (isAdmin()) { const a = el("div", "slot-actions"); a.appendChild(stop); box.appendChild(a); }
    c.setup.replaceChildren(box);
    c.prog = { head, seg, meta, stop, bar };
  }
  const p = c.prog, run = j.state === "running";
  p.stop.hidden = !run;
  p.bar.hidden = !isAdmin();
  p.head.className = j.state === "failed" ? "small bad-t" : "small";
  setText(p.head, !isAdmin() ? (run ? "管理員正在安裝語音元件，裝好就能用。" : "上次安裝沒有完成，請管理員再裝一次。")
    : j.state === "failed" ? `安裝失敗：${j.error}` : j.state === "cancelled" ? "已取消；再按一次「安裝」會接著下載" : VO_PHASE[j.phase] || "安裝中");
  if (!isAdmin()) return;
  p.seg.style.width = `${j.total_bytes ? Math.min(100, (j.done_bytes / j.total_bytes) * 100).toFixed(1) : 0}%`;
  const net = ["uv", "models"].includes(j.phase);
  p.meta.set([net && j.total_bytes && `已下載 ${voSize(j.done_bytes)}／${voSize(j.total_bytes)}`, run && net && j.speed && `每秒 ${fmt(j.speed / 1e6)} MB`, run && net && j.eta && `還要約 ${lipDur(j.eta)}`]);
}

// 表單裡用到、但還沒裝的那一項：當場給安裝按鈕，不讓人送出後才知道
function voNeed(c, id) {
  const p = c.st.parts[id], box = el("div", "note warn vo-need");
  if (p.ready) return null;
  box.appendChild(el("span", null, isAdmin() ? `要先安裝「${p.title}」（${voSize(p.mb * 1e6)}）。` : `這台還沒安裝「${p.title}」，請管理員到這一頁安裝。`));
  if (isAdmin()) box.appendChild(voButton("安裝", "sm primary", () => voSetup(c, [id])));
  return box;
}

/* ---------------------------------------------------------------- 聲音從哪裡來：選檔、現場錄、或接著用做好的 */

function voSource(c, label, sync) {
  const pick = lipPicker(c.n, "voice", () => sync()), box = el("div"), from = el("div", "note vo-from");
  const rec = voRecorder((file) => pick.put(file));
  pick.node.querySelector(".slot-actions").insertBefore(rec, pick.node.querySelector(".slot-actions").children[1]);
  const src = { body: () => (VO.src ? { from_job: VO.src.job, from_file: VO.src.file } : pick.up ? { up: pick.up } : null),
    // 送出後檔案就在那一件工作裡：換個語言、模型或強度再做一次，不用重新上傳
    sent: (job) => { VO.src = { job, file: "input", title: VO.src?.title || pick.name() }; pick.clear(); paint(); },
    why: () => (pick.busy ? "檔案還在上傳，等一下再按" : src.body() ? "" : "先選一個錄音或影片") };
  const paint = () => {
    from.hidden = !VO.src;
    pick.node.hidden = !!VO.src;
    if (VO.src) {
      const t = el("span", null, VO.src.title), x = el("button", "link-btn", "改選別的檔案");
      t.dataset.i18nSkip = "";
      x.type = "button";
      x.onclick = () => { VO.src = null; paint(); sync(); };
      from.replaceChildren(el("b", null, "接著用："), t, x);
    }
  };
  paint();
  dropTarget(label, (files) => { VO.src = null; paint(); if (files[0]) pick.put(files[0]); });
  box.append(pick.node, from);
  src.node = box;
  src.pick = pick;
  return src;
}

// 瀏覽器只准https或這台電腦自己的網頁用麥克風；不能錄就講原因，改用上傳
function voRecorder(onFile, maxSecs = 7200) {
  const b = el("button", "btn sm", "用麥克風錄"), can = navigator.mediaDevices?.getUserMedia && window.MediaRecorder;
  b.type = "button";
  let mr = null, tick = 0;
  b.onclick = async () => {
    if (mr) { mr.stop(); return; }
    if (!can) { toast("這個瀏覽器不能錄音（要用https開啟這個網頁）。請改用手機或電腦的錄音程式錄好再上傳。", "bad"); return; }
    let stream;
    b.disabled = true;
    try { stream = await navigator.mediaDevices.getUserMedia({ audio: true }); } catch (ex) {
      toast(ex.name === "NotFoundError" ? "這台電腦找不到麥克風，請改用上傳。" : "瀏覽器沒有允許使用麥克風。請在網址列左邊的圖示打開麥克風權限，或改用上傳。", "bad");
      return;
    } finally { b.disabled = false; }
    const parts = [], t0 = Date.now();
    mr = new MediaRecorder(stream);
    mr.ondataavailable = (e) => { if (e.data.size) parts.push(e.data); };
    const paint = () => {
      const s = (Date.now() - t0) / 1000;
      if (!b.isConnected || s >= maxSecs) { mr?.stop(); return; }
      b.textContent = `停止錄音 ${lipDur(Math.max(1, s))}`;
    };
    mr.onstop = () => {
      clearInterval(tick);
      stream.getTracks().forEach((x) => x.stop());
      const type = mr.mimeType.split(";")[0] || "audio/webm";
      mr = null;
      b.textContent = "用麥克風錄";
      b.classList.remove("primary");
      if (b.isConnected && parts.length) onFile(new File(parts, type.includes("mp4") ? "錄音.m4a" : type.includes("ogg") ? "錄音.ogg" : "錄音.webm", { type }));
    };
    mr.start(1000);
    b.classList.add("primary");
    paint();
    tick = setInterval(paint, 500);
  };
  return b;
}

/* ---------------------------------------------------------------- 四張表單 */

function voForm(c, title, sub) {
  const grid = el("div", "grid pair sd-gen"), left = card(title, sub), right = card("結果");
  c.out = el("div", "vo-out");
  c.shown = null;
  right.appendChild(c.out);
  grid.append(left, right);
  return [grid, left];
}
async function voStart(c, body, keep) {
  const r = await voPost(c.n, "start", body);
  (r.warnings || []).forEach((w) => toast(w, "warn"));
  VO.open[c.tab] = r.id;
  if (!keep) VO.page[c.tab] = 0;
  await voReload(c);
  voPoll(c);
  return r.id;
}
// why：還不能做的原因。按鈕一直能按，缺什麼按下去就講，不讓人對著灰掉的按鈕猜
function voGo(text, why, fn) {
  const acts = el("div", "slot-actions vo-go"), b = el("button", "btn primary", text);
  let busy = false;
  const sync = () => { b.disabled = busy; };
  b.onclick = async () => {
    const no = why();
    if (no) { toast(no, "warn"); return; }
    busy = true;
    sync();
    try { await fn(); } catch (ex) { toast(ex.message, "bad"); } finally { busy = false; sync(); }
  };
  acts.appendChild(b);
  return { acts, sync };
}
function voCheck(text, on) {
  const l = el("label", "check-row"), i = el("input");
  i.type = "checkbox";
  i.checked = on;
  l.append(i, el("span", null, text));
  return [l, i];
}
function voRemember(key, get, set) {
  try { set(JSON.parse(lsGet(key) || "{}")); } catch (_) { /* 格式不對就用預設值 */ }
  return () => lsSet(key, JSON.stringify(get()));
}

function voAsr(c) {
  const [grid, left] = voForm(c, "要轉的聲音", "錄音、會議、上課、影片都可以；長檔會自動分段");
  let go2 = { sync() {} };
  const src = voSource(c, "當要轉成文字的聲音", () => go2.sync());
  const ready = VO_PARTS.asr.slice(0, 4).filter((p) => c.st.parts[p].ready);
  const fLang = selectInput(c.st.langs.asr.map((k) => [k, VO_LANG[k]]), "zh");
  const fModel = selectInput([["auto", "自動選最準的"], ...ready.map((p) => [p, c.st.parts[p].title])], "auto");
  const [dRow, fDiar] = voCheck("分辨說話的人（最多8位）", c.st.parts.diar.ready);
  const fHot = el("textarea", "short"), need = el("div");
  fHot.maxLength = 500;
  fHot.placeholder = "例：云碩科技、王小明、CNC";
  fHot.value = VO.draft.hot || "";
  fHot.oninput = (e) => { VO.draft.hot = e.target.value; };
  const syncDiar = (on) => { need.replaceChildren(...[on && voNeed(c, "diar")].filter(Boolean)); go2.sync(); };
  const save = voRemember("xc.vo.asr", () => ({ lang: fLang.value, diar: fDiar.checked }), (s) => {
    if (s.lang !== undefined && c.st.langs.asr.includes(s.lang)) fLang.value = s.lang;
    if (s.diar !== undefined && c.st.parts.diar.ready) fDiar.checked = s.diar;
  });
  fLang.onchange = save;
  fDiar.onchange = (e) => { save(); syncDiar(e.target.checked); };
  const row = el("div", "form-row"), mBox = fieldBox("辨識模型", fModel);
  mBox.hidden = ready.length < 2;
  row.append(fieldBox("說的是什麼語言", fLang), mBox);
  go2 = voGo("開始轉成文字", () => src.why() || (fDiar.checked && !c.st.parts.diar.ready ? "要分辨說話的人，先按上面的「安裝」；不需要的話把勾拿掉" : ""), async () => {
    src.sent(await voStart(c, { task: "asr", ...src.body(), model: fModel.value, language: fLang.value, diarize: fDiar.checked, hotwords: fHot.value }));
  });
  left.append(fieldBox("聲音", src.node, "MP3、WAV、M4A、FLAC，或直接用影片檔；也可以把檔案拖到這頁"), row, dRow, need,
    fieldBox("常出現的人名與專有名詞（可不填）", fHot, "寫在這裡的字比較不會聽錯"), go2.acts);
  syncDiar(fDiar.checked);
  return grid;
}

/* ---- 聲音清單：名字由性別、順序與特色組成 */
function voVoices(c, lang) {
  const ok = (v) => v.langs.includes(lang) && c.st.parts[v.id.startsWith("kokoro") ? "tts-zh" : "tts-jk"].ready, no = {};
  return c.st.voices.filter(ok).map((v) => {
    const k = v.sex + v.pick;
    no[k] = (no[k] || 0) + 1;
    return { ...v, no: no[k] };
  });
}
function voVoicePick(c, onPick) {
  const box = el("div"), pills = el("div", "chip-row vo-voices vo-grid"), more = el("select");
  let list = [], cur = "";
  more.setAttribute("aria-label", "更多聲音");
  const mark = () => {
    [...pills.children].forEach((b) => b.setAttribute("aria-current", String(b.dataset.id === cur)));
    more.value = list.some((v) => v.id === cur && !v.pick) ? cur : "";
  };
  const set = (id, quiet) => { cur = id; mark(); if (!quiet) onPick(); };
  more.onchange = (e) => { if (e.target.value) set(e.target.value); };
  box.append(pills, more);
  return { node: box, get: () => cur, show(lang, want) {
    list = voVoices(c, lang);
    pills.replaceChildren(...list.filter((v) => v.pick).map((v) => {
      const b = el("button", "pill vo-voice");
      b.type = "button";
      b.dataset.id = v.id;
      b.append(el("span", null, v.sex === "f" ? "女聲" : "男聲"), el("span", null, String(v.no)), el("span", "muted", VO_TONE[v.tone]));
      b.onclick = () => set(v.id);
      return b;
    }));
    const rest = list.filter((v) => !v.pick);
    more.replaceChildren(...[["", `更多聲音（${rest.length}種）`], ...rest.map((v) => [v.id, v.sex === "f" ? `其他女聲${v.no}` : `其他男聲${v.no}`])]
      .map(([k, t]) => { const o = el("option", null, t); o.value = k; return o; }));
    more.hidden = !rest.length;
    set(list.some((v) => v.id === want) ? want : list[0]?.id || "", true);
  } };
}
function voSpeed(v) {
  const box = el("div", "vo-speed"), r = el("input"), t = el("b");
  Object.assign(r, { type: "range", min: "0.5", max: "2", step: "0.05", value: String(v || 1) });
  r.setAttribute("aria-label", "語速");
  const paint = () => { t.textContent = `${Number(r.value).toFixed(2)}倍`; };
  r.addEventListener("input", paint);
  paint();
  box.append(r, t);
  return { node: box, input: r, set(x) { r.value = String(x); paint(); } };
}
// 文字框：字數、從文件帶入；打到一半的字切頁籤也還在
function voText(c, key, max, sync) {
  const ta = el("textarea", "vo-text"), count = el("span", "small muted"), file = el("input"), row = el("div", "slot-actions"), box = el("div");
  ta.maxLength = max;
  ta.value = VO.draft[key] || "";
  ta.placeholder = "把要念的文字打在這裡或貼上，中文裡夾英文也可以；長文會自動分段接起來";
  const paint = () => { count.textContent = `${int(ta.value.length)}／${int(max)} 字`; VO.draft[key] = ta.value; sync(); };
  ta.oninput = paint;
  file.type = "file";
  file.hidden = true;
  file.accept = ".txt,.md,.docx,.pdf,.pptx";
  const load = async (f) => {
    if (f.size > 15 * 1024 * 1024) { toast(`${f.name} 超過 15 MB`, "bad"); return; }
    try {
      const r = await api("/api/extract", { method: "POST", body: { name: f.name, b64: await readB64(f) } });
      ta.value = r.text.slice(0, max);
      if (r.text.length > max) toast(`文件太長，只帶入前 ${int(max)} 字`, "warn");
      paint();
    } catch (ex) { toast(`${f.name}：${ex.message}`, "bad"); }
  };
  file.onchange = (e) => { const t = e.currentTarget, f = t.files[0]; t.value = ""; if (f) load(f); };
  const b = el("button", "btn sm", "從文件帶入文字");
  b.type = "button";
  b.onclick = () => file.click();
  dropTarget("把文件裡的文字帶進來", (fs) => { if (fs[0]) load(fs[0]); });
  row.append(b, file, el("span", "spacer"), count);
  box.append(ta, row);
  return { node: box, ta, start: () => { count.textContent = `${int(ta.value.length)}／${int(max)} 字`; } };
}
const voFirst = (text) => (text.trim().match(/^[^。！？!?\n]{1,60}[。！？!?]?/) || [""])[0];
// 試聽也是一件真的工作；前一次的試聽自動刪掉，清單裡只留一件
async function voTry(c, body) {
  const old = c.jobs.find((j) => j.id === VO.sample && !voActive(j));
  if (old) await voPost(c.n, "remove", { id: old.id }).catch(() => {});
  VO.sample = await voStart(c, body);
  VO.play = VO.sample;
}

function voTts(c) {
  const [grid, left] = voForm(c, "要念的文字", "選一個聲音，念成MP3與WAV，同時附上字幕");
  let go2 = { sync() {} };
  const text = voText(c, "tts", c.st.limits.text, () => go2.sync()), speed = voSpeed(1), need = el("div");
  const fLang = selectInput([["zh", "中文"], ["en", "英文"], ["ja", "日文"], ["ko", "韓文"]], "zh");
  const voice = voVoicePick(c, () => save());
  let mem = {};
  const save = voRemember("xc.vo.tts", () => ({ lang: fLang.value, speed: speed.input.value, voice: { ...mem.voice, [fLang.value]: voice.get() } }), (s) => {
    mem = s;
    if (s.lang) fLang.value = s.lang;
    if (s.speed) speed.set(s.speed);
  });
  const vBox = fieldBox("聲音", voice.node);
  const syncLang = (lang) => {
    try { mem = JSON.parse(lsGet("xc.vo.tts") || "{}"); } catch (_) { mem = {}; }
    voice.show(lang, mem.voice?.[lang]);
    vBox.hidden = !voice.get();
    const part = ["ja", "ko"].includes(lang) ? "tts-jk" : "tts-zh";
    need.replaceChildren(...[!voice.get() && voNeed(c, part)].filter(Boolean));
    go2.sync();
  };
  fLang.onchange = (e) => { syncLang(e.target.value); save(); };
  speed.input.addEventListener("change", save);
  const body = (t) => ({ task: "tts", text: t, language: fLang.value, voice: voice.get(), speed: Number(speed.input.value) });
  go2 = voGo("產生語音", () => (!voice.get() ? "先安裝這個語言的聲音" : text.ta.value.trim() ? "" : "先輸入要念的文字"), () => voStart(c, body(text.ta.value)));
  const tryB = voButton("試聽第一句", "", () => {
    if (!voice.get()) throw new Error("先安裝這個語言的聲音");
    return voTry(c, body(voFirst(text.ta.value) || VO_SAMPLE[fLang.value]));
  });
  go2.acts.appendChild(tryB);
  const row = el("div", "form-row");
  row.append(fieldBox("語言", fLang), fieldBox("語速", speed.node));
  left.append(fieldBox("文字", text.node), row, need, vBox, go2.acts);
  text.start();
  syncLang(fLang.value);
  return grid;
}

function voClone(c) {
  const [grid, left] = voForm(c, "用誰的聲音念什麼", "先存一段參考聲音，之後打字就能用這個聲音念");
  let go2 = { sync() {} }, refs = [], ref = lsGet("xc.vo.ref") || "";
  const [okRow, fOk] = voCheck("這是我本人的聲音，或已經取得本人同意（會留下紀錄）", VO.consent);
  const refBox = el("div", "chip-row vo-voices"), add = el("div", "vo-add"), fName = textInput("", "這個聲音的名稱，例：我的聲音");
  const text = voText(c, "clone", c.st.limits.clone_text, () => go2.sync()), speed = voSpeed(1);
  const fLang = selectInput(c.st.langs.clone.map((k) => [k, VO_LANG[k]]), "zh");
  const fFeel = selectInput([["0.3", "平穩"], ["0.5", "一般"], ["0.8", "有情緒"]], "0.5");
  fName.maxLength = 40;
  const pick = lipPicker(c.n, "voice", () => { saveB.disabled = !pick.up || pick.busy; });
  const row0 = pick.node.querySelector(".slot-actions");
  row0.insertBefore(voRecorder((f) => pick.put(f), 30), row0.children[1]);
  const needOk = () => (fOk.checked ? "" : "要先勾選「這是我本人的聲音，或已經取得本人同意」");
  const agree = () => { if (needOk()) throw new Error(needOk()); };
  const saveB = voButton("存成參考聲音", "sm primary", async () => {
    agree();
    const r = await voPost(c.n, "ref/add", { up: pick.up, name: fName.value, consent: true });
    pick.up = null;
    ref = r.id;
    lsSet("xc.vo.ref", ref);
    await load();
    add.hidden = true;
    toast("存好了，直接打字就能用這個聲音念", "ok");
  });
  saveB.disabled = true;
  imeGuard(fName, () => { if (!saveB.disabled) saveB.click(); });
  const paint = () => {
    const plus = el("button", "pill", "新增聲音");
    plus.type = "button";
    plus.onclick = () => { add.hidden = !add.hidden; };
    refBox.replaceChildren(...refs.map((r) => {
      const g = el("span", "vo-ref"), b = el("button", "pill", r.name), x = el("button", "vo-x", "×");
      b.type = x.type = "button";
      b.dataset.i18nSkip = "";
      b.setAttribute("aria-current", String(r.id === ref));
      b.onclick = () => { ref = r.id; lsSet("xc.vo.ref", ref); paint(); go2.sync(); };
      x.setAttribute("aria-label", "刪除這個聲音");
      x.onclick = () => modal({ title: "刪除這個參考聲音？", bodyNode: el("p", null, "錄音檔會一起刪掉；之前做好的語音還在。"), confirmText: "刪除", danger: true,
        onConfirm: async () => { try { await voPost(c.n, "ref/delete", { id: r.id }); await load(); } catch (ex) { toast(ex.message, "bad"); } } });
      g.append(b, x);
      return g;
    }), ...(refs.length ? [plus] : []));
  };
  const load = async () => {
    refs = (await api(voUrl(c.n, "refs"))).refs;
    if (!refs.some((r) => r.id === ref)) ref = refs[0]?.id || "";
    if (!refs.length) add.hidden = false;
    paint();
    go2.sync();
  };
  add.hidden = true;
  add.append(el("p", "small", "錄10到20秒，一個人說話、周圍安靜，用平常講話的語氣。念出來的口氣會跟這段錄音一樣。"), pick.node, fName, saveB);
  fOk.onchange = (e) => { VO.consent = e.target.checked; go2.sync(); };
  const body = (t) => ({ task: "clone", ref, text: t, language: fLang.value, speed: Number(speed.input.value), strength: Number(fFeel.value), consent: fOk.checked });
  go2 = voGo("用這個聲音念", () => needOk() || (!ref ? "先新增一個參考聲音" : text.ta.value.trim() ? "" : "先輸入要念的文字"), () => voStart(c, body(text.ta.value)));
  go2.acts.appendChild(voButton("試聽第一句", "", () => {
    if (!ref) throw new Error("先新增一個參考聲音");
    agree();
    return voTry(c, body(voFirst(text.ta.value) || VO_SAMPLE[fLang.value] || VO_SAMPLE.en));
  }));
  const row = el("div", "form-row");
  row.append(fieldBox("語言", fLang), fieldBox("口氣", fFeel), fieldBox("語速", speed.node));
  left.append(okRow, fieldBox("參考聲音", refBox), add, fieldBox("文字", text.node), row, go2.acts);
  text.start();
  load().catch((ex) => toast(ex.message, "bad"));
  return grid;
}

function voSep(c) {
  const [grid, left] = voForm(c, "要處理的聲音");
  let go2 = { sync() {} };
  const src = voSource(c, "當要處理的聲音", () => go2.sync()), need = el("div"), seg = el("div", "tabbar");
  const fLevel = selectInput([["light", "保留自然"], ["strong", "盡量去乾淨"]], "light");
  const lBox = fieldBox("去雜音的程度", fLevel, "「盡量去乾淨」安靜的地方幾乎沒有聲音，但說話聲會稍微薄一點");
  let mode = VO.draft.sep || (c.st.parts.separate.ready || !c.st.parts.denoise.ready ? "separate" : "denoise");
  const note = el("div", "assume");
  const paint = () => {
    [...seg.children].forEach((b) => b.setAttribute("aria-current", String(b.dataset.k === mode)));
    lBox.hidden = mode !== "denoise";
    setText(note, mode === "separate" ? "歌曲、有背景音樂的影片：分成「人聲」與「伴奏」兩個檔。" : "會議、電話、戶外錄音：去掉冷氣、風聲、電流聲。");
    need.replaceChildren(...[voNeed(c, mode)].filter(Boolean));
    go2.sync();
  };
  [["separate", "分出人聲與伴奏"], ["denoise", "去掉雜音"]].forEach(([k, label]) => {
    const b = el("button", null, label);
    b.type = "button";
    b.dataset.k = k;
    b.onclick = () => { mode = VO.draft.sep = k; paint(); };
    seg.appendChild(b);
  });
  go2 = voGo("開始處理", () => (c.st.parts[mode].ready ? src.why() : "先按上面的「安裝」"), async () => {
    src.sent(await voStart(c, { task: mode, ...src.body(), ...(mode === "denoise" ? { level: fLevel.value } : {}) }));
  });
  left.append(seg, note, fieldBox("聲音", src.node, "MP3、WAV、M4A、FLAC，或直接用影片檔；也可以把檔案拖到這頁"), lBox, need, go2.acts);
  paint();
  return grid;
}

/* ---------------------------------------------------------------- 結果：進度只改數字，換一件或狀態變了才重畫 */

function voShow(c) {
  const mine = c.jobs.filter((j) => j.mine && VO_TASKS[c.tab].includes(j.task));
  const j = mine.find((x) => x.id === VO.open[c.tab]) || mine[0], key = j ? `${j.id}|${j.state}` : "-";
  if (c.shown === key) { if (j && voActive(j)) c.step(j); return; }
  c.shown = key;
  c.step = () => {};
  if (!j) { c.out.replaceChildren(el("p", "small muted", "左邊填好按下去，進度與結果會出現在這裡。")); return; }
  const title = el("div", "vo-title");
  title.dataset.i18nSkip = "";
  title.textContent = j.title;
  const head = el("div", "vo-head");
  head.append(title);
  if (j.ai) head.appendChild(el("span", "chip", "AI合成"));
  c.out.replaceChildren(head, ...(j.warnings || []).map((w) => el("p", "note warn", w)));
  if (voActive(j)) voRunning(c, j);
  else if (j.state === "done") voDone(c, j);
  else {
    c.out.appendChild(el("p", "note " + (j.state === "failed" ? "bad" : "warn"), j.error || VO_STATE[j.state]));
    const acts = el("div", "slot-actions");
    if (j.can_retry) acts.appendChild(voButton("再做一次", "sm primary", () => voRetry(c, j)));
    c.out.appendChild(acts);
    if (j.task === "asr") voDone(c, j, true);
  }
}
async function voRetry(c, j) {
  const r = await voPost(c.n, "retry", { id: j.id });
  VO.open[c.tab] = r.id || j.id;
  await voReload(c);
  voPoll(c);
}

function voRunning(c, j) {
  const head = el("div", "small"), bar = el("div", "bar"), seg = el("div", "seg"), meta = lipMeta("small muted"), acts = el("div", "slot-actions");
  bar.appendChild(seg);
  acts.appendChild(voButton("取消", "sm", async () => { await voPost(c.n, "cancel", { id: j.id }); await voReload(c); }));
  const box = el("div", "sd-out");
  box.append(head, bar, meta, acts);
  c.out.appendChild(box);
  c.step = (x) => {
    setText(head, x.state === "queued" ? (x.ahead ? `排隊中，前面還有 ${x.ahead} 件` : "馬上開始") : VO_STAGE[x.stage] || "準備中");
    seg.style.width = `${x.pct || 0}%`;
    meta.set([x.state === "running" && `${fmt(x.pct || 0, 0)}%`, x.eta && `還要約 ${lipDur(x.eta)}`, x.started && `已經 ${lipDur(Math.max(1, Date.now() / 1000 - x.started))}`]);
  };
  c.step(j);
}

function voPlayer(n, j, name) {
  const a = el("audio", "vo-audio");
  a.controls = true;
  a.preload = "metadata";
  a.src = voFile(n, j, name);
  return a;
}

async function voDone(c, j, partial) {
  const box = el("div");
  c.out.appendChild(box);
  if (VO_TASKS.sep.includes(j.task)) { voFiles(c, j, box); return; }
  let r;
  try { r = await api(voUrl(c.n, `jobs/${j.id}`)); } catch (ex) { if (!partial) errNote(box, ex.message); return; }
  if (!box.isConnected) return;
  if (partial && r.rows?.length) box.appendChild(el("p", "small", "停下來之前轉好的部分："));
  const a = j.files.length ? voPlayer(c.n, j, j.task === "asr" ? "audio.mp3" : "voice.mp3") : null;
  if (a) box.appendChild(a);
  if (a && VO.play === j.id) { VO.play = null; a.play().catch(() => {}); }
  if (j.task === "asr") voTranscript(c, j, r, a, box);
  else {
    box.appendChild(voLines(r.rows, a));
    const acts = el("div", "slot-actions");
    ["voice.mp3", "voice.wav"].forEach((f) => acts.appendChild(voDl(VO_FILE[f], voFile(c.n, j, f, true))));
    ["srt", "vtt"].forEach((f) => acts.appendChild(voDl(f === "srt" ? "字幕 SRT" : "字幕 VTT", voUrl(c.n, `jobs/${j.id}/export/${f}`))));
    acts.appendChild(voToLip(c.n, j, "voice.wav"));
    box.append(acts, el("p", "small muted", "這是AI合成的聲音，檔名與檔案資訊都有註明。對外使用時請告訴聽的人。"));
  }
}
function voDl(text, url) {
  const b = el("button", "btn sm", text);
  b.type = "button";
  b.onclick = () => voSave(url);
  return b;
}
function voToLip(n, j, name) {
  return voButton("拿去做對口型影片", "sm", async () => {
    const st = await api(lipStatusUrl(n.id));
    if (!st.supported) throw new Error(`這台不支援對口型影片：${st.reasons[0]}`);
    const r = await voPost(n, "to-lipsync", { id: j.id, name });
    S.lipAudio = { up: r.up, name: r.name, url: voFile(n, j, name), dry: true };
    goPage("lipsync");
  });
}

function voFiles(c, j, box) {
  const names = j.task === "separate" ? [["vocals", "人聲"], ["accompaniment", "伴奏"]] : [["clean", "去掉雜音之後"]];
  names.forEach(([k, label]) => {
    const sec = el("div", "vo-file"), acts = el("div", "slot-actions");
    sec.append(el("b", null, label), voPlayer(c.n, j, `${k}.mp3`));
    [`${k}.mp3`, `${k}.wav`].forEach((f) => acts.appendChild(voDl(VO_FILE[f], voFile(c.n, j, f, true))));
    if (k !== "accompaniment") {
      const t = voButton("轉成文字", "sm", () => voOpen("asr", { job: j.id, file: `${k}.wav`, title: j.title }));
      acts.append(t, voToLip(c.n, j, `${k}.wav`));
    }
    sec.appendChild(acts);
    box.appendChild(sec);
  });
}

// 逐句清單：點時間就從那裡播，播到哪一句就亮哪一句
function voFollow(list, rows, a) {
  let on = -1;
  a?.addEventListener("timeupdate", () => {
    let k = rows.findIndex((r) => a.currentTime < r.end);
    if (k >= 0 && a.currentTime < rows[k].start - 0.3) k = -1;
    if (k === on) return;
    list.children[on]?.classList.remove("on");
    on = k;
    const x = list.children[k];
    if (!x) return;
    x.classList.add("on");
    if (!a.paused && !list.contains(document.activeElement)) list.scrollTop = x.offsetTop - list.clientHeight / 3;
  });
}
function voTime(t, a) {
  const b = el("button", "vo-t", lipDur(t) === "—" ? "0:00" : lipDur(t));
  b.type = "button";
  b.title = "從這裡開始播";
  b.onclick = () => { if (!a) return; a.currentTime = t; a.play().catch(() => {}); };
  return b;
}
function voLines(rows, a) {
  const list = el("div", "vo-rows");
  (rows || []).forEach((r) => {
    const x = el("div", "vo-row"), t = el("span", null, r.text);
    t.dataset.i18nSkip = "";
    x.append(voTime(r.start, a), t);
    list.appendChild(x);
  });
  voFollow(list, rows || [], a);
  return list;
}

function voTranscript(c, j, r, a, box) {
  const rows = r.rows || [], who = r.speakers || {}, list = el("div", "vo-rows"), state = el("span", "small muted"), ids = Object.keys(who);
  if (!rows.length) { box.appendChild(el("p", "note warn", "沒有聽到說話的聲音。確認檔案裡有人聲，或換一個語言再試。")); return; }
  let timer = 0, dirty = false;
  const save = async () => {
    clearTimeout(timer);
    if (!dirty) return;
    dirty = false;
    setText(state, "存檔中…");
    try { await voPost(c.n, "edit", { id: j.id, rows, speakers: who }); setText(state, "已存"); } catch (ex) { dirty = true; setText(state, `沒存成功：${ex.message}`); throw ex; }
  };
  const touch = () => { dirty = true; setText(state, "還沒存"); clearTimeout(timer); timer = setTimeout(() => save().catch(() => {}), 1200); };
  VO.flush = () => save().catch(() => {});
  const names = [], anyone = (k) => i18nText(`說話者${k}`);
  const nameOf = (k) => who[k] || anyone(k);
  // 還沒取名字的換成介面的語言並存回去，下載的字幕才會跟畫面一樣
  const plain = ids.filter((k) => who[k] === `說話者${k}` && who[k] !== anyone(k));
  plain.forEach((k) => { who[k] = anyone(k); });
  if (plain.length) touch();
  rows.forEach((row) => {
    const x = el("div", "vo-row"), ta = el("textarea");
    ta.value = row.text;
    ta.rows = 1;
    ta.maxLength = 2000;
    ta.setAttribute("aria-label", "這一句的文字");
    // 沒有field-sizing的瀏覽器：照字數估行數，不會把字藏起來
    if (!CSS.supports("field-sizing", "content")) ta.rows = Math.max(1, Math.ceil(row.text.length / 26));
    ta.oninput = (e) => { row.text = e.target.value; touch(); };
    x.append(voTime(row.start, a));
    if (ids.length) {
      const b = el("button", "vo-who", nameOf(row.speaker));
      b.type = "button";
      b.title = "換一位說話的人";
      b.dataset.i18nSkip = "";
      b.dataset.c = voHue(row.speaker);
      b.onclick = () => {
        row.speaker = Number(ids[(ids.indexOf(String(row.speaker)) + 1) % ids.length]);
        b.dataset.c = voHue(row.speaker);
        b.textContent = nameOf(row.speaker);
        touch();
      };
      names.push([row, b]);
      x.appendChild(b);
    }
    x.appendChild(ta);
    list.appendChild(x);
  });
  if (ids.length) {
    const g = el("div", "vo-names");
    g.appendChild(el("span", "small muted", "說話的人（可以改成名字）"));
    ids.forEach((k) => {
      const i = textInput(who[k]);
      i.maxLength = 40;
      i.setAttribute("aria-label", "說話的人的名字");
      i.dataset.c = voHue(k);
      i.onchange = (e) => {
        who[k] = e.target.value = e.target.value.trim() || anyone(k);
        names.forEach(([row, b]) => { if (String(row.speaker) === k) b.textContent = who[k]; });
        touch();
      };
      imeGuard(i, () => i.blur());
      g.appendChild(i);
    });
    box.appendChild(g);
  }
  voFollow(list, rows, a);
  const acts = el("div", "slot-actions"), [nRow, fNames] = voCheck("下載時寫上說話的人", true);
  const exp = (f) => voUrl(c.n, `jobs/${j.id}/export/${f}${fNames.checked ? "" : "?names=0"}`);
  [["srt", "字幕 SRT"], ["vtt", "字幕 VTT"], ["txt", "純文字"]].forEach(([f, label]) => acts.appendChild(voButton(label, "sm", async () => { await save(); voSave(exp(f)); })));
  const text = async () => {
    await save();
    const res = await fetch(exp("txt"), { credentials: "same-origin" });
    if (!res.ok) throw new Error("讀不到逐字稿，請重新整理再試");
    return (await res.text()).replace(/^\ufeff/, "");
  };
  acts.append(voButton("複製", "sm", async () => copyText(await text())), voButton("整理成會議紀錄", "sm primary", async () => voToChat(j.title, await text())));
  box.append(list, acts);
  if (ids.length) box.appendChild(nRow);
  const meta = el("div", "vo-meta");
  meta.append(el("span", "small muted", "直接點文字就能改，會自動存。"), state);
  box.appendChild(meta);
}
// 說話的人用底色分辨，第七位起重複
const voHue = (k) => ((Number(k) || 1) - 1) % 6 + 1;

// 開一則新對話，逐字稿當附件、提示先寫好；送出前使用者還能改
function voToChat(title, text) {
  const max = 200000, cur = newChat("");
  cur.docs = [{ name: `${title.replace(/\.\w{2,4}$/, "")}-逐字稿.txt`, text: text.slice(0, max), chars: text.length, truncated: text.length > max }];
  cur.draft = "請把附件的逐字稿整理成會議紀錄，包含：會議主題、出席的人、討論重點、決議事項、待辦事項（負責人與期限）。逐字稿沒有提到的就寫「未提及」，不要自己補。";
  CHAT2.cur = cur;
  go("chat");
}

/* ---------------------------------------------------------------- 做過的：固定一頁幾件，換頁是取代不是往下長 */

function voWhen(t) {
  return new Date(t * 1000).toLocaleString(uiLocale(), { hour12: false, timeZone: "Asia/Taipei", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit" });
}
function voList(c) {
  const mine = c.jobs.filter((j) => j.mine && VO_TASKS[c.tab].includes(j.task)), other = c.jobs.filter((j) => !j.mine);
  if (!mine.length && !other.length) { c.list.replaceChildren(); return; }
  const box = card("做過的", `每個人保留最近 ${c.st.limits.keep} 件，更舊的會自動刪掉；要留的請下載`);
  const pages = Math.max(1, Math.ceil(mine.length / VO_PAGE)), p = Math.min(VO.page[c.tab] || 0, pages - 1);
  const list = el("div", "vo-jobs");
  mine.slice(p * VO_PAGE, (p + 1) * VO_PAGE).forEach((j) => list.appendChild(voJobRow(c, j)));
  if (mine.length) box.appendChild(list);
  else box.appendChild(el("p", "small muted", "這一項還沒做過。"));
  if (pages > 1) {
    const nav = el("div", "tabbar");
    sdWallPageList(pages, p).forEach((i) => {
      if (i === null) { nav.appendChild(el("span", "small", "…")); return; }
      const b = el("button", null, String(i + 1));
      if (i === p) b.setAttribute("aria-current", "true");
      b.onclick = () => { VO.page[c.tab] = i; voList(c); };
      nav.appendChild(b);
    });
    box.appendChild(nav);
  }
  if (other.length) box.appendChild(voOthers(c, other));
  const old = c.list.firstElementChild;
  if (old) swapChanged(old, box); else c.list.replaceChildren(box);
}
function voJobRow(c, j) {
  const r = el("div", "vo-job"), t = el("button", "vo-job-t", j.title), acts = el("div", "row-acts"), meta = el("span", "small muted");
  t.type = "button";
  t.dataset.i18nSkip = "";
  t.onclick = () => voPickJob(c, j);
  meta.append(el("span", null, voWhen(j.created)), ...(j.bytes ? [el("span", null, voSize(j.bytes))] : []), ...(c.tab === "sep" ? [el("span", null, VO_TASK_NAME[j.task])] : []));
  const st = el("span", "chip " + ({ done: "ok", failed: "bad", running: "brand" }[j.state] || "idle"), VO_STATE[j.state]);
  const open = el("button", "btn sm", "打開");
  open.onclick = () => voPickJob(c, j);
  acts.append(open, voActive(j) ? voCancelB(c, j) : voDelB(c, j));
  r.append(t, meta, st, acts);
  return r;
}
async function voPickJob(c, j) {
  await VO.flush?.();
  VO.open[c.tab] = j.id;
  if (!c.out?.isConnected) return;
  voShow(c);
  c.out.parentElement.scrollIntoView({ block: "nearest" });
}
const voCancelB = (c, j) => voButton("取消", "sm", async () => { await voPost(c.n, "cancel", { id: j.id }); await voReload(c); });
function voDelB(c, j) {
  const b = el("button", "btn sm danger", "刪除");
  b.onclick = () => modal({ title: "刪除這一件？", bodyNode: el("p", null, "錄音、逐字稿與做好的聲音檔會一起刪掉，刪了就找不回來。"), confirmText: "刪除", danger: true,
    onConfirm: async () => { try { await voPost(c.n, "remove", { id: j.id }); await voReload(c); } catch (ex) { toast(ex.message, "bad"); } } });
  return b;
}
// 管理員看別人的：只有誰、哪一種、多大，看不到標題與內容
function voOthers(c, rows) {
  const d = el("details", "vo-more"), list = el("div", "vo-jobs");
  d.open = !!VO.others;
  d.addEventListener("toggle", () => { VO.others = d.open; });
  d.appendChild(el("summary", null, `其他人的工作（${rows.length}件）`));
  rows.slice(0, 8).forEach((j) => {
    const r = el("div", "vo-job"), meta = el("span", "small muted"), acts = el("div", "row-acts"), who = el("b", null, j.by);
    who.dataset.i18nSkip = "";
    meta.append(el("span", null, VO_TASK_NAME[j.task]), el("span", null, voWhen(j.created)), ...(j.bytes ? [el("span", null, voSize(j.bytes))] : []));
    acts.appendChild(voActive(j) ? voCancelB(c, j) : voDelB(c, j));
    r.append(who, meta, el("span", "chip idle", VO_STATE[j.state]), acts);
    list.appendChild(r);
  });
  d.append(el("p", "small muted", "只列最近8件。標題與內容只有本人看得到；占空間或卡住時可以在這裡取消、刪除。"), list);
  return d;
}

/* ---------------------------------------------------------------- 用到的元件：來源、授權、加裝與移除 */

function voParts(c) {
  const d = el("details", "card vo-more"), tb = el("table", "api-table"), body = el("tbody"), setting = c.st.setup?.state === "running";
  d.open = !!c.parts.firstElementChild?.open;
  d.appendChild(el("summary", null, "用到的元件與授權"));
  tb.innerHTML = "<thead><tr><th>用途</th><th>元件</th><th>來源</th><th>授權</th><th>大小</th><th></th></tr></thead>";
  VO_TABS.flatMap(([k]) => VO_PARTS[k]).forEach((id) => {
    const p = c.st.parts[id], tr = el("tr"), act = el("td", "row-acts"), by = el("td", "small"), chip = el("span", p.country === "中國" ? "chip cn" : "chip", p.country);
    by.append(chip, el("span", null, p.by));
    if (isAdmin() && !p.ready) { const b = voButton("安裝", "sm", () => voSetup(c, [id])); b.disabled = setting; act.appendChild(b); }
    else if (isAdmin()) {
      const b = el("button", "btn sm danger", "移除");
      b.onclick = () => modal({ title: `移除「${p.title}」？`, bodyNode: el("p", null, "會刪掉這個元件的檔案，空出空間；做過的成品不受影響，之後要用再安裝。"), confirmText: "移除", danger: true,
        onConfirm: async () => { try { await voPost(c.n, "delete", { part: id }); toast("已移除", "ok"); viewVoice(); } catch (ex) { toast(ex.message, "bad"); } } });
      act.appendChild(b);
    } else act.appendChild(el("span", "small muted", p.ready ? "已安裝" : "還沒安裝"));
    tr.append(el("td", "small vo-use", p.use), el("td", null, p.title), by, el("td", "small", p.license), el("td", "small", voSize(p.mb * 1e6)), act);
    body.appendChild(tr);
  });
  tb.appendChild(body);
  const scroll = el("div", "vo-table");
  scroll.appendChild(tb);
  d.appendChild(scroll);
  d.appendChild(el("p", "small muted", "執行時另外用到開源的語音套件（sherpa-onnx、faster-whisper、ONNX Runtime等），安裝時從官方套件庫下載並核對檔案。"));
  c.parts.replaceChildren(d);
}

/* ---------------------------------------------------------------- 對話：把回答念出來 */

// 念之前拿掉排版記號、程式碼與網址；表格的線也不念
function voPlain(md) {
  return String(md || "").replace(/```[\s\S]*?(```|$)/g, "\n").replace(/<think>[\s\S]*?<\/think>/g, "").replace(/!\[[^\]]*\]\([^)]*\)/g, "")
    .replace(/\[([^\]]+)\]\([^)]*\)/g, "$1").replace(/https?:\/\/\S+/g, "").replace(/^\s*\|?[\s:|-]+\|?\s*$/gm, "").replace(/\|/g, "，")
    .replace(/^\s{0,3}(#{1,6}|>|[-*+]|\d+\.)\s+/gm, "").replace(/[*_`~]{1,3}/g, "").replace(/\n{2,}/g, "\n").trim();
}
const voGuess = (t) => (/[\u3040-\u30ff]/.test(t) ? "ja" : /[\uac00-\ud7af]/.test(t) ? "ko" : /[\u4e00-\u9fff]/.test(t) ? "zh" : "en");

const READ = { m: null, a: null, b: null, label: "念出來", run: 0 };
function voReadStop() {
  READ.run += 1;
  READ.a?.pause();
  const b = READ.b;
  Object.assign(READ, { m: null, a: null, b: null, label: "念出來" });
  if (b) setText(b, "念出來");
}
function voReadButton(m) {
  const b = el("button", "link-btn");
  const say = (t) => { READ.label = t; if (READ.b) setText(READ.b, t); };
  if (READ.m === m) READ.b = b;
  setText(b, READ.m === m ? READ.label : "念出來");
  b.onclick = async () => {
    if (READ.m === m) { voReadStop(); return; }
    voReadStop();
    const run = READ.run, n = curNode(), text = voPlain(m.content).slice(0, 20000), a = new Audio();
    const live = () => READ.run === run && S.view === "chat";
    Object.assign(READ, { m, a, b });
    say("準備中…");
    const play = async (url) => {
      a.src = url;
      a.onended = () => { if (READ.run === run) voReadStop(); };
      a.ontimeupdate = () => { if (!live()) { a.pause(); if (READ.run === run) voReadStop(); } };
      await a.play();
      say("停止");
    };
    try {
      if (!n?.online) throw new Error("還沒有連得上的機器，念不出來");
      if (!text) throw new Error("這則沒有可以念的文字");
      if (m._say) { await play(m._say); return; }
      const st = await api(voUrl(n, "status")), lang = voGuess(text), part = ["ja", "ko"].includes(lang) ? "tts-jk" : "tts-zh";
      if (!st.supported) throw new Error(st.reasons[0]);
      if (!st.env || !st.parts[part].ready) { voReadStop(); voReadSetup(); return; }
      let mem = {};
      try { mem = JSON.parse(lsGet("xc.vo.tts") || "{}"); } catch (_) { /* 沒存過就用預設的聲音 */ }
      const want = mem.voice?.[lang], voice = st.voices.find((v) => v.id === want && v.langs.includes(lang)) || st.voices.find((v) => v.langs.includes(lang));
      const { id } = await voPost(n, "start", { task: "tts", text, language: lang, voice: voice.id, speed: Number(mem.speed) || 1 });
      for (;;) {
        await new Promise((ok) => setTimeout(ok, 700));
        if (!live()) { voPost(n, "cancel", { id }).catch(() => {}); if (READ.run === run) voReadStop(); return; }
        const j = (await voJobs(n)).find((x) => x.id === id);
        if (!j || !voActive(j) && j.state !== "done") throw new Error(j?.error || "沒有念成功，請再試一次");
        if (j.state === "done") { m._say = voFile(n, j, "voice.mp3"); await play(m._say); return; }
        say(j.state === "queued" ? "排隊中…（按一下取消）" : `準備聲音 ${fmt(j.pct || 0, 0)}%（按一下取消）`);
      }
    } catch (ex) {
      if (READ.run !== run) return;
      voReadStop();
      // 瀏覽器擋自動播放時聲音已經準備好了，再按一次就會播
      toast(ex.name === "NotAllowedError" ? "聲音準備好了，再按一次「念出來」就會播放" : ex.name === "NotSupportedError" ? "這段聲音已經刪掉了，再按一次會重新準備" : ex.message, ex.name === "NotAllowedError" ? "ok" : "bad");
      if (ex.name === "NotSupportedError") delete m._say;
    }
  };
  return b;
}
function voReadSetup() {
  if (!isAdmin()) { toast("這台還沒安裝念文字的元件，請管理員到「創作 › 做語音」安裝。", "bad"); return; }
  modal({ title: "要先安裝念文字的元件", bodyNode: el("p", null, "到「做語音」的「文字轉語音」按一次安裝，裝好之後每一則回答都能念出來。"), confirmText: "去安裝", onConfirm: () => voOpen("tts") });
}

/* ---------------------------------------------------------------- 對口型影片：從做好的聲音裡選 */

function voLipPick(n, onPick) {
  const b = el("button", "btn sm", "用做好的語音");
  b.type = "button";
  b.onclick = async () => {
    let jobs;
    try { jobs = (await voJobs(n)).filter((j) => j.mine && j.state === "done" && j.task !== "asr"); } catch (ex) { toast(ex.message, "bad"); return; }
    const box = el("div", "vo-jobs vo-scroll"), ov = modal({ title: "選一段做好的語音", bodyNode: box });
    if (!jobs.length) {
      const g = el("button", "btn sm primary", "去做語音");
      g.onclick = () => { ov.remove(); voOpen("tts"); };
      box.append(el("p", null, "還沒有做好的語音。先打字念成語音，或用複製的聲音念，再回來選。"), g);
    }
    jobs.forEach((j) => {
      const r = el("div", "vo-job"), t = el("span", null, j.title), name = { separate: "vocals.wav", denoise: "clean.wav" }[j.task] || "voice.wav";
      t.dataset.i18nSkip = "";
      r.append(t, el("span", "small muted", VO_TASK_NAME[j.task]), voButton("選這個", "sm primary", async () => {
        const x = await voPost(n, "to-lipsync", { id: j.id, name });
        ov.remove();
        onPick({ up: x.up, name: x.name, url: voFile(n, j, name) });
      }));
      box.appendChild(r);
    });
  };
  return b;
}
