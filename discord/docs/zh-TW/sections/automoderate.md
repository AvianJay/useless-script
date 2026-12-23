# 🤖 AutoModerate — 自動管理 管理員 自動化

一整排自動保全：刷頻、突襲、亂貼邀請、詐騙陷阱、語音房抽插……抓到就照你設定的動作處理，你負責喝飲料就好 (´・ω・`)。每個偵測器都是獨立開關，預設全部關閉，要哪個開哪個。

| 指令 | 說明 |
| --- | --- |
| `/automod quick-setup` | 開一個只有你看得到的設定畫面，列出所有偵測器和啟用狀態，點進去就能調參數、選頻道、挑處置動作（推薦） |
| `/automod toggle <setting> <enable>` | 開關某個偵測器；缺頻道或動作時我會提醒你補上 |
| `/automod settings <setting> <value>` | 單獨改一個參數，`setting` 格式是 `功能-參數`，例如 `anti_spam-max_messages`，有自動完成可以選 |
| `/automod view` | 列出目前所有設定（直接公開貼在頻道，建議在管理頻道用） |
| `/automod info` | 各偵測器的說明與動作語法速查 |
| `/automod action-builder <action_type> [duration] [delete_message_duration] [reason] [message] [prepend]` | 用選項拼出動作字串；把現有字串填進 `prepend`，新動作會接在它後面，合計最多 5 個動作 |
| `/automod check-action <action>` | 預覽一段動作字串會做什麼、有沒有寫錯 |
| `/automod flagged-user-alert-channel <channel>` | 設定「標記用戶加入」的通知頻道，並直接啟用該功能 |
| `/automod scan-flagged-users [user]` | 掃描目前成員（或指定用戶）有沒有被標記，結果只有你看得到 |

> **小提醒：**整組 `/automod` 預設需要「管理員」權限，只能在伺服器裡用。同一批設定也能在[伺服器面板](/panel/)或 `/gettingstarted` 裡改。

## 處置動作怎麼寫

每個偵測器的 `action` 都是一段動作字串，格式和「管理工具」的「動作指令字串」完全一樣（`delete`、`warn`、`mute 10m 原因`、`kick`、`ban 0 0 原因`、`smm`、`force_verify`……，用逗號串接最多 5 個）。不想背語法就用 `/automod action-builder` 拼，存之前先丟 `/automod check-action` 預覽。

- 動作由我本人執行，所以我的身分組要比對象高，也要有對應的踢出、封禁、禁言、管理訊息權限。
- 「標記用戶加入」、「語音房抽插」、「防突襲」和「原生 AutoMod 額外處分」沒有觸發訊息，只能用 `ban`、`kick`、`mute`（`timeout`／`to`）、`force_verify`、`send_mod_message`（`smm`）。
- 沒設定 `action` 的偵測器會用下方表格寫的預設動作。

## 訊息類偵測器

這些偵測器不處理有「管理員」權限的成員，也不管機器人發的訊息（用戶安裝應用程式濫用例外，那項算在下指令的成員頭上）。全部都支援 `ignore_channels`（忽略頻道）。

| 偵測器 | 抓什麼 | 主要設定（預設值） |
| --- | --- | --- |
| 防刷頻 `anti_spam` | 同一人在 `time_window` 秒內發的訊息裡，最新一則和前面至少 `max_messages - 1` 則一模一樣或相似度達標，也就是湊滿 `max_messages` 則就觸發，觸發後計數歸零 | `max_messages`（5）、`time_window`（30）、`similarity` 相似度門檻 1–100（75）；預設動作：禁言 10 分鐘並刪訊息警告 |
| 表情符號過多 `too_many_emojis` | 一則訊息的表情（自訂表情＋Unicode emoji）超過上限 | `max_emojis`（10）；預設動作：`warn` |
| 標題過多 `too_many_h1` | 所有 `# ` 開頭的大標題行，字數加總超過上限；自訂表情算 1 個字，`##` 以下的標題不算 | `max_length`（20）；預設動作：`warn` |
| 邀請連結 `anti_invite_link` | 訊息含 `discord.gg/…`、`discord.com/invite/…` 或 `discordapp.com/invite/…` | 可分別允許本伺服器 `allow_current_server`（否）、其他指定伺服器 `allowed_server_ids`（空）及 Discord Activity 邀請 `allow_activity_invites`（否）。只要有一個邀請未獲允許或查不到，就會觸發處置；預設刪訊息並警告 |
| 用戶安裝應用程式濫用 `anti_uispam` | 成員用「裝在自己帳號上」的應用程式在伺服器裡下指令，`time_window` 秒內超過 `max_count` 次 | `max_count`（5）、`time_window`（60）；預設動作：刪訊息警告並禁言 10 分鐘 |

## 詐騙陷阱 scamtrap

開一個蜜罐頻道（`channel_id`），在頻道名稱或說明寫清楚「不要在這裡講話」。正常人看到就不會講，只會到處群發的盜號帳號會一頭撞上來，然後吃下 `action`。沒設定動作時預設是刪訊息、留一句警告，再封禁 5 秒（效果等於踢出），順便清掉這個帳號最近 12 小時的訊息。

- 這個偵測器**沒有管理員豁免**，只要身分組比我低，管理員在裡面講話一樣會被處置，測試前請三思。
- 透過斜線指令或應用程式發出的訊息算在下指令的人頭上；其他機器人在陷阱頻道發的普通訊息會被我直接刪掉。
- 啟用時一定要設頻道和動作，缺了 `/automod toggle` 會提醒你。

## 成員與語音偵測器

| 偵測器 | 抓什麼 | 主要設定（預設值） |
| --- | --- | --- |
| 防突襲 `anti_raid` | `time_window` 秒內有 `max_joins` 人加入，就對這段時間內加入的**所有人**執行處置，然後重新計算 | `max_joins`（5）、`time_window`（60）；預設動作：`kick`。想溫柔一點可以改用 `force_verify`（需要「網頁驗證」） |
| 逃避責任懲處 `escape_punish` | 成員在禁言期間退出伺服器 | `punishment`（目前只有 `ban`）、`duration` 封禁時長（`0` 為永久，也可填 `7d`、`30d` 等）；不使用 `action` |
| 語音房抽插 `anti_voice_spam` | 反覆進出語音頻道洗加入音效：`time_window` 秒內進入達到 `max_joins` 次 | `max_joins`（5）、`time_window`（60，最少 5）、`detect_mode`、`log_into_voice_channel`（是）、`ignore_channels`（語音頻道）；預設動作：禁言 10 分鐘 |

語音房抽插的 `detect_mode` 有兩種：`same_channel`（預設）只算同一個頻道的重複進入，正常換房不會中；`any_channel` 把全伺服器的語音進入合併計算，跨房跳也抓。管理員、機器人、「動態語音」的入口房和臨時房、伺服器的 AFK 頻道都不列入計算。`log_into_voice_channel` 開著時，處置成功後我會在那個語音頻道的文字聊天室貼一則通知，讓房裡的人知道剛剛發生什麼事。

> **小提醒：**啟用前請先明確設定封禁時長。逃避責任懲處需要「檢視稽核紀錄」權限，且本次入會的禁言紀錄必須和離開時的狀態相符。若查到管理員移除、無法查核或時長無效，就不會自動封禁。離線期間發生的禁言無法補判。

## AutoMod 偵測 automod_detect

Discord 原生 AutoMod 規則被觸發時，我把詳情貼到 `log_channel`：觸發的用戶、規則名稱、觸發類型、AutoMod 執行的動作、頻道、匹配到的關鍵字與內容。

- `action`（選填）：額外再執行一段動作字串。因為沒有訊息可刪，建議用禁言、踢出、封禁這類動作。
- `filter_rule`：只有這些規則名稱觸發才執行額外動作，多個用 `|` 分隔。
- `filter_action_type`：只有 AutoMod 做了這些事才執行額外動作，可填 `block`、`alert`、`timeout`、`block_interactions`，多個用 `|` 分隔。
- 過濾條件只影響額外動作，通知照發。

> **小提醒：**Discord 只會把 AutoMod 事件送給有「管理伺服器」權限的機器人，我沒這個權限就什麼都收不到。一條規則設了好幾個動作（例如封鎖訊息＋傳送警報）時，每個動作都會各通知一次。

## 標記用戶加入 flagged_user

有人加入伺服器時，我會拿他去比對兩份名單，命中就在 `log_channel` 發通知，列出命中的紀錄和處置結果：

- **本機標記資料**：由 Bot 擁有者維護的可疑帳號紀錄，只看最近三個月。
- **外部黑名單 API**：需要 Bot 擁有者設定才會啟用，每 30 分鐘同步一次。

| 設定 | 說明 |
| --- | --- |
| `log_channel` | 通知頻道（必填），也可以用 `/automod flagged-user-alert-channel` 設定 |
| `action` | 選填的處置；設成 `clear` 就清空，變成只通知 |
| `action_source` | 哪個來源命中才執行處置：`both`（預設，任一個）、`local`（只看本機）、`api`（只看 API）。不管來源，命中都會發通知 |
| `local_match_mode` | 本機資料怎麼算命中：`active`（預設，只算目前仍被標記的）或 `history`（三個月內所有紀錄都算，比較敏感也比較容易誤判） |

`/automod scan-flagged-users` 會用同一套規則掃描現有成員，有命中時給你一份 `flagged_users.txt`，開頭也會顯示兩份資料目前的狀態（例如 API 最後同步時間）。

## 設定小技巧

- 用 `/automod settings` 設 `ignore_channels` 時，`value` 填頻道提及或頻道 ID，用逗號分隔；填 `clear` 就清空。
- 用 `/automod settings` 設 `anti_invite_link-allowed_server_ids` 時，填伺服器 ID，不是邀請連結。多個 ID 用逗號、空格或換行分隔；每次設定都會取代整份名單，填 `clear` 清空。
- 將 `anti_invite_link-allow_activity_invites` 設為 `true`，可允許任何伺服器的 Discord Activity（嵌入式應用程式）邀請，不會因此放行一般邀請、直播或排程活動邀請。
- 是非題設定（`allow_current_server`、`allow_activity_invites`、`log_into_voice_channel`）填 `true` 或 `false`（`yes`／`no`、`on`／`off`、`1`／`0` 也行）。
- 設定頻道類參數時，我會先確認自己在那個頻道看得到也能發言，不行就不給存。
