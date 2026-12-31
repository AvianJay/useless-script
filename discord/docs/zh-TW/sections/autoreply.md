# 💬 AutoReply — 自動回覆 管理員 自動化

有人說「早安」就回早安、有人打 `!roll` 就擲骰子、新成員進來就發歡迎卡片——這些重複的雜事丟給我做就好。支援變數、條件判斷、數學、Embed、反應、延遲訊息，玩得夠深可以自己刻出一堆迷你指令，懂的都懂 (｀・ω・´)

| 指令 | 說明 |
| --- | --- |
| `/autoreply builder` | 開互動式介面一步步建規則，也能瀏覽、編輯、刪除既有規則（最推薦） |
| `/autoreply add <mode> <trigger> <response> [reply] [channel_mode] [channels] [random_chance]` | 直接新增一條規則；多個觸發字或回覆用半形逗號 `,` 分隔，回覆有多個時隨機挑一個 |
| `/autoreply edit <trigger> [new_mode] [new_trigger] [new_response] [reply] [channel_mode] [channels] [random_chance]` | 修改既有規則，只改你有填的欄位 |
| `/autoreply quickadd <trigger> [new_trigger] [new_response]` | 幫既有規則追加觸發字或回覆（重複的會自動去掉） |
| `/autoreply remove <trigger>` | 刪除一條規則 |
| `/autoreply list` | 列出所有規則，太多時會分頁 |
| `/autoreply clear` | 清空全部規則；只有下指令的人能在 30 秒內按確認 |
| `/autoreply test <response>` | 預覽一段回覆模板代入後的結果 |
| `/autoreply template <pack> [merge]` | 套用內建範本包；`merge` 預設合併，選「否」會**覆蓋**全部現有規則 |
| `/autoreply export` | 把所有規則匯出成 `autoreplies.json` |
| `/autoreply import <file> [merge]` | 從 JSON 檔匯入；`merge` 預設「否」，也就是**整份覆蓋**現有規則 |
| `/autoreply ignore <mode> <channels>` | 設定整個自動回覆的忽略／僅限頻道 |
| `/autoreply help` | 在 Discord 裡顯示語法速查，附更多範例 |

- 全部指令只能在伺服器用，預設需要「管理伺服器」權限。
- `edit`、`quickadd`、`remove` 的 `trigger` 有自動完成，選的是那條規則的整串觸發字（例如 `早安, 早啊`）。
- 也可以在 `/gettingstarted` 的快速設定或 [伺服器面板](/panel/) 管理規則，詳見「快速入門」「網頁面板」。

> **小提醒：**`list`、`test`、`help` 的結果和 `export` 的 JSON 檔都會直接發在頻道裡，大家都看得到，不想公開就換個頻道下指令。

## 規則怎麼運作

- 每則訊息會照規則建立的順序逐條比對，**第一條符合的規則**就決定結果，後面的不再看。
- 符合後先擲觸發機率（`random_chance`，1–100，預設 100）；沒中就這次不回，**不會**改用下一條規則。
- `reply` 開啟時，會用 Discord 的「回覆」掛在原訊息底下。
- Bot 的訊息和私訊不會觸發；我在該頻道沒有發言權限也不會回。
- 每個伺服器每秒最多送 3 則自動回覆（延遲訊息也算），超過的直接略過。
- 每個伺服器預設最多 50 條規則，不夠用可以到支援伺服器找 Bot 擁有者。
- 觸發字比對**分大小寫**；但不同規則不能有相同的觸發字（判斷重複時不分大小寫、連續空白視為一個）。
- 模板語法錯誤時，那次回覆會變成空的、不送出。`builder` 存檔時會先檢查語法並擋下錯誤，`add`、`edit` 不會，存之前記得先 `test` 一下。

> **小提醒：**「物品系統」的自訂物品使用訊息也是吃這一套模板語法，這頁的變數那邊都能用。

## 觸發模式

