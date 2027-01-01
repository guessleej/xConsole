#!/usr/bin/env python3
"""另外三顆畫圖／影片模型：Qwen-Image 2.1、MiniMax-H3-Image、Sulphur-3。
清單內容（量化、配件、預設參數、能不能改圖、中國來源、授權限制地區）、畫圖引擎版本太舊時的標示與擋下、
改過清單的主控台也補得到新模型、ComfyUI 格式 GGUF 的形狀改回去、匯入檔名認家族、畫面接線。
這支壞掉，使用者會下載到一顆按了就失敗的模型，或看不到 MiniMax 授權不准在哪些地區使用。
跑法：python3 test_cn_image_models.py（不需要任何套件、不連網路）
"""
import json
import os
import re
import struct
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["HOME"] = os.environ["XCONSOLE_HOME"] = tempfile.mkdtemp()   # 代理匯入時會建權杖檔，不要碰到真的 ~/.xconsole
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "agent")]
import recommend as R  # noqa: E402
import xconsole_agent as A  # noqa: E402

G = R.GIB
OK = True


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"[{'通過' if cond else '失敗'}] {name}" + ("" if cond else f"（{detail}）"))


ROWS = json.load(open(os.path.join(HERE, "sd_catalog_default.json"), encoding="utf-8"))
BY = {r["repo"]: r for r in ROWS}
QI21, H3I, SUL = "leejet/Qwen-Image-2.1-GGUF", "Hearthscale/MiniMax-H3-Image-GGUF", "Abiray/Sulphur-3-GGUF"
H3V, H3R = "unsloth/MiniMax-H3-GGUF", "leejet/MiniMax-H3-GGUF"
MINIMAX = ["US", "EU", "GB", "KR"]
FLASH = ["VideoRebirthAI/hyperflow-h3-flash", "moonbox-dev/hyperflow-h3-flash-ref2va-GGUF"]
NEW27 = ["leejet/flux-3-image-klein-GGUF", "realrebelai/KREA-2_GGUFs", "unsloth/ERNIE-Image-Turbo-GGUF", "leejet/MOSS-Image-SFT-GGUF", *FLASH]

# ---- 1. 清單內容
check("三顆都在隨附清單", all(r in BY for r in (QI21, H3I, SUL)), [r for r in (QI21, H3I, SUL) if r not in BY])
titles = [r["title"] for r in ROWS]
check("順序：畫圖先 Qwen-Image 2.1、MiniMax-H3-Image，影片 Sulphur-3 排在 Wan2.2 A14B 前",
      titles[:3] == ["Qwen-Image 2.1", "MiniMax-H3-Image", "Z-Image Turbo"]
      and titles.index("Sulphur-3 有聲影片") == titles.index("Wan2.2 圖生影片 A14B") - 1, titles)
check("三顆都標中國來源（照列、只標示）", all(BY[r]["cn_origin"] for r in (QI21, H3I, SUL)))
check("三顆都帶 added：改過清單的主控台也補得到", all(BY[r].get("added") for r in (QI21, H3I, SUL)))
check("原本就有的不帶 added：管理者以前移除過的不會跑回來",
      [r["repo"] for r in ROWS if r.get("added") and r["repo"] not in (QI21, H3I, SUL, *NEW27)] == [])
check("每一筆都過得了欄位檢查", [r["repo"] for r in ROWS if R.check_sd_fields(r)[1]] == [])


def roles(repo):
    return [(p["role"], p["repo"], p.get("path") or p.get("match")) for p in BY[repo]["parts"]]


check("Qwen-Image 2.1：主體＋Qwen3-VL-8B 文字編碼器＋看圖元件（改圖要用）＋2.1 專用 VAE",
      roles(QI21) == [("diffusion", QI21, "qwen_image_2.1-"), ("llm", "Qwen/Qwen3-VL-8B-Instruct-GGUF", "Qwen3VL-8B-Instruct-"),
                      ("llm_vision", "Qwen/Qwen3-VL-8B-Instruct-GGUF", "mmproj-Qwen3VL-8B-Instruct-F16.gguf"),
                      ("vae", "Comfy-Org/Qwen-Image-2.1", "vae/qwen_image_2.1_vae_bf16.safetensors")], roles(QI21))
