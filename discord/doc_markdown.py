from __future__ import annotations

from html import escape
from pathlib import Path
import json
import logging
import re

try:
    import markdown as markdown_package
except ImportError:
    markdown_package = None


_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_LIST_RE = re.compile(r"^-\s+(.*)$")
_BLOCKQUOTE_RE = re.compile(r"^>\s?(.*)$")
_CODE_FENCE_RE = re.compile(r"^```([A-Za-z0-9_-]+)?\s*$")
_SEARCH_FENCE_RE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_HTML_HEADING_RE = re.compile(r"<h(?P<level>[1-6])>(?P<inner>.*?)</h(?P=level)>", re.DOTALL)
_ICON_TOKEN_RE = re.compile(r"\[icon:([a-z0-9_-]+)\]")

# 標題結尾的標籤記號在所有語系都沿用中文寫法（是語法不是內文），
# 顯示文字再依頁面語系從 _DOC_TAG_LABELS 取得。
_DOC_HEADING_TAGS: list[tuple[str, list[str]]] = [
    ("管理員自動化", ["admin", "auto"]),
    ("管理員", ["admin"]),
    ("自動化", ["auto"]),
    ("測試", ["test"]),
    ("擁有者", ["owner"]),
    ("娛樂", ["fun"]),
]

_DOC_TAG_LABELS: dict[str, dict[str, str]] = {
    "zh-TW": {"admin": "管理員", "auto": "自動化", "test": "測試", "owner": "擁有者", "fun": "娛樂"},
    "en": {"admin": "Admin", "auto": "Auto", "test": "Beta", "owner": "Owner", "fun": "Fun"},
    "ja": {"admin": "管理者", "auto": "自動", "test": "ベータ", "owner": "オーナー", "fun": "娯楽"},
}

_DOC_ICON_CLASSES: dict[str, str] = {
    "book": "fa-solid fa-book-open",
    "list": "fa-solid fa-list",
    "rocket": "fa-solid fa-rocket",
    "keyboard": "fa-solid fa-keyboard",
    "shield": "fa-solid fa-shield-halved",
    "gamepad": "fa-solid fa-gamepad",
    "dice": "fa-solid fa-dice",
    "coins": "fa-solid fa-coins",
    "music": "fa-solid fa-music",
    "robot": "fa-solid fa-robot",
    "tools": "fa-solid fa-wrench",
    "globe": "fa-solid fa-globe",
    "gear": "fa-solid fa-gear",
    "check": "fa-solid fa-circle-check",
    "pin": "fa-solid fa-thumbtack",
    "mail": "fa-solid fa-envelope",
    "bullhorn": "fa-solid fa-bullhorn",
    "image": "fa-solid fa-image",
    "school": "fa-solid fa-school",
    "volume": "fa-solid fa-volume-high",
    "ruler": "fa-solid fa-ruler",
    "comment": "fa-solid fa-comment-dots",
    "mask": "fa-solid fa-masks-theater",
    "note": "fa-solid fa-file-lines",
    "box": "fa-solid fa-box-open",
    "hand": "fa-solid fa-hand",
    "camera": "fa-solid fa-camera",
    "sparkle": "fa-solid fa-star",
    "earth": "fa-solid fa-earth-asia",
    "paw": "fa-solid fa-paw",
    "warning": "fa-solid fa-triangle-exclamation",
    "chart": "fa-solid fa-chart-column",
    "bus": "fa-solid fa-bus",
    "refresh": "fa-solid fa-rotate-right",
    "heart": "fa-solid fa-heart",
    "location": "fa-solid fa-location-dot",
    "skull": "fa-solid fa-skull",
    "mystery": "fa-solid fa-user-secret",
    "language": "fa-solid fa-language",
    "bell-slash": "fa-solid fa-bell-slash",
    "user-lock": "fa-solid fa-user-lock",
    "scroll": "fa-solid fa-scroll",
    "ticket": "fa-solid fa-ticket",
    "paperclip": "fa-solid fa-paperclip",
    "tags": "fa-solid fa-tags",
    "palette": "fa-solid fa-palette",
    "yin-yang": "fa-solid fa-yin-yang",
    "compass": "fa-solid fa-compass",
    "ballot": "fa-solid fa-check-to-slot",
    "link": "fa-solid fa-link",
}

