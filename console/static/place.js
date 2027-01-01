/* 資料放在哪：把模型存放區（每台機器）與主控台的資料（對話、知識庫、記錄）搬到別的磁碟。
   兩邊同一套走法：選位置 → 先算放不放得下 → 複製（照常使用）→ 切換 → 人確認沒問題才刪舊的。 */

const gibOf = (b) => ((b || 0) < 107374182 ? `${fmt((b || 0) / 1048576, 1)} MiB` : `${fmt(b / 1073741824, 1)} GiB`);

// 一排按鈕：[文字, 做什麼, 樣式]
function actRow(items) {
  const w = el("div", "slot-actions");
  items.filter(Boolean).forEach(([t, fn, cls]) => {
    const b = el("button", "btn sm" + (cls ? " " + cls : ""), t);
    b.onclick = async (_e) => { b.disabled = true; try { await fn(); } catch (ex) { toast(ex.message, "bad"); } finally { b.disabled = false; } };
    w.appendChild(b);
  });
  return w;
}

// 選磁碟或自己填路徑；回傳 {box, value()}
function diskPick(opts, hint) {
  const sel = selectInput([...opts, ["__custom", "自訂路徑…"]], opts[0]?.[0] ?? "__custom");
  const own = textInput("", "例：/Volumes/Data/xConsole 或 D:\\xConsole");
  const sync = () => { own.hidden = sel.value !== "__custom"; };
  sel.onchange = (_e) => sync();
  sync();
  const box = fieldBox("搬到哪裡", sel, hint);
  box.appendChild(own);
  imeGuard(own, () => {});
  return { box, value: () => sel.value === "__custom" ? own.value.trim() : sel.value };
}

// 進度：文字與長條都只改內容，不重建
function moveBar() {
  const box = el("div", "upd-dl"), text = el("p", "small"), bar = el("div", "bar"), seg = el("div", "seg"), sub = el("p", "small muted break");
  bar.appendChild(seg);
  box.append(text, bar, sub);
  return { box, set(t, done, total, s) {
    if (text.textContent !== t) text.textContent = t;
    seg.style.width = total ? `${Math.min(100, (done / total) * 100)}%` : "0%";
    if (sub.textContent !== s) sub.textContent = s;
  } };
}

// 看進度：phase沒變就只更新數字，變了才重畫這張卡
function movePoll(body, read, draw, active, fill) {
  let now = null;
  const tick = async () => {
    if (!body.isConnected) return;
    let st = null;
    try { st = await read(); } catch (ex) { if (!now) { errNote(body, ex.message); return; } }
    if (!body.isConnected) return;
    if (st && (st.phase !== now?.phase || st.waiting !== now?.waiting)) { now = st; body.textContent = ""; draw(st); }
    if (st) fill(st);
    if (!st || active(st)) setTimeout(tick, 1500);
  };
  return () => { now = null; return tick(); };
}

