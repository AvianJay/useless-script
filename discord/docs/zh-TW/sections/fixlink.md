# 🔗 FixLink — 連結修復 管理員 自動化

Twitter/X、Instagram、TikTok 的連結丟進 Discord 常常只剩一行網址，預覽死給你看。開了 FixLink 之後，我會自動把這些連結換成能正常顯示預覽的修復版，大家不用點出去也看得到內容。功能預設關閉。

| 指令 | 說明 |
| --- | --- |
| `/fixlink settings` | 開啟互動式設定面板（只有你看得到） |

## 設定面板

- `/fixlink settings` 預設需要「管理伺服器」和「管理 Webhook」權限，只有開面板的那個人能操作，5 分鐘後失效。
- 第一排按鈕依序是：功能開關、移除追蹤、Webhook 模式、Webhook 條件（全部連結／僅追蹤碼）。
- 用選單挑內建平台，可以逐一啟用、停用，並指定它的「主要修復服務」；自訂平台也是在這裡新增、編輯、停用、刪除。
- 同一份設定也能在 `/gettingstarted` 或[伺服器面板](/panel/)修改。

## 發送模式

- **一般回覆**（預設）：我會回覆原訊息，每個連結一行，格式是「平台名稱（連到原連結）・作者頁・主要修復服務」。作者頁只有 Twitter/X、Instagram、TikTok、Bluesky、Newgrounds、Threads 抓得到時才會出現。原連結包在 `||...||` 暴雷標記裡的話，修復回覆也會包成暴雷。7 秒內修復連結沒長出預覽，這則回覆會自動刪掉；有預覽的話會收起原訊息的預覽，免得洗版。
- **Webhook 替換**：用發文者的名稱和頭像重送一份「連結已換成修復版」的訊息（附件也一起帶過去），再刪掉原訊息。7 秒內沒有預覽的話，會把 Webhook 訊息改回原文。Webhook 訊息附有刪除按鈕，只有原作者能按。
- Webhook 條件可以選「全部連結」或「僅追蹤碼」；後者只有在至少一個支援連結帶了額外 query 或 fragment 時才走 Webhook，乾淨的連結照樣用一般回覆。
- 平台辨識內容必需的 query 不算追蹤碼，例如 YouTube 的 `v`、`t`，Instagram 的 `img_index`，Bilibili 的 `p`。
- 原訊息是回覆別人的訊息、含貼圖、投票或語音訊息，或我缺少權限（管理訊息、上層頻道的管理 Webhook、有附件時的附加檔案），或換完連結超過 2000 字時，Webhook 模式會保留原文並改用一般回覆。

## 移除追蹤

開啟後，修復連結和回覆裡的原連結都會拿掉追蹤參數：

- 內建平台只保留辨識內容必需的 query（例如 YouTube `v`、Instagram `img_index`、Bilibili `p`），fragment 也會移除。
- Threads 網址的 query 和 fragment 全部移除。
- 自訂平台只保留你設定的 query keys；沒設定就全部保留。

## 內建平台

共 22 個：Threads、Twitter/X、Instagram、TikTok、Reddit、Facebook、Bilibili、Pixiv、Pinterest、YouTube、Twitch、Bluesky、Spotify、Mastodon、Tumblr、DeviantArt、Imgur、Weibo、Newgrounds、PTT、Roblox、Fur Affinity。

- Spotify、Mastodon、Tumblr、Imgur、YouTube 預設停用，需要的話在面板裡一個一個打開。
- 有些平台不只一個修復服務（例如 Twitter/X 有 FxTwitter、VxTwitter），面板選定的主要修復服務在一般回覆和 Webhook 兩種模式都會用。
- 只認程式內建的精確來源網域與路徑規則，只用 HTTPS 修復服務；Awesome Fixers 清單裡的惡搞網域和已停止的服務都沒收。服務挑選參考 [FixTweetBot Awesome Fixers](https://github.com/Kyrela/FixTweetBot#awesome-fixers)。

## Threads

- 支援 `threads.com`、`threads.net` 的 `/@user/post/id` 文章連結和 `/share/code` 分享連結。
- 可選 FzThreads（預設）或 FixEmbed；FixEmbed 要能取得正式文章網址才會產生，否則改用 FzThreads。
- `/share/code` 會先在時間限制內解析成正式文章網址，再用正式路徑產生修復連結；解析失敗才退回 FzThreads 的分享網址。
- `/share/code` 一律視為帶追蹤碼，所以「僅追蹤碼」條件下也會走 Webhook。

## 自訂平台

內建沒有的網站可以自己加，每個伺服器最多 10 個：

- 來源：平台名稱（1～40 字）、1～5 個精確來源網域、1～5 個路徑前綴（以 `/` 開頭），以及去追蹤時要保留的 query keys（可留空）。
- Fixer：只接受結構化的 query fixer，也就是「HTTPS endpoint＋放原網址的參數名＋最多 10 組靜態 query」，產生的連結長得像 `https://example.com/embed?url=原連結`。
- 不接受 wildcard、regex、IP、`{url}` 範本或網域替換，也不能蓋掉內建平台的網域。
- 「僅追蹤碼」條件只會檢查有設定保留 query keys 的自訂平台；沒設定的話，我不會亂猜哪些參數是追蹤碼。

## 不會處理的訊息

只處理真人在伺服器裡發的新訊息。機器人、Webhook 發的訊息、編輯後才加上的連結，以及用 `<https://example.com/...>` 包起來（刻意不要預覽）的連結都會略過。

> **小提醒：**修復服務都是第三方網站，偶爾掛掉不是我的鍋……好啦可能有一點 (´・ω・`) 某個平台一直沒預覽的話，去面板換一個主要修復服務通常就好了。
