# 🛡️ Moderate — 管理工具 管理員

封禁、踢出、禁言、懲處公告、裁判字號一條龍，還能讓成員自己投票把雜魚送走。有人洗版？一行指令直接起飛 (｀・ω・´)

| 指令 | 說明 |
| --- | --- |
| `/ban <user> [reason] [duration] [delete_message] [send_moderation_message]` | 封禁。`user` 可以貼不在伺服器裡的人的 ID；`duration` 不填＝永久，填了時間到會自動解封；`delete_message` 順便刪掉對方最近一段時間的訊息（Discord 上限 7 天） |
| `/unban <user>` | 解除封禁，順便取消排定的自動解封 |
| `/kick <user> [reason] [send_moderation_message]` | 踢出伺服器 |
| `/timeout <user> [reason] [duration] [send_moderation_message]` | 禁言，`duration` 預設 `10m`，Discord 上限 28 天 |
| `/untimeout <user>` | 解除禁言 |
| `/multi-moderate <users> <action>` | 對一群人執行同一串動作字串 |
| `/multi-moderate-action <user>` | 用按鈕對同一個人疊好幾個動作 |
| `/action-builder <action_type> [...]` | 用選單幫你拼出動作字串，只產生不執行 |
| `/custom-action-add <name> <action>` | 新增或更新自訂管理動作 |
| `/custom-action-remove <name>` | 刪除自訂管理動作 |
| `/custom-action-list` | 列出自訂管理動作 |
| `/request ban` `/request kick` `/request timeout` | 發起懲處請求，等對方本人或有權限的人按確認 |
| `/vote ban` `/vote kick` `/vote timeout` | 發起懲處投票，同意票夠了就執行 |
| `/request settings` `/vote settings` | 開關與調整請求／投票（限管理員） |
| `/moderation-message-channel <channel>` | 設定懲處公告頻道 |
| `/moderation-message-format` | 編輯公告模板與裁判字號格式 |
| `/send-moderation-message <user> <reason> <action> [moderator] [direct]` | 手動發一則懲處公告 |
| `/mute-leaderboard [metric]` | 禁言排行榜，所有成員都能查 |
| `y!moderate <使用者> <動作字串>` | 前綴版懲處，簡寫 `y!m` |
| `y!moderate_reply <動作字串>` | 回覆一則訊息來處理它的作者，簡寫 `y!mr` |

`/ban` `/unban` 預設開放給有「封鎖成員」的人，`/kick` 是「踢出成員」，`/timeout` `/untimeout` 是「禁言成員」，`/moderation-message-channel` 是「管理頻道」，其餘管理指令要「管理員」。想改誰看得到，到「伺服器設定 → 整合」調整。`/ban` `/kick` `/timeout` 的執行結果會公開顯示在頻道；`send_moderation_message` 設成 True 就同時發懲處公告。

> **小提醒：**我不會對群主動手；對方的最高身分組也必須比我和你都低（你是群主就不檢查你）。時間格式支援 `s` / `m` / `h` / `d` / `w` / `M`（30 天）/ `y`（365 天），中文的 `秒` / `分鐘` / `小時` / `天` / `週` / `月` / `年` 也行，可以組合成 `1d12h`。注意小寫 `m` 是分鐘、大寫 `M` 是月。

## 批次與多重操作

- **`/multi-moderate`**：`users` 填提及或 ID，用逗號、空白或換行分隔；不在伺服器裡的人也能用 ID 處理（例如封禁）。每個人都會檢查身分組階層，處理完會列出成功人數、第一位的執行紀錄和失敗名單。
- **`/multi-moderate-action`**：跳出一個面板，按鈕可以疊加「禁言」（填分鐘數）、「踢出」、「封禁」（永久）、「新增身分組」、「移除身分組」，最多 5 個，按「執行操作」一次跑完。「執行公告設定」可以先預覽懲處公告、改原因和結果再送出。面板上每個按鈕都要「管理員」權限才按得動。
- **`/action-builder`**：選動作類型、填時長／原因／訊息，我幫你組成字串並預覽效果；`prepend` 可以接在既有字串後面一路疊。誰都能用，因為它什麼都不會執行。

> **小提醒：**`/multi-moderate` 和 `/multi-moderate-action` 需要**我**有「管理員」權限才會動。

## 前綴指令

`y!moderate`（別名 `y!mod`、`y!m`）後面先接使用者（提及、ID 或名稱），再接動作字串：

