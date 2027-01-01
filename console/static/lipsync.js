/* 對口型影片（InfiniteTalk）：一張人物照片或一段影片＋一段聲音，產出嘴型跟著聲音動、配上原聲的影片。
   這台還沒準備好時，管理員在這裡一鍵準備（執行環境＋模型）；準備好之後每個人都能產。
   產出跟畫圖影片放在同一個作品牆（影片分頁），「用同樣的設定」會回到這一頁。 */

const LIP_CHUNK = 8 * 1024 * 1024;
const LIP_FPS = 25;
const LIP_ASPECTS = [["free", "自由"], ["1:1", "1:1"], ["16:9", "16:9"], ["9:16", "9:16"], ["4:3", "4:3"], ["3:4", "3:4"]];
// 模型是用英文提示詞訓練的：快選放英文，畫面上的按鈕寫中文
const LIP_PROMPTS = [
  ["自然說話", "A person is talking naturally while facing the camera, with natural facial expressions and slight head movements."],
  ["唱歌", "A person is singing emotionally, with expressive facial movements and natural body sway."],
  ["主播播報", "A news anchor is speaking clearly and professionally in a studio, looking at the camera."],
  ["微笑聊天", "A person is chatting happily with a warm smile, relaxed posture and gentle gestures."],
  ["演講", "A speaker is giving a confident presentation, with clear articulation and occasional hand gestures."],
];
const LIP_SETUP_PHASE = { start: "開始準備", uv: "下載執行環境管理工具（uv）", code: "下載並核對InfiniteTalk程式碼", venv: "建立Python虛擬環境",
  torch: "安裝PyTorch（CUDA版，約3 GiB）", pip: "安裝其他套件", sage: "安裝sage-attention加速（失敗會自動略過）",
  check: "確認PyTorch用得到顯示卡", models: "下載模型", verify: "核對檔案雜湊", done: "完成" };
const LIP_STAGE = { audio: "讀取聲音", vocals: "分離人聲", plan: "讀取聲音", text: "理解提示詞", clip: "讀取人物畫面", load: "載入模型",
  ready: "載入模型", gen: "產生中", decode: "解碼影片", mux: "合併原聲", done: "完成" };

function lipClips(frames) { return frames <= 81 ? 1 : 1 + Math.ceil((frames - 81) / 72); }

// 裁切框比例鎖定：寬高比換成框在畫面上的比例（框的寬高是相對於素材寬高的比例）
function lipLockBox(box, ratio, mediaAr) {
  if (!ratio || ratio === "free") return box;
  const [a, b] = ratio.split(":").map(Number);
  let w = box.w;
  let h = (w * mediaAr * b) / a;
  if (h > 1) { h = 1; w = (h * a) / (b * mediaAr); }
  return { x: Math.min(box.x, 1 - w), y: Math.min(box.y, 1 - h), w, h };
}

// 時間寫成「分:秒」：放進翻譯樣板的變數不會被翻，寫成中文的「3分5秒」在英文畫面會夾一段中文
function lipDur(s) {
  if (!s || s < 0) return "—";
  const t = Math.round(s);
  const h = Math.floor(t / 3600);
  const mm = String(Math.floor((t % 3600) / 60));
  const ss = String(t % 60).padStart(2, "0");
  return h ? `${h}:${mm.padStart(2, "0")}:${ss}` : `${mm}:${ss}`;
}

// 一行好幾項資訊：每項各自一個節點，翻譯才對得到整句；項目之間的「・」由樣式補
function lipMeta(cls) {
  const box = el("div", `${cls} lip-meta`);
  box.set = (items) => {
    const want = items.filter(Boolean);
    while (box.children.length < want.length) box.appendChild(el("span"));
    [...box.children].forEach((x, i) => {
      x.hidden = i >= want.length;
      if (i < want.length && x.textContent !== want[i]) x.textContent = want[i];
    });
  };
  return box;
}

function lipStatusUrl(nid) { return `/api/node/${nid}/lipsync/status`; }

// 作品牆、檢視器的「用同樣的設定」：回到影片頁的對口型分頁，把那件的素材與設定帶回來
function lipReuseFrom(j) {
  if (j.kind !== "lipsync") return null;
  return (job) => {
    S.lipReuse = job.id;
    S.vidTab = "lipsync";
    lsSet("xc.vidTab", "lipsync");
    if (S.view === "video") viewCreate("video"); else go("video");
  };
}

async function lipsyncPane(holder, n) {
  const v = S.view;
  loading(holder);
  let st;
  try { st = await api(lipStatusUrl(n.id)); } catch (ex) { errNote(holder, ex.message); return; }
  if (S.view !== v || !holder.isConnected) return;
  holder.textContent = "";
  const redraw = () => lipsyncPane(holder, n);
  if (!st.supported) holder.appendChild(lipUnsupported(st));
  else if (!st.ready || (st.setup && st.setup.state === "running")) holder.appendChild(lipSetupCard(n, st, redraw));
  else holder.appendChild(lipForm(n, st, redraw));
  holder.appendChild(lipPartsCard(st));
}