q = {c["main"]["quant"]: c for c in R.sd_resolve(BY[QI21])}
check("Qwen-Image 2.1：7 個量化（Q2_K～Q8_0）", sorted(q) == ["Q2_K", "Q3_K", "Q4_0", "Q4_K", "Q5_0", "Q6_K", "Q8_0"], sorted(q))
te = {k: next(p["path"] for p in c["parts"] if p["role"] == "llm") for k, c in q.items()}
check("Qwen-Image 2.1：文字編碼器跟著主體挑（Q8 配 Q8_0、其他配 Q4_K_M），看圖元件不會被當成文字編碼器",
      te["Q8_0"] == "Qwen3VL-8B-Instruct-Q8_0.gguf" and te["Q2_K"] == te["Q4_K"] == "Qwen3VL-8B-Instruct-Q4_K_M.gguf", te)
d = BY[QI21]["defaults"]
check("Qwen-Image 2.1：預設 1024×1024、20 步、CFG 6、euler，不給 flow shift（引擎照解析度自己選）",
      (d["width"], d["height"], d["steps"], d["cfg"], d["sampler"], "flow_shift" in d) == (1024, 1024, 20, 6.0, "euler", False), d)
check("Qwen-Image 2.1：能畫也能改圖（參考圖走 -r）", R.sd_edit_cap("image", d) == "both" and "能改圖" in BY[QI21]["tags"])
check("Qwen-Image 2.1：要畫圖引擎 master-914 以上（VAE 與排程修好的那一版）", BY[QI21]["min_build"] == 914)
check("Qwen-Image 2.1：沒有授權地區限制（Apache-2.0）", BY[QI21]["excluded_regions"] == [] and BY[QI21]["license"] == "apache-2.0")

check("MiniMax-H3-Image：主體＋H3 的 32B 文字編碼器（跟 H3 影片共用同一個檔）＋圖片專用 VAE",
      roles(H3I) == [("diffusion", H3I, "minimax_h3_image_pruned-"), ("llm", H3V, "qwen3vl_32b_minimax_h3-Q4_K_M.gguf"),
                     ("vae", "Comfy-Org/MiniMax-H3-Image", "vae/minimax_h3_image_vae_fp16.safetensors")], roles(H3I))
h = {c["main"]["quant"]: round(sum(p["size_gib"] for p in c["parts"]), 1) for c in R.sd_resolve(BY[H3I])}
check("MiniMax-H3-Image：Q3_K_M、Q4_K_M、Q5_K_M、Q8_0 四個量化，合計大小含文字編碼器", sorted(h) == ["Q3_K_M", "Q4_K_M", "Q5_K_M", "Q8_0"]
      and 25 < h["Q3_K_M"] < h["Q8_0"] < 40, h)
d = BY[H3I]["defaults"]
check("MiniMax-H3-Image：6 步、CFG 1、euler、1024×1024", (d["steps"], d["cfg"], d["sampler"], d["width"]) == (6, 1.0, "euler", 1024), d)
check("MiniMax-H3-Image：能改圖、可以參考多張", R.sd_edit_cap("image", d) == "both" and "多圖參考" in BY[H3I]["tags"])
check("MiniMax-H3-Image：要 master-1088 以上（第一個讀得懂的正式版）", BY[H3I]["min_build"] == 1088)

h3parts = [p for p in BY[H3V]["parts"] if p["role"] != "diffusion"]
check("Sulphur-3：文字編碼器、影片 VAE、音訊 VAE 都跟 MiniMax-H3 有聲影片同一份（下過 H3 只要再下主體）",
      [p for p in BY[SUL]["parts"] if p["role"] != "diffusion"] == h3parts and len(h3parts) == 3)
