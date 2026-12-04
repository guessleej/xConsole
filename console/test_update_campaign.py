#!/usr/bin/env python3
"""分批更新（清單 #30）：主控台這一側。不連外、不碰正式環境：各台代理用記憶體裡的模擬取代 call_node。

一、佇列：開一批、同一台被新的一批取代、取消、重試失敗的、主控台重開把送到一半的改回待送。
二、時段：沒設、同一天、跨午夜。
三、排程：先導那幾台全部成功才做其餘、同時台數上限、失敗整批停下其餘不動、修好按重試接著做、
    主動連回的機器離線就等、已經是這一版不重送、太舊的代理略過、時段外不送、主控台隨附的代理換版就停、
    持續模式（還原卡把版本還原回去就重做）、退回上一版（沒有上一版就略過）、
    桌面App（不支援略過、在等使用者就停在先導、管理者略過後繼續、做完）、全部寫稽核。
跑法：python3 test_update_campaign.py
"""
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["XCONSOLE_HOME"] = tempfile.mkdtemp(prefix="xc-updcamp-")
sys.path.insert(0, HERE)
from store import Store  # noqa: E402

OK = True


def check(name, cond, detail=""):
    global OK
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"：{detail}" if detail != "" and not cond else ""))
    OK = OK and bool(cond)


# ---- 一、佇列
S = Store(os.path.join(tempfile.mkdtemp(prefix="xc-updq-"), "t.db"))
a = S.upd_create("agent", "f" * 64, {"canary": 1}, "admin", [("n1", "一號"), ("n2", "二號"), ("n3", "三號")], 1)
c = S.upd_get(a)
check("開一批：前 N 台是先導，其餘第二波", [s["wave"] for s in c["steps"]] == [0, 1, 1] and c["state"] == "running")
b = S.upd_create("app", "2026.12.1", {}, "admin", [("n2", "二號")], 0)
check("同一台排進新的一批：舊批那一步改成被取代", S.upd_get(a)["steps"][1]["state"] == "superseded"
      and S.upd_get(b)["steps"][0]["state"] == "pending")
S.upd_step(a, "n1", state="sending")
S.upd_unstick()
check("主控台重開：送到一半的改回待送", S.upd_get(a)["steps"][0]["state"] == "pending")
S.upd_step(a, "n1", state="failed", error="x")
check("重試失敗的：改回待送、清掉錯誤", S.upd_retry_failed(a) == 1 and S.upd_get(a)["steps"][0]["error"] is None)
S.upd_step(a, "n3", state="sending")
check("取消：整批改成已取消", S.upd_cancel(a) and S.upd_get(a)["state"] == "canceled")
check("  送到一半的那台也標已取消，之後的結果不會蓋回來",
      S.upd_get(a)["steps"][2]["state"] == "canceled" and not S.upd_step(a, "n3", only_from=("sending",), state="done"))
check("  已結束的不能再取消", not S.upd_cancel(a))
try:
    S.upd_create("agent", "x", {}, "admin", [], 0)
    empty = False
except ValueError:
    empty = True
check("沒選到機器：不開", empty)

# ---- 二、時段
import xconsole_server as X  # noqa: E402


def at(hhmm):
    t = time.localtime()
    h, m = map(int, hhmm.split(":"))
    return time.mktime((t.tm_year, t.tm_mon, t.tm_mday, h, m, 0, 0, 0, -1))


check("時段：沒設就不限", X.in_window(None) and X.in_window({"start": "08:00", "end": "08:00"}))
check("時段：同一天 12:00～13:00", X.in_window({"start": "12:00", "end": "13:00"}, at("12:30"))
      and not X.in_window({"start": "12:00", "end": "13:00"}, at("13:00")))
w = {"start": "22:00", "end": "06:00"}
check("時段：跨午夜 22:00～06:00", X.in_window(w, at("23:10")) and X.in_window(w, at("05:59"))
      and not X.in_window(w, at("12:00")))

