"""推理引擎的固定版本清單：取清單、照順序退版、兩個下載來源、Linux 編譯釘版本，以及隨附的 engines.json 本身。
Linux 官方預編譯版：哪些機器能用、裝起來的檔案位置、試算不過時改成在這台編譯（用假的引擎與假的官方儲存庫走完整流程）。

跑法：python3 test_engine_pins.py
"""
import copy
import hashlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ.setdefault("HOME", tempfile.mkdtemp())
sys.argv += ["--home", tempfile.mkdtemp()]
sys.path.insert(0, HERE)
import xconsole_agent as A  # noqa: E402

FAILS = []


def case(name, got, want=True):
    ok = got == want
    print(f"[{'通過' if ok else '失敗'}] {name}（得到 {got!r}，預期 {want!r}）")
    if not ok:
        FAILS.append(name)


# ---- 一台假站：/raw/... 給清單，/dl/... 給下載檔
FILES = {}
HITS = []


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        HITS.append(self.path)
        body = FILES.get(self.path)
        if body is None:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=srv.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{srv.server_address[1]}"

# ---- 隨附的清單本身
with open(os.path.join(HERE, "engines.json"), encoding="utf-8") as fh:
    SHIPPED = json.load(fh)
case("隨附的 engines.json 通過格式檢查", A.check_pins(copy.deepcopy(SHIPPED)) is not None)
for kind in A.ENGINES:
    case(f"  {kind}：每一種都有", sorted(v for v, _ in A.PREBUILT_ALL[kind] if v not in SHIPPED[kind]["variants"]), [])
    need_extra = [v for v, x in A.PREBUILT_ALL[kind] if x and not SHIPPED[kind]["variants"][v].get("extra")]
    case(f"  {kind}：要執行階段的都附了", need_extra, [])

# ---- 格式檢查擋得住的
bad = copy.deepcopy(SHIPPED)
bad["llama"]["tag"] = "b1; rm -rf /"
case("格式檢查：版本號不對整份不用", A.check_pins(bad), None)
bad = copy.deepcopy(SHIPPED)
bad["llama"]["variants"]["win-cpu-x64"]["main"]["name"] = "../../evil.zip"
case("格式檢查：檔名帶路徑整份不用", A.check_pins(bad), None)
bad = copy.deepcopy(SHIPPED)
bad["sd"]["variants"]["win-cpu-x64"]["main"]["sha256"] = "x" * 64
case("格式檢查：sha256 不對整份不用", A.check_pins(bad), None)
bad = copy.deepcopy(SHIPPED)
bad["sd"]["mirror"] = "v2026.12.5"
case("格式檢查：備份不是 engines- 開頭的發行版整份不用", A.check_pins(bad), None)
case("格式檢查：不是清單的東西", A.check_pins(["x"]), None)


def shipped_rules(d):
    """已出貨的代理怎麼看這份清單，照抄固定在這裡：它們看到不認得的最上層種類就整份不用，改 check_pins 時這一份不能跟著改。"""
    sha, mirror = r"[0-9a-f]{64}", r"engines-[\w.-]{1,80}"
    name = r"[A-Za-z0-9][\w.+-]{0,150}\.(?:zip|tar\.gz)"
    tags = {"llama": r"b(\d+)", "sd": r"master-(\d+)-[0-9a-f]+"}

    def sound(f):
        return re.fullmatch(name, f["name"]) and re.fullmatch(sha, f["sha256"]) and isinstance(f["size"], int) and f["size"] > 0
    try:
        for kind, p in d.items():
            if kind == "version":
                continue
            if kind == "comfyui":
                if not (re.fullmatch(r"engines-comfyui-[\w.-]{1,80}", p["release"]) and re.fullmatch(sha, p["manifest"]["sha256"])):
                    return False
            elif kind == "strata":
                if not (re.fullmatch(r"v(\d+)\.(\d+)\.(\d+)", p["tag"]) and re.fullmatch(mirror, p["mirror"])
                        and re.fullmatch(r"[0-9a-f]{40}", p["commit"]) and sound(p["source"])):
                    return False
            elif kind not in tags or not re.fullmatch(tags[kind], p["tag"]) or not re.fullmatch(mirror, p["mirror"]):
                return False
            elif not all(sound(f) for v in p["variants"].values() for f in (v["main"], v.get("extra")) if f):
                return False
        return True
    except (AttributeError, KeyError, TypeError):
        return False


