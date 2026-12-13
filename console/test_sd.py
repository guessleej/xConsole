#!/usr/bin/env python3
"""畫圖與影片的自我檢查：推薦（放不放得下、挑哪個量化、元件跟著主體挑）、清單欄位與中國來源過濾、
產圖前的准入（三種記憶體架構）、sd-cli 參數、進度解析、共用檔刪除、產圖途中的記憶體看門狗。
這支壞掉，畫面會推薦一顆產圖時把統一記憶體吃爆的模型，或讓中國來源的文字編碼器混進政府案。
跑法：python3 test_sd.py（不需要任何套件、不連網路）
"""
import json
import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["HOME"] = tempfile.mkdtemp()           # 代理匯入時會建權杖檔，不要碰到真的 ~/.xconsole
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "agent")]
import recommend as R  # noqa: E402
import xconsole_agent as A  # noqa: E402
A.SOFT_FLOOR = False          # 照 Linux 的硬底線測（Windows／macOS 的放寬在 agent/test_admit.py 另外測），在 Mac 上跑才不會誤判

GIB = R.GIB
OK = True


def case(name, got, want):
    global OK
    good = got == want
    OK &= good
    print(f"[{'通過' if good else '失敗'}] {name}（得到 {got}，預期 {want}）")


def state(mm, **pools):
    return {"pools": {"memory_model": mm, **pools}, "chip": {"bandwidth_gbs": 256}}


AI395 = state("unified_split", floors={"ram": 15, "vram": 4}, vram={"total_gib": 96}, ram={"total_gib": 31},
              gpus=[{"id": "0", "total_gib": 96}])
SPARK = state("unified_single", floors={"ram": 12}, unified={"total_gib": 120}, gpus=[])
JETSON16 = state("unified_single", floors={"ram": 4}, unified={"total_gib": 16}, gpus=[])
ADA2 = state("discrete", floors={"ram": 8, "vram": 2}, ram={"total_gib": 212},
             gpus=[{"id": "0", "total_gib": 48}, {"id": "1", "total_gib": 24}])
SMALLCARD = state("discrete", floors={"ram": 8, "vram": 1}, ram={"total_gib": 64}, gpus=[{"id": "0", "total_gib": 8}])
G = GIB
FLUX = {"repo": "leejet/FLUX.1-schnell-gguf", "title": "FLUX.1 schnell", "kind": "image",
        "parts": [{"role": "diffusion", "repo": "leejet/FLUX.1-schnell-gguf", "match": "flux1-schnell-"},
                  {"role": "clip_l", "repo": "comfyanonymous/flux_text_encoders", "path": "clip_l.safetensors"},
                  {"role": "t5xxl", "repo": "city96/t5-v1_1-xxl-encoder-gguf", "match": "t5-v1_1-xxl-encoder-"},
                  {"role": "vae", "repo": "diffusers/FLUX.1-vae", "path": "diffusion_pytorch_model.safetensors"}],
        "defaults": {"width": 1024, "height": 1024, "steps": 4, "cfg": 1.0, "sampler": "euler"},
        "files": {"leejet/FLUX.1-schnell-gguf": {"flux1-schnell-q2_k.gguf": 3.8 * G, "flux1-schnell-q4_k.gguf": 6.4 * G,
                                                 "flux1-schnell-q8_0.gguf": 11.9 * G},
                  "comfyanonymous/flux_text_encoders": {"clip_l.safetensors": 0.23 * G},
                  "city96/t5-v1_1-xxl-encoder-gguf": {"t5-v1_1-xxl-encoder-Q4_K_M.gguf": 2.7 * G,
                                                      "t5-v1_1-xxl-encoder-Q8_0.gguf": 4.7 * G,
                                                      "t5-v1_1-xxl-encoder-f16.gguf": 8.9 * G},
                  "diffusers/FLUX.1-vae": {"diffusion_pytorch_model.safetensors": 0.16 * G}}}


def _err(fn):
    try:
        fn()
    except ValueError as ex:
        return str(ex)
    return ""


def _agent_defaults_ok(row):
    try:
        A.sd_check_defaults(row.get("defaults"), row["kind"])
        return True
    except ValueError:
        return False


