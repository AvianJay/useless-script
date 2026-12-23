# 🤖 AutoModerate — Auto Moderation 管理員 自動化

A whole security team in one module: spam, raids, invite drops, scam traps, voice-join spam… I catch it and run whatever action you configured, you just sip your drink (´・ω・`). Every detector has its own switch and they all start off, so turn on only what you need.

| Command | Description |
| --- | --- |
| `/automod quick-setup` | Opens a private setup screen listing every detector and whether it's on; click one to tweak values, pick channels and choose an action (recommended) |
| `/automod toggle <setting> <enable>` | Turn a detector on or off; I'll remind you if it's missing a channel or action |
| `/automod settings <setting> <value>` | Change a single option. `setting` looks like `feature-option`, e.g. `anti_spam-max_messages` (autocomplete helps) |
| `/automod view` | Show all current settings (posted publicly in the channel, so use a staff channel) |
| `/automod info` | Detector descriptions plus an action-syntax cheat sheet |
| `/automod action-builder <action_type> [duration] [delete_message_duration] [reason] [message] [prepend]` | Build an action string from options. Put an existing string in `prepend` and the new action gets appended to it, up to 5 actions total |
| `/automod check-action <action>` | Preview what an action string does and whether it's valid |
| `/automod flagged-user-alert-channel <channel>` | Set the alert channel for "Flagged user joins" and switch that feature on |
| `/automod scan-flagged-users [user]` | Scan current members (or one user) for flags; only you see the result |

> **Heads up:** the whole `/automod` group needs the "Administrator" permission by default and only works in servers. The same settings live in the [server panel](/panel/) and `/gettingstarted` too.

## Writing actions

Every detector's `action` is an action string, exactly the same format as the "Action strings" section in "Moderation Tools" (`delete`, `warn`, `mute 10m reason`, `kick`, `ban 0 0 reason`, `smm`, `force_verify`…, up to 5 chained with commas). Don't want to memorize the syntax? Build it with `/automod action-builder` and preview it with `/automod check-action` before saving.

- I run the actions myself, so my role must be above the target and I need the matching kick, ban, timeout or manage-messages permissions.
- Flagged user joins, voice-join spam, anti-raid and native AutoMod extra actions have no triggering message. They accept only `ban`, `kick`, `mute` (`timeout` / `to`), `force_verify` and `send_mod_message` (`smm`).
- Detectors without an `action` fall back to the defaults listed in the tables below.

## Message detectors

These skip members with the "Administrator" permission and ignore messages sent by bots (except user-installed app abuse, which counts against the member who ran the command). All of them support `ignore_channels`.

| Detector | What it catches | Key settings (defaults) |
| --- | --- | --- |
| Anti-spam `anti_spam` | Within `time_window` seconds, a user's newest message is identical or similar enough to at least `max_messages - 1` earlier ones, i.e. `max_messages` near-duplicates in total. The counter resets after it fires | `max_messages` (5), `time_window` (30), `similarity` threshold 1–100 (75); default action: 10-minute timeout plus delete with a warning |
| Too many emojis `too_many_emojis` | A message with more emojis (custom + Unicode) than the limit | `max_emojis` (10); default action: `warn` |
| Too many headings `too_many_h1` | The combined length of all lines starting with `# ` exceeds the limit. A custom emoji counts as 1 character; `##` and smaller headings don't count | `max_length` (20); default action: `warn` |
| Invite links `anti_invite_link` | Messages containing `discord.gg/…`, `discord.com/invite/…` or `discordapp.com/invite/…` | Independently allow this server with `allow_current_server` (no), other servers with `allowed_server_ids` (empty), or Discord Activity invites with `allow_activity_invites` (no). A single disallowed or unresolved invite triggers the action. Default: delete with a warning |
| User-installed app abuse `anti_uispam` | A member using an app installed on their own account to run commands in your server more than `max_count` times within `time_window` seconds | `max_count` (5), `time_window` (60); default action: delete with a warning plus a 10-minute timeout |

## Scam trap `scamtrap`

Make a honeypot channel (`channel_id`) and write "do NOT talk here" in its name or topic. Normal people read that and stay quiet; compromised accounts blasting every channel walk straight into it and eat the `action`. With no action set, the default deletes the message, leaves a warning, then bans for 5 seconds (effectively a kick) and wipes the account's messages from the last 12 hours.

- This detector has **no admin exemption**. If someone's role is below mine, they get hit even if they're an admin, so think twice before "just testing".
- Messages sent through slash commands or apps count against the person who ran them; plain messages from other bots in the trap channel just get deleted.
- It needs both a channel and an action; `/automod toggle` reminds you if either is missing.

## Member and voice detectors

| Detector | What it catches | Key settings (defaults) |
| --- | --- | --- |
| Anti-raid `anti_raid` | `max_joins` people joining within `time_window` seconds. **Everyone** who joined in that window gets the action, then the count restarts | `max_joins` (5), `time_window` (60); default action: `kick`. Want something gentler? Use `force_verify` (needs "Web Verification") |
| Punishment evasion `escape_punish` | A member leaving the server while timed out | `punishment` (only `ban` for now), `duration` ban length (`0` = permanent, or `7d`, `30d`, etc.); doesn't use `action` |
| Voice-join spam `anti_voice_spam` | Hopping in and out of voice to spam the join sound: `max_joins` joins within `time_window` seconds | `max_joins` (5), `time_window` (60, minimum 5), `detect_mode`, `log_into_voice_channel` (yes), `ignore_channels` (voice channels); default action: 10-minute timeout |

Voice-join spam has two `detect_mode`s: `same_channel` (default) only counts repeat joins into the same channel, so normal channel switching is fine; `any_channel` counts joins across the whole server, so channel-hopping gets caught too. Admins, bots, the "Dynamic Voice" lobby and its temporary channels, and the server's AFK channel are never counted. With `log_into_voice_channel` on, I post a notice in that voice channel's text chat after a successful action so the people inside know what just happened.

> **Heads up:** choose a ban duration before enabling punishment evasion. I need View Audit Log and a matching active timeout observed since the member last joined. I skip the ban if the duration is invalid, I cannot check the audit log, or I find a removal by a moderator. Timeouts issued while I was offline won't be caught.

## AutoMod detection `automod_detect`

When one of Discord's native AutoMod rules fires, I post the details to `log_channel`: the user, rule name, trigger type, what AutoMod did, the channel, and the matched keyword and content.

- `action` (optional): run an extra action string on top. There's no message to delete, so stick to timeouts, kicks, bans and the like.
- `filter_rule`: only run the extra action for these rule names; separate several with `|`.
- `filter_action_type`: only run it when AutoMod did one of these: `block`, `alert`, `timeout`, `block_interactions`; separate several with `|`.
- Filters only affect the extra action. The alert is always posted.

> **Heads up:** Discord only sends AutoMod events to bots with the "Manage Server" permission, so without it I see nothing. If a rule has several actions (say, block message + send alert), you get one alert per action.

## Flagged user joins `flagged_user`

When someone joins, I check them against two lists. On a hit I post to `log_channel` with the matching records and the action result:

- **Local flag data**: suspicious-account records maintained by the bot owner. Only the last three months count.
- **External blacklist API**: only active if the bot owner has configured it; synced every 30 minutes.

| Setting | Description |
| --- | --- |
| `log_channel` | Alert channel (required); `/automod flagged-user-alert-channel` sets it too |
| `action` | Optional action; set it to `clear` to remove it and just get alerts |
| `action_source` | Which source has to match for the action to run: `both` (default, either one), `local` or `api`. Alerts are sent for any hit regardless |
| `local_match_mode` | What counts as a local hit: `active` (default, only users currently flagged) or `history` (any record in the last three months; more sensitive, more false positives) |

`/automod scan-flagged-users` applies the same rules to your current members. On a hit you get a `flagged_users.txt`, and the reply also shows the status of both data sources (like the last API sync time).

## Settings tips

- For `ignore_channels` in `/automod settings`, put channel mentions or IDs in `value`, separated by commas. Use `clear` to empty the list.
- For `anti_invite_link-allowed_server_ids` in `/automod settings`, enter server IDs, not invite links. Separate IDs with commas, spaces, or new lines. Each update replaces the list; use `clear` to empty it.
- Set `anti_invite_link-allow_activity_invites` to `true` to allow Discord Activity (embedded app) invites from any server. This does not exempt regular, stream, or scheduled event invites.
- Yes/no settings (`allow_current_server`, `allow_activity_invites`, `log_into_voice_channel`) take `true` or `false` (`yes`/`no`, `on`/`off`, `1`/`0` work too).
- For channel settings, I first check that I can see and talk in that channel. If not, the setting isn't saved.
