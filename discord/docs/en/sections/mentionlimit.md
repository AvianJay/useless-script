# 🔕 MentionLimit — Mention Cooldown 管理員 自動化

Made a "ping me" role and now it gets pinged 800 times a minute while your phone vibrates off the desk? MentionLimit puts a role on cooldown after it's mentioned once. Nobody can ping it again until the cooldown ends, then it comes back on its own.

| Command | Description |
| --- | --- |
| `/mentionlimit setup` | Interactive setup (recommended): read the intro → pick roles → set the cooldown and mode → confirm and enable |
| `/mentionlimit about` | Explains how it works |
| `/mentionlimit toggle [enable]` | Enable or disable; leave it empty to flip. Disabling instantly restores every role that's on cooldown |
| `/mentionlimit add <role> [cooldown]` | Add or update a managed role; `cooldown` is 10–86400 seconds (default 600) |
| `/mentionlimit remove <role>` | Stop managing a role; if it's on cooldown, it's restored right away |
| `/mentionlimit settings [automod_mode] [count_admins] [announce]` | Change the enforcement mode and options; with no options it shows the current settings |
| `/mentionlimit list` | Show status, mode, AutoMod rule, and each role's cooldown and whether it's currently cooling down |

> **Heads up:** the whole `/mentionlimit` group needs "Manage Server" and "Manage Roles" by default, and every reply is visible only to you.

## How it works

- When someone mentions a managed role in a message, that role goes on cooldown. Each role has its own timer. Up to 25 roles can be managed.
- Roles recover automatically when the cooldown ends. I check every 10 seconds, so it may be a few seconds late.
- If someone still manages to ping it during the cooldown (like the admins below), the cooldown restarts.
- By default, mentions from people with "Administrator", "Manage Server" or "Manage Roles" **don't** start a cooldown. Turn on `count_admins` if they should.
- `@everyone` and roles managed by bots or integrations can't be added.

## Two enforcement modes

| Mode | How pings are blocked during cooldown | Things to know |
| --- | --- | --- |
| Turn off mentionable (default) | Temporarily turns off the role's "Allow anyone to @mention this role", then restores the original setting | People with "Mention @everyone, @here, and All Roles" can ignore this switch anyway |
| AutoMod mode (`automod_mode`) | The role stays mentionable; a Discord AutoMod rule blocks messages that mention it and says the role is on cooldown | Discord AutoMod doesn't apply to admins or the server owner, so they can still ping during cooldown. I need "Manage Server" |

If your server has no room left for another AutoMod rule, I temporarily fall back to "turn off mentionable" and try creating the rule again 10 minutes later.

## Using it with AntiBeast

While AntiBeast is on, `@everyone` has permission to mention every role, which makes "turn off mentionable" useless. So I force AutoMod mode until AntiBeast is disabled.

When you add a managed role, I also put it on AntiBeast's bypass list, otherwise AntiBeast would block it all the time. Removing the role doesn't take it off the bypass list. `/mentionlimit list` flags any role that isn't bypassed and would get blocked by AntiBeast.

## Other options

- `announce` (cooldown notice, default off): when a cooldown starts, I post "⏳ @role is now on mention cooldown; it recovers in X" in that channel. That message doesn't actually ping anyone.
- `count_admins` (default off): see "How it works" above.

## Permissions

I always need "Manage Roles", plus "Manage Server" in AutoMod mode (or while AntiBeast is on). My highest role also has to be above the managed role, or I can't change whether it's mentionable. `/mentionlimit add` checks this for you.
