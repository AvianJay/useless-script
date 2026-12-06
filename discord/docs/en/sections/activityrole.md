# 🏷️ ActivityRole — Activity Roles 管理員 自動化

Playing Minecraft? Boom, you're a "Block Enjoyer". Going live? "Streaming Now". Stop, and the role comes off by itself. Everyone can see who's playing what at a glance, so assembling a squad no longer means pinging people one by one owo

| Command | Description |
| --- | --- |
| `/activity-role toggle <enable>` | Turn it on or off (I need the "Manage Roles" permission to turn it on) |
| `/activity-role mode <mode>` | `live`: take the role back when the activity stops; `sticky`: keep it once earned (default `live`) |
| `/activity-role remove-after <minutes>` | Wait this many minutes after the activity stops before taking the role back, 0–1440, 0 = right away (default 0) |
| `/activity-role set-log-channel [channel]` | Set the channel that logs role changes; leave it empty to clear |
| `/activity-role add <role> <activity>` | Map an activity to a role: pick a game from the list, or type the activity's full name |
| `/activity-role add-custom <role> <app_id>` | Map by application ID, for apps that aren't in the game list |
| `/activity-role add-pattern <role> <pattern>` | Grant the role when the activity name contains this text (at least 3 characters) |
| `/activity-role types <role> [playing] [streaming] [listening] [watching] [competing]` | Choose which activity types count for this role (default: `playing` only); options you leave out stay as they are |
| `/activity-role remove-entry <role> <entry>` | Remove a single rule from a role (the menu lists its current rules) |
| `/activity-role remove <role>` | Remove every rule for this role |
| `/activity-role list` | Show the status, mode, removal delay and all mappings |
| `/activity-role observed` | Show activities recently seen in this server, with their application IDs |
| `/activity-role status` | Diagnostics: Presence intent, game list, processing queue |
| `/activity-role refresh-games` | Force a re-download of Discord's game list |

Every command needs the "Administrator" permission and only works in servers.

> **Heads up:** I can only tell what people are playing if I can see their presence, which needs the bot owner to turn on the Presence intent. Without it you can still set everything up, but no roles will change; it all kicks in once the intent is on. Run `/activity-role status` to check.

## Matching

A role can have as many rules as you like. If **any** of a member's activities matches **any** rule, they get the role. Matching ignores upper/lower case.

| Method | How to add | What it compares | Good for |
| --- | --- | --- | --- |
| Game list | `add`, pick from the menu | Application ID, so renames don't break it | Games Discord recognizes |
| Full name | `add`, type it in | The activity name must match exactly | Activities with a fixed name that aren't in the list |
| Application ID | `add-custom` | Application ID | Indie and homemade apps |
| Contains text | `add-pattern` | The activity name contains this text | A whole series, or games with a dozen editions |

The `add` menu is ordered like this:

- **◆ Seen in this server**: activities recently spotted here (up to 10). Homemade apps show up too.
- **★ Select all N matches for "keyword"**: adds every game in the list whose name or alias contains the keyword, in one go. Peak laziness, highly recommended.
- Everything else is search results from Discord's official detectable game list. That list is shared by all servers and refreshes itself weekly. If you need a brand-new game right now, use `refresh-games`, but once any server uses it, nobody can use it again for 1 hour.

Don't know an app's application ID? Have someone who plays it go online and run it, then check `/activity-role observed`; the ID is listed at the end of each row. `add-custom` still adds the ID even if I can't look up its name, it just reminds you to double-check for typos.

## Activity types

| Type | Meaning |
| --- | --- |
| `playing` | Playing a game (the only type on by default) |
| `streaming` | Streaming |
| `listening` | Listening, e.g. Spotify |
| `watching` | Watching |
| `competing` | Competing |

Custom statuses never count. Typing "Minecraft" into your status to farm a free role? Skill issue (´・ω・`)

## Live or sticky

- **Live `live`** (default): the role comes off when the activity stops. Pair it with a few minutes of `remove-after` so alt-tabbing or a game crash doesn't make the role flicker on and off.
- **Sticky `sticky`**: once earned, it's yours forever. Great for achievement-style roles like "Has played X".

After an activity starts or changes, I wait 15 seconds for things to settle before touching roles; delayed removals are checked about once a minute. When I come back online, I re-check every member of servers that use this feature to catch up on anything I missed while offline.

> **Heads up:** roles used in mappings are fully managed by me. In live mode, if someone has the role without doing the matching activity (say, you handed it out manually), it gets taken away the next time their presence changes or when I restart. Use dedicated roles and don't map anything important. After `/activity-role remove`, I stop managing that role and anyone who already has it keeps it.

## Permissions and limits

- I need the "Manage Roles" permission, and mapped roles must sit **below** my highest role. `@everyone` and integration-managed roles (Server Booster, other bots' roles, etc.) can't be used.
- If a member goes invisible or offline, or turns off activity sharing in Discord's Activity Privacy settings, I can't see what they're playing, and in live mode the role gets taken back.
- Bot accounts are ignored by default; change that in the [server panel](/panel/). The panel can also change the on/off switch, mode, removal delay and log channel, but mappings can only be set with commands.
- `observed` stores up to 50 entries per server, drops anything not seen for 30 days, and shows the 25 most recent. It only starts recording once the feature is on and at least one rule exists.
- `list` shows up to 20 roles, and the first 4 entries of each rule type.
- `types` must keep at least one type, and only works on roles that already have rules.
