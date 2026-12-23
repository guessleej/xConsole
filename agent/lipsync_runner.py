#!/usr/bin/env python3
"""xconsole-lipsync-runner：對口型影片的執行端，由代理在這台的對口型虛擬環境裡啟動。

照InfiniteTalk（MeiGen-AI，Apache-2.0，固定commit 50aa0a9）的generate_infinitetalk單人流程重寫主迴圈，
模型類別直接用它的原始碼；改寫的原因：
- 上游只吃整份fp32權重、整段影片留在記憶體：這裡權重以fp8或GGUF量化留在原格式、算到才還原，
  區塊依顯示記憶體放得下多少常駐、其餘輪流搬進來，每一段算完就寫進影片檔
- 上游硬性需要flash-attn、xfuser、xformers、decord：單人不用多卡平行，換成PyTorch內建的注意力
跑法：python lipsync_runner.py <job.json>；進度一行一筆，開頭是「@@XC 」，後面是JSON
"""
import importlib.machinery
import importlib.util
import json
import math
import os
import struct
import subprocess
import sys
import time
import types

MARK = "xconsole-lipsync-runner"
VERSION = 1
FPS = 25
FRAME_NUM = 81
MOTION = 9
STRIDE = FRAME_NUM - MOTION
MIN_AUDIO_FRAMES = FRAME_NUM + 1
GIB = 1024 ** 3

# 上游 wan/utils/multitalk_utils.py 的尺寸表：鍵是高／寬，值是 [高, 寬]
BUCKETS = {
    "480": {0.26: (320, 1216), 0.38: (384, 1024), 0.50: (448, 896), 0.67: (512, 768), 0.82: (576, 704),
            1.00: (640, 640), 1.22: (704, 576), 1.50: (768, 512), 1.86: (832, 448), 2.00: (896, 448),
            2.50: (960, 384), 2.83: (1088, 384), 3.60: (1152, 320), 3.80: (1216, 320), 4.00: (1280, 320)},
    "720": {0.22: (448, 2048), 0.29: (512, 1792), 0.36: (576, 1600), 0.45: (640, 1408), 0.55: (704, 1280),
            0.63: (768, 1216), 0.76: (832, 1088), 0.88: (896, 1024), 1.00: (960, 960), 1.14: (1024, 896),
            1.31: (1088, 832), 1.50: (1152, 768), 1.58: (1216, 768), 1.82: (1280, 704), 1.91: (1344, 704),
            2.20: (1408, 640), 2.30: (1472, 640), 2.67: (1536, 576), 2.89: (1664, 576), 3.62: (1856, 512),
            3.75: (1920, 512)},
}
CUSTOM_MIN, CUSTOM_MAX, CUSTOM_AREA = 256, 1920, 1280 * 768
NEG_DEFAULT = ("bright tones, overexposed, static, blurred details, subtitles, style, works, paintings, images, static, "
               "overall gray, worst quality, low quality, JPEG compression residue, ugly, incomplete, extra fingers, "
               "poorly drawn hands, poorly drawn faces, deformed, disfigured, misshapen limbs, fused fingers, still picture, "
               "messy background, three legs, many people in the background, walking backwards")
# 上游建議值：沒有加速時40步、文字5、聲音4；加速（lightx2v蒸餾LoRA）4步、文字1（負面提示詞不起作用）、聲音2
GUIDE = {False: {"steps": 40, "text": 5.0, "audio": 4.0}, True: {"steps": 4, "text": 1.0, "audio": 2.0}}
SHIFT = {"480": 7.0, "720": 11.0}


def emit(**kw):
    print("@@XC " + json.dumps(kw, ensure_ascii=False), flush=True)


def clip_count(frames):
    """第一段81格，之後每段接著前一段最後9格、新增72格。"""
    return 1 if frames <= FRAME_NUM else 1 + math.ceil((frames - FRAME_NUM) / STRIDE)


def pick_bucket(h, w, res):
    ratio = h / w
    key = min(BUCKETS[res], key=lambda r: abs(r - ratio))
    return BUCKETS[res][key]


def snap16(v):
    return max(CUSTOM_MIN, min(CUSTOM_MAX, int(round(v / 16)) * 16))


def target_size(job, h, w):
    """（高, 寬）。h、w是裁切後的素材尺寸；自訂尺寸對齊16（VAE縮8倍、區塊再2×2）。"""
    if job["size"] == "custom":
        th, tw = snap16(job["height"]), snap16(job["width"])
        if th * tw > CUSTOM_AREA:
            k = math.sqrt(CUSTOM_AREA / (th * tw))
            th, tw = snap16(th * k - 8), snap16(tw * k - 8)
        return th, tw
    return pick_bucket(h, w, job["size"])


def crop_px(crop, w, h):
    """裁切框（0～1的比例）換成像素，對齊偶數（libx264要求）。沒有框回整張。"""
    if not crop:
        return 0, 0, w - w % 2, h - h % 2
    x0, y0 = int(crop["x"] * w), int(crop["y"] * h)
    cw, ch = int(crop["w"] * w), int(crop["h"] * h)
    cw, ch = max(16, min(cw, w - x0)), max(16, min(ch, h - y0))
    return x0 - x0 % 2, y0 - y0 % 2, cw - cw % 2, ch - ch % 2


