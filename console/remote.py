"""不在電腦前時能做的事：手機頁與Telegram機器人共用這一層。

這裡就是白名單。沒有列在OPS的動作一律做不到：系統設定、帳號、金鑰、開關模型都不在裡面。
每一項都以綁定的那個帳號重新查一次角色與群組範圍；別人的任務、對話、檔案一律當作不存在。
srv是主控台的模組，用它現有的函式做事，不另外開一條權限比較寬的路。
"""
import base64
import concurrent.futures
import hashlib
import json
import re
import secrets
import threading
import time
from collections import OrderedDict
from urllib.parse import quote, unquote

import chats
import schedules

FILE_MAX = 50 * 1024 * 1024        # Telegram官方給機器人傳檔的上限，手機下載也用同一個
FILE_PART = 4 * 1024 * 1024
OLD_AGENT_MAX = 15 * 1024 * 1024   # 還不會分段讀的舊版代理一次最多給這麼多
FRAME_BYTES = 192 * 1024
WATCH_MAX = 20                     # 一次等多久沒變化就先回，讓手機重新來要（也順便重查權限）
LOG_TEXT = 4000
RUN_KEEP = 300                     # 回答做完之後留多久讓斷線的手機接回來
RUNS_PER_USER = 2
SCREEN_TTL = 30 * 60
SCREEN_BEAT = 150                  # 電腦上的主控台頁面多久沒回報就停：看不到提示就不准看
RID_RX = re.compile(r"[0-9a-f]{16,32}")


class Bad(Exception):
    def __init__(self, msg, code=400):
        super().__init__(msg)
        self.code = code


def _ok(pair, *codes):
    """主控台函式回的 (狀態碼, 內容) → 內容；不是200就丟出人看得懂的原因。"""
    code, out = pair
    if code != 200 and code not in codes:
        raise Bad(out.get("error") or f"主控台回{code}", code)
    return out


class Actor:
    """手機或Telegram背後的那個帳號。每做一件事都重新建一個，角色與範圍才會是現在的。"""
    def __init__(self, srv, user, ip, via):
        row = srv.STORE.user_get(user)
        if not row or row.get("disabled") or row.get("must_change"):
            raise Bad("帳號已停用，或需要先到電腦上改密碼", 403)
        self.srv, self.user, self.row, self.ip, self.via = srv, user, row, ip, via
        self.admin = row.get("role") == "admin"
        self.scope = srv.scope_of(row)

    def sees(self, node):
        return self.scope is None or self.srv.node_group_id(node) in self.scope

    def nodes(self):
        return [n for n in self.srv.fleet()["nodes"] if self.sees(n["id"])]

    def owns_folder(self, node, folder):
        return self.admin or self.srv.STORE.folder_owner(node, str(folder or "")) == self.user

    def audit(self, action, target="", ok=True, detail=None):
        self.srv.STORE.audit(self.user, self.ip, action, target, ok, {**(detail or {}), "via": self.via})

    def writable(self):
        if not self.srv.ACTIVATION.active():
            raise Bad(self.srv.ACTIVATION.state()["message"], 403)

    def task(self, tid):
        t = self.srv.AGENT_TASKS.get(tid) if isinstance(tid, str) else None
        if not t or t.user != self.user:
            raise Bad("沒有這個任務", 404)
        return t

    def tasks(self):
        with self.srv._AGENT_LOCK:
            return sorted((t for t in self.srv.AGENT_TASKS.values() if t.user == self.user), key=lambda t: -t.updated)


# ---------------------------------------------------------------- 同一件事只做一次
_ONCE, _ONCE_LOCK = OrderedDict(), threading.Lock()


