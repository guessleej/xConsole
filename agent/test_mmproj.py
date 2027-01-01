#!/usr/bin/env python3
"""補下載看圖組件（mmproj）的自我檢查：對話頁送圖給沒帶看圖組件的模型，按一下就到 Hugging Face 找配套檔。
  1. 好幾種精度的 mmproj 挑 F16 優先，其次 BF16、F32、Q8
  2. 存放區資料夾名（作者--名稱）推回 repo，三種寫法都試
  3. 已經有 mmproj、外部資料夾、直接放在存放區根目錄的散檔：不下載，講清楚怎麼做
  4. 找到就排進下載，放進模型自己的資料夾；一次只下載一個；磁碟不夠先擋
跑法：python3 test_mmproj.py（不連外）
"""
import io
import os
import struct
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
HOME = tempfile.mkdtemp(prefix="xc-mmproj-")
os.environ["XCONSOLE_HOME"] = HOME
sys.path.insert(0, HERE)
import xconsole_agent as A  # noqa: E402

OK = True


def case(name, good, detail=""):
    global OK
    OK &= bool(good)
    print(f"[{'通過' if good else '失敗'}] {name}" + (f"（{detail}）" if detail != "" and not good else ""))


def gguf(path, mb=60):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    s = lambda t: struct.pack("<Q", len(t)) + t.encode()  # noqa: E731
    kv = {"general.architecture": "t", "general.name": "Test", "t.block_count": 32, "t.context_length": 8192,
          "t.attention.head_count": 8, "t.attention.head_count_kv": 2, "t.embedding_length": 1024}
    b = io.BytesIO()
    b.write(b"GGUF" + struct.pack("<I", 3) + struct.pack("<QQ", 1, len(kv)))
    for k, v in kv.items():
        b.write(s(k) + (struct.pack("<I", 8) + s(v) if isinstance(v, str) else struct.pack("<I", 4) + struct.pack("<I", v)))
    b.write(s("token_embd.weight") + struct.pack("<I", 1) + struct.pack("<Q", 1) + struct.pack("<I", 0) + struct.pack("<Q", 0))
    with open(path, "wb") as fh:
        fh.write(b.getvalue())
        fh.truncate(mb << 20)


case("1. F16 優先", A.mmproj_best(["a/mmproj-Q8_0.gguf", "a/mmproj-BF16.gguf", "a/mmproj-F16.gguf"]) == "a/mmproj-F16.gguf")
case("   沒有 F16 就 BF16", A.mmproj_best(["mmproj-Q8_0.gguf", "mmproj-model-bf16.gguf"]) == "mmproj-model-bf16.gguf")
case("   都不認得就照名稱排第一個", A.mmproj_best(["mmproj-b.gguf", "mmproj-a.gguf"]) == "mmproj-a.gguf")
case("   沒有就是 None", A.mmproj_best([]) is None)
case("2. 作者--名稱 推回三種 repo 寫法", A.mmproj_repos("unsloth--gemma-4-E4B-it")
     == ["unsloth/gemma-4-E4B-it-GGUF", "unsloth/gemma-4-E4B-it", "unsloth/gemma-4-E4B-it-gguf"])
case("   不是 作者--名稱 的資料夾：不猜", A.mmproj_repos("my-model") == [] and A.mmproj_repos("") == [])

root = A.gguf_root()
gguf(os.path.join(root, "unsloth--gemma-4-E4B-it", "gemma-4-E4B-it-Q4_K_M.gguf"))
gguf(os.path.join(root, "ggml-org--has-vision", "has-vision-Q4_K_M.gguf"))
gguf(os.path.join(root, "ggml-org--has-vision", "mmproj-has-vision-f16.gguf"), mb=8)
gguf(os.path.join(root, "my-model", "my-model-Q4_K_M.gguf"))
gguf(os.path.join(root, "loose-Q8_0.gguf"))
_, ms, _ = A.scan_gguf()
ids = {m["id"]: m for m in ms}

case("3. 沒有這顆 → 404", A.start_part_download("nope/nope")[0] == 404)
c, out = A.start_part_download("ggml-org--has-vision/has-vision-Q4_K_M")
case("   已經有看圖組件：不下載，叫你重新載入", c == 400 and "重新載入" in out["error"], (c, out))
c, out = A.start_part_download("./loose-Q8_0")
case("   存放區根目錄的散檔：不下載，請自己放進資料夾", c == 400 and "資料夾" in out["error"], (c, out))

asked = []


