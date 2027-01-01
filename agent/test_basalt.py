"""Basalt 引擎：支援判斷、記憶體試算、設定轉換、從 cuBLAS 壓縮檔只取兩個函式庫，
以及用假的 Basalt（test/fixtures/basalt_fake）走一遍「安裝 → 放進新欄位 → 問一句 → 換上下文 → 起不來自動還原 → 換引擎 → 移除」。
不用 systemd（代理自己看管服務的那條路），三個作業系統都能跑。

跑法：python3 test_basalt.py
"""
import io
import json
import os
import socket
import sys
import tarfile
import tempfile
import time
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
FAKE = os.path.join(os.path.dirname(HERE), "test", "fixtures", "basalt_fake")
os.environ["XCONSOLE_SUPERVISOR"] = "1"
os.environ.setdefault("HOME", tempfile.mkdtemp())
sys.argv += ["--home", tempfile.mkdtemp()]
sys.path.insert(0, HERE)
import xconsole_agent as A  # noqa: E402

# 同一台CI機器上幾個工作同時跑這支測試：各用自己的一段埠
with socket.socket() as _s:
    _s.bind(("127.0.0.1", 0))            # Windows會保留好幾段埠，自己挑的可能整段都不能用
    _base = min(_s.getsockname()[1], 65500)
A.MODEL_PORTS = (_base, _base + 10)
FAILS = []
GB = 1 << 30


def case(name, got, want=True):
    ok = got == want
    print(f"[{'通過' if ok else '失敗'}] {name}（得到 {got!r}，預期 {want!r}）")
    if not ok:
        FAILS.append(name)


# ---- 這台能不能用
def card(cap, name="RTX", driver="620.70.06", vram=32.0, cid="0"):
    return {"id": cid, "name": name, "cap": cap, "driver": tuple(int(x) for x in driver.split(".")), "driver_text": driver, "vram_gib": vram}


def sup(cards, plat="linux-x86_64", libc=(2, 39)):
    return A.basalt_support(cards, plat, libc)


case("RTX 50 系列可以", (sup([card((12, 0))])["ok"], sup([card((12, 0))])["variant"]), (True, "basalt"))
case("DGX Spark 可以", sup([card((12, 1))], "linux-aarch64")["ok"])
case("RTX Spark 筆電可以", sup([card((12, 1))], "windows-aarch64")["ok"])
case("RTX Spark 筆電驅動要 616 以上", "616" in sup([card((12, 1), driver="610.10")], "windows-aarch64")["reason"])
case("RTX 40 系列在 Linux 用社群版、標實驗性", (sup([card((8, 9))])["variant"], sup([card((8, 9))])["experimental"]), ("ada", True))
win40 = sup([card((8, 9))], "windows-x86_64")
case("RTX 40 系列在 Windows 講原因，也給能走的路", (win40["ok"], "Windows" in win40["reason"], "llama.cpp" in win40["alternative"]), (False, True, True))
case("同時有 RTX 50 與 40 時用 50 那張", [g["id"] for g in sup([card((8, 9), cid="0"), card((12, 0), cid="1")])["gpus"]], ["1"])
case("沒有 NVIDIA 時講清楚", "沒有偵測到" in sup([])["reason"])
case("RTX 30 系列不支援", sup([card((8, 6), "RTX 3090")])["ok"], False)
case("驅動太舊說要更新到哪一版", "580.95.5" in sup([card((12, 0), driver="575.10")])["reason"])
case("615 的問題版本擋下", "615.71.09" in sup([card((12, 0), driver="615.60.01")])["reason"])
case("615.71.09 可以", sup([card((12, 0), driver="615.71.09")])["ok"])
case("系統函式庫太舊講 Ubuntu 版本", "24.04" in sup([card((12, 0))], libc=(2, 35))["reason"])

# ---- 固定版本
for v, b in A.BASALT_BUILDS.items():
    case(f"{v} 的每個檔都有大小與完整的 sha256", all(s > 0 and len(h) == 64 for _, s, h in b["assets"].values()))
