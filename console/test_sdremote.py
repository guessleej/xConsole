#!/usr/bin/env python3
"""遠端畫圖服務連線層的自我檢查：本機起假的A1111與OpenAI相容服務（http與自簽https各一台），只測sdremote.py。
涵蓋：
- 網址：http只准私有位址或本機；不能帶帳密、查詢字串
- 金鑰只走Authorization標頭（A1111填「帳號:密碼」走Basic，其他走Bearer），網址與內文都沒有金鑰
- 不跟轉址；401、404、對方錯誤講人話而且遮掉金鑰
- https：自簽沒匯入CA驗不過，匯入對方的CA才過；原始碼沒有關閉驗證的寫法
- 產圖：A1111文生圖與參考圖重畫、OpenAI相容只收b64_json，只回網址的不去抓；回的不是圖片就丟掉
- 反向驗尺：每一道檢查都先拿會出錯的樣本確認抓得到
跑法：python3 test_sdremote.py（不連外、不碰正式環境）
"""
import base64
import json
import os
import re
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TMP = tempfile.mkdtemp(prefix="xc-sdremote-")
os.environ["XCONSOLE_HOME"] = TMP
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import sdremote  # noqa: E402
import tls  # noqa: E402

OK = True
KEY = "sdr-" + os.urandom(8).hex()
USERPASS = "artist:" + os.urandom(6).hex()
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
B64 = base64.b64encode(PNG).decode()


def check(name, cond, detail=""):
    global OK
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"：{detail}" if detail and not cond else ""))
    OK = OK and bool(cond)


class Fake:
    def __init__(self):
        self.reqs = []
        self.mode = "ok"


def handler(fk):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, st, obj, extra=None):
            data = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
            self.send_response(st)
            for k, v in (extra or {}).items():
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def handle_any(self, method):
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"null") if n else None
            fk.reqs.append({"method": method, "path": self.path, "auth": self.headers.get("Authorization"), "body": body})
            if fk.mode == "302":
                return self.reply(302, b"", {"Location": "http://8.8.8.8/steal"})
            if fk.mode == "401":
                return self.reply(401, {"detail": "Not authenticated"})
            if fk.mode == "500":
                return self.reply(500, {"error": {"message": f"boom with key {KEY}"}})
            p = self.path.split("?")[0]
            if p.endswith("/sdapi/v1/sd-models"):
                return self.reply(200, [{"title": "sdxl.safetensors [abc]"}, {"title": "bad<script>"}])
            if p.endswith("/sdapi/v1/progress"):
                return self.reply(200, {"progress": 0.5})
            if p.endswith("/sdapi/v1/interrupt"):
                return self.reply(200, {})
            if p.endswith(("/sdapi/v1/txt2img", "/sdapi/v1/img2img")):
                imgs = [base64.b64encode(b"<html>x</html>").decode()] if fk.mode == "html" else [B64, B64]
                return self.reply(200, {"images": imgs})
            if p.endswith("/models"):
                return self.reply(200, {"data": [{"id": "gpt-image-1"}, {"id": "flux-dev"}]})
            if p.endswith("/images/generations"):
                if fk.mode == "url":
                    return self.reply(200, {"data": [{"url": "http://169.254.169.254/latest/meta-data"}]})
                return self.reply(200, {"data": [{"b64_json": B64}]})
            return self.reply(404, {"detail": "Not Found"})

        def do_GET(self):
            self.handle_any("GET")

        def do_POST(self):
            self.handle_any("POST")
    return H


def serve(fk, ctx=None):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler(fk))
    srv.daemon_threads = True
    srv.handle_error = lambda *a: None
    if ctx:
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv.server_address[1]


def err_of(fn):
    try:
        fn()
    except sdremote.RemoteError as exc:
        return exc.msg
    return ""


PARAMS = {"prompt": "a cat", "negative": "", "width": 1024, "height": 1024, "steps": 20, "cfg": 7.0, "sampler": "euler_a",
          "seed": 42, "count": 2, "strength": 0.6}


