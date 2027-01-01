#!/usr/bin/env python3
"""對話的匯入、每日備份與復原、常用提示詞、思考強度的自我檢查：
- 匯入：自己匯出的JSON、conversations.json（樹狀，只走現在那一枝）、一般messages；重複的認得出來、滿了就停、免詢問的核准不跟著進來
- 備份：落地只有密文、同內容只存一份、刪掉的找得回來、別人的看不到也放不回、清除紀錄時備份一起清
- 提示詞每人一份、加密落地；思考強度依各家寫法送；給模型的歷史照上下文分配
跑法：python3 test_chat_transfer.py（隔離HOME，不連外）
"""
import base64
import glob
import os
import sys
import tempfile

TMP = tempfile.mkdtemp(prefix="xc-transfer-")
os.environ["HOME"] = TMP
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import chatbackup  # noqa: E402
import chats  # noqa: E402
import xconsole_server as x  # noqa: E402

OK = True
SECRET = "機密內容-報價單-0987654321"
PIC = "data:image/png;base64," + base64.b64encode(b"\x89PNG\r\n\x1a\n" + b"picture" * 90).decode()
S, seal, unseal = x.STORE, x.chat_seal, x.chat_unseal


def check(name, cond, detail=""):
    global OK
    print(f"[{'通過' if cond else '失敗'}] {name}" + (f"：{detail}" if detail and not cond else ""))
    OK = OK and bool(cond)


def imp(user, *items):
    return chats.import_items(S, seal, unseal, user, list(items))


def load(user, cid):
    return chats.load(S, unseal, user, cid)[1]


def titled(user):
    return {unseal(r["title"]).decode() if r["title"].startswith("enc:") else r["title"]: r for r in S.chat_list(user)}


# ---------------------------------------------------------------- 匯入
OURS = {"format": "xconsole-chat", "version": 1, "id": "abcdefabcdef", "title": "報價討論", "fav": True, "category": "工作", "tags": ["客戶甲"],
        "settings": {"system": "你是助理", "temperature": 0.3, "think": "high", "tools": True, "tool_allow": ["command", "file_write"], "kbs": ["a" * 12]},
        "messages": [{"role": "user", "content": SECRET, "images": [PIC], "docs": [{"name": "a.pdf", "text": "內文", "chars": 2}]},
                     {"role": "assistant", "content": "好的[1]", "cut": "length", "cites": [{"n": 1, "kb": "a" * 12, "doc": "b" * 12, "at": 0, "name": "a.pdf", "text": "原文"}]}]}
code, out = imp("u1", OURS)
row = titled("u1").get("報價討論")
d = load("u1", row["id"]) if row else {}
check("匯入自己匯出的JSON：內容、附圖、出處、分類都在", code == 200 and out["added"] == 1 and d["msgs"][0]["content"] == SECRET
      and d["msgs"][0]["images"][0].startswith("blob:") and d["msgs"][1]["cites"][0]["text"] == "原文" and row["fav"], (out, d))
check("  工具開關、免詢問的核准、知識庫不跟著進來（檔案可能是別人給的）", d["settings"] == {"system": "你是助理", "temperature": 0.3, "think": "high"}, d["settings"])
check("  再匯一次：認得出來，不重複", imp("u1", OURS)[1]["same"] == 1 and len(S.chat_list("u1")) == 1)
check("  別人匯同一個檔：各有各的", imp("u2", OURS)[1]["added"] == 1 and load("u2", row["id"]).get("error"))
check("  落地是密文", not any(SECRET.encode() in open(p, "rb").read() for p in glob.glob(TMP + "/**/*", recursive=True) if os.path.isfile(p)))
old = {**OURS, "id": "abcdefabcde0", "title": "舊匯出檔", "messages": [{"role": "user", "content": "看圖", "image": "blob:" + "a" * 16}]}
imp("u1", old)
check("  舊匯出檔只有附圖編號：標成看不到了，不指到別人的圖", load("u1", titled("u1")["舊匯出檔"]["id"])["msgs"][0] == {"role": "user", "content": "看圖", "image_lost": True})


def node(role, text, parent, kids, **kw):
    return {"message": {"author": {"role": role}, "content": {"content_type": "text", "parts": [text]}, **kw}, "parent": parent, "children": kids}


