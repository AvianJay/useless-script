# 🏷️ ActivityRole — 活動身分組 管理員 自動化

正在玩 Minecraft 就自動掛上「方塊人」，在開台就掛「直播中」，玩完再自動拔掉。誰在打什麼一眼就看得出來，揪團不用再一個一個問 owo

| 指令 | 說明 |
| --- | --- |
| `/activity-role toggle <enable>` | 開啟或關閉（開啟時我必須有「管理身分組」權限） |
| `/activity-role mode <mode>` | `live` 動態：活動結束就收回；`sticky` 保留：拿到就不收回（預設 `live`） |
| `/activity-role remove-after <minutes>` | 活動結束後等幾分鐘才收回，0～1440，0 = 立刻收回（預設 0） |
| `/activity-role set-log-channel [channel]` | 設定記錄身分組變動的頻道；不填就清除 |
| `/activity-role add <role> <activity>` | 把活動對應到身分組：從選單挑遊戲，或直接打活動的完整名稱 |
| `/activity-role add-custom <role> <app_id>` | 用 application ID 對應，給不在遊戲清單裡的 app |
| `/activity-role add-pattern <role> <pattern>` | 活動名稱「包含」這段文字就給身分組（至少 3 個字） |
| `/activity-role types <role> [playing] [streaming] [listening] [watching] [competing]` | 設定這個身分組認哪幾種活動（預設只認 `playing`），沒填的維持原樣 |
| `/activity-role remove-entry <role> <entry>` | 從身分組移除單一條規則（選單會列出現有規則） |
| `/activity-role remove <role>` | 移除這個身分組的所有規則 |
| `/activity-role list` | 查看狀態、模式、延後收回和所有對應 |
| `/activity-role observed` | 查看本伺服器最近出現過的活動和它們的 application ID |
| `/activity-role status` | 診斷：Presence intent、遊戲清單、處理佇列 |
| `/activity-role refresh-games` | 強制重抓 Discord 的遊戲清單 |

所有指令都需要「管理員」權限，只能在伺服器裡用。

> **小提醒：**我得看得到成員的「狀態」(Presence) 才知道大家在玩什麼，這需要 Bot 擁有者開啟 Presence intent。沒開也能照常設定，只是不會有任何身分組變動，開了之後就自動生效。有沒有開，打 `/activity-role status` 就知道。

## 比對方式

一個身分組可以掛很多條規則，成員身上任何一個活動符合**任一條**就會拿到。比對不分大小寫。

| 方式 | 怎麼加 | 比對什麼 | 適合 |
| --- | --- | --- | --- |
| 遊戲清單 | `add` 從選單挑 | application ID，遊戲改名也照抓 | Discord 認得的遊戲 |
| 完整名稱 | `add` 直接打字 | 活動名稱要一字不差 | 名稱固定但清單裡沒有的活動 |
| Application ID | `add-custom` | application ID | 小開發者自製的 app |
| 包含文字 | `add-pattern` | 活動名稱包含這段文字 | 一整個系列、一堆版本的遊戲 |

`add` 的選單會這樣排：

- **◆ 本伺服器出現過**：最近在這裡看到的活動（最多 10 筆），自製 app 也會出現。
- **★ 全選符合「關鍵字」的 N 個項目**：一次把遊戲清單裡名稱或別名包含關鍵字的全部加進去，懶人必備。
- 其餘是 Discord 官方可偵測遊戲清單的搜尋結果。這份清單全域共用，每週自動更新；急著要新遊戲可以用 `refresh-games`，但任何伺服器按過之後 1 小時內都不能再按。

不知道某個 app 的 application ID？讓有在玩的人上線跑一下，再用 `/activity-role observed` 看，ID 就列在每一筆後面。`add-custom` 查不到名稱也照樣會加，只是會提醒你確認沒打錯。

## 活動型別

| 型別 | 意思 |
| --- | --- |
| `playing` | 玩遊戲（預設唯一開啟的型別） |
| `streaming` | 直播 |
| `listening` | 聆聽，例如 Spotify |
| `watching` | 觀看 |
| `competing` | 競賽 |

自訂狀態永遠不算。在狀態打「Minecraft」想白嫖身分組？沒門 (´・ω・`)

## 動態還是保留

- **動態 `live`**（預設）：活動結束就收回。配合 `remove-after` 設個幾分鐘，切視窗或遊戲閃退重開就不會一直被拔掉又掛上。
- **保留 `sticky`**：拿到就是你的，永遠不收回，適合「玩過某某遊戲」這種成就型身分組。

活動開始或變化後，我會先等 15 秒讓狀態穩定再動手；延後收回大約每分鐘檢查一次。我重新上線時，會把有開這功能的伺服器成員全部對帳一次，補上離線期間錯過的變動。

> **小提醒：**被拿來對應的身分組由我全權接管。動態模式下，沒在做對應活動的人身上若有這個身分組（例如你手動發的），會在他下次狀態變化或我重新上線時被收走。請用專門的身分組，別拿重要身分組來對應。`/activity-role remove` 移除規則後我就不再管它，已經拿到的人會繼續保留。

## 權限與限制

- 我需要「管理身分組」權限，而且對應的身分組必須排在我最高身分組**下面**。`@everyone` 和整合服務管理的身分組（伺服器加成、其他機器人的身分組等）不能用。
- 成員設成隱形或離線、或在 Discord 的活動隱私設定裡關掉活動分享，我就看不到他在玩什麼，動態模式下身分組會被收回。
- 預設忽略機器人帳號，要改請到[伺服器面板](/panel/)。面板也能改開關、模式、延後收回和日誌頻道，但對應規則只能用指令設定。
- `observed` 每個伺服器最多記 50 筆，30 天沒再出現就淘汰，畫面顯示最近 25 筆。只有在功能開啟、而且至少有一條規則時才會開始記。
- `list` 最多顯示 20 個身分組，每種規則各顯示前 4 筆。
- `types` 至少要留一種型別；只能用在已經有規則的身分組。
