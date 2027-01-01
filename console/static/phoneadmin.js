/* ================================================================ 手機與Telegram（電腦這一邊）
   連一支手機、核對數字、撤銷、讓手機看電腦畫面，以及綁定自己的Telegram機器人。
   協定與手機頁在console/phone.py、phone.js；這裡只有設定。 */

function qrSvg(rows) {
  const n = rows.length + 8, s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  s.setAttribute("viewBox", `0 0 ${n} ${n}`);
  s.setAttribute("class", "qr");
  s.setAttribute("role", "img");
  s.setAttribute("aria-label", "QR碼");
  s.setAttribute("shape-rendering", "crispEdges");
  const p = document.createElementNS("http://www.w3.org/2000/svg", "path");
  p.setAttribute("d", rows.flatMap((r, y) => [...r].map((v, x) => (v === "1" ? `M${x + 4} ${y + 4}h1v1h-1z` : ""))).join(""));
  s.appendChild(p);
  return s;
}
const awayPost = (path, body = {}) => api(path, { method: "POST", body });
function awayBtn(label, cls, fn) {
  const b = el("button", "btn sm " + (cls || ""), label);
  b.onclick = async (_e) => { b.disabled = true; try { await fn(); } catch (ex) { toast(ex.message, "bad"); } finally { b.disabled = false; } };
  return b;
}
const awaySelect = (rows, v) => {
  const s = el("select");
  rows.forEach(([k, t]) => { const o = el("option", null, t); o.value = k; s.appendChild(o); });
  if (rows.some(([k]) => k === v)) s.value = v;
  return s;
};
function awaySwitch(label, on) {
  const r = el("label", "switch-row"), i = el("input", "switch");
  i.type = "checkbox";
  i.checked = !!on;
  r.append(el("span", null, label), i);
  r.input = i;
  return r;
}

async function viewAway() {
  const main = $("#main"), v = S.view;
  main.textContent = "";
  const wrap = el("div", "wrap");
  main.appendChild(wrap);
  const grid = el("div", "grid away-grid"), pc = card("手機", "看進度、按允許或拒絕、看檔案、跟模型對話"), tc = card("Telegram", "不想開網頁的人，用訊息交辦");
  const plist = el("div"), tlist = el("div");
  loading(plist);
  pc.appendChild(plist);
  tc.appendChild(tlist);
  grid.append(pc, tc);
  wrap.appendChild(grid);
  let d, seen = {}, sigP = "", sigB = "";
  const load = async () => {
    try { d = await api("/api/phone"); } catch (ex) { if (S.view === v && !sigP) errNote(plist, ex.message); return; }
    if (S.view !== v) return;
    // 「上次使用」常常在變，只改那幾個字；其他有變才重畫那一張卡
    const p = JSON.stringify([d.on, d.reachable, d.urls, d.devices.map((x) => [x.id, x.name, !!x.screen])]);
    const b = JSON.stringify([d.telegram_on, d.bots.map((x) => ({ ...x, binding: !!x.binding }))]);
    if (p !== sigP) { sigP = p; seen = drawPhones(plist, d, load); }
    if (b !== sigB) { sigB = b; drawBots(tlist, d, load); }
    d.devices.forEach((x) => { if (seen[x.id]) setText(seen[x.id], x.last ? `最後一次使用：${fmtWhen(x.last)}` : "還沒用過"); });
  };
  await load();
  if (S.view !== v || !d) return;
  if (d.settings) wrap.appendChild(awaySettings(d, load));
  S.live = load;
}

/* ---------------------------------------------------------------- 手機 */

