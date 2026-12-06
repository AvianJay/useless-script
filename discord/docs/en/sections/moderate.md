# 🛡️ Moderate — Moderation Tools 管理員

Bans, kicks, timeouts, punishment notices and case numbers in one place, plus the option to let members vote someone out themselves. Someone spamming? One line and they're gone (｀・ω・´)

| Command | Description |
| --- | --- |
| `/ban <user> [reason] [duration] [delete_message] [send_moderation_message]` | Ban. `user` can be an ID of someone who isn't in the server; leave `duration` empty for permanent, or set one and I'll unban automatically; `delete_message` also wipes their recent messages (Discord caps this at 7 days) |
| `/unban <user>` | Unban, and cancel any scheduled auto-unban |
| `/kick <user> [reason] [send_moderation_message]` | Kick from the server |
| `/timeout <user> [reason] [duration] [send_moderation_message]` | Time out, `duration` defaults to `10m`, Discord caps it at 28 days |
| `/untimeout <user>` | Remove a timeout |
| `/multi-moderate <users> <action>` | Run one action string on a bunch of people |
| `/multi-moderate-action <user>` | Stack several actions on one person with buttons |
| `/action-builder <action_type> [...]` | Builds an action string from menus. Only builds, never runs |
| `/custom-action-add <name> <action>` | Add or update a custom moderation action |
| `/custom-action-remove <name>` | Delete a custom moderation action |
| `/custom-action-list` | List custom moderation actions |
| `/request ban` `/request kick` `/request timeout` | Open a punishment request that the target or an authorized member must confirm |
| `/vote ban` `/vote kick` `/vote timeout` | Start a punishment vote that runs once enough people agree |
| `/request settings` `/vote settings` | Turn requests / votes on and tune them (admins only) |
| `/moderation-message-channel <channel>` | Set the punishment notice channel |
| `/moderation-message-format` | Edit the notice template and case ID format |
| `/send-moderation-message <user> <reason> <action> [moderator] [direct]` | Post a punishment notice by hand |
| `/mute-leaderboard [metric]` | Timeout leaderboard, anyone can check it |
| `y!moderate <user> <action string>` | Prefix version, short form `y!m` |
| `y!moderate_reply <action string>` | Reply to a message to punish its author, short form `y!mr` |

By default `/ban` and `/unban` are available to people with "Ban Members", `/kick` to "Kick Members", `/timeout` and `/untimeout` to "Timeout Members", `/moderation-message-channel` to "Manage Channels", and everything else needs "Administrator". Change who can see them under Server Settings → Integrations. Results of `/ban`, `/kick` and `/timeout` are posted publicly in the channel; set `send_moderation_message` to True to post a punishment notice at the same time.

> **Heads up:** I won't touch the server owner, and the target's highest role must be below both mine and yours (yours isn't checked if you're the owner). Durations accept `s` / `m` / `h` / `d` / `w` / `M` (30 days) / `y` (365 days), English words like `minutes` and Chinese units like `分鐘` / `天` also work, and you can combine them, e.g. `1d12h`. Lowercase `m` is minutes, uppercase `M` is months.

## Bulk and multi-action

- **`/multi-moderate`**: put mentions or IDs in `users`, separated by commas, spaces or new lines. People who aren't in the server can still be handled by ID (e.g. banned). Role hierarchy is checked for each person; at the end you get the success count, the log for the first person, and a list of failures.
- **`/multi-moderate-action`**: opens a panel where you stack "Mute" (in minutes), "Kick", "Ban" (permanent), "Add role" and "Remove role", up to 5, then hit "Run actions" to do them all. "Run announcement settings" lets you preview the punishment notice, tweak the reason and result, then send it. Every button on the panel needs "Administrator".
- **`/action-builder`**: pick an action type, fill in duration / reason / message, and I'll assemble the string and preview it. `prepend` lets you chain onto an existing string. Anyone can use it because it doesn't actually do anything.

> **Heads up:** `/multi-moderate` and `/multi-moderate-action` only work if **I** have "Administrator".

