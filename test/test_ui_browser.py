#!/usr/bin/env python3
"""用真的瀏覽器走網頁（Playwright）：另起一個代理與主控台（各自的家目錄與埠，HTTPS 並驗證憑證），
登入後檢查只有在畫面上才看得出來的問題。代理回的資料用 page.route 補上測試要的欄位（模型欄位、API 資訊），
其餘照真的主控台走。不碰正式環境。
跑法：python3 test/test_ui_browser.py（要先 pip install playwright && python -m playwright install chromium）
"""
import json
import os
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time

try:
    from playwright.sync_api import Error as PWError, sync_playwright
except ImportError:
    print("沒有安裝 playwright，略過（pip install playwright && python -m playwright install chromium）")
    sys.exit(0 if os.environ.get("CI") is None else 1)

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
W = tempfile.mkdtemp(prefix="xc-ui-")
AH, CH = os.path.join(W, "agent"), os.path.join(W, "console")
PW = "ui-browser-2026"
OK = True
FETCH_MS = 20000       # 攔下的請求轉給主控台最多等這麼久
EVAL_MS = 30000        # 等頁面裡的非同步函式（refresh、開設定窗）最多這麼久
ROUTE_ERRS = []


# 撐寬整頁的是哪個元素：最裡層、右緣超出視窗又沒被外層裁掉的那個（頂列的分頁本來就在列內捲動，不算）
WIDEST = """(w) => {
  const app = document.getElementById('app');
  const clipped = e => { for (let a = e.parentElement; a && a !== app; a = a.parentElement) if (getComputedStyle(a).overflowX !== 'visible') return true; return false; };
  const wide = [...app.querySelectorAll('*')].filter(e => e.getBoundingClientRect().right > w + 1 && !e.closest('.ui-top') && !clipped(e));
  const e = wide.find(x => ![...x.children].some(c => wide.includes(c)));
  if (!e) return '找不到';
  const cls = typeof e.className === 'string' && e.className ? '.' + e.className.trim().split(/\\s+/).join('.') : '';
  return e.tagName.toLowerCase() + cls + ' ' + (e.textContent || '').trim().slice(0, 60);
}"""


def check(name, cond, detail=""):
    global OK
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"（{detail}）" if detail != "" and not cond else ""))
    OK = OK and bool(cond)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


# 一個開著的 llama.cpp 主腦欄位：清單頁、概覽都靠它
# 模型名故意取長：概覽分層長條上的「現在執行…」標籤最容易把手機版撐寬（BUG-3）
SLOT = {"id": "brain", "role": "主腦", "tier": "一般", "unit": "xconsole-llama-brain", "kind": "llama", "busy": True,
        "model": "Mistral-Medium-3.5-128B-Instruct-UD-Q4_K_XL", "quant": "Q4_K_XL", "config": {"max_context": 32768},
        "port": 18080, "vram_gib": 40, "ram_gib": 0, "vram_exact": True}
INFO = {"slot": "brain", "role": "主腦", "model": "UI-Test-Model", "kind": "llama", "engine": "llama", "port": 18080,
        "public_url": "http://127.0.0.1:18080/v1", "default_url": "http://127.0.0.1:18080/v1", "public_url_custom": False,
        "model_name": "ui-test-model-q4", "online": True, "status": 200, "served": [], "max_context": 32768,
        "api_key_set": False, "dialects": ["openai"], "editable": True, "last_test": None, "run": None}


