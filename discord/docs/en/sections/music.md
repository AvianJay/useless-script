# 🎵 Music — Music Playback

Your voice channel's resident DJ has entered the chat owo I play YouTube, SoundCloud and other sources through Lavalink / NodeLink nodes, and if one node dies I fail over to a backup. Each server has one **music session** at a time: I post a self-updating **player panel** in the channel where you started it, so you can run everything with buttons. Every session has an **owner**, so random passers-by can't skip your banger just because they feel like it.

| Command | Description |
| --- | --- |
| `/music play <query>` | Play a song name, URL or playlist (autocomplete supported); a keyword plays the first search result |
| `/music search <query>` | Search YouTube and pick any of up to 10 results to queue (only you see the results) |
| `/music radio <station>` | Switch to radio mode; see "Radio stations" below |
| `/music pause` `/music resume` | Pause / resume playback |
| `/music skip` | Skip the current track; people without control vote instead |
| `/music previous` | Play the previous track again |
| `/music stop` | Stop playback and leave the voice channel |
| `/music queue` | Browse the queue (only you see it), 10 per page, and play now, play next or remove tracks |
| `/music now-playing` | Bring the player panel to the bottom of the current channel |
| `/music remove <position>` | Remove a track from the queue |
| `/music move <position> [new_position]` | Move a track; `new_position` defaults to 1 (plays next) |
| `/music skip-to <position>` | Jump straight to a track in the queue |
| `/music clear` | Clear the queue (the current track keeps playing) |
| `/music shuffle` | Shuffle the queue (needs at least 2 tracks) |
| `/music loop [mode]` | Loop mode: off, track or queue; leave empty to cycle |
| `/music seek <position>` | Jump to a time such as `1:30`, `90`, `+15` or `-10` (not for livestreams) |
| `/music volume [level]` | Leave empty to see the volume, or set it to 0–100 |
| `/music filter <preset>` | Effects: bass boost, Nightcore, Vaporwave, 8D, karaoke (vocal removal), soft, or off |
| `/music autoplay [enabled]` | Keep playing similar songs when the queue runs out; leave empty to toggle |
| `/music recommend [count]` | Queue 1–10 songs similar to the current one (default 5) |
| `/music lyrics [query]` | Lyrics for the current track or a song you name (only you see them) |
| `/music session info` | See the owner, queue, node and rules (only you see it) |
| `/music session claim` | Become the owner while the owner is away |
| `/music session transfer <member>` | Hand ownership to someone in the same voice channel |
| `/music session lock [enabled]` | Lock requests so only people with control can add songs; leave empty to toggle |
| `/music restore-queue` | Manually restore the playback state saved before a restart |
| `/music nodes` | See music node latency and load (only you see it) |

Music commands only work in servers, and almost all of them need you to be in **the same voice channel** as me. Too lazy to type? Just tell `/ai` "play XYZ" — see "Let the AI DJ" below.

## Prefix commands

Slash commands too long? Most features have a `y!` version, and every one also has Chinese aliases such as `y!播放`, `y!跳過` and `y!音量`.

| Command | Description |
| --- | --- |
| `y!play [query]` (`y!p`) | Queue a song; with no argument it resumes playback |
| `y!radio <station>` | Switch stations; see "Radio stations" below for the names |
| `y!pause` `y!resume` | Pause / resume |
| `y!skip` (`y!sk`) `y!previous` (`y!prev`, `y!back`) | Skip or vote to skip / replay the previous track |
| `y!stop` (`y!leave`) | Stop and leave |
| `y!queue` (`y!qu`) | Show the queue (this version is public) |
| `y!nowplaying` (`y!np`) | Bring the player panel to the bottom |
| `y!loop [mode]` (`y!lp`) | Loop mode: `off`, `track` or `queue`; leave empty to cycle |
| `y!volume [level]` (`y!vol`) | Show or set the volume; `y!vol +10` / `y!vol -10` adjust relatively |
| `y!shuffle` (`y!sh`) `y!clearqueue` (`y!cq`) | Shuffle / clear the queue |
| `y!remove <position>` (`y!rm`) `y!move <position> [new_position]` (`y!mv`) `y!skipto <position>` (`y!jump`) | Remove, move or jump to queued tracks |
| `y!seek <position>` | Jump to a time, e.g. `y!seek 1:30` |
| `y!autoplay [on/off]` (`y!ap`) `y!recommend [count]` (`y!rec`) | Autoplay / queue similar songs |
| `y!filter [preset]` (`y!fx`) | Apply an effect, e.g. `y!filter nightcore`; with no argument it opens the effect menu |
| `y!lyrics [query]` (`y!ly`) | Look up lyrics |
| `y!claim` | Take over while the owner is away |

