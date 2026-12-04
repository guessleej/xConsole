#!/usr/bin/env python3
"""執行頁效能選項、崩潰處理、監測細項、概覽與模型細項的代理端自我檢查（LocModel 3.6.2比對第4批）：
  1. KV快取精度：每token位元組的倍數、准入試算跟著變、跟主控台推薦同一組係數
  2. Flash Attention、KV、推測解碼的參數帶進啟動命令（新舊版llama.cpp寫法、自訂引數優先、引擎不支援就不帶）
  3. 兼容模式：顯示卡計算出錯一級一級往下退、記住哪一級、每一級關掉的東西、整機只用CPU
  4. 崩潰看守：分辨意外退出與主控台自己啟停、自動重啟開關、10分鐘3次就停、服務檔的Restart=
  5. 啟動失敗的一鍵修復、載入後比對實際放進顯示卡的層數、載入偏慢的原因
  6. 推理引擎與顯示卡配不配（Blackwell要CUDA 12.8以上、NVIDIA卡裝Vulkan版、有顯示卡卻裝CPU版）
  7. 監測：每個模型的CPU使用率、讀不到使用率的原因
  8. 模型：下載速度與剩餘時間、剛匯入、專家數與MTP
跑法：python3 test_run_perf.py（不連外、不碰真的llama-server）
"""
import os
import struct
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ["XCONSOLE_HOME"] = tempfile.mkdtemp(prefix="xc-perf-")
sys.path[:0] = [HERE, os.path.join(os.path.dirname(HERE), "console")]
import xconsole_agent as A  # noqa: E402
import recommend as R  # noqa: E402

GIB = A.GIB
OK = True


def case(name, good, detail=""):
    global OK
    OK &= bool(good)
    print(f"[{'通過' if good else '失敗'}] {name}" + (f"（{detail}）" if detail != "" and not good else ""))


def eq(name, got, want):
    case(name, got == want, f"得到 {got}，預期 {want}")


NEW_HELP = ("-fa,   --flash-attn [on|off|auto]  set Flash Attention use\n--spec-type TYPE  none, draft-mtp, ngram-mod\n"
            "-dev, --device <dev1,dev2,..>  comma-separated list of devices\n--load-mode MODE")
OLD_HELP = "-fa,   --flash-attn   enable Flash Attention (default: disabled)\n--no-mmap"
RAW = {"exe": "/opt/llama/llama-server", "model": "/m/a/model.gguf", "mmproj": "/m/a/mmproj.gguf", "port": 8090, "alias": "a",
       "ctx": 8192, "parallel": 1, "ngl": 999, "mmap": True}


def argv_with(help_text, reg=None, **raw):
    A._llama_help = lambda exe: help_text
    return A.llama_argv({**RAW, **raw}, reg or {"machine": {}})


def after(argv, flag):
    i = argv.index(flag) if flag in argv else len(argv)
    return argv[i + 1] if i + 1 < len(argv) else None


def kv_tests():
    eq("KV f16的倍數是1", A.kv_factor("f16"), 1.0)
    eq("KV q8_0每32個值34位元組", A.kv_factor("q8_0"), 34 / 64)
    eq("KV q4_0每32個值18位元組", A.kv_factor("q4_0"), 18 / 64)
    eq("Flash Attention關掉時只量化K（V維持f16）", A.kv_factor("q8_0", "off"), (34 / 64 + 1) / 2)
    eq("代理與主控台推薦的KV係數一致", A.KV_FACTOR, R.KV_FACTOR)
    case("主控台的q8_0/k＝代理的q8_0＋關Flash Attention", abs(R.kv_factor("q8_0/k") - A.kv_factor("q8_0", "off")) < 1e-12)
    eq("主控台：效能選項換成KV鍵", (R.kv_key("q8_0", "on"), R.kv_key("q4_0", "off"), R.kv_key("f16", "off")), ("q8_0", "q4_0/k", "f16"))
    prof = {"kv_full_bpt": 262144, "kv_swa_bpt": 0, "swa_window": 0}
    case("KV換成Q8：每個上下文的KV大小跟著變小",
         abs(A.llama_kv_gib(A.kv_scaled(prof, "q8_0"), 65536) - A.llama_kv_gib(prof, 65536) * 34 / 64) < 1e-9)
    eq("讀不到模型結構時不亂算", A.kv_scaled({}, "q8_0"), {})

    # 准入：同一顆、同一個上下文，KV改Q8後要預留的量跟著變
    real = A._profile_cached
    A._profile_cached = lambda path: dict(prof)
    try:
        tmp = tempfile.mkdtemp()
        cfgs = {}
        for kv in ("f16", "q8_0", "q4_0"):
            p = os.path.join(tmp, f"{kv}.json")
            A.save_json(p, {**RAW, "ctx": 65536, "kv": kv})
            cfgs[kv] = A.llama_config(p)
        eq("設定檔的KV精度寫進准入用的設定", [cfgs[k]["kv"] for k in cfgs], ["f16", "q8_0", "q4_0"])
        eq("每token位元組照精度縮放", [cfgs[k]["kv_bytes_per_cell"] for k in cfgs],
           [262144, int(262144 * 34 / 64), int(262144 * 18 / 64)])
        A.save_json(os.path.join(tmp, "lv1.json"), {**RAW, "ctx": 65536, "kv": "q4_0", "safe_level": 1})
        eq("兼容模式第1級：准入回到f16的KV", A.llama_config(os.path.join(tmp, "lv1.json"))["kv_bytes_per_cell"], 262144)
        hw = {"gpu": {"gpus": [{"id": "0", "name": "t", "vram_total": 24 * GIB, "vram_used": 0}], "vram_total": 24 * GIB, "vram_used": 0}}
        reg = {"machine": {"memory_model": "discrete"}, "slots": [{"id": "s", "role": "r", "est_vram_gib": 10, "est_ram_gib": 2.5}],
               "profiles": {}, "measure": {}}
        A.ram_pool = lambda: {"total_gib": 64.0, "free_gib": 60.0, "used_gib": 4.0}
        A.swap_pool = lambda: {"total_gib": 0.0, "used_gib": 0.0}
        need = {k: A.admit("s", reg, hw, cfg_override=cfgs[k])["pools"]["vram"]["need"] for k in cfgs}
        eq("准入試算：f16的64K上下文要16 GiB KV", need["f16"], 26.0)
        eq("准入試算：改Q8後KV約剩一半", need["q8_0"], round(10 + 16 * 34 / 64, 1))
        v16 = A.admit("s", reg, hw, cfg_override=cfgs["f16"])
        v4 = A.admit("s", reg, hw, cfg_override=cfgs["q4_0"])
        eq("准入試算：f16放不下、改Q4就放得下", (v16["allow"], v4["allow"]), (False, True))
    finally:
        A._profile_cached = real

    m = {"size_gib": 10.0, "mmproj_gib": 0.0, "layers": 40, "kv_full_bpt": 262144, "kv_swa_bpt": 0, "swa_window": 0}
    cards = [{"id": "0", "total_gib": 24, "free_gib": 24}]
    l16 = A.llama_layout(m, {"memory_model": "discrete"}, cards, None, 65536, 1, 0)
    l8 = A.llama_layout(A.kv_scaled(m, "q8_0"), {"memory_model": "discrete"}, cards, None, 65536, 1, 0)
    case("分層規劃也照新的KV算（放顯示卡的量變小）", l8["kv"] < l16["kv"] and l8["split"]["gpu"] < l16["split"]["gpu"], (l8, l16))