def once(user, rid, fn):
    """手機斷線會重送同一則。同一個編號第二次來：等第一次做完，回一樣的結果。"""
    if not isinstance(rid, str) or not RID_RX.fullmatch(rid):
        raise Bad("格式不對")
    with _ONCE_LOCK:
        job = _ONCE.get((user, rid))
        first = job is None
        if first:
            job = _ONCE[(user, rid)] = concurrent.futures.Future()
            while len(_ONCE) > 500:
                _ONCE.popitem(last=False)
    if first:
        try:
            job.set_result(fn())
        except Exception as exc:  # noqa: BLE001  # 失敗也要讓等著的那一邊拿到同一個原因
            job.set_exception(exc)
    return job.result(timeout=120)


# ---------------------------------------------------------------- Agent工作
def log_line(e):
    """一筆工作紀錄給小螢幕看的樣子：圖片不帶，長文截短並標明。"""
    text = str(e.get("text") or "")
    out = {"type": e.get("type"), "ts": e.get("ts"), "text": text[:LOG_TEXT], **({"cut": True} if len(text) > LOG_TEXT else {})}
    for k in ("tool", "label", "ok", "inserted", "files", "by"):
        if e.get(k) is not None:
            out[k] = e[k]
    a = e.get("args")
    if isinstance(a, dict):
        out["args"] = {k: str(a[k])[:600] for k in ("path", "command", "pattern", "url", "query", "prompt", "save_to") if a.get(k)}
    return out


BROWSER_HEAD = {"submit": "要在網頁上送出資料", "download": "要下載一個檔案", "local": "要看這台電腦上的網頁服務"}


def browser_ask(pend):
    """背景瀏覽器要核准的動作：(標題, 給人看的內容)。手機頁與Telegram共用，內容跟電腦上看到的一樣。"""
    a = pend.get("ask") or {}
    rows = [(k, a.get(x)) for k, x in (("送到哪裡", "to"), ("目前的網頁", "page"), ("按的是", "label"), ("網址", "url"))]
    rows += [tuple(f) for f in a.get("fields") or []] + [("送出的內容", a.get("body"))]
    return BROWSER_HEAD.get(pend.get("need"), "要操作瀏覽器"), "\n".join(f"{k or '（沒有名稱的欄位）'}：{v}" for k, v in rows if v)


def pending_view(pend):
    if not pend or pend.get("tool") != "browser":
        return pend
    head, text = browser_ask(pend)
    return {**pend, "head": head, "text": text}


def task_brief(t):
    d = t.public(full=False)
    d["pending"] = pending_view(d.get("pending"))
    return {k: d.get(k) for k in ("id", "node", "folder", "model", "state", "prompt", "created", "updated", "error", "summary", "pending", "turns")}


def task_view(t, since=None):
    d = t.public(full=True, since=since, tree_rev=t.tree_rev)
    d["pending"] = pending_view(d.get("pending"))
    keep = ("id", "node", "folder", "model", "state", "prompt", "created", "updated", "now", "error", "summary", "pending", "turns", "live",
            "plan", "log_from", "log_next", "inserts", "leftover", "mode", "steps", "turn_started", "tokens")
    return {**{k: d.get(k) for k in keep}, "files": [f for f in d["files"] if f["action"] != "mkdir"],
            "log": [log_line(e) for e in d["log"]]}


