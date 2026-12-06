# ✅ ServerWebVerify — 網頁驗證 管理員

新成員先拿「未驗證」身分組，按個按鈕、用 Discord 登入、過一下 CAPTCHA 才放行。機器人帳號跟一人十隻的分身帳號，通通卡在門口排隊 (｀・ω・´)

| 指令 | 說明 |
| --- | --- |
| `/webverify quick_setup` | 互動式設定精靈（推薦）：CAPTCHA、未驗證身分組（可一鍵建立）、自動分配條件、通知、地區警示、關聯黑名單一路設到好，最後可以直接把驗證按鈕發到頻道 |
| `/webverify setup` | 用預設值建立設定並啟用（Turnstile、最小帳號年齡 7 天、私訊通知）。**會覆蓋現有設定** |
| `/webverify enable` / `/webverify disable` | 開啟或關閉網頁驗證 |
| `/webverify status` | 查看狀態、CAPTCHA、未驗證身分組，以及地區警示與關聯黑名單是否設定完整（只有你看得到） |
| `/webverify set_captcha <captcha_provider>` | 選 CAPTCHA：不使用、Cloudflare Turnstile（預設）或 Google reCAPTCHA |
| `/webverify set_unverified_role <role>` | 指定未驗證身分組 |
| `/webverify create_unverified_role [name]` | 建立未驗證身分組（預設名稱「未驗證成員」），並在所有文字頻道禁止它發訊息、建立討論串 |
| `/webverify autorole <enable> <trigger>` | 設定新成員自動拿到未驗證身分組的條件，見下方「自動分配條件」 |
| `/webverify minage <min_age>` | 「帳號太新」條件的天數門檻（預設 7） |
| `/webverify verify_notify [type] [channel] [title] [message]` | 設定驗證通知怎麼送，見下方「驗證通知」 |
| `/webverify force-verify <user>` | 把成員丟回未驗證，要重新驗證一次 |
| `/webverify start-force-verify <duration>` | 接下來這段時間（例如 `1h`、`30m`）所有新成員都要驗證，不管條件 |
| `/webverify country-alert <enable> <mode> <countries> <channel>` | 設定地區警示 |
| `/webverify manual-check-country [user]` | 查某人（或所有已驗證成員）的驗證地區 |
| `/webverify check_relation <user>` | 查某人的關聯帳號 |
| `/webverify relation_action <user> <action>` | 對某人和他在本伺服器的所有關聯帳號一起執行動作字串，結果公開顯示 |
| `/webverify relation-blacklist add <relation_id>` | 把關聯 ID 加入本伺服器的黑名單 |
| `/webverify relation-blacklist remove <relation_id>` | 從黑名單移除，並清掉它的處置紀錄 |
| `/webverify relation-blacklist list` | 查看黑名單設定與每個關聯 ID 底下有幾個帳號 |
| `/webverify relation-blacklist configure <action> <channel>` | 設定處置動作與報告頻道，並啟用自動處置 |
| `/webverify relation-blacklist disable` | 停用自動處置 |
| `/webverify relation-blacklist scan` | 預覽目前成員中有哪些會被處置，確認後才執行 |
| 右鍵 → 應用程式 →「強制用戶驗證」 | 同 `/webverify force-verify` |
| 右鍵 → 應用程式 →「手動驗證用戶」 | 直接幫成員拿掉未驗證身分組，並私訊通知他 |

> **小提醒：**`/webverify` 預設需要「管理伺服器」權限，兩個右鍵選單預設需要「管理員」權限，都只能在伺服器裡用。會動到成員或看到隱私資料的 `check_relation`、`relation_action`、`manual-check-country`、`force-verify`、`start-force-verify`、`relation-blacklist scan` 一律要「管理員」，只有管理伺服器會被我擋下來。設定也能在[伺服器面板](/panel/)或 `/gettingstarted` 裡改。

## 驗證流程（成員視角）

1. 拿到未驗證身分組後，按私訊或驗證頻道裡的「前往驗證」按鈕。
2. 用 Discord 登入授權。我只要求 `identify`（帳號基本資料），拿不到你的密碼或私訊。
3. 在驗證頁完成 CAPTCHA（伺服器有開的話）。登入後的驗證頁要在 10 分鐘內完成，逾時重按按鈕就好。
4. 通過後我會拿掉你的未驗證身分組，私訊你「驗證成功」。

## 自動分配條件

`/webverify autorole` 決定新成員什麼時候自動拿到未驗證身分組（機器人不算），要先設好未驗證身分組：

