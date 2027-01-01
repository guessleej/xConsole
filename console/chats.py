"""對話紀錄：驗證、加密落地、搜尋。伺服器只負責接線（xconsole_server.py 的 /api/chats*）。

存法：一則對話一列，訊息整包 JSON 以 AES-256-GCM 加密（enc:v1:）後存進 SQLite；
使用者附的圖拆出來另存（同樣加密），訊息裡只留 "blob:<id>"，列表與搜尋不必把圖解開。
搜尋要解密才比得到內容：每人最多 500 則，逐則解開比對的成本可以接受（換來內容不以明文落地）。
"""
import base64
import binascii
import hashlib
import json
import re
import secrets

CHAT_ID_RX = re.compile(r"[0-9a-f]{12}")
BLOB_ID_RX = re.compile(r"[0-9a-f]{16}")
DATA_URL_RX = re.compile(r"data:(image/(?:png|jpeg|webp));base64,([A-Za-z0-9+/=\s]+)")
NODE_RX = re.compile(r"[\w.-]{1,64}")
JOB_RX = re.compile(r"[0-9a-f]{8}")
IMG_MAX = 6 * 1024 * 1024          # 單張附圖解碼後上限
IMGS_PER_MSG = 6                   # 一則訊息最多附幾張圖
STEPS_MAX = 40                     # 一則回答存幾個工具步驟
CHAT_MAX = 32 * 1024 * 1024        # 一則對話整包（不含附圖）上限
TEXT_MAX = 400_000
DOC_MAX = 600_000                  # 附件存多少字（extract.MAX_CHARS）；送給模型多少依它的上下文另外算
MAX_MSGS = 400
KEEP_PER_USER = 500
BLOB_PER_CHAT = 256 * 1024 * 1024          # 一則對話的附圖總量（密文）
BLOB_PER_USER = 2 * 1024 * 1024 * 1024     # 一個人全部對話的附圖總量（密文）：不讓一個帳號把主控台的磁碟塞滿

# 對話設定：鍵、型別、範圍。第三方 API 只轉送 OPENAI_STD 這幾個（其他是 llama.cpp 的擴充，送過去可能被拒）
SETTINGS = {
    "temperature": (float, 0, 2), "top_p": (float, 0, 1), "top_k": (int, 0, 1000), "min_p": (float, 0, 1),
    "repeat_penalty": (float, 0.5, 2), "presence_penalty": (float, -2, 2), "max_tokens": (int, 1, 131072),
    "seed": (int, -1, 2 ** 31 - 1),
}
THINK_LEVELS = ("off", "low", "medium", "high")      # 思考強度；沒有這個鍵＝照模型自己的預設
KBS_MAX = 10                       # 一則對話最多同時查幾個知識庫
CITES_MAX = 12
GEN_MAX = 8                        # 一次最多產幾張圖
OPENAI_STD = ("temperature", "top_p", "presence_penalty", "max_tokens", "seed")


TOOL_KINDS = ("file_write", "command")
MCP_KIND_RX = re.compile(r"mcp:[0-9a-f]{12}")      # 「這次對話不再詢問」MCP服務是以服務為單位記的


def tool_kind_ok(k):
    return isinstance(k, str) and (k in TOOL_KINDS or bool(MCP_KIND_RX.fullmatch(k)))
CATEGORY_MAX = 40
TAG_MAX = 30
TAGS_MAX = 10


class Bad(ValueError):
    pass


def _s(v, limit, name):
    if v is None:
        return None
    if not isinstance(v, str):
        raise Bad(f"{name} 要是文字")
    if len(v) > limit:
        raise Bad(f"{name} 太長（上限 {limit:,} 字）")
    return v


def sampling(body, only=None):
    """從請求本文挑出取樣參數並檢查範圍。回 dict（只含有給的鍵）；範圍不對丟 Bad。
    only：只收這幾個鍵（第三方 API 用 OPENAI_STD）。"""
    out = {}
    for k, (typ, lo, hi) in SETTINGS.items():
        if only is not None and k not in only:
            continue
        v = body.get(k)
        if v is None or v == "":
            continue
        if isinstance(v, bool):
            raise Bad(f"{k} 要是數字")
        try:
            v = typ(v) if typ is float else int(v) if float(v) == int(float(v)) else None
        except (TypeError, ValueError, OverflowError):
            v = None
        if v is None:
            raise Bad(f"{k} 要是{'整數' if typ is int else '數字'}")
        if not lo <= v <= hi:
            raise Bad(f"{k} 要在 {lo}～{hi} 之間")
        out[k] = v
    return out


