# 上架平台文案

給 top.gg、dctw.xyz、discordbotlist.com 這類 Bot 列表網站用的文案，直接複製貼上。
這個檔案不會出現在文件站上（文件站只讀 `docs/<語系>/sections/`）。

## 平台限制備忘

| 平台 | 欄位 | 限制 |
| --- | --- | --- |
| top.gg | Short description | 140 字元以內，會影響搜尋排名 |
| top.gg | Long description | 支援 Markdown 和 HTML；寫太短或灌水會被退件 |
| dctw.xyz | 簡介／詳細介紹 | 官方文件是 JS 頁面，限制沒查到；送出時以表單提示為準 |
| discordbotlist.com | Long description | Markdown；平台建議至少 200 個英文單字 |

> 上架前記得把邀請連結、支援伺服器連結換成正式的；下面的網站網址是從 `website_url` 抄來的。

## 一句話簡介

**繁中（dctw.xyz）**

```text
管理、自動防護、AI 聊天、音樂、經濟賭場、小遊戲，再加台灣公車和地震速報。一隻全包的抽象 Bot（自稱答辯）owo
```

**English（top.gg，140 字元內）**

```text
Moderation, auto-protection, AI chat, music, an economy with a casino, mini games and Taiwan bus & quake alerts. One chaotic bot. owo
```

**日本語**

```text
モデレーション、自動防御、AI チャット、音楽、経済とカジノ、ミニゲームに台湾のバス・地震情報まで。全部入りのカオスな Bot です owo
```

## 建議標籤

`Moderation` `Auto Moderation` `AI` `Music` `Economy` `Fun` `Games` `Utility` `Multilingual` `Chinese` `Taiwan`

## 詳細介紹（繁中，dctw.xyz / top.gg 中文版）

```markdown
# 一隻什麼都塞的抽象台灣 Bot

管伺服器、擋詐騙、陪聊天、放音樂、開賭場，順便幫你查公車。
開發者說它是答辯，但它自己覺得還可以 owo

## 🛡️ 管理與安全
- **管理工具**：封禁／踢出／禁言一次處理多人，一行「動作字串」串起 `ban 7d 洗版, smm` 這種組合技；可自訂快捷動作、懲處公告模板和裁判字號
- **投票懲處 / 請求懲處**：管理員開啟後，沒權限的成員也能發起投票，票數夠了就自動執行
- **禁言排行榜**：誰最常被禁言、誰最愛禁言別人，公開處刑
- **自動管理**：防刷頻、防突襲、防邀請連結、詐騙陷阱頻道、表情洗版、大標題洗版、語音房抽插、逃避懲處偵測
- **AntiBeast / 提及冷卻 / 盜號偵測**：擋 @everyone 詐騙、限制身分組被狂 tag、帳號被盜時跨伺服器自動止血
- **網頁驗證**：CAPTCHA、帳號年齡、關聯帳號、地區警示，擋小帳一把罩
- **檢舉系統、懲處通知與申訴、日誌頻道**

## ⚙️ 伺服器經營
- **快速設定中心**：`/gettingstarted` 在 Discord 裡點一點就設定完，也有網頁面板
- **票口系統**、**置底訊息**、**黏黏的身分組**（退出再進來身分組還在）、**活動身分組**（玩什麼遊戲就發什麼身分組）
- **動態語音**、**公告自動發布**、**自訂機器人在你伺服器的頭像和介紹**

## 🤖 AI 聊天
- 多種模型可選，看得懂圖片，有個人長期記憶和伺服器共享記憶
- 會查文件、讀頻道、上網、算數學、畫表格，還能幫你點歌
- 個性很抽象，會配合你的梗，但有底線

## 🎵 音樂
- YouTube、SoundCloud、電台，按鈕播放面板、歌詞、音效（Nightcore、8D、重低音…）、自動播放
- 工作階段擁有者 + 投票跳歌，不會被路人亂切歌

## 🎮 娛樂與經濟
- **雙幣制經濟**：全域幣 + 伺服幣、商店、交易、紅包、物品系統
- **小遊戲**：大老二、21 點、輪盤、拉霸、刮刮樂、樂透、爬塔……甚至能在 Discord 裡玩 **DOOM**
- **探索空間**：開在 Discord 裡的像素風小世界（Activity），能聊天、逛大廳，還有 9 款遊戲的賭場
- dsize、Akinator、八字排盤、PetPet、OwO 化、訊息截圖、Make it a Quote

## 🌐 台灣在地資訊
- 公車／YouBike 即時查詢、OXWU 地震速報、停班停課查詢、DCTW 瀏覽器

## 🔧 其他
- 自動回覆（變數、條件、Embed 都能寫）、Twitter/X、Instagram、TikTok 連結預覽修復、指令統計
- 支援 **繁體中文 / English / 日本語**，跟著你的 Discord 語言自動切換

📖 完整文件：https://ajlp.avianjay.sbs/docs
```

