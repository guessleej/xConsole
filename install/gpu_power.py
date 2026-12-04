#!/usr/bin/env python3
"""顯示卡功耗上限（工作站清單 #29）：查每張卡允許的範圍、設定上限、讀回實際值、還原成原廠預設。

NVIDIA用 nvidia-smi（查詢任何人都可以，設定要 root／系統管理員）；AMD獨立顯示卡寫 hwmon 的 power1_cap（要 root）。
AMD APU、Jetson、DGX Spark、Apple Silicon 沒有可設定的上限，照實回「這台不支援」。

Linux：代理是一般權限的專用帳號。安裝程式另外放一份 root 擁有的這支，systemd path 單元看到代理寫的要求檔
就以 root 跑一次（--serve），結果寫進只有 root 與代理群組讀得到的狀態資料夾。
Windows：代理本身以 SYSTEM 執行，直接呼叫 apply()。
只用標準函式庫。
"""
import argparse
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

OS = "windows" if os.name == "nt" else ("darwin" if sys.platform == "darwin" else "linux")
ID_RX = re.compile(r"[\w.-]{1,64}")
WATTS_MIN, WATTS_MAX = 30, 3000
NV_FIELDS = "index,name,power.min_limit,power.max_limit,power.default_limit,power.limit"
SYSFS = "/sys/class/drm"


def _num(x):
    try:
        return round(float(x), 1)
    except (TypeError, ValueError):
        return None


def _sh(cmd, timeout=30):
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                           check=False)
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except (OSError, subprocess.TimeoutExpired) as ex:
        return 1, "", str(ex)


def nvidia_cards(smi=None):
    smi = smi or shutil.which("nvidia-smi")
    if not smi:
        return []
    rc, out, _ = _sh([smi, f"--query-gpu={NV_FIELDS}", "--format=csv,noheader,nounits"])
    if rc != 0:
        return []
    cards = []
    for line in out.splitlines():
        f = [x.strip() for x in line.split(",")]
        if len(f) < 6:
            continue
        c = {"id": f"nvidia:{f[0]}", "index": f[0], "name": f[1], "kind": "nvidia", "min": _num(f[2]), "max": _num(f[3]),
             "default": _num(f[4]), "limit": _num(f[5])}
        if None in (c["min"], c["max"], c["default"]):
            c["why"] = "這張卡沒有提供可設定的功耗上限（筆電、Jetson、DGX Spark常見）"
        cards.append(c)
    return cards


def amd_cards(base=None):
    base = base or SYSFS
    if OS != "linux" or not os.path.isdir(base):
        return []
    cards = []
    for card in sorted(os.listdir(base)):
        if not re.fullmatch(r"card\d+", card):
            continue
        dev = os.path.join(base, card, "device")
        if _read(os.path.join(dev, "vendor")) != "0x1002":
            continue
        hw = os.path.join(dev, "hwmon")
        for h in sorted(os.listdir(hw)) if os.path.isdir(hw) else []:
            p = os.path.join(hw, h)
            cap, mx = _uw(os.path.join(p, "power1_cap")), _uw(os.path.join(p, "power1_cap_max"))
            if cap is None or not mx:
                continue
            dflt = _uw(os.path.join(p, "power1_cap_default"))
            cards.append({"id": f"amd:{card}", "name": _read(os.path.join(dev, "product_name")) or "AMD GPU", "kind": "amd",
                          "path": os.path.join(p, "power1_cap"), "min": _uw(os.path.join(p, "power1_cap_min")) or 0.0,
                          "max": mx, "default": dflt if dflt else mx, "limit": cap})
            break
    return cards


def _read(p):
    try:
        with open(p, encoding="utf-8") as fh:
            return fh.read().strip()
    except OSError:
        return None


def _uw(p):
    v = _read(p)
    return round(int(v) / 1_000_000, 1) if v and v.isdigit() else None


def cards():
    """回 {"supported", "why", "cards"}。cards 裡沒有 why 的才設得了。"""
    found = nvidia_cards() + amd_cards()
    ok = [c for c in found if not c.get("why")]
    if ok:
        return {"supported": True, "why": None, "cards": found}
    if found:
        return {"supported": False, "why": found[0]["why"], "cards": found}
    if OS == "darwin":
        why = "Mac的顯示晶片沒有可設定的功耗上限"
    else:
        why = "這台沒有可設定功耗上限的顯示卡（AMD APU、Intel內顯、沒有獨立顯示卡都是這樣）"
    return {"supported": False, "why": why, "cards": []}


def check(watts):
    """設定前先驗：回 (可以設的卡數, 給人看的說明)。watts 是 None 就是還原。"""
    info = cards()
    if not info["supported"]:
        return 0, info["why"]
    ok = [c for c in info["cards"] if not c.get("why")]
    if watts is None:
        return len(ok), "還原成每張卡的原廠預設"
    fit = [c for c in ok if c["min"] <= watts <= c["max"]]
    if not fit:
        rng = "、".join(f"{c['name']} {c['min']:g}～{c['max']:g} 瓦" for c in ok)
        return 0, f"{watts} 瓦超出這台每張卡允許的範圍（{rng}）"
    return len(fit), f"{len(fit)}／{len(ok)} 張卡設成 {watts} 瓦"