def url_rules():
    check("網址：http本機可以、去掉結尾斜線", sdremote.check_url("http://127.0.0.1:7860/")[0] == "http://127.0.0.1:7860")
    check("  https可帶子路徑（OpenAI相容的 /v1）", sdremote.check_url("https://api.example.com/v1")[0] == "https://api.example.com/v1")
    check("  反向：http連公開位址不收（要https）", "https" in (sdremote.check_url("http://8.8.8.8:7860")[1] or ""))
    check("  反向：帶帳密、查詢字串、非http都不收", all(sdremote.check_url(u)[1] for u in
          ("http://a:b@127.0.0.1:7860", "http://127.0.0.1:7860/?key=1", "ftp://127.0.0.1", "", "http://127.0.0.1:99999")))


def a1111():
    fk = Fake()
    url = f"http://127.0.0.1:{serve(fk)}"
    conn = sdremote.Conn("a1111", url, USERPASS)
    names = sdremote.models(conn)
    check("A1111列模型（名稱過濾掉 < >）", names == ["sdxl.safetensors [abc]"], names)
    auth = fk.reqs[-1]["auth"] or ""
    check("  「帳號:密碼」走Basic標頭", auth == "Basic " + base64.b64encode(USERPASS.encode()).decode(), auth)
    check("  反向：網址沒有帳密", all(USERPASS not in r["path"] and USERPASS.split(":")[1] not in r["path"] for r in fk.reqs))
    got = sdremote.generate(conn, "sdxl.safetensors [abc]", PARAMS)
    last = fk.reqs[-1]
    check("文生圖：打txt2img、取回兩張PNG", last["path"] == "/sdapi/v1/txt2img" and [g[2] for g in got] == ["png", "png"], last["path"])
    b = last["body"]
    check("  參數對應：尺寸、步數、種子、張數、取樣方法換成A1111名稱、指定模型", b["width"] == 1024 and b["steps"] == 20 and b["seed"] == 42
          and b["batch_size"] == 2 and b["sampler_name"] == "Euler a" and b["override_settings"]["sd_model_checkpoint"] == "sdxl.safetensors [abc]"
          and b["override_settings_restore_afterwards"] is True and b["save_images"] is False, b)
    sdremote.generate(conn, "", {**PARAMS, "init": PNG, "sampler": "nope"})
    b = fk.reqs[-1]["body"]
    check("參考圖重畫：打img2img、帶圖與重繪強度；對不到的取樣方法不送", fk.reqs[-1]["path"] == "/sdapi/v1/img2img"
          and b["init_images"] == [B64] and b["denoising_strength"] == 0.6 and "sampler_name" not in b and "override_settings" not in b, b)
    check("進度：0～1", sdremote.progress(conn) == 0.5)
    fk.mode = "html"
    check("  反向：回的不是圖片就丟掉、講清楚", "PNG" in err_of(lambda: sdremote.generate(conn, "", PARAMS)))
    fk.mode = "302"
    msg = err_of(lambda: sdremote.models(conn))
    check("不跟轉址（免得把金鑰送到別處）", "不跟轉址" in msg and not any("steal" in r["path"] for r in fk.reqs), msg)
    fk.mode = "401"
    check("401講金鑰不對", "金鑰不對" in err_of(lambda: sdremote.models(conn)))
    fk.mode = "ok"
    check("404講介面類型或路徑不對、提示 --api", "--api" in err_of(lambda: conn.call("GET", "/sdapi/v1/options")))
    check("沒有金鑰就不送Authorization", (sdremote.models(sdremote.Conn("a1111", url)), fk.reqs[-1]["auth"])[1] is None)
    check("A1111填一般金鑰（沒有冒號）走Bearer", (sdremote.models(sdremote.Conn("a1111", url, KEY)), fk.reqs[-1]["auth"])[1] == "Bearer " + KEY)