case("已出貨的代理照樣收這份清單", shipped_rules(SHIPPED))
case("  新引擎放在最上層就會整份不用，所以收在 strata.more", shipped_rules({**SHIPPED, "mlx": SHIPPED["strata"]["more"]["mlx"]}), False)
bad = copy.deepcopy(SHIPPED)
bad["strata"]["more"]["mlx"]["wheels"]["mlx-lm"] = ["../evil", ["0"]]
bad["strata"]["more"]["magnitude"] = "x"
case("新引擎那兩份寫壞了，別的引擎照樣能用", A.check_pins(bad) is not None)
saved_pins = A.engine_pins
A.engine_pins = lambda: (bad, "online")
A._GATE_PINS.update(at=0.0, pins=None)
case("  那兩套改用隨附的版本", [A.gate_pin(k) for k in A.GATE_KINDS], [SHIPPED["strata"]["more"][k] for k in A.GATE_KINDS])
A.engine_pins = saved_pins
A._GATE_PINS.update(at=0.0, pins=None)

# ---- 取清單：線上 → 隨附 → 沒有
A.GH_RAW = BASE + "/raw"
online = copy.deepcopy(SHIPPED)
online["version"] = "2099.01.01"
FILES[f"/raw/{A.XC_REPO}/main/agent/engines.json"] = json.dumps(online).encode()
case("取清單：線上的優先", (A.engine_pins()[1], A.engine_pins()[0]["version"]), ("online", "2099.01.01"))
FILES[f"/raw/{A.XC_REPO}/main/agent/engines.json"] = b'{"llama": {"tag": "nope"}}'
case("取清單：線上的格式不對就用隨附的", A.engine_pins()[1], "bundled")
del FILES[f"/raw/{A.XC_REPO}/main/agent/engines.json"]
case("取清單：線上取不到就用隨附的", A.engine_pins()[1], "bundled")
real_pin_file = A.PIN_FILE
A.PIN_FILE = os.path.join(tempfile.mkdtemp(), "engines.json")
case("取清單：兩邊都沒有", A.engine_pins(), (None, None))
A.PIN_FILE = real_pin_file

