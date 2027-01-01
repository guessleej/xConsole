#!/usr/bin/env python3
"""存放區搬到別的磁碟的自我檢查（暫存資料夾真的搬一次，不連外）：
  1. 先算：搬哪些、多大、放不放得下；位置重疊、有東西、空間不夠、硬碟格式放不了都先講
  2. 搬：內容與時間一樣，捷徑與Python環境裡的位置改成新的，欄位設定與登錄檔一起改
  3. 中斷：暫停、當機、寫壞了都還是用舊位置，接著搬不用重來
  4. 搬的時候不准改存放區；搬到一半多出來或刪掉的檔，切換前補齊
  5. 改回舊位置；舊的由人按了才刪，另一邊沒有的檔留著
  6. 正在跑的模型：切換時停一下，再開回來
跑法：python3 test_store_move.py
"""
import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = os.path.realpath(tempfile.mkdtemp(prefix="xc-move-"))
os.environ["XCONSOLE_HOME"] = HOME
sys.path.insert(0, HERE)
import xconsole_agent as A  # noqa: E402

OK = True
POSIX = os.name != "nt"


def case(name, good, detail=""):
    global OK
    OK &= bool(good)
    print(f"[{'通過' if good else '失敗'}] {name}" + (f"（{detail}）" if detail != "" and not good else ""))


def put(path, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data if isinstance(data, bytes) else data.encode())


def read(path):
    with open(path, "rb") as fh:
        return fh.read()


def until(*phases, sec=30):
    end = time.time() + sec
    while time.time() < end:
        t = A._MOVE["thread"]
        if A.move_state()["phase"] in phases and not (t and t.is_alive()):
            return True
        time.sleep(0.02)
    return False


BASE, DISK = os.path.join(HOME, "models"), os.path.join(HOME, "disk2")
OLD, NEW = os.path.join(BASE, "gguf"), os.path.join(DISK, "models", "gguf")
MODEL = os.path.join(OLD, "acme--big", "big.gguf")
BODY = os.urandom(3 << 20)
put(MODEL, BODY)
put(os.path.join(BASE, "sd", "a.safetensors"), b"s" * 1000)
env = os.path.join(BASE, "voice", "env")
put(os.path.join(env, "python", "bin", "python3"), b"\x7fELF\0")
put(os.path.join(env, "venv", "pyvenv.cfg"), f"home = {env}/python/bin\n")
put(os.path.join(env, "venv", "bin", "pip"), f"#!{env}/venv/bin/python\nimport {BASE}x\n")
put(os.path.join(BASE, "mine", "notes.txt"), b"not ours")
if POSIX:
    os.symlink(os.path.join(env, "python", "bin", "python3"), os.path.join(env, "venv", "bin", "python"))
os.makedirs(DISK)
CFG = os.path.join(A.ENGINE_DIR, "s1.json")
os.makedirs(A.ENGINE_DIR, exist_ok=True)
A.save_json(CFG, {"exe": "/opt/llama-server", "model": MODEL, "args": ["--mmproj=" + MODEL], "port": 0})
reg = A.registry()
reg["slots"] = [{"id": "s1", "role": "對話", "unit": "xc-s1-llama.service", "config": CFG, "kind": "llama"}]
reg["load_sec"] = {MODEL: 3}
A.save_json(A.REGISTRY, reg)
CALLS, UP = [], {"xc-s1-llama.service"}


def sysctl(unit, verb, timeout=200):
    CALLS.append((verb, unit, os.path.normpath(A.gguf_root())))
    (UP.add if verb == "start" else UP.discard)(unit) if verb in ("start", "stop") else None
    return 0, "", ""


A.sysctl = sysctl
A.unit_active = lambda u: u in UP