TREE = {"title": "樹狀對話", "create_time": 1700000000.5, "update_time": 1700000900.0, "conversation_id": "c-1", "current_node": "e",
        "mapping": {"r": {"message": None, "parent": None, "children": ["s"]},
                    "s": node("system", "隱藏", "r", ["a"]),
                    "a": node("user", "問題", "s", ["b", "c"]), "b": node("assistant", "被換掉的舊回答", "a", []),
                    "c": node("assistant", "查一下", "a", ["t"]), "t": node("tool", "工具輸出", "c", ["e"]), "e": node("assistant", "新的回答", "t", [])}}
code, out = imp("u1", TREE)
row = titled("u1")["樹狀對話"]
d = load("u1", row["id"])
check("conversations.json：只取現在看到的那一枝，工具前後接成一則", [m["content"] for m in d["msgs"]] == ["問題", "查一下\n\n新的回答"], d["msgs"])
check("  保留原本的時間", abs(row["updated"] - 1700000900) < 1, row["updated"])
loop = {"title": "繞圈", "current_node": "a", "mapping": {"a": node("user", "x", "b", []), "b": node("assistant", "y", "a", [])}}
check("  上下層繞成圈也不會卡住", imp("u1", loop)[1]["added"] == 1)
code, out = imp("u1", {"messages": [{"role": "system", "content": "請簡短"}, {"role": "user", "content": [{"type": "text", "text": "嗨"}]}, {"role": "assistant", "content": "你好"}]})
check("一般messages：系統提示詞進設定、標題取第一句", load("u1", titled("u1")["嗨"]["id"])["settings"] == {"system": "請簡短"}, out)
code, out = imp("u1", {"foo": 1}, "字串", {"messages": []}, {"messages": [{"role": "user", "content": "好的那則"}]})
check("看不懂的逐則講原因，其他照匯", out["added"] == 1 and out["bad_total"] == 3 and all(b["error"] for b in out["bad"]), out)
check("一次超過上限則數：擋下", imp("u1", *[{}] * (chats.IMPORT_ITEMS + 1))[0] == 400 and chats.import_items(S, seal, unseal, "u1", "x")[0] == 400)
keep, chats.KEEP_PER_USER = chats.KEEP_PER_USER, len(S.chat_list("u1")) + 1
code, out = imp("u1", *[{"messages": [{"role": "user", "content": f"第{i}則"}]} for i in range(3)])
check("存滿就停，不擠掉既有的對話", out["added"] == 1 and out["full"] == 2 and "報價討論" in titled("u1"), out)
chats.KEEP_PER_USER = keep

# ---------------------------------------------------------------- 備份與復原
B = chatbackup.Backup(S, os.path.join(TMP, "bk"), print)
n = B.run()
files = glob.glob(TMP + "/bk/**/*", recursive=True)
raw = b"".join(open(p, "rb").read() for p in files if os.path.isfile(p))
check("備份：每個人的都在，檔案裡只有密文", n == len(S.chat_list("u1")) + len(S.chat_list("u2")) and SECRET.encode() not in raw and "報價討論".encode() not in raw)
check("  檔案只有自己讀得到", all(os.stat(p).st_mode & 0o077 == 0 for p in files))
before = len(glob.glob(TMP + "/bk/objects/*"))
B.run()
check("  同樣的內容只存一份", len(glob.glob(TMP + "/bk/objects/*")) == before)
cid = titled("u1")["報價討論"]["id"]
day = B.listing("u1")["items"][0]["day"]
S.chat_delete("u1", cid)
B.run()
check("刪掉之後當天再備份：刪掉的那則還留在備份裡", B.listing("u1")["items"][0]["gone"] == 1, B.listing("u1"))
check("  別人看到的是自己的數字", B.listing("u2")["items"][0] == {**B.listing("u2")["items"][0], "chats": 1, "gone": 0})
code, out = B.restore("u1", day, False, 500)
d = load("u1", cid)
check("復原：只補回不見的那則，附圖、收藏都回來", code == 200 and out["restored"] == 1 and d["msgs"][0]["content"] == SECRET
      and S.blob_get("u1", d["msgs"][0]["images"][0][5:]) and titled("u1")["報價討論"]["fav"], (out, d))