function drawPhones(box, d, load) {
  box.textContent = "";
  const seen = {};
  if (!d.on) { box.appendChild(el("p", "note", "管理者關掉了手機連線。")); return seen; }
  if (!d.reachable) {
    box.appendChild(el("p", "note warn", "這台現在只有自己能用，手機連不進來。先打開「區網存取」，手機才找得到這台。"));
    box.appendChild(awayBtn("去打開區網存取", "primary", () => goPage("set:account")));
    return seen;
  }
  d.devices.forEach((p) => {
    const r = el("div", "sched-chan-row"), info = el("div", "sched-chan-info"), acts = el("div", "sched-chan-acts");
    seen[p.id] = el("span", "small muted");
    info.append(el("b", null, p.name), seen[p.id]);
    if (p.screen) info.appendChild(el("span", "small", `可以看「${p.screen.node_name}」的畫面`));
    if (isAdmin()) acts.appendChild(p.screen ? awayBtn("停止看畫面", "danger", async () => { await awayPost(`/api/phone/devices/${p.id}/screen`, { on: false }); load(); })
      : awayBtn("讓它看畫面", "", () => screenDialog(p, load)));
    acts.append(awayBtn("改名", "", () => {
      const name = textInput(p.name, "例：我的手機"), body = el("div", "stack");
      name.maxLength = 30;
      body.appendChild(fieldBox("名稱", name));
      const dlg = schedDialog("手機改名", body, [["儲存", "primary", async () => { await awayPost(`/api/phone/devices/${p.id}/rename`, { name: name.value }); load(); }]]);
      imeGuard(name, () => dlg.buttons[0].click());
      name.focus();
    }), awayBtn("撤銷", "danger", () => modal({ title: `撤銷「${p.name}」`, bodyNode: el("p", null, "這支手機馬上連不進來。要再用，得重新掃QR碼。"), confirmText: "撤銷", danger: true,
      onConfirm: async () => { try { await awayPost(`/api/phone/devices/${p.id}/revoke`); toast("已撤銷", "ok"); } catch (ex) { toast(ex.message, "bad"); } load(); } })));
    r.append(info, acts);
    box.appendChild(r);
  });
  const row = el("div", "slot-actions");
  row.appendChild(awayBtn("連一支手機", "primary", () => pairDialog(d, load)));
  box.append(row, el("p", "small muted", "手機的身分就是你的帳號，改不了系統設定。手機不見了就按「撤銷」。改密碼會把全部手機一起移除。"));
  return seen;
}

function pairHelp(d) {
  const x = el("details"), u = el("ul");
  x.appendChild(el("summary", null, "手機打不開？"));
  ["手機要跟這台在同一個Wi-Fi，或先連上你們的VPN。有些訪客Wi-Fi會隔開彼此的裝置。", "這台的防火牆要允許xConsole的連線，出現詢問時按「允許」。",
    ...(d.self_signed ? ["這台用的是暫用憑證，手機會先出現「連線不是私人連線」。選「進階」或「顯示詳細資訊」，再按繼續前往。管理者換上正式憑證後就不會再出現。"] : [])]
    .forEach((t) => u.appendChild(el("li", null, t)));
  x.appendChild(u);
  return x;
}

