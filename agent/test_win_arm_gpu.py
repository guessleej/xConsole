"""Windows on ARM（高通 Snapdragon X）的顯示卡偵測與引擎挑選。

Adreno 在登錄檔裡沒有專用記憶體，以前被名稱過濾與容量檢查一起擋掉，
這台就被判成「沒有 GPU」，裝了只用 CPU 的引擎。

跑法：python3 test_win_arm_gpu.py
"""
import os
import sys
import tempfile
import types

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


def fake_winreg(adapters):
    """adapters：{子鍵編號: {登錄值名稱: 值}}。"""
    m = types.ModuleType("winreg")
    m.HKEY_LOCAL_MACHINE = "HKLM"

    class Key:
        def __init__(self, vals):
            self.vals = vals

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def open_key(parent, sub):
        if sub == A.GPU_CLASS:
            return Key(adapters)
        return Key(adapters[sub] if isinstance(parent, Key) and sub in adapters else (_ for _ in ()).throw(OSError(sub)))

    def enum_key(k, i):
        names = sorted(k.vals)
        if i >= len(names):
            raise OSError
        return names[i]

    def query(k, name):
        if name not in k.vals:
            raise OSError(name)
        return (k.vals[name], 0)

    m.OpenKey, m.EnumKey, m.QueryValueEx = open_key, enum_key, query
    return m


GIB = 1 << 30
ADRENO = {"DriverDesc": "Qualcomm(R) Adreno(TM) X1-85 GPU"}
RADEON = {"DriverDesc": "AMD Radeon(TM) 890M Graphics", "HardwareInformation.qwMemorySize": 2 * GIB}
SOFT = {"DriverDesc": "Microsoft Basic Render Driver", "HardwareInformation.qwMemorySize": GIB}

saved = (A.OS, sys.modules.get("winreg"), A._win_gpu_used)
orig = {n: getattr(A, n) for n in ("platform_machine", "gpu_override", "has_nvidia", "probe_win_adapters", "cpu_name", "registry",
                                   "llama_server_exe", "probe_nvidia", "probe_amd_sysfs", "probe_intel_sysfs", "llama_backend",
                                   "engine_cuda_version")}
try:
    A.OS = "windows"
    A._win_gpu_used = lambda: 0

    sys.modules["winreg"] = fake_winreg({"0000": ADRENO})
    cards = A.probe_win_adapters()
    case("Adreno：沒有專用記憶體也要認出來", [c["name"] for c in cards or []], ["Qualcomm(R) Adreno(TM) X1-85 GPU"])
    case("  廠牌記成 qualcomm、容量 0（共用系統記憶體）", (cards[0]["vendor"], cards[0]["vram_total"]), ("qualcomm", 0))

    sys.modules["winreg"] = fake_winreg({"0000": RADEON})
    cards = A.probe_win_adapters()
    case("AMD 內顯：行為不變，帶容量", (cards[0]["vram_total"], "vendor" in cards[0]), (2 * GIB, False))

    sys.modules["winreg"] = fake_winreg({"0000": SOFT})
    case("沒有容量的非高通卡（軟體繪圖）：仍然不算顯示卡", A.probe_win_adapters(), None)

    sys.modules["winreg"] = fake_winreg({"0000": SOFT, "0001": ADRENO})
    case("混著軟體繪圖與 Adreno：只留 Adreno", [c["name"][:8] for c in A.probe_win_adapters()], ["Qualcomm"])

    # ---- 引擎挑選：Adreno 的 Vulkan 版讀提示極慢、生成也輸 CPU（Snapdragon X Elite 實測），要裝 CPU arm64
    A.platform_machine = lambda: "arm64"
    A.gpu_override = lambda: None
    A.has_nvidia = lambda: False
    A.probe_win_adapters = lambda: [{"name": "Adreno", "vendor": "qualcomm", "vram_total": 0}]
    case("ARM64＋Adreno：只裝 CPU arm64，不裝比 CPU 慢的 Vulkan", [v for v, _, _ in A.prebuilt_chain()], ["win-cpu-arm64"])
    case("  理由講清楚為什麼不用 GPU", "Vulkan" in A.prebuilt_chain()[0][2], True)
    A.probe_win_adapters = lambda: [{"name": "AMD Radeon 890M", "vram_total": 2 * GIB}]
    case("ARM64＋AMD 顯示卡：照舊 Vulkan arm64 → CPU arm64", [v for v, _, _ in A.prebuilt_chain()], ["win-vulkan-arm64", "win-cpu-arm64"])
    A.probe_win_adapters = lambda: None
    case("ARM64 沒有任何顯示卡：只裝 CPU arm64", [v for v, _, _ in A.prebuilt_chain()], ["win-cpu-arm64"])

    # ---- 引擎警告：裝了 CPU 版又偵測到 Adreno，不能叫人「重裝成加速版」（那一版比 CPU 慢）
    A.registry = lambda: {"machine": {}}
    A.llama_server_exe = lambda reg=None: "/nowhere/llama-server"
    A.probe_nvidia = lambda: None
    A.probe_amd_sysfs = A.probe_intel_sysfs = lambda: None
    A.llama_backend = lambda exe: A.CPU_BACKEND
    A.engine_cuda_version = lambda exe: None

    def warn_codes(cards):
        A._ENGINE_WARN.update(at=0.0, key=None, val=[])
        A.probe_win_adapters = lambda: cards
        return [w["code"] for w in A.engine_warnings()]
    case("CPU 引擎＋Adreno：不報「用不上顯示卡」", warn_codes([{"name": "Adreno", "vendor": "qualcomm", "vram_total": 0}]), [])
    case("CPU 引擎＋AMD 顯示卡：照舊要報", warn_codes([{"name": "AMD Radeon 890M", "vram_total": 2 * GIB}]), ["cpu_engine"])

    # ---- 記憶體模型：Adreno 沒有專用顯存，要當成單一記憶體池，不能走獨立顯存那套
    adreno = [{"name": "Adreno", "vendor": "qualcomm", "vram_total": 0}]
    A.cpu_name = lambda: "Snapdragon(R) X 12-core X1E80100 @ 3.40 GHz"
    case("Adreno 的記憶體模型", A.suggest_memory_model(adreno)[0], "unified_single")
    case("Adreno 的頻寬查得到規格表", A.spec_bandwidth("Qualcomm(R) Adreno(TM) X1-85 GPU"), 135)
finally:
    for n, f in orig.items():
        setattr(A, n, f)
    A.OS = saved[0]
    if saved[1] is None:
        sys.modules.pop("winreg", None)
    else:
        sys.modules["winreg"] = saved[1]

print("\n全部通過" if not FAILS else f"\n{len(FAILS)} 項失敗：{FAILS}")
sys.exit(1 if FAILS else 0)
