#!/usr/bin/env python3
"""仿拍影片自我檢查，走真的主控台、真的代理與真的 FFmpeg（切鏡頭、取關鍵格、接片），畫圖引擎與語言模型是替身：
1. 要確認有權使用；網址只收直接指到檔案的 https，擋內網位址與網頁
2. 切鏡頭 → 看怎麼拍 → 刪原片 → 寫分鏡 → 逐格改 → 首格圖 → 影片 → 接起來
3. 送進產圖與產影片的只有文字與自己產的首格圖，沒有原片的畫面
4. 暫停後接著做、主控台重新啟動後接著做（不重產做好的）、單獨重做某一鏡、某一鏡失敗不影響別鏡
5. 沒登入、別人的專案、選了沒在執行的模型都擋；存檔加密；刪專案連中間產物一起刪
跑法：python3 test_remake.py（隔離 HOME、不連外；沒有 FFmpeg 時只跑不需要它的部分）
"""
import base64
import json
import os
import subprocess

import test_studiokit as K
from test_studiokit import A, X, TMP, check, raw, wait
import chattools
import remake as R

ADMIN, AMY, BOB = K.Who("admin", "studio-admin-pw"), K.member("amy@test"), K.member("bob@test")
ASKED, MODE = [], {"see": "ok", "write": "ok"}
real_call = X.call_node


def call(node, path, method="GET", body=None, timeout=40):
    if not path.startswith("/relay/"):
        return real_call(node, path, method, body, timeout)
    msgs = body["body"]["messages"]
    ASKED.append((path, msgs))
    if "分鏡助理" in msgs[0]["content"]:
        text = '<think>想一下</think>好的：```json\n{"move":"慢慢推近","frame":"中景\\u0007，主體在左","pace":"慢","light":"暖光"}\n```' if MODE["see"] == "ok" else "我看不出來"
    else:
        n = len(json.loads(msgs[1]["content"])["鏡頭"])
        text = json.dumps([{"image": f"一隻橘貓，第{i}格", "motion": "貓轉頭，鏡頭推近"} for i in range(n)], ensure_ascii=False) if MODE["write"] == "ok" else "[]"
    return 200, {"choices": [{"message": {"content": text}}]}


X.call_node = call
ROWS = [{"node": "n1", "slot": "eye", "name": "看圖模型", "online": True, "vision": True, "kind": "llama"},
        {"node": "n1", "slot": "pen", "name": "文字模型", "online": True, "vision": False, "kind": "llama"},
        {"node": "n1", "slot": "off", "name": "沒開的", "online": False, "vision": True, "kind": "llama"}]
X.GW_ROUTES.rows = lambda force=False: list(ROWS)
X.REMAKE.poll = 0.1
with A._SD_LOCK:
    rows = A.sd_manifest()
    rows["clip"]["defaults"] = {**rows["clip"]["defaults"], "image": "init", "needs_image": True}
    rows["talk"] = {**rows["clip"], "title": "純文字影片", "defaults": dict(K.VID)}
    A._sd_save(rows)


def go(who, pid, act, body=None):
    return who("POST", f"/api/remake/{pid}/{act}", body or {})


def idle(pid, who=AMY, secs=90):
    return wait(lambda: (lambda p: p if p.get("run") is False else None)(who("GET", f"/api/remake/{pid}")[1]), secs)


# ================================================================ 1. 進門的檢查
START = {"node": "n1", "up": "0" * 16, "rights": True, "vision": "n1/eye", "title": "片頭"}
check("沒登入：401", raw("GET", "/api/remake")[0] == 401 and raw("POST", "/api/remake/start", START)[0] == 401)
st, o = AMY("GET", "/api/remake")
check("清單：列得出在執行的模型，標哪些看得懂圖", st == 200 and o["items"] == [] and [(m["ref"], m["vision"]) for m in o["models"]] == [("n1/eye", True), ("n1/pen", False)], o)
for name, want, b in (("沒確認有權使用", 400, {"rights": False}), ("沒給影片", 400, {"up": ""}), ("檔案跟網址都給", 400, {"url": "https://a.test/x.mp4"}),
                      ("網址不是 https", 400, {"up": "", "url": "http://a.test/x.mp4"}), ("網址是本機檔案", 400, {"up": "", "url": "file:///etc/passwd"}),
                      ("模型看不懂圖", 400, {"vision": "n1/pen"}), ("模型沒在執行", 400, {"vision": "n1/off"}), ("沒有這台機器", 404, {"node": "n9"})):
    st, o = AMY("POST", "/api/remake/start", {**START, **b})
    check(f"  擋下來：{name}", st == want and o.get("error"), (st, o))
