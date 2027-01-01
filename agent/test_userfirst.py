#!/usr/bin/env python3
"""工作站准入（清單 #16）：群組的「保留給使用者的記憶體」加在底線上；使用者優先：使用者自己的程式把可用記憶體壓到
底線以下，先卸載最大的那顆模型並留下說明。驗：底線加上保留、准入照新底線擋、瞬間尖峰不卸、連續低於底線才卸、
一次只卸一顆（最大的）、群組選「不動」不卸、沒加入群組的機器不卸、群組設定的選項檢查。
卸載後自動開回來：記憶體穩定夠久才開、放不下就再等、人手動停與管理者停用的不開、不在准用清單的不開、
開回來不久又被卸載時等待加倍、起不來就停止重試並說明。
跑法：python3 agent/test_userfirst.py（只用標準函式庫＋代理本身）
"""
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["XCONSOLE_HOME"] = tempfile.mkdtemp(prefix="xc-userfirst-")
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "console"))
import groups  # noqa: E402
import xconsole_agent as A  # noqa: E402

OK = True


def case(name, good, detail=""):
    global OK
    OK &= bool(good)
    print(f"[{'通過' if good else '失敗'}] {name}" + (f"（{detail}）" if detail != "" and not good else ""))


GS = {"group_id": "", "settings": None, "active": None}
A.group_state = lambda: GS
A.ram_pool = lambda: {"total_gib": 64.0, "free_gib": 30.0}
M = {"memory_model": "discrete"}
base = A.floors(M)["ram"]
GS.update(group_id="abcdef12", settings={"reserve_user_gib": 8})
case("群組的保留記憶體加在系統記憶體的底線上", A.floors(M)["ram"] == round(base + 8, 1), (base, A.floors(M)["ram"]))
GS.update(settings={"reserve_user_gib": None})
case("  沒設就照原本的底線", A.floors(M)["ram"] == base)

slots = [{"id": "small", "unit": "u-small", "est_ram_gib": 2, "est_vram_gib": 4, "model": "小"},
         {"id": "big", "unit": "u-big", "est_ram_gib": 6, "est_vram_gib": 20, "model": "大"},
         {"id": "empty", "unit": None}]
reg = {"machine": M, "slots": slots}
A._alive = lambda sl: bool(sl.get("unit"))
stopped = []
GS.update(group_id="abcdef12", settings={"reserve_user_gib": 4}, active={"user_first": "unload", "reserve_user_gib": 4})
line = A.floors(M)["ram"]
hits = {}
for _ in range(A.USER_FIRST_HITS - 1):
    A.user_first_check(reg, line - 1, hits, stop=stopped.append)
A.user_first_check(reg, line + 5, hits, stop=stopped.append)
for _ in range(A.USER_FIRST_HITS - 1):
    A.user_first_check(reg, line - 1, hits, stop=stopped.append)
case("瞬間尖峰（沒有連續低於底線）不卸載", stopped == [])
got = A.user_first_check(reg, line - 1, hits, stop=stopped.append)
case("連續低於底線：先卸載最大的那顆、一次只卸一顆", got == ["big"] and stopped == ["u-big"], (got, stopped))
note = A.watchdog_notes().get("big") or {}
case("  留下說明：剩多少、底線多少、會自動開回來、也能按啟動", note.get("user_first") and "自動開回來" in note.get("message", "") and "啟動" in note.get("message", "")
     and note.get("line") == round(line, 1), note)
case("  只是卸載，沒有取消開機自啟", note.get("disabled") is False)
GS.update(active={"user_first": "keep"})
stopped.clear()
for _ in range(A.USER_FIRST_HITS * 2):
    A.user_first_check(reg, 0.5, hits, stop=stopped.append)
case("群組選「不動」：不卸載", stopped == [])
GS.update(group_id="", active=None)
for _ in range(A.USER_FIRST_HITS * 2):
    A.user_first_check(reg, 0.5, hits, stop=stopped.append)
case("沒加入群組的機器（個人桌面版）：不卸載", stopped == [])

case("群組設定：預設先卸載", groups.check({})["user_first"] == "unload")
try:
    groups.check({"user_first": "kill"})
    bad = False
except ValueError:
    bad = True
case("  只收「先卸載」或「不動」", bad and groups.check({"user_first": "keep"})["user_first"] == "keep")

# ---- 卸載後自動開回來
RUN, CALLS, CODE = set(), [], {"v": 200}
A._alive = lambda sl: sl.get("unit") in RUN


def start(sid, action):
    CALLS.append((sid, action))
    return CODE["v"], {}


