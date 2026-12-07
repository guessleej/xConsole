"""顯示卡功耗上限（清單 #29）：install/gpu_power.py 與代理的對齊。不碰真的顯示卡：nvidia-smi 換成假的，AMD 的 sysfs 換成暫存資料夾。

一、查詢：NVIDIA與AMD獨立顯示卡列出允許範圍；沒有可設定上限的卡（[N/A]）列出原因；什麼都沒有就照實說不支援。
二、預檢：設定值在範圍內幾張卡會改；全部超出範圍講出每張卡的範圍。
三、套用：設定後讀回實際值；有的卡超出範圍只改其他張（部分完成）；nvidia-smi 拒絕（沒權限）算失敗並附原因；
    清空就還原原廠預設；瓦數不是整數或不在30～3000一律不碰。
四、root 讀要求檔：符號連結與內容不對拒絕、同一筆已有結果不重做。
五、代理：個人版、Mac、統一記憶體、元件不是 root 擁有的照實說不支援；Windows 直接設；Linux 寫要求檔等 root 回結果、等太久算失敗；
    同一個瓦數不重設、代理重新啟動就重設、欄位清空還原、從沒設過的不動；群組狀態帶出功耗結果，主控台寫進就緒的說明。
跑法：python3 test/test_gpu_power.py
"""
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
FAILS = []
WIN = os.name == "nt"
TMP = tempfile.mkdtemp(prefix="xc-pow-")
os.environ["XCONSOLE_HOME"] = os.path.join(TMP, "agent")
os.environ["HOME"] = os.path.join(TMP, "agent")
sys.path.insert(0, os.path.join(ROOT, "install"))
sys.path.insert(0, os.path.join(ROOT, "agent"))
sys.path.insert(0, os.path.join(ROOT, "console"))
import gpu_power as G  # noqa: E402


def check(name, cond, detail=""):
    print(("通過 " if cond else "失敗 ") + name + ("" if cond else f"：{str(detail)[:400]}"), flush=True)
    if not cond:
        FAILS.append(name)


# ---- 假 nvidia-smi：狀態放在 JSON 檔，-pl 照範圍檢查，DENY 存在時當成沒有權限
BIN = os.path.join(TMP, "bin")
os.makedirs(BIN)
SMI_STATE = os.path.join(TMP, "smi.json")
FAKE = r'''
import json, os, sys
p = os.environ["FAKE_SMI_STATE"]
st = json.load(open(p))
a = sys.argv[1:]
if a and a[0].startswith("--query-gpu="):
    for i, c in enumerate(st):
        print(", ".join([str(i), c["name"]] + [str(c[k]) for k in ("min", "max", "default", "limit")]))
    sys.exit(0)
if "-pl" in a:
    if os.path.exists(p + ".deny"):
        print("Changing power management limit is not supported in current scope for GPU 00000000:01:00.0.")
        print("Insufficient Permissions", file=sys.stderr)
        sys.exit(4)
    c = st[int(a[a.index("-i") + 1])]
    w = float(a[a.index("-pl") + 1])
    if not float(c["min"]) <= w <= float(c["max"]):
        print("Provided power limit is not a valid value", file=sys.stderr)
        sys.exit(2)
    c["limit"] = w
    json.dump(st, open(p, "w"))
    print("Power limit set")
    sys.exit(0)
sys.exit(1)
'''
with open(os.path.join(BIN, "fake_smi.py"), "w", encoding="utf-8") as fh:
    fh.write(FAKE)
if WIN:
    with open(os.path.join(BIN, "nvidia-smi.cmd"), "w") as fh:
        fh.write(f'@"{sys.executable}" "{os.path.join(BIN, "fake_smi.py")}" %*\n')
else:
    sm = os.path.join(BIN, "nvidia-smi")
    with open(sm, "w") as fh:
        fh.write(f'#!/bin/sh\nexec "{sys.executable}" "{os.path.join(BIN, "fake_smi.py")}" "$@"\n')
    os.chmod(sm, 0o700)
os.environ["FAKE_SMI_STATE"] = SMI_STATE
PATH0 = os.environ.get("PATH", "")


def smi(cards):
    json.dump(cards, open(SMI_STATE, "w"))
    os.environ["PATH"] = BIN + os.pathsep + PATH0


def no_smi():
    os.environ["PATH"] = os.pathsep.join(p for p in PATH0.split(os.pathsep) if not os.path.isfile(os.path.join(p, "nvidia-smi")))


