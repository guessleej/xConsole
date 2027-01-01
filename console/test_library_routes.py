#!/usr/bin/env python3
"""下載重試與資源回收筒的主控台路由：沒登入與一般使用者都不能用、只轉送認得的欄位、
存著的Hugging Face令牌自動補上但不進稽核、代理回的錯誤照實給畫面。
跑法：python3 test_library_routes.py（隔離的主控台，代理是假的，不連外）
"""
import json
import os
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

TMP = tempfile.mkdtemp(prefix="xc-libr-")
os.environ["HOME"] = TMP
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import xconsole_server as x  # noqa: E402

OK = True
TOK = "hf" + "_TestTokenThatMustNotLeak0123456789"
CALLS = []


def check(name, cond, detail=""):
    global OK
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"：{detail}" if detail and not cond else ""))
    OK = OK and bool(cond)


def fake_call(nid, path, method="GET", body=None, timeout=40):
    CALLS.append((nid, path, method, body))
    if path == "/library/trash":
        return 200, {"items": [], "days": 14, "total_gib": 0}
    if path.endswith("/restore") and body.get("id") == "ffffffffffff":
        return 409, {"error": "原本的位置已經有同名的檔"}
    return 200, {"ok": True, "name": "示範模型", "freed_gib": 1.5}


x.set_credentials("admin", "libr-test-pw")
x.call_node = fake_call
srv = ThreadingHTTPServer(("127.0.0.1", 0), x.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_address[1]}"


class Who:
    def __init__(self, user=None, pw=None):
        self.cookie = ""
        if user:
            self.req("POST", "/api/login", {"username": user, "password": pw})

    def req(self, method, path, body=None):
        r = urllib.request.Request(BASE + path, data=None if body is None else json.dumps(body).encode(), method=method,
                                   headers={"Content-Type": "application/json", "Cookie": self.cookie})
        try:
            resp = urllib.request.urlopen(r, timeout=20)
        except urllib.error.HTTPError as e:
            resp = e
        sc = resp.headers.get("Set-Cookie") or ""
        if sc.startswith("xconsole="):
            self.cookie = sc.split(";")[0]
        return resp.status, json.loads(resp.read() or b"{}")


admin = Who("admin", "libr-test-pw")
x.set_credentials("amy@cloudinfo.com.tw", "libr-user-pw", role="user")
amy = Who("amy@cloudinfo.com.tw", "libr-user-pw")

WRITES = [("/library/download/0a1b2c3d/retry", {}), ("/library/trash/restore", {"id": "a" * 12}),
          ("/library/trash/purge", {"all": True}), ("/library/trash/days", {"days": 7}),
          ("/library/move/check", {"path": "/mnt/new"}), ("/library/move", {"path": "/mnt/new"}), *((f"/library/move/{a}", {}) for a in
          ("pause", "resume", "abandon", "revert", "clean", "dismiss"))]
for p, b in WRITES:
    n0 = len(CALLS)
    a, c = Who().req("POST", "/api/node/n1" + p, b)[0], amy.req("POST", "/api/node/n1" + p, b)[0]
    check(f"沒登入與一般使用者不能用 {p}", a == 401 and c == 403 and len(CALLS) == n0, (a, c))
check("沒登入與一般使用者看不到回收筒", Who().req("GET", "/api/node/n1/library/trash")[0] == 401
      and amy.req("GET", "/api/node/n1/library/trash")[0] == 403)
check("搬移進度也一樣", Who().req("GET", "/api/node/n1/library/move")[0] == 401 and amy.req("GET", "/api/node/n1/library/move")[0] == 403)
check("主控台的資料放在哪：只有管理員看得到、搬得動", Who().req("GET", "/api/data")[0] == 401 and amy.req("GET", "/api/data")[0] == 403
      and amy.req("POST", "/api/data/move", {"path": "/tmp/x"})[0] == 403 and admin.req("GET", "/api/data")[1].get("is_default") is True)
check("管理員看得到回收筒", admin.req("GET", "/api/node/n1/library/trash")[1].get("days") == 14)
for p, b in WRITES:
    st, out = admin.req("POST", "/api/node/n1" + p, {**b, "evil": "x"})
    check(f"管理員可以用 {p}，只轉送認得的欄位", st == 200 and CALLS[-1][1] == p and "evil" not in (CALLS[-1][3] or {}), (st, out, CALLS[-1]))
st, out = admin.req("POST", "/api/node/n1/library/trash/restore", {"id": "f" * 12})
check("代理回的原因照實給畫面", st == 409 and "同名" in out["error"], out)
check("亂填的動作與編號：找不到", admin.req("POST", "/api/node/n1/library/trash/evil", {})[0] == 404
      and admin.req("POST", "/api/node/n1/library/download/..%2F..%2Fx/retry", {})[0] == 404)

x.hf_token = lambda: TOK
admin.req("POST", "/api/node/n1/library/download/0a1b2c3d/retry", {})
check("存著的Hugging Face令牌：重試時自動補上", CALLS[-1][3].get("token") == TOK, CALLS[-1])
x.hf_token = lambda: ""
admin.req("POST", "/api/node/n1/library/download/0a1b2c3d/retry", {"token": TOK})
check("  自己填的也送得到代理", CALLS[-1][3].get("token") == TOK)
dump = json.dumps(admin.req("GET", "/api/admin/audit?limit=100")[1], ensure_ascii=False)
check("稽核有記重試、還原、清空、改天數", all(k in dump for k in ("library.download_retry", "library.trash_restore", "library.trash_purge", "library.trash_days",
                                                  "library.move_start", "library.move_clean")))
check("  稽核裡沒有令牌", TOK not in dump)
srv.shutdown()
print("\n全部通過" if OK else "\n有項目失敗")
sys.exit(0 if OK else 1)