/* ---- 模型存放區 */
function storeMoveCard({ n, lib }, many) {
  const c = card("把模型搬到別的磁碟", many ? n.name : "");
  c.id = "lib-move";
  const body = el("div", "stack");
  c.appendChild(body);
  loading(body);
  const url = `/api/node/${n.id}/library/move`;
  let bar = null, again = null;
  const act = async (name, req = {}) => { await api(`${url}/${name}`, { method: "POST", body: req }); await again(); };
  const ask = (title, text, label, fn, danger) => modal({ title, bodyNode: el("p", danger ? "note bad" : "note", text), confirmText: label, danger,
    onConfirm: async () => { try { await fn(); } catch (ex) { toast(ex.message, "bad"); } } });
  const revert = async () => {
    try { await act("revert"); } catch (ex) { ask("改回舊位置", `${ex.message}。`, "還是要改回去", () => act("revert", { force: true })); }
  };

  const form = async () => {
    body.appendChild(el("p", "small muted", `現在放在${lib.root}。硬碟快滿、想換到比較大或比較快的磁碟時用；複製的時候照常使用，最後切換時用到的模型會停一下再自動開回來。`));
    const open = el("button", "btn sm", "選新位置");
    body.appendChild(open);
    open.onclick = async (_e) => {
      open.disabled = true;
      let info;
      try { info = await api(`/api/node/${n.id}/machine`); } catch (ex) { toast(ex.message, "bad"); open.disabled = false; return; }
      open.remove();
      const opts = info.storage.filter((x) => x.path !== lib.root).map((x) => [x.path,
        `${x.path}（${x.external ? "外接" : ""}${x.hdd ? "機械硬碟，載入會變慢" : "SSD"}・剩${fmt(x.free_gib, 0)} GiB）`]);
      const pick = diskPick(opts, "要選一個空的或還不存在的資料夾");
      const out = el("div", "stack");
      const calc = async () => {
        out.textContent = "";
        loading(out);
        let r;
        try { r = await api(`${url}/check`, { method: "POST", body: { path: pick.value() } }); } catch (ex) { errNote(out, ex.message); return; }
        out.textContent = "";
        if (!r.ok) { out.appendChild(el("p", "note bad", r.error)); return; }
        out.appendChild(el("p", "note", `要搬${int(r.files)}個檔、${fmt(r.total_gib)} GiB；新位置剩${fmt(r.free_gib, 0)} GiB，放得下。`));
        if (r.external) out.appendChild(el("p", "note warn", "這是外接硬碟：拔掉的時候，上面的模型都用不了，接回來會自動恢復。"));
        if (r.stops.length) out.appendChild(el("p", "small muted", `切換時會停一下、再自動開回來：${r.stops.join("、")}`));
        out.appendChild(actRow([["開始搬", async () => { await api(url, { method: "POST", body: { path: r.path } }); await again(); }, "primary"]]));
      };
      body.append(pick.box, actRow([["先算放不放得下", calc, "primary"]]), out);
    };
  };

  let was = "";
  const draw = (st) => {
    bar = null;
    // 剛換好位置：上面的表格與清單都還是舊的，整頁重讀一次
    if (was && was !== st.phase && ["switched", "reverted", "done"].includes(st.phase)) { viewLib(); return null; }
    was = st.phase;
    if (st.phase === "none") return form();
    const where = el("p", "small break");
    where.append(el("span", "muted", "從"), el("code", "mono", st.from), el("span", "muted", "搬到"), el("code", "mono", st.to));
    body.appendChild(where);
    if (["copying", "waiting", "switching", "cleaning"].includes(st.phase)) {
      bar = moveBar();
      body.appendChild(bar.box);
      if (st.phase === "copying" || st.phase === "waiting") body.appendChild(actRow([["暫停", () => act("pause")]]));
    } else if (st.phase === "paused" || st.phase === "failed") {
      body.appendChild(el("p", "note " + (st.phase === "failed" ? "bad" : "warn"), st.error || "已暫停。模型還在舊位置，照常使用；接著搬不會重來。"));
      body.appendChild(actRow([["接著搬", () => act("resume"), "primary"],
        ["不搬了", async () => ask("不搬了", "會刪掉新位置那一份還沒搬完的檔。舊位置的模型不受影響。", "不搬了", () => act("abandon"), true)]]));
    } else if (st.phase === "done") {
      body.appendChild(el("p", "note", `舊的那一份刪掉了，騰出${fmt(st.freed_gib)} GiB。`));
      if (st.kept) body.appendChild(el("p", "note warn", `有${int(st.kept)}個檔不是搬過去的那一批，沒有替你刪，還在${st.kept_in}。`));
      body.appendChild(actRow([["知道了", () => act("dismiss"), "primary"]]));
    } else {
      const back = st.phase === "reverted";
      body.appendChild(el("p", "note", back ? "已經改回舊位置。確認模型都正常後，再刪掉新位置那一份。" : "搬好了，現在用的是新位置。舊的那一份還留著；先用用看，確認模型都正常再刪。"));
      (st.restart || []).filter((x) => !x.ok).forEach((x) => body.appendChild(el("p", "note bad", `${x.name}沒有自動開回來：${x.error}。請到「執行」頁按一次啟動。`)));
      const old = back ? st.to : st.from;
      body.appendChild(actRow([["刪掉不用的那一份", async () => ask("刪掉不用的那一份", `會永久刪除${old}裡搬過的檔，無法復原。`, "永久刪除", () => act("clean"), true), "primary"],
        back ? null : ["改回舊位置", revert], ["先留著", () => act("dismiss")]]));
    }
    return null;
  };
  const fill = (st) => {
    if (!bar) return;
    const t = { copying: "複製中，模型照常使用", waiting: st.waiting || "等正在做的事做完", switching: "切換中，用到的模型會停一下", cleaning: "刪除舊的那一份" }[st.phase];
    bar.set(t, st.done_bytes, st.total_bytes, `${gibOf(st.done_bytes)} / ${gibOf(st.total_bytes)}${st.speed ? "・" + fmtSpeed(st.speed) : ""}`);
  };
  again = movePoll(body, () => api(url), draw, (st) => ["copying", "waiting", "switching", "cleaning"].includes(st.phase), fill);
  setTimeout(again);                 // 等這張卡放上畫面才開始讀
  return c;
}

