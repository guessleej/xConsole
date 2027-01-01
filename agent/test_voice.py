#!/usr/bin/env python3
"""語音功能代理端的自我檢查（不連外，下載來源與執行端都用替身）：
1. 安裝：套件清單要跟代理認得的雜湊一致、磁碟不夠事先擋、壓縮檔解開攤平、雜湊對不上不留、取消後能接續、刪除
2. 上傳：看檔頭不看副檔名、大小上限、磁碟要夠
3. 准入：三種記憶體架構；Windows與Mac放寬成提醒
4. 工作：欄位檢查、兩條車道各一次一件其餘排隊、進度、取消、失敗可以重跑、每人上限
5. 隱私：別人的內容看不到、匯不出、改不了；管理員只看得到種類與大小，可以取消與刪除
6. 逐字稿改字後匯出SRT、VTT、TXT；聲音庫要勾同意；成品送去對口型
7. 安裝清單：每個元件都有授權與國家，套件清單檔跟代理的雜湊一致
跑法：python3 test_voice.py
"""
import base64
import hashlib
import io
import json
import os
import sys
import tarfile
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TMP = tempfile.mkdtemp(prefix="xc-voice-")
os.environ["HOME"] = TMP
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import xconsole_agent as A  # noqa: E402

GIB = A.GIB
OK = True


def check(name, cond, detail=""):
    global OK
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"：{detail}" if detail and not cond else ""))
    OK = OK and bool(cond)


def wait(fn, sec=15):
    end = time.time() + sec
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.05)
    return False


FILES = {}
SLOW = {"on": False}


class Src(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        data = FILES.get(self.path)
        if data is None:
            self.send_response(404)
            self.end_headers()
            return
        rng = self.headers.get("Range")
        start = int(rng.split("=")[1].rstrip("-")) if rng else 0
        self.send_response(206 if start else 200)
        self.send_header("Content-Length", str(len(data) - start))
        self.end_headers()
        try:
            for i in range(start, len(data), 1 << 20):
                self.wfile.write(data[i:i + (1 << 20)])
                if SLOW["on"]:
                    time.sleep(0.3)
        except ConnectionError:
            pass


SRV = ThreadingHTTPServer(("127.0.0.1", 0), Src)
threading.Thread(target=SRV.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{SRV.server_address[1]}"


def sha(b):
    return hashlib.sha256(b).hexdigest()


def tar(members, kind="w:bz2"):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode=kind) as tf:
        for name, data in members.items():
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))
    return buf.getvalue()


# 執行端的替身：照job.json裡的字回不同的結果
RUNNER = b'''#!/usr/bin/env python3
"""xconsole-voice-runner stub"""
import json, os, sys, time
j = json.load(open(sys.argv[1], encoding="utf-8"))
def emit(**k):
    print("@@XC " + json.dumps(k), flush=True)
os.makedirs(j["out"], exist_ok=True)
t = j.get("text") or j.get("hotwords") or ""
emit(stage="load", pct=5)
if "SLEEP" in t:
    time.sleep(30)
if "BAD" in t:
    emit(error="no_speech", detail="x")
    sys.exit(2)
if "CRASH" in t and j.get("mps"):
    os._exit(134)
rows = [{"start": 0.0, "end": 1.5, "text": "\\u5927\\u5bb6\\u597d", "speaker": 1}, {"start": 3661.25, "end": 3663.0, "text": "\\u60a8\\u597d", "speaker": 2}]
if j["task"] != "asr":
    rows = [{"start": 0.0, "end": 1.0, "text": t}]
json.dump({"kind": j["task"], "secs": 3663.0, "rows": rows, "speakers": {"1": "A", "2": "B"} if j["task"] == "asr" else {}, "language": "zh", "partial": False,
           "parts": j["parts"], "job": {k: j.get(k) for k in ("sid", "engine", "language", "speed", "mps", "zh_hint", "diarize", "level")}},
          open(os.path.join(j["out"], "result.json"), "w"))
f = {"asr": ["audio.mp3"], "separate": ["vocals.mp3", "vocals.wav", "accompaniment.mp3", "accompaniment.wav"],
     "denoise": ["clean.mp3", "clean.wav"]}.get(j["task"], ["voice.wav", "voice.mp3"])
for n in f:
    open(os.path.join(j["out"], n), "wb").write(b"RIFF0000WAVEfmt " + n.encode() * 1000)
emit(stage="done", pct=100, secs=3663.0, rows=len(rows), speakers=2, language="zh", files=f)
'''
RUN = {"runner_b64": base64.b64encode(RUNNER).decode(), "runner_sha256": sha(RUNNER)}
REQ = b"demo==1.0 \\\n    --hash=sha256:00\n"
WAV = b"RIFF\x24\x00\x00\x00WAVEfmt " + b"\0" * 2000


