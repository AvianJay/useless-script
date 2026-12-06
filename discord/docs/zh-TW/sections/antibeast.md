# 🛡️ AntiBeast — 提及詐騙防護 管理員 自動化

盜號帳號最愛的套路：貼一張 Mr. Beast 送錢圖，再 `@everyone` 全伺服器。AntiBeast 用 Discord 原生 AutoMod 把 `@everyone`、`@here` 和身分組提及全部擋在門外，連續撞牆的帳號直接請出去。不要再有野獸先生詐騙了🥀

| 指令 | 說明 |
| --- | --- |
| `/antibeast setup` | 互動式設定（推薦）：看說明 → 選繞過身分組 → 設定連續觸發處置 → 確認啟用 |
| `/antibeast about` | 查看 AntiBeast 的功能說明 |
| `/antibeast toggle [enable]` | 啟用或停用；不填就切換目前狀態 |
| `/antibeast bypass <role>` | 把身分組加入繞過清單，已經在清單裡的話就移除 |
| `/antibeast settings [enable] [threshold] [time_window] [action] [only_everyone_here]` | 調整連續觸發處置；全部不填就顯示目前設定 |
| `/antibeast list` | 查看狀態、`@everyone` 權限、AutoMod 規則 ID、受保護身分組數量、處置設定與繞過清單 |

> **小提醒：**整組 `/antibeast` 預設需要「管理伺服器」和「管理身分組」權限，回覆都只有你看得到。設定也能在[伺服器面板](/panel/)或 `/gettingstarted` 裡改。

## 運作方式

啟用時，我會建立（或更新）一條專用的 AutoMod 關鍵字規則，擋下含有以下內容的訊息，並顯示「AntiBeast 已阻擋 everyone/here 或受保護身分組提及」：

- `@everyone`、`@here`（就算只是打出這幾個字也會被擋）
- 每個不在繞過清單裡的身分組提及

同時我會把 `@everyone` 身分組的「提及 @everyone、@here 和所有身分組」權限打開，讓詐騙機器人以為這裡可以大量提及，實際上訊息全被 AutoMod 攔下來。原本的權限狀態會先記住，停用時還原。

新增或刪除身分組時，我會自動重新同步規則；我重新啟動時也會同步一次。

> **小提醒：**Discord AutoMod 不會作用於管理員和群主，所以拿管理員帳號測試是擋不到的，請找個小帳 (´・ω・`)

## 繞過身分組

繞過清單不是 AutoMod 的「豁免身分組」，而是「不要把這些身分組的提及放進關鍵字規則」。適合放進來的例如：公告要正常 tag 的通知身分組、活動用的可提及身分組。`@everyone` 不能加入繞過清單。

> **小提醒：**因為 `@everyone` 已經被打開「提及所有身分組」權限，繞過清單裡的身分組會變成**任何人都能 tag**，就算它本身沒開「允許任何人提及」。只放真的想讓大家 tag 的身分組；想限制頻率的話可以搭配「提及冷卻」。

## 連續觸發處置

同一個人在 `time_window` 秒內撞到 AntiBeast 規則達 `threshold` 次，就執行 `action`。

| 設定 | 範圍 | 預設 |
| --- | --- | --- |
| `enable` | 是／否 | 否（用 `/antibeast setup` 選「使用預設踢出」就會開啟） |
| `threshold` 觸發次數 | 1–20 | 2 |
| `time_window` 時間窗口 | 5–3600 秒 | 10 |
| `action` 動作 | 動作字串，最多 5 個動作 | `kick AntiBeast: {time_window} 秒內觸發 {trigger_count} 次` |
| `only_everyone_here` | 是／否 | 否 |

- `action` 使用「管理工具」的動作字串格式。被擋下的訊息根本沒送出，所以 `delete`、`warn` 沒東西可刪可回，建議用 `kick`、`ban`、`mute`、`send_mod_message`（`smm`）、`force_verify`。
- `{time_window}` 會換成時間窗口秒數，`{trigger_count}` 會換成這次達標的觸發次數。
- 開啟 `only_everyone_here` 後，身分組提及照樣會被擋，但只有提及 `@everyone`／`@here` 才會計入次數、觸發處置。

```text
mute 10m AntiBeast 連續觸發, smm
```

```text
ban 0 0 AntiBeast: {time_window} 秒內觸發 {trigger_count} 次, smm
```

## 權限需求

我需要「管理伺服器」（建立、讀取 AutoMod 規則，並接收 AutoMod 觸發事件）和「管理身分組」（調整 `@everyone` 的提及權限）。處置動作用到踢出、封禁、禁言的話，也要有對應權限，身分組還要比對象高。伺服器的 AutoMod 規則數量已達 Discord 上限時無法啟用，請先刪掉用不到的規則。
