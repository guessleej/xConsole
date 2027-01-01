#!/usr/bin/env python3
"""手機連線的整條路：真的主控台路由＋假的代理與模型，手機端用Python照協定走。
涵蓋：配對、白名單、別人的工作／對話／檔案看不到、交辦與核准（舊的核准不能用在下一個）、斷線重送只做一次、
對話串流與接回、電腦上同時改過對話不會互蓋、看檔分段與大小上限、看電腦畫面的權限與提示、撤銷／停用／改密碼立即失效、管理者關閉。
跑法：python3 test_phone_api.py（不連外）
"""
import base64
import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

TMP = tempfile.mkdtemp(prefix="xc-phone-")
os.environ["XCONSOLE_HOME"] = TMP
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "agent")]
import xconsole_server as x  # noqa: E402
import xconsole_agent as A  # noqa: E402
import remote  # noqa: E402
import test_phone  # noqa: E402
import test_agent_tasks as T  # noqa: E402

check, say, call, SCRIPT = T.check, T.say, T.call, T.SCRIPT
HOST = f"http://127.0.0.1:{T.srv.server_address[1]}"
ADMIN, USER = "admin", "ming@cloudinfo.com.tw"
GATE = threading.Event()                   # 對話串流寫到一半停在這裡，等測試放行
DESK = {"enabled": True, "available": True}


def http(path, body=None, cookie=None):
    r = urllib.request.Request(HOST + path, data=None if body is None else json.dumps(body).encode(), method="GET" if body is None else "POST")
    r.add_header("Content-Type", "application/json")
    if cookie:
        r.add_header("Cookie", "xconsole=" + cookie)
    try:
        resp = urllib.request.urlopen(r, timeout=60)
    except urllib.error.HTTPError as e:
        resp = e
    raw = resp.read()
    sc = resp.headers.get("Set-Cookie") or ""
    return resp.status, raw, sc.split(";")[0].split("=", 1)[1] if sc.startswith("xconsole=") else None


class Web:
    """電腦上的瀏覽器。"""
    def __init__(self, user, pw):
        self.cookie = http("/api/login", {"username": user, "password": pw})[2]

    def __call__(self, path, body=None):
        st, raw, _ = http(path, body, self.cookie)
        return st, json.loads(raw or b"{}")


class Link:
    """手機的連線那一層：換成真的HTTP，其他照test_phone的手機端。"""
    def __getattr__(self, step):
        def go(*args):
            names = {"hello": ("pid",), "pair": ("pid", "pub", "box"), "wait": ("pid",), "open": ("device", "eph")}[step]
            st, raw, _ = http(f"/api/phone/link/{step}", dict(zip(names, args)))
            out = json.loads(raw)
            if st != 200:
                raise RuntimeError(f"{st} {out}")
            return out
        return go


class Mobile(test_phone.Phone):
    def __init__(self, web, name="我的手機"):
        st, p = web("/api/phone/pair/start", {})
        assert st == 200, p
        self.qr, self.url = p["qr"], p["url"]
        super().__init__(Link(), p["url"].split("#")[1])
        assert self.hello()
        self.pair(name)
        self.seen = web(f"/api/phone/pair?pid={p['pid']}")[1]
        assert web("/api/phone/pair/answer", {"pid": p["pid"], "ok": True})[0] == 200
        self.wait()
        self.open()

    def raw(self, msg):
        return http("/api/phone/link/msg", msg)

    def frames(self, op, **kw):
        m = self.seal({"op": op, **kw})
        st, raw, _ = self.raw(m)
        if st != 200:
            return [{"http": st, **json.loads(raw)}]
        fs = [json.loads(line) for line in raw.splitlines()]
        assert fs[-1]["e"] == 1 and [f["i"] for f in fs] == list(range(len(fs)))
        got = [self.unseal(m["n"], f) for f in fs]
        return got[:-1] if len(got) > 1 and got[-1] == {} else got

    def first(self, op, **kw):
        """只讀第一格，量多久拿得到。"""
        m, t0 = self.seal({"op": op, **kw}), time.time()
        r = urllib.request.Request(HOST + "/api/phone/link/msg", data=json.dumps(m).encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(r, timeout=30) as resp:
            return self.unseal(m["n"], json.loads(resp.readline())), time.time() - t0

    def __call__(self, op, **kw):
        return self.frames(op, **kw)[-1]


def rid():
    return os.urandom(16).hex()


def until(fn, sec=20):
    end = time.time() + sec
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.05)
    return fn()


