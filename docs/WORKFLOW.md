# 使用者動線與介面編排

把 xConsole 改成「這台機器從零到能用」的單一路徑，機群管理退到設定。
本檔是動線的真本：加功能前先找它在哪一步，再動手。

## 一、角色與動線

**一般使用者（拿到一台裝好 xConsole 的機器）**

1. 工作台：看這台跑得動多大的模型 → 照「讓這台跑起來」三步走（裝推理引擎、下載模型、啟動模型）。
2. 模型：在「推薦模型」挑一顆按下載；要別的模型就到「搜尋 Hugging Face」，每個量化都標好跑不跑得動；
   自己已經有檔案就按右上「匯入本機 GGUF」。
3. 執行模型：選一顆已安裝的模型 → 看分層規劃（放顯示卡／系統記憶體／硬碟各多少）→ 設上下文、思考模式、區網存取
   → 看預估速度與第一次載入時間 → 按「啟動模型」→ 看載入進度 → 下方狀態列出現 API 網址可以複製。
   記憶體放不下時自動往後排到硬碟，不必另外勾選；按鈕會標「會用到硬碟，很慢」，存放區在機械硬碟上會提醒改放 SSD。
   MoE 模型用硬碟執行時依張量種類分層：注意力、共用權重與 KV 放顯示卡，專家層留在記憶體映射，放不下的專家用到才從 SSD 讀。
   「高階：啟動引數」列出完整的 llama-server 指令，可以加自訂引數（跟著模型存；自己寫分層參數時自動分層讓位）。
   速度先照記憶體頻寬估，對話過之後改顯示實測，並用實測校正這台其他模型的估算。
4. 對話：直接跟剛啟動的模型聊；按「附件」可以附 PDF、Word、Excel、PowerPoint、OpenDocument、電子書、郵件、純文字與程式碼（主控台抽出文字附進對話；
   帶多少跟著目前模型的上下文走，放不下時在附件上標出模型只看得到前幾字，並可一鍵「改放進知識庫」），
   看得懂圖的模型也能附圖。模型寫出 HTML 可以直接執行預覽、下載、複製。也可以切到管理者設好的第三方 API。
   對話紀錄存在主控台（左邊可搜尋、改名、刪除，換瀏覽器也在）；每則回答可以複製、重新生成、調整回答（更簡潔、更詳細、
   更正式、更口語、換個說法、改用英文）、編輯、刪除，重新生成與調整回答會留下各版本可切換。「對話設定」放系統提示詞與取樣參數。
   說「畫一張…」「生成一段…的影片」就直接產出，附圖說「把…改成…」就改圖（也可以按輸入列的「畫圖」「影片」）；
   「工具」打開時模型可以查這台的狀態與推薦。對話太長時，較早的部分自動整理成摘要再送，畫面上標「已壓縮前 N 則」。
   上方「思考」調強度（自動、關、低、中、高，照模型支援的方式送，不支援的講明）；「問題清單」列出每個提問、點了就跳過去，
   並選回答出來時畫面跟著捲或停在問題。「對話設定」可以存好幾組系統提示詞。左下「匯入與備份」放回匯出的對話、從每日備份找回刪掉的。
   **知識庫**的動線：對話 → 輸入框下面「知識庫」→ 還沒有就按「建立知識庫」→ 到知識庫頁建一個、把檔案拖進去（馬上能查）→ 回對話勾選它 →
   提問 → 回答標編號，點編號看原文。管理者看到「目前只比對文字」時按「準備嵌入模型」，下載、開欄位、啟動一次做完，之後換個說法問也找得到；
   一般使用者看到的是「由管理者準備」。Agent 任務的輸入框下面也有同一顆「知識庫」。