def unload(sid, **more):
    notes = A.watchdog_notes()
    notes[sid] = {"at": 100, "user_first": True, "resume": True, "wait": A.RESUME_STEADY, "message": "x", **more}
    A.save_json(A.WATCHDOG_FILE, notes)


def reset(code=200):
    A.save_json(A.WATCHDOG_FILE, {})
    CALLS.clear()
    RUN.clear()
    A._RESUMED.clear()
    CODE["v"] = code


W = A.RESUME_STEADY
resume = lambda waits, now, free=line + 5: A.user_first_resume(reg, free, waits, start=start, now=now)  # noqa: E731
reset()
unload("big")
w = {}
got = [resume(w, 0), resume(w, W - 1)]
case("自動開回來：記憶體剛回來還不開", got == [None, None] and CALLS == [], (got, CALLS))
resume(w, W - 1, free=line - 1)
got = resume(w, W + 10)
case("  中途又跌破底線：重新計時", got is None and CALLS == [], CALLS)
got = resume(w, W * 2 + 10)
case("  穩定夠久：走一般的啟動流程開回來，說明清掉", got == "big" and CALLS == [("big", "start")] and not A.watchdog_notes(), (got, CALLS))

reset(409)
unload("big")
w = {}
for t in range(0, W * 3, 5):
    resume(w, t)
case("放不下：說明留著、隔一段時間才再試，不是每次都試", len(CALLS) == 2 and A.watchdog_notes()["big"]["resume"] is True, CALLS)

reset(500)
unload("big")
w = {}
for t in range(0, W * 4, 5):
    resume(w, t)
case("服務起不來：只試一次，說明改成請人按啟動", len(CALLS) == 1 and A.watchdog_notes()["big"]["resume"] is False
     and "啟動" in A.watchdog_notes()["big"]["message"], CALLS)

reset()
unload("big", at=200)
unload("small", at=100)
w = {}
resume(w, 0)
got = [resume(w, W), resume(w, W + 5), resume(w, W * 2 + 5)]
case("兩顆都被卸載：先開先卸的，另一顆重新等", got == ["small", None, "big"], got)

reset()
unload("big")
RUN.add("u-big")
case("已經有人開起來：不再開、說明清掉", resume({}, 0) is None and not A.watchdog_notes() and CALLS == [])
reset()
unload("gone")
case("欄位已移除：說明清掉", resume({}, 0) is None and not A.watchdog_notes())
reset()
unload("big", resume=False)
w = {}
case("看門狗因為模型太大停掉的（沒有標記）不自動開", [resume(w, 0), resume(w, W * 9)] == [None, None] and CALLS == [])

reset()
GS.update(group_id="abcdef12", settings={"reserve_user_gib": 4}, active={"user_first": "unload", "reserve_user_gib": 4})
RUN.add("u-big")


def squeeze():
    h = {}
    for _ in range(A.USER_FIRST_HITS):
        A.user_first_check(reg, line - 1, h, stop=lambda unit: None)
    return A.watchdog_notes()["big"]["wait"]


waits_got = [squeeze()]
for _ in range(7):
    A._RESUMED["big"] = (A.time.monotonic(), waits_got[-1])
    waits_got.append(squeeze())
case("開回來不久又被卸載：等待時間加倍，有上限", waits_got[:3] == [W, W * 2, W * 4] and waits_got[-1] == A.RESUME_STEADY_MAX, waits_got)
A._RESUMED["big"] = (A.time.monotonic() - A.RESUME_SOON - 1, 960)
case("  隔很久才又被卸載：等待時間回到原本", squeeze() == W)

reset()
VERBS = []
A.registry = lambda: reg
A.sysctl = lambda unit, verb, timeout=0: (VERBS.append((unit, verb)), (0, "", ""))[1]
unload("big")
unload("small")
code, _ = A.do_control("big", "stop")
case("人按停止：那一顆不再自動開，另一顆不受影響", code == 200 and set(A.watchdog_notes()) == {"small"}, A.watchdog_notes())
A._stop_everything()
case("管理者停用這台：全部不再自動開", not A.watchdog_notes())
unload("big")
A.scan_gguf = lambda: ([], [{"path": "/m/big.gguf", "name": "big"}], None)
A._slot_model_path = lambda sl: "/m/big.gguf"
A._group_slots = lambda r: r["slots"][:2]
A._group_match = lambda spec, m: False
A._gstep = lambda st, t: None
A._group_enforce_allowlist({}, {"allowed_models": ["別顆"]}, set())
case("卸載期間被移出准用清單：不再自動開", not A.watchdog_notes())

print("\n全部通過" if OK else "\n有項目失敗")
sys.exit(0 if OK else 1)