```text
y!moderate @某人 mute 30m 洗版, smm
y!m 123456789012345678 ban 7d 1d 廣告機器人
```

懶得打 `moderate`？每個內建動作本身就是別名：`y!ban`、`y!kick`、`y!mute`（`y!timeout`、`y!to`）、`y!unban`、`y!unmute`（`y!untimeout`）、`y!warn`、`y!delete`、`y!smm`（`y!send_mod_message`）、`y!force_verify`，例如 `y!mute @某人 1h 吵死了`。

`y!moderate_reply`（別名 `y!mr`、`y!mod_reply`）要**回覆**某則訊息來用，對象就是那則訊息的作者：`delete` 會刪掉那則訊息、`warn` 會回覆它。一樣有快捷別名，在動作後面加 `r` 就好，例如 `y!muter 10m`、`y!deleter`、`y!warnr {user} 注意用詞`。

> **小提醒：**前綴版要你**同時**擁有「封鎖成員」「踢出成員」「禁言成員」「管理訊息」四個權限，我自己也要有這四個。`delete` 和 `warn` 需要一則觸發訊息，所以只有在 `y!mr` 系列（還有「自動管理」這類自動處置）裡才有效果。

## 動作指令字串

`y!moderate`、`/multi-moderate`、自訂管理動作，以及「自動管理」「AntiBeast」「盜號偵測」「網頁驗證」的處置設定，用的都是這套語法。多個動作用逗號 `,` 分隔，最多 5 個、全長 500 字以內，依序執行；封禁失敗的話後面的動作會停下來。

| 動作 | 格式 | 說明 |
| --- | --- | --- |
| `ban` | `ban [時長] [刪除訊息時長] [原因]` | 封禁。時長 `0` 或不填＝永久。只要有寫時長，後面**一定要**接刪除訊息時長（不刪就填 `0`），例如 `ban 7d 0 洗版` |
| `kick` | `kick [原因]` | 踢出 |
| `mute` | `mute [時長] [原因]` | 禁言，沒寫時長就是 **1 小時**，上限 28 天。別名 `timeout`、`to` |
| `unban` | `unban [原因]` | 解除封禁 |
| `unmute` | `unmute [原因]` | 解除禁言，別名 `untimeout` |
| `delete` | `delete [警告訊息]` | 刪掉觸發的訊息；有寫警告訊息就順便在頻道公開提醒 |
| `warn` | `warn [警告訊息]` | 回覆觸發的訊息公開警告，沒寫就用「{user}，請注意你的行為。」 |
| `smm` | `smm` | 把**寫在它前面**的動作發成懲處公告（要先設定公告頻道），所以通常放最後。全名 `send_mod_message` |
| `force_verify` | `force_verify [時長]` | 給對象加上「網頁驗證」的未驗證身分組，逼他重新驗證（要先設定好網頁驗證）；有寫時長的話，這段時間內**所有新加入的成員**也都會被要求驗證 |

警告訊息裡的 `{user}` 會換成對方的提及；沒寫原因的動作預設原因是「管理執行」。

```text
ban 7d 1d 違規發言                      封禁 7 天，刪掉最近 1 天的訊息
ban 0 0 嚴重違規, smm                   永久封禁並發懲處公告
mute 30m 注意行為, warn {user} 請注意你的發言   禁言 30 分鐘並公開警告（搭配 y!mr）
delete {user} 不要洗版, mute 1h 洗版     刪訊息、公開提醒、禁言 1 小時（搭配 y!mr）
```

## 自訂管理動作

把常用的處置存成一個短名字，之後在任何能填動作字串的地方直接用。例如存了 `ad` = `mute 1h 在非宣傳區宣傳, smm`，之後打 `y!m @某人 ad` 就搞定。

- 每個伺服器最多 10 個；名稱最長 32 字、不能有空白或逗號、不能跟內建動作同名，大小寫不分。用同一個名字再加一次就是更新。
- 自訂動作可以引用其他自訂動作，但不能繞圈圈；展開後一樣不能超過 5 個動作。存檔前我會先驗證並顯示預覽，寫錯就不會存。

自訂動作可以用 `{1}` 到 `{9}` 接收呼叫時的參數。`{1}` 代表必填；寫成 `{1:預設值}` 就是沒給第 1 個參數時用預設值（預設值裡不能有逗號）。參數必須從 1 開始連續編號，逗號永遠是動作分隔符號。

