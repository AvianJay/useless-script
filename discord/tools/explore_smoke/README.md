# Explore 冒煙測試

在本機用無頭 Chrome 把 Explore 遊戲實際跑起來，後端用的是正式的 `Explore.py` 處理函式，
只有 Discord 是假的。不需要 Discord 帳號、不需要 bot token，也不會連到外部網路。

## 需求

- Node 22 以上（使用內建的 `WebSocket`）
- Chrome 或 Chromium（不在預設位置時設定 `CHROME_PATH`）
- 能跑 bot 的 Python 環境（Windows 預設用 `py -3`，其他平台用 `python3`，可用 `PYTHON` 覆寫）
- `discord/Explore` submodule 已經 checkout

## 用法

在 `discord/tools/explore_smoke/` 下執行：

```
node driver.mjs scenarios/boot.mjs
node driver.mjs scenarios/village.mjs
node driver.mjs scenarios/integration.mjs
node driver.mjs scenarios/story.mjs
node driver.mjs scenarios/space.mjs
node driver.mjs scenarios/cache.mjs
node driver.mjs scenarios/i18n.mjs
node driver.mjs scenarios/rooms.mjs
node driver.mjs scenarios/seats.mjs
node driver.mjs scenarios/board.mjs
node driver.mjs scenarios/growth.mjs
node driver.mjs scenarios/jukebox.mjs
node driver.mjs scenarios/visitors.mjs
node driver.mjs scenarios/idle.mjs
node driver.mjs scenarios/status.mjs
node driver.mjs scenarios/paintings.mjs
node driver.mjs scenarios/move.mjs
node driver.mjs scenarios/stickers.mjs
node driver.mjs scenarios/voice.mjs
node driver.mjs scenarios/mascot.mjs
node driver.mjs scenarios/street.mjs
node driver.mjs scenarios/wander.mjs
```

結束代碼：`0` 通過、`1` 情境失敗、`2` 情境通過但頁面有 JS 錯誤。

