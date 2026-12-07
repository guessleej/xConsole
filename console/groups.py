"""群組：一級物件（id、名稱、種類、設定、版本號、更新時間）與群組設定的檢查。

機器以名稱掛在群組底下（fleet.json 每台的 "group"）；改群組名稱時，主控台在同一次寫入把成員一起改名。
設定一改（內容真的不同）版本號就加一，只增不減；代理對齊（清單 #5）靠這個版本號判斷要不要重拿設定。
種類只是顯示用的標籤，核心不依種類做任何事。
"""
import ipaddress
import json
import re
import secrets
import time

DEFAULT = "未分類"
KINDS = ("一般", "教室", "部門")
SOURCES = ("group", "mirror", "huggingface")         # 同群組互傳、內部鏡像、Hugging Face
LOCKABLE = ("models", "profile", "reserve_user_gib", "allowed_models", "gpu_power_limit")
APPLY = ("now", "boot", "at")
NAME_RX = re.compile(r"[^\x00-\x1f<>\"'`\\]{1,30}")
MODEL_RX = re.compile(r"[A-Za-z0-9][\w./:+-]{0,159}")
HISTORY_MAX = 20
FIELD_NAMES = ("models", "allowed_models", "allowed_providers", "profile", "reserve_user_gib", "gpu_power_limit", "storage_root",
               "sources", "locked", "apply_at", "rate_limit", "overrides", "user_first", "laptop_care", "allow_rejoin")
USER_FIRST = ("unload", "keep")                      # 使用者的程式把記憶體吃光時：先卸載模型（工作站預設）、或不動
HHMM_RX = re.compile(r"([01]\d|2[0-3]):[0-5]\d")
HOST_RX = re.compile(r"(\*\.)?[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?(\.[a-z0-9]([a-z0-9-]{0,62}[a-z0-9])?)*")
PROVIDERS_MAX = 32


def defaults():
    return {"models": [], "profile": {}, "locked": [], "reserve_user_gib": None, "storage_root": "",
            "sources": ["huggingface"], "allowed_models": [], "allowed_providers": None, "apply_at": {"mode": "now"}, "gpu_power_limit": None,
            "rate_limit": None, "overrides": {}, "user_first": "unload", "laptop_care": True,
            "allow_rejoin": False}


def _num(v, lo, hi, name, integer=False):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError(f"{name} 要是數字")
    if integer and int(v) != v:
        raise ValueError(f"{name} 要是整數")
    if not lo <= v <= hi:
        raise ValueError(f"{name} 要在 {lo}～{hi} 之間")
    return int(v) if integer else float(v)


def _models(v, name):
    if not isinstance(v, list) or len(v) > 32:
        raise ValueError(f"{name} 要是清單，最多 32 個")
    out = []
    for m in v:
        if not isinstance(m, str):
            raise ValueError(f"{name} 每一項都要是文字（模型名稱）")
        m = m.strip()
        if m != "auto" and not MODEL_RX.fullmatch(m):
            raise ValueError(f"{name} 的「{m[:40]}」不是模型名稱（例：Org/Model-GGUF:Q4_K_M，或 auto 由主控台依硬體挑）")
        if m not in out:
            out.append(m)
    return out


def _hosts(v):
    """外部API白名單：主機名稱、*.網域、IP或網段（CIDR）。None是不限，空清單是只用本機模型。"""
    if v is None:
        return None
    if not isinstance(v, list) or len(v) > PROVIDERS_MAX:
        raise ValueError(f"外部API白名單要是清單，最多 {PROVIDERS_MAX} 項")
    out = []
    for h in v:
        if not isinstance(h, str):
            raise ValueError("外部API白名單每一項都要是文字（主機名稱、*.網域、IP或網段）")
        h = h.strip().lower().rstrip(".")
        try:
            h = str(ipaddress.ip_network(h, strict=False)) if "/" in h else str(ipaddress.ip_address(h))
        except ValueError:
            if len(h) > 253 or not HOST_RX.fullmatch(h):
                raise ValueError(f"外部API白名單的「{h[:60]}」不是主機名稱（例：api.openai.com、*.example.com、203.0.113.0/24）") from None
        if h not in out:
            out.append(h)
    return out


def provider_ok(host, allowed):
    """這個主機准不准連。allowed是None就不限；本機回環一律准（同一台，不算連外）。"""
    if allowed is None:
        return True
    host = (host or "").strip().lower().rstrip(".").strip("[]")
    if host == "localhost":
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None and ip.is_loopback:
        return True
    for a in allowed:
        if "/" in a:
            if ip is not None and ip.version == ipaddress.ip_network(a).version and ip in ipaddress.ip_network(a):
                return True
        elif a.startswith("*."):
            if host.endswith(a[1:]):
                return True
        elif host == a:
            return True
    return False


