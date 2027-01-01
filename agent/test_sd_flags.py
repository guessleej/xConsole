#!/usr/bin/env python3
"""畫圖與影片：組給 sd-cli 的每個參數，固定版本的 sd-cli 都要認得（不認得的參數會讓 sd-cli 印用法後直接結束）。
  1. sd_cli_flags.json 記的是 engines.json 固定的那一版
  2. 預設清單裡每個模型、各種用法（參考圖、首尾幀、參考影片與聲音、多張、LoRA、卸載、上限、關 flash attention）組出來的參數都在清單裡
跑法：python3 test_sd_flags.py
換 sd 版本後：python3 test_sd_flags.py --refresh（從固定 commit 的原始碼重抓參數清單）
"""
import json
import os
import re
import sys
import tempfile
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["XCONSOLE_HOME"] = tempfile.mkdtemp(prefix="xc-sdflags-")
sys.path.insert(0, HERE)
import xconsole_agent as A  # noqa: E402

FLAGS = os.path.join(HERE, "sd_cli_flags.json")
PIN = json.load(open(os.path.join(HERE, "engines.json"), encoding="utf-8"))["sd"]
SOURCES = ("examples/common/common.cpp", "examples/cli/main.cpp")

if "--refresh" in sys.argv:
    found = set()
    for f in SOURCES:
        url = f"https://raw.githubusercontent.com/leejet/stable-diffusion.cpp/{PIN['commit']}/{f}"
        with urllib.request.urlopen(url, timeout=60) as r:
            found |= set(re.findall(r'"(-{1,2}[A-Za-z][\w-]*)"', r.read().decode("utf-8")))
    with open(FLAGS, "w", encoding="utf-8") as fh:
        json.dump({"tag": PIN["tag"], "flags": sorted(found)}, fh, ensure_ascii=False, indent=0)
    print(f"已更新 {FLAGS}：{PIN['tag']}，{len(found)} 個參數")
    sys.exit(0)

OK = True


def case(name, good, detail=""):
    global OK
    OK &= bool(good)
    print(f"[{'通過' if good else '失敗'}] {name}" + (f"（{detail}）" if detail != "" and not good else ""))


known = json.load(open(FLAGS, encoding="utf-8"))
case("參數清單是固定版本的", known["tag"] == PIN["tag"],
     f"清單 {known['tag']}、固定 {PIN['tag']}：請跑 python3 test_sd_flags.py --refresh")
known = set(known["flags"])

catalog = json.load(open(os.path.join(HERE, "..", "console", "sd_catalog_default.json"), encoding="utf-8"))
root = os.path.join(os.environ["XCONSOLE_HOME"], "sd")
plan = {"offload": True, "max_vram": 12.5, "fa_off": True}
for e in catalog:
    m = {"kind": e["kind"], "parts": [{"role": p["role"], "folder": "a", "file": f"{i}.gguf"} for i, p in enumerate(e["parts"])]}
    prm = A.sd_check_defaults(dict(e.get("defaults") or {}), e["kind"])
    prm.update(prompt="x", negative="y", seed=1, width=2048, height=2048, init="/in.png", strength=0.7, count=2,
               loras=[{"name": "l", "weight": 0.8}])
    uses = [{**prm, "image": "init"}, {**prm, "image": "ref", "refs": ["/r2.png"]}]
    if e["kind"] == "video":
        uses += [{**prm, "end": "/end.png"}, {**prm, "image": "ref", "ref_videos": ["/v.avi"], "ref_audios": ["/a.wav"]}]
    bad = {x for x in A.sd_argv("/bin/sd-cli", m, root, uses[0], "/o.png", {"split": True}) if x.startswith("--")} - known
    for u in uses:
        bad |= {x for x in A.sd_argv("/bin/sd-cli", m, root, u, "/o.png", plan) if re.fullmatch(r"-{1,2}[A-Za-z][\w-]*", x)} - known
    case(f"{e['title']}：參數 sd-cli 都認得", not bad, sorted(bad))

print("全部通過" if OK else "有失敗")
sys.exit(0 if OK else 1)