/* ---- 主控台的資料：設定 › 日常維護 › 資料放在哪 */
function settingsData(wrap) {
  const c = card("主控台的資料", "對話、知識庫、記錄、附件與內部鏡像；模型檔另外放在每台機器上");
  wrap.appendChild(c);
  const body = el("div", "stack");
  c.appendChild(body);
  loading(body);
  const link = card("模型檔", "每台機器各放各的，到「模型 › 存放區」搬");
  link.appendChild(actRow([["去存放區", async () => goPage("store")]]));
  wrap.appendChild(link);
  let info = null, bar = null, again = null;
  const act = async (name, req = {}) => { await api(`/api/data/${name}`, { method: "POST", body: req }); await again(); };

  const start = (path) => modal({ title: path ? "開始搬主控台的資料" : "搬回預設位置", confirmText: "開始搬", bodyNode:
    el("p", "note", "先在背景複製，主控台照常使用。複製完要你按「切換」，主控台會重新啟動約十秒，這時候正在產生的回答會中斷；執行中的模型不受影響。"),
    onConfirm: async () => { try { await act("move", { path }); } catch (ex) { toast(ex.message, "bad"); } } });

  const form = () => {
    const opts = info.disks.map((d) => [d.path, `${d.path}（剩${gibOf(d.free)}）`]);
    const pick = diskPick(opts, "要選一個空的或還不存在的資料夾。放在外接硬碟的話，拔掉時主控台會停在提示頁，接回來才繼續");
    const out = el("div", "stack");
    const calc = async () => {
      out.textContent = "";
      const path = pick.value();
      if (!path) { out.appendChild(el("p", "note bad", "請填新位置")); return; }
      let r;
      try { r = await api("/api/data/check", { method: "POST", body: { path } }); } catch (ex) { out.appendChild(el("p", "note bad", ex.message)); return; }
      out.appendChild(el("p", "note", `要搬${gibOf(r.size)}，放得下。`));
      out.appendChild(actRow([["開始搬", async () => start(r.path), "primary"]]));
    };
    body.append(pick.box, actRow([["先算放不放得下", calc, "primary"], info.is_default ? null : ["搬回預設位置", async () => start("")]]), out,
      el("p", "small muted", "加密金鑰、帳號密碼、憑證與機器名單留在原本的系統碟，不會跟著搬：那顆硬碟被拿走，也解不開裡面的對話。"));
  };

  const switchNow = async () => {
    await api("/api/data/switch", { method: "POST", body: {} });
    body.textContent = "";
    body.appendChild(el("p", "note warn", "主控台重新啟動中，等它回來…"));
    for (;;) {
      await new Promise((ok) => setTimeout(ok, 2000));
      if (!body.isConnected) return;
      try { if ((await api("/api/data")).move.phase !== "switch") { location.reload(); return; } } catch (_) { /* 還在重新啟動 */ }
    }
  };

  const draw = (st) => {
    bar = null;
    const kv = el("p", "small break");
    kv.append(el("span", "muted", "現在放在"), el("code", "mono", info.path), el("span", "muted", `${info.is_default ? "（預設位置）" : ""}・共${gibOf(info.size)}・這顆碟剩${gibOf(info.free)}`));
    body.appendChild(kv);
    if (st.phase === "copying") {
      bar = moveBar();
      body.append(bar.box, actRow([["取消", () => act("cancel")]]));
    } else if (st.phase === "ready") {
      body.append(el("p", "note", `檔案已經複製到${st.to}。按「切換」後主控台會重新啟動約十秒，把資料庫也搬過去；沒有成功的話會自動用回舊位置。`),
        actRow([["切換", switchNow, "primary"], ["不搬了", () => act("cancel")]]));
    } else if (st.phase === "switched") {
      body.append(el("p", "note", "搬好了，現在用的是新位置。舊的那一份還留著；先看看對話與記錄都在，再刪。"),
        actRow([["刪掉舊的那一份", async () => modal({ title: "刪掉舊的那一份", danger: true, confirmText: "永久刪除",
          bodyNode: el("p", "note bad", `會永久刪除${st.from}裡搬過的資料，無法復原。`),
          onConfirm: async () => { try { await act("clean"); } catch (ex) { toast(ex.message, "bad"); } } }), "primary"], ["先留著", () => act("dismiss")]]));
    } else {
      if (st.phase === "failed") body.append(el("p", "note bad", st.error), actRow([["接著搬", () => act("move", { path: st.to === info.default ? "" : st.to }), "primary"], ["不搬了", () => act("cancel")]]));
      else {
        if (st.phase === "done") body.append(el("p", "note", `舊的那一份刪掉了，騰出${gibOf(st.freed)}。`));
        form();
      }
    }
  };
  again = movePoll(body, async () => { info = await api("/api/data"); return info.move; }, draw, (st) => st.phase === "copying",
    (st) => bar?.set("複製中，主控台照常使用", st.done, st.total, `${gibOf(st.done)} / ${gibOf(st.total)}`));
  again();
}
