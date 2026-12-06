# 🔗 FixLink — Link Fixer 管理員 自動化

Twitter/X, Instagram and TikTok links often show up in Discord as a bare URL with a dead preview. Turn on FixLink and I'll automatically swap those links for fixed versions that embed properly, so nobody has to click out to see the post. Off by default.

| Command | Description |
| --- | --- |
| `/fixlink settings` | Open the interactive settings panel (only you can see it) |

## Settings panel

- `/fixlink settings` needs "Manage Server" and "Manage Webhooks" by default. Only the person who opened the panel can use it, and it expires after 5 minutes.
- The first row of buttons is: feature on/off, remove trackers, webhook mode, and the webhook condition (all links / tracked only).
- Use the menus to pick a built-in platform, enable or disable it, and choose its "primary fixer". Custom platforms are added, edited, disabled and deleted here too.
- The same settings can also be changed in `/gettingstarted` or the [server panel](/panel/).

## Delivery modes

- **Normal reply** (default): I reply to the original message with one line per link: "platform name (linking to the original) • author page • primary fixer". The author page only appears for Twitter/X, Instagram, TikTok, Bluesky, Newgrounds and Threads, when it can be found. If the original link is wrapped in `||...||` spoiler tags, the fixed line is spoilered too. If the fixed link hasn't produced a preview within 7 seconds, the reply deletes itself; if it has, the original message's preview is collapsed so the chat isn't doubled up.
- **Webhook replace**: I resend the message with the author's name and avatar and the links swapped for fixed ones (attachments come along), then delete the original. If there's no preview within 7 seconds, the webhook message is changed back to the original text. Webhook messages get a delete button that only the original author can use.
- The webhook condition can be "all links" or "tracked only". The latter only uses the webhook when at least one supported link carries extra query or fragment data; clean links still get a normal reply.
- Query parameters a platform needs to identify the content don't count as tracking, e.g. YouTube's `v` and `t`, Instagram's `img_index`, Bilibili's `p`.
- Webhook mode keeps the original and falls back to a normal reply when the message is a reply, contains a sticker, poll or voice message, when I'm missing permissions (Manage Messages, Manage Webhooks on the parent channel, Attach Files if there are attachments), or when the fixed text would exceed 2000 characters.

## Remove trackers

When enabled, tracking parameters are stripped from both the fixed links and the original link shown in replies:

- Built-in platforms keep only the query parameters needed to identify the content (e.g. YouTube `v`, Instagram `img_index`, Bilibili `p`), and the fragment is removed.
- Threads URLs lose their query and fragment entirely.
- Custom platforms keep only the query keys you configured; if none are configured, everything is kept.

## Built-in platforms

22 in total: Threads, Twitter/X, Instagram, TikTok, Reddit, Facebook, Bilibili, Pixiv, Pinterest, YouTube, Twitch, Bluesky, Spotify, Mastodon, Tumblr, DeviantArt, Imgur, Weibo, Newgrounds, PTT, Roblox and Fur Affinity.

- Spotify, Mastodon, Tumblr, Imgur and YouTube are disabled by default; turn them on one by one in the panel if you want them.
- Some platforms have more than one fixer (Twitter/X has FxTwitter and VxTwitter, for example). The primary fixer you pick in the panel is used in both normal-reply and webhook mode.
- Only built-in exact source domains and path rules are recognized, and only HTTPS fixers are used; joke domains and dead services from the Awesome Fixers list aren't included. Fixer selection is based on [FixTweetBot Awesome Fixers](https://github.com/Kyrela/FixTweetBot#awesome-fixers).

## Threads

- Supports `/@user/post/id` post links and `/share/code` share links on `threads.com` and `threads.net`.
- Fixers: FzThreads (default) or FixEmbed. FixEmbed needs the canonical post URL; without it, FzThreads is used instead.
- `/share/code` links are first resolved (with a time limit) to the canonical post URL, and the fixed links are built from that; only if resolving fails does it fall back to the FzThreads share URL.
- `/share/code` links always count as tracked, so they use the webhook even under "tracked only".

## Custom platforms

Sites that aren't built in can be added yourself, up to 10 per server:

- Source: platform name (1–40 characters), 1–5 exact source domains, 1–5 path prefixes (starting with `/`), and the query keys to keep when removing trackers (optional).
- Fixer: only structured query fixers, meaning "HTTPS endpoint + the parameter name that carries the original URL + up to 10 static query pairs". The result looks like `https://example.com/embed?url=original-link`.
- Wildcards, regex, IPs, `{url}` templates and domain substitution aren't accepted, and custom rules can't override a built-in platform's domain.
- The "tracked only" condition only checks custom platforms that have query keys to keep configured; without them, I won't guess which parameters are trackers.

## Messages I skip

I only handle new messages sent by real people in servers. Messages from bots and webhooks, links added by editing a message, and links wrapped in `<https://example.com/...>` (deliberately unembedded) are all skipped.

> **Heads up:** the fixers are third-party sites, so when they go down it's not my fault… okay, maybe a little (´・ω・`) If a platform keeps showing no preview, switching its primary fixer in the panel usually does the trick.
