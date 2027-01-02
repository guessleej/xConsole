"""推理引擎的固定版本清單（agent/engines.json）：產生、備份到 xConsole 自己的正式版、每天檢查。

    python3 scripts/engines_pin.py bump [--llama b13065] [--sd master-1204-682da3a] [--strata v0.2.29]
        挑官方最新一版「每一種都齊」的正式版（或指定的版本），寫進清單。Strata 只在指定 --strata 時才換版
        （它是跑 setup 從原始碼裝的，換版要三平台實際安裝驗收），沒指定就沿用清單裡的。
    python3 scripts/engines_pin.py more [--magnitude 0.3.60] [--mlx 0.32.2 --metal 0.32.5]
        換 Magnitude 或 MLX 的固定版本（放在 strata 的 more 欄位，已出貨的代理會略過）。MLX 的每個套件都記版本與 sha256，
        解相依要有 uv；--metal 指定 mlx 本體的版本（新版不再出舊 macOS 的安裝檔時用得到）。
    python3 scripts/engines_pin.py mirror
        把清單裡每個檔從官方下載、核對 sha256，附到 xConsole 的 engines-<引擎>-<版本> 預先發行版（不會變成最新版）。
    python3 scripts/engines_pin.py check
        清單格式、備份齊不齊、官方最新版還認不認得出每一種；有任何一項不對就結束碼 1。

要用 gh（GH_TOKEN 或已登入）。代理端怎麼用這份清單見 agent/xconsole_agent.py 的 resolve_prebuilt。
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "agent"))
import xconsole_agent as A  # noqa: E402

PIN = os.path.join(ROOT, "agent", "engines.json")
MLX_REQ_HEAD = ("# MLX引擎執行環境的套件版本：只給CI的pip-audit掃描用，不拿來安裝。\n"
                "# 真本是agent/engines.json的strata.more.mlx（版本與sha256），agent/test_gate_engines.py核對兩邊一致。\n")
REPO = os.environ.get("GITHUB_REPOSITORY", A.XC_REPO)
# 官方已經不出的變體：新版不要求有，換版時沿用清單裡最後那一份，不然那個平台會變成裝不到引擎
DROPPED = {"llama": {"macos-x64"}}          # https://github.com/ggml-org/llama.cpp/pull/34402


def gh(*args, check=True):
    r = subprocess.run(["gh", *args], capture_output=True, text=True)
    if check and r.returncode:
        raise RuntimeError(f"gh {' '.join(args[:3])}… 失敗：{r.stderr.strip()[:300]}")
    return r


def gh_json(path):
    return json.loads(gh("api", path).stdout)


def upstream(kind):
    return A.ENGINES[kind]["repo"].split("github.com/", 1)[1]


def full_set(kind, rels):
    """這幾版裡第一個每一種都齊的：(版本, {變體: (主檔, 執行階段檔)})；沒有就 (None, 缺哪些)。DROPPED 的有就帶上，沒有不算缺。"""
    need = [v for v, _ in A.PREBUILT_ALL[kind] if v not in DROPPED.get(kind, ())]
    missing = []
    for rel in rels:
        got = {}
        for variant, extra in A.PREBUILT_ALL[kind]:
            tag, a, x = A.pick_release([rel], variant, extra, kind)
            if tag:
                got[variant] = (a, x)
        lack = [v for v in need if v not in got]
        if not lack:
            return rel["tag_name"], got
        missing = missing or lack
    return None, missing


def keep_dropped(kind, got, old):
    """這一版沒有的 DROPPED 變體，從舊清單沿用：{變體: 舊的那一份，加上它自己的版本}。舊清單也沒有就不換版。"""
    kept = {}
    for v in sorted(DROPPED.get(kind, set()) - set(got)):
        pair = ((old or {}).get("variants") or {}).get(v)
        if not pair:
            raise SystemExit(f"{kind}：官方不再出 {v}，舊清單裡也沒有可以沿用的")
        kept[v] = {**pair, "tag": pair.get("tag") or old["tag"]}
    return kept


def entry(a):
    return {"name": a["name"], "size": a["size"], "sha256": a["digest"].split(":", 1)[1]}


def sha_of(url):
    h, n = hashlib.sha256(), 0
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "xconsole-ci"}), timeout=600) as r:
        for chunk in iter(lambda: r.read(1 << 20), b""):
            h.update(chunk)
            n += len(chunk)
    return h.hexdigest(), n


def strata_url(p):
    return f"{p.get('repo') or A.STRATA_REPO}/archive/refs/tags/{p['tag']}.tar.gz"


def strata_versions(pins):
    p = pins["strata"]
    return [p] + ([{**p, **p["next"]}] if p.get("next") else [])


def strata_entry(tag, repo):
    """Strata 原始碼壓縮檔的固定版本：版本、commit、雜湊與大小。"""
    p = {"tag": tag, "repo": repo}
    sha, size = sha_of(strata_url(p))
    owner = repo.split("github.com/", 1)[1]
    return {**p, "commit": gh_json(f"repos/{owner}/commits/{tag}")["sha"], "mirror": f"engines-strata-{tag}",
            "source": {"name": f"Strata-{tag.lstrip('v')}.tar.gz", "size": size, "sha256": sha}}


def bump(want):
    old = load() if os.path.exists(PIN) else {}
    pins = {"version": time.strftime("%Y.%m.%d", time.gmtime(time.time() + 8 * 3600))}
    if want.get("strata"):
        # 外層那一版不動：已經出貨的代理只讀外層，不認得新版的模型家族。看得懂的代理用next
        new = strata_entry(want["strata"], (old.get("strata") or {}).get("repo") or A.STRATA_REPO)
        pins["strata"] = {**old["strata"], "next": new} if old.get("strata") else new
    elif old.get("strata"):
        pins["strata"] = old["strata"]
    if old.get("comfyui"):
        pins["comfyui"] = old["comfyui"]              # ComfyUI離線套件由 comfyui 工作流程建置與固定，這裡只沿用
    for kind in A.ENGINES:
        rels = [gh_json(f"repos/{upstream(kind)}/releases/tags/{want[kind]}")] if want.get(kind) \
            else gh_json(A.ENGINES[kind]["gh"].lstrip("/"))
        tag, got = full_set(kind, rels)
        if not tag:
            raise SystemExit(f"{kind}：官方最近幾版沒有一版每一種都齊（缺 {', '.join(got)}）")
        pins[kind] = {"tag": tag, "commit": gh_json(f"repos/{upstream(kind)}/commits/{tag}")["sha"], "mirror": f"engines-{kind}-{tag}",
                      "variants": {**{v: {"main": entry(a), "extra": entry(x) if x else None} for v, (a, x) in got.items()},
                                   **keep_dropped(kind, got, old.get(kind))}}
        print(f"{kind}：{tag}")
    if not A.check_pins(pins):
        raise SystemExit("產生的清單沒通過格式檢查")
    with open(PIN, "w", encoding="utf-8") as fh:
        json.dump(pins, fh, ensure_ascii=False, indent=1)
        fh.write("\n")


def magnitude_entry(ver):
    """Magnitude 各平台的推理服務（不含它的桌面程式與自動更新）：檔名、大小與官方 sha256。"""
    tag = f"@magnitudedev/cli@{ver}"
    rel = gh_json(f"repos/{A.MAG_REPO.split('github.com/', 1)[1]}/releases/tags/{urllib.parse.quote(tag, safe='')}")
    have = {a["name"]: a for a in rel["assets"] if str(a.get("digest") or "").startswith("sha256:")}
    return {"tag": tag, "mirror": f"engines-magnitude-{ver}",
            "assets": {plat: entry(have[f"magnitude-icn-base-{name}.tar.gz"]) for plat, name in A.MAG_PLATS.items()}}


MLX_WHEEL_RX = re.compile(r".+-(?:none-any|(?:cp312-cp312|cp3\d+-abi3|py3-none)-macosx_\d+_\d+_(?:arm64|universal2))\.whl")    # Apple晶片、Python 3.12裝得起來的


def mlx_entry(ver, metal):
    need = f"mlx-lm=={ver}\n" + (f"mlx=={metal}\n" if metal else "")
    r = subprocess.run(["uv", "pip", "compile", "-q", "--no-annotate", "--no-header", "--only-binary", ":all:", "--python-version", A.MLX_PY,
                        "--python-platform", "aarch64-apple-darwin", "-"], input=need, capture_output=True, text=True,
                       env={**os.environ, "MACOSX_DEPLOYMENT_TARGET": "14.0"})
    if r.returncode:
        raise SystemExit("MLX 的相依解不出來：" + r.stderr[-600:])
    wheels = {}
    for line in r.stdout.split():
        name, v = line.split("==")
        with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{v}/json", timeout=60) as resp:
            urls = json.load(resp)["urls"]
        wheels[name] = [v, sorted(u["digests"]["sha256"] for u in urls if u["packagetype"] == "bdist_wheel" and MLX_WHEEL_RX.fullmatch(u["filename"]))]
    return {"tag": f"v{ver}", "python": A.MLX_PY, "wheels": wheels}


def more(want):
    with open(PIN, encoding="utf-8") as fh:
        pins = json.load(fh)
    box = pins["strata"].setdefault("more", {})
    if want.get("magnitude"):
        box["magnitude"] = magnitude_entry(want["magnitude"])
    if want.get("mlx"):
        box["mlx"] = mlx_entry(want["mlx"], want.get("metal"))
        with open(os.path.join(ROOT, "requirements-mlx.txt"), "w", encoding="utf-8") as fh:
            fh.write(MLX_REQ_HEAD + "".join(f"{n}=={w[0]}\n" for n, w in box["mlx"]["wheels"].items()))
    bad = [k for k in box if not A.check_gate_pin(k, box[k])]
    if bad or not A.check_pins(pins):
        raise SystemExit(f"產生的清單沒通過格式檢查：{', '.join(bad)}")
    with open(PIN, "w", encoding="utf-8") as fh:
        json.dump(pins, fh, ensure_ascii=False, indent=1)
        fh.write("\n")
    print("、".join(f"{k}：{v['tag']}" for k, v in box.items()))


def files(p):
    """清單裡每個檔一筆，帶上它是官方哪一版的。"""
    seen = {}
    for pair in p["variants"].values():
        for f in [pair["main"]] + ([pair["extra"]] if pair.get("extra") else []):
            seen[f["name"]] = {**f, "tag": pair.get("tag") or p["tag"]}
    return list(seen.values())


def mirror_assets(p):
    r = gh("api", f"repos/{REPO}/releases/tags/{p['mirror']}", check=False)
    return {a["name"]: a for a in json.loads(r.stdout).get("assets", [])} if r.returncode == 0 else None


def mirror_one(p, title, notes, todo):
    """todo：[(清單裡的檔, 官方網址)]。備份裡已經有、內容也對的跳過。"""
    have = mirror_assets(p)
    if have is None:
        gh("release", "create", p["mirror"], "-R", REPO, "--target", "main", "--prerelease", "--latest=false",
           "--title", title, "--notes", notes)
        have = {}
    for f, url in todo:
        a = have.get(f["name"])
        if a and a.get("digest") == "sha256:" + f["sha256"]:
            continue
        if a:
            gh("release", "delete-asset", p["mirror"], f["name"], "-R", REPO, "-y")
        with tempfile.TemporaryDirectory(dir=os.environ.get("RUNNER_TEMP")) as d:
            path = os.path.join(d, f["name"])
            h = hashlib.sha256()
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "xconsole-ci"}), timeout=600) as r, \
                    open(path, "wb") as fh:
                for chunk in iter(lambda: r.read(1 << 20), b""):
                    h.update(chunk)
                    fh.write(chunk)
            if h.hexdigest() != f["sha256"]:
                raise SystemExit(f"{f['name']} 的 sha256 跟清單不一樣，不上傳")
            gh("release", "upload", p["mirror"], path, "-R", REPO)
        print(f"已備份 {f['name']}（{f['size'] >> 20} MB）")


def mirror():
    pins = load()
    for kind in A.ENGINES:
        p = pins[kind]
        mirror_one(p, f"推理引擎備份：{A.ENGINES[kind]['name']} {p['tag']}",
                   f"{A.ENGINES[kind]['name']} 官方預編譯版 {p['tag']} 的原檔備份（未經修改，sha256 與官方相同），"
                   f"供 xConsole 安裝推理引擎時使用。來源：{A.ENGINES[kind]['repo']}/releases/tag/{p['tag']}。"
                   "授權依原專案（MIT）；cudart 開頭的檔是 NVIDIA CUDA 執行階段，依 NVIDIA 的授權條款散布。",
                   [(f, f"{A.ENGINES[kind]['repo']}/releases/download/{f['tag']}/{f['name']}") for f in files(p)])
    for p in strata_versions(pins):
        mirror_one(p, f"推理引擎備份：Strata {p['tag']}",
                   f"Strata {p['tag']} 原始碼壓縮檔的備份（未經修改，sha256 與 GitHub 產生的壓縮檔相同），供 xConsole 安裝 Strata 時使用。"
                   f"來源：{strata_url(p)}（commit {p['commit']}）。授權依原專案。",
                   [(p["source"], strata_url(p))])
    m = (pins["strata"].get("more") or {}).get("magnitude")
    if m:
        mirror_one(m, f"推理引擎備份：Magnitude {m['tag'].rsplit('@', 1)[1]}",
                   f"Magnitude {m['tag']} 推理服務的原檔備份（未經修改，sha256 與官方相同），供 xConsole 安裝時使用。"
                   f"來源：{A.MAG_REPO}。授權：Apache-2.0。", magnitude_files(m))


def magnitude_files(m):
    return [(f, A.magnitude_url(m, f["name"])) for f in m["assets"].values()]


def load():
    with open(PIN, encoding="utf-8") as fh:
        pins = A.check_pins(json.load(fh))
    if not pins or set(A.ENGINES) - set(pins) or "strata" not in pins:
        raise SystemExit("agent/engines.json 格式不對或缺引擎")
    return pins


def check():
    pins = load()
    bad = []
    for kind in A.ENGINES:
        p = pins[kind]
        lack = [v for v, _ in A.PREBUILT_ALL[kind] if v not in p["variants"]]
        if lack:
            bad.append(f"{kind}：清單缺 {', '.join(lack)}")
        have = mirror_assets(p)
        if have is None:
            bad.append(f"{kind}：xConsole 上沒有 {p['mirror']} 這個備份")
        else:
            off = [f["name"] for f in files(p) if (have.get(f["name"]) or {}).get("digest") != "sha256:" + f["sha256"]]
            if off:
                bad.append(f"{kind}：備份缺檔或內容不對：{', '.join(off)}")
        tag, got = full_set(kind, gh_json(A.ENGINES[kind]["gh"].lstrip("/")))
        if not tag:
            bad.append(f"{kind}：官方最近幾版認不出 {', '.join(got)}（官方可能改了檔名，要更新 PREBUILT_ALL 或 pick_release）")
        print(f"{kind}：固定在 {p['tag']}，官方最近一版每一種都齊的是 {tag or '（沒有）'}")
    for p in strata_versions(pins):
        have = mirror_assets(p)
        if have is None or (have.get(p["source"]["name"]) or {}).get("digest") != "sha256:" + p["source"]["sha256"]:
            bad.append(f"strata：xConsole 上 {p['mirror']} 的備份缺檔或內容不對")
    owner = (p.get("repo") or A.STRATA_REPO).split("github.com/", 1)[1]
    latest = gh("api", f"repos/{owner}/releases/latest", "--jq", ".tag_name", check=False).stdout.strip()
    print(f"strata：固定在 {p['tag']}，官方最新正式版是 {latest or '（查不到）'}（換版要指定 bump --strata，三平台安裝驗收後再合併）")
    m = (pins["strata"].get("more") or {}).get("magnitude")
    if m:
        have = mirror_assets(m)
        off = [f["name"] for f, _ in magnitude_files(m) if ((have or {}).get(f["name"]) or {}).get("digest") != "sha256:" + f["sha256"]]
        if off:
            bad.append(f"magnitude：xConsole 上 {m['mirror']} 的備份缺檔或內容不對：{', '.join(off)}")
    main = pins.get("comfyui") or {}
    for c in [x for x in (main, main.get("windows_arm64")) if x]:
        have = mirror_assets({"mirror": c["release"]})
        mf = (have or {}).get(A.COMFY_MANIFEST) or {}
        if mf.get("digest") != "sha256:" + c["manifest"]["sha256"]:
            bad.append(f"comfyui：xConsole 上 {c['release']} 沒有固定的套件說明檔，或內容跟清單不一致")
        else:
            m = A.comfy_check_manifest(urllib.request.urlopen(A.comfy_url(c, A.COMFY_MANIFEST), timeout=60).read(), c)
            off = [f["name"] for t in m["targets"].values() for f in t["parts"]
                   if (have.get(f["name"]) or {}).get("digest") != "sha256:" + f["sha256"]]
            if off:
                bad.append(f"comfyui：{c['release']} 缺分割檔或內容不對：{', '.join(off[:5])}")
            print(f"comfyui：{c['release']}，{len(m['targets'])} 個版本")
    for b in bad:
        print("問題：" + b)
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "bump":
        args = sys.argv[2:]
        bump({k.lstrip("-"): v for k, v in zip(args[::2], args[1::2])})
    elif cmd == "more":
        args = sys.argv[2:]
        more({k.lstrip("-"): v for k, v in zip(args[::2], args[1::2])})
    elif cmd == "mirror":
        mirror()
    elif cmd == "check":
        check()
    else:
        raise SystemExit(__doc__)
