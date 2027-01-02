// 對話頁第6批（多張附圖、工具步驟、第三方API換模型、中斷原因）與全域（拖檔、外觀、簡體中文）：跑法 node console/test_chat_batch6.js
// 實際執行 chat.js、i18n.js 的函式，不是只掃字串
const fs = require("fs");
const path = require("path");
const read = (f) => fs.readFileSync(path.join(__dirname, "static", f), "utf8");
const chat = read("chat.js");
const app = read("app.js");

let ok = true;
const check = (name, cond, detail) => { ok = ok && !!cond; console.log(cond ? "[通過]" : "[失敗]", name, cond ? "" : JSON.stringify(detail)); };

global.S = { fleet: { nodes: [] } };
global.TOOL_LABEL = { current_time: "查時間" };
global.refreshed = 0;
global.refresh = async () => { global.refreshed++; };
global.crashText = (n, s, cr) => `崩潰：${cr.action}`;
global.originText = (m) => (m.cn_origin ? "中國來源" : "美國・OpenAI");
global.imgDataUrl = async (ref) => (ref.startsWith("blob:") ? `data:image/png;base64,${ref.slice(5)}` : ref);
global.TextEncoder = TextEncoder;
eval(app.match(/^const provName = .*$/m)[0] + "; global.provName = provName;");
eval(chat.slice(chat.indexOf("const CHAT_IMG_MAX"), chat.indexOf("// 第三方API提供的模型清單"))
  + "; Object.assign(global, { CHAT_IMG_MAX, CHAT_IMG_HIST, CHAT_IMG_SEND, msgImgs, stepCards, whyCut, provTarget, slotVision });");
eval(chat.slice(chat.indexOf("const estTokens"), chat.indexOf("function sampleBody")) + "; Object.assign(global, { buildHistory, recentWith });");

// ---- 一則訊息的附圖
check("多張附圖存在images", msgImgs({ images: ["a", "b"] }).join() === "a,b");
check("  舊紀錄只有一張image也認得", msgImgs({ image: "a" }).join() === "a");
check("  工具回的圖、畫出來的圖不算使用者附的", !msgImgs({ image: "a", tool_img: true }).length && !msgImgs({ image: "a", gen: {} }).length);

// ---- 工具步驟
const st = stepCards([{ tool: "current_time", args: { tz: "+8" } }, { tool: "x", label: "自訂", args: "raw", error: "壞了", denied: true }]);
check("工具步驟：參數轉成文字、沒有名稱的用內建名稱", st[0].label === "查時間" && st[0].args === '{"tz":"+8"}' && !st[0].error, st[0]);
check("  錯誤與拒絕留下來", st[1].error === "壞了" && st[1].denied === true && st[1].label === "自訂", st[1]);
check("  最多40步", stepCards(Array.from({ length: 50 }, () => ({ tool: "t" }))).length === 40);

// ---- 第三方API換模型
const p = { id: "0123456789ab", name: "OpenAI", default_model: "gpt-a" };
check("第三方API：預設模型的鍵不帶模型名", provTarget(p).key === "prov:0123456789ab" && provTarget(p).model === "gpt-a");
const t2 = provTarget(p, "gpt b/1");
check("  另選的模型：鍵帶編碼過的模型名，送出用這個模型", t2.key === "prov:0123456789ab|gpt%20b%2F1" && t2.model === "gpt b/1" && t2.label === "OpenAI・gpt b/1", t2);
check("  管理者取了顯示名稱就用它", provTarget({ ...p, models: [{ id: "gpt-a", label: "寫公文用" }] }).label === "OpenAI・寫公文用");
check("  選回預設模型就是預設那一項", provTarget(p, "gpt-a").key === "prov:0123456789ab");

// ---- 看圖：兼容模式第4級以上拿掉看圖元件
check("看圖：標了看圖就算", slotVision({ caps: ["看圖"], config: {} }));
check("  兼容模式第4級、本來有mmproj：看不了", !slotVision({ caps: ["看圖"], config: { safe_level: 4, mmproj: "/m/mmproj.gguf" } }));
check("  沒標看圖：看不了", !slotVision({ caps: ["文字"], config: {} }));