def openai():
    fk = Fake()
    url = f"http://127.0.0.1:{serve(fk)}/v1"
    conn = sdremote.Conn("openai", url, KEY)
    check("OpenAI相容列模型", sdremote.models(conn) == ["gpt-image-1", "flux-dev"])
    check("  金鑰走Bearer、網址沒有金鑰", fk.reqs[-1]["auth"] == "Bearer " + KEY and all(KEY not in r["path"] for r in fk.reqs))
    got = sdremote.generate(conn, "gpt-image-1", PARAMS)
    b = fk.reqs[-1]["body"]
    check("產圖：/v1/images/generations、要b64_json、尺寸寫成WxH", fk.reqs[-1]["path"] == "/v1/images/generations"
          and b["response_format"] == "b64_json" and b["size"] == "1024x1024" and b["n"] == 2 and b["model"] == "gpt-image-1"
          and len(got) == 1, b)
    check("  內文沒有金鑰", all(KEY not in json.dumps(r["body"]) for r in fk.reqs))
    fk.mode = "url"
    n = len(fk.reqs)
    msg = err_of(lambda: sdremote.generate(conn, "", PARAMS))
    check("只回圖片網址：不去抓、講清楚要b64_json", "b64_json" in msg and len(fk.reqs) == n + 1, msg)
    fk.mode = "500"
    msg = err_of(lambda: sdremote.generate(conn, "", PARAMS))
    check("對方回500：帶出對方的訊息、遮掉金鑰", "boom" in msg and KEY not in msg, msg)
    check("OpenAI相容沒有進度可查", sdremote.progress(conn) is None)


def https():
    fk = Fake()
    cert, key = tls.generate_self_signed(["127.0.0.1"], cn="sdremote-test")
    cdir = tempfile.mkdtemp(dir=TMP)
    for n, d in (("c.pem", cert), ("k.pem", key)):
        with open(os.path.join(cdir, n), "wb") as fh:
            fh.write(d)
    port = serve(fk, tls.make_context(os.path.join(cdir, "c.pem"), os.path.join(cdir, "k.pem")))
    url = f"https://127.0.0.1:{port}/v1"
    msg = err_of(lambda: sdremote.models(sdremote.Conn("openai", url, KEY)))
    check("HTTPS：自簽沒匯入CA就驗不過，提示匯入對方的CA", "匯入對方的CA" in msg and not fk.reqs, msg)
    leaf = cert.split(b"-----END CERTIFICATE-----")[0] + b"-----END CERTIFICATE-----\n"
    names = sdremote.models(sdremote.Conn("openai", url, KEY, leaf.decode()))
    check("  匯入對方的憑證後通過（不是關掉驗證），金鑰走標頭", names == ["gpt-image-1", "flux-dev"] and fk.reqs[-1]["auth"] == "Bearer " + KEY)
    for f in ("sdremote.py", "comfy.py"):
        src = open(os.path.join(HERE, f), encoding="utf-8").read()
        check(f"  {f}沒有關閉驗證的寫法", not re.search(r"CERT_NONE|check_hostname\s*=\s*False|_create_unverified_context|verify\s*=\s*False", src))
    check("  反向：驗尺抓得到關閉驗證的寫法", re.search(r"CERT_NONE|check_hostname\s*=\s*False", "ctx.check_hostname = False") is not None)


def images_sniff():
    check("檔頭：PNG收、data URL也收", len(sdremote.images([B64, "data:image/png;base64," + B64])) == 2)
    check("  反向：HTML、壞base64、非字串、GIF都丟掉", sdremote.images([base64.b64encode(b"<svg>").decode(), "!!", 3,
                                                                base64.b64encode(b"GIF89a....").decode()]) == [])
    check("  一次最多4張", len(sdremote.images([B64] * 9)) == sdremote.MAX_COUNT)


url_rules()
a1111()
openai()
https()
images_sniff()
print("全部通過" if OK else "有項目失敗")
sys.exit(0 if OK else 1)
