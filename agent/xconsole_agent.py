#!/usr/bin/env python3
"""xConsole 節點代理 — 云碩機群模型主控台的每機端。

職責分工：硬體指標優先取用同機已在跑的 amd-node-agent（:9300／:9301），
它沒有或掛了才自己用 nvidia-smi／rocm-smi／sysfs 量。這支真正負責的是
node_agent 沒有的那一層：角色欄位與模型、准入控制、啟停、情境、埠口、記錄。

三種記憶體架構分開算（這是全機群版最關鍵的事）：
  unified_split  Strix Halo（.26/.27）：BIOS 切 96 GiB 給 GPU，系統只剩 31 GiB。
                 兩個池子，而且會把整台拖死的是「系統 RAM」不是 VRAM。
  unified_single DGX Spark／Jetson：統一記憶體一個池，GPU 與系統搶同一塊。
  discrete       多張獨立顯卡（MI50／P100／Ada／5090）：每張卡自己的 VRAM ＋ 另外的系統 RAM。

機密：對外一律 Bearer 權杖，存檔案 0600，不走環境變數、不進網址。
"""
import base64
import csv
import functools
import glob
import hashlib
import hmac
import http.client
import io
import ipaddress
import json
import math
import os
import re
import secrets
import shlex
import shutil
import socket
import ssl
import struct
import subprocess
import sys
import tarfile
import tempfile
import threading
import traceback
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from array import array
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

OS = "windows" if os.name == "nt" else ("darwin" if sys.platform == "darwin" else "linux")
# Windows 以 SYSTEM 帳號開機自啟時沒有一般的家目錄：安裝程式用 XCONSOLE_HOME 指到 C:\ProgramData\xConsole
HOME = (sys.argv[sys.argv.index("--home") + 1] if "--home" in sys.argv[:-1] else None) \
    or os.environ.get("XCONSOLE_HOME") or os.path.expanduser("~")
STATE_DIR = os.path.join(HOME, ".xconsole")
# Linux 用 systemd --user 管模型服務；macOS、Windows 沒有，改由代理自己帶起來、看著（Supervisor）。
# 測試可以設 XCONSOLE_SUPERVISOR=1，在 Linux 上也走代理自己看管的那條路
SYSTEMD = OS == "linux" and os.environ.get("XCONSOLE_SUPERVISOR") != "1"
EXE = ".exe" if OS == "windows" else ""


def own_scope(argv):
    """編譯與產圖由代理直接帶起來，在 systemd 底下會跟代理同一個 cgroup，被代理服務的 MemoryMax=256M／CPUQuota=25% 框住
    （FLUX 產一張圖要 20 GiB 上下，編譯會被 OOM 砍掉）。改由 systemd-run --scope 開出去：同一個行程、PID 不變，
    看門狗與取消照樣用 PID 收，只是不再吃代理的資源上限。
    執行檔不在就不包：讓 Popen 當場報「啟動失敗」，而不是 systemd-run 起來之後才失敗。"""
    if SYSTEMD and shutil.which(str(argv[0])) and _scope_ok():
        return ["systemd-run", "--user", "--scope", "--quiet", "--collect", "--", *argv]
    return argv


@functools.cache
def _scope_ok():
    """連不上使用者的 systemd（沒有 user bus 的容器、CI）就照原樣執行，不要每件工作都失敗"""
    try:
        return subprocess.run(["systemd-run", "--user", "--scope", "--quiet", "--collect", "--", "true"],
                              capture_output=True, timeout=15).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False

if OS == "windows":
    class _NoWindowPopen(subprocess.Popen):
        """Windows 用 pythonw 在背景跑時，每帶起一支主控台程式（nvidia-smi、tasklist、typeperf…）就會閃一個黑色視窗。
        整支代理的子行程一律加 CREATE_NO_WINDOW，不必每個呼叫點各自記得帶。"""
        def __init__(self, *a, **kw):
            kw.setdefault("creationflags", 0x08000000)
            super().__init__(*a, **kw)
    subprocess.Popen = _NoWindowPopen
REGISTRY = os.path.join(STATE_DIR, "registry.json")
TOKEN_FILE = os.path.join(STATE_DIR, "token")
PORT = int(os.environ.get("XCONSOLE_AGENT_PORT", "9401"))
# 桌面版（xConsole 應用程式帶起來的）：給一般人單機用。新模型預設只給這台自己用（不會跳防火牆詢問）、
# 預設不先思考（回答快）；第一次啟動直接套用偵測到的記憶體架構（一般人不會也不必懂這個）
DESKTOP_AGENT = os.environ.get("XCONSOLE_DESKTOP") == "1"
NODE_AGENTS = ("http://127.0.0.1:9300/metrics", "http://127.0.0.1:9301/metrics")
GIB = 1024 ** 3

# KV 每個 cell 佔的位元組（strata --help 的數字）
KV_BYTES = {"fp16": 2112, "int8": 1056, "k8v4": 816, "q4_0": 528}

# 各記憶體架構的預設保護門檻（GiB）。可被 registry 的 machine 覆寫。
DEFAULT_FLOORS = {
    "unified_split": {"ram": 15.0, "vram": 2.0},
    "unified_single": {"ram": 12.0, "vram": 0.0},
    "discrete": {"ram": 8.0, "vram": 1.0},
}


# ---------------------------------------------------------------- 工具

# 外部指令輸出的編碼：Windows 的命令列工具（typeperf、PowerShell、tasklist…）用系統的 OEM 字碼頁（繁中 Windows 是 cp950），
# 桌面版用 UTF-8 模式跑 Python，照 UTF-8 解會整段例外、讀數變 0（HP 實機踩到：顯示卡已用量永遠 0）。解不出的字換掉，不丟例外
CMD_TEXT = {"encoding": "oem", "errors": "replace"} if os.name == "nt" else {"errors": "replace"}


def sh(argv, timeout=20):
    """跑一條指令，回 (returncode, stdout, stderr)。失敗不丟例外。
    一律傳參數清單、不經過 shell：服務名稱、路徑、主機名稱這些值不管長怎樣都不會被當成指令解讀
    （以前是組字串＋shlex.quote，漏一個 quote 就是命令注入；CodeQL py/command-line-injection）。"""
    if not isinstance(argv, (list, tuple)):
        raise TypeError("sh() 只收參數清單，不收整條指令字串")
    try:
        p = subprocess.run([str(a) for a in argv], capture_output=True, text=True, **CMD_TEXT, timeout=timeout)
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except subprocess.TimeoutExpired:
        return 124, "", "逾時"
    except Exception as exc:  # noqa: BLE001
        return 1, "", str(exc)


def tail_lines(path, n, cap=8 * 1024 * 1024):
    """檔案最後 n 行（取代 tail -n）。從檔尾往回一塊一塊讀，湊滿 n 行為止；
    最多讀 cap 位元組，幾 GB 的記錄檔也不會整個讀進來。"""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            end = pos = fh.tell()
            buf = b""
            while pos > 0 and buf.count(b"\n") <= n and end - pos < cap:
                step = min(65536, pos)
                pos -= step
                fh.seek(pos)
                buf = fh.read(step) + buf
    except OSError:
        return []
    lines = buf.decode("utf-8", "replace").splitlines()
    if pos > 0 and lines:
        lines = lines[1:]          # 沒讀到檔頭時，第一行可能只讀到後半段
    return lines[-n:]


def load_json(path, default):
    # Windows：別的執行緒正用 os.replace 換掉這個檔的那一瞬間，開檔會被拒（共用違規），不能當成檔案不存在
    for i in range(20):
        try:
            with open(path, encoding="utf-8") as fh:
                return json.load(fh)
        except PermissionError:
            if OS != "windows" or i == 19:
                return default
            time.sleep(0.05)
        except Exception:  # noqa: BLE001
            return default


def save_json(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = f"{path}.{threading.get_ident()}.tmp"     # 兩個執行緒同時寫同一個檔時不共用暫存檔
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=1)
    for i in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if OS != "windows" or i == 19:
                os.remove(tmp)
                raise
            time.sleep(0.05)


def ensure_token():
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    if os.path.exists(TOKEN_FILE):
        tok = open(TOKEN_FILE, encoding="utf-8").read().strip()
        if tok:
            return tok
    tok = secrets.token_urlsafe(32)
    fd = os.open(TOKEN_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(tok)
    return tok


TOKEN = ensure_token()


# ---------------------------------------------------------------- 身分與複製偵測（清單 #8）
# 第一次啟動記下主機板 SMBIOS UUID、作業系統識別碼、系統碟序號與實體網卡 MAC（identity.json）。之後每次啟動比對：
#   SMBIOS UUID 變了＝換了一台（映像複製、硬碟搬到別台）：丟掉權杖、憑證、連回設定，等重新加入；
#   只有作業系統識別碼變了＝同一台重灌：保留身分，記一筆；都沒變＝同一台。
#   UUID 無效（全 0、全 F、廠商預設值）就改看系統碟序號；兩個都讀不到就無法判定，照舊。網卡不參與（換網路就會變）。
# 主控台那一側另外看「同一個身分有兩支代理同時連回」（console/xconsole_server.py 的 clone_watch）。
IDENTITY_FILE = os.path.join(STATE_DIR, "identity.json")
HWID_RUN = "/run/xconsole/smbios_uuid"     # Linux 大量部署：開機時 root 寫的副本（product_uuid 只有 root 讀得到）
JUNK_IDS = {"03000200040005000006000700080009", "00020003000400050006000700080009",   # 常見主機板沒燒的預設值
            "123456789abcdef0123456789abcdef0", "tobefilledbyoem", "defaultstring", "systemserialnumber"}
IDENTITY = {"basis": None, "notes": [], "rejoin": None}


def _hwnorm(v):
    s = re.sub(r"[^0-9a-z]", "", str(v or "").lower())
    return s or None


def hwid_valid(v):
    """主機板識別碼能不能拿來判定：全 0、全 F、單一字元重複、太短、已知的廠商預設值都不行。"""
    s = _hwnorm(v)
    return bool(s) and len(s) >= 8 and len(set(s)) > 2 and s not in JUNK_IDS


def disk_valid(v):
    s = _hwnorm(v)
    return bool(s) and len(s) >= 4 and len(set(s)) > 1 and s not in JUNK_IDS


def _read_text(path):
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read().strip().strip("\x00").strip() or None
    except OSError:
        return None


def _out(argv, timeout=10):
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, encoding="utf-8", errors="replace")
        return r.stdout.strip() if r.returncode == 0 else ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _linux_ids():
    smbios = (_read_text("/sys/class/dmi/id/product_uuid") or _read_text(HWID_RUN)
              or _read_text("/proc/device-tree/serial-number"))      # Jetson 沒有 DMI，用板子序號
    disk = None
    src = _out(["findmnt", "-no", "SOURCE", "/"]).split("[")[0]
    if src.startswith("/dev/"):
        # -s 由分割區往上列到實體碟（LVM、加密也一樣）；取第一個有序號的 disk
        for row in _out(["lsblk", "-rnso", "TYPE,SERIAL", src]).splitlines():
            t, _, ser = row.partition(" ")
            if t == "disk" and ser.strip():
                disk = ser.strip().replace("\\x20", " ")
                break
    macs = []
    for name in sorted(os.listdir("/sys/class/net")) if os.path.isdir("/sys/class/net") else []:
        if os.path.exists(f"/sys/class/net/{name}/device"):          # 有 device 才是實體網卡
            mac = _read_text(f"/sys/class/net/{name}/address")
            if mac and mac != "00:00:00:00:00:00":
                macs.append(mac)
    return {"smbios": smbios, "os": _read_text("/etc/machine-id"), "disk": disk, "macs": macs}


def _windows_ids():
    os_id = None
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography", 0,
                            winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
            os_id = str(winreg.QueryValueEx(k, "MachineGuid")[0])
    except OSError:
        pass
    ps = ("$u=(Get-CimInstance Win32_ComputerSystemProduct).UUID;"
          "$d=$null;try{$d=(Get-Partition -DriveLetter $env:SystemDrive[0] -ErrorAction Stop|Get-Disk).SerialNumber}catch{};"
          "$m=@(Get-NetAdapter -Physical -ErrorAction SilentlyContinue|ForEach-Object{$_.MacAddress});"
          "@{smbios=$u;disk=$d;macs=$m}|ConvertTo-Json -Compress")
    try:
        d = json.loads(_out(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], 30) or "{}")
    except ValueError:
        d = {}
    macs = d.get("macs") or []
    return {"smbios": d.get("smbios"), "os": os_id, "disk": (d.get("disk") or "").strip() or None,
            "macs": [macs] if isinstance(macs, str) else macs}


def _mac_ids():
    m = re.search(r'"IOPlatformUUID" = "([^"]+)"', _out(["ioreg", "-rd1", "-c", "IOPlatformExpertDevice"]))
    vol = None
    try:
        import plistlib
        vol = plistlib.loads(_out(["diskutil", "info", "-plist", "/"]).encode()).get("VolumeUUID")
    except Exception:  # noqa: BLE001
        pass
    macs = re.findall(r"Ethernet Address: ([0-9a-f:]{17})", _out(["networksetup", "-listallhardwareports"]))
    # ponytail: Mac 沒有能讀的系統碟序號；IOPlatformUUID 一定有效，用不到備援
    return {"smbios": m.group(1) if m else None, "os": vol, "disk": None, "macs": macs}


def hw_ids():
    raw = {"linux": _linux_ids, "windows": _windows_ids, "darwin": _mac_ids}[OS]()
    return {"smbios": _hwnorm(raw.get("smbios")), "os": _hwnorm(raw.get("os")), "disk": _hwnorm(raw.get("disk")),
            "macs": sorted({str(x).lower().replace("-", ":") for x in raw.get("macs") or [] if x})[:16]}


def identity_verdict(old, now):
    """回 (判定, 依據)。判定：same／reinstall／clone／unknown；依據：smbios／disk／None。"""
    if hwid_valid(old.get("smbios")):
        if not hwid_valid(now.get("smbios")):
            # 以前讀得到、這次讀不到（開機時 root 的副本還沒寫好、韌體讀數失敗）：最可信的依據沒有說換了一台，
            # 不拿優先度較低的碟序號來判複製（同一台換過系統碟也會不一樣）
            return "unknown", None
        if old["smbios"] != now["smbios"]:
            return "clone", "smbios"
        basis = "smbios"
    elif disk_valid(old.get("disk")) and disk_valid(now.get("disk")):
        if old["disk"] != now["disk"]:
            return "clone", "disk"
        basis = "disk"
    else:
        return "unknown", None
    if old.get("os") and now.get("os") and old["os"] != now["os"]:
        return "reinstall", basis
    return "same", basis


def _id_note(rec, text):
    rec.setdefault("notes", []).append({"at": int(time.time()), "text": text})
    rec["notes"] = rec["notes"][-10:]


def identity_check(now=None):
    """代理啟動時做一次。換了一台就丟掉身分（權杖、憑證、連回設定、群組狀態），讓這台以新身分重新加入。"""
    global TOKEN
    now = now if now is not None else hw_ids()
    rec = load_json(IDENTITY_FILE, None)
    if not rec:
        rec = {"ids": now, "created": int(time.time()), "notes": [], "rejoin": None}
        verdict, basis = "same", ("smbios" if hwid_valid(now["smbios"]) else "disk" if disk_valid(now["disk"]) else None)
    else:
        verdict, basis = identity_verdict(rec.get("ids") or {}, now)
    if verdict == "clone":
        what = "主機板識別碼（SMBIOS UUID）" if basis == "smbios" else "系統碟序號"
        for f in (TOKEN_FILE, CERT_FILE, KEY_FILE, LINK_FILE, LINK_CERT, GROUP_FILE):
            try:
                os.remove(f)
            except FileNotFoundError:
                pass
        TOKEN = ensure_token()
        rec = {"ids": now, "created": int(time.time()), "notes": rec.get("notes") or [],
               "rejoin": {"at": int(time.time()), "reason": f"{what}跟當初加入時不同，判定是複製出來的另一台"}}
        _id_note(rec, f"{what}變了：舊身分已丟掉，需要重新加入主控台")
        print(f"這台的{what}跟當初加入時不同，判定是複製出來的另一台：已丟掉舊身分，請重新加入主控台", flush=True)
    else:
        old = rec.get("ids") or {}
        if verdict == "reinstall":
            _id_note(rec, "作業系統識別碼變了（同一台重灌過），身分保留")
        # 以前讀不到的值補上（例如大量部署後才有 root 寫的 UUID 副本）；讀得到的不拿新值蓋掉
        rec["ids"] = {k: (now.get(k) or old.get(k)) for k in ("smbios", "disk")} | {
            "os": now.get("os") or old.get("os"), "macs": now.get("macs") or old.get("macs") or []}
    rec["basis"] = basis
    save_json(IDENTITY_FILE, rec)
    IDENTITY.update(basis=basis, notes=rec.get("notes") or [], rejoin=rec.get("rejoin"), verdict=verdict)
    return verdict


def identity_rejoined():
    """重新加入之後（主控台用新權杖連進來、或寫好了連回設定）就不再顯示「需要重新加入」。"""
    if not IDENTITY.get("rejoin"):
        return
    rec = load_json(IDENTITY_FILE, None) or {}
    rec["rejoin"] = None
    _id_note(rec, "已用新身分重新加入")
    save_json(IDENTITY_FILE, rec)
    IDENTITY.update(rejoin=None, notes=rec.get("notes") or [])


def _short(v):
    return hashlib.sha256(v.encode()).hexdigest()[:12] if v else None


def identity_public():
    """給主控台看的：SMBIOS 與 MAC 照實（不是秘密，管理者對資產清冊要用）；作業系統識別碼與碟序號只給雜湊前 12 碼。"""
    rec = load_json(IDENTITY_FILE, None) or {}
    ids = rec.get("ids") or {}
    key = (("smbios:" + ids["smbios"]) if IDENTITY.get("basis") == "smbios"
           else ("disk:" + ids["disk"]) if IDENTITY.get("basis") == "disk" else "")
    return {"basis": IDENTITY.get("basis"), "smbios": ids.get("smbios"), "smbios_valid": hwid_valid(ids.get("smbios")),
            "os": _short(ids.get("os")), "disk": _short(ids.get("disk")), "macs": ids.get("macs") or [],
            "fp": _short(key), "notes": IDENTITY.get("notes") or [], "rejoin": IDENTITY.get("rejoin")}


# ---------------------------------------------------------------- 登錄檔

def default_registry():
    host = socket.gethostname()
    return {
        "machine": {
            "id": host,
            "host": host,
            "name": host,
            "group": "未分類",
            "memory_model": "discrete",
            "note": "",
        },
        "slots": [],
        "profiles": {},
        "measure": {},
    }


# 登錄檔是「讀進來、改一部分、整份寫回」：兩個請求交錯就會有一個人的修改被蓋掉。
# 網頁上改設定的入口與每 15 秒的狀態更新都在這把鎖裡做；狀態更新只寫回它自己量到的實測值。
REG_LOCK = threading.RLock()


def _locked(fn):
    @functools.wraps(fn)
    def run(*a, **k):
        with REG_LOCK:
            return fn(*a, **k)
    return run


def _registry_fallback():
    # 只有檔案真的不存在才用預設值建一份：讀不到（Windows 換檔瞬間被鎖）時寫回預設會把存放區與所有欄位洗掉
    if not os.path.exists(REGISTRY):
        reg = default_registry()
        save_json(REGISTRY, reg)
        return reg
    try:
        with open(REGISTRY, encoding="utf-8") as fh:
            reg = json.load(fh)
        if isinstance(reg, dict):
            return reg
    except (OSError, UnicodeDecodeError) as e:
        raise RuntimeError(f"登錄檔暫時讀不到，請稍後再試：{e}") from e
    except ValueError:
        pass
    bad = f"{REGISTRY}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}"
    os.replace(REGISTRY, bad)
    print(f"登錄檔內容損壞，已另存為 {bad} 並改用預設值重建", file=sys.stderr)
    reg = default_registry()
    save_json(REGISTRY, reg)
    return reg


def registry():
    reg = load_json(REGISTRY, None)
    if not isinstance(reg, dict):
        reg = _registry_fallback()
    reg.setdefault("measure", {})
    reg.setdefault("profiles", {})
    reg.setdefault("slots", [])
    reg.setdefault("machine", {}).setdefault("memory_model", "discrete")
    return reg


def floors(machine):
    base = dict(DEFAULT_FLOORS.get(machine.get("memory_model"), DEFAULT_FLOORS["discrete"]))
    if machine.get("memory_model") in ("unified_single", "discrete"):
        # 預設底線是照大機器定的（DGX Spark 120 GB 留 12 GB）。記憶體小的機器（32 GB 筆電）照比例留，
        # 至少 4 GB（一般桌面軟體也是保留 4 GB 給系統）；AI 395 切兩塊的那條是實測出來的，不縮
        try:
            total = float(ram_pool().get("total_gib") or 0)
        except Exception:  # noqa: BLE001
            total = 0
        if total:
            base["ram"] = round(min(base["ram"], max(4.0, total * 0.18)), 1)
    if machine.get("ram_floor_gib") is not None:
        base["ram"] = float(machine["ram_floor_gib"])
    if machine.get("vram_floor_gib") is not None:
        base["vram"] = float(machine["vram_floor_gib"])
    base["ram"] = round(base["ram"] + group_reserve(), 1)
    return base


def group_reserve():
    """群組設定的「保留給使用者其他程式的記憶體」（清單 #16）：加在系統記憶體的底線上。
    用收到的那一版（準備時的預檢就要算進去），不是只看已套用的。"""
    try:
        return float((group_state().get("settings") or {}).get("reserve_user_gib") or 0)
    except (TypeError, ValueError):
        return 0.0


# ---------------------------------------------------------------- 硬體量測

def expand(p):
    """~ 開頭換成代理的家目錄（Windows 以 SYSTEM 執行時不是 os.path.expanduser 看到的那個）。"""
    p = str(p or "")
    return HOME + p[1:] if p == "~" or p.startswith(("~/", "~\\")) else p


def _meminfo(key):
    """Linux：/proc/meminfo 的一項（位元組）。其他系統走 mem_stats()。"""
    if OS != "linux":
        m = mem_stats()
        return {"MemTotal": m["total"], "MemAvailable": m["avail"], "SwapTotal": m["swap_total"],
                "SwapFree": m["swap_free"]}.get(key, 0)
    try:
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith(key + ":"):
                    return int(line.split()[1]) * 1024
    except Exception:  # noqa: BLE001
        pass
    return 0


def _sysctl_n(name):
    """macOS 的 sysctl -n。"""
    rc, out, _ = sh(["sysctl", "-n", name], timeout=5)
    return out.strip() if rc == 0 else ""


def mem_stats():
    """系統記憶體（位元組）：total、avail（還能給新程式用的）、swap_total、swap_free。三個系統各自讀。"""
    if OS == "linux":
        return {"total": _meminfo("MemTotal"), "avail": _meminfo("MemAvailable"),
                "swap_total": _meminfo("SwapTotal"), "swap_free": _meminfo("SwapFree")}
    if OS == "darwin":
        total = int(_sysctl_n("hw.memsize") or 0)
        _, out, _ = sh(["vm_stat"], timeout=5)
        m = re.search(r"page size of (\d+)", out)
        page = int(m.group(1)) if m else 16384
        pages = {k.lower(): int(v) for k, v in re.findall(r"^Pages ([\w ]+):\s+(\d+)\.?$", out, re.M)}
        # 跟「活動監視器」的可用記憶體同一個算法：空閒＋非使用中＋推測快取＋可清除
        avail = sum(pages.get(k, 0) for k in ("free", "inactive", "speculative", "purgeable")) * page
        sw = _sysctl_n("vm.swapusage")

        def mb(key):
            mm = re.search(key + r" = ([\d.]+)([MG])", sw)
            return float(mm.group(1)) * (1024 ** 2 if mm.group(2) == "M" else GIB) if mm else 0
        return {"total": total, "avail": min(avail, total), "swap_total": mb("total"), "swap_free": mb("free")}
    import ctypes

    class MS(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong)] + \
                   [(n, ctypes.c_ulonglong) for n in ("tp", "ap", "tf", "af", "tv", "av", "ae")]
    ms = MS()
    ms.dwLength = ctypes.sizeof(MS)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(ms))
    # 分頁檔總量含實體記憶體，扣掉才是「虛擬記憶體」那一塊
    return {"total": ms.tp, "avail": ms.ap, "swap_total": max(0, ms.tf - ms.tp), "swap_free": max(0, ms.af - ms.ap)}


# Ubuntu 24.04 內建的 lscpu 還不認得的 Arm 核心（Jetson Thor、DGX Spark），型號名稱會回「-」
ARM_PARTS = {"0xd83": "Neoverse-V3AE", "0xd85": "Cortex-X925", "0xd87": "Cortex-A725"}


def arm_names(cpuinfo):
    """從 /proc/cpuinfo 的核心代碼查型號名稱；大小核都列。只認 Arm 自家設計（implementer 0x41）的核心。"""
    if not re.search(r"^CPU implementer\s*:\s*0x41\s*$", cpuinfo, re.M):
        return ""
    parts = dict.fromkeys(re.findall(r"^CPU part\s*:\s*(0x[0-9a-f]+)", cpuinfo, re.M))
    return "、".join(ARM_PARTS[p] for p in parts if p in ARM_PARTS)


@functools.lru_cache(maxsize=1)
def cpu_name():
    if OS == "darwin":
        return _sysctl_n("machdep.cpu.brand_string")
    if OS == "windows":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DESCRIPTION\System\CentralProcessor\0") as k:
                return str(winreg.QueryValueEx(k, "ProcessorNameString")[0]).strip()
        except OSError:
            return ""
    info = load_text("/proc/cpuinfo") or ""
    name = next((ln.split(":", 1)[1].strip() for ln in info.splitlines() if ln.startswith("model name")), "") or arm_names(info)
    if name or not shutil.which("lscpu"):
        return name
    # Arm 的 /proc/cpuinfo 只有 CPU part 代碼，型號名稱（例 Neoverse-V3AE）要問 lscpu；大小核各一行就都列出來
    _, out, _ = sh(["lscpu"])
    names = [ln.split(":", 1)[1].strip() for ln in (out or "").splitlines() if ln.strip().startswith("Model name:")]
    return "、".join(dict.fromkeys(n for n in names if n and n != "-"))


def load_and_uptime():
    """(一分鐘負載, 開機秒數)。Windows 沒有負載平均，回 None。"""
    load = os.getloadavg()[0] if hasattr(os, "getloadavg") else None
    up = None
    try:
        if OS == "linux":
            up = float(open("/proc/uptime", encoding="utf-8").read().split()[0])
        elif OS == "darwin":
            m = re.search(r"sec = (\d+)", _sysctl_n("kern.boottime"))
            up = time.time() - int(m.group(1)) if m else None
        else:
            import ctypes
            ctypes.windll.kernel32.GetTickCount64.restype = ctypes.c_ulonglong
            up = ctypes.windll.kernel32.GetTickCount64() / 1000.0
    except Exception:  # noqa: BLE001
        pass
    return load, up


_CPU_PREV = {}


def _cpu_times():
    """整機累計的(閒置, 總計)時間；macOS沒有便宜的讀法，回None。"""
    if OS == "linux":
        f = (load_text("/proc/stat") or "").split("\n", 1)[0].split()
        if f[:1] != ["cpu"] or len(f) < 5:
            return None
        v = [int(x) for x in f[1:9]]
        return v[3] + (v[4] if len(v) > 4 else 0), sum(v)
    if OS == "windows":
        import ctypes
        idle, kern, user = ctypes.c_ulonglong(), ctypes.c_ulonglong(), ctypes.c_ulonglong()
        if not ctypes.windll.kernel32.GetSystemTimes(ctypes.byref(idle), ctypes.byref(kern), ctypes.byref(user)):
            return None
        return idle.value, kern.value + user.value      # 核心時間本來就含閒置
    return None


def cpu_usage():
    """整機CPU使用率（%）。Linux與Windows跟上一次讀到的累計時間相減；第一次沒有前一筆，先隔0.25秒取一次。
    macOS用ps把各行程的%cpu加總再除以核心數（ps給的是近期的衰減平均，比瞬間值平滑）。"""
    if OS == "darwin":
        rc, out, _ = sh(["ps", "-A", "-o", "%cpu="], timeout=5)
        if rc != 0:
            return None
        total = sum(float(x) for x in out.split() if re.fullmatch(r"[\d.]+", x))
        return round(min(100.0, total / (os.cpu_count() or 1)), 1)
    t = _cpu_times()
    if not t:
        return None
    prev = _CPU_PREV.get("t")
    if not prev or t[1] <= prev[1]:
        time.sleep(0.25)
        prev, t = t, _cpu_times()
        if not t or t[1] <= prev[1]:
            return None
    _CPU_PREV["t"] = t
    return round(max(0.0, min(100.0, 100 * (1 - (t[0] - prev[0]) / (t[1] - prev[1])))), 1)


# 焊在板上的統一記憶體：型號就決定了記憶體種類，Linux讀不到dmidecode（要root）時照這張表
SOLDERED_MEM = (("Radeon 8060S", "LPDDR5X"), ("Radeon 8050S", "LPDDR5X"), ("GB10", "LPDDR5X"),
                ("Thor", "LPDDR5X"), ("Orin", "LPDDR5"))
SMBIOS_MEM = {20: "DDR", 21: "DDR2", 24: "DDR3", 26: "DDR4", 27: "LPDDR", 28: "LPDDR2", 29: "LPDDR3",
              30: "LPDDR4", 34: "DDR5", 35: "LPDDR5"}
_MEM_KIND = {"started": False, "val": None}


def _probe_mem_kind():
    kind, speed = None, None
    if OS == "darwin":
        rc, out, _ = sh(["system_profiler", "SPMemoryDataType", "-json"], timeout=20)
        items = []
        if rc == 0:
            try:
                items = json.loads(out).get("SPMemoryDataType") or []
            except ValueError:
                pass
        for it in items:
            kind = kind or it.get("dimm_type") or next((d.get("dimm_type") for d in it.get("_items") or [] if d.get("dimm_type")), None)
    elif OS == "windows":
        rc, out, _ = sh(["powershell", "-NoProfile", "-Command",
                         "Get-CimInstance Win32_PhysicalMemory | Select-Object -First 1 SMBIOSMemoryType,ConfiguredClockSpeed | ConvertTo-Json"],
                        timeout=20)
        try:
            d = json.loads(out) if rc == 0 and out.strip() else {}
        except ValueError:
            d = {}
        kind = SMBIOS_MEM.get(int(d.get("SMBIOSMemoryType") or 0))
        speed = int(d.get("ConfiguredClockSpeed") or 0) or None
    else:
        rc, out, _ = sh(["dmidecode", "-t", "17"], timeout=10)
        if rc == 0:
            m = re.search(r"^\s*Type:\s*((?:LP)?DDR\d\w*)", out, re.M)
            kind = m.group(1) if m else None
            s = re.search(r"Configured Memory Speed:\s*(\d+)\s*MT/s", out)
            speed = int(s.group(1)) if s else None
    if not kind:
        hay = f"{_chip_probe().get('gpu') or ''} {cpu_name()}"
        kind = next((k for name, k in SOLDERED_MEM if name.lower() in hay.lower()), None)
    return f"{kind}-{speed}" if kind and speed else kind


def mem_kind():
    """記憶體種類（DDR5-5600、LPDDR5X…）。查法都要跑系統工具、要好幾秒，背景查一次快取起來；查好之前回None。"""
    if not _MEM_KIND["started"]:
        _MEM_KIND["started"] = True

        def run():
            try:
                _MEM_KIND["val"] = _probe_mem_kind()
            except Exception:  # noqa: BLE001  # 查不到就不顯示，不影響其他狀態
                _MEM_KIND["val"] = None
        threading.Thread(target=run, daemon=True).start()
    return _MEM_KIND["val"]


_PROC_CPU = {}


def proc_cpu_seconds(pid):
    """這個行程累計用了多少CPU秒（使用者＋核心）。拿不到回None。"""
    if not pid:
        return None
    if OS == "linux":
        text = load_text(f"/proc/{int(pid)}/stat") or ""
        f = text.rsplit(")", 1)[-1].split()
        if len(f) < 13:
            return None
        return (int(f[11]) + int(f[12])) / (os.sysconf("SC_CLK_TCK") or 100)
    if OS == "windows":
        import ctypes
        h = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))      # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return None
        try:
            t = [ctypes.c_ulonglong() for _ in range(4)]
            if not ctypes.windll.kernel32.GetProcessTimes(h, *[ctypes.byref(x) for x in t]):
                return None
            return (t[2].value + t[3].value) / 1e7                         # 100奈秒為單位：核心＋使用者
        finally:
            ctypes.windll.kernel32.CloseHandle(h)
    _, out, _ = sh(["ps", "-o", "cputime=", "-p", str(int(pid))], timeout=5)
    return cputime_seconds(out.strip())


def cputime_seconds(text):
    """ps的cputime（「1:02.50」、「1:02:03」、「2-03:04:05」）→ 秒。"""
    m = re.fullmatch(r"(?:(\d+)-)?(?:(\d+):)?(\d+):(\d+(?:\.\d+)?)", text or "")
    if not m:
        return None
    d, h, mi, se = m.groups()
    return int(d or 0) * 86400 + int(h or 0) * 3600 + int(mi) * 60 + float(se)


def cpu_pct(prev, cur, cores):
    """兩次取樣(CPU秒, 牆上時間) → 占整台CPU的百分比（跟工作管理員一樣，多核心加起來是100%）。"""
    if not prev or not cur or prev[0] is None or cur[0] is None or cur[1] <= prev[1]:
        return None
    return round(max(0.0, min(100.0, 100.0 * (cur[0] - prev[0]) / (cur[1] - prev[1]) / max(1, cores or 1))), 1)


def proc_cpu_pct(pid):
    """跟上一次查這個行程時相比的CPU使用率；第一次查還沒有前一筆，回None（監測頁每2秒查一次，下一輪就有）。"""
    now = (proc_cpu_seconds(pid), time.monotonic())
    prev = _PROC_CPU.get(pid)
    _PROC_CPU[pid] = now
    return cpu_pct(prev, now, os.cpu_count())


def gpu_why(g, os_name=None, smi=None):
    """這張卡的使用率為什麼讀不到：講人話，不只寫「—」。"""
    os_name = os_name or OS
    name = (g.get("name") or "").lower()
    if g.get("manual"):
        return "這張是在這台的設定手動指定的，讀不到即時使用率"
    if g.get("vendor") == "intel" or "intel" in name:
        return ("Windows還沒回報這張Intel顯示卡的使用率，過幾秒會出現；一直沒有就更新顯示卡驅動" if os_name == "windows"
                else "還讀不到Intel顯示卡的使用率：現在沒有模型在用它，或系統核心太舊")
    if os_name == "darwin":
        return "這版macOS沒有回報GPU使用率"
    if os_name == "windows" and "nvidia" not in name:
        return "Windows還沒回報這張卡的使用率，過幾秒會出現；一直沒有就更新顯示卡驅動"
    if os_name == "linux" and "amd" in name:
        return ("讀gpu_busy_percent的權限不足" if smi == "denied"
                else "驅動沒有提供gpu_busy_percent（較舊的核心或驅動）")
    return "nvidia-smi對這張卡回報N/A（驅動或這張卡不提供）"


def gpu_note(gpus, override=None, smi_path=None, smi_cards=None, preferred=None):
    """一張顯示卡都沒讀到時，說明是哪一種情況。"""
    if gpus:
        return None
    if override == "cpu":
        return "這台設成只用CPU，不讀顯示卡"
    if preferred:
        return f"{preferred['name']}：{preferred['why']}"
    if smi_path and not smi_cards:
        return "有nvidia-smi但讀不到卡：NVIDIA驅動可能沒載入，或代理的帳號沒有權限"
    return "沒有偵測到顯示卡：找不到nvidia-smi，也讀不到AMD／Intel的驅動資訊；有顯示卡的話到這台的設定手動指定"


def _amd_busy_denied():
    for f in glob.glob("/sys/class/drm/card*/device/gpu_busy_percent"):
        if not os.access(f, os.R_OK):
            return True
    return False


def live_stats():
    """監測頁與執行頁每2秒要的數字。只讀：不重算池子、不量速度，比/state輕很多。"""
    reg = registry()
    gpus = probe_gpus()
    if OS == "windows" and gpus and gpus[0].get("use") is None and not probe_nvidia():
        gpus[0]["use"] = win_gpu_use()
    elif any(g.get("pdev") for g in gpus):
        use = intel_gpu_use()
        for g in gpus:
            g["use"] = use.get(g.get("pdev"))
    ms = mem_stats()
    slots = []
    for s in reg["slots"]:
        if not s.get("unit"):
            continue
        state = unit_state(s["unit"])
        busy = state in ("active", "activating")
        pid = _unit_pid(s["unit"]) if busy else None
        raw = load_json(s["config"], None) if busy and s.get("kind") == "llama" and s.get("config") else None
        slots.append({"active": llama_active(raw["port"], llama_key(raw)) if raw and raw.get("port") else None, "id": s["id"], "role": s.get("role"), "model": s.get("model"), "state": state, "busy": busy,
                      "ram_gib": unit_rss_gib(s["unit"]) if busy else 0.0, "cpu_pct": proc_cpu_pct(pid) if pid else None})
    smi = "denied" if OS == "linux" and _amd_busy_denied() else None
    return {
        "ts": time.time(),
        "cpu": {"usage": cpu_usage(), "cores": os.cpu_count(), "name": cpu_name() or None,
                "load": os.getloadavg()[0] if hasattr(os, "getloadavg") else None},
        "ram": {"total_gib": round(ms["total"] / GIB, 1), "used_gib": round((ms["total"] - ms["avail"]) / GIB, 1),
                "kind": mem_kind()},
        "gpus": [{"id": g.get("id"), "name": g.get("name"), "use": g.get("use"), "temp": g.get("temp"), "power": g.get("power"),
                  "total_gib": round((g.get("vram_total") or 0) / GIB, 1), "used_gib": round((g.get("vram_used") or 0) / GIB, 1),
                  "why": gpu_why(g, smi=smi) if g.get("use") is None else None}
                 for g in gpus],
        "gpu_note": gpu_note(gpus, gpu_override(), shutil.which("nvidia-smi"), bool(probe_nvidia()) if not gpus else None,
                             cpu_preferred() if not gpus else None),
        "slots": slots,
    }


def disk_free(path):
    """(剩餘, 總量) GiB。os.statvfs Windows 沒有，用 shutil.disk_usage。"""
    du = shutil.disk_usage(path)
    return round(du.free / GIB, 1), round(du.total / GIB, 1)


def ram_pool():
    m = mem_stats()
    return {"total_gib": round(m["total"] / GIB, 1), "free_gib": round(m["avail"] / GIB, 1),
            "used_gib": round((m["total"] - m["avail"]) / GIB, 1)}


def swap_pool():
    m = mem_stats()
    return {"total_gib": round(m["swap_total"] / GIB, 1), "used_gib": round((m["swap_total"] - m["swap_free"]) / GIB, 1)}


def probe_nvidia():
    rc, out, _ = sh(["nvidia-smi", "--query-gpu=index,name,temperature.gpu,power.draw,utilization.gpu,"
                     "memory.total,memory.used", "--format=csv,noheader,nounits"], timeout=15)
    if rc != 0 or not out:
        return None
    gpus = []
    for line in out.splitlines():
        f = [x.strip() for x in line.split(",")]
        if len(f) < 7:
            continue
        def num(x):
            try:
                return float(x)
            except ValueError:
                return None
        gpus.append({
            "id": f[0], "name": f[1], "temp": num(f[2]), "power": num(f[3]),
            "use": num(f[4]),
            "vram_total": (num(f[5]) or 0) * 1024 * 1024,
            "vram_used": (num(f[6]) or 0) * 1024 * 1024,
        })
    return gpus or None


def probe_amd_sysfs(base=None):
    """ROCm 的 rocm-smi 偏慢，直接讀 sysfs 便宜很多。"""
    gpus = []
    base = base or "/sys/class/drm"
    if not os.path.isdir(base):
        return None
    for card in sorted(os.listdir(base)):
        if not re.fullmatch(r"card\d+", card):
            continue
        dev = os.path.join(base, card, "device")
        vt = os.path.join(dev, "mem_info_vram_total")
        vu = os.path.join(dev, "mem_info_vram_used")
        if not (os.path.exists(vt) and os.path.exists(vu)):
            continue
        def rd(p, cast=int, default=None):
            try:
                return cast(open(p, encoding="utf-8").read().strip())
            except Exception:  # noqa: BLE001
                return default
        temp = power = use = None
        hw = os.path.join(dev, "hwmon")
        if os.path.isdir(hw):
            for h in os.listdir(hw):
                t = rd(os.path.join(hw, h, "temp1_input"), int)
                if t:
                    temp = round(t / 1000.0, 1)
                p = rd(os.path.join(hw, h, "power1_average"), int) or rd(os.path.join(hw, h, "power1_input"), int)   # 較新的核心改叫 power1_input
                if p:
                    power = round(p / 1_000_000.0, 1)
        use = rd(os.path.join(dev, "gpu_busy_percent"), float)
        product = rd(os.path.join(dev, "product_name"), str, "")       # 伺服器卡的 FRU 會寫型號，消費級卡多半沒有
        name = (product if product.upper().startswith("AMD") else f"AMD {product}") if product else "AMD GPU"
        gpus.append({
            "id": card.replace("card", ""), "name": name, "temp": temp,
            "power": power, "use": use,
            "vram_total": rd(vt, int, 0), "vram_used": rd(vu, int, 0),
        })
    return gpus or None


def probe_intel_sysfs(base=None):
    """Linux 的 Intel 顯示卡（llama.cpp 走 Vulkan）。Arc 獨立顯示卡的顯存讀 sysfs（xe 驅動在 tile0、i915 在卡的資料夾）；
    讀不到顯存的當成內建顯示晶片（跟系統共用記憶體）。已用量沒有便宜又可靠的讀法，記 0。"""
    base = base or "/sys/class/drm"
    if OS != "linux" or not os.path.isdir(base):
        return None
    gpus = []
    for card in sorted(os.listdir(base)):
        if not re.fullmatch(r"card\d+", card):
            continue
        dev = os.path.join(base, card, "device")
        if (load_text(os.path.join(dev, "vendor")) or "").strip() != "0x8086" \
                or not (load_text(os.path.join(dev, "class")) or "").strip().startswith("0x03"):
            continue
        vram = 0
        for f in (os.path.join(dev, "tile0", "physical_vram_size_bytes"), os.path.join(base, card, "lmem_total_bytes")):
            v = (load_text(f) or "").strip()
            if v.isdigit() and int(v) > 0:
                vram = int(v)
                break
        gpus.append({"id": card[4:], "name": "Intel Arc 顯示卡" if vram else "Intel 內建顯示晶片", "temp": None, "power": None,
                     "use": None, "vram_total": vram, "vram_used": 0, "vendor": "intel", "pdev": os.path.basename(os.path.realpath(dev))})
    return gpus or None


def apple_gpu_limit(total):
    """Apple Silicon 的 GPU 最多能用多少統一記憶體（Metal 的 recommendedMaxWorkingSetSize）。
    管理者用 sysctl iogpu.wired_limit_mb 調過就照那個；沒調過是系統預設：36 GB 以下約 2/3，以上約 3/4。"""
    lim = int(_sysctl_n("iogpu.wired_limit_mb") or 0)
    if lim:
        return lim * 1024 * 1024
    return int(total * (0.75 if total > 36 * GIB else 2 / 3))


@functools.lru_cache(maxsize=1)
def metal_ok():
    """這個行程拿不拿得到 Metal 裝置。大量部署裝成 LaunchDaemon（背景服務、沒有登入工作階段）時可能拿不到，
    那時 llama.cpp 只能用 CPU 跑：GPU 就不列，免得准入照 GPU 的上限算，機器頁也照實標出來。"""
    try:
        import ctypes
        ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")   # 少了它，部分版本拿不到裝置
        f = ctypes.CDLL("/System/Library/Frameworks/Metal.framework/Metal").MTLCreateSystemDefaultDevice
        f.restype = ctypes.c_void_p
        return bool(f())
    except (OSError, AttributeError):
        return False


def probe_apple():
    """Apple Silicon：一顆晶片、一個統一記憶體池。GPU 已用量讀 IOAccelerator 的統計（ioreg）。"""
    if OS != "darwin" or platform_machine() != "arm64" or not metal_ok():
        return None
    total = int(_sysctl_n("hw.memsize") or 0)
    _, out, _ = sh(["ioreg", "-r", "-d", "1", "-w", "0", "-c", "IOAccelerator"], timeout=10)
    used = re.search(r'"In use system memory"=(\d+)', out)
    use = re.search(r'"Device Utilization %"=(\d+)', out)
    return [{"id": "0", "name": _sysctl_n("machdep.cpu.brand_string") + " GPU", "temp": None, "power": None,
             "use": float(use.group(1)) if use else None,
             "vram_total": apple_gpu_limit(total), "vram_used": int(used.group(1)) if used else 0}]


def parse_mac_displays(text):
    """system_profiler 的顯示卡清單 → [{"name", "vendor", "vram_gib"}…]。"""
    out = []
    for d in (json.loads(text or "{}").get("SPDisplaysDataType") or []):
        name, maker = str(d.get("sppci_model") or d.get("_name") or ""), str(d.get("spdisplays_vendor") or d.get("sppci_vendor") or "")
        m = re.match(r"([\d.]+)\s*(GB|MB)", str(d.get("spdisplays_vram") or d.get("spdisplays_vram_shared") or ""))
        vendor = next((v for v in GPU_VENDORS if v in f"{name} {maker}".lower()), None)
        if name and vendor and m:
            out.append({"name": name, "vendor": vendor, "vram_gib": round(float(m.group(1)) / (1 if m.group(2) == "GB" else 1024), 1)})
    return out


@functools.lru_cache(maxsize=1)
def mac_displays():
    """Intel Mac 有哪些顯示卡可以指定；Apple晶片會自動用，不必選。"""
    if OS != "darwin" or platform_machine() == "arm64":
        return []
    _, out, _ = sh(["system_profiler", "SPDisplaysDataType", "-json"], timeout=30)
    try:
        return parse_mac_displays(out)
    except ValueError:
        return []


def platform_machine():
    import platform
    return platform.machine().lower()


GPU_CLASS = r"SYSTEM\CurrentControlSet\Control\Class\{4d36e968-e325-11ce-bfc1-08002be10318}"


def win_display_adapters():
    """登錄檔裡的顯示卡：[(名稱, 專用記憶體位元組)…]；內顯常讀不到專用記憶體，記 0。"""
    if OS != "windows":
        return []
    import winreg
    found = []
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, GPU_CLASS) as cls:
            for i in range(64):
                try:
                    sub = winreg.EnumKey(cls, i)
                except OSError:
                    break
                if not sub.isdigit():
                    continue
                try:
                    with winreg.OpenKey(cls, sub) as k:
                        name = str(winreg.QueryValueEx(k, "DriverDesc")[0])
                        mem = 0
                        for key in ("HardwareInformation.qwMemorySize", "HardwareInformation.MemorySize"):
                            try:
                                raw = winreg.QueryValueEx(k, key)[0]
                            except OSError:
                                continue
                            mem = int.from_bytes(raw, "little") if isinstance(raw, bytes) else int(raw)
                            break
                except OSError:
                    continue
                found.append((name, mem))
    except OSError:
        return []
    return found


def probe_win_adapters():
    """Windows 的 AMD／Intel 顯示卡（NVIDIA 交給 nvidia-smi）：名稱與專用記憶體讀登錄檔，
    已用量讀效能計數器 GPU Adapter Memory（typeperf，Windows 內建）。AI 395 在 BIOS 切給 GPU 的那塊就是專用記憶體。"""
    cards = [{"id": str(i), "name": name, "temp": None, "power": None, "use": None, "vram_total": mem, "vram_used": 0}
             for i, (name, mem) in enumerate((n, m) for n, m in win_display_adapters()
                                             if m and re.search(r"AMD|Radeon|Intel|Arc", n, re.I))]
    if cards:
        cards[0]["vram_used"] = _win_gpu_used()
    return cards or None


def cpu_preferred():
    """有顯示晶片、但模型該用 CPU 跑的機器：{"name", "why"}；其他回 None。
    高通 Adreno 的 Vulkan 驅動會讓 llama.cpp 卡死或算出亂碼，不能照 AMD／Intel 那樣自動換成 Vulkan 版。"""
    if OS != "windows" or platform_machine() not in ("arm64", "aarch64"):
        return None
    name = next((n for n, _ in win_display_adapters() if "adreno" in n.lower()), None)
    if not name or probe_nvidia() or probe_win_adapters():
        return None
    name = re.sub(r"\s+", " ", re.sub(r"\((?:TM|R)\)|[™®]", "", name, flags=re.I)).strip()
    return {"name": name, "why": ("這台用CPU跑模型比較快，已自動使用CPU" if "Adreno X1" in name
                                  else "這款顯示晶片目前跑模型會出錯，已自動使用CPU")}


ACCELS = {"cuda": "CUDA", "vulkan": "Vulkan"}


def accel(machine=None):
    """管理者指定的加速方式（cuda、vulkan）；沒指定回None，由xConsole照顯示卡挑。"""
    try:
        got = (machine or registry()["machine"]).get("accel")
    except Exception:  # noqa: BLE001  # 登錄檔壞掉時照自動，不擋引擎挑選
        return None
    return got if got in ACCELS else None


def set_accel(want):
    """推理引擎用哪一種加速：auto、cuda、vulkan、cpu。只用CPU沿用「這台的設定」那一項，不另存一份。"""
    if want not in ("auto", "cpu", *ACCELS):
        return 400, {"error": "加速方式只能是auto、cuda、vulkan、cpu"}
    with REG_LOCK:
        r = registry()
        m = r["machine"]
        if want == "cpu":
            m["gpu_override"] = "cpu"
        elif m.get("gpu_override") == "cpu":
            m.pop("gpu_override")
        m.pop("accel", None)
        if want in ACCELS:
            m["accel"] = want
        save_json(REGISTRY, r)
    return 200, {"ok": True}


def accel_choices():
    """這台能自己選哪幾種加速；只有一條路可走的機器（Mac、高通）回空清單，畫面不出現這一項。"""
    return [] if OS == "darwin" or cpu_preferred() else ["auto", *ACCELS, "cpu"]


def cpu_only_machine(machine):
    """這台的模型是不是只用 CPU 跑：管理者指定的，或顯示晶片不適合跑模型的。"""
    return machine.get("gpu_override") == "cpu" or cpu_preferred() is not None


_TYPEPERF = {"at": 0.0, "val": 0, "busy": False}
_TYPEPERF_LOCK = threading.Lock()


def _typeperf_read():
    _, out, _ = sh(["typeperf", r"\GPU Adapter Memory(*)\Dedicated Usage", "-sc", "1"], timeout=15)
    rows = [ln for ln in out.splitlines() if ln.startswith('"') and "/" in ln[:15]]
    val = 0
    if rows:
        vals = [float(x.strip('"')) for x in rows[-1].split(",")[1:] if re.fullmatch(r'"[\d.]+"', x.strip())]
        val = int(max(vals)) if vals else 0                         # 計數器以 LUID 命名對不回登錄檔，取最大那張
    return val


def parse_typeperf_sum(out):
    """typeperf -sc 1 的最後一列：各欄數值加總（位元組）；讀不到回 0。"""
    rows = [ln for ln in out.splitlines() if ln.startswith('"') and "/" in ln[:15]]
    if not rows:
        return 0.0
    return sum(float(x.strip().strip('"')) for x in rows[-1].split(",")[1:] if re.fullmatch(r'"[\d.]+"', x.strip()))


def win_gpu_proc_gib(pid):
    """這個行程在GPU上用了多少（專用＋共用，GiB）。內顯的模型大多放在共用的系統記憶體，只看專用會少算很多。"""
    paths = [rf"\GPU Process Memory(pid_{int(pid)}_*)\{k} Usage" for k in ("Shared", "Dedicated")]
    _, out, _ = sh(["typeperf", *paths, "-sc", "1"], timeout=15)
    return parse_typeperf_sum(out) / GIB


def parse_gpu_engine(out):
    """typeperf 的 GPU Engine 使用率：同一個引擎把各行程加起來，再取最忙的那個（工作管理員也是這樣算）；讀不到回None。"""
    rows = [r for r in csv.reader(io.StringIO(out)) if len(r) > 1]
    head = next((r for r in rows if "GPU Engine(" in r[1]), None)
    if not head or rows[-1] is head:
        return None
    total = {}
    for name, v in zip(head[1:], rows[-1][1:]):
        m = re.search(r"pid_\d+_(luid_\w+?_phys_\d+_eng_\d+)_", name)
        if m and re.fullmatch(r"[\d.]+", v.strip()):
            total[m.group(1)] = total.get(m.group(1), 0.0) + float(v)
    return round(min(100.0, max(total.values())), 1) if total else None


_WIN_GPU_USE = {"at": 0.0, "val": None, "busy": False}


def _win_gpu_use_read():
    try:
        _, out, _ = sh(["typeperf", r"\GPU Engine(*)\Utilization Percentage", "-sc", "1"], timeout=15)
        _WIN_GPU_USE.update(at=time.time(), val=parse_gpu_engine(out))
    finally:
        _WIN_GPU_USE["busy"] = False


def win_gpu_use():
    """Windows 的 AMD／Intel 顯示卡使用率。typeperf 起一次要一兩秒，所以在背景讀，先回上一次的數字。"""
    with _TYPEPERF_LOCK:
        if not _WIN_GPU_USE["busy"] and time.time() - _WIN_GPU_USE["at"] > 4:
            _WIN_GPU_USE["busy"] = True
            threading.Thread(target=_win_gpu_use_read, daemon=True).start()
    return _WIN_GPU_USE["val"]


def parse_fdinfo(text):
    """Linux 核心給每個顯示卡使用者的用量：(PCI位址, 使用者編號, {引擎: (已忙, 同種引擎數[, 總刻度])})；不是顯示卡回None。
    i915 記忙碌的奈秒；xe 記忙碌刻度，要跟總刻度相比。"""
    kv = dict(ln.split(":", 1) for ln in text.splitlines() if ":" in ln)
    kv = {k.strip(): v.strip() for k, v in kv.items()}
    if kv.get("drm-driver") not in ("i915", "xe") or not kv.get("drm-pdev"):
        return None
    num = {k: int(m.group(1)) for k, v in kv.items() if (m := re.match(r"(\d+)", v))}
    eng = {k[11:]: (v, num.get("drm-engine-capacity-" + k[11:], 1)) for k, v in num.items()
           if k.startswith("drm-engine-") and not k.startswith("drm-engine-capacity-")}
    eng.update({k[11:]: (v, num.get("drm-engine-capacity-" + k[11:], 1), num["drm-total-cycles-" + k[11:]]) for k, v in num.items()
                if k.startswith("drm-cycles-") and "drm-total-cycles-" + k[11:] in num})
    return kv["drm-pdev"], kv.get("drm-client-id") or "0", eng


def fdinfo_pct(prev, cur, dt):
    """兩次讀到的用量相減，換成最忙那種引擎的使用率；沒有前一筆回None。"""
    busy = {}
    for client, engines in cur.items():
        for name, now in engines.items():
            old = (prev.get(client) or {}).get(name)
            if not old or dt <= 0:
                continue
            span = now[2] - old[2] if len(now) > 2 else dt * 1e9
            if span > 0:
                busy[name] = busy.get(name, 0.0) + 100.0 * max(0, now[0] - old[0]) / span / max(1, now[1])
    return round(min(100.0, max(busy.values())), 1) if busy else None


_FDINFO = {"at": 0.0, "val": {}}


def intel_gpu_use():
    """Linux 的 Intel 顯示卡使用率 {PCI位址: 百分比}：加總這個帳號底下用到顯示卡的行程（模型服務都是這個帳號起的）。"""
    cur = {}
    for fd in glob.glob("/proc/[0-9]*/fd/*"):
        try:
            if os.readlink(fd).startswith("/dev/dri/"):
                with open(fd.replace("/fd/", "/fdinfo/"), encoding="utf-8") as fh:
                    got = parse_fdinfo(fh.read())
                if got:
                    cur.setdefault(got[0], {})[got[1]] = got[2]
        except OSError:
            continue
    now = time.monotonic()
    prev, dt = _FDINFO["val"], now - _FDINFO["at"]
    _FDINFO.update(at=now, val=cur)
    return {dev: fdinfo_pct(prev.get(dev) or {}, clients, dt) for dev, clients in cur.items()}


def llama_active(port, key=""):
    """llama-server 現在同時在回幾個請求：{"busy", "slots"}；這一版不回報就回None。"""
    st, rows, _ = _http_json(f"http://127.0.0.1:{int(port)}/slots", key=key, timeout=1.5)
    if st != 200 or not isinstance(rows, list) or not all(isinstance(x, dict) and "is_processing" in x for x in rows):
        return None
    return {"busy": sum(bool(x["is_processing"]) for x in rows), "slots": len(rows)}


def _typeperf_refresh():
    try:
        val = _typeperf_read()
        _TYPEPERF.update(at=time.time(), val=val)
    finally:
        _TYPEPERF["busy"] = False


def _win_gpu_used():
    """GPU 專用記憶體已用量。typeperf 起一次要 2 秒，頁面每次載入都會問：
    過期了先回上一次的數字、在背景重查（不讓使用者等）；只有從來沒查過的第一次要等。"""
    if not _TYPEPERF["at"]:
        _TYPEPERF.update(at=time.time(), val=_typeperf_read())
    elif time.time() - _TYPEPERF["at"] > 15:
        with _TYPEPERF_LOCK:
            if not _TYPEPERF["busy"]:
                _TYPEPERF["busy"] = True
                threading.Thread(target=_typeperf_refresh, daemon=True).start()
    return _TYPEPERF["val"]


def probe_gpus():
    return apply_gpu_override(probe_nvidia() or probe_amd_sysfs() or probe_intel_sysfs() or probe_apple() or probe_win_adapters() or [])


GPU_VENDORS = ("amd", "intel", "nvidia", "apple")


def gpu_override():
    """管理者在「這台的設定」手動指定的顯示卡：None＝自動偵測；"cpu"＝不用 GPU；
    {"name", "vendor", "vram_gib"}＝偵測不到或顯存讀錯時，照這張卡算。"""
    try:
        ov = registry()["machine"].get("gpu_override")
    except Exception:  # noqa: BLE001  # 登錄檔壞掉時照自動偵測，不擋硬體探測
        return None
    if isinstance(ov, dict):
        return None if cpu_preferred() else ov
    return ov if ov == "cpu" else None


def apply_gpu_override(gpus, used_bytes=None):
    ov = gpu_override()
    if ov is None:
        return gpus
    if ov == "cpu":
        return []
    used = used_bytes if used_bytes is not None else sum(g.get("vram_used") or 0 for g in gpus)
    total = float(ov["vram_gib"]) * GIB
    return [{"id": "0", "name": ov["name"], "vendor": ov["vendor"], "vram_total": total,
             "vram_used": min(used, total), "manual": True}]


def has_nvidia():
    """這台真的有 NVIDIA 卡：nvidia-smi 要回報得出卡。只看裝了 nvidia-smi 不準——
    .26（AMD AI 395）裝了 nvidia-smi 卻沒有 NVIDIA 驅動，以前因此被當成 NVIDIA 機器（綁卡、編譯都會走錯路）。"""
    return bool(probe_nvidia())


# ---- 多卡：欄位綁哪幾張卡
# 卡號一律用 probe_gpus() 的 id：NVIDIA 是 nvidia-smi 的 index，AMD 是 /sys/class/drm/cardN 的 N。
# 啟動時要換成引擎看得懂的序號，對不上就拒絕啟動——綁錯卡比不綁更糟（會把別的欄位的卡吃爆）。
KFD_NODES = "/sys/class/kfd/kfd/topology/nodes"
DRM_DIR = "/sys/class/drm"


def amd_hip_order(drm=DRM_DIR, kfd=KFD_NODES):
    """drm 的 cardN → HIP 裝置序號。HIP 依 KFD 拓撲節點順序編號（跳過 CPU 節點），兩邊用 render minor 對起來。"""
    minors = []
    try:
        nodes = sorted((n for n in os.listdir(kfd) if n.isdigit()), key=int)
    except OSError:
        return {}
    for n in nodes:
        props = load_text(os.path.join(kfd, n, "properties")) or ""
        mi = re.search(r"^drm_render_minor (\d+)", props, re.M)
        simd = re.search(r"^simd_count (\d+)", props, re.M)
        if mi and simd and int(simd.group(1)) > 0 and int(mi.group(1)) > 0:
            minors.append(int(mi.group(1)))
    order = {}
    for card in os.listdir(drm) if os.path.isdir(drm) else []:
        if not re.fullmatch(r"card\d+", card):
            continue
        rd = glob.glob(os.path.join(drm, card, "device", "drm", "renderD*"))
        if rd:
            minor = int(os.path.basename(rd[0])[len("renderD"):])
            if minor in minors:
                order[card[4:]] = minors.index(minor)
    return order


def visible_env(gpu_ids, nvidia=None):
    """綁卡的環境變數。沒綁（None 或空）就不設，引擎看得到全部卡。"""
    ids = [str(x) for x in gpu_ids or []]
    if not ids:
        return {}
    if nvidia is None:
        nvidia = has_nvidia()
    if nvidia:
        # CUDA 預設把最快的卡排第一，跟 nvidia-smi 的編號不同；照 PCI 匯流排排才對得上
        return {"CUDA_DEVICE_ORDER": "PCI_BUS_ID", "CUDA_VISIBLE_DEVICES": ",".join(ids)}
    order = amd_hip_order()
    miss = [i for i in ids if i not in order]
    if miss:
        raise ValueError(f"對不到這些卡的 HIP 序號：{', '.join(miss)}")
    return {"HIP_VISIBLE_DEVICES": ",".join(str(order[i]) for i in ids)}


def pick_gpus(want, cards):
    """檢查要綁的卡。回 (卡號清單或 None, 錯誤)。None＝自動（全部）；全選也當成自動，登錄檔不留多餘的綁定。"""
    if want is None:
        return None, None
    if not isinstance(want, list):
        return None, "gpus 要是卡號清單"
    have = [str(c["id"]) for c in cards]
    ids = list(dict.fromkeys(str(x) for x in want))
    bad = [i for i in ids if i not in have]
    if bad:
        return None, f"這台沒有這些卡：{', '.join(bad)}（偵測到 {', '.join(have) or '沒有卡'}）"
    if not ids or sorted(ids) == sorted(have):
        return None, None
    return sorted(ids, key=have.index), None


def card_split(gib, gpu_ids, cards):
    """把一個欄位的顯存用量攤到它用的每張卡：綁卡的照綁的卡，沒綁的攤到全部卡；照卡的大小比例分（llama.cpp 預設也是這樣分層）。"""
    ids = {str(x) for x in gpu_ids or []}
    sel = [c for c in cards if not ids or str(c["id"]) in ids]
    tot = sum(c["total_gib"] for c in sel) or 1
    return {str(c["id"]): float(gib or 0) * c["total_gib"] / tot for c in sel}


# 連本機（模型服務、node_agent）一律不走代理：macOS 的 urllib 會讀系統的代理設定，連 127.0.0.1 也送去代理，
# 結果健康檢查永遠不通（GitHub 的 macOS 主機就是這樣）。
LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def hardware():
    """硬體量測，套上管理者手動指定的顯示卡（偵測錯時的補救）。"""
    hw = _hardware_raw()
    if gpu_override() is None:
        return hw
    g = dict(hw.get("gpu") or {})
    cards = apply_gpu_override(g.get("gpus") or [], g.get("vram_used"))
    g.update(count=len(cards), gpus=cards, vram_total=sum(c["vram_total"] for c in cards),
             vram_used=sum(c["vram_used"] for c in cards))
    return {**hw, "gpu": g, "gpu_manual": True}


_PORT_SEEN = {}


def _port_open(url, ttl=60):
    """本機那個埠有沒有人在聽：先用 0.3 秒試連，沒有就記 60 秒。
    Windows 連沒人聽的本機埠不會馬上被拒絕，會重送到約 2 秒才放棄（HP 實測：每頁多等 4 秒）。"""
    u = urllib.parse.urlparse(url)
    hit = _PORT_SEEN.get(u.netloc)
    if hit and time.time() - hit[0] < ttl:
        return hit[1]
    try:
        socket.create_connection((u.hostname, u.port), timeout=0.3).close()
        ok = True
    except OSError:
        ok = False
    _PORT_SEEN[u.netloc] = (time.time(), ok)
    return ok


def _hardware_raw():
    """先用同機已在跑的 node_agent，拿不到才自己量。拿不到就老實標未知，不假裝零。"""
    for url in () if DESKTOP_AGENT else NODE_AGENTS:      # 桌面版（一般人的電腦）不會有機房的監控程式
        if not _port_open(url):
            continue
        try:
            with LOCAL.open(url, timeout=4) as resp:
                data = json.load(resp)
            if data.get("gpu") or data.get("cpu"):
                data["_source"] = url
                return data
        except Exception:  # noqa: BLE001
            continue
    gpus = probe_gpus()
    load, uptime = load_and_uptime()
    total_t = sum(g.get("vram_total") or 0 for g in gpus)
    total_u = sum(g.get("vram_used") or 0 for g in gpus)
    return {
        "_source": "self",
        "gpu": {
            "count": len(gpus), "gpus": gpus,
            "vram_total": total_t, "vram_used": total_u,
            "temp": max((g.get("temp") or 0) for g in gpus) if gpus else None,
            "power": sum(g.get("power") or 0 for g in gpus) if gpus else None,
            "use": max((g.get("use") or 0) for g in gpus) if gpus else None,
        },
        "cpu": {"load": load, "cores": os.cpu_count()},
        "ram": {"total": mem_stats()["total"]},
        "uptime": uptime,
    }


# 每產生一個 token 都要把用到的權重從記憶體讀一遍，所以速度上限看記憶體頻寬。數字是各家規格書的標稱值（GB/s）；
# 依序比對，越具體的放越前面。比不到就是未知，管理者可在「這台的設定」自己填。
BANDWIDTH_GBS = (
    ("Radeon 8060S", 256), ("Radeon 8050S", 256), ("GB10", 273), ("RTX Spark", 300), ("N1X", 300), ("AGX Thor", 273), ("Thor", 273),
    ("AGX Orin", 204.8), ("Orin NX", 102.4), ("Orin Nano", 68),
    ("B300", 8000), ("B200", 8000), ("H200", 4800), ("H100 PCIe", 2000), ("H100", 3350),
    ("A100 80GB", 2039), ("A100", 1555), ("A30", 933), ("L40S", 864), ("L40", 864), ("L4", 300),
    ("RTX PRO 6000", 1792), ("RTX PRO 4500 Blackwell Server", 800), ("RTX PRO 4500", 896), ("RTX 6000 Ada", 960), ("RTX 5090", 1792), ("RTX 5080", 960),
    ("RTX 4090", 1008), ("RTX 4080", 717), ("RTX 3090", 936), ("RTX A6000", 768),
    ("P100", 732), ("P40", 347), ("V100", 900), ("T4", 320), ("GTX 1650", 128),
    ("MI300X", 5300), ("MI250", 3277), ("MI210", 1638), ("MI100", 1229), ("MI50", 1024), ("MI60", 1024),
    ("RX 7900 XTX", 960),
    # 筆電 APU 的內顯吃系統記憶體：照雙通道 DDR5-5600 的 89.6 GB/s（LPDDR5X-7500 機種會到 120，管理者可在這台的設定改）
    ("Radeon 890M", 89.6), ("Radeon 880M", 89.6), ("Radeon 860M", 89.6), ("Radeon 840M", 89.6), ("Radeon 780M", 89.6),
    ("Radeon 760M", 89.6),
    # Intel／高通 AI PC 的內顯：記憶體焊在封裝上或板上，照各平台的 LPDDR5X 規格
    ("Arc B390", 153.6), ("Arc B370", 153.6), ("Arc 140V", 136.5), ("Arc 130V", 136.5), ("Adreno X1", 135),
)
# 表上查不到的筆電內顯（吃系統記憶體）：先照雙通道 DDR5-5600 估，不要讓推薦清單整排「速度未知」；管理者可在這台的設定改
IGPU_RX = re.compile(r"Radeon \d{3}M|Radeon 8\d{2}0S|Intel.*(?:Arc|Iris|Graphics)|Adreno", re.I)
IGPU_BW = 89.6
# AMD 獨立卡在 sysfs 只認得出「AMD GPU」：用 KFD 的 gfx 版本反查型號
AMD_GFX = {"90006": "AMD Instinct MI50／MI60", "90008": "AMD Instinct MI100", "90010": "AMD Instinct MI210／MI250",
           "90402": "AMD Instinct MI300X", "110000": "AMD Radeon RX 7900 XTX", "110501": "AMD Radeon 8060S"}


# Apple Silicon：同一型號依 GPU 核心數有兩種頻寬（例 M4 Max 32 核 410、40 核 546 GB/s）。(型號, GPU 核心數下限, GB/s)，越具體越前面
APPLE_BW = (("M4 Max", 40, 546), ("M4 Max", 0, 410), ("M3 Max", 40, 400), ("M3 Max", 0, 300), ("M3 Ultra", 0, 819),
            ("M2 Ultra", 0, 800), ("M1 Ultra", 0, 800), ("M2 Max", 0, 400), ("M1 Max", 0, 400), ("M4 Pro", 0, 273),
            ("M3 Pro", 0, 150), ("M2 Pro", 0, 200), ("M1 Pro", 0, 200), ("M5", 0, 153), ("M4", 0, 120),
            ("M3", 0, 100), ("M2", 0, 100), ("M1", 0, 68))


def apple_bandwidth(cpu, cores=None):
    if cores is None:
        _, out, _ = sh(["system_profiler", "SPDisplaysDataType"], timeout=20)
        m = re.search(r"Total Number of Cores:\s*(\d+)", out)
        cores = int(m.group(1)) if m else 0
    # 「M5」不能吃到「M5 Max」：沒列在表上的高階型號回未知，請管理者自己填，不拿基本款的數字充數
    tail = r"(?! (?:Pro|Max|Ultra)\b)"
    return next((bw for name, need, bw in APPLE_BW
                 if re.search(rf"\b{name}\b" + ("" if " " in name else tail), cpu) and cores >= need), None)


def spec_bandwidth(hay):
    """名稱 → 規格書頻寬。名稱是「MI210／MI250」這種認不出是哪一張的（同一個 gfx 版本），兩種頻寬不同就回未知，
    不拿第一個比到的充數（MI250 是 MI210 的兩倍，速度估算會整個翻倍）。"""
    def one(h):
        h = re.sub(r"\((?:TM|R)\)|[™®]", "", h, flags=re.I)       # 「AMD Radeon(TM) 890M Graphics」→「AMD Radeon 890M Graphics」
        h = re.sub(r"\s+", " ", h)
        return next((v for k, v in BANDWIDTH_GBS if k.lower() in h.lower()), None)
    vals = {one(a) for a in hay.split("／")}
    return vals.pop() if len(vals) == 1 else None


@functools.lru_cache(maxsize=1)
def _chip_probe():
    cpu = cpu_name()
    board = (load_text("/proc/device-tree/model") or "").replace("\x00", "").strip() if OS == "linux" else ""
    gpus = probe_gpus()
    names = [g["name"] for g in gpus if g.get("name") and g["name"] != "AMD GPU"]
    if not names and gpus:
        for props in glob.glob(os.path.join(KFD_NODES, "*", "properties")):
            m = re.search(r"gfx_target_version (\d+)", load_text(props) or "")
            if m and m.group(1) in AMD_GFX:
                names.append(AMD_GFX[m.group(1)])
                break
    if "Radeon" in cpu and (not names or names[0].startswith("AMD Radeon 8")):
        names = [cpu.split("w/", 1)[-1].strip()] if "w/" in cpu else names       # APU：顯示晶片寫在 CPU 型號裡
    gpu = names[0] if names else (board if "Jetson" in board else None)
    preferred = cpu_preferred()
    hay = " ".join(x for x in (gpu or (preferred or {}).get("name") or "", board) if x)
    bw = apple_bandwidth(cpu) if OS == "darwin" else spec_bandwidth(hay)
    guess = not bw and OS != "darwin" and bool(IGPU_RX.search(re.sub(r"\((?:TM|R)\)|[™®]", "", hay)))
    sug, why = suggest_memory_model(gpus)
    return {"cpu": cpu or None, "cores": os.cpu_count(), "board": board or None, "gpu": gpu,
            "gpu_count": len(gpus), "bandwidth_spec_gbs": IGPU_BW if guess else bw, "bandwidth_guess": guess,
            "suggest": sug, "suggest_why": why, "cpu_preferred": preferred}


def chip(machine=None):
    """這台是什麼晶片、記憶體頻寬多少（推薦清單估速度用）。管理者在網頁上填的值優先於規格表。"""
    machine = machine if machine is not None else registry()["machine"]
    c = dict(_chip_probe())
    own = machine.get("bandwidth_gbs")
    c["bandwidth_gbs"] = own or c["bandwidth_spec_gbs"]
    c["bandwidth_src"] = ("管理者設定" if own else "估計值（筆電內顯，照雙通道DDR5-5600）" if c.get("bandwidth_guess")
                          else "規格書標稱值" if c["bandwidth_spec_gbs"] else None)
    c["ram_bandwidth_gbs"] = machine.get("ram_bandwidth_gbs")
    c["os"] = OS
    # 依這台實測校正的速度倍數（record_speed 算的）：推薦清單與預估速度都乘上它
    c["speed_factor"] = machine.get("speed_factor")
    c["speed_factor_n"] = machine.get("speed_factor_n") or 0
    c["speed_fit"] = machine.get("speed_fit")
    return c


def temps():
    """主機板／硬碟／網卡這類溫度，從 hwmon 掃；掃不到就不列，不要編。"""
    out, base = [], "/sys/class/hwmon"
    if not os.path.isdir(base):
        return out
    for entry in sorted(os.listdir(base)):
        d = os.path.join(base, entry)
        try:
            name = open(os.path.join(d, "name"), encoding="utf-8").read().strip()
        except Exception:  # noqa: BLE001
            continue
        for f in sorted(os.listdir(d)):
            if not re.fullmatch(r"temp\d+_input", f):
                continue
            try:
                val = int(open(os.path.join(d, f), encoding="utf-8").read().strip()) / 1000.0
            except Exception:  # noqa: BLE001
                continue
            if not 0 < val < 150:
                continue
            label = ""
            lf = os.path.join(d, f.replace("_input", "_label"))
            if os.path.exists(lf):
                try:
                    label = open(lf, encoding="utf-8").read().strip()
                except Exception:  # noqa: BLE001
                    label = ""
            if not label or re.fullmatch(r"temp\d+_input", label):
                label = name          # temp1_input 這種對人沒意義，改用感測器名稱
            out.append({"source": name, "label": label, "celsius": round(val, 1)})
    return out


def gpu_clock():
    base = "/sys/class/drm"
    if os.path.isdir(base):
        for card in sorted(os.listdir(base)):
            p = f"{base}/{card}/device/pp_dpm_sclk"
            if not os.path.exists(p):
                continue
            try:
                lines = open(p, encoding="utf-8").read().strip().splitlines()
            except Exception:  # noqa: BLE001
                continue
            cur = mx = None
            for line in lines:
                m = re.search(r"(\d+)Mhz", line, re.I)
                if not m:
                    continue
                mhz = int(m.group(1))
                mx = mhz if mx is None else max(mx, mhz)
                if line.strip().endswith("*"):
                    cur = mhz
            if mx:
                return {"current_mhz": cur, "max_mhz": mx}
    rc, out, _ = sh(["nvidia-smi", "--query-gpu=clocks.sm,clocks.max.sm", "--format=csv,noheader,nounits"], timeout=10)
    if rc == 0 and out:
        f = [x.strip() for x in out.splitlines()[0].split(",")]
        try:
            return {"current_mhz": int(f[0]), "max_mhz": int(f[1])}
        except Exception:  # noqa: BLE001
            pass
    return None


# ---------------------------------------------------------------- 埠口

# 拿不到行程名時（例 root 的 sshd，非 root 看不到）用埠號認
WELL_KNOWN = {
    22: ("系統", "SSH"), 53: ("系統", "DNS 解析"), 631: ("系統", "印表機服務"),
    5353: ("系統", "mDNS"), 5939: ("系統", "TeamViewer"), 3389: ("系統", "遠端桌面"),
    9300: ("主控台", "機群監控代理"), 9301: ("主控台", "機群監控代理"),
    9400: ("主控台", "xConsole 主控台"), 9401: ("主控台", "xConsole 代理"),
}

PORT_KIND = [
    (re.compile(r"sshd"), "系統", "SSH"),
    (re.compile(r"systemd-resolve"), "系統", "DNS 解析"),
    (re.compile(r"cupsd?"), "系統", "印表機服務"),
    (re.compile(r"tailscale"), "系統", "Tailscale"),
    (re.compile(r"dockerd|containerd"), "系統", "容器執行階段"),
    (re.compile(r"xconsole_agent"), "主控台", "xConsole 代理"),
    (re.compile(r"xconsole_server"), "主控台", "xConsole 主控台"),
    (re.compile(r"node_agent"), "主控台", "機群監控代理"),
    (re.compile(r"llama-server|strata|vllm|ollama"), "模型", "推論服務"),
]


def _listen_lines():
    """各系統列出正在聽的 TCP 埠，換成跟 Linux ss 一樣的一行一筆：「 位址:埠 … users:((\"行程\"」。"""
    if OS == "linux":
        rc, out, _ = sh(["ss", "-tlnpH"])
        return out if rc == 0 else ""
    rows = []
    if OS == "darwin":
        _, out, _ = sh(["lsof", "-nP", "-iTCP", "-sTCP:LISTEN", "-Fcn"], timeout=15)
        proc = ""
        for ln in out.splitlines():
            if ln.startswith("c"):
                proc = ln[1:]
            elif ln.startswith("n") and ":" in ln:
                addr, port = ln[1:].rsplit(":", 1)
                rows.append(f' {addr.replace("*", "0.0.0.0")}:{port} x users:(("{proc}"')
    else:
        _, out, _ = sh(["netstat", "-ano", "-p", "TCP"], timeout=15)
        for ln in out.splitlines():
            f = ln.split()
            if len(f) >= 5 and f[3] == "LISTENING":
                addr, port = f[1].rsplit(":", 1)
                rows.append(f" {addr}:{port} x pid={f[4]}")
    return "\n".join(rows)


def ports():
    out = _listen_lines()
    if not out:
        return []
    reg = registry()
    by_port = {}
    for sl in reg["slots"]:
        pno = sl.get("port")
        if not pno:
            c = slot_config(sl)          # strata 的埠寫在設定檔裡，不在欄位上
            pno = (c or {}).get("port")
        if pno:
            by_port[int(pno)] = sl
    seen = {}
    for line in out.splitlines():
        m = re.search(r"\s(\S+):(\d+)\s+\S+\s+users:\(\(\"([^\"]+)\"", line)
        if m:
            addr, pno, proc = m.group(1), int(m.group(2)), m.group(3)
        else:
            m2 = re.search(r"\s(\S+):(\d+)\s", line)
            if not m2:
                continue
            addr, pno, proc = m2.group(1), int(m2.group(2)), ""
        external = addr not in ("127.0.0.1", "::1", "[::1]")
        if pno in seen:
            seen[pno]["external"] = seen[pno]["external"] or external
            continue
        kind, label = "其他", proc or f"埠 {pno}"
        if pno in by_port:
            kind = "模型"
            label = by_port[pno].get("model") or by_port[pno]["role"]
        else:
            cmdline = ""
            mm = re.search(r"pid=(\d+)", line)
            if mm and OS == "linux":
                try:
                    with open(f"/proc/{mm.group(1)}/cmdline", "rb") as fh:
                        cmdline = fh.read().replace(b"\0", b" ").decode("utf-8", "replace")
                except Exception:  # noqa: BLE001
                    cmdline = ""
            hit = False
            for rx, k, lb in PORT_KIND:
                if (proc and rx.search(proc)) or (cmdline and rx.search(cmdline)):
                    kind, label, hit = k, lb, True
                    break
            if not hit and pno in WELL_KNOWN:
                kind, label = WELL_KNOWN[pno]
        seen[pno] = {"port": pno, "process": proc, "kind": kind,
                     "label": label, "external": external}
    return sorted(seen.values(), key=lambda r: r["port"])


# ---------------------------------------------------------------- 欄位與模型

ACTIVE_LABEL = {
    "active": "使用中", "activating": "啟動中", "deactivating": "停止中",
    "inactive": "未啟動", "failed": "失敗",
}


UNIT_NAME_RX = re.compile(r"[A-Za-z0-9][\w@.:-]{0,120}\.(?:service|socket|target|timer)")


def unit_name(unit):
    """服務名稱進 systemctl／journalctl 之前一律比對格式（另外參數前也加 --）：不經過 shell 之後，
    剩下的風險只有「名稱被當成選項」，這裡兩道都擋。"""
    unit = str(unit or "")
    if not UNIT_NAME_RX.fullmatch(unit):
        raise ValueError(f"服務名稱格式不對：{unit[:60]}")
    return unit


# ---------------------------------------------------------------- 沒有 systemd 的系統：代理自己看管模型服務

UNITS_FILE = os.path.join(STATE_DIR, "units.json")


def _win_proc(pid):
    """Windows：直接問系統這個 PID 的程式名稱與記憶體（tasklist 起一次要 0.7 秒，頁面每次載入要問好幾個 PID）。
    回 (名稱小寫, 工作集位元組) ；行程不在回 ("", 0)；問不到（權限、舊系統）回 None，呼叫端改用 tasklist。"""
    try:
        import ctypes
        from ctypes import wintypes
        k32 = ctypes.windll.kernel32
        h = k32.OpenProcess(0x1000 | 0x0010, False, int(pid)) or k32.OpenProcess(0x1000, False, int(pid))
        if not h:
            # 87＝參數不對：這個 PID 不存在；其他（例如 5 存取被拒）交給 tasklist 再問一次
            return ("", 0) if k32.GetLastError() == 87 else None
        try:
            code = wintypes.DWORD()
            if k32.GetExitCodeProcess(h, ctypes.byref(code)) and code.value != 259:
                return "", 0                                         # 已經結束（STILL_ACTIVE＝259）
            buf = ctypes.create_unicode_buffer(1024)
            n = wintypes.DWORD(1024)
            name = os.path.basename(buf.value).lower() if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(n)) else ""

            class PMC(ctypes.Structure):
                _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD)] + \
                    [(f, ctypes.c_size_t) for f in ("PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                                                     "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage",
                                                     "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]
            pmc = PMC()
            pmc.cb = ctypes.sizeof(PMC)
            ws = pmc.WorkingSetSize if k32.K32GetProcessMemoryInfo(h, ctypes.byref(pmc), pmc.cb) else 0
            return (name or None), ws
        finally:
            k32.CloseHandle(h)
    except Exception:  # noqa: BLE001
        return None


def proc_image(pid):
    """這個 PID 的程式名稱（不含路徑、小寫）；不存在回空字串。"""
    if not pid:
        return ""
    if OS == "windows":
        got = _win_proc(pid)
        if got is not None and got[0] is not None:
            return got[0]
        _, out, _ = sh(["tasklist", "/FI", f"PID eq {int(pid)}", "/FO", "CSV", "/NH"], timeout=10)
        return out.split(",")[0].strip('"').lower() if out.startswith('"') else ""
    try:
        os.kill(int(pid), 0)
    except OSError:
        return ""
    _, comm, _ = sh(["ps", "-o", "comm=", "-p", str(int(pid))], timeout=10)
    # 去掉結尾的版本號：python3.15 帶起來不久會變成 python（macOS 的 Python.app），要當成同一支
    return re.sub(r"[\d.]+$", "", os.path.basename(comm.strip()).lower()) or "?"


def pid_alive(pid, image=None):
    """這個 PID 還在、而且還是當初帶起來的那支程式（PID 會被重複使用，只看活著會把別的程式當成模型服務）。
    image 是帶起來當下記下的程式名稱，不用設定檔裡的路徑比：包裝過的程式（例 macOS 的 Python.app）名稱跟路徑對不上。"""
    now = proc_image(pid)
    return bool(now) and (not image or now == image)


def proc_rss_gib(pid):
    if not pid:
        return 0.0
    if OS == "windows":
        got = _win_proc(pid)
        if got is not None and got[0] is not None:
            return round(got[1] / GIB, 2)
        _, out, _ = sh(["tasklist", "/FI", f"PID eq {int(pid)}", "/FO", "CSV", "/NH"], timeout=10)
        m = re.search(r'"([\d,.]+) K"', out)
        return round(int(re.sub(r"[,.]", "", m.group(1))) * 1024 / GIB, 2) if m else 0.0
    _, out, _ = sh(["ps", "-o", "rss=", "-p", str(int(pid))], timeout=10)
    return round(int(out.strip()) * 1024 / GIB, 2) if out.strip().isdigit() else 0.0


def kill_tree(pid):
    if OS == "windows":
        sh(["taskkill", "/PID", str(int(pid)), "/T", "/F"], timeout=30)
        return
    try:
        os.killpg(int(pid), 15)                # 用自己的行程群組帶起來的，連子行程一起收
    except OSError:
        try:
            os.kill(int(pid), 15)
        except OSError:
            pass


def win_tree_pids(pid):
    """Windows：這個 PID 與它底下所有子孫行程。"""
    try:
        import ctypes
        from ctypes import wintypes

        class PE(ctypes.Structure):
            _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                        ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                        ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                        ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260)]
        k32 = ctypes.windll.kernel32
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        snap = k32.CreateToolhelp32Snapshot(0x2, 0)
        if snap in (None, wintypes.HANDLE(-1).value):
            return [pid]
        kids = {}
        try:
            e = PE()
            e.dwSize = ctypes.sizeof(PE)
            ok = k32.Process32FirstW(snap, ctypes.byref(e))
            while ok:
                kids.setdefault(e.th32ParentProcessID, []).append(e.th32ProcessID)
                ok = k32.Process32NextW(snap, ctypes.byref(e))
        finally:
            k32.CloseHandle(snap)
    except (AttributeError, OSError):
        return [pid]
    return tree_from_parents(pid, kids)


def tree_from_parents(pid, kids):
    out, todo = [], [pid]
    while todo:
        p = todo.pop()
        if p in out:
            continue
        out.append(p)
        todo.extend(kids.get(p, []))
    return out


class Supervisor:
    """macOS／Windows 沒有 systemd --user：模型服務（llama-server）由代理自己帶起來、看著。
    行為照 systemd 那份服務檔：Restart=on-failure、RestartSec=10、一分鐘內掛五次就停（失敗）、enable＝代理開機時帶起來。
    狀態（定義、啟用、PID）存在 units.json；代理重開時照 PID 認回還在跑的服務，不重複帶起第二份去搶同一個埠。
    代理本身由 launchd（macOS）或工作排程器（Windows）開機自啟。"""
    RESTART_SEC, BURST, WINDOW = 10, 5, 60

    def __init__(self):
        self.lock = threading.RLock()
        self.procs = {}           # unit → Popen（這次帶起來的）
        self.st = {}              # unit → {"want", "failed", "restart_at", "fails"}
        self.thread = None
        self.running = True

    def _meta(self):
        return load_json(UNITS_FILE, {}) or {}

    def _put(self, unit, **kw):
        m = self._meta()
        m.setdefault(unit, {}).update(kw)
        save_json(UNITS_FILE, m)

    def define(self, unit, cfg, log, kind="llama"):
        with self.lock:
            self._put(unit, cfg=cfg, log=log, kind=kind)

    def _pid(self, unit):
        p = self.procs.get(unit)
        if p is not None:
            return p.pid if p.poll() is None else None
        m = self._meta().get(unit) or {}
        return m.get("pid") if pid_alive(m.get("pid"), m.get("image")) else None

    def _spawn(self, unit):
        m = self._meta().get(unit)
        if not m:
            raise ValueError(f"沒有這個服務：{unit}")
        raw = load_json(m["cfg"], None)
        if not raw:
            raise ValueError(f"讀不到 {m['cfg']}")
        if m.get("kind") == "strata":
            argv, env, cwd = strata_launch(m["cfg"])
        elif m.get("kind") == "basalt":
            argv, env, cwd = basalt_launch(m["cfg"])
        elif m.get("kind") in GATE_KINDS:
            argv, env, cwd = gate_launch(m["cfg"])
        elif m.get("kind") == "comfyui":
            argv, env, cwd = comfy_launch(m["cfg"])
        else:
            reg = registry()
            argv = llama_argv(raw, reg)
            env = llama_launch_env(raw["exe"], reg, raw.get("gpus"), raw.get("safe_level") or 0)
            cwd = os.path.dirname(raw["exe"]) or None
            win_crt_fill(os.path.dirname(raw["exe"]))      # 舊版裝的引擎沒補過執行階段：啟動前補
        kw = ({"creationflags": 0x08000000 | 0x00000200} if OS == "windows"     # 不開視窗＋自己一個行程群組
              else {"start_new_session": True})
        with open(m["log"], "ab") as log:
            try:
                p = subprocess.Popen([str(a) for a in argv], stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                     env=env, cwd=cwd, **kw)
            except OSError as ex:
                hint = win_block_hint(ex)
                if not hint and OS == "windows" and not os.path.exists(str(argv[0])):
                    hint = "推理引擎的執行檔不見了，多半是防毒軟體把它隔離了。請到防毒軟體還原並設成允許，或重新安裝推理引擎"
                if hint:
                    log.write(f"\n[xConsole] {hint}\n".encode("utf-8"))
                    raise OSError(hint) from ex
                raise
        self.procs[unit] = p
        self._put(unit, pid=p.pid, image=proc_image(p.pid) or None)
        self.st.setdefault(unit, {}).update(want=True, failed=False, restart_at=None)

    def _stop(self, unit):
        pid = self._pid(unit)
        p = self.procs.pop(unit, None)
        if pid:
            kill_tree(pid)
            for _ in range(40):
                if (p.poll() is not None) if p else not pid_alive(pid):
                    break
                time.sleep(0.5)
            else:
                if OS != "windows":
                    try:
                        os.killpg(int(pid), 9)
                    except OSError:
                        pass
        self._put(unit, pid=None)

    def stop_all(self):
        """應用程式關掉時：停掉這次帶起來的模型服務（啟用狀態不動，下次打開會照樣帶起來）。"""
        self.running = False
        with self.lock:
            for unit in list(self._meta()):
                self._stop(unit)

    def state(self, unit):
        with self.lock:
            if self._pid(unit):
                return "active"
            st = self.st.get(unit) or {}
            if st.get("restart_at"):
                return "activating"
            return "failed" if st.get("failed") else "inactive"

    def ctl(self, unit, verb):
        v = verb.split()
        with self.lock:
            self._ensure_thread()
            st = self.st.setdefault(unit, {})
            try:
                if v[0] == "start":
                    if not self._pid(unit):
                        self._spawn(unit)
                elif v[0] == "stop":
                    st.update(want=False, restart_at=None)
                    self._stop(unit)
                elif v[0] == "restart":
                    st.update(restart_at=None)
                    self._stop(unit)
                    self._spawn(unit)
                elif v[0] in ("enable", "disable"):
                    self._put(unit, enabled=v[0] == "enable")
                elif v[0] == "is-enabled":
                    on = bool((self._meta().get(unit) or {}).get("enabled"))
                    return (0 if on else 1), "enabled" if on else "disabled", ""
                elif v[0] == "reset-failed":
                    st.update(failed=False, fails=[])
                elif v[0] == "show":
                    prop = v[v.index("-p") + 1] if "-p" in v else ""
                    if prop == "MainPID":
                        return 0, str(self._pid(unit) or 0), ""
                    if prop == "SubState":
                        s_ = self.state(unit)
                        return 0, {"active": "running", "activating": "auto-restart", "failed": "failed"}.get(s_, "dead"), ""
                    return 0, "", ""
            except (OSError, ValueError) as ex:
                st.update(failed=True, want=False)
                return 1, "", str(ex)
        return 0, "", ""

    def _ensure_thread(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self._watch, daemon=True)
            self.thread.start()

    def _crashed(self, unit, st, now):
        st["fails"] = [t for t in st.get("fails", []) if now - t < self.WINDOW] + [now]
        if len(st["fails"]) >= self.BURST or not auto_restart_on():
            st.update(failed=True, want=False, restart_at=None)
        else:
            st["restart_at"] = now + self.RESTART_SEC

    def _watch(self):
        while self.running:
            time.sleep(3)
            now = time.time()
            with self.lock:
                for unit, p in list(self.procs.items()):
                    st = self.st.setdefault(unit, {})
                    if p.poll() is None:
                        # 帶起來之後才換掉自己的程式（例 macOS 的 python 轉成 Python.app）會讓名稱變掉：
                        # 跟著更新，代理重開時才認得回來
                        img = proc_image(p.pid)
                        if img and img != (self._meta().get(unit) or {}).get("image"):
                            self._put(unit, image=img)
                        continue
                    if not st.get("want"):
                        continue
                    del self.procs[unit]
                    self._put(unit, pid=None)
                    if p.returncode == 0:
                        st["want"] = False                     # Restart=on-failure：正常結束不重開
                        continue
                    if p.returncode == 78 and (self._meta().get(unit) or {}).get("kind") in SIDE_KINDS:
                        st.update(failed=True, want=False)     # 設定跑不了（例：放不下），重開幾次都一樣
                        continue
                    hint = win_exit_hint(p.returncode)
                    if hint:                                   # 記錄頁看得到原因，不只是一個結束碼
                        try:
                            with open((self._meta().get(unit) or {}).get("log") or os.devnull, "a", encoding="utf-8") as fh:
                                fh.write(f"\n[xConsole] 引擎結束（0x{p.returncode & 0xFFFFFFFF:08X}）：{hint}\n")
                        except OSError:
                            pass
                    self._crashed(unit, st, now)
                # 代理重開後認回來的（不是這次帶起來的，拿不到結束碼）：不見了就當成異常結束
                for unit, m in self._meta().items():
                    st = self.st.get(unit) or {}
                    if unit in self.procs or not m.get("pid") or not st.get("want"):
                        continue
                    if not pid_alive(m["pid"], m.get("image")):
                        self._put(unit, pid=None)
                        self._crashed(unit, st, now)
                for unit, st in self.st.items():
                    if st.get("restart_at") and now >= st["restart_at"]:
                        st["restart_at"] = None
                        try:
                            self._spawn(unit)
                        except (OSError, ValueError):
                            st.update(failed=True, want=False)

    def boot(self):
        """代理啟動時：還在跑的認回來，該開機自啟但沒在跑的帶起來。"""
        with self.lock:
            self._ensure_thread()
            for unit, m in self._meta().items():
                if pid_alive(m.get("pid"), m.get("image")):
                    self.st.setdefault(unit, {})["want"] = True  # 代理重開，模型服務還在：不動它，但要接著看管
                    continue
                self._put(unit, pid=None)
                if m.get("enabled"):
                    try:
                        self._spawn(unit)
                    except (OSError, ValueError):
                        self.st.setdefault(unit, {}).update(failed=True)

    def log_path(self, unit):
        return (self._meta().get(unit) or {}).get("log")


SUP = Supervisor()


def unit_state(unit):
    """回 systemd 的真實狀態字串，不要壓成開／關兩種。

    卡在 activating 的服務（Type=notify 但程式沒送就緒訊號，或 ExecStartPre 很久）
    壓成「關」會讓人以為它沒跑、壓成「開」又會以為它好了，兩種都會誤導。
    """
    try:
        unit = unit_name(unit)
    except ValueError:
        return "unknown"          # 登錄檔裡的名字不合格式：當成查不到，不要讓整個狀態頁出錯
    if not SYSTEMD:
        return SUP.state(unit)
    _, out, _ = sh(["systemctl", "--user", "is-active", "--", unit])
    st = out.strip()
    if st in ("unknown", "", "inactive"):
        _, out2, _ = sh(["systemctl", "is-active", "--", unit])
        if out2.strip() not in ("unknown", ""):
            st = out2.strip()
    return st or "unknown"


def unit_active(unit):
    return unit_state(unit) == "active"


def unit_scope(unit):
    """這個 unit 是 user 層還是 system 層。兩層指令不一樣，猜錯就全部失敗。"""
    if not SYSTEMD:
        return "user"
    try:
        rc, _, _ = sh(["systemctl", "--user", "cat", "--", unit_name(unit)])
    except ValueError:
        return "user"
    return "user" if rc == 0 else "system"


def sysctl(unit, verb, timeout=200):
    note_intent(unit, verb)
    if not SYSTEMD:
        try:
            return SUP.ctl(unit_name(unit), verb)
        except ValueError as ex:
            return 1, "", str(ex)
    scope = unit_scope(unit)
    flag = "--user " if scope == "user" else ""
    try:
        return sh(["systemctl", *flag.split(), *verb.split(), "--", unit_name(unit)], timeout=timeout)
    except ValueError as ex:
        return 1, "", str(ex)


def unit_enabled(unit):
    _, out, _ = sysctl(unit, "is-enabled", timeout=20)
    return out.strip() in ("enabled", "enabled-runtime")


def unit_rss_gib(unit):
    """unit 底下所有進程的 RSS 合計。cgroup 的 memory.current 含 page cache 會高估，不用它。"""
    _, pid, _ = sysctl(unit, "show -p MainPID --value", timeout=20)
    pid = pid.strip()
    if not pid.isdigit() or pid == "0":
        return 0.0
    if OS == "windows":
        return round(sum(proc_rss_gib(p) for p in win_tree_pids(int(pid))), 2)   # Strata 的引擎是服務帶起來的子行程
    _, out, _ = sh(["ps", "-axo", "pid=,ppid=,pgid=,rss="])
    return round(tree_rss_kb(int(pid), [[int(x) for x in ln.split()] for ln in out.splitlines() if re.fullmatch(r"[\d ]+", ln)]) * 1024 / GIB, 2)


def tree_rss_kb(pid, rows):
    """同一個行程群組的，加上自己另開群組的子孫行程（閘口帶起來的引擎）。rows：[pid, 上層pid, 群組, RSS KB]。"""
    pgid = next((r[2] for r in rows if r[0] == pid), None)
    mine = {r[0] for r in rows if r[2] == pgid} if pgid is not None else set()
    while more := {r[0] for r in rows if r[1] in mine} - mine:
        mine |= more
    return sum(r[3] for r in rows if r[0] in mine)


STRATA_NATIVE, STRATA_CTX_FLAGS = ("--native", "--model"), ("--max-context", "--ctx")      # 每個家族的引擎參數名稱不同


def strata_arg(cfg, flags, default=None):
    """Strata設定檔args裡第一個找得到的參數值。"""
    args = [str(x) for x in (cfg or {}).get("args") or []]
    return next((args[args.index(f) + 1] for f in flags if f in args[:-1]), default)


def strata_ctx_flag(cfg):
    return next((f for f in STRATA_CTX_FLAGS if f in ((cfg or {}).get("args") or [])), STRATA_CTX_FLAGS[0])


def strata_config(path):
    cfg = load_json(path, None)
    if not cfg:
        return None
    args = cfg.get("args") or []

    def val(flag, default=None):
        return strata_arg(cfg, (flag,), default)

    def num(x, cast=int, default=0):
        try:
            return cast(x)
        except (TypeError, ValueError):
            return default

    native, kv = strata_arg(cfg, STRATA_NATIVE), val("--kv", "fp16")
    per = STRATA_FAMILIES[strata_family(native, cfg)]["kv"]
    if per:
        per = int(per * (0.3 if kv.startswith("q4") else 0.52 if "8" in kv else 1.0))

    return {
        "max_context": num(strata_arg(cfg, STRATA_CTX_FLAGS, 4096), int, 4096),
        "kv": kv,
        "kv_grow": "--kv-grow" in args,
        "parallel": num(cfg.get("parallel", 1), int, 1),
        "expert_cache": val("--expert-cache"),
        "resident_budget_gib": num(val("--resident-budget-gib", 0), float, 0.0),
        "fit_max_tokens": bool(cfg.get("fit_max_tokens")),
        "port": cfg.get("port"),
        "model_name": cfg.get("model_name"),
        "exe": cfg.get("exe"),
        "kv_bytes_per_cell": per,
        "_native": native,
        "_pack": val("--pack"),
    }


def kv_worst_gib(cfg):
    """最壞情況 KV 會長到多大 = 每 token 位元組 × 上下文 × 並行。

    ⚠️ 每 token 要幾位元組「因模型而異，差好幾個數量級」，不要套同一個數字：
    Qwen3.8-Flash-Next 這種 GDN／線性混合注意力，int8 下只要 1,056 B/token，
    128K 全開也才 0.13 GiB（實測：.27 把 max-context 由 32,768 改成 131,072，
    載入後剩餘 VRAM 33,026→33,094 MiB，等於沒變）；
    傳統全注意力模型可以到幾十萬 B/token，同樣 128K 就要吃掉幾十 GiB。
    所以欄位可以用 kv_bytes_per_cell 指定自己的值，沒指定才用引擎預設表。
    """
    if not cfg:
        return None
    per = cfg.get("kv_bytes_per_cell") or KV_BYTES.get(cfg["kv"], KV_BYTES["fp16"])
    return round(cfg["max_context"] * cfg["parallel"] * per / GIB, 2)


def slot_config(slot):
    """欄位的有效設定 = 設定檔讀到的 ＋ 欄位自己的覆寫（例 kv_bytes_per_cell）。"""
    cfg = None
    if slot.get("kind") == "strata" and slot.get("config"):
        cfg = strata_config(slot["config"])
    elif slot.get("kind") == "llama" and slot.get("config"):
        cfg = llama_config(slot["config"])
    elif slot.get("kind") == "basalt" and slot.get("config"):
        cfg = basalt_config(slot["config"])
    elif slot.get("kind") in GATE_KINDS and slot.get("config"):
        cfg = gate_config(slot["config"])
    if cfg is None and slot.get("max_context"):
        cfg = {"max_context": int(slot["max_context"]), "kv": slot.get("kv", "fp16"),
               "kv_grow": False, "parallel": int(slot.get("parallel", 1)),
               "port": slot.get("port"), "model_name": slot.get("model"),
               "expert_cache": None, "resident_budget_gib": 0.0,
               "fit_max_tokens": False, "exe": None, "kv_bytes_per_cell": None}
    if cfg is not None and slot.get("kv_bytes_per_cell"):
        cfg["kv_bytes_per_cell"] = int(slot["kv_bytes_per_cell"])
    return cfg


MEASURE_RX = re.compile(
    r"prompt (\d+) tokens.*?\(([\d.]+) tok/s\).*?(\d+) generated in \d+ ms \(([\d.]+) tok/s\)")
# xConsole 帶起來的 Strata（STRATA_REQUEST_LINES=1）與 Basalt（request-lines）每個請求在服務輸出印一行：提示、沿用快取、生成與兩段速度
STRATA_REQ_RX = re.compile(r"\[(?:strata|server)\] request prompt (\d+) cached (\d+) output (\d+) prompt_read [\d.]+ ms "
                           r"total [\d.]+ ms prefill ([\d.]+) tok/s decode ([\d.]+) tok/s")


def harvest_measurements(slot, reg):
    """從服務自己的 log 撈實測速度，累積成區間。數字一律是量到的，不是填的。"""
    log = slot.get("log")
    prev = reg["measure"].get(slot["id"])
    if not log or not os.path.exists(log):
        return prev
    pre, dec, ctx = [], [], 0
    for line in tail_lines(log, 4000):
        m = MEASURE_RX.search(line) if "serve: prompt" in line else None
        if m:
            ctx = max(ctx, int(m.group(1)))
            pre.append(float(m.group(2)))
            dec.append(float(m.group(4)))
            continue
        m = STRATA_REQ_RX.search(line) if "] request prompt" in line else None
        if m and float(m.group(5)):                # 只生一個字的請求量不出速度，記成0，不能拿來當最慢值
            ctx = max(ctx, int(m.group(1)))
            pre.append(float(m.group(4)))
            dec.append(float(m.group(5)))
    if not pre:
        return prev
    rec = {
        "prefill_min": round(min(pre), 1), "prefill_max": round(max(pre), 1),
        "decode_min": round(min(dec), 1), "decode_max": round(max(dec), 1),
        "longest_prompt": ctx, "samples": len(pre), "updated": int(time.time()),
    }
    if (prev or {}).get("peak_vram_gib"):
        rec["peak_vram_gib"] = prev["peak_vram_gib"]
    return rec


def slot_caps(slot):
    """登錄檔記的能力；舊版換上的llama.cpp模型沒記「思考」，照設定檔指的模型檔頭補上（檔頭讀過就快取）。"""
    caps = list(slot.get("caps") or [])
    if slot.get("kind") == "llama" and slot.get("config") and "思考" not in caps:
        model = (load_json(slot["config"], None) or {}).get("model")
        if isinstance(model, str) and model.endswith(".gguf") and (_profile_cached(model) or {}).get("think_control"):
            caps = sorted(caps + ["思考"])
    return caps


def slot_state(slot, reg, hw):
    state = unit_state(slot["unit"]) if slot.get("unit") else "none"
    active = state == "active"
    busy = state in ("active", "activating", "deactivating")
    cfg = slot_config(slot)
    rss = unit_rss_gib(slot["unit"]) if busy and slot.get("unit") else 0.0
    meas = harvest_measurements(slot, reg) if busy else reg["measure"].get(slot["id"])
    if meas:
        reg["measure"][slot["id"]] = meas

    vram_now = 0.0
    if busy:
        gpu = (hw or {}).get("gpu") or {}
        gpus = gpu.get("gpus") or []
        if slot.get("gpu_ids"):
            # 綁定特定卡的服務（例 MI50 農場每張卡一個實例）可以精確歸帳
            want = {str(g) for g in slot["gpu_ids"]}
            vram_now = round(sum((g.get("vram_used") or 0) for g in gpus
                                 if str(g.get("id")) in want) / GIB, 1)
        else:
            # 單 GPU 機器無法逐進程分 VRAM。全部記在每個欄位上會重複計算
            # （實測：主腦與抓料都標 63.9，加起來 127.8 > 整機 96，長條就爆掉）。
            # 改成依各欄位「預估顯存需求」的比重分攤，沒宣告需求的欄位分到 0。
            total_used = (gpu.get("vram_used") or 0) / GIB
            mine = float(slot.get("est_vram_gib") or 0)
            denom = sum(float(x.get("est_vram_gib") or 0) for x in reg["slots"]
                        if x.get("unit") and x.get("_busy_cache"))
            vram_now = round(total_used * (mine / denom), 1) if denom > 0 and mine > 0 else 0.0

    return {
        "id": slot["id"], "role": slot["role"], "tier": slot.get("tier", ""),
        "unit": slot.get("unit"),
        "port": (cfg or {}).get("port") or slot.get("port"),
        "model": slot.get("model"), "quant": slot.get("quant"),
        "cn_origin": any(c in f"{slot.get('model') or ''} {slot.get('unit') or ''}".lower() for c in CN_ORIGIN),
        "caps": slot_caps(slot), "kind": slot.get("kind"), "strata_managed": bool(slot.get("strata_managed")),
        "strata_tag": strata_tag(slot.get("config")) if slot.get("kind") == "strata" else None,
        "gpu_ids": slot.get("gpu_ids"),
        "active": active,
        "state": state,
        "state_label": ACTIVE_LABEL.get(state, state),
        "busy": busy,
        "enabled": unit_enabled(slot["unit"]) if slot.get("unit") else False,
        "ram_gib": rss, "vram_gib": vram_now,
        "vram_exact": bool(slot.get("gpu_ids")),
        "est_vram_gib": slot.get("est_vram_gib"), "est_ram_gib": slot.get("est_ram_gib"),
        "config": cfg, "kv_worst_gib": kv_worst_gib(cfg), "measure": meas,
        "critical": slot.get("critical", False), "note": slot.get("note", ""),
        "watchdog": None if busy else watchdog_notes().get(slot["id"]),
        "gen": gen_state(slot["id"]) if active else None,     # ok=False：模型清單回得來，但實際請它生字回錯誤
        **_slot_actual(slot, cfg, hw, active),
        "crash": crash_public(slot["id"]) if slot.get("kind") == "llama" else None,
        # 換得回 Strata 的欄位：本來就是 Strata，或現在跑 llama.cpp 但還留著 Strata 的設定
        "has_strata": slot.get("kind") == "strata" or bool((slot.get("engines") or {}).get("strata")),
    }


def _slot_actual(slot, cfg, hw, active):
    """跑著的llama.cpp欄位：載入後的實際放法、跟規劃不一樣時的警告、現在用的效能選項與兼容等級。"""
    if slot.get("kind") != "llama" or not active or not slot.get("config"):
        return {"actual": None, "actual_warn": [], "perf": None}
    raw = load_json(slot["config"], {}) or {}
    eff = effective_perf(raw)
    cards = ((hw or {}).get("gpu") or {}).get("gpus") or []
    ids = {str(x) for x in slot.get("gpu_ids") or []}
    use = [g for g in cards if (not ids or str(g.get("id")) in ids) and g.get("vram_total")]
    pct = max((100.0 * (g.get("vram_used") or 0) / g["vram_total"] for g in use), default=None)
    mm = registry()["machine"].get("memory_model", "discrete")
    cpu = cpu_only_machine(registry()["machine"])
    actual = slot.get("actual")
    return {"actual": actual, "perf": {**{k: eff[k] for k in ("fa", "kv", "spec", "level")}, "vision": bool(raw.get("mmproj")) and eff["mmproj"],
                                       "mmap": bool(raw.get("mmap")), "parallel": int(raw.get("parallel") or 1)},
            "actual_warn": actual_warnings(actual, bool(cards), pct, cpu, mm == "discrete") if actual else []}


# ---------------------------------------------------------------- 可換的模型

def _norm(name):
    return re.sub(r"[^a-z0-9]", "", name.lower())


def key_file(pack_name):
    """pack 目錄名就是 setup 用來命名設定檔的鍵（coder-iq1_m → strata-coder-iq1_m.json）。"""
    return pack_name


def model_estimate(reg, name, experts_gib, size_gib, cfg=None, baseline=None):
    """這顆模型大概要吃多少記憶體。優先序：實測 > 推自現用模型 > 保底估計。

    為什麼不用公式硬算：Strata 的常駐專家量是「看機器還剩多少 RAM 自己決定」的
    （UD-IQ4_XS 的 --resident-budget-gib 寫 20，log 顯示它實際只放 5.80 GiB），
    所以從 experts.bin 大小推 RAM 會嚴重高估。實測值才有意義。
    """
    rec = (reg.get("model_est") or {}).get(name)
    if rec and rec.get("ram") is not None:
        return {"ram": rec["ram"], "vram": rec["vram"], "source": "實測"}

    if baseline and baseline.get("ram"):
        # 同一個引擎、同一組常駐預算跑另一顆模型：以實測過的那顆為基準，
        # 用整包權重大小的比例調整，並且只往下調不往上調
        # （比現用的小就該更省；比現用的大則保守沿用現用值，等真的載過再更新）。
        ratio = min(1.0, (size_gib or 0) / baseline["size"]) if baseline.get("size") else 1.0
        return {"ram": round(baseline["ram"] * max(ratio, 0.5), 1),
                "vram": round((baseline["vram"] or 0) * max(ratio, 0.5), 1),
                "source": "推自現用模型"}

    vram_cap = sum((c.get("vram_total") or 0) for c in probe_gpus()) / GIB
    if vram_cap and (reg.get("machine") or {}).get("memory_model", "discrete") == "discrete":
        # 獨立顯卡：Strata 把顯存吃滿，放不下的專家放系統記憶體
        vram = round(min(size_gib or 0, vram_cap * 0.97), 1)
        return {"ram": round(max(4.0, (size_gib or 0) - vram * 0.9) + 4.0, 1), "vram": vram, "source": "保底估計"}
    budget = float((cfg or {}).get("resident_budget_gib") or 0) or 20.0
    return {"ram": round(budget * 0.6 + 4.0, 1),
            "vram": round(min(size_gib or 0, 90.0), 1), "source": "保底估計"}


def record_model_measure(slot_id, model_name):
    """載入成功並穩定之後，把這顆模型實際吃掉多少記下來，下次換它就不用猜。"""
    reg = registry()
    hw = hardware()
    slot = next((x for x in reg["slots"] if x["id"] == slot_id), None)
    if not slot:
        return
    for sl in reg["slots"]:
        sl["_busy_cache"] = (unit_state(sl["unit"]) in ("active", "activating")
                             if sl.get("unit") else False)
    st = slot_state(slot, reg, hw)
    for sl in reg["slots"]:
        sl.pop("_busy_cache", None)
    if not st["busy"]:
        return
    size_gib = None
    cfgx = slot_config(slot)
    if cfgx and cfgx.get("_native"):
        try:
            size_gib = round(sum(os.path.getsize(p) for p in shard_paths(cfgx["_native"])) / GIB, 1)
        except OSError:
            size_gib = None
    reg.setdefault("model_est", {})[model_name] = {
        "ram": round(st["ram_gib"], 1), "vram": round(st["vram_gib"], 1),
        "size_gib": size_gib, "measured_at": int(time.time()),
    }
    for sl in reg["slots"]:
        if sl["id"] == slot_id:
            sl["est_ram_gib"] = round(st["ram_gib"], 1)
            sl["est_vram_gib"] = round(st["vram_gib"], 1)
    save_json(REGISTRY, reg)


def catalog(slot_id=None):
    """換模型視窗要的清單：Strata 家族＋GGUF 存放區，兩種引擎一起列。"""
    reg = registry()
    slot = next((x for x in reg["slots"] if x["id"] == slot_id), None) if slot_id else None
    probe = dict(slot) if slot else None
    if probe and probe.get("kind") in FILE_KINDS and (probe.get("engines") or {}).get("strata"):
        probe.update(kind="strata", **probe["engines"]["strata"])      # 欄位現在跑 llama.cpp，Strata 的清單照它原本的服務算
    out = catalog_for(probe, reg) if probe and probe.get("kind") == "strata" else {"models": [], "orphans": []}
    for m in out.get("models", []):
        m["folder"] = m["name"]
        m["name"], m["quant"] = pretty_model(m["native"])      # 畫面顯示權重檔名的模型名稱，不是資料夾名
        if slot and slot.get("kind") in FILE_KINDS:
            m["current"] = False
    root, ggufs, problems = scan_gguf(reg)
    cur = (slot_config(slot) or {}) if slot else {}
    ctx_default = int(cur.get("max_context") or 32768)
    par = int(cur.get("parallel") or 1)
    p = pools(reg, hardware())
    cap = (p.get("unified") or p.get("vram") or {}).get("total_gib") or 0
    for m in ggufs:
        ctx = min(ctx_default, m["ctx_train"]) if m.get("ctx_train") else ctx_default
        # 用整台的容量（不是現在剩多少）看要不要自動分層，給換模型視窗當預覽；真正換的時候照當下的剩餘量再算一次
        tier = auto_cpu_moe(m, reg["machine"], [{**c, "free_gib": c["total_gib"]} for c in p["gpus"]],
                            (slot or {}).get("gpu_ids"), ctx, par, 0.0)
        est = llama_est(m, reg["machine"], ctx, par, tier)
        m.update(est_vram_gib=est["vram"], est_ram_gib=est["ram"], est_kv_gib=est["kv"], ctx_default=ctx, parallel=par,
                 auto_cpu_moe=tier, moved_gib=est["moved_gib"],
                 fits_total=bool(cap) and est["vram"] + est["kv"] < cap,
                 current=bool(slot and slot.get("kind") == "llama" and os.path.abspath(cur.get("_native") or "") == os.path.abspath(m["path"])))
    out.update(gguf=ggufs, gguf_problems=problems, gguf_root=root,
               llama_server=llama_server_exe(reg), engine=(slot or {}).get("kind"),
               basalt=basalt_library(reg, {}), basalt_engine=basalt_installed(reg),
               mlx=mlx_library(reg, {}, {}), **{k + "_engine": gate_installed(k, reg) for k in GATE_KINDS},
               can_llama=bool(slot) and slot.get("kind") in (None, *GEN_KINDS))
    return out


def catalog_for(slot, reg):
    """掃出這台裝了哪些可以換的 Strata 模型。

    Strata 一顆模型是「pack（含 tokenizer）＋ 權重檔」兩件成套的，
    少一邊就起不來，所以這裡只回報配得起來的組合，配不起來的另外列出來並說明缺什麼。
    """
    cur = slot_config(slot) if slot else None
    root = (slot or {}).get("model_root")
    if not root:
        # 從現用設定推出模型根目錄，不要寫死路徑；先看這個欄位自己的（同一台可能有好幾份 Strata）
        for sl in ([slot] if slot else []) + reg["slots"]:
            c = slot_config(sl)
            if c and sl.get("config"):
                pk = strata_arg(load_json(sl["config"], {}), ("--pack",))
                if pk and os.path.basename(os.path.dirname(pk)) == "packs":
                    root = os.path.dirname(os.path.dirname(pk))
                    break
    builds = strata_builds(os.path.dirname(slot["config"])) if slot and slot.get("config") else []
    if (not root or not os.path.isdir(root)) and not builds:
        return {"root": root, "models": [], "orphans": [],
                "error": "找不到模型目錄，請在欄位登錄填 model_root"}
    root = root or ""

    # 基準＝現在跑著、而且量過的那顆
    baseline = None
    est_tbl = reg.get("model_est") or {}
    for sl in reg["slots"]:
        c = slot_config(sl)
        if not c or not c.get("_native"):
            continue
        nm = os.path.basename(os.path.dirname(c["_native"]))
        if nm in est_tbl and est_tbl[nm].get("ram"):
            baseline = {"ram": est_tbl[nm]["ram"], "vram": est_tbl[nm]["vram"],
                        "size": est_tbl[nm].get("size_gib")}
            break

    packs, weights = {}, {}
    pdir, mdir = os.path.join(root, "packs"), os.path.join(root, "models")
    if os.path.isdir(pdir):
        for d in sorted(os.listdir(pdir)):
            full = os.path.join(pdir, d)
            if os.path.isdir(full):
                packs[_norm(d)] = {"name": d, "path": full,
                                   "has_tokenizer": os.path.exists(os.path.join(full, "tokenizer"))}
    if os.path.isdir(mdir):
        for d in sorted(os.listdir(mdir)):
            full = os.path.join(mdir, d)
            if not os.path.isdir(full):
                continue
            ggufs = sorted(f for f in os.listdir(full) if f.endswith(".gguf"))
            if not ggufs:
                continue
            size = 0
            for f in ggufs:
                try:
                    size += os.path.getsize(os.path.join(full, f))
                except OSError:
                    pass
            weights[_norm(d)] = {"name": d, "path": full, "first": os.path.join(full, ggufs[0]),
                                 "shards": len(ggufs), "size_gib": round(size / GIB, 1)}

    cur_native = (cur or {}).get("_native")
    models, orphans = [], []
    for key, w in weights.items():
        pk = packs.get(key)
        if not pk:
            orphans.append({"name": w["name"], "missing": "缺同名的 pack（內含 tokenizer），無法啟動"})
            continue
        experts_gib = 0.0
        eb = os.path.join(pk["path"], "experts.bin")
        if os.path.exists(eb):
            try:
                experts_gib = round(os.path.getsize(eb) / GIB, 1)
            except OSError:
                pass
        est = model_estimate(reg, w["name"], experts_gib, w["size_gib"], cur, baseline)
        # 換模型要換的是「一整份設定」，不是兩個路徑：
        # 每顆模型的 --ple-gguf、--expert-profile、--expert-cache 都不一樣
        # （實際踩到：只換 pack 與 native，專家剖析檔還指著舊模型，引擎三秒就崩）。
        # setup.sh 安裝時會產生 strata-<id>.json，沒有那份就不讓換。
        cfg_file = None
        if slot and slot.get("config"):
            cand = os.path.join(os.path.dirname(slot["config"]), f"strata-{key_file(pk['name'])}.json")
            if os.path.exists(cand):
                cfg_file = cand
        models.append({
            "id": key, "name": w["name"], "pack": pk["path"], "native": w["first"],
            "shards": w["shards"], "size_gib": w["size_gib"],
            "experts_gib": experts_gib,
            "est_ram_gib": est["ram"], "est_vram_gib": est["vram"],
            "est_source": est["source"],
            "has_tokenizer": pk["has_tokenizer"],
            "config_file": cfg_file,
            "ready": bool(cfg_file and pk["has_tokenizer"]),
            "current": bool(cur_native and os.path.abspath(cur_native) == os.path.abspath(w["first"])),
        })
    for key, pk in packs.items():
        if key not in weights:
            orphans.append({"name": pk["name"], "missing": "只有 pack、沒有權重檔"})
    # 新的家族沒有packs資料夾，認setup寫的設定檔
    known = {os.path.realpath(m["native"]) for m in models}
    for b in builds:
        if os.path.realpath(b["native"]) in known:
            continue
        name = (b["own"] or {}).get("label") or os.path.basename(b["cfg"])[len("strata-"):-len(".json")]
        parts = [p for p in shard_paths(b["native"]) if os.path.isfile(p)]
        if not parts:
            orphans.append({"name": name, "missing": f"找不到模型檔 {b['native']}，可能被移走或刪掉了"})
            continue
        size = round(sum(os.path.getsize(p) for p in parts) / GIB, 1)
        est = model_estimate(reg, name, 0.0, size, cur, baseline)
        tok = b["raw"].get("tokenizer") or os.path.join(b["pack"], "tokenizer")
        models.append({"id": _norm(name), "name": name, "pack": b["pack"], "native": b["native"], "shards": len(parts), "size_gib": size,
                       "experts_gib": 0.0, "est_ram_gib": est["ram"], "est_vram_gib": est["vram"], "est_source": est["source"],
                       "has_tokenizer": os.path.exists(tok), "config_file": b["cfg"], "ready": os.path.exists(tok), "own": bool(b["own"]),
                       "current": bool(cur_native and os.path.realpath(cur_native) == os.path.realpath(b["native"]))})
    for m in models:
        m.update(strata_origin(m["native"], load_json(m["config_file"], {}) if m["config_file"] else None))
        if not m["config_file"]:
            orphans.append({"name": m["name"],
                            "missing": "缺 strata-<名稱>.json 設定檔，請用 setup.sh 重新安裝這顆"})
    return {"root": root, "models": sorted(models, key=lambda m: m["name"]), "orphans": orphans}


def wait_healthy(slot, seconds=240):
    """等服務真的能服務。看 systemd 活著還不夠，要它的埠回得出模型清單。"""
    port = (slot_config(slot) or {}).get("port") or slot.get("port")
    deadline = time.time() + seconds
    last = "逾時"
    while time.time() < deadline:
        st = unit_state(slot["unit"])
        if st == "activating":
            # 設了 Restart= 的服務一退出就進 auto-restart，狀態看起來仍是 activating，
            # 只看 failed 會白等到逾時（實際踩到：壞掉的模型讓換模型等了整整 15 分鐘才還原）
            _, sub, _ = sysctl(slot["unit"], "show -p SubState --value", timeout=20)
            if sub.strip() == "auto-restart":
                st = "failed"
        if st == "failed":
            try:
                if SYSTEMD:
                    _, tail, _ = sh(["journalctl", "--user", "-u", unit_name(slot["unit"]), "-n", "3", "--no-pager", "-o", "cat"])
                else:
                    tail = "\n".join(tail_lines(SUP.log_path(unit_name(slot["unit"])) or "", 3))
            except ValueError as ex:
                tail = str(ex)
            return False, (tail or "服務退出").replace("\n", " ")[:200]
        if st == "active":
            if not port:
                return True, ""
            if slot.get("kind") in SIDE_KINDS:
                # 這幾套一起來就會回 /v1/models，權重還在慢慢載；要看到 loaded 才算好
                hs, hd, _ = _http_json(f"http://127.0.0.1:{int(port)}/health", key=_api_parts(slot)[2], timeout=6)
                if hs == 200 and (hd or {}).get("loaded"):
                    return True, ""
                last = "還在載入模型"
                time.sleep(2)
                continue
            code = str(_http_json(f"http://127.0.0.1:{int(port)}/v1/models", timeout=6)[0])
            # 401＝服務活著、只是設了金鑰（不帶金鑰打 /v1/models 一定 401）。
            # 只認 200 的話，開了金鑰之後每次重啟都會被判成「起不來」而自動還原
            if code.strip() in ("200", "401"):
                return True, ""
            last = f"服務在跑但 :{port} 還沒回應"
        time.sleep(5)
    return False, last


# ---------------------------------------------------------------- 載入進度
# 換模型的請求本身是同步的（等到好才回），前端在請求進行中每秒問一次 /slot/{id}/progress。
# 階段：prepare（行程剛起、還沒開始讀）→ read（讀權重）→ alloc（記錄檔出現 KV／context 配置）
#       → warmup（記錄檔出現 warming up）→ done（/health 回 200）。
# 讀了多少：Linux 看 /proc/<pid>/io（rchar 涵蓋從頁快取讀的、read_bytes 涵蓋檔案映射的缺頁讀取，取大的）；
# 其他系統用行程的 RSS 估；都拿不到 pct 給 None。
_LOAD = {}
_LOAD_LOCK = threading.Lock()
LOAD_KEEP = 600                  # 載入結束後，結果再留 10 分鐘給畫面看
ALLOC_RX = re.compile(r"llama_context:|llama_kv_cache|kv_cache_init|KV buffer size|KV self size|graph_reserve", re.I)
WARMUP_RX = re.compile(r"warming up|warmup", re.I)
READY_RX = re.compile(r"server is listening|all slots are idle|model loaded", re.I)


def _model_bytes(path):
    try:
        return sum(os.path.getsize(x) for x in shard_paths(path) if os.path.exists(x))
    except (OSError, TypeError):
        return 0


def path_removable(path):
    """模型放在隨身碟或外接硬碟上（讀取慢、拔掉就沒了）。認不出來回None。"""
    real = os.path.realpath(path or "")
    try:
        if OS == "windows":
            import ctypes
            return ctypes.windll.kernel32.GetDriveTypeW(real[:3]) == 2       # DRIVE_REMOVABLE
        if OS == "darwin":
            if not real.startswith("/Volumes/"):
                return False
            import plistlib
            vol = "/".join(real.split("/")[:3])
            rc, out, _ = sh(["diskutil", "info", "-plist", vol], timeout=15)
            info = plistlib.loads(out.encode()) if rc == 0 else {}
            return info.get("Internal") is False or info.get("RemovableMedia") is True
        best = ("", "")
        for line in (load_text("/proc/mounts") or "").splitlines():
            f = line.split()
            mnt = f[1].replace("\\040", " ") if len(f) > 1 else ""
            if mnt and (real == mnt or real.startswith(mnt.rstrip("/") + "/")) and len(mnt) > len(best[0]):
                best = (mnt, f[0])
        return linux_removable(best[1]) if best[1].startswith("/dev/") else None
    except Exception:  # noqa: BLE001 認不出來就不提醒
        return None


def linux_removable(dev, base="/sys/class/block"):
    """Linux的裝置是不是可移除或接在USB上。分割區往上找整顆碟。"""
    name = os.path.basename(os.path.realpath(dev))
    for cand in (name, re.sub(r"p?\d+$", "", name)):
        node = os.path.join(base, cand)
        if not os.path.exists(node):
            continue
        if (load_text(os.path.join(node, "removable")) or "").strip() == "1":
            return True
        return "/usb" in os.path.realpath(node)
    return None


SLOW_READ_BPS = 80 * 1024 * 1024


def slow_load_hint(stage, pct, read_bps, elapsed, hdd=None, removable=None):
    """載入偏慢的原因，講人話。只在讀權重那一段判斷。"""
    if stage != "read":
        return ""
    if removable:
        return "模型放在隨身碟或外接硬碟上，讀取比內建的SSD慢很多；常用的模型建議搬到內建的SSD。"
    if hdd:
        return "模型放在機械硬碟上，讀取慢；建議到「模型 › 存放區」把存放區改到SSD，以後載入只要十幾秒。"
    if elapsed > 20 and read_bps is not None and read_bps < SLOW_READ_BPS and (pct or 0) < 95:
        return (f"讀取每秒只有{read_bps / 1e6:.0f} MB，偏慢：可能是外接或網路磁碟，或防毒軟體正在掃描模型檔"
                "（把模型資料夾加進防毒軟體的排除清單就會快）。")
    return ""


def _load_begin(slot_id, model_path, log_path, unit, port):
    with _LOAD_LOCK:
        _LOAD[slot_id] = {"state": "loading", "t0": time.time(), "t1": None, "model": model_path,
                          "total": _model_bytes(model_path or ""), "log": log_path, "log_off": None,
                          "unit": unit, "port": port, "message": "", "since": None, "stage": "prepare",
                          "hdd": store_hdd(os.path.dirname(model_path)) if model_path else None,
                          "removable": path_removable(model_path) if model_path else None}


def _load_mark(slot_id):
    """服務重啟的那一刻：記下記錄檔目前的長度，之後只看新寫的那一段（記錄檔是一直往後加的）。"""
    with _LOAD_LOCK:
        rec = _LOAD.get(slot_id)
        if rec:
            rec["since"] = time.time()
            try:
                rec["log_off"] = os.path.getsize(rec["log"]) if rec.get("log") else None
            except OSError:
                rec["log_off"] = 0


def _load_set(slot_id, **fields):
    with _LOAD_LOCK:
        if slot_id in _LOAD:
            _LOAD[slot_id].update(fields)


# 用硬碟執行（開檔案映射）時，放 GPU 的權重是 llama.cpp 從映射一塊一塊同步複製進去的，不走一般載入的
# pinned 非同步上傳。實測 .27（AI 395、ROCm）約 54 MB/s：只放 18 GiB 就要 5.7 分鐘，放 88 GiB 等 34 分鐘還沒完。
# 獨立顯卡走 PCIe 快得多，沒實測值先當 1 GB/s（等於維持原本的逾時）。
UPLOAD_BPS = {"unified_split": 50e6}     # ponytail: 只有一個實測點；量到別的機型再補，或改成記錄每次實際花的時間
LOAD_TIMEOUT_BASE, LOAD_TIMEOUT_MAX = 900, 3 * 3600


def upload_bps(machine):
    return UPLOAD_BPS.get(machine.get("memory_model"), 1e9)


def load_timeout(lay, machine):
    """等模型起來的上限（秒）。一般放法 15 分鐘；用硬碟執行再加「搬進 GPU 預估時間的 1.5 倍」，最多 3 小時。"""
    if lay.get("mode") != "disk":
        return LOAD_TIMEOUT_BASE
    up = (lay.get("est_vram") or 0) * GIB / upload_bps(machine)
    return int(min(LOAD_TIMEOUT_MAX, max(LOAD_TIMEOUT_BASE, 600 + up * 1.5)))


def _load_end(slot_id, ok, message=""):
    with _LOAD_LOCK:
        rec = _LOAD.get(slot_id)
        if rec and rec["state"] == "loading":
            rec.update(state="ready" if ok else "failed", t1=time.time(), message=message[:300])
    if ok:
        gen_forget(slot_id)                 # 換了模型：舊的「生不出字」判定不適用，等下一輪重探


def proc_read_bytes(pid):
    """這個行程到目前讀了多少位元組（只有 Linux 有）。拿不到回 None。"""
    if OS != "linux" or not pid:
        return None
    text = load_text(f"/proc/{int(pid)}/io")
    if not text:
        return None
    vals = dict(re.findall(r"^(\w+):\s*(\d+)", text, re.M))
    got = [int(vals[k]) for k in ("rchar", "read_bytes") if k in vals]
    return max(got) if got else None


def process_exes():
    """[(PID, 執行檔完整路徑)…]：只列得到、也只需要這個帳號自己的行程。"""
    if OS == "linux":
        out = []
        for p in glob.glob("/proc/[0-9]*"):
            try:
                out.append((int(os.path.basename(p)), os.readlink(os.path.join(p, "exe"))))
            except OSError:
                continue
        return out
    if OS == "windows":
        _, text, _ = sh(["powershell", "-NoProfile", "-Command",
                         "Get-Process llama-server -ErrorAction SilentlyContinue | ForEach-Object { \"$($_.Id) $($_.Path)\" }"], timeout=20)
    else:
        _, text, _ = sh(["ps", "-axo", "pid=,comm="], timeout=10)
    return [(int(pid), exe) for pid, _, exe in (ln.strip().partition(" ") for ln in text.splitlines()) if pid.isdigit() and exe]


def unit_pids(reg=None):
    """每個欄位的服務正在用的PID。"""
    reg = reg or registry()
    units = {s["unit"] for s in reg["slots"] if s.get("unit")}
    return {pid for pid in map(_unit_pid, units) if pid}


def leftover_engines():
    """沒有任何欄位在用、卻還占著記憶體的推理引擎（上次沒收乾淨留下的）。只認xConsole自己裝在家目錄的那幾支執行檔。"""
    own = {os.path.normcase(os.path.realpath(x)) for x in llama_globs() if os.path.realpath(x).startswith(os.path.realpath(HOME) + os.sep)}
    found = [(pid, exe) for pid, exe in process_exes() if os.path.normcase(os.path.realpath(exe)) in own]
    used = unit_pids() if found else set()
    return [{"pid": pid, "name": os.path.basename(exe), "ram_gib": proc_rss_gib(pid)} for pid, exe in found if pid not in used]


def stop_leftover(pid):
    """結束一個殘留的引擎。結束前重新確認它真的是殘留的，別的程式一律不碰。"""
    if type(pid) is not int or pid not in {x["pid"] for x in leftover_engines()}:
        return 404, {"error": "這個引擎已經結束，或正被某個模型使用"}
    kill_tree(pid)
    return 200, {"ok": True}


def _unit_pid(unit):
    try:
        _, pid, _ = sysctl(unit, "show -p MainPID --value", timeout=10)
    except Exception:  # noqa: BLE001
        return None
    pid = (pid or "").strip()
    return int(pid) if pid.isdigit() and pid != "0" else None


def _load_log(rec, limit=2 << 20):
    """這一次載入之後寫進記錄檔的內容。llama.cpp 的服務寫自己的記錄檔；其他 systemd 服務看 journal。"""
    if rec.get("log") and rec.get("log_off") is not None:
        try:
            with open(rec["log"], "rb") as fh:
                fh.seek(0, os.SEEK_END)
                end = fh.tell()
                start = max(rec["log_off"], end - limit)
                fh.seek(start)
                return fh.read(end - start).decode("utf-8", "replace")
        except OSError:
            return ""
    if SYSTEMD and rec.get("unit") and rec.get("since"):
        try:
            flag = ["--user"] if unit_scope(rec["unit"]) == "user" else []
            _, out, _ = sh(["journalctl", *flag, "-u", unit_name(rec["unit"]), "--since", f"@{int(rec['since'])}",
                            "-n", "400", "--no-pager", "-o", "cat"], timeout=10)
            return out
        except ValueError:
            return ""
    return ""


def _port_ready(port):
    if not port:
        return False
    st = _http_json(f"http://127.0.0.1:{int(port)}/health", timeout=3)[0]
    if st == 200:
        return True
    if st in (0, 404):                     # 沒有 /health 的引擎（Strata）：模型清單回得出來就算好了
        return _http_json(f"http://127.0.0.1:{int(port)}/v1/models", timeout=3)[0] in (200, 401)
    return False


def load_progress(rec, pid=None, read_bytes=None, rss_gib=None, log_text="", ready=False, now=None):
    """把量到的數字換成畫面要的格式（純函式，測試直接餵數字）。"""
    now = now or time.time()
    total = rec.get("total") or 0
    elapsed = round(now - rec["t0"], 1)
    out = {"state": rec["state"], "stage": "prepare", "pct": None, "read_gib": None,
           "total_gib": round(total / GIB, 2) if total else None, "elapsed_sec": elapsed, "eta_sec": None,
           "message": rec.get("message") or ""}
    if rec["state"] == "ready":
        out.update(stage="done", pct=100.0, read_gib=out["total_gib"], eta_sec=0,
                   elapsed_sec=round((rec.get("t1") or now) - rec["t0"], 1))
        return out
    got = read_bytes
    if got is None and rss_gib:
        got = rss_gib * GIB                # 不是 Linux：用常駐記憶體估（統一記憶體機的 GPU 配置不一定算在裡面）
    if got is not None and total:
        out["read_gib"] = round(min(got, total) / GIB, 2)
        out["pct"] = round(min(99.0, 100.0 * got / total), 1)
    stage = "prepare"
    if pid and got:
        stage = "read"
    if ALLOC_RX.search(log_text or ""):
        stage = "alloc"
    if WARMUP_RX.search(log_text or ""):
        stage = "warmup"
    if ready or READY_RX.search(log_text or ""):
        stage = "done"
    if stage in ("alloc", "warmup", "done") and total:
        out.update(pct=100.0 if stage == "done" else max(out["pct"] or 0, 99.0), read_gib=out["total_gib"])
    if stage == "read" and out["pct"] and out["pct"] >= 2:
        out["eta_sec"] = round(elapsed * (100 - out["pct"]) / out["pct"])
    read_for = now - (rec.get("since") or rec["t0"])
    if stage == "read" and got is not None and read_for > 1:
        out["read_mbps"] = round(min(got, total or got) / read_for / 1e6, 1)
    out["hint"] = slow_load_hint(stage, out["pct"], out["read_mbps"] * 1e6 if out.get("read_mbps") is not None else None,
                                 read_for, rec.get("hdd"), rec.get("removable"))
    up_gib, up_bps = rec.get("upload_gib") or 0, rec.get("upload_bps") or 0
    if stage == "read" and up_gib and up_bps and (out["pct"] or 0) >= 99:
        # 用硬碟執行：檔案讀完之後還要從映射搬進 GPU，這段看不到位元組進度，照實測速度估
        stage = "upload"
        exp = up_gib * GIB / up_bps
        since = max(0.0, now - (rec.get("upload_t0") or now))
        out["upload_pct"] = round(min(99.0, 100.0 * since / exp), 1) if exp else None
        out["eta_sec"] = round(max(0.0, exp - since))
        cap = rec.get("timeout")
        out["message"] = (f"權重讀完了，正在搬進 GPU：約 {up_gib:.0f} GiB。用硬碟執行時這段走檔案映射，"
                          f"這台預估每秒約 {up_bps / 1e6:.0f} MB"
                          + (f"。比預估慢，仍在搬；等到 {int(cap // 60)} 分鐘還沒好會自動換回原本的設定"
                             if since > exp and cap else ""))
    # 失敗時回報「卡在哪一個階段」：輪詢時記下的最後一個階段
    out["stage"] = stage if rec["state"] == "loading" else (rec.get("stage") or stage)
    return out


LOG_KEYISH_RX = re.compile(r"(?i)((?:api[-_]?key|token|password|secret|bearer)[\s=:\"']+)\S+")


def last_log_line(text):
    """記錄檔最後一行有字的（載入中給畫面看「它現在在做什麼」）；像金鑰的值遮掉、太長截斷。"""
    for ln in reversed((text or "").splitlines()[-50:]):
        ln = ln.strip()
        if ln:
            return LOG_KEYISH_RX.sub(r"\1[已遮罩]", ln)[:300]
    return ""


def slot_progress(slot_id):
    slot = _slot(slot_id)
    if not slot:
        return 404, {"error": "沒有這個欄位"}
    with _LOAD_LOCK:
        rec = dict(_LOAD.get(slot_id) or {})
    now = time.time()
    if not rec or (rec["state"] != "loading" and now - (rec.get("t1") or now) > LOAD_KEEP):
        # 沒有進行中的換模型：照服務本身的狀態回
        st = unit_state(slot["unit"]) if slot.get("unit") else "none"
        port = (slot_config(slot) or {}).get("port") or slot.get("port")
        if st == "active" and _port_ready(port):
            return 200, {"state": "ready", "stage": "done", "pct": 100.0, "read_gib": None, "total_gib": None,
                         "elapsed_sec": None, "eta_sec": None, "message": ""}
        state = {"activating": "loading", "active": "loading", "failed": "failed"}.get(st, "idle")
        return 200, {"state": state, "stage": "prepare" if state == "loading" else None, "pct": None, "read_gib": None,
                     "total_gib": None, "elapsed_sec": None, "eta_sec": None,
                     "message": "服務起來了，還在載入" if state == "loading" else ""}
    if rec["state"] != "loading":
        return 200, load_progress(rec, now=now)
    if not rec.get("since"):
        return 200, {**load_progress(rec, now=now), "message": "檢查記憶體、準備設定"}
    pid = None
    if rec.get("unit"):
        try:
            pid = SUP._pid(unit_name(rec["unit"])) if not SYSTEMD else _unit_pid(rec["unit"])
        except ValueError:
            pid = None
    rb = proc_read_bytes(pid)
    rss = proc_rss_gib(pid) if rb is None and pid else None
    text = _load_log(rec)
    out = load_progress(rec, pid, rb, rss, text, ready=_port_ready(rec.get("port")) if pid else False, now=now)
    out["last_line"] = last_log_line(text)
    if slot.get("kind") in SIDE_KINDS and out["stage"] in ("prepare", "read"):
        # 引擎自己說載到幾成：Basalt 用直接讀取的方式載權重、另外兩套的權重在閘口的子行程裡，從行程讀取量看會失準
        h = _http_json(f"http://127.0.0.1:{int(rec.get('port') or 0)}/health", key=_api_parts(slot)[2], timeout=3)[1]
        if isinstance(h, dict) and isinstance(h.get("percent"), (int, float)):
            out.update(pct=float(h["percent"]), stage="read")
        elif slot["kind"] in GATE_KINDS:
            out.update(pct=None, eta_sec=None)
        if isinstance(h, dict) and isinstance(h.get("stage"), str):
            out["message"] = h["stage"][:200]
    with _LOAD_LOCK:
        if slot_id in _LOAD and _LOAD[slot_id]["state"] == "loading":
            _LOAD[slot_id]["stage"] = out["stage"]
            if out["stage"] == "upload" and not _LOAD[slot_id].get("upload_t0"):
                _LOAD[slot_id]["upload_t0"] = now
    return 200, out


QUANT_RX = re.compile(r"[-_.]((?:UD-)?(?:I?Q\d\w*|TQ\d\w*|F16|BF16|MXFP4\w*))$", re.I)   # TQ1_0／TQ2_0：三元量化


# 訓練平台匯出的檔頭名稱是工作代號（Prep_20260923034110369652），給人看要改用檔名
JOB_NAME_RX = re.compile(r"[A-Za-z]{1,16}[_-]?\d{12,}")
# 合併、轉檔工具常把檔頭名稱留成「Merged」「Model」這類通稱，拿來當名稱使用者認不出是哪一顆
GENERIC_NAME_RX = re.compile(r"(?i)(merged?|model|output|base|checkpoint|final|untitled|hf)([ _-]?model)?|gguf[ _-]src[\w -]*")


def pretty_model(native):
    """從權重檔名取給人看的模型名稱與量化：
    Qwen3.8-Flash-Next-UD-IQ4_XS-00001-of-00003.gguf → ("Qwen3.8-Flash-Next", "UD-IQ4_XS")。
    （以前直接拿資料夾名，畫面就顯示成 unsloth-UD-IQ4_XS，看不出是哪顆模型。）"""
    base = re.sub(r"-\d{5}-of-\d{5}$", "", os.path.basename(native).removesuffix(".gguf").removesuffix(".strata"))
    m = QUANT_RX.search(base)
    return (base[:m.start()], m.group(1)) if m else (base, None)


def set_model(slot_id, pack, native, force=False, extra_free=None, revert=True, ctx=None, lan=None, vision=None):
    """把某個欄位換成另一顆模型：先驗證成套、備份、改設定、重啟，失敗自動還原。
    revert=False：欄位原本沒有在跑的模型（剛裝好第一次起），失敗就停下來，不必再拿同一份設定重起一次。
    ctx、lan、vision：上下文長度、區網存取與看圖，沒給就沿用欄位原本的。"""
    if vision is not None and not isinstance(vision, bool):
        return 400, {"error": "看圖只能是開或關"}
    if ctx is not None and not (isinstance(ctx, int) and STRATA_CTX[0] <= ctx <= STRATA_CTX[1]):
        return 400, {"error": f"上下文長度要在 {STRATA_CTX[0]:,}～{STRATA_CTX[1]:,} 之間"}
    reg = registry()
    slot = next((x for x in reg["slots"] if x["id"] == slot_id), None)
    if not slot or not slot.get("config"):
        return 404, {"error": f"{slot_id} 沒有可改的設定檔"}

    want = (os.path.realpath(pack or ""), os.path.realpath(native or ""))
    pick = next((m for m in (catalog_for(slot, reg).get("models") or [])
                 if os.path.realpath(m["native"]) == want[1] and (not pack or os.path.realpath(m["pack"]) == want[0])), None)
    if not pick:
        # 只接受掃描掃得到的組合，避免有人用這支 API 指到任意路徑
        return 400, {"error": "這個組合不在本機掃到的模型清單內"}
    if not pick["has_tokenizer"]:
        return 400, {"error": f"{pick['name']} 的 pack 裡沒有 tokenizer，換過去會起不來"}

    # ⚠️ 准入試算要用「要換過去那顆」的大小，不是欄位上為舊模型估的數字。
    # 實際踩到：Coder 的 experts.bin 只有 23.4 GiB，比現用的小得多，
    # 卻因為沿用舊模型的 14 GiB 估值而被擋下來。
    reg2 = registry()
    for sl in reg2["slots"]:
        if sl["id"] == slot_id:
            sl["est_ram_gib"] = pick.get("est_ram_gib", sl.get("est_ram_gib"))
            sl["est_vram_gib"] = pick.get("est_vram_gib", sl.get("est_vram_gib"))
    save_json(REGISTRY, reg2)

    if not pick.get("config_file"):
        return 400, {"error": f"{pick['name']} 沒有對應的 strata-<名稱>.json 設定檔。"
                              f"換模型要換的是一整份設定（--ple-gguf、--expert-profile 每顆都不同），"
                              f"請先用 setup.sh 安裝這顆模型產生它。"}

    old_cfg = load_json(slot["config"], None)
    if old_cfg is None:
        return 500, {"error": "讀不到現用設定檔"}
    new_cfg = load_json(pick["config_file"], None)
    if new_cfg is None:
        return 500, {"error": f"讀不到 {pick['config_file']}"}
    backup = slot["config"] + f".bak-model-{int(time.time())}"
    save_json(backup, old_cfg)

    # 以該模型自己的設定為底，只覆寫「跟這台機器有關、不跟模型有關」的項目：
    # 引擎執行檔與函式庫路徑（我們自己編的 build-145 ＋ 系統 ROCm 執行，
    # setup 會寫成 TheRock 的路徑，那個編得動但跑不起來）、服務埠、並行數。
    # xConsole 自己裝的 Strata：引擎路徑跟著每顆模型自己的設定（setup 會依模型挑不同的引擎），上下文長度沿用欄位的
    managed = bool(slot.get("strata_managed"))
    for key in ("port", "parallel", "fit_max_tokens", "host", "api_key", "max_tokens") + (() if managed else ("exe", "lib_dirs")):
        if key in old_cfg:
            new_cfg[key] = old_cfg[key]
    if new_cfg.get("api_key"):
        new_cfg["api_key"] = str(new_cfg["api_key"]).strip()        # 結尾換行會讓用戶端判定金鑰無效
    if managed:
        strata_set_arg(new_cfg, strata_ctx_flag(new_cfg), ctx or (strata_config(slot["config"]) or {}).get("max_context"))
    elif ctx:
        strata_set_arg(new_cfg, strata_ctx_flag(new_cfg), ctx)
    strata_set_vision(new_cfg, STRATA_NO_VISION not in old_cfg if vision is None else vision)
    auto_key = None
    if lan is not None:
        new_cfg["host"] = "0.0.0.0" if lan else "127.0.0.1"
        auto_key = lan_key(new_cfg["host"], _first_key(new_cfg.get("api_key")), old_cfg.get("host") or "0.0.0.0")
        if auto_key:
            new_cfg["api_key"] = auto_key
    # 使用者在網頁上自己取過 API 模型名稱，就沿用（IDE 那邊不必跟著改）；沒取過就用新模型自己的名稱
    if slot.get("api_model_name"):
        new_cfg["model_name"] = slot["api_model_name"]
    new_cfg["log"] = old_cfg.get("log", new_cfg.get("log"))
    save_json(slot["config"], new_cfg)
    os.chmod(slot["config"], 0o600)          # 可能帶著 API 金鑰

    verdict = admit(slot_id, extra_free=extra_free)
    if not verdict["allow"] and not force:
        save_json(slot["config"], load_json(backup, {}))
        reg3 = registry()
        for sl in reg3["slots"]:
            if sl["id"] == slot_id:
                sl["est_ram_gib"] = slot.get("est_ram_gib")
                sl["est_vram_gib"] = slot.get("est_vram_gib")
        save_json(REGISTRY, reg3)
        return 409, {"error": "擋下來了，設定已還原", "admit": verdict}

    sysctl(slot["unit"], "reset-failed", timeout=20)   # 清掉先前的重啟限流，否則 start 會被擋
    _load_begin(slot_id, pick["native"], slot.get("log"), slot["unit"], (new_cfg or {}).get("port") or slot.get("port"))
    _load_mark(slot_id)
    rc, out, err = sysctl(slot["unit"], "restart")
    ok, why = wait_healthy(slot, seconds=900 if managed else 240)
    _load_end(slot_id, ok, "" if ok else f"{pick['name']} 載不起來（{why}），正在還原")
    if not ok and not revert:
        sysctl(slot["unit"], "stop")
        return 500, {"error": f"{pick['name']} 起不來（{why}）" + strata_start_hint(slot), "reverted": False}
    if not ok:
        # ⚠️ 不可以只看 systemctl 的回傳值：Type=simple 的 unit 只要被接受就回 0，
        # 載模型失敗是幾秒後才退出的（實際踩到：回傳成功但服務其實已經死了，
        # 自動還原沒觸發，.27 的引擎就那樣躺在那裡）。
        save_json(slot["config"], load_json(backup, {}))
        sysctl(slot["unit"], "reset-failed", timeout=20)
        sysctl(slot["unit"], "restart")
        back_ok, _ = wait_healthy(slot, seconds=240)
        return 500, {"error": f"{pick['name']} 載不起來（{why}），已還原成原本的模型"
                              + ("" if back_ok else "，但原本那顆也還沒起來，請查記錄"),
                     "reverted": True, "restored_ok": back_ok}
    reg = registry()
    for sl in reg["slots"]:
        if sl["id"] == slot_id:
            sl["model"], quant = pretty_model(pick["native"])
            if quant:
                sl["quant"] = quant
            sl["caps"] = model_caps(sl, {"vision": strata_vision(new_cfg)})
            sl.pop("api_last_test", None)
    reg["measure"].pop(slot_id, None)   # 換了模型，舊的速度實測不再代表它
    save_json(REGISTRY, reg)
    time.sleep(8)                        # 等它把權重載進去再量，不然量到載入中的瞬間
    record_model_measure(slot_id, pick["name"])
    return 200, {"ok": True, "model": pretty_model(pick["native"])[0], "folder": pick["name"], "backup": backup,
                 "api_model_name": new_cfg.get("model_name"), **({"api_key": auto_key} if auto_key else {})}


# ---------------------------------------------------------------- API 串接
# 換完模型之後，IDE（GitHub Copilot、OpenCode、Continue、Cline…）與其他服務要知道四件事：
# 打哪個網址、模型名稱叫什麼、上下文多長、要不要金鑰。這一段負責讀、改、實測。

API_NAME_RX = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,79}")
API_URL_RX = re.compile(r"https?://[A-Za-z0-9.\-\[\]:]+(/[A-Za-z0-9._~/-]*)?")


def _slot(slot_id):
    return next((x for x in registry()["slots"] if x["id"] == slot_id), None)


def _first_key(v):
    if isinstance(v, list):
        return next((str(x) for x in v if str(x).strip()), "")
    return str(v or "").split(",")[0].strip()


def _local_ip():
    """對外網卡的 IP（跟 ip route get 1.1.1.1 的 src 同一個）。UDP connect 不送任何封包，三個系統都能用。"""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as so:
            so.connect(("1.1.1.1", 80))
            return so.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def _http_json(url, body=None, key="", timeout=8):
    """打本機的模型服務。回 (狀態碼, JSON 或 None, 毫秒)。連不上回 (0, None, 毫秒)。"""
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET",
                                 headers={"Content-Type": "application/json",
                                          **({"Authorization": f"Bearer {key}"} if key else {})})
    t0 = time.time()
    try:
        with LOCAL.open(req, timeout=timeout) as resp:
            return resp.status, json.load(resp), int((time.time() - t0) * 1000)
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.load(exc), int((time.time() - t0) * 1000)
        except Exception:  # noqa: BLE001
            return exc.code, None, int((time.time() - t0) * 1000)
    except Exception:  # noqa: BLE001
        return 0, None, int((time.time() - t0) * 1000)


def _api_parts(slot):
    """回 (可改的設定檔內容或 None, 埠, 金鑰)。Strata 與 llama.cpp 的設定檔格式不同，名稱欄位也不同，
    這裡統一成同一組鍵（model_name、max_tokens），寫回時再轉回各自的格式（_api_write）。"""
    cfg = slot_config(slot) or {}
    if slot.get("kind") == "strata" and slot.get("config"):
        raw = load_json(slot["config"], None)
        key = _first_key((raw or {}).get("api_key"))
    elif slot.get("kind") in FILE_KINDS and slot.get("config"):
        raw = load_json(slot["config"], None)
        key = llama_key(raw)
        if raw is not None:
            raw = {**raw, "model_name": raw.get("alias")}
    else:
        raw, key = None, ""
    port = (raw or {}).get("port") or cfg.get("port") or slot.get("port")
    return raw, port, key


def _no_key_blocked(port):
    """沒帶金鑰打不打得進去。用 POST 對話端點測：llama.cpp 的 /v1/models 本來就不需要金鑰，拿它測會誤判。"""
    st, _, _ = _http_json(f"http://127.0.0.1:{int(port)}/v1/chat/completions", body={}, timeout=8)
    return st == 401, st


def api_info(slot_id, brief=False):
    """brief：API 串接清單頁只要網址、模型名與實測結果，不算執行設定（那一段要對每種上下文試算准入，最慢）。"""
    slot = _slot(slot_id)
    if not slot or not slot.get("unit"):
        return 404, {"error": "沒有這個欄位"}
    raw, port, key = _api_parts(slot)
    if not port:
        return 400, {"error": "這個欄位沒有對外的 API 埠"}
    st, models, _ = _http_json(f"http://127.0.0.1:{int(port)}/v1/models", key=key, timeout=5)
    served = []
    for m in (models or {}).get("data") or []:
        arch = m.get("architecture") or {}
        served.append({"id": m.get("id"), "ctx": (m.get("meta") or {}).get("n_ctx"),
                       "vision": "image" in (arch.get("input_modalities") or [])})
    cfg = slot_config(slot) or {}
    reg = registry()
    ip = reg["machine"].get("ip") or _local_ip()
    strata = slot.get("kind") == "strata" and raw is not None
    llama = slot.get("kind") == "llama" and raw is not None
    side = slot.get("kind") in SIDE_KINDS and raw is not None
    return 200, {
        "slot": slot_id, "role": slot.get("role"), "tier": slot.get("tier", ""),
        "model": slot.get("model"), "kind": slot.get("kind"), "critical": bool(slot.get("critical")),
        "editable": strata or llama or side, "engine": slot.get("kind"), "port": int(port),
        "bind": (raw or {}).get("host") or "0.0.0.0",
        "default_url": f"http://{ip}:{int(port)}/v1",
        "public_url": slot.get("api_public_url") or f"http://{ip}:{int(port)}/v1",
        "public_url_custom": bool(slot.get("api_public_url")),
        "model_name": (raw or {}).get("model_name") or (served[0]["id"] if served else None),
        "online": st == 200 and bool(served), "status": st, "served": served,
        "max_context": cfg.get("max_context") or (served[0]["ctx"] if served else None),
        "max_tokens": (raw or {}).get("max_tokens"),
        "fit_max_tokens": bool(cfg.get("fit_max_tokens")),
        "parallel": cfg.get("parallel"),
        "api_key_set": bool(key),
        # 這幾套同時講三種方言；llama.cpp 與 MLX 只保證 OpenAI 那種
        "dialects": ["openai", "anthropic", "responses"] if raw is not None and slot.get("kind") in THREE_DIALECTS else ["openai"],
        # llama.cpp 與 MLX 能不能呼叫工具要看模型自己的對話範本，實測那一項會告訴你
        "tools": True if raw is not None and slot.get("kind") in THREE_DIALECTS else None,
        "vision": any(m["vision"] for m in served),
        "last_test": slot.get("api_last_test"),
        "run": run_options(slot, raw) if llama and not brief else None,
    }


RUN_CTX = (8192, 16384, 32768, 65536, 131072, 262144, 524288, 1048576)


def run_options(slot, raw):
    """執行設定頁：每一種上下文長度載下去放不放得下（用准入同一條公式試算，不動真的設定）。"""
    cfg = slot_config(slot) or {}
    eff = effective_perf(raw)
    prof = kv_scaled(_profile_cached(raw.get("model", "")) or {}, eff["kv"], eff["fa"])   # 每種上下文都照現在的KV精度試算
    par = int(cfg.get("parallel") or 1)
    top = prof.get("ctx_train") or max(RUN_CTX)
    out = []
    reg, hw = registry(), hardware()          # 五種上下文共用同一份硬體量測：每次重查 GPU 與服務狀態要好幾秒
    for ctx in [c for c in RUN_CTX if c <= top] or [min(RUN_CTX)]:
        per = kv_per_token(prof, ctx) if prof else None
        what = {**cfg, "max_context": ctx, **({"kv_bytes_per_cell": int(per)} if per else {})}
        v = admit(slot["id"], reg=reg, hw=hw, cfg_override=what)
        worst = min([d.get("worst") for d in (v.get("pools") or {}).values() if isinstance(d, dict) and "worst" in d] or [None],
                    key=lambda x: x if x is not None else 1e9)
        out.append({"ctx": ctx, "kv_gib": round(llama_kv_gib(prof, ctx, par), 2) if prof else None, "allow": v["allow"],
                    "worst_gib": worst, "reason": (v.get("reasons") or [None])[0]})
    size = sum(os.path.getsize(x) for x in shard_paths(raw["model"]) if os.path.exists(x)) / GIB if raw.get("model") else 0
    key = measure_key(raw.get("model") or "", raw.get("engine"))
    load = (registry().get("load_sec") or {}).get(key)
    real = os.path.realpath(raw.get("model") or "")
    store = max((x for x in storage_choices() if real.startswith(x["mount"].rstrip("/\\") + os.sep) or real == x["mount"]),
                key=lambda x: len(x["mount"]), default=None)
    lay = _run_layout(slot, raw, prof, size, int(cfg.get("max_context") or raw.get("ctx") or 4096), par, hw)
    mm = registry()["machine"].get("memory_model", "discrete")
    return {"options": out, "ctx_train": prof.get("ctx_train"), "size_gib": round(size, 1), "load_sec": load,
            "split": lay["split"] if lay else None, "mode": lay["mode"] if lay else None,
            "tiered": bool(lay and lay.get("tiered")), "cpu_moe": (lay or {}).get("cpu_moe") or 0,
            "disk_mode": bool(raw.get("disk")), "disk_allowed": True,
            "disk_needed": bool(lay and lay["mode"] == "disk"),
            "disk_note": DISK_SPLIT_NOTE if mm == "unified_split" else None,
            # 用硬碟執行時不會套用的自訂引數（會關掉檔案映射或鎖住記憶體）：畫面講清楚，不是默默丟掉
            "disk_ignored_args": sorted({t.split("=", 1)[0] for t in llama_custom_args(raw)} & DISK_UNSAFE_ARGS)
            if lay and lay["mode"] == "disk" else [],
            "bandwidth_gbs": chip().get("bandwidth_gbs"), "hdd": (store or {}).get("hdd"),
            "profile": {k: prof.get(k) for k in ("active_frac", "layers", "moe", "arch")},
            "measured_tok_s": ((registry().get("speed") or {}).get(key) or {}).get("tok_s"),
            "speed_factor": registry()["machine"].get("speed_factor"),
            "speed_fit": registry()["machine"].get("speed_fit"),
            "cmd": llama_cmd_text(raw) if raw.get("exe") and raw.get("model") else None,
            "extra_args": " ".join(shlex.quote(t) for t in llama_custom_args(raw)),
            "auto_layers_off": bool({t.split("=", 1)[0] for t in llama_custom_args(raw)} & LLAMA_AUTO_LAYERS),
            "thinking": raw.get("reasoning") or "auto", "lan": (raw.get("host") or "0.0.0.0") != "127.0.0.1",
            "thinking_supported": bool(reasoning_args(raw["exe"], "off")) if raw.get("exe") else False}


def _run_layout(slot, raw, prof, size_gib, ctx, par, hw=None):
    """執行設定頁的分層：照目前這台剩下的記憶體試算一般放法；放不下而且這台允許，再試用硬碟的放法。"""
    if not raw.get("model") or not size_gib or not prof:
        return None
    reg = registry()
    side = {k: round(os.path.getsize(raw[f]) / GIB, 2) if raw.get(f) and os.path.exists(raw[f]) else 0.0
            for k, f in (("mmproj_gib", "mmproj"), ("mtp_gib", "mtp_file"))}
    m = {**prof, "size_gib": size_gib, "mmproj_gib": extra_gib(side, effective_perf(raw))}
    hw = hw if hw is not None else hardware()
    p = pools(reg, hw)
    cards = p["gpus"]
    back_v, back_r = _usage_reclaim(slot, hw) if _alive(slot) else (0.0, 0.0)
    lay = llama_layout(m, reg["machine"], cards, slot.get("gpu_ids"), ctx, par, back_v)
    mm = reg["machine"].get("memory_model", "discrete")
    if mm == "unified_single":
        room = p["unified"]["free_gib"] + max(back_v, back_r) - floors(reg["machine"])["ram"]
        fits = lay["split"]["gpu"] <= room
    else:
        fits = (not cards or lay["est_vram"] + lay["kv"] <= p["vram"]["free_gib"] + back_v - floors(reg["machine"])["vram"]) \
            and lay["est_ram"] <= p["ram"]["free_gib"] + back_r - floors(reg["machine"])["ram"]
    if fits:
        return lay
    dl = disk_layout(m, reg["machine"], cards, slot.get("gpu_ids"), ctx, par, back_v, ram_pool()["free_gib"] + back_r)
    return dl or lay


SPEED_EFF, SPEED_LAYER_MS, SPEED_DEFAULT_BW = 0.6, 0.1, 50   # 跟 console/recommend.py 的 EFFICIENCY、LAYER_MS、DEFAULT_RAM_BW 一致
_SPEED_LAST = {}
_SPEED_SEEN = {}


def estimate_decode(prof, size_gib, machine):
    """公式估的生成速度（全部放進快速層時）：跟推薦清單同一條公式，拿來跟實測比出校正倍數。"""
    c = chip(machine)
    bw = c.get("bandwidth_gbs") or c.get("ram_bandwidth_gbs") or SPEED_DEFAULT_BW
    act = prof.get("active_frac") or 1.0
    t = size_gib * act * GIB / (SPEED_EFF * bw * 1e9) + (prof.get("layers") or 0) * SPEED_LAYER_MS / 1000
    return 1 / t if t > 0 else None


def fit_speed(points, bw):
    """用這台實測過的幾顆模型，擬合兩個數：頻寬效率、每層固定開銷（毫秒）。
    每個 token 的時間 ＝ 讀的位元組 ÷（效率 × 頻寬）＋ 層數 × 每層開銷。
    單一倍數分不開這兩項：小模型卡在固定開銷、大模型卡在頻寬，只用小模型校正會把大模型估錯（HP 筆電實測）。
    要至少兩顆、讀的量差兩倍以上才分得開；不夠回 None，退回單一校正倍數。"""
    pts = [(r * GIB / (bw * 1e9), lay / 1000, 1 / s) for r, lay, s in points if r and lay and s and bw]
    if len(pts) < 2 or max(p[0] for p in pts) < 2 * min(p[0] for p in pts):
        return None
    sxx = sum(x * x for x, _, _ in pts)
    sxy = sum(x * y for x, y, _ in pts)
    syy = sum(y * y for _, y, _ in pts)
    sxt = sum(x * t for x, _, t in pts)
    syt = sum(y * t for _, y, t in pts)
    det = sxx * syy - sxy * sxy
    a, b = ((sxt * syy - syt * sxy) / det, (syt * sxx - sxt * sxy) / det) if det > 1e-15 else (0.0, -1.0)
    if a <= 0 or b < 0:                 # 開銷算出負的（量測雜訊）：全部算在頻寬上
        a, b = sxt / sxx, 0.0
    if a <= 0:
        return None
    return {"eff": round(min(1.5, max(0.1, 1 / a)), 3), "layer_ms": round(min(3.0, b), 3),
            "n": len(pts), "bw": bw}


def record_speed(slot_id, tok_s, n_tokens):
    """一次對話的實測生成速度：記在這顆模型上（模型庫顯示實測值）。
    一般放法（全部放進快速層、沒有搬專家、沒有用硬碟）時，另外跟公式估的比，更新這台的校正倍數。
    太短的回答（不到 32 個 token）不算，啟動成本會讓數字偏低。最多每 20 秒寫一次登錄檔。"""
    if not tok_s or not n_tokens or n_tokens < 32 or not 0.01 < tok_s < 100000:
        return
    slot = _slot(slot_id) or {}
    raw = (load_json(slot.get("config"), {}) or {}) if slot.get("kind") in FILE_KINDS and slot.get("config") else {}
    key = measure_key(raw["model"], slot.get("kind")) if raw.get("model") else f"{slot.get('kind')}:{slot.get('model')}"
    # 載入後的第一個回答不算：Vulkan／Metal 第一次要編譯著色器，HP 實測第一次 22.6、第二次 47.6 tok/s
    loaded = (_LOAD.get(slot_id) or {}).get("t0") or 0
    seen = _SPEED_SEEN.get((slot_id, key))
    if seen is None or seen < loaded:
        _SPEED_SEEN[(slot_id, key)] = time.time()
        return
    now = time.time()
    if now - _SPEED_LAST.get(key, 0) < 5:
        return
    _SPEED_LAST[key] = now
    with REG_LOCK:
        reg = registry()
        sp = reg.setdefault("speed", {}).setdefault(key, {})
        sp["tok_s"] = round(tok_s if not sp.get("tok_s") else 0.7 * sp["tok_s"] + 0.3 * tok_s, 2)
        by = sp.setdefault("by_spec", {})
        mode = effective_perf(raw)["spec"] or "off"
        by[mode] = round(tok_s if not by.get(mode) else 0.7 * by[mode] + 0.3 * tok_s, 2)
        sp["n"] = int(sp.get("n") or 0) + 1
        sp["at"] = int(now)
        normal = slot.get("kind") == "llama" and raw.get("model") and not raw.get("disk") and not raw.get("cpu_moe") and int(raw.get("ngl", 999)) >= 999 \
            and not llama_custom_args(raw, reg)
        if normal:
            prof = _profile_cached(raw["model"]) or {}
            size = sum(os.path.getsize(x) for x in shard_paths(raw["model"]) if os.path.exists(x)) / GIB
            est = estimate_decode(prof, size, reg["machine"]) if prof and size else None
            if est:
                f = max(0.2, min(5.0, tok_s / est))
                m = reg["machine"]
                m["speed_factor"] = round(f if not m.get("speed_factor") else 0.7 * m["speed_factor"] + 0.3 * f, 3)
                m["speed_factor_n"] = int(m.get("speed_factor_n") or 0) + 1
                # 擬合用的點只收一般放法量到的（用硬碟、搬專家的速度不是同一條公式）
                sp["fit_tok_s"] = round(tok_s if not sp.get("fit_tok_s") else 0.7 * sp["fit_tok_s"] + 0.3 * tok_s, 2)
                sp["read_gib"] = round(size * (prof.get("active_frac") or 1.0), 3)
                sp["layers"] = prof.get("layers")
                c = chip(m)               # 頻寬跟 estimate_decode 取同一個（沒 GPU 的機器用系統記憶體頻寬）
                fit = fit_speed([(v.get("read_gib"), v.get("layers"), v.get("fit_tok_s")) for v in reg["speed"].values()],
                                c.get("bandwidth_gbs") or c.get("ram_bandwidth_gbs") or SPEED_DEFAULT_BW)
                if fit:
                    m["speed_fit"] = fit
                else:
                    m.pop("speed_fit", None)
        save_json(REGISTRY, reg)


def measure_key(path, engine=None):
    """實測值記在哪個名字底下。Magnitude跟llama.cpp用同一個GGUF，快慢卻不同，要分開記。"""
    return os.path.abspath(path) + ("#magnitude" if engine == "magnitude" else "")


def record_load(model_path, seconds, engine=None):
    """記下這顆模型實際載入花了幾秒（執行設定頁顯示「上次載入 N 秒」，是實測不是估的）。"""
    with REG_LOCK:
        r = registry()
        r.setdefault("load_sec", {})[measure_key(model_path, engine)] = round(seconds)
        save_json(REGISTRY, r)


def _set_slot_fields(slot_id, **fields):
    reg = registry()
    for sl in reg["slots"]:
        if sl["id"] == slot_id:
            for k, v in fields.items():
                if v is None:
                    sl.pop(k, None)
                else:
                    sl[k] = v
    save_json(REGISTRY, reg)


def api_settings(slot_id, body, force=False):
    """網頁改 API 設定。對外網址只記在登錄檔（不重啟）；其餘寫進模型設定檔並重啟，
    重啟後要真的用新名稱、新金鑰打得通才算數，否則換回原本的設定。"""
    slot = _slot(slot_id)
    if not slot or not slot.get("unit"):
        return 404, {"error": "沒有這個欄位"}
    raw, port, key = _api_parts(slot)
    if not port:
        return 400, {"error": "這個欄位沒有對外的 API 埠"}
    errors = []

    url = body.get("public_url")
    if url is not None:
        url = str(url).strip().rstrip("/")
        if url and (len(url) > 200 or not API_URL_RX.fullmatch(url)):
            errors.append("對外網址格式不對，例：http://ai.example.com:8081/v1")

    want = {}
    if raw is not None:
        if "model_name" in body:
            nm = str(body.get("model_name") or "").strip()
            if not API_NAME_RX.fullmatch(nm):
                errors.append("模型名稱只能用英數字與 . _ - : /，1～80 字")
            elif nm != raw.get("model_name"):
                want["model_name"] = nm
        cur_ctx = (slot_config(slot) or {}).get("max_context")
        ctx = cur_ctx
        if body.get("max_context") not in (None, ""):
            try:
                ctx = int(body["max_context"])
            except (TypeError, ValueError):
                ctx = -1
            if not 2048 <= ctx <= 1048576:
                errors.append("上下文長度要在 2,048～1,048,576 之間")
            elif ctx != cur_ctx:
                want["max_context"] = ctx
        if "max_tokens" in body:
            mt = body.get("max_tokens")
            if mt in (None, "", 0):
                if raw.get("max_tokens") is not None:
                    want["max_tokens"] = None
            else:
                try:
                    mt = int(mt)
                except (TypeError, ValueError):
                    mt = -1
                if not 256 <= mt <= 131072 or (ctx and mt >= ctx):
                    errors.append("單次輸出上限要在 256～131,072 之間，而且要小於上下文長度")
                elif mt != raw.get("max_tokens"):
                    want["max_tokens"] = mt
        if "thinking" in body:
            if slot.get("kind") not in FILE_KINDS:
                errors.append("這個欄位的引擎不能在這裡改思考模式")
            else:
                th = body.get("thinking")
                if th is not None:
                    if th not in ("on", "off", "auto"):
                        errors.append("思考模式只能是 on、off、auto")
                    elif th != (raw.get("reasoning") or "auto"):
                        want["thinking"] = th
        if "lan" in body:
            # 區網存取：關掉＝模型只聽 127.0.0.1，外面只能經主控台的加密入口（/v1）連。Strata 的設定檔一樣有 host
            host = "0.0.0.0" if body.get("lan") else "127.0.0.1"
            if host != (raw.get("host") or "0.0.0.0"):
                want["lan"] = host
        if "extra_args" in body:
            if slot.get("kind") != "llama":
                errors.append("自訂啟動引數只有 llama.cpp 的欄位能設")
            else:
                toks, err = parse_llama_args(body.get("extra_args"))
                if err:
                    errors.append(err)
                elif toks != llama_custom_args(raw):
                    want["extra_args"] = toks
        k = body.get("key")
        if k not in (None, "keep"):
            if k == "none":
                if key:
                    want["api_key"] = None
            elif k == "new":
                want["api_key"] = new_api_key()
            else:
                errors.append("金鑰的選項不對")
        if "lan" in want and k in (None, "keep"):
            auto = lan_key(want["lan"], key, raw.get("host") or "0.0.0.0")
            if auto:
                want["api_key"] = auto
        if slot.get("kind") == "basalt" and want.get("max_tokens"):
            errors.append("Basalt沒有輸出上限的設定，請在使用的工具裡設定")
        if slot.get("kind") in SIDE_KINDS and not want.get("api_key", key) and want.get("lan", raw.get("host")) != "127.0.0.1":
            errors.append(f"{engine_name(slot['kind'])}開放給區網時一定要有金鑰；不要金鑰的話，先關掉區網存取")
    elif any(x in body for x in ("model_name", "max_context", "max_tokens", "key")):
        errors.append("這個欄位的服務不是由 xConsole 管理設定檔，只能改對外網址")
    if errors:
        return 400, {"error": "；".join(errors), "errors": errors}

    if url is not None:
        _set_slot_fields(slot_id, api_public_url=url or None)
    if not want:
        return 200, {"ok": True, "restarted": False, "message": "已儲存" if url is not None else "沒有變更"}

    if slot.get("kind") in SIDE_KINDS and "max_context" in want:
        # 上下文變了，放進顯示卡與系統記憶體的量要重算，走換模型那一套（失敗會自己換回來）
        code, out = set_side_model(slot, raw, want.pop("max_context"), force=force)
        if code != 200 or not want:
            return code, out if code != 200 else {"ok": True, "restarted": True, "changed": ["max_context"], "message": "已套用並重啟"}
        slot = _slot(slot_id)
        raw, port, _ = _api_parts(slot)
    if slot.get("kind") in FILE_KINDS:
        return _api_apply_llama(slot, raw, port, want, force)
    old = dict(raw)
    new = dict(raw)
    for k, v in want.items():
        if k == "lan":
            new["host"] = v
        elif k == "max_context":
            new["args"] = list(new.get("args") or [])
            strata_set_arg(new, strata_ctx_flag(new), v)
        elif v is None:
            new.pop(k, None)
        else:
            new[k] = v
    backup = slot["config"] + f".bak-api-{int(time.time())}"
    save_json(backup, old)
    os.chmod(backup, 0o600)
    save_json(slot["config"], new)
    os.chmod(slot["config"], 0o600)          # 設定檔裡有金鑰

    def revert(msg, extra=None):
        save_json(slot["config"], old)
        sysctl(slot["unit"], "reset-failed", timeout=20)
        sysctl(slot["unit"], "restart")
        back_ok, _ = wait_healthy(slot, seconds=240)
        return 500, {"error": msg + "，已換回原本的設定" + ("" if back_ok else "，但原本的也還沒起來，請查記錄"),
                     "reverted": True, "restored_ok": back_ok, **(extra or {})}

    if "max_context" in want:
        verdict = admit(slot_id)
        if not verdict["allow"] and not force:
            save_json(slot["config"], old)
            return 409, {"error": "上下文調大之後記憶體不夠，設定已還原", "admit": verdict}

    sysctl(slot["unit"], "reset-failed", timeout=20)
    sysctl(slot["unit"], "restart")
    ok, why = wait_healthy(slot, seconds=240)
    if not ok:
        return revert(f"套用後服務起不來（{why}）")
    # 埠不開放在網頁改：引擎的 systemd 服務用 --port 帶埠，會蓋過設定檔；而且一改埠，所有已串接的工具一起斷
    nport = port
    nkey = _first_key(new.get("api_key"))
    st, models, _ = _http_json(f"http://127.0.0.1:{int(nport)}/v1/models", key=nkey, timeout=8)
    ids = [m.get("id") for m in (models or {}).get("data") or []]
    if st != 200 or (new.get("model_name") and new["model_name"] not in ids):
        return revert(f"套用後用新設定打不通（/v1/models 回 {st}，模型清單 {ids}）")
    if nkey:
        blocked, st2 = _no_key_blocked(nport)
        if not blocked:
            return revert(f"設了金鑰但沒帶金鑰也打得進去（回 {st2}），引擎沒有吃到金鑰")
    # 換模型時要沿用使用者自己取的名稱；設定一變，上一次的實測就不算數
    _set_slot_fields(slot_id, api_model_name=new.get("model_name") if "model_name" in want else slot.get("api_model_name"),
                     api_last_test=None)
    out = {"ok": True, "restarted": True, "backup": backup,
           "changed": [k for k in want if k != "api_key"] + (["api_key"] if "api_key" in want else []),
           "message": "已套用並重啟，用新設定實際打過一次 /v1/models"}
    if want.get("api_key"):
        out["api_key"] = want["api_key"]       # 只在這一次回傳，之後任何 API 都不再回
    return 200, out


# 「填入目前全部參數」時拿掉的：主控台管的模型、監聽位址、埠、名稱、看圖元件、金鑰檔，以及一定要帶的 --jinja
MANAGED_ARGS = {"-m", "--model", "--host", "--port", "--alias", "--mmproj", "--api-key-file"}


def editable_args(argv):
    """完整的啟動參數 → 自訂引數框能收的那些（拿掉程式本身與主控台管的參數）。"""
    out, skip = [], False
    for t in argv[1:]:
        if skip:
            skip = False
            continue
        if t in MANAGED_ARGS:
            skip = True
            continue
        if t != "--jinja":
            out.append(str(t))
    return out


def llama_preview_raw(m, reg, opts):
    """還沒啟動時「會用什麼參數啟動」：照執行頁選的上下文與效能選項，用跟換模型同一套放法算出設定檔。"""
    exe = llama_server_exe(reg)
    if not exe:
        return None
    key = os.path.abspath(m["path"])
    saved = (reg.get("llama_perf") or {}).get(key) or {}
    fa = opts.get("fa") if opts.get("fa") in ("on", "off", "auto") else saved.get("fa")
    kv = opts.get("kv") if opts.get("kv") in KV_TYPES else saved.get("kv") or "f16"
    spec = opts.get("spec") if opts.get("spec") in (*SPEC_MODES, "off") else saved.get("spec")
    vision, mmap = (opts[k] if isinstance(opts.get(k), bool) else saved.get(k) for k in ("vision", "mmap"))
    par = opts.get("parallel") or saved.get("parallel") or 1
    spec = None if spec == "off" else spec
    level = int((reg.get("llama_safe_levels") or {}).get(key) or 0)
    eff = effective_perf({"fa": fa, "kv": kv, "spec": spec, "vision": vision, "safe_level": level})
    mk = {**kv_scaled(m, eff["kv"], eff["fa"]), "mmproj_gib": extra_gib(m, eff)}
    ctx = int(opts.get("ctx") or 32768)
    if m.get("ctx_train"):
        ctx = min(ctx, int(m["ctx_train"]))
    ctx = max(2048, ctx)
    sl = next((x for x in reg["slots"] if x.get("kind") == "llama" and x.get("config")), None)
    port = ((slot_config(sl) or {}).get("port") if sl else None) or MODEL_PORTS[0]
    lay = llama_layout(mk, reg["machine"], pools(reg, hardware())["gpus"], sl.get("gpu_ids") if sl else None, ctx, par, 0.0)
    return {"engine": "llama", "exe": exe, "model": m["path"], "mmproj": m.get("mmproj"),
            "host": "127.0.0.1" if DESKTOP_AGENT else "0.0.0.0", "port": int(port), "ctx": ctx, "parallel": par, "mtp_file": m.get("mtp_file"),
            **({"vision": False} if vision is False else {}), **({"mmap": True} if mmap else {}), "alias": _slug(f"{m['name']}-{m['quant']}" if m.get("quant") else m["name"]),
            "ngl": lay["ngl"], "cpu_moe": lay["cpu_moe"] or None, "fa": fa, "kv": kv, "spec": spec, "safe_level": level}


def llama_args_get(model_id, opts=None):
    """執行頁「高階：啟動引數」：這顆模型的自訂引數與完整的啟動指令。有欄位正在用它跑時是那一份；
    還沒跑時照執行頁現在選的上下文與效能選項算一份「按下啟動會用的」。"""
    reg = registry()
    _, models, _ = scan_gguf(reg)
    m = next((x for x in models if x["id"] == model_id), None)
    if not m:
        return 404, {"error": "存放區裡沒有這顆"}
    toks = llama_custom_args({"model": m["path"]}, reg)
    raw, running = None, False
    for sl in reg["slots"]:
        if sl.get("kind") == "llama" and sl.get("config"):
            r = load_json(sl["config"], {}) or {}
            if os.path.abspath(r.get("model") or "") == os.path.abspath(m["path"]) and r.get("exe"):
                raw, running = r, _alive(sl)
                break
    if raw is None or (not running and opts):
        raw = llama_preview_raw(m, reg, opts or {})
    cmd = llama_cmd_text(raw, reg) if raw else None
    return 200, {"model": model_id, "args": " ".join(shlex.quote(t) for t in toks),
                 "auto_layers_off": bool({t.split("=", 1)[0] for t in toks} & LLAMA_AUTO_LAYERS), "cmd": cmd,
                 "running": running, "preview": bool(raw) and not running,
                 "fill": " ".join(shlex.quote(t) for t in editable_args(llama_argv(raw, reg))) if raw else "",
                 "allowed": sorted(LLAMA_ARG_OK)}


def llama_args_set(model_id, text):
    _, models, _ = scan_gguf()
    m = next((x for x in models if x["id"] == model_id), None)
    if not m:
        return 404, {"error": "存放區裡沒有這顆"}
    toks, err = parse_llama_args(text)
    if err:
        return 400, {"error": err}
    set_custom_args(m["path"], toks)
    return 200, {"ok": True, "args": " ".join(shlex.quote(t) for t in toks),
                 "auto_layers_off": bool({t.split("=", 1)[0] for t in toks} & LLAMA_AUTO_LAYERS)}


def set_custom_args(model_path, toks):
    with REG_LOCK:
        r = registry()
        d = r.setdefault("llama_custom_args", {})
        key = os.path.abspath(model_path or "")
        if toks:
            d[key] = list(toks)
        else:
            d.pop(key, None)
        save_json(REGISTRY, r)


def _api_apply_llama(slot, raw, port, want, force):
    """llama.cpp 與 Basalt 欄位的 API 設定寫回：名稱＝--alias、上下文＝ctx、輸出上限＝-n、金鑰＝--api-key-file。"""
    slot_id = slot["id"]
    cfg_path = slot["config"]
    old = load_json(cfg_path, {}) or {}
    new = dict(old)
    old_key_text = load_text(engine_file(slot_id, ".key"))
    for k, v in want.items():
        if k == "model_name":
            new["alias"] = v
        elif k == "max_context":
            new["ctx"] = int(v)
        elif k == "max_tokens":
            new["max_tokens"] = v
        elif k == "api_key":
            new["api_key_file"] = write_llama_key(slot_id, v)
        elif k == "thinking":
            new["reasoning"] = v
        elif k == "lan":
            new["host"] = v                    # 0.0.0.0＝區網連得到；127.0.0.1＝只有這台自己
            new["lan_chosen"] = True           # 使用者自己選的：桌面版換模型時照樣沿用
    old_custom = llama_custom_args(old)
    if "extra_args" in want:
        set_custom_args(old.get("model"), want["extra_args"])
    save_json(cfg_path, new)
    os.chmod(cfg_path, 0o600)

    def revert(msg):
        if "extra_args" in want:
            set_custom_args(old.get("model"), old_custom)
        save_json(cfg_path, old)
        if old_key_text is not None:
            write_llama_key(slot_id, old_key_text.strip())
        elif "api_key" in want:
            write_llama_key(slot_id, "")
        sysctl(slot["unit"], "reset-failed", timeout=20)
        sysctl(slot["unit"], "restart")
        back_ok, _ = wait_healthy(slot, seconds=900)
        return 500, {"error": msg + "，已換回原本的設定" + ("" if back_ok else "，但原本的也還沒起來，請查記錄"),
                     "reverted": True, "restored_ok": back_ok}

    if "max_context" in want:
        verdict = admit(slot_id)
        if not verdict["allow"] and not force:
            save_json(cfg_path, old)
            if "api_key" in want:
                write_llama_key(slot_id, (old_key_text or "").strip())
            return 409, {"error": "上下文調大之後記憶體不夠，設定已還原", "admit": verdict}
    sysctl(slot["unit"], "reset-failed", timeout=20)
    sysctl(slot["unit"], "restart")
    t0 = time.time()
    ok, why = wait_healthy(slot, seconds=900)
    if not ok:
        return revert(f"套用後服務起不來（{why}）")
    record_load(new.get("model") or "", time.time() - t0, new.get("engine"))
    nkey = llama_key(new)
    st, models, _ = _http_json(f"http://127.0.0.1:{int(port)}/v1/models", key=nkey, timeout=8)
    ids = [m.get("id") for m in (models or {}).get("data") or []]
    if st != 200 or new.get("alias") not in ids:
        return revert(f"套用後用新設定打不通（/v1/models 回 {st}，模型清單 {ids}）")
    if nkey:
        blocked, st2 = _no_key_blocked(port)
        if not blocked:
            return revert(f"設了金鑰但沒帶金鑰也打得進去（回 {st2}），引擎沒有吃到金鑰")
    _set_slot_fields(slot_id, api_model_name=new.get("alias") if "model_name" in want else slot.get("api_model_name"),
                     api_last_test=None)
    out = {"ok": True, "restarted": True, "changed": list(want),
           "message": "已套用並重啟，用新設定實際打過一次 /v1/models"}
    if want.get("api_key"):
        out["api_key"] = want["api_key"]
    return 200, out


def api_test(slot_id):
    """在這台本機實際打一次：模型清單 → 一般對話 → 工具呼叫（Copilot、OpenCode 的代理模式靠它）。"""
    slot = _slot(slot_id)
    if not slot or not slot.get("unit"):
        return 404, {"error": "沒有這個欄位"}
    raw, port, key = _api_parts(slot)
    if not port:
        return 400, {"error": "這個欄位沒有對外的 API 埠"}
    base = f"http://127.0.0.1:{int(port)}/v1"
    checks = []
    st, models, ms = _http_json(base + "/models", key=key, timeout=8)
    ids = [m.get("id") for m in (models or {}).get("data") or []]
    checks.append({"name": "模型清單 /v1/models", "ok": st == 200 and bool(ids), "ms": ms,
                   "detail": "、".join(ids) if ids else f"回 {st or '連不上'}"})
    name = (raw or {}).get("model_name") or (ids[0] if ids else "")
    if key:
        blocked, st0 = _no_key_blocked(port)
        checks.append({"name": "沒帶金鑰要被擋下", "ok": blocked, "ms": 0,
                       "detail": "回 401，金鑰保護有效" if blocked else f"回 {st0}，沒有被擋"})
    if ids and "嵌入" in (slot.get("caps") or []):
        st, r, ms = _http_json(base + "/embeddings", key=key, timeout=60, body={"model": name, "input": "請把這句話變成向量"})
        dims = embed_dims(r) if st == 200 else 0
        checks.append({"name": "文字轉向量 /v1/embeddings", "ok": bool(dims), "ms": ms,
                       "detail": f"回了{dims}維的向量" if dims else f"回 {st}"})
    elif ids:
        st, r, ms = _http_json(base + "/chat/completions", key=key, timeout=180, body={
            "model": name, "max_tokens": 512, "stream": False,
            "messages": [{"role": "user", "content": "請只回答：連線成功"}]})
        msg = (((r or {}).get("choices") or [{}])[0].get("message") or {})
        use = (r or {}).get("usage") or {}
        checks.append({"name": "一般對話 /v1/chat/completions", "ok": st == 200 and bool(msg.get("content")),
                       "ms": ms, "detail": (msg.get("content") or f"回 {st}").strip()[:200],
                       "tokens": use.get("total_tokens")})
        st, r, ms = _http_json(base + "/chat/completions", key=key, timeout=180, body={
            "model": name, "max_tokens": 1024, "stream": False,
            "messages": [{"role": "user", "content": "台北現在幾點？請用工具查。"}],
            "tools": [{"type": "function", "function": {
                "name": "get_time", "description": "查某個城市現在的時間",
                "parameters": {"type": "object", "properties": {"city": {"type": "string"}},
                               "required": ["city"]}}}]})
        calls = (((r or {}).get("choices") or [{}])[0].get("message") or {}).get("tool_calls") or []
        fn = (calls[0].get("function") or {}) if calls else {}
        try:                                   # 引擎回的參數常是 \uXXXX 跳脫，轉回中文給人看
            args_txt = json.dumps(json.loads(fn.get("arguments") or "{}"), ensure_ascii=False)
        except (TypeError, ValueError):
            args_txt = str(fn.get("arguments"))
        checks.append({"name": "工具呼叫（IDE 代理模式要用）", "ok": st == 200 and fn.get("name") == "get_time",
                       "ms": ms, "detail": f"呼叫了 {fn.get('name')}（{args_txt}）" if calls
                       else f"回 {st}，模型沒有呼叫工具"})
    ok = all(c["ok"] for c in checks)
    rec = {"at": int(time.time()), "ok": ok, "where": "本機", "model": name}
    _set_slot_fields(slot_id, api_last_test=rec)
    return 200, {"ok": ok, "checks": checks, "model": name, "at": rec["at"]}


# ---------------------------------------------------------------- 模型庫與 llama.cpp 引擎
# Strata 只跑 Qwen3.8-Flash-Next 一家；其他模型（Gemma 4、gpt-oss、Llama…）一律走 llama.cpp。
# 方法固定成四件事：
#   1. 放哪裡：每台一個 GGUF 存放區（登錄檔 machine.gguf_root，預設 ~/models/gguf），
#      一顆模型一個資料夾：<存放區>/<資料夾>/<模型>.gguf（可分片），看圖模型把 mmproj*.gguf 放同資料夾
#   2. 怎麼進來：自己複製進去，或網頁貼 Hugging Face 名稱由代理在背景下載
#   3. 怎麼選：換模型一次列出 Strata 與 GGUF；記憶體需求讀 GGUF 檔頭算（權重＋上下文的 KV）
#   4. 怎麼切：同一個欄位、同一個埠；跨引擎時停用舊引擎、啟用新引擎，用新模型實際打一次，打不通整組還原


GGUF_ROOT_DEFAULT = "~/models/gguf"
EXT_MIN_BYTES = 50 << 20                  # 其他模型資料夾裡小於這個的 .gguf 不列（詞表、測試檔）
EXT_MAX_DIRS = 400                        # 其他模型資料夾最多走這麼多個子資料夾，免得選到整顆碟時掃很久
MODEL_DIRS_MAX = 8
ENGINE_DIR = os.path.join(STATE_DIR, "engines")
DOWNLOADS_FILE = os.path.join(STATE_DIR, "downloads.json")
SAFE_ID_RX = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")


def inside(base, name):
    """組出 base 底下的路徑，並確認真的落在 base 裡面（擋 ../ 與符號連結跳出去）。
    欄位 id、模型 id 雖然都先比對過登錄檔與掃描清單，組路徑時一律再過這一道。"""
    root = os.path.realpath(base)
    full = os.path.realpath(os.path.join(root, name))
    # 磁碟根目錄（C:\、/）本身就以分隔字元結尾，不能再加一個
    if not full.startswith(root if root.endswith(os.sep) else root + os.sep) or full == root:
        raise ValueError(f"路徑不在 {base} 內")
    return full


def engine_file(slot_id, suffix):
    """欄位在引擎目錄裡的檔案（設定檔、金鑰檔、記錄檔）。欄位 id 只准英數、底線、連字號。"""
    if not SAFE_ID_RX.fullmatch(slot_id or ""):
        raise ValueError("欄位 id 不合法")
    os.makedirs(ENGINE_DIR, mode=0o700, exist_ok=True)
    return inside(ENGINE_DIR, f"{slot_id}{suffix}")
HF_BASE = os.environ.get("XCONSOLE_HF_BASE", "https://huggingface.co")   # 測試時指到本機假站
SHARD_RX = re.compile(r"-(\d{5})-of-(\d{5})$")
HF_REPO_RX = re.compile(r"[A-Za-z0-9][\w.-]{0,95}/[A-Za-z0-9][\w.-]{0,95}")
# 政府案不得使用中國來源模型；這裡只負責標示，選不選由人決定（內部測試可以用）
CN_ORIGIN = ("qwen", "deepseek", "glm", "chatglm", "kimi", "moonshot", "minimax", "hunyuan",
             "internlm", "baichuan", "doubao", "ernie", "seed-oss", "hy4", "ling-3.2")


# 跟模型放在一起、但自己不能跑的 GGUF：MTP／DFlash／DSpark／EAGLE 推測解碼草稿頭、imatrix 量化校正資料
AUX_GGUF_RX = re.compile(r"(?<![a-z])(mtp|dflash|dspark|eagle\d*|imatrix)(?![a-z])", re.I)

# 新架構要夠新的 llama.cpp：舊版遇到不認得的架構會載入失敗，遇到後來才修好的架構（Inkling 2）會一直吐亂碼
ARCH_MIN_BUILD = {"inkling2": 12611, "inkling2_loop": 12611, "qwen4exp": 12969, "flint": 11803}


def engine_too_old(exe, arch):
    """這支 llama-server 跑不了這個架構就回原因（給人看的一句話），跑得了或查不到版本號回空字串。"""
    need = ARCH_MIN_BUILD.get(arch or "")
    if not need or not exe:
        return ""
    rc, out, err = exe_version(exe)
    have = llama_build_no(exe, out + err) if rc == 0 else 0
    if not have or have >= need:
        return ""
    return f"這顆模型要 llama.cpp b{need} 以上，這台是 b{have}；請先到「模型 › 推理引擎」更新再換"


def is_mmproj(name):
    """看圖用的投影檔：名稱裡有 mmproj 就算（有的放在前面 mmproj-F16.gguf，有的在後面 …-OCR-v1-mmproj-f16.gguf）。"""
    return "mmproj" in os.path.basename(name).lower()


def gguf_root(reg=None):
    reg = reg or registry()
    return expand(reg["machine"].get("gguf_root") or GGUF_ROOT_DEFAULT)


def model_caps(old, m):
    """跟模型有關的能力（看圖、可切換思考）每次依新模型重算，不沿用上一顆的。"""
    caps = set(old.get("caps") or []) - {"看圖", "思考", "文字", "嵌入"}
    if m.get("embedding"):
        return sorted(caps | {"嵌入"})
    caps |= {"文字"}
    return sorted(caps | ({"看圖"} if m.get("vision") else set()) | ({"思考"} if m.get("think_control") or m.get("thinking") else set()))


def gguf_meta(path, tensors=False):
    """讀 GGUF 檔頭的 key-value（不讀權重）。tokenizer 那種幾十萬筆的陣列直接跳過。
    path 也可以是已開好的檔案物件（例：從 Hugging Face 用 Range 抓回來的前幾 MB）。
    tensors=True 時再讀張量清單（名稱與 offset），放在 _tensors，權重資料起點放在 _data_start。"""
    sz = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
    fm = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}
    try:
        with (open(path, "rb") if isinstance(path, str) else path) as f:
            if f.read(4) != b"GGUF":
                return None
            f.read(4)
            n_tensors, n_kv = struct.unpack("<QQ", f.read(16))

            def rstr():
                n, = struct.unpack("<Q", f.read(8))
                return f.read(n).decode("utf-8", "replace")

            def rval(t):
                if t == 8:
                    return rstr()
                if t == 9:
                    et, = struct.unpack("<I", f.read(4))
                    cnt, = struct.unpack("<Q", f.read(8))
                    if et == 8:
                        if cnt > 64:
                            for _ in range(cnt):
                                n, = struct.unpack("<Q", f.read(8))
                                f.seek(n, 1)
                            return None
                        return [rstr() for _ in range(cnt)]
                    if et in sz:
                        if cnt > 4096:
                            f.seek(sz[et] * cnt, 1)
                            return None
                        return list(struct.unpack("<" + fm[et] * cnt, f.read(sz[et] * cnt)))
                    raise ValueError("不支援的巢狀陣列")
                return struct.unpack("<" + fm[t], f.read(sz[t]))[0]

            out = {}
            for _ in range(min(n_kv, 100000)):
                k = rstr()
                t, = struct.unpack("<I", f.read(4))
                out[k] = rval(t)
            if tensors:
                infos = []
                for _ in range(min(n_tensors, 200000)):
                    name = rstr()
                    nd, = struct.unpack("<I", f.read(4))
                    f.read(8 * nd + 4)                       # 各維大小＋量化型別，用不到
                    off, = struct.unpack("<Q", f.read(8))
                    infos.append((name, off))
                align = int(out.get("general.alignment") or 32)
                out["_tensors"] = infos
                out["_data_start"] = -(-f.tell() // align) * align
            return out
    except (OSError, struct.error, ValueError):
        return None


def _num(v):
    """檔頭的數值欄位：新架構有的寫成逐層陣列（Nemotron 3.5 的 expert_used_count 每層一個，非 MoE 層是 0），取最大值。"""
    if isinstance(v, list):
        return int(max((x for x in v if isinstance(x, (int, float))), default=0))
    return int(v or 0)


# 嵌入模型（把文字變成向量、不會聊天）：檔頭寫了取向量的方式，或本來就是這些編碼器架構。4是重排序模型，用法不同、不算
EMBED_ARCH_RX = re.compile(r"(^|-)bert|embedding", re.I)
EMBED_CTX, EMBED_PARALLEL = 2048, 4


def is_embedding(meta, arch):
    pool = meta.get(f"{arch}.pooling_type")
    return pool in (1, 2, 3) or (pool is None and bool(EMBED_ARCH_RX.search(arch)))


def think_control(tpl):
    """這顆模型的思考怎麼調：level＝樣板認得reasoning_effort、budget＝只有開關（強弱改用思考長度上限）、空字串＝不會思考。"""
    if not isinstance(tpl, str):
        return ""
    return "level" if "reasoning_effort" in tpl else "budget" if "enable_thinking" in tpl else ""


def gguf_profile(meta):
    """從檔頭推出：架構、訓練上下文、每個 token 的 KV 位元組（f16）、是否中國來源。
    KV 照每層的 KV 頭數加總（混合架構的 SSM 層 KV 頭數是 0，自然不算）；
    滑動視窗層只留視窗內的 token，在 kv_worst 那裡另外處理。"""
    if not meta:
        return None
    arch = meta.get("general.architecture") or "?"
    g = lambda k, d=None: meta.get(f"{arch}.{k}", d)  # noqa: E731
    n_layer = _num(g("block_count", 0))
    heads = g("attention.head_count", 0)
    heads = max(heads) if isinstance(heads, list) else int(heads or 0)
    emb = _num(g("embedding_length", 0))
    k_len = _num(g("attention.key_length", 0)) or (emb // heads if heads else 0)
    v_len = _num(g("attention.value_length", 0)) or k_len
    kv_heads = g("attention.head_count_kv", heads)
    per_layer = list(kv_heads) if isinstance(kv_heads, list) else [int(kv_heads or 0)] * n_layer
    # 混合架構的遞迴層只存固定大小的狀態，不隨上下文變長
    recurrent, every = g("attention.recurrent_layers"), _num(g("full_attention_interval", 0))
    if isinstance(recurrent, list):
        per_layer = [0 if i < len(recurrent) and recurrent[i] else h for i, h in enumerate(per_layer)]
    elif every > 1:
        per_layer = [h if (i + 1) % every == 0 else 0 for i, h in enumerate(per_layer)]
    swa = _num(g("attention.sliding_window", 0))
    pattern = g("attention.sliding_window_pattern")
    # Gemma 4 的滑動視窗層頭比較窄（512 對 256），有另外寫就照它算，不然視窗層的 KV 會多算一倍
    k_swa = _num(g("attention.key_length_swa", 0)) or k_len
    v_swa = _num(g("attention.value_length_swa", 0)) or (k_swa if g("attention.key_length_swa") else v_len)
    full_b = swa_b = 0
    for i, h in enumerate(per_layer):
        is_swa = bool(swa) and isinstance(pattern, list) and i < len(pattern) and bool(pattern[i])
        if is_swa:
            swa_b += int(h or 0) * (k_swa + v_swa) * 2
        else:
            full_b += int(h or 0) * (k_len + v_len) * 2
    name = meta.get("general.name") or meta.get("general.basename") or ""
    low = f"{arch} {name}".lower()
    tpl = meta.get("tokenizer.chat_template")
    return {"arch": arch, "meta_name": name, "ctx_train": _num(g("context_length", 0)) or None,
            "kv_full_bpt": full_b, "kv_swa_bpt": swa_b, "swa_window": swa if swa_b else 0,
            "layers": n_layer, "emb": emb, "cn_origin": any(c in low for c in CN_ORIGIN),
            "adapter": meta.get("general.type") == "adapter",
            # 模型自己帶MTP預測層（nextn）：可以用MTP推測解碼
            "mtp": _num(g("nextn_predict_layers", 0)) > 0,
            # 對話樣板認得enable_thinking：每次請求帶chat_template_kwargs就能開關思考，不必重新載入
            "thinking": isinstance(tpl, str) and "enable_thinking" in tpl,
            "think_control": think_control(tpl), "embedding": is_embedding(meta, arch)}


def weight_profile(parts):
    """parts：每個分片一筆 (含 _tensors 的 meta, 檔案總位元組)。回：
    active_frac   每產生一個 token 實際要從記憶體讀的權重比例（MoE 只讀被選中的專家；決定速度）
    expert_layers 有專家張量的層數；expert_layer_frac 每層專家占整顆的比例（自動分層一次搬一層）。
    張量大小用相鄰 offset 相減、最後一個用檔尾，不必認得每一種量化格式。"""
    sizes = {}
    for meta, file_bytes in parts:
        ts = sorted((meta or {}).get("_tensors") or [], key=lambda x: x[1])
        end = file_bytes - (meta or {}).get("_data_start", 0)
        for i, (name, off) in enumerate(ts):
            sizes[name] = max(0, (ts[i + 1][1] if i + 1 < len(ts) else end) - off)
    total = sum(sizes.values())
    if not total:
        return None
    meta = parts[0][0]
    arch = meta.get("general.architecture")
    n_exp = _num(meta.get(f"{arch}.expert_count"))
    used = _num(meta.get(f"{arch}.expert_used_count"))
    exps = {n: b for n, b in sizes.items() if "_exps." in n}
    exp_b = sum(exps.values())
    layers = len({n.split(".")[1] for n in exps if n.startswith("blk.")})
    # token_embd 每個 token 只查一列；有獨立 output.weight 時它不算讀取量。共用權重的模型 token_embd 就是輸出層，要算
    # Gemma 3n／4 E 系列的 per_layer_token_embd 也是查表，占了大半檔案卻不是每個 token 整個讀
    skip = (sizes.get("token_embd.weight", 0) if "output.weight" in sizes else 0) + sizes.get("per_layer_token_embd.weight", 0)
    active = total - exp_b - skip + (exp_b * used / n_exp if n_exp else exp_b)
    return {"active_frac": round(active / total, 4), "moe": bool(n_exp and exp_b), "expert_layers": layers,
            "tied": "token_embd.weight" in sizes and "output.weight" not in sizes,
            "experts": n_exp or None, "experts_used": used or None,
            "expert_used_frac": round(used / n_exp, 4) if n_exp else None,
            "expert_layer_frac": round(exp_b / layers / total, 6) if layers else 0.0}


def shard_paths(path):
    """分片模型的第一片 → 全部分片的路徑；不是分片就只有自己。"""
    m = SHARD_RX.search(path[:-5]) if path.endswith(".gguf") else None
    if not m:
        return [path]
    base, n = path[:-5][:m.start()], int(m.group(2))
    return [f"{base}-{i:05d}-of-{n:05d}.gguf" for i in range(1, n + 1)]


_META_CACHE = {}


def _profile_cached(path):
    # 鍵要涵蓋每一個分片：只看第一片的話，後面的分片換過（下載完成、修好）快取還是舊的
    try:
        key = tuple((sp, os.path.getmtime(sp), os.path.getsize(sp)) for sp in shard_paths(path))
    except OSError:
        return None
    if key not in _META_CACHE:
        parts = []
        for sp in shard_paths(path):
            meta = gguf_meta(sp, tensors=True)
            if meta is None or not os.path.exists(sp):
                parts = None
                break
            parts.append((meta, os.path.getsize(sp)))
        prof = gguf_profile(parts[0][0]) if parts else None
        if prof:
            prof.update(weight_profile(parts) or {})
            # 檔頭寫有MTP、權重卻沒放進來的很常見（另外放成獨立的草稿檔）：只看檔頭會啟動失敗
            own = any("nextn" in name or ".mtp." in name for meta, _ in parts for name, _ in meta["_tensors"])
            prof["mtp"], prof["mtp_missing"] = prof["mtp"] and own, prof["mtp"] and not own
        _META_CACHE[key] = prof
    return _META_CACHE[key]


def store_hdd(root=None):
    """存放區所在的碟是不是機械硬碟（True／False；認不出來回 None）。"""
    real = os.path.realpath(root or gguf_root())
    store = max((x for x in storage_choices() if real == x["mount"] or real.startswith(x["mount"].rstrip("/") + "/")),
                key=lambda x: len(x["mount"]), default=None)
    return (store or {}).get("hdd")


def _scan_folder(full, folder, id_prefix, models, problems, external=None):
    """掃一個資料夾裡的 .gguf：同一顆模型的多個量化各自算一顆，分片要齊才算可用。"""
    try:
        files = sorted(f for f in os.listdir(full) if f.lower().endswith(".gguf"))
    except OSError:
        return
    projs = [f for f in files if is_mmproj(f)]
    groups = {}
    for f in files:
        if is_mmproj(f) or AUX_GGUF_RX.search(f[:-5]):
            continue
        base = f[:-5]
        m = SHARD_RX.search(base)
        stem = base[:m.start()] if m else base
        groups.setdefault(stem, []).append((f, int(m.group(2)) if m else 1))
    for stem, parts in groups.items():
        want = parts[0][1]
        paths = [os.path.join(full, f) for f, _ in sorted(parts)]
        mmproj = _pick_mmproj(full, projs, stem, len(groups), shared=bool(external) or not folder)
        size = sum(os.path.getsize(p) for p in paths if os.path.exists(p))
        mm_size = os.path.getsize(mmproj) if mmproj else 0
        name, quant = pretty_model(paths[0])
        mid = f"{id_prefix}{folder or '.'}/{stem}"
        if len(parts) != want:
            if qwen4_table_missing(paths, want):
                problems.append({"name": mid, "code": "qwen4_table", "path": paths[0], "size_gib": round(QWEN4_TABLE["size"] / GIB, 1), "external": bool(external),
                                 "missing": "少了Qwen4共用的對照檔。微調版常常只附主檔，這個檔每一版都一樣，按「補上對照檔」就能用"})
            else:
                problems.append({"name": mid, "missing": f"分片不齊：有 {len(parts)} 個，應有 {want} 個（下載可能還沒完成）"})
            continue
        if external and size < EXT_MIN_BYTES:
            continue                                          # 別的程式留下的小檔（詞表、測試檔）不當成模型
        prof = _profile_cached(paths[0])
        if not prof:
            problems.append({"name": mid, "missing": "讀不到 GGUF 檔頭，檔案可能損壞或還在下載"})
            continue
        if prof["adapter"]:
            problems.append({"name": mid, "code": "lora",
                             "missing": f"這是LoRA（替主模型加上新風格或新知識的小檔），不能單獨啟動。請下載已經跟主模型（{prof['arch']}架構）合併好的版本"})
            continue
        side = None if prof["mtp"] else _pick_mtp(full, stem, prof, len(groups))
        models.append({
            # 存放區的用檔頭裡的正式名稱（例 Gemma-4-E4B-It），沒有才用檔名推。其他資料夾的用檔名：
            # 別人轉檔的檔頭常留著訓練時的代號（「Fable Ep2」），使用者認得的是自己下載時看到的檔名
            "engine": "llama", "id": mid, "name": name if external or JOB_NAME_RX.fullmatch(prof.get("meta_name") or "")
            or GENERIC_NAME_RX.fullmatch((prof.get("meta_name") or "").strip())
            else prof.get("meta_name") or name, "quant": quant,
            "folder": folder or os.path.basename(full.rstrip("\\/")), "dir": full, "external": external,
            "path": paths[0], "shards": want, "size_gib": round(size / GIB, 1),
            "mmproj": mmproj, "mmproj_gib": round(mm_size / GIB, 1), "vision": bool(mmproj),
            **prof, "mtp": prof["mtp"] or bool(side), "mtp_file": side, "mtp_missing": prof["mtp_missing"] and not side,
            "mtp_gib": round(os.path.getsize(side) / GIB, 2) if side else 0.0})


MTP_RX = re.compile(r"(?<![a-z])mtp(?![a-z])", re.I)


def _pick_mtp(full, stem, prof, n_models):
    """這顆模型配哪個獨立的MTP草稿檔：同資料夾或MTP子資料夾，架構與寬度要一樣；資料夾裡有好幾顆模型時還要名稱對得上。"""
    base = pretty_model(stem + ".gguf")[0].lower()
    for d in (full, os.path.join(full, "MTP"), os.path.join(full, "mtp")):
        try:
            files = sorted(f for f in os.listdir(d) if f.lower().endswith(".gguf") and MTP_RX.search(f[:-5]))
        except OSError:
            continue
        for f in files:
            p = os.path.join(d, f)
            side = _profile_cached(p) if n_models == 1 or (base and base in f.lower()) else None
            if side and side["mtp"] and (side["arch"], side["emb"]) == (prof["arch"], prof["emb"]):
                return p
    return None


# Qwen4的對照檔（per_layer_token_embd）跟量化、微調都無關，缺了就補這一份固定版本
QWEN4_TABLE = {"repo": "unsloth/Qwen4-35B-A3B-GGUF", "rev": "e1bd2361e113c6445bcacb4f1f9c8b99e46a2dda",
               "path": "UD-Q4_K_XL/Qwen4-35B-A3B-UD-Q4_K_XL-00002-of-00002.gguf", "size": 11520258240,
               "sha256": "419b93856e79a6f2338160d98d3b6b75042c57786af92c3010405b7b808dc4b4"}
QWEN4_TABLE_TENSOR = "per_layer_token_embd.weight"


def qwen4_table_missing(paths, want):
    """只有主檔、少的那一片剛好就是共用對照檔：張量總數只差一個，而且差的就是那一張表。"""
    if want != 2 or len(paths) != 1 or "-00001-of-" not in paths[0]:
        return False
    meta = gguf_meta(paths[0], tensors=True) or {}
    names = {n for n, _ in meta.get("_tensors") or []}
    return meta.get("general.architecture") == "qwen4exp" and QWEN4_TABLE_TENSOR not in names \
        and _num(meta.get("split.tensors.count")) - len(names) == 1


def find_qwen4_table(reg=None):
    """電腦裡已經有的同一份對照檔（別顆Qwen4的第2片）；沒有回None。"""
    dirs = [gguf_root(reg), *model_dirs(reg or registry())]
    for base in dirs:
        for _, full in _walk_dirs(base, 3) if os.path.isdir(base) else ():
            for f in glob.glob(os.path.join(glob.escape(full), "*-00002-of-00002.gguf")):
                if os.path.getsize(f) == QWEN4_TABLE["size"] \
                        and [n for n, _ in (gguf_meta(f, tensors=True) or {}).get("_tensors") or []] == [QWEN4_TABLE_TENSOR]:
                    return f
    return None


def fix_qwen4_table(model_id):
    """一鍵補上Qwen4微調版缺的對照檔：電腦裡有同一份就共用（硬連結，不多占硬碟），沒有才下載。"""
    _, _, problems = scan_gguf()
    hit = next((x for x in problems if x["name"] == model_id and x.get("code") == "qwen4_table"), None)
    if not hit:
        return 404, {"error": "這顆不缺對照檔，或已經補好了；請重新整理"}
    if hit["external"]:
        return 400, {"error": "這顆放在你加進來的資料夾，xConsole不會改動那裡的檔案。請先把主檔匯入模型庫，再按一次補上對照檔"}
    dest, name = os.path.dirname(hit["path"]), os.path.basename(hit["path"]).replace("-00001-of-", "-00002-of-")
    have = find_qwen4_table()
    if have:
        try:
            os.link(have, os.path.join(dest, name))
            return 200, {"ok": True, "reused": True}
        except OSError:
            pass                                 # 不同硬碟或檔案系統不支援硬連結：改用下載
    need, free = QWEN4_TABLE["size"] / GIB, disk_free(dest)[0]
    if need + 10 >= free:
        return 400, {"error": f"硬碟不夠：對照檔要{need:.1f} GiB，這顆硬碟只剩{free} GiB（另需保留10 GiB）"}
    with _DL_LOCK:
        if any(j["state"] in ("running", "queued") for j in _DL.values()):
            return 409, {"error": "已經有一個下載在進行，一次只下載一個，等它下完再補對照檔"}
        jid = secrets.token_hex(4)
        _DL[jid] = {"id": jid, "repo": QWEN4_TABLE["repo"], "stem": name[:-5], "folder": os.path.basename(dest), "dest": dest,
                    "files": [[QWEN4_TABLE["repo"], QWEN4_TABLE["path"], "", name]], "rev": QWEN4_TABLE["rev"], "sha256": QWEN4_TABLE["sha256"],
                    "total": 0, "done": 0, "state": "queued", "created": int(time.time()), "error": None, "_token": "", "_cancel": False}
    threading.Thread(target=_download_job, args=(jid, dest), daemon=True).start()
    return 200, {"ok": True, "id": jid, "size_gib": round(need, 1)}


def _pick_mmproj(full, projs, stem, n_models, shared):
    """這顆模型配哪個看圖投影檔。存放區一顆模型一個資料夾，資料夾裡的 mmproj 就是它的。
    其他模型資料夾、存放區根目錄（shared）常是好幾顆模型平放在一起：只有一顆模型時才直接用，
    否則要 mmproj 的檔名含這顆模型的名稱（mmproj-Muse-Glimmer-30B-BF16 → Muse-Glimmer-30B-*），認不出來寧可不配，
    配錯的投影檔會讓模型起不來。"""
    if not projs:
        return None
    if not shared or n_models == 1:
        return os.path.join(full, projs[0])           # 資料夾裡只有這顆模型：投影檔都是它的（有好幾種精度取第一個）
    base = pretty_model(stem + ".gguf")[0].lower()
    hit = [f for f in projs if base and base in f.lower()]
    return os.path.join(full, hit[0]) if hit else None


def _walk_dirs(base, depth, skip=()):
    """base 與它底下 depth 層以內的資料夾（相對路徑用 / 連接）；隱藏資料夾不進去，最多走 EXT_MAX_DIRS 個。
    skip：不要走進去的資料夾（xConsole 自己的存放區、畫圖模型區；~/models 底下就是預設存放區，不然會算兩次）。"""
    skip = {os.path.normcase(os.path.realpath(x)) for x in skip}
    out, todo = [], [("", 0)]
    while todo and len(out) < EXT_MAX_DIRS:
        rel, d = todo.pop(0)
        full = os.path.join(base, *rel.split("/")) if rel else base
        if os.path.normcase(os.path.realpath(full)) in skip:
            continue
        out.append((rel, full))
        if d >= depth:
            continue
        try:
            subs = sorted(x for x in os.listdir(full) if not x.startswith(".") and os.path.isdir(os.path.join(full, x)))
        except OSError:
            continue
        todo += [((rel + "/" if rel else "") + x, d + 1) for x in subs]
    return out


def _under(path, base):
    """path 是不是 base 本身或在它底下。"""
    p, b = os.path.normcase(os.path.realpath(path)), os.path.normcase(os.path.realpath(base))
    return p == b or p.startswith(b.rstrip(os.sep) + os.sep)


def model_dirs(reg=None):
    """管理者加進來的其他模型資料夾（別的程式下載的、自己放的）。只讀：xConsole 不在裡面寫入、搬動或刪檔。"""
    reg = reg or registry()
    return [d for d in (reg["machine"].get("model_dirs") or []) if isinstance(d, str)]


def dir_tag(d):
    """其他模型資料夾的代號：放進模型 id 前面，同名資料夾在不同位置也不會撞在一起。"""
    return "@" + hashlib.sha1(os.path.normcase(os.path.realpath(d)).encode("utf-8")).hexdigest()[:8]


def scan_gguf(reg=None):
    """掃存放區（第一層的每個資料夾＋直接放在根目錄的檔），再掃管理者加進來的其他模型資料夾（往下三層）。"""
    reg = reg or registry()
    root = gguf_root(reg)
    models, problems = [], []
    if os.path.isdir(root):
        _scan_folder(root, "", "", models, problems)
        for folder in sorted(os.listdir(root)):
            full = os.path.join(root, folder)
            if os.path.isdir(full) and not folder.startswith("."):
                _scan_folder(full, folder, "", models, problems)
    seen = {os.path.normcase(os.path.realpath(root))}
    own = [root, sd_root(reg)]
    for d in model_dirs(reg):
        real = os.path.normcase(os.path.realpath(d))
        if real in seen or not os.path.isdir(d) or _under(d, root):
            continue
        seen.add(real)
        for rel, full in _walk_dirs(d, 3, own + [x for x in model_dirs(reg) if x != d]):   # 巢狀加入的另一個資料夾各掃各的
            _scan_folder(full, rel, dir_tag(d) + "/", models, problems, external=d)
    return root, models, problems


def llama_est(m, machine, ctx, parallel=1, cpu_moe=0):
    """llama.cpp 跑這顆要多少：權重（＋mmproj）＋1 GiB 計算緩衝放 GPU 那邊，KV 另由 kv_worst 算；
    系統記憶體那邊只剩引擎本身（--no-mmap 不會再多一份頁快取）。
    cpu_moe＝自動分層搬到系統記憶體的專家層數：那幾層從 GPU 那邊扣掉、加到系統記憶體。"""
    mm = machine.get("memory_model", "discrete")
    moved = cpu_moe * (m.get("expert_layer_frac") or 0) * m["size_gib"]
    vram = round(m["size_gib"] + m.get("mmproj_gib", 0) + 1.0 - moved, 1)
    return {"vram": vram, "ram": round((1.5 if mm == "unified_single" else 2.5) + moved, 1),
            "kv": round(llama_kv_gib(m, ctx, parallel), 2), "moved_gib": round(moved, 1)}


def auto_cpu_moe(m, machine, cards, gpu_ids, ctx, parallel, back_gib):
    """獨立顯卡放不下 MoE 時，從第一層起把專家搬到系統記憶體，搬到放得下為止（llama.cpp 的 --n-cpu-moe）。
    注意力與共用部分留在卡上，速度掉得比整層搬出去少。統一記憶體機只有一個池，搬了也沒用，回 0。
    back_gib：這次換掉的舊模型會釋出的顯存。搬完全部專家還放不下也回 0，交給准入擋。"""
    if machine.get("memory_model", "discrete") != "discrete" or not m.get("moe") or not m.get("expert_layer_frac"):
        return 0
    use = [c for c in cards if not gpu_ids or str(c["id"]) in gpu_ids]
    if not use:
        return 0
    avail = sum(c["free_gib"] for c in use) + back_gib - floors(machine)["vram"]
    est = llama_est(m, machine, ctx, parallel)
    over = est["vram"] + est["kv"] - avail
    if over <= 0:
        return 0
    n = math.ceil(over / (m["expert_layer_frac"] * m["size_gib"]))
    return n if n <= m.get("expert_layers", 0) else 0


DISK_SPLIT_NOTE = ("這台是 BIOS 把記憶體切成兩塊的機器（例 AI 395）：放不下的專家層從 SSD 讀，經過系統那一小塊。"
                   "頁快取作業系統隨時可以丟掉，不會佔死；萬一系統那塊快被吃光，看門狗會自動停掉這個模型，不讓整台卡死")

# ---- 用硬碟執行的看門狗：模型跑起來之後，系統記憶體（可用量含可丟的頁快取）跌破危險線就停掉那個模型。
# 頁快取算在「可用」裡，所以 SSD 讀進來的資料不會讓它誤判；真正會觸發的是丟不掉的記憶體（KV 長大、別的程式）。
WATCHDOG_FILE = os.path.join(STATE_DIR, "watchdog.json")
WATCHDOG_EVERY, WATCHDOG_HITS = 3, 3          # 每 3 秒看一次，連續 3 次都低於危險線才停（避開瞬間的尖峰）
_WD_LOCK = threading.Lock()


def watchdog_line(machine):
    """危險線：底線的一半，至少 HARD_MIN_GIB。AI 395 底線 15 → 7.5 GiB；一般機器底線 4～12 → 2～6 GiB。"""
    return max(HARD_MIN_GIB, floors(machine)["ram"] / 2)


def watchdog_notes():
    return load_json(WATCHDOG_FILE, {}) or {}


def watchdog_clear(slot_id):
    with _WD_LOCK:
        notes = watchdog_notes()
        if notes.pop(slot_id, None) is not None:
            save_json(WATCHDOG_FILE, notes)


def watchdog_check(reg, free_gib, hits, stop=None):
    """看一次：回這次停掉的欄位 id 清單。hits 是各欄位連續低於危險線的次數（呼叫端保存）。
    只盯「用硬碟執行」的 llama.cpp 欄位：一般放法在准入時已經算死了，不會在跑的時候突然多吃。"""
    line = watchdog_line(reg["machine"])
    stop = stop or watchdog_stop
    stopped = []
    for sl in reg["slots"]:
        raw = load_json(sl.get("config") or "", None) if sl.get("kind") == "llama" and sl.get("config") else None
        if not raw or not raw.get("disk") or not _alive(sl):
            hits.pop(sl["id"], None)
            continue
        hits[sl["id"]] = hits.get(sl["id"], 0) + 1 if free_gib < line else 0
        if hits[sl["id"]] >= WATCHDOG_HITS and not stopped:
            # 一次只停一個：停掉之後重新量，夠了就不必再停別的（同一個舊取樣不能拿來判另一個）
            stop(sl["unit"])
            hits.clear()
            msg = (f"系統記憶體只剩 {free_gib:.1f} GiB（危險線 {line:.1f} GiB），為了不讓整台卡死，"
                   f"看門狗在 {time.strftime('%m/%d %H:%M')} 停掉了這個用硬碟執行的模型。"
                   "請縮短上下文、關掉別的程式，或換小一點的量化再啟動")
            with _WD_LOCK:
                notes = watchdog_notes()
                notes[sl["id"]] = {"at": int(time.time()), "free_gib": round(free_gib, 1), "line": round(line, 1),
                                   "model": sl.get("model"), "disabled": True, "message": msg}
                save_json(WATCHDOG_FILE, notes)
            stopped.append(sl["id"])
            break
    return stopped


def watchdog_stop(unit):
    """停掉並取消開機自啟：不然重開機（macOS／Windows 是代理重開）時它會先自己起來，同樣的問題再來一次。
    使用者在網頁上按啟動或換模型才會重新啟用。"""
    sysctl(unit, "stop")
    sysctl(unit, "disable", timeout=30)


def disk_watchdog():
    hits, uf = {}, {}
    while True:
        time.sleep(WATCHDOG_EVERY)
        try:
            reg, free = registry(), ram_pool()["free_gib"]
            watchdog_check(reg, free, hits)
            user_first_check(reg, free, uf)
        except Exception as ex:  # noqa: BLE001  看門狗自己不能掛
            print("看門狗：", ex, file=sys.stderr)


USER_FIRST_HITS = 5                            # 連續 5 次（約 15 秒）都低於底線才卸載，避開瞬間的尖峰
RESUME_EVERY, RESUME_STEADY, RESUME_STEADY_MAX = 5, 180, 3600     # 可用記憶體穩定在底線以上這麼多秒才自動開回來
RESUME_SOON = 1800                             # 開回來後這麼多秒內又被卸載，下一次的等待時間加倍
_RESUMED = {}                                  # 欄位 id → (上次自動開回來的時刻, 那次等了幾秒)


def user_first_check(reg, free_gib, hits, stop=None):
    """使用者優先（清單 #16）：加入群組的工作站上，使用者自己的程式把可用記憶體壓到底線以下，
    就先卸載最大的那顆模型、留下說明，不讓整台卡死。群組設定選「不動」就不管。回這次卸載的欄位 id 清單。"""
    gs = group_state()
    act = gs.get("active") or {}
    if not gs.get("group_id") or not act or act.get("user_first", "unload") != "unload":
        hits.clear()
        return []
    line = floors(reg["machine"])["ram"]
    running = [sl for sl in reg["slots"] if sl.get("unit") and _alive(sl)]
    if not running or free_gib >= line:
        hits.clear()
        return []
    hits["n"] = hits.get("n", 0) + 1
    if hits["n"] < USER_FIRST_HITS:
        return []
    hits.clear()
    sl = max(running, key=lambda x: float(x.get("est_ram_gib") or 0) + float(x.get("est_vram_gib") or 0))
    (stop or (lambda unit: sysctl(unit, "stop")))(sl["unit"])
    msg = (f"這台的其他程式把系統記憶體用到只剩 {free_gib:.1f} GiB（底線 {line:.1f} GiB），為了不讓電腦卡住，"
           f"{time.strftime('%m/%d %H:%M')} 先把這個模型卸載了。記憶體夠了會自動開回來；急著用的話，先關掉用不到的程式，再按「啟動」")
    at, waited = _RESUMED.get(sl["id"], (None, 0))
    soon = at is not None and time.monotonic() - at < RESUME_SOON
    with _WD_LOCK:
        notes = watchdog_notes()
        notes[sl["id"]] = {"at": int(time.time()), "free_gib": round(free_gib, 1), "line": round(line, 1),
                           "model": sl.get("model"), "disabled": False, "user_first": True, "resume": True,
                           "wait": min(waited * 2, RESUME_STEADY_MAX) if soon else RESUME_STEADY, "message": msg}
        save_json(WATCHDOG_FILE, notes)
    return [sl["id"]]


def resume_cancel(slot_id=None):
    """有人明確要它停著（按停止、管理者停用、不在准用清單）：不再自動開回來。沒給欄位就是全部。"""
    for sid, note in watchdog_notes().items():
        if note.get("resume") and slot_id in (None, sid):
            watchdog_clear(sid)


def user_first_resume(reg, free_gib, waits, start=None, now=None):
    """使用者優先卸載的模型，記憶體回來之後自動開回來。回這次開的欄位 id，沒有就回 None。
    waits 由呼叫端保存：since＝可用記憶體回到底線以上的時刻，其餘是各欄位下次可以再試的時刻。
    放不放得下由 do_control 的准入試算決定，跟使用者按啟動走同一條路。"""
    notes = {k: v for k, v in watchdog_notes().items() if v.get("resume")}
    slots = {sl["id"]: sl for sl in reg["slots"]}
    for sid in list(notes):
        sl = slots.get(sid)
        if not sl or not sl.get("unit") or _alive(sl):      # 欄位移除了，或已經有人開起來
            watchdog_clear(sid)
            del notes[sid]
    if not notes or free_gib < floors(reg["machine"])["ram"]:
        waits.clear()
        return None
    now = time.monotonic() if now is None else now
    since = waits.setdefault("since", now)
    for sid in sorted(notes, key=lambda k: notes[k]["at"]):
        wait = notes[sid].get("wait") or RESUME_STEADY
        if now - since < wait or now < waits.get(sid, 0):
            continue
        waits[sid] = now + RESUME_STEADY
        code, _ = (start or do_control)(sid, "start")
        if code == 200:
            _RESUMED[sid] = (now, wait)
            watchdog_clear(sid)
            waits.clear()                                    # 記憶體用量變了，其他欄位重新等
            print(f"記憶體夠了，自動開回 {sid}", flush=True)
            return sid
        if code != 409:                                      # 409 是還放不下，之後再試；其他是真的起不來
            with _WD_LOCK:
                cur = watchdog_notes()
                if sid in cur:
                    cur[sid].update(resume=False, message="記憶體夠了，但自動開回這個模型沒有成功，請按「啟動」再試一次")
                    save_json(WATCHDOG_FILE, cur)
    return None


def resume_loop():
    """跟 disk_watchdog 分開跑：啟動服務可能要等，不能讓保護整台的那一條停著。"""
    waits = {}
    while True:
        time.sleep(RESUME_EVERY)
        try:
            if watchdog_notes():
                user_first_resume(registry(), ram_pool()["free_gib"], waits)
        except Exception as ex:  # noqa: BLE001  這條掛了模型就不會自己回來
            print("自動開回模型：", ex, file=sys.stderr)


# ---------------------------------------------------------------- 生不生得出字
# /v1/models 回得來不代表引擎還能算：實測 .27 的 Strata 在 GPU 重置後每個請求都回
# 「CUDA: unspecified launch failure」，/v1/models 卻照回 loaded，靜默壞了一週沒人發現。
# 所以每隔一段時間真的請它生 1 個 token。只有「明確回錯誤」才算數；逾時、連不上、忙線、還在載入
# 都當「這次量不到」不改判定（單請求的引擎正在服務長請求時，探測會排隊排到逾時，不能因此判壞）。
GEN_EVERY, GEN_FAILS, GEN_TIMEOUT = 300, 2, 60   # 5 分鐘探一次，連續 2 次明確失敗才標「生不出字」
GATE_KINDS = ("magnitude", "mlx")                 # 自己不擋區網或不收金鑰檔、由代理的閘口擋在前面的引擎
SIDE_KINDS = ("basalt", *GATE_KINDS)              # 服務叫 xc-<欄位>-<引擎>.service 的引擎
FILE_KINDS = ("llama", *SIDE_KINDS)               # 欄位設定檔用同一組鍵（埠、名稱、金鑰檔）的引擎
GEN_KINDS = ("strata", *FILE_KINDS)
THREE_DIALECTS = ("strata", "basalt", "magnitude")
_GEN = {}                                         # 欄位 id → {"ok", "at", "error", "fails"}
_GEN_LOCK = threading.Lock()
_GEN_BUSY = set()                                 # 探測還沒回來的欄位


def gen_verdict(status, data):
    """一次探測的結果：True＝生得出字、False＝明確壞了、None＝這次量不到。"""
    if status == 200 and isinstance(data, dict) and data.get("choices"):
        return True
    if status in (0, 401, 429, 503):              # 連不上／要金鑰（我們帶了還 401＝設定問題，不是引擎壞）／忙線／載入中
        return None
    if status >= 400:
        return False
    return None


def gen_error_text(status, data):
    err = (data or {}).get("error") if isinstance(data, dict) else None
    msg = err.get("message") if isinstance(err, dict) else err
    return str(msg or f"HTTP {status}")[:200]


def gen_record(slot_id, verdict, error="", now=None):
    """記一次探測，回目前的判定。連續 GEN_FAILS 次明確失敗才把 ok 改成 False，成功一次就恢復。"""
    with _GEN_LOCK:
        rec = dict(_GEN.get(slot_id) or {"ok": None, "fails": 0})
        if verdict is True:
            rec.update(ok=True, fails=0, error="", at=int(now or time.time()))
        elif verdict is False:
            rec["fails"] = rec.get("fails", 0) + 1
            rec["last_error"] = error
            if rec["fails"] >= GEN_FAILS:
                rec.update(ok=False, error=error, at=int(now or time.time()))
        _GEN[slot_id] = rec
        return dict(rec)


def gen_forget(slot_id):
    with _GEN_LOCK:
        _GEN.pop(slot_id, None)


def gen_state(slot_id):
    with _GEN_LOCK:
        rec = _GEN.get(slot_id)
        return {k: rec.get(k) for k in ("ok", "at", "error")} if rec and rec.get("ok") is not None else None


def embed_dims(data):
    """嵌入回應的向量有幾維；格式不對回0。"""
    rows = (data or {}).get("data") if isinstance(data, dict) else None
    vec = rows[0].get("embedding") if isinstance(rows, list) and rows and isinstance(rows[0], dict) else None
    return len(vec) if isinstance(vec, list) else 0


def gen_probe(slot):
    """請這個欄位生 1 個 token。回 (verdict, 錯誤文字)。"""
    _, port, key = _api_parts(slot)
    if not port:
        return None, ""
    if "嵌入" in (slot.get("caps") or []):
        st, data, _ = _http_json(f"http://127.0.0.1:{int(port)}/v1/embeddings", body={"input": "hi"}, key=key, timeout=GEN_TIMEOUT)
        v = True if st == 200 and embed_dims(data) else False if st >= 400 and st not in (401, 429, 503) else None
        return v, ("" if v is not False else gen_error_text(st, data))
    body = {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 1, "temperature": 0}
    st, data, _ = _http_json(f"http://127.0.0.1:{int(port)}/v1/chat/completions", body=body, key=key,
                             timeout=GEN_TIMEOUT)
    v = gen_verdict(st, data)
    return v, ("" if v is not False else gen_error_text(st, data))


def _gen_one(sl, probe):
    try:
        v, err = probe(sl)
        gen_record(sl["id"], v, err)
    finally:
        with _GEN_LOCK:
            _GEN_BUSY.discard(sl["id"])


def gen_check(reg, probe=None, wait=True):
    """探一輪：跑著的語言模型欄位各開一條執行緒同時探，一個忙線的欄位不會拖到後面的；
    上一輪還沒回的欄位這輪不再送（不讓探測在單請求的引擎前面排成一串）。正在換模型的跳過；不跑了的清掉判定。"""
    probe = probe or gen_probe
    threads = []
    for sl in reg["slots"]:
        if sl.get("kind") not in GEN_KINDS or not sl.get("unit"):
            continue
        with _LOAD_LOCK:
            loading = (_LOAD.get(sl["id"]) or {}).get("state") == "loading"
        if unit_state(sl["unit"]) != "active":
            with _GEN_LOCK:
                _GEN.pop(sl["id"], None)
            continue
        if loading:
            continue
        with _GEN_LOCK:
            if sl["id"] in _GEN_BUSY:
                continue
            _GEN_BUSY.add(sl["id"])
        t = threading.Thread(target=_gen_one, args=(sl, probe), daemon=True)
        t.start()
        threads.append(t)
    if wait:
        deadline = time.time() + GEN_TIMEOUT + 5
        for t in threads:
            t.join(max(0.0, deadline - time.time()))
    return len(threads)


def gen_watch():
    time.sleep(60)                                # 剛開機讓服務先起來
    while True:
        t0 = time.time()
        try:
            gen_check(registry())
        except Exception as ex:  # noqa: BLE001  探測自己不能掛
            print("生字探測：", ex, file=sys.stderr)
        time.sleep(max(1.0, GEN_EVERY - (time.time() - t0)))   # 每 5 分鐘一輪，從這輪開始算，不是等探完才算


def llama_layout(m, machine, cards, gpu_ids, ctx, parallel, back_gib):
    """一般啟動（不開檔案映射）的放法：權重全部進快速層；獨立顯卡放不下的 MoE 自動把專家搬到系統記憶體。
    split 是給畫面三色條的：放顯示卡（統一記憶體機＝那一整塊）／系統記憶體／硬碟各幾 GiB。"""
    mm = machine.get("memory_model", "discrete")
    cpu_moe = auto_cpu_moe(m, machine, cards, gpu_ids, ctx, parallel, back_gib)
    est = llama_est(m, machine, ctx, parallel, cpu_moe)
    return {"mode": "cpu_moe" if cpu_moe else "normal", "cpu_moe": cpu_moe, "ngl": 999, "mmap": False,
            "est_vram": est["vram"], "est_ram": est["ram"], "kv": est["kv"], "kv_ram_frac": 0.0,
            "moved_gib": est["moved_gib"],
            "split": {"gpu": round(est["vram"] + est["kv"] + (est["ram"] if mm == "unified_single" else 0), 1),
                      "ram": round(est["moved_gib"], 1), "disk": 0.0}}


def disk_layout(m, machine, cards, gpu_ids, ctx, parallel, back_gib, ram_free_gib=None):
    """用硬碟執行：以檔案映射（mmap）啟動，權重不必全部放進記憶體，沒放進去的按需從硬碟讀。
    准入只算「不是檔案映射」的部分：KV、引擎計算緩衝、投影檔、放進 GPU 的層（那幾層是複製進顯存的，不能被換出）。
      unified_split   AI 395 這類 BIOS 切兩塊的機器：GPU 那一塊當成一張卡，放法跟獨立顯卡一樣；
                      系統那一小塊只拿來當頁快取（作業系統隨時可以丟掉，不會佔死），准入只算丟不掉的部分，
                      跑起來之後另有看門狗（disk_watchdog）盯著系統那塊
      unified_single  Apple：-ngl 999（Metal 直接用映射的記憶體，不另外複製）；
                      其他（DGX Spark、Jetson）：-ngl 0——CUDA 會把卸載的層複製成不可換頁的記憶體，等於沒映射
      discrete        -ngl 照顯存放得下的層數；KV 跟著層走，沒放 GPU 的層的 KV 在系統記憶體
    ram_free_gib：系統記憶體現在可用多少（算頁快取放得下多少、溢出到硬碟多少），None＝不算溢出量"""
    mm = machine.get("memory_model", "discrete")
    fl = floors(machine)
    size, mmproj = float(m["size_gib"]), float(m.get("mmproj_gib") or 0)
    kv = llama_kv_gib(m, ctx, parallel)
    layers = max(1, int(m.get("layers") or 1))
    moe = moe_disk_layout(m, machine, cards, gpu_ids, ctx, parallel, back_gib, ram_free_gib)
    if moe:
        return moe
    if mm == "unified_single":
        ngl = 999 if OS == "darwin" else 0
        est_vram, est_ram, frac = round(1.0 + mmproj, 1), 1.5, 0.0
        pinned = est_vram + est_ram + kv
        cache = None if ram_free_gib is None else max(0.0, ram_free_gib - fl["ram"] - pinned)
        cached = size if cache is None else min(size, cache)
        split = {"gpu": pinned + cached, "ram": 0.0, "disk": size - cached}
        gpu_w = 0.0
    else:
        use = [c for c in cards if not gpu_ids or str(c["id"]) in gpu_ids]
        avail = sum(c["free_gib"] for c in use) + back_gib - fl["vram"] if use else 0.0
        per = size / layers + kv / layers
        room = avail - 1.0 - mmproj
        n = max(0, min(layers, int(room // per))) if use and room > 0 and per > 0 else 0
        ngl = n
        gpu_w = size * n / layers
        frac = round(1 - n / layers, 4)
        est_vram = round(gpu_w + 1.0 + mmproj, 1) if use else 0.0
        est_ram = round(2.5 + (0.0 if use else 1.0 + mmproj), 1)
        rest = size - gpu_w
        cache = None if ram_free_gib is None else max(0.0, ram_free_gib - fl["ram"] - est_ram - kv * frac)
        cached = rest if cache is None else min(rest, cache)
        split = {"gpu": est_vram + kv * (1 - frac), "ram": cached + kv * frac, "disk": rest - cached}
    return {"mode": "disk", "cpu_moe": 0, "ngl": ngl, "mmap": True, "est_vram": est_vram, "est_ram": est_ram,
            "kv": round(kv, 2), "kv_ram_frac": frac, "moved_gib": 0.0, "gpu_weights_gib": round(gpu_w, 1),
            "split": {k: round(max(0.0, v), 1) for k, v in split.items()}}


def moe_disk_layout(m, machine, cards, gpu_ids, ctx, parallel, back_gib, ram_free_gib=None):
    """MoE 模型用硬碟執行：照張量種類分層，不是整層切。
    注意力、共用權重、KV 放顯示卡（-ngl 999）→ 專家層從第一層起留在檔案映射的記憶體（--n-cpu-moe N）→
    記憶體放不下的專家由作業系統按需從 SSD 讀。每 token 只用到少數幾個專家，所以比整層搬出去快得多。
      discrete        顯卡先放注意力＋共用＋KV，剩下的空間放得下幾層專家就放幾層，其餘 N 層留在映射記憶體
      unified_split   跟 discrete 同一套：GPU 那一塊放注意力、共用與 KV，專家留在系統那塊的頁快取與 SSD
      unified_single  Apple 以外（DGX Spark、Jetson）：CUDA 會把放上 GPU 的張量複製成不可換頁的記憶體，
                      所以專家全部留在映射記憶體（N＝全部），只有注意力與共用部分常駐；Apple 走原本的整層映射
    不是 MoE、拿不到專家比例、或連注意力＋KV 都放不進顯卡時回 None，由呼叫端用整層的放法。"""
    mm = machine.get("memory_model", "discrete")
    frac, n_exp = m.get("expert_layer_frac"), int(m.get("expert_layers") or 0)
    if not m.get("moe") or not frac or n_exp <= 0 or (mm == "unified_single" and OS == "darwin"):
        return None
    fl = floors(machine)
    size, mmproj = float(m["size_gib"]), float(m.get("mmproj_gib") or 0)
    kv = llama_kv_gib(m, ctx, parallel)
    per = frac * size                                    # expert_layer_frac＝每一層專家占整顆的比例
    experts = min(size, per * n_exp)
    dense = size - experts
    if mm == "unified_single":
        n_cpu = n_exp
        pinned = dense + 1.0 + mmproj + kv
        est_vram, est_ram = round(dense + 1.0 + mmproj, 1), 1.5
        cache = None if ram_free_gib is None else max(0.0, ram_free_gib - fl["ram"] - pinned - est_ram)
        cached = experts if cache is None else min(experts, cache)
        split = {"gpu": pinned + est_ram + cached, "ram": 0.0, "disk": experts - cached}
        gpu_w = dense
    else:
        use = [c for c in cards if not gpu_ids or str(c["id"]) in gpu_ids]
        if not use:
            return None
        avail = sum(c["free_gib"] for c in use) + back_gib - fl["vram"]
        room = avail - 1.0 - mmproj - kv - dense
        if room < 0:
            return None
        n_gpu = min(n_exp, int(room // per)) if per > 0 else n_exp
        n_cpu = n_exp - n_gpu
        gpu_w = dense + n_gpu * per
        est_vram, est_ram = round(gpu_w + 1.0 + mmproj, 1), 2.5
        rest = n_cpu * per
        cache = None if ram_free_gib is None else max(0.0, ram_free_gib - fl["ram"] - est_ram)
        cached = rest if cache is None else min(rest, cache)
        split = {"gpu": est_vram + kv, "ram": cached, "disk": rest - cached}
    if n_cpu == 0:
        return None                                     # 全部放得進顯卡就不必用硬碟執行
    return {"mode": "disk", "tiered": True, "cpu_moe": n_cpu, "ngl": 999, "mmap": True, "est_vram": est_vram,
            "est_ram": est_ram, "kv": round(kv, 2), "kv_ram_frac": 0.0, "moved_gib": 0.0,
            "gpu_weights_gib": round(gpu_w, 1), "split": {k: round(max(0.0, v), 1) for k, v in split.items()}}


def llama_kv_gib(prof, ctx, parallel=1):
    """全注意力層：上下文 × 並行；滑動視窗層：每條序列各自留一個視窗，所以是 min(上下文, 視窗) × 並行。"""
    swa = prof.get("swa_window") or ctx
    return (prof.get("kv_full_bpt", 0) * ctx * parallel
            + prof.get("kv_swa_bpt", 0) * min(ctx, swa) * parallel) / GIB


def llama_build_no(path, version_text):
    """llama-server 的版本號。網頁編譯是淺層下載（只抓那一版），--version 會回 1；
    這時改用資料夾名稱裡的正式版編號（llama.cpp-b11870 → 11870），不然自動挑選會把新編的當成最舊的。"""
    m = re.search(r"version: [^\n]*?build (\d+)|version: (\d+)", version_text or "")
    ver = int(next(x for x in m.groups() if x)) if m else 0
    d = re.search(r"llama\.cpp-b(\d+)", path)
    return int(d.group(1)) if d and ver <= 1 else ver     # 只有淺層編譯（回 0 或 1）才看資料夾名稱


def imported_exes(prefix):
    """手動匯入的包：照 .xconsole-exe 記的相對位置找執行檔（不能跳出那個資料夾）。"""
    out = []
    for mark in glob.glob(os.path.join(HOME, prefix + "-import-*", ".xconsole-exe")):
        d = os.path.dirname(mark)
        rel = (load_text(mark) or "").strip()
        exe = os.path.realpath(os.path.join(d, rel))
        if rel and exe.startswith(os.path.realpath(d) + os.sep) and os.path.isfile(exe):
            out.append(os.path.join(d, rel))
    return out


def llama_globs():
    """家目錄下所有 llama-server：網頁編譯的（llama.cpp-bNNNN/build/bin/）與官方預編譯的（llama.cpp-bNNNN-<平台>/）。"""
    pats = ("llama.cpp*/build*/bin/llama-server", "llama.cpp*/build*/bin/Release/llama-server", "llama.cpp*/llama-server")
    found = {c for pat in pats for c in glob.glob(os.path.join(HOME, pat + EXE))} | set(imported_exes("llama.cpp"))
    if OS == "darwin":
        found |= {c for c in ("/opt/homebrew/bin/llama-server", "/usr/local/bin/llama-server") if os.path.exists(c)}
    return sorted(found)


GPU_LIBS = (("CUDA", "ggml-cuda"), ("ROCm", "ggml-hip"), ("Vulkan", "ggml-vulkan"), ("Metal", "ggml-metal"))
CPU_BACKEND = "只有 CPU"          # llama_backend 認不出 GPU 函式庫時回這個，畫面也照這個字顯示


def llama_backend(exe):
    try:
        libs = os.listdir(os.path.dirname(exe))
    except OSError:
        return CPU_BACKEND
    return next((b for b, key in GPU_LIBS if any(key in x for x in libs)), CPU_BACKEND)


BLACKWELL_RX = re.compile(r"blackwell|\bgb10\b|gb20\d|dgx spark|\bb[123]00\b|rtx\s*50[5-9]0|rtx\s*pro\s*\d{4}\b(?=.*blackwell)", re.I)


def engine_cuda_version(exe):
    """這支llama-server是用哪一版CUDA編的：(主, 次)，次版本認不出來是None；不是CUDA版回None。
    官方預編譯的資料夾名稱帶版本（win-cuda-12.4-x64）；在這台編的看CMakeCache；Windows再看cudart64_NN.dll。"""
    if not exe:
        return None
    m = re.search(r"cuda-(\d+)\.(\d+)", exe.replace("\\", "/"), re.I)
    if m:
        return int(m.group(1)), int(m.group(2))
    d = os.path.dirname(exe)
    for cache in (os.path.join(d, "..", "CMakeCache.txt"), os.path.join(d, "..", "..", "CMakeCache.txt")):
        mm = re.search(r"CMAKE_CUDA_COMPILER_VERSION:\w+=(\d+)\.(\d+)", load_text(cache) or "")
        if mm:
            return int(mm.group(1)), int(mm.group(2))
    try:
        libs = os.listdir(d)
    except OSError:
        return None
    for x in libs:
        mm = re.fullmatch(r"cudart64_(\d+)\.dll", x, re.I)
        if mm:
            return int(mm.group(1)), None
    return None


def engine_gpu_warn(nv_names, other_gpu, backend, cuda_ver, driver_major, cpu_forced=False):
    """推理引擎的版本跟這台的顯示卡配不配。回[{"code", "title", "text"}]，畫面照著顯示並給「重新安裝推理引擎」。"""
    if cpu_forced or not backend:
        return []
    out = []
    if nv_names and backend == "CUDA" and cuda_ver and any(BLACKWELL_RX.search(n) for n in nv_names) \
            and (cuda_ver[0] < 12 or (cuda_ver[0] == 12 and cuda_ver[1] is not None and cuda_ver[1] < 8)):
        out.append({"code": "blackwell_cuda", "title": "這張顯示卡要新版推理引擎",
                    "text": f"{nv_names[0]}是Blackwell架構，要用CUDA 12.8以上編的推理引擎；現在裝的是CUDA "
                            f"{cuda_ver[0]}.{cuda_ver[1] if cuda_ver[1] is not None else 'x'}版，載入模型會失敗。重新安裝會自動挑對的版本。"})
    if nv_names and backend == "Vulkan":
        out.append({"code": "nvidia_vulkan", "title": "可以換成更快的CUDA版引擎",
                    "text": (f"{nv_names[0]}用CUDA版比Vulkan版快也比較穩；驅動（{driver_major}）已經夠新，重新安裝會換成CUDA版。"
                             if driver_major and driver_major >= 580 else
                             f"{nv_names[0]}現在用的是Vulkan版。把NVIDIA驅動更新到580以上，再重新安裝推理引擎，就會換成更快的CUDA版。")})
    if (nv_names or other_gpu) and backend == CPU_BACKEND:
        out.append({"code": "cpu_engine", "title": "推理引擎用不上顯示卡",
                    "text": "這台有顯示卡，但裝的推理引擎是只用CPU的版本，模型會跑得很慢。重新安裝推理引擎會依顯示卡挑加速方式。"})
    return out


_ENGINE_WARN = {"at": 0.0, "key": None, "val": []}


def nvidia_driver_major():
    _, out, _ = sh(["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"], timeout=15)
    m = re.match(r"(\d+)", (out or "").strip())
    return int(m.group(1)) if m else None


def engine_warnings(reg=None):
    """每15秒的狀態要帶，查一次要跑nvidia-smi與llama-server --version：快取五分鐘，換了引擎就重查。"""
    reg = reg or registry()
    exe = llama_server_exe(reg)
    key = (exe, os.path.getmtime(exe) if exe and os.path.exists(exe) else 0, cpu_only_machine(reg["machine"]))
    if _ENGINE_WARN["key"] == key and time.time() - _ENGINE_WARN["at"] < 300:
        return _ENGINE_WARN["val"]
    val = []
    if exe:
        nv = [g["name"] for g in probe_nvidia() or []]
        other = bool(not nv and (probe_amd_sysfs() or probe_intel_sysfs() or probe_win_adapters()))
        val = engine_gpu_warn(nv, other, llama_backend(exe), engine_cuda_version(exe),
                              nvidia_driver_major() if nv else None, key[2])
    _ENGINE_WARN.update(at=time.time(), key=key, val=val)
    return val


def llama_server_exe(reg=None):
    """這台用哪支 llama-server：登錄檔指定的優先，否則挑家目錄下版本號最大、有 GPU 後端的那支。"""
    reg = reg or registry()
    want = reg["machine"].get("llama_server")
    if want and os.path.exists(expand(want)):
        return expand(want)
    best, best_ver = None, -1
    cpu_only, forced = cpu_only_machine(reg["machine"]), ACCELS.get(accel(reg["machine"]))
    for cand in llama_globs():
        rc, out, err = exe_version(cand)
        ver = llama_build_no(cand, out + err)
        backend = llama_backend(cand)
        score = ver + (10 ** 6 if (backend != CPU_BACKEND) != cpu_only else 0) + (10 ** 7 if backend == forced and not cpu_only else 0)
        if rc == 0 and score > best_ver:
            best, best_ver = cand, score
    return best


def kv_per_token(prof, ctx):
    """每個token的KV占多少位元組；滑動視窗的層只留視窗那一段，平均攤到整個上下文。"""
    return prof.get("kv_full_bpt", 0) + prof.get("kv_swa_bpt", 0) * min(1.0, (prof.get("swa_window") or ctx) / ctx)


def llama_config(path):
    raw = load_json(path, None)
    if not raw:
        return None
    prof = _profile_cached(raw.get("model", "")) or {}
    par = int(raw.get("parallel", 1) or 1)
    ctx = int(raw.get("ctx", 4096) or 4096)
    # kv_worst 用「每 token 位元組 × 上下文 × 並行」：滑動視窗層折算成「每條序列」平均每 token 的位元組
    eff = effective_perf(raw)
    per = kv_per_token(prof, ctx) if prof else None
    if per:
        per *= kv_factor(eff["kv"], eff["fa"])
    return {"max_context": ctx, "kv": eff["kv"], "kv_grow": False, "parallel": par,
            "expert_cache": None, "resident_budget_gib": 0.0, "fit_max_tokens": False,
            "port": raw.get("port"), "model_name": raw.get("alias"), "exe": raw.get("exe"),
            "kv_bytes_per_cell": int(per) if per else None,
            # 用硬碟執行（檔案映射）：沒放 GPU 的層，KV 在系統記憶體（admit 照這個比例分到兩個池）
            "kv_ram_frac": float(raw.get("kv_ram_frac") or 0) if raw.get("disk") else 0.0,
            "disk_mode": bool(raw.get("disk")),
            "_native": raw.get("model"), "_pack": None, "engine": "llama", "embedding": bool(raw.get("embedding")), "arch": prof.get("arch"),
            "think_control": prof.get("think_control") or "", "think_switch": bool(prof.get("thinking")),
            "thinking": raw.get("reasoning") or "auto"}     # 啟動時的思考模式：對話頁的「思考：開／關」預設照這個


def llama_key(raw):
    p = (raw or {}).get("api_key_file")
    try:
        with open(p, encoding="utf-8") as fh:
            return next((ln.strip() for ln in fh if ln.strip() and not ln.startswith("#")), "")
    except (OSError, TypeError):
        return ""


def new_api_key():
    return "xc-" + secrets.token_urlsafe(32)


def lan_key(host, key, prev_host=None):
    """剛開放給區網的欄位沒有金鑰就配一把，不然同網段任何人都能直接用。回新金鑰，或 None（不必配）。
    prev_host：欄位原本的監聽位址；全新的欄位給 None。原本就對區網開放又沒金鑰的不動：是使用者選的，硬加會讓已串接的工具斷線。"""
    return new_api_key() if host != "127.0.0.1" and not key and prev_host in (None, "127.0.0.1") else None


def write_llama_key(slot_id, key):
    p = engine_file(slot_id, ".key")
    if not key:
        if os.path.exists(p):
            os.remove(p)
        return None
    os.makedirs(ENGINE_DIR, mode=0o700, exist_ok=True)
    fd = os.open(p + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(key.strip())               # 不留結尾換行：有些用戶端把換行當成金鑰的一部分
    os.replace(p + ".tmp", p)
    return p


# 自訂啟動引數（執行頁「高階：啟動引數」）：只收這些調校用的參數，任何會指到檔案、改監聽位址、
# 換模型或金鑰的參數一律不收（--host、--port 由主控台管；-m、--mmproj、--api-key-file 由欄位設定管）
LLAMA_ARG_OK = {
    "-ngl", "--n-gpu-layers", "--gpu-layers", "-c", "--ctx-size", "-ot", "--override-tensor", "--n-cpu-moe", "-ncmoe",
    "--cpu-moe", "-cmoe", "-ts", "--tensor-split", "-sm", "--split-mode", "-mg", "--main-gpu", "-t", "--threads",
    "-tb", "--threads-batch", "-b", "--batch-size", "-ub", "--ubatch-size", "-fa", "--flash-attn", "-ctk", "--cache-type-k",
    "-ctv", "--cache-type-v", "-np", "--parallel", "-cb", "--cont-batching", "-nocb", "--no-cont-batching", "--mlock",
    "--no-mmap", "--mmap", "--numa", "--prio", "--poll", "--temp", "--top-k", "--top-p", "--min-p", "--repeat-penalty",
    "--presence-penalty", "--frequency-penalty", "--seed", "-n", "--n-predict", "--keep", "--rope-scaling", "--rope-scale",
    "--rope-freq-base", "--rope-freq-scale", "--yarn-orig-ctx", "--yarn-ext-factor", "--yarn-attn-factor",
    "--yarn-beta-slow", "--yarn-beta-fast", "--no-kv-offload", "-nkvo", "--kv-unified", "-kvu", "--swa-full",
    "--cache-reuse", "--defrag-thold", "-dt", "--no-warmup", "--reasoning-budget", "--reasoning-format", "--chat-template",
    "--draft-max", "--draft-min", "--draft-p-min", "--spec-replace", "--override-kv", "--slot-prompt-similarity", "-sps",
    "--context-shift", "--no-context-shift", "--cache-ram", "-cram", "--threads-http", "--load-mode",
    "--spec-type", "--spec-ngram-mod-n-match", "--spec-ngram-mod-n-min", "--spec-ngram-mod-n-max", "--spec-draft-n-max",
    "--reasoning", "--fit", "--fit-target", "-dev", "--device",
}
# 自己寫了這些，自動分層就讓位（對應的自動參數不加）
LLAMA_AUTO_LAYERS = {"-ngl", "--n-gpu-layers", "--gpu-layers", "-ot", "--override-tensor", "--n-cpu-moe", "-ncmoe",
                     "--cpu-moe", "-cmoe", "-ts", "--tensor-split"}
LLAMA_AUTO_CTX = {"-c", "--ctx-size"}
LLAMA_VAL_RX = re.compile(r"[\w.,:=+*\\\[\]()|^$?{}<> -]{1,200}")


# ---- 執行頁的效能選項：Flash Attention、KV快取精度、推測解碼
KV_TYPES = ("f16", "q8_0", "q4_0")
# 每32個值一個區塊：f16佔64位元組、q8_0佔34、q4_0佔18。跟console/recommend.py的KV_FACTOR一致
KV_FACTOR = {"f16": 1.0, "q8_0": 34 / 64, "q4_0": 18 / 64}
SPEC_MODES = ("mtp", "ngram")
SPEC_ARGS = {"mtp": ["--spec-type", "draft-mtp"],
             "ngram": ["--spec-type", "ngram-mod", "--spec-ngram-mod-n-match", "24",
                       "--spec-ngram-mod-n-min", "48", "--spec-ngram-mod-n-max", "64"]}
SPEC_HELP_KEY = {"mtp": "draft-mtp", "ngram": "ngram-mod"}
MAX_PARALLEL = 16
# 兼容模式：顯示卡計算出錯時一級一級往保守設定退。每一級都包含前面幾級
SAFE_LEVELS = {1: "KV快取不量化、關掉推測解碼", 2: "再關掉Flash Attention", 3: "再關掉CUDA Graphs與Vulkan矩陣加速",
               4: "再不載看圖元件", 5: "再改用cuBLAS計算、調小批次"}
SAFE_MAX = max(SAFE_LEVELS)
SAFE_ENV = {3: {"GGML_CUDA_DISABLE_GRAPHS": "1", "GGML_VK_DISABLE_COOPMAT": "1", "GGML_VK_DISABLE_COOPMAT2": "1"},
            5: {"GGML_CUDA_FORCE_CUBLAS": "1", "GGML_VK_DISABLE_INTEGER_DOT_PRODUCT": "1"}}


def kv_factor(kv, fa=None):
    """KV快取精度換成「每token位元組」的倍數（f16＝1）。Flash Attention關掉時llama.cpp只能量化K，V維持f16。"""
    f = KV_FACTOR.get(kv or "f16", 1.0)
    return (f + (f if fa != "off" else 1.0)) / 2


def kv_scaled(prof, kv, fa=None):
    """照KV精度縮放模型的每token KV位元組：准入試算、分層規劃、執行頁的KV數字都吃這一份。"""
    k = kv_factor(kv, fa)
    if k == 1.0 or not prof:
        return prof
    return {**prof, "kv_full_bpt": (prof.get("kv_full_bpt") or 0) * k, "kv_swa_bpt": (prof.get("kv_swa_bpt") or 0) * k}


def check_perf(fa, kv, spec):
    """網頁送來的效能選項。回錯誤字串或None；None的欄位代表沿用上次的設定。"""
    if fa not in (None, "on", "off", "auto"):
        return "Flash Attention只能是on、off或auto"
    if kv not in (None, *KV_TYPES):
        return "KV快取精度只能是f16、q8_0、q4_0"
    if spec not in (None, "", "off", *SPEC_MODES):
        return "推測解碼只能是off、mtp、ngram"
    return None


def check_run_opts(parallel=None, vision=None, mmap=None):
    """網頁送來的其他啟動選項。回錯誤字串或None；None的欄位代表沿用這顆模型上次的設定。"""
    if parallel is not None and (isinstance(parallel, bool) or not isinstance(parallel, int) or not 1 <= parallel <= MAX_PARALLEL):
        return f"同時處理的請求數要是1～{MAX_PARALLEL}的整數"
    for name, v in (("看圖", vision), ("檔案映射", mmap)):
        if v is not None and not isinstance(v, bool):
            return f"{name}只能是開或關"
    return None


def perf_customized(p):
    """這組啟動選項有沒有改過預設值。"""
    return p.get("fa") in ("on", "off") or p.get("kv") not in (None, "f16") or bool(p.get("spec")) or p.get("vision") is False \
        or bool(p.get("mmap")) or int(p.get("parallel") or 1) > 1


def extra_gib(m, eff):
    """跟著主模型一起載的檔案占多少：看圖元件與獨立的MTP草稿檔，關掉的不算。"""
    return (m.get("mmproj_gib") or 0.0 if eff["mmproj"] else 0.0) + (m.get("mtp_gib") or 0.0 if eff["spec"] == "mtp" else 0.0)


def effective_perf(raw):
    """設定檔的效能選項套上兼容模式之後，實際啟動用的值。"""
    lv = max(0, min(SAFE_MAX, int(raw.get("safe_level") or 0)))
    fa = raw.get("fa") if raw.get("fa") in ("on", "off") else None
    kv = raw.get("kv") if raw.get("kv") in KV_TYPES else "f16"
    spec = raw.get("spec") if raw.get("spec") in SPEC_MODES else None
    if lv >= 1:
        kv, spec = "f16", None
    if lv >= 2:
        fa = "off"
    env = {}
    for n, e in SAFE_ENV.items():
        if lv >= n:
            env.update(e)
    return {"fa": fa, "kv": kv, "spec": spec, "level": lv, "mmproj": lv < 4 and raw.get("vision") is not False, "small_batch": lv >= 5, "env": env}


def fa_args(exe, mode):
    """Flash Attention的寫法跟著llama.cpp版本走：新版 -fa on|off|auto，舊版 -fa是開關（不帶值）。"""
    text = _llama_help(exe)
    if "--flash-attn" in text and not re.search(r"--flash-attn\s+\[?(?:on|FA)", text):
        return ["-fa"] if mode == "on" else []
    return ["-fa", mode]


def engine_spec_modes(exe):
    """這支引擎支援哪幾種推測解碼（看 --help有沒有那個寫法）。"""
    text = _llama_help(exe) if exe else ""
    return [k for k in SPEC_MODES if SPEC_HELP_KEY[k] in text]


def model_spec_modes(prof, engine_modes):
    """這顆模型能用的推測解碼：MTP要模型自己帶MTP預測層，n-gram每顆都能用。"""
    return [k for k in engine_modes if k != "mtp" or (prof or {}).get("mtp")]


def perf_args(raw, eff, custom_flags):
    """效能選項與兼容模式要加的參數。自訂引數寫了同一項就用自訂的。"""
    exe = raw["exe"]
    out = []
    if not custom_flags & {"-fa", "--flash-attn"}:
        if eff["fa"] == "off":
            out += fa_args(exe, "off")
        elif eff["fa"] == "on" or eff["kv"] != "f16":
            out += fa_args(exe, "on")              # 量化V一定要開Flash Attention
    if eff["kv"] != "f16":
        if not custom_flags & {"-ctk", "--cache-type-k"}:
            out += ["-ctk", eff["kv"]]
        if eff["fa"] != "off" and not custom_flags & {"-ctv", "--cache-type-v"}:
            out += ["-ctv", eff["kv"]]
    if eff["spec"] and not custom_flags & {"--spec-type"} and SPEC_HELP_KEY[eff["spec"]] in _llama_help(exe):
        out += SPEC_ARGS[eff["spec"]] + (["-md", raw["mtp_file"]] if eff["spec"] == "mtp" and raw.get("mtp_file") else [])
    if eff["small_batch"] and not custom_flags & {"-ub", "--ubatch-size", "-b", "--batch-size"}:
        out += ["-ub", "256"]
    return out


def parse_llama_args(text):
    """網頁貼上的啟動引數 → 參數清單。回 (清單, 錯誤)。不准檔案路徑、不准 shell 字元、最多 40 個。"""
    text = str(text or "").strip()
    if not text:
        return [], None
    if len(text) > 2000:
        return None, "啟動引數太長（上限 2,000 字）"
    try:
        toks = shlex.split(text)
    except ValueError:
        return None, "啟動引數的引號沒有成對"
    if len(toks) > 40:
        return None, "啟動引數最多 40 個"
    for t in toks:
        if t.startswith("-") and not re.fullmatch(r"-?\d+(\.\d+)?", t):
            flag = t.split("=", 1)[0]
            if flag not in LLAMA_ARG_OK:
                return None, f"不接受 {flag}：這裡只收調校效能與取樣的參數（模型、監聽位址、金鑰、任何檔案路徑由主控台管）"
            if "=" in t and not LLAMA_VAL_RX.fullmatch(t.split("=", 1)[1]):
                return None, f"{flag} 的值有不允許的字元"
        elif "/" in t or (OS == "windows" and re.search(r"^[A-Za-z]:|\\\\", t)) or t.startswith("~") or not LLAMA_VAL_RX.fullmatch(t):
            return None, f"「{t[:40]}」不像參數值：不能放檔案路徑或特殊字元"
    return toks, None


def llama_custom_args(raw, reg=None):
    reg = reg or registry()
    return list((reg.get("llama_custom_args") or {}).get(os.path.abspath(raw.get("model") or ""), []))


def llama_argv(raw, reg=None):
    """設定檔 → llama-server 參數。金鑰只給檔案路徑（--api-key-file），不放進指令列（ps 看得到）。
    這顆模型有自訂啟動引數就接在最後；自己寫了分層或上下文，對應的自動參數就不加。"""
    reg = reg or registry()
    custom = llama_custom_args(raw, reg)
    flags = {t.split("=", 1)[0] for t in custom if t.startswith("-")}
    own_layers, own_ctx = bool(flags & LLAMA_AUTO_LAYERS), bool(flags & LLAMA_AUTO_CTX)
    ctx, par = int(raw.get("ctx", 4096)), int(raw.get("parallel", 1))
    # fit：多張卡又要把專家搬到系統記憶體時，交給 llama.cpp 的 --fit 依每張卡當下實際剩多少去分。
    # 自己帶 --n-cpu-moe 只會搬「前幾層」，那幾層全在第一張卡，後面那張一點都沒變輕（2× 48 GB 換 118B MoE 實測爆在卡 1）
    use_fit = bool(raw.get("fit")) and not own_layers and "--fit" in _llama_help(raw["exe"])
    eff = effective_perf(raw)
    # 這台只用CPU（例：顯示卡驅動壞了，按過「改用CPU版引擎」）：不放任何層到顯示卡
    cpu_only = cpu_only_machine(reg["machine"])
    argv = [raw["exe"], "-m", raw["model"], "--host", raw.get("host", "0.0.0.0"), "--port", str(raw["port"])]
    if not own_ctx:
        argv += ["-c", str(ctx * par)]
    if not flags & {"-np", "--parallel"}:
        argv += ["-np", str(par)]
    if not own_layers and not use_fit:
        argv += ["-ngl", "0" if cpu_only else str(raw.get("ngl", 999))]
    if cpu_only and not flags & {"-dev", "--device"} and "--device" in _llama_help(raw["exe"]):
        argv += ["--device", "none"]
    argv += ["--alias", raw["alias"], "--jinja"]
    if raw.get("mmproj") and eff["mmproj"]:
        argv += ["--mmproj", raw["mmproj"]]
    if raw.get("cpu_moe") and not own_layers and not use_fit:
        argv += ["--n-cpu-moe", str(int(raw["cpu_moe"]))]
    if use_fit and "--fit-target" in _llama_help(raw["exe"]):
        # --fit 預設每張卡只留 1024 MiB；改成這台設定的顯存底線，准入算過的保留量不會被它吃掉
        argv += ["--fit", "on", "--fit-target", str(int(floors(reg["machine"]).get("vram", 1) * 1024))]
    if raw.get("embedding"):
        # 嵌入模型一段文字要一次算完：批次不夠大時，長一點的段落會直接被引擎拒絕
        argv += ["--embeddings", "-b", str(ctx), "-ub", str(ctx)]
    argv += reasoning_args(raw["exe"], raw.get("reasoning"))
    if raw.get("max_tokens"):
        argv += ["-n", str(int(raw["max_tokens"]))]
    if raw.get("api_key_file") and os.path.exists(raw["api_key_file"]):
        argv += ["--api-key-file", raw["api_key_file"]]
    if not raw.get("mmap", False) and not flags & {"--mmap", "--no-mmap", "--load-mode"}:
        # 統一記憶體機開 mmap 會多一份頁快取，系統記憶體那塊先爆
        argv += no_mmap_args(raw["exe"])
    argv += perf_args(raw, eff, flags)
    if cpu_only and "-md" in argv and "-ngld" in _llama_help(raw["exe"]):
        argv += ["-ngld", "0"]
    extra = [str(x) for x in reg["machine"].get("llama_args") or [] if isinstance(x, (str, int))]
    if raw.get("disk"):
        # 用硬碟執行：准入沒有把權重算進記憶體，這時再關掉檔案映射或鎖住記憶體，權重就變成丟不掉的記憶體、會把機器吃爆
        extra, custom = strip_no_mmap(extra), strip_no_mmap(custom)
    return argv + extra + custom


DISK_UNSAFE_ARGS = {"--no-mmap", "--mlock", "--load-mode"}


def strip_no_mmap(toks):
    """拿掉會關掉檔案映射或鎖住記憶體的參數（--no-mmap、--mlock、--load-mode 與它的值）。"""
    out, skip = [], False
    for t in toks:
        if skip:
            skip = False
            continue
        flag = t.split("=", 1)[0]
        if flag in DISK_UNSAFE_ARGS:
            skip = flag == "--load-mode" and "=" not in t
            continue
        out.append(t)
    return out


def llama_cmd_text(raw, reg=None):
    """畫面上顯示的完整啟動指令（金鑰本身不在指令裡，只有金鑰檔的位置）。"""
    argv = llama_argv(raw, reg)
    q = (lambda a: f'"{a}"' if re.search(r'[\s"]', a) else a) if OS == "windows" else shlex.quote
    return " ".join(q(str(a)) for a in [os.path.basename(argv[0])] + argv[1:])


@functools.lru_cache(maxsize=8)
def _llama_help(exe):
    try:
        p = subprocess.run([exe, "--help"], capture_output=True, text=True, **CMD_TEXT, timeout=20, env=llama_launch_env(exe))
        return p.stdout + p.stderr
    except Exception:  # noqa: BLE001
        return ""


def reasoning_args(exe, mode):
    """思考模式（on／off／auto）的寫法跟著 llama.cpp 版本走：新版有 --reasoning，舊版只能用 --reasoning-budget 0 關掉。"""
    if mode not in ("on", "off"):
        return []
    text = _llama_help(exe)
    if "--reasoning [" in text or re.search(r"--reasoning\s+\[", text):
        return ["--reasoning", mode]
    if mode == "off" and "--reasoning-budget" in text:
        return ["--reasoning-budget", "0"]
    return []


@functools.lru_cache(maxsize=8)
def no_mmap_args(exe):
    """關 mmap 的寫法跟著 llama.cpp 版本走：build 11626（2026-10）起拿掉 --no-mmap、改成 --load-mode none，
    舊版帶新旗標、新版帶舊旗標都會 invalid argument 直接退出。看 --help 決定。"""
    # 用跟啟動時一樣的環境去問：靠 LD_LIBRARY_PATH 或 llama_env 才載得起來的那支，裸跑 --help 會失敗，
    # 結果就退回帶舊旗標，新版照樣起不來
    try:
        p = subprocess.run([exe, "--help"], capture_output=True, text=True, **CMD_TEXT, timeout=20, env=llama_launch_env(exe))
        text = p.stdout + p.stderr
    except Exception:  # noqa: BLE001
        text = ""
    return ["--load-mode", "none"] if "--load-mode" in text else ["--no-mmap"]


def llama_launch_env(exe, reg=None, gpus=None, safe_level=0):
    """llama-server 執行時的環境：登錄檔的 llama_env，加上執行檔目錄放進 LD_LIBRARY_PATH。啟動與偵測版本共用。
    欄位綁了卡就再加上綁卡的變數（蓋過llama_env裡同名的設定）；兼容模式要關的加速也在這裡關。"""
    reg = reg or registry()
    env = {**os.environ, **{str(k): str(v) for k, v in (reg["machine"].get("llama_env") or {}).items()}}
    env.update(visible_env(gpus))
    env.update(effective_perf({"safe_level": safe_level})["env"])
    lib = os.path.dirname(exe)
    # 執行檔旁邊的函式庫：Linux 靠 LD_LIBRARY_PATH；Windows 找 DLL 會看 PATH；macOS 的預編譯版用 @rpath，不必設
    var = {"linux": "LD_LIBRARY_PATH", "windows": "PATH"}.get(OS)
    if var:
        env[var] = lib + (os.pathsep + env[var] if env.get(var) else "")
    return env


def launch_llama(cfg_path):
    """systemd 服務的進入點：讀設定檔、組參數、exec 成 llama-server（之後就是它本人，不多一層）。"""
    raw = load_json(cfg_path, None)
    if not raw:
        raise SystemExit(f"讀不到 {cfg_path}")
    reg = registry()
    argv = llama_argv(raw, reg)
    os.execvpe(argv[0], argv, llama_launch_env(raw["exe"], reg, raw.get("gpus"), raw.get("safe_level") or 0))


def llama_unit(slot_id):
    if not SAFE_ID_RX.fullmatch(slot_id or ""):
        raise ValueError("欄位 id 不合法")
    return f"xc-{slot_id}-llama.service"


def ensure_llama_unit(slot_id, cfg_path):
    unit = llama_unit(slot_id)
    if not SYSTEMD:
        SUP.define(unit, cfg_path, engine_file(slot_id, "-llama.log"))
        return unit
    write_user_unit(unit, f"[Unit]\nDescription=xConsole 欄位 {slot_id}：llama.cpp\nAfter=network.target\n\n"
                          f"[Service]\nType=simple\nEnvironment=\"HOME={HOME}\"\n"
                          f"ExecStart={sys.executable} {os.path.abspath(__file__)} --launch-llama {cfg_path}\n"
                          f"Restart={'on-failure' if auto_restart_on() else 'no'}\nRestartSec=10\n"
                          f"StandardOutput=append:{engine_file(slot_id, '-llama.log')}\n"
                          f"StandardError=inherit\n\n[Install]\nWantedBy=default.target\n")
    return unit


def unit_dir():
    # systemd --user 只看「登入帳號」的設定目錄；測試時代理的 HOME 是暫存目錄，所以可以另外指定
    return os.environ.get("XCONSOLE_UNIT_DIR") or os.path.join(HOME, ".config/systemd/user")


def write_user_unit(unit, body):
    path = inside(unit_dir(), unit)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if load_text(path) != body:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(body)
        sh(["systemctl", "--user", "daemon-reload"], timeout=30)


def load_text(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return None


MODEL_PORTS = (8090, 8290)     # 模型服務可以用的埠；Windows 安裝程式的防火牆規則開同一段（8090-8289）


def _free_port(reg, start=None):
    start = start or MODEL_PORTS[0]
    used = set()
    for sl in reg["slots"]:
        p = (slot_config(sl) or {}).get("port") or sl.get("port")
        if p:
            used.add(int(p))
    for p in range(start, MODEL_PORTS[1]):
        if p in used or p == PORT:
            continue
        s = socket.socket()
        try:
            s.bind(("0.0.0.0", p))
            return p
        except OSError:
            continue
        finally:
            s.close()
    return None


def _slug(text):
    return re.sub(r"[^a-z0-9._-]+", "-", text.lower()).strip("-")[:80] or "model"


LOG_LEVEL_RX = re.compile(r"^\s*[\d.]+\s+([DIWE])\s")    # llama.cpp 的記錄格式：「0.00.667.681 W 訊息」


def llama_fail_hint(text):
    """從 llama.cpp 記錄找真正的錯誤原因。有等級標記的只認 E；W 是警告（例
    「common_fit_params: failed to fit params ... abort」只是自動配置放棄、照使用者給的參數繼續，
    實測拿它當原因會讓人以為是記憶體配置失敗）。沒有等級標記的舊版才用關鍵字找。"""
    for ln in reversed((text or "").splitlines()):
        lv = LOG_LEVEL_RX.match(ln)
        if lv:
            if lv.group(1) == "E":
                return ln.strip()
            continue
        low = ln.lower()
        if "error" in low or "failed" in low:
            return ln.strip()
    return ""


def slow_load_reason(slot_id, waited):
    """服務一直在跑、只是等不到它回應：講清楚等了多久、卡在哪一段，不要只說「還沒回應」。"""
    _, pg = slot_progress(slot_id)
    where = {"prepare": "剛啟動", "read": "讀權重", "upload": "把權重搬進 GPU", "alloc": "配置記憶體",
             "warmup": "暖機"}.get(pg.get("stage"), "載入")
    return f"等了 {int(waited // 60)} 分鐘還沒載完，卡在「{where}」"


# ---- 啟動失敗給一鍵修復：照記錄判斷是引擎太舊、引擎一啟動就退出（驅動或執行階段不合），還是NVIDIA卡裝了Vulkan版
ENGINE_OLD_RX = re.compile(r"unknown (?:model )?architecture|wrong number of tensors|check_tensor_dims|unknown argument|"
                           r"error: invalid argument|unknown pre-tokenizer", re.I)
ENGINE_CRASH_RX = re.compile(r"0xc0000135|error while loading shared libraries|cuda driver version is insufficient|"
                             r"no cuda-capable device|ggml_cuda_init: failed|cudaGetDeviceCount|illegal instruction|"
                             r"vk::|vulkan.*(?:error|failed)|hipErrorNoBinaryForGpu|rocBLAS error|0xc000001d", re.I)


def launch_fixes(text, backend, nvidia, cpu_forced=False):
    """啟動失敗時畫面要給哪幾個修復按鈕：update_engine更新推理引擎、cpu_engine改用CPU版引擎、reinstall重新安裝。"""
    text = text or ""
    if ENGINE_OLD_RX.search(text):
        return ["update_engine"]
    out = []
    if nvidia and backend == "Vulkan":
        out.append("reinstall")
    if ENGINE_CRASH_RX.search(text):
        out += [x for x in ("update_engine", "cpu_engine") if not (x == "cpu_engine" and (cpu_forced or backend == CPU_BACKEND))]
    return out


ARCH_UNKNOWN_RX = re.compile(r"unknown (?:model )?architecture:? *'([\w.-]{1,40})'", re.I)
# 依序比對，越前面越具體
LAUNCH_REASONS = (
    ("blocked", re.compile(r"被Windows的|防毒軟體"), None, []),
    ("args", re.compile(r"invalid argument|unknown argument|error while handling argument", re.I),
     "有一個啟動參數這版推理引擎不認得。可以把這顆模型恢復成預設參數，或更新推理引擎", ["reset_params", "update_engine"]),
    ("engine", re.compile(r"wrong number of tensors|check_tensor_dims|unknown pre-tokenizer|missing tensor", re.I),
     "這顆模型比推理引擎新，引擎讀不懂它的內容。更新推理引擎再試；已經是最新的話，這個檔可能還沒有引擎支援", ["update_engine"]),
    ("file", re.compile(r"corrupted or incomplete|not within the file bounds|invalid magic|failed to read tensor|unexpected end of file", re.I),
     "模型檔不完整，多半是下載中斷。請刪掉這顆重新下載", []),
    ("vram", re.compile(r"failed to allocate (?:CUDA|Vulkan|ROCm|Metal|MTL)|ErrorOutOfDeviceMemory|cuda.*out of memory|"
                        r"failed to allocate compute (?:pp )?buffers|failed to create context", re.I),
     "顯示記憶體不夠。關掉占顯示記憶體的程式，或把對話長度調短、同時處理的請求數調小、關掉看圖", []),
    ("ram", re.compile(r"failed to allocate CPU|std::bad_alloc|cannot allocate memory|paging file is too small", re.I),
     "系統記憶體不夠。關掉其他程式，或換小一點的版本", []),
    ("port", re.compile(r"couldn't bind|address already in use|failed to bind", re.I),
     "這個模型要用的連線埠被別的程式占用了。先結束殘留的引擎，再啟動一次", []),
    ("driver", ENGINE_CRASH_RX, "顯示卡驅動跟推理引擎合不起來。先更新顯示卡驅動；急著用可以改用CPU版引擎", ["update_engine", "cpu_engine"]),
)


def launch_reason(text, build=None, customized=False):
    """啟動失敗的記錄 → {"code", "text", "fix"}：用一般人看得懂的話講原因與下一步；認不出來的text是None，不亂猜。"""
    text = text or ""
    m = ARCH_UNKNOWN_RX.search(text)
    if m:
        got = {"code": "arch", "text": f"這台的推理引擎太舊，不認得這顆模型（{m.group(1)}架構）"
               + (f"：現在是b{build}，要更新的版本" if build else "") + "。更新推理引擎就能用", "fix": ["update_engine"]}
    else:
        code, rx, why, fix = next((x for x in LAUNCH_REASONS if x[1].search(text)), ("unknown", None, None, []))
        if code == "blocked":
            why = next(ln.split("] ", 1)[-1].strip() for ln in reversed(text.splitlines()) if rx.search(ln))
        got = {"code": code, "text": why, "fix": list(fix)}
    if customized and "reset_params" not in got["fix"]:
        got["fix"].append("reset_params")
    return got


def reset_params(model_id, every=False):
    """把一顆（或全部）模型的啟動設定恢復成預設：效能選項、自訂引數、兼容模式，下次啟動也不沿用上次的長度與請求數。"""
    _, models, _ = scan_gguf()
    keys = {os.path.abspath(m["path"]) for m in models if every or m["id"] == model_id}
    if not keys and not every:
        return 404, {"error": "存放區裡沒有這顆"}
    count = 0
    with REG_LOCK:
        r = registry()
        stores = [r.setdefault(k, {}) for k in ("llama_perf", "llama_custom_args", "llama_safe_levels")]
        if every:
            keys |= {k for d in stores for k in d}          # 已經不在的模型留下的設定也一起清掉
        for k in keys:
            count += any([d.pop(k, None) is not None for d in stores])
        r["llama_fresh"] = sorted(set(r.get("llama_fresh") or []) | keys)
        save_json(REGISTRY, r)
    for sl in registry()["slots"]:                          # 已經停掉的欄位，設定檔裡也還留著舊的兼容模式等級
        raw = load_json(sl["config"], None) if sl.get("kind") == "llama" and sl.get("config") else None
        if raw and raw.get("safe_level") and os.path.abspath(raw.get("model") or "") in keys:
            save_json(sl["config"], {**raw, "safe_level": 0})
    return 200, {"ok": True, "count": count}


# ---- 載入後比對實際：從llama.cpp的記錄讀出放進顯示卡的層數、上下文、有沒有用上推測解碼
OFFLOAD_RX = re.compile(r"offloaded (\d+)/(\d+) layers to GPU")
NCTX_RX = re.compile(r"llama_context: n_ctx\s*=\s*(\d+)")
FIT_RX = re.compile(r"common_fit_params|fitting params to free memory", re.I)
SPEC_LOG_RX = re.compile(r"\bspeculative\b|draft-mtp|ngram-mod", re.I)


def actual_from_log(text):
    """llama.cpp啟動記錄 → 實際放法。讀不到的欄位回None。"""
    text = text or ""
    off = OFFLOAD_RX.findall(text)
    nctx = NCTX_RX.findall(text)
    return {"gpu_layers": int(off[-1][0]) if off else None, "total_layers": int(off[-1][1]) if off else None,
            "ctx": int(nctx[-1]) if nctx else None, "auto_fit": bool(FIT_RX.search(text)),
            "spec_seen": bool(SPEC_LOG_RX.search(text)), "no_gpu": bool(NO_GPU_RX.search(text))}


VRAM_FULL_PCT = 97


def gpu_missed(actual, has_gpu, planned_ngl, backend):
    """明明有顯示卡、裝的也是顯示卡版引擎，這次啟動卻一層都沒放上去。讀不到層數時不算，除非記錄明講找不到顯示卡。"""
    if not has_gpu or not planned_ngl or backend == CPU_BACKEND:
        return False
    return actual.get("gpu_layers") == 0 or bool(actual.get("no_gpu"))


NO_GPU_RX = re.compile(r"no usable GPU found|no (?:GPU|CUDA|Vulkan)[\w -]* devices? (?:was )?found|ggml_vulkan: No devices found", re.I)


def actual_warnings(actual, has_gpu, vram_pct=None, cpu_forced=False, discrete=True):
    """載入後的實際狀況跟規劃不一樣時要講的話：顯示記憶體快滿、沒用上顯示卡、有幾層放不進顯示卡。"""
    a = actual or {}
    gl, tl, planned = a.get("gpu_layers"), a.get("total_layers"), a.get("planned_ngl")
    out = []
    if discrete and vram_pct is not None and vram_pct >= VRAM_FULL_PCT:
        out.append({"code": "vram_full", "level": "bad",
                    "text": f"顯示記憶體用到{vram_pct:.0f}%，快滿了：NVIDIA卡會把放不下的部分挪到共用的系統記憶體，生成速度可能掉到十分之一。"
                            "關掉其他占顯示記憶體的程式（瀏覽器硬體加速、畫圖、遊戲），或把上下文調小、換小一號的量化再重新載入。"})
    if cpu_forced:
        return out
    if has_gpu and (gl == 0 or a.get("no_gpu")):
        out.append({"code": "no_gpu", "level": "bad",
                    "text": "這次載入沒有用上顯示卡，模型全部在CPU與系統記憶體跑，速度會很慢。"
                            "先更新或重新安裝推理引擎；還是一樣的話，更新顯示卡驅動後重開機。"})
    elif gl is not None and tl and gl < tl:
        n = tl - gl
        if planned is not None and planned < tl:
            out.append({"code": "planned_cpu", "level": "info",
                        "text": f"照規劃有{n}層放在系統記憶體（顯示卡放不下），所以會比全部放進顯示卡慢。"})
        else:
            out.append({"code": "layers_short", "level": "warn",
                        "text": f"有{n}層放不進顯示卡、在系統記憶體跑，速度會明顯變慢。關掉占顯示記憶體的程式、把上下文調小，"
                                "或換小一號的量化，就能全部放進顯示卡。"})
    return out


# ---- 崩潰處理：模型行程意外退出時記下原因，照開關自動重啟；顯示卡計算出錯一級一級退到兼容模式
CRASH_FILE = os.path.join(STATE_DIR, "crashes.json")
CRASH_WINDOW, CRASH_MAX = 600, 3              # 10分鐘內最多自動重啟3次，再當就停下來，不要一直重開
CRASH_EVERY = 3
CRASH_SHOW = 24 * 3600                        # 畫面上留一天
GPU_ERR_RX = re.compile(r"illegal memory access|device lost|devicelost|cuda error|hip error|rocm error|"
                        r"unspecified launch failure|ggml_assert|vk_error|vk::Result", re.I)
_CRASH_LOCK = threading.Lock()
_CRASH_SEEN = {}                              # 服務 → 上一輪看到的行程編號
_INTENT = {}                                  # 服務 → 主控台自己最後一次啟停它的時間
_LOG_MARK = {}                                # 欄位 → 這次啟動前記錄檔多長；記錄檔每次重啟接著寫，崩潰只看這之後的
_SLOT_ID_CHARS = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789_-")


def llama_unit_slot(unit):
    """「xc-<欄位>-llama.service」→ 欄位id，不是就回None。用字串切，不用正規式：服務名稱從外面傳進來，避開回溯。"""
    unit = unit or ""
    head, tail = "xc-", "-llama.service"
    if not (unit.startswith(head) and unit.endswith(tail)) or len(unit) <= len(head) + len(tail):
        return None
    sid = unit[len(head):-len(tail)]
    return sid if set(sid) <= _SLOT_ID_CHARS else None


def _log_size(slot_id):
    try:
        return os.path.getsize(engine_file(slot_id, "-llama.log"))
    except (OSError, ValueError):
        return 0


def note_intent(unit, verb):
    head = verb.split()[0]
    if head in ("stop", "restart", "start", "kill"):
        _INTENT[unit] = time.time()
    sid = llama_unit_slot(unit)
    if sid and head in ("start", "restart"):
        _LOG_MARK[sid] = _log_size(sid)


def auto_restart_on(reg=None):
    return (reg or registry())["machine"].get("auto_restart", True) is not False


def crash_classify(text):
    """意外退出前的記錄 → 是不是顯示卡計算出錯、給人看的原因。"""
    gpu = bool(GPU_ERR_RX.search(text or ""))
    reason = (PAGEFILE_HINT.format(gb=64) if OS == "windows" and PAGEFILE_RX.search(text or "") else None) \
        or llama_fail_hint(text) or last_log_line(text)
    return {"gpu_error": gpu, "reason": LOG_KEYISH_RX.sub(r"\1[已遮罩]", reason)[:400]}


def crash_decide(recent, now, auto, gpu_error, level):
    """這次意外退出怎麼處理。recent：這個欄位之前自動重啟的時間。回(動作, 之後用的兼容等級)。
    動作：safe_restart降一級兼容模式重啟、restart照原設定重啟、given_up停下來、stopped自動重啟關著所以不重啟。"""
    if not auto:
        return "stopped", level                # 沒有自動重啟就不替使用者改設定，橫幅上講原因、由人決定
    nxt = min(SAFE_MAX, level + 1) if gpu_error else level
    if gpu_error:
        return ("given_up", level) if level >= SAFE_MAX else ("safe_restart", nxt)
    if sum(1 for t in recent if now - t < CRASH_WINDOW) >= CRASH_MAX:
        return "given_up", level
    return "restart", level


def crash_events(slot_id=None):
    data = load_json(CRASH_FILE, {}) or {}
    return data if slot_id is None else list(data.get(slot_id) or [])


def crash_record(slot_id, ev):
    with _CRASH_LOCK:
        data = crash_events()
        data[slot_id] = (list(data.get(slot_id) or []) + [ev])[-10:]
        save_json(CRASH_FILE, data)


def crash_clear(slot_id):
    """使用者按了關閉，或模型重新換上成功：畫面上不再掛著這次的崩潰。紀錄留著，自動重啟的次數照算。"""
    with _CRASH_LOCK:
        data = crash_events()
        if data.get(slot_id):
            for ev in data[slot_id]:
                ev["dismissed"] = True
            save_json(CRASH_FILE, data)
    return 200, {"ok": True}


def crash_public(slot_id, now=None):
    """畫面要顯示的最近一次崩潰：一天內、還沒被關掉的。"""
    now = now or time.time()
    evs = [e for e in crash_events(slot_id) if now - e.get("at", 0) < CRASH_SHOW]
    if not evs or evs[-1].get("dismissed"):
        return None
    ev = dict(evs[-1])
    ev["level_text"] = SAFE_LEVELS.get(ev.get("level") or 0, "")
    return ev


def remember_safe_level(model_path, level):
    with REG_LOCK:
        r = registry()
        d = r.setdefault("llama_safe_levels", {})
        key = os.path.abspath(model_path or "")
        if level:
            d[key] = int(level)
        else:
            d.pop(key, None)
        save_json(REGISTRY, r)


def safe_reset(model_id):
    """「恢復一般模式」：這顆模型不再用兼容模式，下次啟動生效。"""
    _, models, _ = scan_gguf()
    m = next((x for x in models if x["id"] == model_id), None)
    if not m:
        return 404, {"error": "存放區裡沒有這顆"}
    remember_safe_level(m["path"], 0)
    path = os.path.abspath(m["path"])
    for sl in registry()["slots"]:             # 跑著的欄位設定檔也要改，否則下次崩潰會從舊等級往上算
        raw = load_json(sl["config"], None) if sl.get("kind") == "llama" and sl.get("config") else None
        if raw and raw.get("safe_level") and os.path.abspath(raw.get("model") or "") == path:
            raw["safe_level"] = 0
            save_json(sl["config"], raw)
    return 200, {"ok": True}


def set_run_prefs(body):
    """執行頁的整台設定：崩潰自動重啟。改了就重寫每個llama.cpp服務檔（systemd的Restart= 跟著變）。"""
    if not isinstance(body.get("auto_restart"), bool):
        return 400, {"error": "auto_restart要是true或false"}
    with REG_LOCK:
        r = registry()
        r["machine"]["auto_restart"] = body["auto_restart"]
        save_json(REGISTRY, r)
    for sl in registry()["slots"]:
        if sl.get("kind") == "llama" and sl.get("config") and SAFE_ID_RX.fullmatch(sl["id"]):
            ensure_llama_unit(sl["id"], sl["config"])
        strata = sl if sl.get("kind") == "strata" else (sl.get("engines") or {}).get("strata") or {}
        if strata_managed_unit(strata.get("unit"), sl["id"]) and strata.get("config"):
            ensure_strata_unit(sl["id"], strata["config"])
        if sl.get("kind") in SIDE_KINDS and sl.get("config"):
            ensure_side_unit(sl["id"], sl["kind"], sl["config"])
    return 200, {"ok": True, "auto_restart": body["auto_restart"]}


def _crash_handle(sl, now, ctl):
    sid, unit = sl["id"], sl["unit"]
    raw = load_json(sl["config"], {}) or {}
    log = engine_file(sid, "-llama.log")
    end = _log_size(sid)
    off = _LOG_MARK.get(sid, 0)
    text = _load_log({"log": log, "log_off": off if off <= end else 0}, limit=256 << 10)   # 變短＝記錄檔被換過
    _LOG_MARK[sid] = end                       # systemd自己重開的那一次，從這裡之後才算
    cls = crash_classify(text)
    level = int(raw.get("safe_level") or 0)
    recent = [e["at"] for e in crash_events(sid) if e.get("action") in ("restart", "safe_restart")]
    action, nxt = crash_decide(recent, now, auto_restart_on(), cls["gpu_error"], level)
    if nxt != level:
        raw["safe_level"] = nxt
        save_json(sl["config"], raw)
        remember_safe_level(raw.get("model"), nxt)
    st = unit_state(unit)
    if action == "safe_restart" or (action == "restart" and st in ("failed", "inactive")):
        ctl(unit, "reset-failed")
        ctl(unit, "restart")
    elif action in ("given_up", "stopped"):
        ctl(unit, "stop")                          # 連systemd排好的自動重啟一起取消
    crash_record(sid, {"at": int(now), "action": action, "level": nxt, "gpu_error": cls["gpu_error"],
                       "reason": cls["reason"], "model": sl.get("model")})


def crash_check(reg, now=None, ctl=None, pid_of=None):
    """看一輪：上一輪還在跑的llama.cpp服務，這一輪不見了或換了一個行程，而且不是主控台自己啟停的，就是意外退出。"""
    now = now or time.time()
    ctl = ctl or (lambda unit, verb: sysctl(unit, verb, timeout=60))
    pid_of = pid_of or _unit_pid
    hit = []
    for sl in reg["slots"]:
        if sl.get("kind") != "llama" or not sl.get("unit") or not sl.get("config"):
            continue
        unit = sl["unit"]
        with _LOAD_LOCK:
            loading = (_LOAD.get(sl["id"]) or {}).get("state") == "loading"
        st = unit_state(unit)
        pid = pid_of(unit) if st == "active" else None
        prev = _CRASH_SEEN.get(unit)
        _CRASH_SEEN[unit] = pid
        if pid and not prev:
            _LOG_MARK.setdefault(sl["id"], _log_size(sl["id"]))   # 代理重開時服務早就在跑：之前的記錄不算這個行程的
        if now - _INTENT.get(unit, 0) < 30:
            if pid and pid != prev:
                _INTENT.pop(unit, None)            # 主控台啟停後的新行程起來了：之後再不見就是崩潰，剛重開就當也要抓到
            continue
        if loading or not prev or pid == prev:
            continue
        _crash_handle(sl, now, ctl)
        hit.append(sl["id"])
        _CRASH_SEEN[unit] = None
    return hit


def crash_watch():
    time.sleep(20)
    while True:
        try:
            crash_check(registry())
        except Exception as ex:  # noqa: BLE001 看守自己不能掛
            print("崩潰看守：", ex, file=sys.stderr)
        time.sleep(CRASH_EVERY)


def _alive(slot):
    return unit_state(slot["unit"]) in ("active", "activating") if slot.get("unit") else False


def flags_no_gpu(raw, reg):
    """自訂引數自己決定了分層或裝置：沒用到顯示卡是使用者選的，不必重開。"""
    return bool({t.split("=", 1)[0] for t in llama_custom_args(raw, reg)} & (LLAMA_AUTO_LAYERS | {"-dev", "--device"}))


def set_llama_model(slot_id, model_id, ctx=None, force=False, gpus=..., allow_disk=False, thinking=None, lan=None, parallel=None,
                    fa=None, kv=None, spec=None, vision=None, mmap=None):
    """把欄位換成存放區裡的某顆 GGUF（llama.cpp）。欄位原本跑 Strata、另一顆 GGUF、或是空欄位都可以。
    allow_disk：一般放法放不下時，允許以檔案映射啟動（用硬碟執行）。BIOS 切兩塊的機器也可以，跑起來之後由看門狗盯系統那塊。
    thinking（auto／on／off）、lan（True／False）：同一次啟動就套用；沒帶就沿用欄位原本的設定。
    fa（on／off）、kv（f16／q8_0／q4_0）、spec（off／mtp／ngram）：效能選項，沒帶就沿用這顆模型上次的設定。
    vision（看圖元件載不載）、mmap（權重用檔案映射）、parallel（同時處理幾個請求）：一樣沒帶就沿用上次的。
    這顆模型記住的兼容模式等級照樣套用（顯示卡計算出錯退到哪一級跑得動）。
    整段同步做完才回；進行中的階段另由 slot_progress() 回報（前端換模型時每秒問一次）。"""
    reg = registry()
    slot = next((x for x in reg["slots"] if x["id"] == slot_id), None)
    if not slot:
        return 404, {"error": f"沒有這個欄位：{slot_id}"}
    if thinking not in (None, "auto", "on", "off"):
        return 400, {"error": "思考模式只能是 auto、on、off"}
    if lan is not None and not isinstance(lan, bool):
        return 400, {"error": "區網存取要是 true 或 false"}
    perr = check_perf(fa, kv, spec) or check_run_opts(parallel, vision, mmap)
    if perr:
        return 400, {"error": perr}
    if not SAFE_ID_RX.fullmatch(slot_id):
        return 400, {"error": "欄位 id 只能用英數、底線與連字號，才能替它建 llama.cpp 服務"}
    if slot.get("kind") not in (None, *GEN_KINDS) or (slot.get("unit") and not slot.get("kind")):
        return 400, {"error": "這個欄位跑的不是語言模型引擎，不能換成 GGUF"}
    _, models, _ = scan_gguf(reg)
    m = next((x for x in models if x["id"] == model_id), None)
    if not m:
        return 400, {"error": "這顆不在存放區掃到的模型清單內"}
    exe = llama_server_exe(reg)
    if not exe:
        return 400, {"error": "這台找不到 llama-server。請先編好 llama.cpp，或在登錄檔 machine.llama_server 指定路徑"}
    old_engine = engine_too_old(exe, m.get("arch"))
    if old_engine:
        return 400, {"error": old_engine, "engine_min": ARCH_MIN_BUILD[m["arch"]], "fix": ["update_engine"]}
    mkey = os.path.abspath(m["path"])
    saved = (reg.get("llama_perf") or {}).get(mkey) or {}
    fa = fa if fa is not None else saved.get("fa")
    kv = kv if kv is not None else saved.get("kv") or "f16"
    asked = spec is not None
    spec = (spec if asked else saved.get("spec")) or None
    spec = None if spec == "off" else spec
    usable = not spec or spec in model_spec_modes(m, engine_spec_modes(exe))
    if not usable and not asked:
        spec, usable = None, True                            # 上次的草稿檔刪掉了、或換過引擎：照一般方式啟動
    if not usable:
        return 400, {"error": "這顆模型或這一版推理引擎不支援這種推測解碼" + ("（MTP要模型本身帶MTP預測層）" if spec == "mtp" else "")}
    vision = saved.get("vision") if vision is None else vision
    mmap = saved.get("mmap") if mmap is None else mmap
    fresh = mkey in (reg.get("llama_fresh") or [])           # 剛重設過：不沿用欄位上次的長度與請求數
    safe_level = int((reg.get("llama_safe_levels") or {}).get(mkey) or 0)
    eff = effective_perf({"fa": fa, "kv": kv, "spec": spec, "vision": vision, "safe_level": safe_level})
    # 准入、分層、KV大小都照實際的KV精度算；沒有要載的看圖元件與草稿檔不算，嵌入模型兩樣都不載
    mk = {**kv_scaled(m, eff["kv"], eff["fa"]), "mmproj_gib": 0.0 if m.get("embedding") else extra_gib(m, eff)}

    hw0 = hardware()
    cards = pools(reg, hw0)["gpus"]
    # gpus 沒帶＝維持原本的綁定；帶 None 或空清單＝自動（全部卡）；帶清單＝只用這幾張
    gpu_ids, err = pick_gpus(slot.get("gpu_ids") if gpus is ... else gpus, cards)
    if err:
        return 400, {"error": err}
    if gpu_ids and not (has_nvidia() or OS == "linux"):
        return 400, {"error": "這台的顯示卡（Windows 的 AMD／Intel，或 Apple）不能指定用哪幾張，請改回自動"}
    if gpu_ids and not has_nvidia():
        try:
            visible_env(gpu_ids)
        except ValueError as ex:
            return 400, {"error": f"{ex}，不能綁卡；請改回自動"}

    old = json.loads(json.dumps(slot))                       # 整個欄位的原樣，還原時直接寫回
    old_unit = slot.get("unit")
    old_enabled = unit_enabled(old_unit) if old_unit else False
    old_alive = _alive(slot)
    old_cfg = slot_config(slot) or {}
    port = old_cfg.get("port") or slot.get("port") or _free_port(reg)
    if not port:
        return 500, {"error": "找不到可用的埠"}

    # 金鑰、輸出上限、自己取的名稱、並行數：跟著欄位走，換引擎也不變
    carry_key, carry_max = "", None
    if slot.get("kind") == "strata" and slot.get("config"):
        sraw = load_json(slot["config"], {}) or {}
        carry_key, carry_max = _first_key(sraw.get("api_key")), sraw.get("max_tokens")
    elif slot.get("kind") in FILE_KINDS and slot.get("config"):
        lraw = load_json(slot["config"], {}) or {}
        carry_key, carry_max = llama_key(lraw), lraw.get("max_tokens")
    embedding = bool(m.get("embedding"))
    if embedding != bool(old_cfg.get("embedding")):
        old_cfg, carry_max = {}, None                # 聊天模型的長度與並行數對嵌入模型沒有意義，反過來也是
    want_ctx = int(ctx or (None if fresh else old_cfg.get("max_context")) or (EMBED_CTX if embedding else 32768))
    if m.get("ctx_train"):
        want_ctx = min(want_ctx, int(m["ctx_train"]))
    want_ctx = max(2048, want_ctx)
    par = int(parallel or saved.get("parallel") or (None if fresh else old_cfg.get("parallel")) or (EMBED_PARALLEL if embedding else 1))
    # 思考模式與區網存取：這次有帶就用帶的，沒帶就沿用欄位原本的（換引擎也一樣）；全新的欄位預設 auto、區網開
    prev_raw = (load_json(slot["config"], {}) or {}) if slot.get("config") and slot.get("kind") in GEN_KINDS else {}
    if thinking is None:
        thinking = (prev_raw.get("reasoning") if slot.get("kind") in FILE_KINDS else None) or ("off" if DESKTOP_AGENT else "auto")
    # 桌面版：只有使用者自己打開過區網存取（lan_chosen）才沿用；舊版留下的 0.0.0.0 不算，預設只給這台自己用
    lan_chosen = lan is not None or bool(prev_raw.get("lan_chosen"))
    if lan is not None:
        host = "0.0.0.0" if lan else "127.0.0.1"
    elif DESKTOP_AGENT and not prev_raw.get("lan_chosen"):
        host = "127.0.0.1"
    else:
        host = prev_raw.get("host") or ("127.0.0.1" if DESKTOP_AGENT else "0.0.0.0")
    auto_key = lan_key(host, carry_key, (prev_raw.get("host") or "0.0.0.0") if prev_raw else None)
    carry_key = auto_key or carry_key
    alias = slot.get("api_model_name") or _slug(f"{m['name']}-{m['quant']}" if m.get("quant") else m["name"])
    os.makedirs(ENGINE_DIR, mode=0o700, exist_ok=True)
    cfg_path = engine_file(slot_id, "-llama.json")
    prev_llama_raw = load_json(cfg_path, None)
    prev_key = load_text(engine_file(slot_id, ".key"))
    keyfile = write_llama_key(slot_id, carry_key)
    # 獨立顯卡放不下的 MoE：自動把前幾層的專家搬到系統記憶體（使用者不必自己調 --n-cpu-moe）
    # 舊模型釋出的顯存只算新綁定也會用到的那幾張卡：從卡 0 換到卡 1，卡 0 空出來的對卡 1 沒有幫助
    back = 0.0
    if old_unit and old_alive and cards:
        split = card_split(_usage_reclaim(old)[0], old.get("gpu_ids"), cards)
        back = sum(v for cid, v in split.items() if not gpu_ids or cid in [str(g) for g in gpu_ids])
    lay = llama_layout(mk, reg["machine"], cards, gpu_ids, want_ctx, par, back)
    multi = len([c for c in cards if not gpu_ids or str(c["id"]) in [str(g) for g in gpu_ids]]) > 1
    base_raw = {"engine": "llama", "exe": exe, "model": m["path"], "mmproj": None if embedding else m.get("mmproj"),
                **({"embedding": True} if embedding else {}),
                "host": host, "port": int(port), "ctx": want_ctx, "parallel": par,
                "alias": alias, "max_tokens": carry_max if carry_max and carry_max < want_ctx else None,
                "api_key_file": keyfile, "gpus": gpu_ids, **({"reasoning": thinking} if thinking != "auto" else {}),
                **({"lan_chosen": True} if lan_chosen else {}),
                "fa": fa, "kv": kv, "spec": spec, "safe_level": safe_level, "mtp_file": m.get("mtp_file"),
                **({"vision": False} if vision is False else {}), **({"mmap": True} if mmap else {})}

    def raw_for(ly):
        # 多卡又要搬專家：交給 llama.cpp 的 --fit（#27）
        r = {**base_raw, "ngl": ly["ngl"], "cpu_moe": ly["cpu_moe"] or None, "fit": bool(ly["cpu_moe"]) and multi}
        if ly["mode"] == "disk":
            r.update(mmap=True, disk=True, kv_ram_frac=ly["kv_ram_frac"])
        return r
    raw = raw_for(lay)
    save_json(cfg_path, raw)
    os.chmod(cfg_path, 0o600)
    unit = ensure_llama_unit(slot_id, cfg_path)
    cpu_moe = lay["cpu_moe"]
    est = {"vram": lay["est_vram"], "ram": lay["est_ram"], "kv": lay["kv"], "moved_gib": lay["moved_gib"]}
    _load_begin(slot_id, m["path"], engine_file(slot_id, "-llama.log"), unit, int(port))

    engines = dict(slot.get("engines") or {})
    if slot.get("kind") == "strata":
        engines["strata"] = {"unit": old_unit, "config": slot.get("config")}

    def put(fields):
        r = registry()
        for sl in r["slots"]:
            if sl["id"] == slot_id:
                sl.clear()
                sl.update(fields)
        save_json(REGISTRY, r)

    fields = {k: v for k, v in old.items() if k != "gpu_ids" and not (k == "log" and slot.get("kind") in SIDE_KINDS)}
    if gpu_ids:
        fields["gpu_ids"] = gpu_ids
    put({**fields, "kind": "llama", "unit": unit, "config": cfg_path, "engines": engines,
         "port": int(port), "est_vram_gib": est["vram"], "est_ram_gib": est["ram"],
         # 跟模型有關的能力（看圖）每次依新模型重算，不沿用上一顆的
         "caps": model_caps(old, {**m, "vision": m["vision"] and eff["mmproj"]}),
         "model": m["name"], "quant": m.get("quant"), "cpu_moe": cpu_moe or None})

    def undo(msg, code=500, extra=None, restart_old=True):
        """restart_old=False：還沒動到在跑的服務就失敗（例：准入擋下），只還原設定，不重啟原服務。
        以前一律重啟，關鍵服務會因為一次被擋下的換模型白白中斷好幾分鐘。"""
        if old_unit != unit:
            sysctl(unit, "stop")
            sysctl(unit, "disable", timeout=30)
        else:
            # 同一個服務：試的時候強制 enable 並重啟過，要照原本的狀態還原，不能一律留著開
            if not old_enabled:
                sysctl(unit, "disable", timeout=30)
            if not old_alive:
                sysctl(unit, "stop")
        if prev_llama_raw is not None:
            save_json(cfg_path, prev_llama_raw)
        write_llama_key(slot_id, (prev_key or "").strip())
        put(old)
        back_ok = True
        if old_unit:
            if old_enabled:
                sysctl(old_unit, "enable", timeout=30)
            if old_alive and restart_old:
                sysctl(old_unit, "reset-failed", timeout=20)
                sysctl(old_unit, "restart")
                back_ok, _ = wait_healthy(old, seconds=600)
        _load_end(slot_id, False, msg)
        return code, {"error": msg + ("，已換回原本的設定" if old_unit else "，欄位維持空的")
                      + ("" if back_ok else "，但原本的服務還沒起來，請查記錄"),
                      "reverted": True, "restored_ok": back_ok, **(extra or {})}

    # 同一個服務（GGUF 換 GGUF）：admit 看得到這個服務開著，會自己把它占的量算回，這裡不能再加一次。
    # 跨引擎：舊服務是另一個 unit，admit 看不到，要另外算回
    ov, orr = _usage_reclaim(old) if old_unit and old_unit != unit and old_alive else (0.0, 0.0)
    # 逐張卡試算時，舊模型釋放的量要還給它「原本」用的卡，不是新綁的卡
    old_v = _usage_reclaim(old)[0] if old_unit and old_alive else 0.0
    verdict = admit(slot_id, extra_free=(ov, orr), reclaim_cards=card_split(old_v, old.get("gpu_ids"), cards))
    if not verdict["allow"] and not force and allow_disk:
        # 一般放法放不下、管理者勾了「用硬碟執行」：改用檔案映射的放法再試算一次（底線照樣守住）
        dl = disk_layout(mk, reg["machine"], cards, gpu_ids, want_ctx, par, back,
                         ram_pool()["free_gib"] + (orr if old_unit != unit else _usage_reclaim(old)[1] if old_alive else 0))
        if dl:
            lay = dl
            raw = raw_for(lay)
            save_json(cfg_path, raw)
            os.chmod(cfg_path, 0o600)
            est = {"vram": lay["est_vram"], "ram": lay["est_ram"], "kv": lay["kv"], "moved_gib": 0.0}
            cpu_moe = lay["cpu_moe"]                    # MoE 依張量分層時，專家層留在映射記憶體的層數
            put({**fields, "kind": "llama", "unit": unit, "config": cfg_path, "engines": engines,
                 "port": int(port), "est_vram_gib": est["vram"], "est_ram_gib": est["ram"],
                 "caps": model_caps(old, {**m, "vision": m["vision"] and eff["mmproj"]}),
                 "model": m["name"], "quant": m.get("quant"), "cpu_moe": cpu_moe or None})
            verdict = admit(slot_id, extra_free=(ov, orr), reclaim_cards=card_split(old_v, old.get("gpu_ids"), cards))
    auto_ctx = None
    if not verdict["allow"] and not force and ctx is None:
        # 使用者沒指定上下文：先把上下文縮短再試（一般對話 8K 夠用），不要直接說放不下
        for c in (16384, 8192):
            if c >= want_ctx:
                continue
            base_raw["ctx"] = c
            if base_raw.get("max_tokens") and base_raw["max_tokens"] >= c:
                base_raw["max_tokens"] = None
            ly = llama_layout(mk, reg["machine"], cards, gpu_ids, c, par, back)
            raw = raw_for(ly)
            save_json(cfg_path, raw)
            os.chmod(cfg_path, 0o600)
            put({**fields, "kind": "llama", "unit": unit, "config": cfg_path, "engines": engines,
                 "port": int(port), "est_vram_gib": ly["est_vram"], "est_ram_gib": ly["est_ram"],
                 "caps": model_caps(old, {**m, "vision": m["vision"] and eff["mmproj"]}),
                 "model": m["name"], "quant": m.get("quant"), "cpu_moe": ly["cpu_moe"] or None})
            v2 = admit(slot_id, extra_free=(ov, orr), reclaim_cards=card_split(old_v, old.get("gpu_ids"), cards))
            if v2["allow"]:
                verdict, lay, want_ctx, auto_ctx = v2, ly, c, c
                est = {"vram": ly["est_vram"], "ram": ly["est_ram"], "kv": ly["kv"], "moved_gib": ly["moved_gib"]}
                cpu_moe = ly["cpu_moe"]
                break
    if not verdict["allow"] and not force:
        return undo("記憶體不夠" + ("（用硬碟執行也放不下：KV、計算緩衝與放 GPU 的層仍要占記憶體）"
                                   if lay["mode"] == "disk" else ""), 409, {"admit": verdict}, restart_old=False)

    used_before = gpu_used_gib()
    if old_unit and old_unit != unit:
        sysctl(old_unit, "stop")
        if old_enabled:
            sysctl(old_unit, "disable", timeout=30)      # 開機自啟一起換，不然重開機兩個引擎搶同一個埠
    elif old_alive:
        sysctl(unit, "stop")
    if old_alive:
        wait_vram_released(used_before, old_v)
    sysctl(unit, "reset-failed", timeout=20)
    sysctl(unit, "enable", timeout=30)
    _load_mark(slot_id)                                  # 記錄檔從這裡之後才是這一次的載入
    sysctl(unit, "restart")
    new_slot = next(x for x in registry()["slots"] if x["id"] == slot_id)
    t0 = time.time()
    secs = load_timeout(lay, reg["machine"])
    if lay["mode"] == "disk":
        _load_set(slot_id, upload_gib=lay["est_vram"], upload_bps=upload_bps(reg["machine"]), timeout=secs)
    def boot():
        ok, why = wait_healthy(new_slot, seconds=secs)   # 幾十GB的權重從NVMe讀要幾分鐘；用硬碟執行另外算搬進GPU的時間
        if ok:
            record_load(m["path"], time.time() - t0)
            st, data, _ = _http_json(f"http://127.0.0.1:{int(port)}/v1/models", key=carry_key, timeout=10)
            ids = [x.get("id") for x in (data or {}).get("data") or []]
            if st != 200 or alias not in ids:
                ok, why = False, f"/v1/models回{st}，模型清單{ids}"
        return ok, why

    ok, why = boot()
    notes = []
    if not ok and raw.get("spec") and effective_perf(raw)["spec"]:
        # 推測解碼是加速選項：這顆在這版引擎上起不來，關掉再試一次，不要讓整個模型起不來
        raw = {**raw, "spec": None}
        save_json(cfg_path, raw)
        spec = None
        _load_mark(slot_id)
        sysctl(unit, "reset-failed", timeout=20)
        sysctl(unit, "restart")
        t0 = time.time()
        ok, why = boot()
        if ok:
            notes.append("這顆開推測解碼起不來，已自動關掉推測解碼")
    backend, cpu_forced = llama_backend(exe), cpu_only_machine(reg["machine"])
    if ok and not cpu_forced and not flags_no_gpu(raw, reg):
        with _LOAD_LOCK:
            rec = dict(_LOAD.get(slot_id) or {})
        if gpu_missed(actual_from_log(_load_log(rec)), bool(cards), lay["ngl"], backend):
            # 剛開機或剛從睡眠醒來時，驅動偶爾慢半拍：重開一次多半就認得到
            _load_mark(slot_id)
            sysctl(unit, "restart")
            t0 = time.time()
            ok, why = boot()
            notes.append("第一次啟動沒有認到顯示卡，已自動重開一次")
    if not ok:
        with _LOAD_LOCK:
            rec = dict(_LOAD.get(slot_id) or {})
        tail = _load_log(rec)
        hint = llama_fail_hint(tail)
        if why.startswith("服務在跑但"):
            why = slow_load_reason(slot_id, time.time() - t0)
        rc, vout, verr = exe_version(exe)
        build = llama_build_no(exe, vout + verr) if rc == 0 else None
        got = launch_reason(tail, build, customized=bool(llama_custom_args(raw, reg) or safe_level or perf_customized(raw)))
        fix = launch_fixes(tail, backend, has_nvidia(), cpu_forced)
        fix += [x for x in got["fix"] if x not in fix and not (x == "cpu_engine" and (cpu_forced or backend == CPU_BACKEND))]
        left = leftover_engines() if got["code"] in ("port", "vram") else []
        return undo(f"{m['name']}載不起來" + (f"：{got['text']}" if got["text"] else f"（{why}{'；' + hint[-200:] if hint else ''}）"),
                    extra={"reason": got["code"], **({"fix": fix} if fix else {}), **({"leftover": left} if left else {}),
                           **({"detail": hint[-300:]} if hint and got["text"] else {}),
                           **({"engine_min": build + 1} if build and got["code"] in ("arch", "engine") else {})})

    with _LOAD_LOCK:
        rec = dict(_LOAD.get(slot_id) or {})
    actual = {**actual_from_log(_load_log(rec)), "planned_ngl": lay["ngl"], "layers": m.get("layers"),
              "safe_level": safe_level, "spec": effective_perf(raw)["spec"], "at": int(time.time())}
    with REG_LOCK:
        r = registry()
        for sl in r["slots"]:
            if sl["id"] == slot_id:
                sl.pop("api_last_test", None)
                sl["actual"] = actual
        r["measure"].pop(slot_id, None)
        r.setdefault("llama_perf", {})[mkey] = {"fa": fa, "kv": kv, "spec": spec, "vision": vision, "mmap": mmap, "parallel": par}
        r["llama_fresh"] = [k for k in r.get("llama_fresh") or [] if k != mkey]
        save_json(REGISTRY, r)
    _load_end(slot_id, True)
    crash_clear(slot_id)
    watchdog_clear(slot_id)                 # 真的換上去了才清看門狗留下的原因；失敗的話原因要留著
    return 200, {"ok": True, "engine": "llama", "model": m["name"], "quant": m.get("quant"),
                 "api_model_name": alias, "port": int(port), "ctx": want_ctx,
                 "switched_engine": old.get("kind") not in (None, "llama"),
                 "kv_gib": est["kv"], "est_vram_gib": est["vram"], "gpus": gpu_ids,
                 "cpu_moe": cpu_moe, "moved_gib": est["moved_gib"],
                 "disk_mode": lay["mode"] == "disk", "ngl": lay["ngl"], "split": lay["split"],
                 "thinking": thinking, "lan": host != "127.0.0.1", "ctx_auto": auto_ctx,
                 "fa": fa, "kv": kv, "spec": spec, "safe_level": safe_level, "actual": actual,
                 "vision": bool(raw.get("mmproj")) and eff["mmproj"], "mmap": bool(raw.get("mmap")), "parallel": par,
                 **({"api_key": auto_key} if auto_key else {}),       # 只在這一次回傳，之後任何 API 都不再回
                 "warnings": (verdict.get("warnings") or []) + notes}


def gpu_used_gib():
    """各卡顯存用量加總（GiB），直接問驅動不走快取；讀不到回 None。"""
    gpus = probe_gpus()
    if not gpus or any(g.get("vram_used") is None for g in gpus):
        return None
    return sum(g["vram_used"] for g in gpus) / GIB


def wait_vram_released(before_gib, expect_gib, seconds=60):
    """停掉舊模型後，等驅動真的把顯存收回再啟動新的。llama.cpp 照「啟動當下每張卡剩多少」分層，
    還沒收回的那張分得少、另一張被塞爆（實測：48 GB 的卡被分到 58 GB 而 OOM，平台自動換回原模型）。
    讀不到用量、或預期釋出不到 1 GiB 就不等；等不到也不擋，交給後面的健康檢查與還原。"""
    if before_gib is None or not expect_gib or expect_gib < 1:
        return True
    t0 = time.time()
    while time.time() - t0 < seconds:
        now = gpu_used_gib()
        if now is None or now <= before_gib - expect_gib * 0.9:
            return True
        time.sleep(1)
    return False


def _usage_reclaim(old_slot, hw=None):
    """切換引擎時，舊引擎占的量要算成「會被釋放」。用舊欄位的原樣去量。"""
    reg = registry()
    hw = hw if hw is not None else hardware()
    # 量「換之前」的樣子：換模型時登錄檔裡這個欄位已經先寫成新模型的預估，沒綁卡時顯存是照各欄位的預估比例分攤，
    # 分母若用新的、分子用舊的，舊模型會釋出的量就被少算（128B 換 118B 時 93.1 GiB 只算成 80.6，誤擋下來）
    probe = dict(old_slot)
    reg["slots"] = [probe if sl.get("id") == probe.get("id") else sl for sl in reg["slots"]]
    for sl in reg["slots"]:
        sl["_busy_cache"] = _alive(sl)
    st = slot_state(probe, reg, hw)
    return (float(st["vram_gib"] or 0), float(st["ram_gib"] or 0)) if st["busy"] else (0.0, 0.0)


def back_to_strata(slot_id, pack, native, force=False, ctx=None, lan=None, vision=None):
    """欄位現在跑 llama.cpp 或 Basalt，要換回 Strata 家族的某顆：先切回 Strata 的服務，再走原本的 Strata 換模型流程；
    任何一步失敗就整組換回原本的引擎。"""
    reg = registry()
    slot = next((x for x in reg["slots"] if x["id"] == slot_id), None)
    eng = (slot or {}).get("engines", {}).get("strata")
    if not slot or slot.get("kind") not in FILE_KINDS or not eng:
        return 400, {"error": "這個欄位沒有記錄原本的 Strata 服務，無法切回"}
    old = json.loads(json.dumps(slot))
    lunit = slot["unit"]
    lraw = load_json(slot["config"], {}) or {}
    key, mt = llama_key(lraw), lraw.get("max_tokens")
    l_enabled = unit_enabled(lunit)
    lv, lr = _usage_reclaim(old) if _alive(old) else (0.0, 0.0)

    def put(fields):
        r = registry()
        for sl in r["slots"]:
            if sl["id"] == slot_id:
                sl.clear()
                sl.update(fields)
        save_json(REGISTRY, r)

    put({**old, "kind": "strata", "unit": eng["unit"], "config": eng["config"],
         "caps": sorted(set(old.get("caps") or []) - {"看圖"})})      # Strata 這一家目前只有文字
    # Strata 設定檔要帶上欄位目前的金鑰與輸出上限（set_model 會沿用設定檔裡的這兩項）
    sraw = load_json(eng["config"], {}) or {}
    sold = dict(sraw)
    if key:
        sraw["api_key"] = key
    else:
        sraw.pop("api_key", None)
    if mt:
        sraw["max_tokens"] = mt
    else:
        sraw.pop("max_tokens", None)          # 使用者在 llama.cpp 那邊清掉了上限，不要讓 Strata 的舊值復活
    save_json(eng["config"], sraw)
    os.chmod(eng["config"], 0o600)
    sysctl(lunit, "stop")
    if l_enabled:
        sysctl(lunit, "disable", timeout=30)
    sysctl(eng["unit"], "enable", timeout=30)
    code, out = set_model(slot_id, pack, native, force=force, extra_free=(lv, lr), ctx=ctx, lan=lan, vision=vision)
    if code == 200:
        return code, {**out, "engine": "strata", "switched_engine": True}
    sysctl(eng["unit"], "stop")
    sysctl(eng["unit"], "disable", timeout=30)
    save_json(eng["config"], sold)
    put(old)
    if l_enabled:
        sysctl(lunit, "enable", timeout=30)
    sysctl(lunit, "reset-failed", timeout=20)
    sysctl(lunit, "restart")
    back_ok, _ = wait_healthy(old, seconds=900)
    out = dict(out)
    out["error"] = (out.get("error") or "切回 Strata 失敗") + "；已換回原本的模型" + ("" if back_ok else "，但它還沒起來，請查記錄")
    out["reverted"] = True
    out["restored_ok"] = back_ok
    return code, out


def library():
    """這台的模型庫：Strata 家族＋GGUF 存放區、磁碟剩多少、哪些正在被欄位使用、下載中的工作。"""
    reg = registry()
    # 先讀下載狀態再掃存放區：反過來的話，下載剛好在兩步之間完成，會回「已完成」但清單裡還沒有它
    jobs = downloads_list()
    root, ggufs, problems = scan_gguf(reg)
    exe = llama_server_exe(reg)
    spec_modes = engine_spec_modes(exe)
    in_use, strata_cfg = {}, {}
    for sl in reg["slots"]:
        c = slot_config(sl) or {}
        if sl.get("kind") == "strata" and c.get("_native"):
            strata_cfg[os.path.abspath(c["_native"])] = load_json(sl["config"], {})
        if c.get("_native"):
            in_use[os.path.abspath(c["_native"])] = sl["id"]
        for e in (sl.get("engines") or {}).values():
            ec = strata_config(e.get("config")) if e.get("config") else None
            if ec and ec.get("_native"):
                in_use.setdefault(os.path.abspath(ec["_native"]), sl["id"] + "（停用中的 Strata）")
    loads = reg.get("load_sec") or {}
    speeds = reg.get("speed") or {}
    mag = pools(reg, hardware()) if gate_installed("magnitude", reg) else None
    for m in ggufs:
        m["in_use"] = in_use.get(os.path.abspath(m["path"]))
        m["load_sec"] = loads.get(os.path.abspath(m["path"]))
        sp = speeds.get(os.path.abspath(m["path"])) or {}
        m["measured_tok_s"], m["speed_by_spec"] = sp.get("tok_s"), sp.get("by_spec") or {}
        # 這顆的自訂啟動引數裡，用硬碟執行時不會套用的（執行頁要講清楚）
        custom = llama_custom_args({"model": m["path"]}, reg)
        m["custom_args"] = bool(custom)
        m["disk_unsafe_args"] = sorted({t.split("=", 1)[0] for t in custom} & DISK_UNSAFE_ARGS)
        key = os.path.abspath(m["path"])
        m["perf"] = (reg.get("llama_perf") or {}).get(key) or {"fa": None, "kv": "f16", "spec": None}
        m["safe_level"] = int((reg.get("llama_safe_levels") or {}).get(key) or 0)
        m["spec_modes"] = model_spec_modes(m, spec_modes)
        m["imported"], m["just_imported"] = import_marks(m, reg)
        m["magnitude"] = magnitude_model_check(m)
        if mag and m["magnitude"]["ok"]:
            k = measure_key(m["path"], "magnitude")
            m["magnitude"].update(plans=gate_plans("magnitude", m, reg, mag), load_sec=loads.get(k), measured_tok_s=(speeds.get(k) or {}).get("tok_s"))
    strata = []
    sslot = next((s for s in reg["slots"] if s.get("kind") == "strata" or (s.get("engines") or {}).get("strata")), None)
    if sslot:
        probe = dict(sslot)
        if probe.get("kind") != "strata":
            probe.update(kind="strata", **probe["engines"]["strata"])
        cat = catalog_for(probe, reg)
        for m in cat.get("models", []):
            cfg = strata_cfg.get(os.path.abspath(m["native"])) or load_json(m.get("config_file") or "", {}) or {}
            strata.append({"can_see": strata_vision(cfg) or STRATA_NO_VISION in cfg, "vision": strata_vision(cfg), "engine": "strata", "id": m["id"], "name": pretty_model(m["native"])[0],
                           "quant": pretty_model(m["native"])[1], "folder": m["name"], "size_gib": m["size_gib"],
                           "ready": m["ready"], "in_use": in_use.get(os.path.abspath(m["native"])), "own": bool(m.get("own")),
                           "free": bool(STRATA_FREE_RX.search(m["native"])), "vendor": m["vendor"], "cn_origin": m["cn_origin"], "arch": m["arch"]})
    basalt = basalt_library(reg, loads)
    os.makedirs(root, exist_ok=True)
    free_gib, total_gib = disk_free(root)
    return {"root": root, "free_gib": free_gib, "hdd": store_hdd(root),
            "total_gib": total_gib,
            "gguf": ggufs, "strata": strata, "basalt": basalt, "mlx": mlx_library(reg, loads, in_use), "problems": problems,
            "model_dirs": [{"path": d, "exists": os.path.isdir(d),
                            "count": sum(1 for m in ggufs if m.get("external") == d)} for d in model_dirs(reg)],
            "dir_suggestions": model_dir_suggestions(reg),
            "llama_server": exe, "downloads": jobs, "engine_spec": spec_modes,
            "safe_levels": SAFE_LEVELS, "auto_restart": auto_restart_on(reg)}


# ---- 下載（Hugging Face）

_DL = {}
_DL_LOCK = threading.Lock()


def _dl_save():
    with _DL_LOCK:
        rows = [{k: v for k, v in j.items() if not k.startswith("_")} for j in _DL.values()]
    save_json(DOWNLOADS_FILE, rows[-50:])


def downloads_list():
    if not _DL:
        for j in load_json(DOWNLOADS_FILE, []) or []:
            if j.get("state") in ("running", "queued"):
                j["state"] = "interrupted"                 # 代理重啟過；.part 還在，重新下載會接續
            _DL[j["id"]] = j
    with _DL_LOCK:
        rows = sorted(({k: v for k, v in j.items() if not k.startswith("_")} for j in _DL.values()),
                      key=lambda j: -j["created"])[:20]
    for j in rows:
        gone = _dl_gone(j) if j.get("state") == "done" else None
        if gone:
            j["gone"] = gone                        # 下載完成後檔案被刪了（全部或一部分）：不能還寫「完成」
    return rows


def _dl_gone(j):
    """完成的下載，檔案還在不在："all" 全都不在、"some" 少了幾個（分片或畫圖模型的元件不齊、不能用）、None 都在。
    新紀錄存了 dest；舊紀錄沒存，存放區可能改過，所以目前的存放區與其他模型資料夾都找一遍，任何一處齊全就不標。"""
    try:
        if j.get("dest"):
            dests = [j["dest"]]
        elif j.get("folder") == "sd":
            dests = [sd_root(registry())]
        else:
            dests = [inside(r, j["folder"]) for r in [gguf_root()] + [expand(d) for d in model_dirs()]]
        files = j.get("files") or []
        if not files:
            return None
        missing = min(sum(not os.path.exists(os.path.join(d, f[2], f[3]) if isinstance(f, list) else os.path.join(d, os.path.basename(f)))
                          for f in files) for d in dests)
    except (KeyError, ValueError, IndexError, TypeError):
        return None
    return None if not missing else "all" if missing == len(files) else "some"


def _hf_file_url(repo, path, rev=None):
    """Hugging Face 檔案網址。repo 已比對過格式、path 取自它自己的檔案清單；這裡再逐段編碼，
    任何字元都只能留在路徑裡，不能改到主機或查詢字串。"""
    if not HF_REPO_RX.fullmatch(repo) or ".." in path.split("/"):
        raise ValueError("Hugging Face 名稱或檔名不合法")
    q = urllib.parse.quote
    if rev:                                    # 指定版本的只有官方與這台自己的鏡像有，群組的內部鏡像只放最新版
        return f"{hf_base(group=False)}/{q(repo, safe='/')}/resolve/{q(rev, safe='')}/{q(path, safe='/')}"
    return f"{hf_base()}/{q(repo, safe='/')}/resolve/main/{q(path, safe='/')}"


class _HFRedirect(urllib.request.HTTPRedirectHandler):
    """Hugging Face 下載會轉到它自己的 CDN；轉到 Hugging Face 以外的網域時，權杖不跟著送過去。"""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        host = (urllib.parse.urlparse(newurl).hostname or "").lower()
        if new is not None and not (host == "huggingface.co" or host.endswith((".huggingface.co", ".hf.co")) or host == "hf.co"):
            new.remove_header("Authorization")
        return new


_HF_OPENER = urllib.request.build_opener(_HFRedirect)


HF_HOSTS = ("huggingface.co", "hf.co")


def _is_hf_host(url):
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return host in HF_HOSTS or host.endswith((".huggingface.co", ".hf.co"))


def hf_base(group=True):
    """Hugging Face 的位址：群組開了主控台的內部鏡像而且連得上就走它；這台的設定填了鏡像就走那個；都沒有走官方
    （測試時 XCONSOLE_HF_BASE 指到本機假站）。"""
    mb = mirror_base() if group else ""
    if mb:
        return mb
    try:
        mirror = registry()["machine"].get("hf_mirror")
    except Exception:  # noqa: BLE001
        mirror = None
    return mirror or HF_BASE


def _hf_get(url, token="", rng=None, timeout=30):
    mb = GROUP_MIRROR.get("base")
    if mb and url.startswith(mb + "/"):
        return _mirror_get(url, rng, timeout)
    h = {"User-Agent": "xconsole-agent"}
    # 令牌只送給 Hugging Face 自己（與測試用的假站）：走鏡像時不送，鏡像是第三方，送過去等於交出去
    if token and (_is_hf_host(url) or url.startswith(HF_BASE + "/")):
        h["Authorization"] = f"Bearer {token}"
    if rng:
        h["Range"] = f"bytes={rng}-"
    return _HF_OPENER.open(urllib.request.Request(url, headers=h), timeout=timeout)


def _sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(8 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _hf_shas(repo, token="", rev=None):
    """Hugging Face 公布的每個大檔 SHA-256（LFS 的 oid）。拿不到（鏡像沒有這支 API）就回空的，下載照常但不核對。"""
    try:
        with _hf_get(f"{hf_base(group=not rev)}/api/models/{urllib.parse.quote(repo, safe='/')}/tree/{urllib.parse.quote(rev or 'main', safe='')}?recursive=true",
                     token) as resp:
            items = json.loads(resp.read(8 * 1024 * 1024) or b"[]")
    except Exception:  # noqa: BLE001
        return {}
    return {x["path"]: x["lfs"]["oid"] for x in items if isinstance(x, dict) and isinstance(x.get("lfs"), dict)
            and re.fullmatch(r"[0-9a-f]{64}", str(x["lfs"].get("oid") or ""))}


def hf_files(repo, token=""):
    """列出 Hugging Face 上這個 repo 的 GGUF，依量化分組，並估每組放不放得下。"""
    if not HF_REPO_RX.fullmatch(repo or ""):
        return 400, {"error": "名稱格式是「作者/模型」，例：unsloth/gemma-4-E4B-it-GGUF"}
    try:
        with _hf_get(f"{hf_base()}/api/models/{urllib.parse.quote(repo, safe='/')}/tree/main?recursive=true", token) as resp:
            tree = json.load(resp)
    except urllib.error.HTTPError as exc:
        msg = {401: "要登入才看得到（請貼 Hugging Face 權杖）", 403: "要先到 Hugging Face 頁面同意授權條款",
               404: "找不到這個 repo"}.get(exc.code, f"Hugging Face 回 {exc.code}")
        return 400, {"error": msg}
    except Exception as exc:  # noqa: BLE001
        return 502, {"error": f"連不到 Hugging Face：{str(exc)[:120]}"}
    files = [{"path": x["path"], "size": (x.get("lfs") or {}).get("size") or x.get("size") or 0}
             for x in tree if x.get("type") == "file" and x["path"].endswith(".gguf")]
    groups, mmproj = {}, []
    for f in files:
        base = os.path.basename(f["path"])
        if is_mmproj(base):
            mmproj.append(f)
            continue
        stem = SHARD_RX.sub("", base[:-5])
        g = groups.setdefault(f"{os.path.dirname(f['path'])}|{stem}", {"stem": stem, "files": [], "size": 0})
        g["files"].append(f["path"])
        g["size"] += f["size"]
    reg = registry()
    free = disk_free(gguf_root(reg))[0] if os.path.isdir(gguf_root(reg)) else None
    out = []
    for g in groups.values():
        name, quant = pretty_model(g["stem"] + ".gguf")
        gib = round(g["size"] / GIB, 1)
        sub = os.path.dirname(g["files"][0])
        # 推測解碼用的 MTP 草稿頭、放在子資料夾的檔案不是主模型：標出來、排到最後（實際踩到：0.1 GiB 的 MTP
        # 檔排在清單第一列，看起來像最小的量化）
        # 另外兩種也不是主模型：imatrix_unsloth.gguf（量化用的校正資料）、dflash-*.gguf（推測解碼的草稿頭）
        aux = bool(AUX_GGUF_RX.search(g["stem"])) or (bool(sub) and not SHARD_RX.search(os.path.basename(g["files"][0])[:-5]))
        out.append({"stem": g["stem"], "name": name, "quant": quant, "files": sorted(g["files"]), "dir": sub,
                    "aux": aux, "size_gib": gib, "fits_disk": free is None or gib + 10 < free,
                    "cn_origin": any(c in f"{repo} {name}".lower() for c in CN_ORIGIN)})
    out.sort(key=lambda c: (c["aux"], c["size_gib"]))
    return 200, {"repo": repo, "choices": out, "mmproj": sorted(x["path"] for x in mmproj), "free_gib": free,
                 "mmproj_sizes": {x["path"]: round(x["size"] / GIB, 2) for x in mmproj}}


def _remote_meta(repo, path, token=""):
    """用 Range 只抓檔頭（含張量清單），不下載權重。大詞表模型的檔頭可到十幾 MB：先抓 16 MB，不夠再抓 64 MB。"""
    url = _hf_file_url(repo, path)
    for want in (16 << 20, 64 << 20):
        with _hf_get(url, token, rng="0", timeout=60) as resp:
            cr = resp.headers.get("Content-Range") or ""
            total = int(cr.rsplit("/", 1)[1]) if "/" in cr and cr.rsplit("/", 1)[1].isdigit() \
                else int(resp.headers.get("Content-Length") or 0)
            buf = resp.read(want)
        meta = gguf_meta(io.BytesIO(buf), tensors=True)
        if meta is not None and total:
            return meta, total
        if len(buf) < want:
            break
    return None, 0


def hf_profile(repo, token="", match=""):
    """不下載就知道這顆模型的底細：各量化的大小（hf_files）＋從檔頭讀出的架構、上下文、KV 與 MoE 比例。
    推薦清單靠這個算「放不放得下、多快」。比例各量化差不多，只讀一個 Q4 一帶的量化。"""
    code, info = hf_files(repo, token)
    if code != 200:
        return code, info
    # 一個 repo 放好幾個不同的模型時（例 xGemable 同時有 coder-v2 與 Fable），只留名稱含 match 的那一家
    if match:
        info["choices"] = [c for c in info["choices"] if match.lower() in c["stem"].lower()]
    mains = [c for c in info["choices"] if not c["aux"]]
    if not mains:
        return 400, {"error": f"這個 repo 裡沒有{'檔名含「' + match + '」的' if match else ''} GGUF 主模型檔"}
    pick = next((c for c in mains if (c["quant"] or "").upper().endswith("Q4_K_M")), None) or mains[len(mains) // 2]
    parts = []
    try:
        for f in pick["files"]:
            meta, total = _remote_meta(repo, f, token)
            if not meta:
                return 502, {"error": f"讀不到 {f} 的檔頭"}
            parts.append((meta, total))
    except Exception as exc:  # noqa: BLE001
        return 502, {"error": f"讀檔頭失敗：{str(exc)[:160]}"}
    prof = gguf_profile(parts[0][0]) or {}
    prof.update(weight_profile(parts) or {})
    prof["cn_origin"] = prof.get("cn_origin") or any(c in repo.lower() for c in CN_ORIGIN)
    card = {}
    try:
        with _hf_get(f"{hf_base()}/api/models/{urllib.parse.quote(repo, safe='/')}", token, timeout=20) as resp:
            mi = json.load(resp)
        lic = (mi.get("cardData") or {}).get("license") or next(
            (t.split(":", 1)[1] for t in mi.get("tags") or [] if t.startswith("license:")), None)
        card = {"license": lic if isinstance(lic, str) else None, "released": (mi.get("createdAt") or "")[:7] or None}
    except Exception:  # noqa: BLE001
        pass                                    # 授權與日期只是顯示用，拿不到不影響推薦
    return 200, {**info, "profile": prof, "profiled": pick["stem"], "card": card}


HF_SEARCH_RX = re.compile(r"[\w .+/-]{1,80}")


def hf_search(q, token=""):
    """用關鍵字找 Hugging Face 上的 GGUF（照下載數排）。中國來源標出來，選不選由人決定（內部測試可以用）。"""
    q = (q or "").strip()
    if not HF_SEARCH_RX.fullmatch(q):
        return 400, {"error": "關鍵字 1～80 字，只能有英數、空白與 . _ + - /"}
    url = (f"{hf_base()}/api/models?search={urllib.parse.quote(q)}&filter=gguf&sort=downloads&direction=-1&limit=24")
    try:
        with _hf_get(url, token, timeout=20) as resp:
            rows = json.load(resp)
    except Exception as exc:  # noqa: BLE001
        return 502, {"error": f"連不到 Hugging Face：{str(exc)[:120]}"}
    out = [{"repo": r.get("id") or r.get("modelId"), "downloads": r.get("downloads"), "likes": r.get("likes"),
            "updated": (r.get("lastModified") or r.get("createdAt") or "")[:10],
            "cn_origin": any(c in str(r.get("id") or "").lower() for c in CN_ORIGIN)}
           for r in rows if isinstance(r, dict) and HF_REPO_RX.fullmatch(str(r.get("id") or r.get("modelId") or ""))]
    return 200, {"q": q, "results": out}


# ---- 從瀏覽器上傳 GGUF：分塊送、可以續傳；最後一塊到齊才核對檔頭、改成正式檔名
UP_FOLDER_RX = re.compile(r"[A-Za-z0-9][\w.-]{0,79}")
UP_NAME_RX = re.compile(r"[A-Za-z0-9][\w.+-]{0,150}\.gguf")
UP_CHUNK_MAX = 64 << 20
_UP_LOCK = threading.Lock()


def _up_paths(folder, name):
    if not UP_FOLDER_RX.fullmatch(folder or "") or not UP_NAME_RX.fullmatch(name or ""):
        raise ValueError("資料夾只能用英數、底線、點、連字號；檔名要以 .gguf 結尾")
    d = inside(gguf_root(), folder)
    return d, inside(d, name), inside(d, name + ".part")


UP_EDGE = 4 << 20


def edge_sha256(path):
    """檔案頭尾各 4 MB 的 sha256：同名檔已經在時，拿來比對是不是同一個檔（不必把幾十 GB 整個讀一遍）。"""
    import hashlib
    h = hashlib.sha256()
    size = os.path.getsize(path)
    with open(path, "rb") as fh:
        h.update(fh.read(UP_EDGE))
        if size > UP_EDGE:
            fh.seek(max(UP_EDGE, size - UP_EDGE))
            h.update(fh.read(UP_EDGE))
    return h.hexdigest()


def upload_status(folder, name):
    try:
        _, final, part = _up_paths(folder, name)
    except ValueError as ex:
        return 400, {"error": str(ex)}
    out = {"exists": os.path.exists(final), "received": os.path.getsize(part) if os.path.exists(part) else 0}
    if out["exists"]:
        out.update(size=os.path.getsize(final), edge_sha256=edge_sha256(final))
    return 200, out


def upload_chunk(folder, name, offset, total, data):
    try:
        d, final, part = _up_paths(folder, name)
    except ValueError as ex:
        return 400, {"error": str(ex)}
    if os.path.exists(final):
        return 409, {"error": f"{folder}/{name} 已經在了，要換掉請先在已安裝的清單刪除"}
    if not (0 <= offset < total) or offset + len(data) > total or not data:
        return 400, {"error": "分塊的位置或大小不對"}
    with _UP_LOCK:
        have = os.path.getsize(part) if os.path.exists(part) else 0
        if offset != have:
            return 409, {"error": "要從已收到的位置接著送", "received": have}
        if offset == 0:
            os.makedirs(d, exist_ok=True)
            free = disk_free(d)[0]
            if total / GIB + 10 >= free:
                return 400, {"error": f"磁碟不夠：檔案 {total / GIB:.1f} GiB，存放區只剩 {free} GiB（另需保留 10 GiB）"}
        with open(part, "ab") as fh:
            fh.write(data)
        have += len(data)
        if have < total:
            return 200, {"received": have}
        with open(part, "rb") as fh:
            ok = fh.read(4) == b"GGUF"
        if not ok:
            os.remove(part)
            return 400, {"error": "上傳完了，但這不是 GGUF 檔（檔頭不對），已刪除"}
        os.replace(part, final)
        mark_imported(final)
    return 200, {"received": have, "done": True, "id": f"{folder}/{name[:-5]}"}


JUST_IMPORTED = 24 * 3600


def mark_imported(path):
    """記下這個檔是匯入的、什麼時候匯入（模型清單標「匯入」，一天內標「剛匯入」）。"""
    with REG_LOCK:
        r = registry()
        d = r.setdefault("imported", {})
        d[os.path.abspath(path)] = int(time.time())
        if len(d) > 500:
            for k in sorted(d, key=d.get)[:len(d) - 500]:
                d.pop(k)
        save_json(REGISTRY, r)


def import_marks(m, reg, now=None):
    """(是不是匯入的, 是不是剛匯入)。從瀏覽器上傳的看檔案；加進來的其他模型資料夾看資料夾加入的時間。"""
    now = now or time.time()
    imp = reg.get("imported") or {}
    at = imp.get(os.path.abspath(m.get("path") or ""))
    if at is None and m.get("external"):
        at = imp.get(os.path.abspath(m["external"]))
    return at is not None, at is not None and now - at < JUST_IMPORTED


def upload_cancel(folder, name):
    try:
        _, _, part = _up_paths(folder, name)
    except ValueError as ex:
        return 400, {"error": str(ex)}
    if os.path.exists(part):
        os.remove(part)
    return 200, {"ok": True}


# ---- 網頁對話：主控台經代理轉給這台的模型服務（金鑰留在代理這邊，不給瀏覽器）
CHAT_ROLES = ("system", "user", "assistant", "tool")


CHAT_SAMPLING = {
    "temperature": (float, 0, 2), "top_p": (float, 0, 1), "top_k": (int, 0, 1000), "min_p": (float, 0, 1),
    "repeat_penalty": (float, 0.5, 2), "presence_penalty": (float, -2, 2), "max_tokens": (int, 1, 131072),
    "seed": (int, -1, 2 ** 31 - 1),
}


# 主控台加密入口（/v1）轉來的請求：只開這幾條，Strata 另外講 Anthropic 與 Responses 兩種格式。
# 值是 (方法, 實際送出的路徑)：送出去的網址只用這裡的常數組，不用請求帶來的字串
RELAY_PATHS = {"models": ("GET", "/v1/models"), "chat/completions": ("POST", "/v1/chat/completions"),
               "completions": ("POST", "/v1/completions"), "embeddings": ("POST", "/v1/embeddings")}
RELAY_STRATA = {"messages": ("POST", "/v1/messages"), "responses": ("POST", "/v1/responses")}
RELAY_MAX = 64 * 1024 * 1024
# 跟主控台 console/gateway.py 的 key_hash 一致（PBKDF2-SHA256、同一個用途標記與次數）：匯入舊金鑰時兩邊算的雜湊要對得上
KEY_HASH_TAG, KEY_HASH_ROUNDS = b"xconsole-api-key-v1", 10000


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """轉送不跟轉址：跟過去就跳出白名單，模型的金鑰也會跟著標頭送到別的主機。轉址原樣回給主控台。"""

    def redirect_request(self, *a, **k):
        return None


RELAY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())


def relay_target(slot_id, sub, method):
    """回 (網址, 金鑰, None) 或 (None, None, (錯誤碼, 訊息))。路徑白名單在主控台檢查過，這裡再擋一次。"""
    slot = _slot(slot_id)
    if not slot or not slot.get("unit"):
        return None, None, (404, "沒有這個欄位")
    allowed = dict(RELAY_PATHS, **(RELAY_STRATA if slot.get("kind") in THREE_DIALECTS else {}))
    hit = allowed.get(sub)
    if not hit or hit[0] != method:
        return None, None, (404, "這個欄位沒有這條 API")
    _, port, key = _api_parts(slot)
    if not port:
        return None, None, (400, "這個欄位沒有 API 埠")
    return f"http://127.0.0.1:{int(port)}{hit[1]}", key, None


def apikey_info(slot_id):
    """主控台匯入舊共用金鑰用：只回雜湊與前 7 個字元，不回金鑰本身。"""
    slot = _slot(slot_id)
    if not slot or not slot.get("unit"):
        return 404, {"error": "沒有這個欄位"}
    raw, port, key = _api_parts(slot)
    return 200, {"set": bool(key), "hash": hashlib.pbkdf2_hmac("sha256", key.encode(), KEY_HASH_TAG, KEY_HASH_ROUNDS).hex() if key else None,
                 "length": len(key),
                 "prefix": key[:7] if key else None, "bind": (raw or {}).get("host") or "0.0.0.0", "port": port}


THINK_LEVELS = ("off", "low", "medium", "high")
THINK_BUDGET = {"low": 512, "medium": 2048, "high": 8192}


def think_args(level, control, switch, kind):
    """思考強度換成這顆模型聽得懂的寫法。樣板認得reasoning_effort就給等級；只有開關的用思考長度上限分出強弱；
    沒有關閉開關的模型，「關」改用引擎的上限0，讓它立刻停止思考。Strata只有開關；Basalt自己認得四種等級。"""
    if kind == "basalt":
        return {"reasoning_effort": "none" if level == "off" else level}
    if kind == "strata":
        return {"chat_template_kwargs": {"enable_thinking": level != "off"}}
    if level == "off":
        if switch:
            return {"chat_template_kwargs": {"enable_thinking": False}}
        return {"reasoning_budget_tokens": 0} if control else {}
    if control == "level":
        return {"chat_template_kwargs": {**({"enable_thinking": True} if switch else {}), "reasoning_effort": level}}
    if control == "budget":
        return {"chat_template_kwargs": {"enable_thinking": True}, "reasoning_budget_tokens": THINK_BUDGET[level]}
    return {}


def chat_request(slot_id, body):
    """檢查並組好要送給模型的請求。回 (錯誤碼, 錯誤訊息) 或 (埠, 金鑰, 請求本文)。"""
    slot = _slot(slot_id)
    if not slot or not slot.get("unit"):
        return 404, "沒有這個欄位"
    if "嵌入" in (slot.get("caps") or []) and "文字" not in slot["caps"]:
        return 400, "這個欄位跑的是嵌入模型，只能把文字變成向量，不能聊天；請換一個聊天模型"
    raw, port, key = _api_parts(slot)
    if not port:
        return 400, "這個欄位沒有 API 埠"
    msgs = body.get("messages")
    if not isinstance(msgs, list) or not 1 <= len(msgs) <= 200:
        return 400, "對話內容不對"
    for m in msgs:
        if not isinstance(m, dict) or m.get("role") not in CHAT_ROLES:
            return 400, "對話內容不對"
    req = {"messages": msgs, "stream": bool(body.get("stream", True))}
    if body.get("stream", True):
        req["stream_options"] = {"include_usage": True}
    # 取樣參數：llama.cpp 的 OpenAI 相容端點都認得（Top K、Min P、重複懲罰是它的擴充）；種子 -1＝隨機，不送
    for k, (typ, lo, hi) in CHAT_SAMPLING.items():
        if body.get(k) is None or body.get(k) == "":
            continue
        try:
            if isinstance(body[k], bool):
                raise ValueError
            v = float(body[k])
            if typ is int and v != int(v):
                raise ValueError
        except (TypeError, ValueError, OverflowError):
            return 400, f"{k} 要是{'整數' if typ is int else '數字'}"
        if not lo <= v <= hi:
            return 400, f"{k} 要在 {lo}～{hi} 之間"
        if k == "seed" and v == -1:
            continue
        req[k] = int(v) if typ is int else v
    if isinstance(body.get("tools"), list) and len(body["tools"]) <= 16:
        req["tools"] = body["tools"]
    # 只收enable_thinking一個布林，其他樣板參數不讓網頁塞進來
    ctk = body.get("chat_template_kwargs")
    if isinstance(ctk, dict) and isinstance(ctk.get("enable_thinking"), bool):
        req["chat_template_kwargs"] = {"enable_thinking": ctk["enable_thinking"]}
    if body.get("think_level") is not None:
        if body["think_level"] not in THINK_LEVELS:
            return 400, "思考強度只能是 off、low、medium、high"
        cfg = slot_config(slot) or {}
        req.update(think_args(body["think_level"], cfg.get("think_control"), cfg.get("think_switch"), slot.get("kind")))
    name = (raw or {}).get("model_name")
    if not name:
        # 登記進來的既有服務沒有 xConsole 管的設定檔：跟 API 實測一樣，問 /v1/models 取第一個（有些伺服器沒帶 model 會拒絕）
        st, models, _ = _http_json(f"http://127.0.0.1:{int(port)}/v1/models", key=key, timeout=8)
        ids = [m.get("id") for m in (models or {}).get("data") or [] if m.get("id")]
        name = ids[0] if ids else None
    if name:
        req["model"] = name
    return int(port), key, req


def start_download(repo, stem, mmproj=None, token="", pin=None):
    """pin：{檔名: SHA-256}，主控台指定要哪一份內容時帶；下載完用它核對，不看網站當下公布的值。"""
    if pin is not None and not (isinstance(pin, dict) and len(pin) <= 64 and all(
            isinstance(k, str) and isinstance(v, str) and re.fullmatch(r"[0-9a-f]{64}", v) for k, v in pin.items())):
        return 400, {"error": "指定的SHA-256格式不對"}
    code, info = hf_files(repo, token)
    if code != 200:
        return code, info
    pick = next((c for c in info["choices"] if c["stem"] == stem and not c["aux"]), None) \
        or next((c for c in info["choices"] if c["stem"] == stem), None)
    if not pick:
        return 400, {"error": "這個量化不在這個 repo 的檔案清單內"}
    if mmproj and mmproj not in info["mmproj"]:
        return 400, {"error": "這個 mmproj 不在這個 repo 的檔案清單內"}
    need = pick["size_gib"] + (info["mmproj_sizes"].get(mmproj, 0) if mmproj else 0)
    if info["free_gib"] is not None and need + 10 >= info["free_gib"]:
        return 400, {"error": f"磁碟不夠：要 {round(need, 1)} GiB，存放區只剩 {info['free_gib']} GiB（另需保留 10 GiB）"}
    owner, name = repo.split("/", 1)
    # 資料夾帶作者：alice/model-GGUF 與 bob/model-GGUF 同名檔案不能互相蓋掉或被誤認成已下載
    folder = _slug(f"{owner}--{name.removesuffix('-GGUF').removesuffix('-gguf')}")
    dest = inside(gguf_root(), folder)
    os.makedirs(dest, exist_ok=True)
    with _DL_LOCK:
        if any(j["state"] in ("running", "queued") for j in _DL.values()):
            return 409, {"error": "已經有一個下載在進行，一次只下載一個，避免把網路與磁碟塞滿"}
        jid = secrets.token_hex(4)
        files = pick["files"] + ([mmproj] if mmproj else [])
        _DL[jid] = {"id": jid, "repo": repo, "stem": stem, "folder": folder, "files": files, "dest": dest,
                    "total": 0, "done": 0, "state": "queued", "created": int(time.time()), "error": None,
                    "_token": token, "_cancel": False, "_pin": pin or {}}
    threading.Thread(target=_download_job, args=(jid, dest), daemon=True).start()
    return 200, {"ok": True, "id": jid, "folder": folder, "size_gib": pick["size_gib"]}


MMPROJ_PREF = ("f16", "bf16", "f32", "q8")


def mmproj_best(paths):
    """一個repo常有好幾種精度的看圖投影檔：F16最通用，其次BF16、F32、Q8。"""
    def rank(p):
        # 照檔名切成一段一段比：直接找子字串的話，BF16裡面也有F16
        parts = set(re.split(r"[^a-z0-9]+", os.path.basename(p).lower()))
        return next((i for i, k in enumerate(MMPROJ_PREF) if k in parts), len(MMPROJ_PREF))
    return min(paths, key=lambda p: (rank(p), p)) if paths else None


def mmproj_repos(folder):
    """存放區的資料夾名（作者--名稱）推回Hugging Face的repo。下載時名稱的-GGUF拿掉了，三種寫法都試。"""
    if "--" not in (folder or ""):
        return []
    owner, name = folder.split("--", 1)
    return [f"{owner}/{name}-GGUF", f"{owner}/{name}", f"{owner}/{name}-gguf"]


def mtp_best(choices):
    """repo裡的MTP草稿檔挑一個：Q8最常見也夠準，沒有就挑最小的。沒有回None。"""
    rows = [c for c in choices if MTP_RX.search(c["stem"]) and len(c["files"]) == 1]
    return next((c for c in rows if (c["quant"] or "").upper() == "Q8_0"), None) or min(rows, key=lambda c: c["size_gib"], default=None)


def _part_of(info, kind):
    """(要下載的檔, GiB)。kind：mmproj看圖元件、mtp推測解碼的草稿檔。"""
    if kind == "mtp":
        c = mtp_best(info["choices"])
        return (c["files"][0], c["size_gib"]) if c else (None, 0)
    pick = mmproj_best(info["mmproj"])
    return pick, info["mmproj_sizes"].get(pick, 0)


def start_part_download(model_id, kind="mmproj", repo="", token=""):
    """替一顆已下載的模型補下載配套的小檔（看圖元件或MTP草稿檔），放進它自己的資料夾；下次載入就會帶上。"""
    label = {"mmproj": "看圖組件", "mtp": "MTP草稿檔"}.get(kind)
    if not label:
        return 400, {"error": "只能補看圖組件或MTP草稿檔"}
    _, models, _ = scan_gguf()
    m = next((x for x in models if x["id"] == model_id), None)
    if not m:
        return 404, {"error": "存放區裡沒有這顆"}
    if m.get("mmproj") if kind == "mmproj" else m.get("mtp"):
        return 400, {"error": f"這顆已經有{label}了，重新載入就會帶上"}
    root = gguf_root()
    if m.get("external") or not m.get("folder") or os.path.normcase(os.path.realpath(m["dir"])) == os.path.normcase(os.path.realpath(root)):
        return 400, {"error": "這顆不在存放區自己的資料夾裡：請把它的" + label + "放進模型所在的資料夾，再重新載入"}
    try:
        dest = inside(root, m["folder"])
    except ValueError:
        return 400, {"error": "這顆模型的資料夾不在存放區裡"}
    cands = [repo] if repo else mmproj_repos(m["folder"])
    pick, need, src, err = None, 0, None, None
    for r in cands:
        if not HF_REPO_RX.fullmatch(r or ""):
            continue
        code, info = hf_files(r, token)
        if code != 200:
            err = info.get("error")
            continue
        pick, need = _part_of(info, kind)
        if pick:
            src = (r, info)
            break
    if not pick:
        why = "這顆模型可能本來就不會看圖，或要另外找配套的mmproj檔" if kind == "mmproj" else "原作者可能沒有提供，可以改用n-gram加速"
        return 404, {"error": f"在Hugging Face找不到這顆的{label}" + (f"：{err}" if err and "找不到" not in err else "") + "；" + why}
    r, info = src
    if info["free_gib"] is not None and need + 2 >= info["free_gib"]:
        return 400, {"error": f"磁碟不夠：{label}要 {round(need, 1)} GiB，存放區只剩 {info['free_gib']} GiB"}
    with _DL_LOCK:
        if any(j["state"] in ("running", "queued") for j in _DL.values()):
            return 409, {"error": "已經有一個下載在進行，一次只下載一個，等它下完再補" + label}
        jid = secrets.token_hex(4)
        _DL[jid] = {"id": jid, "repo": r, "stem": os.path.basename(pick)[:-5], "folder": m["folder"], "files": [pick], "dest": dest,
                    "total": 0, "done": 0, "state": "queued", "created": int(time.time()), "error": None, "part_for": model_id,
                    "_token": token, "_cancel": False}
    threading.Thread(target=_download_job, args=(jid, dest), daemon=True).start()
    return 200, {"ok": True, "id": jid, "repo": r, "file": os.path.basename(pick), "size_gib": round(need, 2)}


DL_WINDOW = 10                                  # 速度看最近10秒，暫停或網路抖一下不會讓剩餘時間跳來跳去


def dl_speed(samples):
    """[(時間, 已下載位元組)…] → 最近DL_WINDOW秒的平均速度（位元組／秒）。"""
    if len(samples) < 2:
        return 0.0
    t1, d1 = samples[-1]
    t0, d0 = next(((t, d) for t, d in samples if t1 - t <= DL_WINDOW), samples[0])
    return max(0.0, (d1 - d0) / (t1 - t0)) if t1 > t0 else 0.0


def dl_eta(total, done, bps):
    """剩幾秒。不知道總量、速度是0或已經下完回None。"""
    if not total or bps <= 0 or done >= total:
        return None
    return int(round((total - done) / bps))


def _dl_tick(j, samples):
    now = time.monotonic()
    samples.append((now, j["done"]))
    while len(samples) > 2 and now - samples[0][0] > DL_WINDOW * 2:
        samples.pop(0)
    j["speed_bps"] = round(dl_speed(samples))
    j["eta_sec"] = dl_eta(j["total"], j["done"], j["speed_bps"])


def _job_files(j, dest, mkdir=True):
    """(repo, 檔案路徑, 存到哪)。文字模型整批來自同一個 repo、放同一個資料夾；畫圖模型每個檔各有來源與資料夾。"""
    out = []
    for f in j["files"]:
        if isinstance(f, list):
            repo, path, folder, name = f
            d = inside(dest, folder) if folder else dest
            if mkdir:
                os.makedirs(d, exist_ok=True)
            out.append((repo, path, inside(d, name)))
        else:
            out.append((j["repo"], f, inside(dest, os.path.basename(f))))
    return out


def _download_job(jid, dest):
    j = _DL[jid]
    j["state"] = "running"
    _dl_save()
    try:
        files = _job_files(j, dest)
        sizes = {}
        for repo, f, _ in files:
            with _hf_get(_hf_file_url(repo, f, j.get("rev")), j["_token"], timeout=60) as resp:
                sizes[repo, f] = int(resp.headers.get("Content-Length") or 0)
        j["total"] = sum(sizes.values())
        shas = {}
        for repo in {r for r, _, _ in files}:
            shas.update({(repo, k): v for k, v in _hf_shas(repo, j["_token"], j.get("rev")).items()})
        done_before = 0
        samples = []
        j["file_count"] = len(files)
        for i, (repo, f, out) in enumerate(files):
            j["file_index"] = i
            if os.path.exists(out) and os.path.getsize(out) == sizes[repo, f]:
                done_before += sizes[repo, f]
                j["done"] = done_before
                continue
            part = out + ".part"
            have = os.path.getsize(part) if os.path.exists(part) else 0
            with _hf_get(_hf_file_url(repo, f, j.get("rev")), j["_token"],
                         rng=have if have else None, timeout=60) as resp:
                mode = "ab" if have and resp.status == 206 else "wb"
                if mode == "wb":
                    have = 0
                th = Throttle()
                with open(part, mode) as fh:
                    last = 0
                    while True:
                        if j["_cancel"]:
                            raise InterruptedError("已取消")
                        chunk = resp.read(th.chunk())
                        if not chunk:
                            break
                        fh.write(chunk)
                        th.tick(len(chunk))
                        have += len(chunk)
                        j["done"] = done_before + have
                        if time.time() - last > 1:
                            _dl_tick(j, samples)
                        if time.time() - last > 5:
                            _dl_save()
                            last = time.time()
            if os.path.getsize(part) != sizes[repo, f]:
                raise IOError(f"{os.path.basename(f)} 大小不對（{os.path.getsize(part)}／{sizes[repo, f]}），可能連線中斷，重新下載會接續")
            want = (j.get("_pin") or {}).get(os.path.basename(f)) or j.get("sha256") or shas.get((repo, f))
            if want:
                j["verifying"] = os.path.basename(f)
                got = _sha256_file(part)
                j.pop("verifying", None)
                if not secrets.compare_digest(got, want):
                    os.remove(part)               # 內容不對就不留：下次從頭下載
                    raise IOError(f"{os.path.basename(f)} 的 SHA-256 跟 Hugging Face 公布的不同，已刪除，請重新下載")
                j.setdefault("verified", []).append(os.path.basename(f))
            os.replace(part, out)
            if want and _under(out, gguf_root()):
                verified_mark(out, want)                  # 同群組互傳只送核對過的檔
            done_before += sizes[repo, f]
        j["state"] = "done"
    except InterruptedError as exc:
        j["state"], j["error"] = "cancelled", str(exc)
    except PeerWait as exc:
        j["state"], j["error"], j["pending"] = "failed", str(exc)[:240], True     # 內部鏡像還在準備：群組下一輪再來
    except Exception as exc:  # noqa: BLE001
        j["state"], j["error"] = "failed", str(exc)[:240]
    finally:
        j["_token"] = ""                                   # 權杖只在下載期間放在記憶體
        j["finished"] = int(time.time())
        j["speed_bps"], j["eta_sec"] = 0, None
        _dl_save()


def cancel_download(jid):
    j = _DL.get(jid)
    if not j:
        return 404, {"error": "沒有這個下載"}
    j["_cancel"] = True
    return 200, {"ok": True}


def remove_download(jid):
    """移除一筆已結束的下載紀錄。沒下載完的（取消、失敗、中斷）連留下的 .part 一起刪，不然硬碟被佔著卻看不到；
    完成的只拿掉紀錄，模型檔不動，要刪模型到「已安裝」刪。"""
    downloads_list()
    with _DL_LOCK:
        j = _DL.get(jid)
        if not j:
            return 404, {"error": "沒有這筆下載紀錄"}
        if j.get("state") in ("running", "queued"):
            return 409, {"error": "還在下載，先按取消"}
        busy = set()
        for x in _DL.values():
            if x is not j and x.get("state") in ("running", "queued") and x.get("dest"):
                try:
                    busy.update(out for _, _, out in _job_files(x, x["dest"], mkdir=False))
                except (KeyError, ValueError, TypeError):
                    pass
        del _DL[jid]
    freed = 0
    if j.get("state") != "done" and j.get("dest"):
        try:
            outs = [out for _, _, out in _job_files(j, j["dest"], mkdir=False)]
        except (KeyError, ValueError, TypeError):
            outs = []
        for out in outs:
            part = out + ".part"
            if out not in busy and os.path.isfile(part):         # 另一筆正在下載同一個檔：它的暫存不能刪
                freed += os.path.getsize(part)
                os.remove(part)
    _dl_save()
    return 200, {"ok": True, "freed_gib": round(freed / GIB, 1)}


def delete_model(model_id):
    """刪除存放區裡的一顆 GGUF（不可復原）。有欄位正在用、或是 Strata 家族，都不准從這裡刪。"""
    reg = registry()
    _, models, problems = scan_gguf(reg)
    m = next((x for x in models if x["id"] == model_id), None)
    broken = next((p for p in problems if p["name"] == model_id), None)
    if not m and not broken:
        return 404, {"error": "存放區沒有這顆"}
    if (m or {}).get("external") or model_id.startswith("@"):
        return 400, {"error": "這顆在其他模型資料夾裡，xConsole 不刪那裡的檔案（可能是別的程式在用）。"
                              "不想在清單上看到它，到「存放區」把那個資料夾移出清單；檔案本身不會動"}
    lib = library()
    if m and next((x for x in lib["gguf"] if x["id"] == model_id), {}).get("in_use"):
        return 409, {"error": "有欄位正在使用這顆，先換成別的模型再刪"}
    folder, stem = model_id.rsplit("/", 1)
    root = gguf_root(reg)
    if folder == ".":
        full = os.path.realpath(root)                    # 直接放在存放區根目錄的檔
    else:
        try:
            full = inside(root, folder)
        except ValueError:
            return 400, {"error": "路徑不在存放區內"}
        if os.path.dirname(full) != os.path.realpath(root):
            return 400, {"error": "只能刪存放區第一層的模型資料夾"}
    removed, freed = [], 0
    for f in os.listdir(full):
        low = f.lower()                                   # 跟掃描一樣不分大小寫（MODEL.GGUF 也列得出來，就要刪得掉）
        base = f[:-5] if low.endswith(".gguf") else f[:-10] if low.endswith(".gguf.part") else None
        if base is not None and SHARD_RX.sub("", base) == stem:
            p = inside(full, f)
            freed += os.path.getsize(p)
            os.remove(p)
            removed.append(f)
    rest = [f for f in os.listdir(full) if f.lower().endswith(".gguf") and not is_mmproj(f)]
    if not rest:
        for f in os.listdir(full):
            if is_mmproj(f) and f.lower().endswith(".gguf"):      # 只刪 mmproj 的 GGUF，同名的其他檔不動
                p = inside(full, f)
                freed += os.path.getsize(p)
                os.remove(p)
                removed.append(f)
        if folder != "." and not os.listdir(full):
            os.rmdir(full)
    return 200, {"ok": True, "removed": removed, "freed_gib": round(freed / GIB, 1)}


# ---------------------------------------------------------------- 准入控制

def pools(reg, hw):
    """依記憶體架構算出這台的池子。這是全機群版的核心差異。"""
    mm = reg["machine"].get("memory_model", "discrete")
    gpu = (hw or {}).get("gpu") or {}
    vram_total = (gpu.get("vram_total") or 0) / GIB
    vram_used = (gpu.get("vram_used") or 0) / GIB
    ram = ram_pool()
    fl = floors(reg["machine"])

    out = {
        "memory_model": mm,
        "swap": swap_pool(),
        "floors": fl,
        # 綁卡靠 CUDA_VISIBLE_DEVICES（NVIDIA）或 KFD 序號換 HIP_VISIBLE_DEVICES（Linux 的 AMD）；
        # Windows 的 AMD／Intel（Vulkan）與 Apple 沒有可靠的對應，不提供綁卡、一律用全部
        # Linux 的 Intel（Vulkan）同樣沒有對應，不綁
        "bindable": has_nvidia() or (OS == "linux" and not any(g.get("vendor") == "intel" for g in gpu.get("gpus") or [])),
        "gpus": [{
            "id": g.get("id"), "name": g.get("name"),
            "total_gib": round((g.get("vram_total") or 0) / GIB, 1),
            "used_gib": round((g.get("vram_used") or 0) / GIB, 1),
            "free_gib": round(((g.get("vram_total") or 0) - (g.get("vram_used") or 0)) / GIB, 1),
            "temp": g.get("temp"), "power": g.get("power"), "use": g.get("use"),
        } for g in (gpu.get("gpus") or [])],
    }

    if mm == "unified_single":
        # 統一記憶體一個池：GPU 與系統搶同一塊，分開畫兩條會誤導人
        out["model_note"] = "統一記憶體，GPU 與系統共用同一個池"
        out["unified"] = {
            "total_gib": ram["total_gib"],
            "used_gib": ram["used_gib"],
            "free_gib": ram["free_gib"],
            "gpu_used_gib": round(vram_used, 1),
            "floor_gib": fl["ram"],
        }
        if OS == "darwin" and vram_total:
            # Apple Silicon：GPU 只能用到統一記憶體的一部分（Metal 的上限），模型超過就載不起來
            out["unified"]["gpu_limit_gib"] = round(vram_total, 1)
        elif vram_total and nvidia_shared_memory(gpu.get("gpus")):
            out["unified"]["gpu_limit_gib"] = round(min(ram["total_gib"], vram_total), 1)
        elif OS == "darwin" and platform_machine() == "arm64" and not metal_ok():
            out["model_note"] = "這個背景服務拿不到 Metal（GPU），模型改用 CPU 跑，速度會慢很多"
        elif OS == "windows" and vram_total and not has_nvidia():
            # Windows 的內顯：專用記憶體（BIOS 切的那塊）＋共用 GPU 記憶體（Windows 固定讓 GPU 借最多一半的系統記憶體）。
            # 有的驅動在登錄檔回報的「顯存」已經含共用的部分（HP 的 890M 回 32 GB，跟整台記憶體一樣大）：
            # 大到超過系統記憶體四分之三就當作不可信，只算共用的那一半
            dedicated = vram_total if vram_total < ram["total_gib"] * 0.75 else 0.0
            out["unified"]["gpu_limit_gib"] = round(min(ram["total_gib"], dedicated + ram["total_gib"] / 2), 1)
        out["ram"] = out["unified"]
    else:
        out["ram"] = {**ram, "floor_gib": fl["ram"]}
        out["vram"] = {
            "total_gib": round(vram_total, 1), "used_gib": round(vram_used, 1),
            "free_gib": round(vram_total - vram_used, 1), "floor_gib": fl["vram"],
        }
        if mm == "unified_split":
            out["model_note"] = ("BIOS 把記憶體切成兩塊：GPU 拿走大的，系統只剩小的。"
                                 "會把整台拖死的是系統這一塊")
        else:
            out["model_note"] = "每張卡各自的顯存，另外一塊系統記憶體"
    return out


# Windows／macOS：記憶體不夠時作業系統會改用硬碟分頁（變慢），不會像 Linux 統一記憶體機（DGX、Jetson、AI 395）那樣整台卡死。
# 所以底線在這兩個系統是「建議留」，低於它只提醒；真的剩不到 HARD_MIN_GIB 才擋（一般人的電腦也要跑得起來，慢沒關係）。
SOFT_FLOOR = OS in ("windows", "darwin")
HARD_MIN_GIB = 1.5
def soft_note(worst, floor):
    return (f"載完只剩約 {worst} GiB（建議留 {floor} GiB）。這台是 Windows／macOS，記憶體不夠時會改用硬碟分頁，"
            f"會變慢但不會當機；要快一點可以先關掉其他程式")


def admit(slot_id, reg=None, hw=None, extra_free=None, reclaim_cards=None, cfg_override=None):
    """這台還塞不塞得下這個欄位的模型。用「載下去之後最壞剩多少」判斷，不是「現在剩多少」。"""
    reg = reg or registry()
    hw = hw if hw is not None else hardware()
    slot = next((s for s in reg["slots"] if s["id"] == slot_id), None)
    if not slot:
        return {"allow": False, "reasons": [f"沒有這個欄位：{slot_id}"]}

    p = pools(reg, hw)
    mm = p["memory_model"]
    fl = p["floors"]
    cfg = cfg_override or slot_config(slot)          # cfg_override：試算「改成這樣放不放得下」，不動真的設定
    need_vram = float(slot.get("est_vram_gib") or 0)
    need_ram = float(slot.get("est_ram_gib") or 0)

    # 這個欄位自己已經開著的話，重啟會先把它佔的釋放掉，要先把那份加回可用量，
    # 否則「重啟現有模型」永遠會被自己擋住（實際踩到：.26 的主腦佔 64 GiB，
    # 不加回去就算成「剩 32 要 64」而擋下重啟）。
    for sl in reg["slots"]:
        sl.setdefault("_busy_cache",
                      unit_state(sl["unit"]) in ("active", "activating") if sl.get("unit") else False)
    self_state = slot_state(slot, reg, hw) if slot.get("unit") else None
    for sl in reg["slots"]:
        sl.pop("_busy_cache", None)
    reclaim_vram = reclaim_ram = 0.0
    if self_state and self_state["busy"]:
        reclaim_vram = float(self_state["vram_gib"] or 0)
        reclaim_ram = float(self_state["ram_gib"] or 0)
    if extra_free:
        # 跨引擎切換：舊引擎是另一個服務，切換時會先停掉，它占的量也算回可用
        reclaim_vram += float(extra_free[0] or 0)
        reclaim_ram += float(extra_free[1] or 0)

    reasons, warnings, kv_note = [], [], None
    kv = kv_worst_gib(cfg)
    if cfg and kv is not None:
        if cfg["kv_grow"]:
            kv_note = (f"上下文 {cfg['max_context']:,}×{cfg['parallel']}、KV {cfg['kv']} "
                       f"理論要 {kv} GiB，但有 --kv-grow，會向 expert cache 借、不另外預留")
        else:
            frac = min(1.0, max(0.0, float(cfg.get("kv_ram_frac") or 0)))
            need_vram += kv * (1 - frac)
            need_ram += kv * frac
            kv_note = (f"上下文 {cfg['max_context']:,}×{cfg['parallel']}、KV {cfg['kv']} "
                       f"要先預留 {kv} GiB（沒有 --kv-grow）")
            if cfg.get("disk_mode"):
                kv_note += "；用硬碟執行：權重以檔案映射載入，不算進准入，只算 KV、計算緩衝與放進 GPU 的層"

    if mm == "discrete" and not any(g["total_gib"] > 0 for g in p["gpus"]):
        # 沒有 GPU 的機器（例：只用 CPU 的 Windows），或只有讀不到顯存的內建顯示晶片：
        # 權重與 KV 全在系統記憶體，照顯存算的話永遠載不進去
        need_ram += need_vram
        need_vram = 0.0

    detail = {}
    if mm == "unified_single":
        free = round(p["unified"]["free_gib"] + max(reclaim_vram, reclaim_ram), 1)
        need = need_vram + need_ram if need_ram else need_vram
        worst = round(free - need, 1)
        detail["unified"] = {"total": p["unified"]["total_gib"], "free": free,
                             "need": round(need, 1), "worst": worst, "floor": fl["ram"]}
        lim = p["unified"].get("gpu_limit_gib")
        if lim and need_vram > lim:
            reasons.append(f"超過 GPU 能用的上限：這顆要約 {need_vram:.0f} GiB，這台 GPU 最多只能用 {lim:.0f} GiB"
                           + GPU_LIMIT_TIP)
        if need and worst < fl["ram"] and SOFT_FLOOR and worst >= HARD_MIN_GIB:
            warnings.append(soft_note(worst, fl["ram"]))
        elif need and worst < fl["ram"]:
            reasons.append(
                f"記憶體不夠：需要約 {need:.0f} GiB，現在只剩 {free:.0f} GiB，"
                f"載下去會剩 {worst} GiB（低於 {fl['ram'] if not SOFT_FLOOR else HARD_MIN_GIB} GiB）。"
                + ("先關掉一些程式，或換小一點的模型" if SOFT_FLOOR else
                   "這台是統一記憶體，吃爆會把整台拖死，不是只有服務掛掉"))
        elif need and worst < fl["ram"] + 4:
            warnings.append(f"可以載，但載完只剩 {worst} GiB，長請求時要留意")
    else:
        vfree = round(p["vram"]["free_gib"] + reclaim_vram, 1)
        rfree = round(p["ram"]["free_gib"] + reclaim_ram, 1)
        wv = round(vfree - need_vram, 1)
        wr = round(rfree - need_ram, 1)
        detail["vram"] = {"total": p["vram"]["total_gib"], "free": vfree,
                          "need": round(need_vram, 1), "worst": wv, "floor": fl["vram"]}
        detail["ram"] = {"total": p["ram"]["total_gib"], "free": rfree,
                         "need": round(need_ram, 1), "worst": wr, "floor": fl["ram"]}
        cards = p["gpus"]
        if mm == "discrete" and len(cards) > 1 and need_vram:
            # 多卡：總量夠不代表每張都夠。模型照卡的大小攤到它用的每張卡，任何一張跌破底線就擋
            share = card_split(need_vram, slot.get("gpu_ids"), cards)
            back = reclaim_cards if reclaim_cards is not None else card_split(reclaim_vram, slot.get("gpu_ids"), cards)
            # 底線是「這個模型總共要留的餘裕」，照卡的大小分到它用的每張卡；每張都留滿一份等於多留好幾倍，
            # 會把本來就跑得好好的跨卡大模型擋掉（中原 2× 48 GB 的 Mistral 128B 實際踩到：重啟被擋）
            floor_c = card_split(fl["vram"], slot.get("gpu_ids"), cards)
            detail["cards"] = []
            for c in cards:
                cid = str(c["id"])
                if cid not in share:
                    continue
                free_c = round(c["free_gib"] + back.get(cid, 0.0), 1)
                worst_c = round(free_c - share[cid], 1)
                detail["cards"].append({"id": cid, "total": c["total_gib"], "free": free_c,
                                        "need": round(share[cid], 1), "worst": worst_c, "floor": round(floor_c[cid], 2)})
                if worst_c < floor_c[cid]:
                    reasons.append(
                        f"卡 {cid} 顯存不足：這張要放約 {share[cid]:.0f} GiB，現在只剩 {free_c:.0f} GiB，"
                        f"載下去會剩 {worst_c} GiB（低於這張分到的 {floor_c[cid]:.1f} GiB 底線）")
        elif need_vram and wv < fl["vram"]:
            reasons.append(
                f"顯存不足：需要約 {need_vram:.0f} GiB，現在只剩 {vfree:.0f} GiB，"
                f"載下去會剩 {wv} GiB（低於 {fl['vram']} GiB 底線）")
        if need_ram and wr < fl["ram"] and SOFT_FLOOR and mm != "unified_split" and wr >= HARD_MIN_GIB:
            warnings.append(soft_note(wr, fl["ram"]))
        elif need_ram and wr < fl["ram"]:
            extra = ("，這台曾因為系統記憶體耗盡整台卡死"
                     if mm == "unified_split" else "")
            reasons.append(
                f"系統記憶體不足：需要約 {need_ram:.0f} GiB，現在只剩 {rfree:.0f} GiB，"
                f"載下去會剩 {wr} GiB（低於 {fl['ram']} GiB 底線{extra}）")
        if not reasons and need_ram and wr < fl["ram"] + 4:
            warnings.append(f"可以載，但載完系統記憶體只剩 {wr} GiB，長請求時要留意")

    return {"allow": not reasons, "slot": slot_id, "memory_model": mm,
            "reasons": reasons, "warnings": warnings, "kv_note": kv_note,
            "restart_of_running": bool(reclaim_vram or reclaim_ram),
            "reclaim": {"vram_gib": round(reclaim_vram, 1), "ram_gib": round(reclaim_ram, 1)},
            "pools": detail}


# ---------------------------------------------------------------- 狀態總成

def full_state():
    reg = registry()
    hw = hardware()
    # 先把每個欄位的死活問一遍並快取，VRAM 分攤要用到「同時有哪些在跑」
    for sl in reg["slots"]:
        sl["_busy_cache"] = (unit_state(sl["unit"]) in ("active", "activating")
                             if sl.get("unit") else False)
    before = json.loads(json.dumps(reg["measure"]))
    slots = [slot_state(s, reg, hw) for s in reg["slots"]]
    for sl in reg["slots"]:
        sl.pop("_busy_cache", None)
    # 只把這一輪新撈到的實測值寫回最新的登錄檔。以前整份寫回：這一輪開始後管理者在網頁上存的設定，
    # 會被這份舊的蓋掉（Codex 審查抓到）
    changed = {k: v for k, v in reg["measure"].items() if before.get(k) != v}
    if changed:
        with REG_LOCK:
            cur = registry()
            live = {sl["id"] for sl in cur["slots"]}
            cur["measure"].update({k: v for k, v in changed.items() if k in live})
            save_json(REGISTRY, cur)

    p = pools(reg, hw)
    # 最壞情況：已開著、但 KV 還沒長滿的模型，若長滿還要再吃多少
    extra = sum(s["kv_worst_gib"] for s in slots
                if s["active"] and s["config"] and not s["config"]["kv_grow"]
                and s["kv_worst_gib"])
    if p["memory_model"] == "unified_single":
        p["unified"]["worst_free_gib"] = round(p["unified"]["free_gib"] - extra, 1)
    else:
        p["vram"]["worst_free_gib"] = round(p["vram"]["free_gib"] - extra, 1)

    cpu = (hw or {}).get("cpu") or {}
    return {
        "ts": time.time(),
        "machine": reg["machine"],
        "chip": chip(reg["machine"]),
        "identity": identity_public(),
        "disabled_by_admin": safety_public(),
        # 總覽的「安裝推理引擎」那一步用：只看檔案在不在，不跑 --version（每 15 秒一次太貴）
        "engine": {"llama_server": bool((reg["machine"].get("llama_server")
                                         and os.path.exists(expand(reg["machine"]["llama_server"])))
                                        or llama_globs()),
                   "building": bool(_BUILD.get("thread_alive")) and _BUILD.get("kind") == "llama",
                   "sd_cli": bool(sd_cli_exe(reg)),
                   "sd_building": bool(_BUILD.get("thread_alive")) and _BUILD.get("kind") == "sd",
                   "basalt": (basalt_installed(reg) or {}).get("tag"),
                   **{k: (gate_installed(k, reg) or {}).get("tag") for k in GATE_KINDS}, "mlx_ok": gate_support("mlx", libc=None)["ok"],
                   **{k + "_building": bool(_BUILD.get("thread_alive")) and _BUILD.get("kind") == k for k in SIDE_KINDS},
                   "warn": engine_warnings(reg), "auto_restart": auto_restart_on(reg)},
        "slots": slots,
        "profiles": reg["profiles"],
        "pools": p,
        "cpu": {"load": cpu.get("load"), "cores": cpu.get("cores"),
                "usage": cpu.get("usage") if cpu.get("usage") is not None else cpu_usage(), "temp": cpu.get("temp")},
        "mem_kind": mem_kind(),
        "gpu": {"use": ((hw or {}).get("gpu") or {}).get("use"),
                "temp": ((hw or {}).get("gpu") or {}).get("temp"),
                "power": ((hw or {}).get("gpu") or {}).get("power"),
                "clock": gpu_clock()},
        "disks": (hw or {}).get("disks") or [],
        "nets": (hw or {}).get("nets") or [],
        "temps": temps(),
        "ports": ports(),
        "uptime_sec": (hw or {}).get("uptime"),
        "hw_source": (hw or {}).get("_source"),
        "hw_error": (hw or {}).get("error"),
    }


# ---------------------------------------------------------------- 動作

def do_control(slot_id, action, force=False):
    reg = registry()
    slot = next((s for s in reg["slots"] if s["id"] == slot_id), None)
    if not slot or not slot.get("unit"):
        return 404, {"error": f"沒有這個欄位或它沒有對應的服務：{slot_id}"}
    if action not in ("start", "stop", "restart"):
        return 400, {"error": f"不支援的動作：{action}"}

    if action in ("start", "restart"):
        verdict = admit(slot_id, reg)
        if not verdict["allow"] and not force:
            return 409, {"error": "擋下來了", "admit": verdict}
    if action in ("stop", "restart") and slot.get("critical") and not force:
        return 409, {"error": f"「{slot['role']}」標記為關鍵服務，要動它請明確確認"}

    wd = watchdog_notes().get(slot_id) if action in ("start", "restart") else None
    if wd and wd.get("disabled"):
        sysctl(slot["unit"], "enable", timeout=30)        # 看門狗停掉時取消了開機自啟；使用者明確按啟動才恢復
    if action in ("start", "restart"):
        sysctl(slot["unit"], "reset-failed", timeout=20)   # 崩潰停下來的服務systemd記著失敗，不清掉起不來
    rc, out, err = sysctl(slot["unit"], action)
    if rc == 0 and wd:
        watchdog_clear(slot_id)
    if rc == 0 and action == "stop":
        resume_cancel(slot_id)
    if rc == 0:
        gen_forget(slot_id)                # 重啟過就重新判（GPU 重置後壞掉的引擎，重啟通常就好了）
        if action != "stop":
            crash_clear(slot_id)
    return (200 if rc == 0 else 500), {
        "ok": rc == 0, "unit": slot["unit"], "action": action,
        "message": (err or out or "已送出").strip()[:400],
    }


def do_profile(name, force=False):
    """套用情境：改設定檔再重啟，失敗自動還原回上一版並重啟。"""
    reg = registry()
    prof = reg["profiles"].get(name)
    if not prof:
        return 404, {"error": f"沒有這個情境：{name}"}
    applied, errors = [], []
    for change in prof.get("changes", []):
        slot = next((s for s in reg["slots"] if s["id"] == change["slot"]), None)
        if not slot or not slot.get("config"):
            errors.append(f"{change['slot']} 沒有可改的設定檔")
            continue
        if slot.get("kind") != "strata":
            errors.append(f"{change['slot']} 現在跑的是 llama.cpp，情境裡的參數是給 Strata 的，這一項略過")
            continue
        cfg = load_json(slot["config"], None)
        if cfg is None:
            errors.append(f"讀不到 {slot['config']}")
            continue
        backup = slot["config"] + f".bak-profile-{int(time.time())}"
        save_json(backup, cfg)
        args = list(cfg.get("args") or [])
        for flag, value in (change.get("args") or {}).items():
            if value is None:
                if flag in args:
                    i = args.index(flag)
                    args.pop(i)
                    if i < len(args) and not args[i].startswith("--"):
                        args.pop(i)
            elif value is True:
                if flag not in args:
                    args.append(flag)
            else:
                if flag in args:
                    args[args.index(flag) + 1] = str(value)
                else:
                    args += [flag, str(value)]
        cfg["args"] = args
        for key, value in (change.get("config") or {}).items():
            cfg[key] = value
        save_json(slot["config"], cfg)
        applied.append({"slot": slot["id"], "backup": backup})

    results = []
    for item in applied:
        code, body = do_control(item["slot"], "restart", force=True)
        results.append({"slot": item["slot"], "code": code, **body})
        if code != 200:
            slot = next(s for s in reg["slots"] if s["id"] == item["slot"])
            cfg = load_json(item["backup"], None)
            if cfg is not None:
                save_json(slot["config"], cfg)
                sysctl(slot["unit"], "restart")
            errors.append(f"{item['slot']} 套用失敗，已還原設定並重啟")

    if not errors:
        reg = registry()
        reg["machine"]["profile"] = name
        save_json(REGISTRY, reg)
    return (200 if not errors else 500), {
        "ok": not errors, "profile": name, "applied": results, "errors": errors}



# ---- 情境：網頁上新增、修改、刪除
# 只開放三項：上下文長度、並行數、自動縮輸出上限。引擎的其他參數可能帶檔案路徑（例如記錄檔），
# 從網頁開放等於能寫任意檔案；情境裡原本就有的其他設定原樣保留，不會被網頁的編輯洗掉。
PROFILE_KEY_RX = re.compile(r"[a-z][a-z0-9_-]{0,31}")


@_locked
def save_profile(body):
    reg = registry()
    key = str(body.get("key") or "").strip()
    if key and key not in reg["profiles"]:
        return 404, {"error": f"沒有這個情境：{key}"}
    name = str(body.get("name") or "").strip()
    why = str(body.get("why") or "").strip()
    if not 1 <= len(name) <= 20 or re.search(r"[\x00-\x1f<>]", name):
        return 400, {"error": "情境名稱要 1～20 個字"}
    if len(why) > 200 or re.search(r"[\x00-\x08\x0b-\x1f]", why):
        return 400, {"error": "說明最多 200 字"}
    strata = {sl["id"] for sl in reg["slots"] if sl.get("kind") == "strata"}
    old = {c["slot"]: c for c in (reg["profiles"].get(key) or {}).get("changes", [])}
    changes = []
    if not isinstance(body.get("changes") or [], list):
        return 400, {"error": "changes 要是清單"}
    for ch in body.get("changes") or []:
        if not isinstance(ch, dict):
            return 400, {"error": "changes 的每一項要是物件"}
        sid = str(ch.get("slot") or "")
        if sid not in strata:
            return 400, {"error": f"{sid} 不是 Strata 欄位，情境只能調 Strata 的參數"}
        c = json.loads(json.dumps(old.get(sid) or {"slot": sid}))
        c.setdefault("args", {})
        c.setdefault("config", {})
        for field, lo, hi in (("max_context", 2048, 1048576), ("parallel", 1, 16)):
            v = ch.get(field)
            if v in (None, ""):
                (c["args"].pop("--max-context", None) if field == "max_context" else c["config"].pop("parallel", None))
                continue
            try:
                v = int(v)
            except (TypeError, ValueError):
                return 400, {"error": "上下文長度與並行數要填整數"}
            if not lo <= v <= hi:
                return 400, {"error": f"{'上下文長度' if field == 'max_context' else '並行數'}要在 {lo}～{hi}"}
            if field == "max_context":
                c["args"]["--max-context"] = str(v)
            else:
                c["config"]["parallel"] = v
        fm = ch.get("fit_max_tokens")
        if fm is None:
            c["config"].pop("fit_max_tokens", None)
        else:
            c["config"]["fit_max_tokens"] = bool(fm)
        if not c["args"]:
            c.pop("args")
        if not c["config"]:
            c.pop("config")
        if len(c) > 1:
            changes.append(c)
    if not changes:
        return 400, {"error": "至少要調一個欄位的一項參數，否則這個情境套用了也沒有作用"}
    if not key:
        base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        base = base if PROFILE_KEY_RX.fullmatch(base or "") else "profile"
        key = base if base not in reg["profiles"] else next(f"{base}{i}" for i in range(2, 999) if f"{base}{i}" not in reg["profiles"])
    reg["profiles"][key] = {"name": name, "why": why, "changes": changes}
    save_json(REGISTRY, reg)
    return 200, {"ok": True, "key": key, "profile": reg["profiles"][key]}


@_locked
def delete_profile(key):
    reg = registry()
    if key not in reg["profiles"]:
        return 404, {"error": f"沒有這個情境：{key}"}
    reg["profiles"].pop(key)
    if reg["machine"].get("profile") == key:
        reg["machine"].pop("profile")      # 正在用的情境被刪了：服務照原本的設定跑，只是不再標示情境名稱
    save_json(REGISTRY, reg)
    return 200, {"ok": True}


# ---- 在網頁上安裝推理引擎（llama.cpp、stable-diffusion.cpp）
# Linux 在這台編譯（CUDA／ROCm 版本跟著這台的驅動走）：系統套件（git、cmake、編譯器、CUDA／ROCm）要 sudo，網頁不代裝，
# 只檢查並列出要請 IT 裝什麼；其餘（下載原始碼、設定、編譯）由代理在背景做，可以看進度、可以取消。
# macOS／Windows 裝官方預編譯版，核對官方公布的 sha256。版本一律釘在官方最新的正式版編號。
# 兩種引擎共用一把鎖：同時編兩個會把系統記憶體吃光。
LLAMA_REPO = "https://github.com/ggml-org/llama.cpp"
SD_REPO = "https://github.com/leejet/stable-diffusion.cpp"
BUILD_FILE = os.path.join(STATE_DIR, "llama-build.json")
ENGINES = {
    "llama": {"name": "llama.cpp", "repo": LLAMA_REPO, "file": BUILD_FILE, "tag_rx": r"b(\d+)", "glob": "refs/tags/b*",
              "dir": "llama.cpp-{}", "target": "llama-server", "submodules": False, "extra": ["-DLLAMA_CURL=OFF"],
              "cuda": "-DGGML_CUDA=ON", "hip": "-DGGML_HIP=ON", "hip_targets": "AMDGPU_TARGETS", "vulkan": "-DGGML_VULKAN=ON",
              "gh": "/repos/ggml-org/llama.cpp/releases?per_page=10"},
    # stable-diffusion.cpp 的正式版標籤是 master-<編號>-<commit 前七碼>；ggml 等是 git 子模組，要一起抓
    "sd": {"name": "stable-diffusion.cpp", "repo": SD_REPO, "file": os.path.join(STATE_DIR, "sd-build.json"),
           "tag_rx": r"master-(\d+)-[0-9a-f]+", "glob": "refs/tags/master-*", "dir": "stable-diffusion.cpp-{}",
           "target": "sd-cli", "submodules": True, "extra": [],
           "cuda": "-DSD_CUDA=ON", "hip": "-DSD_HIPBLAS=ON", "hip_targets": "GPU_TARGETS", "vulkan": "-DSD_VULKAN=ON",
           "gh": "/repos/leejet/stable-diffusion.cpp/releases?per_page=10"},
}
_BUILD = {"proc": None, "cancel": False, "kind": None}
_BUILD_LOCK = threading.Lock()


def _nvcc():
    return shutil.which("nvcc") or next((p for p in ("/usr/local/cuda/bin/nvcc",) if os.access(p, os.X_OK)), None)


def _hipcc():
    return shutil.which("hipcc") or next((p for p in ("/opt/rocm/bin/hipcc",) if os.access(p, os.X_OK)), None)


def cuda_arch(nvcc):
    """要編給哪個 CUDA 架構：顯示卡的運算能力；編譯器不認得（例：CUDA 12.4 碰上 sm_120）就退到它支援的最高架構，
    執行時由驅動即時轉換（中原 2× RTX PRO 5000 就是這樣跑的）。"""
    rc, out, _ = sh(["nvidia-smi", "--query-gpu=compute_cap", "--format=csv,noheader"], timeout=15)
    caps = sorted({int(x.strip().replace(".", "")) for x in out.splitlines() if re.fullmatch(r"\d+\.\d+", x.strip())}) if rc == 0 else []
    _, o2, _ = sh([nvcc, "--list-gpu-arch"], timeout=15)
    known = sorted({int(m) for m in re.findall(r"compute_(\d+)", o2)})
    if not caps:
        return "native", "讀不到顯示卡的運算能力，交給編譯器自己偵測"
    want = caps[-1]
    if not known or want in known:
        return ";".join(str(c) for c in caps), f"照顯示卡編：sm_{want}"
    best = max((k for k in known if k <= want), default=None)
    if best is None:
        return "native", "編譯器太舊，交給它自己偵測"
    return str(best), f"這版 CUDA 編譯器不認得 sm_{want}，改編 sm_{best}，執行時由驅動即時轉換（第一次載入會慢一點）"


def cuda_host_gcc(nvcc, cxx=None):
    """nvcc 綁的 GCC 跟這次要用的 C++ 編譯器不同版（或根本是 clang）時，回 (gcc-N, g++-N, N, 系統版本或 "clang")，
    整個專案改用 GCC N 編；同版或查不出來回 None。找不到 gcc-N／g++-N 時前兩個是 None，讓畫面說要裝什麼。
    CMake 會把 nvcc 那一版的函式庫目錄（/usr/lib/gcc/<平台>/N）放進連結參數，C++ 檔卻用系統的新版 g++（或 clang++）編，
    連結時就配到舊版 libstdc++。Ubuntu 26.04 的 nvidia-cuda-toolkit 12.4 綁 gcc-13、系統預設 gcc-15，
    sd-cli 連結失敗缺 __cxa_call_terminate（2× RTX PRO 5000 實機踩到）。版本從 cicc 的 --gnu_version 讀。
    cxx 要傳 build_prereqs 實際選到的編譯器：只有 clang++ 的機器也要對齊，不能因為找不到 c++ 就跳過。"""
    with tempfile.TemporaryDirectory() as d:
        src = os.path.join(d, "probe.cu")
        with open(src, "w", encoding="utf-8") as fh:
            fh.write("int main(){}\n")
        _, out, err = sh([nvcc, "--dryrun", "-c", src, "-o", os.path.join(d, "probe.o")], timeout=30)
    m = re.search(r"--gnu_version=(\d+)", out + "\n" + err)
    cxx = cxx or shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
    if not m or not cxx:
        return None
    want = int(m.group(1)) // 10000
    _, ver, _ = sh([cxx, "--version"], timeout=15)
    if "clang" in ver.lower():
        have = "clang"
    else:
        _, v, _ = sh([cxx, "-dumpversion"], timeout=15)
        mv = re.match(r"\d+", v.strip())
        if not mv:
            return None
        have = int(mv.group())
        if have == want:
            return None
    cc, cpp = shutil.which(f"gcc-{want}"), shutil.which(f"g++-{want}")
    return (cc, cpp, want, have) if cc and cpp else (None, None, want, have)

VULKAN_APT = "libvulkan-dev glslc spirv-headers"


def _vulkan_ready():
    """編 Vulkan 版要的東西：著色器編譯器 glslc、Vulkan 標頭（libvulkan-dev）與 SPIRV-Headers 的 CMake 設定檔（spirv-headers）。"""
    return (bool(shutil.which("glslc"))
            and any(os.path.exists(p) for p in ("/usr/include/vulkan/vulkan.h", "/usr/local/include/vulkan/vulkan.h"))
            and any(glob.glob(p) for p in ("/usr/share/cmake/SPIRV-Headers/SPIRV-HeadersConfig.cmake",
                                           "/usr/lib/*/cmake/SPIRV-Headers/SPIRV-HeadersConfig.cmake",
                                           "/usr/local/share/cmake/SPIRV-Headers/SPIRV-HeadersConfig.cmake")))


def build_prereqs(kind="llama", compiling=False):
    """裝這個引擎要什麼。compiling：Linux 確定要在這台編譯（官方預編譯版不適用或試算失敗），只看編譯要的。"""
    eng = ENGINES[kind]
    chain = None if compiling else prebuilt_chain(kind)
    if chain:
        variant, _, why = chain[0]
        notes = [f"這台是 {dict(darwin='macOS', windows='Windows').get(OS, 'Linux')}，下載云碩驗證過的 {eng['name']} 預編譯版（官方原檔）：{why}。"
                 "下載後核對 sha256，對不上就不裝"]
        if OS == "linux":
            notes.append("裝好會用這台的顯示卡實際算一次；官方版在這台不能用時，自動改成在這台編譯（約 10～30 分鐘）")
        if len(chain) > 1:
            notes.append("拿不到時依序改用：" + " → ".join(v for v, _, _ in chain[1:]))
        return {"mode": "prebuilt", "tools": {}, "missing": [], "apt": "", "backend": variant or "none", "flags": [], "env": {},
                "notes": notes, "jobs": 0}
    cxx = shutil.which("c++") or shutil.which("g++") or shutil.which("clang++")
    tools = {"git": bool(shutil.which("git")), "cmake": bool(shutil.which("cmake")), "C++ 編譯器": bool(cxx)}
    apt = {"git": "git", "cmake": "cmake", "C++ 編譯器": "build-essential"}
    missing = [apt[k] for k, ok in tools.items() if not ok]
    notes, backend, flags, env = [], "cpu", [], {}
    want = accel()
    if gpu_override() == "cpu":
        notes.append("這台的設定指定只用CPU，編成只用CPU的版本")
    elif OS == "darwin":
        apt = {"git": "xcode-select --install", "cmake": "brew install cmake", "C++ 編譯器": "xcode-select --install"}
        missing = list(dict.fromkeys(apt[k] for k, ok in tools.items() if not ok))
        backend, flags = "metal", ["-DGGML_METAL=ON"]
        notes.append("官方給Intel Mac的版本只用CPU；你指定了顯示卡，所以在這台編一份用Metal加速的（約10～30分鐘）")
    elif want == "vulkan":
        if _vulkan_ready():
            backend, flags = "vulkan", [eng["vulkan"]]
            notes.append("你指定用Vulkan加速，編成Vulkan版")
        else:
            notes.append(f"你指定用Vulkan加速，但這台沒有Vulkan開發套件，會編成只用CPU。請先執行：sudo apt install {VULKAN_APT}")
    elif want == "cuda" or has_nvidia():
        nv = _nvcc()
        if nv:
            arch, why = cuda_arch(nv)
            backend, flags, env = "cuda", [eng["cuda"], f"-DCMAKE_CUDA_ARCHITECTURES={arch}"], {"PATH": os.path.dirname(nv) + ":" + os.environ.get("PATH", "")}
            notes.append(why)
            host = cuda_host_gcc(nv, cxx)
            if host:
                sysc = f"GCC {host[3]}" if isinstance(host[3], int) else "clang"
            if host and host[0]:
                flags += [f"-DCMAKE_C_COMPILER={host[0]}", f"-DCMAKE_CXX_COMPILER={host[1]}"]
                notes.append(f"CUDA 編譯器搭配 GCC {host[2]}，這台預設的 C++ 編譯器是 {sysc}：整個專案改用 GCC {host[2]} 編，連結時才不會混到兩版的 C++ 函式庫")
            elif host:
                notes.append(f"CUDA 編譯器搭配 GCC {host[2]}，這台預設的 C++ 編譯器是 {sysc}，但找不到 gcc-{host[2]}／g++-{host[2]}，"
                             f"連結可能失敗。請 IT 安裝：sudo apt install gcc-{host[2]} g++-{host[2]}")
        else:
            notes.append("有 NVIDIA 顯示卡但沒有 CUDA 編譯器（nvcc），會編成只用 CPU。要用 GPU 請 IT 安裝 CUDA Toolkit（nvidia-cuda-toolkit 或 NVIDIA 官方套件）")
    elif probe_amd_sysfs():
        hc = _hipcc()
        if hc:
            _, ri, _ = sh(["rocminfo"], timeout=30)
            gfx = sorted(set(re.findall(r"Name:\s+(gfx\w+)", ri)))
            # hipcc 常是 /usr/bin/hipcc → /etc/alternatives → /opt/rocm-x.y/bin/hipcc 的符號連結：要追到底才找得到 ROCm 根目錄
            # （.27 實際踩到：照 /usr/bin 推成 /usr，HIPCXX=/usr/llvm/bin/clang 不存在，cmake 設定就失敗）
            rocm = os.path.dirname(os.path.dirname(os.path.realpath(hc)))
            backend = "hip"
            flags = [eng["hip"]] + ([f"-D{eng['hip_targets']}={';'.join(gfx)}"] if gfx else [])
            env = {"HIPCXX": os.path.join(rocm, "llvm/bin/clang"), "HIP_PATH": rocm}
            notes.append(f"用 ROCm 編，目標 {', '.join(gfx) or '自動偵測'}")
        elif _vulkan_ready():
            backend, flags = "vulkan", [eng["vulkan"]]
            notes.append("有 AMD 顯示卡但沒有 ROCm（hipcc），改用 Vulkan 編（比 ROCm 慢一些）。要更快請 IT 安裝 ROCm")
        else:
            notes.append("有 AMD 顯示卡但沒有 ROCm（hipcc），會編成只用 CPU。要用 GPU 請 IT 安裝 ROCm，"
                         f"或安裝 Vulkan 開發套件改用 Vulkan：sudo apt install {VULKAN_APT}")
    elif probe_intel_sysfs():
        if _vulkan_ready():
            backend, flags = "vulkan", [eng["vulkan"]]
            notes.append("Intel 顯示卡，用 Vulkan 編")
        else:
            notes.append("有 Intel 顯示卡但沒有 Vulkan 開發套件，會編成只用 CPU。要用 GPU 請 IT 執行："
                         f"sudo apt install {VULKAN_APT} mesa-vulkan-drivers")
    else:
        notes.append("沒有偵測到 GPU，編成只用 CPU")
    install = " && ".join(missing) if OS == "darwin" else "sudo apt install " + " ".join(missing)
    return {"tools": tools, "missing": missing, "apt": install if missing else "",
            "backend": backend, "flags": flags, "env": env, "notes": notes, "jobs": max(1, (os.cpu_count() or 2) // 2)}


def build_progress(kind="llama"):
    """編譯進度（輪詢用，便宜）：工作狀態與記錄最後 40 行。代理重啟過的話，標成中斷。"""
    st = load_json(ENGINES[kind]["file"], {}) or {}
    mine = _BUILD.get("thread_alive") and _BUILD.get("kind") == kind
    if st.get("state") == "running" and not mine:
        st.update(state="interrupted", error="代理重啟過，編譯中斷；再按一次會接著下載好的原始碼繼續")
    log = st.get("log")
    return {"job": st, "running": bool(mine), "other": (_BUILD.get("kind") if _BUILD.get("thread_alive") and not mine else None),
            "log_tail": tail_lines(log, 40) if log and os.path.exists(log) else []}


def build_status(kind="llama"):
    """打開編譯視窗時看一次：工具齊不齊、會用哪種加速、已經有哪些編好的執行檔。"""
    pre = build_prereqs(kind)
    now = "cpu" if gpu_override() == "cpu" else accel() or "auto"
    return {**build_progress(kind), "accel": now, "accels": accel_choices() if kind == "llama" else [], "prereqs": {k: v for k, v in pre.items() if k != "env"},
            "installed": llama_candidates() if kind == "llama" else sd_candidates()}


def _build_run(st, pre, log, kind="llama"):
    eng = ENGINES[kind]

    def step(phase, argv, cwd=None, timeout=7200):
        st["phase"] = phase
        save_json(eng["file"], st)
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(f"\n===== {phase} =====\n")
            fh.flush()
            proc = subprocess.Popen(own_scope([str(a) for a in argv]), cwd=cwd, stdout=fh, stderr=subprocess.STDOUT,
                                    env={**os.environ, **pre["env"]}, start_new_session=True)
            with _BUILD_LOCK:
                _BUILD["proc"] = proc
            try:
                rc = proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                rc = -9
            with _BUILD_LOCK:
                _BUILD["proc"] = None
        if _BUILD["cancel"]:
            raise RuntimeError("已取消")
        if rc != 0:
            raise RuntimeError(f"{phase}失敗（結束碼 {rc}），請看下面的記錄")

    dest = st["dest"]
    sub = ["--recurse-submodules", "--shallow-submodules"] if eng["submodules"] else []
    try:
        if not os.path.isdir(os.path.join(dest, ".git")):
            # 有 GitHub 加速字首就經它下載；commit 編號是直接問官方 repo 拿的，下載完照樣核對，對不上就不編譯
            src = (registry()["machine"].get("github_proxy") or "") + eng["repo"]
            step("下載原始碼", ["git", "clone", "--depth", "1", *sub, "--branch", st["tag"], src, dest])
        else:
            # 資料夾已經在（上次中斷）：先還原成乾淨的那一版，被改過的檔案與舊的 build 一律清掉，再核對 commit
            step("還原原始碼", ["git", "-C", dest, "reset", "--hard", "--quiet", st["commit"]])
            step("清掉舊檔", ["git", "-C", dest, "clean", "-xfdq"])
            if eng["submodules"]:
                step("還原子模組", ["git", "-C", dest, "submodule", "update", "--init", "--recursive", "--depth", "1", "--force"])
        # 編譯之前核對原始碼就是官方那個版本：資料夾早就存在（上次中斷、或別人放的）時也一樣要對得上
        rc, head, _ = sh(["git", "-C", dest, "rev-parse", "HEAD"], timeout=30)
        if rc != 0 or head.strip() != st["commit"]:
            raise RuntimeError(f"{dest} 的原始碼跟官方 {st['tag']} 對不上，不編譯。請把這個資料夾移走再按一次")
        # 只抓一個 commit 時 llama.cpp 會把自己算成第 1 版，網頁介面檔就抓到不相符的最新版、驗證失敗而編不下去
        number = [f"-DLLAMA_BUILD_NUMBER={st['tag'].lstrip('b')}"] if kind == "llama" else []
        step("設定", ["cmake", "-S", dest, "-B", os.path.join(dest, "build"), "-DCMAKE_BUILD_TYPE=Release",
                      *eng["extra"], *number, *pre["flags"]])
        step("編譯", ["cmake", "--build", os.path.join(dest, "build"), "--config", "Release", "-j", pre["jobs"],
                      "--target", eng["target"]])
        exe = os.path.join(dest, "build", "bin", eng["target"])
        rc, out, err = sh([exe, "--version"] if kind == "llama" else [exe, "--help"], timeout=30)
        if rc != 0:
            raise RuntimeError(f"編好了但跑不起來（{'--version' if kind == 'llama' else '--help'} 失敗），可能缺 GPU 函式庫")
        st.update(state="done", phase="完成", exe=exe)
        if kind == "llama":
            try:
                engine_pack_make(exe, st["tag"])     # 打包給同機型的機器，不必每台都編
            except (OSError, tarfile.TarError) as ex:
                with open(log, "a", encoding="utf-8") as fh:
                    fh.write(f"打包給同機型的機器時出錯（這台照常能用）：{ex}\n")
    except Exception as ex:  # noqa: BLE001
        st.update(state="cancelled" if _BUILD["cancel"] else "failed", error=str(ex)[:300])
    st["ended"] = time.time()
    save_json(eng["file"], st)
    with _BUILD_LOCK:
        _BUILD["thread_alive"] = False


# ---- Windows：推理引擎要的系統元件與看得懂的錯誤
# llama.cpp／stable-diffusion.cpp的Windows版要Visual C++執行階段（CPU版另外要OpenMP的vcomp140.dll）。
# 新裝的Windows常常沒有，引擎直接起不來（結束碼0xC0000135，沒有任何訊息）。一鍵安裝的軟體都自己帶著：
# 桌面版把這幾個檔放在payload/runtime/（建置時從建置機的System32抄，微軟允許隨程式散布），這裡在系統沒有時補進引擎資料夾。
WIN_CRT = ("vcruntime140.dll", "vcruntime140_1.dll", "msvcp140.dll", "msvcp140_1.dll", "msvcp140_2.dll",
           "msvcp140_atomic_wait.dll", "msvcp140_codecvt_ids.dll", "concrt140.dll", "vcomp140.dll")


def win_crt_dirs():
    """內附的執行階段檔可能放在哪：桌面版的payload/runtime/，以及內附Python自己的資料夾（有vcruntime140）。"""
    py = os.path.dirname(os.path.abspath(sys.executable))
    return [os.path.join(os.path.dirname(py), "runtime"), py]


def win_crt_fill(folder, system=None, sources=None):
    """系統（System32）沒有的執行階段檔，從內附的那份補進引擎資料夾。系統有的不動（系統那份比較新）。回補了哪些檔。"""
    if OS != "windows" and system is None:
        return []
    system = system or os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
    added = []
    for name in WIN_CRT:
        if os.path.exists(os.path.join(system, name)) or os.path.exists(os.path.join(folder, name)):
            continue
        src = next((os.path.join(d, name) for d in (sources or win_crt_dirs()) if os.path.isfile(os.path.join(d, name))), None)
        if src:
            try:
                shutil.copy2(src, os.path.join(folder, name))
                added.append(name)
            except OSError:
                pass
    return added


# Windows的結束碼與錯誤碼翻成人話（引擎起不來時畫面上只有一個數字，使用者不知道要裝什麼）
WIN_EXIT = {
    0xC0000135: "缺少系統元件（Visual C++執行階段或顯示卡驅動附的DLL）。xConsole會自動補Visual C++執行階段；"
                "還是不行的話，多半是顯示卡驅動沒裝好，請到顯示卡廠商網站裝最新驅動",
    0xC0000139: "系統元件的版本太舊（找不到需要的函式）。請執行Windows Update，並更新顯示卡驅動",
    0xC000001D: "這顆CPU不支援引擎用到的指令集。請到「模型 → 推理引擎」改裝CPU相容版",
    0xC0000005: "引擎啟動時記憶體存取錯誤，多半是顯示卡驅動太舊。請更新顯示卡驅動後再試",
}


def win_exit_hint(rc):
    if rc is None or OS != "windows":
        return None
    return WIN_EXIT.get(rc & 0xFFFFFFFF)


def win_block_hint(ex):
    """被Windows的應用程式控制擋下（智慧型應用程式控制4551、群組原則1260）：講清楚是誰擋、現在能怎麼做。
    不叫人去裝不存在的東西：xConsole目前下載的是開源專案的官方引擎，沒有簽章版可以改裝。"""
    code = getattr(ex, "winerror", None)
    if code in (225, 226):
        return ("推理引擎被防毒軟體擋下或隔離了。請到防毒軟體的「保護歷程記錄」還原這個檔案並設成允許，再更新一次推理引擎；"
                "公司或學校的電腦請先問資訊人員")
    if code in (4551, 1260):
        return ("被Windows的「智慧型應用程式控制」擋下：它只讓有數位簽章的程式執行，這個推理引擎是開源專案的官方版，沒有簽章，"
                "所以在開著這項功能的電腦上目前無法執行。云碩正在改為提供簽章過的引擎；在那之前，要用就只能到"
                "「Windows安全性 → 應用程式與瀏覽器控制」關閉智慧型應用程式控制（關掉之後要重灌Windows才能再打開，"
                "公司或學校的電腦請先問資訊人員）")
    return None


def explain_oserror(ex):
    return win_block_hint(ex) or str(ex)


# ---- 裝官方預編譯版（不必裝編譯工具）：macOS、Windows，以及實測過的 Linux 機型；其他 Linux 在這台編譯（CUDA／ROCm 版本跟著這台的驅動走）
GH_API = os.environ.get("XCONSOLE_GH_API", "https://api.github.com")      # 測試時指到本機假站


# 每種引擎會用到的預編譯版：(變體, 執行階段檔名或 None)。CUDA 只定大版本（13.x），官方換小版本照樣認得；檔名裡的 {tag} 換成那一版的版本號。
# 云碩的固定版本清單（agent/engines.json）就是照這份備齊每一種
PREBUILT_ALL = {
    "llama": [("win-cuda-13.x-x64", "cudart-llama-bin-win-cuda-13.x-x64.zip"),
              ("win-cuda-12.x-x64", "cudart-llama-bin-win-cuda-12.x-x64.zip"),
              ("win-vulkan-x64", None), ("win-cpu-x64", None),
              ("win-cuda-13.x-arm64", "cudart-llama-bin-win-cuda-13.x-arm64.zip"),
              ("win-vulkan-arm64", None), ("win-cpu-arm64", None),
              ("macos-arm64", None), ("macos-x64", None),
              ("ubuntu-cuda-13.x-arm64", "cudart-llama-{tag}-bin-ubuntu-cuda-13.x-arm64.tar.gz")],
    "sd": [("macos-arm64", None), ("win-cuda12-x64", "cudart-sd-bin-win-cu12-x64.zip"),
           ("win-vulkan-x64", None), ("win-cpu-x64", None)],
}


# Linux 只有在實測過的顯示卡架構才用官方版。官方檔沒編進去的架構（例：Jetson AGX Thor 的 sm_110）照樣認得到顯示卡、
# 載得進模型，到第一次運算才失敗，所以新增架構之前要先實機跑過。
LINUX_CUDA_CAPS = {"12.1"}          # sm_121：DGX Spark（GB10）
LINUX_CUDA_DRIVER = 580             # CUDA 13 要的最低驅動
LINUX_CUDA_GLIBC = (2, 38)          # 官方在 Ubuntu 24.04 編，更舊的系統載不進來


def linux_prebuilt_chain(kind):
    """Linux 可以用的官方預編譯版；不適用回 None（在這台編譯）。"""
    import platform
    ov = gpu_override()
    if kind != "llama" or platform_machine() not in ("arm64", "aarch64") or ov == "cpu" or accel() == "vulkan" \
            or (isinstance(ov, dict) and ov.get("vendor") != "nvidia"):
        return None
    glibc = re.match(r"(\d+)\.(\d+)", platform.libc_ver()[1])
    if glibc and tuple(map(int, glibc.groups())) < LINUX_CUDA_GLIBC:
        return None
    rc, out, _ = sh(["nvidia-smi", "--query-gpu=compute_cap,driver_version", "--format=csv,noheader"], timeout=15)
    cards = [re.fullmatch(r"(\d+\.\d+), *(\d+)[\d.]*", ln.strip()) for ln in out.splitlines() if ln.strip()] if rc == 0 else []
    if not cards or not all(m and m.group(1) in LINUX_CUDA_CAPS and int(m.group(2)) >= LINUX_CUDA_DRIVER for m in cards):
        return None
    variant = "ubuntu-cuda-13.x-arm64"
    return [(variant, dict(PREBUILT_ALL[kind])[variant],
             f"NVIDIA 顯示卡（sm_{cards[0].group(1).replace('.', '')}），用 CUDA 13（驅動 {cards[0].group(2)}）")]


def prebuilt_chain(kind="llama"):
    """這台依序可以裝的預編譯版：[(變體, 執行階段檔名或 None, 給人看的理由)…]，越前面越快，前面的拿不到就退到下一個。
    Linux 沒有實測過的版本時回 None（在這台編譯）；這台沒有任何官方版本時回 [(None, None, 理由)]。"""
    arm = platform_machine() in ("arm64", "aarch64")
    extra = dict(PREBUILT_ALL[kind])
    if OS == "darwin":
        if kind == "sd" and not arm:
            return [(None, None, "Intel Mac 沒有官方預編譯版")]
        if not arm and isinstance(gpu_override(), dict):
            return None                           # 官方的Intel Mac版沒有顯示卡加速，指定了顯示卡就在這台編一份有Metal的
        return [("macos-arm64", None, "Apple Silicon，用 Metal 加速")] if arm else [("macos-x64", None, "Intel Mac，只用 CPU")]
    if OS != "windows":
        return linux_prebuilt_chain(kind)
    if kind == "sd" and arm:
        return [(None, None, "Windows on ARM 沒有官方預編譯版，畫圖與影片請改用內建 ComfyUI")]
    a = "arm64" if arm else "x64"
    cpu = (f"win-cpu-{a}", None, "只用 CPU")
    vulkan = (f"win-vulkan-{a}", None, "用 Vulkan 加速")
    ov = gpu_override()
    if ov == "cpu":
        return [(cpu[0], None, "這台的設定指定不用 GPU，只用 CPU")]
    want = accel()
    if want == "vulkan":
        return [(vulkan[0], None, "你指定用Vulkan加速")]
    if want != "cuda" and isinstance(ov, dict) and ov.get("vendor") in ("amd", "intel"):
        return [(vulkan[0], None, f"這台的設定指定 {ov['name']}，用 Vulkan 加速"), cpu]
    if want == "cuda" or (isinstance(ov, dict) and ov.get("vendor") == "nvidia") or has_nvidia():   # 偵測失敗時，手動指定 NVIDIA 也要裝 CUDA 版
        if kind == "sd":
            cuda = [("win-cuda12-x64", extra["win-cuda12-x64"], "NVIDIA 顯示卡，用 CUDA 12")]
        else:
            _, out, _ = sh(["nvidia-smi", "--query-gpu=driver_version", "--format=csv,noheader"], timeout=15)
            m = re.match(r"(\d+)", out.strip())
            drv = int(m.group(1)) if m else 0
            majors = (["13"] if drv >= 580 or arm else []) + ([] if arm else ["12"])   # CUDA 13 要 580 版以上的驅動
            cuda = [(f"win-cuda-{cu}.x-{a}", extra[f"win-cuda-{cu}.x-{a}"], f"NVIDIA 顯示卡，用 CUDA {cu}（驅動 {drv or '未知'}）")
                    for cu in majors]
        if want == "cuda":
            return [(v, x, why.replace("NVIDIA 顯示卡，用", "你指定用")) for v, x, why in cuda]
        return cuda + [(vulkan[0], None, "NVIDIA 顯示卡，用 Vulkan 加速"), cpu]
    if probe_win_adapters():
        return [(vulkan[0], None, "AMD／Intel 顯示卡，用 Vulkan 加速"), cpu]
    preferred = cpu_preferred()
    return [(cpu[0], None, f"{preferred['name']}：{preferred['why']}" if preferred else "沒有偵測到 GPU，只用 CPU")]


def prebuilt_variant(kind="llama"):
    """這台最該裝的那一版：(變體, 執行階段檔名或 None, 理由)；在這台編譯的回 None。"""
    chain = prebuilt_chain(kind)
    return chain[0] if chain else None


def move_dir(src, dest, tries=15):
    """把解好的資料夾搬到最終位置。Windows 上防毒軟體會在剛解壓的執行檔上掃描幾秒、暫時鎖住資料夾，
    直接改名會 WinError 5（存取被拒）：等一下重試，還是不行就改用複製（HP 實機遇到）。"""
    for i in range(tries):
        try:
            os.replace(src, dest)
            return
        except PermissionError:
            if OS != "windows":
                raise
            time.sleep(1)
    shutil.copytree(src, dest)
    shutil.rmtree(src, ignore_errors=True)


def _gh_json(path):
    """問 GitHub API。不帶權杖一小時只能問 60 次（以對外 IP 計，公司共用一個出口時很快用完）；
    放了 ~/.xconsole/github-token（權限 600，只放唯讀的公開權杖）就帶上，一小時 5,000 次。權杖只送給 GH_API 這一台。"""
    h = {"User-Agent": "xconsole-agent", "Accept": "application/vnd.github+json"}
    tok = (load_text(os.path.join(STATE_DIR, "github-token")) or "").strip()
    if re.fullmatch(r"[\x21-\x7e]{20,4096}", tok):   # 可見字元、不含空白與換行（不能被拿來多塞一個標頭）；GitHub 權杖格式會變，不鎖死字元集
        h["Authorization"] = "Bearer " + tok
    req = urllib.request.Request(GH_API + path, headers=h)
    for i in range(3):                    # GitHub 偶爾回 502／503／504（版本清單很大時常見）：等一下再問，最多三次
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as ex:
            if ex.code in (502, 503, 504) and i < 2:
                time.sleep(3 * (i + 1))
                continue
            _gh_limit_error(ex, h)
            raise


def _gh_limit_error(ex, h):
    """次數用完就換成講人話的錯誤；其他錯誤照原樣往上丟。"""
    lim, reset = ex.headers.get("X-RateLimit-Limit"), ex.headers.get("X-RateLimit-Reset")
    if ex.code in (403, 429) and ex.headers.get("X-RateLimit-Remaining") == "0":
        when = time.strftime("%H:%M", time.localtime(int(reset))) if (reset or "").isdigit() else "一小時內"
        tk = "有帶權杖" if "Authorization" in h else "沒有帶權杖"
        raise OSError(f"GitHub 一小時的查詢次數用完了（上限 {lim} 次、{tk}，{when} 後恢復）") from ex


def pick_release(releases, variant, extra, kind="llama"):
    """最新一版正式版裡有這個變體的：回 (版本, 主檔 asset, 執行階段 asset 或 None)。每個檔都要有官方 sha256。
    llama.cpp：bNNNN、llama-bNNNN-bin-<變體>；stable-diffusion.cpp：master-NNN-<commit>、sd-master-<commit>-bin-<變體>.zip
    （macOS 的檔名帶系統版本，例 Darwin-macOS-26.6.2-arm64）。"""
    ext = ".zip" if variant.startswith("win-") or kind == "sd" else ".tar.gz"
    for rel in releases:
        tag = rel.get("tag_name") or ""
        m = re.fullmatch(r"master-\d+-([0-9a-f]+)" if kind == "sd" else r"b\d+", tag)
        if rel.get("draft") or not m:
            continue
        assets = {a["name"]: a for a in rel.get("assets") or [] if str(a.get("digest") or "").startswith("sha256:")}
        if kind == "sd":
            want = r"Darwin-macOS-[\d.]+-arm64" if variant == "macos-arm64" else re.escape(variant)
            main_a = next((a for n, a in assets.items() if re.fullmatch(rf"sd-master-{m.group(1)}-bin-{want}\.zip", n)), None)
        elif ".x-" in variant:
            # win-cuda-13.x-x64：同一大版本挑小版本最大的，執行階段檔要同一個小版本
            pat = re.escape(f"llama-{tag}-bin-{variant}{ext}").replace(r"\.x\-", r"\.(\d+)\-")
            found = sorted(((int(mm.group(1)), n) for n in assets if (mm := re.fullmatch(pat, n))), reverse=True)
            for minor, n in found:
                ex = extra.replace(".x-", f".{minor}-").replace("{tag}", tag) if extra else None
                if not ex or ex in assets:
                    return tag, assets[n], assets.get(ex) if ex else None
            continue
        else:
            main_a = assets.get(f"llama-{tag}-bin-{variant}{ext}")
        if main_a and (not extra or extra in assets):
            return tag, main_a, assets.get(extra) if extra else None
    return None, None, None


GH_RAW = os.environ.get("XCONSOLE_GH_RAW", "https://raw.githubusercontent.com")
XC_REPO = os.environ.get("XCONSOLE_UPDATE_REPO", "guessleej/xConsole")
PIN_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "engines.json")
PIN_NAME_RX = re.compile(r"[A-Za-z0-9][\w.+-]{0,150}\.(?:zip|tar\.gz)")


def check_pins(d):
    """固定版本清單的格式檢查：格式不對整份不用（不會只用一半）。回清單或 None。"""
    try:
        for kind, p in d.items():
            if kind == "version":
                continue
            if kind == "comfyui":
                for c in [p] + ([p["windows_arm64"]] if "windows_arm64" in p else []):
                    f = c["manifest"]
                    if not (re.fullmatch(r"engines-comfyui-[\w.-]{1,80}", c["release"]) and re.fullmatch(r"[0-9a-f]{64}", f["sha256"])
                            and isinstance(f["size"], int) and f["size"] > 0):
                        return None
                continue
            if kind == "strata":
                for c in [p] + ([p["next"]] if "next" in p else []):
                    f = c["source"]
                    if not (re.fullmatch(STRATA_TAG_RX, c["tag"]) and re.fullmatch(r"engines-[\w.-]{1,80}", c["mirror"])
                            and re.fullmatch(r"[0-9a-f]{40}", c["commit"]) and STRATA_REPO_RX.fullmatch(c.get("repo") or STRATA_REPO)
                            and PIN_NAME_RX.fullmatch(f["name"]) and re.fullmatch(r"[0-9a-f]{64}", f["sha256"])
                            and isinstance(f["size"], int) and f["size"] > 0):
                        return None
                continue
            if kind not in ENGINES or not re.fullmatch(ENGINES[kind]["tag_rx"], p["tag"]) \
                    or not re.fullmatch(r"engines-[\w.-]{1,80}", p["mirror"]) or not re.fullmatch(r"[0-9a-f]{40}", p.get("commit") or "0" * 40):
                return None
            for pair in p["variants"].values():
                if not re.fullmatch(ENGINES[kind]["tag_rx"], pair.get("tag") or p["tag"]):
                    return None
                for f in [pair["main"]] + ([pair["extra"]] if pair.get("extra") else []):
                    if not (PIN_NAME_RX.fullmatch(f["name"]) and re.fullmatch(r"[0-9a-f]{64}", f["sha256"])
                            and isinstance(f["size"], int) and f["size"] > 0):
                        return None
        return d
    except (AttributeError, KeyError, TypeError):
        return None


def bundled_pins():
    try:
        with open(PIN_FILE, encoding="utf-8") as fh:
            return check_pins(json.load(fh))
    except (OSError, ValueError):
        return None


def engine_pins():
    """云碩驗證過的固定版本：先取 GitHub 上 main 的最新清單（每次改動都經過 PR 與 CI），取不到再用隨附的那一份。
    回 (清單或 None, 來源)。"""
    try:
        req = urllib.request.Request(f"{GH_RAW}/{XC_REPO}/main/agent/engines.json", headers={"User-Agent": "xconsole-agent"})
        with urllib.request.urlopen(req, timeout=15) as r:
            pins = check_pins(json.loads(r.read(1 << 20)))
        if pins:
            return pins, "online"
    except (OSError, ValueError):
        pass
    pins = bundled_pins()
    return (pins, "bundled") if pins else (None, None)


# Magnitude 與 MLX 的固定版本放在 strata 的 more 欄位：已出貨的代理看到不認得的最上層種類會整份清單不用，
# 看到 strata 裡多出來的欄位只會略過。
def check_gate_pin(kind, p):
    """Magnitude 或 MLX 那一份的格式檢查。不對就只有那一套改用隨附的版本，不影響別的引擎。"""
    try:
        if kind == "magnitude":
            return bool(re.fullmatch(r"@magnitudedev/cli@\d+\.\d+\.\d+", p["tag"]) and re.fullmatch(r"engines-[\w.-]{1,80}", p["mirror"]) and p["assets"]
                        and all(k in MAG_PLATS and PIN_NAME_RX.fullmatch(f["name"]) and re.fullmatch(r"[0-9a-f]{64}", f["sha256"])
                                and isinstance(f["size"], int) and f["size"] > 0 for k, f in p["assets"].items()))
        return bool(kind == "mlx" and re.fullmatch(r"v\d+\.\d+\.\d+", p["tag"]) and re.fullmatch(r"3\.\d{1,2}", p["python"]) and "mlx-lm" in p["wheels"]
                    and all(re.fullmatch(r"[a-z0-9][a-z0-9-]{0,80}", n) and re.fullmatch(r"[0-9][\w.+!-]{0,40}", v)
                            and shas and all(re.fullmatch(r"[0-9a-f]{64}", h) for h in shas) for n, (v, shas) in p["wheels"].items()))
    except (AttributeError, KeyError, TypeError, ValueError):
        return False


_GATE_PINS = {"at": 0.0, "pins": None}


def gate_pin(kind):
    """這套引擎的固定版本：線上清單有就用線上的，沒有或格式不對就用隨附的那一份。畫面會一直問，線上的一小時取一次。"""
    if not _GATE_PINS["pins"] or time.time() - _GATE_PINS["at"] > 3600:
        _GATE_PINS.update(at=time.time(), pins=engine_pins()[0] or {})
    for pins in (_GATE_PINS["pins"], bundled_pins() or {}):
        p = ((pins.get("strata") or {}).get("more") or {}).get(kind)
        if p and check_gate_pin(kind, p):
            return p
    return None


def pin_assets(kind, p, variant):
    """固定版本清單裡這個變體的檔：(版本, 主檔, 執行階段檔或 None)，沒有就 None。
    每個檔有兩個來源：云碩自己的備份（xConsole 正式版附件）在前，官方原檔在後。
    官方不再出的變體沿用較舊的那一份，版本寫在變體自己的 tag；備份則一律跟著整份清單走。"""
    pair = (p or {}).get("variants", {}).get(variant)
    if not pair:
        return None
    tag = pair.get("tag") or p["tag"]

    def asset(f):
        urls = [f"https://github.com/{XC_REPO}/releases/download/{p['mirror']}/{f['name']}",
                f"{ENGINES[kind]['repo']}/releases/download/{tag}/{f['name']}"]
        return {"name": f["name"], "size": f["size"], "digest": "sha256:" + f["sha256"], "browser_download_url": urls[0], "urls": urls}
    return tag, asset(pair["main"]), asset(pair["extra"]) if pair.get("extra") else None


def _real_variant(kind, tag, name, variant):
    """llama.cpp 的資料夾用實際的變體命名（win-cuda-13.5-x64），讀 CUDA 版本的地方靠它。"""
    if kind != "llama":
        return variant
    return name[len(f"llama-{tag}-bin-"):].rsplit(".zip", 1)[0].rsplit(".tar.gz", 1)[0]


def tag_number(kind, tag):
    """版本標籤的流水號（b13067 → 13067、master-596-90e87bc → 596）；格式不對回0。"""
    m = re.fullmatch(ENGINES[kind]["tag_rx"], tag or "")
    return int(m.group(1)) if m else 0


def resolve_prebuilt(kind="llama", min_build=0):
    """照這台的順序（最快的在前）找第一個拿得到的版本；每一種先看云碩驗證過的固定版本，沒有才看官方最新版。
    min_build：某顆模型至少要這一版（固定版本還沒跟上時，直接改看官方最新版）。
    回 (碼, {"tag","variant","asset","extra","why","source"}) 或 (碼, {"error"})。"""
    eng = ENGINES[kind]
    chain = prebuilt_chain(kind)
    if not chain or not chain[0][0]:
        why = chain[0][2] if chain else "這台在本機編譯"
        return 400, {"error": f"{why}，{eng['name']} 在這台只能自己編譯後把 {eng['target']} 放進家目錄"}
    pins, _ = engine_pins()
    p = (pins or {}).get(kind)
    rels, gh_err = None, None
    for i, (variant, extra, why) in enumerate(chain):
        hit, source = pin_assets(kind, p, variant), "pinned"
        if hit and tag_number(kind, hit[0]) < min_build:
            hit = None
        if not hit:
            if rels is None:
                try:
                    rels = _gh_json(eng["gh"])
                except Exception as ex:  # noqa: BLE001
                    rels, gh_err = [], ex
            tag, a, x = pick_release(rels, variant, extra, kind)
            hit, source = ((tag, a, x) if tag and tag_number(kind, tag) >= min_build else None), "latest"
        if hit:
            tag, a, x = hit
            if i:
                why = f"{chain[0][2]}，但目前拿不到這一種，改裝：{why}"
            return 200, {"tag": tag, "variant": _real_variant(kind, tag, a["name"], variant), "asset": a, "extra": x,
                         "why": why, "source": source}
    if min_build:
        why = f"連不到GitHub（{str(gh_err)[:120]}）" if gh_err else "官方還沒有發佈"
        return 502, {"error": f"這顆模型要b{min_build}以上的{eng['name']}，云碩驗證過的版本還沒跟上，{why}。請稍後再試，或用「手動匯入安裝包」"}
    if gh_err and not p:
        return 502, {"error": f"連不到 GitHub 取 {eng['name']} 的版本清單（{str(gh_err)[:120]}）；這台要能連外，或用「手動匯入安裝包」"}
    return 502, {"error": f"云碩驗證過的版本與官方最新幾版都沒有這台能用的 {eng['name']}（試過：{'、'.join(v for v, _, _ in chain)}）；"
                          "請用「手動匯入安裝包」，並把這個畫面回報給云碩"}


def _safe_extract(archive, dest):
    """解壓縮，任何一個檔案會落到 dest 外面（../、絕對路徑、符號連結）就整個拒絕。"""
    import tarfile
    import zipfile
    root = os.path.realpath(dest)
    if archive.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            for n in z.namelist():
                if not os.path.realpath(os.path.join(root, n)).startswith(root + os.sep):
                    raise RuntimeError(f"壓縮檔裡有不安全的路徑：{n}")
            z.extractall(root)
        return
    with tarfile.open(archive) as t:
        ok = []
        for mem in t.getmembers():
            inside_root = os.path.realpath(os.path.join(root, mem.name)).startswith(root + os.sep)
            # 同資料夾內的函式庫版本連結（libggml.0.dylib → libggml.dylib）可以；其他連結、裝置檔一律拒絕
            same_dir_link = mem.issym() and not os.path.isabs(mem.linkname) and ".." not in mem.linkname.split("/") \
                and "/" not in mem.linkname
            if not inside_root or not (mem.isfile() or mem.isdir() or same_dir_link):
                raise RuntimeError(f"壓縮檔裡有不安全的路徑：{mem.name}")
            ok.append(mem)
        # 只解開逐一檢查過的成員；Python 有 data 過濾器（3.12 起，3.9.17 起也有）就再加一道
        if hasattr(tarfile, "data_filter"):
            t.extractall(root, members=ok, filter="data")
        else:
            t.extractall(root, members=ok)


def _fetch_from(url, asset, path, base_pct, span, note, stop=None, proxy=""):
    """從一個來源下載到 path.part。part 還在就用 Range 從斷掉的位置接著下載。回整個檔的 sha256。"""
    h = hashlib.sha256()
    total = int(asset.get("size") or 0)
    part = path + ".part"
    have = os.path.getsize(part) if os.path.exists(part) else 0
    if total and have > total:
        os.remove(part)
        have = 0
    if have:
        with open(part, "rb") as fh:
            for b in iter(lambda: fh.read(1 << 20), b""):
                h.update(b)
    if total and have == total:
        return h.hexdigest()
    done, last = have, -1
    hdr = {"User-Agent": "xconsole-agent", **({"Range": f"bytes={have}-"} if have else {})}
    req = urllib.request.Request(proxy + url, headers=hdr)
    with urllib.request.urlopen(req, timeout=60) as resp:
        if have and resp.status != 206:   # 對方不支援續傳：從頭來
            h, done = hashlib.sha256(), 0
            note(f"下載站不支援續傳，{asset['name']} 從頭下載")
        elif have:
            note(f"接著上次的 {have / 1048576:.0f} MB 繼續下載 {asset['name']}")
        with open(part, "ab" if done else "wb") as fh:
            while True:
                if stop() if stop else _BUILD["cancel"]:
                    raise RuntimeError("已暫停")
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                fh.write(chunk)
                h.update(chunk)
                done += len(chunk)
                pct = base_pct + int(span * done / total) if total else base_pct
                if pct != last:
                    note(f"[{pct:3d}%] 下載 {asset['name']}　{done / 1048576:.0f} / {total / 1048576:.0f} MB")
                    last = pct
    return h.hexdigest()


def fetch_asset(asset, path, base_pct, span, note, stop=None):
    """下載並核對 sha256，對上了才改名成 path。依序試每個來源（云碩的備份、官方原檔）：
    連不上、檔案不在、內容對不上都換下一個；全部失敗才算失敗。"""
    part = path + ".part"
    if os.path.exists(path) and not os.path.exists(part):
        os.replace(path, part)             # 上次下載完、但後面的步驟失敗：重新核對一次就好，不必重下
    urls = asset.get("urls") or [asset["browser_download_url"]]
    # GitHub 加速字首（例 https://ghfast.top/）只用在下載安裝包；sha256 來自固定版本清單或 GitHub API，
    # 所以就算加速站被動手腳，下載下來的檔對不上就不會裝。加速站壞掉或還沒同步時，改直接連 GitHub
    proxy = registry()["machine"].get("github_proxy") or ""
    tries = ([(u, proxy) for u in urls if urllib.parse.urlparse(u).hostname == "github.com"] if proxy else []) + [(u, "") for u in urls]
    for i, (url, via) in enumerate(tries):
        here = urllib.parse.urlparse(via or url).netloc
        nxt = urllib.parse.urlparse(tries[i + 1][1] or tries[i + 1][0]).netloc if i + 1 < len(tries) else None
        try:
            got = _fetch_from(url, asset, path, base_pct, span, note, stop, via)
        except (OSError, http.client.HTTPException) as ex:
            if not nxt:
                raise
            note(f"{here} 下載不到 {asset['name']}（{str(ex)[:80]}），改從 {nxt} 下載")
            continue
        if "sha256:" + got == asset["digest"]:
            os.replace(part, path)
            return
        os.remove(part)
        if not nxt:
            raise RuntimeError(f"{asset['name']} 的 sha256 跟官方公布的不一樣，已刪除，不安裝")
        note(f"{here} 的 {asset['name']} 內容對不上 sha256，已刪除，改從 {nxt} 下載")


def _unwrap(folder):
    """壓縮檔多包一層資料夾（例 llama-bNNNN/）時回裡面那一層，否則回原本的。"""
    inner = [x for x in os.listdir(folder) if not x.startswith(".")]
    sub = os.path.join(folder, inner[0]) if len(inner) == 1 else ""
    return sub if os.path.isdir(sub) else folder


def probe_gguf(path):
    """寫一個只有一層的迷你模型（Q8_0，幾十 KB），用來試算推理引擎；內容沒有意義，只求每個運算都走過一遍。"""
    width, ff, vocab = 64, 128, 64

    def text(v):
        return struct.pack("<Q", len(v)) + v.encode()
    kv = [("general.architecture", 8, text("llama")), ("tokenizer.ggml.model", 8, text("no_vocab")),
          ("llama.attention.layer_norm_rms_epsilon", 6, struct.pack("<f", 1e-5))]
    kv += [("llama." + k, 4, struct.pack("<I", v)) for k, v in (
        ("vocab_size", vocab), ("context_length", 512), ("embedding_length", width), ("block_count", 1),
        ("feed_forward_length", ff), ("attention.head_count", 2))]
    tensors = [("token_embd.weight", (width, vocab)), ("output_norm.weight", (width,)), ("output.weight", (width, vocab)),
               ("blk.0.attn_norm.weight", (width,)), ("blk.0.ffn_norm.weight", (width,)),
               *((f"blk.0.attn_{x}.weight", (width, width)) for x in ("q", "k", "v", "output")),
               ("blk.0.ffn_gate.weight", (width, ff)), ("blk.0.ffn_up.weight", (width, ff)), ("blk.0.ffn_down.weight", (ff, width))]
    block = struct.pack("<e32b", 0.01, *(i * 37 % 255 - 127 for i in range(32)))
    head = b"GGUF" + struct.pack("<IQQ", 3, len(tensors), len(kv)) + b"".join(text(k) + struct.pack("<I", t) + v for k, t, v in kv)
    data = b""
    for name, dims in tensors:
        plain = len(dims) == 1
        head += text(name) + struct.pack(f"<I{len(dims)}QIQ", len(dims), *dims, 0 if plain else 8, len(data))
        data += struct.pack("<f", 1.0) * dims[0] if plain else block * (math.prod(dims) // 32)
        data += bytes(-len(data) % 32)
    with open(path, "wb") as fh:
        fh.write(head + bytes(-len(head) % 32) + data)


def engine_trial(folder, probe):
    """用 CUDA 版引擎實際算一次。跑得完而且真的用了顯示卡回 None，否則回原因。
    只看 --version 與 --list-devices 不夠：引擎沒有這張卡的機器碼時，兩個都會成功。"""
    exe = os.path.join(folder, "llama-bench" + EXE)
    probe_gguf(probe)
    try:
        r = subprocess.run([exe, "-m", probe, "-ngl", "99", "-p", "64", "-n", "4", "-r", "1", "-o", "json"], capture_output=True, text=True,
                           **CMD_TEXT, timeout=180, env=llama_launch_env(exe))
    except (OSError, subprocess.TimeoutExpired) as ex:
        return f"試算沒有完成：{ex}"
    if r.returncode != 0:
        err = [ln.strip() for ln in r.stderr.splitlines() if re.search(r"error|fail", ln, re.I)]
        return f"試算失敗（結束碼 {r.returncode}）：{(err or [r.stderr.strip()[-200:]])[0][:200]}"
    try:
        rows = json.loads(r.stdout)
    except ValueError:
        rows = []
    # backends 欄位不能用：沒有顯示卡時照樣寫 CUDA；gpu_info 才是真的認到的卡
    if len(rows) != 2 or not all(x.get("gpu_info") and x.get("avg_ts", 0) > 0 for x in rows):
        return "試算沒有用到顯示卡"
    return None


def _compile_instead(st, log, kind, why):
    """官方預編譯版在這台不能用：同一個工作接著改成在這台編譯。"""
    text = f"官方預編譯版在這台不能用（{why[:200]}），改成在這台編譯"
    with open(log, "a", encoding="utf-8") as fh:
        fh.write(text + "\n")
    st["phase"] = "改成在這台編譯"
    save_json(ENGINES[kind]["file"], st)
    try:
        code, r = _compile_plan(kind)
    except Exception as ex:  # noqa: BLE001
        code, r = 500, {"error": str(ex)}
    if code == 200:
        job, pre = r
        _build_run({**job, "log": log, "started": st["started"], "fallback": text}, pre, log, kind)
        return
    st.update(state="failed", error=f"{text}，但沒辦法開始：{r['error']}"[:500], resumable=False, ended=time.time())
    save_json(ENGINES[kind]["file"], st)
    with _BUILD_LOCK:
        _BUILD["thread_alive"] = False


def _prebuilt_run(st, log, kind="llama"):
    eng = ENGINES[kind]

    def note(text):
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(text + "\n")

    def fetch(asset, path, base_pct, span):
        fetch_asset(asset, path, base_pct, span, note)

    dest = st["dest"]
    tmp = dest + ".part"
    linux_cuda = str(st.get("backend")).startswith("ubuntu-cuda-")     # 要試算，不過就改成在這台編譯
    # 下載的檔放 engines/dl/，暫停、失敗、代理重啟都不刪：下次按「繼續下載」從斷掉的位置接著下
    dl = os.path.join(ENGINE_DIR, "dl")
    wanted = {a["name"] for a in (st["asset"], st.get("extra")) if a}
    try:
        st["phase"] = "下載"
        save_json(eng["file"], st)
        os.makedirs(dl, mode=0o700, exist_ok=True)
        for f in os.listdir(dl):               # 別的版本留下的半成品：用不到了
            if f.split(".part")[0] not in wanted and f.startswith(("llama-", "sd-", "cudart-")):
                os.remove(os.path.join(dl, f))
        arc = os.path.join(dl, st["asset"]["name"])
        span = 80 if st.get("extra") else 90
        fetch(st["asset"], arc, 0, span)
        arc2 = None
        if st.get("extra"):
            arc2 = os.path.join(dl, st["extra"]["name"])
            fetch(st["extra"], arc2, span, 10)
        st["phase"] = "核對與解壓縮"
        save_json(eng["file"], st)
        shutil.rmtree(tmp, ignore_errors=True)
        out_dir = os.path.join(tmp, "out")
        os.makedirs(out_dir)
        _safe_extract(arc, out_dir)
        src = _unwrap(out_dir)
        if arc2:
            rt_dir = os.path.join(tmp, "rt")
            os.makedirs(rt_dir)
            _safe_extract(arc2, rt_dir)
            rt_dir = _unwrap(rt_dir)
            for f in os.listdir(rt_dir):       # CUDA 執行階段要跟執行檔放在同一層才找得到
                os.replace(os.path.join(rt_dir, f), os.path.join(src, f))
        exe = os.path.join(src, eng["target"] + EXE)
        if not os.path.isfile(exe):
            raise RuntimeError(f"壓縮檔裡找不到 {eng['target']}，官方的檔案結構可能改了")
        if OS != "windows":
            os.chmod(exe, 0o700)               # 只有代理自己（同一個使用者）要執行它
        crt = win_crt_fill(src)
        if crt:
            note(f"這台沒有Visual C++執行階段，已從xConsole內附的那份補上：{'、'.join(crt)}")
        flag = "--version" if kind == "llama" else "--help"
        try:
            vp = subprocess.run([exe, flag], capture_output=True, text=True, **CMD_TEXT, timeout=60,
                                env=llama_launch_env(exe) if kind == "llama" else None)
            rc, out, err = vp.returncode, vp.stdout.strip(), vp.stderr.strip()
        except (OSError, subprocess.TimeoutExpired) as ex:
            rc, out, err = 1, "", explain_oserror(ex)
        if rc != 0:
            why = win_exit_hint(rc) or (err or out)[-200:] or f"結束碼 {rc}"
            raise RuntimeError(f"裝好了但跑不起來：{why}")
        if kind == "llama" and "cpu" not in str(st.get("backend") or "cpu"):
            # 顯示卡版裝好了，但驅動沒裝或太舊時引擎會默默改用CPU：先講清楚，不要等使用者覺得很慢才發現
            try:
                ld = subprocess.run([exe, "--list-devices"], capture_output=True, text=True, **CMD_TEXT, timeout=60,
                                    env=llama_launch_env(exe))
                devs = [ln.strip() for ln in (ld.stdout + ld.stderr).splitlines() if re.match(r"\s*(CUDA|Vulkan|ROCm|Metal)\d*:", ln)]
            except (OSError, subprocess.TimeoutExpired):
                devs = None
            if devs == []:
                st["gpu_warning"] = "裝好了，但引擎找不到可用的顯示卡（驅動沒裝或太舊），模型會用CPU跑。裝好或更新顯示卡驅動後重新啟動模型即可"
                note(st["gpu_warning"])
            elif devs:
                note("找到的顯示卡：" + "；".join(devs))
        if linux_cuda:
            st["phase"] = "用顯示卡試算"
            save_json(eng["file"], st)
            why = engine_trial(src, os.path.join(tmp, "probe.gguf"))
            if why:
                raise RuntimeError(why)
            note("試算完成：這台的顯示卡算得動")
        note(f"[100%] 完成：{(out + err).splitlines()[-1] if kind == 'llama' and (out + err) else os.path.join(dest, eng['target'] + EXE)}")
        if os.path.exists(dest):
            shutil.rmtree(dest)
        move_dir(src, dest)
        shutil.rmtree(tmp, ignore_errors=True)
        for a in (arc, arc2):
            if a and os.path.exists(a):
                os.remove(a)
        st.update(state="done", phase="完成", exe=os.path.join(dest, eng["target"] + EXE))
    except Exception as ex:  # noqa: BLE001
        shutil.rmtree(tmp, ignore_errors=True)
        if linux_cuda and not _BUILD["cancel"]:
            for f in (os.path.join(dl, n + end) for n in wanted for end in ("", ".part")):
                if os.path.exists(f):
                    os.remove(f)
            _compile_instead(st, log, kind, str(ex))
            return
        if _BUILD["cancel"] and st.get("phase") == "下載":
            st.update(state="paused", error="已暫停；再按「繼續下載」會從斷掉的位置接著下載")
        else:
            st.update(state="cancelled" if _BUILD["cancel"] else "failed", error=str(ex)[:300],
                      resumable=st.get("phase") == "下載")
    st["ended"] = time.time()
    save_json(eng["file"], st)
    with _BUILD_LOCK:
        _BUILD["thread_alive"] = False


def use_cpu_engine():
    """啟動失敗的一鍵修復「改用CPU版引擎」：這台改成只用CPU，接著裝只用CPU的引擎（Linux在這台編）。
    顯示卡驅動修好之後，到這台的設定把顯示卡改回自動、再更新推理引擎就換回來。"""
    with REG_LOCK:
        r = registry()
        r["machine"]["gpu_override"] = "cpu"
        save_json(REGISTRY, r)
    code, out = (start_prebuilt if OS != "linux" else start_build)("llama")
    return code, {**out, "gpu_override": "cpu"}


def start_prebuilt(kind="llama", min_build=0):
    eng = ENGINES[kind]
    code, r = resolve_prebuilt(kind, min_build)
    if code != 200:
        return code, r
    tag, variant, asset, extra_a, why = r["tag"], r["variant"], r["asset"], r["extra"], r["why"]
    if r["source"] == "latest":
        why += "（這一種沒有云碩驗證過的版本可用，改用官方最新版）"
    with _BUILD_LOCK:
        if _BUILD.get("thread_alive"):
            return 409, {"error": "已經在安裝了" if _BUILD.get("kind") == kind
                         else f"這台正在安裝 {engine_name(_BUILD['kind'])}，等它裝完再裝"}
        dest = inside(HOME, eng["dir"].format(f"{tag}-{variant}"))
        os.makedirs(ENGINE_DIR, mode=0o700, exist_ok=True)
        log = engine_file("build", f"-{kind}-build.log")
        open(log, "w").close()
        st = {"state": "running", "phase": "準備", "tag": tag, "backend": variant, "dest": dest, "log": log,
              "mode": "prebuilt", "why": why, "asset": asset, "extra": extra_a, "source": r["source"], "started": time.time()}
        save_json(eng["file"], st)
        _BUILD.update(cancel=False, thread_alive=True, kind=kind)
    threading.Thread(target=_prebuilt_run, args=(st, log, kind), daemon=True).start()
    return 200, {"ok": True, "tag": tag, "backend": variant, "why": why, "source": r["source"]}


# ---------------------------------------------------------------- Strata：安裝、啟動與換模型
# Strata只跑它認得的模型家族（STRATA_FAMILIES）。安裝＝下載云碩固定版本的原始碼（engines.json 的 strata），以非互動方式跑它自己的
# setup（Linux／macOS：setup.sh；Windows：START-HERE.bat），再把欄位接上去。之後的啟停、換模型、准入與失敗還原
# 走跟其他 Strata 欄位同一套流程（set_model、back_to_strata），服務跟 llama.cpp 共用欄位的埠。
STRATA_REPO = "https://github.com/Niko1221/Strata"
STRATA_TAG_RX = r"v(\d+)\.(\d+)\.(\d+)"
STRATA_REPO_RX = re.compile(r"https://github\.com/[A-Za-z0-9_.-]{1,64}/[A-Za-z0-9_.-]{1,64}")
STRATA_FILE = os.path.join(STATE_DIR, "strata-install.json")
STRATA_VISION = ("gpu", "cpu", "yes", "no")
STRATA_MODEL_RX = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,39}")
STRATA_CFG_RX = re.compile(r"strata-[A-Za-z0-9_.-]{1,80}\.json")
STRATA_CTX = (4096, 1048576)
# 網頁上列出的家族與大小。sizes：大小 →（整顆放進顯存加系統記憶體要幾GiB, 下載量GB），取自Strata自己的模型表。
# cfg是setup幫這個家族的設定檔取名的前綴；file是權重檔名裡認得出這個家族的字；kv是每個token的對話記憶位元組，
# 沒寫的照KV_BYTES；gpus是只支援哪幾家的顯示卡，沒寫就是都支援。
STRATA_FAMILIES = {
    "qwen": {"title": "Qwen3.8-Flash-Next", "by": "中國・阿里巴巴", "cfg": "", "file": "", "kv": None, "gpus": None,
        "about": "原版，長文件與長對話最省記憶體", "sizes": {
            "Q2_0": (48, 66.4), "IQ2_XS": (48, 68.0), "IQ3_XXS": (60, 75.8), "IQ3_S": (62, 83.6)}},
    "coder": {"title": "Qwen3.8-Flash-Next Coder", "by": "中國・阿里巴巴", "cfg": "coder-", "file": "", "kv": None, "gpus": None,
        "about": "只留寫程式、工具呼叫與看圖用的一半專家，記憶體最省", "sizes": {
            "IQ1_M": (32, 58.4)}},
    "unsloth": {"title": "Qwen3.8-Flash-Next（Unsloth）", "by": "中國・阿里巴巴", "cfg": "unsloth-", "file": "", "kv": None, "gpus": None,
        "about": "同一個模型的其他壓縮版，從1-bit到8-bit都有", "sizes": {
            "UD-IQ4_XS": (48, 93.7), "UD-Q4_K_XL": (48, 111.3), "UD-Q5_K_XL": (108, 158.3), "UD-Q6_K_XL": (118, 169.2),
            "Q8_0": (136, 188.2), "UD-IQ1_M": (48, 68.0), "UD-Q2_0": (48, 70.5), "UD-IQ2_XS": (48, 75.8),
            "UD-Q2_K_XL": (48, 79.6), "UD-IQ3_XXS": (48, 83.6), "UD-Q3_K_XL": (48, 89.5), "UD-IQ4_XS-v31": (48, 93.7)}},
    "gyro": {"title": "Qwen3.8-Flash-Next（Gyro）", "by": "中國・阿里巴巴", "cfg": "gyro-", "file": "", "kv": None, "gpus": None,
        "about": "壓得最小的版本，給記憶體少的電腦", "sizes": {
            "Gyro-S": (28, 58.5), "Gyro-M": (35, 92.0)}},
    "nvfp4": {"title": "Qwen3.8-Flash-Next（NVFP4）", "by": "中國・阿里巴巴", "cfg": "nvfp4-", "file": "", "kv": None, "gpus": ("nvidia",),
        "about": "4-bit浮點版，RTX 50系列算得最快", "sizes": {
            "NVFP4": (80, 128.0), "NVFP4-NVIDIA": (80, 128.0), "NVFP4-QAD": (80, 102.2)}},
    "swift": {"title": "Swift 1.5", "by": "中國・阿里巴巴（UkisAI微調）", "cfg": "swift-", "file": "swift-qwen3.8", "kv": None, "gpus": None,
        "about": "Qwen3.8-Flash-Next的微調版，想得比較短、回答比較快", "sizes": {
            "IQ2_XS": (48, 68.0), "IQ3_XXS": (60, 75.8), "IQ3_S": (62, 83.6)}},
    "qwen4-35b-a3b": {"title": "Qwen4-35B-A3B", "by": "中國・阿里巴巴", "cfg": "qwen4-35b-a3b-", "file": "qwen4-35b", "kv": 20480, "gpus": None,
        "about": "35B，一次只用到3B，一般電腦就跑得快", "sizes": {
            "Compact": (17, 28.1), "Balanced": (26, 37.7), "Ultra": (29, 40.9), "UD-Q4_K_XL": (26, 39.5),
            "UD-IQ4_XS": (22, 34.9), "UD-IQ3_XXS": (19, 31.7), "UD-Q5_K_XL": (28, 46.1), "UD-Q6_K_XL": (31, 55.1),
            "UD-Q8_K_XL": (41, 66.3), "UD-Q4_K_M": (25, 38.1), "GSQ-RCO-IQ2_S": (15, 36.0), "GSQ-RCO-Q2_K_XL": (16, 37.1),
            "GSQ-RCO-IQ3_XXS": (17, 38.2), "GSQ-RCO-IQ3_S": (18, 39.3), "GSQ-RCO-IQ3_XXS-abliterated": (17, 38.2),
            "GSQ-RCO-IQ2_S-abliterated": (15, 36.0), "UkisAI-GSQ-RCO-IQ2_S": (15, 36.0), "UkisAI-GSQ-RCO-Q2_K_XL": (16, 37.1),
            "UkisAI-GSQ-RCO-IQ3_XXS": (17, 38.2), "UkisAI-GSQ-RCO-IQ3_S": (18, 39.3), "GSQ-RCO-Q3_K_XXS": (16, 37.1),
            "GSQ-RCO-Q3_K": (18, 39.3), "GSQ-RCO-Q3_K_XL": (20, 41.4), "GSQ-RCO-Q4_K_S": (22, 43.6),
            "AD-Uncensored-IQ2_XXS": (13, 24.0), "AD-Uncensored-IQ2_XS": (14, 25.1), "AD-Uncensored-IQ3_S": (21, 32.0),
            "AD-Uncensored-IQ4_XS": (24, 38.9), "AD-Uncensored-Q4_K_M": (25, 40.8), "AD-Uncensored-Q5_K_M": (29, 44.6),
            "AD-Uncensored-Q6_K": (33, 55.0), "AD-Uncensored-Q8_0": (38, 60.9), "GSQ-RCO-Q4_K_S-abliterated": (22, 43.7)}},
    "qwen36": {"title": "Qwen3.6-35B-A3B", "by": "中國・阿里巴巴", "cfg": "qwen36-", "file": "qwen3.6-35b", "kv": None, "gpus": ("nvidia", "amd"),
        "about": "35B，一次只用到3B", "sizes": {
            "UD-Q4_K_XL": (32, 23.8), "UD-Q6_K_XL": (44, 33.5), "Q8_0": (52, 38.7)}},
    "ornith": {"title": "Ornith-1.5-35B-A3B", "by": "Ornith AI", "cfg": "ornith-1.5-35b-a3b-", "file": "ornith", "kv": None, "gpus": ("nvidia", "amd"),
        "about": "35B，一次只用到3B，架構跟Qwen3.6相同", "sizes": {
            "Q4_K_M": (22, 22.6), "Q5_K_M": (26, 26.3), "Q6_K": (30, 30.1), "Q8_0": (38, 38.7)}},
    "glimmer": {"title": "Muse-Glimmer 1.5 30B", "by": "美國・Meta", "cfg": "glimmer-", "file": "glimmer", "kv": 32768, "gpus": None,
        "about": "30B，可看圖，整顆放進顯示卡最快", "sizes": {
            "GSQ-RCO-IQ2_XS": (14, 14.7), "GSQ-RCO-IQ2_S": (14, 15.5), "GSQ-RCO-IQ3_XXS": (15, 16.3),
            "GSQ-RCO-IQ3_S": (16, 17.1), "NVFP4": (19, 20.1), "UD-Q4_K_XL": (18, 19.4), "UD-IQ4_XS": (18, 19.4),
            "UD-Q5_K_XL": (24, 25.5), "UD-Q6_K_XL": (28, 29.9), "Q8_0": (31, 33.3), "BF16": (55, 59.4), "UD-Q5_K_L": (22, 23.5),
            "UD-Q5_K_M": (21, 22.9), "UD-Q3_K_XL": (17, 17.8), "UD-IQ3_M": (16, 17.1), "UD-IQ3_XXS": (16, 16.8),
            "UD-Q2_K_XL": (15, 16.1), "UD-IQ2_M": (15, 16.0), "UD-IQ2_XS": (14, 15.2), "UD-IQ2_XXS": (14, 14.4),
            "INT4-Q4_K": (18, 19.4), "GSQ-RCO-CHiPS-IQ2_XS": (14, 14.7), "GSQ-RCO-CHiPS-IQ2_S": (14, 15.5),
            "GSQ-RCO-CHiPS-IQ3_XXS": (15, 16.3), "GSQ-RCO-CHiPS-IQ3_S": (16, 17.1), "CHiPS-NVFP4": (19, 20.1),
            "CHiPS-UD-Q4_K_XL": (18, 19.4), "CHiPS-UD-IQ4_XS": (18, 19.4), "CHiPS-UD-Q5_K_XL": (24, 25.5),
            "CHiPS-UD-Q6_K_XL": (28, 29.9), "CHiPS-Q8_0": (31, 33.3), "CHiPS-BF16": (55, 59.4), "CHiPS-UD-Q5_K_L": (22, 23.5),
            "CHiPS-UD-Q5_K_M": (21, 22.9), "CHiPS-UD-Q3_K_XL": (17, 17.8), "CHiPS-UD-IQ3_M": (16, 17.1),
            "CHiPS-UD-IQ3_XXS": (16, 16.8), "CHiPS-UD-Q2_K_XL": (15, 16.1), "CHiPS-UD-IQ2_M": (15, 16.0),
            "CHiPS-UD-IQ2_XS": (14, 15.2), "CHiPS-UD-IQ2_XXS": (14, 14.4)}},
    "inkling-2-mini": {"title": "Inkling-2-Mini", "by": "美國・Thinking Machines", "cfg": "inkling-2-mini-", "file": "inkling-2-mini", "kv": 32768, "gpus": None,
        "about": "26B，一次只用到3.4B，記憶體需求最小", "sizes": {
            "SQ-20": (21, 20.8), "SQ-15": (16, 15.8), "SQ-10": (12, 11.9), "GSQ-RCO-IQ3_S": (13, 12.9),
            "UD-Q4_K_XL": (19, 19.1)}},
    "nemochonk": {"title": "NemoChonk-Nano-95B-A7B", "by": "法國・Mistral AI", "cfg": "nemochonk-", "file": "nemochonk", "kv": 5120, "gpus": None,
        "about": "95B，一次只用到7B，可看圖", "sizes": {
            "GSQ-RCO-IQ3_S": (38, 42.8), "GSQ-RCO-IQ3_XXS": (35, 39.8), "GSQ-RCO-IQ2_S": (32, 36.9),
            "GSQ-RCO-IQ2_XS": (29, 33.9), "GSQ-RCO-IQ2_XXS": (27, 31.0), "Ultra": (48, 53.5), "Compact": (36, 41.0),
            "CHiPS-Ultra": (48, 53.5), "CHiPS-Compact": (36, 41.0)}},
    "hy4-flash": {"title": "Hy4.1-Flash", "by": "中國・騰訊", "cfg": "hy4-flash-", "file": "hy4", "kv": 34700, "gpus": None,
        "about": "220B，一次只用到12B，要很多記憶體與硬碟", "sizes": {
            "GSQ-RCO-IQ2_XXS": (48, 171.1), "GSQ-RCO-IQ2_S": (64, 180.8), "GSQ-RCO-Q2_K_XL": (64, 185.6),
            "GSQ-RCO-Q3_K_S": (80, 195.4), "IQ2_CH": (64, 126.1), "IQ2_AH": (80, 135.0), "Q4_K_M": (128, 168.4),
            "IQ2_M": (64, 91.9), "IQ3_XXS": (64, 100.5), "IQ3_S": (64, 107.9), "IQ4_XS": (96, 122.6)}},
    "ling-3.2-air": {"title": "Ling-3.2-Air", "by": "中國・螞蟻集團", "cfg": "ling-3.2-air-", "file": "ling-3.2-air", "kv": 16128, "gpus": None,
        "about": "大型模型，可看圖，只有一種大小", "sizes": {
            "SQ-96": (83, 87.7)}},
    "deepseek41": {"title": "DeepSeek-V4.1-Flash", "by": "中國・DeepSeek", "cfg": "deepseek-v4.1-flash-", "file": "deepseek-v4.1", "kv": 32768, "gpus": None,
        "about": "大型模型，下載量最大，要97 GiB以上記憶體", "sizes": {
            "GSQ-RCO-IQ1_S": (97, 223.5), "GSQ-RCO-IQ1_M": (113, 240.7), "GSQ-RCO-IQ2_XXS": (130, 258.4)}},
}
STRATA_FREE_RX = re.compile(r"uncensored|abliterated|CHiPS", re.I)     # 拿掉拒答訓練的版本，畫面要標出來
STRATA_RESERVE_GB = 5.0            # 作業系統自己要留的，跟 Strata setup 算推薦時扣的一樣
PAGEFILE_HINT = ("Windows 的分頁檔太小，Strata 配置專家快取時要不到記憶體。請到「設定 → 系統 → 系統資訊 → 進階系統設定 → "
                 "效能的設定 → 進階 → 虛擬記憶體的變更」，把系統磁碟的分頁檔改成「系統管理大小」（或至少 {gb} GB），"
                 "重新開機後再按「重新安裝」或啟動")
PAGEFILE_RX = re.compile(r"Windows commit limit|ExpertCache.*cudaMalloc|cudaMalloc.*ExpertCache|0xC0000409|3221226505", re.I)


def engine_name(kind):
    return {"strata": "Strata", "basalt": "Basalt", "magnitude": "Magnitude", "mlx": "MLX"}.get(kind) or ENGINES[kind]["name"]


def mask_keys(text):
    """記錄與畫面上的金鑰一律遮掉。"""
    return LOG_KEYISH_RX.sub(r"\1[已遮罩]", text)


def strata_root(reg=None):
    """Strata 裝在哪：機器設定的 strata_root，沒設就放模型存放區的上一層（~/models/gguf → ~/models/strata）。"""
    reg = reg or registry()
    return expand(reg["machine"].get("strata_root") or os.path.join(os.path.dirname(gguf_root(reg)), "strata"))


def strata_family(native, raw=None):
    """從設定檔或權重檔名認出家族；認不出來的都是Qwen3.8-Flash-Next（它的檔名因壓縮的人而異）。"""
    fam = (raw or {}).get("base_family")
    if fam in STRATA_FAMILIES:
        return fam
    low = os.path.basename(native or "").lower()
    return next((k for k, f in STRATA_FAMILIES.items() if f["file"] and f["file"] in low), "qwen")


def strata_origin(native, raw=None):
    """給畫面標產地用：{"vendor", "cn_origin", "arch"}。"""
    f = STRATA_FAMILIES[strata_family(native, raw)]
    return {"vendor": f["by"].split("・")[-1], "cn_origin": f["by"].startswith("中國"), "arch": f["title"]}


def strata_builds(term):
    """Strata的terminal資料夾裡裝好的每一顆：setup寫的設定檔，對回家族與大小（自備的檔另記來源）。"""
    names = {f"strata-{f['cfg']}{m}.json".lower(): (k, m) for k, f in STRATA_FAMILIES.items() for m in f["sizes"]}
    out = []
    for f in sorted(os.listdir(term)) if os.path.isdir(term) else []:
        if not STRATA_CFG_RX.fullmatch(f):
            continue
        raw = load_json(os.path.join(term, f), None)
        native = strata_arg(raw, STRATA_NATIVE) if isinstance(raw, dict) else None
        if not native:
            continue
        fam, model = (raw.get("base_family"), raw.get("base_model")) if raw.get("custom") else names.get(f.lower(), (None, None))
        out.append({"cfg": os.path.join(term, f), "raw": raw, "native": native, "pack": strata_arg(raw, ("--pack",)) or os.path.join(term, f),
                    "family": fam, "model": model,
                    "own": {"path": raw.get("custom_source"), "label": raw.get("display_name")} if raw.get("custom") else None})
    return out


def strata_tag(cfg_path):
    """這個欄位的Strata是哪一版；手動裝的資料夾名稱不一定帶版本，認不出來回None。"""
    m = re.search(r"[\\/]Strata-(\d+\.\d+\.\d+)[\\/]", cfg_path or "")
    return "v" + m.group(1) if m else None


def strata_pin():
    """云碩驗證過的 Strata 版本（engines.json 的 strata）：{"tag","commit","repo","asset"}；沒有就 None。
    外層那一版留給已經出貨、不認得新家族設定檔的代理；看得懂新版的代理用next那一版。"""
    pins, _ = engine_pins()
    p = (pins or {}).get("strata")
    if not p:                                   # 線上清單還是沒有 Strata 的舊版：用隨附的那一份
        p = (bundled_pins() or {}).get("strata")
    if not p:
        return None
    p = {**p, **(p.get("next") or {})}
    s, repo = p["source"], p.get("repo") or STRATA_REPO
    urls = [f"https://github.com/{XC_REPO}/releases/download/{p['mirror']}/{s['name']}",
            f"{repo}/archive/refs/tags/{p['tag']}.tar.gz"]
    return {"tag": p["tag"], "commit": p.get("commit"), "repo": repo,
            "asset": {"name": s["name"], "size": s["size"], "digest": "sha256:" + s["sha256"],
                      "browser_download_url": urls[0], "urls": urls}}


def strata_src_dir(root, tag):
    return os.path.join(root, "Strata-" + tag.lstrip("v"))


def strata_python(terminal):
    """Strata 自己的 Python：setup 建的 .venv，或發行包內附的 python。"""
    cands = ((("python", "python.exe"), (".venv", "Scripts", "python.exe")) if OS == "windows"
             else (("python", "bin", "python3"), (".venv", "bin", "python")))
    return next((os.path.join(terminal, *c) for c in cands if os.path.isfile(os.path.join(terminal, *c))), None)


def strata_memory(reg=None, gpus=None):
    """(系統記憶體 GiB, 顯存 GiB)；統一記憶體的機器顯存就是系統記憶體，不重複算。"""
    reg = reg or registry()
    gpus = probe_gpus() if gpus is None else gpus
    ram = mem_stats()["total"] / GIB
    unified = OS == "darwin" or reg["machine"].get("memory_model", "discrete") != "discrete"
    vram = 0.0 if unified else sum((g.get("vram_total") or 0) for g in gpus) / GIB
    return round(ram, 1), round(vram, 1)


def strata_pick(ram, vram):
    """依 RAM＋顯存挑預設的（家族, 大小）。只是推薦，每一種都能選。
    96 GB 以上：獨立顯卡又有 80 GB 以上系統記憶體的，專家整份放得進記憶體，挑 4-bit 的 UD-IQ4_XS，其餘挑 IQ3_S；
    64 GB：IQ3_XXS；48 GB：IQ2_XS；32 GB：Coder（一半專家）；再小挑Inkling。級距比標示的少 2 GB，作業系統回報的總量會少一點。"""
    total = ram + vram
    if total >= 94:
        return ("unsloth", "UD-IQ4_XS") if vram and ram >= 80 else ("qwen", "IQ3_S")
    if total >= 62:
        return "qwen", "IQ3_XXS"
    if total >= 46:
        return "qwen", "IQ2_XS"
    if total >= 30:
        return "coder", "IQ1_M"
    return "inkling-2-mini", "SQ-15" if total >= 22 else "SQ-10"


def strata_vision_default(gpus):
    """看圖用哪裡算：Mac 交給 setup；NVIDIA 24 GB 以上的卡放顯示卡；其他（AMD、小卡、沒有卡）放 CPU，顯存留給專家。"""
    if OS == "darwin":
        return "yes"
    nv = [g for g in gpus if g.get("vendor") == "nvidia"]
    if nv and max((g.get("vram_total") or 0) for g in nv) / GIB >= 24:
        return "gpu"
    return "cpu"


def win_commit():
    """Windows 的認可上限（RAM＋分頁檔）與還剩多少，GiB；其他系統或讀不到回 None。"""
    if OS != "windows":
        return None
    try:
        import ctypes

        class MS(ctypes.Structure):
            _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong)] + \
                [(f, ctypes.c_ulonglong) for f in ("ullTotalPhys", "ullAvailPhys", "ullTotalPageFile", "ullAvailPageFile",
                                                    "ullTotalVirtual", "ullAvailVirtual", "ullAvailExtendedVirtual")]
        m = MS()
        m.dwLength = ctypes.sizeof(MS)
        if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(m)):
            return None
        return round(m.ullTotalPageFile / GIB, 1), round(m.ullAvailPageFile / GIB, 1)
    except (AttributeError, OSError):
        return None


def strata_commit_check(need_gib, ram, vram, commit):
    """Windows：這顆要放進系統記憶體的量，認可上限還剩不剩得下。回 None（夠）或要講給人聽的話。"""
    if not commit:
        return None
    need = max(8.0, need_gib - vram * 0.9) + 8.0
    if commit[1] >= need:
        return None
    return PAGEFILE_HINT.format(gb=int(need - commit[1] + commit[0] - ram + 1))


def strata_recommend():
    reg = registry()
    gpus = probe_gpus()
    ram, vram = strata_memory(reg, gpus)
    have = ram + vram - STRATA_RESERVE_GB
    pick = strata_pick(ram, vram)
    commit = win_commit()
    pin = strata_pin()
    root = strata_root(reg)
    free_gib, _ = disk_free(root if os.path.isdir(root) else HOME)
    vendors = {g.get("vendor") for g in gpus}
    families, sizes = [], []
    for fam, f in STRATA_FAMILIES.items():
        only = f["gpus"]
        families.append({"id": fam, "title": f["title"], "vendor": f["by"].split("・")[-1], "cn_origin": f["by"].startswith("中國"), "about": f["about"],
                         "gpu_note": f"這個家族只支援{'、'.join({'nvidia': 'NVIDIA', 'amd': 'AMD'}[v] for v in only)}的顯示卡，這台沒有"
                         if only and not vendors & set(only) else None})
        for model, (need, dl) in f["sizes"].items():
            sizes.append({"family": fam, "model": model, "ram_gib": need, "download_gib": round(dl * 1e9 / GIB, 1),
                          "recommended": (fam, model) == pick, "free": bool(STRATA_FREE_RX.search(model)),
                          "note": None if have >= need else "這台記憶體放不下整個模型，回答時會一直從硬碟讀，會慢很多",
                          "pagefile": strata_commit_check(need, ram, vram, commit)})
    slots = [{"id": s["id"], "kind": s.get("kind") or "empty", "model": s.get("model"),
              "ok": s.get("kind") != "strata" or bool(s.get("strata_managed"))} for s in reg["slots"]]
    return 200, {"ram_gib": ram, "vram_gib": vram, "pick": pick, "families": families, "sizes": sizes, "own_files": strata_own_files(reg),
                 "updates": strata_updates(reg, pin), "vision": strata_vision_default(gpus),
                 "root": root, "free_gib": free_gib, "tag": pin["tag"] if pin else None, "commit_gib": commit, "os": OS,
                 "context": 131072, "slots": slots, "install": strata_install_status()}


def strata_own_files(reg):
    """存放區與其他模型資料夾裡，看檔名像是Strata跑得動的檔。只是給人挑，能不能跑由Strata自己的掃描判斷。"""
    words = ("flash-next", *(f["file"] for f in STRATA_FAMILIES.values() if f["file"]))
    out = []
    for base in (gguf_root(reg), *model_dirs(reg)):
        for _, d in _walk_dirs(base, 3) if os.path.isdir(base) else []:
            for f in sorted(os.listdir(d)):
                low = f.lower()
                first = SHARD_RX.search(f[:-5]) if low.endswith(".gguf") else None
                if low.endswith((".gguf", ".strata")) and any(w in low for w in words) and not low.startswith(("mmproj", "mtp", "dflash")) \
                        and (not first or int(first.group(1)) == 1):
                    out.append(os.path.join(d, f))
    return out[:200]


def strata_updates(reg, pin):
    """xConsole裝的Strata欄位裡，版本比清單舊的：[{"slot", "from", "to"}]。"""
    def num(t):
        return tuple(int(x) for x in t.lstrip("v").split("."))
    out = []
    for sl in reg["slots"]:
        e = sl if sl.get("kind") == "strata" else (sl.get("engines") or {}).get("strata") or {}
        tag = strata_tag(e.get("config")) if sl.get("strata_managed") else None
        if tag and pin and num(tag) < num(pin["tag"]):
            out.append({"slot": sl["id"], "from": tag, "to": pin["tag"], "active": sl.get("kind") == "strata"})
    return out


def strata_set_arg(cfg, flag, value):
    """設定檔 args 裡某個參數改成 value（沒有就加上）；value 是 None 不動。"""
    if value is None:
        return
    args = cfg.setdefault("args", [])
    if flag in args[:-1]:
        args[args.index(flag) + 1] = str(value)
    else:
        args += [flag, str(value)]


def strata_vision(cfg):
    """這份設定有沒有開看圖。"""
    args = (cfg or {}).get("args") or []
    if strata_arg(cfg, ("--vision",)) == "off":
        return False
    return bool((cfg or {}).get("vision")) or any(f in args for f in ("--vision", "--vision-shard", "--mmproj")) \
        or any(v for k, v in (cfg or {}).items() if k.endswith(("_vision", "_mmproj")))


STRATA_NO_VISION = "_xc_images_off"


def strata_set_vision(cfg, on):
    """看圖元件載不載。關掉時把相關的設定與參數整組收起來放在設定檔裡，再打開時原樣放回去。"""
    kept = cfg.pop(STRATA_NO_VISION, None)
    if kept:
        cfg.update(kept["keys"])
        cfg["args"] = [*(cfg.get("args") or []), *kept["args"]]
    if on or not strata_vision(cfg):
        return
    args, rest, gone = list(cfg.get("args") or []), [], []
    while args:
        part = [args.pop(0)]
        if part[0] in ("--vision", "--vision-shard", "--mmproj"):
            if args and not str(args[0]).startswith("--"):
                part.append(args.pop(0))
            gone += part
        else:
            rest += part
    keys = {k: cfg.pop(k) for k in list(cfg) if k == "vision" or k.endswith(("_vision", "_mmproj"))}
    cfg["args"] = rest
    cfg[STRATA_NO_VISION] = {"keys": keys, "args": gone}


def strata_launch(cfg_path):
    """xConsole 管的 Strata 服務怎麼起：(argv, env, cwd)。設定檔就在 Strata 的 terminal 資料夾裡。"""
    raw = load_json(cfg_path, None)
    if not raw:
        raise ValueError(f"讀不到 {cfg_path}")
    term = os.path.dirname(os.path.abspath(cfg_path))
    py, server = strata_python(term), os.path.join(term, "serve", "server.py")
    if not py or not os.path.isfile(server):
        raise ValueError(f"{term} 不是完整的 Strata 安裝（找不到它的 Python 環境或 serve/server.py），請重新安裝")
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONHOME", "PYTHONPATH")}
    env.update(PYTHONUTF8="1", PYTHONUNBUFFERED="1", STRATA_REQUEST_LINES="1")   # 每個請求印一行，用量與速度從這裡算
    if OS == "linux":
        env["MALLOC_ARENA_MAX"] = "2"        # glibc 每條執行緒一個記憶體區，長時間服務會一直往上漲
    argv = [py, server, "--engine", "strata", "--config", os.path.abspath(cfg_path), "--port", str(int(raw.get("port") or 8080))]
    return argv, env, term


def launch_strata(cfg_path):
    """systemd 服務的進入點：exec 成 Strata 的服務程式（之後就是它本人，不多一層）。"""
    argv, env, cwd = strata_launch(cfg_path)
    os.chdir(cwd)
    os.execve(argv[0], argv, env)


def strata_unit(slot_id):
    if not SAFE_ID_RX.fullmatch(slot_id or ""):
        raise ValueError("欄位 id 不合法")
    return f"xc-{slot_id}-strata.service"


def ensure_strata_unit(slot_id, cfg_path):
    unit = strata_unit(slot_id)
    log = engine_file(slot_id, "-strata.log")
    if not SYSTEMD:
        SUP.define(unit, cfg_path, log, kind="strata")
        return unit
    write_user_unit(unit, f"[Unit]\nDescription=xConsole 欄位 {slot_id}：Strata\nAfter=network.target\n\n"
                          f"[Service]\nType=simple\nEnvironment=\"HOME={HOME}\"\nEnvironment=MALLOC_ARENA_MAX=2\n"
                          f"ExecStart={sys.executable} {os.path.abspath(__file__)} --launch-strata {cfg_path}\n"
                          f"Restart={'on-failure' if auto_restart_on() else 'no'}\nRestartSec=10\nTimeoutStopSec=60\n"
                          f"StandardOutput=append:{log}\nStandardError=inherit\n\n[Install]\nWantedBy=default.target\n")
    return unit


def strata_managed_unit(unit, slot_id):
    return bool(unit) and SAFE_ID_RX.fullmatch(slot_id or "") is not None and unit == strata_unit(slot_id)


def strata_install_status():
    st = load_json(STRATA_FILE, None) or {"state": "none"}
    if st.get("state") == "running" and not (_BUILD.get("thread_alive") and _BUILD.get("kind") == "strata"):
        st.update(state="interrupted", error="代理重新啟動過，安裝中斷了；按「繼續安裝」會從斷掉的地方接著下載", resumable=True)
        save_json(STRATA_FILE, st)
    st.pop("asset", None)
    return st


def strata_progress():
    st = strata_install_status()
    tail = [mask_keys(ln) for ln in tail_lines(st["log"], 40)] if st.get("log") and os.path.exists(st["log"]) else []
    return 200, {**st, "log_tail": tail}


def _strata_options(body, reg):
    """檢查網頁送來的安裝選項，回 (選項, None) 或 (None, 錯誤)。"""
    fam, model, own = body.get("family"), str(body.get("model") or ""), None
    if body.get("path"):
        real, err = _place_ok(body["path"], False, known_model_dirs())
        if err:
            return None, err
        if not (os.path.isdir(real) or os.path.isfile(real) and real.lower().endswith((".gguf", ".strata"))):
            return None, f"找不到 {real}，或它不是 .gguf／.strata 檔"
        label = re.sub(r"[\x00-\x1f<>]", "", str(body.get("label") or "")).strip()[:60]
        fam, model, own = None, "", {"path": real, "label": label or os.path.basename(real).rsplit(".", 1)[0]}
    elif fam not in STRATA_FAMILIES:
        return None, f"family 只能是 {'、'.join(STRATA_FAMILIES)}"
    elif model not in STRATA_FAMILIES[fam]["sizes"]:
        return None, f"{STRATA_FAMILIES[fam]['title']}沒有 {model[:40]} 這個大小"
    try:
        ctx = int(body.get("context") or 131072)
    except (TypeError, ValueError):
        return None, "context 要是整數"
    if not STRATA_CTX[0] <= ctx <= STRATA_CTX[1]:
        return None, f"context 要在 {STRATA_CTX[0]} 到 {STRATA_CTX[1]} 之間"
    vision = body.get("vision") or "no"
    if vision not in STRATA_VISION:
        return None, f"vision 只能是 {'、'.join(STRATA_VISION)}"
    if OS != "darwin" and vision == "yes":
        vision = strata_vision_default(probe_gpus())     # setup 的 --yes 不會自己開看圖，要明講用哪裡算
    target = body.get("slot") or "new"
    if target != "new":
        slot = next((s for s in reg["slots"] if s["id"] == target), None)
        if not slot:
            return None, f"沒有這個欄位：{target}"
        if slot.get("kind") == "strata" and not slot.get("strata_managed"):
            return None, "這個欄位跑的是另外手動裝的 Strata，xConsole 不改它；請選「新增欄位」"
        if slot.get("kind") not in (None, *GEN_KINDS):
            return None, "這個欄位是登記進來的服務，不能換成 Strata"
    return {"family": fam, "model": model, "context": ctx, "vision": vision, "target": target, "own": own}, None


def start_strata_update(body):
    """把一個欄位的Strata換成清單上的版本：同一顆模型、同樣的上下文與看圖，模型檔不重新下載。
    舊版留著，新版起不來就換回去；同一份Strata裡其他裝好的模型也一起帶到新版。"""
    reg = registry()
    sid = str((body or {}).get("slot") or "")
    up = next((u for u in strata_updates(reg, strata_pin()) if u["slot"] == sid), None)
    if not up:
        return 400, {"error": "這個欄位的Strata已經是最新版，或不是xConsole裝的"}
    if not up["active"]:
        return 400, {"error": "這個欄位現在跑的是別的引擎，先切回Strata再更新"}
    slot = next(s for s in reg["slots"] if s["id"] == sid)
    cfg = load_json(slot["config"], {}) or {}
    native = strata_arg(cfg, STRATA_NATIVE) or ""
    builds = [b for b in strata_builds(os.path.dirname(slot["config"])) if b["family"] in STRATA_FAMILIES and b["model"]]
    cur = next((b for b in builds if os.path.realpath(b["native"]) == os.path.realpath(native)), None)
    if not cur:
        return 400, {"error": "認不出這個欄位現在跑的是哪一種大小，請按「安裝 Strata」重新選一次"}

    def opts(b):
        vis = b["raw"].get("vision")
        on = strata_vision(b["raw"])
        return {"family": b["family"], "model": b["model"], "own": b["own"],
                "vision": "no" if not on else "yes" if OS == "darwin" else
                ("gpu" if vis.get("gpu") else "cpu") if isinstance(vis, dict) else strata_vision_default(probe_gpus())}
    ctx = int(strata_arg(cfg, STRATA_CTX_FLAGS, 131072))
    return _strata_begin(reg, {**opts(cur), "context": ctx, "target": sid, "update_from": up["from"],
                               "others": [{**opts(b), "context": ctx} for b in builds if b is not cur]}, 0.0)


def start_strata_install(body):
    reg = registry()
    opts, err = _strata_options(body or {}, reg)
    if err:
        return 400, {"error": err}
    need = 0.0 if opts["own"] else STRATA_FAMILIES[opts["family"]]["sizes"][opts["model"]][1] * 1e9 / GIB
    return _strata_begin(reg, opts, need)


def _strata_begin(reg, opts, need):
    src_override = os.environ.get("XCONSOLE_STRATA_SRC")       # 測試：用本機的 Strata 原始碼樹，不下載
    pin = strata_pin()
    if not pin and not src_override:
        return 502, {"error": "取不到云碩驗證過的 Strata 版本清單（engines.json），請確認代理是最新版"}
    tag = pin["tag"] if pin else "v0.0.0"
    root = strata_root(reg)
    try:
        os.makedirs(root, exist_ok=True)
    except OSError as ex:
        return 400, {"error": f"建立不了 Strata 的安裝資料夾 {root}：{explain_oserror(ex)}"}
    have = dir_size_gib(os.path.join(root, "Strata-data", "models"), opts["model"].lower()) if need else 0.0
    free_gib, _ = disk_free(root)
    if free_gib is not None and free_gib + have < need + 5:
        return 400, {"error": f"{root} 所在的磁碟只剩 {free_gib:.0f} GiB，這次要下載約 {max(need, 5):.0f} GiB；"
                              "請清出空間，或到「這台的設定」把 Strata 安裝位置改到別的磁碟"}
    with _BUILD_LOCK:
        if _BUILD.get("thread_alive"):
            k = _BUILD.get("kind")
            return 409, {"error": "Strata 已經在安裝了" if k == "strata" else f"這台正在安裝 {engine_name(k)}，等它裝完再裝"}
        os.makedirs(ENGINE_DIR, mode=0o700, exist_ok=True)
        log = engine_file("build", "-strata-install.log")
        open(log, "w").close()
        st = {"state": "running", "phase": "準備", "tag": tag, "root": root, "src": strata_src_dir(root, tag),
              "log": log, "started": time.time(), **opts, "asset": pin["asset"] if pin else None}
        save_json(STRATA_FILE, st)
        _BUILD.update(cancel=False, thread_alive=True, kind="strata", proc=None)
    threading.Thread(target=_strata_run, args=(st, src_override), daemon=True).start()
    return 200, {"ok": True, "tag": tag, "root": root, **opts}


def dir_size_gib(path, contains=""):
    """path 底下名稱含 contains 的子資料夾加起來多大（續傳時已經下載的部分不必再要一次空間）。"""
    total = 0
    try:
        for d in os.listdir(path):
            if contains in d.lower():
                for base, _, files in os.walk(os.path.join(path, d)):
                    total += sum(os.path.getsize(os.path.join(base, f)) for f in files)
    except OSError:
        pass
    return total / GIB


def cancel_strata_install():
    with _BUILD_LOCK:
        if not (_BUILD.get("thread_alive") and _BUILD.get("kind") == "strata"):
            return 409, {"error": "目前沒有在安裝 Strata"}
        _BUILD["cancel"] = True
        p = _BUILD.get("proc")
    if p and p.poll() is None:
        kill_tree(p.pid)
    return 200, {"ok": True}


def _strata_fetch_source(st, src_override, note):
    src = st["src"]
    if os.path.isfile(os.path.join(src, "terminal", "setup.py")):
        note(f"Strata {st['tag']} 的程式已經在 {src}，不必再下載")
        return
    tmp = src + ".part"
    shutil.rmtree(tmp, ignore_errors=True)
    if src_override:
        shutil.copytree(src_override, tmp, symlinks=False)
    else:
        dl = os.path.join(st["root"], ".download")
        os.makedirs(dl, exist_ok=True)
        arc = os.path.join(dl, st["asset"]["name"])
        fetch_asset(st["asset"], arc, 0, 5, note)
        os.makedirs(tmp)
        _safe_extract(arc, tmp)
        os.remove(arc)
        inner = [x for x in os.listdir(tmp) if not x.startswith(".")]
        if len(inner) == 1 and os.path.isdir(os.path.join(tmp, inner[0])):
            move_dir(os.path.join(tmp, inner[0]), tmp + "2")
            shutil.rmtree(tmp)
            os.replace(tmp + "2", tmp)
    if not os.path.isfile(os.path.join(tmp, "terminal", "setup.py")):
        shutil.rmtree(tmp, ignore_errors=True)
        raise RuntimeError("下載的 Strata 程式裡找不到 terminal/setup.py，上游的檔案結構可能改了，請回報云碩")
    if OS != "windows":
        for f in ("setup.sh", "update.sh"):
            if os.path.exists(os.path.join(tmp, f)):
                os.chmod(os.path.join(tmp, f), 0o700)
    os.replace(tmp, src)


def strata_setup_argv(opts):
    """非互動跑 Strata 自己的 setup。--no-start：裝完不要自己起服務，由 xConsole 接上欄位後再起。
    不在指令列帶金鑰：指令列看得到（ps、工作管理員），金鑰由 xConsole 之後寫進設定檔。"""
    args = ["--yes", "--no-start", "--no-browser", "--output", "jsonl", "--family", opts["family"],
            "--model", opts["model"], "--context", str(opts["context"]), "--vision", opts["vision"], *opts.get("own_args", [])]
    return strata_setup_cmd(args)


def strata_setup_cmd(args):
    if OS == "windows":
        return ["cmd.exe", "/d", "/c", "START-HERE.bat", *args]
    return own_scope(["/bin/sh", "setup.sh", *args])


def strata_child_env():
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONHOME", "PYTHONPATH")}
    env.update(PYTHONUTF8="1", PYTHONUNBUFFERED="1")
    return env


def strata_scan_own(st, note):
    """自備的模型檔：用Strata自己的掃描認出家族、大小與缺的配件，填回安裝選項。掃描只讀檔，不改也不搬。"""
    term = os.path.join(st["src"], "terminal")
    env, own = strata_child_env(), st["own"]
    if not strata_python(term):                      # 掃描要用Strata自己的Python環境，先讓setup把它建好
        subprocess.run(strata_setup_cmd(["--help"]), cwd=st["src"], stdin=subprocess.DEVNULL, capture_output=True, env=env, timeout=900)
    py = strata_python(term)
    if not py:
        raise RuntimeError("建立不了Strata的Python環境。請管理者在這台執行 sudo apt install python3-venv，再按「繼續安裝」")
    p = subprocess.run([py, "strata.py", "scan", own["path"], "--output", "json"], cwd=term, stdin=subprocess.DEVNULL,
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=900)
    try:
        got = json.loads(p.stdout)
    except ValueError:
        raise RuntimeError(f"掃描 {own['path']} 失敗：{(p.stderr or p.stdout).strip()[-200:]}") from None
    if got.get("choices"):
        raise RuntimeError("這個資料夾裡有好幾組模型，請直接選其中一個檔：" + "、".join(got["choices"][:5]))
    builds = [b for b in got.get("builds") or [] if b.get("family") in STRATA_FAMILIES]
    b = next((x for x in builds if x.get("can_start")), None)
    if not b:
        # Qwen4微調版常常只附主檔：共用的對照檔由Strata的安裝程式自己補，不算缺檔
        b = next((x for x in builds if x.get("custom") and x["family"] == "qwen4-35b-a3b" and not x.get("missing")), None)
        if b:
            note(f"這顆只有主檔，會另外下載Qwen4共用的對照檔（約{QWEN4_TABLE['size'] / GIB:.0f} GiB）")
    if not b:
        lack = [m.get("name") for x in builds for m in x.get("missing") or []]
        raise RuntimeError(f"還缺這些檔，放在同一個資料夾再試：{'、'.join(lack[:5])}" if lack else
                           "Strata認不出這個檔，它只跑清單裡那些家族的模型：" + "；".join(got.get("problems") or [])[:300])
    st.update(family=b["family"], model=b["model"])
    args = ["--gguf-dir", own["path"] if b.get("custom") or b["family"] in ("inkling-2-mini", "nemochonk") else got["folder"]]
    if b.get("custom"):
        args += ["--custom-label", own["label"]]
    if b["family"] == "qwen4-35b-a3b":
        args += [x for f in b.get("files") or [] if f["role"] in ("shard1", "shard2") for x in ("--gguf-file", f"{f['role']}={f['path']}")]
    st["own_args"] = args
    note(f"認出來了：{b.get('title')}，檔案留在原來的位置")


def strata_event(st, ev, note):
    """setup 的 --output jsonl 一行 → 更新安裝狀態。"""
    kind = ev.get("event")
    if kind == "step":
        st["step"] = f"第 {ev.get('n')} 步：{ev.get('title')}"
        note(st["step"])
    elif kind == "progress":
        done, total = int(ev.get("done_bytes") or 0), int(ev.get("total_bytes") or 0)
        st["download"] = {"label": str(ev.get("label") or "")[:160], "done": done, "total": total,
                          "pct": int(done * 100 / total) if total else None}
    elif kind in ("ok", "warning"):
        note(("注意：" if kind == "warning" else "") + str(ev.get("message") or ""))
        if kind == "warning":
            st["warnings"] = (st.get("warnings") or [])[-4:] + [str(ev.get("message") or "")[:300]]
    elif kind == "error":
        st["setup_error"] = {"message": str(ev.get("message") or "")[:500], "hint": str(ev.get("hint") or "")[:500],
                             "kind": ev.get("kind")}
        note(f"錯誤：{ev.get('message')}" + (f"（{ev.get('hint')}）" if ev.get("hint") else ""))
    elif kind == "done":
        st["exit_code"], st["run_config"] = ev.get("exit_code"), ev.get("run_config")


def _strata_setup(st, note, save):
    env = strata_child_env()
    kw = ({"creationflags": 0x08000000 | 0x00000200} if OS == "windows" else {"start_new_session": True})
    with open(st["log"], "ab") as errlog:
        p = subprocess.Popen(strata_setup_argv(st), cwd=st["src"], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                             stderr=errlog, env=env, **kw)
        with _BUILD_LOCK:
            _BUILD["proc"] = p
        last = 0.0
        for raw in p.stdout:
            line = raw.decode("utf-8", "replace").strip()
            if not line:
                continue
            try:
                ev = json.loads(line)
            except ValueError:
                ev = None
            if isinstance(ev, dict) and "event" in ev:
                strata_event(st, ev, note)
            else:
                note(line)                    # macOS 的 Metal 版 setup 不出 jsonl：照樣留在記錄裡
            if time.time() - last > 1:
                save()
                last = time.time()
        return p.wait()


def strata_fail_text(st, rc):
    """setup 失敗 → 講人話的原因與修法。"""
    tail = "\n".join(tail_lines(st["log"], 200)) if os.path.exists(st["log"]) else ""
    err = st.get("setup_error") or {}
    if OS == "windows" and PAGEFILE_RX.search(tail):
        return PAGEFILE_HINT.format(gb=64)
    if re.search(r"python3-venv|Python 3\.10\+ with venv|a terminal is required|could not create \.venv", tail):
        return "這台的 Python 缺 venv 模組，Strata 建不了自己的環境。請管理者在這台執行 sudo apt install python3-venv，再按「繼續安裝」"
    if re.search(r"No space left|disk is full|not enough space", tail, re.I):
        return "磁碟空間不夠了。清出空間後按「繼續安裝」，已經下載的部分不會重下"
    if re.search(r"Python could not be installed|winget", tail) and rc:
        return "這台沒有 Python 3.10 以上，自動安裝也沒成功。請安裝 64 位元的 Python 3.12（勾選加入 PATH）後按「繼續安裝」"
    if re.search(r"timed out|did not answer|Connection|URLError|HTTP Error 5\d\d", tail):
        return "下載中斷（連不上下載站或網路斷了）。按「繼續安裝」會從斷掉的地方接著下載"
    if err.get("message"):
        return f"Strata 安裝程式回報：{err['message']}" + (f"；建議：{err['hint']}" if err.get("hint") else "")
    return f"Strata 安裝程式結束碼 {rc}，詳細原因請看下方記錄"


def _strata_run(st, src_override=None):
    def note(text):
        with open(st["log"], "a", encoding="utf-8") as fh:
            fh.write(mask_keys(str(text)) + "\n")

    def save():
        save_json(STRATA_FILE, st)
    try:
        st["phase"] = "下載 Strata 程式"
        save()
        _strata_fetch_source(st, src_override, note)
        if _BUILD["cancel"]:
            raise RuntimeError("已取消")
        if st.get("own"):
            st["phase"] = "辨認你的模型檔"
            save()
            strata_scan_own(st, note)
        st["phase"] = "準備新版引擎" if st.get("update_from") else "下載模型與引擎"
        save()
        rc = _strata_setup(st, note, save)
        if _BUILD["cancel"]:
            raise RuntimeError("已取消；再按「繼續安裝」會從斷掉的地方接著下載")
        if rc != 0 or not st.get("run_config"):
            st["resumable"] = True
            raise RuntimeError(strata_fail_text(st, rc))
        st["phase"] = "接上欄位並啟動"
        save()
        code, out = strata_attach(st, st["run_config"])
        if code != 200:
            raise RuntimeError(out.get("error") or "接上欄位失敗")
        st.update(slot=out["slot"], model=out.get("model"),
                  api_model_name=out.get("api_model_name"), port=out.get("port"))
        note(f"完成：欄位 {out['slot']} 已改用 Strata（{out.get('model')}）")
        for i, other in enumerate(st.get("others") or [], 1):
            if _BUILD["cancel"]:
                break
            st["phase"] = f"把其他裝好的模型帶到新版（{i}/{len(st['others'])}）"
            save()
            sub = {**other, "src": st["src"], "log": st["log"]}
            try:
                if sub.get("own"):
                    strata_scan_own(sub, note)
                ok = _strata_setup(sub, note, save) == 0
            except (RuntimeError, OSError, subprocess.SubprocessError) as ex:
                note(str(ex))
                ok = False
            if not ok:
                st["warnings"] = (st.get("warnings") or [])[-4:] + [f"{other['model'] or other['own']['label']} 沒有帶到新版，要用時重新安裝一次"]
        strata_lock_cfgs(os.path.join(st["src"], "terminal"))
        st.update(state="done", phase="完成")
        if out.get("auto_key"):
            note("已自動配一把直連金鑰，別台電腦要帶金鑰才連得進來；要用時到「API串接」頁重新產生一把")
    except Exception as ex:  # noqa: BLE001
        st.update(state="cancelled" if _BUILD["cancel"] else "failed", error=str(ex)[:600])
        note(f"沒有完成：{ex}" if isinstance(ex, RuntimeError) else traceback.format_exc())
    st["ended"] = time.time()
    save()
    with _BUILD_LOCK:
        _BUILD.update(thread_alive=False, proc=None)


def strata_start_hint(slot):
    """Strata 起不來時，從服務輸出與引擎記錄找原因：Windows 分頁檔太小最常見。回要接在錯誤後面的一句話，或空字串。"""
    raw = load_json(slot.get("config") or "", None) or {}
    text = "\n".join(ln for p in (slot.get("log"), raw.get("log")) if p and os.path.exists(p) for ln in tail_lines(p, 200))
    if OS == "windows" and PAGEFILE_RX.search(text):
        return "；" + PAGEFILE_HINT.format(gb=64)
    last = last_log_line(text)
    return f"；記錄最後一行：{mask_keys(last)[:200]}" if last else ""


def strata_managed_cfg(base, slot, sid, context, reg):
    """從 setup 寫的那份設定衍生欄位自己的設定：埠、對外位址、金鑰、上下文、API 模型名稱一律由 xConsole 管，
    不依賴 setup 保留（重跑 setup 會把它們洗回預設）。"""
    cfg = json.loads(json.dumps(base))
    old = slot_config(slot) or {}
    prev = (load_json(slot["config"], {}) or {}) if slot.get("config") and slot.get("kind") in GEN_KINDS else {}
    if slot.get("kind") in FILE_KINDS:
        key = llama_key(prev)
    elif slot.get("kind") == "strata":
        key = _first_key(prev.get("api_key"))
    else:
        key = ""
    port = old.get("port") or slot.get("port") or _free_port(reg)
    if not port:
        raise RuntimeError("找不到可用的埠")
    host = prev.get("host") or ("127.0.0.1" if DESKTOP_AGENT else "0.0.0.0")
    key = key.strip() or lan_key(host, "", (prev.get("host") or "0.0.0.0") if prev else None) or ""
    cfg.update(port=int(port), host=host, log=engine_file(sid, "-strata-engine.log"))
    if key:
        cfg["api_key"] = key
    else:
        cfg.pop("api_key", None)
    if prev.get("max_tokens"):
        cfg["max_tokens"] = prev["max_tokens"]
    if slot.get("api_model_name"):
        cfg["model_name"] = slot["api_model_name"]
    strata_set_arg(cfg, strata_ctx_flag(cfg), context)
    return cfg


def strata_lock_cfgs(term):
    for f in os.listdir(term):
        if STRATA_CFG_RX.fullmatch(f) or f.startswith("xconsole-"):
            os.chmod(os.path.join(term, f), 0o600)        # setup 寫成 664，設定檔可能帶著金鑰


def strata_attach(st, run_config):
    """setup 寫好設定後，把欄位接上去：新欄位、空欄位、跑 llama.cpp 的欄位、或已經是 xConsole 管的 Strata 欄位。
    任何一步失敗，欄位整組還原成原本的樣子。回 (碼, {"slot", "model", ...})。"""
    term = os.path.realpath(os.path.join(st["src"], "terminal"))
    rc_path = os.path.realpath(run_config)
    if os.path.dirname(rc_path) != term or not STRATA_CFG_RX.fullmatch(os.path.basename(rc_path)):
        return 500, {"error": f"setup 回報的設定檔不在這次安裝的資料夾裡：{run_config}"}
    strata_lock_cfgs(term)
    base = load_json(rc_path, None)
    native = strata_arg(base, STRATA_NATIVE)
    if not native:
        return 500, {"error": "setup 寫的設定檔裡沒有模型檔的位置，無法接上欄位"}
    pack = strata_arg(base, ("--pack",)) or rc_path
    with REG_LOCK:
        reg = registry()
        if st["target"] == "new":
            taken = {s["id"] for s in reg["slots"]}
            sid = next(f"slot{i}" for i in range(1, 1000) if f"slot{i}" not in taken)
            reg["slots"].append({"id": sid, "role": "Strata", "tier": st["model"][:12], "model": base.get("model_name") or "Strata"})
            save_json(REGISTRY, reg)
            created = True
        else:
            sid, created = st["target"], False
        slot = next(s for s in reg["slots"] if s["id"] == sid)
        old = json.loads(json.dumps(slot))
    cfg_path = os.path.join(term, f"xconsole-{sid}.json")
    prev_cfg = load_json(cfg_path, None)
    try:
        mc = strata_managed_cfg(base, slot, sid, st["context"], reg)
    except RuntimeError as ex:
        return 500, {"error": str(ex)}
    save_json(cfg_path, mc)
    os.chmod(cfg_path, 0o600)
    unit = ensure_strata_unit(sid, cfg_path)
    strata_fields = {"strata_managed": True, "log": engine_file(sid, "-strata.log")}

    def put(fields):
        with REG_LOCK:
            r = registry()
            for sl in r["slots"]:
                if sl["id"] == sid:
                    sl.clear()
                    sl.update(fields)
            save_json(REGISTRY, r)

    def undo():
        sysctl(unit, "stop")
        sysctl(unit, "disable", timeout=30)
        if prev_cfg is None:
            os.remove(cfg_path)
        else:
            save_json(cfg_path, prev_cfg)
        if created:
            with REG_LOCK:
                r = registry()
                r["slots"] = [s for s in r["slots"] if s["id"] != sid]
                save_json(REGISTRY, r)
        else:
            put(old)

    if old.get("kind") in FILE_KINDS:
        put({**old, **strata_fields, "engines": {**(old.get("engines") or {}), "strata": {"unit": unit, "config": cfg_path}}})
        code, out = back_to_strata(sid, pack, native)
        if code != 200:                      # back_to_strata 已經換回原本的引擎；只要把這次加的欄位資訊拿掉
            put(old)
            return code, out
    else:
        put({**old, **strata_fields, "kind": "strata", "unit": unit, "config": cfg_path, "port": mc["port"]})
        sysctl(unit, "enable", timeout=30)
        # 同一份 Strata：換模型失敗時 set_model 會自己換回原本那顆；新欄位、空欄位與換版本的，原本的不在這個資料夾裡
        moved = old.get("kind") == "strata" and os.path.realpath(old["config"]) != os.path.realpath(cfg_path)
        code, out = set_model(sid, pack, native, revert=old.get("kind") == "strata" and not moved)
        if code != 200:
            if moved:
                put(old)
                ensure_strata_unit(sid, old["config"])
                sysctl(unit, "reset-failed", timeout=20)
                sysctl(unit, "restart")
                back_ok, _ = wait_healthy(old, seconds=900)
                out = {**out, "reverted": True, "restored_ok": back_ok, "error": (out.get("error") or "新版起不來") + "；已換回原本的版本"
                       + ("" if back_ok else "，但它還沒起來，請查記錄")}
            elif old.get("kind") != "strata":
                undo()
            return code, out
    return 200, {"slot": sid, "model": out.get("model"), "api_model_name": out.get("api_model_name"), "port": mc["port"],
                 "auto_key": bool(mc.get("api_key")) and old.get("kind") not in GEN_KINDS}


# ---------------------------------------------------------------- Basalt：安裝、下載模型、啟動與換模型
# 只跑自己的 .basalt 檔，只支援 NVIDIA Blackwell 世代（RTX 50 系列、DGX Spark、RTX Spark 筆電）；RTX 40 系列走社群移植版。
# 版本釘在程式裡而不放 engines.json：舊版代理看到不認得的引擎會整份清單不用，連 llama.cpp 都拿不到新版。
# 欄位的設定檔跟 llama.cpp 欄位用同一組鍵（埠、名稱、金鑰檔），啟動時才轉成 Basalt 自己的格式，
# API 串接、金鑰與區網設定因此走同一條路。
BASALT_BUILDS = {
    "basalt": {"tag": "v0.12.0", "name": "Basalt", "base": "https://github.com/jesdga95/basalt/releases/download/v0.12.0/", "assets": {
        "linux-x86_64": ("basalt-v0.12.0-linux-x64.tar.gz", 88526560, "c8366c300cf896b3bf5221b9a15a52dae27735c1429af51ae7b4712e5f948244"),
        "linux-aarch64": ("basalt-v0.12.0-linux-arm64.tar.gz", 85413390, "90a45fb1c242c5e9cdc1ffe568cdab10bcc05a08d92501acb020b53fe53410e4"),
        "windows-x86_64": ("basalt-v0.12.0-windows-x64.zip", 83197970, "80cb6ca543be672c2c8e9bbd63cfaf6680dfaf6cd9686bf8a2d43c2adaf626a8"),
        "windows-aarch64": ("basalt-v0.12.0-windows-arm64.zip", 80598407, "da57167f61ac09960415403832fba00fb7cae7e7e32e098903de5ccac2eb9bca")}},
    "ada": {"tag": "v0.8.2", "name": "Basalt（RTX 40社群版）", "assets": {
        "linux-x86_64": ("basalt-ada-v0.8.2-linux-x64.tar.gz", 113433384, "b384e3321d12928291a1624cfab455cbca445939b47fda12d0faf23b7300a593")},
        "base": "https://github.com/ilfarpro/basalt-ada/releases/download/untagged-e64b14709b19a8bed6d1/"},
}
BASALT_CUBLAS_BASE = "https://developer.download.nvidia.com/compute/cuda/redist/libcublas/"
BASALT_CUBLAS = {
    "linux-x86_64": ("linux-x86_64/libcublas-linux-x86_64-13.11.0.59-archive.tar.xz", 803143824,
                     "ac479efa183ae2e7913b4fe13299ad5c093613b525f88e55433d9c7ffda04ed1"),
    "linux-aarch64": ("linux-sbsa/libcublas-linux-sbsa-13.11.0.59-archive.tar.xz", 1025022508,
                      "098ae392605094a4eefef012fe39b1dabdb8df9e92639e1d997c946d6f1b3d20"),
    "windows-x86_64": ("windows-x86_64/libcublas-windows-x86_64-13.11.0.59-archive.zip", 382834265,
                       "4519f1f5e6db7659b2b586cdfbdffa27a1f67366b47f62adbf31a41b8c088ee8"),
    "windows-aarch64": ("windows-arm64/libcublas-windows-arm64-13.11.0.59-archive.zip", 221069119,
                        "a5ecda39bcd7b39cf376cf4c7fce69582c5fc0196c2edd9be3c2243d8cd42f45"),
}
BASALT_CUBLAS_RX = re.compile(r"(?:.*/)?(libcublas(?:Lt)?\.so\.13)\.[\d.]+|(?:.*/)?(cublas(?:Lt)?64_13\.dll)")
# 對口型用不到、只有這裡的引擎要的平台
UV_MORE = {
    "windows-aarch64": ("uv-aarch64-pc-windows-msvc.zip", 15906291, "c01879cbb34ff21add63abe9a3ff44ce164eebf630b559b9a0fc3776604a86b9"),
    "darwin-aarch64": ("uv-aarch64-apple-darwin.tar.gz", 14775736, "9e859ab62a9ad9a37ad8f33bb6982fd1529f1d6cd166355b77eb30fec703a5e5"),
}
BASALT_INSTALL_GIB = 6.0           # 程式、cuBLAS（解壓前後都要放）、Python 環境
BASALT_OVER_GIB, BASALT_VISION_GIB = 1.5, 2.0      # 權重與 KV 以外的固定用量、開看圖時多占的量
BASALT_KV_RX = re.compile(r"fp16|fp8|int8|nvfp4")
_K = 1024
# 家族 → 名稱、KV 可選精度與每個 token 占的位元組（第一個是建議值）、最長上下文、看圖、放不下的專家能不能改放系統記憶體、
# 不必載進記憶體的表（留在硬碟，GB）
BASALT_FAMILIES = {
    "gemma4-31b": ("Gemma 4 31B", {"fp8": 27 * _K, "fp16": 54 * _K}, 262144, True, False, 0),
    "gemma4-26b": ("Gemma 4 26B A4B", {"fp8": 8 * _K, "fp16": 16 * _K}, 262144, True, True, 0),
    "gemma4-12b": ("Gemma 4 12B", {"fp8": 8 * _K, "fp16": 16 * _K}, 262144, False, False, 0),
    "glimmer": ("Muse Glimmer 1.5 30B", {"int8": 7066, "fp8": 6656, "fp16": 13 * _K, "nvfp4": 3789}, 1048576, True, False, 0),
    "inkling2": ("Inkling 2 Mini", {"fp8": 16 * _K, "nvfp4": 10 * _K, "int8": 18 * _K, "fp16": 32 * _K}, 1048576, True, True, 0),
    "mistral5": ("Mistral 5 Nano", {"fp8": 528 * 8, "int8": 530 * 8, "fp16": 1056 * 8}, 1048576, True, True, 0),
    "qwen4-35b": ("Qwen4 35B A3B", {"int8": 2 * _K, "nvfp4": _K, "fp16": 4 * _K}, 1048576, True, True, 10.7),
    "qwen36-35b": ("Qwen3.6 35B A3B", {"int8": 10548, "nvfp4": 5632, "fp16": 20 * _K}, 262144, True, False, 0),
    "qwen38-27b": ("Qwen3.8 27B", {"int8": 33 * _K, "nvfp4": 18 * _K, "fp16": 64 * _K}, 262144, True, False, 0),
    "qwen38-fn": ("Qwen3.8 Flash Next", {"int8": 1056, "nvfp4": 528, "fp16": 2048}, 262144, True, True, 0),
    "deepseek41": ("DeepSeek V4.1 Flash", {"fp8": 920, "fp16": 3200}, 1048576, True, True, 150.2),
    "hy41": ("Hy4.1 flash", {"fp16": 14950, "fp8": 8806}, 1048576, True, True, 0),
    "hy4": ("Hy4 flash", {"fp8": 8806, "fp16": 14950}, 1048576, True, True, 0),
    "ernie55": ("ERNIE 5.5 Flash", {"fp8": 4608, "fp16": 8909}, 1048576, False, True, 0),
}
_BJ = "jesdga/"
# (家族, 來源 repo, 檔名, 位元組數, 這一檔的說明)；照非中國來源在前、由小到大排
BASALT_MODELS = [
    ("gemma4-12b", _BJ + "Gemma-4-Basalt", "Gemma-4-12B-it-F8.basalt", 14386134288, "16 GB顯示卡就能跑"),
    ("gemma4-26b", _BJ + "Gemma-4-Basalt", "Gemma-4-26B-A4B-it-NVFP4-F8.basalt", 18425226881, "回答快、能看圖，24 GB顯示卡很合適"),
    ("glimmer", _BJ + "Muse-Glimmer-1.5-Basalt", "Muse-Glimmer-1.5-30B-NVFP4.basalt", 19307681408, "長文件與看圖，24 GB顯示卡"),
    ("inkling2", _BJ + "Inkling-2-Mini-Basalt", "Inkling-2-Mini-NVFP4-MX8.basalt", 19606374189, "推理型，24 GB顯示卡"),
    ("gemma4-31b", _BJ + "Gemma-4-Basalt", "Gemma-4-31B-it-NVFP4-F8.basalt", 26128119876, "品質最好的Gemma 4，要32 GB顯示卡"),
    ("mistral5", _BJ + "Mistral-5-Nano-Basalt", "Mistral-5-Nano-Preview-MXFP4.basalt", 59214119810, "放不下的專家改放系統記憶體，建議64 GB以上"),
    ("qwen38-27b", _BJ + "Qwen3.8-27B-Basalt", "Qwen3.8-27B-QUASAR-NVFP4.basalt", 21149505930, "24 GB以上顯示卡"),
    ("qwen36-35b", _BJ + "Qwen3.6-35B-A3B-Basalt", "Qwen3.6-35B-A3B-NVFP4.basalt", 22642604981, "24 GB以上顯示卡"),
    ("qwen4-35b", _BJ + "Qwen4-35B-A3B-Basalt", "Qwen4-35B-A3B-NVFP4.basalt", 34384266513, "程式與工具呼叫強，16 GB顯示卡起"),
    ("qwen4-35b", _BJ + "Qwen4-35B-A3B-Basalt", "Qwen4-35B-A3B-MXFP8.basalt", 61871688510, "8位元，品質較好"),
    *(("qwen38-fn", _BJ + "Qwen3.8-Flash-Next-Basalt", f"Qwen3.8-FN-{q}.basalt", n, d) for q, n, d in (
        ("UD-IQ1_S", 70405386113, "最省記憶體"), ("UD-IQ1_M", 72032776054, "省記憶體"), ("UD-IQ2_XS", 79859347594, "2位元"),
        ("UD-IQ3_XXS", 87602085467, "3位元"), ("UD-IQ4_XS", 97645345884, "約4位元"), ("UD-Q4_K_XL", 115307561176, "4位元"),
        ("NVFP4-DQ6_K", 131681979197, "4位元加6位元"), ("NVFP4-DQ8", 132367747589, "4位元加8位元"),
        ("UD-Q5_K_XL", 162260697835, "5位元"), ("UD-Q6_K_XL", 173138625260, "6位元"), ("Q8_0", 192197543485, "8位元，品質最好"))),
    ("hy4", _BJ + "Hy4-flash-Basalt", "Hy4-flash-NVFP4.basalt", 158746168309, "大型模型，系統記憶體要128 GB以上"),
    ("hy41", _BJ + "Hy4.1-flash-Basalt", "Hy4.1-flash-NVFP4.basalt", 158758767345, "大型模型，系統記憶體要128 GB以上"),
    ("ernie55", "florian862-art/ERNIE-5.5-Flash-Preview-Basalt", "ERNIE-5.5-Flash-Preview-MXFP4.basalt", 166719235602, "大型模型，建議192 GB系統記憶體"),
    ("deepseek41", _BJ + "DeepSeek-V4.1-Flash-1214-Basalt", "DeepSeek-V4.1-Flash-1214-UD-IQ1_M.basalt", 259957052610, "大型模型，硬碟要留260 GB"),
    ("deepseek41", _BJ + "DeepSeek-V4.1-Flash-1017-Basalt", "DeepSeek-V4.1-Flash-1017-UD-IQ1_M.basalt", 259973824987, "1017版"),
    ("deepseek41", _BJ + "DeepSeek-V4.1-Flash-1017-Basalt", "DeepSeek-V4.1-Flash-1017-UD-IQ2_XXS.basalt", 285468901981, "1017版，2位元"),
    ("deepseek41", _BJ + "DeepSeek-V4.1-Flash-1017-Basalt", "DeepSeek-V4.1-Flash-1017-NVFP4.basalt", 428417220228, "1017版，4位元"),
    *(("deepseek41", "florian862-art/DeepSeek-V4.1-Flash-1214-STQ-Basalt", f"DeepSeek-V4.1-Flash-1214-STQ-{q}.basalt", n, d) for q, n, d in (
        ("2.250bpw", 334067602651, "RTX 40社群版可用"), ("2.750bpw", 368041465051, "RTX 40社群版可用，品質較好"))),
]
# RTX 40 社群版只驗證過這幾顆
BASALT_ADA_FILES = {"Qwen3.8-FN-UD-Q4_K_XL.basalt", "Qwen3.8-FN-UD-Q5_K_XL.basalt", "Qwen3.8-FN-UD-Q6_K_XL.basalt",
                    "DeepSeek-V4.1-Flash-1214-STQ-2.250bpw.basalt", "DeepSeek-V4.1-Flash-1214-STQ-2.750bpw.basalt"}
BASALT_DRIVER_MIN = (580, 95, 5)
BASALT_ALT = "一般的GGUF模型照樣可以用llama.cpp在這台跑"


def basalt_root(reg=None):
    """Basalt 的程式與模型放在存放區旁邊（~/models/gguf → ~/models/basalt），換存放區就跟著換磁碟。"""
    return os.path.join(os.path.dirname(gguf_root(reg or registry())), "basalt")


def nvidia_compute():
    """每張 NVIDIA 卡的世代（compute capability）與驅動版本：[{"id","name","cap","driver","vram_gib"}]。"""
    rc, out, _ = sh(["nvidia-smi", "--query-gpu=index,name,compute_cap,driver_version,memory.total", "--format=csv,noheader,nounits"], timeout=15)
    cards = []
    for line in (out or "").splitlines() if rc == 0 else []:
        f = [x.strip() for x in line.split(",")]
        if len(f) < 5 or not re.fullmatch(r"\d+\.\d+", f[2]):
            continue
        drv = tuple(int(x) for x in re.findall(r"\d+", f[3])[:3])
        cards.append({"id": f[0], "name": f[1], "cap": tuple(int(x) for x in f[2].split(".")), "driver": drv, "driver_text": f[3],
                      "vram_gib": round(float(f[4]) / 1024, 1) if re.fullmatch(r"[\d.]+", f[4]) else 0.0})
    return cards


def glibc_version():
    try:
        m = re.fullmatch(r"glibc (\d+)\.(\d+).*", os.confstr("CS_GNU_LIBC_VERSION") or "")
    except (AttributeError, OSError, ValueError):       # Windows、macOS 沒有這一項
        m = None
    return (int(m.group(1)), int(m.group(2))) if m else None


def basalt_support(cards=None, plat=None, libc=...):
    """這台能不能用 Basalt。回 {"ok","variant","gpus","reason","alternative","experimental"}；不能用時 reason 是給人看的一句話。"""
    plat = plat or _lip_plat() or ""
    cards = nvidia_compute() if cards is None else cards
    no = {"ok": False, "variant": None, "gpus": [], "experimental": False, "alternative": BASALT_ALT}
    if not cards:
        return {**no, "reason": "Basalt只支援NVIDIA顯示卡（RTX 50系列、DGX Spark、RTX Spark筆電，RTX 40系列有社群版），這台沒有偵測到"}
    arm = plat.endswith("aarch64")
    main = [c for c in cards if c["cap"] == ((12, 1) if arm else (12, 0))]
    ada = [c for c in cards if c["cap"] == (8, 9)]
    variant, use = ("basalt", main) if main else ("ada", ada) if ada else (None, [])
    if not variant:
        return {**no, "reason": f"{cards[0]['name']}不在支援範圍：Basalt要RTX 50系列、DGX Spark或RTX Spark筆電，RTX 40系列有社群版"}
    if plat not in BASALT_BUILDS[variant]["assets"]:
        return {**no, "reason": "RTX 40系列的社群版目前只有Linux能直接安裝，Windows版的作者還沒有提供安裝檔" if variant == "ada"
                else f"Basalt沒有提供這個系統的版本（{plat or OS}）"}
    drv, text = use[0]["driver"], use[0]["driver_text"]
    need = (616,) if plat == "windows-aarch64" else BASALT_DRIVER_MIN if OS == "linux" or plat.startswith("linux") else (580,)
    if drv < need:
        return {**no, "reason": f"NVIDIA驅動是{text}，太舊了；請更新到{'.'.join(str(x) for x in need)}以上再回來安裝",
                "alternative": "更新驅動之前，" + BASALT_ALT}
    if plat.startswith("linux") and drv[0] == 615 and drv < (615, 71, 9):
        return {**no, "reason": f"NVIDIA驅動{text}有已知問題，Basalt會卡住不動；請更新到615.71.09以上", "alternative": "更新驅動之前，" + BASALT_ALT}
    libc = glibc_version() if libc is ... else libc
    if plat.startswith("linux") and libc and libc < (2, 38):
        return {**no, "reason": f"這台的系統函式庫（glibc {libc[0]}.{libc[1]}）太舊，要2.38以上，也就是Ubuntu 24.04或更新的版本"}
    return {"ok": True, "variant": variant, "gpus": [{"id": c["id"], "name": c["name"], "vram_gib": c["vram_gib"]} for c in use],
            "reason": "", "alternative": "", "experimental": variant == "ada"}


def basalt_installed(reg=None):
    return engine_installed(basalt_root(reg))


def basalt_cmd(folder):
    return [os.path.join(folder, "bin", "basalt" + EXE)]


def basalt_env(folder):
    """cuBLAS 放在程式旁邊：Linux 靠 LD_LIBRARY_PATH；Windows 找 DLL 會先看執行檔所在資料夾，不必設。"""
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONHOME", "PYTHONPATH")}
    env.update(PYTHONUTF8="1", PYTHONUNBUFFERED="1")
    if OS == "linux":
        env["LD_LIBRARY_PATH"] = os.path.join(folder, "cublas") + (os.pathsep + env["LD_LIBRARY_PATH"] if env.get("LD_LIBRARY_PATH") else "")
    return env


def basalt_info(name, path=None, size=None):
    """一個 .basalt 檔的資料。表裡有的照表；使用者自己放進來的用保守的預設值。"""
    row = next((r for r in BASALT_MODELS if r[2] == name), None)
    fam = row[0] if row else ""
    title, kvs, top, vision, ram_ok, on_disk = BASALT_FAMILIES.get(fam, (name[:-len(".basalt")], {"fp16": 32 * _K}, 131072, False, False, 0))
    size = size if size is not None else row[3]
    quant = re.search(r"(UD-I?Q\w+|NVFP4[\w-]*|MXFP\w+|STQ-[\d.]+bpw|Q8_0|F8)\.basalt$", name)
    words = f"{title} {name}".lower()
    return {"engine": "basalt", "id": name, "file": name, "path": path, "family": fam or None, "name": title,
            "quant": quant.group(1) if quant else None, "repo": row[1] if row else None, "size_gib": round(size / GIB, 1),
            "load_gib": round(max(1.0, (size - on_disk * 1e9) / GIB), 1), "about": row[4] if row else "自己放進來的檔案",
            "ctx_train": top, "kv_options": list(kvs), "kv_bpt": kvs, "vision": vision, "experts_in_ram": ram_ok,
            "ada": name in BASALT_ADA_FILES, "cn_origin": any(c in words for c in (*CN_ORIGIN, "hy4"))}


def basalt_models(reg=None):
    """已下載的 .basalt 檔。"""
    d = os.path.join(basalt_root(reg), "models")
    names = sorted(f for f in (os.listdir(d) if os.path.isdir(d) else []) if f.endswith(".basalt"))
    return [basalt_info(f, os.path.join(d, f), os.path.getsize(os.path.join(d, f))) for f in names]


def basalt_kv(m, want=None):
    return want if want in m["kv_bpt"] else m["kv_options"][0]


def basalt_layout(m, kv, ctx, par, vision, cap, unified):
    """放不放得下、各占多少（GiB，KV 另計）。cap：這張卡能給模型用的量。
    回 {"ok","vram","ram","spill","max_ctx"}；放不下時 max_ctx 是縮短上下文能到多少（0＝怎麼縮都放不下）。"""
    bpt = m["kv_bpt"][kv] * par
    over = BASALT_OVER_GIB + (BASALT_VISION_GIB if vision else 0)
    need, kvg = m["load_gib"] + over, bpt * ctx / GIB
    room = cap - need
    top = min(m["ctx_train"], int(max(0, room) * GIB / bpt) // 1024 * 1024)
    if unified or kvg <= room:
        return {"ok": True, "vram": round(need, 1), "ram": 2.0, "spill": 0.0, "max_ctx": top}
    if m["experts_in_ram"] and cap - over - kvg >= 4:
        spill = need + kvg - cap
        return {"ok": True, "vram": round(cap - kvg, 1), "ram": round(spill + 4, 1), "spill": round(spill, 1), "max_ctx": m["ctx_train"]}
    return {"ok": False, "vram": round(need, 1), "ram": 2.0, "spill": 0.0, "max_ctx": top if top >= 4096 else 0}


def basalt_plans(m, sup, mm, fl):
    """執行頁的試算：每種 KV 精度、每種上下文放不放得下（照整張卡的容量，不是現在剩多少）。"""
    unified = mm != "discrete"
    cap = ram_pool()["total_gib"] - fl["ram"] if unified else max((g["vram_gib"] for g in sup["gpus"]), default=0) - fl["vram"]
    steps = [c for c in (*RUN_CTX, 262144, 524288, 1048576) if c <= m["ctx_train"]]
    out = {}
    for kv in m["kv_options"]:
        rows = []
        for c in steps:
            lay = basalt_layout(m, kv, c, 1, False, cap, unified)
            kvg = m["kv_bpt"][kv] * c / GIB
            ok = lay["ok"] and (not unified or lay["vram"] + kvg <= cap)
            rows.append({"ctx": c, "ok": ok, "vram_gib": round(lay["vram"] + kvg, 1), "ram_gib": lay["ram"], "spill_gib": lay["spill"]})
        out[kv] = rows
    return out


def _basalt_cublas(archive, dest):
    """從 cuBLAS 的壓縮檔只取執行要用的兩個函式庫（整包解開要好幾 GB）。"""
    import tarfile
    import zipfile
    os.makedirs(dest, mode=0o700, exist_ok=True)
    got = set()

    def put(name, src):
        with open(os.path.join(dest, name), "wb") as fh:
            shutil.copyfileobj(src, fh)
        got.add(name)
    if archive.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            for n in z.namelist():
                m = BASALT_CUBLAS_RX.fullmatch(n)
                if m and m.group(2):
                    with z.open(n) as src:
                        put(m.group(2), src)
    else:
        with tarfile.open(archive) as t:
            for mem in t:
                m = BASALT_CUBLAS_RX.fullmatch(mem.name) if mem.isfile() else None
                if m and m.group(1):
                    put(m.group(1), t.extractfile(mem))
    if len(got) != 2:
        raise RuntimeError("cuBLAS的壓縮檔裡找不到需要的兩個函式庫，來源的檔案結構可能改了")


def _install_step(argv, env, note, cwd=None):
    """跑一個安裝步驟；取消時把整棵行程樹停掉。回 (結束碼, 輸出)。"""
    kw = {"creationflags": 0x08000000 | 0x00000200} if OS == "windows" else {"start_new_session": True}
    with tempfile.TemporaryFile() as out:
        p = subprocess.Popen([str(a) for a in argv], stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT, env=env, cwd=cwd, **kw)
        with _BUILD_LOCK:
            _BUILD["proc"] = p
        rc = p.wait()
        out.seek(0)
        text = out.read().decode("utf-8", "replace")
    for ln in text.splitlines()[-40:]:
        note(ln)
    if _BUILD["cancel"]:
        raise RuntimeError("已取消；再按「安裝」會從斷掉的地方接著下載")
    return rc, text


def _engine_uv(root, note):
    uv = os.path.join(root, "tools", "uv" + EXE)
    if os.path.isfile(uv):
        return uv
    name, size, sha = {**LIP_UV, **UV_MORE}[_lip_plat()]
    arc, tmp = os.path.join(root, "download", name), os.path.join(root, "tools", ".uv")
    fetch_asset({"name": name, "size": size, "digest": "sha256:" + sha, "browser_download_url": LIP_UV_BASE + name}, arc, 0, 1, note)
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    _safe_extract(arc, tmp)
    os.replace(os.path.join(_unwrap(tmp), "uv" + EXE), uv)
    os.chmod(uv, 0o700)
    shutil.rmtree(tmp, ignore_errors=True)
    os.remove(arc)
    return uv


def basalt_doctor(folder, env, note=lambda _t: None):
    """問 Basalt 自己：驅動、顯示卡、cuBLAS、Python 環境齊不齊。回 (可以用嗎, 沒過的項目的說明)。"""
    rc, text = _install_step([*basalt_cmd(folder), "doctor", "--json"], env, note, cwd=folder)
    try:
        d = json.loads(text[text.index("{"):text.rindex("}") + 1])
    except ValueError:
        return False, win_exit_hint(rc) or (text.strip().splitlines() or [f"結束碼 {rc}"])[-1][:200]
    bad = [str(c.get("message") or c.get("id")) for c in d.get("checks") or [] if c.get("status") == "fail"]
    return bool(d.get("ok")) and not bad, "；".join(bad)[:400]


def start_basalt_install():
    if os.environ.get("XCONSOLE_BASALT_SRC"):                     # 測試：用本機的假程式，不下載
        sup = {"ok": True, "variant": "basalt"}
    else:
        sup = basalt_support()
    if not sup["ok"]:
        return 400, {"error": sup["reason"], "alternative": sup["alternative"]}
    root, build = basalt_root(), BASALT_BUILDS[sup["variant"]]
    try:
        os.makedirs(root, exist_ok=True)
    except OSError as ex:
        return 400, {"error": f"建立不了資料夾{root}：{explain_oserror(ex)}"}
    return _start_install("basalt", root, BASALT_INSTALL_GIB, {"variant": sup["variant"], "tag": build["tag"]},
                          f"{sup['variant']}-{build['tag'].lstrip('v')}", _basalt_make)


def _basalt_make(st, part, dest, note, phase):
    build, plat, root, dl = BASALT_BUILDS[st["variant"]], _lip_plat(), st["root"], os.path.join(st["root"], "download")
    if os.environ.get("XCONSOLE_BASALT_SRC"):
        shutil.copytree(os.environ["XCONSOLE_BASALT_SRC"], part)
        _place(part, dest)
    else:
        phase("下載Basalt程式")
        name, size, sha = build["assets"][plat]
        arc = os.path.join(dl, name)
        fetch_asset({"name": name, "size": size, "digest": "sha256:" + sha, "browser_download_url": build["base"] + name}, arc, 0, 10, note)
        phase("下載NVIDIA計算函式庫（cuBLAS）")
        path, csize, csha = BASALT_CUBLAS[plat]
        carc = os.path.join(dl, os.path.basename(path))
        fetch_asset({"name": os.path.basename(path), "size": csize, "digest": "sha256:" + csha,
                     "browser_download_url": BASALT_CUBLAS_BASE + path}, carc, 10, 70, note)
        phase("解壓縮")
        _unpack_into(arc, part)
        _basalt_cublas(carc, os.path.join(part, "bin" if OS == "windows" else "cublas"))
        if OS == "windows":
            win_crt_fill(os.path.join(part, "bin"))
        phase("準備Python環境")
        # 環境裡記的是絕對路徑：先搬到最後的位置再建，建好之後就不能再搬
        _place(part, dest)
        rc, text = _install_step([_engine_uv(root, note), "sync", "--frozen", "--no-dev", "--project", dest], {**basalt_env(dest), **_uv_env(root)}, note, cwd=dest)
        if rc != 0:
            raise RuntimeError("Python環境建不起來：" + (text.strip().splitlines() or [f"結束碼{rc}"])[-1][:240])
    phase("檢查能不能用")
    ok, why = basalt_doctor(dest, basalt_env(dest), note)
    if not ok:
        raise RuntimeError(f"裝好了，但Basalt自己的檢查沒過：{why}")
    return {"variant": st["variant"]}


def _place(part, dest):
    """換上新的那一份；到這一步才刪同版本的舊檔，下載失敗時原本能用的還在。"""
    shutil.rmtree(dest, ignore_errors=True)
    move_dir(part, dest)


def _unpack_into(arc, part):
    """解開引擎的壓縮檔放到part；bin底下的檔只給自己讀、寫、執行。"""
    tmp = part + ".x"
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp)
    _safe_extract(arc, tmp)
    move_dir(_unwrap(tmp), part)
    shutil.rmtree(tmp, ignore_errors=True)
    for f in os.listdir(os.path.join(part, "bin")) if OS != "windows" else []:
        os.chmod(os.path.join(part, "bin", f), 0o700)


def _uv_env(root):
    return {"UV_PYTHON_INSTALL_DIR": os.path.join(root, "tools", "python"), "UV_CACHE_DIR": os.path.join(root, "tools", "cache"),
            "UV_NO_CONFIG": "1", "UV_PYTHON_PREFERENCE": "only-managed", "UV_HTTP_TIMEOUT": "300"}


def _install_file(kind):
    return os.path.join(STATE_DIR, f"{kind}-install.json")


def _start_install(kind, root, need_gib, st, name, make):
    """一鍵安裝引擎的共同骨架（Basalt、Magnitude、MLX）：一次裝一套、檢查空間、背景執行、進度寫進檔案。
    make(st, part, dest, note, phase) 把程式放到dest並確認能用，回要記下來的資料；name是engine底下的資料夾名稱。"""
    title = engine_name(kind)
    free_gib, _ = disk_free(root)
    if free_gib is not None and free_gib < need_gib:
        return 400, {"error": f"{root}所在的磁碟只剩{free_gib:.0f} GiB，安裝{title}要先有{need_gib:.0f} GiB；請清出空間，或把存放區換到別的磁碟"}
    with _BUILD_LOCK:
        if _BUILD.get("thread_alive"):
            k = _BUILD.get("kind")
            return 409, {"error": f"{title}已經在安裝了" if k == kind else f"這台正在安裝{engine_name(k)}，等它裝完再裝"}
        os.makedirs(ENGINE_DIR, mode=0o700, exist_ok=True)
        log = engine_file("build", f"-{kind}-install.log")
        open(log, "w").close()
        st = {"state": "running", "phase": "準備", **st, "root": root, "log": log, "started": time.time()}
        save_json(_install_file(kind), st)
        _BUILD.update(cancel=False, thread_alive=True, kind=kind, proc=None)
    threading.Thread(target=_install_run, args=(kind, st, name, make), daemon=True).start()
    return 200, {"ok": True, **{k: st[k] for k in ("tag", "variant") if k in st}}


def cancel_engine_install(kind):
    with _BUILD_LOCK:
        if not (_BUILD.get("thread_alive") and _BUILD.get("kind") == kind):
            return 409, {"error": f"目前沒有在安裝{engine_name(kind)}"}
        _BUILD["cancel"] = True
        p = _BUILD.get("proc")
    if p and p.poll() is None:
        kill_tree(p.pid)
    return 200, {"ok": True}


def _install_run(kind, st, name, make):
    def note(text):
        with open(st["log"], "a", encoding="utf-8") as fh:
            fh.write(mask_keys(str(text)) + "\n")

    def phase(text):
        if _BUILD["cancel"]:
            raise RuntimeError("已取消；再按「安裝」會從斷掉的地方接著下載")
        st["phase"] = text
        save_json(_install_file(kind), st)
        note(text)
    root = st["root"]
    dest = os.path.join(root, "engine", name)
    part, dl = dest + ".part", os.path.join(root, "download")
    try:
        for d in (dl, os.path.join(root, "tools"), os.path.join(root, "models"), os.path.dirname(dest)):
            os.makedirs(d, exist_ok=True)
        shutil.rmtree(part, ignore_errors=True)
        meta = make(st, part, dest, note, phase)
        save_json(os.path.join(dest, ".xc-ok"), {**meta, "tag": st["tag"], "at": int(time.time())})
        # 舊版留到新版確認能用才刪；正在跑的那份在 Windows 刪不掉，下次安裝再清
        for d in os.listdir(os.path.dirname(dest)):
            if os.path.join(os.path.dirname(dest), d) != dest:
                shutil.rmtree(os.path.join(os.path.dirname(dest), d), ignore_errors=True)
        shutil.rmtree(dl, ignore_errors=True)
        st.update(state="done", phase="完成")
        note(f"完成：{engine_name(kind)}可以用了，接著" + ("選一顆模型" if kind == "magnitude" else "下載一顆模型"))
    except Exception as ex:  # noqa: BLE001
        if not os.path.exists(os.path.join(dest, ".xc-ok")):
            shutil.rmtree(dest, ignore_errors=True)
        shutil.rmtree(part, ignore_errors=True)
        st.update(state="cancelled" if _BUILD["cancel"] else "failed", error=str(ex)[:600])
        note(f"沒有完成：{ex}" if isinstance(ex, RuntimeError) else traceback.format_exc())
    st["ended"] = time.time()
    save_json(_install_file(kind), st)
    with _BUILD_LOCK:
        _BUILD.update(thread_alive=False, proc=None)


def install_state(kind):
    """安裝進度：狀態、百分比、記錄最後幾行。代理重啟過就標成中斷。"""
    st = load_json(_install_file(kind), None) or {"state": "none"}
    if st.get("state") == "running" and not (_BUILD.get("thread_alive") and _BUILD.get("kind") == kind):
        st.update(state="interrupted", error="代理重新啟動過，安裝中斷了；再按「安裝」會從斷掉的地方接著下載")
        save_json(_install_file(kind), st)
    tail = [mask_keys(x) for x in tail_lines(st["log"], 40)] if st.get("log") and os.path.exists(st["log"]) else []
    pct = next((int(m.group(1)) for x in reversed(tail) if (m := re.match(r"\[\s*(\d+)%\]", x))), None)
    return {**{k: v for k, v in st.items() if k != "root"}, "pct": pct, "log_tail": tail}


def engine_installed(root):
    """root底下裝好的那一份：{"dir","tag",…}，沒有就None。同時有好幾版時取最後裝的。"""
    base = os.path.join(root, "engine")
    found = []
    for d in (os.listdir(base) if os.path.isdir(base) else []):
        ok = os.path.join(base, d, ".xc-ok")
        meta = load_json(ok, None)
        if meta:
            found.append((os.path.getmtime(ok), {**meta, "dir": os.path.join(base, d)}))
    return max(found, key=lambda x: x[0])[1] if found else None


def basalt_status():
    """推理引擎頁與執行頁要的全部資料：能不能用、裝了哪一版、可下載與已下載的模型、安裝進度。"""
    reg = registry()
    sup, inst = basalt_support(), basalt_installed(reg)
    have = {m["id"]: m for m in basalt_models(reg)}
    mm, fl = reg["machine"].get("memory_model", "discrete"), floors(reg["machine"])
    jobs = {f[3]: j for j in downloads_list() for f in j.get("files") or [] if isinstance(f, list) and j.get("basalt")}
    rows = []
    for fam, repo, name, size, _about in BASALT_MODELS:
        m = have.get(name) or basalt_info(name, size=size)
        if sup.get("variant") == "ada" and not m["ada"]:
            continue
        rows.append({**m, "downloaded": name in have, "plans": basalt_plans(m, sup, mm, fl) if sup["ok"] else None,
                     "job": {k: jobs[name].get(k) for k in ("id", "state", "done", "total", "error")} if name in jobs else None})
    rows += [{**m, "downloaded": True, "plans": basalt_plans(m, sup, mm, fl) if sup["ok"] else None, "job": None}
             for n, m in have.items() if not any(r["id"] == n for r in rows)]
    build = BASALT_BUILDS[sup["variant"]] if sup.get("variant") else BASALT_BUILDS["basalt"]
    free_gib, _ = disk_free(basalt_root(reg) if os.path.isdir(basalt_root(reg)) else HOME)
    return 200, {"support": sup, "installed": inst, "latest": build["tag"], "update": bool(inst and sup["ok"] and (inst["tag"], inst["variant"]) != (build["tag"], sup["variant"])),
                 "root": basalt_root(reg), "free_gib": free_gib, "models": rows,
                 "install": install_state("basalt")}


def start_basalt_download(name, token=""):
    """下載一個 .basalt 檔。走跟 GGUF 同一條下載（續傳、核對 SHA-256、一次一個）。"""
    row = next((r for r in BASALT_MODELS if r[2] == name), None)
    if not row:
        return 400, {"error": "這個檔不在Basalt的模型清單內"}
    dest = os.path.join(basalt_root(), "models")
    os.makedirs(dest, exist_ok=True)
    final = inside(dest, name)
    if os.path.exists(final):
        return 400, {"error": "這顆已經下載過了"}
    part = os.path.getsize(final + ".part") if os.path.exists(final + ".part") else 0
    need, (free_gib, _) = (row[3] - part) / GIB, disk_free(dest)
    if free_gib is not None and need + 10 >= free_gib:
        return 400, {"error": f"磁碟不夠：還要{need:.0f} GiB，只剩{free_gib:.0f} GiB（另外保留10 GiB）"}
    with _DL_LOCK:
        if any(j["state"] in ("running", "queued") for j in _DL.values()):
            return 409, {"error": "已經有一個下載在進行，一次只下載一個，避免把網路與磁碟塞滿"}
        jid = secrets.token_hex(4)
        _DL[jid] = {"id": jid, "repo": row[1], "stem": name[:-len(".basalt")], "folder": "basalt", "files": [[row[1], name, "basalt", name]],
                    "dest": dest, "total": 0, "done": 0, "state": "queued", "created": int(time.time()), "error": None, "basalt": True,
                    "_token": token, "_cancel": False}
    threading.Thread(target=_download_job, args=(jid, dest), daemon=True).start()
    return 200, {"ok": True, "id": jid, "size_gib": round(row[3] / GIB, 1)}


def delete_basalt_model(name):
    m = next((x for x in basalt_models() if x["id"] == name), None)
    if not m:
        return 404, {"error": "沒有這顆Basalt模型"}
    if basalt_users().get(os.path.abspath(m["path"])):
        return 409, {"error": "有欄位正在使用這顆，先換成別的模型再刪"}
    os.remove(m["path"])
    return 200, {"ok": True, "freed_gib": m["size_gib"]}


def basalt_library(reg, loads):
    """模型庫與執行頁的 Basalt 清單：已下載的，加上每種精度與上下文的試算。"""
    models = basalt_models(reg)
    if not models:
        return []
    sup, users, speeds = basalt_support(), basalt_users(reg), reg.get("speed") or {}
    mm, fl = reg["machine"].get("memory_model", "discrete"), floors(reg["machine"])
    for m in models:
        key = os.path.abspath(m["path"])
        m.update(in_use=users.get(key), load_sec=loads.get(key), measured_tok_s=(speeds.get(key) or {}).get("tok_s"),
                 plans=basalt_plans(m, sup, mm, fl) if sup["ok"] else None)
    return models


def basalt_users(reg=None):
    """模型檔 → 用它的欄位。"""
    return {os.path.abspath((load_json(s["config"], {}) or {}).get("model") or ""): s["id"]
            for s in (reg or registry())["slots"] if s.get("kind") == "basalt" and s.get("config")}


def basalt_config(path):
    """欄位設定 → 跟其他引擎同一組鍵（上下文、KV、埠、名稱），准入與畫面共用。"""
    raw = load_json(path, None)
    if not raw:
        return None
    m = basalt_info(os.path.basename(raw.get("model") or "x.basalt"), size=int(raw.get("size") or 0))
    kv = basalt_kv(m, raw.get("kv"))
    return {"max_context": int(raw.get("ctx") or 32768), "kv": kv, "kv_grow": False, "parallel": int(raw.get("parallel") or 1),
            "expert_cache": None, "resident_budget_gib": 0.0, "fit_max_tokens": True, "port": raw.get("port"), "model_name": raw.get("alias"),
            "exe": None, "kv_bytes_per_cell": m["kv_bpt"][kv], "_native": raw.get("model"), "_pack": None, "engine": "basalt",
            "thinking": raw.get("reasoning") or "auto", "vision": bool(raw.get("vision")), "lan": raw.get("host") != "127.0.0.1"}


def basalt_native(raw):
    """轉成 Basalt 自己的設定格式（第 2 版）。金鑰不寫進去，用檔案給。"""
    gpu = (raw.get("gpus") or [0])[0]
    entry = {"model": raw["model"], "alias": raw["alias"], "gpu": int(gpu), "kv": raw["kv"], "max-context": int(raw["ctx"]), "fit-max-tokens": True}
    if int(raw.get("parallel") or 1) > 1:
        entry["max-running"] = int(raw["parallel"])
    if raw.get("vision"):
        entry["vision"] = int(gpu)
    if raw.get("reasoning") == "off":
        entry["reasoning-effort"] = "none"
    fam = basalt_info(os.path.basename(raw["model"]), size=0)["family"]
    host = raw.get("host") or "127.0.0.1"
    names = sorted({n for n in (socket.gethostname(), socket.gethostname().split(".")[0] + ".local") if n}) if host != "127.0.0.1" else []
    return {"version": 2, "models": [entry], "engine": {"resident-experts": True} if fam in ("qwen38-fn", "qwen4-35b") else {},
            "server": {"host": host, "port": int(raw["port"]), "open": False, "request-lines": True, **({"allowed-host": names} if names else {})}}


def basalt_launch(cfg_path):
    """服務怎麼起：(argv, env, cwd)。每次啟動都重寫一份 Basalt 格式的設定，改了欄位設定一定會生效。"""
    raw, inst = load_json(cfg_path, None), basalt_installed()
    if not raw:
        raise ValueError(f"讀不到 {cfg_path}")
    if not inst:
        raise ValueError("Basalt還沒安裝，或安裝的資料夾不見了；請到「推理引擎」重新安裝")
    native = cfg_path[:-len(".json")] + "-native.json"
    save_json(native, basalt_native(raw))
    os.chmod(native, 0o600)
    argv = [*basalt_cmd(inst["dir"]), "serve", "--config", native]
    if raw.get("api_key_file"):
        argv += ["--api-key-file", raw["api_key_file"]]
    return argv, basalt_env(inst["dir"]), inst["dir"]


def exec_engine(launch, cfg_path):
    """systemd服務的進入點：exec成引擎本人。"""
    argv, env, cwd = launch(cfg_path)
    if cwd:
        os.chdir(cwd)
    os.execve(argv[0], argv, env)


def side_unit(slot_id, kind):
    """Basalt、Magnitude、MLX 各用自己的服務名稱，欄位換引擎時新舊兩個服務才不會混在一起。"""
    if not SAFE_ID_RX.fullmatch(slot_id or ""):
        raise ValueError("欄位 id 不合法")
    return f"xc-{slot_id}-{kind}.service"


def ensure_side_unit(slot_id, kind, cfg_path):
    unit, log = side_unit(slot_id, kind), engine_file(slot_id, f"-{kind}.log")
    if not SYSTEMD:
        SUP.define(unit, cfg_path, log, kind=kind)
        return unit
    # 結束碼 78＝設定跑不了（例：放不下），重開幾次都一樣，不要一直重啟
    write_user_unit(unit, f"[Unit]\nDescription=xConsole 欄位 {slot_id}：{engine_name(kind)}\nAfter=network.target\n\n"
                          f"[Service]\nType=simple\nEnvironment=\"HOME={HOME}\"\n"
                          f"ExecStart={sys.executable} {os.path.abspath(__file__)} --launch-{kind} {cfg_path}\n"
                          f"Restart={'on-failure' if auto_restart_on() else 'no'}\nRestartPreventExitStatus=78\nRestartSec=10\nTimeoutStopSec=60\n"
                          f"StandardOutput=append:{log}\nStandardError=inherit\n\n[Install]\nWantedBy=default.target\n")
    return unit


def engine_fail_hint(text):
    """記錄裡最後一行像錯誤的話；沒有就取最後一行。"""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    return mask_keys(next((ln for ln in reversed(lines) if re.search(r"error|refus|cannot|failed|out of memory|錯誤", ln, re.I)), lines[-1] if lines else ""))[:240]


def _swap_open(reg, slot, cards, lan, thinking):
    """換引擎前先記下欄位現在的樣子，並決定要沿用什麼（埠、金鑰、區網、思考模式）。"""
    cfg, alive = slot_config(slot) or {}, _alive(slot)
    if cfg.get("embedding"):
        cfg = {**cfg, "max_context": None}                # 嵌入模型的長度對聊天模型沒有意義
    reclaim = _usage_reclaim(json.loads(json.dumps(slot))) if slot.get("unit") and alive else (0.0, 0.0)
    raw = (load_json(slot["config"], {}) or {}) if slot.get("config") and slot.get("kind") in GEN_KINDS else {}
    key = _first_key(raw.get("api_key")) if slot.get("kind") == "strata" else llama_key(raw) if raw else ""
    if lan is not None:
        host = "0.0.0.0" if lan else "127.0.0.1"
    elif DESKTOP_AGENT and not raw.get("lan_chosen"):
        host = "127.0.0.1"
    else:
        host = raw.get("host") or "0.0.0.0"
    auto_key = new_api_key() if host != "127.0.0.1" and not key else None      # 這幾套引擎沒有金鑰就不對區網開放
    return {"cfg": cfg, "alive": alive, "enabled": unit_enabled(slot["unit"]) if slot.get("unit") else False, "raw": raw,
            "reclaim": reclaim, "back": card_split(reclaim[0], slot.get("gpu_ids"), cards),
            "port": cfg.get("port") or slot.get("port") or _free_port(reg), "host": host, "key": auto_key or key, "auto_key": auto_key,
            "lan_chosen": lan is not None or bool(raw.get("lan_chosen")),
            "thinking": thinking or (raw.get("reasoning") if slot.get("kind") in FILE_KINDS else None) or ("off" if DESKTOP_AGENT else "auto")}


def _swap_result(sw, kind, m, raw):
    return {"ok": True, "engine": kind, "model": m["name"], "quant": m["quant"], "api_model_name": raw["alias"], "port": int(sw["port"]),
            "ctx": raw["ctx"], "switched_engine": sw["old_kind"] not in (None, kind), "gpus": raw["gpus"], "thinking": sw["thinking"],
            "lan": sw["host"] != "127.0.0.1", **({"api_key": sw["auto_key"]} if sw["auto_key"] else {})}


def _swap_run(slot, sw, kind, m, raw, more, force, limit):
    """把欄位換到 kind 這個引擎：寫設定、准入、停舊的、起新的、等它好；任何一步失敗就整組換回原本的設定。
    回 (准入結果, None) 或 (None, (狀態碼, 內容))。"""
    slot_id, old, old_unit, old_alive = slot["id"], json.loads(json.dumps(slot)), slot.get("unit"), sw["alive"]
    sw["old_kind"], port, reclaim = old.get("kind"), int(sw["port"]), sw["reclaim"]
    cfg_path = engine_file(slot_id, f"-{kind}.json")
    prev_cfg, prev_key = load_json(cfg_path, None), load_text(engine_file(slot_id, ".key"))
    raw.update(host=sw["host"], port=port, api_key_file=write_llama_key(slot_id, sw["key"]),
               **({"reasoning": sw["thinking"]} if sw["thinking"] != "auto" else {}), **({"lan_chosen": True} if sw["lan_chosen"] else {}))
    save_json(cfg_path, raw)
    os.chmod(cfg_path, 0o600)
    unit, log = ensure_side_unit(slot_id, kind, cfg_path), engine_file(slot_id, f"-{kind}.log")
    _load_begin(slot_id, m["path"], log, unit, port)
    engines = dict(slot.get("engines") or {})
    if slot.get("kind") == "strata":
        engines["strata"] = {"unit": old_unit, "config": slot.get("config")}

    def put(fields):
        with REG_LOCK:
            r = registry()
            for sl in r["slots"]:
                if sl["id"] == slot_id:
                    sl.clear()
                    sl.update(fields)
            save_json(REGISTRY, r)

    def undo(msg, code=500, extra=None, restart_old=True):
        if old_unit != unit:
            sysctl(unit, "stop")
            sysctl(unit, "disable", timeout=30)
        elif not old_alive:
            sysctl(unit, "stop")
        if prev_cfg is not None:
            save_json(cfg_path, prev_cfg)
        write_llama_key(slot_id, (prev_key or "").strip())
        put(old)
        back_ok = True
        if old_unit and sw["enabled"]:
            sysctl(old_unit, "enable", timeout=30)
        if old_unit and old_alive and restart_old:
            sysctl(old_unit, "reset-failed", timeout=20)
            sysctl(old_unit, "restart")
            back_ok, _ = wait_healthy(old, seconds=600)
        _load_end(slot_id, False, msg)
        return None, (code, {"error": msg + ("，已換回原本的設定" if old_unit else "，欄位維持空的") + ("" if back_ok else "，但原本的服務還沒起來，請查記錄"),
                             "reverted": True, "restored_ok": back_ok, **(extra or {})})

    fields = {k: v for k, v in old.items() if k not in ("gpu_ids", "cpu_moe", "actual", "quant")}
    put({**fields, "kind": kind, "unit": unit, "config": cfg_path, "engines": engines, "port": port, "log": log,
         "model": m["name"], "quant": m["quant"], **more})
    other = old_unit and old_unit != unit and old_alive
    verdict = admit(slot_id, extra_free=reclaim if other else None, reclaim_cards=sw["back"])
    if not verdict["allow"] and not force:
        return undo("記憶體不夠", 409, {"admit": verdict}, restart_old=False)

    used = gpu_used_gib()
    if old_unit and old_alive:
        sysctl(old_unit, "stop")
    if old_unit and old_unit != unit and sw["enabled"]:
        sysctl(old_unit, "disable", timeout=30)
    if old_alive:
        wait_vram_released(used, reclaim[0])
    sysctl(unit, "reset-failed", timeout=20)
    sysctl(unit, "enable", timeout=30)
    _load_mark(slot_id)
    sysctl(unit, "restart")
    t0 = time.time()
    ok, why = wait_healthy(_slot(slot_id), seconds=limit)
    if not ok:
        with _LOAD_LOCK:
            hint = engine_fail_hint(_load_log(dict(_LOAD.get(slot_id) or {})))
        return undo(f"{m['name']}載不起來（{why}{'；' + hint if hint else ''}）")
    record_load(m["path"], time.time() - t0, kind)
    with REG_LOCK:
        r = registry()
        for sl in r["slots"]:
            if sl["id"] == slot_id:
                sl.pop("api_last_test", None)
        r["measure"].pop(slot_id, None)
        save_json(REGISTRY, r)
    _load_end(slot_id, True)
    watchdog_clear(slot_id)
    return verdict, None


def set_basalt_model(slot_id, name, ctx=None, force=False, gpus=..., thinking=None, lan=None, kv=None, vision=None, parallel=None):
    """把欄位換成一顆 .basalt 模型。原本跑什麼引擎都可以；任何一步失敗就整組換回原本的設定。"""
    reg = registry()
    slot = next((x for x in reg["slots"] if x["id"] == slot_id), None)
    if not slot:
        return 404, {"error": f"沒有這個欄位：{slot_id}"}
    if not SAFE_ID_RX.fullmatch(slot_id) or slot.get("kind") not in (None, *GEN_KINDS) or (slot.get("unit") and not slot.get("kind")):
        return 400, {"error": "這個欄位跑的不是語言模型引擎，不能換成Basalt"}
    if thinking not in (None, "auto", "on", "off") or not isinstance(lan, (bool, type(None))) or not isinstance(vision, (bool, type(None))) \
            or (kv is not None and not BASALT_KV_RX.fullmatch(str(kv))):
        return 400, {"error": "執行設定的格式不對"}
    inst = basalt_installed(reg)
    if not inst:
        return 400, {"error": "這台還沒安裝Basalt，請先到「推理引擎」安裝"}
    m = next((x for x in basalt_models(reg) if x["id"] == name), None)
    if not m:
        return 400, {"error": "這顆還沒下載，或不在Basalt的模型資料夾裡"}
    if inst["variant"] == "ada" and not m["ada"]:
        return 400, {"error": "RTX 40系列的社群版跑不了這一顆，請改用標示「RTX 40可用」的模型"}
    sup = basalt_support()
    cards = pools(reg, hardware())["gpus"]
    usable = [g["id"] for g in sup["gpus"]] or [str(c["id"]) for c in cards]
    want, err = pick_gpus(slot.get("gpu_ids") if gpus is ... else gpus, cards)
    if err:
        return 400, {"error": err}
    sel = [str(c) for c in want or [] if str(c) in usable]
    if want and len(sel) != 1:
        return 400, {"error": "Basalt一次用一張卡，請只選一張支援的顯示卡"}
    sw = _swap_open(reg, slot, cards, lan, thinking)
    if not sw["port"]:
        return 500, {"error": "找不到可用的埠"}
    raw0, old_cfg, reclaim, back = sw["raw"], sw["cfg"], sw["reclaim"], sw["back"]
    if not sel and cards:
        sel = [str(max((c for c in cards if str(c["id"]) in usable), key=lambda c: c["free_gib"] + back.get(str(c["id"]), 0), default=cards[0])["id"])]
    kv = basalt_kv(m, kv or (raw0.get("kv") if slot.get("kind") == "basalt" else None))
    par = int(parallel or old_cfg.get("parallel") or 1)
    if vision is None:
        vision = bool(raw0.get("vision", True)) if slot.get("kind") == "basalt" else True
    vision = vision and m["vision"]
    unified, fl = reg["machine"].get("memory_model", "discrete") != "discrete", floors(reg["machine"])
    card = next((c for c in cards if str(c["id"]) in sel), None)
    cap = (ram_pool()["free_gib"] + sum(reclaim) - fl["ram"]) if unified else (card["free_gib"] + back.get(str(card["id"]), 0) - fl["vram"]) if card else 0
    full = ram_pool()["total_gib"] - fl["ram"] if unified else (card or {}).get("total_gib", 0) - fl["vram"]
    asked = ctx is not None
    ctx = max(4096, min(int(ctx or old_cfg.get("max_context") or 32768), m["ctx_train"]))
    lay = basalt_layout(m, kv, ctx, par, vision, cap, unified)
    notes = []
    if not lay["ok"] and vision:
        slim = basalt_layout(m, kv, ctx, par, False, cap, unified)
        if slim["ok"]:
            lay, vision = slim, False
            notes.append("顯示記憶體不夠同時放看圖元件，這次先關掉看圖")
    if not lay["ok"] and not asked and lay["max_ctx"]:
        ctx = lay["max_ctx"]
        lay = basalt_layout(m, kv, ctx, par, vision, cap, unified)
        notes.append(f"上下文縮成{ctx:,}才放得下")
    if not lay["ok"] and not force:
        tip = f"上下文縮到{lay['max_ctx']:,}以下就放得下" if lay["max_ctx"] else "請換小一點的模型" + ("，或先停掉其他佔用記憶體的程式" if cap < full - 1 else "")
        text = f"{m['name']}要約{lay['vram'] + kv_gib(m, kv, ctx, par):.0f} GiB顯示記憶體，現在能用的只有{max(0, cap):.0f} GiB；{tip}"
        return 409, {"error": text, "admit": {"allow": False, "reasons": [text], "warnings": [], "kv_note": None, "pools": {}}}

    alias = slot.get("api_model_name") or _slug(name[:-len(".basalt")])
    raw = {"engine": "basalt", "model": m["path"], "size": os.path.getsize(m["path"]), "ctx": ctx, "kv": kv,
           "parallel": par, "alias": alias, "gpus": sel, "vision": vision}
    verdict, err = _swap_run(slot, sw, "basalt", m, raw, {
        "est_vram_gib": lay["vram"], "est_ram_gib": lay["ram"], "caps": model_caps(slot, {"vision": vision, "thinking": True}),
        **({"gpu_ids": sel} if sel and len(cards) > 1 else {})}, force, 1800)
    if err:
        return err
    return 200, {**_swap_result(sw, "basalt", m, raw), "kv": kv, "vision": vision, "spill_gib": lay["spill"],
                 "est_vram_gib": lay["vram"], "kv_gib": round(kv_gib(m, kv, ctx, par), 2), "warnings": (verdict.get("warnings") or []) + notes}


def kv_gib(m, kv, ctx, par=1):
    return m["kv_bpt"][kv] * ctx * par / GIB


# ---------------------------------------------------------------- Magnitude 與 MLX：閘口、安裝、模型、啟動
# 兩套引擎本身都不適合直接對外：MLX 沒有金鑰，而且請求裡寫別的模型名稱就會去載那一顆；Magnitude 的同一個埠還有
# 下載、刪檔、改設定的管理 API。所以引擎只聽 127.0.0.1 的隨機埠，由代理自己的閘口站在欄位的埠上：
# 驗金鑰、只放行對話用的幾條路徑、模型名稱與網址圖片由閘口決定，引擎那一層不必信任請求內容。
MAG_REPO = "https://github.com/magnitudedev/magnitude"
MAG_PLATS = {"darwin-aarch64": "darwin-arm64", "darwin-x86_64": "darwin-x64", "linux-aarch64": "linux-arm64-gnu", "linux-x86_64": "linux-x64-gnu",
             "windows-aarch64": "windows-arm64-msvc", "windows-x86_64": "windows-x64-msvc"}
# 它認得的 GGUF 架構（同一架構裡也可能有它不支援的設定，那種要等引擎自己說）
MAG_ARCHS = {"llama", "qwen35", "qwen35moe", "qwen4exp", "gemma4", "lfm2", "lfm2moe", "lfm3", "nemotron_h_moe", "muse-glimmer", "inkling2",
             "inkling2_loop", "deepseek41", "glm5-next", "ergo", "nemochonk", "mistral5"}
MAG_OVER_GIB = 0.5                 # 比 llama.cpp 的估法多占的固定用量
MAG_MEASURE_GIB = 4.0              # 第一次在一台機器上載入時，它會先量顯示卡的速度，這段期間多占的系統記憶體
MAG_STAGES = {"queued": "準備中，第一次要先量這台的速度，會久一點", "preparing": "準備模型", "initializing": "啟動模型", "loading_weights": "讀取模型", "finalizing": "快好了",
              "compiling": "正在替這台的顯示卡編譯，第一次要好幾分鐘，之後會快很多", "optimizing": "正在替這台的顯示卡調整，第一次要好幾分鐘，之後會快很多"}
MLX_PY = "3.12"
MLX_OVER_GIB = 1.5                 # 權重與 KV 以外的固定用量
MLX_MAX_TOKENS = 8192              # 請求沒寫上限時最多生成多少（引擎自己的預設是512，回答會斷在一半）
MLX_EXT = (".safetensors", ".json", ".jinja", ".txt", ".model", ".tiktoken")       # 只抓資料檔；.py 一律不抓
GATE_ALT = "一般的GGUF模型照樣可以用llama.cpp在這台跑"
GATE_INSTALL_GIB = {"magnitude": 1.5, "mlx": 2.5}
# (repo名稱, 版本, 位元組, 名稱, 國家・廠商, 授權, 說明)；照非中國來源在前、由小到大排，第一個是建議的起點
MLX_MODELS = [
    ("granite-4.0-h-1b-4bit", "a5a21e23f01a461f501dcd2b7a34c9efc6fba6a6", 833194668, "Granite 4.0 H 1B", "美國・IBM", "Apache-2.0", "最小，8 GB記憶體的Mac也跑得動，先拿它試"),
    ("SmolLM3-3B-4bit", "d3a7e0594d6642dbcfb7d149bed8b0bdf49f95ce", 1747378363, "SmolLM3 3B", "美國・Hugging Face", "Apache-2.0", "小而快，英文較強"),
    ("granite-4.1-3b-4bit", "b1b476b5a17c46b7d6cd663b4a8ed44b66720aef", 2134388914, "Granite 4.1 3B", "美國・IBM", "Apache-2.0", "一般問答與摘要"),
    ("Ministral-3-3B-Instruct-2512-4bit", "a962dcb09eee4169c890e544c9eb938f1113fdee", 2779150244, "Ministral 3 3B", "法國・Mistral AI", "Apache-2.0", "8 GB記憶體可用，多語言"),
    ("gemma-4-12B-it-4bit", "73bcf09092aa277861d5a191b989b666f7f32e8f", 6773371194, "Gemma 4 12B", "美國・Google", "Apache-2.0", "繁體中文好，建議16 GB以上"),
    ("gpt-oss-20b-MXFP4-Q8", "773a7da77e569019bb0fd17a554b263738d669a3", 12104215835, "gpt-oss 20B", "美國・OpenAI", "Apache-2.0", "推理型，建議24 GB以上"),
    ("gemma-4-26b-a4b-it-4bit", "0d77464eeb233a2da68ebf9d7dc4edaac7db956d", 15373586252, "Gemma 4 26B A4B", "美國・Google", "Apache-2.0", "回答快、繁體中文好，建議32 GB以上"),
    ("NVIDIA-Nemotron-3.5-Lightning-30B-A3B-4bit", "55ac8c89261109b36c04371cd3f479a4594208c8", 17792581692, "Nemotron 3.5 Lightning 30B A3B", "美國・NVIDIA",
     "OpenMDW-1.1", "長文件，建議32 GB以上"),
    ("Muse-Glimmer-1.5-30B-MLX-4bit", "1ede117ae1ba2dc0b9fa8bc840bf5bd809d6b607", 19542740241, "Muse Glimmer 1.5 30B", "美國・Meta", "Apache-2.0", "長文件，建議36 GB以上"),
    ("Qwen3.8-27B-4bit", "b935172e4bb5dcd0543774a34748fb92422e3027", 16074308726, "Qwen3.8 27B", "中國・阿里巴巴", "Apache-2.0", "程式與工具呼叫，建議32 GB以上"),
]
MLX_OWNER = "mlx-community"
# 在引擎自己的環境裡執行：代理關掉時跟著結束、超過上下文就拒絕、每個請求印一行用量。引擎沒有這三樣的設定可以用
MLX_BOOT = '''
import os, sys, threading, time

def follow_parent():
    while sys.stdin.buffer.read(4096):
        pass
    os._exit(0)

threading.Thread(target=follow_parent, daemon=True).start()
import mlx_lm.server as server

limit = int(sys.argv.pop(1))
generator = server.ResponseGenerator
tokenize, generate = generator._tokenize, generator.generate

def checked_tokenize(self, tokenizer, request, args):
    out = tokenize(self, tokenizer, request, args)
    used = len(out[0])
    if used >= limit:
        raise ValueError(f"XC_CTX {used} {limit}")
    args.max_tokens = min(args.max_tokens, limit - used)
    return out

def logged_generate(self, request, args, progress_callback=None):
    start = time.perf_counter()
    context, items = generate(self, request, args, progress_callback)

    def run():
        count, first = 0, None
        try:
            for item in items:
                count += 1
                first = first or time.perf_counter()
                yield item
        finally:
            if count:
                end, prompt, cached = time.perf_counter(), len(context.prompt), max(0, context.prompt_cache_count)
                read = first - start
                print(f"[server] request prompt {prompt} cached {cached} output {count} prompt_read {read * 1000:.1f} ms total {(end - start) * 1000:.1f} ms "
                      f"prefill {(prompt - cached) / max(read, 1e-6):.1f} tok/s decode {(count - 1) / max(end - first, 1e-6):.1f} tok/s", flush=True)
    return context, run()

generator._tokenize, generator.generate = checked_tokenize, logged_generate
server.APIHandler.log_message = lambda *_: None
server.main()
'''


def gate_root(kind, reg=None):
    return os.path.join(os.path.dirname(gguf_root(reg or registry())), kind)


def gate_installed(kind, reg=None):
    return engine_installed(gate_root(kind, reg))


@functools.lru_cache(maxsize=1)
def macos_version():
    return tuple(int(x) for x in re.findall(r"\d+", sh(["sw_vers", "-productVersion"], timeout=10)[1])[:2]) if OS == "darwin" else ()


def gate_support(kind, plat=None, mac=None, libc=...):
    """這台能不能用。回 {"ok","reason","alternative"}；不能用時 reason 是給人看的一句話。"""
    plat = plat or _lip_plat() or ""
    mac = macos_version() if mac is None else mac
    libc = glibc_version() if libc is ... else libc
    if kind == "mlx":
        why = "MLX是蘋果替自家晶片做的引擎，只能在蘋果晶片（M1以後）的Mac上跑" if plat != "darwin-aarch64" \
            else "MLX要macOS 14以上，請先更新系統" if mac and mac < (14, 0) else ""
    else:
        why = f"Magnitude沒有提供這個系統的版本（{plat or OS}）" if plat not in MAG_PLATS \
            else "Magnitude要macOS 15以上，請先更新系統" if plat.startswith("darwin") and mac and mac < (15, 0) \
            else f"這台的系統函式庫（glibc {libc[0]}.{libc[1]}）太舊，要2.35以上，也就是Ubuntu 22.04或更新的版本" \
            if plat.startswith("linux") and libc and libc < (2, 35) else ""
    return {"ok": not why, "reason": why, "alternative": GATE_ALT if why else ""}


def magnitude_url(pin, name):
    return f"{MAG_REPO}/releases/download/{urllib.parse.quote(pin['tag'], safe='')}/{name}"


def start_gate_install(kind):
    sup, pin, root = gate_support(kind), gate_pin(kind), gate_root(kind)
    if not sup["ok"]:
        return 400, {"error": sup["reason"], "alternative": sup["alternative"]}
    if not pin or (kind == "magnitude" and _lip_plat() not in pin["assets"]):
        return 400, {"error": f"{engine_name(kind)}的版本清單裡沒有這台能用的版本，請先更新xConsole"}
    try:
        os.makedirs(root, exist_ok=True)
    except OSError as ex:
        return 400, {"error": f"建立不了資料夾{root}：{explain_oserror(ex)}"}
    tag = pin["tag"].rsplit("@", 1)[-1].lstrip("v")
    return _start_install(kind, root, GATE_INSTALL_GIB[kind], {"tag": tag}, f"{kind}-{tag}",
                          functools.partial(_magnitude_make if kind == "magnitude" else _mlx_make, pin))


def _magnitude_make(pin, _st, part, dest, note, phase):
    src = os.environ.get("XCONSOLE_MAGNITUDE_SRC")                     # 測試：用本機的假程式，不下載
    if src:
        shutil.copytree(src, part)
    else:
        phase("下載Magnitude推理服務")
        f = pin["assets"][_lip_plat()]
        arc = os.path.join(os.path.dirname(os.path.dirname(dest)), "download", f["name"])
        fetch_asset({"name": f["name"], "size": f["size"], "digest": "sha256:" + f["sha256"],
                     "urls": [f"https://github.com/{XC_REPO}/releases/download/{pin['mirror']}/{f['name']}", magnitude_url(pin, f["name"])]}, arc, 0, 90, note)
        phase("解壓縮")
        _unpack_into(arc, part)
    _place(part, dest)
    phase("檢查能不能用")
    exe, env = magnitude_cmd(dest), magnitude_env(dest)
    rc, text = _install_step([*exe, "version", "--json"], env, note)
    try:
        build = json.loads(text[text.index("{"):text.rindex("}") + 1])["native_build"]
    except (ValueError, KeyError, TypeError):
        raise RuntimeError("裝好了，但程式起不來：" + (win_exit_hint(rc) or (text.strip().splitlines() or [f"結束碼{rc}"])[-1][:200])) from None
    save_json(os.path.join(dest, "installation.json"), {"schemaVersion": 1, "nativeBuild": build})
    rc, text = _install_step([*exe, "doctor"], env, note)
    if rc != 0:
        raise RuntimeError("裝好了，但Magnitude自己的檢查沒過：" + (text.strip().splitlines() or [f"結束碼{rc}"])[-1][:240])
    return {}


def _mlx_make(pin, st, part, dest, note, phase):
    src = os.environ.get("XCONSOLE_MLX_SRC")                           # 測試：用本機的假環境，不下載
    if src:
        shutil.copytree(src, part)
        _place(part, dest)
    else:
        phase("準備Python環境")
        uv, env = _engine_uv(st["root"], note), {**_clean_env(st["root"]), **_uv_env(st["root"])}
        os.makedirs(part)
        reqs = os.path.join(part, "requirements.txt")
        with open(reqs, "w", encoding="utf-8") as fh:
            fh.writelines(f"{n}=={v} " + " ".join("--hash=sha256:" + h for h in shas) + "\n" for n, (v, shas) in pin["wheels"].items())
        _place(part, dest)                                            # 環境裡記的是絕對路徑，要在最後的位置上建
        venv, reqs = os.path.join(dest, "venv"), os.path.join(dest, "requirements.txt")
        for title, argv in (("準備Python環境", [uv, "venv", "--python", pin["python"], venv]),
                            ("下載並安裝MLX", [uv, "pip", "install", "--python", os.path.join(venv, "bin", "python"), "--require-hashes", "--no-deps",
                                            "--only-binary", ":all:", "-r", reqs])):
            phase(title)
            rc, text = _install_step(argv, env, note)
            if rc != 0:
                raise RuntimeError(f"{title}沒有完成：" + (text.strip().splitlines() or [f"結束碼{rc}"])[-1][:240])
    phase("檢查能不能用")
    rc, text = _install_step([*mlx_cmd(dest), "-c", "import json,pkgutil,mlx.core,mlx_lm.server,mlx_lm.utils as u,mlx_lm.models as m;"
                                                    "print(json.dumps(sorted({x.name for x in pkgutil.iter_modules(m.__path__)}|set(u.MODEL_REMAPPING))))"],
                             _clean_env(st["root"]), note)
    try:
        archs = json.loads(text[text.rindex("["):])
    except ValueError:
        raise RuntimeError("裝好了，但程式起不來：" + (text.strip().splitlines() or [f"結束碼{rc}"])[-1][:240]) from None
    return {"archs": archs}


def _clean_env(root):
    """引擎不繼承代理的環境：使用者自己設的Hugging Face權杖、Python路徑、遙測設定都不該跟進去；HOME指到引擎自己的資料夾。"""
    home = os.path.join(root, "home")
    os.makedirs(home, mode=0o700, exist_ok=True)
    keep = ("PATH", "TMPDIR", "TMP", "TEMP", "LANG", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "LD_LIBRARY_PATH", "XDG_RUNTIME_DIR",
            "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE")
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    env.update(HOME=home, PYTHONUTF8="1")
    if OS == "windows":
        env.update(USERPROFILE=home, LOCALAPPDATA=home, APPDATA=home)
    return env


def magnitude_cmd(folder):
    return [os.path.join(folder, "bin", "magnitude-inference" + EXE)]


def magnitude_env(folder, token=""):
    """它沒有離線開關，載入時會去Hugging Face查模型資料：把對外的代理伺服器指到不存在的埠，連不出去也照樣能載能用。"""
    off = "http://127.0.0.1:9"
    env = {**_clean_env(os.path.dirname(os.path.dirname(folder))), "HTTPS_PROXY": off, "HTTP_PROXY": off, "ALL_PROXY": off,
           "NO_PROXY": "127.0.0.1,localhost", "RUST_LOG": "warn", "DO_NOT_TRACK": "1"}
    if token:
        env["MAGNITUDE_ICN_AUTH_TOKEN"] = token                       # 上游只收環境變數或命令列；這把每次啟動重產，只在本機有效
    return env


def mlx_cmd(folder):
    return [os.path.join(folder, "venv", "bin", "python"), "-I", "-u", "-X", "utf8"]


def magnitude_ctx(top, want):
    """它只收固定幾階的上下文：4096、8192起每一階與一階半，以及模型的最長值。取不超過want的最大一階。"""
    steps = [4096] + [x for k in range(13, 31) for x in (1 << k, 3 << (k - 1))]
    return max([x for x in [*steps, top] if x <= min(want, top)], default=min(4096, top))


def magnitude_model_check(m):
    """這顆GGUF能不能交給Magnitude：{"ok","reason"}。"""
    if m.get("embedding"):
        return {"ok": False, "reason": "這顆是知識庫用的嵌入模型，不會對話，請用llama.cpp跑"}
    if m.get("arch") == "llama" and m.get("tied"):
        return {"ok": False, "reason": "Magnitude還不支援輸入與輸出共用權重的Llama模型（例：Llama 3.2的1B、3B），請用llama.cpp跑"}
    if (m.get("arch") or "") in MAG_ARCHS:
        return {"ok": True, "reason": ""}
    return {"ok": False, "reason": f"Magnitude還不支援這種模型（{m.get('arch') or '認不出架構'}），請用llama.cpp跑"}


def mlx_dir(reg=None):
    return os.path.join(gate_root("mlx", reg), "models")


def mlx_profile(cfg):
    """從config.json算每個token的KV、最長上下文與能不能跑的線索。"""
    c = cfg.get("text_config") or cfg

    def n(*keys):
        return next((int(c[k]) for k in keys if isinstance(c.get(k), (int, float)) and c[k] > 0), 0)
    layers, heads = n("num_hidden_layers", "n_layer", "n_layers"), n("num_attention_heads", "n_head")
    dim = n("head_dim") or (n("hidden_size", "n_embd", "d_model") // heads if heads else 0)
    per = 2 * 2 * (n("num_key_value_heads") or heads) * dim          # K與V、各用16位元
    kinds = [str(x) for x in c.get("layer_types") or []]
    if len(kinds) != layers:
        kinds = ["full"] * layers
    swa = sum("sliding" in x for x in kinds) if n("sliding_window") else 0
    full = sum(not re.search(r"mamba|recurrent|linear|ssm|conv", x) for x in kinds) - swa
    return {"arch": str(cfg.get("model_type") or ""), "ctx_train": n("max_position_embeddings", "n_positions", "seq_length") or 32768, "layers": layers,
            "kv_full_bpt": per * full, "kv_swa_bpt": per * swa, "swa_window": n("sliding_window") if swa else 0,
            "quant_bits": (cfg.get("quantization") or {}).get("bits"), "custom_code": bool(cfg.get("model_file"))}


def mlx_model_check(prof, inst):
    if prof["custom_code"]:
        return {"ok": False, "reason": "這顆要執行模型附帶的程式才能跑，為了安全不支援"}
    arch = prof["arch"].lower().replace("-", "_")
    if inst and arch and arch not in {a.lower().replace("-", "_") for a in inst.get("archs") or []}:
        return {"ok": False, "reason": f"這一版MLX還不支援這種模型（{prof['arch']}）"}
    return {"ok": bool(arch), "reason": "" if arch else "config.json裡沒有寫模型架構，認不出來"}


def mlx_models(reg=None):
    """MLX資料夾裡的模型。config.json最後才下載，有它才算下載完成；沒下載完的也列出來，才刪得掉。"""
    d, inst, out = mlx_dir(reg), gate_installed("mlx", reg), []
    rows = {r[0].lower(): r for r in MLX_MODELS}
    for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        path = os.path.join(d, f)
        if f.startswith(".") or not os.path.isdir(path) or os.path.islink(path):
            continue
        meta, cfg = load_json(os.path.join(path, ".xc-model.json"), {}) or {}, load_json(os.path.join(path, "config.json"), None)
        row = rows.get(f.split("--", 1)[-1]) if meta.get("repo", "").startswith(MLX_OWNER + "/") else None
        size = sum(os.path.getsize(os.path.join(path, x)) for x in os.listdir(path) if x.endswith(".safetensors"))
        prof = mlx_profile(cfg) if isinstance(cfg, dict) else None
        name = row[3] if row else (meta.get("repo") or f).split("/")[-1]
        bits = (prof or {}).get("quant_bits")
        out.append({"engine": "mlx", "id": f, "path": path, "name": name, "quant": f"{bits}bit" if bits else None, "repo": meta.get("repo"),
                    "by": row[4] if row else None, "license": row[5] if row else meta.get("license"), "about": row[6] if row else "自己選的模型",
                    "size_gib": round(size / GIB, 1), "complete": bool(prof and size), "cn_origin": any(c in f"{f} {name}".lower() for c in CN_ORIGIN),
                    **(prof or {}), "check": mlx_model_check(prof, inst) if prof else {"ok": False, "reason": "還沒下載完"}})
    return out


def gate_model_info(raw):
    """欄位設定指的那顆模型的規格；檔案不見了回空的。"""
    if raw.get("engine") == "mlx":
        cfg = load_json(os.path.join(raw.get("model") or "", "config.json"), None)
        return mlx_profile(cfg) if isinstance(cfg, dict) else {}
    return _profile_cached(raw.get("model") or "") or {}


def gate_config(path):
    """欄位設定 → 跟其他引擎同一組鍵（上下文、KV、埠、名稱），准入與畫面共用。"""
    raw = load_json(path, None)
    if not raw:
        return None
    ctx, prof = int(raw.get("ctx") or 32768), gate_model_info(raw)
    return {"max_context": ctx, "kv": "f16", "kv_grow": False, "parallel": int(raw.get("parallel") or 1),
            "expert_cache": None, "resident_budget_gib": 0.0, "fit_max_tokens": True, "port": raw.get("port"), "model_name": raw.get("alias"),
            "exe": None, "kv_bytes_per_cell": int(kv_per_token(prof, ctx)) or None, "_native": raw.get("model"), "_pack": None, "engine": raw.get("engine"),
            "thinking": raw.get("reasoning") or "auto", "vision": bool(raw.get("vision")), "lan": raw.get("host") != "127.0.0.1"}


def gate_est(kind, m, machine, ctx, reg=None):
    """權重與固定用量要多少（GiB，KV 由 admit 另計）。"""
    if kind == "mlx":
        return {"vram": round(m["size_gib"] + MLX_OVER_GIB, 1), "ram": 1.0}
    est = llama_est(m, machine, ctx)
    first = not os.path.exists(os.path.join(gate_root(kind, reg), "cache", ".xc-measured"))
    return {"vram": round(est["vram"] + MAG_OVER_GIB, 1), "ram": round(est["ram"] + (MAG_MEASURE_GIB if first else 0), 1)}


def gate_plans(kind, m, reg, p=None):
    """執行頁的試算：每種上下文放不放得下（照整台的容量，不是現在剩多少）。一次算很多顆時把p帶進來，不必每顆量一次硬體。"""
    machine, mm, fl = reg["machine"], reg["machine"].get("memory_model", "discrete"), floors(reg["machine"])
    p = p or pools(reg, hardware())
    unified, out = mm == "unified_single", []
    cap = (p.get("unified") or p.get("vram") or {}).get("total_gib") or p["ram"]["total_gib"]
    for c in [x for x in (4096, *RUN_CTX, 262144) if x <= m["ctx_train"]]:
        est = gate_est(kind, m, machine, c, reg)
        need = round(est["vram"] + llama_kv_gib(m, c), 1)
        limit = (p.get("unified") or {}).get("gpu_limit_gib")
        ok = need + (est["ram"] + fl["ram"] if unified else fl["vram"]) <= cap and not (limit and need > limit)
        out.append({"ctx": c, "ok": ok, "vram_gib": need, "ram_gib": est["ram"], "spill_gib": 0.0})
    return {"f16": out}


def mlx_library(reg, loads, in_use):
    """模型庫與執行頁的MLX清單：已下載的，加上每種上下文的試算。"""
    speeds, rows = reg.get("speed") or {}, mlx_models(reg)
    p = pools(reg, hardware()) if rows else None
    for m in rows:
        key = os.path.abspath(m["path"])
        m.update(in_use=in_use.get(key), load_sec=loads.get(key), measured_tok_s=(speeds.get(key) or {}).get("tok_s"),
                 plans=gate_plans("mlx", m, reg, p) if m["complete"] else None)
    return rows


def gate_status(kind):
    """推理引擎頁與模型庫要的資料：能不能用、裝了哪一版、安裝進度；MLX另外列可下載的模型。"""
    reg, pin, sup = registry(), gate_pin(kind), gate_support(kind)
    inst, root = gate_installed(kind, reg), gate_root(kind, reg)
    latest = pin["tag"].rsplit("@", 1)[-1].lstrip("v") if pin else None
    free_gib, _ = disk_free(root if os.path.isdir(root) else HOME)
    out = {"support": sup, "installed": {"tag": inst["tag"]} if inst else None, "latest": latest, "update": bool(inst and sup["ok"] and latest and inst["tag"] != latest),
           "root": root, "free_gib": free_gib, "install": install_state(kind)}
    if kind == "mlx":
        have = {m["id"]: m for m in mlx_library(reg, {}, {})}
        jobs = {j["folder"]: {k: j.get(k) for k in ("id", "state", "done", "total", "error", "repo")} for j in downloads_list() if j.get("mlx")}
        p = pools(reg, hardware())
        rows = [{"engine": "mlx", "id": mlx_folder(f"{MLX_OWNER}/{r[0]}"), "repo": f"{MLX_OWNER}/{r[0]}", "name": r[3], "by": r[4], "license": r[5], "about": r[6],
                 "size_gib": round(r[2] / GIB, 1), "cn_origin": r[4].startswith("中國"), "complete": False,
                 "fits": gate_plans("mlx", {"size_gib": r[2] / GIB, "ctx_train": 4096}, reg, p)["f16"][0]["ok"]} for r in MLX_MODELS]
        rows = [have.get(r["id"]) or r for r in rows] + [m for i, m in have.items() if not any(r["id"] == i for r in rows)]
        out["models"] = [{**m, "listed": bool(m.get("by")), "job": jobs.get(m["id"])} for m in rows]
    return 200, out


def mlx_folder(repo):
    owner, name = repo.split("/", 1)
    return _slug(f"{owner}--{name}")


def mlx_repo(repo, token=""):
    """看一個Hugging Face模型能不能用MLX跑：鎖定目前的版本，只列資料檔，讀config.json。"""
    if not HF_REPO_RX.fullmatch(repo or ""):
        return 400, {"error": "名稱格式是「作者/模型」，例：mlx-community/granite-4.0-h-1b-4bit"}
    base = f"{hf_base(group=False)}/api/models/{urllib.parse.quote(repo, safe='/')}"
    try:
        with _hf_get(base, token) as resp:
            info = json.loads(resp.read(8 << 20))
        rev = str(info.get("sha") or "")
        if not re.fullmatch(r"[0-9a-f]{40}", rev):
            return 502, {"error": "Hugging Face沒有回這個模型的版本，晚一點再試"}
        pinned = next((r[1] for r in MLX_MODELS if f"{MLX_OWNER}/{r[0]}" == repo), rev)
        with _hf_get(f"{base}/tree/{pinned}?recursive=true", token) as resp:
            tree = json.loads(resp.read(8 << 20))
        files = [(x["path"], int((x.get("lfs") or {}).get("size") or x.get("size") or 0)) for x in tree
                 if x.get("type") == "file" and "/" not in x["path"] and x["path"].endswith(MLX_EXT)]
        if "config.json" not in dict(files) or not any(p.endswith(".safetensors") for p, _ in files):
            return 400, {"error": "這個repo沒有MLX能用的檔案（要有config.json與.safetensors）；GGUF的模型請到「llama.cpp」那一區下載"}
        with _hf_get(_hf_file_url(repo, "config.json", pinned), token) as resp:
            cfg = json.loads(resp.read(4 << 20))
    except urllib.error.HTTPError as exc:
        return 400, {"error": {401: "要登入才看得到，或沒有這個repo（請貼Hugging Face權杖）", 403: "要先到Hugging Face頁面同意授權條款",
                               404: "找不到這個repo"}.get(exc.code, f"Hugging Face回{exc.code}")}
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException) as exc:
        return 502, {"error": f"連不到Hugging Face：{str(exc)[:120]}"}
    if not isinstance(cfg, dict):
        return 400, {"error": "這個repo的config.json不是模型設定"}
    prof, reg, size = mlx_profile(cfg), registry(), sum(n for _, n in files)
    m = {**prof, "size_gib": round(size / GIB, 1)}
    row = next((r for r in MLX_MODELS if f"{MLX_OWNER}/{r[0]}" == repo), None)
    lic = (info.get("cardData") or {}).get("license") if isinstance(info.get("cardData"), dict) else None
    return 200, {"repo": repo, "revision": pinned, "id": mlx_folder(repo), "name": repo.split("/")[1], "size_gib": m["size_gib"], "arch": prof["arch"],
                 "ctx_train": prof["ctx_train"], "license": row[5] if row else str(lic)[:60] if lic else None, "check": mlx_model_check(prof, gate_installed("mlx", reg)),
                 "cn_origin": any(c in repo.lower() for c in CN_ORIGIN), "plans": gate_plans("mlx", m, reg), "_files": files, "_bytes": size}


def start_mlx_download(repo, token=""):
    """下載一顆MLX模型的資料夾。走跟 GGUF 同一條下載（續傳、核對 SHA-256、一次一個），版本鎖在查到的那個commit。"""
    code, info = mlx_repo(repo, token)
    if code != 200:
        return code, info
    if not info["check"]["ok"]:
        return 400, {"error": info["check"]["reason"]}
    folder = info["id"]
    os.makedirs(mlx_dir(), exist_ok=True)
    dest = inside(mlx_dir(), folder)
    have = sum(os.path.getsize(os.path.join(dest, f)) for f in os.listdir(dest)) if os.path.isdir(dest) else 0
    if os.path.exists(os.path.join(dest, "config.json")):
        return 400, {"error": "這顆已經下載過了"}
    need, (free_gib, _) = max(0, info["_bytes"] - have) / GIB, disk_free(mlx_dir())
    if free_gib is not None and need + 10 >= free_gib:
        return 400, {"error": f"磁碟不夠：還要{need:.1f} GiB，只剩{free_gib:.0f} GiB（另外保留10 GiB）"}
    with _DL_LOCK:
        if any(j["state"] in ("running", "queued") for j in _DL.values()):
            return 409, {"error": "已經有一個下載在進行，一次只下載一個，避免把網路與磁碟塞滿"}
        old = (load_json(os.path.join(dest, ".xc-model.json"), None) or {}).get("revision")
        if old and old != info["revision"]:
            shutil.rmtree(dest, ignore_errors=True)                    # 上次沒下載完的是另一版：兩版的分片不能混在一起
        os.makedirs(dest, exist_ok=True)
        save_json(os.path.join(dest, ".xc-model.json"), {k: info[k] for k in ("repo", "revision", "license")})
        jid = secrets.token_hex(4)
        files = sorted((p for p, _ in info["_files"]), key=lambda p: p == "config.json")
        _DL[jid] = {"id": jid, "repo": repo, "rev": info["revision"], "stem": info["name"], "folder": folder, "files": files, "dest": dest,
                    "total": 0, "done": 0, "state": "queued", "created": int(time.time()), "error": None, "mlx": True, "_token": token, "_cancel": False}
    threading.Thread(target=_download_job, args=(jid, dest), daemon=True).start()
    return 200, {"ok": True, "id": jid, "folder": folder, "size_gib": info["size_gib"]}


def delete_mlx_model(name):
    m = next((x for x in mlx_models() if x["id"] == name), None)
    if not m:
        return 404, {"error": "沒有這顆MLX模型"}
    if any(s.get("kind") == "mlx" and os.path.abspath((slot_config(s) or {}).get("_native") or "") == os.path.abspath(m["path"]) for s in registry()["slots"]):
        return 409, {"error": "有欄位正在使用這顆，先換成別的模型再刪"}
    if any(j["state"] in ("running", "queued") and j.get("folder") == name and j.get("mlx") for j in _DL.values()):
        return 409, {"error": "還在下載，先按取消"}
    shutil.rmtree(inside(mlx_dir(), name))
    return 200, {"ok": True, "freed_gib": m["size_gib"]}


def set_side_model(slot, raw, ctx, force=False):
    """同一顆模型、同樣的設定重新放一次（改上下文、還原時用）。"""
    sid, kind, path = slot["id"], slot["kind"], raw.get("model") or ""
    if kind == "basalt":
        return set_basalt_model(sid, os.path.basename(path), ctx, force=force)
    if kind == "mlx":
        return set_gate_model(sid, kind, os.path.basename(path), ctx, force=force, thinking=raw.get("reasoning") or "auto")
    m = next((x for x in scan_gguf()[1] if os.path.abspath(x["path"]) == os.path.abspath(path)), None)
    return set_gate_model(sid, kind, m["id"], ctx, force=force, thinking=raw.get("reasoning") or "auto") if m \
        else (400, {"error": "原本的模型檔不見了"})


def set_gate_model(slot_id, kind, name, ctx=None, force=False, gpus=..., thinking=None, lan=None):
    """把欄位換成Magnitude（沿用存放區的GGUF）或MLX跑的一顆模型；任何一步失敗就整組換回原本的設定。"""
    reg, title = registry(), engine_name(kind)
    slot = next((x for x in reg["slots"] if x["id"] == slot_id), None)
    if not slot:
        return 404, {"error": f"沒有這個欄位：{slot_id}"}
    if not SAFE_ID_RX.fullmatch(slot_id) or slot.get("kind") not in (None, *GEN_KINDS) or (slot.get("unit") and not slot.get("kind")):
        return 400, {"error": f"這個欄位跑的不是語言模型引擎，不能換成{title}"}
    if thinking not in (None, "auto", "on", "off") or not isinstance(lan, (bool, type(None))) \
            or not (ctx is None or isinstance(ctx, int) and not isinstance(ctx, bool) and ctx > 0):
        return 400, {"error": "執行設定的格式不對"}
    if not gate_installed(kind, reg):
        return 400, {"error": f"這台還沒安裝{title}，請先到「推理引擎」安裝"}
    m = next((x for x in (mlx_models(reg) if kind == "mlx" else scan_gguf(reg)[1]) if x["id"] == name), None)
    if not m:
        return 400, {"error": "這顆不在這台的模型清單裡，請先下載"}
    chk = m["check"] if kind == "mlx" else magnitude_model_check(m)
    if not chk["ok"]:
        return 400, {"error": f"{m['name']}：{chk['reason']}"}
    cards = pools(reg, hardware())["gpus"]
    want, err = pick_gpus(slot.get("gpu_ids") if gpus is ... else gpus, cards)
    if err:
        return 400, {"error": err}
    if want and not has_nvidia():
        if gpus is not ...:
            return 400, {"error": f"{title}只有NVIDIA顯示卡能指定用哪幾張，請改回自動"}
        want = None
    sw = _swap_open(reg, slot, cards, lan, thinking)
    if not sw["port"]:
        return 500, {"error": "找不到可用的埠"}
    top = int(m.get("ctx_train") or 32768)
    ctx = max(2048, min(int(ctx or sw["cfg"].get("max_context") or 32768), top))
    if kind == "magnitude":
        ctx = magnitude_ctx(top, ctx)
    vision = kind == "magnitude" and bool(m.get("vision"))
    est = gate_est(kind, m, reg["machine"], ctx, reg)
    raw = {"engine": kind, "model": m["path"], "ctx": ctx, "parallel": 1, "gpus": want or [], "vision": vision,
           "alias": slot.get("api_model_name") or _slug(f"{m['name']}-{m['quant']}" if m.get("quant") else m["name"]),
           **({"max_tokens": sw["raw"]["max_tokens"]} if isinstance(sw["raw"].get("max_tokens"), int) else {})}
    verdict, err = _swap_run(slot, sw, kind, m, raw, {
        "est_vram_gib": est["vram"], "est_ram_gib": est["ram"], "caps": model_caps(slot, {"vision": vision, "thinking": bool(m.get("thinking"))}),
        **({"gpu_ids": want} if want else {})}, force, 3600)
    if err:
        return err
    if kind == "magnitude":
        open(os.path.join(gate_root(kind, reg), "cache", ".xc-measured"), "w").close()
    return 200, {**_swap_result(sw, kind, m, raw), "vision": vision, "est_vram_gib": est["vram"], "kv_gib": round(llama_kv_gib(m, ctx), 2),
                 "warnings": verdict.get("warnings") or []}


def gate_launch(cfg_path):
    """服務怎麼起：(argv, env, cwd)。起的是代理自己的閘口，引擎由閘口帶起來。"""
    raw = load_json(cfg_path, None)
    if not raw:
        raise ValueError(f"讀不到 {cfg_path}")
    if not gate_installed(raw["engine"]):
        raise ValueError(f"{engine_name(raw['engine'])}還沒安裝，或安裝的資料夾不見了；請到「推理引擎」重新安裝")
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONHOME", "PYTHONPATH")}
    return [sys.executable, "-u", os.path.abspath(__file__), f"--launch-{raw['engine']}", cfg_path, "--home", HOME], env, None


def _loopback_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


GATE_PATHS = {"magnitude": {"/v1/chat/completions": "/v1/chat/completions", "/v1/responses": "/v1/responses", "/v1/messages": "/anthropic/v1/messages"},
              "mlx": {"/v1/chat/completions": "/v1/chat/completions", "/v1/completions": "/v1/completions"}}
GATE_BODY_MAX = 64 << 20
GATE_THINK_KEYS = ("enable_thinking", "reasoning", "reasoning_effort", "thinking")
GATE_MODEL_RX = re.compile(rb'(?<!\\)"model"(\s*:\s*)"(?:[^"\\]|\\.)*"')
GATE_CTX_RX = re.compile(r"XC_CTX (\d+) (\d+)|prompt is too long: (\d+) tokens\D+(\d+)-token")


class GateRefuse(Exception):
    """請求不收：code是HTTP狀態碼，訊息給人看。"""

    def __init__(self, code, msg):
        super().__init__(msg)
        self.code = code


GATE_MEDIA_RX = re.compile(r"image|video|audio|file|document|screenshot")
GATE_URL_KEYS = ("image_url", "file_url", "video_url", "audio_url")


def gate_nodes(talk):
    """對話內容裡每一層的物件。工具呼叫的引數是模型寫的資料，引擎不會照著去抓，不往裡看。"""
    todo = [talk]
    while todo:
        x = todo.pop()
        if isinstance(x, list):
            todo += x
        elif isinstance(x, dict):
            yield x
            call = str(x.get("type") or "").endswith("tool_use")
            todo += [v for k, v in x.items() if k != "arguments" and not (call and k == "input")]


def gate_is_media(x):
    return bool(GATE_MEDIA_RX.search(str(x.get("type") or "")) or x.keys() & set(GATE_URL_KEYS))


def gate_remote_media(talk):
    """對話內容裡有沒有用網址指定的圖片或檔案。引擎會自己去抓那個網址，等於讓外人指使這台去連內網。"""
    for x in gate_nodes(talk):
        if gate_is_media(x) or x.get("type") == "url":
            for v in (x.get(k) for k in (*GATE_URL_KEYS, "url", "source", "file")):
                for url in (v.get("url"), v.get("file")) if isinstance(v, dict) else (v,):
                    if isinstance(url, str) and not url.startswith("data:"):
                        return True
        if x.get("type") != "text" and any(re.match(r"\s*[\w+.-]+://", v) for v in (x.get("data"), x.get("file_data")) if isinstance(v, str)):
            return True
    return False


def gate_body(kind, path, raw, model, body):
    """請求送進引擎前改成由閘口決定的樣子。不收的丟GateRefuse。"""
    if not isinstance(body, dict):
        raise GateRefuse(400, "請求內容要是JSON物件")
    talk = [body.get(k) for k in ("messages", "input", "system", "prompt")]
    if gate_remote_media(talk):
        raise GateRefuse(400, "圖片與檔案請直接附在請求裡（data:開頭），不接受網址")
    tools = body.get("tools") if isinstance(body.get("tools"), list) else []
    if body.get("mcp_servers") or any(isinstance(t, dict) and "server_url" in t for t in tools):
        raise GateRefuse(400, "不能叫引擎自己去連別的工具服務（MCP），請由你的程式呼叫工具再把結果送進來")
    if kind == "mlx" and any(map(gate_is_media, gate_nodes(talk))):
        raise GateRefuse(400, "MLX引擎目前只能處理文字；要看圖請改用llama.cpp跑有看圖能力的模型")
    out = {k: v for k, v in body.items() if k not in ("adapters", "draft_model", "num_draft_tokens")}
    out["model"] = model
    if path == "/v1/chat/completions":
        extra = body.get("chat_template_kwargs") if isinstance(body.get("chat_template_kwargs"), dict) else {}
        if raw.get("reasoning") in ("on", "off") and not any(k in body or k in extra for k in GATE_THINK_KEYS):
            out["chat_template_kwargs"] = {**extra, "enable_thinking": raw["reasoning"] == "on"}
        if raw.get("max_tokens") and body.get("max_tokens") is None and body.get("max_completion_tokens") is None:
            out["max_tokens"] = raw["max_tokens"]
    return out


def gate_usage(obj, seen):
    """從回應（整包或串流的一段）撿出用量與它自己量的速度，累積到seen。三種格式的欄位名稱不同。"""
    for src in (obj, obj.get("response"), obj.get("message")):
        u = src.get("usage") if isinstance(src, dict) else None
        if not isinstance(u, dict):
            continue
        det = u.get("prompt_tokens_details") or u.get("input_tokens_details") or {}
        cached = det.get("cached_tokens") or u.get("cache_read_input_tokens") or 0
        prompt = u.get("prompt_tokens") or (u.get("input_tokens") or 0) + (u.get("cache_read_input_tokens") or 0)
        for k, v in (("prompt", prompt), ("cached", cached), ("output", u.get("completion_tokens") or u.get("output_tokens") or 0)):
            if isinstance(v, int):
                seen[k] = max(seen.get(k, 0), v)
    if isinstance(obj.get("timings"), dict):
        seen["timings"] = obj["timings"]


def gate_log_line(seen, t0, first, end):
    """跟Basalt同一種格式的用量紀錄，計數與速度都從記錄檔撿。速度優先用引擎自己量的，沒有就照第一個字與最後一個字的時間算。"""
    p, c, n, t = seen.get("prompt", 0), seen.get("cached", 0), seen.get("output", 0), seen.get("timings") or {}
    read = (first or end) - t0
    pre = t.get("prompt_per_second") if t else (p - c) / read if first and read > 0 else 0
    dec = t.get("predicted_per_second") if t else (n - 1) / (end - first) if first and n > 1 and end > first else 0
    return (f"[server] request prompt {p} cached {c} output {n} prompt_read {read * 1000:.1f} ms total {(end - t0) * 1000:.1f} ms "
            f"prefill {float(pre or 0):.1f} tok/s decode {float(dec or 0):.1f} tok/s")


class Gate:
    """一個欄位的閘口：帶起引擎、等模型載好、把對外的請求轉進去。引擎結束，閘口就跟著用同一個結束碼結束。"""

    def __init__(self, raw, slot_id):
        self.raw, self.kind, self.slot_id = raw, raw["engine"], slot_id
        self.key, self.port, self.token = llama_key(raw), _loopback_port(), secrets.token_urlsafe(32)
        self.root, self.folder = gate_root(self.kind), (gate_installed(self.kind) or {}).get("dir")
        self.loaded, self.percent, self.stage, self.child, self.model = False, None, "啟動引擎", None, "default_model"
        self.dying = threading.Lock()

    def command(self):
        model, ctx = self.raw["model"], int(self.raw["ctx"])
        if self.kind == "mlx":
            prof = gate_model_info(self.raw)
            env = {**_clean_env(self.root), "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1", "DO_NOT_TRACK": "1"}
            # 沒有上限的話它會留十份對話的KV、同時跑三十二個請求，遠超過准入時算的量
            return [*mlx_cmd(self.folder), "-c", MLX_BOOT, str(ctx), "--model", model, "--host", "127.0.0.1", "--port", str(self.port),
                    "--allowed-origins", "http://127.0.0.1", "--log-level", "WARNING", "--max-tokens", str(min(MLX_MAX_TOKENS, ctx)), "--decode-concurrency", "1", "--prompt-concurrency", "1",
                    "--prompt-cache-bytes", str(max(1 << 28, int(kv_per_token(prof, ctx) * ctx)))], env
        cfg = engine_file(self.slot_id, "-magnitude-native.json")
        save_json(cfg, self.folder_config())
        for d in ("store", "cache"):
            os.makedirs(os.path.join(self.root, d), exist_ok=True)
        env = {**magnitude_env(self.folder, self.token), **(visible_env(self.raw.get("gpus"), True) if self.raw.get("gpus") else {})}
        return [*magnitude_cmd(self.folder), "serve", "--bind", f"127.0.0.1:{self.port}", "--exit-on-stdin-eof",
                "--model-store", os.path.join(self.root, "store"), "--cache-root", os.path.join(self.root, "cache"), "--local-models-config", cfg,
                "--installation", os.path.join(self.folder, "installation.json"), "--model-idle-timeout-minutes", "never"], env

    def folder_config(self, contexts=()):
        return {"roots": [{"kind": "Folder", "path": os.path.dirname(self.raw["model"]), "enabled": True}], "added": [], "hidden": [], "drafters": [],
                "contexts": list(contexts), "sampling": [], "vision": []}

    def die(self, code, msg=""):
        self.dying.acquire()                                       # 只有第一個原因算數：收掉引擎會讓等它的那條也來報「自己結束了」
        if msg:
            print(f"[xConsole] 錯誤：{msg}", flush=True)
        if self.child and self.child.poll() is None:
            self.child.terminate()
            try:
                self.child.wait(15)
            except subprocess.TimeoutExpired:
                self.child.kill()
        os._exit(code)

    def ask(self, method, path, body=None, timeout=30):
        """問自己帶起來的引擎：(狀態碼, JSON或None)。"""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            conn.request(method, path, json.dumps(body).encode() if body is not None else None,
                         {"Content-Type": "application/json", "Authorization": f"Bearer {self.token}"})
            resp = conn.getresponse()
            text = resp.read()
            return resp.status, json.loads(text) if text.strip() else None
        except (OSError, ValueError, http.client.HTTPException):
            return 0, None
        finally:
            conn.close()

    def wait_up(self, limit=300):
        end = time.time() + limit
        while time.time() < end:
            if self.ask("GET", "/health", timeout=5)[0] == 200:
                return
            time.sleep(0.5)
        self.die(1, "引擎啟動後一直沒有回應")

    def prepare(self):
        try:
            self.wait_up()
            (self.prepare_mlx if self.kind == "mlx" else self.prepare_magnitude)()
        except Exception as ex:  # noqa: BLE001
            self.die(1, f"載入時出了問題：{ex}")
        self.loaded, self.percent, self.stage = True, 100.0, ""
        print("[xConsole] 模型載好了", flush=True)

    def prepare_mlx(self):
        self.stage = "讀取模型"
        total = sum(os.path.getsize(os.path.join(self.raw["model"], f)) for f in os.listdir(self.raw["model"]) if f.endswith(".safetensors"))
        done = threading.Event()

        def watch():
            while not done.wait(1):
                self.percent = round(min(99.0, 100.0 * proc_rss_gib(self.child.pid) * GIB / total), 1) if total else None
        threading.Thread(target=watch, daemon=True).start()
        # 它的 /health 在讀權重之前就回正常，真的生得出一個字才算載好
        code, out = self.ask("POST", "/v1/chat/completions", {"model": self.model, "messages": [{"role": "user", "content": "hi"}], "max_tokens": 1}, 3600)
        done.set()
        if code != 200:
            self.die(78, self.error_text(out) or "模型載不起來")

    def prepare_magnitude(self):
        self.stage, want, end, mid = "讀取模型清單", os.path.realpath(self.raw["model"]), time.time() + 600, None
        while mid is None:
            _, got = self.ask("GET", "/api/v1/local-models")
            for m in (got or {}).get("models") or []:
                if any(os.path.realpath(str(f.get("path"))) == want for f in m.get("files") or []):
                    mid = m.get("modelId") or m.get("id")
            if mid is None and ((got or {}).get("reconciliationComplete") or time.time() > end):
                self.die(78, "Magnitude認不出這個模型檔")
            if mid is None:
                time.sleep(0.5)
        self.model = mid
        code, out = self.ask("PUT", "/api/v1/local-models/configuration",
                             self.folder_config([{"modelId": mid, "context": {"_tag": "Fixed", "tokens": int(self.raw["ctx"])}}]))
        if code not in (200, 204):
            self.die(78, self.error_text(out) or "上下文長度設定不進去")
        box = []
        t = threading.Thread(target=lambda: box.append(self.ask("POST", "/api/v1/instances", {"modelId": mid}, 3600)), daemon=True)
        t.start()
        while t.is_alive():
            t.join(1)
            _, got = self.ask("GET", "/api/v1/instances", timeout=5)
            rows = got if isinstance(got, list) else (got or {}).get("instances") or []
            life = next((x.get("lifecycle") or {} for x in rows if x.get("modelId") == mid), {})
            if life.get("stage"):
                self.stage = MAG_STAGES.get(life["stage"], "載入中")
                self.percent = round(min(99.0, 100.0 * life["fraction"]), 1) if isinstance(life.get("fraction"), (int, float)) else None
        code, out = box[0]
        if code == 422:
            self.die(78, f"Magnitude跑不了這顆模型，請改用llama.cpp（{self.error_text(out)}）")
        if code not in (200, 201) or ((out or {}).get("lifecycle") or {}).get("_tag") != "Ready":
            self.die(78, self.error_text(out) or "模型載不起來")

    @staticmethod
    def error_text(obj):
        err = (obj or {}).get("error") if isinstance(obj, dict) else None
        text = str(err.get("message") or err.get("code") or "") if isinstance(err, dict) else str(err or (obj or {}).get("message") or "") if isinstance(obj, dict) else ""
        m = GATE_CTX_RX.search(text)
        if not m:
            return mask_keys(text)[:400]
        used, limit = (int(x) for x in m.groups() if x)
        return f"這次的內容有{used:,}個字詞（token），超過上下文長度{limit:,}；請縮短內容，或把上下文調大"

    def run(self):
        host = self.raw.get("host") or "127.0.0.1"
        if host != "127.0.0.1" and not self.key:
            self.die(78, "開放給區網一定要有金鑰")
        if not self.folder:
            self.die(78, f"{engine_name(self.kind)}還沒安裝")
        argv, env = self.command()
        # Magnitude要自己帶一個行程群組才肯跟著上層結束；閘口收到停止時會親自停它
        kw = {"creationflags": 0x08000000 | 0x00000200} if OS == "windows" else {"start_new_session": True}
        srv = _GateServer((host, int(self.raw["port"])), functools.partial(_GateHandler, self))
        self.child = subprocess.Popen(argv, stdin=subprocess.PIPE, env=env, cwd=self.root, **kw)
        import signal
        signal.signal(signal.SIGTERM, lambda *_: threading.Thread(target=self.die, args=(0,), daemon=True).start())
        threading.Thread(target=lambda: self.die(self.child.wait() or 1, "引擎自己結束了"), daemon=True).start()
        threading.Thread(target=self.prepare, daemon=True).start()
        srv.serve_forever()


class _GateServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = OS != "windows"          # Windows的這個選項會讓別的程式也綁得上同一個埠


class _GateHandler(BaseHTTPRequestHandler):
    timeout = 120

    def __init__(self, gate, *a):
        self.gate = gate
        super().__init__(*a)

    def log_message(self, *_a):
        pass

    def reply(self, code, obj):
        data = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(data)

    def refuse(self, code, msg):
        self.reply(code, {"error": {"message": msg, "type": "invalid_request_error" if code < 500 else "server_error", "code": code}})

    def allowed(self):
        g = self.gate
        if not g.key:
            # 沒有金鑰只給這台自己用；別的網站把自己的網域指到127.0.0.1也會連得到，所以還要看主機名稱
            host = re.sub(r":\d+$", "", self.headers.get("Host") or "").lower()
            if host in ("127.0.0.1", "localhost"):
                return True
            self.refuse(403, "這個服務只給這台電腦自己用")
            return False
        auth = self.headers.get("Authorization") or ""
        got = auth[7:].strip() if auth[:7].lower() == "bearer " else self.headers.get("x-api-key") or ""
        if hmac.compare_digest(got.encode("utf-8", "replace"), g.key.encode()):
            return True
        self.refuse(401, "金鑰不對，或沒有帶金鑰")
        return False

    def do_GET(self):  # noqa: N802
        g, path = self.gate, urllib.parse.urlsplit(self.path).path.rstrip("/")
        if path == "/health":
            return self.reply(200 if g.loaded else 503, {"status": "ok" if g.loaded else "loading", "loaded": g.loaded, "percent": g.percent, "stage": g.stage})
        if not self.allowed():
            return None
        if path == "/v1/models":
            return self.reply(200, {"object": "list", "data": [{"id": g.raw["alias"], "object": "model", "owned_by": "xconsole", "meta": {"n_ctx": int(g.raw["ctx"])},
                                                                "architecture": {"input_modalities": ["text", "image"] if g.raw.get("vision") else ["text"]}}]})
        return self.refuse(404, "沒有這條路徑")

    def do_POST(self):  # noqa: N802
        g, path = self.gate, urllib.parse.urlsplit(self.path).path.rstrip("/")
        size = self.headers.get("Content-Length") or ""
        # 先把小的內容讀完再回拒絕，不然連線會被重設，對方看不到原因；大的等驗過金鑰才讀
        data = self.rfile.read(int(size)) if size.isdigit() and int(size) <= 1 << 20 else None
        if not self.allowed():
            return None
        target = GATE_PATHS[g.kind].get(path)
        try:
            if not target:
                raise GateRefuse(404, "這個引擎沒有這條API")
            if not size.isdigit() or int(size) > GATE_BODY_MAX:
                raise GateRefuse(413 if size.isdigit() else 411, "請求太大，或沒有寫長度")
            if "json" not in (self.headers.get("Content-Type") or ""):
                raise GateRefuse(415, "Content-Type要是application/json")
            if not g.loaded:
                raise GateRefuse(503, "模型還在載入，請稍後再試")
            try:
                body = json.loads(self.rfile.read(int(size)) if data is None else data)
            except (ValueError, RecursionError):
                raise GateRefuse(400, "請求內容不是JSON") from None
            body = gate_body(g.kind, path, g.raw, g.model, body)
        except GateRefuse as ex:
            return self.refuse(ex.code, str(ex))
        conn = http.client.HTTPConnection("127.0.0.1", g.port, timeout=3600)
        try:
            self.relay(conn, target, body)
        except (OSError, http.client.HTTPException):
            self.close_connection = True                       # 使用者關掉頁面，或引擎斷線：連線一關，引擎就停止生成
        finally:
            conn.close()
        return None

    def relay(self, conn, target, body):
        g, t0, first, seen = self.gate, time.time(), None, {}
        conn.request("POST", target, json.dumps(body).encode(), {"Content-Type": "application/json", "Authorization": f"Bearer {g.token}"})
        resp = conn.getresponse()
        alias = json.dumps(g.raw["alias"]).encode()

        def rename(data):
            return GATE_MODEL_RX.sub(lambda m: b'"model"' + m.group(1) + alias, data, count=1)
        if resp.status >= 400:
            try:
                text = Gate.error_text(json.loads(resp.read(1 << 20)))
            except ValueError:
                text = ""
            # MLX 把處理請求時的任何錯誤都回成404，用戶端會以為是網址錯了
            return self.refuse(400 if resp.status == 404 else resp.status, text or f"引擎回了{resp.status}")
        ctype = resp.headers.get("Content-Type") or "application/json"
        self.send_response(resp.status)
        self.send_header("Content-Type", ctype)
        self.send_header("X-Content-Type-Options", "nosniff")
        if "text/event-stream" not in ctype:
            data = rename(resp.read())
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            self.count(data, seen)
        else:
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            for line in resp:
                if line.startswith(b"data:"):
                    line = rename(line)
                    if b'"usage"' in line or b'"timings"' in line:
                        self.count(line[5:], seen)
                    first = first or time.time()
                self.wfile.write(line)
                if line in (b"\n", b"\r\n"):
                    self.wfile.flush()
        if g.kind == "magnitude" and seen:                     # MLX 由它自己那一層印，這裡不重複算
            print(gate_log_line(seen, t0, first, time.time()), flush=True)
        return None

    @staticmethod
    def count(data, seen):
        try:
            obj = json.loads(data)
        except ValueError:
            return
        if isinstance(obj, dict):
            gate_usage(obj, seen)


def run_gate(cfg_path):
    """服務的進入點：這個行程就是閘口。"""
    raw = load_json(cfg_path, None)
    if not raw or raw.get("engine") not in GATE_KINDS:
        sys.exit(f"讀不到設定檔 {cfg_path}")
    Gate(raw, os.path.basename(cfg_path)[:-len(f"-{raw['engine']}.json")]).run()


# ---- 手動匯入安裝包：不能連外的機器，把官方的壓縮檔（或自己編好的）從瀏覽器送上來裝
# 分塊送、可以續傳（同 GGUF 匯入）；送齊後算 sha256（有填官方的就要對得上），解壓縮時任何檔案落到資料夾外面就整個拒絕
ENG_IMPORT_RX = re.compile(r"[A-Za-z0-9][\w.+-]{0,150}\.(?:zip|tar\.gz|tgz)")
ENG_IMPORT_MAX = 4 << 30
IMPORT_MARK = ".xconsole-exe"        # 手動匯入的包：執行檔在包裡的相對位置
IMPORT_DIR = os.path.join(ENGINE_DIR, "import")


def _imp_paths(kind, name):
    if kind not in ENGINES or not ENG_IMPORT_RX.fullmatch(name or ""):
        raise ValueError("安裝包要是 .zip、.tar.gz 或 .tgz，檔名只能用英數、底線、點、加號、連字號")
    return inside(IMPORT_DIR, f"{kind}-{name}"), inside(IMPORT_DIR, f"{kind}-{name}.part")


def engine_import_status(kind, name):
    try:
        final, part = _imp_paths(kind, name)
    except ValueError as ex:
        return 400, {"error": str(ex)}
    out = {"exists": os.path.exists(final), "size": os.path.getsize(final) if os.path.exists(final) else 0,
           "received": os.path.getsize(part) if os.path.exists(part) else 0}
    if out["received"]:
        # 已收到那段開頭（最多 4 MB）的 sha256：瀏覽器比對是不是同一個檔，不是才接著送
        import hashlib
        with open(part, "rb") as fh:
            out["head_sha256"] = hashlib.sha256(fh.read(min(out["received"], UP_EDGE))).hexdigest()
    return 200, out


def engine_import_chunk(kind, name, offset, total, data):
    try:
        final, part = _imp_paths(kind, name)
    except ValueError as ex:
        return 400, {"error": str(ex)}
    if not 0 < total <= ENG_IMPORT_MAX:
        return 400, {"error": "安裝包最大 4 GiB"}
    if not (0 <= offset < total) or offset + len(data) > total or not data:
        return 400, {"error": "分塊的位置或大小不對"}
    with _UP_LOCK:
        if os.path.exists(final):
            os.remove(final)                   # 同名的舊包（上次裝失敗留下的）：以這次送的為準
        have = os.path.getsize(part) if os.path.exists(part) else 0
        if offset != have:
            return 409, {"error": "要從已收到的位置接著送", "received": have}
        if offset == 0:
            os.makedirs(IMPORT_DIR, mode=0o700, exist_ok=True)
            free = disk_free(IMPORT_DIR)[0]
            if total * 3 / GIB + 5 >= free:    # 壓縮檔＋解開後＋餘裕
                return 400, {"error": f"磁碟不夠：安裝包 {total / GIB:.1f} GiB，解開要約三倍空間，這台只剩 {free} GiB"}
        with open(part, "ab") as fh:
            fh.write(data)
        have += len(data)
        if have < total:
            return 200, {"received": have}
        with open(part, "rb") as fh:
            head = fh.read(4)
        if not (head.startswith(b"PK\x03\x04") or head.startswith(b"\x1f\x8b")):
            os.remove(part)
            return 400, {"error": "送完了，但這不是 zip 或 tar.gz（檔頭不對），已刪除"}
        os.replace(part, final)
    return 200, {"received": have, "done": True}


def engine_import_cancel(kind, name):
    try:
        final, part = _imp_paths(kind, name)
    except ValueError as ex:
        return 400, {"error": str(ex)}
    for f in (final, part):
        if os.path.exists(f):
            os.remove(f)
    return 200, {"ok": True}


def _find_exe(root, target, depth=4):
    """解開的資料夾裡找執行檔（官方的包有的直接放、有的包一層 build/bin/）：取最淺的那支。"""
    hits = []
    base = root.rstrip(os.sep).count(os.sep)
    for d, dirs, files in os.walk(root):
        if d.count(os.sep) - base >= depth:
            dirs[:] = []
        if target + EXE in files:
            hits.append(os.path.join(d, target + EXE))
    return min(hits, key=lambda x: x.count(os.sep), default=None)


def _import_run(st, log, kind):
    import hashlib
    eng = ENGINES[kind]
    arc = st["archive"]
    tmp = os.path.join(IMPORT_DIR, f"{kind}-unpack")

    def note(text):
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(text + "\n")

    try:
        st["phase"] = "核對"
        save_json(eng["file"], st)
        h = hashlib.sha256()
        with open(arc, "rb") as fh:
            for b in iter(lambda: fh.read(1 << 20), b""):
                if _BUILD["cancel"]:
                    raise RuntimeError("已取消")
                h.update(b)
        sha = h.hexdigest()
        st["sha256"] = sha
        note(f"sha256：{sha}")
        if st.get("expect") and st["expect"] != sha:
            raise RuntimeError(f"sha256 跟你填的不一樣（算出來是 {sha}），可能下載不完整或被改過，不安裝")
        if not st.get("expect"):
            note("沒有填官方的 sha256：請自己到官方版本頁核對上面這串")

        def stop_if_cancelled():
            if _BUILD["cancel"]:
                raise RuntimeError("已取消")

        stop_if_cancelled()
        st["phase"] = "解壓縮"
        save_json(eng["file"], st)
        shutil.rmtree(tmp, ignore_errors=True)
        os.makedirs(tmp, mode=0o700)
        _safe_extract(arc, tmp)
        stop_if_cancelled()
        exe = _find_exe(tmp, eng["target"])
        if not exe:
            raise RuntimeError(f"安裝包裡找不到 {eng['target']}{EXE}。請確認是 {eng['name']} 這台系統用的版本")
        if OS != "windows":
            os.chmod(exe, 0o700)
        st["phase"] = "試跑"
        save_json(eng["file"], st)
        crt = win_crt_fill(os.path.dirname(exe))
        if crt:
            note(f"這台沒有Visual C++執行階段，已從xConsole內附的那份補上：{'、'.join(crt)}")
        flag = "--version" if kind == "llama" else "--help"
        try:
            vp = subprocess.run([exe, flag], capture_output=True, text=True, **CMD_TEXT, timeout=60,
                                env=llama_launch_env(exe) if kind == "llama" else None)
            rc, out, err = vp.returncode, vp.stdout.strip(), vp.stderr.strip()
        except (OSError, subprocess.TimeoutExpired) as ex:
            rc, out, err = 1, "", explain_oserror(ex)
        if rc != 0:
            why = win_exit_hint(rc) or (err or out)[-200:] or f"結束碼 {rc}"
            raise RuntimeError(f"裝好了但跑不起來，可能不是這台系統或顯示卡用的版本：{why}")
        note(f"試跑成功：{(out + err).splitlines()[-1] if kind == 'llama' and (out + err) else os.path.basename(exe)}")
        stop_if_cancelled()
        # 整包搬過去（不是只搬執行檔那一層）：有的包把函式庫或執行期資料放在旁邊的資料夾。
        # 執行檔在包裡的位置寫進 .xconsole-exe，llama_globs／sd_candidates 照這個找
        inner = [x for x in os.listdir(tmp) if not x.startswith(".")]
        root = os.path.join(tmp, inner[0]) if len(inner) == 1 and os.path.isdir(os.path.join(tmp, inner[0])) else tmp
        rel = os.path.relpath(exe, root)
        dest = inside(HOME, eng["dir"].format(f"import-{sha[:8]}"))
        if os.path.exists(dest):
            shutil.rmtree(dest)
        os.replace(root, dest)
        with open(os.path.join(dest, IMPORT_MARK), "w", encoding="utf-8") as fh:
            fh.write(rel.replace(os.sep, "/"))
        shutil.rmtree(tmp, ignore_errors=True)
        os.remove(arc)
        st.update(state="done", phase="完成", dest=dest, exe=os.path.join(dest, rel))
    except Exception as ex:  # noqa: BLE001
        shutil.rmtree(tmp, ignore_errors=True)
        st.update(state="cancelled" if _BUILD["cancel"] else "failed", error=str(ex)[:300])
    st["ended"] = time.time()
    save_json(eng["file"], st)
    with _BUILD_LOCK:
        _BUILD["thread_alive"] = False


def engine_import_install(kind, name, expect=""):
    try:
        final, _ = _imp_paths(kind, name)
    except ValueError as ex:
        return 400, {"error": str(ex)}
    expect = str(expect or "").strip().lower()
    if expect and not re.fullmatch(r"[0-9a-f]{64}", expect):
        return 400, {"error": "sha256 要是 64 個十六進位字元（官方版本頁每個檔案旁邊那串），不確定就留空"}
    if not os.path.exists(final):
        return 404, {"error": "這個安裝包還沒送齊"}
    eng = ENGINES[kind]
    with _BUILD_LOCK:
        if _BUILD.get("thread_alive"):
            return 409, {"error": "這台正在安裝，等它裝完再匯入"}
        os.makedirs(ENGINE_DIR, mode=0o700, exist_ok=True)
        log = engine_file("build", f"-{kind}-build.log")
        open(log, "w").close()
        st = {"state": "running", "phase": "準備", "tag": name, "backend": "手動匯入", "mode": "import", "archive": final,
              "expect": expect, "log": log, "started": time.time()}
        save_json(eng["file"], st)
        _BUILD.update(cancel=False, thread_alive=True, kind=kind, proc=None)
    threading.Thread(target=_import_run, args=(st, log, kind), daemon=True).start()
    return 200, {"ok": True}


def parse_tag_refs(out, rx=r"b(\d+)"):
    """git ls-remote 的正式版標籤 → {編號: (標籤, commit)}。附註式標籤要取 ^{} 那一行（指向的 commit），不是標籤物件本身。"""
    refs, peeled = {}, {}
    for h, tag, n, pe in re.findall(r"^([0-9a-f]{40})\s+refs/tags/(" + rx + r")(\^\{\})?$", out, re.M):
        (peeled if pe else refs)[int(n)] = (tag, h)
    return {**refs, **peeled}


def pick_build_ref(refs, pin, tag_rx):
    """Linux 在這台編譯要用哪一版：云碩驗證過的那一版還在、commit 也對得上就用它，否則用官方最新版。回 (標籤, commit)。"""
    m = re.fullmatch(tag_rx, (pin or {}).get("tag") or "")
    hit = refs.get(int(m.group(1))) if m else None
    if hit and hit[1] == (pin.get("commit") or hit[1]):
        return hit
    return refs[max(refs)]


def _compile_plan(kind, min_build=0):
    """在這台編譯之前要備齊的：編譯工具、要編哪一版、記憶體夠開幾個並行。回 (200, (工作狀態, 編譯設定)) 或 (碼, {"error"})。"""
    eng = ENGINES[kind]
    pre = build_prereqs(kind, compiling=True)
    if pre["missing"]:
        return 400, {"error": f"這台缺少編譯工具，請 IT 先執行：{pre['apt']}", "missing": pre["missing"]}
    rc, out, _ = sh(["git", "ls-remote", "--tags", eng["repo"], eng["glob"]], timeout=60)
    refs = parse_tag_refs(out, eng["tag_rx"])
    if rc != 0 or not refs:
        return 502, {"error": f"連不到 GitHub 取 {eng['name']} 的版本清單；這台要能連外，或把編好的 {eng['target']} 複製進來"}
    pin = (engine_pins()[0] or {}).get(kind)
    tag, commit = pick_build_ref(refs, None if pin and tag_number(kind, pin["tag"]) < min_build else pin, eng["tag_rx"])
    # 編譯很吃記憶體（每個並行約 1.5 GiB）：照系統記憶體扣掉底線後的餘裕決定並行數，連一個都放不下就不編。
    # 統一記憶體機邊跑大模型邊編譯，可能把整台拖死，這正是這套系統要防的事
    ram = ram_pool()
    room = ram["free_gib"] - floors(registry()["machine"])["ram"]
    jobs = min(pre["jobs"], int(room // 1.5))
    if jobs < 1:
        return 409, {"error": f"系統記憶體只剩 {ram['free_gib']:.0f} GiB，扣掉 {floors(registry()['machine'])['ram']:.0f} GiB 底線後"
                              "不夠編譯。請先停掉一個模型再編"}
    pre["jobs"] = jobs
    return 200, ({"state": "running", "phase": "準備", "tag": tag, "commit": commit, "backend": pre["backend"],
                  "dest": inside(HOME, eng["dir"].format(tag)), "jobs": jobs}, pre)


def start_build(kind="llama", min_build=0):
    if OS == "windows" or (OS == "darwin" and prebuilt_chain(kind)):
        return start_prebuilt(kind, min_build)
    if prebuilt_chain(kind):
        code, r = start_prebuilt(kind, min_build)
        if code != 502:                     # 502：清單與官方都拿不到這一種，改在這台編譯
            return code, r
    eng = ENGINES[kind]
    with _BUILD_LOCK:
        if _BUILD.get("thread_alive"):
            return 409, {"error": "已經在編譯了" if _BUILD.get("kind") == kind
                         else f"這台正在編譯 {engine_name(_BUILD['kind'])}，等它編完再編（同時編兩個會把記憶體吃光）"}
        code, r = _compile_plan(kind, min_build)
        if code != 200:
            return code, r
        st, pre = r
        os.makedirs(ENGINE_DIR, mode=0o700, exist_ok=True)
        log = engine_file("build", f"-{kind}-build.log")
        open(log, "w").close()
        st.update(log=log, started=time.time())
        save_json(eng["file"], st)
        _BUILD.update(cancel=False, thread_alive=True, kind=kind)
    threading.Thread(target=_build_run, args=(st, pre, log, kind), daemon=True).start()
    return 200, {"ok": True, "tag": st["tag"], "backend": pre["backend"]}


def cancel_build(kind="llama"):
    with _BUILD_LOCK:
        if not _BUILD.get("thread_alive") or _BUILD.get("kind") != kind:
            return 409, {"error": "沒有正在進行的編譯"}
        _BUILD["cancel"] = True
        proc = _BUILD["proc"]
    if proc:
        kill_tree(proc.pid)
    return 200, {"ok": True}


def do_logs(slot_id, lines=300):
    reg = registry()
    slot = next((s for s in reg["slots"] if s["id"] == slot_id), None)
    if not slot or not slot.get("unit"):
        return 404, {"error": "沒有這個欄位"}
    try:
        if SYSTEMD:
            flag = "--user " if unit_scope(slot["unit"]) == "user" else ""
            _, out, err = sh(["journalctl", *flag.split(), "-u", unit_name(slot["unit"]), "-n", int(lines), "--no-pager", "-o", "short-iso"])
        else:
            out, err = "\n".join(tail_lines(SUP.log_path(unit_name(slot["unit"])) or "", int(lines))), ""
    except ValueError as ex:
        return 400, {"error": str(ex)}
    text = out or err
    if slot.get("log") and os.path.exists(slot["log"]):
        out2 = "\n".join(tail_lines(slot["log"], int(lines)))
        if out2:
            text = (text + "\n----- 服務自己的 log -----\n" + out2).strip()
    return 200, {"slot": slot_id, "unit": slot["unit"], "text": text[-150000:]}


# ---------------------------------------------------------------- 網頁上管理這台：機器設定與欄位
# 不開放整份覆寫登錄檔：拿到權杖的人就能把欄位的記錄檔指到 ~/.ssh/id_rsa，再從 /logs 讀出來。
# 這裡只收白名單欄位；路徑類的設定（存放區、llama-server）逐項檢查，欄位的記錄檔與設定檔路徑一律不能從網頁改。
MEMORY_MODELS = ("unified_split", "unified_single", "discrete")
GPU_LIMIT_TIP = "（macOS 預設只給 GPU 統一記憶體的 2/3～3/4；可用 sudo sysctl iogpu.wired_limit_mb 調高）" if OS == "darwin" else ""
SYSTEM_DIRS = ("/bin", "/boot", "/dev", "/etc", "/lib", "/lib32", "/lib64", "/proc", "/root",
               "/run", "/sbin", "/sys", "/usr", "/var")
UNIT_RX = re.compile(r"[A-Za-z0-9][\w@.-]{0,90}\.service")
OWN_UNITS = ("xconsole-agent.service", "xconsole.service")


def _apu_like():
    """AMD 的 APU（例 Ryzen AI 395）：CPU 型號裡帶內建顯示（「w/ Radeon 8060S」）。
    不能看 KFD 拓撲：它把同一顆晶片的 CPU 與 GPU 分成兩個節點（.27 實測），以前這樣判斷永遠判不出 APU。"""
    return "Radeon" in cpu_name()


def nvidia_shared_memory(gpus):
    """NVIDIA 的 CPU 與 GPU 合一晶片（DGX Spark、RTX Spark 筆電）：GPU 用的就是系統記憶體。
    nvidia-smi 有時照樣回報一個顯存總量，當成獨立顯示卡會把同一塊記憶體算兩次。Windows on ARM 上的 NVIDIA 只有這一種。"""
    return bool(gpus) and has_nvidia() and (
        all(not g.get("vram_total") for g in gpus)
        or (OS == "windows" and platform_machine() in ("arm64", "aarch64"))
        or all(re.search(r"\b(GB10|N1X|RTX Spark)\b", str(g.get("name") or ""), re.I) for g in gpus))


def suggest_memory_model(gpus=None):
    """依硬體建議記憶體架構，回 (代號, 理由)。只是建議，管理者在網頁上確認後才寫入。"""
    gpus = probe_gpus() if gpus is None else gpus
    if OS == "darwin":
        return "unified_single", "Apple Silicon：CPU 與 GPU 共用同一塊統一記憶體（GPU 預設最多只能用到約 2/3～3/4）"
    if os.path.exists("/etc/nv_tegra_release"):
        return "unified_single", "偵測到 Jetson（/etc/nv_tegra_release），GPU 與系統共用同一塊記憶體"
    nvidia = has_nvidia()
    if nvidia_shared_memory(gpus):
        return "unified_single", "NVIDIA 的 CPU 與 GPU 合一晶片（例 DGX Spark、RTX Spark 筆電）：GPU 與系統共用同一塊記憶體"
    if gpus and all(g.get("vendor") == "intel" and not g.get("vram_total") for g in gpus):
        return "unified_single", "Intel 內建顯示晶片：跟系統共用同一塊記憶體"
    if OS == "windows" and not nvidia and gpus and (_apu_like() or all(g.get("vendor") == "intel" for g in gpus)):
        return "unified_single", ("Windows 上的內建顯示晶片（AMD APU／Intel）：除了 BIOS 切的專用記憶體，Windows 還會讓 GPU 借用"
                                  "最多一半的系統記憶體（共用 GPU 記憶體），所以當成一個池算，走 Vulkan 版引擎")
    if not nvidia and gpus and _apu_like():
        return "unified_split", "AMD APU（例 Ryzen AI 395）：BIOS 切一塊給 GPU，系統只剩另一塊，兩塊都要盯"
    if gpus:
        return "discrete", f"偵測到 {len(gpus)} 張獨立顯示卡，各自有顯存，系統記憶體另外一塊"
    preferred = cpu_preferred()
    if preferred:
        return "discrete", f"{preferred['name']}：{preferred['why']}，模型放在系統記憶體"
    return "discrete", "沒有偵測到 GPU；先照獨立顯存算，確認後可以改"


def _rotational(dev):
    """裝置是不是機械硬碟。分割區要往上找到整顆碟的 queue/rotational。"""
    name = os.path.basename(os.path.realpath(dev))
    for cand in (name, re.sub(r"p?\d+$", "", name)):
        v = load_text(f"/sys/block/{cand}/queue/rotational")
        if v is not None:
            return v.strip() == "1"
    return None


_WIN_MEDIA = {"at": 0, "map": {}}


def _win_media_types():
    """Windows：磁碟機代號 → 是不是機械硬碟。Get-PhysicalDisk 的 MediaType（HDD／SSD／Unspecified）。
    一次查全部，快取十分鐘（PowerShell 起一次要一兩秒）。"""
    if time.time() - _WIN_MEDIA["at"] < 600:
        return _WIN_MEDIA["map"]
    ps = ("Get-Partition | Where-Object DriveLetter | ForEach-Object { $n = $_.DiskNumber; "
          "$m = (Get-PhysicalDisk | Where-Object DeviceId -eq \"$n\").MediaType; \"$($_.DriveLetter)=$m\" }")
    rc, out, _ = sh(["powershell", "-NoProfile", "-NonInteractive", "-Command", ps], timeout=30)
    got = {}
    for ln in out.splitlines() if rc == 0 else []:
        m = re.fullmatch(r"([A-Za-z])=(\w*)", ln.strip())
        if m and m.group(2) in ("HDD", "SSD"):
            got[m.group(1).upper()] = m.group(2) == "HDD"
    _WIN_MEDIA.update(at=time.time(), map=got)
    return got


def disk_is_hdd(mnt, dev):
    """存放區那顆碟是不是機械硬碟：True／False，認不出來（虛擬磁碟、USB、RAID 卡）回 None。"""
    if OS == "linux":
        return _rotational(dev)
    if OS == "darwin":
        import plistlib
        rc, out, _ = sh(["diskutil", "info", "-plist", mnt], timeout=15)
        try:
            info = plistlib.loads(out.encode()) if rc == 0 else {}
        except Exception:  # noqa: BLE001
            info = {}
        return (not info["SolidState"]) if isinstance(info.get("SolidState"), bool) else None
    return _win_media_types().get(str(mnt)[:1].upper())


def _mounts():
    """(掛載點, 裝置) 清單：只列真的檔案系統、可以放模型的地方。"""
    if OS == "linux":
        out = []
        for line in (load_text("/proc/mounts") or "").splitlines():
            f = line.split()
            if len(f) >= 3 and f[2] in ("ext4", "xfs", "btrfs", "f2fs"):
                mnt = f[1].replace("\\040", " ")
                if not mnt.startswith(("/boot", "/snap")):
                    out.append((mnt, f[0]))
        return out
    if OS == "darwin":
        # /Volumes 底下另外插的碟；系統自己的（復原、時光機快照、隱藏的）不列
        vols = [os.path.join("/Volumes", v) for v in sorted(os.listdir("/Volumes"))
                if not v.startswith((".", "com.apple")) and v not in ("Recovery", "Preboot", "VM", "Update")] \
            if os.path.isdir("/Volumes") else []
        return [(v, v) for v in ["/", *vols] if os.path.isdir(v) and not os.path.islink(v)]
    import ctypes
    out = []
    for letter in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        root = f"{letter}:\\"
        if os.path.isdir(root) and ctypes.windll.kernel32.GetDriveTypeW(root) == 3:      # 3＝固定磁碟，不列光碟、USB、網路磁碟
            out.append((root, root))
    return out


def storage_choices():
    """可以當存放區的磁碟：實體檔案系統、50 GiB 以上。標出機械硬碟（大模型放上去載入要好幾分鐘）。"""
    out, seen = [], set()
    for mnt, dev in _mounts():
        if mnt in seen:
            continue
        try:
            free, total = disk_free(mnt)
        except OSError:
            continue
        if total < 50:
            continue
        seen.add(mnt)
        under_home = mnt in ("/", HOME[:3]) or HOME.startswith(mnt.rstrip("/\\") + os.sep)
        path = os.path.join(HOME, "models", "gguf") if under_home else os.path.join(mnt, "models", "gguf")
        out.append({"mount": mnt, "device": dev, "total_gib": total, "free_gib": free,
                    "hdd": disk_is_hdd(mnt, dev), "path": path,
                    "writable": os.access(path if os.path.isdir(path) else mnt, os.W_OK)})
    return sorted(out, key=lambda x: (x["hdd"] is True, -x["free_gib"]))


_VERSION_CACHE = {}


def exe_version(path):
    """跑一次 `<執行檔> --version`，依「路徑＋修改時間＋大小」快取：同一支執行檔結果不會變，
    Windows 的 llama-server 一啟動就初始化 Vulkan，每問一次要 2 秒（頁面每次載入會問好幾次）。"""
    try:
        st = os.stat(path)
        key = (path, st.st_mtime_ns, st.st_size)
    except OSError:
        return 1, "", "找不到"
    if key not in _VERSION_CACHE:
        _VERSION_CACHE[key] = sh([path, "--version"], timeout=15)
    return _VERSION_CACHE[key]


def llama_candidates():
    out = []
    for cand in llama_globs():
        rc, o, e = exe_version(cand)
        out.append({"path": cand, "ok": rc == 0, "build": llama_build_no(cand, o + e) or None,
                    "backend": llama_backend(cand)})
    return out


def machine_info():
    reg = registry()
    m = reg["machine"]
    gpus = probe_gpus()
    sug, why = suggest_memory_model(gpus)
    _, models, _ = scan_gguf(reg)
    return {
        "settings": {"memory_model": m.get("memory_model", "discrete"), "confirmed": bool(m.get("confirmed")),
                     "ram_floor_gib": m.get("ram_floor_gib"),
                     "vram_floor_gib": m.get("vram_floor_gib"), "note": m.get("note", ""),
                     "gguf_root": m.get("gguf_root") or "", "llama_server": m.get("llama_server") or "",
                     "strata_root": m.get("strata_root") or "",
                     "model_dirs": model_dirs(reg),
                     "bandwidth_gbs": m.get("bandwidth_gbs"), "ram_bandwidth_gbs": m.get("ram_bandwidth_gbs"),
                     "sd_cli": m.get("sd_cli") or "", "agent_enabled": bool(m.get("agent_enabled")),
                     "gpu_override": m.get("gpu_override"), "hf_mirror": m.get("hf_mirror") or "", "accel": accel(m) or "auto",
                     "github_proxy": m.get("github_proxy") or "", "desktop_enabled": bool(m.get("desktop_enabled"))},
        # 只回「怎麼操作」與不能用的原因；桌面小幫手的埠與權杖絕不出這台
        "desktop": (lambda r: {"how": r[0], "why": r[1] if r[0] is None else None})(desktop_route()),
        "agent": {"enabled": bool(m.get("agent_enabled")), "root": AGENT_ROOT},
        "defaults": {k: DEFAULT_FLOORS[k] for k in MEMORY_MODELS},
        "effective": {"floors": floors(m), "gguf_root": gguf_root(reg), "strata_root": strata_root(reg),
                      "llama_server": llama_server_exe(reg),
                      "sd_cli": sd_cli_exe(reg), "sd_root": sd_root(reg)},
        "chip": chip(m),
        "detect": {"memory_model": sug, "why": why, "hostname": socket.gethostname(),
                   "gpus": [{"id": g["id"], "name": g.get("name"), "vram_gib": round((g.get("vram_total") or 0) / GIB, 1)}
                            for g in gpus],
                   "ram_gib": round(mem_stats()["total"] / GIB, 1), "os": OS, "displays": mac_displays()},
        "storage": storage_choices(),
        "llama": llama_candidates(),
        "sd": sd_candidates(),
        "gguf_count": len(models),
        "units": register_candidates(reg),
    }


def data_bases():
    """存放區只准放在這些位置底下：家目錄、另外掛載的資料碟、常見的資料目錄。"""
    if OS == "darwin":
        return [HOME, *(m for m, _ in _mounts() if m.startswith("/Volumes/"))]
    if OS == "windows":
        # 系統碟也可以（C:\AI-Models 這種常見放法），但系統資料夾、整個使用者資料夾、AppData 由 check_root 擋；
        # 其他固定磁碟整顆都可以（D:\models）
        sysd = os.environ.get("SystemDrive", "C:").upper().rstrip("\\") + "\\"
        return [HOME, sysd, *(m for m, _ in _mounts() if not m.upper().startswith(sysd[:2]))]
    mounts = [m for m, _ in _mounts()]
    # 家目錄所在的分割區（例：/home 獨立掛載）不能整個當允許位置，否則存放區可以設到別的使用者家目錄裡
    return [HOME, *(m for m in mounts if m != "/" and not m.startswith("/boot") and not HOME.startswith(m.rstrip("/") + "/")),
            "/data", "/models", "/srv", "/opt"]


def contained(raw, bases):
    """把管理者填的路徑換成「確認落在某個允許位置底下」的路徑（經 inside() 的 realpath＋前綴檢查）；不在任何一個底下回 None。"""
    real = os.path.realpath(raw)
    for b in bases:
        if not os.path.isdir(b):
            continue
        rb = os.path.realpath(b)
        if real.startswith(rb if rb.endswith(os.sep) else rb + os.sep) and real != rb:
            try:
                return inside(rb, os.path.relpath(real, rb))
            except ValueError:
                return None
    return None


def _place_ok(raw, store, allow_hidden=()):
    """存放區（store=True）／其他模型資料夾共用的位置檢查：在允許的位置底下、不是系統目錄、不是整個使用者資料夾或 AppData、
    不是隱藏資料夾。allow_hidden：可以在隱藏資料夾裡的例外（LM Studio 的 ~/.lmstudio/models），要完全等於或在它底下。
    訊息分兩組寫死（不用「{名稱}要…」拼字），介面翻譯才對得上整句。"""
    p = expand(str(raw or "").strip())
    if not os.path.isabs(p):
        return None, ("存放區要寫完整路徑（/ 開頭、磁碟代號開頭，或 ~/ 開頭）" if store
                      else "模型資料夾要寫完整路徑（/ 開頭、磁碟代號開頭，或 ~/ 開頭）")
    bases = data_bases()
    real = contained(p, bases)
    if real is None:
        if OS == "windows":
            return None, ("存放區要放在磁碟上的一個資料夾裡，例：C:\\AI-Models、D:\\models（不能是磁碟根目錄本身）" if store
                          else "模型資料夾要是磁碟上的一個資料夾，例：C:\\models、D:\\AI-Models（不能是磁碟根目錄本身）")
        return None, ("存放區要放在家目錄、另外掛載的資料碟，或 /data、/models、/srv、/opt 底下（不能是這些位置本身）" if store
                      else "模型資料夾要在家目錄、另外掛載的資料碟，或 /data、/models、/srv、/opt 底下（不能是這些位置本身）")
    if OS == "linux" and any(real == d or real.startswith(d + "/") for d in SYSTEM_DIRS):
        return None, f"{real} 是系統目錄，不能當存放區" if store else f"{real} 是系統目錄，不能當模型資料夾"
    if OS == "windows" and not real.lower().startswith(os.path.realpath(HOME).lower() + os.sep):
        parts = [x for x in re.split(r"[\\/]+", os.path.splitdrive(real)[1]) if x]
        if not parts or parts[0].lower() in WIN_DENY:
            return None, f"{real} 是系統資料夾，不能當存放區" if store else f"{real} 是系統資料夾，不能當模型資料夾"
        if parts[0].lower() == "users" and (len(parts) < 3 or parts[2].lower() == "appdata"):
            return None, "不能直接放在使用者資料夾或 AppData 裡；請選裡面的一個資料夾，或像 C:\\AI-Models 這樣另外建一個"
    ok_hidden = any(os.path.normcase(real) == os.path.normcase(h) or os.path.normcase(real).startswith(os.path.normcase(h) + os.sep)
                    for h in (os.path.realpath(x) for x in allow_hidden))
    if not ok_hidden and any(part.startswith(".") for part in re.split(r"[\\/]", real) if part):
        return None, "不能放在隱藏資料夾（例 ~/.ssh、~/.config）裡"
    return real, None


def check_root(raw):
    """存放區：在允許的位置底下、不是隱藏資料夾、不在系統目錄、建得起來而且寫得進去。"""
    if not str(raw or "").strip():
        return "", None
    real, err = _place_ok(raw, True)
    if err:
        return None, err
    try:
        os.makedirs(real, exist_ok=True)
    except OSError as ex:
        return None, f"建不了 {real}：{ex.strerror}"
    if not os.access(real, os.W_OK):
        return None, f"代理的帳號寫不進 {real}，請先調整這個資料夾的權限"
    return real, None



def known_model_dirs():
    """別的程式常把 GGUF 放的地方：LM Studio、自己建的 models 資料夾、常見的 C:\\AI-Models。"""
    c = [os.path.join(HOME, ".lmstudio", "models"), os.path.join(HOME, ".cache", "lm-studio", "models"),
         os.path.join(HOME, "models"), os.path.join(HOME, "AI-Models")]
    if OS == "windows":
        for drv, _ in _mounts():
            c += [os.path.join(drv, x) for x in ("models", "AI-Models", "LLM", "gguf")]
    return c


def check_model_dir(raw):
    """其他模型資料夾：位置規則跟存放區一樣（LM Studio 的隱藏資料夾例外），要已經存在；不必寫得進去，xConsole 只讀。"""
    real, err = _place_ok(raw, False, allow_hidden=[d for d in known_model_dirs() if os.sep + "." in d])
    if err:
        return None, err
    if not os.path.isdir(real):
        return None, f"{real} 不存在或不是資料夾"
    if not os.access(real, os.R_OK):
        return None, f"代理的帳號讀不到 {real}，請先調整這個資料夾的權限"
    return real, None


_SUGGEST = {"at": 0, "out": []}


def model_dir_suggestions(reg=None):
    """這台已經有 GGUF、但還沒加進來的資料夾（給模型庫頁一鍵加入）。60 秒內重複問直接回上次的結果。"""
    if time.time() - _SUGGEST["at"] < 60:
        return _SUGGEST["out"]
    reg = reg or registry()
    have = {os.path.normcase(os.path.realpath(x)) for x in [gguf_root(reg), *model_dirs(reg)]}
    # 存放區裡用符號連結指過去的檔，已經在模型庫了，不能再提示「加進來」（實機踩到：原檔在 ~/models/<模型>/，存放區放連結）。
    # 走法跟模型掃描一樣用 _walk_dirs（三層、最多 EXT_MAX_DIRS 個資料夾）：資料夾連結指回上層時不會無限展開；副檔名不分大小寫
    linked = set()
    for r in [gguf_root(reg), *model_dirs(reg)]:
        for _, full in _walk_dirs(r, 3):
            try:
                names = os.listdir(full)
            except OSError:
                continue
            linked |= {os.path.normcase(os.path.realpath(os.path.join(full, f))) for f in names if f.lower().endswith(".gguf")}
    out = []
    for d in known_model_dirs():
        real = os.path.realpath(d)
        if os.path.normcase(real) in have or not os.path.isdir(real) or _under(real, gguf_root(reg)) \
                or any(_under(real, x) for x in model_dirs(reg)) or check_model_dir(real)[1]:
            continue
        n, size = 0, 0
        for _, full in _walk_dirs(real, 3, [gguf_root(reg), sd_root(reg), *model_dirs(reg)]):
            try:
                for f in os.listdir(full):
                    fp = os.path.join(full, f)
                    if f.lower().endswith(".gguf") and not is_mmproj(f) and not AUX_GGUF_RX.search(f[:-5]) and os.path.isfile(fp) \
                            and os.path.normcase(os.path.realpath(fp)) not in linked:
                        sz = os.path.getsize(fp)
                        if sz >= EXT_MIN_BYTES:
                            n, size = n + 1, size + sz
            except OSError:
                continue
        if n:
            out.append({"path": real, "count": n, "size_gib": round(size / GIB, 1)})
    _SUGGEST.update(at=time.time(), out=out)
    return out


@_locked
def set_model_dirs(body):
    """加入或移出一個其他模型資料夾。移出只是不再列出，檔案不動。"""
    reg = registry()
    cur = model_dirs(reg)
    if body.get("add"):
        real, err = check_model_dir(body["add"])
        if err:
            return 400, {"error": err}
        if _under(real, gguf_root(reg)):
            return 400, {"error": "這是 xConsole 自己的存放區（或在它裡面），裡面的模型本來就會列出來，不用另外加"}
        if any(os.path.normcase(os.path.realpath(x)) == os.path.normcase(real) for x in cur):
            return 200, {"ok": True, "dirs": cur}
        if len(cur) >= MODEL_DIRS_MAX:
            return 400, {"error": f"其他模型資料夾最多 {MODEL_DIRS_MAX} 個"}
        cur = [*cur, real]
        mark_imported(real)
    elif body.get("remove"):
        want = os.path.normcase(os.path.realpath(expand(str(body["remove"]))))
        left = [x for x in cur if os.path.normcase(os.path.realpath(x)) != want]
        if len(left) == len(cur):
            return 404, {"error": "清單裡沒有這個資料夾"}
        gone = {os.path.realpath(x) for x in cur} - {os.path.realpath(x) for x in left}
        for sl in reg["slots"]:
            c = slot_config(sl) or {}
            if c.get("_native") and any(os.path.realpath(c["_native"]).startswith(g + os.sep) for g in gone):
                return 409, {"error": f"欄位 {sl['id']} 正在用這個資料夾裡的模型，先換成別的模型再移出"}
        cur = left
    else:
        return 400, {"error": "要帶 add 或 remove"}
    reg = registry()
    reg["machine"]["model_dirs"] = cur
    save_json(REGISTRY, reg)
    _SUGGEST["at"] = 0
    return 200, {"ok": True, "dirs": cur}

def check_llama(raw):
    """llama-server：只准家目錄、/opt、/usr/local 底下，檔名就是 llama-server，--version 跑得起來（代理會執行它）。"""
    raw = expand(str(raw or "").strip())
    if not raw:
        return "", None
    allowed = [HOME, "/opt", "/usr/local"] + (["/opt/homebrew"] if OS == "darwin" else [])
    p = contained(raw, allowed)
    if p is None:
        return None, "llama-server 要在家目錄、/opt 或 /usr/local 底下" if OS != "windows" else "llama-server.exe 要在代理的家目錄底下"
    if os.path.basename(p) != "llama-server" + EXE or not os.path.isfile(p) or not os.access(p, os.X_OK):
        return None, f"要指到編好的 llama-server{EXE} 執行檔"
    rc, o, e = sh([p, "--version"], timeout=20)
    if rc != 0 or "version" not in (o + e):
        return None, "這支 llama-server 跑不起來（--version 失敗），可能缺函式庫"
    return p, None


def check_sd_cli(raw):
    """sd-cli：同 llama-server 的規則，檔名就是 sd-cli，--help 跑得起來。"""
    raw = expand(str(raw or "").strip())
    if not raw:
        return "", None
    p = contained(raw, [HOME, "/opt", "/usr/local"] + (["/opt/homebrew"] if OS == "darwin" else []))
    if p is None:
        return None, "sd-cli 要在家目錄、/opt 或 /usr/local 底下" if OS != "windows" else "sd-cli.exe 要在代理的家目錄底下"
    if os.path.basename(p) != "sd-cli" + EXE or not os.path.isfile(p) or not os.access(p, os.X_OK):
        return None, "要指到編好的 sd-cli 執行檔（檔名就是 sd-cli）"
    rc, o, e = sh([p, "--help"], timeout=20)
    if rc != 0:
        return None, "這支 sd-cli 跑不起來（--help 失敗），可能缺函式庫"
    return p, None


def check_mirror(v, kind):
    """Hugging Face 鏡像／GitHub 加速字首：只收 https、不帶帳密與查詢字串。空白＝不用。"""
    v = str(v or "").strip()
    if not v:
        return None, None
    u = urllib.parse.urlparse(v)
    if u.scheme != "https" or not u.hostname or u.username or u.password or u.query or u.fragment or len(v) > 200 \
            or re.search(r"[\s<>\"']", v):
        return None, ("Hugging Face 鏡像" if kind == "hf_mirror" else "GitHub 加速字首") + "只收 https:// 開頭、不帶帳密與查詢字串的網址"
    return (v.rstrip("/") if kind == "hf_mirror" else (v if v.endswith("/") else v + "/")), None


@_locked
def save_machine(body):
    reg = registry()
    m = reg["machine"]
    mm = body.get("memory_model", m.get("memory_model"))
    if mm not in MEMORY_MODELS:
        return 400, {"error": "記憶體架構只能是 " + "、".join(MEMORY_MODELS)}
    new = {"memory_model": mm}
    for k in ("ram_floor_gib", "vram_floor_gib"):
        v = body.get(k)
        if v in (None, ""):
            new[k] = None
            continue
        try:
            v = float(v)
        except (TypeError, ValueError):
            return 400, {"error": "底線要填數字（GiB）"}
        if not 0 <= v <= 256:
            return 400, {"error": "底線要在 0～256 GiB 之間"}
        new[k] = v
    for k in ("bandwidth_gbs", "ram_bandwidth_gbs"):
        v = body.get(k)
        if v in (None, ""):
            new[k] = None
            continue
        try:
            v = float(v)
        except (TypeError, ValueError):
            return 400, {"error": "記憶體頻寬要填數字（GB/s）"}
        if not 1 <= v <= 20000:
            return 400, {"error": "記憶體頻寬要在 1～20000 GB/s 之間"}
        new[k] = v
    if "gpu_override" in body:
        ov = body.get("gpu_override")
        if ov in (None, "", "auto"):
            new["gpu_override"] = None
        elif ov == "cpu":
            new["gpu_override"] = "cpu"
        elif isinstance(ov, dict):
            preferred = cpu_preferred()
            if preferred:
                return 400, {"error": f"這台的{preferred['name']}不能指定成顯示卡：{preferred['why']}。請改選「自動偵測」"}
            name = str(ov.get("name") or "").strip()
            if not 1 <= len(name) <= 80 or re.search(r"[\x00-\x1f<>]", name):
                return 400, {"error": "顯示卡名稱要 1～80 個字"}
            if ov.get("vendor") not in GPU_VENDORS:
                return 400, {"error": "顯示卡廠牌只能是 " + "、".join(GPU_VENDORS)}
            try:
                vg = float(ov.get("vram_gib"))
            except (TypeError, ValueError):
                return 400, {"error": "顯存要填數字（GiB）"}
            if not 0.5 <= vg <= 4096:
                return 400, {"error": "顯存要在 0.5～4096 GiB 之間"}
            new["gpu_override"] = {"name": name, "vendor": ov["vendor"], "vram_gib": vg}
        else:
            return 400, {"error": "手動指定顯示卡的格式不對"}
    for k in ("hf_mirror", "github_proxy"):
        if k in body:
            v, err = check_mirror(body.get(k), k)
            if err:
                return 400, {"error": err}
            new[k] = v
    note = str(body.get("note") or "")
    if len(note) > 300 or re.search(r"[\x00-\x08\x0b-\x1f]", note):
        return 400, {"error": "備註最多 300 字，不能有控制字元"}
    new["note"] = note
    root, err = check_root(body.get("gguf_root"))
    if err:
        return 400, {"error": err}
    exe, err = check_llama(body.get("llama_server"))
    if err:
        return 400, {"error": err}
    sd, err = check_sd_cli(body.get("sd_cli"))
    if err:
        return 400, {"error": err}
    new["gguf_root"], new["llama_server"], new["sd_cli"] = root, exe, sd
    if "strata_root" in body:
        sroot, err = check_root(body.get("strata_root"))
        if err:
            return 400, {"error": err}
        new["strata_root"] = sroot or None       # 已經裝好的不搬：欄位記的是絕對路徑，照樣能跑
    if "desktop_enabled" in body:
        if not isinstance(body["desktop_enabled"], bool):
            return 400, {"error": "操作電腦要是 true 或 false"}
        if body["desktop_enabled"]:
            if not m.get("desktop_enabled"):
                # 只擋「從關到開」：已經開著的機器桌面暫時不在（例如沒人登入），存其他設定不能被擋
                how, why = desktop_route()
                if how is None:
                    return 400, {"error": f"這台不能操作桌面：{why}"}
                if how == "helper":
                    # 小幫手的設定檔在程式結束後還會留著：實際問一次，問不到就不給開
                    code, _ = desktop_call("GET", "/desktop/info", timeout=5)
                    if code != 200:
                        return 400, {"error": "這台不能操作桌面：桌面小幫手沒有在執行，請用要操作的那個帳號登入這台的桌面"}
            m["desktop_enabled"] = True
        else:
            m.pop("desktop_enabled", None)
    if "agent_enabled" in body:
        # 沒帶就不動（只改其他設定的畫面不會順手把它關掉）
        if not isinstance(body["agent_enabled"], bool):
            return 400, {"error": "Agent 模式要是 true 或 false"}
        if body["agent_enabled"]:
            m["agent_enabled"] = True
        else:
            m.pop("agent_enabled", None)
    m["confirmed"] = True             # 管理者在網頁上確認過記憶體架構（不再拿偵測建議比對）
    if any((m.get(k) or None) != (new.get(k) or None) for k in ("bandwidth_gbs", "ram_bandwidth_gbs")):
        # 校正倍數與擬合都是照舊頻寬算的，頻寬改了就作廢，之後對話再重新量
        for k in ("speed_factor", "speed_factor_n", "speed_fit"):
            m.pop(k, None)
    for k, v in new.items():
        if v in (None, "") and k not in ("memory_model", "note"):
            m.pop(k, None)
        else:
            m[k] = v
    save_json(REGISTRY, reg)
    return 200, {"ok": True, "settings": machine_info()["settings"]}


def register_candidates(reg=None):
    """這台可以登記成欄位的服務：使用者自己建立的 systemd 使用者服務（服務檔在家目錄或執行期目錄底下），
    扣掉 xConsole 自己的、已經登記過的。系統內建的桌面服務（GNOME、音效、印表機…）一台就上百個，全列出來管理者找不到自己的。"""
    if not SYSTEMD:
        return []                     # 沒有 systemd：只能用 xConsole 自己建的模型服務，沒有「既有服務」可登記
    reg = reg or registry()
    used = {s.get("unit") for s in reg["slots"]} | {e.get("unit") for s in reg["slots"]
                                                   for e in (s.get("engines") or {}).values()}
    _, out, _ = sh(["systemctl", "--user", "list-unit-files", "--type=service", "--no-legend", "--no-pager"], timeout=20)
    names = [u for u in ((ln.split() or [""])[0] for ln in out.splitlines())
             if UNIT_RX.fullmatch(u) and u not in OWN_UNITS and u not in used and "@" not in u
             and not re.fullmatch(r"xc-.*-llama\.service", u)]
    if not names:
        return []
    _, show, _ = sh(["systemctl", "--user", "show", "-p", "Id", "-p", "FragmentPath", "--", *names], timeout=30)
    own_dirs = ("/home/", os.path.realpath(HOME) + "/", f"/run/user/{os.getuid()}/systemd/user/")
    mine = []
    for block in show.split("\n\n"):
        kv = dict(ln.split("=", 1) for ln in block.splitlines() if "=" in ln)
        frag = kv.get("FragmentPath", "")
        if kv.get("Id") in names and frag.startswith(own_dirs):
            mine.append(kv["Id"])
    return sorted(mine)


def _slot_fields(body, base):
    """欄位的白名單欄位。沒有記錄檔、設定檔路徑：那兩個從網頁開放就能讀任意檔案。"""
    out = {}
    role = str(body.get("role", base.get("role", "")) or "").strip()
    if not 1 <= len(role) <= 12 or re.search(r"[\x00-\x1f<>]", role):
        return None, "角色名稱要 1～12 個字"
    out["role"] = role
    tier = str(body.get("tier", base.get("tier", "")) or "").strip()
    if len(tier) > 12 or re.search(r"[\x00-\x1f<>]", tier):
        return None, "等級最多 12 個字"
    out["tier"] = tier
    caps = body.get("caps", base.get("caps") or [])
    if not isinstance(caps, list) or len(caps) > 6 or any(
            not isinstance(c, str) or not 1 <= len(c.strip()) <= 12 or re.search(r"[\x00-\x1f<>]", c) for c in caps):
        return None, "能力標籤最多 6 個，每個 1～12 個字"
    out["caps"] = [c.strip() for c in caps]
    for k in ("est_vram_gib", "est_ram_gib"):
        v = body.get(k, base.get(k))
        if v in (None, ""):
            out[k] = None
            continue
        try:
            v = float(v)
        except (TypeError, ValueError):
            return None, "預估記憶體要填數字（GiB）"
        if not 0 <= v <= 1024:
            return None, "預估記憶體要在 0～1024 GiB 之間"
        out[k] = v
    if "port" in body or "port" in base:
        v = body.get("port", base.get("port"))
        if v in (None, ""):
            out["port"] = None
        else:
            try:
                v = int(v)
            except (TypeError, ValueError):
                return None, "埠要填 1～65535 的數字"
            if not 1 <= v <= 65535:
                return None, "埠要填 1～65535 的數字"
            out["port"] = v
    out["critical"] = bool(body.get("critical", base.get("critical", False)))
    note = str(body.get("note", base.get("note", "")) or "")
    if len(note) > 300 or re.search(r"[\x00-\x08\x0b-\x1f]", note):
        return None, "備註最多 300 字"
    out["note"] = note
    if "model" in body and base.get("kind") not in GEN_KINDS:
        name = str(body.get("model") or "").strip()
        if len(name) > 60 or re.search(r"[\x00-\x1f<>]", name):
            return None, "顯示名稱最多 60 個字"
        out["model"] = name
    return out, None


@_locked
def add_slot(body):
    reg = registry()
    kind = body.get("type")
    if kind not in ("empty", "service"):
        return 400, {"error": "type 只能是 empty（空欄位）或 service（登記已在跑的服務）"}
    fields, err = _slot_fields(body, {})
    if err:
        return 400, {"error": err}
    taken = {s["id"] for s in reg["slots"]}
    sid = next(f"slot{i}" for i in range(1, 1000) if f"slot{i}" not in taken)
    slot = {"id": sid, **{k: v for k, v in fields.items() if v is not None}}
    if kind == "service":
        unit = str(body.get("unit") or "")
        if unit not in register_candidates(reg):
            return 400, {"error": f"{unit or '（沒填）'} 不是這台可以登記的服務（要是使用者層、還沒登記過的 systemd 服務）"}
        slot["unit"] = unit
        slot.setdefault("model", unit.removesuffix(".service"))
    reg["slots"].append(slot)
    save_json(REGISTRY, reg)
    return 200, {"ok": True, "slot": slot}


@_locked
def edit_slot(sid, body):
    reg = registry()
    slot = next((s for s in reg["slots"] if s["id"] == sid), None)
    if not slot:
        return 404, {"error": f"沒有這個欄位：{sid}"}
    fields, err = _slot_fields(body, slot)
    if err:
        return 400, {"error": err}
    for k, v in fields.items():
        if k == "port" and slot.get("kind") in GEN_KINDS:
            continue        # 引擎欄位的埠跟著引擎設定走（API 串接頁改），這裡改了會跟服務實際的埠對不上
        if v is None:
            slot.pop(k, None)
        else:
            slot[k] = v
    save_json(REGISTRY, reg)
    return 200, {"ok": True, "slot": slot}


@_locked
def delete_slot(sid):
    reg = registry()
    slot = next((s for s in reg["slots"] if s["id"] == sid), None)
    if not slot:
        return 404, {"error": f"沒有這個欄位：{sid}"}
    if slot.get("unit") and unit_state(slot["unit"]) in ("active", "activating"):
        return 409, {"error": "這個欄位的服務還在跑，先停止再移除"}
    removed = []
    if slot.get("kind") == "llama" and slot.get("unit") == llama_unit(sid):
        # 這支服務是 xConsole 替這個欄位建的，移除欄位就一起收掉；登記進來的既有服務不動它
        sysctl(slot["unit"], "disable", timeout=30)
        for f in (inside(unit_dir(), slot["unit"]), engine_file(sid, "-llama.json"), engine_file(sid, ".key"),
                  engine_file(sid, "-llama.log")):
            if os.path.exists(f):
                os.remove(f)
                removed.append(os.path.basename(f))
        sh(["systemctl", "--user", "daemon-reload"], timeout=30)
    for k in SIDE_KINDS:
        if not os.path.exists(engine_file(sid, f"-{k}.json")):
            continue
        sysctl(side_unit(sid, k), "disable", timeout=30)
        for f in (inside(unit_dir(), side_unit(sid, k)), engine_file(sid, ".key"),
                  *(engine_file(sid, f"-{k}{x}") for x in (".json", "-native.json", ".log"))):
            if os.path.exists(f):
                os.remove(f)
                removed.append(os.path.basename(f))
        if SYSTEMD:
            sh(["systemctl", "--user", "daemon-reload"], timeout=30)
    strata = slot if slot.get("kind") == "strata" else (slot.get("engines") or {}).get("strata") or {}
    if strata_managed_unit(strata.get("unit"), sid):
        # xConsole 替這個欄位建的 Strata 服務與它的設定一起收掉；裝好的 Strata 程式與模型留著，別的欄位還能用
        sysctl(strata["unit"], "stop")
        sysctl(strata["unit"], "disable", timeout=30)
        for f in (inside(unit_dir(), strata["unit"]), strata.get("config"), engine_file(sid, "-strata.log"),
                  engine_file(sid, "-strata-engine.log")):
            if f and os.path.exists(f):
                os.remove(f)
                removed.append(os.path.basename(f))
        if SYSTEMD:
            sh(["systemctl", "--user", "daemon-reload"], timeout=30)
    reg["slots"] = [s for s in reg["slots"] if s["id"] != sid]
    reg["measure"].pop(sid, None)
    save_json(REGISTRY, reg)
    return 200, {"ok": True, "removed_files": removed,
                 "kept_service": slot.get("unit") if slot.get("unit") and not removed else None}


def do_all(action, force=False):
    reg = registry()
    results = []
    for slot in reg["slots"]:
        if not slot.get("unit"):
            continue
        if action in ("stop", "restart") and slot.get("critical") and not force:
            results.append({"slot": slot["id"], "code": 409,
                            "message": "關鍵服務，略過（要動它請單獨操作）"})
            continue
        code, body = do_control(slot["id"], action, force=force)
        results.append({"slot": slot["id"], "code": code, **body})
    return 200, {"action": action, "results": results}


# ---------------------------------------------------------------- token 累計計數器

# ---------------------------------------------------------------- Agent 模式：在工作資料夾裡讀寫檔案、執行指令
# 每台預設關閉（registry 的 machine.agent_enabled），管理者在「這台的設定」打開才能用。
# 檔案只能動 ~/xconsole-agent/<資料夾>/ 底下：路徑一律 realpath 後檢查（符號連結指出去也擋）。
# 指令本身擋不住（它可以 cd 出去）：所以每一條都要主控台那邊有人按「允許」才會送到這裡，這裡再做三件事——
# 工作目錄固定在該資料夾、有逾時、環境變數拿掉代理權杖與任何 *_KEY／*_TOKEN／*_SECRET。
AGENT_ROOT = os.path.join(HOME, "xconsole-agent")
AGENT_FOLDER_RX = re.compile(r"[^\W_][\w .-]{0,62}[\w-]|[^\W_]")
AGENT_READ_MAX = 1 << 20
AGENT_WRITE_MAX = 2 << 20
AGENT_DOC_MAX = 15 << 20           # PDF、Office檔原樣交給主控台抽字的上限（跟對話附件一樣）
AGENT_PART_MAX = 4 * 1024 * 1024
AGENT_SCAN_MAX = 64 << 20          # 分段讀時為了數總行數最多掃這麼多，再大的檔回「總行數不明」，不讓一次讀檔卡住代理
AGENT_LINES_MAX = 5000
AGENT_OUT_MAX = 32 * 1024
AGENT_TIMEOUT = (120, 600)          # 預設、上限（秒）
AGENT_LIST_MAX = 2000
SECRET_ENV_RX = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL)S?$|^XCONSOLE_", re.I)


def agent_enabled(reg=None):
    return bool((reg or registry())["machine"].get("agent_enabled"))


def _agent_off():
    return 403, {"error": "這台沒有開 Agent 模式。請到「設定 → 機器 → 這台的設定」打開", "disabled": True}


# 連結進來的資料夾（管理者在網頁上用資料夾瀏覽器選這台的任一資料夾）：存在 machine.agent_links {名稱: 絕對路徑}。
# 系統資料夾、磁碟根目錄、家目錄本身、家目錄底下的隱藏設定夾（.ssh、.gnupg…）、xConsole 自己的狀態目錄一律不收。
WIN_DENY = ("windows", "program files", "program files (x86)", "programdata", "$recycle.bin", "system volume information",
            "recovery", "boot")
MAC_DENY = ("/system", "/library", "/applications", "/private", "/cores", "/opt", "/usr", "/bin", "/sbin")
ROOT_ONLY_DENY = ("/volumes", "/mnt", "/media")          # 只擋這幾個本身（裡面的外接碟可以選）


def browse_roots():
    """資料夾瀏覽器、連結資料夾、打開資料夾能碰到的範圍：家目錄、資料磁碟與外接碟（Windows 是各磁碟）。"""
    roots = [os.path.realpath(HOME), os.path.realpath(os.path.expanduser("~"))]
    if OS == "windows":
        roots += [f"{d}:\\" for d in "CDEFGHIJKLMNOPQRSTUVWXYZ" if os.path.isdir(f"{d}:\\")]
    elif OS == "darwin":
        roots += ["/Volumes"]
    else:
        roots += [d for d in ("/mnt", "/media", "/data", "/srv") if os.path.isdir(d)]
    return roots


def in_browse_roots(path, roots=None):
    """正規化之後要落在某個允許的根目錄底下，才回正規化後的路徑；否則回 None。"""
    full = os.path.realpath(os.path.expanduser(str(path or "")))
    for root in roots or browse_roots():
        r = os.path.realpath(root)
        base = r if r.endswith(os.sep) else r + os.sep
        # 分開寫：剛好是根目錄就回根目錄本身（不是使用者給的字串），其餘要 startswith 通過才回（CodeQL 認得這個檢查）
        if full == r:
            return r
        if full.startswith(base):
            return full
    return None


def agent_link_denied(path):
    """這個資料夾能不能給 Agent 用。回 None＝可以，否則回原因。路徑先 realpath（符號連結指到系統資料夾也擋）。"""
    full = in_browse_roots(path)
    if full is None:
        return "只能選家目錄、資料磁碟或外接碟裡的資料夾"
    home = os.path.realpath(HOME)
    low = full.lower().rstrip("\\/")
    if OS == "windows":
        drive, rest = os.path.splitdrive(full)
        parts = [x for x in re.split(r"[\\/]+", rest) if x]
        if not parts:
            return "不能直接用整顆磁碟"
        if parts[0].lower() in WIN_DENY:
            return f"{parts[0]} 是系統資料夾"
        if parts[0].lower() == "users" and len(parts) <= 2:
            return "不能直接用整個使用者資料夾；請選裡面的一個資料夾（例：文件、桌面底下的專案）"
        if parts[0].lower() == "users" and parts[1].lower() not in win_own_users():
            return f"{parts[1]} 是別人的使用者資料夾；只能選這台桌面使用者自己的資料夾"
        if len(parts) >= 3 and parts[0].lower() == "users" and parts[2].lower() == "appdata":
            return "AppData 放的是程式設定與登入資料，不能給 Agent"
        if len(parts) >= 3 and parts[0].lower() == "users" and parts[2].startswith("."):
            return f"{parts[2]} 是隱藏的設定資料夾（可能有金鑰或登入資料）"
    elif not full.startswith(home + os.sep):             # 家目錄底下的不套系統資料夾規則（macOS 的家目錄可能在 /private 底下）
        if full == "/" or any(full == d or full.startswith(d + "/") for d in SYSTEM_DIRS):
            return "這是系統資料夾"
        if OS == "darwin" and any(low == d or low.startswith(d + "/") for d in MAC_DENY):
            return "這是系統資料夾"
        if low in ROOT_ONLY_DENY:
            return "請選裡面的資料夾"
    parent = os.path.dirname(home)
    other = OS != "windows" and parent not in ("/", "") and full.startswith(parent + os.sep) \
        and not full.startswith(home + os.sep) and full.split(os.sep)[len(parent.split(os.sep))] != "Shared"
    if full == home or home.startswith(full + os.sep) or other:
        return "不能直接用整個家目錄、包含家目錄的上層、或別人的家目錄；請選家目錄底下的一個資料夾"
    st = os.path.realpath(STATE_DIR)
    if full == st or full.startswith(st + os.sep) or st.startswith(full + os.sep):
        return "這個資料夾含 xConsole 自己的狀態與金鑰"
    if full.startswith(home + os.sep):
        first = os.path.relpath(full, home).split(os.sep)[0]
        if first.startswith("."):
            return f"{first} 是隱藏的設定資料夾（可能有金鑰或登入資料）"
    if not os.path.isdir(full):
        return "沒有這個資料夾"
    if not os.access(full, os.R_OK | os.W_OK | os.X_OK):
        return "代理帳號對這個資料夾沒有讀寫權限"
    return None


def win_own_users():
    """Windows：代理可以碰的使用者資料夾名稱（小寫）。以 SYSTEM 執行時只有安裝時記下的桌面使用者；
    其他人的 C:\\Users\\<名字> 底下一律不給（SYSTEM 讀得到所有人的檔案）。Public 是共用資料夾，可以。"""
    own = {"public"}
    du = (load_text(os.path.join(STATE_DIR, "desktop-user.txt")) or "").strip()
    if du:
        own.add(du.lower())
    parts = [x for x in re.split(r"[\\/]+", os.path.splitdrive(os.path.realpath(HOME))[1]) if x]
    if len(parts) >= 2 and parts[0].lower() == "users":
        own.add(parts[1].lower())
    me = os.environ.get("USERNAME") or ""
    if me and not me.endswith("$") and me.upper() != "SYSTEM":
        own.add(me.lower())
    return own


def agent_links(reg=None):
    return dict((reg or registry())["machine"].get("agent_links") or {})


def agent_browse(path=""):
    """資料夾瀏覽器（Agent 工作資料夾用）。"""
    if not agent_enabled():
        return _agent_off()
    return browse_dirs(path, agent_link_denied)


def model_dir_browse(path=""):
    """資料夾瀏覽器（加入其他模型資料夾用）：能不能選照 check_model_dir 判斷；
    瀏覽範圍跟 check_model_dir 收的一樣（Linux 的 /models、/opt、另外掛的資料碟也看得到）。"""
    extra = [d for d in data_bases() if os.path.isdir(d)]
    return browse_dirs(path, lambda p: check_model_dir(p)[1], [*browse_roots(), *extra], extra)


# ComfyUI資料夾：只列模型檔的名稱與大小給畫面看，不讀內容、不刪、不搬（那些檔案歸ComfyUI管）
COMFY_FOLDERS = ("diffusion_models", "unet", "checkpoints", "text_encoders", "clip", "vae", "loras")
COMFY_EXT = (".safetensors", ".sft", ".ckpt", ".pt", ".pth", ".bin", ".gguf")
COMFY_SCAN_MAX = 2000


def comfy_models_dir(full):
    """ComfyUI的根目錄或它的models資料夾都收。回 (根目錄, models資料夾) 或 None。"""
    models = os.path.join(full, "models")
    if os.path.isdir(models) and any(os.path.isdir(os.path.join(models, s)) for s in COMFY_FOLDERS):
        return full, models
    if any(os.path.isdir(os.path.join(full, s)) for s in COMFY_FOLDERS):
        return os.path.dirname(full), full
    return None


def comfy_roots():
    """另外裝的ComfyUI只能在家目錄與資料磁碟；內建ComfyUI的資料夾跟著模型存放區走，也收。"""
    st = comfy_installed()
    return [*browse_roots(), *(d for d in data_bases() if os.path.isdir(d)), *([st["data"]] if st and os.path.isdir(st["data"]) else [])]


def comfy_browse(path=""):
    return browse_dirs(path, lambda p: None if comfy_models_dir(p) else "不像ComfyUI資料夾（找不到models或checkpoints、diffusion_models、vae這類子資料夾）",
                       comfy_roots(), [d for d in data_bases() if os.path.isdir(d)])


def comfy_scan(path):
    """管理員指定的ComfyUI資料夾：先確認在允許的範圍內才看。"""
    full = in_browse_roots(str(path or ""), comfy_roots()) if "\x00" not in str(path or "") else None
    if full is None:
        return 400, {"error": "只能指定家目錄、資料磁碟或外接碟底下的資料夾"}
    return comfy_scan_dir(full)


def comfy_scan_dir(full, trusted=False):
    """trusted：內建ComfyUI自己的資料夾，路徑來自代理的狀態檔，不經使用者輸入。"""
    if not os.path.isdir(full):
        return 404, {"error": "沒有這個資料夾"}
    got = comfy_models_dir(full)
    if not got:
        return 400, {"error": "這不像ComfyUI資料夾：找不到models，或models底下沒有checkpoints、diffusion_models、vae這類子資料夾"}
    root, models = got
    folders, count = {}, 0
    for sub in COMFY_FOLDERS:
        d = os.path.join(models, sub)
        if not os.path.isdir(d):
            continue
        rows = []
        for top, dirs, files in os.walk(d):                 # 不跟符號連結進資料夾，免得繞到別處
            dirs[:] = sorted(x for x in dirs if not x.startswith(".") and os.path.relpath(top, d).count(os.sep) < 3)
            for fn in sorted(files):
                if count >= COMFY_SCAN_MAX or not fn.lower().endswith(COMFY_EXT):
                    continue
                p = os.path.join(top, fn)
                try:
                    size = os.path.getsize(p)
                except OSError:
                    continue
                rows.append({"name": os.path.relpath(p, d).replace(os.sep, "/"), "gib": round(size / 2**30, 2)})
                count += 1
        folders[sub] = rows
    out = {"root": root, "models": models, "folders": folders, "truncated": count >= COMFY_SCAN_MAX}
    if not trusted:
        out["starter"] = {"label": COMFY_STARTER["label"], "gib": round(COMFY_STARTER["size"] / GIB, 1),
                          "have": os.path.isfile(os.path.join(models, COMFY_STARTER["dir"], COMFY_STARTER["file"]))}
        f = comfy_share_file(root)
        out["share"] = {"file": f, "on": bool(f) and COMFY_SHARE_BEGIN in _read_text(f)}
    return 200, out


# ---- 自己裝的ComfyUI：跟內建版一樣能下入門模型、看得到xConsole下載的畫圖模型（改它的設定檔前要管理員同意）
COMFY_SHARE_BEGIN = "# >>> xconsole：讓這個ComfyUI也看得到xConsole下載的畫圖模型（在xConsole關掉就會拿掉這一段）"
COMFY_SHARE_END = "# <<< xconsole"


def _read_text(f):
    try:
        with open(f, encoding="utf-8") as fh:
            return fh.read(1 << 20)
    except (OSError, UnicodeDecodeError):
        return ""


def comfy_own(path):
    """管理員選的那份自己裝的ComfyUI：要在允許的根目錄底下、像ComfyUI，而且不是內建的那份。回 ((根目錄, models), None) 或 (None, 錯誤)。"""
    full = in_browse_roots(str(path or ""), comfy_roots()) if "\x00" not in str(path or "") else None
    got = comfy_models_dir(full) if full and os.path.isdir(full) else None
    if not got:
        return None, (400, {"error": "先在上面指定這個ComfyUI的資料夾"})
    st = comfy_installed()
    if st and os.path.realpath(got[0]) == os.path.realpath(st["data"]):
        return None, (400, {"error": "這是內建的ComfyUI，請在「內建ComfyUI」那一塊操作"})
    return got, None


def comfy_share_file(root):
    """ComfyUI讀額外模型路徑的檔：可攜版與自己用git裝的在main.py旁邊；桌面版在它的設定資料夾（打開過一次才有）。"""
    if os.path.isfile(os.path.join(root, "main.py")):
        return os.path.join(root, "extra_model_paths.yaml")
    homes = dict.fromkeys((HOME, os.path.expanduser("~")))
    cands = [os.environ.get("APPDATA") or ""] + [os.path.join(h, *sub) for h in homes
                                                 for sub in (("AppData", "Roaming"), ("Library", "Application Support"), (".config",))]
    return next((f for f in (os.path.join(d, "ComfyUI", "extra_models_config.yaml") for d in cands if d) if os.path.isfile(f)), None)


def comfy_share_text(text, sd):
    """拿掉舊的xConsole段落；sd不是None就在最後補一段。使用者自己寫的其他設定原封不動。"""
    keep = re.sub(rf"\n*{re.escape(COMFY_SHARE_BEGIN)}.*?{re.escape(COMFY_SHARE_END)}\n?", "\n", text, flags=re.S).rstrip("\n")
    if sd is None:
        return keep + "\n" if keep else ""
    block = f"{COMFY_SHARE_BEGIN}\n{COMFY_SD_YAML.format(sd=json.dumps(sd))}{COMFY_SHARE_END}\n"
    return (keep + "\n\n" if keep else "") + block


def comfy_share(body):
    got, err = comfy_own(body.get("path"))
    if err:
        return err
    f = comfy_share_file(got[0])
    if not f:
        return 409, {"error": "找不到這個ComfyUI的模型路徑設定檔：可攜版、自己用git裝的會放在main.py旁邊；桌面版要先打開過一次ComfyUI"}
    on = body.get("on") is True
    old = _read_text(f)
    new = comfy_share_text(old, sd_root() if on else None)
    if new != old:
        if old and not os.path.exists(f + ".xconsole-bak"):
            shutil.copy2(f, f + ".xconsole-bak")
        tmp = f + ".xconsole-tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            fh.write(new)
        os.replace(tmp, f)
    return 200, {"ok": True, "file": f, "on": on}


# ---------------------------------------------------------------- 內建ComfyUI
# 依這台的作業系統與顯示卡挑一份離線套件（ComfyUI、Python、PyTorch與所有相依套件都在裡面，云碩建置並固定雜湊），
# 從xConsole的正式版附件下載（可接續）或從本機資料夾的檔案安裝，不在這台另外抓任何套件。
# ComfyUI本身沒有登入，只聽本機；主控台在同一台直接連，在別台經代理的 /comfyui/（要代理權杖、走HTTPS）。
COMFY_MANIFEST = "xconsole-comfyui-manifest.json"
ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")          # ComfyUI的記錄帶終端機顏色碼，網頁上顯示成亂碼
COMFY_PART_RX = re.compile(r"xconsole-comfyui-[\w.+-]{1,120}\.tar\.xz\.\d{3}")
COMFY_STATE = os.path.join(STATE_DIR, "comfyui.json")
COMFY_UNIT = "xc-comfyui.service"
COMFY_PORTS = range(8188, 8289)
COMFY_UP_MAX = 512 << 20
COMFY_LABELS = {
    "nvidia": "NVIDIA顯示卡（CUDA 13，驅動580以上、RTX 20系列以後）",
    "nvidia-cu126": "NVIDIA顯示卡（CUDA 12.6，驅動560以上，較舊的卡與驅動）",
    "amd": "AMD顯示卡（ROCm 7.2）",
    "intel": "Intel顯示卡（Arc與Core Ultra內建，XPU）",
    "cpu": "不用顯示卡（只用處理器，慢但每台都能跑）",
    "arm64": "Apple晶片（Metal）",
}
_COMFY = {"job": None}
_COMFY_LOCK = threading.Lock()


def comfy_home(reg=None):
    """跟文字模型（GGUF存放區）同一層的comfyui資料夾：套件解開約5～10 GiB，換存放區時跟著換。"""
    g = gguf_root(reg).rstrip("/")
    return os.path.join(os.path.dirname(g) or HOME, "comfyui")


def comfy_base():
    """這台對應的套件名稱前段（例linux-x64）；不支援回 None。"""
    arch = {"amd64": "x64", "x86_64": "x64", "aarch64": "arm64", "arm64": "arm64"}.get(platform_machine().lower())
    name = {"windows": "windows", "linux": "linux", "darwin": "macos"}[OS]
    if not arch or (name == "macos" and arch != "arm64"):
        return None
    return f"{name}-{arch}"


def comfy_label(target):
    return COMFY_LABELS.get(target.split("-", 2)[-1] if not target.startswith("macos") else "arm64", target)


def comfy_pick(targets):
    """回 (建議的版本, 理由)。targets＝這份套件說明裡有的版本（None＝還不知道，不檢查）；選不出來回 (None, 理由)。"""
    base = comfy_base()
    if not base:
        return None, "這台的作業系統或處理器架構沒有對應的ComfyUI套件（支援Windows與Linux的x64、arm64，以及Apple晶片的Mac）"
    if base == "macos-arm64":
        return base, "Apple晶片的Mac，用內建的顯示晶片加速"
    cpu = f"{base}-cpu"

    def pick(t, why):
        return (t, why) if targets is None or t in targets else (cpu, why + "；這種電腦還沒有加速版，先只用處理器（慢但能跑）")
    if gpu_override() == "cpu":
        return cpu, "這台設定成不用顯示卡"
    nv = lip_gpus() if has_nvidia() else []
    if nv:
        best = max(nv, key=lambda g: (g["vram_gib"] or 0, g["cc"] or 0))
        tegra = _lip_tegra()
        if tegra is not None and tegra <= 36:
            return cpu, f"Jetson Orin（L4T R{tegra}）還沒有加速版，先只用處理器（慢但能跑）"
        drv, cc = best["driver"] or 0, best["cc"] or 0
        if drv >= 580 and (cc >= 7.5 or not cc):
            return pick(f"{base}-nvidia", f"{best['name']}，驅動{drv}")
        if drv >= 560:
            return pick(f"{base}-nvidia-cu126", f"{best['name']}，驅動{drv}" + ("、運算能力" + f"{cc:g}" if cc else "")
                        + "，用給較舊顯示卡的加速版")
        return cpu, f"NVIDIA顯示卡的驅動程式{drv or '（查不到版本）'}太舊，要560以上；先只用處理器（慢但能跑），更新驅動程式後可以重裝成加速版"
    gpus = probe_gpus()
    names = " ".join(str(g.get("name") or "") for g in gpus)
    if OS == "linux" and probe_amd_sysfs():
        return pick(f"{base}-amd", "AMD顯示卡，用顯示卡加速")
    if re.search(r"AMD|Radeon", names, re.I):
        return cpu, "Windows上的AMD顯示卡還沒有加速版，先只用處理器（慢但能跑）"
    if any(g.get("vendor") == "intel" for g in gpus) or re.search(r"Intel|Arc", names, re.I):
        return pick(f"{base}-intel", "Intel顯示卡，用顯示卡加速")
    return cpu, "沒找到能加速的顯示卡，只用處理器（慢但能跑）"


def comfy_pin():
    """線上main的清單沒有這台要的那一段（這版代理比main新）時，用隨附的那一份。
    Windows on ARM 的 PyTorch 來源與版本跟其他平台不同，自成一組正式版附件，寫在 comfyui 段的 windows_arm64。"""
    def mine(pins):
        p = (pins or {}).get("comfyui") or {}
        return p.get("windows_arm64") if comfy_base() == "windows-arm64" else p
    pins, src = engine_pins()
    p = mine(pins)
    if not p and src == "online":
        try:
            with open(PIN_FILE, encoding="utf-8") as fh:
                p = mine(check_pins(json.load(fh)))
        except (OSError, ValueError):
            p = None
    return p if isinstance(p, dict) and p.get("release") else None


def comfy_url(p, name):
    return f"https://github.com/{XC_REPO}/releases/download/{p['release']}/{name}"


def comfy_check_manifest(raw, p):
    """說明檔要跟云碩固定的雜湊一致，才信裡面每個檔的雜湊。回說明或丟ValueError。"""
    if hashlib.sha256(raw).hexdigest() != p["manifest"]["sha256"]:
        raise ValueError("套件說明檔跟這一版xConsole固定的不一致（版本不對或檔案被改過）。請下載跟這一版xConsole同一組的ComfyUI套件")
    m = json.loads(raw)
    for t, d in m["targets"].items():
        if not (re.fullmatch(r"[a-z0-9-]{3,40}", t) and isinstance(d["size"], int) and d["parts"]):
            raise ValueError("套件說明檔格式不對")
        for f in d["parts"]:
            if not (COMFY_PART_RX.fullmatch(f["name"]) and isinstance(f["size"], int) and re.fullmatch(r"[0-9a-f]{64}", f["sha256"])):
                raise ValueError("套件說明檔格式不對")
    return m


def comfy_manifest(p, local=None, timeout=30):
    """先看本機資料夾（指定了就一定要用它），再看上次存的，最後從正式版附件抓。回說明或丟ValueError／OSError。"""
    if local:
        with open(os.path.join(local, COMFY_MANIFEST), "rb") as fh:
            return comfy_check_manifest(fh.read(1 << 20), p)
    cache = os.path.join(comfy_home(), COMFY_MANIFEST)
    for d in [os.path.dirname(cache)] + comfy_local_dirs():
        try:
            with open(os.path.join(d, COMFY_MANIFEST), "rb") as fh:
                return comfy_check_manifest(fh.read(1 << 20), p)
        except (OSError, ValueError):
            pass
    raw, mb = None, mirror_base()
    if mb:
        try:
            with _mirror_get(f"{mb}/comfyui/{p['release']}/{COMFY_MANIFEST}", None, timeout) as r:
                raw = r.read(1 << 20)
            comfy_check_manifest(raw, p)
        except (PeerWait, OSError, ValueError):
            raw = None
    if raw is None:
        req = urllib.request.Request(comfy_url(p, COMFY_MANIFEST), headers={"User-Agent": "xconsole-agent"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read(1 << 20)
        except urllib.error.HTTPError as ex:
            raise ValueError(f"下載站回{ex.code}，找不到這一版的套件說明檔") from None
    m = comfy_check_manifest(raw, p)
    os.makedirs(os.path.dirname(cache), mode=0o700, exist_ok=True)
    with open(cache, "wb") as fh:
        fh.write(raw)
    return m


def comfy_local_dirs(extra=None):
    """可能放著離線套件的資料夾：使用者指定的、下載、桌面、家目錄。"""
    cands = [extra] if extra else []
    cands += [os.path.join(HOME, d) for d in ("Downloads", "下載", "Desktop", "桌面")] + [HOME]
    out = []
    for d in cands:
        if d and os.path.isfile(os.path.join(d, COMFY_MANIFEST)) and d not in out:
            out.append(d)
    return out


def comfy_python(app):
    return os.path.join(app, "python", "python.exe") if OS == "windows" else os.path.join(app, "python", "bin", "python3")


def comfy_installed():
    st = load_json(COMFY_STATE, {}) or {}
    return st if st.get("app") and os.path.isfile(comfy_python(st["app"])) else None


def comfy_free_port(skip=()):
    used = {int(s["port"]) for s in registry()["slots"] if str(s.get("port") or "").isdigit()} | set(skip)
    for port in COMFY_PORTS:
        if port in used:
            continue
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise OSError("8188～8288都被佔用了，找不到給ComfyUI用的埠")


def comfy_job_public(job):
    return {k: v for k, v in job.items() if not k.startswith("_")} if job else None


def comfy_status():
    reg = registry()
    p = comfy_pin()
    st = comfy_installed()
    job = _COMFY["job"]
    out = {"supported": bool(comfy_base()), "pin": p["release"] if p else None, "home": comfy_home(reg),
           "installed": None, "service": None, "enabled": False, "job": comfy_job_public(job), "local": [],
           "choices": [], "pick": None, "pick_why": "", "free_gib": None}
    os.makedirs(out["home"], mode=0o700, exist_ok=True)
    out["free_gib"] = disk_free(out["home"])[0]
    if st:
        out["installed"] = {k: st.get(k) for k in ("target", "comfyui", "torch", "device", "device_name", "port", "at", "data")}
        out["installed"]["models"] = os.path.join(st["data"], "models")
        out["service"] = unit_state(COMFY_UNIT)
        out["enabled"] = unit_enabled(COMFY_UNIT)
        out["starter"] = {"label": COMFY_STARTER["label"], "gib": round(COMFY_STARTER["size"] / GIB, 1),
                          "have": os.path.isfile(comfy_starter_path(st))}
    if p:
        try:
            m = comfy_manifest(p, timeout=10)
            out["comfyui"], out["torch"] = m["comfyui"], m["torch"]
            out["pick"], out["pick_why"] = comfy_pick(list(m["targets"]))
            base = comfy_base() or "-"
            out["choices"] = [{"target": t, "label": comfy_label(t), "gib": round(d["size"] / GIB, 2),
                               "unpacked_gib": round(d["unpacked"] / GIB, 1)}
                              for t, d in m["targets"].items() if t.startswith(base + "-") or t == base]
        except (OSError, ValueError) as ex:
            out["manifest_error"] = str(ex)[:200]
    if not out["pick"]:
        out["pick"], out["pick_why"] = comfy_pick(None)
    out["pick_label"] = comfy_label(out["pick"]) if out["pick"] else ""
    for d in comfy_local_dirs() if p else []:            # 只列跟這一版固定的套件同一組的資料夾
        try:
            with open(os.path.join(d, COMFY_MANIFEST), "rb") as fh:
                comfy_check_manifest(fh.read(1 << 20), p)
            out["local"].append(d)
        except (OSError, ValueError):
            pass
    return 200, out


def _comfy_cat(paths, job):
    """把分割的檔依序接成一條資料流（不另外合併成一個大檔，省一份磁碟空間）。"""
    class Cat(io.RawIOBase):
        def __init__(self):
            self.i, self.fh = 0, None

        def readable(self):
            return True

        def readinto(self, b):
            while True:
                if job["_cancel"]:
                    raise _LipCancel()
                if self.fh is None:
                    if self.i >= len(paths):
                        return 0
                    self.fh = open(paths[self.i], "rb")
                n = self.fh.readinto(b)
                if n:
                    job["done_bytes"] += n
                    return n
                self.fh.close()
                self.fh, self.i = None, self.i + 1

        def close(self):
            if self.fh:
                self.fh.close()
            super().close()
    return io.BufferedReader(Cat(), 1 << 20)


def _comfy_untar(job, paths, dest):
    """解開：只收一般檔、資料夾與指向套件內已解開檔案的硬連結（複製一份，Windows也能用），路徑要留在dest裡
    （擋絕對路徑、..、符號連結）。套件建置時已把符號連結換成檔案，同一個檔的多個名字存成硬連結以縮小套件。"""
    import lzma
    import tarfile
    base = os.path.realpath(dest)
    os.makedirs(base, mode=0o700, exist_ok=True)
    with _comfy_cat(paths, job) as raw, lzma.open(raw) as xz, tarfile.open(fileobj=xz, mode="r|") as tf:
        for mem in tf:
            target = os.path.realpath(os.path.join(base, mem.name))
            if not target.startswith(base + os.sep) or not (mem.isfile() or mem.isdir() or mem.islnk()):
                continue
            if mem.isdir():
                os.makedirs(target, mode=0o700, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
            if mem.islnk():
                src = os.path.realpath(os.path.join(base, mem.linkname))
                if src.startswith(base + os.sep) and os.path.isfile(src):
                    shutil.copyfile(src, target)
                    os.chmod(target, os.stat(src).st_mode & 0o700)
                continue
            with tf.extractfile(mem) as src, open(target, "wb") as fh:
                shutil.copyfileobj(src, fh, 1 << 20)
            os.chmod(target, 0o700 if mem.mode & 0o100 else 0o600)


COMFY_PROBE = ("import json,torch\n"
               "d={'torch':torch.__version__,'device':'cpu','name':''}\n"
               "if torch.cuda.is_available():d.update(device='cuda',name=torch.cuda.get_device_name(0))\n"
               "elif hasattr(torch,'xpu') and torch.xpu.is_available():d.update(device='xpu',name=torch.xpu.get_device_name(0))\n"
               "elif torch.backends.mps.is_available():d.update(device='mps',name='Apple GPU')\n"
               "print(json.dumps(d))")


def comfy_probe(app):
    """裝好的PyTorch拿不拿得到顯示卡。回{"torch","device","name"}；import失敗丟RuntimeError。"""
    rc, out, err = sh([comfy_python(app), "-I", "-c", COMFY_PROBE], timeout=600)
    try:
        return json.loads((out or "").strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise RuntimeError("ComfyUI的Python環境起不來：" + ((err or out or "").strip()[-240:] or f"結束碼{rc}")) from None


COMFY_SD_YAML = """xconsole_models:
  base_path: {sd}
  diffusion_models: .
  text_encoders: .
  vae: .
  loras: lora
"""
COMFY_YAML = """xconsole:
  base_path: {app}
  custom_nodes: custom_nodes/
""" + COMFY_SD_YAML


def comfy_write_data(app, data):
    """使用者的模型、輸入、產出放在data（換版不動）；套件自帶的自訂節點從套件資料夾載入；
    在xConsole「下載畫圖模型」下載的模型也列進ComfyUI的模型選單，同一份檔兩邊都能用。"""
    for d in ("models", "input", "output", "user", "temp", "custom_nodes"):
        os.makedirs(os.path.join(data, d), mode=0o700, exist_ok=True)
    for d in ("checkpoints", "diffusion_models", "text_encoders", "vae", "loras", "unet", "clip"):
        os.makedirs(os.path.join(data, "models", d), mode=0o700, exist_ok=True)
    with open(os.path.join(data, "extra_model_paths.yaml"), "w", encoding="utf-8") as fh:
        fh.write(COMFY_YAML.format(app=json.dumps(app), sd=json.dumps(sd_root())))


def comfy_launch(cfg_path):
    st = load_json(cfg_path, None)
    if not st or not st.get("app"):
        raise ValueError("ComfyUI還沒裝好")
    app, data = st["app"], st["data"]
    comfy_write_data(app, data)                          # 模型存放區換過時，ComfyUI找模型的位置跟著換
    argv = [comfy_python(app), "-s", os.path.join(app, "ComfyUI", "main.py"), "--listen", "127.0.0.1", "--port", str(int(st["port"])),
            "--base-directory", data, "--extra-model-paths-config", os.path.join(data, "extra_model_paths.yaml"),
            "--disable-auto-launch", "--offline", "--preview-method", "auto"]
    if st.get("device") == "cpu":
        argv.append("--cpu")
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    env.update(PYTHONNOUSERSITE="1", PYTHONUTF8="1", HF_HUB_DISABLE_TELEMETRY="1", DO_NOT_TRACK="1")
    return argv, env, os.path.join(app, "ComfyUI")


def launch_comfyui(cfg_path):
    """systemd服務的進入點：exec成ComfyUI本人。"""
    argv, env, cwd = comfy_launch(cfg_path)
    os.chdir(cwd)
    os.execve(argv[0], argv, env)


def ensure_comfy_unit():
    log = engine_file("comfyui", ".log")
    if not SYSTEMD:
        SUP.define(COMFY_UNIT, COMFY_STATE, log, kind="comfyui")
        return
    write_user_unit(COMFY_UNIT, f"[Unit]\nDescription=xConsole：ComfyUI\nAfter=network.target\n\n"
                                f"[Service]\nType=simple\nEnvironment=\"HOME={HOME}\"\n"
                                f"ExecStart={sys.executable} {os.path.abspath(__file__)} --launch-comfyui {COMFY_STATE}\n"
                                f"Restart=on-failure\nRestartSec=10\nTimeoutStopSec=60\n"
                                f"StandardOutput=append:{log}\nStandardError=inherit\n\n[Install]\nWantedBy=default.target\n")


def _comfy_install(job, home, m, target, local, p):
    t = m["targets"][target]
    try:
        paths = []
        for f in t["parts"]:
            src = os.path.join(local, f["name"]) if local else None
            if src and os.path.isfile(src):
                job.update(phase="verify", file=f["name"])
                if os.path.getsize(src) != f["size"] or not _lip_hash_ok(src, f["sha256"]):
                    raise RuntimeError(f"{f['name']}的大小或雜湊對不上（檔案不完整或被改過），請重新下載這個檔")
                job["done_bytes"] += f["size"]
                paths.append(src)
                continue
            dest = os.path.join(home, "dl", f["name"])
            job.update(phase="download", file=f["name"])
            if not (os.path.isfile(dest) and os.path.getsize(dest) == f["size"]):
                comfy_fetch_part(job, p, f, dest)
            else:
                job["done_bytes"] += f["size"]
            paths.append(dest)
            job["files_done"] += 1
        job.update(phase="extract", file=None, done_bytes=0, total_bytes=t["size"], speed=None, eta=None, _speed=[])
        key = t["sha256"][:12]
        app = os.path.join(home, "app", key)
        tmp = os.path.join(home, "app", ".new-" + key)
        shutil.rmtree(tmp, ignore_errors=True)
        _comfy_untar(job, paths, tmp)
        shutil.rmtree(app, ignore_errors=True)
        move_dir(os.path.join(tmp, "comfyui"), app)
        shutil.rmtree(tmp, ignore_errors=True)
        job["phase"] = "check"
        got = comfy_probe(app)
        if got["device"] == "cpu" and not target.endswith("-cpu"):
            job["warnings"].append(f"PyTorch用不到顯示卡（{got['torch']}），先用處理器跑。請確認顯示卡驅動，或改裝符合這台的版本")
        data = os.path.join(home, "data")
        comfy_write_data(app, data)
        old = comfy_installed()
        if old:
            sysctl(COMFY_UNIT, "stop")
        port = (old or {}).get("port") or comfy_free_port()
        save_json(COMFY_STATE, {"app": app, "data": data, "target": target, "port": port, "comfyui": m["comfyui"],
                                "torch": got["torch"], "device": got["device"], "device_name": got.get("name") or "",
                                "release": p["release"], "at": int(time.time())})
        ensure_comfy_unit()
        sysctl(COMFY_UNIT, "enable")
        sysctl(COMFY_UNIT, "restart")
        job["phase"] = "ready"
        comfy_wait_ready(job, port)
        for d in os.listdir(os.path.join(home, "app")):
            if d != key:
                shutil.rmtree(os.path.join(home, "app", d), ignore_errors=True)
        shutil.rmtree(os.path.join(home, "dl"), ignore_errors=True)
        job.update(state="done", phase="done", file=None, ended=int(time.time()))
    except _LipCancel:
        job.update(state="cancelled", error=None, ended=int(time.time()))
    except Exception as ex:  # noqa: BLE001
        msg = explain_oserror(ex) if isinstance(ex, OSError) else str(ex)
        job.update(state="failed", error=msg[:400], ended=int(time.time()))


COMFY_MIRROR_WAIT = 15      # 主控台的內部鏡像還在下載時，隔幾秒再問一次


def comfy_fetch_part(job, p, f, dest):
    """群組開了內部鏡像就跟主控台拿（全班只有主控台連外下載一次）；主控台還在下載就等，主控台沒有這一版或連不上才自己去GitHub拿。
    雜湊照樣核對，來源換成主控台也一樣。"""
    while True:
        mb = mirror_base()
        if not mb:
            break
        try:
            return _lip_fetch(job, f"{mb}/comfyui/{p['release']}/{f['name']}", dest, f["size"], f["sha256"], True)
        except PeerWait as ex:
            job.update(phase="mirror", note=str(ex)[:200])
            for _ in range(COMFY_MIRROR_WAIT):
                if job["_cancel"]:
                    raise _LipCancel() from None
                time.sleep(1)
            job.update(phase="download", note=None)
        except (urllib.error.HTTPError, OSError):
            break
    job["note"] = None
    _lip_fetch(job, comfy_url(p, f["name"]), dest, f["size"], f["sha256"], False)


def comfy_wait_ready(job, port, limit=240):
    """裝好後等ComfyUI真的接得了連線才算完成，主控台接著就要連它。服務掛了當失敗；只是慢就留一句提醒。"""
    end = time.time() + limit
    while time.time() < end:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/system_stats", timeout=5):
                return
        except OSError:
            pass
        if unit_state(COMFY_UNIT) == "failed":
            raise ValueError("ComfyUI起不來，請按「看記錄」看原因")
        time.sleep(2)
    job["warnings"].append("ComfyUI還在啟動，第一次開啟要多等一下")


def comfy_install(body):
    """一鍵安裝或換版：body {"target": 版本或"auto", "local": 放離線套件的資料夾（選填）}。可以取消，重按會接著下載。"""
    p = comfy_pin()
    if not p:
        return 409, {"error": "這一版xConsole沒有附ComfyUI套件的固定版本，請先更新xConsole"}
    asked, local = str(body.get("local") or "").strip(), None
    if asked:
        local = in_browse_roots(asked) if "\x00" not in asked else None
        if not local or not os.path.isfile(os.path.join(local, COMFY_MANIFEST)):
            return 400, {"error": f"這個資料夾裡沒有{COMFY_MANIFEST}；離線安裝要把說明檔和所有分割檔放在同一個資料夾"}
    try:
        m = comfy_manifest(p, local)
    except (OSError, ValueError) as ex:
        return 502, {"error": "拿不到ComfyUI套件的說明檔：" + (str(ex)[:200] if isinstance(ex, ValueError) else explain_oserror(ex))
                     + "。沒有網路的機器請把整組離線檔放進同一個資料夾再選它"}
    want = str(body.get("target") or "auto")
    target = comfy_pick(list(m["targets"]))[0] if want == "auto" else want
    base = comfy_base()
    if not target or target not in m["targets"] or not (target.startswith(f"{base}-") or target == base):
        return 400, {"error": "這台不能裝這個版本"}
    t = m["targets"][target]
    home = comfy_home()
    os.makedirs(home, mode=0o700, exist_ok=True)
    have = 0
    for f in t["parts"]:
        for d in ([local] if local else []) + [os.path.join(home, "dl")]:
            fp = os.path.join(d, f["name"])
            if os.path.isfile(fp):
                have += os.path.getsize(fp) if d != local else f["size"]
                break
            if os.path.isfile(fp + ".part"):
                have += os.path.getsize(fp + ".part")
                break
    need = (t["size"] - have if not local else 0) + t["unpacked"] + 2 * GIB
    free = disk_free(home)[0] * GIB
    if need > free:
        return 409, {"error": f"磁碟空間不夠：ComfyUI要下載與解開約{need / GIB:.1f} GiB，這裡只剩{free / GIB:.1f} GiB（{home}）。"
                              "請清出空間，或到「這台的設定」把模型存放區改到空間大的磁碟，ComfyUI的資料夾會跟著搬過去",
                     "need_gib": round(need / GIB, 1), "free_gib": round(free / GIB, 1)}
    with _COMFY_LOCK:
        if _COMFY["job"] and _COMFY["job"]["state"] == "running":
            return 409, {"error": "已經在安裝了"}
        job = {"id": secrets.token_hex(4), "state": "running", "phase": "start", "target": target, "local": local,
               "started": int(time.time()), "total_bytes": t["size"], "done_bytes": 0, "speed": None, "eta": None,
               "files": len(t["parts"]), "files_done": 0, "file": None, "warnings": [], "error": None,
               "_cancel": False, "_speed": []}
        _COMFY["job"] = job
    threading.Thread(target=_comfy_install, args=(job, home, m, target, local, p), daemon=True).start()
    return 200, {"ok": True, "id": job["id"], "target": target}


# 教學入門模型：ComfyUI預設工作流與內建「文生圖」範本用的就是這顆，學生打開編輯器就能直接跑（美國來源，CreativeML OpenRAIL-M）
COMFY_STARTER = {"repo": "Comfy-Org/stable-diffusion-1.5", "file": "v1-5-pruned-emaonly-fp16.safetensors", "dir": "checkpoints",
                 "size": 2132696762, "sha256": "e9476a13728cd75d8279f6ec8bad753a66a1957ca375a1464dc63b37db6e3916",
                 "label": "Stable Diffusion 1.5"}


def comfy_starter_path(st):
    return os.path.join(st["data"], "models", COMFY_STARTER["dir"], COMFY_STARTER["file"])


def _comfy_starter(job, dest):
    s = COMFY_STARTER
    try:
        while True:
            try:
                _lip_fetch(job, f"{hf_base()}/{s['repo']}/resolve/main/{s['file']}", dest, s["size"], s["sha256"], True)
                break
            except PeerWait as ex:                       # 主控台的內部鏡像還在下載：等一下再拿
                job.update(phase="mirror", note=str(ex)[:200])
                for _ in range(COMFY_MIRROR_WAIT):
                    if job["_cancel"]:
                        raise _LipCancel() from None
                    time.sleep(1)
                job.update(phase="download", note=None)
        job.update(state="done", phase="done", file=None, ended=int(time.time()))
    except _LipCancel:
        job.update(state="cancelled", error=None, ended=int(time.time()))
    except Exception as ex:  # noqa: BLE001
        job.update(state="failed", error=(explain_oserror(ex) if isinstance(ex, OSError) else str(ex))[:400], ended=int(time.time()))


def comfy_starter(path=None):
    """下載教學入門模型到ComfyUI的checkpoints；已經有就不再下載。跟安裝共用同一個工作（同時只做一件）。
    path：自己裝的ComfyUI資料夾；沒給就是內建的那份。"""
    if path is None:
        st = comfy_installed()
        if not st:
            return 409, {"error": "先裝好ComfyUI"}
        dest = comfy_starter_path(st)
    else:
        got, err = comfy_own(path)
        if err:
            return err
        dest = os.path.join(got[1], COMFY_STARTER["dir"], COMFY_STARTER["file"])
    if os.path.isfile(dest):
        return 200, {"ok": True, "have": True}
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    if disk_free(os.path.dirname(dest))[0] * GIB < COMFY_STARTER["size"] + GIB:
        return 507, {"error": f"磁碟空間不夠：入門模型要約{COMFY_STARTER['size'] / GIB:.1f} GiB"}
    with _COMFY_LOCK:
        if _COMFY["job"] and _COMFY["job"]["state"] == "running":
            return 409, {"error": "正在安裝或下載中，等它做完"}
        job = {"id": secrets.token_hex(4), "kind": "starter", "state": "running", "phase": "download", "target": None,
               "local": None, "started": int(time.time()), "total_bytes": COMFY_STARTER["size"], "done_bytes": 0,
               "speed": None, "eta": None, "files": 1, "files_done": 0, "file": COMFY_STARTER["file"], "warnings": [],
               "error": None, "_cancel": False, "_speed": []}
        _COMFY["job"] = job
    threading.Thread(target=_comfy_starter, args=(job, dest), daemon=True).start()
    return 200, {"ok": True, "id": job["id"]}


def comfy_cancel():
    with _COMFY_LOCK:
        job = _COMFY["job"]
        if not job or job["state"] != "running":
            return 409, {"error": "沒有在安裝"}
        job["_cancel"] = True
    return 200, {"ok": True}


def comfy_ctl(body):
    """start／stop／restart／enable（開機自動啟動）／disable／uninstall（模型與產出留著，purge才一起刪）。"""
    act = str(body.get("action") or "")
    st = comfy_installed()
    if not st:
        return 409, {"error": "這台還沒裝ComfyUI"}
    if act not in ("start", "stop", "restart", "enable", "disable", "uninstall"):
        return 400, {"error": "不認得的動作"}
    if act == "uninstall":
        if _COMFY["job"] and _COMFY["job"]["state"] == "running":
            return 409, {"error": "正在安裝，等它完成或取消"}
        sysctl(COMFY_UNIT, "stop")
        sysctl(COMFY_UNIT, "disable")
        shutil.rmtree(os.path.dirname(st["app"]), ignore_errors=True)
        if body.get("purge") is True:
            shutil.rmtree(st["data"], ignore_errors=True)
        try:
            os.remove(COMFY_STATE)
        except OSError:
            pass
        return 200, {"ok": True}
    ensure_comfy_unit()
    rc, _, err = sysctl(COMFY_UNIT, act)
    if rc:
        return 500, {"error": (err or "").strip()[:300] or f"{act}失敗"}
    return 200, {"ok": True, "service": unit_state(COMFY_UNIT)}


def comfy_log():
    path = engine_file("comfyui", ".log")
    return 200, {"lines": [mask_keys(ANSI.sub("", ln)) for ln in tail_lines(path, 80)] if os.path.isfile(path) else []}


def browse_dirs(path, denied, allowed=None, extra_roots=()):
    """資料夾瀏覽器：只列子資料夾的名稱（不列檔案），每一個用 denied(路徑) 標出能不能選。沒給路徑＝從家目錄開始。
    allowed：能瀏覽的根目錄（預設 browse_roots）；extra_roots：另外列成快捷鍵的根目錄。"""
    path = str(path or "").strip() or HOME
    if "\x00" in path or len(path) > 1000:
        return 400, {"error": "路徑不對"}
    full = in_browse_roots(path, allowed)
    if full is None:
        return 400, {"error": "只能瀏覽家目錄、資料磁碟或外接碟"}
    if not os.path.isdir(full):
        return 404, {"error": "沒有這個資料夾"}
    dirs = []
    try:
        names = sorted(os.listdir(full), key=str.lower)
    except OSError as ex:
        return 400, {"error": f"打不開這個資料夾：{ex.strerror}"}
    for n in names[:1000]:
        p = os.path.join(full, n)
        if n.startswith(".") or not os.path.isdir(p) or os.path.islink(p):
            continue
        why = denied(p)
        dirs.append({"name": n, "path": p, "ok": why is None, "why": why})
    roots = [{"name": "家目錄", "path": os.path.realpath(HOME)}]
    if OS == "windows":
        roots += [{"name": f"{d}:\\", "path": f"{d}:\\"} for d in "CDEFGHIJ" if os.path.isdir(f"{d}:\\")]
    elif OS == "darwin":
        roots.append({"name": "外接磁碟", "path": "/Volumes"})
    else:
        roots += [{"name": d, "path": d} for d in ("/mnt", "/media", "/data", "/srv") if os.path.isdir(d)]
    have = {r["path"] for r in roots}
    roots += [{"name": d, "path": d} for d in extra_roots
              if OS == "linux" and d not in have and os.path.realpath(d) != os.path.realpath(HOME)]
    parent = os.path.dirname(full)
    parent = parent if parent != full and in_browse_roots(parent, allowed) else None
    return 200, {"path": full, "parent": parent, "dirs": dirs, "roots": roots,
                 "ok": denied(full) is None, "why": denied(full)}


def agent_link(path, name=None):
    if not agent_enabled():
        return _agent_off()
    full = os.path.realpath(os.path.expanduser(str(path or "")))
    why = agent_link_denied(full)
    if why:
        return 400, {"error": why}
    with REG_LOCK:
        reg = registry()
        links = reg["machine"].setdefault("agent_links", {})
        if full in links.values():
            return 200, {"ok": True, "name": next(k for k, v in links.items() if v == full)}
        base = str(name or os.path.basename(full) or "資料夾").strip()[:60]
        base = re.sub(r"[^\w .-]", "_", base).strip(" .") or "資料夾"
        nm, i = base, 2
        taken = set(links) | (set(os.listdir(AGENT_ROOT)) if os.path.isdir(AGENT_ROOT) else set())
        while nm in taken:
            nm, i = f"{base} {i}", i + 1
        if not AGENT_FOLDER_RX.fullmatch(nm):
            return 400, {"error": "資料夾名稱只能用中英文、數字、空白、點、底線與連字號"}
        links[nm] = full
        save_json(REGISTRY, reg)
    return 200, {"ok": True, "name": nm, "path": full}


def agent_unlink(name):
    """取消連結：只是不再給 Agent 用，資料夾與裡面的檔案原封不動。"""
    if not agent_enabled():
        return _agent_off()
    with REG_LOCK:
        reg = registry()
        links = reg["machine"].get("agent_links") or {}
        if name not in links:
            return 404, {"error": "沒有這個連結的資料夾"}
        links.pop(name)
        save_json(REGISTRY, reg)
    return 200, {"ok": True}


def agent_folder(name):
    """工作資料夾的真實路徑：~/xconsole-agent/ 底下的一層，或管理者連結進來的資料夾；已經存在、不是符號連結指出去的。"""
    name = str(name or "")
    if not AGENT_FOLDER_RX.fullmatch(name) or name in (".", ".."):
        raise ValueError("資料夾名稱只能用中英文、數字、空白、點、底線與連字號，1～64 字")
    links = agent_links()
    if name in links:
        why = agent_link_denied(links[name])
        if why:
            raise ValueError(f"連結的資料夾不能用了：{why}")
        return os.path.realpath(links[name])
    os.makedirs(AGENT_ROOT, mode=0o700, exist_ok=True)
    full = inside(AGENT_ROOT, name)
    if os.path.dirname(full) != os.path.realpath(AGENT_ROOT):
        raise ValueError("資料夾只能在工作根目錄的第一層")
    if not os.path.isdir(full):
        raise FileNotFoundError(f"沒有這個工作資料夾：{name}")
    return full


def agent_path(folder, rel):
    """資料夾裡的一個路徑：不准絕對路徑、不准 ..、realpath 之後要還在資料夾裡（符號連結指出去會被擋）。"""
    base = agent_folder(folder)
    rel = str(rel or "").replace("\\", "/").strip()
    if not rel or rel.startswith("/") or re.match(r"^[A-Za-z]:", rel) or ".." in rel.split("/") or "\x00" in rel:
        raise ValueError("路徑要是資料夾裡的相對路徑，不能有 .. 或以 / 開頭")
    if len(rel) > 400:
        raise ValueError("路徑太長")
    return base, inside(base, rel)


def agent_dir(folder, rel):
    """列檔與搜尋的起點。空白與「.」是資料夾本身：模型常用「.」表示目前位置，agent_path只收資料夾裡面的項目。"""
    parts = str(rel or "").strip().replace("\\", "/").split("/")
    if all(p in ("", ".") for p in parts) and (parts[0] or len(parts) == 1):
        base = agent_folder(folder)
        return base, base
    return agent_path(folder, rel)


def agent_folders():
    if not agent_enabled():
        return _agent_off()
    os.makedirs(AGENT_ROOT, mode=0o700, exist_ok=True)
    out = []
    for name in sorted(os.listdir(AGENT_ROOT)):
        full = os.path.join(AGENT_ROOT, name)
        if name.startswith(".") or os.path.islink(full) or not os.path.isdir(full) or not AGENT_FOLDER_RX.fullmatch(name):
            continue
        n, newest = 0, os.path.getmtime(full)
        for dp, dns, fns in os.walk(full):
            dns[:] = [d for d in dns if not d.startswith(".") and d not in ("node_modules", "__pycache__")]
            n += len(fns)
            if n > AGENT_LIST_MAX:
                break
        out.append({"name": name, "files": n, "updated": int(newest)})
    for name, full in sorted(agent_links().items()):
        why = agent_link_denied(full)
        out.append({"name": name, "linked": True, "path": full, "files": None,
                    "updated": int(os.path.getmtime(full)) if os.path.isdir(full) else None, "broken": why})
    return 200, {"enabled": True, "root": AGENT_ROOT, "os": OS, "folders": out}


def agent_folder_create(name):
    if not agent_enabled():
        return _agent_off()
    name = str(name or "").strip()
    if not AGENT_FOLDER_RX.fullmatch(name):
        return 400, {"error": "資料夾名稱只能用中英文、數字、空白、點、底線與連字號，1～64 字，不能以點開頭"}
    os.makedirs(AGENT_ROOT, mode=0o700, exist_ok=True)
    try:
        full = inside(AGENT_ROOT, name)
    except ValueError as ex:
        return 400, {"error": str(ex)}
    if os.path.lexists(full):
        return 409, {"error": f"已經有 {name} 這個資料夾"}
    os.makedirs(full, mode=0o700)
    return 200, {"ok": True, "name": name}


def agent_list(folder, rel=""):
    if not agent_enabled():
        return _agent_off()
    try:
        base, top = agent_dir(folder, rel)
    except FileNotFoundError as ex:
        return 404, {"error": str(ex)}
    except ValueError as ex:
        return 400, {"error": str(ex)}
    if not os.path.isdir(top):
        return 404, {"error": "沒有這個資料夾"}
    rows, more = [], False
    for dp, dns, fns in os.walk(top):
        # 不跟著符號連結走進去；隱藏資料夾與套件目錄只列名字不展開（.git、node_modules 一展開就幾萬筆）
        keep = []
        for d in sorted(dns):
            full = os.path.join(dp, d)
            rows.append({"path": os.path.relpath(full, base).replace(os.sep, "/"), "dir": True, "size": None,
                         "mtime": int(os.lstat(full).st_mtime), "link": os.path.islink(full)})
            if not os.path.islink(full) and not d.startswith(".") and d not in ("node_modules", "__pycache__", ".venv", "venv"):
                keep.append(d)
        dns[:] = keep
        for f in sorted(fns):
            full = os.path.join(dp, f)
            st = os.lstat(full)
            rows.append({"path": os.path.relpath(full, base).replace(os.sep, "/"), "dir": False, "size": st.st_size,
                         "mtime": int(st.st_mtime), "link": os.path.islink(full)})
        if len(rows) > AGENT_LIST_MAX:
            more = True
            break
    rows.sort(key=lambda r: r["path"])
    return 200, {"folder": folder, "files": rows[:AGENT_LIST_MAX], "truncated": more}


def _agent_decode(data):
    """文字檔的編碼：UTF-8（含BOM）不行就試台灣常見的Big5（cp950），都不是才用替代字元。"""
    for enc in ("utf-8-sig", "cp950"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _agent_lines(fh, start, count):
    """從第start行起取count行（取到的總量不超過AGENT_READ_MAX），之後接著數完總行數。
    回 (取到的位元組, 取到幾行, 總行數或None, 是否因為大小上限少取)。"""
    got, used, total, cut, scanned = [], 0, 0, False, 0
    for total, line in enumerate(fh, 1):
        scanned += len(line)
        if start <= total < start + count and not cut:
            if used + len(line) > AGENT_READ_MAX:
                cut = True
                if not got:                      # 單一行就超過上限（壓縮過的js）：至少給前段
                    got.append(line[:AGENT_READ_MAX])
            else:
                got.append(line)
                used += len(line)
        elif scanned > AGENT_SCAN_MAX and total >= start + count:
            return b"".join(got), len(got), None, cut
    return b"".join(got), len(got), total, cut


def agent_read(folder, rel, start=None, lines=None, raw=False, offset=None, length=None):
    """讀工作資料夾裡的檔案。
    raw：原檔以base64回，PDF、Office檔由主控台的獨立行程抽字（不可信的文件不在代理行程裡解析）。
    raw加offset／length：只回那一段，大檔下載到手機時分段拿，不必一次放進記憶體。
    start／lines：從第start行起讀lines行，另回總行數與後面還有沒有；兩個都沒給就照舊回前1 MB。"""
    if not agent_enabled():
        return _agent_off()
    try:
        _, full = agent_path(folder, rel)
    except FileNotFoundError as ex:
        return 404, {"error": str(ex)}
    except ValueError as ex:
        return 400, {"error": str(ex)}
    if not os.path.isfile(full):
        return 404, {"error": f"沒有這個檔案：{rel}"}
    size = os.path.getsize(full)
    if raw and offset is not None:
        try:
            at, n = int(offset), int(length or AGENT_PART_MAX)
        except (TypeError, ValueError):
            return 400, {"error": "offset與length要是整數"}
        if at < 0 or not 0 < n <= AGENT_PART_MAX:
            return 400, {"error": "offset或length超出範圍"}
        with open(full, "rb") as fh:
            fh.seek(at)
            return 200, {"path": rel, "size": size, "offset": at, "b64": base64.b64encode(fh.read(n)).decode()}
    if raw:
        if size > AGENT_DOC_MAX:
            return 413, {"error": f"{rel}有{size / 1048576:.1f} MB，文件最大15 MB"}
        with open(full, "rb") as fh:
            return 200, {"path": rel, "size": size, "b64": base64.b64encode(fh.read(AGENT_DOC_MAX)).decode()}
    try:
        first = max(1, int(start or 1))
        count = max(1, min(AGENT_LINES_MAX, int(lines or 2000)))
    except (TypeError, ValueError):
        return 400, {"error": "start與lines要是整數"}
    with open(full, "rb") as fh:
        head = fh.read(8192)
        if b"\x00" in head:
            return 200, {"path": rel, "size": size, "binary": True, "content": None, "truncated": size > AGENT_READ_MAX}
        if start is None and lines is None:
            data = head + fh.read(AGENT_READ_MAX - len(head))
            return 200, {"path": rel, "size": size, "binary": False, "content": data.decode("utf-8", "replace"),
                         "truncated": size > AGENT_READ_MAX}
        fh.seek(0)
        data, n, total, cut = _agent_lines(fh, first, count)
    return 200, {"path": rel, "size": size, "binary": False, "content": _agent_decode(data), "start": first, "lines": n,
                 "total_lines": total, "more": total is None or first + n - 1 < total, "truncated": cut}


def _agent_put(base, full, rel, data):
    """寫進工作資料夾：上層自動建、不跟著符號連結寫出去。回 (狀態碼, 回應) 或None＝成功。"""
    if os.path.isdir(full):
        return 400, {"error": f"{rel} 是資料夾"}
    parent = os.path.dirname(full)
    os.makedirs(parent, exist_ok=True)
    # 建完上層再驗一次：上層若是剛被換成符號連結，realpath 會跑出資料夾外
    if not os.path.realpath(parent).startswith(base + os.sep) and os.path.realpath(parent) != base:
        return 400, {"error": "路徑不在工作資料夾內"}
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(full, flags, 0o600)   # 只有代理帳號讀得到，Agent 寫的程式可能含機密
    except OSError as ex:
        return 400, {"error": f"寫不進 {rel}：{ex.strerror}"}
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    return None


def agent_write(folder, rel, content):
    if not agent_enabled():
        return _agent_off()
    if not isinstance(content, str):
        return 400, {"error": "內容要是文字"}
    data = content.encode("utf-8")
    if len(data) > AGENT_WRITE_MAX:
        return 400, {"error": f"一次最多寫 2 MB（這次 {len(data) / 1048576:.1f} MB）"}
    try:
        base, full = agent_path(folder, rel)
    except FileNotFoundError as ex:
        return 404, {"error": str(ex)}
    except ValueError as ex:
        return 400, {"error": str(ex)}
    created = not os.path.exists(full)
    bad = _agent_put(base, full, rel, data)
    if bad:
        return bad
    return 200, {"ok": True, "path": rel, "size": len(data), "created": created}


def agent_edit(folder, rel, old, new, replace_all=False):
    """把檔案裡的一段原文換成新內容：原文要一字不差而且只出現一次，replace_all才全部換。
    CRLF換行的檔案，原文用LF寫也認得，寫回時照原檔的換行；UTF-8的BOM原樣保留。"""
    if not agent_enabled():
        return _agent_off()
    if not isinstance(old, str) or not isinstance(new, str):
        return 400, {"error": "old_text與new_text都要是文字"}
    if not old:
        return 400, {"error": "old_text不能是空的；要新建或整份重寫請用write_file"}
    if old == new:
        return 400, {"error": "old_text跟new_text一樣，沒有要改的"}
    try:
        base, full = agent_path(folder, rel)
    except FileNotFoundError as ex:
        return 404, {"error": str(ex)}
    except ValueError as ex:
        return 400, {"error": str(ex)}
    if not os.path.isfile(full):
        return 404, {"error": f"沒有這個檔案：{rel}（要新建請用write_file）"}
    if os.path.getsize(full) > AGENT_WRITE_MAX:
        return 400, {"error": f"{rel}超過2 MB，edit_file改不了"}
    with open(full, "rb") as fh:
        data = fh.read(AGENT_WRITE_MAX + 1)
    bom = data.startswith(b"\xef\xbb\xbf")
    try:
        text = data[3 if bom else 0:].decode("utf-8")
    except UnicodeDecodeError:
        return 400, {"error": f"{rel}不是UTF-8文字檔，edit_file改不了；請用write_file整份重寫"}
    n = text.count(old)
    if not n and "\r\n" in text and "\n" in old and "\r\n" not in old:
        crlf = old.replace("\n", "\r\n")
        n = text.count(crlf)
        if n:
            old, new = crlf, new.replace("\r\n", "\n").replace("\n", "\r\n")
    if not n:
        return 400, {"error": f"在{rel}裡找不到old_text（要一字不差，含縮排與空白）；請先用read_file看實際內容再改", "count": 0}
    if n > 1 and not replace_all:
        return 400, {"error": f"old_text在{rel}裡出現{n}次；請多帶前後幾行讓它只出現一次，或設replace_all=true全部替換",
                     "count": n}
    out = ((b"\xef\xbb\xbf" if bom else b"") + (text.replace(old, new) if replace_all else text.replace(old, new, 1)).encode("utf-8"))
    if len(out) > AGENT_WRITE_MAX:
        return 400, {"error": f"改完會超過2 MB（{len(out) / 1048576:.1f} MB），請拆成幾個檔"}
    bad = _agent_put(base, full, rel, out)
    if bad:
        return bad
    return 200, {"ok": True, "path": rel, "replaced": n if replace_all else 1, "size": len(out)}


AGENT_SEARCH_HITS = 200             # 一次最多回幾行符合的內容
AGENT_SEARCH_NAMES = 100            # 檔名符合的最多回幾個
AGENT_SEARCH_FILES = 5000           # 最多掃幾個檔
AGENT_SEARCH_FILE_MAX = 2 << 20     # 比這大的檔不掃內容（多半是資料或打包過的檔）
AGENT_SEARCH_BYTES = 64 << 20       # 一次搜尋最多讀這麼多
AGENT_SEARCH_SEC = 15
AGENT_SEARCH_LINE = 300             # 回傳的那一行最多幾個字
AGENT_SEARCH_SCAN_LINE = 2000       # 比對時一行最多看幾個字：壓縮過的js一行幾MB
AGENT_SEARCH_SKIP = ("node_modules", "__pycache__", ".venv", "venv")


AGENT_UPLOAD_DIR = "uploads"
AGENT_UPLOAD_NAME_BAD = set('<>:"/\\|?*')
AGENT_GEN_COPY_MAX = 200 << 20
# 點檔名用預設程式打開：只開看的、不會執行的類型（.js、.sh、.bat在Windows或macOS上按兩下會直接執行）
AGENT_OPEN_EXT = {"html", "htm", "md", "txt", "log", "csv", "json", "xml", "png", "jpg", "jpeg", "gif", "webp", "bmp", "svg",
                  "pdf", "mp4", "webm", "mp3", "wav", "docx", "xlsx", "pptx"}


def agent_upload(folder, name, b64):
    """使用者附給Agent的檔案：放進工作資料夾的uploads/，同名的另取「名稱 (2).副檔名」，不蓋掉以前的。"""
    if not agent_enabled():
        return _agent_off()
    name = str(name or "").strip()
    if (not 1 <= len(name) <= 120 or name.startswith(".") or name in ("..",) or any(c in AGENT_UPLOAD_NAME_BAD for c in name)
            or any(ord(c) < 32 or ord(c) == 127 for c in name)):
        return 400, {"error": "檔名不能有 / \\ : * ? \" < > | 與控制字元，不能以點開頭，最多120字"}
    try:
        data = base64.b64decode(str(b64 or ""), validate=True)
    except (ValueError, TypeError):
        return 400, {"error": "檔案內容不是有效的base64"}
    if not data:
        return 400, {"error": "檔案是空的"}
    if len(data) > AGENT_DOC_MAX:
        return 413, {"error": f"一個附件最大{AGENT_DOC_MAX >> 20} MB"}
    stem, ext = os.path.splitext(name)
    try:
        for i in range(1, 100):
            rel = f"{AGENT_UPLOAD_DIR}/{name if i == 1 else f'{stem} ({i}){ext}'}"
            base, full = agent_path(folder, rel)
            if not os.path.lexists(full):
                break
        else:
            return 409, {"error": "同名的附件太多了，請先改檔名"}
    except FileNotFoundError as ex:
        return 404, {"error": str(ex)}
    except ValueError as ex:
        return 400, {"error": str(ex)}
    bad = _agent_put(base, full, rel, data)
    if bad:
        return bad
    return 200, {"ok": True, "path": rel, "size": len(data)}


def agent_save_gen(folder, rel, jid, index=0, by=""):
    """把畫圖／影片的產出複製進工作資料夾（Agent的generate_image、generate_video用）。只複製這個人自己的產出。"""
    if not agent_enabled():
        return _agent_off()
    jid = str(jid or "")
    if not re.fullmatch(r"[0-9a-f]{8}", jid):
        return 400, {"error": "產出編號不對"}
    j = _sd_job(jid)
    if not j or j["state"] != "done" or (by and j.get("by") and j["by"] != by):
        return 404, {"error": "沒有這件產出"}
    outs = sd_outs(j)
    try:
        i = int(index or 0)
    except (TypeError, ValueError):
        return 400, {"error": "第幾張要是數字"}
    if not 0 <= i < len(outs):
        return 404, {"error": "沒有這一張"}
    root = os.path.realpath(GEN_DIR)
    src = os.path.realpath(os.path.join(root, outs[i]))
    if not src.startswith(root + os.sep) or not os.path.isfile(src):
        return 404, {"error": "產出的檔案不見了"}
    if os.path.getsize(src) > AGENT_GEN_COPY_MAX:
        return 413, {"error": "產出的檔案太大，放不進工作資料夾"}
    ext = os.path.splitext(src)[1]
    rel = str(rel or "").replace("\\", "/").strip()
    if not rel.lower().endswith(ext):
        rel = os.path.splitext(rel)[0] + ext            # 副檔名照實際的格式，免得存成打不開的檔
    try:
        base, full = agent_path(folder, rel)
    except FileNotFoundError as ex:
        return 404, {"error": str(ex)}
    except ValueError as ex:
        return 400, {"error": str(ex)}
    created = not os.path.exists(full)
    with open(src, "rb") as fh:
        bad = _agent_put(base, full, rel, fh.read())
    if bad:
        return bad
    return 200, {"ok": True, "path": rel, "size": os.path.getsize(full), "created": created}


def agent_open_file(folder, rel):
    """在這台用預設程式打開工作資料夾裡的檔案（網頁、圖片、文件）；會執行的類型改成打開所在的資料夾。"""
    if not agent_enabled():
        return _agent_off()
    try:
        base, full = agent_path(folder, rel)
    except FileNotFoundError as ex:
        return 404, {"error": str(ex)}
    except ValueError as ex:
        return 400, {"error": str(ex)}
    if os.path.isdir(full):
        return desktop_call("POST", "/desktop/open", {"path": full}, timeout=20)
    if not os.path.isfile(full):
        return 404, {"error": f"沒有這個檔案：{rel}"}
    ext = os.path.splitext(full)[1].lower().lstrip(".")
    if ext not in AGENT_OPEN_EXT:
        code, out = desktop_call("POST", "/desktop/open", {"path": os.path.dirname(full)}, timeout=20)
        return code, ({**out, "folder": True} if code == 200 else out)
    code, out = desktop_call("POST", "/desktop/open", {"path": full, "file": True}, timeout=20)
    if code == 404 and out.get("error") == "沒有這個資料夾":
        # 桌面小幫手是舊版、只會開資料夾：先打開所在的資料夾
        code, out = desktop_call("POST", "/desktop/open", {"path": os.path.dirname(full)}, timeout=20)
        return code, ({**out, "folder": True} if code == 200 else out)
    return code, out


def agent_search(folder, pattern, rel="", ext="", case=False):
    """在工作資料夾裡找檔名與內容（一般文字，預設不分大小寫）。不收正規式：模型給的正規式可能回溯到卡死代理，
    要用正規式就走run_command（有核准）。跳過二進位檔、太大的檔、隱藏與套件資料夾，不跟著符號連結走；數量、大小、時間都有上限。"""
    if not agent_enabled():
        return _agent_off()
    pattern = str(pattern or "")
    if not pattern.strip():
        return 400, {"error": "要找的文字是空的"}
    if len(pattern) > 200:
        return 400, {"error": "要找的文字最多200字"}
    needle = pattern if case else pattern.casefold()

    def hit(text):
        return needle in (text if case else text.casefold())
    exts = {e.strip().lower().lstrip(".") for e in str(ext or "").split(",") if e.strip()}
    try:
        base, top = agent_dir(folder, rel)
    except FileNotFoundError as ex:
        return 404, {"error": str(ex)}
    except ValueError as ex:
        return 400, {"error": str(ex)}
    if not os.path.isdir(top):
        return 404, {"error": "沒有這個資料夾"}
    hits, names, scanned, read, skipped = [], [], 0, 0, {"binary": 0, "large": 0}
    cut, deadline = None, time.monotonic() + AGENT_SEARCH_SEC
    for dp, dns, fns in os.walk(top):
        dns[:] = sorted(d for d in dns if not d.startswith(".") and d not in AGENT_SEARCH_SKIP
                        and not os.path.islink(os.path.join(dp, d)))
        for f in sorted(fns):
            if cut:
                break
            full = os.path.join(dp, f)
            relp = os.path.relpath(full, base).replace(os.sep, "/")
            if exts and f.rsplit(".", 1)[-1].lower() not in exts:
                continue
            try:
                st = os.lstat(full)
            except OSError:
                continue
            if not os.path.isfile(full) or os.path.islink(full):
                continue
            if hit(f) and len(names) < AGENT_SEARCH_NAMES:
                names.append(relp)
            if scanned >= AGENT_SEARCH_FILES:
                cut = "files"
                break
            if time.monotonic() > deadline:
                cut = "time"
                break
            if st.st_size > AGENT_SEARCH_FILE_MAX:
                skipped["large"] += 1
                continue
            if read + st.st_size > AGENT_SEARCH_BYTES:
                cut = "bytes"
                break
            try:
                with open(full, "rb") as fh:
                    data = fh.read(AGENT_SEARCH_FILE_MAX)
            except OSError:
                continue
            scanned += 1
            read += len(data)
            if b"\x00" in data[:8192]:
                skipped["binary"] += 1
                continue
            for no, line in enumerate(_agent_decode(data).splitlines(), 1):
                if hit(line[:AGENT_SEARCH_SCAN_LINE]):
                    hits.append({"path": relp, "line": no, "text": line.strip()[:AGENT_SEARCH_LINE]})
                    if len(hits) >= AGENT_SEARCH_HITS:
                        cut = "hits"
                        break
        if cut:
            break
    return 200, {"hits": hits, "names": names, "scanned": scanned, "skipped": skipped, "truncated": cut}


def agent_env():
    """指令的環境變數：拿掉代理權杖與任何看起來像機密的（*_KEY、*_TOKEN、*_SECRET…），值等於代理權杖的也拿掉。"""
    return {k: v for k, v in os.environ.items() if not SECRET_ENV_RX.search(k) and v != TOKEN}


def agent_shell(cmd):
    if OS == "windows":
        return ["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", cmd]
    if OS == "darwin":
        return ["/bin/zsh", "-lc", cmd]
    return ["bash", "-lc", cmd]


class _Capped:
    """只留開頭與結尾，中間丟掉：指令狂吐輸出（例 yes）也不會把代理的記憶體吃掉。"""
    def __init__(self, cap):
        self.cap, self.head, self.tail, self.total = cap, bytearray(), bytearray(), 0

    def add(self, b):
        self.total += len(b)
        room = self.cap // 4 - len(self.head)
        if room > 0:
            self.head += b[:room]
            b = b[room:]
        self.tail += b
        keep = self.cap - self.cap // 4
        if len(self.tail) > keep:
            del self.tail[:len(self.tail) - keep]

    def text(self):
        dropped = self.total - len(self.head) - len(self.tail)
        mid = f"\n…（中間省略 {dropped:,} 位元組）…\n".encode() if dropped > 0 else b""
        raw = bytes(self.head) + mid + bytes(self.tail)
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw.decode("mbcs" if OS == "windows" else "utf-8", "replace")


AGENT_PROCS = set()            # 執行中的 Agent 指令；主控台按「停止」時一次砍掉
AGENT_PROCS_LOCK = threading.Lock()


def agent_exec_cancel():
    """砍掉所有執行中的 Agent 指令（同一時間只會有一個任務）。"""
    with AGENT_PROCS_LOCK:
        procs = list(AGENT_PROCS)
    for p in procs:
        kill_tree(p.pid)
    return 200, {"ok": True, "killed": len(procs)}


def agent_exec(folder, cmd, timeout=None):
    if not agent_enabled():
        return _agent_off()
    cmd = str(cmd or "")
    if not cmd.strip() or len(cmd) > 8000 or "\x00" in cmd:
        return 400, {"error": "指令是空的、太長（最多 8000 字）或含不合法的字元"}
    try:
        t = AGENT_TIMEOUT[0] if timeout in (None, "") else int(timeout)
    except (TypeError, ValueError):
        return 400, {"error": "逾時要填秒數"}
    t = max(1, min(AGENT_TIMEOUT[1], t))
    try:
        cwd = agent_folder(folder)
    except FileNotFoundError as ex:
        return 404, {"error": str(ex)}
    except ValueError as ex:
        return 400, {"error": str(ex)}
    kw = ({"creationflags": 0x08000000 | 0x00000200} if OS == "windows" else {"start_new_session": True})
    t0 = time.time()
    try:
        # 在 systemd 底下另開一個 scope：不被代理服務的 256 MB／25% CPU 上限框住（npm install、編譯會被 OOM 砍）
        p = subprocess.Popen(own_scope(agent_shell(cmd)), cwd=cwd, env=agent_env(), stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, **kw)
    except OSError as ex:
        return 500, {"error": f"指令起不來：{ex}"}
    with AGENT_PROCS_LOCK:
        AGENT_PROCS.add(p)
    bufs = {"stdout": _Capped(AGENT_OUT_MAX), "stderr": _Capped(AGENT_OUT_MAX)}

    def pump(stream, buf):
        for chunk in iter(lambda: stream.read1(65536) if hasattr(stream, "read1") else stream.read(65536), b""):
            buf.add(chunk)
    th = [threading.Thread(target=pump, args=(p.stdout, bufs["stdout"]), daemon=True),
          threading.Thread(target=pump, args=(p.stderr, bufs["stderr"]), daemon=True)]
    for x in th:
        x.start()
    timed_out = False
    try:
        p.wait(timeout=t)
    except subprocess.TimeoutExpired:
        timed_out = True
        kill_tree(p.pid)
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            if OS != "windows":
                try:
                    os.killpg(p.pid, 9)
                except OSError:
                    pass
            p.kill()
            p.wait(timeout=10)
    finally:
        with AGENT_PROCS_LOCK:
            AGENT_PROCS.discard(p)
    for x in th:
        x.join(timeout=5)
    return 200, {"code": p.returncode, "timed_out": timed_out, "timeout": t,
                 "duration_ms": int((time.time() - t0) * 1000),
                 "stdout": bufs["stdout"].text(), "stderr": bufs["stderr"].text(),
                 "stdout_bytes": bufs["stdout"].total, "stderr_bytes": bufs["stderr"].total,
                 "truncated": any(b.total > AGENT_OUT_MAX for b in bufs.values())}


COUNTERS = os.path.join(STATE_DIR, "counters.json")
REQ_RX = re.compile(r"serve: prompt (\d+) tokens = (\d+) reused \+ \d+ read in [\d.]+ ms "
                    r"\([\d.]+ tok/s\), (\d+) generated")


# llama.cpp 每個請求完成時印 prompt eval／eval 兩行，release 那一行帶整段上下文的 token 數
LLAMA_PROMPT_RX = re.compile(r"task (\d+) \| prompt eval time = +[\d.]+ ms / +(\d+) tokens")
LLAMA_EVAL_RX = re.compile(r"task (\d+) \| +eval time = +[\d.]+ ms / +(\d+) tokens")
LLAMA_DONE_RX = re.compile(r"task (\d+) \| stop processing: n_tokens = (\d+)")
COUNTER_READ_MAX = 64 << 20          # 一次最多讀 64 MiB：第一次讀到很大的舊記錄檔時分幾次讀完，記憶體不跟著檔案長


def _llama_requests(text, pending):
    """llama.cpp 記錄 → [(提示 token、沿用快取、生成)]，以及還沒寫完的請求（下次接著用）。
    一個請求的幾行可能被兩次讀取、甚至記錄輪替切開，所以沒等到 release 的先記在 pending，跟著計數狀態一起存。"""
    pending = dict(pending or {})
    out = []
    for line in text.splitlines():
        m = LLAMA_PROMPT_RX.search(line)
        if m:
            pending.setdefault(m.group(1), [None, 0])[0] = int(m.group(2))
            continue
        m = LLAMA_EVAL_RX.search(line)
        if m:
            pending.setdefault(m.group(1), [None, 0])[1] = int(m.group(2))
            continue
        m = LLAMA_DONE_RX.search(line)
        if m:
            fresh, gen = pending.pop(m.group(1), [None, 0])
            prompt = max(int(m.group(2)) - gen, fresh or 0)      # 整段上下文扣掉生成的就是提示
            # 沒讀到新算多少（那幾行不見了）就不猜沿用：整段當新算，寧可少算沿用
            out.append((prompt, prompt - fresh if fresh is not None else 0, gen))
    # 只留最近的幾個：請求中斷沒印 release 的不會一直累積
    return out, dict(list(pending.items())[-64:])


def counters():
    """引擎每處理一個請求寫一行記錄，但那一行沒有時間戳——
    所以「本期處理多少 token」不能事後從記錄切。這裡把每個欄位的處理量一路累計，
    主控台每 5 分鐘取一次，兩次的差就是那段時間的量。
    每個記錄檔各有自己的讀取位置：欄位換引擎（Strata ↔ llama.cpp）再換回來，不會把舊記錄重算一次；
    換到一個第一次讀的記錄檔時從檔尾開始，那個檔以前的歷史不算進本期。
    記錄被輪替（inode 變了或檔案變小）就從頭讀。"""
    reg = registry()
    state = load_json(COUNTERS, {})
    out = {}
    for slot in reg["slots"]:
        sid = slot.get("id") or ""
        llama = slot.get("kind") == "llama"
        # llama.cpp 欄位的記錄檔固定在引擎目錄（服務的 StandardOutput 或代理看管時寫進去的那個）
        log = engine_file(sid, "-llama.log") if llama and SAFE_ID_RX.fullmatch(sid) else slot.get("log")
        if not log or not os.path.exists(log):
            continue
        new_slot = sid not in state
        st = state.get(sid) or {"requests": 0, "prompt": 0, "reused": 0, "generated": 0}
        curs = st.setdefault("cursors", {})
        if "inode" in st:
            # 舊格式只有一組讀取位置，屬於當時讀的那個檔（Strata 的記錄）
            old = {"inode": st.pop("inode"), "offset": st.pop("offset", 0)}
            if slot.get("log"):
                curs.setdefault(slot["log"], old)
        try:
            info = os.stat(log)
        except OSError:
            continue
        cur = curs.get(log)
        if cur is None:
            cur = curs[log] = {"inode": info.st_ino, "offset": 0 if new_slot else info.st_size}
        if cur.get("inode") != info.st_ino or info.st_size < cur.get("offset", 0):
            cur["offset"] = 0                         # 輪替：pending 留著，切在兩個檔之間的請求照樣接得起來
            cur["inode"] = info.st_ino
        with open(log, "rb") as fh:
            fh.seek(cur["offset"])
            chunk = fh.read(COUNTER_READ_MAX)
        # 最後一行可能還沒寫完：只吃到最後一個換行為止，剩下的下次再讀
        cut = chunk.rfind(b"\n") + 1
        text = chunk[:cut].decode("utf-8", "replace")
        if llama:
            reqs, cur["pending"] = _llama_requests(text, cur.get("pending"))
        else:
            reqs = [(int(m.group(1)), int(m.group(2)), int(m.group(3)))
                    for m in (REQ_RX.search(ln) or STRATA_REQ_RX.search(ln) for ln in text.splitlines()) if m]
        for prompt, reused, gen in reqs:
            st["requests"] += 1
            st["prompt"] += prompt
            st["reused"] += reused
            st["generated"] += gen
        cur["offset"] += cut
        state[sid] = st
        out[sid] = {k: st[k] for k in ("requests", "prompt", "reused", "generated")}
    save_json(COUNTERS, state)
    return {"ts": time.time(), "slots": out}


# ---------------------------------------------------------------- HTTPS

CERT_FILE = os.path.join(STATE_DIR, "agent-cert.pem")
KEY_FILE = os.path.join(STATE_DIR, "agent-key.pem")


def local_names():
    names = {"localhost", "127.0.0.1", socket.gethostname()}
    if OS == "linux":
        _, out, _ = sh(["hostname", "-I"])
        names.update(out.split())
    else:
        # 不用 gethostbyname_ex 反查自己的主機名稱：沒有對應 DNS 的 Mac 會卡在這裡很久，代理一直起不來
        names.add(_local_ip())
    return sorted(n for n in names if n and not n.startswith("fe80") and "%" not in n)


def _cert_with_cryptography():
    """有 cryptography 就用它產自簽（Windows 沒有 openssl 指令；macOS 內建的 LibreSSL 版本參差）。沒裝回 False 改用 openssl。"""
    try:
        import datetime as dt
        import ipaddress
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import rsa
        from cryptography.x509.oid import NameOID
    except ImportError:
        return False
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    sans = []
    for n in local_names():
        try:
            sans.append(x509.IPAddress(ipaddress.ip_address(n)))
        except ValueError:
            sans.append(x509.DNSName(n))
    name = x509.Name([x509.NameAttribute(NameOID.COUNTRY_NAME, "TW"), x509.NameAttribute(NameOID.ORGANIZATION_NAME, "xCloudinfo"),
                      x509.NameAttribute(NameOID.COMMON_NAME, f"xconsole-agent-{socket.gethostname()}"[:64])])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(x509.random_serial_number()).not_valid_before(now - dt.timedelta(minutes=5))
            .not_valid_after(now + dt.timedelta(days=3650))
            .add_extension(x509.SubjectAlternativeName(sans), critical=False)
            .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
            .sign(key, hashes.SHA256()))
    fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    with open(CERT_FILE, "wb") as fh:
        fh.write(cert.public_bytes(serialization.Encoding.PEM))
    return True


def ensure_cert():
    """代理也走 HTTPS：主控台用 Bearer 權杖連過來，明文 http 等於權杖在內網裸奔。
    第一次啟動產一張自簽，SAN 涵蓋本機所有 IP；主控台部署時經 SSH 取回這張當作信任依據。"""
    if os.path.exists(CERT_FILE) and os.path.exists(KEY_FILE):
        return
    if _cert_with_cryptography():
        return
    san = ",".join(("IP:" if re.fullmatch(r"[\d.]+|[0-9a-fA-F:]+", n) and (":" in n or n.count(".") == 3)
                    else "DNS:") + n for n in local_names())
    rc, _, err = sh(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "3650",
                     "-keyout", KEY_FILE, "-out", CERT_FILE,
                     "-subj", f"/C=TW/O=xCloudinfo/CN=xconsole-agent-{socket.gethostname()}",
                     "-addext", "subjectAltName=" + san, "-addext", "basicConstraints=critical,CA:FALSE"], timeout=60)
    if rc != 0:
        raise SystemExit(f"產不出代理憑證（{err[:200]}），停止啟動，不退回明文 http。"
                         "請安裝 Python 的 cryptography 套件（安裝程式會自動裝），或安裝 openssl")
    os.chmod(KEY_FILE, 0o600)


class AgentTLSServer(ThreadingHTTPServer):
    """在處理執行緒裡才握手，掃描器之類不講 TLS 的連線直接關掉，不會卡住主執行緒。"""
    daemon_threads = True
    ctx = None

    def server_bind(self):
        # 不做 HTTPServer 的 getfqdn 反解：沒有反解的機器（實際遇到：macOS 主機）會卡在這裡幾十秒才開始聽
        import socketserver
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = socket.gethostname(), self.server_address[1]

    def finish_request(self, request, client_address):
        try:
            request.settimeout(15)
            first = request.recv(1, socket.MSG_PEEK)
            if not first or first[0] != 0x16:
                return
            conn = self.ctx.wrap_socket(request, server_side=True)
        except Exception:  # noqa: BLE001
            return
        try:
            conn.settimeout(600)       # 換模型會等到 9 分鐘
            self.RequestHandlerClass(conn, client_address, self)
        finally:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass


# ---------------------------------------------------------------- 畫圖與影片（stable-diffusion.cpp）
# 一顆畫圖／影片模型＝主體＋文字編碼器＋VAE 等好幾個檔，常來自不同 repo，而且彼此共用（FLUX 系列用同一份 t5xxl）。
# 每個檔放在 <畫圖存放區>/<repo 資料夾>/<檔名>，重複的只下載一次；哪顆模型由哪幾個檔組成記在存放區的 models.json。
# sd-cli 每次產圖才載入、產完就結束：記憶體只在產圖那幾分鐘被占用，所以每次產圖前都照「當下」剩多少試算一次，
# 產圖途中再由看門狗盯著，跌破底線就中止（統一記憶體機吃爆會把整台拖死）。
SD_ROLES = {"model": "-m", "diffusion": "--diffusion-model", "clip_l": "--clip_l", "clip_g": "--clip_g",
            "t5xxl": "--t5xxl", "llm": "--llm", "vae": "--vae", "audio_vae": "--audio-vae",
            "connectors": "--embeddings-connectors",
            # Wan 2.2 A14B 是兩個 14B 專家輪流：高雜訊那個另外給；Qwen-Image-Edit 的看圖元件（mmproj）另外給
            "high_noise": "--high-noise-diffusion-model", "llm_vision": "--llm_vision",
            # MOSS-Image 的文字編碼器詞表跟引擎內建的不同，要另外給 tokenizer.json
            "tokenizer": "--tokenizer"}
SD_TE_ROLES = ("clip_l", "clip_g", "t5xxl", "llm", "llm_vision", "connectors")
SD_MODEL_ARGS_RX = re.compile(r"[a-z][a-z0-9_]{0,40}=[A-Za-z0-9_.]{1,20}(?:,[a-z][a-z0-9_]{0,40}=[A-Za-z0-9_.]{1,20}){0,3}")
SD_SAMPLERS = ("euler", "euler_a", "heun", "dpm2", "dpm++2s_a", "dpm++2m", "dpm++2mv2", "ipndm", "ipndm_v", "lcm",
               "ddim_trailing", "tcd")
SD_EXT = (".gguf", ".safetensors", ".sft")
SD_ROLE_EXT = {"tokenizer": (".json",)}      # 其他元件都是 SD_EXT
SD_SIGMAS_RX = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
# 中國來源（含它的文字編碼器與 VAE：文字編碼器也是一顆會在客戶機器上執行的模型）。與主控台 recommend.SD_CN_RX 相同
SD_CN_RX = re.compile(r"(?<![a-z0-9])(qwen|wan|z[-_ ]?image|hunyuan|minimax|hidream|ernie|longcat|ovis|moss|kolors|"
                      r"cogview|lumina|omnigen|bagel|seedream|seedance|sensenova|llada|ming[-_]|deepseek|glm|kimi|"
                      r"moonshot|baichuan|internlm|doubao)(?![a-z])", re.I)
SD_JOBS_FILE = os.path.join(STATE_DIR, "sd-jobs.json")
GEN_DIR = os.path.join(STATE_DIR, "gen")
SD_KEEP = 300                    # 作品牆翻得到的件數；更早的連檔案一起刪，作品資料夾才不會無限長大
SD_RAM_SELF = 2.0                # sd-cli 自己（讀檔緩衝、CPU 端張量）要的系統記憶體，GiB
SD_COMPUTE = {"image": 2.0, "video": 0.3}   # 每百萬像素（影片是每一格）的計算緩衝，GiB；經驗值，產過一次改用實測
SD_PROGRESS_RX = re.compile(r"\|\s*(\d+)/(\d+)\s*-\s*([\d.]+)\s*(s/it|it/s)")
# 畫圖可到4K（4096×4096約1,600萬像素）；影片模型都在480P、720P訓練，邊長2048已是上限
SD_MAX_SIDE = {"image": 4096, "video": 2048}
SD_MAX_SECS = 20
SD_COUNT_MAX = 20                # 一次最多幾張圖；引擎一張一張產，記憶體跟產一張差不多
SD_REFS_MAX = 4                  # 改圖模型一次最多參考幾張
SD_VREFS_MAX = {"image": 9, "video": 3, "audio": 3}      # 多圖參考影片：模型官方的上限
SD_VREFS_ALL = 12
SD_REF_SECS = 15                 # 參考影片與聲音取前幾秒；模型官方建議 2～15 秒
SD_PLACES = ("auto", "gpu", "split", "ram")
# 下載當時清單上還沒有的能力：已經下載過的不必重新下載也用得到（與主控台相同）
SD_LATER = {"leejet/MiniMax-H3-GGUF": {"refs_av": True}}
SD_LORA_MAX = 8
SD_LORA_NAME_RX = re.compile(r"[A-Za-z0-9][\w.+-]{0,120}")   # 會寫進提示詞的<lora:名稱:強度>，不能有冒號與角括號
SD_UP_NAME_RX = re.compile(r"[A-Za-z0-9][\w.+-]{0,150}")
SD_UP_EXT = {"model": SD_EXT, "lora": (".safetensors",)}   # LoRA不收.ckpt：那是pickle，載入時能執行任意程式
_SD_LOCK = threading.Lock()
_GEN = {"jobs": None, "proc": None, "scan": 0.0}
_GEN_LOCK = threading.Lock()


def sd_max_frames(fps, step):
    """最長SD_MAX_SECS秒：格數＝秒數×每秒格數＋1，再留一個對齊的空間（Wan 4n+1、LTX 8n+1）。"""
    return SD_MAX_SECS * int(fps) + max(int(step), 1)


def sd_root(reg=None):
    """畫圖與影片模型的存放區：跟文字模型（GGUF 存放區）同一層的 sd 資料夾，換存放區時跟著一起換。
    分開放是因為擴散模型也是 .gguf，放進 GGUF 存放區會被當成文字模型列進「已安裝」。"""
    g = gguf_root(reg).rstrip("/")
    return os.path.join(os.path.dirname(g) or HOME, "sd")


def sd_candidates():
    """家目錄下所有 sd-cli：網頁編譯的（stable-diffusion.cpp-master-…/build/bin/）與官方預編譯的（stable-diffusion.cpp-master-…-<平台>/）。"""
    pats = ("stable-diffusion.cpp*/build*/bin/sd-cli", "stable-diffusion.cpp*/sd-cli")
    out = []
    for cand in sorted({c for pat in pats for c in glob.glob(os.path.join(HOME, pat + EXE))} | set(imported_exes("stable-diffusion.cpp"))):
        m = re.search(r"master-(\d+)", cand)
        pre = re.search(r"-(macos-arm64|win-[\w]+-x64)", cand)
        out.append({"path": cand, "build": int(m.group(1)) if m else None, "ok": os.access(cand, os.X_OK),
                    "backend": f"預編譯 {pre.group(1)}" if pre else "手動匯入" if "-import-" in cand else "在這台編譯"})
    return out


def sd_cli_build(exe):
    """sd-cli 是哪一版（master-<編號>）：從安裝資料夾的名稱讀；手動匯入或自己指定的路徑讀不出來回 None。"""
    m = re.search(r"master-(\d+)", exe or "")
    return int(m.group(1)) if m else None


def sd_engine_old(min_build, build):
    """與主控台 recommend.sd_engine_old 相同：讀不出版本就不擋。"""
    return bool(min_build and build and build < min_build)


def sd_cli_exe(reg=None):
    """用哪支 sd-cli：管理者在「這台的設定」指定的優先，否則挑版本最新的那支。"""
    reg = reg or registry()
    want = expand(reg["machine"].get("sd_cli") or "")
    if want and os.access(want, os.X_OK):
        return want
    ok = [c for c in sd_candidates() if c["ok"]]
    return max(ok, key=lambda c: c["build"] or 0)["path"] if ok else None


def _sd_folder(repo):
    owner, name = repo.split("/", 1)
    return _slug(f"{owner}--{name.removesuffix('-GGUF').removesuffix('-gguf')}")


def _sd_file(path):
    """repo 裡的子資料夾併進檔名（vae/x.safetensors → vae__x.safetensors）：同一個 repo 不同資料夾的同名檔不會互相蓋掉。"""
    return path.replace("/", "__")


def sd_manifest(reg=None):
    data = load_json(os.path.join(sd_root(reg), "models.json"), {})
    return data if isinstance(data, dict) else {}


def _sd_save(rows, reg=None):
    root = sd_root(reg)
    os.makedirs(root, mode=0o700, exist_ok=True)
    save_json(os.path.join(root, "models.json"), rows)


def _sd_path(root, p):
    return inside(inside(root, p["folder"]), p["file"])


def _sd_ext(role):
    return SD_ROLE_EXT.get(role, SD_EXT)


def _sd_have(root, p):
    try:
        f = _sd_path(root, p)
    except ValueError:
        return False
    return os.path.isfile(f) and os.path.getsize(f) == p["size"]


# ComfyUI-GGUF 的轉檔工具把第一維不是 256 倍數的張量攤平成一維，原本的形狀另存在 comfy.gguf.orig_shape.<名稱>；
# sd.cpp 不認這個欄位，照攤平的形狀載入就對不上（例：Abiray/Sulphur-3-GGUF 有 57 個這樣的 F32 張量）。
# F32／F16／BF16 攤平前後的位元組完全一樣，只要把檔頭的形狀改回去：拿掉那幾個欄位、空出來的長度用一個字串欄位補滿，
# 檔頭長度不變，權重起點與每個張量的 offset 都不動，只改寫檔案開頭幾 KB，不必多一份幾十 GiB 的磁碟空間。
SD_COMFY_SHAPE = "comfy.gguf.orig_shape."
SD_GGUF_PLAIN = (0, 1, 30)                 # F32、F16、BF16：沒有分塊，改形狀不動資料
SD_GGUF_PAD = "xconsole.comfy_unfolded"
_GGUF_SCALAR = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
_GGUF_INT = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 10: "Q", 11: "q"}


def _gguf_skip(f, t):
    if t in _GGUF_SCALAR:
        f.seek(_GGUF_SCALAR[t], 1)
    elif t == 8:
        n, = struct.unpack("<Q", f.read(8))
        f.seek(n, 1)
    elif t == 9:
        et, cnt = struct.unpack("<IQ", f.read(12))
        if et in _GGUF_SCALAR:
            f.seek(_GGUF_SCALAR[et] * cnt, 1)
        else:
            for _ in range(cnt):
                _gguf_skip(f, et)
    else:
        raise ValueError(f"檔頭有不認得的欄位型別 {t}")


def _gguf_header(f):
    """檔頭：回 (版本, [(key, 起點, 終點, 原本的形狀或 None)], [(名稱, 形狀, 型別, offset)], 檔頭結尾)。
    形狀照 GGUF 的寫法（最快變動的維度在前），ComfyUI 存的是 PyTorch 的順序，這裡已經反過來。"""
    if f.read(4) != b"GGUF":
        raise ValueError("不是 GGUF 檔")
    ver, n_t, n_kv = struct.unpack("<IQQ", f.read(20))
    if ver < 2 or n_t > 200000 or n_kv > 100000:
        raise ValueError("GGUF 檔頭的版本或筆數不對")
    kvs = []
    for _ in range(n_kv):
        start = f.tell()
        n, = struct.unpack("<Q", f.read(8))
        key = f.read(n).decode("utf-8", "replace")
        t, = struct.unpack("<I", f.read(4))
        shape = None
        if key.startswith(SD_COMFY_SHAPE) and t == 9:
            et, cnt = struct.unpack("<IQ", f.read(12))
            if et not in _GGUF_INT or not 1 <= cnt <= 4:
                raise ValueError(f"{key} 的格式不對")
            shape = list(reversed(struct.unpack("<" + _GGUF_INT[et] * cnt, f.read(_GGUF_SCALAR[et] * cnt))))
        else:
            _gguf_skip(f, t)
        kvs.append((key, start, f.tell(), shape))
    tensors = []
    for _ in range(n_t):
        n, = struct.unpack("<Q", f.read(8))
        name = f.read(n).decode("utf-8", "replace")
        nd, = struct.unpack("<I", f.read(4))
        dims = list(struct.unpack(f"<{nd}Q", f.read(8 * nd)))
        t, off = struct.unpack("<IQ", f.read(12))
        tensors.append((name, dims, t, off))
    return ver, kvs, tensors, f.tell()


def sd_gguf_unfold(path):
    """把 ComfyUI 攤平的張量形狀改回去，讓 sd.cpp 讀得懂。回 True＝這次改了；不需要改回 False。"""
    with open(path, "rb") as f:
        ver, kvs, tensors, end = _gguf_header(f)
        shapes = {k[len(SD_COMFY_SHAPE):]: shape for k, _, _, shape in kvs if shape is not None}
        if not shapes:
            return False
        keep = []
        for key, a, b, shape in kvs:
            if shape is None and key != SD_GGUF_PAD:
                f.seek(a)
                keep.append(f.read(b - a))
    infos = []
    for name, dims, t, off in tensors:
        shape = shapes.pop(name, None)
        if shape is not None:
            if t not in SD_GGUF_PLAIN:
                raise ValueError(f"張量 {name} 是量化過的攤平格式，畫圖引擎讀不了，請改用其他人轉的 GGUF")
            if math.prod(shape) != math.prod(dims):
                raise ValueError(f"張量 {name} 記錄的原本形狀跟資料大小對不上，檔案可能壞了")
            dims = shape
        raw = name.encode()
        infos.append(struct.pack("<Q", len(raw)) + raw + struct.pack(f"<I{len(dims)}Q", len(dims), *dims)
                     + struct.pack("<IQ", t, off))
    if shapes:
        raise ValueError("檔頭記了不存在的張量形狀，檔案可能壞了")
    key = SD_GGUF_PAD.encode()
    head = b"GGUF" + struct.pack("<IQQ", ver, len(tensors), len(keep) + 1)
    pad = end - len(head) - sum(map(len, keep)) - sum(map(len, infos)) - (8 + len(key) + 4 + 8)
    if pad < 0:
        raise ValueError("檔頭空間不夠改寫，請改用其他人轉的 GGUF")
    new = head + b"".join(keep) + struct.pack("<Q", len(key)) + key + struct.pack("<IQ", 8, pad) + b" " * pad + b"".join(infos)
    _, kvs2, tensors2, end2 = _gguf_header(io.BytesIO(new))
    if end2 != end or any(s is not None for *_, s in kvs2) or [(n, t, o) for n, _, t, o in tensors2] != [(n, t, o) for n, _, t, o in tensors]:
        raise ValueError("改寫後的檔頭驗證不過，沒有寫入")
    with open(path, "r+b") as f:
        f.write(new)
        f.flush()
        os.fsync(f.fileno())
    return True


def sd_models(reg=None):
    reg = reg or registry()
    root = sd_root(reg)
    jobs = {j.get("sd_model"): j for j in downloads_list() if j.get("sd_model") and j["state"] in ("running", "queued")}
    out = []
    for mid, m in sd_manifest(reg).items():
        missing = [p["role"] for p in m["parts"] if not _sd_have(root, p)]
        j = jobs.get(mid)
        out.append({**m, "id": mid, "size_gib": round(sum(p["size"] for p in m["parts"]) / GIB, 2),
                    "ready": not missing, "missing": missing,
                    "job": {"id": j["id"], "done": j["done"], "total": j["total"]} if j else None})
    return sorted(out, key=lambda x: x.get("created") or 0)


def sd_library():
    reg = registry()
    root = sd_root(reg)
    os.makedirs(root, mode=0o700, exist_ok=True)
    exe = sd_cli_exe(reg)
    return {"root": root, "free_gib": disk_free(root)[0], "models": sd_models(reg),
            "sd_cli": exe, "sd_build": sd_cli_build(exe), "building": bool(_BUILD.get("thread_alive")) and _BUILD.get("kind") == "sd",
            "memory_model": reg["machine"].get("memory_model", "discrete"),
            "downloads": [j for j in downloads_list() if j.get("sd_model")]}


def sd_lora_dir(reg=None):
    return os.path.join(sd_root(reg), "lora")


def sd_local_dir(reg=None):
    """從瀏覽器匯入的畫圖／影片模型檔：跟Hugging Face下載的分開放，刪除時才分得清楚是誰的。"""
    return os.path.join(sd_root(reg), "local")


def sd_loras(reg=None):
    d = sd_lora_dir(reg)
    out = []
    for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        stem, ext = os.path.splitext(f)
        full = os.path.join(d, f)
        if ext.lower() in SD_UP_EXT["lora"] and SD_LORA_NAME_RX.fullmatch(stem) and os.path.isfile(full):
            out.append({"name": stem, "file": f, "size_gib": round(os.path.getsize(full) / GIB, 3)})
    return out


def sd_lora_list():
    """順便建好LoRA資料夾：管理者按「開啟LoRA資料夾」是要把檔案拖進去，資料夾不存在就打不開。"""
    reg = registry()
    d = sd_lora_dir(reg)
    os.makedirs(d, mode=0o700, exist_ok=True)
    return {"items": sd_loras(reg), "dir": d}


def sd_lora_delete(name):
    hit = next((x for x in sd_loras() if x["name"] == name), None)
    if not hit:
        return 404, {"error": "沒有這個LoRA"}
    if any(j["state"] == "running" and any(lr.get("name") == name for lr in j.get("loras") or []) for j in sd_jobs_list()):
        return 409, {"error": "正在產生的那一件用到這個LoRA，等它產完再刪"}
    os.remove(inside(sd_lora_dir(), hit["file"]))
    return 200, {"ok": True, "freed_gib": hit["size_gib"]}


def sd_pick_loras(raw, reg=None):
    """這次要套的LoRA：名稱一定要是LoRA資料夾裡有的，強度0～1.5；強度0的不套。回[{name, weight, size_gib}]。"""
    if raw in (None, ""):
        return []
    if not isinstance(raw, list) or len(raw) > SD_LORA_MAX:
        raise ValueError(f"LoRA一次最多疊{SD_LORA_MAX}個")
    have = {x["name"]: x for x in sd_loras(reg)}
    out = []
    for x in raw:
        name = str((x or {}).get("name") or "") if isinstance(x, dict) else ""
        if name not in have:
            raise ValueError(f"LoRA資料夾裡沒有「{name[:60]}」，可能被刪掉了，請重新選")
        try:
            w = round(float(x.get("weight") if x.get("weight") is not None else 1.0), 2)
        except (TypeError, ValueError):
            raise ValueError("LoRA強度要是數字") from None
        if not 0 <= w <= 1.5:
            raise ValueError("LoRA強度要在0～1.5之間")
        if w and name not in {o["name"] for o in out}:
            out.append({"name": name, "weight": w, "size_gib": have[name]["size_gib"]})
    return out


def sd_file_ok(path):
    """匯入的模型檔或LoRA檔頭對不對：GGUF看魔術字；safetensors看開頭8位元組的標頭長度與緊接的JSON。"""
    try:
        with open(path, "rb") as fh:
            head = fh.read(9)
        size = os.path.getsize(path)
    except OSError:
        return False
    if head[:4] == b"GGUF":
        return True
    if len(head) == 9 and head[8:9] == b"{":
        n = struct.unpack("<Q", head[:8])[0]
        return 2 <= n <= min(size - 8, 100 << 20)
    return False


def _sd_up_paths(kind, name):
    if kind not in SD_UP_EXT:
        raise ValueError("只能匯入畫圖／影片模型檔或LoRA")
    if not SD_UP_NAME_RX.fullmatch(name or "") or not name.lower().endswith(SD_UP_EXT[kind]) \
            or (kind == "lora" and not SD_LORA_NAME_RX.fullmatch(os.path.splitext(name)[0])):
        raise ValueError("檔名只能用英數、底線、點、加號、連字號，"
                         + ("LoRA只收.safetensors" if kind == "lora" else "模型檔只收.gguf、.safetensors、.sft"))
    d = sd_lora_dir() if kind == "lora" else sd_local_dir()
    return d, inside(d, name), inside(d, name + ".part")


def sd_upload_status(kind, name):
    try:
        _, final, part = _sd_up_paths(kind, name)
    except ValueError as ex:
        return 400, {"error": str(ex)}
    out = {"exists": os.path.exists(final), "received": os.path.getsize(part) if os.path.exists(part) else 0}
    if out["exists"]:
        out.update(size=os.path.getsize(final), edge_sha256=edge_sha256(final))
    return 200, out


def sd_upload_chunk(kind, name, offset, total, data):
    """分塊收檔，續傳規則同GGUF上傳；最後一塊到齊才看檔頭、改成正式檔名。"""
    try:
        d, final, part = _sd_up_paths(kind, name)
    except ValueError as ex:
        return 400, {"error": str(ex)}
    if os.path.exists(final):
        return 409, {"error": f"{name} 已經在了，要換掉請先刪除舊的"}
    if not (0 <= offset < total) or offset + len(data) > total or not data:
        return 400, {"error": "分塊的位置或大小不對"}
    with _UP_LOCK:
        have = os.path.getsize(part) if os.path.exists(part) else 0
        if offset != have:
            return 409, {"error": "要從已收到的位置接著送", "received": have}
        if offset == 0:
            os.makedirs(d, mode=0o700, exist_ok=True)
            free = disk_free(d)[0]
            if total / GIB + 10 >= free:
                return 400, {"error": f"磁碟不夠：檔案 {total / GIB:.1f} GiB，存放區只剩 {free} GiB（另需保留 10 GiB）"}
        with open(part, "ab") as fh:
            fh.write(data)
        have += len(data)
        if have < total:
            return 200, {"received": have}
        if not sd_file_ok(part):
            os.remove(part)
            return 400, {"error": "上傳完了，但檔頭不是GGUF也不是safetensors，已刪除"}
        os.replace(part, final)
    return 200, {"received": have, "done": True, "name": name}


def sd_upload_cancel(kind, name):
    try:
        _, _, part = _sd_up_paths(kind, name)
    except ValueError as ex:
        return 400, {"error": str(ex)}
    if os.path.exists(part):
        os.remove(part)
    return 200, {"ok": True}


def _clean_text(v, lim, name, multiline=False):
    v = str(v or "").strip()
    bad = r"[\x00-\x08\x0b-\x1f\x7f]" if multiline else r"[\x00-\x1f\x7f]"
    if len(v) > lim or re.search(bad, v):
        raise ValueError(f"{name}最多 {lim} 字，不能有控制字元")
    return v


def sd_check_defaults(d, kind):
    """預設參數（清單上的一顆）或使用者這次要產的參數，一律過同一道檢查。回乾淨的 dict，不合法丟 ValueError。"""
    d = d or {}
    out = {}
    try:
        out["width"], out["height"] = int(d.get("width") or 1024), int(d.get("height") or 1024)
        out["steps"] = int(d.get("steps") or 20)
        out["cfg"] = float(d.get("cfg") if d.get("cfg") is not None else 1.0)
        out["frames"] = int(d.get("frames") or (33 if kind == "video" else 1))
        out["fps"] = int(d.get("fps") or 24)
    except (TypeError, ValueError):
        raise ValueError("尺寸、步數、引導強度、影格數要是數字") from None
    side = SD_MAX_SIDE[kind]
    for k in ("width", "height"):
        if not 64 <= out[k] <= side or out[k] % 16:
            raise ValueError(f"寬與高要在 64～{side} 之間，而且是 16 的倍數")
    if not 1 <= out["steps"] <= 150:
        raise ValueError("步數要在 1～150 之間")
    if not 0 <= out["cfg"] <= 30:
        raise ValueError("引導強度要在 0～30 之間")
    # 各家影格規則不同：LTX 8n+1、Wan 4n+1、MiniMax-H3 引擎自己對齊（step 1＝不限）
    step = int(d.get("frame_step") or 8)
    if step not in (1, 4, 8):
        raise ValueError("影格規則只能是 1、4、8")
    if not 1 <= out["fps"] <= 60:
        raise ValueError("每秒格數要在 1～60 之間")
    top = sd_max_frames(out["fps"], step)
    if kind == "video" and not (1 <= out["frames"] <= top and (step == 1 or out["frames"] % step == 1)):
        raise ValueError(f"影格數要在 1～{top} 之間（最長 {SD_MAX_SECS} 秒），而且是 {step} 的倍數加 1"
                         f"（例：{'、'.join(str(step * k + 1) for k in (2, 4, 6))}）")
    if step != 8:
        out["frame_step"] = step
    # 這顆模型固定的參數（清單上寫，使用者這次產圖不能改）
    if d.get("flow_shift") not in (None, ""):
        try:
            fs = float(d["flow_shift"])
        except (TypeError, ValueError):
            raise ValueError("flow shift 要是數字") from None
        if not 0 < fs <= 20:
            raise ValueError("flow shift 要在 0～20 之間")
        out["flow_shift"] = fs
    if d.get("model_args"):
        if not SD_MODEL_ARGS_RX.fullmatch(str(d["model_args"])):
            raise ValueError("模型參數格式是 名稱=值（最多 4 組，逗號分隔）")
        out["model_args"] = str(d["model_args"])
    if d.get("sigmas"):
        if not SD_SIGMAS_RX.fullmatch(str(d["sigmas"])):
            raise ValueError("步數排程的名稱只能有小寫英數與連字號")
        out["sigmas"] = str(d["sigmas"])
    if d.get("step_presets"):
        sp = d["step_presets"]
        if not isinstance(sp, list) or len(sp) > 6 or any(isinstance(x, bool) or not isinstance(x, int) or not 1 <= x <= 150 for x in sp):
            raise ValueError("可選的步數要是 1～150 的整數，最多 6 個")
        out["step_presets"] = sorted(set(sp))
        if out["steps"] not in out["step_presets"]:
            raise ValueError("這顆的步數只能選 " + "、".join(map(str, out["step_presets"])))
    if d.get("refs_av"):
        out["refs_av"] = True
    img = d.get("image") or "init"
    if img not in ("init", "ref"):
        raise ValueError("參考圖的用法只能是 init（當起始畫面）或 ref（當參考圖）")
    if img != "init":
        out["image"] = img
    if d.get("needs_image"):
        out["needs_image"] = True
    if d.get("high_steps") not in (None, ""):
        try:
            hs, hc = int(d["high_steps"]), float(d.get("high_cfg") if d.get("high_cfg") is not None else out["cfg"])
        except (TypeError, ValueError):
            raise ValueError("高雜訊步數、引導強度要是數字") from None
        if not 1 <= hs <= 150 or not 0 <= hc <= 30:
            raise ValueError("高雜訊步數 1～150、引導強度 0～30")
        out["high_steps"], out["high_cfg"] = hs, hc
    s = d.get("sampler") or "euler"
    if s not in SD_SAMPLERS:
        raise ValueError("取樣方法只能是：" + "、".join(SD_SAMPLERS))
    out["sampler"] = s
    if kind != "video":
        out.pop("frames"), out.pop("fps")
    return out


def sd_check_spec(spec):
    """要下載的一顆畫圖／影片模型（主控台照推薦清單組好、或管理者在內部測試手動組）。回 (乾淨的 spec, 錯誤)。"""
    spec = spec or {}
    try:
        mid = str(spec.get("id") or "")
        if not SAFE_ID_RX.fullmatch(mid):
            raise ValueError("模型代號只能有英數、底線、連字號（最多 64 字）")
        title = _clean_text(spec.get("title"), 60, "顯示名稱")
        if not title:
            raise ValueError("要有顯示名稱")
        kind = spec.get("kind") or "image"
        if kind not in ("image", "video"):
            raise ValueError("種類只能是畫圖或影片")
        parts, roles = [], set()
        for p in spec.get("parts") or []:
            role, repo, path = p.get("role"), str(p.get("repo") or ""), str(p.get("path") or "")
            if role not in SD_ROLES or role in roles:
                raise ValueError(f"元件種類不合法或重複：{role}")
            if p.get("local") is not None:
                # 從瀏覽器匯入、已經在這台的檔：只認匯入資料夾裡的檔名
                name = str(p["local"])
                if not SD_UP_NAME_RX.fullmatch(name) or not name.lower().endswith(_sd_ext(role)):
                    raise ValueError(f"匯入的檔名不合法：{name[:80]}")
                roles.add(role)
                parts.append({"role": role, "local": name})
                continue
            if p.get("have") is not None:
                # 自訂模型：沿用這台已經有的檔（別顆模型的文字編碼器、VAE），存在與否由 sd_download 對清單確認
                roles.add(role)
                parts.append({"role": role, "have": str(p["have"])[:300]})
                continue
            if not HF_REPO_RX.fullmatch(repo):
                raise ValueError(f"Hugging Face 名稱格式是「作者/模型」：{repo}")
            if (not path or path.startswith("/") or ".." in path.split("/") or not path.lower().endswith(_sd_ext(role))
                    or len(path) > 200 or re.search(r"[\x00-\x1f\\]", path)):
                raise ValueError(f"檔名不合法（只收 {'、'.join(_sd_ext(role))}）：{path}")
            roles.add(role)
            parts.append({"role": role, "repo": repo, "path": path})
        if not 1 <= len(parts) <= 8 or len(roles & {"model", "diffusion"}) != 1:
            # -m（完整模型）與 --diffusion-model（只有擴散模型、其餘元件另給）是兩種模式，不能同時給
            raise ValueError("要有、而且只能有一個主體（完整模型或擴散模型），最多 8 個檔")
        defaults = sd_check_defaults(spec.get("defaults"), kind)
        desc = _clean_text(spec.get("desc"), 160, "說明")
        mb = spec.get("min_build")
        if mb is not None and (isinstance(mb, bool) or not isinstance(mb, int) or not 1 <= mb <= 1_000_000):
            raise ValueError("最低畫圖引擎版本要是 master- 後面的編號")
    except ValueError as ex:
        return None, str(ex)
    return {"id": mid, "title": title, "kind": kind, "parts": parts, "defaults": defaults, "desc": desc,
            "quant": _clean_text(spec.get("quant"), 24, "量化") if spec.get("quant") else "",
            "catalog": spec.get("catalog") if HF_REPO_RX.fullmatch(str(spec.get("catalog") or "")) else None,
            "internal": bool(spec.get("internal")), "custom": bool(spec.get("custom")), "min_build": mb}, None


def sd_files_list(reg=None):
    """自訂模型能挑的檔：匯入資料夾裡的，加上已安裝模型的每個元件。ref＝資料夾/檔名，送回來時只認這張表上有的。"""
    reg = reg or registry()
    root = sd_root(reg)
    out = {}
    for m in sd_models(reg):
        for p in m["parts"]:
            ref = f"{p['folder']}/{p['file']}"
            if _sd_have(root, p):
                row = out.setdefault(ref, {"ref": ref, "name": p["file"].rsplit("__", 1)[-1], "size": p["size"], "repo": p.get("repo"),
                                           "path": p.get("path"), "roles": [], "models": []})
                row["roles"] = sorted({*row["roles"], p["role"]})
                row["models"].append(m["title"])
    d = sd_local_dir(reg)
    for f in sorted(os.listdir(d)) if os.path.isdir(d) else []:
        full = os.path.join(d, f)
        if SD_UP_NAME_RX.fullmatch(f) and f.lower().endswith(SD_EXT + SD_ROLE_EXT["tokenizer"]) and os.path.isfile(full) \
                and not os.path.islink(full):
            out.setdefault(f"local/{f}", {"ref": f"local/{f}", "name": f, "size": os.path.getsize(full), "repo": None, "path": None,
                                          "roles": [], "models": []})
    return [{**v, "size_gib": round(v["size"] / GIB, 2), "local": k.startswith("local/")} for k, v in out.items()]


def hf_tree(repo, token=""):
    """Hugging Face 上這個 repo 的所有檔案與大小（不下載）。"""
    if not HF_REPO_RX.fullmatch(repo or ""):
        return 400, {"error": "名稱格式是「作者/模型」"}
    try:
        with _hf_get(f"{hf_base()}/api/models/{urllib.parse.quote(repo, safe='/')}/tree/main?recursive=true", token) as resp:
            tree = json.load(resp)
    except urllib.error.HTTPError as exc:
        msg = {401: "要登入才看得到（請貼 Hugging Face 權杖）", 403: "要先到 Hugging Face 頁面同意授權條款",
               404: "找不到這個 repo"}.get(exc.code, f"Hugging Face 回 {exc.code}")
        return 400, {"error": f"{repo}：{msg}"}
    except Exception as exc:  # noqa: BLE001
        return 502, {"error": f"連不到 Hugging Face：{str(exc)[:120]}"}
    return 200, {"repo": repo, "files": [{"path": x["path"], "size": (x.get("lfs") or {}).get("size") or x.get("size") or 0}
                                         for x in tree if x.get("type") == "file"]}


def sd_download(spec, token=""):
    spec, err = sd_check_spec(spec)
    if err:
        return 400, {"error": err}
    words = " ".join([spec["id"], spec["title"], spec.get("catalog") or ""]
                     + [p.get("local") or p.get("have") or f"{p['repo']} {p['path']}" for p in spec["parts"]])
    have = {x["ref"]: x for x in sd_files_list()} if any(p.get("have") for p in spec["parts"]) else {}
    trees = {}
    for p in spec["parts"]:
        if p.get("have"):
            hit = have.get(p["have"])
            if not hit or not hit["name"].lower().endswith(_sd_ext(p["role"])):
                return 400, {"error": f"這台沒有 {p['have'][:80]}，可能被刪掉了；請重新整理再選一次"}
            folder, file = p.pop("have").split("/", 1)
            p.update(size=hit["size"], folder=folder, file=file, **({"repo": hit["repo"], "path": hit["path"]} if hit["repo"] else {"local": file}))
            words += f" {hit['repo'] or ''} {file}"
            if p.get("local") and not sd_file_ok(os.path.join(sd_local_dir(), file)) and p["role"] not in SD_ROLE_EXT:
                return 400, {"error": f"{file} 的檔頭不是 GGUF 也不是 safetensors，引擎讀不了"}
            continue
        if p.get("local"):
            try:
                f = inside(sd_local_dir(), p["local"])
            except ValueError:
                return 400, {"error": "匯入的檔名不合法"}
            if not os.path.isfile(f):
                return 400, {"error": f"這台的匯入資料夾裡沒有 {p['local']}，請重新匯入"}
            p.update(size=os.path.getsize(f), folder="local", file=p["local"])
            continue
        if p["repo"] not in trees:
            code, t = hf_tree(p["repo"], token)
            if code != 200:
                return code, t
            trees[p["repo"]] = {f["path"]: f["size"] for f in t["files"]}
        size = trees[p["repo"]].get(p["path"])
        if not size:
            return 400, {"error": f"{p['repo']} 裡沒有 {p['path']}"}
        p.update(size=size, folder=_sd_folder(p["repo"]), file=_sd_file(p["path"]))
    cn = SD_CN_RX.search(words)
    spec["cn_origin"] = bool(cn)                       # 照樣下載，畫面標「中國來源・政府案不可用」
    reg = registry()
    root = sd_root(reg)
    os.makedirs(root, mode=0o700, exist_ok=True)
    need = sum(p["size"] for p in spec["parts"] if not _sd_have(root, p)) / GIB
    free = disk_free(root)[0]                  # Windows 沒有 os.statvfs
    if need + 10 >= free:
        return 400, {"error": f"磁碟不夠：還要下載 {need:.1f} GiB，存放區只剩 {free:.0f} GiB（另需保留 10 GiB）"}
    if any(j["state"] in ("running", "queued") for j in _DL.values()):
        return 409, {"error": "已經有一個下載在進行，一次只下載一個，避免把網路與磁碟塞滿"}
    with _SD_LOCK:
        rows = sd_manifest(reg)
        old = rows.get(spec["id"])
        rows[spec["id"]] = {k: spec[k] for k in ("title", "kind", "parts", "defaults", "desc", "quant", "catalog", "internal", "custom", "min_build")} | {
            "cn_origin": bool(cn), "created": (old or {}).get("created") or int(time.time()),
            "measured": (old or {}).get("measured") if old and old.get("parts") == spec["parts"] else None}
        _sd_save(rows, reg)
    todo = [[p["repo"], p["path"], p["folder"], p["file"]] for p in spec["parts"] if not p.get("local") and not _sd_have(root, p)]
    if not todo:
        return 200, {"ok": True, "id": None, "model": spec["id"], "need_gib": 0}
    with _DL_LOCK:
        if any(j["state"] in ("running", "queued") for j in _DL.values()):
            return 409, {"error": "已經有一個下載在進行，一次只下載一個，避免把網路與磁碟塞滿"}
        jid = secrets.token_hex(4)
        _DL[jid] = {"id": jid, "repo": todo[0][0], "stem": spec["quant"] or spec["title"],
                    "title": spec["title"], "folder": "sd", "files": todo, "sd_model": spec["id"], "sd_kind": spec["kind"], "dest": root,
                    "total": 0, "done": 0, "state": "queued", "created": int(time.time()), "error": None,
                    "_token": token, "_cancel": False}
    threading.Thread(target=_download_job, args=(jid, root), daemon=True).start()
    return 200, {"ok": True, "id": jid, "model": spec["id"], "need_gib": round(need, 1)}


def sd_delete(mid, keep_files=False):
    """刪一顆畫圖／影片模型。別顆也在用的檔（例：共用的 t5xxl）留著，只刪這顆獨用的。
    keep_files＝只從清單移除，檔案全部留著（自己匯入的檔重新上傳很久）。"""
    reg = registry()
    root = sd_root(reg)
    if any(j.get("model") == mid and j["state"] == "running" for j in sd_jobs_list()):
        return 409, {"error": "這顆正在產圖，等它產完或取消再刪"}
    if any(j.get("sd_model") == mid and j["state"] in ("running", "queued") for j in downloads_list()):
        return 409, {"error": "這顆正在下載，先取消下載再刪"}
    with _SD_LOCK:
        rows = sd_manifest(reg)
        m = rows.pop(mid, None)
        if not m:
            return 404, {"error": "沒有這顆"}
        keep = {(p["folder"], p["file"]) for o in rows.values() for p in o["parts"]}
        freed, removed = 0, []
        for p in m["parts"]:
            if keep_files or (p["folder"], p["file"]) in keep:
                continue
            for f in (_sd_path(root, p), _sd_path(root, p) + ".part"):
                if os.path.isfile(f):
                    freed += os.path.getsize(f)
                    os.remove(f)
                    removed.append(p["file"])
            d = inside(root, p["folder"])
            if os.path.isdir(d) and not os.listdir(d):
                os.rmdir(d)
        _sd_save(rows, reg)
    return 200, {"ok": True, "removed": removed, "freed_gib": round(freed / GIB, 1)}


def sd_need(m, w, h, frames=1, extra=0.0):
    """產這一件最多要多少記憶體（GiB）：所有權重（含這次疊的LoRA）＋計算緩衝。產過一次之後改用實測的最高用量（同尺寸以下直接用）。"""
    weights = sum(p["size"] for p in m["parts"]) / GIB + extra
    mp = w * h / 1e6 * (frames if m["kind"] == "video" else 1)
    est = weights + 1.0 + SD_COMPUTE[m["kind"]] * mp
    meas = m.get("measured") or {}
    if meas.get("peak_gib"):
        mp0 = meas["w"] * meas["h"] / 1e6 * (meas.get("frames") or 1)
        est = max(est, meas["peak_gib"] + max(0.0, mp - mp0) * SD_COMPUTE[m["kind"]])
    return round(est, 1), round(weights, 1)


def _is_ltx(m):
    """LTX 系列（Lightricks LTX-Video／LTX-2.x）：看擴散模型那個檔的來源與檔名。"""
    return any(p.get("role") == "diffusion" and "ltx" in f"{p.get('repo', '')}/{p.get('path', '')}".lower()
               for p in m.get("parts", []))


def sd_places(m, need, weights):
    """獨立顯示卡的三種擺法：[(名稱, 顯示卡要多少, 系統記憶體要多少)]，由快到慢。
    split＝文字編碼器留在系統記憶體，讀提示詞時才搬進卡；ram＝全部權重留在系統記憶體，輪到誰算才搬進卡。"""
    te = sum(x["size"] for x in m["parts"] if x.get("role") in SD_TE_ROLES) / GIB
    biggest = max(x["size"] for x in m["parts"]) / GIB
    out = [("gpu", need, SD_RAM_SELF)]
    if te:
        out.append(("split", max(need - te, te + 1.0), SD_RAM_SELF + te))
    return out + [("ram", biggest + need - weights, SD_RAM_SELF + weights)]


def sd_admit(m, w, h, frames=1, reg=None, hw=None, extra=0.0, place="auto"):
    """產圖前的准入：照三種記憶體架構，用「產圖時最壞剩多少」判斷。plan＝權重怎麼擺、用哪張卡。
    place：auto 由快到慢挑第一個放得下的；gpu 只用獨立顯示卡；split、ram 見 sd_places。"""
    reg = reg or registry()
    hw = hw if hw is not None else hardware()
    p = pools(reg, hw)
    mm, fl = p["memory_model"], p["floors"]
    need, weights = sd_need(m, w, h, frames, extra)
    reasons, warnings, detail, plan = [], [], {}, {"offload": False, "split": False, "gpu": None}
    tip = "先停掉一個模型、改小尺寸，或換小一級的量化"
    if place != "auto" and not (mm == "discrete" and p["gpus"]):
        reasons.append("這台沒有獨立顯示卡，不能選權重要放哪裡；請把「權重放哪裡」改回自動")
        place = "auto"
    if mm == "unified_single":
        free = p["unified"]["free_gib"]
        worst = round(free - need - SD_RAM_SELF, 1)
        detail["unified"] = {"free": free, "need": round(need + SD_RAM_SELF, 1), "worst": worst, "floor": fl["ram"]}
        plan["max_vram"] = free - fl["ram"] - SD_RAM_SELF
        lim = p["unified"].get("gpu_limit_gib")      # Apple Silicon：Metal 只准 GPU 用統一記憶體的一部分
        if lim:
            plan["max_vram"] = min(plan["max_vram"], lim)
            if need > lim:
                reasons.append(f"超過 GPU 能用的上限：產這一件要約 {need:.0f} GiB，這台 GPU 最多只能用 {lim:.0f} GiB"
                               + GPU_LIMIT_TIP)
        if worst < fl["ram"] and SOFT_FLOOR and worst >= HARD_MIN_GIB:
            warnings.append(soft_note(worst, fl["ram"]))
        elif worst < fl["ram"]:
            reasons.append(f"記憶體不夠：產這一件要約 {need + SD_RAM_SELF:.0f} GiB，現在只剩 {free:.0f} GiB，"
                           f"產的時候會剩 {worst} GiB（低於 {HARD_MIN_GIB if SOFT_FLOOR else fl['ram']} GiB）。"
                           + ("" if SOFT_FLOOR else "統一記憶體吃爆會把整台拖死；") + tip)
    else:
        rfree = p["ram"]["free_gib"]
        if mm == "discrete" and p["gpus"]:
            card = max(p["gpus"], key=lambda c: c["free_gib"])
            # Windows 的 AMD／Intel 走 Vulkan，沒辦法用環境變數綁卡（綁卡的對照只有 Linux 的 KFD）：只拿來算額度，不綁
            plan["gpu"] = str(card["id"]) if p.get("bindable", True) else None
            vfree, vfl = card["free_gib"], fl["vram"]
            ways = {n: (v, r) for n, v, r in sd_places(m, need, weights)}
            fits = [n for n, (v, r) in ways.items() if vfree - v >= vfl and rfree - r >= fl["ram"]]
            way = (fits[0] if fits else "gpu") if place == "auto" else place if place in ways else "ram"
            plan["split"], plan["offload"] = way == "split", way == "ram"
            vneed, rneed = ways[way]
            if place == "auto" and way == "split":
                warnings.append(f"卡 {card['id']} 放不下全部權重，文字編碼器改放系統記憶體，讀提示詞時才搬進顯示卡（開頭慢幾秒）")
            elif place == "auto" and way == "ram":
                warnings.append(f"卡 {card['id']} 放不下全部權重，改成權重放系統記憶體、輪流搬進顯示卡算（會慢一些）")
            if place == "gpu" and way not in fits:
                tip = "把「權重放哪裡」改成自動，" + tip
        elif mm == "discrete":
            vfree, vfl = None, 0
            vneed, rneed = need, SD_RAM_SELF + weights
        else:
            vfree, vfl = p["vram"]["free_gib"], fl["vram"]
            vneed, rneed = need, SD_RAM_SELF
        if vfree is not None:
            wv = round(vfree - vneed, 1)
            plan["max_vram"] = vfree - vfl
            detail["vram"] = {"free": vfree, "need": round(vneed, 1), "worst": wv, "floor": vfl}
            if wv < vfl:
                where = "GPU 那一塊" if mm == "unified_split" else f"卡 {plan['gpu']}" if plan["gpu"] else "顯示卡"
                reasons.append(f"{where}不夠：產這一件要約 {vneed:.0f} GiB，現在只剩 {vfree:.0f} GiB，"
                               f"產的時候會剩 {wv} GiB（低於 {vfl} GiB 底線）；{tip}")
        wr = round(rfree - rneed, 1)
        detail["ram"] = {"free": rfree, "need": round(rneed, 1), "worst": wr, "floor": fl["ram"]}
        if wr < fl["ram"] and SOFT_FLOOR and mm != "unified_split" and wr >= HARD_MIN_GIB:
            warnings.append(soft_note(wr, fl["ram"]))
        elif wr < fl["ram"]:
            extra = "，這台曾因為系統記憶體耗盡整台卡死" if mm == "unified_split" else ""
            reasons.append(f"系統記憶體不足：要約 {rneed:.0f} GiB，現在只剩 {rfree:.0f} GiB，"
                           f"產的時候會剩 {wr} GiB（低於 {fl['ram']} GiB 底線{extra}）")
    if plan.get("max_vram") is not None:
        plan["max_vram"] = max(1.0, math.floor(plan["max_vram"] * 10) / 10)
    # AMD 一律關 flash attention：在 gfx1151、ROCm 7.1.1 上開著，載入擴散模型時會以
    # 「ROCm error: unspecified launch failure」整個中止
    # NVIDIA 跑 LTX 也關：實測 2× RTX PRO 5000（sm_120、sd.cpp master-1053 編 sm_90）開著產出整段全白、聲音滿格，
    # 記錄卻沒有任何錯誤；關掉後畫面與聲音都正常（同機同參數 CPU 也正常，VAE 改用 CPU 仍全白，所以是擴散／文字編碼的
    # flash attention）。同一支執行檔的 FLUX 開著正常，只關 LTX；小尺寸實測關掉反而快（14.6 秒對 19.6 秒）
    ov = gpu_override()     # 偵測失敗時管理者手動指定 NVIDIA（Windows 常見），裝的也是 CUDA 版，一樣要關
    nv = (isinstance(ov, dict) and ov.get("vendor") == "nvidia") or (not isinstance(ov, dict) and has_nvidia())
    plan["fa_off"] = (not nv and bool(probe_amd_sysfs())) or (nv and _is_ltx(m))
    return {"allow": not reasons, "memory_model": mm, "need_gib": need, "weights_gib": weights,
            "measured": bool((m.get("measured") or {}).get("peak_gib")),
            "reasons": reasons, "warnings": warnings, "pools": detail, "plan": plan}


def sd_argv(exe, m, root, prm, out, plan):
    a = [exe] + (["-M", "vid_gen"] if m["kind"] == "video" else [])
    for p in m["parts"]:
        a += [SD_ROLES[p["role"]], _sd_path(root, p)]
    prompt = prm["prompt"]
    if prm.get("loras"):
        # sd.cpp從提示詞裡的<lora:名稱:強度>找--lora-model-dir底下的同名檔；名稱先前已比對過資料夾裡真的有
        prompt += "".join(f" <lora:{x['name']}:{x['weight']:g}>" for x in prm["loras"])
        a += ["--lora-model-dir", os.path.join(root, "lora")]
    a += ["-p", prompt, "-W", prm["width"], "-H", prm["height"], "--steps", prm["steps"],
          "--cfg-scale", prm["cfg"], "--sampling-method", prm["sampler"], "-s", prm["seed"], "-o", out]
    if prm.get("negative"):
        a += ["-n", prm["negative"]]
    if m["kind"] == "video":
        a += ["--video-frames", prm["frames"], "--fps", prm["fps"]]
    if prm.get("flow_shift"):
        a += ["--flow-shift", prm["flow_shift"]]
    if prm.get("model_args"):
        a += ["--model-args", prm["model_args"]]
    if prm.get("high_steps"):
        # Wan 2.2 A14B：sd-cli 只能另給高雜訊專家的步數，引導強度與取樣方法沿用主體；多給它不認得的參數會整個不跑
        a += ["--high-noise-steps", prm["high_steps"]]
    if prm.get("sigmas"):
        # 少步數的蒸餾模型要用它訓練時的雜訊排程；每種步數各有一組
        a += ["--sigmas", f"{prm['sigmas']}-{prm['steps']}" if prm.get("step_presets") else prm["sigmas"]]
    if prm.get("init") and prm.get("image") == "ref":
        # 改圖（Qwen-Image-Edit、FLUX.2 klein）與多圖參考（MiniMax-H3 Ref2VA）：圖片當參考，不是起始畫面；
        # 一次多張就重複給-r，第一張決定構圖
        for f in [prm["init"]] + list(prm.get("refs") or []):
            a += ["-r", f]
    elif prm.get("init"):
        # 畫圖：參考圖重繪（strength 越大改越多）；影片：當第一格畫面，接著往下演（LTX、Wan、H3 的圖生影片）
        a += ["-i", prm["init"]] + (["--strength", prm["strength"]] if m["kind"] == "image" else [])
        if prm.get("end"):
            a += ["--end-img", prm["end"]]       # 首尾幀：從第一格變到這一格
    for flag, key in (("--ref-video", "ref_videos"), ("--ref-audio", "ref_audios")):
        for f in prm.get(key) or []:
            a += [flag, f]
    if m["kind"] == "image" and (prm.get("count") or 1) > 1:
        a += ["-b", prm["count"]]              # 一次多張：sd-cli 存成 <檔名>_<序號>.png
    if plan.get("offload"):
        a.append("--offload-to-cpu")
    elif plan.get("split"):
        a += ["--params-backend", "te=cpu"]
    # sd-cli 會自己依剩餘量把權重分到顯示卡／系統記憶體；給它上限＝准入算出來的額度，它自己也不會越過底線
    if plan.get("max_vram"):
        a += ["--max-vram", plan["max_vram"]]
    if plan.get("fa_off"):
        a += ["--flash-attn", "off"]
    # VAE 解碼是產圖時記憶體最高的一刻：大尺寸或影片一律分塊解碼，最高用量少很多，畫質一樣
    if prm["width"] * prm["height"] * (prm.get("frames") or 1) > 1024 * 1024:
        a.append("--vae-tiling")
    return [str(x) for x in a]


def parse_sd_progress(text, steps):
    """sd-cli 的進度列：|=====>   | 3/20 - 1.25s/it。載入權重也有同樣的進度列，只認總數等於步數的那幾行。"""
    hit = [x for x in SD_PROGRESS_RX.findall(text) if int(x[1]) == steps]
    if not hit:
        return None
    n, total, v, unit = hit[-1]
    spi = float(v) if unit == "s/it" else (1 / float(v) if float(v) else None)
    return {"step": int(n), "total": int(total), "s_per_it": round(spi, 2) if spi else None}


def _sd_jobs_save():
    with _GEN_LOCK:
        rows = [{k: v for k, v in j.items() if not k.startswith("_")} for j in _GEN["jobs"]]
    save_json(SD_JOBS_FILE, rows)


def sd_jobs_list():
    with _GEN_LOCK:
        if _GEN["jobs"] is None:
            rows = load_json(SD_JOBS_FILE, []) or []
            for j in rows:
                if j.get("state") == "running":
                    j.update(state="interrupted", error="代理重啟過，這件沒產完")
            _GEN["jobs"] = rows
        return [{k: v for k, v in j.items() if not k.startswith("_")} for j in _GEN["jobs"]]


def _gen_sample():
    """看門狗用的取樣：系統記憶體剩多少（/proc/meminfo）＋各卡顯存已用（NVIDIA 用 nvidia-smi，AMD 讀 sysfs，都很便宜）。"""
    g = probe_gpus()
    return ram_pool()["free_gib"], {str(x["id"]): (x.get("vram_used") or 0) / GIB for x in g}


def _stage(j, name, now=None):
    """換到下一個階段：上一段花了幾秒記進 stages；同名的（一次多張時解碼會回頭）累加在一起。"""
    now = now or time.time()
    cur = j.get("_stage")
    if cur and cur[0] == name:
        return
    if cur:
        rows = [dict(x) for x in j.get("stages") or []]
        hit = next((x for x in rows if x["stage"] == cur[0]), None)
        if hit is None:
            rows.append(hit := {"stage": cur[0], "secs": 0.0})
        hit["secs"] = round(hit["secs"] + now - cur[1], 1)
        j["stages"] = rows
    j["_stage"] = (name, now)
    j.update(phase=name, stage_at=int(now))


def _gen_fail(j, msg, started):
    j.update(state="cancelled" if j["_cancel"] else "failed", error="已取消" if j["_cancel"] else msg[:400],
             secs=round(time.time() - started, 1), ended=int(time.time()))
    _sd_jobs_save()


def _gen_run(j, argv, env, mm, fl, prep=()):
    log = _sd_log(j["id"])
    r0, g0 = _gen_sample()
    peak_r = peak_g = 0.0
    killed = None
    started = time.time()
    for src, dst, args in prep:
        _stage(j, "準備參考素材中", started)
        err = ffmpeg_run(["-t", str(SD_REF_SECS), "-i", src, *args, dst], stop=lambda: j["_cancel"])
        if err or j["_cancel"]:
            return _gen_fail(j, f"參考素材讀不出來：{err}", started)
    _stage(j, "載入模型中")
    with open(log, "w", encoding="utf-8") as fh:
        try:
            kw = ({"creationflags": 0x08000000 | 0x00000200} if OS == "windows"     # 不開視窗＋自己一個行程群組
                  else {"start_new_session": True})
            win_crt_fill(os.path.dirname(str(argv[0])))
            proc = subprocess.Popen(own_scope(argv), stdout=fh, stderr=subprocess.STDOUT, env={**os.environ, **env}, **kw)
        except OSError as ex:                  # 執行檔被刪掉、沒有執行權限：不能讓這件一直停在「產生中」擋住後面
            j.update(state="failed", error=f"sd-cli啟動失敗：{explain_oserror(ex)}"[:400], ended=int(time.time()))
            _sd_jobs_save()
            return
        with _GEN_LOCK:
            _GEN["proc"] = proc
        # Windows：typeperf 一次要兩秒，放背景一直讀，不拖慢下面每秒一次的看門狗
        gpu_proc = {"peak": 0.0}

        def watch_gpu():
            while proc.poll() is None:
                gpu_proc["peak"] = max(gpu_proc["peak"], win_gpu_proc_gib(proc.pid))
        if OS == "windows":
            threading.Thread(target=watch_gpu, daemon=True).start()
        last_save = 0
        while proc.poll() is None:
            time.sleep(1)
            rf, g = _gen_sample()
            peak_r = max(peak_r, r0 - rf)
            peak_g = max(peak_g, max((g.get(k, 0) - g0.get(k, 0) for k in g), default=0.0))
            # 看門狗：系統記憶體跌破底線就中止。統一記憶體機（兩種）系統這塊被吃光整台會卡死；獨立顯卡機也一樣會拖垮系統
            # Windows／macOS 不會整台卡死（改用硬碟分頁）：只在剩不到硬下限時才中止
            if rf < (HARD_MIN_GIB if SOFT_FLOOR else fl["ram"]) and not killed:
                killed = (f"產的時候系統記憶體只剩 {rf:.1f} GiB，已中止，避免整台被拖死。"
                          "請改小尺寸、換小一級的量化，或先停掉一個模型")
            if j["_cancel"] and not killed:
                killed = "已取消"
            if killed:
                kill_tree(proc.pid)
            text = tail_text(log, 1 << 20)
            pr = parse_sd_progress(text, j["steps"])
            if pr:
                j.update(pr)
                if (j.get("count") or 1) > 1:
                    j["img"] = min(text.count("vae_decode completed") + 1, j["count"])
                done = pr["step"] >= pr["total"] and text.rfind("vae_decode completed") < text.rfind("sample completed")
                _stage(j, ("解碼中" if j["kind"] == "image" else "解碼與編碼影片中") if done else "產生中")
            if time.time() - last_save > 5:
                _sd_jobs_save()
                last_save = time.time()
        rc = proc.returncode
    with _GEN_LOCK:
        _GEN["proc"] = None
    j["secs"] = round(time.time() - started, 1)
    j["ended"] = int(time.time())
    out = os.path.join(GEN_DIR, j["out"])
    if (j.get("count") or 1) > 1:
        stem = j["out"].rsplit(".", 1)[0]
        hits = sorted((f for f in os.listdir(GEN_DIR) if re.fullmatch(re.escape(stem) + r"_\d+\.png", f)),
                      key=lambda f: int(f.rsplit("_", 1)[1].split(".")[0]))
        if hits:
            j["outs"] = hits
            out = os.path.join(GEN_DIR, hits[0])
    if killed:
        j.update(state="cancelled" if killed == "已取消" else "failed", error=killed)
    elif rc != 0 or not os.path.isfile(out) or not os.path.getsize(out):
        tail = [x for x in tail_lines(log, 12) if x.strip()]
        hint = win_exit_hint(rc)
        j.update(state="failed", error=f"sd-cli 結束碼 {rc}：" + (hint or (tail[-1][-240:] if tail else "沒有輸出")))
    else:
        # 內顯切給GPU的那塊不夠時（筆電常只切幾百MB），其餘放在系統記憶體：兩邊都算，取大的
        peak = max(peak_r if mm == "unified_single" else max(peak_g, peak_r) if mm == "unified_split" else peak_g, gpu_proc["peak"])
        _stage(j, "檢查產出中")           # 檢查完才改 done：網頁看到 done 就停止輪詢，要一起拿到 suspect
        bad = sd_output_check(j)
        if bad:
            j["suspect"] = bad
            print(f"產出 {j['id']}（{j['model']}）看起來是壞的：{'；'.join(bad)}", flush=True)
        _stage(j, "完成")
        j.update(state="done", peak_gib=round(peak, 1),
                 bytes=sum(os.path.getsize(os.path.join(GEN_DIR, f)) for f in sd_outs(j) if os.path.isfile(os.path.join(GEN_DIR, f))))
        # 實測最高用量寫回這顆模型：下次准入改用實測值（取比估算大的那個，不會因為實測偏小就放寬）
        with _SD_LOCK:
            rows = sd_manifest()
            if j["model"] in rows and peak > 0:
                rows[j["model"]]["measured"] = {"peak_gib": round(peak, 1), "w": j["width"], "h": j["height"],
                                                "frames": j.get("frames") or 1, "steps": j["steps"],
                                                "secs": j["secs"], "s_per_it": j.get("s_per_it"), "at": j["ended"]}
                _sd_save(rows)
    _sd_jobs_save()
    if j["state"] == "done" and j["kind"] == "image":
        for i in range(len(sd_outs(j))):
            sd_thumb(j["id"], i)


def tail_text(path, n=8192):
    """記錄檔最後 n 個位元組（進度列用 \\r 覆寫同一行，所以不能照行讀）。"""
    try:
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - n))
            return fh.read().decode("utf-8", "replace")
    except OSError:
        return ""


SD_INIT_MAX = 4 << 20
SD_INIT_MAGIC = ((b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpg"), (b"RIFF", "webp"))


def sd_init_image(raw):
    """參考圖／第一格畫面：瀏覽器送 data URL 或 base64。只收 PNG、JPEG、WebP（看檔頭，不信副檔名），最大 4 MB。
    回 (位元組, 副檔名)；沒給回 (None, None)；不合法丟 ValueError。"""
    if raw in (None, ""):
        return None, None
    if not isinstance(raw, str):
        raise ValueError("參考圖格式不對")
    b64 = raw.split(",", 1)[1] if raw.startswith("data:") else raw
    if len(b64) > SD_INIT_MAX * 4 // 3 + 8:
        raise ValueError("參考圖最大 4 MB")
    try:
        data = base64.b64decode(b64, validate=True)
    except (ValueError, TypeError):
        raise ValueError("參考圖不是有效的 base64") from None
    ext = next((e for magic, e in SD_INIT_MAGIC if data.startswith(magic) and (e != "webp" or data[8:12] == b"WEBP")), None)
    if not ext or len(data) > SD_INIT_MAX:
        raise ValueError("參考圖只收 PNG、JPEG、WebP，最大 4 MB")
    return data, ext


def sd_outs(j):
    """這件的產出檔：一次多張時是 <id>_<序號>.png，單張是 <id>.png，影片是 <id>.webm。"""
    if j.get("outs"):
        return list(j["outs"])
    return [j["out"]] if j.get("out") else []


# ---- 產出檔有沒有壞：引擎在某些卡上會「算壞但不報錯」（LTX 在 NVIDIA 開 flash attention 產出全白、聲音滿格），
# 只看結束碼會照樣說產好了。只用標準函式庫讀：PNG 自己解，sd-cli 的 webm 是 VP8 每格都是關鍵格＋PCM 聲音，讀容器就夠
SD_FLAT_STD = 3.0         # 亮度標準差低於這個＝整張幾乎同一個顏色
SD_FLAT_BPMB = 1.0        # VP8 關鍵格每個 16×16 區塊不到 1 位元組＝整格同一個顏色（全白實測 0.48，正常畫面約 37）
SD_LOUD_DB = -3.0         # 聲音平均音量高於這個＝整段推到滿格（滿格雜訊實測 0 dB，正常約 -25～-45 dB）


def _png_decode(d):
    """解PNG的掃描線：回 (寬, 高, 色彩型態, 每像素位元組, 逐列還原好的bytearray產生器)。
    只解8位元、無交錯的格式（sd-cli寫的就是這種），其他或殘缺的檔回None。"""
    if d[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    i, idat, hdr = 8, [], None
    while i + 8 <= len(d):
        n, t = int.from_bytes(d[i:i + 4], "big"), d[i + 4:i + 8]
        if t == b"IHDR":
            hdr = struct.unpack(">IIBBBBB", d[i + 8:i + 21])
        elif t == b"IDAT":
            idat.append(d[i + 8:i + 8 + n])
        elif t == b"IEND":
            break
        i += 12 + n
    if not hdr or hdr[2] != 8 or hdr[3] not in (0, 2, 4, 6) or hdr[6]:
        return None
    w, h, ct = hdr[0], hdr[1], hdr[3]
    bpp = {0: 1, 2: 3, 4: 2, 6: 4}[ct]
    raw, st = zlib.decompress(b"".join(idat)), w * bpp
    if len(raw) < h * (st + 1):                          # 掃描線比宣告的高度少：殘缺的檔，不判
        return None

    def rows():
        prev = bytearray(st)
        for y in range(h):
            f, row = raw[y * (st + 1)], bytearray(raw[y * (st + 1) + 1:(y + 1) * (st + 1)])
            for x in range(st) if f else ():
                a = row[x - bpp] if x >= bpp else 0
                b = prev[x]
                if f == 1:
                    row[x] = (row[x] + a) & 255
                elif f == 2:
                    row[x] = (row[x] + b) & 255
                elif f == 3:
                    row[x] = (row[x] + ((a + b) >> 1)) & 255
                elif f == 4:
                    c = prev[x - bpp] if x >= bpp else 0
                    p = a + b - c
                    pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                    row[x] = (row[x] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 255
            prev = row
            yield row
    return w, h, ct, bpp, rows()


def png_stats(path):
    """PNG的亮度平均與標準差（0～255，不算透明度）；看不懂的格式回None。"""
    with open(path, "rb") as fh:
        dec = _png_decode(fh.read())
    if not dec:
        return None
    _w, _h, ct, bpp, rows = dec
    col = 1 if ct in (0, 4) else 3                       # 灰階看1個通道，彩色看RGB
    tot, sq, cnt = 0, 0, 0
    for y, row in enumerate(rows):
        if y % 4:                                       # 每4列抽1列就夠判斷單色，省一半以上時間
            continue
        for x in range(0, len(row), bpp * 4):
            v = sum(row[x:x + col]) / col
            tot += v
            sq += v * v
            cnt += 1
    if not cnt:
        return None
    m = tot / cnt
    return m, math.sqrt(max(0.0, sq / cnt - m * m))


def _png_chunk(t, data):
    return len(data).to_bytes(4, "big") + t + data + (zlib.crc32(t + data) & 0xFFFFFFFF).to_bytes(4, "big")


SD_THUMB_SIDE = 384      # 作品牆縮圖的長邊；高解析度螢幕上一格約190 CSS像素，兩倍剛好清楚


def png_thumb(src, dst, side=SD_THUMB_SIDE):
    """把PNG縮成長邊side的小圖（最近鄰取樣，保留原比例與透明度）存到dst。看不懂的格式回False。
    作品牆一次十幾張，直接送原圖每批要傳幾十MB；只用標準函式庫，因為代理不能多裝影像套件。"""
    with open(src, "rb") as fh:
        dec = _png_decode(fh.read())
    if not dec:
        return False
    w, h, ct, bpp, rows = dec
    k = max(w, h) / side if max(w, h) > side else 1.0
    tw, th = max(1, round(w / k)), max(1, round(h / k))
    xs = [min(w - 1, int(x * k)) * bpp for x in range(tw)]
    want = {}
    for ty in range(th):
        want.setdefault(min(h - 1, int(ty * k)), []).append(ty)
    alpha = ct in (4, 6)
    out_ct, out_bpp = (6, 4) if alpha else (2, 3)
    lines = [b""] * th
    for y, row in enumerate(rows):
        if y not in want:
            continue
        line = bytearray(1 + tw * out_bpp)               # 第一個位元組是掃描線濾鏡0（不濾）
        for tx, sx in enumerate(xs):
            px = row[sx:sx + bpp]
            if ct in (0, 4):
                px = bytes((px[0], px[0], px[0])) + px[1:]
            line[1 + tx * out_bpp:1 + (tx + 1) * out_bpp] = px
        for ty in want[y]:
            lines[ty] = bytes(line)
    png = (b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", tw, th, 8, out_ct, 0, 0, 0))
           + _png_chunk(b"IDAT", zlib.compress(b"".join(lines), 6)) + _png_chunk(b"IEND", b""))
    tmp = f"{dst}.{secrets.token_hex(3)}.tmp"            # 網頁同時要同一張時兩邊各寫各的，最後換名，不會讀到半張
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(png)
    os.replace(tmp, dst)
    return True


def _ebml_num(fh):
    """從檔案讀一個 EBML 可變長度數字：回 (值, 長度, 是不是「長度未知」)。讀到檔尾回 None。"""
    b = fh.read(1)
    if not b:
        return None
    first, n = b[0], 1
    while n <= 8 and not first & (0x80 >> (n - 1)):
        n += 1
    if n > 8:
        raise ValueError("EBML 長度錯誤")
    rest = fh.read(n - 1)
    if len(rest) != n - 1:
        raise ValueError("EBML 被截斷")
    v = first & (0xFF >> n)
    for c in rest:
        v = (v << 8) | c
    return v, n, v == (1 << (7 * n)) - 1


def webm_stats(path):
    """sd-cli 寫的 webm：回 {"key_sizes": [每個 VP8 關鍵格的位元組], "w", "h", "pcm_db": PCM 16 位元的平均音量（沒有聲音是 None）}。
    邊讀邊算，不把整支影片讀進記憶體（代理服務限 256 MB）。看不懂回 None。"""
    tracks, sizes, wh, cur = {}, [], [0, 0], {}
    acc = {"sq": 0, "n": 0, "odd": b""}

    def walk(fh, end):
        nonlocal cur
        while fh.tell() < end:
            r = _ebml_num(fh)
            if r is None:
                return
            eid = r[0] | (1 << (7 * r[1]))                # 還原成規格寫的 ID（含長度標記位元）
            sr = _ebml_num(fh)
            if sr is None:
                raise ValueError("EBML 被截斷")
            body = fh.tell()
            stop = end if sr[2] else min(end, body + sr[0])   # 長度未知＝到父層結尾
            if eid in (0x18538067, 0x1F43B675, 0x1654AE6B, 0xA0, 0xE0):   # Segment、Cluster、Tracks、BlockGroup、Video：往下讀
                walk(fh, stop)
            elif eid == 0xAE:                                             # TrackEntry
                cur = {}
                walk(fh, stop)
                if "num" in cur:
                    tracks[cur["num"]] = cur.get("codec", "")
            elif eid in (0xD7, 0x86, 0xB0, 0xBA) and stop - body <= 64:
                v = fh.read(stop - body)
                if eid == 0x86:
                    cur["codec"] = v.decode("ascii", "replace")
                else:
                    x = int.from_bytes(v, "big")
                    if eid == 0xD7:
                        cur["num"] = x
                    else:
                        wh[eid == 0xBA] = x
            elif eid in (0xA3, 0xA1):                                     # SimpleBlock／Block
                tn = _ebml_num(fh)
                hdr = fh.read(3)
                if tn is None or len(hdr) < 3 or hdr[2] & 0x06:           # 有分段打包（lacing）：sd-cli 不會這樣寫，不判
                    raise ValueError("lacing")
                left = stop - fh.tell()
                codec = tracks.get(tn[0], "")
                if codec == "V_VP8" and left > 0:
                    if not fh.read(1)[0] & 1:                             # VP8 標頭第 0 位元是 0＝關鍵格
                        sizes.append(left)
                elif codec == "A_PCM/INT/LIT":
                    while left > 0:
                        chunk = acc["odd"] + fh.read(min(left, 1 << 20))
                        left -= len(chunk) - len(acc["odd"])
                        if len(chunk) == len(acc["odd"]):
                            raise ValueError("PCM 被截斷")
                        cut = len(chunk) // 2 * 2
                        a = array("h")
                        a.frombytes(chunk[:cut])
                        if sys.byteorder == "big":
                            a.byteswap()
                        acc["sq"] += sum(x * x for x in a)
                        acc["n"] += len(a)
                        acc["odd"] = chunk[cut:]
            fh.seek(stop)

    try:
        with open(path, "rb") as fh:
            if fh.read(4) != b"\x1a\x45\xdf\xa3":
                return None
            fh.seek(0, 2)
            size = fh.tell()
            fh.seek(0)
            walk(fh, size)
    except (ValueError, IndexError):
        return None
    db = None
    if acc["n"]:
        ms = acc["sq"] / acc["n"]
        db = 10 * math.log10(ms / 32768 ** 2) if ms else float("-inf")
    return {"key_sizes": sizes, "w": wh[0], "h": wh[1], "pcm_db": db}


def sd_output_check(j):
    """產好的東西是不是壞的：回找到的問題（每項一句，網頁逐行顯示、逐句翻譯），正常或看不懂就回 None（寧可漏判也不誤判）。"""
    probs = []
    try:
        for i, f in enumerate(sd_outs(j)):
            path = os.path.join(GEN_DIR, f)
            if f.endswith(".png"):
                st = png_stats(path)
                if st and st[1] < SD_FLAT_STD:
                    who = f"第 {i + 1} 張" if len(sd_outs(j)) > 1 else "整張"
                    probs.append(f"{who}幾乎是同一個顏色（亮度 {st[0]:.0f}）")
            elif f.endswith(".webm"):
                st = webm_stats(path)
                if not st:
                    continue
                mbs = max(1, ((st["w"] or j["width"]) + 15) // 16 * (((st["h"] or j["height"]) + 15) // 16))
                if st["key_sizes"] and max(st["key_sizes"]) / mbs < SD_FLAT_BPMB:
                    probs.append("畫面整段幾乎是同一個顏色")
                db = st["pcm_db"]
                if db is not None and db > SD_LOUD_DB:
                    probs.append(f"聲音整段推到滿格（平均 {round(db, 1) or 0.0:.1f} dB）")
    except (OSError, ValueError, IndexError, zlib.error, struct.error) as ex:  # 讀檔失敗、檔案殘缺：不標，也不影響這件「產好了」
        print(f"產出檢查略過 {j.get('id')}：{ex}", flush=True)
        return None
    return probs or None


def sd_generate(body):
    reg = registry()
    m = sd_manifest(reg).get(str(body.get("model") or ""))
    if not m:
        return 404, {"error": "沒有這顆畫圖／影片模型"}
    root = sd_root(reg)
    if not all(_sd_have(root, p) for p in m["parts"]):
        return 409, {"error": "這顆還沒下載完整，到「推薦模型」按下載把缺的檔補齊"}
    exe = sd_cli_exe(reg)
    if not exe:
        return 409, {"error": "這台還沒安裝 stable-diffusion.cpp，先按「安裝畫圖引擎」"}
    build = sd_cli_build(exe)
    if sd_engine_old(m.get("min_build"), build):
        return 409, {"error": f"這顆要畫圖引擎master-{m['min_build']}以上才讀得懂，這台裝的是master-{build}；"
                              "請管理員到「模型 › 推理引擎」按「更新畫圖引擎」"}
    for p in m["parts"]:
        if p["role"] in ("model", "diffusion", "high_noise") and p["file"].lower().endswith(".gguf"):
            try:
                sd_gguf_unfold(_sd_path(root, p))
            except (OSError, ValueError, struct.error) as ex:
                return 409, {"error": f"{p['file']}：{ex}"}
    try:
        prm = sd_check_defaults({**m["defaults"], **SD_LATER.get(m.get("catalog"), {}), **{k: body[k] for k in ("width", "height", "steps", "cfg", "sampler", "frames", "fps")
                                                    if body.get(k) not in (None, "")}}, m["kind"])
        prm["prompt"] = _clean_text(body.get("prompt"), 2000, "提示詞", multiline=True)
        prm["negative"] = _clean_text(body.get("negative"), 1000, "不要出現的內容", multiline=True)
        seed = int(body.get("seed") if body.get("seed") not in (None, "") else -1)
        count = int(body.get("count") or 1)
        strength = float(body.get("strength") if body.get("strength") not in (None, "") else 0.75)
        place = str(body.get("place") or "auto")
        if place not in SD_PLACES:
            raise ValueError("「權重放哪裡」的選項不對")
        init, init_ext = sd_init_image(body.get("init_image"))
        end, end_ext = sd_init_image(body.get("end_image"))
        refs_max = SD_VREFS_MAX["image"] if m["kind"] == "video" else SD_REFS_MAX
        raw_refs = body.get("ref_images") or []
        if not isinstance(raw_refs, list) or len(raw_refs) > refs_max:
            raise ValueError(f"參考圖最多 {refs_max} 張")
        refs = [sd_init_image(x) for x in raw_refs if x]
        av = sd_ref_media(body, prm)
        loras = sd_pick_loras(body.get("loras"), reg)
    except (TypeError, ValueError) as ex:
        return 400, {"error": str(ex) if str(ex) else "種子、張數、重繪強度要是數字"}
    if refs and prm.get("image") != "ref":
        return 400, {"error": "這顆模型只用一張參考圖；能同時參考多張的是標「能改圖」「只能改圖」的畫圖模型與多圖參考影片"}
    if init is None and refs:
        (init, init_ext), refs = refs[0], refs[1:]
    if len(refs) + (init is not None) > refs_max:
        return 400, {"error": f"參考圖最多 {refs_max} 張"}
    if end is not None and (m["kind"] != "video" or prm.get("image") == "ref"):
        return 400, {"error": "只有圖生影片的模型能給最後一格畫面"}
    if end is not None and init is None:
        return 400, {"error": "首尾幀要先給第一格畫面，才知道要從哪裡變到最後一格"}
    if av and len(refs) + (init is not None) + len(av) > SD_VREFS_ALL:
        return 400, {"error": f"參考圖、影片、聲音加起來最多 {SD_VREFS_ALL} 個"}
    if av and init is None and not any(x["kind"] == "video" for x in av):
        return 400, {"error": "參考聲音要搭配至少一張參考圖或一段參考影片"}
    if prm.get("needs_image") and init is None and not av:
        return 400, {"error": "這顆要先上傳一張圖片（圖生影片／改圖的模型）"}
    if m["kind"] == "image":
        if not 1 <= count <= SD_COUNT_MAX:
            return 400, {"error": f"一次可以產1～{SD_COUNT_MAX} 張"}
        prm["count"] = count
        if init is not None and prm.get("image") != "ref":
            if not 0.05 <= strength <= 1.0:
                return 400, {"error": "重繪強度要在 0.05～1 之間（越大改越多）"}
            prm["strength"] = round(strength, 2)
    if not prm["prompt"]:
        return 400, {"error": "要寫提示詞"}
    if not -1 <= seed < 2 ** 31:
        return 400, {"error": "種子要在 0～2147483647 之間（-1＝隨機）"}
    prm["seed"] = seed if seed >= 0 else secrets.randbelow(2 ** 31)
    sd_jobs_list()
    with _GEN_LOCK:
        if _GEN["proc"] is not None or any(j["state"] == "running" for j in _GEN["jobs"]):
            return 409, {"error": "一次只產一件：前一件還在產，等它完成或取消", "busy": True}
    # 參考影片也要過一遍模型，跟產出的影格一樣占計算緩衝
    frames = (prm.get("frames") or 1) + (len(refs) if prm.get("image") == "ref" else 0) + sum(x["frames"] for x in av)
    verdict = sd_admit(m, prm["width"], prm["height"], frames, reg, extra=sum(x["size_gib"] for x in loras), place=place)
    if not verdict["allow"]:
        return 409, {"error": "擋下來了", "admit": verdict}
    os.makedirs(GEN_DIR, mode=0o700, exist_ok=True)
    jid = secrets.token_hex(4)
    out = f"{jid}.{'webm' if m['kind'] == 'video' else 'png'}"

    def keep(data, tag, ext):
        # 副檔名查固定表換成常數、路徑再驗一次仍在產出資料夾裡，檔名才不會受請求內容左右
        ext = {"png": "png", "jpg": "jpg", "webp": "webp"}[ext]
        root = os.path.realpath(GEN_DIR)
        path = os.path.realpath(os.path.join(root, f"{jid}-{tag}.{ext}"))
        if not path.startswith(root + os.sep):
            raise ValueError("參考圖檔名不對")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        return path
    if init is not None:
        prm["init"] = keep(init, "init", init_ext)
    if end is not None:
        prm["end"] = keep(end, "end", end_ext)
    if refs:
        prm["refs"] = [keep(data, f"ref{k}", ext) for k, (data, ext) in enumerate(refs)]
    prep = []
    for kind, key in (("video", "ref_videos"), ("audio", "ref_audios")):
        for k, x in enumerate(x for x in av if x["kind"] == kind):
            dst = os.path.join(GEN_DIR, f"{jid}-r{kind[0]}{k}.{'avi' if kind == 'video' else 'wav'}")
            prep.append((x["file"], dst, SD_REF_ARGS[kind]))
            prm.setdefault(key, []).append(dst)
    if loras:
        prm["loras"] = [{"name": x["name"], "weight": x["weight"]} for x in loras]
    argv = sd_argv(exe, m, root, prm, os.path.join(GEN_DIR, out), verdict["plan"])
    # 工作紀錄只記檔名，不記這台的路徑
    for k in ("init", "end"):
        if prm.get(k):
            prm[k] = os.path.basename(prm[k])
    for k in ("refs", "ref_videos", "ref_audios"):
        if prm.get(k):
            prm[k] = [os.path.basename(x) for x in prm[k]]
    env = visible_env([verdict["plan"]["gpu"]]) if verdict["plan"]["gpu"] is not None else {}
    j = {"id": jid, "model": body["model"], "title": m["title"], "kind": m["kind"], **prm, "out": out,
         "state": "running", "phase": "載入模型中", "step": 0, "total": prm["steps"], "s_per_it": None,
         "created": int(time.time()), "need_gib": verdict["need_gib"], "offload": verdict["plan"]["offload"],
         "split": verdict["plan"]["split"], "place": place,
         "warnings": verdict["warnings"], "error": None, "_cancel": False,
         "by": str(body.get("by") or "")[:64]}          # 主控台帶來的帳號：產出清單只給本人與管理員看
    with _GEN_LOCK:
        if _GEN["proc"] is not None or any(x["state"] == "running" for x in _GEN["jobs"]):
            return 409, {"error": "一次只產一件：前一件還在產，等它完成或取消", "busy": True}
        _GEN["jobs"].insert(0, j)
        _sd_trim_locked()
    _sd_jobs_save()
    p = pools(reg, hardware())
    threading.Thread(target=_gen_run, args=(j, argv, env, p["memory_model"], p["floors"], prep), daemon=True).start()
    return 200, {"ok": True, "id": jid, "admit": verdict}


def _sd_trim_locked():
    """超過保留件數的舊作品連檔案一起刪（呼叫時要拿著 _GEN_LOCK）。使用者自己放進資料夾的檔不算、也不刪。"""
    old = [x for x in _GEN["jobs"] if not x.get("imported")][SD_KEEP:]
    for x in old:
        _sd_files_rm(x)
    gone = {x["id"] for x in old}
    _GEN["jobs"][:] = [x for x in _GEN["jobs"] if x["id"] not in gone]


# ---- 作品資料夾裡多出來的檔案：使用者自己拖進去的圖片與影片，也出現在作品牆
SD_OWN_RX = re.compile(r"[0-9a-f]{8}[-_.]")              # 引擎與代理自己寫的檔名
SD_MIME = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp",
           "webm": "video/webm", "mp4": "video/mp4"}
SD_DROP_MAX = 300


def sd_mime(name):
    return SD_MIME.get(name.rsplit(".", 1)[-1].lower(), "application/octet-stream")


def sd_drop_ok(path):
    """檔頭跟副檔名對得上才收。回 "image"、"video" 或 None。"""
    try:
        with open(path, "rb") as fh:
            head = fh.read(64)
    except OSError:
        return None
    _ext, kind = lip_sniff(head, "media")
    return kind if kind and sd_mime(path).startswith(kind) else None


def sd_gen_scan():
    """比對作品資料夾與清單：多出來的補一筆、檔案已經被拿走的拿掉。大小連兩次一樣才收，免得讀到複製一半的檔。"""
    now = time.time()
    jobs = sd_jobs_list()
    with _GEN_LOCK:
        if now - _GEN["scan"] < 3:
            return
        _GEN["scan"] = now
        seen = _GEN.get("seen") or {}
    known = {f for j in jobs for f in sd_outs(j)}
    sizes, add = {}, []
    try:
        entries = sorted(os.scandir(GEN_DIR), key=lambda e: e.name)
    except OSError:
        return
    for e in entries:
        if e.name.startswith(".") or e.name in known or SD_OWN_RX.match(e.name) \
                or e.name.rsplit(".", 1)[-1].lower() not in SD_MIME or not e.is_file(follow_symlinks=False):
            continue
        sizes[e.name] = e.stat().st_size
        if sizes[e.name] and seen.get(e.name) == sizes[e.name]:
            kind = sd_drop_ok(e.path)
            if kind:
                add.append((e.name, kind, sizes[e.name]))
    present = {e.name for e in entries}
    with _GEN_LOCK:
        _GEN["seen"] = sizes
        rows = _GEN["jobs"]
        keep = [j for j in rows if not j.get("imported") or j["out"] in present]
        room = SD_DROP_MAX - sum(1 for j in keep if j.get("imported"))
        for name, kind, size in add[:max(0, room)]:
            keep.insert(0, {"id": secrets.token_hex(4), "model": "", "title": "放進作品資料夾的檔案", "kind": kind, "imported": True,
                            "out": name, "state": "done", "phase": "完成", "prompt": os.path.splitext(name)[0][:200], "created": int(now),
                            "bytes": size, "by": "", "error": None, "warnings": []})
        changed = len(keep) != len(rows) or bool(add)
        rows[:] = keep
    if changed:
        _sd_jobs_save()


def _sd_log(jid):
    return engine_file("sd", f"-{jid}.log")


def _sd_thumb_name(jid, i):
    return f"{jid}-t{i}.png"


def _sd_files_rm(j):
    files = (sd_outs(j) + [j[k] for k in ("init", "end", "media", "audio") if j.get(k)]
             + [f for k in ("refs", "ref_videos", "ref_audios") for f in j.get(k) or []]
             + [_sd_thumb_name(j["id"], i) for i in range(SD_COUNT_MAX)] + [f"{j['id']}-v.mp4"])
    for f in [os.path.join(GEN_DIR, x) for x in files] + [_sd_log(j["id"])]:
        if os.path.isfile(f):
            os.remove(f)


def _sd_job(jid):
    sd_jobs_list()
    with _GEN_LOCK:
        return next((j for j in _GEN["jobs"] if j["id"] == jid), None)


def sd_job(jid):
    j = _sd_job(jid)
    if not j:
        return 404, {"error": "沒有這件"}
    out = {k: v for k, v in j.items() if not k.startswith("_")}
    log = _sd_log(jid)
    out["log_tail"] = [x for x in re.split(r"[\r\n]+", tail_text(log, 4096)) if x.strip() and not x.startswith("@@XC ")][-12:]
    return 200, out


def sd_output(jid, i=0, init=False):
    """第 i 張產出（一次多張時）。init＝這件用過的圖（「用同樣的設定」要帶回去）：True或"init"是第一張參考圖，
    "end"是最後一格，"ref"是第i張多圖參考（第一張以外的）。"""
    j = _sd_job(jid)
    if init:
        which = "init" if init is True else init
        if which == "ref":
            refs = (j or {}).get("refs") or []
            name = refs[i] if 0 <= i < len(refs) else None
        else:
            name = (j or {}).get(which)
        if not name:
            return 404, {"error": "這件沒有這張圖"}
        f = os.path.join(GEN_DIR, name)
        if not os.path.isfile(f):
            return 404, {"error": "參考圖不見了"}
        with open(f, "rb") as fh:
            data = base64.b64encode(fh.read()).decode()
        ext = name.rsplit(".", 1)[1]
        return 200, {"mime": {"jpg": "image/jpeg"}.get(ext, f"image/{ext}"), "name": name, "b64": data}
    if not j or j["state"] != "done":
        return 404, {"error": "這件沒有產出"}
    outs = sd_outs(j)
    if not 0 <= i < len(outs):
        return 404, {"error": "沒有這一張"}
    f = os.path.join(GEN_DIR, outs[i])
    if not os.path.isfile(f):
        return 404, {"error": "產出的檔案不見了"}
    if os.path.getsize(f) > 20 * 1024 * 1024:
        return 413, {"error": "檔案超過 20 MB，請到這台的 ~/.xconsole/gen/ 取"}
    with open(f, "rb") as fh:
        data = base64.b64encode(fh.read()).decode()
    return 200, {"mime": sd_mime(outs[i]), "name": outs[i], "b64": data, "count": len(outs)}


def sd_file(jid, i=0, mp4=False):
    """第 i 個產出在這台的位置（整個檔分段送，影片才拖得動進度條）。回 (狀態碼, 錯誤或 {path, mime, name})。
    mp4＝影片不是 MP4 就先轉一份：WebM 放進簡報與手機常常播不了。"""
    j = _sd_job(jid)
    if not j or j["state"] != "done":
        return 404, {"error": "這件沒有產出"}
    outs = sd_outs(j)
    if not 0 <= i < len(outs):
        return 404, {"error": "沒有這一張"}
    try:
        full = inside(GEN_DIR, outs[i])
    except ValueError:
        return 404, {"error": "產出的檔案不見了"}
    if not os.path.isfile(full):
        return 404, {"error": "產出的檔案不見了"}
    name = outs[i]
    if mp4 and sd_mime(name) == "video/webm":
        dst = os.path.join(GEN_DIR, f"{j['id']}-v.mp4")
        with _FF_LOCK:
            if not os.path.isfile(dst):
                tmp = dst + ".tmp.mp4"
                err = ffmpeg_run(["-i", full, *FF_H264, tmp])
                if err:
                    return 409, {"error": f"轉不成 MP4：{err}"}
                os.replace(tmp, dst)
        full, name = dst, os.path.splitext(name)[0] + ".mp4"
    return 200, {"path": full, "mime": sd_mime(name), "name": name}


# ---------------------------------------------------------------- 影片工具（FFmpeg）
# 跟對口型用同一份來源：imageio-ffmpeg 套件裡附的 FFmpeg 執行檔，固定版本、核對雜湊。只取出那支執行檔，不需要 Python 套件。
FF_VER = "0.6.0"
_FF_PY = "https://files.pythonhosted.org/packages/"
FF_WHEELS = {
    "macos-arm64": ("40/5c/f3d8a657d362cc93b81aab8feda487317da5b5d31c0e1fdfd5e986e55d17/imageio_ffmpeg-0.6.0-py3-none-macosx_11_0_arm64.whl",
                    21113891, "b1ae3173414b5fc5f538a726c4e48ea97edc0d2cdc11f103afee655c463fa742"),
    "macos-x64": ("da/58/87ef68ac83f4c7690961bce288fd8e382bc5f1513860fc7f90a9c1c1c6bf/"
                  "imageio_ffmpeg-0.6.0-py3-none-macosx_10_9_intel.macosx_10_9_x86_64.whl",
                  24932969, "9d2baaf867088508d4a3458e61eeb30e945c4ad8016025545f66c4b5aaef0a61"),
    "linux-arm64": ("33/e7/1925bfbc563c39c1d2e82501d8372734a5c725e53ac3b31b4c2d081e895b/"
                    "imageio_ffmpeg-0.6.0-py3-none-manylinux2014_aarch64.whl",
                    25632706, "1d47bebd83d2c5fc770720d211855f208af8a596c82d17730aa51e815cdee6dc"),
    "linux-x64": ("a0/2d/43c8522a2038e9d0e7dbdf3a61195ecc31ca576fb1527a528c877e87d973/"
                  "imageio_ffmpeg-0.6.0-py3-none-manylinux2014_x86_64.whl",
                  29498237, "c7e46fcec401dd990405049d2e2f475e2b397779df2519b544b8aab515195282"),
    "win-x64": ("2c/c6/fa760e12a2483469e2bf5058c5faff664acf66cadb4df2ad6205b016a73d/imageio_ffmpeg-0.6.0-py3-none-win_amd64.whl",
                31246824, "02fa47c83703c37df6bfe4896aab339013f62bf02c5ebf2dce6da56af04ffc0a"),
}
FF_DIR = os.path.join(STATE_DIR, "tools", f"ffmpeg-{FF_VER}")
FF_H264 = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
           "-movflags", "+faststart"]
# 參考影片：引擎只讀 AVI（MJPEG＋PCM）；短邊縮到模型用的 768，一秒 24 格。聲音跟著同一個檔，編號才對得上
SD_REF_ARGS = {"video": ["-vf", "scale=w='if(gt(iw,ih),-2,min(768,iw))':h='if(gt(iw,ih),min(768,ih),-2)',fps=24", "-c:v", "mjpeg",
                         "-q:v", "3", "-pix_fmt", "yuvj420p", "-c:a", "pcm_s16le", "-ar", "32000", "-ac", "2"],
               "audio": ["-vn", "-c:a", "pcm_s16le", "-ar", "32000", "-ac", "2"]}
FF_SCENE = 0.3                   # 前後兩格差異多大算換鏡頭（0～1）
REMAKE_MAX_SECS, REMAKE_SHOTS, REMAKE_MIN_SHOT = 180, 24, 0.6
_FF = {"state": "idle", "pct": 0, "error": None, "_stop": False}
_FF_LOCK = threading.Lock()


def _ff_plat():
    arch = {"amd64": "x64", "x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(platform_machine())
    if OS == "windows":
        return "win-x64"                                 # Windows on ARM 內建 x64 模擬，同一份就能跑
    return f"{'macos' if OS == 'darwin' else 'linux'}-{arch}"


def ffmpeg_exe():
    """用哪一支：自己裝的固定版本、對口型環境裡的同一版，最後才用系統的。都沒有回 None。"""
    lip = os.path.join(lip_root(), "env", "venv")
    for pat in (os.path.join(FF_DIR, "ffmpeg*"), os.path.join(lip, "lib", "python*", "site-packages", "imageio_ffmpeg", "binaries", "ffmpeg-*"),
                os.path.join(lip, "Lib", "site-packages", "imageio_ffmpeg", "binaries", "ffmpeg-*")):
        hit = next((f for f in sorted(glob.glob(pat)) if os.path.isfile(f) and os.access(f, os.X_OK)), None)
        if hit:
            return hit
    return shutil.which("ffmpeg")


def ffmpeg_status():
    exe = ffmpeg_exe()
    w = FF_WHEELS.get(_ff_plat())
    return {"ready": bool(exe), "own": bool(exe and exe.startswith(FF_DIR)), "size_mb": round(w[1] / 1e6) if w else None,
            **{k: v for k, v in _FF.items() if not k.startswith("_")}}


def _ffmpeg_install(w):
    import zipfile

    def note(s):
        m = re.match(r"\[\s*(\d+)%\]", s)
        if m:
            _FF["pct"] = int(m.group(1))
    try:
        os.makedirs(FF_DIR, mode=0o700, exist_ok=True)
        arc = os.path.join(FF_DIR, "pkg.whl")
        fetch_asset({"name": "FFmpeg", "urls": [_FF_PY + w[0]], "size": w[1], "digest": "sha256:" + w[2]}, arc, 0, 95, note,
                    stop=lambda: _FF["_stop"])
        with zipfile.ZipFile(arc) as z:
            inner = next(n for n in z.namelist() if re.fullmatch(r"imageio_ffmpeg/binaries/ffmpeg-[\w.-]+", n))
            dst = os.path.join(FF_DIR, "ffmpeg" + EXE)
            with z.open(inner) as src, open(dst + ".tmp", "wb") as out:
                shutil.copyfileobj(src, out)
        os.chmod(dst + ".tmp", 0o700)
        os.replace(dst + ".tmp", dst)
        os.remove(arc)
        rc, out, err = sh([dst, "-hide_banner", "-version"], timeout=60)
        if rc:
            os.remove(dst)
            raise RuntimeError(f"裝好了但跑不起來：{(err or out).strip()[-200:]}")
        _FF.update(state="done", pct=100, error=None)
    except Exception as ex:  # noqa: BLE001
        _FF.update(state="idle" if _FF["_stop"] else "failed", pct=0,
                   error=None if _FF["_stop"] else (explain_oserror(ex) if isinstance(ex, OSError) else str(ex))[:300])


def ffmpeg_install():
    w = FF_WHEELS.get(_ff_plat())
    if not w:
        return 409, {"error": "這台的處理器沒有對應的影片工具，請自行安裝 FFmpeg 並加進系統路徑"}
    with _FF_LOCK:
        if _FF["state"] == "running":
            return 409, {"error": "已經在安裝了"}
        if disk_free(STATE_DIR)[0] < 1:
            return 400, {"error": "磁碟剩不到 1 GiB，請先清出空間"}
        _FF.update(state="running", pct=0, error=None, _stop=False)
    threading.Thread(target=_ffmpeg_install, args=(w,), daemon=True).start()
    return 200, {"ok": True}


FF_NEED = "這台還沒裝影片工具（FFmpeg），請管理者在影片頁按「安裝影片工具」"


def ffmpeg_run(args, stop=None, timeout=900, log=None):
    """跑一次 FFmpeg。成功回 None，失敗回一句原因。只准讀寫本機檔案：影片裡夾帶的網址不會被打開。"""
    exe = ffmpeg_exe()
    if not exe:
        return FF_NEED
    kw = {"creationflags": 0x08000000 | 0x00000200} if OS == "windows" else {"start_new_session": True}
    argv = [exe, "-nostdin", "-hide_banner", "-y", "-v", "info" if log is not None else "error"]
    for a in args:
        argv += ["-protocol_whitelist", "file,pipe", "-i"] if a == "-i" else [str(a)]
    with tempfile.TemporaryFile() as fh:
        try:
            proc = subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=fh, **kw)
        except OSError as ex:
            return explain_oserror(ex)[:200]
        end = time.time() + timeout
        while proc.poll() is None:
            if (stop and stop()) or time.time() > end:
                kill_tree(proc.pid)
                proc.wait()
                return "已取消" if stop and stop() else "處理太久，已中止"
            time.sleep(0.1)
        fh.seek(0)
        text = fh.read().decode("utf-8", "replace")
    if log is not None:
        log.append(text)
    if proc.returncode:
        tail = [x.strip() for x in text.splitlines() if x.strip()]
        return (tail[-1] if tail else f"結束碼 {proc.returncode}")[-200:]
    return None


def media_info(path):
    """影片或聲音的長度、尺寸、有沒有聲音：讀 FFmpeg 印的說明。讀不出長度回 None。"""
    log = []
    ffmpeg_run(["-i", path], timeout=60, log=log)
    text = log[0] if log else ""
    d = re.search(r"Duration: (\d+):(\d\d):(\d\d(?:\.\d+)?)", text)
    v = re.search(r"Stream #.*Video:.*?(\d{2,5})x(\d{2,5})", text)
    if not d:
        return None
    return {"secs": int(d.group(1)) * 3600 + int(d.group(2)) * 60 + float(d.group(3)), "w": int(v.group(1)) if v else 0,
            "h": int(v.group(2)) if v else 0, "audio": bool(re.search(r"Stream #.*Audio:", text))}


def sd_ref_media(body, prm):
    """這次要參考的影片與聲音（先分塊上傳好的）。回 [{kind, file, frames}]；不合法丟 ValueError。"""
    out = []
    for kind, key in (("video", "ref_videos"), ("audio", "ref_audios")):
        ups = body.get(key) or []
        name = "影片" if kind == "video" else "聲音"
        if not isinstance(ups, list) or len(ups) > SD_VREFS_MAX[kind]:
            raise ValueError(f"參考{name}最多 {SD_VREFS_MAX[kind]} 段")
        for up in ups:
            r = _lip_up_get(up, str(body.get("by") or "")[:64], body.get("admin") is True)
            if not r or r["kind"] != "ref" + kind:
                raise ValueError(f"參考{name}過期了，請重新選檔")
            f = _lip_up_file(up, r["ext"])
            info = media_info(f)
            if not info or (kind == "video" and not info["w"]) or (kind == "audio" and not info["audio"]):
                raise ValueError(FF_NEED if not ffmpeg_exe() else f"參考{name}「{r['name'][:60]}」讀不出內容，請換一個檔")
            out.append({"kind": kind, "file": f, "frames": int(min(info["secs"], SD_REF_SECS) * 24) if kind == "video" else 0})
    if out and not prm.get("refs_av"):
        raise ValueError("這顆模型不收參考影片與聲音；請改選標「影片聲音參考」的模型")
    return out


# ---------------------------------------------------------------- 仿拍影片：切鏡頭、取關鍵格、接片
# 這台只做 FFmpeg 的部分；看圖寫分鏡、排程與進度都在主控台（console/remake.py）。

def remake_cuts(body):
    """把參考影片切成一個一個鏡頭。回 {secs, w, h, shots: [{start, end}]}。"""
    r = _lip_up_get(body.get("up"), str(body.get("by") or "")[:64], body.get("admin") is True)
    if not r or r["kind"] != "remake":
        return 404, {"error": "參考影片過期了，請重新上傳"}
    f = _lip_up_file(body["up"], r["ext"])
    if not ffmpeg_exe():
        return 409, {"error": FF_NEED, "need_ffmpeg": True}
    info = media_info(f)
    if not info or not info["w"]:
        return 400, {"error": "這個檔讀不出影片內容，請換一個檔"}
    if info["secs"] > REMAKE_MAX_SECS:
        return 400, {"error": f"參考影片最長 {REMAKE_MAX_SECS // 60} 分鐘，這支有 {info['secs'] / 60:.1f} 分鐘；請先剪出要學的那一段"}
    if info["w"] * info["h"] > 4096 * 2304:
        return 400, {"error": "參考影片的尺寸太大，請先轉成 4K 以下"}
    log = []
    err = ffmpeg_run(["-i", f, "-an", "-vf", f"scale=320:-2,select='gt(scene,{FF_SCENE})',showinfo", "-f", "null", "-"],
                     timeout=280, log=log)
    if err:
        return 400, {"error": f"切鏡頭失敗：{err}"}
    return 200, {**info, "secs": round(info["secs"], 2),
                 "shots": remake_split([float(x) for x in re.findall(r"pts_time:\s*([\d.]+)", log[0])], info["secs"])}


def remake_split(cuts, secs, top=REMAKE_SHOTS):
    """切點 → 鏡頭。太短的併到前一個；超過上限就一直把最短的併進隔壁，留下主要的段落。"""
    at = [0.0]
    for c in sorted(cuts):
        if c - at[-1] >= REMAKE_MIN_SHOT and secs - c >= REMAKE_MIN_SHOT:
            at.append(c)
    at.append(secs)
    while len(at) - 1 > top:
        k = min(range(len(at) - 1), key=lambda i: at[i + 1] - at[i])
        at.pop(k if k else 1)
    return [{"start": round(a, 2), "end": round(b, 2)} for a, b in zip(at, at[1:])]


def remake_frames(body):
    """取幾個時間點的畫面（JPEG，長邊 768），給看得懂圖的模型看。"""
    r = _lip_up_get(body.get("up"), str(body.get("by") or "")[:64], body.get("admin") is True)
    at = body.get("at")
    if not r or r["kind"] != "remake":
        return 404, {"error": "參考影片過期了，請重新上傳"}
    if not isinstance(at, list) or not 1 <= len(at) <= 4 or any(isinstance(t, bool) or not isinstance(t, (int, float))
                                                                 or not 0 <= t <= REMAKE_MAX_SECS for t in at):
        return 400, {"error": "時間點不對"}
    f = _lip_up_file(body["up"], r["ext"])
    out = []
    with tempfile.TemporaryDirectory() as d:
        for k, t in enumerate(at):
            jpg = os.path.join(d, f"{k}.jpg")
            err = ffmpeg_run(["-ss", f"{t:.2f}", "-i", f, "-an", "-frames:v", "1", "-vf",
                              "scale=w='if(gt(iw,ih),min(768,iw),-2)':h='if(gt(iw,ih),-2,min(768,ih))'", "-q:v", "4", jpg], timeout=60)
            if err or not os.path.isfile(jpg):
                return 400, {"error": f"取不到第 {t:.1f} 秒的畫面：{err or '那裡沒有畫面'}"}
            with open(jpg, "rb") as fh:
                out.append(base64.b64encode(fh.read()).decode())
    return 200, {"frames": out}


def remake_drop(body):
    """分析完就把參考原片刪掉：後面只用得到鏡頭結構。"""
    up, by = body.get("up"), str(body.get("by") or "")[:64]
    with _LIP_UP_LOCK:
        rows = _lip_ups()
        r = _lip_up_get(up, by, body.get("admin") is True)
        if not r or r["kind"] != "remake":
            return 404, {"error": "沒有這個上傳"}
        rows[up]["at"] = 0
        _lip_up_prune(rows)
        _lip_ups_save(rows)
    return 200, {"ok": True}


def _join_argv(clips, w, h, fps, out):
    """把幾段影片接成一段：統一尺寸與格率，沒有聲音的那幾段補靜音，不然聲音會跟畫面對不上。"""
    args, flt = [], []
    for c in clips:
        args += ["-i", c["file"]]
    for i, c in enumerate(clips):
        flt.append(f"[{i}:v:0]trim=0:{c['secs']:.3f},setpts=PTS-STARTPTS,scale={w}:{h}:force_original_aspect_ratio=decrease,"
                   f"pad={w}:{h}:(ow-iw)/2:(oh-ih)/2,setsar=1,fps={fps},format=yuv420p[v{i}]")
        flt.append((f"[{i}:a:0]aresample=48000,aformat=channel_layouts=stereo,apad" if c["audio"]
                    else "anullsrc=r=48000:cl=stereo") + f",atrim=0:{c['secs']:.3f},asetpts=PTS-STARTPTS[a{i}]")
    flt.append("".join(f"[v{i}][a{i}]" for i in range(len(clips))) + f"concat=n={len(clips)}:v=1:a=1[v][a]")
    return args + ["-filter_complex", ";".join(flt), "-map", "[v]", "-map", "[a]", *FF_H264, out]


def remake_join(body):
    """把幾件產好的影片照順序接起來，成品進作品牆。"""
    by = str(body.get("by") or "")[:64]
    ids, trims = body.get("jobs"), body.get("secs") or []
    try:
        w, h, fps = int(body.get("width")), int(body.get("height")), int(body.get("fps") or 24)
        title = _clean_text(body.get("title"), 60, "片名") or "仿拍影片"
        prompt = _clean_text(body.get("prompt"), 2000, "說明", multiline=True)
    except (TypeError, ValueError) as ex:
        return 400, {"error": str(ex) or "尺寸與格率要是數字"}
    if not isinstance(ids, list) or not 1 <= len(ids) <= REMAKE_SHOTS or not isinstance(trims, list):
        return 400, {"error": f"一次接 1～{REMAKE_SHOTS} 段"}
    if not all(64 <= x <= SD_MAX_SIDE["video"] and x % 16 == 0 for x in (w, h)) or not 1 <= fps <= 60:
        return 400, {"error": "接片的尺寸或格率不對"}
    if not ffmpeg_exe():
        return 409, {"error": FF_NEED, "need_ffmpeg": True}
    clips = []
    for k, jid in enumerate(ids):
        j = _sd_job(str(jid))
        code, f = sd_file(str(jid)) if j and j.get("by") == by and j.get("kind") == "video" else (404, None)
        info = media_info(f["path"]) if code == 200 else None
        if not info or not info["w"]:
            return 409, {"error": f"第 {k + 1} 段的影片不見了，請重做那一鏡"}
        want = trims[k] if k < len(trims) and isinstance(trims[k], (int, float)) and not isinstance(trims[k], bool) else 0
        clips.append({"file": f["path"], "audio": info["audio"], "secs": min(info["secs"], want) if want > 0.1 else info["secs"]})
    jid = secrets.token_hex(4)
    out = f"{jid}.mp4"
    j = {"id": jid, "model": "", "title": title, "kind": "video", "prompt": prompt, "width": w, "height": h, "fps": fps, "joined": len(clips),
         "out": out, "state": "running", "phase": "接片中", "step": 0, "total": 0, "created": int(time.time()), "warnings": [], "error": None,
         "_cancel": False, "by": by}
    with _GEN_LOCK:
        if _GEN["proc"] is not None or any(x["state"] == "running" for x in _GEN["jobs"]):
            return 409, {"error": "一次只產一件：前一件還在產，等它完成或取消", "busy": True}
        _GEN["jobs"].insert(0, j)
        _sd_trim_locked()
    _sd_jobs_save()

    def work():
        started = time.time()
        full = os.path.join(GEN_DIR, out)
        err = ffmpeg_run(_join_argv(clips, w, h, fps, full), stop=lambda: j["_cancel"])
        if err or not os.path.isfile(full):
            return _gen_fail(j, f"接片失敗：{err or '沒有輸出'}", started)
        j.update(state="done", phase="完成", secs=round(time.time() - started, 1), ended=int(time.time()), bytes=os.path.getsize(full))
        _sd_jobs_save()
    threading.Thread(target=work, daemon=True).start()
    return 200, {"ok": True, "id": jid}


def sd_thumb(jid, i=0):
    """作品牆用的第i張縮圖：第一次要時才縮、之後讀快取。影片或看不懂的格式回原檔（網頁照樣顯示，只是比較大）。"""
    j = _sd_job(jid)
    if not j or j["state"] != "done":
        return 404, {"error": "這件沒有產出"}
    outs = sd_outs(j)
    if not 0 <= i < len(outs):
        return 404, {"error": "沒有這一張"}
    src = os.path.join(GEN_DIR, outs[i])
    if not src.endswith(".png") or not os.path.isfile(src):
        return sd_output(jid, i)
    # 檔名用紀錄裡的編號（不是網址上的），而且正規化之後一定要在作品資料夾裡
    root = os.path.realpath(GEN_DIR)
    dst = os.path.realpath(os.path.join(root, _sd_thumb_name(j["id"], int(i))))
    if not dst.startswith(root + os.sep):
        return sd_output(jid, i)
    try:
        if not os.path.isfile(dst) and not png_thumb(src, dst):
            return sd_output(jid, i)
        with open(dst, "rb") as fh:
            data = base64.b64encode(fh.read()).decode()
    except (OSError, ValueError, zlib.error, struct.error):
        return sd_output(jid, i)
    return 200, {"mime": "image/png", "name": outs[i], "b64": data, "count": len(outs), "thumb": True}


def sd_cancel(jid):
    j = _sd_job(jid)
    if not j or j["state"] != "running":
        return 409, {"error": "這件沒有在產"}
    j["_cancel"] = True
    return 200, {"ok": True}


def sd_job_delete(jid):
    j = _sd_job(jid)
    if not j:
        return 404, {"error": "沒有這件"}
    if j["state"] == "running":
        return 409, {"error": "還在產，先取消"}
    with _GEN_LOCK:
        _GEN["jobs"] = [x for x in _GEN["jobs"] if x["id"] != jid]
    _sd_files_rm(j)
    _sd_jobs_save()
    return 200, {"ok": True}


# ---------------------------------------------------------------- 對口型影片（InfiniteTalk）
# 這是唯一一個要在這台下載並執行第三方程式碼的功能：程式碼、執行環境（uv）、模型全部固定版本並核對雜湊，
# 對不上就刪掉不用；執行端（lipsync_runner.py）由主控台從自己的安裝帶過來，代理核對雜湊後才寫入。
# 只支援Linux與Windows的NVIDIA卡（PyTorch CUDA），統一記憶體的DGX Spark、Jetson Thor也算。

LIP_COMMIT = "50aa0a94184315407a991ae804d9b58d6d311ba8"
LIP_CODE = {"url": f"https://codeload.github.com/MeiGen-AI/InfiniteTalk/tar.gz/{LIP_COMMIT}", "size": 21992189,
            "sha256": "3d7de6d372a46bcac82f13232809844b82721d373e56edfa38c5652a48a8df19"}
LIP_UV_VER = "0.13.13"
LIP_UV = {
    "linux-x86_64": ("uv-x86_64-unknown-linux-gnu.tar.gz", 17316400, "f5721ccf97321af0b405ca7d615a830a332848e3dfb293bcd93e95c829ab37a9"),
    "linux-aarch64": ("uv-aarch64-unknown-linux-gnu.tar.gz", 16264870, "0fde2c32458c8679c6abfd391a99a3c313527d777859ac2331aa9882bff0aa9e"),
    "windows-x86_64": ("uv-x86_64-pc-windows-msvc.zip", 15732878, "b656d0fee47bfac6d2656743c74131b248aaadcfa7359fa0b0c05b07d8ed576a"),
}
LIP_UV_BASE = f"https://github.com/astral-sh/uv/releases/download/{LIP_UV_VER}/"
_WAN = ("Wan-AI/Wan2.1-I2V-14B-480P", "6b73f84e66371cdfe870c72acd6826e1d61cf279")
_IT = ("MeiGen-AI/InfiniteTalk", "d59847ebdacf19245bfca3fb23311c0cada8378a")
_KJ = ("Kijai/WanVideo_comfy", "8260d429d19fd7a72304cad059160b95d843913f")
_W2V = ("TencentGameMate/chinese-wav2vec2-base", "5f7a6cfdfc5440ec78748f79a9dd66f077c2b463")
# (存放位置, 來源repo與revision或完整網址, 檔內路徑, 大小, 雜湊)；雜湊開頭 git: 的是Hugging Face小檔的git blob sha1
LIP_SHARED = [
    ("wan/Wan2.1_VAE.pth", _WAN, "Wan2.1_VAE.pth", 507609880, "38071ab59bd94681c686fa51d75a1968f64e470262043be31f7a094e442fd981"),
    ("wan/models_clip_open-clip-xlm-roberta-large-vit-huge-14.pth", _WAN, "models_clip_open-clip-xlm-roberta-large-vit-huge-14.pth",
     4772359047, "628c9998b613391f193eb67ff68da9667d75f492911e4eb3decf23460a158c38"),
    ("wan/google/umt5-xxl/special_tokens_map.json", _WAN, "google/umt5-xxl/special_tokens_map.json", 6623,
     "git:14855e7052ffbb595057dfd791d293c1c940db2c"),
    ("wan/google/umt5-xxl/spiece.model", _WAN, "google/umt5-xxl/spiece.model", 4548313,
     "e3909a67b780650b35cf529ac782ad2b6b26e6d1f849d3fbb6a872905f452458"),
    ("wan/google/umt5-xxl/tokenizer.json", _WAN, "google/umt5-xxl/tokenizer.json", 16837417,
     "6e197b4d3dbd71da14b4eb255f4fa91c9c1f2068b20a2de2472967ca3d22602b"),
    ("wan/google/umt5-xxl/tokenizer_config.json", _WAN, "google/umt5-xxl/tokenizer_config.json", 61728,
     "git:4e1cc1cd85599ce0b47fd0a746af188fe4043ff2"),
    ("wan/xlm-roberta-large/sentencepiece.bpe.model", _WAN, "xlm-roberta-large/sentencepiece.bpe.model", 5069051,
     "cfc8146abe2a0488e9e2a0c56de7952f7c11ab059eca145a0a727afce0db2865"),
    ("wan/xlm-roberta-large/special_tokens_map.json", _WAN, "xlm-roberta-large/special_tokens_map.json", 280,
     "git:d5698132694f4f1bcff08fa7d937b1701812598e"),
    ("wan/xlm-roberta-large/tokenizer.json", _WAN, "xlm-roberta-large/tokenizer.json", 17082660,
     "62c24cdc13d4c9952d63718d6c9fa4c287974249e16b7ade6d5a85e7bbb75626"),
    ("wan/xlm-roberta-large/tokenizer_config.json", _WAN, "xlm-roberta-large/tokenizer_config.json", 418,
     "git:6de1940d16d38be9877bf7cc228c9377841b311f"),
    ("infinitetalk/quant_models/t5_fp8.safetensors", _IT, "quant_models/t5_fp8.safetensors", 6733349304,
     "585a6f8cd13432f79e18695b58a4312c1782528a6f3cfc58121dbc2c018a7467"),
    ("infinitetalk/quant_models/t5_map_fp8.json", _IT, "quant_models/t5_map_fp8.json", 12506,
     "git:ea81101bf0ca06535ae38b65e82d3e664de419e2"),
    ("wav2vec2/config.json", _W2V, "config.json", 1951, "git:74fe6760e497a3ce7647338c725395d7b2f7e63a"),
    ("wav2vec2/preprocessor_config.json", _W2V, "preprocessor_config.json", 160, "git:7d03dfc4ecba260febb718eb2ed6bb0d2da4f0f9"),
    ("wav2vec2/model.safetensors", _W2V, "model.safetensors", 380204696,
     "b86f5be7b752fc655c27387a75712f733315a30f976e5875491599615399e773"),
    ("demucs/htdemucs.th", "https://dl.fbaipublicfiles.com/demucs/hybrid_transformer/955717e8-8726e21a.th", "", 84141911,
     "8726e21a993978c7ba086d3872e7608d7d5bfca646ca4aca459ffda844faa8b4"),
    ("lightx2v/lightx2v.safetensors", _KJ, "Lightx2v/lightx2v_I2V_14B_480p_cfg_step_distill_rank64_bf16.safetensors", 738005744,
     "85c4a61c30e0497aa44b91d93a893b624708461a56fe5485183b28fa07e2dfb3"),
]
LIP_VARIANTS = {
    "fp8": [("dit/fp8.safetensors", _KJ, "Wan2_1-I2V-14B-480P_fp8_e4m3fn.safetensors", 16993877896,
             "996dbad030df09b0b3c8e764f0fb5a81b98b220ab89524d6a9369e9ed882791f"),
            ("infinitetalk/single.safetensors", _IT, "single/infinitetalk.safetensors", 9948708152,
             "ff1d43f9df885f9c80f25df292050fe753440d890033270a90e1f99f75dd3721")],
    "q4": [("dit/q4.gguf", ("city96/Wan2.1-I2V-14B-480P-gguf", "b4b6b3b3f0f64975fb33b1d5d1a46ca24e065f03"),
            "wan2.1-i2v-14b-480p-Q4_K_M.gguf", 11341184384, "d91f7139acadb42ea05cdf97b311e5099f714f11fbe4d90916500e2f53cbba82"),
           ("infinitetalk/single-q4.gguf", ("Kijai/WanVideo_comfy_GGUF", "8418a4ed00314a49f44b73a0d43d40aa539264da"),
            "InfiniteTalk/Wan2_1-InfiniteTalk_Single_Q4_K_M.gguf", 1403374240,
            "1cf24985c792e1876513aa7916193efaff7e5de92decd0f5ddb4e1c405571e53")],
}
LIP_ENV_GIB = 8.0              # PyTorch CUDA版與其他套件裝好約6～7 GiB，留一點給下載快取
LIP_DIT_GIB = {"fp8": 19.5, "q4": 12.7}      # 主模型（含InfiniteTalk轉接層）載入後的大小
LIP_PY = "3.12"
# PyTorch CUDA版照驅動挑：驅動支援的CUDA要不低於這一版的。2.14沒有cu128，Blackwell要cu130（驅動580）
LIP_TORCH = [(580, "cu130", "2.14.1", "0.29.1"), (560, "cu126", "2.14.1", "0.29.1")]
LIP_BLACKWELL_DRIVER = 580
# 版本有弱點要升級時，連同requirements-lipsync.txt一起改（CI用它跑pip-audit，test_lipsync核對兩邊一致）
LIP_PIP = ["numpy==1.26.4", "opencv-python-headless==4.10.0.84", "diffusers==0.43.0", "transformers==5.27.1",
           "accelerate==1.16.0", "safetensors==0.8.0", "optimum-quanto==0.2.7", "einops==0.8.1", "easydict==1.13",
           "ftfy==6.3.1", "regex==2026.12.19", "sentencepiece==0.2.3", "imageio==2.37.0", "imageio-ffmpeg==0.6.0",
           "scikit-image==0.24.0", "soundfile==0.13.1", "pyloudnorm==0.1.1", "pillow==13.0.0", "tqdm==4.67.1",
           "loguru==0.7.3", "julius==0.2.7", "omegaconf==2.3.0", "pyyaml==6.0.2", "psutil==7.0.0"]
LIP_PIP_NODEPS = ["demucs==4.0.1", "openunmix==1.3.0"]
LIP_SAGE = "sageattention==1.0.6"
LIP_TRITON_WIN = "triton-windows==3.8.0.post29"      # 要跟PyTorch 2.14在Linux用的triton 3.8同一版
LIP_RUNNER_MARK = "xconsole-lipsync-runner"
LIP_UP_MAX = {"media": 300 << 20, "audio": 200 << 20, "refvideo": 200 << 20, "refaudio": 50 << 20, "remake": 300 << 20,
              "voice": 2 << 30}
LIP_UP_NAMES = {"media": "人物畫面", "audio": "聲音", "refvideo": "參考影片", "refaudio": "參考聲音", "remake": "參考影片"}
LIP_UP_CHUNK = 8 << 20
LIP_UP_TTL = 24 * 3600
LIP_UP_PER_USER = 8                  # 多圖參考影片最多 3 段影片＋3 段聲音，再留換檔的餘地
LIP_MAX_SECS = 600
LIP_UP_DIR = os.path.join(STATE_DIR, "lipsync-up")
# 檔頭判斷：圖片、影片、聲音。mp4／mov的ftyp聲音與影片都可能（m4a也是），種類交給用途決定
LIP_MAGIC = [("png", "image", lambda d: d.startswith(b"\x89PNG\r\n\x1a\n")),
             ("jpg", "image", lambda d: d.startswith(b"\xff\xd8\xff")),
             ("webp", "image", lambda d: d[:4] == b"RIFF" and d[8:12] == b"WEBP"),
             ("wav", "audio", lambda d: d[:4] == b"RIFF" and d[8:12] == b"WAVE"),
             ("flac", "audio", lambda d: d.startswith(b"fLaC")),
             ("mp3", "audio", lambda d: d.startswith(b"ID3") or (len(d) > 1 and d[0] == 0xFF and d[1] & 0xE0 == 0xE0)),
             ("ogg", "audio", lambda d: d.startswith(b"OggS")),
             ("mp4", "video", lambda d: d[4:8] == b"ftyp"),
             ("webm", "video", lambda d: d.startswith(b"\x1a\x45\xdf\xa3")),
             ("avi", "video", lambda d: d[:4] == b"RIFF" and d[8:11] == b"AVI")]
LIP_EXT = {e: e for e, _, _ in LIP_MAGIC}
# 模型組成：畫面上照實列出來源與授權，中國來源的標紅底標籤（不遮蔽、不擋，使用者自己決定）
LIP_PARTS = [
    {"part": "InfiniteTalk", "by": "MeiGen-AI（美團）", "license": "Apache-2.0", "use": "對口型轉接層與推論程式", "cn": True},
    {"part": "Wan2.1-I2V-14B-480P", "by": "阿里巴巴通義萬相", "license": "Apache-2.0", "use": "影片主模型、文字編碼器、圖像編碼器、VAE", "cn": True},
    {"part": "chinese-wav2vec2-base", "by": "騰訊（TencentGameMate）", "license": "MIT", "use": "從聲音抽出發音特徵", "cn": True},
    {"part": "lightx2v I2V 480P步數蒸餾LoRA", "by": "ModelTC（從Wan2.1蒸餾）", "license": "Apache-2.0", "use": "加速（40步→4步）", "cn": True},
    {"part": "量化轉檔", "by": "Kijai（fp8與GGUF）、city96（GGUF）", "license": "原模型Apache-2.0；Kijai的fp8 repo沒有標授權",
     "use": "把主模型縮成高品質（fp8）與省記憶體（Q4）兩種版本，內容仍是Wan2.1", "cn": True},
    {"part": "Demucs htdemucs", "by": "Meta", "license": "MIT", "use": "從歌曲分離出人聲", "cn": False},
]
_LIP = {"setup": None, "proc": None}
_LIP_LOCK = threading.Lock()
_LIP_UP_LOCK = threading.Lock()


def lip_root(reg=None):
    """跟文字模型（GGUF存放區）同一層的lipsync資料夾：換存放區時跟著換，模型約40 GiB，放系統碟常放不下。"""
    g = gguf_root(reg).rstrip("/")
    return os.path.join(os.path.dirname(g) or HOME, "lipsync")


def _lip_path(root, rel):
    base = os.path.realpath(root)
    full = os.path.realpath(os.path.join(base, rel))
    if not full.startswith(base + os.sep):
        raise ValueError("路徑不在對口型資料夾裡")
    return full


def _lip_url(src, path):
    if isinstance(src, str):
        return src
    repo, rev = src
    q = urllib.parse.quote
    return f"{hf_base()}/{q(repo, safe='/')}/resolve/{rev}/{q(path, safe='/')}"


def lip_files(variant):
    return LIP_SHARED + LIP_VARIANTS[variant]


def _lip_have(root, f):
    try:
        p = _lip_path(root, f[0])
    except ValueError:
        return False
    return os.path.isfile(p) and os.path.getsize(p) == f[3]


def _lip_missing(root, variant):
    return [f for f in lip_files(variant) if not _lip_have(root, f)]


def _lip_hash_ok(path, want):
    if want.startswith("git:"):
        h = hashlib.sha1()
        h.update(b"blob %d\0" % os.path.getsize(path))
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(8 << 20), b""):
                h.update(chunk)
        return h.hexdigest() == want[4:]
    return _sha256_file(path) == want


def lip_gpus():
    """NVIDIA卡：編號、名稱、顯存（GiB，統一記憶體回None）、運算能力、驅動版本。"""
    rc, out, _ = sh(["nvidia-smi", "--query-gpu=index,name,memory.total,compute_cap,driver_version",
                     "--format=csv,noheader,nounits"], timeout=15)
    rows = []
    for line in (out or "").splitlines() if rc == 0 else []:
        c = [x.strip() for x in line.split(",")]
        if len(c) < 5:
            continue
        try:
            vram = round(float(c[2]) / 1024, 1)
        except ValueError:
            vram = None                          # 統一記憶體機（DGX Spark、Jetson Thor）回 [N/A]
        try:
            cc = float(c[3])
        except ValueError:
            cc = None
        m = re.match(r"(\d+)", c[4])
        rows.append({"id": c[0], "name": c[1], "vram_gib": vram, "cc": cc, "driver": int(m.group(1)) if m else None})
    return rows


def _lip_tegra():
    """Jetson的L4T版本（R36＝Orin、R38以上＝Thor）；不是Jetson回None。"""
    try:
        with open("/etc/nv_tegra_release", encoding="utf-8") as fh:
            m = re.search(r"R(\d+)", fh.read(200))
        return int(m.group(1)) if m else None
    except OSError:
        return None


def lip_hw(reg=None):
    """這台能不能做對口型：回 (原因清單, 提醒清單, 硬體摘要)。原因不是空的就不能做。"""
    reg = reg or registry()
    reasons, warnings = [], []
    if OS not in ("linux", "windows"):
        reasons.append("對口型要用NVIDIA顯示卡跑PyTorch（CUDA），這台的作業系統不支援；要Linux或Windows")
        return reasons, warnings, {}
    if OS == "windows" and platform_machine() in ("arm64", "aarch64"):
        reasons.append("對口型要的套件還沒有Windows on ARM版，這台先不能用；畫圖與影片可以用內建ComfyUI")
        return reasons, warnings, {}
    gpus = lip_gpus()
    if not gpus:
        reasons.append("這台沒有偵測到NVIDIA顯示卡。對口型的模型只有PyTorch CUDA版，AMD、Intel與Apple的GPU都跑不動")
        return reasons, warnings, {}
    unified = reg["machine"].get("memory_model") == "unified_single"
    ram = ram_pool()
    for g in gpus:
        g["vram_gib"] = g["vram_gib"] if g["vram_gib"] is not None else ram["total_gib"]
    best = max(gpus, key=lambda g: g["vram_gib"] or 0)
    hw = {"gpu": best["name"], "vram_gib": best["vram_gib"], "cc": best["cc"], "driver": best["driver"],
          "ram_gib": ram["total_gib"], "unified": unified}
    tegra = _lip_tegra()
    if tegra is not None and tegra <= 36:
        reasons.append(f"這是Jetson Orin（L4T R{tegra}）：PyTorch官方沒有給它的CUDA版，對口型裝不起來；Jetson Thor（R38以上）可以")
    if best["cc"] is not None and best["cc"] < 8.0:
        reasons.append(f"{best['name']}的運算能力是{best['cc']:g}，對口型要8.0以上（RTX 30系列、A系列以後）才有bf16")
    if best["driver"] is None:
        reasons.append(f"查不到NVIDIA驅動的版本，要{LIP_TORCH[-1][0]}以上；請先安裝或更新驅動")
    elif best["driver"] < LIP_TORCH[-1][0]:
        reasons.append(f"NVIDIA驅動太舊（{best['driver']}），要{LIP_TORCH[-1][0]}以上；請先更新驅動")
    elif (best["cc"] or 0) >= 10.0 and best["driver"] < LIP_BLACKWELL_DRIVER:
        reasons.append(f"{best['name']}要驅動{LIP_BLACKWELL_DRIVER}以上才有對應的PyTorch（目前{best['driver']}）；請先更新驅動")
    if (best["vram_gib"] or 0) < 8:
        reasons.append(f"顯存只有{best['vram_gib']:g} GiB，對口型至少要8 GiB")
    elif best["vram_gib"] < 12 and not unified:
        warnings.append("顯存不到12 GiB：建議用480P，720P會很慢或放不下")
    if ram["total_gib"] < 16:
        warnings.append(f"系統記憶體只有{ram['total_gib']:g} GiB：權重放不進顯示卡的部分要放系統記憶體，建議至少16 GiB，並選省記憶體版")
    return reasons, warnings, hw


def lip_variant_auto(hw):
    """記憶體夠（48 GiB以上或統一記憶體）用高品質fp8，否則用省記憶體Q4。"""
    return "fp8" if hw.get("unified") or (hw.get("ram_gib") or 0) >= 48 else "q4"


def _lip_prefs(root):
    d = load_json(os.path.join(root, "prefs.json"), {})
    return d if isinstance(d, dict) else {}


def lip_torch_pick(driver):
    return next((t for t in LIP_TORCH if (driver or 0) >= t[0]), None)


def _lip_pins():
    """套件清單的指紋：清單一改，已裝好的環境就算沒準備好，要管理者重按一鍵準備換掉有弱點的舊版本。"""
    return hashlib.sha256(json.dumps([LIP_PY, LIP_TORCH, LIP_PIP, LIP_PIP_NODEPS, LIP_SAGE, LIP_TRITON_WIN]).encode()).hexdigest()[:16]


def _lip_ready(root):
    env = load_json(os.path.join(root, "env", "ready.json"), {})
    ok = isinstance(env, dict) and env.get("cuda") and env.get("pins") == _lip_pins() and os.path.isfile(_lip_python(root))
    return env if ok else None


def _lip_python(root):
    return os.path.join(root, "env", "venv", "Scripts", "python.exe") if OS == "windows" else os.path.join(root, "env", "venv", "bin", "python")


def _lip_code_dir(root):
    return os.path.join(root, "code", f"InfiniteTalk-{LIP_COMMIT}")


def lip_status():
    reg = registry()
    root = lip_root(reg)
    reasons, warnings, hw = lip_hw(reg)
    auto = lip_variant_auto(hw) if hw else "q4"
    pref = _lip_prefs(root).get("variant")
    have = {}
    for v in LIP_VARIANTS:
        miss = _lip_missing(root, v)
        have[v] = {"ready": not miss, "missing_gib": round(sum(f[3] for f in miss) / GIB, 1),
                   "total_gib": round(sum(f[3] for f in lip_files(v)) / GIB, 1),
                   "own_gib": round(sum(f[3] for f in LIP_VARIANTS[v]) / GIB, 1)}
    both = all(_lip_have(root, f) for v in LIP_VARIANTS for f in LIP_VARIANTS[v])
    with _LIP_LOCK:
        job = {k: v for k, v in (_LIP["setup"] or {}).items() if not k.startswith("_")} or None
    env = _lip_ready(root)
    near = root
    while not os.path.isdir(near) and os.path.dirname(near) != near:      # 還沒建資料夾時量最近一層已存在的
        near = os.path.dirname(near)
    try:
        free = disk_free(near)[0]
    except OSError:
        free = None
    return 200, {"supported": not reasons, "reasons": reasons, "warnings": warnings, "hw": hw, "root": root,
                 "disk_free_gib": free, "env": env, "env_gib": LIP_ENV_GIB, "code": os.path.isfile(os.path.join(_lip_code_dir(root), ".xc-ok")),
                 "variants": have, "variant_auto": auto, "variant_pref": pref if pref in LIP_VARIANTS else None,
                 "variant": pref if pref in LIP_VARIANTS and have[pref]["ready"] else auto,
                 "both": both, "setup": job, "parts": LIP_PARTS,
                 "ready": bool(env) and not reasons and any(h["ready"] for h in have.values())}


def lip_set_variant(body):
    v = str(body.get("variant") or "")
    if v not in LIP_VARIANTS and v != "auto":
        return 400, {"error": "版本只有fp8（高品質）、q4（省記憶體）或auto（自動）"}
    root = lip_root()
    os.makedirs(root, mode=0o700, exist_ok=True)
    save_json(os.path.join(root, "prefs.json"), {**_lip_prefs(root), "variant": None if v == "auto" else v})
    return 200, {"ok": True}


def lip_delete_variant(body):
    """兩份都下載了可以刪掉一份；共用的檔案不動。"""
    v = str(body.get("variant") or "")
    if v not in LIP_VARIANTS:
        return 400, {"error": "要刪哪一份：fp8或q4"}
    with _LIP_LOCK:
        if _LIP["setup"] and _LIP["setup"]["state"] == "running":
            return 409, {"error": "正在準備環境，等它完成或取消"}
    if any(j.get("kind") == "lipsync" and j["state"] == "running" for j in sd_jobs_list()):
        return 409, {"error": "正在產對口型影片，等它完成或取消"}
    root = lip_root()
    freed = 0
    for f in LIP_VARIANTS[v]:
        p = _lip_path(root, f[0])
        for x in (p, p + ".part"):
            if os.path.isfile(x):
                freed += os.path.getsize(x)
                os.remove(x)
    if _lip_prefs(root).get("variant") == v:
        save_json(os.path.join(root, "prefs.json"), {**_lip_prefs(root), "variant": None})
    return 200, {"ok": True, "freed_gib": round(freed / GIB, 1)}


class _LipCancel(Exception):
    pass


def _lip_fetch(job, url, dest, size, want, hf):
    """下載一個檔：.part接續（Range）、每塊看一次取消、完成後核對雜湊才改名；對不上就刪掉，不留半個壞檔。"""
    part = dest + ".part"
    os.makedirs(os.path.dirname(dest), mode=0o700, exist_ok=True)
    have = os.path.getsize(part) if os.path.isfile(part) else 0
    if have > size:
        os.remove(part)
        have = 0
    if have < size:
        if hf:
            resp = _hf_get(url, "", have or None, 60)
        else:
            hdr = {"User-Agent": "xconsole-agent", **({"Range": f"bytes={have}-"} if have else {})}
            resp = urllib.request.urlopen(urllib.request.Request(url, headers=hdr), timeout=60)
        with resp:
            if have and getattr(resp, "status", 200) != 206:
                have = 0                                   # 伺服器不支援接續：從頭來
            with open(part, "ab" if have else "wb") as fh:
                while True:
                    if job["_cancel"]:
                        raise _LipCancel()
                    chunk = resp.read(1 << 20)
                    if not chunk:
                        break
                    fh.write(chunk)
                    job["done_bytes"] += len(chunk)
                    _lip_tick(job)
    if os.path.getsize(part) != size:
        raise RuntimeError(f"{os.path.basename(dest)}下載不完整（{os.path.getsize(part)}／{size}位元組），重新按準備會接著下載")
    phase, job["phase"] = job["phase"], "verify"
    if not _lip_hash_ok(part, want):
        os.remove(part)
        raise RuntimeError(f"{os.path.basename(dest)}的雜湊對不上，已刪掉；來源可能被換過或下載中途壞掉，重新按準備會重新下載")
    os.replace(part, dest)
    job["phase"] = phase


def _lip_tick(job):
    now = time.time()
    s = job["_speed"]
    s.append((now, job["done_bytes"]))
    while len(s) > 2 and now - s[0][0] > 10:
        s.pop(0)
    if len(s) >= 2 and s[-1][0] > s[0][0]:
        job["speed"] = round((s[-1][1] - s[0][1]) / (s[-1][0] - s[0][0]))
        left = job["total_bytes"] - job["done_bytes"]
        job["eta"] = round(left / job["speed"]) if job["speed"] else None


def _lip_extract_tar(archive, dest, only=None):
    """解壓：只收一般檔與資料夾，路徑要留在dest裡（擋絕對路徑、..、連結）。only＝只取這個成員。"""
    import tarfile
    base = os.path.realpath(dest)
    with tarfile.open(archive, "r:*") as tf:
        for mem in tf.getmembers():
            if only and mem.name != only:
                continue
            target = os.path.realpath(os.path.join(base, mem.name))
            if not (target == base or target.startswith(base + os.sep)) or not (mem.isfile() or mem.isdir()):
                continue
            if mem.isdir():
                os.makedirs(target, mode=0o700, exist_ok=True)
                continue
            os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
            src = tf.extractfile(mem)
            with open(target, "wb") as fh:
                shutil.copyfileobj(src, fh)
            if mem.mode & 0o100:
                os.chmod(target, 0o700)


def _lip_run_step(job, argv, env, log):
    """執行環境的安裝步驟：參數是list不經shell；取消就整個行程樹砍掉。"""
    with open(log, "a", encoding="utf-8") as fh:
        fh.write("$ " + " ".join(os.path.basename(str(argv[0])) if i == 0 else str(a) for i, a in enumerate(argv)) + "\n")
        fh.flush()
        kw = {"creationflags": 0x08000000 | 0x00000200} if OS == "windows" else {"start_new_session": True}
        proc = subprocess.Popen([str(a) for a in argv], stdout=fh, stderr=subprocess.STDOUT, env={**os.environ, **env}, **kw)
        with _LIP_LOCK:
            _LIP["proc"] = proc
        while proc.poll() is None:
            if job["_cancel"]:
                kill_tree(proc.pid)
                proc.wait()
                raise _LipCancel()
            time.sleep(0.5)
        with _LIP_LOCK:
            _LIP["proc"] = None
    if proc.returncode:
        tail = [x for x in tail_lines(log, 6) if x.strip()]
        raise RuntimeError(f"安裝步驟失敗（{os.path.basename(str(argv[0]))}結束碼{proc.returncode}）：" + (tail[-1][-240:] if tail else ""))


def _lip_plat():
    arch = {"amd64": "x86_64", "x86_64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}.get(platform_machine().lower())
    return f"{OS}-{arch}" if arch else None


def _lip_get_uv(job, env_dir, table):
    """把uv（裝Python與套件的工具）準備好，回執行檔位置。"""
    uv = os.path.join(env_dir, "uv", "uv.exe" if OS == "windows" else "uv")
    if not os.path.isfile(uv):
        job["phase"] = "uv"
        name, size, sha = table[_lip_plat()]
        arc = os.path.join(env_dir, name)
        _lip_fetch(job, LIP_UV_BASE + name, arc, size, sha, False)
        os.makedirs(os.path.dirname(uv), mode=0o700, exist_ok=True)
        if name.endswith(".zip"):
            import zipfile
            with zipfile.ZipFile(arc) as zf, zf.open("uv.exe") as src, open(uv, "wb") as fh:
                shutil.copyfileobj(src, fh)
        else:
            inner = name[:-len(".tar.gz")]
            _lip_extract_tar(arc, os.path.dirname(uv), only=inner + "/uv")
            os.replace(os.path.join(os.path.dirname(uv), inner, "uv"), uv)
            os.rmdir(os.path.join(os.path.dirname(uv), inner))
        os.chmod(uv, 0o700)
        os.remove(arc)
    return uv


def _lip_setup(job, root, variant, torch_pick):
    env_dir = os.path.join(root, "env")
    log = os.path.join(root, "setup.log")
    try:
        os.makedirs(env_dir, mode=0o700, exist_ok=True)
        with open(log, "w", encoding="utf-8"):
            pass
        uv = _lip_get_uv(job, env_dir, LIP_UV)
        code = _lip_code_dir(root)
        if not os.path.isfile(os.path.join(code, ".xc-ok")):
            job["phase"] = "code"
            arc = os.path.join(root, "code.tar.gz")
            _lip_fetch(job, LIP_CODE["url"], arc, LIP_CODE["size"], LIP_CODE["sha256"], False)
            shutil.rmtree(code, ignore_errors=True)
            _lip_extract_tar(arc, os.path.join(root, "code"))
            os.remove(arc)
            with open(os.path.join(code, ".xc-ok"), "w", encoding="utf-8") as fh:
                fh.write(LIP_COMMIT)
        if not _lip_ready(root):
            py = _lip_python(root)
            uenv = {"UV_PYTHON_INSTALL_DIR": os.path.join(env_dir, "python"), "UV_CACHE_DIR": os.path.join(env_dir, "cache"),
                    "UV_NO_CONFIG": "1", "UV_PYTHON_PREFERENCE": "only-managed",
                    "UV_HTTP_TIMEOUT": "300"}       # 預設30秒：慢的網路下載NVIDIA套件幾百MB的檔會逾時失敗
            job["phase"] = "venv"
            # 套件清單換過的舊環境整個重建：原地升級會留下清單已拿掉的套件（例如舊版torchaudio）
            if os.path.isfile(os.path.join(env_dir, "ready.json")):
                shutil.rmtree(os.path.join(env_dir, "venv"), ignore_errors=True)
                os.remove(os.path.join(env_dir, "ready.json"))
            if not os.path.isfile(py):
                _lip_run_step(job, [uv, "venv", "--python", LIP_PY, os.path.join(env_dir, "venv")], uenv, log)
            job["phase"] = "torch"
            _, cu, tv, tvv = torch_pick
            _lip_run_step(job, [uv, "pip", "install", "--python", py, "--index-url", f"https://download.pytorch.org/whl/{cu}",
                                f"torch=={tv}", f"torchvision=={tvv}"], uenv, log)
            job["phase"] = "pip"
            _lip_run_step(job, [uv, "pip", "install", "--python", py] + LIP_PIP, uenv, log)
            _lip_run_step(job, [uv, "pip", "install", "--python", py, "--no-deps"] + LIP_PIP_NODEPS, uenv, log)
            job["phase"] = "sage"
            sage = True
            try:
                _lip_run_step(job, [uv, "pip", "install", "--python", py, LIP_SAGE]
                              + ([LIP_TRITON_WIN] if OS == "windows" else []), uenv, log)
            except RuntimeError:
                sage = False
                job["warnings"].append("sage_install")
            job["phase"] = "check"
            rc, out, err = sh([py, "-I", "-c", "import torch;print(torch.__version__, torch.version.cuda, torch.cuda.is_available())"],
                              timeout=180)
            parts = (out or "").split()
            if rc or len(parts) < 3 or parts[2] != "True":
                raise RuntimeError("PyTorch裝好了但用不到顯示卡（torch.cuda.is_available()是False）：" + ((err or out or "").strip()[-200:]))
            save_json(os.path.join(env_dir, "ready.json"), {"torch": parts[0], "cuda": parts[1], "sage": sage, "pins": _lip_pins(),
                                                            "at": int(time.time())})
        job["phase"] = "models"
        for f in _lip_missing(root, variant):
            job["file"] = os.path.basename(f[0])
            _lip_fetch(job, _lip_url(f[1], f[2]), _lip_path(root, f[0]), f[3], f[4], not isinstance(f[1], str))
            job["files_done"] += 1
        job.update(state="done", phase="done", file=None, ended=int(time.time()))
    except _LipCancel:
        job.update(state="cancelled", error=None, ended=int(time.time()))
    except Exception as ex:  # noqa: BLE001
        msg = explain_oserror(ex) if isinstance(ex, OSError) else str(ex)
        job.update(state="failed", error=msg[:400], ended=int(time.time()))
    with _LIP_LOCK:
        _LIP["proc"] = None


def lip_setup(body):
    """一鍵準備：執行環境（uv、Python、PyTorch CUDA版與套件）＋上游程式碼＋選定版本的模型。可以取消、重按會接續。"""
    reg = registry()
    reasons, _warnings, hw = lip_hw(reg)
    if reasons:
        return 409, {"error": reasons[0], "reasons": reasons}
    v = str(body.get("variant") or "auto")
    variant = lip_variant_auto(hw) if v == "auto" else v
    if variant not in LIP_VARIANTS:
        return 400, {"error": "版本只有fp8（高品質）、q4（省記憶體）或auto（自動）"}
    plat = _lip_plat()
    if plat not in LIP_UV:
        return 409, {"error": "這台的處理器架構沒有對應的執行環境（要x86_64，Linux另支援aarch64）"}
    pick = lip_torch_pick(hw.get("driver"))
    root = lip_root(reg)
    if any(j.get("kind") == "lipsync" and j["state"] == "running" for j in sd_jobs_list()):
        return 409, {"error": "正在產對口型影片，等它完成或取消"}
    missing = _lip_missing(root, variant)
    part = sum(os.path.getsize(_lip_path(root, f[0]) + ".part") for f in missing if os.path.isfile(_lip_path(root, f[0]) + ".part"))
    need = sum(f[3] for f in missing) - part + (0 if _lip_ready(root) else LIP_ENV_GIB * GIB) \
        + (0 if os.path.isfile(os.path.join(_lip_code_dir(root), ".xc-ok")) else LIP_CODE["size"] * 3)
    os.makedirs(root, mode=0o700, exist_ok=True)
    free = disk_free(root)[0] * GIB
    if need + 2 * GIB > free:
        return 409, {"error": f"磁碟空間不夠：還要下載與安裝約{need / GIB:.1f} GiB，這裡只剩{free / GIB:.1f} GiB（{root}）。"
                              "請清出空間，或到「這台的設定」把模型存放區改到空間大的磁碟，對口型的資料夾會跟著搬過去",
                     "need_gib": round(need / GIB, 1), "free_gib": round(free / GIB, 1)}
    with _LIP_LOCK:
        if _LIP["setup"] and _LIP["setup"]["state"] == "running":
            return 409, {"error": "已經在準備了"}
        job = {"id": secrets.token_hex(4), "state": "running", "phase": "start", "variant": variant, "started": int(time.time()),
               "total_bytes": sum(f[3] for f in missing) - part
               + (0 if os.path.isfile(os.path.join(root, "env", "uv", "uv.exe" if OS == "windows" else "uv")) else LIP_UV[plat][1])
               + (0 if os.path.isfile(os.path.join(_lip_code_dir(root), ".xc-ok")) else LIP_CODE["size"]),
               "done_bytes": 0, "speed": None, "eta": None, "files": len(missing), "files_done": 0, "file": None,
               "need_gib": round(need / GIB, 1), "warnings": [], "error": None, "_cancel": False, "_speed": []}
        _LIP["setup"] = job
    save_json(os.path.join(root, "prefs.json"), {**_lip_prefs(root), "variant": variant})
    threading.Thread(target=_lip_setup, args=(job, root, variant, pick), daemon=True).start()
    return 200, {"ok": True, "id": job["id"], "variant": variant, "need_gib": job["need_gib"]}


def lip_setup_cancel():
    with _LIP_LOCK:
        job = _LIP["setup"]
        if not job or job["state"] != "running":
            return 409, {"error": "沒有在準備"}
        job["_cancel"] = True
    return 200, {"ok": True}


# ---- 上傳的人物畫面與聲音：先分塊傳到這台，產生時才拿來用。看檔頭判斷格式、限大小，存成隨機檔名

def _lip_ups():
    d = load_json(os.path.join(LIP_UP_DIR, "uploads.json"), {})
    return d if isinstance(d, dict) else {}


def _lip_ups_save(rows):
    os.makedirs(LIP_UP_DIR, mode=0o700, exist_ok=True)
    save_json(os.path.join(LIP_UP_DIR, "uploads.json"), rows)


def _lip_up_file(up, ext):
    os.makedirs(LIP_UP_DIR, mode=0o700, exist_ok=True)
    return _lip_path(LIP_UP_DIR, f"{up}.{ext}")


def _lip_up_prune(rows):
    now = time.time()
    for up, r in list(rows.items()):
        if now - r.get("at", 0) > LIP_UP_TTL:
            for x in (r.get("ext"), "part"):
                try:
                    os.remove(_lip_up_file(up, x))
                except (OSError, ValueError, TypeError):
                    pass
            rows.pop(up)


def lip_sniff(head, kind):
    """回 (副檔名, 種類)：kind＝media收圖片與影片、audio收聲音與有聲音的影片。認不得回 (None, None)。"""
    for ext, k, test in LIP_MAGIC:
        if test(head):
            if k in {"media": ("image", "video"), "audio": ("audio", "video"), "refaudio": ("audio", "video"),
                     "voice": ("audio", "video")}.get(kind, ("video",)):
                return ext, k
            return None, None
    return None, None


def lip_upload(body):
    kind = str(body.get("kind") or "")
    if kind not in LIP_UP_MAX:
        return 400, {"error": "上傳的種類只有：" + "、".join(LIP_UP_MAX)}
    try:
        offset, total = int(body.get("offset")), int(body.get("total"))
        data = base64.b64decode(str(body.get("b64") or ""), validate=True)
    except (TypeError, ValueError):
        return 400, {"error": "分塊的位置、大小或內容不對"}
    if total > LIP_UP_MAX[kind]:
        return 413, {"error": f"{LIP_UP_NAMES[kind]}最大{LIP_UP_MAX[kind] >> 20} MB" if kind != "voice"
                     else f"錄音或影片最大{LIP_UP_MAX[kind] >> 30} GB，更大的請先剪短，或只留聲音存成MP3"}
    if not data or len(data) > LIP_UP_CHUNK or total <= 0 or offset < 0 or offset + len(data) > total:
        return 400, {"error": "分塊的位置或大小不對"}
    by = str(body.get("by") or "")[:64]
    name = re.sub(r"[\x00-\x1f\x7f/\\]", "", str(body.get("name") or ""))[:120]
    with _LIP_UP_LOCK:
        rows = _lip_ups()
        if offset == 0:
            ext, mk = lip_sniff(data[:64], kind)
            if not ext:
                return 415, {"error": "人物畫面只收PNG、JPEG、WebP圖片或MP4、MOV、WebM、AVI影片" if kind == "media"
                             else "參考影片只收MP4、MOV、WebM、AVI" if kind in ("refvideo", "remake")
                             else "聲音只收MP3、WAV、FLAC、M4A、OGG，或有聲音的影片"}
            _lip_up_prune(rows)
            os.makedirs(LIP_UP_DIR, mode=0o700, exist_ok=True)
            if kind == "voice" and disk_free(LIP_UP_DIR)[0] * GIB < total * 2 + 2 * GIB:       # 處理時要放得下解開的聲音
                return 409, {"error": f"這台的磁碟快滿了，放不下這個檔案（只剩{disk_free(LIP_UP_DIR)[0]:.1f} GiB）。請先清出空間"}
            mine = sorted((u for u, x in rows.items() if x["by"] == by and x["kind"] == kind), key=lambda u: rows[u]["at"])
            for old in mine[:max(0, len(mine) - LIP_UP_PER_USER + 1)]:      # 每人最多留幾份，舊的先刪
                rows[old]["at"] = 0
            _lip_up_prune(rows)
            up = secrets.token_hex(8)
            rows[up] = {"by": by, "kind": kind, "ext": ext, "media_kind": mk, "name": name, "size": total, "got": 0,
                        "done": False, "at": int(time.time())}
        else:
            up = str(body.get("up") or "")
            r = rows.get(up) if re.fullmatch(r"[0-9a-f]{16}", up) else None
            if not r or r["by"] != by or r["kind"] != kind or r["size"] != total or r["got"] != offset or r["done"]:
                return 409, {"error": "這個上傳對不上（可能過期或順序錯了），請重新選檔"}
        part = _lip_up_file(up, "part")
        fd = os.open(part, os.O_WRONLY | os.O_CREAT | (os.O_TRUNC if offset == 0 else os.O_APPEND), 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        r = rows[up]
        r["got"] = offset + len(data)
        if r["got"] == total:
            os.replace(part, _lip_up_file(up, r["ext"]))
            r["done"] = True
        _lip_ups_save(rows)
    return 200, {"ok": True, "up": up, "done": r["done"], "media_kind": r["media_kind"], "got": r["got"]}


def _lip_up_get(up, by, admin):
    """自己的上傳（管理員看得到全部）。回紀錄或None。"""
    if not re.fullmatch(r"[0-9a-f]{16}", str(up or "")):
        return None
    r = _lip_ups().get(up)
    if not r or not r.get("done") or not (admin or r["by"] == by):
        return None
    return r


def lip_upload_preview(up, by, admin):
    r = _lip_up_get(up, by, admin)
    if not r:
        return 404, {"error": "沒有這個上傳"}
    f = _lip_up_file(up, r["ext"])
    if not os.path.isfile(f):
        return 404, {"error": "上傳的檔案不見了，請重新選檔"}
    if os.path.getsize(f) > 20 << 20:
        return 413, {"error": "檔案超過20 MB，不在網頁上預覽"}
    with open(f, "rb") as fh:
        data = base64.b64encode(fh.read()).decode()
    mime = {"jpg": "image/jpeg", "png": "image/png", "webp": "image/webp", "mp4": "video/mp4", "webm": "video/webm",
            "avi": "video/x-msvideo", "mp3": "audio/mpeg", "wav": "audio/wav", "flac": "audio/flac", "ogg": "audio/ogg"}[r["ext"]]
    return 200, {"mime": mime, "b64": data, "name": r["name"], "media_kind": r["media_kind"]}


def lip_reuse(body):
    """「複用」：把那件用過的人物畫面與聲音重新放進上傳區，設定照舊帶回去。"""
    jid = str(body.get("job") or "")
    by, admin = str(body.get("by") or "")[:64], bool(body.get("admin"))
    j = _sd_job(jid) if re.fullmatch(r"[0-9a-f]{8}", jid) else None
    if not j or j.get("kind") != "lipsync" or not (admin or j.get("by") == by):
        return 404, {"error": "沒有這件"}
    out = {}
    with _LIP_UP_LOCK:
        rows = _lip_ups()
        _lip_up_prune(rows)
        for k in ("media", "audio"):
            src = os.path.join(GEN_DIR, j.get(k) or "")
            if not j.get(k) or not os.path.isfile(src):
                return 404, {"error": "這件的原始素材已經不在了"}
            up, ext = secrets.token_hex(8), j[k].rsplit(".", 1)[1]
            shutil.copyfile(src, _lip_up_file(up, ext))
            rows[up] = {"by": by, "kind": k, "ext": ext, "media_kind": j.get("media_kind") if k == "media" else "audio",
                        "name": j.get(f"{k}_name") or j[k], "size": os.path.getsize(src), "got": os.path.getsize(src),
                        "done": True, "at": int(time.time())}
            out[k] = {"up": up, "media_kind": rows[up]["media_kind"], "name": rows[up]["name"]}
        _lip_ups_save(rows)
    keep = ("prompt", "negative", "size", "width", "height", "crop", "steps", "seed", "max_secs", "accel", "sage", "vocals", "variant")
    return 200, {"ok": True, **out, "settings": {k: j.get(k) for k in keep}}


# ---- 准入與產生

def lip_reserve_gib(h, w):
    """跟執行端compute_reserve_gib同一條公式（test_lipsync.py核對兩邊一致）。"""
    return 2.0 + 21 * (h // 16) * (w // 16) * 5120 * 2 * 24 / GIB


def lip_dims(body):
    """畫面尺寸：480P／720P用該檔位最大的一格估（素材比例在執行端才知道），自訂照填的。"""
    size = str(body.get("size") or "480")
    if size == "custom":
        w, h = int(body.get("width") or 0), int(body.get("height") or 0)
        if not (256 <= w <= 1920 and 256 <= h <= 1920):
            raise ValueError("自訂尺寸的寬高要在256～1920之間")
        return size, w - w % 16, h - h % 16
    if size not in ("480", "720"):
        raise ValueError("尺寸只有480P、720P或自訂")
    return size, *((896, 448) if size == "480" else (1280, 704))


def lip_admit(body, reg=None, hw_pools=None):
    reg = reg or registry()
    try:
        size, w, h = lip_dims(body)
    except (TypeError, ValueError) as ex:
        return {"allow": False, "reasons": [str(ex) or "尺寸要是數字"], "warnings": [], "plan": {}}
    reasons, warnings, hw = lip_hw(reg)
    root = lip_root(reg)
    variant = str(body.get("variant") or "") or (_lip_prefs(root).get("variant") or (lip_variant_auto(hw) if hw else "q4"))
    if variant not in LIP_VARIANTS:
        variant = "q4"
    plan = {"variant": variant, "gpu": None, "vram_cap_gib": None, "unified": bool(hw.get("unified"))}
    if reasons:
        return {"allow": False, "reasons": reasons, "warnings": warnings, "plan": plan}
    p = hw_pools or pools(reg, hardware())
    mm, fl = p["memory_model"], p["floors"]
    reserve = lip_reserve_gib(h, w)
    dit = LIP_DIT_GIB[variant]
    self_gib = 4.0                     # Python、PyTorch、CUDA執行階段與解碼中的影片
    detail = {}
    if mm == "unified_single":
        free = p["unified"]["free_gib"]
        need = dit + reserve + self_gib
        worst = round(free - need, 1)
        detail["unified"] = {"free": free, "need": round(need, 1), "worst": worst, "floor": fl["ram"]}
        if worst < fl["ram"]:
            reasons.append(f"記憶體不夠：產對口型要約{need:.0f} GiB，現在只剩{free:.0f} GiB，產的時候會剩{worst} GiB"
                           f"（低於{fl['ram']} GiB底線）。統一記憶體吃爆會把整台拖死；先停掉一個模型，或改用省記憶體版、480P")
    else:
        cards = p.get("gpus") or []
        card = max(cards, key=lambda c: c["free_gib"]) if cards else None
        vfree = card["free_gib"] if card else p.get("vram", {}).get("free_gib", 0)
        plan["gpu"] = str(card["id"]) if card and p.get("bindable", True) else None
        vneed = 1.5 + reserve                      # 區塊以外的權重＋推論的空間；區塊放不下的會輪流搬
        wv = round(vfree - vneed, 1)
        detail["vram"] = {"free": vfree, "need": round(vneed, 1), "worst": wv, "floor": fl["vram"]}
        plan["vram_cap_gib"] = max(1.0, round(vfree - fl["vram"], 1))
        if wv < fl["vram"]:
            reasons.append(f"顯存不夠：480P至少要約{vneed:.0f} GiB可用，現在只剩{vfree:.0f} GiB。先停掉這張卡上的模型" if size == "480"
                           else f"顯存不夠：這個尺寸至少要約{vneed:.0f} GiB可用，現在只剩{vfree:.0f} GiB。先停掉這張卡上的模型，或改用480P")
        elif vfree - vneed < dit and size != "480" and vfree < 24:
            warnings.append("顯存放不下整個主模型，會輪流把權重搬進顯示卡，比較慢")
        rfree = p["ram"]["free_gib"]
        rneed = max(dit, 8.0) + self_gib
        wr = round(rfree - rneed, 1)
        detail["ram"] = {"free": rfree, "need": round(rneed, 1), "worst": wr, "floor": fl["ram"]}
        if wr < fl["ram"] and SOFT_FLOOR and wr >= HARD_MIN_GIB:
            warnings.append(soft_note(wr, fl["ram"]))
        elif wr < fl["ram"]:
            reasons.append(f"系統記憶體不夠：載入高品質版要約{rneed:.0f} GiB，現在只剩{rfree:.0f} GiB，產的時候會剩{wr} GiB"
                           f"（低於{fl['ram']} GiB底線）；改用省記憶體版（Q4）" if variant == "fp8" else
                           f"系統記憶體不夠：載入省記憶體版要約{rneed:.0f} GiB，現在只剩{rfree:.0f} GiB，產的時候會剩{wr} GiB"
                           f"（低於{fl['ram']} GiB底線）")
    return {"allow": not reasons, "reasons": reasons, "warnings": warnings, "plan": plan, "pools": detail,
            "memory_model": mm, "need_gib": round(dit + reserve, 1)}


def _lip_install_runner(root, b64, sha, name="lipsync_runner.py", mark=LIP_RUNNER_MARK):
    """執行端由主控台從自己的安裝帶過來（不是從瀏覽器）：核對雜湊、檔頭標記、能編譯，才寫進那個功能的資料夾。"""
    try:
        data = base64.b64decode(str(b64 or ""), validate=True)
    except (TypeError, ValueError):
        return None
    if not data or len(data) > 1 << 20 or hashlib.sha256(data).hexdigest() != str(sha or ""):
        return None
    text = data.decode("utf-8", "replace")
    lines = text.split("\n", 2)
    if len(lines) < 3 or mark not in lines[1]:
        return None
    try:
        compile(text, name, "exec")
    except SyntaxError:
        return None
    path = _lip_path(root, f"runner/{name}")
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)
    os.replace(tmp, path)
    return path


def lip_check(body):
    """表單欄位：回整理好的參數；不合法丟ValueError（訊息直接給畫面）。"""
    size, w, h = lip_dims(body)
    prm = {"size": size, "width": w if size == "custom" else None, "height": h if size == "custom" else None}
    prm["prompt"] = _clean_text(body.get("prompt"), 2000, "提示詞", multiline=True) or "A person is talking naturally."
    prm["negative"] = _clean_text(body.get("negative"), 1000, "不要出現的內容", multiline=True)
    prm["accel"] = bool(body.get("accel", True))
    prm["sage"] = bool(body.get("sage", True))
    prm["vocals"] = "dry" if body.get("vocals") == "dry" else "separate"
    steps = int(body.get("steps") if body.get("steps") not in (None, "") else (4 if prm["accel"] else 40))
    if not 1 <= steps <= 80:
        raise ValueError("步數要在1～80之間")
    prm["steps"] = steps
    seed = int(body.get("seed") if body.get("seed") not in (None, "") else -1)
    if not -1 <= seed < 2 ** 31:
        raise ValueError("種子要在0～2147483647之間（-1＝隨機）")
    prm["seed"] = seed if seed >= 0 else secrets.randbelow(2 ** 31)
    secs = float(body.get("max_secs") or 0)
    if not 0 <= secs <= LIP_MAX_SECS:
        raise ValueError(f"只產前幾秒要在0～{LIP_MAX_SECS}之間（0＝整段聲音）")
    if 0 < secs < 4:
        raise ValueError("只產前幾秒至少要4秒")
    prm["max_secs"] = secs
    crop = body.get("crop")
    if crop:
        try:
            crop = {k: round(float(crop[k]), 4) for k in ("x", "y", "w", "h")}
        except (KeyError, TypeError, ValueError):
            raise ValueError("裁切框格式不對") from None
        if not (0 <= crop["x"] < 1 and 0 <= crop["y"] < 1 and 0.05 <= crop["w"] <= 1 and 0.05 <= crop["h"] <= 1
                and crop["x"] + crop["w"] <= 1.0001 and crop["y"] + crop["h"] <= 1.0001):
            raise ValueError("裁切框超出畫面")
    prm["crop"] = crop or None
    return prm


LIP_STAGE_PHASE = {"audio": "讀取聲音中", "vocals": "分離人聲中", "plan": "讀取聲音中", "text": "理解提示詞中", "clip": "讀取人物畫面中",
                   "load": "載入模型中", "ready": "載入模型中", "gen": "產生中", "decode": "解碼影片中", "mux": "合併原聲中",
                   "done": "完成"}
LIP_ERRORS = {"oom": "顯存不夠，產到一半停了：改用480P、省記憶體版，或先停掉這張卡上的其他模型",
              "audio_short": "聲音太短：至少要3.3秒",
              "cancelled": "已取消"}


def lip_apply_event(j, ev):
    """執行端的一筆進度套到工作上：階段、第幾段、步數、百分比、剩餘時間、提醒。"""
    st = ev.get("stage")
    if st:
        j["stage"] = st
        j["phase"] = LIP_STAGE_PHASE.get(st, j.get("phase"))
    if st == "plan":
        j.update(clips=ev.get("clips"), frames=ev.get("frames"), secs_out=ev.get("secs"))
    elif st == "text":
        j.update(width=ev.get("width"), height=ev.get("height"))
    elif st == "ready":
        j.update(total=(j.get("clips") or 1) * int(ev.get("steps") or j["steps"]), steps=int(ev.get("steps") or j["steps"]),
                 resident=ev.get("resident"), blocks=ev.get("blocks"))
    elif st == "gen":
        k, n, s, ss = int(ev["clip"]), int(ev["clips"]), int(ev["step"]), int(ev["steps"])
        j.update(clip=k, clips=n, step=(k - 1) * ss + s, total=n * ss, eta=ev.get("eta"),
                 pct=round(5 + 90 * ((k - 1) * ss + s) / (n * ss), 1))
    elif st == "decode":
        j["clip"] = ev.get("clip")
    elif st == "mux":
        j["pct"] = 97.0
    elif st == "done":
        j.update(pct=100.0, secs_out=ev.get("secs"), width=ev.get("width"), height=ev.get("height"))
        if not ev.get("accel") and j.get("accel"):
            j["accel"] = False
    if ev.get("warn"):
        j.setdefault("warnings", []).append({"sage_off": "sage-attention在這張卡上不能用，已改用一般注意力（慢一些）",
                                            "sage_missing": "這台沒有裝好sage-attention，已改用一般注意力（慢一些）",
                                            "accel_off": "加速LoRA套用失敗，已改成不加速（40步，慢很多）"}.get(ev["warn"], ev["warn"]))
    if ev.get("error"):
        j["_error"] = LIP_ERRORS.get(ev["error"]) or ("產生失敗：" + str(ev.get("detail") or "")[-300:])


def _lip_run(j, argv, env, mm, fl, work):
    log = _sd_log(j["id"])
    started = time.time()
    killed = None
    with open(log, "w", encoding="utf-8") as fh:
        try:
            kw = {"creationflags": 0x08000000 | 0x00000200} if OS == "windows" else {"start_new_session": True}
            proc = subprocess.Popen(own_scope(argv), stdout=fh, stderr=subprocess.STDOUT, env={**os.environ, **env}, **kw)
        except OSError as ex:
            j.update(state="failed", error=f"對口型啟動失敗：{explain_oserror(ex)}"[:400], ended=int(time.time()))
            _sd_jobs_save()
            return
        with _GEN_LOCK:
            _GEN["proc"] = proc
        pos, last_save = 0, 0
        while True:
            alive = proc.poll() is None
            with open(log, "rb") as rf:
                rf.seek(pos)
                chunk = rf.read()
            cut = chunk.rfind(b"\n") + 1
            pos += cut
            for line in chunk[:cut].decode("utf-8", "replace").splitlines():
                if line.startswith("@@XC "):
                    try:
                        lip_apply_event(j, json.loads(line[5:]))
                    except (ValueError, KeyError, TypeError):
                        pass
            if not alive:
                break
            rf_ = ram_pool()["free_gib"]
            if rf_ < (HARD_MIN_GIB if SOFT_FLOOR else fl["ram"]) and not killed:
                killed = (f"產的時候系統記憶體只剩{rf_:.1f} GiB，已中止，避免整台被拖死。"
                          "請改用省記憶體版、480P，或先停掉一個模型")
            if j["_cancel"] and not killed:
                killed = "已取消"
            if killed:
                kill_tree(proc.pid)
            if time.time() - last_save > 5:
                _sd_jobs_save()
                last_save = time.time()
            time.sleep(1)
        rc = proc.returncode
    with _GEN_LOCK:
        _GEN["proc"] = None
    j["secs"] = round(time.time() - started, 1)
    j["ended"] = int(time.time())
    out = os.path.join(GEN_DIR, j["out"])
    if killed:
        j.update(state="cancelled" if killed == "已取消" else "failed", error=killed)
    elif rc != 0 or not os.path.isfile(out) or not os.path.getsize(out):
        tail = [x for x in tail_lines(log, 12) if x.strip() and not x.startswith("@@XC ")]
        j.update(state="failed", error=j.pop("_error", None)
                 or (f"對口型結束碼{rc}：{tail[-1][-240:]}" if tail else f"對口型結束碼{rc}，沒有任何輸出"))
    else:
        j.update(state="done", phase="完成", pct=100.0, bytes=os.path.getsize(out))
    j.pop("_error", None)
    shutil.rmtree(work, ignore_errors=True)
    _sd_jobs_save()


def lip_generate(body):
    reg = registry()
    root = lip_root(reg)
    st = lip_status()[1]
    if not st["supported"]:
        return 409, {"error": st["reasons"][0]}
    if not st["env"] or not st["code"]:
        return 409, {"error": "這台還沒準備好對口型的環境，請管理者先按「一鍵準備」"}
    try:
        prm = lip_check(body)
    except (TypeError, ValueError) as ex:
        return 400, {"error": str(ex) or "步數、種子與秒數要是數字"}
    variant = str(body.get("variant") or st["variant"])
    if variant not in LIP_VARIANTS or not st["variants"][variant]["ready"]:
        return 409, {"error": "這個版本的模型還沒下載齊，請管理者到「一鍵準備」下載"}
    by, admin = str(body.get("by") or "")[:64], bool(body.get("admin"))
    media, audio = _lip_up_get(body.get("media"), by, admin), _lip_up_get(body.get("audio"), by, admin)
    if not media or media["kind"] != "media":
        return 400, {"error": "要先上傳人物的照片或影片"}
    if not audio or audio["kind"] != "audio":
        return 400, {"error": "要先上傳聲音"}
    runner = _lip_install_runner(root, body.get("runner_b64"), body.get("runner_sha256"))
    if not runner:
        return 400, {"error": "主控台帶來的執行端檔案核對不過，請更新主控台"}
    sd_jobs_list()
    with _GEN_LOCK:
        if _GEN["proc"] is not None or any(j["state"] == "running" for j in _GEN["jobs"]):
            return 409, {"error": "一次只產一件：前一件還在產，等它完成或取消", "busy": True}
    with _LIP_LOCK:
        if _LIP["setup"] and _LIP["setup"]["state"] == "running":
            return 409, {"error": "正在準備對口型的環境，等它完成"}
    verdict = lip_admit({**prm, "variant": variant}, reg)
    if not verdict["allow"]:
        return 409, {"error": "擋下來了", "admit": verdict}
    os.makedirs(GEN_DIR, mode=0o700, exist_ok=True)
    jid = secrets.token_hex(4)
    gen = os.path.realpath(GEN_DIR)
    kept = {}
    with _LIP_UP_LOCK:
        rows = _lip_ups()
        for k, r, up in (("media", media, body.get("media")), ("audio", audio, body.get("audio"))):
            name = f"{jid}-{k}.{LIP_EXT[r['ext']]}"       # 副檔名查固定表換成常數，檔名不受請求內容左右
            dst = os.path.realpath(os.path.join(gen, name))
            if not dst.startswith(gen + os.sep):
                return 400, {"error": "素材檔名不對"}
            os.replace(_lip_up_file(up, r["ext"]), dst)
            rows.pop(up, None)
            kept[k] = name
        _lip_ups_save(rows)
    work = _lip_path(root, f"work/{jid}")
    os.makedirs(work, mode=0o700, exist_ok=True)
    job_file = os.path.join(work, "job.json")
    out = f"{jid}.mp4"
    save_json(job_file, {"code_dir": _lip_code_dir(root), "models_dir": root, "variant": variant, "work": work,
                         "media": os.path.join(gen, kept["media"]), "media_kind": media["media_kind"],
                         "audio": os.path.join(gen, kept["audio"]), "out": os.path.join(gen, out),
                         "vram_cap_gib": verdict["plan"].get("vram_cap_gib"), "unified": verdict["plan"].get("unified"), **prm})
    argv = [_lip_python(root), "-u", runner, job_file]
    env = {**(visible_env([verdict["plan"]["gpu"]], nvidia=True) if verdict["plan"].get("gpu") is not None else {}),
           "PYTHONNOUSERSITE": "1", "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True"}
    j = {"id": jid, "model": "infinitetalk", "title": "對口型影片", "kind": "lipsync", **prm, "variant": variant, "out": out,
         "media": kept["media"], "audio": kept["audio"], "media_kind": media["media_kind"],
         "media_name": media["name"], "audio_name": audio["name"], "state": "running", "phase": "讀取聲音中", "stage": "audio",
         "step": 0, "total": 0, "pct": 0.0, "eta": None, "clip": 0, "clips": None, "created": int(time.time()),
         "warnings": list(verdict["warnings"]), "error": None, "_cancel": False, "by": by}
    with _GEN_LOCK:
        if _GEN["proc"] is not None or any(x["state"] == "running" for x in _GEN["jobs"]):
            return 409, {"error": "一次只產一件：前一件還在產，等它完成或取消", "busy": True}
        _GEN["jobs"].insert(0, j)
        _sd_trim_locked()
    _sd_jobs_save()
    p = pools(reg, hardware())
    threading.Thread(target=_lip_run, args=(j, argv, env, p["memory_model"], p["floors"], work), daemon=True).start()
    return 200, {"ok": True, "id": jid, "admit": verdict}


# ---------------------------------------------------------------- 語音：轉文字、念文字、複製聲音、分離與去雜音
# 跟對口型同一種做法：獨立的Python環境、套件與模型固定版本並核對雜湊、執行端（voice_runner.py）由主控台帶過來。
# 不同的是全部用處理器就能跑，Windows、Mac、Linux都能用；Apple晶片轉文字另外走顯示核心（快三倍以上）。
# 套件清單是主控台的voice_requirements.json（含每個輪檔的雜湊），同樣由主控台帶來，雜湊對得上才安裝。

VOICE_REQ_SHA = "8681167e358cac0f25a03e972245d9c7cee08eb7ef8fb2c35a8a0d1f995eacb4"
VOICE_UV = {**LIP_UV,
            "darwin-aarch64": ("uv-aarch64-apple-darwin.tar.gz", 14775736, "9e859ab62a9ad9a37ad8f33bb6982fd1529f1d6cd166355b77eb30fec703a5e5"),
            "darwin-x86_64": ("uv-x86_64-apple-darwin.tar.gz", 17690728, "3d03adbdd9f943190a6cc21042396d084f5389a2f2fdeea947616ed8f39d90f5"),
            "windows-aarch64": ("uv-aarch64-pc-windows-msvc.zip", 15906291, "c01879cbb34ff21add63abe9a3ff44ce164eebf630b559b9a0fc3776604a86b9")}
VOICE_RUNNER_MARK = "xconsole-voice-runner"
VOICE_ENV_GIB = 1.2                # 裝好約0.4 GiB，安裝過程的暫存另外要一倍多
VOICE_DIR = os.path.join(STATE_DIR, "voice")
_SHERPA = "https://github.com/k2-fsa/sherpa-onnx/releases/download/"
_TW_TURBO = ("xCloudinfo/Whisper-Large-v3-Turbo-xVITA-zhTW", "a5804e440c8156f0800ded87106067a97a5c59bb")
_TW_LARGE = ("xCloudinfo/Whisper-Large-v3-xVITA-zhTW", "3cb02c7a66366b194593ae74e384cc75db4993d0")
_FW_SMALL = ("Systran/faster-whisper-small", "536b0662742c02347bc0e980a01041f333bce120")
_FW_BASE = ("Systran/faster-whisper-base", "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66")
_CHATTER = ("Masterx/chatterbox-multilingual-v3-ONNX", "19b94afe41de738624b2f3afc75b4cd56221fbeb")
# files：(存放位置, 來源, 檔內路徑, 大小, 雜湊)；位置是 @ 的是壓縮檔，解開後刪掉。ram_gib是實測的尖峰再加一點
VOICE_PARTS = {
    "asr-turbo": {
        "title": "xVITA繁中語音辨識（快速版）", "use": "語音轉文字，台灣口音與用詞最準，速度也快", "by": "云碩科技（以OpenAI Whisper微調）",
        "country": "台灣", "license": "MIT", "ram_gib": 2.8, "files": [
            ("config.json", _TW_TURBO, "ct2/config.json", 2263, "b0253ea6c0d3bea6b1e19e91a02acfd3b53f4467362efcb5a3e6b16c9b3a9b7e"),
            ("model.bin", _TW_TURBO, "ct2/model.bin", 1617884929, "c7e117c186ae54b0abd6b6c8fd38526e46bb169557bce88ef9d61d6091a86404"),
            ("preprocessor_config.json", _TW_TURBO, "ct2/preprocessor_config.json", 316,
             "02051956d42fbab481cba9b17d28c2019c5e15cefde01699a0253e75a130d648"),
            ("tokenizer.json", _TW_TURBO, "ct2/tokenizer.json", 3931381, "095f6f9eb0da3443d7170331cac661a24f792f8030ed0c683252a786b43dd914"),
            ("vocabulary.json", _TW_TURBO, "ct2/vocabulary.json", 1068114, "c69260f2ab26d659b7c398f9a2b2b48ed0df16c3b47d7326782fd9cba71690c1")]},
    "asr-large": {
        "title": "xVITA繁中語音辨識（完整版）", "use": "語音轉文字，口音重或雜音多的錄音用；比快速版慢好幾倍", "by": "云碩科技（以OpenAI Whisper微調）",
        "country": "台灣", "license": "Apache-2.0", "ram_gib": 5.0, "files": [
            ("config.json", _TW_LARGE, "ct2/config.json", 2394, "git:75336feae814999bae6ccccdecf177639ffc6f9d"),
            ("model.bin", _TW_LARGE, "ct2/model.bin", 3087284237, "8bcd8e98dc699a890e81a66d4c0213b15c11549149238cbd938f96ed545ef84d"),
            ("preprocessor_config.json", _TW_LARGE, "ct2/preprocessor_config.json", 316, "git:d5b0c6354f769b87e4d7d27f1607a545782cb6cd"),
            ("tokenizer.json", _TW_LARGE, "ct2/tokenizer.json", 3931381, "git:967430f1e7430d9ab29bbb2aed37710ecc10ab08"),
            ("vocabulary.json", _TW_LARGE, "ct2/vocabulary.json", 1068114, "git:0adcd01e7c237205d593b707e66dd5d7bc785d2d")]},
    "asr-small": {
        "title": "Whisper Small", "use": "語音轉文字，記憶體8 GB左右的電腦用", "by": "OpenAI（SYSTRAN轉檔）",
        "country": "美國", "license": "MIT", "ram_gib": 1.3, "files": [
            ("config.json", _FW_SMALL, "config.json", 2370, "b55496ac7940a7ae47d2c01eab40edfd8701feec1229d9cce3b40014383fb828"),
            ("model.bin", _FW_SMALL, "model.bin", 483546902, "3e305921506d8872816023e4c273e75d2419fb89b24da97b4fe7bce14170d671"),
            ("tokenizer.json", _FW_SMALL, "tokenizer.json", 2203239, "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab"),
            ("vocabulary.txt", _FW_SMALL, "vocabulary.txt", 459861, "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913")]},
    "asr-base": {
        "title": "Whisper Base", "use": "語音轉文字，舊電腦用；檔案最小，錯字多一些", "by": "OpenAI（SYSTRAN轉檔）",
        "country": "美國", "license": "MIT", "ram_gib": 0.8, "files": [
            ("config.json", _FW_BASE, "config.json", 2309, "git:867cf1a0fece1394e01d55e287ba2f09a577c046"),
            ("model.bin", _FW_BASE, "model.bin", 145217532, "d01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9"),
            ("tokenizer.json", _FW_BASE, "tokenizer.json", 2203239, "fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab"),
            ("vocabulary.txt", _FW_BASE, "vocabulary.txt", 459861, "34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913")]},
    "diar": {
        "title": "Nemotron 3 Diarization", "use": "分辨說話的人，最多8位", "by": "NVIDIA", "country": "美國", "license": "OpenMDW-1.1", "ram_gib": 0.9,
        "files": [("@", _SHERPA + "speaker-segmentation-models/sherpa-onnx-nemotron-3-diarization-int8-2026-12-21.tar.bz2", "", 67813246,
                   "cbc655c4bead88b20d4b229b84db6084631a1699170d3c8c5ea38bfa3e5ccf53")]},
    "tts-zh": {
        "title": "Kokoro 82M v1.1", "use": "念中文與英文，一百種聲音", "by": "hexgrad", "country": "美國", "license": "Apache-2.0", "ram_gib": 1.1,
        "files": [("@", _SHERPA + "tts-models/kokoro-multi-lang-v1_1.tar.bz2", "", 364828737,
                   "6875844c082121da6e448dcb1e7f22f579042589e48611907a7d4913e88bed62")]},
    "tts-jk": {
        "title": "Supertonic 3", "use": "念日文與韓文（也能念英文），十種聲音", "by": "Supertone", "country": "韓國",
        "license": "OpenRAIL-M（可商用；不得冒充他人，要標明是機器產生的）", "ram_gib": 0.7,
        "files": [("@", _SHERPA + "tts-models/sherpa-onnx-supertonic-3-tts-int8-2026-05-11.tar.bz2", "", 128774318,
                   "82fa96f91c4ef8abaae3a14a3f4153facf88bed821d1f7331cec2700f432c427")]},
    "clone": {
        "title": "Chatterbox Multilingual V3", "use": "用幾秒的錄音當參考，念出你打的字", "by": "Resemble AI", "country": "美國", "license": "MIT",
        "ram_gib": 2.9, "files": [
            ("tokenizer.json", _CHATTER, "tokenizer.json", 72765, "8763bb615f5e0ad49fbb53b65d371e37961f64bb0a55b96c0205f4a59ba5be13"),
            ("Cangjie5_TC.json", ("onnx-community/chatterbox-multilingual-ONNX", "452d3f434aa592098f1eedac9099f33642ab2da5"), "Cangjie5_TC.json", 1920163,
             "7073fd9de919443ae88e0bd2449917a65fe54898a4413ed1edcc4b67f28bce8c"),
            ("onnx/speech_encoder.onnx", _CHATTER, "onnx/speech_encoder.onnx", 1204600,
             "012a9583c0a9560afa11307b585f1e799fca0e1701bdae53fa34766da78f8eae"),
            ("onnx/speech_encoder.onnx_data", _CHATTER, "onnx/speech_encoder.onnx_data", 591274880,
             "f1f663a1a03aa885f8f0fcaa730dd8dfbce8caad514093b13c9682a4a2842990"),
            ("onnx/embed_tokens.onnx", _CHATTER, "onnx/embed_tokens.onnx", 17616,
             "c8dd692ee8dfc9099baf39c8074e9bcc0a760e8c25ae1cac4a8c62c7cf4536bc"),
            ("onnx/embed_tokens.onnx_data", _CHATTER, "onnx/embed_tokens.onnx_data", 68808704,
             "d263116bec8ae582953c99bdffa9ecd53914d1ae2732da8455e361ed5baa2a9a"),
            ("onnx/language_model_q4.onnx", _CHATTER, "onnx/language_model_q4.onnx", 228633,
             "91846c24706116f87b39aac5b13aa1a67243b6f973bc433327d143b8eff9fde6"),
            ("onnx/language_model_q4.onnx_data", _CHATTER, "onnx/language_model_q4.onnx_data", 353621248,
             "621a963492f871ccc841592c6ca117bf88dbea4c0c25d61be4391197c8b878b0"),
            ("onnx/conditional_decoder.onnx", _CHATTER, "onnx/conditional_decoder.onnx", 6371670,
             "f494d8fed14f269e969a58ccbd627cdfb5eb889d0816c7fde09621fdcb160128"),
            ("onnx/conditional_decoder.onnx_data", _CHATTER, "onnx/conditional_decoder.onnx_data", 533970816,
             "f41f149c1a30c273133739e873294e28dbc3c4ae6376b0a501e9cd21de286835")]},
    "separate": {
        "title": "HTDemucs（人聲）", "use": "把人聲跟伴奏分開", "by": "Meta（StemSplit轉檔）", "country": "美國", "license": "MIT", "ram_gib": 2.7,
        "files": [("vocals.onnx", ("StemSplitio/htdemucs-ft-vocals-onnx", "2ef0d757d3e226d0da85fb8c71514f464fcabdd0"),
                   "htdemucs_ft_vocals_fp16weights.onnx", 165612636, "0cbe651f535415c9d26a7bb614f7d322dd5a080fa0298f2e50f478030a994dce")]},
    "denoise": {
        "title": "DPDFNet", "use": "去掉冷氣、風聲、電流聲這類雜音", "by": "Ceva", "country": "以色列", "license": "Apache-2.0", "ram_gib": 0.5,
        "files": [("dpdfnet2_48khz_hr.onnx", _SHERPA + "speech-enhancement-models/dpdfnet2_48khz_hr.onnx", "", 10596848,
                   "0b399f8a58dc4d70d8cd97541f5c39869406145193b957d00a03b66070944928")]},
}
VOICE_ASR_ORDER = ("asr-turbo", "asr-large", "asr-small", "asr-base")
VOICE_LANE = {"asr": "long", "separate": "long", "denoise": "long", "tts": "say", "clone": "say"}
VOICE_MAX_SECS = {"asr": 6 * 3600, "separate": 3600, "denoise": 3 * 3600}
VOICE_TEXT_MAX = 20000
VOICE_CLONE_TEXT_MAX = 5000
VOICE_QUEUE_MAX = 5
VOICE_KEEP = 50
VOICE_REFS_MAX = 20
VOICE_FILE_CHUNK = 4 << 20
VOICE_ASR_LANGS = ("", "zh", "en", "ja", "ko", "yue", "vi", "th", "id", "fr", "de", "es")
VOICE_JK_LANGS = ("ja", "ko", "en")
VOICE_CLONE_LANGS = ("zh", "en", "ja", "ko", "fr", "de", "es", "it", "pt")


def _voice_catalog():
    """可選的聲音。中文挑的是逐一念過再轉回文字、一個字都沒錯的，音高分散；其餘放「更多聲音」。"""
    rows = []

    def add(engine, sid, sex, tone, pick, langs):
        rows.append({"id": f"{engine}:{sid}", "sex": sex, "tone": tone, "pick": pick, "langs": langs})
    for sid, tone in ((3, "bright"), (22, "low"), (7, "mid"), (14, "bright"), (40, "high"), (52, "bright"), (51, "mid"), (54, "high")):
        add("kokoro", sid, "f", tone, True, ["zh", "en"])
    for sid, tone in ((60, "low"), (72, "deep"), (58, "low"), (69, "mid"), (59, "mid"), (94, "mid"), (76, "bright"), (99, "high")):
        add("kokoro", sid, "m", tone, True, ["zh", "en"])
    for sid, tone in ((0, "us"), (1, "us"), (2, "uk")):
        add("kokoro", sid, "f", tone, True, ["en"])
    # 念錯的字明顯比較多的（轉回文字的字錯率5%以上）不列
    worse = {0, 1, 2, 26, 38, 45, 46, 71, 81, 92, 95, 97}
    seen = {r["id"] for r in rows}
    for sid in range(3, 103):
        if sid not in worse and f"kokoro:{sid}" not in seen:
            add("kokoro", sid, "f" if sid < 58 else "m", "", False, ["zh", "en"])
    for sid, tone in ((0, "mid"), (1, "bright"), (2, "mid"), (3, "mid"), (4, "low")):
        add("super", sid, "f", tone, True, ["ja", "ko", "en"])
    for sid, tone in ((8, "mid"), (5, "bright"), (7, "low"), (9, "deep"), (6, "deep")):
        add("super", sid, "m", tone, True, ["ja", "ko", "en"])
    return rows


VOICE_VOICES = _voice_catalog()
_VOICE = {"setup": None, "jobs": None, "proc": {}}
_VOICE_LOCK = threading.RLock()


def voice_root(reg=None):
    """跟文字模型同一層的voice資料夾，換存放區時跟著換。"""
    g = gguf_root(reg).rstrip("/")
    return os.path.join(os.path.dirname(g) or HOME, "voice")


def _mac_major():
    rc, out, _ = sh(["sw_vers", "-productVersion"], timeout=10)
    m = re.match(r"(\d+)", out or "") if rc == 0 else None
    return int(m.group(1)) if m else None


def _voice_reasons():
    """這台不能用語音的原因（空的就是可以）。"""
    plat = _lip_plat()
    if plat not in VOICE_UV:
        return ["這台的處理器架構沒有對應的執行環境（要x86_64或ARM 64位元）"]
    if OS == "darwin":
        need, have = (14 if plat.endswith("aarch64") else 13), _mac_major()
        if have and have < need:
            return [f"這台是macOS {have}，語音功能要的套件從macOS {need}開始支援；請先更新macOS，或改用另一台電腦做語音"]
    return []


def _voice_python(root):
    return os.path.join(root, "env", "venv", "Scripts", "python.exe") if OS == "windows" else os.path.join(root, "env", "venv", "bin", "python")


def _voice_env_ok(root):
    d = load_json(os.path.join(root, "env", "ready.json"), {})
    return isinstance(d, dict) and d.get("req") == VOICE_REQ_SHA and os.path.isfile(_voice_python(root))


def _voice_pin(part):
    return hashlib.sha256(json.dumps([f[3:] for f in VOICE_PARTS[part]["files"]]).encode()).hexdigest()[:16]


def _voice_part_ok(root, part):
    try:
        with open(os.path.join(root, "parts", part, ".xc-ok"), encoding="utf-8") as fh:
            return fh.read().strip() == _voice_pin(part)
    except OSError:
        return False


def _voice_part_bytes(part):
    """(下載多少, 裝好占多少)：壓縮檔解開約是1.5倍。"""
    files = VOICE_PARTS[part]["files"]
    return sum(f[3] for f in files), sum(int(f[3] * 1.5) if f[0] == "@" else f[3] for f in files)


def _voice_free(root):
    near = root
    while not os.path.isdir(near) and os.path.dirname(near) != near:
        near = os.path.dirname(near)
    try:
        return disk_free(near)[0]
    except OSError:
        return None


def _voice_mps(part):
    return OS == "darwin" and platform_machine() == "arm64" and part in ("asr-turbo", "asr-large") and metal_ok()


def voice_status():
    root = voice_root()
    reasons = _voice_reasons()
    parts = {}
    for k, p in VOICE_PARTS.items():
        down, _ = _voice_part_bytes(k)
        parts[k] = {**{f: p[f] for f in ("title", "use", "by", "country", "license", "ram_gib")}, "mb": round(down / 1e6),
                    "ready": _voice_part_ok(root, k)}
    with _VOICE_LOCK:
        setup = {k: v for k, v in (_VOICE["setup"] or {}).items() if not k.startswith("_")} or None
    env = _voice_env_ok(root)
    asr = next((k for k in VOICE_ASR_ORDER if parts[k]["ready"]), None)
    total = ram_pool()["total_gib"]
    return 200, {"supported": not reasons, "reasons": reasons, "env": env, "env_gib": VOICE_ENV_GIB, "root": root, "disk_free_gib": _voice_free(root),
                 "parts": parts, "setup": setup, "voices": VOICE_VOICES, "asr_auto": asr,
                 "asr_suggest": "asr-turbo" if total >= 12 else "asr-small" if total >= 7 else "asr-base",
                 "langs": {"asr": VOICE_ASR_LANGS, "jk": VOICE_JK_LANGS, "clone": VOICE_CLONE_LANGS},
                 "limits": {"text": VOICE_TEXT_MAX, "clone_text": VOICE_CLONE_TEXT_MAX, "upload": LIP_UP_MAX["voice"], "keep": VOICE_KEEP},
                 "ready": {"asr": env and bool(asr), "tts": env and (parts["tts-zh"]["ready"] or parts["tts-jk"]["ready"]),
                           "clone": env and parts["clone"]["ready"], "separate": env and parts["separate"]["ready"],
                           "denoise": env and parts["denoise"]["ready"]}}


def _voice_env(job, env_dir, req_path, log):
    """裝執行環境：uv→Python 3.12→套件（每個輪檔都核對雜湊、不在這台編譯）。"""
    uv = _lip_get_uv(job, env_dir, VOICE_UV)
    venv = os.path.join(env_dir, "venv")
    uenv = {"UV_PYTHON_INSTALL_DIR": os.path.join(env_dir, "python"), "UV_CACHE_DIR": os.path.join(env_dir, "cache"),
            "UV_NO_CONFIG": "1", "UV_PYTHON_PREFERENCE": "only-managed", "UV_HTTP_TIMEOUT": "300"}
    job["phase"] = "venv"
    shutil.rmtree(venv, ignore_errors=True)
    _lip_run_step(job, [uv, "venv", "--python", LIP_PY, venv], uenv, log)
    job["phase"] = "pip"
    py = _voice_python(os.path.dirname(env_dir))
    _lip_run_step(job, [uv, "pip", "install", "--python", py, "--require-hashes", "--only-binary", ":all:", "-r", req_path], uenv, log)
    job["phase"] = "check"
    rc, out, err = sh([py, "-I", "-c", "import av,ctranslate2,faster_whisper,janome,numpy,onnxruntime,opencc,sherpa_onnx;print('ok')"], timeout=300)
    if rc or "ok" not in (out or ""):
        raise RuntimeError("套件裝好了但載入失敗：" + ((err or out or "").strip()[-240:]))
    shutil.rmtree(os.path.join(env_dir, "cache"), ignore_errors=True)


def _voice_install_part(job, root, part):
    final, tmp = _lip_path(root, f"parts/{part}"), _lip_path(root, f"parts/{part}.tmp")
    os.makedirs(tmp, mode=0o700, exist_ok=True)
    for rel, src, path, size, want in VOICE_PARTS[part]["files"]:
        job["file"] = os.path.basename(path or src)
        dest = _lip_path(tmp, "archive.part-done" if rel == "@" else rel)
        if os.path.isfile(dest) and os.path.getsize(dest) == size and _lip_hash_ok(dest, want):
            job["done_bytes"] += size
        else:
            _lip_fetch(job, _lip_url(src, path), dest, size, want, not isinstance(src, str))
        if rel == "@":
            job["phase"] = "unpack"
            box = os.path.join(tmp, "unpack")
            shutil.rmtree(box, ignore_errors=True)
            os.makedirs(box, mode=0o700)
            _lip_extract_tar(dest, box)
            inner = os.listdir(box)
            src_dir = os.path.join(box, inner[0]) if len(inner) == 1 and os.path.isdir(os.path.join(box, inner[0])) else box
            for name in os.listdir(src_dir):
                os.replace(os.path.join(src_dir, name), os.path.join(tmp, name))
            shutil.rmtree(box, ignore_errors=True)
            os.remove(dest)
            job["phase"] = "models"
    with open(os.path.join(tmp, ".xc-ok"), "w", encoding="utf-8") as fh:
        fh.write(_voice_pin(part))
    shutil.rmtree(final, ignore_errors=True)
    os.replace(tmp, final)


def _voice_setup(job, root, parts, req):
    log = os.path.join(root, "setup.log")
    env_dir = os.path.join(root, "env")
    try:
        os.makedirs(env_dir, mode=0o700, exist_ok=True)
        with open(log, "w", encoding="utf-8"):
            pass
        if not _voice_env_ok(root):
            req_path = os.path.join(env_dir, "requirements.txt")
            with open(req_path, "wb") as fh:
                fh.write(req)
            _voice_env(job, env_dir, req_path, log)
            save_json(os.path.join(env_dir, "ready.json"), {"req": VOICE_REQ_SHA, "at": int(time.time())})
        job["phase"] = "models"
        for part in parts:
            job["part"] = part
            if not _voice_part_ok(root, part):
                _voice_install_part(job, root, part)
            job["files_done"] += 1
        job.update(state="done", phase="done", file=None, ended=int(time.time()))
    except _LipCancel:
        job.update(state="cancelled", error=None, ended=int(time.time()))
    except Exception as ex:  # noqa: BLE001
        job.update(state="failed", error=(explain_oserror(ex) if isinstance(ex, OSError) else str(ex))[:400], ended=int(time.time()))


def voice_setup(body):
    """準備語音功能：執行環境加上選到的元件。可以取消，重按會接著下載。"""
    reasons = _voice_reasons()
    if reasons:
        return 409, {"error": reasons[0]}
    parts = body.get("parts")
    if not isinstance(parts, list) or not parts or any(p not in VOICE_PARTS for p in parts):
        return 400, {"error": "要準備的項目不對"}
    try:
        req = base64.b64decode(str(body.get("req_b64") or ""), validate=True)
    except ValueError:
        req = b""
    if hashlib.sha256(req).hexdigest() != VOICE_REQ_SHA:
        return 409, {"error": "主控台跟這台代理的版本不一樣，語音功能的套件清單對不起來。請到「這台的設定」更新代理再試一次"}
    root = voice_root()
    todo = [p for p in VOICE_PARTS if p in parts and not _voice_part_ok(root, p)]
    down = sum(_voice_part_bytes(p)[0] for p in todo)
    env_ok = _voice_env_ok(root)
    # 壓縮檔解開時兩份並存，要多留一份的空間
    need = sum(_voice_part_bytes(p)[1] for p in todo) + max([f[3] for p in todo for f in VOICE_PARTS[p]["files"] if f[0] == "@"], default=0) \
        + (0 if env_ok else VOICE_ENV_GIB * GIB)
    os.makedirs(root, mode=0o700, exist_ok=True)
    free = disk_free(root)[0] * GIB
    if need + 2 * GIB > free:
        return 409, {"error": f"磁碟空間不夠：要約{need / GIB:.1f} GiB再留2 GiB，這裡只剩{free / GIB:.1f} GiB（{root}）。"
                              "請清出空間，或到「這台的設定」把模型存放區改到空間大的磁碟，語音的資料夾會跟著換過去"}
    with _VOICE_LOCK:
        if _VOICE["setup"] and _VOICE["setup"]["state"] == "running":
            return 409, {"error": "已經在準備了"}
        job = {"id": secrets.token_hex(4), "state": "running", "phase": "start", "parts": todo, "part": None, "started": int(time.time()),
               "total_bytes": down + (0 if env_ok else VOICE_UV[_lip_plat()][1]), "done_bytes": 0, "speed": None, "eta": None,
               "files": len(todo), "files_done": 0, "file": None, "error": None, "_cancel": False, "_speed": []}
        _VOICE["setup"] = job
    threading.Thread(target=_voice_setup, args=(job, root, todo, req), daemon=True).start()
    return 200, {"ok": True, "id": job["id"]}


def voice_setup_cancel():
    with _VOICE_LOCK:
        job = _VOICE["setup"]
        if not job or job["state"] != "running":
            return 409, {"error": "沒有在準備"}
        job["_cancel"] = True
    return 200, {"ok": True}


def voice_delete(body):
    """刪掉一個元件；part給env＝連執行環境一起移除。有人正在用就不刪。"""
    part = str(body.get("part") or "")
    if part not in VOICE_PARTS and part != "env":
        return 400, {"error": "沒有這個項目"}
    root = voice_root()
    with _VOICE_LOCK:
        if _VOICE["setup"] and _VOICE["setup"]["state"] == "running":
            return 409, {"error": "正在準備，等它完成或取消"}
        if any(j["state"] in ("running", "queued") and (part == "env" or part in j.get("parts", [])) for j in _voice_rows()):
            return 409, {"error": "有工作正在用它，等做完或取消再刪"}
        for d in ((f"parts/{part}", f"parts/{part}.tmp") if part != "env" else ("env", "parts")):
            shutil.rmtree(_lip_path(root, d), ignore_errors=True)
    return 200, {"ok": True}


# ---- 准入與工作

def voice_admit(task, prm):
    """記憶體夠不夠：用實測的尖峰算做的時候最壞剩多少。另一條車道剛開始載入的那件也算進去。"""
    parts = _voice_parts_of(task, prm)
    need = sum(VOICE_PARTS[p]["ram_gib"] for p in parts)
    with _VOICE_LOCK:
        loading = sum(sum(VOICE_PARTS[p]["ram_gib"] for p in j["parts"]) for j in _voice_rows()
                      if j["state"] == "running" and time.time() - (j.get("started") or 0) < 20)
    p = pools(registry(), hardware())
    free, floor = p["ram"]["free_gib"], p["floors"]["ram"]
    worst = round(free - loading - need, 1)
    out = {"allow": True, "reasons": [], "warnings": [], "need_gib": round(need, 1), "free_gib": free, "worst_gib": worst, "floor_gib": floor}
    if worst >= floor:
        return out
    if SOFT_FLOOR and worst >= HARD_MIN_GIB:
        out["warnings"].append(soft_note(worst, floor))
        return out
    tip = "請先停掉一個模型" + ("，或改用比較小的辨識模型" if task == "asr" else "") + "再試"
    return {**out, "allow": False, "reasons": [f"記憶體不夠：這件工作要約{need:.1f} GiB，現在只剩{free:.1f} GiB，做的時候會剩{worst} GiB"
                                               f"（低於{floor} GiB底線），可能把整台拖慢到不能用。{tip}"]}


def _voice_parts_of(task, prm):
    if task == "asr":
        return [prm["model"]] + (["diar"] if prm.get("diarize") else [])
    if task == "tts":
        return ["tts-zh" if prm.get("engine") == "kokoro" else "tts-jk"]
    return [task]


def voice_check(task, body, root):
    """表單欄位：回整理好的參數；不合法丟ValueError（訊息直接給畫面）。"""
    if task not in VOICE_LANE:
        raise ValueError("沒有這種工作")
    prm = {}
    if task == "asr":
        m = str(body.get("model") or "auto")
        if m == "auto":
            m = next((k for k in VOICE_ASR_ORDER if _voice_part_ok(root, k)), "asr-turbo")
        if m not in VOICE_ASR_ORDER:
            raise ValueError("沒有這個辨識模型")
        lang = str(body.get("language") or "")
        if lang not in VOICE_ASR_LANGS:
            raise ValueError("不支援這個語言")
        prm = {"model": m, "language": lang, "diarize": bool(body.get("diarize")),
               "hotwords": _clean_text(body.get("hotwords"), 500, "專有名詞", multiline=True)}
    elif task in ("tts", "clone"):
        lim = VOICE_TEXT_MAX if task == "tts" else VOICE_CLONE_TEXT_MAX
        prm["text"] = _clean_text(body.get("text"), lim, "要念的文字", multiline=True)
        if not prm["text"]:
            raise ValueError("先輸入要念的文字")
        try:
            prm["speed"] = round(float(body.get("speed") or 1), 2)
        except (TypeError, ValueError):
            raise ValueError("語速要是數字") from None
        if not 0.5 <= prm["speed"] <= 2:
            raise ValueError("語速要在0.5～2倍之間")
        lang = str(body.get("language") or "zh")
        if task == "tts":
            v = next((x for x in VOICE_VOICES if x["id"] == str(body.get("voice") or "")), None)
            if not v:
                raise ValueError("沒有這個聲音")
            eng, sid = v["id"].split(":")
            if eng == "super" and lang not in VOICE_JK_LANGS:
                raise ValueError("這個聲音只會念日文、韓文與英文")
            prm.update(voice=v["id"], engine="kokoro" if eng == "kokoro" else "supertonic", sid=int(sid), language=lang)
        else:
            if lang not in VOICE_CLONE_LANGS:
                raise ValueError("不支援這個語言")
            if body.get("consent") is not True:
                raise ValueError("要先勾選「這是我本人的聲音，或已取得本人同意」")
            try:
                strength = round(float(body.get("strength") if body.get("strength") is not None else 0.5), 2)
            except (TypeError, ValueError):
                raise ValueError("情緒強度要是數字") from None
            if not 0.2 <= strength <= 1:
                raise ValueError("情緒強度要在0.2～1之間")
            prm.update(language=lang, strength=strength, ref=str(body.get("ref") or ""))
    elif task == "denoise":
        prm["level"] = str(body.get("level") or "light")
        if prm["level"] not in ("light", "strong"):
            raise ValueError("強度只有「保留自然」與「盡量去乾淨」")
    return prm


def _voice_rows():
    """工作清單（最新的在前）。代理重啟過的話，沒做完的標成中斷。呼叫端要先拿鎖或只讀。"""
    with _VOICE_LOCK:
        if _VOICE["jobs"] is None:
            rows = load_json(os.path.join(VOICE_DIR, "jobs.json"), [])
            for j in rows if isinstance(rows, list) else []:
                if j.get("state") in ("running", "queued"):
                    j.update(state="interrupted", error="代理重新啟動過，這件沒做完")
            _VOICE["jobs"] = rows if isinstance(rows, list) else []
        return _VOICE["jobs"]


def _voice_save():
    with _VOICE_LOCK:
        os.makedirs(VOICE_DIR, mode=0o700, exist_ok=True)
        save_json(os.path.join(VOICE_DIR, "jobs.json"), [{k: v for k, v in j.items() if not k.startswith("_")} for j in _voice_rows()])


def _voice_dir(jid):
    return _lip_path(VOICE_DIR, jid)


def _voice_find(body, owner_only=True):
    """自己的工作；owner_only=False時管理員也找得到（只給取消與刪除用，內容永遠只給本人）。"""
    jid = str(body.get("id") or "")
    if not re.fullmatch(r"[0-9a-f]{8}", jid):
        return None
    j = next((x for x in _voice_rows() if x["id"] == jid), None)
    by = str(body.get("by") or "")[:64]
    return j if j and (j["by"] == by or (not owner_only and body.get("admin") is True)) else None


def _voice_size(d):
    return sum(os.path.getsize(os.path.join(r, f)) for r, _, fs in os.walk(d) for f in fs)


def _voice_trim():
    """每人只留最近幾件；做到一半與排隊中的不動。"""
    with _VOICE_LOCK:
        seen, keep = {}, []
        for j in _voice_rows():
            seen[j["by"]] = seen.get(j["by"], 0) + 1
            if seen[j["by"]] <= VOICE_KEEP or j["state"] in ("running", "queued"):
                keep.append(j)
            else:
                shutil.rmtree(_voice_dir(j["id"]), ignore_errors=True)
        _VOICE["jobs"] = keep
    _voice_save()


def voice_jobs(body):
    by, admin = str(body.get("by") or "")[:64], body.get("admin") is True
    out = []
    with _VOICE_LOCK:
        rows = _voice_rows()
        for i, j in enumerate(rows):
            if j["by"] != by and not admin:
                continue
            ahead = sum(1 for x in rows[i + 1:] if x["state"] in ("running", "queued") and VOICE_LANE[x["task"]] == VOICE_LANE[j["task"]]) \
                if j["state"] in ("running", "queued") else 0
            if j["by"] == by:
                row = {k: v for k, v in j.items() if not k.startswith("_") and k not in ("prm", "input")}
                row.update(mine=True, can_retry=j["state"] in ("failed", "cancelled", "interrupted") and _voice_can_retry(j))
            else:
                row = {k: j.get(k) for k in ("id", "task", "by", "state", "pct", "bytes", "created", "started", "ended")}
            out.append({**row, "ahead": ahead})
    return 200, {"jobs": out}


def _voice_can_retry(j):
    return j["task"] in ("tts", "clone") or bool(j.get("input") and os.path.isfile(os.path.join(_voice_dir(j["id"]), j["input"])))


def _voice_runner(body, root):
    return _lip_install_runner(root, body.get("runner_b64"), body.get("runner_sha256"), "voice_runner.py", VOICE_RUNNER_MARK)


def _voice_not_ready(root, parts):
    miss = [p for p in parts if not _voice_part_ok(root, p)]
    if miss or not _voice_env_ok(root):
        names = "、".join(VOICE_PARTS[p]["title"] for p in miss) or "執行環境"
        return 409, {"error": f"還沒準備好：要先安裝{names}。請管理者在語音頁按「安裝」", "missing": miss}
    return None


def voice_start(body):
    root, task = voice_root(), str(body.get("task") or "")
    by = str(body.get("by") or "")[:64]
    reasons = _voice_reasons()
    if reasons:
        return 409, {"error": reasons[0]}
    try:
        prm = voice_check(task, body, root)
    except ValueError as ex:
        return 400, {"error": str(ex)}
    parts = _voice_parts_of(task, prm)
    bad = _voice_not_ready(root, parts)
    if bad:
        return bad
    with _VOICE_LOCK:
        if sum(j["by"] == by and j["state"] in ("running", "queued") for j in _voice_rows()) >= VOICE_QUEUE_MAX:
            return 409, {"error": f"你已經有{VOICE_QUEUE_MAX}件在做或排隊，等做完幾件再送"}
    src = title = None
    if task == "clone":
        ref = _voice_ref(prm["ref"], by)
        if not ref:
            return 404, {"error": "沒有這個參考聲音，請重新選一個"}
    elif task in ("asr", "separate", "denoise"):
        if body.get("from_job"):
            j0 = _voice_find({"id": body["from_job"], "by": by})
            name = str(body.get("from_file") or "")
            if j0 and name == "input" and j0.get("input"):        # 同一個檔換個設定再做一次，不用重新上傳
                src, title = os.path.join(_voice_dir(j0["id"]), j0["input"]), j0["title"]
            elif j0 and name in (j0.get("files") or []):
                src, title = os.path.join(_voice_dir(j0["id"]), "out", name), f"{j0['title']}・{name}"
            else:
                return 404, {"error": "找不到那個檔案，可能已經刪掉了"}
            ext = src.rsplit(".", 1)[1]
        else:
            up = _lip_up_get(body.get("up"), by, False)
            if not up or up["kind"] != "voice":
                return 400, {"error": "要先選一個錄音或影片"}
            ext, title = up["ext"], up["name"]
    if not _voice_runner(body, root):
        return 400, {"error": "主控台帶來的執行端檔案核對不過，請更新主控台"}
    verdict = voice_admit(task, prm)
    if not verdict["allow"]:
        return 409, {"error": verdict["reasons"][0], "admit": verdict}
    jid = secrets.token_hex(4)
    d = _voice_dir(jid)
    os.makedirs(d, mode=0o700)
    j = {"id": jid, "task": task, "by": by, "title": title[:60] if title else re.split(r"(?<=[。！？!?])|\n", prm["text"])[0][:30], "state": "queued", "stage": None,
         "pct": 0.0, "eta": None, "created": int(time.time()), "started": None, "ended": None, "parts": parts, "files": [], "bytes": 0,
         "warnings": list(verdict["warnings"]), "error": None, "ai": task in ("tts", "clone"), "prm": prm, "input": None, "_cancel": False}
    if task in ("asr", "separate", "denoise"):
        j["input"] = f"in.{LIP_EXT[ext]}"          # 副檔名查固定表換成常數，檔名不受請求內容左右
        dest = os.path.join(d, j["input"])
        try:
            if src:
                shutil.copyfile(src, dest)
            else:
                with _LIP_UP_LOCK:
                    rows = _lip_ups()
                    os.replace(_lip_up_file(str(body["up"]), ext), dest)
                    rows.pop(str(body["up"]), None)
                    _lip_ups_save(rows)
        except OSError as ex:
            shutil.rmtree(d, ignore_errors=True)
            return 500, {"error": f"檔案搬不過去：{explain_oserror(ex)}"[:300]}
    with _VOICE_LOCK:
        _voice_rows().insert(0, j)
    _voice_trim()
    _voice_pump()
    return 200, {"ok": True, "id": jid, "warnings": j["warnings"]}


def voice_retry(body):
    j = _voice_find(body)
    if not j or j["state"] not in ("failed", "cancelled", "interrupted") or not _voice_can_retry(j):
        return 404, {"error": "這件不能重做：原本的檔案已經不在了，請重新選檔"}
    root = voice_root()
    bad = _voice_not_ready(root, j["parts"])
    if bad:
        return bad
    if not _voice_runner(body, root):
        return 400, {"error": "主控台帶來的執行端檔案核對不過，請更新主控台"}
    with _VOICE_LOCK:
        j.update(state="queued", stage=None, pct=0.0, eta=None, error=None, warnings=[], ended=None, started=None, _cancel=False)
        _VOICE["jobs"].remove(j)
        _VOICE["jobs"].insert(0, j)
    _voice_save()
    _voice_pump()
    return 200, {"ok": True, "id": j["id"]}


def _voice_pump():
    """每條車道一次做一件：轉文字、分離、去雜音一條；念文字、複製聲音一條，短的不必等長的。"""
    with _VOICE_LOCK:
        for lane in ("long", "say"):
            mine = [j for j in _voice_rows() if VOICE_LANE[j["task"]] == lane]
            if any(j["state"] == "running" for j in mine):
                continue
            j = next((x for x in reversed(mine) if x["state"] == "queued"), None)
            if j:
                j.update(state="running", started=int(time.time()), stage="load", _cancel=False)
                threading.Thread(target=_voice_run, args=(j,), daemon=True).start()


VOICE_ERRORS = {"oom": "記憶體不夠，做到一半停了：先停掉一個模型，或改用比較小的辨識模型",
                "bad_media": "這個檔案打不開：可能沒存完整，或是不支援的格式。先轉成MP3或WAV再試",
                "no_audio": "這個影片裡沒有聲音",
                "too_long": "錄音太長：轉文字最長6小時、去雜音3小時、分離1小時。請先剪成幾段",
                "no_speech": "聽不到有人說話。確認檔案裡真的有人聲；背景聲很大時，先做「去雜音」或「分離人聲」再轉",
                "no_text": "裡面沒有念得出來的字",
                "ref_silent": "參考錄音幾乎沒有聲音，請靠近麥克風重錄",
                "ref_short": "參考錄音太短：說話的部分至少要3秒，建議8到15秒"}
VOICE_WARNINGS = {"mps_off": "這台的顯示核心處理失敗，已改用處理器繼續（慢一些，結果一樣）"}


def _voice_argv(j, root, mps):
    d, prm = _voice_dir(j["id"]), j["prm"]
    cfg = {"task": j["task"], "work": os.path.join(d, "work"), "out": os.path.join(d, "out"), "max_secs": VOICE_MAX_SECS.get(j["task"], 0),
           "threads": max(1, min(8, (os.cpu_count() or 2) // 2)), **{k: v for k, v in prm.items() if k not in ("model", "ref")}}
    where = [_lip_path(root, f"parts/{p}") for p in j["parts"]]
    if j["task"] == "asr":
        cfg.update(parts={"asr": where[0], **({"diar": where[1]} if prm["diarize"] else {})}, mps=mps, language=prm["language"] or None,
                   zh_hint=prm["model"] in ("asr-small", "asr-base"))
    else:
        cfg["parts"] = {j["task"]: where[0]}
    if j["task"] == "clone":
        r = _voice_ref(prm["ref"], j["by"])
        if not r:
            raise RuntimeError("參考聲音已經刪掉了，請重新選一個")
        cfg.update(input=_lip_path(VOICE_DIR, f"refs/{prm['ref']}.{r['ext']}"), ext=r["ext"])
    elif j["input"]:
        cfg.update(input=os.path.join(d, j["input"]), ext=j["input"].rsplit(".", 1)[1])
    os.makedirs(cfg["work"], mode=0o700, exist_ok=True)
    shutil.rmtree(cfg["out"], ignore_errors=True)
    os.makedirs(cfg["out"], mode=0o700)
    save_json(os.path.join(d, "job.json"), cfg)
    argv = [_voice_python(root), "-I", "-u", _lip_path(root, "runner/voice_runner.py"), os.path.join(d, "job.json")]
    return (["nice", "-n", "5"] if OS != "windows" and shutil.which("nice") else []) + argv


def _voice_event(j, ev):
    for k in ("stage", "pct", "eta", "at", "of", "secs", "rows", "speakers", "language", "text"):
        if ev.get(k) is not None:
            j[k] = ev[k]
    if ev.get("files"):
        j["files"] = [str(f) for f in ev["files"]]
    if ev.get("warn"):
        j["warnings"].append(VOICE_WARNINGS.get(ev["warn"], str(ev["warn"])[:200]))
    if ev.get("error"):
        j["_error"] = VOICE_ERRORS.get(ev["error"]) or ("沒做成：" + str(ev.get("detail") or ev["error"])[-300:])


def _voice_once(j, root, mps):
    """跑一次執行端。回 (結束碼, 被中止的原因或None)。"""
    log = os.path.join(_voice_dir(j["id"]), "run.log")
    floor = HARD_MIN_GIB if SOFT_FLOOR else pools(registry(), hardware())["floors"]["ram"]
    with open(log, "w", encoding="utf-8") as fh:
        kw = {"creationflags": 0x08000000 | 0x00000200 | 0x00004000} if OS == "windows" else {"start_new_session": True}     # 最後一個是低於一般的優先權
        proc = subprocess.Popen(own_scope(_voice_argv(j, root, mps)), stdout=fh, stderr=subprocess.STDOUT,
                                env={**os.environ, "HF_HUB_OFFLINE": "1", "PYTHONUTF8": "1"}, **kw)
        pos, killed = 0, None
        while True:
            alive = proc.poll() is None
            with open(log, "rb") as rf:
                rf.seek(pos)
                chunk = rf.read()
            cut = chunk.rfind(b"\n") + 1
            pos += cut
            for line in chunk[:cut].decode("utf-8", "replace").splitlines():
                if line.startswith("@@XC "):
                    try:
                        _voice_event(j, json.loads(line[5:]))
                    except (ValueError, TypeError, AttributeError):
                        pass
            if not alive:
                return proc.returncode, killed
            left = ram_pool()["free_gib"]
            if j["_cancel"]:
                killed = killed or "已取消"
            elif left < floor and not killed:
                killed = f"做的時候系統記憶體只剩{left:.1f} GiB，已中止，避免整台被拖慢到不能用。請先停掉一個模型再重做"
            if killed:
                kill_tree(proc.pid)
            time.sleep(0.5)


def _voice_drop_inputs(j):
    """上傳的原檔只留這個人最近做好的那一件，想換設定再做一次不必重新上傳；更早的刪掉，不占空間。"""
    with _VOICE_LOCK:
        for x in _voice_rows():
            if x is not j and x["by"] == j["by"] and x["state"] == "done" and x.get("input"):
                try:
                    os.remove(os.path.join(_voice_dir(x["id"]), x["input"]))
                except FileNotFoundError:
                    pass
                x.update(input=None, bytes=_voice_size(_voice_dir(x["id"])))


def _voice_run(j):
    """做一件；結果先放在end，清理與大小都好了才一次寫回，畫面看到「完成」時檔案已經就緒。"""
    root, d = voice_root(), _voice_dir(j["id"])
    try:
        verdict = voice_admit(j["task"], {**j["prm"]}) if not j["_cancel"] else {"allow": True}
        if not verdict["allow"]:
            raise RuntimeError(verdict["reasons"][0])
        mps = j["task"] == "asr" and _voice_mps(j["prm"]["model"])
        rc, killed = _voice_once(j, root, mps)
        if mps and rc and not killed and not j.get("_error"):        # 顯示核心那條路整個當掉，不是檔案的問題
            j["warnings"].append(VOICE_WARNINGS["mps_off"])
            rc, killed = _voice_once(j, root, False)
        out = os.path.join(d, "out")
        if killed:
            end = {"state": "cancelled" if killed == "已取消" else "failed", "error": killed}
        elif rc or not os.path.isfile(os.path.join(out, "result.json")):
            tail = [x for x in tail_lines(os.path.join(d, "run.log"), 12) if x.strip() and not x.startswith("@@XC ")]
            end = {"state": "failed", "error": j.get("_error") or ("沒做成：" + (tail[-1][-240:] if tail else f"結束碼{rc}，沒有任何輸出"))}
        else:
            os.remove(os.path.join(d, "run.log"))
            if j["input"]:
                _voice_drop_inputs(j)
            end = {"state": "done", "pct": 100.0, "files": [f for f in j["files"] if os.path.isfile(os.path.join(out, f))]}
    except Exception as ex:  # noqa: BLE001
        end = {"state": "failed", "error": (explain_oserror(ex) if isinstance(ex, OSError) else str(ex))[:400]}
    shutil.rmtree(os.path.join(d, "work"), ignore_errors=True)
    for k in ("_error", "text", "at", "of"):
        j.pop(k, None)
    j.update(**end, ended=int(time.time()), eta=None, bytes=_voice_size(d))
    if j.get("_gone"):
        shutil.rmtree(d, ignore_errors=True)
    _voice_save()
    _voice_pump()


def voice_cancel(body):
    j = _voice_find(body, owner_only=False)
    if not j:
        return 404, {"error": "沒有這件"}
    with _VOICE_LOCK:
        if j["state"] == "queued":
            j.update(state="cancelled", error="已取消", ended=int(time.time()))
        elif j["state"] == "running":
            j["_cancel"] = True
        else:
            return 409, {"error": "這件已經結束了"}
    _voice_save()
    return 200, {"ok": True}


def voice_remove(body):
    j = _voice_find(body, owner_only=False)
    if not j:
        return 404, {"error": "沒有這件"}
    with _VOICE_LOCK:
        if j["state"] == "running":
            j.update(_cancel=True, _gone=True)       # 執行端收掉之後才刪資料夾
        else:
            shutil.rmtree(_voice_dir(j["id"]), ignore_errors=True)
        _VOICE["jobs"].remove(j)
    _voice_save()
    return 200, {"ok": True}


# ---- 結果：只給本人

def _voice_doc(j):
    d = load_json(os.path.join(_voice_dir(j["id"]), "out", "result.json"), None)
    return d if isinstance(d, dict) and isinstance(d.get("rows"), list) else None


def voice_result(body):
    j = _voice_find(body)
    d = j and _voice_doc(j)
    if not d:
        return 404, {"error": "沒有這份內容"}
    return 200, {"id": j["id"], "task": j["task"], "title": j["title"], "rows": d["rows"], "speakers": d.get("speakers") or {},
                 "language": d.get("language"), "secs": d.get("secs"), "partial": bool(d.get("partial")), "files": j["files"]}


def voice_edit(body):
    """存回改過的字與說話的人的名字。"""
    j = _voice_find(body)
    d = j and _voice_doc(j)
    if not d or j["state"] == "running":
        return 404, {"error": "沒有這份內容"}
    try:
        if not isinstance(body.get("rows"), list) or len(body["rows"]) > 50000:
            raise ValueError
        rows = []
        for r in body["rows"]:
            s, e, t = float(r["start"]), float(r["end"]), str(r["text"])
            if not (0 <= s <= e <= 86400) or len(t) > 2000 or re.search(r"[\x00-\x08\x0b-\x1f\x7f]", t):
                raise ValueError
            row = {"start": round(s, 2), "end": round(e, 2), "text": t.strip()}
            if r.get("speaker") is not None:
                row["speaker"] = int(r["speaker"])
                if not 1 <= row["speaker"] <= 99:
                    raise ValueError
            rows.append(row)
        names = body.get("speakers")
        names = d.get("speakers") or {} if names is None else {str(int(k)): _clean_text(v, 40, "名字") or f"說話者{int(k)}" for k, v in names.items()}
    except (TypeError, ValueError, KeyError, AttributeError):
        return 400, {"error": "內容格式不對，沒有存；請重新整理頁面再改一次"}
    save_json(os.path.join(_voice_dir(j["id"]), "out", "result.json"), {**d, "rows": rows, "speakers": names, "edited": int(time.time())})
    return 200, {"ok": True}


def voice_subtitle(doc, fmt, names=True):
    """逐字稿→SRT、VTT或純文字。空白列不輸出；字幕裡的空行會把一條切成兩條，先拿掉。"""
    who = doc.get("speakers") or {}

    def stamp(t, dot):
        ms = round(t * 1000)
        return f"{ms // 3600000:02d}:{ms // 60000 % 60:02d}:{ms // 1000 % 60:02d}{dot}{ms % 1000:03d}"
    rows = [(r, "\n".join(x.strip() for x in r["text"].splitlines() if x.strip())) for r in doc["rows"]]
    rows = [(r, t, who.get(str(r.get("speaker"))) if names else None) for r, t in rows if t]
    if fmt == "txt":
        out, last = [], object()
        for _r, t, n in rows:
            if n and n == last:
                out[-1] += t
            else:
                out.append(f"{n}：{t}" if n else t)
            last = n
        return "\n".join(out) + "\n"
    if fmt == "vtt":
        def safe(s):
            return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        return "WEBVTT\n\n" + "\n".join(f"{stamp(r['start'], '.')} --> {stamp(r['end'], '.')}\n{safe((n + '：' if n else '') + t)}\n" for r, t, n in rows)
    return "\n".join(f"{i}\n{stamp(r['start'], ',')} --> {stamp(r['end'], ',')}\n{(n + '：' if n else '') + t}\n" for i, (r, t, n) in enumerate(rows, 1))


def voice_export(body):
    j, fmt = _voice_find(body), str(body.get("format") or "")
    d = j and _voice_doc(j)
    if not d:
        return 404, {"error": "沒有這份內容"}
    if fmt not in ("srt", "vtt", "txt"):
        return 400, {"error": "格式只有SRT、VTT與純文字"}
    return 200, {"text": voice_subtitle(d, fmt, body.get("names") is not False), "title": j["title"]}


def voice_file(body):
    """成品分塊讀：主控台一塊一塊拿去串流給瀏覽器，不整個檔案放進記憶體。"""
    j, name = _voice_find(body), str(body.get("name") or "")
    if not j or name not in (j.get("files") or []):
        return 404, {"error": "沒有這個檔案"}
    path = os.path.join(_voice_dir(j["id"]), "out", name)
    try:
        offset, size = int(body.get("offset") or 0), os.path.getsize(path)
        if not 0 <= offset <= size:
            return 416, {"error": "讀取的位置不對", "size": size}
        with open(path, "rb") as fh:
            fh.seek(offset)
            data = fh.read(VOICE_FILE_CHUNK)
    except (OSError, TypeError, ValueError):
        return 404, {"error": "檔案不見了"}
    return 200, {"b64": base64.b64encode(data).decode(), "size": size, "mime": "audio/wav" if name.endswith(".wav") else "audio/mpeg",
                 "title": j["title"], "ai": bool(j.get("ai"))}


def voice_to_lipsync(body):
    """把做好的聲音放進對口型的素材區，那一頁直接選用。"""
    j = _voice_find(body)
    files = (j or {}).get("files") or []
    name = str(body.get("name") or next((f for f in files if f.endswith(".wav")), ""))
    if not j or name not in files:
        return 404, {"error": "沒有這個檔案"}
    src = os.path.join(_voice_dir(j["id"]), "out", name)
    if os.path.getsize(src) > LIP_UP_MAX["audio"]:
        name = name.replace(".wav", ".mp3")
        src = os.path.join(_voice_dir(j["id"]), "out", name)
    up, ext = secrets.token_hex(8), LIP_EXT[name.rsplit(".", 1)[1]]
    with _LIP_UP_LOCK:
        rows = _lip_ups()
        _lip_up_prune(rows)
        shutil.copyfile(src, _lip_up_file(up, ext))
        rows[up] = {"by": j["by"], "kind": "audio", "ext": ext, "media_kind": "audio",
                    "name": f"{os.path.splitext(j['title'])[0][:40]}.{ext}" if j["task"] in ("separate", "denoise") else f"{j['title'][:40]}.{ext}", "size": os.path.getsize(src),
                    "got": os.path.getsize(src), "done": True, "at": int(time.time())}
        _lip_ups_save(rows)
    return 200, {"ok": True, "up": up, "name": rows[up]["name"]}


# ---- 聲音庫：每人自己的參考錄音

def _voice_ref_rows():
    d = load_json(os.path.join(VOICE_DIR, "refs", "refs.json"), {})
    return d if isinstance(d, dict) else {}


def _voice_ref(rid, by):
    r = _voice_ref_rows().get(rid) if re.fullmatch(r"[0-9a-f]{12}", str(rid or "")) else None
    return r if r and r["by"] == by else None


def voice_refs(body):
    by = str(body.get("by") or "")[:64]
    return 200, {"refs": sorted(({"id": k, "name": r["name"], "at": r["at"]} for k, r in _voice_ref_rows().items() if r["by"] == by),
                                key=lambda x: -x["at"])}


def voice_ref_add(body):
    by, up_id = str(body.get("by") or "")[:64], str(body.get("up") or "")
    if body.get("consent") is not True:
        return 400, {"error": "要先勾選「這是我本人的聲音，或已取得本人同意」"}
    try:
        name = _clean_text(body.get("name"), 40, "名稱") or "我的聲音"
    except ValueError as ex:
        return 400, {"error": str(ex)}
    up = _lip_up_get(up_id, by, False)
    if not up or up["kind"] != "voice":
        return 400, {"error": "要先錄一段或選一個錄音檔"}
    if up["size"] > 50 << 20:
        return 413, {"error": "參考錄音幾秒就夠，檔案最大50 MB"}
    with _VOICE_LOCK:
        rows = _voice_ref_rows()
        if sum(r["by"] == by for r in rows.values()) >= VOICE_REFS_MAX:
            return 409, {"error": f"每人最多存{VOICE_REFS_MAX}個參考聲音，先刪掉不用的"}
        rid = secrets.token_hex(6)
        dest = _lip_path(VOICE_DIR, f"refs/{rid}.{up['ext']}")
        os.makedirs(os.path.dirname(dest), mode=0o700, exist_ok=True)
        with _LIP_UP_LOCK:
            ups = _lip_ups()
            os.replace(_lip_up_file(up_id, up["ext"]), dest)
            ups.pop(up_id, None)
            _lip_ups_save(ups)
        digest = _sha256_file(dest)
        rows[rid] = {"by": by, "name": name, "ext": up["ext"], "sha256": digest, "consent": True, "at": int(time.time())}
        save_json(os.path.join(VOICE_DIR, "refs", "refs.json"), rows)
    return 200, {"ok": True, "id": rid, "sha256": digest}


def voice_ref_delete(body):
    rid, by = str(body.get("id") or ""), str(body.get("by") or "")[:64]
    with _VOICE_LOCK:
        r = _voice_ref(rid, by)
        if not r:
            return 404, {"error": "沒有這個聲音"}
        rows = _voice_ref_rows()
        rows.pop(rid)
        save_json(os.path.join(VOICE_DIR, "refs", "refs.json"), rows)
        try:
            os.remove(_lip_path(VOICE_DIR, f"refs/{rid}.{r['ext']}"))
        except FileNotFoundError:
            pass
    return 200, {"ok": True}


VOICE_POST = {"jobs": voice_jobs, "setup": voice_setup, "delete": voice_delete, "start": voice_start, "retry": voice_retry, "cancel": voice_cancel,
              "remove": voice_remove, "result": voice_result, "edit": voice_edit, "export": voice_export, "file": voice_file,
              "to-lipsync": voice_to_lipsync, "refs": voice_refs, "ref/add": voice_ref_add, "ref/delete": voice_ref_delete}


# ---------------------------------------------------------------- HTTP

def http_range(h, size):
    """「bytes=a-b」→ (起, 迄)。沒帶、格式看不懂或多段回 None（照送整個檔）；超出檔尾回起大於迄。"""
    m = re.fullmatch(r"bytes=(\d{0,18})-(\d{0,18})", (h or "").strip())
    if not m or not (m.group(1) or m.group(2)):
        return None
    if not m.group(1):
        return max(0, size - int(m.group(2))), size - 1
    return int(m.group(1)), min(int(m.group(2)) if m.group(2) else size - 1, size - 1)


class Handler(BaseHTTPRequestHandler):
    server_version = "xconsole-agent"      # 不公布版本號
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):  # 不要把每個請求都寫進 journal
        pass

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _auth(self):
        got = self.headers.get("Authorization", "")
        if got.startswith("Bearer ") and secrets.compare_digest(got[7:], TOKEN):
            if IDENTITY.get("rejoin") and self.client_address[0] not in ("127.0.0.1", "::1"):
                identity_rejoined()          # 主控台用新權杖直接連進來了
            return True
        self._send(401, {"error": "需要 Bearer 權杖"})
        return False

    def _chat(self, slot_id, body):
        """轉給模型服務。串流（SSE）一行一行原樣轉回去，不整包收完：長回答要邊產邊看得到。"""
        r = chat_request(slot_id, body)
        if len(r) == 2:
            return self._send(r[0], {"error": r[1]})
        port, key, req = r
        hreq = urllib.request.Request(f"http://127.0.0.1:{port}/v1/chat/completions", data=json.dumps(req).encode(),
                                      headers={"Content-Type": "application/json",
                                               **({"Authorization": f"Bearer {key}"} if key else {})})
        try:
            resp = LOCAL.open(hreq, timeout=600)
        except urllib.error.HTTPError as exc:
            try:
                detail = json.load(exc)
            except Exception:  # noqa: BLE001
                detail = {}
            return self._send(exc.code, {"error": (detail.get("error") or {}).get("message") if isinstance(detail.get("error"), dict)
                                         else detail.get("error") or f"模型服務回 {exc.code}"})
        except Exception as exc:  # noqa: BLE001
            return self._send(502, {"error": f"連不到模型服務：{str(exc)[:120]}"})
        with resp:
            if not req["stream"]:
                out = json.load(resp)
                tm = out.get("timings") or {}
                record_speed(slot_id, tm.get("predicted_per_second"), tm.get("predicted_n"))
                return self._send(200, out)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()
            self.close_connection = True
            timing = None
            try:
                for line in resp:
                    self.wfile.write(line)
                    self.wfile.flush()
                    if b'"timings"' in line:                # llama.cpp 在最後幾行附實測速度
                        try:
                            timing = json.loads(line.decode("utf-8", "replace").split("data:", 1)[1]).get("timings") or timing
                        except Exception:  # noqa: BLE001
                            pass
            except (BrokenPipeError, ConnectionResetError):
                pass                                   # 使用者按了停止：模型那邊也跟著斷
            if timing:
                try:
                    record_speed(slot_id, timing.get("predicted_per_second"), timing.get("predicted_n"))
                except Exception:  # noqa: BLE001  # 記速度失敗不影響對話
                    pass
        return None

    def _relay(self, slot_id, body):
        """加密入口：把 IDE 的請求原樣送給模型（換上模型自己的金鑰），狀態碼與回應原樣送回；串流一行一行轉。"""
        sub, method = str(body.get("path") or ""), str(body.get("method") or "POST")
        url, key, err = relay_target(slot_id, sub, method)
        if err:
            return self._send(err[0], {"error": err[1]})
        data = json.dumps(body.get("body") or {}).encode() if method == "POST" else None
        hreq = urllib.request.Request(url, data=data, method=method,
                                      headers={"Content-Type": "application/json",
                                               **({"Authorization": f"Bearer {key}"} if key else {})})
        try:
            resp = RELAY_OPENER.open(hreq, timeout=600)
        except urllib.error.HTTPError as exc:
            resp = exc
        except Exception as exc:  # noqa: BLE001
            return self._send(502, {"error": f"連不到模型服務：{str(exc)[:120]}"})
        timing = None
        with resp:
            ctype = resp.headers.get("Content-Type") or "application/json"
            status = resp.status if hasattr(resp, "status") else resp.code
            if "event-stream" not in ctype:
                raw = resp.read(RELAY_MAX + 1)
                if len(raw) > RELAY_MAX:
                    # 截斷的 JSON 帶著 200 回去，客戶端只會拿到壞掉的內容：先讀完再決定，太大就明講
                    return self._send(502, {"error": "模型的回應超過 64 MB，沒有轉送；請把一次的量改小（例如 embeddings 分批送）"})
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Cache-Control", "no-store")
                if resp.headers.get("Location") and 300 <= status < 400:
                    self.send_header("Location", resp.headers["Location"])
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)
                try:
                    timing = json.loads(raw).get("timings") if raw[:1] == b"{" else None
                except ValueError:
                    timing = None
            else:
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.close_connection = True
                self.end_headers()
                try:
                    for line in resp:
                        self.wfile.write(line)
                        self.wfile.flush()
                        if b'"timings"' in line:
                            try:
                                timing = json.loads(line.decode("utf-8", "replace").split("data:", 1)[1]).get("timings") or timing
                            except Exception:  # noqa: BLE001
                                pass
                except (BrokenPipeError, ConnectionResetError):
                    pass
        if timing:
            try:
                record_speed(slot_id, timing.get("predicted_per_second"), timing.get("predicted_n"))
            except Exception:  # noqa: BLE001  # 記速度失敗不影響請求
                pass
        return None

    def _ranged(self, path, mime, want):
        """送一個檔，支援 Range：瀏覽器拖影片進度條時只要那一段。"""
        size = os.path.getsize(path)
        start, end = http_range(want, size) or (0, size - 1)
        partial = (start, end) != (0, size - 1)
        if start > end:
            self.send_response(416)
            self.send_header("Content-Range", f"bytes */{size}")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return None
        self.send_response(206 if partial else 200)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(end - start + 1))
        self.send_header("Accept-Ranges", "bytes")
        if partial:
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        left = end - start + 1
        try:
            with open(path, "rb") as fh:
                fh.seek(start)
                while left > 0 and (chunk := fh.read(min(left, 1 << 20))):
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True                 # 使用者拖走了，瀏覽器會自己斷掉這一段
        return None

    def _engine_pack(self):
        """主控台來拿這台編好的推理引擎包（收進內部鏡像給同機型的機器）。"""
        full = engine_pack_file()
        if not full:
            return self._send(404, {"error": "這台沒有編好的推理引擎包"})
        self.send_response(200)
        self.send_header("Content-Type", "application/gzip")
        self.send_header("Content-Length", str(os.path.getsize(full)))
        self.end_headers()
        with open(full, "rb") as fh:
            while chunk := fh.read(4 << 20):
                self.wfile.write(chunk)
        return None

    def _comfy_proxy(self):
        """主控台在別台時，經這裡連本機的ComfyUI（它只聽127.0.0.1、沒有登入）：一般請求原樣轉送、本文分塊轉，
        WebSocket握手後兩邊直接對接。只開放ComfyUI本身的網址，不能拿來連這台其他的埠。"""
        st = comfy_installed()
        if not st or unit_state(COMFY_UNIT) != "active":
            return self._send(503, {"error": "這台的ComfyUI沒有在執行"})
        port = int(st["port"])
        sub = self.path[len("/comfyui"):] or "/"
        if not sub.startswith("/"):
            return self._send(404, {"error": "找不到"})
        if "websocket" in (self.headers.get("Upgrade") or "").lower():
            return self._comfy_ws(port, sub)
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = -1
        if not 0 <= n <= COMFY_UP_MAX:
            return self._send(413, {"error": "一次最多送512 MB"})
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=600)
        try:
            conn.putrequest(self.command, sub, skip_accept_encoding=True)
            for h in ("Content-Type", "Accept"):
                if self.headers.get(h):
                    conn.putheader(h, self.headers[h])
            conn.putheader("Content-Length", str(n))
            conn.endheaders()
            left = n
            while left > 0:
                chunk = self.rfile.read(min(left, 1 << 20))
                if not chunk:
                    break
                conn.send(chunk)
                left -= len(chunk)
            resp = conn.getresponse()
            self.send_response(resp.status)
            for h in ("Content-Type", "Content-Disposition", "Content-Length"):
                v = resp.getheader(h)
                if v:
                    self.send_header(h, v.replace("\r", "").replace("\n", ""))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            if not resp.getheader("Content-Length"):
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()
            while chunk := resp.read(1 << 20):
                self.wfile.write(chunk)
        except (OSError, http.client.HTTPException) as ex:
            self.close_connection = True
            try:
                self._send(502, {"error": f"連不到這台的ComfyUI：{str(ex)[:120]}"})
            except OSError:
                pass
        finally:
            conn.close()
        return None

    def _comfy_ws(self, port, sub):
        try:
            up = socket.create_connection(("127.0.0.1", port), timeout=10)
        except OSError:
            return self._send(502, {"error": "連不到這台的ComfyUI"})
        hdr = {"Host": f"127.0.0.1:{port}", "Upgrade": "websocket", "Connection": "Upgrade",
               "Sec-WebSocket-Key": self.headers.get("Sec-WebSocket-Key") or "", "Sec-WebSocket-Version": "13"}
        up.sendall((f"GET {sub} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in hdr.items()) + "\r\n").encode("latin-1"))
        self.close_connection = True
        up.settimeout(None)
        self.connection.settimeout(None)

        def pump_in():
            try:
                while chunk := self.rfile.read1(1 << 16):
                    up.sendall(chunk)
            except OSError:
                pass
            finally:
                try:
                    up.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
        threading.Thread(target=pump_in, daemon=True).start()
        try:
            while chunk := up.recv(1 << 16):
                self.wfile.write(chunk)
        except OSError:
            pass
        finally:
            up.close()
        return None

    def _body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            return json.loads(self.rfile.read(n) or b"{}")
        except Exception:  # noqa: BLE001
            return {}

    def do_GET(self):  # noqa: N802
        path = self.path.split("?")[0].rstrip("/") or "/"
        if path == "/healthz":
            # 複製出來、丟掉舊身分的機器：不用登入也看得到「需要重新加入」（沒有機密，只是一個旗標）
            return self._send(200, {"ok": True, "service": "xconsole-agent", **({"needs_rejoin": True} if IDENTITY.get("rejoin") else {}),
                                    **({"disabled_by_admin": True} if safety_disabled() else {})})
        if not self._auth():
            return None
        if path == "/comfyui" or path.startswith("/comfyui/"):
            return self._comfy_proxy()
        if path in ("/", "/state"):
            return self._send(200, full_state())
        if path == "/group/state":
            return self._send(200, group_public())
        if path == "/chats/clear":
            return self._send(200, chats_clear_view(getattr(self, "who", None) if isinstance(self, UserHandler) else None))
        if path == "/signal":
            if not isinstance(self, UserHandler):
                return self._send(404, {"error": "求助紀錄只給本機桌面App看"})
            return self._send(200, signal_mine(self.who))
        if path == "/signals":
            try:
                after = int((urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get("after") or ["0"])[0])
            except ValueError:
                return self._send(400, {"error": "after 要是整數"})
            return self._send(200, signals_since(after))
        if path == "/registry":
            return self._send(200, registry())
        m = re.fullmatch(r"/logs/([\w.-]+)", path)
        if m:
            code, body = do_logs(m.group(1))
            return self._send(code, body)
        if path == "/counters":
            return self._send(200, counters())
        if path == "/live":
            return self._send(200, live_stats())
        m = re.fullmatch(r"/apikey/([\w.-]+)", path)
        if m:
            return self._send(*apikey_info(m.group(1)))
        if path == "/library":
            return self._send(200, library())
        if path == "/machine":
            return self._send(200, machine_info())
        m = re.fullmatch(r"/(llama|sd)/build(/progress)?", path)
        if m:
            return self._send(200, (build_progress if m.group(2) else build_status)(m.group(1)))
        if path == "/engine/leftover":
            return self._send(200, {"items": leftover_engines()})
        if path == "/basalt":
            return self._send(*basalt_status())
        if path in ("/magnitude", "/mlx"):
            return self._send(*gate_status(path[1:]))
        if path == "/strata/install":
            return self._send(*strata_recommend())
        if path == "/strata/install/progress":
            return self._send(*strata_progress())
        if path == "/comfy/bundle":
            return self._send(*comfy_status())
        if path == "/comfy/bundle/models":
            st = comfy_installed()
            return self._send(*(comfy_scan_dir(st["data"], trusted=True) if st else (409, {"error": "這台還沒裝ComfyUI"})))
        if path == "/comfy/bundle/log":
            return self._send(*comfy_log())
        if path == "/sd/library":
            return self._send(200, sd_library())
        if path == "/sd/jobs":
            sd_gen_scan()
            return self._send(200, {"jobs": sd_jobs_list(), "dir": GEN_DIR})
        if path == "/sd/files":
            return self._send(200, {"items": sd_files_list(), "dir": sd_local_dir()})
        if path == "/sd/ffmpeg":
            return self._send(200, ffmpeg_status())
        m = re.fullmatch(r"/sd/jobs/([0-9a-f]{8})/file/(1?\d)(/mp4)?", path)
        if m:
            code, f = sd_file(m.group(1), int(m.group(2)), mp4=bool(m.group(3)))
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            if code != 200:
                return self._send(code, f)
            if "info" in q:                      # 主控台先問大小，再一段一段拿（主動連回的機器一次回應有大小上限，也不轉標頭）
                return self._send(200, {"size": os.path.getsize(f["path"]), "mime": f["mime"], "name": f["name"]})
            return self._ranged(f["path"], f["mime"], "bytes=" + q["r"][0] if q.get("r") else self.headers.get("Range"))
        m = re.fullmatch(r"/sd/jobs/([0-9a-f]{8})/thumb/(1?\d)", path)
        if m:
            return self._send(*sd_thumb(m.group(1), int(m.group(2))))
        m = re.fullmatch(r"/sd/jobs/([0-9a-f]{8})(?:/(output)(?:/(1?\d))?|/(init|end)|/(ref)/([0-8]))?", path)
        if m:
            if m.group(2):
                return self._send(*sd_output(m.group(1), int(m.group(3) or 0)))
            if m.group(4) or m.group(5):
                return self._send(*sd_output(m.group(1), int(m.group(6) or 0), init=m.group(4) or "ref"))
            return self._send(*sd_job(m.group(1)))
        if path == "/sd/loras":
            return self._send(200, sd_lora_list())
        if path == "/lipsync/status":
            return self._send(*lip_status())
        if path == "/voice/status":
            return self._send(*voice_status())
        m = re.fullmatch(r"/apiinfo/([\w.-]+)(/brief)?", path)
        if m:
            code, out = api_info(m.group(1), brief=bool(m.group(2)))
            return self._send(code, out)
        m = re.fullmatch(r"/catalog/([\w.-]+)", path)
        if m:
            return self._send(200, catalog(m.group(1)))
        m = re.fullmatch(r"/slot/([\w.-]+)/progress", path)
        if m:
            return self._send(*slot_progress(m.group(1)))
        if path == "/agent/folders":
            return self._send(*agent_folders())
        if path == "/self":
            return self._send(200, {"sha256": file_sha(AGENT_FILE), "os": OS, "python": sys.version.split()[0],
                                    "bak": file_sha(AGENT_FILE + ".bak"), "app": app_installed()})
        if path == "/self/app":
            return self._send(*app_state())
        if path == "/desktop/status":
            return self._send(*desktop_status())
        if path == "/desktop/screenshot":
            if not desktop_enabled():
                return self._send(403, {"error": "這台沒有開「讓模型操作這台的桌面」，請到這台的設定打開", "disabled": True})
            return self._send(*desktop_call("GET", "/desktop/screenshot", timeout=60))
        if path == "/llama/args":
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            opts = {k: q[k][0] for k in ("ctx", "fa", "kv", "spec", "parallel") if q.get(k)}
            if any(opts.get(k) and not opts[k].isdigit() for k in ("ctx", "parallel")):
                return self._send(400, {"error": "上下文與請求數要是數字"})
            opts.update({k: q[k][0] == "true" for k in ("vision", "mmap") if q.get(k)},
                        **({"parallel": min(MAX_PARALLEL, max(1, int(opts["parallel"])))} if opts.get("parallel") else {}))
            return self._send(*llama_args_get((q.get("model") or [""])[0], opts))
        if path == "/library/browse":
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            return self._send(*model_dir_browse((q.get("path") or [""])[0]))
        if path == "/agent/browse":
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            return self._send(*agent_browse((q.get("path") or [""])[0]))
        if path == "/comfy/browse":
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            return self._send(*comfy_browse((q.get("path") or [""])[0]))
        return self._send(404, {"error": "找不到"})

    def do_POST(self):  # noqa: N802
        path = self.path.split("?")[0].rstrip("/") or "/"
        if not self._auth():
            return None
        if path == "/comfyui" or path.startswith("/comfyui/"):
            return self._comfy_proxy()
        if safety_disabled() and re.fullmatch(r"/library/upload|/(llama|sd)/import|/sd/upload", path):
            return self._send(423, dict(DISABLED))
        if path == "/library/upload":
            # 上傳的本文是檔案的位元組，不是 JSON：參數放在網址上（都只是名稱與位置，沒有機密）
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            g = lambda k: (qs.get(k) or [""])[0]  # noqa: E731
            try:
                n = int(self.headers.get("Content-Length") or 0)
                offset, total = int(g("offset")), int(g("total"))
            except ValueError:
                return self._send(400, {"error": "分塊的位置或大小不對"})
            if not 0 < n <= UP_CHUNK_MAX:
                return self._send(413, {"error": "一次最多送 64 MB"})
            return self._send(*upload_chunk(g("folder"), g("name"), offset, total, self.rfile.read(n)))
        if path == "/sd/upload":
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            g = lambda k: (qs.get(k) or [""])[0]  # noqa: E731
            try:
                n = int(self.headers.get("Content-Length") or 0)
                offset, total = int(g("offset")), int(g("total"))
            except ValueError:
                return self._send(400, {"error": "分塊的位置或大小不對"})
            if not 0 < n <= UP_CHUNK_MAX:
                return self._send(413, {"error": "一次最多送 64 MB"})
            return self._send(*sd_upload_chunk(g("kind"), g("name"), offset, total, self.rfile.read(n)))
        m = re.fullmatch(r"/(llama|sd)/import", path)
        if m:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            g = lambda k: (qs.get(k) or [""])[0]  # noqa: E731
            try:
                n = int(self.headers.get("Content-Length") or 0)
                offset, total = int(g("offset")), int(g("total"))
            except ValueError:
                return self._send(400, {"error": "分塊的位置或大小不對"})
            if not 0 < n <= UP_CHUNK_MAX:
                return self._send(413, {"error": "一次最多送 64 MB"})
            return self._send(*engine_import_chunk(m.group(1), g("name"), offset, total, self.rfile.read(n)))
        body = self._body()
        if path == "/safety":
            return self._send(*safety_run(body))
        if path == "/signal":
            if not isinstance(self, UserHandler):
                return self._send(403, {"error": "求助只收本機桌面App"})
            return self._send(*signal_send(self.who, body))
        if path == "/signals/mark":
            return self._send(*signal_mark(body))
        m = re.fullmatch(r"/chats/clear/([0-9a-f]{24})", path)
        if m:
            if not isinstance(self, UserHandler):
                return self._send(403, {"error": "清除對話的回報只收本機桌面App"})
            return self._send(*chats_clear_report(self.who, m.group(1), body))
        if safety_disabled() and not DISABLED_OK.fullmatch(path):
            return self._send(423, dict(DISABLED))
        m = re.fullmatch(r"/(llama|sd)/import/(status|cancel|install)", path)
        if m:
            kind, act, name = m.group(1), m.group(2), str(body.get("name") or "")
            if act == "install":
                return self._send(*engine_import_install(kind, name, body.get("sha256")))
            return self._send(*(engine_import_status if act == "status" else engine_import_cancel)(kind, name))
        m = re.fullmatch(r"/chat/([\w.-]+)", path)
        if m:
            return self._chat(m.group(1), body)
        m = re.fullmatch(r"/relay/([\w.-]+)", path)
        if m:
            return self._relay(m.group(1), body)
        force = bool(body.get("force"))
        m = re.fullmatch(r"/slot/([\w.-]+)/(start|stop|restart)", path)
        if m:
            code, out = do_control(m.group(1), m.group(2), force=force)
            return self._send(code, out)
        m = re.fullmatch(r"/slot/([\w.-]+)/crash/dismiss", path)
        if m:
            if not _slot(m.group(1)):
                return self._send(404, {"error": "沒有這個欄位"})
            return self._send(*crash_clear(m.group(1)))
        if path == "/llama/prefs":
            return self._send(*set_run_prefs(body))
        if path == "/llama/safe/reset":
            return self._send(*safe_reset(str(body.get("model") or "")))
        if path == "/llama/params/reset":
            if group_lock("profile"):
                return self._send(423, dict(GROUP_LOCKED))
            return self._send(*reset_params(str(body.get("model") or ""), every=body.get("all") is True))
        if path == "/engine/leftover/stop":
            return self._send(*stop_leftover(body.get("pid")))
        if path == "/library/table":
            return self._send(*fix_qwen4_table(str(body.get("model") or "")))
        if path == "/engine/accel":
            return self._send(*set_accel(body.get("accel")))
        if path == "/engine/cpu":
            return self._send(*use_cpu_engine())
        m = re.fullmatch(r"/admit/([\w.-]+)", path)
        if m:
            return self._send(200, admit(m.group(1)))
        m = re.fullmatch(r"/slot/([\w.-]+)/measure", path)
        if m:
            sl = next((x for x in registry()["slots"] if x["id"] == m.group(1)), None)
            c = slot_config(sl) if sl else None
            if not c or not c.get("_native"):
                return self._send(400, {"error": "這個欄位沒有可辨識的模型"})
            nm = os.path.basename(os.path.dirname(c["_native"]))
            record_model_measure(m.group(1), nm)
            return self._send(200, {"ok": True, "model": nm,
                                    "est": (registry().get("model_est") or {}).get(nm)})
        if path == "/peer/probe":
            return self._send(*peer_probe(body))
        if path == "/engine/pack":
            return self._engine_pack()
        if path == "/group/sync":
            return self._send(*group_sync(body))
        m = re.fullmatch(r"/slot/([\w.-]+)/model", path)
        if m:
            if group_lock("models"):
                return self._send(423, dict(GROUP_LOCKED))
            if group_lock("profile"):
                # 執行參數被鎖：這裡帶來的上下文、思考一律換成群組設定的，不能藉換模型改掉
                gp = (group_state().get("active") or {}).get("profile") or {}
                body["ctx"] = gp.get("ctx")
                body["thinking"] = None if gp.get("thinking") is None else ("on" if gp["thinking"] else "off")
                body["parallel"] = gp.get("parallel")
                body.update(dict.fromkeys(("fa", "kv", "spec", "vision", "mmap")))     # 效能選項沿用這顆模型上次的設定
            if body.get("engine") in ("llama", "magnitude"):
                gm = next((x for x in scan_gguf()[1] if x["id"] == str(body.get("model") or "")), None)
                if gm and not group_allowed(gm["path"]):
                    return self._send(403, {"error": "這顆不在群組「只准用的模型」清單裡"})
            elif not group_allowed(""):
                return self._send(403, {"error": "群組限定了只准用的模型，不能換回 Strata"})
            sid = m.group(1)
            cur = _slot(sid) or {}
            if body.get("engine") == "llama":
                code, out = set_llama_model(sid, str(body.get("model") or ""), body.get("ctx"), force=force,
                                            allow_disk=body.get("allow_disk") is True,
                                            thinking=body.get("thinking"), lan=body.get("lan"),
                                            fa=body.get("fa"), kv=body.get("kv"), spec=body.get("spec"),
                                            vision=body.get("vision"), mmap=body.get("mmap"), parallel=body.get("parallel"),
                                            **({"gpus": body.get("gpus")} if "gpus" in body else {}))
            elif body.get("engine") == "basalt":
                code, out = set_basalt_model(sid, str(body.get("model") or ""), body.get("ctx"), force=force, thinking=body.get("thinking"),
                                             lan=body.get("lan"), kv=body.get("kv"), vision=body.get("vision"),
                                             **({"gpus": body.get("gpus")} if "gpus" in body else {}))
            elif body.get("engine") in GATE_KINDS:
                code, out = set_gate_model(sid, body["engine"], str(body.get("model") or ""), body.get("ctx"), force=force, thinking=body.get("thinking"),
                                           lan=body.get("lan"), **({"gpus": body.get("gpus")} if "gpus" in body else {}))
            elif cur.get("kind") in FILE_KINDS:
                code, out = back_to_strata(sid, body.get("pack") or "", body.get("native") or "", force=force, ctx=body.get("ctx"), lan=body.get("lan"),
                                           vision=body.get("vision"))
            else:
                code, out = set_model(sid, body.get("pack") or "", body.get("native") or "", force=force, ctx=body.get("ctx"), lan=body.get("lan"),
                                      vision=body.get("vision"))
            return self._send(code, out)
        if path in ("/library/hf", "/library/hf/profile"):
            repo, tok = str(body.get("repo") or "").strip(), str(body.get("token") or "")
            code, out = hf_profile(repo, tok, str(body.get("match") or "")[:60]) if path.endswith("profile") else hf_files(repo, tok)
            if code == 200:
                out["hdd"] = store_hdd()          # 主控台估第一次載入與用硬碟執行的速度要用
            return self._send(code, out)
        if path == "/library/hf/search":
            return self._send(*hf_search(str(body.get("q") or ""), str(body.get("token") or "")))
        if path == "/library/upload/status":
            return self._send(*upload_status(str(body.get("folder") or ""), str(body.get("name") or "")))
        if path == "/library/upload/cancel":
            return self._send(*upload_cancel(str(body.get("folder") or ""), str(body.get("name") or "")))
        if path == "/library/mmproj":
            return self._send(*start_part_download(str(body.get("model") or ""), str(body.get("kind") or "mmproj"),
                                                   str(body.get("repo") or "").strip(), str(body.get("token") or "")))
        if path == "/library/download":
            return self._send(*start_download(str(body.get("repo") or "").strip(), str(body.get("stem") or ""),
                                              body.get("mmproj") or None, str(body.get("token") or ""), body.get("sha256")))
        m = re.fullmatch(r"/library/download/([0-9a-f]{8})/cancel", path)
        if m:
            return self._send(*cancel_download(m.group(1)))
        m = re.fullmatch(r"/library/download/([0-9a-f]{8})/remove", path)
        if m:
            return self._send(*remove_download(m.group(1)))
        if path == "/library/dirs":
            return self._send(*set_model_dirs(body))
        if path == "/comfy/scan":
            return self._send(*comfy_scan(body.get("path")))
        if path == "/comfy/starter":
            return self._send(*comfy_starter(str(body.get("path") or "")))
        if path == "/comfy/share":
            return self._send(*comfy_share(body))
        if path == "/library/delete":
            return self._send(*delete_model(str(body.get("id") or "")))
        m = re.fullmatch(r"/apiinfo/([\w.-]+)/settings", path)
        if m:
            code, out = api_settings(m.group(1), body, force=force)
            return self._send(code, out)
        m = re.fullmatch(r"/apiinfo/([\w.-]+)/test", path)
        if m:
            code, out = api_test(m.group(1))
            return self._send(code, out)
        m = re.fullmatch(r"/profile/([\w.-]+)", path)
        if m:
            if group_lock("models"):
                return self._send(423, dict(GROUP_LOCKED))
            code, out = do_profile(m.group(1), force=force)
            return self._send(code, out)
        m = re.fullmatch(r"/all/(start|stop|restart)", path)
        if m:
            code, out = do_all(m.group(1), force=force)
            return self._send(code, out)
        if path == "/machine":
            return self._send(*save_machine(body))
        if path == "/agent/folders/create":
            return self._send(*agent_folder_create(body.get("name")))
        if path == "/llama/args":
            if group_lock("profile"):
                return self._send(423, dict(GROUP_LOCKED))
            return self._send(*llama_args_set(str(body.get("model") or ""), body.get("args")))
        if path == "/self/update":
            return self._send(*self_update(body))
        if path == "/self/rollback":
            return self._send(*self_rollback())
        if path == "/self/app":
            return self._send(*app_request(body))
        if path == "/desktop/act":
            if not desktop_enabled():
                return self._send(403, {"error": "這台沒有開「讓模型操作這台的桌面」，請到這台的設定打開", "disabled": True})
            return self._send(*desktop_call("POST", "/desktop/act", body, timeout=60))
        if path == "/desktop/open":
            full = desktop_open_target(body.get("path"))
            if full is None:
                return self._send(400, {"error": "只能打開模型存放區、作品資料夾或Agent工作資料夾底下的資料夾"})
            if full == os.path.realpath(GEN_DIR):
                os.makedirs(GEN_DIR, mode=0o700, exist_ok=True)       # 還沒產過作品時資料夾還不存在
            return self._send(*desktop_call("POST", "/desktop/open", {"path": full}, timeout=20))
        if path == "/agent/folders/link":
            return self._send(*agent_link(body.get("path"), body.get("name")))
        if path == "/agent/folders/unlink":
            return self._send(*agent_unlink(str(body.get("name") or "")))
        if path == "/agent/fs/list":
            return self._send(*agent_list(body.get("folder"), body.get("path") or ""))
        if path == "/agent/fs/read":
            return self._send(*agent_read(body.get("folder"), body.get("path"), body.get("start"), body.get("lines"),
                                          body.get("raw") is True, body.get("offset"), body.get("length")))
        if path == "/agent/fs/edit":
            return self._send(*agent_edit(body.get("folder"), body.get("path"), body.get("old"), body.get("new"),
                                          body.get("replace_all") is True))
        if path == "/agent/fs/write":
            return self._send(*agent_write(body.get("folder"), body.get("path"), body.get("content")))
        if path == "/agent/fs/upload":
            return self._send(*agent_upload(body.get("folder"), body.get("name"), body.get("b64")))
        if path == "/agent/fs/save_gen":
            return self._send(*agent_save_gen(body.get("folder"), body.get("path"), body.get("job"), body.get("index"),
                                              str(body.get("by") or "")))
        if path == "/agent/fs/open":
            return self._send(*agent_open_file(body.get("folder"), body.get("path")))
        if path == "/agent/fs/search":
            return self._send(*agent_search(body.get("folder"), body.get("pattern"), body.get("path") or "",
                                            body.get("ext") or "", body.get("case") is True))
        if path == "/agent/exec":
            return self._send(*agent_exec(body.get("folder"), body.get("cmd"), body.get("timeout")))
        if path == "/agent/exec/cancel":
            return self._send(*agent_exec_cancel())
        if path == "/slots/add":
            return self._send(*add_slot(body))
        m = re.fullmatch(r"/(llama|sd)/build(/cancel)?", path)
        if m:
            if m.group(2):
                return self._send(*cancel_build(m.group(1)))
            want = body.get("min_build")
            return self._send(*start_build(m.group(1), want if type(want) is int and 0 < want < 10 ** 6 else 0))
        if path == "/basalt/install":
            return self._send(*start_basalt_install())
        if path == "/basalt/install/cancel":
            return self._send(*cancel_engine_install("basalt"))
        if path == "/basalt/download":
            return self._send(*start_basalt_download(str(body.get("model") or ""), str(body.get("token") or "")))
        if path == "/basalt/delete":
            return self._send(*delete_basalt_model(str(body.get("model") or "")))
        m = re.fullmatch(r"/(magnitude|mlx)/install(/cancel)?", path)
        if m:
            return self._send(*(cancel_engine_install if m.group(2) else start_gate_install)(m.group(1)))
        if path == "/mlx/check":
            code, out = mlx_repo(str(body.get("repo") or "").strip(), str(body.get("token") or ""))
            return self._send(code, {k: v for k, v in out.items() if not k.startswith("_")})
        if path == "/mlx/download":
            return self._send(*start_mlx_download(str(body.get("repo") or "").strip(), str(body.get("token") or "")))
        if path == "/mlx/delete":
            return self._send(*delete_mlx_model(str(body.get("model") or "")))
        if path == "/strata/install":
            return self._send(*start_strata_install(body))
        if path == "/strata/update":
            return self._send(*start_strata_update(body))
        if path == "/strata/install/cancel":
            return self._send(*cancel_strata_install())
        if path == "/comfy/bundle/install":
            return self._send(*comfy_install(body))
        if path == "/comfy/bundle/starter":
            return self._send(*comfy_starter())
        if path == "/comfy/bundle/cancel":
            return self._send(*comfy_cancel())
        if path == "/comfy/bundle/ctl":
            return self._send(*comfy_ctl(body))
        if path == "/library/hf/tree":
            return self._send(*hf_tree(str(body.get("repo") or "").strip(), str(body.get("token") or "")))
        if path == "/sd/download":
            return self._send(*sd_download(body.get("spec"), str(body.get("token") or "")))
        if path == "/sd/delete":
            return self._send(*sd_delete(str(body.get("id") or ""), body.get("keep_files") is True))
        if path == "/sd/admit":
            mdl = sd_manifest().get(str(body.get("model") or ""))
            if not mdl:
                return self._send(404, {"error": "沒有這顆畫圖／影片模型"})
            try:
                prm = sd_check_defaults({**mdl["defaults"], **{k: body[k] for k in ("width", "height", "frames", "fps") if body.get(k)}},
                                        mdl["kind"])
                loras = sd_pick_loras(body.get("loras"))
                place = str(body.get("place") or "auto")
                if place not in SD_PLACES:
                    raise ValueError("「權重放哪裡」的選項不對")
            except ValueError as ex:
                return self._send(400, {"error": str(ex)})
            return self._send(200, sd_admit(mdl, prm["width"], prm["height"], prm.get("frames") or 1,
                                            extra=sum(x["size_gib"] for x in loras), place=place))
        if path == "/sd/lora/delete":
            return self._send(*sd_lora_delete(str(body.get("name") or "")))
        m = re.fullmatch(r"/sd/upload/(status|cancel)", path)
        if m:
            fn = sd_upload_status if m.group(1) == "status" else sd_upload_cancel
            return self._send(*fn(str(body.get("kind") or ""), str(body.get("name") or "")))
        if path == "/sd/generate":
            return self._send(*sd_generate(body))
        if path == "/sd/media/upload":
            return self._send(*lip_upload(body))
        if path == "/sd/ffmpeg/install":
            return self._send(*ffmpeg_install())
        m = re.fullmatch(r"/remake/(cuts|frames|drop|join)", path)
        if m:
            return self._send(*{"cuts": remake_cuts, "frames": remake_frames, "drop": remake_drop, "join": remake_join}[m.group(1)](body))
        m = re.fullmatch(r"/lipsync/(setup|setup/cancel|variant|delete|upload|upload/preview|reuse|admit|generate)", path)
        if m:
            act = m.group(1)
            if act == "upload/preview":
                return self._send(*lip_upload_preview(body.get("up"), str(body.get("by") or ""), bool(body.get("admin"))))
            if act == "admit":
                return self._send(200, lip_admit(body))
            fn = {"setup": lip_setup, "variant": lip_set_variant, "delete": lip_delete_variant, "upload": lip_upload,
                  "reuse": lip_reuse, "generate": lip_generate}.get(act)
            return self._send(*(fn(body) if fn else lip_setup_cancel()))
        if path == "/voice/setup/cancel":
            return self._send(*voice_setup_cancel())
        if path.startswith("/voice/") and path[7:] in VOICE_POST:
            return self._send(*VOICE_POST[path[7:]](body))
        m = re.fullmatch(r"/sd/jobs/([0-9a-f]{8})/(cancel|delete)", path)
        if m:
            return self._send(*(sd_cancel if m.group(2) == "cancel" else sd_job_delete)(m.group(1)))
        if path == "/profiles/save":
            return self._send(*save_profile(body))
        m = re.fullmatch(r"/profiles/([a-z][a-z0-9_-]{0,31})/delete", path)
        if m:
            return self._send(*delete_profile(m.group(1)))
        m = re.fullmatch(r"/slot/([\w.-]+)/(edit|delete)", path)
        if m and (group_lock("models") or group_lock("profile")):
            return self._send(423, dict(GROUP_LOCKED))
        if m:
            return self._send(*(edit_slot(m.group(1), body) if m.group(2) == "edit" else delete_slot(m.group(1))))
        # ⚠️ 不提供「經 API 覆寫整份登錄檔」：拿到權杖的人就能把欄位的記錄檔指到 ~/.ssh/id_rsa，
        # 再從 /logs 讀出來。網頁上的管理只走上面幾個白名單端點（save_machine／add_slot／edit_slot）。
        return self._send(404, {"error": "找不到"})


# ---------------------------------------------------------------- 操作電腦（這台的桌面）
# 讓模型看這台的螢幕、控制滑鼠鍵盤。每台預設關閉（machine.desktop_enabled），要管理者在「這台的設定」打開；
# 每一步由主控台那邊有人按允許才送到這裡（或使用者在那次任務選了「這次都允許」）。
# 截圖一律縮到最寬 1280 給模型看；模型給的座標以截圖為準，這裡換回實際像素。
# Windows 以 SYSTEM 跑在看不到桌面的工作階段 0：改由「桌面小幫手」（--desktop-helper，使用者登入後以使用者身分啟動、
# 只聽 127.0.0.1、權杖放在使用者自己的 %LOCALAPPDATA%\xConsole）代為截圖與操作，代理只轉送。
DESKTOP_MAX_W = 1280
DESKTOP_TEXT_MAX = 500
DESKTOP_ACTIONS = ("click", "double_click", "right_click", "move", "drag", "type", "key", "scroll", "wait")
DESKTOP_KEY_RX = re.compile(r"(?:(?:ctrl|control|shift|alt|option|cmd|command|win|super|meta)\+){0,3}"
                            r"(?:[a-z0-9]|f[1-9]|f1[0-2]|enter|return|tab|esc|escape|backspace|delete|del|space|up|down|left|right|"
                            r"home|end|pageup|pagedown|insert|[-=\[\];',./`\\]|win|super|meta|cmd|command|ctrl|control|alt|option|shift)", re.I)


def _png(rgb, w, h):
    """RGB 位元組 → PNG（標準函式庫：zlib＋struct）。"""
    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib_crc(t + d))
    stride = w * 3
    raw = b"".join(b"\x00" + bytes(rgb[i * stride:(i + 1) * stride]) for i in range(h))
    import zlib
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) \
        + chunk(b"IDAT", zlib.compress(raw, 6)) + chunk(b"IEND", b"")


def zlib_crc(b):
    import zlib
    return zlib.crc32(b) & 0xffffffff


def _bgra_to_rgb(buf, w, h):
    rgb = bytearray(w * h * 3)
    rgb[0::3], rgb[1::3], rgb[2::3] = buf[2::4], buf[1::4], buf[0::4]
    return rgb


def desktop_user_dir(user=None):
    """桌面小幫手放權杖與程式的地方（使用者自己的資料夾，SYSTEM 也讀得到）。"""
    if user:
        return os.path.join(os.environ.get("SystemDrive", "C:") + "\\", "Users", user, "AppData", "Local", "xConsole")
    return os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "xConsole")


def _win_session_id():
    try:
        import ctypes
        sid = ctypes.c_ulong()
        ctypes.windll.kernel32.ProcessIdToSessionId(os.getpid(), ctypes.byref(sid))
        return sid.value
    except Exception:  # noqa: BLE001
        return None


def desktop_route():
    """回 ("direct", None)：代理自己就能操作；("helper", (port, token))：轉給桌面小幫手；(None, 原因)：這台不能。"""
    if OS == "windows":
        if _win_session_id() not in (0, None):
            return "direct", None
        user = (load_text(os.path.join(STATE_DIR, "desktop-user.txt")) or "").strip()
        if not user or not re.fullmatch(r"[\w .$-]{1,64}", user):
            return None, "這台的代理以系統服務身分執行，看不到桌面；請在這台重新執行一次安裝程式，裝上「桌面小幫手」"
        info = load_json(os.path.join(desktop_user_dir(user), "desktop-helper.json"), None)
        if not info or not info.get("port") or not info.get("token"):
            return None, f"桌面小幫手還沒啟動：請用 {user} 登入這台的桌面（登入後會自動啟動）"
        return "helper", (int(info["port"]), str(info["token"]))
    if OS == "darwin":
        return "direct", None
    # ponytail: 只做 X11（xdotool）；純 Wayland 截得到圖但點不了，所以照實說不能用，要支援再補 ydotool
    if not (os.environ.get("WAYLAND_DISPLAY") or os.environ.get("DISPLAY") or _linux_display_env()):
        return None, "這台沒有圖形桌面（沒有 X11 或 Wayland 工作階段）"
    if not _linux_env().get("DISPLAY"):
        return None, "這台是純 Wayland 桌面，滑鼠鍵盤送不進去；請登入時改選 X11（Xorg）工作階段"
    if not shutil.which("xdotool"):
        return None, "這台沒有送滑鼠鍵盤事件的工具：sudo apt install xdotool"
    return "direct", None


def _linux_display_env():
    """systemd 使用者服務沒有 DISPLAY：找這個帳號正在用的桌面工作階段。"""
    env = {}
    uid = os.getuid() if hasattr(os, "getuid") else 0
    run = f"/run/user/{uid}"
    way = sorted(glob.glob(os.path.join(run, "wayland-[0-9]")))
    if way:
        env.update(WAYLAND_DISPLAY=os.path.basename(way[0]), XDG_RUNTIME_DIR=run)
    if os.path.exists("/tmp/.X11-unix/X0"):
        env["DISPLAY"] = ":0"
        for xa in (os.path.join(HOME, ".Xauthority"), *glob.glob(os.path.join(run, "gdm", "Xauthority")),
                   *glob.glob(os.path.join(run, ".mutter-Xwaylandauth.*"))):
            if os.path.exists(xa):
                env["XAUTHORITY"] = xa
                break
    return env


# ---- Windows：GDI 截圖、SendInput
def _win_api():
    import ctypes
    from ctypes import wintypes
    u32, g32 = ctypes.windll.user32, ctypes.windll.gdi32
    try:
        u32.SetProcessDPIAware()
    except Exception:  # noqa: BLE001
        pass
    for f, res, args in ((u32.GetDC, ctypes.c_void_p, [ctypes.c_void_p]), (u32.ReleaseDC, ctypes.c_int, [ctypes.c_void_p, ctypes.c_void_p]),
                         (g32.CreateCompatibleDC, ctypes.c_void_p, [ctypes.c_void_p]),
                         (g32.CreateCompatibleBitmap, ctypes.c_void_p, [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]),
                         (g32.SelectObject, ctypes.c_void_p, [ctypes.c_void_p, ctypes.c_void_p]),
                         (g32.DeleteObject, ctypes.c_int, [ctypes.c_void_p]), (g32.DeleteDC, ctypes.c_int, [ctypes.c_void_p]),
                         (g32.SetStretchBltMode, ctypes.c_int, [ctypes.c_void_p, ctypes.c_int]),
                         (g32.StretchBlt, ctypes.c_int, [ctypes.c_void_p] + [ctypes.c_int] * 4 + [ctypes.c_void_p] + [ctypes.c_int] * 4 + [wintypes.DWORD]),
                         (g32.GetDIBits, ctypes.c_int, [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint])):
        f.restype, f.argtypes = res, args
    return ctypes, u32, g32


def _win_capture(max_w):
    ctypes, u32, g32 = _win_api()
    sw, sh = u32.GetSystemMetrics(0), u32.GetSystemMetrics(1)
    k = min(1.0, max_w / sw) if sw else 1.0
    w, h = max(1, int(sw * k)), max(1, int(sh * k))
    hdc = u32.GetDC(None)
    mdc = g32.CreateCompatibleDC(hdc)
    bmp = g32.CreateCompatibleBitmap(hdc, w, h)
    old = g32.SelectObject(mdc, bmp)
    try:
        g32.SetStretchBltMode(mdc, 4)                       # HALFTONE：縮小不會一格一格糊掉
        if not g32.StretchBlt(mdc, 0, 0, w, h, hdc, 0, 0, sw, sh, 0x00CC0020 | 0x40000000):
            raise RuntimeError("擷取不到螢幕（可能在登入畫面、鎖定畫面或 UAC 確認視窗）")

        class BIH(ctypes.Structure):
            _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32), ("biHeight", ctypes.c_int32),
                        ("biPlanes", ctypes.c_uint16), ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
                        ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int32), ("biYPelsPerMeter", ctypes.c_int32),
                        ("biClrUsed", ctypes.c_uint32), ("biClrImportant", ctypes.c_uint32)]
        bi = BIH(ctypes.sizeof(BIH), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        buf = ctypes.create_string_buffer(w * h * 4 + 1024)
        g32.GetDIBits(mdc, bmp, 0, h, buf, ctypes.byref(bi), 0)
    finally:
        g32.SelectObject(mdc, old)
        g32.DeleteObject(bmp)
        g32.DeleteDC(mdc)
        u32.ReleaseDC(None, hdc)
    return _png(_bgra_to_rgb(buf.raw[:w * h * 4], w, h), w, h), w, h, sw, sh


WIN_VK = {"enter": 0x0D, "return": 0x0D, "tab": 0x09, "esc": 0x1B, "escape": 0x1B, "backspace": 0x08, "delete": 0x2E, "del": 0x2E,
          "space": 0x20, "up": 0x26, "down": 0x28, "left": 0x25, "right": 0x27, "home": 0x24, "end": 0x23, "pageup": 0x21,
          "pagedown": 0x22, "insert": 0x2D, "ctrl": 0x11, "control": 0x11, "shift": 0x10, "alt": 0x12, "option": 0x12,
          "win": 0x5B, "super": 0x5B, "meta": 0x5B, "cmd": 0x11, "command": 0x11,
          **{f"f{i}": 0x6F + i for i in range(1, 13)}, "-": 0xBD, "=": 0xBB, "[": 0xDB, "]": 0xDD, ";": 0xBA, "'": 0xDE,
          ",": 0xBC, ".": 0xBE, "/": 0xBF, "`": 0xC0, "\\": 0xDC}


def _win_input():
    import ctypes

    class KI(ctypes.Structure):
        _fields_ = [("wVk", ctypes.c_ushort), ("wScan", ctypes.c_ushort), ("dwFlags", ctypes.c_ulong),
                    ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.c_size_t)]

    class MI(ctypes.Structure):
        _fields_ = [("dx", ctypes.c_long), ("dy", ctypes.c_long), ("mouseData", ctypes.c_ulong), ("dwFlags", ctypes.c_ulong),
                    ("time", ctypes.c_ulong), ("dwExtraInfo", ctypes.c_size_t)]

    class U(ctypes.Union):
        _fields_ = [("ki", KI), ("mi", MI), ("pad", ctypes.c_byte * 32)]

    class INPUT(ctypes.Structure):
        _fields_ = [("type", ctypes.c_ulong), ("u", U)]

    u32 = ctypes.windll.user32
    u32.SendInput.argtypes = [ctypes.c_uint, ctypes.c_void_p, ctypes.c_int]

    def send(*items):
        arr = (INPUT * len(items))(*items)
        u32.SendInput(len(items), ctypes.byref(arr), ctypes.sizeof(INPUT))

    def key(vk=0, scan=0, flags=0):
        i = INPUT(1)
        i.u.ki = KI(vk, scan, flags, 0, 0)
        return i

    def mouse(flags, data=0):
        i = INPUT(0)
        i.u.mi = MI(0, 0, data & 0xFFFFFFFF, flags, 0, 0)
        return i
    return u32, send, key, mouse


def _win_act(a, x, y, x2, y2, text, keys, dy):
    u32, send, key, mouse = _win_input()
    if a in ("click", "double_click", "right_click", "move", "drag"):
        u32.SetCursorPos(x, y)
        time.sleep(0.05)
    if a == "click":
        send(mouse(0x02), mouse(0x04))
    elif a == "double_click":
        send(mouse(0x02), mouse(0x04))
        time.sleep(0.08)
        send(mouse(0x02), mouse(0x04))
    elif a == "right_click":
        send(mouse(0x08), mouse(0x10))
    elif a == "drag":
        send(mouse(0x02))
        for i in range(1, 11):
            u32.SetCursorPos(int(x + (x2 - x) * i / 10), int(y + (y2 - y) * i / 10))
            time.sleep(0.02)
        send(mouse(0x04))
    elif a == "scroll":
        if x is not None:
            u32.SetCursorPos(x, y)
        send(mouse(0x0800, int(-dy * 120)))
    elif a == "type":
        units = text.encode("utf-16-le")
        for i in range(0, len(units), 2):
            cu = int.from_bytes(units[i:i + 2], "little")
            send(key(0, cu, 0x0004), key(0, cu, 0x0004 | 0x0002))     # KEYEVENTF_UNICODE（中文也打得出來）
            time.sleep(0.005)
    elif a == "key":
        parts = keys.lower().split("+")
        vks = [WIN_VK.get(p) or (ord(p.upper()) if len(p) == 1 and p.isalnum() else None) for p in parts]
        if None in vks:
            raise ValueError(f"不認得的按鍵：{keys}")
        send(*[key(v) for v in vks])
        send(*[key(v, 0, 0x0002) for v in reversed(vks)])


# ---- macOS：screencapture／sips 截圖、CoreGraphics 送事件
MAC_KEY = {"enter": 36, "return": 36, "tab": 48, "space": 49, "backspace": 51, "delete": 117, "del": 117, "esc": 53, "escape": 53,
           "left": 123, "right": 124, "down": 125, "up": 126, "home": 115, "end": 119, "pageup": 116, "pagedown": 121,
           **{c: i for i, c in enumerate("asdfhgzxcv")}, "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17,
           "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "=": 24, "9": 25, "7": 26, "-": 27, "8": 28, "0": 29,
           "]": 30, "o": 31, "u": 32, "[": 33, "i": 34, "p": 35, "l": 37, "j": 38, "'": 39, "k": 40, ";": 41, "\\": 42,
           ",": 43, "/": 44, "n": 45, "m": 46, ".": 47, "`": 50, **{f"f{i}": c for i, c in
                                                                 enumerate((122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111), 1)}}
MAC_FLAG = {"cmd": 0x100000, "command": 0x100000, "meta": 0x100000, "win": 0x100000, "super": 0x100000,
            "shift": 0x20000, "ctrl": 0x40000, "control": 0x40000, "alt": 0x80000, "option": 0x80000}


def _mac_cg():
    import ctypes
    cg = ctypes.CDLL("/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices")

    class P(ctypes.Structure):
        _fields_ = [("x", ctypes.c_double), ("y", ctypes.c_double)]
    cg.CGEventCreateMouseEvent.restype = ctypes.c_void_p
    cg.CGEventCreateMouseEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint32, P, ctypes.c_uint32]
    cg.CGEventCreateKeyboardEvent.restype = ctypes.c_void_p
    cg.CGEventCreateKeyboardEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint16, ctypes.c_bool]
    cg.CGEventCreateScrollWheelEvent.restype = ctypes.c_void_p
    cg.CGEventCreateScrollWheelEvent.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_int32]
    cg.CGEventPost.argtypes = [ctypes.c_uint32, ctypes.c_void_p]
    cg.CGEventSetFlags.argtypes = [ctypes.c_void_p, ctypes.c_uint64]
    cg.CGEventKeyboardSetUnicodeString.argtypes = [ctypes.c_void_p, ctypes.c_ulong, ctypes.c_void_p]
    cg.CGEventSetIntegerValueField.argtypes = [ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int64]
    cg.CFRelease.argtypes = [ctypes.c_void_p]
    cg.CGMainDisplayID.restype = ctypes.c_uint32
    cg.CGDisplayPixelsWide.argtypes = cg.CGDisplayPixelsHigh.argtypes = [ctypes.c_uint32]
    cg.CGDisplayPixelsWide.restype = cg.CGDisplayPixelsHigh.restype = ctypes.c_size_t
    return ctypes, cg, P


def _mac_capture(max_w):
    _, cg, _ = _mac_cg()
    did = cg.CGMainDisplayID()
    lw, lh = cg.CGDisplayPixelsWide(did), cg.CGDisplayPixelsHigh(did)       # 邏輯座標（滑鼠事件用這個）
    d = tempfile.mkdtemp(prefix="xc-shot-")
    try:
        p = os.path.join(d, "s.png")
        rc, _, err = sh(["screencapture", "-x", "-m", "-t", "png", p], timeout=20)
        if rc != 0 or not os.path.exists(p) or os.path.getsize(p) < 100:
            raise RuntimeError("擷取不到螢幕：請到「系統設定 › 隱私權與安全性 › 螢幕錄製」允許執行代理的 Python")
        sh(["sips", "--resampleWidth", str(min(max_w, lw)), p], timeout=30)
        _, info, _ = sh(["sips", "-g", "pixelWidth", "-g", "pixelHeight", p], timeout=20)
        w = int(re.search(r"pixelWidth:\s*(\d+)", info).group(1))
        h = int(re.search(r"pixelHeight:\s*(\d+)", info).group(1))
        with open(p, "rb") as fh:
            return fh.read(), w, h, lw, lh
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _mac_act(a, x, y, x2, y2, text, keys, dy):
    ctypes, cg, P = _mac_cg()

    def post(ev):
        cg.CGEventPost(0, ev)
        cg.CFRelease(ev)

    def m(kind, px, py, btn=0, clicks=1):
        ev = cg.CGEventCreateMouseEvent(None, kind, P(px, py), btn)
        if clicks > 1:
            cg.CGEventSetIntegerValueField(ev, 1, clicks)            # kCGMouseEventClickState
        post(ev)
    if a in ("click", "double_click", "move", "drag", "right_click"):
        m(5, x, y)
        time.sleep(0.05)
    if a == "click":
        m(1, x, y); m(2, x, y)
    elif a == "double_click":
        m(1, x, y); m(2, x, y); m(1, x, y, 0, 2); m(2, x, y, 0, 2)
    elif a == "right_click":
        m(3, x, y, 1); m(4, x, y, 1)
    elif a == "drag":
        m(1, x, y)
        for i in range(1, 11):
            m(6, x + (x2 - x) * i / 10, y + (y2 - y) * i / 10)
            time.sleep(0.02)
        m(2, x2, y2)
    elif a == "scroll":
        ev = cg.CGEventCreateScrollWheelEvent(None, 0, 1, int(-dy * 3))
        post(ev)
    elif a == "type":
        for ch in text:
            units = ch.encode("utf-16-le")
            arr = (ctypes.c_uint16 * (len(units) // 2)).from_buffer_copy(units)
            for down in (True, False):
                ev = cg.CGEventCreateKeyboardEvent(None, 0, down)
                cg.CGEventKeyboardSetUnicodeString(ev, len(arr), arr)
                post(ev)
            time.sleep(0.005)
    elif a == "key":
        parts = keys.lower().split("+")
        if parts == ["cmd"] or parts == ["command"] or parts == ["win"]:
            parts = ["cmd", "space"]                         # macOS 沒有單按的「開始」鍵：換成 Spotlight
        flags = sum(MAC_FLAG.get(p, 0) for p in parts[:-1])
        code = MAC_KEY.get(parts[-1])
        if code is None or any(p not in MAC_FLAG for p in parts[:-1]):
            raise ValueError(f"不認得的按鍵：{keys}")
        for down in (True, False):
            ev = cg.CGEventCreateKeyboardEvent(None, code, down)
            if flags:
                cg.CGEventSetFlags(ev, flags)
            post(ev)


# ---- Linux：grim／ImageMagick 截圖、xdotool 送事件（X11）
def _linux_env():
    return {**os.environ, **_linux_display_env(), **{k: v for k, v in os.environ.items() if k in ("DISPLAY", "WAYLAND_DISPLAY")}}


def _linux_capture(max_w):
    env = _linux_env()
    d = tempfile.mkdtemp(prefix="xc-shot-")
    try:
        p = os.path.join(d, "s.png")
        tries = ([["grim", p]] if env.get("WAYLAND_DISPLAY") else []) + [["import", "-window", "root", p], ["gnome-screenshot", "-f", p], ["scrot", "-o", p]]
        for cmd in tries:
            if shutil.which(cmd[0]):
                subprocess.run(cmd, env=env, capture_output=True, timeout=30)
                if os.path.exists(p) and os.path.getsize(p) > 100:
                    break
        else:
            raise RuntimeError("這台沒有截圖工具：sudo apt install imagemagick xdotool")
        if not os.path.exists(p):
            raise RuntimeError("擷取不到螢幕")
        sw, sh_ = _png_size(p)
        if sw > max_w and shutil.which("convert"):
            subprocess.run(["convert", p, "-resize", f"{max_w}x", p], capture_output=True, timeout=30)
        w, h = _png_size(p)
        with open(p, "rb") as fh:
            return fh.read(), w, h, sw, sh_
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _png_size(p):
    with open(p, "rb") as fh:
        head = fh.read(24)
    return struct.unpack(">II", head[16:24])


def _linux_act(a, x, y, x2, y2, text, keys, dy):
    env = _linux_env()
    if shutil.which("xdotool") and env.get("DISPLAY"):
        run = lambda *args: subprocess.run(["xdotool", *[str(v) for v in args]], env=env, capture_output=True, timeout=30)  # noqa: E731
        if a in ("click", "double_click", "right_click", "move", "drag"):
            run("mousemove", x, y)
        if a == "click":
            run("click", 1)
        elif a == "double_click":
            run("click", "--repeat", 2, 1)
        elif a == "right_click":
            run("click", 3)
        elif a == "drag":
            run("mousedown", 1); run("mousemove", x2, y2); run("mouseup", 1)
        elif a == "scroll":
            run("click", "--repeat", max(1, abs(int(dy))), 5 if dy > 0 else 4)
        elif a == "type":
            run("type", "--delay", 8, "--", text)
        elif a == "key":
            run("key", "--", keys.replace("cmd", "super").replace("win", "super").replace("enter", "Return").replace("esc", "Escape"))
        return
    raise RuntimeError("這台沒有可以送滑鼠鍵盤事件的工具：sudo apt install xdotool（Wayland 桌面請改用 X11 工作階段）")


def desktop_capture_direct(max_w=DESKTOP_MAX_W):
    fn = {"windows": _win_capture, "darwin": _mac_capture}.get(OS, _linux_capture)
    png, w, h, pw, ph = fn(max_w)
    return {"png": base64.b64encode(png).decode(), "width": w, "height": h, "screen_w": pw, "screen_h": ph}


def desktop_check_action(body, w, h):
    """模型給的動作：種類白名單、座標在截圖範圍內、文字長度、按鍵格式。回 (乾淨的動作, 錯誤)。"""
    a = body.get("action")
    if a not in DESKTOP_ACTIONS:
        return None, f"不支援的動作：{a}"
    out = {"action": a}
    if a in ("click", "double_click", "right_click", "move", "drag") or (a == "scroll" and body.get("x") is not None):
        for k in ("x", "y") + (("x2", "y2") if a == "drag" else ()):
            try:
                v = int(round(float(body.get(k))))
            except (TypeError, ValueError):
                return None, f"{k} 要是數字"
            lim = w if k.startswith("x") else h
            if not 0 <= v < lim:
                return None, f"{k}={v} 超出截圖範圍（0～{lim - 1}）"
            out[k] = v
    if a == "type":
        t = body.get("text")
        if not isinstance(t, str) or not t or len(t) > DESKTOP_TEXT_MAX or "\x00" in t:
            return None, f"要打的字要是 1～{DESKTOP_TEXT_MAX} 字"
        out["text"] = t
    if a == "key":
        k = str(body.get("keys") or "").strip()
        if not DESKTOP_KEY_RX.fullmatch(k):
            return None, f"不認得的按鍵組合：{k[:40]}"
        out["keys"] = k
    if a == "scroll":
        try:
            out["dy"] = max(-20, min(20, int(body.get("dy") or 3)))
        except (TypeError, ValueError):
            return None, "捲動量要是整數"
    if a == "wait":
        try:
            out["seconds"] = max(0.5, min(10.0, float(body.get("seconds") or 2)))
        except (TypeError, ValueError):
            out["seconds"] = 2.0
    return out, None


def desktop_act_direct(body):
    """執行一個動作。座標以截圖（width×height）為準，換算成實際螢幕座標。"""
    w, h = int(body.get("width") or 0), int(body.get("height") or 0)
    sw, sh_ = int(body.get("screen_w") or 0), int(body.get("screen_h") or 0)
    if not (w and h and sw and sh_):
        return 400, {"error": "缺少截圖尺寸，請先截一張圖"}
    act, err = desktop_check_action(body, w, h)
    if err:
        return 400, {"error": err}
    a = act["action"]
    if a == "wait":
        time.sleep(act["seconds"])
        return 200, {"ok": True}
    sc = lambda v, a_, b_: None if v is None else int(round(v * b_ / a_))  # noqa: E731
    x, y = sc(act.get("x"), w, sw), sc(act.get("y"), h, sh_)
    x2, y2 = sc(act.get("x2"), w, sw), sc(act.get("y2"), h, sh_)
    fn = {"windows": _win_act, "darwin": _mac_act}.get(OS, _linux_act)
    try:
        fn(a, x, y, x2, y2, act.get("text", ""), act.get("keys", ""), act.get("dy", 0))
    except (RuntimeError, ValueError, OSError) as ex:
        return 400, {"error": str(ex)}
    return 200, {"ok": True}


def desktop_open_target(path):
    """「開啟位置」能打開的資料夾：模型存放區、畫圖模型區、Agent工作資料夾底下的，以及作品資料夾本身（不含底下）。
    一律先realpath再比對，「..」與指向外面的捷徑都會還原成真正的位置，跳不出去。不在範圍內回None。"""
    raw = str(path or "")
    if not raw or "\x00" in raw:
        return None
    full = os.path.realpath(raw)
    if full == os.path.realpath(GEN_DIR):
        return full
    reg = registry()
    roots = [gguf_root(reg), sd_root(reg), AGENT_ROOT, *agent_links(reg).values(), *model_dirs(reg)]
    if any(full == os.path.realpath(r) or full.startswith(os.path.realpath(r) + os.sep) for r in roots if r):
        return full
    return None


def desktop_open_direct(path, file=False):
    """用檔案總管（Finder）打開一個資料夾；file＝用預設程式打開一個檔案（只限看的類型）。
    只開允許範圍裡的（代理那邊另外限定模型存放區與工作資料夾）。"""
    full = in_browse_roots(path)
    if full is None:
        return 400, {"error": "只能打開家目錄、資料磁碟或外接碟裡的資料夾"}
    if file:
        if not os.path.isfile(full) or os.path.splitext(full)[1].lower().lstrip(".") not in AGENT_OPEN_EXT:
            return 400, {"error": "只能用預設程式打開網頁、圖片、文件這類檔案"}
    elif not os.path.isdir(full):
        return 404, {"error": "沒有這個資料夾"}
    if OS == "windows":
        subprocess.Popen(["explorer", full])
    elif OS == "darwin":
        subprocess.Popen(["open", full])
    else:
        subprocess.Popen(["xdg-open", full], env=_linux_env())
    return 200, {"ok": True}


def desktop_call(method, path, body=None, timeout=60):
    """操作電腦的入口：代理自己能做就直接做，不能就轉給桌面小幫手。"""
    how, extra = desktop_route()
    if how is None:
        return 409, {"error": extra, "unavailable": True}
    if how == "helper":
        port, tok = extra
        req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method,
                                     data=json.dumps(body or {}).encode() if method == "POST" else None,
                                     headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"})
        try:
            with LOCAL.open(req, timeout=timeout) as r:
                return r.status, json.load(r)
        except urllib.error.HTTPError as ex:
            try:
                return ex.code, json.load(ex)
            except Exception:  # noqa: BLE001
                return ex.code, {"error": f"桌面小幫手回 {ex.code}"}
        except Exception as ex:  # noqa: BLE001
            return 502, {"error": f"連不上桌面小幫手（{str(ex)[:80]}）：請確認有人登入這台的桌面"}
    return desktop_dispatch(method, path, body or {})


def desktop_dispatch(method, path, body):
    try:
        if path == "/desktop/info":
            return 200, {"ok": True, "os": OS, "how": desktop_route()[0]}
        if path == "/desktop/screenshot":
            return 200, desktop_capture_direct()
        if path == "/desktop/act":
            return desktop_act_direct(body)
        if path == "/desktop/open":
            return desktop_open_direct(body.get("path"), body.get("file") is True)
    except (RuntimeError, OSError) as ex:
        return 500, {"error": str(ex)}
    return 404, {"error": "找不到"}


def desktop_enabled(reg=None):
    return bool((reg or registry())["machine"].get("desktop_enabled"))


def desktop_status():
    how, why = desktop_route()
    return 200, {"enabled": desktop_enabled(), "available": how is not None, "how": how, "why": why if how is None else None, "os": OS}


AGENT_FILE = os.path.abspath(__file__)


def _compiles(path):
    import py_compile
    try:
        py_compile.compile(path, doraise=True, cfile=path + "c")
        return None
    except py_compile.PyCompileError as ex:
        return str(ex)[:200]
    finally:
        if os.path.exists(path + "c"):
            os.remove(path + "c")


def _swap_in(tmp):
    """把核對過的新程式換上：現在這份留成 .bak（可以退回），Windows 的桌面小幫手那一份也一起換，回應送出後結束讓服務重啟。"""
    shutil.copy2(AGENT_FILE, AGENT_FILE + ".bak")
    os.replace(tmp, AGENT_FILE)
    if OS == "windows":
        user = (load_text(os.path.join(STATE_DIR, "desktop-user.txt")) or "").strip()
        hp = os.path.join(desktop_user_dir(user), "desktop", "xconsole_agent.py") if user else None
        if hp and os.path.isfile(hp):
            try:
                shutil.copy2(AGENT_FILE, hp)
            except OSError:
                pass

    def bye():
        time.sleep(1.5)
        os._exit(3)                       # 不是 0：Windows 排程要「失敗」才會重新啟動；systemd／launchd 一律重啟
    threading.Thread(target=bye, daemon=True).start()


def file_sha(path):
    try:
        with open(path, "rb") as fh:
            return hashlib.sha256(fh.read()).hexdigest()
    except OSError:
        return None


def self_update(body):
    """主控台推來的新版代理：核對 sha256、先編譯一次，舊的留 .bak，再換上；回應送出後結束，由服務管理員重新帶起。"""
    try:
        data = base64.b64decode(str(body.get("code") or ""), validate=True)
    except (ValueError, TypeError):
        return 400, {"error": "程式內容格式不對"}
    want = str(body.get("sha256") or "").lower()
    if not data or len(data) > 4 * 1024 * 1024 or hashlib.sha256(data).hexdigest() != want:
        return 400, {"error": "程式內容的 sha256 對不上，不更新"}
    if b"xconsole-agent" not in data:
        return 400, {"error": "這不像 xConsole 的代理程式"}
    tmp = AGENT_FILE + ".new"
    with open(tmp, "wb") as fh:
        fh.write(data)
    err = _compiles(tmp)
    if err:
        os.remove(tmp)
        return 400, {"error": f"新版編譯不過，不更新：{err}"}
    _swap_in(tmp)
    return 200, {"ok": True, "sha256": want, "restarting": True}


def self_rollback():
    """退回上一版代理（上次更新留下的 .bak）。現在這份變成 .bak，所以再按一次就回到剛才那版。"""
    bak = AGENT_FILE + ".bak"
    if not os.path.isfile(bak):
        return 404, {"error": "這台沒有上一版的代理可以退回（還沒經主控台更新過）"}
    tmp = AGENT_FILE + ".new"
    shutil.copy2(bak, tmp)
    err = _compiles(tmp)
    if err:
        os.remove(tmp)
        return 400, {"error": f"上一版編譯不過，不退回：{err}"}
    sha = file_sha(tmp)
    _swap_in(tmp)
    return 200, {"ok": True, "sha256": sha, "restarting": True}


# ---- 桌面App遠端更新（清單 #30）：實際的下載、核對與安裝在 install/app_updater.py。
# Linux、macOS 那一份由 root 擁有、由 root 執行，代理只寫要求檔（版本號與編號）、讀結果；Windows 代理本身是 SYSTEM，直接呼叫。
APP_ROOT_HELPER = {"linux": "/usr/local/libexec/xconsole/app_updater.py",
                   "darwin": "/Library/Application Support/xConsole/libexec/app_updater.py"}
APP_ROOT_STATUS = {"linux": "/var/lib/xconsole-app-update", "darwin": "/Library/Application Support/xConsole/app-update"}
APP_REQUEST = os.path.join(STATE_DIR, "app-request.json")
APP_MOD = {}
APP_INFO = {"at": 0, "rows": None, "busy": False}
APP_RUN = {"busy": False}
APP_LOCK = threading.Lock()


def app_helper_path():
    return os.path.join(os.path.dirname(AGENT_FILE), "app_updater.py") if OS == "windows" else APP_ROOT_HELPER[OS]


def app_status_dir():
    return os.path.join(STATE_DIR, "app-update") if OS == "windows" else APP_ROOT_STATUS[OS]


def root_module(p, name, cache, what):
    """回 (模組, None) 或 (None, 給人看的原因)。只載入 root／SYSTEM 才改得了的那一份。"""
    if not os.path.isfile(p):
        return None, f"這台不是用大量部署安裝程式裝的（或是舊版安裝程式），沒有{what}的元件；用新版安裝程式重裝一次就有"
    if OS != "windows":
        st = os.stat(p)
        if st.st_uid != 0 or st.st_mode & 0o022:
            return None, f"{what}元件不是 root 擁有、或別人改得了，不使用"
    mt = os.path.getmtime(p)
    if cache.get("mt") != mt:
        import importlib.util
        spec = importlib.util.spec_from_file_location(name, p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        cache.update(mt=mt, mod=mod)
    return cache["mod"], None


def app_module():
    if DESKTOP_AGENT:
        return None, "這台的代理就是桌面App本身，請在那台的App裡更新"
    return root_module(app_helper_path(), "xconsole_app_updater", APP_MOD, "遠端更新桌面App")


def _app_refresh(mod):
    try:
        APP_INFO["rows"] = mod.installed()
        APP_INFO["at"] = time.time()
    finally:
        APP_INFO["busy"] = False


def app_installed(wait=False):
    """各使用者裝的桌面App版本（快取一分鐘；Windows 要跑 PowerShell，所以平常在背景更新，/self 不等它）。"""
    mod, _ = app_module()
    if not mod:
        return None
    if time.time() - APP_INFO["at"] > 60:
        with APP_LOCK:
            go = not APP_INFO["busy"]
            APP_INFO["busy"] = APP_INFO["busy"] or go
        if go:
            if wait:
                _app_refresh(mod)
            else:
                threading.Thread(target=_app_refresh, args=(mod,), daemon=True).start()
    return APP_INFO["rows"]


def app_state():
    mod, why = app_module()
    if not mod:
        return 200, {"supported": False, "why": why}
    return 200, {"supported": True, "status": mod.load_status(app_status_dir()), "installed": app_installed(wait=True),
                 "busy": APP_RUN["busy"]}


def app_request(body):
    mod, why = app_module()
    if not mod:
        return 400, {"error": why, "unsupported": True}
    ver, rid = str(body.get("version") or ""), str(body.get("id") or "")
    if not mod.VER_RX.fullmatch(ver) or not mod.ID_RX.fullmatch(rid):
        return 400, {"error": "版本號或要求編號格式不對"}
    if OS != "windows":
        with open(APP_REQUEST, "w", encoding="utf-8") as fh:   # 原地寫完再關檔：systemd 的 PathChanged 看的是寫完關檔
            json.dump({"version": ver, "id": rid, "at": int(time.time())}, fh)
        APP_INFO["at"] = 0
        return 200, {"queued": True}
    with APP_LOCK:
        if APP_RUN["busy"]:
            return 200, {"queued": False, "busy": True}
        APP_RUN["busy"] = True

    def go():
        try:
            mod.run(ver, rid, app_status_dir())
        finally:
            APP_RUN["busy"] = False
            APP_INFO["at"] = 0
    threading.Thread(target=go, daemon=True).start()
    return 200, {"queued": True}


# ---- 顯示卡功耗上限（清單 #29）：實際的查詢與設定在 install/gpu_power.py。
# Linux 那一份由 root 擁有、由 root 執行，代理只寫要求檔（瓦數與編號）、讀結果；Windows 代理本身是 SYSTEM，直接呼叫。
POWER_ROOT_HELPER = "/usr/local/libexec/xconsole/gpu_power.py"
POWER_ROOT_STATUS = "/var/lib/xconsole-gpu-power"
POWER_REQUEST = os.path.join(STATE_DIR, "gpu-power-request.json")
POWER_FILE = os.path.join(STATE_DIR, "gpu-power.json")
POWER_WAIT = 300                 # Linux 等 root 處理要求的上限
POWER_MOD = {}


def power_module():
    if DESKTOP_AGENT:
        return None, "個人版的代理沒有權限設定顯卡功耗上限，要由大量部署安裝的系統代理來設"
    if OS == "darwin":
        return None, "Mac的顯示晶片沒有可設定的功耗上限"
    if registry()["machine"].get("memory_model", "discrete") != "discrete":
        return None, "這台是統一記憶體的機器（AMD APU、Jetson、DGX Spark），沒有可設定的顯卡功耗上限"
    p = os.path.join(os.path.dirname(AGENT_FILE), "gpu_power.py") if OS == "windows" else POWER_ROOT_HELPER
    return root_module(p, "xconsole_gpu_power", POWER_MOD, "設定顯卡功耗上限")


def power_sync():
    """跟群組已套用的那一版對齊：瓦數變了或代理重新啟動（開機後上限會回到原廠值）就重設；
    欄位清空或換到別的群組就還原原廠預設；從沒設過的機器不動。"""
    want = (group_state().get("active") or {}).get("gpu_power_limit")
    cur = load_json(POWER_FILE, None) or {}
    mod = None
    if cur.get("pending"):
        mod, _ = power_module()
        res = mod.load_status(POWER_ROOT_STATUS) if mod else None
        if res and res.get("id") == cur["pending"]:
            cur.update(result=res, pending=None)
        elif time.time() - cur.get("asked", 0) < POWER_WAIT:
            return
        else:
            cur.update(pending=None, result={"state": "failed", "want": cur.get("want"), "cards": [], "at": int(time.time()),
                                             "why": "root 的功耗元件沒有回應（xconsole-gpu-power.path 沒在執行？）"})
        save_json(POWER_FILE, cur)
    if want == cur.get("want") and cur.get("boot") == GROUP_BOOT and cur.get("result"):
        return
    if want is None and cur.get("want") is None:
        return
    if not mod:
        mod, why = power_module()
    cur.update(want=want, boot=GROUP_BOOT)
    if not mod:
        cur["result"] = {"state": "unsupported", "want": want, "why": why, "cards": [], "at": int(time.time())}
    elif OS == "windows":
        cur["result"] = mod.apply(want)
    else:
        rid = secrets.token_hex(6)
        with open(POWER_REQUEST, "w", encoding="utf-8") as fh:    # 原地寫完再關檔：systemd 的 PathChanged 看的是寫完關檔
            json.dump({"watts": want, "id": rid, "at": int(time.time())}, fh)
        cur.update(pending=rid, asked=time.time(), result=None)
    save_json(POWER_FILE, cur)


def power_public():
    cur = load_json(POWER_FILE, None) or {}
    if cur.get("want") is None and not cur.get("result"):
        return None
    r = cur.get("result") or {}
    return {"want": cur.get("want"), "state": "pending" if cur.get("pending") else r.get("state"), "why": r.get("why"),
            "cards": [{k: c.get(k) for k in ("name", "limit", "min", "max", "default", "why")} for c in r.get("cards") or []],
            "at": r.get("at")}


def run_desktop_helper():
    """桌面小幫手：使用者登入後以使用者身分啟動，只聽 127.0.0.1、要權杖。權杖與埠寫在使用者自己的資料夾給代理讀。"""
    d = desktop_user_dir()
    os.makedirs(d, exist_ok=True)
    tok = secrets.token_urlsafe(32)

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _out(self, code, obj):
            b = json.dumps(obj, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            self.wfile.write(b)

        def _ok(self):
            got = self.headers.get("Authorization") or ""
            if not (got.startswith("Bearer ") and secrets.compare_digest(got[7:], tok)):
                self._out(401, {"error": "需要權杖"})
                return False
            return True

        def do_GET(self):  # noqa: N802
            if self._ok():
                self._out(*desktop_dispatch("GET", self.path.split("?")[0], {}))

        def do_POST(self):  # noqa: N802
            if not self._ok():
                return
            try:
                n = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(min(n, 1 << 20)) or b"{}")
            except Exception:  # noqa: BLE001
                body = {}
            self._out(*desktop_dispatch("POST", self.path.split("?")[0], body))
    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    p = os.path.join(d, "desktop-helper.json")
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump({"port": srv.server_address[1], "token": tok, "pid": os.getpid()}, fh)
    os.replace(tmp, p)

    def watch():
        # 代理更新時會把這份程式換掉：發現檔案變了就用新版重新啟動自己（排程只在登入時帶一次，不會幫忙重啟）
        try:
            mt = os.path.getmtime(AGENT_FILE)
        except OSError:
            return
        while True:
            time.sleep(20)
            try:
                if os.path.getmtime(AGENT_FILE) != mt:
                    kw = {"creationflags": 0x00000008 | 0x00000200} if OS == "windows" else {"start_new_session": True}
                    subprocess.Popen([sys.executable, AGENT_FILE, "--desktop-helper"], **kw)
                    os._exit(0)
            except OSError:
                continue
    threading.Thread(target=watch, daemon=True).start()
    srv.serve_forever()



def _warm_caches():
    """代理一啟動就在背景把慢的查詢先跑一次（磁碟種類、llama-server 版本、顯示卡用量），使用者第一次開頁不用等。"""
    for fn in (storage_choices, llama_candidates, probe_gpus):
        try:
            fn()
        except Exception:  # noqa: BLE001
            pass


@_locked
def desktop_first_run():
    """桌面版第一次啟動：記憶體架構還沒確認過就直接套用偵測結果（之後在「這台的設定」照樣能改）。"""
    reg = registry()
    m = reg["machine"]
    if m.get("confirmed"):
        return
    try:
        sug, _ = suggest_memory_model()
    except Exception:  # noqa: BLE001  偵測失敗就照舊，網頁上會請人確認
        return
    if sug:
        m["memory_model"], m["confirmed"] = sug, True
        save_json(REGISTRY, reg)
        print(f"桌面版第一次啟動：記憶體架構自動套用偵測結果 {sug}", flush=True)


# ---------------------------------------------------------------- 主動連回主控台（工作站模式）
# 主控台連不進來的機器（防火牆擋連入、IP 會換）：這台用 HTTPS 長輪詢連回主控台拿指令。
# 加入時安裝腳本寫下 agent-link.json（主控台網址、節點編號）與 agent-link.pem（主控台憑證），有這兩個檔才會連。
# 每筆指令轉給本機自己這支代理（https://127.0.0.1:PORT），路由、權杖檢查、串流都跟主控台直接連進來一樣。
# 協定與主控台那一側見 console/agentlink.py。
# ---------------------------------------------------------------- 群組設定對齊（清單 #5）
# 主控台每分鐘送一次這台所屬群組的設定（POST /group/sync），附上主控台的時間。代理分兩段做：
#   準備（收到就做）：模型下載並核對 SHA-256、檢查只准用的模型、准入預檢。不碰正在跑的服務。
#   套用（到了 apply_at 才做）：換上模型與參數、生效鎖定。立即＝準備完就套用；下次開機＝代理下次啟動時；
#   指定時間＝以主控台的時鐘為準（用它算出跟本機時鐘的差，不信本機時鐘）。
# 每一步都記下來回報；失敗就停在那一步，正在跑的服務不動（換模型本來就會失敗還原）。
GROUP_FILE = os.path.join(STATE_DIR, "group.json")
GROUP_LOCK = threading.RLock()
GROUP_HF = {"token": ""}                   # 主控台設定的 Hugging Face 權杖：只放記憶體，不寫進 group.json
GROUP_WAKE = threading.Event()
GROUP_BOOT = secrets.token_hex(8)          # 這次代理啟動的編號：「下次開機」套用看它換了沒
GROUP_STEPS_MAX = 40
GROUP_LOCKED = {"error": "這台的這個項目被群組鎖定，請到主控台改群組設定", "group_locked": True}


def group_state():
    st = load_json(GROUP_FILE, None) or {}
    for k, v in (("group_id", ""), ("version", 0), ("prepared", 0), ("applied", 0), ("settings", None), ("active", None),
                 ("steps", []), ("phase", "idle"), ("error", None), ("offset", 0.0), ("prepared_boot", ""),
                 ("console_at", 0.0), ("mono_at", 0.0), ("mono_boot", "")):
        st.setdefault(k, v)
    return st


class GroupNoFit(RuntimeError):
    """准入預檢放不下：記下是哪一顆、哪一欄，主控台的群組總覽據此建議改用放得下的量化。"""

    def __init__(self, msg, spec, slot, suggest=None):
        super().__init__(msg)
        self.spec, self.slot, self.suggest = spec, slot, suggest


class GroupSuperseded(Exception):
    """做到一半主控台送來更新的版本（或換了群組）：這一輪不再寫、不再套用，下一輪做新的。"""


def _gwrite(st):
    st["steps"] = st["steps"][-GROUP_STEPS_MAX:]
    save_json(GROUP_FILE, st)


def _gsave(st):
    """對齊工作用的存檔：先確認磁碟上還是同一個群組、同一版，不然丟 GroupSuperseded，絕不蓋掉新版本。"""
    with GROUP_LOCK:
        cur = group_state()
        if (cur["group_id"], cur["version"]) != (st["group_id"], st["version"]):
            raise GroupSuperseded()
        _gwrite(st)


def _console_now(st):
    """主控台現在的時間：同一次代理執行中用單調時鐘往前推（本機時鐘被改也不受影響）；代理重啟過就退回用時鐘差。"""
    if st.get("mono_boot") == GROUP_BOOT and st.get("console_at"):
        return float(st["console_at"]) + time.monotonic() - float(st["mono_at"])
    return time.time() + float(st.get("offset") or 0)


def group_public(st=None):
    st = st or group_state()
    return {k: st.get(k) for k in ("group_id", "version", "prepared", "applied", "phase", "error", "steps", "nofit")} | {
        "locked": (st.get("active") or {}).get("locked") or [], "apply_at": (st.get("settings") or {}).get("apply_at"),
        "allowed_providers": (st.get("active") or {}).get("allowed_providers"),  # 外部API白名單由同一台的本機主控台強制
        "power": power_public()}


def _gstep(st, text, state="ok"):
    """記一步。同一步（文字相同）從進行中變成完成時，改原本那一筆，不重複加。"""
    if st["steps"] and st["steps"][-1]["step"] == text and st["steps"][-1]["state"] == "run":
        st["steps"][-1].update(state=state, at=int(time.time()))
    else:
        st["steps"].append({"step": text, "state": state, "at": int(time.time())})
    _gsave(st)


def group_sync(body):
    try:
        v = int(body.get("version"))
        now = float(body.get("now"))
    except (TypeError, ValueError):
        return 400, {"error": "要帶群組設定的版本號與主控台的時間"}
    gid = str(body.get("group_id") or "")[:40]
    s = body.get("settings")
    if v < 1 or not isinstance(s, dict) or not re.fullmatch(r"[0-9a-f]{8}", gid):
        return 400, {"error": "群組設定格式不對"}
    tok = body.get("hf_token")
    if isinstance(tok, str) and len(tok) < 400:
        GROUP_HF["token"] = tok
    mir = body.get("mirror") if isinstance(body.get("mirror"), dict) else {}
    urls = [u for u in mir.get("urls") or [] if isinstance(u, str) and u.startswith("https://") and len(u) < 300][:8]
    if urls != GROUP_MIRROR["urls"] or mir.get("cert") != GROUP_MIRROR["cert"]:
        GROUP_MIRROR.update(urls=urls, cert=str(mir.get("cert") or "")[:65536], base="", at=0.0)
    if isinstance(body.get("engine"), dict):
        GROUP_ENGINE.update(at=time.time(), plan=body["engine"])
    peers = body.get("peers")
    if isinstance(peers, dict) and len(peers) <= 32:
        GROUP_PEERS.update(at=time.time(), plans={str(k)[:200]: v for k, v in peers.items() if isinstance(v, dict)})
    with GROUP_LOCK:
        st = group_state()
        st["offset"] = now - time.time()     # 主控台時鐘減本機時鐘（代理重啟後的後備）
        st.update(console_at=now, mono_at=time.monotonic(), mono_boot=GROUP_BOOT)
        if gid != st["group_id"]:
            # 換到別的群組：舊群組的鎖定與限制立刻不算，新群組的等套用了才生效（版本號各群組各自算）
            st.update(group_id=gid, version=0, prepared=0, applied=0, active=None, steps=[], error=None)
        if v > st["version"]:
            st.update(version=v, settings=s, error=None, phase="queued")
            st["steps"] = [{"step": f"收到群組設定 v{v}", "state": "ok", "at": int(time.time())}]
        _gwrite(st)
    GROUP_WAKE.set()
    return 200, {**group_public(), "peer": peer_info(s), "engine": engine_info()}


def group_lock(item):
    """這個項目是不是被群組鎖住了（已套用的設定才算）。"""
    return item in ((group_state().get("active") or {}).get("locked") or [])     # 已套用的那一版才算，準備中的不算


def group_allowed(model_path):
    """只准用的模型：空的就是不限。比對的是存放區裡的檔案路徑（由群組的「作者/repo:量化」換算）。"""
    allowed = (group_state().get("active") or {}).get("allowed_models") or []
    if not allowed:
        return True
    _, models, _ = scan_gguf()
    m = next((x for x in models if os.path.abspath(x["path"]) == os.path.abspath(model_path or "")), None)
    return bool(m) and any(_group_match(spec, m) for spec in allowed)


def _group_spec(spec):
    """「作者/repo:量化」→（repo, 量化）。"""
    repo, _, quant = spec.partition(":")
    return repo, quant


def _group_match(spec, m):
    repo, quant = _group_spec(spec)
    if "/" not in repo:
        return False
    owner, name = repo.split("/", 1)
    folder = _slug(f"{owner}--{name.removesuffix('-GGUF').removesuffix('-gguf')}")
    try:
        rel = os.path.relpath(m["path"], gguf_root())
    except ValueError:
        return False
    return rel.split(os.sep)[0] == folder and (not quant or str(m.get("quant") or "").lower() == quant.lower())


def _group_find(spec):
    _, models, _ = scan_gguf()
    return next((m for m in models if _group_match(spec, m)), None)


def _group_fetch(st, spec):
    """存放區沒有就從 Hugging Face 下載（核對 SHA-256），一次一個。回模型，失敗丟例外。"""
    srcs = set((st.get("settings") or {}).get("sources") or ["huggingface"])
    m = _group_find(spec)
    if m:
        _gstep(st, f"{spec}：存放區已有")
        if "group" in srcs:
            _peer_verify_existing(st, spec, m)
        return m
    hold = laptop_hold("download")
    if hold:
        raise PeerWait(f"{spec}：{hold}")
    if "group" in srcs:
        if _peer_fetch(st, spec):
            m = _group_find(spec)
            if not m:
                raise RuntimeError(f"{spec}：互傳完了但存放區掃不到")
            return m
        if not srcs - {"group"}:
            raise RuntimeError(f"{spec}：群組只允許同群組互傳，但同群組裡沒有連得到、已經有這顆的機器")
    if "huggingface" not in srcs and not mirror_base():
        raise RuntimeError(f"{spec}：連不上主控台的內部鏡像，群組又不允許直接從 Hugging Face 下載")
    repo, quant = _group_spec(spec)
    code, info = hf_files(repo, GROUP_HF["token"])
    if code != 200:
        raise RuntimeError(f"{spec}：查不到 Hugging Face 上的檔案（{info.get('error')}）")
    pick = next((c for c in info["choices"] if not c["aux"] and (not quant or str(c.get("quant") or "").lower() == quant.lower())), None)
    if not pick:
        raise RuntimeError(f"{spec}：這個 repo 沒有這個量化")
    text = f"{spec}：下載並核對 SHA-256"
    _gstep(st, text, "run")
    while True:
        code, out = start_download(repo, pick["stem"], token=GROUP_HF["token"])
        if code != 409:
            break
        time.sleep(15)                        # 別的下載在跑：一次只下載一個，等它
    if code != 200:
        raise RuntimeError(f"{spec}：{out.get('error')}")
    last = -1
    while _DL[out["id"]]["state"] in ("queued", "running"):
        time.sleep(2)
        j = _DL[out["id"]]
        pct = int(100 * j["done"] / j["total"]) if j.get("total") else 0
        if pct != last and st["steps"] and st["steps"][-1]["step"] == text:
            st["steps"][-1]["pct"] = last = pct        # 群組總覽的「準備中（下載 x%）」
            _gsave(st)
    j = _DL[out["id"]]
    if j.get("pending"):
        raise PeerWait(f"{spec}：{j.get('error')}")
    if j["state"] != "done":
        raise RuntimeError(f"{spec}：下載沒完成（{j.get('error') or j['state']}）")
    _gstep(st, text)
    m = _group_find(spec)
    if not m:
        raise RuntimeError(f"{spec}：下載完了但存放區掃不到")
    return m


def _group_slots(reg):
    """可以放語言模型的欄位，依登錄檔順序：群組的第 1 顆放第 1 個欄位，依此類推。"""
    return [x for x in reg["slots"] if x.get("kind") in (None, *GEN_KINDS) and not (x.get("unit") and not x.get("kind"))]


def _slot_model_path(sl):
    if sl.get("kind") != "llama" or not sl.get("config"):
        return ""
    return os.path.abspath((load_json(sl["config"], {}) or {}).get("model") or "")


def _group_prepare(st, s):
    specs = [x for x in s.get("models") or [] if x != "auto"]
    if "auto" in (s.get("models") or []):
        _gstep(st, "收到 auto：主控台版本較舊、沒有先依機型挑好版本，請更新主控台；這次先略過", "skip")
    allowed = s.get("allowed_models") or []
    for spec in specs:
        # 主控台依機型挑了量化：只准用的清單寫「作者/模型」（不限量化）也算在內
        if allowed and spec not in allowed and _group_spec(spec)[0] not in allowed:
            raise RuntimeError(f"{spec} 不在「只准用的模型」清單裡")
    if s.get("storage_root"):
        group_storage(st, s["storage_root"])
    w = s.get("gpu_power_limit")
    if w is not None:
        mod, why = power_module()
        n, msg = mod.check(w) if mod else (0, why)
        _gstep(st, f"顯卡功耗上限 {w} 瓦：{msg}" + ("" if n else "，這台不會改"), "ok" if n else "skip")
    reg = registry()
    slots = _group_slots(reg)
    if len(specs) > len(slots):
        raise RuntimeError(f"群組要 {len(specs)} 顆模型，這台只有 {len(slots)} 個可放語言模型的欄位")
    for spec in specs:
        _group_fetch(st, spec)
    if specs:
        group_engine(st)
    p = s.get("profile") or {}
    for spec, sl in zip(specs, slots):
        ok, why = llama_precheck(sl["id"], _group_find(spec), p.get("ctx"), p.get("parallel"))
        if not ok:
            raise GroupNoFit(f"{sl['id']}：{spec} 放不下（{why}），請改小上下文或換小一點的量化", spec, sl["id"],
                             _group_suggest(spec, sl["id"], _group_find(spec), p))
    if specs:
        _gstep(st, "准入預檢通過（逐欄試算，實際換上時會再算一次）")
    _gstep(st, "準備完成")


def group_storage(st, root):
    """群組的「模型存放位置」（清單 #18）：還原卡的教室要指到不還原的磁碟。模型改放 <位置>/models，
    接回憑證另存一份到 <位置>/.xconsole/rejoin.key：系統碟被還原、身分沒了之後，重跑安裝就拿它接回原來那一格。"""
    models = os.path.join(root, "models")
    try:
        os.makedirs(models, exist_ok=True)
        probe = os.path.join(models, ".xconsole-write-test")
        with open(probe, "w", encoding="utf-8") as fh:
            fh.write("ok")
        os.remove(probe)
    except OSError as exc:
        raise RuntimeError(f"模型存放位置 {root} 寫不進去：{exc}") from exc
    with REG_LOCK:
        reg = registry()
        if os.path.abspath(expand(reg["machine"].get("gguf_root") or GGUF_ROOT_DEFAULT)) != os.path.abspath(models):
            reg["machine"]["gguf_root"] = models
            save_json(REGISTRY, reg)
            _gstep(st, f"模型改放 {models}（群組設定的存放位置）")
    key = os.path.join(STATE_DIR, "rejoin.key")
    dest = os.path.join(root, ".xconsole", "rejoin.key")
    if os.path.exists(key):
        os.makedirs(os.path.dirname(dest), mode=0o700, exist_ok=True)
        with open(key, "rb") as src:
            data = src.read()
        fd = os.open(dest + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.replace(dest + ".tmp", dest)


def _group_suggest(spec, slot_id, m, p):
    """放不下時，找同一個 repo 更小、用同一組上下文與並行數、同一個欄位（同樣的綁卡）試算放得下的量化。
    只換權重大小（同一顆模型不同量化，層數與 KV 都一樣）；找不到回 None。"""
    try:
        repo, _ = _group_spec(spec)
        code, info = hf_files(repo, GROUP_HF["token"])
        if code != 200 or not m or not m.get("size_gib"):
            return None
        smaller = sorted((c for c in info.get("choices") or [] if not c["aux"] and c.get("quant") and c["size_gib"] < m["size_gib"]),
                         key=lambda c: -c["size_gib"])
        for c in smaller[:8]:
            ok, _ = llama_precheck(slot_id, dict(m, size_gib=c["size_gib"]), p.get("ctx"), p.get("parallel"))
            if ok:
                return f"{repo}:{c['quant']}"
    except Exception:  # noqa: BLE001  ponytail: 建議只是加分，查不到就不給，不能讓原本的錯誤訊息被蓋掉
        return None
    return None


def llama_precheck(slot_id, m, ctx=None, parallel=None):
    """不動任何東西，試算這顆換進這個欄位放不放得下（同 set_llama_model 的准入，含沒指定上下文時自動縮短）。
    ponytail: 逐欄獨立試算，沒把同一批其他欄位的新模型算進去；多欄合計以實際套用時的准入為準。"""
    reg = registry()
    slot = next((x for x in reg["slots"] if x["id"] == slot_id), None)
    if not slot or not m:
        return False, "找不到欄位或模型"
    old_engine = engine_too_old(llama_server_exe(reg), m.get("arch"))
    if old_engine:
        return False, old_engine
    hw = hardware()
    cards = pools(reg, hw)["gpus"]
    gpu_ids, err = pick_gpus(slot.get("gpu_ids"), cards)
    if err:
        return False, err
    alive = _alive(slot)
    old_v, old_r = _usage_reclaim(slot) if alive else (0.0, 0.0)
    old_cfg = slot_config(slot) or {}
    par = int(parallel or old_cfg.get("parallel") or 1)
    want = max(2048, min(int(ctx or old_cfg.get("max_context") or 32768), int(m.get("ctx_train") or 10 ** 9)))
    for c in [want] + ([] if ctx else [x for x in (16384, 8192) if x < want]):
        lay = llama_layout(m, reg["machine"], cards, gpu_ids, c, par, old_v if alive else 0.0)
        r2 = json.loads(json.dumps(reg))
        for x in r2["slots"]:
            if x["id"] == slot_id:
                x.update(est_vram_gib=lay["est_vram"], est_ram_gib=lay["est_ram"])
        same = slot.get("kind") == "llama"      # 同一個服務：admit 自己會把它占的量算回
        v = admit(slot_id, reg=r2, hw=hw, extra_free=None if same else (old_v, old_r))
        if v["allow"]:
            return True, ""
    return False, "；".join(v.get("reasons") or [])[:200] or "記憶體不夠"


def _slot_snapshot(sl):
    snap = {"slot": json.loads(json.dumps(sl)), "llama": None, "strata": None, "basalt": None, "gate": None}
    if sl.get("kind") == "llama" and sl.get("config"):
        raw = load_json(sl["config"], {}) or {}
        snap["llama"] = {"path": os.path.abspath(raw.get("model") or ""), "ctx": raw.get("ctx"), "parallel": raw.get("parallel"),
                         "thinking": raw.get("reasoning")}
    elif sl.get("kind") == "strata":
        c = slot_config(sl) or {}
        snap["strata"] = {"pack": c.get("_pack") or "", "native": c.get("_native") or ""}
    elif sl.get("kind") == "basalt" and sl.get("config"):
        raw = load_json(sl["config"], {}) or {}
        snap["basalt"] = {"name": os.path.basename(raw.get("model") or ""), "ctx": raw.get("ctx"), "kv": raw.get("kv"), "vision": bool(raw.get("vision")),
                          "thinking": raw.get("reasoning"), "parallel": raw.get("parallel")}
    elif sl.get("kind") in GATE_KINDS and sl.get("config"):
        snap["gate"] = load_json(sl["config"], {}) or {}
    return snap


def _slot_restore(sid, snap):
    """把一個欄位換回套用前的樣子（多欄套用中途失敗時用）。回 True 表示換回去了。"""
    if snap["llama"]:
        m = next((x for x in scan_gguf()[1] if os.path.abspath(x["path"]) == snap["llama"]["path"]), None)
        if m:
            code, _ = set_llama_model(sid, m["id"], snap["llama"]["ctx"], thinking=snap["llama"]["thinking"],
                                      parallel=snap["llama"]["parallel"])
            return code == 200
        return False
    if snap["basalt"]:
        b = snap["basalt"]
        code, _ = set_basalt_model(sid, b["name"], b["ctx"], kv=b["kv"], vision=b["vision"], thinking=b["thinking"], parallel=b["parallel"])
        return code == 200
    if snap["gate"]:
        return set_side_model({"id": sid, "kind": snap["slot"]["kind"]}, snap["gate"], snap["gate"].get("ctx"))[0] == 200
    if snap["strata"] and (_slot(sid) or {}).get("kind") in FILE_KINDS:
        code, _ = back_to_strata(sid, snap["strata"]["pack"], snap["strata"]["native"])
        return code == 200
    do_control(sid, "stop")                   # 原本是空的欄位：停掉新起的服務，登錄檔換回原樣
    with REG_LOCK:
        r = registry()
        r["slots"] = [snap["slot"] if x["id"] == sid else x for x in r["slots"]]
        save_json(REGISTRY, r)
    return True


def _group_apply(st, s, only_missing=False):
    """把模型與參數換上。多個欄位一組：中途有一個換不上，前面換好的全部換回去，不留半套。
    only_missing：已套用後的檢查，只把被改掉的欄位拉回來。"""
    specs = [x for x in s.get("models") or [] if x != "auto"]
    p = s.get("profile") or {}
    reg = registry()
    slots = _group_slots(reg)
    done = []                                  # (欄位, 套用前的樣子)
    try:
        for spec, sl in zip(specs, slots):
            m = _group_find(spec)
            if not m:
                raise RuntimeError(f"{spec}：存放區找不到（可能被刪了），下次對齊會重新準備")
            same = _slot_model_path(sl) == os.path.abspath(m["path"])
            if only_missing and same:
                continue
            hold = laptop_hold("load", float(m.get("size_gib") or 0))
            if hold:
                raise PeerWait(f"{sl['id']}：{hold}")
            _gsave(st)                         # 換之前確認沒有更新的版本進來
            text = f"{sl['id']}：{'拉回群組設定的模型 ' if only_missing else '換上 '}{spec}"
            _gstep(st, text, "run")
            snap = _slot_snapshot(sl)
            toks = [t for t in llama_custom_args({"model": m["path"]}, registry())]
            keep, i = [], 0
            while i < len(toks):              # 換掉舊的 --temp／--top-p，其他自訂引數不動
                if toks[i] in ("--temp", "--top-p"):
                    i += 2
                    continue
                keep.append(toks[i])
                i += 1
            for flag, key in (("--temp", "temperature"), ("--top-p", "top_p")):
                if p.get(key) is not None:
                    keep += [flag, str(p[key])]
            set_custom_args(m["path"], keep)
            thinking = None if p.get("thinking") is None else ("on" if p["thinking"] else "off")
            code, out = set_llama_model(sl["id"], m["id"], p.get("ctx"), thinking=thinking, parallel=p.get("parallel"))
            if code == 409 and out.get("admit"):
                # 套用時才放不下（幾顆加起來超過、或準備之後記憶體被別的吃掉）：跟預檢一樣記下是哪一顆、建議改用什麼
                raise GroupNoFit(f"{sl['id']}：換不上 {spec}（{out.get('error')}），這個欄位原本的服務沒動", spec, sl["id"],
                                 _group_suggest(spec, sl["id"], m, p))
            if code != 200:
                raise RuntimeError(f"{sl['id']}：換不上 {spec}（{out.get('error')}），這個欄位原本的服務沒動")
            done.append((sl["id"], snap))
            _gstep(st, text)
        _group_enforce_allowlist(st, s, {sl["id"] for _, sl in zip(specs, slots)})
    except Exception:
        for sid, snap in reversed(done):
            ok = _slot_restore(sid, snap)
            st["steps"].append({"step": f"{sid}：{'已換回套用前的模型' if ok else '換回套用前的模型失敗，請到機器頁查看'}",
                                "state": "ok" if ok else "fail", "at": int(time.time())})
        raise


def _group_enforce_allowlist(st, s, mine):
    """群組限定了只准用的模型：其他欄位在跑的不在清單裡，就停掉（不是群組指定的欄位也一樣）。"""
    allowed = s.get("allowed_models") or []
    if not allowed:
        return
    _, models, _ = scan_gguf()
    for sl in _group_slots(registry()):
        if sl["id"] in mine or not (_alive(sl) or (watchdog_notes().get(sl["id"]) or {}).get("resume")):
            continue
        path = _slot_model_path(sl)
        m = next((x for x in models if os.path.abspath(x["path"]) == path), None) if path else None
        if m and any(_group_match(spec, m) for spec in allowed):
            continue
        do_control(sl["id"], "stop")
        _gstep(st, f"{sl['id']}：在跑的模型不在只准用的清單裡，已停掉")


def _group_due(st, s):
    a = s.get("apply_at") or {"mode": "now"}
    if a.get("mode") == "boot":
        return st.get("prepared_boot") and st["prepared_boot"] != GROUP_BOOT
    if a.get("mode") == "at":
        return _console_now(st) >= float(a.get("at") or 0)
    return True


def group_tick():
    with GROUP_LOCK:
        st = group_state()
    s, v = st.get("settings"), st.get("version")
    peer_serve(bool(s) and "group" in (s.get("sources") or []) and not safety_disabled())
    if not s or not v or safety_disabled():         # 停用中：設定先收著，恢復時再準備與套用
        return
    try:
        if st["prepared"] < v:
            st.update(phase="preparing", error=None, nofit=None)
            _gsave(st)
            _group_prepare(st, s)
            st.update(prepared=v, prepared_boot=GROUP_BOOT)
            _gsave(st)
        if st["applied"] < v:
            if not _group_due(st, s):
                mode = (s.get("apply_at") or {}).get("mode")
                st["phase"] = "waiting_boot" if mode == "boot" else "waiting_time"
                _gsave(st)
                return
            st["phase"] = "applying"
            _gsave(st)
            _group_apply(st, s)
            st.update(applied=v, active=s, phase="done")     # 鎖定與只准用的清單從這一刻起才算
            _gstep(st, f"已套用 v{v}")
        elif "models" in (s.get("locked") or []):
            _group_apply(st, s, only_missing=True)    # 鎖定的模型被改掉了：拉回群組設定的值
            st["phase"] = "done"
            _gsave(st)
    except GroupSuperseded:
        GROUP_WAKE.set()                              # 有更新的版本：馬上做新的
    except PeerWait as exc:
        if st["steps"] and st["steps"][-1]["state"] == "run":
            st["steps"].pop()
        if not st["steps"] or st["steps"][-1]["step"] != str(exc):
            _gstep(st, str(exc), "wait")             # 還在準備中：主控台下一輪送來新的安排就接著做
    except Exception as exc:  # noqa: BLE001
        st.update(phase="failed", error=str(exc)[:300],
                  nofit={"spec": exc.spec, "slot": exc.slot, "suggest": exc.suggest} if isinstance(exc, GroupNoFit) else None)
        if st["steps"] and st["steps"][-1]["state"] == "run":
            st["steps"][-1]["state"] = "fail"
        try:
            _gstep(st, str(exc)[:300], "fail")
        except GroupSuperseded:
            GROUP_WAKE.set()


def group_worker():
    while True:
        GROUP_WAKE.wait(60)
        GROUP_WAKE.clear()
        try:
            group_tick()
        except Exception as exc:  # noqa: BLE001
            print(f"群組對齊出錯：{exc}", flush=True)
        try:
            power_sync()
        except Exception as exc:  # noqa: BLE001
            print(f"顯卡功耗上限對齊出錯：{exc}", flush=True)


LINK_FILE = os.path.join(STATE_DIR, "agent-link.json")
LINK_CERT = os.path.join(STATE_DIR, "agent-link.pem")
LINK_FRAME = 4 * 1024 * 1024        # 結果超過這麼大就分片送
LINK_REPLY_MAX = 32 * 1024 * 1024   # 跟主控台收代理回應的上限一樣
LINK_KEEP = 1024 * 1024             # 做完的結果小於這個才留著，同一筆指令再送來時直接重送結果
LINK_RECENT_TTL, LINK_RECENT_MAX = 3600, 256
LINK_SNI = ".link.xconsole"         # 握手時用 SNI 說認的是哪一張通道憑證（主控台 console/linkcert.py 的 tag()）
LINK_DIAL = 10                      # 建立連線（含經代理伺服器）最多等這麼久；連上之後每個請求另外算


class _LinkConn(http.client.HTTPSConnection):
    """連主控台通道：可經 HTTP 代理伺服器（CONNECT），TLS 一路到主控台；SNI 放要認的那張通道憑證。"""

    def __init__(self, host, port, proxy, ctx, timeout, sni):
        if proxy:
            u = urllib.parse.urlsplit(proxy)
            super().__init__(u.hostname, u.port or 8080, context=ctx, timeout=timeout)
            hdr = {}
            if u.username:               # 系統設定帶帳密的代理伺服器（環境變數）：只在記憶體裡用，不寫檔
                cred = f"{urllib.parse.unquote(u.username)}:{urllib.parse.unquote(u.password or '')}"
                hdr["Proxy-Authorization"] = "Basic " + base64.b64encode(cred.encode()).decode()
            self.set_tunnel(host, port, hdr)
        else:
            super().__init__(host, port, context=ctx, timeout=timeout)
        self.sni = sni

    def connect(self):
        http.client.HTTPConnection.connect(self)          # TCP，有代理伺服器就先 CONNECT
        self.sock = self._context.wrap_socket(self.sock, server_hostname=self.sni)


class AgentLink:
    def __init__(self):
        self.recent = {}                 # 指令編號 → {"ts", "frames"}；frames 做完才有
        self.inflight = {}               # 指令編號 → 本機連線的 socket（收到取消就關掉）
        self.lock = threading.Lock()
        self.res = None                  # 送結果用的連線（keep-alive，送一片鎖一次）
        self.res_lock = threading.Lock()
        self.last_err = None
        self.route = 0                   # 上次連得上的那條路（位址 × 代理伺服器），下次先試它

    @staticmethod
    def _addr(u):
        u = str(u or "")
        x = urllib.parse.urlsplit(u if "://" in u else "https://" + u)
        try:
            port = x.port or 443
        except ValueError:
            return None
        if x.scheme != "https" or not re.fullmatch(r"[A-Za-z0-9._:-]{1,253}", x.hostname or "") or x.path not in ("", "/"):
            return None
        return x.hostname, port

    @staticmethod
    def _fps(pem):
        return [hashlib.sha256(ssl.PEM_cert_to_DER_cert(b.strip() + "\n-----END CERTIFICATE-----\n")).hexdigest()
                for b in pem.split("-----END CERTIFICATE-----") if "BEGIN CERTIFICATE" in b]

    @staticmethod
    def config():
        try:
            with open(LINK_FILE, encoding="utf-8") as fh:
                c = json.load(fh)
            with open(LINK_CERT, encoding="utf-8") as fh:
                fps = AgentLink._fps(fh.read())
            addrs = [a for a in (AgentLink._addr(u) for u in [c.get("url")] + list(c.get("public") or [])[:8]) if a]
        except (OSError, ValueError, AttributeError, TypeError):
            return None
        if not fps or not addrs or not re.fullmatch(r"[A-Za-z0-9][\w.-]{0,39}", str(c.get("node") or "")):
            return None
        cur = str(c.get("current") or "")
        return {"addrs": list(dict.fromkeys(addrs)), "node": c["node"], "fps": fps,
                "current": cur if cur in fps else fps[0], "proxy": str(c.get("proxy") or ""), "v": str(c.get("v") or "")}

    @staticmethod
    def proxies(conf, host):
        """要試的代理伺服器：主控台指定的、這台系統設定的，最後直連。每一條都不通才算連不上。"""
        out = [conf] if conf else []
        try:
            sysp = urllib.request.getproxies().get("https") or ""
            if sysp and not urllib.request.proxy_bypass(host):
                out.append(sysp if "://" in sysp else "http://" + sysp)
        except Exception:  # noqa: BLE001
            pass
        return list(dict.fromkeys(out + [""]))

    @staticmethod
    def routes(cfg):
        return [(h, p, px) for h, p in cfg["addrs"] for px in AgentLink.proxies(cfg["proxy"], h)]

    def connect(self, cfg, timeout=None):
        """從上次連得上的那條路開始試。辦公室裡走內部位址，帶回家的筆電走對外網址；企業網路走代理伺服器。"""
        rs, err = self.routes(cfg), None
        for i in range(len(rs)):
            k = (self.route + i) % len(rs)
            try:
                conn = self._connect(cfg, *rs[k])
            except OSError as exc:       # 含 ssl.SSLError、逾時、代理伺服器拒絕
                if not isinstance(err, ssl.SSLError):
                    err = exc                # 憑證不對比「連不到」重要：記錄裡留憑證那一筆
                continue
            if k != self.route or self.last_err:
                h, p, px = rs[k]
                print(f"連回主控台走 {h}:{p}" + (f"，經代理伺服器 {urllib.parse.urlsplit(px).netloc.split('@')[-1]}" if px else ""),
                      flush=True)
            self.route = k
            return conn
        raise err or OSError("沒有可以試的位址")

    @staticmethod
    def _connect(cfg, host, port, proxy):
        """只信主控台發的通道憑證：那幾張本身就是信任錨（自簽），再比對整張憑證的 SHA-256。"""
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.check_hostname = False       # 通道憑證不帶網址：主控台網址常是 IP、還可能有對外網址，改由釘住整張憑證確認是它
        ctx.load_verify_locations(LINK_CERT)
        conn = _LinkConn(host, port, proxy, ctx, LINK_DIAL, "k-" + cfg["current"][:32] + LINK_SNI)
        try:
            conn.connect()
            got = hashlib.sha256(conn.sock.getpeercert(binary_form=True) or b"").hexdigest()
        except BaseException:
            conn.close()
            raise
        if not any(secrets.compare_digest(got, f) for f in cfg["fps"]):
            conn.close()
            raise ssl.SSLError("主控台送出的憑證不是發給這台的通道憑證，拒絕連線")
        return conn

    @staticmethod
    def save_link(cfg, lk):
        """主控台經已驗證的通道送來新的通道憑證、對外網址或代理伺服器。存好以後下一輪輪詢回報新版本。
        回 True 表示認的那張換了（要重連，好讓 SNI 換成新的）。"""
        pem = str(lk.get("cert") or "")
        try:
            fps = AgentLink._fps(pem)
        except ValueError:
            return False
        cur = str(lk.get("current") or "")
        pub = [str(a) for a in lk.get("public") or [] if AgentLink._addr(a)][:8] if isinstance(lk.get("public"), list) else []
        proxy = str(lk.get("proxy") or "")
        if not fps or cur not in fps or (proxy and not proxy.startswith("http://")):
            return False
        with open(LINK_FILE, encoding="utf-8") as fh:
            c = json.load(fh)
        c.update(current=cur, public=pub, proxy=proxy, v=str(lk.get("v") or "")[:40])
        for path, data in ((LINK_CERT, pem), (LINK_FILE, json.dumps(c))):
            tmp = path + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(data)
            os.replace(tmp, path)
        if set(fps) != set(cfg["fps"]):
            print(f"收到主控台的通道憑證（{len(fps)} 張，目前用 {cur[:16]}…）", flush=True)
        return cur != cfg["current"]

    @staticmethod
    def post(conn, cfg, path, obj, timeout):
        if conn.sock is not None:
            conn.sock.settimeout(timeout)
        conn.request("POST", path, body=json.dumps(obj).encode(), headers={
            "Authorization": f"Bearer {TOKEN}", "X-XConsole-Node": cfg["node"], "Content-Type": "application/json"})
        r = conn.getresponse()
        data = r.read(LINK_REPLY_MAX * 2)
        try:
            return r.status, json.loads(data or b"{}")
        except ValueError:
            return r.status, {}

    def _log(self, msg):
        if msg != self.last_err:         # 一直連不上時同一句只印一次
            self.last_err = msg
            print(msg, flush=True)

    def seen(self):
        with self.lock:
            now = time.time()
            for k in [k for k, v in self.recent.items() if now - v["ts"] > LINK_RECENT_TTL]:
                self.recent.pop(k)
            while len(self.recent) > LINK_RECENT_MAX:
                self.recent.pop(next(iter(self.recent)))
            return list(self.recent)

    def run(self):
        conn, back = None, 2
        while True:
            cfg = self.config()
            if not cfg:
                time.sleep(5)
                continue
            try:
                if conn is None:
                    conn = self.connect(cfg)
                idp = identity_public()
                # boot：這次啟動的編號。主控台看到同一個身分有兩個 boot 同時在連回，就把這台標成疑似複製
                st, out = self.post(conn, cfg, "/api/agent/poll", {"seen": self.seen(), "link": cfg["v"], "boot": GROUP_BOOT,
                                                                   "hw": {k: idp[k] for k in ("fp", "basis", "smbios", "macs")}}, 40)
                if st == 200:
                    identity_rejoined()
                    if self.last_err:
                        self._log(None)
                        print("已連回主控台", flush=True)
                    back = 2
                    if isinstance(out.get("link"), dict):
                        try:
                            if self.save_link(cfg, out["link"]):
                                conn.close()     # 主控台換上新的通道憑證了：下一輪用新的 SNI 重連
                                conn = None
                            elif self.config()["v"] != str(out["link"].get("v") or ""):
                                raise ValueError("內容不合法")
                        except (OSError, ValueError, TypeError) as exc:
                            # 存不下來的話版本不會變，主控台每輪都會馬上再送：等一下再輪詢，不要空轉
                            self._log(f"主控台送來的通道設定存不下來：{exc}")
                            time.sleep(30)
                    for c in out.get("cmds") or []:
                        if isinstance(c, dict):
                            self.dispatch(cfg, c)
                    continue
                self._log(f"主控台拒絕連回（{st}）：{out.get('error') or ''}")
                conn.close()
                conn = None
                time.sleep(60 if st in (401, 403, 429) else back)
            except Exception as exc:  # noqa: BLE001
                where = "、".join(f"{h}:{p}" for h, p in cfg["addrs"])
                self._log(f"連不回主控台 {where}（試過所有位址與代理伺服器）：{str(exc)[:160]}")
                if conn is not None:
                    conn.close()
                    conn = None
                time.sleep(back + secrets.randbelow(1000) / 1000)
                back = min(back * 2, 60)

    def dispatch(self, cfg, c):
        cid = str(c.get("id") or "")
        if not re.fullmatch(r"[0-9a-f]{24}", cid):
            return
        if c.get("cancel"):
            with self.lock:
                self.recent.setdefault(cid, {"ts": time.time(), "frames": []})
                sk = self.inflight.get(str(c["cancel"]))
            if sk is not None:
                try:
                    sk.shutdown(socket.SHUT_RDWR)   # 本機那條連線一斷，模型服務那邊也跟著停（對話按停止）
                except OSError:
                    pass
            return
        with self.lock:
            r = self.recent.get(cid)
            if r is None:
                self.recent[cid] = {"ts": time.time(), "frames": None}
        if r is not None:
            # 網路重送的同一筆：做完了就重送上次的結果，還在做就不理它，絕不重做一次
            if r["frames"]:
                threading.Thread(target=self._resend, args=(cfg, r["frames"]), daemon=True).start()
            return
        threading.Thread(target=self.execute, args=(cfg, c), daemon=True).start()

    def _resend(self, cfg, frames):
        for fr in frames:
            if not self.send(cfg, fr):
                return

    def send(self, cfg, fr):
        """送一片結果，失敗重連再試，共三次。"""
        for i in range(3):
            with self.res_lock:
                try:
                    if self.res is None:
                        self.res = self.connect(cfg)
                    st, _ = self.post(self.res, cfg, "/api/agent/result", fr, 60)
                    if st == 200:
                        return True
                    if st in (401, 403, 413):
                        return False
                except Exception:  # noqa: BLE001
                    pass
                if self.res is not None:
                    self.res.close()
                    self.res = None
            time.sleep(1 + i)
        return False

    def execute(self, cfg, c):
        cid, seq, keep = c["id"], 0, []

        def frame(status=None, ctype=None, data=b"", more=True):
            nonlocal seq
            fr = {"id": cid, "seq": seq, "data": base64.b64encode(data).decode(), "more": more}
            if seq == 0:
                fr.update(status=status, ctype=ctype)
            seq += 1
            if keep is not None:
                keep.append(fr)
            ok = self.send(cfg, fr)
            if not ok:
                raise ConnectionError("結果送不回主控台")

        lc = None
        try:
            path = str(c.get("path") or "")
            if not path.startswith("/") or any(ch in path for ch in "\r\n "):
                return frame(400, "application/json", json.dumps({"error": "指令的路徑不對"}).encode(), False)
            method = "POST" if c.get("method") == "POST" else "GET"
            body = base64.b64decode(c.get("body") or "")
            to = max(5, min(int(c.get("timeout") or 40), 3600))
            lc = http.client.HTTPSConnection("127.0.0.1", PORT, timeout=to,
                                             context=ssl.create_default_context(cafile=CERT_FILE))
            lc.connect()
            with self.lock:
                self.inflight[cid] = lc.sock     # 存 socket 本身：回應是 Connection: close 時 http.client 會把 lc.sock 清成 None
            lc.request(method, path, body=body if method == "POST" else None, headers={
                "Authorization": f"Bearer {TOKEN}", "Content-Type": str(c.get("ctype") or "application/json")[:120],
                "Connection": "close"})          # 一筆一條：不留 keep-alive，代理那端不會等下一個請求等到被重置
            r = lc.getresponse()
            ctype = r.getheader("Content-Type") or "application/json"
            if "event-stream" in ctype:
                keep = None                      # 串流不留著重送
                frame(r.status, ctype)
                buf, last = b"", time.time()
                for line in r:                   # 對話一行一行來：累積一小段再送，免得每個字一個請求
                    buf += line
                    if len(buf) >= 65536 or time.time() - last >= 0.05:
                        frame(data=buf)
                        buf, last = b"", time.time()
                return frame(data=buf, more=False)
            data = r.read(LINK_REPLY_MAX + 1)
            if len(data) > LINK_REPLY_MAX:
                return frame(502, "application/json", json.dumps({"error": "代理回應太大"}).encode(), False)
            if len(data) > LINK_KEEP:
                keep = None
            parts = [data[i:i + LINK_FRAME] for i in range(0, len(data), LINK_FRAME)] or [b""]
            frame(r.status, ctype, parts[0], len(parts) > 1)
            for i, part in enumerate(parts[1:], 2):
                frame(data=part, more=i < len(parts))
        except Exception as exc:  # noqa: BLE001
            try:
                if seq == 0:
                    frame(502, "application/json", json.dumps({"error": f"這台執行指令失敗：{str(exc)[:160]}"}).encode(), False)
                else:
                    frame(more=False)
            except Exception:  # noqa: BLE001
                pass
        finally:
            with self.lock:
                self.inflight.pop(cid, None)
                if cid in self.recent and keep:
                    self.recent[cid]["frames"] = keep
            if lc is not None:
                lc.close()


def _watch_parent(pid):
    """父行程（xConsole 應用程式）不在了就停掉自己帶起來的模型服務並結束。"""
    while True:
        time.sleep(3)
        if not pid_alive(pid):
            try:
                if not SYSTEMD:
                    SUP.stop_all()
            finally:
                os._exit(0)



# ---------------------------------------------------------------- 安全指令（清單 #25）
# 停用、恢復、清除、撤銷身分。主控台把指令存在資料庫裡，這台下次連上時在群組對齊之前先送來；
# 同一個編號再送來（網路重送、主控台沒收到結果）直接回上次的結果，不重做一次。停用的狀態寫檔，重開機照樣停用。
# 關機（下課）也走這個入口，但主控台只在當下送給在線的機器，不排隊。
SAFETY_FILE = os.path.join(STATE_DIR, "safety.json")
SAFETY_KINDS = ("disable", "enable", "wipe", "revoke", "chats", "poweroff")
SAFETY_KEEP = 256
SAFETY_LOCK = threading.Lock()
SAFETY_ID_RX = re.compile(r"[0-9a-f]{24}")
DISABLED = {"error": "這台已被管理者停用，請洽IT", "disabled_by_admin": True}
# 停用中仍然可以做的：停止、看狀態類的檢查、接收群組設定（存起來，恢復後才套用）、更新代理、改這台的設定
DISABLED_OK = re.compile(r"/safety|/chats/clear/[0-9a-f]{24}|/group/sync|/slot/[\w.-]+/stop|/all/stop|/admit/[\w.-]+|/self/(update|rollback|app)|/machine"
                         r"|/library/(hf|hf/profile|hf/search|hf/tree|upload/status|upload/cancel|delete|dirs)|/comfy/scan"
                         r"|/library/download/[0-9a-f]{8}/(cancel|remove)|/(llama|sd)/(build|import)/(cancel|status)|/sd/delete"
                         r"|/sd/jobs/[0-9a-f]{8}/(cancel|delete)|/sd/lora/delete|/lipsync/(setup/cancel|delete)|/voice/(setup/cancel|delete|cancel|remove|ref/delete)|/sd/upload/(status|cancel)|/agent/(exec/cancel|folders/unlink)|/profiles/[a-z][a-z0-9_-]{0,31}/delete")


def safety_state():
    return load_json(SAFETY_FILE, None) or {"disabled": None, "done": {}}


def safety_disabled():
    return safety_state().get("disabled")


def safety_public():
    d = safety_disabled()
    return {"at": d["at"], "by": d.get("by") or ""} if d else None


def _stop_everything():
    """停掉每個欄位並取消開機自啟。回原本開機自啟的那幾個（恢復時照原樣開回來）。"""
    was = []
    resume_cancel()
    for slot in registry()["slots"]:
        if not slot.get("unit"):
            continue
        if unit_enabled(slot["unit"]):
            was.append(slot["id"])
        sysctl(slot["unit"], "stop", timeout=60)
        sysctl(slot["unit"], "disable", timeout=30)
    return was


def _empty(root, keep_links=True):
    """刪掉 root 底下的每一樣東西（root 本身留著）。符號連結只刪連結，不跟進去刪別人的檔。回刪了幾項。"""
    n = 0
    try:
        names = os.listdir(root)
    except OSError:
        return 0
    for f in names:
        p = os.path.join(root, f)
        try:
            if os.path.islink(p) or not os.path.isdir(p):
                os.remove(p)
            else:
                shutil.rmtree(p)
            n += 1
        except OSError:
            pass
    return n


def _wipe(opts):
    """清除這台上使用者留下的東西：Agent 工作資料夾、畫圖與影片的產出、模型服務的記錄檔；勾了才連模型一起刪。
    連結進來給 Agent 用的外部資料夾只取消連結，不刪裡面的檔。求助紀錄一起清。主控台的對話不在代理這裡（清單 #22）。"""
    _stop_everything()
    reg = registry()
    out = {"agent_files": _empty(AGENT_ROOT), "generated": _empty(GEN_DIR)}
    save_json(SD_JOBS_FILE, [])
    with SIGNAL_LOCK:
        st = _signals()
        out["signals"] = len(st["items"])
        save_json(SIGNAL_FILE, {"seq": st["seq"], "items": []})     # 編號接著用，主控台不會把新的當成舊的
    with REG_LOCK:
        reg = registry()
        out["agent_links"] = len(reg["machine"].get("agent_links") or {})
        reg["machine"]["agent_links"] = {}
        save_json(REGISTRY, reg)
    logs = 0
    for slot in reg["slots"]:
        paths = [slot.get("log")] + ([SUP.log_path(unit_name(slot["unit"]))] if slot.get("unit") and not SYSTEMD else [])
        for lp in paths:
            if lp and os.path.isfile(lp):
                try:
                    open(lp, "w").close()        # 清空不刪：服務的設定還指著這個檔
                    logs += 1
                except OSError:
                    pass
    out["logs"] = logs
    if opts.get("models"):
        out["models"] = _empty(gguf_root(reg)) + _empty(sd_root(reg))     # 只刪 xConsole 自己的存放區，其他程式的模型資料夾不動
    return out


def _chats_queue(st, cid, by):
    """排「清除對話」：對話存在每位使用者自己的桌面App資料夾，代理碰不到；記下這一筆，
    各使用者的App經本機通道看到就清掉自己的並回報則數。新的一筆取代舊的，回報從頭記。"""
    st["chats"] = {"id": cid, "at": int(time.time()), "by": str(by or "")[:64], "users": {}}


def chats_clear_view(who=None):
    """主控台看到全部使用者的回報；本機通道只回這位使用者自己做過沒有。"""
    c = safety_state().get("chats")
    if not c:
        return {"id": None}
    if who is None:
        return c
    mine = c["users"].get(who)
    return {"id": c["id"], "at": c["at"], "done": bool(mine)}


def chats_clear_report(who, cid, body):
    """本機的App清完回報：只收目前這一筆的編號，則數要是合理的非負整數。重送以最後一次為準。"""
    nums = {}
    for k in ("chats", "tasks"):
        v = body.get(k)
        if not isinstance(v, int) or isinstance(v, bool) or not 0 <= v <= 10_000_000:
            return 400, {"error": "回報的則數不對"}
        nums[k] = v
    with SAFETY_LOCK:
        st = safety_state()
        c = st.get("chats")
        if not c or c["id"] != cid:
            return 409, {"error": "這不是目前要清除的那一筆（可能已被新的清除指令取代）"}
        if len(c["users"]) >= 1000 and who not in c["users"]:
            return 429, {"error": "回報的使用者太多"}
        c["users"][who] = {"at": int(time.time()), **nums}
        save_json(SAFETY_FILE, st)
    print(f"{who}的桌面App清除了對話：{nums['chats']}則、Agent任務{nums['tasks']}件", flush=True)
    return 200, {"ok": True}



# ---- 使用者請求協助（清單 #23）
# 坐在受管機器前的人經本機通道送出「需要協助」，代理排著；學校或公司的主控台來收，再把處理進度寫回，App看得到。
SIGNAL_FILE = os.path.join(STATE_DIR, "signals.json")
SIGNAL_KEEP = 200            # 只留最近這麼多筆，主控台收走後舊的自然被擠掉
SIGNAL_TEXT_MAX = 200
SIGNAL_GAP = 60              # 同一位使用者兩次送出至少隔這麼多秒
SIGNAL_PER_HOUR = 10
SIGNAL_STATES = ("sent", "seen", "done")
SIGNAL_LOCK = threading.Lock()


def _signals():
    return load_json(SIGNAL_FILE, None) or {"seq": 0, "items": []}


def signal_send(who, body):
    """收一筆求助：文字可空，去掉控制字元、壓成一行、最多 200 字；同一人 60 秒內只收一筆、一小時最多 10 筆。"""
    text = body.get("text", "")
    if not isinstance(text, str):
        return 400, {"error": "說明要是文字"}
    text = " ".join("".join(c if c.isprintable() else " " for c in text).split())[:SIGNAL_TEXT_MAX]
    now = int(time.time())
    with SIGNAL_LOCK:
        st = _signals()
        mine = [x for x in st["items"] if x["who"] == who]
        if mine and now - mine[-1]["at"] < SIGNAL_GAP:
            wait = SIGNAL_GAP - (now - mine[-1]["at"])
            return 429, {"error": f"剛送出過，管理者會看到；{wait}秒後才能再送", "retry_after": wait}
        if sum(now - x["at"] < 3600 for x in mine) >= SIGNAL_PER_HOUR:
            return 429, {"error": f"一小時最多送{SIGNAL_PER_HOUR}次，請等管理者處理", "retry_after": 3600}
        st["seq"] += 1
        item = {"seq": st["seq"], "at": now, "who": who, "text": text, "state": "sent"}
        st["items"] = (st["items"] + [item])[-SIGNAL_KEEP:]
        save_json(SIGNAL_FILE, st)
    print(f"{who}送出了請求協助", flush=True)
    return 200, {"ok": True, "item": item}


def signal_mine(who):
    """本機通道：這位使用者自己最近幾筆與處理進度，別人的看不到。"""
    return {"items": [x for x in _signals()["items"] if x["who"] == who][-5:], "gap": SIGNAL_GAP}


def signals_since(after):
    st = _signals()
    return {"seq": st["seq"], "items": [x for x in st["items"] if x["seq"] > after]}


def signal_mark(body):
    """主控台回寫處理進度：只能往前（送出→處理中→已處理），重送同一個狀態不算錯。"""
    seq, state = body.get("seq"), body.get("state")
    if not isinstance(seq, int) or isinstance(seq, bool) or state not in SIGNAL_STATES[1:]:
        return 400, {"error": "要帶求助的編號與狀態（seen 或 done）"}
    with SIGNAL_LOCK:
        st = _signals()
        item = next((x for x in st["items"] if x["seq"] == seq and body.get("at") in (None, x["at"])), None)
        if not item:
            return 404, {"error": "這台沒有這筆求助（可能已被較新的擠掉）"}
        if SIGNAL_STATES.index(state) > SIGNAL_STATES.index(item["state"]):
            item.update(state=state, by=str(body.get("by") or "")[:64], state_at=int(time.time()))
            save_json(SIGNAL_FILE, st)
    return 200, {"ok": True, "item": item}


def _revoke():
    """丟掉這台的身分（權杖、憑證、連回設定、群組狀態），跟判定是複製出來的一樣，要重新加入才會再被管理。"""
    global TOKEN
    for f in (TOKEN_FILE, LINK_FILE, LINK_CERT, GROUP_FILE):
        try:
            os.remove(f)
        except FileNotFoundError:
            pass
    TOKEN = ensure_token()                      # 換掉記憶體裡的權杖：主控台手上那一把立刻失效
    rec = load_json(IDENTITY_FILE, None) or {}
    rec["rejoin"] = {"at": int(time.time()), "reason": "管理者撤銷了這台的身分"}
    _id_note(rec, "管理者撤銷了這台的身分：需要重新加入主控台")
    save_json(IDENTITY_FILE, rec)
    IDENTITY.update(rejoin=rec["rejoin"], notes=rec.get("notes") or [])
    print("管理者撤銷了這台的身分：已丟掉權杖與連回設定，請重新加入主控台", flush=True)


SHUTDOWN_EXE = ("/sbin/shutdown", "/usr/sbin/shutdown")    # 大量部署安裝在sudoers只放行這兩個路徑加「-h +1」
POWEROFF_NOTE = "xConsole：管理者排定一分鐘後關機，請儲存手邊的工作"
POWEROFF_WAIT = 3


def _poweroff():
    """一分鐘後關機，讓還在用的人存檔。主控台只對在線的機器當下送，不排隊。
    Linux、macOS要大量部署安裝（專用帳號＋sudoers只放行這一條）；個人安裝的代理沒有這個權限。"""
    if OS == "windows":
        cmd = ["shutdown", "/s", "/t", "60", "/c", POWEROFF_NOTE]
    else:
        exe = next((p for p in SHUTDOWN_EXE if os.path.exists(p)), None)
        if not exe:
            return {"poweroff": False, "reason": "這台找不到shutdown指令"}
        cmd = ["sudo", "-n", exe, "-h", "+1"]
    if os.environ.get("XCONSOLE_POWEROFF_DRYRUN") == "1":       # 測試用：只回要跑的指令，不真的關機
        return {"poweroff": True, "dry_run": cmd}
    if OS == "windows":
        rc, out, err = sh(cmd, timeout=20)
        if rc == 0:
            return {"poweroff": True, "at": int(time.time()) + 60}
        return {"poweroff": False, "reason": f"關機指令失敗：{(err or out)[:160]}"}
    # macOS的shutdown排定之後不會退到背景，會一直等到時間到；不能等它結束，也不能逾時殺掉（那會取消關機）。
    # 沒權限時sudo會立刻回錯，所以幾秒內結束才看結束碼，還在跑就是已經排定了
    try:
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
        rc = p.wait(timeout=POWEROFF_WAIT)
    except subprocess.TimeoutExpired:
        rc = 0
    except OSError:
        rc = 1
    if rc == 0:
        return {"poweroff": True, "at": int(time.time()) + 60}
    return {"poweroff": False, "reason": "這台沒有關機的權限：要用大量部署的方式安裝（專用帳號），主控台才關得了"}


def safety_run(body):
    cid, kind, opts = str(body.get("id") or ""), body.get("kind"), body.get("opts") or {}
    if not SAFETY_ID_RX.fullmatch(cid) or kind not in SAFETY_KINDS or not isinstance(opts, dict):
        return 400, {"error": "安全指令格式不對"}
    with SAFETY_LOCK:
        st = safety_state()
        if cid in st["done"]:
            return 200, dict(st["done"][cid]["result"], repeat=True)
        res = {"kind": kind}
        if kind == "disable":
            if not st.get("disabled"):          # 已經停用：維持原本記下的開機自啟清單，不能被「全部已關」蓋掉
                st["disabled"] = {"at": int(time.time()), "id": cid, "by": str(body.get("by") or "")[:64],
                                  "was_enabled": _stop_everything()}
            res["stopped"] = True
        elif kind == "enable":
            d = st.get("disabled") or {}
            st["disabled"] = None
            back = []
            for slot in registry()["slots"]:
                if slot.get("unit") and slot["id"] in (d.get("was_enabled") or []):
                    sysctl(slot["unit"], "enable", timeout=30)
                    if do_control(slot["id"], "start", force=True)[0] == 200:
                        back.append(slot["id"])
            res["started"] = back
            GROUP_WAKE.set()                    # 停用期間收到的群組設定，現在可以套用了
        elif kind == "wipe":
            res.update(_wipe(opts))
        elif kind == "poweroff":
            res.update(_poweroff())
        if kind in ("wipe", "chats"):
            _chats_queue(st, cid, body.get("by"))
            res["chats"] = "queued"
        st["done"][cid] = {"at": int(time.time()), "result": res}
        st["done"] = dict(sorted(st["done"].items(), key=lambda kv: kv[1]["at"])[-SAFETY_KEEP:])
        save_json(SAFETY_FILE, st)
    if kind == "revoke":
        # 先把結果回給主控台，再丟掉身分：這個回應還是用目前的權杖與連線送出去
        threading.Timer(5, _revoke).start()
    print(f"收到管理者的安全指令：{kind}", flush=True)
    return 200, res


# ---- 筆電：電池與計費網路（清單 #17）
# 群組設定開「筆電省電」（預設開）：用電池時不下載、不換上大模型；網路是計費連線（手機熱點等）時不下載。
# 都只是先等，接上電源或換到一般網路就接著做，不算失敗。
BIG_MODEL_GIB = 4.0                          # 用電池時超過這麼大的模型先不換上


def parse_pmset(text):
    """macOS `pmset -g batt`：回 (有沒有電池, 是不是用電池中, 電量 %)。"""
    has = "InternalBattery" in text
    pct = re.search(r"(\d+)%", text)
    return has, has and "'Battery Power'" in text, int(pct.group(1)) if pct else None


def parse_linux_power(base="/sys/class/power_supply"):
    """Linux：有 type=Battery 的就是有電池；任何一個 Mains／USB 的 online=1 就是接著電。"""
    has, ac, pct = False, False, None
    for d in sorted(glob.glob(os.path.join(base, "*"))):
        def rd(name, d=d):
            try:
                with open(os.path.join(d, name), encoding="utf-8") as fh:
                    return fh.read().strip()
            except OSError:
                return ""
        kind = rd("type")
        if kind == "Battery":
            has = True
            pct = int(rd("capacity")) if rd("capacity").isdigit() else pct
        elif kind in ("Mains", "USB", "USB_C", "USB_PD") and rd("online") == "1":
            ac = True
    return has, has and not ac, pct


def parse_win_power(ac_line, flag, pct):
    """Windows GetSystemPowerStatus：ACLineStatus 0＝用電池；BatteryFlag 128＝沒有電池、255＝不知道。"""
    has = flag not in (128, 255)
    return has, has and ac_line == 0, pct if 0 <= pct <= 100 else None


def power_state():
    if OS == "darwin":
        _, out, _ = sh(["pmset", "-g", "batt"], timeout=10)
        has, batt, pct = parse_pmset(out)
    elif OS == "linux":
        has, batt, pct = parse_linux_power()
    else:
        import ctypes

        class SPS(ctypes.Structure):
            _fields_ = [("ac", ctypes.c_ubyte), ("flag", ctypes.c_ubyte), ("pct", ctypes.c_ubyte), ("saver", ctypes.c_ubyte),
                        ("life", ctypes.c_ulong), ("full", ctypes.c_ulong)]
        st = SPS()
        ok = ctypes.windll.kernel32.GetSystemPowerStatus(ctypes.byref(st))
        has, batt, pct = parse_win_power(st.ac, st.flag, st.pct) if ok else (False, False, None)
    return {"battery": has, "on_battery": batt, "percent": pct}


def parse_metered(os_name, out):
    if os_name == "linux":                    # nmcli 的 GENERAL.METERED：yes／yes (guessed)／no／unknown；用猜的也算
        return any(x.split(":", 1)[-1].startswith("yes") for x in out.splitlines() if "METERED" in x)
    if os_name == "windows":                  # NetworkCostType：Fixed／Variable＝計費，Unrestricted／Unknown＝不計費
        return out.strip() in ("Fixed", "Variable")
    return False                               # macOS 沒有對外提供「低數據模式」的查詢，不判斷


def metered():
    if OS == "linux" and shutil.which("nmcli"):
        _, out, _ = sh(["nmcli", "-t", "-f", "GENERAL.METERED", "dev", "show"], timeout=10)
        return parse_metered("linux", out)
    if OS == "windows":
        cmd = ("[Windows.Networking.Connectivity.NetworkInformation,Windows.Networking.Connectivity,ContentType=WindowsRuntime]"
               " | Out-Null; $p=[Windows.Networking.Connectivity.NetworkInformation]::GetInternetConnectionProfile();"
               " if ($p) { $p.GetConnectionCost().NetworkCostType }")
        _, out, _ = sh(["powershell", "-NoProfile", "-Command", cmd], timeout=20)
        return parse_metered("windows", out)
    return False


def laptop_hold(what, size_gib=0.0):
    """群組的筆電省電開著時，這件事要不要先等。what：download（下載）或 load（換上模型）。要等回原因，不用等回空字串。"""
    s = group_state().get("settings") or {}
    if not s or not s.get("laptop_care", True):
        return ""
    p = power_state()
    if p["on_battery"] and (what == "download" or size_gib > BIG_MODEL_GIB):
        pct = f"（電量 {p['percent']}%）" if p.get("percent") is not None else ""
        return f"用電池中{pct}，接上電源再{'下載' if what == 'download' else f'換上這顆 {size_gib:.0f} GiB 的模型'}"
    if what == "download" and metered():
        return "網路是計費連線（例如手機熱點），換到一般網路再下載"
    return ""

# ---- 推理引擎一次編譯分發（清單 #15）
# 不用官方預編譯版的平台（Jetson 與其他要自己編的 Linux）：群組裡同機型的挑一台編，編好打包，
# 主控台收進內部鏡像，同機型的其他台從主控台拿，經過跟「手動匯入」同一套核對（sha256、安全解壓、試跑）才換上。
ENGINE_PACK = os.path.join(ENGINE_DIR, "pack.json")
GROUP_ENGINE = {"at": 0.0, "plan": {}}       # 主控台這一輪給的安排：offer（去拿）、build（你來編）、wait（等）


@functools.cache
def engine_platform():
    """同一包引擎能不能直接搬去用：作業系統與版本、CPU 架構、GPU 後端與大版本、顯示卡架構。"""
    import platform
    rel = ""
    try:
        with open("/etc/os-release", encoding="utf-8") as fh:
            kv = dict(x.rstrip("\n").split("=", 1) for x in fh if "=" in x)
        rel = (kv.get("ID", "") + kv.get("VERSION_ID", "")).replace('"', "")
    except OSError:
        pass
    base = f"{OS}{'-' + rel if rel else ''}-{platform.machine().lower()}"
    if shutil.which("nvidia-smi"):
        rc, out, _ = sh(["nvidia-smi", "--query-gpu=compute_cap", "--format=csv,noheader"], timeout=15)
        caps = sorted({x.strip().replace(".", "") for x in out.splitlines() if re.fullmatch(r"\d+\.\d+", x.strip())}) if rc == 0 else []
        _, v, _ = sh(["nvidia-smi"], timeout=15)
        cuda = re.search(r"CUDA Version:\s*(\d+)", v)
        if caps:
            return f"{base}-cuda{cuda.group(1) if cuda else ''}-sm{'_'.join(caps)}"
    if shutil.which("rocminfo"):
        _, out, _ = sh(["rocminfo"], timeout=20)
        gfx = sorted(set(re.findall(r"Name:\s+(gfx[0-9a-f]+)", out)))
        if gfx:
            return f"{base}-rocm-{'_'.join(gfx)}"
    return f"{base}-cpu"


def engine_pack_make(exe, tag):
    """把編好的 llama-server 那一層（執行檔與旁邊的函式庫）打成 tar.gz，記下 sha256。回 pack.json 的內容。"""
    plat = engine_platform()
    name = f"{tag}-{plat}.tar.gz"
    if not ENG_IMPORT_RX.fullmatch(name):
        raise OSError(f"平台名稱不合法：{plat}")
    os.makedirs(os.path.join(ENGINE_DIR, "packs"), mode=0o700, exist_ok=True)
    out = os.path.join(ENGINE_DIR, "packs", name)
    src = os.path.dirname(exe)
    with tarfile.open(out + ".tmp", "w:gz") as tf:
        for f in sorted(os.listdir(src)):
            full = os.path.join(src, f)
            if os.path.isfile(full) and not os.path.islink(full):
                tf.add(full, arcname=f"llama-bin/{f}")
    os.replace(out + ".tmp", out)
    meta = {"name": name, "platform": plat, "tag": tag, "sha256": _sha256_file(out), "size": os.path.getsize(out),
            "path": out, "exe": exe}
    save_json(ENGINE_PACK, meta)
    return meta


def engine_info():
    """回給主控台排程：這台的平台、有沒有引擎、有沒有可以給別台的包、是不是正在編。"""
    pack = load_json(ENGINE_PACK, None)
    if pack and not (os.path.exists(pack.get("path", "")) and os.path.exists(pack.get("exe", ""))):
        pack = None
    reg = registry()
    have = bool((reg["machine"].get("llama_server") and os.path.exists(expand(reg["machine"]["llama_server"]))) or llama_globs())
    return {"platform": engine_platform(), "have": have, "official": OS != "linux" or (not have and bool(prebuilt_chain())),
            "building": bool(_BUILD.get("thread_alive")) and _BUILD.get("kind") == "llama",
            "pack": {k: pack[k] for k in ("name", "platform", "tag", "sha256", "size")} if pack else None}


def engine_pack_file():
    pack = load_json(ENGINE_PACK, None)
    return pack["path"] if pack and os.path.exists(pack.get("path", "")) else None


def _wait_build(kind="llama", limit=4 * 3600):
    """等這台的安裝或編譯做完（編譯可能要半小時以上）。成功回 None，失敗回原因。"""
    end = time.time() + limit
    while time.time() < end:
        st = load_json(ENGINES[kind]["file"], {}) or {}
        if st.get("state") == "done" and not _BUILD.get("thread_alive"):
            return None
        if st.get("state") in ("failed", "cancelled") and not _BUILD.get("thread_alive"):
            return st.get("error") or st["state"]
        time.sleep(5)
    return "等太久了（超過 4 小時）"


def _engine_fetch(offer):
    """從主控台的內部鏡像拿同機型編好的包，交給手動匯入那一套核對並安裝。"""
    name, sha = str(offer.get("name") or ""), str(offer.get("sha256") or "")
    if not ENG_IMPORT_RX.fullmatch(name) or not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise RuntimeError("主控台給的推理引擎包名稱或 sha256 不對")
    final, part = _imp_paths("llama", name)
    os.makedirs(IMPORT_DIR, mode=0o700, exist_ok=True)
    GROUP_MIRROR.update(urls=offer.get("urls") or GROUP_MIRROR["urls"], cert=offer.get("cert") or GROUP_MIRROR["cert"])
    ctx = _mirror_ctx()
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=ctx))
    why = "沒有主控台的網址"
    for u in GROUP_MIRROR["urls"]:
        try:
            req = urllib.request.Request(f"{u}/engine/{urllib.parse.quote(name)}", headers={"Authorization": f"Bearer {TOKEN}"})
            with op.open(req, timeout=60) as r, open(part, "wb") as fh:
                while chunk := r.read(8 << 20):
                    fh.write(chunk)
            os.replace(part, final)
            break
        except Exception as exc:  # noqa: BLE001
            why = str(exc)[:160]
    else:
        raise RuntimeError(f"跟主控台拿推理引擎沒成功：{why}")
    code, out = engine_import_install("llama", name, sha)
    if code != 200:
        raise RuntimeError(out.get("error") or "推理引擎安裝不起來")
    err = _wait_build()
    if err:
        raise RuntimeError(f"同機型編好的推理引擎在這台裝不起來：{err}")


def group_engine(st):
    """群組準備時這台還沒有 llama.cpp：有官方預編譯版可用就裝；沒有的 Linux 照主控台安排，拿同機型編好的、自己編、或等。"""
    if llama_server_exe():
        return
    plan = GROUP_ENGINE["plan"] or {}
    official = OS != "linux" or bool(prebuilt_chain())
    if official or plan.get("build"):
        text = "安裝推理引擎（官方預編譯版）" if official else "編譯推理引擎（編好後同機型的其他台直接拿，不必各自編）"
        _gstep(st, text, "run")
        code, out = start_build("llama")
        if code not in (200, 409):
            raise RuntimeError(f"推理引擎裝不起來：{out.get('error')}")
        err = _wait_build()
        if err:
            raise RuntimeError(f"推理引擎裝不起來：{err}")
        _gstep(st, text)
        return
    if plan.get("offer"):
        text = "從主控台拿同機型編好的推理引擎（核對 SHA-256、試跑過才換上）"
        _gstep(st, text, "run")
        _engine_fetch(plan["offer"])
        _gstep(st, text)
        return
    if plan.get("wait"):
        raise PeerWait("等同機型的那台編好推理引擎")
    raise RuntimeError("這台還沒有 llama.cpp 推理引擎，請先在「推理引擎」安裝")

# ---- 內部鏡像與下載限速（清單 #13）
# 群組的模型來源勾了「內部鏡像」：跟主控台拿（主控台先從 Hugging Face 取得並核對 sha256）。主控台給的是它每個網址與
# 目前的網頁憑證，這台挑連得上的那個，用自己的代理權杖認證；Hugging Face 權杖不送過去（主控台用自己的）。
GROUP_MIRROR = {"urls": [], "cert": "", "base": "", "at": 0.0}
MIRROR_RECHECK = 600


def _mirror_ctx():
    ctx = ssl.create_default_context()                 # 正式憑證走系統信任的憑證機構
    if GROUP_MIRROR["cert"]:
        ctx.load_verify_locations(cadata=GROUP_MIRROR["cert"])   # 暫用自簽：信任主控台轉來的那張
        if hasattr(ssl, "VERIFY_X509_PARTIAL_CHAIN"):
            ctx.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def mirror_base():
    """群組開了內部鏡像就回連得上的那個網址（十分鐘重試一次），沒開或都連不上回空字串。"""
    if "mirror" not in ((group_state().get("settings") or {}).get("sources") or []) or not GROUP_MIRROR["urls"]:
        return ""
    if GROUP_MIRROR["base"] or time.time() - GROUP_MIRROR["at"] < MIRROR_RECHECK:
        return GROUP_MIRROR["base"]
    GROUP_MIRROR["at"] = time.time()
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=_mirror_ctx()))
    for u in GROUP_MIRROR["urls"]:
        try:
            with op.open(urllib.request.Request(u + "/ping", headers={"Authorization": f"Bearer {TOKEN}"}), timeout=5) as r:
                if r.status == 200:
                    GROUP_MIRROR["base"] = u
                    break
        except Exception:  # noqa: BLE001
            continue
    return GROUP_MIRROR["base"]


def _mirror_get(url, rng, timeout):
    h = {"User-Agent": "xconsole-agent", "Authorization": f"Bearer {TOKEN}"}
    if rng:
        h["Range"] = f"bytes={rng}-"
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=_mirror_ctx()))
    try:
        return op.open(urllib.request.Request(url, headers=h), timeout=timeout)
    except urllib.error.HTTPError as exc:
        if exc.code == 503:
            raise PeerWait((json.loads(exc.read() or b"{}") or {}).get("error") or "內部鏡像還在準備") from exc
        raise
    except OSError:
        GROUP_MIRROR.update(base="", at=time.time())     # 連不上了：下次重新挑網址
        raise


def rate_cap():
    """群組設定的下載限速：現在落在限速時段裡（或沒設時段＝整天）就回每秒幾 byte，不限回 None。時間用這台的時區。"""
    r = (group_state().get("settings") or {}).get("rate_limit")
    if not r or not r.get("mbps"):
        return None
    if r.get("hours"):
        t = time.localtime()
        now, day, yday = f"{t.tm_hour:02d}:{t.tm_min:02d}", t.tm_wday + 1, (t.tm_wday - 1) % 7 + 1

        def hit(h):
            if h["from"] < h["to"]:
                return day in h["days"] and h["from"] <= now < h["to"]
            return (day in h["days"] and now >= h["from"]) or (yday in h["days"] and now < h["to"])     # 跨午夜
        if not any(hit(h) for h in r["hours"]):
            return None
    return int(r["mbps"]) * 125000


class Throttle:
    """下載迴圈每讀一塊就 tick：超過限速就睡到平均速度降回來。每 5 秒重看一次限速（時段開始或結束時馬上跟著變）。"""

    def __init__(self):
        self.cap, self.t0, self.n = rate_cap(), time.monotonic(), 0

    def chunk(self):
        return min(8 << 20, max(64 << 10, self.cap // 4)) if self.cap else 8 << 20

    def tick(self, n):
        self.n += n
        elapsed = time.monotonic() - self.t0
        if elapsed > 5:
            self.cap, self.t0, self.n = rate_cap(), time.monotonic(), 0
            return
        if self.cap and self.n / self.cap > elapsed:
            time.sleep(self.n / self.cap - elapsed)

# ---- 工作站互傳（清單 #12）
# 同群組的機器互相傳模型檔，省下對外頻寬。送的那台另開一個只給互傳用的埠：只收同網段、只讀存放區裡核對過 sha256 的檔，
# 每個請求都要帶主控台發的 60 秒一次性票證（用送方自己的權杖簽，主控台與送方之外沒人簽得出來）。
# 收的那台續傳、逐檔核對主控台給的 sha256（來自 Hugging Face 公布值，或第一台下載時核對過的值），對不上就丟掉。
PEER_PORT = int(os.environ.get("XCONSOLE_PEER_PORT") or 9403)
PEER_MAX = 2                                   # 每台同時最多送給 2 台
PEER_FW = "xConsole 工作站互傳"
PEER_TTL = 60
VERIFIED_FILE = os.path.join(STATE_DIR, "verified-models.json")
_VERIFIED_LOCK = threading.Lock()
_PEER_LOCK = threading.Lock()
_PEER = {"srv": None, "busy": threading.BoundedSemaphore(PEER_MAX), "used": {}, "nets": (0.0, [])}
GROUP_PEERS = {"at": 0.0, "plans": {}}         # 主控台這一輪給的互傳安排（含一次性票證）：只放記憶體


class PeerWait(Exception):
    """這一輪先不取：等同群組的機器下載好、或等主控台下一輪發新的票證。不算失敗。"""


def _rel(path):
    return os.path.relpath(os.path.realpath(path), os.path.realpath(gguf_root())).replace(os.sep, "/")


def peer_rel_ok(rel):
    """互傳的檔名只能是存放區底下的相對路徑：不能有 ..、絕對路徑或反斜線。回完整路徑或 None。"""
    rel = str(rel or "")
    parts = rel.split("/")
    if not rel or len(rel) > 400 or "\\" in rel or ":" in rel or rel.startswith("/") or ".." in parts or "" in parts \
            or not rel.endswith(".gguf"):
        return None
    root = os.path.realpath(gguf_root())
    full = os.path.realpath(os.path.join(root, *parts))
    return full if full.startswith(root + os.sep) else None


def verified_mark(path, sha):
    st = os.stat(path)
    with _VERIFIED_LOCK:
        d = load_json(VERIFIED_FILE, {})
        d[_rel(path)] = {"sha256": sha, "size": st.st_size, "mtime": int(st.st_mtime)}
        save_json(VERIFIED_FILE, d)


def verified_files():
    """核對過 sha256、之後沒被動過（大小與修改時間都沒變）的模型檔：相對路徑 → {sha256, size}。"""
    out = {}
    for rel, v in load_json(VERIFIED_FILE, {}).items():
        full = peer_rel_ok(rel)
        try:
            st = os.stat(full) if full else None
        except OSError:
            st = None
        if st and st.st_size == v.get("size") and int(st.st_mtime) == v.get("mtime"):
            out[rel] = {"sha256": v["sha256"], "size": v["size"]}
    return out


def _model_files(m):
    """一顆模型的所有檔（每個分片＋看圖用的 mmproj），相對存放區。不在存放區裡的不算。"""
    base = os.path.basename(m["path"])[:-5]
    x = SHARD_RX.search(base)
    stem = base[:x.start()] if x else base
    d = m.get("dir") or os.path.dirname(m["path"])
    try:
        names = sorted(f for f in os.listdir(d) if f.endswith(".gguf")
                       and (f[:-5] == stem or (f[:-5].startswith(stem) and SHARD_RX.search(f[:-5]))))
    except OSError:
        return []
    paths = [os.path.join(d, f) for f in names] + ([m["mmproj"]] if m.get("mmproj") else [])
    root = gguf_root()
    return [_rel(p) for p in paths if _under(p, root)]


def local_nets():
    """這台所在的網段（含回環）。互傳埠只收這些網段來的連線；一分鐘重查一次（換 Wi-Fi 會變）。"""
    at, nets = _PEER["nets"]
    if time.time() - at < 60 and nets:
        return nets
    if OS == "linux":
        _, txt, _ = sh(["ip", "-o", "-f", "inet", "addr", "show"])
        cidrs = re.findall(r"inet (\d+\.\d+\.\d+\.\d+/\d+)", txt)
    elif OS == "darwin":
        _, txt, _ = sh(["ifconfig"])
        cidrs = [f"{a}/{ipaddress.IPv4Address(int(mask, 16))}"
                 for a, mask in re.findall(r"inet (\d+\.\d+\.\d+\.\d+) netmask 0x([0-9a-f]{8})", txt)]
    else:
        # 用.NET讀，不用Get-NetIPAddress：Windows on ARM載入那個模組要二十幾秒，逾時就只剩回環，同網段的機器全被擋
        _, txt, _ = sh(["powershell", "-NoProfile", "-Command",
                        "foreach ($n in [Net.NetworkInformation.NetworkInterface]::GetAllNetworkInterfaces()) "
                        "{ foreach ($a in $n.GetIPProperties().UnicastAddresses) "
                        "{ if ($a.Address.AddressFamily -eq 'InterNetwork') { \"$($a.Address)/$($a.PrefixLength)\" } } }"])
        cidrs = re.findall(r"(\d+\.\d+\.\d+\.\d+/\d+)", txt)
    nets = [ipaddress.ip_network("127.0.0.0/8")]
    for c in cidrs:
        try:
            nets.append(ipaddress.ip_interface(c).network)
        except ValueError:
            continue
    _PEER["nets"] = (time.time(), nets)
    return nets


def peer_addrs():
    """給主控台排程用：這台在各網段的位址（不含回環）。"""
    if OS == "linux":
        _, txt, _ = sh(["ip", "-o", "-f", "inet", "addr", "show"])
        found = re.findall(r"inet (\d+\.\d+\.\d+\.\d+)/", txt)
    elif OS == "darwin":
        _, txt, _ = sh(["ifconfig"])
        found = re.findall(r"inet (\d+\.\d+\.\d+\.\d+) netmask", txt)
    else:
        found = [_local_ip()]
    return [a for a in dict.fromkeys(found) if not a.startswith("127.")][:8]


def peer_client_ok(ip):
    try:
        a = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return any(a in n for n in local_nets())


def peer_ticket_ok(ticket, rel):
    """主控台發的票證：本文（一次性編號、檔名、到期時間、收方）＋用這台權杖簽的 HMAC。回空字串＝可以。"""
    try:
        body, sig = str(ticket).rsplit(".", 1)
        want = hmac.new(TOKEN.encode(), body.encode(), hashlib.sha256).hexdigest()
        if not secrets.compare_digest(sig, want):
            return "票證不對"
        t = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except (ValueError, TypeError):
        return "票證格式不對"
    now = time.time() + (group_state().get("offset") or 0)      # 到期時間是主控台的時鐘
    if t.get("f") != rel:
        return "票證不是給這個檔的"
    if not isinstance(t.get("x"), (int, float)) or now > t["x"]:
        return "票證過期"
    with _PEER_LOCK:
        _PEER["used"] = {k: v for k, v in _PEER["used"].items() if v > now}
        if t.get("n") in _PEER["used"]:
            return "票證已經用過"
        _PEER["used"][t.get("n")] = t["x"] + 5
    return ""


class PeerHandler(BaseHTTPRequestHandler):
    server_version = "xconsole-peer"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def _send(self, code, obj):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        if not peer_client_ok(self.client_address[0]):
            return self._send(403, {"error": "互傳埠只收同一個網段的機器"})
        path = urllib.parse.unquote(self.path.split("?")[0])
        if path == "/peer/ping":
            return self._send(200, {"ok": True, "service": "xconsole-peer"})
        if not path.startswith("/peer/file/"):
            return self._send(404, {"error": "互傳埠只提供模型檔"})
        rel = path[len("/peer/file/"):]
        why = peer_ticket_ok(self.headers.get("X-Peer-Ticket", ""), rel)
        if why:
            return self._send(403, {"error": why, "ticket": True})
        full = peer_rel_ok(rel)
        if not full or rel not in verified_files():
            return self._send(404, {"error": "這台沒有核對過的這個檔"})
        if not _PEER["busy"].acquire(blocking=False):
            return self._send(503, {"error": f"這台同時送的份數到上限（{PEER_MAX} 份），稍後再試"})
        try:
            size = os.path.getsize(full)
            m = re.fullmatch(r"bytes=(\d+)-", self.headers.get("Range", ""))
            start = int(m.group(1)) if m and int(m.group(1)) < size else 0
            self.send_response(206 if start else 200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size - start))
            if start:
                self.send_header("Content-Range", f"bytes {start}-{size - 1}/{size}")
            self.end_headers()
            with open(full, "rb") as fh:
                fh.seek(start)
                while chunk := fh.read(4 * 1024 * 1024):
                    self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            _PEER["busy"].release()
        return None


def peer_firewall(on):
    """Windows：防火牆規則只收本機網段（所有網路設定檔，含公用網路）；群組關掉互傳就移除。其他系統由代理自己擋網段。"""
    if OS != "windows":
        return
    cmd = (f"Get-NetFirewallRule -DisplayName '{PEER_FW}' -ErrorAction SilentlyContinue | Remove-NetFirewallRule; "
           + (f"New-NetFirewallRule -DisplayName '{PEER_FW}' -Direction Inbound -Protocol TCP -LocalPort {PEER_PORT} "
              "-RemoteAddress LocalSubnet -Action Allow -Profile Any | Out-Null" if on else ""))
    rc, _, err = sh(["powershell", "-NoProfile", "-Command", cmd], timeout=60)
    if rc != 0:
        print(f"互傳埠的防火牆規則{'加' if on else '移除'}不了（要以系統管理員或 SYSTEM 執行）：{err[:160]}", flush=True)


def peer_serve(on):
    """群組有開「同群組互傳」才聽互傳埠；關掉就停掉並移除防火牆規則。"""
    with _PEER_LOCK:
        srv = _PEER["srv"]
        if on and not srv:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            ctx.load_cert_chain(CERT_FILE, KEY_FILE)
            try:
                srv = AgentTLSServer(("0.0.0.0", PEER_PORT), PeerHandler)
            except OSError as exc:
                print(f"互傳埠 {PEER_PORT} 開不起來：{exc}", flush=True)
                return
            srv.ctx = ctx
            threading.Thread(target=srv.serve_forever, daemon=True).start()
            _PEER["srv"] = srv
            peer_firewall(True)
        elif not on and srv:
            srv.shutdown()
            srv.server_close()
            _PEER["srv"] = None
            peer_firewall(False)


def peer_info(s):
    """回給主控台排程：這台聽不聽互傳埠、在哪些位址、憑證，以及群組要的模型裡哪幾顆已經核對過、可以送。"""
    have, specs = verified_files(), {}
    for spec in (s or {}).get("models") or []:
        m = _group_find(spec) if spec != "auto" else None
        files = _model_files(m) if m else []
        if files and all(r in have for r in files):
            specs[spec] = [{"rel": r, **have[r]} for r in files]
    try:
        with open(CERT_FILE, encoding="utf-8") as fh:
            cert = fh.read()
    except OSError:
        cert = ""                                  # 還沒有代理憑證：互傳埠也開不起來，只回報這台有哪些檔
    return {"port": PEER_PORT, "listening": bool(_PEER["srv"]) and bool(cert), "addrs": peer_addrs(), "cert": cert,
            "specs": specs}


def _peer_ctx(cert):
    ctx = ssl.create_default_context(cadata=cert)       # 信任依據只有主控台轉來的那台代理憑證，主機名稱照樣核對
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


def peer_probe(body):
    """主控台排程前請收方試連送方：每個位址試一次互傳埠，回第一個連得上的。"""
    try:
        port = int(body.get("port"))
        addrs = [str(a) for a in body.get("addrs") or []][:8]
        ctx = _peer_ctx(str(body.get("cert") or ""))
    except (TypeError, ValueError, ssl.SSLError):
        return 400, {"error": "試連的參數不對"}
    if not 0 < port < 65536:
        return 400, {"error": "埠不對"}
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=ctx))
    why = "沒有位址"
    for a in addrs:
        try:
            ip = ipaddress.ip_address(a)
        except ValueError:
            continue
        if not (ip.is_private or ip.is_loopback) or ip.version != 4:
            continue
        t0 = time.time()
        try:
            with op.open(f"https://{ip}:{port}/peer/ping", timeout=5) as r:
                if r.status == 200:
                    return 200, {"ok": True, "addr": str(ip), "ms": int((time.time() - t0) * 1000)}
        except Exception as exc:  # noqa: BLE001
            why = str(exc)[:160]
    return 200, {"ok": False, "error": why}


def _peer_get(off, f):
    """跟送方拿一個檔：續傳、核對 sha256、核對過才改名並記下。票證被拒（過期、用過）丟 PeerWait，等下一輪的新票證。"""
    rel, want = str(f.get("rel") or ""), str(f.get("sha256") or "")
    dest = peer_rel_ok(rel)
    if not dest or not re.fullmatch(r"[0-9a-f]{64}", want):
        raise ValueError(f"互傳安排裡的檔名或 sha256 不對：{rel[:80]}")
    if verified_files().get(rel, {}).get("sha256") == want:
        return
    ip = ipaddress.ip_address(str(off.get("addr")))
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    part = dest + ".part"
    have = os.path.getsize(part) if os.path.exists(part) else 0
    req = urllib.request.Request(f"https://{ip}:{int(off['port'])}/peer/file/{urllib.parse.quote(rel)}",
                                 headers={"X-Peer-Ticket": str(f.get("ticket") or ""), **({"Range": f"bytes={have}-"} if have else {})})
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}), urllib.request.HTTPSHandler(context=_peer_ctx(off["cert"])))
    try:
        resp = op.open(req, timeout=60)
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 503):
            raise PeerWait(f"{off.get('name') or ip}：{(json.loads(exc.read() or b'{}') or {}).get('error') or exc.code}") from exc
        raise
    th = Throttle()
    with resp, open(part, "ab" if have and resp.status == 206 else "wb") as fh:
        while chunk := resp.read(th.chunk()):
            fh.write(chunk)
            th.tick(len(chunk))
    got = _sha256_file(part)
    if not secrets.compare_digest(got, want):
        os.remove(part)
        raise OSError(f"{os.path.basename(rel)} 的 SHA-256 跟主控台給的不同，已刪除（送的那台的檔可能壞了或被改過）")
    os.replace(part, dest)
    verified_mark(dest, got)


def _peer_verify_existing(st, spec, m):
    """存放區早就有、還沒核對過的檔（舊版代理下載的）：跟 Hugging Face 公布的 sha256 核對一次，對得上才拿來送給別台。"""
    have = verified_files()
    todo = [r for r in _model_files(m) if r not in have]
    if not todo:
        return
    try:
        shas = _hf_shas(_group_spec(spec)[0], GROUP_HF["token"])
    except Exception:  # noqa: BLE001
        return                                    # 連不到 Hugging Face：這台先不送，不影響它自己用
    for rel in todo:
        want = next((v for k, v in shas.items() if k.rsplit("/", 1)[-1] == rel.rsplit("/", 1)[-1]), None)
        full = peer_rel_ok(rel)
        if want and full:
            _gstep(st, f"{spec}：核對 {os.path.basename(rel)} 的 SHA-256（之後才能送給同群組的機器）", "run")
            ok = secrets.compare_digest(_sha256_file(full), want)
            if ok:
                verified_mark(full, want)
            _gstep(st, f"{spec}：{os.path.basename(rel)} {'核對通過' if ok else '跟 Hugging Face 公布的不同，這台不送'}",
                   "ok" if ok else "skip")


def _peer_fetch(st, spec):
    """照主控台這一輪的安排跟同群組的機器拿。拿到回 True；這輪先等回 PeerWait；連不上或檔不對回 False（改走其他來源）。"""
    plan = GROUP_PEERS["plans"].get(spec) or {}
    if plan.get("wait"):
        raise PeerWait(f"{spec}：等同群組的其他機器下載好再互傳")
    if not plan.get("offers"):
        return False
    if time.time() - GROUP_PEERS["at"] > PEER_TTL - 10:
        raise PeerWait(f"{spec}：互傳票證快到期，等主控台下一輪")
    for off in plan["offers"]:
        text = f"{spec}：從同群組的 {off.get('name') or off.get('addr')} 互傳並核對 SHA-256"
        _gstep(st, text, "run")
        try:
            for f in off.get("files") or []:
                _peer_get(off, f)
            _gstep(st, text)
            return True
        except PeerWait:
            raise
        except Exception as exc:  # noqa: BLE001
            _gstep(st, f"{spec}：跟 {off.get('name') or off.get('addr')} 互傳沒成功（{str(exc)[:120]}）", "skip")
    return False

# ---- 本機使用者通道（清單 #28）
# 受管的機器上，坐在電腦前的學生或員工經這個通道跟系統代理說話：只開放使用者層的操作，不看權杖，
# 連線者是誰由作業系統給（Linux SO_PEERCRED、macOS LOCAL_PEERCRED、Windows 具名管道的用戶端身分），每筆都寫稽核。
# 換模型、改設定、解除群組鎖定一律只走主控台通道
USER_GET = re.compile(r"/healthz|/|/state|/group/state|/library|/apiinfo/[\w.-]+/brief|/chats/clear|/signal|/comfy/bundle(/log|/models)?")
USER_POST = re.compile(r"/chat/[\w.-]+|/chats/clear/[0-9a-f]{24}|/signal")
USER_DRAIN_MAX = 1024 * 1024     # 拒絕前最多讀掉這麼多本文，超過的直接關
# SYSTEM 與系統管理員全權；互動式登入的使用者（坐在電腦前或遠端桌面）可讀寫；網路上來的連線另由 PIPE_REJECT_REMOTE_CLIENTS 擋
USER_PIPE_SDDL = "D:P(A;;GA;;;SY)(A;;GA;;;BA)(A;;GRGW;;;IU)"
USER_LOG = os.path.join(STATE_DIR, "user-channel.log")
USER_LOG_MAX = 5 * 1024 * 1024
_USER_LOG_LOCK = threading.Lock()


def console_uids():
    """現在坐在這台電腦前的人：Linux 看 logind 每個座位的 ACTIVE_UID，macOS 看 /dev/console 的擁有者。"""
    if OS == "darwin":
        try:
            return {os.stat("/dev/console").st_uid}
        except OSError:
            return set()
    out = set()
    for f in glob.glob("/run/systemd/seats/*"):
        try:
            with open(f, encoding="utf-8") as fh:
                out |= {int(x.split("=", 1)[1]) for x in fh if x.startswith("ACTIVE_UID=")}
        except (OSError, ValueError):
            continue
    return out


def peer_uid(sock):
    if OS == "darwin":
        raw = sock.getsockopt(0, 1, 76)                # SOL_LOCAL、LOCAL_PEERCRED → struct xucred，cr_uid 在第 4 個位元組
        return struct.unpack_from("I", raw, 4)[0]
    return struct.unpack("3i", sock.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))[1]


def user_audit(who, method, path, verdict):
    """本機通道的每筆請求：誰、做什麼、放行或拒絕。對話內容不記。超過 5 MB 換一份，留上一份。"""
    line = json.dumps({"at": int(time.time()), "who": who, "method": method, "path": path, "verdict": verdict},
                      ensure_ascii=False) + "\n"
    with _USER_LOG_LOCK:
        try:
            if os.path.getsize(USER_LOG) > USER_LOG_MAX:
                os.replace(USER_LOG, USER_LOG + ".1")
        except OSError:
            pass
        fd = os.open(USER_LOG, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.write(line)


class UserHandler(Handler):
    """沿用同一套路由，先過身分與白名單。self.who、self.allowed 由各平台的 setup() 填。"""

    who, allowed = "?", False

    def _auth(self):
        return True

    def _gate(self, method):
        path = self.path.split("?")[0].rstrip("/") or "/"
        # /healthz 不帶任何資料：誰都問得到，桌面版才認得出這台是受管的，連上了再由身分決定給不給用
        if path != "/healthz" and not self.allowed:
            user_audit(self.who, method, path, "拒絕：不是坐在這台電腦前的人")
            self._refuse({"error": "這個通道只給坐在這台電腦前的人用"})
            return False
        if not (USER_GET if method == "GET" else USER_POST).fullmatch(path):
            user_audit(self.who, method, path, "拒絕：不是使用者層的操作")
            self._refuse({"error": "這台由學校或公司統一管理：這裡只能看狀態、對話、看已安裝的模型；"
                                   "換模型、改設定要請管理者在主控台做", "managed": True})
            return False
        user_audit(self.who, method, path, "放行")
        return True

    def _refuse(self, obj):
        # 先讀掉本文再回：回完就關，對方的本文若還沒送完會收到Broken pipe，看不到拒絕的原因
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if 0 < n <= USER_DRAIN_MAX:
            self.rfile.read(n)
        self._send(403, obj)

    def do_GET(self):  # noqa: N802
        if self._gate("GET"):
            super().do_GET()

    def do_POST(self):  # noqa: N802
        if self._gate("POST"):
            super().do_POST()


class UnixUserHandler(UserHandler):
    def setup(self):
        super().setup()
        import pwd
        uid = peer_uid(self.request)
        try:
            self.who = pwd.getpwuid(uid).pw_name
        except KeyError:
            self.who = f"uid {uid}"
        self.allowed = uid == 0 or uid in console_uids()
        self.client_address = ("local-user", 0)


def start_user_channel(where):
    """Unix socket 檔開 0666 讓誰都連得上，誰能用由連線者身分決定；資料夾別人寫得進去就不開（可能被先放了假通道）。
    開不起來只影響同一台的桌面版，代理照常服務主控台，所以印出原因、回 False，不結束。"""
    if OS == "windows":
        first = _pipe_create(where, first=True)    # 第一個執行個體當場開好：回來之後桌面版馬上連得到
        if first is None:
            return False
        threading.Thread(target=_pipe_serve, args=(where, first), daemon=True).start()
        return True
    import socketserver
    try:
        st = os.stat(os.path.dirname(where))
    except OSError as exc:
        print(f"本機使用者通道開不起來：{exc}", flush=True)
        return False
    if st.st_mode & 0o022 or st.st_uid not in (0, os.getuid()):
        print(f"本機使用者通道開不起來：資料夾 {os.path.dirname(where)} 別人寫得進去", flush=True)
        return False
    try:
        os.unlink(where)
    except FileNotFoundError:
        pass
    srv = socketserver.ThreadingUnixStreamServer(where, UnixUserHandler)
    srv.daemon_threads = True
    subprocess.run(["chmod", "666", where], check=True)      # 刻意讓誰都連得上：誰能用由連線者身分決定
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return True


@functools.cache
def _win32():
    import ctypes
    from ctypes import wintypes
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    adv = ctypes.WinDLL("advapi32", use_last_error=True)
    k32.CreateNamedPipeW.restype = wintypes.HANDLE
    k32.CreateNamedPipeW.argtypes = [wintypes.LPCWSTR] + [wintypes.DWORD] * 6 + [ctypes.c_void_p]
    for f in (k32.ConnectNamedPipe, k32.DisconnectNamedPipe, k32.CloseHandle, k32.FlushFileBuffers):
        f.argtypes = [wintypes.HANDLE] + ([ctypes.c_void_p] if f is k32.ConnectNamedPipe else [])
    k32.GetNamedPipeClientProcessId.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.ULONG)]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    adv.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    adv.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD,
                                        ctypes.POINTER(wintypes.DWORD)]
    adv.LookupAccountSidW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD),
                                      wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD), ctypes.POINTER(wintypes.DWORD)]
    k32.ReadFile.argtypes = k32.WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                                                      ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    return ctypes, wintypes, k32, adv


class PipeIO(io.RawIOBase):
    """具名管道的讀寫，直接呼叫 ReadFile／WriteFile（不經 C 執行階段的檔案代號，免得換行被改）。"""

    def __init__(self, h):
        self.h = h
        self.ct, self.wt, self.k32, _ = _win32()

    def readable(self):
        return True

    def writable(self):
        return True

    def readinto(self, b):
        n = self.wt.DWORD()
        buf = (self.ct.c_char * len(b)).from_buffer(b)
        if not self.k32.ReadFile(self.h, buf, len(b), self.ct.byref(n), None):
            if self.ct.get_last_error() in (109, 232):    # 對方關了管道
                return 0
            raise self.ct.WinError(self.ct.get_last_error())
        return n.value

    def write(self, b):
        data, n = bytes(b), self.wt.DWORD()
        if not self.k32.WriteFile(self.h, data, len(data), self.ct.byref(n), None):
            raise BrokenPipeError(self.ct.get_last_error(), "本機通道的另一端關了")
        return n.value


def pipe_client_name(h):
    """管道另一端行程的帳號（網域\帳號）。不扮演對方：桌面版以 SECURITY_IDENTIFICATION 連線，本來就不讓我們扮演。"""
    ct, wt, k32, adv = _win32()
    pid = wt.ULONG()
    if not k32.GetNamedPipeClientProcessId(h, ct.byref(pid)):
        return "?"
    ph = k32.OpenProcess(0x1000, False, pid.value)          # PROCESS_QUERY_LIMITED_INFORMATION
    if not ph:
        return f"pid {pid.value}"
    tok = wt.HANDLE()
    try:
        if not adv.OpenProcessToken(ph, 0x8, ct.byref(tok)):  # TOKEN_QUERY
            return f"pid {pid.value}"
        try:
            size = wt.DWORD()
            adv.GetTokenInformation(tok, 1, None, 0, ct.byref(size))   # TokenUser
            buf = ct.create_string_buffer(size.value)
            if not adv.GetTokenInformation(tok, 1, buf, size, ct.byref(size)):
                return f"pid {pid.value}"
            sid = ct.cast(buf, ct.POINTER(ct.c_void_p))[0]
            name, dom = ct.create_unicode_buffer(256), ct.create_unicode_buffer(256)
            nn, dn, use = wt.DWORD(256), wt.DWORD(256), wt.DWORD()
            if adv.LookupAccountSidW(None, sid, name, ct.byref(nn), dom, ct.byref(dn), ct.byref(use)):
                return f"{dom.value}\\{name.value}"
            return f"pid {pid.value}"
        finally:
            k32.CloseHandle(tok)
    finally:
        k32.CloseHandle(ph)


class PipeUserHandler(UserHandler):
    """互動式登入的使用者才開得了這支管道（ACL），所以連得進來就放行；身分由管道另一端的行程帳號取得。"""

    allowed = True

    def setup(self):
        self.rfile = io.BufferedReader(PipeIO(self.request))
        self.wfile = PipeIO(self.request)
        self.who = pipe_client_name(self.request)

    def finish(self):
        self.wfile.flush()


@functools.cache
def _pipe_sa():
    ct, wt, _, adv = _win32()

    class SA(ct.Structure):
        _fields_ = [("nLength", wt.DWORD), ("lpSecurityDescriptor", ct.c_void_p), ("bInheritHandle", wt.BOOL)]
    sd = ct.c_void_p()
    if not adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(USER_PIPE_SDDL, 1, ct.byref(sd), None):
        raise ct.WinError(ct.get_last_error())
    return SA(ct.sizeof(SA), sd, False)


def _pipe_create(name, first=False):
    """開一個管道執行個體；第一個加 FILE_FLAG_FIRST_PIPE_INSTANCE：已經有人先開了同名管道就不開。"""
    ct, _, k32, _ = _win32()
    try:
        sa = _pipe_sa()
    except OSError as exc:
        print(f"本機使用者通道開不起來：{exc}", flush=True)
        return None
    h = k32.CreateNamedPipeW(r"\\.\pipe" + "\\" + name, 0x3 | (0x00080000 if first else 0), 0x8, 255, 65536, 65536, 0,
                             ct.byref(sa))
    if h in (None, ct.c_void_p(-1).value):
        print(f"本機使用者通道開不起來（可能有別的程式先占了這個名稱）：{ct.WinError(ct.get_last_error())}", flush=True)
        return None
    return h


def _pipe_serve(name, h):
    ct, _, k32, _ = _win32()
    while h is not None:
        if k32.ConnectNamedPipe(h, None) or ct.get_last_error() == 535:     # 535：連線者比我們先到，也算接上
            threading.Thread(target=_pipe_conn, args=(h,), daemon=True).start()
        else:
            k32.CloseHandle(h)
        h = _pipe_create(name)


def _pipe_conn(h):
    _, _, k32, _ = _win32()
    try:
        PipeUserHandler(h, ("local-user", 0), None)
    except (BrokenPipeError, ConnectionResetError):
        pass                                        # 對方先關了
    except Exception as exc:  # noqa: BLE001
        print(f"本機使用者通道處理請求失敗：{type(exc).__name__}: {exc}", flush=True)
    finally:
        k32.FlushFileBuffers(h)
        k32.DisconnectNamedPipe(h)
        k32.CloseHandle(h)


def main():
    for st in (sys.stdout, sys.stderr):
        # Windows 的主控台或管線預設 cp1252／cp950，印中文會直接例外結束：一律改 UTF-8，印不出的字換掉
        if st is not None and hasattr(st, "reconfigure"):
            st.reconfigure(encoding="utf-8", errors="replace")
    if sys.stdout is None:
        # Windows 用 pythonw 在背景跑時沒有主控台：訊息寫進記錄檔，不然出錯時什麼都看不到
        os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
        sys.stdout = sys.stderr = open(os.path.join(STATE_DIR, "agent.log"), "a", encoding="utf-8", buffering=1)
    registry()
    if not DESKTOP_AGENT:            # 桌面版只給同一台用，沒有「加入主控台」這回事
        identity_check()
    ensure_cert()
    if DESKTOP_AGENT:
        desktop_first_run()
    threading.Thread(target=_warm_caches, daemon=True).start()
    if not SYSTEMD and not safety_disabled():      # 管理者停用了：開機也不帶起模型服務
        SUP.boot()
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(CERT_FILE, KEY_FILE)
    # 桌面版（xConsole 應用程式帶起來的）只給同一台的主控台用：只聽 127.0.0.1；應用程式關掉就跟著結束
    bind = sys.argv[sys.argv.index("--bind") + 1] if "--bind" in sys.argv[:-1] else "0.0.0.0"
    if bind not in ("0.0.0.0", "127.0.0.1"):
        raise SystemExit("--bind 只收 0.0.0.0 或 127.0.0.1")
    if "--parent-pid" in sys.argv[:-1]:
        threading.Thread(target=_watch_parent, args=(int(sys.argv[sys.argv.index("--parent-pid") + 1]),), daemon=True).start()
    srv = AgentTLSServer((bind, PORT), Handler)
    srv.ctx = ctx
    threading.Thread(target=AgentLink().run, daemon=True).start()
    threading.Thread(target=group_worker, daemon=True).start()
    threading.Thread(target=disk_watchdog, daemon=True).start()       # 用硬碟執行的模型：系統記憶體快被吃光就停掉
    threading.Thread(target=resume_loop, daemon=True).start()         # 使用者優先卸載的模型：記憶體夠了自動開回來
    threading.Thread(target=gen_watch, daemon=True).start()           # 每 5 分鐘真的生 1 個 token，抓「清單回得來但算不出來」
    threading.Thread(target=crash_watch, daemon=True).start()         # 模型行程意外退出：記原因、照開關重啟、顯示卡出錯退兼容模式
    GROUP_WAKE.set()    # 沒有 agent-link.json 就只是每 5 秒看一次
    if "--user-channel" in sys.argv[:-1]:
        where = sys.argv[sys.argv.index("--user-channel") + 1]
        if start_user_channel(where):
            print(f"本機使用者通道：{where}（只開放使用者層操作，稽核在 {USER_LOG}）", flush=True)
    print(f"xconsole-agent 聽在 https://{bind}:{PORT}（憑證 {CERT_FILE}，權杖在 {TOKEN_FILE}）", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "--launch-llama":
        launch_llama(sys.argv[2])
    elif len(sys.argv) >= 3 and sys.argv[1] == "--launch-strata":
        launch_strata(sys.argv[2])
    elif len(sys.argv) >= 3 and sys.argv[1] == "--launch-basalt":
        exec_engine(basalt_launch, sys.argv[2])
    elif len(sys.argv) >= 3 and sys.argv[1] in ("--launch-magnitude", "--launch-mlx"):
        run_gate(sys.argv[2])
    elif len(sys.argv) >= 3 and sys.argv[1] == "--launch-comfyui":
        launch_comfyui(sys.argv[2])
    elif "--desktop-helper" in sys.argv:
        run_desktop_helper()
    else:
        main()
