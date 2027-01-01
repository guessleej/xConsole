#!/usr/bin/env python3
"""下載與存放區的自我檢查（不連外，用本機假站）：
  1. 大檔分線：同時開好幾條連線，湊起來跟原檔一樣；小檔不分線
  2. 斷線：自動重連接著下，不從頭來；中途停掉再下載也只補缺的那幾段
  3. 換路線：第一條一直斷、沒有這個檔、太忙，就換下一條；沒有雜湊可以核對時不把兩個來源接在一起
  4. 對方不支援分段：退回一條連線，內容照樣對
  5. 壞檔：雜湊對不上就刪掉、講原因，可以重試
  6. 存取權杖只送 Hugging Face，不送給鏡像
  7. 群組不准直接連 Hugging Face 時，不會自己換過去
  8. 資源回收筒：刪掉的模型先進去，可以還原、可以清空、過期自動清；原位有別的檔不蓋掉；編號亂填不會刪到別的地方
  9. 外接硬碟：拔掉時講清楚、不在原位建空資料夾；插回來（換了掛載位置也一樣）自動認回；FAT32 放不下 4 GB 以上的檔先講
跑法：python3 test_downloads.py
"""
import hashlib
import io
import json
import os
import random
import struct
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.realpath(tempfile.mkdtemp(prefix="xc-dl-"))
os.environ["XCONSOLE_HOME"] = HOME
sys.path.insert(0, HERE)

OK = True
REPO = "acme/Big-GGUF"
BIG, SMALL = "Big-Q4_K_M.gguf", "Big-Q2_K.gguf"


def case(name, good, detail=""):
    global OK
    OK &= bool(good)
    print(f"[{'通過' if good else '失敗'}] {name}" + (f"（{detail}）" if detail != "" and not good else ""))


