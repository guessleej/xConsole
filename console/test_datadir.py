#!/usr/bin/env python3
"""主控台資料搬到別的磁碟的自我檢查（真的帶起一個隔離的主控台，搬一次、重啟、拔掉再接回來）。
跑法：python3 test_datadir.py
"""
import json
import os
import socket
import sqlite3
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
TMP = os.path.realpath(tempfile.mkdtemp(prefix="xc-data-"))
HOME = os.path.join(TMP, "home")
DISK = os.path.join(HOME, "disk")
os.makedirs(DISK)
os.environ.update(HOME=HOME, USERPROFILE=HOME)
sys.path.insert(0, HERE)
import datadir as D  # noqa: E402

OK = True
PW = "data-" + "test-pw"


def check(name, cond, detail=""):
    global OK
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"：{detail}" if detail and not cond else ""))
    OK = OK and bool(cond)


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---- 1. 單獨看複製與切換
st, to = os.path.join(TMP, "s1"), os.path.join(DISK, "one")
os.makedirs(os.path.join(st, "mirror", "x"))
with open(os.path.join(st, "mirror", "x", "a.bin"), "wb") as fh:
    fh.write(os.urandom(100_000))
with open(os.path.join(st, "secret.key"), "w") as fh:
    fh.write("KEY")
db = sqlite3.connect(os.path.join(st, "xconsole.db"))
db.execute("PRAGMA journal_mode=WAL")
db.execute("CREATE TABLE t(a)")
db.executemany("INSERT INTO t VALUES(?)", [(i,) for i in range(500)])
db.commit()                                        # 不關連線：還有沒併回主檔的部分
m = D.Mover(st, st)
for bad, why in (("relative/x", "相對路徑"), ("/", "磁碟根目錄"), (os.path.join(st, "in"), "在現在的資料夾裡"), (TMP, "包住現在的資料夾"), ("a\nb", "控制字元")):
    check(f"1. 擋下：{why}", m.check(bad)[1])
if os.name != "nt":
    check("   擋下：系統資料夾", m.check("/etc/xconsole")[1])
os.makedirs(os.path.join(DISK, "busy", "x"))
check("   擋下：裡面已經有東西", "已經有東西" in (m.check(os.path.join(DISK, "busy"))[1] or ""))
real_disks, D.disks = D.disks, lambda: []          # 跑測試的機器可能把暫存區放在外接磁碟上
check("   擋下：不在接著的磁碟、也不在家目錄", "家目錄" in (m.check(TMP + "-other")[1] or "") and "家目錄" in (m.check(HOME + "-other")[1] or ""))
D.disks = real_disks
check("   沒有搬過時不能切換、不能刪舊的", m.act("switch")[0] == 409 and m.act("clean")[0] == 409)
code, _ = m.start(to)
m.thread.join(20)
check("   背景先複製檔案，資料庫還沒動", code == 202 and m.load()["phase"] == "ready" and os.path.exists(os.path.join(to, "mirror", "x", "a.bin"))
      and not os.path.exists(os.path.join(to, "xconsole.db")), m.load())
with open(os.path.join(st, "mirror", "x", "late.bin"), "w") as fh:
    fh.write("late")
check("   按下切換：要重新啟動", m.act("switch") == (200, {"ok": True}, True))
place, gone = D.begin(st)
new_db = sqlite3.connect(os.path.join(to, "xconsole.db"))
check("   啟動時切過去，沒併回主檔的資料也在", place == to and gone is None
      and new_db.execute("SELECT COUNT(*) FROM t").fetchone()[0] == 500, (place, gone, m.load()))
check("   後來才多的檔也補上", os.path.exists(os.path.join(to, "mirror", "x", "late.bin")))
check("   金鑰不跟著搬", not os.path.exists(os.path.join(to, "secret.key")))
if os.name != "nt":
    check("   資料庫只有自己讀得到", os.stat(os.path.join(to, "xconsole.db")).st_mode & 0o077 == 0)
db.close()
new_db.close()