def _set(c, watts):
    if c["kind"] == "nvidia":
        rc, out, err = _sh([shutil.which("nvidia-smi") or "nvidia-smi", "-i", c["index"], "-pl", f"{watts:g}"])
        if rc != 0:
            raise OSError((err or out or f"nvidia-smi 回 {rc}").splitlines()[-1][:200])
        return
    fd = os.open(c["path"], os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        os.write(fd, str(int(watts * 1_000_000)).encode())
    finally:
        os.close(fd)


def apply(watts):
    """watts 是 None 就還原成原廠預設。回結果：state 是 ok／partial／failed／unsupported，每張卡附實際值或原因。"""
    if watts is not None and (isinstance(watts, bool) or not isinstance(watts, int) or not WATTS_MIN <= watts <= WATTS_MAX):
        return {"state": "failed", "want": watts, "why": f"功耗上限要是 {WATTS_MIN}～{WATTS_MAX} 的整數", "cards": [],
                "at": int(time.time())}
    info = cards()
    out = {"want": watts, "cards": [], "at": int(time.time())}
    if not info["supported"]:
        return {**out, "state": "unsupported", "why": info["why"]}
    done = 0
    todo = [c for c in info["cards"] if not c.get("why")]
    for c in todo:
        target = c["default"] if watts is None else watts
        row = {k: c[k] for k in ("id", "name", "min", "max", "default")}
        if not c["min"] <= target <= c["max"]:
            row.update(limit=c["limit"], why=f"超出這張卡允許的 {c['min']:g}～{c['max']:g} 瓦，沒改")
        else:
            try:
                _set(c, target)
                done += 1
            except OSError as ex:
                row["why"] = f"設定失敗：{ex}"
        out["cards"].append(row)
    now = {c["id"]: c["limit"] for c in cards()["cards"]}
    for row in out["cards"]:
        row.setdefault("limit", now.get(row["id"]))
    state = "ok" if done == len(todo) else ("partial" if done else "failed")
    return {**out, "state": state}


def save_status(status_dir, obj):
    os.makedirs(status_dir, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=status_dir, prefix=".status-")
    if hasattr(os, "fchown") and os.geteuid() == 0:
        os.fchown(fd, -1, os.stat(status_dir).st_gid)
    if hasattr(os, "fchmod"):
        os.fchmod(fd, stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False)
    os.replace(tmp, os.path.join(status_dir, "status.json"))


def load_status(status_dir):
    try:
        with open(os.path.join(status_dir, "status.json"), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def read_request(path):
    """root 讀代理寫的要求檔：不跟隨符號連結、只收一般小檔，內容只取瓦數與要求編號。"""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    try:
        st = os.fstat(fd)
        if not (st.st_mode & 0o170000 == 0o100000) or st.st_size > 4096:
            raise ValueError("要求檔不是一般的小檔")
        req = json.loads(os.read(fd, 4096) or b"{}")
    finally:
        os.close(fd)
    if not isinstance(req, dict) or not ID_RX.fullmatch(str(req.get("id") or "")):
        raise ValueError("要求檔內容不對")
    w = req.get("watts")
    if w is not None and (isinstance(w, bool) or not isinstance(w, int)):
        raise ValueError("瓦數要是整數")
    return w, req["id"]


def serve(request, status_dir):
    """root 模式：處理一次要求。同一時間只跑一個（鎖檔放在 root 擁有的狀態資料夾）。"""
    import fcntl
    os.makedirs(status_dir, mode=0o750, exist_ok=True)
    with open(os.path.join(status_dir, ".lock"), "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        err = None
        for _ in range(3):                 # 可能在代理寫到一半就被叫起來：讀不懂就等一下再讀
            try:
                watts, req_id = read_request(request)
                break
            except (OSError, ValueError) as ex:
                err = ex
                time.sleep(1)
        else:
            save_status(status_dir, {"id": None, "state": "failed", "why": f"讀不了要求檔：{err}", "at": int(time.time())})
            return 1
        if (load_status(status_dir) or {}).get("id") == req_id:
            return 0                       # 同一筆要求已經有結果：檔案只是被重新寫過
        res = apply(watts)
        save_status(status_dir, {**res, "id": req_id})
        return 0 if res["state"] in ("ok", "unsupported") else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--serve", metavar="要求檔", help="root 模式：讀代理寫的要求檔，處理一次")
    ap.add_argument("--status-dir")
    ap.add_argument("--apply", metavar="瓦數或default")
    a = ap.parse_args()
    if a.serve:
        if not a.status_dir:
            ap.error("--serve 要搭配 --status-dir")
        sys.exit(serve(a.serve, a.status_dir))
    if a.apply:
        res = apply(None if a.apply == "default" else int(a.apply))
        print(json.dumps(res, ensure_ascii=False))
        sys.exit(0 if res["state"] in ("ok", "unsupported") else 1)
    print(json.dumps(cards(), ensure_ascii=False))


if __name__ == "__main__":
    main()