_DOC_EMOJI_ICON_NAMES: dict[str, str] = {
    "📖": "book",
    "📋": "list",
    "🚀": "rocket",
    "⌨️": "keyboard",
    "🛡️": "shield",
    "🎮": "gamepad",
    "🃏": "dice",
    "💰": "coins",
    "🎵": "music",
    "🤖": "robot",
    "🔧": "tools",
    "🌐": "globe",
    "⚙️": "gear",
    "✅": "check",
    "📌": "pin",
    "📬": "mail",
    "📢": "bullhorn",
    "🖼️": "image",
    "🏫": "school",
    "🔊": "volume",
    "📏": "ruler",
    "💬": "comment",
    "🎭": "mask",
    "📝": "note",
    "🎒": "box",
    "👋": "hand",
    "📸": "camera",
    "✨": "sparkle",
    "🌍": "earth",
    "🐾": "paw",
    "🔞": "warning",
    "🚨": "warning",
    "📊": "chart",
    "🚌": "bus",
    "🔄": "refresh",
    "❤️": "heart",
    "🗺️": "location",
    "👹": "skull",
    "🧞": "mystery",
    "🗣️": "language",
    "🔕": "bell-slash",
    "🔐": "user-lock",
    "📜": "scroll",
    "🎫": "ticket",
    "📎": "paperclip",
    "🏷️": "tags",
    "🎨": "palette",
    "☯️": "yin-yang",
    "🧭": "compass",
    "🗳️": "ballot",
    "🔗": "link",
}


def read_markdown_file(path: str | Path) -> str:
    return Path(path).read_text(encoding="utf-8", errors="ignore")


def _render_icon_markup(icon_name: str) -> str:
    icon_class = _DOC_ICON_CLASSES.get(icon_name)
    if not icon_class:
        return ""
    return f'<span class="docs-fa-icon" aria-hidden="true"><i class="{escape(icon_class, quote=True)}"></i></span>'


def _replace_icon_tokens(text: str) -> str:
    return _ICON_TOKEN_RE.sub(lambda match: _render_icon_markup(match.group(1)), str(text or ""))


def _replace_doc_emojis_with_tokens(text: str) -> str:
    rendered = str(text or "")
    for native, icon_name in sorted(_DOC_EMOJI_ICON_NAMES.items(), key=lambda item: len(item[0]), reverse=True):
        rendered = rendered.replace(native, f"[icon:{icon_name}]")
    return rendered


def _extract_leading_doc_icon(text: str) -> tuple[str | None, str]:
    rendered = str(text or "").strip()
    for native, icon_name in sorted(_DOC_EMOJI_ICON_NAMES.items(), key=lambda item: len(item[0]), reverse=True):
        if not rendered.startswith(native):
            continue
        stripped = rendered[len(native):].lstrip()
        return _DOC_ICON_CLASSES.get(icon_name), stripped
    return None, rendered


def _render_inline(text: str) -> str:
    placeholders: list[str] = []

    def stash_code(match: re.Match) -> str:
        placeholders.append(match.group(1))
        return f"@@CODE{len(placeholders) - 1}@@"

    text = re.sub(r"`([^`]+)`", stash_code, text)
    text = escape(text)
    text = re.sub(
        r"\[([^\]]+)\]\(([^)]+)\)",
        lambda match: f'<a href="{escape(match.group(2), quote=True)}">{match.group(1)}</a>',
        text,
    )
    text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", text)
    text = re.sub(r"\*(.+?)\*", r"<em>\1</em>", text)

    for index, code in enumerate(placeholders):
        text = text.replace(f"@@CODE{index}@@", f"<code>{escape(code)}</code>")
    return text