real = D._counts
D._counts = lambda d: {"t": id(d)}
m2 = D.Mover(st, to)
m2.act("dismiss")
code, _ = m2.start(os.path.join(DISK, "two"))
m2.thread.join(20)
m2.act("switch")
place, _ = D.begin(st)
D._counts = real
check("2. 資料庫核對沒過：不切換，講原因", place == to and m2.load()["phase"] == "failed" and "沒過" in m2.load()["error"], m2.load())
check("   取消：清掉搬到一半的，原本的不動", m2.act("cancel")[0] == 200 and not os.path.exists(os.path.join(DISK, "two")) and os.path.exists(os.path.join(to, "xconsole.db")))
m2.start("")
m2.thread.join(20)
m2.act("switch")
place, _ = D.begin(st)
m3 = D.Mover(st, place)
check("   搬回預設位置", place == st, (place, m3.load()))
code, out, _ = m3.act("clean")
check("   刪掉舊的那一份：預設位置的金鑰與資料都還在", code == 200 and not os.path.exists(to) and os.path.exists(os.path.join(st, "secret.key"))
      and os.path.exists(os.path.join(st, "xconsole.db")), os.listdir(st))

# 一邊存進度、一邊有人在看：Windows上兩邊撞在一起也不能失敗，更不能看成沒有進度
pj, seen, stop = os.path.join(TMP, "p.json"), [], threading.Event()
D._save(pj, {"n": 0})


def watch():
    while not stop.is_set():
        seen.append("n" in D._load(pj))
        time.sleep(0.001)


ts = [threading.Thread(target=watch) for _ in range(2)]
for t in ts:
    t.start()
try:
    for i in range(200):
        D._save(pj, {"n": i})
    err = ""
except OSError as ex:
    err = str(ex)
stop.set()
for t in ts:
    t.join()
check("   存進度的同時有人在看，兩邊都不出錯", not err and seen and all(seen), (err, len(seen), seen.count(False)))

# ---- 3. 真的主控台
PORT, LINK = port(), port()
ENV = {**os.environ, "HOME": HOME, "XCONSOLE_HOME": HOME, "XCONSOLE_PORT": str(PORT), "XCONSOLE_LINK_PORT": str(LINK), "XCONSOLE_TEST_ACTIVATION": "1"}
SRV = os.path.join(HERE, "xconsole_server.py")
subprocess.run([sys.executable, SRV, "--set-credentials"], input=f"admin\n{PW}\n".encode(), env=ENV, check=True, stdout=subprocess.DEVNULL)
LOG = open(os.path.join(TMP, "console.log"), "ab")


def up():
    return subprocess.Popen([sys.executable, SRV], env=ENV, stdout=LOG, stderr=LOG)


CTX = ssl.create_default_context()
COOKIE = ""


def req(method, path, body=None, cookie=None, raw=False):
    """自簽憑證是這次測試自己產的：信任那一張，不關掉驗證。"""
    global COOKIE
    cert = os.path.join(HOME, ".xconsole", "tls", "cert.pem")
    for dp, _, fns in os.walk(os.path.join(HOME, ".xconsole")):
        for f in fns:
            if f.endswith((".pem", ".crt")) and "key" not in f:
                cert = os.path.join(dp, f)
                try:
                    CTX.load_verify_locations(cert)
                except ssl.SSLError:
                    pass
    CTX.check_hostname = False
    r = urllib.request.Request(f"https://127.0.0.1:{PORT}{path}", method=method, data=None if body is None else json.dumps(body).encode(),
                               headers={"Content-Type": "application/json", "Cookie": COOKIE if cookie is None else cookie})
    try:
        resp = urllib.request.urlopen(r, timeout=15, context=CTX)
    except urllib.error.HTTPError as e:
        resp = e
    sc = resp.headers.get("Set-Cookie") or ""
    if sc.startswith("xconsole=") and cookie is None:
        COOKIE = sc.split(";")[0]
    data = resp.read()
    return resp.status, data.decode("utf-8", "replace") if raw else json.loads(data or b"{}")


def ready(sec=40, want=200):
    end = time.time() + sec
    while time.time() < end:
        try:
            if req("GET", "/", raw=True)[0] == want:
                return True
        except (OSError, ValueError):
            pass
        time.sleep(0.3)
    return False


