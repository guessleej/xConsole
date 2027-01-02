#!/usr/bin/env python3
"""執行頁、監測、概覽與模型「偶爾會碰到」那幾項的主控台與畫面自我檢查：
- 主控台轉送：換模型帶效能選項、啟動引數預覽帶執行頁選的值、崩潰關閉與恢復一般模式給維運、改用CPU版引擎只給管理員
- 推薦：每種KV精度的分層規劃都先算好，KV改Q8放得下的量跟著變
- 畫面（實際跑前端函式）：下載剩餘時間、KV精度換算、記錄等級上色、實際放法那一行、監測提示
- 畫面守衛（掃原始碼）：效能與穩定、崩潰橫幅與通知、啟動引數語法高亮與填入／恢復、容量尺硬碟段、首選主卡、已安裝卡片
跑法：python3 test_run_page.py（不連外；有node才跑前端函式那一段）
"""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import urllib.error
import urllib.request

TMP = tempfile.mkdtemp(prefix="xc-runpage-")
os.environ["XCONSOLE_HOME"] = TMP
os.environ["HOME"] = TMP
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "agent")]
import recommend as R  # noqa: E402
import xconsole_server as x  # noqa: E402
from http.server import ThreadingHTTPServer  # noqa: E402

OK = True
ST = os.path.join(HERE, "static")


def check(name, cond, detail=""):
    global OK
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"：{detail}" if detail and not cond else ""))
    OK = OK and bool(cond)


x.update_fleet(lambda c: c.__setitem__("nodes", [{"id": "n1", "name": "測試機", "host": "127.0.0.1", "port": 1}]))
x.set_credentials("admin", "runpage-test-pw-1")
srv = ThreadingHTTPServer(("127.0.0.1", 0), x.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_address[1]}"