```text
/custom-action-add name:spam action:mute {1:10m} {2:洗版}, smm
spam 30m "重複洗版"
```

上例會展開成 `mute 30m 重複洗版, smm`。含空白的參數用雙引號包起來。少給必填參數、參數給太多、循環引用，或展開後超過 5 個動作時，整組操作會在執行前就取消，不會只做一半。

## 懲處請求

沒有權限、或想讓當事人「自願領罰」的時候用這個 owo

| 指令 | 說明 |
| --- | --- |
| `/request ban <user> [request_to] [reason] [duration]` | 請求封禁，`duration` 不填＝永久 |
| `/request kick <user> [request_to] [reason]` | 請求踢出 |
| `/request timeout <user> [request_to] [reason] [duration]` | 請求禁言，預設 10 分鐘，上限 28 天 |
| `/request settings [action] [enabled] [max_duration]` | 開關各動作、設定最長時間；什麼都不填就是查看目前設定 |

- **誰來確認：**`request_to` 不填就是對方本人；也可以指定擁有對應權限（封鎖／踢出／禁言成員）或管理員權限的成員，但不能是機器人。對象已經不在伺服器時一定要指定 `request_to`。
- **怎麼確認：**我會在頻道 @ 確認人並附上「確認」「取消」按鈕。只有確認人能按確認，發起人或確認人都能取消，60 分鐘沒人理就逾時。
- **執行：**以確認人的名義執行，所以會檢查確認人的身分組階層（確認人就是對方本人時不檢查）。
- **預設全部關閉。**沒開的動作一般成員用不了；有對應懲處權限或管理員權限的人不受開關、最長時間、冷卻和同時數量限制。
- **防濫用：**一般成員每次發起請求或投票後要冷卻 60 秒（兩者共用），同時只能有一個進行中的請求；同一個人的同一種請求同時只會有一個。
- **`max_duration`：**`0` 是不限制。設了上限之後，一般成員就不能請求永久封禁。踢出沒有時長可以設。

## 懲處投票

| 指令 | 說明 |
| --- | --- |
| `/vote ban <user> [reason] [duration]` | 發起封禁投票，`duration` 不填＝永久 |
| `/vote kick <user> [reason]` | 發起踢出投票 |
| `/vote timeout <user> [reason] [duration]` | 發起禁言投票，預設 10 分鐘，上限 28 天 |
| `/vote settings [action] [enabled] [threshold] [vote_duration] [max_duration]` | 開關各動作、設定門檻與時間；什麼都不填就是查看目前設定 |

- 投票訊息是公開的，誰都能按「同意」或「不同意」，也可以改票。**同意票一達門檻就立刻執行**；「不同意」只是顯示，擋不住。時間到還沒達標就算失敗。
- **門檻：**`threshold` 可以設 1–100 的固定票數；設 `0`（預設）就自動計算：這個頻道最近 50 則訊息裡不同發言者（不含機器人）人數的一半，無條件進位，最少 2 票。
- **投票時間：**`vote_duration` 預設 10 分鐘，最長 1 天。
- 同一個人同時只能有一場投票（不分動作）。通過後由我執行，只檢查我自己的權限和身分組。
- 開關、最長時間、冷卻與同時數量的規則跟懲處請求一樣，預設也是全部關閉。

> **小提醒：**自動門檻看的是「最近有在講話的人」，冷清的頻道 2 票就能定生死。怕被小團體亂投的話，設個固定 `threshold` 比較安心。

## 懲處公告

| 指令 | 說明 |
| --- | --- |
| `/moderation-message-channel <channel>` | 設定公告頻道，我要能在那裡看和發訊息。建議也給「讀取訊息歷史」，裁判字號才能接續 |
| `/send-moderation-message <user> <reason> <action> [moderator] [direct]` | `action` 是公告上「處分結果」那欄的文字，不是動作字串；`moderator` 不填就是你。預設先給你看預覽，可以按「更改原因」「更改結果」再「確認並發送」；`direct` 設 True 就直接發 |
| `/moderation-message-format` | 跳出表單編輯模板（最多 4000 字）和裁判字號格式（最多 100 字），存檔後顯示預覽，不滿意可以按「恢復目前預設格式」 |

