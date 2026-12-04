#!/usr/bin/env python3
"""本機使用者通道（清單 #28）：系統代理開的 Unix socket／具名管道，給同一台的桌面版用。
驗：只放行使用者層的操作、不是坐在電腦前的人擋下（Unix）、每筆寫稽核且不記內容、
主控台端先確認通道是系統代理開的（擁有者不對就不連）、主控台經這條通道呼叫代理（call_node）。
跑法：python3 agent/test_user_channel.py（只用標準函式庫＋代理與主控台本身，Linux／macOS／Windows 都能跑）
"""
import json
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["XCONSOLE_HOME"] = tempfile.mkdtemp(prefix="xc-uch-")
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "console"))
import userchan  # noqa: E402
import xconsole_agent as A  # noqa: E402

OK = True
WIN = os.name == "nt"


def case(name, good, detail=""):
    global OK
    OK &= bool(good)
    print(f"[{'通過' if good else '失敗'}] {name}" + (f"（{detail}）" if detail != "" and not good else ""))


def call(method, path, body=None, owners=None):
    r = userchan.request(method, path, json.dumps(body or {}).encode() if method == "POST" else None,
                         where=WHERE, owners=owners or ME, timeout=10)
    with r:
        raw = r.read()
    try:
        return r.status, json.loads(raw or b"{}")
    except ValueError:
        return r.status, {"raw": raw[:200]}


def audit():
    with open(A.USER_LOG, encoding="utf-8") as fh:
        return [json.loads(x) for x in fh]


if WIN:
    WHERE = f"xconsole-test-{os.getpid()}"
    sid = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, text=True, check=True).stdout.strip().split(",")[-1].strip('"')
    ME = userchan.OWNERS + [sid]
else:
    import pwd
    d = tempfile.mkdtemp(prefix="xc-uch-run-")
    subprocess.run(["chmod", "755", d], check=True)
    WHERE = os.path.join(d, "agent.sock")
    ME = [pwd.getpwuid(os.getuid()).pw_name]
    A.console_uids = lambda: {os.getuid()}

case("代理開起本機通道", A.start_user_channel(WHERE))
case("主控台端認得出這台有受管的系統代理", userchan.managed(WHERE, ME))
if not WIN:
    case("  socket 開 0666，誰能用由連線者身分決定", oct(os.stat(WHERE).st_mode & 0o777) == "0o666", oct(os.stat(WHERE).st_mode))
    bad = tempfile.mkdtemp(prefix="xc-uch-bad-")
    subprocess.run(["chmod", "777", bad], check=True)      # 故意做一個別人寫得進去的資料夾
    case("  資料夾別人寫得進去就不開（可能被先放了假通道），代理照常跑", A.start_user_channel(os.path.join(bad, "agent.sock")) is False)

st, out = call("GET", "/group/state")
case("使用者層的操作放行：看群組狀態與鎖定", st == 200 and "locked" in out, (st, out))
st, out = call("POST", "/chat/nope", {"messages": [{"role": "user", "content": "祕密內容"}]})
case("  對話會轉給模型（沒有這個欄位就照代理原本的回法，不是被通道擋）", st != 403, (st, out))
for method, path in (("POST", "/slot/main/model"), ("POST", "/library/delete"), ("GET", "/registry"),
                     ("GET", "/apikey/main"), ("POST", "/group/sync"), ("POST", "/agent/exec"), ("GET", "/logs/main")):
    st, out = call(method, path)
    case(f"  {method} {path}：拒絕，講明要請管理者", st == 403 and out.get("managed") and "管理者" in out.get("error", ""), (st, out))

body = json.dumps({"engine": "llama", "model": "x/y"}).encode()
c = userchan.Conn(WHERE, ME, 10)
try:
    c.putrequest("POST", "/slot/main/model")
    c.putheader("Content-Type", "application/json")
    c.putheader("Content-Length", str(len(body)))
    c.putheader("Connection", "close")
    c.endheaders()
    time.sleep(1)
    c.send(body)
    r = c.getresponse()
    late = (r.status, json.loads(r.read() or b"{}"))
except OSError as exc:
    late = (0, repr(exc))
finally:
    c.close()
case("  本文晚一秒才送到：照樣收到拒絕與原因，不是Broken pipe", late[0] == 403 and late[1].get("managed"), late)

log = audit()
case("每筆寫稽核：誰、做什麼、放行或拒絕", log and all(x["who"] and x["path"] and x["verdict"] for x in log)
     and any(x["verdict"] == "放行" for x in log) and any(x["verdict"].startswith("拒絕") for x in log), log[-3:])
with open(A.USER_LOG, encoding="utf-8") as fh:
    case("  稽核不記對話內容", "祕密內容" not in fh.read())
me = ME[-1] if WIN else ME[0]
case("  連線者身分是作業系統給的（就是跑測試的這個帳號）", any(me.split("\\")[-1].lower() in x["who"].lower() for x in log)
     if not WIN else all(x["who"] != "?" for x in log), [x["who"] for x in log[-2:]])

if not WIN and os.getuid() != 0:
    A.console_uids = lambda: set()
    st, out = call("GET", "/group/state")
    case("不是坐在這台電腦前的人：連得上也不給用", st == 403 and "坐在這台電腦前" in out.get("error", ""), (st, out))
    case("  拒絕也寫稽核", audit()[-1]["verdict"].startswith("拒絕：不是坐在"), audit()[-1])
    A.console_uids = lambda: {os.getuid()}

fake = ["S-1-5-21-0-0-0-1001"] if WIN else ["root"]
try:
    userchan.request("GET", "/healthz", where=WHERE, owners=fake, timeout=5)
    case("通道的擁有者不是系統代理的帳號：主控台不連", False)
