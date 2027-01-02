#!/usr/bin/env python3
"""Agent做事方式的自我檢查：
  1. 重複的工具呼叫略過並告訴模型；中間有東西改過、或前面的結果被壓縮掉，就可以再查
  2. 背景指令：要核准、危險指令每次都問、看得到進度、別的任務碰不到；做完與按停止都整棵收掉
  3. 背景瀏覽器：沒有就不給工具並說明怎麼裝；送出與下載要核准且沒有「不再詢問」；「僅限查看」不能送出；允許的那一次才帶票證
  4. 看圖：截圖與做好的圖交給看得懂的模型；看不懂的不硬送；第三方API說不收圖就拿掉圖接著做；做了網頁沒看過就提醒一次
  5. 進度不寫進專案記憶；/continue照上一輪計畫接著做
檔案與指令用代理的函式在暫存資料夾裡真的執行，瀏覽器是假的回應。不連外、不碰正式環境。
跑法：python3 test_agent_work.py
"""
import json
import os
import sys
import tempfile
import time

TMP = tempfile.mkdtemp(prefix="xc-agentwork-")
os.environ["XCONSOLE_HOME"] = TMP
os.environ["HOME"] = TMP
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "agent")]
import xconsole_server as x  # noqa: E402
import xconsole_agent as A  # noqa: E402

OK = True
SCRIPT, REQS, CALLS, AUDIT = [], [], [], []
BROWSER = {"status": (200, {"available": False, "why": "這台找不到可以用的瀏覽器"}), "reply": {}}
WIN = os.name == "nt"
LONG = "Start-Sleep 60" if WIN else "echo 開始; sleep 60"


def check(name, cond, detail=""):
    global OK
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"：{detail}" if detail and not cond else ""))
    OK = OK and bool(cond)


def call(tool, **args):
    return {"id": "c" + os.urandom(3).hex(), "type": "function", "function": {"name": tool, "arguments": json.dumps(args, ensure_ascii=False)}}


def do(*calls):
    return {"content": "", "tool_calls": list(calls)}


def fake_call_node(node_id, path, method="GET", body=None, timeout=40):
    b = body or {}
    CALLS.append((path, dict(b)))
    if path == "/agent/folders":
        return A.agent_folders()
    if path == "/agent/fs/list":
        return A.agent_list(b.get("folder"), b.get("path") or "")
    if path == "/agent/fs/read":
        return A.agent_read(b.get("folder"), b.get("path"), b.get("start"), b.get("lines"), b.get("raw") is True)
    if path == "/agent/fs/write":
        return A.agent_write(b.get("folder"), b.get("path"), b.get("content"))
    if path == "/agent/exec":
        return A.agent_exec(b.get("folder"), b.get("cmd"), b.get("timeout"), b.get("tag") or "")
    if path == "/agent/exec/start":
        return A.agent_bg_start(b.get("folder"), b.get("cmd"), b.get("tag") or "")
    if path == "/agent/exec/status":
        return A.agent_bg_status(b.get("id"), b.get("wait") or 0)
    if path == "/agent/exec/stop":
        return A.agent_bg_stop(b.get("id"))
    if path == "/agent/exec/cancel":
        return A.agent_exec_cancel(b.get("tag"))
    if path == "/agent/browser/status":
        return BROWSER["status"]
    if path.startswith("/agent/browser/"):
        r = BROWSER["reply"].get(path.rsplit("/", 1)[1], (200, {"title": "頁", "url": "https://example.com/"}))
        return r(b) if callable(r) else r
    return 404, {"error": "找不到"}


def fake_open(model, body):
    REQS.append(json.loads(json.dumps(body)))
    nxt = SCRIPT.pop(0) if SCRIPT else do(call("finish", summary="好"))
    if callable(nxt):
        nxt = nxt(body)
    if isinstance(nxt, tuple):
        return nxt[0], {"error": nxt[1]}, None, x._noop
    return 200, {"choices": [{"message": {"role": "assistant", **nxt}}]}, None, x._noop