def upload(data, by="amy", kind="voice", name="a.wav"):
    c, o = A.lip_upload({"kind": kind, "name": name, "offset": 0, "total": len(data), "b64": base64.b64encode(data).decode(), "by": by})
    return o.get("up") if c == 200 else (c, o)


def job(jid, by="amy", admin=False):
    return next((x for x in A.voice_jobs({"by": by, "admin": admin})[1]["jobs"] if x["id"] == jid), None)


def done(jid, by="amy", state="done"):
    return wait(lambda: (job(jid, by) or {}).get("state") == state)


def main():
    ram = {"total_gib": 32.0, "free_gib": 24.0, "used_gib": 8.0}
    A.ram_pool = lambda: dict(ram)
    A.hardware = lambda: {}
    reg = {"machine": {"memory_model": "discrete"}, "slots": []}
    A.registry = lambda: reg
    root = os.path.join(TMP, "models", "voice")
    A.voice_root = lambda r=None: root
    st = lambda by="amy", admin=False: A.voice_status()[1]      # noqa: E731

    # ---- 7. 清單
    with open(os.path.join(ROOT, "console", "voice_requirements.json"), encoding="utf-8") as fh:
        req = ("\n".join(json.load(fh)) + "\n").encode()
    check("主控台的套件清單跟代理認得的雜湊一致", sha(req) == A.VOICE_REQ_SHA, sha(req))
    check("  每個套件都有雜湊", all("--hash=" in b for b in req.decode().replace("\\\n", " ").splitlines() if "==" in b))
    need = ("title", "use", "by", "country", "license", "files", "ram_gib")
    check("每個元件都寫了用途、廠商、國家、授權與記憶體", all(all(p.get(k) for k in need) for p in A.VOICE_PARTS.values()))
    check("預設的元件沒有中國來源", not [k for k, p in A.VOICE_PARTS.items() if "中國" in p["country"]])
    check("下載一律https且有64位或git雜湊", all(len(f[4]) in (44, 64) and (not isinstance(f[1], str) or f[1].startswith("https://"))
                                      for p in A.VOICE_PARTS.values() for f in p["files"]))
    check("聲音編號不重複、精選男女都有", len({v["id"] for v in A.VOICE_VOICES}) == len(A.VOICE_VOICES)
          and {v["sex"] for v in A.VOICE_VOICES if v["pick"]} == {"f", "m"})

    # ---- 1. 安裝
    real_parts, real_sha = A.VOICE_PARTS, A.VOICE_REQ_SHA
    arc = tar({"pack/model.onnx": b"m" * 5000, "pack/sub/x.txt": b"hi", "../evil.txt": b"no"})
    big = os.urandom(4 << 20)
    FILES.update({"/arc.tar.bz2": arc, "/big.bin": big, "/bad.bin": b"wrong"})
    demo = {**{k: "x" for k in need}, "ram_gib": 1.0}
    A.VOICE_PARTS = {"tts-zh": {**demo, "files": [("@", BASE + "/arc.tar.bz2", "", len(arc), sha(arc))]},
                     "asr-turbo": {**demo, "files": [("model.bin", BASE + "/big.bin", "", len(big), sha(big))]},
                     "diar": {**demo, "files": [("model.bin", BASE + "/bad.bin", "", 5, sha(b"right"))]},
                     **{k: {**demo, "files": [("m.onnx", BASE + "/arc.tar.bz2", "", len(arc), sha(arc))]}
                        for k in ("asr-small", "asr-base", "asr-large", "tts-jk", "clone", "separate", "denoise")}}
    A.VOICE_REQ_SHA = sha(REQ)
    steps = []

    def fake_env(j, env_dir, req_path, log):
        steps.append(open(req_path, "rb").read())
        py = A._voice_python(root)
        os.makedirs(os.path.dirname(py), exist_ok=True)
        if not os.path.exists(py):
            os.symlink(sys.executable, py)
    if os.name == "nt":                     # Windows建連結要權限，python.exe單獨複製也跑不起來：直接用跑測試的這一支
        A._voice_python = lambda r: sys.executable
        fake_env = lambda j, env_dir, req_path, log: steps.append(open(req_path, "rb").read())      # noqa: E731
    A._voice_env = fake_env
    body = {"parts": ["tts-zh"], "req_b64": base64.b64encode(REQ).decode()}
    check("還沒準備時說得出沒準備", st()["env"] is False and st()["supported"], st())
    c, o = A.voice_setup({**body, "parts": ["nope"]})
    check("不認得的元件擋下", c == 400, (c, o))
    c, o = A.voice_setup({"parts": ["tts-zh"], "req_b64": base64.b64encode(b"evil==1").decode()})
    check("套件清單跟代理認得的不一樣就不裝", c == 409 and "版本" in o["error"], (c, o))
    real_free = A.disk_free
    A.disk_free = lambda p: (1.0, 100.0)
    c, o = A.voice_setup(body)
    check("磁碟不夠事先擋並講數字", c == 409 and "GiB" in o["error"], (c, o))
    A.disk_free = lambda p: (100.0, 200.0)
    c, o = A.voice_setup(body)
    check("開始準備", c == 200, (c, o))
    check("  完成", wait(lambda: (st()["setup"] or {}).get("state") == "done"), st()["setup"])
    check("  套件清單原樣交給安裝步驟", steps == [REQ])
    d = os.path.join(root, "parts", "tts-zh")
    check("  壓縮檔解開攤平、外面那層拿掉", os.path.isfile(os.path.join(d, "model.onnx")) and os.path.isfile(os.path.join(d, "sub", "x.txt")), os.listdir(d))
    check("  想跑出資料夾的成員沒寫出去", not os.path.exists(os.path.join(root, "evil.txt")) and not os.path.exists(os.path.join(root, "parts", "evil.txt")))
    check("  壓縮檔刪掉了", not [f for _, _, fs in os.walk(root) for f in fs if f.endswith((".bz2", ".part"))])
    check("  狀態標成已安裝", st()["parts"]["tts-zh"]["ready"] and not st()["parts"]["clone"]["ready"] and st()["env"])
    c, o = A.voice_setup({**body, "parts": ["diar"]})
    wait(lambda: st()["setup"]["state"] != "running")
    check("雜湊對不上：失敗、講原因、不算裝好", st()["setup"]["state"] == "failed" and "雜湊" in st()["setup"]["error"] and not st()["parts"]["diar"]["ready"],
          st()["setup"])
    SLOW["on"] = True
    A.voice_setup({**body, "parts": ["asr-turbo"]})
    wait(lambda: st()["setup"]["done_bytes"] > 0)
    check("準備中不能再按一次", A.voice_setup(body)[0] == 409)
    A.voice_setup_cancel()
    check("可以取消", wait(lambda: st()["setup"]["state"] == "cancelled"), st()["setup"])
    part = os.path.join(root, "parts", "asr-turbo.tmp", "model.bin.part")
    check("  已下載的留著", os.path.isfile(part) and 0 < os.path.getsize(part) < len(big))
    SLOW["on"] = False
    A.voice_setup({**body, "parts": ["asr-turbo", "asr-small", "clone", "separate", "denoise"]})
    check("  重按接著下載完成", wait(lambda: st()["setup"]["state"] == "done") and st()["parts"]["asr-turbo"]["ready"], st()["setup"])
    FILES["/bad.bin"] = b"right"
    A.voice_setup({**body, "parts": ["diar"]})
    wait(lambda: st()["setup"]["state"] == "done")
    check("內部欄位不外露", not [k for k in st()["setup"] if k.startswith("_")])
    A.VOICE_PARTS["diar"] = {**A.VOICE_PARTS["diar"], "files": [("model.bin", BASE + "/new.bin", "", 9, sha(b"x"))]}
    check("清單換了新版模型：舊的不算裝好", not st()["parts"]["diar"]["ready"])
    A.VOICE_PARTS["diar"] = {**A.VOICE_PARTS["diar"], "files": [("model.bin", BASE + "/bad.bin", "", 5, sha(b"right"))]}

    old_os, old_arch, old_mac = A.OS, A.platform_machine, A._mac_major
    A.OS, A.platform_machine, A._mac_major = "darwin", (lambda: "arm64"), (lambda: 13)
    check("Apple晶片macOS 13：講清楚要14以上", not st()["supported"] and "14" in st()["reasons"][0], st()["reasons"])
    A.platform_machine = lambda: "x86_64"
    check("Intel Mac macOS 13可以", st()["supported"], st()["reasons"])
    A.OS, A.platform_machine = "linux", lambda: "riscv64"
    check("沒有對應執行環境的處理器擋下並講原因", not st()["supported"], st()["reasons"])
    A.OS, A.platform_machine, A._mac_major = old_os, old_arch, old_mac

    # ---- 2. 上傳
    check("上傳聲音", isinstance(upload(WAV), str))
    check("影片也收", isinstance(upload(b"\0\0\0\x20ftypisom" + b"\0" * 99), str))
    r = upload(b"#!/bin/sh\nrm -rf /", name="a.wav")
    check("副檔名是wav、內容不是：擋下", r[0] == 415, r)
    c, o = A.lip_upload({"kind": "voice", "name": "a", "offset": 0, "total": 3 << 30, "b64": base64.b64encode(WAV).decode(), "by": "amy"})
    check("超過上限擋下並講上限", c == 413 and "GB" in o["error"], (c, o))
    A.disk_free = lambda p: (0.5, 100.0)
    r = upload(WAV)
    check("磁碟快滿時不收", r[0] == 409, r)
    A.disk_free = lambda p: (100.0, 200.0)

    # ---- 3. 准入
    a = A.voice_admit("asr", {"model": "asr-turbo", "diarize": True})
    check("記憶體夠：放行", a["allow"], a)
    ram["free_gib"] = 3.0
    old_soft = A.SOFT_FLOOR
    A.SOFT_FLOOR = False
    a = A.voice_admit("clone", {})
    check("Linux低於底線：擋下並講剩多少", not a["allow"] and "GiB" in a["reasons"][0], a)
    A.SOFT_FLOOR = True
    a = A.voice_admit("clone", {})
    check("Windows、Mac：還有空間就只提醒", a["allow"] and a["warnings"], a)
    ram["free_gib"] = 1.6
    a = A.voice_admit("clone", {})
    check("  真的快沒了還是擋", not a["allow"], a)
    A.SOFT_FLOOR = old_soft
    ram["free_gib"] = 24.0

    # ---- 4. 工作
    def go(task, by="amy", **k):
        return A.voice_start({"task": task, "by": by, **RUN, **k})
    check("沒有內容：擋下", go("tts", voice="kokoro:3", text="  ")[0] == 400)
    check("不存在的聲音：擋下", go("tts", voice="kokoro:999", text="hi")[0] == 400)
    check("語速超出範圍：擋下", go("tts", voice="kokoro:3", text="hi", speed=9)[0] == 400)
    check("字數上限", go("tts", voice="kokoro:3", text="字" * (A.VOICE_TEXT_MAX + 1))[0] == 400)
    check("不認得的工作種類：擋下", go("rm", text="x")[0] == 400)
    c, o = go("tts", voice="super:1", text="hello", language="ja")
    check("要用的元件沒裝：講是哪一個、給得出安裝編號", c == 409 and o.get("missing") == ["tts-jk"], (c, o))
    bad = {**RUN, "runner_sha256": "0" * 64}
    check("執行端雜湊不對：不執行", A.voice_start({"task": "tts", "by": "amy", "voice": "kokoro:3", "text": "x", **bad})[0] == 400)
    c, o = go("tts", voice="kokoro:3", text="各位同仁早安")
    check("送出文字轉語音", c == 200, (c, o))
    tid = o["id"]
    check("  做完", done(tid), job(tid))
    check("  標題是內文開頭、有檔案大小", job(tid)["title"].startswith("各位同仁") and job(tid)["bytes"] > 0, job(tid))
    check("  工作用的暫存資料夾刪掉了", not os.path.exists(os.path.join(A.VOICE_DIR, tid, "work")))
    up = upload(WAV, name="會議.wav")
    c, o = go("asr", up=up, model="asr-turbo", language="zh", diarize=True, hotwords="云碩")
    aid = o.get("id")
    check("送出語音轉文字並做完", c == 200 and done(aid), (c, o, aid and job(aid)))
    check("  標題是檔名", job(aid)["title"] == "會議.wav")
    c, o = go("asr", up=upload(WAV, by="bob"), model="asr-turbo")
    check("拿別人的上傳來用：當作沒有", c == 400, (c, o))
    check("模型選自動：挑已裝好的", go("asr", up=upload(WAV), model="auto", hotwords="BAD")[0] == 200)
    fid = A.voice_jobs({"by": "amy"})[1]["jobs"][0]["id"]
    check("聽不到人聲：失敗並講人話", done(fid, state="failed") and "聽不到" in job(fid)["error"], job(fid))
    check("  原檔還在，可以重跑", job(fid)["can_retry"])
    c, o = A.voice_retry({"id": fid, "by": "amy", **RUN})
    check("  重跑", c == 200 and wait(lambda: job(fid)["state"] == "failed"), (c, o))
    check("  別人不能重跑", A.voice_retry({"id": fid, "by": "bob", **RUN})[0] == 404)
    A._voice_mps = lambda part: True
    c, o = go("asr", up=upload(WAV), model="asr-turbo", hotwords="CRASH")
    check("顯示核心那條路當掉：自動改用處理器重跑", done(o["id"]) and job(o["id"])["warnings"], job(o["id"]))
    A._voice_mps = lambda part: False

    ids = [go("tts", voice="kokoro:3", text=f"SLEEP {i}")[1]["id"] for i in range(3)]
    check("同一條車道一次一件，其餘排隊", wait(lambda: job(ids[0])["state"] == "running") and [job(i)["state"] for i in ids[1:]] == ["queued"] * 2)
    check("  看得到排第幾個", [job(i)["ahead"] for i in ids] == [0, 1, 2], [job(i)["ahead"] for i in ids])
    c, o = go("asr", up=upload(WAV), model="asr-turbo")
    check("  另一條車道照跑", done(o["id"]))
    for i in range(3, A.VOICE_QUEUE_MAX):
        ids.append(go("tts", voice="kokoro:3", text=f"SLEEP {i}")[1]["id"])
    c, o = go("tts", voice="kokoro:3", text="SLEEP x")
    check("  每人排隊有上限", c == 409, (c, o))
    check("  元件使用中不能刪", A.voice_delete({"part": "tts-zh"})[0] == 409)
    check("別人不能取消", A.voice_cancel({"id": ids[0], "by": "bob"})[0] == 404 and job(ids[0])["state"] == "running")
    for i in ids[1:]:
        A.voice_cancel({"id": i, "by": "amy"})
    check("排隊中的取消馬上生效", all(job(i)["state"] == "cancelled" for i in ids[1:]))
    A.voice_cancel({"id": ids[0], "by": "boss", "admin": True})
    check("管理員取消執行中的", done(ids[0], state="cancelled"), job(ids[0]))

    # ---- 5. 隱私
    other = A.voice_jobs({"by": "bob"})[1]["jobs"]
    check("別人的工作看不到", other == [], other)
    adm = [x for x in A.voice_jobs({"by": "boss", "admin": True})[1]["jobs"] if x["id"] == aid]
    check("管理員看得到是誰、什麼種類、多大，看不到檔名", adm and adm[0]["by"] == "amy" and adm[0]["bytes"] > 0 and not adm[0].get("title"), adm)
    for who in ({"by": "bob"}, {"by": "boss", "admin": True}):
        got = [A.voice_result({"id": aid, **who})[0], A.voice_export({"id": aid, "format": "srt", **who})[0],
               A.voice_edit({"id": aid, "rows": [], **who})[0], A.voice_file({"id": aid, "name": "audio.mp3", "offset": 0, **who})[0],
               A.voice_to_lipsync({"id": tid, **who})[0]]
        check(f"  {who['by']}讀內容、匯出、改字、下載、送對口型都不行", got == [404] * 5, got)
    c, o = A.voice_file({"id": aid, "name": "audio.mp3", "offset": 0, "by": "amy"})
    check("本人讀得到檔案", c == 200 and base64.b64decode(o["b64"]).startswith(b"RIFF") and o["mime"] == "audio/mpeg" and o["size"] > 0, (c, o.get("error")))
    for n in ("../../jobs.json", "result.json", "/etc/passwd", ""):
        check(f"  檔名{n!r}不在清單裡就不給", A.voice_file({"id": aid, "name": n, "offset": 0, "by": "amy"})[0] == 404)
    check("工作編號不是八位十六進位就不認", A.voice_result({"id": "../x", "by": "amy"})[0] == 404)

    # ---- 6. 逐字稿
    c, o = A.voice_result({"id": aid, "by": "amy"})
    check("讀逐字稿", c == 200 and len(o["rows"]) == 2, (c, o))
    rows = o["rows"]
    rows[0]["text"] = "大家好，\n<b>我是小李</b>"
    check("存回改過的字與名字", A.voice_edit({"id": aid, "by": "amy", "rows": rows, "speakers": {"1": "小李", "2": "王經理"}})[0] == 200)
    srt = A.voice_export({"id": aid, "format": "srt", "by": "amy"})[1]["text"]
    check("SRT：編號、時間、名字", "1\n00:00:00,000 --> 00:00:01,500\n小李：大家好" in srt and "2\n01:01:01,250 --> 01:01:03,000\n王經理：您好" in srt, srt)
    vtt = A.voice_export({"id": aid, "format": "vtt", "by": "amy", "names": False})[1]["text"]
    check("VTT：檔頭、點分隔、角括號跳脫、可以不帶名字", vtt.startswith("WEBVTT\n") and "00:00:00.000 --> 00:00:01.500\n大家好" in vtt and "&lt;b&gt;" in vtt and "小李：" not in vtt, vtt)
    txt = A.voice_export({"id": aid, "format": "txt", "by": "amy"})[1]["text"]
    check("純文字：同一人連著講合成一段", txt.startswith("小李：大家好") and "王經理：您好" in txt, txt)
    check("不認得的格式擋下", A.voice_export({"id": aid, "format": "exe", "by": "amy"})[0] == 400)
    for bad in ([{"start": 5, "end": 1, "text": "x"}], [{"start": "a", "end": 1, "text": "x"}], [{"start": 0, "end": float("nan"), "text": "x"}], "x",
                [{"start": 0, "end": 1, "text": "字" * 3000}]):
        check("  不合理的列不收", A.voice_edit({"id": aid, "by": "amy", "rows": bad})[0] == 400, str(bad)[:60])

    # 聲音庫
    up = upload(WAV, name="me.wav")
    c, o = A.voice_ref_add({"up": up, "name": "我的聲音", "by": "amy"})
    check("沒勾同意：不收", c == 400 and "同意" in o["error"], (c, o))
    c, o = A.voice_ref_add({"up": up, "name": "我的聲音", "by": "amy", "consent": True})
    rid = o.get("id")
    check("勾了才收，回樣本的雜湊", c == 200 and o["sha256"] == sha(WAV), (c, o))
    check("  只有本人看得到", [x["id"] for x in A.voice_refs({"by": "amy"})[1]["refs"]] == [rid] and A.voice_refs({"by": "bob"})[1]["refs"] == [])
    c, o = go("clone", ref=rid, text="你好", language="zh")
    check("複製聲音也要再勾一次同意", c == 400, (c, o))
    check("  別人不能拿我的聲音用", go("clone", by="bob", ref=rid, text="你好", language="zh", consent=True)[0] == 404)
    c, o = go("clone", ref=rid, text="你好", language="zh", consent=True)
    check("  本人勾了就能做，結果標成AI合成", c == 200 and done(o["id"]) and job(o["id"])["ai"], (c, o))
    check("  別人不能刪我的聲音", A.voice_ref_delete({"id": rid, "by": "bob"})[0] == 404)
    check("  可以刪", A.voice_ref_delete({"id": rid, "by": "amy"})[0] == 200 and not [f for f in os.listdir(os.path.join(A.VOICE_DIR, "refs")) if f.startswith(rid)])

    c, o = A.voice_to_lipsync({"id": tid, "by": "amy"})
    check("成品送去對口型：變成本人的聲音素材", c == 200 and A._lip_up_get(o["up"], "amy", False)["kind"] == "audio" and not A._lip_up_get(o["up"], "bob", False), (c, o))
    sep = go("separate", up=upload(WAV))[1]["id"]
    check("分離做完有四個檔", done(sep) and len(job(sep)["files"]) == 4)
    nm = A.voice_to_lipsync({"id": sep, "by": "amy", "name": "vocals.wav"})[1]["name"]
    check("  送去對口型的檔名不會有兩個副檔名", nm.count(".") == 1 and nm.endswith(".wav"), nm)
    c, o = go("asr", model="asr-turbo", from_job=sep, from_file="vocals.wav")
    check("分離出來的人聲可以直接拿去轉文字", c == 200 and done(o["id"]), (c, o))
    check("  別人的成品不行", go("asr", by="bob", model="asr-turbo", from_job=sep, from_file="vocals.wav")[0] == 404)
    def raw(jid):
        return A._voice_find({"id": jid, "by": "amy"})["input"]
    prev = o["id"]
    c, o = go("denoise", from_job=prev, from_file="input", level="strong")
    check("同一個檔換設定再做一次，不用重新上傳", c == 200 and done(o["id"]) and bool(raw(o["id"])), o)
    check("  上傳的原檔只留最近一件", not raw(prev) and not raw(sep) and not [f for f in os.listdir(A._voice_dir(prev)) if f.startswith("in.")])
    check("  別人上傳的檔不行", go("denoise", by="bob", from_job=o["id"], from_file="input")[0] == 404)
    check("去雜音強度只有兩種", go("denoise", up=upload(WAV), level="max")[0] == 400)

    # 刪除與重開
    check("別人不能刪", A.voice_remove({"id": sep, "by": "bob"})[0] == 404)
    check("刪除帶走檔案", A.voice_remove({"id": sep, "by": "amy"})[0] == 200 and not os.path.exists(os.path.join(A.VOICE_DIR, sep)))
    A._VOICE["jobs"][0]["state"] = "running"
    k = A._VOICE["jobs"][0]["id"]
    A._voice_save()
    A._VOICE["jobs"] = None
    check("代理重啟：沒做完的標成中斷", next(j for j in A._voice_rows() if j["id"] == k)["state"] == "interrupted")
    check("刪掉元件", A.voice_delete({"part": "tts-zh"})[0] == 200 and not st()["parts"]["tts-zh"]["ready"])
    old = A.VOICE_KEEP
    A.VOICE_KEEP = 2
    A._voice_trim()
    left = A.voice_jobs({"by": "amy"})[1]["jobs"]
    check("每人只留最近幾件，舊的連檔案刪掉", len(left) == 2 and len([x for x in os.listdir(A.VOICE_DIR) if len(x) == 8]) == 2, (len(left), os.listdir(A.VOICE_DIR)))
    A.VOICE_KEEP = old
    check("停用時只剩取消與刪除", all(A.DISABLED_OK.fullmatch(p) for p in ("/voice/cancel", "/voice/remove", "/voice/delete", "/voice/setup/cancel"))
          and not any(A.DISABLED_OK.fullmatch(p) for p in ("/voice/start", "/voice/setup", "/voice/file", "/voice/result")))
    A.VOICE_PARTS, A.VOICE_REQ_SHA, A.disk_free = real_parts, real_sha, real_free
    print("\n" + ("全部通過" if OK else "有項目沒過"))
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