def argv_tests():
    real = A._llama_help
    try:
        a = argv_with(NEW_HELP)
        case("預設（沒選過）：不帶 -fa、-ctk、--spec-type，維持llama.cpp原本的自動", not ({"-fa", "-ctk", "-ctv", "--spec-type"} & set(a)), a)
        eq("Flash Attention開：-fa on", after(argv_with(NEW_HELP, fa="on"), "-fa"), "on")
        eq("Flash Attention關：-fa off", after(argv_with(NEW_HELP, fa="off"), "-fa"), "off")
        a = argv_with(NEW_HELP, kv="q8_0")
        eq("KV Q8：K與V都量化，而且一定開Flash Attention", (after(a, "-ctk"), after(a, "-ctv"), after(a, "-fa")), ("q8_0", "q8_0", "on"))
        a = argv_with(NEW_HELP, kv="q4_0", fa="off")
        eq("Flash Attention關掉時只量化K", (after(a, "-ctk"), "-ctv" in a, after(a, "-fa")), ("q4_0", False, "off"))
        a = argv_with(OLD_HELP, fa="on")
        case("舊版llama.cpp（-fa不帶值）：開就只寫 -fa", a.count("-fa") == 1 and after(a, "-fa") not in ("on", "off"), a)
        case("舊版llama.cpp：關就不帶 -fa", "-fa" not in argv_with(OLD_HELP, fa="off"))
        a = argv_with(NEW_HELP, spec="mtp")
        eq("推測解碼MTP：--spec-type draft-mtp", after(a, "--spec-type"), "draft-mtp")
        a = argv_with(NEW_HELP, spec="ngram")
        eq("推測解碼n-gram：--spec-type ngram-mod與比對長度", (after(a, "--spec-type"), after(a, "--spec-ngram-mod-n-match")), ("ngram-mod", "24"))
        case("引擎不支援推測解碼：不帶，免得一啟動就invalid argument", "--spec-type" not in argv_with(OLD_HELP, spec="mtp"))
        A.set_custom_args(RAW["model"], ["-fa", "off", "-ctk", "f16"])
        a = argv_with(NEW_HELP, A.registry(), fa="on", kv="q8_0")
        eq("自訂引數寫了 -fa、-ctk：用自訂的，自動的不重複加", (a.count("-fa"), a.count("-ctk"), a[-4:]), (1, 1, ["-fa", "off", "-ctk", "f16"]))
        A.set_custom_args(RAW["model"], [])
        A._llama_help = lambda exe: NEW_HELP
        eq("引擎支援哪幾種推測解碼看 --help", A.engine_spec_modes("/x"), ["mtp", "ngram"])
        eq("MTP只給帶MTP預測層的模型；n-gram每顆都能用", (A.model_spec_modes({"mtp": True}, ["mtp", "ngram"]),
                                                       A.model_spec_modes({"mtp": False}, ["mtp", "ngram"])), (["mtp", "ngram"], ["ngram"]))
        A._llama_help = lambda exe: OLD_HELP
        eq("舊引擎沒有推測解碼：一種都不顯示", A.engine_spec_modes("/x"), [])
        eq("效能選項的值檢查", [A.check_perf("on", "q8_0", "mtp"), A.check_perf("auto", None, "off"), bool(A.check_perf("yes", None, None)),
                         bool(A.check_perf(None, "q5_1", None)), bool(A.check_perf(None, None, "eagle"))], [None, None, True, True, True])
        toks, err = A.parse_llama_args("--spec-type ngram-mod --spec-ngram-mod-n-match 24 --device none --reasoning off")
        eq("自訂引數收推測解碼、裝置、思考的寫法", err, None)

        # 兼容模式每一級
        a = argv_with(NEW_HELP, kv="q8_0", spec="mtp", fa="on", safe_level=1)
        eq("兼容第1級：KV不量化、關推測解碼", ("-ctk" in a, "--spec-type" in a, after(a, "-fa")), (False, False, "on"))
        eq("兼容第2級：再關Flash Attention", after(argv_with(NEW_HELP, fa="on", safe_level=2), "-fa"), "off")
        eq("兼容第3級：關CUDA Graphs與Vulkan矩陣加速（環境變數）",
           {k: A.llama_launch_env("/x", {"machine": {}}, None, 3).get(k) for k in ("GGML_CUDA_DISABLE_GRAPHS", "GGML_VK_DISABLE_COOPMAT")},
           {"GGML_CUDA_DISABLE_GRAPHS": "1", "GGML_VK_DISABLE_COOPMAT": "1"})
        case("兼容第3級以前不關（第2級沒有那些變數）", "GGML_CUDA_DISABLE_GRAPHS" not in A.effective_perf({"safe_level": 2})["env"])
        eq("兼容第4級：不載看圖元件", ("--mmproj" in argv_with(NEW_HELP, safe_level=3), "--mmproj" in argv_with(NEW_HELP, safe_level=4)), (True, False))
        a = argv_with(NEW_HELP, safe_level=5)
        eq("兼容第5級：改用cuBLAS、小批次", (after(a, "-ub"), A.effective_perf({"safe_level": 5})["env"].get("GGML_CUDA_FORCE_CUBLAS")), ("256", "1"))
        eq("兼容等級超過5照5算", A.effective_perf({"safe_level": 9})["level"], 5)
        a = argv_with(NEW_HELP, {"machine": {"gpu_override": "cpu"}})
        eq("這台設成只用CPU：-ngl 0＋ --device none", (after(a, "-ngl"), after(a, "--device")), ("0", "none"))
        a = argv_with("", {"machine": {"gpu_override": "cpu"}})
        case("引擎沒有 --device（舊版）就只靠 -ngl 0", after(a, "-ngl") == "0" and "--device" not in a)

        # 完整指令「填入目前全部參數」
        a = argv_with(NEW_HELP, kv="q8_0", spec="ngram", api_key_file=None)
        fill = A.editable_args(a)
        case("填入全部參數：拿掉程式、模型、監聽位址、埠、名稱、看圖元件、--jinja",
             not ({"-m", "--host", "--port", "--alias", "--mmproj", "--jinja"} & set(fill)) and RAW["exe"] not in fill
             and after(fill, "-ctk") == "q8_0" and after(fill, "--spec-type") == "ngram-mod", fill)
        toks, err = A.parse_llama_args(" ".join(fill))
        eq("填進去的參數自訂引數框照收", err, None)
    finally:
        A._llama_help = real


