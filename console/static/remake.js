/* 仿拍影片：給一段參考影片，看它怎麼切鏡頭、怎麼運鏡，用同樣的分鏡拍自己的主題。
   六步：讀影片 → 寫主題 → 改分鏡表 → 每個鏡頭的首格圖 → 每個鏡頭的影片 → 接起來。
   流程與進度都在主控台（remake.py），關掉網頁也繼續做；這裡只顯示與送出使用者的決定。 */

const RM_MAX_MB = 300;
const RM_STEPS = [["讀影片", ["fetch", "analyze"]], ["寫主題", ["topic", "write"]], ["改分鏡表", ["edit"]],
  ["首格圖", ["images"]], ["拍每個鏡頭", ["videos"]], ["接起來", ["done"]]];
const RM_NOTE = { move: "運鏡", frame: "構圖", pace: "節奏", light: "光線" };
const RM_SIZES = [["480", "16:9", "橫式 480P"], ["480", "9:16", "直式 480P"], ["480", "1:1", "方形 480P"], ["720", "16:9", "橫式 720P"], ["720", "9:16", "直式 720P"]];

// 現在在第幾步：分鏡表存好以後，看圖和影片產到哪裡決定
function rmStepAt(p) {
  if (p.stage === "edit" && p.used && p.images >= p.used) return p.videos >= p.used ? 5 : 4;
  return RM_STEPS.findIndex(([, st]) => st.includes(p.stage));
}

/* 影片工具（FFmpeg）：切鏡頭、接片、轉MP4都要它。沒裝就給一鍵安裝，裝好自己消失 */
function ffmpegCard(n, onReady) {
  const box = el("div", "note warn rm-tool");
  box.hidden = true;
  const txt = el("span"), act = el("button", "btn sm primary", "安裝影片工具");
  act.hidden = !isAdmin();
  box.append(txt, act);
  const tick = async () => {
    let s;
    try { s = await api(`/api/node/${n.id}/sd/ffmpeg`); } catch (_) { return; }
    if (s.ready) { const was = !box.hidden; box.hidden = true; onReady?.(was); return; }
    box.hidden = false;
    act.disabled = s.state === "running";
    setText(txt, s.state === "running" ? `正在安裝影片工具…${s.pct || 0}%`
      : s.state === "failed" ? `影片工具沒裝成功：${s.error}`
        : isAdmin() ? `這台還沒裝影片工具（FFmpeg）。切鏡頭、把鏡頭接起來、下載MP4都要它，約${s.size_mb || 30} MB。`
          : "這台還沒裝影片工具（FFmpeg），切鏡頭和下載MP4都要它，請管理員到這一頁安裝。");
    if (s.state === "running" && (box.isConnected || !box._seen)) { box._seen = box.isConnected; setTimeout(tick, 1500); }
  };
  act.onclick = async () => {
    act.disabled = true;
    try { await api(`/api/node/${n.id}/sd/ffmpeg/install`, { method: "POST", body: {} }); } catch (ex) { toast(ex.message, "bad"); }
    tick();
  };
  tick();
  return box;
}

const rmHere = (holder) => holder.isConnected && S.view === "video" && pageOf() === "remake";
const rmPost = (id, act, body) => api(`/api/remake/${id}/${act}`, { method: "POST", body: body || {} });

async function remakePane(holder) {
  clearTimeout(S.rmTimer);
  loading(holder);
  let d;
  try { d = await api("/api/remake"); } catch (ex) { errNote(holder, ex.message); return; }
  if (!rmHere(holder)) return;
  if (S.rmId && d.items.some((x) => x.id === S.rmId)) {
    try {
      const p = await api(`/api/remake/${S.rmId}`);
      if (rmHere(holder)) rmProject(holder, p, d);
      return;
    } catch (ex) { toast(ex.message, "bad"); }
  }
  S.rmId = null;
  if (rmHere(holder)) rmList(holder, d);
}

/* ---------------------------------------------------------------- 開新的、看清單 */

