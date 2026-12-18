#!/usr/bin/env python3
"""使用金鑰的關卡（真的起主控台打HTTP）：
- 剛裝好：自動試用30天，什麼都能用
- 試用到期又沒有金鑰：看得到（GET照常），寫入一律403並帶activation；改密碼、輸入金鑰、問題回報、更新照樣能用
- 對外API（/v1）沒有金鑰也擋，回OpenAI格式的錯誤
- 只有管理員能輸入金鑰；輸入錯的講原因並寫稽核；輸入對的立刻能操作
- 到期：回到只能看；上傳大檔不讀本文直接關
跑法：python3 test_activation_gate.py（隔離 HOME，不連外）
"""
import datetime
import json
import os
import sys
import tempfile
import threading
import urllib.error
import urllib.request

os.environ.pop("XCONSOLE_TEST_ACTIVATION", None)
TMP = tempfile.mkdtemp(prefix="xc-act-")
os.environ["HOME"] = TMP
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "agent"))
from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey  # noqa: E402

import activation  # noqa: E402
import xconsole_server as x  # noqa: E402
from http.server import ThreadingHTTPServer  # noqa: E402

OK = True
PW = "act-admin-pass-2026"


def check(name, cond, detail=""):
    global OK
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"：{detail}" if detail and not cond else ""))
    OK = OK and bool(cond)


KEY = Ed25519PrivateKey.generate()
PUB = KEY.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
FORMAL = Ed25519PrivateKey.generate()
FPUB = FORMAL.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex()
x.ACTIVATION._keys = {"xcloudinfo-trial-2026-12": (PUB, ("trial-desktop", "trial-server")),
                      "xcloudinfo-key-2026-12": (FPUB, activation.KINDS)}
TODAY = activation.today()


def formal(days=29):
    return activation.make_token({"kind": "server", "to": "gate@cloudinfo.com.tw", "issued": TODAY.isoformat(),
                                  "expires": (TODAY + datetime.timedelta(days=days)).isoformat(), "serial": "XCK-2026-GATE09",
                                  "console_id": x.ACTIVATION.console_id}, "xcloudinfo-key-2026-12", FORMAL)


def trial(days=29, serial="XCT-2026-GATE01", issued=TODAY):
    return activation.make_token({"kind": "trial-server", "to": "gate@cloudinfo.com.tw", "issued": issued.isoformat(),
                                  "expires": (issued + datetime.timedelta(days=days)).isoformat(), "serial": serial,
                                  "console_id": None}, "xcloudinfo-trial-2026-12", KEY)


x.set_credentials("admin", PW)
srv = ThreadingHTTPServer(("127.0.0.1", 0), x.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_address[1]}"


class Client:
    def __init__(self):
        self.cookie = ""

    def req(self, method, path, body=None, headers=None, raw=None):
        data = raw if raw is not None else None if body is None else json.dumps(body).encode()
        r = urllib.request.Request(BASE + path, data=data, method=method)
        if body is not None:
            r.add_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            r.add_header(k, v)
        if self.cookie:
            r.add_header("Cookie", "xconsole=" + self.cookie)
        try:
            resp = urllib.request.urlopen(r, timeout=30)
        except urllib.error.HTTPError as e:
            resp = e
        except (ConnectionError, urllib.error.URLError) as e:
            return 0, {"error": str(e)}
        raw_out = resp.read()
        sc = resp.headers.get("Set-Cookie") or ""
        if sc.startswith("xconsole="):
            self.cookie = sc.split(";")[0].split("=", 1)[1]
        try:
            return resp.status, json.loads(raw_out or b"{}")
        except ValueError:
            return resp.status, {}