function pairDialog(d, load) {
  const body = el("div", "stack pair"), stage = el("div", "stack"), pick = awaySelect(d.urls.map((u) => [u, u]));
  body.appendChild(stage);
  let pid = null, turn = 0;
  const start = async () => {
    const mine = ++turn;
    pid = null;
    loading(stage);
    let p;
    try { p = await awayPost("/api/phone/pair/start", { url: pick.value }); } catch (ex) { errNote(stage, ex.message); return; }
    if (mine !== turn || !body.isConnected) { awayPost("/api/phone/pair/cancel", { pid: p.pid }).catch(() => {}); return; }
    pid = p.pid;
    const left = el("p", "small muted");
    stage.replaceChildren(el("p", null, "用手機的相機掃這個QR碼，打開跳出來的網址。"), qrSvg(p.qr), left);
    if (d.urls.length > 1) stage.appendChild(fieldBox("手機用哪個網址連進來", pick, "掃了打不開，就換另一個試試"));
    stage.appendChild(pairHelp(d));
    for (;;) {
      await new Promise((ok) => { setTimeout(ok, 1200); });
      if (mine !== turn) return;
      if (!body.isConnected) { awayPost("/api/phone/pair/cancel", { pid }).catch(() => {}); return; }
      let s;
      try { s = await api(`/api/phone/pair?pid=${pid}`); } catch (ex) { again(ex.message); return; }
      if (mine !== turn) return;
      if (s.state === "confirm") { confirmCode(s); return; }
      setText(left, `QR碼只能用一次，${Math.floor(s.left / 60)}分${String(s.left % 60).padStart(2, "0")}秒後失效`);
    }
  };
  const again = (why) => stage.replaceChildren(el("p", "note warn", why), awayBtn("重新產生QR碼", "primary", start));
  const confirmCode = (s) => {
    const row = el("div", "slot-actions"), answer = (ok) => async () => {
      try { await awayPost("/api/phone/pair/answer", { pid, ok }); } catch (ex) { again(ex.message); return; }
      if (ok) { dlg.close(); toast(`「${s.name}」連上了`, "ok"); load(); } else again("已經拒絕，那支手機沒有連上。");
    };
    row.append(awayBtn("數字相同，同意", "primary", answer(true)), awayBtn("數字不同，拒絕", "danger", answer(false)));
    stage.replaceChildren(el("p", null, `「${s.name}」要連到你的帳號。請看手機上的數字，跟這裡一樣才按同意。`), el("p", "pair-code mono", s.code), row);
  };
  pick.onchange = (_e) => start();
  const dlg = schedDialog("連一支手機", body, []);
  start();
}

function screenDialog(p, load) {
  const nodes = (S.fleet?.nodes || []).filter((n) => n.online), pick = awaySelect(nodes.map((n) => [n.id, n.name])), body = el("div", "stack");
  if (!nodes.length) { toast("現在沒有連得上的機器", "bad"); return; }
  body.append(el("p", null, `「${p.name}」可以看到這台電腦的整個畫面，只能看，不能操作。30分鐘後自動關掉。`), fieldBox("看哪一台", pick),
    el("p", "note", "xConsole的網頁要開著才有效，每一頁上面都會顯示誰在看，隨時可以按停止。"));
  schedDialog("讓手機看電腦畫面", body, [["打開", "primary", async () => { await awayPost(`/api/phone/devices/${p.id}/screen`, { on: true, node: pick.value }); load(); checkWatching(); }]]);
}

// 每一頁都看得到：哪支手機可以看、正在看哪一台。固定來問也等於告訴主控台「提示看得到」
async function checkWatching() {
  const b = $("#watch-banner");
  if (!b || !isAdmin()) return;
  let items;
  try { items = (await api("/api/phone/watching")).items; } catch (_) { return; }
  b.hidden = !items.length;
  if (!items.length) return;
  const s = items.find((x) => x.watching) || items[0];
  setText(b.firstElementChild, s.watching ? `「${s.name}」正在看「${s.node_name}」的畫面` : `「${s.name}」可以看「${s.node_name}」的畫面`);
  b.lastElementChild.onclick = async (_e) => {
    try { for (const x of items) await awayPost("/api/phone/screen/stop", { device: x.device }); toast("已停止", "ok"); } catch (ex) { toast(ex.message, "bad"); }
    checkWatching();
    if (S.view === "away") S.live?.();
  };
}

/* ---------------------------------------------------------------- Telegram */

