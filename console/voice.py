"""語音功能的主控台端：把瀏覽器的要求轉給那台的代理，帳號與是否管理員一律照登入身分填。

每一件工作的內容（逐字稿、聲音檔）只給本人；代理那邊會再擋一次。聲音檔一塊一塊跟代理拿、
一塊一塊送給瀏覽器，支援Range，播放器才能拖進度。"""
import base64
import hashlib
import json
import os
import re
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
# 送給代理的欄位：沒列的丟掉
FIELDS = {
    "setup": ("parts",), "setup/cancel": (), "delete": ("part",),
    "upload": ("name", "offset", "total", "up", "b64"),
    "start": ("task", "up", "from_job", "from_file", "model", "language", "diarize", "hotwords", "voice", "text", "speed", "ref", "strength",
              "consent", "level"),
    "retry": ("id",), "cancel": ("id",), "remove": ("id",), "edit": ("id", "rows", "speakers"), "to-lipsync": ("id", "name"),
    "ref/add": ("up", "name", "consent"), "ref/delete": ("id",)}
CONSENT = "這是我本人的聲音，或已取得本人同意"
# 格式: (下載檔的副檔名, 內容類型, 開頭標記)。Windows記事本與舊播放器要有BOM才認得是UTF-8；VTT的規格不需要
EXPORTS = {"srt": (".srt", "application/x-subrip", "\ufeff"), "vtt": (".vtt", "text/vtt", ""), "txt": (".txt", "text/plain", "\ufeff")}
OLD_AGENT = {"error": "這台的代理是舊版，還沒有語音功能；請管理者到「設定 › 版本與更新」更新代理", "old_agent": True}


def runner():
    """執行端放在主控台旁邊，做的時候帶給代理（代理是單檔發佈）。回 (base64, sha256)。"""
    with open(os.path.join(HERE, "voice_runner.py"), "rb") as fh:
        data = fh.read()
    return base64.b64encode(data).decode(), hashlib.sha256(data).hexdigest()


def requirements():
    """套件清單（requirements.txt格式，含每個輪檔的雜湊），一行一項存成JSON：線上更新只會整批帶主控台的.py與.json。"""
    with open(os.path.join(HERE, "voice_requirements.json"), encoding="utf-8") as fh:
        return ("\n".join(json.load(fh)) + "\n").encode()


def _old(code, out):
    return (409, dict(OLD_AGENT)) if code == 404 and isinstance(out, dict) and out.get("error") == "找不到" else (code, out)


def _name(title, fallback):
    """下載的檔名：拿掉路徑與各系統不能用的字元。"""
    t = re.sub(r"[\x00-\x1f\x7f\\/:*?\"<>|]+", " ", str(title or ""))
    t = re.sub(r"\.(wav|mp3|m4a|mp4|mov|flac|ogg|webm|avi)$", "", t.strip(" ."), flags=re.I).strip(" .")
    return t[:60] or fallback


def post(call, node, act, body, user, admin):
    """回 (狀態碼, 內容, 稽核或None)；稽核是 (動作, 對象, 細節)。"""
    want = {k: body.get(k) for k in FIELDS[act]}
    if act not in ("setup", "setup/cancel", "delete"):
        want.update(by=user, admin=bool(admin))
    if act in ("start", "retry"):
        want["runner_b64"], want["runner_sha256"] = runner()
    if act == "setup":
        want["req_b64"] = base64.b64encode(requirements()).decode()
    if act == "upload":
        want["kind"] = "voice"
    code, out = call(node, "/lipsync/upload" if act == "upload" else f"/voice/{act}", "POST", want, timeout=120)
    code, out = _old(code, out)
    if act == "upload":
        if str(body.get("offset")) != "0" and not out.get("done"):
            return code, out, None
        return code, out, ("voice.upload", f"{node}/", {"total": body.get("total"), "done": bool(out.get("done"))})
    detail = {}
    if act == "start":
        detail = {"task": str(body.get("task"))[:20], "language": str(body.get("language") or "")[:10]}
        if body.get("task") == "clone":
            detail.update(ref=str(body.get("ref"))[:20], consent=CONSENT if body.get("consent") is True else None)
    elif act == "ref/add":
        detail = {"name": str(body.get("name") or "")[:40], "sha256": out.get("sha256"), "consent": CONSENT if body.get("consent") is True else None}
    elif act == "setup":
        detail = {"parts": [str(p)[:20] for p in body.get("parts") or []][:20] if isinstance(body.get("parts"), list) else []}
    return code, out, (f"voice.{act.replace('/', '.')}", f"{node}/{out.get('id') or body.get('id') or body.get('part') or ''}", detail)