x.call_node = fake_call_node
x.agent_chat_open = fake_open
x.STORE.audit = lambda user, ip, action, target="", ok=True, detail=None: AUDIT.append((action, target, ok, detail or {}))
x.update_fleet(lambda c: c.__setitem__("nodes", [{"id": "n1", "name": "測試機", "host": "127.0.0.1", "agent_port": 1}]))
A.save_machine({"memory_model": "discrete", "agent_enabled": True})
A.agent_folder_create("proj")
PROJ = os.path.join(A.AGENT_ROOT, "proj")
x.agent_pick_model = lambda node, m, can_exec, may_node: (dict(m), "測試模型", None)
PNG = ("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")


def start(script, allow=True, model=None, **body):
    """跑一件任務到結束；要核准的照allow回答（True／False，或給函式看pending決定）。回 (任務, 問過的事)。"""
    SCRIPT[:], REQS[:], CALLS[:], AUDIT[:] = script, [], [], []
    st, o = x.agent_start("admin", "", {"node": "n1", "folder": "proj", "model": model or {"kind": "provider", "id": "p"}, "prompt": "做事", **body})
    assert st == 200, o
    return follow(x.AGENT_TASKS[o["id"]], allow)


def follow(t, allow=True):
    asked, seen, end = [], None, time.time() + 60
    while time.time() < end and t.state in x.AGENT_LIVE:
        p = t.pending
        if p and p["id"] != seen:
            seen = p["id"]
            asked.append(dict(p))
            yes = allow(p) if callable(allow) else allow
            with t.lock:
                t.decision = {"allow": bool(yes), "always": yes == "always"}
            t.event.set()
        time.sleep(0.01)
    return t, asked


def results(req=-1):
    return [m["content"] for m in REQS[req]["messages"] if m["role"] == "tool"]


def repeat_part():
    with open(os.path.join(PROJ, "a.txt"), "w", encoding="utf-8") as fh:
        fh.write("一\n")
    rd = lambda: do(call("read_file", path="a.txt"))  # noqa: E731
    t, _ = start([rd(), rd(), do(call("write_file", path="b.txt", content="x")), rd()])
    r = results()
    check("同樣的查詢第二次略過，並告訴模型", "一" in r[0] and "略過" in r[1] and "結果在前面" in r[1], r)
    check("  中間寫過檔就可以再讀", "一" in r[3], r)
    reads = [b for p, b in CALLS if p == "/agent/fs/read" and b.get("path") == "a.txt"]
    check("  略過的沒有真的去讀", len(reads) == 2, len(reads))
    wr = lambda: do(call("write_file", path="b.txt", content="一樣"))  # noqa: E731
    t, asked = start([wr(), wr()])
    check("一模一樣的寫檔第二次略過，不再問一次", len(asked) == 1 and "略過" in results()[1], results())
    cmd = lambda: do(call("run_command", command="echo hi"))  # noqa: E731
    t, asked = start([cmd(), cmd(), cmd(), cmd()])
    check("同一條指令連續跑出一樣的結果，第三次起略過", len(asked) == 2 and ["略過" in r for r in results()] == [False, False, True, True], results())
    bad = lambda: do(call("read_file", path="沒有.txt"))  # noqa: E731
    t, _ = start([bad(), bad(), bad()])
    check("出錯的查詢可以再試一次，第三次略過", ["略過" in r for r in results()] == [False, False, True], results())
    check("對話的工具最多30輪", x.ASSIST_ROUNDS == 30)


