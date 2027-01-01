"""第三方API的格式轉換：原生Messages協定的請求與回應，換成主控台內部一律使用的OpenAI格式；
模型清單、輸出上限與用量（含快取命中）也在這裡讀成同一種樣子。這裡不連網路、不碰金鑰明文的存放。"""
import json
import re

PROTOCOLS = ("openai", "anthropic")
MODELS_MAX = 200
MODEL_RX = re.compile(r"[\w.:/@+-]{1,120}")
LABEL_RX = re.compile(r"[^\x00-\x1f\x7f<>]{0,60}")
NATIVE_VERSION = "2023-06-01"
NATIVE_OUT = 8192                 # 不知道這個模型的上限時要多長：原生協定一定要帶長度，舊模型最多收這麼多
TOKENS_MAX = 100_000_000
STOP = {"end_turn": "stop", "stop_sequence": "stop", "tool_use": "tool_calls", "max_tokens": "length",
        "model_context_window_exceeded": "length", "refusal": "content_filter"}
REFUSED = "（對方的安全規則不讓這個模型回答這一題，請換個問法或換一個模型）"


def protocol(prov):
    return prov.get("protocol") if prov.get("protocol") in PROTOCOLS else "openai"


def chat_path(prov):
    return "/messages" if protocol(prov) == "anthropic" else "/chat/completions"


def models_path(prov):
    return "/models?limit=1000" if protocol(prov) == "anthropic" else "/models"


def auth_headers(prov, host, key):
    """原生協定用x-api-key；別家做的相容閘道有的只認Bearer，所以官方以外兩種都帶。"""
    official = host == "api.anthropic.com" or host.endswith(".anthropic.com")
    h = {}
    if official or protocol(prov) == "anthropic":
        h.update({"x-api-key": key, "anthropic-version": NATIVE_VERSION})
    if not (official and protocol(prov) == "anthropic"):
        h["Authorization"] = f"Bearer {key}"
    return h


# ---------------------------------------------------------------- 模型清單

def _num(v):
    return v if type(v) is int and 0 < v <= TOKENS_MAX else None


def read_models(out):
    """把各家的模型清單讀成 [{id, label, ctx, out}]：上下文與輸出上限有給才有，沒給是None。"""
    rows = {}
    for m in out.get("data") or []:
        if not isinstance(m, dict) or not MODEL_RX.fullmatch(str(m.get("id") or "")):
            continue
        top = m.get("top_provider") if isinstance(m.get("top_provider"), dict) else {}
        label = str(m.get("display_name") or m.get("name") or "")
        rows[m["id"]] = {
            "id": m["id"], "label": label if label != m["id"] and LABEL_RX.fullmatch(label) else "",
            "ctx": next((n for n in map(_num, (m.get("max_input_tokens"), m.get("context_length"), m.get("max_context_length"),
                                               m.get("max_model_len"), m.get("context_window"))) if n), None),
            "out": next((n for n in map(_num, (m.get("max_tokens"), top.get("max_completion_tokens"), m.get("max_completion_tokens"),
                                               m.get("max_output_tokens"))) if n), None)}
    return [rows[k] for k in sorted(rows)][:500]


def clean_models(rows):
    """管理者勾選的模型。回清單；格式不對丟ValueError。"""
    if not isinstance(rows, list) or len(rows) > MODELS_MAX:
        raise ValueError(f"模型最多勾{MODELS_MAX}個")
    out = {}
    for r in rows:
        mid, label = (str((r.get(k) if isinstance(r, dict) else "") or "").strip() for k in ("id", "label"))
        if not MODEL_RX.fullmatch(mid):
            raise ValueError("模型名稱只能用英數與 . _ : / @ + -，最多 120 字")
        if not LABEL_RX.fullmatch(label):
            raise ValueError(f"「{mid}」的顯示名稱最多60個字，不能有 < >")
        item = {"id": mid, "label": label}
        for k, name in (("ctx", "上下文長度"), ("out", "輸出上限")):
            v = r.get(k)
            if v in (None, ""):
                continue
            if not _num(v):
                raise ValueError(f"「{mid}」的{name}要是大於0的整數")
            item[k] = v
        out[mid] = item
    return list(out.values())


def stored_models(prov):
    try:
        rows = json.loads(prov.get("models") or "[]")
    except ValueError:
        rows = []
    return rows if isinstance(rows, list) else []


def model_info(prov, model):
    return next((m for m in stored_models(prov) if m.get("id") == model), {})


def allowed(prov, model):
    """有勾選清單時只准用勾到的與預設的那個；沒勾選過就不限。"""
    rows = stored_models(prov)
    return not rows or model == prov.get("default_model") or any(m.get("id") == model for m in rows)