function lipUnsupported(st) {
  const c = card("這台不支援對口型影片");
  const ul = el("ul", "need-list");
  (st.reasons || []).forEach((r) => ul.appendChild(el("li", null, r)));
  c.appendChild(ul);
  c.appendChild(el("p", "small muted", "對口型用的是InfiniteTalk（PyTorch CUDA版），只能在NVIDIA顯示卡的Linux或Windows電腦上跑；換一台符合的機器，或到「生成影片」用內建引擎。"));
  return c;
}

function lipPartsCard(st) {
  const c = card("模型組成", "照實列出每一個元件的來源與授權；標「中國來源」的政府案不得使用，其他用途由使用單位自行決定");
  const tb = el("table", "api-table");
  tb.innerHTML = "<thead><tr><th>元件</th><th>來源</th><th>授權</th><th>用途</th></tr></thead>";
  const body = el("tbody");
  (st.parts || []).forEach((p) => {
    const tr = el("tr");
    const name = el("td");
    name.appendChild(el("strong", null, p.part));
    if (p.cn) { name.appendChild(document.createTextNode(" ")); name.appendChild(cnChip()); }
    tr.append(name, el("td", "small", p.by), el("td", "small", p.license), el("td", "small", p.use));
    body.appendChild(tr);
  });
  tb.appendChild(body);
  c.appendChild(tb);
  return c;
}

/* ---- 一鍵準備（管理員）：選版本、看大小與剩餘空間、開始、進度、取消；完成後換成表單 */
function lipSetupCard(n, st, redraw) {
  const c = card("準備對口型環境", "第一次用要下載執行環境與模型，全部在網頁上完成；中途取消或斷線，重按會接著下載");
  const hw = st.hw || {};
  const spec = lipMeta("small");
  spec.set([hw.gpu, `顯存 ${fmt(hw.vram_gib)} GiB`, `系統記憶體 ${fmt(hw.ram_gib)} GiB`, hw.unified && "統一記憶體"]);
  c.appendChild(spec);
  (st.warnings || []).forEach((w) => c.appendChild(el("p", "note warn", w)));
  const job = st.setup;
  if (!isAdmin()) {
    c.appendChild(el("p", "note warn", job && job.state === "running" ? "管理員正在準備這台的對口型環境，完成後就能用。"
      : "這台還沒準備好對口型影片，請管理員到這一頁按「一鍵準備」。"));
    if (job && job.state === "running") setTimeout(() => { if (c.isConnected) redraw(); }, 15000);
    return c;
  }
  const envGib = st.env ? 0 : st.env_gib;
  const opts = [["auto", st.variant_auto === "fp8" ? "自動（這台建議高品質）" : "自動（這台建議省記憶體）"],
    ["fp8", `高品質（fp8），共約 ${fmt(st.variants.fp8.total_gib + envGib, 0)} GiB`],
    ["q4", `省記憶體（Q4），共約 ${fmt(st.variants.q4.total_gib + envGib, 0)} GiB`]];
  const fVar = selectInput(opts, st.variant_pref || "auto");
  const need = el("div", "assume");
  const syncNeed = () => {
    const k = fVar.value === "auto" ? st.variant_auto : fVar.value;
    const gib = st.variants[k].missing_gib + envGib;
    need.textContent = gib > 0.05 ? `還要下載與安裝約 ${fmt(gib)} GiB，存放位置剩 ${fmt(st.disk_free_gib)} GiB。` : "模型都在了，只差執行環境。";
    need.className = st.disk_free_gib !== null && gib + 2 > st.disk_free_gib ? "assume bad-t" : "assume";
  };
  fVar.onchange = syncNeed;
  syncNeed();
  const vbox = fieldBox("模型版本", fVar, "高品質畫面較細、要的系統記憶體較多（建議48 GiB以上）；省記憶體在32 GiB的電腦也跑得動。之後可以再下載另一份。");
  vbox.appendChild(need);
  if (st.root) vbox.appendChild(el("div", "assume", `存放在 ${st.root}；空間不夠時到「這台的設定」改模型存放區，對口型的資料夾會跟著換。`));
  c.appendChild(vbox);
  const prog = el("div", "dl");
  const head = el("div", "small");
  const bar = el("div", "bar");
  const seg = el("div", "seg");
  bar.appendChild(seg);
  const meta = lipMeta("small muted");
  prog.append(head, bar, meta);
  const go = el("button", "btn primary", "一鍵準備");
  const stop = el("button", "btn", "取消");
  const acts = el("div", "slot-actions");
  acts.append(go, stop, el("span", "spacer"));
  c.append(acts, prog);
  let timer = null;
  const paint = (j) => {
    const running = j && j.state === "running";
    go.hidden = running;
    stop.hidden = !running;
    fVar.disabled = running;
    prog.hidden = !j;
    if (!j) return;
    const pct = j.total_bytes ? Math.min(100, (j.done_bytes / j.total_bytes) * 100) : 0;
    seg.style.width = `${pct.toFixed(1)}%`;
    head.textContent = j.state === "failed" ? `準備失敗：${j.error}` : j.state === "cancelled" ? "已取消；再按一次會接著下載"
      : j.phase === "models" && j.file ? `下載模型：第 ${j.files_done + 1}／${j.files} 個（${j.file}）` : LIP_SETUP_PHASE[j.phase] || j.phase;
    head.className = j.state === "failed" ? "small bad-t" : "small";
    meta.set([`已下載 ${fmt(j.done_bytes / 1073741824)}／${fmt(j.total_bytes / 1073741824)} GiB`,
      j.speed && `每秒 ${fmt(j.speed / 1048576)} MB`, j.eta && `還要約 ${lipDur(j.eta)}`,
      (j.warnings || []).includes("sage_install") && "sage-attention裝不起來，產生時會用一般注意力（慢一些）"]);
  };
  const poll = async () => {
    if (!c.isConnected) return;
    let s;
    try { s = await api(lipStatusUrl(n.id)); } catch (ex) { meta.set(["讀不到進度", ex.message]); timer = setTimeout(poll, 4000); return; }
    if (!c.isConnected) return;
    paint(s.setup);
    if (s.setup && s.setup.state === "running") { timer = setTimeout(poll, 2000); return; }
    if (s.ready) { toast("對口型環境準備好了"); redraw(); }
  };
  go.onclick = async () => {
    go.disabled = true;
    try {
      await api(`/api/node/${n.id}/lipsync/setup`, { method: "POST", body: { variant: fVar.value } });
      clearTimeout(timer);
      poll();
    } catch (ex) { toast(ex.message, "bad"); } finally { go.disabled = false; }
  };
  stop.onclick = async () => {
    try { await api(`/api/node/${n.id}/lipsync/setup/cancel`, { method: "POST", body: {} }); } catch (ex) { toast(ex.message, "bad"); }
  };
  paint(job);
  if (job && job.state === "running") poll();
  return c;
}

