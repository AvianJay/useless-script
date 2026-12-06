# 🃏 MiniGames — Mini Games 娛樂

Bored? Time for some light gambling (kidding... mostly). A Big Two card table, a whole row of casino games, an hourly progressive lottery, plus an antique that runs DOOM inside Discord, all packed under `/games`.

| Command | Description |
| --- | --- |
| `/games big2 [use_global]` | Open a Big Two table in the channel, 2–4 players, host can set a stake |
| `/games tower <bet> [use_global]` | Tower climb: 5 floors, 3 tiles each, one cactus per floor; cash out any time |
| `/games slots <bet> [use_global]` | Slot machine: a pair or three-of-a-kind pays |
| `/games highlow <bet> [use_global]` | High-low: guess if the next card is higher or lower, the pot snowballs while you're right |
| `/games blackjack <bet> [use_global]` | Blackjack against the dealer: hit, stand or double |
| `/games roulette <bet> <bet_type> [number] [use_global]` | Roulette: red/black, odd/even, low/high or a single number; fill `number` (0–36) only for single-number bets |
| `/games dice <bet>` | Dice: guess 1–6 with buttons |
| `/games coinflip <bet>` | Coin flip: call heads or tails with buttons |
| `/games scratchcard <bet> [use_global]` | Scratch card: buy a 3×3 ticket and hit "Scratch" |
| `/games lottery [bet] [number] [use_global]` | Progressive lottery: buy numbers 00–99; leave both empty to check the pot |
| `/games doom` | Play DOOM in Discord, see "DOOM" |

Every `/games` command also works in DMs and as a user-installed app.

## Which currency