# ---- 1. 先算
code, plan = A.move_check(NEW)
case("1. 先算給人看：存放區與旁邊的資料夾都列出來，別人的不列", code == 200 and plan["ok"]
     and [os.path.basename(r["from"]) for r in plan["rows"]] == ["gguf", "sd", "voice"] and plan["total_bytes"] > 3 << 20, plan)
case("   會停一下的模型先講", plan["stops"] == ["對話"], plan)
case("   只是算一算：不建任何東西", os.listdir(DISK) == [])
case("   沒選位置、相對路徑、系統目錄都不行", all(A.move_check(p)[0] == 400 for p in ("", "models/x", "/etc/models" if POSIX else os.path.join(os.environ["SystemRoot"], "models"))))
case("   跟現在的位置重疊不行", A.move_check(os.path.join(OLD, "inner"))[0] == 400 and A.move_check(OLD)[0] == 400)
put(os.path.join(DISK, "models", "sd", "other.bin"))
code, out = A.move_check(NEW)
case("   新位置已經有東西：不蓋掉", code == 409 and "已經有東西" in out["error"], out)
os.remove(os.path.join(DISK, "models", "sd", "other.bin"))
real_usage = A.shutil.disk_usage
A.shutil.disk_usage = lambda p: type(real_usage(p))(10, 9, 1)
code, out = A.move_check(NEW)
case("   放不下先講，也不讓人開始", not out["ok"] and "放不下" in out["error"] and A.move_start({"path": NEW})[0] == 409, out)
A.shutil.disk_usage = real_usage
real_fs = A.fs_type
if POSIX:
    A.fs_type = lambda p: "exfat"
    case("   有捷徑檔而硬碟格式放不了：先講", "格式" in (A.move_check(NEW)[1]["error"] or ""))
    A.fs_type = real_fs

# ---- 3. 中斷
real_file = A._move_file
slow = threading.Event()


def crawl(src, dst, tick):
    if src == MODEL and not slow.is_set():
        for _ in range(400):
            time.sleep(0.01)
            tick(1)
    return real_file(src, dst, tick)


A._move_file = crawl
code, out = A.move_start({"path": NEW, "by": "amy"})
case("3. 開始搬：馬上回，背景做", code == 202 and out["phase"] == "copying", out)
case("   搬的時候再開一次：不行", A.move_start({"path": NEW})[0] == 409)
case("4. 搬的時候不准改存放區", A.move_hold("/library/download") and A.move_hold("/library/delete") and A.move_hold("/voice/tts") and A.move_hold("/machine")
     and A.move_hold("/library/table") and A.move_hold("/strata/update") and A.move_hold("/mlx/download") and A.move_hold("/mlx/delete") and A.move_hold("/magnitude/install"))
case("   還能對話、啟動與停止模型、取消下載", not A.move_hold("/chat/s1") and not A.move_hold("/slot/s1/stop") and not A.move_hold("/library/download/0123abcd/cancel")
     and not A.move_hold("/voice/setup/cancel") and not A.move_hold("/voice/cancel") and not A.move_hold("/mlx/install/cancel"))
A.move_act("pause", {})
case("   暫停：停得下來，還是用舊位置", until("paused") and os.path.normpath(A.gguf_root()) == OLD, A.move_state())
case("   暫停時可以照常用存放區", A.move_hold("/library/download") is None)
slow.set()


def broken(src, dst, tick):
    if src == MODEL:
        raise A.MoveError("讀回來不一樣")
    return real_file(src, dst, tick)


A._move_file = broken
A.move_act("resume", {})
case("   寫壞了：停下來講原因，模型照舊", until("failed") and "不一樣" in A.move_state()["error"] and os.path.normpath(A.gguf_root()) == OLD, A.move_state())


def full(src, dst, tick):
    raise OSError(28, "No space left on device")


A._move_file = full
A.move_act("resume", {})
case("   硬碟滿了：講怎麼辦", until("failed") and "滿了" in A.move_state()["error"], A.move_state())

copied = []


