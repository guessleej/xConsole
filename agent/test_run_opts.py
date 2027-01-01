#!/usr/bin/env python3
"""執行頁的模型選項與啟動失敗處理：
  1. 長上下文：混合架構只有一部分的層有KV快取，照檔頭算，不把每一層都算進去
  2. 看圖元件開關、檔案映射、同時處理幾個請求，以及它們帶進啟動命令與記憶體試算的結果
  3. 獨立的MTP草稿檔自動配對主模型；架構不同、名稱對不上、或主模型自己已經帶了就不配
  4. LoRA不當成模型；Qwen4只有主檔時認得出缺的是共用對照檔，能從電腦裡現有的檔案補
  5. 啟動失敗的原因講人話，該給哪幾個修復動作；一次重設一顆或全部模型的啟動設定
  6. 加速方式由人指定：裝哪一版、挑哪一支執行檔、礦卡強制CUDA
  7. 固定清單比模型需要的版本舊時改抓官方最新版；加速站壞掉時改直接連
  8. 監測：Windows與Linux的AMD／Intel使用率、進行中的對話數；沒有人管的引擎行程
跑法：python3 test_run_opts.py（不連外、不碰真的llama-server）
"""
import io
import json
import os
import struct
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["XCONSOLE_HOME"] = tempfile.mkdtemp(prefix="xc-opts-")
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "console")]
import xconsole_agent as A  # noqa: E402
import recommend as R  # noqa: E402

GIB = A.GIB
P = os.path.abspath              # 代理存的是絕對路徑，Windows上會帶磁碟代號
OK = True
HELP = ("-fa,   --flash-attn [on|off|auto]\n--spec-type TYPE  none, draft-mtp, ngram-mod\n-md,   --model-draft FNAME\n--load-mode MODE")


def case(name, good, detail=""):
    global OK
    OK &= bool(good)
    print(f"[{'通過' if good else '失敗'}] {name}" + (f"（{detail}）" if detail != "" and not good else ""))


def eq(name, got, want):
    case(name, got == want, f"得到 {got}，預期 {want}")


class swap:
    """暫時換掉代理裡的幾個函式，離開時還原。"""
    def __init__(self, **kw):
        self.kw = kw

    def __enter__(self):
        self.old = {k: getattr(A, k) for k in self.kw}
        for k, v in self.kw.items():
            setattr(A, k, v)

    def __exit__(self, *_):
        for k, v in self.old.items():
            setattr(A, k, v)


def gguf(path, kv, tensors=(), size=0):
    """寫一個只有檔頭的GGUF；size把檔案撐到指定大小（稀疏檔，不占硬碟）。"""
    def text(s):
        return struct.pack("<Q", len(s.encode())) + s.encode()

    def val(v):
        if isinstance(v, bool):
            return 7, struct.pack("<?", v)
        if isinstance(v, int):
            return 4, struct.pack("<I", v)
        if isinstance(v, list):
            t, _ = val(v[0])
            return 9, struct.pack("<IQ", t, len(v)) + b"".join(val(x)[1] for x in v)
        return 8, text(v)
    b = b"GGUF" + struct.pack("<IQQ", 3, len(tensors), len(kv))
    for k, v in kv.items():
        t, raw = val(v)
        b += text(k) + struct.pack("<I", t) + raw
    for i, n in enumerate(tensors):
        b += text(n) + struct.pack("<IQIQ", 1, 8, 0, i * 32)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(b + b"\0" * 64)
        if size:
            fh.truncate(size)
    return path


def qwen4(**more):
    rec = [(i + 1) % 4 != 0 for i in range(40)] + [False]
    return {"general.architecture": "qwen4exp", "general.type": "model", "general.name": "Qwen4-35B-A3B", "qwen4exp.block_count": 41,
            "qwen4exp.context_length": 1048576, "qwen4exp.embedding_length": 2048, "qwen4exp.attention.head_count": 16,
            "qwen4exp.attention.head_count_kv": 2, "qwen4exp.attention.key_length": 256, "qwen4exp.attention.value_length": 256,
            "qwen4exp.attention.recurrent_layers": rec, "qwen4exp.nextn_predict_layers": 1, **more}