s = sorted(c["main"]["quant"] for c in R.sd_resolve(BY[SUL]))
check("Sulphur-3：Q3_K_M、Q4_K_M、Q4_K_S、Q5_K_M", s == ["Q3_K_M", "Q4_K_M", "Q4_K_S", "Q5_K_M"], s)
check("Sulphur-3：預設參數同 H3 有聲影片、能上傳第一格與首尾幀",
      BY[SUL]["defaults"] == BY[H3V]["defaults"] and R.sd_video_caps("video", BY[SUL]["defaults"], BY[SUL]["tags"])["end_frame"])

check("MiniMax 授權不准在美國、歐盟、英國、韓國使用：H3-Image、Sulphur-3、H3 兩顆影片都標",
      all(BY[r]["excluded_regions"] == MINIMAX for r in (H3I, SUL, H3V, H3R, *FLASH)))
check("其他模型不標授權地區", [r["repo"] for r in ROWS if r["excluded_regions"] and r["repo"] not in (H3I, SUL, H3V, H3R, *FLASH)] == [])
check("授權不能商用的標在標籤上", "不可商用" in BY["leejet/flux-3-image-klein-GGUF"]["tags"])
check("少步數的影片：預設4步，只能選4、6、8步，兩邊都照同一組排程",
      all((BY[r]["defaults"]["steps"], BY[r]["defaults"]["step_presets"], BY[r]["defaults"]["sigmas"]) == (4, [4, 6, 8], "hyperflow-h3-flash") for r in FLASH))
check("參考影片與聲音：只有原廠寫明吃得進去的那顆標", [r["repo"] for r in ROWS if r["defaults"].get("refs_av")] == [H3R])
check("MOSS-Image帶詞表檔", any(p["role"] == "tokenizer" and p["path"].endswith(".json") for p in BY["leejet/MOSS-Image-SFT-GGUF"]["parts"]))
check("主控台與代理對參數的檢查結果一樣", all(R.check_sd_defaults(r["defaults"], r["kind"])[0] == {k: v for k, v in A.sd_check_defaults(r["defaults"], r["kind"]).items()} for r in ROWS))

# ---- 2. 欄位檢查
base = {**BY[QI21]}
check("最低版本：字串數字照收（網頁表單送來的是字串）", R.check_sd_fields({**base, "min_build": "914"})[0]["min_build"] == 914)
check("最低版本：留空＝不限", R.check_sd_fields({**base, "min_build": ""})[0]["min_build"] is None)
check("最低版本：不是數字、負數、布林都不收",
      all(R.check_sd_fields({**base, "min_build": v})[1] for v in ("abc", "-1", True, 3.5, "1e9")))
check("授權地區：只收 US、EU、GB、KR，順序固定", R.check_sd_fields({**base, "excluded_regions": ["KR", "US"]})[0]["excluded_regions"] == ["US", "KR"])
check("授權地區：不認得的代碼不收", R.check_sd_fields({**base, "excluded_regions": ["CN"]})[1] is not None
      and R.check_sd_fields({**base, "excluded_regions": "US"})[1] is not None)

# ---- 3. 推薦與畫圖引擎版本
SPARK = {"pools": {"memory_model": "unified_single", "floors": {"ram": 12}, "unified": {"total_gib": 120}, "gpus": []},
         "chip": {"bandwidth_gbs": 256}}


def rec(build, models=()):
    return R.recommend_sd(SPARK, {"sd_build": build, "sd_cli": "/x/sd-cli", "free_gib": 900, "models": list(models)}, ROWS)


old = {x["repo"]: x for x in rec(900)["items"]}
check("引擎 master-900：Qwen-Image 2.1 與 H3-Image 標「需要較新版」，Sulphur-3（812 起）不標",
      old[QI21]["engine_old"] and old[H3I]["engine_old"] and not old[SUL]["engine_old"])