st, o = AMY("POST", "/api/remake/start", {**START, "up": "", "url": "https://127.0.0.1/a.mp4"})
p = idle(o["id"])
check("網址指到本機：下載時擋下來", "內網或本機" in (p["error"] or ""), p)
go(AMY, p["id"], "delete")


def page(url, limit, host_ok, timeout=30, allow=None, sink=None):
    sink(b"<!DOCTYPE html><html>")


real_fetch, chattools.fetch_bytes = chattools.fetch_bytes, page
st, o = AMY("POST", "/api/remake/start", {**START, "up": "", "url": "https://videos.test/watch?v=1"})
p = idle(o["id"])
check("影音網站的網頁：講不支援、要怎麼做", "是網頁，不是影片檔" in (p["error"] or ""), p)
go(AMY, p["id"], "delete")

LONG = {"fps": 24, "frames": 97}
check("鏡頭長度換成格數：照規則、不超過模型平常的長度、太短至少一秒", [R.clip_frames(t, LONG) for t in (2, 30, 0.6)] == [49, 97, 25], [R.clip_frames(t, LONG) for t in (2, 30, 0.6)])
check("首格圖尺寸：同樣長寬比、16 的倍數", R.image_size(832, 480, {"width": 1024, "height": 1024}) == (1344, 784), R.image_size(832, 480, {"width": 1024, "height": 1024}))
check("模型的回答：找得出 JSON，壞的回 None", R.parse("好：```[1,2]```", list) == [1, 2] and R.parse("{壞", dict) is None and R.parse('{"a":1}', list) is None and R.parse(None, list) is None)

if not K.FF:
    print("[略過] 這台沒有 FFmpeg：切鏡頭到接片的整條流程")
    K.done()

# ================================================================ 2. 整條走一遍（用網址給檔案）
REF = os.path.join(TMP, "ref.mp4")
subprocess.run([K.FF, "-v", "error", "-y", "-f", "lavfi", "-i", "color=red:s=320x180:r=24:d=2", "-f", "lavfi", "-i", "color=blue:s=320x180:r=24:d=1.5",
                "-f", "lavfi", "-i", "testsrc2=s=320x180:r=24:d=2", "-filter_complex", "[0][1][2]concat=n=3:v=1:a=0", "-c:v", "libx264", "-pix_fmt", "yuv420p", REF], check=True)
REF_BYTES = open(REF, "rb").read()


def file(url, limit, host_ok, timeout=30, allow=None, sink=None):
    for i in range(0, len(REF_BYTES), 5000):
        sink(REF_BYTES[i:i + 5000])
    return len(REF_BYTES)


chattools.fetch_bytes = file
MODE["see"] = "bad"
st, o = AMY("POST", "/api/remake/start", {**START, "up": "", "url": "https://files.test/ref.mp4"})
pid = o["id"]
p = idle(pid)
check("看圖的模型亂回：停下來講原因，切好的鏡頭留著", "沒有照格式回" in p["error"] and p["count"] == 3 and p["stage"] == "analyze", p)
MODE["see"] = "ok"
seen = len(ASKED)
check("按接著做", go(AMY, pid, "resume")[0] == 200)
p = idle(pid)
check("每個鏡頭都寫好怎麼拍，停下來等主題", p["stage"] == "topic" and not p["error"] and [s["note"]["move"] for s in p["shots"]] == ["慢慢推近"] * 3
      and "\u0007" not in p["shots"][0]["note"]["frame"], p)