def check(s):
    """檢查並整理群組設定；不合法就丟 ValueError（訊息直接給管理者看）。沒給的欄位用預設值。"""
    if not isinstance(s, dict):
        raise ValueError("設定要是一個物件")
    unknown = set(s) - set(defaults())
    if unknown:
        raise ValueError(f"不認得的設定欄位：{', '.join(sorted(unknown))}")
    out = defaults()
    if "models" in s:
        out["models"] = _models(s["models"], "要哪些模型")
    if "allowed_models" in s:
        out["allowed_models"] = [m for m in _models(s["allowed_models"], "只准用的模型") if m != "auto"]
    out["allowed_providers"] = _hosts(s.get("allowed_providers"))
    p = s.get("profile") or {}
    if not isinstance(p, dict):
        raise ValueError("執行參數要是一個物件")
    bad = set(p) - {"ctx", "parallel", "thinking", "temperature", "top_p"}
    if bad:
        raise ValueError(f"不認得的執行參數：{', '.join(sorted(bad))}")
    prof = {}
    if p.get("ctx") is not None:
        prof["ctx"] = _num(p["ctx"], 512, 1048576, "上下文長度", True)
    if p.get("parallel") is not None:
        prof["parallel"] = _num(p["parallel"], 1, 64, "並行數", True)
    if p.get("thinking") is not None:
        if not isinstance(p["thinking"], bool):
            raise ValueError("思考開關要是開或關")
        prof["thinking"] = p["thinking"]
    if p.get("temperature") is not None:
        prof["temperature"] = _num(p["temperature"], 0, 2, "溫度")
    if p.get("top_p") is not None:
        prof["top_p"] = _num(p["top_p"], 0, 1, "top_p")
    out["profile"] = prof
    lk = s.get("locked") or []
    if not isinstance(lk, list) or set(lk) - set(LOCKABLE):
        raise ValueError(f"鎖定項目只能是：{', '.join(LOCKABLE)}")
    out["locked"] = [k for k in LOCKABLE if k in lk]
    if s.get("reserve_user_gib") is not None:
        out["reserve_user_gib"] = _num(s["reserve_user_gib"], 0, 1024, "保留給使用者的記憶體（GiB）")
    root = str(s.get("storage_root") or "").strip()
    if root:
        parts = re.split(r"[\\/]+", root)
        absolute = root.startswith("/") or re.match(r"[A-Za-z]:[\\/]", root)
        if len(root) > 255 or not absolute or ".." in parts or any(ord(c) < 32 for c in root):
            raise ValueError("模型存放位置要是完整路徑（例：/data/xconsole 或 D:\\xconsole），不能有 ..")
    out["storage_root"] = root
    src = s.get("sources", out["sources"])
    if not isinstance(src, list) or not src or set(src) - set(SOURCES):
        raise ValueError("模型來源至少選一個：同群組、內部鏡像、Hugging Face")
    out["sources"] = [x for x in SOURCES if x in src]
    a = s.get("apply_at") or {"mode": "now"}
    if not isinstance(a, dict) or a.get("mode") not in APPLY:
        raise ValueError("套用時機要是：立即、下次開機或指定時間")
    if a["mode"] == "at":
        out["apply_at"] = {"mode": "at", "at": _num(a.get("at"), 946684800, 4102444800, "指定時間", True)}
    else:
        out["apply_at"] = {"mode": a["mode"]}
    if s.get("gpu_power_limit") is not None:
        out["gpu_power_limit"] = _num(s["gpu_power_limit"], 30, 3000, "顯卡功耗上限（瓦）", True)
    if s.get("rate_limit") is not None:
        out["rate_limit"] = _rate_limit(s["rate_limit"])
    uf = s.get("user_first", "unload")
    if uf not in USER_FIRST:
        raise ValueError("使用者優先要選「先卸載模型」或「不動」")
    out["user_first"] = uf
    lc = s.get("laptop_care", True)
    if not isinstance(lc, bool):
        raise ValueError("筆電省電要是開或關")
    out["laptop_care"] = lc
    ar = s.get("allow_rejoin", False)
    if not isinstance(ar, bool):
        raise ValueError("允許接回要是開或關")
    out["allow_rejoin"] = ar
    ov = s.get("overrides") or {}
    if not isinstance(ov, dict) or len(ov) > 32:
        raise ValueError("依機型覆寫最多 32 種機型")
    out["overrides"] = {}
    for k, v in ov.items():
        if not isinstance(k, str) or not 0 < len(k) <= 160 or any(ord(c) < 32 for c in k):
            raise ValueError("依機型覆寫的機型代號不對")
        models = _models(v, f"「{k.split('|')[1] if k.count('|') == 2 else k}」的覆寫")
        if models:
            out["overrides"][k] = models                # 空的就是照群組設定，不必存
    return out