def scan(folder):
    models, problems = [], []
    A._scan_folder(folder, os.path.basename(folder), "", models, problems)
    return models, problems


def kv_layers():
    p = A.gguf_profile(qwen4())
    eq("Qwen4：41層只有11層有KV快取", p["kv_full_bpt"], 11 * 2 * (256 + 256) * 2)
    case("  1M上下文的KV約22 GiB，不是82 GiB", 21 < A.llama_kv_gib(p, 1048576) < 23, A.llama_kv_gib(p, 1048576))
    d = qwen4()
    del d["qwen4exp.attention.recurrent_layers"]
    d["qwen4exp.full_attention_interval"] = 4
    eq("沒寫逐層清單、只寫「每4層一層」：一樣只算四分之一", A.gguf_profile(d)["kv_full_bpt"], 10 * 2 * 512 * 2)
    plain = {"general.architecture": "llama", "llama.block_count": 4, "llama.embedding_length": 64, "llama.attention.head_count": 2}
    eq("一般模型每一層都算", A.gguf_profile(plain)["kv_full_bpt"], 4 * 2 * (32 + 32) * 2)
    eq("執行頁的長度選項到1M，主控台與代理一致", (A.RUN_CTX[-1], A.RUN_CTX), (1048576, R.RUN_CTX))


def options():
    raw = {"exe": "/o/llama-server", "model": "/m/a.gguf", "mmproj": "/m/mmproj.gguf", "port": 8090, "alias": "a", "ctx": 8192, "parallel": 3, "ngl": 999}
    with swap(_llama_help=lambda exe: HELP, no_mmap_args=lambda exe: ["--load-mode", "none"]):
        def argv(**kw):
            return A.llama_argv({**raw, **kw}, {"machine": {}})
        case("看圖預設開：帶 --mmproj", "--mmproj" in argv())
        case("關掉看圖：不帶 --mmproj", "--mmproj" not in argv(vision=False))
        a = argv()
        eq("同時處理3個請求：上下文乘3，每個請求都有完整長度", (a[a.index("-c") + 1], a[a.index("-np") + 1]), ("24576", "3"))
        case("預設把權重讀進記憶體（不用檔案映射）", "--load-mode" in argv())
        case("改用檔案映射：不帶關掉映射的參數", "--load-mode" not in argv(mmap=True))
        a = argv(spec="mtp", mtp_file="/m/mtp-a.gguf")
        eq("獨立的MTP草稿檔：用 -md 帶上", a[a.index("-md") + 1] if "-md" in a else None, "/m/mtp-a.gguf")
        case("推測解碼關著就不帶草稿檔", "-md" not in argv(mtp_file="/m/mtp-a.gguf"))
        case("兼容模式關掉推測解碼時也不帶草稿檔", "-md" not in argv(spec="mtp", mtp_file="/m/mtp-a.gguf", safe_level=1))
    eq("關看圖後不算看圖元件的記憶體", A.extra_gib({"mmproj_gib": 1.2}, A.effective_perf({"vision": False})), 0.0)
    eq("用獨立草稿檔時把它的大小也算進去", A.extra_gib({"mmproj_gib": 1.0, "mtp_gib": 1.5}, A.effective_perf({"spec": "mtp"})), 2.5)
    for bad in (0, 17, "x", True, 1.5):
        case(f"同時處理的請求數不合理（{bad!r}）：擋下", A.check_run_opts(parallel=bad) is not None)
    eq("1～16都可以", [A.check_run_opts(parallel=x) for x in (1, 16, None)], [None] * 3)
    case("看圖、檔案映射只收開或關", A.check_run_opts(vision="no") and A.check_run_opts(mmap=1) and not A.check_run_opts(vision=False, mmap=True))


