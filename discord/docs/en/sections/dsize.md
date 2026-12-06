# 📏 dsize — Daily Length Check 娛樂

Measure your "length" once a day, battle your friends, chase the leaderboard, occasionally get dragged into surgery, and with bad enough luck turn into a femboy on the spot. If you know, you know. If you don't, one measurement will explain everything owo

| Command | Description |
| --- | --- |
| `/dsize [global_dsize]` | Measure today's length, once a day; set `global_dsize` to Yes to record it globally |
| `/dsize-battle <opponent>` | Challenge someone to a length battle; neither of you can have measured today |
| `/dsize-leaderboard [limit] [global_leaderboard] [reverse]` | Today's leaderboard; `limit` 1–50 (default 10), `reverse` Yes sorts shortest first |
| `/dsize-history [user] [global_history]` | Last 10 records for you or someone else |
| `/dsize-stats` | Your lifetime stats: measurements, battle wins/losses, surgeries, femboy count, grass feeding, item drops, check-ins, Spray and Pray hits |
| `/dsize-feedgrass [user] [global_feedgrass]` | Spend 1 Grass to feed a femboy; leave `user` empty to feed yourself |
| `/dsize-feedgrass-nsfw [user] [global_feedgrass]` | NSFW grass feeding; it's an age-restricted command and both of you must opt in |
| `/dsize-feedgrass-nsfw-toggle` | Toggle whether you allow NSFW grass feeding (off by default) |
| `/dsize-settings <setting> <value>` | Server settings, see "Server settings" below |
| Right-click → Apps → "dsize battle with them" | Challenge that person, same as `/dsize-battle` |
| Right-click → Apps → "Feed them grass" | Feed that person grass, same as `/dsize-feedgrass` |

Everything except `/dsize-settings` works in DMs and as a user-installed app.

## Once a day

- Your length is random between 1 and the max length, 30 cm by default (servers can change it; the global record is always 30).
- Once per day, resetting at **midnight Taiwan time (UTC+8)**. Try again too early and I'll tell you when you're allowed back.
- Your first measurement of the day (any scope, battles included) automatically **checks you in**, see "Check-in rewards".
- Every measurement has a small chance to "feel weird". If anyone in the channel types 炸 or 爆 (Chinese for "explode") or 💥 during your measurement (or up to 30 seconds before it), that chance shoots up. Once enough builds up, it blows up on the spot and you're a **femboy** for the day.
- When you measure on a server record (not global), there's a chance to find an item, 5% by default: Self-deception ruler 30%, 1–10 Grass 40%, Anti-surgery pill 27%, and Cloud ruler, Scalpel, Rusty scalpel 1% each. Found items go into your server inventory.

## Server records vs global record

