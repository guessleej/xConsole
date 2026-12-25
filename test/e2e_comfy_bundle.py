#!/usr/bin/env python3
"""內建 ComfyUI 離線套件的實機驗收：照代理的流程從正式版下載、解開、啟動，再讓 ComfyUI 產一張圖。
套件在 x64 的 Linux 上照目標平台挑檔案打包，在那裡跑不起來；到目標平台上跑過這支才算數。

    python test/e2e_comfy_bundle.py --release engines-comfyui-… --target windows-arm64-cpu
"""
import argparse
import hashlib
import json
import os
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ.setdefault("XCONSOLE_HOME", tempfile.mkdtemp(prefix="xc-comfy-e2e-"))
sys.path.insert(0, os.path.join(ROOT, "agent"))
import xconsole_agent as A  # noqa: E402

# 不需要模型的最小流程：產一張純色圖並存檔，走得到就代表 PyTorch、節點與存檔都正常
GRAPH = {"1": {"class_type": "EmptyImage", "inputs": {"width": 64, "height": 64, "batch_size": 1, "color": 0xBF181F}},
         "2": {"class_type": "SaveImage", "inputs": {"images": ["1", 0], "filename_prefix": "e2e"}}}


def get(url, body=None):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body else None, headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--release", required=True)
    ap.add_argument("--target", required=True)
    a = ap.parse_args()
    with urllib.request.urlopen(A.comfy_url({"release": a.release}, A.COMFY_MANIFEST), timeout=60) as r:
        raw = r.read()
    pin = {"release": a.release, "manifest": {"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}}
    A.comfy_pin = lambda: pin
    code, out = A.comfy_install({"target": a.target})
    if code != 200:
        raise SystemExit(f"不能安裝：{out}")
    last = None
    while (job := A._COMFY["job"])["state"] == "running":
        if job["phase"] != last:
            last = job["phase"]
            print(time.strftime("%H:%M:%S"), last, flush=True)
        time.sleep(2)
    if job["state"] != "done":
        raise SystemExit(f"安裝失敗：{job['error']}\n" + (A.load_text(A.engine_file("comfyui", ".log")) or "")[-3000:])
    st = A.comfy_installed()
    base = f"http://127.0.0.1:{st['port']}"
    print("裝好了：", {k: st[k] for k in ("target", "comfyui", "torch", "device")}, job["warnings"])
    nodes = get(base + "/object_info")
    if "UnetLoaderGGUF" not in nodes:
        raise SystemExit("GGUF 節點沒有載入")
    pid = get(base + "/prompt", {"prompt": GRAPH})["prompt_id"]
    for _ in range(60):
        done = get(f"{base}/history/{pid}").get(pid)
        if done:
            break
        time.sleep(1)
    img = done and done["status"]["status_str"] == "success" and done["outputs"]["2"]["images"][0]
    if not img or not os.path.isfile(os.path.join(st["data"], "output", img["filename"])):
        raise SystemExit(f"沒有產出圖：{done}")
    print(f"產出 {img['filename']}，{len(nodes)} 種節點")
    A.comfy_ctl({"action": "stop"})


if __name__ == "__main__":
    main()
    sys.stdout.flush()
    os._exit(0)         # 代理的背景執行緒不會自己結束
