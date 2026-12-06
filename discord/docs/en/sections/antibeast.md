# 🛡️ AntiBeast — Mention Scam Shield 管理員 自動化

A compromised account's favorite move: post a "Mr. Beast is giving away money" image and `@everyone` the whole server. AntiBeast uses Discord's native AutoMod to block `@everyone`, `@here` and role mentions outright, and accounts that keep slamming into the wall get shown the door. No more Mr. Beast scams 🥀

| Command | Description |
| --- | --- |
| `/antibeast setup` | Interactive setup (recommended): read the intro → pick bypass roles → set the repeat-trigger action → confirm and enable |
| `/antibeast about` | Explains what AntiBeast does |
| `/antibeast toggle [enable]` | Enable or disable; leave it empty to flip the current state |
| `/antibeast bypass <role>` | Add a role to the bypass list, or remove it if it's already there |
| `/antibeast settings [enable] [threshold] [time_window] [action] [only_everyone_here]` | Configure the repeat-trigger action; with no options it shows the current settings |
| `/antibeast list` | Show status, the `@everyone` permission, AutoMod rule ID, number of protected roles, action settings and the bypass list |

> **Heads up:** the whole `/antibeast` group needs "Manage Server" and "Manage Roles" by default, and every reply is visible only to you. You can also change the settings in the [server panel](/panel/) or `/gettingstarted`.

## How it works

When enabled, I create (or update) a dedicated AutoMod keyword rule that blocks messages containing the following, showing "AntiBeast blocked an everyone/here or protected-role mention":

- `@everyone` and `@here` (even just typing the words gets blocked)
- Every role mention that isn't on the bypass list

At the same time I turn on the "Mention @everyone, @here, and All Roles" permission for the `@everyone` role, so scam bots think mass pings are allowed here, while AutoMod quietly eats every one of those messages. I remember the original permission and restore it when you disable AntiBeast.

When roles are created or deleted I resync the rule automatically, and I do one sync whenever I restart.

> **Heads up:** Discord AutoMod doesn't apply to admins or the server owner, so testing with your admin account won't trigger anything. Grab an alt (´・ω・`)

## Bypass roles

The bypass list isn't AutoMod's "exempt roles". It means "don't put these roles' mentions into the keyword rule". Good candidates: notification roles your announcements need to ping, or event roles that are meant to be pingable. `@everyone` can't be bypassed.

> **Heads up:** since `@everyone` now has "mention all roles", bypassed roles become pingable by **anyone**, even if the role itself doesn't have "Allow anyone to @mention this role" on. Only bypass roles you really want people to ping. To rate-limit them, pair this with "Mention Cooldown".

## Repeat-trigger action

If the same person hits the AntiBeast rule `threshold` times within `time_window` seconds, I run `action`.

| Setting | Range | Default |
| --- | --- | --- |
| `enable` | yes / no | no (picking "Use the default kick" in `/antibeast setup` turns it on) |
| `threshold` | 1–20 | 2 |
| `time_window` | 5–3600 seconds | 10 |
| `action` | Action string, up to 5 actions | `kick AntiBeast: {trigger_count} triggers within {time_window}s` |
| `only_everyone_here` | yes / no | no |

- `action` uses the action-string format from "Moderation Tools". Blocked messages are never actually sent, so `delete` and `warn` have nothing to work with. Use `kick`, `ban`, `mute`, `send_mod_message` (`smm`) or `force_verify` instead.
- `{time_window}` is replaced with the window in seconds, and `{trigger_count}` with the number of triggers that hit the threshold.
- With `only_everyone_here` on, role mentions are still blocked, but only `@everyone` / `@here` mentions count toward the threshold and the action.

```text
mute 10m AntiBeast repeat trigger, smm
```

```text
ban 0 0 AntiBeast: {trigger_count} triggers within {time_window}s, smm
```

## Permissions

I need "Manage Server" (to create and read AutoMod rules and to receive AutoMod trigger events) and "Manage Roles" (to change the `@everyone` mention permission). If your action kicks, bans or times people out, I need those permissions too, and my role has to be above the target. If your server has already hit Discord's AutoMod rule limit, AntiBeast can't be enabled until you delete a rule you don't need.