def start():
    ap, cp = free_port(), free_port()
    os.makedirs(AH)
    os.makedirs(CH)
    aenv = {**os.environ, "XCONSOLE_HOME": AH, "XCONSOLE_AGENT_PORT": str(ap), "XCONSOLE_SUPERVISOR": "1"}
    agent = subprocess.Popen([sys.executable, os.path.join(ROOT, "agent", "xconsole_agent.py"), "--home", AH], env=aenv,
                             stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    cert = os.path.join(AH, ".xconsole", "agent-cert.pem")
    for _ in range(150):
        if os.path.exists(cert) and os.path.exists(os.path.join(AH, ".xconsole", "token")):
            try:
                cx = ssl.create_default_context(cafile=cert)
                cx.minimum_version = ssl.TLSVersion.TLSv1_2
                cx.wrap_socket(socket.create_connection(("127.0.0.1", ap), 1), server_hostname="127.0.0.1").close()
                break
            except Exception:  # noqa: BLE001
                pass
        time.sleep(0.2)
    token = open(os.path.join(AH, ".xconsole", "token")).read().strip()
    cenv = {**os.environ, "XCONSOLE_PORT": str(cp)}
    srv = os.path.join(ROOT, "console", "xconsole_server.py")
    subprocess.run([sys.executable, srv, "--home", CH, "--set-credentials"], input=f"admin\n{PW}\n".encode(), env=cenv,
                   check=True, capture_output=True)
    fp = os.path.join(CH, ".xconsole", "fleet.json")
    cfg = json.load(open(fp))
    cfg["nodes"] = [{"id": "local", "name": "本機", "host": "127.0.0.1", "agent_port": ap, "token": token}]
    cfg.setdefault("tls", {})["hostnames"] = ["127.0.0.1"]
    json.dump(cfg, open(fp, "w"))
    os.makedirs(os.path.join(CH, ".xconsole", "trust"), exist_ok=True)
    shutil.copy(cert, os.path.join(CH, ".xconsole", "trust", "local.pem"))
    console = subprocess.Popen([sys.executable, srv, "--home", CH], env=cenv, stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    for _ in range(150):
        try:
            ssl.get_server_certificate(("127.0.0.1", cp), timeout=1)
            break
        except Exception:  # noqa: BLE001
            time.sleep(0.2)
    return agent, console, f"https://127.0.0.1:{cp}"


def _give_up(route, exc):
    """改寫失敗就照原樣放行：處理函式丟出例外時請求永遠等不到回應，頁面輪詢一次就多卡一筆。"""
    ROUTE_ERRS.append(f"{route.request.url.split('/api/', 1)[-1]}：{str(exc).splitlines()[0][:100]}")
    try:
        route.fallback()
    except PWError:
        pass                            # 已經被處理（取消攔截的瞬間）或頁面已關：沒有要放行的了


def patched(edit):
    """包成 route 處理函式：拿主控台真的回應，交給 edit 改內容再回給頁面。"""
    def handler(route):
        try:
            r = route.fetch(timeout=FETCH_MS)
            data = r.json()
            edit(data)
            route.fulfill(response=r, body=json.dumps(data), headers={**r.headers, "content-type": "application/json"})
        except (PWError, ValueError) as exc:
            _give_up(route, exc)
    return handler


def canned(body):
    """直接回固定的 JSON，不經主控台。"""
    def handler(route):
        try:
            route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
        except PWError as exc:
            _give_up(route, exc)
    return handler


FLEET = {"slot": SLOT}   # /api/fleet 要補上的主腦欄位；換內容改這裡，不重掛處理函式（頁面一直在輪詢，重掛會撞上進行中的請求）


def _add_slot(data):
    for n in data.get("nodes") or []:
        st = n.setdefault("state", {}) or {}
        n["state"] = st
        n["online"] = n.get("online") and not FLEET.get("offline")
        st["slots"] = [FLEET["slot"]] + [s for s in st.get("slots") or [] if s.get("id") != "brain"]


with_slot = patched(_add_slot)


def settle(pg, js):
    """跑頁面裡會回 Promise 的運算式並等它完成；page.evaluate 本身不會逾時，請求卡住時測試會一直掛著。"""
    return pg.evaluate(f"([what, ms]) => Promise.race([{js}, new Promise((_, no) => "
                       "setTimeout(() => no(new Error(what + '：' + ms + '毫秒內沒完成')), ms))])", [js, EVAL_MS])


def login(pg, base):
    pg.goto(base + "/")
    pg.locator("#un").fill("admin")
    pg.locator("#pw").fill(PW)
    pg.locator(".login-submit").click()
    pg.wait_for_selector("#nav button", state="attached", timeout=30000)


def test_cn_label(pg):
    """清單 #27：正在執行的模型是中國來源，欄位卡上要有紅底的來源標籤（國家・廠商）。"""
    FLEET["slot"] = dict(SLOT, model="Qwen3-8B-Instruct", cn_origin=True)
    try:
        settle(pg, "refresh().then(() => go('node:local'))")
        pg.wait_for_selector(".chip.cn", timeout=8000)
        got = pg.evaluate("(() => { const c = document.querySelector('.chip.cn'); return [c.textContent, getComputedStyle(c).backgroundColor]; })()")
    except Exception as e:  # noqa: BLE001
        got = str(e)[:120]
    finally:
        FLEET["slot"] = SLOT
    check("中國來源：欄位卡上是紅底標籤，寫出國家與廠商（例：中國・阿里巴巴）",
          isinstance(got, list) and got[0].startswith("中國") and got[1] == "rgb(176, 16, 16)", got)
    settle(pg, "refresh()")


def test_resume_note(pg):
    """被卸載的模型：執行頁說明會自動開回來，旁邊有按鈕可以取消（送出的是停止）；看門狗停掉的沒有這顆按鈕。"""
    lib = canned({"gguf": [{"id": "m1", "name": "UI-Test-Model", "quant": "Q4_K_M", "size_gib": 4, "layers": 32, "in_use": "brain"}]})
    sent, done = [], canned({"ok": True})

    def stop(route):
        sent.append(route.request.url.rsplit("/", 1)[-1])
        done(route)
    pg.route("**/api/node/*/library", lib)
    pg.route("**/api/node/*/slot/brain/*", stop)
    keep = pg.locator("button:has-text('不要自動開回來')")
    got = {}
    try:
        for resume in (False, True):
            FLEET["slot"] = dict(SLOT, busy=False, state="inactive", watchdog={"message": "先把這個模型卸載了", "resume": resume})
            settle(pg, "refresh().then(() => { go('home'); go('run'); })")
            pg.wait_for_selector(".note.warn:has-text('先把這個模型卸載了')", timeout=8000)
            got[resume] = keep.count()
        if os.environ.get("XC_SHOT"):
            pg.screenshot(path=os.environ["XC_SHOT"])
        keep.click()
        pg.wait_for_timeout(500)
    except Exception as e:  # noqa: BLE001
        got["錯誤"] = str(e)[:160]
    finally:
        FLEET["slot"] = SLOT
        pg.unroute("**/api/node/*/library")
        pg.unroute("**/api/node/*/slot/brain/*")
    check("會自動開回來的模型：執行頁有「不要自動開回來」，不會自動開的沒有", got == {False: 0, True: 1}, got)
    check("  按下去送出停止", sent == ["stop"], sent)
    settle(pg, "refresh()")


def test_api_list(pg):
    """BUG-1：清單頁打精簡版 apiinfo（不算執行設定），回來之後表格要出現模型名稱。"""
    asked, reply = [], canned(INFO)

    def info(route):
        asked.append(route.request.url)
        reply(route)
    pg.route("**/api/node/*/apiinfo/brain**", info)
    try:
        pg.evaluate("go('apis')")
        pg.wait_for_selector("table.api-table td:has-text('ui-test-model-q4')", timeout=5000)
        shown = True
    except Exception:  # noqa: BLE001
        shown = False
    finally:
        pg.unroute("**/api/node/*/apiinfo/brain**")
    check("API 串接清單：apiinfo 回來後表格出現模型名稱", shown)
    check("  清單頁打的是精簡版（/brief，不算執行設定）", asked and all(u.endswith("/brief") for u in asked), asked)


def all_pages(pg):
    """這個角色看得到的每一頁（左側與頭像選單裡的都算）。"""
    return pg.evaluate("uiAreas().flatMap((a) => a.items.map((p) => p.id))")


def test_mobile_width(ctx, base):
    """BUG-3：390 與 360 寬逐頁檢查，整頁不准比視窗寬（不准出現橫向捲動）。"""
    for w in (390, 360):
        pg = ctx.new_page()
        pg.set_viewport_size({"width": w, "height": 800})
        pg.route("**/api/fleet", with_slot)
        pg.route("**/api/node/*/apiinfo/brain**", canned(INFO))
        pg.goto(base + "/")
        pg.wait_for_selector("#nav button", state="attached", timeout=30000)
        bad = []
        for v in all_pages(pg) + ["api:local:brain"]:
            pg.evaluate("(v) => v.startsWith('api:') ? go(v) : goPage(v)", v)
            pg.wait_for_timeout(900)
            sw = pg.evaluate("document.documentElement.scrollWidth")
            if sw > w:
                bad.append(f"{v}={sw}（{pg.evaluate(WIDEST, w)}）")
        check(f"手機 {w} 寬：每一頁都不比視窗寬", not bad, "、".join(bad))
        pg.close()


def test_desktop_toggle(pg):
    """BUG-4：這台不能操作桌面時，「操作電腦」核取方塊要停用，不是只用橘字說明。"""
    def no_desktop(data):
        data["desktop"] = {"how": None, "why": "這台沒有圖形桌面（沒有 X11 或 Wayland 工作階段）"}
        data.setdefault("settings", {})["desktop_enabled"] = False
    pg.route("**/api/node/local/machine", patched(no_desktop))
    try:
        settle(pg, "openMachineSettings('local')")
        box = pg.locator(".modal label.check-row:has-text('操作這台的桌面') input[type=checkbox]")
        box.wait_for(state="attached", timeout=15000)
        check("不能操作桌面：「操作電腦」核取方塊停用", box.is_disabled())
        pg.locator(".modal .x, .modal button:has-text('取消')").first.click()
    finally:
        pg.unroute("**/api/node/local/machine")


def test_home_quiet(pg):
    """BUG-8：工作台每 15 秒自動更新時，頁首不准整塊換新，只換有變的數字。"""
    pg.evaluate("go('home')")
    pg.wait_for_selector("#pagehead .ui-tile", timeout=15000)
    pg.wait_for_selector("#main section.card.hw", timeout=15000)
    pg.wait_for_timeout(1500)
    # 用 JS 屬性做記號，不用 data-*：屬性會改到 outerHTML，比對時就被當成有變
    pg.evaluate("""() => { for (const s of ['#pagehead h1', '#pagehead .ui-tile', '#ui-acts button', '#main section.card.hw'])
                             document.querySelector(s).__keep = 1; }""")
    settle(pg, "refresh()")
    pg.wait_for_timeout(1500)
    kept = pg.evaluate("() => [!!document.querySelector('#pagehead h1').__keep, !!document.querySelector('#pagehead .ui-tile').__keep,"
                       " document.querySelectorAll('#pagehead h1').length, document.querySelector('#live').hidden, !document.querySelector('#main').classList.contains('ui-enter')]")
    check("工作台自動更新：標題與數字磚原封不動", kept[:3] == [True, True, 1], kept)
    check("  自動更新本身成功（不是重畫出錯被吞掉）", kept[3], kept)
    check("  自動更新不播進場動畫", kept[4], kept)
    # 有變的數字要真的換上去：把「現在執行」改成別顆再更新一次
    SLOT["model"] = "Changed-Model-For-Test"
    settle(pg, "refresh()")
    pg.wait_for_timeout(1500)
    shown = pg.evaluate("() => [document.querySelector('#pagehead').textContent, !!document.querySelector('#pagehead .ui-tile').__keep]")
    SLOT["model"] = "Mistral-Medium-3.5-128B-Instruct-UD-Q4_K_XL"
    check("  有變的數字會換上去，磚照樣不動", "Changed-Model-For-Test" in shown[0] and shown[1], shown)
    # 留下來的元素要換上新的事件處理（改名按鈕抓著當時的機器資料，留舊的會用到改名前的名稱）
    pg.evaluate("() => { window.__fn = document.querySelector('#ui-acts button').onclick; }")
    settle(pg, "refresh()")
    pg.wait_for_timeout(1500)
    st = pg.evaluate("""() => { const b = document.querySelector('#ui-acts button');
                                return [!!b.__keep, b.onclick !== window.__fn, !!document.querySelector('#main section.card.hw').__keep]; }""")
    check("  留下來的按鈕換上新的 onclick（不會用到過期的資料）", st[0] and st[1], st)


def test_shell(pg):
    """左側編號步驟、收合、搜尋、通知、上一頁：每一樣點了都要有反應。"""
    pg.evaluate("goPage('mhome')")
    pg.wait_for_selector("#rail-list .ui-gh", timeout=10000)
    dead = pg.evaluate("""async () => { const bad = [];
      for (const g of [...document.querySelectorAll('#rail-list .ui-gh')].filter((b) => !b.textContent.includes('進階'))) {
        g.click(); await new Promise((r) => setTimeout(r, 300));
        if (!g.parentElement.querySelector('.ui-link[aria-current]')) bad.push(g.textContent); }
      return bad; }""")
    check("左側每個步驟標題點了都會到那一步的頁", not dead, dead)
    pg.evaluate("goPage('run')")
    pg.evaluate("goPage('set:users')")
    pg.wait_for_timeout(500)
    pg.go_back()
    pg.wait_for_timeout(800)
    check("瀏覽器的上一頁會回到前一頁", pg.evaluate("pageOf()") == "run", pg.evaluate("pageOf()"))
    pg.locator("#rail-fold").click()
    narrow = pg.evaluate("document.querySelector('.ui-rail').getBoundingClientRect().width")
    pg.locator("#rail-fold").click()
    check("左側可以收成只剩圖示，再按一次展開", narrow <= 60 and pg.evaluate("document.querySelector('.ui-rail').getBoundingClientRect().width") > 200, narrow)
    pg.keyboard.press("Control+k")
    pg.locator(".ui-cmd input").fill("憑證")
    pg.keyboard.press("Enter")
    pg.wait_for_timeout(800)
    check("搜尋頁面：打「憑證」按Enter就到憑證頁", pg.evaluate("pageOf()") == "set:tls", pg.evaluate("pageOf()"))
    pg.locator("#bell").click()
    check("通知點得開", pg.locator("#bell-menu").is_visible())
    pg.keyboard.press("Escape")
    check("  按Esc收起來", not pg.locator("#bell-menu").is_visible())


def test_swap(pg):
    """自動更新換畫面的底層：只有屬性變的元素也要換成新的。"""
    # 只有屬性變（例：分層長條的寬度）、子元素結構一樣：屬性要跟著換
    got = pg.evaluate("""() => { const a = el('div', 'x'); a.appendChild(el('span', null, '1')); a.style.flex = '1 1 0';
                                 document.body.appendChild(a);
                                 const b = el('div', 'x'); b.appendChild(el('span', null, '2')); b.style.flex = '5 1 0';
                                 a.style.display = b.style.display = 'flex'; swapChanged(a, b);
                                 const r = [a.isConnected, getComputedStyle(a).flexGrow === '5', a.textContent]; a.remove(); return r; }""")
    check("  只有屬性變：留著的元素屬性也換成新的", got == [True, True, "2"], got)


def _bs(mid, name, gib, rows, **kw):
    """一顆 .basalt 模型；rows：(上下文, 放得下, 顯示記憶體, 系統記憶體, 搬出去的量)。"""
    plan = [dict(zip(("ctx", "ok", "vram_gib", "ram_gib", "spill_gib"), r)) for r in rows]
    return {"engine": "basalt", "id": mid, "file": mid, "name": name, "quant": "NVFP4", "size_gib": gib, "load_gib": gib, "about": "測試用",
            "ctx_train": 262144, "kv_options": ["fp8", "fp16"], "plans": {"fp8": plan, "fp16": plan}, "vision": True, "cn_origin": False,
            "downloaded": False, "job": None, **kw}


def test_side_engines(pg):
    """Magnitude與MLX：Magnitude列電腦裡已有的GGUF、不能用的寫原因；MLX只在蘋果晶片的Mac出現、能查清單以外的模型；照選的引擎與長度送出。"""
    def plans(*rows):
        return {"f16": [dict(zip(("ctx", "ok", "vram_gib", "ram_gib", "spill_gib"), (*r, 0.0))) for r in rows]}

    def gguf(mid, name, mag):
        return {"engine": "llama", "id": mid, "path": f"/m/{mid}.gguf", "folder": "m", "name": name, "quant": "Q4_K_M", "size_gib": 1.1, "arch": "lfm3", "ctx_train": 65536,
                "shards": 1, "in_use": None, "plan": {"level": "smooth", "ctx": 32768, "split": {"gpu": 2, "ram": 1, "disk": 0}}, "magnitude": mag}
    can = gguf("good", "LFM3 1.7B", {"ok": True, "reason": "", "plans": plans((8192, True, 2.5, 1.0), (32768, True, 3.0, 1.0), (65536, False, 99, 1.0)), "load_sec": None})
    cannot = gguf("odd", "Phi 3", {"ok": False, "reason": "Magnitude還不支援phi3這種模型，請改用llama.cpp"})
    mlx = {"engine": "mlx", "id": "mlx-community--granite", "repo": "mlx-community/granite", "name": "Granite 4.0 H 1B", "by": "美國・IBM", "license": "Apache-2.0", "about": "先拿它試",
           "size_gib": 0.8, "complete": True, "ctx_train": 131072, "arch": "granite", "plans": plans((8192, True, 2.3, 1.0), (32768, True, 2.5, 1.0)), "listed": True, "job": None}
    small = dict(mlx, id="mlx-community--smol", repo="mlx-community/smol", name="SmolLM3 3B", complete=False, plans=None, fits=True)
    base = {"support": {"ok": True, "reason": "", "alternative": ""}, "installed": {"tag": "1.0.0"}, "latest": "1.0.0", "update": False, "root": "/m", "free_gib": 500,
            "install": {"state": "none", "pct": None, "log_tail": []}}
    state = {"magnitude": dict(base), "mlx": dict(base, models=[mlx, small])}
    on = {"magnitude": None, "mlx": "0.32.2", "mlx_ok": True}
    sent, got, run = [], [], {}

    def lib(data):
        data["gguf"], data["mlx"] = [can, cannot], [mlx]

    def engines(data):
        _add_slot(data)
        for n in data["nodes"]:
            n["state"].setdefault("engine", {}).update(on)
            n["state"]["slots"] = [{**s, **run} if s["id"] == "brain" else s for s in n["state"]["slots"]]

    def start(route):
        sent.append(route.request.post_data_json)
        canned({"ok": True, "model": "x", "ctx": 8192, "warnings": []})(route)

    def checked(route):
        got.append(route.request.post_data_json)
        canned({"repo": "mlx-community/other", "id": "x", "name": "other", "size_gib": 2.0, "license": None, "check": {"ok": False, "reason": "這一版還不支援這種模型"},
                "plans": plans((8192, True, 2.3, 1.0))})(route)

    def shot(name, **kw):
        if os.environ.get("XC_SHOTS"):
            pg.screenshot(path=os.path.join(os.environ["XC_SHOTS"], name + ".png"), **kw)

    def sent_one():
        for _ in range(50):
            if sent:
                return sent.pop()
            pg.wait_for_timeout(100)
        return {}
    routes = {"library": patched(lib), "slot/brain/model": start, "mlx/check": checked, "mlx/download": canned({"ok": True}),
              **{k: patched(lambda d, k=k: (d.clear(), d.update(state[k]))) for k in state}}
    for k, f in routes.items():
        pg.route(f"**/api/node/local/{k}", f)
    pg.route("**/api/fleet", patched(engines))
    try:
        settle(pg, "refresh().then(() => go('run'))")
        tab = pg.locator(".run-eng button", has_text="Magnitude")
        tab.wait_for(timeout=10000)
        check("  執行頁有Magnitude與MLX兩個分頁", tab.count() == 1 and pg.locator(".run-eng button", has_text="MLX").count() == 1)
        tab.click()
        pg.wait_for_selector(".run-noeng:has-text('不必重新下載')", timeout=10000)
        check("  還沒安裝引擎時只請人安裝，不給按了一定失敗的啟動", pg.locator(".run-go").count() == 0)
        on["magnitude"] = "0.3.60"
        settle(pg, "refresh().then(() => { S.runEng = 'magnitude'; viewRun(); })")
        pg.wait_for_selector(".run-go", timeout=10000)
        opts = pg.locator(".run-model option").all_inner_texts()
        check("  Magnitude只列它跑得起來的GGUF", len(opts) == 1 and "LFM3" in opts[0], opts)
        check("  第一次啟動先講要等很久", pg.locator(".run-grid .note.warn", has_text="5分鐘以上").count() == 1)
        pg.locator(".run-ctx button", has_text="8K").click()
        shot("magnitude-run", full_page=True)
        pg.locator(".run-go", has_text="啟動模型").click()
        b = sent_one()
        check("  照選的引擎與長度送出，不帶別的引擎的設定", {k: b.get(k) for k in ("engine", "model", "ctx")} == {"engine": "magnitude", "model": "good", "ctx": 8192}
              and not b.keys() & {"kv", "vision", "fa", "spec"}, b)
        pg.evaluate("openSide('local', 'magnitude')")
        pg.wait_for_selector(".modal .api-table tbody tr", timeout=10000)
        row = pg.locator(".modal tbody tr", has_text="Phi 3")
        check("  不能用的模型寫原因、沒有執行鈕", "phi3" in row.inner_text() and row.locator("button:visible").count() == 0)
        shot("magnitude-engine")
        pg.evaluate("document.querySelector('.overlay')?.remove()")
        pg.evaluate("openSide('local', 'mlx')")
        pg.wait_for_selector(".modal tbody tr:has-text('SmolLM3')", timeout=10000)
        row = pg.locator(".modal tbody tr", has_text="Granite")
        check("  MLX清單標國家・廠商與授權", "美國・IBM" in row.inner_text() and "Apache-2.0" in row.inner_text(), row.inner_text())
        pg.locator(".modal summary").click()
        box = pg.locator(".modal .search-row input")
        box.fill("https://huggingface.co/mlx-community/other")
        box.dispatch_event("compositionstart")
        box.press("Enter")
        pg.wait_for_timeout(300)
        check("  選字的Enter不會送出", not got, got)
        box.dispatch_event("compositionend")
        box.press("Enter")
        pg.wait_for_selector(".modal .note.bad:has-text('不支援')", timeout=10000)
        check("  貼網址也查得到；不能用的說原因、不給下載", got == [{"repo": "mlx-community/other"}] and pg.locator(".modal details button:visible").count() == 1, got)
        check("  沒標授權的提醒先確認", pg.locator(".modal", has_text="沒有標授權").count() == 1)
        shot("mlx-engine")
        pg.locator(".overlay").click(position={"x": 3, "y": 3})
        check("  有輸入欄位的視窗點背景不會關", pg.locator(".modal").count() == 1)
        state["mlx"]["models"][1] = dict(small, job={"id": "a", "state": "running", "done": 30, "total": 100, "error": None})
        pg.evaluate("window.__row = document.querySelector('.modal tbody tr:last-child')")
        pg.locator(".modal tbody tr", has_text="SmolLM3").locator("button", has_text="下載").click()
        pg.wait_for_selector(".modal tbody tr:last-child:has-text('30%')", timeout=10000)
        check("  下載進度只換字，打到一半的名稱還在", pg.evaluate("window.__row.isConnected") and box.input_value() != "")
        pg.evaluate("document.querySelector('.overlay')?.remove()")
        pg.locator(".run-eng button", has_text="MLX").click()
        pg.wait_for_selector(".run-eng [aria-current]:has-text('MLX')", timeout=10000)
        pg.wait_for_selector(".run-go", timeout=10000)
        shot("mlx-run", full_page=True)
        pg.locator(".run-go", has_text="啟動模型").click()
        b = sent_one()
        check("  MLX模型送出正確的引擎與模型", (b.get("engine"), b.get("model")) == ("mlx", "mlx-community--granite"), b)
        mlx["in_use"] = "brain"
        run.update(kind="mlx", model="Granite 4.0 H 1B", unit="xc-brain-mlx.service", busy=True, ok=True, active=True, state="active")
        settle(pg, "(S.libCount = { local: { at: Date.now(), count: 0 } }, refresh().then(() => { S.runEng = 'mlx'; viewRun(); }))")
        pg.wait_for_selector(".run-model option:has-text('（執行中）')", state="attached", timeout=10000)
        check("  MLX執行中：可以停止，不再說要安裝引擎", pg.locator("button:visible", has_text="停止模型").count() > 0 and pg.locator(".run-noeng").count() == 0)
        step = pg.evaluate("uiSteps(uiAreas().find((a) => a.id === 'model')).filter((s) => s.n && s.n < 4).map((s) => s.state)")
        check("  左側步驟馬上跟著變，不必等下一次更新", step == ["done"] * 3, step)
        on["mlx_ok"] = False
        settle(pg, "refresh().then(() => viewRun())")
        check("  不是蘋果晶片的機器看不到MLX", pg.locator(".run-eng button", has_text="MLX").count() == 0)
    finally:
        for k in routes:
            pg.unroute(f"**/api/node/local/{k}")
        pg.unroute("**/api/fleet")
        pg.route("**/api/fleet", with_slot)
        pg.evaluate("localStorage.removeItem('xc-run-eng:local')")


def test_strata(pg):
    """Strata：先選家族再選大小（同名的大小不會混在一起）、自己的檔案、有新版時一鍵更新；執行頁關區網、選長度照選的送出。"""
    def size(fam, model, note=None, rec=False):
        return {"family": fam, "model": model, "ram_gib": 24, "download_gib": 20, "recommended": rec, "free": "Uncensored" in model, "note": note, "pagefile": None}
    info = {"ram_gib": 64, "vram_gib": 24, "pick": ["qwen", "IQ3_S"], "tag": "v0.2.48", "root": "/models/strata", "free_gib": 900, "context": 131072,
            "os": "linux", "vision": "gpu", "install": {"state": "none"}, "own_files": ["/models/mine/My-Glimmer.gguf"],
            "slots": [{"id": "brain", "kind": "strata", "model": "舊模型", "ok": True}],
            "updates": [{"slot": "brain", "from": "v0.2.29", "to": "v0.2.48", "active": True}],
            "families": [{"id": "qwen", "title": "Qwen3.8-Flash-Next", "vendor": "阿里巴巴", "cn_origin": True, "about": "原版", "gpu_note": None},
                         {"id": "glimmer", "title": "Muse-Glimmer 1.5 30B", "vendor": "Meta", "cn_origin": False, "about": "可看圖", "gpu_note": None}],
            "sizes": [size("qwen", "IQ3_S", rec=True), size("qwen", "UD-Q4_K_XL", note="放不下"), size("glimmer", "UD-Q4_K_XL"), size("glimmer", "Uncensored-Q4")]}
    sent, swapped = [], []

    def take(route):
        sent.append((route.request.url.rsplit("/strata/", 1)[1], route.request.post_data_json))
        canned({"ok": True})(route)

    def either(route):
        return take(route) if route.request.method == "POST" else canned(info)(route)

    def swap(route):
        swapped.append(route.request.post_data_json)
        canned({"ok": True, "model": "Muse-Glimmer"})(route)

    def lib(data):
        data["strata"] = [{"id": "strata:glimmer", "engine": "strata", "name": "Muse-Glimmer", "quant": "UD-Q4_K_XL", "size_gib": 20, "ready": True, "vendor": "Meta",
                           "cn_origin": False, "pack": "/p/glimmer.json", "native": "/m/glimmer.gguf", "in_use": None, "plan": {"level": "smooth"}}]
    pg.route("**/api/node/local/library", patched(lib))
    pg.route("**/api/node/local/strata/install", either)
    pg.route("**/api/node/local/strata/update", take)
    pg.route("**/api/node/local/strata/install/progress", canned({"state": "running", "phase": "下載模型與引擎", "log_tail": []}))
    pg.route("**/api/node/local/slot/brain/model", swap)
    pg.route("**/api/fleet", patched(_add_slot))
    try:
        settle(pg, "refresh().then(() => go('run'))")
        pg.locator(".run-eng button", has_text="Strata").click()
        pg.wait_for_selector(".run-top:has-text('有新版 v0.2.48')", timeout=10000)
        check("  執行頁講得出有新版，按鈕變成更新", pg.locator(".run-top button", has_text="更新Strata").count() == 1)
        pg.locator(".run-ctx button", has_text="64K").click()
        pg.locator(".switch-row", has_text="區網存取").locator("input").uncheck()
        shot(pg, "strata-run")
        pg.locator(".run-go", has_text="啟動模型").click()
        for _ in range(50):
            if swapped:
                break
            pg.wait_for_timeout(100)
        want = {"native": "/m/glimmer.gguf", "ctx": 65536, "lan": False}
        check("  長度與區網存取照選的送出", swapped and {k: swapped[0].get(k) for k in want} == want, swapped)
        pg.evaluate("document.querySelector('.modal-bg, .overlay')?.remove()")
        pg.evaluate("openStrataInstall('local')")
        fam = pg.locator(".modal select").nth(0)
        fam.wait_for(timeout=10000)
        check("  家族標得出國家與廠商", "美國・Meta" in fam.inner_text() and "中國・阿里巴巴" in fam.inner_text(), fam.inner_text())
        check("  預設選推薦的大小", pg.locator(".modal select").nth(1).input_value() == "IQ3_S")
        fam.select_option("glimmer")
        check("  沒有拒答限制的版本另外一組", pg.locator(".modal optgroup").evaluate_all("g => g.map((x) => x.label)") == ["這台放得下", "放得下、但沒有拒答限制的版本"])
        shot(pg, "strata-install")
        pg.locator(".modal .actions button", has_text="開始安裝").click()
        pg.wait_for_selector(".modal .note:has-text('安裝中')", timeout=10000)
        check("  同名的大小送出時帶對家族", sent and (sent[0][1].get("family"), sent[0][1].get("model")) == ("glimmer", "UD-Q4_K_XL"), sent)
        sent.clear()
        pg.evaluate("document.querySelector('.modal-bg, .overlay')?.remove()")
        pg.evaluate("openStrataInstall('local')")
        pg.locator(".modal .tabbar button", has_text="用自己的檔案").click()
        pg.locator(".modal .actions button", has_text="開始安裝").click()
        check("  沒填檔案就不送出", not sent, sent)
        pg.locator(".modal select:visible").first.select_option("/models/mine/My-Glimmer.gguf")
        shot(pg, "strata-own")
        pg.locator(".modal .actions button", has_text="開始安裝").click()
        pg.wait_for_selector(".modal .note:has-text('安裝中')", timeout=10000)
        check("  自己的檔案只送路徑與名稱", sent and sent[0][1].get("path") == "/models/mine/My-Glimmer.gguf" and "family" not in sent[0][1], sent)
        sent.clear()
        pg.evaluate("document.querySelector('.modal-bg, .overlay')?.remove()")
        pg.evaluate("openStrataInstall('local')")
        pg.locator(".modal button", has_text="更新Strata").click()
        pg.wait_for_timeout(300)
        check("  一鍵更新送對欄位", sent == [("update", {"slot": "brain"})], sent)
    finally:
        for p in ("library", "strata/install", "strata/update", "strata/install/progress", "slot/brain/model"):
            pg.unroute(f"**/api/node/local/{p}")
        pg.unroute("**/api/fleet")
        pg.route("**/api/fleet", with_slot)
        pg.evaluate("localStorage.removeItem('xc-run-eng:local')")
        pg.reload()
        pg.wait_for_selector("#nav button", state="attached", timeout=30000)


def shot(pg, name):
    if os.environ.get("XC_SHOTS"):
        pg.wait_for_timeout(900)               # 進場動畫播完再拍
        pg.screenshot(path=os.path.join(os.environ["XC_SHOTS"], name + ".png"), full_page=True)


def test_basalt(pg):
    """Basalt：執行頁切引擎、只列跑得起來的模型、選長度與看圖後照選的啟動；引擎視窗講清楚能不能用、進度只換文字。"""
    good = _bs("good.basalt", "測得動", 17.2, [(32768, True, 19, 2, 0), (65536, True, 20, 2, 0), (262144, False, 31, 2, 0)], downloaded=True)
    big = _bs("big.basalt", "太大顆", 99, [(8192, False, 99, 2, 0)], downloaded=True)
    state = {"support": {"ok": True, "variant": "basalt", "gpus": [], "reason": "", "alternative": "", "experimental": False},
             "installed": {"tag": "v0.12.0", "variant": "basalt"}, "latest": "v0.12.0", "update": False, "root": "/models/basalt", "free_gib": 500,
             "models": [good, dict(big, downloaded=False)], "install": {"state": "none", "pct": None, "log_tail": []}}
    sent = []

    def lib(data):
        data["basalt"] = [good, big]

    def start(route):
        sent.append(route.request.post_data_json)
        canned({"ok": True, "model": "測得動", "ctx": 65536, "warnings": []})(route)

    def engine_on(data):
        _add_slot(data)
        for n in data["nodes"]:
            n["state"].setdefault("engine", {})["basalt"] = "v0.12.0"
    basalt = patched(lambda d: (d.clear(), d.update(state)))
    pg.route("**/api/node/local/library", patched(lib))
    pg.route("**/api/node/local/basalt", basalt)
    pg.route("**/api/node/local/slot/brain/model", start)
    pg.route("**/api/fleet", patched(engine_on))
    try:
        settle(pg, "refresh().then(() => go('run'))")
        pg.locator(".run-eng button", has_text="Basalt").click()
        pg.wait_for_selector(".run-eng [aria-current]:has-text('Basalt')", timeout=10000)
        check("  執行頁切到Basalt：只列跑得起來的，放不下的說有幾顆", pg.locator(".run-model option").all_inner_texts().__len__() == 1
              and pg.locator(".run-top", has_text="另有1顆").count() == 1)
        pg.locator(".run-ctx button", has_text="64K").click()
        check("  放不下的長度按不下去", pg.locator(".run-ctx button", has_text="256K").is_disabled())
        pg.locator(".switch-row", has_text="看圖").locator("input").uncheck()
        if os.environ.get("XC_SHOTS"):
            pg.screenshot(path=os.path.join(os.environ["XC_SHOTS"], "basalt-run.png"), full_page=True)
        pg.locator(".run-go", has_text="啟動模型").click()
        for _ in range(50):
            if sent:
                break
            pg.wait_for_timeout(100)
        want = {"engine": "basalt", "model": "good.basalt", "ctx": 65536, "kv": "fp8", "vision": False}
        check("  照選的引擎、長度、精度、看圖送出", sent and {k: sent[0].get(k) for k in want} == want, sent)
        pg.evaluate("openSide('local', 'basalt')")
        pg.wait_for_selector(".modal .api-table tbody tr", timeout=10000)
        row = pg.locator(".modal tbody tr", has_text="太大顆")
        check("  引擎視窗列出能下載的模型與放不放得下", row.locator("td").nth(2).inner_text() == "放不下" and row.locator("button").inner_text() == "下載")
        if os.environ.get("XC_SHOTS"):
            pg.screenshot(path=os.path.join(os.environ["XC_SHOTS"], "basalt-engine.png"))
        # 進度更新時同一列、同一個按鈕留著，只換字
        state["models"][1] = dict(state["models"][1], job={"id": "a", "state": "running", "done": 30, "total": 100, "error": None})
        pg.evaluate("window.__row = document.querySelector('.modal tbody tr:last-child')")
        pg.route("**/api/node/local/basalt/download", canned({"ok": True}))
        row.locator("button").click()
        pg.wait_for_selector(".modal tbody tr:last-child:has-text('30%')", timeout=10000)
        check("  下載進度只換字，不重畫整列", pg.evaluate("window.__row.isConnected"))
        pg.evaluate("document.querySelector('.modal-bg, .overlay')?.remove()")
        state["support"] = {"ok": False, "variant": None, "gpus": [], "reason": "這台沒有偵測到", "alternative": "用llama.cpp", "experimental": False}
        pg.evaluate("openSide('local', 'basalt')")
        pg.wait_for_selector(".modal .note.warn:has-text('用不了')", timeout=10000)
        check("  用不了時講原因、也說還能怎麼做", "用llama.cpp" in pg.locator(".modal .note.warn").first.inner_text())
    finally:
        pg.unroute("**/api/node/local/library")
        pg.unroute("**/api/node/local/basalt")
        pg.unroute("**/api/node/local/basalt/download")
        pg.unroute("**/api/node/local/slot/brain/model")
        pg.unroute("**/api/fleet")
        pg.route("**/api/fleet", with_slot)
        pg.evaluate("localStorage.removeItem('xc-run-eng:local')")
        pg.reload()
        pg.wait_for_selector("#nav button", state="attached", timeout=30000)


UNTRANSLATED = """() => { const out = new Set();
  const w = document.createTreeWalker(document.querySelector('#app'), NodeFilter.SHOW_TEXT);
  let n; while ((n = w.nextNode())) {
    // 管理者取的名稱（機器「本機」、欄位「主腦」）是資料，照設計不翻；推薦清單與首選主卡的模型說明另案決定
    const t = n.nodeValue.replace(/本機|主腦/g, '').trim();
    if (!t || !/[\u3400-\u9fff]/.test(t)) continue;
    if (typeof I18N !== 'undefined' && I18N.data && I18N.data.has(t)) continue;   // 伺服器回的資料（金鑰名稱等），照設計不翻
    const p = n.parentElement;
    if (!p || p.closest(I18N_SKIP) || p.closest('[hidden]') || p.closest('.rec-row, .rec-list, .rec-meta') || !p.offsetParent) continue;
    out.add(t.slice(0, 60)); }
  return [...out]; }"""


def test_run_options(pg):
    """執行頁：三種模型分組、看圖與同時請求數會重算占用、啟動失敗的原因與修復放最上面、修好後用同樣的設定重新載入。"""
    def plan(need):
        row = {"level": "smooth", "tok_s": 30, "place": "全部放進顯示卡", "need_gib": need, "split": {"gpu": need, "ram": need, "disk": 0},   # 跑測試的機器不一定有顯示卡：兩列都有數字，少一列也看得到
               "cpu_moe": 0, "kv_gib": 1, "ctx": 32768}
        return {k: {"plan": row, "by_ctx": {"32768": row}} for k in ("f16", "q8_0", "q4_0", "q8_0/k", "q4_0/k")}
    model = {"engine": "llama", "id": "org--see/see-Q4_K_M", "name": "會看圖的模型", "quant": "Q4_K_M", "size_gib": 9, "layers": 40,
             "ctx_train": 1048576, "kv_full_bpt": 22528, "kv_swa_bpt": 0, "mmproj_gib": 1.1, "vision": True, "spec_modes": ["mtp", "ngram"],
             "speed_by_spec": {"off": 20.0, "mtp": 26.5}, "perf": {"kv": "f16"}, "plan": plan(12)["f16"]["plan"], "plan_kv": plan(12)}
    lib = {"gguf": [model, {**model, "id": "org--b/b-Q8_0", "name": "另一顆模型", "mmproj_gib": 0, "mtp_missing": True, "spec_modes": []}],
           "strata": [], "basalt": [], "safe_levels": {}, "problems": [
               {"name": "me--tune/tune-Q4", "code": "qwen4_table", "size_gib": 10.7, "missing": "少了Qwen4共用的對照檔"}]}
    sent, plans = [], []

    def start(route):
        sent.append(json.loads(route.request.post_data))
        if len(sent) == 1:
            route.fulfill(status=500, content_type="application/json", body=json.dumps({
                "error": "會看圖的模型載不起來：這台的推理引擎太舊，不認得這顆模型", "reason": "arch", "fix": ["update_engine", "reset_params"],
                "engine_min": 13068, "detail": "error loading model architecture", "leftover": [{"pid": 4321, "name": "llama-server", "ram_gib": 6.5}]}))
        else:
            canned({"ok": True, "model": "會看圖的模型"})(route)

    def take_plan(route):
        plans.append(route.request.url)
        canned({"plan_kv": plan(99)})(route)

    def keep(what):
        def handler(route):
            sent.append((what, json.loads(route.request.post_data or "{}")))
            canned({"ok": True, "reused": True})(route)
        return handler
    FLEET["slot"] = dict(SLOT, busy=False, state="inactive")
    routes = {"**/api/node/local/library": canned(lib), "**/api/node/local/llama/plan?*": take_plan, "**/api/node/local/slot/brain/model": start,
              "**/api/node/local/sd/recommend": canned({"models": [{"id": "z", "title": "Z-Image", "kind": "image", "ready": True, "size_gib": 9}],
                                                         "items": [], "sd_cli": "/x"}),
              "**/api/node/local/library/table": keep("table"), "**/api/node/local/llama/params/reset": keep("reset"),
              "**/api/node/local/engine/leftover/stop": keep("stop")}
    for url, fn in routes.items():
        pg.route(url, fn)
    try:
        settle(pg, "refresh().then(() => { S.sdRec = {}; localStorage.setItem('xc-run-eng:local', 'llama'); go('home'); go('run'); })")
        pg.wait_for_selector(".run-model optgroup[label='畫圖模型']", state="attached", timeout=8000)
        check("執行頁：語言與畫圖模型分組列在同一個選單", pg.locator(".run-model optgroup").evaluate_all("g => g.map(x => x.label)") == ["語言模型", "畫圖模型"])
        pg.locator(".run-model").select_option("sd:z")
        check("  選畫圖模型：說明不用先啟動，給前往畫圖頁的按鈕", pg.locator(".run-sd button").inner_text() == "用這顆畫圖" and not pg.locator(".run-go").is_visible())
        pg.locator(".run-model").select_option(model["id"])
        check("  換回語言模型：設定回來", pg.locator(".run-go").first.is_visible() and pg.locator(".run-sd").count() == 0)
        check("  上下文選得到1M", pg.locator(".run-ctx button", has_text="1M").count() == 1)
        shot(pg, "run-options")
        before = pg.locator(".plan-row.gpu").inner_text() if pg.locator(".plan-row.gpu").count() else ""
        pg.locator(".switch-row", has_text="看圖").locator("input").click()
        pg.wait_for_function("() => document.querySelector('.run-grid').textContent.includes('99')", timeout=8000)
        check("  關掉看圖：向主控台重算占用", "vision=false" in plans[-1], (before[:40], plans[-1:]))
        off = "() => [...document.querySelectorAll('.switch-row')].some(r => r.textContent.includes('看圖') && !r.querySelector('input').checked)"
        pg.evaluate("document.querySelector('.run-grid').dataset.old = '1'")
        FLEET["slot"] = dict(SLOT, busy=True)
        settle(pg, "refresh()")
        pg.wait_for_selector(".run-grid:not([data-old])", timeout=8000)
        check("  欄位狀態變了重畫：剛才關掉的看圖還是關的", pg.evaluate(off))
        FLEET["offline"] = True
        settle(pg, "refresh()")
        pg.wait_for_selector("#main .note.warn:has-text('連不上')", timeout=8000)
        FLEET.update(offline=False, slot=dict(SLOT, busy=False, state="inactive"))
        settle(pg, "refresh()")
        pg.wait_for_selector(".run-grid", timeout=8000)
        check("  機器恢復連線：這一頁自己畫回來，改過的設定還在", pg.evaluate(off))
        pg.locator(".run-perf > summary").click()
        perf = pg.locator(".run-perf").inner_text()
        check("  推測解碼只列這台實測的速度，不寫預估倍數", "MTP 26.5 tok/s" in perf and "1.3" not in perf and "倍；" not in perf, perf[:200])
        pg.locator(".run-par button", has_text="4").first.click()
        shot(pg, "run-perf-open")
        pg.locator(".run-go").first.click()
        pg.wait_for_selector(".run-fail", timeout=10000)
        body = sent[0]
        check("  啟動帶看圖、同時請求數與檔案映射", (body["vision"], body["parallel"], body["mmap"]) == (False, 4, False), body)
        box = pg.locator(".run-fail")
        top = pg.evaluate("() => document.querySelector('.run-fail').getBoundingClientRect().top < document.querySelector('.run-grid').getBoundingClientRect().top")
        text = box.inner_text()
        check("  啟動失敗：原因與修復按鈕在設定上面", top and "引擎太舊" in text and "更新推理引擎" in text and "恢復預設參數" in text, text[:200])
        shot(pg, "run-fail")
        check("  失敗後剛才選的設定還在", not pg.locator(".switch-row", has_text="看圖").locator("input").is_checked())
        box.get_by_role("button", name="結束它").click()
        pg.wait_for_selector(".run-fail button:has-text('重新載入模型')", timeout=8000)
        check("  結束殘留的引擎之後，按鈕變成「重新載入模型」", sent[1] == ("stop", {"pid": 4321}), sent[1:])
        pg.locator(".run-fail button", has_text="重新載入模型").click()
        pg.wait_for_function("() => !document.querySelector('.run-fail')", timeout=10000)
        check("  重新載入：用剛才選的同一組設定", (sent[2]["vision"], sent[2]["parallel"]) == (False, 4), sent[2])
        pg.locator("button", has_text="補上對照檔").first.click()
        pg.wait_for_timeout(600)
        check("  缺共用對照檔：一鍵補上", sent[-1] == ("table", {"model": "me--tune/tune-Q4"}), sent[-1])
        FLEET["slot"] = dict(SLOT, caps=["文字"])
        pg.route("**/api/node/local/engine/leftover", canned({"items": [{"pid": 77, "name": "llama-server", "ram_gib": 3}]}))
        pg.route("**/api/node/local/live", canned({"cpu": {"usage": 5}, "ram": {"used_gib": 8, "total_gib": 64}, "gpus": [], "slots": [
            {"id": "brain", "role": "主腦", "model": "M", "busy": True, "state": "active", "cpu_pct": 1, "ram_gib": 2, "active": {"busy": 2, "slots": 4}}]}))
        settle(pg, "refresh().then(() => go('monitor'))")
        pg.wait_for_selector("text=沒關乾淨的推理引擎", timeout=8000)
        pg.wait_for_function("() => document.querySelector('[data-k=act]')?.textContent === '2 / 4'", timeout=8000)
        check("監測頁：進行中的對話數與沒關乾淨的引擎都看得到", True)
        shot(pg, "monitor-active")
    except Exception as e:  # noqa: BLE001
        check("執行頁的新選項走得完", False, str(e)[:300])
    finally:
        FLEET["offline"] = False
        for url in (*routes, "**/api/node/local/engine/leftover", "**/api/node/local/live"):
            pg.unroute(url)
        FLEET["slot"] = SLOT
        settle(pg, "(S.sdRec = {}, S.runPick = null, refresh())")


def test_gateway_ui(pg):
    """加密入口：在 API 串接頁產生金鑰（完整金鑰只顯示一次）、清單出現、撤銷；單格頁有加密網址、直連開關、範例切換。"""
    pg.route("**/api/node/*/apiinfo/brain**", canned(INFO))
    try:
        _gateway_steps(pg)
    finally:
        pg.unroute("**/api/node/*/apiinfo/brain**")


def _gateway_steps(pg):
    pg.evaluate("go('apis')")
    pg.wait_for_selector("h2:has-text('加密入口與金鑰')", timeout=10000)
    url = pg.locator(".copyrow .v").first.text_content()
    check("API 串接頁最上面是加密入口：https 網址、/v1 結尾", url.startswith("https://") and url.endswith("/v1"), url)
    pg.locator("button:has-text('產生金鑰')").click()
    pg.locator(".modal input").first.fill("瀏覽器測試 王老師")
    pg.locator(".modal button:has-text('產生')").click()
    pg.wait_for_selector(".modal h3:has-text('新的金鑰')", timeout=10000)
    key = pg.locator(".modal .copyrow .v").nth(2).text_content()
    check("  產生金鑰：彈窗顯示完整金鑰一次", key.startswith("xck_") and len(key) == 47, key)
    pg.locator(".overlay").click(position={"x": 5, "y": 5})
    check("  點到背景不會關掉只顯示一次的金鑰", pg.locator(".modal").count() == 1)
    pg.locator(".modal button:has-text('關閉')").click()
    pg.wait_for_selector("td:has-text('瀏覽器測試 王老師')", timeout=10000)
    row = pg.locator("tr:has(td:has-text('瀏覽器測試 王老師'))")
    check("  清單出現這把：使用中、只顯示開頭", "使用中" in row.text_content() and key not in pg.content() and key[:8] in row.text_content())
    pg.evaluate("go('api:local:brain')")
    pg.wait_for_selector("h2:has-text('明文直連')", timeout=10000)
    pg.locator(".tabbar button:has-text('curl')").click()
    check("  單格頁的範例直接帶入剛產生的金鑰", key in pg.locator("pre.code").text_content())
    pg.evaluate("go('apis')")
    pg.wait_for_selector("tr:has(td:has-text('瀏覽器測試 王老師'))", timeout=10000)
    row = pg.locator("tr:has(td:has-text('瀏覽器測試 王老師'))")
    row.locator("button:has-text('撤銷')").click()
    pg.locator(".modal button.danger:has-text('撤銷')").click()
    pg.wait_for_selector("tr:has(td:has-text('瀏覽器測試 王老師')) td:has-text('已撤銷')", timeout=10000)
    check("  撤銷後狀態變成已撤銷、不再有撤銷按鈕",
          pg.locator("tr:has(td:has-text('瀏覽器測試 王老師')) button:has-text('撤銷')").count() == 0)
    pg.evaluate("go('api:local:brain')")
    pg.wait_for_selector("h2:has-text('明文直連')", timeout=10000)
    txt = pg.locator("#main").text_content()
    check("單格頁：加密入口網址（建議）與直連網址都在", "加密入口網址（建議）" in txt and "直連網址" in txt)
    check("  有「改成只走加密入口」按鈕", pg.locator("button:has-text('改成只走加密入口')").count() == 1)
    check("  直連本來沒金鑰、又沒有能用這格的個別金鑰：按鈕停用並說明要先發金鑰",
          pg.locator("button:has-text('改成只走加密入口')").is_disabled() and "還沒有任何一把能用這一格" in txt)
    code = pg.locator("pre.code").text_content()
    check("  撤銷之後範例不再帶入那把金鑰", key not in code and "<貼上金鑰>" in code, code[-200:])
    pg.evaluate("S.apiTab = 'copilot'")
    check("  工具設定範例預設用加密入口的網址", url in code, code[:120])
    pg.locator("button:has-text('直連')").first.click()
    pg.wait_for_selector("h2:has-text('明文直連')", timeout=10000)
    check("  切到直連：範例換成直連網址", INFO["public_url"] in pg.locator("pre.code").text_content())
    pg.evaluate("S.apiMode = 'gw'")


def test_user_journey(pg, base):
    """多帳號：管理員在設定頁新增帳號拿到一次性密碼；使用者第一次登入只能改密碼，
    之後只看得到對話、Agent、創作與自己的帳號，沒有管理員的按鈕，也不會打到被擋的 API。"""
    pg.evaluate("() => { S.settingsTab = 'users'; go('settings'); }")
    pg.wait_for_selector("#pagehead h1:has-text('使用者帳號')", timeout=10000)
    pg.locator("button:has-text('新增帳號')").click()
    pg.locator(".modal input").nth(0).fill("s1101")
    pg.locator(".modal input").nth(1).fill("王小明")
    pg.locator(".modal button:has-text('新增')").click()
    pg.wait_for_selector(".modal h3:has-text('一次性密碼')", timeout=10000)
    otp = pg.locator(".modal td.mono").first.text_content()
    check("管理員新增帳號：彈窗顯示 16 碼一次性密碼", len(otp) == 16, otp)
    pg.locator(".modal button:has-text('取消')").click()
    check("  清單出現這個帳號，狀態是等他第一次登入改密碼", "等他第一次登入改密碼" in pg.locator("tr:has(td:has-text('s1101'))").text_content())

    u = pg.context.browser.new_context(ignore_https_errors=True, viewport={"width": 1440, "height": 900}, locale="zh-TW").new_page()
    blocked, errs = [], []
    u.on("response", lambda r: blocked.append(r.url) if r.status == 403 and "/agent/folders" not in r.url else None)
    u.on("pageerror", lambda e: errs.append(str(e)))
    u.route("**/api/fleet", with_slot)
    u.goto(base + "/")
    u.locator("#un").fill("s1101")
    u.locator("#pw").fill(otp)
    u.locator(".login-submit").click()
    u.wait_for_selector("h2:has-text('變更密碼')", timeout=15000)
    check("使用者第一次登入：只看到改密碼，導覽列是空的", u.locator("#nav button").count() == 0)
    ins = u.locator("#main input[type=password]")
    ins.nth(0).fill(otp)
    ins.nth(1).fill("student-pass-2026")
    ins.nth(2).fill("student-pass-2026")
    u.locator("#main button:has-text('變更密碼')").click()
    u.wait_for_selector("#login:not([hidden])", timeout=10000)
    u.locator("#un").fill("s1101")
    u.locator("#pw").fill("student-pass-2026")
    u.locator(".login-submit").click()
    u.wait_for_selector("#nav button", state="attached", timeout=15000)
    nav = [b.text_content() for b in u.locator("#nav button").all()]
    check("  改完密碼重新登入：頂列只有使用者用得到的三區", nav == ["對話", "Agent", "創作"], nav)
    u.locator("#who").click()
    mine = [b.text_content() for b in u.locator("#who-pages button").all()]
    check("  API 金鑰與我的帳號在頭像選單裡", mine == ["API 金鑰", "我的帳號"], mine)
    u.keyboard.press("Escape")
    for v in all_pages(u):
        u.evaluate("(v) => goPage(v)", v)
        u.wait_for_timeout(1200)
    txt = u.locator("#app").text_content()
    check("  沒有管理員的按鈕（操作電腦、下載模型、修改網址）",
          not any(t in txt for t in ("操作電腦", "下載畫圖模型", "修改網址")))
    check("  每一頁走完沒有打到被擋的 API", not blocked, blocked[:5])
    check("  沒有 JavaScript 錯誤", not errs, errs[:3])
    u.context.close()


def test_english(ctx, base):
    """BUG-9：英文介面下，工作台、模型與設定各頁不准留下介面中文（資料除外）。"""
    pg = ctx.new_page()
    pg.add_init_script("try { localStorage.setItem('xconsole-lang', 'en') } catch (e) {}")
    pg.route("**/api/fleet", with_slot)
    pg.goto(base + "/")
    pg.wait_for_selector("#nav button", state="attached", timeout=30000)
    left = {}
    pg.route("**/api/node/*/apiinfo/brain**", canned(INFO))
    for v in ["home", "monitor", "mhome", "run", "apis", "api:local:brain", "slots", "set:overview", "set:machines", "engine", "set:tls",
              "set:report", "set:users"]:
        pg.evaluate("(v) => v.startsWith('api:') ? go(v) : goPage(v)", v)
        # 翻譯在畫面換完之後才接著做，機器忙時要好幾秒：先等畫面換好，再等到翻完或到期限，到期限還有中文才算沒翻到
        pg.wait_for_timeout(2500)
        end = time.time() + 20
        got = pg.evaluate(UNTRANSLATED)
        while got and time.time() < end:
            pg.wait_for_timeout(500)
            got = pg.evaluate(UNTRANSLATED)
        if got:
            left[v] = got
    check("英文介面：工作台、模型與設定各頁沒有沒翻到的介面字", not left, left)
    # 分開翻譯的兩段接在一起，中間要有空格（不能變成「first.The」「yet(complete」）
    glued = []
    for tab in ("machines", "tls"):
        pg.evaluate("(t) => { S.settingsTab = t; go('settings'); }", tab)
        pg.wait_for_timeout(2000)
        glued += pg.evaluate("() => [...document.querySelectorAll('#main p, #main .st')].map(e => e.textContent)"
                             ".filter(t => /[a-z][.)][A-Z]|[a-z]\\(/.test(t)).slice(0, 3)")
    check("  分開翻譯的兩段中間有空格", not glued, glued)
    pg.close()


LIP_STATES = {
    # 這台（Mac、沒有NVIDIA）真的回什麼就照著畫：不支援的原因
    "unsupported": lambda d: None,
    "setup": lambda d: d.update(supported=True, reasons=[], ready=False, setup=None, disk_free_gib=500,
                                hw={"vram_gib": 24, "ram_gib": 64, "cc": "8.9"}),
    "form": lambda d: d.update(supported=True, reasons=[], ready=True, setup=None, both=True, variant="fp8", disk_free_gib=500,
                               env={"torch": "2.8.0", "cuda": "12.8", "sage": True},
                               variants={k: dict(v, ready=True) for k, v in d["variants"].items()}),
}


def test_lipsync(ctx, base):
    """對口型影片頁：不支援時講原因、準備環境、產生表單三種畫面都畫得出來，模型組成標中國來源，
    重新整理後停在同一頁；英文介面三種畫面都沒有沒翻到的介面字。"""
    left = {}
    for lang in ("zh-TW", "en"):
        pg = ctx.new_page()
        errs = []
        pg.on("pageerror", lambda e: errs.append(str(e)))
        # 同一個 context 的 localStorage 共用，前面的英文測試會留下語言設定：每一輪自己指定
        pg.add_init_script(f"try {{ localStorage.setItem('xconsole-lang', '{lang}') }} catch (e) {{}}")
        pg.route("**/api/fleet", with_slot)
        state = {"now": "unsupported"}
        pg.route("**/api/node/local/lipsync/status", patched(lambda d: LIP_STATES[state["now"]](d)))
        pg.goto(base + "/")
        pg.wait_for_selector("#nav button", state="attached", timeout=30000)
        pg.evaluate("() => goPage('video')")
        pg.locator('#rail-list [data-id="lipsync"]').click()
        for s in LIP_STATES:
            state["now"] = s
            pg.evaluate("() => viewCreate('video')")
            pg.wait_for_selector("#main table.api-table", timeout=15000)
            pg.wait_for_timeout(2500)
            txt = pg.locator("#main").text_content()
            if lang == "zh-TW":
                want = {"unsupported": "這台不支援對口型影片", "setup": "一鍵準備", "form": "產生對口型影片"}[s]
                check(f"對口型「{s}」畫面：出現「{want}」", want in txt)
                if s == "form":
                    check("  兩份都下載了：管理卡提示可以刪掉一份", "用不到的那一份可以刪掉" in txt)
            else:
                end = time.time() + 20
                got = pg.evaluate(UNTRANSLATED)
                while got and time.time() < end:
                    pg.wait_for_timeout(500)
                    got = pg.evaluate(UNTRANSLATED)
                if got:
                    left[s] = got
        if lang == "zh-TW":
            check("  模型組成：中國來源的元件都標紅底標籤", pg.locator("#main table.api-table .chip.cn").count() >= 5,
                  pg.locator("#main table.api-table .chip.cn").count())
            pg.reload()
            pg.wait_for_selector("#nav button", state="attached", timeout=30000)
            pg.evaluate("() => go('video')")
            pg.wait_for_timeout(1500)
            check("  重新整理後影片頁還是停在對口型影片",
                  pg.locator("#rail-list .ui-link[aria-current]").first.get_attribute("data-id") == "lipsync")
        check(f"  對口型分頁沒有 JavaScript 錯誤（{lang}）", not errs, errs[:3])
        pg.close()
    check("  英文介面：對口型三種畫面沒有沒翻到的介面字", not left, left)


def main():
    agent, console, base = start()
    errs = []
    try:
        with sync_playwright() as p:
            b = p.chromium.launch()
            ctx = b.new_context(ignore_https_errors=True, viewport={"width": 1440, "height": 900}, locale="zh-TW")
            pg = ctx.new_page()
            pg.on("pageerror", lambda e: errs.append(str(e)))
            pg.route("**/api/fleet", with_slot)
            login(pg, base)
            test_api_list(pg)
            test_cn_label(pg)
            test_resume_note(pg)
            test_gateway_ui(pg)
            test_user_journey(pg, base)
            test_desktop_toggle(pg)
            test_home_quiet(pg)
            test_shell(pg)
            test_swap(pg)
            test_run_options(pg)
            test_basalt(pg)
            test_side_engines(pg)
            test_strata(pg)
            test_mobile_width(ctx, base)
            test_english(ctx, base)
            test_lipsync(ctx, base)
            b.close()
        check("瀏覽器沒有 JavaScript 錯誤", not errs, errs[:3])
        if ROUTE_ERRS:
            print(f"攔下的請求有{len(ROUTE_ERRS)}次改寫不成、照原樣放行：{ROUTE_ERRS[:3]}")
    finally:
        for proc in (console, agent):
            proc.terminate()
            try:
                proc.wait(10)
            except subprocess.TimeoutExpired:
                proc.kill()
        shutil.rmtree(W, ignore_errors=True)
    print("全部通過" if OK else "有失敗")
    sys.exit(0 if OK else 1)


if __name__ == "__main__":
    main()
