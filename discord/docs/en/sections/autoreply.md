# 💬 AutoReply — Auto Reply 管理員 自動化

Reply "good morning" to every "good morning", roll dice when someone types `!roll`, drop a welcome card when a new member shows up: hand those chores to me. Variables, conditions, math, embeds, reactions and delayed messages are all supported, so if you go deep enough you can build a whole set of mini commands. iykyk (｀・ω・´)

| Command | Description |
| --- | --- |
| `/autoreply builder` | Build rules step by step in an interactive panel, and browse, edit or delete existing ones (recommended) |
| `/autoreply add <mode> <trigger> <response> [reply] [channel_mode] [channels] [random_chance]` | Add a rule directly; separate multiple triggers or responses with a comma `,`. With several responses, one is picked at random |
| `/autoreply edit <trigger> [new_mode] [new_trigger] [new_response] [reply] [channel_mode] [channels] [random_chance]` | Edit an existing rule; only the fields you fill in change |
| `/autoreply quickadd <trigger> [new_trigger] [new_response]` | Append triggers or responses to an existing rule (duplicates are removed) |
| `/autoreply remove <trigger>` | Delete a rule |
| `/autoreply list` | List every rule, split into pages when there are many |
| `/autoreply clear` | Delete all rules; only the person who ran it can confirm, within 30 seconds |
| `/autoreply test <response>` | Preview how a response template renders |
| `/autoreply template <pack> [merge]` | Apply a built-in template pack; `merge` defaults to yes, and "No" **replaces** all existing rules |
| `/autoreply export` | Export every rule as `autoreplies.json` |
| `/autoreply import <file> [merge]` | Import from a JSON file; `merge` defaults to "No", which **replaces** all existing rules |
| `/autoreply ignore <mode> <channels>` | Set ignored / allowed-only channels for AutoReply as a whole |
| `/autoreply help` | Show a syntax cheat sheet in Discord, with more examples |

- Every command is server-only and needs "Manage Server" by default.
- The `trigger` option of `edit`, `quickadd` and `remove` has autocomplete, and you pick a rule by its full trigger list (e.g. `gm, good morning`).
- You can also manage rules from the `/gettingstarted` quick setup or the [server panel](/panel/). See "Getting Started" and "Web Panel".

> **Heads up:** results from `list`, `test` and `help`, plus the `export` JSON file, are posted right in the channel for everyone to see. Use another channel if that's a problem.

## How rules work

- Each message is checked against the rules in the order they were created. **The first matching rule** decides what happens, and the rest are skipped.
- After a match, the trigger chance is rolled (`random_chance`, 1–100, default 100). If it misses, nothing is sent this time; it does **not** fall through to the next rule.
- With `reply` on, the response is posted as a Discord reply to the original message.
- Bot messages and DMs never trigger anything, and I won't respond in channels where I can't send messages.
- Each server can send at most 3 auto replies per second (delayed messages count too); anything beyond that is dropped.
- Each server has up to 50 rules by default. Need more? Ask the bot owner in the support server.
- Trigger matching is **case-sensitive**, but two rules can't share the same trigger (the duplicate check ignores case and treats repeated spaces as one).
- If a template has a syntax error, that response comes out empty and nothing is sent. The builder checks syntax and blocks errors when saving; `add` and `edit` don't, so run `test` first.

> **Tip:** custom items in "Items" use this exact template syntax for their use message, so every variable on this page works there too.

## Trigger modes

| Mode | Description |
| --- | --- |
| `contains` | Triggers if the message contains any trigger |
| `equals` | The message must match a trigger exactly |
| `starts_with` | The message starts with a trigger |
| `ends_with` | The message ends with a trigger |
| `regex` | Python regular expression (`re.search`); invalid regexes are skipped. Add `(?i)` for case-insensitive matching |

## Special triggers: system messages

A trigger can also be `type:name` to match the type of a Discord system message (`message.type`):

| Trigger | Matches |
| --- | --- |
| `type:join` | New member join message (`new_member`) |
| `type:boost`, `type:booster` | Someone boosted the server (`premium_guild_subscription`) |
| `type:<Discord name>` | e.g. `type:premium_guild_tier_1`; case-insensitive, spaces and `-` are treated as `_` |

- `type:` triggers ignore the rule's mode. Normal triggers in the same rule are still matched against the content using that mode, and either one matching is enough.
- Unknown `type:` names are rejected when you add or edit the rule, so nothing fails silently.
- Discord has to actually post that system message, e.g. the server's system message channel must have join messages enabled. In that case `{user}` is the new member or the booster.