_base_call, _base_chat = x.call_node, x.node_chat_open


def call_node(node, path, method="GET", body=None, timeout=40):
    b = body or {}
    if node == "n2":
        return (200, {"folders": [{"name": "別組"}], "os": "linux"}) if path == "/agent/folders" else (404, {"error": "找不到"})
    if path == "/agent/fs/read":
        if OLD_AGENT:
            return A.agent_read(b.get("folder"), b.get("path"), raw=b.get("raw") is True)
        return A.agent_read(b.get("folder"), b.get("path"), raw=b.get("raw") is True, offset=b.get("offset"), length=b.get("length"))
    if path == "/desktop/status":
        return 200, dict(DESK)
    if path == "/desktop/screenshot":
        return 200, {"png": base64.b64encode(b"\x89PNG" + b"z" * 300000).decode(), "width": 1280, "height": 800}
    return _base_call(node, path, method, body, timeout)


def chat_open(node, slot, body):
    if slot != "talk":
        return _base_chat(node, slot, body)
    T.REQS.append(body)

    def lines():
        for i, w in enumerate(("你好，", "這是\n", "```py\nprint(1)\n```")):
            if i == 2:
                GATE.wait(20)
            yield f"data: {json.dumps({'choices': [{'index': 0, 'delta': {'content': w}}]}, ensure_ascii=False)}\n\n".encode()
        yield b"data: [DONE]\n\n"
    return 200, None, lines(), lambda: None


OLD_AGENT = False
x.call_node, x.node_chat_open = call_node, chat_open


def setup():
    A.save_machine({"memory_model": "discrete", "agent_enabled": True})
    x.update_fleet(lambda c: c.__setitem__("nodes", [
        {"id": "n1", "name": "測試機", "host": "127.0.0.1", "agent_port": 1}, {"id": "n2", "name": "別組的", "host": "127.0.0.1", "agent_port": 1, "group": "B組"}]))
    x.update_fleet(x.groups.ensure)
    x.GW_ROUTES.rows = lambda force=False: [
        {"node": "n1", "slot": "talk", "kind": "llama", "name": "好模型", "online": True, "ctx": 8192, "vision": False, "embed": None},
        {"node": "n1", "slot": "work", "kind": "llama", "name": "工作模型", "online": True, "ctx": 8192, "vision": False, "embed": None},
        {"node": "n1", "slot": "off", "kind": "llama", "name": "沒開的", "online": False, "ctx": 8192, "vision": False, "embed": None},
        {"node": "n2", "slot": "b", "kind": "llama", "name": "別組模型", "online": True, "ctx": 8192, "vision": False, "embed": None}]
    admin = Web(ADMIN, "agent-test-pw")
    ga = next(g["id"] for g in admin("/api/groups")[1]["groups"] if g["name"] != "B組")
    st, o = admin("/api/users/create", {"username": USER, "display": "小明", "role": "user", "scope": [ga]})
    assert st == 200, o
    u = Web(USER, o["password"])
    assert u("/api/account/password", {"old": o["password"], "new": "ming-first-pw-1"})[0] == 200
    return admin, Web(USER, "ming-first-pw-1")