case("每個能裝的系統都有 cuBLAS", set(A.BASALT_BUILDS["basalt"]["assets"]), set(A.BASALT_CUBLAS))
case("每個模型都屬於認得的家族", {r[0] for r in A.BASALT_MODELS} - set(A.BASALT_FAMILIES), set())
case("檔名不重複", len({r[2] for r in A.BASALT_MODELS}), len(A.BASALT_MODELS))
case("社群版的清單都在模型表裡", A.BASALT_ADA_FILES <= {r[2] for r in A.BASALT_MODELS})
case("清單先列非中國來源的", A.basalt_info(A.BASALT_MODELS[0][2])["cn_origin"], False)
cn = {r[0] for r in A.BASALT_MODELS if A.basalt_info(r[2])["cn_origin"]}
case("中國來源都標出來", cn, {"qwen38-27b", "qwen36-35b", "qwen4-35b", "qwen38-fn", "hy4", "hy41", "ernie55", "deepseek41"})

# ---- 記憶體試算
g12, g31, g26 = (A.basalt_info(f"Gemma-4-{x}.basalt") for x in ("12B-it-F8", "31B-it-NVFP4-F8", "26B-A4B-it-NVFP4-F8"))
case("12B 在 16 GB 卡放得下 32K", A.basalt_layout(g12, "fp8", 32768, 1, False, 15.5, False)["ok"])
big = A.basalt_layout(g31, "fp8", 262144, 1, False, 31.0, False)
case("31B 在 32 GB 卡放不下最長上下文，會說能到多少", (big["ok"], 100000 < big["max_ctx"] < 262144), (False, True))
case("31B 在 16 GB 卡怎麼縮都放不下", A.basalt_layout(g31, "fp8", 8192, 1, False, 15.5, False)["max_ctx"], 0)
sp = A.basalt_layout(g26, "fp8", 32768, 1, False, 11.5, False)
case("MoE 放不下的專家改放系統記憶體", (sp["ok"], sp["spill"] > 5, sp["ram"] > sp["spill"]), (True, True, True))
case("統一記憶體不分兩邊", A.basalt_layout(g31, "fp8", 131072, 1, False, 110, True)["spill"], 0.0)
case("沒看過的檔也列得出來，用保守的預設", (A.basalt_info("mine.basalt", size=GB)["name"], A.basalt_info("mine.basalt", size=GB)["experts_in_ram"]), ("mine", False))

# ---- 從壓縮檔只取兩個函式庫
tmp = tempfile.mkdtemp()
arc = os.path.join(tmp, "a.tar.xz")
with tarfile.open(arc, "w:xz") as t:
    for n in ("x/lib/libcublas.so.13.11.0.59", "x/lib/libcublasLt.so.13.11.0.59", "x/lib/libcublas_static.a", "x/lib/libnvblas.so.13.11.0.59"):
        ti = tarfile.TarInfo(n)
        ti.size = 3
        t.addfile(ti, io.BytesIO(b"abc"))
    ln = tarfile.TarInfo("x/lib/libcublas.so.13")
    ln.type, ln.linkname = tarfile.SYMTYPE, "/etc/passwd"
    t.addfile(ln)
A._basalt_cublas(arc, os.path.join(tmp, "o1"))
case("Linux 只取執行要用的兩個，用載入器認得的名稱", sorted(os.listdir(os.path.join(tmp, "o1"))), ["libcublas.so.13", "libcublasLt.so.13"])
case("  壓縮檔裡的連結不跟", os.path.islink(os.path.join(tmp, "o1", "libcublas.so.13")), False)
arc = os.path.join(tmp, "a.zip")
with zipfile.ZipFile(arc, "w") as z:
    for n in ("x/bin/x64/cublas64_13.dll", "x/bin/x64/cublasLt64_13.dll", "x/lib/x64/cublas.lib"):
        z.writestr(n, "abc")
A._basalt_cublas(arc, os.path.join(tmp, "o2"))
case("Windows 只取兩個 DLL", sorted(os.listdir(os.path.join(tmp, "o2"))), ["cublas64_13.dll", "cublasLt64_13.dll"])
with zipfile.ZipFile(arc, "w") as z:
    z.writestr("x/readme", "abc")
try:
    A._basalt_cublas(arc, os.path.join(tmp, "o3"))
    case("來源結構變了要講", False)
except RuntimeError as ex:
    case("來源結構變了要講", "找不到" in str(ex))

