# xConsole 模型主控台

云碩科技**AI主機與工作站**的模型主控台。一句話：**哪台機器上開了哪個模型、還剩多少記憶體、能不能再開，不用再自己記。**

## 定位

專門給這三個系列：

| 系列 | 代表機 | 記憶體架構 |
|---|---|---|
| **AMD Ryzen AI 395 系列** | 兩台 AMD AI 395 Strix Halo（HP Z2 Mini G1a） | 96 GiB 給 GPU，系統只剩 31 GiB（切兩塊） |
| **MIC-743／Jetson 系列** | AGX Thor（`.20`）、AGX Orin、Orin NX | 統一記憶體單一池 |
| **DGX Spark 系列** | GB10（`.24`／`.25`／`.32`） | 統一記憶體單一池 |

這三個系列的共同點是**統一記憶體**——也正是傳統「看顯存」的儀表板會盯錯數字的地方。
`nvidia-smi` 在 GB10 與 Thor 上回的 `memory.total` 是 `[N/A]`；Strix Halo 則是顯存看起來很鬆、
真正會把整台拖死的是那 31 GiB 的系統記憶體。**xConsole 就是為了算對這件事而存在的。**

**一台也管，十台也管。** 單機模式把代理與主控台裝在同一台，客戶拿到機器開瀏覽器就能用，
不需要另外準備管理機；之後要串成多台，代理與欄位登錄完全不用動。
機群裡的傳統多卡伺服器（MI50 農場、P100、Ada）也能納管，走 `discrete` 架構，但不是本產品的主場。

### 版本

| 版本 | 名稱 | 說明 |
|---|---|---|
| 個人版 | **xConsole Personal** | 桌面安裝檔、管一台。就是本 repo 的開源核心，不另開 repo |
| 企業版 | **xConsole Enterprise** | 閉源模組（私有 repo），內含教育包（電腦教室）與企業包（單一登入、核准模型清單、分批推送等）；主控台偵測到並驗過簽章才載入 |

學校電腦教室與企業多工作站的規劃見 [`docs/WORKSTATION_FLEET.md`](docs/WORKSTATION_FLEET.md)。

- 線上位置：`https://192.168.11.27:9400`（自簽憑證，瀏覽器會先警告一次）
- 登入：帳號 `admin`，密碼依交接另行提供（不寫進版控）；登入後可在「設定 → 帳號與安全」自行變更
- 目前納管：兩台 AMD AI 395 Strix Halo（HP Z2 Mini G1a）、一台 Jetson AGX Thor（與 MIC-743 同一顆 SoC）

---

## 一、它解決什麼

這套東西的價值不在監控——監控你已經有了（amd-cluster-monitor、gpufleet）。價值在三件監控做不到的事：

1. **准入控制**：載模型之前先算「載下去之後最壞會剩多少」，不夠就擋住。
   這擋的是兩台 AMD AI 395 Strix Halo 被 OOM 拖死整台、需要走到機器前面物理重開的那種事故。
2. **情境切換**：同一顆模型、同一台機器，寫程式後端要長脈絡、抓料要吞吐。
   一鍵切換整組參數，參數留在平台上而不是留在腦袋裡。
3. **角色欄位**：按「主腦／副腦／聽覺／說話／記憶／判斷／雙手／眼睛」排版，
   空的欄位自己會喊話，一眼看出這台還缺什麼。

## 二、三種記憶體架構分開算（最關鍵的設計）

機群裡有三種完全不同的記憶體模型，**套同一條公式會盯錯數字**：

| 架構 | 機器 | 怎麼回事 | 底線預設 |
|---|---|---|---|
| `unified_split` | 兩台 AMD AI 395 Strix Halo | BIOS 切 96 GiB 給 GPU，**系統只剩 31 GiB**。會把整台拖死的是系統這塊，不是顯存 | 系統 RAM 15 GiB |
| `unified_single` | DGX Spark、Jetson | 統一記憶體一個池，GPU 與系統搶同一塊，不能分開算成「各自都夠」 | 12 GiB |
| `discrete` | MI50 農場、P100、Ada、5090 | 每張卡自己的顯存，另外一塊系統 RAM | 顯存 1 GiB／RAM 8 GiB |

底線可在各機 `~/.xconsole/registry.json` 用 `ram_floor_gib`／`vram_floor_gib` 覆寫。

### 多卡（discrete、兩張以上）

卡數不用設定，每次量測現場數：NVIDIA 是 `nvidia-smi` 每張卡一列（卡號＝它的 index），AMD 是 `/sys/class/drm/cardN`（卡號＝N）。
單卡的機器下面這些都不出現，行為跟以前一樣。

| 項目 | 做法 |
|---|---|
| 畫面 | 機器頁的顯存先畫全部卡的合計，再每張卡一條，標出綁在那張卡上的欄位；欄位卡上有「卡 N」標籤 |
| 綁卡 | 換模型視窗多一組「用哪幾張卡」，沒勾＝全部卡（llama.cpp 照卡的大小按層拆）。綁定存在欄位的 `gpu_ids`，換模型沒帶 `gpus` 就維持原本的綁定 |
| 建議 | 照「可用量由大到小」挑最少張數：單張放得下就綁最空的那張（少了跨卡傳輸，其他卡能跑第二個模型），放不下才多張一起扛 |
| 准入 | 逐張卡算：模型照卡的大小攤到它用的每張卡，任何一張跌破底線就擋，理由點名是哪張卡。改綁卡時，舊模型釋放的量還給它原本用的卡 |
| 啟動 | NVIDIA 設 `CUDA_DEVICE_ORDER=PCI_BUS_ID` 加 `CUDA_VISIBLE_DEVICES`（不設排序的話 CUDA 把最快的卡排第一，跟 `nvidia-smi` 對不上）；AMD 經 KFD 拓撲把 drm 卡號換成 HIP 序號（.70 實測 card1～8 ＝ HIP 0～7，card0 是主機板的顯示晶片），對不上就拒絕啟動 |

目前只有 llama.cpp 欄位能在網頁上綁卡；登錄檔裡手動寫了 `gpu_ids` 的其他服務，`gpu_ids` 只用來算帳，不會替它設環境變數。

### KV 的大小因模型而異，差好幾個數量級

`Qwen3.8-Flash-Next` 是 GDN／線性混合注意力，int8 下只要 **1,056 B/token**，
128K 全開也才 **0.13 GiB**。實測佐證：`.27` 把 `--max-context` 由 32,768 改成 131,072，
載入後剩餘顯存由 33,026／33,416 MiB 變成 33,094 MiB，**上下文變四倍而顯存沒變**。

傳統全注意力模型可以到幾十萬 B/token，同樣 128K 要吃掉幾十 GiB。
所以欄位可以用 `kv_bytes_per_cell` 指定自己的值，沒指定才用引擎預設表。
**不要假設所有模型的 KV 成本一樣。**

## 三、架構

```
瀏覽器 ──HTTPS──> xConsole 主控台（.27:9400）──HTTPS＋Bearer（驗證對方憑證）──> 各機節點代理（:9401）
                                                              └─> 同機 node_agent（:9300）取硬體指標
```

- **節點代理** `agent/xconsole_agent.py`：每台一支，只用 Python 標準函式庫。
  硬體指標優先取用同機已在跑的 `amd-node-agent`（不重複造探針），它沒有才自己量
  （nvidia-smi → amdgpu sysfs → /proc）。代理自己負責：欄位與模型狀態、准入試算、
  啟停、情境套用、埠口掃描、記錄。
- **主控台** `console/xconsole_server.py`：彙整各機、對人提供畫面與登入。
- **前端** `console/static/`：原生 HTML/CSS/JS，不需要建置工具。
  照 `console-ui-architecture` 的頂部雙列殼層與 `xcloud-web-style` 的品牌視覺。

### 為什麼前端沒用 React／Vite

`console-ui-architecture` 的 React＋Vite＋Tailwind 骨架是為「多單元平台」設計的
（xStudio 那種規模）。這裡只有四頁、一份密集儀表板，加一套建置鏈會讓它變成
「要先 npm build 才能改一行字」。所以殼層、token、互動鐵則、動態層次四件套全部照規範做，
但用原生三件組實作，單檔 scp 就能更新。**如果之後長到多單元，再換 React 骨架。**

## 四、怎麼用

### 介面與動線

頂列六個大區照使用先後排，左側把這一區的頁分成編號步驟，真本是 [`docs/WORKFLOW.md`](docs/WORKFLOW.md)：

**工作台｜模型｜對話｜Agent｜創作｜設定**

- **左側編號步驟**：每一步標「已完成／現在做這步／還不能做／可略過」，狀態由這台的真實資料算出；點步驟標題就到還沒做完的那一頁。平常用不到的頁收在最下面「進階」。左側可以收成只剩圖示，手機改成側滑選單。
- **右上角**：搜尋頁面（⌘K／Ctrl K）、通知（有新版、憑證快到期、機器連不上）、頭像選單（外觀、語言、回報問題、登出）。多台時另有「目前這台機器」切換，全站共用。
- **工作台**：要處理的事、「讓這台跑起來」做到第幾步、執行中的模型（API 網址可複製、去對話、停止）、「流暢執行 NB 以內」。多台時先列各群組的機器，可切到「這台機器」與「監測」。
- **模型**：1 裝推理引擎 → 2 下載模型 → 3 啟動模型 → 4 給其他程式用；進階有角色欄位與存放區。每顆都標等級（流暢、勉強、要用硬碟、跑不動；頻寬沒填時標「放得下」）、預估 tok/s 與三色分層條（藍色＝放顯示卡、綠色＝放系統記憶體、灰色＝放硬碟）。
- **執行模型**：選一顆已安裝的模型 → 自動分層規劃 → 上下文（自動／8K～1M）、看圖、思考模式、區網存取 → 預估速度與第一次載入時間 → 「啟動模型」→ 載入進度 → 執行中狀態。**使用者不必先懂欄位**：這台還沒有語言模型欄位時，按啟動會自動建一格「主模型」。
- **對話**：對話與知識庫兩頁。本機模型、第三方 API、主控台助理三種來源；提問前可以先查自己的知識庫，回答附出處；程式碼區塊可複製、下載，HTML 可「執行預覽」（沙盒網址，拿不到登入）。
- **Agent**：選工作資料夾、挑一個範本或自己寫要做什麼；可以交給一位專家，或讓一個團隊分工再合成一份。寫檔、改檔、指令、在網頁上送出與下載都要人按允許。每台預設關閉，在「設定 › 機器 › 這台的設定」打開。離開座位時可以用手機或Telegram看進度、按允許、接著交代。
- **創作**：1 準備模型 → 2 畫圖（畫圖、畫布）→ 3 做語音（語音轉文字、文字轉語音、複製聲音、分離與去雜音）→ 4 做影片（生成影片、對口型影片）。
- **設定**：1 加入機器 → 2 設好安全 → 3 開帳號 → 4 接外部服務 → 5 日常維護；進階有內部鏡像、品牌與外觀、企業版模組。

### 桌面版：點兩下就裝好（一般使用者用這個）

做成桌面應用程式：不用系統管理員、不用先裝 Python、不用開命令列，也不用處理憑證警告。

| 系統 | 安裝檔 | 裝在哪 |
|---|---|---|
| Windows 10／11 | `xConsole_<版本>_x64-setup.exe` | 使用者自己的 `%LOCALAPPDATA%\xConsole`；開始功能表與桌面捷徑，「設定 › 應用程式」可以解除安裝 |
| Windows 11 on ARM（RTX Spark、高通Snapdragon筆電） | `xConsole_<版本>_windows-arm64-setup.exe` | 同上；已經裝 x64 版的直接裝這個蓋過去，設定與模型都留著。另一個 `_arm64-setup.exe` 是給舊版線上更新用的，不必自己下載 |
| macOS（Apple Silicon） | `xConsole_<版本>_aarch64.dmg` | 拖進「應用程式」 |
| Linux（Ubuntu 22.04以上） | `.AppImage`（點兩下就跑）或 `.deb` | — |
| Windows，電腦不能連外 | `xConsole_<版本>_windows-x64-offline.exe`（ARM筆電是`windows-arm64-offline`） | 跟一般安裝檔一樣，內附WebView2，安裝時不必上網 |
| Windows，不想安裝 | `xConsole_<版本>_windows-x64-portable.zip`（ARM筆電是`windows-arm64-portable`） | 解壓縮後直接開`xConsole.exe`；設定與模型都放在同一個資料夾的`data` |

- 安裝檔內含獨立的 Python 3.12 與主控台、節點代理；打開應用程式就帶起它們，關掉視窗會縮到系統匣（模型照常服務），系統匣選「結束 xConsole」才停。可以在系統匣勾「開機自動啟動」。
- 這台自己的視窗不用登入。別台電腦要連進來，到「設定 › 帳號與安全」設一組密碼、打開「區網存取」，走 HTTPS＋密碼。
- 給一般人用的預設（2026-11 在 HP 筆電照一般使用者走一遍後定的）：第一次打開直接套用偵測到的記憶體架構；新模型只給這台自己用（不會跳防火牆詢問）、不先思考；設定頁只留帳號、推理引擎、更新、第三方 API、記錄。
- 記憶體：Windows／macOS 不夠時作業系統會改用硬碟分頁（變慢、不會當機），所以底線只是「建議留」，剩不到 1.5 GiB 才擋；沒指定上下文時放不下會自動縮到 16K、8K 再試。Linux 統一記憶體機（DGX Spark、Jetson、AI 395）照舊是硬底線，因為吃爆會整台卡死。
- 模型頁可以直接貼 Hugging Face 網址或「作者/模型」；原始權重（沒有 GGUF）的 repo 會列出社群轉好的 GGUF 版本讓人挑。
- 資料（設定、模型、引擎、對話）放在 `%LOCALAPPDATA%\tw.xcloudinfo.xconsole`（macOS：`~/Library/Application Support/tw.xcloudinfo.xconsole`），解除安裝不會刪。
- 更新：「設定 › 版本與更新」下載新版安裝檔、核對 GitHub 公布的 sha256 再打開它。免安裝版不會自己更新，那一頁會寫出換版的四個步驟。
- 同時只會開一份：再點一次圖示是把原本的視窗叫回來。螢幕比較小時視窗會自動縮到放得下並置中；外接螢幕拔掉後也會回到看得到的地方。
- 學校或公司用大量部署裝過系統代理的電腦（`install.sh --console`、`install.ps1`以SYSTEM執行）：桌面版打開時會認出來，不再帶起自己的代理，改經本機使用者通道接系統代理（Linux `/run/xconsole/user/agent.sock`、macOS `/Library/Application Support/xConsole/run/agent.sock`、Windows具名管道`xconsole-user`）。這條通道只給坐在電腦前的人用，只能看狀態、群組鎖定、已安裝的模型與對話；換模型、改設定要請管理者在學校或公司的主控台做，每筆請求寫進系統代理的`user-channel.log`。
- 安裝檔由 CI（`.github/workflows/desktop.yml`）在三個平台各自建；Windows 那台會實際靜默安裝、啟動、確認主控台與代理起得來、結束後不留行程、再解除安裝。打 `v` 標籤時附到同一個正式版。原始碼在 `desktop/`（Tauri 2），內含的 Python 由 `desktop/scripts/prepare_payload.py` 準備（核對 sha256）。
- 安裝檔目前沒有程式碼簽章，每一版附的`SIGNING-STATUS.txt`會寫明哪些簽了、哪些沒簽。Windows 第一次開會出現 SmartScreen「已保護您的電腦」，按「其他資訊 › 仍要執行」；macOS 要在「系統設定 › 隱私權與安全性」按「仍要打開」。
- macOS的簽章與公證流程已經寫在`desktop.yml`，在GitHub的secrets填好下面五個就會生效，只有`v`標籤才送公證；沒填照舊打包並標示未簽章。Windows仍缺程式碼簽章憑證。