5. Agent：打開就看得到任務範本（公司、學校、機關、寫程式、個人），點一個就填進輸入框，把【】裡的字換成自己的；也可以直接寫。
   選一個工作資料夾（新建在 ~/xconsole-agent/，或「連結這台的資料夾」選既有的專案），要的話再挑「交給誰」：
   一般Agent、一位專家，或一個團隊（主持人分工 → 各自查資料與寫稿 → 審查 → 合成一份）。按「交給Agent」，它自己規劃、建檔、寫程式、跑指令；
   寫檔、改檔、每條指令、送出表單、下載檔案都要人按允許。做完可以接著交代、匯出紀錄；右側的任務清單照工作資料夾分組。
   切到別的功能再回來，打到一半的字、選好的選項與看到的位置都還在，任務在主控台照跑。
   **專家、團隊、技能**的動線：Agent → 2 挑幫手與技能 → 看內建的 → 複製一份改成自己的，或按「請模型幫忙改」把指示寫清楚 → 存檔 → 回Agent任務挑它。
   內建技能包按一下就裝好；管理員裝的大家都能用，一般使用者裝的與自己寫的只有自己看得到。
   要看網頁或檢查自己做的網頁時，Agent用這台已經有的Edge或Chrome在背景開，不會動到你的滑鼠。
   要離開座位時，到同一區的「手機與Telegram」連上手機：電腦顯示 QR 碼，手機掃了之後兩邊出現同樣的六位數字，
   電腦按「數字相同，同意」才連上。之後在手機上看進度、按允許或拒絕、看產出的檔案、接著交代；不想開網頁的人改用 Telegram。
   對話頁的「操作電腦」：看得懂圖的模型看這台的螢幕、控制滑鼠鍵盤，每一步預設先問（管理者要先在這台的設定打開）；
   你一動滑鼠或鍵盤它就先停，停手3秒後才繼續。
6. 畫圖、影片：寫一句描述就產出；模型不在就帶去下載。畫圖可選方形、直式、橫式畫幅、一次 1～20 張，
   也可以放一張參考圖在上面重繪；影片可以放第一格畫面，接著往下演。仿拍影片：給一段有權使用的影片，照它的分鏡拍自己的主題。
   管理員按「開放程式使用」之後，其他系統可以拿金鑰來產圖、產影片。

**管理者（多一台、多台）**

7. 設定：照左側編號做，加入機器 → 設好安全 → 開帳號 → 接外部服務 → 日常維護。
   介面語言（繁體中文、English、日本語、한국어、跟隨系統）在頭像選單與登入畫面切換，記在這個瀏覽器。
   推理引擎下載可以暫停、斷線後接著下載；不能連外的機器改成手動匯入官方安裝包（送齊後核對 sha256）。

## 二、導覽：頂列大區、左側編號步驟

頂列最多六個大區，照使用先後排；左側把這一區的頁分成編號步驟。真本是 `console/static/shell.js` 的 `PAGES` 與 `uiAreas()`，
加一頁就在那裡放進它該在的步驟，沒有放進去的頁不會出現。

| 大區 | 管理員左側的步驟與頁 |
|---|---|
| 工作台 | 工作台、這台機器（多台時）、監測。不到幾頁，不放左側，在頁首切換 |
| 模型 | 總覽 → 1 裝推理引擎 → 2 下載模型（推薦模型、搜尋 Hugging Face）→ 3 啟動模型（執行模型、已安裝的模型）→ 4 給其他程式用（API 串接）；進階：角色欄位、存放區 |
| 對話 | 對話、知識庫 |
| Agent | 1 交代工作（Agent任務）→ 2 挑幫手與技能（專家與團隊、技能）→ 3 排定時間做（定時任務）→ 4 離開座位也能管（手機與Telegram） |
| 創作 | 1 準備模型 → 2 畫圖（畫圖、畫布）→ 3 做語音（語音轉文字、文字轉語音、複製聲音、分離與去雜音，在頁首切換）→ 4 做影片（生成影片、對口型影片、仿拍影片）。語音排在影片前面，因為對口型要先有聲音 |
| 設定 | 總覽 → 1 加入機器（機器、群組）→ 2 設好安全（金鑰與授權、HTTPS 與憑證、帳號與安全）→ 3 開帳號 → 4 接外部服務（第三方 API、MCP服務）→ 5 日常維護（版本與更新、資料放在哪、問題回報、使用報告、記錄）；進階：內部鏡像、品牌與外觀、企業版模組 |

- 使用者只有對話、Agent、創作三區；API 金鑰與我的帳號在右上角頭像選單。維運與檢視沒有下載模型與系統設定。
- 每一步的狀態由真實資料算（`pageFact()`）：已完成／現在做這步／還沒做／還不能做／可略過；還沒讀到顯示「讀取中」，不先當成沒做。
  「還不能做」只在真的要先做前一步時出現。步驟標題點得動，會到這一步還沒做完的那一頁。