- **In a server that has me added**: Server Coin by default; set `use_global` to True to bet Global Coin instead.
- `dice` and `coinflip` have no `use_global` option, so inside a server they always use Server Coin.
- **In DMs, as a user-installed app (I'm not in that server), or when the server has the economy's "global mode" on**: always Global Coin.
- Each bet is **50–2000** (Big Two picks its own stake). If you can't afford it, you get stopped right there. No credit, sorry (´・ω・`)

How to earn coins and how the two currencies differ: see "Economy".

## Payouts at a glance

Multipliers below are the total you get back, stake included: bet 100 at ×2 → receive 200, profit 100.

| Game | How to win | Payout |
| --- | --- | --- |
| Roulette | One number from 0–36; 0 is green, neither red nor black | Red/black, odd/even, low (1–18)/high (19–36) ×2; single number ×36 |
| Dice | Guess the roll | ×5.7 |
| Coin flip | Call the side | ×1.9 |
| Slots | Three reels; symbol odds 🍒 30%, 🍋 30%, 🔔 20%, 💎 15%, 7️⃣ 5% | Any pair ×1.2; three-of-a-kind 🍒 ×3, 🍋 ×4, 🔔 ×8, 💎 ×15, 7️⃣ ×40 |
| Scratch card | Three matching symbols among the nine cells | 🍋 ×1 (refund, 25%), 🍒 ×1.5 (12%), 🔔 ×3 (6%), 7️⃣ ×10 (1.8%), 💎 ×80 (0.2%); the other 55% is a miss |
| Tower | How many floors you clear | Floors 1–5: ×1.4 / ×1.8 / ×2.2 / ×2.6 / ×3.0 |
| High-low | Each correct guess multiplies the pot by (0.95 ÷ chance of that guess) | Pot caps at 50× your bet |
| Blackjack | Beat the dealer without busting | Win ×2; Blackjack ×2.5 (3:2); push refunds your bet |

## Tower, High-low, Blackjack

These are step-by-step games. You can only run one of each per channel at a time.

**Tower**

- You get a confirmation screen first; the bet is only taken when you press "✅ Confirm start" within 60 seconds.
- Each floor has 3 tiles: 2 safe, 1 🌵. Step on the cactus and the whole bet is gone.
- After each safe floor, click the next floor to keep climbing, or press "💰 Stop" to cash out at the current multiplier. Stopping before clearing any floor just refunds you.
- Clearing floor 5 cashes out automatically at ×3.0.
- **2 minutes without a move ends the game and the bet is forfeited.** No auto cash-out.

**High-low**

- A is lowest, K is highest, and the next card is always a different rank. The game shows the multiplier for higher and for lower; on an A you can only go higher, on a K only lower.
- A wrong guess wipes the pot. You need at least one correct guess before "💰 Cash out" works; hitting 50× your bet cashes out automatically.
- 2 minutes idle: if you've guessed right at least once you're cashed out, otherwise your bet is refunded.

**Blackjack**

- Every hand uses a freshly shuffled 52-card deck. The dealer draws to 17 and stands on all 17s (soft 17 included).
- If either side is dealt a Blackjack, the hand settles immediately.
- "Double" only works on your first two cards: add one more bet, take exactly one card, then the hand settles. No splitting, no insurance.
- Hitting to 21 auto-stands; 2 minutes idle also stands and settles for you.

## Slots, Scratch card, Dice, Coin flip

- **Slots**: the bet is taken as soon as you run the command. Afterwards a "🔁 Spin again" button (60 seconds) spins again for the same amount.
- **Scratch card**: the bet is taken and the result decided the moment you buy; "🪙 Scratch" just reveals it. You can hold one unscratched card per channel; after 90 seconds it scratches and settles itself.
- **Dice and coin flip**: nothing is charged until you press a number or a side, and the choices expire after 60 seconds. When it's over, a "Bet again" button (60 seconds) lets you go again.

> **Heads up:** every win and loss lands in your economy transaction history. Gamble for fun, not for rent money (｀・ω・´)

## Progressive lottery

- To buy: `/games lottery bet:<amount> number:<00–99>`. `bet` and `number` must be filled together; leave both empty to see the current pot, draw time and last result.
- In one round you can buy as many numbers as you like and keep adding to the same number.
- A round starts with the first ticket sold and draws at the **next full hour** (first ticket at 14:20 → draw at 15:00), usually within about a minute after the hour. Ticket sales pause while a draw is being settled.
- **Someone hits**: everyone on the winning number splits **95%** of the pot in proportion to what they put on that number, and winners get a DM.
- **Nobody hits**: the whole pot rolls into the next round, but old tickets don't carry over. Buy again.
- Each server has its own Server Coin pot; Global Coin (`use_global` True, DMs, etc.) uses one big pot shared across every server.

## Big Two

- `/games big2` opens a lobby in the channel; one table per channel. Others press "✅ Join", and once there are at least 2 players the host presses "▶ Start". Up to 4 players, 13 cards each.
- The host picks the rules in the lobby: **Classic** (whoever holds 3♦ leads, and the first play must include 3♦) or **Free opener** (the host leads, no 3♦ requirement). Under both rules a 2 can't be part of a straight.
- The host can also set a stake: none / 10 / 50 / 100 / 500 per player. Everyone is charged when the game starts, and it won't start if anyone is short. The first player to empty their hand takes the whole pot (stake × players).
- Hands: singles, pairs, triples, and five-card hands (straight < flush < full house < four of a kind < straight flush). 3 is the lowest rank and 2 the highest; ties break by suit ♣ < ♦ < ♥ < ♠.
- On your turn, press "🂠 My hand" for a private card picker, then play 1/2/3/5 cards or pass. You must beat the previous play with the same number of cards; if everyone passes, the table clears and the last player to play leads again.
- The game ends when only one player still has cards, and the ranking is posted. "📜 How to play" in the lobby shows the full rules.
- If the host presses "🛑 End (host)" mid-game, or the table sits idle for 10 minutes, all stakes are refunded. A lobby that isn't started within 10 minutes closes on its own.

## The casino in Explore

In the Discord Explore lobby, the casino host on the right takes you into the global casino. All nine casino games there (roulette, dice, coin flip, scratch card, slots, tower, high-low, blackjack, lottery) use Global Coin and share the exact same rules and payouts as these commands. The lottery there and `/games lottery` in global mode are the same pot with the same draws. See "Explore".