def clamp(prov, req):
    """輸出長度不超過這個模型的上限：超過時對方會整則拒收。"""
    top = model_info(prov, req.get("model")).get("out")
    if top and (req.get("max_tokens") or 0) > top:
        req["max_tokens"] = top
    return top


# ---------------------------------------------------------------- 請求：OpenAI格式 → 原生協定

def _call_id(v):
    return re.sub(r"[^A-Za-z0-9_-]", "_", str(v or "call"))[:128]


def _blocks(content):
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content.strip() else []
    out = []
    for p in content if isinstance(content, list) else []:
        if not isinstance(p, dict):
            continue
        if p.get("type") == "text" and str(p.get("text") or "").strip():
            out.append({"type": "text", "text": str(p["text"])})
        elif p.get("type") == "image_url":
            url = str((p.get("image_url") or {}).get("url") or "")
            head, _, data = url.partition(";base64,")
            if head.startswith("data:image/") and data:
                out.append({"type": "image", "source": {"type": "base64", "media_type": head[5:], "data": data}})
            elif url.startswith("https://"):
                out.append({"type": "image", "source": {"type": "url", "url": url}})
    return out


def _call(c):
    fn = c.get("function") or {}
    try:
        args = json.loads(fn.get("arguments") or "{}")
    except ValueError:
        args = {}
    return {"type": "tool_use", "id": _call_id(c.get("id")), "name": str(fn.get("name") or ""), "input": args if isinstance(args, dict) else {}}


def to_native(req, level, top):
    """OpenAI格式的請求換成原生協定。取樣設定（溫度等）新的模型一律拒收，不送。"""
    system, msgs = [], []

    def put(role, blocks):
        if not blocks:
            return
        if msgs and msgs[-1]["role"] == role:
            msgs[-1]["content"] += blocks
        else:
            msgs.append({"role": role, "content": blocks})
    for m in req.get("messages") or []:
        role = m.get("role")
        if role == "system":
            system += _blocks(m.get("content"))
        elif role == "tool":
            put("user", [{"type": "tool_result", "tool_use_id": _call_id(m.get("tool_call_id")),
                          "content": _blocks(m.get("content")) or "（沒有內容）"}])
        elif role == "assistant":
            put("assistant", _blocks(m.get("content")) + [_call(c) for c in m.get("tool_calls") or []])
        else:
            put("user", _blocks(m.get("content")))
    # 對方規定第一則與最後一則都要是使用者
    if not msgs or msgs[0]["role"] != "user":
        msgs.insert(0, {"role": "user", "content": [{"type": "text", "text": "（接續先前的對話）"}]})
    if msgs[-1]["role"] != "user":
        msgs.append({"role": "user", "content": [{"type": "text", "text": "請接著上一則沒寫完的地方繼續。"}]})
    # 快取是比對前文：標在系統提示詞與最後一則的結尾，下一輪整段前文都用得到
    for tail in [system] * bool(system) + [msgs[-1]["content"]]:
        tail[-1] = {**tail[-1], "cache_control": {"type": "ephemeral"}}
    out = {"model": req.get("model"), "messages": msgs, "stream": bool(req.get("stream")), "max_tokens": req.get("max_tokens") or top or NATIVE_OUT}
    if system:
        out["system"] = system
    tools = [t["function"] for t in req.get("tools") or [] if isinstance(t, dict) and isinstance(t.get("function"), dict)]
    if tools:
        out["tools"] = [{"name": f.get("name"), "description": f.get("description") or "",
                         "input_schema": f.get("parameters") or {"type": "object", "properties": {}}} for f in tools]
    if level == "off":
        out["thinking"] = {"type": "disabled"}
    elif level:
        out["thinking"] = {"type": "adaptive", "display": "summarized"}
        out["output_config"] = {"effort": level}
    return out


# ---------------------------------------------------------------- 回應：原生協定 → OpenAI格式