def pairing(admin, user):
    st, v = user("/api/phone")
    check("一般使用者打得開手機頁的設定，看不到管理者的設定", st == 200 and v["on"] and v["devices"] == [] and "settings" not in v, v)
    check("  管理者看得到", "settings" in admin("/api/phone")[1])
    check("未登入不能產生QR碼", http("/api/phone/pair/start", {})[0] == 401 and http("/api/phone")[0] == 401)
    ph = Mobile(user, "小明的手機")
    check("QR碼是方形矩陣，網址是https，配對碼在#後面", len(ph.qr) == len(ph.qr[0]) and ph.url.startswith("https://") and "/phone.html#" in ph.url, ph.url)
    check("電腦上看到手機名稱與同一組數字", ph.seen["code"] == ph.code and ph.seen["name"] == "小明的手機", ph.seen)
    h = ph("home")
    check("手機的身分就是配對的那個帳號", h["user"] == USER and h["name"] == "小明" and not h["admin"], h)
    check("  只看得到自己群組範圍內的機器", list(h["nodes"]) == ["n1"], h["nodes"])
    st, raw, _ = http("/api/phone/link/msg", {"sid": ph.sid, "n": 99, "box": "AAAA"})
    check("亂送的密文：403，不透露細節", st == 403 and "Invalid" not in raw.decode(), raw)
    m = ph.seal({"op": "home"})
    ph.raw(m)
    st, raw, _ = ph.raw(m)
    check("重送同一則：拒絕並標明", st == 409 and json.loads(raw).get("replay"), raw)
    check("本文太大：拒絕", http("/api/phone/link/msg", {"sid": "x" * 70000})[0] == 413)
    _, raw, _ = http("/phone.html")
    check("手機頁不用登入就打得開，不帶任何資料", b"phone.js" in raw and USER.encode() not in raw)
    st, raw, _ = http("/phone.webmanifest")
    check("可以加到主畫面：名稱跟著品牌", st == 200 and json.loads(raw)["name"] == x.branding()["product"], raw)
    return ph


def whitelist(admin, user, ph):
    for op in ("users", "keys", "settings", "slot.stop", "/api/users", "", None, 5, ["home"]):
        r = ph(op) if isinstance(op, str) else ph.frames(op)[-1]
        if r.get("code") != 404:
            check("不在清單上的動作一律沒有", False, (op, r))
    check("不在清單上的動作一律沒有", True)
    p = ph("places")
    check("可以用的模型：只有開著、範圍內的", [m["name"] for m in p["models"]] == ["好模型", "工作模型"], p["models"])
    check("  工作資料夾：只有自己的（現在還沒有）", p["nodes"] == [{"id": "n1", "name": "測試機", "folders": []}], p["nodes"])
    st, _ = admin("/api/node/n1/agent/folders/create", {"name": "管理者的"})
    r = ph("task.start", node="n1", folder="管理者的", model={"kind": "local", "node": "n1", "slot": "work"}, prompt="偷看", rid=rid())
    check("別人的工作資料夾：當作不存在", r.get("code") == 404, r)
    r = ph("task.start", node="n2", folder="別組", model={"kind": "local", "node": "n2", "slot": "b"}, prompt="x", rid=rid())
    check("範圍外的機器：當作不存在", r.get("code") == 404, r)
    st, c = admin("/api/chats/save", {"title": "管理者的祕密", "target": "slot:n1:talk", "msgs": [{"role": "user", "content": "祕密"}]})
    check("別人的對話：打不開、清單也沒有", ph("chat.get", id=c["id"]).get("code") == 404 and ph("chat.list")["items"] == [], ph("chat.list"))
    r = ph("chat.send", id=c["id"], target="slot:n1:talk", text="接著別人的", rid=rid())
    check("  也不能接著別人的對話說", r.get("code") == 404, r)
    check("對話用範圍外或沒開著的模型：擋下", all(ph("chat.send", target=t, text="x", rid=rid()).get("code") in (400, 409)
                                       for t in ("slot:n2:b", "slot:n1:off", "prov:123", "x", "")))


