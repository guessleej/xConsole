/* 手機頁：看工作與對話、交辦、核准、看檔案、看電腦畫面。
   每一則都用配對時交換的金鑰加密後才送，中間的設備只看得到密文；金鑰放在瀏覽器裡，設成匯不出來。
   做得到哪些事由主控台的白名單決定（console/remote.py），這一頁只負責顯示。 */

const $ = (s) => document.querySelector(s);
function el(tag, cls, text) {
  const n = document.createElement(tag);
  if (cls) n.className = cls;
  if (text !== undefined && text !== null) n.textContent = text;
  return n;
}
// 原文記在節點上：英日韓介面的字會被翻譯程式換掉，拿畫面上的字比對會以為每次都有變
function setText(n, v) { if (n._t !== v) { n._t = v; n.textContent = v; } }
function toast(msg, kind) {
  const t = el("div", "toast" + (kind ? " " + kind : ""), msg);
  $("#toasts").appendChild(t);
  setTimeout(() => t.remove(), kind === "bad" ? 9000 : 3500);
}
function btn(label, cls, fn) {
  const b = el("button", "btn " + (cls || ""), label);
  b.type = "button";
  b.onclick = async (_e) => {
    b.disabled = true;
    try { await fn(b); } catch (ex) { toast(ex.message, "bad"); } finally { b.disabled = false; }
  };
  return b;
}
const ICONS = {
  tasks: '<rect x="4" y="8" width="16" height="12" rx="3"/><path d="M12 8V4M9 13h.01M15 13h.01M9 17h6"/>',
  chats: '<path d="M21 12a8 8 0 0 1-8 8H4l2-3a8 8 0 1 1 15-5Z"/>',
  screen: '<rect x="2" y="4" width="20" height="13" rx="2"/><path d="M8 21h8M12 17v4"/>',
  set: '<path d="M4 7h9M17 7h3M4 17h3M11 17h9"/><circle cx="15" cy="7" r="2"/><circle cx="9" cy="17" r="2"/>',
  back: '<path d="M15 5l-7 7 7 7"/>',
};
function icon(name) {
  const s = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  s.setAttribute("viewBox", "0 0 24 24");
  s.setAttribute("aria-hidden", "true");
  s.innerHTML = ICONS[name];
  return s;
}
function copyText(text) {
  const old = () => {
    const t = el("textarea");
    t.value = text;
    t.className = "ph-hide";
    document.body.appendChild(t);
    t.select();
    const ok = document.execCommand("copy");
    t.remove();
    toast(ok ? "已複製" : "複製失敗，請長按選取", ok ? "ok" : "bad");
  };
  if (navigator.clipboard?.writeText) navigator.clipboard.writeText(text).then(() => toast("已複製", "ok"), old);
  else old();
}
const lsGet = (k) => { try { return localStorage.getItem(k) || ""; } catch (_) { return ""; } };
const lsSet = (k, v) => { try { localStorage.setItem(k, v); } catch (_) { /* 私密瀏覽存不了，這次照用 */ } };
const when = (ts) => new Date(ts * 1000).toLocaleString(uiLocale(), { month: "numeric", day: "numeric", hour: "2-digit", minute: "2-digit", hour12: false });
const size = (n) => (n < 1048576 ? `${Math.max(1, Math.round(n / 1024))} KB` : `${(n / 1048576).toFixed(1)} MB`);

// 只動有變的列：留下來的節點不重建，打到一半的字與捲動位置都不會跑掉
function keyed(box, items, key, make) {
  const have = box._k || (box._k = new Map()), seen = new Set();
  items.forEach((it, i) => {
    const k = key(it);
    seen.add(k);
    if (!have.has(k)) have.set(k, make(it));
    const row = have.get(k);
    row._set?.(it);
    if (box.children[i] !== row) box.insertBefore(row, box.children[i] || null);
  });
  have.forEach((row, k) => { if (!seen.has(k)) { row.remove(); have.delete(k); } });
}

/* ---------------------------------------------------------------- 金鑰存放 */

function store(mode, fn) {
  return new Promise((ok, no) => {
    const q = indexedDB.open("xconsole-phone", 1);
    q.onupgradeneeded = () => q.result.createObjectStore("kv");
    q.onerror = () => no(new Error("這個瀏覽器不讓網頁存資料（例如私密瀏覽），沒辦法記住這支手機"));
    q.onsuccess = () => {
      const t = q.result.transaction("kv", mode);
      const r = fn(t.objectStore("kv"));
      t.oncomplete = () => { q.result.close(); ok(r?.result); };
      t.onerror = t.onabort = () => { q.result.close(); no(new Error("存不進這支手機的瀏覽器")); };
    };
  });
}

/* ---------------------------------------------------------------- 加密連線
   協定見docs/THREAT_MODEL.md的「手機」一節：ECDH P-256交換、HKDF-SHA256導出、AES-256-GCM加密，序號放進每一格 */

const C = globalThis.crypto?.subtle;
const utf = (s) => new TextEncoder().encode(s);
const join = (...a) => { const out = new Uint8Array(a.reduce((n, x) => n + x.length, 0)); let i = 0; a.forEach((x) => { out.set(x, i); i += x.length; }); return out; };
const b64 = (u) => { let s = ""; for (let i = 0; i < u.length; i += 32768) s += String.fromCharCode(...u.subarray(i, i + 32768)); return btoa(s).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, ""); };
const unb64 = (s) => Uint8Array.from(atob(s.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));
const hex = (u) => [...u].map((x) => x.toString(16).padStart(2, "0")).join("");
const rid = () => hex(crypto.getRandomValues(new Uint8Array(16)));
const sha = async (u) => new Uint8Array(await C.digest("SHA-256", u));
const u64 = (n) => { const b = new Uint8Array(8); new DataView(b.buffer).setBigUint64(0, BigInt(n)); return b; };
const newKey = () => C.generateKey({ name: "ECDH", namedCurve: "P-256" }, false, ["deriveBits"]);
const pubOf = async (k) => new Uint8Array(await C.exportKey("raw", k.publicKey));
const asPub = (u) => C.importKey("raw", u, { name: "ECDH", namedCurve: "P-256" }, false, []);
const dh = async (priv, pub) => new Uint8Array(await C.deriveBits({ name: "ECDH", public: await asPub(pub) }, priv, 256));
async function hkdf(ikm, salt, info, len) {
  const k = await C.importKey("raw", ikm, "HKDF", false, ["deriveBits"]);
  return new Uint8Array(await C.deriveBits({ name: "HKDF", hash: "SHA-256", salt, info }, k, len * 8));
}
const aesKey = (raw) => C.importKey("raw", raw, "AES-GCM", false, ["encrypt", "decrypt"]);
const seal = async (k, iv, aad, obj) => b64(new Uint8Array(await C.encrypt({ name: "AES-GCM", iv, additionalData: utf(aad) }, k, utf(JSON.stringify(obj)))));
const unseal = async (k, iv, aad, box) => JSON.parse(new TextDecoder().decode(await C.decrypt({ name: "AES-GCM", iv, additionalData: utf(aad) }, k, unb64(box))));