def crash_replay_tests(cfg, raw):
    """走查重現的順序：顯示卡出錯→第1級→恢復一般模式→關自動重啟→一般錯誤再當。
    記錄檔每次重啟接著寫，第二次不能讀到第一次的顯示卡錯誤，也不能蓋掉剛才的恢復。"""
    log = A.engine_file("c1", "-llama.log")
    path = os.path.abspath("/m/crashy/model.gguf")
    r = A.registry()
    r["machine"]["auto_restart"] = True
    r.pop("llama_safe_levels", None)
    A.save_json(A.REGISTRY, r)
    A.save_json(cfg, {**raw, "model": "/m/crashy/model.gguf"})
    with open(log, "w", encoding="utf-8") as fh:
        fh.write("0.01.000.000 I starting\n")
    state = {"st": "active", "pid": 10}
    calls = []
    real = (A.unit_state, A.scan_gguf)
    A.unit_state = lambda u: state["st"]
    A.scan_gguf = lambda reg=None: (None, [{"id": "crashy", "path": "/m/crashy/model.gguf"}], None)
    ctl = lambda unit, verb: (A.note_intent(unit, verb), calls.append(verb))  # noqa: E731
    pid_of = lambda unit: state["pid"]  # noqa: E731
    try:
        A._INTENT.clear()
        A._CRASH_SEEN.clear()
        A._LOG_MARK.clear()
        A.crash_check(A.registry(), now=2000, ctl=ctl, pid_of=pid_of)
        with open(log, "a", encoding="utf-8") as fh:
            fh.write("0.02.000.000 E ggml_vulkan: Device lost\n")
        state.update(st="activating", pid=None)
        A.crash_check(A.registry(), now=2003, ctl=ctl, pid_of=pid_of)
        eq("重現①顯示卡出錯：第1級", (A.load_json(cfg, {}).get("safe_level"), A.registry()["llama_safe_levels"].get(path)), (1, 1))
        with open(log, "a", encoding="utf-8") as fh:
            fh.write("0.01.000.000 I starting again\n")
        A._INTENT.clear()
        state.update(st="active", pid=11)
        A.crash_check(A.registry(), now=2100, ctl=ctl, pid_of=pid_of)
        eq("重現②按恢復一般模式", A.safe_reset("crashy")[0], 200)
        eq("  跑著的設定檔也回到第0級", (A.load_json(cfg, {}).get("safe_level"), A.registry().get("llama_safe_levels", {}).get(path)), (0, None))
        A.set_run_prefs({"auto_restart": False})
        with open(log, "a", encoding="utf-8") as fh:
            fh.write("0.05.000.000 E unexpected abort\n")
        state.update(st="failed", pid=None)
        A.crash_check(A.registry(), now=2200, ctl=ctl, pid_of=pid_of)
        ev = A.crash_events("c1")[-1]
        eq("重現③一般錯誤：不算顯示卡出錯（沒讀到上一次的Device lost）", (ev["action"], ev["gpu_error"]), ("stopped", False))
        eq("  恢復一般模式沒被蓋掉", (A.load_json(cfg, {}).get("safe_level"), A.registry().get("llama_safe_levels", {}).get(path)), (0, None))
        eq("  原因是這一次的錯誤", "unexpected abort" in ev["reason"], True)
        # 代理重開時服務早已在跑：之前寫的不算這個行程的
        A._LOG_MARK.clear()
        A._CRASH_SEEN.clear()
        A.set_run_prefs({"auto_restart": True})
        state.update(st="active", pid=12)
        A.crash_check(A.registry(), now=2300, ctl=ctl, pid_of=pid_of)
        state.update(pid=13)
        A.crash_check(A.registry(), now=2303, ctl=ctl, pid_of=pid_of)
        eq("代理重開後的第一次崩潰：不讀代理起來前的舊記錄", A.crash_events("c1")[-1]["gpu_error"], False)
        # 主控台剛重開（30秒內）新行程一起來就算數：緊接著當掉也要抓到，不能被當成主控台自己停的
        n = len(A.crash_events("c1"))
        A.note_intent("xc-c1-llama.service", "restart")
        t = time.time()
        state.update(st="active", pid=14)
        A.crash_check(A.registry(), now=t + 1, ctl=ctl, pid_of=pid_of)
        state.update(st="failed", pid=None)
        A.crash_check(A.registry(), now=t + 4, ctl=ctl, pid_of=pid_of)
        eq("剛重開就當：照樣抓到", len(A.crash_events("c1")), n + 1)
    finally:
        A.unit_state, A.scan_gguf = real