```text
mode: equals
trigger: type:join
response: Welcome {user} to {guild}!
```

```text
mode: contains
trigger: type:boost, just boosted
response: Thanks for boosting the server, {user}!
```

## Builder panel

`/autoreply builder` opens a panel only you can see (it expires after 15 minutes of inactivity), and only the person who opened it can use it:

- Pick the trigger mode, the channel filter mode, and up to 25 specific channels (text/announcement) from menus
- Open a form to edit triggers (up to 1,000 characters), responses (up to 2,000 characters) and the trigger chance
- **Embed color** is optional. Picking a color adds or updates a tag such as `{embedcolor:57F287}` in each reply and previews the color on the panel. Plain text becomes an Embed description. Clearing the picker removes only the color tag. For different colors per reply, conditions or dynamic colors, leave the picker unchanged and edit the template directly.
- Toggle "reply to the original message", or clear the selected channels in one click
- After saving you land on the rule manager, where you can page through rules, open one to edit or delete it, or clear everything

In the form, put **one trigger or response per line**. Commas `,` separate items only on a single line. Commas inside reply template braces are preserved, so `{embeddescription:Hi, {user}}` is one reply.

> **Heads up:** `add`, `edit` and `quickadd` always split items on commas, so a response that contains a comma itself (a sentence, or text inside `{if:...}`) gets chopped into several random responses. In that case the builder, with one item per line, is the safe choice.

## Channel filters

There are two layers:

1. `/autoreply ignore` applies to AutoReply as a whole: `blacklist` (ignore list) means these channels never trigger, `whitelist` (allow list) means only these channels trigger. Fill `channels` with channel IDs or #channels separated by commas; each call replaces the whole list. The default is an empty ignore list, so every channel can trigger.
2. Each rule's own `channel_mode`: `all` for every channel, `whitelist` for the listed channels only, `blacklist` to skip the listed channels.

> **Tip:** an empty `whitelist` means nothing triggers anywhere. To lift the `/autoreply ignore` filter, use `blacklist` mode with a channel that doesn't exist (e.g. `0`) and the list becomes empty; or change it in the [server panel](/panel/).

## Built-in template packs

| Pack | Contents |
| --- | --- |
| `daily_greetings` (Daily Greetings) | Chinese good morning / good afternoon / good night / hi replies that change with the current time (and roast you if the time is wrong) |
| `mini_commands` (Mini Commands) | `!say`, `!time`/`!時間`, `!date`/`!日期`, `!roll`/`!dice`/`!骰子`, `!weather <city>` (weather image from wttr.in) |
| `chat_fun` (Chat Fun) | Pick a random person, check-in embed (`簽到`, `!checkin`), daily fortune, auto reactions to 「好耶」 |
| `welcome` (Welcome Pack) | Welcome embed when a new member joins (`type:join`) |
| `booster` (Booster Replies) | Thank-you embed when someone boosts (`type:boost`) |

- In merge mode, rules identical to existing ones are skipped. If applying a pack would exceed the rule limit, the whole pack is rejected.
- The pack triggers and responses are in Chinese. Once applied they're your server's own rules, so edit away.

## Import and export

- `export` packs every rule into `autoreplies.json` (without the ignored-channel settings or `uservar`/`guildvar` values).
- `import` with `merge` left at the default "No" **replaces** your existing rules with the file's contents; "Yes" appends them. Imports that would exceed the rule limit are rejected.
- Imported rules aren't validated one by one, so only import files produced by `export` (or written in the same format).

## Basic variables

| Variable | Value |
| --- | --- |
| `{user}` | Mention (@) of the person who triggered it |
| `{author}`, `{member}` | Their username (not their server nickname) |
| `{id}`, `{authorid}` | Their user ID |
| `{authoravatar}` | Their avatar URL |
| `{authorbanner}` | Their banner URL |
| `{authorcreated}` | Their account creation time, format `YYYY/MM/DD HH:MM:SS` |
| `{role}` | Name of their highest role |
| `{content}` | Full content of the triggering message |
| `{channel}` | Channel name |
| `{guild}`, `{server}` | Server name |
| `{guildid}` | Server ID |
| `{guildicon}`, `{guildbanner}` | Server icon / banner URL |
| `{guildowner}`, `{guildownerid}` | Server owner's name / ID |
| `{guildmembers}` | Member count |
| `{guildroles}` | Role count |
| `{guildboosts}` | Boost count |
| `{null}` | Empty string, handy for "is it empty?" checks in `if` |
| `\n`, `\t` | Newline, tab |