def clean_settings(st):
    if st is None:
        return {}
    if not isinstance(st, dict):
        raise Bad("對話設定格式不對")
    out = sampling(st)
    sysp = _s(st.get("system"), 8000, "系統提示詞")
    if sysp:
        out["system"] = sysp
    if st.get("tools") is True:
        out["tools"] = True
    if st.get("think") in THINK_LEVELS:
        out["think"] = st["think"]
    elif isinstance(st.get("think"), bool):
        out["think"] = "medium" if st["think"] else "off"        # 以前只有開與關
    if isinstance(st.get("kbs"), list):
        out["kbs"] = list(dict.fromkeys(x for x in st["kbs"][:50] if isinstance(x, str) and CHAT_ID_RX.fullmatch(x)))[:KBS_MAX]
    if isinstance(st.get("tool_allow"), list):
        # 「本次對話不再詢問同類操作」勾過的類別（寫檔、執行指令、某個MCP服務）
        out["tool_allow"] = sorted({x for x in st["tool_allow"][:60] if tool_kind_ok(x)})
    return out


def _clean_alt(a):
    if not isinstance(a, dict):
        raise Bad("回答版本格式不對")
    return {**{k: v for k, v in (("content", _s(a.get("content"), TEXT_MAX, "回答")),
                                 ("reasoning", _s(a.get("reasoning"), TEXT_MAX, "思考過程")),
                                 ("stat", _s(a.get("stat"), 300, "統計"))) if v is not None}, **_flags(a)}


def _clean_cite(c):
    """一筆出處：編號、哪個知識庫的哪個檔第幾段、那一段的原文（檔案刪掉後還看得到當時引用的內容）。"""
    if not isinstance(c, dict) or not isinstance(c.get("n"), int) or isinstance(c["n"], bool) or not 1 <= c["n"] <= 999:
        raise Bad("出處格式不對")
    at = c.get("at")
    if not all(isinstance(c.get(k), str) and CHAT_ID_RX.fullmatch(c[k]) for k in ("kb", "doc")) \
            or not isinstance(at, int) or isinstance(at, bool) or at < 0:
        raise Bad("出處格式不對")
    return {"n": c["n"], "kb": c["kb"], "doc": c["doc"], "at": at,
            **{k: v for k, lim in (("kb_name", 60), ("name", 200), ("page", 80), ("head", 120), ("text", 4000)) if (v := _s(c.get(k), lim, "出處"))}}


def _flags(m):
    """回答共用的附帶資訊：出處、查知識庫的結果、有沒有被截斷或中斷。"""
    out = {}
    cites = m.get("cites")
    if cites:
        if not isinstance(cites, list) or len(cites) > CITES_MAX:
            raise Bad("出處格式不對")
        out["cites"] = [_clean_cite(c) for c in cites]
    v = _s(m.get("kb_note"), 400, "知識庫說明")
    if v:
        out["kb_note"] = v
    if m.get("cut") in ("length", "stopped", "lost"):
        out["cut"] = m["cut"]
    return out


def _clean_gen(g):
    if not isinstance(g, dict):
        raise Bad("畫圖結果格式不對")
    node, job = g.get("node"), g.get("job")
    if not isinstance(node, str) or not NODE_RX.fullmatch(node):
        raise Bad("畫圖結果的機器不對")
    if job is not None and (not isinstance(job, str) or not JOB_RX.fullmatch(job)):
        raise Bad("畫圖結果的工作編號不對")
    kind = g.get("kind")
    if kind not in ("image", "video"):
        raise Bad("畫圖結果的種類不對")
    count = g.get("count", 1)
    if not isinstance(count, int) or isinstance(count, bool) or not 1 <= count <= GEN_MAX:
        raise Bad("張數不對")
    out = {"node": node, "kind": kind, "count": count}
    if job:
        out["job"] = job
    for k, lim in (("prompt", 2000), ("model", 120), ("title", 200), ("state", 20), ("error", 1000), ("asked", 2000), ("note", 200)):
        v = _s(g.get(k), lim, k)
        if v:
            out[k] = v
    if g.get("edit") is True:
        out["edit"] = True
    # 接著改上一張圖：記住是改哪一件，重新產生時才找得到原圖（只存機器與工作編號，不存圖）
    base = g.get("base")
    if base is not None:
        if not (isinstance(base, dict) and isinstance(base.get("node"), str) and NODE_RX.fullmatch(base["node"])
                and isinstance(base.get("job"), str) and JOB_RX.fullmatch(base["job"])):
            raise Bad("改圖來源的格式不對")
        out["base"] = {"node": base["node"], "job": base["job"]}
    return out