def unit_name_tests():
    eq("服務名稱切出欄位", A.llama_unit_slot("xc-c1-llama.service"), "c1")
    eq("欄位id可以有連字號", A.llama_unit_slot("xc-a-b_2-llama.service"), "a-b_2")
    for bad in ("", None, "xc--llama.service", "xc-c1-sd.service", "c1-llama.service", "xc-c1/../x-llama.service"):
        eq(f"不是推理引擎服務：{bad!r}", A.llama_unit_slot(bad), None)
    t0 = time.time()
    A.llama_unit_slot("xc-" + "xc--" * 50000 + "!")
    case("很長的怪名稱也立刻回來（不回溯）", time.time() - t0 < 0.5)


def crash_tests():
    eq("顯示卡出錯（第0級）：降一級兼容模式重啟", A.crash_decide([], 1000, True, True, 0), ("safe_restart", 1))
    eq("顯示卡又出錯（第3級）：再降一級", A.crash_decide([], 1000, True, True, 3), ("safe_restart", 4))
    eq("五級都試過還出錯：停下來", A.crash_decide([], 1000, True, True, 5), ("given_up", 5))
    eq("一般的意外退出：照原設定重啟", A.crash_decide([100, 200], 1000, True, False, 0), ("restart", 0))
    eq("10分鐘內已經自動重啟3次：停下來", A.crash_decide([500, 600, 700], 1000, True, False, 2), ("given_up", 2))
    eq("超過10分鐘的不算", A.crash_decide([100, 200, 300], 1000, True, False, 0), ("restart", 0))
    eq("自動重啟關著：不重啟，也不替使用者改兼容等級", A.crash_decide([], 1000, False, True, 1), ("stopped", 1))
    c = A.crash_classify("load ok\n0.01.000.000 E CUDA error: an illegal memory access was encountered\n")
    eq("記錄裡有CUDA illegal memory access：算顯示卡計算出錯", (c["gpu_error"], "illegal memory access" in c["reason"]), (True, True))
    eq("一般的錯誤不算顯示卡出錯", A.crash_classify("0.0.0.0 E main: failed to bind port\n")["gpu_error"], False)

    # 端對端：假的服務，看守發現意外退出 → 寫兼容等級、記住、重啟、記事件
    reg = A.registry()
    cfg = A.engine_file("c1", "-llama.json")
    os.makedirs(A.ENGINE_DIR, exist_ok=True)
    A.save_json(cfg, {**RAW, "model": "/m/crashy/model.gguf"})
    reg["slots"] = [{"id": "c1", "role": "主模型", "kind": "llama", "unit": "xc-c1-llama.service", "config": cfg, "model": "crashy"}]
    A.save_json(A.REGISTRY, reg)
    with open(A.engine_file("c1", "-llama.log"), "w", encoding="utf-8") as fh:
        fh.write("0.01.000.000 I starting\n")
    state = {"st": "active", "pid": 100}
    calls = []
    real_state = A.unit_state
    A.unit_state = lambda u: state["st"]
    ctl = lambda unit, verb: calls.append(verb)  # noqa: E731
    pid_of = lambda unit: state["pid"]  # noqa: E731
    try:
        A._INTENT.clear()
        A._CRASH_SEEN.clear()
        A._LOG_MARK.clear()
        eq("第一輪只記下行程", A.crash_check(A.registry(), now=1000, ctl=ctl, pid_of=pid_of), [])
        eq("行程沒變：不是崩潰", A.crash_check(A.registry(), now=1003, ctl=ctl, pid_of=pid_of), [])
        with open(A.engine_file("c1", "-llama.log"), "a", encoding="utf-8") as fh:
            fh.write("0.02.000.000 E ggml_cuda_compute_forward: CUDA error: an illegal memory access\n")
        state.update(st="activating", pid=None)
        eq("行程不見了：抓到意外退出", A.crash_check(A.registry(), now=1006, ctl=ctl, pid_of=pid_of), ["c1"])
        eq("  顯示卡出錯：設定檔改成兼容第1級", A.load_json(cfg, {}).get("safe_level"), 1)
        eq("  記住這顆模型要用第1級", A.registry().get("llama_safe_levels", {}).get(os.path.abspath("/m/crashy/model.gguf")), 1)
        eq("  馬上用新設定重啟", calls[-2:], ["reset-failed", "restart"])
        ev = A.crash_public("c1", now=1010)
        eq("  記下事件給畫面（動作、等級、原因）", (ev["action"], ev["level"], ev["gpu_error"], bool(ev["level_text"])), ("safe_restart", 1, True, True))
        state.update(st="active", pid=200)
        A.crash_check(A.registry(), now=1009, ctl=ctl, pid_of=pid_of)
        with open(A.engine_file("c1", "-llama.log"), "a", encoding="utf-8") as fh:
            fh.write("0.03.000.000 E vk::Result::eErrorDeviceLost\n")
        state.update(pid=300)
        A.crash_check(A.registry(), now=1050, ctl=ctl, pid_of=pid_of)
        eq("再當一次：往下退到第2級", A.load_json(cfg, {}).get("safe_level"), 2)
        # 主控台自己重啟的不算崩潰
        A.note_intent("xc-c1-llama.service", "restart")
        state.update(pid=400)
        n = len(A.crash_events("c1"))
        A.crash_check(A.registry(), now=time.time(), ctl=ctl, pid_of=pid_of)
        eq("主控台自己重啟（30秒內）：不算意外退出", len(A.crash_events("c1")), n)
        A.crash_clear("c1")
        eq("按「關閉」後畫面不再掛著", A.crash_public("c1"), None)
        eq("  紀錄還在（自動重啟的次數照算）", len(A.crash_events("c1")), n)
        # 關掉自動重啟：一般的意外退出就停著
        with open(A.engine_file("c1", "-llama.log"), "w", encoding="utf-8") as fh:
            fh.write("0.01.000.000 E main: something else\n")
        r = A.registry()
        r["machine"]["auto_restart"] = False
        A.save_json(A.REGISTRY, r)
        A._INTENT.clear()
        state.update(st="active", pid=500)
        A.crash_check(A.registry(), now=5000, ctl=ctl, pid_of=pid_of)
        state.update(st="failed", pid=None)
        calls.clear()
        A.crash_check(A.registry(), now=5003, ctl=ctl, pid_of=pid_of)
        eq("自動重啟關著：記成停下來、不重啟", (A.crash_events("c1")[-1]["action"], "restart" in calls), ("stopped", False))
        eq("  safe_reset讓這顆回到一般模式", (A.remember_safe_level("/m/crashy/model.gguf", 0),
                                         A.registry().get("llama_safe_levels", {}).get(os.path.abspath("/m/crashy/model.gguf"))), (None, None))
    finally:
        A.unit_state = real_state
    crash_replay_tests(cfg, RAW)

    # 服務檔與代理自己看管的服務都照開關
    real = (A.SYSTEMD, A.sh)
    unit_dir = tempfile.mkdtemp()
    os.environ["XCONSOLE_UNIT_DIR"] = unit_dir
    A.SYSTEMD, A.sh = True, (lambda *a, **k: (0, "", ""))
    try:
        eq("網頁上關掉崩潰自動重啟", A.set_run_prefs({"auto_restart": False})[0], 200)
        body = open(os.path.join(unit_dir, "xc-c1-llama.service"), encoding="utf-8").read()
        case("  systemd服務檔改成Restart=no", "Restart=no" in body, body)
        A.set_run_prefs({"auto_restart": True})
        body = open(os.path.join(unit_dir, "xc-c1-llama.service"), encoding="utf-8").read()
        case("  打開後改回Restart=on-failure", "Restart=on-failure" in body, body)
        eq("  值不對擋下", A.set_run_prefs({"auto_restart": "yes"})[0], 400)
    finally:
        A.SYSTEMD, A.sh = real
    sup = A.Supervisor()
    st = {}
    r = A.registry()
    r["machine"]["auto_restart"] = False
    A.save_json(A.REGISTRY, r)
    sup._crashed("u", st, 100)
    eq("沒有systemd的平台：自動重啟關著就不重開", (st.get("failed"), st.get("restart_at")), (True, None))
    r["machine"]["auto_restart"] = True
    A.save_json(A.REGISTRY, r)
    st = {}
    sup._crashed("u", st, 100)
    eq("  打開時照原本10秒後重開", st.get("restart_at"), 110)


