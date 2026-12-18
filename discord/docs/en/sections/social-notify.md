# 🔔 SocialNotify — Social notifications

Use Manage Server in a server where Yee is installed. Try `/social add url:https://www.youtube.com/@example channel:#videos` for a private preview. You can also enter a YouTube channel ID or an Instagram or Twitch profile URL. Choose a platform for a bare `@handle`.

- Choose events, channel, role and template, then confirm. Use separate channels for uploads and streams. Mentions are off by default. Both you and Yee must be able to mention the role. Templates accept only `{author}`, `{title}` and `{url}`.
- Both you and Yee must be able to view and send messages in the channel. Yee also needs Embed Links. AutoPublish can forward announcements to other servers.
- Use `/social list` to see the last check, delivery and pause reason. Select a subscription to preview, edit, pause, resume or remove it. Adding it twice opens its settings. The first check is silent. Resuming skips posts made during the pause.

## Availability and timing 管理員 自動化

The operator enables platforms and events based on API access. Yee normally checks YouTube every five minutes. Releases can include Shorts and scheduled streams. If you select both uploads and streams, recognized schedules wait until the stream starts. Yee edits the original notification when it ends. Streams missing from the feed may be missed.

Instagram requires a professional account readable through the official API. Checks run every 10–15 minutes. Carousels produce one notification. Stories are excluded. Twitch events trigger a check of the current stream. Recovery sends up to three recent items per subscription from the last six hours and groups the remaining items in a summary without mentions. Check channel history if delivery is uncertain.
