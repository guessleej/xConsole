"""內建ComfyUI：說明檔核對、依顯示卡挑版本、解壓擋路徑跳脫，以及用假的離線套件實際走一遍
「從資料夾安裝 → 代理帶起服務 → 經代理的 /comfyui/ 連進去（一般請求、上傳本文、WebSocket）→ 換版 → 解除安裝」。
不用 systemd（代理自己看管服務的那條路），三個作業系統都能跑。

跑法：python3 test_comfy_bundle.py
"""
import copy
import hashlib
import http.client
import io
import json
import lzma
import os
import shutil
import socket
import sys
import tarfile
import tempfile
import threading
import time
from http.server import ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["XCONSOLE_SUPERVISOR"] = "1"
os.environ.setdefault("HOME", tempfile.mkdtemp())
sys.argv += ["--home", tempfile.mkdtemp()]
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "console"))
import xconsole_agent as A  # noqa: E402
import comfy  # noqa: E402

FAILS = []


def case(name, got, want=True):
    ok = got == want
    print(f"[{'通過' if ok else '失敗'}] {name}（得到 {got!r}，預期 {want!r}）")
    if not ok:
        FAILS.append(name)


FAKE_MAIN = r'''
import base64, hashlib, json, socketserver, sys, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
port = int(sys.argv[sys.argv.index("--port") + 1])

class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, *a):
        pass
    def _json(self, obj):
        body = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def do_GET(self):
        if self.path.startswith("/ws"):
            k = self.headers["Sec-WebSocket-Key"]
            acc = base64.b64encode(hashlib.sha1((k + "258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
            self.wfile.write(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                              f"Sec-WebSocket-Accept: {acc}\r\n\r\n").encode())
            msg = json.dumps({"type": "status", "data": {"ok": 1}}).encode()
            self.wfile.write(bytes([0x81, len(msg)]) + msg)
            self.wfile.flush()
            time.sleep(1)
            self.close_connection = True
            return
        self._json({"system": {"comfyui_version": "0.48.0", "argv": sys.argv[1:]}, "devices": []})
    def do_POST(self):
        data = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self._json({"got": len(data), "ctype": self.headers.get("Content-Type"), "auth": self.headers.get("Authorization")})

class S(ThreadingHTTPServer):
    def server_bind(self):
        # HTTPServer.server_bind會反查主機名稱，GitHub的Mac機器上要等很久才起得來
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = "127.0.0.1", port

S(("127.0.0.1", port), H).serve_forever()
'''


def make_bundle(out, target, payload, extra_members=()):
    """假的離線套件：comfyui/ComfyUI/main.py ＋ 隨便一個大檔（讓它切成兩份），回 manifest 的位元組。"""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w") as tf:
        def add(name, data, mode=0o644):
            ti = tarfile.TarInfo(name)
            ti.size, ti.mode = len(data), mode
            tf.addfile(ti, io.BytesIO(data))
        add("comfyui/ComfyUI/main.py", FAKE_MAIN.encode())
        add("comfyui/python/blob.bin", payload)
        add("comfyui/python/python.exe" if os.name == "nt" else "comfyui/python/bin/python3", b"", 0o755)
        hl = tarfile.TarInfo("comfyui/python/blob-link.bin")
        hl.type, hl.linkname = tarfile.LNKTYPE, "comfyui/python/blob.bin"
        tf.addfile(hl)
        for m in extra_members:
            tf.addfile(*m)
    xz = lzma.compress(raw.getvalue())
    half = len(xz) // 2
    name = f"xconsole-comfyui-v0.48.0-{target}"
    parts = []
    for i, chunk in enumerate((xz[:half], xz[half:]), 1):
        pn = f"{name}.tar.xz.{i:03d}"
        with open(os.path.join(out, pn), "wb") as fh:
            fh.write(chunk)
        parts.append({"name": pn, "size": len(chunk), "sha256": hashlib.sha256(chunk).hexdigest()})
    m = {"release": "engines-comfyui-test", "comfyui": "v0.48.0", "torch": "2.14.1", "python": "3.12.16",
         "targets": {target: {"name": name, "size": len(xz), "sha256": hashlib.sha256(xz).hexdigest(),
                              "unpacked": len(raw.getvalue()), "parts": parts, "index": "cpu"}}}
    mb = json.dumps(m).encode()
    with open(os.path.join(out, A.COMFY_MANIFEST), "wb") as fh:
        fh.write(mb)
    return mb


