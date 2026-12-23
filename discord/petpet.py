# credits to https://github.com/camprevail/pet-pet-gif
import io
import discord
from discord.ext import commands
from discord import app_commands
from globalenv import bot, start_bot
from database import db
from logger import log
import asyncio
import logging
import aiohttp
from contextlib import closing
from pathlib import Path
from typing import Tuple, List, Union
from collections import defaultdict
from random import randrange
from itertools import chain

from PIL import Image
from PIL.Image import Image as PILImage
import i18n
from i18n import t as t_

frames = 10
resolution = (128, 128)
_ASSET_DIR = Path(__file__).resolve().parent / "assets" / "petpet"
_MAX_AVATAR_BYTES = 8 * 1024 * 1024
_AVATAR_TIMEOUT = aiohttp.ClientTimeout(total=10, connect=4, sock_read=5)
_render_slots = asyncio.Semaphore(2)

class TransparentAnimatedGifConverter(object):
    _PALETTE_SLOTSET = set(range(256))

    def __init__(self, img_rgba: PILImage, alpha_threshold: int = 0):
        self._img_rgba = img_rgba
        self._alpha_threshold = alpha_threshold

    def _process_pixels(self):
        """Set the transparent pixels to the color 0."""
        self._transparent_pixels = set(
            idx for idx, alpha in enumerate(
                self._img_rgba.getchannel(channel='A').getdata())
            if alpha <= self._alpha_threshold)

    def _set_parsed_palette(self):
        """Parse the RGB palette color `tuple`s from the palette."""
        palette = self._img_p.getpalette()
        self._img_p_used_palette_idxs = set(
            idx for pal_idx, idx in enumerate(self._img_p_data)
            if pal_idx not in self._transparent_pixels)
        self._img_p_parsedpalette = dict(
            (idx, tuple(palette[idx * 3:idx * 3 + 3]))
            for idx in self._img_p_used_palette_idxs)

    def _get_similar_color_idx(self):
        """Return a palette index with the closest similar color."""
        old_color = self._img_p_parsedpalette[0]
        dict_distance = defaultdict(list)
        for idx in range(1, 256):
            color_item = self._img_p_parsedpalette[idx]
            if color_item == old_color:
                return idx
            distance = sum((
                abs(old_color[0] - color_item[0]),  # Red
                abs(old_color[1] - color_item[1]),  # Green
                abs(old_color[2] - color_item[2])))  # Blue
            dict_distance[distance].append(idx)
        return dict_distance[sorted(dict_distance)[0]][0]

    def _remap_palette_idx_zero(self):
        """Since the first color is used in the palette, remap it."""
        free_slots = self._PALETTE_SLOTSET - self._img_p_used_palette_idxs
        new_idx = free_slots.pop() if free_slots else \
            self._get_similar_color_idx()
        self._img_p_used_palette_idxs.add(new_idx)
        self._palette_replaces['idx_from'].append(0)
        self._palette_replaces['idx_to'].append(new_idx)
        self._img_p_parsedpalette[new_idx] = self._img_p_parsedpalette[0]
        del(self._img_p_parsedpalette[0])

    def _get_unused_color(self) -> tuple:
        """ Return a color for the palette that does not collide with any other already in the palette."""
        used_colors = set(self._img_p_parsedpalette.values())
        while True:
            new_color = (randrange(256), randrange(256), randrange(256))
            if new_color not in used_colors:
                return new_color

    def _process_palette(self):
        """Adjust palette to have the zeroth color set as transparent. Basically, get another palette
        index for the zeroth color."""
        self._set_parsed_palette()
        if 0 in self._img_p_used_palette_idxs:
            self._remap_palette_idx_zero()
        self._img_p_parsedpalette[0] = self._get_unused_color()

    def _adjust_pixels(self):
        """Convert the pixels into their new values."""
        if self._palette_replaces['idx_from']:
            trans_table = bytearray.maketrans(
                bytes(self._palette_replaces['idx_from']),
                bytes(self._palette_replaces['idx_to']))
            self._img_p_data = self._img_p_data.translate(trans_table)
        for idx_pixel in self._transparent_pixels:
            self._img_p_data[idx_pixel] = 0
        self._img_p.frombytes(data=bytes(self._img_p_data))

    def _adjust_palette(self):
        """Modify the palette in the new `Image`."""
        unused_color = self._get_unused_color()
        final_palette = chain.from_iterable(
            self._img_p_parsedpalette.get(x, unused_color) for x in range(256))
        self._img_p.putpalette(data=final_palette)

    def process(self) -> Image:
        """Return the processed mode `P` `Image`."""
        self._img_p = self._img_rgba.convert(mode='P')
        self._img_p_data = bytearray(self._img_p.tobytes())
        self._palette_replaces = dict(idx_from=list(), idx_to=list())
        self._process_pixels()
        self._process_palette()
        self._adjust_pixels()
        self._adjust_palette()
        self._img_p.info['transparency'] = 0
        self._img_p.info['background'] = 0
        return self._img_p