def fix_tests():
    eq("模型比引擎新：給「更新推理引擎」", A.launch_fixes("llama_model_load: error loading model: unknown model architecture: 'foo'", "CUDA", True), ["update_engine"])
    eq("引擎一啟動就退出（缺執行階段）：更新引擎或改用CPU版", A.launch_fixes("exit 0xC0000135", "CUDA", True), ["update_engine", "cpu_engine"])
    eq("NVIDIA卡裝了Vulkan版：給重新安裝", A.launch_fixes("vk::Queue::submit: ErrorDeviceLost", "Vulkan", True), ["reinstall", "update_engine", "cpu_engine"])
    eq("已經只用CPU：不再給「改用CPU版」", A.launch_fixes("illegal instruction", A.CPU_BACKEND, False), ["update_engine"])
    eq("看不出原因：不給按鈕", A.launch_fixes("main: something", "CUDA", True), [])

    log = ("load_tensors: offloaded 30/33 layers to GPU\nllama_context: n_ctx         = 32768\n"
           "common_fit_params: fitting params to free memory\n")
    a = A.actual_from_log(log)
    eq("從引擎記錄讀出實際放進顯示卡的層數與上下文", (a["gpu_layers"], a["total_layers"], a["ctx"], a["auto_fit"]), (30, 33, 32768, True))
    eq("讀不到就留空", A.actual_from_log("nothing")["gpu_layers"], None)
    w = A.actual_warnings({**a, "planned_ngl": 999}, True, 50)
    eq("規劃全部放顯示卡、實際少了3層：警告", [(x["code"], "3層" in x["text"]) for x in w], [("layers_short", True)])
    w = A.actual_warnings({**a, "planned_ngl": 30}, True, 50)
    eq("照規劃本來就有幾層放系統記憶體：只說明、不嚇人", [x["code"] for x in w], ["planned_cpu"])
    eq("有顯示卡卻一層都沒放上去：沒用上顯示卡", [x["code"] for x in A.actual_warnings({"gpu_layers": 0, "total_layers": 33}, True)], ["no_gpu"])
    eq("這台設成只用CPU：不說沒用上顯示卡", A.actual_warnings({"gpu_layers": 0, "total_layers": 33}, True, cpu_forced=True), [])
    eq("顯示記憶體用到97%以上：快滿了", [x["code"] for x in A.actual_warnings({"gpu_layers": 33, "total_layers": 33}, True, 98.5)], ["vram_full"])
    eq("統一記憶體機不講「挪到共用記憶體」", A.actual_warnings({"gpu_layers": 33, "total_layers": 33}, True, 99, discrete=False), [])

    case("載入偏慢：隨身碟或外接硬碟", "隨身碟" in A.slow_load_hint("read", 30, 500e6, 30, removable=True))
    case("載入偏慢：機械硬碟", "機械硬碟" in A.slow_load_hint("read", 30, 500e6, 30, hdd=True))
    case("載入偏慢：讀取不到每秒80 MB，講防毒掃描", "防毒" in A.slow_load_hint("read", 30, 40e6, 30))
    eq("讀得夠快、剛開始、或不是讀權重那段：不提醒", [A.slow_load_hint("read", 30, 900e6, 30), A.slow_load_hint("read", 30, 40e6, 5),
                                       A.slow_load_hint("alloc", 99, 40e6, 60)], ["", "", ""])
    rec = {"state": "loading", "t0": 0, "since": 0, "total": 10 * GIB, "hdd": False, "removable": False}
    out = A.load_progress(rec, pid=1, read_bytes=GIB, log_text="", now=30)
    eq("載入卡帶讀取速度與偏慢的原因", (round(out["read_mbps"]), "防毒" in out["hint"]), (round(GIB / 30 / 1e6), True))
    base = tempfile.mkdtemp()
    os.makedirs(os.path.join(base, "sdb"))
    with open(os.path.join(base, "sdb", "removable"), "w") as fh:
        fh.write("1\n")
    eq("Linux：分割區往上找整顆碟的removable", (A.linux_removable("/dev/sdb1", base), A.linux_removable("/dev/nvme9n1p1", base)), (True, None))


