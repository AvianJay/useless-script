import re

import discord

from i18n import t
from .models import SocialError

PLATFORMS = {"youtube": "YouTube", "instagram": "Instagram", "twitch": "Twitch"}
TOKEN = re.compile(r"\{(author|title|url)\}")


def validate_template(value):
    if len(value) > 500 or re.search(r"[{}]|@everyone|@here|<@", TOKEN.sub("", value), re.I):
        raise SocialError("template")


def safe(value, length=700):
    text = discord.utils.escape_mentions(discord.utils.escape_markdown(value, ignore_links=False))
    return text[:length]


def destination(guild, channel_id, role_id=None, actor=None):
    channel = guild.get_channel(channel_id)
    if (not channel or channel.guild.id != guild.id
            or channel.type not in (discord.ChannelType.text, discord.ChannelType.news) or not guild.me):
        raise SocialError("channel")
    bot = channel.permissions_for(guild.me)
    if not (bot.view_channel and bot.send_messages and bot.embed_links):
        raise SocialError("channel")
    if actor:
        user = channel.permissions_for(actor)
        if not (user.view_channel and user.send_messages):
            raise SocialError("channel")
    role = guild.get_role(role_id) if role_id else None
    if role_id and (not role or role.is_default() or not actor or not actor.guild_permissions.manage_guild
                    or not (role.mentionable or (bot.mention_everyone and user.mention_everyone))):
        raise SocialError("role")
    return channel, role


def marker(job):
    return f"Yee · {job['platform']} · {job['item_id']} · {job['kind']} · {job['id']}"


def render(job, role=None):
    author = safe(job["name"], 100)
    platform = PLATFORMS[job["platform"]]
    title = safe(job["title"])
    kind = job["kind"]
    if job.get("summary"):
        kind = "summary"
        role = None
    if kind == "end" or job.get("edit"):
        role = None
    heading = t(f"social.heading.{kind}", author=author, platform=platform, count=job.get("summary", 0))
    if kind == "summary":
        description = t("social.catchup")
    elif job["template"] and kind != "end":
        fields = {"author": author, "title": title, "url": job["url"]}
        description = TOKEN.sub(lambda m: fields[m[1]], job["template"])
    else:
        description = title
    when = f"<t:{int(job['published'])}:R>"
    embed = discord.Embed(title=heading[:256], url=job["url"],
                          description=f"{description[:3800]}\n\n{when}",
                          colour=discord.Colour.red() if kind == "live" else discord.Colour.blurple())
    embed.set_footer(text=marker(job))
    if job["thumbnail"] and kind != "summary":
        embed.set_thumbnail(url=job["thumbnail"])
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label=t("social.open"), url=job["url"]))
    mentions = discord.AllowedMentions(everyone=False, users=False, roles=[role] if role else False,
                                       replied_user=False)
    return dict(content=role.mention if role else None, embed=embed, view=view, allowed_mentions=mentions)