| 模式 | 說明 |
| --- | --- |
| `contains` | 訊息裡有任一個觸發字就觸發 |
| `equals` | 訊息要和觸發字一字不差 |
| `starts_with` | 訊息開頭符合觸發字 |
| `ends_with` | 訊息結尾符合觸發字 |
| `regex` | 用 Python 正規表示式（`re.search`）比對；寫錯的 regex 會被略過，要不分大小寫可以加 `(?i)` |

## 特殊觸發：系統訊息

觸發字也可以寫成 `type:名稱`，直接比對 Discord 系統訊息的類型（`message.type`）：

| 觸發字 | 對應 |
| --- | --- |
| `type:join` | 新成員加入訊息（`new_member`） |
| `type:boost`、`type:booster` | 有人加成伺服器（`premium_guild_subscription`） |
| `type:<Discord 原生名稱>` | 例如 `type:premium_guild_tier_1`；不分大小寫，空白和 `-` 會當成 `_` |

- `type:` 觸發字不管規則是哪種模式；同一條規則裡的一般觸發字仍照該模式比對內容，任一個符合就算。
- 未知的 `type:` 名稱在新增或編輯規則時就會報錯，不會默默失效。
- Discord 要真的有發出那則系統訊息才行，例如伺服器的系統訊息頻道要開啟加入通知。這時 `{user}` 就是新成員或加成的人。

```text
模式: equals
觸發字: type:join
回覆: 歡迎 {user} 加入 {guild}！
```

```text
模式: contains
觸發字: type:boost, boost了
回覆: 感謝 {user} Boost 伺服器！
```

## Builder 互動介面

`/autoreply builder` 會開一個只有你看得到的面板（15 分鐘沒動作就過期），只有開面板的人能操作：

- 用選單挑觸發模式、頻道限制模式，以及最多 25 個指定頻道（文字／公告頻道）
- 按按鈕開表單，編輯觸發字（最多 1,000 字）、回覆（最多 2,000 字）和觸發機率
- **Embed 顏色**可不選。選色後會自動加入或更新 `{embedcolor:57F287}` 這類色碼，面板左側會預覽顏色。純文字會轉成 Embed 內文；清除選色只會移除色碼。多則回覆共用選色，想保留各自的顏色、條件分支或動態色碼時，請不要動選色器，直接編輯模板。
- 切換要不要「回覆原訊息」，或一鍵清掉指定頻道
- 存檔後會回到規則管理頁，可以翻頁瀏覽、點規則編輯或刪除，或清空全部

表單裡的觸發字和回覆**一行一個**；只寫一行時才用半形逗號 `,` 分隔。回覆模板大括號裡的逗號會保留，例如 `{embeddescription:Hi, {user}}` 是一則回覆。

> **小提醒：**`add`、`edit`、`quickadd` 一律用半形逗號切開多個項目，所以回覆內容本身有半形逗號時（例如句子或 `{if:...}` 裡的文字）會被切成好幾個隨機回覆。這種情況改用 builder 一行一個最保險。

## 頻道限制

有兩層可以擋：

1. `/autoreply ignore` 管整個自動回覆：`blacklist`（忽略清單）是這些頻道不觸發；`whitelist`（僅限清單）是只在這些頻道觸發。`channels` 填頻道 ID 或 #頻道，多個用逗號分隔，每次設定都會整份覆蓋。預設是空的忽略清單，也就是所有頻道都會觸發。
2. 每條規則自己的 `channel_mode`：`all` 所有頻道、`whitelist` 只有指定頻道、`blacklist` 指定頻道不觸發。

> **小提醒：**`whitelist` 清單是空的話，哪裡都不會觸發。想取消 `/autoreply ignore` 的限制，可以用 `blacklist` 模式填一個不存在的頻道（例如 `0`），清單就會清空；在 [伺服器面板](/panel/) 改也可以。

## 內建範本包