def _clean_computer(cp):
    """對話裡的「操作電腦」那一則：只存任務摘要與步驟文字，截圖不存。"""
    if not isinstance(cp, dict):
        raise Bad("操作電腦的紀錄格式不對")
    node, task = cp.get("node"), cp.get("task")
    if not isinstance(node, str) or not NODE_RX.fullmatch(node) or (task is not None and not (isinstance(task, str) and CHAT_ID_RX.fullmatch(task))):
        raise Bad("操作電腦的紀錄格式不對")
    out = {"node": node, **({"task": task} if task else {})}
    for k, lim in (("goal", 2000), ("state", 20), ("result", 4000), ("error", 1000), ("model", 200)):
        v = _s(cp.get(k), lim, k)
        if v:
            out[k] = v
    st = cp.get("steps")
    if isinstance(st, int) and not isinstance(st, bool) and 0 <= st <= 1000:
        out["steps"] = st
    log = cp.get("log") or []
    if not isinstance(log, list):
        raise Bad("操作電腦的紀錄格式不對")
    out["log"] = [{"type": str(x.get("type") or "")[:12], "text": str(x.get("text") or "")[:500]}
                  for x in log[-60:] if isinstance(x, dict)]
    return out


def _clean_img(img, i, k, new):
    """已存過的回"blob:<id>"；新的圖先占位（回None），存好拿到id再填回第i則（k＝在images清單裡的位置）。"""
    if img.startswith("blob:") and BLOB_ID_RX.fullmatch(img[5:]):
        return img
    mt = DATA_URL_RX.fullmatch(img)
    if not mt:
        raise Bad("附圖只收 PNG、JPEG、WebP")
    try:
        raw = base64.b64decode(mt.group(2), validate=False)
    except (binascii.Error, ValueError) as exc:
        raise Bad("附圖內容壞了") from exc
    if len(raw) > IMG_MAX:
        raise Bad("附圖最大 6 MB")
    new.append((i, k, mt.group(1), raw))
    return None


def _clean_step(x):
    """對話工具的一步：工具名稱、參數摘要、有沒有出錯或被拒絕。只存文字，不存工具回的內容。"""
    if not isinstance(x, dict):
        raise Bad("工具步驟格式不對")
    out = {"tool": (_s(x.get("tool"), 80, "工具名稱") or "").strip()}
    for k, lim in (("label", 80), ("args", 600), ("error", 300)):
        v = x.get(k)
        if v is not None and not isinstance(v, str):
            v = json.dumps(v, ensure_ascii=False)
        v = (_s(v, 100_000, k) or "")[:lim]
        if v:
            out[k] = v
    if x.get("denied") is True:
        out["denied"] = True
    return out


def msg_refs(msgs):
    """訊息裡引用到的附圖編號（單張的image與多張的images都算）。"""
    out = set()
    for m in msgs:
        for ref in [m.get("image")] + list(m.get("images") or []):
            if isinstance(ref, str) and ref.startswith("blob:"):
                out.add(ref[5:])
    return out


