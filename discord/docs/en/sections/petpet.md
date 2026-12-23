# 🐾 petpet — PetPet GIFs 娛樂

The head-pat machine: give me a person, I give you back a GIF of a tiny hand patting them relentlessly. Pat your friends, pat yourself, pat the server owner. Say thank you afterwards (´・ω・`)

| Command | Description |
| --- | --- |
| `/petpet [user]` | Make a PetPet GIF of that user; leave it empty to pat yourself |
| `y!petpet [user]` | Prefix version, aliases `y!pet`, `y!pp`, `y!撫摸`. Reply to a message without naming a user to pat that message's author |
| Right-click a user → Apps → "PetPet" | Start patting straight from the right-click menu |

- The slash command and the context menu support user install, so they work in DMs and group DMs too.
- It uses the avatar the person currently shows (their server avatar, if they have one there); animated avatars only use the first frame.
- Every pat is counted: how many times you patted others and how many times they got patted, totaled across all servers. Check yours with `/stats petpet-stats` — see "Statistics".
- If the original message was deleted or cannot be read, specify a user instead. The bot will not silently switch to patting you.

> **Heads up:** headpats are a love language. Patting the same person a hundred times in a row is a different language entirely owo