def engine_tests():
    w = A.engine_gpu_warn(["NVIDIA GeForce RTX 5090"], False, "CUDA", (12, 4), 575)
    eq("RTX 5090裝CUDA 12.4的引擎：要求12.8以上", [x["code"] for x in w], ["blackwell_cuda"])
    eq("CUDA 12.8就夠", A.engine_gpu_warn(["NVIDIA GeForce RTX 5090"], False, "CUDA", (12, 8), 575), [])
    eq("CUDA 13也夠", A.engine_gpu_warn(["NVIDIA GB10"], False, "CUDA", (13, 0), 580), [])
    eq("認不出次版本號時不亂叫", A.engine_gpu_warn(["NVIDIA GeForce RTX 5080"], False, "CUDA", (12, None), 575), [])
    eq("舊卡（RTX 4090）配CUDA 12.4沒問題", A.engine_gpu_warn(["NVIDIA GeForce RTX 4090"], False, "CUDA", (12, 4), 550), [])
    w = A.engine_gpu_warn(["NVIDIA GeForce RTX 3060"], False, "Vulkan", None, 581)
    eq("NVIDIA卡裝Vulkan版、驅動夠新：建議換CUDA版", ([x["code"] for x in w], "580" not in w[0]["text"]), (["nvidia_vulkan"], True))
    w = A.engine_gpu_warn(["NVIDIA GeForce RTX 3060"], False, "Vulkan", None, 470)
    case("  驅動太舊：先更新驅動到580以上", "580" in w[0]["text"])
    eq("有AMD顯示卡卻裝只用CPU的引擎", [x["code"] for x in A.engine_gpu_warn([], True, A.CPU_BACKEND, None, None)], ["cpu_engine"])
    eq("這台設成只用CPU：不提醒", A.engine_gpu_warn(["NVIDIA GeForce RTX 5090"], False, "Vulkan", None, 581, cpu_forced=True), [])
    eq("沒有顯示卡、CPU版引擎：不提醒", A.engine_gpu_warn([], False, A.CPU_BACKEND, None, None), [])
    eq("官方預編譯版從資料夾名稱讀CUDA版本", A.engine_cuda_version("C:/Users/a/llama.cpp-b7000-win-cuda-12.4-x64/llama-server.exe"), (12, 4))
    d = tempfile.mkdtemp()
    os.makedirs(os.path.join(d, "build", "bin"))
    with open(os.path.join(d, "build", "CMakeCache.txt"), "w") as fh:
        fh.write("CMAKE_CUDA_COMPILER_VERSION:STRING=12.8.93\n")
    eq("在這台編的從CMakeCache讀", A.engine_cuda_version(os.path.join(d, "build", "bin", "llama-server")), (12, 8))
    d2 = tempfile.mkdtemp()
    open(os.path.join(d2, "cudart64_12.dll"), "w").close()
    eq("Windows只有cudart64_12.dll：主版本12、次版本認不出", A.engine_cuda_version(os.path.join(d2, "llama-server.exe")), (12, None))
    case("Blackwell認得資料中心卡與DGX Spark", all(A.BLACKWELL_RX.search(x) for x in ("NVIDIA B200", "NVIDIA GB10", "NVIDIA RTX PRO 6000 Blackwell"))
         and not A.BLACKWELL_RX.search("NVIDIA RTX A6000"))


