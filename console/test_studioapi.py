#!/usr/bin/env python3
"""畫圖與影片的對外API（OpenAI 相容）自我檢查，走真的主控台與真的代理，畫圖引擎是替身：
1. 預設關閉；管理者打開才能用、金鑰還要勾「可以用畫圖與影片」；沒帶金鑰、撤銷的金鑰一律進不來
2. 圖片：產圖、改圖（JSON 與 multipart）、參數上限、模型挑選，交付後那台不留檔
3. 影片：排隊、查進度、Range 下載 MP4、取消、刪除；別把金鑰的工作跟不存在一樣
4. 排隊上限、失敗原因、主控台重新啟動後接著做、撤銷金鑰就清掉
5. 網頁這邊的新路由：分段送檔、只有本人拿得到、自訂模型與影片工具只有管理員能裝
跑法：python3 test_studioapi.py（隔離 HOME、不連外；影片下載的轉檔要有 FFmpeg，沒有時略過那一項）
"""
import base64
import json
import os
import threading
import time
import urllib.request

import test_studiokit as K
from test_studiokit import A, X, check, raw, wait
import studioapi as S

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")
ADMIN = K.Who("admin", "studio-admin-pw")
AMY, BOB = K.member("amy@test"), K.member("bob@test")


def new_key(who, **kw):
    st, o = who("POST", "/api/keys/create", {"name": "測試", "media": True, "max_inflight": 4, **kw})
    assert st == 200, o
    return o["key"], o["item"]["id"]


def api(key, method, path, body=None, headers=None):
    st, h, b = raw(method, "/v1/" + path, body, {**({"Authorization": "Bearer " + key} if key else {}), **(headers or {})})
    try:
        return st, json.loads(b)
    except ValueError:
        return st, (h, b)


def form(fields, files):
    out = b""
    for k, v in fields.items():
        out += f'--bnd\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
    for k, data in files:
        out += f'--bnd\r\nContent-Disposition: form-data; name="{k}"; filename="../../x.png"\r\nContent-Type: text/html\r\n\r\n'.encode() + data + b"\r\n"
    return out + b"--bnd--\r\n", {"Content-Type": "multipart/form-data; boundary=bnd"}


def msg(o):
    return o["error"]["message"]


# ================================================================ 1. 開關與權限
key, kid = new_key(ADMIN)
nokey, _ = new_key(ADMIN, media=False)
IMG = {"model": "pic", "prompt": "一顆蘋果"}
st, o = api(key, "POST", "images/generations", IMG)
check("預設關閉：講去哪裡打開", st == 403 and "畫圖頁打開" in msg(o), (st, o))
check("  影片也是", api(key, "POST", "videos", {"model": "clip", "prompt": "x"})[0] == 403)
st, o = api(None, "POST", "images/generations", IMG)
check("沒帶金鑰：401", st == 401)
check("一般使用者不能打開", AMY("POST", "/api/keys/media", {"kind": "image", "on": True})[0] == 403)
check("  沒登入也不行", raw("POST", "/api/keys/media", {"kind": "image", "on": True})[0] == 401)
check("  亂填：400", ADMIN("POST", "/api/keys/media", {"kind": "audio", "on": True})[0] == 400 and ADMIN("POST", "/api/keys/media", {"kind": "image", "on": "yes"})[0] == 400)
st, o = ADMIN("POST", "/api/keys/media", {"kind": "image", "on": True})
check("管理者打開畫圖：影片還是關著", st == 200 and o["media"] == {"image": True, "video": False}, o)
st, o = api(nokey, "POST", "images/generations", IMG)
check("金鑰沒有勾：403，講要勾哪一個", st == 403 and "可以用畫圖與影片" in msg(o), (st, o))
ids = lambda k: {m["id"] for m in api(k, "GET", "models")[1]["data"]}  # noqa: E731
check("/v1/models：有權限的金鑰看得到畫圖模型，沒開的影片不列", {"pic", "sketch"} <= ids(key) and "clip" not in ids(key) and not ids(nokey) & {"pic", "clip"}, ids(key))
ADMIN("POST", "/api/keys/media", {"kind": "video", "on": True})
check("  打開影片後也列出來", "clip" in ids(key))
st, o = ADMIN("GET", "/api/keys")
check("金鑰頁看得到開關與可用的模型", o["media"] == {"image": True, "video": True} and {m["id"] for m in o["media_models"]} == {"pic", "sketch", "clip"}, o.get("media_models"))
other, _ = new_key(ADMIN, name="別台的", slots="*")
X.STORE.key_update(_, {"slots": ["n9/brain"]})
check("限定了別台機器的金鑰：找不到這台的模型", api(other, "POST", "images/generations", IMG)[0] == 404)

