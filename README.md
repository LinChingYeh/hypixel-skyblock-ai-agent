# Hypixel SkyBlock 經濟套利與產線規劃 AI 顧問

結合 **Hypixel 官方即時市場 API**、**NEU-REPO 離線配方與官方伺服器材質包**，以及 **LLM Tool-Use（職責分離架構）** 的本機互動式經濟分析儀表板。協助玩家精準計算跨市場合成套利（Crafting / Forge Flipping）、最佳化 Minion 產線配置與回本天數，並透過遊戲一致的物品圖示與附魔流光避免查錯目標。

> 🎬 **Demo 影片**：[YouTube 實機展示影片](https://youtu.be/lfgiv0VsX5I)

---

## 核心特色

- **即時 Bazaar / Auction House 非同步快取**
  - 直連 Hypixel 官方 `/v2/skyblock/bazaar`（每 60 秒）與 `/v2/skyblock/auctions`（每 90 秒）背景獨立排程更新。
  - 使用 `asyncio` + `httpx` + `Semaphore(10)` 併發抓頁，並將 CPU 密集的 Base64 / Gzip / `nbtlib` 解碼卸載至 `asyncio.to_thread()`。
  - 採 **Atomic Swap（原子替換）** 防呆，並自動過濾 `PET`、`ENCHANTED_BOOK`、`RUNE`、`POTION` 等共用 ID，避免不同階級混算錯誤的 Lowest BIN。
- **Tool-Use 零幻覺精準計算（SoC 職責分離）**
  - LLM 僅負責「語意辨識、中英 Item ID 正規化、參數萃取與自然語言整理」，所有價格、稅費、ROI、產速與回本天數皆由 Python 工具讀取即時快取計算。
  - `calc_crafting_profit()` 支援遞迴比較「自合成子原料 vs. 直接購買」，自動扣除 Bazaar 稅率或 AH 級距上架費 + 領款稅。
  - 每則 AI 回覆下方皆附帶可展開的 **AI Tool-Use 執行紀錄**，完整公開呼叫參數、耗時與 Python 原始回傳摘要。
- **官方三層圖示與動態附魔紫光**
  - **Layer 1**：官方伺服器材質包（`1,487` 張預處理 PNG，21 張長條動態貼圖已裁切為正方形首格）。
  - **Layer 2**：客製化頭顱 3D 渲染（`mc-heads.net`，含備援 `nmsr.nickac.dev`）。
  - **Layer 3**：同源原版貼圖快取代理（`GET /api/icon/vanilla/{id}`），搭配嚴格正則防路徑穿越與本地 SVG 佔位圖防破圖。
  - **附魔流光**：嚴格依據 Hypixel 官方 API `glowing` 欄位（並遵循頭顱不發光的原版規則，共標記 `1,241` 筆 `glint: true`），前端以 CSS `mask-image` 裁切紫粉流光於物品不透明像素輪廓內。
- **進階 Minion 產線最佳化與風險提醒**
  - 動態比較 **方案 A（逐項最佳通路：`max(Bazaar 扣稅, NPC Hopper)`）** 與 **方案 B（100% 全自動 NPC Hopper）**，支援 `Enchanted Hopper`（預設 `70%`）與 `Budget Hopper`（`50%`）。
  - 支援 `Free Will`（+10%，精算留存成功率 `min(100, 50 + 4×(tier-1))%` 與永久離開寄 `Postcard` 給 Jerry 的風險）、`Mithril Infusion`（+10%）、`Postcard`（全島共享 +5%）、`Beacon` T1–T5（全島共享每階 +2%）。
  - 即時計算**單隻一次性建置成本（`setup_cost`）**、**全島共享設備參考價（獨立列示不重複計入）**、**回本天數（`payback_days`）**，並支援 `max_budget` 預算內最佳配置篩選與超支門檻提示。
- **雙語與台灣玩家用語支援**
  - 支援英文遊戲專有名詞（如 `Super Compactor 3000`、`Hyperion`、`T11 Slime Minion`）及台灣玩家中文俗稱（如「巨劍」、「海神」、「超級壓縮機 3000」、「史萊姆苦工」），純英文提問自動以英文回覆。
- **本機一鍵啟動與優雅關機**
  - 內建 `start_app.bat` 自動檢查環境、延遲開啟瀏覽器；點擊網頁右上角「**關閉伺服器**」即可安全停止背景任務、釋放 `8000` port，並以 `exit code 0` 自動關閉黑色終端機視窗。

---

## 系統架構與技術棧

```text
[ Web 前端儀表板 ] (HTML5 / CSS3 / Vanilla JS)
       │  (Fetch JSON / 輪詢 /api/status / 同源圖示代理)
       ▼
[ FastAPI + Uvicorn 後端 ] ◄═══════════════════╗
       │                                        ║ 背景獨立排程
       ▼                                        ║ (BZ 60s / AH 90s)
[ LLM Agent (aisuite[groq]) ]        [ 記憶體快照快取 Local Cache ]
       │  openai/gpt-oss-120b                   ║ (Atomic Swap + NBT 解碼)
       │  (意圖辨識 / ID 正規化 / 工具調用)      ║
       ▼                                        ▼
[ Python 工具庫 (backend/tools/) ] ═══ [ 外部與離線資料源 ]
   ├── search_item_id()                 ├── Hypixel 官方 v2 API (Bazaar / AH / Items)
   ├── get_bazaar_price()               ├── recipes_index.json (NEU-REPO 預處理)
   ├── calc_crafting_profit()           ├── minion_stats.json (官方 NPC 回收價校準)
   ├── calc_minion_profit()             └── icon_map.json + static/icons/ (官方材質包)
   └── fetch_official_icon()
```

| 層級 | 技術 / 套件 | 用途 |
| :--- | :--- | :--- |
| 前端介面 | `HTML5`, `CSS3`, `Vanilla JS` | 深色高對比儀表板、Markdown 表格渲染、CSS `mask-image` 附魔流光、可展開 Tool-Use 紀錄 |
| 後端服務 | `Python 3.10+`（實測 `3.12`）, `FastAPI`, `Uvicorn` | 非同步 REST API、背景快取排程、同源原版貼圖代理、本機安全關機端點 |
| AI 代理人 | `aisuite[groq]`, `Groq API` (`openai/gpt-oss-120b`) | 跨語言 Tool-Use 呼叫、參數型別防呆、Payload 壓縮與 413/429 友善處理 |
| 資料與解析 | `httpx`, `nbtlib`, `Pillow`, `pydantic`, `python-dotenv` | 併發抓取 AH 分頁、NBT 解碼、動態貼圖首格裁切與設定驗證 |

---

## 操作介面截圖預覽

### 1. `Super Compactor 3000` 合成套利分析與附魔紫光
![Super Compactor 3000 套利主畫面與附魔流光](screenshots/01a_sc3000_main.png)

### 2. 可展開 `AI Tool-Use 執行紀錄`（驗證零幻覺計算）
![Super Compactor 3000 Tool-Use 執行紀錄](screenshots/01c_sc3000_trace2.png)

### 3. `Hyperion` Auction House 合成成本拆解與官方材質圖示
![Hyperion AH 合成細項與建議](screenshots/02b_hyperion_ah.png)

### 4. 多輪上下文追問（自動鎖定最貴原料 `Necron's Blade`）
![Hyperion 多輪追問範例](screenshots/03_multiturn_followup.png)

### 5. `T11 Slime Minion` 300 萬預算最佳化、回本天數與 `Free Will` 風險卡片
![T11 Slime Minion 300 萬預算與 Free Will 卡片](screenshots/04a_minion_main.png)

### 6. 預算超支提示徽章（`BUDGET EXCEEDED` 與 `free_will_risk`）
![Minion 預算超支 Tool-Use 紀錄](screenshots/04c_minion_budget_trace.png)

### 7. 純英文即時查價與 `Enchanted Cobblestone` 紫色流光
![英文即時查價與 Enchanted Cobblestone 流光](screenshots/05_english_glint.png)

### 8. 無效物品與 AH 共用 ID（`PET`）防呆
![無效物品與 PET 共用 ID 防呆](screenshots/06a_guardrail_invalid.png)

---

## 本機實測與 API Key 說明

1. **為何專案不含 `.env`**：為遵守資安規範（且 GitHub 與 API 平台會自動偵測並撤銷公開儲存庫中的金鑰），本專案未上傳含真實金鑰的 `.env`，僅提供 `.env.example` 範本。
2. **免費取得 Groq API Key（約 1 分鐘）**：若需於本機實際測試，請前往 [Groq Console](https://console.groq.com) 免費註冊帳號並建立 API Key，將根目錄 `.env.example` 複製改名為 `.env`，把金鑰貼入 `GROQ_API_KEY=` 後雙擊 `start_app.bat` 即可一鍵啟動。
3. **免費額度備援模型提示**：預設模型為 `groq:openai/gpt-oss-120b`；若測試時遇到免費方案單日限流，可直接在 `.env` 將 `GROQ_MODEL` 改為 `groq:qwen/qwen3.8-27b` 或 `groq:openai/gpt-oss-20b` 並重啟伺服器。
4. **免安裝快速檢視**：若不方便設定本機環境，可直接觀看頁首的 **[YouTube 實機展示影片](https://youtu.be/lfgiv0VsX5I)** 與上方實測截圖。

---

## 本機快速啟動指南（Windows）

> 專案已內建預處理完成之輕量索引（`backend/data/*.json`）與官方材質圖示（`backend/static/icons/*.png`），下載後無須額外取得龐大的 `raw_assets/` 即可直接執行。

### 1. 前置需求
- **Python 3.10+**（建議 Python 3.12）
- 一組有效的 **Groq API Key**（可至 Groq Console 免費申請）

### 2. 建立虛擬環境並安裝套件
在專案根目錄開啟 PowerShell 或終端機：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 3. 設定環境變數（`.env`）
將範本複製為 `.env`，並填入您的真實 Groq API Key：

```powershell
Copy-Item .env.example .env
```

編輯 `.env`：
```env
GROQ_API_KEY=your_groq_api_key_here
GROQ_MODEL=groq:openai/gpt-oss-120b
```

### 4. 一鍵啟動與安全關閉
- **啟動**：直接雙擊專案根目錄的 **`start_app.bat`**（會自動檢查 `.venv` 與 `.env`、啟動伺服器，並於約 3 秒後自動開啟瀏覽器 `http://127.0.0.1:8000`）。
  - 首次啟動需約 15–30 秒完成 Hypixel Bazaar 與 AH 快取暖機，右上角亮起綠燈「**快取就緒**」即可開始查詢。
  - 若欲手動啟動：
    ```powershell
    .\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
    ```
- **關閉**：點擊網頁右上角 **「關閉伺服器」** 按鈕並確認，後端會安全停止背景排程、釋放 `8000` port，終端機視窗亦會自動關閉。

---

## 專案目錄結構

```text
.
├── backend/
│   ├── main.py                  # FastAPI 進入點、背景排程、貼圖代理與優雅關機端點
│   ├── cache.py                 # Hypixel Bazaar / AH 非同步快取（NBT 解碼 + Atomic Swap）
│   ├── agent.py                 # aisuite[groq] Agent、Tool Schema、Payload 壓縮與滑動視窗
│   ├── tools/
│   │   ├── market_tools.py      # search_item_id, get_bazaar_price, calc_crafting_profit
│   │   ├── minion_tools.py      # calc_minion_profit（加成、建置成本、回本天數、預算模式）
│   │   └── icon_tools.py        # fetch_official_icon（三層 Fallback + glint 標記）
│   ├── data/                    # 預處理輕量 JSON（recipes_index, icon_map, minion_stats）
│   └── static/icons/            # 1,487 張官方材質包 PNG 與預設佔位 SVG（vanilla_cache 不進版控）
├── frontend/
│   ├── index.html               # 主儀表板頁面與推薦提問列
│   ├── style.css                # 深色高對比樣式、CSS mask-image 附魔紫光與進場動畫
│   └── app.js                   # 狀態同步輪詢、Markdown 渲染、卡片與 Tool-Use 紀錄面板
├── scripts/
│   └── build_assets.py          # 從 raw_assets/ 與 Hypixel Items API 重建靜態索引之腳本
├── screenshots/                 # 介面展示截圖
├── tests/                       # Phase 2–4.5、關機與 4 層自動化 QA 測試腳本
├── start_app.bat                # Windows 一鍵啟動腳本
├── requirements.txt             # Python 依賴清單
├── .env.example                 # 環境變數範本（不含真實金鑰）
├── .gitignore                   # 排除 .env、.venv、raw_assets、vanilla_cache 等檔案
└── hypixel_skyblock_ai_agent.md # 原始專案企劃規格書
```

> 若未來想自行更新靜態配方或材質包，可將 NEU-REPO 物品 JSON 與 Hypixel 官方材質包放入 `raw_assets/` 後執行 `.\.venv\Scripts\python.exe scripts\build_assets.py`。

---

## 核心工程優化與測試紀錄

1. **自動化測試與 QA 覆蓋**：
   - `tests/test_qa_suite.py`（4 層共 **61 項測試**，涵蓋極端輸入邊界、50 筆 PNG 完整性、FastAPI 驗證與 20 併發壓測、6 組刁鑽／多輪／防呆 LLM 情境、前後端 DOM/JSON 契約與依賴完整性）：**61 / 61 通過**。
   - `tests/test_phase4_5.py`（附魔 `glint` 精準度、同源貼圖代理路徑穿越防護、進階 Minion 情境與真實 Groq 對話）：**全數通過**。
   - `tests/test_shutdown_and_ux.py`（非本機 `403` 防護、優雅關機退出碼 `0` 與 `8000` port 釋放）：**全數通過**。
2. **解決 Groq `8,000` TPM 單次請求上限（HTTP `413`）**：
   - 保留完整原始資料給前端卡片與 Tool-Use 面板，另外實作 `_compact_tool_result_for_llm()` 與緊湊 JSON 序列化，將單份 `calc_minion_profit(max_budget=3M)` 由 `7,430` 字元壓縮至 **`1,485` 字元（-80.0%）**；`SYSTEM_PROMPT` 縮減 **-53.3%**、`TOOL_SCHEMAS` 縮減 **-41.9%**，並搭配最近 2 輪（4 則）滑動視窗與舊助理訊息截斷。
   - 實測連續 4 題不清空對話（含 `Free Will`＋300 萬預算雙工具呼叫），單次請求峰值由原本超限的 `8,310` tokens 降至 **`1,726`–`2,689` tokens**，保留 3 倍以上安全裕度。
3. **本機優先架構考量（Local-First）**：
   - 考量 Hypixel `/v2/skyblock/auctions` 每次需併發抓取約 44–45 頁（4 萬餘筆拍賣）並即時執行 Gzip + NBT 解碼，部署在受限的免費雲端環境容易面臨冷啟動超時、記憶體不足、共用出口 IP 被 Hypixel API 限流，以及無法長期穩定維護記憶體快取等問題；因此本專案採用本機背景快取架構，並搭配 `start_app.bat` 與網頁端「關閉伺服器」提供零門檻的桌面級操作體驗。