| 情境 | 內容 |
|---|---|
| `boot` | 開發模式開機：不用點擊就進大廳、Effekseer 在進大廳後才載入、動畫特效仍會顯示 |
| `village` | 劇情村莊：兩扇死路的門維持上鎖、南邊出口回到大廳可行走的位置 |
| `integration` | 假 SDK 登入（含登入往返次數）→ Socket 加入房間 → 量測寫入（前端有記錄登入步驟時，也檢查 `login_step_ms`）→ 版面支援（前端有待機顯示時，也檢查熱狀態只在手機訂閱、子母畫面有通知待機顯示）→ token 更新 → 伺服器斷掉 token 過期的連線後自動換 token 重連 → bot 重啟後自動重連 |
| `i18n` | 遊戲內語言跟隨玩家的 Yee Bot 語言：系統用語、劇情對話與選項、plugin 介面、API 回傳的任務名稱，三種語言各跑一次（需要有多語系的前端版本） |
| `space` | 伺服器空間：從伺服器開啟會進到該伺服器的空間、管理員放的圖塊存到後端且重開後還在、公開空間可參觀但不能編輯、進不去的私人空間會回到大廳（需要有合併登入的前端版本） |
| `rooms` | 空間家具：管理員擺放與收回、家具會擋路、重開後還在、管理員在面板開放成員佈置、成員只能收回自己的、公開空間的訪客不能佈置（需要有家具的前端版本） |
| `seats` | 座位（兩個玩家）：確定鍵坐下並畫在椅子前面、後加入的玩家看得到誰坐著、另一位玩家坐下時本機畫出坐姿、點地圖起身並走過去、有人坐的位子被拒絕、點座位走過去坐下、家具被收走時兩人都起身（需要有座位的前端版本） |
| `board` | 留言簿（兩個玩家）：家具疊圖、確定鍵打開時角色不動、在輸入框打字按 Enter 留言（Enter 不會傳給遊戲）、複本貼到假的 Discord 橋接頻道、冷卻時間內的第二則被拒絕並在面板顯示原因、Esc 關閉且不開選單、另一位玩家留言時出現提示與驚嘆號、點留言簿走過去打開、刪除要按兩次且 Discord 複本一起刪、點背景關閉、收起留言簿後留言還在、以成員身分重開只能刪自己的（需要有留言簿的前端版本） |
| `growth` | 共同成長（兩個玩家）：空間資料帶著累積時間、佈置面板顯示進度與下一件、未解鎖的家具上鎖且點了只顯示說明、繞過前端直接送出也被伺服器拒絕、兩位玩家各算一分鐘並跨過門檻時兩人都收到通知、解鎖後可以擺放、全部解鎖後面板顯示完成、疊圖的宴會長桌與最高門檻的紀念碑、重開後累積時間還在、沒有佈置權限的成員在同一個位置看到唯讀的成長卡片並即時更新（計時改用 `/__test/growth/tick` 手動推進；需要有共同成長的前端版本） |
| `jukebox` | 自動風琴（兩個玩家）：沒在播放時安靜、卡片說明用途；Yee 開始播放時風琴上方顯示曲名並飄出音符、另一位成員也收到、送出的內容沒有播放進度；卡片顯示曲目，不在語音頻道時只有連結按鈕；Esc 關閉且不開選單；暫停時卡片顯示暫停、不再飄音符；和 Yee 在同一個語音頻道時卡片可以打開原本的音樂播放器；語音頻道對成員隱藏時兩人的風琴都安靜下來；播放中重開時馬上看到曲名（不用等計時）；停止播放後安靜（計時改用 `/__test/music/tick` 手動推進；需要有自動風琴的前端版本） |
| `visitors` | 門牌與最近來過的人（兩個玩家）：先放幾筆之前的到訪（兩位成員、一位其他伺服器的訪客、一筆超過一週）；以成員進入時提示列帶出最近來過的成員；門口右邊的門牌畫出伺服器名稱與圖示；確定鍵打開卡片，成員由新到舊、不含自己、沒有超過一週的、其他伺服器的訪客只算人數；另一位玩家進來後標「在這裡」；勾選不要列出時刪掉自己的紀錄、再進來也不記，取消後又會記；在自己不是成員的公開空間看不到名單，到訪紀錄不存名字（需要有門牌的前端版本） |
| `idle` | 待機顯示（手機平台）：直接數 PIXI `render()` 的呼叫次數與邏輯幀數，各量 3 秒。站著時每個邏輯幀都重繪；坐下約 2 秒後降到每秒 30 次重繪、邏輯仍是每秒約 60 次；坐著按一下鍵立刻恢復、2 秒後再降；起身立刻恢復；子母畫面站著也降到 30；熱狀態 SERIOUS 時站著 30、坐著 20；降溫後回到坐著的 30，起身後不再限制；最後暫停 ticker、用半幀的 tick 手動推 120 次模擬 120Hz 螢幕，沒跑邏輯的 tick 不重繪（需要有待機顯示的前端版本） |
| `status` | 狀態文字與 bot 的狀態訊息（兩個玩家）：空間沒人時貼出狀態訊息；進入後下一輪列出玩家、內容沒變時不編輯；在聊天面板選狀態，伺服器確認後畫在頭上；自訂文字經過聊天禁字過濾、顯示過濾後的版本；伺服器斷線重連後自動補送狀態；另一位玩家（一般成員）進來時 `room_state` 帶著狀態、不帶成員身分，坐下並選自己的狀態，本機畫在名字上面；狀態訊息坐著的人排前面、自訂文字跳脫 Markdown、顯示 @everyone 看得到的語音頻道正在播的歌；選擇不被列出的人只算人數；清除狀態後頭上的字消失；@everyone 看不到的語音頻道不顯示曲名；在 Discord 刪掉訊息後下一輪就關掉、不再編輯（假的頻道記錄傳送、編輯與刪除，計時改用 `/__test/status-message/tick` 手動推進；需要有狀態文字的前端版本） |
| `paintings` | 表情符號掛畫（兩個玩家）：牆面判斷（內牆與地圖櫃子上面的牆可以；地圖畫了裝飾的牆、地板、外牆不行；暫時把一格改成牆，牆下面還是牆時也不行）；佈置面板點掛畫先打開表情符號選擇，只列出所有人都能用的自訂表情符號、依名字排序；選好後面板縮圖換成那個表情符號；點地板或有裝飾的牆在送出前就被拒絕；掛上牆後存了表情符號、畫在角色下面一層、畫框中間是那個表情符號的顏色，另一位玩家收到的物件帶著表情符號；整合服務管理、限定身分組與不存在的表情符號被伺服器拒絕，圖片網址也不代理；點掛畫時提示列顯示名字；在 Discord 刪掉的表情符號重開後畫框還在、畫問號、名字還記得，選擇清單少一個；表情符號載入失敗加上伺服器圖示載入失敗時，開選單再回到地圖都不會出現「載入失敗」畫面；用收回工具拿下來（表情符號的圖由假的 CDN 產生單色方塊；需要有掛畫的前端版本） |
| `move` | 移動家具（兩個玩家）：另一位玩家坐在別人放的沙發上；管理員選「✋ 移動」、點沙發拿起來，沙發畫淡、面板顯示名字；新位置蓋到圓凳時在送出前就被拒絕；放到新位置後存起來、兩邊都看到、座位跟著移動、坐著的玩家被叫起來；往旁邊挪一格（和自己原本的位置重疊）可以；點原位等於放回去、不送任何東西；掛畫沿著牆移動，不能放到地板，表情符號還在；成員可以移動自己放的仙人掌，點別人的沙發只顯示說明，直接送出也被伺服器拒絕（需要有移動家具的前端版本） |
| `stickers` | 貼圖海報（兩個玩家）：佈置面板點海報先打開貼圖選擇，只列出遊戲畫得出來的貼圖（沒有 Lottie、沒有暫時不能用的）、依名字排序，圖是後端縮成 96 像素的版本；掛畫的表情符號選擇用同一次請求的結果，不再發第二次；選好後面板縮圖與說明換成那張貼圖；點地板在送出前就被拒絕；貼上牆後存了貼圖（沒有表情符號）、畫在角色下面一層，動畫貼圖畫第一格、比表情符號掛畫大，另一位玩家收到的物件帶著貼圖；Lottie、暫時不能用、表情符號的 id 與不存在的貼圖被伺服器拒絕，圖片網址也不代理；點海報時提示列顯示名字；重開後 GIF 貼圖畫第一格，在 Discord 刪掉的貼圖海報還在、畫問號、名字還記得，選擇清單少一張；用移動工具沿著牆移動，貼圖還在；用收回工具拿下來（貼圖原檔由假的 CDN 產生 320×320 的單色檔，經過真的縮圖；需要有貼圖海報的前端版本） |
| `voice` | 語音看板（兩個玩家）：還沒擺看板時誰都收不到語音資料；管理員擺上看板後，每個人只收到自己看得到的頻道（「Staff」只有管理伺服器的人看得到，另一位玩家收不到），bot 不列出；看板的燈亮起；卡片列出每個人，現在也在房間裡的標「在這裡」，只用 Discord 的人顯示靜音；自己加入、別人離開語音時（真的 `on_voice_state_update` 監聽，不靠計時）馬上更新，兩邊都看到；管理員在卡片裡關掉後只送「已關閉」、不再送名字，關著時有人進語音也不送，再打開恢復；重開後一進空間就拿到看板內容；收掉看板後語音變化與補漏計時都不再送（語音頻道是假的；需要有語音看板的前端版本） |
| `mascot` | 吉祥物（兩個玩家）：先放一隻寂寞的柴犬（摸過 3 次、最後一次 4 天前），空間差 1 分鐘到 Lv.2；擺好後畫出名字與等級、用 Nature.png 的柴犬；60 個走動目標都是房間裡的地板，不會在家具上、不會在門口那一排；寂寞時跑到玩家前面打招呼並顯示提示；點牠打開卡片、角色不會走過去、卡片開著不能走；卡片顯示名字、等級、心情、次數與 20 小時的規則；摸一下算進次數、冒出愛心、心情變好，伺服器記的是自己的名字；連點兩下只送一次、今天第二次摸不算；另一位玩家摸了之後，卡片的今天名單列出這位玩家、不含自己；一般成員改設定被拒絕；管理員改名（禁字過濾）並換成黑貓，名字欄位換成存下來的名字，另一位玩家也收到；共同成長跨過 1 小時後牠升到 Lv.2、變大一點；Esc 關卡片，站在旁邊按確定鍵打開；藏起來後管理員看到半透明、按鈕停用，另一位玩家摸不到；以一般成員重開看不到牠，而且算出的 60 個走動目標和第一次一樣（需要有吉祥物的前端版本） |
| `street` | 街（大廳的公開空間目錄與隨機拜訪的門）：走到導覽員面前按確定鍵打開目錄，只列出任何人都進得去的空間（私人空間不列），有名稱與吉祥物，打開時不能走、Esc 關閉；家改成公開、另一位玩家在裡面時，家排第一、標「你的伺服器」與在裡面的人數；按「前往」以訪客身分進到公開空間（不能佈置），匿名計數記一次跨伺服器拜訪；在那個空間裡打開目錄，自己所在的標「你在這裡」，隨機拜訪找不到別處可去（不挑現在所在的、也不挑自己是成員的）；回大廳走到門前按確定鍵，被帶到公開空間；公開空間改成私人後，門顯示沒有地方可去、留在大廳（需要有街的前端版本） |
| `story` | 劇情進度：序章結束後旗標自動存到伺服器、重新開啟後傳送門可直接去村莊、舊玩家自動補旗標（需要有劇情存檔的前端版本） |
| `wander` | 吉祥物走到一半時，管理員用佈置面板把小桌擺在牠路線的第三格：牠重新找路，一路上（再加上下一輪的一點時間）從來沒有站在家具上，桌子也還在（需要有這個修正的前端版本） |
| `cache` | 素材快取：經過模擬的 Discord 代理（`/__discord/`）和直接開 `/explore/` 時，所有素材都走版本化路徑並帶 `immutable` |