- 頂列右側固定是：目前這台機器（多台時）、搜尋頁面（⌘K／Ctrl K）、通知、頭像選單（外觀、語言、回報問題、登出）。
  「目前這台機器」全站共用。「模型」旁的小圓點表示有模型在跑，載入中會換樣子。
- 要人處理的事（憑證快到期、有新版、機器連不上、記憶體架構沒確認）一律走 `notices()`：工作台整塊列出，其他頁從鈴鐺看。
- 網址帶著目前那一頁（`#rec`、`#set:tls`），上一頁、重新整理與傳給同事都會停在同一頁。

## 三、每一頁的骨架

- 深色頁首只給工作台與每個大區的第一頁：一列標題與動作、一列四格數字，高度不超過 140px。其他頁是一列淺色標題。
- 設定類的大區（模型、設定），標題右側有「下一步」與「幾步完成・展開」。
- 頁面自己的按鈕用 `headActs()` 放到標題右側，頁面裡不再重複一次標題。
- 內容最寬 1440 置中；長清單在自己的區塊裡捲，整頁不超過兩個畫面高。
- 進場動畫只在使用者切頁時播一次。自動更新走 `paintMain()`／`swapChanged()`，只換有變的部分。

| 頁 | 主體 |
|---|---|
| 工作台（一台） | 要處理的事 →「讓這台跑起來」進度 → 執行中的模型 → 這台跑得動多大的模型與硬體規格 |
| 工作台（多台） | 要處理的事 → 系統上線順序 → 各群組的機器 |
| 推薦模型 | 清單：名稱、標籤、量化選擇、等級＋預估 tok/s＋分層條、動作 |
| 執行模型 | 左：自動分層規劃（顯示卡／系統記憶體／硬碟）；右：上下文、看圖、思考、區網、效能與穩定、預估、啟動；下方：載入進度與執行中狀態。模型選單分語言、畫圖、影片三組。啟動失敗的原因與修復按鈕放在規劃與設定的上面，修好後變「重新載入模型」 |
| 對話 | 左：新對話、搜尋、對話清單；上：模型選擇、狀態、思考強度、問題清單、對話設定、匯出；中：訊息；下：輸入框（Enter 送出、擋輸入法組字、上緣可拉高）；左下：管理知識庫、匯入與備份 |
| 知識庫 | 上：檢索方式（文字比對，或加語意檢索）與準備嵌入模型；左：知識庫清單；右：檔案、放進檔案、分享、試查 |
| Agent任務 | 上：模型、工作資料夾、交給誰；中：任務範本（還沒有任務時）或對話與步驟；下：輸入框；右側面板：任務清單（照工作資料夾分組）、計畫、背景指令、改動的檔案、專案記憶、工作資料夾 |
| 專家與團隊 | 上：專家／團隊切換、分類、搜尋；左：清單（內建、共用、自己的）；右：內容與修改 |
| 技能 | 上：內建技能包（一鍵安裝）；下：已經能用的技能、自己寫技能、從外面匯入（管理員） |
| 手機與Telegram | 連一支手機（QR 碼、核對數字）；已配對的手機（上次使用、改名、撤銷、讓它看電腦畫面）；Telegram 機器人（權杖 → 綁定 → 預設用哪個資料夾與模型）；管理者另有對外網址與兩個總開關 |
| 手機頁（phone.html，獨立的輕量頁） | 底部分頁列：工作、對話、電腦畫面（管理員才有）、設定。等你決定的動作一律排在工作頁最上面 |
| 畫圖／生成影片 | 左：表單；右：結果（兩格各自捲動）；下：作品 |
| 仿拍影片 | 清單：左開新的、右我的仿拍；專案：上面六步，下面左邊鏡頭、右邊那一鏡的拍法與文字 |

三色分層條的顏色語意固定：藍色＝放顯示卡（最快）、綠色＝放系統記憶體、灰色＝放硬碟（最慢）；紅色只給品牌與選取。

## 四、等級

`smooth` 流暢（≥ 10 tok/s 且全部放快速層）、`ok` 能跑（放得下但慢，或部分專家在系統記憶體）、
`disk` 要用硬碟（放不進記憶體，權重按需從硬碟讀，通常不到 1 tok/s；AI 395 這類 BIOS 切兩塊的機器也可以，系統那塊只當頁快取，跑的時候有看門狗）、
`no` 放不下、`unknown` 待更新。

## 五、API 合約（前後端以此為準）

所有路徑都經主控台 `/api/...`，登入後才能用；寫入動作記稽核。

