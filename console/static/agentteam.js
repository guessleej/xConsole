/* 專家、團隊、任務範本與技能包。
   動線：在「Agent任務」挑一個範本（或自己寫），它會帶出適合的專家或團隊 → 想換做事方式時到「專家與團隊」改
   → 想教固定做法時到「技能」安裝或自己寫。角色只會縮小能用的工具，權限與核准照任務本身的規則。 */

const WHO_SCOPE = { builtin: ["內建", "idle"], shared: ["共用", "info"], mine: ["自己的", "ok"] };
const TEAM_PAGE = window.matchMedia("(max-width: 720px)").matches ? 4 : 9;

const agentLib = () => api("/api/agent/library");      // 範本、專家與團隊的清單
const whoKey = (kind, id) => `${kind}:${id}`;
function whoOf(lib, key) {
  const [kind, id] = String(key || "").split(":");
  const hit = (kind === "team" ? lib?.teams : kind === "role" ? lib?.roles : null)?.find((x) => x.id === id);
  return hit ? { kind, ...hit } : null;
}
// 自己取的名字不翻譯；內建的照畫面語言
function libText(tag, cls, text, scope) {
  const n = el(tag, cls, text);
  if (scope !== "builtin") n.dataset.i18nSkip = "";
  return n;
}

// 「交給誰做」的選單：一般Agent、團隊、專家（照分類分組）
function fillWho(sel, lib, value, missing) {
  const opts = [new Option("交給：一般Agent", "")];
  const group = (label, rows, kind) => {
    if (!rows.length) return;
    const g = el("optgroup");
    g.label = label;
    rows.forEach((r) => {
      const o = new Option(r.name, whoKey(kind, r.id));
      if (r.scope !== "builtin") o.dataset.i18nSkip = "";
      g.appendChild(o);
    });
    opts.push(g);
  };
  group("團隊（幾位輪流做，再合起來）", lib?.teams || [], "team");
  (lib?.cats || []).forEach((c) => group(c.name, (lib.roles || []).filter((r) => r.cat === c.id), "role"));
  sel.replaceChildren(...opts);
  // 任務用的那個角色後來刪掉了：選單上還是要看得出是誰做的
  if (value && !whoOf(lib, value) && missing) sel.appendChild(new Option(missing, value));
  sel.value = value || "";
  if (sel.selectedIndex < 0) sel.value = "";
}

/* ---- 任務範本：沒有選任務時放在Agent頁的中間，先挑分類再挑一張 */
function templateBoard(lib, onPick) {
  const box = el("div", "tpl"), bar = el("div", "chips tpl-cats"), list = el("div", "tpl-list");
  bar.setAttribute("role", "group");
  bar.setAttribute("aria-label", "範本分類");
  const draw = (cat) => {
    S.agentCat = cat;
    bar.querySelectorAll("button").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.id === cat)));
    list.replaceChildren(...lib.templates.filter((t) => t.cat === cat).map((t) => {
      const b = el("button", "tpl-card"), who = whoOf(lib, t.who);
      b.type = "button";
      b.append(el("b", null, t.title), el("span", "small", t.desc));
      if (who) b.appendChild(el("span", "chip " + (who.kind === "team" ? "info" : "idle"), who.name));
      b.onclick = (_e) => onPick(t);
      return b;
    }));
  };
  lib.cats.filter((c) => lib.templates.some((t) => t.cat === c.id)).forEach((c) => {
    const b = el("button", "chip-btn", c.name);
    b.type = "button";
    b.dataset.id = c.id;
    b.onclick = (_e) => draw(c.id);
    bar.appendChild(b);
  });
  box.append(bar, list);
  draw(lib.cats.some((c) => c.id === S.agentCat) ? S.agentCat : lib.cats[0].id);
  return box;
}

// 範本裡【】是要換掉的字：把第一個選起來，直接打字就換
function selectBlank(ta) {
  ta.focus();
  const m = /【[^】]*】/.exec(ta.value);
  if (m) ta.setSelectionRange(m.index, m.index + m[0].length);
}

const whoNote = (lib, who) => (who.kind === "team"
  ? `這個團隊會照順序做：${who.members.map((m) => lib.roles.find((r) => r.id === m)?.name || "（已刪除）").join("、")}，最後由主持人合成。最多呼叫模型${who.calls}次、${who.minutes}分鐘，比一般任務久`
  : `會照「${who.name}」的做事方式，只用它勾選的工具；權限與核准不變`);

/* ================================================================ 專家與團隊頁 */

