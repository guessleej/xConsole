"""推理引擎的固定版本清單：取清單、照順序退版、兩個下載來源、Linux 編譯釘版本，以及隨附的 engines.json 本身。

跑法：python3 test_engine_pins.py
"""
import copy
import hashlib
import json
import os
import sys
import tempfile
import threading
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
    case("Linux：不走預編譯", A.resolve_prebuilt()[0], 400)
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
            names += [x.replace(".x-", ".5-")] if x else []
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

srv.shutdown()
print("\n全部通過" if not FAILS else f"\n失敗 {len(FAILS)} 項：{FAILS}")
sys.exit(1 if FAILS else 0)