def pending_hash(pend):
    """待核准動作的內容雜湊：按鈕綁這個，內容換過就對不上。"""
    return hashlib.sha256(json.dumps({k: v for k, v in pend.items() if k != "asked_at"}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def task_start(a, m):
    a.writable()
    body = {k: m.get(k) for k in ("node", "folder", "model", "prompt", "mode") if m.get(k) is not None}
    if not a.owns_folder(str(body.get("node") or ""), body.get("folder")):
        raise Bad("沒有這個工作資料夾", 404)

    def go():
        code, out = a.srv.agent_start(a.user, a.ip, body, can_exec=a.admin, may_node=a.sees)
        a.audit("agent.task_start", f"{body.get('node')}/{body.get('folder')}", code == 200,
                {"task": out.get("id"), "model": out.get("model"), "prompt_chars": len(str(body.get("prompt") or "")), "message": out.get("error")})
        return {"id": _ok((code, out))["id"]}
    return once(a.user, m.get("rid"), go)


def task_say(a, m):
    """對一件工作說話：還在做就當成補充，已經結束就接著做下一輪。"""
    a.writable()
    t = a.task(m.get("id"))
    if not a.owns_folder(t.node, t.folder):
        raise Bad("沒有這個工作資料夾", 404)
    text = str(m.get("text") or "")

    def go():
        if t.state in a.srv.AGENT_LIVE:
            code, out = a.srv.agent_insert(t, a.user, text)
            a.audit("agent.task_insert", t.id, code == 200, {"chars": len(text), "message": out.get("error")})
            _ok((code, out))
            return {"id": t.id, "inserted": True}
        code, out = a.srv.agent_continue(t, a.user, {"prompt": text}, can_exec=a.admin, may_node=a.sees)
        a.audit("agent.task_continue", f"{t.node}/{t.folder}", code == 200,
                {"task": t.id, "turn": out.get("turns"), "prompt_chars": len(text), "message": out.get("error")})
        _ok((code, out))
        return {"id": t.id}
    return once(a.user, m.get("rid"), go)


def task_approve(a, m):
    """核准一定要講清楚是哪一次（pid）：畫面還停在上一個動作時按下去，不會變成同意下一個。"""
    a.writable()
    t = a.task(m.get("id"))
    if not isinstance(m.get("pid"), str) or not isinstance(m.get("allow"), bool):
        raise Bad("格式不對")
    return _ok(a.srv.agent_decide(t, m["allow"], False, a.audit, pid=m["pid"], digest=m.get("hash")))


def task_stop(a, m):
    return a.srv.agent_stop(a.task(m.get("id")), lambda act, tgt, ok, d=None: a.audit(act, tgt, ok, d))


def task_watch(a, m, alive):
    """等到有變化才回。回一次就結束，手機再來要下一次。"""
    t = a.task(m.get("id"))
    since = m.get("since") if isinstance(m.get("since"), int) else None
    mark = m.get("mark") if isinstance(m.get("mark"), str) else ""
    end = time.time() + WATCH_MAX
    while True:
        now = f"{t.log_base + len(t.log)}|{t.state}|{(t.pending or {}).get('id')}|{t.updated}|{json.dumps(t.live, ensure_ascii=False)[:200]}"
        now = hashlib.sha256(now.encode()).hexdigest()[:16]
        if now != mark or time.time() > end:
            return {**task_view(t, since), "mark": now}
        alive()
        time.sleep(0.5)


def places(a, _m=None):
    """可以交辦到哪裡、用哪個模型。"""
    def one(n):
        code, out = a.srv.call_node(n["id"], "/agent/folders", timeout=20)
        if code != 200:
            return {"id": n["id"], "name": n["name"], "folders": [], "why": out.get("error") or "連不上"}
        names = [f["name"] for f in out.get("folders") or [] if a.owns_folder(n["id"], f["name"])]
        return {"id": n["id"], "name": n["name"], "folders": names}
    ns = a.nodes()
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
        nodes = list(ex.map(one, ns))
    return {"nodes": nodes, "models": models(a)}


def models(a):
    """現在開著、可以對話的模型。第三方API用的是單位付費的金鑰，只有管理員看得到。"""
    names = {n["id"]: n["name"] for n in a.nodes()}
    out = [{"target": f"slot:{r['node']}:{r['slot']}", "name": r["name"], "where": names[r["node"]]}
           for r in a.srv.GW_ROUTES.rows() if r["node"] in names and r.get("online") and not r.get("embed") and r.get("kind") != "sd"]
    if a.admin:
        pol = a.srv.provider_policy()
        out += [{"target": f"prov:{p['id']}", "name": p.get("default_model") or "", "where": p["name"], "outside": True}
                for p in a.srv.STORE.provider_list()
                if p.get("default_model") and not a.srv.provider_blocked(a.srv.urlparse(p["base_url"]).hostname, pol)]
    return out


def agent_model(target):
    """對話的模型寫法 → Agent的模型寫法。"""
    m = pick(target)
    return {"kind": "local", "node": m["node"], "slot": m["slot"]} if m["kind"] == "local" else m


def pick(target):
    parts = str(target or "").split(":")
    if len(parts) == 3 and parts[0] == "slot" and parts[1] and parts[2]:
        return {"kind": "local", "node": parts[1], "slot": parts[2]}
    if len(parts) == 2 and parts[0] == "prov":
        pid, _, name = parts[1].partition("|")
        return {"kind": "provider", "id": pid, **({"model": unquote(name)} if name else {})}
    raise Bad("請先選一個模型")


# ---------------------------------------------------------------- 工作產生的檔案
def _known_file(t, path):
    """只能拿這件工作自己新建或改過的檔案，從清單裡挑，不收別的路徑。"""
    known = next((p for p, act in t.files.items() if p == path and act not in ("deleted", "mkdir")), None)
    if known is None:
        raise Bad("這件工作沒有這個檔案", 404)
    return known


def read_file(a, t, path, limit=FILE_MAX):
    """讀出整個檔案。新版代理分段給；舊版不會分段，一次最多15 MB。"""
    if not a.sees(t.node) or not a.owns_folder(t.node, t.folder):
        raise Bad("沒有這個工作資料夾", 404)
    path = _known_file(t, path)
    data, size, offset = bytearray(), None, 0
    while size is None or offset < size:
        code, out = a.srv.call_node(t.node, "/agent/fs/read", "POST", {"folder": t.folder, "path": path, "raw": True, "offset": offset, "length": FILE_PART}, timeout=60)
        if code == 413:
            raise Bad(f"{path}超過{OLD_AGENT_MAX // 1048576} MB；這台的代理是舊版，請到電腦上拿，或請管理者更新那台", 413)
        part = base64.b64decode(_ok((code, out)).get("b64") or "")
        size = int(out.get("size") or 0)
        if size > limit:
            raise Bad(f"{path}有{size / 1048576:.1f} MB，最多只能傳{limit // 1048576} MB，請到電腦上拿", 413)
        data += part
        if "offset" not in out or not part:
            break
        offset += len(part)
    return bytes(data)


def task_file(a, m):
    """產生器：先回大小，再一段一段送。"""
    t = a.task(m.get("id"))
    data = read_file(a, t, m.get("path"))
    a.audit("agent.file_get", f"{t.node}/{t.folder}", True, {"task": t.id, "path": m.get("path"), "bytes": len(data)})
    yield {"size": len(data), "name": str(m["path"]).replace("\\", "/").rsplit("/", 1)[-1]}
    for i in range(0, len(data), FRAME_BYTES):
        yield {"b": base64.b64encode(data[i:i + FRAME_BYTES]).decode()}


# ---------------------------------------------------------------- 對話
class Run:
    """一則正在產生的回答。產生在主控台做，手機斷線也照做完、存好，接回來繼續看。"""
    def __init__(self, user, rid, cid, msgs):
        self.user, self.rid, self.cid, self.msgs = user, rid, cid, msgs
        self.text, self.reasoning, self.error, self.stat = "", "", None, None
        self.state, self.stop, self.at = "running", False, time.time()
        self.cond = threading.Condition()

    def tell(self, **kw):
        with self.cond:
            for k, v in kw.items():
                setattr(self, k, v)
            self.at = time.time()
            self.cond.notify_all()


RUNS, _RUNS_LOCK = {}, threading.Lock()


def _brief(m):
    """不是文字的訊息，交給模型時用一句話代替。"""
    if m.get("gen"):
        g = m["gen"]
        return f"（已產生{'影片' if g.get('kind') == 'video' else '圖片'}，提示詞：{g.get('prompt') or g.get('asked') or ''}）" if g.get("state") == "done" else "（圖片或影片沒有產生成功）"
    if m.get("computer"):
        return f"（操作電腦：{m['computer'].get('goal')}）"
    return None


def tokens(text):
    return len((text or "").encode()) // 3 + 1


def history(doc, ctx):
    """存著的對話 → 送給模型的訊息。放不下時從最舊的開始拿掉，最新那一則一定帶。"""
    sm, st = doc.get("summary") or {}, doc.get("settings") or {}
    head = "\n\n".join(x for x in (st.get("system"), f"以下是這段對話較早部分的摘要，請當作已知的前情：\n{sm['text']}" if sm.get("text") else None) if x)
    room = int(ctx * 0.7) - tokens(head)
    doc_chars = int(ctx * 0.9)                # 附件全文最多帶這麼多字，其餘講明只帶了前面
    out = []
    for i, m in enumerate(reversed(doc["msgs"][sm.get("upto") or 0:])):
        if m.get("error"):
            continue
        text = _brief(m) or m.get("content") or ""
        for d in reversed(m.get("docs") or []):
            body = (d.get("text") or "")[:max(0, doc_chars)]
            doc_chars -= len(body)
            more = f"（這個附件太長，這次只帶了前{len(body)}字。問到後面的內容時，請說明你只看得到前面這一段。）\n" if len(body) < len(d.get("text") or "") else ""
            text = (f"【附件：{d['name']}】\n{body}\n{more}【附件結束】\n\n" if body else f"（先前附了「{d['name']}」，這次沒有再附上）\n") + text
        if m.get("images") or m.get("image"):
            text = "（這一則原本有附圖，這次沒有帶上）\n" + text
        room -= tokens(text)
        if i and room < 0:
            break
        out.append({"role": m["role"], "content": text})
    return ([{"role": "system", "content": head}] if head else []) + out[::-1]


def chat_list(a, m):
    return {"items": [{k: it.get(k) for k in ("id", "title", "updated", "n_msgs", "fav", "target")}
                      for it in chats.listing(a.srv.STORE, a.srv.chat_unseal, a.user, str(m.get("q") or "")[:100])["items"]][:100],
            "models": models(a)}


def _msg_view(m):
    out = {"role": m["role"], "content": m.get("content") or _brief(m) or ""}
    for k in ("reasoning", "stat", "error"):
        if m.get(k):
            out[k] = m[k]
    if m.get("docs"):
        out["docs"] = [d["name"] for d in m["docs"]]
    imgs = [x for x in (m.get("images") or [m.get("image")]) if isinstance(x, str) and x.startswith("blob:")]
    return {**out, **({"images": [x[5:] for x in imgs]} if imgs else {})}


def _live_run(user, cid):
    with _RUNS_LOCK:
        return next((r for r in RUNS.values() if r.user == user and r.cid == cid and r.state == "running"), None)


def chat_get(a, m):
    d = _ok(chats.load(a.srv.STORE, a.srv.chat_unseal, a.user, m.get("id")))
    run = _live_run(a.user, d["id"])
    msgs = [_msg_view(x) for x in d["msgs"]]
    if run and msgs and msgs[-1]["role"] == "assistant":
        msgs.pop()                            # 正在寫的那一則由串流給，不要畫兩次
    return {"id": d["id"], "title": d["title"], "target": d["target"], "updated": d["updated"], "msgs": msgs, **({"run": run.rid} if run else {})}


def chat_image(a, m):
    got = chats.blob(a.srv.STORE, a.srv.chat_unseal, a.user, m.get("id"))
    if not got or not got[0]:
        raise Bad("沒有這張圖", 404)
    mime, raw = got
    for i in range(0, len(raw), FRAME_BYTES):
        yield {"mime": mime, "b": base64.b64encode(raw[i:i + FRAME_BYTES]).decode()}


def _ctx(a, model):
    if model["kind"] != "local":
        return 32768
    return next((r.get("ctx") for r in a.srv.GW_ROUTES.rows() if (r["node"], r["slot"]) == (model["node"], model["slot"])), None) or 8192


def chat_send(a, m):
    """存下這一句、開始產生，馬上回編號；內容用chat.follow看。"""
    a.writable()
    text = str(m.get("text") or "").strip()
    if not text or len(text) > 20000:
        raise Bad("請輸入要說的話（最多20000字）")
    target = str(m.get("target") or "")
    model = pick(target)
    if target.split("|")[0] not in {x["target"] for x in models(a)}:
        raise Bad("這個模型現在沒有開著，或你不能用，請換一個", 409)

    def go():
        cid = m.get("id") or None
        doc = {"msgs": [], "settings": {}, "title": text[:40], "summary": None}
        if cid:
            doc = _ok(chats.load(a.srv.STORE, a.srv.chat_unseal, a.user, cid))
            if _live_run(a.user, cid):
                raise Bad("上一句還在回答，等它寫完或按停止", 409)
        if len(doc["msgs"]) + 2 > chats.MAX_MSGS:
            raise Bad("這則對話太長了，請開新對話", 409)
        with _RUNS_LOCK:
            for rid in [k for k, r in RUNS.items() if r.state != "running" and time.time() - r.at > RUN_KEEP]:
                del RUNS[rid]
            if sum(r.user == a.user and r.state == "running" for r in RUNS.values()) >= RUNS_PER_USER:
                raise Bad(f"同時最多{RUNS_PER_USER}則在回答，等一則寫完再問", 409)
            run = RUNS[m["rid"]] = Run(a.user, m["rid"], cid, None)
        try:
            msgs = doc["msgs"] + [{"role": "user", "content": text}]
            hist = history({**doc, "msgs": msgs}, _ctx(a, model))
            out = _ok(_save(a, {**doc, "target": target}, cid, [*msgs, {"role": "assistant", "content": "", "cut": "lost"}]))
        except Exception:
            with _RUNS_LOCK:
                RUNS.pop(run.rid, None)
            raise
        run.cid, run.msgs = out["id"], msgs
        a.audit("phone.chat", target.split("|")[0], True, {"chars": len(text)})
        threading.Thread(target=_chat_work, args=(a, run, model, {**doc, "target": target}, hist), daemon=True, name=f"phone-{run.rid[:6]}").start()
        return {"id": run.cid, "run": run.rid, "title": out["title"]}
    return once(a.user, m.get("rid"), go)


def _save(a, doc, cid, msgs):
    return chats.save(a.srv.STORE, a.srv.chat_seal, a.user, {"id": cid, "title": doc.get("title"), "target": doc.get("target"), "msgs": msgs,
                                                            "settings": doc.get("settings"), "summary": doc.get("summary")})


def _chat_work(a, run, model, doc, hist):
    t0, close = time.time(), None
    st = doc.get("settings") or {}
    req = {"messages": hist, "stream": True, **chats.sampling(st, only=chats.OPENAI_STD if model["kind"] == "provider" else None),
           **({"think_level": st["think"]} if st.get("think") else {})}
    try:
        code, out, lines, close = a.srv.agent_chat_open(model, req)
        if code != 200:
            raise Bad(out.get("error") or f"模型回{code}")
        if lines is not None:
            msg = a.srv.sse_assemble(lines, lambda c, r, _call: run.tell(text=c, reasoning=r), lambda: run.stop, every=0.15)
        else:
            msg = ((out.get("choices") or [{}])[0]).get("message") or {}
        run.tell(text=msg.get("content") or run.text, reasoning=msg.get("reasoning_content") or run.reasoning)
        if not run.text.strip() and not run.stop:
            raise Bad("模型沒有給出回答，請再問一次或換一個模型")
    except Exception as exc:  # noqa: BLE001  # 背景執行緒：任何錯都要讓手機看得到原因，對話也要收尾
        run.error = a.srv.mask_secret(str(exc) or type(exc).__name__)[:400]
    finally:
        if close:
            close()
    run.stat = f"手機・{time.time() - t0:.0f}秒"
    reply = {"role": "assistant", "content": run.text, "stat": run.stat, **({"reasoning": run.reasoning} if run.reasoning else {}),
             **({"error": run.error} if run.error else {"cut": "stopped"} if run.stop else {})}
    code, now = chats.load(a.srv.STORE, a.srv.chat_unseal, a.user, run.cid)
    if code == 200:
        # 等回答的時候電腦上可能又存過：只換掉當初留的空位，不拿舊的整份蓋過去
        ask, msgs = run.msgs[-1], now["msgs"]
        spot = next((i for i in range(len(msgs) - 1, 0, -1) if msgs[i].get("cut") == "lost" and not msgs[i]["content"] and msgs[i - 1]["content"] == ask["content"]), None)
        _save(a, now, run.cid, [*msgs, ask, reply] if spot is None else [*msgs[:spot], reply, *msgs[spot + 1:]])
    run.tell(state="failed" if run.error else "stopped" if run.stop else "done")


def _run(a, rid):
    r = RUNS.get(rid) if isinstance(rid, str) else None
    if not r or r.user != a.user:
        raise Bad("這一則已經寫完了", 410)
    return r


def chat_follow(a, m, alive):
    """產生器：從手機已經有的位置接著送。每隔一陣子自己結束讓手機再來，代理會緩衝整包的環境也看得到進度。"""
    r = _run(a, m.get("run"))
    at = m["at"] if type(m.get("at")) is int and m["at"] >= 0 else 0
    rat = m["rat"] if type(m.get("rat")) is int and m["rat"] >= 0 else 0
    end = time.time() + WATCH_MAX
    while True:
        text, think, state = r.text, r.reasoning, r.state
        if len(text) > at or len(think) > rat or state != "running":
            yield {"t": text[at:], "r": think[rat:], "at": len(text), "rat": len(think), "state": state,
                   **({"error": r.error} if r.error else {}), **({"stat": r.stat} if r.stat and state != "running" else {})}
            at, rat = len(text), len(think)
        if state != "running" or time.time() > end:
            return
        alive()
        with r.cond:
            if r.state == "running" and len(r.text) == at and len(r.reasoning) == rat:
                r.cond.wait(1)


def chat_stop(a, m):
    _run(a, m.get("run")).stop = True
    return {"ok": True}


# ---------------------------------------------------------------- 看電腦畫面
SCREENS, _SCREEN_LOCK = {}, threading.Lock()


def screen_allow(a, device, node):
    """在電腦上打開。只記在記憶體：主控台一重開就關。"""
    if not a.admin:
        raise Bad("看電腦畫面只有管理員能用", 403)
    n = next((x for x in a.nodes() if x["id"] == node), None)
    if not n:
        raise Bad("沒有這台機器", 404)
    st = _ok(a.srv.call_node(node, "/desktop/status", timeout=20))
    if not st.get("enabled"):
        raise Bad("這台還沒打開「操作電腦」。請先到「機器」這台的設定打開，再回來", 409)
    if not st.get("available"):
        raise Bad(st.get("why") or "這台現在沒有可以看的桌面", 409)
    with _SCREEN_LOCK:
        SCREENS[device["id"]] = {"device": device["id"], "name": device["name"], "user": a.user, "node": node, "node_name": n["name"],
                                 "until": time.time() + SCREEN_TTL, "beat": time.time(), "last": None}
    a.audit("phone.screen_on", node, True, {"phone": device["name"]})


def screen_stop(audit, device):
    with _SCREEN_LOCK:
        s = SCREENS.pop(device, None)
    if s:
        audit("phone.screen_off", s["node"], True, {"phone": s["name"]})
    return s is not None


def screen_list(user=None):
    """主控台頁面固定來問。本人的頁面來問就算「看得到提示」，讓授權繼續有效。"""
    now = time.time()
    with _SCREEN_LOCK:
        for k in [k for k, s in SCREENS.items() if now > s["until"] or now - s["beat"] > SCREEN_BEAT]:
            del SCREENS[k]
        for s in SCREENS.values():
            if s["user"] == user:
                s["beat"] = now
        return [{k: s[k] for k in ("device", "name", "user", "node", "node_name")} | {"left": int(s["until"] - now), "watching": bool(s["last"] and now - s["last"] < 15)}
                for s in SCREENS.values()]


def screen_shot(a, _m, device):
    screen_list()
    with _SCREEN_LOCK:
        s = SCREENS.get(device["id"])
        first = bool(s) and s["last"] is None
        if s:
            s["last"] = time.time()
    if not s:
        raise Bad("還沒打開。請在電腦上的「手機與Telegram」按這支手機的「讓它看畫面」", 403)
    if not a.admin or not a.sees(s["node"]):
        raise Bad("看電腦畫面只有管理員能用", 403)
    if first:
        a.audit("phone.screen_view", s["node"], True, {"phone": device["name"]})
    out = _ok(a.srv.call_node(s["node"], "/desktop/screenshot", timeout=60))
    data = out.get("png") or ""
    yield {"w": out.get("width"), "h": out.get("height"), "node": s["node_name"], "left": int(s["until"] - time.time())}
    for i in range(0, len(data), FRAME_BYTES):
        yield {"b": data[i:i + FRAME_BYTES]}


# ---------------------------------------------------------------- 入口
def home(a, _m, device):
    ts = a.tasks()
    return {"user": a.user, "name": a.row.get("display") or a.user, "admin": a.admin, "boot": BOOT, "phone": device["name"],
            "console": a.srv.branding()["product"], "nodes": {n["id"]: n["name"] for n in a.nodes()},
            "tasks": [task_brief(t) for t in ts[:30]], "screen": device["id"] in SCREENS}


BOOT = secrets.token_hex(8)        # 主控台重開過沒有：重開過就不能自動重送，編號的紀錄已經不在
SIMPLE = {"places": places, "task.start": task_start, "task.say": task_say, "task.approve": task_approve, "task.stop": task_stop,
          "task.file": task_file, "chat.list": chat_list, "chat.get": chat_get, "chat.image": chat_image, "chat.send": chat_send, "chat.stop": chat_stop}
LIVE = {"task.watch": task_watch, "chat.follow": chat_follow}


def bye(a, _m, device):
    """手機上按「移除這支手機」：只能移除自己。"""
    screen_stop(a.audit, device["id"])
    a.srv.PHONES.revoke(a.user, device["id"])
    a.audit("phone.revoke", device["id"][:12], True, {"phone": device["name"]})
    return {"ok": True}


DEVICE = {"home": home, "screen.shot": screen_shot, "bye": bye}


def handle(a, msg, device, alive):
    """手機的一個要求 → dict或逐段產生的dict。alive()在等待途中重查這支手機還能不能用，不能就丟例外。"""
    op = msg.get("op")
    if not isinstance(op, str):
        raise Bad("手機上沒有這個功能", 404)
    if op in SIMPLE:
        return SIMPLE[op](a, msg)
    if op in LIVE:
        return LIVE[op](a, msg, alive)
    if op in DEVICE:
        return DEVICE[op](a, msg, device)
    raise Bad("手機上沒有這個功能", 404)


def chat_target(model):
    """Agent的模型寫法 → 對話的寫法（設定頁存的是這一種）。"""
    return f"slot:{model['node']}:{model['slot']}" if model["kind"] == "local" else f"prov:{model['id']}" + (f"|{quote(model['model'], safe='')}" if model.get("model") else "")


def final_text(t):
    return schedules.strip_think(t.summary or "") or ("工作完成了。" if t.state == "done" else t.error or "工作停下來了。")
