/* ================================================================ 畫圖的畫布模式（無限畫布）
   圖（上傳的、產出的）擺在一塊能拖、能縮放（10%～400%）的畫布上；選一張或幾張當參考，在下面寫一句話產生。
   改圖模型最多拿4張、第一張決定比例；其他模型只拿第一張重畫。新圖放在參考圖右邊，產生中先放佔位。
   畫布存在這個瀏覽器：位置記在 localStorage，上傳的圖存在 IndexedDB；產出的圖只記編號，檔案還在那台。
   從畫布拿掉只是不擺在這裡，不會刪掉作品或電腦上的檔案。 */

const CV_W = 320;                 // 圖在畫布上的寬（畫布座標），高照比例
const CV_GAP = 24;
const CV_ZOOM = [0.1, 4];
const cvKey = (nid) => `xc.canvas:${nid}`;

function cvLoad(nid) {
  try {
    const v = JSON.parse(localStorage.getItem(cvKey(nid)) || "null");
    if (v && Array.isArray(v.items) && v.view && Number.isFinite(v.view.z)) {
      return { items: v.items.filter((it) => it && typeof it.id === "string" && Number.isFinite(it.x) && Number.isFinite(it.y)), view: v.view };
    }
  } catch (_) { /* 壞掉的就當成空畫布 */ }
  return { items: [], view: { x: 60, y: 40, z: 1 } };
}

// 上傳的圖存在 IndexedDB（localStorage 放不下圖）
const CV_DB = { db: null };
function cvBlob(op, key, val) {
  CV_DB.db = CV_DB.db || new Promise((ok, bad) => {
    const r = indexedDB.open("xconsole-canvas", 1);
    r.onupgradeneeded = () => r.result.createObjectStore("blobs");
    r.onsuccess = () => ok(r.result);
    r.onerror = () => bad(r.error);
  });
  return CV_DB.db.then((db) => new Promise((ok, bad) => {
    const st = db.transaction("blobs", op === "get" ? "readonly" : "readwrite").objectStore("blobs");
    const r = op === "get" ? st.get(key) : op === "put" ? st.put(val, key) : st.delete(key);
    r.onsuccess = () => ok(r.result);
    r.onerror = () => bad(r.error);
  }));
}

// 純計算（測試直接呼叫）：縮放時讓游標底下那一點不動
function cvZoomAt(view, cx, cy, z) {
  const nz = Math.max(CV_ZOOM[0], Math.min(CV_ZOOM[1], z));
  const wx = (cx - view.x) / view.z, wy = (cy - view.y) / view.z;
  return { x: cx - wx * nz, y: cy - wy * nz, z: nz };
}
// 符合視窗：全部的圖放進可視範圍，留一點邊
function cvFit(items, bw, bh) {
  if (!items.length) return { x: 60, y: 40, z: 1 };
  const x0 = Math.min(...items.map((i) => i.x)), y0 = Math.min(...items.map((i) => i.y));
  const x1 = Math.max(...items.map((i) => i.x + i.w)), y1 = Math.max(...items.map((i) => i.y + i.h));
  const z = Math.max(CV_ZOOM[0], Math.min(CV_ZOOM[1], 1, Math.min((bw - 80) / (x1 - x0 || 1), (bh - 80) / (y1 - y0 || 1))));
  return { x: (bw - (x1 - x0) * z) / 2 - x0 * z, y: (bh - (y1 - y0) * z) / 2 - y0 * z, z };
}
// 新圖的位置：參考圖右邊一排（上緣對齊最上面那張）；沒選圖就放在畫面中間
function cvPlace(refs, center, n, ar) {
  const h = Math.round(CV_W / (ar || 1));
  const x = refs.length ? Math.max(...refs.map((i) => i.x + i.w)) + CV_GAP : center.x - CV_W / 2;
  const y = refs.length ? Math.min(...refs.map((i) => i.y)) : center.y - h / 2;
  return [...Array(n).keys()].map((k) => ({ x: Math.round(x + k * (CV_W + CV_GAP)), y: Math.round(y), w: CV_W, h }));
}
// 這次要拿哪幾張當參考：改圖模型照選取的順序最多4張，其他模型只拿第一張
const cvRefs = (sel, edit) => sel.slice(0, edit ? 4 : 1);