# ---- 順序：Windows、NVIDIA 驅動 621
saved = (A.OS, A.gpu_override, A.has_nvidia, A.platform_machine, A.sh, A.probe_win_adapters, A.engine_pins, A._gh_json)
try:
    A.OS, A.gpu_override, A.has_nvidia, A.platform_machine = "windows", (lambda: None), (lambda: True), (lambda: "AMD64")
    A.sh = lambda argv, timeout=20: (0, "621.10\n", "")
    A.probe_win_adapters = lambda: True
    case("順序：新驅動 CUDA 13 → 12 → Vulkan → CPU", [v for v, _, _ in A.prebuilt_chain()],
         ["win-cuda-13.x-x64", "win-cuda-12.x-x64", "win-vulkan-x64", "win-cpu-x64"])
    A.sh = lambda argv, timeout=20: (0, "552.44\n", "")
    case("順序：舊驅動不給 CUDA 13", [v for v, _, _ in A.prebuilt_chain()], ["win-cuda-12.x-x64", "win-vulkan-x64", "win-cpu-x64"])
    case("順序：stable-diffusion CUDA 12 → Vulkan → CPU", [v for v, _, _ in A.prebuilt_chain("sd")],
         ["win-cuda12-x64", "win-vulkan-x64", "win-cpu-x64"])
    case("順序：每一種都在備齊的清單裡", [v for k in A.ENGINES for v, _, _ in A.prebuilt_chain(k) if v not in dict(A.PREBUILT_ALL[k])], [])
    A.sh = lambda argv, timeout=20: (0, "621.10\n", "")

    gh_calls = []

    def gh_none(path):
        gh_calls.append(path)
        return []
    A._gh_json = gh_none
    A.engine_pins = lambda: (copy.deepcopy(SHIPPED), "bundled")
    code, r = A.resolve_prebuilt()
    tag = SHIPPED["llama"]["tag"]
    case("清單有：用云碩驗證過的 CUDA 13，不問 GitHub API", (code, r["source"], r["asset"]["name"], gh_calls),
         (200, "pinned", SHIPPED["llama"]["variants"]["win-cuda-13.x-x64"]["main"]["name"], []))
    case("  資料夾用實際的 CUDA 版本命名", r["variant"].startswith("win-cuda-13.") and ".x-" not in r["variant"], True)
    case("  兩個來源：云碩的備份在前、官方在後", [u.split("/releases/")[0] for u in r["asset"]["urls"]],
         [f"https://github.com/{A.XC_REPO}", A.LLAMA_REPO])
    case("  備份網址指到 engines- 預先發行版", f"/releases/download/engines-llama-{tag}/" in r["asset"]["urls"][0], True)
    case("  執行階段檔一起", r["extra"]["name"], SHIPPED["llama"]["variants"]["win-cuda-13.x-x64"]["extra"]["name"])

    no13 = copy.deepcopy(SHIPPED)
    del no13["llama"]["variants"]["win-cuda-13.x-x64"]
    A.engine_pins = lambda: (no13, "online")
    dg = {"digest": "sha256:" + "a" * 64, "browser_download_url": "https://x", "size": 1}
    A._gh_json = lambda path: [{"tag_name": "b99999", "assets": [{"name": "llama-b99999-bin-win-cuda-13.9-x64.zip", **dg},
                                                                {"name": "cudart-llama-bin-win-cuda-13.9-x64.zip", **dg}]}]
    code, r = A.resolve_prebuilt()
    case("清單沒有這一種、官方最新版有：用官方的，不退到 CUDA 12", (r["source"], r["variant"]), ("latest", "win-cuda-13.9-x64"))
    A._gh_json = gh_none
    code, r = A.resolve_prebuilt()
    case("兩邊都沒有 CUDA 13：退到清單裡的 CUDA 12，講清楚", (r["source"], r["variant"].startswith("win-cuda-12."), "改裝" in r["why"]),
         ("pinned", True, True))

    A.engine_pins = lambda: (None, None)

    def gh_down(path):
        raise OSError("connection refused")
    A._gh_json = gh_down
    code, r = A.resolve_prebuilt()
    case("清單與 GitHub 都取不到：講連不到", (code, "連不到 GitHub" in r["error"]), (502, True))
    A._gh_json = gh_none
    code, r = A.resolve_prebuilt()
    case("哪裡都沒有：列出試過哪些、指向手動匯入", (code, "win-cpu-x64" in r["error"], "手動匯入" in r["error"]), (502, True, True))

    A.OS = "linux"
    case("Linux x64：不走預編譯", A.resolve_prebuilt()[0], 400)
finally:
    A.OS, A.gpu_override, A.has_nvidia, A.platform_machine, A.sh, A.probe_win_adapters, A.engine_pins, A._gh_json = saved

# ---- 下載：第一個來源壞了換第二個
data = os.urandom(300_000)
good = hashlib.sha256(data).hexdigest()
FILES["/dl/official/e.zip"] = data
FILES["/dl/badmirror/e.zip"] = b"tampered" + data[8:]
notes = []
d = tempfile.mkdtemp()


def asset(*srcs):
    urls = [f"{BASE}/dl/{s}/e.zip" for s in srcs]
    return {"name": "e.zip", "size": len(data), "digest": "sha256:" + good, "browser_download_url": urls[0], "urls": urls}


