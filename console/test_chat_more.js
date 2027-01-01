// 對話頁的張數、附件長度、思考強度、接著寫、回答版本、知識庫出處與匯入分批：跑法 node console/test_chat_more.js
// 實際執行函式，不是只掃字串；出處核對與可選的副檔名另外跟主控台的Python對照，兩邊不一致就失敗
const fs = require("fs");
const path = require("path");
const vm = require("vm");
const { execFileSync } = require("child_process");
const read = (f) => fs.readFileSync(path.join(__dirname, "static", f), "utf8");
const chat = read("chat.js"), pages = read("pages.js"), app = read("app.js");

let ok = true;
const check = (name, cond, detail) => { ok = ok && !!cond; console.log(cond ? "[通過]" : "[失敗]", name, cond ? "" : JSON.stringify(detail)); };

const ctx = vm.createContext({ S: {}, TextEncoder, console, localStorage: { getItem: () => null, setItem() {} }, window: {}, document: { addEventListener() {} } });
const want = ["askedCount", "detectGen", "fitText", "estTokens", "docPlan", "withDocs", "packMsg", "thinkOptions", "thinkLevel", "joinOver", "checkCites", "stripCites",
  "DOC_ACCEPT", "importBatches", "chatsInFile", "IMPORT_BATCH", "buildHistory", "GEN_COUNT_MAX"];
vm.runInContext(`${read("knowledge.js")}\n${read("chatmore.js")}\n${chat}\nObject.assign(globalThis, { ${want.join(", ")} });`, ctx);
const X = Object.fromEntries(want.map((k) => [k, ctx[k]]));
const py = (code, arg) => JSON.parse(execFileSync(process.env.PYTHON || "python3", ["-c", `import sys, json; sys.path.insert(0, ${JSON.stringify(__dirname)})\n${code}`], { input: JSON.stringify(arg ?? null), encoding: "utf8" }));

// ---- 對話裡說要幾張
[["畫8張山水畫", 8], ["畫一張貓", 1], ["來兩張不同角度的", 2], ["畫十張", 10], ["畫十二張", 10], ["重畫第3張", 1], ["第三張換成夜景", 1], ["畫一隻貓", 1], ["畫 6 幅海報", 6], ["畫三張圖，第2張要有月亮", 3]]
  .forEach(([s, n]) => check(`「${s}」＝${n}張`, X.askedCount(s) === n, X.askedCount(s)));
check("一次最多8張", X.detectGen("畫20張貓", false, "image").count === 8 && X.GEN_COUNT_MAX === 8);

// ---- 附件跟著模型的上下文走
const long = "甲".repeat(300000);
const sent = (...d) => [{ role: "user", content: "問", docs: d }];
const one = { name: "長.txt", text: long }, p8 = X.docPlan({}, sent(one), { ctx: 8192 }).get(one), p128 = X.docPlan({}, sent(one), { ctx: 131072 }).get(one);
check("上下文大的模型看得到比較多，小的看得到比較少", p8 > 0 && p128 > p8 * 10, [p8, p128]);
check("  帶的長度估計放得進上下文", X.estTokens(long.slice(0, p8)) < 8192 && X.estTokens(long.slice(0, p128)) < 131072);
check("  查到的知識庫段落先占掉位置", X.docPlan({}, sent(one), { ctx: 8192 }, 3000).get(one) < p8);
const small = { name: "短.txt", text: "短短的" }, two = X.docPlan({}, sent(one, small), { ctx: 8192 });
check("  短的整份帶，用不完讓給長的", two.get(small) === 3 && two.get(one) > p8 * 0.9, [two.get(small), two.get(one), p8]);
check("  截斷時跟模型講帶到第幾字", X.withDocs(sent(one)[0], new Map([[one, 100]])).includes("這次只帶了前100字，全文約300000字"));
check("  沒有截斷就不多說", !X.withDocs(sent(small)[0], new Map([[small, 3]])).includes("太長"));

// ---- 思考強度
check("不支援的模型沒有選項", X.thinkOptions({ caps: ["文字"], think_levels: [] }).length === 0);
check("對話選了模型不支援的強度就用自動", X.thinkLevel({ settings: { think: "high" } }, { local: true, think: ["", "off"] }) === "" && X.thinkLevel({ settings: { think: "off" } }, { local: true, think: ["", "off"] }) === "off");

