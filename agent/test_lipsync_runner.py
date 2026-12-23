#!/usr/bin/env python3
"""對口型執行端（lipsync_runner.py）不需要顯示卡的部分：
  1. 分段數（第一段81格、之後每段多72格）與最短聲音
  2. 尺寸：480P／720P照上游的比例表挑、自訂尺寸對齊16且限制面積、裁切框換像素
  3. 常駐顯存的區塊數：統一記憶體全部常駐、空間不夠就0個、不會超過總數
  4. GGUF目錄：讀得出張量名稱、形狀（含ComfyUI記下的原形狀）、位置；不是GGUF要擋
  5. GGUF還原（要PyTorch，沒裝就跳過）：每種量化格式都跟照ggml C程式逐格寫的參考實作比對
  6. 檔頭標記與模組層級不匯入PyTorch（代理不裝PyTorch也要能驗這支檔案）
  7. 替上游換掉的空殼模組：別的套件對它呼叫find_spec不能出錯，子套件要找得到上游的檔案
跑法：python3 test_lipsync_runner.py
"""
import ast
import importlib.util
import io
import os
import random
import struct
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import lipsync_runner as L  # noqa: E402

OK = True


def case(name, good, detail=""):
    global OK
    OK &= bool(good)
    print(f"[{'通過' if good else '失敗'}] {name}" + (f"（{detail}）" if detail != "" and not good else ""))


case("1. 81格以內一段", L.clip_count(81) == 1 and L.clip_count(10) == 1)
case("   82格兩段、153格兩段、154格三段", (L.clip_count(82), L.clip_count(153), L.clip_count(154)) == (2, 2, 3))
case("   10秒（250格）四段", L.clip_count(250) == 4)
case("   最短要82格（約3.3秒）", L.MIN_AUDIO_FRAMES == 82)

case("2. 480P橫的16:9挑448×896", L.pick_bucket(1080, 1920, "480") == (448, 896))
case("   480P直的9:16挑832×448", L.pick_bucket(1920, 1080, "480") == (832, 448))
case("   720P正方形960×960", L.pick_bucket(800, 800, "720") == (960, 960))
case("   自訂對齊16", L.target_size({"size": "custom", "width": 641, "height": 359}, 0, 0) == (352, 640))
big = L.target_size({"size": "custom", "width": 1920, "height": 1920}, 0, 0)
case("   自訂太大照比例縮到面積上限內", big[0] * big[1] <= L.CUSTOM_AREA and big[0] % 16 == 0 and big[0] == big[1], big)
case("   自訂太小拉到256", L.target_size({"size": "custom", "width": 64, "height": 64}, 0, 0) == (256, 256))
case("   沒有裁切框＝整張（對齊偶數）", L.crop_px(None, 1001, 600) == (0, 0, 1000, 600))
case("   裁切框換像素", L.crop_px({"x": 0.25, "y": 0.1, "w": 0.5, "h": 0.5}, 1000, 800) == (250, 80, 500, 400))
case("   裁切框超出邊界會縮回來", L.crop_px({"x": 0.9, "y": 0.9, "w": 0.5, "h": 0.5}, 1000, 1000) == (900, 900, 100, 100))