def _rate_limit(r):
    """下載限速（清單 #13）：上課或上班時段每台最多用多少頻寬。沒給時段＝整天都限。時間是每台機器自己的時區。"""
    if not isinstance(r, dict) or set(r) - {"mbps", "hours"}:
        raise ValueError("限速要寫每秒幾 Mbps 與哪些時段")
    out = {"mbps": _num(r.get("mbps"), 1, 100000, "限速（Mbps）", True), "hours": []}
    hours = r.get("hours") or []
    if not isinstance(hours, list) or len(hours) > 8:
        raise ValueError("限速時段最多 8 段")
    for h in hours:
        days = h.get("days") if isinstance(h, dict) else None
        if not isinstance(days, list) or not days or any(not isinstance(d, int) or isinstance(d, bool) or not 1 <= d <= 7 for d in days):
            raise ValueError("限速時段要選星期幾（1 是星期一，7 是星期日）")
        if not HHMM_RX.fullmatch(str(h.get("from") or "")) or not HHMM_RX.fullmatch(str(h.get("to") or "")) or h["from"] == h["to"]:
            raise ValueError("限速時段的開始與結束時間要像 08:00、17:00，而且不能一樣")
        out["hours"].append({"days": sorted(set(days)), "from": h["from"], "to": h["to"]})
    return out


def check_name(name):
    name = str(name or "").strip()
    if not NAME_RX.fullmatch(name):
        raise ValueError("群組名稱 1～30 個字，不能有引號、角括號或反斜線")
    return name


def new(name, kind="一般", legacy=False):
    """legacy：舊版留下的群組名稱，可能有現在不收的字元（引號、反斜線）。照原樣保留，
    群組頁才管得到它；管理者之後可以改成合法的名稱。"""
    return {"id": secrets.token_hex(4), "name": str(name)[:60] if legacy else check_name(name),
            "kind": kind if kind in KINDS else "一般", "settings": defaults(), "version": 1, "updated": int(time.time())}


def ensure(cfg):
    """每台機器的群組都要有群組物件（舊版只有名稱）；「未分類」一定存在。回 True 表示有補。"""
    gs = cfg.setdefault("groups", [])
    have = {g["name"] for g in gs}
    added = False
    for name in [DEFAULT] + [n.get("group") or DEFAULT for n in cfg.get("nodes", [])]:
        if name not in have:
            gs.append(new(name, legacy=True))
            have.add(name)
            added = True
    return added


def _same(a, b):
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def diff(a, b):
    """兩份設定哪幾項不同，回欄位名稱的清單（依 FIELD_NAMES 的順序）。"""
    a, b = a or defaults(), b or defaults()
    return [k for k in FIELD_NAMES if not _same(a.get(k), b.get(k))]


def history(g):
    """這個群組留著的每一版設定，新的在前；每筆標出跟目前設定差在哪幾項。"""
    cur = g.get("settings") or defaults()
    return [dict(h, current=h["version"] == g["version"], diff=diff(h["settings"], cur))
            for h in reversed(g.get("history") or [])]


def rollback(g, version, by=""):
    """把某一版的設定拿回來，當成新的一版（版本號照樣往上加，代理才會重新對齊）。回 (目標那一筆, 設定有沒有變)。"""
    h = next((x for x in g.get("history") or [] if x["version"] == version), None)
    if h is None:
        raise LookupError(f"沒有 v{version} 這一版（只保留最近 {HISTORY_MAX} 版）")
    old = {k: v for k, v in h["settings"].items() if k in defaults()}   # 舊版沒有的新欄位由 check 補預設值
    _, changed = update(g, settings=old, by=by, note=f"退回 v{version}")
    return h, changed


def _record(g, by, note):
    hs = g.setdefault("history", [])
    if not hs:                                       # 第一次留紀錄：把改之前那一版補進來，才退得回去
        hs.append({"version": int(g.get("version") or 1), "settings": g.get("settings") or defaults(),
                   "at": int(g.get("updated") or time.time()), "by": "", "note": ""})
    return hs, {"by": str(by or "")[:64], "note": note}