# ---- 轉成 Basalt 的設定
raw = {"model": "/m/Qwen4-35B-A3B-NVFP4.basalt", "alias": "q", "gpus": ["1"], "kv": "int8", "ctx": 65536, "parallel": 2, "vision": True,
       "reasoning": "off", "host": "0.0.0.0", "port": 8123, "api_key_file": "/k"}
nat = A.basalt_native(raw)
e = nat["models"][0]
case("設定格式是第 2 版", nat["version"], 2)
case("卡號、精度、上下文、同時處理數都帶過去", (e["gpu"], e["kv"], e["max-context"], e["max-running"], e["vision"]), (1, "int8", 65536, 2, 1))
case("關掉思考", e["reasoning-effort"], "none")
case("金鑰不寫進設定檔", "/k" in json.dumps(nat), False)
case("放不下的專家留在系統記憶體", nat["engine"], {"resident-experts": True})
case("只給這台用時不多開放主機名稱", "allowed-host" in A.basalt_native({**raw, "host": "127.0.0.1"})["server"], False)

# ---- 完整流程
os.environ["XCONSOLE_BASALT_SRC"] = FAKE
A.basalt_cmd = lambda folder: [sys.executable, os.path.join(folder, "bin", "basalt.py")]
A.basalt_support = lambda *a: {"ok": True, "variant": "basalt", "gpus": [{"id": "0", "name": "RTX 5090", "vram_gib": 32.0}], "reason": "",
                               "alternative": "", "experimental": False}
A.disk_free = lambda p: (10000.0, 20000.0)
VRAM = [{"id": "0", "name": "RTX 5090", "temp": 40, "power": 50, "use": 0, "vram_total": 32 * GB, "vram_used": 0}]
A.probe_nvidia = lambda: [dict(g) for g in VRAM]
A.probe_gpus = lambda: [dict(g, vendor="nvidia") for g in VRAM]
A.hardware = lambda *a, **k: {"gpu": {"vram_total": 32 * GB, "vram_used": VRAM[0]["vram_used"], "gpus": [dict(g) for g in VRAM]}}
A.ram_pool = lambda: {"total_gib": 64.0, "used_gib": 8.0, "free_gib": 56.0}
reg = A.registry()
reg["machine"]["memory_model"] = "discrete"
reg["slots"] = [{"id": "s1", "role": "主模型"}]
A.save_json(A.REGISTRY, reg)


def wait_install(limit=120):
    end = time.time() + limit
    while time.time() < end:
        s = A.basalt_status()[1]["install"]
        if s.get("state") != "running":
            return s
        time.sleep(0.5)
    return s


def slot():
    return next((s for s in A.registry()["slots"] if s["id"] == "s1"), {})


case("還沒安裝就換模型會說先安裝", "安裝" in A.set_basalt_model("s1", "x.basalt")[1]["error"])
os.environ["XC_FAKE_FAIL"] = "doctor"
A.start_basalt_install()
st = wait_install()
case("引擎自己的檢查沒過就不算裝好，原因留著", (st["state"], "cuBLAS 13 was not found" in st["error"], A.basalt_installed()), ("failed", True, None))
del os.environ["XC_FAKE_FAIL"]
case("開始安裝", A.start_basalt_install()[0], 200)
st = wait_install()
case("裝好", (st["state"], (A.basalt_installed() or {}).get("tag")), ("done", A.BASALT_BUILDS["basalt"]["tag"]))
info = A.basalt_status()[1]
case("狀態列得出可下載的模型與試算", (len(info["models"]) == len(A.BASALT_MODELS), bool(info["models"][0]["plans"]["fp8"]), info["update"]), (True, True, False))

mdir = os.path.join(A.basalt_root(), "models")
NAME, NAME2 = "Gemma-4-26B-A4B-it-NVFP4-F8.basalt", "Gemma-4-12B-it-F8.basalt"
for f in (NAME, NAME2):
    with open(os.path.join(mdir, f), "wb") as fh:
        fh.truncate(4096)
case("清單外的檔名不給下載", A.start_basalt_download("../x.basalt")[0], 400)
case("下載過的不重抓", A.start_basalt_download(NAME)[0], 400)
lib = A.library()["basalt"]
case("模型庫列得出已下載的", sorted(m["id"] for m in lib), sorted([NAME, NAME2]))