> **Heads up:** URL variables like icons and banners return an empty string when there's no image. Curly braces inside someone's message or name are never executed as syntax, so typing `{mention:true}` can't trick me into pinging @everyone.

## Date and time

| Variable | Value |
| --- | --- |
| `{date}` | `YYYY/MM/DD` |
| `{year}`, `{month}`, `{day}` | Year, month, day (month and day zero-padded) |
| `{time}` | 12-hour clock, e.g. `PM 08:23` |
| `{time24}` | 24-hour clock, e.g. `20:23` |
| `{hour}`, `{minute}`, `{second}` | Hour (24-hour), minute, second, all zero-padded |
| `{timemd:style}` | Discord timestamp; styles `t` `T` `d` `D` `f` `F` `R`. Everyone sees it in their own time zone |

> **Heads up:** date and time variables use the bot host's time zone, currently `Asia/Taipei` (UTC+8). The AM/PM label of `{time}` follows the server's language.

## Content slicing

`{contentsplit:...}` splits the triggering message on whitespace into words, starting at index 0 (`0` is usually the trigger itself):

| Syntax | Result |
| --- | --- |
| `{contentsplit:0}` | 1st word |
| `{contentsplit:1}` | 2nd word |
| `{contentsplit:1-}` | From the 2nd word to the end |
| `{contentsplit:-4}` | From the start through the 5th word (indexes 0–4) |
| `{contentsplit:1-2}` | 2nd to 3rd word (the end is inclusive) |

Out-of-range indexes return an empty string. The old syntax `{contentsplit(1)}` still works and even accepts negatives, e.g. `{contentsplit(-1)}` is the last word.

## Math

`{math:(expression)}` does arithmetic; the outer parentheses are required:

- Only `+ - * /` and parentheses; other variables can go inside, e.g. `{math:({contentsplit:1}+5)}`, `{math:({hour}+1)}`
- Every number must be between `-1000` and `1000`, and the expression can be up to 300 characters
- Whole results show as integers, otherwise up to 10 decimal places
- Division by zero or an invalid expression counts as a syntax error; if a variable doesn't turn into a number, that part comes out empty

> **Heads up:** during the syntax check, variables inside `math` are substituted with 0, so a variable used as a divisor (e.g. `{math:(10/{contentsplit:1})}`) is flagged as division by zero and the whole response is never sent.

## Random, interaction and state

| Variable | Value |
| --- | --- |
| `{random}` | Random integer from 1 to 100 |
| `{randint:min-max}` | Random integer in a range, e.g. `{randint:1-6}` |
| `{random_user}` | Picks a random non-bot author from the last 50 messages in this channel; shows their display name without pinging |
| `{react:emoji}` | Reacts to the triggering message; Unicode emoji, `<:name:ID>`, or the ID of one of this server's custom emojis |
| `{sticker:sticker ID}` | Attaches one of this server's stickers |
| `{newmsg:seconds}` | Everything after it becomes a new message, sent that many seconds after the trigger |
| `{edit:seconds}` | After that many seconds, replaces the whole current auto reply with what follows |
| `{mention:true}`, `{mention:false}` | Allow / disallow @everyone, @here and role mentions |
| `{uservar:key}` | Read the triggering user's personal variable on this server |
| `{uservar:key:value}` | Write the user's personal variable; outputs nothing |
| `{guildvar:key}` | Read a server variable |
| `{guildvar:key:value}` | Write a server variable; outputs nothing |

- At most 2 `{newmsg:seconds}` and 4 `{edit:seconds}` per response, with delays of 1–3 seconds. `newmsg` delays count from the moment of the trigger; each `edit` waits after the previous edit.
- Only user mentions are allowed by default; add `{mention:true}` for @everyone or roles.
- `uservar`: up to 5 keys per person per server. `guildvar`: up to 10 keys per server. Keys and values are up to 100 characters each. Once the quota is full new keys aren't saved (existing keys can still be updated).

## Conditions

Three forms:

```text
{if:condition:if-true:else:if-false}
{if:condition:if-true:if-false}
{if:condition:if-true}
```

