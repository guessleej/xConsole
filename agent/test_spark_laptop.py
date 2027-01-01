#!/usr/bin/env python3
"""RTX Spark 筆電（Windows on ARM＋NVIDIA，CPU 與 GPU 共用記憶體）：假的 nvidia-smi 餵兩種可能的回報，
顯存總量寫 [N/A]，或寫一個數字。兩種都不准把同一塊記憶體算兩次。64 GB 與 128 GB 各驗一次。
另驗引擎、內建 ComfyUI、對口型與更新檔名；一般 NVIDIA 顯示卡的行為不變。沒有實機數字，跑過真的筆電後要補上實測值。
跑法：python3 agent/test_spark_laptop.py（只用標準函式庫＋代理本身）
"""
import hashlib
import os
import re
import subprocess
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["XCONSOLE_HOME"] = tempfile.mkdtemp(prefix="xc-spark-")
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "console"))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "install"))
import app_updater  # noqa: E402
import updater  # noqa: E402
import xconsole_agent as A  # noqa: E402

OK = True


def case(name, got, want=True):
    global OK
    good = got == want
    OK &= good
    print(f"[{'通過' if good else '失敗'}] {name}" + ("" if good else f"（得到 {got!r}，應為 {want!r}）"))


SMI = {}


def fake_sh(cmd, timeout=None, **_):
    q = next((x.split("=", 1)[1] for x in cmd if x.startswith("--query-gpu=")), None) if cmd[0] == "nvidia-smi" else None
    if not q or not SMI:
        return 1, "", ""
    return 0, ", ".join(SMI.get(k, "[N/A]") for k in q.split(",")) + "\n", ""


def machine(ram_gib, vram_mib, name="NVIDIA RTX Spark", arch="arm64", driver="596.10", cc="12.1", used="0"):
    SMI.clear()
    SMI.update({"index": "0", "name": name, "memory.total": vram_mib, "memory.used": used, "compute_cap": cc, "driver_version": driver})
    A.platform_machine = lambda: arch
    A.ram_pool = lambda: {"total_gib": ram_gib, "used_gib": 10.0, "free_gib": round(ram_gib - 10, 1)}
    A._chip_probe.cache_clear()


def pools():
    gpus = A.probe_gpus()
    reg = {"machine": {"memory_model": A.suggest_memory_model(gpus)[0]}, "slots": []}
    return A.pools(reg, {"gpu": {"gpus": gpus, "vram_total": sum(g["vram_total"] for g in gpus),
                                 "vram_used": sum(g["vram_used"] for g in gpus)}})


A.OS = "windows"
A.sh = fake_sh
A.swap_pool = lambda: {"total_gib": 0.0, "used_gib": 0.0}
A.cpu_name = lambda: "NVIDIA N1X"
sys.modules.setdefault("winreg", types.SimpleNamespace(HKEY_LOCAL_MACHINE=0, OpenKey=lambda *_: (_ for _ in ()).throw(OSError())))

for ram, vram in ((63.5, "56000"), (127.5, "112301")):
    for total in ("[N/A]", vram):
        machine(ram, total)
        p = pools()
        say = f"{ram:.0f} GB、nvidia-smi 回報顯存 {total}"
        case(f"{say}：當成共用的一塊", p["memory_model"], "unified_single")
        case("  可用記憶體只算系統那一塊，沒有另外一塊顯存", (p["unified"]["total_gib"], "vram" in p), (ram, False))
        case("  有回報就當 GPU 的上限，沒回報就不設", p["unified"].get("gpu_limit_gib"),
             None if total == "[N/A]" else round(int(vram) / 1024, 1))

machine(127.5, "112301")
case("估速度用的記憶體頻寬：照 NVIDIA 公布的 300 GB/s", A.chip()["bandwidth_gbs"], 300)
case("文字模型的引擎：先裝官方 CUDA 13 的 ARM 版，再退 Vulkan、CPU", [v for v, _, _ in A.prebuilt_chain()],
     ["win-cuda-13.x-arm64", "win-vulkan-arm64", "win-cpu-arm64"])
case("  這三版都在固定版本清單裡", {"win-cuda-13.x-arm64", "win-vulkan-arm64", "win-cpu-arm64"}
     <= set(A.json.load(open(A.PIN_FILE, encoding="utf-8"))["llama"]["variants"]))
ARM = ["windows-arm64-nvidia", "windows-arm64-cpu"]
case("畫圖與影片：內建 ComfyUI 挑 NVIDIA 的 ARM 版", A.comfy_pick(ARM)[0], "windows-arm64-nvidia")
machine(127.5, "112301", driver="570.10")
case("  驅動太舊：先用處理器版", A.comfy_pick(ARM)[0], "windows-arm64-cpu")
case("  另一個畫圖引擎沒有 ARM 版：指到內建 ComfyUI", "ComfyUI" in A.prebuilt_chain("sd")[0][2])
case("對口型：一開始就講清楚不能用，不是下載完才失敗", "Windows on ARM" in "".join(A.lip_hw({"machine": {}})[0]))

PINS = {"comfyui": {"release": "engines-comfyui-a", "manifest": {"size": 1, "sha256": "a" * 64},
                    "windows_arm64": {"release": "engines-comfyui-b", "manifest": {"size": 1, "sha256": "b" * 64}}}}
A.engine_pins = lambda: (A.check_pins(PINS), "online")
case("ComfyUI 固定版本：ARM 版 Windows 用自己那一組", A.comfy_pin()["release"], "engines-comfyui-b")
machine(31.8, "24576", name="NVIDIA GeForce RTX 5090 Laptop GPU", arch="amd64", cc="12.0")
case("  其他平台用原本那一組", A.comfy_pin()["release"], "engines-comfyui-a")
p = pools()
case("一般 NVIDIA 筆電：照舊是獨立顯示記憶體", (p["memory_model"], p["vram"]["total_gib"]), ("discrete", 24.0))
PINS["comfyui"]["windows_arm64"]["manifest"]["sha256"] = "zz"
case("  ARM 那一組格式錯：整份不用", A.check_pins(PINS), None)

