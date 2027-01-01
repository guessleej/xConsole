#!/usr/bin/env python3
"""第5批畫圖與影片的自我檢查（不連外、不碰正式環境、不下載模型）。
涵蓋：
1. 遠端畫圖服務（主控台實跑＋本機假A1111）：金鑰AES-256-GCM加密落地、不回給瀏覽器、只走Authorization標頭；
   換網址不沿用舊金鑰；使用者看不到網址、不能設定；產圖、取回、取消、他人看不到；作品加密存放；刪帳號一起刪；稽核
2. LoRA：挑選（強度0～1.5、最多8個、名稱要在資料夾裡）、sd-cli參數、上傳只收safetensors且看檔頭
3. 首尾幀與多圖參考的sd-cli參數；影片長度最長20秒
4. 匯入模型檔：從檔名認家族、組好規格（主體用本機檔、其他元件照主體位元數）
5. 畫面邏輯（node實跑）：圖片與影片尺寸、秒數換格數、參考圖比例、對話挑改圖／圖生影片模型、畫布縮放與擺放
跑法：python3 test_draw_batch5.py
"""
import base64
import json
import os
import re
import secrets
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TMP = tempfile.mkdtemp(prefix="xc-b5-")
os.environ["XCONSOLE_HOME"] = TMP
os.environ["HOME"] = TMP
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "agent")]
import recommend as R  # noqa: E402
import xconsole_server as X  # noqa: E402
import xconsole_agent as A  # noqa: E402

OK = True
KEY = "b5-" + secrets.token_urlsafe(12)
ADMIN_PW = secrets.token_urlsafe(16)
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
B64 = base64.b64encode(PNG).decode()


def check(name, cond, detail=""):
    global OK
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"：{detail}" if detail and not cond else ""))
    OK = OK and bool(cond)


def wait(fn, secs=15):
    end = time.time() + secs
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.1)
    return None


def err(fn):
    try:
        fn()
    except ValueError as exc:
        return str(exc)
    return ""


# ================================================================ 1. 遠端畫圖服務

class FakeA1111:
    def __init__(self):
        self.reqs = []
        self.hold = threading.Event()
        self.hold.set()
        self.interrupted = threading.Event()


def fake_handler(fk):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, obj):
            data = json.dumps(obj).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            fk.reqs.append({"path": self.path, "auth": self.headers.get("Authorization")})
            if self.path.startswith("/sdapi/v1/sd-models"):
                return self.reply([{"title": "sdxl"}])
            return self.reply({"progress": 0.4})

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            fk.reqs.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
            if self.path.endswith("/interrupt"):
                fk.interrupted.set()
                fk.hold.set()
                return self.reply({})
            fk.hold.wait(20)
            return self.reply({"images": [B64] * int(body.get("batch_size") or 1)})
    return H


class Client:
    def __init__(self, base):
        self.base, self.cookie = base, ""

    def req(self, method, path, body=None):
        data = None if body is None else json.dumps(body).encode()
        r = urllib.request.Request(self.base + path, data=data, method=method)
        if data is not None:
            r.add_header("Content-Type", "application/json")
        if self.cookie:
            r.add_header("Cookie", "xconsole=" + self.cookie)
        try:
            resp = urllib.request.urlopen(r, timeout=60)
        except urllib.error.HTTPError as e:
            resp = e
        raw = resp.read()
        sc = resp.headers.get("Set-Cookie") or ""
        if sc.startswith("xconsole="):
            self.cookie = sc.split(";")[0].split("=", 1)[1]
        try:
            return resp.status, json.loads(raw or b"{}")
        except ValueError:
            return resp.status, {}


def new_user(adm, base, name):
    st, o = adm.req("POST", "/api/users/create", {"username": name, "display": name.split("@")[0], "role": "user", "scope": []})
    c, pw = Client(base), secrets.token_urlsafe(16)
    c.req("POST", "/api/login", {"username": name, "password": o["password"]})
    c.req("POST", "/api/account/password", {"old": o["password"], "new": pw})
    c.req("POST", "/api/login", {"username": name, "password": pw})
    return c


