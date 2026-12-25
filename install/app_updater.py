#!/usr/bin/env python3
"""桌面App遠端更新（工作站清單 #30）：照主控台給的版本號，自己問 GitHub 拿安裝檔與官方 sha256、下載、核對，再裝到這台。

信任只放在固定的 repo 與 GitHub API 公布的 sha256（TLS 照常驗證）；主控台與代理能決定的只有版本號。
只更新已經裝了桌面App的地方，使用者正開著App就等它關掉，不替人關掉正在用的程式。

Linux、macOS：代理是一般權限的專用帳號，改不了系統的程式。安裝程式另外放一份 root 擁有的這支，
由 systemd path 單元（Linux）或 launchd WatchPaths（macOS）看到代理寫的要求檔就以 root 跑一次（--serve）。
Windows：代理本身以 SYSTEM 執行，直接呼叫 run()；桌面App是裝在每位使用者自己的資料夾，
所以安裝檔改以登入中的那位使用者身分靜默安裝（一次性的排程工作）。
只用標準函式庫。
"""
import argparse
import base64
import hashlib
import json
import os
import platform
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

REPO = os.environ.get("XCONSOLE_UPDATE_REPO", "guessleej/xConsole")
GH_API = os.environ.get("XCONSOLE_GH_API", "https://api.github.com")
OS = "windows" if os.name == "nt" else ("darwin" if sys.platform == "darwin" else "linux")
VER_RX = re.compile(r"\d{4}\.\d{1,2}\.\d{1,3}")
ID_RX = re.compile(r"[\w.-]{1,64}")
MAX_SIZE = 600 << 20
MAC_APP = os.environ.get("XCONSOLE_MAC_APP", "/Applications/xConsole.app")
MAC_BUNDLE_ID = "tw.xcloudinfo.xconsole"
DEB_PKG = "x-console"
APP_PROC = "xConsole"


def ver_tuple(v):
    m = re.match(r"(\d+)\.(\d+)\.(\d+)", str(v or ""))
    return tuple(int(x) for x in m.groups()) if m else None


def sh(cmd, timeout=120, env=None):
    p = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
                       env=env, check=False)
    return p.returncode, p.stdout, p.stderr


def asset_rx(version):
    arm = platform.machine().lower() in ("arm64", "aarch64")
    v = re.escape(version)
    if OS == "windows":
        return rf"xConsole_{v}_{'windows-arm64' if arm else 'x64'}-setup\.exe"
    if OS == "darwin":
        return rf"xConsole_{v}_{'aarch64' if arm else 'x64'}\.dmg"
    return rf"xConsole_{v}_{'arm64' if arm else 'amd64'}\.deb"


def gh_token(status_dir):
    """狀態資料夾裡放了 github-token（只放唯讀的公開權杖）就帶上：一小時 5,000 次，不帶時同一個出口一小時只有 60 次。"""
    try:
        with open(os.path.join(status_dir, "github-token"), encoding="utf-8") as fh:
            return fh.read(4096).strip() or None
    except OSError:
        return None