def fake_hf(repo, token=""):
    asked.append(repo)
    if repo == "unsloth/gemma-4-E4B-it-GGUF":
        return 200, {"mmproj": ["mmproj-BF16.gguf", "mmproj-F16.gguf"], "mmproj_sizes": {"mmproj-BF16.gguf": 0.8, "mmproj-F16.gguf": 0.8},
                     "free_gib": 500}
    return 404, {"error": "找不到這個 repo"}


A.hf_files = fake_hf
started = []
A._download_job = lambda jid, dest: started.append((jid, dest))
c, out = A.start_part_download("my-model/my-model-Q4_K_M")
case("   資料夾名推不出 repo：說找不到、可能本來就不會看圖", c == 404 and "本來就不會看圖" in out["error"] and not asked, (c, out))
c, out = A.start_part_download("my-model/my-model-Q4_K_M", repo="../etc")
case("   自己給的 repo 格式不對：不連外", c == 404 and not asked, (c, out))

c, out = A.start_part_download("unsloth--gemma-4-E4B-it/gemma-4-E4B-it-Q4_K_M")
job = A._DL.get(out.get("id"), {})
case("4. 找到：排進下載、挑 F16", c == 200 and out["file"] == "mmproj-F16.gguf" and out["repo"] == "unsloth/gemma-4-E4B-it-GGUF"
     and job.get("files") == ["mmproj-F16.gguf"] and job.get("part_for") == "unsloth--gemma-4-E4B-it/gemma-4-E4B-it-Q4_K_M", (c, out))
case("   放進模型自己的資料夾（在存放區裡）", job.get("dest") == os.path.join(os.path.realpath(root), "unsloth--gemma-4-E4B-it")
     or os.path.realpath(job.get("dest", "")) == os.path.realpath(os.path.join(root, "unsloth--gemma-4-E4B-it")), job.get("dest"))
case("   真的開了下載工作", started and started[0][0] == out["id"])
c2, out2 = A.start_part_download("unsloth--gemma-4-E4B-it/gemma-4-E4B-it-Q4_K_M")
case("   已經有一個在下載：409", c2 == 409, (c2, out2))
A._DL.clear()


def tight(repo, token=""):
    return 200, {"mmproj": ["mmproj-F16.gguf"], "mmproj_sizes": {"mmproj-F16.gguf": 3.0}, "free_gib": 4}


A.hf_files = tight
c, out = A.start_part_download("unsloth--gemma-4-E4B-it/gemma-4-E4B-it-Q4_K_M")
case("   磁碟不夠：先擋，不開始下載", c == 400 and "磁碟不夠" in out["error"] and not A._DL, (c, out))

choice = [{"stem": "gemma-4-E4B-it-Q4_K_M", "quant": "Q4_K_M", "files": ["gemma-4-E4B-it-Q4_K_M.gguf"], "size_gib": 5.0},
          {"stem": "gemma-4-E4B-it-MTP-F16", "quant": "F16", "files": ["MTP/gemma-4-E4B-it-MTP-F16.gguf"], "size_gib": 0.2},
          {"stem": "gemma-4-E4B-it-MTP-Q8_0", "quant": "Q8_0", "files": ["MTP/gemma-4-E4B-it-MTP-Q8_0.gguf"], "size_gib": 0.1}]
A.hf_files = lambda repo, token="": (200, {"mmproj": [], "mmproj_sizes": {}, "free_gib": 500, "choices": choice})
c, out = A.start_part_download("unsloth--gemma-4-E4B-it/gemma-4-E4B-it-Q4_K_M", "mtp")
case("5. 推測解碼的MTP草稿檔也能補：挑Q8，不會挑到主模型", c == 200 and out["file"] == "gemma-4-E4B-it-MTP-Q8_0.gguf", (c, out))
A._DL.clear()
A.hf_files = lambda repo, token="": (200, {"mmproj": [], "mmproj_sizes": {}, "free_gib": 500, "choices": choice[:1]})
c, out = A.start_part_download("unsloth--gemma-4-E4B-it/gemma-4-E4B-it-Q4_K_M", "mtp")
case("   原作者沒提供：講明白，叫人改用別的加速", c == 404 and "n-gram" in out["error"], (c, out))
case("   不認得的種類：擋下來", A.start_part_download("unsloth--gemma-4-E4B-it/gemma-4-E4B-it-Q4_K_M", "other")[0] == 400)

print("全部通過" if OK else "有項目失敗")
sys.exit(0 if OK else 1)