def blob(seed, size):
    return (hashlib.sha256(seed.encode()).digest() * (size // 32 + 1))[:size]


def gguf_bytes(size):
    s = lambda t: struct.pack("<Q", len(t)) + t.encode()  # noqa: E731
    kv = {"general.architecture": "t", "general.name": "Big", "t.block_count": 4, "t.context_length": 2048,
          "t.attention.head_count": 4, "t.attention.head_count_kv": 2, "t.embedding_length": 256}
    b = io.BytesIO()
    b.write(b"GGUF" + struct.pack("<I", 3) + struct.pack("<QQ", 1, len(kv)))
    for k, v in kv.items():
        b.write(s(k) + (struct.pack("<I", 8) + s(v) if isinstance(v, str) else struct.pack("<I", 4) + struct.pack("<I", v)))
    b.write(s("token_embd.weight") + struct.pack("<I", 1) + struct.pack("<Q", 1) + struct.pack("<I", 0) + struct.pack("<Q", 0))
    return b.getvalue() + blob("body", size - len(b.getvalue()))


FILES = {BIG: gguf_bytes((5 << 20) + 12345), SMALL: gguf_bytes(300_000)}
SHA = {k: hashlib.sha256(v).hexdigest() for k, v in FILES.items()}


class Site:
    """假的下載站：可以關掉分段、每條連線送一點就斷、回錯誤碼、送壞內容。"""

    def __init__(self, **kw):
        self.ranges, self.cut, self.cut_times, self.fail, self.bad, self.slow, self.shas = True, 0, 0, 0, False, 0, True
        self.__dict__.update(kw)
        self.seen, self.auth, self.now, self.peak, self.lock = [], [], 0, 0, threading.Lock()
        site = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_GET(self):  # noqa: N802
                self.close_connection = True
                site.auth.append(self.headers.get("Authorization"))
                if self.path.startswith("/api/models/"):
                    rows = [{"type": "file", "path": k, "size": len(v), "lfs": {"oid": SHA[k] if site.shas else "x", "size": len(v)}}
                            for k, v in FILES.items()]
                    return self.out(200, json.dumps(rows).encode(), {})
                name = self.path.rsplit("/", 1)[-1]
                if name not in FILES:
                    return self.out(404, b"", {})
                data, rng = FILES[name], self.headers.get("Range")
                if rng or site.fail:
                    site.seen.append(rng)
                if site.fail:
                    return self.out(site.fail, b"", {})
                if site.bad:
                    data = b"\0" * len(data)
                a, b, code = 0, len(data) - 1, 200
                if rng and site.ranges:
                    lo, _, hi = rng[6:].partition("-")
                    a, b, code = int(lo), int(hi) if hi else len(data) - 1, 206
                self.send_response(code)
                self.send_header("Content-Length", str(b - a + 1))
                if code == 206:
                    self.send_header("Content-Range", f"bytes {a}-{b}/{len(data)}")
                self.end_headers()
                with site.lock:
                    site.now += 1
                    site.peak = max(site.peak, site.now)
                    cut = site.cut and site.cut_times > 0 and rng
                    if cut:
                        site.cut_times -= 1
                try:
                    body = data[a:b + 1]
                    if site.slow:
                        time.sleep(site.slow)
                    self.wfile.write(body[:site.cut] if cut else body)
                    self.wfile.flush()
                except OSError:
                    pass
                finally:
                    with site.lock:
                        site.now -= 1

            def out(self, code, body, extra):
                self.send_response(code)
                self.send_header("Content-Length", str(len(body)))
                for k, v in extra.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"

    def reset(self, **kw):
        self.seen.clear()
        self.auth.clear()
        self.peak = 0
        self.__dict__.update(kw)


hf = Site()
mirror = Site()
os.environ["XCONSOLE_HF_BASE"] = hf.base
import xconsole_agent as A  # noqa: E402

A.DL_SEG, A.DL_MULTI, A.DL_WAIT, A.DL_FLUSH = 1 << 20, 2 << 20, 0.01, 0.05


def machine(**kw):
    reg = A.registry()
    for k, v in kw.items():
        if v is None:
            reg["machine"].pop(k, None)
        else:
            reg["machine"][k] = v
    A.save_json(A.REGISTRY, reg)


def run(stem="Big-Q4_K_M", token="", pin=None):
    code, out = A.start_download(REPO, stem, token=token, pin=pin)
    assert code == 200, out
    return wait(out["id"])


def wait(jid):
    for _ in range(600):
        if A._DL[jid]["state"] not in ("queued", "running"):
            return A._DL[jid]
        time.sleep(0.02)
    raise AssertionError("下載沒有結束")


DEST = os.path.join(A.gguf_root(), "acme--big")
OUT = os.path.join(DEST, BIG)


def same(name=BIG):
    p = os.path.join(DEST, name)
    return os.path.isfile(p) and open(p, "rb").read() == FILES[name]


def clean():
    for f in os.listdir(DEST) if os.path.isdir(DEST) else []:
        os.remove(os.path.join(DEST, f))


# ---- 1. 多線
hf.reset(slow=0.15)
j = run()
case("1. 大檔分線下載：內容跟原檔一樣", j["state"] == "done" and same(), j)
case("   同時開了好幾條連線", hf.peak >= 3, hf.peak)
case("   暫存檔與進度檔都收掉", sorted(os.listdir(DEST)) == [BIG], os.listdir(DEST))
hf.reset(slow=0)
j = run("Big-Q2_K")
case("   小檔只用一條，不帶 Range", j["state"] == "done" and same(SMALL) and not hf.seen, hf.seen)
clean()

# ---- 2. 斷線與續傳
hf.reset(cut=300_000, cut_times=6)
j = run()
case("2. 連線一直斷：自動重連接著下到完", j["state"] == "done" and same(), j.get("error"))
case("   重連是從斷掉的位置接，不是整段重來", any(r and int(r[6:].split("-")[0]) % (1 << 20) for r in hf.seen), hf.seen)
clean()
hf.reset(cut=0, cut_times=0, slow=0.3)
code, out = A.start_download(REPO, "Big-Q4_K_M")
time.sleep(0.15)
A.cancel_download(out["id"])
j = wait(out["id"])
part = OUT + ".part"
got = sum((A.load_json(part + ".map", {}) or {}).get("got") or [0])
case("   按取消：停下來，已下載的留著", j["state"] == "cancelled" and os.path.exists(part) and 0 < got < len(FILES[BIG]), (j["state"], got))
hf.reset(slow=0)
code, out = A.retry_download(j["id"])
j = wait(j["id"]) if code == 200 else {"state": out}
asked = sum(int(r[6:].split("-")[1]) - int(r[6:].split("-")[0]) + 1 for r in hf.seen if r and r[-1] != "-")
case("   按重試：同一筆接著下，只補缺的", j["state"] == "done" and same() and asked <= len(FILES[BIG]) - got, (j["state"], asked, got))
case("   下載中不能再按重試、完成的不用重試", A.retry_download(j["id"])[0] == 409 and A.retry_download("00000000")[0] == 404)
clean()
os.makedirs(DEST, exist_ok=True)
with open(part, "wb") as fh:
    fh.write(FILES[BIG][:1_500_000])
hf.reset()
j = run()
case("   舊版留下的半個檔（沒有進度檔）：當成前面那一段，接著下", j["state"] == "done" and same()
     and min(int(r[6:].split("-")[0]) for r in hf.seen if r) == 1_500_000, hf.seen)
clean()
os.makedirs(DEST, exist_ok=True)
with open(part, "wb") as fh:
    fh.write(b"\0" * 3_000_000)
with open(part + ".map", "w", encoding="utf-8") as fh:
    fh.write('{"size": 1, "got": ["x"]}')
j = run()
case("   進度檔壞掉：從頭下載，內容照樣對", j["state"] == "done" and same(), j.get("error"))
clean()

# ---- 3. 換路線
machine(hf_mirror=mirror.base)
mirror.reset(fail=503)
hf.reset()
j = run()
case("3. 鏡像太忙：重連幾次不行就換官方", j["state"] == "done" and same() and "官方" in j.get("route", ""), (j["state"], j.get("route"), j.get("error")))
case("   換路線之前真的試過好幾次", len(mirror.seen) >= 2, len(mirror.seen))
clean()
mirror.reset(fail=404)
j = run()
case("   鏡像沒有這個檔：不重試，直接換下一條", j["state"] == "done" and same() and len(mirror.seen) <= 2, (j["state"], len(mirror.seen)))
clean()
mirror.reset(fail=0, cut=200_000, cut_times=999, shas=False)
hf.reset(shas=False)
j = run()
case("   沒有雜湊可核對：換路線時從頭下載，不把兩個來源接起來", j["state"] == "done" and same()
     and any(r is None or int(r[6:].split("-")[0]) == 0 for r in hf.seen or [None]), (j["state"], j.get("error")))
clean()
mirror.reset(cut=0, cut_times=0, shas=True, fail=502)
hf.reset(fail=500, shas=True)
code, out = A.start_download(REPO, "Big-Q4_K_M")
case("   每條路線都不行：查檔案清單時就講原因", code != 200 or wait(out["id"])["state"] == "failed", (code, out))
A._DL["feed0001"] = {"id": "feed0001", "repo": REPO, "stem": "Big-Q4_K_M", "folder": "acme--big", "files": [BIG], "dest": DEST, "total": 0,
                     "done": 0, "state": "interrupted", "created": 1, "error": None}
j = wait("feed0001") if A.retry_download("feed0001")[0] == 200 else {"state": "?"}
case("   失敗寫出每一條為什麼不行", j["state"] == "failed" and "鏡像" in j["error"] and "官方" in j["error"], j.get("error"))

# ---- 4. 不支援分段
hf.reset(fail=0, ranges=False)
mirror.reset(fail=404)
j = run()
case("4. 對方不支援分段：退回一條連線，內容照樣對", j["state"] == "done" and same(), j.get("error"))
clean()

# ---- 5. 壞檔
hf.reset(ranges=True, bad=True)
j = run()
case("5. 內容對不上 SHA-256：刪掉、講原因", j["state"] == "failed" and "SHA-256" in j["error"] and not os.path.exists(OUT)
     and not os.path.exists(part) and not os.path.exists(part + ".map"), j.get("error"))
hf.reset(bad=False)
case("   修好之後按重試就能下完", A.retry_download(j["id"])[0] == 200 and wait(j["id"])["state"] == "done" and same())
clean()

# ---- 6. 權杖
mirror.reset(fail=0)
hf.reset()
j = run(token="hf_secret_token")
case("6. 存取權杖不送給鏡像", j["state"] == "done" and mirror.auth and not any(mirror.auth), [a for a in mirror.auth if a])
def after_redirect(to):
    req = A.urllib.request.Request("https://huggingface.co/acme/Big/x", headers={"Authorization": "Bearer hf_secret_token"})
    return A._HFRedirect().redirect_request(req, None, 302, "Found", {}, to).get_header("Authorization")


case("   官方轉址到別的主機：權杖拿掉；名字相近的主機也一樣",
     not any(after_redirect(u) for u in ("https://cdn.example.com/x", "https://evilhuggingface.co/x", "https://huggingface.co.example.com/x")))
case("   轉到官方自己的網域：照常帶著", after_redirect("https://cdn-lfs.hf.co/x") == "Bearer hf_secret_token")
case("   紀錄檔裡也沒有權杖", "hf_secret_token" not in open(A.DOWNLOADS_FILE, encoding="utf-8").read())
clean()

# ---- 7. 群組來源限制
real_state, real_base = A.group_state, A.mirror_base
A.group_state = lambda: {"settings": {"sources": ["mirror"]}}
A.mirror_base = lambda: mirror.base
routes = [n for n, _, _ in A.hf_routes(REPO, BIG, "")]
case("7. 群組只准內部鏡像：沒有別條路線可以換", len(routes) == 1, routes)
A.group_state, A.mirror_base = real_state, real_base
case("   平常有鏡像與官方兩條", len(A.hf_routes(REPO, BIG, "")) == 2)
bad = []
for r in ("../../etc", "acme/Big/../../x", "http://evil/x"):
    try:
        A.hf_routes(r, BIG, "")
        bad.append(r)
    except ValueError:
        pass
case("   名稱不合法：組不出任何路線", not bad, bad)
machine(hf_mirror=None)

# ---- 8. 資源回收筒
run()
run("Big-Q2_K")
mid = "acme--big/Big-Q4_K_M"
code, out = A.delete_model(mid)
t = A.trash_list()
case("8. 刪除模型：進資源回收筒，清單看不到、檔案還在", code == 200 and out.get("trash") and not os.path.exists(OUT)
     and [x["name"] for x in t["items"]] == [mid] and mid not in {m["id"] for m in A.scan_gguf()[1]}, (out, t))
case("   算得出占了多少、留到什麼時候", t["items"][0]["bytes"] == len(FILES[BIG]) and t["items"][0]["until"] > time.time() + 86400, t["items"])
tid = t["items"][0]["id"]
case("   還原：回到原來的位置", A.trash_restore(tid)[0] == 200 and same() and not A.trash_list()["items"])
A.delete_model(mid)
with open(OUT, "wb") as fh:
    fh.write(b"other")
tid = A.trash_list()["items"][0]["id"]
code, out = A.trash_restore(tid)
case("   原位已經有別的檔：不蓋掉，講清楚", code == 409 and open(OUT, "rb").read() == b"other", out)
os.remove(OUT)
case("   編號亂填：不動任何檔", A.trash_purge({"id": "../../acme--big"})[0] == 404 and A.trash_restore("../x")[0] == 404 and same(SMALL))
case("   清掉一筆：真的刪掉", A.trash_purge({"id": tid})[0] == 200 and not A.trash_list()["items"])
A.delete_model("acme--big/Big-Q2_K")
item = A.trash_list()["items"][0]
A.trash_sweep(now=item["until"] - 60)
still = len(A.trash_list()["items"])
A.trash_sweep(now=item["until"] + 60)
case("   還沒到期不清，過期自動清", still == 1 and not A.trash_list()["items"])
case("   保留天數只收 0～90", A.trash_days_set({"days": 91})[0] == 400 and A.trash_days_set({"days": "x"})[0] == 400
     and A.trash_days_set({"days": 30})[0] == 200 and A.trash_list()["days"] == 30)
run("Big-Q2_K")
A.trash_days_set({"days": 0})
A.delete_model("acme--big/Big-Q2_K")
case("   設成不保留：直接刪掉", not A.trash_list()["items"] and not os.path.exists(os.path.join(DEST, SMALL)))
A.trash_days_set({"days": 14})
run("Big-Q2_K")
A.delete_model("acme--big/Big-Q2_K")
box = os.path.join(A.gguf_root(), A.TRASH_DIR, A.trash_list()["items"][0]["id"])
row = A.load_json(os.path.join(box, "item.json"), {})
row["files"][0]["to"] = "../../escape.gguf"
A.save_json(os.path.join(box, "item.json"), row)
code, _ = A.trash_restore(os.path.basename(box))
case("   說明檔被改成跳出存放區的路徑：不還原", code == 400 and not os.path.exists(os.path.join(os.path.dirname(A.gguf_root()), "escape.gguf")), code)
A.trash_purge({"all": True})

# ---- 9. 外接硬碟（用兩個資料夾假裝掛載點）
disk, moved = os.path.join(HOME, "disk-a"), os.path.join(HOME, "disk-b")
root = os.path.join(disk, "models", "gguf")
os.makedirs(os.path.join(root, "acme--big"))
with open(os.path.join(root, "acme--big", BIG), "wb") as fh:
    fh.write(FILES[BIG])
A.mount_of = lambda p: next((d for d in (disk, moved) if A._under(p, d) and os.path.isdir(d)), "/")
A.is_external = lambda p: A.mount_of(p) != "/"
A._mounts = lambda: [(d, d) for d in (disk, moved) if os.path.isdir(d)]
A.data_bases = lambda: [HOME, disk, moved]
machine(gguf_root=root)
A.store_sync()
case("9. 外接硬碟：記下這顆碟的識別", bool(A.registry()["machine"].get("store_id")) and A.store_offline() is None)
before = [m["id"] for m in A.library()["gguf"]]
os.rename(disk, disk + "-gone")
A.store_sync()
lib = A.library()
case("   拔掉：說硬碟沒接上，列出上面原本有的模型", before and lib["store"]["offline"] and [m["id"] for m in lib["store"]["last"]] == before, lib.get("store"))
case("   不在原位建空資料夾", not os.path.exists(disk))
code, out = A.start_download(REPO, "Big-Q2_K")
case("   這時下載：講硬碟沒接上", code == 409 and "沒接上" in out["error"] and not os.path.exists(disk), out)
os.rename(disk + "-gone", moved)
A.store_sync()
lib = A.library()
case("   插回來換了位置：自動認回", not lib["store"]["offline"] and A.gguf_root() == os.path.join(moved, "models", "gguf")
     and [m["id"] for m in lib["gguf"]] == before, (A.gguf_root(), lib["store"]))
os.rename(moved, moved + "-gone")
os.makedirs(os.path.join(moved, "models", "gguf"))
with open(os.path.join(moved, "models", "gguf", A.STORE_MARK), "w", encoding="utf-8") as fh:
    fh.write("0" * 32)
A.store_sync()
case("   同一個位置插了別顆硬碟：不會當成原本那顆", A.store_offline() is not None)
A.fs_type = lambda p: "msdos"
case("   FAT32：單檔超過 4 GB 先講原因與怎麼辦", "exFAT" in (A.fs_limit_error(os.path.join(moved, "x"), 5 << 30) or "")
     and A.fs_limit_error(os.path.join(moved, "x"), 1 << 30) is None)
A.fs_type = lambda p: "exfat"
case("   exFAT 沒有這個限制", A.fs_limit_error(os.path.join(moved, "x"), 5 << 30) is None)

bad = [b"GGUF" + struct.pack("<IQQQ", 3, 0, 1, n) + b"x" * 64 for n in (1 << 40, 1 << 63, (1 << 64) - 1)]
bad += [b"GGUF" + struct.pack("<IQQQ", 3, 0, 1, 1) + b"k" + struct.pack("<I", 99), b"GGUF" + bytes(3)]
rnd = random.Random(7)
bad += [b"GGUF" + bytes(rnd.getrandbits(8) for _ in range(4096)) for _ in range(40)]
boom = []
for raw in bad:
    try:
        if A.gguf_meta(io.BytesIO(raw), tensors=True):
            boom.append("讀出內容")
    except Exception as ex:  # noqa: BLE001
        boom.append(repr(ex))
case("檔頭是亂碼的GGUF：當成讀不出來，不會吃光記憶體、也不會讓整個模型頁開不起來", not boom, boom[:3])

print("全部通過" if OK else "有項目失敗")
sys.exit(0 if OK else 1)