1. **Hugging Face 量化清單附等級**：`POST /api/node/{n}/library/hf` 回應的每個 `choices[i]` 多一個
   `plan: {level, tok_s, place, need_gib, split: {gpu, ram, disk}, guess}`；整體多 `pick`（建議的 stem）。
   `guess: true` 表示拿不到這個 repo 的模型結構，用稠密模型假設估的。
2. **已安裝清單附等級**：模型庫取得的每個 GGUF 多 `plan`（同上格式）。
3. **載入進度**：`GET /api/node/{n}/slot/{s}/progress` → `{state: idle|loading|ready|failed, stage: prepare|read|alloc|warmup|done,
   pct, read_gib, total_gib, elapsed_sec, eta_sec, message}`。換模型的請求進行中，前端每秒輪詢一次。
4. **執行預覽**：`POST /api/preview {html}` → `{url: "/preview/<id>"}`；`GET /preview/<id>` 回原文並帶
   `Content-Security-Policy: sandbox allow-scripts ...`（不透明來源，拿不到主控台的 cookie）、`X-Frame-Options: SAMEORIGIN`。
   只有建立者看得到，30 分鐘過期，單筆上限 2 MB。
5. **用硬碟執行**：換模型時帶 `allow_disk: true`（前端要管理者勾選確認才帶）。`unified_split` 一律回 400。
   執行設定（`apiinfo` 的 `run`）多 `split: {gpu, ram, disk}` 與 `disk_allowed`。
6. **第三方 API**：`GET /api/providers`（不回金鑰，只回 `key_set`）、`POST /api/providers/save`、
   `POST /api/providers/{id}/delete`、`POST /api/providers/{id}/models`、`POST /api/providers/{id}/chat`（串流格式同本機對話）。
   金鑰 AES-256-GCM（`enc:v1:`）落地；中國來源的服務標 `cn_origin`。
7. **Agent**：每台機器預設關閉，要在「這台的設定」打開。工作資料夾只能在 `~/xconsole-agent/` 底下。
   `GET /api/node/{n}/agent/folders`、`POST /api/node/{n}/agent/folders/create`、
   `POST /api/agent/tasks {node, folder, model, prompt}`、`GET /api/agent/tasks`、`GET /api/agent/tasks/{id}`、
   `POST /api/agent/tasks/{id}/approve {allow, always}`、`POST /api/agent/tasks/{id}/stop`。
   任務狀態 `running|waiting_approval|done|failed|stopped`；回 `plan`、`files`、`log`、`pending`、`tree`。
8. **推理引擎下載與手動匯入**：預編譯版下載中按「暫停下載」→ 狀態 `paused`；再按「繼續下載」用 HTTP Range 接著下，
   整個檔核對官方 sha256 才安裝。手動匯入：`POST /api/node/{n}/(llama|sd)/import?name&offset&total`（本文是檔案位元組、每塊最多 64 MB、
   帶 `X-XConsole-Upload: 1`）、`POST .../import/status {name}`、`.../import/cancel {name}`、`.../import/install {name, sha256?}`；
   安裝進度與編譯共用 `.../build/progress`（`mode: "import"`）。
9. **對話附件**：`POST /api/extract {name, b64}` → `{text, chars, truncated, pages}`；上限 15 MB、抽出最多 60 萬字（送給模型時再照它的上下文截）。
10. **畫圖參數**：`POST /api/node/{n}/sd/generate` 多 `count`（1～20，只限畫圖）、`init_image`（data URL，PNG／JPEG／WebP，4 MB 內）、
    `strength`（0.05～1，只限畫圖）。一次多張的產出用 `GET .../sd/jobs/{id}/output/{i}` 取第 i 張，參考圖用 `.../init`。
    另有 `guidance`、`place`（`auto|gpu|split|ram`）、`ref_videos`／`ref_audios`（先分塊上傳拿到的編號，最多各 3 個）。工作多回 `stages: [{stage, secs}]`。
    自己組模型 `POST .../sd/custom`；影片工具 `GET .../sd/ffmpeg`、`POST .../sd/ffmpeg/install`（管理員）。
    仿拍影片 `GET /api/remake`、`GET /api/remake/{id}`、`POST /api/remake/start`、`POST /api/remake/{id}/(write|edit|make|redo|pause|resume|delete)`。
    ComfyUI 挑欄位 `GET／POST /api/comfy/workflows/{id}/fields`（管理員；`{show: [{id, label}] | null}`）。