def seq_tokens(h, w, frames=FRAME_NUM):
    return ((frames - 1) // 4 + 1) * (h // 16) * (w // 16)


def compute_reserve_gib(h, w):
    """主模型推論時顯示記憶體除了權重要留的：取主模型每一步與VAE解碼中較多的那個。兩者都跟畫面像素成正比，
    480P實測解碼較多（約8.1 GiB），約等於每個token 24份5120維bf16；
    另加2 GiB給搬移中的區塊、CUDA本身與餘裕（只留1 GiB時，A30整張卡剩不到10 MiB）。"""
    return 2.0 + seq_tokens(h, w) * 5120 * 2 * 24 / GIB


def resident_plan(n_blocks, block_bytes, free_bytes, reserve_bytes, unified=False):
    """常駐顯示記憶體的區塊數：統一記憶體全部常駐（搬來搬去沒有意義）；否則扣掉推論要留的空間後放得下幾個就幾個。"""
    if unified:
        return n_blocks
    if block_bytes <= 0:
        return n_blocks
    return max(0, min(n_blocks, int((free_bytes - reserve_bytes) // block_bytes)))


# ---------------------------------------------------------------- GGUF

GGUF_TYPES = {0: ("F32", 1, 4), 1: ("F16", 1, 2), 2: ("Q4_0", 32, 18), 3: ("Q4_1", 32, 20), 6: ("Q5_0", 32, 22),
              7: ("Q5_1", 32, 24), 8: ("Q8_0", 32, 34), 12: ("Q4_K", 256, 144), 13: ("Q5_K", 256, 176),
              14: ("Q6_K", 256, 210), 30: ("BF16", 1, 2)}
_GGUF_SCALAR = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?", 10: "Q", 11: "q", 12: "d"}


def read_gguf(path):
    """GGUF的張量目錄：{名稱: {"type", "shape"（PyTorch順序）, "offset"（檔內絕對位置）, "nbytes"}}。
    ComfyUI轉檔會把5維的卷積權重攤平，原本的形狀記在 comfy.gguf.orig_shape.<名稱>。"""
    with open(path, "rb") as fh:
        def rd(fmt):
            n = struct.calcsize("<" + fmt)
            return struct.unpack("<" + fmt, fh.read(n))

        def rstr():
            (n,) = rd("Q")
            if n > 1 << 20:
                raise ValueError("GGUF字串長度不合理")
            return fh.read(n).decode("utf-8", "replace")

        def rval(t):
            if t == 8:
                return rstr()
            if t == 9:
                et, n = rd("IQ")
                if n > 1 << 24:
                    raise ValueError("GGUF陣列長度不合理")
                return [rval(et) for _ in range(n)]
            if t not in _GGUF_SCALAR:
                raise ValueError(f"GGUF不認得的欄位型態{t}")
            return rd(_GGUF_SCALAR[t])[0]

        if fh.read(4) != b"GGUF":
            raise ValueError("不是GGUF檔")
        (ver,) = rd("I")
        if ver < 2:
            raise ValueError("GGUF版本太舊")
        n_t, n_kv = rd("QQ")
        meta = {}
        for _ in range(n_kv):
            k = rstr()
            (t,) = rd("I")
            meta[k] = rval(t)
        infos = []
        for _ in range(n_t):
            name = rstr()
            (nd,) = rd("I")
            dims = rd("Q" * nd)
            tt, off = rd("IQ")
            infos.append((name, tuple(reversed(dims)), tt, off))
        align = int(meta.get("general.alignment", 32))
        start = fh.tell()
        start += (-start) % align
    out = {}
    for name, shape, tt, off in infos:
        if tt not in GGUF_TYPES:
            raise ValueError(f"{name}用了還不支援的量化格式（型態{tt}）")
        _, per, size = GGUF_TYPES[tt]
        n = math.prod(shape)
        orig = meta.get(f"comfy.gguf.orig_shape.{name}")
        out[name] = {"type": tt, "shape": tuple(orig) if orig else shape, "offset": start + off,
                     "nbytes": n // per * size}
    return out


def dequant(raw, tt, shape, dtype=None):
    """GGUF的原始位元組（uint8張量）還原成浮點。版面照ggml-quants.c。"""
    import torch
    dtype = dtype or torch.bfloat16
    name, per, size = GGUF_TYPES[tt]
    if name == "F32":
        return raw.view(torch.float32).reshape(shape).to(dtype)
    if name == "F16":
        return raw.view(torch.float16).reshape(shape).to(dtype)
    if name == "BF16":
        return raw.view(torch.bfloat16).reshape(shape).to(dtype)
    b = raw.reshape(-1, size)
    f16 = lambda lo, hi: b[:, lo:hi].contiguous().view(torch.float16).float()  # noqa: E731
    i32 = lambda x: x.to(torch.int32)  # noqa: E731
    if name == "Q8_0":
        y = f16(0, 2) * b[:, 2:].contiguous().view(torch.int8).float()
    elif name in ("Q4_0", "Q4_1"):
        qs = i32(b[:, -16:])
        q = torch.cat([qs & 15, qs >> 4], 1).float()
        y = f16(0, 2) * (q - 8) if name == "Q4_0" else f16(0, 2) * q + f16(2, 4)
    elif name in ("Q5_0", "Q5_1"):
        o = 2 if name == "Q5_0" else 4
        qh = b[:, o:o + 4].contiguous().view(torch.int32)
        qs = i32(b[:, o + 4:o + 20])
        j = torch.arange(16, device=b.device)
        lo = (qs & 15) | (((qh >> j) & 1) << 4)
        hi = (qs >> 4) | (((qh >> (j + 16)) & 1) << 4)
        q = torch.cat([lo, hi], 1).float()
        y = f16(0, 2) * (q - 16) if name == "Q5_0" else f16(0, 2) * q + f16(2, 4)
    elif name in ("Q4_K", "Q5_K"):
        d, dmin = f16(0, 2), f16(2, 4)
        sc = i32(b[:, 4:16])
        s_lo = torch.cat([sc[:, 0:4] & 63, (sc[:, 8:12] & 15) | ((sc[:, 0:4] >> 6) << 4)], 1)
        m_lo = torch.cat([sc[:, 4:8] & 63, (sc[:, 8:12] >> 4) | ((sc[:, 4:8] >> 6) << 4)], 1)
        qs = i32(b[:, -128:]).reshape(-1, 4, 32)
        q = torch.stack([qs & 15, qs >> 4], 2).reshape(-1, 8, 32)     # 第j組：64格的前32是低4位、後32是高4位
        if name == "Q5_K":
            qh = i32(b[:, 16:48])
            bits = torch.stack([(qh >> g) & 1 for g in range(8)], 1)
            q = q + (bits << 4)
        y = (d * s_lo.float())[:, :, None] * q.float() - (dmin * m_lo.float())[:, :, None]
    elif name == "Q6_K":
        ql = i32(b[:, 0:128]).reshape(-1, 2, 64)
        qh = i32(b[:, 128:192]).reshape(-1, 2, 32)
        sc = b[:, 192:208].contiguous().view(torch.int8).float().reshape(-1, 2, 8)
        d = f16(208, 210)
        q1 = (ql[:, :, :32] & 15) | ((qh & 3) << 4)
        q2 = (ql[:, :, 32:] & 15) | (((qh >> 2) & 3) << 4)
        q3 = (ql[:, :, :32] >> 4) | (((qh >> 4) & 3) << 4)
        q4 = (ql[:, :, 32:] >> 4) | (((qh >> 6) & 3) << 4)
        q = torch.stack([q1, q2, q3, q4], 2).float() - 32            # [n, 2半, 4段, 32]
        s = sc.reshape(-1, 2, 4, 2).repeat_interleave(16, 3)          # 每16格一個比例
        y = d[:, :, None, None] * s * q
    else:
        raise ValueError(f"還不支援{name}")
    return y.reshape(shape).to(dtype)


# ---------------------------------------------------------------- 執行（以下要PyTorch，只在虛擬環境裡跑）

# 空殼要帶__spec__：diffusers等套件會對已在sys.modules的模組呼叫find_spec，沒有__spec__會丟ValueError
def _stub(name, **attrs):
    m = types.ModuleType(name)
    m.__spec__ = importlib.machinery.ModuleSpec(name, None)
    m.__dict__.update(attrs)
    sys.modules[name] = m
    return m


def _pkg(name, path):
    m = types.ModuleType(name)
    m.__spec__ = importlib.machinery.ModuleSpec(name, None, is_package=True)
    m.__spec__.submodule_search_locations = [path]
    m.__path__ = [path]
    sys.modules[name] = m
    return m


def prepare_imports(code_dir, sage):
    """只載入單人流程用得到的上游模組：套件的__init__會連帶匯入多卡平行與其他模型，換成空殼；
    多卡平行（xfuser）與xformers的注意力換成PyTorch內建的。"""
    import torch
    import torch.nn.functional as F

    def sdpa(q, k, v, q_lens=None, k_lens=None, dropout_p=0., softmax_scale=None, q_scale=None, causal=False,
             window_size=(-1, -1), deterministic=False, dtype=torch.bfloat16, version=None):
        out = q.dtype
        half = (torch.float16, torch.bfloat16)
        q, k, v = (x if x.dtype in half else x.to(dtype) for x in (q, k, v))
        if q_scale is not None:
            q = q * q_scale
        mask = None
        if k_lens is not None and int(k_lens.min()) < k.size(1):
            mask = (torch.arange(k.size(1), device=k.device)[None] < k_lens.to(k.device)[:, None])[:, None, None]
        x = F.scaled_dot_product_attention(q.transpose(1, 2), k.transpose(1, 2).to(q.dtype), v.transpose(1, 2).to(q.dtype),
                                           attn_mask=mask, is_causal=causal, scale=softmax_scale)
        return x.transpose(1, 2).contiguous().to(out)

    def mea(q, k, v, attn_bias=None, op=None):
        return F.scaled_dot_product_attention(q.transpose(1, 2), k.transpose(1, 2), v.transpose(1, 2)).transpose(1, 2)

    xd = _stub("xfuser.core.distributed", get_sequence_parallel_rank=lambda: 0, get_sequence_parallel_world_size=lambda: 1,
               get_sp_group=lambda: None)
    _stub("xfuser", core=_stub("xfuser.core", distributed=xd))
    fmha = _stub("xformers.ops.fmha", attn_bias=_stub("xformers.ops.fmha.attn_bias", BlockDiagonalMask=None))
    _stub("xformers", ops=_stub("xformers.ops", memory_efficient_attention=mea, fmha=fmha))
    if not sage:
        sys.modules["sageattention"] = None
    # 先查完哪些頂層套件沒裝再做空殼：空殼沒有__spec__，之後對它find_spec會丟ValueError
    # torchaudio只有openunmix.utils在匯入時要，人聲分離用的filtering.wiener不需要；torch 2.11之後沒有對應版本
    tops = ("dora", "diffq", "lameenc", "torchaudio")
    missing = {top for top in tops if top not in sys.modules and importlib.util.find_spec(top) is None}
    for name in tops + ("dora.log",):
        if name.split(".")[0] in missing:
            _stub(name, fatal=print, bold=str, DiffQuantizer=None, UniformQuantizer=None, restore_quantized_state=None)
    # quanto在Ampere以上的卡會把T5的fp8權重轉成Marlin格式，要在使用者電腦上即時編譯CUDA擴充（nvcc與ninja），
    # 一般電腦沒有就整段失敗；拿掉這個擴充改走反量化後再乘，T5每段影片只跑一次
    from optimum.quanto.library.extensions import extension as qext
    qext._extensions.pop("quanto_cuda", None)
    wan = os.path.join(code_dir, "wan")
    _pkg("wan", wan)
    _pkg("wan.modules", os.path.join(wan, "modules"))
    _pkg("wan.utils", os.path.join(wan, "utils"))
    _pkg("src", os.path.join(code_dir, "src"))
    _pkg("src.audio_analysis", os.path.join(code_dir, "src", "audio_analysis"))
    import wan.modules.attention as att
    att.flash_attention = sdpa
    att.attention = sdpa
    import wan.modules.multitalk_model as mm
    # 單人時參考人物的注意力圖用不到（human_num==1直接走一般路徑），上游照樣算一次整張注意力，省掉
    mm.get_attn_map_with_target = lambda *a, **k: None
    if mm.USE_SAGEATTN:
        try:
            q = torch.randn(1, 128, 2, 64, device="cuda", dtype=torch.bfloat16)
            mm.sageattn(q, q, q, tensor_layout="NHD")
        except Exception as ex:  # noqa: BLE001
            mm.USE_SAGEATTN = False
            emit(warn="sage_off", detail=str(ex)[:200])
    elif sage:
        emit(warn="sage_missing")
    return mm


def make_qlinear():
    """量化權重留原格式、算到才還原成bf16的Linear；LoRA在算的時候加上去，不改量化權重。"""
    import torch
    import torch.nn.functional as F

    class _QLinear(torch.nn.Module):
        def __init__(self, raw, kind, shape, bias=None, scale=None):
            super().__init__()
            self.kind, self.shape = kind, tuple(shape)
            self.register_buffer("raw", raw, persistent=False)
            self.register_buffer("scale", scale, persistent=False)
            self.bias = None if bias is None else torch.nn.Parameter(bias, requires_grad=False)
            self.loras = []

        def weight_bf16(self):
            if self.kind == "fp8":
                w = self.raw.to(torch.bfloat16)
                return w if self.scale is None else w * self.scale[:, None]
            return dequant(self.raw, self.kind, self.shape)

        def forward(self, x):
            y = F.linear(x.to(torch.bfloat16), self.weight_bf16(), None if self.bias is None else self.bias.to(torch.bfloat16))
            for down, up, s in self.loras:
                y = y + F.linear(F.linear(x.to(down.dtype), down.to(x.device)), up.to(x.device)).to(y.dtype) * s
            return y

    return _QLinear


def fp8_rows(w):
    """fp32／bf16的Linear權重轉fp8，每一列一個比例（InfiniteTalk的轉接層是fp32，直接轉bf16要多一倍空間）。"""
    import torch
    w = w.float()
    s = (w.abs().amax(1).clamp(min=1e-12) / 448.0)
    return (w / s[:, None]).to(torch.float8_e4m3fn), s.to(torch.bfloat16)


def norm_key(k):
    for p in ("model.diffusion_model.", "diffusion_model.", "model."):
        if k.startswith(p):
            return k[len(p):]
    return k


def iter_tensors(path):
    """(名稱, 張量或GGUF描述)；GGUF的量化張量回 ("gguf", 原始位元組, 型態, 形狀)。"""
    import numpy as np
    import torch
    if path.endswith(".gguf"):
        mm = np.memmap(path, dtype=np.uint8, mode="r")
        for name, info in read_gguf(path).items():
            raw = torch.from_numpy(np.array(mm[info["offset"]:info["offset"] + info["nbytes"]]))
            yield norm_key(name), ("gguf", raw, info["type"], info["shape"])
        return
    from safetensors import safe_open
    with safe_open(path, framework="pt") as f:
        for k in f.keys():
            yield norm_key(k), f.get_tensor(k)


def load_dit(mm, files, variant):
    """建主模型（不配記憶體），逐一放進權重：區塊裡量化的Linear換成QLinear留原格式，其他一律bf16。
    fp8版的InfiniteTalk轉接層是fp32，轉成每列一個比例的fp8；GGUF版的F16／F32權重照一般權重放。"""
    import torch
    QL = make_qlinear()
    cfg = dict(model_type="i2v", dim=5120, ffn_dim=13824, freq_dim=256, in_dim=36, num_heads=40, num_layers=40,
               out_dim=16, text_len=512, eps=1e-6)
    with torch.device("meta"):
        model = mm.WanModel(weight_init=False, **cfg)
    mods = dict(model.named_modules())
    quant = {}
    for path in files:
        for name, t in iter_tensors(path):
            mod_name, _, leaf = name.rpartition(".")
            mod = mods.get(mod_name)
            if mod is None or not (leaf in mod._parameters or leaf in mod._buffers):
                continue
            gg = isinstance(t, tuple)
            packed = gg and GGUF_TYPES[t[2]][0] not in ("F32", "F16", "BF16")
            if isinstance(mod, torch.nn.Linear) and mod_name.startswith("blocks.") and leaf == "weight":
                if packed:
                    quant[mod_name] = (t[1], t[2], t[3], None)
                    continue
                if not gg and t.dtype == torch.float8_e4m3fn:
                    quant[mod_name] = (t, "fp8", tuple(t.shape), None)
                    continue
                if variant == "fp8":
                    w = dequant(t[1], t[2], t[3]) if gg else t
                    raw, s = fp8_rows(w)
                    quant[mod_name] = (raw, "fp8", tuple(w.shape), s)
                    continue
            val = dequant(t[1], t[2], t[3]) if gg else t.to(torch.bfloat16)
            cur = getattr(mod, leaf)
            if cur is not None and cur.shape != val.shape and cur.numel() == val.numel():
                val = val.reshape(cur.shape)
            if leaf in mod._parameters:
                mod._parameters[leaf] = torch.nn.Parameter(val, requires_grad=False)
            else:
                mod._buffers[leaf] = val
    for mod_name, (raw, kind, shape, scale) in quant.items():
        old = mods[mod_name]
        bias = old.bias if old.bias is not None and not old.bias.is_meta else None
        parent, _, child = mod_name.rpartition(".")
        setattr(mods[parent], child, QL(raw, kind, shape, None if bias is None else bias.data, scale))
    missing = [n for n, p in list(model.named_parameters()) + list(model.named_buffers()) if p.is_meta]
    if missing:
        raise RuntimeError("模型檔少了這些權重：" + "、".join(missing[:6]) + (f"…共{len(missing)}個" if len(missing) > 6 else ""))
    model.init_freqs()
    return model.eval().requires_grad_(False)


def apply_lora(model, path, scale):
    """lightx2v蒸餾LoRA：up@down乘強度（上游wan_lora.py的作法）；量化的Linear在算的時候加，一般權重直接加上去。"""
    import torch
    from safetensors.torch import load_file
    w = {norm_key(k): v for k, v in load_file(path).items()}
    mods = dict(model.named_modules())
    n = 0
    for k, v in w.items():
        if k.endswith(".lora_down.weight"):
            base = k[:-len(".lora_down.weight")]
            up = w.get(base + ".lora_up.weight")
            mod = mods.get(base)
            if up is None or mod is None:
                continue
            if hasattr(mod, "loras"):
                mod.loras.append((v.to(torch.bfloat16), up.to(torch.bfloat16), scale))
            else:
                mod.weight.data += (up.float() @ v.float() * scale).to(mod.weight.dtype)
            n += 1
        elif k.endswith(".diff") or k.endswith(".diff_b"):
            base, _, kind = k.rpartition(".")
            mod = mods.get(base)
            leaf = "bias" if kind == "diff_b" else "weight"
            p = getattr(mod, leaf, None) if mod is not None else None
            if isinstance(p, torch.Tensor):
                p.data += (v.float() * scale).to(p.dtype)
                n += 1
    if not n:
        raise RuntimeError("加速LoRA一個權重都對不上")
    return n


def setup_swap(model, device, resident):
    """前resident個區塊常駐顯示記憶體，其餘留在系統記憶體（可鎖頁就鎖頁），輪到才搬進來、算完換回原本那份。"""
    import torch
    blocks = list(model.blocks)
    for i, blk in enumerate(blocks):
        if i < resident:
            blk.to(device)
            continue
        slots = []
        for mod in blk.modules():
            for store in (mod._parameters, mod._buffers):
                for k, t in store.items():
                    if t is None:
                        continue
                    try:
                        cpu = t.data.pin_memory()
                    except RuntimeError:
                        cpu = t.data
                    store[k] = torch.nn.Parameter(cpu, requires_grad=False) if isinstance(t, torch.nn.Parameter) else cpu
                    slots.append((store, k, cpu))

        def pre(_m, _a, slots=slots):
            for store, k, cpu in slots:
                g = cpu.to(device, non_blocking=True)
                store[k] = torch.nn.Parameter(g, requires_grad=False) if isinstance(store[k], torch.nn.Parameter) else g

        def post(_m, _a, _o, slots=slots):
            for store, k, cpu in slots:
                store[k] = torch.nn.Parameter(cpu, requires_grad=False) if isinstance(store[k], torch.nn.Parameter) else cpu

        blk.register_forward_pre_hook(pre)
        blk.register_forward_hook(post)
    for name, child in model.named_children():
        if name != "blocks":
            child.to(device)
    model.freqs = model.freqs.to(device)


def block_bytes(model):
    return max(sum(t.numel() * t.element_size() for t in list(b.parameters()) + list(b.buffers())) for b in model.blocks)


# ---------------------------------------------------------------- 聲音與畫面

def ffmpeg_exe():
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


def decode_audio(path, sr, ch, secs=0):
    """任何格式（mp3、wav、flac、m4a、影片的聲音）解成float32；用imageio-ffmpeg帶的ffmpeg，不靠系統。"""
    import numpy as np
    cmd = [ffmpeg_exe(), "-nostdin", "-v", "error", "-i", path, "-vn"] + (["-t", str(secs)] if secs else []) + \
          ["-ac", str(ch), "-ar", str(sr), "-f", "f32le", "-"]
    r = subprocess.run(cmd, capture_output=True, check=False)
    if r.returncode or not r.stdout:
        raise RuntimeError("讀不出聲音：" + r.stderr.decode("utf-8", "replace")[-200:])
    a = np.frombuffer(r.stdout, dtype=np.float32)
    return a.reshape(-1, ch).T.copy() if ch > 1 else a.copy()


def separate_vocals(path, model_path, device, secs=0):
    """demucs htdemucs抽人聲（作法同demucs.separate：先標準化再還原）。模型檔是pickle，只因為雜湊對得上才載入。"""
    import torch
    import julius
    from demucs.apply import apply_model
    from demucs.states import load_model
    pkg = torch.load(model_path, map_location="cpu", weights_only=False)
    model = load_model(pkg).eval()
    wav = torch.from_numpy(decode_audio(path, model.samplerate, model.audio_channels, secs))
    ref = wav.mean(0)
    m, s = ref.mean(), ref.std().clamp(min=1e-8)
    with torch.no_grad():
        src = apply_model(model, ((wav - m) / s)[None], device=device, split=True, overlap=0.25, progress=False)[0]
    voc = src[model.sources.index("vocals")] * s + m
    sr = model.samplerate
    del model
    return julius.resample_frac(voc.mean(0), sr, 16000).numpy()


def loudness_norm(a, sr=16000, lufs=-23):
    import pyloudnorm as pyln
    meter = pyln.Meter(sr)
    loud = meter.integrated_loudness(a)
    return a if abs(loud) > 100 else pyln.normalize.loudness(a, loud, lufs)


def audio_embedding(speech, w2v_dir, device):
    """上游get_embedding：wav2vec2各層隱藏狀態，按每秒25格內插。"""
    import numpy as np
    import torch
    from einops import rearrange
    from transformers import Wav2Vec2FeatureExtractor
    from src.audio_analysis.wav2vec2 import Wav2Vec2Model
    enc = Wav2Vec2Model.from_pretrained(w2v_dir, local_files_only=True, attn_implementation="eager").to(device)
    enc.feature_extractor._freeze_parameters()
    fe = Wav2Vec2FeatureExtractor.from_pretrained(w2v_dir, local_files_only=True)
    frames = int(len(speech) / 16000 * FPS)
    feat = torch.from_numpy(np.squeeze(fe(speech, sampling_rate=16000).input_values)).float().to(device)[None]
    # 各層輸出用hook取：transformers 5改由decorator收集hidden_states，上游覆寫的forward拿不到
    layers = []
    hooks = [m.register_forward_hook(lambda _m, _i, o: layers.append(o[0] if isinstance(o, tuple) else o))
             for m in enc.encoder.layers]
    with torch.no_grad():
        enc(feat, seq_len=frames)
    for h in hooks:
        h.remove()
    emb = rearrange(torch.stack(layers, dim=1).squeeze(0), "b s d -> s b d").cpu()
    del enc
    return emb


def media_frames(job, work):
    """素材依裁切框裁好：圖片回PIL一張；影片轉成每秒25格、裁好的h264，回 (路徑, 格數)。"""
    from PIL import Image
    if job["media_kind"] == "image":
        im = Image.open(job["media"]).convert("RGB")
        x, y, w, h = crop_px(job.get("crop"), im.width, im.height)
        return im.crop((x, y, x + w, y + h)), 1
    import cv2
    cap = cv2.VideoCapture(job["media"])
    W, H = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    cap.release()
    if not W or not H:
        raise RuntimeError("讀不出影片的畫面")
    x, y, w, h = crop_px(job.get("crop"), W, H)
    out = os.path.join(work, "media25.mp4")
    r = subprocess.run([ffmpeg_exe(), "-nostdin", "-v", "error", "-y", "-i", job["media"], "-an",
                        "-vf", f"crop={w}:{h}:{x}:{y},fps={FPS}", "-c:v", "libx264", "-crf", "16", "-pix_fmt", "yuv420p", out],
                       capture_output=True, check=False)
    if r.returncode:
        raise RuntimeError("影片轉檔失敗：" + r.stderr.decode("utf-8", "replace")[-200:])
    cap = cv2.VideoCapture(out)
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    cap.release()
    return out, max(n, 1)


def frame_at(src, idx):
    """第idx格（影片比聲音短就停在最後一格）。回PIL。"""
    from PIL import Image
    if not isinstance(src, str):
        return src
    import cv2
    cap = cv2.VideoCapture(src)
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    cap.set(cv2.CAP_PROP_POS_FRAMES, min(idx, max(n - 1, 0)))
    ok, fr = cap.read()
    cap.release()
    if not ok:
        raise RuntimeError(f"讀不到影片第{idx}格")
    return Image.fromarray(cv2.cvtColor(fr, cv2.COLOR_BGR2RGB))


def to_cond(img, size, device):
    """上游resize_and_centercrop：等比放大到蓋滿、置中裁切，正規化到 -1～1，形狀 [1, C, 1, H, W]。"""
    import numpy as np
    import torch
    from PIL import Image
    th, tw = size
    k = max(th / img.height, tw / img.width)
    fh, fw = math.ceil(k * img.height), math.ceil(k * img.width)
    a = np.array(img.resize((fw, fh), resample=Image.BILINEAR))
    top, left = int(round((fh - th) / 2.0)), int(round((fw - tw) / 2.0))
    a = a[top:top + th, left:left + tw]
    t = torch.from_numpy(a).permute(2, 0, 1)[None, :, None].float() / 255
    return ((t - 0.5) * 2).to(device)


def mux(video, audio, out, secs):
    cmd = [ffmpeg_exe(), "-nostdin", "-v", "error", "-y", "-i", video, "-i", audio, "-map", "0:v:0", "-map", "1:a:0",
           "-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-t", f"{secs:.3f}", "-shortest", "-movflags", "+faststart", out]
    r = subprocess.run(cmd, capture_output=True, check=False)
    if r.returncode:
        raise RuntimeError("合併聲音失敗：" + r.stderr.decode("utf-8", "replace")[-200:])


# ---------------------------------------------------------------- 主流程

def run(job):
    import numpy as np
    import torch
    t0 = time.time()
    dev = torch.device("cuda:0")
    models, work = job["models_dir"], job["work"]
    os.makedirs(work, exist_ok=True)
    torch.manual_seed(job["seed"])
    np.random.seed(job["seed"] % (2 ** 32))
    mm = prepare_imports(job["code_dir"], job["sage"])

    emit(stage="audio")
    secs = float(job.get("max_secs") or 0)
    if job["vocals"] == "separate":
        emit(stage="vocals")
        speech = separate_vocals(job["audio"], os.path.join(models, "demucs", "htdemucs.th"), dev, secs)
    else:
        speech = decode_audio(job["audio"], 16000, 1, secs)
    speech = loudness_norm(speech.astype(np.float64)).astype(np.float32)
    emb = audio_embedding(speech, os.path.join(models, "wav2vec2"), dev)
    torch.cuda.empty_cache()
    total = len(emb)
    if total < MIN_AUDIO_FRAMES:
        raise ValueError("audio_short")
    clips = clip_count(total)
    emit(stage="plan", frames=total, clips=clips, secs=round(total / FPS, 2))

    media, n_media = media_frames(job, work)
    first = frame_at(media, 0)
    size = target_size(job, first.height, first.width)
    emit(stage="text", width=size[1], height=size[0])
    from wan.modules.t5 import T5EncoderModel
    base = os.path.join(models, "wan")
    t5 = T5EncoderModel(text_len=512, dtype=torch.bfloat16, device=torch.device("cpu"),
                        checkpoint_path=None, tokenizer_path=os.path.join(base, "google", "umt5-xxl"),
                        quant="fp8", quant_dir=os.path.join(models, "infinitetalk", "quant_models"))
    t5.model.to(dev)
    neg = job.get("negative") or NEG_DEFAULT
    with torch.no_grad():
        ctx, ctx_null = t5([job["prompt"], neg], dev)
    del t5
    torch.cuda.empty_cache()

    emit(stage="clip")
    from wan.modules.clip import CLIPModel
    clip = CLIPModel(dtype=torch.float16, device=dev,
                     checkpoint_path=os.path.join(base, "models_clip_open-clip-xlm-roberta-large-vit-huge-14.pth"),
                     tokenizer_path=os.path.join(base, "xlm-roberta-large"))
    conds, clip_fea = {}, {}
    with torch.no_grad():
        for k in range(clips):
            idx = k * STRIDE
            if isinstance(media, str) or k == 0:
                conds[k] = to_cond(frame_at(media, idx), size, "cpu")
                clip_fea[k] = clip.visual(conds[k].to(dev)[:, :, -1:]).to(torch.bfloat16).cpu()
    del clip
    torch.cuda.empty_cache()

    emit(stage="load")
    from wan.modules.vae import WanVAE
    vae = WanVAE(vae_pth=os.path.join(base, "Wan2.1_VAE.pth"), device=dev)
    dit = os.path.join(models, "dit", "fp8.safetensors" if job["variant"] == "fp8" else "q4.gguf")
    adapter = os.path.join(models, "infinitetalk", "single.safetensors" if job["variant"] == "fp8" else "single-q4.gguf")
    model = load_dit(mm, [dit, adapter], job["variant"])
    model.disable_teacache()      # 上游只在產生流程裡設這個旗標，forward一開始就讀
    if job["accel"]:
        try:
            apply_lora(model, os.path.join(models, "lightx2v", "lightx2v.safetensors"), 1.0)
        except Exception as ex:  # noqa: BLE001
            job["accel"] = False
            emit(warn="accel_off", detail=str(ex)[:200])
    g = dict(GUIDE[bool(job["accel"])])
    steps = int(job.get("steps") or g["steps"])
    shift = 2.0 if job["accel"] else SHIFT.get(job["size"], SHIFT["480" if size[0] * size[1] <= 640 * 640 else "720"])
    free, _ = torch.cuda.mem_get_info()
    cap = float(job.get("vram_cap_gib") or 0) * GIB
    avail = min(free, cap - torch.cuda.memory_allocated()) if cap else free
    bb = block_bytes(model)
    resident = resident_plan(len(model.blocks), bb, avail, compute_reserve_gib(*size) * GIB, job.get("unified", False))
    setup_swap(model, dev, resident)
    emit(stage="ready", resident=resident, blocks=len(model.blocks), block_gib=round(bb / GIB, 2), steps=steps)

    import imageio_ffmpeg
    h, w = size
    lat_h, lat_w = h // 8, w // 8
    seq_len = ((FRAME_NUM - 1) // 4 + 1) * lat_h * lat_w // 4
    silent = os.path.join(work, "video.mp4")
    writer = imageio_ffmpeg.write_frames(silent, (w, h), fps=FPS, codec="libx264", quality=None,
                                         output_params=["-crf", "17", "-preset", "medium"], macro_block_size=1)
    writer.send(None)
    from wan.utils.multitalk_utils import match_and_blend_colors
    color_ref = conds[0].clone()
    masks = torch.ones(3, lat_h, lat_w, device=dev)
    idx_win = torch.arange(5) - 2
    msk = torch.ones(1, FRAME_NUM, lat_h, lat_w, device=dev)
    msk[:, 1:] = 0
    msk = torch.cat([msk[:, :1].repeat_interleave(4, 1), msk[:, 1:]], 1).view(1, (FRAME_NUM + 3) // 4, 4, lat_h, lat_w)
    msk = msk.transpose(1, 2).to(torch.bfloat16)
    written, start, prev, gen_t0 = 0, 0, None, time.time()
    ts = list(np.linspace(1000, 1, steps, dtype=np.float32)) + [0.0]
    # 指定float32：numpy的float32純量乘Python float會變float64，潛在畫面跟著變成double，VAE解碼就不收
    ts = [torch.tensor([shift * (t / 1000) / (1 + (shift - 1) * (t / 1000)) * 1000], device=dev, dtype=torch.float32)
          for t in ts]
    for k in range(clips):
        end = start + FRAME_NUM
        if end > len(emb):
            miss = end - len(emb) + 3
            emb = torch.cat([emb, torch.flip(emb[-miss:], dims=[0])], 0)
        ci = (torch.arange(start, end)[:, None] + idx_win[None]).clamp(0, len(emb) - 1)
        audio = emb[ci][None].to(dev, torch.bfloat16)
        cond = (conds.get(k) if conds.get(k) is not None else conds[0]).to(dev)
        fea = (clip_fea.get(k) if clip_fea.get(k) is not None else clip_fea[0]).to(dev)
        with torch.no_grad():
            pad = torch.zeros(1, 3, FRAME_NUM - 1, h, w, device=dev)
            y = torch.stack(vae.encode(torch.cat([cond, pad], 2))).to(torch.bfloat16)
            y = torch.cat([msk, y], 1)
            m_lat = vae.encode(cond if prev is None else prev)[0]
            m_n = 1 if prev is None else 1 + (MOTION - 1) // 4
            latent = torch.randn(16, (FRAME_NUM - 1) // 4 + 1, lat_h, lat_w, device=dev)
            base_kw = dict(clip_fea=fea, seq_len=seq_len, y=y, ref_target_masks=masks)
            cond_kw = dict(context=[ctx], audio=audio, **base_kw)
            if math.isclose(g["text"], 1.0):
                extra = [dict(context=[ctx], audio=torch.zeros_like(audio)[-1:], **base_kw)]
            else:
                extra = [dict(context=[ctx_null], audio=audio, **base_kw),
                         dict(context=[ctx_null], audio=torch.zeros_like(audio)[-1:], **base_kw)]

            # 接續段的前幾格潛在畫面固定成前一段最後9格（上游另外加雜訊後又立刻蓋回去，等於沒有作用，省掉）
            for i in range(steps):
                latent[:, :m_n] = m_lat
                x = [latent]
                c = model(x, t=ts[i], **cond_kw)[0]
                if len(extra) == 1:
                    da = model(x, t=ts[i], **extra[0])[0]
                    pred = da + g["audio"] * (c - da)
                else:
                    dt_ = model(x, t=ts[i], **extra[0])[0]
                    un = model(x, t=ts[i], **extra[1])[0]
                    pred = un + g["text"] * (c - dt_) + g["audio"] * (dt_ - un)
                latent = latent + (-pred) * ((ts[i] - ts[i + 1]) / 1000)[:, None, None, None]
                latent[:, :m_n] = m_lat
                done = k * steps + i + 1
                el = time.time() - gen_t0
                emit(stage="gen", clip=k + 1, clips=clips, step=i + 1, steps=steps,
                     eta=round(el / done * (clips * steps - done) + (clips - k) * 8, 1))
            emit(stage="decode", clip=k + 1, clips=clips)
            vid = torch.stack(vae.decode([latent])).float().cpu()
        vid = match_and_blend_colors(vid, color_ref, 1.0)
        prev = vid[:, :, -MOTION:].to(dev)
        frames = vid[0] if k == 0 else vid[0][:, MOTION:]
        frames = ((frames.clamp(-1, 1) + 1) * 127.5).round().to(torch.uint8).permute(1, 2, 3, 0).numpy()
        for fr in frames[:max(0, total - written)]:
            writer.send(np.ascontiguousarray(fr).tobytes())
            written += 1
        start += STRIDE
        torch.cuda.empty_cache()
    writer.close()
    emit(stage="mux")
    mux(silent, job["audio"], job["out"], written / FPS)
    emit(stage="done", frames=written, secs=round(written / FPS, 2), width=w, height=h, clips=clips,
         elapsed=round(time.time() - t0, 1), accel=bool(job["accel"]))


def main(argv):
    if len(argv) != 2:
        print("用法：lipsync_runner.py <job.json>", file=sys.stderr)
        return 2
    with open(argv[1], encoding="utf-8") as fh:
        job = json.load(fh)
    try:
        run(job)
    except KeyboardInterrupt:
        emit(error="cancelled")
        return 3
    except Exception as ex:  # noqa: BLE001
        name = type(ex).__name__
        emit(error="oom" if "OutOfMemory" in name else str(ex) if str(ex) == "audio_short" else "failed",
             detail=f"{name}: {str(ex)[:400]}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