check("  一個鏡頭送三格畫面給看圖模型", len(ASKED) - seen == 3 and sum(c["type"] == "image_url" for c in ASKED[-1][1][1]["content"]) == 3)
check("  原片刪掉了", not [f for f in os.listdir(A.LIP_UP_DIR) if f.endswith(("mp4", "part"))], os.listdir(A.LIP_UP_DIR))
check("別人的專案當作不存在", BOB("GET", f"/api/remake/{pid}")[0] == 404 and go(BOB, pid, "delete")[0] == 404 and ADMIN("GET", f"/api/remake/{pid}")[0] == 404 and BOB("GET", "/api/remake")[1]["items"] == [])
check("沒寫主題：擋", go(AMY, pid, "write", {"topic": " ", "lang": "zh", "writer": "n1/pen"})[0] == 400)
check("還沒分鏡表就要產：擋", go(AMY, pid, "make", {"to": "videos"})[0] == 409)
check("寫分鏡的模型沒在執行：擋", go(AMY, pid, "write", {"topic": "貓", "lang": "zh", "writer": "n1/off"})[0] == 400)
MODE["write"] = "bad"
go(AMY, pid, "write", {"topic": "一隻貓的早晨", "style": "水彩", "lang": "zh", "writer": "n1/pen"})
check("  寫分鏡的模型亂回：講可以自己寫", "我自己寫" in idle(pid)["error"])
MODE["write"] = "ok"
go(AMY, pid, "resume")
p = idle(pid)
check("依主題寫好三鏡，停下來讓人改", p["stage"] == "edit" and all("橘貓" in s["image_prompt"] and s["motion"] for s in p["shots"]), p)

SHOTS = [{"image_prompt": s["image_prompt"], "motion": s["motion"]} for s in p["shots"]]
EDIT = {"title": "貓的早晨", "image_model": "pic", "video_model": "clip", "width": 128, "height": 96, "shots": SHOTS}
for name, b in (("影片模型不能照圖產", {"video_model": "talk"}), ("畫圖模型選到影片", {"image_model": "clip"}), ("尺寸亂填", {"width": 100}), ("鏡頭數不對", {"shots": SHOTS[:1]}), ("全部不要", {"shots": [{"skip": True}] * 3})):
    st, o = go(AMY, pid, "edit", {**EDIT, **b})
    check(f"  擋下來：{name}", st == 400 and o.get("error"), (st, o))
SHOTS[1]["image_prompt"] = "改過的第二鏡"
st, o = go(AMY, pid, "edit", EDIT)
check("逐格改好存下來", st == 200 and o["shots"][1]["image_prompt"] == "改過的第二鏡", o)
open(K.CALLS, "w").close()
st, o = go(AMY, pid, "make", {"to": "images"})
check("  做的時候不能改、不能再按一次", go(AMY, pid, "edit", EDIT)[0] == 409 and go(AMY, pid, "make", {"to": "images"})[0] == 409)
p = idle(pid)
check("先只產首格圖：三張都在，影片還沒做", p["stage"] == "edit" and p["images"] == 3 and p["videos"] == 0 and not p["error"], p)
K.SPEED["secs"] = 0.5
go(AMY, pid, "make", {"to": "videos"})
wait(lambda: AMY("GET", f"/api/remake/{pid}")[1]["videos"] >= 1)
check("做到一半按暫停", go(AMY, pid, "pause")[0] == 200)
p = idle(pid)
check("  停住、不算錯，做好的留著", p["stage"] == "videos" and not p["error"] and 1 <= p["videos"] < 3 and p["images"] == 3, p)
first = p["shots"][0]["video"]
go(AMY, pid, "resume")
wait(lambda: (X.REMAKE.rows[pid]["shots"][1].get("live") or {}).get("what") == "video")
old = X.REMAKE
live = old.rows[pid]["shots"][1]["live"]["job"]
X.REMAKE = R.Remakes(old.call, old.ask, old.fetch, old.models, old._save, old._drop, old.audit, poll=0.1)
old._save, old.call, old.audit = (lambda *a: None), (lambda *a, **k: (502, {"error": "舊的主控台"})), (lambda *a: None)
X.MEDIA.load = lambda rows: None
X.media_load()
p = idle(pid)
check("主控台重新啟動：自己接著做完，正在產的那一件沒有重送", p["stage"] == "done" and p["shots"][1]["video"] == live and p["shots"][0]["video"] == first, (p, live))
K.SPEED["secs"] = 0.05
info = A.media_info(os.path.join(A.GEN_DIR, A._sd_job(p["out"])["out"]))
check("接成一支：三段、尺寸對、有聲音", (info["w"], info["h"], info["audio"]) == (128, 96, True) and 2.4 < info["secs"] < 3.4, info)
calls = [json.loads(x) for x in open(K.CALLS)]
inits = [open(c[c.index("-i") + 1], "rb").read()[:4] for c in calls if "-i" in c and os.path.isfile(c[c.index("-i") + 1])]
check("  送進引擎的：三張圖、三段以上影片，影片只吃自己產的首格圖", len(calls) >= 6 and all(x == b"\x89PNG" for x in inits) and "改過的第二鏡" in json.dumps(calls, ensure_ascii=False), (len(calls), inits))
check("  成品與片段都在本人名下", A._sd_job(p["out"])["by"] == "amy@test" and A._sd_job(p["out"])["title"] == "貓的早晨")

