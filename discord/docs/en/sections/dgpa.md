# 🏫 dgpa — Work & School Closures

Typhoon incoming — do you have to go to work or school tomorrow or not? Instead of refreshing the news every 30 seconds, ask me. I pull the official closure announcements straight from the Directorate-General of Personnel Administration (DGPA), and servers can subscribe so updates get pushed to a channel the moment they change.

| Command | Description |
| --- | --- |
| `/nds view` | The latest natural-disaster work/school closure status, listed city by city |
| `/nds follow [channel]` | Subscribe to closure updates and get changes pushed to a channel; leave the channel empty to unsubscribe. Beta, needs the Administrator permission |

Anyone can use `/nds view`, including in DMs and via user install. When there are no announcements at all, you just get an empty title — meaning everyone goes to work and school as usual. Condolences (´・ω・`)

## Auto push 管理員 自動化 測試

- Set it up with `/nds follow`, or in the [server panel](/panel/) / `/gettingstarted` under "NDS Tracker" → "NDS notification channel". The command only works in servers, needs the Administrator permission, and I need to be able to send messages in that channel.
- I check the DGPA announcements every 3 minutes. When the page updates, I bundle **the cities that changed or newly appeared** into one update message; unchanged cities aren't posted again.
- Cities whose status is "not yet in the warning area" (尚未列入警戒區) are skipped to avoid spam.
- This is a beta feature, so the occasional missed or repeated post can happen. Whether you actually get the day off is always decided by the official DGPA announcement.

You can also just ask `/ai` "do I have work in Taipei tomorrow?" and the AI will check the latest closure status. See "AI Chat".
