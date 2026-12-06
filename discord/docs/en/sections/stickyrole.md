# 📌 StickyRole — Sticky Roles 管理員 自動化

Someone leaves, rejoins, and all their roles are gone? Not on my watch. With this on, I quietly note down a member's roles when they leave and hand every one of them back the moment they return. Verified members skip re-verifying, and nobody gets to dodge a punishment role by rage-quitting and coming back (｀・ω・´)

| Command | Description |
| --- | --- |
| `/stickyrole toggle <enable>` | Turn the feature on or off (I need the "Manage Roles" permission to turn it on) |
| `/stickyrole add <role>` | Add a role to the allow list; from then on only listed roles are remembered |
| `/stickyrole remove <role>` | Remove a role from the allow list |
| `/stickyrole clear` | Empty the allow list and go back to remembering everything |
| `/stickyrole list` | Show the feature status, bot setting, log channel and allow list |
| `/stickyrole ignore-bots <enable>` | Whether to skip bot accounts (default: skip) |
| `/stickyrole set-log-channel [channel]` | Set the log channel; leave it empty to unset |
| `/stickyrole view <user>` | See the roles saved for someone, even if they already left |
| `/stickyrole clear-user <user>` | Delete someone's record so nothing gets restored when they return |

Every command needs the "Administrator" permission. The on/off switch, allow list, bot setting and log channel can also be changed in the [server panel](/panel/).

## How it works

1. When a member leaves the server (getting kicked or banned counts too), I save the roles they had at that moment.
2. When they rejoin, I add the saved roles back and delete the record.
3. If a log channel is set, both "saved" and "restored" events get posted, and any role I couldn't restore is listed under "Restore failed".

Records never expire. If the person never comes back, the record just sits there until you clear it with `/stickyrole clear-user`. While the feature is off, I neither save nor restore anything; existing records are kept and only get restored if the person rejoins after you turn it back on.

## Which roles get remembered

- **Allow list empty**: every role I'm able to assign.
- **Allow list not empty**: only the roles on the list.
- **Always skipped**: `@everyone`, integration-managed roles (Server Booster, other bots' roles, etc.), and any role at or above my highest role. These can't be added to the allow list either.

> **Heads up:** if a role gets deleted, or moved above me, before the person comes back, it ends up under "Restore failed". Keep my role above the roles you want restored.