function drawBots(box, d, load) {
  box.textContent = "";
  if (!d.telegram_on) { box.appendChild(el("p", "note", "管理者關掉了Telegram。")); return; }
  box.appendChild(el("p", "note warn", "Telegram不是端對端加密，你交代的事、回覆與檔案都會經過Telegram的伺服器。機密內容請改用手機頁。"));
  d.bots.forEach((b) => {
    const r = el("div", "sched-chan-row"), info = el("div", "sched-chan-info"), acts = el("div", "sched-chan-acts");
    const ready = b.owner && !b.stale;
    info.append(el("b", null, b.bot ? `@${b.bot}` : b.name), el("span", "small muted", b.stale ? "改過密碼，要重新綁定才會再回應" : !b.owner ? b.binding ? "等你在Telegram按開始" : "還沒綁定，現在只能收定時任務的結果"
      : !b.on ? `綁定：${b.owner}・交辦已關閉` : b.folder && b.target ? `綁定：${b.owner}・工作資料夾「${b.folder}」` : `綁定：${b.owner}・還沒選工作資料夾與模型`));
    if (b.error) info.appendChild(el("span", "small note bad", b.error));
    if (ready) acts.appendChild(awayBtn("設定", b.folder && b.target ? "" : "primary", () => botDialog(b, load)));
    acts.append(awayBtn(ready ? "重新綁定" : "綁定", ready ? "" : "primary", async () => bindDialog(await awayPost(`/api/telegram/${b.id}/bind`), load)));
    if (b.owner) acts.appendChild(awayBtn("解除綁定", "danger", () => modal({ title: `解除綁定@${b.bot}`, bodyNode: el("p", null, "解除之後它不再收你的交代。權杖還留著，定時任務照樣可以推送到這裡。"), confirmText: "解除綁定", danger: true,
      onConfirm: async () => { try { await awayPost(`/api/telegram/${b.id}/unbind`); } catch (ex) { toast(ex.message, "bad"); } load(); } })));
    r.append(info, acts);
    box.appendChild(r);
  });
  const row = el("div", "slot-actions");
  row.appendChild(awayBtn("加一個機器人", d.bots.length ? "" : "primary", () => tokenDialog(load)));
  box.append(row, el("p", "small muted", "跟定時任務的「推送管道」是同一份設定，要刪除或改名請到那裡。"));
}

function tokenDialog(load) {
  const body = el("div", "stack"), how = el("ol"), token = el("input");
  ["在Telegram搜尋@BotFather，傳/newbot給它。", "照它問的取名字，最後它會給你一長串權杖。", "把那一整串貼在下面。"].forEach((t) => how.appendChild(el("li", null, t)));
  token.type = "password";
  token.autocomplete = "off";
  token.placeholder = "123456789:AA…";
  body.append(how, fieldBox("權杖（Bot Token）", token, "加密存在這台主控台，之後不會再顯示。"));
  const dlg = schedDialog("加一個Telegram機器人", body, [["下一步", "primary", async () => { const r = await awayPost("/api/telegram/add", { token: token.value.trim() }); load(); bindDialog(r, load); }]]);
  imeGuard(token, () => dlg.buttons[0].click());
  token.focus();
}

function bindDialog(r, load) {
  const body = el("div", "stack pair"), code = el("div", "slot-actions");
  code.append(el("code", "mono", r.command), awayBtn("複製", "", () => copyText(r.command)));
  const a = el("a", "btn sm", "在這台打開Telegram");
  a.href = r.url;
  a.target = "_blank";
  a.rel = "noopener noreferrer";
  body.append(el("p", null, `用裝了Telegram的手機掃這個QR碼，打開@${r.bot}，按「開始」。`), qrSvg(r.qr), a,
    el("p", "small muted", "掃不了的話，把下面這一行傳給機器人。它只認第一個傳對的人，10分鐘內有效。"), code);
  const dlg = schedDialog("綁定你的Telegram", body, []);
  (async () => {
    while (body.isConnected) {
      await new Promise((ok) => { setTimeout(ok, 2000); });
      if (!body.isConnected) return;
      let d;
      try { d = await api("/api/phone"); } catch (_) { continue; }
      const b = d.bots.find((x) => x.id === r.id);
      if (b && b.owner && !b.stale && !b.binding) { dlg.close(); load(); toast(`綁定好了：${b.owner}`, "ok"); if (!b.folder || !b.target) botDialog(b, load); return; }
    }
  })();
}

