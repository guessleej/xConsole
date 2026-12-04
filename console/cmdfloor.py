"""危險指令的硬底線：模型要執行（或在終端機打）的指令若會造成不可回復的損害，每一次都要人按允許，
「不再詢問」也放行不了。

danger(cmd, osname) 回原因（空字串＝不在底線內）。整條指令照 ; & | 換行 反引號 $( ) { } 拆段逐段看，
sh -c、bash -c、powershell -Command、cmd /c、eval 裡的字串再拆一次。寧可多問：引號裡出現的分隔符號也照拆，
看不出要刪什麼（例 xargs rm -rf）也算危險。不用正規表示式，輸入是模型給的，避免回溯。
"""
import ntpath
import posixpath
import shlex

SEPARATORS = set(";&|\n\r`(){}")

DISK = "格式化或直接改寫磁碟"
DELETE = "遞迴刪除工作資料夾以外（或看不出範圍）的檔案"
POWER = "關機、重開機或停掉系統服務"
KILL = "砍掉整台機器的程序"
PERM = "大範圍改權限或擁有者"
ADMIN = "取得系統管理員權限"
ACCOUNT = "新增、刪除或修改系統帳號與密碼"
CRON = "刪掉所有排程"
FETCH_RUN = "下載網路上的程式並直接執行"
BOMB = "會把整台機器拖垮的指令"
FORCE_PUSH = "強制覆寫遠端的版本紀錄"
FIREWALL = "修改防火牆"
REGISTRY = "刪除登錄檔"

WRAPPERS = {"env", "nohup", "time", "nice", "ionice", "command", "exec", "xargs", "busybox", "stdbuf", "timeout", "watch",
            "strace", "setsid", "unbuffer", "caffeinate"}
SHELLS = {"sh", "bash", "zsh", "dash", "ksh", "fish", "csh", "tcsh", "powershell", "pwsh", "cmd"}
RUNNERS = SHELLS | {"python", "python3", "perl", "ruby", "node", "iex", "invoke-expression"}
DOWNLOADERS = {"curl", "wget", "iwr", "irm", "invoke-webrequest", "invoke-restmethod", "fetch"}
DELETERS = {"rm", "rmdir", "remove-item", "ri", "del", "erase", "rd"}
DISK_TOOLS = {"mkfs", "fdisk", "sfdisk", "gdisk", "parted", "wipefs", "shred", "diskpart", "format-volume", "clear-disk",
              "initialize-disk", "bcdedit", "diskutil"}
POWER_TOOLS = {"shutdown", "reboot", "poweroff", "halt", "stop-computer", "restart-computer"}
ADMIN_TOOLS = {"sudo", "su", "doas", "pkexec", "runas"}
ACCOUNT_TOOLS = {"passwd", "useradd", "userdel", "usermod", "adduser", "deluser", "chpasswd", "visudo", "dscl", "sysadminctl",
                 "new-localuser", "remove-localuser", "set-localuser", "add-localgroupmember", "remove-localgroupmember"}
FIREWALL_TOOLS = {"iptables", "ip6tables", "nft", "ufw", "firewall-cmd", "pfctl", "set-netfirewallprofile",
                  "new-netfirewallrule", "remove-netfirewallrule", "disable-netfirewallrule"}
SAFE_DEVICES = {"/dev/null", "/dev/stdout", "/dev/stderr", "/dev/tty", "/dev/zero", "/dev/random", "/dev/urandom"}


def _segments(cmd):
    seg = []
    for ch in cmd:
        if ch in SEPARATORS:
            yield "".join(seg)
            seg = []
        else:
            seg.append(ch)
    yield "".join(seg)


def _tokens(seg, windows):
    try:
        toks = shlex.split(seg, posix=not windows)
    except ValueError:
        toks = seg.split()
    return [t.strip("\"'") for t in toks if t.strip("\"'")]


def _prog(tok):
    return ntpath.basename(posixpath.basename(tok.lstrip("\\"))).lower().removesuffix(".exe")


def _outside(path):
    """路徑指到工作資料夾以外：絕對路徑、家目錄、變數、上一層、磁碟機代號、網路路徑。"""
    p = path.replace("\\", "/")
    if p[:1] in ("/", "~", "$", "%") or (len(p) >= 2 and p[1] == ":"):
        return True
    return ".." in p.split("/")


def _recursive(tok):
    low = tok.lower()
    if low == "/s":
        return True
    if low.startswith("--"):
        return low[2:].startswith("rec")
    if not low.startswith("-") or len(low) < 2:
        return False
    if len(low) <= 5 and low[1:].isalpha():
        return "r" in low[1:]
    return low.startswith("-rec")


def _targets(args):
    return [a for a in args if not (a.startswith("-") or (a.startswith("/") and len(a) <= 3 and a[1:].isalpha()))]


def _unwrap(toks):
    """去掉前面的 VAR=值 與 env、nohup、xargs 這類包裝，回 (程式名, 參數)。"""
    i = 0
    while i < len(toks):
        tok = toks[i]
        if "=" in tok and not tok.startswith("-") and tok.split("=", 1)[0].replace("_", "").isalnum():
            i += 1
            continue
        name = _prog(tok)
        if name in WRAPPERS:
            i += 1
            while i < len(toks) and (toks[i].startswith("-") or toks[i][:1].isdigit()):
                i += 1
            continue
        return name, toks[i + 1:]
    return "", []