code, out = A.set_basalt_model("s1", NAME, 32768)
case("放進空欄位並啟動", (code, out.get("model"), out.get("engine")), (200, "Gemma 4 26B A4B", "basalt"))
if code != 200:
    print(out)
s = slot()
case("欄位記成 Basalt", (s.get("kind"), s.get("unit"), A.unit_state(s.get("unit") or "x")), ("basalt", "xc-s1-basalt.service", "active"))
cfg = A.load_json(s["config"], {})
case("對區網開放時自動配金鑰，只回一次", (out["api_key"].startswith("xc-"), A.llama_key(cfg) == out["api_key"], out["api_key"] in json.dumps(cfg)), (True, True, False))
url = f"http://127.0.0.1:{cfg['port']}/v1/chat/completions"
case("沒帶金鑰打不進去", A._http_json(url, body={}, timeout=10)[0], 401)
A.counters()
case("帶金鑰問得到", A._http_json(url, body={}, key=A.llama_key(cfg), timeout=10)[0], 200)
time.sleep(0.5)
case("用量計數算到這一個請求", (A.counters()["slots"].get("s1") or {}).get("generated"), 8)
case("速度從記錄讀出來", (A.harvest_measurements(s, A.registry()) or {}).get("decode_max"), 88.5)
case("API 頁講三種格式、能呼叫工具", (A.api_info("s1", True)[1]["dialects"], A.api_info("s1", True)[1]["tools"]), (["openai", "anthropic", "responses"], True))
case("加密入口也開 Anthropic 那一條", A.relay_target("s1", "messages", "POST")[2], None)
case("使用中的模型不能刪", A.delete_basalt_model(NAME)[0], 409)

key = A.llama_key(cfg)
code, out = A.api_settings("s1", {"max_context": 65536, "model_name": "my-gemma"})
cfg = A.load_json(slot()["config"], {})
case("API 頁改上下文與名稱", (code, cfg["ctx"], cfg["alias"], A.llama_key(cfg) == key), (200, 65536, "my-gemma", True))
case("開放給區網時不能拿掉金鑰", A.api_settings("s1", {"key": "none"})[0], 400)

before = json.dumps(slot(), sort_keys=True)
code, out = A.set_basalt_model("s1", NAME, 77824)
case("起不來就換回原本的設定，說出引擎給的原因", (code, out.get("reverted"), out.get("restored_ok"), "does not fit" in out.get("error", "")), (500, True, True, True))
case("  欄位與服務都跟原本一樣", (json.dumps(slot(), sort_keys=True) == before, A.unit_state("xc-s1-basalt.service")), (True, "active"))

VRAM[0]["vram_used"] = 30 * GB
A.sysctl("xc-s1-basalt.service", "stop")
code, out = A.set_basalt_model("s1", NAME2, 32768)
case("顯示記憶體被別人占滿時擋下來並說要做什麼", (code, "停掉其他" in out["error"]), (409, True))
VRAM[0]["vram_used"] = 0
code, out = A.set_basalt_model("s1", NAME2, 32768)
case("同一格換另一顆", (code, out.get("model"), out.get("vision")), (200, "Gemma 4 12B", False))
case("名稱與金鑰沿用", (out["api_model_name"], "api_key" in out), ("my-gemma", False))

snap = A._slot_snapshot(slot())
A.sysctl("xc-s1-basalt.service", "stop")
case("多欄套用失敗時換得回 Basalt", (A._slot_restore("s1", snap), A.unit_state("xc-s1-basalt.service")), (True, "active"))

cfg_path = slot()["config"]
A.sysctl("xc-s1-basalt.service", "stop")
case("移除欄位", A.delete_slot("s1")[0], 200)
case("  設定與金鑰檔一起刪掉", [f for f in os.listdir(A.ENGINE_DIR) if f.startswith("s1")], [])
case("沒人用就能刪模型", A.delete_basalt_model(NAME)[0], 200)

print(f"\n{'全部通過' if not FAILS else '失敗：' + '、'.join(FAILS)}")
A.SUP.stop_all()
sys.exit(1 if FAILS else 0)