def clean_msgs(msgs):
    """回 (乾淨的訊息, 新附圖 [(第幾則, images裡第幾張或None, mime, bytes)])。新附圖先占位，存好拿到 id 再填回去。"""
    if not isinstance(msgs, list) or len(msgs) > MAX_MSGS:
        raise Bad(f"訊息格式不對（最多 {MAX_MSGS} 則）")
    out, new = [], []
    for i, m in enumerate(msgs):
        if not isinstance(m, dict) or m.get("role") not in ("user", "assistant"):
            raise Bad("訊息格式不對")
        c = {"role": m["role"], "content": _s(m.get("content"), TEXT_MAX, "訊息") or ""}
        for k, lim in (("reasoning", TEXT_MAX), ("stat", 300), ("error", 1000)):
            v = _s(m.get(k), lim, k)
            if v:
                c[k] = v
        img = m.get("image")
        if isinstance(img, str) and img:
            c["image"] = _clean_img(img, i, None, new)
        elif img:
            raise Bad("附圖格式不對")
        imgs = m.get("images")
        if imgs is not None:
            if not isinstance(imgs, list) or not imgs or len(imgs) > IMGS_PER_MSG:
                raise Bad(f"一則最多附 {IMGS_PER_MSG} 張圖")
            if not all(isinstance(x, str) and x for x in imgs):
                raise Bad("附圖格式不對")
            c["images"] = [_clean_img(x, i, k, new) for k, x in enumerate(imgs)]
        c.update(_flags(m))
        if m.get("image_lost") is True:
            c["image_lost"] = True
        if m.get("tool_img") is True and "image" in c:
            c["tool_img"] = True              # 這張圖是工具回傳的，不是使用者附的：下一輪不當成附圖送給模型
        docs = m.get("docs")
        if docs:
            if not isinstance(docs, list) or len(docs) > 5:
                raise Bad("一則最多附 5 個檔案")
            c["docs"] = []
            for d in docs:
                if not isinstance(d, dict):
                    raise Bad("附件格式不對")
                dd = {"name": _s(d.get("name"), 200, "附件名稱") or "附件"}
                t = _s(d.get("text"), DOC_MAX, "附件內容")
                if t:
                    dd["text"] = t
                for k in ("truncated", "lost"):
                    if d.get(k) is True:
                        dd[k] = True
                for k in ("chars", "full", "sent"):          # 存下來的字數、原檔字數、上次真的送給模型的字數
                    if isinstance(d.get(k), int) and not isinstance(d[k], bool) and d[k] >= 0:
                        dd[k] = d[k]
                c["docs"].append(dd)
        steps = m.get("steps")
        if steps:
            if not isinstance(steps, list):
                raise Bad("工具步驟格式不對")
            c["steps"] = [_clean_step(x) for x in steps[-STEPS_MAX:]]
        alts = m.get("alts")
        if alts:
            if not isinstance(alts, list) or len(alts) > 10:
                raise Bad("回答版本最多 10 個")
            c["alts"] = [_clean_alt(a) for a in alts]
            alt = m.get("alt", len(c["alts"]) - 1)
            c["alt"] = alt if isinstance(alt, int) and not isinstance(alt, bool) and 0 <= alt < len(c["alts"]) else len(c["alts"]) - 1
        if m.get("gen"):
            c["gen"] = _clean_gen(m["gen"])
        if m.get("computer"):
            c["computer"] = _clean_computer(m["computer"])
        out.append(c)
    return out, new


def clean_summary(sm):
    if not sm:
        return None
    if not isinstance(sm, dict):
        raise Bad("摘要格式不對")
    upto = sm.get("upto")
    if not isinstance(upto, int) or isinstance(upto, bool) or upto < 0:
        raise Bad("摘要格式不對")
    return {"text": _s(sm.get("text"), 60_000, "摘要") or "", "upto": upto}


