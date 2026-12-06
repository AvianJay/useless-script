# 📬 ModerationNotify — Punishment Notices & Appeals 管理員 自動化

When someone gets banned, kicked or timed out, I DM them what happened and why, with an appeal button attached. Appeals land in one appeal channel where staff can answer with a button, instead of getting their DMs flooded.

| Command | Description |
| --- | --- |
| `/settings-punishment-notify <action> <enable>` | Turn DM notices on or off separately for kicks, bans and timeouts. All on by default |
| `/user-appeal-channel [channel]` | Set the appeal channel; leave `channel` empty to turn appeals off |
| `/user-appeal-blacklist <user> [reason]` | Add someone to the appeal blacklist; if they're already on it, I ask whether to remove them |
| `/view-appeal-blacklist` | Show the appeal blacklist (up to 25 people listed) |

These commands need "Manage Server" by default, and replies are only visible to you. You can also change these settings in the "Moderation Notify" section of the [server panel](/panel/).

## When notices are sent

| Punishment | Details |
| --- | --- |
| Timeout | Detected no matter who did it: me, Discord's built-in tools, or another bot. The DM includes when it ends |
| Ban | Bans done through me (`/ban`, action strings, punishment requests / votes, the report panel, etc.) send the DM right before the ban; temporary bans include the unban time |
| Kick | Kicks via `/kick`, `/multi-moderate-action` or punishment requests / votes send the DM right before the kick |

The notice shows the server name, the reason and who did it (when I can find out). If an appeal channel is set and the person isn't blacklisted, there's also a "Submit appeal" button.

> **Heads up:** people kicked or banned with Discord's built-in tools or another bot have already left the server, so I can't DM them and no notice is sent. The `kick` action in action strings (e.g. `y!kick`, kicks from "Auto Moderation") currently doesn't send a notice either. To include the reason and moderator, I need "View Audit Log".

## How appeals work

1. The punished user presses "Submit appeal" in the DM and writes their case (up to 1000 characters). Each notice allows one appeal, and the button is disabled after sending; if the timeout has already ended, the appeal is refused.
2. The appeal shows up in the appeal channel with two buttons: "Reply to appeal" and "Add to appeal blacklist".
3. "Reply to appeal" asks for a reply (up to 1000 characters) and whether they may appeal again (type `y` or `yes` to allow). I DM the reply to the user, with a fresh appeal button if allowed, and the appeal card gets marked as replied.
4. "Add to appeal blacklist" seals the deal: future notices for that person come without an appeal button, and the buttons on old notices stop working too.

> **Heads up:** only people with "Administrator", "Manage Server", "Ban Members", "Kick Members" or "Timeout Members" can press the buttons in the appeal channel; anyone else gets turned away. The buttons keep working after I restart.

## Appeal blacklist

- `/user-appeal-blacklist` is a toggle: if the person isn't listed, they're added, and if they're still in the server they get a DM about it (including your `reason`, if given). If they're already listed, I ask you to press "Confirm removal" within 60 seconds.
- You can't add bots or yourself.
- The blacklist only removes the appeal button; punishment notices are still sent.
