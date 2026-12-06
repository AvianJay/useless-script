# 💰 Economy — Economy System

A two-currency virtual economy: **Global Coin** works everywhere, **Server Coin** is a separate currency for each server, and on top of that you get exchange rates, inflation, red packets and item trading. You can't cash out for real money, but you can go all-in at the casino, buy items, or feed the AI. No cap, it's basically a part-time job (｀・ω・´)

## Two currencies

| Currency | Description |
| --- | --- |
| 🌐 Global Coin | Tied to your account and usable in every server and in DMs. "AI Chat" billing, the casinos in "Mini Games" and "Explore", and the skin shop all use it; approved "Contribute" submissions pay it out too. Cap: 10,000,000 per user |
| 🏦 Server Coin | Each server has its own; admins can rename it (default "Server Coin"). How much Global Coin it's worth depends on that server's exchange rate |

In a server that has invited me, commands use Server Coin by default. In DMs, group DMs, or when you use the user-installed version in a server I'm not in, only Global Coin is available. A server with "global mode" turned on also runs everything on Global Coin (see the admin section at the bottom).

## Commands

| Command | Description |
| --- | --- |
| `/economy daily [global_daily]` | Claim your daily 100. Set `global_daily` to True to claim Global Coin instead; the server reward and the global reward are tracked separately, so you can grab both |
| `/economy hourly [global_hourly]` | Claim your hourly 10, resets on the hour; same global option |
| `/economy balance [user]` | Your wallet: Server Coin, Global Coin, the current rate and your total assets in Global Coin. Pass `user` to snoop on someone else |
| `/economy pay <user> <amount> [currency]` | Send money to someone, plus a 3% fee. They get a DM about it |
| `/economy redpacket <amount> <count> [mode] [scope] [expires_minutes]` | Drop a red packet for people to grab, rules below |
| `/economy exchange <amount> <direction>` | Swap Server Coin and Global Coin, 5% fee, servers only |
| `/economy shop` | Open the shop, see buy/sell prices and order straight from the dropdown |
| `/economy buy <item_id> [amount] [scope]` | Buy an item. `scope` picks the server shop (pay Server Coin, goes to your server inventory) or the global shop (pay Global Coin, goes to your global inventory); default is the server shop |
| `/economy sell <item_id> [amount] [scope]` | Sell an item back to the shop for 70% of its current buy price |
| `/economy trade <user> [offer_item] [offer_item_amount] [offer_money] [request_item] [request_item_amount] [request_money] [global_trade]` | Propose an item swap or item-for-cash deal; it only goes through if they hit "Accept trade" within 120 seconds. No fee |
| `/economy history [scope] [page]` | Your transaction history (only you can see it), 10 per page; the last 50 entries are kept for server and for global |
| `/economy leaderboard [currency]` | Top 10 richest, by Server Coin, Global Coin or total assets |
| `/economy info` | Server economy report: rate, health, total supply, admin injection ratio, transaction count and more. Servers only |
| `/economy adminitems` | See items admins gave you and the restrictions on them |

## Daily and hourly rewards

The daily reward follows the calendar date in Taiwan time (UTC+8), so it resets at midnight UTC+8. The hourly reward resets at the top of every hour. Each server's Server Coin rewards are separate, and the global reward is one per account.

- **Streak**: from day 7 of a streak you get +50 extra per day, then another +10 every 3 days after that (day 10: +60, day 13: +70, …). Miss a day and you're back to day 1.
- **Support server bonus** (only if the bot has a support server configured): +10% if you're in the support server, another +50% if you boost it, and when claiming Server Coin, +10% more if this server's owner is also in the support server. For the daily reward the bonus also applies to the streak bonus.

