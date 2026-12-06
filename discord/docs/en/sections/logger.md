# 📜 logger — Log Channel 管理員

Ever wondered what I've been up to in your server? Set a log channel and you get a live feed of who used which command, who I banned, and what blew up. Perfect for finding the culprit.

| Command | Description |
| --- | --- |
| `/set-log-channel [channel]` | Set the log channel; leave `channel` empty to turn it off |

Needs "Manage Server" and "Manage Webhooks" by default, and the reply is only visible to you. You can also set it in the "Logging" section of the [server panel](/panel/).

## What gets logged

Only events related to your server are sent:

- **Command usage:** every slash command and right-click command used in the server, with the user, command name, options and channel. Prefix commands get an entry too.
- **Errors:** commands or buttons failing, missing permissions, cooldowns and so on. Failures include technical details.
- **Module activity:** e.g. bans and automatic unbans, punishment notices and DMs, reports, "Auto Moderation" hits, "Hacked Account Detector", "Web Verification", sticky roles, dynamic voice channels, music playback and more.

## What it looks like

- I create a webhook named after me in that channel to post the logs, and recreate it if someone deletes it, so I need "Manage Webhooks" in that channel.
- Each entry is an embed: the title is the module name, green means info, yellow a warning, red an error. When a user is involved, their name, avatar and user ID are shown.
- Entries are bundled roughly every second, up to 10 per message, so the channel isn't flooded one line at a time (a busy server still produces plenty, no cap).
- The log text is mostly technical English; field names follow the server language.

> **Heads up:** command options are logged exactly as typed (including what people ask the AI), so keep the log channel staff-only unless you want everyone's cringe history on public display (´・ω・`)