G = L.GIB
case("3. 統一記憶體全部常駐", L.resident_plan(40, G, 0, 0, unified=True) == 40)
case("   24 GiB卡、每區塊0.5 GiB、要留6 GiB：36個", L.resident_plan(40, G // 2, 24 * G, 6 * G) == 36)
case("   空間比預留還少：0個（全部輪流搬）", L.resident_plan(40, G // 2, 5 * G, 6 * G) == 0)
case("   放得下全部也不會超過40", L.resident_plan(40, G // 2, 80 * G, 6 * G) == 40)
case("   480P預留比720P少", L.compute_reserve_gib(448, 896) < L.compute_reserve_gib(704, 1280))


def gguf_file(tensors, meta=None):
    """寫一個小GGUF：tensors＝[(名稱, ggml形狀, 型態, 位元組)]。"""
    s = lambda t: struct.pack("<Q", len(t.encode())) + t.encode()  # noqa: E731
    meta = meta or {}
    b = io.BytesIO()
    b.write(b"GGUF" + struct.pack("<I", 3) + struct.pack("<QQ", len(tensors), len(meta) + 1))
    b.write(s("general.alignment") + struct.pack("<I", 4) + struct.pack("<I", 32))
    for k, v in meta.items():
        b.write(s(k) + struct.pack("<I", 9) + struct.pack("<IQ", 4, len(v)) + b"".join(struct.pack("<I", x) for x in v))
    off = 0
    for name, dims, tt, data in tensors:
        b.write(s(name) + struct.pack("<I", len(dims)) + b"".join(struct.pack("<Q", d) for d in dims) + struct.pack("<IQ", tt, off))
        off += len(data) + (-len(data)) % 32
    b.write(b"\0" * ((-b.tell()) % 32))
    for _, _, _, data in tensors:
        b.write(data + b"\0" * ((-len(data)) % 32))
    fd, path = tempfile.mkstemp(suffix=".gguf")
    with os.fdopen(fd, "wb") as fh:
        fh.write(b.getvalue())
    return path


p = gguf_file([("blocks.0.ffn.0.weight", (32, 2), 8, bytes(68)), ("patch_embedding.weight", (8,), 0, bytes(32))],
              {"comfy.gguf.orig_shape.patch_embedding.weight": [1, 2, 2, 2]})
info = L.read_gguf(p)
case("4. 讀出張量名稱", set(info) == {"blocks.0.ffn.0.weight", "patch_embedding.weight"})
case("   形狀換成PyTorch的順序", info["blocks.0.ffn.0.weight"]["shape"] == (2, 32))
case("   Q8_0兩個區塊68位元組", info["blocks.0.ffn.0.weight"]["nbytes"] == 68)
case("   ComfyUI記的原形狀", info["patch_embedding.weight"]["shape"] == (1, 2, 2, 2))
with open(p, "rb") as fh:
    data = fh.read()
case("   位置對得到資料（對齊32）", info["patch_embedding.weight"]["offset"] % 32 == 0
     and info["patch_embedding.weight"]["offset"] + 32 <= len(data))
bad = tempfile.mkstemp(suffix=".gguf")[1]
with open(bad, "wb") as fh:
    fh.write(b"NOPE" + bytes(64))
try:
    L.read_gguf(bad)
    case("   不是GGUF要擋", False)
except ValueError:
    case("   不是GGUF要擋", True)


# ---- 照ggml-quants.c逐格寫的參考實作（純Python，跟向量化版本是兩套獨立的寫法）
def h2f(b, o):
    return struct.unpack("<e", bytes(b[o:o + 2]))[0]


def ref_block(name, b):
    y = []
    if name == "Q8_0":
        d = h2f(b, 0)
        y = [d * struct.unpack("<b", bytes([x]))[0] for x in b[2:34]]
    elif name in ("Q4_0", "Q4_1"):
        d = h2f(b, 0)
        m = h2f(b, 2) if name == "Q4_1" else 0
        qs = b[-16:]
        lo = [(x & 15) for x in qs]
        hi = [(x >> 4) for x in qs]
        y = [(q - 8) * d if name == "Q4_0" else q * d + m for q in lo + hi]
    elif name in ("Q5_0", "Q5_1"):
        o = 2 if name == "Q5_0" else 4
        d = h2f(b, 0)
        m = h2f(b, 2) if name == "Q5_1" else 0
        qh = struct.unpack("<I", bytes(b[o:o + 4]))[0]
        qs = b[o + 4:o + 20]
        out0, out1 = [], []
        for j in range(16):
            x0 = (qs[j] & 15) | (((qh >> j) << 4) & 0x10)
            x1 = (qs[j] >> 4) | ((qh >> (j + 12)) & 0x10)
            out0.append(x0)
            out1.append(x1)
        y = [(q - 16) * d if name == "Q5_0" else q * d + m for q in out0 + out1]
    elif name in ("Q4_K", "Q5_K"):
        d, dmin = h2f(b, 0), h2f(b, 2)
        sc = b[4:16]

        def smk(j):
            if j < 4:
                return sc[j] & 63, sc[j + 4] & 63
            return (sc[j + 4] & 0xF) | ((sc[j - 4] >> 6) << 4), (sc[j + 4] >> 4) | ((sc[j] >> 6) << 4)
        qh = b[16:48] if name == "Q5_K" else None
        ql = b[-128:]
        u1, u2, is_ = 1, 2, 0
        for j in range(4):
            q = ql[32 * j:32 * j + 32]
            s1, m1 = smk(is_)
            s2, m2 = smk(is_ + 1)
            for lane in range(32):
                h = (16 if qh[lane] & u1 else 0) if qh else 0
                y.append(d * s1 * ((q[lane] & 0xF) + h) - dmin * m1)
            for lane in range(32):
                h = (16 if qh[lane] & u2 else 0) if qh else 0
                y.append(d * s2 * ((q[lane] >> 4) + h) - dmin * m2)
            is_ += 2
            u1 <<= 2
            u2 <<= 2
    elif name == "Q6_K":
        ql, qh = b[0:128], b[128:192]
        sc = [struct.unpack("<b", bytes([x]))[0] for x in b[192:208]]
        d = h2f(b, 208)
        out = [0.0] * 256
        for n in range(2):
            o, qo, so, yo = 64 * n, 32 * n, 8 * n, 128 * n
            for lane in range(32):
                is_ = lane // 16
                q1 = ((ql[o + lane] & 0xF) | (((qh[qo + lane] >> 0) & 3) << 4)) - 32
                q2 = ((ql[o + lane + 32] & 0xF) | (((qh[qo + lane] >> 2) & 3) << 4)) - 32
                q3 = ((ql[o + lane] >> 4) | (((qh[qo + lane] >> 4) & 3) << 4)) - 32
                q4 = ((ql[o + lane + 32] >> 4) | (((qh[qo + lane] >> 6) & 3) << 4)) - 32
                out[yo + lane] = d * sc[so + is_] * q1
                out[yo + lane + 32] = d * sc[so + is_ + 2] * q2
                out[yo + lane + 64] = d * sc[so + is_ + 4] * q3
                out[yo + lane + 96] = d * sc[so + is_ + 6] * q4
        y = out
    return y


def rand_block(name, size, rnd):
    b = bytearray(rnd.getrandbits(8) for _ in range(size))
    pos = {"Q6_K": [208]}.get(name, [0, 2] if name in ("Q4_1", "Q5_1", "Q4_K", "Q5_K") else [0])
    for o in pos:                                   # 比例要是正常的fp16（隨機位元組可能是NaN）
        b[o:o + 2] = struct.pack("<e", rnd.uniform(-0.05, 0.05))
    return b


try:
    import torch
except ImportError:
    torch = None
if torch is None:
    print("[略過] 5. GGUF還原：這個環境沒有PyTorch")
else:
    rnd = random.Random(7)
    for tt, (name, per, size) in sorted(L.GGUF_TYPES.items()):
        if per == 1:
            continue
        blocks = [rand_block(name, size, rnd) for _ in range(6)]
        raw = torch.tensor(list(b"".join(blocks)), dtype=torch.uint8)
        got = L.dequant(raw, tt, (6, per), torch.float32).flatten().tolist()
        want = [v for blk in blocks for v in ref_block(name, blk)]
        err = max(abs(a - b) for a, b in zip(got, want))
        case(f"5. {name}跟參考實作一致", len(got) == len(want) and err < 1e-3, f"最大誤差{err}")
    f = torch.randn(4, 8)
    case("   F32原樣", torch.equal(L.dequant(f.flatten().view(torch.uint8), 0, (4, 8), torch.float32), f))
    w = torch.randn(16, 64) * 3
    raw, s = L.fp8_rows(w)
    back = raw.to(torch.float32) * s.float()[:, None]
    case("   fp8每列比例：誤差在fp8精度內", float((back - w).abs().max() / w.abs().max()) < 0.08)

src = open(os.path.join(HERE, "lipsync_runner.py"), encoding="utf-8").read()
case("6. 檔頭標記（代理收檔時核對）", L.MARK in src.split("\n", 3)[1])
top = [n for n in ast.parse(src).body if isinstance(n, (ast.Import, ast.ImportFrom))]
mods = {a.name.split(".")[0] for n in top for a in getattr(n, "names", [])} | {n.module for n in top if isinstance(n, ast.ImportFrom)}
case("   模組層級只用標準函式庫", not mods & {"torch", "numpy", "transformers", "safetensors"}, mods)

print("7. 空殼模組")
name = "xc_test_stub_pkg"
L._stub(name, fatal=print)
try:
    spec_ok = importlib.util.find_spec(name) is not None
except ValueError as ex:
    spec_ok = str(ex)
case("   空殼帶__spec__：diffusers檢查套件在不在時不會丟ValueError", spec_ok is True, spec_ok)
pkg_dir = tempfile.mkdtemp()
with open(os.path.join(pkg_dir, "leaf.py"), "w") as fh:
    fh.write("VALUE = 42\n")
L._pkg("xc_test_ns_pkg", pkg_dir)
import xc_test_ns_pkg.leaf as leaf  # noqa: E402

case("   套件空殼找得到上游資料夾裡的檔案", leaf.VALUE == 42)
print("全部通過" if OK else "有失敗")
sys.exit(0 if OK else 1)