A.fetch_asset(asset("missing", "official"), os.path.join(d, "a.zip"), 0, 90, notes.append)
case("下載：備份不在（404）就改從官方下載", open(os.path.join(d, "a.zip"), "rb").read() == data, True)
case("  記錄裡寫了換來源", any("改從" in n for n in notes), True)
A.fetch_asset(asset("badmirror", "official"), os.path.join(d, "b.zip"), 0, 90, notes.append)
case("下載：備份內容對不上 sha256 就刪掉、改從官方下載", open(os.path.join(d, "b.zip"), "rb").read() == data, True)
try:
    A.fetch_asset(asset("badmirror"), os.path.join(d, "c.zip"), 0, 90, notes.append)
    case("下載：唯一的來源對不上就不裝", "沒擋", "擋下")
except RuntimeError as ex:
    case("下載：唯一的來源對不上就不裝", ("sha256" in str(ex), os.path.exists(os.path.join(d, "c.zip.part"))), (True, False))
try:
    A.fetch_asset(asset("missing", "missing2"), os.path.join(d, "e.zip"), 0, 90, notes.append)
    case("下載：全部來源都不在就失敗", "沒擋", "擋下")
except OSError:
    case("下載：全部來源都不在就失敗", True)
old = {k: v for k, v in asset("official").items() if k != "urls"}
A.fetch_asset(old, os.path.join(d, "f.zip"), 0, 90, notes.append)
case("下載：舊格式（只有 browser_download_url）照樣能用", open(os.path.join(d, "f.zip"), "rb").read() == data, True)

# ---- Linux 在這台編譯：用云碩驗證過的那一版
refs = {13067: ("b13067", "a" * 40), 13070: ("b13070", "b" * 40)}
case("編譯：驗證過的版本還在就用它", A.pick_build_ref(refs, {"tag": "b13067", "commit": "a" * 40}, r"b(\d+)"), ("b13067", "a" * 40))
case("編譯：commit 對不上（標籤被改過）就用官方最新版", A.pick_build_ref(refs, {"tag": "b13067", "commit": "c" * 40}, r"b(\d+)"),
     ("b13070", "b" * 40))
case("編譯：沒有清單就用官方最新版", A.pick_build_ref(refs, None, r"b(\d+)"), ("b13070", "b" * 40))

# ---- 官方不再出的變體（Intel Mac）：檢查不因為它變紅，換版時沿用最後那一份，裝的時候拿得到
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
import engines_pin as E  # noqa: E402


def release(tag, without=()):
    """假的官方正式版：每一種都有，扣掉 without 裡的。"""
    names = []
    for v, x in A.PREBUILT_ALL["llama"]:
        if v not in without:
            names.append(f"llama-{tag}-bin-{v.replace('.x-', '.5-')}{'.zip' if v.startswith('win-') else '.tar.gz'}")
            names += [x.replace(".x-", ".5-").replace("{tag}", tag)] if x else []
    return {"tag_name": tag, "assets": [{"name": n, "size": 1, "digest": "sha256:" + "a" * 64} for n in names]}


OLD = SHIPPED["llama"]
OLD_MAC = {**OLD["variants"]["macos-x64"], "tag": OLD["variants"]["macos-x64"].get("tag") or OLD["tag"]}
tag, got = E.full_set("llama", [release("b99999", {"macos-x64"})])
case("換版：官方新版少了 Intel Mac 仍算齊", (tag, "macos-x64" in got), ("b99999", False))
case("  少了還在出的平台照樣抓出來", E.full_set("llama", [release("b99999", {"macos-x64", "macos-arm64"})]), (None, ["macos-arm64"]))
case("  官方那一版有 Intel Mac 就用那一版的", "macos-x64" in E.full_set("llama", [release("b99998")])[1], True)
kept = E.keep_dropped("llama", got, OLD)
case("  Intel Mac 沿用舊清單那一份，記下它的版本", kept, {"macos-x64": OLD_MAC})
case("  再換一次版，記的還是原本的版本", E.keep_dropped("llama", got, {"tag": "b99999", "variants": kept}), kept)
try:
    E.keep_dropped("llama", got, {"tag": "b1", "variants": {}})
    case("  沒有舊的可以沿用就不換版", "沒擋", "擋下")
except SystemExit:
    case("  沒有舊的可以沿用就不換版", True)

