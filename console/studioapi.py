"""畫圖與影片的對外API（OpenAI 相容）：請求檢查、排隊、回應格式。

走加密入口的同一個網址與同一把個人金鑰；管理者要先在畫圖、影片頁打開，金鑰也要勾「可以用畫圖與影片」。
一台機器一次只產一件，所以這裡替每台排一條隊：前一件（不管是網頁還是程式送的）產完才送下一件。
圖片等產好直接回；影片先回工作編號，之後查進度、下載 MP4、取消。工作只有建立它的那把金鑰看得到。
這個模組不碰網路與資料庫，要用到的都由 xconsole_server 傳進來。
"""
import base64
import json
import re
import secrets
import threading
import time

KINDS = ("image", "video")
BODY_MAX = 20 << 20                 # 一次請求的本文：改圖最多 4 張，每張 4 MB
IMAGE_MAX = 4 << 20
COUNT_MAX, EDIT_IMAGES = 10, 4
PROMPT_MAX = 2000
SECS_MAX = 20
IMAGE_WAIT = 900                    # 圖片從送出到產好（含排隊）最多等多久
JOB_SECS = 2 * 3600                 # 一件最多產多久，超過就取消，免得卡住後面的
PENDING_PER_KEY, PENDING_ALL = 4, 40
VIDEO_KEEP, VIDEO_TTL = 20, 7 * 86400
LOST_SECS = 300                     # 產到一半連不上那台，多久算失敗
VIDEO_RX = re.compile(r"videos/(video_[0-9a-f]{24})(?:/(content|cancel))?")
MAGIC = ((b"\x89PNG\r\n\x1a\n", "png"), (b"\xff\xd8\xff", "jpg"), (b"RIFF", "webp"))


class Bad(ValueError):
    """請求不對：code 是 HTTP 狀態碼，typ 是 OpenAI 格式的錯誤類型。"""

    def __init__(self, msg, code=400, typ="invalid_request"):
        super().__init__(msg)
        self.code, self.typ = code, typ


def route(sub):
    """/v1/ 後面那一段 → (動作, 種類, 影片編號, 允許的方法)；不是畫圖影片的回 None。"""
    if sub in ("images/generations", "images/edits"):
        return sub.split("/")[1], "image", None, ("POST",)
    if sub == "videos":
        return "videos", "video", None, ("GET", "POST")
    m = VIDEO_RX.fullmatch(sub)
    if m:
        return m.group(2) or "video", "video", m.group(1), {"content": ("GET",), "cancel": ("POST",)}.get(m.group(2), ("GET", "DELETE"))
    return None


def parse_form(ctype, raw):
    """multipart/form-data → ({欄位: 文字}, [(欄位, 位元組)])。只認檔案內容，不理會對方寫的檔名與型別。"""
    m = re.search(r'boundary=(?:"([^"\r\n]{1,70})"|([^\s;"]{1,70}))', ctype or "")
    if not m:
        raise Bad("multipart 的格式不對：沒有 boundary")
    sep = b"--" + (m.group(1) or m.group(2)).encode("latin-1", "replace")
    fields, files = {}, []
    for chunk in (b"\r\n" + raw).split(b"\r\n" + sep)[1:33]:
        if chunk.startswith(b"--"):
            break
        head, ok, data = chunk.partition(b"\r\n\r\n")
        name = re.search(rb'name="([\w\[\]-]{1,40})"', head)
        if not ok or not name:
            raise Bad("multipart 的格式不對")
        key = name.group(1).decode().replace("[]", "")
        if b"filename" in head:
            files.append((key, data))
        elif len(data) <= 16384:
            fields[key] = data.decode("utf-8", "replace")
        else:
            raise Bad(f"{key} 太長")
    return fields, files