def _render_markdown_fallback(markdown_text: str) -> str:
    lines = str(markdown_text or "").splitlines()
    html_parts: list[str] = []
    paragraph_lines: list[str] = []
    list_items: list[str] = []
    quote_lines: list[str] = []
    code_lines: list[str] = []
    code_lang = ""
    in_code_block = False

    def flush_paragraph() -> None:
        nonlocal paragraph_lines
        if paragraph_lines:
            html_parts.append(f"<p>{_render_inline(' '.join(paragraph_lines).strip())}</p>")
            paragraph_lines = []

    def flush_list() -> None:
        nonlocal list_items
        if list_items:
            html_parts.append("<ul>")
            html_parts.extend(f"<li>{item}</li>" for item in list_items)
            html_parts.append("</ul>")
            list_items = []

    def flush_quote() -> None:
        nonlocal quote_lines
        if quote_lines:
            content = " ".join(line.strip() for line in quote_lines if line.strip())
            if content:
                html_parts.append(f'<div class="doc-note"><p>{_render_inline(content)}</p></div>')
            quote_lines = []

    def flush_code() -> None:
        nonlocal code_lines, code_lang
        if code_lines:
            lang_attr = f' class="language-{escape(code_lang)}"' if code_lang else ""
            html_parts.append(f"<pre><code{lang_attr}>{escape(chr(10).join(code_lines))}</code></pre>")
            code_lines = []
            code_lang = ""

    def flush_all() -> None:
        flush_paragraph()
        flush_list()
        flush_quote()

    for raw_line in lines:
        line = raw_line.rstrip()

        fence_match = _CODE_FENCE_RE.match(line)
        if fence_match:
            if in_code_block:
                flush_code()
                in_code_block = False
            else:
                flush_all()
                in_code_block = True
                code_lang = fence_match.group(1) or ""
            continue

        if in_code_block:
            code_lines.append(raw_line)
            continue

        if not line.strip():
            flush_all()
            continue

        heading_match = _HEADING_RE.match(line)
        if heading_match:
            flush_all()
            level = min(len(heading_match.group(1)), 6)
            heading_text = _render_inline(heading_match.group(2).strip())
            html_parts.append(f"<h{level}>{heading_text}</h{level}>")
            continue

        quote_match = _BLOCKQUOTE_RE.match(line)
        if quote_match:
            flush_paragraph()
            flush_list()
            quote_lines.append(quote_match.group(1))
            continue

        list_match = _LIST_RE.match(line)
        if list_match:
            flush_paragraph()
            flush_quote()
            list_items.append(_render_inline(list_match.group(1).strip()))
            continue

        paragraph_lines.append(line.strip())

    if in_code_block:
        flush_code()
    flush_all()
    return "\n".join(html_parts)


def _split_heading_tags(text: str) -> tuple[str, list[str]]:
    remaining = str(text or "").rstrip()
    tags: list[str] = []

    while remaining:
        matched = False
        for marker, marker_tags in _DOC_HEADING_TAGS:
            if remaining.endswith(marker):
                remaining = remaining[: -len(marker)].rstrip()
                tags = marker_tags + tags
                matched = True
                break
        if not matched:
            break

    return remaining, tags


def _doc_tag_label(tag: str, locale: str | None) -> str:
    labels = _DOC_TAG_LABELS.get(locale or DOCS_SOURCE_LOCALE) or _DOC_TAG_LABELS[DOCS_SOURCE_LOCALE]
    return labels.get(tag) or _DOC_TAG_LABELS[DOCS_SOURCE_LOCALE][tag]


def _decorate_heading_tags(rendered_html: str, locale: str | None = None) -> str:
    def replace_heading(match: re.Match) -> str:
        inner_html = match.group("inner").strip()
        if "doc-tag" in inner_html:
            return match.group(0)

        base_html, tags = _split_heading_tags(inner_html)
        if not tags:
            return match.group(0)

        tags_html = "".join(
            f'<span class="doc-tag {css_class}">{escape(_doc_tag_label(css_class, locale))}</span>'
            for css_class in tags
        )
        spacer = " " if base_html else ""
        level = match.group("level")
        return f"<h{level}>{base_html}{spacer}{tags_html}</h{level}>"

    return _HTML_HEADING_RE.sub(replace_heading, str(rendered_html or ""))