bumped = copy.deepcopy(SHIPPED)
bumped["llama"].update(tag="b99999", mirror="engines-llama-b99999")
bumped["llama"]["variants"] = {**{v: {"main": E.entry(a), "extra": E.entry(x) if x else None} for v, (a, x) in got.items()}, **kept}
case("換版後的清單通過格式檢查", A.check_pins(copy.deepcopy(bumped)) is not None)
bad = copy.deepcopy(bumped)
bad["llama"]["variants"]["macos-x64"]["tag"] = "../../evil"
case("格式檢查：變體自己的版本號不對整份不用", A.check_pins(bad), None)
src = {f["name"]: f["tag"] for f in E.files(bumped["llama"])}
case("備份：Intel Mac 的檔從它自己那一版下載，其他從新版",
     (src[OLD_MAC["main"]["name"]], src["llama-b99999-bin-macos-arm64.tar.gz"]), (OLD_MAC["tag"], "b99999"))
saved = (A.OS, A.platform_machine, A.engine_pins)
try:
    A.OS, A.platform_machine, A.engine_pins = "darwin", (lambda: "x86_64"), (lambda: (bumped, "online"))
    code, r = A.resolve_prebuilt()
    name = OLD_MAC["main"]["name"]
    case("Intel Mac 安裝：拿得到，版本寫實際那一版", (code, r.get("source"), r.get("tag"), r.get("variant")), (200, "pinned", OLD_MAC["tag"], "macos-x64"))
    case("  備份在新版那一包、官方原檔在舊版", r["asset"]["urls"],
         [f"https://github.com/{A.XC_REPO}/releases/download/engines-llama-b99999/{name}",
          f"{A.LLAMA_REPO}/releases/download/{OLD_MAC['tag']}/{name}"])
finally:
    A.OS, A.platform_machine, A.engine_pins = saved

# ---- Linux：只有實測過的顯示卡架構用官方預編譯版
saved = (A.OS, A.gpu_override, A.platform_machine, A.sh, A.engine_pins, A._gh_json, platform.libc_ver)
GB10 = "12.1, 580.173.02"


def linux_box(smi, arch="aarch64", override=None, glibc="2.39", rc=0):
    A.OS, A.platform_machine, A.gpu_override = "linux", (lambda: arch), (lambda: override)
    A.sh = lambda argv, timeout=20: (rc, smi, "")
    platform.libc_ver = lambda *a, **k: ("glibc", glibc)
    return A.prebuilt_chain()