def release_asset(version, token=None):
    """回 (檔名, 下載網址, sha256)。網址與 sha256 一律自己問 GitHub，不收別人給的；權杖只送給 GH_API。"""
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "xconsole-app-updater"}
    if token:
        headers["Authorization"] = "Bearer " + token
    req = urllib.request.Request(f"{GH_API}/repos/{REPO}/releases/tags/v{version}", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            rel = json.loads(r.read(4 << 20))
    except urllib.error.HTTPError as ex:
        if ex.code == 404:
            raise RuntimeError(f"GitHub 上沒有 v{version} 這一版") from ex
        raise RuntimeError(f"問 GitHub 失敗（HTTP {ex.code}）") from ex
    if rel.get("draft") or rel.get("prerelease"):
        raise RuntimeError(f"v{version} 不是正式版，不裝")
    rx = asset_rx(version)
    for a in rel.get("assets") or []:
        if not re.fullmatch(rx, str(a.get("name") or "")):
            continue
        d = str(a.get("digest") or "")
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", d):
            raise RuntimeError(f"{a['name']} 沒有 GitHub 公布的 sha256，不下載")
        if int(a.get("size") or 0) > MAX_SIZE:
            raise RuntimeError(f"{a['name']} 大得不合理，不下載")
        return a["name"], a["browser_download_url"], d[7:]
    raise RuntimeError(f"v{version} 沒有這台用得到的安裝檔")


def download(url, sha256, dest):
    part = dest + ".part"
    h, n = hashlib.sha256(), 0
    req = urllib.request.Request(url, headers={"User-Agent": "xconsole-app-updater"})
    with urllib.request.urlopen(req, timeout=60) as r, open(part, "wb") as fh:
        while True:
            chunk = r.read(1 << 20)
            if not chunk:
                break
            n += len(chunk)
            if n > MAX_SIZE:
                raise RuntimeError("下載的檔案大得不合理，停止")
            h.update(chunk)
            fh.write(chunk)
    if h.hexdigest() != sha256:
        os.remove(part)
        raise RuntimeError("安裝檔的 sha256 跟 GitHub 公布的不一樣，已刪除，不安裝")
    os.replace(part, dest)
    return dest


# ---- 這台裝了哪些、誰正在用

WIN_INFO_PS = r"""
$ErrorActionPreference = 'SilentlyContinue'
$own = @{}
foreach ($p in Get-CimInstance Win32_Process -Filter "Name='explorer.exe' OR Name='xConsole.exe'") {
  $s = (Invoke-CimMethod -InputObject $p -MethodName GetOwnerSid).Sid
  if ($s) { $own["$s|$($p.Name.ToLower())"] = 1 }
}
$out = @()
foreach ($k in Get-ChildItem 'HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList') {
  $sid = $k.PSChildName
  $dir = (Get-ItemProperty -LiteralPath $k.PSPath).ProfileImagePath
  if (-not $dir) { continue }
  $exe = Join-Path $dir 'AppData\Local\xConsole\xConsole.exe'
  if (-not (Test-Path -LiteralPath $exe)) { continue }
  $name = $sid
  try { $name = (New-Object Security.Principal.SecurityIdentifier $sid).Translate([Security.Principal.NTAccount]).Value } catch {}
  $out += [pscustomobject]@{ sid = $sid; user = $name; version = (Get-Item -LiteralPath $exe).VersionInfo.ProductVersion;
    logged_on = [bool]$own["$sid|explorer.exe"]; running = [bool]$own["$sid|xconsole.exe"] }
}
ConvertTo-Json -Compress -InputObject @($out)
"""

WIN_RUN_AS_PS = r"""
$ErrorActionPreference = 'Stop'
$t = 'xConsole App Update ' + $env:XC_SID
$a = New-ScheduledTaskAction -Execute $env:XC_SETUP -Argument '/S'
$p = New-ScheduledTaskPrincipal -UserId $env:XC_USER -LogonType Interactive -RunLevel Limited
Register-ScheduledTask -TaskName $t -Action $a -Principal $p -Force | Out-Null
try {
  Start-ScheduledTask -TaskName $t
  $end = (Get-Date).AddMinutes(10)
  do { Start-Sleep 2; $s = (Get-ScheduledTask -TaskName $t).State } while ($s -in 'Running', 'Queued' -and (Get-Date) -lt $end)
  (Get-ScheduledTaskInfo -TaskName $t).LastTaskResult
} finally { Unregister-ScheduledTask -TaskName $t -Confirm:$false }
"""


def powershell(script, env=None, timeout=120):
    enc = base64.b64encode(script.encode("utf-16-le")).decode()
    return sh(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-EncodedCommand", enc],
              timeout=timeout, env=env)


def running_unix():
    try:
        return sh(["pgrep", "-x", APP_PROC], timeout=10)[0] == 0
    except (OSError, subprocess.SubprocessError):
        return False


def installed():
    """[{user, version, running, logged_on}]；沒裝回空清單。Linux 只認用 .deb 裝的（AppImage 是使用者自己放的檔，不替人換）。"""
    if OS == "windows":
        rc, out, _ = powershell(WIN_INFO_PS, timeout=60)
        try:
            rows = json.loads(out.strip() or "[]") if rc == 0 else []
        except ValueError:
            rows = []
        rows = rows if isinstance(rows, list) else [rows]
        return [{"sid": r.get("sid"), "user": r.get("user"), "version": ".".join(map(str, ver_tuple(r.get("version")) or ())),
                 "logged_on": bool(r.get("logged_on")), "running": bool(r.get("running"))} for r in rows if isinstance(r, dict)]
    if OS == "darwin":
        try:
            with open(os.path.join(MAC_APP, "Contents", "Info.plist"), "rb") as fh:
                info = plistlib.load(fh)
        except (OSError, ValueError, plistlib.InvalidFileException):
            return []
        return [{"user": None, "version": str(info.get("CFBundleShortVersionString") or ""), "running": running_unix(),
                 "logged_on": True}]
    try:
        rc, out, _ = sh(["dpkg-query", "-W", "-f", "${Status}|${Version}", DEB_PKG], timeout=20)
    except (OSError, subprocess.SubprocessError):
        return []
    st, _, ver = out.partition("|")
    if rc != 0 or "installed" not in st.split():
        return []
    return [{"user": None, "version": ver.strip(), "running": running_unix(), "logged_on": True}]


# ---- 安裝

def install_mac(dmg, version):
    if running_unix():
        return "waiting", "這台的使用者正開著 xConsole，關掉後就會換上新版"
    mnt = tempfile.mkdtemp(prefix="xc-app-")
    rc, _, err = sh(["hdiutil", "attach", "-nobrowse", "-readonly", "-noautoopen", "-mountpoint", mnt, dmg], timeout=300)
    if rc != 0:
        raise RuntimeError(f"打不開安裝檔：{err.strip()[:200]}")
    try:
        src = os.path.join(mnt, "xConsole.app")
        with open(os.path.join(src, "Contents", "Info.plist"), "rb") as fh:
            info = plistlib.load(fh)
        if info.get("CFBundleIdentifier") != MAC_BUNDLE_ID or str(info.get("CFBundleShortVersionString")) != version:
            raise RuntimeError("安裝檔裡的程式不是這一版的 xConsole，不安裝")
        parent = os.path.dirname(MAC_APP)
        new, old = os.path.join(parent, ".xConsole.app.new"), os.path.join(parent, ".xConsole.app.old")
        for d in (new, old):
            shutil.rmtree(d, ignore_errors=True)
        rc, _, err = sh(["ditto", src, new], timeout=600)
        if rc != 0:
            raise RuntimeError(f"複製新版失敗：{err.strip()[:200]}")
        st = os.stat(MAC_APP)
        sh(["chown", "-R", f"{st.st_uid}:{st.st_gid}", new], timeout=120)   # 照原本的擁有者，原本自己裝的人之後仍能自己更新
        os.rename(MAC_APP, old)
        try:
            os.rename(new, MAC_APP)
        except OSError:
            os.rename(old, MAC_APP)
            raise
        shutil.rmtree(old, ignore_errors=True)
    finally:
        sh(["hdiutil", "detach", mnt, "-force"], timeout=120)
        shutil.rmtree(mnt, ignore_errors=True)
    return None, None


def install_deb(deb):
    if running_unix():
        return "waiting", "這台的使用者正開著 xConsole，關掉後就會換上新版"
    env = dict(os.environ, DEBIAN_FRONTEND="noninteractive")
    cmd = ["apt-get", "install", "-y", "--no-install-recommends", deb] if shutil.which("apt-get") else ["dpkg", "-i", deb]
    rc, out, err = sh(cmd, timeout=1800, env=env)
    if rc != 0:
        raise RuntimeError(f"套件安裝失敗：{(err or out).strip()[-300:]}")
    return None, None


def install_windows(setup, rows):
    """每位裝了舊版的使用者各裝一次：登入中、沒開著 App 的才裝；其他人等。回 (等的原因清單, 失敗清單)。"""
    rc, _, err = sh(["icacls", setup, "/grant", "*S-1-5-32-545:(RX)"], timeout=60)   # 只讓使用者讀得到這一個檔，資料夾照舊
    if rc != 0:
        raise RuntimeError(f"設定安裝檔權限失敗：{err.strip()[:200]}")
    waits, fails = [], []
    for r in rows:
        who = r.get("user") or r.get("sid")
        if not r.get("logged_on"):
            waits.append(f"{who}：等這位使用者登入")
            continue
        if r.get("running"):
            waits.append(f"{who}：正開著 xConsole，關掉後就會換上新版")
            continue
        env = dict(os.environ, XC_SETUP=setup, XC_USER=str(r.get("user") or ""), XC_SID=str(r.get("sid") or ""))
        rc, out, err = powershell(WIN_RUN_AS_PS, env=env, timeout=900)
        code = (out.strip().splitlines() or ["?"])[-1]
        if rc != 0 or code != "0":
            fails.append(f"{who}：安裝程式結束碼 {code}" + (f"（{err.strip()[:160]}）" if err.strip() else ""))
    return waits, fails


def run(version, req_id, status_dir):
    """整個流程。結果寫到 status_dir/status.json（版本、要求編號、狀態、說明、各位使用者裝了哪一版）。"""
    def put(state, detail, rows=None):
        save_status(status_dir, {"version": version, "id": req_id, "state": state, "detail": detail, "at": int(time.time()),
                                 "installed": rows if rows is not None else installed()})
        return state

    if not VER_RX.fullmatch(str(version or "")) or not ID_RX.fullmatch(str(req_id or "")):
        return put("failed", "版本號或要求編號格式不對")
    try:
        rows = installed()
        if not rows:
            return put("skipped", "這台沒有裝桌面App（Linux 只更新用 .deb 裝的）", rows)
        old = [r for r in rows if ver_tuple(r["version"]) != ver_tuple(version)]
        if not old:
            return put("done", f"已經是 {version}", rows)
        put("working", f"下載 v{version} 的安裝檔並核對 sha256", rows)
        name, url, sha = release_asset(version, gh_token(status_dir))
        dl = os.path.join(status_dir, "dl")
        os.makedirs(dl, mode=0o700, exist_ok=True)
        for f in os.listdir(dl):
            if f != name:
                os.remove(os.path.join(dl, f))
        path = os.path.join(dl, name)
        if not (os.path.isfile(path) and file_sha256(path) == sha):
            download(url, sha, path)
        put("working", f"安裝 v{version}", rows)
        if OS == "windows":
            waits, fails = install_windows(path, old)
            if fails:
                return put("failed", "；".join(fails))
            if waits:
                return put("waiting", "；".join(waits))
        else:
            state, why = install_mac(path, version) if OS == "darwin" else install_deb(path)
            if state:
                return put(state, why, rows)
        rows = installed()
        left = [r for r in rows if ver_tuple(r["version"]) != ver_tuple(version)]
        if left:
            return put("failed", "裝完再查，版本還是舊的：" + "、".join(f"{r.get('user') or '這台'} {r['version']}" for r in left), rows)
        shutil.rmtree(dl, ignore_errors=True)
        return put("done", f"已換上 {version}", rows)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError, urllib.error.URLError) as ex:
        return put("failed", str(ex)[:300])


