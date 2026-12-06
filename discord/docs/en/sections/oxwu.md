# 🌍 OXWU — Earthquake Monitor 自動化

When the ground starts shaking, I start posting (the useful kind of spam). I receive earthquake early warnings in real time through OXWU (地牛 Wake Up!), pair them with the Central Weather Administration's earthquake reports, and push both to the channels you choose. You can also look up the latest one any time.

| Command | Description |
| --- | --- |
| `/earthquake query-warning` | The latest early warning: time, epicenter, depth, magnitude, max intensity, plus estimated intensity and arrival time per county |
| `/earthquake query-report` | The latest earthquake report: number, epicenter coordinates, depth, magnitude, max intensity and station intensities by area, with the CWA report image and a link button |
| `/earthquake screenshot` | Grab a screenshot of the current OXWU display |
| `/earthquake status` | OXWU connection status, when the last warning/report arrived, and this server's push channels (only you see it) |
| `/earthquake set-report-channel [channel] [text]` | Set the earthquake report channel; `text` is posted with every report. Leave the channel empty to turn it off. Needs Manage Server |

`query-warning`, `screenshot` and `status` also support user install, so once they're on your account you can check from other servers or DMs.

## Auto push 管理員

Warnings and reports are two separate feeds and can go to different channels:

| Feed | How to set it up |
| --- | --- |
| Early warnings | Only in the [server panel](/panel/) or `/gettingstarted`, under "Earthquake Alerts" → "Warning channel" |
| Reports | `/earthquake set-report-channel`, or "Report channel" in the same "Earthquake Alerts" settings |

- Both feeds can have "extra text" that's posted along with every alert, like a role mention. You *can* put @everyone there, but whatever your members do to you after a 3 a.m. ping is not my problem.
- I need View Channel and Send Messages in the push channel; `/earthquake set-report-channel` checks this for you before saving.
- **Warnings** are pushed the moment they arrive: time, epicenter, depth, magnitude, max intensity, plus "Arrival by Area" — up to 10 counties sorted by estimated intensity, each with its estimated intensity and an arrival countdown (or marked as already arrived). An OXWU screenshot is usually attached.
- **Reports** wait for the CWA website's report image before posting (up to about 1 extra minute). If the image shows up, a "CWA Report" link button is attached; if not, an OXWU screenshot is used instead.
- Each server gets the push in its own configured language.

Prefer chatting? Ask `/ai` "was that an earthquake just now?" and the AI will check the latest warning and report for you. See "AI Chat".

> **Heads up:** an early warning buys you a few seconds to react. Take cover first; screenshots and memes can wait until the shaking stops (´・ω・`)
