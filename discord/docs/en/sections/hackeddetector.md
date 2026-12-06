# 🔐 HackedDetector — Hacked Account Detector 自動化

Your account got hacked and suddenly it's blasting "free Nitro" into every channel? Deep breath, it happens to the best of us. I time out the suspected account first to stop the bleeding, and once you've got your account back, `/imhacked` lets you lift it yourself.

| Command | Description |
| --- | --- |
| `/imhacked` | Start the recovery flow. Only does something for accounts I've flagged; works in servers and DMs, and only you see the result |

## I got timed out, now what?

1. **Secure your account first**: change your password, turn on two-factor authentication, and remove anything you don't recognize under "Authorized Apps" in your Discord settings. Otherwise you'll just get hacked again right after.
2. **Find my DM**: I send you a "System warning" saying how many servers timed you out. Press "Start the recovery flow". If I can't DM you, I'll ping you in the channel where it happened. In that case, DM me once first, then run `/imhacked`.
3. **Enter the code**: you'll see a 4-digit code drawn in ASCII art. Press "Enter code" and type it in. Font too cursed to read? Press start again for a fresh one.
4. **Done**: the timeout is lifted in every recorded server, and if I temporarily took away your admin role, you get it back too.

> **Heads up:** finish recovery before the timeout expires (hacked-account timeouts are always 28 days). If it runs out and you still haven't done it, I'll kick you from those servers. After you recover, I remember you're verified, so suspicious-new-member detection won't stop you when you join new servers.

## How I decide an account is hacked

These checks only run in servers that have "global cross-channel defense" on, and only look at real users, never bots:

- **Cross-channel spam**: the same account posts, within 10 seconds, in 3 or more different channels (servers can differ), messages that contain a Discord invite link or have exactly 2 or 4 attachments. Those messages get deleted.
- **Known scam images**: messages with exactly 2 or 4 images that all match scam-image fingerprints registered by the bot owner, showing up in 2 or more channels within 180 seconds.
- **Joining another server after being flagged**: an account that's been flagged and hasn't recovered yet gets timed out the moment it joins another server with defense on.

Once flagged, I time the account out for 28 days in every shared server that has defense on and where my role is high enough. If the account has admin permissions, I first remove its highest admin role, then time it out, and give the role back on recovery. These fixed cross-server timeouts don't count toward the timeout leaderboard in "Moderation Tools".

## Suspicious new-member detection

When someone joins, I score a few common hacked-account and alt-account signs: no avatar, account younger than 30 days, display name starting with "!", username or display name made only of English letters and digits, every word in the display name capitalized… Having a custom avatar takes off a lot of points. If the score is high enough, I run the "New-member action", which defaults to `mute 28d 檢測到可疑帳號，預防性禁言。` (the reason text is in Chinese).

If that action actually times them out, they get the same "System warning" DM and can lift it themselves with `/imhacked`. If they don't before the timeout ends, they get kicked as well.

## Admin settings 管理員

There are no slash commands for this. Use "Account Safety Defense" in the [server panel](/panel/) or `/gettingstarted`:

| Setting | Default | Description |
| --- | --- | --- |
| Enable suspicious new-member detection | on | Detects suspicious new members from account age, avatar and name traits |
| New-member action | `mute 28d 檢測到可疑帳號，預防性禁言。` | An action string (format in "Moderation Tools"). Only `ban`, `kick`, `mute` (`timeout` / `to`), `force_verify` and `send_mod_message` (`smm`) are allowed; leave it blank to restore the default |
| Enable global cross-channel defense | on | When off, messages in this server aren't used as evidence or deleted, and members aren't timed out because of detections in other servers |

I need "Timeout Members", "Manage Messages", "Manage Roles" (to temporarily remove admin roles) and "Kick Members", and my role has to be above the target. I can't touch the server owner or anyone above me.

> **Heads up:** manually removing the timeout doesn't clear the hacked-account record, so the member still gets kicked when the original timeout would have ended. If it was a false alarm, have them run `/imhacked` themselves.