環境變數：

- `SMOKE_PLATFORM=desktop|mobile`：`integration` 中假 SDK 回報的平台（預設 `desktop`）
- `SMOKE_CLICK=1`：測試仍有「點擊開始」的舊版前端時使用
- `SMOKE_LEGACY_LOGIN=1`：後端對合併登入端點回 404，用來測新前端配舊後端時的相容路徑
- `SMOKE_SHOTS=<資料夾>`：`boot`、`i18n`、`rooms`、`seats`、`board`、`growth`、`jukebox`、`visitors`、`status`、`paintings`、`move`、`stickers`、`voice`、`mascot` 與 `street` 會把截圖存到這裡
- `SMOKE_KEEP=1`：通過時也保留暫存資料夾（資料庫與 `backend.log`）；預設只有失敗時保留。headless Chrome 的設定檔每次跑完都會刪掉
- `SMOKE_PORT`：後端使用的連接埠（預設 8766）

## 運作方式

- `mock_backend.py` 匯入正式的 `Explore` 模組，把資料庫換成暫存檔，並把 Discord 的
  OAuth 交換與使用者查詢換成假資料；其餘對外請求一律丟出例外。另外提供 `/__test/*`
  路由讓情境讀取狀態、清除 token。`/__discord/` 模擬 Activity 的網域：根對應
  `/` → `/explore`，而且像 Discord 的代理一樣自己跟轉址，瀏覽器看不到 302。
  路由讓情境讀取狀態、清除 token、切換測試使用者的管理權限、以別人的身分放家具，
  在後端行程裡開第二個 Socket.IO 用戶端（`/__test/peer/*`）當作另一位玩家，
  以及把家的聊天橋接到假的 Discord 頻道（`/__test/bridge/1`，傳送與刪除都記在 `/__test/state` 的 `bridge`）。
  共同成長的每分鐘計時不會自己跑：`/__test/growth/<分鐘>` 設定累積時間，`/__test/growth/tick` 推進一輪。
  狀態訊息貼在假的頻道（`/__test/status-message/post`），每 20 秒的檢查改用 `/__test/status-message/tick`，
  傳送、編輯與刪除記在 `/__test/state` 的 `status_log`；`/__test/status-message/delete-in-discord` 模擬有人在 Discord 刪掉訊息。
  家有五個假的自訂表情符號（三個能掛、一個整合服務管理、一個限定身分組）；表情符號圖片的路由本身是真的（伺服器圖示仍是假的路由），
  只把抓 Discord CDN 的那一步換成單色 PNG（抓過的網址記在 `emoji_fetches`）。`/__test/emoji/delete/<id>` 模擬在 Discord 刪掉表情符號，
  `/__test/icon-broken/1` 讓伺服器圖示回 404。
  家也有五張假的貼圖（PNG、APNG、GIF 三張能貼，一張 Lottie、一張暫時不能用）；貼圖圖片的路由與縮圖是真的，
  只把抓 CDN 的那一步換成 320×320 的單色檔（動畫的第二格是黑色，抓過的網址記在 `sticker_fetches`）。`/__test/sticker/delete/<id>` 模擬在 Discord 刪掉貼圖，
  `/__test/place-object/<item>/<x>/<y>?sticker=<id>` 替另一位成員貼海報。
  家有兩個假的語音頻道：「Lounge」所有成員看得到，「Staff」只有管理伺服器的人看得到。`/__test/voice/join/<頻道>/<user id>/<名字>`（`?mute=1`、`?deaf=1`、`?bot=1`）與
  `/__test/voice/leave/<user id>` 讓人進出語音，並呼叫真的 `on_voice_state_update`；`/__test/voice/tick` 推進一輪 30 秒的補漏計時。
  `/__test/server-config/<guild id>` 改假伺服器的 Explore 設定（`enabled`、`is_public`、`require_join`）。
  `/__test/mascot` 設定家的吉祥物（種類、名字、藏起來、次數、最後被摸是幾小時前），`/__test/peer/mascot-pet` 與 `/__test/peer/mascot-settings` 讓另一位玩家摸牠或試著改設定。