try:
    A.engine_pins = lambda: (copy.deepcopy(SHIPPED), "bundled")
    A._gh_json = lambda path: []
    LV = "ubuntu-cuda-13.x-arm64"
    case("Linux：DGX Spark（sm_121）用官方版", [v for v, _, _ in linux_box(GB10)], [LV])
    code, r = A.resolve_prebuilt()
    case("  用清單固定的那一版，執行階段檔一起", (code, r["source"], r["tag"], r["asset"]["name"], r["extra"]["name"]),
         (200, "pinned", SHIPPED["llama"]["tag"], SHIPPED["llama"]["variants"][LV]["main"]["name"], SHIPPED["llama"]["variants"][LV]["extra"]["name"]))
    case("  資料夾名稱讀得出 CUDA 版本", (A.engine_cuda_version(f"/x/llama.cpp-b1-{r['variant']}/llama-server") or (0,))[0], 13)
    case("  畫圖引擎照舊在這台編譯", A.prebuilt_chain("sd"), None)
    case("Jetson AGX Thor（sm_110）：在這台編譯", linux_box("11.0, 595.78"), None)
    case("沒實測過的 sm_120：在這台編譯", linux_box("12.0, 595.84"), None)
    for name, smi, want in (("RTX 5090、驅動580以上用CUDA 13", "12.0, 595.84", "13"), ("RTX 6000 Ada也是", "8.9, 580.95.05", "13"),
                            ("驅動還沒到580用CUDA 12", "8.9, 550.54.15", "12"), ("Tesla P100（sm_60）CUDA 13不支援，用CUDA 12", "6.0, 580.95.05", "12"),
                            ("新舊兩張卡混插，照舊的那張挑", "8.9, 580.95.05\n6.1, 580.95.05", "12")):
        case(f"一般PC（x64）：{name}", [v for v, _, _ in linux_box(smi, arch="x86_64") or []], [f"ubuntu-cuda-{want}.x-x64"])
        code, r = A.resolve_prebuilt()
        case("  清單裡有這一種", (code, r.get("source"), r["extra"]["name"].startswith("cudart-llama-")), (200, "pinned", True))
    case("一般PC：新卡配太舊的驅動，在這台編譯", linux_box("12.0, 570.10", arch="x86_64"), None)
    case("一般PC：驅動比525舊，在這台編譯", linux_box("7.5, 470.199.02", arch="x86_64"), None)
    case("一般PC：Ubuntu 22.04的glibc比官方版要的舊，在這台編譯", linux_box("8.9, 580.95.05", arch="x86_64", glibc="2.35"), None)
    case("兩張卡有一張沒實測過：在這台編譯", linux_box(GB10 + "\n9.0, 580.173.02"), None)
    case("驅動太舊：在這台編譯", linux_box("12.1, 575.57.08"), None)
    case("系統的 glibc 太舊：在這台編譯", linux_box(GB10, glibc="2.35"), None)
    case("nvidia-smi 沒有回應：在這台編譯", linux_box("", rc=1), None)
    case("設定只用 CPU：在這台編譯", linux_box(GB10, override="cpu"), None)
    case("設定指定 AMD：在這台編譯", linux_box(GB10, override={"vendor": "amd", "name": "x"}), None)
    tag, a, x = A.pick_release([release("b99999")], LV, dict(A.PREBUILT_ALL["llama"])[LV])
    case("官方新版：認得檔名帶版本號的執行階段檔", (tag, x["name"]), ("b99999", "cudart-llama-b99999-bin-ubuntu-cuda-13.5-arm64.tar.gz"))
finally:
    A.OS, A.gpu_override, A.platform_machine, A.sh, A.engine_pins, A._gh_json, platform.libc_ver = saved

# ---- Windows on ARM：x64版的Python是模擬執行的，也要認得出這台是ARM64
import ctypes  # noqa: E402


class Kernel:
    """假的kernel32：IsWow64Process2把實際的處理器架構寫進第三個參數。"""
    def __init__(self, native):
        self.native = native

    class GetCurrentProcess:
        restype = None

        def __new__(cls):
            return 1

    def IsWow64Process2(self, _proc, _me, native):  # noqa: N802
        native._obj.value = self.native
        return 1


saved = (A.OS, list(A._NATIVE_ARCH), platform.machine, getattr(ctypes, "windll", None), A.gpu_override, A.has_nvidia, A.probe_win_adapters)
try:
    for native, want in ((0xAA64, "arm64"), (0x8664, "x64")):
        A._NATIVE_ARCH.clear()
        platform.machine = lambda: "AMD64"
        ctypes.windll = type("W", (), {"kernel32": Kernel(native)})()
        A.OS, A.gpu_override, A.has_nvidia, A.probe_win_adapters = "windows", (lambda: "cpu"), (lambda: False), (lambda: [])
        case(f"Windows：Python說自己是x64，實際是{want}，裝{want}版引擎", A.prebuilt_chain()[0][0], f"win-cpu-{want}")
finally:
    A.OS, arch, platform.machine, windll, A.gpu_override, A.has_nvidia, A.probe_win_adapters = saved
    A._NATIVE_ARCH[:] = arch
    if windll is None:
        del ctypes.windll
    else:
        ctypes.windll = windll

