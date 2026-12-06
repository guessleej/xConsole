#!/usr/bin/env python3
"""推薦清單的線上更新與匯入（不連 GitHub：用本機假伺服器頂替 raw.githubusercontent.com）：
- 隨附的兩份清單本身要過得了檢查（不然線上更新會一直失敗）
- 不合格的清單整份不收：檔名有 ..、數字不是數字、用途亂寫、重複、不是陣列
- 管理者沒改過清單：直接換成線上那份
- 管理者改過清單：線上多出來的補在後面；移除過的不會跑回來；改過的照舊
- 舊版升上來（有存檔、沒有 seen）：以前移除、當時又沒有 added 標記的，不會因為這次改版跑回來
- 主控台換版後，舊版取回的線上清單不再用
- 端點：只有管理員能用；立即檢查、匯入、自動開關都寫稽核；連不上 GitHub 時講人話
跑法：python3 test_catalog_online.py
"""
import http.server
import json
import os
import sys
import tempfile
import threading
import urllib.error
import urllib.request

TMP = tempfile.mkdtemp(prefix="xc-catonline-")
os.environ["HOME"] = TMP
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "agent")]

OK = True


def check(name, cond, detail=""):
    global OK
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"：{detail}" if detail and not cond else ""))
    OK = OK and bool(cond)


BUNDLED = json.load(open(os.path.join(HERE, "catalog_default.json"), encoding="utf-8"))
SD_BUNDLED = json.load(open(os.path.join(HERE, "sd_catalog_default.json"), encoding="utf-8"))
NEW = {"repo": "xCloudinfo/New-Model-GGUF", "title": "新模型", "use": "chat", "vendor": "云碩", "desc": "測試用", "tags": ["繁中"],
       "match": "", "quants": [{"stem": "model-Q4_K_M", "quant": "Q4_K_M", "size_gib": 4.2}], "added": "2026-12"}
NEW2 = {**NEW, "repo": "xCloudinfo/Another-GGUF", "title": "另一顆"}

# ---- 假的 GitHub 原始檔：/<repo>/<ref>/<path>
SERVE = {"console/catalog_default.json": BUNDLED + [NEW], "console/sd_catalog_default.json": SD_BUNDLED}
HITS = []


class FakeGH(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        HITS.append((self.path, self.headers.get("Accept")))
        path = self.path.split("/main/", 1)[-1] if self.path.startswith("/guessleej/xConsole/main/") else ""
        if path not in SERVE:
            self.send_response(404)
            self.end_headers()
            return
        data = SERVE[path] if isinstance(SERVE[path], bytes) else json.dumps(SERVE[path]).encode()
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


gh = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeGH)
threading.Thread(target=gh.serve_forever, daemon=True).start()
os.environ["XCONSOLE_GH_RAW"] = f"http://127.0.0.1:{gh.server_address[1]}"

import recommend as R  # noqa: E402


