# 📢 AutoPublish — Auto Publish 管理員 自動化

Posted in your announcement channel and forgot to hit "Publish" again, so nobody following you got it? Turn this on and I'll press that button for every new message in your announcement channels. No more "posted it but never published it".

| Command | Description |
| --- | --- |
| `/autopublish view` | Shows whether auto publish is on |
| `/autopublish settings <enable>` | Turns auto publish on or off (`enable`: "Enable" or "Disable") |

Both commands need "Manage Server" and only work in servers. This feature isn't in the web panel or `/gettingstarted`; commands are the only way to set it.

## What gets published

- Once on, it applies to **every announcement channel in the server**. You can't pick individual channels.
- Regular messages all get published, including ones from other bots, webhooks and me.
- These are skipped: replies, slash command responses, activity invites (like game invites) and polls.

## Rate limit

To stay within Discord's rate limits for publishing, I publish at most **10** messages per announcement channel per hour, and the count resets at the top of every hour. Anything over that is **not queued** for later, so hit "Publish" manually if you need it out.

## Permissions

I need the server-level "Manage Messages" permission (granting it only through channel overrides doesn't count) and "Send Messages" in the announcement channel. Without "Manage Messages", `/autopublish settings` simply refuses.

> **Heads up:** a "Sticky Messages" entry in an announcement channel with auto publish on means every repost gets published, and every server following you gets spammed. Don't run both in the same channel.