def agent(admin, user, ph):
    assert user("/api/node/n1/agent/folders/create", {"name": "小明的"})[0] == 200
    check("自己的工作資料夾出現了", ph("places")["nodes"][0]["folders"] == ["小明的"])
    SCRIPT[:] = [say("先寫兩個檔。", call("write_file", path="a.txt", content="第一版")), say("", call("write_file", path="b.txt", content="第二個")),
                 say("", call("finish", summary="寫好了"))]
    one = rid()
    kw = {"node": "n1", "folder": "小明的", "model": {"kind": "local", "node": "n1", "slot": "work"}, "prompt": "寫兩個檔", "rid": one}
    r = ph("task.start", **kw)
    check("手機交辦一件工作", "id" in r, r)
    tid = r["id"]
    again = ph("task.start", **kw)
    check("  斷線重送同一個編號：不會做第二件", again == r and len(ph("home")["tasks"]) == 1, again)
    t = until(lambda: (lambda d: d if d["state"] == "waiting_approval" else None)(ph("task.watch", id=tid)))
    check("等核准時手機看得到要寫的檔名與內容", t["pending"]["path"] == "a.txt" and t["pending"]["preview"] == "第一版", t["pending"])
    check("別人的手機看不到這件", ADM("task.watch", id=tid).get("code") == 404 and ADM("home")["tasks"] == [])
    check("  也不能替他按允許", ADM("task.approve", id=tid, pid=t["pending"]["id"], allow=True).get("code") == 404)
    check("核准沒講是哪一次：不算", ph("task.approve", id=tid, allow=True).get("code") == 400 and ph("task.approve", id=tid, pid="00000000", allow=True).get("code") == 409)
    old = t["pending"]["id"]
    check("允許這一次", ph("task.approve", id=tid, pid=old, allow=True).get("ok"))
    t = until(lambda: (lambda d: d if (d["pending"] or {}).get("path") == "b.txt" else None)(ph("task.watch", id=tid)))
    r = ph("task.approve", id=tid, pid=old, allow=True)
    check("上一個的允許不能用在下一個", r.get("code") == 409 and not os.path.exists(os.path.join(A.AGENT_ROOT, "小明的", "b.txt")), r)
    check("拒絕這一次", ph("task.approve", id=tid, pid=t["pending"]["id"], allow=False).get("ok"))
    t = until(lambda: (lambda d: d if d["state"] == "done" else None)(ph("task.watch", id=tid)))
    check("做完：看得到結論；拒絕的那個檔沒有寫", t["summary"] == "寫好了" and [f["path"] for f in t["files"]] == ["a.txt"]
          and not os.path.exists(os.path.join(A.AGENT_ROOT, "小明的", "b.txt")), t["files"])
    log = [a for a in x.STORE.audit_list(80) if a["action"] in ("agent.approve", "agent.task_start") and a["user"] == USER]
    check("操作紀錄標明是手機做的", len(log) >= 3 and all("手機" in json.dumps(a, ensure_ascii=False) for a in log), log[:2])

    fs = ph.frames("task.file", id=tid, path="a.txt")
    check("看工作產生的檔案", fs[0]["size"] == len("第一版".encode()) and b"".join(base64.b64decode(f["b"]) for f in fs[1:]).decode() == "第一版", fs)
    for bad in ("../管理者的/x", "b.txt", "/etc/passwd", "", None, "A.txt"):
        r = ph("task.file", id=tid, path=bad)
        if r.get("code") != 404:
            check("不在清單上的檔案拿不到", False, (bad, r))
    check("不在清單上的檔案拿不到", True)
    x.STORE.folder_set("n1", "小明的", "別人")
    gone = False
    try:                                     # Telegram自動傳檔走同一個函式
        remote.read_file(remote.Actor(x, USER, "", "Telegram"), x.AGENT_TASKS[tid], "a.txt")
    except remote.Bad as exc:
        gone = exc.code == 404
    check("  資料夾換人之後，手機與Telegram都拿不到以前的檔案", gone and ph("task.file", id=tid, path="a.txt").get("code") == 404)
    x.STORE.folder_set("n1", "小明的", USER)
    big = os.urandom(9 << 20)
    with open(os.path.join(A.AGENT_ROOT, "小明的", "a.txt"), "wb") as fh:
        fh.write(big)
    fs = ph.frames("task.file", id=tid, path="a.txt")
    check("大檔分段送，內容一樣", b"".join(base64.b64decode(f["b"]) for f in fs[1:]) == big and len(fs) > 40)
    global OLD_AGENT
    OLD_AGENT = True
    fs = ph.frames("task.file", id=tid, path="a.txt")
    check("  還不會分段的舊版代理也拿得到", b"".join(base64.b64decode(f["b"]) for f in fs[1:]) == big)
    OLD_AGENT = False
    keep, remote.FILE_MAX = remote.FILE_MAX, 1 << 20
    remote.read_file.__defaults__ = (1 << 20,)
    r = ph("task.file", id=tid, path="a.txt")
    remote.FILE_MAX, remote.read_file.__defaults__ = keep, (keep,)
    check("超過上限：講清楚去哪裡拿", r.get("code") == 413 and "電腦" in r["err"], r)

    SCRIPT[:] = [say("", call("write_file", path="c.txt", content="x"))]
    r = ph("task.say", id=tid, text="再寫一個", rid=rid())
    t = until(lambda: (lambda d: d if d["state"] == "waiting_approval" else None)(ph("task.watch", id=tid)))
    check("做完後接著交代：同一件工作的下一輪", r["id"] == tid and t["turns"] == 2, t["turns"])
    r = ph("task.say", id=tid, text="順便加標題", rid=rid())
    check("進行中再說一句：當成補充", r.get("inserted") and ph("task.watch", id=tid)["inserts"][0]["text"] == "順便加標題")
    r = ph("task.stop", id=tid)
    check("停止", r.get("state") == "stopped" and ph("task.watch", id=tid)["state"] == "stopped", r)