| 範本包 | 內容 |
| --- | --- |
| `daily_greetings`（日常問候包） | 早安／午安／晚安／安安，依現在時間給不同回覆（時間不對還會吐槽你） |
| `mini_commands`（迷你指令包） | `!say`、`!time`／`!時間`、`!date`／`!日期`、`!roll`／`!dice`／`!骰子`、`!weather 城市`（天氣圖來自 wttr.in） |
| `chat_fun`（聊天互動包） | 抽一個人／抽人／點名、簽到 Embed（`簽到`、`!checkin`）、今日運勢、「好耶」自動加反應 |
| `welcome`（歡迎語包） | 新成員加入時發歡迎 Embed（`type:join`） |
| `booster`（加成者回覆包） | 有人加成時發感謝 Embed（`type:boost`） |

- 合併模式下，和現有規則一模一樣的規則會被跳過；套用後超過規則上限就整包拒絕。
- 範本的觸發字和回覆都是中文，套用後就是你伺服器自己的規則，想改就改。

## 匯入與匯出

- `export` 會把所有規則包成 `autoreplies.json`（不含忽略頻道設定和 `uservar`／`guildvar` 的值）。
- `import` 的 `merge` 預設「否」，會用檔案內容**整份取代**現有規則；選「是」則接在現有規則後面。超過規則上限會拒絕匯入。
- 匯入時不會檢查每條規則的格式，請只匯入從 `export` 匯出（或照同樣格式寫）的檔案。

## 基本變數

| 變數 | 內容 |
| --- | --- |
| `{user}` | 觸發者的提及（@） |
| `{author}`、`{member}` | 觸發者的使用者名稱（不是伺服器暱稱） |
| `{id}`、`{authorid}` | 觸發者 ID |
| `{authoravatar}` | 觸發者頭像網址 |
| `{authorbanner}` | 觸發者橫幅網址 |
| `{authorcreated}` | 觸發者帳號建立時間，格式 `YYYY/MM/DD HH:MM:SS` |
| `{role}` | 觸發者最高的身分組名稱 |
| `{content}` | 觸發訊息的完整內容 |
| `{channel}` | 頻道名稱 |
| `{guild}`、`{server}` | 伺服器名稱 |
| `{guildid}` | 伺服器 ID |
| `{guildicon}`、`{guildbanner}` | 伺服器圖示／橫幅網址 |
| `{guildowner}`、`{guildownerid}` | 伺服器擁有者名稱／ID |
| `{guildmembers}` | 伺服器成員數 |
| `{guildroles}` | 身分組數量 |
| `{guildboosts}` | 加成數 |
| `{null}` | 空字串，拿來在 `if` 裡判斷「沒東西」 |
| `\n`、`\t` | 換行、Tab |

> **小提醒：**圖示、橫幅這類網址變數，對象沒設定圖片時會回傳空字串。觸發者訊息或名稱裡的大括號不會被當成語法執行，所以有人故意打 `{mention:true}` 也沒辦法逼我 @everyone。

## 日期與時間

| 變數 | 內容 |
| --- | --- |
| `{date}` | `YYYY/MM/DD` |
| `{year}`、`{month}`、`{day}` | 年、月、日（月日補零） |
| `{time}` | 12 小時制，例如 `下午 08:23` |
| `{time24}` | 24 小時制，例如 `20:23` |
| `{hour}`、`{minute}`、`{second}` | 時（24 小時制）、分、秒，皆補零 |
| `{timemd:樣式}` | Discord 時間戳記，樣式可用 `t` `T` `d` `D` `f` `F` `R`；每個人會看到自己時區的時間 |

> **小提醒：**日期時間變數用的是 Bot 主機的時區，目前是 `Asia/Taipei`（UTC+8）。`{time}` 的上午／下午會跟著伺服器語言顯示。

## 內容切片

`{contentsplit:...}` 把觸發訊息用空白切成一個個詞，索引從 0 開始（`0` 通常就是觸發字本身）：

| 寫法 | 結果 |
| --- | --- |
| `{contentsplit:0}` | 第 1 個詞 |
| `{contentsplit:1}` | 第 2 個詞 |
| `{contentsplit:1-}` | 從第 2 個詞到最後 |
| `{contentsplit:-4}` | 從開頭到第 5 個詞（索引 0–4） |
| `{contentsplit:1-2}` | 第 2～3 個詞（範圍結尾有包含） |

