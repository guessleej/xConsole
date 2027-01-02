#!/usr/bin/env python3
"""語音功能主控台端的自我檢查（代理用替身）：
1. 權限：沒登入都不行；一般使用者能做語音，不能安裝與移除元件；看不到存放路徑
2. 身分由主控台填：瀏覽器送的by、admin、執行端、套件清單一律不收，多的欄位丟掉
3. 稽核：安裝、上傳、送出、聲音樣本的同意聲明與雜湊、刪除；不寫內文
4. 聲音檔：整檔、Range、後半段、超出範圍、下載檔名（AI合成要標示、不合法字元拿掉）、代理中途斷掉
5. 匯出字幕的檔名與編碼；代理太舊時講人話
6. 執行端與套件清單跟主控台放在一起，安裝腳本都有帶；麥克風只開給自己的網頁
跑法：python3 test_voice.py
"""
import base64
import hashlib
import json
import os
import sys
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer

TMP = tempfile.mkdtemp(prefix="xc-voice-con-")
os.environ["HOME"] = TMP
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [HERE]
import voice as V  # noqa: E402
import xconsole_server as X  # noqa: E402

OK = True


def check(name, cond, detail=""):
    global OK
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"：{detail}" if detail and not cond else ""))
    OK = OK and bool(cond)