function rmList(holder, d) {
  holder.textContent = "";
  holder.appendChild(el("p", "note", "只學「怎麼拍」：切鏡頭的位置、運鏡、構圖和節奏。原片的畫面、音樂和人臉都不會用，讀完分鏡就刪掉。請只用你有權使用的影片。"));
  const n = curNode();
  const pair = el("div", "grid pair rm-top");
  holder.appendChild(pair);
  const c = card("開一個新的仿拍", n ? `在 ${n.name} 上做` : "");
  const list = card("我的仿拍", d.items.length ? `${d.items.length}／${d.limits.projects} 個` : "");
  pair.append(c, list);
  rmNew(c, holder, n, d);
  if (!d.items.length) {
    list.appendChild(el("p", "small muted", "還沒有仿拍。左邊選一段影片按「開始」，讀完分鏡後會請你填主題。"));
    return;
  }
  const box = el("div", "rm-list");
  d.items.forEach((p) => box.appendChild(rmRow(p, () => { S.rmId = p.id; remakePane(holder); })));
  list.appendChild(box);
}

function rmRow(p, open) {
  const b = el("button", "rm-row");
  b.type = "button";
  const t = el("span", "rm-row-t", p.title);
  t.dataset.i18nSkip = "";
  const at = rmStepAt(p);
  const st = el("span", "chip" + (p.stage === "done" ? " ok" : p.error ? " bad" : p.run ? " info" : ""),
    p.stage === "done" ? "完成" : p.run ? "進行中" : p.error ? "停下來了" : "等你接著做");
  const where = el("span", "rm-row-s small muted");
  where.append(el("span", null, `第 ${at + 1}／${RM_STEPS.length} 步`), el("span", null, RM_STEPS[at][0]));
  b.append(t, st, where);
  b.onclick = open;
  return b;
}

function rmNew(c, holder, n, d) {
  if (!n || !n.online) { c.appendChild(el("p", "note warn", n ? `${n.name} 連不上。` : "還沒有機器。")); return; }
  const tool = ffmpegCard(n, () => { st.tool = true; sync(); });
  c.appendChild(tool);
  const see = d.models.filter((m) => m.vision);
  if (!see.length) {
    const w = el("p", "note warn", "現在沒有看得懂圖片的模型在執行，沒辦法讀分鏡。");
    if (isAdmin()) {
      const b = el("button", "btn sm primary", "去啟動一顆");
      b.onclick = () => goPage("run");
      w.append(" ", b);
    } else w.append("請管理員啟動一顆標「看圖」的模型。");
    c.appendChild(w);
  }
  const st = { src: "file", file: null, tool: false, busy: false };
  const tabs = el("div", "tabbar");
  const fUrl = textInput("", "https://…/影片.mp4");
  const pick = el("input");
  pick.type = "file";
  pick.accept = "video/mp4,video/webm,video/quicktime,.mp4,.mov,.webm,.avi";
  pick.hidden = true;
  const choose = el("button", "btn", "選影片");
  choose.type = "button";
  choose.onclick = () => pick.click();
  const fname = el("span", "sd-ref-n small");
  fname.dataset.i18nSkip = "";
  const fileRow = el("div", "sd-init");
  fileRow.append(pick, choose, fname);
  const src = fieldBox("參考影片", fileRow, `MP4、MOV、WebM，最大${d.limits.mb} MB，只看前${Math.round(d.limits.secs / 60)}分鐘`);
  const urlBox = fieldBox("影片檔的網址", fUrl, "要直接指到影片檔。影音網站的網頁不支援：那些網站多半不准下載，請改用你有權使用的檔案");
  const take = (f) => {
    if (!f) return;
    if (f.size > RM_MAX_MB << 20) { toast(`影片最大${RM_MAX_MB} MB，請先剪短或壓小`, "bad"); return; }
    st.file = f;
    fname.textContent = f.name;
    sync();
  };
  pick.onchange = (e) => { const f = e.currentTarget.files[0]; e.currentTarget.value = ""; take(f); };
  dropTarget("當參考影片", (files) => { st.src = "file"; paintSrc(); take(files.find((f) => f.type.startsWith("video/"))); });
  const paintSrc = () => {
    [...tabs.children].forEach((b) => b.setAttribute("aria-current", String(b.dataset.k === st.src)));
    src.hidden = st.src !== "file";
    urlBox.hidden = st.src !== "url";
    sync();
  };
  [["file", "上傳檔案"], ["url", "貼網址"]].forEach(([k, t]) => {
    const b = el("button", null, t);
    b.type = "button";
    b.dataset.k = k;
    b.onclick = () => { st.src = k; paintSrc(); };
    tabs.appendChild(b);
  });
  const fSee = selectInput(see.map((m) => [m.ref, rmModelName(m)]));
  const fTitle = textInput("", "例：夏季新品短片");
  fTitle.maxLength = 60;
  const right = el("label", "check-row");
  const ck = el("input");
  ck.type = "checkbox";
  right.append(ck, el("span", null, "我有權使用這段影片（自己拍的、買來的，或對方同意）"));
  const err = el("div");
  const prog = el("span", "small muted rm-num");
  const go = el("button", "btn primary", "開始");
  const row = el("div", "slot-actions");
  row.append(prog, el("span", "spacer"), go);
  const sync = () => { go.disabled = st.busy || !st.tool || !see.length || !ck.checked || (st.src === "file" ? !st.file : !fUrl.value.trim()); };
  ck.onchange = sync;
  fUrl.oninput = sync;
  [fUrl, fTitle].forEach((i) => imeGuard(i, () => { if (!go.disabled) go.click(); }));
  c.append(tabs, src, urlBox, fieldBox("看分鏡的模型", fSee, "要看得懂圖片；越大顆寫得越準"), fieldBox("名稱（選填）", fTitle), right, err, row);
  go.onclick = async () => {
    st.busy = true;
    sync();
    errNote(err, "");
    try {
      const body = { node: n.id, rights: true, vision: fSee.value, title: fTitle.value.trim() };
      if (st.src === "url") body.url = fUrl.value.trim();
      else {
        body.up = await sdMediaUp(n.id, "remake", st.file, (x) => { prog.textContent = `上傳中 ${Math.floor(x * 100)}%`; }, () => rmHere(holder));
        if (!body.up) return;
      }
      const p = await api("/api/remake/start", { method: "POST", body });
      S.rmId = p.id;
      if (rmHere(holder)) remakePane(holder);
    } catch (ex) { prog.textContent = ""; errNote(err, ex.message); st.busy = false; sync(); }
  };
  paintSrc();
}