A.OS = "linux"
machine(121.0, "124000", name="NVIDIA GB10", arch="aarch64")
case("Linux 的 DGX Spark 若改成回報得出總量：一樣是共用的一塊", A.suggest_memory_model(A.probe_gpus())[0], "unified_single")
machine(503.0, "97887", name="NVIDIA RTX PRO 6000 Blackwell", arch="aarch64")
case("Linux ARM 伺服器插獨立顯示卡：照舊是獨立顯示記憶體", A.suggest_memory_model(A.probe_gpus())[0], "discrete")

# 更新：檔名不能讓已經裝出去的 x64 版誤認
ARM_EXE, X64_EXE = "xConsole_2099.1.1_windows-arm64-setup.exe", "xConsole_2099.1.1_x64-setup.exe"
case("ARM 版安裝檔的檔名：舊的 x64 版不會抓錯", re.fullmatch(r"xConsole_[\d.]+_(x64|arm64)-setup\.exe", ARM_EXE), None)
real, app_updater.OS = (updater.os, app_updater.platform.machine, app_updater.OS), "windows"
updater.os = types.SimpleNamespace(name="nt", environ={})
for m, mine, other in (("ARM64", ARM_EXE, X64_EXE), ("AMD64", X64_EXE, ARM_EXE)):
    app_updater.platform.machine = lambda m=m: m
    for who, rx in (("程式內更新", updater.installer_pattern()), ("遠端更新", app_updater.asset_rx("2099.1.1"))):
        case(f"{who}（{m}）：只收自己的安裝檔", (bool(re.fullmatch(rx, mine)), bool(re.fullmatch(rx, other))), (True, False))
updater.os, app_updater.platform.machine, app_updater.OS = real

# 已經裝出去的舊版：ARM 筆電只認 _arm64-setup.exe，正式版要多附這個檔名；內容一定要是 x64 版，因為舊的 x64 版也會收
OLD_EXE = "xConsole_2099.1.1_arm64-setup.exe"
OLD_ARM, OLD_X64 = r"xConsole_[\d.]+_arm64-setup\.exe", r"xConsole_[\d.]+_(x64|arm64)-setup\.exe"
case("舊版在 ARM 筆電上：找得到能更新的安裝檔", [n for n in (ARM_EXE, X64_EXE, OLD_EXE) if re.fullmatch(OLD_ARM, n)], [OLD_EXE])
case("  舊的 x64 版：可能收到的兩個檔都不是 ARM 原生版", [n for n in (ARM_EXE, X64_EXE, OLD_EXE) if re.fullmatch(OLD_X64, n)], [X64_EXE, OLD_EXE])
if sys.platform != "win32":                   # 那一步在 Linux 上跑，Windows 的 bash 不一定能用
    with open(os.path.join(os.path.dirname(HERE), ".github", "workflows", "desktop.yml"), encoding="utf-8") as fh:
        step = fh.read().split("- name: 等正式版建好再附上")[1]
    # Windows 上的 Python 寫出來的清單是 CRLF
    win_sums = "".join(f"{hashlib.sha256(d).hexdigest()}  {n}\r\n" for n, d in ((X64_EXE, b"x64"), (ARM_EXE, b"arm"))).encode()
    with tempfile.TemporaryDirectory() as tmp:
        os.makedirs(os.path.join(tmp, "dist"))
        for name, data in (("SHA256SUMS-windows", win_sums), (X64_EXE, b"x64"), (ARM_EXE, b"arm")):
            with open(os.path.join(tmp, "dist", name), "wb") as fh:
                fh.write(data)
        script = "gh() { :; }\nsha256sum() { command sha256sum \"$@\" 2>/dev/null || shasum -a 256 \"$@\"; }\n" + step.split("run: |", 1)[1]
        r = subprocess.run(["bash", "-e", "-c", script], cwd=tmp, capture_output=True, text=True,
                           env={**os.environ, "GITHUB_REF_NAME": "v2099.1.1", "GITHUB_REPOSITORY": "o/r"})
        made = os.path.join(tmp, "dist", OLD_EXE)
        data = open(made, "rb").read() if os.path.exists(made) else None
        sums = open(os.path.join(tmp, "dist", "SHA256SUMS-desktop"), "rb").read().decode()
        with open(os.path.join(tmp, "dist", X64_EXE), "wb") as fh:
            fh.write(b"broken")
        with open(os.path.join(tmp, "dist", "SHA256SUMS-windows"), "wb") as fh:
            fh.write(win_sums)
        bad = subprocess.run(["bash", "-e", "-c", "gh() { echo \"gh $*\"; }\n" + script.split("\n", 1)[1]], cwd=tmp, capture_output=True, text=True,
                             env={**os.environ, "GITHUB_REF_NAME": "v2099.1.1", "GITHUB_REPOSITORY": "o/r"})
    case("發版流程：多附的那一份內容是 x64 版", (r.returncode, data), (0, b"x64"))
    case("  也列進 SHA256SUMS-desktop", f"{hashlib.sha256(b'x64').hexdigest()}  {OLD_EXE}" in sums)
    case("  清單的換行統一，Mac 與 Linux 都能直接拿來核對", ("\r" in sums, len(sums.splitlines())), (False, 3))
    case("  檔案跟清單對不上就不上架", (bad.returncode != 0, "release upload" in bad.stdout), (True, False))

print("\n全部通過" if OK else "\n有項目失敗")
sys.exit(0 if OK else 1)