Search-and-pick, session info / transfer / lock, restoring the saved state and node status are slash-only.

## Radio stations

Radio mode plays the station's live stream, and the panel shows the song, artist and cover the station is playing, updating when the song changes.

| Station | Genre | `y!radio` name |
| --- | --- | --- |
| LISTEN.moe | J-pop & anime songs | `listenmoe`, `jpop` |
| LISTEN.moe KPOP | K-pop | `listenmoe-kpop`, `kpop` |
| R/a/dio | Anime & Japanese music, sometimes live DJs | `r-a-dio`, `radio` |
| Gensokyo Radio | Touhou Project arrangements | `gensokyo`, `touhou` |
| Nightwave Plaza | Vaporwave & city pop | `nightwave-plaza`, `plaza` |
| laut.fm Lofi | Lo-fi hip hop | `lautfm-lofi`, `lofi` |
| Radio Paradise | Eclectic rock, indie & world music, no ads | `radioparadise`, `rp` |
| Radio Paradise Mellow | Mellow mix, no ads | `radioparadise-mellow`, `mellow` |

## Player panel

The panel shows the cover art, source, a progress bar with the expected end time, the requester, the next 3 songs, total queue length, loop/volume/effect status, plus the owner and listener count.

- **First row:** ⏮️ previous, ⏸️/▶️ pause or resume, ⏭️ skip (shows the vote count while voting), ⏹️ stop, loop mode.
- **Second row:** 🔀 shuffle, 🔉/🔊 volume −10/+10, 📜 queue, the "⋯" menu.
- **"⋯" menu:** lyrics, autoplay, effects, request lock, claim/transfer ownership, session info.
- **Radio mode:** only pause, stop, volume and "⋯" remain, and the menu below them switches stations.
- The panel goes in the channel where you ran the command; if I can't talk there, it goes to the voice channel's text chat instead.
- When the track changes, the panel moves to the bottom of the channel and the old one is deleted. When the session ends, the panel turns into a summary (how many songs, how long, and why it ended).
- If you're not in the voice channel, `/music now-playing` just gives you a private read-only copy of the panel.

## Owner and permissions

Quick glossary: **people with control** = the owner, admins (anyone with Administrator, Manage Server, Manage Channels or Move Members), or whoever is the only listener in the voice channel.

| Action | Who can do it |
| --- | --- |
| Add songs, search, recommend | Anyone in the same voice channel; only people with control while requests are locked |
| Skip | People with control or the song's requester skip instantly; everyone else votes, and the song is skipped once more than half of the listeners agree |
| Remove a queued song | People with control, or whoever queued that song |
| Pause, previous, loop, volume changes, seek, effects, autoplay, shuffle, clear, move, skip-to, request lock, switching stations | People with control only |
| Stop | People with control; admins can stop even from outside the voice channel |
| Transfer ownership | The owner or an admin |
| Claim ownership | Anyone in the channel while the owner is away; admins in the channel can claim any time |

- Whoever queues the first song becomes the owner. If the session has no owner, the next listener in the channel to use the controls takes over automatically.
- Deafened members don't count as listeners and can't vote to skip.
- If the owner leaves the voice channel for more than 1 minute, ownership passes to the person in the channel who queued the most songs; if nobody else is there, the next listener to use the controls becomes the owner.

> **Heads up:** want to skip but you're not the owner? Hit ⏭️ to vote. Smashing ⏹️ just gets you rejected (｀・ω・´)

## Playback and leaving