/* ---- 選檔與分塊上傳：選好就開始傳到那台，傳完才能按產生（語音頁也用這個，kind是voice） */
function lipPicker(n, kind, onChange) {
  const box = el("div", "lip-pick");
  const input = el("input");
  input.type = "file";
  input.accept = kind === "media" ? "image/png,image/jpeg,image/webp,video/mp4,video/quicktime,video/webm,video/x-msvideo"
    : "audio/*,.mp3,.wav,.flac,.m4a,.ogg,.webm,video/mp4,video/quicktime,video/webm" + (kind === "voice" ? ",video/x-msvideo" : "");
  input.hidden = true;
  const btn = el("button", "btn sm", kind === "media" ? "選照片或影片" : kind === "voice" ? "選錄音或影片" : "選聲音檔");
  btn.type = "button";
  btn.onclick = () => input.click();
  const name = el("span", "small");
  name.dataset.i18nSkip = "";
  const state = el("span", "small muted");
  const bar = el("div", "bar thin");
  const seg = el("div", "seg");
  bar.appendChild(seg);
  bar.hidden = true;
  const row = el("div", "slot-actions");
  row.append(btn, name, state);
  box.append(input, row, bar);
  const pick = { up: null, file: null, mediaKind: null, url: null, busy: false };
  let token = 0;
  const send = async (file) => {
    const my = ++token;
    pick.up = null;
    pick.busy = true;
    pick.file = file;
    pick.mediaKind = file.type.startsWith("image/") ? "image" : file.type.startsWith("video/") && kind === "media" ? "video" : "audio";
    if (pick.url) URL.revokeObjectURL(pick.url);
    pick.url = URL.createObjectURL(file);
    name.textContent = file.name;
    state.textContent = "上傳中…";
    state.className = "small muted";
    bar.hidden = false;
    seg.style.width = "0%";
    onChange(pick);
    let up = "";
    try {
      for (let off = 0; off < file.size; off += LIP_CHUNK) {
        const b64 = await new Promise((ok, bad) => {
          const r = new FileReader();
          r.onload = () => ok(String(r.result).split(",", 2)[1] || "");
          r.onerror = () => bad(new Error("讀不到這個檔"));
          r.readAsDataURL(file.slice(off, off + LIP_CHUNK));
        });
        if (my !== token) return;
        const out = await api(`/api/node/${n.id}/${kind === "voice" ? "voice" : "lipsync"}/upload`, { method: "POST",
          body: { kind, name: file.name, offset: off, total: file.size, up, b64 } });
        up = out.up;
        if (out.media_kind) pick.mediaKind = out.media_kind;
        seg.style.width = `${Math.min(100, ((off + LIP_CHUNK) / file.size) * 100).toFixed(0)}%`;
      }
      if (my !== token) return;
      pick.up = up;
      state.textContent = "已上傳";
    } catch (ex) {
      if (my !== token) return;
      state.textContent = ex.message;
      state.className = "small bad-t";
    } finally {
      if (my === token) { pick.busy = false; bar.hidden = true; onChange(pick); }
    }
  };
  input.onchange = (e) => { const t = e.currentTarget; if (t.files[0]) send(t.files[0]); t.value = ""; };
  pick.put = (file) => send(file);
  pick.name = () => name.textContent;
  pick.clear = () => { token++; pick.up = pick.file = null; name.textContent = state.textContent = ""; };
  // 「用同樣的設定」帶回來的素材：已經在那台了，不用再傳
  pick.restore = (r, url, note) => {
    token++;
    Object.assign(pick, { up: r.up, file: null, mediaKind: r.media_kind, url, busy: false });
    name.textContent = r.name || "";
    state.textContent = note || "沿用上次的素材";
    state.className = "small muted";
    onChange(pick);
  };
  pick.node = box;
  return pick;
}