def remote_service():
    fk = FakeA1111()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), fake_handler(fk))
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"

    X.set_credentials("admin", ADMIN_PW)
    con = ThreadingHTTPServer(("127.0.0.1", 0), X.Handler)
    con.daemon_threads = True
    threading.Thread(target=con.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{con.server_address[1]}"
    adm = Client(base)
    check("管理員登入", adm.req("POST", "/api/login", {"username": "admin", "password": ADMIN_PW})[0] == 200)

    st, out = adm.req("POST", "/api/sdremote/test", {"name": "Forge", "kind": "a1111", "url": url, "key": KEY})
    check("測試連線：還沒存也能測、列出對方模型", st == 200 and out["models"] == ["sdxl"], out)
    check("  金鑰走Bearer標頭、不在網址", fk.reqs[-1]["auth"] == "Bearer " + KEY and all(KEY not in r["path"] for r in fk.reqs))
    st, out = adm.req("POST", "/api/sdremote/save", {"name": "設計部的Forge", "kind": "a1111", "url": url, "key": KEY, "model": "sdxl"})
    check("存起來", st == 200 and out["service"]["key_set"] and out["service"]["url"] == url, out)
    sid = out["service"]["id"]
    raw = open(X.FLEET, encoding="utf-8").read()
    row = next(s for s in json.loads(raw)["sd_remote"] if s["id"] == sid)
    check("  金鑰加密落地（fleet.json沒有明文、是enc:v1:）", KEY not in raw and row["key"].startswith("enc:v1:"))
    st, out = adm.req("GET", "/api/sdremote")
    check("  管理員GET只看到「已設定」，不回金鑰", st == 200 and KEY not in json.dumps(out) and out["items"][0]["key_set"] is True
          and "key" not in out["items"][0], out)
    st, out = adm.req("POST", "/api/sdremote/save", {"id": sid, "name": "設計部的Forge", "kind": "a1111", "url": url, "model": "sdxl"})
    check("  金鑰欄空白＝保留原金鑰", st == 200 and out["service"]["key_set"])
    st, out = adm.req("POST", "/api/sdremote/save", {"id": sid, "name": "設計部的Forge", "kind": "a1111", "url": url + "/sub"})
    check("  換網址沒重填金鑰：舊金鑰不沿用（免得送到另一台）", st == 200 and not out["service"]["key_set"], out)
    adm.req("POST", "/api/sdremote/save", {"id": sid, "name": "設計部的Forge", "kind": "a1111", "url": url, "key": KEY, "model": "sdxl"})
    st, out = adm.req("POST", "/api/sdremote/save", {"name": "外面的", "kind": "a1111", "url": "http://8.8.8.8:7860"})
    check("  反向：http公開位址存不進去", st == 400 and "https" in out["error"], out)
    st, out = adm.req("POST", "/api/sdremote/save", {"name": "壞CA", "kind": "openai", "url": "https://img.example.com/v1",
                                                     "ca_pem": "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----"})
    check("  反向：讀不出來的CA擋下", st == 400 and "CA" in out["error"], out)
    src = open(os.path.join(HERE, "xconsole_server.py"), encoding="utf-8").read() + open(os.path.join(HERE, "sdremote.py"), encoding="utf-8").read()
    check("  原始碼沒有關閉驗證的開關", not re.search(r"CERT_NONE|check_hostname\s*=\s*False|_create_unverified_context|insecure", src[src.index("def sdr_list"):]
                                                     [:20000] + open(os.path.join(HERE, "sdremote.py"), encoding="utf-8").read(), re.I))

    u1 = new_user(adm, base, "b5u1@cloudinfo.com.tw")
    u2 = new_user(adm, base, "b5u2@cloudinfo.com.tw")
    st, out = u1.req("GET", "/api/sdremote")
    check("使用者看得到服務名稱，看不到網址、金鑰狀態", st == 200 and out["items"][0]["name"] == "設計部的Forge"
          and not {"url", "key_set", "ca_set"} & set(out["items"][0]), out)
    for p, b in (("/api/sdremote/save", {"name": "x", "kind": "a1111", "url": url}), ("/api/sdremote/test", {"kind": "a1111", "url": url}),
                 (f"/api/sdremote/{sid}/delete", {})):
        check(f"  反向：使用者不能 {p}", u1.req("POST", p, b)[0] == 403)
    st, out = u1.req("POST", "/api/sdremote/generate", {"service": sid, "prompt": "a cat", "loras": [{"name": "x", "weight": 1}]})
    check("  反向：遠端服務不能套LoRA", st == 400 and "LoRA" in out["error"], out)
    st, out = u1.req("POST", "/api/sdremote/generate", {"service": sid, "prompt": "a cat", "end_image": B64})
    check("  反向：遠端服務不收首尾幀", st == 400 and "首尾幀" in out["error"], out)
    st, out = u1.req("POST", "/api/sdremote/generate", {"service": sid, "prompt": "a cat", "init_image": base64.b64encode(b"<html>").decode()})
    check("  反向：參考圖看檔頭", st == 400 and "PNG" in out["error"], out)

    st, out = u1.req("POST", "/api/sdremote/generate", {"service": sid, "prompt": "a red cat", "width": 768, "height": 1024, "count": 2,
                                                        "init_image": "data:image/png;base64," + B64, "strength": 0.5})
    check("送出產生", st == 200 and re.fullmatch(r"[0-9a-f]{12}", out.get("id") or ""), out)
    jid = out["id"]
    j = wait(lambda: (lambda r: r[1] if r[1].get("state") != "running" else None)(u1.req("GET", f"/api/sdremote/jobs/{jid}")))
    check("  跑完：兩張、記錄是哪個服務", j and j["state"] == "done" and j["outs"] == ["0.png", "1.png"] and j["model"] == "remote:" + sid, j)
    post = next(r for r in fk.reqs if r["path"] == "/sdapi/v1/img2img")
    check("  送到對方：img2img、尺寸、張數、指定模型、重繪強度、金鑰在標頭", post["body"]["width"] == 768 and post["body"]["batch_size"] == 2
          and post["body"]["override_settings"]["sd_model_checkpoint"] == "sdxl" and post["body"]["denoising_strength"] == 0.5
          and post["auth"] == "Bearer " + KEY, post["body"].get("width"))
    st, out = u1.req("GET", f"/api/sdremote/jobs/{jid}/output/1")
    check("  取回產出：看得到圖", st == 200 and base64.b64decode(out["b64"]) == PNG and out["mime"] == "image/png", st)
    st, out = u1.req("GET", f"/api/sdremote/jobs/{jid}/init")
    check("  取回這件用的參考圖（重用設定時帶回去）", st == 200 and base64.b64decode(out["b64"]) == PNG)
    st, out = u2.req("GET", "/api/sdremote/jobs")
    check("  反向：別的使用者看不到這件", st == 200 and all(x["id"] != jid for x in out.get("jobs") or out.get("items") or []), out)
    check("  反向：別的使用者取不到產出", u2.req("GET", f"/api/sdremote/jobs/{jid}/output/0")[0] in (403, 404))
    check("  反向：別的使用者刪不掉", u2.req("POST", f"/api/sdremote/jobs/{jid}/delete", {})[0] in (403, 404))
    check("  管理員看得到每個人的", any(x["id"] == jid for x in (lambda o: o.get("jobs") or o.get("items") or [])(adm.req("GET", "/api/sdremote/jobs")[1])))
    db = sqlite3.connect(os.path.join(X.STATE_DIR, "xconsole.db"))
    body = db.execute("SELECT body FROM sd_remote_jobs WHERE id=?", (jid,)).fetchone()[0]
    db.close()
    check("  作品紀錄加密存放（資料庫裡找不到提示詞）", "a red cat" not in str(body) and str(body).startswith("enc:"), str(body)[:20])

    fk.hold.clear()
    st, out = u1.req("POST", "/api/sdremote/generate", {"service": sid, "prompt": "slow one"})
    jid2 = out.get("id")
    time.sleep(0.5)
    st, out = u1.req("POST", f"/api/sdremote/jobs/{jid2}/cancel", {})
    j = wait(lambda: (lambda r: r[1] if r[1].get("state") != "running" else None)(u1.req("GET", f"/api/sdremote/jobs/{jid2}")))
    check("取消：對方收到中斷、這件標成已取消", st == 200 and fk.interrupted.wait(5) and j and j["state"] == "cancelled", j)

    acts = {a["action"] for a in X.STORE.audit_list(500)}
    check("稽核：測試、儲存、產生、取消都有紀錄", {"sdremote.test", "sdremote.save", "sdremote.generate", "sdremote.job.cancel"} <= acts, acts)
    check("  稽核內容沒有金鑰", KEY not in json.dumps(X.STORE.audit_list(500), ensure_ascii=False))

    st, _ = adm.req("POST", "/api/users/b5u1@cloudinfo.com.tw/delete", {})
    check("刪帳號：遠端畫圖的作品與檔案一起刪", st == 200 and not X.STORE.sealed_rows("sd_remote_jobs", "b5u1@cloudinfo.com.tw")
          and not os.path.exists(os.path.join(X.SDR_DIR, jid)))
    st, out = adm.req("POST", f"/api/sdremote/{sid}/delete", {})
    check("刪除服務：設定與加密的金鑰一起刪", st == 200 and "sd_remote" in json.loads(open(X.FLEET, encoding="utf-8").read())
          and not json.loads(open(X.FLEET, encoding="utf-8").read())["sd_remote"])
    check("  刪掉的服務不能再產生", u2.req("POST", "/api/sdremote/generate", {"service": sid, "prompt": "x"})[0] == 404)


# ================================================================ 2～3. 代理：LoRA、首尾幀、多圖參考

def lora_file(path, ok=True):
    head = json.dumps({"__metadata__": {}}).encode()
    with open(path, "wb") as fh:
        fh.write(struct.pack("<Q", len(head)) + head + b"\x00" * 16 if ok else b"PK\x03\x04pickle-ish")


def agent():
    d = A.sd_lora_dir()
    out = A.sd_lora_list()
    check("LoRA資料夾：列清單時順便建好（開資料夾才打得開）", os.path.isdir(d) and out["items"] == [] and out["dir"] == d)
    lora_file(os.path.join(d, "anime_style.safetensors"))
    lora_file(os.path.join(d, "detail.safetensors"))
    lora_file(os.path.join(d, "bad name.safetensors"))
    open(os.path.join(d, "old.ckpt"), "wb").write(b"x")
    names = [x["name"] for x in A.sd_loras()]
    check("  只列safetensors、名稱合法的", names == ["anime_style", "detail"], names)
    got = A.sd_pick_loras([{"name": "anime_style", "weight": 0.8}, {"name": "detail", "weight": 0}, {"name": "anime_style", "weight": 1}])
    check("挑LoRA：強度0不套、重複的只取第一個", [(x["name"], x["weight"]) for x in got] == [("anime_style", 0.8)], got)
    check("  反向：強度超過1.5擋下", "0～1.5" in err(lambda: A.sd_pick_loras([{"name": "detail", "weight": 1.6}])))
    check("  反向：資料夾裡沒有的擋下", "沒有" in err(lambda: A.sd_pick_loras([{"name": "../../etc/passwd", "weight": 1}])))
    check("  反向：超過8個擋下", "最多" in err(lambda: A.sd_pick_loras([{"name": "detail"}] * 9)))
    root = os.path.join(TMP, "sdroot")
    m = {"kind": "image", "parts": [{"role": "diffusion", "folder": "a", "file": "x.gguf"}]}
    prm = {"prompt": "a cat", "negative": "", "width": 1024, "height": 1024, "steps": 8, "cfg": 1.0, "sampler": "euler", "seed": 1,
           "loras": [{"name": "anime_style", "weight": 0.8}, {"name": "detail", "weight": 1.25}]}
    av = A.sd_argv("/bin/sd-cli", m, root, prm, "/o.png", {})
    check("sd-cli：LoRA寫進提示詞、指到LoRA資料夾", av[av.index("-p") + 1] == "a cat <lora:anime_style:0.8> <lora:detail:1.25>"
          and av[av.index("--lora-model-dir") + 1] == os.path.join(root, "lora"), av)
    v = {"kind": "video", "parts": [{"role": "diffusion", "folder": "a", "file": "h3.gguf"}]}
    pv = {"prompt": "x", "negative": "", "width": 832, "height": 480, "steps": 8, "cfg": 1.0, "sampler": "euler", "seed": 1,
          "frames": 121, "fps": 24, "init": "/first.png", "end": "/last.png"}
    av = A.sd_argv("/bin/sd-cli", v, root, pv, "/o.webm", {})
    check("首尾幀：第一格 -i、最後一格 --end-img", av[av.index("-i") + 1] == "/first.png" and av[av.index("--end-img") + 1] == "/last.png", av)
    av = A.sd_argv("/bin/sd-cli", v, root, {**pv, "image": "ref", "end": None, "refs": ["/r2.png", "/r3.png"]}, "/o.webm", {})
    check("多圖參考：每張一個 -r，第一張在最前面", [av[i + 1] for i, a in enumerate(av) if a == "-r"] == ["/first.png", "/r2.png", "/r3.png"]
          and "-i" not in av, av)
    check("影片長度：24fps最長20秒（481格，8n+1）", A.sd_check_defaults({"frames": 481, "fps": 24, "frame_step": 8}, "video")["frames"] == 481)
    check("  反向：超過20秒擋下", "20 秒" in err(lambda: A.sd_check_defaults({"frames": 497, "fps": 24, "frame_step": 8}, "video")))
    check("  主控台清單欄位同一條規則", R.check_sd_defaults({"frames": 481, "fps": 24, "frame_step": 8}, "video")[1] is None
          and "20 秒" in (R.check_sd_defaults({"frames": 497, "fps": 24, "frame_step": 8}, "video")[1] or ""))
    # 上傳：LoRA只收safetensors、看檔頭
    head = json.dumps({"__metadata__": {}}).encode()
    good = struct.pack("<Q", len(head)) + head + b"\x00" * 32
    st, out = A.sd_upload_chunk("lora", "new_style.safetensors", 0, len(good), good)
    check("上傳LoRA：檔頭對就收", st == 200 and out.get("done") and "new_style" in [x["name"] for x in A.sd_loras()], out)
    check("  反向：LoRA不收.ckpt（pickle載入能執行程式）", A.sd_upload_chunk("lora", "x.ckpt", 0, 4, b"abcd")[0] == 400)
    check("  反向：檔名帶路徑擋下", A.sd_upload_chunk("lora", "../x.safetensors", 0, 4, b"abcd")[0] == 400)
    st, out = A.sd_upload_chunk("lora", "fake.safetensors", 0, 12, b"<html>hi!!!!")
    check("  反向：副檔名對、檔頭不對就刪掉", st == 400 and not os.path.exists(os.path.join(d, "fake.safetensors"))
          and not os.path.exists(os.path.join(d, "fake.safetensors.part")), out)
    gg = b"GGUF" + b"\x00" * 60
    st, out = A.sd_upload_chunk("model", "z-image-turbo-Q4_K_M.gguf", 0, len(gg), gg)
    check("上傳模型檔：放在匯入資料夾、跟下載的分開", st == 200 and os.path.isfile(os.path.join(A.sd_local_dir(), "z-image-turbo-Q4_K_M.gguf")))
    check("刪除LoRA", A.sd_lora_delete("new_style")[0] == 200 and "new_style" not in [x["name"] for x in A.sd_loras()])
    spec, e = A.sd_check_spec({"id": "local-zimg", "title": "Z-Image（匯入）", "kind": "image",
                               "parts": [{"role": "diffusion", "local": "z-image-turbo-Q4_K_M.gguf"},
                                         {"role": "vae", "repo": "Comfy-Org/Z-Image-Turbo", "path": "vae/ae.safetensors"}]})
    check("規格收本機匯入的主體", not e and spec["parts"][0] == {"role": "diffusion", "local": "z-image-turbo-Q4_K_M.gguf"}, e)
    check("  反向：本機檔名帶路徑擋下", A.sd_check_spec({"id": "x", "title": "x", "parts": [{"role": "diffusion", "local": "../../.ssh/id_rsa.gguf"}]})[1])


# ================================================================ 4. 匯入模型檔：認家族、組規格

def adopt():
    cat = json.load(open(os.path.join(HERE, "sd_catalog_default.json"), encoding="utf-8"))
    for name, want in (("qwen-image-edit-2511-Q4_K_M.gguf", "unsloth/Qwen-Image-Edit-2511-GGUF"), ("Qwen_Image-Q8_0.gguf", "QuantStack/Qwen-Image-GGUF"),
                       ("flux1-schnell-q4_0.gguf", "leejet/FLUX.1-schnell-gguf"), ("flux-2-klein-4b-Q8_0.gguf", "leejet/FLUX.2-klein-4B-GGUF"),
                       ("Wan2.2-I2V-A14B-LowNoise-Q4_K_M.gguf", "QuantStack/Wan2.2-I2V-A14B-GGUF"), ("Wan2.2-TI2V-5B-Q8_0.gguf", "QuantStack/Wan2.2-TI2V-5B-GGUF"),
                       ("minimax-h3-ref2va-Q4_K_M.gguf", "leejet/MiniMax-H3-GGUF"), ("ltx-2.3-22b-dev-Q4_K_M.gguf", "unsloth/LTX-2.3-GGUF"),
                       ("my_random_model.gguf", None)):
        check(f"從檔名認家族：{name}", R.sd_guess(name, cat) == want, R.sd_guess(name, cat))
    e = next(x for x in cat if x["repo"] == "leejet/Z-Image-Turbo-GGUF")
    spec, er = R.sd_adopt_spec(e, "z_image_turbo-Q8_0.gguf")
    roles = {p["role"]: p for p in (spec or {}).get("parts") or []}
    check("組規格：主體用本機檔、其他元件照清單、記得是哪一家", not er and roles["diffusion"] == {"role": "diffusion", "local": "z_image_turbo-Q8_0.gguf"}
          and roles["llm"]["repo"] and roles["vae"]["path"] and spec["catalog"] == e["repo"] and spec["title"].endswith("（匯入）"), er or spec)
    fx = next(x for x in cat if x["repo"] == "leejet/FLUX.1-schnell-gguf")
    t5 = [next(p for p in R.sd_adopt_spec(fx, f)[0]["parts"] if p["role"] == "t5xxl")["path"] for f in ("flux1-schnell-q8_0.gguf", "flux1-schnell-q4_0.gguf")]
    check("  文字編碼器的量化跟著主體走（Q8主體配Q8編碼器、Q4配Q4）", "Q8" in t5[0] and "Q4" in t5[1], t5)
    ok, e2 = A.sd_check_spec(spec)
    check("  組出來的規格代理收得下", ok and not e2, e2)
    check("  反向：清單還沒抓到元件檔案就講清楚", R.sd_adopt_spec({**e, "files": {}}, "z.gguf")[1] and "更新" in R.sd_adopt_spec({**e, "files": {}}, "z.gguf")[1])
    caps = {x["repo"]: R.sd_video_caps("video", x.get("defaults"), x.get("tags")) for x in cat if x["kind"] == "video"}
    check("影片能力：首尾幀、720P、只吃圖、多圖參考從清單推出來", caps["unsloth/MiniMax-H3-GGUF"]["end_frame"] and caps["unsloth/LTX-2.3-GGUF"]["hd"]
          and not caps["QuantStack/Wan2.2-I2V-A14B-GGUF"]["t2v"] and caps["leejet/MiniMax-H3-GGUF"]["refs"]
          and not caps["Comfy-Org/Wan-2.1"]["hd"] and not caps["Comfy-Org/Wan-2.1"]["i2v"], caps)


# ================================================================ 5. 畫面邏輯（node實跑）

def ui():
    app = open(os.path.join(HERE, "static", "app.js"), encoding="utf-8").read()
    chat = open(os.path.join(HERE, "static", "chat.js"), encoding="utf-8").read()
    canvas = open(os.path.join(HERE, "static", "canvas.js"), encoding="utf-8").read()
    sizes = app[app.index("const IMG_SIZES"):app.index("/* ---- 參考圖")]
    pick = chat[chat.index("function genPickModel("):chat.index("function genNodeOf(")]
    cv = canvas[canvas.index("const CV_W"):canvas.index("function sdCanvas(")]
    check("畫布：Ctrl+A、Delete、貼上、拖放、雙擊開大圖都有接", all(s in canvas for s in ('"a"', '"Delete"', '"paste"', '"drop"', '"dblclick"')))
    rm = canvas[canvas.index("const remove = (ids) =>"):canvas.index("const viewer = (it) =>")]
    check("  移除只刪畫布上的副本與自己上傳的暫存，不刪作品檔", 'cvBlob("del"' in rm and "api(" not in rm and "/delete" not in canvas, rm[:200])
    check("  頁面CSP不准fetch Blob網址：畫布不用fetch讀圖", canvas.count("fetch(") == canvas.count("fetch(cvComfyUrl("))
    check("  記住上次用表單還是畫布", 'lsSet("xc.sdMode"' in open(os.path.join(HERE, "static", "shell.js"), encoding="utf-8").read())
    js = sizes + cv + pick + r"""
const out = {};
out.img1k = imgDims("16:9", "1K"); out.img2k = imgDims("1:1", "2K"); out.img4k = imgDims("1:1", "4K");
out.custom = imgDims("1:1", "custom", 1000, 5000);
out.slow2 = imgSlowNote(...imgDims("1:1", "2K")).length > 0; out.slow1 = imgSlowNote(...imgDims("1:1", "1K"));
out.ref = refDims(1.5); out.refTall = refDims(0.1);
out.v480 = vidDims("16:9", 480); out.v720 = vidDims("9:16", 720); out.vorig = vidDims("orig", 480, 1);
out.vcustom = vidDims("custom", 480, 1, 1000, 200);
out.f5 = vidFrames(5, 24, 8); out.f20 = vidFrames(20, 24, 8); out.f99 = vidFrames(99, 16, 4); out.fh3 = vidFrames(3, 25, 1);
const M = (id, o) => ({ id, title: id, ...o });
const imgs = [M("zimg", { edit: "draw" }), M("klein", { edit: "both" }), M("qedit", { edit: "only", catalog: "unsloth/Qwen-Image-Edit-2511-GGUF" })];
out.e1 = genPickModel(imgs, "image", "klein", { edit: true }).model.id;
out.e2 = genPickModel(imgs, "image", "zimg", { edit: true }).model.id;
out.e3 = genPickModel(imgs.filter((m) => m.id !== "qedit"), "image", "zimg", { edit: true }).model.id;
out.e4 = genPickModel([imgs[0]], "image", "zimg", { edit: true });
out.e5 = genPickModel(imgs, "image", "qedit", {}).model.id;
out.e6 = genPickModel([imgs[2]], "image", "qedit", {});
const vids = [M("wan21", { caps: { i2v: false, t2v: true } }), M("a14b", { caps: { i2v: true, t2v: false } })];
out.v1 = genPickModel(vids, "video", "wan21", { hasImage: true }).model.id;
out.v2 = genPickModel(vids, "video", "a14b", {}).model.id;
out.v3 = genPickModel([vids[1]], "video", "a14b", {});
out.v4 = genPickModel([vids[0]], "video", "wan21", { hasImage: true });
out.z = cvZoomAt({ x: 0, y: 0, z: 1 }, 100, 100, 2); out.zmax = cvZoomAt({ x: 0, y: 0, z: 1 }, 0, 0, 9).z; out.zmin = cvZoomAt({ x: 0, y: 0, z: 1 }, 0, 0, 0.01).z;
out.fit = cvFit([{ x: 0, y: 0, w: 320, h: 320 }, { x: 1000, y: 0, w: 320, h: 320 }], 800, 600);
out.place = cvPlace([{ x: 0, y: 50, w: 320, h: 320 }, { x: 400, y: 10, w: 320, h: 180 }], { x: 0, y: 0 }, 2, 16 / 9);
out.free = cvPlace([{ x: 0, y: 0, w: 320, h: 320 }], { x: 0, y: 0 }, 1, 1, [{ x: 0, y: 0, w: 320, h: 320 }, { x: 344, y: 100, w: 320, h: 320 }])[0];
out.center = cvPlace([], { x: 500, y: 400 }, 1, 1);
out.ins = [cvInsert("把放到", 1, 1, "圖1"), cvInsert("", 0, 0, "圖2"), cvInsert("abc", 1, 2, "圖1"), cvInsert("換，亮", 1, 1, "圖3")];
out.flow = cvFlow({ fields: [{ id: "a", kind: "text", role: "negative" }, { id: "b", kind: "text", role: "positive" }, { id: "c", kind: "image", required: true },
  { id: "d", kind: "number", input: "width" }, { id: "e", kind: "number", input: "height" }] });
out.refs2 = cvRefs([1, 2, 3], 2); out.refs0 = cvRefs([1, 2], 0);
out.refs4 = cvRefs([1, 2, 3, 4, 5], true); out.refs1 = cvRefs([1, 2, 3], false);
console.log(JSON.stringify(out));
"""
    node = shutil.which("node")
    if not node:
        check("CI上要有node才能實跑畫面邏輯", not os.environ.get("CI"))
        print("[略過] 這台沒有node：畫面邏輯沒有實跑")
        return
    r = subprocess.run([node, "-e", js], capture_output=True, text=True, timeout=60)
    if r.returncode:
        check("畫面邏輯用node實跑", False, (r.stderr or "").strip()[-600:])
        return
    o = json.loads(r.stdout)
    check("圖片尺寸：16:9×1K約100萬像素、64的倍數", o["img1k"] == [1344, 768], o["img1k"])
    check("  2K≈400萬、4K≈1600萬像素", o["img2k"] == [2048, 2048] and o["img4k"] == [4096, 4096], (o["img2k"], o["img4k"]))
    check("  自訂：256～4096、64的倍數", o["custom"] == [1024, 4096], o["custom"])
    check("  2K以上提醒會慢，1K不提醒", o["slow2"] and o["slow1"] == "")
    check("參考圖比例：約100萬像素、16的倍數、太窄的照2.5:1算", o["ref"] == [1248, 832] and o["refTall"][1] > o["refTall"][0]
          and all(v % 16 == 0 for v in o["ref"] + o["refTall"]), (o["ref"], o["refTall"]))
    check("影片尺寸：480P橫式、720P直式沿用驗證過的尺寸", o["v480"] == [832, 480] and o["v720"] == [704, 1280])
    check("  原圖比例照圖算、32的倍數", o["vorig"][0] == o["vorig"][1] and o["vorig"][0] % 32 == 0, o["vorig"])
    check("  自訂：256～1280、32的倍數", o["vcustom"] == [992, 256], o["vcustom"])
    check("影片長度：秒數×每秒格數＋1，對齊影格規則；最長20秒", o["f5"] == 121 and o["f20"] == 481 and o["f99"] == 321 and o["fh3"] == 76,
          (o["f5"], o["f20"], o["f99"], o["fh3"]))
    check("對話改圖：目前這顆能改就用它", o["e1"] == "klein")
    check("  目前這顆不能改：先挑Qwen-Image-Edit", o["e2"] == "qedit")
    check("  沒有Qwen-Image-Edit：挑其他能改圖的", o["e3"] == "klein")
    check("  完全沒有改圖模型：照圖重畫並講清楚", o["e4"]["model"]["id"] == "zimg" and o["e4"]["note"] == "沒有改圖模型，這次是重畫", o["e4"])
    check("  一般畫圖不挑「只能改圖」的", o["e5"] == "zimg" and "只能改圖" in o["e6"]["error"], o["e6"])
    check("對話影片：附了圖優先挑圖生影片", o["v1"] == "a14b")
    check("  沒附圖：只吃圖的換成別顆", o["v2"] == "wan21")
    check("  全都要圖：講清楚要附圖", "附上圖片" in (o["v3"].get("error") or ""), o["v3"])
    check("  附了圖但只有文生影片：照文字產生並講清楚", o["v4"]["model"]["id"] == "wan21" and "不吃圖" in o["v4"]["note"], o["v4"])
    check("畫布縮放：游標底下那點不動", o["z"] == {"x": -100, "y": -100, "z": 2}, o["z"])
    check("  縮放範圍10%～400%", o["zmax"] == 4 and o["zmin"] == 0.1)
    check("  符合視窗：全部放得進去、不放大超過100%", o["fit"]["z"] <= 1 and o["fit"]["x"] + 1320 * o["fit"]["z"] <= 800, o["fit"])
    check("  新圖放在參考圖右邊一排、上緣對齊最上面那張", [(p["x"], p["y"]) for p in o["place"]] == [(744, 10), (1088, 10)]
          and o["place"][0]["h"] == 180, o["place"])
    check("  沒選圖：放在畫面中間", o["center"][0]["x"] == 340 and o["center"][0]["y"] == 240, o["center"])
    check("  參考圖：改圖模型最多4張、其他只拿第一張", o["refs4"] == [1, 2, 3, 4] and o["refs1"] == [1])
    check("  工作流程有幾格圖片就拿幾張", o["refs2"] == [1, 2] and o["refs0"] == [])
    check("圖的編號插在游標的位置、後面補一個空格（標點前不補）", o["ins"] == [
        {"text": "把圖1 放到", "at": 4}, {"text": "圖2", "at": 2}, {"text": "a圖1 c", "at": 4}, {"text": "換圖3，亮", "at": 3}], o["ins"])
    check("新圖不會蓋在別張上面：被擋住就再往右讓", o["free"]["x"] == 688, o["free"])
    f = o["flow"]
    check("工作流程的欄位對到畫布：提示詞不會拿到「不要出現的內容」", f["text"]["id"] == "b" and [x["id"] for x in f["pics"]] == ["c"]
          and [x["id"] for x in f["size"]] == ["d", "e"], f)


remote_service()
agent()
adopt()
ui()
print("全部通過" if OK else "有項目失敗")
sys.exit(0 if OK else 1)
