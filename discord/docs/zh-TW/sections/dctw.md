# 🗳️ dctw — DCTW 瀏覽器

DCTW（[dctw.xyz](https://dctw.xyz)）是台灣的 Discord 機器人、伺服器與模板列表網站。懶得開瀏覽器？直接在 Discord 裡逛清單、搜尋、看詳細介紹，還能幫喜歡的項目投票、把自己的項目置頂（bump）衝一波曝光。私訊和使用者安裝也能用。

| 指令 | 說明 |
| --- | --- |
| `/dctw bot browse [sort]` | 瀏覽機器人清單，排序可選最新、票數、伺服器數、最近置頂（預設最近置頂） |
| `/dctw bot search <keyword> [sort]` | 搜尋機器人 |
| `/dctw bot vote <target>` | 幫機器人投票，`target` 填機器人 ID 或直接提及它 |
| `/dctw bot bump <target>` | 置頂機器人 |
| `/dctw bot bumpall` | 一次置頂你所有的機器人 |
| `/dctw server browse [sort]` | 瀏覽伺服器清單，排序可選最新、票數、成員數、最近置頂 |
| `/dctw server search <keyword> [sort]` | 搜尋伺服器 |
| `/dctw server vote <target>` | 幫伺服器投票，`target` 填數字 ID |
| `/dctw server bump <target>` | 置頂伺服器 |
| `/dctw server bumpall` | 一次置頂你所有的伺服器 |
| `/dctw template browse [sort]` | 瀏覽模板清單，排序可選最新、票數、最近置頂 |
| `/dctw template search <keyword> [sort]` | 搜尋模板 |
| `/dctw template vote <target>` | 幫模板投票，`target` 填數字 ID |
| `/dctw template bump <target>` | 置頂模板 |
| `/dctw template bumpall` | 一次置頂你所有的模板 |
| `/dctw bumpall` | 機器人、伺服器、模板全部一次置頂 |
| `/dctw key set <api_key>` | 儲存你的 DCTW API key |
| `/dctw key show` | 查看有沒有設定 key（只顯示前後各 4 碼） |
| `/dctw key clear` | 刪除你儲存的 key |
| `/dctw key help` | 教你去哪裡拿 API key |
| `/dctw cache-stats` | 查看清單快取的命中率等技術數據，給好奇寶寶看的 |

ID 不知道是多少？瀏覽或搜尋結果裡每一筆都有標。

## 瀏覽與搜尋

- 清單每頁 10 筆，顯示名稱、ID、票數（機器人多一欄伺服器數、伺服器多一欄成員數），用上一頁／下一頁翻，從選單挑一筆就能看詳細頁。
- **詳細頁**先顯示簡介、票數、標籤和基本資料。機器人會列出伺服器數、驗證狀態和前綴，伺服器會列出成員數與線上人數。點開標題可以看較長的介紹、社群連結、開發者、伺服器功能或管理員。
- 邀請機器人、加入伺服器、套用模板仍可直接按。支援伺服器、官方網站和 DCTW 頁面放在「⋯」選單。內容太長時會顯示節錄，完整資料請開 DCTW 頁面。
- 詳細頁按鈕：回到清單、查看留言（前 5 則，只有你看得到）、投票、置頂。
- 搜尋會在清單裡比對 ID、名稱、簡介、介紹、關鍵字與標籤，不分大小寫。
- 每種清單最多取前 300 筆排序，並快取 5 分鐘，剛在網站上改的資料可能要等一下才看得到。
- 清單本身是公開訊息，但按鈕和選單只有下指令的人能按，5 分鐘沒動就失效。

## API key

- **瀏覽和搜尋**需要 API key：有設你自己的就用你的，沒設的話改用 Bot 擁有者提供的共用 key（如果有設定的話），兩個都沒有就會請你先設定。
- **投票和置頂**一定要用你自己的 key，因為是用你的 DCTW 帳號身分去操作。
- 拿 key 的步驟：到 [dctw.xyz](https://dctw.xyz) 右上角用 Discord 登入 → 點「帳號管理」進後台 → 在個人檔案附近按「點我複製 API KEY」→ 回來用 `/dctw key set` 貼上。忘了就打 `/dctw key help`。
- key 跟著你的 Discord 帳號存，所有伺服器共用；設定、查看、清除的回覆都只有你看得到。

> **小提醒：**API key 等於你 DCTW 帳號的通行證，不要貼在聊天室、不要截圖、不要給任何人看，包括自稱「DCTW 官方」的私訊。不小心外流的話，先用 `/dctw key clear` 清掉，再到 DCTW 處理。

## 投票與置頂 測試

- 單一項目可以用 `vote`／`bump` 指令，或在詳細頁按按鈕，結果只有你看得到。冷卻和次數限制以 DCTW 網站的規則為準，被拒絕時我會把 DCTW 的錯誤訊息轉給你。
- `bumpall` 系列每置頂一個會間隔 60 秒，開始前會告訴你大概要幾分鐘，跑完列出成功幾個、哪些失敗。
- DCTW 的 API 目前還查不到「哪些項目是你的」，所以詳細頁每個項目都會出現置頂按鈕，`bumpall` 也會把清單上的項目逐一試一遍；不是你的會被 DCTW 拒絕、列在失敗清單裡，清單一長就會跑非常久。只想置頂自己的東西，建議直接用 `bump` 指定 ID，省時又不尷尬。