- Operators: `==`, `!=`, `<=`, `>=`, `&&`, `||` (no `<` or `>`).
- `&&` is evaluated before `||`. `true`/`false` are booleans, plain numbers compare numerically, everything else compares as text. If the two sides of `<=`/`>=` have different types, they compare as text.
- Nesting works: put an `if` inside an `if`.
- The condition itself can't contain a colon. If the true branch contains a colon, use the `:else:` form, otherwise it gets split at the first colon.

```text
{if:{contentsplit:1}==true:You sent true!:else:Its false}
{if:{contentsplit:1}!={null}:You typed something:else:Empty}
{if:{contentsplit:2}>=10:10 or more:else:Less than 10}
{if:{contentsplit:1}==true&&{hour}>=12:Good afternoon, true:else:Not afternoon yet}
{mention:true}@everyone Maintenance starts now
```

## Embed responses

| Directive | Value |
| --- | --- |
| `{embedtitle:Title}` | Title |
| `{embeddescription:Text}` | Description |
| `{embedurl:URL}` | Title link |
| `{embedcolor:color}` | Side color in hex, e.g. `57F287`, `#57F287`, `0x57F287` |
| `{embedimage:URL}` | Large image |
| `{embedthumbnail:URL}` | Thumbnail |
| `{embedauthor:Name}`, `{embedauthorurl:URL}`, `{embedauthorimage:URL}` | Author line |
| `{embedfooter:Text}`, `{embedfooterimage:URL}` | Footer |
| `{embedtime:true}` | Adds the current time to the footer |
| `{embedfield:Field name:Content}` | Adds a field (up to 25, not inline) |

- Any other `{}` variable works inside these. Text outside the embed directives becomes the message content and is sent along with the embed.
- Fields that end up empty are skipped, and an invalid color is simply ignored.

```text
{embedtitle:Checked in}
{embedurl:https://example.com}
{embeddescription:{user} checked in at {date} {time24}}
{embedauthor:System}
{embedauthorurl:https://example.com/profile}
{embedauthorimage:{authoravatar}}
{embedcolor:57F287}
{embedfield:Server:{guild}}
{embedfooter:AutoReply Template}
{embedfooterimage:{authoravatar}}
{embedtime:true}
```

## Examples

Basic greeting:

```text
mode: contains
trigger: hi, hello
response: Hello {user}
```

`!say aaa` parrot:

```text
mode: starts_with
trigger: !say
response: {contentsplit:1-}
```

Good-morning check:

```text
mode: starts_with
trigger: good morning
response: {if:{hour}>=5:{if:{hour}<=11:Good morning {user}:else:It's already {time24}, bit late for that}}
```

Branching and the short form:

```text
mode: starts_with
trigger: check
response: {if:{contentsplit:1}==true:You typed true:else:You didn't type true}
```

```text
{if:{contentsplit:1}==true:Yes:No}
```

Embed check-in:

```text
mode: equals
trigger: checkin
response: {embedtitle:Checked in}{embeddescription:{user} checked in at {date} {time24}}{embedcolor:57F287}{embedfield:Server:{guild}}
```

Delayed messages and edits (countdown):

```text
mode: equals
trigger: countdown
response: 3...{edit:1}2...{edit:2}1...{newmsg:3}Go!
```

Remembering a user variable:

```text
mode: starts_with
trigger: !pet
response: {uservar:pet:{contentsplit:1-}}Got it, I'll remember your pet
```

```text
mode: equals
trigger: !mypet
response: Your pet is: {uservar:pet}
```

Math with variables:

```text
mode: starts_with
trigger: calc
response: Answer: {math:({contentsplit:1}+5)}
```

## Testing and troubleshooting

- `/autoreply test <response>` renders the template with you as the author, the current channel, and a fixed sample message as the trigger. `newmsg`/`edit` aren't actually delayed; they're listed in the preview as `[newmsg 3s] ...` and `[edit 1s] ...`, and reactions aren't really added. Note: `uservar`/`guildvar` writes **do** get saved.
- `starts_with` plus `{contentsplit:1-}` is great for simple commands.
- Getting no response at all? Check, in order:
    - Is there a template syntax error? (Run it through `/autoreply test`)
    - Is `/autoreply ignore` or the rule's channel filter blocking it?
    - Is the trigger chance below 100?
    - Did an earlier rule grab the message first?
    - Did you hit the 3-per-second limit?
    - Can I actually send messages in that channel?