# ---- Linux：從按下安裝到裝好。引擎是假的（shell 腳本），官方儲存庫是本機的 git，編譯工具也是假的
BENCH_OK = """#!/bin/sh
[ -f "$(dirname "$0")/libcudart.so.13" ] || { echo "error: libcudart.so.13 missing" >&2; exit 127; }
echo '[{"gpu_info": "NVIDIA GB10", "avg_ts": 9.5}, {"gpu_info": "NVIDIA GB10", "avg_ts": 3.5}]'
"""
BENCH_PTX = """#!/bin/sh
echo "CUDA error: the provided PTX was compiled with an unsupported toolchain." >&2
exit 134
"""
BENCH_CPU = """#!/bin/sh
echo '[{"backends": "CUDA", "gpu_info": "", "avg_ts": 9.5}, {"backends": "CUDA", "gpu_info": "", "avg_ts": 3.5}]'
"""
SERVER = "#!/bin/sh\n[ \"$1\" = --list-devices ] && echo '  CUDA0: NVIDIA GB10 (1 MiB, 1 MiB free)' || echo 'version: 13067'\n"


def tarball(top, entries):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, text in entries.items():
            ti = tarfile.TarInfo(f"{top}/{name}")
            ti.size, ti.mode = len(text.encode()), 0o755
            tf.addfile(ti, io.BytesIO(text.encode()))
    return buf.getvalue()


def served(name, body):
    FILES["/dl/linux/" + name] = body
    url = f"{BASE}/dl/linux/{name}"
    return {"name": name, "size": len(body), "digest": "sha256:" + hashlib.sha256(body).hexdigest(), "browser_download_url": url, "urls": [url]}


def install(bench, broken=False):
    """走一次 start_build，回 (一開始的回應, 最後的工作狀態, 記錄)。"""
    v = "ubuntu-cuda-13.5-arm64"
    main = served(f"llama-b13067-bin-{v}.tar.gz", tarball("llama-b13067", {"llama-server": SERVER, "llama-bench": bench}))
    rt = served(f"cudart-llama-b13067-bin-{v}.tar.gz", tarball(f"cudart-llama-b13067-bin-{v}", {"libcudart.so.13": "x"}))
    if broken:
        main["digest"] = "sha256:" + "0" * 64
    A.resolve_prebuilt = lambda kind="llama", min_build=None: (200, {"tag": "b13067", "variant": v, "asset": main, "extra": rt, "why": "測試", "source": "pinned"})
    for p in A.llama_globs():
        shutil.rmtree(os.path.join(A.HOME, os.path.relpath(p, A.HOME).split(os.sep)[0]))
    code, _ = A.start_build("llama")
    for _ in range(300):
        if not A._BUILD.get("thread_alive"):
            break
        time.sleep(0.1)
    st = A.load_json(A.ENGINES["llama"]["file"], {})
    with open(st["log"], encoding="utf-8") as fh:
        return code, st, fh.read()


if A.OS == "windows":
    print("Windows：Linux 安裝流程的實測略過（假引擎是 shell 腳本）")
