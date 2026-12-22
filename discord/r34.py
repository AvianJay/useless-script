import discord
from discord.ext import commands
from discord import app_commands
import random
import aiohttp
import json
import io
import time
from globalenv import bot, start_bot, config, on_close_tasks
from i18n import t
if not config("r34_user_id") or not config("r34_api_key"):
    raise ValueError("r34_user_id or r34_api_key is not set in config.json")

_API = "https://api.rule34.xxx/index.php"
_session: aiohttp.ClientSession | None = None
_cache: dict[tuple, tuple[float, list]] = {}


async def _close_session():
    global _session
    if _session is not None:
        await _session.close()
        _session = None


async def _download(url, *, params=None, max_bytes=2 * 1024 * 1024, timeout=12):
    global _session
    if _session is None or _session.closed:
        _session = aiohttp.ClientSession(cookie_jar=aiohttp.DummyCookieJar())
        on_close_tasks.add(_close_session)
    budget = aiohttp.ClientTimeout(total=timeout, connect=min(4, timeout))
    async with _session.get(url, params=params, timeout=budget, allow_redirects=url != _API) as response:
        response.raise_for_status()
        if response.status != 200 or (response.content_length or 0) > max_bytes:
            raise ValueError("Unexpected upstream response")
        data = bytearray()
        async for chunk in response.content.iter_chunked(65536):
            if len(data) + len(chunk) > max_bytes:
                raise ValueError("Response exceeds size limit")
            data.extend(chunk)
        return data


def _params(resource):
    return {"page": "dapi", "s": resource, "q": "index",
            "api_key": config("r34_api_key"), "user_id": config("r34_user_id")}


async def cache_request(tags=None, pid=1, expire_seconds=300):
    key = (tags, pid)
    cached = _cache.get(key)
    if cached and time.monotonic() < cached[0]:
        return cached[1]
    params = {**_params("post"), "json": 1, "pid": pid}
    if tags:
        params["tags"] = tags
    data = await _download(_API, params=params)
    posts = json.loads(data) if data else []
    if not isinstance(posts, list):
        raise ValueError("Unexpected post list")
    rows = [
        p for p in posts
        if isinstance(p, dict) and isinstance(p.get("file_url"), str)
        and p["file_url"] and isinstance(p.get("tags") or "", str)
    ]
    if len(_cache) >= 32 and key not in _cache:
        _cache.pop(next(iter(_cache)))
    _cache[key] = (time.monotonic() + expire_seconds, rows)
    return rows


async def r34(tags=None, pid=1, exclude_tags=None):
    try:
        rows = await cache_request(tags, pid)
        if exclude_tags:
            rows = [p for p in rows if not any(tag in (p.get("tags") or "") for tag in exclude_tags)]
        if not rows:
            return False, t('r34.err.no_results')
        return True, random.choice(rows)
    except (aiohttp.ClientError, TimeoutError, ValueError):
        # Never echo upstream errors: request URLs include credentials.
        return False, t('r34.err.generic_bare')


async def r34tags(query=None):
    try:
        data = await _download(_API, params={**_params("tag"), "limit": 1000})
        tags = [entry.split('"', 1)[0] for entry in data.decode().split('name="')[1:]]
        if query:
            tags = [tag for tag in tags if query in tag][:10]
        else:
            tags = random.sample(tags, min(10, len(tags)))
        return " ".join(tags)[:2000] or t('r34.err.no_results')
    except (aiohttp.ClientError, TimeoutError, ValueError):
        return t('r34.err.generic_bare')


async def r34_tags_autocomplete(interaction: discord.Interaction, current: str):
    words = current.split()
    if not words:
        return []
    try:
        data = await _download("https://api.rule34.xxx/autocomplete.php", params={"q": words.pop()},
                               max_bytes=128 * 1024, timeout=2)
        rows = json.loads(data)
    except (aiohttp.ClientError, TimeoutError, ValueError):
        return []
    if not isinstance(rows, list):
        return []
    choices = []
    for row in rows:
        value = row.get("value") if isinstance(row, dict) else None
        if not isinstance(value, str) or not value.strip():
            continue
        suggestion = " ".join([*words, value.strip()])
        if len(suggestion) <= 100:
            choices.append(app_commands.Choice(name=suggestion, value=suggestion))
        if len(choices) == 25:
            break
    return choices