def pairing():
    root = tempfile.mkdtemp()
    d = os.path.join(root, "a")
    base = {k: v for k, v in qwen4().items()}
    gguf(os.path.join(d, "Qwen4-35B-A3B-Q4_K_M.gguf"), base, ["blk.0.attn_q.weight"])
    m = scan(d)[0][0]
    eq("檔頭寫有MTP、但檔案裡沒有那幾層，也沒有草稿檔：不能用MTP", (m["mtp"], m.get("mtp_file")), (False, None))
    side = gguf(os.path.join(d, "MTP", "mtp-Qwen4-35B-A3B-Q4_K.gguf"), base, ["blk.40.nextn.eh_proj.weight"])
    A._META_CACHE.clear()
    m = scan(d)[0][0]
    eq("同資料夾的MTP子資料夾有草稿檔：自動配對", (m["mtp"], m["mtp_file"]), (True, side))
    gguf(os.path.join(d, "Qwen4-35B-A3B-Q4_K_M.gguf"), base, ["blk.0.attn_q.weight", "blk.40.nextn.eh_proj.weight"])
    A._META_CACHE.clear()
    eq("主模型自己已經帶MTP：不用另外的草稿檔", (lambda x: (x["mtp"], x.get("mtp_file")))(scan(d)[0][0]), (True, None))
    d2 = os.path.join(root, "b")
    gguf(os.path.join(d2, "Other-7B-Q4_K_M.gguf"), {"general.architecture": "llama", "llama.block_count": 2}, ["blk.0.attn_q.weight"])
    gguf(os.path.join(d2, "mtp-Qwen4-35B-A3B-Q4_K.gguf"), base, ["blk.40.nextn.eh_proj.weight"])
    eq("架構不同的草稿檔不配", scan(d2)[0][0].get("mtp_file"), None)
    d3 = os.path.join(root, "c")
    gguf(os.path.join(d3, "Qwen4-35B-A3B-Q4_K_M.gguf"), base, ["blk.0.attn_q.weight"])
    gguf(os.path.join(d3, "Swift-Qwen4-Mini-Q4_K_M.gguf"), base, ["blk.0.attn_q.weight"])
    gguf(os.path.join(d3, "mtp-Qwen4-35B-A3B-Q4_K.gguf"), base, ["blk.40.nextn.eh_proj.weight"])
    got = {m["id"].rsplit("/", 1)[-1]: bool(m.get("mtp_file")) for m in scan(d3)[0]}
    eq("一個資料夾放好幾顆：只配名稱對得上的那顆", got, {"Qwen4-35B-A3B-Q4_K_M": True, "Swift-Qwen4-Mini-Q4_K_M": False})


def lora_and_ple():
    root = A.gguf_root()
    d = os.path.join(root, "me--Lora")
    gguf(os.path.join(d, "My-LoRA.gguf"), {"general.architecture": "qwen4exp", "general.type": "adapter", "adapter.type": "lora"}, ["output.weight.lora_a"])
    models, problems = scan(d)
    eq("LoRA不出現在可以啟動的模型裡", models, [])
    case("  講清楚這是什麼、要怎麼用", problems and problems[0]["code"] == "lora" and "主模型" in problems[0]["missing"], problems)

    d = os.path.join(root, "me--Fine")
    gguf(os.path.join(d, "Fine-Q4_K_M-00001-of-00002.gguf"), {**qwen4(), "split.no": 0, "split.count": 2, "split.tensors.count": 2}, ["blk.0.attn_q.weight"])
    _, problems = scan(d)
    eq("Qwen4微調版只有主檔：認得出缺的是共用對照檔", problems[0].get("code"), "qwen4_table")
    d4 = os.path.join(root, "me--Half")
    gguf(os.path.join(d4, "Half-Q4_K_M-00001-of-00002.gguf"), {**qwen4(), "split.count": 2, "split.tensors.count": 400}, ["blk.0.attn_q.weight"])
    eq("缺的不只對照檔（張量數對不上）：還是一般的分片不齊", scan(d4)[1][0].get("code"), None)

    mid = problems[0]["name"]
    eq("沒有這顆：404", A.fix_qwen4_table("x/y")[0], 404)
    other = os.path.join(root, "me--Full", "Full-Q4-00002-of-00002.gguf")
    gguf(other, {"split.no": 1, "split.count": 2, "split.tensors.count": 2}, ["per_layer_token_embd.weight"], A.QWEN4_TABLE["size"])
    code, out = A.fix_qwen4_table(mid)
    want = os.path.join(d, "Fine-Q4_K_M-00002-of-00002.gguf")
    eq("電腦裡已經有同一份對照檔：直接共用，不下載", (code, out.get("reused"), os.path.exists(want)), (200, True, True))
    case("  不多占硬碟（同一份檔案）", os.stat(want).st_ino == os.stat(other).st_ino)
    os.remove(want)
    os.remove(other)
    with swap(_download_job=lambda jid, dest: None, disk_free=lambda p: (500.0, 900.0)):
        code, out = A.fix_qwen4_table(mid)
        j = A._DL.get(out.get("id")) or {}
        eq("電腦裡沒有：從固定版本下載，存成這顆要的檔名", (code, j["files"][0][1], j["files"][0][3], j["sha256"]),
           (200, A.QWEN4_TABLE["path"], "Fine-Q4_K_M-00002-of-00002.gguf", A.QWEN4_TABLE["sha256"]))
        eq("已經有下載在跑：409", A.fix_qwen4_table(mid)[0], 409)
        A._DL.clear()
    with swap(disk_free=lambda p: (5.0, 900.0)):
        code, out = A.fix_qwen4_table(mid)
        case("硬碟不夠：擋下並講要多少", code == 400 and "GiB" in out["error"], out)


