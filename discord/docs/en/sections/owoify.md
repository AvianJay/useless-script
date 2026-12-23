# ✨ OwOify — Cutify Text 娛樂

Turns perfectly normal sentences into the kind of cutesy speak that raises everyone's blood pressure owo. The default mode is a Taiwanese-Mandarin cute style, and there's an English UwU mode too.

| Command | Description |
| --- | --- |
| `/owoify <text> [english]` | Cutify the text; set `english` to yes for the English version |
| `y!owoify [--english] [text]` | Prefix version, alias `y!owo`. Skip the text and reply to a message to cutify that message instead; add `--english` for the English version |
| Right-click a message → Apps → "OwOify" | Cutify that message (always the Chinese version) |

The result is posted as an embed with the original speaker as the author (for the slash command, that's you). The Chinese mode swaps words for cutesy variants (了 → 惹, 的 → 噠, 我 → 偶, 你 → 泥, 嗎 → 喵？ and so on), sometimes adds a stutter, and randomly tacks on things like OwO or 喵～, so the same sentence comes out a bit different every time. The English mode does the classic treatment: "really" becomes "weawwy", "hello" becomes "hewwo".

Only a standalone `--english` at the start is treated as a flag. If the converted text exceeds 4,096 characters, the full result comes in a text attachment.

> **Tip:** the slash command and context menu support user install, so they work in DMs too. Use it on friends, not on your boss (｀・ω・´)
