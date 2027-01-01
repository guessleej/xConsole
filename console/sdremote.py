"""遠端畫圖服務：A1111／Forge／stable-diffusion.cpp的sd-server（/sdapi/v1），或OpenAI相容的 /v1/images/generations。

只畫圖，不做影片與畫布。金鑰只走Authorization標頭（A1111填「帳號:密碼」時走Basic），不進網址；
https一律驗證憑證，自建CA的服務匯入對方的CA，不提供關閉驗證。對方回的圖一律看檔頭，不是PNG、JPEG、WebP就丟掉；
OpenAI相容服務只回圖片網址時不去抓（那個網址是對方給的，抓了等於讓對方指揮主控台連到任意位置）。
"""
import base64
import http.client
import json
import re
import socket
import ssl
from urllib.parse import urlparse

import comfy

KINDS = {"a1111": "A1111／Forge／sd-server", "openai": "OpenAI相容"}
MAX_JSON = 160 << 20                  # 一次4張4K圖的base64
MAX_COUNT = 8
IMAGE_TYPES = {"image/png", "image/jpeg", "image/webp"}
MODEL_RX = re.compile(r"[^\x00-\x1f\x7f<>]{1,160}")
# stable-diffusion.cpp的取樣方法名稱 → A1111的名稱；對不到的不送，讓對方用自己的預設
A1111_SAMPLERS = {"euler": "Euler", "euler_a": "Euler a", "heun": "Heun", "dpm2": "DPM2", "dpm++2s_a": "DPM++ 2S a",
                  "dpm++2m": "DPM++ 2M", "lcm": "LCM", "ddim_trailing": "DDIM"}

RemoteError = comfy.ComfyError


def check_url(url):
    """回 (正規化後的網址, 錯誤)。網址可帶路徑（反向代理掛在子路徑），不准帶帳密與查詢字串。"""
    url = str(url or "").strip().rstrip("/")
    if not url or len(url) > 300 or comfy.URL_RX.search(url):
        return None, "網址要填，例：http://sd-server.lan:7860 或 https://api.example.com/v1"
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname or u.username or u.password or u.query or u.fragment:
        return None, "網址只收 http(s)://主機:埠/路徑（不能帶帳密、查詢字串）"
    try:
        u.port
    except ValueError:
        return None, "埠號不對"
    if u.scheme == "http":
        try:
            ips = {i[4][0] for i in socket.getaddrinfo(u.hostname, None)}
        except OSError:
            return None, f"解析不到 {u.hostname}"
        if not ips or not all(comfy._private_ok(i) for i in ips):
            return None, "http（不加密）只准連區網私有位址或本機；網際網路上的服務請用https"
    return url, None


class Conn(comfy.Conn):
    """一個遠端畫圖服務。連線、轉址、DNS釘選的做法同ComfyUI；差在A1111可以用Basic認證。"""

    def __init__(self, kind, url, key="", ca_pem="", timeout=60):
        super().__init__(url, key, ca_pem, timeout)
        self.kind = kind

    def headers(self, extra=None):
        h = {"Host": self.netloc, "User-Agent": "xconsole", "Accept": "application/json"}
        if self.key:
            basic = self.kind == "a1111" and ":" in self.key
            token = base64.b64encode(self.key.encode()).decode() if basic else self.key
            h["Authorization"] = f"{'Basic' if basic else 'Bearer'} {token}"
        h.update(extra or {})
        return h

    def _fail(self, exc):
        if isinstance(exc, ssl.SSLError):
            return RemoteError(f"{self.host} 的憑證驗證不過（{exc.reason or exc}）。自建CA的服務請在這筆設定匯入對方的CA憑證")
        if isinstance(exc, ConnectionRefusedError):
            return RemoteError(f"連不到 {self.netloc}：對方沒有在這個埠服務。A1111／Forge要加 --api --listen 啟動")
        if isinstance(exc, (socket.timeout, TimeoutError)):
            return RemoteError(f"連 {self.netloc} 逾時：確認位址、防火牆，以及對方有沒有卡住")
        return RemoteError(f"連不到 {self.netloc}：{comfy.mask(exc, self.key)[:160]}")

    def call(self, method, path, body=None, timeout=None):
        """回JSON。對方回錯誤時整理成一句話，金鑰一律遮掉。"""
        addr = self._addr()
        t = timeout or self.timeout
        conn = (http.client.HTTPSConnection(addr, self.port, timeout=t, context=self._ctx()) if self.scheme == "https"
                else http.client.HTTPConnection(addr, self.port, timeout=t))
        data = json.dumps(body).encode() if body is not None else None
        try:
            conn.request(method, self.base + path, body=data,
                         headers=self.headers({"Content-Type": "application/json"} if data is not None else None))
            resp = conn.getresponse()
            if 300 <= resp.status < 400:
                raise RemoteError(f"{self.netloc} 回 {resp.status} 轉址；為了不把金鑰送到別處，不跟轉址。請填實際提供API的網址")
            raw = resp.read(MAX_JSON + 1)
        except RemoteError:
            raise
        except (OSError, http.client.HTTPException) as exc:
            raise self._fail(exc) from None
        finally:
            conn.close()
        if len(raw) > MAX_JSON:
            raise RemoteError("對方回的內容太大")
        st = resp.status
        if st in (401, 403):
            raise RemoteError(f"對方回 {st}：金鑰不對或沒有權限", 400)
        if st == 404:
            raise RemoteError(f"這個網址沒有 {path}：介面類型選錯，或網址的路徑不對"
                              + ("（A1111／Forge要加 --api 啟動）" if self.kind == "a1111" else "（OpenAI相容的網址通常以 /v1 結尾）"), 400)
        try:
            out = json.loads(raw or b"null")
        except ValueError:
            raise RemoteError(f"對方回的不是JSON（HTTP {st}），這個網址可能不是畫圖服務") from None
        if st >= 400:
            err = out.get("error") if isinstance(out, dict) else None
            msg = (err.get("message") if isinstance(err, dict) else err) or (out.get("detail") if isinstance(out, dict) else "") or ""
            raise RemoteError(comfy.mask(f"對方回 {st}" + (f"：{str(msg)[:300]}" if msg else ""), self.key), 400 if st < 500 else 502)
        return out