def main():
    # ---- 檔名 → 量化、位元數
    case("量化：小寫 q4_k", R.sd_quant("flux1-schnell-q4_k.gguf"), "Q4_K")
    case("量化：unsloth 動態 UD-Q4_K_M", R.sd_quant("distilled-1.1/ltx-2.3-22b-distilled-1.1-UD-Q4_K_M.gguf"), "UD-Q4_K_M")
    case("量化：safetensors 的 fp16", R.sd_quant("t5xxl_fp16.safetensors"), "FP16")
    case("量化：看不出來回空字串", R.sd_quant("clip_l.safetensors"), "")
    case("位元：空白當 16 位元、FP8 是 8", (R.sd_bits(""), R.sd_bits("FP8_E4M3FN"), R.sd_bits("Q8_0")), (16, 8, 8))
    # ---- 元件挑檔
    files = {"Chroma1-HD/Chroma1-HD-Q8_0.gguf": 9 * G, "Chroma1-HD/Chroma1-HD-dc/Chroma1-HD-dc-Q8_0.gguf": 9 * G,
             "Chroma1-HD/mmproj-x.gguf": 1}
    case("檔名開頭：不往下一層資料夾挑、不挑 mmproj",
         [o["path"] for o in R.sd_options({"match": "Chroma1-HD/Chroma1-HD-"}, files)], ["Chroma1-HD/Chroma1-HD-Q8_0.gguf"])
    t5 = R.sd_options(FLUX["parts"][2], FLUX["files"]["city96/t5-v1_1-xxl-encoder-gguf"])
    case("文字編碼器跟著主體：主體 Q8 配 Q8", R.sd_follow(t5, 8)["quant"], "Q8_0")
    case("文字編碼器跟著主體：主體 Q2 也至少配 Q4", R.sd_follow(t5, 2)["quant"], "Q4_K_M")
    combos = R.sd_resolve(FLUX)
    case("FLUX：三種主體量化各湊成一組四個檔", [len(c["parts"]) for c in combos], [4, 4, 4])
    case("缺一個元件的檔就湊不出", R.sd_resolve({**FLUX, "files": {**FLUX["files"], "diffusers/FLUX.1-vae": {}}}), [])
    spec = R.sd_spec(FLUX, combos[1])
    case("下載規格：代號含作者、只有英數連字號、帶量化", spec["id"], "leejet-flux-1-schnell-gguf-q4_k")
    case("代號：不同作者的同名 repo 不會撞在一起", R.sd_model_id("alice/foo", "Q4_K") != R.sd_model_id("bob/foo", "Q4_K"), True)
    long1, long2 = R.sd_model_id("a/" + "x" * 90 + "1", "Q8_0"), R.sd_model_id("a/" + "x" * 90 + "2", "Q8_0")
    case("代號：太長截到 64 字，後面接雜湊所以仍然不同", (len(long1) <= 64, long1 != long2, A.SAFE_ID_RX.fullmatch(long1) is not None), (True, True, True))
    case("下載規格：代理那邊檢查得過", A.sd_check_spec(spec)[1], None)
    # ---- 放不放得下
    cap = R.sd_capacity(ADA2)
    case("獨立顯卡：sd-cli 只用一張，快速層取最大那張扣底線", cap["fast"], 46.0)
    plans = [R.sd_plan(R.sd_capacity(AI395), "image", FLUX["defaults"], c) for c in combos]
    case("AI 395：三種都流暢，放 GPU 那一塊", [(p["level"], p["place"]) for p in plans], [("smooth", "全部放進 GPU 那一塊")] * 3)
    case("AI 395：建議 Q8（擴散模型 4～8 位元取最高）", R.sd_pick(plans)["quant"], "Q8_0")
    plans = [R.sd_plan(R.sd_capacity(JETSON16), "image", FLUX["defaults"], c) for c in combos]
    case("16 GB Jetson：只有 Q2 放得下，Q4／Q8 放不下", [p["level"] for p in plans], ["smooth", "no", "no"])
    case("16 GB Jetson：流暢的只有 Q2（低於 4 位元），退而求其次還是挑它", R.sd_pick(plans)["quant"], "Q2_K")
    plans = [R.sd_plan(R.sd_capacity(SMALLCARD), "image", FLUX["defaults"], c) for c in combos]
    case("8 GB 顯示卡：Q2 權重放系統記憶體輪流搬（能跑）；Q4 最大一個檔加計算緩衝就超過卡",
         [p["level"] for p in plans], ["ok", "no", "no"])
    case("8 GB 顯示卡：都不流暢挑能跑的最小一個", R.sd_pick(plans)["quant"], "Q2_K")
    # ---- 推薦結果：已下載、下載中
    lib = {"free_gib": 500, "models": [{"id": "leejet-flux-1-schnell-gguf-q4_k", "ready": True, "measured": {"secs": 12}, "missing": [],
                                        "parts": [{"role": p["role"], "repo": p["repo"], "path": p["path"]} for p in combos[1]["parts"]]}],
           "downloads": [{"id": "ab12cd34", "state": "running", "sd_model": "leejet-flux-1-schnell-gguf-q8_0", "done": 1, "total": 4}]}
    rec = R.recommend_sd(SPARK, lib, [FLUX])
    it = rec["items"][0]
    case("推薦：已下載的那個量化排第一個顯示", it["installed"], "flux1-schnell-q4_k.gguf")
    case("推薦：下載中的工作掛在這一列", it["job"]["id"], "ab12cd34")
    case("推薦：實測值帶到該量化", next(p for p in it["plans"] if p["ready"])["measured"], {"secs": 12})
    q8 = next(p for p in it["plans"] if p["quant"] == "Q8_0")
    case("推薦：已經有的共用檔（clip_l、VAE）不算進要下載的量", abs(q8["size_gib"] - q8["download_gib"] - (0.23 + 0.16)) < 0.06, True)
    tight = R.recommend_sd(SPARK, {**lib, "free_gib": q8["download_gib"] + 10.2}, [FLUX])["items"][0]
    case("推薦：空間只夠下載還沒有的檔時，下載鈕不會被擋", next(p for p in tight["plans"] if p["quant"] == "Q8_0")["fits_disk"], True)
    # ---- 清單欄位與中國來源
    flux_in = {k: FLUX[k] for k in ("repo", "title", "kind", "parts", "defaults")}
    case("清單欄位：FLUX 收", R.check_sd_fields(flux_in)[1], None)
    klein = {**flux_in, "repo": "leejet/FLUX.2-klein-4B-GGUF", "parts": [
        {"role": "diffusion", "repo": "leejet/FLUX.2-klein-4B-GGUF", "match": "flux-2-klein-4b-"},
        {"role": "llm", "repo": "unsloth/Qwen3-4B-GGUF", "match": "Qwen3-4B-"},
        {"role": "vae", "repo": "black-forest-labs/FLUX.2-dev", "path": "vae/diffusion_pytorch_model.safetensors"}]}
    kf, kerr = R.check_sd_fields(klein)
    case("清單欄位：文字編碼器是 Qwen 也收，標中國來源（放入所有模型，只標示）", (kerr, kf and kf["cn_origin"]), (None, True))
    krea = {**flux_in, "parts": flux_in["parts"][:1] + [
        {"role": "vae", "repo": "Comfy-Org/Wan_2.1_ComfyUI_repackaged", "path": "split_files/vae/wan_2.1_vae.safetensors"}]}
    case("清單欄位：Wan 的 VAE 也標中國來源", R.check_sd_fields(krea)[0]["cn_origin"], True)
    case("清單欄位：FLUX 不標中國來源", R.check_sd_fields(flux_in)[0]["cn_origin"], False)
    case("清單欄位：影片影格 4n+1（Wan）", (R.check_sd_defaults({"frames": 33, "frame_step": 4}, "video")[1],
                                       R.check_sd_defaults({"frames": 31, "frame_step": 4}, "video")[1] is not None), (None, True))
    case("清單欄位：H3 影格不限（引擎自己對齊 17k+5）", R.check_sd_defaults({"frames": 56, "frame_step": 1}, "video")[1], None)
    case("清單欄位：模型參數只收 名稱=值", (R.check_sd_defaults({"model_args": "qwen_image_zero_cond_t=true"}, "image")[1],
                                       R.check_sd_defaults({"model_args": "x=1; rm -rf /"}, "image")[1] is not None), (None, True))
    case("中國來源比對：swan、wander 不算 Wan", bool(R.SD_CN_RX.search("swan-lake wander")), False)
    two = {**flux_in, "parts": flux_in["parts"] + [{"role": "model", "repo": FLUX["repo"], "path": "x.gguf"}]}
    case("清單欄位：兩個主體不收", R.check_sd_fields(two)[1], "要有、而且只能有一個主體（完整模型或擴散模型）")
    bad = {**flux_in, "parts": [{"role": "diffusion", "repo": FLUX["repo"], "path": "../../etc/passwd.gguf"}]}
    case("清單欄位：檔名有 .. 不收", "要填" in (R.check_sd_fields(bad)[1] or ""), True)
    case("清單欄位：影片影格數要 8n+1", R.check_sd_defaults({"frames": 32}, "video")[1], "影格數 1～488、而且是 8 的倍數加 1（最長 20 秒）")
    # ---- 與代理同一份常數
    case("中國來源比對：主控台與代理同一條", R.SD_CN_RX.pattern, A.SD_CN_RX.pattern)
    case("計算緩衝、sd-cli 自用量：兩邊一致", (R.SD_COMPUTE, R.SD_RAM_SELF), (A.SD_COMPUTE, A.SD_RAM_SELF))
    case("元件種類與取樣方法：兩邊一致", (set(R.SD_ROLES), R.SD_SAMPLERS), (set(A.SD_ROLES), A.SD_SAMPLERS))
    # ---- 隨附的預設清單
    rows = json.load(open(os.path.join(HERE, "sd_catalog_default.json"), encoding="utf-8"))
    case("預設清單：每一筆都過得了欄位檢查",
         [r["repo"] for r in rows if R.check_sd_fields(r)[1]], [])
    case("預設清單：每一筆都湊得出至少一組完整的檔", [r["repo"] for r in rows if not R.sd_resolve(r)], [])
    case("預設清單：有畫圖也有影片", sorted({r["kind"] for r in rows}), ["image", "video"])
    lm = ["Z-Image Turbo", "Qwen-Image", "FLUX.1 schnell", "FLUX.2 klein 4B", "Qwen-Image-Edit 改圖", "Wan2.1 文生影片 1.3B",
          "Wan2.2 影片 5B", "LTX-2.3 有聲影片", "MiniMax-H3 有聲影片", "MiniMax-H3 多圖參考影片", "Wan2.2 圖生影片 A14B"]
    case("預設清單：常用的 11 顆都有", [t for t in lm if t not in {r["title"] for r in rows}], [])
    case("預設清單：代理端也收每一筆的預設參數", [r["repo"] for r in rows if not _agent_defaults_ok(r)], [])

    # ---- 代理：macOS／Windows 裝官方預編譯版（檔名照 master-1030 實際的 release）
    dg = {"digest": "sha256:" + "a" * 64, "browser_download_url": "https://x"}
    rels = [{"tag_name": "master-fbd42b6", "assets": []},
            {"tag_name": "master-1030-0a06712", "assets": [
                {"name": "sd-master-0a06712-bin-Darwin-macOS-26.6.2-arm64.zip", **dg},
                {"name": "sd-master-0a06712-bin-win-cuda12-x64.zip", **dg},
                {"name": "cudart-sd-bin-win-cu12-x64.zip", **dg},
                {"name": "sd-master-0a06712-bin-win-vulkan-x64.zip", "browser_download_url": "https://x"}]}]
    t, a, x = A.pick_release(rels, "macos-arm64", None, "sd")
    case("預編譯：macOS 的檔名帶系統版本也認得", (t, a["name"]), ("master-1030-0a06712", "sd-master-0a06712-bin-Darwin-macOS-26.6.2-arm64.zip"))
    t, a, x = A.pick_release(rels, "win-cuda12-x64", "cudart-sd-bin-win-cu12-x64.zip", "sd")
    case("預編譯：Windows CUDA 連執行階段一起", (a["name"], x["name"]), ("sd-master-0a06712-bin-win-cuda12-x64.zip", "cudart-sd-bin-win-cu12-x64.zip"))
    case("預編譯：官方沒公布 sha256 的檔不裝", A.pick_release(rels, "win-vulkan-x64", None, "sd")[0], None)

    # ---- llama.cpp 的 Windows CUDA：只定大版本，官方換小版本（13.4→13.5）照樣找得到（檔名照 b13065 實際的 release）
    lrels = [{"tag_name": "b13066", "assets": [{"name": "llama-b13066-bin-win-cuda-13.6-x64.zip", **dg}]},   # 沒附執行階段：跳過
             {"tag_name": "b13065", "assets": [{"name": n, **dg} for n in (
                 "llama-b13065-bin-win-cuda-12.4-x64.zip", "cudart-llama-bin-win-cuda-12.4-x64.zip",
                 "llama-b13065-bin-win-cuda-13.1-x64.zip", "cudart-llama-bin-win-cuda-13.1-x64.zip",
                 "llama-b13065-bin-win-cuda-13.5-x64.zip", "cudart-llama-bin-win-cuda-13.5-x64.zip")]}]
    t, a, x = A.pick_release(lrels, "win-cuda-13.x-x64", "cudart-llama-bin-win-cuda-13.x-x64.zip")
    case("預編譯：CUDA 13 挑小版本最大、有執行階段的那版", (t, a["name"], x["name"]),
         ("b13065", "llama-b13065-bin-win-cuda-13.5-x64.zip", "cudart-llama-bin-win-cuda-13.5-x64.zip"))
    t, a, x = A.pick_release(lrels, "win-cuda-12.x-x64", "cudart-llama-bin-win-cuda-12.x-x64.zip")
    case("預編譯：舊驅動挑 CUDA 12", (a["name"], x["name"]), ("llama-b13065-bin-win-cuda-12.4-x64.zip", "cudart-llama-bin-win-cuda-12.4-x64.zip"))
    case("預編譯：13 不會誤認 131 之類的檔名", A.pick_release(
        [{"tag_name": "b1", "assets": [{"name": "llama-b1-bin-win-cuda-131.0-x64.zip", **dg}]}], "win-cuda-13.x-x64", None)[0], None)

    # ---- 代理：規格檢查
    case("代理：絕對路徑不收", "檔名不合法" in (A.sd_check_spec({**spec, "parts": [{"role": "diffusion", "repo": "a/b", "path": "/etc/x.gguf"}]})[1] or ""), True)
    case("代理：完整模型與擴散模型同時給不收（-m 與 --diffusion-model 是兩種模式）",
         "只能有一個主體" in (A.sd_check_spec({**spec, "parts": [{"role": "diffusion", "repo": "a/b", "path": "x.gguf"},
                                                                {"role": "model", "repo": "a/b", "path": "y.gguf"}]})[1] or ""), True)
    case("代理：不是模型檔的副檔名不收", "檔名不合法" in (A.sd_check_spec({**spec, "parts": [{"role": "diffusion", "repo": "a/b", "path": "x.sh"}]})[1] or ""), True)
    case("代理：缺必填欄位的規格照樣擋（中國來源不再因來源被擋，只標示）",
         A.sd_download({**spec, "parts": []})[0], 400)
    # ---- 代理：准入（三種記憶體架構）
    m = {"kind": "image", "parts": [{"size": 6 * G}, {"size": 3 * G}, {"size": 1 * G}]}

    def hw(gpus):
        return {"gpu": {"gpus": gpus, "vram_total": sum(g["vram_total"] for g in gpus),
                        "vram_used": sum(g["vram_used"] for g in gpus)}}

    def reg(mm):
        return {"machine": {"id": "t", "memory_model": mm}, "slots": [], "profiles": {}, "measure": {}}

    A.has_nvidia = lambda: True                    # 不要在測試機上真的跑 nvidia-smi
    A.ram_pool = lambda: {"total_gib": 120.0, "free_gib": 30.0, "used_gib": 90.0}
    A.swap_pool = lambda: {"total_gib": 0.0, "used_gib": 0.0}
    need, _ = A.sd_need(m, 1024, 1024)
    case("產圖要多少：權重 10＋緩衝 1＋每百萬像素 2", need, round(10 + 1 + 2 * 1.048576, 1))
    v = A.sd_admit(m, 1024, 1024, reg=reg("unified_single"), hw=hw([]))
    case("DGX Spark 剩 30：要 13.1＋自用 2，剩約 15 高於底線 12，放行", (v["allow"], v["pools"]["unified"]["worst"]), (True, 14.9))
    case("  sd-cli 的上限＝剩餘扣底線與自用（它自己分配也不會越線）", v["plan"]["max_vram"], 16.0)
    A.ram_pool = lambda: {"total_gib": 120.0, "free_gib": 20.0, "used_gib": 100.0}
    v = A.sd_admit(m, 1024, 1024, reg=reg("unified_single"), hw=hw([]))
    case("DGX Spark 剩 20：會跌破 12 底線，擋下並講統一記憶體會拖死整台", (v["allow"], "把整台拖死" in v["reasons"][0]), (False, True))
    A.ram_pool = lambda: {"total_gib": 31.0, "free_gib": 16.0, "used_gib": 15.0}
    v = A.sd_admit(m, 1024, 1024, reg=reg("unified_split"),
                   hw=hw([{"id": "0", "vram_total": 96 * G, "vram_used": 30 * G}]))
    case("AI 395：GPU 那塊夠，但系統那塊只剩 16、底線 15，擋下", (v["allow"], "系統記憶體不足" in v["reasons"][0]), (False, True))
    A.ram_pool = lambda: {"total_gib": 64.0, "free_gib": 50.0, "used_gib": 14.0}
    v = A.sd_admit(m, 1024, 1024, reg=reg("discrete"),
                   hw=hw([{"id": "0", "vram_total": 8 * G, "vram_used": 0}, {"id": "1", "vram_total": 12 * G, "vram_used": 0}]))
    case("獨立顯卡：挑最空的卡；放不下全部時權重放系統記憶體", (v["allow"], v["plan"]["gpu"], v["plan"]["offload"]), (True, "1", True))
    v = A.sd_admit(m, 1024, 1024, reg=reg("discrete"), hw=hw([{"id": "0", "vram_total": 4 * G, "vram_used": 0}]))
    case("獨立顯卡：連最大一個檔都放不下就擋", v["allow"], False)
    real_pools = A.pools
    A.pools = lambda r, h: {**real_pools(r, h), "bindable": False}
    v = A.sd_admit(m, 1024, 1024, reg=reg("discrete"), hw=hw([{"id": "0", "vram_total": 24 * G, "vram_used": 0}]))
    case("Windows Vulkan 卡（不能綁卡）：照卡算額度，但不綁卡", (v["allow"], v["plan"]["gpu"]), (True, None))
    A.ram_pool = lambda: {"total_gib": 64.0, "free_gib": 50.0, "used_gib": 14.0}
    A.pools = lambda r, h: (lambda p: {**p, "unified": {**p["unified"], "gpu_limit_gib": 10.0}})(real_pools(r, h))
    v = A.sd_admit(m, 1024, 1024, reg=reg("unified_single"), hw=hw([]))
    case("Apple Silicon：超過 Metal 准 GPU 用的上限就擋，額度也不超過上限",
         (v["allow"], "GPU 能用的上限" in " ".join(v["reasons"]), v["plan"]["max_vram"]), (False, True, 10.0))
    A.pools = real_pools
    m2 = {**m, "measured": {"peak_gib": 20.0, "w": 1024, "h": 1024}}
    case("產過一次：改用實測的最高用量（比估算大時）", A.sd_need(m2, 1024, 1024)[0], 20.0)
    case("產過一次：尺寸更大照比例加上去", A.sd_need(m2, 2048, 1024)[0], round(20 + 2 * 1.048576, 1))
    tp = ('"(PDH-CSV 4.0)","\\\\H\\GPU Process Memory(pid_7_luid_0x0_0x1_phys_0)\\Shared Usage","\\\\H\\GPU Process Memory(pid_7_luid_0x0_0x1_phys_0)\\Dedicated Usage"\n'
          '"12/13/2026 16:11:51.165","1073741824.000000","536870912.000000"\nExiting, please wait...\n')
    case("Windows：sd-cli在GPU上用的專用加共用都算（內顯的模型多半在共用那塊）", A.parse_typeperf_sum(tp) / A.GIB, 1.5)
    case("  行程已結束、計數器讀不到：算 0", A.parse_typeperf_sum("Exiting, please wait...\n"), 0.0)
    # ---- sd-cli 參數
    mm = {"kind": "video", "parts": [{"role": "diffusion", "folder": "a", "file": "x.gguf"}, {"role": "llm", "folder": "b", "file": "g.gguf"}]}
    root = os.path.join(os.environ["HOME"], "sdroot")
    argv = A.sd_argv("/bin/sd-cli", mm, root, {"prompt": "a cat", "negative": "", "width": 768, "height": 512, "steps": 8, "cfg": 1.0,
                                               "sampler": "euler", "seed": 7, "frames": 33, "fps": 24}, "/o.webm",
                     {"offload": False, "max_vram": 20.5, "fa_off": True})
    case("影片：-M vid_gen、元件旗標、影格、上限、關 flash attention、大尺寸分塊解碼",
         [x in argv for x in ("vid_gen", "--diffusion-model", "--llm", "--video-frames", "--max-vram", "--vae-tiling")]
         + [argv[argv.index("--flash-attn") + 1]], [True] * 6 + ["off"])
    case("提示詞是一個獨立參數（不經過 shell）", argv[argv.index("-p") + 1], "a cat")
    # Qwen-Image-Edit：參考圖走 -r、model-args、flow-shift、看圖元件；Wan 2.2 A14B：高雜訊專家與它的參數
    ed = {"kind": "image", "parts": [{"role": "diffusion", "folder": "a", "file": "e.gguf"},
                                     {"role": "llm_vision", "folder": "b", "file": "mmproj.gguf"}]}
    pe = A.sd_check_defaults({"steps": 20, "cfg": 2.5, "flow_shift": 3, "model_args": "qwen_image_zero_cond_t=true",
                              "image": "ref", "needs_image": True}, "image")
    av = A.sd_argv("/bin/sd-cli", ed, root, {**pe, "prompt": "x", "negative": "", "seed": 1, "init": "/in.png", "strength": 0.7},
                   "/o.png", {"offload": False})
    case("改圖：參考圖走 -r（不是 -i、沒有 strength）、flow-shift、model-args、--llm_vision",
         ("-r" in av and "-i" not in av and "--strength" not in av, av[av.index("--flow-shift") + 1],
          av[av.index("--model-args") + 1], "--llm_vision" in av), (True, "3.0", "qwen_image_zero_cond_t=true", True))
    wa = {"kind": "video", "parts": [{"role": "diffusion", "folder": "a", "file": "low.gguf"},
                                     {"role": "high_noise", "folder": "a", "file": "high.gguf"}]}
    pw = A.sd_check_defaults({"width": 832, "height": 480, "steps": 10, "cfg": 3.5, "frames": 33, "fps": 16, "frame_step": 4,
                              "flow_shift": 3, "high_steps": 8, "high_cfg": 3.5, "needs_image": True}, "video")
    aw = A.sd_argv("/bin/sd-cli", wa, root, {**pw, "prompt": "x", "negative": "", "seed": 1, "init": "/in.png"}, "/o.webm", {"offload": False})
    case("Wan 2.2 A14B：高雜訊模型與它的步數，不帶 sd-cli 沒有的高雜訊引導強度與取樣方法；起始畫面走 -i",
         ("--high-noise-diffusion-model" in aw, aw[aw.index("--high-noise-steps") + 1], "--high-noise-cfg-scale" in aw,
          "--high-noise-sampling-method" in aw, "-i" in aw), (True, "8", False, False, True))
    case("影格 4n+1：31 格不收", "4 的倍數加 1" in _err(lambda: A.sd_check_defaults({"frames": 31, "frame_step": 4}, "video")), True)
    # ---- 進度
    log = ("|####| 196/196 -   1.13GB/s\r|==>  | 1/4 -   2.10s/it\r|====>| 3/4 -   1.64s/it\n"
           "[I] loading tensors completed\r|##| 504/776 - 2.12GB/s")
    case("進度：只認總數等於步數的那幾行", A.parse_sd_progress(log, 4), {"step": 3, "total": 4, "s_per_it": 1.64})
    case("進度：it/s 換成每步秒數", A.parse_sd_progress("| 2/20 - 4.00it/s", 20)["s_per_it"], 0.25)
    # ---- 刪除：共用的檔留著
    A.registry()
    sroot = A.sd_root()
    for f, size in (("shared/t5.gguf", 5), ("a/flux.gguf", 7), ("b/chroma.gguf", 9)):
        os.makedirs(os.path.dirname(os.path.join(sroot, f)), exist_ok=True)
        open(os.path.join(sroot, f), "wb").write(b"x" * size)
    part = lambda folder, file, size: {"role": "x", "repo": "a/b", "path": file, "folder": folder, "file": file, "size": size}  # noqa: E731
    A._sd_save({"flux": {"title": "f", "kind": "image", "parts": [part("a", "flux.gguf", 7), part("shared", "t5.gguf", 5)]},
                "chroma": {"title": "c", "kind": "image", "parts": [part("b", "chroma.gguf", 9), part("shared", "t5.gguf", 5)]}})
    case("已下載：檔案齊就是可以用", [x["ready"] for x in A.sd_models()], [True, True])
    code, out = A.sd_delete("flux")
    case("刪除：只刪獨用的，共用的 t5 留著", (code, out["removed"], os.path.exists(os.path.join(sroot, "shared/t5.gguf")),
                                    os.path.exists(os.path.join(sroot, "a"))), (200, ["flux.gguf"], True, False))
    # ---- 看門狗：產的時候系統記憶體跌破底線就中止
    A.SD_JOBS_FILE = os.path.join(os.environ["HOME"], "jobs.json")
    A._GEN["jobs"] = []
    os.makedirs(A.GEN_DIR, exist_ok=True)
    slow = [sys.executable, "-c", "import time,sys\nfor i in range(1,5):\n print(f'| {i}/4 - 1.00s/it', flush=True); time.sleep(0.6)\n"
            f"open({os.path.join(A.GEN_DIR, 'w1.png')!r},'wb').write(b'png')"]
    j = {"id": "aaaa0001", "model": "chroma", "kind": "image", "steps": 4, "width": 512, "height": 512, "out": "w1.png",
         "state": "running", "phase": "載入模型中", "_cancel": False}
    A._GEN["jobs"].append(j)
    A._gen_sample = lambda: (20.0, {"0": 1.0})
    A._gen_run(j, slow, {}, "unified_single", {"ram": 12})
    case("正常產完：狀態完成、進度讀到 4/4", (j["state"], j.get("step")), ("done", 4))
    j2 = {**j, "id": "aaaa0002", "out": "w2.png", "state": "running"}
    A._GEN["jobs"].append(j2)
    A._gen_sample = lambda: (5.0, {})
    t0 = time.time()
    A._gen_run(j2, slow, {}, "unified_single", {"ram": 12})
    case("系統記憶體只剩 5（底線 12）：中止、講清楚原因，不等它跑完",
         (j2["state"], "已中止" in (j2["error"] or ""), time.time() - t0 < 2.5), ("failed", True, True))

    j3 = {**j, "id": "aaaa0003", "out": "w3.png", "state": "running"}
    A._GEN["jobs"].append(j3)
    A._gen_run(j3, ["/nonexistent/sd-cli"], {}, "unified_single", {"ram": 12})
    case("sd-cli 啟動不了：這件標失敗，不會一直卡在產生中擋住後面", (j3["state"], "啟動失敗" in j3["error"]), ("failed", True))

    # ---- 產出紀錄存在磁碟：代理重啟（記憶體裡的清單清空）後照樣讀得回來，件數與狀態不變
    j4 = {**j, "id": "aaaa0004", "out": "w4.png", "state": "running"}
    A._GEN["jobs"].append(j4)
    A._sd_jobs_save()
    before = [(x["id"], x["state"]) for x in A._GEN["jobs"]]
    A._GEN["jobs"] = None
    after = [(x["id"], x["state"]) for x in A.sd_jobs_list()]
    case("代理重啟後產出紀錄件數不變、完成的仍是完成", (len(after), [s for i, s in after if i == "aaaa0001"]), (len(before), ["done"]))
    case("  重啟時還在產的那件標成中斷，不會永遠卡在產生中", [s for i, s in after if i == "aaaa0004"], ["interrupted"])

    sysd, which, sok = A.SYSTEMD, A.shutil.which, A._scope_ok
    A.SYSTEMD, A.shutil.which, A._scope_ok = True, lambda x: None if x.startswith("/nonexistent") else "/usr/bin/" + x, lambda: True
    case("systemd 底下：編譯與產圖開在自己的 scope，不吃代理服務的 256M 上限",
         A.own_scope(["sd-cli", "-m", "x"])[:5] + A.own_scope(["sd-cli", "-m", "x"])[-3:],
         ["systemd-run", "--user", "--scope", "--quiet", "--collect", "sd-cli", "-m", "x"])
    case("執行檔不在：不包 systemd-run，讓啟動當場失敗", A.own_scope(["/nonexistent/sd-cli"]), ["/nonexistent/sd-cli"])
    A._scope_ok = lambda: False
    case("連不上使用者的 systemd：照原樣執行", A.own_scope(["sd-cli"]), ["sd-cli"])
    A._scope_ok = lambda: True
    A.SYSTEMD = False
    case("沒有 systemd（macOS、Windows、自己看管）：照原樣執行", A.own_scope(["sd-cli"]), ["sd-cli"])
    A.SYSTEMD, A.shutil.which, A._scope_ok = sysd, which, sok

    print("\n全部通過" if OK else "\n有項目失敗")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