async function viewTeam() {
  const main = $("#main"), v = S.view;
  main.textContent = "";
  const wrap = el("div", "wrap");
  main.appendChild(wrap);
  let lib;
  try { lib = await agentLib(); await needProviders(); } catch (ex) { if (S.view === v) wrap.appendChild(el("p", "note bad", ex.message)); return; }
  if (S.view !== v) return;
  const st = S.teamPage = S.teamPage || { tab: "roles", cat: "", q: "", page: 0 };
  const add = el("button", "btn primary");
  headActs(add);
  const c = el("section", "card");
  const bar = el("div", "chip-row team-bar"), tabs = el("div", "tabbar"), count = el("span", "small muted"), pager = el("div", "tabbar");
  const cat = selectInput([["", "全部分類"], ...lib.cats.map((x) => [x.id, x.name])], st.cat);
  cat.setAttribute("aria-label", "分類");
  const q = textInput(st.q, "搜尋名稱或說明");
  q.setAttribute("aria-label", "搜尋名稱或說明");
  const list = el("div", "team-list");
  bar.append(tabs, cat, q, el("span", "spacer"), count);
  c.append(bar, list, pager);
  wrap.appendChild(c);
  const reload = async () => { lib = await agentLib(); draw(); };
  const draw = () => {
    const roles = st.tab === "roles";
    setText(add, roles ? "新增專家" : "新增團隊");
    add.onclick = (_e) => (roles ? editRole(lib, null, reload) : editTeam(lib, null, reload));
    tabs.replaceChildren(...[["roles", "專家"], ["teams", "團隊"]].map(([id, label]) => {
      const b = el("button", null, label);
      b.type = "button";
      if (id === st.tab) b.setAttribute("aria-current", "true");
      b.onclick = (_e) => { st.tab = id; st.page = 0; draw(); };
      return b;
    }));
    const word = st.q.trim().toLowerCase();
    const rank = { mine: 0, shared: 1, builtin: 2 };
    const rows = (roles ? lib.roles : lib.teams).filter((r) => (!st.cat || r.cat === st.cat) && (!word || `${r.name}${r.desc}`.toLowerCase().includes(word)))
      .sort((a, b) => rank[a.scope] - rank[b.scope]);
    const pages = Math.max(1, Math.ceil(rows.length / TEAM_PAGE));
    st.page = Math.min(st.page, pages - 1);
    setText(count, roles ? `共${rows.length}位專家` : `共${rows.length}個團隊`);
    list.replaceChildren(...rows.slice(st.page * TEAM_PAGE, (st.page + 1) * TEAM_PAGE).map((r) => (roles ? roleCard(lib, r, reload) : teamCard(lib, r, reload))));
    if (!rows.length) list.appendChild(el("p", "small muted", "沒有符合的；換個分類或清掉搜尋的字"));
    pager.hidden = pages < 2;
    pager.replaceChildren(...Array.from({ length: pages }, (_x, i) => {
      const b = el("button", null, String(i + 1));
      b.type = "button";
      b.setAttribute("aria-label", `第${i + 1}頁`);
      if (i === st.page) b.setAttribute("aria-current", "true");
      b.onclick = (_e) => { st.page = i; draw(); };
      return b;
    }));
  };
  cat.onchange = (e) => { st.cat = e.target.value; st.page = 0; draw(); };
  q.oninput = (e) => { st.q = e.target.value; st.page = 0; draw(); };
  draw();
}

function libCard(lib, r, kind, acts) {
  const c = el("div", "team-card"), top = el("div", "team-top"), row = el("div", "slot-actions");
  top.append(libText("b", null, r.name, r.scope), el("span", "chip " + WHO_SCOPE[r.scope][1], WHO_SCOPE[r.scope][0]));
  c.append(top, libText("p", "small muted", r.desc || "（沒有說明）", r.scope === "builtin" || !r.desc ? "builtin" : r.scope));
  const use = el("button", "btn sm", "交給他做");
  use.onclick = (_e) => { S.agentWho = whoKey(kind, r.id); S.agentTask = ""; goPage("agent"); };
  row.append(use, ...acts.filter(Boolean).map(([label, fn, cls]) => {
    const b = el("button", "link-btn" + (cls ? " " + cls : ""), label);
    b.onclick = (_e) => fn();
    return b;
  }));
  return { c, row };
}
// 只是看內容的視窗：按鈕寫「關閉」，不寫「取消」
function readModal(title, bodyNode) {
  const ov = modal({ title, bodyNode });
  ov.querySelector(".actions .btn").textContent = "關閉";
  return ov;
}
const canEdit = (lib, r) => r.scope === "mine" || (r.scope === "shared" && lib.manage);

