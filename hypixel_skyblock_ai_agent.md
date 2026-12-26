# 專案規格書：Minecraft Hypixel Skyblock 經濟套利與產線規劃 AI Agent

> **文件用途**：本文件為期末專題之完整技術企劃與系統規格書，供開發團隊與 AI 輔助開發工具（如 LLM Coding Agents）作為系統設計、API 串接與程式碼實作之核心參考。

---

## 1. 專案動機與痛點 (Motivation & Pain Points)

Hypixel Skyblock 擁有極度複雜且動態的虛擬經濟體系，主要由 **Bazaar（原物料市場）** 與 **Auction House（拍賣場）** 組成。玩家在進行「市場套利（Flipping）」或「最佳化 Minion（自動採集機器人）產線」時，面臨以下三大痛點：

1. **資訊破碎與時效性落差**：市場價格波動劇烈，玩家需頻繁在遊戲內、查價網站與 Wiki 間切換，手動計算往往錯失最佳交易時機。
2. **Minion 利益配套計算繁瑣**：Minion 產線不僅牽涉基礎產速，更包含燃料加速、升級配件（如 Corrupt Soil、Diamond Spreading）以及銷售通路（Bazaar 市價 vs. NPC 系統保底回收價）的動態博弈，手動計算極易出錯。
3. **語言隔閡與視覺認知錯亂**：現有工具多僅支援英文物品名稱，且遊戲中名稱相近的物品繁多，若缺乏官方統一的圖示輔助，玩家極易買錯或查錯目標。

---

## 2. 系統架構與技術堆疊 (System Architecture & Tech Stack)

本系統捨棄傳統的一體化腳本（如 Colab / Gradio），採用業界標準的 **前後端分離 (Frontend-Backend Separation)** 架構，並結合 **LLM Tool-Use** 機制確保運算精確度。

### 技術堆疊 (Tech Stack)
* **前端介面層 (Frontend)**：`HTML5`, `CSS3`, `JavaScript (Vanilla JS / Fetch API)`
  * 自訂義玩家互動儀表板（Dashboard），包含對話式代理人介面、利潤數據視覺化區塊與官方物品圖示渲染。
* **後端伺服器層 (Backend)**：`Python 3.10+`, `FastAPI`, `Uvicorn`, `requests`
  * 負責路由管理、背景定時快取（Local Cache）、核心收益演算法運算與靜態圖片資源服務。
* **AI 決策核心 (LLM Agent)**：`aisuite[groq]`, `Groq API`
  * 採用 Tool-Use 架構。**嚴格限制 LLM 僅負責「自然語言意圖辨識、中翻英正規化、決定呼叫的 Tool 與參數」**，絕不直接進行複雜數學運算。
* **資料來源層 (Data Sources)**：
  * **動態數據**：Hypixel 官方 API（Bazaar & Auction House 即時交易資料）。
  * **靜態配方**：NotEnoughUpdates (NEU) Repository（物品合成配方 JSON 與客製化頭顱 Base64 編碼）。
  * **視覺資源**：Hypixel Skyblock 官方伺服器材質包（Official Server Resource Pack）。

### 全域系統架構概念圖 (System Architecture)
```text
[ 玩家 Web 前端 ] (輸入中/英文指令 / 檢視套利數據 / 確認官方圖示)
       │
       │ (非同步 JSON 請求 via Fetch API)
       ▼
[ Python FastAPI 後端 ] ◄════════════════════╗
       │                                     ║
       │ (傳遞提示詞與工具列表)              ║ 背景定時更新
       ▼                                     ║ 防止 API Rate Limit
[ LLM Agent (Groq) ]                 [ 記憶體快取 Local Cache ]
       │                                     ║
       ├── 1. 意圖辨識 (NLP)                 ║
       ├── 2. 中翻英 ID 正規化               ║
       └── 3. 決定呼叫的 Tool 及參數         ║
       │                                     ║
       ▼                                     ▼
[ 自訂 Python 工具庫 (Tools) ] ═════ [ 外部資料源 (APIs & Assets) ]
   ├── get_bazaar_price()       ◄──► Hypixel 官方即時 API
   ├── calc_crafting_profit()   ◄──► NEU 靜態配方 JSON
   ├── calc_minion_profit()     ◄──► Minion 基礎數據庫
   └── fetch_official_icon()    ◄──► 官方伺服器材質包 / 3D 頭顱解析
```

---

## 3. 核心功能與演算法邏輯 (Core Features & Logic)

### 3.1 即時物價與跨市場套利分析 (Flipping Calculator)
* **使用情境**：玩家輸入「幫我算現在買材料做 Super Compactor 3000 會賺錢嗎？」
* **執行邏輯**：
  1. LLM 將「Super Compactor 3000」正規化為官方 Item ID (`SUPER_COMPACTOR_3000`)。
  2. 呼叫 `calc_crafting_profit()`，讀取 NEU 配方樹，遞迴計算所有基礎原料於 Bazaar 的總成本。
  3. 比對成品於 Bazaar 或 Auction House 的最低直購價（Lowest BIN），扣除對應手續費（如 1% 稅金）後，回傳淨利潤與投報率（ROI）。