def _inner(name, args):
    """sh -c "…"、powershell -Command …、cmd /c …、eval …：回裡面那段指令。"""
    if name == "eval":
        return " ".join(args)
    if name not in SHELLS:
        return ""
    for i, a in enumerate(args):
        low = a.lower()
        if low in ("-c", "/c", "/k", "-command", "-encodedcommand") or (low.startswith("-") and low[1:] in ("comman", "comm", "com")):
            return " ".join(args[i + 1:])
    return ""


def _check(name, args):
    low = [a.lower() for a in args]
    if name in DISK_TOOLS or name.startswith("mkfs.") or (name == "vssadmin" and "delete" in low) \
            or (name == "wbadmin" and "delete" in low) or (name == "cipher" and any(a.startswith("/w") for a in low)):
        return DISK
    if name == "format" and any(len(a) == 2 and a[1] == ":" for a in low):
        return DISK
    if name == "dd" and any(a.startswith("of=/dev/") and a[3:] not in SAFE_DEVICES for a in low):
        return DISK
    if name in DELETERS and any(_recursive(a) for a in args):
        targets = _targets(args)
        if not targets or any(_outside(t) for t in targets):
            return DELETE
    if name == "find" and ("-delete" in low or any(a in ("rm", "/bin/rm") for a in low)):
        roots = [a for a in args[:3] if not a.startswith("-")]
        if not roots or any(_outside(r) for r in roots):
            return DELETE
    if name in POWER_TOOLS or (name in ("init", "telinit") and set(low) & {"0", "6"}):
        return POWER
    if name == "systemctl" and set(low) & {"poweroff", "reboot", "halt", "stop", "disable", "mask", "kill", "isolate"}:
        return POWER
    if name in ("launchctl", "sc") and set(low) & {"stop", "unload", "bootout", "delete", "config"}:
        return POWER
    if name in ("kill", "killall5") and (name == "killall5" or set(low) & {"1", "-1"}):
        return KILL
    skip = 0 if name in ("icacls", "takeown") else 1
    if name in ("chmod", "chown", "chgrp", "icacls", "takeown") and any(_recursive(a) or a in ("/t", "/r") for a in low) \
            and any(_outside(t) for t in _targets(args)[skip:]):
        return PERM
    if name in ADMIN_TOOLS or (name == "start-process" and "runas" in low):
        return ADMIN
    if name in ACCOUNT_TOOLS:
        return ACCOUNT
    if name == "net" and low[:1] and low[0] in ("user", "localgroup") and (len(args) >= 3 or set(low) & {"/add", "/delete", "/del"}):
        return ACCOUNT
    if name == "crontab" and "-r" in low:
        return CRON
    if name == "git" and "push" in low and set(low) & {"--force", "-f", "--force-with-lease", "--mirror", "--delete", "-d"}:
        return FORCE_PUSH
    if name == "git" and "push" in low and any(a.startswith("+") for a in args):
        return FORCE_PUSH
    if name == "netsh" and "advfirewall" in low:
        return FIREWALL
    if name in FIREWALL_TOOLS:
        return FIREWALL
    if name == "reg" and low[:1] == ["delete"]:
        return REGISTRY
    if name in ("remove-item", "ri", "del", "rm") and any(a.startswith(("hklm:", "hkcu:", "registry::")) for a in low):
        return REGISTRY
    return ""


def _redirect_to_disk(toks):
    for i, tok in enumerate(toks):
        if tok.startswith(">"):
            dest = tok.lstrip(">") or (toks[i + 1] if i + 1 < len(toks) else "")
            if dest.startswith("/dev/") and dest not in SAFE_DEVICES:
                return True
    return False


def _reads_stdin(name, args):
    """直譯器沒指定要跑哪個檔：吃的是管線或 $(…) 送進來的東西。"""
    if name not in RUNNERS:
        return False
    low = [a.lower() for a in args]
    return name in ("iex", "invoke-expression") or "-s" in low or "-" in low or not [a for a in _targets(args) if a != "<"]


def danger(cmd, osname="", depth=0):
    cmd = str(cmd or "")
    compact = "".join(cmd.split())
    if ":|:&" in compact or "%0|%0" in compact:
        return BOMB
    windows = osname == "windows"
    fetch = pipe_run = False
    for seg in _segments(cmd.replace("$(", "(")):
        toks = _tokens(seg, windows)
        if not toks:
            continue
        name, args = _unwrap(toks)
        fetch = fetch or any(_prog(t) in DOWNLOADERS for t in toks)
        pipe_run = pipe_run or _reads_stdin(name, args)
        if _redirect_to_disk(toks):
            return DISK
        why = _check(name, args)
        if why:
            return why
        inner = _inner(name, args)
        if inner and depth < 3:
            why = danger(inner, osname, depth + 1)
            if why:
                return why
    return FETCH_RUN if fetch and pipe_run else ""
