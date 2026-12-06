# 👹 doomcord — DOOM in Discord 娛樂

"But can it run DOOM?" Add Discord to the list. You play with buttons, one press is one step, and every step is a freshly rendered image. Maximum nostalgia, maximum input lag.

| Command | Description |
| --- | --- |
| `/games doom` | Start a game of DOOM (works in DMs and as a user-installed app, costs nothing) |

## Buttons

| Button | Action |
| --- | --- |
| 🔫 | Fire (Q) |
| ⬆️ ⬅️ ⬇️ ➡️ | Move, mapped to W / A / S / D |
| 🖐️ | Use, e.g. open doors (E) |
| 💾 | Save |
| 📂 | Load |

## How it works

- Each press advances the game by one step and swaps the picture in the message for a new image. The images come from the external Doomcord service (made by PortalRunner), so give it a moment if it loads slowly.
- Only the person who ran the command can play; anyone else pressing buttons gets turned away.
- 💾 gives you a single save slot tied to your account, not to a server; saving again overwrites it. 📂 swaps the current game for your saved progress.
- After I restart, the buttons on old messages stop responding. Just run `/games doom` again and press 📂 to pick up where you left off.

> **Heads up:** no matter how fast you click, it's still one image per step. If you want 60 FPS, the original game is right there (´・ω・`) More games live under "Mini Games".