const rmModelName = (m) => { const n = (S.fleet?.nodes || []).find((x) => x.id === m.ref.split("/")[0]); return `${m.name}（${n?.name || m.ref.split("/")[0]}）`; };

/* ---------------------------------------------------------------- 一個仿拍 */

function rmProject(holder, p, d) {
  holder.textContent = "";
  const n = (S.fleet?.nodes || []).find((x) => x.id === p.node) || { id: p.node, name: p.node };
  const ctx = { holder, n, d, shot: Math.min(S.rmShot?.[p.id] || 0, Math.max(0, p.shots.length - 1)), dirty: false };
  const head = card("仿拍");
  const title = el("h2", null, p.title);
  title.dataset.i18nSkip = "";
  const back = el("button", "btn sm", "回清單");
  back.onclick = () => { S.rmId = null; remakePane(holder); };
  const del = el("button", "btn sm danger", "刪除");
  del.onclick = () => modal({ title: "刪除這個仿拍？", danger: true, confirmText: "刪除",
    bodyNode: el("p", null, "分鏡表和每個鏡頭的圖、影片會一起刪掉，救不回來；已經接好的成品會留在作品裡。"),
    onConfirm: async () => {
      try { await rmPost(p.id, "delete"); } catch (ex) { toast(ex.message, "bad"); return; }
      S.rmId = null;
      remakePane(holder);
    } });
  head.querySelector(".card-head").replaceChildren(title, el("span", "spacer"), back, del);
  const steps = el("div", "rm-steps");
  const bar = el("div", "rm-bar");
  head.append(steps, bar);
  const body = el("div", "stack");
  holder.append(head, body);
  ctx.paintHead = (q) => { rmSteps(steps, q); rmBar(bar, q, ctx); };
  ctx.reload = (q) => { if (rmHere(holder)) rmProject(holder, q, d); };
  ctx.paintHead(p);
  if (p.out) body.appendChild(rmFinal(p, ctx));
  if (p.stage === "topic" || p.stage === "write") body.appendChild(rmTopic(p, ctx));
  if (p.shots.length) body.appendChild(rmTable(p, ctx));
  rmPoll(p, ctx);
}

