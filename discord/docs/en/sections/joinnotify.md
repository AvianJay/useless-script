# 👋 JoinNotify — Join Notifications 自動化

When someone drags me into a new server, I DM them a quick hello along with a getting-started guide. Don't want me sliding into your DMs? One command turns it off.

| Command | Description |
| --- | --- |
| `/joinnotify <option>` | Pick "Sure" to turn join notifications on or "No thanks" to turn them off. On by default; the setting follows your account across all servers |

## What I do when I join a server

- **DM the inviter**: I check the server's audit log to find out who added me (needs "View Audit Log") and DM them a welcome message with shortcuts to `/info help`, `/info tutorial` and `/panel`, plus buttons for the website, documentation, support server and "Turn off join notifications".
- **Inviter unknown**: if I can't read the audit log, I DM the server owner instead. Nobody gets the DM if they've turned join notifications off.
- **Update subscription**: if it's a Community server and I can talk in its "Community Updates" channel, I post there and @ the inviter (or the owner if I couldn't find them), asking whether you want my update announcements. "Sure" follows my announcement channel into that channel, the menu lets you pick another text or announcement channel instead, and "No thanks" deletes the question. Only members with "Manage Server" can use it, and I need "View Channel" and "Manage Webhooks" in the target channel. This requires the bot owner to have an announcement channel set up.

I also drop a quick-setup button when I join, but that's a separate feature — see "Getting Started".

> **Heads up:** turning off join notifications only stops the DMs; the update-subscription question still shows up in Community servers. And if your DMs are closed, there's nothing I can do but sulk quietly in a corner (´・ω・`)
