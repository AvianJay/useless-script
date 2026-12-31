# 🎫 Ticket — Tickets 管理員

Members need to talk to the mods privately? One click on the panel button and I open a channel (or private thread) that only they and your staff can see. When it's done, closing it saves an HTML transcript automatically. Way classier than spamming @Admin in general chat and getting left on read (´・ω・`)

| Command | Description |
| --- | --- |
| `/ticket setup <category> <panel_channel> <staff_role> [log_channel] [publish]` | Sets the ticket category, panel channel, staff role and transcript log channel in one go, and turns the system on. `publish` posts the panel right away by default |
| `/ticket panel [channel]` | Posts (or reposts) the ticket panel. Leave out the channel to use the configured panel channel. The old panel gets deleted automatically |
| `/ticket types add <label> [emoji] [style] [category] [staff_role] [welcome]` | Adds a ticket type, which means one more button on the panel. `style` is blue, gray, green or red (default blue) |
| `/ticket types edit <type> [label] [emoji] [style] [category] [staff_role] [welcome]` | Edits a type. Only the fields you fill in change; enter `-` for `emoji` or `welcome` to clear it |
| `/ticket types list` | Lists every type and its custom settings |
| `/ticket types remove <type>` | Deletes a type |
| `/ticket claim` | Claims the current ticket (staff) |
| `/ticket add <member>` | Adds someone to the current ticket (staff) |
| `/ticket remove <member>` | Removes someone from the current ticket (staff; the opener can't be removed) |
| `/ticket close [reason]` | Closes the current ticket. `reason` goes into the transcript summary (staff or the opener) |

## From setup to closed

1. **Setup**: an admin runs `/ticket setup`. I check my own permissions first: the category needs "View Channel", "Manage Channels" and "Manage Permissions", the panel channel needs "View Channel", "Send Messages" and "Embed Links", and the log channel needs "View Channel", "Send Messages", "Embed Links" and "Attach Files". If anything is missing, **nothing is saved** and I list what to fix.
2. **Opening**: a member clicks a panel button → a form asks for a "Subject" and "Description" → I create the ticket with a welcome message, an info card (opener, type, subject, description, opened at) and two buttons: "🙋 Claim" and "🔒 Close".
3. **Claiming**: staff hit "Claim" or use `/ticket claim`, and the info card shows who claimed it. A ticket can only be claimed once, first come first served.
4. **Pulling people in**: need a third person? `/ticket add` them, then `/ticket remove` them when they're done.
5. **Closing**: hit "Close" or use `/ticket close [reason]`, then press "Confirm close" (within 60 seconds). I generate the transcript, send it to the log channel, and delete the ticket channel (in thread mode the thread is archived and locked, or deleted).

> **Heads up:** the Close button can't take a reason. If you want one on record, use `/ticket close reason:...`.

## Who can do what

- **Staff** = anyone with a staff role (you can set several) or the "Manage Server" permission. Staff can claim, add, remove and close inside a ticket. Whether they can *see* a ticket depends on channel permissions: global staff roles see every ticket, while a type's extra staff role only sees tickets of that type.
- **Openers** can only close their own tickets.
- Members with a blacklisted role can't open tickets.
- Each member can have **1** open ticket at a time by default (adjustable 1–10). Go over that and I list their open tickets and tell them to finish those first.
- If the opener leaves the server, I post a note in the ticket.

> **Heads up:** the whole `/ticket` command group is only visible to members with "Manage Server" by default (a Discord limitation: subcommands can't have separate permissions). Members and staff can do everything they need with the buttons inside the ticket, except `/ticket add` and `/ticket remove`, which have no button. To let regular staff use them, go to Server Settings → Integrations → me → `/ticket` and allow your staff role. `setup`, `panel` and `types` still check for "Manage Server" themselves, so staff can't mess with your config.

## Two ticket modes

**Channel (default)**: each ticket becomes a new text channel in the ticket category.

- Fully private by default: @everyone can't see it, only the opener, your staff roles and me. Turn on "Inherit category permissions" to start from the category's permissions instead and add the opener/staff permissions on top.
- The channel name template defaults to `ticket-{number}`. You can use `{number}` (a per-server running number) and `{user}` (username). Names keep only letters, digits, CJK characters, `-` and `_`.
- A category holds at most 50 channels (Discord's limit). Once it's full, no new tickets can open.

**Private thread**: tickets open as private threads in the "Thread channel" (or the panel channel if that's not set), so they don't use up channel slots.

- Openers and staff must be able to view that channel and "Send Messages in Threads". I need "Create Private Threads", "Send Messages in Threads", "Manage Threads" and "Embed Links".
- By default I mention the staff roles in the thread to pull them in (Discord won't auto-add members of very large roles). Anyone with "Manage Threads" can see the thread without a mention.
- People added with `/ticket add` must also be able to see the parent channel, or they still won't see the thread.
- Closing archives and locks the thread by default (history stays). You can switch it to delete the thread instead.

> **Tip:** the mode can only be switched in the [server panel](/panel/) or `/gettingstarted`. `/ticket setup` always asks for a category, so for thread mode, run setup first and switch afterwards.

## Ticket types

With no types, the panel has a single "Open Ticket" button. `/ticket types add` lets you create up to **10** types, each one a button on the panel (say, "Tech Support", "Appeals", "Partnerships"):

- Button looks: label (up to 80 characters), emoji, color.
- Per-type overrides: a dedicated category, an extra staff role (*added* to the global staff, not replacing them), and a dedicated welcome message. Anything not set falls back to the global settings.
- After you add, edit or remove a type, I update the panel that's already posted. If I can't find the old panel, I'll remind you to repost it with `/ticket panel`.
- In `edit`, picking a `category` or `staff_role` overwrites the old one, but there's no way to clear them. To drop a dedicated category or extra staff role, delete the type and recreate it.

## Transcripts

- On close, I grab the latest **2000** messages in the ticket and export them as an HTML file (timestamps in Taipei time). If HTML generation fails or the file is too large, you get a plain `.txt` instead.
- It goes to the log channel together with a summary: opener, claimer, closer, subject, message count, close reason and duration.
- When closing deletes the channel or thread, I post the transcript to the log channel first. If posting fails (say, I'm missing "Embed Links", or Discord has a hiccup), nothing is deleted and the ticket stays open, so you can fix it and close again.
- **No log channel means no transcript.** Once it's closed, it's gone. The confirmation before closing tells you whether one will be saved. Leaving out `log_channel` in `/ticket setup` keeps the current one.
- I need "Read Message History" in the ticket and "View Channel", "Send Messages" and "Attach Files" in the log channel. If any of those is missing, the ticket still closes, but **without a transcript**.
- If the bot runs a website, the log message also gets a "🌐 View transcript on the web" button, so you can read it without downloading anything.

> **Heads up:** web transcript links don't require a login. Anyone with the URL can open them, so don't paste them in public channels.

## Panel and form customization

All of these live under "Tickets" in the [server panel](/panel/) or `/gettingstarted`:

| Setting | Details |
| --- | --- |
| Enable ticket system | The master switch. `/ticket setup` turns it on for you |
| Panel look | Title, description, color (pick one, or type a hex like `5865F2` on the web panel), image URL. Repost with `/ticket panel` for changes to show |
| Welcome message | Posted in the ticket when it opens. Supports `{user}` and `{subject}`. Default: "Hi {user}, thanks for opening a ticket! Please describe your issue in detail." |
| Open form | Can be turned off entirely (the button opens a ticket immediately). Title up to 45 characters, `{type}` inserts the type name |
| Subject field | Label, placeholder, required or not (required by default), length range (max 1–1024, default 100) |
| Description field | Can be hidden. Label, placeholder, required or not (optional by default), length range (max 1–4000, default 1000) |
| Other | Staff roles, blacklist roles, log channel, per-user limit, channel name template, mode-related options |
