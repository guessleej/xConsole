#!/usr/bin/env python3
"""前端守衛測試：純掃原始碼，防兩個踩過的坑回來。

1. 含輸入欄位的彈窗不准點背景關閉（欄位內拖曳選字、滑鼠在窗外放開，整張表單就蒸發）。
2. Enter 送出要擋中文輸入法組字（注音選字的 Enter 不能被當成送出）。
3. 自動更新不准讓畫面抖：定時重畫不播進場動畫、不整頁清空重建（2026-10-22 模型庫每 3 秒、總覽每 15 秒閃一次）。
4. 導覽照使用者動線排（docs/WORKFLOW.md）：頂列最多六個大區，左側把這一區的頁分成編號步驟；
   模型是頂層的一區，不准再藏到某台機器底下（2026-10-25 踩過）。
5. 公開儲存庫不提別家產品的名稱。
跑法：python3 test_ui_guard.py（不需要任何套件）
"""
import os
import re
import sys

_ST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
# 前端分成好幾支：每一支都要守同一套規矩
JS = "\n".join(open(os.path.join(_ST, f), encoding="utf-8").read() for f in sorted(os.listdir(_ST)) if f.endswith(".js"))
OK = True


def check(name, cond, detail=""):
    global OK
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"：{detail}" if detail and not cond else ""))
    OK = OK and bool(cond)


# ---- 1. 彈窗
m = re.search(r"function modal\(\{[^}]*\}\)\s*\{(.*?)\n\}", JS, re.S)
check("modal() 存在", m is not None)
if m:
    body = m.group(1)
    click = re.search(r"(.{0,80})overlay\.addEventListener\(\"click\"", body, re.S)
    check("點背景關閉只在沒有輸入欄位時才掛上", click is not None and "!hasInput" in click.group(1),
          click.group(0) if click else "找不到背景點擊的處理")

bad = []
for call in re.finditer(r"\bmodal\(\{", JS):
    start = call.start()
    depth, i = 0, call.end() - 1
    while i < len(JS):
        if JS[i] == "{":
            depth += 1
        elif JS[i] == "}":
            depth -= 1
            if depth == 0:
                break
        i += 1
    args = JS[start:i]
    before = JS[max(0, start - 1500):start]
    fn_start = before.rfind("\nfunction ")
    before = before[fn_start:] if fn_start >= 0 else before
    builds_input = bool(re.search(r'el\("(input|textarea|select)"\)', args + before))
    if builds_input and "hasInput: true" not in args:
        line = JS[:start].count("\n") + 1
        bad.append(f"第 {line} 行")
check("每個帶輸入欄位的彈窗都設了 hasInput: true", not bad, "、".join(bad))

# ---- 2. 輸入法
g = re.search(r"function imeGuard\(.*?\n\}", JS, re.S)
check("imeGuard() 三重防護都在", g is not None and all(x in g.group(0) for x in
                                                   ("compositionstart", "isComposing", "keyCode === 229")))
raw = [JS[:mm.start()].count("\n") + 1 for mm in re.finditer(r'e\.key\s*===\s*"Enter"', JS)
       if not re.search(r"function imeGuard", JS[max(0, mm.start() - 400):mm.start()])]
check("沒有繞過 imeGuard 自己判斷 Enter 的地方", not raw, f"第 {raw} 行")

# ---- 3. 自動更新不准讓畫面抖
rf = re.search(r"async function refresh\(\)\s*\{(.*?)\n\}", JS, re.S)
check("自動更新走 quietRender()，不直接整頁 render()", rf is not None and "quietRender()" in rf.group(1)
      and not re.search(r"\belse render\(\)", rf.group(1)))
check("進場動畫只在使用者切頁時播：ui-enter 只由 go() 加上，沒有捲動漸入", JS.count('classList.add("ui-enter")') == 1
      and 'classList.add("ui-enter")' in re.search(r"\nfunction go\(.*?\n\}", JS, re.S).group(0)
      and not re.search(r'"rv[ "]| rv[ "]|IntersectionObserver\(.*reveal', JS))
timers = []
for mm in re.finditer(r"set(?:Timeout|Interval)\(", JS):
    seg = JS[mm.end():mm.end() + 200].split("\n")[0]       # 單行計時器：直接在回呼裡整頁重畫就是當初的寫法
    if re.search(r"\bview[A-Z]\w*\(|\brender\(\)", seg):
        timers.append(JS[:mm.start()].count("\n") + 1)
check("計時器回呼裡沒有直接整頁重畫（只更新有變的那一塊）", not timers, f"第 {timers} 行")

# ---- 4. 資訊架構
sh = open(os.path.join(_ST, "shell.js"), encoding="utf-8").read()
ua = re.search(r"function uiAreas\(\) \{.*?\n\}", sh, re.S).group(0)
roles = {r: re.search(pat, ua, re.S).group(1) for r, pat in
         (("使用者", r'role === "user"\) return \[(.*?)\];'), ("維運與檢視", r"if \(!admin\) \{\s*return \[(.*?)\];\n"), ("管理員", r"\n  return \[(.*?)\];"))}