def update(g, name=None, kind=None, settings=None, taken=(), by="", note=""):
    """改名、改種類、改設定，全部檢查過才動。設定內容真的不同才把版本號加一，並留一筆歷史（最多 HISTORY_MAX 版）。
    taken：別的群組已用的名稱；by：誰改的；note：這一版的說明（例：退回 v3）。回 (新名稱, 設定有沒有變)。"""
    new_name = g["name"] if name is None or name == g["name"] else check_name(name)   # 沒改名就不重驗（舊名稱可能有現在不收的字元）
    if g["name"] == DEFAULT and new_name != DEFAULT:
        raise ValueError("「未分類」是預設群組，不能改名")
    if new_name != g["name"] and new_name in taken:
        raise ValueError("已經有同名的群組")
    if kind is not None and kind not in KINDS:
        raise ValueError(f"種類要是：{'、'.join(KINDS)}")
    new_s = check(settings) if settings is not None else None
    g["name"] = new_name
    if kind is not None:
        g["kind"] = kind
    changed = new_s is not None and not _same(new_s, g.get("settings") or defaults())
    now = int(time.time())
    if changed:
        hs, meta = _record(g, by, note)
        g["settings"] = new_s
        g["version"] = int(g.get("version") or 0) + 1
        hs.append(dict(meta, version=g["version"], settings=new_s, at=now))
        del hs[:-HISTORY_MAX]
    g["updated"] = now
    return g["name"], changed


# ---------------------------------------------------------------- 群組總覽（清單 #9）
# 每台的就緒狀態與群組的設定順序軸，都由主控台手上的真實資料算：機器在不在線、代理回報的對齊進度、身分。畫面不自己判斷。
APPLY_WAIT = {"waiting_boot": "已準備好，等下次開機套用", "waiting_time": "已準備好，等指定時間套用"}


def member_status(g, online, align, clone=None, rejoin=None, last_seen=None, admin=None):
    """一台機器在這個群組裡的狀態。依序判斷，越前面越要先處理：
    疑似複製 → 管理者撤銷身分、停用 → 超過授權席次 → 離線 → 需要重新加入 → 放不下 → 失敗 → 就緒 → 準備中 → 設定不同。
    admin：管理者下的安全指令造成的狀態（{"code": "revoked"|"disabled", "at"}），離線也照樣標。
    align：代理回報的對齊狀態（group_public），沒有就是主控台還沒送到。回 {"code", "label", "detail", "pct"}。"""
    st = (align or {}).get("state") or {}
    err = (align or {}).get("error")
    same = st.get("group_id") == g["id"]
    v = g["version"]

    def out(code, label, detail="", pct=None):
        return {"code": code, "label": label, "detail": detail, "pct": pct,
                "prepared": bool(same and st.get("prepared", 0) >= v),       # 套用中、套用失敗也已經準備好了
                "power": power_brief(st.get("power")) if same else None}
    if clone:
        return out("clone", "疑似複製", "同一個身分同時從兩個地方連回，已停止下指令")
    if admin:
        when = time.strftime("%m/%d %H:%M", time.gmtime(admin["at"] + 8 * 3600)) + "（台北時間）"
        if admin["code"] == "revoked":
            return out("revoked", "身分已撤銷", f"{when} 由管理者撤銷，要重新加入才能再管理")
        return out("disabled", "已停用", f"{when} 由管理者停用，恢復後才會套用群組設定" + ("" if online else "；目前離線"))
    if (align or {}).get("over_seat"):
        return out("over_seat", "超過授權", "席次已滿，這台不套用群組設定；請向云碩增加席次，或移除不用的機器")
    if not online:
        return out("offline", "離線", f"上次連線 {last_seen}" if last_seen else "還沒連上過")
    if rejoin:
        return out("rejoin", "需要重新加入", rejoin)
    if err and not st:
        return out("failed", "設定送不過去", err)
    if not align:
        return out("preparing", "準備中", "主控台一分鐘內會把群組設定送過去")
    if same and st.get("phase") == "failed":
        nf = st.get("nofit")
        if nf:
            return out("nofit", "放不下", f"建議改用 {nf['suggest']}" if nf.get("suggest") else f"{nf.get('spec')} 放不下，請改小上下文或換小一點的量化")
        return out("failed", "失敗", st.get("error") or "")
    if same and st.get("applied", 0) >= v:
        return out("ready", "就緒", f"已套用 v{v}" + power_note(st.get("power")))
    if same and st.get("phase") in ("queued", "preparing", "applying"):
        run = next((s for s in reversed(st.get("steps") or []) if s.get("state") in ("run", "wait")), None)  # wait：等同群組互傳
        pct = run.get("pct") if run else None
        return out("preparing", "準備中", (run or {}).get("step", "") if pct is None else f"下載 {pct}%", pct)
    if same and st.get("prepared", 0) >= v:
        return out("differs", "設定不同", APPLY_WAIT.get(st.get("phase"), f"已準備 v{v}，還沒套用"))
    return out("differs", "設定不同", f"這台在 v{st.get('applied') or 0}，群組是 v{v}" if same else "還在用別的群組的設定")