function roleCard(lib, r, reload) {
  const { c, row } = libCard(lib, r, "role", [
    canEdit(lib, r) ? ["修改", () => editRole(lib, r, reload)] : ["看內容", () => showRole(lib, r, reload)],
    canEdit(lib, r) && ["刪除", () => dropItem("roles", r, reload), "danger-t"]]);
  const chips = el("div", "chips");
  lib.tools.filter((t) => r.tools.includes(t.id)).forEach((t) => chips.appendChild(el("span", "chip idle", t.name)));
  if (!r.tools.length) chips.appendChild(el("span", "chip idle", "只寫字，不用工具"));
  c.append(chips, row);
  return c;
}
function teamCard(lib, t, reload) {
  const { c, row } = libCard(lib, t, "team", [
    canEdit(lib, t) ? ["修改", () => editTeam(lib, t, reload)] : ["複製一份來改", () => editTeam(lib, { ...t, id: "", scope: "mine" }, reload)],
    canEdit(lib, t) && ["刪除", () => dropItem("teams", t, reload), "danger-t"]]);
  const chips = el("div", "chips");
  t.members.forEach((m, i) => {
    const r = lib.roles.find((x) => x.id === m);
    chips.appendChild(libText("span", "chip " + (r ? "idle" : "bad"), `${i + 1}. ${r?.name || "已刪除的專家"}`, r?.scope || "builtin"));
  });
  c.append(chips, el("p", "small muted", `最多${t.calls}次・${t.minutes}分鐘・${int(t.tokens)} tokens`), row);
  return c;
}
function dropItem(what, r, reload) {
  modal({ title: `刪除「${r.name}」`, danger: true, confirmText: "刪除", hasInput: false,
    bodyNode: el("p", "small", what === "roles" ? "刪掉之後，用到這位專家的團隊要重新選人；做過的任務紀錄不受影響。" : "刪掉之後不能再交給這個團隊；做過的任務紀錄不受影響。"),
    onConfirm: async () => {
      try { await api(`/api/agent/${what}/${r.id}/delete`, { method: "POST", body: {} }); } catch (ex) { toast(ex.message, "bad"); return; }
      toast("已刪除", "ok");
      await reload();
    } });
}

function showRole(lib, r, reload) {
  const d = el("div"), pre = el("pre", "code-pre role-prompt", r.prompt);
  pre.dataset.i18nSkip = "";
  d.append(el("p", "small muted", r.scope === "shared" ? "這是管理員放的共用專家，要改請複製一份成自己的。" : "內建的專家不能直接改；想調整就複製一份，改成自己的。"), pre);
  const ov = readModal(r.name, d);
  const b = el("button", "btn primary", "複製一份來改");
  b.onclick = (_e) => { ov.remove(); editRole(lib, { ...r, id: "", scope: "mine" }, reload); };
  ov.querySelector(".actions").appendChild(b);
}

const sharedBox = (lib, on) => {
  const cb = el("input");
  cb.type = "checkbox";
  cb.checked = on;
  const row = el("label", "check-row");
  row.append(cb, el("span", null, "所有人都能用（共用的只有管理員能改）"));
  row.hidden = !lib.manage;
  return { cb, row };
};
const catSelect = (lib, v) => selectInput(lib.cats.map((x) => [x.id, x.name]), v || "office");

/* ---- 專家：名稱、做事方式、可以用的工具；可以請模型幫忙改寫，比較過才套用 */
function editRole(lib, r, reload) {
  const d = el("div"), L = lib.limits;
  const name = textInput(r?.name || "", "例：採購助理"), desc = textInput(r?.desc || "", "一句話說他擅長什麼");
  name.maxLength = L.name;
  desc.maxLength = L.desc;
  const cat = catSelect(lib, r?.cat);
  const f1 = el("div", "form-row");
  f1.append(fieldBox("名稱", name), fieldBox("分類", cat));
  const ta = el("textarea", "role-edit");
  ta.rows = 9;
  ta.maxLength = L.prompt;
  ta.value = r?.prompt || "";
  ta.placeholder = "他是誰、先看什麼再動手、成果要長什麼樣、哪些事不能做。例：你是仔細的採購助理。先看清楚規格與數量，再比較每一家的總價……";
  const tools = el("div", "role-tools");
  const boxes = lib.tools.map((t) => {
    const cb = el("input"), l = el("label", "check-row");
    cb.type = "checkbox";
    cb.value = t.id;
    cb.checked = r ? r.tools.includes(t.id) : ["read", "write"].includes(t.id);
    l.append(cb, el("span", null, t.name));
    tools.appendChild(l);
    return cb;
  });
  const sh = sharedBox(lib, r?.scope === "shared"), er = el("div");
  d.append(f1, fieldBox("說明", desc), fieldBox("做事方式", ta, `交給他的工作都會照這段做，最多${L.prompt}字`), improveBox(ta, lib),
    el("h4", "pick-h", "可以用的工具"), tools,
    el("p", "small muted", "沒勾的，就算他想用也會被程式擋下。勾了也不會多出權限：你的帳號不能做的事他一樣不能做，寫檔、送出資料、執行指令照樣先問你。"), sh.row, er);
  const ov = modal({ title: r?.id ? `修改「${r.name}」` : "新增專家", bodyNode: d, hasInput: true });
  ov.querySelector(".modal").classList.add("wide");
  formButton(ov, "儲存", "primary", async () => {
    try {
      await api("/api/agent/roles/save", { method: "POST", body: { ...(r?.id ? { id: r.id } : {}), name: name.value.trim(), desc: desc.value.trim(), cat: cat.value,
        prompt: ta.value.trim(), tools: boxes.filter((b) => b.checked).map((b) => b.value), shared: sh.cb.checked } });
    } catch (ex) { errNote(er, ex.message); return; }
    ov.remove();
    toast("已存好", "ok");
    await reload();
  });
  name.focus();
}