# ---- 三、排程（模擬各台代理）
X.UPD_VERIFY, X.UPD_POLL, X.UPD_APP_WATCH, X.UPD_APP_RESEND = 3, 0.05, 0.5, 0.3
BUNDLED = b"# xconsole-agent v2"
SHA_NEW = __import__("hashlib").sha256(BUNDLED).hexdigest()
X.updater.bundled_agent = lambda: (BUNDLED, SHA_NEW)
NODES = {}
CALLS = []


def node(nid, **kw):
    NODES[nid] = {"sha": "old" + nid, "bak": None, "up": True, "fail": None, "old_agent": False, "push": False,
                  "app": None, **kw}


def fake_call(nid, path, method="GET", body=None, timeout=40):
    n = NODES[nid]
    CALLS.append((nid, method, path, time.time()))
    if not n["up"]:
        return 502, {"error": f"連不上 {nid}", "offline": True}
    if n["old_agent"] and path.startswith("/self"):
        return 404, {"error": "找不到"}
    if path == "/self":
        return 200, {"sha256": n["sha"], "bak": n["bak"], "app": (n["app"] or {}).get("rows")}
    if path == "/self/update":
        if n["fail"]:
            return 400, {"error": n["fail"]}
        n["bak"], n["sha"] = n["sha"], body["sha256"]
        return 200, {"ok": True}
    if path == "/self/rollback":
        n["sha"], n["bak"] = n["bak"], n["sha"]
        return 200, {"sha256": n["sha"]}
    if path == "/self/app":
        app = n["app"]
        if app is None:
            return 200, {"supported": False, "why": "這台不是用大量部署安裝程式裝的"}
        if method == "POST":
            app["posts"] = app.get("posts", 0) + 1
            app["status"] = {"id": body["id"], "version": body["version"], "state": app["next"], "detail": app.get("why", "")}
            return 200, {"queued": True}
        return 200, {"supported": True, "status": app.get("status"), "installed": app.get("rows"), "busy": False}
    return 404, {"error": "找不到"}


X.call_node = fake_call
X.fleet = lambda: {"nodes": [{"id": k, "name": k, "group": "教室" if k.startswith("c") else "研發",
                              "link": "push" if v["push"] else None} for k, v in NODES.items()],
                   "groups": [{"name": "教室"}, {"name": "研發"}]}
X.LINK.online = lambda nid: NODES[nid]["up"]


def settle(cid, rounds=200):
    """一直叫排程直到這一批沒有正在送的。"""
    for _ in range(rounds):
        X.upd_tick()
        time.sleep(0.05)
        with X._UPD_LOCK:
            busy = any(k[0] == cid for k in X._UPD_BUSY)
        if not busy:
            X.upd_tick()
            with X._UPD_LOCK:
                if not any(k[0] == cid for k in X._UPD_BUSY):
                    return X.STORE.upd_get(cid)
    return X.STORE.upd_get(cid)


def states(c):
    return {s["node"]: s["state"] for s in c["steps"]}


for i in range(1, 6):
    node(f"c{i}")
code, c = X.upd_create({"kind": "agent", "scope": {"groups": ["教室"]}, "canary": 1, "parallel": 2}, "admin")
check("開一批（教室群組，先導 1 台、同時 2 台）", code == 200 and len(c["steps"]) == 5 and c["target"] == SHA_NEW, c)
cid = c["id"]
c = settle(cid)
ups = [x for x in CALLS if x[2] == "/self/update"]
c1_done = next(r["ts"] for r in X.STORE.audit_list(200) if r["action"] == "update.step" and r["target"] == "c1")
check("先送先導那一台，它完成之後才送其餘", ups[0][0] == "c1" and all(x[3] >= c1_done for x in ups[1:]), [x[0] for x in ups])
check("先導成功後才做其餘，全部換成新版", all(v == "done" for v in states(c).values()) and c["state"] == "done", states(c))
check("  每台的代理真的換了、留了上一版", all(NODES[f"c{i}"]["sha"] == SHA_NEW and NODES[f"c{i}"]["bak"] for i in range(1, 6)))
check("  同時台數沒有超過上限", max(sum(1 for x in CALLS if x[2] == "/self/update" and x[0] == n) for n in NODES) == 1)
aud = [r for r in X.STORE.audit_list(200) if str(r.get("action", "")).startswith("update.")]
check("  每台結果與整批完成都寫稽核", sum(1 for r in aud if r["action"] == "update.step") == 5
      and any(r["action"] == "update.finished" for r in aud), [r["action"] for r in aud])

