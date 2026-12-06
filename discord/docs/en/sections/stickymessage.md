# 📎 StickyMessage — Sticky Messages 管理員 自動化

Rules, event links or announcements keep getting buried by chat? Set a sticky message and every time people talk in that channel, I repost it at the very bottom. It's clingier than your cat at 3 AM (｀・ω・´)

| Command | Description |
| --- | --- |
| `/stickymessage add <channel> <content> [allow_mentions]` | Adds a sticky message to a channel and posts it right away |
| `/stickymessage edit <channel> <content> [allow_mentions]` | Changes the content; if the content changed, it's reposted immediately |
| `/stickymessage remove <channel>` | Removes the setting and deletes the current sticky message in that channel |
| `/stickymessage list` | Shows every entry's position, status and mention setting, plus your quota and timing |
| `/stickymessage publish <channel>` | Reposts it right now without waiting for a trigger |
| `/stickymessage move <channel> <position>` | Reorders entries (position 1–25). The order also decides quota priority |
| `/stickymessage timing <quiet_seconds> <min_interval_seconds>` | Sets the quiet period (0–300 s) and minimum interval (5–3600 s), shared by the whole server |

Every command needs "Manage Server" and only works in servers. Not a fan of typing? `/gettingstarted` (see "Getting Started") and the [server panel](/panel/) both have visual editors, and the panel also lets you reorder with ↑↓ and hit "Publish now".

## How it works

- After a **human** posts in a configured channel, I wait until the channel has been quiet for `quiet_seconds` (default **10** seconds), then delete the old sticky message and post a fresh one at the bottom.
- Two automatic reposts in the same channel are at least `min_interval_seconds` apart (default **30** seconds). No matter how busy chat gets, I won't spam it, and I'm less likely to hit Discord's rate limits.
- Messages from bots and webhooks don't count and never trigger a repost.
- Someone deleted the sticky message by hand? No worries, I'll put it back the next time someone talks.
- One sticky message per channel. Only **text channels** and **announcement channels** are supported; threads, forums and voice channels are not.
- I need "View Channel" and "Send Messages" in that channel. I only delete my own old message, so "Manage Messages" isn't required.

## Content format

- A plain text message of up to **2000** characters. Discord Markdown, emojis, links and mention syntax all work; embeds and attachments don't.
- Slash command options can't contain line breaks. For multi-line content, edit it in `/gettingstarted` or the server panel.

## Mentions

With `allow_mentions` on, only the **first post, posts after a content change, and manual publishes** actually ping the mentioned users or roles (including @everyone). Automatic reposts **never ping anyone**, otherwise your members would rage-quit within a day.

> **Heads up:** if you leave `allow_mentions` empty in `/stickymessage edit`, it's treated as "off". If mentions were on before, set it again when editing.

## Quota and order

- Each server can have up to **5** sticky messages by default. The bot owner can change that to anywhere from 1 to 25 for a specific server. Once you hit the quota, `add` stops working until you `remove` one.
- "The order also decides quota priority" means only the **first N entries** (N = your quota) are active. If the quota gets lowered, the entries further down are kept but marked "paused (over quota)": their sticky messages are taken down and they can't be published manually.
- Use `/stickymessage move` to put the important ones first so they keep their spot when the quota is tight. When the quota goes back up, paused entries resume automatically.

> **Heads up:** a sticky message in an announcement channel plus "Auto Publish" means every repost gets published to all servers following that channel. Don't spam your followers; don't run both in the same channel.