def image_b64(data):
    """圖片的位元組 → 交給代理的 base64。看檔頭判斷，不信對方寫的型別。"""
    if len(data) > IMAGE_MAX:
        raise Bad("圖片最大 4 MB", 413)
    if not any(data.startswith(m) and (ext != "webp" or data[8:12] == b"WEBP") for m, ext in MAGIC):
        raise Bad("圖片只收 PNG、JPEG、WebP")
    return base64.b64encode(data).decode()


def image_arg(v):
    """JSON 裡的圖片：data URL 或 base64。網址一律不收，這台不替外面的程式去抓檔案。"""
    if isinstance(v, dict):
        v = v.get("image_url") or v.get("b64_json")
    if not isinstance(v, str) or v[:64].lstrip()[:6].lower().startswith(("http:", "https:")):
        raise Bad("圖片要直接放在請求裡（data URL、base64，或用 multipart 上傳），不收網址")
    try:
        return image_b64(base64.b64decode(v.split(",", 1)[1] if v.startswith("data:") else v, validate=True))
    except Bad:
        raise
    except ValueError:
        raise Bad("圖片不是有效的 base64") from None


def num(body, key, kind, lo, hi, default=None):
    v = body.get(key)
    if v in (None, "", "auto"):
        return default
    try:
        if isinstance(v, bool):
            raise ValueError
        v = kind(v)
    except (TypeError, ValueError):
        raise Bad(f"{key} 要是數字") from None
    if not lo <= v <= hi:
        raise Bad(f"{key} 要在 {lo}～{hi} 之間")
    return v


def size_of(v, d):
    if v in (None, "", "auto"):
        return d.get("width") or 1024, d.get("height") or 1024
    m = re.fullmatch(r"(\d{2,4})[xX×](\d{2,4})", str(v))
    if not m or any(int(x) % 16 or not 64 <= int(x) <= 4096 for x in m.groups()):
        raise Bad("size 的格式是 寬x高，兩邊都要是 16 的倍數，例如 1024x1024")
    return int(m.group(1)), int(m.group(2))


def common(body, d):
    prompt = body.get("prompt")
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > PROMPT_MAX:
        raise Bad(f"prompt 要填，最多 {PROMPT_MAX} 字")
    neg = body.get("negative_prompt") or ""
    if not isinstance(neg, str) or len(neg) > 1000:
        raise Bad("negative_prompt 最多 1000 字")
    w, h = size_of(body.get("size"), d)
    out = {"prompt": prompt.strip(), "negative": neg, "width": w, "height": h, "seed": num(body, "seed", int, -1, 2 ** 31 - 1, -1)}
    for key, name, kind, lo, hi in (("steps", "steps", int, 1, 150), ("cfg", "guidance_scale", float, 0, 30)):
        v = num(body, name, kind, lo, hi)
        if v is not None:
            out[key] = v
    return out


def image_request(body, files, model, edit):
    """圖片的請求 → 交給代理的參數。"""
    if body.get("response_format") not in (None, "", "b64_json"):
        raise Bad("response_format 只支援 b64_json：圖片直接放在回應裡，這台不另外開放圖片網址")
    if body.get("stream") in (True, "true"):
        raise Bad("圖片不支援 stream")
    d = model.get("defaults") or {}
    out = {**common(body, d), "count": num(body, "n", int, 1, COUNT_MAX, 1)}
    if any(k == "mask" for k, _ in files) or body.get("mask"):
        raise Bad("不支援 mask：請直接在 prompt 寫要改哪裡")
    if not edit:
        if d.get("needs_image"):
            raise Bad(f"{model['id']} 只能改圖，請用 /v1/images/edits 並附上圖片")
        return out
    raw = body.get("image") or body.get("images") or []
    imgs = [image_b64(x) for k, x in files if k == "image"] + [image_arg(x) for x in (raw if isinstance(raw, list) else [raw])]
    top = EDIT_IMAGES if d.get("image") == "ref" else 1
    if not 1 <= len(imgs) <= top:
        raise Bad(f"{model['id']} 一次要附 1～{top} 張圖片" if top > 1 else f"{model['id']} 一次只能附一張圖片")
    out.update({"ref_images": imgs} if top > 1 else {"init_image": imgs[0]})
    return out