| secret | 內容 |
|---|---|
| `APPLE_SIGN_P12_BASE64` | Developer ID Application憑證（含私鑰）匯出的`.p12`，轉成base64 |
| `APPLE_SIGN_P12_PASSWORD` | 匯出`.p12`時設的密碼 |
| `APPLE_NOTARY_KEY_BASE64` | App Store Connect API金鑰（`.p8`），轉成base64 |
| `APPLE_NOTARY_KEY_ID`、`APPLE_NOTARY_ISSUER_ID` | 那把金鑰的Key ID與Issuer ID |

- Linux版在Ubuntu 22.04的容器裡建（`desktop/scripts/build_linux.sh`），建好會檢查用到的系統函式庫不超過22.04附的版本。

### 伺服器版安裝：Ubuntu、macOS、Windows 都可以（多台機群、開機就跑、沒人登入也服務）

客戶拿到的安裝包（這個 repo 的壓縮檔）解開後，在那台機器上執行一行，主控台＋節點代理就裝成開機自啟：

| 系統 | 指令 | 裝成什麼 |
|---|---|---|
| Ubuntu（含 DGX Spark、Jetson） | `bash install/install.sh` | systemd 使用者服務，開 linger（沒人登入也會跑） |
| macOS（Apple Silicon） | `bash install/install.sh` | launchd 的 LaunchAgent（登入後自動啟動） |
| Windows 10／11／Server | 「Windows PowerShell（系統管理員）」執行 `powershell -ExecutionPolicy Bypass -File install\install.ps1` | 工作排程器，開機自啟（SYSTEM 帳號，資料放 `C:\ProgramData\xConsole`、權限只給 SYSTEM 與系統管理員），並開防火牆 9400／9401／9402（工作站連回）／8090～8289 |