def failures():
    def r(text, **kw):
        return A.launch_reason(text, **kw)
    got = r("E llama_model_load: error loading model architecture: unknown model architecture: 'foo9'", build=13067)
    case("引擎不認得這顆的架構：講出架構名與現在的版本", "foo9" in got["text"] and "13067" in got["text"] and "update_engine" in got["fix"], got)
    eq("顯示記憶體不夠", r("E ggml_backend_cuda_buffer_type_alloc_buffer: failed to allocate CUDA0 buffer of size 9")["code"], "vram")
    eq("埠被占用", r("E srv start: couldn't bind HTTP server socket, hostname: 127.0.0.1, port: 8090")["code"], "port")
    eq("檔案不完整", r("E gguf_init_from_file: tensor 'blk.3' data is not within the file bounds, model is corrupted or incomplete")["code"], "file")
    got = r("error: invalid argument: --foo")
    case("啟動引數不認得：可以重設參數，也可以更新引擎", got["code"] == "args" and got["fix"] == ["reset_params", "update_engine"], got)
    eq("看不出來：不亂猜", r("hello")["code"], "unknown")
    case("改過參數的模型失敗：一律給「恢復預設參數」", "reset_params" in r("hello", customized=True)["fix"])
    case("沒改過就不給", "reset_params" not in r("hello")["fix"])
    got = r("x\n[xConsole] 被Windows的「智慧型應用程式控制」擋下：它只讓有數位簽章的程式執行")
    case("被Windows擋下：講是誰擋的", got["code"] == "blocked" and "Windows" in got["text"], got)

    with A.REG_LOCK:
        reg = A.registry()
        reg["llama_perf"] = {P("/m/a"): {"kv": "q4_0"}, P("/m/b"): {"fa": "off"}}
        reg["llama_custom_args"] = {P("/m/a"): ["-t", "4"]}
        reg["llama_safe_levels"] = {P("/m/b"): 3}
        A.save_json(A.REGISTRY, reg)
    eq("重設不存在的模型：404", A.reset_params("no/such")[0], 404)
    with swap(scan_gguf=lambda reg=None: (A.gguf_root(), [{"id": "x/a", "path": P("/m/a")}, {"id": "x/b", "path": P("/m/b")}], [])):
        eq("重設一顆", A.reset_params("x/a")[0], 200)
        reg = A.registry()
        eq("  只清這一顆", (reg["llama_perf"], reg["llama_custom_args"], reg["llama_safe_levels"]), ({P("/m/b"): {"fa": "off"}}, {}, {P("/m/b"): 3}))
        case("  下次啟動不沿用上次的上下文與請求數", P("/m/a") in reg["llama_fresh"])
        code, out = A.reset_params("", every=True)
        reg = A.registry()
        eq("一次重設全部，回報幾顆", (code, out["count"], reg["llama_perf"], reg["llama_safe_levels"]), (200, 1, {}, {}))


