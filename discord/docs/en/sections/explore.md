# 🧭 Explore — Explore Space 娛樂

A pixel-art mini MMO that runs inside Discord (a Discord Activity): every server gets its own space where everyone's little characters can walk around, chat and pop emotes, and the lobby has a casino that runs on Global Coin. Great for hanging out during voice chat, or for losing all your money somewhere scenic (´・ω・`)

| Command | Description |
| --- | --- |
| `/explore` | Launches Explore right away and leaves a message with a "Play" button so others can jump in too. Works in servers, DMs and group DMs |
| App Launcher → "explore space" | Launch it from Discord's app/activity launcher; same as `/explore` |

## Getting around

Launch it inside a server and you land in **that server's space**; launch it from DMs and you end up in the **Explore lobby** (the shared world). The door in a server space takes you back to the lobby.

The game menu has:

- **Server list**: servers you're in that have Explore set up, plus other public servers, with member counts and how many people are inside. Pick one to teleport there.
- **Skin shop**: change your look. There's also an NPC for it in the lobby.
- **Online players**: who else is in the same space.

> **Heads up:** the in-game interface is currently Chinese only. The buttons are pretty self-explanatory, promise.

## What you can do

| Feature | Description |
| --- | --- |
| 💬 Chat | The chat button in the bottom-left. Every space (including the lobby) has its own chat room: up to 200 characters per message, 1 message per second, and newcomers see the last 50 messages. Swear words get turned into `*` |
| 😀 Emotes | Buttons in the chat panel that pop ❗❓❤️🎵💦😵💤 over your head |
| ⭐ Levels | Chatting gives +2 XP (counted at most once per 30 seconds), emotes +1 XP (once per 60 seconds). Lv n needs 25 × (n−1)² XP, and your level shows next to your name |
| 👕 Skins | 12 free ones; the other 19 (villagers, sci-fi, monsters and more) cost 50–1,000 Global Coin each and are yours forever |
| 🎵 Music | When you and I are in the same voice channel with music playing, a player appears in the bottom-left: play/pause, next, stop, and recommend 5 songs. Who can control what follows the exact same rules as "Music" |
| 🎰 Casino | Talk to the casino receptionist in the lobby. Nine games, all on Global Coin — see below |
| 📜 Story mode | The "pipe world" entrance in the lobby, still under construction. The village has 4 one-time quests worth 290 Global Coin and 450 XP in total |
| 🧱 Map editing | People with Manage Server get an "edit mode" in their own server's space: left-click to place a tile, right-click to pick one, number keys 1–4 switch layers. Only the bot owner can edit the lobby |

## Casino

Each round takes a bet of 50–2,000 Global Coin, and every result is decided server-side. Multipliers below are the total payout including your stake:

| Game | How it works |
| --- | --- |
| Roulette | 0–36. Red/black, odd/even, low (1–18)/high (19–36) pay 2×; a single number pays 36× |
| Dice | Guess 1–6; a hit pays 5.7× |
| Coin flip | Call heads or tails; a hit pays 1.9× |
| Scratch card | Scratch a 3×3 grid; you only win with three matching symbols: 🍋 refunds your stake, 🍒 1.5×, 🔔 3×, 7️⃣ 10×, 💎 80× |
| Slots | Three reels. Triple 🍒 3×, 🍋 4×, 🔔 8×, 💎 15×, 7️⃣ 40×; any pair 1.2× |
| Tower | 5 floors, 3 doors each, one of them a cactus. Cash out any time; the multiplier by floors cleared is 1.0 / 1.4 / 1.8 / 2.2 / 2.6 / 3.0, and reaching the top pays 3× automatically. Hit a cactus and you lose it all |
| High-Low | Guess whether the next card is higher or lower (the same rank never comes up). Each correct guess grows the pot based on the odds (minus a 5% cut); you need at least one correct guess before cashing out. The pot auto-cashes at 50× your stake, and a wrong guess loses everything |
| Blackjack | Hit, stand or double (only on your first two cards, costs another stake). The dealer draws to 17 or more; blackjack pays 2.5×, a win 2×, a push refunds your stake |
| Lottery | Bet on a number from 00–99; you can top up the same number. Each round draws at the next full hour after its first ticket is sold, and winners split 95% of the pot by stake. No winner? The whole pot rolls over |

Tower, High-Low and Blackjack settle automatically after 120 seconds of inactivity: Tower counts as giving up (stake lost), High-Low cashes out the current pot (or refunds your stake if you haven't guessed right yet), and Blackjack stands for you.

> **Tip:** the casino lottery and `/games lottery` with Global Coin share the same pot and the same draws, so buying in Discord or in here is the same thing — see "Mini Games". For ways to earn Global Coin, see "Economy".

## Server settings 管理員

`/explore-settings` needs the Manage Server permission and only works in servers.

| Command | Description |
| --- | --- |
| `/explore-settings setup <enabled>` | Enable or disable this server's space. It's on by default even if you never set it up, so members can just run `/explore` in the server; but the server list only shows servers that have been configured, so run this once if you want to be found |
| `/explore-settings privacy <public>` | Public: anyone can see the server in the server list and come in. Private (default): members only |
| `/explore-settings require-join <enabled> [invite_link]` | Non-members of a public server must join first; the game opens the invite for them. `invite_link` must be an invite to this server; if you leave it out I reuse the previous one or create a permanent invite myself (needs the Create Invite permission) |
| `/explore-settings chat-channel [channel]` | Bridge the space chat to a text channel: in-game messages are posted as "🎮 **name**: text" (no pings), and text messages from humans in that channel show up in the game. Leave `channel` empty to turn the bridge off; I need View Channel and Send Messages there |
| `/explore-settings banned-words add <word>` | Add a custom banned word: 1–50 characters each, up to 100, case-insensitive |
| `/explore-settings banned-words remove <word>` | Remove a custom banned word |
| `/explore-settings banned-words list` | List the current custom banned words |

> **Heads up:** the built-in Chinese/English swear filter always applies; custom words are added on top and only apply to your server's space (including messages bridged in from the channel). The Explore lobby only uses the built-in list. Matches get replaced with the same number of `*`.