class Client:
    def __init__(self):
        self.cookie = ""

    def req(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        r = urllib.request.Request(BASE + path, data=data, method=method)
        if data is not None:
            r.add_header("Content-Type", "application/json")
        if self.cookie:
            r.add_header("Cookie", "xconsole=" + self.cookie)
        try:
            resp = urllib.request.urlopen(r, timeout=30)
        except urllib.error.HTTPError as e:
            resp = e
        raw = resp.read()
        sc = resp.headers.get("Set-Cookie") or ""
        if sc.startswith("xconsole="):
            self.cookie = sc.split(";")[0].split("=", 1)[1]
        return resp.status, json.loads(raw or b"{}")


def src(name):
    return open(os.path.join(ST, name), encoding="utf-8").read()


def fn_body(text, start):
    i = text.index(start)
    depth, j = 0, text.index("{", i)
    for k in range(j, len(text)):
        depth += {"{": 1, "}": -1}.get(text[k], 0)
        if depth == 0:
            return text[i:k + 1]
    return text[i:]


def login(username, role=None, admin=None):
    c = Client()
    if role is None:
        c.req("POST", "/api/login", {"username": username, "password": "runpage-test-pw-1"})
        return c
    _, o = admin.req("POST", "/api/users/create", {"username": username, "display": role, "role": role})
    c.req("POST", "/api/login", {"username": username, "password": o["password"]})
    c.req("POST", "/api/account/password", {"old": o["password"], "new": f"{role}-pass-00001"})
    c.req("POST", "/api/login", {"username": username, "password": f"{role}-pass-00001"})
    return c


def server_tests():
    admin = login("admin")
    op = login("op@cloudinfo.com.tw", "operator", admin)
    sent = []
    real = x.call_node
    x.call_node = lambda nid, path, method="GET", body=None, timeout=40: (sent.append((method, path, body)) or (200, {"ok": True}))
    try:
        st, _ = op.req("POST", "/api/node/n1/slot/s1/model", {"engine": "llama", "model": "a/b", "fa": "off", "kv": "q8_0", "spec": "ngram"})
        body = sent[-1][2]
        check("換模型：效能選項（Flash Attention、KV、推測解碼）轉給代理", st == 200 and (body["fa"], body["kv"], body["spec"]) == ("off", "q8_0", "ngram"), body)
        st, _ = op.req("POST", "/api/node/n1/slot/s1/model", {"engine": "llama", "model": "a/b", "vision": False, "mmap": True, "parallel": 4})
        body = sent[-1][2]
        check("換模型：看圖開關、檔案映射、同時請求數也轉給代理", st == 200 and (body["vision"], body["mmap"], body["parallel"]) == (False, True, 4), body)
        op.req("GET", "/api/node/n1/llama/args?model=a%2Fb&ctx=16384&kv=q4_0&fa=auto&spec=mtp")
        path = sent[-1][1]
        check("啟動引數：還沒啟動也照執行頁選的值要一份完整指令", all(k in path for k in ("ctx=16384", "kv=q4_0", "fa=auto", "spec=mtp")), path)
        st, _ = op.req("POST", "/api/node/n1/llama/prefs", {"auto_restart": False})
        check("維運可以開關崩潰自動重啟", st == 200 and sent[-1][1:] == ("/llama/prefs", {"auto_restart": False}), sent[-1])
        st, _ = op.req("POST", "/api/node/n1/llama/safe/reset", {"model": "a/b"})
        check("維運可以恢復一般模式", st == 200 and sent[-1][1] == "/llama/safe/reset", sent[-1])
        st, _ = op.req("POST", "/api/node/n1/llama/params/reset", {"model": "a/b"})
        check("維運可以把一顆模型的啟動設定恢復成預設", st == 200 and sent[-1][1:] == ("/llama/params/reset", {"model": "a/b"}), sent[-1])
        op.req("POST", "/api/node/n1/llama/params/reset", {"all": True, "model": "a/b"})
        check("  也可以一次重設全部", sent[-1][2] == {"all": True}, sent[-1])
        st, _ = op.req("POST", "/api/node/n1/engine/leftover/stop", {"pid": 4321})
        check("維運可以結束殘留的引擎", st == 200 and sent[-1][1:] == ("/engine/leftover/stop", {"pid": 4321}), sent[-1])
        n = len(sent)
        st, _ = op.req("POST", "/api/node/n1/library/table", {"model": "a/b"})
        check("補上Qwen4對照檔（會下載11 GB）只有管理員能做", st == 403 and len(sent) == n, st)
        st, _ = admin.req("POST", "/api/node/n1/library/table", {"model": "a/b"})
        check("  管理員可以", st == 200 and sent[-1][1:] == ("/library/table", {"model": "a/b"}), sent[-1])
        admin.req("POST", "/api/node/n1/library/mmproj", {"model": "a/b", "kind": "mtp"})
        check("補MTP草稿檔：種類轉給代理", sent[-1][2].get("kind") == "mtp", sent[-1])
        admin.req("POST", "/api/node/n1/llama/build", {"min_build": 13067})
        check("安裝引擎：最低版本轉給代理", sent[-1][1:] == ("/llama/build", {"min_build": 13067}), sent[-1])
        n = len(sent)
        st, _ = op.req("POST", "/api/node/n1/engine/accel", {"accel": "vulkan"})
        check("選加速方式：維運不行", st == 403 and len(sent) == n, st)
        st, _ = admin.req("POST", "/api/node/n1/engine/accel", {"accel": "vulkan"})
        check("  管理員可以", st == 200 and sent[-1][1:] == ("/engine/accel", {"accel": "vulkan"}), sent[-1])
        st, _ = op.req("POST", "/api/node/n1/slot/s1/crash/dismiss", {})
        check("維運可以關掉崩潰橫幅", st == 200 and sent[-1][1] == "/slot/s1/crash/dismiss", sent[-1])
        n = len(sent)
        st, _ = op.req("POST", "/api/node/n1/engine/cpu", {})
        check("改用CPU版引擎：維運不行（整台改成只用CPU、重裝引擎是管理員的事）", st == 403 and len(sent) == n, st)
        st, _ = admin.req("POST", "/api/node/n1/engine/cpu", {})
        check("  管理員可以", st == 200 and sent[-1][1] == "/engine/cpu", sent[-1])
        acts = {r.get("action") for r in x.STORE.audit_list(limit=50)}
        check("  寫進稽核（自動重啟開關、改用CPU版、重設、殘留引擎、補對照檔）",
              {"llama.prefs", "engine.cpu", "llama.params_reset", "engine.leftover_stop", "library.table"} <= acts, acts)
        gguf = {"id": "a/b-Q4_K_M", "quant": "Q4_K_M", "size_gib": 12.0, "layers": 40, "kv_full_bpt": 262144, "kv_swa_bpt": 0, "swa_window": 0,
                "ctx_train": 131072, "active_frac": 1.0, "mmproj_gib": 0.9, "mtp_gib": 0.5, "perf": {"kv": "f16"}}
        state = {"pools": {"memory_model": "discrete", "floors": {"vram": 2, "ram": 8}, "gpus": [{"id": "0", "total_gib": 24}],
                           "ram": {"total_gib": 64}}, "chip": {"bandwidth_gbs": 900}}
        x.call_node = lambda nid, path, method="GET", body=None, timeout=40: (200, json.loads(json.dumps(
            state if path == "/state" else {"gguf": [gguf], "hdd": False})))

        def need(q):
            return op.req("GET", "/api/node/n1/llama/plan?model=a%2Fb-Q4_K_M" + q)[1]["plan_kv"]["f16"]["by_ctx"]["8192"]["need_gib"]
        base = need("")
        check("試算：關掉看圖少算看圖元件", round(base - need("&vision=false"), 1) == 0.9, (base, need("&vision=false")))
        check("  用MTP多算草稿檔", round(need("&spec=mtp") - base, 1) == 0.5, need("&spec=mtp"))
        check("  同時4個請求：KV算4份", round(need("&parallel=4") - base, 1) == 6.0, need("&parallel=4"))
        check("  請求數超出範圍：擋下來", op.req("GET", "/api/node/n1/llama/plan?model=a%2Fb-Q4_K_M&parallel=99")[0] == 400)
    finally:
        x.call_node = real


def recommend_tests():
    state = {"pools": {"memory_model": "discrete", "floors": {"vram": 2, "ram": 8},
                       "gpus": [{"id": "0", "total_gib": 24}], "ram": {"total_gib": 64}},
             "chip": {"bandwidth_gbs": 900}}
    m = {"id": "x/m-Q4_K_M", "quant": "Q4_K_M", "size_gib": 12.0, "layers": 40, "kv_full_bpt": 262144, "kv_swa_bpt": 0,
         "swa_window": 0, "ctx_train": 131072, "active_frac": 1.0, "mmproj_gib": 0.9}
    lib = {"gguf": [dict(m), {**m, "id": "x/n-Q4_K_M", "perf": {"kv": "q8_0", "fa": "on"}}], "hdd": False}
    R.plan_installed(state, lib)
    a, b = lib["gguf"]
    check("每種KV精度都先算好（含Flash Attention關掉只量化K）", set(a["plan_kv"]) == set(R.KV_KEYS), list(a["plan_kv"]))
    k16 = a["plan_kv"]["f16"]["by_ctx"]["65536"]["kv_gib"]
    k8 = a["plan_kv"]["q8_0"]["by_ctx"]["65536"]["kv_gib"]
    check("KV改Q8：64K上下文要的KV跟著變小", abs(k8 - round(16 * 34 / 64, 1)) <= 0.1 and k16 == 16.0, (k16, k8))
    l16 = a["plan_kv"]["f16"]["by_ctx"]["65536"]["level"]
    l4 = a["plan_kv"]["q4_0"]["by_ctx"]["65536"]["level"]
    check("  64K用f16放不進顯示卡、改Q4就放得下", l16 != "smooth" and l4 == "smooth", (l16, l4))
    check("已安裝清單的等級照這顆上次用的KV精度", b["plan_by_ctx"]["65536"]["kv_gib"] == b["plan_kv"]["q8_0"]["by_ctx"]["65536"]["kv_gib"]
          and a["plan_by_ctx"]["65536"]["kv_gib"] == k16)
    lib2 = {"gguf": [{**m, "safe_level": 4}], "hdd": False}
    R.plan_installed(state, lib2)
    # 記憶體頻寬沒填：算不出速度，推薦全是「放得下」，首選主卡照樣要有（概覽與模型頁只看這一個）
    dense = {"ctx_train": 131072, "kv_full_bpt": 131072, "kv_swa_bpt": 0, "swa_window": 0, "layers": 40, "active_frac": 1.0, "moe": False}
    cat = [{"repo": f"x/{n}-GGUF", "title": n, "use": "chat", "profile": dense,
            "quants": [{"stem": "m-Q4_K_M", "quant": "Q4_K_M", "size_gib": sz}]} for n, sz in (("a", 8), ("b", 4))]
    nobw = {"pools": {**state["pools"]}, "chip": {"bandwidth_gbs": None}}
    rec = R.recommend(nobw, {"free_gib": 500, "gguf": [], "downloads": []}, cat)
    lv = sorted({x["level"] for x in rec["items"]})
    check("頻寬未知時推薦全是放得下，首選取放得下的第一名", lv == ["ok"] and rec["featured"] == rec["top"][0] == "x/a-GGUF", (lv, rec["featured"], rec["top"]))
    check("兼容模式第4級不載看圖元件：規劃不算它", lib2["gguf"][0]["plan"]["need_gib"] < a["plan"]["need_gib"],
          (lib2["gguf"][0]["plan"]["need_gib"], a["plan"]["need_gib"]))


JS_PRELUDE = """
const S = { runLib: null };
const el = (t, c, txt) => ({ tag: t, className: c || "", textContent: txt || "", children: [],
  append(...k) { this.children.push(...k); }, appendChild(k) { this.children.push(k); return k; } });
const fmt = (n, d = 1) => (n === null || n === undefined || Number.isNaN(n)) ? "—" : Number(n).toFixed(d);
const uiLocale = () => "zh-TW";
const document = { createTextNode: (t) => ({ text: t }) };
"""


def js_tests():
    node = shutil.which("node")
    if not node:
        print("[略過]沒有node，不跑前端函式（原始碼守衛照跑）")
        return
    pages, app = src("pages.js"), src("app.js")
    funcs = "\n".join([
        "const SIDE = { basalt: {}, magnitude: {}, mlx: {} };", re.search(r"const isSide = [^\n]*", app).group(0),
        re.search(r"const KV_FACTOR = [^\n]*", pages).group(0),
        re.search(r"const effKv = [^\n]*", pages).group(0),
        re.search(r"const effFa = [^\n]*", pages).group(0),
        re.search(r"const kvKeyOf = [^\n]*", pages).group(0),
        re.search(r"const kvFactorOf = [^\n]*", pages).group(0),
        re.search(r"const KV_LABEL = [^\n]*", pages).group(0),
        re.search(r"const faText = [^\n]*", pages).group(0),
        re.search(r"const fmtDur = [^\n]*", pages).group(0),
        src("highlight.js"),
        re.search(r"const LOG_TS = [^\n]*", pages).group(0),
        fn_body(pages, "function logLevel("), fn_body(pages, "function actualText("), fn_body(pages, "function monTips("),
        re.search(r"const fmtSpeed = [^\n]*", app).group(0),
        fn_body(app, "function etaText("), fn_body(app, "function dlDetail("),
    ])
    probe = JS_PRELUDE + funcs + """
const out = {
  eta: [etaText(null), etaText(30), etaText(600), etaText(7200)],
  dl: dlDetail({ state: "running", done: 512 * 1048576, total: 10 * 1073741824, speed_bps: 20 * 1048576, eta_sec: 500, file_index: 1, file_count: 3 }),
  dlDone: dlDetail({ state: "done", done: 1073741824, total: 1073741824, speed_bps: 0 }),
  key: [kvKeyOf({}, { kv: "q8_0", fa: "auto" }), kvKeyOf({}, { kv: "q8_0", fa: "off" }), kvKeyOf({ safe_level: 1 }, { kv: "q4_0", fa: "on" })],
  fac: [kvFactorOf({}, { kv: "q8_0", fa: "on" }), kvFactorOf({}, { kv: "q8_0", fa: "off" }), kvFactorOf({ safe_level: 1 }, { kv: "q4_0" })],
  lv: [logLevel("0.01.000.000 E bad"), logLevel("0.01.000.000 W hmm"), logLevel("0.01.000.000 I ok"), logLevel("[xConsole]引擎結束"),
       logLevel("error: failed to load")],
  actAuto: actualText({ kind: "llama", actual: {}, perf: { fa: "auto", kv: "f16" } }),
  dur: [fmtDur(5), fmtDur(125)],
  hl: HL.tokens("llama-server -m /m/x-v1.5-Q4.gguf -t 8", "sh").filter((t) => t[0] === "num").map((t) => t[1]),
  act: actualText({ kind: "llama", actual: { gpu_layers: 30, total_layers: 33, ctx: 32768 }, perf: { fa: "on", kv: "q8_0", spec: "mtp", level: 2 } }),
  tips: monTips({ gpus: [{ id: "0", total_gib: 24, used_gib: 23.5, use: 2, temp: 88 }], ram: { total_gib: 64, used_gib: 63 },
                  slots: [{ busy: true, cpu_pct: 80 }] }),
  calm: monTips({ gpus: [{ id: "0", total_gib: 24, used_gib: 10, use: 60, temp: 60 }], ram: { total_gib: 64, used_gib: 20 }, slots: [] }),
};
console.log(JSON.stringify(out));
"""
    f = os.path.join(TMP, "probe.js")
    with open(f, "w", encoding="utf-8") as fh:
        fh.write(probe)
    p = subprocess.run([node, f], capture_output=True, text=True, timeout=60)
    if p.returncode != 0:
        check("前端函式跑得起來", False, p.stderr[-800:])
        return
    o = json.loads(p.stdout)
    check("下載剩餘時間：不到1分鐘、幾分鐘、幾小時", o["eta"] == ["", "剩不到1分鐘", "剩約10分鐘", "剩約2.0小時"], o["eta"])
    check("下載進度：不到1 GiB用MB、速度、剩餘時間、第幾個檔", o["dl"] == "512 MB / 10.0 GiB・每秒20.0 MB・剩約9分鐘・第2／3個檔", o["dl"])
    check("  下完了不顯示速度與剩餘時間", "每秒" not in o["dlDone"] and "剩" not in o["dlDone"], o["dlDone"])
    check("KV精度換成規劃的鍵：Flash Attention關掉只量化K、兼容模式強制f16", o["key"] == ["q8_0", "q8_0/k", "f16"], o["key"])
    check("KV精度的倍數跟代理、推薦同一組", abs(o["fac"][0] - 34 / 64) < 1e-9 and abs(o["fac"][1] - (34 / 64 + 1) / 2) < 1e-9 and o["fac"][2] == 1, o["fac"])
    check("執行日誌：錯誤紅、警告黃、xConsole的提示藍", o["lv"] == ["lv-e", "lv-w", "", "lv-x", "lv-e"], o["lv"])
    check("執行中的實際放法：層數、上下文、效能選項、兼容等級", all(t in o["act"] for t in ("顯示卡上30/33層", "上下文32K", "KV Q8", "MTP", "兼容模式第2級")), o["act"])
    check("Flash Attention沒選過不帶-fa：照實寫「自動」", "Flash Attention 自動" in o["actAuto"], o["actAuto"])
    check("載入時間中文與數字之間不加空格", o["dur"] == ["5秒", "2分5秒"], o["dur"])
    check("指令高亮：只有獨立的數字上色，v1.5這種檔名裡的不算", o["hl"] == ["8"], o["hl"])
    check("監測提示：顯示記憶體快滿、系統記憶體快滿、太熱、沒用上顯示卡", len(o["tips"]) == 4 and "快滿" in o["tips"][0], o["tips"])
    check("  一切正常時不提示", o["calm"] == [], o["calm"])


def guard_tests():
    pages, app, chat, css, hl = src("pages.js"), src("app.js"), src("chat.js"), src("style.css"), src("highlight.js")
    perf = fn_body(pages, "function perfBox(")
    check("執行頁：效能與穩定有Flash Attention、KV三種精度、推測解碼、崩潰自動重啟", all(t in perf for t in (
        '"Flash Attention"', '"q8_0"', '"q4_0"', '"f16"', "推測解碼加速", "崩潰自動重啟", "/llama/prefs")))
    check("  推測解碼只對支援的模型顯示", "const modes = m.spec_modes || [];" in perf and "if (modes.length)" in perf)
    check("  兼容模式記住的等級寫出來，給「恢復一般模式」", "恢復一般模式" in perf and "/llama/safe/reset" in perf)
    start = fn_body(pages, "async function startModel(")
    check("啟動時帶效能選項；失敗給一鍵修復", "kv: st.kv" in start and "spec: st.spec" in start and "S.runFail = {" in start
          and "fixButtons(n, fail, fixed)" in fn_body(pages, "function failPanel("))
    fixb = fn_body(pages, "function fixButtons(")
    check("  修復按鈕：更新推理引擎、重新安裝、改用CPU版引擎", all(t in fixb for t in ("更新推理引擎", "重新安裝推理引擎", "改用CPU版引擎")))
    check("  改用CPU版引擎先講清楚再做", "/engine/cpu" in fn_body(pages, "function useCpuEngine(") and "modal(" in fn_body(pages, "function useCpuEngine("))
    run = fn_body(pages, "async function viewRun(")
    check("換上下文或KV精度都用新的每token大小重算分層", "planAt(m, st)" in run and "key = kvKeyOf(m, st)" in fn_body(pages, "function planAt(")
          and "kvFactorOf(m, st)" in fn_body(pages, "function drawSettings("))
    args = fn_body(pages, "function launchArgsBox(")
    check("完整啟動指令不必先啟動、有語法高亮", "HL.paint(pre, x.cmd" in args and "還沒啟動" in args and 'q.set("ctx"' in args)
    check("  自訂參數框有「填入目前全部參數」與「恢復自動」、標「已自訂」", "填入目前全部參數" in args and "恢復自動" in args and "已自訂" in args)
    check("  上面的設定一改：沿用同一區（展開狀態、打到一半的自訂引數都留著），只重抓指令",
          "st.argsBox" in args and "box.refresh()" in args and "return box.d;" in args)
    check("  存檔或恢復自動後重抓完整指令", "me.refresh();" in fn_body(args, "const put = async"))
    check("  效能與穩定、高階兩區一次只展開一區（頁面不超過兩屏）", 'setAttribute("name", "run-more")' in args and 'setAttribute("name", "run-more")' in perf)
    check("  兼容模式鎖住的KV與推測解碼按鈕看得出不能按", ".run-kv button:disabled" in css and ".run-spec button:disabled" in css)
    check("  命令列旗標另外上色", '"attr"' in hl and "--?[A-Za-z]" in hl)
    check("執行日誌依等級上色（只接新增的行）", "add.forEach((ln) => pre.appendChild(logLine(ln)))" in fn_body(pages, "function runLogBox(")
          and ".log-ln.lv-e" in css and ".log-ln.lv-w" in css)
    sb = fn_body(pages, "function statusBar(")
    check("執行中卡：實際放進顯示卡的層數與載入後的警告", "actualText(s)" in sb and "s.actual_warn" in sb)
    pc = fn_body(pages, "function progressCard(")
    check("載入卡：讀取速度與偏慢的原因", "r.read_mbps" in pc and "r.hint" in pc)
    check("崩潰：全站更新時通知、對話頁橫幅與一鍵重啟", "crashNotify();" in fn_body(app, "async function refresh(")
          and "crash-holder" in chat and "syncCrashBanner();" in chat and "重新啟動模型" in fn_body(pages, "function crashBanners("))
    cn = fn_body(pages, "function crashNotify(")
    check("  只通知開著頁面時發生的崩潰：每台第一次讀到的當成看過，不靠瀏覽器存的紀錄",
          "CRASH_BASE" in cn and "if (!first) toast(" in cn and "localStorage" not in cn)
    check("  橫幅沒變不重畫（不抖）", "holder.dataset.sig === sig" in fn_body(pages, "function syncCrashBanner("))
    check("引擎與顯示卡不配：概覽與執行頁都提醒", "engineWarnBox(n)" in fn_body(pages, "function viewHome(") and "engineWarnBox(n)" in run)
    mon = fn_body(pages, "function viewMonitor(")
    check("監測：每個模型的CPU、執行中快滿的提示、讀不到的原因", '"CPU"' in mon and "monTips(lv)" in mon and "g.why" in mon and "lv.gpu_note" in mon)
    check("  CPU與記憶體每2秒只改文字", 'querySelector(\'[data-k="cpu"]\')' in mon and "a.textContent !== cpuT" in mon)
    tier = fn_body(app, "function tierBar(")
    check("容量尺：最右邊有硬碟段", "硬碟・兜底" in tier and "TIER_DISK_PCT" in tier and "rec.store?.free_gib" in fn_body(app, "function hwCard("))
    check("  窄到放不下標籤的段只留數字、標籤放提示", "ResizeObserver" in tier and '"tight"' in tier and ".tier-seg.tight b" in css)
    head_b = re.search(r"\.mon-head b \{([^}]*)\}", css)
    check("監測卡標題不被數值擠成一字一行：標題不換行、太長截成刪節號，數值不縮",
          bool(head_b) and "white-space: nowrap" in head_b.group(1) and "text-overflow: ellipsis" in head_b.group(1)
          and ".mon-head .mon-v { flex: none; white-space: nowrap; }" in css)
    check("偵測不到顯示卡：給管理員「手動指定」", "有顯示卡？手動指定" in fn_body(app, "function hwCard(") and "openMachineSettings" in fn_body(app, "function hwCard("))
    check("  首選主卡概覽與推薦分頁同一個來源", "|| top[0]" not in fn_body(app, "function recTop(")
          and "rec.items.find((x) => x.repo === rec.featured)" in fn_body(app, "function recList("))
    check("推薦：概覽與推薦分頁都有首選主卡", "recFeatured(" in fn_body(app, "function recTop(") and "recFeatured(" in fn_body(app, "function recList(")
          and all(t in fn_body(app, "function recFeatured(") for t in ("預計速度", "放在哪", "量化", "首選")))
    arch = fn_body(app, "function archText(")
    check("已安裝卡片：層數、幾個專家選幾個或稠密、單檔或分片", all(t in arch for t in ("層", "專家選", "稠密", "單檔", "個分片")))
    inst = fn_body(app, "function libInstalledCard(")
    check("  剛匯入的標出來並捲過去", "剛匯入" in inst and "m.just_imported" in inst and "scrollIntoView" in inst
          and "S.justImportedAt = Date.now()" in fn_body(app, "function libUploadCard("))
    check("下載紀錄：速度、剩餘時間、第幾個檔", "dlDetail(j)" in fn_body(app, "function libJobsCard("))
    check("含輸入欄位的視窗都不准點背景關（改用CPU版引擎的確認框沒有輸入欄位）", "hasInput" not in fn_body(pages, "function useCpuEngine("))


def main():
    server_tests()
    recommend_tests()
    js_tests()
    guard_tests()
    print("\n全部通過" if OK else "\n有項目失敗")
    srv.shutdown()
    sys.exit(0 if OK else 1)


if __name__ == "__main__":
    main()