# ---- 假 AMD sysfs
SYS = os.path.join(TMP, "drm")


def amd(cap_w=300, mx=450, mn=100, dflt=300):
    h = os.path.join(SYS, "card1", "device", "hwmon", "hwmon3")
    os.makedirs(h, exist_ok=True)
    open(os.path.join(SYS, "card1", "device", "vendor"), "w").write("0x1002\n")
    open(os.path.join(SYS, "card1", "device", "product_name"), "w").write("Radeon PRO W7900\n")
    for k, v in (("power1_cap", cap_w), ("power1_cap_max", mx), ("power1_cap_min", mn), ("power1_cap_default", dflt)):
        open(os.path.join(h, k), "w").write(f"{int(v * 1_000_000)}\n")
    return os.path.join(h, "power1_cap")


NV = [{"name": "RTX 6000 Ada", "min": 150.0, "max": 300.0, "default": 300.0, "limit": 300.0},
      {"name": "Jetson-like", "min": "[N/A]", "max": "[N/A]", "default": "[N/A]", "limit": "[N/A]"}]

# ---- 一、查詢
smi([dict(c) for c in NV])
G.SYSFS = SYS
G.OS = "linux"
cap = amd()
info = G.cards()
ids = [c["id"] for c in info["cards"]]
check("查詢：NVIDIA兩張、AMD獨立顯示卡一張", info["supported"] and ids == ["nvidia:0", "nvidia:1", "amd:card1"], info)
check("  NVIDIA讀出範圍與原廠預設", info["cards"][0]["min"] == 150 and info["cards"][0]["max"] == 300
      and info["cards"][0]["default"] == 300, info["cards"][0])
check("  沒有可設定上限的卡（[N/A]）附原因", "沒有提供可設定的功耗上限" in (info["cards"][1].get("why") or ""), info["cards"][1])
check("  AMD讀出範圍（微瓦換成瓦）", info["cards"][2]["min"] == 100 and info["cards"][2]["max"] == 450, info["cards"][2])
no_smi()
G.SYSFS = os.path.join(TMP, "none")
check("什麼都沒有：照實說不支援", G.cards()["supported"] is False and "沒有可設定功耗上限的顯示卡" in G.cards()["why"])
G.OS = "darwin"
check("  Mac：說明是Mac的顯示晶片", "Mac" in G.cards()["why"])
G.OS = "linux"
smi([NV[1]])
check("  只有[N/A]的卡：不支援並說原因", G.cards()["supported"] is False and "沒有提供" in G.cards()["why"])

# ---- 二、預檢
smi([dict(c) for c in NV])
G.SYSFS = SYS
n, msg = G.check(250)
check("預檢：250瓦兩張卡都在範圍內", n == 2 and "2／2" in msg, (n, msg))
n, msg = G.check(400)
check("  400瓦只有AMD那張放得下", n == 1, (n, msg))
n, msg = G.check(50)
check("  50瓦全部超出：講出每張卡的範圍", n == 0 and "150～300" in msg and "100～450" in msg, msg)

# ---- 三、套用
r = G.apply(250)
nv = json.load(open(SMI_STATE))
check("套用250瓦：兩張都設好、讀回實際值", r["state"] == "ok" and nv[0]["limit"] == 250
      and open(cap).read().strip() == "250000000" and [c["limit"] for c in r["cards"]] == [250, 250], r)
check("  沒有可設定上限的卡不碰也不列進結果", len(r["cards"]) == 2)
r = G.apply(400)
check("超出其中一張的範圍：只改另一張，算部分完成", r["state"] == "partial" and "超出" in r["cards"][0]["why"]
      and r["cards"][0]["limit"] == 250 and r["cards"][1]["limit"] == 400, r)
r = G.apply(None)
check("清空：還原成每張卡的原廠預設", r["state"] == "ok" and json.load(open(SMI_STATE))[0]["limit"] == 300
      and open(cap).read().strip() == "300000000", r)
open(SMI_STATE + ".deny", "w").close()
G.SYSFS = os.path.join(TMP, "none")
r = G.apply(200)
os.remove(SMI_STATE + ".deny")
check("nvidia-smi 拒絕（沒權限）：失敗並附原因、上限沒變", r["state"] == "failed" and "設定失敗" in r["cards"][0]["why"]
      and r["cards"][0]["limit"] == 300, r)