# ================================================================ 2. 圖片
st, o = api(key, "POST", "images/generations", {**IMG, "n": 2, "size": "128x64", "seed": 7, "steps": 3, "guidance_scale": 2.5, "negative_prompt": "文字"})
pics = [base64.b64decode(d["b64_json"]) for d in o.get("data") or []]
argv = json.loads(open(K.CALLS).read().splitlines()[-1])
get = lambda k: argv[argv.index(k) + 1]  # noqa: E731
check("產兩張：回 base64，尺寸、步數、引導強度、種子都照送", st == 200 and len(pics) == 2 and all(p.startswith(b"\x89PNG") for p in pics)
      and (get("-W"), get("-H"), get("--steps"), get("--cfg-scale"), get("-s"), get("-n")) == ("128", "64", "3", "2.5", "7", "文字"), (st, argv))
check("  交付之後那台不留檔、主控台不留紀錄", wait(lambda: not A.sd_jobs_list(), 10) and not X.MEDIA.jobs and not X.STORE.sealed_rows("media_jobs"), A.sd_jobs_list())
body, h = form({"model": "pic", "prompt": "改成藍色"}, [("image[]", PNG), ("image", PNG)])
st, o = api(key, "POST", "images/edits", body, h)
argv = json.loads(open(K.CALLS).read().splitlines()[-1])
check("改圖（multipart 兩張參考圖）", st == 200 and argv.count("-r") == 2, (st, o if st != 200 else argv))
st, o = api(key, "POST", "images/edits", {"model": "sketch", "prompt": "x", "image": "data:image/png;base64," + base64.b64encode(PNG).decode()})
check("  JSON 也收；這顆照圖重畫", st == 200, (st, o))
for name, want, path, b, hd in (
        ("prompt 沒填", 400, "images/generations", {"model": "pic"}, None), ("prompt 太長", 400, "images/generations", {**IMG, "prompt": "字" * 2001}, None),
        ("張數 11", 400, "images/generations", {**IMG, "n": 11}, None), ("張數是文字", 400, "images/generations", {**IMG, "n": "很多"}, None),
        ("尺寸不是 16 的倍數", 400, "images/generations", {**IMG, "size": "100x100"}, None), ("尺寸太大", 400, "images/generations", {**IMG, "size": "8192x8192"}, None),
        ("要圖片網址", 400, "images/generations", {**IMG, "response_format": "url"}, None), ("沒有這個模型", 404, "images/generations", {**IMG, "model": "nope"}, None),
        ("拿影片模型畫圖", 400, "images/generations", {**IMG, "model": "clip"}, None), ("本文不是 JSON", 400, "images/generations", b"{oops", None),
        ("本文是陣列", 400, "images/generations", [1], None), ("產圖用 multipart", 415, "images/generations", *form(IMG, [])),
        ("改圖沒附圖", 400, "images/edits", IMG, None), ("改圖附 5 張", 400, "images/edits", *form(IMG, [("image", PNG)] * 5)),
        ("圖片給網址", 400, "images/edits", {**IMG, "image": "http://127.0.0.1:1/x.png"}, None), ("圖片其實是網頁", 400, "images/edits", *form(IMG, [("image", b"<html>")])),
        ("用 mask", 400, "images/edits", *form(IMG, [("image", PNG), ("mask", PNG)])), ("圖片超過 4 MB", 413, "images/edits", *form(IMG, [("image", PNG + bytes(S.IMAGE_MAX))])),
        ("multipart 壞掉", 400, "images/edits", b"garbage", {"Content-Type": "multipart/form-data; boundary=bnd"}), ("沒有 boundary", 400, "images/edits", b"x", {"Content-Type": "multipart/form-data"}),
        ("方法不對", 405, "images/generations", None, None)):
    st, o = api(key, "GET" if want == 405 else "POST", path, b, hd)
    check(f"  擋下來：{name}", st == want and msg(o), (st, o))