# ================================================================ 3. 重做、失敗、跳過
before = [s["video"] for s in p["shots"]]
st, o = go(AMY, pid, "redo", {"shot": 2, "what": "video"})
p = idle(pid)
check("只重做第三鏡的影片：別鏡不動，圖沿用，重新接好", p["stage"] == "done" and [s["video"] for s in p["shots"]][:2] == before[:2] and p["shots"][2]["video"] != before[2] and p["out"], p)
check("  沒有這一鏡：擋", go(AMY, pid, "redo", {"shot": 9, "what": "video"})[0] == 400 and go(AMY, pid, "redo", {"shot": 0, "what": "all"})[0] == 400)
SHOTS[0]["image_prompt"] = "FAIL"
SHOTS[2]["skip"] = True
go(AMY, pid, "edit", EDIT)
p = AMY("GET", f"/api/remake/{pid}")[1]
check("改了第一鏡的畫面：那一鏡作廢，別鏡留著，成品要重接", not p["shots"][0]["image"] and p["shots"][1]["video"] == before[1] and not p["out"] and p["stage"] == "edit", p)
go(AMY, pid, "make", {"to": "videos"})
p = idle(pid)
check("  那一鏡失敗：講第幾鏡、原因寫在那一鏡", "第 1 鏡沒有產出" in p["error"] and p["shots"][0]["error"] and not p["out"], p)
SHOTS[0]["image_prompt"] = "修好的第一鏡"
go(AMY, pid, "edit", EDIT)
go(AMY, pid, "make", {"to": "videos"})
p = idle(pid)
info = A.media_info(os.path.join(A.GEN_DIR, A._sd_job(p["out"])["out"])) if p["out"] else {}
check("  改好再做：只補那一鏡；跳過的那一鏡不接進去", p["stage"] == "done" and p["shots"][1]["video"] == before[1] and p["used"] == 2 and info["secs"] < 2.3, (p, info))
rows = json.dumps([r["body"] for r in X.STORE.sealed_rows("remakes")])
check("存檔加密：看不到主題", "enc:v1:" in rows and "貓" not in rows)
log = json.dumps(X.STORE.audit_list(200), ensure_ascii=False)
check("稽核：開始與每一步都有，不寫提示詞", "remake.start" in log and "remake.videos" in log and "橘貓" not in log)
jobs = [s["video"] for s in p["shots"] if s["video"]]
check("刪專案：片段一起刪，成品留著", go(AMY, pid, "delete")[0] == 200 and wait(lambda: not any(A._sd_job(j) for j in jobs), 10) and A._sd_job(p["out"]) and not X.STORE.sealed_rows("remakes"))

# ================================================================ 4. 上傳、自己寫
b64 = base64.b64encode(REF_BYTES).decode()
up = AMY("POST", "/api/node/n1/sd/media/upload", {"kind": "remake", "name": "r.mp4", "offset": 0, "total": len(REF_BYTES), "b64": b64})[1]["up"]
st, o = BOB("POST", "/api/remake/start", {**START, "up": up})
check("拿別人上傳的編號來用：擋", "過期" in (idle(o["id"], BOB)["error"] or ""))
st, o = AMY("POST", "/api/remake/start", {**START, "up": up})
p = idle(o["id"])
go(AMY, o["id"], "write", {"topic": "自己寫", "lang": "en", "writer": ""})
p = AMY("GET", f"/api/remake/{o['id']}")[1]
check("上傳檔案也能做；不用模型、自己寫分鏡", p["stage"] == "edit" and not p["run"] and p["count"] == 3, p)
go(AMY, o["id"], "edit", {**EDIT, "shots": [{"image_prompt": "", "motion": ""}] * 3})
st, r = go(AMY, o["id"], "make", {"to": "images"})
check("  沒寫完就要產：講哪幾鏡", st == 400 and "第 1、2、3 鏡" in r["error"], r)
ADMIN("POST", "/api/users/amy%40test/delete", {})
check("刪掉帳號：專案一起清掉", not [x for x in X.REMAKE.rows.values() if x["by"] == "amy@test"])
K.done()
