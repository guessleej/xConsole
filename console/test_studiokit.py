"""畫圖與影片測試共用的環境：同一個行程裡跑真的主控台與真的代理（各自的 HTTP 入口），只有畫圖引擎是替身。

替身照 sd-cli 的參數寫檔、印進度；影片用 FFmpeg 產一小段（沒有 FFmpeg 時寫一個假檔頭）。HOME 隔離，不連外。
"""
import json
import os
import ssl
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

TMP = os.path.realpath(tempfile.mkdtemp(prefix="xc-studio-"))
os.environ.update(HOME=TMP, USERPROFILE=TMP, XCONSOLE_HOME=TMP, XCONSOLE_TEST_ACTIVATION="1")
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "agent")]
import xconsole_agent as A  # noqa: E402
import xconsole_server as X  # noqa: E402

RESULT = {"ok": True}
SPEED = {"secs": 0.05}                      # 替身每一步花多久：要測排隊與取消時調慢


def check(name, cond, detail=""):
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"：{str(detail)[:900]}" if detail and not cond else ""), flush=True)
    RESULT["ok"] = RESULT["ok"] and bool(cond)


def wait(fn, secs=40):
    end = time.time() + secs
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.05)
    return None


FF = A.ffmpeg_exe()
CALLS = os.path.join(TMP, "calls.jsonl")
FAKE = os.path.join(TMP, "fake_sd.py")
with open(FAKE, "w", encoding="utf-8") as fh:
    fh.write(f"""
import json, subprocess, sys, time
secs, a = float(sys.argv[1]), sys.argv[2:]
get = lambda k, d=None: a[a.index(k) + 1] if k in a else d
out, steps, n = get('-o'), int(get('--steps')), int(get('-b', 1))
open({CALLS!r}, 'a').write(json.dumps(a) + '\\n')
for k in range(n):
    for i in range(1, steps + 1):
        print(f'| {{i}}/{{steps}} - 2.00it/s', end='\\r', flush=True); time.sleep(secs)
    print('\\n[I] vae_decode completed in 1 s', flush=True)
if 'FAIL' in get('-p', ''):
    print('[ERROR] out of memory', flush=True); sys.exit(1)
if out.endswith('.webm'):
    ff, size = {FF!r}, f"{{get('-W')}}x{{get('-H')}}"
    if not ff:
        open(out, 'wb').write(b'\\x1a\\x45\\xdf\\xa3' + bytes(4000)); sys.exit(0)
    sys.exit(subprocess.call([ff, '-v', 'error', '-y', '-f', 'lavfi', '-i', f'testsrc2=s={{size}}:r=12:d=1', '-f', 'lavfi', '-i', 'sine=d=1',
                              '-c:v', 'libvpx', '-b:v', '800k', '-g', '1', '-c:a', 'libopus', out]))
import struct, zlib
chunk = lambda t, d: struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d) & 0xFFFFFFFF)
w, h = int(get('-W')), int(get('-H'))
raw = zlib.compress(b''.join(b'\\0' + bytes((x * 3 + y * 5 + c * 70) % 256 for x in range(w) for c in range(3)) for y in range(h)))
for k in range(n):
    with open(out if n == 1 else out.replace('.png', f'_{{k}}.png'), 'wb') as f:
        f.write(b'\\x89PNG\\r\\n\\x1a\\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)) + chunk(b'IDAT', raw) + chunk(b'IEND', b''))
""")

A.registry()
_ARGV = A.sd_argv
A.disk_free = lambda p: (500.0, 1000.0)
A._gen_sample = lambda: (64.0, {})
A.sd_cli_exe = lambda reg=None: "/h/stable-diffusion.cpp-master-1204-682da3a/sd-cli"
A.sd_argv = lambda exe, *a: [sys.executable, FAKE, str(SPEED["secs"])] + _ARGV(exe, *a)[1:]
A.sd_gguf_unfold = lambda p: None
A.sd_admit = lambda *a, **k: {"allow": True, "need_gib": 1.0, "warnings": [], "plan": {"offload": False, "split": False, "gpu": None}}


def part(role, folder, file):
    full = os.path.join(A.sd_root(), folder, file)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "wb") as f:
        f.write(b"GGUF" + bytes(996))
    return {"role": role, "folder": folder, "file": file, "size": 1000, "repo": f"a/{folder}", "path": file}


IMG = {"width": 64, "height": 64, "steps": 2, "cfg": 1.0, "image": "ref"}
VID = {"width": 128, "height": 96, "steps": 2, "cfg": 1.0, "frames": 13, "fps": 12, "frame_step": 4}
A._sd_save({
    "pic": {"title": "畫圖甲", "kind": "image", "parts": [part("diffusion", "pic", "m.gguf")], "defaults": IMG},
    "sketch": {"title": "畫圖乙", "kind": "image", "parts": [part("model", "sk", "m.gguf")], "defaults": {k: v for k, v in IMG.items() if k != "image"}},
    "clip": {"title": "影片甲", "kind": "video", "parts": [part("diffusion", "clip", "m.gguf")], "defaults": {**VID, "image": "init"}},
})


class AgentHandler(A.Handler):
    def log_message(self, *a):
        pass


def serve(handler):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return f"http://127.0.0.1:{srv.server_address[1]}"


AGENT = serve(AgentHandler)
X.node_url = lambda node, path: AGENT + path
X.node_token = lambda node: A.TOKEN
X.node_ctx = lambda node: ssl.create_default_context()
X.set_credentials("admin", "studio-admin-pw")
X.update_fleet(lambda c: c.__setitem__("nodes", [{"id": "n1", "name": "測試機", "host": "127.0.0.1", "token": ""}]))
X.MEDIA.poll = 0.1
BASE = serve(X.Handler)


def raw(method, path, body=None, headers=None):
    """回 (狀態碼, 標頭, 位元組)。"""
    data = body if isinstance(body, (bytes, type(None))) else json.dumps(body).encode()
    r = urllib.request.Request(BASE + path, data=data, method=method, headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(r, timeout=90) as resp:
            return resp.status, resp.headers, resp.read()
    except urllib.error.HTTPError as ex:
        return ex.code, ex.headers, ex.read()


class Who:
    """一個登入的人。"""

    def __init__(self, name=None, pw=None):
        self.h = {}
        if name:
            st, h, _ = raw("POST", "/api/login", {"username": name, "password": pw})
            assert st == 200, (name, st)
            self.h = {"Cookie": h["Set-Cookie"].split(";")[0]}

    def __call__(self, method, path, body=None):
        st, _, b = raw(method, path, body, self.h)
        return st, json.loads(b or b"{}")


def member(name, role="user"):
    """建一個帳號並登入。"""
    X.set_credentials(name, "studio-user-pw", role)
    return Who(name, "studio-user-pw")


def done():
    print("\n全部通過" if RESULT["ok"] else "\n有項目失敗")
    sys.stdout.flush()
    os._exit(0 if RESULT["ok"] else 1)