function improveBox(ta, lib) {
  const box = el("details", "role-improve"), n = curNode(), models = n?.online ? agentModels(n) : [];
  box.appendChild(el("summary", null, "請模型幫忙改寫"));
  if (!models.length) { box.appendChild(el("p", "small muted", "還沒有模型在跑；啟動一顆之後才能請它改寫。")); return box; }
  const pick = selectInput(models, S.agentModel || models[0][0]);
  pick.setAttribute("aria-label", "用哪個模型改寫");
  const want = textInput("", "想改的方向，例：更具體、語氣更正式、加上檢查步驟");
  want.maxLength = 500;
  const b = el("button", "btn sm", "改寫"), er = el("div"), out = el("div"), row = el("div", "skill-import-row");
  row.append(pick, want, b);
  b.onclick = async (_e) => {
    errNote(er, "");
    b.disabled = true;
    setText(b, "改寫中…");
    try {
      const r = await api("/api/agent/roles/improve", { method: "POST", body: { node: n.id, model: modelOf(pick.value), prompt: ta.value.trim(), want: want.value.trim() } });
      const neo = el("textarea", "role-edit"), use = el("button", "btn sm primary", "換成這份"), no = el("button", "btn sm", "不用");
      neo.rows = 9;
      neo.maxLength = lib.limits.prompt;
      neo.value = r.prompt;
      use.onclick = (_e) => { ta.value = neo.value; out.textContent = ""; ta.focus(); };
      no.onclick = (_e) => { out.textContent = ""; };
      const acts = el("div", "slot-actions");
      acts.append(use, no);
      out.replaceChildren(fieldBox("改寫後（可以再修）", neo), acts);
    } catch (ex) { errNote(er, ex.message); } finally { b.disabled = false; setText(b, "改寫"); }
  };
  imeGuard(want, () => b.click());
  box.append(row, er, out);
  return box;
}