11. **機器偵測**：Linux 的 Intel 顯示卡（sysfs vendor 0x8086）用 Vulkan 編譯（缺 `libvulkan-dev glslc spirv-headers` 時講清楚要裝什麼）；
    存放區是不是機械硬碟：Linux 讀 `queue/rotational`、macOS 讀 `diskutil` 的 SolidState、Windows 讀 `Get-PhysicalDisk` 的 MediaType。
12. **對話紀錄**（每個人只看得到自己的；內容與附圖 AES-256-GCM 加密落地；每人最多 500 則，超過刪最舊的）：
    `GET /api/chats?q=` → `{items: [{id, title, target, n_msgs, created, updated, snippet?}], limit}`（`q` 搜標題與內容，命中內容時帶 `snippet`）；
    `GET /api/chats/{id}` → `{id, title, target, created, updated, msgs, settings, summary?}`；
    `POST /api/chats/save {id?, title, target, msgs, settings, summary?}` → `{id, updated, images: {訊息序號: "blob:<id>"}}`
    （訊息裡新附的圖用 data URL 送，存成獨立 blob 後換成 `blob:<id>`；本文上限 16 MB）；
    `GET /api/chats/blob/{id}`（附圖原檔）；`POST /api/chats/{id}/rename {title}`、`POST /api/chats/{id}/delete`、`POST /api/chats/delete-all`。
    訊息欄位：`role`、`content`、`reasoning`、`stat`、`error`、`image`、`docs`、`alts`＋`alt`（回答的各版本）、`gen`（對話裡畫圖、做影片：
    `{node, job, kind, prompt, asked, model, title, count, state, edit}`）。
14. **執行與設定**：`GET/POST /api/node/{n}/llama/args`（`{model, args}`，自訂啟動引數，白名單）；`run_options` 多 `cmd`、`extra_args`、
    `measured_tok_s`、`speed_factor`、`tiered`、`cpu_moe`；機器設定多 `gpu_override`（`null`／`"cpu"`／`{name, vendor, vram_gib}`）、
    `hf_mirror`、`github_proxy`、`desktop_enabled`；`POST /api/settings/hf {token}|{clear:true}`（加密保存，GET `/api/settings` 回 `hf_token_set`）。
15. **Agent 連結資料夾**：`GET /api/node/{n}/agent/browse?path=`（只列子資料夾，`ok`／`why`）、`POST .../agent/folders/link {path}`、
    `POST .../agent/folders/unlink {name}`；`/agent/folders` 的連結項目多 `linked`、`path`、`broken`。
16. **操作電腦**：`GET /api/node/{n}/desktop/status` → `{enabled, available, how, why, os}`；`POST /api/computer/tasks {node, model, goal}`、
    `GET /api/computer/tasks/{id}?after=<截圖編號>`、`POST .../decide {allow, always, pending}`、`POST .../stop`；
    `POST /api/node/{n}/desktop/open {path}`（只開模型存放區與 Agent 工作資料夾底下）。
17. **線上更新**：`GET /api/update` → `{current, job, backups, agent_sha256, nodes: [{id, name, online, sha256, current, old_agent}]}`；
    `POST /api/update/check`（問 GitHub 最新正式版）、`POST /api/update/apply`（網址與 sha256 由主控台自己問 GitHub，不收畫面送的）、
    `POST /api/update/upload?sha256=`（本文是 .tar.gz，`application/octet-stream`＋`X-XConsole-Upload: 1`，64 MB 內）、
    `POST /api/update/rollback`、`POST /api/update/agent/{node}`（把隨附的代理推過去）。代理端 `GET /self`、`POST /self/update {code, sha256}`。
    正式版由 `.github/workflows/release.yml` 在打 `v*` 標籤時建立（`VERSION` 要跟標籤一致）。
18. **介面語言**：`console/static/i18n.js` 依選的語言把畫面文字換成 `i18n-{en,ja,ko}.json`；字典由 `scripts/i18n_extract.py` 抽字串、
    `scripts/i18n_translations.json` 是翻譯真本、`scripts/i18n_build.py` 產生字典。模型回答、程式碼、路徑不翻。
