"""遠端更新（清單 #30）：install/app_updater.py 與代理的端點。不連外、不裝任何東西：GitHub 換成本機假站，安裝動作換成記錄。

一、問 GitHub：依這台挑對的安裝檔、沒有官方 sha256 不下載、預覽版不裝、沒有這一版講清楚。
二、下載：sha256 對不上就刪掉不裝、對得上才放上。
三、整個流程：沒裝桌面App略過、已是這一版直接完成、使用者開著App就等、裝完再查版本還舊算失敗、裝完是新版算完成；
    結果寫成別人改不了的狀態檔，帶要求編號。
四、root 讀要求檔：符號連結、太大的檔、內容不是物件都拒絕；同一筆已有結果不重做。
五、Windows：誰登入、誰開著App由 PowerShell 回報（單一物件也要能讀）；沒登入、開著App的等，其他人以自己的身分裝，結束碼不是 0 算失敗。
六、代理：換版留上一版、退回上一版（再按一次回到剛才那版）、沒有上一版回 404、上一版編譯不過不退；
    桌面App元件不是 root 擁有或是桌面版內建的代理就不用；要求檔只寫版本號與編號，格式不對擋下。
跑法：python3 test/test_app_update.py
"""
import base64
import hashlib
import http.server
import json
import os
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FAILS = []
WIN = os.name == "nt"


def check(name, cond, detail=""):
    print(("通過 " if cond else "失敗 ") + name + ("" if cond else f"：{str(detail)[:400]}"), flush=True)
    if not cond:
        FAILS.append(name)


# ---- 假 GitHub
FILES = {"xConsole_2026.12.1_x64-setup.exe": b"MZ-setup-x64", "xConsole_2026.12.1_aarch64.dmg": b"dmg-arm",
         "xConsole_2026.12.1_amd64.deb": b"deb-amd64", "xConsole_2026.12.1_x64.dmg": b"dmg-x64"}
REL = {}


AUTH = []


class GH(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):  # noqa: N802
        AUTH.append((self.path, self.headers.get("Authorization")))
        if self.path.startswith("/dl/"):
            body = FILES.get(self.path[4:], b"")
            if self.path.endswith("tampered.exe"):
                body = b"not-what-github-said"
            self.send_response(200)
        elif self.path in REL:
            body = json.dumps(REL[self.path]).encode()
            self.send_response(200)
        else:
            body = b'{"message":"Not Found"}'
            self.send_response(404)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), GH)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_address[1]}"
os.environ["XCONSOLE_GH_API"] = BASE
os.environ["XCONSOLE_UPDATE_REPO"] = "guessleej/xConsole"


def asset(name, digest=True):
    d = {"name": name, "browser_download_url": f"{BASE}/dl/{name}", "size": len(FILES.get(name, b"x"))}
    if digest:
        d["digest"] = "sha256:" + hashlib.sha256(FILES.get(name, b"")).hexdigest()
    return d


REL["/repos/guessleej/xConsole/releases/tags/v2026.12.1"] = {"tag_name": "v2026.12.1", "assets": [asset(n) for n in FILES]}
REL["/repos/guessleej/xConsole/releases/tags/v2026.12.2"] = {"tag_name": "v2026.12.2",
                                                            "assets": [asset("xConsole_2026.12.2_x64-setup.exe", False)]}
REL["/repos/guessleej/xConsole/releases/tags/v2026.12.3"] = {"tag_name": "v2026.12.3", "prerelease": True, "assets": []}

sys.path.insert(0, os.path.join(ROOT, "install"))
import app_updater as U  # noqa: E402

# ---- 一、問 GitHub
U.platform.machine = lambda: "AMD64"
U.OS = "windows"
name, url, sha = U.release_asset("2026.12.1")
check("Windows x64：挑 x64-setup.exe，帶官方 sha256", name == "xConsole_2026.12.1_x64-setup.exe"
      and sha == hashlib.sha256(FILES[name]).hexdigest())