> **Heads up:** more servers means more check-ins. Congrats, you now have a second job (´・ω・`)

## Payments, red packets and trades

`/economy pay` sends at least 0.01 and can't target yourself or bots. Inside a server, leaving `currency` empty sends Server Coin. The fee is charged on top: sending 100 costs you 103 and they receive the full 100.

`/economy redpacket` posts a red packet in the channel; people click "Grab" to take a share:

| Option | Description |
| --- | --- |
| `amount` | Total amount, deducted from your balance right away |
| `count` | Number of shares; each share must be at least 0.01 |
| `mode` | "Equal shares" gives everyone the same (default); "Lucky draw" gives each share a random amount between 0.01 and twice the remaining average, and the last person gets whatever is left |
| `scope` | Auto (default: Server Coin in a server, Global Coin in DMs), Server Coin, or Global Coin |
| `expires_minutes` | How long it lasts, default 1,440 minutes (24 hours), range 1–10,080 (7 days). Anything unclaimed when it expires is refunded to you |

Everyone can grab once, you can't grab your own packet, and there's no fee.

`/economy trade` can offer and request items and money at the same time, but there has to be at least one thing in the deal. Only the invited user can press "Accept trade"; either side can press "Reject trade". If either side is short on money or items at the moment of accepting, the whole trade is cancelled and nothing moves. Set `global_trade` to True to trade with Global Coin and global inventories.

## Shop and exchange

An item's "worth" is measured in Global Coin. The global shop sells at worth; the server shop charges "worth ÷ rate", so the stronger your Server Coin, the cheaper things get. Server custom items are only sold in the server shop, at the Server Coin price the admins set — see "Items".

How `/economy exchange` works:

- Server Coin → Global Coin: you get amount × rate × 95%.
- Global Coin → Server Coin: you get amount ÷ rate × 95%.
- Example: at a rate of 1.2, exchanging 1,000 Server Coin gets you 1,000 × 1.2 × 95% = 1,140 Global Coin.

Exchanging, using the global shop from inside a server, and cashing cheques from a server inventory all count as "cross-currency flow". All of these must be true: admins haven't turned flow off, the server has at least **15 human members** (bots don't count), and risk control hasn't disabled it. If you're short on members, open a ticket in the support server and the bot owner can review an exception.

## Exchange rate and inflation

Rate = how much Global Coin 1 Server Coin is worth. It starts at 1.0 and moves on its own based on what happens in the server:

| Direction | Caused by |
| --- | --- |
| 📉 Depreciation (rate goes down) | Claiming daily/hourly rewards in the server (barely noticeable), selling items to the server shop, exchanging Global → Server Coin, **admins handing out items with `/itemmod give`** (hurts the most: up to 60% in one go, and repeat offenders get punished harder) |
| 📈 Appreciation (rate goes up) | Buying from the server shop, fees taken by `/economy pay`, exchanging Server → Global Coin |
| No effect | `/economy trade`, red packets |

The impact of shop trades and exchanges scales with the amount compared to the server's total money supply, capped at ±5% per event. `/economy info` rates the economy's health by exchange rate: 1.5+ very healthy, 1.0+ healthy, 0.7+ normal, 0.4+ inflating, 0.1+ severe inflation, and anything lower is a full economic collapse 💀

## Cheques

100 / 500 / 1000 cheques mostly come from "dsize" check-in streak rewards; the shop neither sells nor buys them. Cash one with `/item use`: a cheque in your global inventory turns into the same amount of Global Coin; one in a server inventory turns into Server Coin at the current rate (face value ÷ rate) and counts as cross-currency flow. Want to pay someone with a cheque? Just hand it over with `/item give` or `/economy trade`.

## Anti-abuse

- Admins can't print money directly. They can only hand out items that have a price, and every handout is tracked and drags the rate down.
- Admin-given items are flagged: **they can't be sold to the shop and cheques can't be cashed**. The flag follows the item when it's given, traded, or dropped and picked up. Check yours with `/economy adminitems`.
- Global Coin is capped at 10,000,000 per user; the smallest unit is 0.01.
- Every charge and payout settles in one go, so you never pay without getting your stuff.
- If I detect a broken exchange rate (e.g. 10 or higher) or the books don't add up, I automatically disable cross-currency flow for that server. Appeal in the support server to get it back.

## Admin commands 管理員

`/economymod` needs the Manage Server permission and only works in servers.

| Command | Description |
| --- | --- |
| `/economymod info` | Detailed admin panel (only you can see it): exact rate, tracked vs. actual supply, admin injections and total value of admin items, intervention level, flow and global mode status |
| `/economymod setname <name>` | Rename the server currency, up to 20 characters |
| `/economymod toggle-flow` | Turn cross-currency flow (exchange, global shop, cheque cashing) on or off; on by default. The server needs 15 human members and must not be blocked by risk control |
| `/economymod global-mode <enabled>` | Force this server to use the global economy, items and dsize data |

The currency name and flow toggle can also be changed in the [server panel](/panel/). Once global mode is on, `/itemmod`, `/economy exchange` and `/economy info` stop working in that server.

> **Heads up:** turning on `global-mode` is a one-way ticket. After you confirm (only the person who ran the command can press it, within 3 minutes), I sell everyone's server-inventory items at 70%, convert that plus their Server Coin into Global Coin at the current rate **with no fee**, then wipe the server's money and inventories. Admin-given items and unpriced stuff like cheques aren't converted — they just vanish. Turning `global-mode` back off only changes future behaviour; the moved data doesn't come back.