// ---- 接著寫
check("接著寫：重複的最後一句只留一份", X.joinOver("甲乙。高鐵連接南北各城市", "高鐵連接南北各城市，班次很多") === "甲乙。高鐵連接南北各城市，班次很多");
check("  剛好幾個字一樣不算重複", X.joinOver("一共三次", "三次之後") === "一共三次三次之後");
check("  整段一模一樣＝沒有新的內容", X.joinOver("第一點先盤點資料，", "第一點先盤點資料，") === "第一點先盤點資料，");

// ---- 回答途中存檔
const opened = X.packMsg({ role: "assistant", content: "寫到一半", pending: true, _open: {} });
check("回答途中的存檔標成中斷，主控台重開後看得出沒寫完", opened.cut === "lost" && opened.content === "寫到一半", opened);

// ---- 出處
const hits = [1, 2, 3].map((n) => ({ n }));
const texts = ["特休可以遞延[1]，最多一年[9]。", "見[1,2]與［3］", "`a[1]`不動，[2]要留", "```\nx[1]\n```\n[3]", "連結[1](http://a)不是出處", "沒有編號", "【2】全形[1、3]", "[0][4]都不對"];
const mine = texts.map((t) => { const r = X.checkCites(t, hits); return [r.text, r.cites.map((c) => c.n).sort()]; });
const theirs = py("import knowledge as K\nprint(json.dumps([list(K.check_cites(t, {1, 2, 3})) for t in json.load(sys.stdin)]))", texts);
check("出處核對跟主控台同一套規則", JSON.stringify(mine) === JSON.stringify(theirs), [mine, theirs]);
check("  對不上的編號拿掉", mine[0][0] === "特休可以遞延[1]，最多一年。" && mine[7][0] === "都不對", mine);
check("以前的編號整個拿掉，程式碼不動", X.stripCites("甲[1]`b[2]`") === "甲`b[2]`");
const ext = py("import extract as E\nprint(json.dumps(sorted(set(E.TEXT_EXT) | set(E.OFFICE) | set(E.ZIPPED) | {'pdf', 'rtf', 'eml', 'ipynb'})))");
check("選檔視窗的副檔名跟主控台收的一致", JSON.stringify(X.DOC_ACCEPT.split(",").map((e) => e.slice(1)).sort()) === JSON.stringify(ext), ext);

// ---- 匯入
check("一則或一疊都收", X.chatsInFile('{"messages":[{"role":"user","content":"a"}]}').length === 1 && X.chatsInFile('[{"mapping":{}},{"mapping":{}}]').length === 2);
check("不是JSON講清楚", (() => { try { X.chatsInFile("abc"); return false; } catch (ex) { return ex.message.includes("JSON"); } })());
const many = X.importBatches(Array.from({ length: 205 }, (_, i) => ({ id: i })));
check("很多則分批送，一則都不少", many.length > 1 && many.every((b) => b.length <= X.IMPORT_BATCH) && many.flat().length === 205, many.map((b) => b.length));

// ---- 畫面守衛
check("嵌入模型不列進對話、Agent與定時任務可選的模型", pages.includes("modelSlots(n).filter((s) => !embedOnly(s))") && chat.includes("!m.in_use && !m.embedding"));
const fresh = chat.slice(chat.indexOf("newB.onclick"), chat.indexOf("newB.onclick") + 400);
check("新對話不帶上一個沒送出的文字", !/draft|ta\.value\s*=\s*[^"]/.test(fresh), fresh);
check("佈景只換底色，不動品牌紅與資料色", (() => { const css = read("style.css"); const rows = css.match(/:root(\[data-theme="dark"\])?\[data-tone="\w+"\] \{[^}]+\}/g) || [];
  return rows.length === 8 && rows.every((r) => !/--(primary|accent|red|blue|green|amber|violet|ink)/.test(r)) && app.includes("TONES.some"); })());
check("數學式的程式與字型都在主控台，不連外", !/https?:\/\//.test(read("katex.min.css").replace(/\/\*[\s\S]*?\*\//g, "")) && (read("katex.min.css").match(/url\(([^)]+)\)/g) || []).every((u) => fs.existsSync(path.join(__dirname, "static", u.slice(4, -1)))));
console.log(ok ? "全部通過" : "有項目失敗");
process.exit(ok ? 0 : 1);
