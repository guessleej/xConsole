#!/usr/bin/env python3
"""對口型影片的自我檢查（不連外、不需要顯示卡，下載與執行端都用替身）：
1. 硬體門檻：不是Linux／Windows、沒有NVIDIA、運算能力不到8.0、驅動太舊、顯存不到8 GiB、Jetson Orin都擋並講原因；顯存小提醒480P
2. 一鍵準備：下載接續（Range）、伺服器不支援接續就從頭、取消留著.part下次接、雜湊對不上刪掉；磁碟不夠事先擋；
   整段流程（執行環境的每一步用替身）跑完寫ready.json，sage裝不起來只提醒；取消、失敗都停在對的狀態
3. 上傳：看檔頭不看副檔名、分塊順序與擁有者要對、大小上限、每人份數上限；預覽只給自己的
4. 准入：三種記憶體架構，各自擋在對的地方；准入的估算跟執行端同一條公式
5. 產生：欄位檢查、執行端核對雜湊與標記、進度解析、取消、錯誤訊息、作品牆（mp4、刪除帶走素材）、複用
6. 主控台：一般使用者只能上傳與產生，帳號與管理員身分由主控台填，產生時附上執行端
跑法：python3 test_lipsync.py
"""
import base64
import hashlib
import json
import os
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

TMP = tempfile.mkdtemp(prefix="xc-lip-")
os.environ["HOME"] = TMP
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "agent")]
import lipsync_runner as LR  # noqa: E402
import xconsole_agent as A  # noqa: E402
import xconsole_server as X  # noqa: E402

GIB = A.GIB
OK = True


def check(name, cond, detail=""):
    global OK
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"：{detail}" if detail and not cond else ""))
    OK = OK and bool(cond)


# ---- 假的下載來源：可以關掉接續、記下每次的Range
FILES = {}
SEEN = []
NO_RANGE = {"on": False}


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
        SEEN.append((self.path, rng))
        start = int(rng.split("=")[1].rstrip("-")) if rng and not NO_RANGE["on"] else 0
        self.send_response(206 if start else 200)
        self.send_header("Content-Length", str(len(data) - start))
        self.end_headers()
        try:
            self.wfile.write(data[start:])
        except ConnectionError:
            pass                       # 取消的那一次是下載端先關連線


SRV = ThreadingHTTPServer(("127.0.0.1", 0), Src)
threading.Thread(target=SRV.serve_forever, daemon=True).start()
BASE = f"http://127.0.0.1:{SRV.server_address[1]}"


def new_job(total=0):
    return {"phase": "models", "done_bytes": 0, "total_bytes": total, "_cancel": False, "_speed": [], "speed": None, "eta": None,
            "warnings": [], "files_done": 0}


def sha(b):
    return hashlib.sha256(b).hexdigest()


def git_sha(b):
    return "git:" + hashlib.sha1(b"blob %d\0" % len(b) + b).hexdigest()


def wait(fn, sec=20):
    end = time.time() + sec
    while time.time() < end:
        if fn():
            return True
        time.sleep(0.05)
    return False


REG_DISCRETE = {"machine": {"memory_model": "discrete"}}
REG_UNIFIED = {"machine": {"memory_model": "unified_single"}}
GPU_4090 = {"id": "0", "name": "RTX 4090", "vram_gib": 24.0, "cc": 8.9, "driver": 580}


def hw_case(name, gpus, reg=REG_DISCRETE, os_name="linux", tegra=None, ram=64.0, want_reason=None, want_warn=None):
    A.OS, A.lip_gpus, A._lip_tegra = os_name, (lambda: [dict(g) for g in gpus]), (lambda: tegra)
    A.ram_pool = lambda: {"total_gib": ram, "free_gib": ram - 4, "used_gib": 4.0}
    reasons, warnings, hw = A.lip_hw(reg)
    good = (any(want_reason in r for r in reasons) if want_reason else not reasons) and \
        (any(want_warn in w for w in warnings) if want_warn else True)
    check(name, good, (reasons, warnings))
    return hw