/* ---- 團隊：誰先誰後、主持人、審查者與上限 */
function editTeam(lib, t, reload) {
  const d = el("div"), L = lib.limits, [lo, hi] = L.members;
  const name = textInput(t?.name || "", "例：活動企劃小組"), desc = textInput(t?.desc || "", "一句話說這個團隊做什麼");
  name.maxLength = L.name;
  desc.maxLength = L.desc;
  const cat = catSelect(lib, t?.cat);
  const f1 = el("div", "form-row");
  f1.append(fieldBox("名稱", name), fieldBox("分類", cat));
  const roleOpts = lib.roles.map((r) => [r.id, r.name]);
  const roleSelect = (v, first) => {
    const s = selectInput([...(first ? [["", first]] : []), ...roleOpts], v);
    if (v && s.value !== v) s.selectedIndex = -1;
    return s;
  };
  let members = (t?.members || lib.roles.slice(0, 2).map((r) => r.id)).slice();
  const rows = el("div", "team-members"), more = el("button", "btn sm", "再加一位");
  const draw = () => {
    rows.replaceChildren(...members.map((m, i) => {
      const r = el("div", "team-member"), s = roleSelect(m);
      s.setAttribute("aria-label", `第${i + 1}位`);
      s.onchange = (e) => { members[i] = e.target.value; };
      const up = el("button", "btn sm", "往前"), rm = el("button", "btn sm", "移除");
      up.disabled = !i;
      rm.disabled = members.length <= lo;
      up.onclick = (_e) => { [members[i - 1], members[i]] = [members[i], members[i - 1]]; draw(); };
      rm.onclick = (_e) => { members.splice(i, 1); draw(); };
      r.append(el("span", "ui-num", String(i + 1)), s, up, rm);
      return r;
    }));
    more.disabled = members.length >= hi;
  };
  more.onclick = (_e) => { members.push(lib.roles.find((r) => !members.includes(r.id))?.id || lib.roles[0].id); draw(); };
  draw();
  const lead = roleSelect(t?.lead || "", "用預設的主持人"), rev = roleSelect(t?.reviewer || "", "用預設的審查者");
  const f2 = el("div", "form-row");
  f2.append(fieldBox("主持人", lead, "分工、把大家的稿子合成一份"), fieldBox("審查者", rev, "挑出互相矛盾與沒有根據的地方"));
  const num = (k) => { const i = numInput(t?.[k] ?? L[k].default); i.min = L[k].min; i.max = L[k].max; i.step = k === "tokens" ? 10000 : 1; return i; };
  const calls = num("calls"), minutes = num("minutes"), tokens = num("tokens");
  const f3 = el("div", "form-row");
  f3.append(fieldBox("最多呼叫模型幾次", calls, `可以填${L.calls.min}到${L.calls.max}`), fieldBox("最久幾分鐘", minutes, `可以填${L.minutes.min}到${L.minutes.max}`),
    fieldBox("最多用多少tokens", tokens, `可以填${int(L.tokens.min)}到${int(L.tokens.max)}`));
  const sh = sharedBox(lib, t?.scope === "shared"), er = el("div");
  d.append(f1, fieldBox("說明", desc), el("h4", "pick-h", "成員與順序"), el("p", "small muted", `由上到下輪流做，後面的人看得到前面的稿子。${lo}到${hi}位。`), rows, more,
    f2, f3, el("p", "small muted", "到了任何一個上限就收尾，交出手上已經完成的部分；做到一半也可以隨時按停止。"), sh.row, er);
  const ov = modal({ title: t?.id ? `修改「${t.name}」` : "新增團隊", bodyNode: d, hasInput: true });
  ov.querySelector(".modal").classList.add("wide");
  formButton(ov, "儲存", "primary", async () => {
    try {
      await api("/api/agent/teams/save", { method: "POST", body: { ...(t?.id ? { id: t.id } : {}), name: name.value.trim(), desc: desc.value.trim(), cat: cat.value, members,
        lead: lead.value, reviewer: rev.value, calls: Number(calls.value), minutes: Number(minutes.value), tokens: Number(tokens.value), shared: sh.cb.checked } });
    } catch (ex) { errNote(er, ex.message); return; }
    ov.remove();
    toast("已存好", "ok");
    await reload();
  });
  name.focus();
}

/* ================================================================ 技能頁：裝內建的、自己寫、管理員另外可以匯入 */