U.OS = "darwin"
U.platform.machine = lambda: "arm64"
check("macOS Apple Silicon：挑 aarch64.dmg", U.release_asset("2026.12.1")[0] == "xConsole_2026.12.1_aarch64.dmg")
U.OS = "linux"
U.platform.machine = lambda: "x86_64"
check("Linux x86_64：挑 amd64.deb", U.release_asset("2026.12.1")[0] == "xConsole_2026.12.1_amd64.deb")
AUTH.clear()
U.release_asset("2026.12.1")
check("  沒放權杖：不帶 Authorization", AUTH and AUTH[-1][1] is None, AUTH)
tdir = tempfile.mkdtemp()
with open(os.path.join(tdir, "github-token"), "w", encoding="utf-8") as fh:
    fh.write(" ghs_" + "x" * 400 + " \n")       # GitHub 的權杖可以超過三百個字元
AUTH.clear()
U.release_asset("2026.12.1", U.gh_token(tdir))
check("  狀態資料夾放了權杖（長的也整個讀）：只在問發行頁時帶上", AUTH == [("/repos/guessleej/xConsole/releases/tags/v2026.12.1", "Bearer ghs_" + "x" * 400)]
      and U.gh_token(tempfile.mkdtemp()) is None, AUTH)


def err(fn, *a):
    try:
        fn(*a)
        return ""
    except RuntimeError as ex:
        return str(ex)


U.OS = "windows"
U.platform.machine = lambda: "AMD64"
check("沒有官方 sha256：不下載", "sha256" in err(U.release_asset, "2026.12.2"))
check("預覽版：不裝", "不是正式版" in err(U.release_asset, "2026.12.3"))
check("GitHub 上沒有這一版：講清楚", "沒有 v2026.9.9" in err(U.release_asset, "2026.9.9"))
U.platform.machine = lambda: "ARM64"
check("這台的架構沒有安裝檔：講清楚", "用得到的安裝檔" in err(U.release_asset, "2026.12.1"))
U.platform.machine = lambda: "AMD64"

# ---- 二、下載
W = tempfile.mkdtemp(prefix="xc-appupd-")
dest = os.path.join(W, "a.exe")
check("sha256 對不上：刪掉、不放上", "不一樣" in err(U.download, f"{BASE}/dl/tampered.exe", sha, dest)
      and not os.path.exists(dest) and not os.path.exists(dest + ".part"))
U.download(url, sha, dest)
check("sha256 對得上：放上", open(dest, "rb").read() == FILES[name])

# ---- 三、整個流程（安裝動作換成記錄）
ROWS = []
DID = []
U.installed = lambda: [dict(r) for r in ROWS]


def fake_win(setup, rows):
    DID.append((os.path.basename(setup), [r["user"] for r in rows]))
    for r in ROWS:
        if r["user"] in [x["user"] for x in rows] and r["logged_on"] and not r["running"]:
            r["version"] = "2026.12.1"
    waits = [f"{r['user']}：正開著 xConsole" for r in rows if r["running"]]
    return waits, []


U.install_windows = fake_win
SD = os.path.join(W, "status")
check("沒裝桌面App：略過", U.run("2026.12.1", "c1", SD) == "skipped" and U.load_status(SD)["id"] == "c1")
ROWS[:] = [{"user": "PC01\\amy", "version": "2026.12.1", "logged_on": True, "running": False}]
check("已經是這一版：直接完成，不下載", U.run("2026.12.1", "c2", SD) == "done" and not DID)
ROWS[:] = [{"user": "PC01\\amy", "version": "2026.11.19", "logged_on": True, "running": True},
           {"user": "PC01\\bob", "version": "2026.11.19", "logged_on": True, "running": False}]
st = U.run("2026.12.1", "c3", SD)
s = U.load_status(SD)
check("有人開著App：沒開的先裝、開著的等（狀態寫等待並說明）", st == "waiting" and "amy" in s["detail"]
      and ROWS[1]["version"] == "2026.12.1" and ROWS[0]["version"] == "2026.11.19", s)
check("  安裝檔用的是核對過的那一份", DID[-1][0] == "xConsole_2026.12.1_x64-setup.exe")
ROWS[0]["running"] = False
check("  關掉App後再請一次：裝完、結果是完成", U.run("2026.12.1", "c3", SD) == "done" and U.load_status(SD)["state"] == "done")
check("  做完把下載的檔清掉", not os.path.exists(os.path.join(SD, "dl")))
U.install_windows = lambda setup, rows: ([], [])
ROWS[:] = [{"user": "PC01\\amy", "version": "2026.11.19", "logged_on": True, "running": False}]
check("裝完再查版本還是舊的：算失敗並寫出是誰", U.run("2026.12.1", "c4", SD) == "failed" and "amy" in U.load_status(SD)["detail"])
check("版本號格式不對：不做", U.run("12.1; rm -rf /", "c5", SD) == "failed")
check("要求編號格式不對：不做", U.run("2026.12.1", "../../x", SD) == "failed")
if not WIN:
    check("狀態檔只有root與代理讀得到（其他帳號讀不到使用者名單）", oct(os.stat(os.path.join(SD, "status.json")).st_mode & 0o777) == "0o640")