def talk(user, ph):
    GATE.clear()
    one = rid()
    r = ph("chat.send", target="slot:n1:talk", text="寫一段程式", rid=one)
    check("手機開新對話", r.get("run") == one and r["title"] == "寫一段程式", r)
    cid = r["id"]
    n = len(T.REQS)
    check("  重送同一句：不會問模型第二次", ph("chat.send", target="slot:n1:talk", text="寫一段程式", rid=one) == r and len(T.REQS) == n)
    got = {"text": ""}

    def follow():
        for f in ph2.frames("chat.follow", run=one, at=0):
            got["text"] += f.get("t", "")
            got["state"] = f.get("state")
    ph2 = ph
    until(lambda: remote.RUNS[one].text)
    d = ph("chat.get", id=cid)
    check("還在寫的時候打開對話：給編號去接，不重複畫", d.get("run") == one and [m["role"] for m in d["msgs"]] == ["user"], d)
    # 這時電腦上也存了一次（例如改了標題、又多問了一句），回答寫完不能把它蓋掉
    st, web = user("/api/chats/" + cid)
    web["msgs"].append({"role": "user", "content": "電腦上補的一句"})
    st, sv = user("/api/chats/save", {"id": cid, "title": "電腦改過的標題", "target": web["target"], "msgs": web["msgs"], "settings": {}, "base": web["updated"]})
    check("電腦上同時存檔", st == 200, sv)
    early, sec = ph.first("chat.follow", run=one, at=0)
    check("模型還在寫，手機已經看到前面的字（不等下一段）", early["t"].startswith("你好") and early["state"] == "running" and sec < 3, (early, sec))
    th = threading.Thread(target=follow)
    th.start()
    time.sleep(0.5)
    GATE.set()
    th.join(20)
    check("接回來的串流從頭到尾都拿得到", got["text"] == "你好，這是\n```py\nprint(1)\n```" and got["state"] == "done", got)
    web = until(lambda: (lambda d: d if d["msgs"][1].get("content") else None)(user("/api/chats/" + cid)[1]))
    check("寫完之後：回答補回原位，電腦上新增的那句與標題都在",
          [m["content"] for m in web["msgs"]] == ["寫一段程式", "你好，這是\n```py\nprint(1)\n```", "電腦上補的一句"] and web["title"] == "電腦改過的標題", web)
    st, out = user("/api/chats/save", {"id": cid, "title": "x", "target": web["target"], "msgs": web["msgs"][:1], "settings": {}, "base": sv["updated"]})
    check("電腦拿舊的版本存檔：擋下並說明，不會蓋掉手機的回答", st == 409 and out.get("stale"), (st, out))
    st, out = user("/api/chats/save", {"id": cid, "title": "x", "target": web["target"], "msgs": web["msgs"], "settings": {}})
    check("  沒帶版本的舊畫面照舊能存", st == 200, out)
    check("別人接不到這一則", ADM("chat.follow", run=one).get("code") == 410 and ADM("chat.stop", run=one).get("code") == 410)
    GATE.clear()
    two = rid()
    ph("chat.send", id=cid, target="slot:n1:talk", text="再來", rid=two)
    until(lambda: remote.RUNS[two].text)
    r = ph("chat.send", id=cid, target="slot:n1:talk", text="等不及", rid=rid())
    check("上一句還在寫：擋下第二句", r.get("code") == 409, r)
    ph("chat.stop", run=two)
    GATE.set()
    last = until(lambda: (lambda m: m if m.get("cut") == "stopped" else None)(user("/api/chats/" + cid)[1]["msgs"][-1]))
    check("按停止：留下已經寫的，標明是停掉的", last and last["content"].startswith("你好，"), last)
    sent = T.REQS[-1]["messages"]
    check("送給模型的前情照順序、不帶空的那一則", [m["role"] for m in sent] == ["user", "assistant", "user", "user"] and sent[-1]["content"] == "再來", sent)
    hist = remote.history({"msgs": [{"role": "user", "content": "舊" * 5000}, {"role": "assistant", "content": "答"}, {"role": "user", "content": "新"}],
                           "settings": {"system": "規則"}}, 2048)
    check("  太長時從最舊的拿掉，系統提示與最新一句一定在", [m["content"] for m in hist] == ["規則", "答", "新"], [m["content"][:5] for m in hist])


