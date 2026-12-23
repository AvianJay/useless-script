# 🎭 FakeUser — Fake User 娛樂

Speak through a webhook wearing someone else's name and avatar, perfect for manufacturing "but he literally said that" moments. Don't worry: admins keep a log, and the people you impersonate can blacklist you owo

| Command | Description |
| --- | --- |
| `/fake <user> <message>` | Send a message in the current channel using that user's display name and avatar |
| `/fake-blacklist <user>` | Toggle "this person may not impersonate me"; pick me (the bot) to block everyone |
| `/fake-admin log-channel [channel]` | Set the log channel and turn the feature on; leave the channel empty to turn the feature off |
| `/fake-admin filter <mode> [regex]` | Add, remove or view message filters (regular expressions) |

Everything here works in servers only — no DMs, no user install.

## Setup and logging 管理員

The feature is off by default. It only turns on once someone sets a log channel with `/fake-admin log-channel`. From then on, every impersonation (including ones blocked by a filter) is logged there as "who faked whom, and what they said". The `/fake-admin` commands need the "Manage Server" permission by default.

- I need "Manage Webhooks" in the channel where `/fake` is used, and permission to send messages in the log channel.
- Filters are regular expressions matched against the whole message. A match blocks the message and logs it. New filters are syntax-checked, and you can pick existing ones from autocomplete when removing.

## Tricks for sending

- One use every 30 seconds per person (across all servers). The cooldown starts even if your message gets blocked.
- Type `\n` in the message for a line break.
- Use `{t}` or `{t:seconds}` to split messages, e.g. `wait{t:1}look{t:1.5}behind you`. Use at most 2 markers (3 messages total), 0–2 seconds each. Each message must be 1–2,000 characters and not just whitespace. `{t1}` is ordinary text; `{t:abc}` is an error.
- Regular @user mentions normally ping people. Choosing “without mentions” disables all mention notifications in that message.
- If the message contains `@everyone`, `@here` or a role mention: when both you and I have "Mention Everyone" in that channel (plus "Manage Server" for you if the server has AntiBeast on), I'll ask whether to send with mentions, send without mentions, or go back and edit — no answer in 30 seconds cancels it. If those conditions aren't met, the message is sent but nobody actually gets pinged.

## Blacklist

`/fake-blacklist` is your personal list and only applies in the current server. Run it on the same person again to remove them. Anyone on your list gets stopped when they try to impersonate you.

> **Heads up:** don't use this to fake an admin announcement. The log channel sees everything, and "it was a joke" is a skill issue defense (´・ω・`)