p = up()
try:
    check("3. 主控台起得來", ready())
    req("POST", "/api/login", {"username": "admin", "password": PW})
    check("   沒登入：看不到也搬不動", req("GET", "/api/data", cookie="x=1")[0] == 401 and req("POST", "/api/data/move", {"path": DISK}, cookie="x=1")[0] == 401)
    st1, out = req("POST", "/api/chats/save", {"title": "搬家測試", "target": "", "messages": [{"role": "user", "content": "這一句要跟著搬"}]})
    new = os.path.join(DISK, "console")
    st2, _ = req("POST", "/api/data/move", {"path": new})
    end = time.time() + 30
    while req("GET", "/api/data")[1]["move"]["phase"] == "copying" and time.time() < end:
        time.sleep(0.2)
    check("   搬的時候照常能用，複製完等人按切換", st2 == 202 and req("GET", "/api/data")[1]["move"]["phase"] == "ready", req("GET", "/api/data"))
    check("   切換：主控台自己結束，讓服務管理員帶起來", req("POST", "/api/data/switch", {})[0] == 200 and p.wait(20) == 3)
    p = up()
    ready()
    info = req("GET", "/api/data")[1]
    chats = req("GET", "/api/chats")[1]
    check("   重啟後用新位置，不用重新登入，對話還在", info.get("path") == new and info["move"]["phase"] == "switched" and "搬家測試" in json.dumps(chats, ensure_ascii=False), (info, chats))
    check("   刪掉舊的", req("POST", "/api/data/clean", {})[0] == 200 and not os.path.exists(os.path.join(HOME, ".xconsole", "xconsole.db"))
          and os.path.exists(os.path.join(HOME, ".xconsole", "fleet.json")))
    p.terminate()
    p.wait(10)
    os.rename(DISK, DISK + "-gone")
    p = up()
    check("4. 硬碟沒接上：掛一頁說明，不開空的資料庫", ready(want=503) and "沒有接上" in req("GET", "/", raw=True)[1]
          and not os.path.exists(DISK) and not os.path.exists(os.path.join(HOME, ".xconsole", "xconsole.db")))
    os.rename(DISK + "-gone", DISK)
    check("   接回來：自己恢復，資料都在", ready() and "搬家測試" in json.dumps(req("GET", "/api/chats")[1], ensure_ascii=False))
    p.terminate()
    p.wait(10)
    os.rename(DISK, DISK + "-gone")
    key, app = "k" * 64, port()
    p = subprocess.Popen([sys.executable, SRV, "--desktop", "--app-port", str(app)], env=ENV, stdin=subprocess.PIPE, stdout=LOG, stderr=LOG)
    p.stdin.write((key + "\n").encode())
    p.stdin.close()

    def app_req(path, data=None):
        for _ in range(100):
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{app}{path}", data=data, timeout=5) as r:
                    return r.status, r.read().decode("utf-8", "replace")
            except urllib.error.HTTPError as e:
                return e.code, e.read().decode("utf-8", "replace")
            except OSError:
                time.sleep(0.2)
        return 0, ""
    pointer = os.path.join(HOME, ".xconsole", "data-dir.json")
    st1, page = app_req("/")
    app_req("/reset", b"wrong")
    kept = bool(json.load(open(pointer, encoding="utf-8")))
    app_req("/reset", key.encode())
    check("5. 桌面版硬碟壞了：視窗裡有按鈕改回系統碟，鑰匙不對不理", st1 == 503 and "改用系統碟上的資料" in page and key not in page and kept
          and not json.load(open(pointer, encoding="utf-8")), (st1, kept))
    time.sleep(4)
    check("   改完自己繼續開起來", app_req("/")[0] == 200)
finally:
    p.terminate()
    p.wait(10)
if not OK:
    LOG.flush()
    with open(os.path.join(TMP, "console.log"), encoding="utf-8", errors="replace") as fh:
        print(fh.read()[-3000:])
print("\n全部通過" if OK else "\n有項目失敗")
sys.exit(0 if OK else 1)
