#!/usr/bin/env python3
"""畫圖與影片工作室（代理端）的自我檢查：
1. 一次最多20張、第幾張、各階段花的時間
2. 權重放哪裡：自動由快到慢挑放得下的；只用獨立顯示卡時不搬到系統記憶體；沒有獨立顯示卡時講原因
3. 少步數的有聲影片：步數排程、只能選的步數；參考影片與聲音的上限、身分、轉檔與參數
4. 自訂模型：沿用這台已有的檔、不在清單裡的檔不收、移除時可以保留檔案
5. 作品資料夾：使用者放進去的檔自動出現，捷徑、假副檔名、複製到一半的檔不收，超過保留件數時不刪使用者的檔
6. 送檔：Range分段、轉MP4、影片工具安裝要核對雜湊
7. 仿拍影片：切鏡頭、取關鍵格、接片、原片用完就刪；別人的上傳與作品都用不到
跑法：python3 test_studio.py（隔離HOME、不連外）。第3、6、7項的實際轉檔要有FFmpeg，沒有時略過那幾項並印出來
"""
import base64
import hashlib
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from http.server import ThreadingHTTPServer

TMP = os.path.realpath(tempfile.mkdtemp(prefix="xc-studio-"))
os.environ.update(XCONSOLE_HOME=TMP, HOME=TMP, USERPROFILE=TMP)
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import xconsole_agent as A  # noqa: E402

OK = True
G = 1 << 30


def check(name, cond, detail=""):
    global OK
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"：{detail}" if detail and not cond else ""))
    OK = OK and bool(cond)


def wait(fn, secs=40):
    end = time.time() + secs
    while time.time() < end:
        v = fn()
        if v:
            return v
        time.sleep(0.1)
    return None


def err(fn):
    try:
        fn()
    except ValueError as ex:
        return str(ex)
    return ""


REG = A.registry()
A.disk_free = lambda p: (500.0, 1000.0)
A._gen_sample = lambda: (64.0, {})
REAL_ADMIT = A.sd_admit
os.makedirs(A.GEN_DIR, exist_ok=True)
FF = A.ffmpeg_exe()

# ---- 替身引擎：照sd-cli的規則寫檔、印進度；影片用FFmpeg產一小段
FAKE = os.path.join(TMP, "fake_sd.py")
with open(FAKE, "w", encoding="utf-8") as fh:
    fh.write(f"""
import json, subprocess, sys, time
a = sys.argv[1:]
get = lambda k, d=None: a[a.index(k) + 1] if k in a else d
out, steps, n = get('-o'), int(get('--steps')), int(get('-b', 1))
json.dump(a, open({os.path.join(TMP, 'argv.json')!r}, 'w'))
print('loading', flush=True); time.sleep(1.1)
for k in range(n):
    for i in range(1, steps + 1):
        print(f'| {{i}}/{{steps}} - 2.00it/s', end='\\r', flush=True); time.sleep(0.4)
    print('\\n[I] sample completed in 1 s', flush=True); time.sleep(0.4)
    print('[I] vae_decode completed in 1 s', flush=True)
if out.endswith('.webm'):
    sys.exit(subprocess.call([{FF!r}, '-v', 'error', '-y', '-f', 'lavfi', '-i', 'testsrc2=s=128x96:r=12:d=1', '-f', 'lavfi', '-i', 'sine=d=1',
                              '-c:v', 'libvpx', '-b:v', '800k', '-g', '1', '-c:a', 'libopus', out]))
for k in range(n):
    open(out if n == 1 else out.replace('.png', f'_{{k}}.png'), 'wb').write(b'\\x89PNG\\r\\n\\x1a\\n' + bytes(64))
""")
A.sd_argv_real = A.sd_argv
A.sd_cli_exe = lambda reg=None: "/h/stable-diffusion.cpp-master-1204-682da3a/sd-cli"
A.sd_argv = lambda exe, *a: [sys.executable, FAKE] + A.sd_argv_real(exe, *a)[1:]
A.sd_gguf_unfold = lambda p: None


