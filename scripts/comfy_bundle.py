"""ComfyUI離線套件：ComfyUI、Python、PyTorch與所有相依套件包成一份，依作業系統與顯示卡分版。

    python3 scripts/comfy_bundle.py build <版本> --out DIR      建一個版本（要有 uv、tar、xz）
    python3 scripts/comfy_bundle.py manifest DIR --release TAG   收齊 DIR 裡這一組各版本的說明，寫出 manifest.json
    python3 scripts/comfy_bundle.py sets                         列出每一組：正式版名稱與底下的版本（JSON）

所有版本都在一台Linux上建：uv照目標平台挑套件（--python-platform），只收預先編好的套件，不在建置機上編譯。
固定的版本寫在 scripts/comfy_bundle.json。Windows on ARM 的 PyTorch 來自 NVIDIA 的索引、版本跟其他平台不同，
所以自成一組（windows_arm64），有自己的正式版與說明檔，不動到已經發出去的那一組。
代理端怎麼下載與安裝見 agent/xconsole_agent.py 的 comfy_install。
"""
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PINS = os.path.join(ROOT, "scripts", "comfy_bundle.json")
PART = 1900 << 20                     # GitHub 正式版單一附件上限 2 GiB，留一點餘裕
PBS = "https://github.com/astral-sh/python-build-standalone/releases/download"
TORCH_INDEX = "https://download.pytorch.org/whl/"


def pins():
    with open(PINS, encoding="utf-8") as fh:
        return json.load(fh)


def sets(p):
    """[(正式版名稱, PyTorch版本, {版本: 設定})]：主要的一組在前，Windows on ARM 在後。"""
    base, arm = f"engines-comfyui-{p['comfyui']['tag']}-t", p["windows_arm64"]
    return [(base + p["torch"], p["torch"], p["targets"]),
            (f"{base}{arm['torch']}-windows-arm64", arm["torch"], arm["targets"])]