def lists(h, call, node, what, user, admin):
    """狀態、自己的工作清單、自己的參考聲音。"""
    if what != "status":
        return h._json(*_old(*call(node, f"/voice/{what}", "POST", {"by": user, "admin": bool(admin)}, timeout=30)))
    code, out = _old(*call(node, "/voice/status", timeout=60))
    if code == 200 and not admin:
        out = {k: v for k, v in out.items() if k not in ("root", "disk_free_gib")}
        if out.get("setup"):
            out["setup"] = {"state": out["setup"].get("state")}
    return h._json(code, out)


def content(h, call, node, jid, rest, query, user, admin):
    """一件工作的內容：逐字稿、/file/檔名、/export/格式。h是請求處理器。"""
    want = {"id": jid, "by": user, "admin": bool(admin)}
    kind, _, arg = (rest or "").lstrip("/").partition("/")
    if kind == "file":
        return _stream(h, call, node, {**want, "name": arg}, query.get("download") == ["1"])
    if kind != "export":
        return h._json(*call(node, "/voice/result", "POST", want, timeout=60))
    code, out = call(node, "/voice/export", "POST", {**want, "format": arg, "names": query.get("names") != ["0"]}, timeout=60)
    if code != 200:
        return h._json(code, out)
    suffix, mime, bom = EXPORTS[arg]
    return h._send(200, (bom + str(out.get("text") or "")).encode("utf-8"), f"{mime}; charset=utf-8",
                   {"Content-Disposition": _attach(_name(out.get("title"), "逐字稿") + suffix)})


def _attach(name):
    return f"attachment; filename*=UTF-8''{urllib.parse.quote(name)}"


def _range(header, size):
    """Range標頭→(開始, 結束, 是不是部分內容)；看不懂的當作要整個檔，超出範圍回None。"""
    m = re.fullmatch(r"bytes=(\d*)-(\d*)", (header or "").strip())
    if not m or not (m.group(1) or m.group(2)):
        return 0, size - 1, False
    if not m.group(1):
        return max(0, size - int(m.group(2))), size - 1, True
    a, b = int(m.group(1)), min(int(m.group(2)) if m.group(2) else size - 1, size - 1)
    return (a, b, True) if a <= b else None


def _stream(h, call, node, want, download):
    header = h.headers.get("Range")
    first = re.match(r"bytes=(\d{1,15})-", header or "")
    at = int(first.group(1)) if first else 0
    code, out = call(node, "/voice/file", "POST", {**want, "offset": at}, timeout=60)
    if code not in (200, 416) or "size" not in out:
        return h._json(code, out)
    size = int(out["size"])
    span = _range(header, size) if size else (0, -1, False)
    if code == 416 or span is None:
        return h._send(416, b"", "application/octet-stream", {"Content-Range": f"bytes */{size}"})
    a, b, partial = span
    h.send_response(206 if partial else 200)
    h.send_header("Content-Type", out["mime"])
    h.send_header("Content-Length", str(b - a + 1))
    h.send_header("Accept-Ranges", "bytes")
    h.send_header("Cache-Control", "no-store")
    if partial:
        h.send_header("Content-Range", f"bytes {a}-{b}/{size}")
    if download:
        mark = "AI合成語音-" if out.get("ai") else ""
        suffix = {"vocals": "-人聲", "accompaniment": "-伴奏", "clean": "-去雜音"}.get(want["name"].rsplit(".", 1)[0], "")
        h.send_header("Content-Disposition", _attach(f"{mark}{_name(out.get('title'), '語音')}{suffix}.{want['name'].rsplit('.', 1)[1]}"))
    h._sec_headers()
    h.end_headers()
    data = base64.b64decode(out["b64"]) if a == at else b""
    try:
        while a <= b:
            if not data:
                code, out = call(node, "/voice/file", "POST", {**want, "offset": a}, timeout=60)
                data = base64.b64decode(out.get("b64") or "") if code == 200 else b""
                if not data:
                    h.close_connection = True          # 長度已經講出去了，補不齊就關連線，讓瀏覽器知道沒拿完
                    return None
            part = data[:b - a + 1]
            h.wfile.write(part)
            a, data = a + len(part), b""
    except OSError:
        h.close_connection = True                      # 使用者關掉分頁或拖了進度
    return None