def part(role, folder, file, size=1000, **kw):
    full = os.path.join(A.sd_root(), folder, file)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "wb") as f:
        f.write(b"GGUF" + bytes(size - 4))
    return {"role": role, "folder": folder, "file": file, "size": size, **({"repo": f"a/{folder}", "path": file} if folder != "local" else {"local": file}), **kw}


IMG = {"width": 512, "height": 512, "steps": 2, "cfg": 1.0, "image": "ref"}
VID = {"width": 256, "height": 192, "steps": 4, "cfg": 1.0, "frames": 12, "fps": 12, "frame_step": 1, "image": "ref", "needs_image": True,
       "sigmas": "hyperflow-h3-flash", "step_presets": [4, 6, 8], "refs_av": True}
A._sd_save({"pic": {"title": "圖", "kind": "image", "parts": [part("diffusion", "pic", "m.gguf"), part("llm", "te", "te.gguf"), part("vae", "vae", "v.gguf")],
                    "defaults": IMG},
            "vid": {"title": "片", "kind": "video", "parts": [part("diffusion", "vid", "m.gguf"), part("llm", "te", "te.gguf")], "defaults": VID},
            "plain": {"title": "舊片", "kind": "video", "parts": [part("diffusion", "old", "m.gguf")],
                      "defaults": {"width": 256, "height": 192, "steps": 2, "frames": 9, "fps": 12}}})
ALLOW = {"allow": True, "need_gib": 1.0, "warnings": [], "plan": {"offload": False, "split": False, "gpu": None}}
A.sd_admit = lambda *a, **k: json.loads(json.dumps(ALLOW))


def run(body):
    code, out = A.sd_generate({"prompt": "x", "by": "u1", **body})
    if code != 200:
        return code, out
    return 200, wait(lambda: (lambda j: j if j["state"] != "running" else None)(A._sd_job(out["id"])))


# ================================================================ 1. 張數與階段時間
check("一次21張：擋下來，講上限", "1～20" in A.sd_generate({"model": "pic", "prompt": "x", "count": 21})[1].get("error", ""))
code, out = A.sd_generate({"model": "pic", "prompt": "x", "by": "u1", "count": 12, "steps": 1})
mid = wait(lambda: (A._sd_job(out["id"]).get("img") or 0) >= 3 and dict(A._sd_job(out["id"])))
check("產的時候講得出在產第幾張", code == 200 and mid and mid["state"] == "running", (code, out))
j = wait(lambda: (lambda x: x if x["state"] != "running" else None)(A._sd_job(out["id"])))
check("12張都在、照序號排（第10張排在第9張後面）", j["state"] == "done" and [f.rsplit("_", 1)[1] for f in A.sd_outs(j)] == [f"{i}.png" for i in range(12)], j)
check("  第11張拿得到", A.sd_output(j["id"], 11)[0] == 200 and A.sd_output(j["id"], 12)[0] == 404)
names = [s["stage"] for s in j["stages"]]
check("  記下各階段花幾秒，加起來跟總時間差不多", names[0] == "載入模型中" and "產生中" in names and abs(sum(s["secs"] for s in j["stages"]) - j["secs"]) < 2, j["stages"])