check("引擎 master-1195：三顆都不用更新", not any(x["engine_old"] for x in rec(1195)["items"]))
check("引擎版本讀不出來（手動匯入、自己指定的執行檔）就不擋", not any(x["engine_old"] for x in rec(None)["items"]))
check("推薦首選不挑引擎太舊的那顆", rec(900)["featured"] not in (QI21, H3I) and rec(1195)["featured"] == QI21,
      (rec(900)["featured"], rec(1195)["featured"]))
check("清單列帶授權地區與最低版本、回應帶這台的引擎版本",
      old[H3I]["excluded_regions"] == MINIMAX and old[H3I]["min_build"] == 1088 and rec(900)["sd_build"] == 900)
combo = R.sd_resolve(BY[QI21])[0]
spec = R.sd_spec(BY[QI21], combo)
check("交給代理的規格帶最低版本", spec["min_build"] == 914)
lib_model = {"id": spec["id"], "kind": "image", "catalog": QI21, "defaults": BY[QI21]["defaults"], "min_build": 914, "parts": []}
m = rec(900, [lib_model])["models"][0]
check("已下載的模型也標引擎太舊（畫圖頁下拉用）", m["engine_old"] and m["edit"] == "both")
m = rec(900, [{**lib_model, "catalog": H3I, "min_build": 1088}])["models"][0]
check("已下載的 MiniMax 模型帶授權地區", m["excluded_regions"] == MINIMAX)
check("兩邊判斷引擎太舊的規則一樣", all(R.sd_engine_old(a, b) == A.sd_engine_old(a, b)
                                for a in (None, 914) for b in (None, 900, 914, 1195)))

# ---- 4. 匯入檔名認家族
cases = {"qwen_image_2.1-Q4_K.gguf": QI21, "Qwen-Image-2.1-Q8_0.gguf": QI21, "Qwen_Image-Q4_K_M.gguf": "QuantStack/Qwen-Image-GGUF",
         "qwen-image-2512-Q4_K_M.gguf": "QuantStack/Qwen-Image-GGUF", "qwen-image-edit-2511-Q4_K_M.gguf": "unsloth/Qwen-Image-Edit-2511-GGUF",
         "minimax_h3_image_pruned-Q4_K_M.gguf": H3I, "Sulphur-3-Q4_K_M.gguf": SUL,
         "minimax_h3_fl2va_pruned-Q4_K.gguf": H3V, "minimax_h3_ref2va_pruned-Q4_K.gguf": H3R}
got = {k: R.sd_guess(k, ROWS) for k in cases}
check("匯入檔名認得新三顆，也不把 Qwen-Image 2512、H3 影片認錯", got == cases, {k: v for k, v in got.items() if v != cases[k]})

# ---- 5. 改過清單的主控台也補得到新模型
tmp = tempfile.mkdtemp()
saved = os.path.join(tmp, "sd_catalog.json")
legacy = [{k: v for k, v in r.items() if k not in ("min_build", "excluded_regions")} for r in ROWS if not r.get("added")]
legacy[0]["title"] = "管理者改過的名字"
json.dump(legacy, open(saved, "w", encoding="utf-8"), ensure_ascii=False)
cat = R.Catalog(saved, os.path.join(HERE, "sd_catalog_default.json"), keys=("title",), fill=("min_build", "excluded_regions"))
rows = cat.load()
check("管理者改過的清單照舊（名字不被隨附清單蓋掉）", rows[0]["title"] == "管理者改過的名字")
check("隨附清單後來加的補在後面", sorted(r["repo"] for r in rows[len(legacy):]) == sorted([QI21, H3I, SUL, *NEW27]), [r["repo"] for r in rows[len(legacy):]])
check("之前存的 H3 沒有授權地區欄位：用隨附清單的補上",
      next(r for r in rows if r["repo"] == H3V)["excluded_regions"] == MINIMAX)