## Long description (English, top.gg / discordbotlist.com)

```markdown
# One chaotic bot that does way too much

Runs your server, blocks scams, chats with you, plays music, hosts a casino, and checks the bus for you.
Its developer calls it garbage. It thinks it's doing fine. owo

## 🛡️ Moderation & Safety
- **Moderation tools**: ban, kick or time out several members at once, and chain actions in one line like `ban 7d spam, smm`. Custom shortcut actions, punishment notice templates and case numbers included
- **Vote & request punishments**: once an admin turns them on, members without permissions can start a vote; once it passes, it just happens
- **Mute leaderboard**: who gets muted the most, and who mutes the most. Public shaming, as intended
- **Auto Moderation**: anti-spam, anti-raid, invite-link blocking, scam trap channel, emoji spam, giant heading spam, voice join/leave spam and punishment evasion detection
- **AntiBeast / Mention Cooldown / Hacked Account Detector**: stop @everyone scams, rate-limit role pings, and contain hacked accounts across servers
- **Web Verification**: CAPTCHA, account age, linked alt accounts and region alerts
- **Reports, punishment notices & appeals, log channel**

## ⚙️ Running your server
- **Quick setup hub**: configure everything in Discord with `/gettingstarted`, or use the web panel
- **Tickets**, **sticky messages**, **sticky roles** (roles come back when members rejoin), **activity roles** (roles based on what people are playing)
- **Dynamic voice channels**, **auto publish** for announcement channels, and a **custom avatar & bio** for the bot in your server

## 🤖 AI Chat
- Multiple models, image understanding, personal long-term memory and shared server memory
- Searches the docs, reads channels, browses the web, does math, draws tables, and can even queue songs for you
- Very unserious personality that plays along with your jokes, within the rules

## 🎵 Music
- YouTube, SoundCloud and radio, a button-driven player, lyrics, filters (Nightcore, 8D, bass boost…) and autoplay
- Session owners and vote-skip, so random people can't hijack the queue

## 🎮 Fun & Economy
- **Two-currency economy**: global coins + server coins, shop, trading, red packets and items
- **Mini games**: Big Two, blackjack, roulette, slots, scratch cards, lottery, tower… and yes, **DOOM** inside Discord
- **Explore**: a pixel-art mini world inside Discord (an Activity) with chat, a lobby and a 9-game casino
- dsize, Akinator, BaZi charts, PetPet, OwOify, message screenshots and "Make it a Quote"

## 🌐 Taiwan info
- Live bus & YouBike lookups, OXWU earthquake alerts, typhoon/disaster work & school closures, and a DCTW listing browser

## 🔧 And more
- Auto replies with variables, conditions and embeds, embed fixes for Twitter/X, Instagram and TikTok links, command stats
- Speaks **Traditional Chinese / English / Japanese** and follows your Discord language automatically

📖 Full docs: https://ajlp.avianjay.sbs/docs?lang=en
```
