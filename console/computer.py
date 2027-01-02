"""操作電腦：讓看得懂圖的模型看某一台的螢幕、一步一步控制滑鼠鍵盤，完成使用者交代的事。

迴圈：截圖 → 問模型下一步（只回一個 JSON 動作）→ 等人按允許（或這次都允許）→ 經代理執行 → 再截圖。
預設每一步都要人按允許；最多 30 步、15 分鐘；隨時可以停。模型回不出合格的動作連續 3 次就停。
使用者自己動了滑鼠或鍵盤就先停，停手3秒後重新截圖：要操作的地方沒變才接著做，變了就重新問模型。
做完一步畫面卻沒變，會告訴模型，免得它一直點同一個沒反應的地方。
截圖只放在記憶體（最新一張給畫面看），不落地；每個動作寫稽核（打字只記字數，不記內容）。
"""
import base64
import json
import re
import secrets
import threading
import time

import cmdfloor

MAX_STEPS = 30
MAX_SEC = 900
APPROVE_WAIT = 600
YIELD_MAX = 900                  # 使用者一直在用電腦時最多讓幾秒，再久就先停下來
SIG_W = 64                       # 代理附的縮圖寬度（灰階，一格一個位元組）
TASKS = {}
LOCK = threading.Lock()

SYSTEM = (
    "你在操作一台電腦的桌面，替使用者完成一件事。每一輪會給你目前的螢幕截圖（寬 {w}、高 {h} 像素，左上角是 (0,0)）。"
    "一次只做一個動作，只輸出一個 JSON 物件，不要任何其他文字。格式：\n"
    '{{"thought": "看到什麼、打算做什麼（一句話）", "action": "click|double_click|right_click|move|drag|type|key|scroll|open_app|wait|done", '
    '"x": 數字, "y": 數字, "x2": 數字, "y2": 數字, "text": "要打的字", "keys": "ctrl+c 這種按鍵組合", "dy": 捲動格數（正數往下）, "app": "要開的程式名稱", '
    '"result": "完成或做不到時，給使用者的說明"}}\n'
    "規則：座標用截圖上的像素；要打字前先點輸入框；要開程式就用 open_app 給程式名稱，不用找圖示；上一步寫著「畫面沒有變」就換個位置或做法，不要重複；系統是 {os}（{mod} 是主要的組合鍵）。"
    "螢幕上如果看到 xConsole 主控台的網頁，那是控制你的介面，不要點它、不要關掉它。"
    "事情完成、或發現做不到，就用 done 並在 result 說明。不要做付款、轉帳、刪除檔案、輸入或讀取密碼、關機；遇到這些就用 done 說明需要使用者自己來。"
)


class ComputerTask:
    def __init__(self, user, ip, node, model, goal, label):
        self.id = secrets.token_hex(6)
        self.user, self.ip, self.node, self.model, self.goal, self.label = user, ip, node, model, goal, label
        self.state, self.error, self.result = "running", None, None
        self.log, self.steps = [], 0
        self.shot, self.shot_id, self.size = None, 0, None
        self.pending, self.decision, self.always, self.stop = None, None, False, False
        self.paused = False
        self.created = self.updated = time.time()
        self.deadline = self.created + MAX_SEC
        self.event = threading.Event()
        self.lock = threading.Lock()

    def add(self, kind, **kw):
        with self.lock:
            self.log.append({"type": kind, "ts": time.time(), **kw})
            del self.log[:-200]
            self.updated = time.time()

    def event_stop(self, sec):
        """等sec秒；中途按了停止就回True。"""
        end = time.time() + sec
        while time.time() < end and not self.stop:
            time.sleep(0.1)
        return self.stop

    def public(self, shot_after=None):
        with self.lock:
            out = {"id": self.id, "node": self.node, "model": self.label, "goal": self.goal, "state": self.state,
                   "error": self.error, "result": self.result, "steps": self.steps, "max_steps": MAX_STEPS,
                   "always": self.always, "paused": self.paused, "pending": self.pending, "log": list(self.log), "created": self.created,
                   "updated": self.updated, "deadline": self.deadline, "shot_id": self.shot_id, "size": self.size}
            # 截圖很大：畫面帶上一次拿到的編號來問，沒變就不重送
            if self.shot and (shot_after is None or self.shot_id > shot_after):
                out["shot"] = self.shot
            return out


def parse_action(text):
    """從模型的回答撈出第一個 JSON 物件（有的模型會包在 ```json 裡、或前後多講話）。"""
    if not text:
        return None
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    raw = m.group(0)
    for cand in (raw, raw[:raw.rfind("}") + 1]):
        try:
            obj = json.loads(cand)
            return obj if isinstance(obj, dict) else None
        except ValueError:
            continue
    # 尾巴多了其他大括號：一層一層往前縮
    depth = 0
    for i, ch in enumerate(raw):
        depth += ch == "{"
        depth -= ch == "}"
        if depth == 0:
            try:
                obj = json.loads(raw[:i + 1])
                return obj if isinstance(obj, dict) else None
            except ValueError:
                return None
    return None