def _usage(u):
    n = {k: u.get(k) if type(u.get(k)) is int else 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens")}
    pin = n["input_tokens"] + n["cache_read_input_tokens"] + n["cache_creation_input_tokens"]
    return {"prompt_tokens": pin, "completion_tokens": n["output_tokens"], "total_tokens": pin + n["output_tokens"],
            "prompt_tokens_details": {"cached_tokens": n["cache_read_input_tokens"]}}


def from_native(d):
    """一次回完的回應。"""
    text, think, calls = [], [], []
    for b in d.get("content") or []:
        if b.get("type") == "text":
            text.append(str(b.get("text") or ""))
        elif b.get("type") == "thinking":
            think.append(str(b.get("thinking") or ""))
        elif b.get("type") == "tool_use":
            calls.append({"id": b.get("id"), "type": "function",
                          "function": {"name": b.get("name"), "arguments": json.dumps(b.get("input") or {}, ensure_ascii=False)}})
    if d.get("stop_reason") == "refusal" and not text:
        text.append(REFUSED)
    msg = {"role": "assistant", "content": "".join(text)}
    if any(think):
        msg["reasoning_content"] = "".join(think)
    if calls:
        msg["tool_calls"] = calls
    return {"id": d.get("id"), "object": "chat.completion", "model": d.get("model"), "usage": _usage(d.get("usage") or {}),
            "choices": [{"index": 0, "message": msg, "finish_reason": STOP.get(d.get("stop_reason"), "stop")}]}


def native_lines(lines):
    """原生協定的串流事件逐行換成OpenAI格式的SSE行，下游（畫面、Agent、知識庫）不必知道差別。"""
    usage, calls, said, empty = {}, {}, False, set()

    def out(delta=None, **more):
        ch = [{"index": 0, "delta": delta or {}, "finish_reason": more.pop("finish", None)}] if delta is not None else []
        return b"data: " + json.dumps({"object": "chat.completion.chunk", "choices": ch, **more}, ensure_ascii=False).encode() + b"\n\n"
    for raw in lines:
        line = raw.strip()
        if not line.startswith(b"data:"):
            continue
        try:
            e = json.loads(line[5:])
        except ValueError:
            continue
        kind, i = e.get("type"), e.get("index")
        if kind == "message_start":
            usage.update((e.get("message") or {}).get("usage") or {})
        elif kind == "content_block_start" and (e.get("content_block") or {}).get("type") == "tool_use":
            b = e["content_block"]
            calls[i] = len(calls)
            empty.add(i)
            yield out({"tool_calls": [{"index": calls[i], "id": b.get("id"), "type": "function", "function": {"name": b.get("name"), "arguments": ""}}]})
        elif kind == "content_block_delta":
            d = e.get("delta") or {}
            if d.get("type") == "text_delta" and d.get("text"):
                said = True
                yield out({"content": d["text"]})
            elif d.get("type") == "thinking_delta" and d.get("thinking"):
                yield out({"reasoning_content": d["thinking"]})
            elif d.get("type") == "input_json_delta" and d.get("partial_json") and i in calls:
                empty.discard(i)
                yield out({"tool_calls": [{"index": calls[i], "function": {"arguments": d["partial_json"]}}]})
        elif kind == "content_block_stop" and i in empty:
            empty.discard(i)                       # 不帶參數的工具：補上空物件，下游才解析得了
            yield out({"tool_calls": [{"index": calls[i], "function": {"arguments": "{}"}}]})
        elif kind == "message_delta":
            usage.update({k: v for k, v in (e.get("usage") or {}).items() if v is not None})
            why = (e.get("delta") or {}).get("stop_reason")
            if why == "refusal" and not said:
                yield out({"content": REFUSED})
            yield out({}, finish=STOP.get(why, "stop"))
        elif kind == "message_stop":
            yield out(usage=_usage(usage))
            yield b"data: [DONE]\n\n"
            return
        elif kind == "error":
            err = e.get("error") if isinstance(e.get("error"), dict) else {}
            yield b"data: " + json.dumps({"error": {"message": str(err.get("message") or "對方中途回了錯誤")}}, ensure_ascii=False).encode() + b"\n\n"
            return


# ---------------------------------------------------------------- 用量

def usage_of(obj):
    """(讀入, 其中從快取讀的, 輸出)；沒有用量回None。"""
    u = obj.get("usage") if isinstance(obj, dict) else None
    if not isinstance(u, dict):
        return None
    d = u.get("prompt_tokens_details") if isinstance(u.get("prompt_tokens_details"), dict) else {}
    pin, pout = (u.get(k) if type(u.get(k)) is int else 0 for k in ("prompt_tokens", "completion_tokens"))
    hit = next((v for v in (d.get("cached_tokens"), u.get("prompt_cache_hit_tokens")) if type(v) is int), 0)
    return pin, max(0, min(hit, pin)), pout


def metered(lines, done):
    """原樣轉送每一行，順便記下用量；收完或中途關掉都呼叫一次done(用量或None)。"""
    got = None
    try:
        for raw in lines:
            if b'"usage"' in raw and raw.startswith(b"data:"):
                try:
                    got = usage_of(json.loads(raw[5:])) or got
                except ValueError:
                    pass
            yield raw
    finally:
        done(got)