def _create_animated_gif(images: List[PILImage], durations: Union[int, List[int]]) -> Tuple[PILImage, dict]:
    """If the image is a GIF, create an its thumbnail here."""
    save_kwargs = dict()
    new_images: List[PILImage] = []

    for frame in images:
        thumbnail = frame.copy()  # type: Image
        thumbnail_rgba = thumbnail.convert(mode='RGBA')
        thumbnail_rgba.thumbnail(size=frame.size, reducing_gap=3.0)
        converter = TransparentAnimatedGifConverter(img_rgba=thumbnail_rgba)
        thumbnail_p = converter.process()  # type: Image
        new_images.append(thumbnail_p)

    output_image = new_images[0]
    save_kwargs.update(
        format='GIF',
        save_all=True,
        optimize=False,
        append_images=new_images[1:],
        duration=durations,
        disposal=2,  # Other disposals don't work
        loop=0)
    return output_image, save_kwargs


def save_transparent_gif(images: List[PILImage], durations: Union[int, List[int]], save_file):
    """Creates a transparent GIF, adjusting to avoid transparency issues that are present in the PIL library

    Note that this does NOT work for partial alpha. The partial alpha gets discarded and replaced by solid colors.

    Parameters:
        images: a list of PIL Image objects that compose the GIF frames
        durations: an int or List[int] that describes the animation durations for the frames of this GIF
        save_file: A filename (string), pathlib.Path object or file object. (This parameter corresponds
                   and is passed to the PIL.Image.save() method.)
    Returns:
        PILImage - The PIL Image object (after first saving the image to the specified target)
    """
    root_frame, save_args = _create_animated_gif(images, durations)
    root_frame.save(save_file, **save_args)

def make(source, dest):
    """

    :param source: A filename (string), pathlib.Path object or a file object. (This parameter corresponds
                   and is passed to the PIL.Image.open() method.)
    :param dest: A filename (string), pathlib.Path object or a file object. (This parameter corresponds
                   and is passed to the PIL.Image.save() method.)
    :return: None
    """
    images = []
    with Image.open(source) as avatar:
        base = avatar.convert('RGBA').resize(resolution)

    for i in range(frames):
        squeeze = i if i < frames/2 else frames - i
        width = 0.8 + squeeze * 0.02
        height = 0.8 - squeeze * 0.05
        offsetX = (1 - width) * 0.5 + 0.1
        offsetY = (1 - height) - 0.08

        canvas = Image.new('RGBA', size=resolution, color=(0, 0, 0, 0))
        canvas.paste(base.resize((round(width * resolution[0]), round(height * resolution[1]))), (round(offsetX * resolution[0]), round(offsetY * resolution[1])))
        with Image.open(_ASSET_DIR / f"pet{i}.gif") as frame:
            pet = frame.convert('RGBA').resize(resolution)
        canvas.paste(pet, mask=pet)
        images.append(canvas)

    save_transparent_gif(images, durations=20, save_file=dest)