async function viewSkills() {
  const main = $("#main"), v = S.view;
  main.textContent = "";
  const wrap = el("div", "wrap");
  main.appendChild(wrap);
  let data;
  const load = async () => { data = await api("/api/agent/skills"); };
  try { await load(); } catch (ex) { if (S.view === v) wrap.appendChild(el("p", "note bad", ex.message)); return; }
  if (S.view !== v) return;
  const write = el("button", "btn primary", "自己寫一個"), imp = el("button", "btn", "從別處匯入");
  headActs(data.manage ? imp : null, write);
  const reload = async () => { try { await load(); } catch (ex) { toast(ex.message, "bad"); return; } drawMine(); drawPacks(); };
  write.onclick = (_e) => writeSkill(data, null, reload);
  imp.onclick = (_e) => importSkill(reload);
  const grid = el("div", "skills-page"), mine = card("可以用的技能"), packs = card("內建技能包");
  const list = el("div", "skill-list"), plist = el("div", "skill-list"), er = el("div");
  mine.append(el("p", "small muted", "技能教Agent用固定的方法做某一類工作。Agent只看到名稱與說明，用得到時才讀全文。"), list);
  const all = el("button", "btn sm primary", "全部安裝"), sh = el("input"), shRow = el("label", "check-row");
  sh.type = "checkbox";
  sh.checked = !!data.manage;
  shRow.append(sh, el("span", null, "裝給所有人用"));
  shRow.hidden = !data.manage;
  const pbar = el("div", "chip-row");
  pbar.append(el("span", "small muted", "不必上網，按一下就裝好；不合用可以刪掉再裝回來。"), el("span", "spacer"), shRow, all);
  packs.append(pbar, er, plist);
  grid.append(mine, packs);
  wrap.appendChild(grid);
  const install = async (b, ids) => {
    errNote(er, "");
    b.disabled = true;
    try { await api("/api/agent/skills/packs", { method: "POST", body: { ids, shared: sh.checked } }); toast(`已安裝${ids.length}個技能`, "ok"); }
    catch (ex) { errNote(er, ex.message); } finally { b.disabled = false; }
    await reload();
  };
  all.onclick = (_e) => install(all, data.packs.filter((p) => !p.installed).map((p) => p.id));
  const drawPacks = () => {
    const left = data.packs.filter((p) => !p.installed).length;
    all.disabled = !left;
    setText(all, left ? `全部安裝（${left}個）` : "都裝好了");
    plist.replaceChildren(...data.packs.map((p) => {
      const row = el("div", "skill-row"), top = el("div", "skill-top"), b = el("button", "btn sm", "安裝");
      b.onclick = (_e) => install(b, [p.id]);
      top.append(el("span", "skill-name", p.name), el("span", "spacer"), p.installed ? el("span", "chip ok", "已安裝") : b);
      row.append(top, el("p", "small skill-desc", p.desc));
      return row;
    }));
  };
  const act = async (s, what) => {
    try { await api(`/api/agent/skills/${s.id}/${what}`, { method: "POST", body: {} }); } catch (ex) { toast(ex.message, "bad"); return; }
    if (what === "update") toast(`已更新：${s.name}`, "ok");
    await reload();
  };
  const drawMine = () => {
    list.replaceChildren(...data.items.map((s) => skillRow(data, s, act, reload)));
    if (!data.items.length) list.appendChild(el("p", "small muted", "還沒有技能。先按右邊的「全部安裝」，或自己寫一個。"));
  };
  drawMine();
  drawPacks();
}

const SKILL_SRC = { builtin: "內建技能包", written: "自己寫的" };
function skillRow(data, s, act, reload) {
  const own = s.mine || data.manage, kind = s.source?.kind, row = el("div", "skill-row" + (s.enabled ? "" : " off")), top = el("div", "skill-top"), links = el("span", "skill-links");
  if (own) {
    const cb = el("input");
    cb.type = "checkbox";
    cb.checked = !!s.enabled;
    cb.setAttribute("aria-label", `啟用${s.name}`);
    cb.title = s.enabled ? "啟用中：Agent看得到這個技能" : "停用中：Agent看不到";
    cb.onchange = (e) => act(s, e.target.checked ? "enable" : "disable");
    top.appendChild(cb);
  }
  const link = (label, fn, cls) => { const b = el("button", "link-btn" + (cls ? " " + cls : ""), label); b.onclick = (_e) => fn(); links.appendChild(b); return b; };
  top.append(libText("span", "skill-name", s.name, kind), el("span", "chip " + (s.mine ? "ok" : "info"), s.mine ? "自己的" : "共用"));
  if (!s.enabled) top.appendChild(el("span", "chip idle", "停用"));
  top.append(el("span", "spacer"), links);
  link("看內容", () => viewSkill(s));
  if (own && ["builtin", "written"].includes(kind)) link("修改", () => writeSkill(data, s, reload));
  if (data.manage && ["github", "folder"].includes(kind)) link("更新", () => act(s, "update")).title = "從原來的來源重新抓一次";
  if (own) link("刪除", () => confirmSkillDelete(s, () => act(s, "delete")), "danger-t");
  const src = el("p", "small muted", SKILL_SRC[kind] || (kind === "github" ? s.source.url : kind === "folder" ? `資料夾：${s.source.path}` : `上傳的zip：${s.source?.name || ""}`));
  row.append(top, libText("p", "small skill-desc", s.description || "（沒有說明）", kind), src);
  return row;
}