function rmSteps(box, p) {
  const at = rmStepAt(p), done = p.stage === "done";
  if (!box.children.length) RM_STEPS.forEach(([t], i) => { const s = el("span", "rm-step"); s.append(el("b", null, String(i + 1)), el("span", null, t)); box.appendChild(s); });
  [...box.children].forEach((s, i) => { s.classList.toggle("done", done || i < at); s.classList.toggle("now", !done && i === at); });
}

// 進度與「暫停／接著做」。狀態沒換就只改字與寬度，不重建
function rmBar(box, p, ctx) {
  const sig = `${p.run}|${p.error || ""}|${p.stage}`;
  if (box._sig !== sig) {
    box._sig = sig;
    box.textContent = "";
    const act = async (what) => { try { const q = await rmPost(p.id, what); if (what === "resume") ctx.reload(q); } catch (ex) { toast(ex.message, "bad"); } };
    if (p.run) {
      const t = el("span", "rm-doing"), track = el("div", "bar"), seg = el("div", "seg"), b = el("button", "btn sm", "暫停");
      track.appendChild(seg);
      b.onclick = () => { b.disabled = true; setText(b, "暫停中…"); act("pause"); };
      box.append(t, track, b);
      box._t = t;
      box._seg = seg;
    } else if (p.error || ["fetch", "analyze", "write", "images", "videos"].includes(p.stage)) {
      const w = el("div", "note " + (p.error ? "bad" : "warn"), p.error || "暫停了，做到一半的都有存下來。");
      box.appendChild(w);
      if (["fetch", "analyze", "write", "images", "videos"].includes(p.stage)) {
        const b = el("button", "btn sm primary", "接著做");
        b.onclick = () => act("resume");
        box.appendChild(b);
      }
    }
  }
  if (p.run) {
    setText(box._t, p.doing ? `${p.doing}　${p.pct || 0}%` : "準備中…");
    box._seg.style.width = `${p.pct || 0}%`;
  }
}

// 每兩秒問一次：進度只改字；某一鏡多了圖或影片就只換那一鏡；停下來時才整頁重畫（產生中本來就不能改字）
function rmPoll(p, ctx) {
  clearTimeout(S.rmTimer);
  if (!p.run) return;
  let last = p;
  const tick = async () => {
    if (!rmHere(ctx.holder) || S.rmId !== p.id) return;
    let q;
    try { q = await api(`/api/remake/${p.id}`); } catch (_) { S.rmTimer = setTimeout(tick, 4000); return; }
    if (!rmHere(ctx.holder) || S.rmId !== p.id) return;
    if (!q.run || q.shots.length !== last.shots.length || q.stage !== last.stage) { ctx.reload(q); return; }
    ctx.paintHead(q);
    ctx.update?.(q);
    last = q;
    S.rmTimer = setTimeout(tick, 2000);
  };
  S.rmTimer = setTimeout(tick, 1500);
}

function rmFinal(p, ctx) {
  const c = card("成品", "接好的影片，也存在作品牆");
  c.classList.add("rm-final");
  const box = el("div", "sd-media");
  const v = el("video");
  Object.assign(v, { controls: true, preload: "metadata", playsInline: true, src: sdStreamUrl(ctx.n.id, { id: p.out }) });
  v.onerror = () => { box.textContent = ""; box.appendChild(el("p", "small muted", "成品已經從作品牆刪掉了；按下面的「產影片並接起來」會重新接一次。")); };
  box.appendChild(v);
  const dl = el("button", "btn sm primary", "下載MP4");
  dl.onclick = () => sdDownload(ctx.n.id, { id: p.out, kind: "video", prompt: p.title });
  const a = el("div", "slot-actions");
  a.append(dl);
  c.append(box, a);
  return c;
}