cat.upsert({"repo": H3V, "title": "H3"}, extra={"excluded_regions": []})
check("管理者自己存過的授權地區（空的也算）照他的", next(r for r in cat.load() if r["repo"] == H3V)["excluded_regions"] == [])
check("移除新加的那顆：存的那份拿掉，也記下來", cat.delete(H3I) and H3I not in {r["repo"] for r in cat.load()})
check("移除過的不會再補回來，另外兩顆還在", {QI21, SUL} <= {r["repo"] for r in cat.load()}
      and H3I not in {r["repo"] for r in cat.load()})
check("移除原本就有的也記下來（線上更新的清單裡還有它，不能補回來）", cat.delete("leejet/Z-Image-Turbo-GGUF")
      and json.load(open(saved + ".removed.json")) == sorted([H3I, "leejet/Z-Image-Turbo-GGUF"])
      and "leejet/Z-Image-Turbo-GGUF" not in {r["repo"] for r in cat.load()})
fresh = R.Catalog(os.path.join(tmp, "none.json"), os.path.join(HERE, "sd_catalog_default.json"))
check("沒改過清單的主控台直接用隨附清單", [r["repo"] for r in fresh.load()] == [r["repo"] for r in ROWS])

# ---- 6. 代理：規格與版本
aspec, err = A.sd_check_spec({**spec})
check("代理收下最低版本", err is None and aspec["min_build"] == 914, err)
check("代理：最低版本不是正整數不收", all(A.sd_check_spec({**spec, "min_build": v})[1] for v in ("914", True, 0, -3, 2_000_000)))
check("代理：沒寫最低版本的舊規格照收", A.sd_check_spec({k: v for k, v in spec.items() if k != "min_build"})[0]["min_build"] is None)
check("從安裝資料夾讀出引擎版本", (A.sd_cli_build("/h/stable-diffusion.cpp-master-1195-f036d77/build/bin/sd-cli"),
                             A.sd_cli_build("/h/stable-diffusion.cpp-master-1053-ab12cd3-macos-arm64/sd-cli"),
                             A.sd_cli_build("/opt/my/sd-cli"), A.sd_cli_build(None)) == (1195, 1053, None, None))


# ---- 7. ComfyUI 格式的 GGUF：把攤平的形狀改回去
def gstr(s):
    b = s.encode()
    return struct.pack("<Q", len(b)) + b


def build_gguf(path, tensors, kvs, align=32):
    """tensors：[(名稱, GGUF 形狀, 型別, 位元組)]；kvs：[(key, 型別, 打包好的值)]。照 ggml 的規則排資料與對齊。"""
    head = b"GGUF" + struct.pack("<IQQ", 3, len(tensors), len(kvs))
    for k, t, v in kvs:
        head += gstr(k) + struct.pack("<I", t) + v
    off, infos, blobs = 0, b"", b""
    for name, dims, t, data in tensors:
        infos += gstr(name) + struct.pack(f"<I{len(dims)}Q", len(dims), *dims) + struct.pack("<IQ", t, off)
        pad = (-len(data)) % align
        blobs += data + b"\0" * pad
        off += len(data) + pad
    head += infos
    head += b"\0" * ((-len(head)) % align)
    with open(path, "wb") as f:
        f.write(head + blobs)
    return len(head)


def shape_kv(name, torch_shape):
    return ("comfy.gguf.orig_shape." + name, 9, struct.pack(f"<IQ{len(torch_shape)}i", 5, len(torch_shape), *torch_shape))