def main():
    X.set_credentials("admin", "voice-admin-pw")
    X.set_credentials("u1", "voice-user-pw", role="user")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), X.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    sent, reply = [], {}
    sound = bytes(range(256)) * 40          # 10240位元組，替身一次只給4000，逼主控台分段拿

    def call(nid, path, method="GET", body=None, timeout=40):
        sent.append((path, body))
        if path in reply:
            return reply[path]
        if path == "/voice/file":
            if body["name"] == "broken.mp3" and body["offset"]:
                return 502, {"error": "斷線"}
            at = body["offset"]
            if at > len(sound):
                return 416, {"error": "x", "size": len(sound)}
            return 200, {"b64": base64.b64encode(sound[at:at + 4000]).decode(), "size": len(sound), "mime": "audio/mpeg",
                         "title": "週會/錄音:1.wav", "ai": body["name"].startswith("voice")}
        return 200, {"ok": True, "id": "abcd1234", "root": "/secret", "disk_free_gib": 5, "setup": {"state": "running", "file": "x"},
                     "sha256": "f" * 64, "text": "1\n00:00:00,000 --> 00:00:01,000\n您好\n", "title": "週會", "jobs": [], "refs": []}
    X.call_node = call

    def client():
        jar = {}

        def req(method, path, body=None, headers=None, raw=False):
            r = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(), method=method)
            r.add_header("Content-Type", "application/json")
            for k, v in (headers or {}).items():
                r.add_header(k, v)
            if jar.get("v"):
                r.add_header("Cookie", "xconsole=" + jar["v"])
            try:
                resp = urllib.request.urlopen(r, timeout=20)
            except urllib.error.HTTPError as e:
                resp = e
            sc = resp.headers.get("Set-Cookie") or ""
            if sc.startswith("xconsole="):
                jar["v"] = sc.split(";")[0].split("=", 1)[1]
            if raw:
                try:
                    return resp.status, resp.headers, resp.read()
                except Exception as ex:  # noqa: BLE001
                    return resp.status, resp.headers, getattr(ex, "partial", b"")
            return resp.status, json.loads(resp.read() or b"{}")
        return req
    anon, adm, usr = client(), client(), client()
    N = "/api/node/n1/voice"

    # ---- 1. 權限
    tries = [("GET", "/status"), ("GET", "/jobs"), ("GET", "/refs"), ("GET", "/jobs/abcd1234"), ("GET", "/jobs/abcd1234/file/voice.mp3"),
             ("GET", "/jobs/abcd1234/export/srt")] + [("POST", "/" + a) for a in V.FIELDS]
    got = {p: anon(m, N + p, {} if m == "POST" else None)[0] for m, p in tries}
    check("沒登入：全部401", set(got.values()) == {401} and not sent, got)
    adm("POST", "/api/login", {"username": "admin", "password": "voice-admin-pw"})
    usr("POST", "/api/login", {"username": "u1", "password": "voice-user-pw"})
    got = {a: usr("POST", f"{N}/{a}", {"parts": ["clone"], "part": "clone"})[0] for a in V.FIELDS}
    check("一般使用者：不能安裝、取消安裝、移除元件，其餘都能", {a for a, c in got.items() if c == 403} == {"setup", "setup/cancel", "delete"}, got)
    st, out = usr("GET", N + "/status")
    check("一般使用者看狀態：沒有存放路徑與安裝細節", st == 200 and "root" not in out and "disk_free_gib" not in out and out["setup"] == {"state": "running"}, out)
    check("  管理員看得到", adm("GET", N + "/status")[1].get("root") == "/secret")
    check("不在清單裡的路徑是404", adm("GET", N + "/jobs/../x")[0] == 404 and adm("POST", N + "/file", {})[0] == 404
          and adm("GET", N + "/jobs/abcd1234/export/exe")[0] == 404)

    # ---- 2. 身分
    sent.clear()
    usr("POST", N + "/start", {"task": "tts", "text": "祕密內容", "voice": "kokoro:3", "by": "admin", "admin": True, "runner_b64": "eA==",
                               "runner_sha256": "0", "evil": 1})
    path, body = sent[-1]
    with open(os.path.join(HERE, "voice_runner.py"), "rb") as fh:
        src = fh.read()
    check("送出：帳號與身分照登入的填、執行端用主控台自己的、多的欄位丟掉", path == "/voice/start" and body["by"] == "u1" and body["admin"] is False
          and base64.b64decode(body["runner_b64"]) == src and body["runner_sha256"] == hashlib.sha256(src).hexdigest() and "evil" not in body)
    usr("GET", N + "/jobs?by=admin")
    check("讀清單：同樣照登入的填", sent[-1][1] == {"by": "u1", "admin": False}, sent[-1])
    usr("POST", N + "/upload", {"kind": "media", "name": "a.wav", "offset": 0, "total": 4, "b64": "AAAA", "by": "admin"})
    check("上傳：種類固定是語音", sent[-1][0] == "/lipsync/upload" and sent[-1][1]["kind"] == "voice" and sent[-1][1]["by"] == "u1", sent[-1])
    adm("POST", N + "/setup", {"parts": ["tts-zh"], "req_b64": "eA=="})
    check("安裝：套件清單用主控台自己的", base64.b64decode(sent[-1][1]["req_b64"]) == V.requirements() and sent[-1][1]["parts"] == ["tts-zh"])

    # ---- 3. 稽核
    usr("POST", N + "/ref/add", {"up": "a" * 16, "name": "我的聲音", "consent": True})
    usr("POST", N + "/start", {"task": "clone", "ref": "b" * 12, "text": "祕密內容", "language": "zh", "consent": True})
    usr("POST", N + "/edit", {"id": "abcd1234", "rows": [{"start": 0, "end": 1, "text": "祕密內容"}], "speakers": {}})
    log = json.dumps(X.STORE.audit_list(200), ensure_ascii=False)
    check("稽核記了每一種動作", all(f"voice.{a}" in log for a in ("setup", "start", "upload", "ref.add", "edit")), log[:300])
    check("  聲音樣本記了同意聲明與雜湊", V.CONSENT in log and "f" * 64 in log)
    check("  內文沒有寫進去", "祕密內容" not in log and base64.b64encode(src).decode()[:100] not in log)

    # ---- 4. 聲音檔
    F = N + "/jobs/abcd1234/file/"
    c, h, d = usr("GET", F + "voice.mp3", raw=True)
    check("整個檔：分段拿、接起來一樣", c == 200 and d == sound and h["Content-Type"] == "audio/mpeg" and h["Accept-Ranges"] == "bytes", (c, len(d)))
    for rng, want in (("bytes=0-99", sound[:100]), ("bytes=5000-", sound[5000:]), ("bytes=3990-8100", sound[3990:8101]), ("bytes=-50", sound[-50:])):
        c, h, d = usr("GET", F + "voice.mp3", headers={"Range": rng}, raw=True)
        check(f"  Range {rng}", c == 206 and d == want and h["Content-Range"].endswith(f"/{len(sound)}"), (c, len(d), h["Content-Range"]))
    c, h, d = usr("GET", F + "voice.mp3", headers={"Range": "bytes=99999-"}, raw=True)
    check("  超出範圍：416", c == 416 and h["Content-Range"] == f"bytes */{len(sound)}", c)
    c, h, d = usr("GET", F + "voice.mp3", headers={"Range": "bytes=abc"}, raw=True)
    check("  看不懂的Range當作整檔", c == 200 and d == sound)
    check("  平常不帶下載檔名", h["Content-Disposition"] is None and h["X-Content-Type-Options"] == "nosniff")
    _c, h, _d = usr("GET", F + "voice.mp3?download=1", raw=True)
    name = urllib.parse.unquote(h["Content-Disposition"].split("''")[1])
    check("  下載檔名：標AI合成、拿掉不能用的字元", name == "AI合成語音-週會 錄音 1.mp3", name)
    _c, h, _d = usr("GET", F + "vocals.wav?download=1", raw=True)
    name = urllib.parse.unquote(h["Content-Disposition"].split("''")[1])
    check("  不是合成的就不標", name == "週會 錄音 1-人聲.wav", name)
    c, h, d = usr("GET", F + "broken.mp3", raw=True)
    check("  代理中途斷掉：連線關掉，不裝作拿完了", len(d) == 4000 and int(h["Content-Length"]) == len(sound), len(d))
    reply["/voice/file"] = (404, {"error": "沒有這個檔案"})
    check("  沒有的檔案：404與說明", usr("GET", F + "voice.mp3") == (404, {"error": "沒有這個檔案"}))
    del reply["/voice/file"]

    # ---- 5. 匯出、舊代理
    c, h, d = usr("GET", N + "/jobs/abcd1234/export/srt?names=0", raw=True)
    check("匯出SRT：UTF-8帶BOM、檔名是標題、不帶名字", c == 200 and d.startswith(b"\xef\xbb\xbf1\n") and urllib.parse.quote("週會.srt") in h["Content-Disposition"]
          and sent[-1][1]["names"] is False, (c, d[:20], h["Content-Disposition"]))
    check("  VTT不能有BOM", not usr("GET", N + "/jobs/abcd1234/export/vtt", raw=True)[2].startswith(b"\xef\xbb\xbf"))
    reply["/voice/export"] = (200, {"text": "x", "title": "週會\r\nSet-Cookie: a=1"})
    for ext, mime in (("srt", "application/x-subrip"), ("vtt", "text/vtt"), ("txt", "text/plain")):
        c, h, d = usr("GET", N + f"/jobs/abcd1234/export/{ext}", raw=True)
        check(f"  {ext}：類型與副檔名正確，標題夾帶的換行進不了標頭", c == 200 and h["Content-Type"].startswith(mime) and "a=1" not in str(h.get("Set-Cookie"))
              and h["Content-Disposition"] == "attachment; filename*=UTF-8''" + urllib.parse.quote(f"週會 Set-Cookie  a=1.{ext}"), dict(h))
    del reply["/voice/export"]
    reply.update({"/voice/status": (404, {"error": "找不到"}), "/voice/start": (404, {"error": "找不到"})})
    for c, out in (usr("GET", N + "/status"), usr("POST", N + "/start", {"task": "tts"})):
        check("代理是舊版：講要更新代理", c == 409 and out.get("old_agent") and "更新代理" in out["error"], (c, out))

    # ---- 6. 安裝與標頭
    _c, h, _d = anon("GET", "/", raw=True)
    check("麥克風只開給自己的網頁，鏡頭照樣關", "microphone=(self)" in h["Permissions-Policy"] and "camera=()" in h["Permissions-Policy"])
    for f in ("install/install.sh", "install/install.ps1", "deploy_console.sh"):
        with open(os.path.join(ROOT, f), encoding="utf-8") as fh:
            text = fh.read()
        check(f"{f}有帶語音的三個檔", all(n in text for n in ("voice.py", "voice_runner.py", "voice_requirements.json")))
    check("執行端的標記跟代理認的一樣", b"xconsole-voice-runner" in src.split(b"\n", 2)[1])
    print("\n" + ("全部通過" if OK else "有項目沒過"))
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
