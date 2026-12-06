# 🎒 ItemSystem — Item System

Your inventory: stuff from the shop, check-in rewards and admin handouts all lands here. Use it, gift it, or drop it in a channel and watch people fight over it. Servers can also make their own custom items — redeem tickets, prank items, meme generators, whatever owo

## Two inventories

Everyone has a **server inventory** (one per server) and a **global inventory** (tied to your account). They're completely separate and there's currently no way to move items between them. If you leave `scope` empty, commands use the server inventory in servers I'm in, and the global inventory in DMs or the user-installed version. In a server with global mode on, everything uses the global inventory.

## Commands

| Command | Description |
| --- | --- |
| `/item list [scope]` | See your items, their descriptions and worth |
| `/item use <item_id> [scope]` | Use an item and trigger its effect |
| `/item give <user> <item_id> [amount] [scope]` | Give items to someone; they get a DM. Not to yourself or bots |
| `/item drop <item_id> [amount] [can_pickup] [pickup_duration] [pickup_only_once] [scope]` | Drop items in the current channel for people to grab with the "Pick up" button |

`/item drop` options:

| Option | Description |
| --- | --- |
| `can_pickup` | Whether others can pick it up, default "Yes". "No" makes the items vanish on the spot |
| `pickup_duration` | How long it can be picked up, 1–86,400 seconds, default 60. Whatever's left when time runs out disappears |
| `pickup_only_once` | Whether each person can only pick up once. Default "No", so fast fingers can keep grabbing |

Each click on "Pick up" gives 1 item, and the person who dropped it can grab it back too. If admin-given items get dropped and picked up, the "admin item" flag goes with them.

## Built-in items

"Worth" is in Global Coin, which is also the global shop price; server shop prices are converted with the exchange rate (see "Economy"). Most of these are for "dsize".

| Item | Worth | Effect |
| --- | --- | --- |
| Grass | 5 | Consumed by `/dsize-feedgrass` to feed femboys; can't be used directly |
| Anti-surgery pill | 30 | Nobody can operate on you today; side effect: your measurements shrink for the next two days |
| Japanese cola | 30 | Femboys only: grows it back. You must have measured today; one per day |
| Self-deception ruler | 50 | Your next measurement might come out longer? Once per day |
| Freeze ball | 50 | Just keep it in your inventory: it's used automatically when you miss a check-in, saving your streak |
| Viagra | 100 | Only after you've measured today: today's result carries over to tomorrow, for better or worse |
| Cloud ruler | 200 | Measure someone who hasn't measured yet today |
| Scalpel | 250 | Operate on someone who measured today; always succeeds |
| Rusty scalpel | 300 | Operate on someone who measured today and turn them into a femboy |
| [Skill] Spray and Pray | 500 | Damages a random non-femboy on the leaderboard; with bad luck that's you |
| 100 / 500 / 1000 Cheque | Not sold | Cash it with `/item use`, see "Economy" |

## Admin commands 管理員

`/itemmod` needs the Manage Server permission, only works in servers, and only touches server inventories. The whole group is disabled in servers with global mode on.

| Command | Description |
| --- | --- |
| `/itemmod give <user> <item_id> [amount]` | Give a member items. Only priced items can be given; they get flagged as "admin items" and push the Server Coin rate down |
| `/itemmod remove <user> <item_id> <amount>` | Remove items from a member's server inventory |
| `/itemmod list` | List every available item (built-in + this server's custom items) |
| `/itemmod listuser <user>` | Look at a member's server inventory |
| `/itemmod addcustom <name> <content> [description] [list_in_shop] [price] [remove_after_use] [ephemeral_response] [revenue_share_user]` | Create a custom item |
| `/itemmod editcustom <item_id> [name] [description] [content] [list_in_shop] [remove_after_use] [ephemeral_response] [revenue_share_user]` | Edit a custom item |
| `/itemmod removecustom <item_id>` | Delete a custom item |
| `/itemmod listcustom` | List this server's custom items with a content preview and shop status |

> **Heads up:** admin-given items can't be sold to the shop and admin-given cheques can't be cashed — see the anti-abuse section in "Economy". If you want to reward members, letting them buy stuff with their own money is usually healthier.

## Custom items

When someone uses a custom item, I send the content you set. Content supports the "Auto Reply" template syntax (variables, `if` conditions, `math`, embeds, `newmsg` / `edit` and so on), and broken syntax is rejected when you create or edit the item.

| Option | Description |
| --- | --- |
| `name` | Item name, up to 100 characters |
| `content` | What gets sent when it's used, up to 2,000 characters |
| `description` | Item description, optional, up to 500 characters |
| `list_in_shop` | Whether to list it in the server shop, default no |
| `price` | Required when listing, in Server Coin; selling it back still pays 70% |
| `remove_after_use` | Whether it's consumed on use, default yes |
| `ephemeral_response` | Whether the reply after using it is visible only to the user, default no |
| `revenue_share_user` | Revenue share: every time someone uses up this item, this user gets 90% of the price in Server Coin. Only for listed, single-use items, and not a bot |

After creating it you'll see the item ID (starts with `custom_`); the other commands also have autocomplete for it.

> **Tip:** `editcustom` can't change the price. Turning `list_in_shop` off deletes the price too, and the item can't be re-listed afterwards — to reprice, delete it and make a new one. Once you delete a custom item, copies still sitting in people's inventories become invalid and can't be used or given away.