def accel():
    nv = [{"id": "0", "name": "NVIDIA P106-090", "vram_total": 6 * GIB, "vram_used": 0}]

    def pick(**kw):
        with A.REG_LOCK:
            reg = A.registry()
            reg["machine"]["accel"] = kw.pop("accel", None)
            A.save_json(A.REGISTRY, reg)
        with swap(OS="windows", platform_machine=lambda: "amd64", sh=lambda *a, **k: (0, kw.get("drv", "591.10"), ""),
                  probe_nvidia=lambda: kw.get("nv", nv), probe_win_adapters=lambda: None, cpu_preferred=lambda: None):
            return [v for v, _, _ in A.prebuilt_chain("llama")]
    eq("自動：NVIDIA先試CUDA，再退Vulkan、CPU", pick(), ["win-cuda-13.x-x64", "win-cuda-12.x-x64", "win-vulkan-x64", "win-cpu-x64"])
    eq("指定Vulkan：只裝Vulkan版", pick(accel="vulkan"), ["win-vulkan-x64"])
    eq("指定CUDA：不會退回別種", pick(accel="cuda"), ["win-cuda-13.x-x64", "win-cuda-12.x-x64"])
    eq("礦卡偵測不到也能強制CUDA，驅動版本不明用相容性較好的CUDA 12", pick(accel="cuda", nv=None, drv=""), ["win-cuda-12.x-x64"])
    eq("亂填的加速方式：400", A.set_accel("metal9")[0], 400)
    with swap(OS="windows"):
        eq("指定只用CPU：整台照只用CPU算", (A.set_accel("cpu")[0], A.registry()["machine"]["gpu_override"]), (200, "cpu"))
        eq("改回自動：同時取消只用CPU", (A.set_accel("auto")[0], A.registry()["machine"].get("gpu_override"), A.registry()["machine"].get("accel")), (200, None, None))
    libs = {"/h/cuda/llama-server": "CUDA", "/h/vk/llama-server": "Vulkan"}
    with swap(llama_globs=lambda: list(libs), exe_version=lambda p: (0, "version: 9000 (x)", ""), llama_build_no=lambda p, t: 9000 if "vk" in p else 9100,
              llama_backend=lambda p: libs[p], cpu_preferred=lambda: None):
        eq("兩版都裝了：自動挑版本最新的", A.llama_server_exe({"machine": {}}), "/h/cuda/llama-server")
        eq("  指定Vulkan就用Vulkan那一支", A.llama_server_exe({"machine": {"accel": "vulkan"}}), "/h/vk/llama-server")
    with swap(OS="darwin", platform_machine=lambda: "x86_64", gpu_override=lambda: {"name": "AMD Radeon Pro 5500M", "vendor": "amd", "vram_gib": 8}):
        eq("Intel Mac指定了顯示卡：官方版沒有顯示卡加速，改在這台編", A.prebuilt_chain("llama"), None)
        with swap(shutil=type("S", (), {"which": staticmethod(lambda x: "/usr/bin/" + x)})):
            p = A.build_prereqs("llama")
        eq("  編成Metal版", (p["backend"], "-DGGML_METAL=ON" in p["flags"]), ("metal", True))
    with swap(OS="darwin", platform_machine=lambda: "x86_64", gpu_override=lambda: None):
        eq("  沒指定就照舊裝官方CPU版", A.prebuilt_chain("llama")[0][0], "macos-x64")
    eq("Intel Mac讀得到有哪些顯示卡可以選", A.parse_mac_displays(json.dumps({"SPDisplaysDataType": [
        {"sppci_model": "Intel UHD Graphics 630", "spdisplays_vram_shared": "1536 MB", "sppci_vendor": "Intel"},
        {"sppci_model": "AMD Radeon Pro 5500M", "spdisplays_vram": "8 GB", "sppci_vendor": "sppci_vendor_amd"}]})),
       [{"name": "Intel UHD Graphics 630", "vendor": "intel", "vram_gib": 1.5}, {"name": "AMD Radeon Pro 5500M", "vendor": "amd", "vram_gib": 8.0}])


