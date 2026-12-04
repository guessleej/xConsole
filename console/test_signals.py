#!/usr/bin/env python3
"""使用者請求協助（清單 #23）：代理排著、主控台來收、標處理進度再寫回。
不連外：代理用本身的函式，主控台的 call_node 換成直接呼叫這些函式的模擬。

一、代理：文字清乾淨、同一人60秒一筆與一小時上限、只看得到自己的、進度只能往前、清除這台會一起清。
二、主控台：收進來不重複、游標、那台重裝後編號從頭算也收得到、範圍外的帳號看不到、
    標處理中與已處理會寫回那台、那台連不上由背景補送、移除機器一起刪、角色權限。
跑法：python3 test_signals.py
"""
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["XCONSOLE_HOME"] = tempfile.mkdtemp(prefix="xc-sig-")
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "agent"))
import xconsole_agent as A  # noqa: E402

OK = True


def check(name, cond, detail=""):
    global OK
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"：{detail}" if detail != "" and not cond else ""))
    OK = OK and bool(cond)


# ---- 一、代理
code, out = A.signal_send("stu1", {"text": "螢幕\n沒有\t畫面\x00 "})
check("送出求助：控制字元與換行壓成一行", code == 200 and out["item"]["text"] == "螢幕 沒有 畫面" and out["item"]["state"] == "sent", out)
code, out = A.signal_send("stu1", {"text": "再一次"})
check("  同一人60秒內再送：429並說要等多久", code == 429 and 0 < out["retry_after"] <= A.SIGNAL_GAP, out)
check("  別人不受影響", A.signal_send("stu2", {})[0] == 200)
check("  文字不是字串：400", A.signal_send("stu3", {"text": ["x"]})[0] == 400)
check("  最多200字", len(A.signal_send("stu4", {"text": "字" * 500})[1]["item"]["text"]) == A.SIGNAL_TEXT_MAX)
st = A._signals()
for i in range(A.SIGNAL_PER_HOUR):
    st["items"].append({"seq": 900 + i, "at": int(time.time()) - 600 - i * 70, "who": "stu5", "text": "", "state": "sent"})
A.save_json(A.SIGNAL_FILE, st)
code, out = A.signal_send("stu5", {})
check("  一小時超過上限：429", code == 429 and "一小時" in out["error"], out)
mine = A.signal_mine("stu1")
check("本機通道只看得到自己的", [x["who"] for x in mine["items"]] == ["stu1"], mine)
seq1, at1 = mine["items"][0]["seq"], mine["items"][0]["at"]
check("進度只能往前：處理中", A.signal_mark({"seq": seq1, "state": "seen", "by": "老師"})[1]["item"]["state"] == "seen")
check("  已處理之後再標處理中：維持已處理", A.signal_mark({"seq": seq1, "state": "done"})[1]["item"]["state"] == "done"
      and A.signal_mark({"seq": seq1, "state": "seen"})[1]["item"]["state"] == "done")
check("  時間對不上（那台重裝過、同編號是別筆）：404", A.signal_mark({"seq": seq1, "at": at1 + 1, "state": "done"})[0] == 404)
check("  狀態不對、編號不是整數：400", A.signal_mark({"seq": seq1, "state": "sent"})[0] == 400
      and A.signal_mark({"seq": "1", "state": "done"})[0] == 400 and A.signal_mark({"seq": True, "state": "done"})[0] == 400)
before = A._signals()["seq"]
A.save_json(A.SIGNAL_FILE, {"seq": before, "items": A._signals()["items"][:2]})

# ---- 二、主控台
import xconsole_server as X  # noqa: E402

os.makedirs(X.STATE_DIR, exist_ok=True)
with open(os.path.join(X.STATE_DIR, "fleet.json"), "w", encoding="utf-8") as fh:
    json.dump({"auth": {}, "groups": [{"id": "a" * 8, "name": "301教室", "version": 1, "settings": {}},
                                      {"id": "b" * 8, "name": "會計部", "version": 1, "settings": {}}],
               "nodes": [{"id": "pc01", "name": "301-01", "group": "301教室", "host": "10.0.0.1"},
                         {"id": "acc1", "name": "會計-1", "group": "會計部", "host": "10.0.0.2"},
                         {"id": "app", "name": "本機", "group": "本機", "host": "127.0.0.1", "link": "user"}]}, fh)

ONLINE = {"pc01": True, "acc1": True}
CALLS = []