- 假的 bot 在三個伺服器裡：測試使用者是第一個的成員（有管理伺服器權限），第二個是公開空間，
  第三個是私人空間。
- `integration`、`i18n`、`space`、`rooms`、`seats`、`board`、`growth`、`jukebox`、`visitors`、`idle`、`status`、`paintings`、`move`、`stickers`、`voice`、`mascot` 與 `street` 用 `<client id>.discordsays.com` 這種網址開啟遊戲（Chrome 的
  `--host-resolver-rules` 把它指回本機），因為遊戲會從網址讀取 client id。
- `harness.mjs` 負責啟動與強制結束後端（模擬 bot 重啟），並在瀏覽器端用假的
  Discord SDK 取代 `embedded-app-sdk`。
- `driver.mjs` 透過 Chrome DevTools Protocol 操作頁面。

## 這套測試「沒有」涵蓋的事

通過不代表在 Discord 裡沒問題。以下只能用真的 Discord 與實機確認：

- 真實 Discord 用戶端的 SDK 行為（授權視窗、方向鎖、子母畫面、安全區的實際數值）
- Discord 代理（`discordsays.com`）的實際行為：`cache` 只模擬了「自己跟轉址」這一點，
  代理改寫的標頭、注入的 shim 與 WebSocket 處理仍要在 Discord 裡確認
