/* Agent頁的權限模式、技能（SKILL.md）、專案記憶（AGENTS.md）與斜線指令。
   viewAgent()（pages.js）呼叫agentKit()拿到這幾塊，各自放進頂列、側欄與輸入框；送出前先問kit.slash()。
   權限只有兩種：工作資料夾外一律拒絕是底線，「資料夾外也能動、指令不問」那一級不做。 */

const AGENT_MODES = [["workspace", "權限：工作資料夾"], ["read", "權限：僅限查看"]];
const AGENT_MODE_NOTE = {
  workspace: "工作資料夾：只能讀寫這個資料夾裡的檔案，每條指令先問你",
  read: "僅限查看：只能列檔、讀檔、搜尋，不會建檔、改檔，也不執行指令",
};
const SLASH_CMDS = [
  ["/init", "整理專案與以前交代過的需求，寫成AGENTS.md（專案記憶）"],
  ["/continue", "接著這個資料夾上一件任務沒做完的步驟做"],
  ["/memory", "看與編輯這個資料夾的AGENTS.md"],
];
const MEM_TEMPLATE = "# AGENTS.md\n\n## 專案概況\n\n## 執行與測試\n\n## 專案約定\n\n## 需求\n";
Object.assign(TOOL_ZH, { search_files: "搜尋檔案", web_fetch: "讀網頁", web_search: "聯網搜尋", use_skill: "使用技能", read_skill_file: "讀技能檔案" });

