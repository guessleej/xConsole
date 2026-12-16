#!/usr/bin/env python3
"""高通 Adreno（Windows on ARM）：模型一律用 CPU 跑，不會被換成 Vulkan 版。
登錄檔用假的 winreg，內容照 Snapdragon X Elite 實機讀到的值（顯示晶片的專用記憶體是 0，另有遠端桌面的虛擬顯示卡）。
驗：選哪一版引擎、啟動參數、手動指定被擋、舊設定不生效、頻寬與推薦說明；AMD、Intel、NVIDIA 的行為不變。
跑法：python3 agent/test_adreno.py（只用標準函式庫＋代理本身）
"""
import os
import sys
import tempfile
import types

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["XCONSOLE_HOME"] = tempfile.mkdtemp(prefix="xc-adreno-")
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "console"))
import recommend  # noqa: E402
import xconsole_agent as A  # noqa: E402

OK = True


def case(name, got, want=True):
    global OK
    good = got == want
    OK &= good
    print(f"[{'通過' if good else '失敗'}] {name}" + ("" if good else f"（得到 {got!r}，應為 {want!r}）"))


class Key:
    def __init__(self, val):
        self.val = val

    def __enter__(self):
        return self.val

    def __exit__(self, *_):
        return False


CARDS = []


def _enum(_cls, i):
    if i >= len(CARDS):
        raise OSError("no more")
    return f"{i:04d}"


def _value(card, key):
    if key not in card:
        raise FileNotFoundError(key)
    return card[key], 0


sys.modules["winreg"] = types.SimpleNamespace(
    HKEY_LOCAL_MACHINE=0, EnumKey=_enum, QueryValueEx=_value,
    OpenKey=lambda root, path: Key("cls") if root == 0 else Key(CARDS[int(path)]))

MEM, QW = "HardwareInformation.MemorySize", "HardwareInformation.qwMemorySize"
RDP = {"DriverDesc": "Microsoft Remote Display Adapter"}


def adreno(name="Qualcomm(R) Adreno(TM) X1-85 GPU", **kv):
    return {"DriverDesc": name, MEM: b"\0\0\0\0", **kv}


def machine(*cards, arm=True, nvidia=None):
    CARDS[:] = cards
    A.platform_machine = lambda: "arm64" if arm else "amd64"
    A.probe_nvidia = lambda: nvidia
    A._chip_probe.cache_clear()


def variants():
    return [v for v, _, _ in A.prebuilt_chain()]


A.OS = "windows"
A.cpu_name = lambda: "Snapdragon(R) X 12-core X1E80100 @ 3.40 GHz"
A._win_gpu_used = lambda: 0
A.machine_info = lambda: {"settings": A.registry()["machine"]}
reg = A.registry()["machine"]

machine(adreno(), RDP)
case("高通：認得出顯示晶片，名稱去掉商標符號", (A.cpu_preferred() or {}).get("name"), "Qualcomm Adreno X1-85 GPU")
case("  不當成可以跑模型的顯示卡", A.probe_gpus(), [])
case("  引擎只裝 CPU 版，不碰 Vulkan", variants(), ["win-cpu-arm64"])
case("  理由講的是用 CPU 比較快，不是沒有偵測到", ("用CPU跑模型比較快" in A.prebuilt_chain()[0][2], "沒有偵測" in A.prebuilt_chain()[0][2]),
     (True, False))
case("  監測頁的說明也一樣", "Adreno X1-85" in (A.gpu_note([], preferred=A.cpu_preferred()) or ""))
case("  記憶體架構的說明也一樣", "Adreno X1-85" in A.suggest_memory_model([])[1])
case("  頻寬照 Snapdragon X 的規格，不是沒填時的假設值", A.chip()["bandwidth_gbs"], 135)
cap = recommend.capacity({"pools": {"memory_model": "discrete", "gpus": [], "ram": {"total_gib": 15.6}}, "chip": A.chip()})
case("  推薦清單照 CPU 算，說明不叫人手動指定顯示卡", (cap.get("cpu_only"), "Adreno" in cap["note"], "手動指定" in cap["note"]),
     (True, True, False))