# ---- 四、root 讀要求檔
if not WIN:
    req = os.path.join(W, "req.json")
    json.dump({"version": "2026.12.1", "id": "abc"}, open(req, "w"))
    check("讀要求檔：只取版本號與編號", U.read_request(req) == ("2026.12.1", "abc"))
    link = os.path.join(W, "link.json")
    os.symlink(req, link)
    try:
        U.read_request(link)
        ok = False
    except OSError:
        ok = True
    check("要求檔是符號連結：拒絕（不讓一般帳號指到別的檔）", ok)
    big = os.path.join(W, "big.json")
    open(big, "w").write(" " * 5000)
    try:
        U.read_request(big)
        ok = False
    except ValueError:
        ok = True
    check("要求檔太大：拒絕", ok)
    lst = os.path.join(W, "list.json")
    open(lst, "w").write("[1,2]")
    try:
        U.read_request(lst)
        ok = False
    except ValueError:
        ok = True
    check("要求檔內容不是物件：拒絕", ok)
    U.save_status(SD, {"id": "abc", "state": "done"})
    ran = []
    real_run, U.run = U.run, lambda *a: ran.append(a) or "done"
    check("同一筆要求已有結果：不重做", U.serve(req, SD) == 0 and not ran)
    json.dump({"version": "2026.12.1", "id": "abd"}, open(req, "w"))
    check("新的一筆：照做", U.serve(req, SD) == 0 and ran == [("2026.12.1", "abd", SD)])
    U.save_status(SD, {"id": "abd", "state": "waiting"})
    check("同一筆還在等：再試一次", U.serve(req, SD) == 0 and len(ran) == 2)
    U.run = real_run

# ---- 五、Windows：誰登入、誰開著
import importlib  # noqa: E402

U2 = importlib.reload(U)
U2.OS = "windows"
U2.powershell = lambda script, env=None, timeout=120: (0, json.dumps(
    {"sid": "S-1-5-21-1", "user": "PC01\\amy", "version": "2026.11.19.0", "logged_on": True, "running": False}), "")
rows = U2.installed()
check("PowerShell 只回一個物件也讀得懂；版本取前三段", rows == [{"sid": "S-1-5-21-1", "user": "PC01\\amy", "version": "2026.11.19",
                                                                    "logged_on": True, "running": False}], rows)
RAN = []


def fake_ps(script, env=None, timeout=120):
    RAN.append(env["XC_USER"])
    return (0, "0\n", "") if env["XC_USER"] != "PC01\\bad" else (0, "1603\n", "")


U2.powershell = fake_ps
U2.sh = lambda cmd, timeout=120, env=None: (0, "", "")
waits, fails = U2.install_windows("C:\\x\\setup.exe", [
    {"user": "PC01\\amy", "sid": "1", "logged_on": True, "running": False},
    {"user": "PC01\\bob", "sid": "2", "logged_on": False, "running": False},
    {"user": "PC01\\cat", "sid": "3", "logged_on": True, "running": True},
    {"user": "PC01\\bad", "sid": "4", "logged_on": True, "running": False}])
check("Windows：登入中且沒開App的才以自己的身分裝", RAN == ["PC01\\amy", "PC01\\bad"], RAN)
check("  沒登入的等登入、開著App的等關掉", len(waits) == 2 and "等這位使用者登入" in waits[0] and "關掉後" in waits[1], waits)
check("  安裝程式結束碼不是 0：算失敗並寫出結束碼", fails == ["PC01\\bad：安裝程式結束碼 1603"], fails)
check("  排程工作以登入互動身分、一般權限執行，跑完刪掉", "LogonType Interactive" in U2.WIN_RUN_AS_PS
      and "RunLevel Limited" in U2.WIN_RUN_AS_PS and "Unregister-ScheduledTask" in U2.WIN_RUN_AS_PS)