## Prefix commands

`y!moderate` (aliases `y!mod`, `y!m`) takes a user first (mention, ID or name), then an action string:

```text
y!moderate @someone mute 30m spamming, smm
y!m 123456789012345678 ban 7d 1d ad bot
```

Too lazy to type `moderate`? Every built-in action is an alias on its own: `y!ban`, `y!kick`, `y!mute` (`y!timeout`, `y!to`), `y!unban`, `y!unmute` (`y!untimeout`), `y!warn`, `y!delete`, `y!smm` (`y!send_mod_message`), `y!force_verify`. For example `y!mute @someone 1h too loud`.

`y!moderate_reply` (aliases `y!mr`, `y!mod_reply`) is used as a **reply** to a message, and the target is that message's author: `delete` removes that message and `warn` replies to it. Shortcuts work here too, just add `r` after the action: `y!muter 10m`, `y!deleter`, `y!warnr {user} watch your language`.

> **Heads up:** the prefix versions need you to have **all four** of "Ban Members", "Kick Members", "Timeout Members" and "Manage Messages", and I need all four too. `delete` and `warn` need a triggering message, so they only do something in the `y!mr` family (and in automated actions like "Auto Moderation").

## Action strings

`y!moderate`, `/multi-moderate`, custom actions, and the punishment settings in "Auto Moderation", "AntiBeast", "Hacked Account Detector" and "Web Verification" all use this syntax. Separate actions with commas `,`, up to 5 actions and 500 characters total. They run in order, and if a ban fails, the rest stops.

| Action | Format | Description |
| --- | --- | --- |
| `ban` | `ban [duration] [delete window] [reason]` | Ban. Duration `0` or empty means permanent. If you give a duration, you **must** follow it with a delete window (`0` to delete nothing), e.g. `ban 7d 0 spamming` |
| `kick` | `kick [reason]` | Kick |
| `mute` | `mute [duration] [reason]` | Time out. No duration means **1 hour**, max 28 days. Aliases `timeout`, `to` |
| `unban` | `unban [reason]` | Unban |
| `unmute` | `unmute [reason]` | Remove timeout, alias `untimeout` |
| `delete` | `delete [warning]` | Delete the triggering message; add a warning to also post it publicly in the channel |
| `warn` | `warn [warning]` | Reply to the triggering message with a public warning; defaults to "{user}, please mind your behavior." |
| `smm` | `smm` | Post the actions **written before it** as a punishment notice (needs a notice channel), so it usually goes last. Full name `send_mod_message` |
| `force_verify` | `force_verify [duration]` | Give the target the unverified role from "Web Verification" so they have to verify again (Web Verification must be set up); with a duration, **every new member** who joins during that time must verify too |

`{user}` in warnings becomes a mention of the target. Actions without a reason use the default reason "Administrative action".

```text
ban 7d 1d rule breaking                   ban 7 days, delete the last day of messages
ban 0 0 serious violation, smm            permanent ban plus a punishment notice
mute 30m behave, warn {user} watch it     30-minute timeout plus a public warning (use with y!mr)
delete {user} stop spamming, mute 1h spam delete, warn publicly, 1-hour timeout (use with y!mr)
```

## Custom actions

Save a punishment you use all the time under a short name and use it anywhere an action string is accepted. For example, save `ad` = `mute 1h advertising outside the promo channel, smm`, then just type `y!m @someone ad`.

- Up to 10 per server. Names are at most 32 characters, no spaces or commas, can't match a built-in action, and are case-insensitive. Adding the same name again updates it.
- Custom actions can call other custom actions, just no loops, and the expanded result still can't exceed 5 actions. I validate and preview it before saving, so a broken action never gets saved.

Custom actions can take arguments `{1}` to `{9}` when called. `{1}` is required; `{1:default}` falls back to the default when argument 1 isn't given (defaults can't contain commas). Arguments must be numbered consecutively from 1, and commas always separate actions.

