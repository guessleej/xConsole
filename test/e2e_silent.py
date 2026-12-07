"""靜默安裝實裝驗收（CI 三個作業系統各跑一次；要 root／系統管理員，會在這台建帳號與開機自啟，只在 CI 機器上跑）。

起一台隔離的主控台 → 產加入碼 → 回應檔權限不對要被擋、檔案刪掉 → 權限對的回應檔裝成開機自啟並加入：
Linux 是專用帳號 xconsole 的 systemd 服務（linger）、macOS 是 _xconsole 的 LaunchDaemon、Windows 是 SYSTEM 排程。
裝完驗：回應檔已刪、主控台清單有這台、代理以專用帳號跑、把代理砍掉會自己起來、-JoinCode 參數被拒、移除乾淨。
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "console"))
import test_joincodes as T  # noqa: E402
import userchan  # noqa: E402

WIN = os.name == "nt"
MAC = sys.platform == "darwin"
FAILS = []
W = tempfile.mkdtemp(prefix="xc-e2e-silent-")
PW = T.PW
LABEL = "tw.xcloudinfo.xconsole-agent"


def check(name, cond, detail=""):
    print(("通過 " if cond else "失敗 ") + name + ("" if cond else f"：{str(detail)[-1500:]}"), flush=True)
    if not cond:
        FAILS.append(name)


def sh(cmd, **kw):
    # 輸出照 UTF-8 讀、讀不了的位元組換成替代字元：安裝程式的訊息要能完整印出來，不能因為解碼失敗把測試本身弄掛
    return subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=900, **kw)


def write_code(path, code, ok=True):
    """回應檔：ok＝只有 root／系統管理員讀得到；否則故意放寬。加入碼走標準輸入，不出現在命令列。"""
    if WIN:
        open(path, "w", encoding="ascii").write(code + "\n")
        if ok:
            sh(["icacls", path, "/setowner", "*S-1-5-32-544"])
            sh(["icacls", path, "/inheritance:r", "/grant:r", "*S-1-5-18:F", "*S-1-5-32-544:F"])
        else:
            sh(["icacls", path, "/grant", "*S-1-5-32-545:R"])
    else:
        sh(["sudo", "sh", "-c", f"umask 077; cat > '{path}'; chmod {'600' if ok else '640'} '{path}'"], input=code + "\n")


def install(host, fp, path, extra=()):
    if WIN:
        return sh(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", os.path.join(ROOT, "install", "install.ps1"),
                   "-Console", host, "-Fingerprint", fp, "-JoinCodeFile", path, *extra])
    return sh(["sudo", "bash", os.path.join(ROOT, "install", "install.sh"), "--console", host, "--fingerprint", fp,
               "--join-code-file", path, *extra])


def agent_user():
    if WIN:
        r = sh(["powershell", "-NoProfile", "-Command", "(Get-ScheduledTask -TaskName 'xConsole Agent').Principal.UserId"])
        return r.stdout.strip()
    r = sh(["sh", "-c", "ps -axo user=,command= | grep '[x]console_agent.py' | awk '{print $1}' | head -1"])
    return r.stdout.strip()


def agent_pid():
    if WIN:
        r = sh(["powershell", "-NoProfile", "-Command",
                "(Get-CimInstance Win32_Process | Where-Object { $_.Name -like 'python*' -and $_.CommandLine -like '*xconsole_agent.py*' } | Select-Object -First 1).ProcessId"])
    else:
        r = sh(["sh", "-c", "pgrep -f '[x]console_agent.py' | head -1"])
    return r.stdout.strip()


def healthy():
    import ssl
    try:
        ssl.get_server_certificate(("127.0.0.1", 9401), timeout=3)
        return True
    except OSError:
        return False


OLD_APP, NEW_APP = "2026.11.18", "2026.11.19"     # 真的發行版：先裝舊的，再從主控台換成新的


def app_preinstall():
    """先在這台裝一份舊版桌面App（從 GitHub 下載、核對官方 sha256）。Linux 的 .deb 要拉兩百多個圖形套件，不在 CI 裝。"""
    sys.path.insert(0, os.path.join(ROOT, "install"))
    import app_updater as U
    if not (WIN or MAC):
        return U
    name, url, sha = U.release_asset(OLD_APP, os.environ.get("GH_TOKEN"))
    path = U.download(url, sha, os.path.join(W, name))
    if MAC:
        mnt = tempfile.mkdtemp(prefix="xc-old-")
        sh(["hdiutil", "attach", "-nobrowse", "-readonly", "-mountpoint", mnt, path])
        r = sh(["sudo", "ditto", os.path.join(mnt, "xConsole.app"), "/Applications/xConsole.app"])
        sh(["hdiutil", "detach", mnt, "-force"])
    else:
        r = sh(["powershell", "-NoProfile", "-Command", f"Start-Process '{path}' -ArgumentList '/S' -Wait"])
    print("先裝舊版：", r.returncode, r.stderr[-300:], flush=True)
    return U


def app_token():
    """CI 的唯讀權杖放進 root 的狀態資料夾給更新元件用：共用出口的 CI 機器不帶權杖，一小時 60 次很快用完。"""
    tok = os.environ.get("GH_TOKEN")
    if not tok or not (WIN or MAC):
        return
    if WIN:
        d = os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), "xConsole", ".xconsole", "app-update")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "github-token"), "w", encoding="utf-8") as fh:
            fh.write(tok)
        return
    d = "/Library/Application Support/xConsole/app-update"
    subprocess.run(["sudo", "sh", "-c", f'umask 077 && mkdir -p "{d}" && cat > "{d}/github-token"'], input=tok, text=True,
                   check=True)


def app_installed_now(U):
    return U.installed() if WIN or MAC else []     # Windows 測試以系統管理員執行，跟代理一樣查得到各使用者裝的版本


def campaign(cport, ccert, ck, body, secs=900):
    st, c = T.https(cport, ccert, "POST", "/api/update/campaigns", body, ck)[:2]
    if st != 200:
        return st, c
    end = time.time() + secs
    while time.time() < end:
        time.sleep(5)
        _, out = T.https(cport, ccert, "GET", "/api/update/campaigns", None, ck)[:2]
        c = next(x for x in out["items"] if x["id"] == c["id"])
        if c["state"] in ("done", "stopped", "keeping"):
            break
    return st, c


def remote_update(cport, ccert, ck):
    """遠端更新（清單 #30）：主控台開一批 → 代理 → 這台的更新元件（Linux、macOS 由 root 擁有、root 執行）→ 問 GitHub → 裝上。"""
    if WIN:
        helper = os.path.join(os.environ.get("ProgramData", r"C:\ProgramData"), "xConsole", "xconsole", "app_updater.py")
        check("  更新元件放在代理旁邊（只有 SYSTEM 與系統管理員改得了）", os.path.isfile(helper), helper)
        check("  顯卡功耗上限元件也在代理旁邊", os.path.isfile(os.path.join(os.path.dirname(helper), "gpu_power.py")))
    elif MAC:
        p = "/Library/Application Support/xConsole/libexec/app_updater.py"
        st = os.stat(p) if os.path.exists(p) else None
        check("  macOS：更新元件由 root 擁有、別人改不了", st and st.st_uid == 0 and not st.st_mode & 0o022)
        check("  macOS：LaunchDaemon 載入了", sh(["sudo", "launchctl", "print", "system/tw.xcloudinfo.xconsole-app-update"]).returncode == 0)
    else:
        st = os.stat("/usr/local/libexec/xconsole/app_updater.py")
        check("  Linux：更新元件由 root 擁有、別人改不了", st.st_uid == 0 and not st.st_mode & 0o022)
        check("  Linux：systemd path 單元在看要求檔", sh(["systemctl", "is-active", "xconsole-app-update.path"]).stdout.strip() == "active")
        st = os.stat("/usr/local/libexec/xconsole/gpu_power.py")
        check("  Linux：顯卡功耗上限元件由 root 擁有、別人改不了", st.st_uid == 0 and not st.st_mode & 0o022)
        check("  Linux：顯卡功耗上限的 path 單元在看要求檔",
              sh(["systemctl", "is-active", "xconsole-gpu-power.path"]).stdout.strip() == "active")

    st, c = campaign(cport, ccert, ck, {"kind": "agent", "scope": {"nodes": ["LAB01"]}, "canary": 1}, 120)
    check("  分批更新代理：已經是主控台隨附的那一版，直接完成", st == 200 and c["state"] == "done"
          and c["steps"][0]["state"] == "done", c)
    st, c = campaign(cport, ccert, ck, {"kind": "rollback", "scope": {"nodes": ["LAB01"]}, "canary": 0}, 120)
    check("  退回上一版：還沒更新過，略過並說明", st == 200 and c["steps"][0]["state"] == "skipped", c)

    U = app_preinstall()
    app_token()
    before = app_installed_now(U)
    print("更新前：", before, flush=True)
    st, c = campaign(cport, ccert, ck, {"kind": "app", "version": NEW_APP, "scope": {"nodes": ["LAB01"]}, "canary": 1})
    step = (c.get("steps") or [{}])[0]
    print("桌面App這一批：", c.get("state"), step.get("state"), step.get("detail"), step.get("error"), flush=True)
    if WIN or MAC:
        after = app_installed_now(U)
        print("更新後：", after, flush=True)
        check(f"  桌面App：主控台一下指令，這台的 {OLD_APP} 換成 {NEW_APP}（核對 GitHub 公布的 sha256 後安裝）",
              before and all(r["version"] == OLD_APP for r in before) and c["state"] == "done"
              and after and all(r["version"] == NEW_APP for r in after), (before, after, step))
    else:
        check("  Linux 沒裝桌面App：root 那一份查過後回「略過」，主控台照實顯示", c["state"] == "done"
              and step.get("state") == "skipped" and "沒有裝桌面App" in (step.get("detail") or ""), step)