def video_request(body, files, model):
    d = model.get("defaults") or {}
    out = common(body, d)
    fps, step = d.get("fps") or 24, d.get("frame_step") or 8
    secs = num(body, "seconds", float, 0.5, SECS_MAX)
    if secs is not None:
        n = max(1, round(secs * fps / step))
        out["frames"] = n if step == 1 else n * step + 1
    imgs = [image_b64(x) for k, x in files if k == "input_reference"]
    if not imgs and body.get("input_reference"):
        imgs = [image_arg(body["input_reference"])]
    if len(imgs) > 1:
        raise Bad("input_reference 只收一張圖片")
    if imgs:
        out["init_image"] = imgs[0]
    elif d.get("needs_image"):
        raise Bad(f"{model['id']} 要附一張圖片（input_reference）")
    if body.get("end_image"):
        out["end_image"] = image_arg(body["end_image"])
    return out


def pick_model(models, name, kind, load):
    """models：[{node, id, title, kind, defaults}]，只含這把金鑰能用的。同一顆在好幾台時挑排隊最短的那台。"""
    if not isinstance(name, str) or not name:
        raise Bad("要帶 model")
    hit = [m for m in models if name in (m["id"], m["title"])]
    if not hit:
        raise Bad(f"沒有叫 {name[:80]} 的畫圖或影片模型；可用的請看 /v1/models", 404, "model_not_found")
    hit = [m for m in hit if m["kind"] == kind]
    if not hit:
        raise Bad(f"{name} 是{'影片' if kind == 'image' else '畫圖'}模型，不能用在這裡")
    return min(hit, key=lambda m: load(m["node"]))


def run_job(call, node, body, cancel, on=None, jid=None, max_secs=JOB_SECS, poll=2.0):
    """送一件給代理並等到結束。前一件還在產就等；已經送出去的帶 jid 接著等（主控台重新啟動後續做）。
    回 (成功, 代理那邊的工作 或 None, 錯誤訊息)。on(進度) 每次查詢叫一次。"""
    on = on or (lambda p: None)
    begin = time.time()
    while not jid:
        if cancel.is_set():
            return False, None, "已取消"
        if time.time() - begin > max_secs:
            return False, None, "等太久都輪不到，請稍後再試"
        code, out = call(node, "/sd/generate", "POST", body, timeout=120)
        if code == 200:
            jid = out["id"]
            on({"agent_job": jid, "state": "running"})
        elif code == 409 and isinstance(out, dict) and out.get("busy"):
            cancel.wait(poll)
        else:
            return False, None, admit_error(out)
    started, lost, asked = time.time(), None, False
    while True:
        late = time.time() - started > max_secs
        if (cancel.is_set() or late) and not asked:
            asked = call(node, f"/sd/jobs/{jid}/cancel", "POST", {}, timeout=30)[0] in (200, 404, 409)
        code, j = call(node, f"/sd/jobs/{jid}", timeout=30)
        if code == 404:
            return False, None, "這件在那台機器上被刪掉了"
        if code != 200:
            lost = lost or time.time()
            if time.time() - lost > LOST_SECS:
                return False, None, "產到一半連不上那台機器"
        else:
            lost = None
            if j.get("state") != "running":
                return j.get("state") == "done", j, None if j.get("state") == "done" else \
                    "產太久，已中止" if late else j.get("error") or "沒有產出"
            on({"agent_job": jid, "state": "running", "phase": j.get("phase"), "pct": progress(j)})
        time.sleep(poll)


def byte_range(header, size):
    """Range 標頭 → (起, 迄)。沒帶或看不懂回 None（整個檔送），超出檔尾丟 Bad(416)。"""
    m = re.fullmatch(r"bytes=(\d{0,15})-(\d{0,15})", (header or "").strip())
    if not m or not (m.group(1) or m.group(2)):
        return None
    a, b = m.groups()
    start, end = (int(a), min(int(b), size - 1) if b else size - 1) if a else (max(0, size - int(b)), size - 1)
    if start > end or start >= size:
        raise Bad("超出檔案的範圍", 416)
    return start, end