try:
    a = Client()
    check("沒有金鑰也能登入", a.req("POST", "/api/login", {"username": "admin", "password": PW})[0] == 200)
    st, me = a.req("GET", "/api/me")
    act = me.get("activation") or {}
    check("剛裝好：自動試用30天、版本是伺服器版", st == 200 and act.get("active") is True and act.get("auto") is True
          and act.get("days_left") == 30 and act.get("edition") == "server" and act.get("console_id"), me)
    check("試用中可以寫入", a.req("POST", "/api/groups", {"name": "試用中"})[0] == 200)

    # 試用到期：起算日往前推31天
    x.ACTIVATION._write(dict(x.ACTIVATION._doc, auto_trial=(TODAY - datetime.timedelta(days=31)).isoformat()))
    x.ACTIVATION._doc = x.ACTIVATION._read()
    st, me = a.req("GET", "/api/me")
    act = me.get("activation") or {}
    check("/api/me帶金鑰狀態：試用到期、只能看", st == 200 and act.get("active") is False and "30天試用已在" in (act.get("message") or ""), me)
    check("試用到期：GET照常", a.req("GET", "/api/fleet")[0] == 200 and a.req("GET", "/api/activation")[0] == 200)
    st, out = a.req("POST", "/api/groups", {"name": "教室一"})
    check("試用到期：寫入回403並標activation", st == 403 and out.get("activation") is True and "只能看" in out.get("error", ""), (st, out))
    st, out = a.req("POST", "/api/issues", {"text": "看不到模型", "urgent": False})
    check("試用到期：問題回報不擋", st != 403 or not out.get("activation"), (st, out))
    st, out = a.req("POST", "/api/node/n1/library/upload", headers={"Content-Type": "application/octet-stream",
                                                                       "X-XConsole-Upload": "1", "Content-Length": str(10 << 20)},
                    raw=b"\0" * (1 << 16))
    check("試用到期：上傳大檔不讀本文直接擋", st in (0, 403), (st, out))
    st, out = a.req("POST", "/v1/chat/completions", {"model": "m", "messages": []}, headers={"Authorization": "Bearer xc-nope"})
    check("試用到期：對外API回OpenAI格式的403", st == 403 and (out.get("error") or {}).get("type") == "activation_required", (st, out))

    # 輸入金鑰：錯的講原因、寫稽核
    st, out = a.req("POST", "/api/activation", {"key": ".".join(("XCK1", "abc", "def", "ghi"))})
    check("輸入錯的金鑰：400講原因", st == 400 and "金鑰" in out.get("error", ""), (st, out))
    st, out = a.req("POST", "/api/activation", {"key": activation.make_token(
        {"kind": "trial-desktop", "to": "a", "issued": TODAY.isoformat(), "expires": TODAY.isoformat(), "serial": "XCT-2026-GATE00",
         "console_id": None}, "xcloudinfo-trial-2026-12", KEY)})
    check("桌面版的試用金鑰不能用在伺服器版", st == 400 and "個人版（桌面版）的金鑰" in out.get("error", ""), (st, out))
    rows = x.STORE.db.execute("SELECT ok FROM audit WHERE action='activation.apply'").fetchall()
    check("輸入失敗寫進稽核", len(rows) == 2 and all(not r[0] for r in rows), rows)

    st, out = a.req("POST", "/api/activation", {"key": trial()})
    check("自動試用過的不能再套試用金鑰", st == 400 and "已經在試用了" in out.get("error", ""), (st, out))
    st, out = a.req("POST", "/api/activation", {"key": formal()})
    check("管理員輸入正式金鑰：立刻啟用", st == 200 and out.get("active") and out.get("days_left") == 29 and not out.get("trial"), (st, out))
    st, out = a.req("POST", "/api/groups", {"name": "教室一"})
    check("啟用後可以寫入", st == 200, (st, out))

    # 使用者角色看得到狀態、不能輸入金鑰
    st, o = a.req("POST", "/api/users/create", {"username": "u1@cloudinfo.com.tw", "display": "u1", "role": "user", "scope": []})
    u = Client()
    u.req("POST", "/api/login", {"username": "u1@cloudinfo.com.tw", "password": o.get("password")})
    u.req("POST", "/api/account/password", {"old": o.get("password"), "new": "user-pass-2026-long"})
    u.req("POST", "/api/login", {"username": "u1@cloudinfo.com.tw", "password": "user-pass-2026-long"})
    check("使用者看得到金鑰狀態", u.req("GET", "/api/activation")[0] == 200)
    st, out = u.req("POST", "/api/activation", {"key": trial()})
    check("使用者不能輸入金鑰", st == 403 and not out.get("activation"), (st, out))
    st, out = a.req("POST", "/v1/chat/completions", {"model": "m", "messages": []}, headers={"Authorization": "Bearer xc-nope"})
    check("啟用後對外API回到原本的金鑰檢查", st == 401, (st, out))
    st, out = a.req("POST", "/api/activation", {"key": trial(serial="XCT-2026-GATE02")})
    check("有了正式金鑰也不收試用金鑰", st == 400 and "已經在試用了" in out.get("error", ""), (st, out))
    check("重開主控台照樣認得", activation.Activation(x.STATE_DIR, "server", x.ACTIVATION.console_id, x.ACTIVATION._keys).active())

    # 到期：主控台的日期往後推，回到只能看
    real = activation.today
    activation.today = lambda: TODAY + datetime.timedelta(days=30)
    try:
        st, out = a.req("POST", "/api/groups", {"name": "教室二"})
        check("到期後回到只能看", st == 403 and out.get("activation") and "續約" in out.get("error", ""), (st, out))
        check("到期後改密碼不擋", a.req("POST", "/api/account/password", {"old": "x", "new": "y"})[1].get("activation") is None)
    finally:
        activation.today = real
finally:
    srv.shutdown()

print("全部通過" if OK else "有失敗")
sys.exit(0 if OK else 1)