```text
/custom-action-add name:spam action:mute {1:10m} {2:spamming}, smm
spam 30m "repeated spam"
```

That expands to `mute 30m repeated spam, smm`. Wrap arguments with spaces in double quotes. Missing required arguments, too many arguments, loops, or more than 5 expanded actions cancel the whole thing before anything runs, so nothing ever gets half-done.

## Punishment requests

For when you don't have the permission, or the target wants to "volunteer" for their punishment owo

| Command | Description |
| --- | --- |
| `/request ban <user> [request_to] [reason] [duration]` | Request a ban, empty `duration` means permanent |
| `/request kick <user> [request_to] [reason]` | Request a kick |
| `/request timeout <user> [request_to] [reason] [duration]` | Request a timeout, default 10 minutes, max 28 days |
| `/request settings [action] [enabled] [max_duration]` | Turn each action on/off and set a max duration; with no options it shows the current settings |

- **Who confirms:** leave `request_to` empty and it's the target themselves. You can also pick a member who has the matching permission (Ban / Kick / Timeout Members) or Administrator, but not a bot. If the target has already left the server, `request_to` is required.
- **How:** I @ the confirmer in the channel with "Confirm" and "Cancel" buttons. Only the confirmer can confirm, either the requester or the confirmer can cancel, and it expires after 60 minutes.
- **Execution:** it runs as the confirmer, so the confirmer's role hierarchy is checked (skipped when the confirmer is the target).
- **Everything is off by default.** Regular members can't use a disabled action. Members with the matching permission or Administrator ignore the on/off switch, max duration, cooldown and concurrency limits.
- **Anti-abuse:** regular members get a 60-second cooldown after starting a request or vote (shared between the two) and can only have one active request at a time. Only one request of the same type can exist for the same target.
- **`max_duration`:** `0` means unlimited. Once a limit is set, regular members can't request permanent bans. Kicks have no duration to limit.

## Punishment votes

| Command | Description |
| --- | --- |
| `/vote ban <user> [reason] [duration]` | Start a ban vote, empty `duration` means permanent |
| `/vote kick <user> [reason]` | Start a kick vote |
| `/vote timeout <user> [reason] [duration]` | Start a timeout vote, default 10 minutes, max 28 days |
| `/vote settings [action] [enabled] [threshold] [vote_duration] [max_duration]` | Turn each action on/off and set the threshold and timing; with no options it shows the current settings |

- The vote is public, anyone can press "Agree" or "Disagree", and people can switch sides. **It runs the moment Agree hits the threshold**; Disagree is only shown, it can't block anything. If time runs out first, the vote fails.
- **Threshold:** `threshold` can be a fixed 1–100. `0` (the default) means automatic: half the number of different non-bot speakers in the channel's last 50 messages, rounded up, minimum 2.
- **Vote time:** `vote_duration` defaults to 10 minutes, max 1 day.
- A person can only face one vote at a time, whatever the action. If it passes, I carry it out, checking only my own permissions and role position.
- The on/off, max duration, cooldown and concurrency rules match punishment requests, and everything is off by default.

> **Tip:** the automatic threshold counts "people who talked recently", so in a dead channel 2 votes decide someone's fate. Worried about a small group ganging up? Set a fixed `threshold`.

## Punishment notices

| Command | Description |
| --- | --- |
| `/moderation-message-channel <channel>` | Set the notice channel. I need to see and send messages there; also give me "Read Message History" so case numbers can continue properly |
| `/send-moderation-message <user> <reason> <action> [moderator] [direct]` | `action` is the text in the notice's "Result" line, not an action string; `moderator` defaults to you. You get a preview first where you can press "Change reason" / "Change result" and then "Confirm and send"; set `direct` to True to post right away |
| `/moderation-message-format` | Opens a form for the template (up to 4000 characters) and the case ID format (up to 100). After saving you see a preview, and "Restore current default format" undoes it |

Besides manual notices, the `send_moderation_message` option on `/ban` `/kick` `/timeout`, the `smm` action, `/multi-moderate-action`, and the action buttons in "Report System" all post to the same channel. You can also change these in the "Moderation" section of the [server panel](/panel/).

