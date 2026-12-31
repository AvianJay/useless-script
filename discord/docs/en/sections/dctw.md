# 🗳️ dctw — DCTW Browser

DCTW ([dctw.xyz](https://dctw.xyz)) is a Taiwanese listing site for Discord bots, servers and templates. Can't be bothered to open a browser? Browse the lists, search, read the details, vote for stuff you like and bump your own listings for that sweet, sweet exposure, all without leaving Discord. Works in DMs and via user install too.

| Command | Description |
| --- | --- |
| `/dctw bot browse [sort]` | Browse the bot list; sort by newest, votes, servers or recently bumped (default: recently bumped) |
| `/dctw bot search <keyword> [sort]` | Search bots |
| `/dctw bot vote <target>` | Vote for a bot; `target` is the bot's ID or a mention |
| `/dctw bot bump <target>` | Bump a bot |
| `/dctw bot bumpall` | Bump all your bots at once |
| `/dctw server browse [sort]` | Browse the server list; sort by newest, votes, members or recently bumped |
| `/dctw server search <keyword> [sort]` | Search servers |
| `/dctw server vote <target>` | Vote for a server; `target` is its numeric ID |
| `/dctw server bump <target>` | Bump a server |
| `/dctw server bumpall` | Bump all your servers at once |
| `/dctw template browse [sort]` | Browse the template list; sort by newest, votes or recently bumped |
| `/dctw template search <keyword> [sort]` | Search templates |
| `/dctw template vote <target>` | Vote for a template; `target` is its numeric ID |
| `/dctw template bump <target>` | Bump a template |
| `/dctw template bumpall` | Bump all your templates at once |
| `/dctw bumpall` | Bump bots, servers and templates all in one go |
| `/dctw key set <api_key>` | Save your DCTW API key |
| `/dctw key show` | Check whether a key is set (only the first and last 4 characters are shown) |
| `/dctw key clear` | Delete your saved key |
| `/dctw key help` | Shows where to get an API key |
| `/dctw cache-stats` | Nerd stats about the list cache, like its hit rate |

Don't know the ID? Every entry in the browse and search results shows it.

## Browsing and searching

- Lists show 10 entries per page with the name, ID and vote count (plus server count for bots and member count for servers). Flip pages with Previous/Next and pick an entry from the menu to open its detail page.
- **Detail pages** show a short description, votes, tags and basic information. Bots also show server count, verification and prefix; servers show member and online counts. Expand the headings to see longer descriptions, social links, developers, server features or admins.
- Invite a bot, join a server or apply a template directly. Open **⋯** for the support server, official website or DCTW page. If a section is shortened, open the DCTW page for the full listing.
- Detail page buttons: back to list, view comments (the first 5, only you see them), vote and bump.
- Search matches the ID, name, description, introduction, keywords and tags in the list, case-insensitively.
- Each list uses at most the first 300 entries for sorting and is cached for 5 minutes, so changes you just made on the website may take a moment to show up.
- The list itself is a public message, but only the person who ran the command can use its buttons and menus, and they expire after 5 minutes of no use.

## API key

- **Browsing and searching** need an API key: yours if you've set one, otherwise a shared key from the bot owner (if they've configured one). If neither exists, I'll ask you to set yours first.
- **Voting and bumping** always need your own key, because they act as your DCTW account.
- Getting a key: log in with Discord at the top right of [dctw.xyz](https://dctw.xyz) → open "account management" to enter the dashboard → press the "copy API KEY" button near your profile → come back and paste it with `/dctw key set`. Forgot? `/dctw key help` has the same steps.
- Your key is stored with your Discord account and shared across all servers. Replies to set, show and clear are only visible to you.

> **Heads up:** your API key is basically a pass to your DCTW account. Don't paste it in chat, don't screenshot it, and don't show it to anyone — including DMs claiming to be "DCTW staff". If it leaks, clear it with `/dctw key clear` first, then sort it out on DCTW.

## Voting and bumping 測試

- For a single entry use the `vote`/`bump` commands or the buttons on its detail page; the result is only visible to you. Cooldowns and limits follow DCTW's own rules, and if DCTW refuses I pass its error message along.
- The `bumpall` commands wait 60 seconds between bumps, tell you roughly how many minutes it'll take before starting, and list how many succeeded and which failed at the end.
- DCTW's API can't yet tell me which entries are yours, so every detail page shows a bump button and `bumpall` tries every entry in the list one by one. Ones that aren't yours get rejected by DCTW and end up in the failed list, and a long list takes a very long time. If you only want to bump your own stuff, just use `bump` with the ID — faster and less awkward.