def engine_pick_tests():
    """平常挑有 GPU 加速的那支引擎；按過「改用 CPU 版引擎」（這台只用 CPU）就挑只用 CPU 的那支。"""
    base = tempfile.mkdtemp()
    gpu_exe, cpu_exe = os.path.join(base, "gpu", "llama-server"), os.path.join(base, "cpu", "llama-server")
    for exe in (gpu_exe, cpu_exe):
        os.makedirs(os.path.dirname(exe))
        open(exe, "w").close()
    open(os.path.join(base, "gpu", "libggml-cuda.so"), "w").close()
    real = (A.llama_globs, A.exe_version)
    A.llama_globs = lambda: [gpu_exe, cpu_exe]
    A.exe_version = lambda path: (0, "version: 7000 (abc)", "")
    try:
        eq("引擎有沒有 GPU 加速看旁邊的函式庫", (A.llama_backend(gpu_exe), A.llama_backend(cpu_exe)), ("CUDA", A.CPU_BACKEND))
        eq("平常挑有 GPU 加速的那支", A.llama_server_exe({"machine": {}}), gpu_exe)
        eq("這台設成只用 CPU：挑只用 CPU 的那支", A.llama_server_exe({"machine": {"gpu_override": "cpu"}}), cpu_exe)
    finally:
        A.llama_globs, A.exe_version = real


def monitor_tests():
    eq("ps的cputime換秒", [A.cputime_seconds("1:02.50"), A.cputime_seconds("1:02:03"), A.cputime_seconds("2-00:00:01"), A.cputime_seconds("x")],
       [62.5, 3723.0, 172801.0, None])
    eq("每個模型的CPU使用率：占整台的百分比", A.cpu_pct((10.0, 100.0), (18.0, 102.0), 8), 50.0)
    eq("  第一次還沒有前一筆", A.cpu_pct(None, (1.0, 2.0), 8), None)
    eq("  超過100%收在100", A.cpu_pct((0.0, 0.0), (100.0, 1.0), 4), 100.0)
    case("讀不到使用率：Intel講是驅動沒提供", "Intel" in A.gpu_why({"name": "Intel Arc顯示卡", "vendor": "intel"}, "linux"))
    case("讀不到使用率：AMD權限不足", "權限" in A.gpu_why({"name": "AMD GPU"}, "linux", smi="denied"))
    case("讀不到使用率：Windows的AMD／Intel", "Windows" in A.gpu_why({"name": "AMD Radeon RX 7900"}, "windows"))
    case("讀不到使用率：手動指定的卡", "手動" in A.gpu_why({"name": "x", "manual": True}, "linux"))
    case("讀不到使用率：nvidia-smi回N/A", "N/A" in A.gpu_why({"name": "NVIDIA GB10"}, "linux"))
    case("一張卡都沒有：沒有nvidia-smi", "nvidia-smi" in A.gpu_note([], None, None))
    case("一張卡都沒有：有nvidia-smi卻讀不到卡", "驅動" in A.gpu_note([], None, "/usr/bin/nvidia-smi", False))
    case("一張卡都沒有：設成只用CPU", "只用CPU" in A.gpu_note([], "cpu", None))
    eq("有卡就不說明", A.gpu_note([{"id": "0"}]), None)