@bot.tree.command(name=app_commands.locale_str("r34", i18n_key="cmd.r34.r34.name"), description=app_commands.locale_str("Get a random image from rule34.xxx", i18n_key="cmd.r34.r34.desc"), nsfw=True)
@app_commands.describe(tags=app_commands.locale_str("Tags", i18n_key="cmd.r34.r34.param.tags"), pid=app_commands.locale_str("Page number", i18n_key="cmd.r34.r34.param.pid"), spoilers=app_commands.locale_str("Mark as a spoiler", i18n_key="cmd.r34.r34.param.spoilers"), ai=app_commands.locale_str("Include AI-generated images", i18n_key="cmd.r34.r34.param.ai"))
@app_commands.choices(
    spoilers=[
        app_commands.Choice(name=app_commands.locale_str("Yes", i18n_key="cmd.r34.r34.choice.true"), value="True"),
        app_commands.Choice(name=app_commands.locale_str("No", i18n_key="cmd.r34.r34.choice.false"), value="False"),
    ],
    ai=[
        app_commands.Choice(name=app_commands.locale_str("Yes", i18n_key="cmd.r34.r34.choice.true"), value="True"),
        app_commands.Choice(name=app_commands.locale_str("No", i18n_key="cmd.r34.r34.choice.false"), value="False"),
    ]
)
@app_commands.autocomplete(tags=r34_tags_autocomplete)
async def r34_command(interaction: discord.Interaction, tags: str = None, pid: int = 1, spoilers: str = "False", ai: str = "True"):
    await interaction.response.defer()
    spoilers = (spoilers == "True")
    ai = (ai == "True")
    stat, img_data = await r34(tags, pid, exclude_tags=["ai_generated"] if not ai else None)
    if not stat:
        embed = discord.Embed(title=t("r34.embed.error_title"), description=img_data, color=0xFF0000)
        await interaction.followup.send(embed=embed)
    else:
        ai_suffix = t("r34.value.ai_generated_suffix") if 'ai_generated' in (img_data.get('tags') or '') else ''
        embed = discord.Embed(
            title="Rule34.xxx",
            url=f"https://rule34.xxx/index.php?page=post&s=view&id={img_data.get('id', 'N/A')}",
            description=t("r34.value.tag_count_desc", count=len((img_data.get('tags') or '').split()), id=img_data.get('id', 'N/A')) + ai_suffix,
            color=0x00FF00
        )
        if spoilers:
            try:
                data = await _download(img_data['file_url'], max_bytes=10 * 1024 * 1024, timeout=20)
            except (aiohttp.ClientError, TimeoutError, ValueError):
                await interaction.followup.send(t('r34.err.generic_bare'))
                return
            attachment = discord.File(fp=io.BytesIO(data), filename="image.png", spoiler=True)
            embed.set_image(url="attachment://image.png")
        else:
            embed.set_image(url=img_data.get('file_url', ''))
        await interaction.followup.send(embed=embed, files=[attachment] if spoilers else [])


@bot.tree.command(name=app_commands.locale_str("r34tags", i18n_key="cmd.r34.r34tags.name"), description=app_commands.locale_str("Search tags on rule34.xxx", i18n_key="cmd.r34.r34tags.desc"), nsfw=True)
@app_commands.describe(query=app_commands.locale_str("Search keyword", i18n_key="cmd.r34.r34tags.param.query"))
async def r34tags_command(interaction: discord.Interaction, query: str = None):
    await interaction.response.defer()
    tags = await r34tags(query)
    await interaction.followup.send(tags, allowed_mentions=discord.AllowedMentions.none())


if __name__ == "__main__":
    start_bot()