def newer():
    pins = {"llama": {"tag": "b100", "mirror": "engines-x", "variants": {"win-cpu-x64": {"main": {"name": "llama-b100-bin-win-cpu-x64.zip", "size": 1, "sha256": "0" * 64}}}}}
    rel = [{"tag_name": "b200", "assets": [{"name": "llama-b200-bin-win-cpu-x64.zip", "size": 1, "digest": "sha256:" + "1" * 64, "browser_download_url": "u"}]}]
    with swap(prebuilt_chain=lambda kind="llama": [("win-cpu-x64", None, "只用 CPU")], engine_pins=lambda: (pins, "online"), _gh_json=lambda p: rel):
        eq("平常裝驗證過的固定版本", A.resolve_prebuilt("llama")[1]["tag"], "b100")
        eq("模型需要更新的版本、固定清單還沒跟上：改抓官方最新版", A.resolve_prebuilt("llama", min_build=150)[1]["tag"], "b200")
        eq("固定清單已經夠新：照用固定的", A.resolve_prebuilt("llama", min_build=90)[1]["tag"], "b100")
    with swap(prebuilt_chain=lambda kind="llama": [("win-cpu-x64", None, "只用 CPU")], engine_pins=lambda: (pins, "online"),
              _gh_json=lambda p: (_ for _ in ()).throw(OSError("斷線"))):
        code, out = A.resolve_prebuilt("llama", min_build=150)
        case("要新版又連不到官方：講清楚，不拿舊版充數", code == 502 and "150" in out["error"], (code, out))
    reg = {"machine": {"github_proxy": "https://mirror.example/"}}
    hit = []

    def urlopen(req, timeout=0):
        hit.append(req.full_url)
        if "mirror.example" in req.full_url:
            raise OSError("加速站壞了")
        r = io.BytesIO(b"ok")
        r.status, r.headers = 200, {}
        return r
    d = tempfile.mkdtemp()
    real = A.urllib.request.urlopen
    A.urllib.request.urlopen = urlopen
    try:
        with swap(registry=lambda: reg):
            A.fetch_asset({"name": "a.zip", "size": 2, "digest": "sha256:" + A.hashlib.sha256(b"ok").hexdigest(), "browser_download_url": "https://github.com/x/a.zip"},
                          os.path.join(d, "a.zip"), 0, 1, lambda s: None)
    finally:
        A.urllib.request.urlopen = real
    eq("加速站下載不到：改直接連GitHub", hit, ["https://mirror.example/https://github.com/x/a.zip", "https://github.com/x/a.zip"])


