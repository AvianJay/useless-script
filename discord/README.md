# 我的 discord bot
就是一些答辯。

[邀請我的機器人awa](https://discord.com/oauth2/authorize?client_id=1048398804359061585)

## Owner 熱／冷更新

維持原本的啟動方式：在 `discord/` 下執行 `python all.py`。冷更新和 `!restart` 共用同一套流程：完成關閉前任務後執行 `restart_command`，再關閉舊 Bot。若未設定重啟指令，關閉後需手動啟動。

以下以 `!` 為前綴，只有 owner 能用。**手動觸發**，不會在背景定期部署。

| 指令 | 行為 |
| --- | --- |
| `!update check` | Fetch 上游，預覽 commit、更新方式和受影響的 extension 或需冷更新的原因，不改工作目錄。 |
| `!update` | 自動選擇熱／冷更新。已是最新版且執行版本一致時不重啟。 |
| `!update hot` | 僅允許熱更新；需要重啟時不套用。 |
| `!update cold` / `!restart` | 檢查上游並強制重啟，即使沒有新 commit。 |
| `!restart local` | 不抓取或合併 Git，直接以本機版本重啟。 |
| `!shutdown` | 執行關閉任務後停止，不要求重啟。 |

```mermaid
flowchart TD
    A[Fetch 並鎖定上游 commit] --> B[分析 discord/ 差異與 Python 語法]
    B --> C{能否熱更新？}
    C -->|可以| D[Fast-forward 並重載受影響的 extensions]
    D --> F{連線、Cogs、指令及監聽器正常？}
    F -->|成功| G[更新執行版本]
    D -->|重載失敗| H[回滾 Git 與已重載的 extensions]
    F -->|失敗| H
    C -->|不行| E[確認新設定並 fast-forward]
    E --> J[沿用 restart 的關閉前任務]
    J --> I[執行 restart_command 並關閉舊 Bot]
```

- 僅從目前分支設定的可信上游部署；只有 fast-forward 且無已追蹤檔案的未提交變更時才套用。**Git 操作以整個 repo 為單位**，是否需重啟則依 `discord/` 判斷。抓取失敗、版本分歧、設定確認逾時不會先執行關閉任務。
- `AutoPublish`、`Bazi`、`BotCustomizer`、`FakeUser`、`StickyRole` 已使用 extension。只有已載入且介面、裝飾器、初始化等不變的實作變更才可熱重載，不需重新同步斜線指令。測試、文件、單純版本號變動不需重載。其他模組、共用程式、語系、依賴與指令結構等變更保守走冷更新；依賴需另行安裝。
- 新增可熱更新模組前，移除匯入時的註冊，改用 `async def setup(client)`，確認沒有外部持有的舊參照、背景服務或永久 View，再加入 `bot_updates.HOT_EXTENSIONS`。不要直接對舊模組呼叫 `importlib.reload()`。
- 若回滾時 HEAD、分支或工作目錄已被更動，會停止自動回滾並提示原 commit。請人工核對並還原後再 `!restart local`。冷啟動失敗不會自動降版。

## 音樂節點

使用 `lava-lyra~=2.2.4`，需要 Python ≥ 3.12、Lavalink ≥ 4.2.0 或 NodeLink ≥ 3.2.0。
Lyra 會從伺服器的 `/v4/info` 自動辨識 NodeLink，不需要傳入 `nodelink=True`。
參考 [Lyra 2.2.4 節點實作](https://github.com/ParrotXray/lava-lyra/blob/v2.2.4/lava_lyra/pool.py)。

`config.json` 保留 `lavalink_nodes`，另可加入 `nodelink_nodes`；兩者共用節點池、搜尋和自動備援。
啟動時會自動補上空的 `nodelink_nodes`。將以下設定合併到 `config.json`，填入自己的節點資訊：

```json
{
    "nodelink_nodes": [
        {
            "id": "NODELINK_MAIN",
            "host": "localhost",
            "port": 2333,
            "password": "YOUR_NODE_PASSWORD",
            "name": "NodeLink",
            "secure": false,
            "lyrics": false,
            "search": true,
            "fallback": true
        }
    ]
}
```

只使用 NodeLink 時可將 `lavalink_nodes` 設為 `[]`。兩個清單中的 `id` 必須唯一；
省略時分別產生 `NODE_0`、`NODELINK_0` 等識別碼。`host` 填主機名稱或 IP，不含協定與連接埠；
HTTPS / WSS 節點使用 `secure: true`。
`lyrics`、`search`、`fallback` 可依節點調整，預設分別為 `false`、`true`、`true`；
歌詞與進階搜尋需要伺服器支援，自動備援需要至少兩個可用節點。

在 `discord/` 執行 `python -m pip install -U "lava-lyra~=2.2.4"` 後重啟機器人。

## Discord 網址預覽

首頁、`/docs`、`/privacy-policy` 與 `/terms-of-service` 會在 HTML 中直接輸出
Components V2 分享卡片，同時提供 Open Graph／Twitter metadata。網站版型不受影響。
卡片沿用網站語言設定，站內按鈕攜帶 `lang`；例如 `/docs?lang=ja` 會產生日文卡片。

- 使用現有 `website_url` 設定指定公開 HTTPS 網址。未設定或網址無效時省略 CV2，保留文字 metadata。
- `/og-image.png` 提供頭像 PNG，快取成功下載；下載最多等待 4 秒，失敗時使用內建圖片，60 秒後可重試。
- CDN／WAF 需允許 Discordbot 匿名取得這四頁及圖片，且不出現 JavaScript 驗證挑戰。
- 部署後以 Discordbot User-Agent 檢查頁面及圖片回應為 `200`，再於 Discord 桌面版與手機版驗收卡片、三語按鈕與快速入門連結。Discord 的網址快取可能延後顯示更新。

依據 [Discord Component Embeds 分支文件](https://github.com/discord/discord-api-docs/blob/anthony%2Fembed-unfurl-components/developers%2Flink-previews%2Fcomponent-embeds.mdx)；預覽規格可能調整，Discord 無法使用 CV2 時仍可使用 OG 預覽。

相關測試（在 `discord/` 執行）：

```powershell
$env:PYTEST_DISABLE_PLUGIN_AUTOLOAD = '1'
py -3 -m pytest tests/test_web_previews.py tests/test_i18n_web.py tests/test_i18n_catalogs.py -q
```

## SocialNotify 社群通知

在伺服器使用 `/social add` 與 `/social list`。操作說明見[社群通知](docs/zh-TW/sections/social-notify.md)。
此模組跟隨 `modules.json` 載入，使用 `database.DB_PATH` 的 SQLite 資料庫。每份資料庫只啟動一個排程程序。
啟用前先備份資料庫。模組會建立 `social_*` 資料表，停用模組會保留資料。

### 逐階段啟用

由營運者在執行環境設定下列變數，再重啟 Yee。未配置的平台不開放新增。請勿把密鑰放進版控、網頁面板或 Discord。

| 功能 | 設定與開放前檢查 |
| --- | --- |
| YouTube 新發布 | `SOCIAL_YOUTUBE_KEY` 使用已啟用 YouTube Data API v3 的金鑰。先在測試環境用公開頻道核對 handle 與 channel ID、首次靜默、兩群分送和重啟去重。 |
| YouTube WebSub（選用） | 啟用 Website，將 `config.json` 的 `website_url` 設為公開 HTTPS 網站根網址。確認 hub 能完成挑戰和續租。正常輪詢約 5 分鐘，租期內約每小時補查，失效後回復正常。 |
| Instagram | 設定 `SOCIAL_IG_ACCOUNT`（已連結 Facebook 粉專的營運方 IG 專業帳號 ID）、`SOCIAL_IG_TOKEN`（Facebook Login 存取權杖）、`SOCIAL_IG_VERSION`（已驗證的 Graph API 版本，含 v 前綴）。先核對 instagram_basic、instagram_manage_insights、pages_read_engagement、Business Manager 額外權限、應用審查和配額。用第三方專業帳號實測 Business Discovery 的 ID、時間戳和 permalink。預設包含所有貼文，確認能可靠取得 media_product_type 後才設 `SOCIAL_IG_REELS=1` 分開篩選。 |
| YouTube 直播 | 額外設 `SOCIAL_YOUTUBE_LIVE=1`。先測試排程延期、開播和下播編輯，量測 feed 涵蓋率與 videos.list 用量。只會追蹤 feed 發現的候選影片。 |
| Twitch | 需要 Website 與公開 HTTPS（443）、`SOCIAL_TWITCH_ID`、`SOCIAL_TWITCH_SECRET`（應用程式 client ID、client secret），以及獨立的 `SOCIAL_EVENTSUB_SECRET`（10–100 個 ASCII 字元的隨機密鑰）。先實測 EventSub 驗簽、重送、立即重開與 Helix 配額。 |

反向代理需轉送 `/api/social/<platform>/<source_id>/<token>`，保留查詢字串、原始 POST 內容與 Twitch 標頭。避免記錄含 token 的路徑。回呼上限 256 KiB，推送只會排入官方 API 重查。
停用回呼前請先移除訂閱並確認上游解除。伺服器管理員無須提供任何平台憑證。

### 投遞與復原

- 保留 Yee 的「讀取訊息歷史」權限，有助於在回應遺失時由最近 50 則訊息核對原文網址與事件。無法確認時標為 `review`，從 `/social list` 選取該訂閱查看提示，再人工核對頻道。
- 停機復原只補近 6 小時，每個訂閱最多 3 則，額外更新合併為無標記摘要。上游清單完全替換時會留下缺口提示。無法回溯已離開清單的貼文。
- `SocialNotify` 的 INFO 日誌包含來源檢查延遲、各投遞狀態筆數及本次啟動累計的 API 請求次數。實際計費單位與剩餘額度請查看供應商後台。
- 在 `discord/` 用 `python -m pytest -q tests/test_social_notify*.py` 執行離線測試。測試使用模擬 API、時鐘和暫存 SQLite，不需要平台憑證或連接 Discord。