class Lost extends Error { }                 // 斷線類的錯：可以等一下再試
const NET = { dev: null, s: null, opening: null, boot: "", down: "" };
const STALL_MS = 45000;                      // 主控台最久20秒就會回一次，超過這麼久沒動靜就當作斷線

async function link(step, body, onLine) {
  const ctl = new AbortController();
  let timer;
  const feed = () => { clearTimeout(timer); timer = setTimeout(() => ctl.abort(), STALL_MS); };
  feed();
  try {
    const res = await fetch("/api/phone/link/" + step, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
      signal: ctl.signal, credentials: "omit", cache: "no-store" });
    if (!res.ok || !onLine) {
      let d;
      try { d = await res.json(); } catch (_) { throw new Lost("主控台沒有回應"); }
      if (res.ok) return d;
      if (res.status >= 500 || d.off) throw Object.assign(new Lost(d.error), { off: d.off });
      throw Object.assign(new Error(d.error), d, { status: res.status });
    }
    const rd = res.body.getReader(), dec = new TextDecoder();
    for (let buf = ""; ;) {
      const { done, value } = await rd.read();
      if (done) return null;
      feed();
      buf += dec.decode(value, { stream: true });
      for (let i; (i = buf.indexOf("\n")) >= 0; buf = buf.slice(i + 1)) await onLine(JSON.parse(buf.slice(0, i)));
    }
  } catch (ex) {
    if (ex instanceof TypeError || ex.name === "AbortError") throw new Lost("連不到主控台");
    throw ex;
  } finally { clearTimeout(timer); }
}

function session() {
  if (NET.s) return NET.s;
  NET.opening ||= (async () => {
    const d = NET.dev, k = await newKey(), eph = await pubOf(k);
    const r = await link("open", { device: d.device, eph: b64(eph) });
    const se = unb64(r.eph);
    const ikm = join(await dh(k.privateKey, se), await dh(k.privateKey, d.srv), await dh(d.priv, se));
    const km = await hkdf(ikm, await sha(join(utf(d.device), d.pub, d.srv, eph, se)), utf("xconsole-phone-session"), 64);
    NET.s = { sid: r.sid, n: 0, c: -1, up: await aesKey(km.slice(0, 32)), down: await aesKey(km.slice(32)) };
    return NET.s;
  })().finally(() => { NET.opening = null; });
  return NET.opening;
}

// 問一次。回最後一格；中間的交給onPart。少了結束標記就是斷線，不把半截當成完整的答案
async function call(op, args, onPart) {
  for (let again = false; ; again = true) {
    let s, i = 0, last = null, end = false;
    try {
      s = await session();
      const n = ++s.n;
      const box = await seal(s.up, join(utf("c2s\0"), u64(n)), `c2s|${s.sid}|${n}`, { op, ...args });
      await link("msg", { sid: s.sid, n, box }, async (f) => {
        if (f.i !== i++ || end) throw new Lost("收到的內容順序不對");
        const d = await unseal(s.down, join(utf("s2c\0"), u64(f.c)), `s2c|${s.sid}|${n}|${f.i}|${f.e}`, f.b);
        if (d.err) throw Object.assign(new Error(d.err), { status: d.code });
        end = f.e === 1;
        if (end && last && !Object.keys(d).length) return;       // 逐段送的最後一格是空的，只代表結束
        last = d;
        onPart?.(d);
      });
    } catch (ex) {
      if (ex.again && !again) { if (NET.s === s) NET.s = null; continue; }        // 主控台重開或放太久：重新交換一次
      if (ex.gone) forget(ex.message);
      throw ex;
    }
    if (!end) throw new Lost("連線中斷");
    return last;
  }
}

let wake = [];
const nap = (ms) => new Promise((ok) => { const t = setTimeout(ok, ms); wake.push(() => { clearTimeout(t); ok(); }); });
const rouse = (_e) => { if (!document.hidden) { const w = wake; wake = []; w.forEach((f) => f()); } };
["online", "pageshow"].forEach((e) => addEventListener(e, rouse));
document.addEventListener("visibilitychange", rouse);

// 斷線就等接回來再送同一則。帶rid的主控台只會做一次；主控台重開過就不知道做了沒，交給人決定
async function ask(op, args = {}, { alive = () => true, onPart } = {}) {
  for (let wait = 1000, lost = false; ; wait = Math.min(wait * 2, 15000)) {
    try {
      if (lost && args.rid) {
        const h = await call("home");
        if (h.boot !== NET.boot) { NET.boot = h.boot; throw new Error("主控台剛剛重新啟動過，不確定這一則有沒有送到。請先看一下清單，沒有的話再送一次"); }
      }
      const out = await call(op, args, onPart);
      if (typeof i18nData === "function") i18nData(out);      // 對話標題、檔名這些資料不翻
      offline("");
      if (out?.boot) NET.boot = out.boot;
      return out;
    } catch (ex) {
      if (!(ex instanceof Lost) || !alive() || !NET.dev) throw ex;
      lost = true;
      offline(ex.off ? ex.message : "連不到主控台，正在重新連線", !ex.off);
      await nap(wait);
      if (!alive()) throw ex;
    }
  }
}

