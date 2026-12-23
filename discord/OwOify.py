from globalenv import bot
import discord
from discord import app_commands
from discord.ext import commands
import io
import re
import random
from owoify import owoify
import asyncio
import i18n
from i18n import t

# i18n: skip-start (the Chinese "cutified" slang output IS the feature; never translated)
def owoify_chinese(text):
    # 1. 來自圖片中的前綴與後綴清單
    prefixes = ["OwO", "嘿嘿", "UwU", "(*^ω^*)", "(｡♥‿♥｡)", "ʕ•́ᴥ•̀ʔっ", "ヽ(・∀・)ﾉ", "(≧◡≦)"]
    suffixes = [
        ":3", ">:3", "xox", ">3<", "UwU", "嘿嘿", "ʕʘ‿ʘʔ", "( • ω • )", 
        "(> ◡ <)", "~", "(*≧▽≦)", "( ° ∀ ° )", "( • ◡ • )", 
        "(￣▽￣)", "( ` ω ´ )", "(/ = 3 =)/", "╰(*´︶`*)╯", "喵~"
    ]

    # 2. 中文語氣替換
    replacements = {
        "了": [
            "惹",
            "ㄌ",
            # "惹喵"  # 了喵 會讓句尾重複出現喵，先拿掉
        ],
        "的": ["噠", "ㄉ"],
        "我": ["偶"],
        "你": ["泥"],
        "妳": ["妮"],
        "您": ["尼"],
        "嗎": ["喵？", "咩？"],
        "吧": ["喵~"],
        "！": [
            "！ >w<",
            "！ (≧◡≦)",
            "喵！"
        ],
        "不要": [
            "別要喵",
            "補藥"
        ],
        "謝謝": [
            "謝謝喵",
            "謝謝泥喵",
            "謝、謝謝泥"
        ],
        "真的很": [
            "超、超超級...的",
        ],
        "是不是": [
            "係咪",
            "是咪",
            "4不4",
            "是不是呀"
        ],
        "所以": [
            "所、所以說",
            "所、所以喵"
        ],
        "因為": [
            "因、因為",
            "因、因為喵"
        ],
        "知道": [
            "知、知道喵",
            "知道惹",
            "知道ㄌ",
            "造惹"
        ],
        "這樣": [
            "這樣子喵",
            "醬"
        ]
    }
    # 長詞優先，替換結果不再重新交給短詞規則。
    phrases = "|".join(map(re.escape, sorted(replacements, key=len, reverse=True)))
    text = re.sub(phrases, lambda match: random.choice(replacements[match[0]]), text)

    # 口吃邏輯 (針對中文，split() 可能會切不開，建議直接對字串處理)
    if random.random() < 0.20:
        if len(text) > 2:
            idx = random.randint(0, len(text)-1)
            text = text[:idx] + f"{text[idx]}-{text[idx]}" + text[idx+1:]

    if random.random() < 0.40:
        text = f"{random.choice(prefixes)} {text}"
    if random.random() < 0.40:
        text = f"{text} {random.choice(suffixes)}"
    return text
# i18n: skip-end


def _reply_payload(author, text, *, english=False, footer=False):
    converted = owoify(text) if english else owoify_chinese(text)
    embed = discord.Embed(color=0xffc0cb)
    embed.set_author(name=author.display_name, icon_url=author.display_avatar.url)
    if footer:
        embed.set_footer(text="owoify")
    if len(converted) > 4096:
        file = discord.File(io.BytesIO(converted.encode("utf-8")), filename="owoify.txt")
        return {"embed": embed, "file": file}
    embed.description = converted
    return {"embed": embed}


class OwOify(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.ctx_menu = app_commands.ContextMenu(
            name="OwOify",
            callback=self.owoify_context_menu
        )
        bot.tree.add_command(self.ctx_menu)

    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.command(name=app_commands.locale_str("owoify", i18n_key="cmd.owoify.owoify.name"), description=app_commands.locale_str("Make text cute!", i18n_key="cmd.owoify.owoify.desc"))
    @app_commands.describe(text=app_commands.locale_str("The text to cutify", i18n_key="cmd.owoify.owoify.param.text"), english=app_commands.locale_str("English version?", i18n_key="cmd.owoify.owoify.param.english"))
    async def owoify(self, interaction: discord.Interaction, text: str, english: bool = False):
        await interaction.response.send_message(**_reply_payload(interaction.user, text, english=english))
    
    @commands.command(name="owoify", help="文字也能變可愛！", aliases=["owo"])  # i18n: skip (help= 在 import 期求值，待 PrettyHelpCommand 在地化)
    async def owoify_command(self, ctx: commands.Context, *, text: str = ""):
        """把文字變可愛！
        用法: owoify [--english] <text> 或回覆一則訊息使用 owoify [--english]
        
        --english: 使用英文版 owoify
        """
        author = ctx.author
        flag = re.match(r"^\s*--english(?:\s+|$)", text)
        if flag:
            text = text[flag.end():]
        if not text:
            if not ctx.message.reference:
                await ctx.reply(t("owoify.err.no_text_provided"))
                return
            try:
                referenced_message = await ctx.channel.fetch_message(ctx.message.reference.message_id)
                text = referenced_message.content
                author = referenced_message.author
            except Exception:
                await ctx.reply(t("owoify.err.cannot_fetch_reply"))
                return
        if not text:
            await ctx.reply(t("owoify.err.reply_empty"))
            return
        await ctx.reply(**_reply_payload(author, text, english=bool(flag), footer=True))
        
    # content menu
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    @app_commands.allowed_installs(guilds=True, users=True)
    async def owoify_context_menu(self, interaction: discord.Interaction, message: discord.Message):
        if not message.content:
            await interaction.response.send_message(t("owoify.err.message_empty"), ephemeral=True)
            return
        await interaction.response.send_message(**_reply_payload(message.author, message.content, footer=True))

asyncio.run(bot.add_cog(OwOify(bot)))
