# ✅ ServerWebVerify — Web Verification 管理員

New members get an "unverified" role and only get in after pressing a button, logging in with Discord and passing a CAPTCHA. Bot accounts and that one guy with ten alts all wait outside (｀・ω・´)

| Command | Description |
| --- | --- |
| `/webverify quick_setup` | Interactive setup wizard (recommended): CAPTCHA, unverified role (can create one for you), auto-assign conditions, notifications, region alerts and relation blacklist in one go, and it can post the verify button to a channel at the end |
| `/webverify setup` | Create a config with defaults and enable it (Turnstile, 7-day minimum account age, DM notifications). **Overwrites your existing settings** |
| `/webverify enable` / `/webverify disable` | Turn web verification on or off |
| `/webverify status` | Show status, CAPTCHA, unverified role, and whether region alerts and the relation blacklist are fully configured (only you see it) |
| `/webverify set_captcha <captcha_provider>` | Pick a CAPTCHA: none, Cloudflare Turnstile (default) or Google reCAPTCHA |
| `/webverify set_unverified_role <role>` | Set the unverified role |
| `/webverify create_unverified_role [name]` | Create the unverified role (default name "Unverified Member") and deny it sending messages and creating threads in every text channel |
| `/webverify autorole <enable> <trigger>` | Choose when new members automatically get the unverified role; see "Auto-assign conditions" |
| `/webverify minage <min_age>` | Day threshold for the "account too new" condition (default 7) |
| `/webverify verify_notify [type] [channel] [title] [message]` | Choose how the verification notice is sent; see "Verification notices" |
| `/webverify force-verify <user>` | Send a member back to unverified so they have to verify again |
| `/webverify start-force-verify <duration>` | For the next stretch of time (e.g. `1h`, `30m`), every new member must verify regardless of conditions |
| `/webverify country-alert <enable> <mode> <countries> <channel>` | Configure region alerts |
| `/webverify manual-check-country [user]` | Check the verification region of one person (or all verified members) |
| `/webverify check_relation <user>` | Show someone's related accounts |
| `/webverify relation_action <user> <action>` | Run an action string on someone and all their related accounts in this server; the result is posted publicly |
| `/webverify relation-blacklist add <relation_id>` | Add a relation ID to this server's blacklist |
| `/webverify relation-blacklist remove <relation_id>` | Remove it from the blacklist and clear its action history |
| `/webverify relation-blacklist list` | Show the blacklist settings and how many accounts each relation ID has |
| `/webverify relation-blacklist configure <action> <channel>` | Set the action and report channel, and enable automatic actions |
| `/webverify relation-blacklist disable` | Disable automatic actions |
| `/webverify relation-blacklist scan` | Preview which current members would be actioned, then confirm to run it |
| Right-click → Apps → "Force user verification" | Same as `/webverify force-verify` |
| Right-click → Apps → "Manually verify user" | Remove the unverified role from a member directly and DM them about it |

> **Heads up:** `/webverify` needs "Manage Server" by default and the two context menus need "Administrator"; all of them only work in servers. The subcommands that act on members or show private data (`check_relation`, `relation_action`, `manual-check-country`, `force-verify`, `start-force-verify`, `relation-blacklist scan`) always require "Administrator"; Manage Server alone gets turned away. You can also change the settings in the [server panel](/panel/) or `/gettingstarted`.

## How verifying works (member's view)

1. Once you have the unverified role, press the "Go verify" button in your DMs or in the verification channel.
2. Log in with Discord and authorize. I only ask for `identify` (basic account info), so I can't see your password or DMs.
3. Pass the CAPTCHA on the verification page (if the server uses one). You have 10 minutes after logging in; if it times out, just press the button again.
4. Once you pass, I remove the unverified role and DM you a success message.

## Auto-assign conditions

`/webverify autorole` decides when new members automatically get the unverified role (bots are skipped). Set the unverified role first.

| Condition `trigger` | When the role is given |
| --- | --- |
| Always assign `always` | Every new member has to verify |
| Account too new `age_check` | The account is younger than `minage` days (default 7) |
| No verification history `no_history` | They've never passed web verification in any server that uses me |
| Account was flagged before `has_flagged_history` | They appear in the flag data maintained by the bot owner |
| Left the server before `left_guild_before` | I've recorded them leaving this server before |

Conditions other than `always` stack: picking a condition again removes it, and matching any one of them assigns the role. Picking `always` resets the conditions to "always assign".

## Forced verification

- `/webverify force-verify` or the "Force user verification" context menu: adds the unverified role to that member.
- `/webverify start-force-verify <duration>`: everyone who joins during that time must verify. Only works while `autorole` is enabled.
- The `force_verify [duration]` action in action strings (usable in "Moderation Tools", "Auto Moderation", AntiBeast and more) does the same to the target, and with a duration it also starts a `start-force-verify` window.

## Verification notices

`type` for `/webverify verify_notify`:

- `channel` (the command's default): immediately posts a verification message with a "Go verify" button in `channel` (defaults to the current channel).
- `dm`: from then on, whenever anyone gets the unverified role (auto-assign, forced verification, or an admin adding it by hand), I DM them the verify button.
- `both`: does both.

`title` and `message` are customizable; the defaults are "Server web verification" and "Click the button below to complete web verification:".

## Region alerts

After a member verifies, I look up the rough location of their IP and post an alert (user, ID, region, city, country code) in the alert channel if it matches. Alerts only; nothing is actioned automatically.

- `mode`: blocklist mode (alert when the country is on the list) or allowlist mode (alert when it isn't).
- `countries`: ISO two-letter country/region codes separated by commas, like `US,CN,RU`.
- I need to be able to see, send messages and embed links in the alert channel.

`/webverify manual-check-country` requires region alerts to be on. With a `user`, it shows the location of their latest verification and whether it would trigger an alert; without one, it lists every verified member of this server who matches the alert rule.

## Related accounts and the relation blacklist

Every verification records the IP and a browser fingerprint. Accounts that share an IP or a fingerprint are grouped under the same "relation ID" (a UUID). This relation data is shared across every server using my web verification, so related accounts can include people who aren't in your server.

- `/webverify check_relation`: lists someone's relation ID and all related accounts (only you see it).
- `/webverify relation_action`: runs an action string on someone and their related accounts in this server; anyone whose role is not below yours or mine is skipped.
- **Relation blacklist**: add relation IDs with `add`, then set the action and report channel with `configure`. From then on, whenever someone in a blacklisted relation passes verification, I run the action on every account of that relation in this server and post the result to the report channel. Only `ban`, `kick`, `mute` (`timeout` / `to`), `force_verify` and `send_mod_message` (`smm`) are allowed.
- Each account is actioned only once per action string; changing the action string makes everyone eligible again. To deal with people who are already in the server, preview with `scan` and confirm.

## Privacy: what verification records

- Your Discord account ID (from the Discord login)
- Your IP address, a browser fingerprint (a hash) and the time of verification
- The rough location of that IP (country, region, city), looked up through a third-party IP geolocation service and cached
- The CAPTCHA is checked by Cloudflare or Google, whichever the server picked

This data is used for related-account detection, region alerts and the "no verification history" condition.

## Permissions

I need "Manage Roles" to add and remove the unverified role, and my role must be above it. `create_unverified_role` also needs "Manage Channels" to set channel permissions. It only covers existing text channels, so set permissions for voice channels and any channels created later yourself.
