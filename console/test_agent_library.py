#!/usr/bin/env python3
"""內建的專家角色、團隊、任務範本與技能包（agent_library.json）的自我檢查：
數量夠、編號不重複、互相指得到、寫法合規定、技能包真的裝得起來。不連外、不碰正式環境。
跑法：python3 test_agent_library.py
"""
import json
import os
import re
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import agentskills  # noqa: E402
import agentteam as T  # noqa: E402

OK = True
# 大陸用語與工具名稱都不該出現在給人看的內容裡
BAD_WORDS = ("視頻", "信息", "軟件", "網絡", "默認", "用戶", "質量", "運行", "數據庫", "優化", "打印", "文檔", "郵箱", "激活", "雲碩")


def check(name, cond, detail=""):
    global OK
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"：{detail}" if detail and not cond else ""))
    OK = OK and bool(cond)


d = T.load_builtin()
cats = {c["id"] for c in d["cats"]}
roles, teams = {r["id"]: r for r in d["roles"]}, {t["id"]: t for t in d["teams"]}
check("範本至少31個、角色至少25個、技能包至少15個、團隊至少1個", len(d["templates"]) >= 31 and len(roles) >= 25 and len(d["packs"]) >= 15 and len(teams) >= 1,
      {k: len(v) for k, v in d.items()})
for key in ("roles", "teams", "templates", "packs"):
    ids = [r["id"] for r in d[key]]
    check(f"{key}：編號不重複、不會跟使用者自己建的撞在一起", len(ids) == len(set(ids)) and all(re.fullmatch(r"[a-z_-]{2,32}", i) and not T.ID_RX.fullmatch(i) for i in ids), ids)
    check(f"  {key}：分類都有", all(r["cat"] in cats for r in d[key]))
    names = [r.get("name") or r["title"] for r in d[key]]
    check(f"  {key}：名稱不重複", len(names) == len(set(names)), names)
    check(f"  {key}：一句說明都有，不超過{T.DESC_MAX}字", all(0 < len(r["desc"]) <= T.DESC_MAX for r in d[key]))
check("每一類都有範本", cats == {t["cat"] for t in d["templates"]}, cats - {t["cat"] for t in d["templates"]})
check("角色：內容夠具體、工具都認得", all(80 <= len(r["prompt"]) <= T.PROMPT_MAX and r["tools"] and set(r["tools"]) <= set(T.TOOL_KINDS) for r in roles.values()))
check("  內容互不相同", len({r["prompt"] for r in roles.values()}) == len(roles))
for t in teams.values():
    check(f"團隊{t['name']}：成員都在、上限合規定", T.MEMBERS_MIN <= len(t["members"]) <= T.MEMBERS_MAX and set(t["members"]) <= set(roles)
          and all(T.LIMITS[k][0] <= t[k] <= T.LIMITS[k][2] for k in T.LIMITS), t)
for t in d["templates"]:
    kind, _, who = t["who"].partition(":")
    check(f"範本{t['title']}：建議的角色或團隊存在、有要換掉的字", ((kind == "role" and who in roles) or (kind == "team" and who in teams))
          and t["mode"] in ("workspace", "read") and "【" in t["prompt"] or t["id"] in ("codereview", "readme"), t["who"])
    saves = "存成" in t["prompt"]
    check("  要存檔的範本，角色有寫檔的工具、權限也不是僅限查看", not saves or (t["mode"] == "workspace" and (kind == "team" or "write" in roles[who]["tools"])))
text = json.dumps(d, ensure_ascii=False)
check("用台灣用語、公司名寫對", not [w for w in BAD_WORDS if w in text], [w for w in BAD_WORDS if w in text])
check("中文與英數之間不加空格", not re.search(r"[一-鿿] [A-Za-z0-9]|[A-Za-z0-9] [一-鿿]", text), re.findall(r".{6}[一-鿿] [A-Za-z0-9].{6}", text)[:5])
check("沒有emoji與圈碼", not re.search("[\U0001F000-\U0001FAFF☀-➿①-⓿]", text))
with tempfile.TemporaryDirectory() as tmp:
    sk = agentskills.Skills(tmp)
    for p in d["packs"]:
        sk.write(p["name"], p["desc"], p["doc"], "admin", "", {"kind": "builtin", "pack": p["id"]})
    got = [r["name"] for r in sk.items()]
    check("技能包全部裝得起來，讀得到全文、沒有被截斷", sorted(got) == sorted(p["name"] for p in d["packs"])
          and all(not sk.use(p["name"])["truncated"] and p["doc"].strip() in sk.use(p["name"])["content"] for p in d["packs"]), got)
print("\n全部通過" if OK else "\n有沒過的")
sys.exit(0 if OK else 1)