def count(src, dst, tick):
    copied.append(os.path.basename(src))
    if src == MODEL and len(copied) == 1:
        put(os.path.join(OLD, "late", "late.gguf"), b"late")     # 搬到一半多出來的
    return real_file(src, dst, tick)


A._move_file = count
os.remove(os.path.join(BASE, "sd", "a.safetensors"))             # 搬過去之後才刪掉的
put(os.path.join(BASE, "sd", "b.safetensors"), b"b" * 10)
st = A.move_state()
put(os.path.join(st["rows"][1][1], "a.safetensors"), b"s" * 1000)
A._move_save(st, phase="copying")                                # 當成搬到一半斷電：重開時自己接著搬
CALLS.clear()
A._move_go()
case("   斷電重開：接著搬完並切換", until("switched") and A.gguf_root() == NEW, A.move_state())

# ---- 2. 內容
case("2. 內容一樣、時間一樣", read(os.path.join(NEW, "acme--big", "big.gguf")) == BODY
     and abs(os.path.getmtime(MODEL) - os.path.getmtime(os.path.join(NEW, "acme--big", "big.gguf"))) < 2)
case("   中途多出來的補齊、刪掉的不留", read(os.path.join(NEW, "late", "late.gguf")) == b"late" and os.listdir(os.path.join(DISK, "models", "sd")) == ["b.safetensors"],
     os.listdir(os.path.join(DISK, "models", "sd")))
nenv = os.path.join(DISK, "models", "voice", "env")
case("   Python環境裡的位置改成新的，名字相近的別處不動", read(os.path.join(nenv, "venv", "pyvenv.cfg")).decode() == f"home = {nenv}/python/bin\n"
     and read(os.path.join(nenv, "venv", "bin", "pip")).decode() == f"#!{nenv}/venv/bin/python\nimport {BASE}x\n")
if POSIX:
    case("   捷徑指到新位置", os.readlink(os.path.join(nenv, "venv", "bin", "python")) == os.path.join(nenv, "python", "bin", "python3"))
cfg = A.load_json(CFG, {})
NEWM = os.path.join(NEW, "acme--big", "big.gguf")
case("   欄位設定、參數與登錄檔一起改", cfg["model"] == NEWM and cfg["args"] == ["--mmproj=" + NEWM] and A.registry()["load_sec"] == {NEWM: 3}, cfg)
case("   沒有留下半成品", not [f for dp, _, fs in os.walk(DISK) for f in fs if f.endswith(A.MOVE_PART)])

# ---- 6. 正在跑的模型
case("6. 切換時停一下，改好位置才開回來", [(c[0], c[2]) for c in CALLS] == [("stop", OLD), ("start", NEW)] and "xc-s1-llama.service" in UP, CALLS)
case("   開回來的結果留著給人看", A.move_public()["restart"] == [{"name": "對話", "ok": True, "error": ""}], A.move_public())

A.EXT_MIN_BYTES, known = 1, A.known_model_dirs
A.known_model_dirs = lambda: [os.path.dirname(OLD)]
case("   剛搬走的舊位置不當成「發現新的模型資料夾」", A.model_dir_suggestions() == [], A.model_dir_suggestions())
A.known_model_dirs = known

# ---- 5. 改回去、刪舊的
case("5. 舊的還在，沒有人按就不刪", os.path.isfile(MODEL))
put(os.path.join(NEW, "fresh", "fresh.gguf"), b"f" * 50)
code, out = A.move_act("revert", {})
case("   搬過去之後有新的檔：改回去之前先講", code == 409 and out.get("extra") == 1, out)
A.move_act("revert", {"force": True})
case("   改回舊位置", until("reverted") and A.gguf_root() == OLD and A.load_json(CFG, {})["model"] == MODEL, A.move_state())
A.move_act("clean", {})
case("   刪掉新位置那一份；那邊才有的檔留著", until("done") and os.path.isfile(os.path.join(NEW, "fresh", "fresh.gguf")) and not os.path.exists(NEWM)
     and A.move_state()["kept"] == 1 and os.path.isfile(MODEL), A.move_state())