async function botDialog(b, load) {
  const nodes = (S.fleet?.nodes || []).filter((n) => n.online), body = el("div", "stack");
  const got = await Promise.all(nodes.map((n) => api(`/api/node/${n.id}/agent/folders`).then((r) => r.folders.map((f) => [JSON.stringify([n.id, f.name]), nodes.length > 1 ? `${f.name}（${n.name}）` : f.name]), () => [])));
  const spots = got.flat();
  if (!spots.length) {
    body.appendChild(el("p", null, "還沒有工作資料夾。先到「Agent任務」建立一個，再回來選。"));
    const dlg = schedDialog("機器人的設定", body, [["去建立", "primary", () => { dlg.close(); goPage("agent"); }]]);
    return;
  }
  if (!S.providers && isAdmin()) { try { S.providers = usableProviders(await api("/api/providers")); } catch (_) { S.providers = []; } }
  const spot = awaySelect(spots, JSON.stringify([b.node, b.folder])), model = el("select"), none = el("p", "note warn", "這台現在沒有開著的模型，先到「執行模型」啟動一個。");
  const fill = (v) => {
    const rows = agentModels(nodes.find((n) => n.id === JSON.parse(v)[0]));
    model.replaceChildren(...awaySelect(rows).children);
    if (rows.some(([k]) => k === b.target)) model.value = b.target;
    none.hidden = rows.length > 0;
  };
  spot.onchange = (e) => fill(e.target.value);
  fill(spot.value);
  const on = awaySwitch("收我在Telegram交代的工作", b.on), files = awaySwitch("做好之後把檔案一起傳給我", b.files !== false), notify = awaySwitch("在電腦上交辦的工作，也到Telegram通知我", b.notify);
  body.append(fieldBox("在哪個資料夾做", spot), fieldBox("用哪個模型", model), none, on, files, notify,
    el("p", "small muted", "檔案最大50 MB，一次最多傳5個。寫檔與執行指令之前，機器人都會先問你。"));
  schedDialog(`@${b.bot}的設定`, body, [["儲存", "primary", async () => {
    const [node, folder] = JSON.parse(spot.value);
    await awayPost(`/api/telegram/${b.id}/save`, { node, folder, target: model.value, on: on.input.checked, files: files.input.checked, notify: notify.input.checked });
    toast("已儲存，可以到Telegram交代工作了", "ok");
    load();
  }]]);
}

/* ---------------------------------------------------------------- 管理者 */

function awaySettings(d, load) {
  const c = card("管理者設定", "整台主控台共用"), grid = el("div", "grid away-grid"), left = el("div"), right = el("div");
  const url = textInput(d.settings.url, "https://ai.example.edu.tw"), ph = awaySwitch("讓大家用手機連", d.on), tg = awaySwitch("讓大家用Telegram機器人", d.telegram_on);
  url.maxLength = 120;
  left.appendChild(fieldBox("從外面連進來的網址（沒有就留空）", url, "你們自己的VPN或反向代理的網址。手機的內容有另外加密，反向代理看不到；手機頁的程式是從那裡送出去的，所以那台要是自己管的。"));
  right.append(ph, tg, el("p", "small muted", `現在共有${d.settings.phones}支手機配對過。關掉之後馬上全部斷開，再打開不必重新配對。`));
  grid.append(left, right);
  const save = awayBtn("儲存", "primary", async () => { await awayPost("/api/phone/settings", { url: url.value, phone: ph.input.checked, telegram: tg.input.checked }); toast("已儲存", "ok"); load(); });
  imeGuard(url, () => save.click());
  const row = el("div", "slot-actions");
  row.appendChild(save);
  c.append(grid, row);
  return c;
}
