"""Shared size limits for outgoing Discord Components V2 messages."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from discord.ui import LayoutView, TextDisplay


TEXT_BUDGET = 3950
# Discord can reject a message around 10,200 bytes even below 4,000 characters.
# Include the encoded component structure and reserve space for resolved media.
BYTE_BUDGET = 9700
MEDIA_BYTES = 200
MAX_MEDIA_COST = 9
THUMBNAIL_MEDIA_COST = 3
LINK_URL_MAX = 512


def json_size(value) -> int:
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace"))


def message_size(components: list[dict]) -> int:
    text = json.dumps(components, ensure_ascii=False, separators=(",", ":"))
    media = text.count('"media":{') + text.count('"file":{')
    return len(text.encode("utf-8", "replace")) + media * MEDIA_BYTES


def utf16_length(text: str) -> int:
    return len(text.encode("utf-16-le", "replace")) // 2


def clip_text(text: str, limit: int) -> str:
    """Clip at a UTF-16 boundary, leaving room for the ellipsis."""
    if limit <= 0:
        return ""
    encoded = text.encode("utf-16-le", "replace")
    if len(encoded) <= 2 * limit:
        return text
    return encoded[:2 * (limit - 1)].decode("utf-16-le", "ignore").rstrip() + "…"


def fit_display_text(view: LayoutView, displays: list[TextDisplay]) -> bool:
    """Shorten the longest variable sections first. Never remove a whole section.

    Return False without modifying the view if even previews don't fit, so the
    caller can drop optional media and try again. Collapsed text still counts.
    """
    from discord.ui import TextDisplay

    texts = [display.content for display in displays]
    chars = sum(utf16_length(item.content) for item in view.walk_children() if isinstance(item, TextDisplay))
    size = message_size(view.to_components())
    if chars <= TEXT_BUDGET and size <= BYTE_BUDGET:
        return True

    # Only the JSON string values change. Account for labels, URLs and the
    # rest of the layout once, rather than rebuilding it on every iteration.
    char_budget = TEXT_BUDGET - chars + sum(map(utf16_length, texts))
    byte_budget = BYTE_BUDGET - size + sum(map(json_size, texts))
    low, high = 32, TEXT_BUDGET
    best = None
    while low <= high:
        limit = (low + high) // 2
        parts = [clip_text(text, limit) for text in texts]
        if sum(map(utf16_length, parts)) <= char_budget and sum(map(json_size, parts)) <= byte_budget:
            best = parts
            low = limit + 1
        else:
            high = limit - 1
    if best is None:
        return False
    for display, part in zip(displays, best, strict=True):
        display.content = part
    return True