def fake_call(nid, path, method="GET", body=None, timeout=40):
    CALLS.append((nid, path))
    if nid == "app":
        return 403, {"error": "不該向本機通道那台收求助"}
    if not ONLINE.get(nid):
        return 502, {"error": "連不上", "offline": True}
    if nid == "acc1":
        return (200, {"seq": 0, "items": []}) if path.startswith("/signals?") else (404, {})
    if path.startswith("/signals?after="):
        return 200, A.signals_since(int(path.split("=", 1)[1]))
    if path == "/signals/mark":
        return A.signal_mark(body)
    return 404, {"error": path}


X.call_node = fake_call
X.signals_check()
rows = X.STORE.signal_rows()
check("收進主控台：那台的每一筆都收到", sorted(r["seq"] for r in rows) == sorted(x["seq"] for x in A._signals()["items"]), rows)
check("  不向經本機通道接上的那台收", not any(n == "app" for n, _ in CALLS))
aud = [a for a in X.STORE.audit_list(20) if a.get("action") == "signal.received"]
check("  寫稽核（只記筆數，不記內容）", aud and "螢幕" not in json.dumps(aud, ensure_ascii=False), aud)
n_before = len(rows)
CALLS.clear()
X.signals_check()
check("  再收一輪：游標往前，不重複收", len(X.STORE.signal_rows()) == n_before
      and ("pc01", f"/signals?after={A._signals()['seq']}") in CALLS, CALLS)

view = X.signals_view(None)
check("畫面：帶機器名稱與群組，未處理的件數", view["items"][0]["name"] == "301-01" and view["items"][0]["group"] == "301教室"
      and view["open"] == sum(x["state"] != "done" for x in view["items"]), view)
check("  只管會計部的帳號：看不到301教室的", X.signals_view({"b" * 8})["items"] == [])
check("  不帶寫回旗標給畫面", "synced" not in view["items"][0])

r = next(x for x in X.STORE.signal_rows() if x["state"] == "sent")
check("標處理中：主控台記下", X.STORE.signal_set("pc01", r["seq"], r["at"], "seen", "老師") is True)
check("  再標同一個：不算變更", X.STORE.signal_set("pc01", r["seq"], r["at"], "seen", "老師") is False)
check("  沒有這筆：None", X.STORE.signal_set("pc01", 99999, 1, "seen", "老師") is None)
ONLINE["pc01"] = False
X.signals_check()
check("那台連不上：進度留著等補送", len(X.STORE.signal_unsynced()) == 1)
ONLINE["pc01"] = True
X.signals_check()
agent_item = next(x for x in A._signals()["items"] if x["seq"] == r["seq"])
check("  連上後補送：那台的App看得到「處理中」與誰處理", not X.STORE.signal_unsynced() and agent_item["state"] == "seen"
      and agent_item["by"] == "老師", agent_item)

# 那台重裝：編號從頭算
A.save_json(A.SIGNAL_FILE, {"seq": 0, "items": []})
code, out = A.signal_send("stu9", {"text": "重裝後的第一筆"})
X.signals_check()
check("那台重裝過（編號比游標小）：從頭收，不漏", any(x["text"] == "重裝後的第一筆" for x in X.STORE.signal_rows()))

# 清除這台
code, res = A.safety_run({"id": "d" * 24, "kind": "wipe", "by": "admin"})
check("清除這台：求助紀錄一起清，編號接著用", A._signals()["items"] == [] and A._signals()["seq"] == 1
      and res.get("signals") == 1, (res, A._signals()))

X.STORE.signal_forget("pc01")
check("移除機器：它的求助與游標一起刪", not X.STORE.signal_rows() and X.STORE.signal_cursor("pc01") == 0)

check("角色：每個人都能從桌面App送出與看自己的求助", X.user_may("POST", "/api/node/app/signal", "user")
      and X.user_may("GET", "/api/node/app/signal", "user"))
check("  檢視看得到求助清單、不能標處理", X.user_may("GET", "/api/signals", "viewer")
      and not X.user_may("POST", "/api/signals/pc01/1-1700000000", "viewer") and not X.user_may("GET", "/api/signals", "user"))
check("  維運（老師）能標處理中、已處理", X.user_may("POST", "/api/signals/pc01/1-1700000000", "operator"))

print("\n全部通過" if OK else "\n有項目失敗")
sys.exit(0 if OK else 1)