async function writeSkill(data, s, reload) {
  let text = "";
  if (s) {
    try { text = (await api(`/api/agent/skills/${s.id}`)).content || ""; } catch (ex) { toast(ex.message, "bad"); return; }
    text = text.replace(/^---\n[\s\S]*?\n---\n*/, "");        // 名稱與說明在上面兩格改
  }
  const d = el("div"), name = textInput(s?.name || "", "例：報價單格式"), desc = textInput(s?.description || "", "什麼時候要用，例：寫報價單、比價表的時候");
  const ta = el("textarea", "role-edit");
  ta.rows = 14;
  ta.value = text;
  ta.placeholder = "一步一步寫清楚做法、格式與要避開的事。例：\n1. 先列品項、數量、單價，再算小計\n2. 含稅與未稅分開寫\n3. 有效期限寫到日期";
  const sh = el("input"), row = el("label", "check-row"), er = el("div");
  sh.type = "checkbox";
  sh.checked = s ? !s.mine : false;
  row.append(sh, el("span", null, "所有人都能用（共用的只有管理員能改）"));
  row.hidden = !data.manage;
  d.append(fieldBox("名稱", name), fieldBox("什麼時候用", desc, "Agent靠這句話決定要不要用，寫得越具體越準"), fieldBox("做法", ta), row, er,
    el("p", "small muted", "內容存在主控台這台，管理這台的人看得到；不要把密碼或金鑰寫進來。"));
  const ov = modal({ title: s ? `修改技能${s.name}` : "自己寫一個技能", bodyNode: d, hasInput: true });
  ov.querySelector(".modal").classList.add("wide");
  formButton(ov, "儲存", "primary", async () => {
    try {
      await api("/api/agent/skills/write", { method: "POST", body: { ...(s ? { id: s.id } : {}), name: name.value.trim(), description: desc.value.trim(), content: ta.value.trim(), shared: sh.checked } });
    } catch (ex) { errNote(er, ex.message); return; }
    ov.remove();
    toast("已存好，下一件任務就用得到", "ok");
    await reload();
  });
  name.focus();
}

function importSkill(reload) {
  const d = el("div"), er = el("div"), box = el("div", "skill-import");
  d.append(el("p", "note warn", "只匯入信任的來源：技能裡的說明會交給模型照做；裡面的腳本要執行時，一樣每條指令都要人按允許。"), box, er);
  const ov = modal({ title: "從別處匯入技能", bodyNode: d, hasInput: true });
  ov.querySelector(".modal").classList.add("wide");
  const run = async (b, body) => {
    errNote(er, "");
    b.disabled = true;
    const old = b.textContent;
    setText(b, "匯入中…");
    try {
      const r = await api("/api/agent/skills/import", { method: "POST", body });
      ov.remove();
      toast(`已匯入：${(r.items || []).map((x) => x.name).join("、")}`, "ok");
      await reload();
    } catch (ex) { errNote(er, ex.message); } finally { b.disabled = false; setText(b, old); }
  };
  const line = (label, input, btn, hint) => { const r = el("div", "skill-import-row"); r.append(input, btn); box.appendChild(fieldBox(label, r, hint)); };
  const url = textInput("", "https://github.com/…"), gh = el("button", "btn sm primary", "從GitHub匯入");
  line("GitHub網址", url, gh, "整個repo，或其中一個含SKILL.md的資料夾");
  gh.onclick = (_e) => { if (url.value.trim()) run(gh, { kind: "github", url: url.value.trim() }); };
  imeGuard(url, () => gh.click());
  const file = el("input"), zb = el("button", "btn sm", "上傳zip");
  file.type = "file";
  file.accept = ".zip,application/zip";
  line("zip檔", file, zb, "裡面要有含SKILL.md的資料夾；最大4 MB");
  zb.onclick = async (_e) => {
    const f = file.files?.[0];
    if (!f) { errNote(er, "先選一個zip檔"); return; }
    if (f.size > 4 * 1048576) { errNote(er, "zip最大4 MB"); return; }
    run(zb, { kind: "zip", name: f.name, b64: await readB64(f) });
  };
  const dir = textInput("", "例：/home/xcloud/skills"), db = el("button", "btn sm", "從資料夾匯入");
  line("主控台這台上的資料夾", dir, db, "寫完整路徑；隱藏檔、符號連結不會帶進來，xConsole自己的設定資料夾不能匯入");
  db.onclick = (_e) => { if (dir.value.trim()) run(db, { kind: "folder", path: dir.value.trim() }); };
  imeGuard(dir, () => db.click());
}

function confirmSkillDelete(s, onYes) {
  modal({ title: `刪除技能${s.name}`, danger: true, confirmText: "刪除", hasInput: false,
    bodyNode: el("p", "small", "技能的檔案會從主控台刪掉，Agent就不能再用；要再用得重新安裝或匯入。"), onConfirm: onYes });
}

// 唯讀的內容視窗：點背景可以關
function viewSkill(s) {
  api(`/api/agent/skills/${s.id}`).then(showSkill, (ex) => toast(ex.message, "bad"));
}