function sdCanvas(n, rec, redraw, toRec) {
  const root = el("div", "stack");
  const local = rec.sd_cli ? rec.models.filter((m) => m.ready && m.kind === "image") : [];
  const ready = [...local, ...(rec.remote || []).map(sdRemoteModel)];
  if (!ready.length) {
    const c = card("畫布");
    c.appendChild(rec.sd_cli ? sdNoModel(n, rec, "image", redraw, toRec) : el("p", "note warn", isAdmin() ? "這台還沒安裝畫圖引擎，請到表單模式按「一鍵安裝」。" : "這台還沒安裝畫圖引擎，請找管理員安裝。"));
    root.appendChild(c);
    return root;
  }
  const st = cvLoad(n.id);
  let sel = [];                                  // 選取的順序有意義：第一張決定比例
  const urls = new Map();                        // 上傳的圖：key → Blob 網址
  const nodes = new Map();                       // 圖的 id → 畫面上的那一格
  let saveTimer;
  const save = () => {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => {
      try { localStorage.setItem(cvKey(n.id), JSON.stringify({ items: st.items, view: st.view })); } catch (_) { /* 存不了就只留在這次 */ }
    }, 300);
  };

  const bar = el("div", "cv-bar");
  const pick = el("input");
  pick.type = "file";
  pick.accept = PIC_TYPES.join(",");
  pick.multiple = true;
  pick.hidden = true;
  const up = el("button", "btn sm", "上傳圖片");
  const fit = el("button", "btn sm", "符合視窗");
  const one = el("button", "btn sm", "100%");
  const zl = el("span", "small mono cv-zoom");
  const info = el("span", "small muted");
  bar.append(pick, up, fit, one, zl, el("span", "spacer"), info);
  const board = el("div", "cv-board");
  board.tabIndex = 0;
  board.setAttribute("aria-label", "畫布：拖曳移動、滾輪縮放、雙擊看大圖");
  const layer = el("div", "cv-layer");
  const empty = el("p", "cv-empty small muted", "把圖片拖進來、按 Ctrl+V 貼上，或按「上傳圖片」；也可以直接在下面寫一句話產生。");
  board.append(layer, empty);

  const fModel = el("select");
  [["這台的模型", local], ["遠端畫圖服務", ready.filter((m) => m.remote)]].forEach(([label, ms]) => {
    if (!ms.length) return;
    const g = el("optgroup");
    g.label = label;
    ms.forEach((m) => { const o = el("option", null, sdModelLabel(m)); o.value = m.id; g.appendChild(o); });
    fModel.appendChild(g);
  });
  if (ready.some((m) => m.id === S.sdModel)) fModel.value = S.sdModel;
  fModel.setAttribute("aria-label", "模型");
  const fPrompt = el("textarea", "short");
  fPrompt.placeholder = "選好參考圖，寫一句想要的樣子。例：把背景換成海邊夕陽";
  fPrompt.maxLength = 2000;
  fPrompt.setAttribute("aria-label", "提示詞");
  const fRatio = selectInput(IMG_SIZES.map(([k]) => [k, k]), "1:1");
  fRatio.setAttribute("aria-label", "沒選參考圖時的比例");
  const fCount = selectInput([1, 2, 3, 4].map((x) => [String(x), `${x} 張`]), "1");
  fCount.setAttribute("aria-label", "張數");
  const go = el("button", "btn primary", "產生");
  const hint = el("div", "small muted");
  const gen = el("div", "cv-gen");
  const genRow = el("div", "cv-gen-row");
  genRow.append(fModel, fRatio, fCount, go);
  gen.append(fPrompt, genRow, hint);
  root.append(bar, board, gen);

  const model = () => ready.find((m) => m.id === fModel.value);
  const isEdit = (m) => m?.defaults?.image === "ref";
  const noRef = (m) => m?.remote?.kind === "openai";        // OpenAI相容的服務不收參考圖
  const byId = (id) => st.items.find((x) => x.id === id);
  const selItems = () => sel.map(byId).filter((x) => x && !x.pending);
  const syncInfo = () => {
    const m = model();
    const refs = noRef(m) ? [] : cvRefs(selItems(), isEdit(m));
    info.textContent = sel.length ? `已選 ${sel.length} 張` : "";
    fRatio.hidden = refs.length > 0;
    hint.textContent = noRef(m) ? "這個遠端服務不收參考圖，選取的圖不會用到；照提示詞畫新的"
      : !refs.length ? (m?.defaults?.needs_image ? "這顆只能改圖：先在畫布上點選要改的圖" : "沒選圖就照提示詞畫新的；選了圖會拿來當參考")
      : isEdit(m) ? `拿選取的 ${refs.length} 張當參考改圖，第一張決定比例（最多4張）`
        : `這顆只拿第一張重畫${sel.length > 1 ? "（其他選取的不會用到）" : ""}，比例跟著第一張`;
    go.textContent = refs.length ? (isEdit(m) ? "修改圖片" : "照參考圖重畫") : "產生";
    go.disabled = !!m?.defaults?.needs_image && !refs.length;
  };
  const applyView = () => {
    const v = st.view;
    layer.style.transform = `translate(${v.x}px, ${v.y}px) scale(${v.z})`;
    board.style.backgroundPosition = `${v.x}px ${v.y}px`;
    board.style.backgroundSize = `${24 * v.z}px ${24 * v.z}px`;
    zl.textContent = `${Math.round(v.z * 100)}%`;
  };
  const thumbOf = async (it) => {
    if (it.src === "job") return (await sdShot(n.id, it.job, it.i, true)).url;
    if (!urls.has(it.key)) {
      const b = await cvBlob("get", it.key);
      if (!b) throw new Error("這張圖不在這個瀏覽器了");
      urls.set(it.key, URL.createObjectURL(b));
    }
    return urls.get(it.key);
  };
  // 頁面的CSP不准fetch Blob網址，參考圖一律從Blob本身讀
  const blobOf = async (it) => {
    if (it.src === "job") return (await sdShot(n.id, it.job, it.i, false)).blob;
    const b = await cvBlob("get", it.key);
    if (!b) throw new Error("這張圖不在這個瀏覽器了");
    return b;
  };
  const fullOf = async (it) => {
    if (it.src === "job") return sdShot(n.id, it.job, it.i, false);
    const b = await cvBlob("get", it.key);
    if (!b) throw new Error("這張圖不在這個瀏覽器了");
    return { mime: b.type, url: await thumbOf(it), name: `canvas-${it.id}.${b.type.split("/")[1] === "jpeg" ? "jpg" : b.type.split("/")[1]}` };
  };
  // 只動有變的那幾格：新的加進來、拿掉的移除、位置與選取直接改樣式
  const paint = () => {
    const live = new Set(st.items.map((x) => x.id));
    nodes.forEach((node, id) => { if (!live.has(id)) { node.remove(); nodes.delete(id); } });
    st.items.forEach((it) => {
      let node = nodes.get(it.id);
      if (!node) {
        node = el("div", "cv-item");
        node.dataset.id = it.id;
        if (it.pending) node.appendChild(el("span", "cv-wait small", "產生中…"));
        else {
          const im = el("img");
          im.alt = it.prompt || "畫布上的圖";
          im.draggable = false;
          thumbOf(it).then((u) => { im.src = u; }, () => { node.classList.add("cv-gone"); node.replaceChildren(el("span", "cv-wait small", "讀不到這張圖")); });
          node.appendChild(im);
        }
        layer.appendChild(node);
        nodes.set(it.id, node);
      }
      Object.assign(node.style, { left: `${it.x}px`, top: `${it.y}px`, width: `${it.w}px`, height: `${it.h}px` });
      node.classList.toggle("on", sel.includes(it.id));
      const k = sel.indexOf(it.id);
      node.dataset.order = k >= 0 && sel.length > 1 ? String(k + 1) : "";
    });
    empty.hidden = st.items.length > 0;
    syncInfo();
  };
  const center = () => {
    const r = board.getBoundingClientRect();
    return { x: (r.width / 2 - st.view.x) / st.view.z, y: (r.height / 2.4 - st.view.y) / st.view.z };
  };
  const toWorld = (cx, cy) => {
    const r = board.getBoundingClientRect();
    return { x: (cx - r.left - st.view.x) / st.view.z, y: (cy - r.top - st.view.y) / st.view.z };
  };
  // 上傳、拖進來、貼上：先縮到長邊2048、4 MB以內再存，一排擺開
  const addFiles = async (files, at) => {
    const pos = at || center();
    let x = pos.x;
    for (const f of [...files].filter((f) => PIC_TYPES.includes(f.type))) {
      let p;
      try { p = await sdPicFrom(f); } catch (ex) { toast(ex.message, "bad"); continue; }
      const blob = p.blob;
      URL.revokeObjectURL(p.url);
      const id = Math.random().toString(36).slice(2, 10);
      try { await cvBlob("put", id, blob); } catch (_) { toast("這個瀏覽器存不了圖（可能是無痕模式），這張只會留到關掉頁面", "warn"); }
      urls.set(id, URL.createObjectURL(blob));
      const h = Math.round(CV_W / (p.ar || 1));
      st.items.push({ id, src: "up", key: id, x: Math.round(x), y: Math.round(pos.y - h / 2), w: CV_W, h });
      x += CV_W + CV_GAP;
    }
    save();
    paint();
  };
  const remove = (ids) => {
    st.items = st.items.filter((it) => {
      if (!ids.includes(it.id) || it.pending) return true;
      if (it.src === "up") { cvBlob("del", it.key).catch(() => {}); URL.revokeObjectURL(urls.get(it.key)); urls.delete(it.key); }
      return false;
    });
    sel = sel.filter((id) => !ids.includes(id));
    save();
    paint();
  };
  const viewer = (it) => {
    const list = st.items.filter((x) => !x.pending);
    sdViewer(n, list.map((x) => ({ job: { id: x.job || x.id, prompt: x.prompt || "畫布上的圖", kind: "image" }, i: x.i || 0, it: x })),
      list.indexOf(it), { shot: (x) => fullOf(x.it) });
  };

  // 產生中的佔位：每2秒只換掉佔位上那一行字；產好換成作品、失敗拿掉
  const watch = async (jid) => {
    for (;;) {
      if (!board.isConnected) return;
      let j;
      try { j = await api(sdJobUrl(n.id, jid)); } catch (ex) {
        if (/404|沒有這/.test(ex.message)) { j = { state: "failed", error: "這件不見了" }; } else { await new Promise((ok) => setTimeout(ok, 3000)); continue; }
      }
      const waits = st.items.filter((x) => x.pending && x.job === jid);
      if (j.state === "running") {
        const pct = j.total ? Math.floor((j.step / j.total) * 100) : 0;
        waits.forEach((w) => { const t = nodes.get(w.id)?.querySelector(".cv-wait"); if (t) t.textContent = `${j.phase || "產生中"} ${pct}%`; });
        await new Promise((ok) => setTimeout(ok, 2000));
        continue;
      }
      const outs = j.state === "done" ? (j.outs || []).length || 1 : 0;
      st.items = st.items.flatMap((x) => {
        if (!(x.pending && x.job === jid)) return [x];
        if (x.k >= outs) return [];
        const h = Math.round(CV_W * (j.height || 1) / (j.width || 1));
        nodes.get(x.id)?.remove();
        nodes.delete(x.id);
        return [{ id: x.id, src: "job", job: jid, i: x.k, prompt: j.prompt, x: x.x, y: x.y, w: CV_W, h }];
      });
      if (j.state !== "done") toast(j.error || "沒產出來", "bad");
      save();
      paint();
      return;
    }
  };
  go.onclick = async () => {
    const m = model();
    const prompt = fPrompt.value.trim();
    if (!prompt) { toast("先寫一句想要的樣子", "warn"); fPrompt.focus(); return; }
    const refs = noRef(m) ? [] : cvRefs(selItems(), isEdit(m));
    go.disabled = true;
    let pics;
    try {
      pics = await Promise.all(refs.map(async (it) => sdPicFrom(await blobOf(it))));
    } catch (ex) { toast("讀不到參考圖：" + ex.message, "bad"); syncInfo(); return; }
    const d = m.defaults || {};
    const [w, h] = pics.length ? refDims(pics[0].ar) : imgDims(fRatio.value, "1K");
    pics.forEach((p) => URL.revokeObjectURL(p.url));
    const body = { model: m.id, prompt, negative: "", width: w, height: h, steps: d.steps ?? 20, cfg: d.cfg ?? 1, seed: -1,
      sampler: d.sampler || "euler", count: Number(fCount.value) };
    if (pics.length && isEdit(m)) body.ref_images = pics.map(sdPicUrl);
    else if (pics.length) Object.assign(body, { init_image: sdPicUrl(pics[0]), strength: 0.75 });
    let r;
    if (m.remote) { delete body.model; body.service = m.remote.id; }
    try { r = await api(m.remote ? "/api/sdremote/generate" : `/api/node/${n.id}/sd/generate`, { method: "POST", body }); } catch (ex) {
      toast(ex.data?.admit ? ex.data.admit.reasons.join("；") : ex.message, "bad");
      syncInfo();
      return;
    }
    S.sdModel = m.id;
    cvPlace(refs, center(), body.count, w / h).forEach((p, k) => st.items.push({ id: `${r.id}-${k}`, pending: true, job: r.id, k, ...p }));
    save();
    paint();
    syncInfo();
    watch(r.id);
  };

  // 拖曳：按在圖上＝移動選取的圖；按在空白處＝移動畫布
  // 拖曳時抓住指標，之後的 dblclick 目標會變成畫布本身，所以記下按到的是哪一張
  let drag = null;
  let lastHit = null;
  board.addEventListener("pointerdown", (e) => {
    if (e.button !== 0) return;
    board.focus({ preventScroll: true });
    const node = e.target.closest?.(".cv-item");
    const id = node?.dataset.id;
    lastHit = id || null;
    const multi = e.shiftKey || e.ctrlKey || e.metaKey;
    if (id) {
      if (multi) sel = sel.includes(id) ? sel.filter((x) => x !== id) : [...sel, id];
      else if (!sel.includes(id)) sel = [id];
      drag = { kind: "move", x: e.clientX, y: e.clientY, start: sel.map((s) => [s, byId(s)?.x, byId(s)?.y]) };
    } else {
      if (!multi) sel = [];
      drag = { kind: "pan", x: e.clientX, y: e.clientY, vx: st.view.x, vy: st.view.y };
    }
    board.setPointerCapture(e.pointerId);
    paint();
  });
  board.addEventListener("pointermove", (e) => {
    if (!drag) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    if (drag.kind === "pan") { st.view.x = drag.vx + dx; st.view.y = drag.vy + dy; applyView(); return; }
    drag.start.forEach(([id, x, y]) => {
      const it = byId(id);
      if (!it) return;
      it.x = Math.round(x + dx / st.view.z);
      it.y = Math.round(y + dy / st.view.z);
      const node = nodes.get(id);
      if (node) { node.style.left = `${it.x}px`; node.style.top = `${it.y}px`; }
    });
  });
  const endDrag = () => { if (drag) save(); drag = null; };
  board.addEventListener("pointerup", endDrag);
  board.addEventListener("pointercancel", endDrag);
  board.addEventListener("wheel", (e) => {
    e.preventDefault();
    const r = board.getBoundingClientRect();
    st.view = cvZoomAt(st.view, e.clientX - r.left, e.clientY - r.top, st.view.z * (e.deltaY < 0 ? 1.1 : 1 / 1.1));
    applyView();
    save();
  }, { passive: false });
  board.addEventListener("dblclick", () => {
    const it = byId(lastHit);
    if (it && !it.pending) viewer(it);
  });
  board.addEventListener("dragover", (e) => e.preventDefault());
  board.addEventListener("drop", (e) => { e.preventDefault(); addFiles(e.dataTransfer.files, toWorld(e.clientX, e.clientY)); });
  // 鍵盤與貼上掛在整頁：離開畫布頁就自己拿掉；在輸入框裡打字時不攔
  const typing = (t) => t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT" || t.isContentEditable);
  const onKey = (e) => {
    if (!board.isConnected) { document.removeEventListener("keydown", onKey); document.removeEventListener("paste", onPaste); return; }
    if (typing(e.target) || document.documentElement.classList.contains("viewer-open")) return;
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "a") { e.preventDefault(); sel = st.items.filter((x) => !x.pending).map((x) => x.id); paint(); }
    else if ((e.key === "Delete" || e.key === "Backspace") && sel.length) { e.preventDefault(); remove(sel); }
    else if (e.key === "Escape" && sel.length) { sel = []; paint(); }
  };
  const onPaste = (e) => {
    if (!board.isConnected || typing(e.target)) return;
    const files = [...(e.clipboardData?.items || [])].filter((x) => x.kind === "file").map((x) => x.getAsFile()).filter(Boolean);
    if (files.length) { e.preventDefault(); addFiles(files); }
  };
  document.addEventListener("keydown", onKey);
  document.addEventListener("paste", onPaste);
  imeGuard(fPrompt, () => go.onclick(), { shiftNewline: true });
  up.onclick = () => pick.click();
  pick.onchange = (e) => { const fs = [...e.currentTarget.files]; e.currentTarget.value = ""; addFiles(fs); };
  fit.onclick = () => { const r = board.getBoundingClientRect(); st.view = cvFit(st.items, r.width, r.height); applyView(); save(); };
  one.onclick = () => { const r = board.getBoundingClientRect(); st.view = cvZoomAt(st.view, r.width / 2, r.height / 2, 1); applyView(); save(); };
  fModel.onchange = (e) => { S.sdModel = e.target.value; syncInfo(); };

  applyView();
  paint();
  // 上次離開時還在產的：接著追
  [...new Set(st.items.filter((x) => x.pending).map((x) => x.job))].forEach(watch);
  return root;
}
