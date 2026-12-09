"""MCP常用服務要的執行環境（Node.js、uv）：主控台一鍵下載官方原檔，核對寫死的sha256，解到主控台自己的資料夾。

不動系統：不跑安裝程式、不改PATH、不要系統管理員權限；只有MCP服務找指令時會多找這幾個資料夾。
版本與雜湊寫死在PINS：換版時從nodejs.org的SHASUMS256.txt與uv發行頁的.sha256抄。
"""
import hashlib
import os
import platform
import shutil
import sys
import tarfile
import tempfile
import threading
import time
import urllib.request
import zipfile

NODE_VER = "26.14.0"
UV_VER = "0.13.13"
_NODE = f"https://nodejs.org/dist/v{NODE_VER}/node-v{NODE_VER}-"
_UV = f"https://github.com/astral-sh/uv/releases/download/{UV_VER}/uv-"
PINS = {
    "node": {
        ("windows", "x64"): (_NODE + "win-x64.zip", "3a86e25cddbf8d669289f91130c59ba6b0d4a0f4726a5a1d85f26ea50806920c"),
        ("windows", "arm64"): (_NODE + "win-arm64.zip", "0ac064b041fe012ca8f95ee97f021f1d9538bb01b891d069a26a1874d1a17c20"),
        ("linux", "x64"): (_NODE + "linux-x64.tar.xz", "9d71dc178e15eb59247e7acfc863b1ad501d0c8feffbec81ff775d43cfb0e8f1"),
        ("linux", "arm64"): (_NODE + "linux-arm64.tar.xz", "99064162db575e6a4cf77a6c34ea278b41d535808078766ec6ebd833915e872b"),
        ("darwin", "arm64"): (_NODE + "darwin-arm64.tar.gz", "1c65aaa7d4f1a86e3448f09c536ea45f6e23e2ef472390eee080e9a8deb9a1fe"),
        ("darwin", "x64"): (_NODE + "darwin-x64.tar.gz", "beb83702da2b17cef03a9b714ece776ccdc4cc424c21d6403e4f5d12d9a74ce8"),
    },
    "uv": {
        ("windows", "x64"): (_UV + "x86_64-pc-windows-msvc.zip", "b656d0fee47bfac6d2656743c74131b248aaadcfa7359fa0b0c05b07d8ed576a"),
        ("windows", "arm64"): (_UV + "aarch64-pc-windows-msvc.zip", "c01879cbb34ff21add63abe9a3ff44ce164eebf630b559b9a0fc3776604a86b9"),
        ("linux", "x64"): (_UV + "x86_64-unknown-linux-gnu.tar.gz", "f5721ccf97321af0b405ca7d615a830a332848e3dfb293bcd93e95c829ab37a9"),
        ("linux", "arm64"): (_UV + "aarch64-unknown-linux-gnu.tar.gz", "0fde2c32458c8679c6abfd391a99a3c313527d777859ac2331aa9882bff0aa9e"),
        ("darwin", "arm64"): (_UV + "aarch64-apple-darwin.tar.gz", "9e859ab62a9ad9a37ad8f33bb6982fd1529f1d6cd166355b77eb30fec703a5e5"),
        ("darwin", "x64"): (_UV + "x86_64-apple-darwin.tar.gz", "3d03adbdd9f943190a6cc21042396d084f5389a2f2fdeea947616ed8f39d90f5"),
    },
}
LABEL = {"node": f"Node.js {NODE_VER}", "uv": f"uv {UV_VER}"}
PROVIDES = {"node": ("node", "npx", "npm"), "uv": ("uv", "uvx")}
MAX_BYTES = 120 * 1024 * 1024
_LOCK = threading.Lock()
_JOBS = {}


def plat():
    os_ = {"win32": "windows", "darwin": "darwin"}.get(sys.platform, "linux")
    arch = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(platform.machine().lower(), "")
    return os_, arch


def root(state_dir, name):
    return os.path.join(state_dir, "runtimes", name)