function rmTopic(p, ctx) {
  const c = card("你要拍什麼", `參考影片切成${p.shots.length}個鏡頭，共${fmt(p.secs, 0)}秒；照這個節奏拍你的主題`);
  const fTopic = el("textarea");
  fTopic.maxLength = 1000;
  fTopic.value = p.topic || "";
  fTopic.placeholder = "例：介紹我們的手沖咖啡豆，從產地的清晨開始，到一杯咖啡端上桌";
  const fStyle = textInput(p.style, "例：溫暖的底片色調；主角是穿米色圍裙的年輕店長");
  fStyle.maxLength = 300;
  const fLang = selectInput([["en", "英文（多數畫圖、影片模型看英文效果較好）"], ["zh", "中文"]], p.topic ? p.lang : "en");
  const fWho = selectInput([...ctx.d.models.map((m) => [m.ref, rmModelName(m)]), ["", "我自己寫"]], p.writer || ctx.d.models[0]?.ref || "");
  const err = el("div"), go = el("button", "btn primary");
  const name = () => setText(go, fWho.value ? "寫分鏡表" : "下一步：自己填分鏡表");
  fWho.onchange = name;
  name();
  const sync = () => { go.disabled = p.run || !fTopic.value.trim(); };
  fTopic.oninput = sync;
  sync();
  imeGuard(fStyle, () => { if (!go.disabled) go.click(); });
  go.onclick = async () => {
    go.disabled = true;
    try { ctx.reload(await rmPost(p.id, "write", { topic: fTopic.value.trim(), style: fStyle.value.trim(), lang: fLang.value, writer: fWho.value })); } catch (ex) { errNote(err, ex.message); sync(); }
  };
  const fr = el("div", "form-row");
  fr.append(fieldBox("畫風與主角（選填）", fStyle, "每個鏡頭的主角與場景會照這裡寫，前後才一致"), fieldBox("分鏡用什麼語言寫", fLang), fieldBox("由誰寫", fWho));
  const row = el("div", "slot-actions");
  row.append(el("span", "spacer"), go);
  c.append(fieldBox("主題", fTopic), fr, err, row);
  return c;
}