def describe(a):
    k = a.get("action")
    if k in ("click", "double_click", "right_click", "move"):
        return f"{ {'click': '點一下', 'double_click': '點兩下', 'right_click': '按右鍵', 'move': '移動滑鼠到'}[k] }（{a.get('x')}, {a.get('y')}）"
    if k == "drag":
        return f"從（{a.get('x')}, {a.get('y')}）拖到（{a.get('x2')}, {a.get('y2')}）"
    if k == "type":
        return f"打字：{a.get('text', '')}"
    if k == "key":
        return f"按鍵：{a.get('keys', '')}"
    if k == "scroll":
        return f"捲動 {a.get('dy')} 格" + (f"（在 {a.get('x')}, {a.get('y')}）" if a.get("x") is not None else "")
    if k == "open_app":
        return f"開啟程式：{a.get('app', '')}"
    if k == "wait":
        return "等一下"
    return k or "（沒有動作）"


def sig_of(shot):
    try:
        return base64.b64decode(shot.get("sig") or "")
    except (TypeError, ValueError):
        return b""


def same_view(a, b, spot=None):
    """兩張縮圖看起來一樣嗎。spot＝只看這個位置附近（截圖座標, 截圖寬）；沒有縮圖可比時回None。
    游標閃爍、時鐘跳一分鐘這種小變化不算。"""
    if not a or len(a) != len(b):
        return None
    cells = range(len(a))
    if spot:
        (x, y), w = spot
        cx, cy = int(x * SIG_W / w), int(y * SIG_W / w)
        cells = [r * SIG_W + c for r in range(max(0, cy - 2), cy + 3) for c in range(max(0, cx - 2), min(SIG_W, cx + 3)) if r * SIG_W + c < len(a)]
    diff = [abs(a[i] - b[i]) for i in cells]
    return not diff or (max(diff) <= 14 and sum(d > 4 for d in diff) <= 4)


def _act(t, call_node, act, shot):
    """請代理動手。使用者正在用電腦就等他停手，再看一次畫面：要操作的地方沒變才接著做。
    回 (狀態碼, 回應)；畫面變了回 (None, None)，由迴圈重新問模型。"""
    yielded = 0.0
    try:
        while True:
            code, res = call_node(t.node, "/desktop/act", "POST", {**act, "width": shot["width"], "height": shot["height"],
                                                                "screen_w": shot["screen_w"], "screen_h": shot["screen_h"]}, 60)
            if code != 409 or not res.get("user_active"):
                return code, res
            if not t.paused:
                t.paused = True
                t.add("note", text="你正在用滑鼠或鍵盤，先讓給你；停手3秒後再繼續")
            nap = max(0.2, min(5.0, float(res.get("wait") or 3)))
            yielded += nap
            t.deadline += nap
            if yielded > YIELD_MAX:
                raise RuntimeError("你一直在用這台電腦，先停下來；有空時再交代一次")
            if t.event_stop(nap):
                return None, None
            code, now = call_node(t.node, "/desktop/screenshot", "GET", None, 60)
            if code != 200:
                raise RuntimeError(now.get("error") or f"截不到螢幕（代理回 {code}）")
            spot = ((float(act["x"]), float(act["y"])), shot["width"]) if "x" in act and "y" in act else None
            if same_view(sig_of(shot), sig_of(now), spot) is not True:
                return None, None
    finally:
        t.paused = False


def _wait(t, action, floor=""):
    """floor＝要打進去的字是危險指令：這一次的允許不會變成「這次都允許」。"""
    with t.lock:
        t.pending = {"id": secrets.token_hex(4), "action": action, "text": describe(action), "asked_at": time.time(),
                     **({"floor": floor} if floor else {})}
        t.state, t.decision = "waiting_approval", None
        t.event.clear()
        t.updated = time.time()
    end = time.time() + APPROVE_WAIT
    while not t.event.wait(1):
        if t.stop or time.time() > min(t.deadline, end):
            break
    with t.lock:
        d, t.pending = t.decision, None
        if t.state == "waiting_approval":
            t.state = "running"
    if not d:
        return False
    if d.get("always") and not floor:
        t.always = True
    return bool(d.get("allow"))


