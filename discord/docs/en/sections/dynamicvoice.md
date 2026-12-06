# 🔊 DynamicVoice — Dynamic Voice 管理員 自動化

Got a row of "Voice 1, Voice 2, Voice 3" that nobody ever uses? Leave it to me. When someone walks into the entry channel, I build them their own room; when everyone leaves, I tear it down. Your channel list stays clean, no cap.

| Command | Description |
| --- | --- |
| `/dynamic-voice setup <channel> <channel_category> [channel_name]` | Set the entry voice channel, the category for new rooms, and the room name template (`{user}` becomes the user's name) |
| `/dynamic-voice disable` | Turn dynamic voice off (clears the entry channel, category and name template) |
| `/dynamic-voice play-audio <enable>` | Whether to play a join sound before moving people into their new room |
| `/dynamic-voice blacklist-role <role>` | Add a role to the blacklist; members with it can't use dynamic voice |
| `/dynamic-voice unblacklist-role <role>` | Remove a role from the blacklist |
| `/dynamic-voice view-blacklist-roles` | Show the blacklisted roles |

`setup`, `disable` and `play-audio` need the "Administrator" permission; the three blacklist commands are available by default to anyone with "Manage Server". All of these settings can also be changed in the [server panel](/panel/).

## How it works

1. A member joins the entry channel, I create a new voice channel in the chosen category and move them into it.
2. The room name comes from the template, where `{user}` is their username (not their server nickname). Without a template, I use the default in the server's language, e.g. "{user}'s channel".
3. The new room copies the category's permissions and gets the highest bitrate the server allows. The owner gets "Manage Channel", "Create Events" and "Use Activities", so they can rename it or set a user limit themselves.
4. Once the room is empty, it gets deleted automatically.

During setup I set the entry channel's user limit very low (usually 1), so people come in one at a time instead of piling up at the door.

> **Heads up:** I need "Manage Channels" and "Move Members", plus "Manage Roles" to set the room's permissions, and I must have every permission I hand out to the owner myself. Without enough permissions, a room might get stuck half-built (´・ω・`)

## Blacklist

- Members with a blacklisted role who join the entry channel get kicked out of voice, and no room is created.
- Every new room blocks blacklisted roles: they can't connect, send messages in the channel, or create threads.
- Rooms that already exist aren't updated; blacklist changes only affect rooms created afterwards.

## Join sounds

With `/dynamic-voice play-audio` on, when a member joins the entry channel I hop in with them, play a random sound, and only then move them into their new room.

- I need the "Connect" and "Speak" permissions.
- If I'm already in a voice channel in this server (for example playing music), the sound is skipped that time.
- While the sound is playing I'm busy with just that; anyone else who joins the entry channel during those few seconds gets ignored and has to join again.
- The sound library is shared by every server and built from community submissions: upload an MP3, WAV or OGG with `/contribute dynamic-voice-audio <audio>` (max 5MB, 3–10 seconds recommended). Once approved, it joins the pool. See "Contribute".