/* ---- 分鏡表：左邊一排鏡頭，右邊改選到的那一鏡 */
function rmTable(p, ctx) {
  const c = card("分鏡表", "點左邊的鏡頭，右邊改那一鏡的畫面與動作");
  const canEdit = ["edit", "images", "videos", "done"].includes(p.stage), locked = p.run || !canEdit;
  const draft = p.shots.map((s) => ({ image_prompt: s.image_prompt || "", motion: s.motion || "", skip: !!s.skip }));
  let shots = p.shots;
  const set = el("div", canEdit ? "rm-setbox" : null);
  c.appendChild(set);
  const split = el("div", "rm-split"), list = el("div", "rm-shots"), side = el("div", "rm-side");
  split.append(list, side);
  c.appendChild(split);
  const err = el("div"), acts = el("div", "slot-actions"), dirtyT = el("span", "small warn-t");
  c.append(err, acts);
  const touch = () => { ctx.dirty = true; setText(dirtyT, "有改過還沒存"); };

  const rows = shots.map((s, i) => {
    const b = el("button", "rm-shot");
    b.type = "button";
    const pic = el("span", "rm-shot-pic"), t = el("span", "rm-shot-t"), st = el("span", "small");
    t.append(el("b", null, `第 ${i + 1} 鏡`), el("span", "small muted rm-num", `${fmt(s.end - s.start, 1)} 秒`));
    b.append(pic, t, st);
    b.onclick = () => pick(i);
    list.appendChild(b);
    return { b, pic, st, sig: "" };
  });
  const paintRow = (i) => {
    const s = shots[i], r = rows[i], sig = `${s.image}|${s.video}|${s.error || ""}|${draft[i].skip}|${!!s.note}`;
    if (r.sig === sig) return;
    r.sig = sig;
    r.b.classList.toggle("skip", draft[i].skip);
    r.st.className = "small " + (s.error ? "bad-t" : s.video ? "ok-t" : "muted");
    setText(r.st, draft[i].skip ? "不拍" : s.error ? "沒產出" : s.video ? "影片好了" : s.image ? "圖好了" : canEdit ? "還沒產" : s.note ? "讀好了" : "還沒讀");
    if (!s.image) { r.pic.textContent = ""; return; }
    sdShot(ctx.n.id, s.image, 0, true).then((x) => { const im = el("img"); im.src = x.url; im.alt = ""; r.pic.replaceChildren(im); }, () => { r.pic.textContent = ""; });
  };

  // 右邊：換鏡頭才重建；同一鏡有新的圖或影片只換媒體那一塊，打到一半的字不動
  let media = null, redoBtns = [];
  const paintMedia = () => {
    const s = shots[ctx.shot], sig = `${ctx.shot}|${s.image}|${s.video}|${s.error || ""}`;
    if (media._sig === sig) return;
    media._sig = sig;
    media.textContent = "";
    if (s.error) media.appendChild(el("p", "note bad", s.error));
    if (!s.image && !s.video) { media.appendChild(el("div", "rm-empty small muted", "這一鏡還沒產出")); return; }
    const box = el("div", "sd-media");
    if (s.video) {
      const v = el("video");
      Object.assign(v, { controls: true, loop: true, preload: "metadata", playsInline: true, src: sdStreamUrl(ctx.n.id, { id: s.video }) });
      box.appendChild(v);
    } else {
      sdShot(ctx.n.id, s.image, 0, false).then((x) => {
        const im = el("img", "zoomable");
        im.src = x.url;
        im.alt = s.image_prompt || "";
        im.onclick = () => sdViewer(ctx.n, [{ job: { id: s.image, kind: "image", prompt: s.image_prompt }, i: 0 }], 0);
        box.replaceChildren(im);
      }, (ex) => { box.textContent = ex.message; });
    }
    media.appendChild(box);
  };
  const pick = (i) => {
    ctx.shot = i;
    S.rmShot = { ...(S.rmShot || {}), [p.id]: i };
    rows.forEach((r, k) => { if (k === i) r.b.setAttribute("aria-current", "true"); else r.b.removeAttribute("aria-current"); });
    const s = shots[i], x = draft[i];
    side.textContent = "";
    const how = el("dl", "rm-note");
    Object.entries(RM_NOTE).forEach(([k, t]) => {
      if (!s.note?.[k]) return;
      const v = el("dd", null, s.note[k]);
      v.dataset.i18nSkip = "";
      how.append(el("dt", null, t), v);
    });
    side.append(el("div", "small muted", s.note ? "參考影片這一鏡的拍法" : "還沒讀到這一鏡"), how);
    redoBtns = [];
    if (canEdit) {
      const ta = (key, label, hint) => {
        const t = el("textarea", "short");
        t.maxLength = 600;
        t.value = x[key];
        t.disabled = locked;
        t.oninput = (e) => { x[key] = e.target.value; touch(); };
        side.appendChild(fieldBox(label, t, hint));
      };
      ta("image_prompt", "第一格畫面", "主角、場景、構圖與光線；改了這裡，這一鏡的圖和影片會重做");
      ta("motion", "怎麼動", "主角的動作與鏡頭怎麼移；只改這裡，圖會留著");
      const sk = el("label", "check-row"), cb = el("input");
      cb.type = "checkbox";
      cb.checked = x.skip;
      cb.disabled = locked;
      cb.onchange = (e) => { x.skip = e.target.checked; touch(); paintRow(i); };
      sk.append(cb, el("span", null, "這一鏡不拍"));
      side.appendChild(sk);
    }
    media = el("div", "rm-media");
    media.hidden = !canEdit;
    side.appendChild(media);
    if (canEdit && p.video_model) {
      const a = el("div", "slot-actions");
      [["image", "重做這張圖", "連同這一鏡的影片一起重做"], ["video", "只重做影片", "圖留著，換一個種子再產一次"]].forEach(([what, t, tip]) => {
        const b = el("button", "btn sm", t);
        b.title = tip;
        b.disabled = locked || x.skip || (what === "video" && !s.image);
        b.onclick = () => run(() => rmPost(p.id, "redo", { shot: i, what }));
        a.appendChild(b);
        redoBtns.push(b);
      });
      side.appendChild(a);
    }
    paintMedia();
  };
  ctx.update = (q) => {
    const fresh = !shots[ctx.shot].note && q.shots[ctx.shot].note;
    shots = q.shots;
    shots.forEach((_, i) => paintRow(i));
    if (fresh) pick(ctx.shot); else paintMedia();
  };
  // 送出前先存：存好才照新的分鏡產
  const run = async (fn) => {
    errNote(err, "");
    acts.querySelectorAll("button").forEach((b) => { b.disabled = true; });
    try {
      let q = ctx.dirty || !p.video_model ? await save() : p;
      if (fn) q = await fn();
      ctx.reload(q);
    } catch (ex) {
      errNote(err, ex.message);
      acts.querySelectorAll("button").forEach((b) => { b.disabled = false; });
    }
  };
  let save = async () => p;
  if (canEdit) {
    set.appendChild(el("p", "small muted", "讀取模型中…"));
    getSdRec(ctx.n.id).then((rec) => { if (set.isConnected) save = rmSetup(set, p, rec, draft, locked, touch, ctx); ready(); }, (ex) => errNote(set, ex.message));
  }
  const ready = () => {
    if (locked) return;
    const btn = (t, cls, fn) => { const b = el("button", "btn " + cls, t); b.onclick = () => run(fn); return b; };
    const allPics = p.used > 0 && p.images >= p.used;
    acts.append(dirtyT, el("span", "spacer"), btn("只存檔", "", null),
      ...(allPics ? [] : [btn("先產首格圖看看", "", () => rmPost(p.id, "make", { to: "images" }))]),
      btn("產影片並接起來", "primary", () => rmPost(p.id, "make", { to: "videos" })));
  };
  shots.forEach((_, i) => paintRow(i));
  pick(ctx.shot);
  return c;
}