def monitor():
    out = ('"(PDH-CSV 4.0)","\\\\PC\\GPU Engine(pid_1_luid_0x0_0xA_phys_0_eng_0_engtype_3D)\\Utilization Percentage",'
           '"\\\\PC\\GPU Engine(pid_2_luid_0x0_0xA_phys_0_eng_0_engtype_3D)\\Utilization Percentage",'
           '"\\\\PC\\GPU Engine(pid_1_luid_0x0_0xA_phys_0_eng_5_engtype_Compute)\\Utilization Percentage"\r\n'
           '"01/02/2027 10:00:00.000","20.5","30.0","77.0"\r\n')
    eq("Windows：同一個引擎的各行程相加，再取最忙的引擎", A.parse_gpu_engine(out), 77.0)
    eq("  讀不到回None，不寫0", A.parse_gpu_engine("錯誤"), None)
    eq("  加總超過100就是100", A.parse_gpu_engine(out.replace("20.5", "90.0")), 100.0)
    a = {"k": {"render": (1_000_000_000, 1)}}
    b = {"k": {"render": (1_500_000_000, 1)}}
    eq("Linux Intel：兩次讀到的忙碌時間相減", A.fdinfo_pct(a, b, 1.0), 50.0)
    eq("  同一種引擎有兩個：除以個數", A.fdinfo_pct(a, {"k": {"render": (1_500_000_000, 2)}}, 1.0), 25.0)
    eq("  還沒有前一筆：None", A.fdinfo_pct({}, b, 1.0), None)
    eq("  讀得懂i915的格式", A.parse_fdinfo("drm-driver:\ti915\ndrm-client-id:\t7\ndrm-pdev:\t0000:00:02.0\ndrm-engine-render:\t500 ns\ndrm-engine-capacity-video:\t2\n"),
       ("0000:00:02.0", "7", {"render": (500, 1)}))
    with swap(_http_json=lambda url, key=None, timeout=0: (200, [{"is_processing": True}, {"is_processing": False}, {"is_processing": True}], "")):
        eq("進行中的對話：數正在處理的請求", A.llama_active(8090, "k"), {"busy": 2, "slots": 3})
    with swap(_http_json=lambda url, key=None, timeout=0: (501, {"error": 1}, "")):
        eq("  引擎不回報就不顯示", A.llama_active(8090, "k"), None)

    procs = [(10, "/h/llama.cpp-b1/llama-server"), (11, "/h/llama.cpp-b1/llama-server"), (12, "/usr/local/bin/llama-server"), (13, "/h/llama.cpp-b1/sd-cli")]
    with swap(process_exes=lambda: procs, llama_globs=lambda: ["/h/llama.cpp-b1/llama-server"], unit_pids=lambda reg=None: {10},
              proc_rss_gib=lambda p: 1.5, HOME="/h"):
        eq("殘留的引擎：自己裝的引擎、又不屬於任何欄位", [x["pid"] for x in A.leftover_engines()], [11])
        killed = []
        with swap(kill_tree=killed.append):
            eq("  別人的行程不能結束", (A.stop_leftover(12)[0], killed), (404, []))
            eq("  欄位正在用的不能結束", (A.stop_leftover(10)[0], killed), (404, []))
            eq("  殘留的可以結束", (A.stop_leftover(11)[0], killed), (200, [11]))
    eq("這次啟動有沒有漏掉顯示卡", [A.gpu_missed(a, True, 999, "CUDA") for a in ({"gpu_layers": 0}, {"gpu_layers": 20}, {"gpu_layers": None, "no_gpu": True}, {"gpu_layers": None})],
       [True, False, True, False])
    case("  本來就只用CPU的不算漏掉", not A.gpu_missed({"gpu_layers": 0}, True, 0, "CUDA") and not A.gpu_missed({"gpu_layers": 0}, True, 999, A.CPU_BACKEND))

    real = A.registry()
    with A.REG_LOCK:
        real["slots"] = [{"id": "s1", "kind": "llama", "model": "a", "config": os.path.join(A.STATE_DIR, "s1.json")}]
        A.save_json(A.REGISTRY, real)
    for spec, tps in ((None, 40.0), ("mtp", 60.0)):
        A.save_json(os.path.join(A.STATE_DIR, "s1.json"), {"engine": "llama", "model": P("/m/zz.gguf"), "spec": spec})
        A._SPEED_SEEN[("s1", P("/m/zz.gguf"))] = 1
        A._SPEED_LAST.clear()
        A.record_speed("s1", tps, 100)
    eq("推測解碼開與關各記各的實測速度", A.registry()["speed"][P("/m/zz.gguf")]["by_spec"], {"off": 40.0, "mtp": 60.0})


if __name__ == "__main__":
    for t in (kv_layers, options, pairing, lora_and_ple, failures, accel, newer, monitor):
        print(f"---- {t.__name__}")
        try:
            t()
        except Exception as ex:  # noqa: BLE001
            case(f"{t.__name__} 執行到一半出錯", False, repr(ex))
    print("\n全部通過" if OK else "\n有項目失敗")
    sys.exit(0 if OK else 1)