### 3.2 Minion 產線最佳化與通路決策 (Minion Optimizer)
* **使用情境**：玩家詢問「我有 11 階史萊姆 Minion，該怎麼配最賺？」
* **演算法決策流程**：
```text
使用者提問 ──> [LLM 萃取關鍵字] (例: minion_type="SLIME", tier=11)
                   │
                   ▼
[ Python: calc_minion_profit() 窮舉演算法 ]
  │
  ├──> 1. 計算真實產速: 基礎動作秒數 ÷ (1 + 燃料加速百分比)
  ├──> 2. 計算產物與副產物:
  │        ├── 若裝備 Diamond Spreading -> 每 10 次動作額外產出 1 顆鑽石
  │        └── 若裝備 Corrupt Soil -> 產物替換/新增 Corrupt Fragment 與 Sulphur
  │
  └──> 3. [ 動態銷售通路博弈機制 ]
           ├── 計算 A 方案 (賣 Bazaar): 抓取即時買單市價 × (1 - 0.01 稅金)
           ├── 計算 B 方案 (賣 NPC): 查詢 NPC 原始回收價 × 0.9 (假設裝備 Enchanted Hopper 掛機)
           └── 比較 max(A, B)：自動判定應「手動收成放 Bazaar」或「插漏斗全自動賣 NPC」
                   │
                   ▼
[ 回傳絕對精確數值與最佳配置組合給 LLM ] ──> 生成自然語言建議
```

---

## 4. UI/UX 與在地化體驗升級 (Localization & UX)

### 4.1 跨語言意圖辨識 (Cross-lingual NLP)
* **設計目標**：打破語言隔閡，支援台灣玩家使用中文俗稱或全稱（如「巨劍」、「終界珍珠」、「史萊姆苦工」）。
* **實作方式**：在 LLM 的 System Prompt 中明確規範「翻譯正規化」步驟。LLM 在呼叫任何 Python Tool 之前，必須先將中文名詞精準映射為 Hypixel Skyblock 官方英文 Item ID（如 `GIANT_SWORD`、`ENDER_PEARL`），省去傳統維護龐大中英對照字典的成本。

### 4.2 官方物品圖示動態渲染 (Official Item Icon Rendering)
* **設計目標**：確保未安裝第三方模組的純淨版玩家，也能獲得 100% 與遊戲內一致的視覺確認體驗。
* **實作方式**：
  1. **官方伺服器材質映射**：於後端 `/static/icons/` 目錄匯入 **Hypixel Skyblock 官方伺服器材質包 (Official Server Resource Pack)** 的圖檔。當檢索到對應 Item ID 時，直接回傳官方客製化材質圖片 URL 供前端渲染。
  2. **動態頭顱解析 (Custom Skulls)**：針對以客製化玩家頭顱呈現的特殊物品，後端讀取 NEU JSON 中的 `texture` Base64 編碼，解析出材質 Hash 後，透過頭像渲染服務（如 `mc-heads.com`）於前端動態顯示 3D 物品圖示。

---

## 5. 預期技術挑戰與防呆機制 (Challenges & Fallbacks)

| 挑戰項目 | 問題描述 | 系統防呆與解法 |
| :--- | :--- | :--- |
| **API Rate Limit 與龐大 JSON** | Hypixel Bazaar API 回傳的 JSON 體積龐大，若每次前端查詢都直接請求官方 API，將導致高延遲與 IP 遭封鎖。 | **背景快取機制 (Local Cache)**：FastAPI 啟動背景排程（Background Task），每 60 秒向 Hypixel API 抓取一次全域物價並存入記憶體字典中。所有 Tool 查詢皆直接讀取記憶體快取。 |
| **LLM 數值計算幻覺** | 大型語言模型在處理大量材料乘除法、百分比加速與稅率扣除時極易算錯。 | **職責嚴格分離 (SoC)**：強制規定 LLM 僅能做語意理解與參數萃取；所有算術邏輯皆封裝於 Python 函數中執行，LLM 僅負責解讀並潤飾 Python 回傳的精確結果。 |

---

## 6. 開發參考：建議目錄結構與核心 Tool 介面 (For AI Developers)

### 建議專案目錄結構
```text
skyblock-ai-agent/
├── backend/
│   ├── main.py                 # FastAPI 進入點、API 路由與背景快取排程
│   ├── agent.py                # aisuite / Groq LLM 初始化、System Prompt 與 Tool-Use 迴圈
│   ├── cache.py                # Hypixel Bazaar / AH 記憶體快取管理
│   ├── tools/
│   │   ├── market_tools.py     # get_bazaar_price, calc_crafting_profit
│   │   ├── minion_tools.py     # calc_minion_profit (含通路博弈演算法)
│   │   └── icon_tools.py       # fetch_official_icon (材質包映射與 Base64 解析)
│   └── data/
│       ├── neu_recipes/        # NEU 靜態配方 JSON 庫
│       ├── minion_stats.json   # Minion 基礎秒數、產物與 NPC 回收價表
│       └── official_icons/     # 官方伺服器材質包解壓縮圖檔
├── frontend/
│   ├── index.html              # 玩家互動儀表板主畫面
│   ├── style.css               # 響應式深色遊戲風格 UI 樣式
│   └── app.js                  # Fetch API 串接、對話框與物品圖示動態渲染
└── requirements.txt            # fastapi, uvicorn, aisuite[groq], requests, pydantic
```

### 核心 Python Tool 簽章設計 (Tool Signatures)
```python
def get_bazaar_price(item_id: str) -> dict:
    """從記憶體快取查詢指定官方 Item ID 的 Bazaar 即時買賣價與交易量。"""

def calc_crafting_profit(item_id: str, sell_to: str = "BAZAAR") -> dict:
    """讀取 NEU 配方樹，計算製作該物品的原料總成本、成品市價、手續費與淨利潤。"""

def calc_minion_profit(minion_type: str, tier: int, fuel: str = "AUTO", upgrades: list[str] = None) -> dict:
    """窮舉或計算指定 Minion 的最佳配置，動態比價 Bazaar (扣1%稅) 與 NPC (0.9折價)，回傳每日預期收益與建議通路。"""

def fetch_official_icon(item_id: str) -> str:
    """回傳該物品對應的官方材質包靜態圖片路徑，或解析後的 3D 頭顱圖片 URL。"""
```