| 條件 `trigger` | 什麼時候分配 |
| --- | --- |
| 總是分配 `always` | 每個新成員都要驗證 |
| 帳號太新 `age_check` | 帳號年齡小於 `minage` 天（預設 7） |
| 無驗證紀錄 `no_history` | 從沒在任何使用我的伺服器通過網頁驗證 |
| 帳號曾被標記過 `has_flagged_history` | 出現在 Bot 擁有者維護的標記資料裡 |
| 曾經退出過本伺服器 `left_guild_before` | 我記錄到他以前退出過這個伺服器 |

除了 `always` 以外的條件可以疊加：再選一次同一個條件就是移除，任一條件符合就分配；選 `always` 會把條件重設成「總是分配」。

## 強制驗證

- `/webverify force-verify` 或右鍵「強制用戶驗證」：幫指定成員加上未驗證身分組。
- `/webverify start-force-verify <duration>`：這段時間內加入的新成員一律要驗證。只在已開啟 `autorole` 時有效。
- 動作字串的 `force_verify [時長]`（「管理工具」、「自動管理」、AntiBeast 等都能用）：對目標做同樣的事；有帶時長的話，同時開啟一段 `start-force-verify`。

## 驗證通知

`/webverify verify_notify` 的 `type`：

- `channel`（指令預設）：馬上在 `channel`（預設是目前頻道）發一則附「前往驗證」按鈕的驗證訊息。
- `dm`：之後任何人拿到未驗證身分組（不管是自動分配、強制驗證還是管理員手動加），我都會私訊他驗證按鈕。
- `both`：兩個都做。

`title` 和 `message` 可以自訂，預設是「伺服器網頁驗證」和「請點擊下方按鈕進行網頁驗證：」。

## 地區警示

成員驗證成功後，我會用他的 IP 查大概位置，符合條件就在警示頻道發通知（用戶、ID、地區、城市、國家代碼）。只通知，不會自動處置。

- `mode`：封鎖清單模式（國家在清單裡就通知）或允許清單模式（國家不在清單裡就通知）。
- `countries`：ISO 兩碼國家／地區代碼，用逗號分隔，例如 `US,CN,RU`。
- 警示頻道要讓我看得到、能發訊息、能嵌入連結。

`/webverify manual-check-country` 需要先開啟地區警示：指定 `user` 時顯示他最近一次驗證的位置和「會不會觸發警示」；不指定就列出本伺服器所有已驗證成員中符合警示條件的人。

## 關聯帳號與關聯黑名單

每次驗證我都會記錄 IP 和瀏覽器指紋，用到同一個 IP 或同一個指紋的帳號會被歸到同一個「關聯 ID」（一串 UUID）。這份關聯資料是所有使用我網頁驗證的伺服器共用的，所以查到的關聯帳號可能包含不在你伺服器裡的人。

- `/webverify check_relation`：列出某人的關聯 ID 和所有關聯帳號（只有你看得到）。
- `/webverify relation_action`：對某人和他在本伺服器的關聯帳號一起執行動作字串，身分組不低於你或我的人會被跳過。
- **關聯黑名單**：先用 `add` 加入關聯 ID，再用 `configure` 設定動作和報告頻道。之後只要黑名單裡的關聯有人通過驗證，我就對這個關聯在本伺服器的所有帳號執行動作，並把結果貼到報告頻道。動作只能用 `ban`、`kick`、`mute`（`timeout`／`to`）、`force_verify`、`send_mod_message`（`smm`）。
- 同一個帳號、同一段動作只會處置一次；改了動作字串就會重新算。想處理已經在伺服器裡的人，用 `scan` 預覽後確認。

## 隱私：驗證時會記錄什麼

- 你的 Discord 帳號 ID（透過 Discord 登入取得）
- IP 位址、瀏覽器指紋（一串雜湊值）和驗證時間
- 由 IP 查出的大概位置（國家、地區、城市），透過第三方 IP 定位服務查詢後快取
- CAPTCHA 由你伺服器選的 Cloudflare 或 Google 負責驗證

這些資料用於關聯帳號判斷、地區警示和「無驗證紀錄」條件。

## 權限需求

我需要「管理身分組」來加減未驗證身分組，而且我的身分組要比未驗證身分組高；`create_unverified_role` 還需要「管理頻道」來設定頻道權限。它只會設定現有的文字頻道，語音頻道和之後新建的頻道請自己補上權限。