def run(t, call_node, model_call, audit):
    """在背景執行緒跑。call_node(node, path, method, body, timeout)；model_call(t, req) → (碼, 回應)；audit(動作, 目標, 成敗, 細節)。"""
    os_name, fails, hist, last, still = None, 0, [], None, 0
    try:
        code, st = call_node(t.node, "/desktop/status", "GET", None, 20)
        if code != 200:
            raise RuntimeError(st.get("error") or f"代理回 {code}")
        if not st.get("enabled"):
            raise RuntimeError("這台沒有開「讓模型操作這台的桌面」，請管理者到這台的設定打開")
        if not st.get("available"):
            raise RuntimeError(st.get("why") or "這台現在不能操作桌面")
        os_name = st.get("os")
        mod = "cmd" if os_name == "darwin" else "ctrl"
        while not t.stop:
            if t.steps >= MAX_STEPS:
                raise RuntimeError(f"已經做了 {MAX_STEPS} 步還沒完成，先停下來；可以把事情拆小一點再交代")
            if time.time() > t.deadline:
                raise RuntimeError("超過 15 分鐘還沒完成，先停下來")
            code, shot = call_node(t.node, "/desktop/screenshot", "GET", None, 60)
            if code != 200:
                raise RuntimeError(shot.get("error") or f"截不到螢幕（代理回 {code}）")
            w, h = shot["width"], shot["height"]
            with t.lock:
                t.shot, t.shot_id, t.size = shot["png"], t.shot_id + 1, {"width": w, "height": h}
                t.updated = time.time()
            if last and same_view(last, sig_of(shot)):
                still += 1
                hist[-1] += "（做完之後畫面沒有變，可能沒點到或沒有反應，換個位置或做法）"
                if still == 3:
                    t.add("note", text="連續三步畫面都沒有變，已經提醒模型換個做法")
            elif last:
                still = 0
            last = None
            recent = "\n".join(f"{i + 1}. {x}" for i, x in enumerate(hist[-8:])) or "（還沒有做任何動作）"
            req = {"stream": False, "temperature": 0.1, "max_tokens": 600, "messages": [
                {"role": "system", "content": SYSTEM.format(w=w, h=h, os={"windows": "Windows", "darwin": "macOS"}.get(os_name, "Linux"), mod=mod)},
                {"role": "user", "content": [
                    {"type": "text", "text": f"要完成的事：{t.goal}\n\n已經做過的動作：\n{recent}\n\n這是現在的螢幕，下一步要做什麼？只回 JSON。"},
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64," + shot["png"]}}]}]}
            code, out = model_call(t, req)
            if t.stop:                            # 問模型時可能卡很久，這段期間按了停止就不要再做任何事
                break
            if code != 200:
                raise RuntimeError(f"模型回錯：{out.get('error') or code}")
            msg = ((out.get("choices") or [{}])[0]).get("message") or {}
            act = parse_action(msg.get("content") or "") or parse_action(msg.get("reasoning_content") or "")
            if not act or not isinstance(act.get("action"), str) or not act["action"]:
                fails += 1
                t.add("note", text="模型這一輪沒有給出看得懂的動作，再問一次")
                if fails >= 3:
                    raise RuntimeError("模型連續三次給不出看得懂的動作；這顆模型可能不適合操作電腦，請換一顆看圖能力強一點的")
                continue
            fails = 0
            if act["action"] == "done":
                with t.lock:
                    t.result = str(act.get("result") or act.get("thought") or "完成")[:4000]
                    t.state = "done"
                t.add("done", text=t.result)
                audit("computer.done", t.node, True, {"steps": t.steps})
                return
            act = {k: act[k] for k in ("action", "x", "y", "x2", "y2", "text", "keys", "dy", "seconds", "app") if k in act}
            bad = check_action(act, w, h)
            if bad:
                # 問人之前先擋：座標超出畫面、缺座標這種，告訴模型哪裡錯、讓它重來（算一次沒給出能用的動作）
                fails += 1
                t.add("note", text=f"模型給的動作不能用（{bad}），請它重來")
                hist.append(f"（上一步 {describe(act)} 不能用：{bad}，請改正）")
                if fails >= 3:
                    raise RuntimeError("模型連續三次給不出能用的動作；這顆模型可能不適合操作電腦，請換一顆看圖能力強一點的")
                continue
            if act["action"] == "type" and len(str(act.get("text") or "")) > 500:
                act["text"] = str(act["text"])[:500]
            thought = str(act_thought(msg) or "")[:300]
            t.add("plan", text=describe(act), thought=thought)
            # 打字可能是在終端機下指令：打的是危險指令就每一次都問
            floor = cmdfloor.danger(act.get("text"), os_name) if act["action"] == "type" else ""
            via = "floor" if floor else ("auto" if act["action"] == "wait" else ("always" if t.always else "user"))
            if via in ("floor", "user"):
                if not _wait(t, act, floor):
                    if t.stop:
                        break
                    t.add("denied", text=describe(act))
                    hist.append(f"{describe(act)}（使用者拒絕了，換個做法）")
                    continue
            code, res = _act(t, call_node, act, shot)
            if code is None:
                if t.stop:
                    break
                t.add("note", text="你動過之後畫面不一樣了，重新看一次再決定下一步")
                hist.append(f"（本來要{describe(act)}，但使用者剛剛動過電腦、畫面變了，所以沒有做；照現在的畫面重新決定）")
                continue
            ok = code == 200
            audit("computer.act", t.node, ok, {"action": act["action"], "chars": len(str(act.get("text") or "")) or None,
                                                "message": None if ok else res.get("error"), "approval": via, "floor": floor or None})
            t.steps += 1
            t.add("act" if ok else "error", text=describe(act) if ok else f"{describe(act)}：{res.get('error')}")
            hist.append(describe(act) + ("" if ok else f"（失敗：{res.get('error')}）"))
            last = sig_of(shot) if ok and act["action"] not in ("wait", "move") else None
            time.sleep(0.8)                       # 等畫面反應再截下一張
        with t.lock:
            if t.state not in ("done", "failed"):
                t.state = "stopped"
        t.add("stopped", text="已停止")
    except Exception as ex:  # noqa: BLE001  任何意外都要讓任務結束，否則「同時只能一個」會一直卡住
        err = str(ex) if isinstance(ex, RuntimeError) else f"操作電腦意外中斷：{type(ex).__name__}"
        with t.lock:
            t.state, t.error = "failed", err
        t.add("error", text=err)
        audit("computer.failed", t.node, False, {"message": err[:300]})
    finally:
        with t.lock:
            t.pending = None
            t.updated = time.time()


def check_action(a, w, h):
    """動作在問人之前先檢查一次（代理執行時還會再檢查）：種類、座標範圍、文字長度、按鍵格式。回錯誤訊息或 None。"""
    k = a.get("action")
    if k not in ("click", "double_click", "right_click", "move", "drag", "type", "key", "scroll", "wait", "open_app"):
        return f"不支援的動作 {k}"
    need = ("x", "y", "x2", "y2") if k == "drag" else ("x", "y") if k in ("click", "double_click", "right_click", "move") else ()
    for c in need:
        try:
            v = float(a.get(c))
        except (TypeError, ValueError):
            return f"缺少 {c} 座標"
        lim = w if c.startswith("x") else h
        if not 0 <= v < lim:
            return f"{c}={int(v)} 超出畫面（0～{lim - 1}）"
    if k == "type" and not str(a.get("text") or "").strip():
        return "沒有要打的字"
    if k == "open_app" and not 1 <= len(str(a.get("app") or "").strip()) <= 60:
        return "沒有說要開哪個程式"
    if k == "key" and not re.fullmatch(r"[\w+\-=\[\];',./`\\]{1,40}", str(a.get("keys") or "")):
        return "按鍵格式不對"
    return None


def act_thought(msg):
    obj = parse_action(msg.get("content") or "") or {}
    return obj.get("thought")


def start(user, ip, node, model, goal, label, call_node, model_call, audit):
    goal = str(goal or "").strip()
    if not 2 <= len(goal) <= 2000:
        return 400, {"error": "請說清楚要電腦做什麼（2～2000 字）"}
    with LOCK:
        if any(x.state in ("running", "waiting_approval") for x in TASKS.values()):
            return 409, {"error": "已經有一個操作電腦的任務在進行，等它做完或按停止"}
        t = ComputerTask(user, ip, node, model, goal, label)
        TASKS[t.id] = t
        for k in [k for k, v in TASKS.items() if v.state not in ("running", "waiting_approval") and time.time() - v.updated > 3600]:
            TASKS.pop(k, None)
    threading.Thread(target=run, args=(t, call_node, model_call, audit), daemon=True).start()
    audit("computer.start", node, True, {"task": t.id, "model": label, "goal_chars": len(goal)})
    return 200, {"id": t.id}


def decide(t, body):
    with t.lock:
        if t.state != "waiting_approval" or not t.pending:
            return 409, {"error": "現在沒有等待允許的動作"}
        if body.get("pending") and body["pending"] != t.pending["id"]:
            return 409, {"error": "這個動作已經過期了，畫面上有新的一步"}
        floor = t.pending.get("floor")
        t.decision = {"allow": body.get("allow") is True, "always": body.get("always") is True and not floor}
        t.event.set()
    return 200, {"ok": True, "always": t.decision["always"], "floor": floor}


def stop(t):
    t.stop = True
    t.event.set()
    return 200, {"ok": True}


def png_ok(b64):
    try:
        return base64.b64decode(b64[:64])[:8] == b"\x89PNG\r\n\x1a\n"
    except Exception:  # noqa: BLE001
        return False