超出範圍會回傳空字串。舊寫法 `{contentsplit(1)}` 也還能用，而且支援負數，例如 `{contentsplit(-1)}` 是最後一個詞。

## 數學

用 `{math:(算式)}` 計算，外面一定要包一層括號：

- 只支援 `+ - * /` 和括號；裡面可以先放其他變數，例如 `{math:({contentsplit:1}+5)}`、`{math:({hour}+1)}`
- 每個數字要在 `-1000 ~ 1000` 之間，算式最長 300 字
- 結果是整數就顯示整數，否則最多顯示 10 位小數
- 除以 0 或算式不合法會被當成語法錯誤；變數代入後不是數字的話，那一段會變成空的

> **小提醒：**檢查語法時，`math` 裡的變數會先當成 0 代入，所以把變數放在除數（例如 `{math:(10/{contentsplit:1})}`）會被判定成除以 0，整則回覆都不會送出。

## 隨機、互動與狀態

| 變數 | 內容 |
| --- | --- |
| `{random}` | 1–100 的隨機整數 |
| `{randint:最小-最大}` | 指定範圍的隨機整數，例如 `{randint:1-6}` |
| `{random_user}` | 從這個頻道最近 50 則訊息的發言者（不含 Bot）隨機抽一位，顯示名稱、不會 @ 到人 |
| `{react:表情}` | 幫觸發訊息加反應；可用 Unicode 表情、`<:名稱:ID>` 或本伺服器自訂表情的 ID |
| `{sticker:貼圖ID}` | 附上本伺服器的貼圖 |
| `{newmsg:秒}` | 後面的內容改成另一則新訊息，在觸發後幾秒送出 |
| `{edit:秒}` | 等幾秒後，把目前這則自動回覆整則改成後面的內容 |
| `{mention:true}`、`{mention:false}` | 允許／不允許 @everyone、@here 和身分組提及 |
| `{uservar:key}` | 讀取觸發者在這個伺服器的個人變數 |
| `{uservar:key:value}` | 寫入觸發者的個人變數，不會輸出文字 |
| `{guildvar:key}` | 讀取伺服器變數 |
| `{guildvar:key:value}` | 寫入伺服器變數，不會輸出文字 |

- `{newmsg:秒}` 每則回覆最多 2 個、`{edit:秒}` 最多 4 個，秒數都只能 1–3。`newmsg` 的秒數從觸發當下起算；`edit` 則是接在前一次編輯之後再等。
- 預設只允許 @使用者；要 @everyone 或身分組請加 `{mention:true}`。
- `uservar` 每人在每個伺服器最多 5 個 key、`guildvar` 每個伺服器最多 10 個 key；key 和 value 都最長 100 字。額度滿了就寫不進新 key（已存在的 key 還是能更新）。

## 條件判斷

三種寫法：

```text
{if:條件:成立內容:else:不成立內容}
{if:條件:成立內容:不成立內容}
{if:條件:成立內容}
```

- 運算子：`==`、`!=`、`<=`、`>=`、`&&`、`||`（沒有 `<`、`>`）。
- `&&` 比 `||` 先算；`true`／`false` 當布林值、純數字當數字比較，其他當字串比較；`<=`、`>=` 兩邊型別不同時改用字串比較。
- 可以巢狀，`if` 裡面再塞 `if`。
- 條件本身不能有冒號；成立內容裡有冒號時請用 `:else:` 寫法，不然會在第一個冒號被切開。

```text
{if:{contentsplit:1}==true:You sent true!:else:Its false}
{if:{contentsplit:1}!={null}:你有輸入內容:else:空白}
{if:{contentsplit:2}>=10:大於等於 10:else:小於 10}
{if:{contentsplit:1}==true&&{hour}>=12:午安 true:else:還不是午安時間}
{mention:true}@everyone 維護開始
```