def model_tests():
    s = [(0.0, 0), (1.0, 50e6), (2.0, 100e6), (3.0, 150e6)]
    eq("下載速度：最近10秒的平均", A.dl_speed(s), 50e6)
    eq("下載速度：只看最近10秒（早期很慢的那段不拖累）", A.dl_speed([(0.0, 0), (20.0, 1e6), (25.0, 251e6), (30.0, 501e6)]), 50e6)
    eq("剩餘時間＝還沒下載的量 ÷ 速度", A.dl_eta(10 * GIB, 4 * GIB, 100 * 1024 * 1024), round(6 * GIB / (100 * 1024 * 1024)))
    eq("剩餘時間：速度是0、不知道總量、或已經下完 → 不顯示", [A.dl_eta(100, 50, 0), A.dl_eta(0, 0, 10), A.dl_eta(100, 100, 10)], [None, None, None])
    j = {"total": 1000, "done": 0}
    samples = []
    real = time.monotonic
    clock = [100.0]
    time.monotonic = lambda: clock[0]
    try:
        for _ in range(5):
            clock[0] += 1.0
            j["done"] += 100
            A._dl_tick(j, samples)
    finally:
        time.monotonic = real
    eq("下載迴圈每秒更新速度與剩餘時間", (j["speed_bps"], j["eta_sec"]), (100, 5))

    p = os.path.join(A.gguf_root(), "up", "x.gguf")
    os.makedirs(os.path.dirname(p), exist_ok=True)
    A.mark_imported(p)
    eq("匯入的檔：標「匯入」與「剛匯入」", A.import_marks({"path": p}, A.registry()), (True, True))
    eq("  過了一天就不算剛匯入", A.import_marks({"path": p}, A.registry(), now=time.time() + 2 * 86400), (True, False))
    eq("  沒匯入過的不標", A.import_marks({"path": "/m/other.gguf"}, A.registry()), (False, False))
    A.mark_imported("/data/lmstudio")
    eq("  加進來的其他模型資料夾：裡面的模型也算剛匯入", A.import_marks({"path": "/data/lmstudio/a/b.gguf", "external": "/data/lmstudio"}, A.registry()),
       (True, True))

    meta = {"general.architecture": "glm4moe", "glm4moe.block_count": 4, "glm4moe.nextn_predict_layers": 1,
            "glm4moe.expert_count": 128, "glm4moe.expert_used_count": 8,
            "_tensors": [("blk.0.ffn_up_exps.weight", 0), ("blk.0.attn_q.weight", 800)], "_data_start": 0}
    eq("檔頭帶nextn預測層：可以用MTP", A.gguf_profile(meta)["mtp"], True)
    eq("沒有nextn預測層：不行", A.gguf_profile({"general.architecture": "llama"})["mtp"], False)
    wp = A.weight_profile([(meta, 1000)])
    eq("已安裝卡片要的專家數：幾個專家選幾個", (wp["experts"], wp["experts_used"]), (128, 8))
    eq("稠密模型沒有專家數", A.weight_profile([({"general.architecture": "llama", "_tensors": [("blk.0.attn_q.weight", 0)], "_data_start": 0}, 100)])["experts"], None)


def set_model_tests():
    """換模型的入口：效能選項的值、這顆不支援的推測解碼要擋下。"""
    root = A.gguf_root()
    os.makedirs(os.path.join(root, "t"), exist_ok=True)
    b = bytearray(b"GGUF" + struct.pack("<I", 3) + struct.pack("<QQ", 0, 2))
    for k, v in (("general.architecture", "llama"), ("general.name", "Tiny")):
        b += struct.pack("<Q", len(k)) + k.encode() + struct.pack("<I", 8) + struct.pack("<Q", len(v)) + v.encode()
    with open(os.path.join(root, "t", "Tiny-Q4_K_M.gguf"), "wb") as fh:
        fh.write(bytes(b))
    reg = A.registry()
    reg["slots"] = [{"id": "s9", "role": "主模型", "kind": None}]
    A.save_json(A.REGISTRY, reg)
    eq("效能選項的值不對：400", A.set_llama_model("s9", "y", kv="q5_1")[0], 400)
    real = (A.llama_server_exe, A.engine_too_old, A._llama_help)
    A.llama_server_exe = lambda reg=None: "/fake/llama-server"
    A.engine_too_old = lambda exe, arch: ""
    A._llama_help = lambda exe: NEW_HELP
    try:
        mid = next(m["id"] for m in A.scan_gguf()[1] if m["name"] == "Tiny")
        code, out = A.set_llama_model("s9", mid, spec="mtp")
        eq("這顆沒有MTP預測層卻選MTP：擋下並講原因", (code, "MTP" in out["error"]), (400, True))
    finally:
        A.llama_server_exe, A.engine_too_old, A._llama_help = real


def main():
    kv_tests()
    argv_tests()
    crash_tests()
    unit_name_tests()
    fix_tests()
    engine_tests()
    engine_pick_tests()
    monitor_tests()
    model_tests()
    set_model_tests()
    print("\n全部通過" if OK else "\n有項目失敗")
    sys.exit(0 if OK else 1)


if __name__ == "__main__":
    main()