def screen(admin, user, ph, adm):
    did = adm.device
    r = adm("screen.shot")
    check("看電腦畫面預設是關的", r.get("code") == 403 and "電腦上" in r["err"], r)
    check("一般使用者在電腦上也打不開", user(f"/api/phone/devices/{ph.device}/screen", {"on": True, "node": "n1"})[0] == 403)
    check("管理者不能替別人的手機打開", admin(f"/api/phone/devices/{ph.device}/screen", {"on": True, "node": "n1"})[0] == 404)
    DESK["enabled"] = False
    st, o = admin(f"/api/phone/devices/{did}/screen", {"on": True, "node": "n1"})
    check("那台沒打開「操作電腦」：擋下並說明", st == 409 and "操作電腦" in o["error"], o)
    DESK["enabled"] = True
    check("電腦上打開之後才看得到", admin(f"/api/phone/devices/{did}/screen", {"on": True, "node": "n1"})[0] == 200)
    fs = adm.frames("screen.shot")
    check("  畫面分段送到", base64.b64decode("".join(f["b"] for f in fs[1:])).startswith(b"\x89PNG") and fs[0]["node"] == "測試機", fs[0])
    w = admin("/api/phone/watching")[1]["items"]
    check("電腦上看得到正在被看、剩多久", len(w) == 1 and w[0]["watching"] and w[0]["name"] and 0 < w[0]["left"] <= remote.SCREEN_TTL, w)
    check("  一般使用者的頁面不列", user("/api/phone/watching")[1]["items"] == [])
    check("別的手機不能搭便車", ph("screen.shot").get("code") == 403)
    remote.SCREENS[did]["beat"] -= remote.SCREEN_BEAT + 1
    check("主控台頁面關掉（看不到提示）就自動停", adm("screen.shot").get("code") == 403)
    admin(f"/api/phone/devices/{did}/screen", {"on": True, "node": "n1"})
    adm("screen.shot")
    check("電腦上按停止立刻停", admin("/api/phone/screen/stop", {"device": did})[1]["ok"] and adm("screen.shot").get("code") == 403)
    acts = [a["action"] for a in x.STORE.audit_list(60)]
    check("  打開、開始看、停止都有紀錄", {"phone.screen_on", "phone.screen_view", "phone.screen_off"} <= set(acts))