- URLs are only accepted from YouTube, Spotify, SoundCloud, bilibili (including b23.tv), Bandcamp, Twitch and Vimeo; links to any other site are rejected.
- The queue holds up to 500 songs; anything in a playlist beyond that isn't added.
- When a track fails to load, the panel shows why and the next track plays. After 3 failures in a row the queue pauses; add a song or press ⏭️ to retry.
- After the queue ends, I wait 3 minutes before leaving so you can keep adding songs; with autoplay on, I top it up with 3 similar songs at a time instead. I also leave after 5 minutes without any humans in the voice channel.
- Effects apply to the whole session and stay on when the track changes.
- Lyrics come from the node's lyrics plugin when available, otherwise from [LRCLIB](https://lrclib.net); in radio mode I look up whatever the station is playing.
- Radio mode doesn't allow adding songs, skipping, looping or queue edits. To go back to normal playback, stop first.
- In the voice channel I need View Channel, Connect and Speak; a full channel also needs Move Members, and stage channels need Mute Members so I can become a speaker automatically.
- Before a restart I save the playback state (current track and position, queue, volume, loop mode, owner, requesters, autoplay, request lock and effect) and resume automatically afterwards. If that doesn't happen, use `/music restore-queue`. If a session is already running, the saved songs are only added to the queue; the current volume, loop mode and effect stay as they are.

## Let the AI DJ

In a `/ai` chat, say things like "play Never Gonna Give You Up", "skip this one" or "set the volume to 50" and the AI does it for you. See "AI Chat".

- When you ask by song name, the AI searches for candidates first and only queues one that clearly matches. If it can't tell versions apart, it asks you which one instead of guessing.
- The AI has exactly your permissions: if you can't do something, asking the AI won't help, and asking it to skip without control just casts your vote.
- Asking "what's playing?" only reads the status; it never touches playback.

## Music Rich Presence 測試

Want the whole world to know what banger (or crime against music) you're listening to? Once linked, your Discord profile shows the song title, artist, cover art and progress while you listen to me in a voice channel.

This is **experimental**: it relies on an **undocumented Discord API**, and Discord can change or kill it at any time. If that happens your status simply stops updating; music playback isn't affected at all. The feature is off by default and **needs the bot owner to enable it**.

| Command | Description |
| --- | --- |
| `/music-presence link` | Read what it does and start linking; also used to relink |
| `/music-presence status` | See whether you're linked, whether it's enabled and what's currently shown |
| `/music-presence disable` | Pause the display and clear your current status; the link stays |
| `/music-presence enable` | Turn the display back on without re-authorizing |
| `/music-presence disconnect` | Unlink: clear your status and delete the tokens I stored |

- Every reply is only visible to you. The link belongs to your account and is shared across all servers, and these commands work in DMs with me too.
- **Linking:** press "Link Rich Presence" → read the explanation and press "Agree and get a code" → open Discord's authorization page, check the code matches and that you're logged into your own account → authorize, and the message updates by itself. The code expires, belongs only to you and shouldn't be shared. If the account that authorizes isn't you, I reject it.
- Discord bundles "update your activity" with a set of social permissions, so the authorization page lists more than I actually use. I only use it to confirm who you are and to update your status. I don't read your friends list and I don't send invites or messages for you.
- Once the feature is on, the first time someone listens to me in a voice channel I post an intro with a "Link Rich Presence" button in the music channel. Each person is only mentioned once; if you requested by slash command, you get a version only you can see.
- It only shows while you're listening in my voice channel and not deafened. It's cleared when you leave, deafen, the music ends or stops, or I leave the channel. If you're hanging out in several servers, your current voice channel wins.
- **What it looks like:** song title, artist, cover art and a progress bar. Hovering the cover shows how many people are listening, and the small corner icon is my avatar and name (if the song has no cover, my avatar becomes the big image). When paused it shows "⏸️ Paused" with no countdown, radio shows the station name, and livestreams only show elapsed time.
- If your authorization expires or is revoked, I tell you exactly once (DM first; if I can't DM you, I mention you in the music channel) with a "Reconnect" button.
- If your authorization is shared with other features of this bot (like website login), unlinking doesn't revoke it on Discord's side. To remove it too, go to Discord "User Settings › Authorized Apps".
- If I crash or get force-killed I can't clean up, so your status may linger for up to about 20 minutes.