areas = {r: re.findall(r'id: "(\w+)"|(?:^|[\s,])(desk|model|chat|agent|create|set|me)(?=,|$)', re.sub(r"items: \[.*?\]", "", s)) for r, s in roles.items()}
areas = {r: [a or b for a, b in v] for r, v in areas.items()}
check("頂列大區最多六個，個人頁收在頭像選單", all(0 < len([a for a in v if a != "me"]) <= 6 for v in areas.values()), str(areas))
check("管理員照動線排：工作台 → 模型 → 對話 → Agent → 創作 → 設定", areas["管理員"] == ["desk", "model", "chat", "agent", "create", "set"], str(areas["管理員"]))
check("使用者從對話開始，看不到工作台、模型與設定", areas["使用者"] == ["chat", "agent", "create", "me"], str(areas["使用者"]))
check("維運與檢視看不到下載、引擎與系統設定", areas["維運與檢視"][:2] == ["desk", "model"] and not re.search(r'page\("(?:engine|rec|hf|installed|set:(?!groups))', roles["維運與檢視"]), roles["維運與檢視"])
pages_ = set(re.findall(r'^  "?([\w:]+)"?: \{ t: "', sh[sh.index("const PAGES"):sh.index("const page =")], re.M))
placed = set(re.findall(r'page\("([\w:]+)"', sh))
check("每一頁都放進某一區，放進去的都有名稱與說明", pages_ == placed, str(pages_ ^ placed))
tabs_ = re.search(r"const SETTINGS_TABS = \[.*?\n\];", JS, re.S).group(0)
lost = [p for p in pages_ if p.startswith("set:") and f'["{p[4:]}", ' not in tabs_]
check("左側的設定頁都登記在設定分頁裡（沒登記的按了會跳回設定總覽）", not lost, str(lost))
desk_ = re.search(r'\? \[page\("set:overview"\).*?\]\s*:', ua, re.S).group(0)
dt = re.search(r"const DESKTOP_TABS = \[(.*?)\];", JS).group(1)
lost = [k for k in re.findall(r'page\("set:(\w+)"', desk_) if k not in ("overview", "tls") and f'"{k}"' not in dt]
check("桌面版也一樣", not lost, str(lost))
check("設定類的區分成步驟、平常用不到的收進進階", all(s in ua for s in ("裝推理引擎", "下載模型", "啟動模型", "加入機器", "設好安全", "ADVANCED")) and ua.count("setup: true") == 2)
facts = re.search(r"function pageFact\(.*?\n\}", sh, re.S).group(0)
check("步驟的完成與否由真實資料算，還沒讀到不當成沒做", "S.fleet" in facts + sh and "S.libCount" in sh and "讀取中" in sh)
check("左側標題點得動：標題是按鈕", sh.count('el("button", "ui-gh")') == 2 and "goPage(uiSteps(" in sh)

# ---- 4b. 登入失敗要看得出來（2026-11-12 使用者密碼打錯，畫面只有灰色小字「請先登入」，以為沒反應）
lf = re.search(r'\$\("#login-form"\)\.addEventListener\("submit".*?\n\}\);', JS, re.S)
check("登入本身的 401 不當成登入逾時（不改寫成「請先登入」）",
      bool(re.search(r"res\.status === 401 && !opts\.noRelogin", JS)) and lf is not None and "noRelogin: true" in lf.group(0))
le = re.search(r"function loginErrorText\(ex\) \{.*?\n\}", JS, re.S)
check("登入錯誤顯示錯誤碼與剩餘次數", le is not None and all(k in le.group(0) for k in ("錯誤碼 401", "remaining", "錯誤碼 NET", "錯誤碼 ${ex.status}")))
check("登入中按鈕停用，避免以為沒按到", lf is not None and "btn.disabled = true" in lf.group(0))

# ---- 5. 樣式表的大括號要成對：少一個「}」，後面所有規則都會被瀏覽器當成上一個區塊的一部分丟掉
# （2026-11-01 合併衝突時吃掉品牌區 @media 的結尾，畫圖與影片的樣式整段失效，畫面才看得出來）
CSS = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", "style.css"), encoding="utf-8").read()
css = re.sub(r"/\*.*?\*/", "", CSS, flags=re.S)
depth, low = 0, 0
for ch in css:
    depth += (ch == "{") - (ch == "}")
    low = min(low, depth)
check("style.css 的大括號成對", depth == 0 and low == 0, f"結尾深度 {depth}、最低 {low}")
check("登入錯誤是紅底整塊，壓過 .login-card p 的灰色小字", bool(re.search(r"\.login-card \.login-err\s*\{[^}]*background", CSS)))