def file_sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def save_status(status_dir, obj):
    """狀態檔裡有各位使用者的帳號與版本：只給root與代理讀（群組跟著安裝時設好的狀態資料夾）。"""
    os.makedirs(status_dir, mode=0o750, exist_ok=True)
    p = os.path.join(status_dir, "status.json")
    fd, tmp = tempfile.mkstemp(dir=status_dir, prefix=".status-")
    # 權限改在檔案描述符上、寫內容之前就定好：不經路徑，換不了符號連結
    if hasattr(os, "fchown") and os.geteuid() == 0:
        os.fchown(fd, -1, os.stat(status_dir).st_gid)
    if hasattr(os, "fchmod"):
        os.fchmod(fd, stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False)
    os.replace(tmp, p)


def load_status(status_dir):
    try:
        with open(os.path.join(status_dir, "status.json"), encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def read_request(path):
    """root 讀代理寫的要求檔：不跟隨符號連結、只收一般小檔，內容只取版本號與要求編號。"""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    try:
        st = os.fstat(fd)
        if not (st.st_mode & 0o170000 == 0o100000) or st.st_size > 4096:
            raise ValueError("要求檔不是一般的小檔")
        req = json.loads(os.read(fd, 4096) or b"{}")
    finally:
        os.close(fd)
    if not isinstance(req, dict):
        raise ValueError("要求檔內容不對")
    return str(req.get("version") or ""), str(req.get("id") or "")


def serve(request, status_dir):
    """root 模式：處理一次要求。同一時間只跑一個（鎖檔放在 root 擁有的狀態資料夾）。"""
    import fcntl
    os.makedirs(status_dir, mode=0o750, exist_ok=True)
    with open(os.path.join(status_dir, ".lock"), "w") as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        err = None
        for _ in range(3):                 # launchd 可能在代理寫到一半就叫起來：讀不懂就等一下再讀
            try:
                version, req_id = read_request(request)
                break
            except (OSError, ValueError) as ex:
                err = ex
                time.sleep(1)
        else:
            save_status(status_dir, {"version": None, "id": None, "state": "failed", "detail": f"讀不了要求檔：{err}",
                                     "at": int(time.time()), "installed": installed()})
            return 1
        cur = load_status(status_dir) or {}
        if cur.get("id") == req_id and cur.get("state") in ("done", "skipped", "failed"):
            return 0                       # 同一筆要求已經有結果：檔案只是被重新寫過
        return 0 if run(version, req_id, status_dir) in ("done", "skipped", "waiting") else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--serve", metavar="要求檔", help="root 模式：讀代理寫的要求檔，處理一次")
    ap.add_argument("--status-dir", required=True)
    ap.add_argument("--version")
    ap.add_argument("--id", default="manual")
    a = ap.parse_args()
    if a.serve:
        sys.exit(serve(a.serve, a.status_dir))
    if a.version:
        st = run(a.version, a.id, a.status_dir)
        print(json.dumps(load_status(a.status_dir), ensure_ascii=False))
        sys.exit(0 if st in ("done", "skipped", "waiting") else 1)
    print(json.dumps(installed(), ensure_ascii=False))


if __name__ == "__main__":
    main()