### Notice template

If you never changed it, the default Markdown format is used. A template can produce plain text, a single embed, or both (anything outside embed directives becomes normal message text).

Variables:

- `{user}`, `{user_name}`, `{user_id}`, `{user_avatar}`
- `{moderator}`, `{moderator_name}`, `{moderator_id}`, `{moderator_avatar}`
- `{reason}`, `{action}`, `{case_id}`
- `{guild}`, `{guild_id}`, `{guild_icon}`
- `{reported_message}`, `{report_context}`, `{ai_note}` (only filled in for notices sent from "Report System")

`{user}` and `{moderator}` are mentions; the `*_avatar` ones and `{guild_icon}` are image URLs you can drop into directives like `{embedthumbnail:...}`. The same embed directives as "Auto Reply" are supported: `{embedtitle:...}`, `{embeddescription:...}`, `{embedurl:...}`, `{embedimage:...}`, `{embedthumbnail:...}`, `{embedcolor:57F287}`, `{embedfooter:...}`, `{embedfooterimage:...}`, `{embedauthor:...}`, `{embedauthorurl:...}`, `{embedauthorimage:...}`, `{embedtime:true}`, `{embedfield:name:value}` (up to 25 fields). Auto Reply's reactions, conditions, delays, math and state variables don't run here.

```text
{embedtitle:⛔ Rule violation}
{embeddescription:User: {user}
Reason: {reason}
Result: {action}}
{embedfield:Case ID:{case_id}}
{embedfield:Moderator:{moderator}}
{embedthumbnail:{user_avatar}}
{embedcolor:ED4245}
```

### Case IDs and continuing from other bots

The default format is `{roc_year}{sequence:04d}` (Taiwan's ROC year plus a 4-digit sequence, e.g. `1150001`). Available fields are `{year}`, `{roc_year}` and `{sequence}`; `{sequence}` can be zero-padded with `:02d` to `:09d`, e.g. `CASE-{year}-{sequence:04d}`. The format must contain `{sequence}`. The sequence restarts at 1 every year (Taipei time).

To pick the next number, I read up to 1000 recent messages in the notice channel, newest first, checking plain text plus embed titles, descriptions, fields, authors and footers. I match the current format first and also understand the legacy `裁判字號：1150001` style; a message containing several conflicting case IDs is skipped. It doesn't matter who posted the message, so other bots using the same format continue the sequence seamlessly. Only if nothing is found, I lack history permission, or the format doesn't match do I fall back to my own saved counter for the server.

> **Heads up:** different bots don't share a lock, so if several bots post notices at almost the same moment they can still read the same previous number and collide. If you truly need zero collisions, all bots have to share one database or lock service.

## Timeout leaderboard

`/mute-leaderboard` only works in servers, needs no permissions, and is posted publicly, always showing the top 10. With no `metric` it ranks by **Mutes received**; you can switch to **Total time muted**, or to **Mutes issued** to see who's the most trigger-happy. Discord AutoMod shows up as an issuer too.

- **Count:** adding or extending a timeout counts once each; shortening or removing one doesn't add to the count, and removing it early doesn't erase the record.
- **Duration:** an early removal counts only up to that moment, and overlapping periods for the same person count once. Timeouts whose end time can't be found in the records (e.g. old AutoMod audit entries) still count, but add no time.
- **Who gets credit:** timeouts done through me go to whoever ran the command; vote timeouts go to the person who started the vote, request timeouts to whoever confirmed it, and automated actions like "Auto Moderation" go to me.
- **Scope:** cross-server protection timeouts from "Hacked Account Detector" never appear on any board. The first lookup backfills up to 45 days of audit log history, and after that everything keeps accumulating (it isn't just a rolling 45 days). Even without "View Audit Log" permission, already-recorded data can still be viewed. The footer shows the tracking start date (`YYYY-MM-DD`, UTC) and the backfill status.