def bundle_name(p, target):
    return f"xconsole-comfyui-{p['comfyui']['tag']}-{target}"


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(8 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def fetch(url, dest, size=None, want=None):
    """有固定雜湊的檔放進 COMFY_DL_CACHE 重複用；快取裡的檔一樣重新核對。"""
    cache = os.environ.get("COMFY_DL_CACHE")
    keep = os.path.join(cache, want) if cache and want else None
    if keep and os.path.isfile(keep) and sha256(keep) == want:
        shutil.copyfile(keep, dest)
        return want
    req = urllib.request.Request(url, headers={"User-Agent": "xconsole-ci"})
    for i in range(3):
        try:
            with urllib.request.urlopen(req, timeout=600) as r, open(dest, "wb") as fh:
                shutil.copyfileobj(r, fh, 8 << 20)
            break
        except OSError:
            if i == 2:
                raise
            time.sleep(5 * (i + 1))
    if size is not None and os.path.getsize(dest) != size:
        raise SystemExit(f"{os.path.basename(dest)} 大小不對：{os.path.getsize(dest)}／{size}")
    got = sha256(dest)
    if want and got != want:
        raise SystemExit(f"{os.path.basename(dest)} 雜湊不對：{got}")
    if keep:
        os.makedirs(cache, exist_ok=True)
        shutil.copyfile(dest, keep + ".part")
        os.replace(keep + ".part", keep)
    return got


def unpack(archive, dest, strip=0):
    os.makedirs(dest, exist_ok=True)
    subprocess.run(["tar", "-xzf", archive, "-C", dest] + ([f"--strip-components={strip}"] if strip else []), check=True)


def site_packages(py_dir, target):
    return os.path.join(py_dir, "Lib", "site-packages") if target.startswith("windows") \
        else os.path.join(py_dir, "lib", "python3.12", "site-packages")


def build(target, out):
    p = pins()
    t = {**p["targets"], **p["windows_arm64"]["targets"]}[target]
    name = bundle_name(p, target)
    work = os.path.join(out, "work-" + target)
    shutil.rmtree(work, ignore_errors=True)
    top = os.path.join(work, "comfyui")
    os.makedirs(top)
    dl = os.path.join(work, "dl")
    os.makedirs(dl)

    fname, size, sha = p["python"]["files"][t["python"]]
    fetch(f"{PBS}/{p['python']['release']}/{fname.replace('+', '%2B')}", os.path.join(dl, "python.tar.gz"), size, sha)
    unpack(os.path.join(dl, "python.tar.gz"), top)                     # 壓縮檔裡是 python/

    c = p["comfyui"]
    fetch(f"https://codeload.github.com/comfyanonymous/ComfyUI/tar.gz/{c['commit']}", os.path.join(dl, "comfyui.tar.gz"))
    unpack(os.path.join(dl, "comfyui.tar.gz"), os.path.join(top, "ComfyUI"), strip=1)
    g = p["gguf_node"]
    fetch(f"https://codeload.github.com/{g['repo']}/tar.gz/{g['commit']}", os.path.join(dl, "gguf.tar.gz"))
    gguf = os.path.join(top, "custom_nodes", "ComfyUI-GGUF")
    unpack(os.path.join(dl, "gguf.tar.gz"), gguf, strip=1)

    # torch、torchvision、torchaudio三個一定要同一個索引、同一組版本：PyPI上較新的torchvision在Windows是只有處理器的版本
    tag = f"+{t['index']}" if t["index"] else ""
    want = t.get("want") or [f"{k}=={p[k]}{tag}" for k in ("torch", "torchvision", "torchaudio")]
    cmd = ["uv", "pip", "install", "--no-config", "--target", site_packages(os.path.join(top, "python"), target),
           "--python-platform", t["platform"], "--python-version", "3.12", "--only-binary", ":all:", "--link-mode", "copy",
           "--index-url", "https://pypi.org/simple"]
    if t["index"]:
        cmd += ["--extra-index-url", t.get("index_url") or TORCH_INDEX + t["index"], "--index-strategy", "unsafe-best-match"]
    cmd += [*want, "-r", os.path.join(top, "ComfyUI", "requirements.txt"),
            "-r", os.path.join(gguf, "requirements.txt")]
    env = {**os.environ, "MACOSX_DEPLOYMENT_TARGET": "14.0", "UV_NO_PROGRESS": "1"}
    subprocess.run(cmd, check=True, env=env)
    shutil.rmtree(dl)

    info = {"target": target, "comfyui": c["tag"], "commit": c["commit"], "torch": want[0].split("==")[1].split("+")[0], "index": t["index"],
            "python": p["python"]["version"], "gguf_node": g["commit"], "built": int(time.time())}
    with open(os.path.join(top, "xconsole-bundle.json"), "w", encoding="utf-8") as fh:
        json.dump(info, fh, ensure_ascii=False, indent=1)
    unpacked = sum(os.path.getsize(os.path.join(d, f)) for d, _, fs in os.walk(top) for f in fs)

    # 連結一律換成檔案本身：代理解壓時不收連結（擋路徑跳脫），Windows 也不一定能建連結
    archive = os.path.join(out, name + ".tar.xz")
    with open(archive, "wb") as fh:
        tar = subprocess.Popen(["tar", "-C", work, "--dereference", "--owner=0", "--group=0", "-cf", "-", "comfyui"],
                               stdout=subprocess.PIPE)
        xz = subprocess.run(["xz", "-T0", "-6", "-c"], stdin=tar.stdout, stdout=fh)
        tar.stdout.close()
        if tar.wait() or xz.returncode:
            raise SystemExit("打包失敗")
    shutil.rmtree(work)

    whole = sha256(archive)
    parts = []
    with open(archive, "rb") as src:
        n = 1
        while True:
            chunk_path = f"{archive}.{n:03d}"
            h, size = hashlib.sha256(), 0
            with open(chunk_path, "wb") as dst:
                while size < PART:
                    buf = src.read(min(8 << 20, PART - size))
                    if not buf:
                        break
                    dst.write(buf)
                    h.update(buf)
                    size += len(buf)
            if not size:
                os.remove(chunk_path)
                break
            parts.append({"name": os.path.basename(chunk_path), "size": size, "sha256": h.hexdigest()})
            n += 1
    total = os.path.getsize(archive)
    os.remove(archive)
    desc = {**info, "name": name, "size": total, "sha256": whole, "unpacked": unpacked, "parts": parts}
    with open(os.path.join(out, name + ".json"), "w", encoding="utf-8") as fh:
        json.dump(desc, fh, ensure_ascii=False, indent=1)
    print(f"{target}：{total / 2**30:.2f} GiB，{len(parts)} 個檔，解開 {unpacked / 2**30:.2f} GiB")
    return desc


def manifest(out, release):
    p = pins()
    torch, want = next(((v, ts) for rel, v, ts in sets(p) if rel == release), (None, None))
    if not want:
        raise SystemExit(f"scripts/comfy_bundle.json 沒有 {release} 這一組")
    targets = {}
    for t in want:
        path = os.path.join(out, bundle_name(p, t) + ".json")
        if not os.path.isfile(path):
            raise SystemExit(f"缺 {t} 的套件說明（{path}）")
        with open(path, encoding="utf-8") as fh:
            d = json.load(fh)
        targets[t] = {k: d[k] for k in ("name", "size", "sha256", "unpacked", "parts", "index")}
    m = {"release": release, "comfyui": p["comfyui"]["tag"], "commit": p["comfyui"]["commit"], "torch": torch,
         "python": p["python"]["version"], "targets": targets}
    path = os.path.join(out, "xconsole-comfyui-manifest.json")
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(m, fh, ensure_ascii=False, indent=1)
    pin = {"comfyui" if want is p["targets"] else "comfyui.windows_arm64": {"release": release, "manifest": {"size": os.path.getsize(path), "sha256": sha256(path)}}}
    print(f"套件說明檔：{path}\n寫進 agent/engines.json：\n{json.dumps(pin, ensure_ascii=False)}")


def main(argv):
    if argv[:1] == ["sets"]:
        p = pins()
        print(json.dumps([{"release": rel, "targets": {t: bundle_name(p, t) + ".json" for t in ts}} for rel, _, ts in sets(p)]))
    elif argv[:1] == ["build"] and len(argv) >= 4 and argv[2] == "--out":
        os.makedirs(argv[3], exist_ok=True)
        build(argv[1], argv[3])
    elif argv[:1] == ["manifest"] and len(argv) >= 4 and argv[2] == "--release":
        manifest(argv[1], argv[3])
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
