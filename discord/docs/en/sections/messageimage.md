# 📸 MessageImage — Message Images 娛樂

Turn the server's legendary messages into images for eternal preservation (or public execution). Screenshots, a Make it a Quote knock-off and "What is this guy talking about" memes — and the quality is exactly as terrible as the names suggest owo

| Command | Description |
| --- | --- |
| Right-click a message → Apps → "Screenshot Generator" | Render the message as a Discord-style screenshot |
| Right-click a message → Apps → "Terrible Make it a Quote" | A quote card: avatar on the left, big text on the right |
| Right-click a message → Apps → "What is this guy talking about" | A screenshot with a random reaction meme glued underneath |
| `y!screenshot` | Use it while replying to a message; same as Screenshot Generator. Aliases `y!ss`, `y!sgen`, `y!screenshotgen` |
| `y!badquote` | Use it while replying to a message; same as Terrible Make it a Quote. Aliases `y!bq`, `y!bquote`, `y!miq`, `y!makeitaquote` |
| `/upvoteboard [channel]` | Set this server's upvote board channel; leave it empty to clear the setting |

All three context menus support user install and work in DMs and group DMs.

## Screenshot Generator

- Messages the same person sent in a row during the previous 5 minutes are included too (up to 10), so it looks like one continuous chunk of Discord.
- Spoilers are revealed in the image. Think before you screenshot.
- Times are always shown in Taiwan time (UTC+8).

## Terrible Make it a Quote

- Handles most Discord formatting: bold, italics, strikethrough, headers, subtext, lists, code, mentions, timestamps and custom emojis (up to 50).
- Messages without text (e.g. just an image) can't be quoted.
- If the author has an animated avatar, there's an extra "GIF" button that animates the card. Only the person who made the image can press it.

## What is this guy talking about

- Press 🔄 to roll a different reaction image.
- If the asset library has GIFs or videos, the "GIF" and "Video" buttons make an animated version. Each can be generated once per result, with a per-user cooldown of 20 seconds for GIFs and 60 seconds for videos, and it fails if the file is over the upload limit where you are.
- 🔄, GIF and Video can only be pressed by whoever made the image.
- Every asset is community-submitted. Want to add some? Use `/contribute what-is-this-guy-talking-about` — see "Contribute".

## Upvote board 管理員

All three image types come with a ⬆️ button. Anyone can press it, one vote per person per image.

- At **5 votes**, the image is posted to this server's upvote board channel, and the vote count there updates with every vote after that.
- `/upvoteboard` is server-only, needs "Manage Server" by default, and only accepts text channels.
- Images that reach the threshold are also posted to my official upvote board (if the bot owner has set one up).

> **Heads up:** votes are stored compressed inside the button itself, so with lots of votes there's a tiny chance someone who never voted gets told "you already upvoted". If that's you, the universe has simply rejected you (´・ω・`)