# 先導失敗：整批停下，其餘不動；修好後重試接著做
for i in range(1, 4):
    node(f"r{i}")
NODES["r1"]["fail"] = "新版編譯不過，不更新"
code, c = X.upd_create({"kind": "agent", "scope": {"nodes": ["r1", "r2", "r3"]}, "canary": 1}, "admin")
cid = c["id"]
c = settle(cid)
check("先導失敗：整批停下，其餘沒有送", c["state"] == "stopped" and states(c) == {"r1": "failed", "r2": "pending", "r3": "pending"}
      and NODES["r2"]["sha"] == "oldr2", (c["state"], states(c)))
check("  停下的原因寫明哪一台、為什麼", "r1" in (c["note"] or "") and "編譯不過" in (c["note"] or ""), c["note"])
NODES["r1"]["fail"] = None
X.STORE.upd_retry_failed(cid)
X.STORE.upd_state(cid, "running", None, only_from=("stopped",))
c = settle(cid)
check("  修好按重試：接著做完", c["state"] == "done" and all(v == "done" for v in states(c).values()), states(c))

# 離線、已是新版、太舊的代理
node("p1", push=True, up=False)
node("p2", sha=SHA_NEW)
node("p3", old_agent=True)
code, c = X.upd_create({"kind": "agent", "scope": {"nodes": ["p1", "p2", "p3"]}, "canary": 0}, "admin")
cid = c["id"]
c = settle(cid)
check("主動連回的機器離線：留著等，不算失敗", states(c)["p1"] == "pending" and c["state"] == "running", states(c))
check("已經是這一版：直接完成、不重送", states(c)["p2"] == "done" and not any(x[:3] == ("p2", "POST", "/self/update") for x in CALLS))
check("代理太舊沒有 /self：略過並說明", states(c)["p3"] == "skipped")
NODES["p1"]["up"] = True
c = settle(cid)
check("  離線的那台連上後就做", states(c)["p1"] == "done" and c["state"] == "done", states(c))

# 時段外不送
node("w1")
code, c = X.upd_create({"kind": "agent", "scope": {"nodes": ["w1"]}, "canary": 0,
                        "window": {"start": time.strftime("%H:%M", time.localtime(time.time() + 7200)),
                                   "end": time.strftime("%H:%M", time.localtime(time.time() + 10800))}}, "admin")
X.upd_tick()
time.sleep(0.2)
check("時段外：一台都不送", states(X.STORE.upd_get(c["id"]))["w1"] == "pending" and NODES["w1"]["sha"] == "oldw1")
X.STORE.upd_cancel(c["id"])
code, bad = X.upd_create({"kind": "agent", "scope": {"nodes": ["w1"]}, "window": {"start": "25:00", "end": "06:00"}}, "admin")
check("時段格式不對：擋下", code == 400)

# 主控台隨附的代理換版：這一批不再送
node("v1")
code, c = X.upd_create({"kind": "agent", "scope": {"nodes": ["v1"]}, "canary": 0}, "admin")
X.updater.bundled_agent = lambda: (b"# xconsole-agent v3", "e" * 64)
c = settle(c["id"])
check("主控台隨附的代理換版：這一批停下、不送舊的那份", c["state"] == "stopped" and NODES["v1"]["sha"] == "oldv1", c["note"])
X.updater.bundled_agent = lambda: (BUNDLED, SHA_NEW)