- 手機上的效能、溫度、鍵盤與背景切換
- 待機顯示真的省下多少電、降了多少溫度：`idle` 只在 headless Chrome（60Hz）數重繪次數；
  Discord 實際送出的熱狀態、子母畫面的切換都沒有量到；120Hz 只用手動 tick 模擬，沒有在真的高更新率螢幕上跑過
- 兩個以上的「真實」遊戲畫面同時在線（`seats` 的第二位玩家是後端裡的 Socket.IO 用戶端，不是另一個遊戲畫面）、伺服器清單畫面、需要先加入伺服器的邀請流程
- 音樂播放器與聊天橋接（需要語音頻道與真的 Discord 頻道；`board` 的橋接頻道是假的，只確認後端有呼叫傳送與刪除；`jukebox` 的音樂狀態與語音頻道權限是假的，真的 Music 模組與 Discord 的權限計算沒有跑到）
- 手機上在留言簿輸入框打字（螢幕鍵盤、輸入法）
- 狀態訊息在真的 Discord 頻道裡的樣子：嵌入訊息的排版、按鈕能不能從頻道開啟 Activity、Discord 對編輯的速率限制、`on_ready` 之後的計時迴圈；`status` 只檢查送給假頻道的內容
- 掛畫真的從 Discord CDN 抓表情符號（大小參數、動畫表情符號取第一格、CDN 的錯誤）；`paintings` 的圖是假的單色方塊
- 語音看板用的是真的 Discord 語音狀態與頻道權限：`voice` 的頻道、成員與權限都是假的，真的 `channel.members`、`permissions_for` 與 Discord 送語音事件的頻率沒有跑到
- 海報真的從 Discord CDN 抓貼圖（`.png`／`media.discordapp.net` 的 `.gif` 網址、真的 APNG 第一格是不是空白、CDN 的錯誤）；`stickers` 的原檔是 Pillow 產生的單色檔
- 吉祥物在兩個「真實」遊戲畫面裡走到同一格：`mascot` 只比對同一個畫面重開前後算出的目標；不同裝置的時鐘差幾秒時，牠會晚幾秒走
- 公開空間目錄在很多伺服器時的樣子與速度：假的 bot 只有三個伺服器，目錄最多兩列；排序規則只有單元測試
- 共同成長的真實計時迴圈（每分鐘一次、閒置 30 分鐘後不算）跑一段時間的結果；閒置規則只有單元測試