# ================================================================ 2. 權重放哪裡
M = {"kind": "image", "parts": [{"role": "diffusion", "size": 6 * G}, {"role": "llm", "size": 5 * G}, {"role": "vae", "size": G // 4}]}


def disc(free, place="auto", ram=64):
    A.ram_pool = lambda: {"total_gib": ram, "free_gib": ram, "used_gib": 0}
    hw = {"gpu": {"gpus": [{"id": "0", "name": "RTX", "vram_total": 24 * G, "vram_used": int((24 - free) * G)}],
                  "vram_total": 24 * G, "vram_used": int((24 - free) * G)}}
    reg = {"machine": {**REG["machine"], "memory_model": "discrete"}, "slots": [], "profiles": {}, "measure": {}}
    return REAL_ADMIT(M, 1024, 1024, reg=reg, hw=hw, place=place)


real_ram = A.ram_pool
v = disc(20)
check("顯示卡放得下：全部放顯示卡", v["allow"] and (v["plan"]["split"], v["plan"]["offload"]) == (False, False), v)
v = disc(13)
check("放不下全部：文字編碼器留在系統記憶體", v["allow"] and v["plan"]["split"] and not v["plan"]["offload"] and "文字編碼器" in "".join(v["warnings"]), v)
v = disc(13, "gpu")
check("只用獨立顯示卡、放不下：擋，叫人改成自動", not v["allow"] and "改成自動" in json.dumps(v, ensure_ascii=False), v)
v = disc(20, "ram")
check("指定放系統記憶體：照做", v["allow"] and v["plan"]["offload"], v)
v = disc(20, "split")
check("指定文字編碼器放系統記憶體：照做", v["allow"] and v["plan"]["split"], v)
v = disc(13, ram=9)
check("系統記憶體也不夠：擋", not v["allow"], v)
A.ram_pool = lambda: {"total_gib": 64, "free_gib": 60, "used_gib": 4}
v = REAL_ADMIT(M, 1024, 1024, reg={"machine": {**REG["machine"], "memory_model": "unified_single"}, "slots": [], "profiles": {}, "measure": {}}, hw={"gpu": {"gpus": [], "vram_total": 0, "vram_used": 0}}, place="gpu")
check("沒有獨立顯示卡卻指定：講原因", not v["allow"] and "沒有獨立顯示卡" in json.dumps(v, ensure_ascii=False), v)
A.ram_pool = real_ram
base = {"prompt": "x", "width": 512, "height": 512, "steps": 4, "cfg": 1, "sampler": "euler", "seed": 1}
av = A.sd_argv_real("/sd", {"kind": "image", "parts": []}, TMP, base, "/o.png", {"split": True})
check("  文字編碼器放系統記憶體的參數", av[av.index("--params-backend") + 1] == "te=cpu" and "--offload-to-cpu" not in av)
check("  不認得的擺法不收", A.sd_generate({"model": "pic", "prompt": "x", "place": "--rpc"})[0] == 400)

# ================================================================ 3. 少步數的有聲影片與參考素材
check("少步數：排程跟著步數走", A.sd_check_defaults({**VID, "steps": 6}, "video")["steps"] == 6 and
      "hyperflow-h3-flash-6" in A.sd_argv_real("/sd", {"kind": "video", "parts": []}, TMP, {**A.sd_check_defaults({**VID, "steps": 6}, "video"), **{k: base[k] for k in ("prompt", "seed")}}, "/o.webm", {}))
check("  只能選那幾種步數", "4、6、8" in err(lambda: A.sd_check_defaults({**VID, "steps": 5}, "video")))
check("  排程名稱不能夾帶別的參數", err(lambda: A.sd_check_defaults({**VID, "sigmas": "x --rpc"}, "video")) != "")
check("  使用者不能自己改排程", "sigmas" not in open(A.__file__, encoding="utf-8").read().split("for k in (\"width\", \"height\", \"steps\"")[1][:120])
PNG64 = base64.b64encode(b"\x89PNG\r\n\x1a\n" + bytes(64)).decode()
check("多圖參考影片：第10張擋", "最多 9 張" in A.sd_generate({"model": "vid", "prompt": "x", "ref_images": [PNG64] * 10})[1]["error"])
check("改圖：第5張擋", "最多 4 張" in A.sd_generate({"model": "pic", "prompt": "x", "ref_images": [PNG64] * 5})[1]["error"])
check("參考影片最多3段", "最多 3 段" in A.sd_generate({"model": "vid", "prompt": "x", "ref_videos": ["0" * 16] * 4})[1]["error"])
check("沒有這個上傳：講過期，不產", "過期" in A.sd_generate({"model": "vid", "prompt": "x", "ref_videos": ["0" * 16]})[1]["error"])


def upload(kind, path, by="u1"):
    data = open(path, "rb").read()
    code, out = A.lip_upload({"kind": kind, "name": os.path.basename(path), "offset": 0, "total": len(data), "by": by,
                              "b64": base64.b64encode(data).decode()})
    return out.get("up") if code == 200 else (code, out)


def ff(*a):
    subprocess.run([FF, "-v", "error", "-y", *map(str, a)], check=True)


check("參考影片不收圖片", upload("refvideo", FAKE)[0] == 415)
if FF:
    clip, snd = os.path.join(TMP, "c.mp4"), os.path.join(TMP, "s.wav")
    ff("-f", "lavfi", "-i", "testsrc2=s=640x360:r=30:d=2", "-f", "lavfi", "-i", "sine=d=2", "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", clip)
    ff("-f", "lavfi", "-i", "sine=d=2", snd)
    uv, ua = upload("refvideo", clip), upload("refaudio", snd)
    check("別人的參考影片用不到", "過期" in A.sd_generate({"model": "vid", "prompt": "x", "by": "u2", "ref_videos": [uv]})[1]["error"])
    check("  別的用途的上傳不能混用", "過期" in A.sd_generate({"model": "vid", "prompt": "x", "by": "u1", "ref_audios": [uv]})[1]["error"])
    check("  只給聲音：講要搭配圖或影片", "搭配" in A.sd_generate({"model": "vid", "prompt": "x", "by": "u1", "ref_audios": [ua]})[1]["error"])
    check("  加起來超過12個：擋", "最多 12 個" in A.sd_generate({"model": "vid", "prompt": "x", "by": "u1", "ref_images": [PNG64] * 9, "ref_videos": [uv] * 3, "ref_audios": [ua]})[1]["error"])
    check("一般影片模型不收參考影片，講要換哪一種", "影片聲音參考" in A.sd_generate({"model": "plain", "prompt": "x", "by": "u1", "ref_videos": [uv]})[1]["error"])
    code, j = run({"model": "vid", "ref_videos": [uv], "ref_audios": [ua], "ref_images": [PNG64, PNG64]})
    argv = json.load(open(os.path.join(TMP, "argv.json")))
    check("參考圖、影片、聲音一起送，產出影片", code == 200 and j["state"] == "done" and argv.count("-r") == 2
          and argv[argv.index("--ref-video") + 1].endswith(".avi") and argv[argv.index("--ref-audio") + 1].endswith(".wav"), (code, j["state"], j["error"], argv))
    info = A.media_info(os.path.join(A.GEN_DIR, j["ref_videos"][0]))
    check("  參考影片轉成引擎讀得懂的AVI，聲音留著", info and info["audio"] and abs(info["secs"] - 2) < 0.2 and open(os.path.join(A.GEN_DIR, j["ref_videos"][0]), "rb").read(4) == b"RIFF", info)
    check("  紀錄只有檔名，沒有這台的路徑", A.GEN_DIR not in json.dumps({k: v for k, v in j.items() if not k.startswith("_")}))
    check("  刪掉這件時參考素材一起刪", A.sd_job_delete(j["id"])[0] == 200 and not [f for f in os.listdir(A.GEN_DIR) if f.startswith(j["id"])])
else:
    print("[略過] 這台沒有FFmpeg：參考素材轉檔")

# ================================================================ 4. 自訂模型
refs = {x["ref"]: x for x in A.sd_files_list()}
check("能挑的檔：已安裝模型的每個元件", {"pic/m.gguf", "te/te.gguf", "vae/v.gguf"} <= set(refs) and refs["te/te.gguf"]["roles"] == ["llm"], list(refs))
part("diffusion", "local", "mine.gguf")
with open(os.path.join(A.sd_local_dir(), "bad.gguf"), "wb") as fh:
    fh.write(b"<html>not a model")
os.symlink("/etc/hosts", os.path.join(A.sd_local_dir(), "link.gguf"))
refs = {x["ref"]: x for x in A.sd_files_list()}
check("  自己匯入的檔也在，捷徑不列", "local/mine.gguf" in refs and "local/link.gguf" not in refs)
spec = {"id": "my-model", "title": "我的模型", "kind": "image", "custom": True, "defaults": IMG,
        "parts": [{"role": "diffusion", "have": "local/mine.gguf"}, {"role": "llm", "have": "te/te.gguf"}]}
code, out = A.sd_download(json.loads(json.dumps(spec)))
mine = wait(lambda: next((m for m in A.sd_models() if m["title"] == "我的模型"), None), 5)
check("用現有的檔組一顆：不必下載，馬上能用", code == 200 and mine and mine["ready"] and mine.get("custom"), (code, out, mine))
for ref, why in (("../../etc/passwd", "往上跳的路徑"), ("local/link.gguf", "捷徑"), ("nope/x.gguf", "不在清單裡的檔")):
    s = json.loads(json.dumps(spec))
    s["parts"][0]["have"] = ref
    check(f"  {why}：不收", A.sd_download(s)[0] == 400)
s = json.loads(json.dumps(spec))
s["parts"][0]["have"] = "local/bad.gguf"
check("  檔頭不是模型的檔：不收", A.sd_download(s)[0] == 400)
mpath = os.path.join(A.sd_local_dir(), "mine.gguf")
check("移除時選保留檔案：清單沒了、檔還在", A.sd_delete(mine["id"], keep_files=True)[0] == 200 and os.path.isfile(mpath)
      and not [m for m in A.sd_models() if m["title"] == "我的模型"])
A.sd_download(json.loads(json.dumps(spec)))
mine = wait(lambda: next((m for m in A.sd_models() if m["title"] == "我的模型"), None), 5)
check("  沒選保留：獨用的檔刪掉，別顆共用的文字編碼器留著", A.sd_delete(mine["id"])[0] == 200 and not os.path.exists(mpath)
      and os.path.isfile(os.path.join(A.sd_root(), "te", "te.gguf")))

# ================================================================ 5. 作品資料夾


def drop(name, data):
    with open(os.path.join(A.GEN_DIR, name), "wb") as f:
        f.write(data)


def scan():
    A._GEN["scan"] = 0
    A.sd_gen_scan()
    return {x["out"]: x for x in A.sd_jobs_list() if x.get("imported")}


PNGB = b"\x89PNG\r\n\x1a\n" + bytes(64)
drop("我的照片.png", PNGB)
drop("fake.mp4", b"#!/bin/sh\n" + bytes(64))
drop("0123abcd-init.png", PNGB)
os.symlink("/etc/hosts", os.path.join(A.GEN_DIR, "hosts.png"))
check("剛放進來的檔先不收（可能還在複製）", "我的照片.png" not in scan())
drop("big.png", PNGB)
got = scan()
check("大小不再變就出現在作品裡", set(got) == {"我的照片.png"}, list(got))
drop("big.png", PNGB * 2)
check("  還在變大的檔繼續等", "big.png" not in scan() and "big.png" in scan())
j = got["我的照片.png"]
check("  沒有擁有者（只有管理員看得到）、內容拿得到", j["by"] == "" and A.sd_output(j["id"])[0] == 200)
keep, A.SD_KEEP = A.SD_KEEP, 1
with A._GEN_LOCK:
    A._GEN["jobs"].extend({"id": f"0000000{i}", "state": "done", "kind": "image", "out": f"0000000{i}.png"} for i in range(3))
    A._sd_trim_locked()
check("  超過保留件數時只清自己產的，使用者放進來的檔不刪", "我的照片.png" in scan() and os.path.isfile(os.path.join(A.GEN_DIR, "我的照片.png"))
      and sum(1 for x in A.sd_jobs_list() if not x.get("imported")) == 1)
A.SD_KEEP = keep
os.remove(os.path.join(A.GEN_DIR, "我的照片.png"))
check("  檔案拿走了，清單跟著拿掉", "我的照片.png" not in scan())

# ================================================================ 6. 送檔
check("Range：一般、到檔尾、最後幾個位元組", (A.http_range("bytes=0-9", 100), A.http_range("bytes=90-", 100), A.http_range("bytes=-5", 100), A.http_range("bytes=5-999", 100))
      == ((0, 9), (90, 99), (95, 99), (5, 99)))
check("  沒帶、看不懂、多段：照送整個檔", (A.http_range(None, 9), A.http_range("bytes=-", 9), A.http_range("bytes=0-1,3-4", 9), A.http_range("items=0-1", 9)) == (None,) * 4)
A.AGENT_TOKEN = getattr(A, "AGENT_TOKEN", "")
srv = ThreadingHTTPServer(("127.0.0.1", 0), A.Handler)
threading.Thread(target=srv.serve_forever, daemon=True).start()
URL = f"http://127.0.0.1:{srv.server_address[1]}"
TOKEN = open(A.TOKEN_FILE).read().strip() if hasattr(A, "TOKEN_FILE") and os.path.isfile(A.TOKEN_FILE) else ""


def get(path, rng=None, token=None):
    r = urllib.request.Request(URL + path, headers={"Authorization": "Bearer " + (TOKEN if token is None else token), **({"Range": rng} if rng else {})})
    try:
        with urllib.request.urlopen(r, timeout=30) as resp:
            return resp.status, dict(resp.headers), resp.read()
    except urllib.error.HTTPError as ex:
        return ex.code, dict(ex.headers), ex.read()


jb = next(x for x in A.sd_jobs_list() if x["out"] == "big.png")
body = open(os.path.join(A.GEN_DIR, "big.png"), "rb").read()
st, h, b = get(f"/sd/jobs/{jb['id']}/file/0")
check("整個檔：內容與型別對，標明可以分段", (st, b == body, h.get("Accept-Ranges"), h.get("Content-Type")) == (200, True, "bytes", "image/png"), (st, h))
st, h, b = get(f"/sd/jobs/{jb['id']}/file/0", "bytes=8-15")
check("  分段：206、只回那一段", (st, b, h.get("Content-Range")) == (206, body[8:16], f"bytes 8-15/{len(body)}"), (st, h))
check("  主控台的拿法：先問大小，再指定哪一段", json.loads(get(f"/sd/jobs/{jb['id']}/file/0?info=1")[2])["size"] == len(body)
      and get(f"/sd/jobs/{jb['id']}/file/0?r=8-15")[2] == body[8:16])
check("  超出檔尾：416", get(f"/sd/jobs/{jb['id']}/file/0", "bytes=99999-")[0] == 416)
check("  沒有這一張、沒有這件：404", get(f"/sd/jobs/{jb['id']}/file/3")[0] == 404 and get("/sd/jobs/ffffffff/file/0")[0] == 404)
if TOKEN:
    check("  沒帶代理金鑰：401", get(f"/sd/jobs/{jb['id']}/file/0", token="")[0] in (401, 403))

plat = A._ff_plat()
buf = io.BytesIO()
with zipfile.ZipFile(buf, "w") as z:
    z.writestr("imageio_ffmpeg/binaries/ffmpeg-test-v7", "#!/bin/sh\necho ffmpeg version 7\n")
blob = buf.getvalue()
real_open = urllib.request.urlopen


class Resp(io.BytesIO):
    status = 200


A.urllib.request.urlopen = lambda req, timeout=0: Resp(blob)
which, A.shutil.which = A.shutil.which, lambda n: None
A.FF_WHEELS = {plat: ("x/imageio.whl", len(blob), "0" * 64)}
check("沒有影片工具時講要做什麼", "安裝影片工具" in (A.ffmpeg_run(["-i", "x"]) or "") and not A.ffmpeg_status()["ready"])
A.ffmpeg_install()
wait(lambda: A._FF["state"] != "running")
check("影片工具：雜湊不對就不裝", A._FF["state"] == "failed" and A.ffmpeg_exe() is None, A._FF)
if os.name != "nt":
    A.FF_WHEELS = {plat: ("x/imageio.whl", len(blob), hashlib.sha256(blob).hexdigest())}
    A.ffmpeg_install()
    wait(lambda: A._FF["state"] != "running")
    check("  雜湊對：裝好、用的是自己裝的那一支", A._FF["state"] == "done" and A.ffmpeg_status()["own"], A._FF)
    os.remove(A.ffmpeg_exe())
A.shutil.which, A.urllib.request.urlopen = which, real_open

# ================================================================ 7. 仿拍影片
check("切點整理：太短的併掉", A.remake_split([0.2, 3.0, 3.3, 6.0], 8.0) == [{"start": 0.0, "end": 3.0}, {"start": 3.0, "end": 6.0}, {"start": 6.0, "end": 8.0}])
many = A.remake_split([float(i) for i in range(1, 60)], 60.0)
check("  鏡頭太多時併到上限，頭尾接得起來", len(many) == A.REMAKE_SHOTS and many[0]["start"] == 0 and many[-1]["end"] == 60
      and all(a["end"] == b["start"] for a, b in zip(many, many[1:])))
if FF:
    ref = os.path.join(TMP, "ref.mp4")
    ff("-f", "lavfi", "-i", "color=red:s=320x180:r=24:d=2", "-f", "lavfi", "-i", "color=blue:s=320x180:r=24:d=1.5", "-f", "lavfi", "-i", "testsrc2=s=320x180:r=24:d=2",
       "-filter_complex", "[0][1][2]concat=n=3:v=1:a=0", "-c:v", "libx264", "-pix_fmt", "yuv420p", ref)
    up = upload("remake", ref)
    code, out = A.remake_cuts({"up": up, "by": "u1"})
    check("切出三個鏡頭，切點對", code == 200 and [round(s["start"], 1) for s in out["shots"]] == [0.0, 2.0, 3.5], (code, out))
    check("  別人用不到這支原片", A.remake_cuts({"up": up, "by": "u2"})[0] == 404 and A.remake_frames({"up": up, "by": "u2", "at": [1]})[0] == 404)
    code, out = A.remake_frames({"up": up, "by": "u1", "at": [1.0, 2.5]})
    check("取關鍵格：JPEG", code == 200 and len(out["frames"]) == 2 and base64.b64decode(out["frames"][0]).startswith(b"\xff\xd8"), code)
    check("  時間點亂給：擋", all(A.remake_frames({"up": up, "by": "u1", "at": x})[0] == 400 for x in ([], [-1], ["1"], [1] * 5, None)))
    f = A._lip_up_file(up, "mp4")
    check("分析完刪原片", A.remake_drop({"up": up, "by": "u2"})[0] == 404 and A.remake_drop({"up": up, "by": "u1"})[0] == 200 and not os.path.exists(f))
    trick = os.path.join(TMP, "trick.mp4")
    with open(trick, "wb") as fh:
        fh.write(b"\x00\x00\x00\x18ftypmp42" + b"#EXTM3U\nhttp://127.0.0.1:9/x\n" * 4)
    check("假影片：講讀不出來", A.remake_cuts({"up": upload("remake", trick), "by": "u1"})[0] == 400)
    _, a = run({"model": "plain"})
    _, b = run({"model": "plain"})
    code, out = A.remake_join({"jobs": [a["id"], b["id"], a["id"]], "secs": [0.5, 0, 1.0], "width": 256, "height": 192, "fps": 24, "by": "u1", "title": "成品"})
    jj = code == 200 and wait(lambda: (lambda x: x if x["state"] != "running" else None)(A._sd_job(out["id"])))
    info = jj and A.media_info(os.path.join(A.GEN_DIR, jj["out"]))
    check("接片：三段接起來，長度、尺寸、聲音都對", jj and jj["state"] == "done" and jj["by"] == "u1" and abs(info["secs"] - 2.5) < 0.2 and (info["w"], info["h"], info["audio"]) == (256, 192, True), (code, out, jj, info))
    check("  別人的作品接不進來", A.remake_join({"jobs": [a["id"]], "width": 256, "height": 192, "by": "u2"})[0] == 409)
    check("  尺寸亂給：擋", A.remake_join({"jobs": [a["id"]], "width": 255, "height": 192, "by": "u1"})[0] == 400)
    st, h, data = get(f"/sd/jobs/{a['id']}/file/0/mp4")
    check("WebM轉成MP4下載", (st, h.get("Content-Type"), data[4:8]) == (200, "video/mp4", b"ftyp"), (st, h))
else:
    print("[略過] 這台沒有FFmpeg：切鏡頭、取關鍵格、接片、轉MP4")

srv.shutdown()
print("\n全部通過" if OK else "\n有項目失敗")
sys.exit(0 if OK else 1)
