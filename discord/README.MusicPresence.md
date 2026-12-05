# 音樂 Rich Presence（實驗性）

使用者用 Bot 聽音樂時，會在他自己的 Discord 個人檔案顯示「正在聆聽」的歌曲、歌手、封面與進度。

> ⚠️ **這個功能使用 Discord 未公開、實驗性的 Headless Session API**（`/users/@me/headless-sessions`）。
> Discord 沒有提供正式文件，端點、欄位或權限隨時可能改變或停用。預設為關閉；正式開放前請先依照
> 「[正式啟用前的實機驗證](#正式啟用前的實機驗證)」用測試帳號確認。功能失效時只會停止更新動態，不會影響音樂播放。

實作在 `music_presence.py`，`Music.py` 只負責在播放事件發生時通知它，以及提供指令與按鈕。

## 運作方式

1. 第一次有人在語音頻道聽 Bot 放歌時，Bot 在音樂文字頻道發一則簡短說明，附「連結 Rich Presence」按鈕。
   每位使用者（跨伺服器）只會被提到一次，重啟後也不會重發；用斜線指令點歌的人則改收私人（ephemeral）說明。
2. 按下按鈕後，只有按的人看得到後續畫面：先說明會取得哪些權限，按「開始授權」才會向 Discord 申請
   一組**只屬於這個人**的裝置授權碼（OAuth2 Device Authorization）。
3. 使用者在 Discord 授權頁面輸入代碼並同意。Bot 會檢查：
   * 授權範圍包含 `identify` 與 `sdk.social_layer_presence`；
   * 授權的 application 與設定相符；
   * 完成授權的 Discord 帳號就是按按鈕的人（不符時拒絕並丟棄權杖）。
4. 連結成功後，只要使用者在 Bot 所在的語音頻道收聽（未拒聽），Bot 就會建立並更新他的 Headless Session；
   離開頻道、拒聽、播完、停止或 Bot 離開時會刪除。

同一位使用者同時在多個伺服器的語音狀態只會以他「目前所在的語音頻道」為準，舊伺服器遲到的事件不會覆蓋或刪除新的動態。

## 指令

因為 `/音樂`（`/music`）已經有 25 個子指令（Discord 上限），Rich Presence 使用獨立的指令群組：

| 指令 | 說明 |
| --- | --- |
| `/音樂動態 連結`（`/music-presence link`） | 顯示說明並開始私人授權流程，也可用來重新連結 |
| `/音樂動態 狀態`（`status`） | 查看連結狀態、是否啟用與目前顯示的內容 |
| `/音樂動態 停用`／`啟用`（`disable`／`enable`） | 暫停或恢復顯示，不需要重新授權 |
| `/音樂動態 解除連結`（`disconnect`） | 清除目前的動態並刪除 Bot 保存的權杖 |

所有回覆都是 ephemeral。指令與說明文字支援繁中、英文與日文。

## 設定（`config.json`）

| 鍵 | 預設 | 說明 |
| --- | --- | --- |
| `music_presence_enabled` | `false` | 總開關。關閉時所有掛鉤都是 no-op，不會發出任何 Presence 請求；執行中改成關閉會在下一次保活檢查（最多約 30 秒）清掉現有動態。 |
| `music_presence_application_id` | `0` | 用來申請授權的 Discord application。`0` 表示使用 Bot 本身的 application。 |
| `music_presence_client_secret` | `""` | 該 application 的 client secret。留空且 application 就是 Bot 本身時，沿用網站 OAuth 的 `client_secret`；兩者都沒有時以 public client 方式（表單帶 `client_id`）呼叫。 |
| `music_presence_encryption_key` | `""` | 加密權杖用的 32 bytes 金鑰（urlsafe base64）。建議改用環境變數 `MUSIC_PRESENCE_ENCRYPTION_KEY`，環境變數優先。**沒有有效金鑰時功能不會啟動。** |
| `music_presence_activity_type` | `2` | 活動類型，`2` = Listening。若實測 Discord 不接受，改成 `0`（Playing）。 |
| `music_presence_activity_name` | `""` | 活動名稱，留空使用 Bot 名稱。 |
| `music_presence_keepalive_seconds` | `600` | 內容沒變時多久重送一次以延長 Session。Headless Session 約 20 分鐘過期，允許範圍 60–1080 秒。 |
| `music_presence_max_concurrency` | `4` | 同時進行的 Presence 請求上限（背景 worker 數）。 |
| `music_presence_revoke_mode` | `"separate_app_only"` | 解除連結時是否向 Discord 撤銷授權，見下方〈撤銷策略〉。 |

產生加密金鑰：

```sh
python -c "import base64,os;print(base64.urlsafe_b64encode(os.urandom(32)).decode())"
```

## 部署

1. 安裝新的相依套件：`pip install -r requirements.txt`（新增 `cryptography`）。
2. 產生加密金鑰，設定到 Bot 程序的環境變數 `MUSIC_PRESENCE_ENCRYPTION_KEY`（或 `music_presence_encryption_key`）。
   金鑰不要放進版本控制，也不要和 `client_secret`、`flask_secret_key` 共用。
3. 決定使用哪個 application：
   * **Bot 本身的 application**（預設）：不用額外設定，但解除連結時預設不撤銷授權（見下方）。
   * **專用 application**：在 Developer Portal 建立，填入 `music_presence_application_id` 與
     `music_presence_client_secret`。授權頁面會顯示這個 application 的名稱與圖示。
4. 先在測試環境完成〈正式啟用前的實機驗證〉，再把 `music_presence_enabled` 設為 `true` 並重新啟動。
5. 同步斜線指令，讓 `/音樂動態` 出現。

`config_version` 已升到 37，啟動時會自動補上新的設定鍵（預設關閉）。

## 正式啟用前的實機驗證

自動化測試全部使用模擬的 HTTP 回應（見下方〈測試〉），**不能證明** Discord 正式環境接受這些請求。
請用一個測試帳號實際走一次並確認：

- [ ] 裝置授權可以完成，`/oauth2/@me` 回傳的 scopes 包含 `sdk.social_layer_presence`。
- [ ] 建立 Session 回傳 200 並附 `token`，個人檔案顯示為「正在聆聽」（type 2）。若被拒絕或顯示不正確，把 `music_presence_activity_type` 改成 `0`。
- [ ] 歌名、歌手、封面（外部圖片網址）與進度條正確；暫停時沒有倒數；直播只顯示經過時間。
- [ ] 帶 `token` 更新同一個 Session 不會出現第二個動態；刪除回傳 204 且動態立即消失。
- [ ] 不重送的情況下，Session 大約多久過期（目前假設約 20 分鐘，保活預設 10 分鐘）。
- [ ] 解除連結後，網站登入與 Explore Activity 仍可正常使用。

若 Discord 拒絕某些欄位（HTTP 400），程式會依序拿掉 `status_display_type`／`details_url`、封面、時間戳記後重試；
多位使用者都遇到時會整體降級並在 log 留下警告，方便之後調整。

## 錯誤處理

| 情況 | 處理 |
| --- | --- |
| Access token 過期（401） | 自動用 refresh token 換新並重試一次，不通知使用者。新的 refresh token 會立即加密存檔。 |
| Refresh token 被撤銷／失效（`invalid_grant`）、授權範圍不足、權杖無法解密 | 標記為「需要重新連結」，刪除保存的權杖，停止重試，並**只通知一次**（先私訊，失敗才在音樂頻道提及本人）。通知附「重新連結」按鈕，跨伺服器、同時多個事件與重啟後都不會重發。 |
| HTTP 429 | 遵守 `retry_after`（含全域限制），不視為授權失效。 |
| 網路錯誤、逾時、HTTP 5xx | 指數退避後重試，不視為授權失效。 |
| Headless Session 本身過期 | 自動重新建立，不影響授權。 |
| `invalid_client`（client secret 錯誤） | 視為設定問題：暫停 OAuth 相關請求 30 分鐘並寫 log，不要求使用者重新連結。 |
| 403，但授權本身仍有效 | 視為 Discord 端限制：暫停所有 Presence 更新 30 分鐘。 |
| 端點回傳 404（端點被移除） | 暫停所有 Presence 更新 6 小時並寫 log。 |
| 連最精簡的內容都被拒絕（400） | 暫停所有 Presence 更新 30 分鐘並寫 log。 |

所有 Presence 請求都在固定數量的背景 worker 中執行；播放事件只會更新記憶體中的快照並排程，
**不會在持有伺服器播放鎖的時候發出任何外部請求**，Presence 出錯也不會中斷播放。

## 資料處理

* 資料存在 Bot 的 SQLite 資料庫（`data.db`）的 `music_presence_users` 資料表，以使用者為單位、全域共用，
  與網站登入的 OAuth 資料、伺服器設定分開。
* Access token、refresh token 與 Headless Session token 以 AES-256-GCM 加密後保存，並綁定使用者 ID 與用途
  （無法把一位使用者的密文搬給另一位使用）。
* 只使用 `identify` 確認帳號身分，以及更新正在收聽的動態。**不會**讀取或修改好友關係、不會發送邀請，也不使用其他社交功能。
  Discord 把 Rich Presence 權限和社交權限綁在一起，授權畫面上會看到較多項目，說明畫面會向使用者解釋。
* log 不包含權杖、授權碼或伺服器資訊；像權杖的字串會被遮蔽，也不會送進伺服器的日誌頻道。
* 授權碼與啟用網址只出現在使用者自己的 ephemeral 訊息；公開訊息只有說明與按鈕。
* 更換加密金鑰會讓既有的權杖無法解密，所有使用者下次收聽時會收到一次重新連結通知。

### 撤銷策略

撤銷（`/oauth2/token/revoke`）會讓**該 application 發給這位使用者的所有權杖**失效。
如果 Presence 和網站登入、Explore Activity 共用 Bot 的 application，撤銷會一併登出那些功能，因此：

| `music_presence_revoke_mode` | 行為 |
| --- | --- |
| `separate_app_only`（預設） | 只有使用專用 application 時才撤銷；共用時只刪除本地權杖，並告知使用者可到「使用者設定 → 已授權的應用程式」自行移除。 |
| `always` | 一律撤銷。 |
| `never` | 從不撤銷，只刪除本地權杖。 |

## 已知限制

* 實驗性 API，Discord 可能在沒有通知的情況下改變行為。
* Bot 當機或被強制終止時無法刪除 Session，動態最多會殘留到 Session 過期（約 20 分鐘）。正常關機會先清除。
* 播放位置來自 Lavalink 的定期回報，跳轉、暫停或變速後約 7 秒會再校正一次進度。
* 每位使用者同一時間只會顯示一個伺服器的音樂。
* 機器人與拒聽（deafen）中的成員不會被視為聽眾。

## 測試

```sh
cd discord
py -3 -m pytest tests/test_music_presence.py tests/test_music_session.py tests/test_music_restore.py -q
```

`tests/test_music_presence.py` 以假的 Discord 傳輸層模擬所有端點，涵蓋授權流程、權杖更新、
重新連結通知、播放事件整合、跨伺服器事件與資料保護等情境。這些都是**模擬測試**；
它們驗證的是本專案的邏輯，不代表 Discord 正式環境接受這些請求。