except userchan.NotTrusted:
    case("通道的擁有者不是系統代理的帳號：主控台不連", True)

# 主控台經這條通道呼叫代理：fleet.json 裡 link=user 的節點走 call_node，不帶權杖、不走 TLS
import xconsole_server as X  # noqa: E402

os.makedirs(X.STATE_DIR, exist_ok=True)
with open(os.path.join(X.STATE_DIR, "fleet.json"), "w", encoding="utf-8") as fh:
    json.dump({"auth": {}, "nodes": [{"id": "local", "name": "本機", "group": "本機", "host": "127.0.0.1", "link": "user",
                                      "channel": WHERE, "channel_owners": ME}]}, fh)
st, out = X.call_node("local", "/group/state")
case("主控台 call_node 經本機通道拿得到狀態", st == 200 and "locked" in out, (st, out))
st, out = X.call_node("local", "/slot/main/model", "POST", {"engine": "llama", "model": "x/y"})
case("  經主控台換模型：代理拒絕，主控台把原因帶回畫面", st == 403 and out.get("managed"), (st, out))

# ---- 管理者清除本機對話（清單 #22）：代理記下那一筆，桌面版經本機通道看到就清掉自己的，再回報則數
st, out = call("GET", "/chats/clear")
case("清除對話：還沒排之前，本機通道問到的是沒有", st == 200 and out.get("id") is None, (st, out))
code, res = A.safety_run({"id": "a" * 24, "kind": "chats", "by": "admin"})
case("  代理收到「清除對話」只記下、回已排（對話在各使用者自己的App裡，代理碰不到）", code == 200 and res.get("chats") == "queued", res)


def mk_chat(title):
    return X.chats.save(X.STORE, X.chat_seal, "admin", {"title": title, "target": "", "msgs": [{"role": "user", "content": "祕密"}]})[1]["id"]


old = [mk_chat("第一則"), mk_chat("第二則")]
X.STORE.agent_task_put("t" * 12, "admin", "local", "done", time.time(), X.chat_seal(b"{}"))
X.chats_clear_check()
left = X.STORE.chat_list("admin")
case("桌面版看到新的一筆：清掉這個App所有帳號的對話與Agent任務", not left and not X.STORE.agent_task_rows(), left)
rep = A.chats_clear_view()
mine = [v for k, v in rep["users"].items()]
case("  清完回報則數給代理，記在這位作業系統使用者名下", rep["id"] == "a" * 24 and len(mine) == 1 and mine[0]["chats"] == 2
     and mine[0]["tasks"] == 1, rep)
st, out = call("GET", "/chats/clear")
case("  本機通道只回這位使用者自己做過沒有，看不到別人的則數", st == 200 and out.get("done") is True and "users" not in out, out)
code, out = X.chats.save(X.STORE, X.chat_seal, "admin", {"id": old[0], "title": "x", "target": "", "msgs": [{"role": "user", "content": "再存一次"}]})
case("  還開著被清掉那則的分頁再存一次：410，不會寫回來", code == 410 and out.get("cleared"), (code, out))
keep = mk_chat("清除之後新開的")
X.chats_clear_check()
case("  同一筆不會清第二次：之後新開的對話留著", [r["id"] for r in X.STORE.chat_list("admin")] == [keep])
note = X.chats_cleared_note()
case("  對話頁看得到「管理者清除了這台的對話」與則數", note and note["chats"] == 2, note)

st, out = call("POST", "/chats/clear/" + "b" * 24, {"chats": 1, "tasks": 0})
case("回報別的編號：409（可能已被新的清除指令取代）", st == 409, (st, out))
for bad in ({"chats": -1, "tasks": 0}, {"chats": "3", "tasks": 0}, {"chats": True, "tasks": 0}, {"chats": 1}):
    st, out = call("POST", "/chats/clear/" + "a" * 24, bad)
    case(f"  則數不對就拒絕：{bad}", st == 400, (st, out))
code, res = A.safety_run({"id": "c" * 24, "kind": "wipe", "by": "admin"})
case("「清除」也一併排清除對話，新的一筆取代舊的、回報從頭記", res.get("chats") == "queued" and A.chats_clear_view()["id"] == "c" * 24
     and not A.chats_clear_view()["users"], A.chats_clear_view())
X.chats_clear_check()
case("  桌面版照新的一筆再清一次", not X.STORE.chat_list("admin") and A.chats_clear_view()["users"], A.chats_clear_view())

# ---- 請求協助（清單 #23）：經本機通道送出、只看得到自己的；收求助與回寫進度只走主控台通道
st, out = call("POST", "/signal", {"text": "第三排的電腦沒畫面"})
case("請求協助：經本機通道送得出去，記在作業系統給的身分名下", st == 200 and out["item"]["who"] not in ("", "?")
     and (WIN or me.split("\\")[-1].lower() in out["item"]["who"].lower()), (st, out))
st, out = call("POST", "/signal", {"text": "再按一次"})
case("  馬上再按：429並說要等多久", st == 429 and out.get("retry_after"), (st, out))
st, out = call("GET", "/signal")
case("  看得到自己送過的與處理進度", st == 200 and out["items"] and out["items"][-1]["state"] == "sent", (st, out))
st, out = call("GET", "/signals?after=0")
case("  別人的求助與收求助不在本機通道上", st == 403 and out.get("managed"), (st, out))
st, out = call("POST", "/signals/mark", {"seq": 1, "state": "done"})
case("  回寫進度也不在本機通道上", st == 403 and out.get("managed"), (st, out))
with open(A.USER_LOG, encoding="utf-8") as fh:
    case("  稽核不記求助內容", "第三排" not in fh.read())

print("\n全部通過" if OK else "\n有項目失敗")
sys.exit(0 if OK else 1)