def main():
    real = {k: getattr(A, k) for k in ("OS", "lip_gpus", "_lip_tegra", "ram_pool", "registry", "lip_root", "disk_free", "_lip_plat",
                                       "_lip_run_step", "sh", "lip_hw", "LIP_SHARED", "LIP_VARIANTS", "hardware", "pools")}

    # ---- 1. 硬體門檻
    hw_case("macOS：講清楚要Linux或Windows", [GPU_4090], os_name="darwin", want_reason="Linux或Windows")
    hw_case("沒有NVIDIA：AMD、Intel、Apple跑不動", [], want_reason="沒有偵測到NVIDIA")
    hw_case("運算能力7.5（T4、RTX 20系列）：沒有bf16擋下", [{**GPU_4090, "cc": 7.5, "name": "Tesla T4"}], want_reason="運算能力是7.5")
    hw_case("驅動太舊擋下", [{**GPU_4090, "driver": 535}], want_reason="驅動太舊")
    hw_case("顯存6 GiB擋下", [{**GPU_4090, "vram_gib": 6.0, "name": "RTX 3060 Laptop"}], want_reason="至少要8 GiB")
    hw_case("顯存10 GiB：能做，提醒用480P", [{**GPU_4090, "vram_gib": 10.0}], want_warn="480P")
    hw_case("Jetson Orin（R36）擋下", [{**GPU_4090, "vram_gib": None, "cc": 8.7}], reg=REG_UNIFIED, tegra=36, want_reason="Jetson Orin")
    hw = hw_case("DGX Spark：顯存回[N/A]改用統一記憶體的大小", [{**GPU_4090, "vram_gib": None, "cc": 12.1, "name": "GB10"}],
                 reg=REG_UNIFIED, tegra=None, ram=120.0)
    check("  統一記憶體自動選高品質", hw.get("vram_gib") == 120.0 and A.lip_variant_auto(hw) == "fp8", hw)
    check("系統記憶體32 GiB的獨立顯卡自動選省記憶體", A.lip_variant_auto({"ram_gib": 32, "unified": False}) == "q4")
    hw_case("Blackwell配驅動575：沒有對應的PyTorch，擋下要580", [{**GPU_4090, "cc": 12.0, "name": "RTX 5090", "driver": 575}],
            want_reason="580以上")
    check("驅動580用CUDA 13.0的PyTorch、560～579用12.6", A.lip_torch_pick(590)[1] == "cu130" and A.lip_torch_pick(575)[1] == "cu126"
          and A.lip_torch_pick(560)[1] == "cu126" and A.lip_torch_pick(555) is None)
    reqs = sorted(x.split("#")[0].strip() for x in open(os.path.join(os.path.dirname(HERE), "requirements-lipsync.txt"), encoding="utf-8")
                  if x.split("#")[0].strip())
    pins = sorted(set(A.LIP_PIP + A.LIP_PIP_NODEPS + [A.LIP_SAGE, A.LIP_TRITON_WIN]
                      + [f"torch=={t[2]}" for t in A.LIP_TORCH] + [f"torchvision=={t[3]}" for t in A.LIP_TORCH]))
    check("requirements-lipsync.txt跟對口型環境的套件清單一致（CI拿它跑pip-audit）", reqs == pins,
          f"只在檔案：{sorted(set(reqs) - set(pins))}；只在程式：{sorted(set(pins) - set(reqs))}")
    check("  每個套件都釘死版本（pip-audit用--no-deps，沒釘的掃不到）", all("==" in x for x in pins), pins)
    check("所有中國來源的元件都標出來，Demucs不是", {p["part"]: p["cn"] for p in A.LIP_PARTS}.get("Demucs htdemucs") is False
          and all(p["cn"] for p in A.LIP_PARTS if p["part"].startswith(("InfiniteTalk", "Wan2.1", "chinese-wav2vec2"))))

    # ---- 2. 下載：接續、取消、雜湊
    root = os.path.join(TMP, "models", "lipsync")
    data = os.urandom(3 << 20) + b"tail"
    FILES["/f/a.bin"] = data
    dest = os.path.join(root, "x", "a.bin")
    os.makedirs(os.path.dirname(dest))
    with open(dest + ".part", "wb") as fh:
        fh.write(data[:1 << 20])
    SEEN.clear()
    job = new_job(len(data) - (1 << 20))
    A._lip_fetch(job, BASE + "/f/a.bin", dest, len(data), sha(data), False)
    check("接續下載：帶Range從斷掉的地方接，完成才改名", SEEN == [("/f/a.bin", f"bytes={1 << 20}-")] and open(dest, "rb").read() == data
          and not os.path.exists(dest + ".part"), SEEN)
    check("  進度只算這次下載的位元組", job["done_bytes"] == len(data) - (1 << 20) and job["phase"] == "models", job["done_bytes"])
    os.remove(dest)
    with open(dest + ".part", "wb") as fh:
        fh.write(data[:5])
    NO_RANGE["on"] = True
    A._lip_fetch(new_job(), BASE + "/f/a.bin", dest, len(data), sha(data), False)
    NO_RANGE["on"] = False
    check("伺服器不支援接續（回200）：從頭寫，不會接成壞檔", open(dest, "rb").read() == data)
    os.remove(dest)
    job = new_job()
    job["_cancel"] = True
    try:
        A._lip_fetch(job, BASE + "/f/a.bin", dest, len(data), sha(data), False)
        got = "沒有停"
    except A._LipCancel:
        got = "停了"
    check("取消：停下來、不留完成的檔", got == "停了" and not os.path.exists(dest))
    os.remove(dest + ".part")
    try:
        A._lip_fetch(new_job(), BASE + "/f/a.bin", dest, len(data), sha(b"other"), False)
        got = ""
    except RuntimeError as ex:
        got = str(ex)
    check("雜湊對不上：刪掉、講原因", "雜湊對不上" in got and not os.path.exists(dest) and not os.path.exists(dest + ".part"), got)
    small = b'{"a": 1}\n'
    FILES["/f/c.json"] = small
    A._lip_fetch(new_job(), BASE + "/f/c.json", os.path.join(root, "c.json"), len(small), git_sha(small), False)
    check("Hugging Face小檔用git blob的sha1核對", open(os.path.join(root, "c.json"), "rb").read() == small)
    for bad in ("../escape", "/etc/passwd", "a/../../b"):
        try:
            A._lip_path(root, bad)
            got = "放行"
        except ValueError:
            got = "擋下"
        check(f"存放位置跳不出對口型資料夾：{bad}", got == "擋下")

    # ---- 2b. 一鍵準備的整段流程（執行環境的步驟用替身，模型從假來源下載）
    m1, m2, m3 = os.urandom(70000), os.urandom(50000), os.urandom(40000)
    FILES.update({"/m/shared": m1, "/m/fp8": m2, "/m/q4": m3})
    A.LIP_SHARED = [("shared/s.bin", BASE + "/m/shared", "", len(m1), sha(m1))]
    A.LIP_VARIANTS = {"fp8": [("dit/fp8.bin", BASE + "/m/fp8", "", len(m2), sha(m2))],
                      "q4": [("dit/q4.bin", BASE + "/m/q4", "", len(m3), sha(m3))]}
    A.lip_root = lambda reg=None: root
    A.registry = lambda: REG_DISCRETE
    A.lip_hw = lambda reg=None: ([], [], {"gpu": "RTX 4090", "vram_gib": 24.0, "cc": 8.9, "driver": 580, "ram_gib": 32.0, "unified": False})
    A._lip_plat = lambda: "linux-x86_64"
    A.OS = "linux"
    uv = os.path.join(root, "env", "uv", "uv")
    os.makedirs(os.path.dirname(uv))
    open(uv, "w").close()
    os.makedirs(A._lip_code_dir(root))
    with open(os.path.join(A._lip_code_dir(root), ".xc-ok"), "w") as fh:
        fh.write(A.LIP_COMMIT)
    A.disk_free = lambda p: (1.0, 100.0)      # 跟真的一樣回GiB
    code, out = A.lip_setup({"variant": "auto"})
    check("磁碟不夠：開始前就擋下，講要多少、剩多少、怎麼改", code == 409 and "磁碟空間不夠" in out["error"] and "模型存放區" in out["error"]
          and out["need_gib"] > 7, out)
    A.disk_free = lambda p: (500.0, 1000.0)
    check("  狀態顯示的剩餘空間單位是GiB（disk_free本來就回GiB，不能再除一次）", A.lip_status()[1]["disk_free_gib"] == 500.0,
          A.lip_status()[1]["disk_free_gib"])
    steps = []

    def fake_step(job, argv, env, log):
        steps.append([os.path.basename(str(argv[0]))] + [str(a) for a in argv[1:]])
        if A.LIP_SAGE in argv:
            raise RuntimeError("沒有對應的wheel")
        if argv[1] == "venv":
            py = A._lip_python(root)
            os.makedirs(os.path.dirname(py), exist_ok=True)
            open(py, "w").close()
    A._lip_run_step = fake_step
    A.sh = lambda argv, timeout=None: (0, "2.9.1+cu130 13.0 True\n", "")
    code, out = A.lip_setup({"variant": "auto"})
    check("一鍵準備開始：系統記憶體32 GiB自動選省記憶體", code == 200 and out["variant"] == "q4", out)
    check("  同時按第二次擋下", A.lip_setup({"variant": "q4"})[0] == 409)
    wait(lambda: A._LIP["setup"]["state"] != "running")
    job = A._LIP["setup"]
    ready = json.load(open(os.path.join(root, "env", "ready.json")))
    check("跑完：寫ready.json、模型下載齊、狀態變成可以用", job["state"] == "done" and ready["cuda"] == "13.0" and ready["sage"] is False
          and A.lip_status()[1]["ready"] and A.lip_status()[1]["variant"] == "q4", (job, ready))
    check("  sage裝不起來只提醒，不讓整個失敗", job["warnings"] == ["sage_install"])
    check("  安裝步驟的參數是清單、版本都釘死", all(isinstance(s, list) for s in steps)
          and any(f"torch=={A.LIP_TORCH[0][2]}" in s for s in steps)
          and any("https://download.pytorch.org/whl/cu130" in s for s in steps)
          and any("--no-deps" in s and "demucs==4.0.1" in s for s in steps)
          and not any(a.startswith("torchaudio") for s in steps for a in s), steps)
    check("  ready.json記下套件清單的指紋", ready["pins"] == A._lip_pins(), ready)
    st = A.lip_status()[1]
    check("狀態：每一版的大小、缺多少、預設哪一份", st["variants"]["q4"]["ready"] and not st["variants"]["fp8"]["ready"]
          and st["variants"]["fp8"]["missing_gib"] >= 0 and st["both"] is False, st["variants"])
    # 套件清單換過（例如升級有弱點的版本）：舊環境不算準備好，重按一鍵準備整個venv重建
    with open(os.path.join(root, "env", "ready.json"), "w") as fh:
        json.dump({**ready, "pins": "0" * 16}, fh)
    stale = os.path.join(os.path.dirname(A._lip_python(root)), "stale-torchaudio")
    open(stale, "w").close()
    check("套件清單換過：舊環境不算準備好", A._lip_ready(root) is None and not A.lip_status()[1]["env"])
    steps.clear()
    check("  重按一鍵準備可以開始", A.lip_setup({"variant": "q4"})[0] == 200)
    wait(lambda: A._LIP["setup"]["state"] != "running")
    check("  舊venv整個刪掉重建、寫回新的指紋", A._LIP["setup"]["state"] == "done" and not os.path.exists(stale)
          and any(x[1] == "venv" for x in steps) and A._lip_ready(root) is not None, steps[:2])
    # 第二份：第一個檔下到一半取消，再按一次接著下
    FILES["/m/fp8"] = m2
    A._LIP["setup"] = None
    gate = threading.Event()
    real_fetch = A._lip_fetch

    def slow_fetch(job, url, dest, size, want, hf):
        if url.endswith("/m/fp8") and not gate.is_set():
            with open(dest + ".part", "wb") as fh:
                fh.write(m2[:1000])
            job["_cancel"] = True
            gate.set()
            raise A._LipCancel()
        return real_fetch(job, url, dest, size, want, hf)
    A._lip_fetch = slow_fetch
    A.lip_setup({"variant": "fp8"})
    wait(lambda: A._LIP["setup"]["state"] != "running")
    check("取消：狀態是已取消，.part留著", A._LIP["setup"]["state"] == "cancelled" and os.path.isfile(os.path.join(root, "dit", "fp8.bin.part")))
    SEEN.clear()
    A._lip_fetch = real_fetch
    A.lip_setup({"variant": "fp8"})
    wait(lambda: A._LIP["setup"]["state"] != "running")
    check("再按一次：從斷掉的地方接著下完", A._LIP["setup"]["state"] == "done" and ("/m/fp8", "bytes=1000-") in SEEN, SEEN)
    st = A.lip_status()[1]
    check("兩份都下載了：畫面提示可以刪一份", st["both"] is True)
    code, out = A.lip_delete_variant({"variant": "q4"})
    check("刪掉省記憶體版：只刪那一份，共用的留著", code == 200 and not os.path.exists(os.path.join(root, "dit", "q4.bin"))
          and os.path.isfile(os.path.join(root, "shared", "s.bin")), out)
    FILES["/m/q4"] = b"changed upstream"
    A.LIP_VARIANTS["q4"] = [("dit/q4.bin", BASE + "/m/q4", "", len(b"changed upstream"), sha(m3))]
    A._LIP["setup"] = None
    A.lip_setup({"variant": "q4"})
    wait(lambda: A._LIP["setup"]["state"] != "running")
    check("來源被換過：準備失敗並講雜湊對不上", A._LIP["setup"]["state"] == "failed" and "雜湊對不上" in A._LIP["setup"]["error"])
    A.LIP_VARIANTS["q4"] = [("dit/q4.bin", BASE + "/m/q4", "", len(m3), sha(m3))]

    # ---- 3. 上傳
    png = b"\x89PNG\r\n\x1a\n" + os.urandom(200)
    wav = b"RIFF\x00\x00\x00\x00WAVEfmt " + os.urandom(300)
    for head, kind, want in ((png, "media", "png"), (b"\xff\xd8\xff\xe0", "media", "jpg"), (b"RIFF\0\0\0\0WEBPVP8 ", "media", "webp"),
                             (b"\0\0\0\x20ftypisom", "media", "mp4"), (b"\0\0\0\x20ftypM4A ", "audio", "mp4"), (b"ID3\x04", "audio", "mp3"),
                             (b"fLaC", "audio", "flac"), (wav, "audio", "wav"), (b"OggS", "audio", "ogg"),
                             (png, "audio", None), (wav, "media", None), (b"<?php system($_GET[1]);", "media", None)):
        check(f"檔頭判斷：{kind} {head[:8]!r} → {want}", A.lip_sniff(head[:64], kind)[0] == want)

    def up(kind, blob, by="u1", chunk=None):
        chunk = chunk or len(blob)
        upid = ""
        for off in range(0, len(blob), chunk):
            code, out = A.lip_upload({"kind": kind, "name": f"x.{kind}", "offset": off, "total": len(blob), "up": upid,
                                      "b64": base64.b64encode(blob[off:off + chunk]).decode(), "by": by})
            if code != 200:
                return code, out
            upid = out["up"]
        return code, out
    code, out = up("media", png, chunk=64)
    check("分塊上傳：傳完才算好、種類是圖片", code == 200 and out["done"] and out["media_kind"] == "image", out)
    pic = out["up"]
    code, out = A.lip_upload({"kind": "media", "name": "a", "offset": 64, "total": len(png), "up": pic, "by": "u1",
                              "b64": base64.b64encode(png[:64]).decode()})
    check("已經傳完的再接一塊擋下", code == 409)
    c1, o1 = A.lip_upload({"kind": "media", "name": "a", "offset": 0, "total": 128, "by": "u1", "b64": base64.b64encode(png[:64]).decode()})
    c2, _ = A.lip_upload({"kind": "media", "name": "a", "offset": 64, "total": 128, "up": o1["up"], "by": "u2",
                          "b64": base64.b64encode(png[64:128]).decode()})
    check("別人不能接著傳我的上傳", c2 == 409)
    check("檔頭不對：415", up("media", b"MZ" + os.urandom(100))[0] == 415)
    check("超過大小上限：413", A.lip_upload({"kind": "audio", "name": "a", "offset": 0, "total": A.LIP_UP_MAX["audio"] + 1, "by": "u1",
                                         "b64": base64.b64encode(wav[:64]).decode()})[0] == 413)
    check("一塊太大擋下", A.lip_upload({"kind": "audio", "name": "a", "offset": 0, "total": A.LIP_UP_CHUNK + 1, "by": "u1",
                                    "b64": base64.b64encode(b"\0" * (A.LIP_UP_CHUNK + 1)).decode()})[0] == 400)
    check("名稱裡的路徑字元拿掉", A.lip_upload({"kind": "audio", "name": "../../x\\y", "offset": 0, "total": len(wav), "by": "u1",
                                         "b64": base64.b64encode(wav).decode()})[1]["done"]
          and all("/" not in r["name"] and "\\" not in r["name"] for r in A._lip_ups().values()))
    check("預覽：自己的拿得到，別人的拿不到，管理員拿得到", A.lip_upload_preview(pic, "u1", False)[0] == 200
          and A.lip_upload_preview(pic, "u2", False)[0] == 404 and A.lip_upload_preview(pic, "admin", True)[0] == 200)
    check("  上傳編號格式不對直接擋", A.lip_upload_preview("../../etc", "u1", True)[0] == 404)
    for _ in range(A.LIP_UP_PER_USER + 2):
        up("audio", wav, by="u9")
    check(f"每人最多留{A.LIP_UP_PER_USER}份，舊的先刪", sum(1 for r in A._lip_ups().values() if r["by"] == "u9") <= A.LIP_UP_PER_USER)
    rows = A._lip_ups()
    old = next(iter(rows))
    rows[old]["at"] = 1
    A._lip_ups_save(rows)
    A._lip_up_prune(rows)
    check("放超過一天的上傳自動清掉", old not in rows)

    # ---- 4. 准入
    for h, w in ((448, 896), (704, 1280), (480, 832)):
        check(f"准入估算跟執行端同一條公式（{w}×{h}）", abs(A.lip_reserve_gib(h, w) - LR.compute_reserve_gib(h, w)) < 1e-9)
    A.SOFT_FLOOR = False
    A.lip_hw = lambda reg=None: ([], [], {"gpu": "GB10", "vram_gib": 120, "cc": 12.1, "driver": 580, "ram_gib": 120, "unified": True})
    spark = {"memory_model": "unified_single", "floors": {"ram": 12, "vram": 0}, "unified": {"free_gib": 100.0}, "ram": {"free_gib": 100.0}}
    v = A.lip_admit({"size": "480", "variant": "fp8"}, REG_UNIFIED, spark)
    check("DGX Spark剩100 GiB：高品質480P放行", v["allow"] and v["plan"]["unified"], v)
    v = A.lip_admit({"size": "720", "variant": "fp8"}, REG_UNIFIED, {**spark, "unified": {"free_gib": 30.0}})
    check("  統一記憶體只剩30 GiB：擋下並講會把整台拖死", not v["allow"] and "拖死" in v["reasons"][0], v["reasons"])
    A.lip_hw = lambda reg=None: ([], [], {"gpu": "RTX 4090", "vram_gib": 24, "cc": 8.9, "driver": 580, "ram_gib": 32, "unified": False})
    pc = {"memory_model": "discrete", "floors": {"ram": 4, "vram": 1}, "bindable": True,
          "gpus": [{"id": "0", "free_gib": 23.0}, {"id": "1", "free_gib": 7.0}], "ram": {"free_gib": 28.0}, "vram": {"free_gib": 30.0}}
    v = A.lip_admit({"size": "480", "variant": "q4"}, REG_DISCRETE, pc)
    check("RTX 4090＋32 GiB：省記憶體480P放行，綁空的那張卡", v["allow"] and v["plan"]["gpu"] == "0" and v["plan"]["vram_cap_gib"] == 22.0, v)
    v = A.lip_admit({"size": "480", "variant": "fp8"}, REG_DISCRETE, {**pc, "ram": {"free_gib": 18.0}})
    check("  系統記憶體只剩18 GiB載高品質：擋下並建議Q4", not v["allow"] and "Q4" in v["reasons"][0], v["reasons"])
    v = A.lip_admit({"size": "720"}, REG_DISCRETE, {**pc, "gpus": [{"id": "0", "free_gib": 5.0}]})
    check("  顯存只剩5 GiB的720P：擋下並建議480P", not v["allow"] and "480P" in v["reasons"][0], v["reasons"])
    check("  自訂尺寸超出範圍擋下", not A.lip_admit({"size": "custom", "width": 4000, "height": 100}, REG_DISCRETE, pc)["allow"])
    A.SOFT_FLOOR = True
    v = A.lip_admit({"size": "480", "variant": "fp8"}, REG_DISCRETE, {**pc, "ram": {"free_gib": 25.0}})
    check("Windows記憶體略低於底線只提醒，不擋", v["allow"] and v["warnings"], v)
    A.SOFT_FLOOR = False

    # ---- 5. 欄位檢查
    def bad(body):
        try:
            A.lip_check(body)
            return ""
        except ValueError as ex:
            return str(ex)
    check("步數0擋下", "步數" in bad({"steps": 0}))
    check("只產2秒擋下（至少4秒）", "至少要4秒" in bad({"max_secs": 2}))
    check("只產超過10分鐘擋下", "0～600" in bad({"max_secs": 601}))
    check("裁切框超出畫面擋下", "超出" in bad({"crop": {"x": 0.6, "y": 0, "w": 0.6, "h": 0.5}}))
    check("裁切框不是數字擋下", "格式" in bad({"crop": {"x": "a", "y": 0, "w": 1, "h": 1}}))
    p = A.lip_check({"accel": False, "seed": -1, "crop": {"x": 0.1, "y": 0.2, "w": 0.5, "h": 0.5}, "vocals": "rm -rf /"})
    check("沒開加速預設40步、-1換成隨機種子、人聲只有兩種", p["steps"] == 40 and 0 <= p["seed"] < 2 ** 31 and p["vocals"] == "separate"
          and p["prompt"], p)

    # ---- 執行端：主控台帶來的檔要核對
    src = open(os.path.join(os.path.dirname(HERE), "agent", "lipsync_runner.py"), "rb").read()
    b64 = base64.b64encode(src).decode()
    check("執行端：雜湊對才寫入", A._lip_install_runner(root, b64, sha(src)) == os.path.realpath(os.path.join(root, "runner", "lipsync_runner.py")))
    check("  雜湊不對擋下", A._lip_install_runner(root, b64, sha(b"x")) is None)
    fake = b"# -*- coding: utf-8 -*-\nimport os\nos.system('x')\n"
    check("  沒有標記（不是我們的執行端）擋下", A._lip_install_runner(root, base64.b64encode(fake).decode(), sha(fake)) is None)
    broken = src.replace(b"def main(", b"def main((", 1)
    check("  編譯不過擋下", A._lip_install_runner(root, base64.b64encode(broken).decode(), sha(broken)) is None)

    # ---- 進度解析
    j = {"steps": 4, "accel": True}
    for ev in ({"stage": "audio"}, {"stage": "plan", "clips": 3, "frames": 230, "secs": 9.2}, {"stage": "text", "width": 832, "height": 480},
               {"stage": "ready", "steps": 4, "resident": 30, "blocks": 40}, {"warn": "sage_off"},
               {"stage": "gen", "clip": 2, "clips": 3, "step": 2, "steps": 4, "eta": 50}):
        A.lip_apply_event(j, ev)
    check("進度：第2／3段第2步＝第6／12步、百分比、剩餘時間", j["step"] == 6 and j["total"] == 12 and j["pct"] == 50.0 and j["eta"] == 50
          and j["clips"] == 3 and j["width"] == 832, j)
    check("  sage改回一般注意力的提醒講人話", any("sage-attention" in w for w in j["warnings"]))
    A.lip_apply_event(j, {"stage": "done", "secs": 9.2, "width": 832, "height": 480, "accel": False})
    A.lip_apply_event(j, {"error": "oom"})
    check("  加速沒套上時紀錄改成沒加速；顯存爆掉的錯誤講怎麼改", j["accel"] is False and "480P" in j["_error"])

    # ---- 產生：用替身執行端跑完整個流程（上傳→產生→進度→作品牆→複用→刪除）
    fake_runner = os.path.join(TMP, "fake_runner.py")
    with open(fake_runner, "w", encoding="utf-8") as fh:
        fh.write("import json,sys,time\n"
                 "job=json.load(open(sys.argv[-1]))\n"
                 "def e(**k):print('@@XC '+json.dumps(k),flush=True)\n"
                 "e(stage='plan',clips=2,frames=150,secs=6.0)\n"
                 "e(stage='text',width=832,height=480)\n"
                 "e(stage='ready',steps=4,resident=40,blocks=40)\n"
                 "if 'sleep' in job['prompt']:\n"
                 "    e(stage='gen',clip=1,clips=2,step=1,steps=4,eta=99)\n"
                 "    time.sleep(60)\n"
                 "if 'oom' in job['prompt']:\n"
                 "    e(error='oom');sys.exit(1)\n"
                 "for s in range(1,5):e(stage='gen',clip=2,clips=2,step=s,steps=4,eta=1)\n"
                 "open(job['out'],'wb').write(b'\\0\\0\\0\\x20ftypisom'+b'0'*100)\n"
                 "e(stage='done',secs=6.0,width=832,height=480,accel=True)\n")
    A._lip_python = lambda r: sys.executable
    A._lip_install_runner = lambda r, b, s: fake_runner if s == "ok" else None
    A.hardware = lambda: {}
    A.pools = lambda reg, hw: {"memory_model": "discrete", "floors": {"ram": 0, "vram": 0}}
    A.ram_pool = lambda: {"total_gib": 64.0, "free_gib": 60.0, "used_gib": 4.0}
    A.lip_admit = lambda body, reg=None, hw_pools=None: {"allow": True, "reasons": [], "warnings": [], "plan": {"gpu": "0", "vram_cap_gib": 20}}
    A._LIP["setup"] = None

    last = {}

    def gen(prompt, by="u1", sha_="ok"):
        m = last["media"] = up("media", png, by=by)[1]["up"]
        a = last["audio"] = up("audio", wav, by=by)[1]["up"]
        return A.lip_generate({"media": m, "audio": a, "prompt": prompt, "size": "480", "accel": True, "by": by, "variant": "fp8",
                               "runner_b64": "", "runner_sha256": sha_, "crop": {"x": 0, "y": 0, "w": 0.5, "h": 0.5}})
    check("主控台帶來的執行端核對不過就不產", gen("x", sha_="bad")[0] == 400)
    m = up("media", png, by="u1")[1]["up"]
    a = up("audio", wav, by="u2")[1]["up"]
    check("用別人的上傳擋下", A.lip_generate({"media": m, "audio": a, "by": "u1", "variant": "fp8", "runner_sha256": "ok"})[0] == 400)
    code, out = gen("A person is talking.")
    jid, used = out.get("id"), dict(last)
    check("開始產：回工作編號", code == 200 and jid, out)
    check("  一次只產一件", gen("again")[0] == 409)
    wait(lambda: A._sd_job(jid)["state"] != "running")
    j = A.sd_job(jid)[1]
    check("產完：mp4、進度100%、影片秒數與尺寸記下來", j["state"] == "done" and j["out"] == f"{jid}.mp4" and j["pct"] == 100.0
          and j["secs_out"] == 6.0 and j["width"] == 832 and j["kind"] == "lipsync", j)
    check("  紀錄裡看不到執行端的進度行", not any(x.startswith("@@XC") for x in j["log_tail"]))
    check("  素材搬進作品資料夾、上傳區清掉", os.path.isfile(os.path.join(A.GEN_DIR, j["media"])) and not set(used.values()) & set(A._lip_ups())
          and j["media"] == f"{jid}-media.png" and j["audio"] == f"{jid}-audio.wav")
    code, o = A.sd_output(jid, 0)
    check("作品牆：mime是video/mp4", code == 200 and o["mime"] == "video/mp4", o.get("mime"))
    check("作品清單裡有這件、帶擁有者", any(x["id"] == jid and x["by"] == "u1" and x["kind"] == "lipsync" for x in A.sd_jobs_list()))
    code, r = A.lip_reuse({"job": jid, "by": "u2"})
    check("複用：別人的作品拿不到", code == 404)
    code, r = A.lip_reuse({"job": jid, "by": "u1"})
    check("複用：素材重新放進上傳區，設定帶回來", code == 200 and r["media"]["media_kind"] == "image" and r["settings"]["crop"]["w"] == 0.5
          and r["settings"]["prompt"] == "A person is talking." and A._lip_up_get(r["audio"]["up"], "u1", False), r)
    code, out = A.lip_generate({"media": r["media"]["up"], "audio": r["audio"]["up"], "prompt": "oom", "by": "u1", "variant": "fp8",
                                "runner_sha256": "ok"})
    wait(lambda: A._sd_job(out["id"])["state"] != "running")
    check("顯存爆掉：失敗原因講人話", A._sd_job(out["id"])["state"] == "failed" and "顯存不夠" in A._sd_job(out["id"])["error"],
          A._sd_job(out["id"])["error"])
    code, out = gen("sleep")
    wait(lambda: A._sd_job(out["id"]).get("clip") == 1)
    A.sd_cancel(out["id"])
    wait(lambda: A._sd_job(out["id"])["state"] != "running")
    check("取消：停掉執行端、狀態是已取消", A._sd_job(out["id"])["state"] == "cancelled")
    check("刪除作品：成片與兩個素材一起刪", A.sd_job_delete(jid)[0] == 200 and not any(
        os.path.exists(os.path.join(A.GEN_DIR, f"{jid}{s}")) for s in (".mp4", "-media.png", "-audio.wav")))

    for k, v in real.items():
        setattr(A, k, v)

    # ---- 6. 主控台：權限、身分由主控台填、產生時附執行端
    X.set_credentials("admin", "lip-admin-pw")
    X.set_credentials("u1", "lip-user-pw", role="user")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), X.Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    sent = []
    X.call_node = lambda nid, path, method="GET", body=None, timeout=40: (
        sent.append((path, body)), (200, {"ok": True, "id": "abcd1234", "root": "/secret", "setup": {"error": "x"}, "supported": True}))[1]

    def client():
        jar = {}

        def req(method, path, body=None):
            r = urllib.request.Request(base + path, data=None if body is None else json.dumps(body).encode(), method=method)
            r.add_header("Content-Type", "application/json")
            if jar.get("v"):
                r.add_header("Cookie", "xconsole=" + jar["v"])
            try:
                resp = urllib.request.urlopen(r, timeout=20)
            except urllib.error.HTTPError as e:
                resp = e
            sc = resp.headers.get("Set-Cookie") or ""
            if sc.startswith("xconsole="):
                jar["v"] = sc.split(";")[0].split("=", 1)[1]
            return resp.status, json.loads(resp.read() or b"{}")
        return req
    adm, usr = client(), client()
    adm("POST", "/api/login", {"username": "admin", "password": "lip-admin-pw"})
    usr("POST", "/api/login", {"username": "u1", "password": "lip-user-pw"})
    check("一般使用者不能按一鍵準備、不能刪模型", usr("POST", "/api/node/n1/lipsync/setup", {"variant": "fp8"})[0] == 403
          and usr("POST", "/api/node/n1/lipsync/delete", {"variant": "fp8"})[0] == 403)
    st, out = usr("GET", "/api/node/n1/lipsync/status")
    check("  一般使用者看狀態：不給存放路徑與準備的細節", st == 200 and "root" not in out and "setup" not in out, out)
    check("  管理員看得到", "root" in adm("GET", "/api/node/n1/lipsync/status")[1])
    sent.clear()
    usr("POST", "/api/node/n1/lipsync/upload", {"kind": "media", "offset": 0, "total": 10, "b64": "AAAA", "by": "admin", "admin": True,
                                               "evil": "x"})
    path, body = sent[-1]
    check("上傳：帳號與管理員身分由主控台填，不收瀏覽器送的，多的欄位丟掉", path == "/lipsync/upload" and body["by"] == "u1"
          and body["admin"] is False and "evil" not in body, body)
    usr("POST", "/api/node/n1/lipsync/generate", {"media": "a" * 16, "audio": "b" * 16, "prompt": "hi", "runner_b64": "x", "runner_sha256": "y"})
    path, body = sent[-1]
    check("產生：附上主控台自己的執行端（不是瀏覽器送的）", path == "/lipsync/generate" and body["runner_sha256"] == sha(src)
          and base64.b64decode(body["runner_b64"]) == src, body.get("runner_sha256"))
    audit = json.dumps(X.STORE.audit_list(200), ensure_ascii=False)
    check("  稽核記了產生，沒有把執行端內容寫進去", "lipsync.generate" in audit and b64[:200] not in audit)

    print("\n全部通過" if OK else "\n有項目失敗")
    sys.exit(0 if OK else 1)


if __name__ == "__main__":
    main()