def models(conn):
    """對方有哪些模型（測試連線用）。"""
    if conn.kind == "a1111":
        rows = conn.call("GET", "/sdapi/v1/sd-models", timeout=30)
        names = [r.get("title") or r.get("model_name") for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    else:
        rows = conn.call("GET", "/models", timeout=30)
        names = [r.get("id") for r in (rows.get("data") if isinstance(rows, dict) else None) or [] if isinstance(r, dict)]
    return [str(n)[:160] for n in names if isinstance(n, str) and MODEL_RX.fullmatch(n)][:300]


def images(raw_list):
    """對方回的base64 → [(位元組, mime, 副檔名)]，只留PNG、JPEG、WebP。"""
    out = []
    for b in raw_list[:MAX_COUNT]:
        if not isinstance(b, str):
            continue
        b = b.split(",", 1)[1] if b.startswith("data:") else b
        try:
            data = base64.b64decode(b, validate=True)
        except ValueError:
            continue
        kind = comfy.sniff(data)
        if kind and kind[0] in IMAGE_TYPES:
            out.append((data, kind[0], kind[1]))
    return out


def a1111_body(model, p):
    body = {"prompt": p["prompt"], "negative_prompt": p.get("negative") or "", "width": p["width"], "height": p["height"],
            "steps": p["steps"], "cfg_scale": p["cfg"], "seed": p["seed"],
            # 一次算太多張會超過顯示卡記憶體，張數多就改成一張一張算
            "batch_size": p["count"] if p["count"] <= 4 else 1, "n_iter": 1 if p["count"] <= 4 else p["count"],
            "send_images": True, "save_images": False}
    if A1111_SAMPLERS.get(p.get("sampler")):
        body["sampler_name"] = A1111_SAMPLERS[p["sampler"]]
    if model:
        body["override_settings"] = {"sd_model_checkpoint": model}
        body["override_settings_restore_afterwards"] = True
    if p.get("init"):
        body.update(init_images=[base64.b64encode(p["init"]).decode()], denoising_strength=p["strength"])
    return body


def generate(conn, model, p, timeout=1800):
    """產圖。p：prompt、negative、width、height、steps、cfg、sampler、seed、count、init（參考圖位元組，只有A1111收）、strength。"""
    if conn.kind == "a1111":
        out = conn.call("POST", "/sdapi/v1/img2img" if p.get("init") else "/sdapi/v1/txt2img", a1111_body(model, p), timeout)
        got = images((out.get("images") if isinstance(out, dict) else None) or [])
    else:
        body = {"prompt": p["prompt"], "n": p["count"], "size": f"{p['width']}x{p['height']}", "response_format": "b64_json"}
        if model:
            body["model"] = model
        out = conn.call("POST", "/images/generations", body, timeout)
        rows = [r for r in (out.get("data") if isinstance(out, dict) else None) or [] if isinstance(r, dict)]
        if rows and not any(r.get("b64_json") for r in rows):
            raise RemoteError("對方只回圖片網址、沒回圖片內容；主控台不去抓對方給的網址，請讓對方服務支援 response_format=b64_json", 502)
        got = images([r.get("b64_json") for r in rows])
    if not got:
        raise RemoteError("對方沒回圖片（或回的不是PNG、JPEG、WebP）", 502)
    return got


def progress(conn):
    """A1111的進度（0～1）；OpenAI相容沒有進度可查，回None。"""
    if conn.kind != "a1111":
        return None
    try:
        out = conn.call("GET", "/sdapi/v1/progress?skip_current_image=true", timeout=10)
        return max(0.0, min(1.0, float(out.get("progress") or 0)))
    except (RemoteError, TypeError, ValueError, AttributeError):
        return None


def interrupt(conn):
    if conn.kind == "a1111":
        try:
            conn.call("POST", "/sdapi/v1/interrupt", {}, timeout=10)
        except RemoteError:
            pass