def render_markdown(markdown_text: str, locale: str | None = None) -> str:
    """把文件 Markdown 轉成 HTML；locale 決定標題標籤的顯示文字（預設 zh-TW）。"""
    markdown_text = _replace_doc_emojis_with_tokens(markdown_text)
    if markdown_package is not None:
        rendered_html = markdown_package.markdown(
            str(markdown_text or ""),
            extensions=[
                "fenced_code",
                "tables",
                "sane_lists",
                "nl2br",
            ],
        )
        return _decorate_heading_tags(_replace_icon_tokens(rendered_html), locale)
    return _decorate_heading_tags(_replace_icon_tokens(_render_markdown_fallback(markdown_text)), locale)


def load_markdown_documents(directory: str | Path) -> dict[str, str]:
    docs: dict[str, str] = {}
    docs_dir = Path(directory)
    if not docs_dir.exists():
        return docs
    for path in sorted(docs_dir.rglob("*.md")):
        docs[path.stem.lower()] = render_markdown(read_markdown_file(path))
    return docs


DOCS_SOURCE_LOCALE = "zh-TW"

# per-locale 渲染快取：/docs 每個 request 都會重新渲染全部 markdown，
# 以 (manifest 與各 md 檔的 mtime) 為簽章快取結果
_docs_site_cache: dict[str, tuple[tuple, tuple[list, list]]] = {}


def _docs_locale_dir(docs_dir: Path, locale: str | None) -> Path | None:
    """回傳該 locale 的 docs 目錄；支援 legacy 扁平結構（manifest 在根目錄）。"""
    if locale:
        candidate = docs_dir / locale
        if (candidate / "manifest.json").exists():
            return candidate
    if (docs_dir / DOCS_SOURCE_LOCALE / "manifest.json").exists():
        return docs_dir / DOCS_SOURCE_LOCALE
    if (docs_dir / "manifest.json").exists():
        return docs_dir  # 遷移前的扁平結構
    return None


def _docs_signature(locale_dir: Path, fallback_dir: Path | None) -> tuple:
    signature = []
    for base in {locale_dir, fallback_dir or locale_dir}:
        manifest = base / "manifest.json"
        try:
            signature.append((str(manifest), manifest.stat().st_mtime_ns))
        except OSError:
            pass
        sections = base / "sections"
        if sections.exists():
            for path in sorted(sections.glob("*.md")):
                try:
                    signature.append((str(path), path.stat().st_mtime_ns))
                except OSError:
                    pass
    return tuple(signature)


def read_docs_manifest(path: Path) -> dict:
    """Use the same decoding and shape checks for the site and the locale linter."""
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict) or not isinstance(data.get("groups"), list):
        raise ValueError("expected a groups array")
    for group in data["groups"]:
        if not isinstance(group, dict) or not isinstance(group.get("items"), list):
            raise ValueError("expected a group with an items array")
        if not all(isinstance(item, dict) for item in group["items"]):
            raise ValueError("expected section objects")
    return data