// 產首格圖與影片要用的模型與尺寸。回「存檔」
function rmSetup(box, p, rec, draft, locked, touch, ctx) {
  box.textContent = "";
  const cn = (m) => (originOf(m).country === "中國" ? 1 : 0);
  const ready = (rec.sd_cli ? rec.models.filter((m) => m.ready) : []).sort((a, b) => cn(a) - cn(b));
  const pics = ready.filter((m) => m.kind === "image" && !m.defaults?.needs_image), vids = ready.filter((m) => m.kind === "video" && m.caps?.i2v);
  if (!pics.length || !vids.length) {
    const w = el("p", "note warn", !pics.length && !vids.length ? "這台還沒有畫圖模型，也沒有能照圖片產影片的模型。"
      : !pics.length ? "這台還沒有能用文字畫圖的模型，首格圖產不出來。" : "這台還沒有能照圖片產影片的模型（標「圖生影片」的）。");
    if (isAdmin()) {
      const b = el("button", "btn sm primary", "去下載模型");
      b.onclick = () => { S.sdKind = pics.length ? "video" : "image"; goPage("sd"); };
      w.append(" ", b);
    } else w.append("請管理員下載。");
    box.appendChild(w);
  }
  const fImg = selectInput(pics.map((m) => [m.id, sdModelLabel(m)]), p.image_model || undefined);
  const fVid = selectInput(vids.map((m) => [m.id, sdModelLabel(m)]), p.video_model || undefined);
  const sizes = RM_SIZES.map(([res, a, t]) => { const [w, h] = vidDims(a, res); return [`${w}x${h}`, `${t}（${w}×${h}）`, res]; });
  const now = p.width ? `${p.width}x${p.height}` : (p.src_h || 0) > (p.src_w || 0) ? sizes[1][0] : sizes[0][0];
  if (!sizes.some(([v]) => v === now)) sizes.unshift([now, now.replace("x", "×"), "480"]);
  const fSize = selectInput(sizes, now);
  // 這顆只到480P就不給選720P
  const syncSize = () => {
    const hd = !!vids.find((m) => m.id === fVid.value)?.caps?.hd;
    [...fSize.options].forEach((o, i) => { o.disabled = sizes[i][2] === "720" && !hd; });
    if (fSize.selectedOptions[0]?.disabled) fSize.value = sizes.find(([, , r]) => r === "480")[0];
  };
  syncSize();
  [fImg, fVid, fSize].forEach((x) => { x.disabled = locked; x.onchange = (_e) => { syncSize(); touch(); }; });
  const fr = el("div", "form-row rm-set");
  fr.append(fieldBox("首格圖用哪顆", fImg), fieldBox("影片用哪顆", fVid), fieldBox("影片尺寸", fSize));
  box.appendChild(fr);
  return async () => {
    const [width, height] = fSize.value.split("x").map(Number);
    const q = await rmPost(p.id, "edit", { title: p.title, image_model: fImg.value, video_model: fVid.value, width, height, shots: draft });
    ctx.dirty = false;
    return q;
  };
}