- Every server keeps its own record, and there's one global record on top. So each day you can measure once in every server, plus once globally.
- `/dsize` records to the current server by default; set `global_dsize` to Yes for the global record. In DMs, as a user-installed app (I'm not in that server), or when the server has the economy's "global mode" on, it always goes global.
- Leaderboards, history, battles and grass feeding all pick the record the same way; the leaderboard, history and grass feeding also have their own "global" option.
- `/dsize-stats` and your check-in streak are shared across all servers.

## Battles

- Send a challenge with `/dsize-battle` or right-click "dsize battle with them". The other person has 30 seconds to press "Accept". You can't battle yourself or a bot.
- Neither of you can have measured today on that record; the battle itself counts as both players' measurement for the day, check-in included.
- You can only be in one battle at a time.
- Both sides roll a random length (same max length). Longer wins, equal is a draw, and things can still go weird and blow up mid-battle. Wins and losses go into your stats.
- The Anti-surgery pill's side effect still applies; the Self-deception ruler does nothing in battles. Battles never trigger surgery offers or item drops.

## Surgery and femboys

- After a `/dsize` that lands a positive length, there's a chance (10% by default) of a surgery offer. It shows this surgery's **failure chance** (random 1%–100%), and you have 60 seconds to decide.
- Success: you gain a random 1 cm up to the surgery max length (10 cm by default). Failure: femboy, effective immediately.
- If you took an Anti-surgery pill today, you won't get surgery offers.
- **Femboy** = -1 cm. Leaderboards and history show "Femboy!", and femboys can be fed grass.

## Feeding grass

- Requirements: you've measured today (on the same record), the target is a femboy today, and you have Grass in your inventory; each feeding uses 1.
- No target means you feed yourself. If you're a femboy yourself, you can only feed yourself, unless you drank a Japanese cola today.
- You get a grass-feeding picture. In servers I might also paste in the avatars of people who chatted in the channel recently as extras. The "Submit one now!" button under the image lets you submit new pictures.
- The NSFW version `/dsize-feedgrass-nsfw` uses a separate image set, won't show up in regular channels, and both you and the target must turn it on first with `/dsize-feedgrass-nsfw-toggle`.

## Check-in rewards

Your first measurement each day is your check-in (counted globally, day resets on Taiwan time), and your streak shows under the result. Miss a day and the streak restarts at day 1. If your global inventory has **Freeze balls**, they're used up automatically, one per missed day. Not enough to cover the gap? They all get used anyway and the streak still breaks (´・ω・`)

On **day 7 of a streak** you get a random starter reward, then pick your next goal. The buttons show exactly which reward you rolled for each goal; if you don't choose within 5 minutes, +7 days is picked for you. Reach the goal, collect the reward, pick the next goal.

| Goal | Reward pool (one is rolled) |
| --- | --- |
| +7 days | Grass ×5, Self-deception ruler ×1, Anti-surgery pill ×1, 100 Cheque ×1 |
| +14 days | Grass ×20, Self-deception ruler ×5, Anti-surgery pill ×5, Scalpel ×1, Rusty scalpel ×1, 500 Cheque ×1 |
| +30 days | Grass ×100, Self-deception ruler ×20, Anti-surgery pill ×20, Scalpel ×3, Rusty scalpel ×3, 1000 Cheque ×1 |

If you measured on a server record, rewards go to that server's inventory; otherwise they go to your global inventory.

## Items

Use items with `/item use`. All of them can be bought in the shop (`/economy shop`, `/economy buy`) and also come from item drops and check-ins. Prices below are for the global shop; server shops convert them into Server Coin at the exchange rate. See "Items" and "Economy".

| Item | Effect | Price (Global Coin) |
| --- | --- | --- |
| Grass | For grass feeding, 1 per feed | 5 |
| Self-deception ruler | Your next measurement *displays* 10–20 cm extra, marked "cm..?" on the leaderboard. Only looks longer; battles don't fall for it | 50 |
| Anti-surgery pill | No surgery on you today (blocks random offers and other people's scalpels). Side effect: measurements that day and the next two days lose 1 to half the max length, and losing too much makes you a femboy | 30 |
| Scalpel | Pick someone who measured today, isn't a femboy and hasn't taken an Anti-surgery pill (yourself is fine); guaranteed success, adds 1 cm up to the surgery max length | 250 |
| Rusty scalpel | Same requirements; turns the target straight into a femboy | 300 |
| Cloud ruler | Measure someone who hasn't measured today; it counts as their measurement and check-in, and can still blow up. They only get pinged if they've played dsize before | 200 |
| Freeze ball | Used automatically when you miss a check-in, one per day (must be in your global inventory) | 50 |
| Viagra | Only after measuring today: today's result carries over to tomorrow (you can't measure tomorrow), and any Anti-surgery pill or Self-deception ruler effect from today carries over too | 100 |
| Japanese cola | Only for today's femboys, one can per day: shows you growing 1–3 cm (you still count as a femboy), and lets you feed others grass today | 30 |
| [Skill] Spray and Pray | Hits a random non-femboy on today's leaderboard (could be you) for 1 to (length ÷ 2 + 1) cm; if it can't do damage, the item is refunded. The victim gets a DM | 500 |

## Server settings 管理員

`/dsize-settings <setting> <value>` only works in servers and needs the "Manage Server" permission.

| Setting | Allowed range | Default |
| --- | --- | --- |
| Maximum length | 1–1000 cm | 30 |
| Surgery chance (%) | 1–100 | 10 |
| Surgery maximum length | 1–100 cm | 10 |
| Item drop chance (%) | 0–100 | 5 |

> **Heads up:** the surgery chance can't go below 1%, so it can't be turned off completely; item drops can be set to 0. The global record ignores these settings and always uses the defaults.