# ---- 6. 大小一律 GiB：程式算的是 GiB，畫面寫成 GB 會讓同一顆模型在兩頁看起來不一樣大（2026-11-13 現場回報）
JS = "".join(open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "static", f), encoding="utf-8").read()
             for f in ("app.js", "pages.js", "chat.js", "comfy.js", "canvas.js", "lipsync.js", "voice.js", "shell.js", "remake.js", "knowledge.js", "chatmore.js", "math.js"))
gb = re.findall(r"\$\{[^}]*\}\)?\s*GB(?!/s)", JS)
check("畫面上的大小單位一律 GiB（沒有「${…} GB」）", not gb, gb[:5])

# ---- 7. 中國來源一律同一個紅底標籤（清單 #27）：不准再用琥珀色警告或自己另寫文字
chips = [c for c in re.findall(r'el\("span", "chip[^"]*", "中國來源[^"]*"\)', JS) if c != 'el("span", "chip cn", "中國來源")']
check("中國來源標籤一律走 cnChip()，不在各頁自己寫", not chips, chips[:3])
check("cnChip() 是紅底 .chip.cn", "function cnChip()" in JS and bool(re.search(r"\.chip\.cn\s*\{[^}]*background:\s*#b01010", CSS)))
check("群組總覽與群組設定都標中國來源", "g.cn_models" in JS and JS.count("modelChips(") >= 3)

# ---- 公開儲存庫不提別家產品的名稱（程式、註解、文件、翻譯都算）
import subprocess  # noqa: E402
_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# 企業版模組的排列方式（座位圖）：render出錯不能弄壞群組頁；拖曳的處理函式要跟著自動更新換新，否則拖放用到舊資料
lc = re.search(r"function groupLayoutCard\(g, members\) \{.*?\n\}", JS, re.S)
check("群組排列方式：模組的render包在try裡、出錯顯示原因並可切回清單",
      lc is not None and "try {\n    pick.render(box, ctx)" in lc.group(0) and "先改用「清單」" in lc.group(0))
check("  key照模組頁同一條規則驗、同名只收一次", "registerLayout(l) {" in JS and "ENT_LAYOUTS.some((x) => x.key === l.key)" in JS)
sw = re.search(r"const SWAP_HANDLERS = \[(.*?)\];", JS)
check("  自動更新時連拖放的處理函式一起換新", sw is not None and all(f'"{h}"' in sw.group(1) for h in ("ondragstart", "ondragover", "ondrop")))
# swapChanged 留下畫面上的舊元素、只換上新的處理函式：閉包裡抓的是沒掛上畫面的新元素，讀到的永遠是初始值。
# 輸入與變更的處理一律從事件拿值（e.target／e.currentTarget）
closure = []
for f in sorted(os.listdir(_ST)):
    if f.endswith(".js"):
        src = open(os.path.join(_ST, f), encoding="utf-8").read()
        closure += [f"{f}:{src.count(chr(10), 0, m.start()) + 1}" for m in re.finditer(r"\.on(input|change)\s*=\s*(async\s*)?\(\)\s*=>", src)]
check("oninput／onchange 從事件拿值，不讀閉包裡的元素", not closure, f"{len(closure)} 處：{closure[:10]}")

_PG = open(os.path.join(_ST, "pages.js"), encoding="utf-8").read()
check("模型用CPU跑的機器：概覽、執行狀態與分層規劃都不列「0 GiB的顯示卡」", _PG.count("cpuOnlyPools(") == 2 and sh.count("cpuOnlyPools(") == 1,
      (_PG.count("cpuOnlyPools("), sh.count("cpuOnlyPools(")))

_UPD = re.search(r"async function settingsUpdate\(.*?\n\}\n", JS, re.S).group(0) + re.search(r"function updateNoticeModal\(.*?\n\}\n", JS, re.S).group(0)
check("桌面版更新會結束xConsole、停掉模型：「正在跑的模型不受影響」只給伺服器版看",
      _UPD.count("正在跑的模型不受影響") == 2 and len(re.findall(r"desktop \? DESKTOP_UPDATE_NOTE\s*: \"[^\"]*正在跑的模型不受影響", _UPD)) == 2)
check("桌面版的更新頁列安裝檔，不列伺服器版的更新包", "ov.desktop ? r.installer : r.asset" in _UPD and "r.asset." not in _UPD)

_NAME = re.compile("loc[ _-]?" + "model", re.I)
_files = [f for f in subprocess.run(["git", "ls-files"], cwd=_ROOT, capture_output=True, text=True).stdout.splitlines()
          if os.path.isfile(os.path.join(_ROOT, f))]
hits = [f for f in _files if _NAME.search(f)]
for f in _files:
    try:
        if _NAME.search(open(os.path.join(_ROOT, f), encoding="utf-8").read()):
            hits.append(f)
    except (OSError, UnicodeDecodeError):
        pass
check("儲存庫裡沒有別家產品的名稱", _files and not hits, hits[:5])

print("\n全部通過" if OK else "\n有項目失敗")

sys.exit(0 if OK else 1)
