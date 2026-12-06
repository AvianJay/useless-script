# 🔧 UtilCommands — Utility Commands

A grab bag of small tools you'll actually use: bot status, user and server lookups, avatars, random numbers, Nitro sniper protection, emoji stealing… all crammed into one module, as messy as my source code (´・ω・`)

## Info commands

Everything under `/info` supports user install and works in DMs (except `/info server`).

| Command | Description |
| --- | --- |
| `/info help [command]` | List every slash command (15 per page); in servers I'm in, it also lists the prefix commands you can use. Fill in `command` to see that command's description, parameters, subcommands and aliases |
| `/info tutorial` | Interactive beginner tutorial, 11 pages, visible only to you |
| `/info bot [full]` | Bot info: version, latency, server count, user count, install count, total command uses, uptime, CPU and memory usage, plus links to the website, docs, support server, privacy policy, terms of service and invite. Set `full` to yes to list every module by name |
| `/info ping` | Check latency: WebSocket and API response time |
| `/info user <user>` | User info: ID and account creation date; if they're in this server, also their nickname, join date and server avatar |
| `/info server` | Server info: ID, creation date, owner, boost count and tier, verification level, preferred locale, member/channel/role counts. Servers only |
| `/info avatar [user]` | Full-size avatar, with the server avatar too if they have one; defaults to you |
| `/info banner [user]` | Profile banner; tells you if they don't have one |
| `/info mention <command> [subcommand]` | Get a clickable command mention — great for announcements and guides |
| `/info changelog` | Read the changelog, flipping through versions with buttons; very long versions are cut off with a GitHub link |
| `/info commits` | The latest 10 Git commits |

## Small tools

| Command | Description |
| --- | --- |
| `/randomnumber [min] [max]` | A random integer from `min` to `max` (inclusive), default 1–100; `min` must be less than `max` |
| `/randomuser [mention]` | Pick someone from the authors of the last 50 messages in this channel (bots excluded); set `mention` to yes to actually ping them. Servers only |
| `/textlength <text>` | Count the characters in some text |
| `/httpcat <status_code>` | Get the cat for that HTTP status code; anything outside 100–599 gets you the 404 cat |
| `/nitro [need_message]` | Hand out a Nitro gift safely — see below |
| Right-click a message → Apps → "Emoji Info" | List the custom emojis in the message (forwarded content included), up to 10 with paging: name, ID, animated or not, and an image link |
| Right-click a message → Apps → "Sticker Info" | Show the name, ID, format and image link of the first sticker in the message (forwarded content included) |

When you use these two context menus in a server I'm in, the result gets a "Steal" button that adds that emoji or sticker to the current server. Whoever presses it needs the "Manage Emojis and Stickers" permission.

## /nitro: snipe-proof Nitro gifts

Paste a raw `discord.gift` link in a channel and a sniper bot usually grabs it before any human sees it. With `/nitro`, you paste the link into a pop-up form instead. I check with Discord that the gift is valid and unclaimed, then post a public message with a "Claim" button:

- Only the first person to press it gets the link, privately. The message then switches to "claimed" and shows who took it. The link itself never appears in the channel.
- `need_message` set to yes: only authors of the last 50 messages can claim, so lurkers can't swoop in. This needs me to have "Read Message History" and only works in servers I'm in; with user install, or without that permission, anyone can claim (I warn you before posting).
- Links that don't start with `https://discord.gift/`, fail verification, or were already used are rejected.

## Prefix commands

| Command | Description |
| --- | --- |
| `y!help [command]` | Prefix command overview, or usage for one command; aliases `y!h`, `y!?`, `y!commands` |
| `y!info [full]` | Same as `/info bot`; aliases `y!botinfo`, `y!bi` |
| `y!ping` | Same as `/info ping`; alias `y!pg` |
| `y!userinfo [user]` | Same as `/info user`, defaults to you; alias `y!ui` |
| `y!serverinfo` | Same as `/info server`; alias `y!si` |
| `y!avatar [user]` | Same as `/info avatar`; alias `y!pfp` |
| `y!banner [user]` | Same as `/info banner`; alias `y!bnr` |
| `y!tutorial` | Short beginner guide (a list of common commands); aliases `y!tut`, `y!guide` |
| `y!randomnumber [min] [max]` | Same as `/randomnumber`; alias `y!rn` |
| `y!length [text]` | Same as `/textlength`; with no text, counts the message you're replying to; alias `y!len` |
| `y!httpcat <status_code>` | Same as `/httpcat`; alias `y!hc` |
| `y!sticker_info` | Attach a sticker, or reply to a message with one, to see its info; aliases `y!sticker`, `y!stickerinfo`, `y!sti` |
| `y!steal_emoji [emojis]` | Steal emojis — see below; aliases `y!steal`, `y!se` |

## y!steal_emoji: steal emojis 管理員

Spotted a great emoji in another server? Bring it home in one go. Put the emojis right after the command, include them in a forwarded message, or use the command as a reply to a message that has them.

- Servers only, and both you and I need the "Manage Emojis" permission.
- Up to 10 at a time; extras are skipped. Each server can use it once every 10 seconds (it doesn't count if no emoji was found).
- Emojis the server already has, ones that don't fit (static and animated slots are counted separately) and files over 256 KB are skipped. The result lists what succeeded and why the rest failed, plus your current slot usage.
- Characters other than letters, digits and underscores in the name are replaced with underscores.

> **Tip:** respect the original artists. If you get caught on a stealing spree, you didn't learn it from me owo