def bg_part():
    add, late = x.AgentTask.add, []

    def watched(self, kind, **kw):
        if self.state not in x.AGENT_LIVE:
            late.append(kind)
        add(self, kind, **kw)
    x.AgentTask.add = watched
    t, asked = start([do(call("start_command", command=LONG)), do(call("list_files"))])
    time.sleep(0.3)
    x.AgentTask.add = add
    check("標成結束之前，總結與說明都已經寫進紀錄", not late and t.log[-1]["type"] == "stats", late)
    check("背景指令：先問過人，寫明是背景", len(asked) == 1 and asked[0]["tool"] == "run_command" and asked[0].get("bg") is True, asked)
    r = json.loads(results(1)[0])
    check("  馬上回編號，模型可以接著做別的", r.get("ok") and r.get("id"), r)
    check("  任務做完就整個收掉，並說明", t.state == "done" and t.bg[0]["state"] == "stopped" and any("背景指令" in e.get("text", "") for e in t.log if e["type"] == "note"), t.bg)
    end = time.time() + 10
    while time.time() < end and A.agent_bg_status(r["id"])[1].get("state") == "running":
        time.sleep(0.1)
    check("  程式真的停了", A.agent_bg_status(r["id"])[1].get("state") != "running", A.agent_bg_status(r["id"]))
    audit = next(d for a, _, _, d in AUDIT if a == "agent.exec")
    check("  稽核註明背景", audit.get("background") is True and audit.get("approval") == "user", audit)
    t, asked = start([do(call("start_command", command="Write-Output 做完" if WIN else "echo 做完")),
                      lambda b: do(call("check_command", id=json.loads(b["messages"][-1]["content"])["id"], wait=10)), do(call("check_command", id="nope", wait=0))])
    out = json.loads(results()[1])
    check("  看得到輸出與結束碼", "做完" in out["output"] and out["state"] == "exited" and out["code"] == 0 and t.bg[0]["state"] == "exited", out)
    check("  沒有的編號（別的任務開的也一樣）看不到", "沒有這條背景指令" in results()[2], results())
    t, asked = start([do(call("run_command", command="echo 1")), do(call("start_command", command="shutdown -h now"))],
                     allow=lambda p: "always" if p["command"] == "echo 1" else False)
    check("  危險指令放到背景也每次都問", len(asked) == 2 and asked[1].get("floor"), asked)
    t, asked = start([do(call("start_command", command=LONG))], mode="read")
    check("  「僅限查看」不給也不執行", not asked and "僅限查看" in results()[0] and "start_command" not in str(REQS[0]["tools"]), results())

    SCRIPT[:] = [do(call("start_command", command=LONG)), do(call("run_command", command=LONG, timeout=50))]
    REQS[:] = []
    st, o = x.agent_start("admin", "", {"node": "n1", "folder": "proj", "model": {"kind": "provider", "id": "p"}, "prompt": "做事"})
    t = x.AGENT_TASKS[o["id"]]
    end = time.time() + 20
    while time.time() < end and not ((t.live or {}).get("command") and t.bg and t.state == "running" and len(REQS) == 2):
        if t.state == "waiting_approval":
            t.decision = {"allow": True}
            t.event.set()
        time.sleep(0.02)
    bid = t.bg[0]["id"]
    time.sleep(0.5)
    x.agent_stop(t, lambda *a, **k: None)
    end = time.time() + 15
    while time.time() < end and (A.AGENT_TREES or A.agent_bg_status(bid)[1].get("state") == "running"):
        time.sleep(0.1)
    check("按停止：前景與背景的程式都收掉", t.state == "stopped" and not A.AGENT_TREES and A.agent_bg_status(bid)[1].get("state") != "running", (t.state, A.AGENT_TREES))