## Embed 回覆

| 指令 | 內容 |
| --- | --- |
| `{embedtitle:標題}` | 標題 |
| `{embeddescription:內容}` | 內文 |
| `{embedurl:網址}` | 標題連結 |
| `{embedcolor:顏色}` | 側邊顏色，十六進位，例如 `57F287`、`#57F287`、`0x57F287` |
| `{embedimage:網址}` | 大圖 |
| `{embedthumbnail:網址}` | 縮圖 |
| `{embedauthor:名稱}`、`{embedauthorurl:網址}`、`{embedauthorimage:網址}` | 作者列 |
| `{embedfooter:文字}`、`{embedfooterimage:網址}` | 頁尾 |
| `{embedtime:true}` | 在頁尾加上目前時間 |
| `{embedfield:欄位名稱:內容}` | 新增欄位（最多 25 個，不並排） |

- 裡面都能再塞其他 `{}` 變數；Embed 指令以外的文字會變成訊息本文，和 Embed 一起送出。
- 代入後是空的欄位會被略過，顏色格式不對就不上色。

```text
{embedtitle:簽到成功}
{embedurl:https://example.com}
{embeddescription:{user} 在 {date} {time24} 完成簽到}
{embedauthor:系統}
{embedauthorurl:https://example.com/profile}
{embedauthorimage:{authoravatar}}
{embedcolor:57F287}
{embedfield:伺服器:{guild}}
{embedfooter:AutoReply Template}
{embedfooterimage:{authoravatar}}
{embedtime:true}
```

## 常見範例

基本招呼：

```text
模式: contains
觸發字: 哈囉, hello
回覆: 哈囉 {user}
```

`!say aaa` 複讀機：

```text
模式: starts_with
觸發字: !say
回覆: {contentsplit:1-}
```

早安判斷：

```text
模式: starts_with
觸發字: 早安
回覆: {if:{hour}>=5:{if:{hour}<=11:早安 {user}:else:現在都 {time24} 了還早安}}
```

條件分支與簡寫：

```text
模式: starts_with
觸發字: check
回覆: {if:{contentsplit:1}==true:你輸入了 true:else:你沒有輸入 true}
```

```text
{if:{contentsplit:1}==true:Yes:No}
```

Embed 簽到：

```text
模式: equals
觸發字: 簽到
回覆: {embedtitle:簽到成功}{embeddescription:{user} 在 {date} {time24} 完成簽到}{embedcolor:57F287}{embedfield:伺服器:{guild}}
```

延遲訊息／編輯（倒數）：

```text
模式: equals
觸發字: 倒數
回覆: 3...{edit:1}2...{edit:2}1...{newmsg:3}開始
```

記住使用者變數：

```text
模式: starts_with
觸發字: !pet
回覆: {uservar:pet:{contentsplit:1-}}已記住你的寵物
```

```text
模式: equals
觸發字: !mypet
回覆: 你記住的寵物是：{uservar:pet}
```

數學＋變數：

```text
模式: starts_with
觸發字: 算
回覆: 答案：{math:({contentsplit:1}+5)}
```

## 測試與除錯

- `/autoreply test <response>` 會用「你」當觸發者、在目前頻道、以一則固定的測試訊息當觸發內容來代入模板。`newmsg`／`edit` 不會真的延遲執行，而是在預覽裡列成 `[newmsg 3s] ...`、`[edit 1s] ...`；反應也不會真的加上去。注意：`uservar`／`guildvar` 的寫入**會真的寫進去**。
- `starts_with` 搭配 `{contentsplit:1-}` 很適合做簡單指令。
- 完全沒反應時，依序檢查：
    - 模板有沒有語法錯誤（先丟 `/autoreply test` 看看）
    - `/autoreply ignore` 或規則的頻道限制有沒有擋到
    - 觸發機率是不是不到 100
    - 是不是前面另一條規則先吃掉了這則訊息
    - 有沒有撞到每秒 3 則的限流
    - 我在那個頻道有沒有發言權限
