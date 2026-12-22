"""邀請連結例外清單：斜線指令、設定精靈和網頁面板共用相同的 ID 格式。"""
import re
from collections.abc import Awaitable, Callable

from i18n import t

import discord

INVITE_ALLOW_FLAGS = ("allow_current_server", "allow_activity_invites")
_SERVER_IDS_MAX_LENGTH = 4000


def parse_allowed_server_ids(value: object, *, strict: bool = True) -> list[int]:
    """寫入時拒絕整份有誤的清單；讀取時可略過壞值，不從網址或提及中擷取數字。"""
    if value is None:
        return []
    if isinstance(value, str):
        value = value.strip()
        if value.lower() in {"", "clear", "none", "null", "[]", "無", "清空"}:  # i18n: skip (input syntax)
            return []
        value = re.split(r"[,，\s]+", value.strip(",，").strip())
    elif not isinstance(value, (list, tuple, set)):
        value = [value]

    ids: dict[int, None] = {}
    for item in value:
        text = str(item).strip()
        server_id = int(text) if re.fullmatch(r"[1-9][0-9]{0,19}", text) else 0
        if not 0 < server_id < (1 << 64):
            if strict:
                raise ValueError(t("automoderate.err.invalid_server_ids"))
            continue
        ids[server_id] = None
    # 確保透過面板儲存的清單也能完整放進 Discord 的文字輸入框。
    if strict and len(",".join(map(str, ids))) > _SERVER_IDS_MAX_LENGTH:
        raise ValueError(t("automoderate.err.server_ids_too_long"))
    return list(ids)


def format_allowed_server_ids(value) -> str:
    ids = parse_allowed_server_ids(value, strict=False)
    if not ids:
        return t("common.state.none")
    return ", ".join(map(str, ids[:40])) + ("…" if len(ids) > 40 else "")


class AllowedServerIdsModal(discord.ui.Modal):
    def __init__(self, value, save: Callable[[discord.Interaction, list[int]], Awaitable[None]]):
        super().__init__(title=t("automoderate.field.allowed_server_ids"))
        self.save = save
        self.server_ids = discord.ui.TextInput(
            label=t("automoderate.modal.server_ids_label"),
            default=",".join(map(str, parse_allowed_server_ids(value, strict=False))),
            placeholder="123456789012345678, 987654321098765432",
            style=discord.TextStyle.paragraph,
            required=False,
            max_length=_SERVER_IDS_MAX_LENGTH,
        )
        self.add_item(self.server_ids)

    async def on_submit(self, interaction: discord.Interaction):
        try:
            ids = parse_allowed_server_ids(self.server_ids.value)
        except ValueError as error:
            await interaction.response.send_message(str(error), ephemeral=True)
            return
        await self.save(interaction, ids)