def save(store, seal, user, body, revive=False):
    """存一則對話。回 (碼, 結果)。新附圖存成獨立的加密 blob，訊息裡換成 "blob:<id>"。
    revive：使用者自己匯入的，管理者清除過的編號也可以再用。"""
    try:
        cid = body.get("id")
        if cid is None:
            cid = secrets.token_hex(6)
        elif not isinstance(cid, str) or not CHAT_ID_RX.fullmatch(cid):
            raise Bad("對話編號不對")
        title = (_s(body.get("title"), 200, "標題") or "新對話").strip()[:80] or "新對話"
        target = _s(body.get("target"), 200, "模型") or ""
        msgs, new = clean_msgs(body.get("msgs") or [])
        settings = clean_settings(body.get("settings"))
        summary = clean_summary(body.get("summary"))
    except Bad as exc:
        return 400, {"error": str(exc)}
    owner = store.chat_owner(cid)
    if owner is not None and owner != user:
        return 404, {"error": "沒有這則對話"}
    if owner is None and not revive and store.chat_gone(cid):
        return 410, {"error": "管理者已清除這台的對話，這則不再存回去", "cleared": True}
    base = body.get("base")
    if owner is not None and isinstance(base, (int, float)) and store.chat_get(user, cid)["updated"] != base:
        return 409, {"error": "這則對話在別的地方（例如手機）有新的內容，先讀回來再存", "stale": True}
    if new:
        add = sum(len(raw) for *_, raw in new) * 4 // 3 + 64 * len(new)     # 密文是 base64，約 4/3 倍
        if store.blob_bytes(user, cid) + add > BLOB_PER_CHAT:
            return 413, {"error": "這則對話的附圖已經太多（上限 256 MB），請開新對話"}
        if store.blob_bytes(user) + add > BLOB_PER_USER:
            return 413, {"error": "你存的對話附圖總共超過 2 GB，請先刪掉一些舊對話"}
    have = store.blob_ids(user, cid)
    if msg_refs(msgs) - have:
        return 400, {"error": "訊息引用了不存在的附圖"}
    placed = {}
    for i, k, mime, raw in new:
        bid = secrets.token_hex(8)
        store.blob_put(user, cid, bid, mime, seal(raw))
        if k is None:
            msgs[i]["image"] = "blob:" + bid
            placed[str(i)] = msgs[i]["image"]
        else:
            msgs[i]["images"][k] = "blob:" + bid
            placed[f"{i}.{k}"] = msgs[i]["images"][k]
    refs = msg_refs(msgs)
    doc = {"msgs": msgs, "settings": settings, **({"summary": summary} if summary else {})}
    raw = json.dumps(doc, ensure_ascii=False).encode()
    if len(raw) > CHAT_MAX:
        return 413, {"error": "這則對話太大了（上限 32 MB）；請開新對話"}
    if not store.chat_put(user, {"id": cid, "title": seal(title.encode()), "target": target, "n_msgs": len(msgs), "body": seal(raw)},
                          keep=KEEP_PER_USER):
        return 404, {"error": "沒有這則對話"}
    store.blob_gc(user, cid, refs)
    row = store.chat_get(user, cid)
    return 200, {"id": cid, "title": title, "updated": row["updated"], "created": row["created"],
                 "images": placed}


def load(store, unseal, user, cid):
    if not isinstance(cid, str) or not CHAT_ID_RX.fullmatch(cid):
        return 404, {"error": "沒有這則對話"}
    row = store.chat_get(user, cid)
    if not row:
        return 404, {"error": "沒有這則對話"}
    doc = json.loads(unseal(row["body"])) if row["body"] else {"msgs": []}
    return 200, {k: row[k] for k in ("id", "target", "created", "updated")} | {"title": open_title(unseal, row["title"]),
                                                                            "fav": bool(row.get("fav"))} | open_labels(unseal, row.get("labels")) | doc


def open_labels(unseal, t):
    """{"category": 文字, "tags": [文字…]}；讀不到就當沒有。"""
    if t and t.startswith("enc:v1:"):
        try:
            d = json.loads(unseal(t))
            return {"category": str(d.get("category") or ""), "tags": [str(x) for x in d.get("tags") or []]}
        except Exception:  # noqa: BLE001
            pass
    return {"category": "", "tags": []}


def clean_labels(body):
    """回 (分類, 標籤清單)；沒給的回None。格式不對丟Bad。"""
    cat = tags = None
    if "category" in body:
        cat = _s(body.get("category") or "", 200, "分類").strip()
        if len(cat) > CATEGORY_MAX:
            raise Bad(f"分類最多{CATEGORY_MAX}字")
    if "tags" in body:
        raw = body.get("tags") or []
        if not isinstance(raw, list) or len(raw) > TAGS_MAX:
            raise Bad(f"標籤最多{TAGS_MAX}個")
        tags = []
        for x in raw:
            x = _s(x, 200, "標籤")
            x = (x or "").strip().lstrip("#")
            if len(x) > TAG_MAX:
                raise Bad(f"每個標籤最多{TAG_MAX}字")
            if x and x not in tags:
                tags.append(x)
    return cat, tags