// ctx：folder()＝目前的工作資料夾、live()＝任務在跑、run(文字)＝填進輸入框送出、input＝輸入框
function agentKit(n, ctx) {
  const kit = { skills: [], mem: null, memFolder: null, memKey: "" };

  kit.modeSel = selectInput(AGENT_MODES, S.agentMode || "workspace");
  const modeTip = () => { kit.modeSel.title = AGENT_MODE_NOTE[kit.modeSel.value] || ""; };
  modeTip();
  kit.modeSel.onchange = (e) => { S.agentMode = e.target.value; modeTip(); ctx.onMode?.(); };
  // 選了一件任務：權限顯示那件任務的（追問時可以換）
  kit.showMode = (m) => {
    if (!m || kit.modeSel.value === m) return;
    kit.modeSel.value = m;
    S.agentMode = m;
    modeTip();
  };

  kit.skillsBtn = el("button", "btn sm", "技能");
  kit.skillsBtn.title = "Agent可以用的技能（SKILL.md）：教它用固定的方法做某一類工作";
  kit.loadSkills = async () => {
    try {
      const r = await api("/api/agent/skills");
      kit.skills = r.items || [];
    } catch (_) { kit.skills = []; }
    const on = kit.skills.filter((s) => s.enabled).length;
    const t = on ? `技能（${on}）` : "技能";
    if (kit.skillsBtn.textContent !== t) kit.skillsBtn.textContent = t;
  };
  kit.skillsBtn.onclick = (_e) => goPage("skills");

  /* ---- 專案記憶：側欄一塊，資料夾換了或任務做完才重抓；內容沒變不重畫 */
  kit.memHead = el("h4", "pick-h", "專案記憶");
  kit.memHead.title = "工作資料夾裡的AGENTS.md：需求與約定，Agent每次開工都會先讀；做到哪裡記在任務的計畫，不寫在這裡";
  kit.memBox = el("div", "agent-mem");
  const memUrl = (save) => (save ? `/api/node/${n.id}/agent/memory/save` : `/api/node/${n.id}/agent/memory`);
  kit.setMem = (folder, m) => {
    kit.mem = m;
    kit.memFolder = folder;
    const key = JSON.stringify([folder, m && [m.exists, m.name, m.done, m.open, m.todo], ctx.live()]);
    if (key === kit.memKey) return;
    kit.memKey = key;
    drawMem();
  };
  kit.loadMem = async (force) => {
    const folder = ctx.folder();
    if (!folder) { kit.setMem("", null); return; }
    if (!force && folder === kit.memFolder) { kit.setMem(folder, kit.mem); return; }
    kit.memFolder = folder;
    let m = null;
    try { m = await api(memUrl(false), { method: "POST", body: { folder } }); } catch (_) { m = null; }
    if (ctx.folder() === folder) kit.setMem(folder, m);
  };
  const drawMem = () => {
    const box = kit.memBox;
    box.textContent = "";
    const m = kit.mem;
    if (!kit.memFolder) { box.appendChild(el("p", "small muted", "選了工作資料夾之後，這裡會顯示它的AGENTS.md")); return; }
    if (!m) { box.appendChild(el("p", "small muted", "讀不到這個資料夾的專案記憶")); return; }
    const busy = ctx.live();
    const acts = el("div", "agent-mem-acts");
    const btn = (label, cls, fn, tip) => { const b = el("button", "btn sm" + (cls ? " " + cls : ""), label); if (tip) b.title = tip; b.onclick = fn; acts.appendChild(b); return b; };
    if (!m.exists) {
      box.appendChild(el("p", "small muted", "還沒有AGENTS.md。輸入/init，Agent會整理專案與以前交代過的需求，寫成AGENTS.md；之後開新任務都會自動帶給它。"));
      btn("/init產生", "primary", () => ctx.run("/init"), "讓Agent整理專案，寫出AGENTS.md").disabled = busy;
      btn("自己寫", "", () => kit.editMem());
    } else {
      const head = el("p", "small");
      head.append(el("span", "mono", m.name), document.createTextNode(`・已完成${m.done}・待完成${m.open}`));
      box.appendChild(head);
      if (m.todo?.length) {
        const ol = el("ul", "agent-mem-todo");
        m.todo.forEach((x) => ol.appendChild(el("li", "small", x)));
        if (m.open > m.todo.length) ol.appendChild(el("li", "small muted", `還有${m.open - m.todo.length}項`));
        box.appendChild(ol);
      }
      if (m.open) btn("接著做未完成的", "primary", () => ctx.run("/continue"), "照需求清單接著做還沒完成的").disabled = busy;
      btn("編輯", "", () => kit.editMem(), "在網頁上直接改AGENTS.md");
      btn("/init更新", "", () => ctx.run("/init"), "重新整理專案，更新AGENTS.md").disabled = busy;
    }
    box.appendChild(acts);
  };
  kit.editMem = async () => {
    const folder = ctx.folder();
    if (!folder) { toast("先選一個工作資料夾", "bad"); return; }
    let m;
    try { m = await api(memUrl(false), { method: "POST", body: { folder } }); } catch (ex) { toast(ex.message, "bad"); return; }
    const d = el("div");
    d.appendChild(el("p", "small muted", `工作資料夾「${folder}」的${m.name}：Agent每次開工都會先讀它。寫長期有用的事：需求、約定、怎麼執行。做到哪裡不用寫，任務的計畫會記。`));
    if (ctx.live()) d.appendChild(el("p", "note warn", "Agent正在做事，它也可能改這個檔；現在存檔會蓋掉它剛寫的內容。"));
    const ta = el("textarea", "mono agent-mem-edit");
    ta.rows = 18;
    ta.value = m.exists ? m.content : MEM_TEMPLATE;
    d.appendChild(ta);
    const er = el("div");
    d.appendChild(er);
    const ov = modal({ title: m.exists ? `編輯${m.name}` : "建立AGENTS.md", bodyNode: d, hasInput: true });
    ov.querySelector(".modal").classList.add("wide");
    formButton(ov, "儲存", "primary", async () => {
      let r;
      try { r = await api(memUrl(true), { method: "POST", body: { folder, content: ta.value } }); } catch (ex) { errNote(er, ex.message); return; }
      ov.remove();
      toast(`已存到${r.name}`, "ok");
      kit.setMem(folder, r);
    });
    ta.focus();
  };

  /* ---- 斜線指令：回 null＝一般交代、"handled"＝這裡做完了、{slash, prompt}＝交給Agent */
  kit.slash = (text) => {
    if (!text.startsWith("/")) return null;
    const word = text.split(/\s+/)[0].toLowerCase();
    const rest = text.slice(word.length).trim();
    if (word === "/memory") { kit.editMem(); return "handled"; }
    if (word === "/init") {
      if (kit.modeSel.value === "read") { toast("「僅限查看」不能寫檔：/init要寫AGENTS.md，請先把權限換成「工作資料夾」", "bad"); return "handled"; }
      return { slash: "init", prompt: rest };
    }
    if (word === "/continue") return { slash: "continue", prompt: rest };
    return null;
  };
  // 打「/」時在輸入框上方列出指令；點一下或按Tab補上
  kit.slashMenu = el("div", "agent-slash");
  kit.slashMenu.hidden = true;
  const matches = () => {
    const v = ctx.input.value;
    if (!v.startsWith("/") || /\s/.test(v) || v.length > 12) return [];
    return SLASH_CMDS.filter(([c]) => c.startsWith(v.toLowerCase()));
  };
  const pick = (c) => { ctx.input.value = c + " "; kit.slashMenu.hidden = true; ctx.input.focus(); };
  kit.drawSlash = () => {
    const list = matches();
    kit.slashMenu.textContent = "";
    kit.slashMenu.hidden = !list.length;
    list.forEach(([c, desc]) => {
      const b = el("button", "agent-slash-item");
      b.type = "button";
      b.append(el("span", "mono", c), el("span", "small muted", desc));
      b.onclick = () => pick(c);
      kit.slashMenu.appendChild(b);
    });
  };
  ctx.input.addEventListener("input", kit.drawSlash);
  ctx.input.addEventListener("keydown", (e) => {
    if (e.key !== "Tab" || e.shiftKey || kit.slashMenu.hidden) return;
    const list = matches();
    if (!list.length) return;
    e.preventDefault();
    pick(list[0][0]);
  });
  kit.hideSlash = () => { kit.slashMenu.hidden = true; };
  return kit;
}