big = urllib.request.Request(K.BASE + "/v1/images/edits", data=b"x", method="POST", headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"})
big.add_unredirected_header("Content-Length", str(S.BODY_MAX + 1))
try:
    st = urllib.request.urlopen(big, timeout=10).status
except urllib.error.HTTPError as ex:
    st = ex.code
check("  宣稱本文太大：不讀就回 413", st == 413, st)
st, o = api(key, "POST", "images/generations", {**IMG, "prompt": "FAIL"})
check("產圖失敗：500，講得出原因", st == 500 and msg(o), (st, o))

# ================================================================ 3. 影片
K.SPEED["secs"] = 0.4
VID = {"model": "clip", "prompt": "海浪"}
st, a = api(key, "POST", "videos", {**VID, "seconds": "2", "size": "128x96", "steps": 12})
check("送影片：馬上回編號，狀態是排隊或產生中", st == 200 and a["id"].startswith("video_") and a["status"] in ("queued", "in_progress") and a["size"] == "128x96"
      and abs(float(a["seconds"]) - 2) < 0.2, (st, a))
_, b = api(key, "POST", "videos", VID)
body, h = form(VID, [("input_reference", PNG)])
_, c = api(key, "POST", "videos", body, h)
check("  第二支排在後面，帶得到前面還有幾件", b["queue_position"] >= 1 and c["queue_position"] >= b["queue_position"], (b, c))
st, o = api(key, "GET", f"videos/{a['id']}/content")
check("  還沒產好就下載：409", st == 409 and "還沒產好" in msg(o), (st, o))
akey, akid = new_key(AMY)
check("別把金鑰：看不到、下載不到、取消不了、刪不掉，跟不存在一樣", all(api(akey, m, p)[0] == 404 for m, p in (
    ("GET", f"videos/{a['id']}"), ("GET", f"videos/{a['id']}/content"), ("POST", f"videos/{a['id']}/cancel"), ("DELETE", f"videos/{a['id']}")))
    and api(akey, "GET", "videos")[1]["data"] == [])
st, o = api(key, "POST", f"videos/{c['id']}/cancel")
check("排隊中的取消：馬上算取消，不等前面的", st == 200 and o["status"] == "cancelled", o)
seen = []
state = lambda v: (lambda s: (seen.append(s["progress"]), s)[1] if s["status"] in ("completed", "failed", "cancelled") else seen.append(s["progress"]))(api(key, "GET", f"videos/{v}")[1])  # noqa: E731
fin = wait(lambda: state(a["id"]))
check("產好：進度往上走、狀態完成", fin and fin["status"] == "completed" and seen == sorted(seen) and len(set(seen)) > 2 and fin["progress"] == 100, (fin, seen))
if K.FF:
    st, (h, data) = api(key, "GET", f"videos/{a['id']}/content")
    check("下載：MP4，能分段", st == 200 and h["Content-Type"] == "video/mp4" and data[4:8] == b"ftyp" and h["Accept-Ranges"] == "bytes", (st, dict(h)))
    st, (h, part) = api(key, "GET", f"videos/{a['id']}/content", None, {"Range": "bytes=100-199"})
    check("  Range：只回那一段", st == 206 and part == data[100:200] and h["Content-Range"] == f"bytes 100-199/{len(data)}", (st, dict(h)))
    check("  超出檔尾：416", api(key, "GET", f"videos/{a['id']}/content", None, {"Range": "bytes=99999999-"})[0] == 416)
    X.NODE_FILE_PART = 1000
    check("  分好幾段拿，接起來一樣", api(key, "GET", f"videos/{a['id']}/content")[1][1] == data)
    X.NODE_FILE_PART = 4 << 20
wait(lambda: state(b["id"]))
api(key, "POST", "videos", VID)
run = wait(lambda: next((v for v in api(key, "GET", "videos")[1]["data"] if v["status"] == "in_progress"), None))
st, o = api(key, "POST", f"videos/{run['id']}/cancel")
check("產到一半取消：那台也停", st == 200 and o["status"] == "cancelled" and wait(lambda: all(j["state"] != "running" for j in A.sd_jobs_list())), o)
check("  再取消一次：409", api(key, "POST", f"videos/{run['id']}/cancel")[0] == 409)
aj = X.MEDIA.jobs[a["id"]]["agent_job"]
st, o = api(key, "DELETE", f"videos/{a['id']}")
check("刪除：清單沒有了，那台的檔也刪", st == 200 and o["deleted"] and api(key, "GET", f"videos/{a['id']}")[0] == 404 and wait(lambda: not A._sd_job(aj), 10))
for name, b2 in (("秒數 99", {"seconds": 99}), ("參考圖給網址", {"input_reference": {"image_url": "https://x/y.png"}}), ("拿畫圖模型產影片", {"model": "pic"})):
    st, o = api(key, "POST", "videos", {**VID, **b2})
    check(f"  擋下來：{name}", st == 400, (st, o))
rows = json.dumps([r["body"] for r in X.STORE.sealed_rows("media_jobs")])
check("存檔是加密的，看不到提示詞", rows != "[]" and "海浪" not in rows and "enc:v1:" in rows, rows[:200])

# ================================================================ 4. 上限、重新啟動、撤銷
K.SPEED["secs"] = 0.5
got = [api(key, "POST", "videos", VID)[0] for _ in range(S.PENDING_PER_KEY + 1)]
check("一把金鑰排隊的件數有上限：429", got == [200] * S.PENDING_PER_KEY + [429], got)
check("  不影響別把金鑰", api(akey, "POST", "videos", {**VID, "prompt": "小美的"})[0] == 200)
mine = [j for j in AMY("GET", "/api/node/n1/sd/jobs")[1]["jobs"]]
ADMIN("POST", "/api/keys/media", {"kind": "video", "on": False})
live = [v["id"] for v in api(key, "GET", "videos")[1]["data"] if v["status"] in ("queued", "in_progress")]
check("關掉之後：不收新的，已經送的還查得到", api(key, "POST", "videos", VID)[0] == 403 and len(live) == S.PENDING_PER_KEY, live)
for v in live[:-1]:
    api(key, "POST", f"videos/{v}/cancel")
last = live[-1]
wait(lambda: X.MEDIA.jobs[last]["agent_job"])
old, X.MEDIA = X.MEDIA, S.Queue(X.MEDIA.call, X._media_save, X._media_drop, X._media_audit, poll=0.1)
old.call = lambda *a, **k: (502, {"error": "舊的主控台已經關了"})
old.save = old.drop = old.audit = lambda *a, **k: None
X.media_load()
end = wait(lambda: (lambda v: v if v["status"] == "completed" else None)(api(key, "GET", f"videos/{last}")[1]), 30)
check("主控台重新啟動：產到一半的接著等，不會再產一次", end and end["status"] == "completed", api(key, "GET", f"videos/{last}")[1])
K.SPEED["secs"] = 0.05
left = api(key, "GET", "videos")[1]["data"]
ADMIN("POST", f"/api/keys/{kid}/revoke", {})
check("撤銷金鑰：馬上不能用，留著的影片一起清掉", left and api(key, "GET", "videos")[0] == 401 and not [j for j in X.MEDIA.jobs.values() if j["key"] == kid])
wait(lambda: all(j["_done"].is_set() for j in X.MEDIA.jobs.values()))
log = json.dumps(X.STORE.audit_list(300), ensure_ascii=False)
check("稽核：開關、送出、完成、取消、刪除都有，沒有金鑰與提示詞", all(w in log for w in ("gateway.media", "gateway.image.create", "gateway.video.create", "gateway.video.done", "gateway.video.cancel", "gateway.video.delete"))
      and key not in log and "海浪" not in log and "一顆蘋果" not in log)
use = X.STORE.usage_by_key(X.gateway.month_start()).get(kid) or {}
check("用量：算進這把金鑰的次數", use.get("requests", 0) >= 6 and use.get("errors", 0) >= 1, use)

# ================================================================ 5. 網頁的新路由
ajob = wait(lambda: next((j for j in AMY("GET", "/api/node/n1/sd/jobs")[1]["jobs"] if j["state"] == "done"), None))
check("使用者自己的金鑰產的，在他的作品裡看得到", ajob and ajob["by"] == "amy@test", ajob)
U = f"/api/node/n1/sd/jobs/{ajob['id']}/file/0"
st, h, full = raw("GET", U, None, AMY.h)
check("網頁拿影片：整個檔", st == 200 and h["Content-Type"] == "video/webm" and len(full) > 1000, (st, dict(h)))
st, h, seg = raw("GET", U, None, {**AMY.h, "Range": "bytes=10-"})
check("  拖進度條（Range）", st == 206 and seg == full[10:], st)
check("  別人的、沒登入：拿不到", raw("GET", U, None, BOB.h)[0] == 404 and raw("GET", U)[0] == 401)
check("  管理員看得到", raw("GET", U, None, ADMIN.h)[0] == 200)
st, o = ADMIN("GET", "/api/node/n1/sd/files")
check("自訂模型能挑的檔：管理員看得到，一般使用者不行", st == 200 and len(o["items"]) == 3 and AMY("GET", "/api/node/n1/sd/files")[0] == 403, (st, o))
CUSTOM = {"title": "我的模型", "base": "", "kind": "image", "defaults": {"steps": 4}, "parts": [{"role": "diffusion", "have": "pic/m.gguf"}]}
check("  一般使用者不能加", AMY("POST", "/api/node/n1/sd/custom", CUSTOM)[0] == 403)
st, o = ADMIN("POST", "/api/node/n1/sd/custom", CUSTOM)
row = next((m for m in A.sd_models() if m.get("custom")), None)
check("  管理員加一顆：馬上能用", st == 200 and row and row["ready"] and row["title"] == "我的模型" and row["defaults"]["steps"] == 4, (st, o, row))
for name, b2 in (("沒有名稱", {"title": ""}), ("沒有主體", {"parts": [{"role": "vae", "have": "pic/m.gguf"}]}), ("檔案不在這台", {"parts": [{"role": "diffusion", "have": "../../etc/passwd"}]}),
                 ("步數亂填", {"defaults": {"steps": 9999}}), ("家族不存在", {"base": "a/b"}), ("兩個主體", {"parts": [{"role": "diffusion", "have": "pic/m.gguf"}, {"role": "model", "have": "sk/m.gguf"}]})):
    st, o = ADMIN("POST", "/api/node/n1/sd/custom", {**CUSTOM, **b2})
    check(f"  擋下來：{name}", st == 400 and o.get("error"), (st, o))
if row:
    st, o = ADMIN("POST", "/api/node/n1/sd/delete", {"id": row["id"], "keep_files": True})
    check("  移除：只從清單拿掉，檔案還在", st == 200 and os.path.isfile(os.path.join(A.sd_root(), "pic", "m.gguf")) and not [m for m in A.sd_models() if m.get("custom")], o)
check("影片工具狀態每個人看得到，只有管理員能裝", AMY("GET", "/api/node/n1/sd/ffmpeg")[0] == 200 and AMY("POST", "/api/node/n1/sd/ffmpeg/install", {})[0] == 403)
blob = base64.b64encode(PNG).decode()
st, o = AMY("POST", "/api/node/n1/sd/media/upload", {"kind": "media", "name": "a.png", "offset": 0, "total": len(PNG), "b64": blob, "by": "admin", "admin": True})
check("上傳素材：記在登入的人名下，不收自己填的身分", st == 200 and A._lip_up_get(o["up"], "amy@test", False) and not A._lip_up_get(o["up"], "bob@test", False), (st, o))
check("  沒登入：401", raw("POST", "/api/node/n1/sd/media/upload", {"kind": "media"})[0] == 401)

st, o = AMY("POST", "/api/node/n1/sd/generate", {"model": "pic", "prompt": "x", "place": "gpu", "count": 2, "steps": 1})
check("網頁產圖：收得下「權重放哪裡」", st == 200, (st, o))
wait(lambda: all(j["state"] != "running" for j in A.sd_jobs_list()))
ADMIN("POST", "/api/users/bob%40test/delete", {})
ADMIN("POST", "/api/keys/media", {"kind": "video", "on": True})
api(akey, "POST", "videos", VID)
ADMIN("POST", "/api/users/amy%40test/delete", {})
check("刪掉帳號：他的金鑰送的影片工作一起清掉", not [j for j in X.MEDIA.jobs.values() if j["key"] == akid] and api(akey, "GET", "videos")[0] == 401)
time.sleep(0.5)
check("背景執行緒沒有留著空轉", wait(lambda: not X.MEDIA.workers, 20), (X.MEDIA.workers, threading.active_count()))
K.done()