async def _download_avatar(url):
    async with aiohttp.ClientSession(timeout=_AVATAR_TIMEOUT) as session:
        async with session.get(url) as response:
            response.raise_for_status()
            data = bytearray()
            async for chunk in response.content.iter_chunked(65536):
                if len(data) + len(chunk) > _MAX_AVATAR_BYTES:
                    raise ValueError("Avatar download too large")
                data.extend(chunk)
    return io.BytesIO(data)


async def _petpet_file(user):
    async with _render_slots:
        source = await _download_avatar(user.display_avatar.with_size(128).with_static_format("png").url)
        output = io.BytesIO()
        await asyncio.to_thread(make, source, output)
        output.seek(0)
        return discord.File(fp=output, filename="petpet.gif")


def _record_counts(sender_id, target_id):
    """Increment both global counters in the same transaction, even for self-pets."""
    with closing(db.get_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.executemany(
            """INSERT INTO user_data (user_id, guild_id, data_key, data_value)
               VALUES (?, 0, ?, '1')
               ON CONFLICT(user_id, guild_id, data_key)
               DO UPDATE SET data_value = CAST(data_value AS INTEGER) + 1""",
            [(sender_id, "petpet_count"), (target_id, "get_petpet_count")],
        )


async def _deliver(send, sender, target, guild):
    try:
        file = await _petpet_file(target)
    except Exception as error:
        log(f"PetPet render failed: {type(error).__name__}", module_name="petpet",
            level=logging.ERROR, user=sender, guild=guild)
        await send(t_("petpet.err.generation_failed", error=type(error).__name__))
        return

    await send(file=file)
    try:
        await asyncio.to_thread(_record_counts, sender.id, target.id)
    except Exception as error:
        log(f"PetPet delivered, but statistics failed: {type(error).__name__}",
            module_name="petpet", level=logging.ERROR, user=sender, guild=guild)


async def _reply_author(ctx):
    ref = ctx.message.reference
    if ref is None:
        return ctx.author
    author = getattr(ref.resolved, "author", None)
    if author is not None or ref.message_id is None:
        return author
    channel_id = getattr(ref, "channel_id", None)
    channel = ctx.channel if channel_id is None or channel_id == ctx.channel.id else bot.get_channel(channel_id)
    if channel is None:
        return None
    try:
        return (await channel.fetch_message(ref.message_id)).author
    except (discord.HTTPException, OSError):
        return None


@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
@app_commands.allowed_installs(guilds=True, users=True)
class PetPetCommand(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        self.ctx_menu = app_commands.ContextMenu(
            name="PetPet",
            callback=self.petpet_context_menu
        )
        bot.tree.add_command(self.ctx_menu)

    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    @app_commands.command(name=app_commands.locale_str("petpet", i18n_key="cmd.petpet.petpet.name"), description=app_commands.locale_str("Generate a PetPet GIF", i18n_key="cmd.petpet.petpet.desc"))
    @app_commands.describe(user=app_commands.locale_str("The user to pet (default: yourself)", i18n_key="cmd.petpet.petpet.param.user"))
    async def petpet(self, interaction: discord.Interaction, user: Union[discord.Member, discord.User] = None):
        await interaction.response.defer()
        await _deliver(interaction.followup.send, interaction.user, user or interaction.user, interaction.guild)

    @commands.command(name="petpet", help="生成 PetPet GIF", aliases=["撫摸", "pet", "pp"])  # i18n: skip (help= 在 import 期求值，待 PrettyHelpCommand 在地化；別名為輸入語法)
    async def petpet_command(self, ctx: commands.Context, user: Union[discord.Member, discord.User] = None):
        async with ctx.typing():
            if user is None:
                user = await _reply_author(ctx)
                if user is None:
                    await ctx.reply(t_("petpet.err.reply_unavailable"))
                    return
            await _deliver(ctx.reply, ctx.author, user, ctx.guild)

    @app_commands.allowed_installs(guilds=True, users=True)
    @app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
    async def petpet_context_menu(self, interaction: discord.Interaction, user: Union[discord.User, discord.Member]):
        await interaction.response.defer()
        await _deliver(interaction.followup.send, interaction.user, user or interaction.user, interaction.guild)

asyncio.run(bot.add_cog(PetPetCommand(bot)))

if __name__ == "__main__":
    start_bot()
