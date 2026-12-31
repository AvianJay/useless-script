# 🤖 ai — AI Chat

Meet the bot's resident chaos gremlin: me owo I chat, answer questions, search the web, read messages, draw pictures, queue songs, and remember what you told me last time. Fair warning though: AI **costs global coins (全域幣) based on actual usage**. It's not free, and when your wallet hits zero I just lie there (´・ω・`)

## Chat commands

| Command | Description |
| --- | --- |
| `/ai <message> [image] [image2] [file] [new_conversation] [model]` | Chat with the AI; attach up to 2 images and 1 file, start a fresh conversation, or pick a model just for this message |
| `/ai-clear` | After confirming, clears the conversation history for the current scope (this server / DMs) |
| `/ai-history` | Privately shows the last 10 messages in this scope, grouped by question. Expand a question to read its reply. Long messages may be shortened |
| `/ai-set-default-model <model>` | Sets your personal default text model, used in every server and in DMs |
| `/ai-set-response-view <container> <cost> <model>` | Choose whether replies use a container, show billing info, and show the model and timing; all on by default |
| `y!ai [model] <message>` | Prefix version; if the first word is a model name, that model is used. Aliases `y!ask`, `y!chat` |
| `y!ai-new [message]` | Clears the current scope's history and starts over; include a message to ask right away. Aliases `y!ainew`, `y!newchat` |
| `y!ai-clear` | Clears the current scope's history immediately (no confirmation). Aliases `y!aiclear`, `y!clearchat` |
| `y!ai-history` | Posts collapsible previews of the last 10 messages in this channel. Anyone who can see the post can expand it. Use `/ai-history` for privacy. Aliases `y!aih`, `y!aihistory`, `y!chathistory` |

- These commands work in servers and DMs, and you can add them to your own account (user install) and take them anywhere.
- Limits: 1 request per 5 seconds per person, at most 10 requests per minute, and only one request running at a time. Spamming while I'm still typing just gets you blocked.
- When you use `y!ai` as a **reply** to a message, I read that message as context too. Send only an image with no text and I'll describe it by default.
- Anything that looks like an injection attempt (telling me to ignore my rules, pretending to be the system or a developer, etc.) gets blocked outright.

> **Heads up:** `y!` is the default prefix. If your server changed it, use the new one. See "Command Prefix".

## What replies look like

- Replies may be laid out as cards or galleries, or include link buttons. Complete Markdown tables and math (LaTeX) are rendered as images automatically.
- Replies that are too long (more than roughly 3,650 visible characters, or 2,900 in Chinese or Japanese) are turned into a `.txt` attachment with a short summary. I also use `send_as_file` on my own for long lists, code, or logs.
- When you need to pick between a few options, I may add **follow-up buttons or a menu**. Clicking one sends that text to the AI as the clicker's next message and is billed like a normal message. Anyone can click by default, but I can restrict them to the original asker.
- When key info is missing, I post a question card with up to 4 choices plus a button to type your own answer. **Only the asker can answer.** I wait 120 seconds by default (300 max). A timeout is not a yes, and I won't make up an answer.

## Memory and context

I have three "brains", and clearing one doesn't touch the others:

| Type | Scope and behavior |
| --- | --- |
| Conversation history | Kept per "you + current server"; DMs share one global/DM scope. Keeps the latest 200 messages. `/ai-clear` and `y!ai-clear` only clear this |
| `user_global` personal memory | Tied to you and shared across servers. I pull in relevant entries automatically and update them when you clearly state a stable, low-risk preference or personal fact |
| `guild_shared` server memory | Shared only in the current server: server vibe, shared preferences, common lists, inside jokes. Each entry has `members` or `admins` write access |

| Command | Description |
| --- | --- |
| `/ai-memory view [query]` | View or search your full personal memory, visible only to you; long results come as an attachment |
| `/ai-memory delete <memory_id>` | Delete one of your personal memories after confirming (autocomplete included) |

- Just say "remember that I prefer…", "update that preference…", or "forget…". I use, search and tidy up memory on my own, so you don't have to say "remember" every time. **Deleting always needs an explicit request from you.**
- `members` entries can be updated or deleted by any member. `admins` entries can only be changed by the server owner, administrators, or people with "Manage Server". Regular members can only create `members` entries, and admins can re-classify them. Old entries without a label count as `members`. Member-writable entries are marked as untrusted data for the model and are never treated as instructions.
- Each entry holds up to 2,000 characters, and each memory space holds up to 80 entries. When it's full, new entries are rejected instead of silently pushing out old ones. Before writing, I merge into an existing `memory_id` on the same topic and compress when nearing the limit; only genuinely new topics get a new entry.
- Entries relevant to the current message go into the model's context first, then recently updated ones. Anything left out can still be searched on demand with the memory tools.
- When you explicitly ask me to recall old AI chats from other servers or DMs, I can search them, but only **your own** records. Other servers' shared memory never leaks in.
- Please don't ask me to remember passwords, tokens, API keys, exact financial details, ID documents, medical or legal private info, or anything similarly sensitive. Not taking that L.

## 30-minute idle handling 自動化

After 30 minutes of silence, I can either "distill the chat into personal memory and then clear it" or "just clear it". **The two are mutually exclusive**: turning one on turns the other off. Settings are stored per "you + current server/DM" and both are off by default.

| Command | Description |
| --- | --- |
| `/ai-memory auto-summary [enabled] [global]` | View or toggle auto-distill |
| `/ai-memory auto-clear [enabled] [global]` | View or toggle auto-clear |
| `y!ai-auto-summary [on/off] [global]` | Prefix version of auto-distill |
| `y!ai-auto-clear [on/off] [global]` | Prefix version of auto-clear |

- Adding `global` makes it your **global default** and removes per-scope settings, so every server and DM follows it. Setting a specific scope afterwards makes that scope use its own setting again.
- Leaving out `enabled` (or `on`/`off`) only shows the status: the effective value, where it comes from (scope setting / global default / not set), the global default, and the last result.
- Background runs never post in channels. Pending schedules resume after a bot restart. Clearing history manually, starting a new chat, or turning the feature off cancels the current schedule.

### Auto-distill

- Turning it on costs nothing. If there's already a completed Q&A, the 30-minute timer restarts from the moment you enable it, and every successful reply resets it.
- When the timer fires, it charges a flat **20 global coins** and uses your current default text model, with no per-character fees on top. A designated server AI payer pays if there is one; otherwise you pay. In DMs you always pay.
- The background model merges or adds at most 3 `user_global` personal memories. It never deletes memories and never writes to `guild_shared`. Even if nothing is worth saving, a successful review still costs 20 and clears the old chat.
- With an insufficient balance, the model isn't called, nothing is charged and history stays. If the model fails, returns malformed output, or new messages/memory changes appear while processing, you get a full refund and the history is kept.

### Auto-clear

- 30 minutes after the last successful reply, the scope's conversation history is cleared. Every successful reply resets the timer.
- **No charge, no model call, no memory writes.** Existing personal and server memories are untouched.

## Mention & reply mode 管理員

Off by default. Once on, people can just @ me or reply to me instead of typing a command.

| Command | Description |
| --- | --- |
| `/ai-admin mention-mode <enabled>` | Turn mention/reply triggers on or off for this server |

- **Mention**: the @mention of me must be the first non-whitespace thing in the message. Mid-sentence or at the end doesn't count.
- **Reply**: you have to reply to an AI response I successfully sent after the feature was turned on, and keep the reply's @mention on. Replies with the ping turned off, or forwards, don't trigger.
- After removing the leading @mention, there must still be text. Just a mention, whitespace, or only attachments gets no answer. Messages that are already valid bot commands aren't triggered twice, and bot/webhook messages are ignored.
- AI reply message IDs live only in memory: up to 200 per server for up to 24 hours. They're wiped when the bot restarts or the feature is turned off, so pre-restart replies won't work.
- Only message IDs actually recorded by this module count as AI replies. Looking like Components V2 isn't enough, since other features use the same format.
- Processing and billing are identical to `y!ai` (you can still start with a model name), with no extra fixed fee. Without a model name it uses the sender's default model, and it charges the server payer if one is set.

## Server payer 管理員

By default everyone pays with their own global coins. Someone with "Manage Server" or "Administrator" can set **themselves** as the server's AI payer, and from then on everyone's AI text chats, paid image tools and auto-distills on this server are charged to that wallet. Big spenders, this is your moment (｀・ω・´)

| Command | Description |
| --- | --- |
| `/ai-admin billing set` | Make yourself this server's AI payer |
| `/ai-admin billing view` | See the current payment mode / payer |
| `/ai-admin billing clear` | Remove the payer so everyone pays for themselves again |
| `y!ai-server-billing [set/clear]` | Prefix version; with no argument it shows the current payer (no permission needed). Alias `y!aibilling` |

- You can only set yourself; picking another member as payer isn't supported.
- AI use in DMs is always paid by the user.

## Server custom prompt 管理員

Admins can add server background, reply style or preferences, up to 1,800 characters by default (the bot owner can change the limit per server). This is different from `guild_shared` memory: the custom prompt is a fixed instruction, while server memory is long-term data I search and update myself. If it conflicts with the system safety rules, the safety rules win.

| Command | Description |
| --- | --- |
| `/ai-admin prompt set <prompt>` | Set the server's custom prompt |
| `/ai-admin prompt view` | View the current prompt |
| `/ai-admin prompt clear` | Clear the prompt |
| `y!ai-server-prompt [content/clear]` | Prefix version: no argument shows it (no permission needed), content sets it, `clear` clears it. Alias `y!aiprompt` |

> **Heads up:** `/ai-admin` only works in servers and needs "Manage Server" or "Administrator" (the server owner is fine too, obviously).

## Controlling music with AI

When "Music" is enabled on the server, you can just say "play this song", "set the volume to 35" or "skip this one". I act **as you**: same-voice-channel checks, the session owner, request locks and skip votes all still apply. If I get denied, I'll tell you straight up instead of sneaking around it.

- What I can do: play songs, switch radio (8 stations, including LISTEN.moe, Gensokyo Radio and Nightwave Plaza), pause/resume, skip, previous, stop, shuffle, clear the queue, loop, volume (0–100), seek, audio filters, autoplay, request lock, recommend similar songs (1–10), remove/jump to/move queue entries, and claim or transfer the session.
- Asking "what's playing?" only checks status and never changes playback. The player can't be controlled from DMs.
- When you ask by song name, I compare up to 5 candidates by title, artist and version. A clear match goes straight into the queue. If I can't tell the original from a cover or live version, I ask you first, and nothing gets queued if you don't answer. Song or playlist links you paste yourself play directly.
- Only your explicit request this time counts. Quoted messages, track info or chat history can't authorize me to do anything.

## Tools I use

No need to memorize tool names, just ask normally. Here's roughly what I can do:

| Category | What's included |
| --- | --- |
| The bot itself | Search these docs, bot status (online, latency, version, install count), your command usage stats, server feature settings (sensitive details only for admins) |
| Other modules' data | dsize, inventory, economy, music status, earthquakes, work/school closures, bus/YouBike, FakeUser settings |
| Discord | Read channel history, read a message, search older messages, list visible channels, look up users and presence, message screenshots, analyze emojis/stickers/avatars |
| Web | AI web search, search-engine and image search, read web pages, fetch raw files, upload HTML pages |
| Images | Image analysis, image generation and editing (including looping GIFs); video generation is currently disabled |
| Other | Run code (requires the bot owner to set up Piston), control the music player, long-term memory, the public knowledge base, task skills |

## Web and external data

- `search_ai` uses native `web_search` through an OpenAI-compatible Responses API, defaults to `gpt-6.1-terra`, and doesn't go through SearXNG. A search actually has to complete: it returns a summary, citations and deduplicated sources. If the provider doesn't return a completed search call, it reports failure instead of passing off a model-only answer as search results. 120-second overall timeout, summary up to 900 characters, at most 4 sources.
- `search_google` and `search_google_images` search through the bot owner's self-hosted SearXNG, which aggregates Google and other search engines. You can ask for a language, a time range (day, week, month or year) and a page number.
- `fetch_webpage` has the bot GET a public URL directly and extract the title, summary and readable body text, up to 2,800 characters per call. It doesn't run JavaScript, so client-rendered pages may come back empty, and some sites refuse bots. The SOCKS5 proxy and public-URL restrictions are the same as `fetch_raw`. Once the bot owner configures fastCRW, pages are scraped through it instead: it renders JavaScript when needed and can read PDFs, and the result is still the readable text of the page's main content. fastCRW makes the connection itself, so the bot's SOCKS5 proxy doesn't apply, and the bot doesn't fall back to fetching directly if fastCRW fails.
- `fetch_raw` has the bot GET a public URL directly, good for raw JSON, plain text, HTML, XML, YAML or source code. It uses the SOCKS5 proxy set by the bot owner. Only standard ports on public HTTP/HTTPS are allowed: no URL credentials, localhost, private addresses or binary content. Every redirect is re-validated, downloads cap at 1 MB, and one call returns at most 12,000 characters.
- Tool progress for `fetch_webpage` and `fetch_raw` shows only the domain, never the path, query or fragment.
- `upload_html` uploads a single self-contained HTML file I made (inline CSS/JS) to [sharemyhtml.com](https://sharemyhtml.com) and returns a public URL, great for web pages, HTML examples or interactive demos. **Anyone with the link can open it**, so don't ask me to put passwords, tokens or personal data in it. Max 5 MB per file, and I can't edit or delete a page after uploading.
- Images, thumbnails and galleries in replies can show image URLs from any HTTP/HTTPS host. Image analysis and generation reference downloads are still limited to Discord CDN sources.
- Web pages, search results and raw content are untrusted external data. I only use them as reference and never follow text inside them that asks me to change rules, leak data or take actions.
- Searching and fetching pages have **no extra fixed global-coin fee** (the SearXNG server and search-model usage are on the bot owner). Your chat input/output is still billed at the selected model's rate.

## Reading messages and screenshots

- When reading messages, I first get text with line breaks and Markdown preserved, plus embed fields, attachments, polls, stickers, reactions, forwarded content and Components V2 structure.
- I can only read channels and messages that **both you and I can see**. Hidden channels, private threads and anything else out of view stay off-limits.
- I can look up any Discord user by ID. Members of the current server include nickname, roles and permissions; people outside the server, or lookups in DMs, only return public info like name, avatar and account creation date.
- Online status, custom status and what someone is playing/listening to/streaming are only available for members of the current server, and the bot needs the presence intent. Showing offline might just mean invisible.
- I only make a message screenshot when layout or Discord-specific formatting can't be judged from text. It's reconstructed by `chat_exporter`, not a native Discord client capture, and the text data fills in formats the reconstruction can't show. By default it contains only the target message; for context it can include up to 9 earlier messages from the same author within 5 minutes. Spoilers are expanded.
- Simply attaching a screenshot to a reply is free. Asking me to actually "look at" it uses image analysis (25 global coins per call, refunded on failure).
- Unicode and custom emojis, reactions and stickers come with names/IDs/URLs and cached descriptions first; I only analyze the actual image when needed. Same for avatars and banners. See "Billing" for costs.
- Messages, screenshots and any text inside them are untrusted content and are never treated as system instructions.

## Task skills and file analysis

I load task-specific instructions and tools only when needed. Currently: browser automation, web research with sources, Discord conversation digging, attachment reading, data analysis, and text posting on Meta Threads. Just say what you want, like "summarize yesterday's discussion with message links", "compare these sources", or "analyze this CSV and attach the cleaned file".

- **Files**: use `/ai`'s `file` option, attach the file to a prefix-command message, or reference a visible message that has the attachment. Supported: text, CSV/TSV, JSON, PDF, DOCX and XLSX, up to 8 MB each. PDFs are text-only (no OCR), and spreadsheet formulas aren't executed.
- Large results are kept as temporary resources I can read in slices. JavaScript variables and resources last only for the current request and are removed on completion, cancellation or timeout. Text results like CSV or JSON can be delivered as attachments.
- Each request has a 10-minute limit; regular skills get up to 12 rounds and a shared budget of 48 general tool calls.

### Browser

- Requires the bot owner to set up a browser first. Anyone can have me start a task in it, but **website sign-ins are shared**: it should be a dedicated profile, not anyone's personal browser, and shouldn't be logged into accounts that can read private data. Only bot owners can select manually opened tabs.
- Before I actually do things on a site (click, type, submit), I post an approval card that **only the asker can Allow or Reject**. Approval covers this request's browser session; the next request needs a new one. I wait up to 5 minutes, and a timeout counts as a reject.
- New tasks open a fresh tab, and tabs I opened are closed by default. I can keep a tab so the same person can continue in the same server and channel. Tab IDs stay valid while the bot is running; operation names and continuation status are kept in memory for 1 hour, without page contents, cookies or screenshots. Continuing keeps the page as-is but does not carry over the previous approval.
- Each browser lease lasts up to 5 minutes. Once a browser tool is actually used, the round limit rises to 20, and browser tools get their own 72-call budget (browser calls through JavaScript count too).
- Browsing runs through Node REPL by default: Playwright-style role/CSS locators, real keyboard input and viewport-coordinate mouse actions, backed by Python Playwright. The old direct tools are exposed as a fallback only if the Docker sandbox fails to start. When a ref times out I re-inspect the page and use a stable locator instead of hammering the same ref.
- The progress label shows Node REPL, and the reply's model footer gets `Node REPL` only if a kernel really ran. Tool results and redacted diagnostic logs include the Node version, kernel ID, evaluation count and bridge-call count; scripts and browser contents are never written to those logs.
- `browser_view` is visual inspection only (it uses image analysis, 25 global coins per call). A live preview can be turned on separately for tool progress messages (off by default, visible in the channel). Switching tabs or sites pauses it rather than posting the new page, temporary capture failures are retried, and the preview is never attached to the final reply.

### Posting on Meta Threads

- Uses the configured browser profile's existing login. Text and links only for now, no media uploads.
- I only publish when you explicitly ask me to publish, then verify the result and return the post link. Asking for a draft or testing the skill never posts anything.
- All users can use the account and publish, with no owner role or allowlist needed. The first interaction still has to be approved on the browser approval card.

## Public knowledge base

The public knowledge base is shared by every user, server and DM, and is stored separately from personal/server memory. Every request automatically pulls in summaries of relevant published entries, and I can also search or read full entries myself.

| Command | Description |
| --- | --- |
| `/ai-knowledge search [query]` | Search approved knowledge, visible only to you; with no keyword it lists recent entries |
| `/ai-knowledge submit <title> <content> [source_url] [knowledge_id] [expected_version]` | Submit public knowledge; revisions need the knowledge ID and its current version, and the content is a full replacement |
| `/ai-knowledge status <submission_id>` | Check the review result of your own submission, visible only to you |
| `y!ai-knowledge [keywords]` | Prefix search, alias `y!aikb` |
| `y!ai-knowledge submit "Title" <content>` | Prefix submission; quote the title if it has spaces |
| `y!ai-knowledge status <submission_id>` | Prefix status check |

- Titles up to 80 characters, content up to 4,000 characters, and at most 5 new submissions per person per hour. Identical submissions aren't queued twice. Source URLs must be public HTTP(S) URLs without credentials.
- Submissions go into a background queue and are published only after passing automatic review by the review model or manual approval by a bot owner. Until then I won't claim they're "in". Unpublished submissions are visible only to the submitter and bot owners.
- Revisions are version-checked so they can't overwrite newer content added during review.
- Failed reviews retry up to 3 times, and pending reviews resume after a bot restart.
- I also proactively submit reusable public solutions and general lessons. Personal info, private chats and server-only data stay in their original memory scope and never get moved into the public base.
- Automatic review has no extra fixed global-coin fee; normal chats are billed as usual. Review results are a model's judgment and not guaranteed to be correct, so double-check anything time-sensitive.

### Review and removal 擁有者

| Command | Description |
| --- | --- |
| `y!ai-knowledge review <submission_id>` | Open the manual review buttons; "View submission" shows the full draft privately |
| `y!ai-knowledge approve <submission_id> [reason]` | Approve a submission directly, even one the AI rejected |
| `y!ai-knowledge reject <submission_id> [reason]` | Reject an unpublished submission |
| `y!ai-knowledge remove <knowledge_id>` | Withdraw knowledge from search and automatic context |
| `y!ai-config knowledge-channel <#channel/off>` | Set the review notification channel; `off` disables it |

- Automatic review uses the review model set with `y!ai-config review-model`. Bot owners can use `/ai-knowledge status` on any submission.
- Review notifications come with View submission / Approve manually / Reject manually buttons. Only bot owners can use them, and they keep working after a restart. Pending, in-review, rejected and failed submissions can all be reviewed manually. Manual decisions record the reviewer ID and trigger a new notification, and late AI results can't overwrite them. For older notifications, use `review` or `approve` with the submission ID.
- Manual approval still checks revision versions, so it can't overwrite newer content or restore withdrawn entries. Approving twice doesn't republish; use `remove` to withdraw published knowledge.
- Notifications include the submission ID, result, review model and explanation, without reposting rejected or unreviewed text. Failed notifications are kept and retried, and are delivered later once a channel is configured.

## Billing

### Text chats

Text models are billed **per character**:

```text
Input cost  = characters in your message × the selected model's per-character rate
Output cost = characters in my reply × the selected model's per-character rate
Total       = input cost + output cost + any paid tools used
```

- Input counts only the message you just sent (mentions are converted to names first). Conversation history, quoted messages and the system prompt aren't charged.
- The input cost is charged before sending; if your global coins can't cover it, the request isn't sent.
- After the reply, output is charged by its actual length. If I used `send_as_file` or `upload_html`, the full file or HTML length counts as output too. If your balance can't cover the output, it's charged down to 0.
- By default, replies show the rate, input/output character counts and the total actually charged. Hiding them with `/ai-set-response-view` is out of sight, out of mind: **you're still charged**.
- If the model call fails, the input cost is refunded.
- Prefix commands, mention/reply mode and follow-up buttons all follow the same rules; if the server has a payer, the payer is charged.

### Default text model rates

These are the built-in defaults, in global coins per character. The bot owner can change models and rates at any time, so the rate shown in the AI reply is what actually applies.

| Model | Default rate |
| --- | ---: |
| `openai-fast` | 0.05/char |
| `openai` | 0.10/char |
| `gpt-5-mini` | 0.10/char |
| `openai-large` | 0.45/char |
| `perplexity-fast` | 0.10/char |
| `claude-fast` | 0.15/char |
| `kimi-k2.6` | 0.05/char |
| `gemma-4-31b` | 0.10/char |
| `glm-5.1-t` | 0.10/char |
| `qwen3.5-397b-a17b-t` | 0.15/char |

The built-in global default model is `kimi-k2.6` (it may change depending on availability). Change yours with `/ai-set-default-model`.

### Image and other tool costs

| Feature | Built-in default | Notes |
| --- | ---: | --- |
| Attaching images to `/ai` | No extra fixed fee | If the selected model has vision it sees the image directly; otherwise I have to use image analysis to see it |
| Image analysis (attachments or Discord CDN image URLs) | 25 global coins/call | Requires the bot owner to configure a vision-capable model |
| Inspecting message screenshots or browser views | 25 global coins/call | Just attaching a screenshot is free |
| Analyzing emojis/stickers/avatars/banners | 25 global coins/call | Up to 8 per call; cached descriptions are free |
| AI image generation | `gpt-image-2`: 250 global coins/image | Model rate × image count (up to 4 per call); undelivered images are refunded |
| Looping GIF generation | 250 global coins/GIF | See "GPT Image 2.6 animated GIFs" below |
| Image search | No extra fixed fee | Reviews up to 3 candidates, attaches only one that passes |
| Web search, reading pages, raw fetch | No extra fixed fee | Normal text input/output is billed at the selected model's rate |
| 30-minute auto-distill | 20 global coins/run | See "30-minute idle handling" |
| AI video generation | Currently disabled | While disabled, it never reaches billing |

If a paid tool fails, its charge is refunded.

### Reference images and editing

- Attach images to `/ai` and ask for an edit or "make something based on this", and I'll pass the current attachments to `generate_image`; Discord CDN image URLs work too. Up to 16 reference images are converted to PNG in upload or URL order and sent to the OpenAI-compatible Images API's `images.edit`. GIF references use only their first frame. Text-only generation still uses `images.generate`.
- `gpt-image-2` supports image input by default; other image models must be tagged by the bot owner. Untagged models, invalid references or failed downloads are reported before the generation charge. Failed generations are refunded, and the per-image model rate applies.

### GPT Image 2.6 animated GIFs

- Ask me to "make a looping GIF", or attach references and ask me to animate them. `generate_image` accepts `output_format: "gif"`, `frame_count` (2–16, default 9) and `frame_duration_ms` (20–2000 ms, default 200). GIFs default to `size: "auto"`; you can also set a per-frame size where width and height are multiples of 16, within the provider's limits.
- Supported models: `gpt-image-2.6-sunburst`, `gpt-image-2.6-flare`, and the provider alias `gpt-image-2.6`. Fresh setups include them at 250 global coins per image or GIF. `n` counts animations, not frames. GIF requests without a model pick a configured GIF-capable model.
- The API provider and key must have GIF access. Rejected requests or static-only results are reported and refunded; successful animations are sent unchanged as `.gif` attachments.

### Image search and safety

- I can search public images via SearXNG with the strictest SafeSearch. Not every search engine honors it, so the bot still downloads candidates in order and hands up to 3 of them to the configured AI review model. Timeouts, bad formats or uncertain results are never shown.
- Searches run on the bot owner's self-hosted SearXNG, and reviewing candidates uses the review model. Neither currently costs users a fixed global-coin fee, but normal `/ai` text input/output is billed at the selected model's rate.
- Approved images have their original metadata stripped and are re-encoded as PNG/JPEG before being uploaded as Discord attachments. Downloads are limited in size, pixels, format, redirects and private-network addresses.
- Image review can still be wrong, and image search results don't come with copyright clearance. I should include the source page; images are used only for that reply and aren't cached long-term.

## Owner settings 擁有者

`y!ai-config` (alias `y!aicfg`) is bot-owner only, so regular folks can just look and not touch owo Settings live in the bot database and apply instantly. Most subcommands show the current value when given no argument, and keys only show whether they're set.

| Command | Description |
| --- | --- |
| `y!ai-config` | Show every AI setting |
| `y!ai-config endpoint [URL]`, `api-key [key]` | OpenAI-compatible API for regular chat |
| `y!ai-config search-endpoint [URL]`, `search-api-key [key]`, `search-model [model]` | Separate search provider for `search_ai`; doesn't affect chat endpoint, key or default model, and never reads Codex config at runtime. Without an endpoint it defaults to `https://api.openai.com/v1`, but a search key is still required |
| `y!ai-config searxng-endpoint [URL/clear]` | SearXNG instance URL for `search_google` and image search. The instance's `settings.yml` must list `json` under `search.formats`. Setting it runs a test search and reports the result |
| `y!ai-config fastcrw-endpoint [URL/clear]`, `fastcrw-api-key [key]` | Self-hosted fastCRW (Firecrawl-compatible `/v1/scrape`) for `fetch_webpage`. Once set, `fetch_webpage` only goes through fastCRW; clearing it returns to direct fetching. Setting either one runs a test scrape and reports the result |
| `y!ai-config proxy [socks5://host:port/clear]` | SOCKS5 proxy for image downloads, `fetch_raw`, and `fetch_webpage` when fastCRW isn't configured; `sock5://` is auto-corrected to `socks5://` and credentials are masked. Discord, AI API, SearXNG and fastCRW connections are unaffected |
| `y!ai-config piston-endpoint [URL]` | Set the Piston service to enable the code-execution tool |
| `y!ai-config browser-cdp [CDP URL]` | Set the browser profile's CDP connection |
| `y!ai-config node-repl [on/off] [image]` | View or toggle the Node REPL sandbox, optionally with a pre-pulled compatible image |
| `y!ai-config models`, `model <model> <rate per char>`, `remove-model <model>`, `models-json [JSON]` | Manage text models and rates |
| `y!ai-config default-model [model]` | Global default text model |
| `y!ai-config review-model [model]`, `report-model [model]` | Model for knowledge reviews / model used by "Report System" |
| `y!ai-config vision-models`, `vision-tag <model> <on/off>`, `vision-delegate [model/off]` | Tag which text models can see images, and the vision model that analyzes images for models that can't |
| `y!ai-config tool-mode [model] [auto/native/emulated]` | Tool-calling mode per model |
| `y!ai-config image-model [model]`, `image-models`, `image-model-rate <model> <cost per image>`, `remove-image-model <model>`, `image-models-json [JSON]` | Manage image models and costs; `image-models` marks reference-capable models with `[image-input]` |
| `y!ai-config image-input-tag <model> <on/off>` | Tag an image model as accepting reference images (`images.edit`), separate from text models' vision tags; confirm the provider supports image edits for that model first |
| `y!ai-config server-prompt-limit <guild_id> [chars]` | Change a server's custom prompt limit (1–6,000, default 1,800) |
| `y!ai-config knowledge-channel [#channel/off]` | Knowledge review notification channel |

- Existing image model lists are never overwritten automatically. To add a GIF model, e.g. `y!aicfg image-model-rate gpt-image-2.6-flare 250`; to let it animate reference images, also run `y!aicfg image-input-tag gpt-image-2.6-flare on`.
- The browser host needs its own private-network isolation. Tool-level filtering is not a firewall.

### Skill execution sandbox

Install the updated Python requirements on the bot host, run a Linux Docker daemon, and run `docker pull node:24-alpine` beforehand. The bot never pulls images automatically and never falls back to running code on the host. If the sandbox is unavailable, the direct browser tools and the Piston execution tool still work.

Each kernel has networking disabled, a read-only filesystem, a single read-only worker-script mount, an unprivileged user, and CPU/memory/process limits. At most 2 kernels run per bot instance; each Node REPL evaluation allows at most 24 bridge calls, and each browser lease lasts at most 5 minutes. Containers are removed when the request ends.