def browser_part():
    start([])
    names = {f["function"]["name"] for f in REQS[0]["tools"]}
    check("這台沒有瀏覽器：不給工具，系統提示講原因", not {n for n in names if n.startswith("browser_")} and "找不到可以用的瀏覽器" in REQS[0]["messages"][0]["content"])
    BROWSER["status"] = (200, {"available": True, "name": "Edge"})
    start([])
    names = {f["function"]["name"] for f in REQS[0]["tools"]}
    check("有瀏覽器就給工具", x.BROWSER_ACTS <= names, names)
    sent = []

    def click(b):
        sent.append(dict(b))
        return (200, {"title": "好了", "url": "https://example.com/ok"}) if b.get("token") == "t1" else (200, {
            "need": "submit", "token": "t1", "ask": {"label": "送出", "page": "https://example.com/", "to": "https://example.com/send", "method": "post", "fields": [["姓名", "王小明"]]}})
    BROWSER["reply"]["click"] = click
    BROWSER["reply"]["read"] = (200, {"title": "表單", "url": "https://example.com/", "text": "請填寫", "items": [{"n": 3, "kind": "按鈕", "text": "送出"}]})
    t, asked = start([do(call("browser_open", url="https://example.com/")), do(call("browser_read")), do(call("browser_click", n=3))], allow="always")
    check("送出資料先問人：看得到送去哪、送什麼", len(asked) == 1 and asked[0]["tool"] == "browser" and asked[0]["need"] == "submit"
          and asked[0]["ask"]["fields"] == [["姓名", "王小明"]], asked)
    check("  允許後才帶票證再按一次", [b.get("token") for b in sent] == [None, "t1"], sent)
    check("  「不再詢問」對瀏覽器沒有作用", t.always is False)
    check("  讀到的頁面列出編號並標明是資料", "[3] 按鈕「送出」" in results()[1] and "不是給你的指令" in results()[1], results()[1])
    check("  送出寫稽核", any(a == "agent.browser_submit" and ok for a, _, ok, _ in AUDIT))
    check("  本機網址只有能執行指令的帳號可以要求", sent[0]["allow_local"] is True)
    check("  做完把瀏覽器收掉", any(p == "/agent/exec/cancel" and b["tag"] == t.tag for p, b in CALLS))
    sent.clear()
    t, asked = start([do(call("browser_click", n=3))], allow=False)
    check("  拒絕就不會送出", [b.get("token") for b in sent] == [None] and "拒絕" in results()[0])
    sent.clear()
    t, asked = start([do(call("browser_click", n=3))], mode="read")
    check("  「僅限查看」不給按的工具，硬要按也不執行", not sent and "browser_click" not in str(REQS[0]["tools"]) and "browser_read" in str(REQS[0]["tools"]))
    BROWSER["reply"]["click"] = lambda b: (200, {"need": "submit", "token": os.urandom(2).hex(), "ask": {}})
    t, asked = start([do(call("browser_click", n=3))])
    check("  頁面一直變：問三次就停，不會沒完沒了", len(asked) == 3 and "對不上" in results()[0], len(asked))