chats.save(S, seal, "u1", {"id": cid, "title": "改壞了", "msgs": [{"role": "user", "content": "蓋掉"}]})
check("  現在還有的不會被蓋掉", B.restore("u1", day, False, 500)[1]["restored"] == 0 and load("u1", cid)["msgs"][0]["content"] == "蓋掉")
check("  選「整份換回」才換", B.restore("u1", day, True, 500)[0] == 200 and load("u1", cid)["msgs"][0]["content"] == SECRET)
S.chat_delete("u1", cid)
check("  已經存滿：不超過上限並回報幾則放不下", B.restore("u1", day, False, 0)[1] == {"ok": True, "restored": 0, "bad": 0, "full": 1})
check("  日期亂填（路徑）擋下", B.restore("u1", "../../etc/passwd", False, 500)[0] == 404 and B.restore("u1", None, False, 500)[0] == 404)
sha = next(c["sha"] for c in B._load(day)["chats"] if c["id"] == cid)
with open(os.path.join(TMP, "bk", "objects", sha), "a", encoding="utf-8") as fh:
    fh.write("x")
check("  備份檔壞掉：不放回壞的內容並回報", B.restore("u1", day, False, 500)[1]["bad"] == 1 and cid not in [c["id"] for c in S.chat_list("u1")])
for i in range(1, 12):
    B.run(now=1800000000 + i * 86400)
check("只留最近幾天，過期的內容一起清掉", len(B.listing("u1")["items"]) == chatbackup.KEEP_DAYS)
B.forget("u1")
check("清除自己的備份：別人的不動", B.listing("u1")["items"][0]["chats"] == 0 and B.listing("u2")["items"][0]["chats"] == 1)
B.forget()
check("管理者清除全部：備份裡也不留", not glob.glob(TMP + "/bk/objects/*"))

# ---------------------------------------------------------------- 提示詞
code, out = chats.prompts_save(S, seal, "u1", [{"name": "翻譯", "text": SECRET}])
check("提示詞：存得進去、每人一份、落地加密", code == 200 and chats.prompts_load(S, unseal, "u1")[0]["text"] == SECRET
      and chats.prompts_load(S, unseal, "u2") == [] and S.pref_get("u1", "prompts").startswith("enc:v1:"))
for why, bad in (("沒名稱", [{"name": "", "text": "a"}]), ("沒內容", [{"name": "a", "text": " "}]), ("同名", [{"name": "a", "text": "1"}, {"name": "a", "text": "2"}]),
                 ("太多組", [{"name": str(i), "text": "x"} for i in range(51)]), ("太長", [{"name": "a", "text": "x" * 8001}]), ("不是清單", {"a": 1})):
    check(f"  擋下：{why}", chats.prompts_save(S, seal, "u1", bad)[0] == 400)

# ---------------------------------------------------------------- 思考強度
for host, level, want in (("api.openai.com", "high", {"reasoning_effort": "high"}), ("api.openai.com", "off", {"reasoning_effort": "none"}),
                          ("openrouter.ai", "low", {"reasoning": {"effort": "low"}}), ("openrouter.ai", "off", {"reasoning": {"enabled": False}}),
                          ("api.deepseek.com", "off", {"thinking": {"type": "disabled"}}), ("evil-openrouter.ai.example", "low", {"reasoning_effort": "low"}), ("notdeepseek.com", "low", {"reasoning_effort": "low"})):
    r = {}
    chats.provider_think(host, level, r)
    check(f"思考強度{level}送給{host}", r == want, r)
r = {"max_tokens": 500, "temperature": 0.5}
added = chats.provider_think("api.anthropic.com", "medium", r)
check("自己決定想多久的服務：只送強度、溫度拿掉", r["thinking"] == {"type": "adaptive"} and r["output_config"] == {"effort": "medium"}
      and "temperature" not in r and added == ["thinking", "output_config"], r)
r = {}
check("沒選強度：什麼都不加", chats.provider_think("api.openai.com", None, r) == [] and not r)

# ---------------------------------------------------------------- 給模型的歷史照上下文分配
long = [{"role": "user", "content": "甲" * 9000}, {"role": "assistant", "content": "乙" * 9000}, {"role": "user", "content": "最後的問題"}]
h = x.assist_history(long, False, 100000)
check("上下文夠大：附件全文都帶上（不再固定截在8000字）", [len(m["content"]) for m in h] == [9000, 9000, 5])
h = x.assist_history(long, False, 10000)
check("上下文不夠：從最舊的開始截、最後一題完整、講明有截", h[-1]["content"] == "最後的問題" and "後面太長" in h[0]["content"] and sum(len(m["content"]) for m in h) < 10000, [len(m["content"]) for m in h])

print("全部通過" if OK else "有項目失敗")
sys.exit(0 if OK else 1)