# 持續模式：還原卡把版本還原回去就重做
node("k1")
code, c = X.upd_create({"kind": "agent", "scope": {"nodes": ["k1"]}, "canary": 0, "keep": True}, "admin")
cid = c["id"]
c = settle(cid)
check("持續模式：做完之後保持在「持續」", c["state"] == "keeping")
NODES["k1"]["sha"] = "oldk1"
with X.STORE.lock:
    X.STORE.db.execute("UPDATE update_campaigns SET checked=0 WHERE id=?", (cid,))
c = settle(cid)
check("  重開機版本被還原：再換一次，又回到持續", c["state"] == "keeping" and NODES["k1"]["sha"] == SHA_NEW, (c["state"], c["note"]))

# 退回上一版
node("b1", bak="prevb1")
node("b2")
code, c = X.upd_create({"kind": "rollback", "scope": {"nodes": ["b1", "b2"]}, "canary": 0, "keep": True}, "admin")
c = settle(c["id"])
check("退回上一版：有上一版的退回、沒有的略過", NODES["b1"]["sha"] == "prevb1" and states(c) == {"b1": "done", "b2": "skipped"}, states(c))
check("  退回不收持續模式", c["opts"]["keep"] is False and c["state"] == "done")

# 桌面App
node("a1", app={"next": "waiting", "why": "這台的使用者正開著 xConsole，關掉後就會換上新版", "rows": [{"version": "2026.11.19"}]})
node("a2", app={"next": "done", "rows": [{"version": "2026.11.19"}]})
node("a3")
code, c = X.upd_create({"kind": "app", "version": "2026.12.1", "scope": {"nodes": ["a1", "a2", "a3"]}, "canary": 1}, "admin")
cid = c["id"]
c = settle(cid)
check("桌面App：先導那台在等使用者關App，其餘先不做", states(c)["a1"] == "waiting" and states(c)["a2"] == "pending"
      and "關掉後" in (c["steps"][0]["detail"] or ""), states(c))
time.sleep(0.4)
c = settle(cid)
check("  隔一段時間再請一次（不算失敗）", NODES["a1"]["app"]["posts"] >= 2 and c["state"] == "running")
X.STORE.upd_step(cid, "a1", only_from=("waiting",), state="skipped", detail="管理者略過")
c = settle(cid)
check("  管理者略過那台後接著做：做完的完成、不支援的略過並說明", states(c) == {"a1": "skipped", "a2": "done", "a3": "skipped"}
      and "大量部署" in (c["steps"][2]["detail"] or "") and c["state"] == "done", states(c))
code, bad = X.upd_create({"kind": "app", "version": "12.1", "scope": {"nodes": ["a2"]}}, "admin")
check("桌面App的版本號格式不對：擋下", code == 400)
code, bad = X.upd_create({"kind": "format-c", "scope": {"all": True}}, "admin")
check("不支援的種類：擋下", code == 400)
code, bad = X.upd_create({"kind": "agent", "scope": {"groups": ["沒有這個群組"]}}, "admin")
check("範圍裡沒有機器：擋下", code == 400)

UPD_PATHS = [("GET", "/api/update/campaigns"), ("POST", "/api/update/campaigns"),
             ("POST", "/api/update/campaigns/0123456789ab/cancel"), ("POST", "/api/update/campaigns/0123456789ab/skip/n1")]
check("分批更新只限管理員：維運、檢視、使用者都不能看也不能排",
      not any(X.user_may(m, p, r) for r in ("operator", "viewer", "user") for m, p in UPD_PATHS))

print("全部通過" if OK else "有失敗")
sys.exit(0 if OK else 1)