function whyList() {
  const u = el("ul");
  ["手機要跟主控台在同一個Wi-Fi，或先連上公司、學校的VPN。有些訪客Wi-Fi會隔開彼此的裝置，請換一個。",
    "主控台那台電腦要開著、沒有睡眠，xConsole也要在執行。",
    "那台電腦的防火牆要允許xConsole的連線。請管理者確認。",
    "主控台用的是暫用憑證時，瀏覽器隔一陣子會再擋一次。用瀏覽器打開這個網址，照畫面按「繼續前往」，再回來這裡。"].forEach((t) => u.appendChild(el("li", null, t)));
  return u;
}
function offline(why, help) {
  if (NET.down === why) return;
  NET.down = why;
  const box = $("#offline");
  box.hidden = !why;
  if (!why) { box.textContent = ""; return; }
  if (!help) { box.replaceChildren(el("p", null, why)); return; }
  const d = el("details");
  d.append(el("summary", null, `${why}。一直連不上時看這裡`), whyList());
  box.replaceChildren(d);
}

/* ---------------------------------------------------------------- 配對 */

const DONE_IV = (name) => join(utf(name), new Uint8Array(12 - name.length));
const fragOf = (s) => (String(s).trim().match(/(?:^|#)([\w-]{43})$/) || [])[1] || "";
const standalone = () => matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
const iPhone = /iPhone|iPad/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);

function forget(msg) {
  NET.dev = NET.s = null;
  store("readwrite", (s) => s.delete("dev")).catch(() => {});
  offline("");
  viewStart(msg);
}

function frame(title, { back, tab, acts = [] } = {}) {
  setText($("#title"), title);
  $("#back").hidden = !back;
  $("#back").onclick = (_e) => { location.hash = back; };
  $("#acts").replaceChildren(...acts);
  $("#tabs").hidden = !NET.dev || !!back;
  document.querySelectorAll("#tabs button").forEach((b) => { if (b.dataset.tab === tab) b.setAttribute("aria-current", "page"); else b.removeAttribute("aria-current"); });
  $("#foot").hidden = true;
  $("#foot").textContent = "";
  const m = $("#main");
  m.textContent = "";
  m.scrollTop = 0;
  const mine = (VIEW = {});
  return [m, () => VIEW === mine];
}
let VIEW = null;
const card = (...kids) => { const c = el("section", "card"); c.append(...kids); return c; };
const field = (label, input) => { const l = el("label", null, label); l.appendChild(input); return l; };

// 還沒配對：說明怎麼開始；從主畫面圖示打開的iPhone看不到Safari裡的配對，要貼上連結
function viewStart(msg) {
  const [m] = frame("連到電腦");
  if (msg) m.appendChild(el("p", "note warn", msg));
  const how = el("ol");
  ["在電腦上打開xConsole，到「Agent › 手機與Telegram」。", "按「連一支手機」，畫面會出現QR碼。", "用這支手機的相機掃它，打開跳出來的網址。"].forEach((t) => how.appendChild(el("li", null, t)));
  m.appendChild(card(el("h2", null, "掃電腦上的QR碼"), how));
  const inp = el("input");
  inp.type = "text";
  inp.autocomplete = "off";
  inp.placeholder = "https://…/phone.html#…";
  m.appendChild(card(field("已經複製了配對連結？貼在這裡", inp), btn("用這個連結配對", "wide", () => {
    const f = fragOf(inp.value);
    if (!f) throw new Error("這不是配對連結。請到電腦上重新產生QR碼，再掃一次");
    viewPair(f);
  })));
}

function viewPair(frag, here) {
  const [m, on] = frame("配對這支手機");
  if (!C || !globalThis.indexedDB) { m.appendChild(card(el("p", null, "這個瀏覽器沒辦法加密，不能配對。請更新手機系統，或改用Safari、Chrome打開，網址要是https開頭。"))); return; }
  if (iPhone && !standalone() && !here) {
    const li = el("ol");
    ["按下面的「複製配對連結」。", "按Safari的分享鈕，選「加入主畫面」。", "從主畫面打開剛加的圖示，貼上連結。"].forEach((t) => li.appendChild(el("li", null, t)));
    m.append(card(el("h2", null, "直接在Safari用"), el("p", null, "最快。之後從Safari打開同一個網址就能用。"), btn("就在這裡用", "primary wide", () => viewPair(frag, true))),
      card(el("h2", null, "像App一樣放在主畫面"), el("p", null, "iPhone的主畫面圖示跟Safari是分開的，要在圖示裡面配對。"), li, btn("複製配對連結", "wide", () => copyText(`${location.origin}/phone.html#${frag}`))));
    return;
  }
  const name = el("input");
  name.type = "text";
  name.maxLength = 30;
  name.value = iPhone ? "iPhone" : /Android/.test(navigator.userAgent) ? "Android手機" : "我的手機";
  if (NET.dev) m.appendChild(el("p", "note warn", "這支手機已經連過一台主控台。重新配對之後，會改用新的這一台。"));
  m.appendChild(card(field("這支手機叫什麼", name), el("p", "small muted", "電腦上的清單會用這個名字，之後可以改。"),
    btn("開始配對", "primary wide", async () => {
      const raw = unb64(frag), secret = raw.slice(0, 16);
      const pid = hex(await sha(join(utf("xconsole-phone-pid"), secret))).slice(0, 32);
      const srv = unb64((await link("hello", { pid })).pub);
      if (hex((await sha(srv)).slice(0, 16)) !== hex(raw.slice(16))) throw new Error("這台主控台的身分跟QR碼對不上，為了安全先停下來。請確認網址，到電腦上重新產生QR碼");
      const k = await newKey(), pub = await pubOf(k);
      const km = await hkdf(await dh(k.privateKey, srv), secret, join(utf("xconsole-phone-pair"), srv, pub), 36);
      const key = await aesKey(km.slice(0, 32));
      const code = String(new DataView(km.buffer).getUint32(32) % 1000000).padStart(6, "0");
      await link("pair", { pid, pub: b64(pub), box: await seal(key, DONE_IV("pair"), pid, { name: name.value.trim() || "我的手機" }) });
      if (!on()) return;
      const num = el("p", "ph-code", code);
      m.replaceChildren(card(el("h2", null, "看一下電腦的畫面"), num, el("p", null, "電腦上的數字跟這裡一樣，就在電腦上按「數字相同，同意」。不一樣就按「拒絕」。")));
      for (;;) {
        let w;
        try { w = await link("wait", { pid }); } catch (ex) { if (!(ex instanceof Lost)) { viewStart(ex.message); return; } await nap(2000); continue; }
        if (!on()) return;
        if (w.state === "rejected") { viewStart("電腦上按了拒絕。要再試一次，請重新產生QR碼"); return; }
        if (w.state === "done") {
          const d = await unseal(key, DONE_IV("done"), pid, w.box);
          NET.dev = { device: d.device, user: d.user, console: d.console, priv: k.privateKey, pub, srv };
          NET.s = null;
          await store("readwrite", (s) => s.put(NET.dev, "dev"));
          navigator.storage?.persist?.().catch(() => {});
          toast("配對完成", "ok");
          begin();
          return;
        }
        await nap(1500);
      }
    })));
}

/* ---------------------------------------------------------------- 工作 */

const STATE = { running: "進行中", waiting_approval: "等你決定", done: "完成", failed: "沒有完成", stopped: "已停止", interrupted: "主控台重新啟動，中斷了" };
const isLive = (s) => s === "running" || s === "waiting_approval";
let HOME = null;
const nodeName = (id) => HOME?.nodes?.[id] || id;

function askCard(t, after) {
  const p = t.pending, c = el("section", "card ph-ask"), pre = el("pre", "mono");
  let head, note = "";
  if (p.tool === "run_command") { head = p.bg ? "要在背景執行這條指令" : "要執行這條指令"; pre.textContent = p.command; } else if (p.tool === "browser") { head = p.head; pre.textContent = p.text; } else if (p.tool === "write_file") {
    head = "要寫入這個檔案";
    pre.textContent = p.preview || "";
    if ((p.preview || "").length < p.chars) note = `檔案共${p.chars}字，這裡只有前面${p.preview.length}字。要看完整內容請到電腦上看。`;
  } else if (p.tool === "edit_file") { head = "要修改這個檔案"; pre.textContent = `－ 原本\n${p.old}\n\n＋ 改成\n${p.new}`; } else { head = "要呼叫外部工具"; pre.textContent = `${p.server}・${p.mcp_tool}\n${p.args || ""}`; }
  c.append(el("h2", null, head), el("p", "small muted", `工作資料夾「${t.folder}」・${nodeName(t.node)}`));
  if (p.path) c.appendChild(el("p", "mono", p.path));
  c.appendChild(pre);
  if (p.by) c.appendChild(el("p", "small muted", `提出的成員：${p.by}`));
  if (p.floor) c.appendChild(el("p", "note bad", `這是有風險的動作：${p.floor}`));
  if (note) c.appendChild(el("p", "note warn", note));
  const row = el("div", "ph-row");
  const say = (allow) => async () => {
    row.querySelectorAll("button").forEach((b) => { b.disabled = true; });
    try { await ask("task.approve", { id: t.id, pid: p.id, allow }); toast(allow ? "已允許" : "已拒絕", "ok"); } catch (ex) {
      toast(ex.status === 409 ? "這一題已經回答過了" : ex.message, "bad");
    } finally { row.querySelectorAll("button").forEach((b) => { b.disabled = false; }); }
    after?.();
  };
  row.append(btn("拒絕", "", say(false)), btn("允許這一次", "primary", say(true)));
  c.appendChild(row);
  return c;
}

function taskRow(t) {
  const b = el("button", "ph-item"), a = el("b"), s = el("span");
  b.type = "button";
  a.dataset.i18nSkip = "";
  b.append(a, s);
  b.onclick = (_e) => { location.hash = "#task/" + t.id; };
  b._set = (x) => { setText(a, x.prompt); setText(s, `${STATE[x.state] || x.state}・${x.folder}・${when(x.updated)}`); };
  return b;
}

let paintTasks = null;
function viewTasks() {
  const [m] = frame("工作", { tab: "tasks" });
  const need = el("div", "ph-list"), list = el("div", "ph-list"), none = el("p", "muted");
  const add = btn("交代一件工作", "primary wide", () => { location.hash = "#new"; });
  m.append(need, add, none, list);
  paintTasks = () => {
    if (!HOME) { setText(none, "讀取中"); return; }
    const wait = HOME.tasks.filter((t) => t.pending);
    add.classList.toggle("primary", !wait.length);            // 有事等人決定時，最顯眼的要是「允許」
    keyed(need, wait, (t) => `${t.id}:${t.pending.id}`, (t) => askCard(t, pulse));
    keyed(list, HOME.tasks, (t) => t.id, taskRow);
    none.hidden = HOME.tasks.length > 0;
    setText(none, "還沒有工作。按上面的按鈕交代一件，做好會列在這裡。");
  };
  paintTasks();
  rouse();
}

function pickList(items, value) {
  const s = el("select");
  items.forEach(([v, t]) => { const o = el("option", null, t); o.value = v; s.appendChild(o); });
  if (items.some(([v]) => v === value)) s.value = value;
  return s;
}
const modelText = (x) => `${x.name}（${x.where}${x.outside ? "・外部服務" : ""}）`;

async function viewNew() {
  const [m, on] = frame("交代一件工作", { back: "#tasks" });
  const load = el("p", "muted", "讀取中");
  m.appendChild(load);
  let p;
  try { p = await ask("places", {}, { alive: on }); } catch (ex) { if (on()) setText(load, ex.message); return; }
  if (!on()) return;
  load.remove();
  const spots = p.nodes.flatMap((n) => n.folders.map((f) => [JSON.stringify([n.id, f]), p.nodes.length > 1 ? `${f}（${n.name}）` : f]));
  if (!spots.length) {
    const why = p.nodes.map((n) => n.why).find(Boolean);
    m.appendChild(card(el("p", null, "還沒有可以用的工作資料夾。請到電腦上的「Agent任務」建立一個，再回來交代。"), ...(why ? [el("p", "small muted", why)] : [])));
    return;
  }
  const spot = pickList(spots, lsGet("xc.ph.spot")), model = el("select"), none = el("p", "note warn", "這台現在沒有開著的模型。請到電腦上的「執行模型」啟動一個。");
  const fill = (v) => {
    const node = JSON.parse(v)[0], ok = p.models.filter((x) => x.outside || x.target.startsWith(`slot:${node}:`));
    model.replaceChildren(...pickList(ok.map((x) => [x.target, modelText(x)])).children);
    if (ok.some((x) => x.target === lsGet("xc.ph.model"))) model.value = lsGet("xc.ph.model");
    none.hidden = ok.length > 0;
  };
  spot.onchange = (e) => fill(e.target.value);
  fill(spot.value);
  const mode = pickList([["workspace", "可以在資料夾裡寫檔"], ["read", "只能看，不能改檔案"]], lsGet("xc.ph.mode"));
  const text = el("textarea");
  text.rows = 5;
  text.placeholder = "例：整理這個資料夾的檔案，寫一份摘要";
  text.value = DRAFT.new || "";
  text.oninput = (e) => { DRAFT.new = e.target.value; };
  let id = rid();
  m.appendChild(card(field("交代的事", text), field("在哪個資料夾做", spot), field("用哪個模型", model), none, field("可以做到什麼程度", mode),
    el("p", "small muted", "寫檔與執行指令之前都會先問你，在手機上按允許才會做。"),
    btn("開始做", "primary wide", async () => {
      if (!text.value.trim()) throw new Error("請先寫要交代的事");
      if (!model.value) throw new Error(none.textContent);
      const [node, folder] = JSON.parse(spot.value), parts = model.value.split(":");
      lsSet("xc.ph.spot", spot.value);
      lsSet("xc.ph.model", model.value);
      lsSet("xc.ph.mode", mode.value);
      let r;
      try {
        r = await ask("task.start", { node, folder, mode: mode.value, prompt: text.value, rid: id,
          model: parts[0] === "slot" ? { kind: "local", node: parts[1], slot: parts[2] } : { kind: "provider", id: parts[1] } });
      } catch (ex) { id = rid(); throw ex; }
      DRAFT.new = "";
      if (on()) location.replace("#task/" + r.id); else toast("工作開始做了", "ok");
    })));
}
const DRAFT = {};

const TOOL = { list_files: "列出檔案", read_file: "讀檔", write_file: "寫檔", edit_file: "修改檔案", run_command: "執行指令", update_plan: "更新計畫", finish: "完成",
  generate_image: "產生圖片", generate_video: "產生影片", search_knowledge: "查知識庫", search_files: "搜尋檔案", web_fetch: "讀網頁", web_search: "聯網搜尋",
  use_skill: "使用技能", read_skill_file: "讀技能檔案",
  start_command: "背景執行", check_command: "看背景進度", stop_command: "停掉背景指令", browser_open: "打開網頁", browser_read: "讀網頁內容", browser_click: "按網頁上的東西",
  browser_type: "在網頁填字", browser_key: "按鍵", browser_scroll: "捲動網頁", browser_back: "回上一頁", browser_screenshot: "看網頁截圖", browser_download: "下載檔案", browser_close: "關掉瀏覽器" };
const toolName = (e) => (e.by ? `${e.by}：` : "") + toolLabel(e);
const toolLabel = (e) => e.label || TOOL[e.tool] || e.tool || "工具";
function liveText(t) {
  const l = t.live || {};
  if (t.state === "waiting_approval") return "等你決定";
  if (!isLive(t.state)) return STATE[t.state] || t.state;
  if (l.phase === "writing") return `正在寫${l.path || "檔案"}`;
  if (l.phase === "running") return "正在執行指令";
  if (l.phase === "tool") return `現在這一步：${toolName(l)}`;
  if (l.phase === "media") return "正在產生圖片或影片";
  if (l.phase === "answering") return "正在回答";
  return "正在想下一步";
}
function logRow(e) {
  const fold = (title, text, cls) => {
    const d = el("details", cls), s = el("summary", null, title), p = el("pre", null, text + (e.cut ? "\n（後面還有，請到電腦上看）" : ""));
    d.append(s, p);
    return d;
  };
  if (e.type === "user") return el("div", "you msg-text", e.text);
  if (e.type === "tool") return el("div", "tool", `${toolName(e)}${e.args?.path ? `：${e.args.path}` : ""}`);
  if (e.type === "result") return e.text ? fold(e.ok === false ? "沒有成功，看原因" : "看結果", e.text, e.ok === false ? "fail" : "") : null;
  if (e.type === "thinking") return fold("思考過程", e.text);
  if (e.type === "text" || e.type === "summary") { const d = el("div", "ph-msg"); rich(d, e.text); return d; }
  if (e.type === "error") return el("p", "note bad", e.text);
  if (e.type === "note") return el("p", "small muted", e.text);
  return null;
}

// 底部的輸入列。換行直接按鍵盤的換行，送出只認按鈕：手機鍵盤的Enter常拿來選字
function footer(key, hint, onSend, extra) {
  const f = $("#foot"), ta = el("textarea"), col = el("div", "col");
  f.hidden = false;
  ta.rows = 1;
  ta.placeholder = hint;
  ta.setAttribute("aria-label", hint);
  ta.value = DRAFT[key] || "";
  ta.oninput = (e) => { DRAFT[key] = e.target.value; };
  const send = btn("送出", "primary", async () => {
    const v = ta.value.trim();
    if (!v) return;
    ta.value = DRAFT[key] = "";
    try { await onSend(v); } catch (ex) { if (!ta.value) ta.value = DRAFT[key] = v; throw ex; }
  });
  if (extra) col.appendChild(extra);
  col.appendChild(ta);
  f.replaceChildren(col, send);
  return { ta, send };
}
const atEnd = (m) => m.scrollHeight - m.scrollTop - m.clientHeight < 90;

async function viewTask(id) {
  const stop = btn("停止", "danger", async () => { await ask("task.stop", { id }); toast("已停止", "ok"); rouse(); });
  const [m, on] = frame("工作", { back: "#tasks", acts: [stop] });
  stop.hidden = true;
  const state = el("p", "small muted", "讀取中"), log = el("div", "ph-log"), need = el("div"), files = el("section", "card"), flist = el("div", "ph-list");
  files.append(el("h2", null, "做出來的檔案"), flist);
  files.hidden = true;
  m.append(state, log, need, files);
  let since, mark = "", kick = null;
  const hold = () => new Promise((ok) => { kick = ok; });
  footer("t" + id, "補充一句，或接著交代", async (text) => {
    const r = await ask("task.say", { id, text, rid: rid() });
    toast(r.inserted ? "收到，做下一步時會看到" : "接著做了", "ok");
    kick?.();
  });
  for (;;) {
    let t;
    try { t = await ask("task.watch", { id, mark, ...(since === undefined ? {} : { since }) }, { alive: on }); } catch (ex) {
      if (!on() || !NET.dev) return;
      if (ex instanceof Lost) continue;
      setText(state, ex.message);
      return;
    }
    if (!on()) return;
    const end = atEnd(m) || since === undefined;
    t.log.forEach((e) => { const r = logRow(e); if (r) log.appendChild(r); });
    since = t.log_next;
    mark = t.mark;
    setText(state, `${liveText(t)}・${t.folder}・${nodeName(t.node)}`);
    keyed(need, t.pending ? [t] : [], (x) => x.pending.id, (x) => askCard(x));
    files.hidden = !t.files.length;
    keyed(flist, t.files.filter((f) => f.action !== "deleted"), (f) => f.path, (f) => {
      const b = el("button", "ph-item");
      b.type = "button";
      b.append(el("b", "mono", f.path), el("span", null, f.action === "created" ? "新建" : "改過"));
      b.onclick = (_e) => { FILE_OF = f.path; location.hash = "#file/" + id; };
      return b;
    });
    stop.hidden = !isLive(t.state);
    if (end) m.scrollTop = m.scrollHeight;
    if (!isLive(t.state)) { await Promise.race([hold(), nap(20000)]); if (!on()) return; }
  }
}

let FILE_OF = "";
const IMG = { png: "image/png", jpg: "image/jpeg", jpeg: "image/jpeg", webp: "image/webp", gif: "image/gif" };
async function viewFile(id) {
  const path = FILE_OF;
  const [m, on] = frame("檔案", { back: "#task/" + id });
  if (!path) { location.replace("#task/" + id); return; }
  const note = el("p", "small muted", "正在從電腦拿檔案");
  m.append(el("p", "mono", path), note);
  let parts = [], got = 0, info = null;
  const onPart = (d) => {
    if (d.size !== undefined) { info = d; parts = []; got = 0; return; }
    const u = Uint8Array.from(atob(d.b), (c) => c.charCodeAt(0));
    parts.push(u);
    got += u.length;
    if (on()) setText(note, `已拿到${size(got)}，共${size(info.size)}`);
  };
  try { await ask("task.file", { id, path }, { alive: on, onPart }); } catch (ex) { if (on()) { note.className = "note bad"; setText(note, ex.message); } return; }
  if (!on()) return;
  setText(note, size(info.size));
  const ext = info.name.split(".").pop().toLowerCase(), file = new File(parts, info.name, { type: IMG[ext] || "application/octet-stream" });
  const box = el("section", "card ph-file"), row = el("div", "ph-row"), url = URL.createObjectURL(file);
  if (IMG[ext]) { const im = el("img"); im.alt = info.name; im.src = url; box.appendChild(im); } else if (info.size < 400000 && !join(...parts).includes(0)) {
    const text = await file.text(), pre = el("pre");
    HL.paint(pre, text, ext);
    const cb = el("div", "code-block");
    cb.appendChild(pre);
    box.appendChild(cb);
    row.appendChild(btn("複製內容", "", () => copyText(text)));
  } else box.appendChild(el("p", null, "這種檔案沒辦法直接在這裡看，先存下來再打開。"));
  row.appendChild(btn("存到手機", "primary", async () => {
    if (navigator.canShare?.({ files: [file] })) { try { await navigator.share({ files: [file] }); } catch (ex) { if (ex.name !== "AbortError") throw ex; } return; }
    const a = el("a");
    a.href = url;
    a.download = info.name;
    a.click();
  }));
  box.appendChild(row);
  m.appendChild(box);
}

/* ---------------------------------------------------------------- 對話 */

// 文字 → 區塊：程式碼區塊與段落。串流時只有最後一塊在變，前面的節點不動
function blocks(text) {
  const out = [];
  let code = null, para = [];
  const flush = () => { if (para.length) out.push({ k: "p", v: para.join("\n") }); para = []; };
  for (const line of String(text || "").split("\n")) {
    const f = line.match(/^\s*```\s*([\w+#.-]*)/);
    if (code) { if (f && !f[1]) { out.push({ k: "code", lang: code.lang, v: code.v.join("\n") }); code = null; } else code.v.push(line); continue; }
    if (f) { flush(); code = { lang: f[1], v: [] }; continue; }
    const h = line.match(/^#{1,6}\s+(.*)/);
    if (h) { flush(); out.push({ k: "h", v: h[1] }); } else if (!line.trim()) flush(); else para.push(line.replace(/^(\s*)[*+-]\s+/, "$1・"));
  }
  if (code) out.push({ k: "code", lang: code.lang, v: code.v.join("\n") });
  flush();
  return out;
}
function inline(n, text) {
  let last = 0;
  for (const x of text.matchAll(/`([^`\n]+)`|\*\*([^*\n]+)\*\*|(https?:\/\/[^\s<>"'）」]+)/g)) {
    n.append(text.slice(last, x.index));
    if (x[1]) n.appendChild(el("code", "in", x[1])); else if (x[2]) n.appendChild(el("strong", null, x[2])); else {
      const a = el("a", null, x[3]);
      a.href = x[3];
      a.target = "_blank";
      a.rel = "noopener noreferrer";
      n.appendChild(a);
    }
    last = x.index + x[0].length;
  }
  n.append(text.slice(last));
}
function rich(box, text) {
  const bs = blocks(text), old = box._b || [];
  box.classList.add("msg-text");
  bs.forEach((b, i) => {
    const was = old[i];
    if (was && was.k === b.k && was.lang === b.lang) {
      b.n = was.n;
      if (was.v === b.v) return;
    }
    if (b.k === "code") {
      if (!b.n) {
        b.n = el("div", "code-block");
        const head = el("div", "code-head"), pre = el("pre");
        head.append(el("span", null, b.lang || "程式碼"), btn("複製", "", () => copyText(pre._src)));
        b.n.append(head, pre);
      }
      const pre = b.n.lastChild;
      pre._src = b.v;
      HL.paint(pre, b.v, b.lang);
    } else { b.n ||= el(b.k === "h" ? "h3" : "p"); b.n.textContent = ""; inline(b.n, b.v); }
    if (was && was.n !== b.n) was.n.replaceWith(b.n); else if (!b.n.isConnected && b.n.parentNode !== box) box.appendChild(b.n);
  });
  old.slice(bs.length).forEach((x) => x.n.remove());
  box._b = bs;
}

function bubble(msg) {
  const d = el("div", "ph-msg " + (msg.role === "user" ? "user" : "bot")), think = el("details"), tt = el("div", "msg-text"), body = el("div"), stat = el("p", "stat");
  think.append(el("summary", null, "思考過程"), tt);
  d.append(think, body);
  d._set = (x) => {
    think.hidden = !x.reasoning;
    setText(tt, x.reasoning || "");
    if (x.role === "user") { body.className = "msg-text"; setText(body, x.content); } else rich(body, x.content);
    setText(stat, x.error ? `沒有回答成功：${x.error}` : x.stat || "");
    stat.className = x.error ? "note bad" : "stat";
    stat.hidden = !stat._t;
  };
  (msg.docs || []).forEach((n) => d.appendChild(el("p", "stat", `附件：${n}`)));
  (msg.images || []).forEach((id) => {
    const b = btn("看圖片", "", async () => {
      const parts = [];
      const last = await ask("chat.image", { id }, { onPart: (x) => parts.push(Uint8Array.from(atob(x.b), (c) => c.charCodeAt(0))) });
      const im = el("img");
      im.alt = "對話裡的圖片";
      im.src = URL.createObjectURL(new Blob(parts, { type: last.mime }));
      b.replaceWith(im);
    });
    d.appendChild(b);
  });
  d.appendChild(stat);
  d._set(msg);
  return d;
}

async function viewChats() {
  const [m, on] = frame("對話", { tab: "chats" });
  const q = el("input"), list = el("div", "ph-list"), none = el("p", "muted", "讀取中");
  q.type = "search";
  q.placeholder = "找以前的對話";
  q.setAttribute("aria-label", "找以前的對話");
  m.append(btn("開新對話", "primary wide", () => { location.hash = "#chat/new"; }), q, none, list);
  let turn = 0;
  const load = async (text) => {
    const mine = ++turn;
    let r;
    try { r = await ask("chat.list", { q: text }, { alive: on }); } catch (ex) { if (on()) setText(none, ex.message); return; }
    if (!on() || mine !== turn) return;
    none.hidden = r.items.length > 0;
    setText(none, text ? "沒有找到" : "還沒有對話。電腦上聊過的也會列在這裡。");
    keyed(list, r.items.slice(0, 30), (x) => x.id, (x) => {
      const b = el("button", "ph-item"), t = el("b"), s = el("span");
      b.type = "button";
      t.dataset.i18nSkip = "";
      b.append(t, s);
      b.onclick = (_e) => { location.hash = "#chat/" + x.id; };
      b._set = (y) => { setText(t, y.title); setText(s, `${when(y.updated)}・${y.n_msgs}則`); };
      return b;
    });
  };
  let wait;
  q.oninput = (e) => { clearTimeout(wait); const v = e.target.value.trim(); wait = setTimeout(() => load(v), 350); };
  load("");
}

async function viewChat(id) {
  const fresh = id === "new";
  const [m, on] = frame(fresh ? "新對話" : "對話", { back: "#chats" });
  const box = el("div", "ph-list"), note = el("p", "muted", "讀取中");
  m.append(note, box);
  let d = { msgs: [] }, models;
  try {
    if (!fresh) d = await ask("chat.get", { id }, { alive: on });
    models = (await ask("chat.list", { q: "" }, { alive: on })).models;
  } catch (ex) { if (on()) setText(note, ex.message); return; }
  if (!on()) return;
  note.hidden = true;
  if (d.title) setText($("#title"), d.title);
  d.msgs.forEach((x) => box.appendChild(bubble(x)));
  const want = d.target || lsGet("xc.ph.talk");
  const model = pickList(models.map((x) => [x.target, modelText(x)]), want);
  model.setAttribute("aria-label", "用哪個模型");
  let cid = fresh ? null : id, run = null;
  const stop = btn("停止", "danger", async () => { if (run) await ask("chat.stop", { run }); });
  stop.hidden = true;
  $("#acts").replaceChildren(stop);
  const follow = async () => {
    const msg = { role: "assistant", content: "", reasoning: "" }, b = bubble(msg);
    box.appendChild(b);
    stop.hidden = false;
    let at = 0, rat = 0, state = "running";
    while (state === "running" && on()) {
      try {
        await ask("chat.follow", { run, at, rat }, { alive: on, onPart: (f) => {
          if (f.at === undefined || !on()) return;
          const end = atEnd(m);
          msg.content += f.t;
          msg.reasoning += f.r;
          Object.assign(msg, { stat: f.stat, error: f.error });
          [at, rat, state] = [f.at, f.rat, f.state];
          b._set(msg);
          if (end) m.scrollTop = m.scrollHeight;
        } });
      } catch (ex) {
        if (!on()) return;
        if (ex instanceof Lost) continue;
        if (ex.status === 410) {
          const now = await ask("chat.get", { id: cid }, { alive: on });
          b._set(now.msgs[now.msgs.length - 1]);
        } else b._set({ ...msg, error: ex.message });
        break;
      }
    }
    stop.hidden = true;
    run = null;
  };
  footer("c" + id, "跟模型說話", async (text) => {
    if (run) throw new Error("上一句還在回答，等它寫完或按停止");
    if (!model.value) throw new Error("現在沒有開著的模型。請到電腦上的「執行模型」啟動一個");
    const b = bubble({ role: "user", content: text });
    box.appendChild(b);
    m.scrollTop = m.scrollHeight;
    let r;
    try { r = await ask("chat.send", { ...(cid ? { id: cid } : {}), target: model.value, text, rid: rid() }); } catch (ex) { b.remove(); throw ex; }
    lsSet("xc.ph.talk", model.value);
    run = r.run;
    if (!on()) return;
    if (!cid) { cid = r.id; setText($("#title"), r.title); history.replaceState(null, "", "#chat/" + cid); }
    follow();
  }, model);
  if (!models.length) m.appendChild(el("p", "note warn", "現在沒有開著的模型。請到電腦上的「執行模型」啟動一個。"));
  m.scrollTop = m.scrollHeight;
  if (d.run) { run = d.run; await follow(); }
}

/* ---------------------------------------------------------------- 看電腦畫面 */

async function viewScreen() {
  const [m, on] = frame("電腦畫面", { tab: "screen" });
  const info = el("p", "small muted", "讀取中"), box = el("div", "ph-screen"), im = el("img"), zoom = btn("放大", "wide", () => {
    box.dataset.zoom = String((Number(box.dataset.zoom) % 3) + 1);
    setText(zoom, box.dataset.zoom === "3" ? "縮回原本大小" : "放大");
  });
  box.dataset.zoom = "1";
  im.alt = "電腦現在的畫面";
  box.appendChild(im);
  box.hidden = zoom.hidden = true;
  m.append(info, box, zoom);
  while (on()) {
    if (document.hidden) { await nap(60000); continue; }
    let head = null, parts = [];
    try {
      await ask("screen.shot", {}, { alive: on, onPart: (d) => { if (d.w !== undefined) { head = d; parts = []; } else parts.push(d.b); } });
    } catch (ex) {
      if (!on()) return;
      box.hidden = zoom.hidden = true;
      setText(info, ex.message);
      await nap(5000);
      continue;
    }
    if (!on()) return;
    // 新的一張解好才換上去，畫面不會閃一下空白
    const next = new Image();
    next.src = URL.createObjectURL(new Blob([Uint8Array.from(atob(parts.join("")), (c) => c.charCodeAt(0))], { type: "image/png" }));
    await next.decode().catch(() => {});
    const old = im.src;
    im.src = next.src;
    if (old) URL.revokeObjectURL(old);
    box.hidden = zoom.hidden = false;
    setText(info, `${head.node}・只能看，不能操作。電腦上看得到你正在看，還能看${Math.max(1, Math.round(head.left / 60))}分鐘`);
    await nap(1500);
  }
}

/* ---------------------------------------------------------------- 設定 */

const dark = matchMedia("(prefers-color-scheme: dark)");
function theme(_e) {
  const p = lsGet("xc.ph.theme");
  document.documentElement.setAttribute("data-theme", p || (dark.matches ? "dark" : "light"));
}
dark.addEventListener("change", theme);

function viewSet() {
  const [m] = frame("設定", { tab: "set" });
  const who = HOME ? `${HOME.name}（${HOME.user}）` : NET.dev.user;
  const tone = pickList([["", "跟手機系統一樣"], ["light", "開燈"], ["dark", "關燈"]], lsGet("xc.ph.theme"));
  tone.onchange = (e) => { lsSet("xc.ph.theme", e.target.value); theme(); };
  let sure = false;
  m.append(card(el("h2", null, "連到哪裡"), el("p", null, `${NET.dev.console}・${location.host}`), el("p", "small muted", `身分是${who}。手機能看、能做的，跟這個帳號一樣，改不了系統設定。`)),
    card(field("畫面顏色", tone), field("語言", i18nPicker())),
    card(el("h2", null, "不用這支手機了"), el("p", "small muted", "移除之後要重新掃QR碼才能再連。手機不見時，請到電腦上的「手機與Telegram」按「撤銷」。"),
      btn("移除這支手機", "danger wide", async (b) => {
        if (!sure) { sure = true; setText(b, "再按一次就移除"); return; }
        try { await call("bye"); } catch (ex) { if (ex instanceof Lost) throw new Error("現在連不到主控台，請連上之後再移除，或到電腦上按「撤銷」"); }
        forget("已經移除這支手機");
      })));
}

/* ---------------------------------------------------------------- 分頁與開始 */

const TABS = [["tasks", "工作"], ["chats", "對話"], ["screen", "電腦畫面"], ["set", "設定"]];
function route() {
  const h = location.hash.slice(1), f = fragOf(h);
  if (f) {
    history.replaceState(null, "", location.pathname);      // 配對碼只用一次，不留在網址與瀏覽紀錄裡
    viewPair(f);
    return;
  }
  if (!NET.dev) { viewStart(); return; }
  paintTasks = null;
  const [page, id] = h.split("/");
  if (page === "new") viewNew();
  else if (page === "task" && id) viewTask(id);
  else if (page === "file" && id) viewFile(id);
  else if (page === "chats") viewChats();
  else if (page === "chat" && id) viewChat(id);
  else if (page === "screen") viewScreen();
  else if (page === "set") viewSet();
  else viewTasks();
}

async function pulse() {
  HOME = await ask("home");
  const n = HOME.tasks.filter((t) => t.pending).length, b = $("#tabs i");
  b.hidden = !n;
  setText(b, String(n));
  $('#tabs [data-tab="screen"]').hidden = !HOME.admin;
  paintTasks?.();
}
let beating = false;
async function beat() {
  if (beating) return;
  beating = true;
  while (NET.dev) {
    if (!document.hidden) { try { await pulse(); } catch (ex) { if (NET.dev) toast(ex.message, "bad"); } }
    await nap(document.hidden ? 60000 : paintTasks ? 4000 : 10000);
  }
  beating = false;
}
function begin() {
  const nav = $("#tabs");
  nav.replaceChildren(...TABS.map(([id, label]) => {
    const b = el("button");
    b.type = "button";
    b.dataset.tab = id;
    b.append(icon(id), el("span", null, label));
    if (id === "tasks") { const i = el("i"); i.hidden = true; b.appendChild(i); }
    b.hidden = id === "screen";
    b.onclick = (_e) => { location.hash = "#" + id; };
    return b;
  }));
  HOME = null;
  route();
  beat();
}

addEventListener("hashchange", (_e) => route());
document.addEventListener("DOMContentLoaded", async (_e) => {
  theme();
  $("#back").appendChild(icon("back"));
  await i18nInit();
  i18nStart();
  try { NET.dev = (await store("readonly", (s) => s.get("dev"))) || null; } catch (_) { NET.dev = null; }
  if (NET.dev) begin(); else route();
});
