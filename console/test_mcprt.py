#!/usr/bin/env python3
"""MCP執行環境一鍵安裝（mcprt）：雜湊對不上不裝、壓縮檔外層資料夾拿掉、往上跳的路徑擋下、裝好後MCP找得到指令。
跑法：python3 test_mcprt.py（不連外：下載換成本機假檔）
"""
import hashlib
import io
import os
import shutil
import sys
import tempfile
import time
import zipfile

import mcphub
import mcprt

d = tempfile.mkdtemp(prefix="xc-mcprt-")


def zbytes(files):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n, b in files.items():
            z.writestr(n, b)
    return buf.getvalue()


def fake(data):
    class R(io.BytesIO):
        headers = {"Content-Length": str(len(data))}
        def __enter__(self): return self
        def __exit__(self, *a): return False
    mcprt.urllib.request.urlopen = lambda req, timeout=0: R(data)


def wait(name):
    for _ in range(200):
        st = mcprt.status(d)[name]
        if st.get("state") in ("done", "failed"):
            return st
        time.sleep(0.02)
    raise AssertionError("安裝沒結束")


exe = "uvx.exe" if sys.platform == "win32" else "uvx"
good = zbytes({exe: b"#!/bin/sh\n", "uv" + (".exe" if sys.platform == "win32" else ""): b"x"})
mcprt.PINS["uv"][mcprt.plat()] = ("https://example.invalid/uv.zip", hashlib.sha256(good).hexdigest())

# 雜湊對不上：不裝、說清楚
fake(good + b"tampered")
mcprt.install(d, "uv")
st = wait("uv")
assert st["state"] == "failed" and "sha256" in st["error"] and not st["installed"], st
assert not os.path.exists(mcprt.root(d, "uv"))

# 正常：裝好、MCP照額外資料夾找得到uvx
fake(good)
mcprt.install(d, "uv")
st = wait("uv")
assert st["state"] == "done" and st["installed"], st
os.chmod(os.path.join(mcprt.root(d, "uv"), exe), 0o700)
mcphub.EXTRA_PATHS[:] = mcprt.bin_dirs(d)
assert mcphub._which("uvx", "") == os.path.join(mcprt.root(d, "uv"), exe)

# 外層資料夾拿掉；往上跳的路徑擋下
z = os.path.join(d, "n.zip")
open(z, "wb").write(zbytes({"node-v1/node.exe": b"x", "node-v1/node_modules/npm/a.js": b"y"}))
os.makedirs(os.path.join(d, "o1"))
mcprt._unpack(z, os.path.join(d, "o1"))
assert sorted(os.listdir(os.path.join(d, "o1"))) == ["node.exe", "node_modules"]
open(z, "wb").write(zbytes({"../evil.txt": b"x"}))
try:
    mcprt._unpack(z, os.path.join(d, "o2"))
    raise AssertionError("沒擋住往上跳的路徑")
except ValueError:
    pass

assert all(len(sha) == 64 for p in mcprt.PINS.values() for _, sha in p.values())
try:
    mcprt.install(d, "docker")
    raise AssertionError("只能裝Node.js或uv")
except ValueError:
    pass
shutil.rmtree(d)
print("test_mcprt：全部通過")
