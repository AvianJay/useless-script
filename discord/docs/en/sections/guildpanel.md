# ⚙️ GuildPanel — Web Panel 管理員

Tired of clicking through menu after menu inside Discord? Log in to the [server panel](/panel/) with your Discord account and set up your whole server on a big screen (phones work too). It edits the exact same settings as `/gettingstarted`, so change them wherever you like. See "Getting Started".

| Command | Description |
| --- | --- |
| `/panel` | Gives you a button that opens the panel (only you can see it). Works in servers and DMs, and with user install |

## Logging in and permissions

1. Open the [server panel](/panel/) or hit the button from `/panel`, then authorize with Discord. I only read your basic profile and your server list. Your messages are none of my business.
2. The list only shows servers where **you have "Manage Server" or "Administrator" and I'm a member**.
3. Click a server and start editing. Changes save automatically, no save button to hunt for. When you see "✓ Saved", you're done. If a value is invalid or I'm missing a permission, you get a red error telling you what's wrong.
4. The top-right corner has a language switcher and a logout button.

> **Heads up:** your server list is grabbed when you log in. Just got admin perms, or just invited me somewhere and the server isn't showing up? Log out and back in.

## What you can change

The panel lists every module that registered settings. Which ones actually show up depends on which modules the bot owner has enabled:

| Category | Modules |
| --- | --- |
| Moderation & safety | Moderation Tools (punishment announcement channel and format), Auto Moderation, AntiBeast, Hacked Account Detector, Report System, Punishment Notices & Appeals, Web Verification, Log Channel |
| Running your server | Tickets, Sticky Messages, Sticky Roles, Activity Roles, Dynamic Voice |
| Chat & tools | Auto Reply, Link Fixer, Fake User (log channel), Message Images (message board channel) |
| Economy & fun | Economy (server coin name, whether it can flow to/from global coins), dsize (size cap, surgery and item drop chances) |
| Info & basics | Earthquake Alerts (alert and report channels), Work & School Closures (NDS notification channel), Command Prefix, Language |

Check each module's page for what the settings do. Anything not listed here (like "Auto Publish") still has to be set up with its own commands.

## The fancy editors

Some settings are just nicer to edit on the web:

- **Auto Reply**: edit rules in a table: triggers, replies, match mode, channel scope and trigger chance, all in one view.
- **Auto Moderation, AntiBeast, Hacked Account Detector**: punishment actions are parsed as you type and you see the exact steps that will run. Invalid actions get blocked, and ambiguous ones ask you to confirm first.
- **Moderation Tools**: preview the punishment announcement template before using it.
- **Link Fixer**: pick a fixer service per platform and add your own custom platforms.
- **Sticky Messages**: reorder with ↑↓ and use the "Publish now" button.

> **Tip:** the panel and the commands share the same settings, and saves take effect immediately. For example, change a sticky message's content and I'll repost it right away.