(async () => {
  // ---- 送給模型的內容：最近3則有附圖的帶原圖，一次最多8張，更早的只說附過幾張
  const msgs = [
    { role: "user", content: "第一", images: ["blob:a1", "blob:a2"] }, { role: "assistant", content: "1" },
    { role: "user", content: "第二", images: ["blob:b1", "blob:b2", "blob:b3"] }, { role: "assistant", content: "2" },
    { role: "user", content: "第三", images: ["blob:c1", "blob:c2", "blob:c3"] }, { role: "assistant", content: "3" },
    { role: "user", content: "第四", images: ["blob:d1", "blob:d2", "blob:d3", "blob:d4"] },
  ];
  let h = await buildHistory({ settings: {} }, msgs, { vision: true, local: true });
  const n = h.map((m) => (Array.isArray(m.content) ? m.content.filter((x) => x.type === "image_url").length : 0));
  check("看得懂圖：從最新往回帶，一次最多8張", n.join() === "0,0,0,0,3,0,4" || n.join() === "0,0,1,0,3,0,4", n);
  check("  第一則超過最近3則：只寫附過幾張", h[0].content === "（先前附了2張圖）第一", h[0]);
  const partial = h.find((m) => Array.isArray(m.content) && m.content[0].text.startsWith("（另有"));
  check("  張數用完那一則：說明另有幾張沒帶", !partial || /另有\d張圖這次沒有帶上/.test(partial.content[0].text), partial);
  h = await buildHistory({ settings: {} }, msgs, { vision: false, local: true });
  check("模型看不懂圖：一張都不送，只寫附過幾張", h.every((m) => typeof m.content === "string") && h[6].content === "（先前附了4張圖）第四", h[6]);
  h = await buildHistory({ settings: {} }, msgs, { local: false });
  check("第三方API：不知道看不看得懂，照送（送錯對方會回錯誤）", Array.isArray(h[6].content));
  h = await buildHistory({ settings: {} }, [{ role: "user", content: "看", image: "blob:z" }], { vision: true, local: true });
  check("舊紀錄一張image照帶", Array.isArray(h[0].content) && h[0].content[1].image_url.url === "data:image/png;base64,z", h[0]);

  // ---- 回答到一半出錯：講原因
  const tgt = { local: true, n: { id: "n1" }, s: { id: "s1" } };
  const now = Date.now();
  S.fleet = { nodes: [{ id: "n1", online: false, state: {} }] };
  check("中斷原因：機器連不上", /連不到這台機器/.test(await whyCut(tgt, now)));
  S.fleet = { nodes: [{ id: "n1", online: true, state: { slots: [{ id: "s1", busy: true, crash: { at: Math.floor(now / 1000), action: "restart" } }] } }] };
  check("  模型崩潰：用崩潰通知那一句", (await whyCut(tgt, now)) === "崩潰：restart");
  S.fleet = { nodes: [{ id: "n1", online: true, state: { slots: [{ id: "s1", busy: true, crash: { at: Math.floor(now / 1000) - 3600, action: "restart" } }] } }] };
  check("  一小時前的崩潰不算這次", (await whyCut(tgt, now)) === "");
  S.fleet = { nodes: [{ id: "n1", online: true, state: { slots: [{ id: "s1", busy: false }] } }] };
  check("  模型被停掉", /沒有在執行/.test(await whyCut(tgt, now)));
  check("  第三方API不查機器狀態", (await whyCut({ local: false }, now)) === "" && refreshed === 4, refreshed);

  // ---- 接線
  check("有附圖也能用工具（不再改成一般對話）", !chat.includes("工具只能處理文字") && chat.includes("{ provider: t.prov.id, model: t.model }"));
  check("刪問題連同回答一起刪，先確認", chat.includes("刪除這個問題和它的回答"));
  check("編輯問題可以只儲存不重問", chat.includes('el("button", "btn sm", "只儲存")'));
  check("拖檔：對話頁登記附件、Agent頁登記附件、畫圖頁登記參考圖",
    chat.includes('dropTarget("附到這則對話"') && read("pages.js").includes('dropTarget("附到這個Agent任務"') && app.includes('"當參考圖"'));
  check("  頁面裡的收檔區先收了，整個視窗的就不再收一次", app.includes("if (e.defaultPrevented) return;"));
  check("欄寬：對話紀錄與Agent任務清單都能拖、按兩下回到預設",
    chat.includes('key: "xconsole-chat-side"') && read("pages.js").includes('key: "xconsole-agent-side"') && app.includes("bar.ondblclick"));
  check("外觀：跟隨系統、字體大小、全螢幕", app.includes('["system", "跟隨系統"]') && app.includes("ZOOMS") && app.includes("requestFullscreen"));
  check("  跟隨系統時，系統換深淺色畫面跟著換", app.includes('darkQuery?.addEventListener?.("change"'));
  check("預覽：重新整理與全螢幕", read("pages.js").includes('"重新整理"') && read("pages.js").includes("ov.requestFullscreen()"));
  check("更新下載可以取消、有進度", app.includes('"/api/update/cancel"') && app.includes("大約還要"));

  // ---- 簡體中文
  const i18n = read("i18n.js");
  Object.defineProperty(global, "navigator", { value: { languages: ["zh-CN"] }, writable: true, configurable: true });
  global.localStorage = { getItem: () => null, setItem() {} };
  global.document = { documentElement: {} };
  eval(i18n + "; Object.assign(global, { I18N, i18nLoad, i18nText, i18nResolve, uiLocale, I18N_LANGS });");
  check("簡體中文：語言清單有", I18N_LANGS.some(([k]) => k === "zh-CN"));
  check("  瀏覽器是zh-CN、zh-Hans、zh-SG：自動用簡體", ["zh-CN", "zh-Hans-CN", "zh-SG"].every((l) => { navigator.languages = [l]; return i18nResolve("auto") === "zh-CN"; }));
  navigator.languages = ["zh-TW"];
  check("  zh-TW、zh-HK照舊繁體", i18nResolve("auto") === "zh-TW" && (navigator.languages = ["zh-HK"], i18nResolve("auto") === "zh-TW"));
  const dict = JSON.parse(read("i18n-zh-CN.json"));
  I18N.lang = "zh-CN";
  i18nLoad(dict);
  check("  字典有逐字對照", I18N.chars && I18N.chars.size > 2000, I18N.chars?.size);
  check("  日期格式跟著換", uiLocale() === "zh-CN");
  check("  字典沒收的句子逐字轉成簡體", i18nText("這台機器連不上") === "这台机器连不上", i18nText("這台機器連不上"));
  const hit = Object.keys(dict).find((k) => k.includes("記憶體") && !/\{\d+\}/.test(k));
  check("  字典收的句子用大陸用語（記憶體→内存）", hit && i18nText(hit).includes("内存"), [hit, hit && i18nText(hit)]);

  console.log(ok ? "\n全部通過" : "\n有項目失敗");
  process.exit(ok ? 0 : 1);
})();