def revoke(admin, user, ph):
    check("別人不能撤銷、改名我的手機", admin(f"/api/phone/devices/{ph.device}/revoke", {})[0] == 404 and admin(f"/api/phone/devices/{ph.device}/rename", {"name": "x"})[0] == 404)
    check("改名", user(f"/api/phone/devices/{ph.device}/rename", {"name": "備用機"})[0] == 200 and user("/api/phone")[1]["devices"][0]["name"] == "備用機")
    row = x.STORE.sealed_rows("phones")[0]
    check("裝置資料加密落地", row["body"].startswith("enc:v1:"))
    user(f"/api/phone/devices/{ph.device}/revoke", {})
    r = ph("home")
    check("撤銷後下一則就失效", r.get("http") in (403, 409) and (r.get("gone") or r.get("again")), r)
    st, raw, _ = http("/api/phone/link/open", {"device": ph.device, "eph": test_phone.b64(ph.pub)})
    check("  也接不回來，講清楚要重新配對", st == 403 and json.loads(raw).get("gone"), raw)

    ph = Mobile(user)
    GATE.clear()
    run = rid()
    ph("chat.send", target="slot:n1:talk", text="長回答", rid=run)
    box = {}
    th = threading.Thread(target=lambda: box.update(f=ph.frames("chat.follow", run=run, at=0)))
    th.start()
    time.sleep(0.6)
    user(f"/api/phone/devices/{ph.device}/revoke", {})
    th.join(8)
    check("正在看串流時撤銷：幾秒內就斷", not th.is_alive() and "err" in box["f"][-1], box)
    GATE.set()

    ph = Mobile(user)
    assert user("/api/account/password", {"old": "ming-first-pw-1", "new": "ming-second-pw-2"})[0] == 200
    user = Web(USER, "ming-second-pw-2")
    check("改密碼：手機全部移除", "http" in ph("home") and user("/api/phone")[1]["devices"] == [])
    ph = Mobile(user)
    assert admin("/api/users/" + USER + "/update", {"disabled": True})[0] == 200
    check("停用帳號：手機立刻失效", "http" in ph("home"))
    admin("/api/users/" + USER + "/update", {"disabled": False})
    check("  重新啟用之後也要重新配對", "http" in ph("home") and not x.STORE.sealed_rows("phones", USER))


def goodbye(user):
    one, two = Mobile(user, "要移除的"), Mobile(user, "要留下的")
    one("bye", id=two.device, device=two.device)
    check("手機移除自己：自己馬上失效，帶別支的編號也只動到自己", "http" in one("home") and two("home").get("user") == USER
          and [d["name"] for d in user("/api/phone")[1]["devices"]] == ["要留下的"])


def switch(admin, adm):
    check("只有管理者能改總開關", Web(USER, "ming-second-pw-2")("/api/phone/settings", {"phone": False})[0] == 403)
    for bad in ("http://a.example.com", "https://a.example.com/x", "https://u:p@a.example.com", "https://a.example.com?x=1", "javascript:alert(1)", "https://"):
        if admin("/api/phone/settings", {"url": bad})[0] != 400:
            check("對外網址只收https、不帶路徑", False, bad)
    check("對外網址只收https、不帶路徑", True)
    admin("/api/phone/settings", {"url": "https://ai.example.edu.tw:8443/"})
    page = "https://ai.example.edu.tw:8443/phone.html"
    check("填了對外網址：QR碼預設用它", admin("/api/phone/pair/start", {})[1]["url"].partition("#")[0] == page)
    check("  網址只能從清單選", admin("/api/phone/pair/start", {"url": "https://evil.example.com"})[1]["url"].partition("#")[0] == page)
    admin("/api/phone/settings", {"url": "", "phone": False})
    r = adm("home")
    check("管理者關掉手機連線：全部斷開，也不能再配對", r.get("http") == 403 and r.get("off") and admin("/api/phone/pair/start", {})[0] == 403, r)
    admin("/api/phone/settings", {"url": ""})
    adm.open()
    check("  再打開：原本的手機接得回來", adm("home").get("user") == ADMIN)


if __name__ == "__main__":
    ADMIN_WEB, USER_WEB = setup()
    PH = pairing(ADMIN_WEB, USER_WEB)
    ADM = Mobile(ADMIN_WEB, "管理者的手機")
    whitelist(ADMIN_WEB, USER_WEB, PH)
    agent(ADMIN_WEB, USER_WEB, PH)
    talk(USER_WEB, PH)
    screen(ADMIN_WEB, USER_WEB, PH, ADM)
    revoke(ADMIN_WEB, USER_WEB, PH)
    goodbye(Web(USER, "ming-second-pw-2"))
    switch(ADMIN_WEB, ADM)
    logs = json.dumps(x.STORE.audit_list(500), ensure_ascii=False, default=str)
    check("操作紀錄裡沒有配對碼與手機金鑰", PH.url.split("#")[1] not in logs and test_phone.b64(PH.c2s) not in logs)
    print("\n全部通過" if T.OK else "\n有項目失敗")
    sys.exit(0 if T.OK else 1)