function showSkill(r) {
  const d = el("div");
  const pre = el("pre", "mono small skill-doc");
  pre.dataset.i18nSkip = "";
  pre.textContent = r.content + (r.truncated ? "\n……（後面省略）" : "");
  d.appendChild(pre);
  if (r.file_list?.length) {
    d.appendChild(el("h4", "pick-h", "技能裡的其他檔案"));
    const files = el("pre", "mono small skill-files");
    files.textContent = r.file_list.join("\n");
    d.appendChild(files);
  }
  readModal(`技能：${r.name}`, d).querySelector(".modal").classList.add("wide");
}

/* ================================================================ 任務旁邊的東西：背景指令、瀏覽器核准、匯出 */

const BG_STATE = { running: ["執行中", "info"], exited: ["已結束", "idle"], stopped: ["已停止", "idle"], timeout: ["太久，已停掉", "warn"] };
// 背景指令清單：只在有變的時候重畫
function bgBox() {
  const head = el("h4", "pick-h", "背景指令"), box = el("div");
  let key = "";
  const paint = (t) => {
    const list = t?.bg || [], k = JSON.stringify([t?.id, list]);
    head.hidden = box.hidden = !list.length;
    if (k === key) return;
    key = k;
    box.replaceChildren(...list.map((b) => {
      const row = el("div", "bg-row"), [label, tone] = BG_STATE[b.state] || BG_STATE.stopped;
      const cmd = el("span", "mono small", b.command), out = el("button", "link-btn", "看輸出");
      cmd.dataset.i18nSkip = "";
      cmd.title = b.command;
      out.onclick = (_e) => showBg(t, b);
      row.append(el("span", "chip " + (b.state === "exited" && b.code ? "bad" : tone), b.state === "exited" && b.code ? `失敗（結束碼${b.code}）` : label), cmd, out);
      return row;
    }));
  };
  return { head, box, paint };
}
function showBg(t, b) {
  const d = el("div"), pre = el("pre", "mono code-pre bg-out"), note = el("p", "small muted");
  pre.dataset.i18nSkip = "";
  d.append(el("p", "mono small", b.command), pre, note);
  const ov = readModal("背景指令的輸出", d);
  const stop = el("button", "btn danger", "停止這條指令");
  ov.querySelector(".actions").appendChild(stop);
  const load = async (act) => {
    let r;
    try { r = await api(`/api/agent/tasks/${t.id}/bg`, { method: "POST", body: { bg: b.id, act } }); } catch (ex) { setText(note, ex.message); stop.hidden = true; return; }
    const end = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 40;
    setText(pre, r.output || "（還沒有輸出）");
    if (end) pre.scrollTop = pre.scrollHeight;
    stop.hidden = r.state !== "running";
    setText(note, r.state === "running" ? `已經執行${durText(r.sec || 0)}，輸出每2秒更新` : `${(BG_STATE[r.state] || BG_STATE.stopped)[0]}・共執行${durText(r.sec || 0)}`);
    if (r.state === "running" && act === "show") setTimeout(() => { if (ov.isConnected) load("show"); }, 2000);
  };
  stop.onclick = (_e) => load("stop");
  load("show");
}

// 瀏覽器要送出資料、下載檔案或開這台的服務：看得到送去哪、送什麼，才決定；每次都問
const BROWSER_ASK = {
  submit: ["Agent想在網頁上送出資料", "確認網址與內容都對，再按允許。送出之後不一定收得回來。"],
  download: ["Agent想下載一個檔案", "會存進工作資料夾的downloads；不認識的來源不要允許。"],
  local: ["Agent想打開這台上的服務", "這是這台電腦自己的網頁（例如它剛做好的網站），不是外面的網站。"],
};
function browserAskBody(p) {
  const d = el("div"), a = p.ask || {}, dl = el("dl", "ask-list");
  const add = (k, v) => { if (!v) return; const dd = el("dd", null, String(v)); dd.dataset.i18nSkip = ""; dl.append(el("dt", null, k), dd); };
  d.appendChild(el("p", "small", BROWSER_ASK[p.need]?.[1] || ""));
  add("送到哪裡", a.to);
  add("目前的網頁", a.page);
  add("網址", a.url);
  add("按的是", a.label);
  (a.fields || []).forEach(([k, v]) => add(k || "（沒有名稱的欄位）", v || "（空白）"));
  add("其他內容", a.body);
  d.append(dl, el("p", "small muted", "密碼欄位Agent不會填；需要登入的網站請自己操作。"));
  return d;
}

async function exportText(url, name) {
  try { download(`${name.replace(/[\\/:*?"<>|\s]+/g, "-").slice(0, 60)}.md`, (await api(url)).text, "text/markdown;charset=utf-8"); toast("已匯出，存在瀏覽器的下載資料夾", "ok"); }
  catch (ex) { toast(ex.message, "bad"); }
}
