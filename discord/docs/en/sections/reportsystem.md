# 🚨 ReportSystem — Report System

No more screenshotting rule-breaking messages and DMing the mods. Right-click, report, done. I have AI read the context and rate how bad it is first, then the mods deal with it in one click from the report channel.

## How to report

On a message, go `Right-click → Apps → "Report Message"` (long-press the message on mobile), write a reason (up to 100 characters) and send. You get a reply only you can see, and the report goes to the staff's report channel.

- Each message can only be reported once.
- There's a cooldown between reports, 300 seconds by default; people with "Administrator" skip it.
- Members with a report blacklist role can't report.

> **Heads up:** spam bogus reports and the mods can strip your reporting rights in one click, with a public notice to match. Skill issue (´・ω・`)

## Admin commands 管理員

| Command | Description |
| --- | --- |
| `/report settings <setting> [value]` | Change the settings below; leave `value` empty to see all current settings. Needs "Administrator" |
| `/report blacklist-role <action> [role]` | Add, remove or view report blacklist roles. Needs "Administrator" |
| `/report set-server-rules <rules>` | Set the server rules the AI judges against. Needs "Manage Server" by default |

| Setting | Description | Default |
| --- | --- | --- |
| Report notification channel | Report cards and AI verdicts go here. **No channel, no reports** | Not set |
| Moderation notice channel | Punishment notices after an action go here. Same setting as `/moderation-message-channel` | Not set |
| Reply sent to reporters | What the reporter sees after sending | Thank you for your report. We will handle it as soon as possible. |
| Report rate limit (seconds) | Cooldown between two reports from the same person, `0` means no limit | 300 |
| Report notification message | Text sent along with every report, usually a mention of your staff role | `@Admin` (plain text, doesn't actually ping anyone) |

Channels accept `#channel`, a channel ID or a channel name; text settings are capped at 500 characters. To actually ping your staff, @ their role in the "Report notification message". All of this (blacklist roles and server rules included) can also be changed in the "Report System" section of the [server panel](/panel/), where rules can be written on separate lines.

## AI review

When a report comes in, I post a card in the report channel with the reported content, the reporter, the author, the reason, a jump link and attachment URLs, then ask the AI:

1. It reads the reported message plus the author's last 10 messages before it in the same channel as context (looking back at most 100 messages).
2. It compares that against the server rules (5 built-in basic rules if you haven't set any) and gives a severity level from 0 to 5 with a reason.
3. It suggests actions: timeout (with duration), kick or ban. The AI is told to prefer timeouts.

The AI only reads text. Images and attachments aren't analyzed, just listed as URLs for the mods. AI review costs nothing; if the AI fails, the card shows the error and the manual buttons still work.

> **Tip:** the AI only advises, a human makes the call. Reported text is treated as data, not instructions, so trying to sweet-talk the AI inside your message won't get you off the hook.

## Action buttons 管理員

| Button | Permission needed | Description |
| --- | --- | --- |
| Apply AI-suggested actions | Ban Members and the permission required for the action | Applies one valid suggestion and posts a notice only after success. Use manual actions for missing, invalid or multiple suggestions |
| Ban | Ban Members | Enter a reason, how much message history to delete, and a ban duration (empty = permanent) |
| Kick | Kick Members | Kick after entering a reason |
| Mute | Timeout Members | Enter a duration (e.g. `30m`, `1h`, `1d`) and a reason |
| View last 10 messages | Manage Messages | Shows only you the author's 10 most recent messages before the reported one |
| Revoke reporter's report rights | Manage Roles | Gives the reporter every report blacklist role and posts a notice. Made for bad-faith reports; only works if blacklist roles are set |
| Reject report | Manage Messages | DMs the reporter that their report was rejected, with your reason |

Even if someone can see the report channel, pressing a button without the matching permission just gets them refused. Ban, kick, mute and revoking rights all post a punishment notice to the moderation notice channel, including the first line of the reported message under a spoiler. For the notice format and case IDs, see "Moderation Tools".

Each card can be resolved once by a punishment or rejection. Revoking report rights is separate. If only the notice failed, use **Resend notice only** rather than repeating the punishment. Long histories and role lists are attached as text files.

> **Heads up:** after I restart, the buttons on old report cards stop working. Handle those by hand with `/ban`, `/timeout` and friends.