else:
    tools = tempfile.mkdtemp()
    with open(os.path.join(tools, "cmake"), "w", encoding="utf-8") as fh:
        fh.write("#!/bin/sh\n[ \"$1\" = --build ] || { echo \"$@\" > \"$(dirname \"$0\")/configured\"; exit 0; }\nmkdir -p \"$2/bin\"\n"
                 "printf '#!/bin/sh\\necho version: 1\\n' > \"$2/bin/llama-server\"\nchmod 700 \"$2/bin/llama-server\"\n")
    os.chmod(os.path.join(tools, "cmake"), 0o700)
    repo = os.path.join(tempfile.mkdtemp(), "llama.cpp")
    for argv in (["init", "-q", repo], ["-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "--allow-empty", "-m", "x"],
                 ["-C", repo, "tag", "b13067"]):
        subprocess.run(["git", *argv], check=True, capture_output=True)
    saved = (A.OS, A.linux_prebuilt_chain, A.resolve_prebuilt, A.engine_pins, A.ENGINES["llama"]["repo"], A.ram_pool, A.own_scope,
             A.engine_pack_make, A.has_nvidia, os.environ["PATH"])
    try:
        A.OS = "linux"
        A.linux_prebuilt_chain = lambda kind: [(LV, None, "測試")] if kind == "llama" else None
        A.engine_pins = lambda: (None, None)
        A.ENGINES["llama"]["repo"] = "file://" + repo
        A.ram_pool = lambda: {"free_gib": 100.0, "total_gib": 120.0}
        A.own_scope = lambda argv: argv
        A.engine_pack_make = lambda exe, tag: None
        A.has_nvidia = lambda: False        # 測試機有 nvcc 時，它的資料夾會排到 PATH 最前面，真的 cmake 就蓋過假的
        os.environ["PATH"] = tools + os.pathsep + os.environ["PATH"]
        pre = A.build_prereqs()
        case("安裝畫面：說是下載官方版，不行會改成在這台編譯", (pre["mode"], pre["missing"], "在這台編譯" in "".join(pre["notes"])), ("prebuilt", [], True))
        case("  確定要編譯時給的是編譯設定", "mode" in A.build_prereqs(compiling=True), False)
        case("群組：有官方版可用的機器不必等別台編", A.engine_info()["official"], True)

        code, st, log = install(BENCH_OK)
        folder = os.path.dirname(st.get("exe") or "")
        case("安裝：試算通過就用官方版", (code, st["state"], st.get("mode"), os.path.basename(folder)),
             (200, "done", "prebuilt", "llama.cpp-b13067-ubuntu-cuda-13.5-arm64"))
        case("  CUDA 執行階段放在執行檔旁邊", os.path.exists(os.path.join(folder, "libcudart.so.13")))
        case("  試算用的迷你模型與下載檔都清掉", (os.path.exists(st["dest"] + ".part"), os.listdir(os.path.join(A.ENGINE_DIR, "dl"))), (False, []))

        for name, kw, word in (("試算失敗（驅動不收官方版的 PTX）", {"bench": BENCH_PTX}, "unsupported toolchain"),
                               ("試算沒用到顯示卡", {"bench": BENCH_CPU}, "沒有用到顯示卡"),
                               ("下載的內容對不上 sha256", {"bench": BENCH_OK, "broken": True}, "sha256")):
            code, st, log = install(**kw)
            case(f"{name}：自動改成在這台編譯", (code, st["state"], st.get("mode"), os.path.relpath(os.path.realpath(st.get("exe") or A.HOME), os.path.realpath(A.HOME))),
                 (200, "done", None, "llama.cpp-b13067/build/bin/llama-server"))
            with open(os.path.join(tools, "configured"), encoding="utf-8") as fh:
                case("  編譯時告訴 llama.cpp 它是哪一版（網頁介面檔才抓得到相符的）", "-DLLAMA_BUILD_NUMBER=13067" in fh.read().split())
            case("  狀態與記錄都寫出原因", (word in st.get("fallback", ""), word in log), (True, True))
            case("  不留官方版的檔", (os.path.exists(os.path.join(A.HOME, "llama.cpp-b13067-ubuntu-cuda-13.5-arm64.part")),
                                os.listdir(os.path.join(A.ENGINE_DIR, "dl")), len(A.llama_globs())), (False, [], 1))

        A.ENGINES["llama"]["repo"] = "file:///nonexistent"
        code, st, log = install(BENCH_PTX)
        case("試算失敗又連不到原始碼：記成失敗，兩個原因都講", (st["state"], "unsupported toolchain" in st["error"], "連不到 GitHub" in st["error"],
                                              A._BUILD.get("thread_alive")), ("failed", True, True, False))
        A.ENGINES["llama"]["repo"] = "file://" + repo
        A.resolve_prebuilt = lambda kind="llama", min_build=None: (502, {"error": "拿不到"})
        case("官方版拿不到：直接在這台編譯", (A.start_build("llama")[0], "mode" in A.load_json(A.ENGINES["llama"]["file"], {})), (200, False))
        for _ in range(300):
            if not A._BUILD.get("thread_alive"):
                break
            time.sleep(0.1)
    finally:
        (A.OS, A.linux_prebuilt_chain, A.resolve_prebuilt, A.engine_pins, A.ENGINES["llama"]["repo"], A.ram_pool, A.own_scope,
         A.engine_pack_make, A.has_nvidia, os.environ["PATH"]) = saved

srv.shutdown()
print("\n全部通過" if not FAILS else f"\n失敗 {len(FAILS)} 項：{FAILS}")
sys.exit(1 if FAILS else 0)