def main():
    # ---- 檢查
    rows, err = R.check_catalog_rows(BUNDLED)
    check("隨附的對話模型清單過得了檢查，內容原封不動", err is None and rows == BUNDLED, err)
    rows, err = R.check_catalog_rows(SD_BUNDLED, sd=True)
    check("隨附的畫圖與影片清單過得了檢查", err is None and len(rows) == len(SD_BUNDLED), err)
    bad = [
        ("不是陣列", {"repo": "a/b"}),
        ("空的", []),
        ("檔名有 ..", [{**NEW, "quants": [{"stem": "../../etc/passwd", "quant": "Q4", "size_gib": 1}]}]),
        ("大小不是數字", [{**NEW, "quants": [{"stem": "m-Q4", "quant": "Q4", "size_gib": "1"}]}]),
        ("用途亂寫", [{**NEW, "use": "hack"}]),
        ("repo 格式不對", [{**NEW, "repo": "https://evil.example/x"}]),
        ("同一顆列兩次", [NEW, NEW]),
        ("profile 塞物件", [{**NEW, "profile": {"arch": {"x": 1}}}]),
        ("畫圖清單 parts 不是物件", [{**SD_BUNDLED[0], "parts": ["x"]}]),
    ]
    for name, raw in bad:
        _, err = R.check_catalog_rows(raw, sd=name.startswith("畫圖"))
        check(f"不合格整份不收：{name}", bool(err), "竟然收了")
    _, err = R.check_catalog_rows([{**NEW, "evil": "x"}])
    got, _ = R.check_catalog_rows([{**NEW, "evil": "x"}])
    check("認不得的欄位丟掉", err is None and "evil" not in got[0])

    # ---- 合併規則
    d = tempfile.mkdtemp(dir=TMP)
    cat = R.Catalog(os.path.join(d, "c.json"), os.path.join(HERE, "catalog_default.json"), version="2026.12.3")
    added = cat.apply_online(BUNDLED + [NEW], "github")
    check("沒改過清單：換上線上那份，新的那顆列為新增", [a["repo"] for a in added] == [NEW["repo"]]
          and cat.load()[-1]["repo"] == NEW["repo"], added)
    check("同一份再套一次：沒有新模型", cat.apply_online(BUNDLED + [NEW], "github") == [])

    d = tempfile.mkdtemp(dir=TMP)
    cat = R.Catalog(os.path.join(d, "c.json"), os.path.join(HERE, "catalog_default.json"), version="2026.12.3")
    first = BUNDLED[0]["repo"]
    cat.upsert({"repo": first, "title": "管理者改的名字"})
    cat.delete(BUNDLED[1]["repo"])
    cat.apply_online(BUNDLED + [NEW, NEW2], "github")
    now = cat.load()
    repos = [r["repo"] for r in now]
    check("改過清單：線上多出來的補在後面", repos[-2:] == [NEW["repo"], NEW2["repo"]], repos[-3:])
    check("改過清單：管理者改的名字照舊", now[0]["title"] == "管理者改的名字")
    check("改過清單：移除過的不會跑回來", BUNDLED[1]["repo"] not in repos)
    cat.delete(NEW2["repo"])
    cat.apply_online(BUNDLED + [NEW, NEW2], "github")
    check("線上補進來的再移除，下次更新也不會跑回來", NEW2["repo"] not in [r["repo"] for r in cat.load()])

    # 舊版升上來：存檔裡少了一顆（以前移除的、沒有 added 標記，所以沒記在 removed），也沒有 seen
    d = tempfile.mkdtemp(dir=TMP)
    old = [dict(r) for r in BUNDLED if r["repo"] != BUNDLED[2]["repo"]]
    json.dump(old, open(os.path.join(d, "c.json"), "w"))
    cat = R.Catalog(os.path.join(d, "c.json"), os.path.join(HERE, "catalog_default.json"), version="2026.12.3")
    cat.apply_online(BUNDLED + [NEW], "github")
    repos = [r["repo"] for r in cat.load()]
    check("舊版升上來：以前移除的不會跑回來，新的那顆補上", BUNDLED[2]["repo"] not in repos and NEW["repo"] in repos)

    cat2 = R.Catalog(os.path.join(d, "c.json"), os.path.join(HERE, "catalog_default.json"), version="2027.1.1")
    check("主控台換版後不用舊版取回的線上清單", NEW["repo"] not in [r["repo"] for r in cat2.defaults()])

    # ---- 端點
    import xconsole_server as x
    x.set_credentials("admin", "catalog-admin-pass-2026")
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), x.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"

    def call(method, path, body=None, cookie=""):
        req = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None, method=method,
                                     headers={"Content-Type": "application/json", "Cookie": cookie,
                                              "X-Requested-With": "xconsole", "Origin": base})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, json.loads(r.read() or b"{}"), r.headers
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}"), e.headers

    code, out, _ = call("GET", "/api/catalog/online")
    check("沒登入讀不到", code == 401, code)
    code, out, h = call("POST", "/api/login", {"username": "admin", "password": "catalog-admin-pass-2026"})
    cookie = (h.get("Set-Cookie") or "").split(";", 1)[0]
    check("管理員登入", code == 200, out)
    code, st, _ = call("GET", "/api/catalog/online", cookie=cookie)
    check("狀態：預設每天自動更新、還沒更新過", code == 200 and st["auto"] is True and not st["text"]["fetched"], st)
    code, out, _ = call("POST", "/api/catalog/online/check", {}, cookie)
    check("立即檢查：新的那顆列出來", code == 200 and [a["repo"] for a in out["added"]["text"]] == [NEW["repo"]], out)
    check("向 GitHub 要的是 main 的原始檔", any(p == "/guessleej/xConsole/main/console/catalog_default.json" for p, _ in HITS), HITS[:2])
    code, cat_now, _ = call("GET", "/api/catalog", cookie=cookie)
    check("推薦清單裡有新的那顆", NEW["repo"] in [r["repo"] for r in cat_now["items"]])

    SERVE["console/catalog_default.json"] = [{**NEW, "quants": [{"stem": "../x", "quant": "Q4", "size_gib": 1}]}]
    code, out, _ = call("POST", "/api/catalog/online/check", {}, cookie)
    check("線上清單被竄改：對話清單不換，錯誤講出原因", "沒通過檢查" in "".join(out.get("errors") or [out.get("error", "")]), out)
    code, cat_now, _ = call("GET", "/api/catalog", cookie=cookie)
    check("竄改的那份沒有換上", NEW["repo"] in [r["repo"] for r in cat_now["items"]])

    code, out, _ = call("POST", "/api/catalog/online/import", {"kind": "text", "rows": BUNDLED + [NEW, NEW2]}, cookie)
    check("匯入清單檔：新的那顆列出來", code == 200 and [a["repo"] for a in out["added"]["text"]] == [NEW2["repo"]], out)
    code, out, _ = call("POST", "/api/catalog/online/import", {"kind": "evil", "rows": []}, cookie)
    check("匯入：種類亂寫回 400", code == 400, out)
    code, out, _ = call("POST", "/api/catalog/online/import", {"kind": "text", "rows": "x"}, cookie)
    check("匯入：不是陣列回 400", code == 400, out)

    code, st, _ = call("POST", "/api/catalog/online/auto", {"on": False}, cookie)
    check("關掉自動更新", code == 200 and st["auto"] is False and x.fleet().get("catalog_auto") is False, st)

    gh.shutdown()
    gh.server_close()
    code, out, _ = call("POST", "/api/catalog/online/check", {}, cookie)
    check("連不上 GitHub：回 502、提示改用匯入", code == 502 and "匯入清單檔" in out.get("error", ""), out)

    fail = next(r for r in x.STORE.audit_list(200) if r["action"] == "catalog.online.check")
    check("檢查失敗的稽核記成失敗，並寫出原因", not fail["ok"] and "連不上" in json.dumps(fail["detail"], ensure_ascii=False), fail)
    acts = [r["action"] for r in x.STORE.audit_list(200)]
    check("立即檢查、匯入、自動開關都寫稽核",
          {"catalog.online.check", "catalog.online.import", "catalog.online.auto"} <= set(acts), sorted(set(acts))[:20])

    srv.shutdown()
    print("\n全部通過" if OK else "\n有項目失敗")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