def admit_error(out):
    """代理擋下來的原因：准入的理由在 admit.reasons 裡，其他在 error。"""
    out = out if isinstance(out, dict) else {}
    return "；".join((out.get("admit") or {}).get("reasons") or []) or str(out.get("error") or "沒有產出")


def progress(j):
    total = max(1, (j.get("total") or 1) * (j.get("count") or 1))
    done = ((j.get("img") or 1) - 1) * (j.get("total") or 1) + (j.get("step") or 0)
    return min(99, int(100 * done / total))


class Queue:
    """每台機器一條隊。call(node, path, method, body, timeout)；save(job)、drop(id)、audit(job, 動作, 成功, 細節)。"""

    def __init__(self, call, save, drop, audit, poll=2.0):
        self.call, self.save, self.drop, self.audit, self.poll = call, save, drop, audit, poll
        self.jobs, self.lock = {}, threading.Condition()
        self.workers = set()

    def load(self, rows):
        """主控台啟動時接回：還沒送的繼續排，產到一半的接著等。"""
        with self.lock:
            for j in rows:
                self._arm(j)
            nodes = {j["node"] for j in self.jobs.values() if j["state"] in ("queued", "running")}
        for n in nodes:
            self._worker(n)

    def _arm(self, j):
        j.update(_cancel=threading.Event(), _done=threading.Event())
        if j["state"] not in ("queued", "running"):
            j["_done"].set()
        self.jobs[j["id"]] = j

    def waiting(self, node):
        with self.lock:
            return sum(1 for j in self.jobs.values() if j["node"] == node and j["state"] in ("queued", "running"))

    def add(self, key, by, model, kind, body):
        with self.lock:
            live = [j for j in self.jobs.values() if j["state"] in ("queued", "running")]
            if sum(1 for j in live if j["key"] == key) >= PENDING_PER_KEY:
                raise Bad(f"這把金鑰排隊中的工作已達上限（{PENDING_PER_KEY} 件），等前面的產完再送", 429, "rate_limited")
            if len(live) >= PENDING_ALL:
                raise Bad("排隊的工作太多，請稍後再試", 429, "rate_limited")
            j = {"id": "video_" + secrets.token_hex(12), "key": key, "by": by, "node": model["node"], "model": model["id"], "kind": kind,
                 "body": {**body, "model": model["id"], "by": by}, "state": "queued", "pct": 0, "created": time.time(), "agent_job": None,
                 "error": None, "width": body["width"], "height": body["height"],
                 "secs": round((body.get("frames") or (model.get("defaults") or {}).get("frames") or 0) / ((model.get("defaults") or {}).get("fps") or 24), 1)}
            self._arm(j)
        self._keep(j)
        self._worker(j["node"])
        return j

    def _keep(self, j):
        if j["kind"] == "video":                # 圖片產好就直接回給對方，不留紀錄
            self.save({k: v for k, v in j.items() if not k.startswith("_")})

    def _worker(self, node):
        with self.lock:
            if node in self.workers:
                return
            self.workers.add(node)
        threading.Thread(target=self._loop, args=(node,), daemon=True).start()

    def _loop(self, node):
        while True:
            with self.lock:
                mine = sorted((j for j in self.jobs.values() if j["node"] == node and j["state"] in ("queued", "running")),
                              key=lambda j: (j["state"] != "running", j["created"]))
                if not mine:
                    self.workers.discard(node)
                    return
                j = mine[0]
                j["_live"] = True
            try:
                self._one(j)
            except Exception as ex:  # noqa: BLE001  # 一件出錯不能讓後面的都不動
                print(f"對外畫圖影片 {j['id']} 出錯：{ex}", flush=True)
                self._finish(j, "failed", "主控台處理這件時出錯，請再送一次")

    def _one(self, j):
        saved = [None]

        def on(p):
            j.update({k: v for k, v in p.items() if v is not None})
            if p.get("agent_job") and saved[0] != p["agent_job"]:
                saved[0] = p["agent_job"]
                j["body"] = {}                  # 已經交給代理：提示詞與圖片不再多留一份
                self._keep(j)
        ok, got, err = run_job(self.call, j["node"], j["body"], j["_cancel"], on, j.get("agent_job"), poll=self.poll)
        if ok:
            j["outputs"] = len(got.get("outs") or [got.get("out")])
        self._finish(j, "done" if ok else "cancelled" if j["_cancel"].is_set() else "failed", None if ok else err)

    def _finish(self, j, state, err):
        j.update(state=state, pct=100 if state == "done" else j["pct"], error=err, ended=time.time(), body={})
        self._keep(j)
        j["_done"].set()
        self.audit(j, state, state == "done", {"message": err})
        if j["kind"] == "image" and state != "done":
            self.forget(j)
        self.sweep(j["key"])

    def sweep(self, key):
        """每把金鑰留最近幾支影片，太舊的也刪：作品存在那台機器上，不能一直堆。"""
        with self.lock:
            old = sorted((j for j in self.jobs.values() if j["key"] == key and j["kind"] == "video" and j["_done"].is_set()),
                         key=lambda j: j["created"], reverse=True)
        for i, j in enumerate(old):
            if i >= VIDEO_KEEP or time.time() - j["created"] > VIDEO_TTL:
                self.forget(j)

    def get(self, key, vid):
        """只拿得到自己的；別把金鑰的工作跟不存在回一樣的錯，猜不出有沒有這件。"""
        with self.lock:
            j = self.jobs.get(vid)
        if not j or j["key"] != key or j["kind"] != "video":
            raise Bad("沒有這支影片", 404, "not_found")
        return j

    def list(self, key):
        with self.lock:
            return sorted((j for j in self.jobs.values() if j["key"] == key and j["kind"] == "video"), key=lambda j: j["created"], reverse=True)

    def cancel(self, j):
        if j["_done"].is_set():
            return False
        j["_cancel"].set()
        with self.lock:
            waiting = not j.get("_live")
        if waiting:                              # 還沒輪到：不必等前面那件產完才算取消
            self._finish(j, "cancelled", "已取消")
        return True

    def forget(self, j):
        """連同那台機器上的作品一起刪。"""
        self.cancel(j)
        with self.lock:
            self.jobs.pop(j["id"], None)
        self.drop(j["id"])
        if j.get("agent_job"):
            threading.Thread(target=self._erase, args=(j,), daemon=True).start()

    def _erase(self, j):
        j["_done"].wait(120)
        self.call(j["node"], f"/sd/jobs/{j['agent_job']}/delete", "POST", {}, timeout=60)

    def drop_key(self, keys):
        with self.lock:
            mine = [j for j in self.jobs.values() if j["key"] in keys]
        for j in mine:
            self.forget(j)
        return len(mine)


STATES = {"queued": "queued", "running": "in_progress", "done": "completed", "failed": "failed", "cancelled": "cancelled"}


def video_public(j, position=None):
    return {"id": j["id"], "object": "video", "model": j["model"], "status": STATES[j["state"]], "progress": j["pct"],
            "created_at": int(j["created"]), "completed_at": int(j["ended"]) if j.get("ended") else None,
            "size": f"{j['width']}x{j['height']}", "seconds": str(j["secs"]),
            **({"queue_position": position} if position is not None else {}),
            "error": {"code": "generation_failed", "message": j["error"]} if j["error"] and j["state"] == "failed" else None}


def decode_doc(raw):
    """存檔讀回來：少了必要欄位的（舊格式、壞掉）就不要。"""
    j = json.loads(raw)
    return j if isinstance(j, dict) and {"id", "key", "node", "model", "state", "kind", "pct", "created", "width", "height", "secs"} <= set(j) else None