def read_back(path):
    with open(path, "rb") as f:
        ver, kvs, ts, end = A._gguf_header(f)
    align = 32
    start = -(-end // align) * align
    data = open(path, "rb").read()
    return {k for k, *_ in kvs}, {n: (d, t, o) for n, d, t, o in ts}, start, data


d32 = os.urandom(4 * 8 * 1025)
d16 = os.urandom(2 * 8 * 96)
q8 = os.urandom(34 * 8)                       # Q8_0：每塊 34 位元組，形狀 [256]＝8 塊
p = os.path.join(tmp, "sulphur-like.gguf")
start0 = build_gguf(p, [("adaln_t_table", [8200], 0, d32), ("blocks.0.adaln_proj.linear.weight", [768], 1, d16),
                        ("blocks.0.attn.qkv_proj.weight", [256], 8, q8)],
                    [("general.architecture", 8, gstr("wan")), shape_kv("adaln_t_table", [1025, 8]),
                     shape_kv("blocks.0.adaln_proj.linear.weight", [96, 8])])
before = open(p, "rb").read()
check("ComfyUI 攤平的檔：改回去", A.sd_gguf_unfold(p) is True)
keys, ts, start, after = read_back(p)
check("形狀照 GGUF 的順序改回去（PyTorch [1025, 8] → [8, 1025]）",
      ts["adaln_t_table"][0] == [8, 1025] and ts["blocks.0.adaln_proj.linear.weight"][0] == [8, 96], ts)
check("沒攤平的張量（量化過的）不動", ts["blocks.0.attn.qkv_proj.weight"][0] == [256])
check("comfy 的欄位拿掉、其他欄位留著", not any(k.startswith("comfy.") for k in keys) and "general.architecture" in keys, keys)
check("權重起點、檔案大小、權重位元組都沒變（只改檔頭）",
      start == start0 and len(after) == len(before) and after[start0:] == before[start0:])
check("改過的檔再跑一次：不用改", A.sd_gguf_unfold(p) is False and open(p, "rb").read() == after)

p2 = os.path.join(tmp, "plain.gguf")
build_gguf(p2, [("w", [8, 4], 0, os.urandom(128))], [("general.architecture", 8, gstr("flux"))])
raw = open(p2, "rb").read()
check("一般的 GGUF：不改、一個位元組都不動", A.sd_gguf_unfold(p2) is False and open(p2, "rb").read() == raw)

p3 = os.path.join(tmp, "folded-quant.gguf")
build_gguf(p3, [("w", [512], 8, os.urandom(34 * 16))], [shape_kv("w", [2, 256])])
raw = open(p3, "rb").read()
try:
    A.sd_gguf_unfold(p3)
    msg = ""
except ValueError as ex:
    msg = str(ex)
check("量化過又攤平的張量：講清楚讀不了、檔案不動", "量化過的攤平格式" in msg and open(p3, "rb").read() == raw, msg)

p4 = os.path.join(tmp, "bad-shape.gguf")
build_gguf(p4, [("w", [100], 0, os.urandom(400))], [shape_kv("w", [7, 7])])
try:
    A.sd_gguf_unfold(p4)
    msg = ""
except ValueError as ex:
    msg = str(ex)
check("記錄的形狀跟資料大小對不上：不改", "對不上" in msg, msg)

# ---- 8. 代理產生前：引擎太舊就擋、ComfyUI 格式先改回去
root = os.path.join(tmp, "sd")
os.makedirs(os.path.join(root, "abiray--sulphur-3"))
sp = os.path.join(root, "abiray--sulphur-3", "Sulphur-3-Q4_K_M.gguf")
build_gguf(sp, [("adaln_t_table", [8200], 0, d32)], [shape_kv("adaln_t_table", [1025, 8])])
man = {"sul": {"title": "Sulphur-3", "kind": "video", "min_build": 812, "defaults": BY[SUL]["defaults"],
               "parts": [{"role": "diffusion", "folder": "abiray--sulphur-3", "file": "Sulphur-3-Q4_K_M.gguf", "size": os.path.getsize(sp)}]},
       "qi": {"title": "Qwen-Image 2.1", "kind": "image", "min_build": 914, "defaults": BY[QI21]["defaults"], "parts": []}}
A.registry = lambda: {"machine": {"id": "t", "memory_model": "unified_single"}, "slots": [], "profiles": {}, "measure": {}}
A.sd_manifest = lambda reg=None: man
A.sd_root = lambda reg=None: root
A.sd_admit = lambda *a, **k: {"allow": False, "reasons": ["測試：不真的產"], "warnings": [], "plan": {}, "need_gib": 1}
A.sd_cli_exe = lambda reg=None: "/h/stable-diffusion.cpp-master-900-abc1234/build/bin/sd-cli"
code, out = A.sd_generate({"model": "qi", "prompt": "a cat"})
check("引擎 master-900 產 Qwen-Image 2.1：擋下來、講要哪一版與怎麼更新",
      code == 409 and "master-914" in out["error"] and "master-900" in out["error"] and "更新畫圖引擎" in out["error"], out)
code, out = A.sd_generate({"model": "sul", "prompt": "a cat"})
with open(sp, "rb") as f:
    _, kvs, ts, _ = A._gguf_header(f)
check("Sulphur-3 產片前把 ComfyUI 攤平的形狀改回去（再交給准入）",
      code == 409 and out.get("error") == "擋下來了" and ts[0][1] == [8, 1025] and not any(k.startswith("comfy.") for k, *_ in kvs), (code, out))

# ---- 9. 畫面
JS = open(os.path.join(HERE, "static", "app.js"), encoding="utf-8").read()
CSS = open(os.path.join(HERE, "static", "style.css"), encoding="utf-8").read()
STATIC = os.path.join(HERE, "static")
dups = []
for page in (f for f in os.listdir(STATIC) if f.endswith(".html")):      # 只有同一頁載入的才會互相蓋掉
    srcs = re.findall(r'<script src="([^"?]+\.js)', open(os.path.join(STATIC, page), encoding="utf-8").read())
    names = re.findall(r"^(?:async )?function (\w+)", "\n".join(open(os.path.join(STATIC, f), encoding="utf-8").read() for f in srcs), re.M)
    dups += sorted({f"{page}：{n}" for n in names if names.count(n) > 1})
check("前端沒有同名的函式（後宣告的會蓋掉前一個：推薦清單的下載鈕曾因此變成下載作品）", not dups, dups)
check("推薦清單的下載鈕走 sdModelDownload", "sdModelDownload(n, rec, it, p, redraw)" in JS and "function sdModelDownload(n, rec, it, p, redraw)" in JS)
reg = re.search(r"const SD_REGION = \{([^}]*)\}", JS)
check("畫面認得的地區代碼跟主控台一樣", reg and sorted(re.findall(r"(\w+):", reg.group(1))) == sorted(R.SD_REGIONS))
row = re.search(r"function sdRow\(n, rec, it, redraw, toGen\) \{[\s\S]*?\n\}\n", JS).group(0)
check("推薦清單列：來源標籤（國家・廠商，中國紅底）、引擎太舊標籤與說明、授權地區",
      "originChips(it)" in row and "it.engine_old" in row and "sdEngineNote(" in row and "sdRegionNote(it.excluded_regions)" in row)
dl = re.search(r"function sdModelDownload\(n, rec, it, p, redraw\) \{[\s\S]*?\n\}\n", JS).group(0)
check("下載前的確認框也寫授權地區與引擎版本", "it.excluded_regions" in dl and "it.engine_old" in dl)
check("畫圖頁下拉：中國來源與引擎太舊都寫在選項裡", "・中國來源" in JS and "・需要較新版畫圖引擎" in JS)
check("畫圖頁：引擎太舊時產生鈕停用並寫出原因", "const old = !!m?.engine_old;" in JS and "|| need || old" in JS)
check("清單管理可以在網頁上改最低版本與授權地區", "min_build: fMin.value.trim()" in JS and "excluded_regions: regs.filter" in JS)
check("清單管理存檔時保留原本的進階預設（改圖用法、flow shift 等不會被洗掉）", "defaults: { ...(e?.defaults || {}), ...defs.read() }" in JS)
check("授權地區的字至少 14px", bool(re.search(r"\.sd-region \{[^}]*font-size: 14px", CSS)))

print("全部通過" if OK else "有失敗")
sys.exit(0 if OK else 1)