A.shutil.rmtree(os.path.join(DISK, "models"))
A.move_act("dismiss", {})
A.move_start({"path": NEW})
case("   再搬一次", until("switched"), A.move_state())
case("   只准切換後刪，亂按沒有事", A.move_act("resume", {})[0] == 409 and A.move_act("abandon", {})[0] == 409 and A.move_act("nope", {})[0] == 404)
machine = A.registry()
machine["machine"]["gguf_root"] = os.path.join(HOME, "third")
A.save_json(A.REGISTRY, machine)
case("   存放區後來又改過：不替人刪", A.move_act("clean", {})[0] == 409 and os.path.isfile(MODEL))
machine["machine"]["gguf_root"] = NEW
A.save_json(A.REGISTRY, machine)
os.rename(NEW, NEW + "-away")
code, out = A.move_act("clean", {})
case("   新位置的硬碟拔掉了：不准刪舊的，也不說刪好了", code == 409 and "接" in out["error"] and os.path.isfile(MODEL) and A.move_state()["phase"] == "switched", (code, out))
os.rename(NEW + "-away", NEW)
A.move_act("clean", {})
case("   刪掉舊的：只刪搬過的，別人的資料夾不動", until("done") and not os.path.exists(OLD) and os.path.isfile(os.path.join(BASE, "mine", "notes.txt"))
     and A.move_state()["freed_gib"] >= 0, A.move_state())
A.move_act("dismiss", {})

# 切換的最後一步才失敗：設定已經指到新位置，這時候不准把新位置刪掉
half, real_sync = os.path.join(HOME, "disk2b", "gguf"), A.store_sync
os.makedirs(os.path.dirname(half))


def sync_fails():
    raise OSError(5, "Input/output error")


A.store_sync = sync_fails
A.move_start({"path": half})
until("failed")
code, out = A.move_act("abandon", {})
case("   最後一步失敗：不准放棄，兩邊的檔都在", code == 409 and "接著搬" in out["error"] and os.path.isfile(NEWM)
     and os.path.isfile(os.path.join(half, "acme--big", "big.gguf")) and A.gguf_root() == half, (code, out))
A.store_sync = real_sync
A.move_act("resume", {})
case("   接著搬：做完最後一步", until("switched") and A.gguf_root() == half, A.move_state())
A.move_act("revert", {"force": True})
until("reverted")
A.move_act("clean", {})
until("done")
A.move_act("dismiss", {})

# 搬到一半放棄：新位置清乾淨
third = os.path.join(HOME, "disk3", "gguf")
os.makedirs(os.path.join(HOME, "disk3"))
A._move_file = broken
MODEL = NEWM
A.move_start({"path": third})
until("failed")
A.move_act("abandon", {})
case("   放棄：新位置清掉，模型照舊", A.move_state()["phase"] == "none" and not os.path.exists(third) and os.path.isfile(NEWM) and A.gguf_root() == NEW)

# ---- 網路端點
srv = A.ThreadingHTTPServer(("127.0.0.1", 0), A.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{srv.server_address[1]}"
TOK = A.TOKEN


def http(path, body=None, token=TOK):
    r = urllib.request.Request(URL + path, data=None if body is None else json.dumps(body).encode(),
                               headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(r, timeout=10) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


case("7. 沒有代理權杖：看不到也搬不動", http("/library/move", token="bad")[0] == 401 and http("/library/move", {"path": third}, token="bad")[0] == 401)
case("   有權杖：看得到進度，也能先算", http("/library/move")[1]["phase"] == "none" and http("/library/move/check", {"path": third})[1]["ok"])
srv.shutdown()
print("全部通過" if OK else "有項目失敗")
sys.exit(0 if OK else 1)