G.SYSFS = SYS
for bad in (True, "250", 10, 5000, 250.5):
    r = G.apply(bad)
    check(f"  瓦數不對（{bad!r}）：不碰任何卡", r["state"] == "failed" and "整數" in r["why"], r)

# ---- 四、root 讀要求檔
if not WIN:
    sdir = os.path.join(TMP, "status")
    req = os.path.join(TMP, "req.json")
    json.dump({"watts": 220, "id": "r1"}, open(req, "w"))
    rc = G.serve(req, sdir)
    s = G.load_status(sdir)
    check("serve：照要求設定、結果帶要求編號", rc == 0 and s["id"] == "r1" and s["state"] == "ok"
          and json.load(open(SMI_STATE))[0]["limit"] == 220, s)
    check("  狀態檔別人改不了", not os.stat(os.path.join(sdir, "status.json")).st_mode & 0o022)
    smi([dict(c) for c in NV])
    G.serve(req, sdir)
    check("  同一筆已有結果：不重做", json.load(open(SMI_STATE))[0]["limit"] == 300)
    link = os.path.join(TMP, "link.json")
    os.symlink(req, link)
    try:
        G.read_request(link)
        check("  要求檔是符號連結：拒絕", False)
    except (OSError, ValueError):
        check("  要求檔是符號連結：拒絕", True)
    for body, why in (({"watts": "250", "id": "r2"}, "瓦數是字串"), ({"watts": 250, "id": "../x"}, "編號不對"), ([1], "不是物件")):
        json.dump(body, open(req, "w"))
        try:
            G.read_request(req)
            check(f"  要求檔內容不對（{why}）：拒絕", False)
        except ValueError:
            check(f"  要求檔內容不對（{why}）：拒絕", True)

# ---- 五、代理
import xconsole_agent as A  # noqa: E402


class Mod:
    calls = []
    status = None

    @staticmethod
    def apply(w):
        Mod.calls.append(w)
        return {"state": "ok", "want": w, "cards": [{"name": "RTX", "limit": w or 300, "min": 150, "max": 300, "default": 300}],
                "at": int(time.time())}

    @staticmethod
    def check(w):
        return 1, f"1／1 張卡設成 {w} 瓦"

    @staticmethod
    def load_status(_):
        return Mod.status


def group(limit):
    st = A.group_state()
    st.update(group_id="a" * 8, version=1, applied=1, active={"gpu_power_limit": limit} if limit != "none" else None)
    A.save_json(A.GROUP_FILE, st)


real_pm, real_os, real_reg = A.power_module, A.OS, A.registry
A.DESKTOP_AGENT = True
check("代理：個人版沒有權限", "個人版" in A.power_module()[1])
A.DESKTOP_AGENT = False
A.OS = "darwin"
check("  Mac不支援", "Mac" in A.power_module()[1])
A.OS = "linux"
A.registry = lambda: {"machine": {"memory_model": "unified_split"}}
check("  統一記憶體（AMD APU、Jetson、DGX Spark）不支援", "統一記憶體" in A.power_module()[1])
A.registry = lambda: {"machine": {"memory_model": "discrete"}}
fake_helper = os.path.join(TMP, "gpu_power_not_root.py")
open(fake_helper, "w").write("x = 1\n")
A.POWER_ROOT_HELPER = fake_helper
if not WIN and os.geteuid() != 0:
    check("  元件不是 root 擁有：不使用", "不是 root 擁有" in A.power_module()[1], A.power_module())
A.POWER_ROOT_HELPER = os.path.join(TMP, "missing.py")
check("  沒裝元件（舊版安裝程式）：說要重裝", "重裝" in A.power_module()[1])
A.registry = real_reg

A.power_module = lambda: (Mod, None)
A.OS = "windows"
group(250)
A.power_sync()
check("Windows：代理直接設定", Mod.calls == [250] and A.power_public()["state"] == "ok", (Mod.calls, A.power_public()))
A.power_sync()
check("  同一個瓦數：不重設", Mod.calls == [250])
A.GROUP_BOOT = "next-boot"
A.power_sync()
check("  代理重新啟動（開機後上限回到原廠值）：重設", Mod.calls == [250, 250])
group(None)
A.power_sync()
check("  欄位清空：還原原廠預設", Mod.calls == [250, 250, None])
A.power_sync()
group("none")
A.power_sync()
check("  還原過或沒在群組裡：不再動", Mod.calls == [250, 250, None])
os.remove(A.POWER_FILE)
A.power_sync()
check("  從沒設過的機器：不動", Mod.calls == [250, 250, None] and A.power_public() is None)