需要 Python 3.9 以上（macOS 沒有的話先 `xcode-select --install`）；對話附PDF要3.10以上，用3.9時畫面會提示升級，升級後重跑一次安裝即可，帳號與設定都留著。**Windows用正式版附的`xconsole-<版本>-windows-x64.zip`（Windows完整包）就不必先裝任何東西**：裡面的`winrt\`內附Python、全部相依套件與Visual C++執行階段，安裝程式直接用它，不建虛擬環境、不連pypi.org；只有用原始碼包時才會問要不要用winget裝Python。
安裝時會問管理者帳號與密碼；自動化安裝用 `--password-file <檔>`（Windows `-PasswordFile`），檔案第一行帳號、第二行密碼。
移除：`--uninstall`（Windows `-Uninstall`），資料保留。

要把別台機器加進來，在網頁「加一台機器」產生指令：Linux 與 macOS 是同一行 `curl … | bash`，Windows 是一行
`powershell -EncodedCommand …`（畫面上可以展開原文）。兩種都釘住主控台的憑證，不是關掉驗證。
Windows那台不必先裝Python：主控台備妥「Windows工作站執行環境包」（`xconsole-runtime-<版本>-win-x64.zip`）之後，腳本從主控台下載它、核對sha256再解開。
主控台啟動時會依自己的版本從GitHub下載一次（核對GitHub公布的sha256）；不能連外的主控台，到「加一台機器 → Windows」上傳同一個檔即可。

**大量部署（Intune、SCCM、Jamf、Ansible、映像派送）**：安裝包派送到每台，加入碼寫進回應檔，用 root／系統管理員跑一行，只裝節點代理並加入既有的主控台。
指令與指紋在「加一台機器 → 大量部署」抄：

| 系統 | 指令 | 裝成什麼 |
|---|---|---|
| Linux | `sudo bash install/install.sh --console <主控台:埠> --fingerprint <指紋> --join-code-file <回應檔> [--data-dir <資料夾>]` | 專用帳號 `xconsole`（資料預設 `/var/lib/xconsole`），開機由 systemd 帶起它的服務（linger） |
| macOS | 同上 | 隱藏帳號 `_xconsole`（資料預設 `/opt/xconsole`），LaunchDaemon；背景服務拿不到 Metal 時改用 CPU 跑，機器頁會標出來 |
| Windows | `powershell -ExecutionPolicy Bypass -File install\install.ps1 -Console <主控台:埠> -Fingerprint <指紋> -JoinCodeFile <回應檔> [-DataDrive D:]` | SYSTEM 開機自啟，資料放 `C:\ProgramData\xConsole`（或 `D:\xConsole`），開防火牆 9401 與 8090～8289 |

- 加入碼**不收指令列與環境變數**（會留在行程清單與派送紀錄）：`--join-code`／`-JoinCode` 一律拒絕。只收回應檔或標準輸入（回應檔寫 `-`）。
- 回應檔權限：Linux 與 macOS 擁有者 root、權限 600；Windows 擁有者 Administrators、權限只給 SYSTEM 與 Administrators（`icacls <檔> /setowner *S-1-5-32-544; icacls <檔> /inheritance:r /grant:r *S-1-5-18:F *S-1-5-32-544:F`，擁有者可以自己把權限加回去，所以兩項都驗）。安裝程式讀完就刪；權限不對也會刪掉，並要求到主控台作廢那個碼。
- 指紋是主控台目前憑證的 SHA-256，只接受這一張；主控台換成正式憑證後可以不給指紋，改用一般驗證。
- `--data-dir` 只能用英數字與 `. _ - /`（要寫進 systemd 與 launchd 設定）；Windows 的資料夾權限整份換成只有 SYSTEM 與 Administrators，讀回來核對過才放權杖與私鑰。
- 移除：`sudo bash install/install.sh --uninstall`（Windows `-Uninstall`），專用帳號與資料保留。

**三個系統哪裡不一樣：**

| | Linux | macOS | Windows |
|---|---|---|---|
| 模型服務誰看管 | systemd（`xc-<欄位>-llama.service`） | 代理自己（`Supervisor`） | 代理自己（`Supervisor`） |
| 推理引擎 | DGX Spark（GB10）與一般PC（x64）的NVIDIA顯示卡下載官方預編譯版（CUDA 13／12），試算不過就改成在這台編譯；其他在這台編譯（CUDA／ROCm跟著驅動；Intel顯示卡、或AMD沒有ROCm時用Vulkan） | 下載官方預編譯版（Metal） | 下載云碩驗證過的固定版本（CUDA 13／12、Vulkan或CPU，依顯示卡與驅動自動選，拿不到就往下退） |
| 不能連外時 | 三個系統都一樣：在別台下載官方安裝包，從「安裝推理引擎」視窗手動匯入（核對 sha256） | | |
| 分辨 SSD 與機械硬碟 | `/sys/block/*/queue/rotational` | `diskutil info` 的 SolidState | `Get-PhysicalDisk` 的 MediaType |
| Strata 引擎 | 有（AI 395） | 沒有 | 沒有 |
| Basalt 引擎 | RTX 50系列、DGX Spark；RTX 40系列用社群版（實驗性質） | 沒有 | RTX 50系列、RTX Spark筆電 |
| Magnitude 引擎（實驗性質） | x64、arm64，glibc 2.35以上 | macOS 15以上 | x64、arm64 |
| MLX 引擎 | 沒有 | 蘋果晶片、macOS 14以上 | 沒有 |
| 記憶體架構 | 三種都有 | 統一記憶體（GPU 上限照 Metal，預設 2/3～3/4） | AI 395＝切兩塊；獨立顯示卡＝獨立顯存 |
| 登記既有服務成欄位 | 可以 | 不行（只有 xConsole 自己建的） | 不行 |

代理自己看管的行為照 systemd 那份服務檔：異常結束 10 秒後重開、一分鐘內掛五次就停在「失敗」、「啟用」＝代理啟動時帶起來；
狀態存在 `~/.xconsole/units.json`，代理重開時照 PID 與程式名稱認回還在跑的模型，不會再帶起第二份去搶同一個埠。
預編譯版下載後核對sha256，對不上就不裝；解壓縮時任何檔案會落到資料夾外面就整個拒絕。

**推理引擎的固定版本**：下載預編譯版的機器（macOS、Windows、DGX Spark、一般PC的Linux＋NVIDIA）裝的llama.cpp與stable-diffusion.cpp不是官方當下的最新版，而是`agent/engines.json`寫死的那一版
（每一種的檔名、大小、sha256）。官方改檔名、換CUDA小版本、拿掉某個平台，都不會讓「一鍵安裝」失敗。
- 取清單：先取GitHub上main的`agent/engines.json`（改動一律經過PR與CI），取不到用代理旁邊隨附的那份；兩邊都沒有才照舊問官方最新版。
- 順序：這台最快的在前，拿不到就往下退。Windows NVIDIA（驅動580以上）＝CUDA 13 → CUDA 12 → Vulkan → CPU；舊驅動從CUDA 12起；AMD／Intel＝Vulkan → CPU。每一種先看固定版本，沒有才看官方最新版。
- 下載來源：先下載xConsole正式版裡的備份（`engines-<引擎>-<版本>`預先發行版，原檔未修改），不在、連不上或sha256對不上就改下載官方原檔。
- 一般PC（x64）的Linux＋NVIDIA：驅動580以上、顯示卡架構7.5以上用CUDA 13；較舊的卡或驅動（525以上、架構5.0到8.9）用CUDA 12；glibc要2.38以上（Ubuntu 24.04起），Ubuntu 22.04照舊在這台編譯。兩版都裝好後實算一次，不過就改成在這台編譯。這條路還沒有在實機跑過。
- Windows on ARM一律裝ARM版，不會拿x64版用模擬的方式跑。
- ARM版Linux的官方CUDA版只用在實測過的顯示卡架構（`LINUX_CUDA_CAPS`，目前只有DGX Spark的sm_121，驅動580以上、glibc 2.38以上）。官方檔沒編進去的架構（例：Jetson AGX Thor的sm_110）照樣列得出顯示卡、載得進模型，第一次運算才中止，所以裝好後會用一個現場產生的迷你模型在顯示卡上實際算一次。下載、核對、試算任何一步不過，同一個工作自動改成在這台編譯，原因寫在安裝視窗與記錄裡；只有使用者自己按暫停不會改。DGX Spark實測b13067（Gemma 4 26B Q8_0）：生成47.4～48.6 tok/s、讀提示1,866～1,908 tok/s；同一台原本就有的自己編版本（不同版的llama.cpp）是46.0～47.0與1,964～1,998。
- 要多開一種架構：先在那種機器上跑過官方版（答案對、層在顯示卡上、速度不比自己編的明顯慢），再加進`LINUX_CUDA_CAPS`。
- Linux在這台編譯時同樣用固定的那一版（標籤的commit也要對得上），否則用官方最新版。
- CI（`.github/workflows/engines.yml`，在自建runner跑）：清單一改進main就把每個檔備份到xConsole的正式版；每天檢查備份齊不齊、官方最新版還認不認得出每一種，官方改了檔名會先在這裡變紅；每週一挑官方最新一版每一種都齊的，推一個分支並開issue，由人開PR、三平台安裝驗收過了才合併。
- 官方不再出的平台（目前是Intel Mac的llama.cpp，最後一版b13171）：檢查不要求新版有；換版時沿用清單裡最後那一份，跟新版放進同一包備份，所以Intel Mac照樣裝得到，只是引擎停在那一版。名單在`scripts/engines_pin.py`的`DROPPED`。
- 手動：`python3 scripts/engines_pin.py bump|mirror|check`。

### 單機模式（內部用：從這台 Mac 經 SSH 部署）

```bash
bash deploy_standalone.sh 20      # 代理＋主控台都裝在 .20，它只管自己
```

### 加一台機器、設定機器與欄位（全部在網頁上）

管理者不用 SSH、不用改 JSON。設定 → 機器按「加一台機器」：

| 步驟 | 在哪裡 | 做什麼 |
|---|---|---|
| 1. 產生安裝指令 | 設定 → 機器 →「加一台機器」 | 填名稱、群組、主控台位址（那台連得到的 IP:埠），按「產生安裝指令」。加入碼 30 分鐘、只能用一次 |
| 2. 在那台貼上執行 | 那台機器的終端機（一般帳號，不要 root） | `curl --pinnedpubkey … \| bash`：釘住主控台憑證的公鑰下載代理、建使用者服務並開機自啟、開 linger、把代理的權杖與憑證送回主控台 |
| 3. 自動出現 | 同一個視窗 | 主控台用那張憑證與權杖實際連一次，成功就由主控台連這台（伺服器）。連不進去（工作站常見：防火牆擋連入、IP 會換）就改由那台主動連回主控台的通道埠 9402：安裝腳本寫下通道位址與通道憑證，代理每 25 秒以長輪詢拿指令，機器清單的位址欄顯示「由這台連回」。這種機器不必開 9401 埠。通道用自己的憑證，換管理網頁的憑證不會讓工作站斷線；換通道憑證、對外網址（帶回家的筆電用）與代理伺服器都在「設定 → HTTPS 與憑證 → 工作站連回通道」 |
| 4. 這台的設定 | 設定 › 機器，或模型 › 角色欄位右上「這台的設定」 | 記憶體架構（附偵測建議）、兩種底線、存放區（列出各顆碟、標出機械硬碟）、llama-server、Agent 開關、備註；名稱、群組、位址也在這裡改 |
| 5. 新增欄位（選用） | 模型 › 角色欄位右上 | 一台跑好幾個模型時才需要：空欄位，或登記這台已經在跑的 systemd 使用者服務。只跑一顆的話，在「執行模型」按「啟動模型」會自動建一格 |
| 6. 放入模型 | 模型 | 下載或匯入，再到「執行模型」選好按「啟動模型」 |

新機器的機器頁上方會有這幾步的順序軸，全部完成就收起來。移除機器只是不再納管，不動那台機器上的東西。
代理重裝或換 IP 時，產碼時選「這是哪一台重新安裝」才會更新原本那筆；沒選一律新增，不會自動覆寫（防搶機器）。

**情境**也在網頁上管理（機器頁「管理情境」）：只開放上下文長度、並行數、自動縮輸出上限三項，其他引擎參數一律不開放（可能帶檔案路徑）。

**編譯 llama.cpp**（這台的設定／順序軸；DGX Spark先試官方預編譯版，不行才走這裡）：檢查 git、cmake、編譯器，缺的列出 `sudo apt install …` 請 IT 裝；自動選 CUDA／ROCm／CPU（CUDA 不認得新卡時退到它支援的最高架構）；下載官方最新正式版，編譯前核對 commit；依可用系統記憶體決定並行數，不夠就不編；背景編譯、看得到進度、可取消。.103 實測 b11870 CUDA 版約 6 分鐘。

**安全邊界**：
- **欄位只收白名單**：只收角色、等級、能力、埠、預估記憶體、關鍵、備註；記錄檔與設定檔的路徑不能從網頁改（改得到就能經「記錄」讀任意檔案）。
- **存放區**：不准系統目錄、隱藏資料夾、家目錄本身。
- **llama-server**：檔名必須是 `llama-server`，而且 `--version` 要跑得起來。

`deploy_agent.sh`、`deploy_console.sh`、`registries/*.json` 仍保留給首次安裝與災難救援。

### 換模型的方法（任何模型都照這四步）

xConsole 管五種引擎：**Strata 跑它認得的15個模型家族**（Qwen3.8-Flash-Next 各版本、Qwen4、Muse-Glimmer、Inkling、NemoChonk、Hy4.1、Ling、DeepSeek-V4.1…），
**Basalt 只跑 `.basalt` 檔**（新一代 NVIDIA 顯示卡上最快，見下方），**MLX 只跑 MLX 格式的模型**（蘋果晶片的 Mac），**其他模型（Gemma、gpt-oss、Llama…）一律走 llama.cpp**，
想比較時可以換成 **Magnitude**（實驗性質）跑同一個 GGUF 檔，不必重新下載。
在畫面上是同一個「換模型」；「執行模型」最上面一列切換引擎，只列這台跑得起來的模型，並記住上次用的引擎與模型。

| 步驟 | 做法 |
|---|---|
| 1. 放哪裡 | GGUF 一律放存放區 `~/models/gguf/<資料夾>/<模型>.gguf`（「這台的設定」可以改到別顆碟）。一顆模型一個資料夾；分片放同一個資料夾；看圖模型把 `mmproj*.gguf` 放同資料夾。同一個資料夾放多個量化，各自算一顆 |
| 2. 怎麼放進來 | 頂列的「模型」（多台時先在頂列右側選好機器）→「搜尋 Hugging Face」→ 用關鍵字找或貼名稱（例 `unsloth/gemma-4-E4B-it-GGUF`）→ 選量化 → 下載。代理在背景下載、可取消、中斷了再按一次會接續；下載前先檢查磁碟。已經有檔案就按右上「匯入本機 GGUF」，或照「手動放入」的目錄結構與指令，自己把檔案複製進存放區，重新整理就會掃到 |
| 3. 怎麼選 | 模型清單上按「執行」帶到「執行模型」、選好那顆按「啟動模型」；一台有好幾格時，在「執行模型」上方選放哪一格，或到「角色欄位」用欄位卡的「換模型」。清單同時列 Strata 與 GGUF；GGUF 的記憶體需求直接讀檔頭算（權重＋上下文的 KV，KV 照每層 KV 頭數算，滑動視窗層只算視窗內），放不下的標出來，套用前還會再做一次准入試算 |
| 4. 怎麼切 | 同一個欄位、同一個埠。跨引擎時舊引擎停掉並取消開機自啟、新引擎接手同一個埠並設成開機自啟，IDE 的網址不用改；金鑰、輸出上限、自己取的模型名稱跟著欄位走。用新設定實際打 `/v1/models`，打不通就整組換回原本的引擎與模型 |

換完會自動帶到「API 串接」頁，提示 IDE 要改成哪個模型名稱，按「實測一次」確認。

模型頁會把中國來源的模型（Qwen、DeepSeek、GLM、Kimi…）標上紅底「中國來源」標籤（游標停上去寫明政府案不得使用）。推薦清單、模型庫、Hugging Face 搜尋、正在執行的欄位、畫圖與影片、第三方 API、群組總覽與群組設定，凡是出現模型名稱的地方都是同一個標籤。這是給一般人用的軟體：只標示、不擋，要不要用由使用者決定；交付政府案的機器依規定不裝。

**llama.cpp 欄位怎麼跑起來：** 代理為欄位寫一份 `~/.xconsole/engines/<欄位>-llama.json`（0600）與 systemd 服務
`xc-<欄位>-llama.service`，服務的進入點是 `xconsole_agent.py --launch-llama <設定檔>`，讀設定後 exec 成 llama-server。
llama-server 自動挑家目錄下版本最新、有 GPU 後端的那支（`machine.llama_server` 可指定）。固定帶 `--jinja`、`--no-mmap`
（統一記憶體機開 mmap 會多一份頁快取，系統記憶體那塊先爆）；金鑰用 `--api-key-file` 交給它，不放在指令列。
機器需要額外參數或環境變數就寫在登錄檔 `machine.llama_args`、`machine.llama_env`。

**Strata 的模型**在網頁上裝：「執行模型」選 Strata 按「安裝其他模型或更新」，先選家族再選大小（每種都標下載量與要多少記憶體），
或在「用自己的檔案」挑這台已經有的 `.gguf`／`.strata` 檔，由 Strata 自己的 `strata.py scan` 辨認家族與缺的配件，檔案留在原處。
背後跑的是 Strata 的 `setup.sh --family <名稱> --model <大小>`，每顆產生一份 `strata-<名稱>.json`；清單認這份設定檔加上它指到的模型檔。
有新版時同一個視窗按「更新Strata」：模型與設定不變、模型檔不重新下載，新版起不來就換回舊版，其他裝好的模型一起帶過去。
固定版本在 `agent/engines.json` 的 `strata`：外層那一版給已出貨、只認得 Qwen3.8-Flash-Next 家族的代理，`next` 是新代理用的版本。
執行頁可以改 Strata 的上下文長度與區網存取（關掉就只聽 127.0.0.1，重新開放時沒有金鑰會自動配一把）。
換 Strata 模型換的是**一整份設定**，不是 `--pack`／`--native` 兩個路徑：以 `strata-<名稱>.json` 為底，
只覆寫跟機器有關的 `exe`、`lib_dirs`、`port`、`parallel`、`host`，以及跟著欄位走的 `api_key`、`max_tokens`。

**Basalt 引擎**在「推理引擎」按「Basalt」安裝：先檢查顯示卡世代、驅動與系統版本，不能用就說原因與替代做法；能用就下載固定版本的程式、
NVIDIA cuBLAS 與 Python 環境（每個檔都核對 SHA-256），再跑引擎自己的 `doctor`，沒過不算裝好。程式與模型放在存放區旁邊的 `basalt/`。
模型從同一個視窗下載，續傳與核對走跟 GGUF 同一條路。欄位設定是 `~/.xconsole/engines/<欄位>-basalt.json`（0600），每次啟動轉成引擎自己的格式；
金鑰用 `--api-key-file` 給。權重加上下文放不進顯示卡時，MoE 模型把放不下的專家改放系統記憶體，其他模型會擋下來並說上下文要縮到多少。
開放給區網一定有金鑰（引擎本身也這樣要求）。換不起來會整組換回原本的引擎與模型。

**Magnitude 與 MLX 引擎**在「推理引擎」按各自的鈕安裝。這兩套引擎本身不收金鑰檔，MLX 甚至沒有金鑰功能，所以不讓它們直接對外：
引擎只聽 `127.0.0.1` 的隨機埠，欄位的埠由代理自己的程式（閘口）接，核對金鑰、只放行對話用的路徑、不收網址形式的圖片與檔案（包在工具輸出或文件裡的也一樣），再轉給引擎。
欄位沒有金鑰時閘口只收這台自己的連線；要開放給區網一定要有金鑰。

| | Magnitude | MLX |
|---|---|---|
| 模型 | 存放區裡現有的 GGUF，只列引擎認得的架構；不複製、不改動原檔 | Hugging Face 的 MLX 資料夾，放在存放區旁邊的 `mlx/models/`；清單以外的貼名稱先檢查再下載 |
| 來源 | `magnitudedev/magnitude` 官方發行檔（Apache-2.0），只裝推理服務，不裝它的桌面版與命令列工具 | PyPI 的 `mlx-lm`（MIT）與相依套件，每個 wheel 都釘版本與 SHA-256 |
| API 格式 | OpenAI、Anthropic、Responses | OpenAI |
| 看圖 | 可以（要有 mmproj） | 不行，要看圖請用 llama.cpp |
| 對外連線 | 引擎預設會自己連外查模型資料，啟動時把它的對外連線導到連不到的位址 | 離線模式啟動，不執行模型附帶的程式 |
| 第一次啟動 | 要替顯示卡編譯與量速度，可能 5 分鐘以上，另外多用約 4 GiB 記憶體 | 幾秒 |

固定版本在 `agent/engines.json` 的 `strata.more`：已出貨的代理看到不認得的最上層種類會整份拒絕，放在這裡它們會略過。
換版用 `python3 scripts/engines_pin.py`；`requirements-mlx.txt` 只給 CI 掃弱點用，不拿來安裝。

安全上，換模型與刪除只接受掃描清單內的模型，下載只接受 Hugging Face 檔案清單內的檔名；Hugging Face 權杖只在下載期間放在記憶體，不寫任何紀錄。

### 推薦模型（依這台的記憶體與頻寬，先算好再下載）

先讀懂這台，再告訴管理者「哪些模型能跑、放在哪、多快、該下載哪個量化」，點一下下載，再到「執行模型」啟動。

| 在哪 | 看到什麼 |
|---|---|
| 工作台 | 要人處理的事排最上面；「讓這台跑起來」三步（裝推理引擎 → 下載模型 → 啟動模型）一列寫出做到第幾步、下一步按哪裡，全部完成就收起來。下面是執行中的模型與這台的硬體卡。一鍵安裝的進度從通知「推理引擎安裝中」按「看進度」 |
| 模型 › 推薦模型 | 硬體卡（「流暢執行 XB 以內的模型」＋分層長條＋晶片、處理器、記憶體、頻寬、存放區）與完整推薦清單；可依用途篩選，預設藏起放不下的。每列可換量化，等級、放在哪、速度跟著變 |
| 模型 › 推薦模型 › 管理推薦清單 | 增改刪、調順序、從 Hugging Face 重新讀取；每天自動從 GitHub 取回最新推薦清單（只多出新模型，改過、移除過的照舊），可立即檢查、關閉自動更新，或匯入清單檔。中國來源的模型照樣可以加，畫面上標紅底「中國來源」 |
| 這台的設定 | 記憶體頻寬、系統記憶體頻寬（推薦估速度用；空白＝規格書標稱值） |

**數字怎麼來（全部在 `console/recommend.py`，畫面不自己算）：**
- 推薦清單只存人寫的欄位（名稱、用途、說明、標籤、來源）；各量化大小、架構、KV、MoE 比例、授權與發布月份，
  都由代理用 HTTP Range 只抓 Hugging Face 的檔頭讀出來（`hf_profile`，一顆約 5 秒，不下載權重）。
  隨附的預設清單由 `scripts/build_catalog.py` 走同一段程式產生，含中國來源的熱門模型，只標示不遮蔽。
- **每個 token 讀多少權重**：讀 GGUF 的張量清單，相鄰 offset 相減得每個張量的大小（不必認得每種量化格式）；
  MoE 的專家張量只算被選中的比例，`token_embd`（有獨立輸出層時）與 Gemma E 系列的 `per_layer_token_embd` 是查表、不算。
  實測：gpt-oss-20b 約 20%、Gemma 4 26B-A4B 約 21%、Gemma 4 E4B 約 61%、稠密 31B 100%。
- **速度** ≈ 記憶體頻寬 × 60% ÷ 每個 token 讀的位元組，再加每層 0.1 ms 固定開銷（稀疏 MoE 光算頻寬會高估）。
  多張卡依層切、輪流算，照單張卡的頻寬算。畫面上寫明是估算、以 API 串接的實測為準。頻寬認不出就不給速度，不硬掰。
- **等級**：放得下且 ≥ 10 tok/s 是「流暢」；放得下但太慢、或要把專家搬到系統記憶體是「能跑」；其餘「放不下」。
  用整台容量（扣底線）算，不是現在剩多少；真正換上時准入照當下剩餘量再擋一次。
- **挑量化**：4～6 位元裡流暢的挑最高、同位元偏好 K 系列；repo 沒有 4～6 位元才挑 8 位元；都不流暢就退到 4 位元最小的。
- **自動分層（只有獨立顯示卡）**：MoE 放不下顯示卡時，從第一層起把專家搬到系統記憶體（llama.cpp `--n-cpu-moe`），
  搬到放得下為止。推薦畫面與實際換模型用同一條公式（`test_recommend.py` 對照兩邊算出的層數）。
  統一記憶體機只有一個池，搬了沒用，不做。

### 畫圖與影片（stable-diffusion.cpp）

下載與管理放在**模型 › 畫圖與影片模型**，產生放在頂層的**畫圖**與**影片**兩頁（表單只列那一類的模型）。
分頁上方有自己的三步順序軸：

| 步驟 | 在哪 | 做什麼 |
|---|---|---|
| 1. 安裝畫圖引擎 | 畫圖與影片 › 第一步「一鍵安裝」 | 跟安裝 llama.cpp 同一套：Linux 依顯示卡選 CUDA／ROCm，下載 stable-diffusion.cpp 最新正式版（`master-<編號>-<commit>`）連同子模組，在這台編出 `sd-cli`；macOS（Apple Silicon）與 Windows x64 下載官方預編譯版（CPU／CUDA 12／Vulkan），核對官方公布的 sha256。進度與記錄看得到、可取消。兩種引擎共用一把鎖，同時只裝一個 |
| 2. 下載一顆模型 | 畫圖與影片 › 推薦模型 | 每顆＝主體＋文字編碼器＋VAE（影片再加音訊 VAE、嵌入連接器），一鍵全部下載；別顆已經有的共用檔（例 FLUX 系列同一份 t5xxl）不重複下載。依這台記憶體建議量化，標「流暢／能跑／放不下」與放在哪 |
| 3. 產生 | 畫圖與影片 › 產生圖片與影片 | 左邊填提示詞、畫幅（方形、直式 3:4／9:16、橫式 4:3／16:9）、張數（畫圖一次 1～20 張，sd-cli 的 `-b`）、步數、引導強度、種子、權重放哪裡；可以放一張參考圖（畫圖＝在上面重繪，`-i`＋`--strength`；影片＝當第一格畫面接著往下演，LTX 的 I2V），只收 PNG／JPEG／WebP、4 MB 內。右邊看進度與結果，每個階段（讀模型、產生、解碼）各花幾秒，多張的點縮圖切換，影片可以拖進度條、滑過縮圖就預覽；最近 30 件在區塊內捲動，自己放進作品資料夾的圖和影片也會出現，可下載、帶入同樣設定（含參考圖）、刪除 |

| 在哪 | 看到什麼 |
|---|---|
| 推薦模型 › 管理清單 | 增改刪、調順序、從 Hugging Face 重新讀取。每顆寫明每個元件是哪個 repo 的哪個檔，或寫「檔名開頭」讓機器挑量化（其他元件跟著主體的位元數） |
| 已下載 | 每顆的大小、能不能用（缺哪個檔）、實測，刪除時只刪這顆獨用的檔 |
| 從 Hugging Face 下載 › 手動組一顆不在清單上的 | 不在清單上的模型在這裡自己組，畫面上標「手動組」；中國來源照樣可以用，另標紅底「中國來源」 |
| 這台的設定 | 指定用哪支 `sd-cli`（預設挑版本最新的）；畫圖模型放在存放區同一層的 `sd/` 資料夾 |

**數字怎麼來（`console/recommend.py` 與代理 `sd_admit`，畫面不自己算）：**
- **要多少記憶體** ＝ 所有權重 ＋ 1 GiB ＋ 每百萬像素 2 GiB（影片每一格 0.3 GiB）。產過一次後改用實測的最高用量（取比估算大的那個）。
- **等級**：整台容量放得下全部是「流暢」；獨立顯示卡放不下全部、但最大一個檔加計算緩衝放得下，權重放系統記憶體輪流搬進卡算，是「能跑」；
  其餘「放不下」。`sd-cli` 只用一張卡，獨立顯示卡機取最大那張。
- **挑量化**：流暢的裡面取 4～8 位元最高（擴散模型低於 4 位元畫質掉很多，Q8 與原始幾乎一樣）；都不流暢取能跑的最小一個。
- **速度不估算**：擴散模型吃算力不吃頻寬，用頻寬推會錯。產過一次之後顯示這台的實測（尺寸、步數、秒數、最高用量）。
- **准入（每次產之前）**：照三種記憶體架構、用「當下」剩多少試算，不夠就擋；放行時把可用額度交給 `sd-cli --max-vram`，它自己分配也不會越線。
  產的時候**看門狗**每秒看一次系統記憶體，跌破底線就中止並講原因（統一記憶體吃爆會把整台拖死）。
- **中國來源**：照樣列、照樣可以下載，只在畫面上標紅底「中國來源」，而且**文字編碼器與 VAE 也算**——FLUX.2 klein 用 Qwen3、Krea2 用 Wan 的 VAE，主體再乾淨也要標（政府案判準是「會不會在客戶機器上執行」）。

隨附清單（`scripts/build_sd_catalog.py` 產生，`console/sd_catalog_default.json`）：FLUX.1 schnell、Chroma1 HD、Stable Diffusion 3.5 Medium、
Stable Diffusion 1.5、LTX-2.3 影片（蒸餾版，文字編碼器是 Google Gemma 3 12B）。

實測（.27 AI 395，網頁編譯的 sd-cli master-1030／ROCm）：FLUX.1 schnell Q8_0 1024×1024 四步 53 秒，試算 20.1 GiB、實測最高 20.9 GiB；
LTX-2.3 蒸餾 Q2_K 512×320、17 格、八步 48 秒（webm，含聲音），試算 19.9 GiB、實測最高 19.3 GiB。

### 手機與Telegram

- 手機頁是獨立的輕量頁`console/static/phone.html`，直接連主控台（同一個網路、單位的VPN，或管理者填的對外網址），我們不提供轉送伺服器。QR碼由`console/qr.py`自己產生。
- 配對與應用層加密在`console/phone.py`：QR碼網址的`#`後面帶一次性配對碼與主控台公鑰的指紋，P-256交換金鑰、AES-256-GCM加密、序號擋重送。手機與主控台兩邊的格式要一致，改一邊就要改`phone.js`與`test_phone.py`。
- 手機與Telegram能做的事都在`console/remote.py`的白名單，以配對那個帳號的權限判斷；新增功能要加進這裡，不要另外開路由。
- Telegram在`console/telegrambot.py`，長輪詢`api.telegram.org`，跟定時任務的推送管道共用同一筆設定。環境變數`XCONSOLE_TELEGRAM_TEST`只收`http://127.0.0.1:埠`，給測試的假伺服器用。

### 語音（逐字稿、念文字、複製聲音、分離與去雜音）

全部在這台電腦上做，只有CPU也能跑；執行環境是獨立的Python虛擬環境，不需要PyTorch，裝好約0.4 GiB。模型以元件為單位安裝，沒裝的功能在頁籤裡就有安裝按鈕。

- 執行端`console/voice_runner.py`與套件清單`console/voice_requirements.json`（每個輪檔都有sha256）由主控台帶給代理；代理只收雜湊等於`VOICE_REQ_SHA`的清單。改了清單要同時改代理的常數，兩邊版本不同時畫面會請管理者更新代理。
- 元件、授權、下載來源、固定的revision與sha256都在`agent/xconsole_agent.py`的`VOICE_PARTS`；全部是非中國來源、可商用。Supertonic 3的OpenRAIL-M另外規定不得冒充他人、要標明是機器產生。
- 工作放在代理狀態資料夾的`voice/`，模型放在模型存放區旁的`voice/`。長的（逐字稿、分離、去雜音）與短的（念文字、複製）各排一隊，同時最多各做一件。
- sherpa-onnx的輪檔內含espeak-ng（GPL-3.0）：在獨立程序裡執行，安裝時由客戶的機器從PyPI下載，不隨xConsole散布。
- macOS的套件從Apple晶片14、Intel 13開始支援；更舊的版本畫面會說明要先更新。

**參考影片與聲音、快速有聲影片：**標「影片聲音參考」的模型可以放最多 9 張圖、3 段影片、3 段聲音（合計 12 個，影片與聲音各取前 15 秒），
代理先用 FFmpeg 轉成引擎讀得懂的 AVI（MJPEG＋PCM）與 WAV。標「快速」的模型 4 步出片。

**自己加的模型：**「畫圖與影片模型 › 用這台的檔組一顆」挑這台已經有的主體、文字編碼器、VAE，存成一顆（`POST /api/node/{n}/sd/custom`）；
主體只收 GGUF 與 safetensors（看檔頭），只能選這台存放區裡列得出來的檔；拿掉時檔案預設留著。

**權重放哪裡：**自動／只用獨立顯示卡／文字編碼器放系統記憶體／全部放系統記憶體，後兩種對應 sd-cli 的 `--params-backend te=cpu` 與 `--offload-to-cpu`；
自動時，獨立顯示卡放不下全部就先把文字編碼器搬出去，再不夠才全部輪流搬。統一記憶體的機器沒有這個選項。

### 對外的畫圖與影片API（OpenAI 相容，`console/studioapi.py`）

走加密入口的同一個網址與個人金鑰。預設關閉，兩道開關都要開：管理員在畫圖、影片頁按「開放程式使用」，金鑰勾「可以用畫圖與影片」。

| 路徑 | 做什麼 |
|---|---|
| `POST /v1/images/generations` | 產圖，產好才回，圖片以 `b64_json` 放在回應裡；一次最多 10 張 |
| `POST /v1/images/edits` | 附 1～4 張圖照提示詞改（JSON 或 multipart） |
| `POST /v1/videos` | 建立影片工作，回 `video_…` 編號；`GET /v1/videos` 列自己的 |
| `GET /v1/videos/{id}`、`…/content`、`POST …/cancel`、`DELETE …` | 查進度、下載 MP4（支援 Range）、取消、刪除 |

- 每台一條隊，前一件（不管網頁還是程式送的）產完才送下一件。每把金鑰最多 4 件在排、全部最多 40 件；圖片連排隊最多等 15 分鐘，一件最多產 2 小時。
- 本文最大 20 MB、一張圖最大 4 MB；圖片只收直接放在請求裡的，不收網址。影片每把金鑰留 20 件、7 天。
- 工作只有建立它的那把金鑰看得到，別把金鑰一律 404。每次使用寫稽核，只記種類、機器、模型與結果，不記提示詞。

### 仿拍影片（`console/remake.py`，入口「創作 › 仿拍影片」）

給一段有權使用的參考影片，照它的分鏡拍自己的主題。六步：讀影片 → 寫主題 → 改分鏡表 → 首格圖 → 拍每個鏡頭 → 接起來。

- **參考影片**：上傳（MP4、MOV、WebM、AVI，300 MB、3 分鐘內），或貼 https 的直接檔案網址。回網頁的網址不收，不解析影音網站；
  網址走主控台共用的防 SSRF 下載。兩種都要先勾「我有權使用這段影片」。
- **只學鏡頭結構**：代理用 FFmpeg 切鏡頭、取關鍵格，看得懂圖的模型寫下運鏡、構圖、節奏、光線的文字，寫完就刪掉參考影片與關鍵格。
  之後產圖、產影片只用使用者的主題，原片的畫面、聲音、人臉都不會送進去。
- **每做完一小步就存檔**：暫停、主控台重開、某一鏡失敗都能「接著做」；可以只改某一鏡、只重做那張圖或那段影片、跳過某一鏡。
- 專案照帳號隔離、AES-256-GCM 加密存放，每人最多 20 個，同時最多 3 個人在跑。看圖、寫分鏡用的是這台主控台上正在執行的模型，分鏡也可以自己寫。
- **影片工具**：跟對口型同一份來源（imageio-ffmpeg 0.6.0 套件裡的 FFmpeg 執行檔，固定版本與 sha256），管理員在影片頁按一下安裝，約 20～30 MB；
  系統路徑裡已經有 FFmpeg 就直接用。

### 內建ComfyUI（離線套件，依顯示卡分版）

畫圖、生成影片頁右上切到「ComfyUI」。第一步先找已經裝好的ComfyUI（本機與納管機器的8188、8000、8189埠），找到就直接接上；
沒有的話挑一種裝法：到ComfyUI官網自己裝，或按「一鍵安裝內建ComfyUI」。內建版是選配，管理員可以勾「不提供一鍵安裝的內建ComfyUI」整個收起來。

自己裝的ComfyUI跟內建版有一樣的整合：「打開ComfyUI」、下載練習用的模型到它的`checkpoints`、
讓它看得到xConsole下載的畫圖模型（管理員同意後在它的`extra_model_paths.yaml`最後加一段，原檔先備份、按「停止共用」拿掉；
桌面版改它設定資料夾的`extra_models_config.yaml`）。接上本機或納管機器上的ComfyUI時，系統問它的`/internal/folder_paths`自動設好資料夾。

內建版把ComfyUI、Python、PyTorch與所有相依套件包成一份離線套件，
不在那台另外抓任何套件；下載在背景跑、可接續可取消，沒有網路的機器把整組檔放進同一個資料夾從資料夾裝。

| 版本 | 給誰 |
|---|---|
| `windows-x64-nvidia`、`linux-x64-nvidia`、`linux-arm64-nvidia` | NVIDIA，CUDA 13（驅動580以上、RTX 20系列以後；DGX Spark用arm64） |
| `windows-x64-nvidia-cu126`、`linux-x64-nvidia-cu126` | NVIDIA較舊的卡（Pascal）或驅動560～579 |
| `linux-x64-amd` | AMD，ROCm 7.2 |
| `windows-x64-intel`、`linux-x64-intel` | Intel Arc與Core Ultra內建顯示卡（XPU） |
| `windows-x64-cpu`、`linux-x64-cpu`、`linux-arm64-cpu` | 沒有能加速的顯示卡，也是Windows上的AMD與Jetson Orin的建議版本 |
| `macos-arm64` | Apple晶片（Metal） |

- **版本與來源固定**：`scripts/comfy_bundle.json`固定ComfyUI與GGUF自訂節點的commit、Python（python-build-standalone）的檔案雜湊、
  torch／torchvision／torchaudio三件的版本與索引。`.github/workflows/comfyui.yml`在.50用uv依目標平台挑預先編好的套件建置
  （`scripts/comfy_bundle.py build <版本>`），切成1900 MiB以內的分割檔附到`engines-comfyui-<ComfyUI版本>-t<PyTorch版本>`預先發行版，
  最後產生套件說明檔`xconsole-comfyui-manifest.json`；它的sha256寫進`agent/engines.json`的`comfyui`段，代理只裝跟這份一致的套件。
- **在機器上**：放在模型存放區同一層的`comfyui/`，程式（`app/<雜湊>`）與資料（`data/`：models、input、output）分開，換版只換程式。
  ComfyUI只聽`127.0.0.1`、以`--offline`啟動；主控台在同一台直接連，在別台經那台代理的`/comfyui/`轉送（代理權杖＋HTTPS，含WebSocket）。
  xConsole下載的畫圖模型（`sd/`）也列進ComfyUI的模型選單。
- **授權**：ComfyUI是GPL-3.0，預先發行版的說明寫明授權與原始碼位置，套件保留原授權檔；xConsole不修改ComfyUI。
- **上課用**：每位學生在自己的電腦用內建ComfyUI。老師在主控台的「全班一起裝」選群組（一間教室），一次安裝（每台依自己的顯示卡挑版本）、
  下載練習用的模型（Stable Diffusion 1.5，ComfyUI預設工作流與內建範本用的就是它）、啟動或停止。先按「先把套件下載到主控台」，
  並在群組的下載來源勾「內部鏡像」，套件只由主控台從GitHub下載一次，教室的機器改跟主控台拿（`console/mirror.py`，兩邊都核對雜湊）。
  學生在自己電腦的xConsole看到「打開ComfyUI」，直接在ComfyUI拉節點、用內建範本；被學校納管的電腦只能看狀態與記錄，安裝與啟動由老師做。
- 測試：`agent/test_comfy_bundle.py`（假套件走完安裝、轉送、WebSocket、換版、解除安裝；挑版本、解壓縮擋路徑跳脫；入門模型、使用者通道、內部鏡像與退回GitHub）、
  `console/test_mirror.py`的第四段（主控台鏡像的核對、佇列、擋檔名與版本、刪除）。

### 網頁對話、助理、執行設定、匯入與搜尋

| 功能 | 在哪 | 做法 |
|---|---|---|
| 網頁對話 | 對話 | 選一個正在跑的本機模型或第三方 API 直接聊，一個字一個字串流出來；看圖模型可以附圖。按「附件」可以附 PDF、Word、Excel、PowerPoint、OpenDocument、EPUB、RTF、電子郵件、純文字與程式碼（一則最多 5 個、每個 15 MB；帶多少跟著模型的上下文走，截斷時標出截到哪）：主控台在獨立行程裡抽出文字（限時 30 秒、Linux 限 2 GB 記憶體、擋壓縮炸彈），放在問題前面標明是附件；舊版 .doc／.xls／.ppt 與掃描型 PDF 會講清楚怎麼處理。主控台經代理轉給模型服務，**金鑰留在代理那邊不給瀏覽器**。速度顯示 llama-server 自己量的 `predicted_per_second`（實測）。對話加密存在主控台，問題送出時與回答產生中都會存，關掉分頁也在；稽核只記用了哪個欄位、幾則訊息 |
| 知識庫 | 對話 › 知識庫，或對話、Agent 輸入框下面的「知識庫」 | 放進檔案（30 MB 內）就抽字、切段（每段約 500 字、重疊 80 字），馬上能用文字比對查；這台有嵌入模型在跑時在背景補上向量，查的時候兩邊名次合併（RRF）。沒有嵌入模型照樣能用，畫面講明差別；管理者可以一鍵準備（固定版本與 sha256，啟動前照樣過准入）。全文索引只建在記憶體，檔案文字、名稱與向量都是 AES-256-GCM 密文。**出處由程式核對**：模型標的編號對不到真的查到的段落就拿掉。看得到的只有自己的與管理者分享到自己群組的；檔案內容一律標明是資料不是指令 |
| 匯入與備份 | 對話 › 左下「匯入與備份」 | 收這裡匯出的 JSON 與其他服務的 `conversations.json`；同一則不重複，檔案裡的工具開關與核准不帶進來。每天備份一次、留 7 天、同樣加密、同樣內容只存一份 |
| 數學式 | 對話、Agent 的回答 | `$…$`、`$$…$$`、`\(…\)`、`\[…\]` 用隨附的 KaTeX 0.19.8（MIT 授權）排版，程式與字型都在 `console/static`（約 0.6 MB），不連外 |
| 搜尋引擎 | 設定 › 第三方 API | 自訂（SearXNG）、Brave、Google（經 Serper）、Bing、DuckDuckGo，勾選並排順序；前一家連不上、額度用完或要求人機驗證就換下一家，不嘗試繞過。預設都不開 |
| 助理 | 對話 › 模型選單的「主控台助理」 | 模型用四個**唯讀**工具查這個主控台管的機器（列機器、這台狀態、推薦模型、已下載的模型），只能查不能動作。最多來回 6 次；同一個工具同樣參數查第二次直接回「已經查過」；最後一輪不給工具逼它作答；小模型產出不合工具格式（llama.cpp 回 500）時改成不帶工具重答 |
| 執行設定 | 執行模型（也可從欄位卡的「執行設定」） | 上下文8K到1M一鍵切換，每個選項先用准入公式試算（`admit(cfg_override=…)`），放不下的反灰並說明原因；思考模式（新版 llama.cpp 用 `--reasoning on/off`，舊版關掉用 `--reasoning-budget 0`，看 `--help` 決定）；區網存取（`--host 0.0.0.0` 或 `127.0.0.1`）。顯示預估速度（跟推薦同一條公式）與載入時間——實際載入過就顯示實測秒數，沒有才依磁碟速度估 |
| 推理引擎下載與離線安裝 | 安裝推理引擎視窗 | 下載官方預編譯版時可以「暫停下載」，斷線、暫停或代理重啟後按「繼續下載」用 HTTP Range 接著下，整個檔核對官方 sha256 才裝，裝好後下載檔清掉。不能連外：展開「改成手動匯入安裝包」，選官方的 .zip／.tar.gz（可貼官方 sha256），分塊送、可以續傳；送齊後核對、解壓縮（落到資料夾外就整個拒絕）、找出包在子資料夾的 llama-server／sd-cli、試跑，裝進 `~/llama.cpp-import-<sha 前八碼>/` |
| 用硬碟執行 | 執行模型 | 記憶體放不下時自動往後排（顯示卡→系統記憶體→硬碟），不必另外勾選；按鈕標「會用到硬碟，很慢」。存放區在機械硬碟上會提醒改放 SSD（機械硬碟慢約十倍）。AI 395 這類 BIOS 切兩塊的機器也可以：GPU 那塊當一張卡，系統那塊只當頁快取（作業系統隨時能丟，不會佔死）；跑的時候看門狗每 3 秒看一次系統記憶體，連續三次低於底線的一半就停掉那個模型，「執行模型」頁寫出原因。用硬碟執行時，放 GPU 的權重是從檔案映射一塊一塊搬進去的，AI 395 實測每秒約 54 MB：載入進度多一段「搬進 GPU」並給剩餘時間，等待上限照搬的量放寬（最多 3 小時），超過才自動換回原設定 |
| 啟動選項與恢復預設 | 執行模型 › 效能與穩定 | 每顆模型各自記住：看圖（`--mmproj`載不載）、同時處理幾個請求（`--parallel`，KV跟著乘）、檔案映射（預設`--no-mmap`）、推測解碼（MTP、n-gram，預設關，只顯示實測速度；草稿檔另外放的用`-md`帶上）。改選項時由`/llama/plan`重算分層。「恢復預設」清掉效能選項、自訂引數與兼容模式 |
| 啟動失敗的處理 | 執行模型最上面 | 代理從記錄判斷原因（引擎太舊、參數不認得、檔案不完整、顯示或系統記憶體不夠、連線埠被占用、驅動、防毒軟體），回代碼與可用的修復；修好後按鈕變「重新載入模型」，沿用同一組設定。沒有模型在用卻還活著的引擎列在執行頁與監測頁，可以結束 |
| 加速方式 | 安裝推理引擎視窗 | 自動、CUDA、Vulkan、只用CPU，存成機器設定`accel`；Intel Mac指定獨立顯示卡時在這台編Metal版 |
| Qwen4對照檔 | 執行模型、已安裝的模型 | 微調版少了共用的第二個分片時標「缺對照檔」，一鍵共用這台已有的同一份（硬連結）或下載 |
| 生不出字的偵測 | 角色欄位、執行模型 | 代理每 5 分鐘請每個跑著的語言模型實際生 1 個 token。連續兩次明確回錯誤，欄位就標「生不出字」並寫出錯誤；逾時、忙線、還在載入都不算（單請求的引擎正在服務長請求時，探測會排隊排到逾時）。重新啟動或換模型後重新判定 |
| 匯入 GGUF | 模型 › 右上「匯入本機 GGUF」 | 瀏覽器分塊送（每塊 32 MB）、可以續傳（代理回報已收到多少）；最後一塊到齊才核對 GGUF 檔頭、改成正式檔名。上傳的本文不是 JSON，另外擋跨站：要登入、要 `application/octet-stream`、要自訂標頭 `X-XConsole-Upload` |
| 搜尋 Hugging Face | 模型 › 搜尋 Hugging Face | 關鍵字找 GGUF（照下載數排），點一下帶進名稱並列出量化；每個量化標這台跑不跑得動、預估 tok/s 與三色分層條，並標「建議」；中國來源標出來 |

### Agent、第三方 API、執行預覽、用硬碟執行、載入進度（API）

前後端的合約真本在 `docs/WORKFLOW.md` 第四、五節；下面是實際的路由與回應。全部要登入，寫入動作都記稽核。

| 路由 | 回應／說明 |
|---|---|
| `POST /api/node/{n}/library/hf` `{repo, token?, match?}` | 代理讀遠端 GGUF 檔頭（`hf_profile`）取結構；每個 `choices[i]` 多 `plan: {level, tok_s, place, need_gib, split:{gpu,ram,disk}, guess, cpu_moe, kv_gib, ctx, bits, load_est_sec}`，整體多 `pick`、`guess`、`capacity`、`mmproj_pick`。讀不到檔頭退回只有檔案清單，用稠密假設估、`guess: true`、另附 `profile_error`。同一個 repo 10 分鐘內不重抓檔頭 |
| `GET /api/node/{n}/library` | 每顆 `gguf[i]` 多 `plan`（同上格式，另加 `load_sec`＝代理記的實測載入秒數，沒有是 `null`）；整體多 `capacity` |
| `GET /api/node/{n}/slot/{s}/progress` | `{state: idle\|loading\|ready\|failed, stage: prepare\|read\|alloc\|warmup\|done, pct, read_gib, total_gib, elapsed_sec, eta_sec, message}`；換模型的請求進行中每秒問一次。載入結束後結果保留 10 分鐘 |
| `POST /api/node/{n}/slot/{s}/model` | 原本的參數之外多收 `allow_disk`（只有 `true` 才算）、`thinking`（auto／on／off）、`lan`（true／false），同一次啟動就套用；回應多 `disk_mode`、`ngl`、`split`、`thinking`、`lan`。AI 395 這類 BIOS 切兩塊的機器也收 `allow_disk`；欄位狀態多 `watchdog`（看門狗停掉時的原因，重新啟動就清掉） |
| `GET /api/node/{n}/apiinfo/{s}` | `run` 多 `split`、`mode`（normal／cpu_moe／disk）、`disk_mode`（現在是不是用硬碟跑）、`disk_allowed`、`disk_needed`、`disk_note` |
| `POST /api/preview` `{html}` → `{url, id, expires_at}` | `GET /preview/<id>` 回原文，標頭 `Content-Security-Policy: sandbox allow-scripts allow-forms allow-modals allow-popups; …`、`X-Frame-Options: SAMEORIGIN`、`Cross-Origin-Embedder-Policy: credentialless`。只有建立者那一個登入看得到，30 分鐘、單筆 2 MB、最多 50 筆 |
| `/api/kb*`、`/api/chats/import`、`/api/chats/backups*`、`/api/chats/prompts` | 知識庫、匯入、每日備份、系統提示詞；欄位見 `docs/WORKFLOW.md` 第五節第 19～22 項 |
| `GET /api/providers` | `{items: [{id, name, base_url, default_model, key_set, ca_set, cn_origin, created, updated}], presets: [{key, name, base_url, default_model, note}]}`，永不回金鑰 |
| `POST /api/providers/save` | `{id?, name, base_url, api_key?, default_model?, ca_pem?, clear_key?, clear_ca?}`；編輯時 `api_key` 空白＝保留、沒帶 `default_model`＝保留 → `{ok, provider}` |
| `POST /api/providers/{id}/delete`、`/models`、`/chat` | `/models` → `{ok, ms, models: [{id, cn_origin}]}`；`/chat` 參數與串流格式同本機對話（`data: …` 逐行原樣轉送、`data: [DONE]`），不串流回 JSON |
| `GET /api/node/{n}/agent/folders` | `{enabled, root, os, folders: [{name, files, updated}]}`；這台沒開 Agent 模式回 403 `{disabled: true}` |
| `POST /api/node/{n}/agent/folders/create` `{name}`、`/agent/fs/list` `{folder, path?}`、`/agent/fs/read` `{folder, path}` | 建資料夾、列檔（`files: [{path, dir, size, mtime, link}]`）、讀檔（唯讀，給右側面板）；寫檔與執行指令只能經任務 |
| `POST /api/agent/tasks` `{node, folder, model, prompt}` | `model` 是 `{kind: "local", slot, node?}` 或 `{kind: "provider", id, model?}`（也收字串 `local:<欄位>`、`provider:<id>[:<模型>]`）；同時只能一個進行中（409） |
| `GET /api/agent/tasks`、`GET /api/agent/tasks/{id}` | 清單不含 log；單筆 `{id, state, plan, files:[{path, action: created\|modified}], log:[{type: text\|tool\|result\|error, ts, …}], pending:{id, command, timeout}, tree, steps, max_steps, summary, error, always}` |
| `POST /api/agent/tasks/{id}/approve` `{allow, always}`、`/stop` | 沒有在等核准時 409 |
| `GET /api/agent/library`、`POST /api/agent/roles/*`、`/teams/*`、`/skills/packs`、`/skills/write` | 專家、團隊、範本與技能包；欄位見`docs/WORKFLOW.md`第五節第23、27項 |
| `POST /api/agent/tasks/{id}/bg` `{bg, act: show\|stop}`、`GET /api/agent/tasks/{id}/export`、`GET /api/agent/export` | 背景指令的輸出與停止、匯出紀錄（只有自己的，機密先遮掉）；見同一節第24、26項 |
| 這台的設定 `POST /api/node/{n}/machine` | 多收 `agent_enabled`（布林；沒帶就不動），`GET` 的 `settings.agent_enabled` 與 `agent: {enabled, root}` |

等級多一級 `disk`（要用硬碟）：放不進快速層、但 KV、計算緩衝與放 GPU 的層放得下，而且不是 BIOS 切兩塊的機器。
速度照 `recommend.DISK_GBS`（硬碟讀取頻寬，MoE 只算被選中的專家）估，`split.disk` 是溢出到硬碟的量。建議下載（`pick`）不會挑 disk 的量化。
代理端換模型時先照一般放法試算，放不下且帶了 `allow_disk` 才改用檔案映射：不加 `--no-mmap`，獨立顯卡 `-ngl` 照放得下的層數，
Apple 用 999，DGX Spark／Jetson 這類非 Apple 的統一記憶體一律 0（CUDA 會把卸載的層複製成不可換頁的記憶體）；准入只算不是檔案映射的部分，底線照守。

Agent 的工作資料夾固定在每台的 `~/xconsole-agent/`，路徑 realpath 後檢查（符號連結指出去也擋），讀 1 MB、寫 2 MB；
指令逾時預設 120 秒、上限 600 秒，輸出各截 32 KB，環境變數拿掉代理權杖與 `*_KEY`／`*_TOKEN`／`*_SECRET`；
每個任務最多150步、2小時（交給團隊時照團隊自己的三種上限）；`run_command` 一定先等人核准，每條實際執行的指令寫稽核（前 300 字、結束碼）。

### 加一個情境

在該機 registry 的 `profiles` 加一筆，`changes` 寫要改哪個欄位的哪些參數。
套用時會先備份設定檔，重啟失敗自動還原回上一版並重啟。

### 帳號與密碼

登入改為「帳號＋密碼」，帳號預設 `admin`。平常在網頁「設定 → 帳號與安全」變更；
變更後所有已登入的裝置會被登出。忘記密碼時在主控台機器上重設（從標準輸入讀，不進指令列也不走環境變數）：

```bash
# 在 .27 上執行，會互動詢問帳號與密碼
cd ~/xconsole && python3 xconsole_server.py --set-credentials
```

### 使用金鑰（裝好自動試用30天、正式金鑰綁主控台）

裝好第一次開就自動試用30天，不必先拿金鑰；起算日記在 `~/.xconsole/activation.json`，自動試用算這台的那一次試用。
試用到期又沒有金鑰、或金鑰到期時整台只能看：登入後的寫入一律回403、對外 `/v1` 回 `activation_required`；改密碼、輸入金鑰、問題回報與更新不擋。
管理員在第一次登入的「輸入金鑰」頁或「設定 › 金鑰與授權」貼上金鑰，狀態存在 `~/.xconsole/activation.json`。
格式與驗證在 `console/activation.py`（`XCK1.<金鑰代號>.<內容>.<Ed25519簽章>`）：

- 試用金鑰（`xcloudinfo-trial-2026-12`簽的）留給還沒有自動試用的舊版；自動試用過的主控台不再收試用金鑰。
- 正式金鑰：`python3 tools/key_issue.py --key <私鑰> --kid xcloudinfo-key-2026-12 --kind server --to <客戶> --console-id <識別碼> --expires 2027-12-31`。
- 私鑰只放在云碩保管的機器（`~/.xconsole-signing/`），不進repo、CI與環境變數。CI用 `test/fixtures` 的測試金鑰，只在設了 `XCONSOLE_TEST_ACTIVATION`（或實際安裝驗收時在狀態資料夾放 `ci-test-activation` 標記檔）才認，安裝包不含 `test/`。

### 客戶品牌與頁尾（賣給客戶時換成客戶的名稱與 Logo）

「設定 → 5 品牌與外觀」可以改**單位名稱**（例：中原大學）、**系統名稱**（例：AI 模型主控台）並上傳 **Logo**。
套用後頁首、登入頁、瀏覽器分頁標題與小圖示一起換，不用重開服務。

- Logo 只收 PNG、JPEG、WebP，1 MB 以內，寬高 16～4096 像素；看檔頭判斷格式，不看副檔名。**不收 SVG**（可以夾帶程式碼）。
- Logo 一律放在白底上顯示，深色模式下深色字的校徽也看得清楚；瀏覽器分頁小圖示用單位名稱第一個字產生（橫式 Logo 縮成正方形會擠成一團）。
- 品牌資料與 Logo 不用登入就讀得到（登入頁要用），改動要登入，每次變更都寫進稽核紀錄（不記圖檔內容）。
- 存在 `~/.xconsole/fleet.json` 的 `branding` 與 `~/.xconsole/branding/logo.*`（0600）。
- 每一頁最下方的「Powered by xCloudinfo 云碩科技」寫死在 `index.html`，**不開放關掉**；`test_branding.py` 守著登入頁與主畫面各一個。
- 品牌資料回來之前先把品牌區藏住，避免畫面先閃一下預設的 xConsole 才換成客戶名稱。

### HTTPS 與憑證（管理者在網頁上自己換）

「設定 → HTTPS 與憑證」照 5 步設定順序軸操作，每一步的狀態由系統實際資料算出：

| 步驟 | 做什麼 |
|---|---|
| 1. 確認使用者會打的網址 | 預設只取對外那張網卡的 IP；有網域名稱就填網域 |
| 2. 取得憑證 | 已有憑證就直接上傳；沒有就在頁面上產 CSR 交給憑證廠商（私鑰加密存在伺服器，不會離開） |
| 3. 上傳並檢查 | 拖放任何格式：PFX／P12（含 Windows 匯出的 RC2-40＋3DES 舊式加密）、PEM、DER 的 CER／CRT、KEY、P7B，順序不拘。檢查結果分「不能套用／要注意／可以套用」三段，全部講人話 |
| 4. 套用 | **不重開服務**：新連線立刻用新憑證，已連上的不中斷；系統實際連自己一次核對指紋，不對就自動換回 |
| 5. 開啟 HSTS | 只有正式憑證才能開；暫用自簽時開關是灰的 |

另外有「還原上一張」（保留最近十張）與「依目前網址重產暫用自簽」。剩 30／14／7／1 天會記一次到期提醒，
剩 7 天內每一頁頂端都會出現提醒列；健康檢查 `GET /api/health` 回 `tls.daysLeft`。

用 `http://` 打到 9400 埠會收到 308 轉到 `https://` 同埠同路徑（用 308 不用 301，POST 轉址後還是 POST）。

### 服務使用報告

網頁「設定 → 使用報告」可直接看近 7／30／90 天的六塊數字，也能下載 JSON。
要產出給主管看的 Word 月報（含 PDF），在有原始碼的電腦上執行：

```bash
# 密碼檔要自己建，權限必須是 600（產生器會檢查，太寬就拒絕執行）
/usr/bin/python3 scripts/report/build_usage_report.py --days 30 --password-file ~/.xconsole/report.pw
```

連線時用 `deploy_console.sh` 帶回本機的主控台憑證驗證；主控台換成正式憑證後改用系統的憑證庫。**不提供略過驗證的選項。**
產出放在 `dist-report/`（不進版控）。電價與雲端參考單價在網頁上填；沒填就只報用電度數與 token 量、不換算金額，並在報告裡寫明。

需要 `matplotlib` 與 `python-docx`，以及 `soffice`、`pdftotext`。macOS 上 Homebrew 的 Python 3.15 裝不上 python-docx 的相依套件，請用系統的 `/usr/bin/python3`。

## 五、安全

- 主控台只提供 HTTPS；用 `http://` 打到同埠會被 308 轉走。只開 TLS 1.2／1.3。
- **主控台連各機代理也走 HTTPS**。各機代理第一次啟動自產憑證，`deploy_console.sh` 經 SSH 取回當作信任依據；
  代理送出的憑證跟當初信任的不同就拒絕連線，不會退回明文或關掉驗證。代理重裝後重跑 `deploy_console.sh`，或在「設定 → 機器」匯入新憑證。
- 各機代理權杖存在該機 `~/.xconsole/token`（0600）；主控台端以 AES-256-GCM 加密存在 `fleet.json`（啟動時自動把明文遷移成密文）。瀏覽器拿不到任何代理權杖。
- 登入票證記在伺服器端（資料庫只存雜湊），登出、換密碼即作廢；同一來源 15 分鐘錯 5 次即擋（429）。POST 只收 `application/json`，跨站表單送不出來。
- 登入密碼以 PBKDF2-SHA256（200,000 輪）加鹽雜湊後存檔，不存明文；帳號與密碼都算一遍才比對，錯誤時固定延遲一秒。
- 待配對 CSR 的私鑰以 AES-256-GCM 加密落地（`enc:v1:` 前綴），主金鑰檔 0600。
- 所有操作寫入稽核紀錄（誰、何時、從哪裡、做了什麼、結果）。寫入前一律經過集中的 `redact()`：密碼、私鑰、權杖、PFX 一律遮罩，憑證只記指紋。
- 回應帶內容安全政策、禁止被嵌入框架、禁止 MIME 類型猜測等標頭；HSTS 由後台開關控制。
- 含輸入欄位的彈窗不准點背景關閉；所有 Enter 送出的欄位都擋中文輸入法組字（`test_ui_guard.py` 守著）。
- 代理與主控台都設有記憶體與 CPU 用量上限。

## 六、自我檢查

| 測試 | 在哪跑 | 項數 | 測什麼 |
|---|---|---|---|
| `agent/test_admit.py` | 任何機器 | 15 | 三種記憶體架構的准入公式、KV 兩種量級、底線邊界 |
| `console/test_ui_guard.py` | 任何機器 | 35 | 掃所有前端 JS：彈窗不准點背景關閉、Enter 擋輸入法、自動更新不整頁重建、頂列最多六個大區、照動線排（工作台 → 模型 → 對話 → Agent → 創作 → 設定）、每一頁都放進某一步、進場動畫只由切頁觸發、樣式表大括號成對、中國來源一律走同一個紅底標籤（群組總覽與群組設定也標） |
| `agent/test_voice.py` | 任何機器 | 108 | 語音：安裝與續傳、雜湊不對就不裝、排隊與准入、取消、重做、逐字稿編輯與匯出、參考聲音、只有本人看得到內容、磁碟與記憶體不夠時擋下 |
| `console/test_voice.py` | 任何機器 | 33 | 語音的路由與權限：未登入、別人的工作、一般使用者不能安裝、管理員看不到別人的標題、複製聲音的同意寫進操作紀錄、聲音檔分段讀取 |
| `console/test_voice_runner.py` | 裝了語音套件的機器跑45項，其他機器跳過聲音的部分 | 45 | 執行端：分句、字幕、說話者對應、繁簡與標點、解碼擋播放清單、語速 |
| `console/test_phone.py` | 任何機器（要 cryptography） | 60 | 手機連線的協定：配對碼一次有效與過期、核對數字、加密、重送與截斷、撤銷、連線數量上限、QR碼編碼 |
| `console/test_phone_api.py` | 任何機器（要 cryptography） | 84 | 手機能做的事：白名單、別人的工作與對話看不到、核准只認那一次、邊寫邊出現、傳檔、看畫面、停用帳號與改密碼後失效 |
| `console/test_telegrambot.py` | 任何機器（要 cryptography） | 57 | Telegram機器人（本機假伺服器）：綁定、陌生人與群組不回應、核准按鈕一次有效、傳檔、權杖不外洩、關機期間的訊息不執行 |
| `agent/test_downloads.py` | 任何機器 | 46 | 下載：多條連線、斷線重連、續傳、換路線、不支援分段時退回單線、壞檔刪掉、權杖不送到別的主機、FAT32與磁碟滿的說明 |
| `agent/test_store_move.py` | 任何機器 | 38 | 搬模型與資源回收筒：試算、複製核對、暫停與接著搬、切換與改回、硬碟拔掉、只刪搬過的檔、還原與到期清除 |
| `console/test_datadir.py` | 任何機器 | 28 | 搬主控台資料：不收的位置、複製與切換、切換失敗用回舊位置、硬碟沒接上時的提示頁、金鑰不跟著搬 |
| `console/test_provider_native.py` | 任何機器 | 43 | 第三方API：原生Messages協定與OpenAI格式互轉、串流、工具、快取命中、勾選過的模型才准用、輸出上限、用量統計 |
| `test/test_desktop_pack.py` | 任何機器 | 12 | 桌面版打包：免安裝版與離線版的檔名不會被舊版更新程式拿錯、簽章順序、系統函式庫版本、企業版不進公開附件 |
| `agent/test_platform.py` | Linux／macOS／Windows | 32 | 硬體讀數、代理自己看管模型服務（帶起來、掛了重開、停掉、代理重開後認回、起不來停在失敗） |
| `test/e2e_install.py` | 裝好的機器 | 16 | 經網頁 API 走完：登入 → 確認架構 → 推薦 → 裝推理引擎 → 下載模型 → 換上 → 問一句話 → 停掉 |
| `agent/test_engine_pins.py` | 任何機器 | 96 | 推理引擎固定版本：隨附清單每一種都齊、格式檢查擋得住的、線上與隨附的取用順序、Windows顯示卡與驅動的退版順序、清單沒有時改用官方最新版、兩個下載來源（備份不在或內容不對改官方）、Linux編譯釘版本、官方不再出的平台（Intel Mac）沿用最後一份；Linux哪些機器用官方版、試算不過／沒用到顯示卡／sha256不對時自動改成在這台編譯、編譯時把版本號告訴llama.cpp（只抓一個commit時它會把自己算成第1版，抓到不相符的網頁介面檔而編不下去） |
| `agent/test_comfy_bundle.py` | 任何機器 | 75 | 內建ComfyUI：固定版本清單、依顯示卡挑版本、說明檔雜湊、解壓縮擋路徑跳脫與硬連結、從資料夾安裝、起服務、代理轉送（一般請求、本文、WebSocket、權杖）、換版留模型、解除安裝、練習用的模型、學生電腦只能看、內部鏡像與退回GitHub；自己裝的ComfyUI下載入門模型、共用畫圖模型只動xConsole那一段 |
| `console/test_sd.py` | 任何機器 | 69 | 畫圖與影片：挑檔與量化、元件跟著主體、三種記憶體架構的准入與`--max-vram`、中國來源（含文字編碼器與VAE）、`sd-cli`參數、進度解析、共用檔刪除、看門狗中止、啟動失敗不卡住、macOS／Windows預編譯版挑檔 |
| `agent/test_platform.py` 裡的匯入、搜尋、思考模式 | 三個系統 | 12 | 分塊、續傳位置、同名不覆蓋、不是 GGUF 刪掉、路徑穿越；搜尋字元；新舊版思考模式旗標 |
| `agent/test_studio.py` | 任何機器（影片那幾段要 FFmpeg） | 70 | 一次 20 張、階段時間、權重放哪裡、參考影片與聲音、自己組模型、作品資料夾自動出現、影片工具的固定雜湊、切鏡頭、取關鍵格、接片 |
| `console/test_studioapi.py` | 任何機器 | 84 | 對外的畫圖與影片API：兩道開關、只看得到自己的工作、排隊與上限、取消、逾時、下載 MP4 的 Range、圖片網址不收、稽核不記提示詞 |
| `console/test_remake.py` | 任何機器（要 FFmpeg） | 52 | 仿拍影片：從上傳走到接好、暫停與重開後接著做、單獨重做一鏡、讀完刪原片、網頁網址與內網網址擋下、別人的專案看不到 |
| `console/test_recommend.py` | 任何機器 | 77 | 推薦：容量、等級、速度、挑量化、與代理同一條公式（KV、自動分層層數、資料夾名）、GGUF 張量剖析、中國來源標示、推薦清單增改刪 |
| `console/test_branding.py` | 任何 Linux | 49 | 客戶品牌：名稱驗證、Logo 只認 PNG／JPEG／WebP 檔頭（SVG、偽裝檔、超大檔被擋）、未登入、權限 0600、稽核不記圖檔、頁尾寫死 |
| `console/test_tls.py` | .27（要 openssl 3） | 36 | 用 openssl 現場產客戶會拿來的各種檔案逐一匯入、熱套用、還原、轉址、到期提醒 |
| `console/test_usage_report.py` | .27 | 26 | 報告六塊、計數器歸零、取樣空窗不計電、低於底線次數、稽核遮罩 |
| `console/test_e2e_tls.py` | .27 | 21 | 另起隔離主控台，經網頁 API 走完換憑證整套流程（不碰正式環境） |
| `agent/test_agent_mode.py` | Linux／macOS／Windows | 54 | Agent 模式代理端：預設關閉、路徑跳脫（含符號連結）、讀寫上限、工作目錄、逾時、輸出截斷、環境變數拿掉權杖與金鑰、HTTP 路由 |
| `agent/test_gaps.py` | Linux／macOS／Windows（裝執行檔那幾段不跑 Windows） | 58 | Linux 的 Intel 顯示卡偵測、記憶體架構、不綁卡、Vulkan 編譯；macOS／Windows 分辨 SSD；預編譯版接著下載（Range）、sha256、暫停；手動匯入（續傳、檔頭、sha256、子資料夾的執行檔、試跑）；參考圖檢查、`-i`／`--strength`／`-b` |
| `console/test_extract.py` | Linux／macOS／Windows | 29 | 對話附件抽文字：Word／Excel／PowerPoint／PDF、四種文字編碼、二進位與舊版 Office、壓縮炸彈、截斷；主控台端的獨立行程、逾時、被砍、上限 |
| `agent/test_load_disk.py` | 任何機器（實際換模型那段不跑 Windows） | 57 | 載入進度的階段與百分比、用硬碟執行的分層與 `-ngl`（含 AI 395）、准入的 KV 分池、看門狗（危險線、一次停一個、取消開機自啟、原因留到成功）、擋關映射的引數、假 llama-server 實際換模型（mmap、思考模式與區網同次套用與沿用、進行中問得到進度） |
| `agent/test_health.py` | 任何機器 | 40 | 生字探測（.27 實際的 CUDA 錯誤判壞、逾時忙線不判、連續兩次才判、成功即恢復、只探跑著的語言模型、各欄位同時探、沒回的不重送）、載入失敗不引 W 級警告、等不到回應講卡在哪、「搬進 GPU」階段的剩餘時間與放寬的逾時 |
| `console/test_knowledge.py` | 任何機器（要 cryptography） | 74 | 知識庫：切段、中文全文檢索、向量量化、名次合併、提示注入、出處核對、別人的與別群組的看不到、落地加密、刪除清乾淨、沒有嵌入模型時退回文字比對、一鍵準備、Agent 查知識庫 |
| `console/test_websearch.py` | 任何機器（要 cryptography） | 26 | 搜尋引擎：備援順序、限流與人機驗證換下一家、金鑰只交給那一家且只走標頭、RSS 實體展開、設定不回金鑰 |
| `console/test_chat_transfer.py` | 任何機器（要 cryptography） | 43 | 匯入三種格式、不重複、不帶核准；每日備份、只補不見的、壞檔；系統提示詞；思考強度送給各家的寫法；附件長度跟著上下文 |
| `console/test_chat_more.js` | 任何機器（要 Node） | 34 | 對話頁：出處排版、數學式不連外、畫幾張、接著寫不重複、新對話清空輸入框、佈景與字級 |
| `agent/test_embed.py` | 任何機器 | 21 | 認得嵌入模型、啟動參數、探測端點；思考強度翻成引擎參數 |
| `console/test_providers.py` | 任何機器 | 40 | 第三方 API：金鑰加密落地（資料庫檔找不到明文）、GET 不回金鑰、編輯空白保留、cn_origin、http 只限私有位址、不跟轉址、錯誤遮罩、串流跟本機對話逐位元組相同 |
| `console/test_preview.py` | 任何機器 | 21 | 執行預覽：sandbox 標頭、別人的登入拿不到、過期、2 MB、50 筆、其他頁仍是 DENY |
| `console/test_agent_tasks.py` | 任何機器 | 57 | Agent 對話迴圈（假的 OpenAI 相容服務）：等待核准、拒絕、always、always 擋不住危險指令、步數上限、不支援 tools、單一任務、停止、本機欄位當模型、稽核 |
| `console/test_agent_library.py` | 任何機器 | 102 | 30位專家、6個團隊、36個範本、15個技能包的內容格式與彼此對得上；角色與團隊的新增、修改、刪除，別人的一律404，共用的只有管理員能改，落地加密 |
| `console/test_agent_team.py` | 任何機器 | 97 | 專家團隊（假模型）：工具隔離到每一位、開場先查、沒查就重寫、出處與共識由程式核對、定稿挑選、三種上限與主持人保留額度、停止、角色工具只會比本人少、背景指令輸出、匯出與跨帳號 |
| `console/test_agent_work.py` | 任何機器 | 45 | 重複呼叫略過、30輪上限、背景指令核准與收掉、背景瀏覽器的核准、截圖給看得懂圖的模型、看不懂圖時不硬送、匯出遮蔽機密 |
| `agent/test_agent_bg.py` | Linux／macOS／Windows | 24 | 背景指令：狀態、輸出、同時最多4個、逾時、停止時整棵程式收掉（含脫離行程群組的與原本的指令先結束的）、代理重開後清掉殘留 |
| `agent/test_agent_browser.py` | Linux／macOS／Windows（沒有Edge或Chrome時只跑不需要瀏覽器的部分） | 71 | 真的開一次背景瀏覽器：內網與轉址擋下、未核准的送出在網路層擋下、核准後頁面變了要重問、密碼欄不填、下載核准、只讀工作資料夾、用完刪掉資料夾、滑鼠沒有被動到 |
| `agent/test_desktop_input.py` | 任何機器 | 30 | 高解析度螢幕的座標換算、使用者一動就讓開、畫面沒變的比對、用名稱挑程式不經過shell |
| `console/test_agent_skills.py` | 任何機器 | 127 | Agent技能、專案記憶、權限模式、搜尋檔案與聯網：zip路徑跳脫、符號連結與炸彈檔、GitHub網址只收github.com且指到內網被擋、use_skill與read_skill_file讀得到也跳不出技能資料夾、停用的不出現、一般使用者只能看；AGENTS.md帶進系統提示並截斷、/init寫得出來、/continue接最近的任務、網頁上看與改；「僅限查看」不給也不執行寫檔、改檔與指令；search_files找得到、跳過二進位、跳不出工作資料夾；web_fetch擋內網 |
| `console/test_cmdfloor.py` | 任何機器 | 125 | 危險指令的硬底線：遞迴刪除工作資料夾以外、格式化與改寫磁碟、關機與停服務、提權、改帳號、刪排程、下載即執行、強制推送、防火牆、登錄檔，Windows 指令與 PowerShell；`;`／`&&`／`\|`／反引號／`$( )`／`sh -c`／`eval` 拆段與包裝繞過；一般指令不誤判 |
| `console/test_mcp.py` | 任何 Linux 或 macOS（要 cryptography） | 116 | MCP服務：假的stdio與HTTP服務走握手、分頁列工具、呼叫、逾時後同一個行程還能用、行程掛掉自動重啟與掛太多次停手、Streamable HTTP（JSON與SSE回應、工作階段過期重新握手）、舊版SSE與退回、HTTPS自簽沒匯入CA驗不過、不跟轉址；Claude Desktop設定直接貼上、機密只回「（已設定）」且資料庫找不到明文、子行程拿不到主控台的環境變數；工具名稱轉換；一般使用者只看得到開放給他的服務、設定只有管理員能改；對話與Agent先問、這次不再詢問以服務為單位、拒絕不執行、工具面板逐項關掉的不給模型、圖交給看得懂圖的模型；定時任務只拿得到不詢問的服務；稽核不記參數 |
| `console/test_e2e_features.py` | 任何機器（要 cryptography） | 18 | 另起隔離的代理與主控台走 HTTPS：HF 等級（假 Hugging Face）、已安裝等級、進度、預覽、第三方 API、打開 Agent 模式、任務核准到完成 |
| `console/test_agentlink.py` | 任何 Linux（要 cryptography） | 72 | 代理主動連回：指令配對、逾時回 504 並送取消、沒收到的重送、長的不擋短的、串流、缺片段；通道憑證（私鑰不落明文、輪替要在線的都收到才換、SNI 選憑證、退役 30 天後刪）；另起隔離主控台與代理端對端（通道埠與管理網頁埠分開、換管理網頁憑證不斷線、輪替與對外網址幾秒內送達）；同一來源 200 支已驗證的代理全部連得上、未登入仍在第 65 條被擋；複製偵測（同一個身分兩個啟動編號同時連回才標、正常重啟不標、標的當下已排隊的指令當場失敗、標了之後輪詢不交指令、解除後沒處理會再標回來） |
| `console/test_groups.py` | 任何 Linux（要 cryptography） | 83 | 群組：設定檢查（不合法的講人話擋下、全部檢查過才動）、內容真的變了版本號才加一、設定歷史（每版留誰改的、最多保留20版、退回某一版產生新版本號、舊版少了新欄位也退得回去，經網頁API退回）、改名撞名、「未分類」不能改名或刪除；另起隔離主控台端對端：舊版群組名稱補成群組物件、改名成員跟著改、刪除時成員移到未分類、機器改到新群組名稱時自動建群組；主控台把群組設定送給一支真的代理，幾秒內準備並套用、鎖定經主控台也改不了；群組總覽：每台狀態的判斷順序（疑似複製、離線、需要重新加入、放不下附建議、失敗、就緒、準備中附下載百分比、設定不同）、五步設定順序軸與「要先完成第幾步」，並對真的代理端對端驗就緒；群組清單與總覽帶出設定裡的中國來源模型 |
| `console/test_safety.py` | 任何 Linux（要 cryptography） | 42 | 安全指令：佇列規則（後下覆蓋先下、排了撤銷身分不收別的、撤銷身分最後送、送出中不能取消、主控台重開改回待送、移除機器一起取消）；代理這一側（同一個編號重送回上次結果、停用中只准停止與看狀態、清除只刪xConsole自己的東西、勾了才刪模型、撤銷身分換掉權杖）；另起隔離主控台加一支真的代理端對端：離線時排、連上後依序送達、停用中換模型回423、群組總覽標已停用、代理重開照樣停用、恢復、撤銷身分後不再下指令、全部寫稽核；清除對話的指令名稱與指令列帶回每位使用者清了幾則 |
| `console/test_update_campaign.py` | 任何 Linux（要 cryptography） | 38 | 分批更新：佇列與取代、先試幾台做完才動其他台、同時幾台的上限、時段（含跨午夜、格式不對擋下）、任何一台失敗整批停下與重試、略過、取消；代理已是新版直接完成、沒有上一版的退回標略過；桌面App的等待、隔一段時間再請一次、太久沒回結果判失敗；保持一致每10分鐘重做被還原的機器；離線的主動連回機器等、直連的每分鐘再試；只限管理員 |
| `console/test_signals.py` | 任何 Linux（要 cryptography） | 29 | 請求協助：代理把說明清成一行、最多200字，同一人60秒一筆、一小時10筆；本機通道只看得到自己的；進度只能往前；主控台收進不重複、那台重裝後從頭收、不向本機通道那台收；範圍外的帳號看不到；標處理中與已處理寫回那台、連不上由背景補送；清除這台與移除機器一起清；角色（使用者送出、檢視看、維運標處理） |
| `test/test_app_update.py` | Linux／macOS／Windows | 45 | 遠端更新：假的GitHub發行頁上挑對附件、草稿與預先發行不收、雜湊不符或超過上限不裝；請求檔不跟隨符號連結、太大、不是JSON物件都拒絕，同一個編號做完不重做；有人開著App就等、沒裝App略過；Windows列出每位使用者的安裝、已登入沒開App的以排程工作安裝；代理的更新（編譯不過不換、留 `.bak`）、退回上一版（再退一次回到新版）與 `/self/app` |
| `test/test_gpu_power.py` | Linux／macOS／Windows | 50 | 顯示卡功耗上限：假的 nvidia-smi 與 AMD sysfs 讀範圍、超出範圍的卡不改、沒有權限記失敗、還原原廠預設、不支援照實回；root 輔助程式的要求檔不跟隨符號連結、太大或瓦數不是整數都拒絕，同一筆不重做；代理對齊時 Windows 直接套用、Linux 寫要求檔等結果與逾時；群組總覽的說明文字 |
| `console/test_roles.py` | 任何 Linux（要 cryptography） | 122 | 多帳號、角色與群組範圍：從原始碼抓出每一條路由，對使用者、檢視、維運各打一次，能用的必須剛好等於寫死的清單；一次性密碼、每個人只看得到自己的東西、停用降級馬上失效、最後一位管理員；群組範圍：範圍外的機器與群組看不到、直接打回404，金鑰只能選範圍內的且範圍縮了舊金鑰跟著縮，Agent的資料夾與模型都驗，維運只能改群組設定、能退回舊版，檢視看得到歷史但不能退回，群組刪了不會變成不限，舊資料庫自動補欄位 |
| `test/test_silent_install.py` | 任何 Linux 或 macOS（要 cryptography） | 29 | 靜默安裝：`install/join.py` 對隔離主控台＋真的代理，加入碼從標準輸入、指紋對才加入（大小寫與冒號不拘）、指紋錯或沒給（自簽）都擋且不用掉名額、碼格式不對擋；`install.sh` 的 `--join-code` 拒絕、大量部署參數沒配 `--console` 擋、不是 root 擋、回應檔權限判定；`install.ps1` 的 `-JoinCode` 實際執行拒絕；主控台產的腳本不再用環境變數傳加入碼 |
| `test/e2e_silent.py` | CI 三個作業系統（要 root／系統管理員，只在 CI 跑） | Linux 19、macOS 17、Windows 15 | 實裝：權限放寬的回應檔擋下並刪掉、`-JoinCode` 擋下、正確的回應檔裝成開機自啟並加入（名稱照樣板）、回應檔讀完即刪、代理以 `xconsole`／`_xconsole`／SYSTEM 跑、複製偵測有依據（Linux 靠開機時 root 抄到 `/run` 的主機板識別碼）、砍掉會自己起來（Linux、macOS）、本機使用者通道開好且換模型被拒（Unix 另驗 socket 0666、資料夾只有專用帳號寫得進去）、移除乾淨 |
| `console/test_joincodes.py` | 任何 Linux 或 macOS（要 cryptography） | 58 | 群組加入碼：名稱樣板展開與不合法寫法、網段解析與 IPv4 對映、可用次數與有效時間的範圍、多台必須用樣板、重新安裝只能一次；兩個同時加入各拿到不同名稱、名額滿了第三個擋下；重新載入後仍有效；用完、網段外、作廢都加入不了；過期 7 天的紀錄自動清掉；另起隔離主控台與一支真的代理端對端：主控台重啟後同一個碼照樣加入 A01～A03、用完擋下、清單不含公鑰、沒登入看不到也不能作廢、磁碟上只有雜湊 |
| `console/test_console_id.py` | Linux／macOS／Windows | 7 | 主控台識別碼：第一次產生UUID、再讀不變、權限600、不留暫存檔、內容壞掉換新並留舊檔、同時啟動16個只會有一個 |
| `agent/test_user_channel.py` | Linux／macOS／Windows（要cryptography） | 43 | 本機使用者通道：只放行使用者層的操作（換模型、刪模型、群組同步、讀金鑰與記錄、執行指令一律403）、Unix socket 0666但不是坐在電腦前的人擋下、資料夾別人寫得進去就不開、每筆寫稽核且不記對話內容、主控台先驗通道擁有者（擁有者不對就不連）、主控台`call_node`經通道拿狀態與帶回拒絕原因；清除對話（排進通道、桌面App清掉對話與Agent任務並回報則數、回報只收使用者通道、編號不對回409、則數不對擋、同一位不重算、清除前開著的視窗再存回410、對話清單顯示清除提示、「清除」也一併清）；請求協助經本機通道送出、馬上再按被擋、看得到自己的進度，收求助與回寫進度不在本機通道上、稽核不記求助內容 |
| `agent/test_peer.py` | Linux／macOS／Windows（要cryptography） | 25 | 工作站互傳：送方另起一支行程開互傳埠，收方照主控台發的票證拿檔；票證過期、用過、給別的檔、不是送方權杖簽的一律拒絕，路徑跳不出存放區、沒核對過sha256的檔不送、只收同網段、同時最多送2份、續傳、sha256對不上丟掉；試連只試私有位址且一定驗送方憑證；主控台排程的種子、等待、樹狀、送方忙、連不到改走網路 |
| `agent/test_userfirst.py` | 任何機器 | 24 | 工作站准入：群組的保留記憶體加在系統記憶體底線上；使用者優先：瞬間尖峰不卸、連續低於底線才卸、一次只卸最大的那顆、留下說明但不取消開機自啟、群組選「不動」不卸、沒加入群組的機器不卸；群組設定的選項檢查；卸載後記憶體穩定夠久才自動開回來、放不下再等、手動停與管理者停用的不開、反覆卸載時等待加倍 |
| `agent/test_laptop.py` | 任何機器 | 21 | 筆電：macOS、Linux、Windows的電池狀態判讀，NetworkManager與Windows的計費網路判讀；群組的筆電省電開著時用電池不下載、不換上大模型（小模型照換）、計費網路不下載，都只是先等不算失敗；關掉省電照常；群組設定檢查 |
| `agent/test_spark_laptop.py` | 任何機器 | 36 | RTX Spark筆電（Windows on ARM＋NVIDIA，CPU與GPU共用記憶體）：nvidia-smi回報記憶體總量或寫 `[N/A]` 都當成同一塊、不算兩次（64 GB與128 GB），引擎挑CUDA 13的ARM版、內建ComfyUI用自己那一組套件、對口型先講清楚不能用、更新只收ARM版安裝檔而且舊的x64版不會抓錯；安裝檔的檢查碼清單換行統一、對不上就不上架。**還沒有在真的RTX Spark筆電上跑過** |
| `test/e2e_comfy_bundle.py` | CI的Windows on ARM（comfyui工作流程） | — | 內建ComfyUI離線套件的實機驗收：從正式版下載、解開、啟動，讓ComfyUI產一張圖並存檔 |
| `agent/test_adreno.py` | 任何機器 | 20 | 高通Adreno（Windows on ARM）：登錄檔照Snapdragon X Elite實機的值，只裝CPU版引擎、手動匯入的Vulkan版不會被挑去用、啟動時不放任何層到顯示晶片、手動指定成顯示卡會擋下並說明原因、更新前指定過的不生效；AMD、Intel、NVIDIA與沒有顯示卡的行為不變 |
| `console/test_mirror.py` | Linux／macOS／Windows（要cryptography） | 40 | 內部鏡像與下載限速：照轉檔案清單並存一份（上游斷了回存的那份）、還沒存的檔回準備中、核對sha256、續傳、檔名跳不出存放區、先下載只挑那個量化連同mmproj、下載中不能刪；主控台要帶加入的機器的代理權杖、503準備中、206續傳、管理頁增刪；代理一定驗主控台憑證、走鏡像不送Hugging Face權杖；限速與時段含跨午夜；ComfyUI離線套件經主控台鏡像（核對說明檔與分割檔、擋版本與檔名、刪除） |
| `console/test_hwplan.py` | 任何Linux（要cryptography） | 20 | 混合機型自動挑版本：機型依記憶體架構、顯示卡或CPU與可放模型的記憶體分開；寫auto或沒寫量化才挑、挑的跟推薦清單一致、同機型挑到一樣的；寫明的量化放不下給替代、清單外又沒寫量化講清楚、中國來源照標；依機型覆寫只影響那一種；讀不到硬體不送設定；檢視看得到機型表、使用者看不到 |
| `console/test_engine_dist.py` | Linux／macOS（Windows略過實裝那段） | 21 | 推理引擎一次編譯分發：主控台收包sha256對得上才收、同平台新包換舊包、名稱跳不出資料夾；同機型只讓第一台編、其他等，主控台收好了同機型直接拿，不同機型各自排，官方預編譯版與已有引擎的不排，第一台出錯換下一台；代理打包編好的那一層、從主控台拿包經手動匯入那一套核對並裝上，sha256不對不裝 |
| `console/test_rejoin.py` | Linux／macOS（要cryptography） | 22 | 還原卡接回：join.py存接回憑證的位置與權限、只送識別碼雜湊；代理把模型與接回憑證放到群組的存放位置、寫不進去講清楚；主控台加入時發一次性接回憑證（只存雜湊、清單不給）、拿它接回原來那一格並當場換新、用過作廢、識別碼一樣的列進待核准、核准或當成新機器、識別碼同時跟兩格一樣不列、群組沒開允許接回時都不算數 |
| `console/test_issues.py` | Linux／macOS（要cryptography） | 40 | 即時問題回報：回條給工單編號與預計完成日、主管帳號自動列緊急並立刻寄信、緊急件逾時沒人接手寄給所有云碩收件人且每小時再寄、有人接手就停、一般件逾期每天提醒、處理完通知回報人與學校窗口、附件看檔頭與上限、只能附在自己的工單、不加密的郵件伺服器不送帳號密碼、SMTP密碼加密落地、通知名單沒設好時管理頁警示 |
| `test/test_module_contract.py` | Linux／macOS／Windows（要 cryptography） | 52 | 企業版模組的擴充合約：沒有公鑰、沒有簽章、別人的金鑰、簽完改檔、清單外的檔、`__pycache__`、權限太寬（含上一層）、核心API不相容、沒宣告scope、路由掛錯地方、呼叫還沒開放的擴充點，都以開源核心啟動並寫原因；網址、本文、模組資料三種範圍與全域由核心檢查，範圍外404；資料整筆加密、自動套範圍；handler出錯不洩漏；`api.console_id()`與畫面、識別碼檔一致；網頁上傳驗過才換上、壞的不動原本的、移除回到一般版 |
| `console/test_winrt.py` | 任何機器（要 cryptography） | 32 | Windows工作站執行環境包：不是zip、路徑往上跳、python／runtime以外的檔、連結檔、少了必要的檔一律擋下；上傳不合格的不動原本那一包；從GitHub只拿同一版的附件並核對公布的sha256，對不上丟掉；加入碼才拿得到；腳本寫死這一包的sha256、沒有就改用那台的Python |
| `agent/test_gate_engines.py` | Linux／macOS／Windows | 142 | Magnitude與MLX引擎：支援判斷、固定版本與sha256、MLX套件清單跟`requirements-mlx.txt`一致、閘口的金鑰與Host限制、只放行對話路徑、模型名稱覆寫、不收網址圖片、太長講人話、MLX模型鎖版本並核對sha256、不抓程式檔、准入擋下、換不起來還原、跟llama.cpp分開記實測；用假引擎與假Hugging Face |
| `agent/test_group.py` | Linux／macOS／Windows | 37 | 群組設定對齊代理這一側：準備（下載、核對 SHA-256、只准用的模型）與套用分兩段、指定時間以主控台時鐘為準、下次開機才套用、鎖定時本機 API 回 423、被改掉的模型拉回、換群組重來（本機假的 Hugging Face）；下載那一步記進度百分比、放不下（預檢或套用時准入擋下）記下是哪一顆哪一欄，並用同一組參數與欄位試算更小的量化給建議 |
| `agent/test_identity.py` | Linux／macOS／Windows | 38 | 身分與複製偵測代理這一側：無效的主機板識別碼（全 0、全 F、廠商預設值）不拿來判定；主機板識別碼變了判複製、只有作業系統識別碼變了判重灌、網卡不參與、無效時改看系統碟、暫時讀不到不誤判；複製後丟掉權杖、憑證、連回設定與群組狀態，`/healthz` 顯示需要重新加入、重新加入後清掉；給主控台的作業系統識別碼與碟序號只有雜湊；這台實際讀得到的識別碼 |
| `agent/test_link.py` | Linux／macOS／Windows | 34 | 代理主動連回代理這一側：連回設定、釘住通道憑證、內部位址連不到改走對外網址、經 HTTP 代理伺服器（含帳密）與壞掉時改直連、SNI 選通道憑證與收到新清單、一般／大檔分片／串流、同一個編號不重做、取消關掉本機連線 |
| `test/security/test_security.py` | 任何 Linux | 52 | 從攻擊者角度：未登入、票證、IDOR 等價、SSRF、路徑穿越、節流、標頭、TLS、機密不落地 |
| `test/test_api_integration.py` | 有 systemd --user | 23 | API 串接設定：改名稱／上下文／金鑰後重啟驗證、失敗自動還原、經網路實測不跟轉址 |
| `test/test_llama_engine.py` | 有 systemd --user | 36 | 模型庫與 llama.cpp：讀檔頭算 KV、跨引擎切換與還原、下載（假 Hugging Face）、刪除 |
| `test/smoke_real_llama.py` | 有 llama.cpp 的機器 | 12 | 真的 Hugging Face＋真的 llama-server 跑一次（100 MB 小模型，跑完刪掉） |

以上除了最後一支，每次 PR 都在 GitHub Actions 重跑（`.github/workflows/security.yml`），另有 CodeQL、gitleaks、pip-audit、SBOM＋grype、ZAP 五道掃描；`main` 有分支保護，全綠才能合。

交付前另外要跑：`check-https.sh`、`check-usage-report.sh`、`audit-secrets.sh`（三支都在對應的 skill 裡）。

## 七、已安裝的模型與實測

`.27` 上目前裝了兩顆，用 `setup.sh --setup --family <名稱> --model <量化> --no-start` 安裝：

| | unsloth-UD-IQ4_XS | coder-IQ1_M |
|---|---|---|
| 權重 | 87 GiB | 54 GiB |
| 匯入 68,622 token（冷啟動） | 1,011.6 tok/s | 1,017.5 tok/s |
| 生成 | 46.0 tok/s | 45.4 tok/s |
| 該次從硬碟讀取 | 70,563 MB（4,013 major faults） | **9.1 MB（0 次）** |
| 載入後剩餘顯存 | 33,094 MiB | **66,364 MiB** |
| 中文 | 正常 | **會出錯或鬼打牆**（官方 issue #438） |

**兩個與直覺相反的量測結果，寫下來免得下次又判斷錯：**

1. **長提示的瓶頸是算力，不是磁碟。** 先前看到「一次請求讀 70 GB 硬碟」曾判定磁碟是瓶頸；
   Coder 把讀取量降到 9.1 MB（專家全在記憶體、零 major fault），prefill 速度卻幾乎沒變
   （1,017 對 1,011 tok/s）。磁碟 I/O 有發生但被重疊掉了。**不要再為了 prefill 去調記憶體配置。**
2. **提示快取的效益遠大於換模型。** 同一份 68,622 token 的提示，命中快取時
   「68,615 重用 + 7 讀取，61 毫秒」，整筆由 68.2 秒降到 24.7 秒。
   寫程式的用戶端每輪送的是「同一份脈絡再長一點」，**快取命中率才是該顧的**。

**Coder 是 reasoning 模型**：預設把 token 全燒在 `reasoning_content`、`content` 回 `null`，
只讀 `content` 的用戶端（Copilot 這類）會拿到空的。設定檔加 `"reasoning_effort": "none"`
即可在伺服器端預設關掉，用戶端不必改。

## 八、踩過的坑（改之前先看）

| 症狀 | 真因 |
|---|---|
| 服務起不來，ExecStart 指向 `/Users/jeff/...` | 單引號內的 `$HOME` 在本機就展開了；systemd 的 ExecStart 也不吃 `$HOME`，要用 `%h` |
| 改了程式但行為沒變 | `systemctl enable --now` 對已在跑的服務不會重啟，要明確 `restart` |
| 群組全變「未分類」 | `GROUPS` 是 bash 唯讀內建變數，不能拿來當關聯陣列名 |
| 登入後整頁登入畫面還在，頁長多一屏 | `.login-page{display:grid}` 蓋掉 `[hidden]` 的 `display:none`，要補 `[hidden]{display:none!important}` |
| 整段內容停在 `opacity:0` 看不見 | 捲動漸入的備援寫成「IO 沒回呼才放行」——IO 一掛上就會對所有目標回呼，旗標馬上變 true，備援永遠不執行。**三秒後要無條件放行** |
| 顯存長條加起來超過整機 | 單 GPU 無法逐進程分 VRAM，每個欄位都記整機用量會重複計算。改成依各欄位預估需求加權分攤 |
| 溫度欄顯示 `temp1_input` | hwmon 的 label 檔不一定存在，退回用感測器名稱 |
| camofox 顯示「空欄位」 | 它真的卡在 `activating`（Type=notify 沒送就緒訊號）。狀態不能壓成開／關兩種 |
| `setup.sh` 編譯掛在 `iq_kernels.cu:1856` 的 `alignas` | 系統 ROCm 7.1.1 的 clang 20 編不過 0.1.45，要用 TheRock 的 clang 23（`~/rocm/install`）。跑的時候仍要用系統 ROCm 的函式庫 |
| `systemd-run` 跑 setup 被配成 CPU-only | 它的環境極簡，沒有 `ROCM_PATH`／`/opt/rocm/bin`，HIP 偵測失敗。要用 `--setenv` 補齊 |
| 量到的速度好得不像話 | 先看 `cached_tokens`。同一份提示第二次跑會命中快取（68,615 重用、61 毫秒），那不是冷啟動成績 |
| 客戶上傳正確的憑證也被擋下 | 預設網址抓了本機所有 IP（含 Docker 的 172.17.0.1），任何正式憑證都不可能涵蓋。預設只取對外網卡的 IP，`localhost`／`127.0.0.1` 不列入涵蓋檢查 |
| 過期的登入票證照樣能用 | `user or None if 沒過期 else None` 在 Python 會解析成 `user or (None if … else None)`。拆開寫 |
| 自動還原沒觸發，服務其實已經死了 | 只看了 `systemctl restart` 的回傳值。`Type=simple` 被接受就回 0，載模型失敗是幾秒後才退出；要等埠回得出 `/v1/models` 才算成功，還原前先 `reset-failed` |
| 換模型三秒就崩 | 換模型換的是一整份設定，不是 `--pack`／`--native` 兩個路徑。以 `setup.sh` 產的 `strata-<名稱>.json` 為底，只覆寫 exe／lib_dirs／port／parallel |
| 改了手機版 CSS 完全沒效果 | 手機覆寫寫在前面的媒體查詢，後面才定義的基本樣式同權重蓋掉了它。手機覆寫放檔案最後 |
| 手機版整頁被撐寬 | 憑證指紋這種冒號串沒有斷行點。數值加 `overflow-wrap: anywhere` |
| 自動更新時正在填的表單蒸發 | 畫面每 15 秒重畫。設定頁與記錄頁不參與自動重畫 |
| `declare: -A: invalid option` | macOS 內建 bash 是 3.2，不支援關聯陣列。用 `case` |
| 登出後在同一條連線上仍是登入狀態（反過來，登入後第一個請求被當成未登入） | `BaseHTTPRequestHandler` 在 keep-alive 連線上用同一個物件處理多個請求，身分快取會被下一個請求沿用。每個請求開始時清掉 |
| 壞掉的模型讓換模型等了十幾分鐘才還原 | 設了 `Restart=` 的服務一退出就進 `auto-restart`，狀態仍是 `activating`；只看 `failed` 會白等到逾時。要看 SubState |
| 開了金鑰之後每次重啟都被判成起不來 | 不帶金鑰打 `/v1/models` 回 401；健康檢查要把 401 視為服務活著 |
| llama.cpp 開了金鑰，「沒帶金鑰要被擋」卻驗不出來 | llama.cpp 的 `/v1/models` 本來就公開。要用 POST 對話端點測 |
| 下載完成了，模型庫卻沒有它 | 先掃存放區、後讀下載狀態，下載剛好在兩步之間完成。先讀狀態再掃 |
| Hugging Face 清單第一列是 0.1 GiB 的「Q8_0」 | 那是 `MTP/` 子資料夾裡推測解碼用的草稿頭，不是主模型。輔助檔要標出來、排到最後 |
| 推薦畫面把 Gemma 4 E4B 算成每個 token 讀 100% 權重 | E 系列的 `per_layer_token_embd` 占大半檔案，但它是查表，每個 token 只讀一列。查表的張量不算讀取量 |
| 確認記憶體架構之後，硬體卡還是舊的分層 | 推薦結果有 60 秒快取；改了這台的設定、下載完成、刪除模型都要清掉，否則畫面停在舊架構或「下載中 0%」 |
| 網頁編譯在 .27 設定階段就失敗：`HIPCXX=/usr/llvm/bin/clang` 找不到 | `hipcc` 在 `/usr/bin`，是指到 `/opt/rocm-7.1.1/bin/hipcc` 的符號連結；照 `/usr/bin` 推 ROCm 根目錄會推成 `/usr`。要先 `realpath` 追到底（llama.cpp 的編譯也一樣受影響） |
| AMD 上產圖在載入擴散模型時 `ROCm error: unspecified launch failure` | gfx1151＋ROCm 7.1.1 開 flash attention（HIP MMA）會崩。AMD 一律加 `--flash-attn off`，512×512 四步 12 秒正常出圖 |
| 畫圖與影片的樣式整段沒套上（最近產出變成白底按鈕） | 合併衝突時吃掉品牌區 `@media` 的結尾 `}`，瀏覽器把後面所有規則都當成那個區塊的一部分丟掉。`test_ui_guard.py` 現在會檢查 `style.css` 的大括號成對 |
| 正式機上網頁編譯與產圖被砍掉（測試時好好的） | 代理服務設了 `MemoryMax=256M`、`CPUQuota=25%`，代理直接開的子程序在同一個 cgroup 裡；用 nohup 起的測試代理沒有這個限制，所以測不出來。編譯與 sd-cli 改用 `systemd-run --user --scope` 開出去（`own_scope()`），PID 不變、看門狗照用 |
| 推薦清單裡的 FLUX VAE 要授權才能下載 | `black-forest-labs` 的 repo 要同意條款（gated）。改用 `diffusers/FLUX.1-vae`（diffusers 格式，sd-cli 讀得懂，實測畫面正常） |
| 新代理沒確認架構，AI 395 被當成獨立顯示卡推薦 | 登錄檔預設 `discrete`。代理把偵測建議放進 `chip.suggest`，沒確認又不一致時，總覽第一步與硬體卡都會要求確認 |
| macOS 上代理重開後認不回還在跑的模型 | 認行程用「帶起來當下記的程式名稱」：macOS 的 Python 啟動半秒後會從 python3.15 換成 python（Python.app）。名稱去掉結尾版本號，並在看管迴圈裡持續更新 |
| 代理重開後，被認回來的模型掛了不會重開 | 認回來的不是這次 Popen 的，拿不到結束碼；看管迴圈要另外逐一檢查 PID 還在不在 |
| macOS 推薦把 M5 Max 當成基本款 M5（153 GB/s） | 型號比對「M5」吃到了「M5 Max」。基本款名稱後面不能接 Pro／Max／Ultra；沒列在表上的高階型號回未知，請管理者填，不拿基本款的數字充數 |
| Windows 上 `print()` 什麼都沒留下 | 用 pythonw 在背景跑時 `sys.stdout` 是 None；代理與主控台啟動時改寫進 `.xconsole/agent.log`／`console.log` |
| 瀏覽器上傳被擋時看到的是「連線重置」不是錯誤訊息 | 擋下時沒把本文讀完就關連線，對方送到一半收到 RST。小的本文（64 KB 內）照樣讀掉再回錯誤，大的才直接關 |
| 助理一直重複呼叫同一個工具、不肯作答 | 3B 這種小模型會這樣。重複的呼叫直接回「已經查過」，最後一輪不給工具；llama.cpp 帶工具時遇到不合格式的輸出會整個 500，改成不帶工具重答 |
| `test_e2e_tls.py` 在 Python 3.13 以上一開始就 `CERTIFICATE_VERIFY_FAILED` | 3.13 起預設 `VERIFY_X509_STRICT`：測試自己簽的憑證要有 AKI／SKI，根 CA 要有 keyUsage。只改測試的憑證產生參數，主控台的驗證不放寬 |
| 稽核裡「金鑰換新／保留」整欄變成「[已遮罩]」 | `redact()` 看鍵名，含 `key` 的一律遮掉。稽核欄位不要用 `key_change` 這種名字（改叫 `credential`） |
| 一整間教室同時開機，有幾台連回主控台時被「連線重置」 | `ThreadingHTTPServer` 的接受佇列預設只有 5，同一瞬間進來的連線多出來就被系統重置。`tls.TLSServer` 改成 128 |
| 換了通道憑證，工作站要等 25 秒以上才收到 | 長輪詢掛著時不會回頭看設定有沒有變。輪詢要帶「提早回」的條件（`Link.poll(stop=…)`），換憑證或改通道設定時叫醒所有掛著的輪詢；代理回報收到的那一輪也要馬上檢查能不能換上，不能被「每 2 秒最多檢查一次」擋掉 |
| 主動連回的代理按「停止」後，本機那條連線關不掉 | 本機回應帶 `Connection: close` 時 `http.client` 會把 `conn.sock` 清成 `None`，取消時拿不到。要在送出請求前就把 socket 存起來 |
| 換模型後思考模式、只給本機連的設定不見了 | 以前換 GGUF 都重寫一份新設定（`host` 固定 0.0.0.0、沒有 `reasoning`）。現在沒帶就沿用欄位原本的設定 |
| 引擎壞了一週，主控台還顯示正常 | .27 的 Strata 在 11/05 GPU 自行重置（`MES might be in unrecoverable state`）之後，每個請求都回 `CUDA: unspecified launch failure`，但服務狀態是 active、`/v1/models` 照回 loaded。只看模型清單抓不到，現在每 5 分鐘真的生 1 個 token（`gen_check()`） |
| 用硬碟執行的大模型在 AI 395 上載入逾時、被自動還原 | 開著檔案映射時，llama.cpp 把放 GPU 的權重逐塊同步複製進去（`ggml_backend_cuda_buffer_set_tensor`），不走 pinned 非同步上傳，實測約 54 MB/s；放 88 GiB 等 34 分鐘還沒完。`--direct-io` 會關掉映射，不能用。逾時改照搬的量算（`load_timeout()`）；ROCm 在這台回報的可用量是系統那塊，不是 GPU 那塊，看 GPU 用量讀 sysfs |
| 載入失敗的原因寫「failed to fit params」 | 那是 llama.cpp 的 W 級警告（自動配置放棄、照使用者給的參數繼續），不是失敗原因。現在只引 E 級那行（`llama_fail_hint()`），等不到回應時講等了多久、卡在哪一段 |