def wait_job(timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        j = A._COMFY["job"]
        if j and j["state"] != "running":
            return j
        time.sleep(0.2)
    return A._COMFY["job"]


def wait_port(port, timeout=20):
    end = time.time() + timeout
    while time.time() < end:
        try:
            c = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
            c.request("GET", "/system_stats")
            c.getresponse().read()
            return True
        except OSError:
            time.sleep(0.3)
    return False


# ---- 固定版本清單接受 comfyui 段、格式錯就整份不用
with open(os.path.join(HERE, "engines.json"), encoding="utf-8") as fh:
    SHIPPED = json.load(fh)
pins = copy.deepcopy(SHIPPED)
pins["comfyui"] = {"release": "engines-comfyui-v0.48.0-t2.14.1", "manifest": {"size": 10, "sha256": "a" * 64}}
case("engines.json 加上 comfyui 段通過格式檢查", bool(A.check_pins(copy.deepcopy(pins))))
for bad in ({"release": "../x", "manifest": {"size": 10, "sha256": "a" * 64}},
            {"release": "engines-comfyui-x", "manifest": {"size": 10, "sha256": "zz"}}):
    pins["comfyui"] = bad
    case(f"comfyui 段格式錯整份不用（{bad['release']}）", A.check_pins(copy.deepcopy(pins)), None)

# ---- 依顯示卡挑版本
real = {k: getattr(A, k) for k in ("OS", "comfy_base", "has_nvidia", "lip_gpus", "_lip_tegra", "probe_amd_sysfs", "probe_gpus", "gpu_override")}


def pick_with(base="linux-x64", nv=(), tegra=None, amd=None, gpus=(), ov=None, targets=None):
    A.comfy_base = lambda: base
    A.OS = {"linux": "linux", "windows": "windows", "macos": "darwin"}.get(str(base).split("-")[0])
    A.has_nvidia = lambda: bool(nv)
    A.lip_gpus = lambda: list(nv)
    A._lip_tegra = lambda: tegra
    A.probe_amd_sysfs = lambda: amd
    A.probe_gpus = lambda: list(gpus)
    A.gpu_override = lambda: ov
    return A.comfy_pick(targets)[0]


RTX = {"name": "RTX 4090", "vram_gib": 24, "cc": 8.9, "driver": 590}
case("NVIDIA新驅動→CUDA 13版", pick_with(nv=[RTX]), "linux-x64-nvidia")
case("NVIDIA驅動565→CUDA 12.6版", pick_with(nv=[{**RTX, "driver": 565}]), "linux-x64-nvidia-cu126")
case("Pascal卡（運算能力6.1）→CUDA 12.6版", pick_with(nv=[{**RTX, "cc": 6.1}]), "linux-x64-nvidia-cu126")
case("NVIDIA驅動太舊→處理器版", pick_with(nv=[{**RTX, "driver": 535}]), "linux-x64-cpu")
case("Jetson Orin→處理器版", pick_with(base="linux-arm64", nv=[{**RTX, "vram_gib": None, "cc": 8.7}], tegra=36), "linux-arm64-cpu")
case("DGX Spark（arm64、統一記憶體）→CUDA 13版", pick_with(base="linux-arm64", nv=[{**RTX, "vram_gib": None, "cc": 12.1, "driver": 580}]),
     "linux-arm64-nvidia")
case("arm64沒有CUDA 12.6版→退回處理器", pick_with(base="linux-arm64", nv=[{**RTX, "driver": 565}],
                                               targets=["linux-arm64-nvidia", "linux-arm64-cpu"]), "linux-arm64-cpu")
case("Linux AMD→ROCm版", pick_with(amd=[{"name": "AMD GPU"}]), "linux-x64-amd")
case("Windows AMD→處理器版", pick_with(base="windows-x64", gpus=[{"name": "AMD Radeon 8060S"}]), "windows-x64-cpu")
case("Intel Arc→XPU版", pick_with(base="windows-x64", gpus=[{"name": "Intel(R) Arc(TM) B390"}]), "windows-x64-intel")
case("設定成不用顯示卡→處理器版", pick_with(nv=[RTX], ov="cpu"), "linux-x64-cpu")
case("Apple晶片→Mac版", pick_with(base="macos-arm64"), "macos-arm64")
case("不支援的平台→None", pick_with(base=None), None)
for k, v in real.items():
    setattr(A, k, v)

# ---- 說明檔：雜湊對不上不信、檔名不合格不收
tmp = tempfile.mkdtemp()
BASE = A.comfy_base()
TARGET = BASE if BASE == "macos-arm64" else f"{BASE}-cpu"
mb = make_bundle(tmp, TARGET, os.urandom(300_000))
PIN = {"release": "engines-comfyui-test", "manifest": {"size": len(mb), "sha256": hashlib.sha256(mb).hexdigest()}}
case("說明檔雜湊一致→收", bool(A.comfy_check_manifest(mb, PIN)))
try:
    A.comfy_check_manifest(mb + b" ", PIN)
    case("說明檔被改過→拒絕", False)
except ValueError:
    case("說明檔被改過→拒絕", True)
bad = json.loads(mb)
bad["targets"][TARGET]["parts"][0]["name"] = "../../evil.tar.xz.001"
bb = json.dumps(bad).encode()
try:
    A.comfy_check_manifest(bb, {"manifest": {"sha256": hashlib.sha256(bb).hexdigest()}})
    case("分割檔名帶路徑→拒絕", False)
except ValueError:
    case("分割檔名帶路徑→拒絕", True)

# ---- 解壓：擋 ..、絕對路徑、連結
evil = os.path.join(tempfile.mkdtemp(), "evil")
os.makedirs(evil)
links = []
for name, kind in (("comfyui/../../escaped.txt", tarfile.REGTYPE), ("/abs.txt", tarfile.REGTYPE), ("comfyui/link", tarfile.SYMTYPE),
                   ("comfyui/hardout", tarfile.LNKTYPE)):
    ti = tarfile.TarInfo(name)
    ti.type = kind
    if kind in (tarfile.SYMTYPE, tarfile.LNKTYPE):
        ti.linkname = "/etc/passwd" if kind == tarfile.SYMTYPE else "../../../../../etc/passwd"
        links.append((ti,))
    else:
        ti.size = 3
        links.append((ti, io.BytesIO(b"bad")))
make_bundle(evil, TARGET, b"x" * 1000, links)
m = json.load(open(os.path.join(evil, A.COMFY_MANIFEST)))
job = {"_cancel": False, "done_bytes": 0}
dest = os.path.join(tempfile.mkdtemp(), "out")
A._comfy_untar(job, [os.path.join(evil, p["name"]) for p in m["targets"][TARGET]["parts"]], dest)
case("解壓：正常檔案有出來", os.path.isfile(os.path.join(dest, "comfyui", "ComfyUI", "main.py")))
case("解壓：../ 跳脫的沒寫出去", os.path.exists(os.path.join(os.path.dirname(os.path.dirname(dest)), "escaped.txt")), False)
case("解壓：連結沒建", os.path.lexists(os.path.join(dest, "comfyui", "link")), False)
case("解壓：指到套件外的硬連結沒建", os.path.lexists(os.path.join(dest, "comfyui", "hardout")), False)
case("解壓：套件內的硬連結複製成檔案", open(os.path.join(dest, "comfyui", "python", "blob-link.bin"), "rb").read()
     == open(os.path.join(dest, "comfyui", "python", "blob.bin"), "rb").read())
case("解壓：讀了全部分割檔", job["done_bytes"], sum(p["size"] for p in m["targets"][TARGET]["parts"]))

# ---- 從資料夾安裝、帶起服務、經代理連進去
HOMEDIR = tempfile.mkdtemp()
A.comfy_home = lambda reg=None: HOMEDIR
A.comfy_pin = lambda: PIN
A.in_browse_roots = lambda p, roots=None: p
_real_python = A.comfy_python
A.comfy_python = lambda app: sys.executable if os.path.isfile(_real_python(app)) else os.path.join(app, "missing-python")
A.comfy_probe = lambda app: {"torch": "2.14.1+cpu", "device": "cpu", "name": ""}
# 同一台CI機器上幾個工作同時跑這支測試：各用自己的一段埠，不然會挑到同一個埠、接到別人的假ComfyUI
with socket.socket() as _s:
    _s.bind(("127.0.0.1", 0))            # Windows會保留好幾段埠，自己挑的可能整段都不能用
    _base = min(_s.getsockname()[1], 65500)
A.COMFY_PORTS = range(_base, _base + 10)

code, out = A.comfy_install({"target": "linux-x64-nvidia" if TARGET != "linux-x64-nvidia" else "macos-arm64", "local": tmp})
case("不是這台平台的版本→擋", code, 400)
code, out = A.comfy_install({"local": os.path.join(tmp, "nope")})
case("資料夾裡沒有說明檔→擋", code, 400)
code, out = A.comfy_install({"target": TARGET, "local": tmp})
case("從資料夾安裝：開始", (code, out.get("error")), (200, None))
j = wait_job()
case("從資料夾安裝：完成", (j["state"], j.get("error")), ("done", None))
st = A.comfy_installed()
case("安裝狀態寫好、埠在範圍內", bool(st) and st["port"] in A.COMFY_PORTS)
case("離線安裝不會把分割檔搬走", all(os.path.isfile(os.path.join(tmp, p["name"])) for p in json.loads(mb)["targets"][TARGET]["parts"]))
case("模型資料夾建好", os.path.isdir(os.path.join(st["data"], "models", "checkpoints")))
yml = open(os.path.join(st["data"], "extra_model_paths.yaml"), encoding="utf-8").read()
case("xConsole下載的畫圖模型也列進ComfyUI", json.dumps(A.sd_root()) in yml and "loras: lora" in yml)
case("服務起來了", wait_port(st["port"]))
case("服務狀態 active", A.unit_state(A.COMFY_UNIT), "active")
c = http.client.HTTPConnection("127.0.0.1", st["port"], timeout=5)
c.request("GET", "/system_stats")
argv = json.loads(c.getresponse().read())["system"]["argv"]
case("只聽本機", argv[argv.index("--listen") + 1], "127.0.0.1")
case("PyTorch用不到顯示卡時帶 --cpu、前端不連網際網路（--offline）", "--cpu" in argv and "--offline" in argv)
code, s = A.comfy_status()
case("狀態：裝好的版本與服務", (s["installed"]["target"], s["service"]), (TARGET, "active"))

srv = ThreadingHTTPServer(("127.0.0.1", 0), A.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
ap = srv.server_address[1]


def raw(method, path, body=None, token=A.TOKEN):
    c = http.client.HTTPConnection("127.0.0.1", ap, timeout=10)
    c.request(method, path, body=body, headers={**({"Authorization": f"Bearer {token}"} if token else {}),
                                                **({"Content-Type": "application/json"} if body else {})})
    r = c.getresponse()
    return r.status, r.read()


case("代理轉送：沒帶權杖 401", raw("GET", "/comfyui/system_stats", token=None)[0], 401)
case("代理轉送：權杖錯 401", raw("GET", "/comfyui/system_stats", token="x" * 40)[0], 401)
conn = comfy.Conn(f"http://127.0.0.1:{ap}/comfyui", A.TOKEN, "", 10)
case("代理轉送：ComfyUI的 /system_stats", comfy.system_info(conn)["version"], "0.48.0")
got = conn.json("POST", "/prompt", {"prompt": {"1": {"x": "y" * 5000}}})
case("代理轉送：POST本文完整、權杖不會送給ComfyUI", (got["got"] > 5000, got["ctype"], got["auth"]), (True, "application/json", None))
ws = conn.ws("abc")
case("代理轉送：WebSocket握手通過、收到ComfyUI送的訊息", ws.recv(), {"type": "status", "data": {"ok": 1}})
ws.close()

A.comfy_ctl({"action": "stop"})
case("停止後代理回 503", raw("GET", "/comfyui/system_stats")[0], 503)
case("不認得的動作擋掉", A.comfy_ctl({"action": "rm -rf"})[0], 400)
code, out = A.comfy_ctl({"action": "start"})
up = code == 200 and wait_port(st["port"])
case("再啟動", up or (code, out, A.unit_state(A.COMFY_UNIT), open(A.engine_file("comfyui", ".log"), errors="replace").read()[-1500:]), True)

# ---- 重裝（換版）：埠沿用、舊的程式資料夾清掉、模型資料夾不動
marker = os.path.join(st["data"], "models", "checkpoints", "mine.safetensors")
open(marker, "w").close()
mb2 = make_bundle(tmp, TARGET, os.urandom(200_000))
PIN.update(manifest={"size": len(mb2), "sha256": hashlib.sha256(mb2).hexdigest()})
code, _ = A.comfy_install({"target": TARGET, "local": tmp})
j = wait_job()
st2 = A.comfy_installed()
case("重裝：完成", (code, j["state"]), (200, "done"))
case("重裝：埠沿用", st2["port"], st["port"])
case("重裝：舊的程式資料夾清掉", os.path.isdir(st["app"]) and st["app"] != st2["app"], False)
case("重裝：使用者的模型留著", os.path.isfile(marker))
case("重裝：服務重新起來", wait_port(st2["port"]))

# ---- 下載中取消、說明檔對不上（離線資料夾放了別版的）
PIN.update(manifest={"size": 1, "sha256": "b" * 64})
code, out = A.comfy_install({"target": TARGET, "local": tmp})
case("離線資料夾的說明檔跟固定版本不符→擋", (code, "不一致" in out.get("error", "")), (502, True))
PIN.update(manifest={"size": len(mb2), "sha256": hashlib.sha256(mb2).hexdigest()})

# ---- 學生自己的電腦（經本機使用者通道）：只看得到狀態、記錄與模型清單，安裝與啟動要老師在學校的主控台做
case("使用者通道：看得到ComfyUI狀態、記錄、模型清單",
     all(A.USER_GET.fullmatch(x) for x in ("/comfy/bundle", "/comfy/bundle/log", "/comfy/bundle/models")))
case("使用者通道：不能安裝、下載入門模型、啟動停止、取消",
     not any(A.USER_POST.fullmatch(x) for x in ("/comfy/bundle/install", "/comfy/bundle/starter", "/comfy/bundle/ctl",
                                                 "/comfy/bundle/cancel", "/comfy/scan")))
code, body = raw("GET", "/comfy/bundle/models")
got = json.loads(body)
case("內建ComfyUI的模型清單（不必能瀏覽資料夾）", (code, any("mine.safetensors" in json.dumps(x) for x in got["folders"]["checkpoints"])), (200, True))

# ---- 教學入門模型與內部鏡像：假的Hugging Face、假的主控台鏡像、假的GitHub
from http.server import BaseHTTPRequestHandler  # noqa: E402
STARTER = os.urandom(300_000)
PART = os.urandom(120_000)
MIRROR_MODE = {"mode": "pending", "hits": 0}


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _bytes(self, data):
        rng = self.headers.get("Range")
        start = int(rng[6:-1]) if rng else 0
        self.send_response(206 if start else 200)
        self.send_header("Content-Length", str(len(data) - start))
        self.end_headers()
        self.wfile.write(data[start:])

    def do_GET(self):  # noqa: N802
        if self.path == f"/hf/{A.COMFY_STARTER['repo']}/resolve/main/{A.COMFY_STARTER['file']}":
            return self._bytes(STARTER)
        if self.path.startswith("/mirror/comfyui/"):
            MIRROR_MODE["hits"] += 1
            if self.headers.get("Authorization") != f"Bearer {A.TOKEN}":
                self.send_response(401)
                self.end_headers()
                return
            if MIRROR_MODE["mode"] == "pending" and MIRROR_MODE["hits"] == 1:
                b = json.dumps({"error": "內部鏡像正在下載", "mirror_pending": True}).encode()
                self.send_response(503)
                self.send_header("Content-Length", str(len(b)))
                self.end_headers()
                self.wfile.write(b)
                return
            if MIRROR_MODE["mode"] == "missing":
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            return self._bytes(PART)
        if self.path.startswith("/gh/"):
            return self._bytes(PART)
        self.send_response(404)
        self.end_headers()


fake = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
threading.Thread(target=fake.serve_forever, daemon=True).start()
FB = f"http://127.0.0.1:{fake.server_address[1]}"
A.COMFY_STARTER.update(size=len(STARTER), sha256=hashlib.sha256(STARTER).hexdigest())
_hf = A.hf_base
A.hf_base = lambda: FB + "/hf"
code, _ = A.comfy_starter()
j = wait_job()
case("入門模型：下載、核對雜湊後放進checkpoints", (code, j["state"], j.get("kind")), (200, "done", "starter"))
case("入門模型：狀態顯示已下載", A.comfy_status()[1]["starter"]["have"])
case("入門模型：已經有就不再下載", A.comfy_starter()[1].get("have"))

# ---- 自己裝的ComfyUI：入門模型下到它的checkpoints、共用xConsole畫圖模型要改它的設定檔（只動xConsole那一段）
own = os.path.join(A.HOME, "ComfyUI")
os.makedirs(os.path.join(own, "models", "checkpoints"), exist_ok=True)
with open(os.path.join(own, "main.py"), "w") as fh:
    fh.write("# ComfyUI\n")
yml = os.path.join(own, "extra_model_paths.yaml")
with open(yml, "w") as fh:
    fh.write("mine:\n  base_path: /data/models\n")
code, sc = A.comfy_scan(own)
case("自己裝的：掃描帶入門模型與設定檔狀態", (code, sc["starter"]["have"], sc["share"]), (200, False, {"file": yml, "on": False}))
case("自己裝的：資料夾不在允許的範圍不下載", A.comfy_starter("/etc")[0], 400)
case("自己裝的：內建那份不能當成自己裝的", A.comfy_starter(A.comfy_installed()["data"])[0], 400)
code, _ = A.comfy_starter(own)
j = wait_job()
case("自己裝的：入門模型下到它的checkpoints", (code, j["state"], A.comfy_scan(own)[1]["starter"]["have"]), (200, "done", True))
code, r = A.comfy_share({"path": own, "on": True})
txt = open(yml).read()
case("共用模型：加上xConsole段落、原本的設定留著、先備份",
     (code, A.COMFY_SHARE_BEGIN in txt, "mine:" in txt, json.dumps(A.sd_root()) in txt, os.path.isfile(yml + ".xconsole-bak")), (200, True, True, True, True))
A.comfy_share({"path": own, "on": True})
case("共用模型：重按不會加兩段", open(yml).read().count("xconsole_models:"), 1)
case("共用模型：掃描顯示已共用", A.comfy_scan(own)[1]["share"]["on"])
A.comfy_share({"path": own, "on": False})
case("停止共用：拿掉xConsole段落、原本的設定原封不動", open(yml).read(), "mine:\n  base_path: /data/models\n")
bare = os.path.join(A.HOME, "OtherComfy")
os.makedirs(os.path.join(bare, "models", "vae"), exist_ok=True)
case("找不到設定檔：不亂寫別的地方", (A.comfy_scan(bare)[1]["share"]["file"], A.comfy_share({"path": bare, "on": True})[0]), (None, 409))
case("使用者通道：不能替自己裝的ComfyUI下載或改設定", not any(A.USER_POST.fullmatch(x) for x in ("/comfy/starter", "/comfy/share")))
A.hf_base = _hf

A.COMFY_MIRROR_WAIT = 1
_mb, _url = A.mirror_base, A.comfy_url
A.mirror_base = lambda: FB + "/mirror"
A.GROUP_MIRROR["base"] = FB + "/mirror"
A.comfy_url = lambda p, name: f"{FB}/gh/{name}"
f = {"name": "xconsole-comfyui-v0-test.tar.xz.001", "size": len(PART), "sha256": hashlib.sha256(PART).hexdigest()}
job = {"_cancel": False, "done_bytes": 0, "total_bytes": len(PART), "_speed": [], "phase": "download", "warnings": []}
dest = os.path.join(tempfile.mkdtemp(), f["name"])
A.comfy_fetch_part(job, {"release": "engines-comfyui-test"}, f, dest)
case("內部鏡像還在下載：等一下再拿，拿到後雜湊相符", (MIRROR_MODE["hits"] >= 2, os.path.getsize(dest)), (True, len(PART)))
os.remove(dest)
MIRROR_MODE.update(mode="missing", hits=0)
A.comfy_fetch_part(job, {"release": "engines-comfyui-test"}, f, dest)
case("主控台沒有這一版：自己去GitHub拿", (MIRROR_MODE["hits"], os.path.getsize(dest)), (1, len(PART)))
A.mirror_base, A.comfy_url = _mb, _url
A.GROUP_MIRROR["base"] = ""
fake.shutdown()

# ---- 解除安裝：預設留模型
code, _ = A.comfy_ctl({"action": "uninstall"})
case("解除安裝：成功", code, 200)
case("解除安裝：程式刪了", os.path.isdir(st2["app"]), False)
case("解除安裝：模型留著", os.path.isfile(marker))
case("解除安裝：狀態清掉", A.comfy_installed(), None)
case("解除安裝後代理回 503", raw("GET", "/comfyui/system_stats")[0], 503)
srv.shutdown()
shutil.rmtree(HOMEDIR, ignore_errors=True)

print("\n全部通過" if not FAILS else f"\n失敗 {len(FAILS)} 項：" + "、".join(FAILS))
sys.exit(1 if FAILS else 0)