A.OS = "linux"
Mod.calls.clear()
group(200)
A.power_sync()
rq = json.load(open(A.POWER_REQUEST))
check("Linux：寫要求檔（只有瓦數與編號）、不自己設", Mod.calls == [] and rq["watts"] == 200 and A.power_public()["state"] == "pending",
      (rq, A.power_public()))
A.power_sync()
check("  root 還沒回：維持設定中", A.power_public()["state"] == "pending")
Mod.status = {"id": rq["id"], "state": "partial", "want": 200, "at": 1,
              "cards": [{"name": "RTX", "limit": 300, "why": "超出這張卡允許的 250～300 瓦，沒改"}]}
A.power_sync()
pub = A.power_public()
check("  root 回結果：記下每張卡的實際值與原因", pub["state"] == "partial" and pub["cards"][0]["why"].startswith("超出"), pub)
group(180)
A.power_sync()
cur = A.load_json(A.POWER_FILE, {})
cur["asked"] = time.time() - A.POWER_WAIT - 1
A.save_json(A.POWER_FILE, cur)
A.power_sync()
check("  root 等太久沒回：算失敗並說可能是 path 單元沒在執行", A.power_public()["state"] == "failed"
      and "path" in A.power_public()["why"], A.power_public())

A.power_module = lambda: (None, "這台是統一記憶體的機器（AMD APU、Jetson、DGX Spark），沒有可設定的顯卡功耗上限")
group(150)
A.power_sync()
check("不支援的機器：照實回報，不假裝有效", A.power_public()["state"] == "unsupported" and "統一記憶體" in A.power_public()["why"])
check("  群組狀態帶出功耗結果", A.group_public()["power"]["state"] == "unsupported")
A.power_module, A.OS = real_pm, real_os

import groups  # noqa: E402

g = {"id": "a" * 8, "version": 3}
base = {"group_id": "a" * 8, "version": 3, "prepared": 3, "applied": 3, "phase": "done"}


def note(power):
    return groups.member_status(g, True, {"state": {**base, "power": power}})["detail"]


check("主控台：就緒的說明帶出設好的瓦數", note({"want": 250, "state": "ok", "cards": [{"limit": 250}]}) == "已套用 v3；顯卡功耗上限 250 瓦")
check("  不支援照實寫", "不支援：這台是統一記憶體" in note({"want": 250, "state": "unsupported", "why": "這台是統一記憶體的機器"}))
check("  部分完成寫出原因", "沒有全部設好：超出" in note({"want": 400, "state": "partial", "cards": [{"why": "超出這張卡允許的範圍"}]}))
check("  設定中", note({"want": 250, "state": "pending"}).endswith("設定中"))
check("  還原原廠預設", note({"want": None, "state": "ok", "cards": [{"limit": 300}]}) == "已套用 v3")
check("  沒設：不多寫", note(None) == "已套用 v3")


def brief(power, gid="a" * 8):
    return groups.member_status(g, True, {"state": {**base, "group_id": gid, "power": power}})["power"]


check("給企業版的數字：瓦數、狀態、張數、沒設好幾張、原廠上限合計",
      brief({"want": 250, "state": "partial", "cards": [{"default": 450, "limit": 250}, {"default": 575.0, "why": "超出"}]})
      == {"want": 250, "state": "partial", "cards": 2, "bad": 1, "default_w": 1025})
check("  不支援：沒有卡、沒有原廠值", brief({"want": 250, "state": "unsupported", "why": "統一記憶體"})
      == {"want": 250, "state": "unsupported", "cards": 0, "bad": 0, "default_w": None})
check("  代理回的格式不對：不照抄", brief({"want": "250", "state": "<x>", "cards": ["x", {"default": True}]})
      == {"want": None, "state": None, "cards": 1, "bad": 0, "default_w": None})
check("  沒設過、或還在別的群組：None", brief(None) is None and brief({"want": 250, "state": "ok"}, gid="b" * 8) is None)

print("\n全部通過" if not FAILS else f"\n有 {len(FAILS)} 項失敗")
sys.exit(1 if FAILS else 0)