check("  安裝檔只開放這一個檔給使用者讀", "*S-1-5-32-545:(RX)" in open(U2.__file__, encoding="utf-8").read())

# ---- 六、代理
os.environ["XCONSOLE_HOME"] = os.path.join(W, "agent-home")
sys.path.insert(0, os.path.join(ROOT, "agent"))
import xconsole_agent as A  # noqa: E402

AF = os.path.join(W, "agent", "xconsole_agent.py")
os.makedirs(os.path.dirname(AF))
V1 = b"# xconsole-agent v1\nX = 1\n"
open(AF, "wb").write(V1)
A.AGENT_FILE = AF
EXITS = []
A.os._exit = EXITS.append                # 換版後代理會結束讓服務重啟：測試裡只記下結束碼
check("還沒更新過：沒有上一版可以退回（404）", A.self_rollback()[0] == 404)
V2 = b"# xconsole-agent v2\nX = 2\n"
code, out = A.self_update({"code": base64.b64encode(V2).decode(), "sha256": hashlib.sha256(V2).hexdigest()})
import time as _t  # noqa: E402

for _ in range(40):
    if EXITS:
        break
    _t.sleep(0.1)
check("換版：寫上新版、舊的留成上一版、結束讓服務重啟（結束碼 3）", code == 200 and open(AF, "rb").read() == V2
      and open(AF + ".bak", "rb").read() == V1 and EXITS == [3], (code, out, EXITS))
code, out = A.self_rollback()
check("退回上一版：換回 v1、回報 v1 的 sha256", code == 200 and open(AF, "rb").read() == V1
      and out["sha256"] == hashlib.sha256(V1).hexdigest())
code, out = A.self_rollback()
check("  再按一次：回到剛才那版", code == 200 and open(AF, "rb").read() == V2)
open(AF + ".bak", "wb").write(b"def (:\n")
code, out = A.self_rollback()
check("上一版編譯不過：不退回，現在這份不動", code == 400 and open(AF, "rb").read() == V2 and not os.path.exists(AF + ".new"))

A.DESKTOP_AGENT = True
check("桌面版內建的代理：不支援遠端更新桌面App，請在App裡更新", "App裡" in A.app_state()[1]["why"])
A.DESKTOP_AGENT = False
A.APP_ROOT_HELPER[A.OS] = os.path.join(W, "沒有這個檔.py")    # Windows 看代理旁邊，測試裡的代理旁邊也沒有
check("沒有更新元件（舊安裝程式裝的）：講怎麼補", "重裝" in A.app_state()[1]["why"])
if not WIN:
    helper = os.path.join(W, "app_updater.py")
    open(helper, "w").write(open(U.__file__, encoding="utf-8").read())
    A.APP_ROOT_HELPER[A.OS] = helper
    check("更新元件不是 root 擁有：不載入", "root" in A.app_state()[1]["why"])
A.app_module = lambda: (U2, None)
A.APP_INFO.update(at=0, rows=None, busy=False)
U2.installed = lambda: [{"user": None, "version": "2026.11.19", "running": False, "logged_on": True}]
A.APP_ROOT_STATUS[A.OS] = os.path.join(W, "root-status")
check("格式不對的要求：擋下", A.app_request({"version": "2026.12.1 && x", "id": "a"})[0] == 400
      and A.app_request({"version": "2026.12.1", "id": "a/b"})[0] == 400)
if not WIN:
    code, out = A.app_request({"version": "2026.12.1", "id": "abc123", "extra": "忽略"})
    req = json.load(open(A.APP_REQUEST))
    check("Linux／macOS：只寫版本號與編號到要求檔，交給 root 那一份", code == 200 and set(req) == {"version", "id", "at"}
          and req["id"] == "abc123")
    U2.save_status(A.app_status_dir(), {"id": "abc123", "state": "waiting", "detail": "等關App"})
    st = A.app_state()[1]
    check("  讀得到 root 寫的結果與各使用者的版本", st["supported"] and st["status"]["state"] == "waiting"
          and st["installed"][0]["version"] == "2026.11.19", st)

print("全部通過" if not FAILS else f"失敗 {len(FAILS)} 項：{FAILS}")
sys.exit(1 if FAILS else 0)