/* ---- 裁切框：在人物畫面上拖一個框（移動、拖右下角縮放、在框外拖曳重畫），比例可鎖定 */
function lipCropper(onChange) {
  const wrap = el("div", "lip-crop");
  const stage = el("div", "lip-crop-stage");
  const frame = el("div", "lip-crop-box");
  const handle = el("span", "lip-crop-handle");
  frame.appendChild(handle);
  stage.appendChild(frame);
  wrap.appendChild(stage);
  const st = { box: null, ar: 1, ratio: "free" };
  const place = () => {
    frame.hidden = !st.box;
    if (!st.box) return;
    const b = st.box;
    Object.assign(frame.style, { left: `${b.x * 100}%`, top: `${b.y * 100}%`, width: `${b.w * 100}%`, height: `${b.h * 100}%` });
  };
  const set = (b) => {
    st.box = b ? lipLockBox({ x: Math.max(0, b.x), y: Math.max(0, b.y), w: Math.min(1, Math.max(0.05, b.w)), h: Math.min(1, Math.max(0.05, b.h)) }, st.ratio, st.ar) : null;
    if (st.box) { st.box.x = Math.max(0, Math.min(st.box.x, 1 - st.box.w)); st.box.y = Math.max(0, Math.min(st.box.y, 1 - st.box.h)); }
    place();
    onChange(st.box);
  };
  let drag = null;
  const pt = (e) => { const r = stage.getBoundingClientRect(); return { x: (e.clientX - r.left) / r.width, y: (e.clientY - r.top) / r.height }; };
  stage.addEventListener("pointerdown", (e) => {
    if (!stage.querySelector("img,video")) return;
    const p = pt(e);
    const b = st.box;
    const mode = e.target === handle ? "size" : b && e.target === frame ? "move" : "draw";
    drag = { mode, p0: p, b0: b ? { ...b } : { x: p.x, y: p.y, w: 0.05, h: 0.05 } };
    stage.setPointerCapture(e.pointerId);
    e.preventDefault();
  });
  stage.addEventListener("pointermove", (e) => {
    if (!drag) return;
    const p = pt(e);
    const dx = p.x - drag.p0.x;
    const dy = p.y - drag.p0.y;
    const b = drag.b0;
    if (drag.mode === "move") set({ ...b, x: b.x + dx, y: b.y + dy });
    else if (drag.mode === "size") set({ ...b, w: b.w + dx, h: b.h + dy });
    else set({ x: Math.min(drag.p0.x, p.x), y: Math.min(drag.p0.y, p.y), w: Math.abs(dx), h: Math.abs(dy) });
  });
  const end = () => { drag = null; };
  stage.addEventListener("pointerup", end);
  stage.addEventListener("pointercancel", end);
  return {
    node: wrap,
    show(url, isVideo) {
      stage.querySelectorAll("img,video").forEach((x) => x.remove());
      if (!url) { set(null); wrap.hidden = true; return; }
      wrap.hidden = false;
      const m = el(isVideo ? "video" : "img");
      m.draggable = false;
      if (isVideo) { m.muted = true; m.playsInline = true; m.preload = "metadata"; }
      const ready = () => { const w = m.naturalWidth || m.videoWidth; const h = m.naturalHeight || m.videoHeight; if (w && h) { st.ar = w / h; if (st.box) set(st.box); } };
      m.addEventListener(isVideo ? "loadedmetadata" : "load", ready);
      m.src = url;
      stage.insertBefore(m, frame);
    },
    ratio(r) { st.ratio = r; if (r !== "free") set(st.box || { x: 0.1, y: 0.1, w: 0.8, h: 0.8 }); else place(); },
    set,
    get: () => st.box,
  };
}