def meta(store, seal, unseal, user, cid, body):
    """改一則對話的收藏、分類、標籤。回 (碼, 結果)。"""
    if not isinstance(cid, str) or not CHAT_ID_RX.fullmatch(cid):
        return 404, {"error": "沒有這則對話"}
    row = store.chat_get(user, cid)
    if not row:
        return 404, {"error": "沒有這則對話"}
    fav = body.get("fav")
    if fav is not None and not isinstance(fav, bool):
        return 400, {"error": "收藏要是true或false"}
    try:
        cat, tags = clean_labels(body)
    except Bad as exc:
        return 400, {"error": str(exc)}
    lab = open_labels(unseal, row.get("labels"))
    if cat is not None:
        lab["category"] = cat
    if tags is not None:
        lab["tags"] = tags
    sealed = None
    if cat is not None or tags is not None:
        sealed = seal(json.dumps(lab, ensure_ascii=False).encode()) if (lab["category"] or lab["tags"]) else ""
    store.chat_meta(user, cid, fav=fav, labels=sealed)
    return 200, {"id": cid, "fav": bool(row.get("fav")) if fav is None else fav, **lab}


def open_title(unseal, t):
    if t and t.startswith("enc:v1:"):
        try:
            return unseal(t).decode()
        except Exception:  # noqa: BLE001
            return "（標題讀不到）"
    return t or "新對話"