除了手動發，`/ban` `/kick` `/timeout` 的 `send_moderation_message`、動作字串的 `smm`、`/multi-moderate-action`、「檢舉系統」的處置按鈕也都會發到同一個公告頻道。這些設定也能在[伺服器面板](/panel/)的「管理系統」改。

### 公告模板

沒改過就用預設的 Markdown 格式。模板可以產生純文字、單一 Embed，或兩者混搭（Embed 指令以外的文字會變成一般訊息內容）。

可用變數：

- `{user}`、`{user_name}`、`{user_id}`、`{user_avatar}`
- `{moderator}`、`{moderator_name}`、`{moderator_id}`、`{moderator_avatar}`
- `{reason}`、`{action}`、`{case_id}`
- `{guild}`、`{guild_id}`、`{guild_icon}`
- `{reported_message}`、`{report_context}`、`{ai_note}`（只有「檢舉系統」發的公告才有內容）

`{user}` 和 `{moderator}` 是提及，`*_avatar` 和 `{guild_icon}` 是圖片網址，可以塞進 `{embedthumbnail:...}` 之類的指令。支援與「自動回覆」相同的 Embed 指令：`{embedtitle:...}`、`{embeddescription:...}`、`{embedurl:...}`、`{embedimage:...}`、`{embedthumbnail:...}`、`{embedcolor:57F287}`、`{embedfooter:...}`、`{embedfooterimage:...}`、`{embedauthor:...}`、`{embedauthorurl:...}`、`{embedauthorimage:...}`、`{embedtime:true}`、`{embedfield:欄位名:內容}`（最多 25 個欄位）。自動回覆的反應、條件、延遲、數學和狀態變數在這裡不會執行。

```text
{embedtitle:⛔ 違規處分}
{embeddescription:被處分者：{user}
原因：{reason}
結果：{action}}
{embedfield:裁判字號:{case_id}}
{embedfield:執行管理員:{moderator}}
{embedthumbnail:{user_avatar}}
{embedcolor:ED4245}
```

### 裁判字號與多機器人接續

預設格式是 `{roc_year}{sequence:04d}`（民國年＋4 位流水號，例如 `1150001`）。可用 `{year}`、`{roc_year}`、`{sequence}`，`{sequence}` 可以加 `:02d` 到 `:09d` 補零，例如 `CASE-{year}-{sequence:04d}`。格式一定要有 `{sequence}`。流水號每年（台北時間）從 1 重新開始。

產生新字號時，我會讀公告頻道最多 1000 則歷史訊息，從最新的往回找純文字和 Embed 的標題、描述、欄位、作者與 footer。辨識時套用目前的字號格式，也相容舊式的 `裁判字號：1150001`；同一則訊息裡有互相衝突的多個字號就跳過。不限發文者，其他機器人的編號也能接續。同一年內，我會取頻道最新可辨識的流水號與伺服器已記錄的流水號中較大者加一，避免刪除公告後重號。無法讀取歷史時只用伺服器紀錄。

> **小提醒：**不同機器人之間沒有共用鎖；如果好幾隻機器人幾乎同時發公告，還是可能讀到同一個前號而撞號。真的要保證不撞，所有機器人得共用同一個資料庫或鎖服務。

## 禁言排行榜

`/mute-leaderboard`（中文介面叫 `/禁言排行榜`）只能在伺服器裡用，不需要任何權限，結果公開顯示，固定列前 10 名。`metric` 不填就是看**被禁言次數**，也可以改看**累計被禁言時長**，或依**執行禁言次數**看誰最愛按禁言。Discord AutoMod 也會以執行者的身分上榜。

- **次數：**新增或延長禁言各算一次；縮短或解除不加次數，提早解除也不會抹掉原本的紀錄。
- **時長：**提早解除只算到解除當下；同一個人重疊的時段只算一次。紀錄裡查不到到期時間的禁言（例如舊的 AutoMod 審核紀錄）次數照算，但不計時長。
- **執行者：**透過我禁言時算在下指令的人頭上；懲處投票算發起人、懲處請求算按確認的人，「自動管理」之類的自動處置算在我頭上。
- **範圍：**「盜號偵測」的跨伺服器防護禁言不列入任何榜單。第一次查詢時最多回補過去 45 天的審核紀錄，之後持續累計，不是只看最近 45 天。我沒有「檢視審核紀錄」權限也能查已經記下來的資料。榜單底部會顯示統計起日（`YYYY-MM-DD`，UTC）和回補狀態。