/* ---- 表單、進度、結果、作品牆 */
function lipForm(n, st, redraw) {
  const root = el("div", "stack");
  const wrap = el("div", "grid pair sd-gen");
  const left = card("產生", "一張人物照片（或一段影片）＋一段聲音，嘴型會跟著聲音動，成品配上原本的聲音");
  const right = card("結果");
  wrap.append(left, right);
  const out = el("div", "sd-out");
  right.appendChild(out);
  (st.warnings || []).forEach((w) => left.appendChild(el("p", "note warn", w)));

  const crop = lipCropper(() => {});
  crop.node.hidden = true;
  const media = lipPicker(n, "media", (p) => { crop.show(p.url, p.mediaKind === "video"); syncGo(); });
  const audio = lipPicker(n, "audio", (p) => { probeAudio(p); syncGo(); });
  dropTarget("當人物畫面或聲音", (files) => {
    files.forEach((f) => { if (f.type.startsWith("audio/")) audio.put(f); else if (/^(image|video)\//.test(f.type)) media.put(f); });
  });
  const fAspect = selectInput(LIP_ASPECTS, "free");
  fAspect.onchange = (e) => crop.ratio(e.target.value);
  const clearCrop = el("button", "link-btn", "不裁切");
  clearCrop.type = "button";
  clearCrop.onclick = () => { fAspect.value = "free"; crop.ratio("free"); crop.set(null); };
  const cropRow = el("div", "sd-size");
  cropRow.append(fAspect, clearCrop);
  const mediaBox = fieldBox("人物畫面", media.node, "正面、臉清楚的照片效果最好；影片會照每一段的畫面接著演。可以拖曳檔案到這頁。");
  mediaBox.append(crop.node, fieldBox("裁切（在畫面上拖一個框）", cropRow));

  const fVocals = selectInput([["separate", "自動分離人聲（歌曲、有背景音樂）"], ["dry", "已經是乾淨人聲（說話錄音）"]], "separate");
  const audioNote = el("div", "assume");
  const useVoice = (x) => {
    audio.restore({ up: x.up, name: x.name, media_kind: "audio" }, x.url, "用做好的語音");
    fVocals.value = "dry";
  };
  audio.node.querySelector(".slot-actions").insertBefore(voLipPick(n, useVoice), audio.node.querySelector(".slot-actions").children[1]);
  const audioBox = fieldBox("聲音", audio.node, "MP3、WAV、FLAC、M4A，或直接用有聲音的影片");
  audioBox.append(fieldBox("人聲", fVocals), audioNote);

  const fPrompt = el("textarea");
  fPrompt.maxLength = 2000;
  fPrompt.placeholder = "畫面與動作的描述（英文效果較好）；留空會用「自然說話」";
  const quick = el("div", "chip-row");
  LIP_PROMPTS.forEach(([label, text]) => {
    const b = el("button", "pill", label);
    b.type = "button";
    b.onclick = () => { fPrompt.value = text; remember(); };
    quick.appendChild(b);
  });
  const fNeg = el("textarea", "short");
  fNeg.maxLength = 1000;
  fNeg.placeholder = "不要出現的內容（選填）；開了加速時沒有作用";
  const promptBox = fieldBox("提示詞", fPrompt);
  promptBox.insertBefore(quick, fPrompt);

  const fSize = selectInput([["480", "480P"], ["720", "720P"], ["custom", "自訂寬高"]], "480");
  const fW = numInput(832);
  const fH = numInput(480);
  fW.setAttribute("aria-label", "寬");
  fH.setAttribute("aria-label", "高");
  [fW, fH].forEach((x) => { x.min = "256"; x.max = "1920"; x.step = "16"; });
  const custom = el("div", "sd-wh");
  custom.append(fW, el("span", "muted", "×"), fH);
  const sizeRow = el("div", "sd-size");
  sizeRow.append(fSize, custom);
  const sizeBox = fieldBox("畫面大小", sizeRow, "480P、720P會照裁切後的比例挑最接近的尺寸；自訂會對齊16的倍數");

  const fAccel = el("input");
  fAccel.type = "checkbox";
  fAccel.checked = true;
  const fSage = el("input");
  fSage.type = "checkbox";
  fSage.checked = Boolean(st.env?.sage);
  const accelRow = el("label", "check-row");
  accelRow.append(fAccel, document.createTextNode("加速（lightx2v，4步就好，快約10倍；套不上會自動改回不加速）"));
  const sageRow = el("label", "check-row");
  sageRow.append(fSage, document.createTextNode("sage-attention（這張卡不能用時會自動改回一般注意力）"));
  const fSteps = numInput(4);
  fSteps.min = "1"; fSteps.max = "80"; fSteps.step = "1";
  const fSeed = numInput(-1);
  fSeed.min = "-1"; fSeed.step = "1";
  const fSecs = numInput(0);
  fSecs.min = "0"; fSecs.max = "600"; fSecs.step = "1";
  const secsNote = el("div", "assume");
  const secsBox = fieldBox("只產前幾秒（0＝整段聲音）", fSecs);
  secsBox.appendChild(secsNote);
  const row1 = el("div", "form-row");
  row1.append(fieldBox("步數", fSteps), fieldBox("種子（-1＝隨機）", fSeed));
  fAccel.onchange = (e) => { fSteps.value = e.target.checked ? 4 : 40; remember(); };

  const ready = Object.entries(st.variants).filter(([, x]) => x.ready).map(([k]) => k);
  const fVar = selectInput(ready.map((k) => [k, k === "fp8" ? "高品質（fp8）" : "省記憶體（Q4）"]), st.variant);
  const varBox = fieldBox("模型版本", fVar);
  varBox.hidden = ready.length < 2;

  const admitNote = el("div");
  const go = el("button", "btn primary", "產生對口型影片");
  const acts = el("div", "slot-actions");
  acts.append(go, el("span", "spacer"), sdFolderButton(n.id));
  left.append(mediaBox, audioBox, promptBox, fieldBox("不要出現的內容", fNeg), sizeBox, accelRow, sageRow, row1, secsBox, varBox, admitNote, acts);

  let audioSecs = 0;
  function probeAudio(p) {
    audioSecs = 0;
    if (!p.url) { syncSecs(); return; }
    const a = el(p.mediaKind === "video" ? "video" : "audio");
    a.preload = "metadata";
    a.onloadedmetadata = () => { audioSecs = Number.isFinite(a.duration) ? a.duration : 0; syncSecs(); };
    a.src = p.url;
  }
  function syncSecs() {
    const lim = Number(fSecs.value) || 0;
    const secs = audioSecs ? (lim ? Math.min(lim, audioSecs) : audioSecs) : lim;
    if (!secs) { secsNote.textContent = "選了聲音後會算出要分幾段產。"; return; }
    const clips = lipClips(Math.floor(secs * LIP_FPS));
    secsNote.textContent = audioSecs && audioSecs < 3.3 ? "聲音太短：至少要3.3秒。"
      : `約 ${fmt(secs, 1)} 秒，分 ${clips} 段產（每段約3秒，接著上一段的最後幾格）。`;
  }
  fSecs.oninput = (_e) => { syncSecs(); remember(); };
  const syncSize = () => { custom.hidden = fSize.value !== "custom"; };
  let busy = false;
  let admitOk = true;
  function syncGo() {
    go.disabled = busy || !admitOk || !media.up || !audio.up || media.busy || audio.busy;
    go.title = !media.up ? "先選人物照片或影片" : !audio.up ? "先選聲音" : "";
  }
  let admitSeq = 0;
  const checkAdmit = async () => {
    const my = ++admitSeq;
    let r;
    try {
      r = await api(`/api/node/${n.id}/lipsync/admit`, { method: "POST",
        body: { size: fSize.value, width: Number(fW.value), height: Number(fH.value), variant: fVar.value } });
    } catch (_) { return; }
    if (my !== admitSeq || !admitNote.isConnected) return;
    admitOk = r.allow;
    admitNote.replaceChildren(...(r.reasons || []).map((x) => el("p", "note bad", x)), ...(r.warnings || []).map((x) => el("p", "note warn", x)));
    syncGo();
  };
  const KEY = `xc.lip.${n.id}`;
  const remember = () => {
    try {
      localStorage.setItem(KEY, JSON.stringify({ prompt: fPrompt.value, negative: fNeg.value, size: fSize.value, w: fW.value, h: fH.value,
        accel: fAccel.checked, sage: fSage.checked, steps: fSteps.value, seed: fSeed.value, secs: fSecs.value, vocals: fVocals.value,
        aspect: fAspect.value }));
    } catch (_) { /* 存不了就算了 */ }
  };
  const restore = (s) => {
    if (!s) return;
    fPrompt.value = s.prompt || "";
    fNeg.value = s.negative || "";
    if (s.size) fSize.value = s.size;
    if (s.w) fW.value = s.w;
    if (s.h) fH.value = s.h;
    if (s.accel !== undefined) fAccel.checked = Boolean(s.accel);
    if (s.sage !== undefined) fSage.checked = Boolean(s.sage);
    if (s.steps) fSteps.value = s.steps;
    if (s.seed !== undefined && s.seed !== "") fSeed.value = s.seed;
    if (s.secs !== undefined) fSecs.value = s.secs;
    if (s.vocals) fVocals.value = s.vocals;
    if (s.aspect) { fAspect.value = s.aspect; crop.ratio(s.aspect); }
  };
  try { restore(JSON.parse(lsGet(KEY) || "null")); } catch (_) { /* 舊格式就不還原 */ }
  [fPrompt, fNeg, fW, fH, fSteps, fSeed, fVocals, fSage].forEach((x) => x.addEventListener("change", remember));
  [fSize, fW, fH, fVar].forEach((x) => x.addEventListener("change", () => { syncSize(); checkAdmit(); remember(); }));
  syncSize();
  syncSecs();
  syncGo();
  checkAdmit();

  const ctl = { reload: () => wall.reload(), reuse: lipReuseFrom };
  go.onclick = async () => {
    busy = true;
    syncGo();
    const body = { media: media.up, audio: audio.up, vocals: fVocals.value, prompt: fPrompt.value, negative: fNeg.value, size: fSize.value,
      width: Number(fW.value), height: Number(fH.value), crop: crop.get(), steps: Number(fSteps.value), seed: Number(fSeed.value),
      max_secs: Number(fSecs.value) || 0, accel: fAccel.checked, sage: fSage.checked, variant: fVar.value };
    try {
      const r = await api(`/api/node/${n.id}/lipsync/generate`, { method: "POST", body });
      // 素材交給那台之後就從上傳區移走了；要再產一次得重新選（或從作品按「用同樣的設定」）
      [media, audio].forEach((p) => { p.up = null; });
      lipWatch(n, r.id, out, ctl);
      wall.reload();
    } catch (ex) {
      const reasons = ex.data?.admit?.reasons;
      toast(reasons?.length ? reasons[0] : ex.message, "bad");
    } finally { busy = false; syncGo(); }
  };

  const wall = sdWall(n, "video", { reuse: lipReuseFrom,
    onDeleted: (jid) => { if (out.dataset.job === jid) lipIdle(out); },
    onLoaded: (jobs) => {
      if (out.dataset.job || out.dataset.idle) return;
      const mine = jobs.filter((j) => j.kind === "lipsync");
      const run = mine.find((j) => j.state === "running");
      if (run) lipWatch(n, run.id, out, ctl);
      else if (mine[0]) lipShow(n, mine[0], out, ctl);
      else lipIdle(out);
    } });
  root.append(wrap, wall.card);
  if (isAdmin()) root.appendChild(lipManageCard(n, st, redraw));
  wall.reload();

  if (S.lipAudio) { useVoice(S.lipAudio); S.lipAudio = null; }
  if (S.lipReuse) {
    const jid = S.lipReuse;
    S.lipReuse = null;
    (async () => {
      let r;
      try { r = await api(`/api/node/${n.id}/lipsync/reuse`, { method: "POST", body: { job: jid } }); } catch (ex) { toast(ex.message, "bad"); return; }
      const s = r.settings || {};
      restore({ prompt: s.prompt, negative: s.negative, size: s.size, w: s.width, h: s.height, accel: s.accel, sage: s.sage,
        steps: s.steps, seed: s.seed, secs: s.max_secs, vocals: s.vocals });
      if (s.variant && ready.includes(s.variant)) fVar.value = s.variant;
      fAccel.checked = Boolean(s.accel);
      syncSize();
      let mUrl = null;
      try { const p = await api(`/api/node/${n.id}/lipsync/upload/preview`, { method: "POST", body: { up: r.media.up } }); mUrl = `data:${p.mime};base64,${p.b64}`; } catch (_) { /* 超過20 MB不預覽，照樣能產 */ }
      media.restore(r.media, mUrl);
      audio.restore(r.audio, null);
      if (s.crop) crop.set(s.crop);
      syncSecs();
      checkAdmit();
      toast("已帶回這件的素材與設定");
    })();
  }
  return root;
}

function lipIdle(out) {
  clearTimeout(S.genTimer);
  out.textContent = "";
  delete out.dataset.job;
  out.dataset.idle = "1";
  out.appendChild(el("p", "small muted", "左邊選好人物畫面與聲音按「產生對口型影片」，進度與結果會出現在這裡；產過的都在下面的作品牆。"));
}

// 進度：只換有變的字與進度條寬度，不整塊重畫
function lipWatch(n, jid, out, ctl) {
  clearTimeout(S.genTimer);
  out.textContent = "";
  out.dataset.job = jid;
  delete out.dataset.idle;
  const head = el("div", "small");
  const bar = el("div", "bar");
  const seg = el("div", "seg");
  bar.appendChild(seg);
  const meta = lipMeta("small muted");
  const warn = el("div");
  const stop = el("button", "btn sm", "停止");
  stop.onclick = async () => { try { await api(`${sdJobUrl(n.id, jid)}/cancel`, { method: "POST", body: {} }); } catch (ex) { toast(ex.message, "bad"); } };
  const top = el("div", "slot-actions");
  top.append(head, el("span", "spacer"), stop);
  out.append(top, bar, meta, warn);
  let warned = 0;
  const tick = async () => {
    if (!out.isConnected || out.dataset.job !== jid) return;
    let j;
    try { j = await api(sdJobUrl(n.id, jid)); } catch (ex) { meta.set(["讀不到進度", ex.message]); S.genTimer = setTimeout(tick, 3000); return; }
    if (!out.isConnected || out.dataset.job !== jid) return;
    if (j.state !== "running") { const jobs = await ctl.reload(); lipShow(n, (jobs || []).find((x) => x.id === jid) || j, out, ctl); return; }
    const t = j.stage === "gen" && j.clips ? `產生中：第 ${j.clip}／${j.clips} 段` : j.stage === "decode" && j.clips ? `解碼第 ${j.clip}／${j.clips} 段`
      : LIP_STAGE[j.stage] || j.phase;
    if (head.textContent !== t) head.textContent = t;
    seg.style.width = `${j.pct || 0}%`;
    meta.set([`${fmt(j.pct || 0, 0)}%`, j.eta && `還要約 ${lipDur(j.eta)}`, j.width && `${j.width}×${j.height}`,
      j.secs_out && `影片 ${fmt(j.secs_out)} 秒`, j.clips && `共 ${j.clips} 段`, `已經 ${lipDur(Date.now() / 1000 - j.created)}`]);
    if ((j.warnings || []).length !== warned) {
      warned = j.warnings.length;
      warn.replaceChildren(...j.warnings.map((x) => el("p", "note warn", x)));
    }
    S.genTimer = setTimeout(tick, 2000);
  };
  tick();
}

async function lipShow(n, j, out, ctl) {
  clearTimeout(S.genTimer);
  out.textContent = "";
  out.dataset.job = j.id;
  delete out.dataset.idle;
  const del = el("button", "btn sm danger", "刪除");
  del.onclick = () => sdConfirmDelete(n, j, () => { lipIdle(out); ctl.reload(); });
  const info = lipMeta("small muted");
  info.set([j.width && `${j.width}×${j.height}`, j.secs_out && `影片 ${fmt(j.secs_out)} 秒`, j.clips && `共 ${j.clips} 段`,
    j.accel ? "加速" : `${j.steps} 步`, `種子 ${j.seed}`, j.secs && `花了 ${lipDur(j.secs)}`]);
  const acts = el("div", "slot-actions");
  if (j.state !== "done") {
    out.appendChild(el("p", "note " + (j.state === "failed" ? "bad" : "warn"), j.error || { cancelled: "已停止", interrupted: "代理重啟過，這件沒產完" }[j.state] || j.state));
  } else {
    const box = el("div", "sd-media");
    box.appendChild(el("p", "small muted", "讀取中…"));
    out.appendChild(box);
    try {
      const sh = await sdShot(n.id, j.id, 0, false);
      if (out.dataset.job !== j.id) return;
      const v = el("video");
      v.controls = true;
      v.src = sh.url;
      box.replaceChildren(v);
    } catch (ex) {
      if (out.dataset.job !== j.id) return;
      box.replaceChildren(el("p", "note warn", ex.message), el("p", "small", `到作品資料夾直接開這個檔：${j.out}`));
    }
    const dl = el("button", "btn sm", "下載");
    dl.onclick = () => sdDownload(n.id, j, 0);
    acts.appendChild(dl);
  }
  const again = el("button", "btn sm", "用同樣的設定");
  again.onclick = () => lipReuseFrom(j)(j);
  acts.append(again, sdFolderButton(n.id), el("span", "spacer"), del);
  (j.warnings || []).forEach((w) => out.appendChild(el("p", "note warn", w)));
  out.append(info, acts);
  if (j.prompt) {
    const pr = el("p", "sd-prompt small", j.prompt);
    pr.dataset.i18nSkip = "";
    out.appendChild(pr);
  }
}

/* ---- 管理（管理員）：兩份模型、預設用哪一份、刪掉用不到的那一份 */
function lipManageCard(n, st, redraw) {
  const c = card("對口型環境", `PyTorch ${st.env?.torch || "—"}（CUDA ${st.env?.cuda || "—"}）・存放位置剩 ${fmt(st.disk_free_gib)} GiB`);
  if (st.both) c.appendChild(el("p", "note warn", "高品質與省記憶體兩份都下載了；用不到的那一份可以刪掉，省下空間。"));
  const tb = el("table", "api-table");
  tb.innerHTML = "<thead><tr><th>版本</th><th>狀態</th><th>大小</th><th></th></tr></thead>";
  const body = el("tbody");
  [["fp8", "高品質（fp8）", "刪掉高品質版？"], ["q4", "省記憶體（Q4）", "刪掉省記憶體版？"]].forEach(([k, label, ask]) => {
    const x = st.variants[k];
    const tr = el("tr");
    tr.append(el("td", null, label), el("td", "small", x.ready ? (st.variant === k ? "已下載・預設用這一份" : "已下載") : "還沒下載"),
      el("td", "small", `${fmt(x.own_gib)} GiB`));
    const td = el("td", "row-acts");
    if (x.ready && st.variant !== k) {
      const use = el("button", "btn sm", "預設用這一份");
      use.onclick = async () => {
        try { await api(`/api/node/${n.id}/lipsync/variant`, { method: "POST", body: { variant: k } }); redraw(); } catch (ex) { toast(ex.message, "bad"); }
      };
      td.appendChild(use);
    }
    if (!x.ready) {
      const get = el("button", "btn sm", "下載這一份");
      get.onclick = async () => {
        try { await api(`/api/node/${n.id}/lipsync/setup`, { method: "POST", body: { variant: k } }); redraw(); } catch (ex) { toast(ex.message, "bad"); }
      };
      td.appendChild(get);
    } else if (st.both) {
      const rm = el("button", "btn sm danger", "刪掉這一份");
      rm.onclick = () => modal({ title: ask, bodyNode: el("p", null, `會刪掉這台上約 ${fmt(x.own_gib)} GiB 的模型檔，共用的檔案與執行環境不動；之後要用再下載。`),
        confirmText: "刪掉", danger: true, onConfirm: async () => {
          try { await api(`/api/node/${n.id}/lipsync/delete`, { method: "POST", body: { variant: k } }); toast("已刪掉"); redraw(); } catch (ex) { toast(ex.message, "bad"); }
        } });
      td.appendChild(rm);
    }
    tr.appendChild(td);
    body.appendChild(tr);
  });
  tb.appendChild(body);
  c.appendChild(tb);
  return c;
}