19. **知識庫**（自己的，加上管理者分享到自己群組的；看不到的一律回 404）：
    `GET /api/kb` → `{items, mode: "text"|"hybrid", embedders, setup?, can_share}`、`GET /api/kb/{id}`（檔案清單與索引進度）、
    `GET /api/kb/{id}/doc/{doc}?at=`（出處的原文與前後段）；`POST /api/kb/save {id?, name, note, share, groups}`（分享只限管理員）、
    `POST /api/kb/{id}/add {name, b64}`（30 MB 內）、`.../rebuild`、`.../delete`、`.../doc/{doc}/delete`；
    `POST /api/kb/search {kbs, q, room?}` → `{hits, context, mode, …}`（`context` 是組好要給模型的文字，`room` 是上下文還剩多少字）；
    `POST /api/kb/embed/setup|cancel`（只限管理員：下載、加欄位、啟動嵌入模型）。
20. **對話匯入與備份**：`POST /api/chats/import {items}`（一次一批，同一則不重複）；`GET /api/chats/backups`、
    `POST /api/chats/backups/restore {day, every}`（`every` 為真才蓋掉現在還在的）、`.../forget`（刪自己的備份）、`.../run`（立刻備份，只限管理員）；
    `GET/POST /api/chats/prompts`（存好的系統提示詞，每人一份）。
21. **思考強度**：本機對話與第三方 API 的請求多收 `think_level`（`off`／`low`／`medium`／`high`），由主控台與代理翻成各模型、各服務認得的寫法。
22. **搜尋引擎**：`GET/POST /api/settings/search` 多 `order`（勾選並排好順序的引擎）、`keys`、`clear_keys`；回應只有 `key_set`，不回金鑰。
23. **專家、團隊與範本**：`GET /api/agent/library` → `{templates, cats, roles, teams, tools, limits, manage}`（內建、共用、自己的合在一起，`scope: builtin|shared|mine`）；
    `POST /api/agent/roles/save {id?, name, desc, cat, prompt, tools, shared}`、`.../roles/{id}/delete`、`.../teams/save {id?, name, desc, members, lead, reviewer, calls, minutes, tokens, shared}`、
    `.../teams/{id}/delete`（共用的只限管理員，別人的回404）；`POST /api/agent/roles/improve {node, model, prompt, want}` → `{prompt}`。
    開任務多收 `role` 或 `team`（擇一）；任務多回 `who: {kind: role|team, id, name, scope?}`（交給誰；內建的帶 `scope: builtin`）；紀錄每一筆多 `by`（哪位成員）。
24. **背景指令**：代理 `POST /agent/exec/start {folder, cmd, tag}` → `{id}`、`.../status {id, wait}`、`.../stop {id}`；`/agent/exec/cancel {tag}` 整棵收掉。
    主控台 `POST /api/agent/tasks/{id}/bg {bg, act: show|stop}`。任務多回 `bg: [{id, command, state, code, started}]`。
25. **背景瀏覽器**：代理 `GET /agent/browser/status` → `{available, name, why}`、`POST /agent/browser/(open|read|click|type|key|scroll|back|shot|download|close)`；
    要核准時回 `{need: submit|download|local, token, ask}`，同一動作帶 `token` 再送一次才會做。
26. **任務匯出**：`GET /api/agent/tasks/{id}/export` 與 `GET /api/agent/export?node=&folder=`（整個資料夾），回 `{text}`，由網頁存成Markdown檔；只有自己的。
27. **技能**：`GET /api/agent/skills` 多 `packs`（內建技能包，`installed`）；`POST /api/agent/skills/packs {ids, shared}`、`POST /api/agent/skills/write {id?, name, description, content, shared}`。
    管理員裝的與 `shared` 的大家都能用，其他只有自己看得到。
28. **操作電腦**：動作多 `open_app {app}`；這台的人3秒內動過滑鼠鍵盤時，代理回409 `{user_active, wait}`，主控台等他停手再重新截圖。
13. **取樣參數**：本機對話（`/api/node/{n}/chat/{s}`）與助理（`/api/assistant` 的 `sampling`）收 `temperature` 0～2、`top_p` 0～1、
    `top_k` 0～1000 整數、`min_p` 0～1、`repeat_penalty` 0.5～2、`presence_penalty` -2～2、`max_tokens` 1～131072、`seed` -1～2^31-1（-1＝隨機，不送）；
    第三方 API 只轉送 `temperature`、`top_p`、`presence_penalty`、`max_tokens`、`seed`。助理另收 `system`（接在主控台的助理指示後面）。