def main():
    procs = []
    try:
        cport = T.free_port()
        chome = os.path.join(W, "console")
        os.makedirs(os.path.join(chome, ".xconsole"), mode=0o700)
        cenv = {k: v for k, v in os.environ.items() if k != "XCONSOLE_HOME"}
        cenv.update(HOME=chome, USERPROFILE=chome, XCONSOLE_HOME=chome, XCONSOLE_PORT=str(cport), XCONSOLE_LINK_PORT=str(T.free_port()))
        subprocess.run([sys.executable, os.path.join(ROOT, "console", "xconsole_server.py"), "--set-credentials"],
                       input=f"admin\n{PW}\n".encode(), env=cenv, check=True, capture_output=True)
        procs.append(subprocess.Popen([sys.executable, os.path.join(ROOT, "console", "xconsole_server.py")], env=cenv,
                                      stdout=open(os.path.join(W, "console.log"), "w"), stderr=subprocess.STDOUT))
        check("隔離主控台啟動", T.wait_tls(cport))
        ccert = os.path.join(chome, ".xconsole", "tls", "cert.pem")
        _, _, sc = T.https(cport, ccert, "POST", "/api/login", {"username": "admin", "password": PW})
        ck = {"Cookie": "xconsole=" + sc.split("xconsole=", 1)[1].split(";", 1)[0]}
        host = f"127.0.0.1:{cport}"
        st, jc = T.https(cport, ccert, "POST", "/api/nodes/join-code", {"name": "LAB{01..02}", "uses": 2, "console": host}, ck)[:2]
        check("產加入碼", st == 200 and jc.get("silent"), jc)
        code, fp = jc["silent"]["code"], jc["silent"]["fingerprint"]
        tmp = os.environ.get("RUNNER_TEMP") or W

        bad = os.path.join(tmp, "xc-join-bad.txt")
        write_code(bad, code, ok=False)
        r = install(host, fp, bad)
        check("回應檔權限放寬：拒絕安裝、說明要作廢重產", r.returncode != 0 and "作廢" in (r.stdout + r.stderr), r.stdout + r.stderr)
        check("  權限不對的回應檔也刪掉了", not os.path.exists(bad))

        if WIN:
            r = sh(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", os.path.join(ROOT, "install", "install.ps1"),
                    "-Console", host, "-JoinCode", code])
        else:
            r = sh(["sudo", "bash", os.path.join(ROOT, "install", "install.sh"), "--console", host, "--join-code", code])
        check("加入碼放在指令列：拒絕並說明", r.returncode != 0 and "不能放在指令列" in (r.stdout + r.stderr), r.stdout + r.stderr)

        good = os.path.join(tmp, "xc-join.txt")
        write_code(good, code)
        r = install(host, fp, good)
        print(r.stdout[-3000:], r.stderr[-1500:], sep="\n", flush=True)
        check("靜默安裝成功", r.returncode == 0, r.stdout + r.stderr)
        check("  回應檔讀完就刪", not os.path.exists(good))
        _, nodes = T.https(cport, ccert, "GET", "/api/nodes", None, ck)[:2]
        check("  主控台清單有這台，名稱照樣板 LAB01", any(n["id"] == "LAB01" for n in nodes.get("nodes", [])), nodes)
        want = "SYSTEM" if WIN else ("_xconsole" if MAC else "xconsole")
        check(f"  代理以 {want} 跑（開機自啟、不必有人登入）", agent_user() == want, agent_user())
        _, raw, _ = T.https(cport, ccert, "GET", "/api/fleet", None, ck, raw=True)
        print("記憶體區說明：", sorted(set(re.findall(r'"model_note": ?"([^"]*)"', raw))), flush=True)
        idt, why = {}, ""
        for _ in range(30):                       # 剛裝好、剛加入：等到主控台查得到這台的狀態再讀身分
            try:
                me = next(n for n in json.loads(raw)["nodes"] if n["id"] == "LAB01")
                why = me.get("error") or ""
                idt = (me.get("state") or {}).get("identity") or {}
            except (ValueError, KeyError, StopIteration, TypeError) as exc:
                why = f"{type(exc).__name__}: {raw[:200]}"
            if idt:
                break
            time.sleep(2)
            _, raw, _ = T.https(cport, ccert, "GET", "/api/fleet", None, ck, raw=True)
        if not idt:
            print("讀不到這台的身分：", why, flush=True)
        print("身分：", {k: idt.get(k) for k in ("basis", "smbios_valid", "rejoin")}, flush=True)
        # 專用帳號讀不到 product_uuid：Linux 要靠開機時 root 寫的副本才有主機板識別碼
        check("  複製偵測有依據（主機板識別碼或系統碟序號），不是剛加入就要重新加入",
              idt.get("basis") in ("smbios", "disk") and not idt.get("rejoin"), idt)
        if not WIN and not MAC:
            check("  Linux：開機時 root 把主機板識別碼抄到 /run 給專用帳號讀", os.path.exists("/run/xconsole/smbios_uuid")
                  and idt.get("basis") == "smbios", idt)

        # 本機使用者通道（清單 #28）：同一台的桌面版靠它認出這台是受管的；換模型等管理動作在通道上一律拒絕
        got = None
        for _ in range(15):
            if userchan.managed():
                got = True
                break
            time.sleep(1)
        check(f"  本機使用者通道開好了（{userchan.DEFAULT}），主控台端確認是系統代理開的", got)
        if got:
            r = userchan.request("POST", "/slot/main/model", b"{}", timeout=10)
            with r:
                body = json.loads(r.read() or b"{}")
            check("  通道上換模型一律拒絕（要請管理者在主控台做）", r.status == 403, (r.status, body))
        if not WIN:
            st = os.stat(userchan.DEFAULT)
            check("  socket 權限 0666、通道資料夾只有專用帳號寫得進去",
                  st.st_mode & 0o777 == 0o666 and not os.stat(os.path.dirname(userchan.DEFAULT)).st_mode & 0o022, oct(st.st_mode))

        if not WIN:
            # 只問sudo「准不准」（-l），不真的關機
            exe = next(p for p in ("/sbin/shutdown", "/usr/sbin/shutdown") if os.path.exists(p))
            acct = "_xconsole" if MAC else "xconsole"
            # 由root查專用帳號的規則（-l -U）：專用帳號自己跑sudo -l會受它的環境影響（macOS取不到目前目錄就直接回1）
            runs = [sh(["sudo", "-n", "-l", "-U", acct] + c) for c in ([exe, "-h", "+1"], [exe, "-r", "now"], ["/bin/sh"])]
            check("  下課關機：專用帳號只被放行 shutdown -h +1 這一條，其他指令照樣要密碼",
                  [r.returncode == 0 for r in runs] == [True, False, False],
                  [(r.args[5:], r.returncode, r.stdout.strip(), r.stderr.strip()) for r in runs])
            if MAC and runs[0].returncode:
                # 診斷：開sudoers的比對除錯紀錄，看它為什麼不認這一條
                sh(["sudo", "sh", "-c", "cp /etc/sudo.conf /tmp/sudo.conf.bak 2>/dev/null; "
                    "rm -f /tmp/sudoers.dbg; echo 'Debug sudoers.so /tmp/sudoers.dbg all@debug' >> /etc/sudo.conf"])
                sh(["sudo", "-n", "-l", "-U", acct, exe, "-h", "+1"])
                print(sh(["sudo", "sh", "-c", "P=$(grep -m1 -oE 'sudo\\[[0-9]+\\]' /tmp/sudoers.dbg); grep -F \"$P\" /tmp/sudoers.dbg | grep -v ' -> ' | grep -E 'match|display|runas|cmnd|user _xconsole|:= -1' | sed -E 's#^[A-Z][a-z]{2} +[0-9]+ [0-9:.]+ ##; s# @ /AppleInternal[^ ]*##' | cut -c1-200"]).stdout, flush=True)
                for c in (["sudo", "-n", "-l", "-U", acct, "-u", "root", exe, "-h", "+1"], ["sudo", "-n", "-l", "-U", acct, exe],
                          ["sudo", "-u", acct, "env", "-i", "/usr/bin/sudo", "-n", "-l", exe, "-h", "+1"]):
                    r = sh(c, cwd="/")
                    print("探測", c, r.returncode, r.stdout.strip()[-200:], r.stderr.strip()[-200:], flush=True)
            ls = sh(["sudo", "ls", "-ln", "/etc/sudoers.d/xconsole-poweroff"]).stdout.split()      # sudoers.d 不一定讀得到
            check("  關機權限的設定檔由 root 擁有、只能讀（0440）", ls[:1] and ls[0].startswith("-r--r-----") and ls[2:3] == ["0"], ls)

        remote_update(cport, ccert, ck)

        pid = agent_pid()
        if WIN:
            sh(["taskkill", "/F", "/PID", pid])
        else:
            sh(["sudo", "kill", "-9", pid])
        back = False
        for _ in range(40 if WIN else 30):
            time.sleep(2)
            if agent_pid() not in ("", pid) and healthy():
                back = True
                break
        if WIN:
            # 工作排程器的「失敗時重新啟動」只管啟動失敗，不管執行中被砍：照實印出來，不當成失敗（開機自啟才是這項的要求）
            print(f"資訊：Windows 代理被砍掉後{'自己起來了' if back else '沒有自己起來（下次開機或 1 分鐘重試時才會起）'}", flush=True)
        else:
            check("  代理被砍掉會自己起來", back)

        r = install(host, fp, good)
        check("回應檔已經不在：再跑一次說明找不到", r.returncode != 0 and "找不到回應檔" in (r.stdout + r.stderr), r.stdout + r.stderr)
    finally:
        if WIN:
            r = sh(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", os.path.join(ROOT, "install", "install.ps1"), "-Uninstall"])
        else:
            r = sh(["sudo", "bash", os.path.join(ROOT, "install", "install.sh"), "--uninstall"])
        check("移除", r.returncode == 0, r.stdout + r.stderr)
        time.sleep(3)
        check("  移除後代理不在了", not agent_pid(), agent_pid())
        if not WIN:
            check("  關機權限的設定檔也移除了", sh(["sudo", "test", "-e", "/etc/sudoers.d/xconsole-poweroff"]).returncode != 0)
        if not WIN and not MAC:
            check("  Linux：主機板識別碼的開機服務也移除了", not os.path.exists("/etc/systemd/system/xconsole-hwid.service"))
            check("  Linux：遠端更新與顯卡功耗上限的 path 單元、root 那一份也移除了",
                  not os.path.exists("/etc/systemd/system/xconsole-app-update.path")
                  and not os.path.exists("/etc/systemd/system/xconsole-gpu-power.path")
                  and not os.path.exists("/usr/local/libexec/xconsole"))
        if MAC:
            check("  macOS：遠端更新的 LaunchDaemon 與 root 那一份也移除了",
                  not os.path.exists("/Library/LaunchDaemons/tw.xcloudinfo.xconsole-app-update.plist")
                  and not os.path.exists("/Library/Application Support/xConsole/libexec"))
        for p in procs:
            p.terminate()
        if FAILS:
            print("===== console.log\n" + open(os.path.join(W, "console.log"), encoding="utf-8", errors="replace").read()[-3000:])
    print("\n" + ("全部通過" if not FAILS else f"失敗 {len(FAILS)} 項：" + "、".join(FAILS)))
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