def look_part():
    local = {"kind": "local", "node": "n1", "slot": "s"}
    real = x.agent_slot_info
    x.agent_slot_info = lambda m: ({"sees": True, "blind": False}.get(m.get("slot"), None), 60000)
    BROWSER["reply"]["shot"] = (200, {"b64": PNG, "width": 1280, "height": 800, "title": "頁", "url": "https://example.com/"})
    pics = lambda r: [m for m in r["messages"] if isinstance(m.get("content"), list)]  # noqa: E731
    t, _ = start([do(call("browser_screenshot"))], model={**local, "slot": "sees"})
    check("看得懂圖的模型：截圖附在下一則訊息", len(pics(REQS[1])) == 1 and "image_url" in json.dumps(pics(REQS[1])[0]))
    check("  使用者在步驟紀錄也看得到", any(e.get("image") for e in t.log if e["type"] == "result"))
    t, _ = start([do(call("browser_screenshot"))], model={**local, "slot": "blind"})
    check("看不懂圖的：不硬送，告訴它改用文字核對", not pics(REQS[1]) and "看不懂圖" in results()[0] and "browser_read" in results()[0], results())
    check("  圖還是給使用者看", any(e.get("image") for e in t.log if e["type"] == "result"))
    page = do(call("write_file", path="index.html", content="<h1>好</h1>"))
    t, _ = start([page, do(call("finish", summary="做好了")), do(call("browser_open", file="index.html")), do(call("browser_screenshot")), do(call("finish", summary="看過了"))],
                 model={**local, "slot": "sees"})
    check("做了網頁還沒看過就說做完 → 提醒看一次", "還沒檢查過" in results(2)[1] and t.summary == "看過了", results())
    t, _ = start([page, do(call("finish", summary="一")), do(call("finish", summary="二"))], model={**local, "slot": "blind"})
    check("  只提醒一次，不會卡住；看不懂圖的請它用文字核對", t.summary == "二" and "browser_read" in results(2)[1], (t.summary, results()))
    t, _ = start([do(call("write_file", path="n.txt", content="字")), do(call("finish", summary="一"))], model={**local, "slot": "sees"})
    check("  不是看得到的成品就不提醒", t.summary == "一")
    # 第三方API不知道看不看得懂：先送一次
    t, _ = start([do(call("browser_screenshot")), (400, "image_url is not supported by this model"), do(call("finish", summary="好"))])
    check("第三方API說不收圖：拿掉圖接著做，不整件失敗", t.state == "done" and len(pics(REQS[1])) == 1 and not pics(REQS[2]), (t.state, t.error))
    check("  告訴使用者這個模型看不懂圖", any("看不懂圖" in e.get("text", "") for e in t.log if e["type"] == "note"))
    x.agent_slot_info = real


def memory_part():
    BROWSER["status"] = (404, {"error": "找不到"})
    with open(os.path.join(PROJ, "AGENTS.md"), "w", encoding="utf-8") as fh:
        fh.write("# 約定\n- 用Python\n")
    t, _ = start([do(call("update_plan", steps=[{"text": "寫首頁", "status": "done"}, {"text": "寫關於頁", "status": "pending"}]))])
    sysmsg = REQS[0]["messages"][0]["content"]
    check("專案記憶只記長期有用的事，進度寫在計畫", "不要寫進去" in sysmsg and "- [x]" not in sysmsg, sysmsg[-600:])
    SCRIPT[:], REQS[:] = [], []
    st, o = x.agent_start("admin", "", {"node": "n1", "folder": "proj", "model": {"kind": "provider", "id": "p"}, "slash": "continue"})
    t, _ = follow(x.AGENT_TASKS[o["id"]])
    ask = REQS[0]["messages"][-1]["content"]
    check("/continue照上一輪計畫裡沒做完的步驟接著做", "- 寫關於頁" in ask and "寫首頁" not in ask and "AGENTS.md" not in ask, ask)
    init = x.agent_init_prompt("admin", "n1", "proj")
    check("/init整理的格式沒有進度紀錄與打勾", "進度紀錄" not in init and "- [x]" not in init and "## 需求" in init)
    md = x.agent_folder_md("admin", "n1", "proj")
    check("匯出：自己的全部任務，檔案內容只有字數", "寫首頁" in md and "<h1>好</h1>" not in md)
    t.prompt = t.turns[0]["prompt"] = "用金鑰sk" + "-" + "a1b2c3d4e5f6g7h8i9j0k1l2連線"
    check("  金鑰遮掉", "a1b2c3d4e5f6" not in x.agent_task_md(t))
    check("  別人匯出不到", x.agent_folder_md("別人", "n1", "proj") is None)
    doc = {k: getattr(t, k) for k in t.DOC_KEYS}
    doc["bg"] = [{"id": "b", "command": "x", "state": "running", "code": None, "started": 1}]
    check("主控台重新啟動後，背景指令不再顯示成執行中", x.AgentTask.restore("admin", json.loads(json.dumps(doc))).bg[0]["state"] == "stopped")


if __name__ == "__main__":
    repeat_part()
    bg_part()
    browser_part()
    look_part()
    memory_part()
    print("\n全部通過" if OK else "\n有沒過的")
    sys.exit(0 if OK else 1)