card = {"name": "Adreno X1-85", "vendor": "amd", "vram_gib": 8}
code, out = A.save_machine({"memory_model": "discrete", "gpu_override": card})
case("高通：手動指定成顯示卡會被擋下並說明原因", (code, "Adreno" in out.get("error", "")), (400, True))
A.save_machine({"memory_model": "discrete", "gpu_override": None})
real_registry = A.registry
A.registry = lambda: {**real_registry(), "machine": {**reg, "gpu_override": card}}
case("  更新前就指定過的：不生效，照樣只裝 CPU 版", (A.gpu_override(), A.probe_gpus(), variants()), (None, [], ["win-cpu-arm64"]))
A.registry = real_registry

box = tempfile.mkdtemp(prefix="xc-engines-")
exes = {}
for tag, lib in (("b2-vulkan", "ggml-vulkan.dll"), ("b1-cpu", "ggml-cpu.dll")):
    os.makedirs(os.path.join(box, tag))
    open(os.path.join(box, tag, lib), "w").close()
    exes[tag] = os.path.join(box, tag, "llama-server.exe")
    open(exes[tag], "w").close()
A.llama_globs = lambda: list(exes.values())
A.exe_version = lambda exe: (0, "", "")
A.llama_build_no = lambda exe, text: 2 if "b2" in exe else 1
A._llama_help = lambda exe: "--device"
RAW = {"exe": exes["b2-vulkan"], "model": "m.gguf", "port": 8080, "alias": "m"}


def device_args():
    argv = A.llama_argv(dict(RAW))
    return argv[argv.index("-ngl") + 1], "--device" in argv and argv[argv.index("--device") + 1]


case("高通：手動匯入過較新的 Vulkan 版，還是挑 CPU 版", A.llama_server_exe(), exes["b1-cpu"])
case("  就算指定用 Vulkan 版，啟動時也不放任何層到顯示晶片", device_args(), ("0", "none"))

machine(adreno("Qualcomm(R) Adreno(TM) X2-90 GPU"))
case("沒實測過的型號：一樣只用 CPU，但不說 CPU 比較快", (variants(), "比較快" in A.cpu_preferred()["why"]), (["win-cpu-arm64"], False))
machine({"DriverDesc": "Qualcomm(R) Adreno(TM) X1-45 GPU"})
case("登錄檔沒有記憶體大小的也認得出來", variants(), ["win-cpu-arm64"])
machine(adreno(), arm=True, nvidia=[{"id": "0", "name": "NVIDIA RTX", "vram_total": 8 * A.GIB, "vram_used": 0}])
case("同時有 NVIDIA：照 NVIDIA 走", A.cpu_preferred(), None)

machine({"DriverDesc": "AMD Radeon(TM) 890M Graphics", QW: 4 * A.GIB}, arm=False)
case("AMD 內顯：照舊用 Vulkan", (variants(), A.llama_server_exe(), device_args()),
     (["win-vulkan-x64", "win-cpu-x64"], exes["b2-vulkan"], ("999", False)))
case("  專用記憶體照舊讀得到", A.probe_gpus()[0]["vram_total"], 4 * A.GIB)
machine({"DriverDesc": "Intel(R) Arc(TM) 140V GPU", MEM: (128 * 1024 * 1024).to_bytes(4, "little")}, arm=False)
case("Intel 內顯：照舊用 Vulkan", (variants(), A.probe_gpus()[0]["vram_total"]), (["win-vulkan-x64", "win-cpu-x64"], 128 * 1024 * 1024))
machine(RDP, arm=False)
case("真的沒有顯示卡：說明照舊", A.prebuilt_chain()[0][2], "沒有偵測到 GPU，只用 CPU")
case("  可以手動指定", A.save_machine({"memory_model": "discrete", "gpu_override": card})[0], 200)

print("\n全部通過" if OK else "\n有項目失敗")
sys.exit(0 if OK else 1)
