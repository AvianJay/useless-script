# 🎨 BotCustomizer — Bot Appearance 管理員

Bored of my default look? You can give me a new avatar, banner and "About Me" in your server. It only changes how I look in **this server**; everywhere else I'm still the same old me, so nobody can make me look weird for the whole world owo

| Command | Description |
| --- | --- |
| `/change avatar [image]` | Change my avatar in this server; leave out the image to restore the default |
| `/change banner [image]` | Change my banner in this server; leave out the image to restore the default |
| `/change bio <bio>` | Change my "About Me" in this server; use `\n` for line breaks |

Server only, and available by default to anyone with the "Manage Server" permission (you can change who can use it under Server Settings → Integrations). My replies are public and stay in the channel.

## Review process

Images and text get reviewed before they go live:

1. **AI review**: checks for sexual, violent, hateful or otherwise inappropriate content; the "About Me" also can't contain personal attacks, discrimination or ads. If it passes, it's applied right away.
2. **Rejected**: you're told why, and nothing changes.
3. **AI isn't sure**: it goes to the bot owner for a human review, and you get the result by DM, so keep your DMs open.

Every image and text you submit is also kept in the bot owner's review log. Restoring the default (no image) skips review.

## Specs

- Images can be up to 10MB.
- The "About Me" can be up to 100 characters; anything longer is cut to 97 characters plus "...".
- I automatically add a divider line, my name and a link to my website at the end of the "About Me". That part can't be removed.

> **Heads up:** `/change bio` currently needs some text. Sending it empty just throws an error, so there's no one-click way to restore the default "About Me" yet.