def power_note(p):
    """代理回報的顯卡功耗上限（清單 #29），接在就緒的說明後面；不支援就照實寫，不假裝有效。"""
    if not isinstance(p, dict) or p.get("want") is None and p.get("state") in ("ok", "unsupported", None):
        return ""
    if p.get("state") == "pending":
        return "；顯卡功耗上限設定中"
    if p.get("state") == "unsupported":
        return f"；顯卡功耗上限不支援：{p.get('why') or '這台沒有可設定的顯示卡'}"
    bad = [c for c in p.get("cards") or [] if isinstance(c, dict) and c.get("why")]
    if p.get("state") == "ok" and not bad:
        return f"；顯卡功耗上限 {p['want']} 瓦"
    why = bad[0]["why"] if bad else (p.get("why") or "")
    return f"；顯卡功耗上限沒有全部設好：{why}"


def power_brief(p):
    """代理回報的顯卡功耗上限整理成數字，給企業版模組算整間教室的狀況與用電：
    要的瓦數、狀態、幾張卡、幾張沒設好、這台顯示卡原廠上限合計（瓦，沒回報就是None）。"""
    if not isinstance(p, dict):
        return None
    cards = [c for c in p.get("cards") or [] if isinstance(c, dict)]
    want = p.get("want") if isinstance(p.get("want"), int) and not isinstance(p.get("want"), bool) else None
    dflt = [c["default"] for c in cards if isinstance(c.get("default"), (int, float)) and not isinstance(c["default"], bool)]
    return {"want": want, "state": p.get("state") if p.get("state") in POWER_STATES else None, "cards": len(cards),
            "bad": sum(1 for c in cards if c.get("why")), "default_w": round(sum(dflt)) if dflt else None}


POWER_STATES = ("pending", "ok", "partial", "failed", "unsupported")


def setup_steps(g, statuses):
    """這個群組從零到能用的五步，狀態由真實資料算：done／now／blocked／skip。"""
    n = len(statuses)
    ready = sum(1 for s in statuses if s["code"] == "ready")
    prepared = sum(1 for s in statuses if s["prepared"])
    edited = g.get("version", 1) > 1
    steps = [
        {"key": "create", "t": "建立群組", "why": "一間教室或一個部門一個群組，裡面的機器用同一份設定", "state": "done"},
        {"key": "join", "t": "加入機器", "why": f"已加入 {n} 台" if n else "產生群組加入碼，在每台執行安裝（大量部署用回應檔）",
         "state": "done" if n else "now"},
        {"key": "settings", "t": "填群組設定", "why": "選要放的模型、上下文與鎖定；不填就是每台維持原本的模型" if not edited
         else f"設定在 v{g['version']}", "state": "done" if edited else ("skip" if n else "blocked")},
        {"key": "prepare", "t": "每台下載並核對模型", "why": f"{prepared}／{n} 台已準備好", "state":
         "blocked" if not n else ("done" if prepared == n else "now")},
        {"key": "ready", "t": "套用並確認就緒", "why": f"{ready}／{n} 台就緒", "state":
         "blocked" if not n or prepared < n else ("done" if ready == n else "now")},
    ]
    for i, s in enumerate(steps):
        if s["state"] == "blocked":
            first = next((j for j, x in enumerate(steps[:i]) if x["state"] in ("now", "blocked")), None)
            s["need"] = (first + 1) if first is not None else None
    nxt = next((i for i, s in enumerate(steps) if s["state"] == "now"), None)
    return {"steps": steps, "done": sum(1 for s in steps if s["state"] in ("done", "skip")), "total": len(steps),
            "next": None if nxt is None else {"n": nxt + 1, "t": steps[nxt]["t"]}, "ready": ready, "members": n}