def _snippet(text, q, width=60):
    i = text.lower().find(q)
    if i < 0:
        return None
    a = max(0, i - width // 2)
    return ("…" if a else "") + text[a:a + width].replace("\n", " ") + ("…" if a + width < len(text) else "")


def listing(store, unseal, user, q=""):
    q = (q or "").strip().lower()[:100]
    rows = store.chat_list(user, with_body=bool(q))
    out = []
    for r in rows:
        item = {k: r[k] for k in ("id", "target", "n_msgs", "created", "updated")}
        item["title"] = open_title(unseal, r["title"])
        item["fav"] = bool(r.get("fav"))
        item.update(open_labels(unseal, r.get("labels")))
        if q:
            hit = q in item["title"].lower() or q in item["category"].lower() or any(q in t.lower() for t in item["tags"])
            snip = None
            if r.get("body"):
                try:
                    doc = json.loads(unseal(r["body"]))
                except Exception:  # noqa: BLE001  # 壞掉的一則不擋整個列表
                    doc = {"msgs": []}
                for m in doc.get("msgs", []):
                    texts = [m.get("content") or ""] + [x for d in m.get("docs", []) for x in (d.get("name") or "", d.get("text") or "")]
                    for t in texts:
                        snip = _snippet(t, q)
                        if snip:
                            break
                    if snip:
                        break
            if not hit and not snip:
                continue
            if snip:
                item["snippet"] = snip
        out.append(item)
    return {"items": out, "limit": KEEP_PER_USER}


def blob(store, unseal, user, bid):
    if not isinstance(bid, str) or not BLOB_ID_RX.fullmatch(bid):
        return None
    b = store.blob_get(user, bid)
    if not b:
        return None
    return b["mime"], unseal(b["data"])


# ---------------------------------------------------------------- 思考強度：第三方API各家的寫法不同
THINK_REJECT_RX = re.compile(r"reason|think|effort|budget|unrecognized|unknown|unsupported|extra (?:fields|inputs)|not permitted", re.I)


def provider_think(host, level, req):
    """把強度換成這家認得的參數，直接改req。回加了哪些鍵（對方不收時要拿掉重送）。"""
    host = (host or "").lower()
    if level not in THINK_LEVELS:
        return []
    if host == "openrouter.ai" or host.endswith(".openrouter.ai"):
        add = {"reasoning": {"enabled": False} if level == "off" else {"effort": level}}
    elif host == "deepseek.com" or host.endswith(".deepseek.com"):
        add = {"thinking": {"type": "disabled" if level == "off" else "enabled"}}
    elif host == "api.anthropic.com" or host.endswith(".anthropic.com"):
        budget = {"low": 1024, "medium": 4096, "high": 16384}.get(level)
        add = {"thinking": {"type": "enabled", "budget_tokens": budget} if budget else {"type": "disabled"}}
        if budget:
            # 思考的額度算在回答長度裡，而且思考時對方只收預設溫度
            req["max_tokens"] = max(req.get("max_tokens") or 0, budget + 8192)
            req.pop("temperature", None)
            req.pop("top_p", None)
    else:
        add = {"reasoning_effort": "none" if level == "off" else level}
    req.update(add)
    return list(add)


# ---------------------------------------------------------------- 常用的系統提示詞：每個人自己一份
PROMPTS_MAX = 50


def clean_prompts(rows):
    if not isinstance(rows, list) or len(rows) > PROMPTS_MAX:
        raise Bad(f"最多存{PROMPTS_MAX}組提示詞")
    out = []
    for r in rows:
        name, text = (str((r.get(k) if isinstance(r, dict) else "") or "").strip() for k in ("name", "text"))
        if not 1 <= len(name) <= 40 or re.search(r"[\x00-\x1f]", name):
            raise Bad("提示詞的名稱要1～40個字")
        if not text:
            raise Bad(f"「{name}」還沒寫內容")
        if any(x["name"] == name for x in out):
            raise Bad(f"已經有一組叫「{name}」，換個名稱")
        out.append({"name": name, "text": _s(text, 8000, "提示詞")})
    return out


def prompts_load(store, unseal, user):
    body = store.pref_get(user, "prompts")
    return json.loads(unseal(body)) if body else []


def prompts_save(store, seal, user, rows):
    try:
        rows = clean_prompts(rows)
    except Bad as exc:
        return 400, {"error": str(exc)}
    store.pref_put(user, "prompts", seal(json.dumps(rows, ensure_ascii=False).encode()))
    return 200, {"ok": True, "items": rows}


# ---------------------------------------------------------------- 匯入
IMPORT_ITEMS = 50                  # 一次請求最多幾則；多的由畫面分批送
IMPORT_TITLE = "匯入的對話"


def _part_text(parts):
    out = []
    for p in parts if isinstance(parts, list) else [parts]:
        if isinstance(p, str):
            out.append(p)
        elif isinstance(p, dict) and isinstance(p.get("text"), str):
            out.append(p["text"])
        elif isinstance(p, dict) and (p.get("content_type") == "image_asset_pointer" or p.get("type") in ("image_url", "input_image")):
            out.append("（這裡原本有一張圖，匯出檔沒有附上）")
    return "\n".join(x for x in out if x.strip())


def _from_tree(d):
    """OpenAI匯出的conversations.json：訊息是一棵樹（改過的問題、重新生成的回答各是一枝），照現在看到的那一枝走回開頭。"""
    tree = d["mapping"]
    nid = d.get("current_node")
    if nid not in tree:
        nid = next((k for k, v in reversed(list(tree.items())) if isinstance(v, dict) and not v.get("children")), None)
    path, seen = [], set()
    while nid in tree and nid not in seen:
        seen.add(nid)
        node = tree[nid] if isinstance(tree[nid], dict) else {}
        path.append(node.get("message"))
        nid = node.get("parent")
    msgs = []
    for m in reversed(path):
        role = ((m or {}).get("author") or {}).get("role")
        body = (m or {}).get("content") or {}
        if role not in ("user", "assistant") or not isinstance(body, dict) or body.get("content_type") not in ("text", "multimodal_text", "code"):
            continue
        if (m.get("metadata") or {}).get("is_visually_hidden_from_conversation"):
            continue
        text = _part_text(body.get("parts") if "parts" in body else [body.get("text")])
        if not text.strip():
            continue
        # 一次回答中間呼叫過工具會拆成好幾則，接成一則
        if msgs and msgs[-1]["role"] == role == "assistant":
            msgs[-1]["content"] += "\n\n" + text
        else:
            msgs.append({"role": role, "content": text})
    return msgs


def _from_ours(d):
    """我們自己匯出的JSON。附圖已經內嵌成資料網址；舊的匯出檔只有編號，標成看不到了。"""
    msgs = []
    for m in d.get("messages") or []:
        if not isinstance(m, dict):
            raise Bad("訊息格式不對")
        m = dict(m)
        pics = [x for x in (m.get("images") or []) if isinstance(x, str)] + ([m["image"]] if isinstance(m.get("image"), str) else [])
        if any(not x.startswith("data:") for x in pics):
            for k in ("image", "images", "tool_img"):
                m.pop(k, None)
            m["image_lost"] = True
        msgs.append(m)
    return msgs


def convert(d):
    """一則外來的對話 → {title, msgs, settings, summary, created, updated, labels, key}。看不懂丟Bad。"""
    if not isinstance(d, dict) or not isinstance(d.get("settings") or {}, dict):
        raise Bad("看不懂這個檔案的格式")
    settings, summary = {}, None
    if d.get("format") == "xconsole-chat":
        msgs, summary = _from_ours(d), d.get("summary")
        # 檔案可能是別人給的：工具開關、免詢問的核准與知識庫不跟著進來
        settings = {k: v for k, v in (d.get("settings") or {}).items() if k in SETTINGS or k in ("system", "think")}
    elif isinstance(d.get("mapping"), dict):
        msgs = _from_tree(d)
    elif isinstance(d.get("messages"), list):
        msgs, sysp = [], ""
        for m in d["messages"]:
            role = m.get("role") if isinstance(m, dict) else None
            text = _part_text(m.get("content")) if isinstance(m, dict) else ""
            if role in ("system", "developer") and not msgs:
                sysp = (sysp + "\n" + text).strip()
            elif role in ("user", "assistant") and text.strip():
                msgs.append({"role": role, "content": text})
        settings = {"system": sysp[:8000]} if sysp else {}
    else:
        raise Bad("看不懂這個檔案的格式")
    if not msgs:
        raise Bad("這則是空的")
    cut = len(msgs) > MAX_MSGS
    msgs = msgs[-MAX_MSGS:]
    if cut:
        summary = None                     # 摘要記的是第幾則，前面的拿掉就對不上了
    first = next((m.get("content") or "" for m in msgs if m.get("role") == "user"), "")
    title = str(d.get("title") or "").strip() or re.sub(r"\s+", " ", first)[:30] or IMPORT_TITLE

    def when(*keys):
        for k in keys:
            v = d.get(k)
            if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v < 4e9:
                return float(v)
        return None
    src = d.get("conversation_id") or d.get("id")
    key = src if isinstance(src, str) and src else hashlib.sha256(json.dumps(msgs, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    return {"title": title[:80], "msgs": msgs, "settings": settings, "summary": summary, "key": str(key)[:200], "cut": cut,
            "created": when("create_time", "created"), "updated": when("update_time", "updated", "create_time"),
            "labels": {k: d[k] for k in ("category", "tags") if d.get(k)}, "fav": d.get("fav") is True}


def import_items(store, seal, unseal, user, items):
    """匯入一批。同一則匯第二次會認出來、不重複；存滿上限就停，不擠掉既有的對話。"""
    if not isinstance(items, list) or not 1 <= len(items) <= IMPORT_ITEMS:
        return 400, {"error": f"一次匯入1～{IMPORT_ITEMS}則"}
    have = len(store.chat_list(user))
    added, same, full, bad = 0, 0, 0, []
    for d in items:
        try:
            c = convert(d)
            labels = clean_labels(c["labels"])
        except Bad as exc:
            bad.append({"title": str((d.get("title") if isinstance(d, dict) else "") or "")[:60], "error": str(exc)})
            continue
        mine = isinstance(d.get("id"), str) and CHAT_ID_RX.fullmatch(d["id"]) and store.chat_owner(d["id"]) == user
        cid = hashlib.sha256(f"{user}\n{c['key']}".encode()).hexdigest()[:12]
        if mine or store.chat_owner(cid) is not None:
            same += 1
            continue
        if have + added >= KEEP_PER_USER:
            full += 1
            continue
        code, out = save(store, seal, user, {"id": cid, "title": c["title"], "target": "", "msgs": c["msgs"],
                                             "settings": c["settings"], "summary": c["summary"]}, revive=True)
        if code != 200:
            bad.append({"title": c["title"][:60], "error": out["error"]})
            continue
        added += 1
        store.chat_times(user, cid, c["created"], c["updated"])
        if any(labels) or c["fav"]:
            meta(store, seal, unseal, user, cid, {"category": labels[0] or "", "tags": labels[1] or [], "fav": c["fav"]})
    return 200, {"ok": True, "added": added, "same": same, "full": full, "bad": bad[:20], "bad_total": len(bad), "limit": KEEP_PER_USER}