def bin_dirs(state_dir):
    """MCP服務找指令時多找的資料夾：Windows的node.exe在最上層，其他系統在bin/；uv兩邊都在最上層。"""
    node = root(state_dir, "node")
    return [node if sys.platform == "win32" else os.path.join(node, "bin"), root(state_dir, "uv")]


def status(state_dir):
    with _LOCK:
        jobs = {k: dict(v) for k, v in _JOBS.items()}
    out = {}
    for name in PINS:
        pin = PINS[name].get(plat())
        out[name] = {"label": LABEL[name], "supported": bool(pin),
                     "installed": os.path.isfile(os.path.join(root(state_dir, name), ".version")), **jobs.get(name, {})}
    return out


def _fetch(url, sha, job):
    req = urllib.request.Request(url, headers={"User-Agent": "xconsole-mcp-runtime"})
    h = hashlib.sha256()
    fd, tmp = tempfile.mkstemp(suffix=os.path.basename(url))
    try:
        with os.fdopen(fd, "wb") as fh, urllib.request.urlopen(req, timeout=60) as r:
            job["total"] = int(r.headers.get("Content-Length") or 0) or None
            while chunk := r.read(1 << 20):
                job["got"] += len(chunk)
                if job["got"] > MAX_BYTES:
                    raise ValueError("下載的檔案比預期大很多，已停止")
                h.update(chunk)
                fh.write(chunk)
        if h.hexdigest() != sha:
            raise ValueError("下載的檔案跟官方公布的sha256對不上，沒有安裝")
        return tmp
    except BaseException:
        os.remove(tmp)
        raise


def _unpack(archive, dest):
    """解到dest：拿掉壓縮檔外層那一個資料夾；不收往上跳或絕對路徑的檔案。"""
    if archive.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            for i in z.infolist():
                parts = [p for p in i.filename.replace("\\", "/").split("/") if p]
                if i.filename.startswith(("/", "\\")) or ".." in parts or ":" in i.filename:
                    raise ValueError(f"壓縮檔裡有不安全的路徑：{i.filename[:80]}")
            z.extractall(dest)
    else:
        with tarfile.open(archive) as t:
            t.extractall(dest, filter="data")
    tops = os.listdir(dest)
    if len(tops) == 1 and os.path.isdir(os.path.join(dest, tops[0])):
        inner = os.path.join(dest, tops[0])
        for n in os.listdir(inner):
            os.replace(os.path.join(inner, n), os.path.join(dest, n))
        os.rmdir(inner)


def _run(state_dir, name, job, on_done):
    url, sha = PINS[name][plat()]
    tmp = None
    stage = root(state_dir, name) + ".new"
    try:
        tmp = _fetch(url, sha, job)
        job["state"] = "unpacking"
        shutil.rmtree(stage, ignore_errors=True)
        os.makedirs(stage)
        _unpack(tmp, stage)
        with open(os.path.join(stage, ".version"), "w", encoding="utf-8") as fh:
            fh.write(LABEL[name])
        dest = root(state_dir, name)
        shutil.rmtree(dest, ignore_errors=True)
        os.replace(stage, dest)
        job.update(state="done", finished=time.time())
    except Exception as exc:  # noqa: BLE001
        shutil.rmtree(stage, ignore_errors=True)
        job.update(state="failed", error=str(exc)[:300], finished=time.time())
    finally:
        if tmp and os.path.exists(tmp):
            os.remove(tmp)
    if on_done:
        on_done(name, job["state"] == "done")


def install(state_dir, name, on_done=None):
    """背景下載安裝；同一個在裝就回現在的進度。"""
    if name not in PINS:
        raise ValueError("只能裝Node.js或uv")
    if not PINS[name].get(plat()):
        raise ValueError(f"{LABEL[name]}沒有這台系統（{'／'.join(plat())}）的官方版本，請手動安裝")
    with _LOCK:
        job = _JOBS.get(name)
        if job and job["state"] in ("downloading", "unpacking"):
            return dict(job)
        job = _JOBS[name] = {"state": "downloading", "got": 0, "total": None, "error": "", "started": time.time()}
    threading.Thread(target=_run, args=(state_dir, name, job, on_done), daemon=True).start()
    return dict(job)

