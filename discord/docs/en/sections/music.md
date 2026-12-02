# 🎵 Music — Music Playback

Plays music from YouTube, SoundCloud and other sources through Lavalink / NodeLink nodes, with multi-node failover. Each server has one **music session** at a time: the bot posts a self-updating **player panel** in the channel where you started it, so you can control playback with buttons. Every session has an **owner**, so other listeners can't stop or skip at will.

| Command | Description |
| --- | --- |
| `/music play` | Play a track, playlist or URL (autocomplete supported) |
| `/music search` | Search and pick tracks to queue from up to 10 results |
| `/music radio` | Switch to radio mode (LISTEN.moe, R/a/dio) |
| `/music pause` `/music resume` | Pause / resume playback |
| `/music skip` | Skip the current track; non-owners vote instead |
| `/music previous` | Play the previous track again |
| `/music stop` | Stop playback and leave the voice channel |
| `/music queue` | Browse the queue page by page and play now, play next or remove tracks |
| `/music now-playing` | Bring the player panel to the bottom of the current channel |
| `/music remove` `/music move` `/music skip-to` `/music clear` | Remove, move or jump to queued tracks, or clear the queue |
| `/music shuffle` `/music loop` | Shuffle the queue / switch loop mode (off, track, queue) |
| `/music seek` | Jump to a time such as `1:30`, `90`, `+15` or `-10` |
| `/music volume` | Show or adjust the volume (0–100) |
| `/music filter` | Apply an effect: bass boost, nightcore, vaporwave, 8D, karaoke or soft |
| `/music autoplay` | Keep playing similar songs when the queue runs out |
| `/music recommend` | Queue songs similar to the current one (1–10) |
| `/music lyrics` | Show lyrics for the current track or a search (only visible to you) |
| `/music session info` `claim` `transfer` `lock` | View the session, claim or transfer ownership, lock requests |
| `/music restore-queue` | Manually restore the playback state saved before a restart |
| `/music nodes` | View music node status |

Prefix commands work too, for example `y!play`, `y!skip`, `y!queue`, `y!np`, `y!vol +10`, `y!seek 1:30`, `y!lyrics`, `y!filter nightcore` and `y!claim`.

## Player panel

The panel shows the cover art, source, a progress bar with the expected end time, the requester, the next three songs, loop/volume/effect status, and the owner and listener count.

- **First row:** previous, pause/resume, skip (shows the vote count while voting), stop, loop mode.
- **Second row:** shuffle, volume −10/+10, queue, lyrics.
- **"More options" menu:** autoplay, effects, request lock, claim/transfer ownership and session info; in radio mode you can switch stations from here.
- When the track changes, the panel moves to the bottom of the channel and the old one is deleted. When the session ends, the panel turns into a summary (how many songs played and for how long).

## Owner and permissions

- Whoever queues the first song becomes the owner. The owner, server admins and anyone listening alone can pause, stop, change the volume and loop mode, and manage the queue.
- Other listeners can add songs, vote to skip (deafened members don't count) and remove songs they queued. A song is skipped once more than half of the listeners vote; requesters can skip their own songs without a vote.
- If the owner leaves the voice channel for more than a minute, ownership passes to the listener who queued the most songs; if nobody else is there, the next listener to use the controls becomes the owner. While the owner is away, anyone in the channel can take over with `/music session claim`.
- The owner can lock requests with `/music session lock`, so only the owner and admins can add songs.

## Playback and leaving

- When a track fails to load, the panel shows why and the next track plays. After 3 failures in a row the queue pauses; add a song or press skip to retry.
- After the queue ends, the bot waits 3 minutes before leaving so you can keep adding songs; with autoplay on, it keeps playing similar songs instead. It also leaves after 5 minutes without any listeners in the voice channel.
- Lyrics come from the node's lyrics plugin when available, otherwise from [LRCLIB](https://lrclib.net).
- Before a restart the bot saves the playback state (current track and position, queue, volume, loop mode, owner, requesters, autoplay, request lock and effect) and resumes automatically afterwards; if it doesn't, use `/music restore-queue`. If a session is already running, the saved songs are only added to the queue; the current volume, loop mode and effect stay as they are.