def load_docs_site(directory: str | Path, locale: str | None = None) -> tuple[list[dict], list[dict]]:
    """載入文件站台。

    locale=None（預設）＝原文語言 zh-TW，行為與遷移前相同（ai.py 等
    既有呼叫端不受影響）。指定 locale 時：manifest 與各節取自
    docs/<locale>/，缺的節逐節 fallback 到 zh-TW 並標 translated=False
    （不可能一次翻完 36 篇，逐節 fallback 是必要的）。
    """
    docs_dir = Path(directory)
    locale_dir = _docs_locale_dir(docs_dir, locale)
    if locale_dir is None:
        return [], []
    fallback_dir = _docs_locale_dir(docs_dir, None)
    is_fallback_locale = fallback_dir is None or locale_dir == fallback_dir

    cache_key = str(locale_dir)
    signature = _docs_signature(locale_dir, fallback_dir)
    cached = _docs_site_cache.get(cache_key)
    if cached is not None and cached[0] == signature:
        return cached[1]

    # 標籤文字跟著實際顯示的頁面語系（缺節 fallback 到原文時也一樣）
    tag_locale = locale_dir.name if locale_dir.name in _DOC_TAG_LABELS else DOCS_SOURCE_LOCALE
    manifest_path = locale_dir / "manifest.json"
    sections_dir = locale_dir / "sections"
    fallback_sections_dir = (fallback_dir / "sections") if fallback_dir else None

    try:
        manifest = read_docs_manifest(manifest_path)
    except (OSError, ValueError) as error:
        logging.getLogger(__name__).warning("Could not load docs manifest %s: %s", manifest_path, error)
        if cached is not None:
            return cached[1]
        if not is_fallback_locale:
            groups, sections = load_docs_site(docs_dir)
            return groups, [dict(section, translated=False) for section in sections]
        return [], []

    groups: list[dict] = []
    sections: list[dict] = []
    seen_section_ids: set[str] = set()

    for raw_group in manifest.get("groups", []):
        group_icon, group_title = _extract_leading_doc_icon(raw_group.get("title", ""))
        raw_items = raw_group.get("items") or []
        group_items: list[dict] = []

        for raw_item in raw_items:
            section_id = str(raw_item.get("id", "")).strip()
            if not section_id:
                continue
            file_slug = str(raw_item.get("file") or section_id.lower()).strip()
            markdown_path = sections_dir / f"{file_slug}.md"
            translated = True
            if not markdown_path.exists():
                # 該 locale 缺這一節：逐節 fallback 到原文
                if is_fallback_locale or fallback_sections_dir is None:
                    continue
                markdown_path = fallback_sections_dir / f"{file_slug}.md"
                if not markdown_path.exists():
                    continue
                translated = False
            item_icon, label = _extract_leading_doc_icon(raw_item.get("label") or section_id)
            html = render_markdown(read_markdown_file(markdown_path), locale=tag_locale)

            item = {
                "id": section_id,
                "label": label,
                "file": file_slug,
            }
            if item_icon:
                item["icon"] = item_icon
            group_items.append(item)
            if section_id not in seen_section_ids:
                sections.append(
                    {
                        "id": section_id,
                        "label": label,
                        "file": file_slug,
                        "icon": item_icon,
                        "html": html,
                        "translated": translated,
                    }
                )
                seen_section_ids.add(section_id)

        if group_title and group_items:
            group_entry = {"title": group_title, "items": group_items}
            if group_icon:
                group_entry["icon"] = group_icon
            groups.append(group_entry)

    _docs_site_cache[cache_key] = (signature, (groups, sections))
    return groups, sections


def _strip_markdown_inline(text: str) -> str:
    text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1", text)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"\*(.+?)\*", r"\1", text)
    return re.sub(r"\s+", " ", text).strip()


def extract_markdown_search_entries(markdown_text: str, source: str) -> list[dict]:
    entries: list[dict] = []
    document_title = ""
    file_title = Path(source).stem
    intro_lines: list[str] = []
    current_heading = ""
    current_lines: list[str] = []
    fence = ""

    def flush_section() -> None:
        nonlocal current_heading, current_lines
        if not current_heading:
            current_lines = []
            return
        section_text = _strip_markdown_inline("\n".join(current_lines))
        if section_text:
            parent = document_title or file_title
            title = f"{parent} / {current_heading}" if parent else current_heading
            entries.append(
                {
                    "category": "docs",
                    "title": title,
                    "text": section_text,
                    "source": source,
                }
            )
        current_lines = []

    for raw_line in str(markdown_text or "").splitlines():
        line = raw_line.rstrip()
        marker = _SEARCH_FENCE_RE.match(line)
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
            else:
                (current_lines if current_heading else intro_lines).append(line)
            continue
        if marker:
            fence = marker[1]
            continue
        heading_match = _HEADING_RE.match(line)
        if heading_match:
            flush_section()
            level = len(heading_match.group(1))
            heading_text, _tags = _split_heading_tags(_strip_markdown_inline(heading_match.group(2)))
            if level == 1 and not document_title:
                document_title = heading_text
                current_heading = ""
                continue
            current_heading = heading_text
            continue

        if current_heading:
            current_lines.append(re.sub(r"^>\s?", "", line))
        else:
            intro_lines.append(re.sub(r"^>\s?", "", line))

    flush_section()

    intro_text = _strip_markdown_inline("\n".join(intro_lines))
    if document_title or intro_text:
        entries.insert(
            0,
            {
                "category": "module",
                "title": document_title or file_title,
                "text": intro_text,
                "source": source,
            },
        )
    return entries
